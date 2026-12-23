#!/usr/bin/env python3
"""Signed/protected baseline/* Git tag anchor verifier (stdlib-only, zero exp-kit coupling)."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

PROTECTED_KEYS = (
    "claim_id", "core_e2e_goal", "domain_redlines", "min_clusters",
    "alpha", "frozen_paths", "core_paths", "smoke_cmd", "require_signed_tag",
)


def _git(repo: Path, *args: str) -> tuple[int, str, str]:
    p = subprocess.run(["git", *args], cwd=repo, text=True, capture_output=True, encoding="utf-8", errors="replace", check=False)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def _fail(code: str, msg: str, tag: str | None = None, commit: str | None = None, **extra) -> dict:
    res = {
        "ok": False, "status": code, "tag": tag, "commit": commit,
        "anchor_line": f"Anchor: {tag or 'NONE'} ({code})", "core_e2e_goal": None,
        "domain_redlines": None, "frozen_paths": [], "core_paths": [], "effort_warning": None,
        "probe": "fail" if code == "BASELINE_PROBE_FAILED" else "none", "error": f"{code}: {msg}",
    }
    res.update(extra)
    return res


def _parse_json_obj(raw: str, label: str) -> tuple[dict | None, str | None]:
    try:
        data = json.loads(raw.lstrip("\ufeff"))
    except ValueError as exc:
        return None, f"invalid JSON in {label}: {exc}"
    return (data, None) if isinstance(data, dict) else (None, f"{label} must be a JSON object")


def _safe_rel_paths(items: object, field: str) -> tuple[list[str], str | None]:
    if items is None:
        return [], None
    if not isinstance(items, list):
        return [], f"{field} must be a list of relative paths"
    cleaned: list[str] = []
    for raw in items:
        if not isinstance(raw, str) or not raw.strip():
            return [], f"{field} contains empty or non-string entry"
        norm = raw.replace("\\", "/").strip()
        p = Path(norm)
        if p.is_absolute() or norm.startswith(("/", "-")) or ":" in norm.split("/", 1)[0] or ".." in p.parts:
            return [], f"{field} contains unsafe path '{raw}'"
        cleaned.append(norm.lstrip("./"))
    return cleaned, None


def _discover_latest_tag(repo: Path) -> str | None:
    rc, out, _ = _git(repo, "tag", "--list", "baseline/*", "--sort=-creatordate")
    if rc != 0 or not out:
        return None
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    for name in lines:
        if _git(repo, "cat-file", "-t", f"refs/tags/{name}")[:2] == (0, "tag"):
            return name
    return lines[0] if lines else None


def _core_effort_warning(repo: Path, base_sha: str, tag: str, core_paths: list[str]) -> str | None:
    if not core_paths:
        return None
    rc, out, _ = _git(repo, "log", f"{base_sha}..HEAD", "-n", "10", "--name-only", "--pretty=format:@@@%H")
    if rc != 0 or not out:
        return None
    blocks = [
        [ln.strip().replace("\\", "/") for ln in b.splitlines()[1:] if ln.strip()]
        for b in out.split("@@@")[1:]
    ]
    if len(blocks) < 3:
        return None
    prefixes = tuple(p.rstrip("/") for p in core_paths)
    hits = sum(1 for files in blocks if any(f == px or f.startswith(px + "/") for f in files for px in prefixes))
    if hits / len(blocks) < 0.30:
        pct = round(100 * hits / len(blocks))
        return f"CORE_EFFORT_LOW: only {hits}/{len(blocks)} ({pct}%) recent commits since {tag} touched core_paths {core_paths}"
    return None


def verify_baseline_anchor(
    repo_dir: str | Path, tag: str | None = None, run_smoke: bool = True, require_signed: bool = False
) -> dict:
    repo = Path(repo_dir).resolve()
    active_tag = tag or _discover_latest_tag(repo)
    if not active_tag:
        return {
            "ok": True, "status": "EXPLORATION", "tag": None, "commit": None,
            "anchor_line": "Anchor: NONE (exploration)", "core_e2e_goal": None, "domain_redlines": None,
            "frozen_paths": [], "core_paths": [], "effort_warning": None, "probe": "none", "error": None,
        }
    rc, sha, err = _git(repo, "rev-parse", "--verify", f"{active_tag}^{{commit}}")
    if rc != 0 or not sha:
        return _fail("BASELINE_TAG_MISSING", f"cannot peel {active_tag}^{{commit}}: {err or 'not found'}", active_tag)
    if _git(repo, "merge-base", "--is-ancestor", sha, "HEAD")[0] != 0:
        return _fail("BASELINE_FORKED", f"HEAD does not descend from {active_tag}@{sha[:7]}", active_tag, sha)
    show_rc, raw_tag, show_err = _git(repo, "show", f"{active_tag}:contract.json")
    if show_rc != 0:
        return _fail("BASELINE_CONTRACT_DRIFT", f"missing {active_tag}:contract.json: {show_err}", active_tag, sha)
    tag_c, terr = _parse_json_obj(raw_tag, f"{active_tag}:contract.json")
    if terr or tag_c is None:
        return _fail("BASELINE_CONTRACT_DRIFT", terr or "invalid tag contract", active_tag, sha)
    if require_signed or bool(tag_c.get("require_signed_tag")):
        vrc, _, verr = _git(repo, "verify-tag", active_tag)
        if vrc != 0:
            return _fail("BASELINE_TAG_UNSIGNED", f"signature verification failed for {active_tag}: {verr or 'unsigned'}", active_tag, sha)
    wt_path = repo / "contract.json"
    if not wt_path.is_file():
        return _fail("BASELINE_CONTRACT_DRIFT", "working-tree contract.json is missing", active_tag, sha)
    try:
        wt_c, werr = _parse_json_obj(wt_path.read_text(encoding="utf-8-sig"), "working-tree contract.json")
    except OSError as exc:
        return _fail("BASELINE_CONTRACT_DRIFT", f"cannot read working-tree contract.json: {exc}", active_tag, sha)
    if werr or wt_c is None:
        return _fail("BASELINE_CONTRACT_DRIFT", werr or "invalid working-tree contract", active_tag, sha)
    drifted = [k for k in PROTECTED_KEYS if tag_c.get(k) != wt_c.get(k)]
    if drifted:
        return _fail("BASELINE_CONTRACT_DRIFT", f"protected keys changed vs {active_tag}: {drifted}", active_tag, sha)
    frozen, ferr = _safe_rel_paths(tag_c.get("frozen_paths"), "frozen_paths")
    core_paths, cerr = _safe_rel_paths(tag_c.get("core_paths"), "core_paths")
    if ferr or cerr:
        return _fail("BASELINE_CONTRACT_DRIFT", ferr or cerr or "invalid paths", active_tag, sha)
    non_contract = [p for p in frozen if p.lower() != "contract.json"]
    if non_contract and _git(repo, "diff", "--exit-code", sha, "--", *non_contract)[0] != 0:
        _, stat_out, _ = _git(repo, "diff", "--stat", sha, "--", *non_contract)
        return _fail("BASELINE_DRIFT", f"frozen_paths modified vs {active_tag}:\n{stat_out}", active_tag, sha)
    meta = {
        "core_e2e_goal": tag_c.get("core_e2e_goal"), "domain_redlines": tag_c.get("domain_redlines"),
        "frozen_paths": frozen, "core_paths": core_paths,
        "effort_warning": _core_effort_warning(repo, sha, active_tag, core_paths),
    }
    smoke_cmd = tag_c.get("smoke_cmd")
    if not isinstance(smoke_cmd, str) or not smoke_cmd.strip():
        return _fail("BASELINE_SMOKE_MISSING", f"{active_tag}:contract.json must declare a non-empty smoke_cmd (<=15s E2E/golden check)", active_tag, sha, **meta)
    if not run_smoke:
        probe = "skip(no-smoke)"
    else:
        try:
            proc = subprocess.run(smoke_cmd, cwd=repo, shell=True, text=True, capture_output=True, encoding="utf-8", errors="replace", timeout=15, check=False)
        except subprocess.TimeoutExpired:
            return _fail("BASELINE_PROBE_FAILED", f"smoke_cmd timed out (15s): {smoke_cmd}", active_tag, sha, **meta)
        if proc.returncode != 0:
            out_line = (proc.stderr.strip() or proc.stdout.strip() or f"exit={proc.returncode}").splitlines()[-1][:160]
            return _fail("BASELINE_PROBE_FAILED", f"smoke_cmd failed (rc={proc.returncode}): {out_line}", active_tag, sha, **meta)
        probe = "pass"
    return {"ok": True, "status": "PASS", "tag": active_tag, "commit": sha, "anchor_line": f"Anchor: {active_tag}@{sha[:7]} | frozen=ok | probe={probe}", "probe": probe, "error": None, **meta}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--tag", default=None)
    ap.add_argument("--no-smoke", action="store_true")
    ap.add_argument("--require-signed", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    res = verify_baseline_anchor(args.repo, tag=args.tag, run_smoke=not args.no_smoke, require_signed=args.require_signed)
    print(json.dumps(res, ensure_ascii=False) if args.json else (res["anchor_line"] if res["ok"] else res["error"]), file=sys.stdout if (args.json or res["ok"]) else sys.stderr)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
