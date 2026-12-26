#!/usr/bin/env python3
"""Execution-based verification runner producing tamper-evident VERIFY_RECEIPT.json (stdlib-only)."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path, PureWindowsPath

SCHEMA_VERSION = "verify_receipt_v1"
BLOCKED_SCHEMA_VERSION = "blocked_v1"
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
GIT_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$", re.IGNORECASE)
WIN_RESERVED_RE = re.compile(r"^(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])$", re.IGNORECASE)
VALID_BLOCKED_REASONS = frozenset(
    {"MISSING_TRUTH", "MISSING_ACCESS", "CONTRACT_CONTRADICTION", "ANCHOR_IRREPRODUCIBLE", "BUDGET_EXCEEDED"}
)
ALLOWED_BLOCKED_KEYS = frozenset(
    {"schema", "reason_code", "missing_object", "owner", "unblock_condition", "repro_argv", "repro_cwd", "expected_exit_codes"}
)
GIT_STRIP_ENV = frozenset(
    {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"}
)

FORBIDDEN_SHELLS = frozenset(
    {"sh", "bash", "zsh", "dash", "fish", "ksh", "csh", "tcsh", "cmd", "powershell", "pwsh"}
)
INTERPRETER_PREFIXES = ("python", "py", "node", "deno", "bun", "perl", "ruby", "php")
GLOBAL_FORBIDDEN_FLAGS = frozenset({"-command", "--command", "-encodedcommand", "-enc", "/c", "/k", "--eval"})
STRIP_ENV_VARS = ("PYTEST_ADDOPTS", "PYTHONWARNINGS")
REQUIRED_RECEIPT_KEYS = frozenset(
    {
        "schema",
        "git_head",
        "argv",
        "red_argv",
        "exit_code",
        "red_exit_code",
        "passed",
        "duration_ms",
        "stdout_sha256",
        "stderr_sha256",
        "tests_collected",
        "tests_passed",
        "tests_failed",
        "tests_errors",
        "receipt_sha256",
    }
)


def _exe_stem(exe: str) -> str:
    name = PureWindowsPath(exe.replace("/", "\\")).name.rstrip(". ").lower()
    for ext in (".exe", ".cmd", ".bat", ".com"):
        if name.endswith(ext):
            name = name[: -len(ext)].rstrip(". ")
            break
    return name


LAUNCHER_RUN_SUBCMDS = frozenset(
    {"uv", "conda", "mamba", "micromamba", "poetry", "pdm", "hatch", "pipenv", "pixi", "pipx"}
)
LAUNCHER_VALUE_OPTS = frozenset(
    {
        "-p",
        "--python",
        "-c",
        "-C",
        "--directory",
        "--project",
        "--package",
        "--with",
        "--with-editable",
        "--with-requirements",
        "--extra",
        "--group",
        "--env-file",
        "--from",
        "--index",
        "--default-index",
        "--find-links",
        "--cache-dir",
        "--config-file",
        "--script",
        "-n",
        "--name",
        "--prefix",
        "-e",
        "--environment",
        "-u",
        "--unset",
        "--chdir",
    }
)
ENV_FORBIDDEN_FLAGS = frozenset({"-s", "--split-string"})


def _unwrap_launcher_argv(argv: list[str]) -> list[str]:
    """Unwrap common CLI launcher wrappers (uv run, env, conda run, poetry run, uvx, npx) to the inner command."""
    cur = list(argv)
    for _ in range(6):
        if not cur:
            break
        stem = _exe_stem(cur[0])
        if stem == "env":
            idx = 1
            while idx < len(cur):
                tok = cur[idx]
                if tok == "--":
                    idx += 1
                    break
                low = tok.lower()
                if low.split("=", 1)[0] in ENV_FORBIDDEN_FLAGS:
                    raise ValueError(f"FORBIDDEN_EVAL_FLAG: refusing env split-string flag '{tok}'")
                if tok.startswith("-"):
                    idx += 2 if (low in {"-u", "--unset", "-c", "--chdir"} and "=" not in tok) else 1
                    continue
                if "=" in tok and not tok.startswith("="):
                    idx += 1
                    continue
                break
            if idx < len(cur):
                cur = cur[idx:]
                continue
            break
        if stem in LAUNCHER_RUN_SUBCMDS:
            idx = 1
            saw_run = False
            while idx < len(cur):
                tok = cur[idx]
                if tok == "--":
                    idx += 1
                    break
                if not saw_run and tok == "run":
                    saw_run = True
                    idx += 1
                    continue
                if saw_run and tok in {"-m", "--module"} and idx + 1 < len(cur):
                    return ["python", "-m", *cur[idx + 1 :]]
                if tok.startswith("-"):
                    flag = tok.split("=", 1)[0]
                    idx += 2 if ("=" not in tok and flag in LAUNCHER_VALUE_OPTS) else 1
                    continue
                if saw_run:
                    break
                return cur
            if saw_run and idx < len(cur):
                cur = cur[idx:]
                continue
            break
        if stem in {"uvx", "npx"}:
            idx = 1
            while idx < len(cur):
                tok = cur[idx]
                if tok == "--":
                    idx += 1
                    break
                if tok.startswith("-"):
                    flag = tok.split("=", 1)[0]
                    idx += 2 if ("=" not in tok and flag in LAUNCHER_VALUE_OPTS) else 1
                    continue
                break
            if idx < len(cur):
                cur = cur[idx:]
                continue
            break
        break
    return cur


def _is_python_stem(stem: str) -> bool:
    return stem == "py" or stem == "python" or bool(re.fullmatch(r"python\d+(?:\.\d+)*", stem)) or bool(
        re.fullmatch(r"py\d+(?:\.\d+)*", stem)
    )


def _is_interpreter_stem(stem: str) -> bool:
    return _is_python_stem(stem) or any(
        stem == p or bool(re.fullmatch(rf"{p}\d+(?:\.\d+)*", stem)) for p in INTERPRETER_PREFIXES[2:]
    )


def _validate_single_argv(argv: list[str], label: str) -> None:
    stem = _exe_stem(argv[0])
    if stem in FORBIDDEN_SHELLS:
        raise ValueError(
            f"FORBIDDEN_SHELL: refusing raw shell executable '{argv[0]}' in {label}; "
            "invoke structured executables or version-controlled .py scripts directly."
        )
    for arg in argv[1:]:
        low = arg.lower()
        flag_name = low.split("=", 1)[0]
        if flag_name in GLOBAL_FORBIDDEN_FLAGS:
            raise ValueError(f"FORBIDDEN_EVAL_FLAG: refusing shell/eval flag '{arg}' in {label}")
    if _is_interpreter_stem(stem):
        idx = 1
        while idx < len(argv):
            tok = argv[idx]
            if tok == "--":
                break
            if tok in {"-X", "-W", "--check-hash-based-pycs"}:
                idx += 2
                continue
            if tok == "-m" or (tok.startswith("-m") and len(tok) > 2):
                break
            if tok in {"-c", "-e"} or (
                tok.startswith("-")
                and not tok.startswith("--")
                and ("c" in tok[1:] or "e" in tok[1:])
            ):
                raise ValueError(f"FORBIDDEN_INLINE_EVAL: refusing inline eval flag '{tok}' in {label}")
            if tok.startswith("-"):
                idx += 1
                continue
            break


def _validate_argv(argv: list[str], label: str = "argv") -> None:
    if not isinstance(argv, list) or not argv or not all(isinstance(x, str) and x for x in argv):
        raise ValueError(f"INVALID_ARGV: {label} must be a non-empty list of non-empty strings")
    _validate_single_argv(argv, label)
    unwrapped = _unwrap_launcher_argv(argv)
    if unwrapped != argv:
        _validate_single_argv(unwrapped, label)


def _is_pytest_argv(argv: list[str]) -> bool:
    if not argv:
        return False
    try:
        target = _unwrap_launcher_argv(argv)
    except ValueError:
        return False
    if not target:
        return False
    stem = _exe_stem(target[0])
    if stem in {"pytest", "py.test"} or stem.startswith("pytest-"):
        return True
    if not _is_python_stem(stem):
        return False
    idx = 1
    while idx < len(target):
        tok = target[idx]
        if tok == "--":
            return False
        if tok in {"-X", "-W", "--check-hash-based-pycs"}:
            idx += 2
            continue
        if tok == "-m" and idx + 1 < len(target):
            return target[idx + 1].lower() == "pytest"
        if tok.startswith("-m") and len(tok) > 2:
            return tok[2:].lower() == "pytest"
        if tok.startswith("-"):
            idx += 1
            continue
        return False
    return False


def _has_no_cacheprovider(argv: list[str]) -> bool:
    for idx, tok in enumerate(argv):
        if tok == "-pno:cacheprovider":
            return True
        if tok == "-p" and idx + 1 < len(argv) and argv[idx + 1] == "no:cacheprovider":
            return True
    return False


def _clean_child_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in STRIP_ENV_VARS}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _is_link_or_reparse(path: Path) -> bool:
    isj = getattr(os.path, "isjunction", None)
    if path.is_symlink() or (isj is not None and isj(path)):
        return True
    try:
        return bool(getattr(os.lstat(path), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False


def _has_link_or_reparse(path: Path, base: Path | None = None) -> bool:
    raw = path if path.is_absolute() else (Path.cwd() / path)
    raw_parts = raw.parts
    norm = (lambda ps: tuple(p.casefold() for p in ps)) if os.name == "nt" else (lambda ps: ps)
    cur: Path = Path(raw.anchor) if raw.anchor else Path(".")
    start = 1 if raw.anchor else 0
    temp_roots = (Path(tempfile.gettempdir()), Path(tempfile.gettempdir()).resolve())
    base_abs = Path(os.path.abspath(base)) if base is not None else None
    cwd_abs = Path(os.path.abspath(Path.cwd()))
    checked_roots = {r for r in (base_abs, cwd_abs) if r is not None}
    for root_cand in (*temp_roots, *(r for r in (base_abs, cwd_abs) if r is not None)):
        rp = root_cand.parts
        if len(raw_parts) >= len(rp) and norm(raw_parts[: len(rp)]) == norm(rp):
            cur, start = Path(*raw_parts[: len(rp)]), len(rp)
            if root_cand in checked_roots and _is_link_or_reparse(cur):
                return True
            break
    posix_os_links = {"/var", "/tmp", "/etc", "/bin", "/sbin", "/lib", "/lib64"}
    for part in raw_parts[start:]:
        if part == ".":
            continue
        cur = cur.parent if part == ".." else (cur / part)
        if os.name != "nt" and str(cur) in posix_os_links:
            continue
        if _is_link_or_reparse(cur):
            return True
    return False


def _parse_safe_relpath(raw: object, *, allow_dot: bool = False, posix_only: bool = False) -> tuple[str, ...] | None:
    if not isinstance(raw, str) or not raw or raw != raw.strip() or "\x00" in raw:
        return None
    if (posix_only and "\\" in raw) or raw.startswith("~") or ":" in raw or PureWindowsPath(raw).anchor:
        return None
    norm = raw.replace("\\", "/")
    if norm.startswith("/"):
        return None
    parts: list[str] = []
    for seg in norm.split("/"):
        if seg == "" and (not posix_only and parts):
            continue
        if seg == "." and not posix_only:
            continue
        if seg in ("", ".", "..") or seg.endswith((".", " ")) or WIN_RESERVED_RE.fullmatch(seg.split(".", 1)[0].rstrip(" ")):
            return None
        parts.append(seg)
    return tuple(parts) if parts else (() if (allow_dot and norm.rstrip("/") in {".", "./"}) else None)


def _resolve_contained_path(
    raw: str, base_cwd: Path, *, allow_dot: bool = False, anchor_cwd: Path | None = None
) -> tuple[str, Path] | None:
    root = (anchor_cwd or base_cwd).resolve()
    parts = _parse_safe_relpath(raw, allow_dot=allow_dot)
    if parts is None or _has_link_or_reparse(base_cwd, root):
        return None
    cur = base_cwd
    for part in parts:
        cur = cur / part
        if _is_link_or_reparse(cur):
            return None
    try:
        if not cur.resolve().is_relative_to(root):
            return None
    except (OSError, ValueError):
        return None
    return ("/".join(parts) if parts else ".", cur)


def _git_run(cwd: Path, *args: str) -> tuple[int, bytes]:
    env = {k: v for k, v in os.environ.items() if k not in GIT_STRIP_ENV}
    try:
        proc = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", *args], cwd=cwd, capture_output=True, env=env, timeout=5.0, check=False
        )
        return proc.returncode, proc.stdout
    except (OSError, subprocess.TimeoutExpired):
        return 127, b""


def _probe_git_head(cwd: Path) -> str | None:
    rc, raw = _git_run(cwd, "rev-parse", "HEAD")
    sha = raw.decode("utf-8", errors="replace").strip() if rc == 0 else ""
    return sha if GIT_SHA_RE.fullmatch(sha) else None


def _probe_git_top(cwd: Path) -> Path | None:
    rc, raw = _git_run(cwd, "rev-parse", "--show-toplevel")
    top = raw.decode("utf-8", errors="replace").strip() if rc == 0 else ""
    return Path(top).resolve() if top else None


def _check_git_clean(git_top: Path, allowed_untracked: set[str]) -> bool:
    rc, raw = _git_run(git_top, "status", "--porcelain", "-z", "--untracked-files=all")
    if rc != 0:
        return False
    tokens, idx = raw.split(b"\x00"), 0
    while idx < len(tokens):
        tok = tokens[idx]
        idx += 1
        if not tok:
            continue
        text = tok.decode("utf-8", errors="surrogateescape")
        if len(text) < 4:
            return False
        status, rel_path = text[:2], text[3:]
        if "R" in status or "C" in status:
            idx += 1
        if status != "??" or rel_path not in allowed_untracked:
            return False
    return True


def _rel_to_git_top(path: Path, git_top: Path) -> str | None:
    try:
        return path.resolve().relative_to(git_top).as_posix()
    except (OSError, ValueError):
        return None


def _parse_junit_xml(xml_path: Path) -> tuple[int, int, int, int] | None:
    if not xml_path.is_file():
        return None
    try:
        tree = ET.parse(xml_path)
    except (OSError, ET.ParseError):
        return None
    root = tree.getroot()
    if root.tag == "testsuite":
        suites = [root]
    elif root.tag == "testsuites":
        suites = list(root.findall("testsuite"))
    else:
        return None
    collected = 0
    failed = 0
    errors = 0
    skipped = 0
    for suite in suites:
        collected += int(suite.attrib.get("tests", "0"))
        failed += int(suite.attrib.get("failures", "0"))
        errors += int(suite.attrib.get("errors", "0"))
        skipped += int(suite.attrib.get("skipped", "0"))
    passed = max(0, collected - failed - errors - skipped)
    return collected, passed, failed, errors


def _run_structured(
    argv: list[str], cwd: Path, timeout: float, *, junit_path: Path | None = None
) -> tuple[int, bytes, bytes, int, str | None]:
    exec_argv = list(argv)
    if _is_pytest_argv(exec_argv):
        if not _has_no_cacheprovider(exec_argv):
            exec_argv.extend(["-p", "no:cacheprovider"])
        if junit_path is not None:
            exec_argv.append(f"--junitxml={junit_path}")
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            exec_argv,
            cwd=cwd,
            env=_clean_child_env(),
            capture_output=True,
            timeout=timeout,
            shell=False,
            check=False,
        )
        duration_ms = round((time.monotonic() - t0) * 1000)
        return proc.returncode, proc.stdout, proc.stderr, max(0, duration_ms), None
    except FileNotFoundError as exc:
        duration_ms = round((time.monotonic() - t0) * 1000)
        msg = str(exc)
        return 127, b"", msg.encode("utf-8", errors="replace"), max(0, duration_ms), msg
    except OSError as exc:
        duration_ms = round((time.monotonic() - t0) * 1000)
        msg = str(exc)
        return 126, b"", msg.encode("utf-8", errors="replace"), max(0, duration_ms), msg
    except subprocess.TimeoutExpired as exc:
        duration_ms = round((time.monotonic() - t0) * 1000)
        out = exc.stdout if isinstance(exc.stdout, bytes) else (exc.stdout or "").encode("utf-8", errors="replace")
        err = exc.stderr if isinstance(exc.stderr, bytes) else (exc.stderr or "").encode("utf-8", errors="replace")
        return 124, out, err, max(0, duration_ms), None


def _compute_receipt_sha256(payload_without_hash: dict) -> str:
    canonical = json.dumps(
        payload_without_hash, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _parse_json_no_dups(raw: str) -> object:
    def _hook(pairs: list[tuple[str, object]]) -> dict:
        out: dict = {}
        for k, v in pairs:
            if k in out:
                raise ValueError(f"duplicate JSON key: {k!r}")
            out[k] = v
        return out

    return json.loads(raw, object_pairs_hook=_hook)


def _validate_digest_map(val: object, label: str) -> str | None:
    if not isinstance(val, dict):
        return f"{label} must be an object mapping relative paths to sha256 digests"
    for k, v in val.items():
        if _parse_safe_relpath(k, posix_only=True) is None:
            return f"{label} contains unsafe path: {k!r}"
        if not isinstance(v, str) or SHA256_HEX_RE.fullmatch(v) is None:
            return f"{label}[{k!r}] has invalid sha256 digest"
    return None


def verify_receipt_file(
    path: Path,
    *,
    require_passed: bool = True,
    expected_contract_sha: str | None = None,
    check_files_cwd: Path | None = None,
) -> tuple[bool, str]:
    """Verify canonical integrity and (by default) passing verdict of a VERIFY_RECEIPT.json file."""
    p = Path(path)
    if _has_link_or_reparse(p, check_files_cwd):
        return False, "receipt path must not traverse a symlink or junction"
    if not p.is_file():
        return False, f"receipt file not found: {p}"
    try:
        raw = p.read_bytes().decode("utf-8")
        data = _parse_json_no_dups(raw)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return False, f"invalid receipt JSON: {exc}"
    if not isinstance(data, dict):
        return False, "receipt JSON root must be an object"
    missing = sorted(REQUIRED_RECEIPT_KEYS - set(data.keys()))
    if missing:
        return False, f"missing required receipt fields: {', '.join(missing)}"
    if data.get("schema") != SCHEMA_VERSION:
        return False, f"unsupported receipt schema: {data.get('schema')!r}"
    receipt_sha = data.get("receipt_sha256")
    if not isinstance(receipt_sha, str) or SHA256_HEX_RE.fullmatch(receipt_sha) is None:
        return False, "invalid receipt_sha256 format"
    for digest_key in ("stdout_sha256", "stderr_sha256"):
        val = data.get(digest_key)
        if not isinstance(val, str) or SHA256_HEX_RE.fullmatch(val) is None:
            return False, f"invalid {digest_key} format"
    csha = data.get("contract_sha256")
    if "contract_sha256" in data and (not isinstance(csha, str) or SHA256_HEX_RE.fullmatch(csha) is None):
        return False, "invalid contract_sha256 format"
    if expected_contract_sha is not None:
        exp_norm = expected_contract_sha.strip().lower()
        if SHA256_HEX_RE.fullmatch(exp_norm) is None:
            return False, "invalid expected_contract_sha format"
        if csha != exp_norm:
            return False, f"contract_sha256 mismatch (expected {exp_norm}, got {csha!r})"
    if "git_clean" in data:
        if not isinstance(data["git_clean"], bool):
            return False, "git_clean must be a boolean"
        if require_passed and data["git_clean"] is not True:
            return False, "receipt git_clean is False"
    for field in ("inputs", "artifacts"):
        if field in data and (err := _validate_digest_map(data[field], field)):
            return False, err
    exit_code = data.get("exit_code")
    if not isinstance(exit_code, int) or isinstance(exit_code, bool):
        return False, "exit_code must be an integer"
    passed = data.get("passed")
    if not isinstance(passed, bool):
        return False, "passed must be a boolean"
    red_exit_code = data.get("red_exit_code")
    if red_exit_code is not None and (not isinstance(red_exit_code, int) or isinstance(red_exit_code, bool)):
        return False, "red_exit_code must be null or an integer"
    dur = data.get("duration_ms")
    if not isinstance(dur, (int, float)) or isinstance(dur, bool) or dur < 0:
        return False, "duration_ms must be a non-negative number"
    argv = data.get("argv")
    if not isinstance(argv, list) or not argv or not all(isinstance(x, str) and x for x in argv):
        return False, "argv must be a non-empty list of strings"

    payload_without_hash = {k: v for k, v in data.items() if k != "receipt_sha256"}
    expected_sha = _compute_receipt_sha256(payload_without_hash)
    if receipt_sha != expected_sha:
        return False, f"receipt_sha256 mismatch (expected {expected_sha}, got {receipt_sha})"
    if require_passed:
        if not passed or exit_code != 0:
            return False, f"receipt did not pass (passed={passed!r}, exit_code={exit_code!r})"
        if red_exit_code is not None and red_exit_code == 0:
            return False, "receipt red_exit_code is 0 (vacuous Red-to-Green check)"
    if check_files_cwd is not None:
        base = Path(check_files_cwd).resolve()
        for field in ("inputs", "artifacts"):
            mapping = data.get(field)
            if not isinstance(mapping, dict):
                continue
            for rel_p, exp_hex in mapping.items():
                pair = _resolve_contained_path(rel_p, base)
                if pair is None or not pair[1].is_file():
                    return False, f"{field} file missing or unsafe: {rel_p}"
                try:
                    actual_hex = hashlib.sha256(pair[1].read_bytes()).hexdigest()
                except OSError as exc:
                    return False, f"cannot read {field} file {rel_p}: {exc}"
                if actual_hex != exp_hex:
                    return False, f"{field} sha256 mismatch for {rel_p}"
    return True, "OK"


def _resolve_contained_script(script_arg: str, exec_cwd: Path, base_cwd: Path) -> Path | None:
    if not script_arg or script_arg == "-":
        return None
    cand = Path(script_arg)
    if cand.is_absolute():
        if _has_link_or_reparse(cand, base_cwd):
            return None
        try:
            if not cand.resolve().is_relative_to(base_cwd.resolve()):
                return None
        except (OSError, ValueError):
            return None
        return cand if cand.is_file() else None
    pair = _resolve_contained_path(script_arg, exec_cwd, anchor_cwd=base_cwd)
    return pair[1] if (pair is not None and pair[1].is_file()) else None


def verify_blocked_file(path: Path, *, cwd: Path | None = None, timeout: float = 30.0) -> tuple[bool, str]:
    """Validate BLOCKED.json schema, containment, and runtime reproduction of the failure."""
    base_cwd = Path(cwd).resolve() if cwd is not None else Path.cwd().resolve()
    if not base_cwd.is_dir():
        return False, f"INVALID_CWD: {base_cwd} is not an existing directory"
    p = Path(path)
    if _has_link_or_reparse(p, base_cwd):
        return False, f"BLOCKED_UNSAFE_PATH: blocked file traverses symlink/junction: {p}"
    if not p.is_file():
        return False, f"BLOCKED_NOT_FOUND: {p}"
    try:
        data = _parse_json_no_dups(p.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return False, f"BLOCKED_INVALID_JSON: {exc}"
    if not isinstance(data, dict):
        return False, "BLOCKED_INVALID_SCHEMA: root must be a JSON object"
    extra_keys = sorted(set(data.keys()) - ALLOWED_BLOCKED_KEYS)
    if extra_keys:
        return False, f"BLOCKED_UNKNOWN_KEYS: {', '.join(extra_keys)}"
    if data.get("schema") != BLOCKED_SCHEMA_VERSION:
        return False, f"BLOCKED_INVALID_SCHEMA: expected {BLOCKED_SCHEMA_VERSION!r}, got {data.get('schema')!r}"
    reason = data.get("reason_code")
    if not isinstance(reason, str) or reason not in VALID_BLOCKED_REASONS:
        return False, f"BLOCKED_INVALID_REASON: {reason!r}"
    for key in ("missing_object", "owner", "unblock_condition"):
        val = data.get(key)
        if not isinstance(val, str) or not val.strip():
            return False, f"BLOCKED_MISSING_FIELD: {key} must be a non-empty string"
    repro_cwd_raw = data.get("repro_cwd", ".")
    if not isinstance(repro_cwd_raw, str):
        return False, "BLOCKED_INVALID_REPRO_CWD: repro_cwd must be a string"
    cwd_pair = _resolve_contained_path(repro_cwd_raw, base_cwd, allow_dot=True)
    if cwd_pair is None or not cwd_pair[1].is_dir():
        return False, f"BLOCKED_INVALID_REPRO_CWD: unsafe or missing repro_cwd {repro_cwd_raw!r}"
    exec_cwd = cwd_pair[1]
    expected_codes = data.get("expected_exit_codes")
    if expected_codes is not None and (
        not isinstance(expected_codes, list)
        or not expected_codes
        or not all(type(c) is int and 1 <= c <= 255 and c != 124 for c in expected_codes)
    ):
        return False, "BLOCKED_INVALID_EXPECTED_CODES: must be non-empty list of ints in 1..255 excluding 124"
    repro_argv = data.get("repro_argv")
    try:
        _validate_argv(repro_argv, "repro_argv")
        unwrapped = _unwrap_launcher_argv(repro_argv)
    except ValueError as exc:
        return False, str(exc)
    if _is_python_stem(_exe_stem(unwrapped[0])):
        idx, is_mod = 1, False
        while idx < len(unwrapped):
            tok = unwrapped[idx]
            if tok == "--":
                idx += 1
                break
            if tok in {"-X", "-W", "--check-hash-based-pycs"}:
                idx += 2
                continue
            if tok == "-m" or (tok.startswith("-m") and len(tok) > 2):
                is_mod = True
                break
            if tok.startswith("-") and tok != "-":
                idx += 1
                continue
            break
        if not is_mod and (
            idx >= len(unwrapped) or _resolve_contained_script(unwrapped[idx], exec_cwd, base_cwd) is None
        ):
            return False, "BLOCKED_REPRO_UNEXECUTABLE: python repro_argv requires an existing contained script path"

    is_pytest = _is_pytest_argv(repro_argv)
    with tempfile.TemporaryDirectory() as td:
        junit_path = (Path(td) / "junit.xml") if is_pytest else None
        rc, _out, err_bytes, _dur, spawn_err = _run_structured(repro_argv, exec_cwd, timeout, junit_path=junit_path)
        counts = _parse_junit_xml(junit_path) if junit_path is not None else None
    err_excerpt = err_bytes.decode("utf-8", errors="replace")[:500]
    if spawn_err is not None:
        return False, f"BLOCKED_REPRO_UNEXECUTABLE: {spawn_err}"
    if rc == 124:
        return False, f"BLOCKED_REPRO_TIMEOUT: repro_argv timed out after {timeout}s"
    if rc == 0:
        return False, "BLOCKED_NOT_REPRODUCED: repro_argv exited 0"
    if is_pytest and (counts is None or counts[0] < 1 or rc != 1):
        return False, f"BLOCKED_REPRO_UNEXECUTABLE: pytest collected={counts[0] if counts else 0}, exit_code={rc}"
    if expected_codes is not None and rc not in expected_codes:
        return False, f"BLOCKED_EXIT_MISMATCH: exit_code={rc} not in {expected_codes}"
    return True, f"BLOCKED_VERIFIED: reason_code={reason} exit_code={rc}\nstderr: {err_excerpt}"


def _write_receipt(output_path: Path, payload_without_hash: dict, *, cwd: Path | None = None) -> dict:
    if _has_link_or_reparse(output_path, cwd):
        raise ValueError(f"UNSAFE_OUTPUT_PATH: output path traverses symlink/junction: {output_path}")
    if output_path.exists() and not output_path.is_file():
        raise ValueError(f"INVALID_OUTPUT_PATH: output path is not a regular file: {output_path}")
    full_payload = dict(payload_without_hash)
    full_payload["receipt_sha256"] = _compute_receipt_sha256(payload_without_hash)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(full_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return full_payload


def _resolve_contract_sha(cand: Path, cwd: Path, *, required: bool) -> str | None:
    if _has_link_or_reparse(cand, cwd):
        raise ValueError(f"UNSAFE_CONTRACT_PATH: contract path traverses symlink/junction: {cand}")
    if cand.exists() or os.path.lexists(cand):
        if not cand.is_file():
            raise ValueError(f"INVALID_CONTRACT_PATH: contract path is not a regular file: {cand}")
        return hashlib.sha256(cand.read_bytes()).hexdigest()
    if required:
        raise ValueError(f"MISSING_CONTRACT: contract file not found: {cand}")
    return None


def _parse_json_argv(raw: str, flag: str) -> list[str]:
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"INVALID_JSON ({flag}): {exc}") from exc
    if not isinstance(parsed, list) or not all(isinstance(x, str) for x in parsed):
        raise ValueError(f"INVALID_ARGV ({flag}): expected JSON array of strings")
    return parsed


def main(cli_args: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--argv-json", default=None, help="JSON list of strings for command argv")
    parser.add_argument("--cwd", default=".", help="Working directory for execution")
    parser.add_argument("--output", default="VERIFY_RECEIPT.json", help="Output path for VERIFY_RECEIPT.json")
    parser.add_argument("--timeout", type=float, default=None, help="Subprocess timeout in seconds")
    parser.add_argument("--min-collected", type=int, default=1, help="Minimum pytest tests collected & passed")
    parser.add_argument("--red-argv-json", default=None, help="Optional Red-to-Green negative probe argv JSON")
    parser.add_argument("--red-cwd", default=None, help="Working directory for --red-argv-json (defaults to --cwd)")
    parser.add_argument("--verify-receipt", default=None, help="Verify an existing VERIFY_RECEIPT.json and exit")
    parser.add_argument("--verify-blocked", default=None, help="Verify a BLOCKED.json repro file and exit")
    parser.add_argument("--bind-contract", action="store_true", help="Require contract.json binding/verification")
    parser.add_argument("--contract", default=None, help="Explicit contract file path to bind in main run")
    parser.add_argument("--expected-contract-sha", default=None, help="Expected contract_sha256 for --verify-receipt")
    parser.add_argument("--require-clean", action="store_true", help="Require clean Git tree before/after run")
    parser.add_argument("--input", action="append", default=[], help="Repeatable relative input file to hash pre/post")
    parser.add_argument("--artifact", action="append", default=[], help="Repeatable relative output artifact to hash")
    parser.add_argument("--check-files", action="store_true", help="Re-hash recorded inputs/artifacts in --verify-receipt")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="Positional argv after '--'")
    args = parser.parse_args(cli_args)

    pos_cmd = list(args.command)
    if pos_cmd and pos_cmd[0] == "--":
        pos_cmd = pos_cmd[1:]
    if args.timeout is not None and (not math.isfinite(args.timeout) or args.timeout <= 0):
        print("INVALID_TIMEOUT: --timeout must be a finite number > 0", file=sys.stderr)
        return 2
    is_receipt, is_blocked = args.verify_receipt is not None, args.verify_blocked is not None
    if is_receipt and is_blocked:
        print("INVALID_ARGS: --verify-receipt and --verify-blocked are mutually exclusive", file=sys.stderr)
        return 2
    common_run_flags = (args.argv_json is not None, bool(pos_cmd), args.red_argv_json is not None, args.red_cwd is not None, args.contract is not None, args.require_clean, bool(args.input), bool(args.artifact))
    if is_blocked:
        if any((*common_run_flags, args.bind_contract, args.expected_contract_sha is not None, args.check_files)):
            print("INVALID_ARGS: unsupported flag combined with --verify-blocked", file=sys.stderr)
            return 2
        ok, msg = verify_blocked_file(Path(args.verify_blocked), cwd=Path(args.cwd), timeout=(args.timeout or 30.0))
        print(msg, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1

    if is_receipt:
        if any((*common_run_flags, args.bind_contract and args.expected_contract_sha is not None)):
            print("INVALID_ARGS: unsupported flag combined with --verify-receipt", file=sys.stderr)
            return 2
        cwd, expected_csha = Path(args.cwd).resolve(), None
        if args.bind_contract:
            try:
                expected_csha = _resolve_contract_sha(cwd / "contract.json", cwd, required=True)
            except (OSError, ValueError) as exc:
                print(str(exc), file=sys.stderr)
                return 2
        elif args.expected_contract_sha is not None:
            expected_csha = args.expected_contract_sha.strip().lower()
            if SHA256_HEX_RE.fullmatch(expected_csha) is None:
                print("INVALID_ARGS: --expected-contract-sha must be a 64-hex SHA-256", file=sys.stderr)
                return 2
        ok, msg = verify_receipt_file(Path(args.verify_receipt), expected_contract_sha=expected_csha, check_files_cwd=(cwd if args.check_files else None))
        print(f"RECEIPT_VALID: {args.verify_receipt}" if ok else f"RECEIPT_INVALID: {msg}", file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1

    if any((args.expected_contract_sha is not None, args.check_files, args.bind_contract and args.contract is not None, args.argv_json is not None and bool(pos_cmd))):
        print("INVALID_ARGS: invalid flag combination for main run mode", file=sys.stderr)
        return 2
    timeout_val = args.timeout if args.timeout is not None else 300.0
    try:
        if args.argv_json is not None:
            argv = _parse_json_argv(args.argv_json, "--argv-json")
        elif pos_cmd:
            argv = pos_cmd
        else:
            raise ValueError("MISSING_ARGV: provide --argv-json or positional '-- <cmd>'")
        _validate_argv(argv, "argv")

        red_argv: list[str] | None = None
        if args.red_argv_json is not None:
            red_argv = _parse_json_argv(args.red_argv_json, "--red-argv-json")
            _validate_argv(red_argv, "red_argv")
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if args.min_collected < 0:
        print("INVALID_MIN_COLLECTED: --min-collected must be >= 0", file=sys.stderr)
        return 2

    cwd = Path(args.cwd).resolve()
    if not cwd.is_dir():
        print(f"INVALID_CWD: {cwd} is not an existing directory", file=sys.stderr)
        return 2
    red_cwd = Path(args.red_cwd).resolve() if args.red_cwd is not None else cwd
    if not red_cwd.is_dir():
        print(f"INVALID_RED_CWD: {red_cwd} is not an existing directory", file=sys.stderr)
        return 2
    output_path = Path(args.output)
    if _has_link_or_reparse(output_path, cwd) or (output_path.exists() and not output_path.is_file()):
        print(f"INVALID_OUTPUT_PATH: {output_path} is a directory or traverses symlink/junction", file=sys.stderr)
        return 2

    contract_cand = (
        Path(args.contract) if (args.contract is not None and Path(args.contract).is_absolute())
        else (cwd / args.contract if args.contract is not None else cwd / "contract.json")
    )
    try:
        contract_sha256 = _resolve_contract_sha(
            contract_cand, cwd, required=(args.bind_contract or args.contract is not None)
        )
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2

    git_top = _probe_git_top(cwd) if args.require_clean else None
    if args.require_clean and git_top is None:
        print(f"NOT_A_GIT_REPO: --require-clean requires a Git repository ({cwd})", file=sys.stderr)
        return 2

    pre_inputs: dict[str, str] = {}
    for raw_in in args.input:
        pair = _resolve_contained_path(raw_in, cwd)
        if pair is None or not pair[1].is_file():
            print(f"INVALID_INPUT: unsafe, symlinked, or missing --input {raw_in!r}", file=sys.stderr)
            return 2
        pre_inputs[pair[0]] = hashlib.sha256(pair[1].read_bytes()).hexdigest()

    declared_artifacts: list[tuple[str, Path]] = []
    for raw_art in args.artifact:
        pair = _resolve_contained_path(raw_art, cwd)
        if pair is None or (pair[1].exists() and not pair[1].is_file()):
            print(f"INVALID_ARTIFACT: unsafe or symlinked --artifact {raw_art!r}", file=sys.stderr)
            return 2
        declared_artifacts.append(pair)

    out_rel_git = _rel_to_git_top(output_path, git_top) if git_top is not None else None
    if args.require_clean and git_top is not None:
        pre_allowed = {out_rel_git} if out_rel_git is not None else set()
        if not _check_git_clean(git_top, pre_allowed):
            print("DIRTY_PRE_RUN_TREE: working tree has uncommitted or undeclared changes before run", file=sys.stderr)
            return 1

    git_head = _probe_git_head(cwd)
    extra_receipt: dict[str, object] = {}
    if contract_sha256 is not None:
        extra_receipt["contract_sha256"] = contract_sha256
    if pre_inputs:
        extra_receipt["inputs"] = pre_inputs

    red_exit_code: int | None = None
    total_duration_ms = 0
    if red_argv is not None:
        red_is_pytest = _is_pytest_argv(red_argv)
        red_rc, red_out, red_err, red_dur, red_spawn_err = _run_structured(red_argv, red_cwd, timeout_val)
        red_exit_code = red_rc
        total_duration_ms += red_dur
        red_ok = (
            (red_spawn_err is None and red_rc == 1)
            if red_is_pytest
            else (red_spawn_err is None and red_rc not in {0, 124})
        )
        if not red_ok:
            red_payload: dict[str, object] = {
                "schema": SCHEMA_VERSION,
                "git_head": git_head,
                "argv": argv,
                "red_argv": red_argv,
                "exit_code": -1,
                "red_exit_code": red_exit_code,
                "passed": False,
                "duration_ms": total_duration_ms,
                "stdout_sha256": hashlib.sha256(red_out).hexdigest(),
                "stderr_sha256": hashlib.sha256(red_err).hexdigest(),
                "tests_collected": None,
                "tests_passed": None,
                "tests_failed": None,
                "tests_errors": None,
                **extra_receipt,
            }
            if args.require_clean and git_top is not None:
                red_payload["git_clean"] = _check_git_clean(git_top, {out_rel_git} if out_rel_git else set())
            try:
                _write_receipt(output_path, red_payload, cwd=cwd)
            except ValueError as exc:
                print(str(exc), file=sys.stderr)
                return 2
            detail = (
                f"red spawn failed: {red_spawn_err}"
                if red_spawn_err is not None
                else (
                    f"red pytest must exit 1 (actual test failure), got {red_rc}"
                    if red_is_pytest
                    else f"red command must fail non-zero (excluding timeout 124), got {red_rc}"
                )
            )
            print(f"RED_TO_GREEN_FAILED: {detail}", file=sys.stderr)
            return 1

    is_pytest = _is_pytest_argv(argv)
    tests_collected: int | None = None
    tests_passed: int | None = None
    tests_failed: int | None = None
    tests_errors: int | None = None

    with tempfile.TemporaryDirectory() as td:
        junit_path = (Path(td) / "junit.xml") if is_pytest else None
        exit_code, stdout_bytes, stderr_bytes, run_dur, spawn_error = _run_structured(
            argv, cwd, timeout_val, junit_path=junit_path
        )
        total_duration_ms += run_dur
        if is_pytest:
            counts = _parse_junit_xml(junit_path) if junit_path is not None else None
            if counts is not None:
                tests_collected, tests_passed, tests_failed, tests_errors = counts
            else:
                tests_collected, tests_passed, tests_failed, tests_errors = 0, 0, 0, 0

    if is_pytest:
        passed = (
            spawn_error is None
            and exit_code == 0
            and tests_collected is not None
            and tests_passed is not None
            and tests_failed == 0
            and tests_errors == 0
            and tests_collected >= args.min_collected
            and (args.min_collected == 0 or tests_passed >= args.min_collected)
        )
    else:
        passed = spawn_error is None and exit_code == 0

    prov_err: str | None = None
    if passed and pre_inputs:
        for rel_in, pre_hex in pre_inputs.items():
            pair = _resolve_contained_path(rel_in, cwd)
            if pair is None or not pair[1].is_file() or hashlib.sha256(pair[1].read_bytes()).hexdigest() != pre_hex:
                passed = False
                prov_err = f"INPUT_MUTATED: {rel_in}"
                break

    post_artifacts: dict[str, str] = {}
    if declared_artifacts:
        for rel_art, _art_p in declared_artifacts:
            pair = _resolve_contained_path(rel_art, cwd)
            if pair is None or not pair[1].is_file():
                if passed:
                    passed = False
                    prov_err = f"ARTIFACT_MISSING: {rel_art}"
            else:
                post_artifacts[rel_art] = hashlib.sha256(pair[1].read_bytes()).hexdigest()
        if post_artifacts:
            extra_receipt["artifacts"] = post_artifacts

    if args.require_clean and git_top is not None:
        post_allowed = ({out_rel_git} if out_rel_git is not None else set()) | {
            r for _, ap in declared_artifacts if (r := _rel_to_git_top(ap, git_top)) is not None
        }
        git_clean_ok = _check_git_clean(git_top, post_allowed)
        extra_receipt["git_clean"] = git_clean_ok
        if not git_clean_ok:
            passed = False
            prov_err = prov_err or "DIRTY_POST_RUN_TREE: undeclared changes after execution"

    try:
        receipt = _write_receipt(
            output_path,
            {
                "schema": SCHEMA_VERSION,
                "git_head": git_head,
                "argv": argv,
                "red_argv": red_argv,
                "exit_code": exit_code,
                "red_exit_code": red_exit_code,
                "passed": passed,
                "duration_ms": total_duration_ms,
                "stdout_sha256": hashlib.sha256(stdout_bytes).hexdigest(),
                "stderr_sha256": hashlib.sha256(stderr_bytes).hexdigest(),
                "tests_collected": tests_collected,
                "tests_passed": tests_passed,
                "tests_failed": tests_failed,
                "tests_errors": tests_errors,
                **extra_receipt,
            },
            cwd=cwd,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if not passed:
        extra_msg = f", reason={prov_err}" if prov_err else (f", spawn_error={spawn_error}" if spawn_error else "")
        print(
            f"VERIFY_FAILED: exit_code={exit_code}, tests_collected={tests_collected}, "
            f"tests_passed={tests_passed}, min_collected={args.min_collected}, receipt={output_path}{extra_msg}",
            file=sys.stderr,
        )
        return 1
    print(f"VERIFY_PASSED: receipt={output_path} sha256={receipt['receipt_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
