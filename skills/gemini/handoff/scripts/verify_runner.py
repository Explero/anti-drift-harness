#!/usr/bin/env python3
"""Execution-based verification runner producing tamper-evident VERIFY_RECEIPT.json (stdlib-only)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path, PureWindowsPath

SCHEMA_VERSION = "verify_receipt_v1"
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
GIT_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$", re.IGNORECASE)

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


def _probe_git_head(cwd: Path) -> str | None:
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {
            "GIT_DIR",
            "GIT_WORK_TREE",
            "GIT_INDEX_FILE",
            "GIT_COMMON_DIR",
            "GIT_NAMESPACE",
            "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        }
    }
    try:
        proc = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "rev-parse", "HEAD"],
            cwd=cwd,
            capture_output=True,
            env=env,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    sha = proc.stdout.decode("utf-8", errors="replace").strip()
    return sha if GIT_SHA_RE.fullmatch(sha) else None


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
) -> tuple[int, bytes, bytes, int]:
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
        return proc.returncode, proc.stdout, proc.stderr, max(0, duration_ms)
    except subprocess.TimeoutExpired as exc:
        duration_ms = round((time.monotonic() - t0) * 1000)
        out = exc.stdout if isinstance(exc.stdout, bytes) else (exc.stdout or "").encode("utf-8", errors="replace")
        err = exc.stderr if isinstance(exc.stderr, bytes) else (exc.stderr or "").encode("utf-8", errors="replace")
        return 124, out, err, max(0, duration_ms)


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


def verify_receipt_file(path: Path, *, require_passed: bool = True) -> tuple[bool, str]:
    """Verify canonical integrity and (by default) passing verdict of a VERIFY_RECEIPT.json file."""
    p = Path(path)
    if p.is_symlink():
        return False, "receipt path must not be a symlink"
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
    return True, "OK"


def _write_receipt(output_path: Path, payload_without_hash: dict) -> dict:
    full_payload = dict(payload_without_hash)
    full_payload["receipt_sha256"] = _compute_receipt_sha256(payload_without_hash)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(full_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return full_payload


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
    parser.add_argument("--timeout", type=float, default=300.0, help="Subprocess timeout in seconds")
    parser.add_argument("--min-collected", type=int, default=1, help="Minimum pytest tests collected & passed")
    parser.add_argument("--red-argv-json", default=None, help="Optional Red-to-Green negative probe argv JSON")
    parser.add_argument("--red-cwd", default=None, help="Working directory for --red-argv-json (defaults to --cwd)")
    parser.add_argument("--verify-receipt", default=None, help="Verify an existing VERIFY_RECEIPT.json and exit")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="Positional argv after '--'")
    args = parser.parse_args(cli_args)

    if args.verify_receipt is not None:
        ok, msg = verify_receipt_file(Path(args.verify_receipt))
        if not ok:
            print(f"RECEIPT_INVALID: {msg}", file=sys.stderr)
            return 1
        print(f"RECEIPT_VALID: {args.verify_receipt}")
        return 0

    pos_cmd = list(args.command)
    if pos_cmd and pos_cmd[0] == "--":
        pos_cmd = pos_cmd[1:]
    if args.argv_json is not None and pos_cmd:
        print("INVALID_ARGS: provide either --argv-json or positional '-- <cmd>', not both", file=sys.stderr)
        return 2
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

    if args.timeout <= 0:
        print("INVALID_TIMEOUT: --timeout must be > 0", file=sys.stderr)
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
    git_head = _probe_git_head(cwd)

    red_exit_code: int | None = None
    total_duration_ms = 0
    if red_argv is not None:
        red_is_pytest = _is_pytest_argv(red_argv)
        red_rc, red_out, red_err, red_dur = _run_structured(red_argv, red_cwd, args.timeout)
        red_exit_code = red_rc
        total_duration_ms += red_dur
        red_ok = (red_rc == 1) if red_is_pytest else (red_rc != 0)
        if not red_ok:
            _write_receipt(
                output_path,
                {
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
                },
            )
            detail = (
                f"red pytest must exit 1 (actual test failure), got {red_rc}"
                if red_is_pytest
                else f"red command must fail non-zero, got {red_rc}"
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
        exit_code, stdout_bytes, stderr_bytes, run_dur = _run_structured(
            argv, cwd, args.timeout, junit_path=junit_path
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
            exit_code == 0
            and tests_collected is not None
            and tests_passed is not None
            and tests_failed == 0
            and tests_errors == 0
            and tests_collected >= args.min_collected
            and (args.min_collected == 0 or tests_passed >= args.min_collected)
        )
    else:
        passed = exit_code == 0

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
        },
    )

    if not passed:
        print(
            f"VERIFY_FAILED: exit_code={exit_code}, tests_collected={tests_collected}, "
            f"tests_passed={tests_passed}, min_collected={args.min_collected}, receipt={output_path}",
            file=sys.stderr,
        )
        return 1
    print(f"VERIFY_PASSED: receipt={output_path} sha256={receipt['receipt_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
