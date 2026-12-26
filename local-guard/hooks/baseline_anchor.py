#!/usr/bin/env python3
"""Signed/protected baseline/* Git tag anchor verifier (stdlib-only, zero exp-kit coupling)."""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import math
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

PROTECTED_KEYS = (
    "claim_id", "core_e2e_goal", "domain_redlines", "min_clusters", "alpha",
    "target_slices", "data_manifest", "ablation_policy", "anchor_type",
    "locked", "frozen_paths", "core_paths", "smoke_cmd", "smoke_import_pkg", "require_signed_tag",
)
VALID_ANCHOR_TYPES = frozenset({"reproduced", "local_baseline", "reported_unverified"})
GIT_COMMAND = ["git", "-c", "core.hooksPath=/dev/null", "--no-replace-objects"]
BASELINE_TAG_RE = re.compile(r"^baseline/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*$")
HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
SHA256SUM_LINE_RE = re.compile(r"^([0-9a-fA-F]{64}) ([ *])(.+)$")


def _git(repo: Path, *args: str) -> tuple[int, str, str]:
    env = {**os.environ, "GIT_NO_REPLACE_OBJECTS": "1"}
    p = subprocess.run(
        [*GIT_COMMAND, *args],
        cwd=repo, text=True, capture_output=True, encoding="utf-8", errors="replace", env=env, check=False,
    )
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def _git_bytes(repo: Path, *args: str) -> tuple[int, bytes, bytes]:
    env = {**os.environ, "GIT_NO_REPLACE_OBJECTS": "1"}
    p = subprocess.run([*GIT_COMMAND, *args], cwd=repo, capture_output=True, env=env, check=False)
    return p.returncode, p.stdout, p.stderr


def _fail(code: str, msg: str, tag: str | None = None, commit: str | None = None, **extra) -> dict:
    res = {
        "ok": False, "status": code, "tag": tag, "commit": commit,
        "anchor_line": f"Anchor: {tag or 'NONE'} ({code})", "core_e2e_goal": None,
        "domain_redlines": None, "frozen_paths": [], "core_paths": [], "effort_warning": None,
        "data_manifest_checked": 0, "anchor_type": None, "anchor_comparable": None,
        "probe": "fail" if code == "BASELINE_PROBE_FAILED" else "none", "error": f"{code}: {msg}",
    }
    res.update(extra)
    return res


def _valid_tag_name(tag: str) -> bool:
    return bool(BASELINE_TAG_RE.fullmatch(tag)) and ".." not in tag.split("/")


def _parse_json_obj(raw: str, label: str) -> tuple[dict | None, str | None]:
    return _parse_json_obj_no_dups(raw, label)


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


def _validate_contract(contract: dict) -> str | None:
    for key in ("locked", "passes", "require_signed_tag"):
        if key in contract and not isinstance(contract[key], bool):
            return f"{key} must be boolean"
    for key in ("core_paths", "frozen_paths"):
        _, error = _safe_rel_paths(contract.get(key), key)
        if error:
            return error
    if "smoke_cmd" in contract and not isinstance(contract["smoke_cmd"], str):
        return "smoke_cmd must be a string"
    if "smoke_import_pkg" in contract and (
        not isinstance(contract["smoke_import_pkg"], str)
        or not all(part.isidentifier() for part in contract["smoke_import_pkg"].split("."))
    ):
        return "smoke_import_pkg must be a Python module name"
    if "anchor_type" in contract and (
        not isinstance(contract["anchor_type"], str) or contract["anchor_type"] not in VALID_ANCHOR_TYPES
    ):
        return f"anchor_type must be one of {sorted(VALID_ANCHOR_TYPES)}"
    return None


def _exploration() -> dict:
    return {
        "ok": True, "status": "EXPLORATION", "tag": None, "commit": None,
        "anchor_line": "Anchor: NONE (exploration)", "core_e2e_goal": None, "domain_redlines": None,
        "frozen_paths": [], "core_paths": [], "effort_warning": None,
        "data_manifest_checked": 0, "anchor_type": None, "anchor_comparable": None,
        "probe": "none", "error": None,
    }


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


def _run_process_tree(cmd, *, cwd: Path, env: dict, timeout: float, shell: bool = False) -> subprocess.CompletedProcess:
    with subprocess.Popen(
        cmd, cwd=cwd, shell=shell, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=env, start_new_session=os.name != "nt",
    ) as proc:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                        capture_output=True, check=False, timeout=2,
                    )
                else:
                    os.killpg(proc.pid, signal.SIGKILL)
            except (OSError, subprocess.TimeoutExpired):
                pass
            if proc.poll() is None:
                proc.kill()
            try:
                proc.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                pass
            raise
        return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def _run_smoke_cmd(
    cmd: str, cwd: Path, timeout: int = 15, *, import_packages: tuple[str, ...] = (),
) -> tuple[int, str]:
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryDirectory(prefix="anchor_pycache_") as cache_dir:
        search_path = [str(cwd / "src"), str(cwd)]
        if inherited := os.environ.get("PYTHONPATH"):
            search_path.append(inherited)
        env = {
            **os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPYCACHEPREFIX": cache_dir,
            "PYTHONPATH": os.pathsep.join(search_path),
        }
        try:
            if import_packages:
                precheck = _run_process_tree(
                    [sys.executable, "-B", "-c", _IMPORT_CHECK, *import_packages],
                    cwd=cwd, env=env, timeout=min(5, timeout),
                )
                # Require completion as well as exit 0, since module initialization can exit early.
                if precheck.returncode != 0 or precheck.stdout.splitlines()[-1:] != [b"LOCAL_IMPORT_OK"]:
                    detail = precheck.stderr.decode("utf-8", errors="replace").strip()
                    return 1, f"smoke import check failed: {detail or import_packages}"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return -1, f"smoke_cmd timed out ({timeout}s): {cmd}"
            proc = _run_process_tree(cmd, cwd=cwd, env=env, timeout=remaining, shell=True)
        except subprocess.TimeoutExpired:
            return -1, f"smoke_cmd timed out ({timeout}s): {cmd}"
    output = (proc.stderr.strip() or proc.stdout.strip()).decode("utf-8", errors="replace")
    msg = (output or f"exit={proc.returncode}").splitlines()[-1][:160]
    return proc.returncode, msg


_IMPORT_CHECK = """
import importlib
import sys
from pathlib import Path

repo = Path.cwd().resolve()
for name in sys.argv[1:]:
    origin = getattr(importlib.import_module(name), "__file__", None)
    if not origin or not Path(origin).resolve().is_relative_to(repo):
        raise ImportError(f"{name} resolved outside {repo}: {origin}")
print("LOCAL_IMPORT_OK")
"""


def _smoke_import_packages(repo: Path, contract: dict, cmd: str) -> tuple[str, ...]:
    if name := contract.get("smoke_import_pkg"):
        return (name,)
    src = repo / "src"
    if not src.is_dir():
        return ()
    inherited = {
        Path(path).resolve() for path in os.environ.get("PYTHONPATH", "").split(os.pathsep) if path
    } - {repo, src}
    return tuple(
        pkg.name for pkg in sorted(src.iterdir())
        if (pkg / "__init__.py").is_file() and (
            re.search(rf"\b{re.escape(pkg.name)}\b", cmd)
            or any((entry / pkg.name / "__init__.py").is_file() or (entry / f"{pkg.name}.py").is_file() for entry in inherited)
        )
    )


_WIN_RESERVED_RE = re.compile(
    r"^(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9\u00b2\u00b3\u00b9])$",
    re.IGNORECASE,
)


def _is_win_reserved_segment(part: str) -> bool:
    stem = part.split(".", 1)[0].rstrip(" ")
    if _WIN_RESERVED_RE.fullmatch(stem):
        return True
    isreserved = getattr(os.path, "isreserved", None)
    return bool(isreserved is not None and isreserved(part))


def _is_link_or_reparse(path: Path) -> bool:
    if path.is_symlink():
        return True
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None and isjunction(path):
        return True
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return bool(getattr(st, "st_file_attributes", 0) & 0x400)


def _parse_json_obj_no_dups(raw: str, label: str) -> tuple[dict | None, str | None]:
    def _no_dup_pairs(pairs: list[tuple[str, object]]) -> dict:
        out: dict = {}
        for k, v in pairs:
            if k in out:
                raise ValueError(f"duplicate JSON key {k!r}")
            out[k] = v
        return out

    def _reject_const(token: str) -> object:
        raise ValueError(f"non-finite JSON constant {token!r}")

    def _parse_float(token: str) -> float:
        val = float(token)
        if not math.isfinite(val):
            raise ValueError(f"non-finite JSON float {token!r}")
        return val

    try:
        data = json.loads(
            raw.lstrip("\ufeff"),
            object_pairs_hook=_no_dup_pairs,
            parse_constant=_reject_const,
            parse_float=_parse_float,
        )
    except ValueError as exc:
        return None, f"invalid JSON in {label}: {exc}"
    return (data, None) if isinstance(data, dict) else (None, f"{label} must be a JSON object")


def _safe_manifest_entry_path(raw: object) -> tuple[str | None, str | None]:
    if not isinstance(raw, str) or not raw.strip():
        return None, "manifest entry path must be a non-empty string"
    if any(unicodedata.category(ch) == "Cc" for ch in raw):
        return None, f"manifest entry path contains control character: {raw!r}"
    if raw != raw.strip():
        return None, f"manifest entry path has leading/trailing whitespace: {raw!r}"
    if ":" in raw:
        return None, f"manifest entry path contains forbidden colon: {raw!r}"
    norm = raw.replace("\\", "/")
    if norm.startswith(("/", "-")) or norm.endswith("/") or "//" in norm:
        return None, f"manifest entry path is unsafe: {raw!r}"
    while norm.startswith("./"):
        norm = norm[2:]
    if not norm or norm.startswith(("/", "-")) or "//" in norm:
        return None, f"manifest entry path is unsafe: {raw!r}"
    parts = norm.split("/")
    for part in parts:
        if (
            not part
            or part in {".", ".."}
            or part != part.strip()
            or part.endswith(".")
            or _is_win_reserved_segment(part)
        ):
            return None, f"manifest entry path segment is unsafe: {raw!r}"
    p = Path(norm)
    if p.is_absolute() or any(part in {"", ".", ".."} for part in p.parts):
        return None, f"manifest entry path is unsafe: {raw!r}"
    return norm, None


def _parse_data_manifest(raw_bytes: bytes, manifest_rel: str) -> tuple[list[tuple[str, str]], str | None, str | None]:
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        return [], "BASELINE_CONTRACT_DRIFT", f"data_manifest '{manifest_rel}' is not valid UTF-8: {exc}"
    entries: list[tuple[str, str]] = []
    seen_cf: set[str] = set()
    if manifest_rel.lower().endswith(".json"):
        obj, err = _parse_json_obj_no_dups(text, manifest_rel)
        if err or obj is None:
            return [], "BASELINE_CONTRACT_DRIFT", err or "invalid JSON data_manifest"
        if set(obj.keys()) == {"files"} and isinstance(obj["files"], list):
            for idx, item in enumerate(obj["files"]):
                if not isinstance(item, dict) or set(item.keys()) != {"path", "sha256"}:
                    return [], "BASELINE_CONTRACT_DRIFT", f"data_manifest files[{idx}] must have exact keys path and sha256"
                norm, perr = _safe_manifest_entry_path(item["path"])
                if perr or norm is None:
                    return [], "DATA_MANIFEST_UNSAFE_PATH", perr or "unsafe manifest path"
                digest = item["sha256"]
                if not isinstance(digest, str) or not HEX64_RE.fullmatch(digest):
                    return [], "BASELINE_CONTRACT_DRIFT", f"invalid sha256 digest for {norm}"
                if norm.casefold() in seen_cf:
                    return [], "BASELINE_CONTRACT_DRIFT", f"duplicate path in data_manifest: {norm}"
                seen_cf.add(norm.casefold())
                entries.append((norm, digest.lower()))
        else:
            for raw_path, digest in obj.items():
                norm, perr = _safe_manifest_entry_path(raw_path)
                if perr or norm is None:
                    return [], "DATA_MANIFEST_UNSAFE_PATH", perr or "unsafe manifest path"
                if not isinstance(digest, str) or not HEX64_RE.fullmatch(digest):
                    return [], "BASELINE_CONTRACT_DRIFT", f"invalid sha256 digest for {norm}"
                if norm.casefold() in seen_cf:
                    return [], "BASELINE_CONTRACT_DRIFT", f"duplicate path in data_manifest: {norm}"
                seen_cf.add(norm.casefold())
                entries.append((norm, digest.lower()))
    else:
        for line_no, raw_line in enumerate(text.split("\n"), start=1):
            raw_line = raw_line.removesuffix("\r")
            if "\r" in raw_line:
                return [], "BASELINE_CONTRACT_DRIFT", f"bare CR in data_manifest line {line_no}"
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if raw_line.startswith("\\"):
                return [], "DATA_MANIFEST_UNSAFE_PATH", f"escaped sha256sum filename disallowed at line {line_no}"
            m = SHA256SUM_LINE_RE.fullmatch(raw_line)
            if not m:
                return [], "BASELINE_CONTRACT_DRIFT", f"malformed sha256sum line {line_no} in {manifest_rel}"
            digest, raw_path = m.group(1).lower(), m.group(3)
            norm, perr = _safe_manifest_entry_path(raw_path)
            if perr or norm is None:
                return [], "DATA_MANIFEST_UNSAFE_PATH", perr or "unsafe manifest path"
            if norm.casefold() in seen_cf:
                return [], "BASELINE_CONTRACT_DRIFT", f"duplicate path in data_manifest: {norm}"
            seen_cf.add(norm.casefold())
            entries.append((norm, digest))
    if not entries:
        return [], "BASELINE_CONTRACT_DRIFT", f"data_manifest '{manifest_rel}' must declare at least one file"
    return entries, None, None


def _open_and_hash_safe(
    root_resolved: Path, rel: str, *, root_fd: int | None = None
) -> tuple[str | None, tuple[int, int] | None, str | None, str | None]:
    parts = Path(rel).parts
    if os.name != "nt" and hasattr(os, "O_NOFOLLOW"):
        dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
        file_flags = (
            os.O_RDONLY
            | os.O_NOFOLLOW
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )
        cur_fd = None
        owns_cur = False
        file_fd = None
        try:
            if root_fd is not None:
                cur_fd = root_fd
                owns_cur = False
            else:
                cur_fd = os.open(
                    str(root_resolved),
                    os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0),
                )
                owns_cur = True
            for part in parts[:-1]:
                next_fd = os.open(part, dir_flags, dir_fd=cur_fd)
                if owns_cur:
                    os.close(cur_fd)
                cur_fd = next_fd
                owns_cur = True
            file_fd = os.open(parts[-1], file_flags, dir_fd=cur_fd)
            if owns_cur:
                os.close(cur_fd)
                cur_fd = None
                owns_cur = False
            st_fd = os.fstat(file_fd)
            if not stat.S_ISREG(st_fd.st_mode):
                os.close(file_fd)
                file_fd = None
                return None, None, "DATA_MANIFEST_MISSING", f"data_manifest entry is not a regular file: {rel}"
            h = hashlib.sha256()
            with os.fdopen(file_fd, "rb") as fh:
                file_fd = None
                while True:
                    chunk = fh.read(65536)
                    if not chunk:
                        break
                    h.update(chunk)
            return h.hexdigest(), (int(st_fd.st_dev), int(st_fd.st_ino)), None, None
        except FileNotFoundError:
            return None, None, "DATA_MANIFEST_MISSING", f"data_manifest file missing: {rel}"
        except OSError as exc:
            if getattr(exc, "errno", None) in {errno.ELOOP, errno.ENOTDIR}:
                return None, None, "DATA_MANIFEST_UNSAFE_PATH", f"symlink/unsafe component in data_manifest path: {rel}"
            return None, None, "DATA_MANIFEST_MISSING", f"cannot open data_manifest file {rel}: {exc}"
        finally:
            if owns_cur and cur_fd is not None:
                os.close(cur_fd)
            if file_fd is not None:
                os.close(file_fd)

    cur = root_resolved
    for part in parts:
        cur = cur / part
        if _is_link_or_reparse(cur):
            return None, None, "DATA_MANIFEST_UNSAFE_PATH", f"symlink/reparse point disallowed in data_manifest path: {rel}"
    try:
        st_lstat = os.lstat(cur)
    except FileNotFoundError:
        return None, None, "DATA_MANIFEST_MISSING", f"data_manifest file missing: {rel}"
    except OSError as exc:
        return None, None, "DATA_MANIFEST_MISSING", f"cannot stat data_manifest file {rel}: {exc}"
    if not stat.S_ISREG(st_lstat.st_mode):
        return None, None, "DATA_MANIFEST_MISSING", f"data_manifest entry is not a regular file: {rel}"
    try:
        resolved = cur.resolve()
    except OSError as exc:
        return None, None, "DATA_MANIFEST_UNSAFE_PATH", f"cannot resolve data_manifest file {rel}: {exc}"
    if not resolved.is_relative_to(root_resolved):
        return None, None, "DATA_MANIFEST_UNSAFE_PATH", f"data_manifest path escapes root: {rel}"
    file_fd = None
    try:
        file_fd = os.open(str(cur), os.O_RDONLY | getattr(os, "O_BINARY", 0))
        st_fd = os.fstat(file_fd)
        if not stat.S_ISREG(st_fd.st_mode):
            return None, None, "DATA_MANIFEST_MISSING", f"data_manifest entry is not a regular file: {rel}"
        if (st_fd.st_dev, st_fd.st_ino) != (st_lstat.st_dev, st_lstat.st_ino) or _is_link_or_reparse(cur):
            return None, None, "DATA_MANIFEST_UNSAFE_PATH", f"file identity changed during open (TOCTOU): {rel}"
        h = hashlib.sha256()
        with os.fdopen(file_fd, "rb") as fh:
            file_fd = None
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest(), (int(st_fd.st_dev), int(st_fd.st_ino)), None, None
    except OSError as exc:
        return None, None, "DATA_MANIFEST_MISSING", f"cannot read data_manifest file {rel}: {exc}"
    finally:
        if file_fd is not None:
            os.close(file_fd)


def _verify_data_manifest(
    repo: Path, sha: str, raw_manifest: object, frozen: list[str], data_root: str | Path | None = None
) -> tuple[int, str | None, str | None]:
    dm_rel, dm_err = _safe_manifest_entry_path(raw_manifest)
    if dm_err or not dm_rel or dm_rel.lower() == "contract.json":
        return 0, "BASELINE_CONTRACT_DRIFT", dm_err or f"invalid data_manifest path '{raw_manifest}'"
    non_contract = [p.rstrip("/") for p in frozen if p.rstrip("/").lower() != "contract.json"]
    if not any(dm_rel == px or dm_rel.startswith(px + "/") for px in non_contract):
        return 0, "BASELINE_CONTRACT_DRIFT", f"data_manifest '{dm_rel}' must be covered by frozen_paths"
    cur_dm = repo
    for part in Path(dm_rel).parts:
        cur_dm = cur_dm / part
        if _is_link_or_reparse(cur_dm):
            return 0, "DATA_MANIFEST_UNSAFE_PATH", f"symlink/reparse point disallowed for data_manifest '{dm_rel}'"
    rc_blob, blob_bytes, blob_err = _git_bytes(repo, "show", f"{sha}:{dm_rel}")
    if rc_blob != 0:
        return 0, "BASELINE_CONTRACT_DRIFT", f"data_manifest '{dm_rel}' missing in baseline tag: {blob_err.decode('utf-8', 'replace')}"
    entries, p_code, p_err = _parse_data_manifest(blob_bytes, dm_rel)
    if p_code:
        return 0, p_code, p_err

    if data_root is not None:
        if not str(data_root).strip():
            return 0, "DATA_MANIFEST_MISSING", "explicit data_root must not be empty"
        chosen_root: str | Path = data_root
    elif "BASELINE_DATA_ROOT" in os.environ:
        env_root = os.environ["BASELINE_DATA_ROOT"]
        if not env_root.strip():
            return 0, "DATA_MANIFEST_MISSING", "BASELINE_DATA_ROOT must not be empty"
        chosen_root = env_root
    else:
        chosen_root = repo
    root_path = Path(chosen_root)
    cur_r = root_path
    while True:
        if sys.platform == "darwin" and str(cur_r) in {"/var", "/tmp", "/etc"}:
            break
        if _is_link_or_reparse(cur_r):
            return 0, "DATA_MANIFEST_UNSAFE_PATH", f"symlink/reparse point disallowed in data_root: {cur_r}"
        if cur_r.parent == cur_r:
            break
        cur_r = cur_r.parent
    if not root_path.exists() or not root_path.is_dir():
        return 0, "DATA_MANIFEST_MISSING", f"data_root does not exist or is not a directory: {chosen_root}"
    root_resolved = root_path.resolve()

    root_fd: int | None = None
    if os.name != "nt" and hasattr(os, "O_NOFOLLOW"):
        try:
            st_root_lstat = os.lstat(root_resolved)
            root_fd = os.open(
                str(root_resolved),
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0),
            )
            st_root_fd = os.fstat(root_fd)
            if not stat.S_ISDIR(st_root_fd.st_mode) or (st_root_fd.st_dev, st_root_fd.st_ino) != (
                st_root_lstat.st_dev,
                st_root_lstat.st_ino,
            ):
                os.close(root_fd)
                return 0, "DATA_MANIFEST_UNSAFE_PATH", f"data_root changed during open: {chosen_root}"
        except OSError as exc:
            if root_fd is not None:
                os.close(root_fd)
            code = "DATA_MANIFEST_UNSAFE_PATH" if getattr(exc, "errno", None) in {errno.ELOOP, errno.ENOTDIR} else "DATA_MANIFEST_MISSING"
            return 0, code, f"unsafe or unreadable data_root {chosen_root}: {exc}"

    seen_identities: set[tuple[int, int]] = set()
    try:
        for rel, expected_sha in entries:
            actual_sha, ident, err_code, err_msg = _open_and_hash_safe(root_resolved, rel, root_fd=root_fd)
            if err_code or actual_sha is None or ident is None:
                return 0, err_code or "DATA_MANIFEST_MISSING", err_msg or f"failed verifying {rel}"
            if ident in seen_identities:
                return 0, "BASELINE_CONTRACT_DRIFT", f"duplicate underlying file identity in data_manifest: {rel}"
            seen_identities.add(ident)
            if actual_sha != expected_sha:
                return 0, "DATA_MANIFEST_MISMATCH", f"sha256 mismatch for {rel}: expected {expected_sha[:12]}, got {actual_sha[:12]}"
    finally:
        if root_fd is not None:
            os.close(root_fd)
    return len(entries), None, None


def verify_baseline_anchor(
    repo_dir: str | Path,
    tag: str | None = None,
    run_smoke: bool = True,
    require_signed: bool = False,
    data_root: str | Path | None = None,
    timeout: int = 15,
    *,
    integration_base: str | None = None,
) -> dict:
    if timeout <= 0:
        raise ValueError("timeout must be positive")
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
    custom_rep = os.environ.get("GIT_REPLACE_REF_BASE", "").strip()
    if custom_rep:
        crc, cout, _ = _git(repo, "for-each-ref", custom_rep)
        if crc != 0 or cout:
            return _fail("BASELINE_REPLACE_REF", f"custom GIT_REPLACE_REF_BASE refs detected: {custom_rep}")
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
        base_ref = integration_base or "HEAD"
        rc, sha, err = _git(repo, "rev-parse", "--verify", f"{base_ref}^{{commit}}")
        if rc != 0:
            if integration_base or (repo / "contract.json").exists() or _is_link_or_reparse(repo / "contract.json"):
                return _fail("BASELINE_GIT_ERROR", f"cannot resolve {base_ref}: {err}")
            return _exploration()
        rc, entry, err = _git(repo, "ls-tree", sha, "--", "contract.json")
        if rc != 0:
            return _fail("BASELINE_GIT_ERROR", f"cannot inspect {base_ref}:contract.json: {err}")
        tag_c = None
        if entry:
            if not entry.startswith(("100644 blob ", "100755 blob ")):
                return _fail("BASELINE_CONTRACT_DRIFT", f"{base_ref}:contract.json must be a regular file", commit=sha)
            rc, raw_base, err = _git(repo, "show", f"{sha}:contract.json")
            if rc != 0:
                return _fail("BASELINE_CONTRACT_DRIFT", f"cannot read {base_ref}:contract.json: {err}", commit=sha)
            tag_c, parse_error = _parse_json_obj(raw_base, f"{sha}:contract.json")
            if parse_error or tag_c is None:
                return _fail("BASELINE_CONTRACT_DRIFT", parse_error or "invalid committed contract", commit=sha)
        elif integration_base:
            return _fail("BASELINE_CONTRACT_DRIFT", f"missing {base_ref}:contract.json", commit=sha)
        full_ref = base_ref
    else:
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
    if tag_c is None and not wt_path.exists() and not _is_link_or_reparse(wt_path):
        return _exploration()
    if _is_link_or_reparse(wt_path) or not wt_path.is_file():
        return _fail("BASELINE_CONTRACT_DRIFT", "working-tree contract.json is missing or symlink", active_tag, sha)
    try:
        wt_c, werr = _parse_json_obj(wt_path.read_text(encoding="utf-8-sig"), "working-tree contract.json")
    except (OSError, UnicodeError) as exc:
        return _fail("BASELINE_CONTRACT_DRIFT", f"cannot read working-tree contract.json: {exc}", active_tag, sha)
    if werr or wt_c is None:
        return _fail("BASELINE_CONTRACT_DRIFT", werr or "invalid working-tree contract", active_tag, sha)
    if error := _validate_contract(wt_c):
        return _fail("BASELINE_CONTRACT_DRIFT", error, active_tag, sha)
    if tag_c is None:
        tag_c = wt_c
    if not active_tag and tag_c.get("require_signed_tag") is True:
        return _fail("BASELINE_TAG_MISSING", "contract requires a signed baseline/* tag")
    if not active_tag and not any(
        wt_c.get(key) or tag_c.get(key)
        for key in ("locked", "frozen_paths", "core_paths", "smoke_cmd", "data_manifest", "require_signed_tag", "anchor_type")
    ):
        return _exploration()
    drifted = [
        k for k in PROTECTED_KEYS
        if (k in tag_c) != (k in wt_c) or (k in tag_c and not _strict_json_equal(tag_c[k], wt_c[k]))
    ]
    if drifted:
        return _fail("BASELINE_CONTRACT_DRIFT", f"protected keys changed vs {full_ref}: {drifted}", active_tag, sha)

    frozen, ferr = _safe_rel_paths(tag_c.get("frozen_paths"), "frozen_paths")
    core_paths, cerr = _safe_rel_paths(tag_c.get("core_paths"), "core_paths")
    if ferr or cerr:
        return _fail("BASELINE_CONTRACT_DRIFT", ferr or cerr or "invalid paths", active_tag, sha)
    non_contract = [p for p in frozen if p.lower() != "contract.json"]
    if non_contract:
        drift_err = _verify_frozen_paths(repo, sha, non_contract)
        if drift_err:
            return _fail("BASELINE_DRIFT", drift_err, active_tag, sha)

    dm_count = 0
    if "data_manifest" in tag_c:
        dm_count, dm_code, dm_err = _verify_data_manifest(repo, sha, tag_c["data_manifest"], frozen, data_root=data_root)
        if dm_code:
            return _fail(dm_code, dm_err or "data_manifest verification failed", active_tag, sha)

    anchor_type = tag_c.get("anchor_type")
    anchor_comparable = None if anchor_type is None else (anchor_type != "reported_unverified")
    meta = {
        "core_e2e_goal": tag_c.get("core_e2e_goal"), "domain_redlines": tag_c.get("domain_redlines"),
        "frozen_paths": frozen, "core_paths": core_paths,
        "effort_warning": _core_effort_warning(repo, sha, active_tag, core_paths) if active_tag else None,
        "data_manifest_checked": dm_count,
        "anchor_type": anchor_type, "anchor_comparable": anchor_comparable,
    }
    smoke_cmd = tag_c.get("smoke_cmd", "").strip()
    if active_tag and not smoke_cmd:
        return _fail("BASELINE_SMOKE_MISSING", f"{full_ref}:contract.json must declare a non-empty smoke_cmd (<=15s E2E/golden check)", active_tag, sha, **meta)
    if not smoke_cmd:
        probe = "none"
    elif not run_smoke:
        probe = "skip(no-smoke)"
    else:
        src, smsg = _run_smoke_cmd(
            smoke_cmd, repo, timeout=timeout, import_packages=_smoke_import_packages(repo, tag_c, smoke_cmd),
        )
        if src != 0:
            return _fail("BASELINE_PROBE_FAILED", f"smoke_cmd failed (rc={src}): {smsg}", active_tag, sha, **meta)
        probe = "pass"
    data_sfx = f" | data=ok({dm_count})" if dm_count > 0 else ""
    type_sfx = f" | anchor_type={anchor_type}" if anchor_type is not None else ""
    return {
        "ok": True, "status": "PASS", "tag": active_tag, "commit": sha,
        "anchor_line": f"Anchor: {active_tag or full_ref}@{sha[:7]} | frozen=ok | probe={probe}{data_sfx}{type_sfx}",
        "probe": probe, "error": None, **meta,
    }


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--tag", default=None)
    ap.add_argument("--data-root", default=None)
    ap.add_argument("--timeout", type=int, default=15, help="Smoke probe budget in seconds")
    ap.add_argument("--integration-base", default=None, help="Pinned integration commit for untagged verification")
    ap.add_argument("--no-smoke", action="store_true")
    ap.add_argument("--require-signed", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    if args.timeout <= 0:
        ap.error("--timeout must be positive")
    if args.integration_base and not re.fullmatch(r"[0-9a-fA-F]{40}", args.integration_base):
        ap.error("--integration-base must be a full commit SHA")
    res = verify_baseline_anchor(
        args.repo, tag=args.tag, run_smoke=not args.no_smoke,
        require_signed=args.require_signed, data_root=args.data_root,
        timeout=args.timeout, integration_base=args.integration_base,
    )
    print(json.dumps(res, ensure_ascii=False) if args.json else (res["anchor_line"] if res["ok"] else res["error"]), file=sys.stdout if (args.json or res["ok"]) else sys.stderr)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
