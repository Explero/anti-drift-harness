#!/usr/bin/env python3
"""Signed/protected baseline/* Git tag anchor verifier (stdlib-only, zero exp-kit coupling)."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

PROTECTED_KEYS = (
    "claim_id", "core_e2e_goal", "domain_redlines", "min_clusters", "alpha",
    "locked", "frozen_paths", "core_paths", "smoke_cmd", "require_signed_tag",
)
BASELINE_TAG_RE = re.compile(r"^baseline/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*$")


def _git(repo: Path, *args: str) -> tuple[int, str, str]:
    env = {**os.environ, "GIT_NO_REPLACE_OBJECTS": "1"}
    p = subprocess.run(
        ["git", "--no-replace-objects", *args],
        cwd=repo, text=True, capture_output=True, encoding="utf-8", errors="replace", env=env, check=False,
    )
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def _git_bytes(repo: Path, *args: str) -> tuple[int, bytes, bytes]:
    env = {**os.environ, "GIT_NO_REPLACE_OBJECTS": "1"}
    p = subprocess.run(["git", "--no-replace-objects", *args], cwd=repo, capture_output=True, env=env, check=False)
    return p.returncode, p.stdout, p.stderr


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


def _strict_json_equal(a: object, b: object) -> bool:
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_strict_json_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_strict_json_equal(x, y) for x, y in zip(a, b, strict=True))
    return a == b


def _list_baseline_tags(repo: Path, *, merged_head: bool = False) -> tuple[list[str], str | None]:
    args = ["for-each-ref", "--sort=-creatordate", "--sort=-version:refname", "--format=%(refname)"]
    if merged_head:
        args.extend(["--merged", "HEAD"])
    args.append("refs/tags/baseline")
    rc, out, err = _git(repo, *args)
    if rc != 0:
        return [], err or f"git for-each-ref failed (rc={rc})"
    tags: list[str] = []
    for ln in out.splitlines():
        ref = ln.strip()
        if ref.startswith("refs/tags/"):
            name = ref[len("refs/tags/") :]
            if _valid_tag_name(name):
                tags.append(name)
    return tags, None


def _tag_prefix(tag: str) -> str:
    parts = tag.split("/")
    return "/".join(parts[:-1]) if len(parts) >= 3 else parts[0]


def _tag_requires_signing(repo: Path, tag: str) -> bool:
    rc, raw, _ = _git(repo, "show", f"refs/tags/{tag}:contract.json")
    if rc != 0:
        return False
    obj, err = _parse_json_obj(raw, f"refs/tags/{tag}:contract.json")
    return not err and bool(obj) and (obj.get("require_signed_tag") is True)


def _blobs_match(disk_bytes: bytes, blob_bytes: bytes, autocrlf: bool) -> bool:
    if disk_bytes == blob_bytes:
        return True
    if autocrlf and b"\x00" not in blob_bytes and b"\r" not in blob_bytes:
        return disk_bytes.replace(b"\r\n", b"\n") == blob_bytes
    return False


def _verify_frozen_paths(repo: Path, sha: str, non_contract: list[str]) -> str | None:
    rc_idx, idx_out, err_idx = _git(repo, "ls-files", "-v", "--", *non_contract)
    if rc_idx != 0:
        return f"git ls-files -v failed: {err_idx}"
    abnormal = [ln for ln in idx_out.splitlines() if ln and ln[0] != "H"]
    if abnormal:
        return f"abnormal git index flag (assume-unchanged/skip-worktree) on frozen_paths: {abnormal[:5]}"

    rc_tree, raw_tree, err_tree = _git_bytes(repo, "ls-tree", "-r", "-z", sha, "--", *non_contract)
    if rc_tree != 0:
        return f"git ls-tree failed: {err_tree.decode('utf-8', 'replace')}"
    expected: dict[str, str] = {}
    for entry in raw_tree.split(b"\x00"):
        if not entry:
            continue
        meta_b, path_b = entry.split(b"\t", 1)
        blob_sha = meta_b.decode("ascii").split()[2]
        expected[path_b.decode("utf-8", "surrogateescape")] = blob_sha

    for p in non_contract:
        px = p.rstrip("/")
        if not any(rel == px or rel.startswith(px + "/") for rel in expected):
            return f"frozen_path '{p}' does not exist in baseline tag tree"

    actual: set[str] = set()
    for p in non_contract:
        target = repo / p
        if target.is_file():
            actual.add(target.relative_to(repo).as_posix())
        elif target.is_dir():
            for f in target.rglob("*"):
                if f.is_file():
                    actual.add(f.relative_to(repo).as_posix())

    missing = sorted(set(expected) - actual)
    extra = sorted(actual - set(expected))
    if missing:
        return f"frozen files missing from working tree: {missing[:5]}"
    if extra:
        return f"unexpected/ignored files added inside frozen_paths: {extra[:5]}"

    for rel in sorted(expected):
        if not rel.lower().endswith(".py"):
            continue
        mod_path = repo / rel
        stem_low = mod_path.stem.lower()
        if mod_path.parent.is_dir():
            for sib in mod_path.parent.iterdir():
                if sib.is_file() and sib.suffix.lower() in {".pyc", ".pyo"} and sib.stem.lower() == stem_low:
                    rel_s = sib.relative_to(repo).as_posix()
                    if rel_s not in expected:
                        return f"unexpected bytecode cache for frozen python file: {rel_s}"
        pycache = mod_path.parent / "__pycache__"
        if pycache.is_dir():
            for cached in pycache.iterdir():
                cached_low = cached.stem.lower()
                if cached.is_file() and cached.suffix.lower() in {".pyc", ".pyo"} and (
                    cached_low == stem_low or cached_low.startswith(stem_low + ".")
                ):
                    rel_c = cached.relative_to(repo).as_posix()
                    if rel_c not in expected:
                        return f"unexpected bytecode cache for frozen python file: {rel_c}"

    autocrlf = _git(repo, "config", "--get", "core.autocrlf")[:2] == (0, "true")
    for rel, blob_sha in sorted(expected.items()):
        brc, blob_bytes, berr = _git_bytes(repo, "cat-file", "blob", blob_sha)
        if brc != 0:
            return f"failed to read baseline blob for {rel}: {berr.decode('utf-8', 'replace')}"
        try:
            disk_bytes = (repo / rel).read_bytes()
        except OSError as exc:
            return f"cannot read frozen file {rel}: {exc}"
        if not _blobs_match(disk_bytes, blob_bytes, autocrlf):
            return f"frozen file modified vs baseline blob: {rel}"

    rc_d, _, _ = _git(repo, "-c", "core.fsmonitor=false", "diff", "--no-ext-diff", "--no-textconv", "--exit-code", sha, "--", *non_contract)
    if rc_d != 0:
        _, stat_out, _ = _git(repo, "-c", "core.fsmonitor=false", "diff", "--no-ext-diff", "--no-textconv", "--stat", sha, "--", *non_contract)
        return f"frozen_paths modified vs baseline:\n{stat_out}"
    return None


def _core_effort_warning(repo: Path, base_sha: str, tag: str, core_paths: list[str]) -> str | None:
    if not core_paths:
        return None
    rc, out, _ = _git(
        repo, "-c", "core.quotePath=false", "log", "--no-merges", f"{base_sha}..HEAD", "-n", "10", "--name-only", "--pretty=format:@@@%H"
    )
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
    with tempfile.TemporaryDirectory(prefix="anchor_pycache_") as cache_dir:
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPYCACHEPREFIX": cache_dir}
        proc = subprocess.Popen(
            cmd, cwd=cwd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", env=env,
        )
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
    if _git(repo, "rev-parse", "--is-inside-work-tree")[:2] != (0, "true"):
        if require_signed or tag:
            return _fail("BASELINE_TAG_MISSING", f"not a git repository: {repo}", tag)
        return _fail("BASELINE_GIT_ERROR", f"not a git repository: {repo}")
    rep_rc, rep_out, rep_err = _git(repo, "for-each-ref", "refs/replace/")
    if rep_rc != 0:
        return _fail("BASELINE_GIT_ERROR", f"failed checking refs/replace/: {rep_err}")
    if rep_out:
        return _fail("BASELINE_REPLACE_REF", f"git replace refs detected in repo:\n{rep_out}")
    gr_rc, gr_rel, _ = _git(repo, "rev-parse", "--git-path", "info/grafts")
    if gr_rc == 0 and gr_rel:
        gr_path = Path(gr_rel) if Path(gr_rel).is_absolute() else (repo / gr_rel)
        if gr_path.is_file() and any(ln.strip() and not ln.strip().startswith("#") for ln in gr_path.read_text(encoding="utf-8", errors="replace").splitlines()):
            return _fail("BASELINE_GRAFT_REF", f"git grafts file detected at {gr_path}")
    if tag is not None and not _valid_tag_name(tag):
        return _fail("BASELINE_TAG_INVALID", f"tag '{tag}' must match baseline/<project>/<version>", tag)

    all_tags, all_err = _list_baseline_tags(repo, merged_head=False)
    if all_err:
        return _fail("BASELINE_GIT_ERROR", all_err, tag)
    merged_tags, mer_err = _list_baseline_tags(repo, merged_head=True)
    if mer_err:
        return _fail("BASELINE_GIT_ERROR", mer_err, tag)
    cfg_sig = _git(repo, "config", "--bool", "baseline.requireSigned")[:2] == (0, "true")

    active_tag = tag
    if not active_tag:
        for name in merged_tags:
            if _git(repo, "cat-file", "-t", f"refs/tags/{name}")[:2] == (0, "tag"):
                active_tag = name
                break
        if not active_tag and merged_tags:
            active_tag = merged_tags[0]

    if not active_tag:
        if all_tags:
            return _fail("BASELINE_FORKED", f"HEAD does not descend from any baseline/* tag (found {all_tags[0]})", all_tags[0])
        if require_signed or cfg_sig:
            return _fail("BASELINE_TAG_MISSING", "signing required but no baseline/* tag exists in repo")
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

    # Anti-rollback: if a newer tag under the same prefix exists and is NOT merged into HEAD, reject rollback.
    prefix = _tag_prefix(active_tag)
    unmerged_same = [t for t in all_tags if _tag_prefix(t) == prefix and t not in merged_tags]
    if unmerged_same and any(_tag_requires_signing(repo, t) for t in unmerged_same):
        return _fail("BASELINE_ROLLBACK", f"newer signed-policy tag {unmerged_same[0]} exists outside HEAD history", active_tag, sha)

    show_rc, raw_tag, show_err = _git(repo, "show", f"{full_ref}:contract.json")
    if show_rc != 0:
        return _fail("BASELINE_CONTRACT_DRIFT", f"missing {full_ref}:contract.json: {show_err}", active_tag, sha)
    tag_c, terr = _parse_json_obj(raw_tag, f"{full_ref}:contract.json")
    if terr or tag_c is None:
        return _fail("BASELINE_CONTRACT_DRIFT", terr or "invalid tag contract", active_tag, sha)
    if "require_signed_tag" in tag_c and not isinstance(tag_c["require_signed_tag"], bool):
        return _fail("BASELINE_CONTRACT_DRIFT", "require_signed_tag must be boolean", active_tag, sha)

    ratchet_sig = any(_tag_requires_signing(repo, t) for t in all_tags if _tag_prefix(t) == prefix)
    must_sign = require_signed or cfg_sig or (tag_c.get("require_signed_tag") is True) or ratchet_sig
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
    drifted = [
        k for k in PROTECTED_KEYS
        if (k in tag_c) != (k in wt_c) or (k in tag_c and not _strict_json_equal(tag_c[k], wt_c[k]))
    ]
    if drifted:
        return _fail("BASELINE_CONTRACT_DRIFT", f"protected keys changed vs {active_tag}: {drifted}", active_tag, sha)

    frozen, ferr = _safe_rel_paths(tag_c.get("frozen_paths"), "frozen_paths")
    core_paths, cerr = _safe_rel_paths(tag_c.get("core_paths"), "core_paths")
    if ferr or cerr:
        return _fail("BASELINE_CONTRACT_DRIFT", ferr or cerr or "invalid paths", active_tag, sha)
    non_contract = [p for p in frozen if p.lower() != "contract.json"]
    if non_contract:
        drift_err = _verify_frozen_paths(repo, sha, non_contract)
        if drift_err:
            return _fail("BASELINE_DRIFT", drift_err, active_tag, sha)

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
