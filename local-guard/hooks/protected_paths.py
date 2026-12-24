"""Shared, filesystem-independent matching for protected integration changes."""

from __future__ import annotations

import posixpath
import re
import shlex
from collections.abc import Iterable

HARNESS_FILES = frozenset(
    {"contract.json", "baseline_anchor.py", "protected_paths.py", "runtime_guard.py", "night.py", "budget.py"}
)
EXTERNAL_MODULES = frozenset({
    "pytest", "unittest", "pip", "uv", "ruff", "mypy", "flake8", "black", "isort",
    "venv", "ensurepip", "doctest", "compileall", "py_compile", "json", "http",
    "pdb", "timeit", "cprofile", "profile", "trace",
})
MODULE_NAME = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
BARE_ARGUMENT = re.compile(r"[\w-]+")
PYTHON_EXE = re.compile(r"(?:python(?:\d+(?:\.\d+)?)?|py)(?:\.exe)?", re.IGNORECASE)


def _normalize(path: str) -> str:
    return posixpath.normpath(path.replace("\\", "/")).casefold()


def _extract_smoke_targets(smoke_cmd: str) -> tuple[list[str], set[str]]:
    """Collect relative path arguments and plausible local Python module locations."""
    lexer = shlex.shlex(smoke_cmd, posix=True, punctuation_chars=";&|<>")
    lexer.whitespace_split = True
    lexer.commenters = ""
    lexer.escape = ""
    tokens = list(lexer)
    found: dict[str, None] = {}
    exact_modules: set[str] = set()
    i = 0
    executable = True
    python_script = False
    while i < len(tokens):
        token = tokens[i]
        i += 1
        if token and all(c in ";&|" for c in token):
            executable, python_script = True, False
            continue
        if executable:
            command = posixpath.basename(_normalize(token))
            python_script = bool(PYTHON_EXE.fullmatch(command))
            executable = command == "uv" or token == "run"
            if "/" not in token.replace("\\", "/"):
                continue
        if token in {"-c", "--command"}:
            i += 1  # Inline source is not a path argument.
            python_script = False
            continue
        if (token == "-m" and i < len(tokens)) or (token.startswith("-m") and len(token) > 2):
            if token == "-m":
                module = tokens[i]
                i += 1
            else:
                module = token[2:]
            if MODULE_NAME.fullmatch(module):
                package = module.split(".", 1)[0].casefold()
                if package not in EXTERNAL_MODULES:
                    found[f"{package}/"] = found[f"src/{package}/"] = None
                    if "." not in module:
                        exact_modules.add(f"{package}.py")
                        exact_modules.add(f"src/{package}.py")
            python_script = False
            continue
        if token.startswith("-") and "=" not in token:
            continue
        if "=" in token:
            token = token.split("=", 1)[1]
        path = _normalize(token)
        if (
            not token.startswith("-")
            and not path.startswith(("/", "../"))
            and ":" not in path
            and path not in {".", ".."}
        ):
            if "/" in token.replace("\\", "/") or posixpath.splitext(path)[1]:
                found[path + ("/" if token.endswith(("/", "\\")) else "")] = None
            elif BARE_ARGUMENT.fullmatch(path):
                # A bare Python script may be extensionless. Other bare
                # positionals can name directories (for example, pytest tests).
                found[path if python_script else f"{path}/"] = None
        python_script = False
    return list(found), exact_modules


def extract_smoke_cmd_paths(smoke_cmd: str) -> list[str]:
    """Collect relative path arguments and plausible Python package/module locations."""
    found, exact_modules = _extract_smoke_targets(smoke_cmd)
    out = dict.fromkeys(found)
    for mod in sorted(exact_modules):
        out[mod] = None
    return list(out)


def touches_protected_path(changed_paths: Iterable[str], contract: dict | None) -> tuple[bool, list[str]]:
    contract = contract or {}
    smoke_paths, exact_modules = _extract_smoke_targets(contract.get("smoke_cmd") or "")
    declared = [
        *(contract.get("core_paths") or []),
        *(contract.get("frozen_paths") or []),
        *smoke_paths,
    ]
    prefixes = set()
    protect_root = False
    for raw in declared:
        path = _normalize(raw)
        directory = raw.endswith(("/", "\\"))
        prefixes.add(path)
        if "/" in path and not directory:
            prefixes.add(posixpath.dirname(path))
        if "/" not in path and not directory and path != "contract.json":
            protect_root = True

    hits = []
    for raw in changed_paths:
        path = _normalize(raw)
        if (
            posixpath.basename(path) in HARNESS_FILES
            or "/ops/systemd/" in f"/{path}/"
            or path in exact_modules
            or (protect_root and "/" not in path and not path.endswith(".md"))
            or any(prefix == "." or path == prefix or path.startswith(prefix + "/") for prefix in prefixes)
        ):
            hits.append(raw)
    return bool(hits), hits
