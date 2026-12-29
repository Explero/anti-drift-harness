#!/usr/bin/env python3
"""Validate upgrade_spec_v1 documents, diff scope, and live-config SHA-256 parity."""

from __future__ import annotations

import argparse
import hashlib
import posixpath
import re
import subprocess
import sys
from pathlib import Path

MAX_SPEC_LINES = 200
MAX_SPEC_BYTES = 32768
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
REQUIRED_H2S = ("GOAL", "CONTEXT", "OUTPUT", "BOUNDARY", "VERIFY")
REQUIRED_FM_KEYS = (
    "spec_schema",
    "title",
    "target_release",
    "tier",
    "base_commit",
    "status",
    "layer1_unlock",
    "spec_redteam_rounds",
    "spec_redteam_verdict",
)
VALID_STATUSES = frozenset({"DRAFT", "SPEC_REVIEW", "APPROVED", "IMPLEMENTED", "SUPERSEDED"})
VALID_VERDICTS = frozenset({"PENDING", "PASS", "PASS_WITH_NOTES", "STUCK"})
PATH_BULLET_RE = re.compile(r"^-\s+`([^`]+)`")
H2_RE = re.compile(r"^##[ \t]+([^\r\n]+?)[ \t]*$")
H3_RE = re.compile(r"^###[ \t]+([^\r\n]+?)[ \t]*$")
FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")
EXECUTABLE_FENCE_TAGS = frozenset(
    {"", "bash", "sh", "shell", "zsh", "powershell", "pwsh", "ps1", "cmd", "bat", "python", "py"}
)
LOCKED_HOOK_FILES = ("runtime_guard.py", "protected_paths.py", "baseline_anchor.py")
PLACEHOLDER_CELL_RE = re.compile(r"^(?:todo|tbd|n/a|na|none|\.\.\.|<[^>]+>|\?)$", re.IGNORECASE)
HOOKS_REQUIRED_FROZEN = ("local-guard/hooks/runtime_guard.py", "local-guard/hooks/protected_paths.py")


def _norm_pattern(raw: str) -> str | None:
    p = raw.strip().replace("\\", "/")
    if not p or p.startswith("/") or "\x00" in p or ":" in p:
        return None
    if p.endswith("/**"):
        prefix = posixpath.normpath(p[:-3])
        if prefix in ("", ".", "..") or prefix.startswith("../"):
            return None
        return prefix + "/**"
    norm = posixpath.normpath(p)
    if norm in ("", ".", "..") or norm.startswith("../"):
        return None
    return norm


def _matches_pattern(path_str: str, pattern: str) -> bool:
    if pattern.endswith("/**"):
        prefix = pattern[:-3]
        return path_str == prefix or path_str.startswith(prefix + "/")
    return path_str == pattern


def _patterns_overlap(pat_a: str, pat_b: str) -> bool:
    return _matches_pattern(pat_a.removesuffix("/**"), pat_b) or _matches_pattern(pat_b.removesuffix("/**"), pat_a)


def _parse_frontmatter(text: str, errors: list[str]) -> tuple[dict[str, str], int]:
    lines = text.split("\n")
    if not lines or lines[0] != "---":
        errors.append("MISSING_FRONTMATTER: spec must begin with '---'")
        return {}, 0
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx] == "---":
            end_idx = idx
            break
    if end_idx is None:
        errors.append("UNCLOSED_FRONTMATTER: missing closing '---'")
        return {}, 0
    fm: dict[str, str] = {}
    for line_no, raw in enumerate(lines[1:end_idx], start=2):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in raw:
            errors.append(f"BAD_FRONTMATTER_LINE: line {line_no} must be 'key: value'")
            continue
        key, val = raw.split(":", 1)
        k = key.strip()
        if not k:
            errors.append(f"BAD_FRONTMATTER_LINE: empty key on line {line_no}")
            continue
        if k in fm:
            errors.append(f"DUPLICATE_FRONTMATTER_KEY: '{k}' repeated on line {line_no}")
            continue
        fm[k] = val.strip()
    return fm, end_idx + 1


def _validate_frontmatter(fm: dict[str, str], errors: list[str], *, require_approved: bool) -> None:
    for key in REQUIRED_FM_KEYS:
        if key not in fm:
            errors.append(f"MISSING_FM_KEY: required frontmatter key '{key}' is absent")
    if fm.get("spec_schema") != "upgrade_spec_v1":
        errors.append("INVALID_SPEC_SCHEMA: spec_schema must equal 'upgrade_spec_v1'")
    for key in ("title", "target_release"):
        if key in fm and not fm[key]:
            errors.append(f"EMPTY_FM_VALUE: '{key}' must be non-empty")
    tier_raw = fm.get("tier")
    if tier_raw is not None and tier_raw not in {"0", "1", "2"}:
        errors.append(f"INVALID_TIER: tier must be 0, 1, or 2 (got {tier_raw!r})")
    base_commit = fm.get("base_commit")
    if base_commit is not None and HEX40_RE.fullmatch(base_commit) is None:
        errors.append(f"INVALID_BASE_COMMIT: must be 40-hex lowercase SHA (got {base_commit!r})")
    status = fm.get("status")
    if status is not None and status not in VALID_STATUSES:
        errors.append(f"INVALID_STATUS: status must be one of {sorted(VALID_STATUSES)} (got {status!r})")
    layer1 = fm.get("layer1_unlock")
    if layer1 is not None and layer1 not in {"true", "false"}:
        errors.append(f"INVALID_LAYER1_UNLOCK: must be 'true' or 'false' (got {layer1!r})")
    rounds_raw = fm.get("spec_redteam_rounds")
    rounds: int | None = None
    if rounds_raw is not None:
        if re.fullmatch(r"[0-9]+", rounds_raw) is None:
            errors.append(f"INVALID_REDTEAM_ROUNDS: must be integer 0..3 (got {rounds_raw!r})")
        else:
            rounds = int(rounds_raw)
            if not (0 <= rounds <= 3):
                errors.append(f"INVALID_REDTEAM_ROUNDS: must be in 0..3 (got {rounds})")
    verdict = fm.get("spec_redteam_verdict")
    if verdict is not None and verdict not in VALID_VERDICTS:
        errors.append(f"INVALID_REDTEAM_VERDICT: must be one of {sorted(VALID_VERDICTS)} (got {verdict!r})")

    if require_approved:
        if status not in {"APPROVED", "IMPLEMENTED"}:
            errors.append(f"SPEC_NOT_APPROVED: status must be APPROVED or IMPLEMENTED (got {status!r})")
        if verdict not in {"PASS", "PASS_WITH_NOTES"}:
            errors.append(f"SPEC_NOT_APPROVED: spec_redteam_verdict must be PASS or PASS_WITH_NOTES (got {verdict!r})")
        if rounds is None or not (1 <= rounds <= 3):
            errors.append(f"SPEC_NOT_APPROVED: spec_redteam_rounds must be in 1..3 (got {rounds_raw!r})")


def _split_h2_sections(body_lines: list[str]) -> tuple[list[str], dict[str, list[str]]]:
    order: list[str] = []
    sections: dict[str, list[str]] = {}
    current: str | None = None
    in_fence: str | None = None
    for line in body_lines:
        if in_fence is not None:
            if re.fullmatch(rf"[ \t]*{in_fence[0]}{{{len(in_fence)},}}[ \t]*", line):
                in_fence = None
            if current is not None:
                sections[current].append(line)
            continue
        fm = FENCE_RE.fullmatch(line)
        if fm:
            in_fence = fm.group(1)
            if current is not None:
                sections[current].append(line)
            continue
        hm = H2_RE.fullmatch(line)
        if hm:
            current = hm.group(1).strip()
            order.append(current)
            sections.setdefault(current, [])
        elif current is not None:
            sections[current].append(line)
    return order, sections


def _split_h3_sections(lines: list[str]) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in lines:
        hm = H3_RE.fullmatch(line)
        if hm:
            current = hm.group(1).strip()
            sections.setdefault(current, [])
        elif current is not None:
            sections[current].append(line)
    return sections


def _extract_paths(lines: list[str], label: str, errors: list[str]) -> list[str]:
    paths: list[str] = []
    for line in lines:
        m = PATH_BULLET_RE.match(line)
        if not m:
            continue
        norm = _norm_pattern(m.group(1))
        if norm is None:
            errors.append(f"INVALID_PATH_ENTRY: bad path in {label}: {m.group(1)!r}")
        else:
            paths.append(norm)
    if not paths:
        errors.append(f"EMPTY_PATH_LIST: {label} must list at least one backticked path")
    return paths


def _check_verify_section(lines: list[str], errors: list[str]) -> None:
    has_exec_fence = False
    in_fence: tuple[str, str, list[str]] | None = None
    table_rows: list[str] = []
    for line in lines:
        if in_fence is not None:
            fence, tag, buf = in_fence
            if re.fullmatch(rf"[ \t]*{fence[0]}{{{len(fence)},}}[ \t]*", line):
                non_comment = [ln.strip() for ln in buf if ln.strip() and not ln.lstrip().startswith("#")]
                if tag in EXECUTABLE_FENCE_TAGS and non_comment:
                    has_exec_fence = True
                in_fence = None
            else:
                buf.append(line)
            continue
        fm = FENCE_RE.fullmatch(line)
        if fm:
            tag = (fm.group(2).split() or [""])[0].lower()
            in_fence = (fm.group(1), tag, [])
            continue
        if line.lstrip().startswith("|"):
            table_rows.append(line.strip())

    if not has_exec_fence:
        errors.append("MISSING_VERIFY_FENCE: ## VERIFY requires at least one non-empty executable code fence")

    data_rows: list[list[str]] = []
    for row in table_rows:
        cells = [c.strip() for c in row.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        data_rows.append(cells)
    # First non-separator row is header
    body_rows = data_rows[1:] if len(data_rows) >= 2 else []
    valid_rows = 0
    for cells in body_rows:
        if cells and all(c and not PLACEHOLDER_CELL_RE.fullmatch(c) for c in cells):
            valid_rows += 1
    if valid_rows < 1:
        errors.append("MISSING_FAIL_TO_PASS_TABLE: ## VERIFY requires a non-placeholder FAIL_TO_PASS table")


def validate_spec(
    spec_path: Path,
    *,
    require_approved: bool = False,
) -> tuple[list[str], list[str], list[str]]:
    errors: list[str] = []
    if not spec_path.is_file():
        return [f"MISSING_SPEC: {spec_path} does not exist"], [], []
    raw_bytes = spec_path.read_bytes()
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        errors.append("BOM_FORBIDDEN: spec must not contain UTF-8 BOM")
    if b"\r" in raw_bytes:
        errors.append("CRLF_FORBIDDEN: spec must use pure LF line endings")
    if len(raw_bytes) > MAX_SPEC_BYTES:
        errors.append(f"SPEC_TOO_LARGE: {len(raw_bytes)} bytes > {MAX_SPEC_BYTES}")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        return [f"INVALID_UTF8: {exc}"], [], []
    if CJK_RE.search(text):
        errors.append("CJK_FORBIDDEN: spec must be 100% English (zero CJK characters)")
    lines = text.splitlines()
    if len(lines) > MAX_SPEC_LINES:
        errors.append(f"SPEC_TOO_LONG: {len(lines)} lines > {MAX_SPEC_LINES}")

    fm, body_start = _parse_frontmatter(text, errors)
    _validate_frontmatter(fm, errors, require_approved=require_approved)
    order, h2s = _split_h2_sections(text.split("\n")[body_start:])
    if tuple(order) != REQUIRED_H2S:
        errors.append(f"BAD_H2_SECTIONS: expected exact H2 order {REQUIRED_H2S}, got {tuple(order)}")
        return errors, [], []

    boundary_h3s = _split_h3_sections(h2s["BOUNDARY"])
    if "Threat Model & Non-Goals" not in boundary_h3s:
        errors.append("MISSING_THREAT_MODEL: ## BOUNDARY must include '### Threat Model & Non-Goals'")
    allowed = _extract_paths(boundary_h3s.get("Allowed Edit Paths", []), "Allowed Edit Paths", errors)
    frozen = _extract_paths(boundary_h3s.get("Frozen Paths", []), "Frozen Paths", errors)

    for a in allowed:
        for f in frozen:
            if _patterns_overlap(a, f):
                errors.append(f"PATH_OVERLAP: Allowed '{a}' overlaps Frozen '{f}'")

    if fm.get("layer1_unlock") == "false":
        for a in allowed:
            if _patterns_overlap(a, "local-guard/hooks/**"):
                errors.append(f"LAYER1_UNLOCK_VIOLATION: '{a}' touches local-guard/hooks/** while layer1_unlock: false")
        for req in HOOKS_REQUIRED_FROZEN:
            if not any(_matches_pattern(req, f) for f in frozen):
                errors.append(f"MISSING_FROZEN_HOOK: '{req}' must be covered by Frozen Paths when layer1_unlock: false")

    _check_verify_section(h2s["VERIFY"], errors)
    return errors, allowed, frozen


def _git_lines(repo: Path, *args: str) -> tuple[int, list[str], str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        return proc.returncode, [], proc.stderr.strip()
    lines = [ln.strip().replace("\\", "/") for ln in proc.stdout.splitlines() if ln.strip()]
    return 0, lines, ""


def check_diff_scope(repo: Path, base_sha: str, allowed: list[str], frozen: list[str]) -> list[str]:
    errors: list[str] = []
    if HEX40_RE.fullmatch(base_sha) is None:
        return [f"INVALID_BASE_SHA: expected 40-hex SHA, got {base_sha!r}"]
    changed: set[str] = set()
    for label, cmd in (
        ("committed", ("diff", "--name-only", f"{base_sha}..HEAD")),
        ("dirty", ("diff", "--name-only", base_sha)),
        ("untracked", ("ls-files", "--others", "--exclude-standard")),
    ):
        rc, items, err = _git_lines(repo, *cmd)
        if rc != 0:
            return [f"GIT_DIFF_FAILED ({label}): {err}"]
        changed.update(items)

    for rel in sorted(changed):
        if any(_matches_pattern(rel, f) for f in frozen):
            errors.append(f"FROZEN_PATH_MODIFIED: {rel}")
        elif not any(_matches_pattern(rel, a) for a in allowed):
            errors.append(f"OUT_OF_SCOPE_PATH: {rel}")
    return errors


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_live_parity(repo: Path, target_roots: list[Path], hooks_roots: list[Path]) -> list[str]:
    errors: list[str] = []
    if not target_roots:
        return ["MISSING_TARGET_ROOT: pass at least one --target-root"]
    gemini_dir = repo / "skills" / "gemini"
    skill_scripts: list[tuple[Path, Path]] = []
    if gemini_dir.is_dir():
        for script in sorted(gemini_dir.glob("*/scripts/*.py")):
            rel = script.relative_to(gemini_dir)
            skill_scripts.append((script, Path("skills") / rel))
    if not skill_scripts:
        errors.append(f"NO_REPO_SCRIPTS: found no skills/gemini/*/scripts/*.py under {repo}")
        return errors

    for target in target_roots:
        if not target.is_dir():
            errors.append(f"MISSING_TARGET_ROOT: {target} does not exist")
            continue
        for src, rel in skill_scripts:
            dst = target / rel
            if not dst.is_file():
                errors.append(f"LIVE_PARITY_MISSING: {dst}")
            elif _sha256(src) != _sha256(dst):
                errors.append(f"LIVE_PARITY_DRIFT: {dst} != {src}")

    hooks_src = repo / "local-guard" / "hooks"
    for hroot in hooks_roots:
        if not hroot.is_dir():
            errors.append(f"MISSING_HOOKS_ROOT: {hroot} does not exist")
            continue
        for name in LOCKED_HOOK_FILES:
            src = hooks_src / name
            dst = hroot / name
            if not src.is_file():
                errors.append(f"MISSING_REPO_HOOK: {src}")
            elif not dst.is_file():
                errors.append(f"LIVE_PARITY_MISSING: {dst}")
            elif _sha256(src) != _sha256(dst):
                errors.append(f"LIVE_PARITY_DRIFT: {dst} != {src}")
    return errors


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("spec", help="Path to upgrade_spec_v1 markdown file")
    parser.add_argument("--require-approved", action="store_true")
    parser.add_argument("--check-diff-scope", default=None, metavar="BASE_SHA")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--check-live-parity", action="store_true")
    parser.add_argument("--target-root", action="append", default=[])
    parser.add_argument("--hooks-root", action="append", default=[])
    args = parser.parse_args()

    repo = Path(args.repo).resolve()
    errors: list[str] = []

    if args.check_live_parity:
        if not args.target_root:
            print("MISSING_TARGET_ROOT: --check-live-parity requires at least one --target-root", file=sys.stderr)
            return 1
        if args.require_approved or args.check_diff_scope is not None:
            spec_errors, allowed, frozen = validate_spec(
                Path(args.spec),
                require_approved=args.require_approved,
            )
            errors.extend(spec_errors)
            if not spec_errors and args.check_diff_scope is not None:
                errors.extend(check_diff_scope(repo, args.check_diff_scope, allowed, frozen))
        errors.extend(
            check_live_parity(
                repo,
                [Path(p) for p in args.target_root],
                [Path(p) for p in args.hooks_root],
            )
        )
    else:
        spec_errors, allowed, frozen = validate_spec(
            Path(args.spec),
            require_approved=args.require_approved,
        )
        errors.extend(spec_errors)
        if not spec_errors and args.check_diff_scope is not None:
            errors.extend(check_diff_scope(repo, args.check_diff_scope, allowed, frozen))

    if errors:
        for err in errors:
            print(err, file=sys.stderr)
        return 1
    if args.check_live_parity:
        print("LIVE_PARITY_OK")
    else:
        print("UPGRADE_SPEC_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
