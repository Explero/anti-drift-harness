#!/usr/bin/env python3
"""Signed/protected baseline/* Git tag anchor verifier (stdlib-only, zero exp-kit coupling)."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

PROTECTED_KEYS = (
    "claim_id", "core_e2e_goal", "domain_redlines", "min_clusters",
    "alpha", "frozen_paths", "core_paths", "smoke_cmd", "require_signed_tag",
)
BASELINE_TAG_RE = re.compile(r"^baseline/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*$")


def _git(repo: Path, *args: str) -> tuple[int, str, str]:
    env = {**os.environ, "GIT_NO_REPLACE_OBJECTS": "1"}
    p = subprocess.run(
        ["git", "--no-replace-objects", *args],
        cwd=repo, text=True, capture_output=True, encoding="utf-8", errors="replace", env=env, check=False,
    )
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


def _valid_tag_name(tag: str) -> bool:
    return bool(BASELINE_TAG_RE.fullmatch(tag)) and ".." not in tag.split("/")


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
        while norm.startswith("./"):
            norm = norm[2:]
        p = Path(norm)
        if not norm or p.is_absolute() or norm.startswith(("/", "-")) or ":" in norm.split("/", 1)[0] or ".." in p.parts:
            return [], f"{field} contains unsafe path '{raw}'"
        cleaned.append(norm)
    return cleaned, None


def _merged_baseline_tags(repo: Path) -> list[str]:
    rc, out, _ = _git(repo, "tag", "--merged", "HEAD", "--list", "baseline/*", "--sort=-creatordate")
    if rc != 0 or not out:
        return []
    return [ln.strip() for ln in out.splitlines() if _valid_tag_name(ln.strip())]


def _discover_latest_tag(repo: Path) -> str | None:
    tags = _merged_baseline_tags(repo)
    for name in tags:
        if _git(repo, "cat-file", "-t", f"refs/tags/{name}")[:2] == (0, "tag"):
            return name
    return tags[0] if tags else None


def _ancestor_requires_signing(repo: Path, tags: list[str]) -> bool:
    for name in tags:
        rc, raw, _ = _git(repo, "show", f"refs/tags/{name}:contract.json")
        if rc != 0:
            continue
        obj, err = _parse_json_obj(raw, f"refs/tags/{name}:contract.json")
        if not err and obj and obj.get("require_signed_tag") is True:
            return True
    return False


def _core_effort_warning(repo: Path, base_sha: str, tag: str, core_paths: list[str]) -> str | None:
    if not core_paths:
        return None
    rc, out, _ = _git(repo, "log", "--no-merges", f"{base_sha}..HEAD", "-n", "10", "--name-only", "--pretty=format:@@@%H")
    if rc != 0 or not out:
        return None
    blocks = [[ln.strip().replace("\\", "/") for ln in b.splitlines()[1:] if ln.strip()] for b in out.split("@@@")[1:]]
    if len(blocks) < 3:
        return None
    prefixes = tuple(p.rstrip("/") for p in core_paths)
    hits = sum(1 for files in blocks if any(f == px or f.startswith(px + "/") for f in files for px in prefixes))
    if hits / len(blocks) < 0.30:
        pct = round(100 * hits / len(blocks))
        return f"CORE_EFFORT_LOW: only {hits}/{len(blocks)} ({pct}%) recent commits since {tag} touched core_paths {core_paths}"
    return None


def _run_smoke_cmd(cmd: str, cwd: Path, timeout: int = 15) -> tuple[int, str]:
    proc = subprocess.Popen(cmd, cwd=cwd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, check=False)
        else:
            proc.kill()
        proc.communicate()
        return -1, f"smoke_cmd timed out ({timeout}s): {cmd}"
    msg = (err.strip() or out.strip() or f"exit={proc.returncode}").splitlines()[-1][:160]
    return proc.returncode, msg


def verify_baseline_anchor(
    repo_dir: str | Path, tag: str | None = None, run_smoke: bool = True, require_signed: bool = False
) -> dict:
    repo = Path(repo_dir).resolve()
    rep_rc, rep_out, _ = _git(repo, "for-each-ref", "refs/replace/")
    if rep_rc == 0 and rep_out:
        return _fail("BASELINE_REPLACE_REF", f"git replace refs detected in repo:\n{rep_out}")
    if tag is not None and not _valid_tag_name(tag):
        return _fail("BASELINE_TAG_INVALID", f"tag '{tag}' must match baseline/<project>/<version>", tag)
    merged_tags = _merged_baseline_tags(repo)
    active_tag = tag or _discover_latest_tag(repo)
    if not active_tag:
        any_rc, any_out, _ = _git(repo, "tag", "--list", "baseline/*")
        if any_rc == 0 and any_out.strip():
            first = any_out.splitlines()[0].strip()
            return _fail("BASELINE_FORKED", f"HEAD does not descend from any baseline/* tag (found {first})", first)
        return {
            "ok": True, "status": "EXPLORATION", "tag": None, "commit": None,
            "anchor_line": "Anchor: NONE (exploration)", "core_e2e_goal": None, "domain_redlines": None,
            "frozen_paths": [], "core_paths": [], "effort_warning": None, "probe": "none", "error": None,
        }
    full_ref = f"refs/tags/{active_tag}"
    rc, sha, err = _git(repo, "rev-parse", "--verify", f"{full_ref}^{{commit}}")
    if rc != 0 or not sha:
        return _fail("BASELINE_TAG_MISSING", f"cannot peel {full_ref}^{{commit}}: {err or 'not found'}", active_tag)
    if _git(repo, "merge-base", "--is-ancestor", sha, "HEAD")[0] != 0:
        return _fail("BASELINE_FORKED", f"HEAD does not descend from {active_tag}@{sha[:7]}", active_tag, sha)
    show_rc, raw_tag, show_err = _git(repo, "show", f"{full_ref}:contract.json")
    if show_rc != 0:
        return _fail("BASELINE_CONTRACT_DRIFT", f"missing {full_ref}:contract.json: {show_err}", active_tag, sha)
    tag_c, terr = _parse_json_obj(raw_tag, f"{full_ref}:contract.json")
    if terr or tag_c is None:
        return _fail("BASELINE_CONTRACT_DRIFT", terr or "invalid tag contract", active_tag, sha)
    if "require_signed_tag" in tag_c and not isinstance(tag_c["require_signed_tag"], bool):
        return _fail("BASELINE_CONTRACT_DRIFT", "require_signed_tag must be boolean", active_tag, sha)
    cfg_sig = _git(repo, "config", "--bool", "baseline.requireSigned")[:2] == (0, "true")
    must_sign = require_signed or cfg_sig or (tag_c.get("require_signed_tag") is True) or _ancestor_requires_signing(repo, merged_tags)
    if must_sign:
        vrc, _, verr = _git(repo, "verify-tag", full_ref)
        if vrc != 0:
            return _fail("BASELINE_TAG_UNSIGNED", f"signature verification failed for {full_ref}: {verr or 'unsigned'}", active_tag, sha)
    wt_path = repo / "contract.json"
    if not wt_path.is_file():
        return _fail("BASELINE_CONTRACT_DRIFT", "working-tree contract.json is missing", active_tag, sha)
    try:
        wt_c, werr = _parse_json_obj(wt_path.read_text(encoding="utf-8-sig"), "working-tree contract.json")
    except OSError as exc:
        return _fail("BASELINE_CONTRACT_DRIFT", f"cannot read working-tree contract.json: {exc}", active_tag, sha)
    if werr or wt_c is None:
        return _fail("BASELINE_CONTRACT_DRIFT", werr or "invalid working-tree contract", active_tag, sha)
    if "passes" in wt_c and not isinstance(wt_c["passes"], bool):
        return _fail("BASELINE_CONTRACT_DRIFT", "working-tree passes must be boolean", active_tag, sha)
    drifted = [k for k in PROTECTED_KEYS if tag_c.get(k) != wt_c.get(k)]
    if drifted:
        return _fail("BASELINE_CONTRACT_DRIFT", f"protected keys changed vs {active_tag}: {drifted}", active_tag, sha)
    frozen, ferr = _safe_rel_paths(tag_c.get("frozen_paths"), "frozen_paths")
    core_paths, cerr = _safe_rel_paths(tag_c.get("core_paths"), "core_paths")
    if ferr or cerr:
        return _fail("BASELINE_CONTRACT_DRIFT", ferr or cerr or "invalid paths", active_tag, sha)
    non_contract = [p for p in frozen if p.lower() != "contract.json"]
    if non_contract:
        _, idx_out, _ = _git(repo, "ls-files", "-v", "--", *non_contract)
        hidden = [ln for ln in idx_out.splitlines() if ln and ln[0] in ("h", "S")]
        if hidden:
            return _fail("BASELINE_DRIFT", f"hidden skip-worktree/assume-unchanged flag on frozen_paths: {hidden[:5]}", active_tag, sha)
        _, untracked, _ = _git(repo, "ls-files", "--others", "--exclude-standard", "--", *non_contract)
        if untracked:
            return _fail("BASELINE_DRIFT", f"untracked files added inside frozen_paths:\n{untracked}", active_tag, sha)
        if _git(repo, "-c", "core.fsmonitor=false", "diff", "--no-ext-diff", "--no-textconv", "--exit-code", sha, "--", *non_contract)[0] != 0:
            _, stat_out, _ = _git(repo, "-c", "core.fsmonitor=false", "diff", "--no-ext-diff", "--no-textconv", "--stat", sha, "--", *non_contract)
            return _fail("BASELINE_DRIFT", f"frozen_paths modified vs {active_tag}:\n{stat_out}", active_tag, sha)
    meta = {
        "core_e2e_goal": tag_c.get("core_e2e_goal"), "domain_redlines": tag_c.get("domain_redlines"),
        "frozen_paths": frozen, "core_paths": core_paths,
        "effort_warning": _core_effort_warning(repo, sha, active_tag, core_paths),
    }
    smoke_cmd = tag_c.get("smoke_cmd")
    if not isinstance(smoke_cmd, str) or not smoke_cmd.strip():
        return _fail("BASELINE_SMOKE_MISSING", f"{full_ref}:contract.json must declare a non-empty smoke_cmd (<=15s E2E/golden check)", active_tag, sha, **meta)
    if not run_smoke:
        probe = "skip(no-smoke)"
    else:
        src, smsg = _run_smoke_cmd(smoke_cmd, repo, timeout=15)
        if src != 0:
            return _fail("BASELINE_PROBE_FAILED", f"smoke_cmd failed (rc={src}): {smsg}", active_tag, sha, **meta)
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
