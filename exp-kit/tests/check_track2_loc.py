#!/usr/bin/env python3
"""Count Track 2 additions against the pinned baseline without changing the checkout."""

import argparse
import difflib
import itertools
import json
import os
import re
import shlex
import subprocess
import tempfile
from pathlib import Path

BASELINE = "e63bf05088a4ccd7b7ecb0611861abf4551b6fa5"
ROOT = Path(__file__).resolve().parents[1]
NIGHT = "src/expkit/night.py"
UNIT_DIR = "ops/systemd"
UNITS = frozenset(
    {
        "night-tick.timer",
        "night-tick.service",
        "night-worker@.service",
        "night-verify@.service",
        "tsp-server.service",
        "night-report.timer",
        "night-report.service",
    }
)
FORBIDDEN = ("bwrap", "use_legacy_landlock", "merge-next")


def git(root, *args):
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True).stdout


def format_python(source, scratch):
    scratch.write_bytes(source)
    subprocess.run(
        ["ruff", "format", "--isolated", "--line-length", "100", "--no-cache", str(scratch)],
        check=True,
        capture_output=True,
    )
    return scratch.read_bytes()


def added_lines(before, after):
    old_lines = before.splitlines()
    new_lines = after.splitlines()
    opcodes = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_opcodes()
    return sum(
        bool(line.strip()) and not line.lstrip().startswith(b"#")
        for opcode, _, _, start, end in opcodes
        if opcode in {"insert", "replace"}
        for line in new_lines[start:end]
    )


def is_production(path):
    parts = Path(path).parts
    return parts[:2] == ("ops", "systemd") or (
        "tests" not in parts and not parts[-1].startswith("test_")
    )


def read_paths(output):
    return {os.fsdecode(name) for name in output.split(b"\0") if name}


def count_track2_loc(root=ROOT, baseline=BASELINE):
    baseline_paths = read_paths(
        git(root, "ls-tree", "-rz", "--name-only", baseline, "--", "src", "ops")
    )
    current_paths = read_paths(
        git(
            root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "src", "ops"
        )
    )
    counts = {}
    with tempfile.TemporaryDirectory(prefix="track2-loc-") as temp:
        scratch = Path(temp) / "source.py"
        for name in sorted(filter(is_production, current_paths)):
            path = root / name
            if path.is_symlink():
                counts[name] = added_lines(b"", os.fsencode(os.readlink(path)))
                continue
            if not path.is_file():
                continue
            after = path.read_bytes()
            before = git(root, "show", f"{baseline}:{name}") if name in baseline_paths else b""
            if before == after:
                continue
            if path.suffix in {".py", ".pyi"}:
                before = format_python(before, scratch)
                after = format_python(after, scratch)
            counts[name] = added_lines(before, after)
    return counts


def shell_command(unit):
    for line in unit.replace("\\\n", " ").splitlines():
        if re.search(r"\b(?:bash|sh)\s+-[a-zA-Z]*c[a-zA-Z]*(?=\s|$)", line):
            return line
        if not line.lstrip().startswith("Exec") or "=" not in line:
            continue
        _, _, command = line.partition("=")
        argv = shlex.split(command, comments=False)
        for executable, option in itertools.pairwise(argv):
            shell = Path(executable.lstrip("-+!:@|")).name
            if shell in {"bash", "sh"} and re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", option):
                return line
    return None


def inspect_track2(root=ROOT, max_loc=900, baseline=BASELINE):
    counts = count_track2_loc(root, baseline)
    total = sum(counts.values())
    errors = []
    directory = root / UNIT_DIR
    entries = {path.name: path for path in directory.iterdir()} if directory.is_dir() else {}
    units = {name for name, path in entries.items() if path.is_file() and not path.is_symlink()}
    if set(entries) != UNITS or units != UNITS:
        errors.append(
            f"Expected seven regular systemd units; missing={sorted(UNITS - units)}, "
            f"unexpected={sorted(set(entries) - UNITS)}"
        )
    night = root / NIGHT
    if not night.is_file() or night.is_symlink():
        errors.append(f"Missing regular file {NIGHT}")
    scan = [path for path in entries.values() if path.is_file()]
    if night.is_file():
        scan.append(night)
    for path in sorted(scan):
        source = path.read_text()
        relative = path.relative_to(root)
        for token in FORBIDDEN:
            if token in source:
                errors.append(f"{relative} contains forbidden token {token!r}")
        if path.parent == directory:
            violation = shell_command(source)
            if violation:
                errors.append(f"{relative} uses a shell command: {violation}")
    if total > max_loc:
        errors.append(f"{total} added lines exceed the {max_loc} LOC cap")
    return {"files": counts, "total": total, "max_loc": max_loc, "errors": errors}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-loc", type=int, default=900)
    args = parser.parse_args()
    result = inspect_track2(max_loc=args.max_loc)
    print(json.dumps(result, indent=2))
    return int(bool(result["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
