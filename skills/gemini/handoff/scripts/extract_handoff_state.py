#!/usr/bin/env python3
"""Hardened handoff state generator, --write-auto updater, --lint & zero-trust --boot verifier.

Incorporates v3.2 Two-Layer Plan architecture, frozen minimal static VERIFY gate,
VERIFY_RECEIPT.json evidence validation, and non-fatal worktree sprawl warnings.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
import posixpath
import re
import subprocess
import sys
from pathlib import Path, PureWindowsPath

HARD_MAX_LINES = 50
MASTER_PLAN_HARD_MAX_LINES = 80
MASTER_PLAN_HARD_MAX_BYTES = 16384
PHASE_CARD_HARD_MAX_LINES = 200
PHASE_CARD_HARD_MAX_BYTES = 32768
WORKTREE_WARN_THRESHOLD = 6
FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")
SCHEMA_MARKER_RE = re.compile(r"\bplan[_-]?schema\b\s*[:\uff1a]", re.IGNORECASE)
MASTER_PLAN_NAME_RE = re.compile(r"01_.*_master_plan\.md", re.IGNORECASE)
METADATA_RE = re.compile(
    r"^[ \t]*(plan_schema|plan_version|status|parent_plan|verify_exit_code|verify_evidence)[ \t]*[:\uff1a]",
    re.IGNORECASE,
)
HEADER_RE = re.compile(
    r"^# HANDOFF · ([^·]+) · mode=(NORMAL|STUCK) · plan=v(\d+\.\d+)"
    r"(?: · anchor=pass@(?P<anchor_sha>[0-9a-f]{4,40}))?"
    r"(?: \(one-shot baton, <=(?P<cap_en>\d+) lines\)|\uff08\u4e00\u6b21\u6027\u63a5\u529b\u68d2\uff0c≤(?P<cap_zh>\d+) \u884c\uff09)$"
)
PROJECT_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
WINDOWS_RESERVED_SLUGS = frozenset(
    {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
)
PROJECTS_ROOT_ENV = "ANTI_DRIFT_PROJECTS_ROOT"
RAW_PLAN_VER_RE = re.compile(r"^[ \t]*\W*plan_version\W*:.*$", flags=re.MULTILINE | re.IGNORECASE)
STEP_LINE_RE = re.compile(r"^[ \t]*(?:[-*+]|\d+\.)[ \t]+\[(.)\][ \t]*(.*)$", flags=re.MULTILINE)
VERSION_TAG_RE = re.compile(r"(?<![\w.])@v(\d+\.\d+)(?![\d.])")
CARRY_TAG_RE = re.compile(r"(?<![\w.])carry:v(\d+\.\d+)(?![\d.])")
DEPS_TAG_RE = re.compile(r"\bdeps=([\w,]+)")
GPU01_INFO_RE = re.compile(
    r"^(?:[\w./-]+@[0-9a-f]{7,40}[ \t]+dirty=(?:yes|no)(?:[ \t]+jobs=[\w,-]+)?|N/A-local-only)$"
)
OPINION_WORDS_RE = re.compile(
    r"(\bprobably\b|\blikely\b|\bseems\b|\bi think\b|\bi believe\b|\bpromising\b"
    r"|\bmaybe\b|\bmight\b|\bcould\b|\bappears\b|\blooks like\b|\bsuspect\b|\bpresumably\b"
    r"|\u6211\u89c9\u5f97|\u53ef\u80fd\u662f|\u5927\u6982|\u731c\u6d4b|\u7591\u4f3c|\u5e94\u8be5|\u4f30\u8ba1|\u4f3c\u4e4e|\u770b\u8d77\u6765|\u597d\u50cf|\u4e5f\u8bb8|\u6216\u8bb8|\u63a8\u6d4b|\u611f\u89c9)",
    flags=re.IGNORECASE,
)
PLACEHOLDER_TOKENS = frozenset({"none", "todo", "tbd", "null", "n/a", "na", "?", "-", "...", "\u65e0"})
EVIDENCE_ASSIGN_RE = re.compile(r"(?:^|\s)evidence=(.*)$", flags=re.IGNORECASE)
QUOTED_EV_RE = re.compile(r'^([\'"])(.+?)\1(?::L?\d+(?:-L?\d+)?)?(?:\s|$)', flags=re.IGNORECASE)
TEST_SPEC_CAPTURE_RE = re.compile(r"(?:(?<!\w)test|\u9a8c\u8bc1)[ \t]*[:\uff1a][ \t]*(\S+)", flags=re.IGNORECASE)
REMOTE_EVIDENCE_PREFIXES = ("remote:", "gpu01:", "cluster:", "run:", "commit:")
LINE_ANCHOR_RE = re.compile(r":L?\d+(?:-L?\d+)?$", flags=re.IGNORECASE)
EVIDENCE_STRIP_CHARS = ".,;:!?\u3002\uff1b\uff0c\uff01\uff1f\"'`()[]<>-—…"
VERIFY_RECEIPT_NAME_RE = re.compile(r"^verify_receipt.*\.json$", re.IGNORECASE)
NARRATIVE_SELF_EVIDENCE_RE = re.compile(r"^(?:progress|00_session_handoff|01_.*_master_plan)\.md$", re.IGNORECASE)
PLANNING_DOC_STEM_RE = re.compile(
    r"(?:(?:^|[^A-Za-z0-9])(?:(?i:plan|roadmap|blueprint)(?:$|[^A-Za-z0-9]|(?=[0-9]))|(?:[Pp]lan|[Rr]oadmap|[Bb]lueprint)(?=[A-Z]))"
    r"|[a-z0-9](?:Plan|Roadmap|Blueprint)(?:$|[^A-Za-z0-9]|(?=[A-Z0-9]))"
    r"|[a-z0-9](?:PLAN|ROADMAP|BLUEPRINT)(?:$|[^A-Za-z0-9]|(?=[0-9])))"
)
WIN_ABS_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")
NONE_BULLET_RE = re.compile(r"^-[ \t]*(?:none|\u65e0)[.\u3002!\uff01 \t]*$", flags=re.IGNORECASE)
H2_HEADING_RE = re.compile(r"^[ ]{0,3}##[ \t]+([^\r\n]+?)(?:[ \t]+#+)?[ \t]*\r?$", flags=re.MULTILINE)
PLAN_H2_RE = re.compile(r"^ {0,3}##(?:[ \t]+|$)(.*)$")
ATX_HEADING_RE = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
ANY_HEADING_OR_FENCE_RE = re.compile(r"^[ ]{0,3}(?:#{1,6}(?:[ \t]|$)|`{3,}|~{3,})", flags=re.MULTILINE)
SETEXT_UNDERLINE_RE = re.compile(r"^[=-]{2,}[ \t]*$")
NESTED_LIST_RE = re.compile(r"^(?:[-*+>](?:[ \t]|$)|\d+[.)](?:[ \t]|$))")
HTML_TAG_RE = re.compile(r"<[a-zA-Z!/]")
AUTO_OPEN_LINE = "<!-- AUTO extract_handoff_state.py — do not hand-edit -->"
AUTO_CLOSE_LINE = "<!-- /AUTO -->"
AUTO_MARKER_RE = re.compile(r"<!--\s*/?\s*AUTO\b", flags=re.IGNORECASE)
AUTO_BODY_PREFIXES = (
    "Plan: ", "Last-[x]: ", "Now:  - [ ] ",
    "| repo | branch | HEAD | dirty |", "|---|---|---|---|", "| local (", "| gpu01 | ",
)
LIVE_CARD_STATUSES = {"ACTIVE", "DRAFT", "BLOCKED"}
CLOSED_CARD_STATUSES = {"COMPLETED", "SUPERSEDED", "ARCHIVED"}
CARD_TOKEN_RE = re.compile(r"(?<!\w)card=(\S*)")
CARD_NAME_RE = re.compile(r"(?:phases/)?([\w.-]+\.md)", re.IGNORECASE)
WINDOWS_DEVICE_RE = re.compile(r"(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\.|$)", re.IGNORECASE)
CARD_HEADINGS = ("GOAL", "CONTEXT", "OUTPUT", "BOUNDARY", "VERIFY")
EXECUTABLE_FENCE_TAGS = {"", "bash", "sh", "shell", "zsh", "powershell", "pwsh", "ps1", "cmd", "bat", "python", "py"}
LIST_PREFIX_RE = re.compile(r"^(?:[-*+]|\d+\.)[ \t]+")
CONTAINER_PREFIX_RE = re.compile(r"^(?:>[ \t]*|(?:[-*+]|\d+[.)])[ \t]+)")
CARD_H1_H2_RE = re.compile(r"^#{1,2}(?:[ \t]|$)")
PLACEHOLDER_RE = re.compile(
    r"^(?:(?:todo|tbd|none|n/a|na|manual check)\b|\u65e0|\u5f85\u5b9a|\u5f85\u586b|\u5f85\u62cd\u677f|\u4eba\u5de5\u786e\u8ba4|<[^>]+>|\?|\.\.\.)",
    re.IGNORECASE,
)
VERIFY_NO_OP_RE = re.compile(r"(?:true|:|pass|exit[ \t]+0|echo(?:[ \t]+.*)?)(?:[ \t]+#.*)?", re.IGNORECASE)
VERIFY_BYPASS_RE = re.compile(r"(?:\|\||[;|])[ \t]*true\b|\|\|[ \t]*:(?=$|[\s;|&])", re.IGNORECASE)
GOVERNANCE_NAME_RE = re.compile(r"(?:agents|claude|gemini|00_session_handoff|01_.*_master_plan)\.md", re.IGNORECASE)
GIT_STRIP_ENV = frozenset({
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_NAMESPACE",
    "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
})
GIT_IDENTITY_ENV = frozenset({"GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"})
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _validate_max_lines(max_lines: int) -> None:
    if max_lines < 1 or max_lines > HARD_MAX_LINES:
        raise ValueError(f"INVALID_MAX_LINES: --max-lines must be between 1 and {HARD_MAX_LINES} (got {max_lines})")


def _validate_project_slug(project_slug: str) -> str:
    if (
        not isinstance(project_slug, str)
        or PROJECT_SLUG_RE.fullmatch(project_slug) is None
        or project_slug.upper() in WINDOWS_RESERVED_SLUGS
    ):
        raise ValueError(
            f"INVALID_PROJECT_SLUG: '{project_slug}' must match ^[A-Za-z0-9][A-Za-z0-9_-]{{0,63}}$ "
            "and must not be a reserved Windows device name"
        )
    return project_slug


def _resolve_init_project_dir(
    project_slug: str, project_dir: str | None, projects_root: str | None,
) -> Path:
    if project_dir is not None:
        return Path(project_dir)
    if projects_root is not None:
        return Path(projects_root.strip()).expanduser() / project_slug
    env_root = os.environ.get(PROJECTS_ROOT_ENV, "").strip()
    if env_root:
        return Path(env_root).expanduser() / project_slug
    return Path.cwd() / "projects" / project_slug


def _locate_strict_auto_span(text: str) -> tuple[list[str], int, int]:
    """Return (raw_lines_with_ends, close_idx, close_end_char) or raise ValueError on any corruption."""
    raw_lines = text.splitlines(keepends=True)
    expected_close_idx = 2 + len(AUTO_BODY_PREFIXES)
    if len(raw_lines) <= expected_close_idx:
        raise ValueError("CORRUPTED_AUTO_BLOCK: file too short to contain header and fixed AUTO block")
    if not HEADER_RE.match(raw_lines[0].rstrip("\r\n")):
        raise ValueError("CORRUPTED_AUTO_BLOCK: line 1 does not match script-generated HANDOFF header")
    if raw_lines[1].rstrip("\r\n") != AUTO_OPEN_LINE:
        raise ValueError("CORRUPTED_AUTO_BLOCK: line 2 must be exact AUTO opening marker")
    if len(AUTO_MARKER_RE.findall(text)) != 2:
        raise ValueError("CORRUPTED_AUTO_BLOCK: expected exactly one AUTO open marker and one close marker")
    close_indices = [idx for idx, ln in enumerate(raw_lines) if ln.rstrip("\r\n") == AUTO_CLOSE_LINE]
    if close_indices != [expected_close_idx]:
        raise ValueError(
            f"CORRUPTED_AUTO_BLOCK: expected single exact <!-- /AUTO --> on line {expected_close_idx + 1}, "
            f"got lines {[i + 1 for i in close_indices]}"
        )
    close_idx = close_indices[0]
    for offset, expected_prefix in enumerate(AUTO_BODY_PREFIXES):
        body_ln = raw_lines[2 + offset].rstrip("\r\n")
        if "<!--" in body_ln or "-->" in body_ln or not body_ln.startswith(expected_prefix):
            raise ValueError(
                f"CORRUPTED_AUTO_BLOCK: line {3 + offset} inside AUTO block violates schema "
                f"(expected prefix {expected_prefix!r}): {body_ln[:80]}"
            )
    close_end_char = sum(len(ln) for ln in raw_lines[:close_idx]) + len(AUTO_CLOSE_LINE)
    return raw_lines, close_idx, close_end_char


def _run_git(cwd: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    env = {
        key: value for key, value in os.environ.items()
        if key not in GIT_STRIP_ENV and (key not in GIT_IDENTITY_ENV or value.strip())
    }
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", "--no-replace-objects", *args],
        cwd=cwd, env=env, capture_output=True, check=False,
    )


def _git_bytes(cwd: Path, *args: str) -> tuple[int, bytes]:
    try:
        proc = _run_git(cwd, *args)
    except FileNotFoundError:
        return 127, b""
    return proc.returncode, proc.stdout


def _git(cwd: Path, *args: str) -> tuple[int, str]:
    rc, raw = _git_bytes(cwd, *args)
    return rc, _normalize_newlines(raw.decode("utf-8", errors="replace")).strip()


def _git_worktree_stats(root: Path) -> tuple[int, int]:
    rc, wt_raw = _git(root, "worktree", "list", "--porcelain")
    if rc != 0:
        return 0, 0
    lines = wt_raw.splitlines()
    wt_count = sum(1 for ln in lines if ln.startswith("worktree "))
    prunable = sum(1 for ln in lines if ln == "prunable" or ln.startswith("prunable "))
    return wt_count, prunable


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _strip_html_comments(line: str, in_comment: bool) -> tuple[str, bool]:
    visible = []
    while line:
        if in_comment:
            _, end, line = line.partition("-->")
            if not end:
                return "".join(visible), True
            in_comment = False
        else:
            before, start, line = line.partition("<!--")
            visible.append(before)
            in_comment = bool(start)
    return "".join(visible), in_comment


class PlanMarkdown:
    """Read structural Markdown while keeping line offsets and raw fenced commands."""

    def __init__(self, path: Path) -> None:
        self._parse(path.read_bytes())

    @classmethod
    def from_bytes(cls, raw: bytes) -> PlanMarkdown:
        markdown = cls.__new__(cls)
        markdown._parse(raw)
        return markdown

    def _parse(self, raw: bytes) -> None:
        lines = _normalize_newlines(raw.decode("utf-8-sig", errors="replace")).removesuffix("\n").split("\n")
        self.byte_count = len(raw)
        self.visible = [""] * len(lines)
        self.content = [""] * len(lines)
        self.fences: list[tuple[int, int, str, list[str]]] = []
        in_comment = False
        open_fence: tuple[str, int, str] | None = None
        for index, line in enumerate(lines):
            if open_fence is not None:
                fence, start, tag = open_fence
                if re.fullmatch(rf"[ \t]*{fence[0]}{{{len(fence)},}}[ \t]*", line):
                    self.fences.append((start, index, tag, lines[start + 1:index]))
                    open_fence = None
                else:
                    self.content[index] = line
                continue
            opener = FENCE_RE.fullmatch(line) if not in_comment else None
            if not opener:
                line, in_comment = _strip_html_comments(line, in_comment)
                opener = FENCE_RE.fullmatch(line)
            if opener:
                fence, info = opener.groups()
                tag = (info.split() or [""])[0].lower()
                open_fence = (fence, index, tag)
            else:
                self.visible[index] = self.content[index] = line

        self.frontmatter_end = 0
        self.headings = []
        if lines and lines[0] == "---":
            self.frontmatter_end = next(
                (i + 1 for i, line in enumerate(self.visible[1:], 1) if line == "---"), len(lines)
            )
            leading = self.visible[1:self.frontmatter_end - 1] if (
                self.frontmatter_end > 1 and self.visible[self.frontmatter_end - 1] == "---"
            ) else []
        for index in range(self.frontmatter_end, len(lines)):
            heading = PLAN_H2_RE.fullmatch(self.visible[index])
            if heading:
                name = re.sub(r"[ \t]+#+[ \t]*$", "", heading[1]).strip()
                self.headings.append((index, name))
        if not self.frontmatter_end:
            end = self.headings[0][0] if self.headings else len(lines)
            leading = self.visible[:end]
        self.metadata: dict[str, list[str]] = {}
        for line in leading:
            field = METADATA_RE.match(line)
            if field:
                self.metadata.setdefault(field[1].lower(), []).append(line)

    def field(self, key: str, value_pattern: str) -> str | None:
        entries = self.metadata.get(key, [])
        if len(entries) == 1:
            match = re.fullmatch(rf"{key}:[ \t]*({value_pattern})[ \t]*", entries[0])
            if match:
                return match[1]
        return None

    def duplicates(self) -> list[str]:
        return [key for key, entries in self.metadata.items() if len(entries) > 1]


def _substantive(text: str) -> bool:
    text = LIST_PREFIX_RE.sub("", text.strip()).strip()
    text = text.rstrip(".,;:!?\u3002\uff1b\uff0c\uff01\uff1f").rstrip()
    return bool(re.search(r"\w", text) and not PLACEHOLDER_RE.match(text))


def _validate_verify_section_static(card: PlanMarkdown, after: int) -> bool:
    """Frozen minimal static ## VERIFY gate (<= 40 LOC; v3.2 Threat Model / Non-Goals).

    Catches accidental prose-only, non-executable, empty, placeholder, or obvious whole-block
    no-op fences. Static Bash/CMD/Python semantic non-vacuity is an explicit Non-Goal; runtime
    non-vacuity is enforced by verify_runner.py + tamper-evident VERIFY_RECEIPT.json.
    """
    for start, _, tag, body in card.fences:
        if start <= after or tag not in EXECUTABLE_FENCE_TAGS:
            continue
        lines = [ln.strip() for ln in body if ln.strip() and not ln.lstrip().startswith("#")]
        if not lines or any(VERIFY_BYPASS_RE.search(ln) for ln in lines):
            continue
        if any(_substantive(ln) and not VERIFY_NO_OP_RE.fullmatch(ln) for ln in lines):
            return True
    return False


def _extra_card_heading(card: PlanMarkdown, goal: int) -> bool:
    section_indices = {index for index, _ in card.headings}
    for index in range(card.frontmatter_end, len(card.visible)):
        line = card.visible[index]
        if index in section_indices or (index < goal and re.match(r"^ {0,3}#(?:[ \t]|$)", line)):
            continue
        content = line.lstrip()
        while prefix := CONTAINER_PREFIX_RE.match(content):
            content = content[prefix.end():].lstrip()
        if CARD_H1_H2_RE.match(content):
            return True
    return False


def _check_live_card(
    relative: str, card: PlanMarkdown, status: str, master_name: str, plan_version: str | None,
) -> list[str]:
    errors = []
    if len(card.visible) > PHASE_CARD_HARD_MAX_LINES or card.byte_count > PHASE_CARD_HARD_MAX_BYTES:
        errors.append(f"PHASE_CARD_TOO_LONG: {relative} exceeds 200 lines or 32768 bytes")
    if plan_version is None or card.field("plan_version", r"v?\d+\.\d+") != plan_version:
        errors.append(f"PHASE_CARD_VERSION_DRIFT: {relative} must declare plan_version: {plan_version}")
    parent = card.field("parent_plan", r"\S+")
    if not parent or PureWindowsPath(parent).name != master_name:
        errors.append(f"PHASE_CARD_BAD_PARENT: {relative} must point to {master_name}")
    if tuple(name for _, name in card.headings) != CARD_HEADINGS:
        errors.append(f"PHASE_CARD_BAD_SECTIONS: {relative} must have H2s {CARD_HEADINGS} in order")
        return errors

    goal = card.headings[0][0]
    visible = card.visible
    setext = any(
        re.fullmatch(r"[ \t]*(?:-+|=+)[ \t]*", visible[i])
        and visible[i - 1].strip()
        and not ATX_HEADING_RE.match(visible[i - 1])
        for i in range(card.frontmatter_end + 1, len(visible))
    )
    if goal - card.frontmatter_end > 25 or setext or _extra_card_heading(card, goal):
        errors.append(f"PHASE_CARD_BAD_SECTIONS: {relative} has excess preamble, Setext, or an extra H1/H2")
    if status != "DRAFT":
        ends = [index for index, _ in card.headings[1:]] + [len(visible)]
        for (start, name), end in zip(card.headings, ends, strict=True):
            if not any(
                _substantive(line) and not ANY_HEADING_OR_FENCE_RE.match(line.lstrip())
                for line in card.content[start + 1:end]
            ):
                errors.append(f"PHASE_CARD_EMPTY_SECTION: {relative} needs substantive content in {name}")
        if not _validate_verify_section_static(card, card.headings[-1][0]):
            errors.append(f"PHASE_CARD_NO_EXECUTABLE_VERIFY: {relative} needs a meaningful executable fence in VERIFY")
    return errors


def _phase_files(root: Path) -> list[Path]:
    phases = root / "phases"
    return sorted(
        path for path in phases.rglob("*")
        if path.is_file() and path.suffix.lower() == ".md"
        and not (path.parent == phases and path.name.casefold() == "readme.md")
    )


def _raise_walk_error(error: OSError) -> None:
    raise error


def _is_circular_doc_name(name: str) -> bool:
    norm = name.rstrip(". ")
    return bool(NARRATIVE_SELF_EVIDENCE_RE.fullmatch(norm)) or (
        norm.lower().endswith(".md") and bool(PLANNING_DOC_STEM_RE.search(norm[:-3]))
    )


def _is_circular_remote_target(raw_target: str, *, allow_archived_phase: bool, block_governance: bool) -> bool:
    clean = raw_target.strip(EVIDENCE_STRIP_CHARS)
    for _ in range(2):
        clean = LINE_ANCHOR_RE.sub("", clean).strip(EVIDENCE_STRIP_CHARS)
    norm = posixpath.normpath(clean.replace("\\", "/"))
    segs = [segment for segment in norm.split("/") if segment and segment != "."]
    if not segs:
        return True
    base = segs[-1].rstrip(". ")
    if _is_circular_doc_name(base) or (block_governance and GOVERNANCE_NAME_RE.fullmatch(base)):
        return True
    for index, segment in enumerate(segs):
        if segment.casefold() == "phases" and base.lower().endswith(".md"):
            rest = segs[index + 1:]
            if not allow_archived_phase or len(rest) != 2 or rest[0].casefold() not in {"completed", "archived"}:
                return True
    return False


def _has_phase_component(root: Path, path: Path) -> bool:
    return path.is_relative_to(root) and any(part.casefold() == "phases" for part in path.relative_to(root).parts)


def _links_to_nested_governance(root: Path, resolved: Path) -> bool:
    for directory, subdirs, files in os.walk(root, onerror=_raise_walk_error):
        subdirs[:] = [name for name in subdirs if name.casefold() != ".git"]
        parent = Path(directory)
        in_phases = _has_phase_component(root, parent)
        for name in files:
            if (in_phases or GOVERNANCE_NAME_RE.fullmatch(name) or _is_circular_doc_name(name)) and resolved.samefile(parent / name):
                return True
    return False


REQUIRED_VERIFY_RECEIPT_KEYS = frozenset(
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


def _is_link_or_reparse(path: Path) -> bool:
    isj = getattr(os.path, "isjunction", None)
    if path.is_symlink() or (isj is not None and isj(path)):
        return True
    try:
        return bool(getattr(os.lstat(path), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False


def _has_safe_uncollapsed_path(root: Path, candidate: Path, resolved: Path) -> bool:
    if _is_link_or_reparse(candidate) or _is_link_or_reparse(resolved) or not resolved.is_relative_to(root):
        return False
    try:
        relative = candidate.relative_to(root)
    except ValueError:
        return False
    if ".." in relative.parts:
        return False
    for path in (relative, resolved.relative_to(root)):
        current = root
        for part in path.parts:
            current = current / part
            if _is_link_or_reparse(current):
                return False
    return True


def _is_verified_archived_card(root: Path, cand_path: Path, resolved: Path, stat: os.stat_result) -> bool:
    if stat.st_nlink != 1 or not resolved.is_relative_to(root):
        return False
    rel = resolved.relative_to(root).parts
    if (
        len(rel) != 3 or rel[0].casefold() != "phases" or rel[1].casefold() not in {"completed", "archived"}
        or not rel[2].rstrip(". ").lower().endswith(".md")
        or NARRATIVE_SELF_EVIDENCE_RE.fullmatch(resolved.name.rstrip(". "))
        or not _has_safe_uncollapsed_path(root, cand_path, resolved)
    ):
        return False
    card = PlanMarkdown(resolved)
    evidence = card.field("verify_evidence", r"\S(?:.*?\S)?")
    return (
        (card.field("status", r"[A-Za-z_]+") or "").upper() in {"COMPLETED", "ARCHIVED"}
        and not card.duplicates() and card.field("verify_exit_code", "0") == "0"
        and bool(evidence and _valid_receipt_evidence(root, resolved, evidence))
    )


def _sha256_variants(raw: bytes) -> set[str]:
    out = {hashlib.sha256(raw).hexdigest()}
    if b"\x00" not in raw:
        lf = raw.replace(b"\r\n", b"\n")
        out.update((hashlib.sha256(lf).hexdigest(), hashlib.sha256(lf.replace(b"\n", b"\r\n")).hexdigest()))
    return out


def _is_safe_posix_relpath(val: object) -> bool:
    return (
        isinstance(val, str) and bool(val) and val == val.strip() and "\\" not in val and "\x00" not in val
        and not val.startswith(("/", "~")) and ":" not in val
        and all(seg not in ("", ".", "..") and not seg.endswith((".", " ")) and not WINDOWS_DEVICE_RE.match(seg) for seg in val.split("/"))
    )


def _verify_receipt_contract_sha(csha: str, git_head: object, root: Path | None) -> bool:
    if root is None:
        return False
    cf = root / "contract.json"
    if not _is_link_or_reparse(cf) and cf.is_file():
        try:
            if csha in _sha256_variants(cf.read_bytes()):
                return True
        except OSError:
            pass
    if not isinstance(git_head, str) or re.fullmatch(r"[0-9a-f]{40}", git_head) is None:
        return False
    rc_top, top = _git(root, "rev-parse", "--show-toplevel")
    if rc_top != 0 or not top:
        return False
    git_root = Path(top).resolve()
    if _git(git_root, "merge-base", "--is-ancestor", git_head, "HEAD")[0] != 0:
        return False
    try:
        rel_c = (root.resolve() / "contract.json").relative_to(git_root).as_posix()
    except (OSError, ValueError):
        return False
    rc_ls, ls_raw = _git_bytes(git_root, "ls-tree", "-z", git_head, "--", rel_c)
    ls_entry = ls_raw.decode("utf-8", errors="surrogateescape").split("\x00", 1)[0] if rc_ls == 0 else ""
    if not ls_entry.startswith(("100644 blob ", "100755 blob ")) or not ls_entry.endswith(f"\t{rel_c}"):
        return False
    rc_show, blob = _git_bytes(git_root, "show", f"{git_head}:{rel_c}")
    return rc_show == 0 and csha in _sha256_variants(blob)


def _validate_verify_receipt_json(
    candidate: Path, resolved: Path, stat: os.stat_result, *, root: Path | None = None
) -> bool | None:
    """Validate named or schema-tagged receipts. Return None for other files."""
    is_named = bool(
        VERIFY_RECEIPT_NAME_RE.fullmatch(candidate.name.rstrip(". "))
        or VERIFY_RECEIPT_NAME_RE.fullmatch(resolved.name.rstrip(". "))
    )
    is_json = candidate.suffix.lower() == ".json" or resolved.suffix.lower() == ".json"
    try:
        raw_bytes = resolved.read_bytes()
    except OSError:
        return False if is_named else None
    if not is_json and not is_named and not raw_bytes.lstrip().startswith(b"{"):
        return None

    def _no_dups(pairs: list[tuple[str, object]]) -> dict:
        out: dict = {}
        for k, v in pairs:
            if k in out:
                raise ValueError(f"duplicate key: {k!r}")
            out[k] = v
        return out

    try:
        raw = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return False if is_named else None
    try:
        data = json.loads(raw, object_pairs_hook=_no_dups)
    except ValueError:
        return False if (is_named or "verify_receipt_v1" in raw) else None
    if not isinstance(data, dict) or (not is_named and data.get("schema") != "verify_receipt_v1"):
        return False if is_named else None
    if _is_link_or_reparse(candidate) or _is_link_or_reparse(resolved) or stat.st_nlink != 1:
        return False
    if root is not None and not _has_safe_uncollapsed_path(root, candidate, resolved):
        return False
    if not REQUIRED_VERIFY_RECEIPT_KEYS.issubset(data.keys()):
        return False
    exit_code, red_ec, receipt_sha = data.get("exit_code"), data.get("red_exit_code"), data.get("receipt_sha256")
    argv = data.get("argv")
    if (
        data.get("schema") != "verify_receipt_v1"
        or data.get("passed") is not True
        or type(exit_code) is not int or exit_code != 0
        or (red_ec is not None and (type(red_ec) is not int or red_ec == 0))
        or not isinstance(argv, list) or not argv or not all(isinstance(x, str) and x for x in argv)
        or not isinstance(receipt_sha, str) or SHA256_HEX_RE.fullmatch(receipt_sha) is None
    ):
        return False
    if "git_clean" in data and data["git_clean"] is not True:
        return False
    for map_key in ("inputs", "artifacts"):
        if map_key in data:
            val = data[map_key]
            if not isinstance(val, dict) or not all(
                _is_safe_posix_relpath(k) and isinstance(v, str) and SHA256_HEX_RE.fullmatch(v)
                for k, v in val.items()
            ):
                return False
    if "contract_sha256" in data:
        csha = data["contract_sha256"]
        if not isinstance(csha, str) or SHA256_HEX_RE.fullmatch(csha) is None:
            return False
        if not _verify_receipt_contract_sha(csha, data.get("git_head"), root):
            return False
    body = {k: v for k, v in data.items() if k != "receipt_sha256"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest() == receipt_sha


def _valid_receipt_evidence(root: Path, card_path: Path, evidence: str) -> bool:
    remote = re.fullmatch(r"(?:remote|gpu01|cluster):([^\s:]+)(?::L?\d+(?:-L?\d+)?)?", evidence)
    if remote:
        target = remote[1].strip("\"'`")
        return (
            _substantive(target) and target.casefold() not in PLACEHOLDER_TOKENS
            and not _is_circular_remote_target(remote[1], allow_archived_phase=False, block_governance=True)
        )
    if re.fullmatch(r"commit:[0-9a-fA-F]{7,40}", evidence):
        return True
    path = PureWindowsPath(evidence)
    if path.anchor or ":" in evidence or evidence.startswith("~"):
        return False
    if any(part.endswith((".", " ")) or WINDOWS_DEVICE_RE.match(part) for part in path.parts):
        return False
    candidate = root.joinpath(*path.parts)
    try:
        resolved = candidate.resolve()
        if any(
            GOVERNANCE_NAME_RE.fullmatch(path.name) or _is_circular_doc_name(path.name)
            or _has_phase_component(root, path)
            for path in (candidate, resolved)
        ):
            return False
        if not resolved.is_relative_to(root) or not resolved.is_file() or resolved.samefile(card_path):
            return False
        stat = resolved.stat()
        if stat.st_size == 0 or any(
            resolved.samefile(path) for path in root.iterdir()
            if GOVERNANCE_NAME_RE.fullmatch(path.name) and path.is_file()
        ):
            return False
        receipt_verdict = _validate_verify_receipt_json(candidate, resolved, stat, root=root)
        if receipt_verdict is not None:
            return receipt_verdict
        return stat.st_nlink == 1 or not _links_to_nested_governance(root, resolved)
    except (OSError, RuntimeError, ValueError):
        return False


def _schema_marker_count(markdown: PlanMarkdown) -> int:
    return sum(len(SCHEMA_MARKER_RE.findall(line)) for line in markdown.visible)


def _is_explicit_schema2(markdown: PlanMarkdown) -> bool:
    return markdown.field("plan_schema", "2") == "2" and _schema_marker_count(markdown) == 1


def _historical_schema2(git_root: Path, relpath: str) -> bool | None:
    rc, revs = _git(
        git_root, "--literal-pathspecs", "log", "-n", "20", "-G", "plan_schema:", "--format=%H", "--", relpath,
    )
    if rc:
        return None if _git(git_root, "rev-parse", "--verify", "--quiet", "HEAD")[0] == 0 else False
    for rev in dict.fromkeys(revs.split()):
        rc, raw = _git_bytes(git_root, "show", f"{rev}:{relpath}")
        if rc == 0 and _is_explicit_schema2(PlanMarkdown.from_bytes(raw)):
            return True
    return False


def _inspect_schema_marker(
    root: Path, master: Path, markdown: PlanMarkdown, errors: list[str],
) -> tuple[bool, Path | None]:
    explicit = _is_explicit_schema2(markdown)
    if not explicit and _schema_marker_count(markdown):
        errors.append("PLAN_SCHEMA_UNPARSEABLE: expected a single leading 'plan_schema: 2'")
    rc, top = _git(root, "rev-parse", "--show-toplevel")
    git_root = Path(top).resolve() if rc == 0 and top else None
    if git_root is not None and not explicit:
        relpath = master.relative_to(git_root).as_posix()
        historical = _historical_schema2(git_root, relpath)
        if historical:
            errors.append(f"PLAN_SCHEMA_DOWNGRADE: {master.name} previously declared plan_schema: 2")
        elif historical is None:
            errors.append(f"PLAN_SCHEMA_HISTORY_UNAVAILABLE: Git could not inspect {relpath}")
    return explicit, git_root


def _parse_card_bindings(
    steps: list[tuple[str, str]], strict: bool, errors: list[str],
) -> dict[str, str]:
    bindings = {}
    has_follow_up = False
    for state, body in reversed(steps):
        tokens = CARD_TOKEN_RE.findall(body)
        match = CARD_NAME_RE.fullmatch(tokens[0]) if len(tokens) == 1 else None
        if tokens:
            if not match or ".." in tokens[0] or WINDOWS_DEVICE_RE.match(match[1]):
                errors.append(f"INVALID_PHASE_CARD_PATH: expected one canonical card= binding in '{body}'")
            else:
                bindings[body] = match[1]
        elif strict and state in (" ", "x", "X"):
            errors.append(f"MISSING_STEP_CARD_BINDING: {body}")
        if strict and state == "~" and not has_follow_up:
            note = re.sub(r"(?<!\w)(?:@v|carry:v|card=|deps=)\S+", "", body)
            note = note.strip().split(maxsplit=1)
            if len(note) < 2 or not _substantive(note[1]):
                errors.append(f"INVALID_SUPERSEDED_STEP: add a replacement step or a reason for '{body}'")
        has_follow_up |= state == " "
    return bindings


def _check_two_layer_plan(
    root: Path, master: Path, markdown: PlanMarkdown, plan: dict, steps: list[tuple[str, str]],
    cards: dict[Path, PlanMarkdown], git_root: Path | None,
) -> None:
    errors = plan["drift_errors"]
    strict = plan["mode"] == "schema2"
    if len(markdown.visible) > MASTER_PLAN_HARD_MAX_LINES or markdown.byte_count > MASTER_PLAN_HARD_MAX_BYTES:
        errors.append(f"MASTER_PLAN_TOO_LONG: {master.name} exceeds 80 lines or 16384 bytes")
    if strict:
        anchors = False
        ends = [index for index, _ in markdown.headings[1:]] + [len(markdown.visible)]
        for (start, name), end in zip(markdown.headings, ends):
            body = markdown.visible[start + 1:end]
            if "checklist" in name.casefold() or any(STEP_LINE_RE.fullmatch(line) for line in body):
                break
            if sum(bool(LIST_PREFIX_RE.match(line.lstrip())) and _substantive(line) for line in body) >= 3:
                anchors = True
                break
        if not anchors:
            errors.append("MASTER_PLAN_MISSING_ANCHORS: add an H2 with three hard anchors before the checklist")

    bindings = _parse_card_bindings(steps, strict, errors)
    _check_card_lifecycle(root, master, plan, cards, bindings, git_root)


def _check_card_lifecycle(
    root: Path, master: Path, plan: dict, cards: dict[Path, PlanMarkdown],
    bindings: dict[str, str], git_root: Path | None,
) -> None:
    errors = plan["drift_errors"]
    lifecycle = "PHASE_CARD_LIFECYCLE_ERROR:"
    receipt = "UNVERIFIED_COMPLETED_PHASE_CARD:"
    indexed: dict[str, tuple[Path, str, bool]] = {}
    live_cards = []
    for path, markdown in cards.items():
        rel = path.relative_to(root)
        live = len(rel.parts) == 2
        archived = len(rel.parts) == 3 and rel.parts[1] in {"completed", "archived"}
        status = (markdown.field("status", r"[A-Za-z_]+") or "").upper()
        if path.resolve() != path or not (live or archived):
            errors.append(f"{lifecycle} {rel.as_posix()} is outside canonical card locations")
        if status not in (LIVE_CARD_STATUSES if live else CLOSED_CARD_STATUSES):
            errors.append(f"{lifecycle} {rel.as_posix()} has missing, invalid, or misplaced status")
        duplicates = markdown.duplicates()
        if duplicates:
            errors.append(f"{lifecycle} {rel.as_posix()} has duplicate metadata: {', '.join(duplicates)}")
        if path.name.casefold() in indexed:
            errors.append(f"{lifecycle} duplicate card basename {path.name}")
        indexed[path.name.casefold()] = (path, status, archived)
        if live:
            live_cards.append((path, status))

    opens = plan["active_open"]
    open_names = {bindings[step].casefold() for step in opens if step in bindings}
    done_names = {bindings[step].casefold() for step in plan["done"] if step in bindings}
    live_names = {path.name.casefold() for path, _ in live_cards}
    first_card = bindings.get(opens[0]) if opens else None
    if len(live_cards) > 1 or (live_cards and (not opens or plan["status_done"])):
        errors.append(f"{lifecycle} expected at most one live card, and none when the plan is closed")
    if open_names & {name for name, (_, _, archived) in indexed.items() if archived}:
        errors.append(f"{lifecycle} open steps reference archived cards")
    for name in sorted((done_names & open_names) - live_names):
        errors.append(f"{lifecycle} partially completed phase {name} requires a live card")
    if (
        first_card and not live_cards and not plan["status_done"]
        and first_card.casefold() not in indexed and first_card.casefold() not in done_names
    ):
        plan["notices"].append(f"NEXT_PHASE_CARD_REQUIRED: inspect prior receipts, then author phases/{first_card}")

    superseded = {bindings[step].casefold() for step in plan["superseded"] if step in bindings}
    for path, status in live_cards:
        name = path.name.casefold()
        rel = path.relative_to(root).as_posix()
        if first_card and name != first_card.casefold():
            errors.append(f"{lifecycle} {rel} does not match first open card {first_card}")
        if status == "DRAFT" and name in done_names:
            errors.append(f"{lifecycle} completed steps reference DRAFT card {rel}")
        if name in superseded - open_names:
            errors.append(f"{lifecycle} superseded card {rel} must be archived")
        errors.extend(_check_live_card(rel, cards[path], status, master.name, plan["version_field"]))
        plan["notices"].append(f"active_card={rel} ({status})")
        if plan["mode"] == "auto2" and name not in open_names:
            plan["notices"].append(f"auto2_notice: active card {rel} not bound via card=")
        if git_root is not None:
            git_path = path.relative_to(git_root).as_posix()
            if _git(git_root, "--literal-pathspecs", "ls-files", "--error-unmatch", "--", git_path)[0] == 1:
                plan["untracked_card"] = git_path
                plan["notices"].append(f"UNTRACKED_PHASE_CARD_WARNING: commit {rel} alongside the Master Plan")

    for name in sorted(done_names - open_names):
        tracked = indexed.get(name)
        if not tracked or not tracked[2] or tracked[1] not in {"COMPLETED", "ARCHIVED"}:
            errors.append(f"{receipt} {name} must be archived with COMPLETED or ARCHIVED status")
            continue
        path = tracked[0]
        markdown = cards[path]
        evidence = markdown.field("verify_evidence", r"\S(?:.*?\S)?")
        if markdown.field("verify_exit_code", "0") != "0" or not evidence or not _valid_receipt_evidence(
            root, path, evidence,
        ):
            errors.append(f"{receipt} {path.relative_to(root).as_posix()} needs exit code 0 and valid evidence")


def _empty_plan(name: str, error: str) -> dict:
    return {
        "mode": "legacy", "name": name, "plan_version": None, "done": [], "active_open": [],
        "superseded": [], "computed_now": "NONE", "notices": [], "untracked_card": None,
        "drift_errors": [error],
    }


def inspect_plan(root: Path) -> dict:
    root = root.resolve()
    matches = sorted(
        p for p in root.iterdir() if p.is_file() and MASTER_PLAN_NAME_RE.fullmatch(p.name)
    )
    if not matches:
        return _empty_plan("none", "MISSING_PLAN: expected exactly one 01_*_Master_Plan.md")
    if len(matches) > 1:
        return _empty_plan("ambiguous", f"AMBIGUOUS_PLAN: multiple master plans found: {[p.name for p in matches]}")

    cand = matches[0]
    markdown = PlanMarkdown(cand)
    drift_errors: list[str] = []
    explicit, git_root = _inspect_schema_marker(root, cand, markdown, drift_errors)
    raw_vers = RAW_PLAN_VER_RE.findall("\n".join(markdown.visible))
    version_field = markdown.field("plan_version", r"v?\d+\.\d+")
    if len(raw_vers) != 1 or version_field is None:
        drift_errors.append(f"PLAN_VERSION_UNPARSEABLE: expected single 'plan_version: X.Y', found {raw_vers}")
        plan_ver = None
    else:
        plan_ver = version_field.removeprefix("v")
    for key in markdown.duplicates():
        if key not in {"plan_schema", "plan_version"}:
            drift_errors.append(f"DUPLICATE_PLAN_METADATA: {cand.name} has multiple {key} fields")

    done, active_open, superseded = [], [], []
    steps = [(s, b.strip()) for s, b in STEP_LINE_RE.findall("\n".join(markdown.visible[markdown.frontmatter_end:]))]
    for state, clean in steps:
        if not clean:
            drift_errors.append("EMPTY_STEP: checklist item has empty body")
            continue
        if state not in (" ", "x", "X", "~"):
            drift_errors.append(f"UNKNOWN_STEP_STATE: '[{state}]' in '{clean}' (use [ ], [x], or [~])")
            continue
        if state == "~":
            superseded.append(clean)
            continue

        tags = VERSION_TAG_RE.findall(clean)
        if len(tags) == 0:
            drift_errors.append(f"UNTAGGED_STEP: active/done step must carry '@vX.Y': {clean}")
            step_ver = None
        elif len(tags) > 1:
            drift_errors.append(f"MULTI_TAG_STEP: multiple '@vX.Y' tags on step: {clean}")
            step_ver = tags[0]
        else:
            step_ver = tags[0]

        carries = CARRY_TAG_RE.findall(clean)
        carry_ver = carries[0] if len(carries) == 1 else None
        if len(carries) > 1:
            drift_errors.append(f"MULTI_CARRY_TAG: multiple carry:vX.Y tags on step: {clean}")
        if "carry:" in clean and not carries:
            drift_errors.append(f"INVALID_CARRY_SYNTAX: use 'carry:vX.Y' (e.g. carry:v1.1): {clean}")

        deps_m = DEPS_TAG_RE.search(clean)
        deps_tokens = set(deps_m.group(1).split(",")) if deps_m else set()

        if plan_ver and step_ver and step_ver != plan_ver and "model" in deps_tokens and carry_ver != plan_ver:
            drift_errors.append(
                f"PLAN_CHECKLIST_DRIFT: old step '@v{step_ver}' with deps containing 'model' must be "
                f"marked '- [~]' (superseded) or 'carry:v{plan_ver}' under plan_version v{plan_ver}: {clean}"
            )

        if state in ("x", "X"):
            done.append(clean)
        else:
            if plan_ver is None or step_ver == plan_ver or carry_ver == plan_ver:
                active_open.append(clean)
            else:
                drift_errors.append(
                    f"STALE_OPEN_STEP: open step '@v{step_ver}' is neither superseded '[~]' nor "
                    f"carried via 'carry:v{plan_ver}' under v{plan_ver}: {clean}"
                )

    status_done = markdown.field("status", "DONE") == "DONE"
    if status_done and active_open:
        drift_errors.append(f"PLAN_CHECKLIST_DRIFT: {cand.name} declares status: DONE with active open steps")
    elif plan_ver and not active_open and not status_done:
        drift_errors.append(
            f"PLAN_CHECKLIST_DRIFT: plan_version is v{plan_ver}, but zero active open steps exist in {cand.name}!"
        )

    cards = {path: PlanMarkdown(path) for path in _phase_files(root)}
    auto = any(CARD_TOKEN_RE.search(body) for _, body in steps) or any(
        "parent_plan" in card.metadata or any(
            (match := re.fullmatch(r"status:[ \t]*([A-Za-z_]+)[ \t]*", line))
            and match[1].upper() in LIVE_CARD_STATUSES | CLOSED_CARD_STATUSES
            for line in card.metadata.get("status", [])
        )
        for card in cards.values()
    )
    plan = {
        "mode": "schema2" if explicit else "auto2" if auto else "legacy",
        "name": cand.name, "plan_version": plan_ver, "version_field": version_field,
        "done": done, "active_open": active_open, "superseded": superseded, "status_done": status_done,
        "computed_now": active_open[0] if active_open else ("DONE" if status_done else "NONE"),
        "drift_errors": drift_errors, "notices": [], "untracked_card": None,
    }
    if plan["mode"] != "legacy":
        _check_two_layer_plan(root, cand, markdown, plan, steps, cards, git_root)
    if git_root is not None:
        wt_count, prunable = _git_worktree_stats(root)
        if prunable > 0 or wt_count > WORKTREE_WARN_THRESHOLD:
            plan["notices"].append(
                f"WORKTREE_SPRAWL_WARNING: {wt_count} worktrees ({prunable} prunable); "
                "run 'git worktree prune' / 'git worktree remove'"
            )
    elif plan["mode"] == "schema2":
        plan["notices"].append("LOCAL_WORKSPACE_NOT_GIT_WARNING: coordinator workspace is outside Git")
    return plan


def _git_dirty(root: Path, untracked_card: str | None = None) -> tuple[int, bool]:
    rc, status = _git(root, "status", "--porcelain", "-z", "--untracked-files=all", "--", ".", ":!00_SESSION_HANDOFF.md")
    allowed = f"?? {untracked_card}" if untracked_card else ""
    return rc, any(entry and entry != allowed for entry in status.split("\0"))


def _build_auto_lines(
    root: Path, gpu01_info: str, mode: str, max_lines: int = 50, timestamp: str | None = None,
    *, anchor_sha: str | None = None, local_head: str | None = None, plan: dict | None = None,
    header_style: str = "en",
) -> list[str]:
    now_str = timestamp or dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    agents_path = root / "AGENTS.md"
    agents_sha = hashlib.sha256(agents_path.read_bytes()).hexdigest()[:7] if agents_path.is_file() else "missing"
    if plan is None:
        plan = inspect_plan(root)
    plan_ver_disp = plan["plan_version"] or "INVALID"
    rc, inside = _git(root, "rev-parse", "--is-inside-work-tree")
    if rc == 0 and inside == "true":
        _, branch = _git(root, "branch", "--show-current")
        _, head = _git(root, "rev-parse", "--short", "HEAD")
        head = local_head or head
        _, dirty = _git_dirty(root, plan["untracked_card"])
        wt_count, prunable = _git_worktree_stats(root)
        live_wt_count = max(0, wt_count - prunable)
        branch_disp = f"{branch or 'HEAD'} ({live_wt_count} worktrees)" if live_wt_count > 1 else (branch or "HEAD")
        local_git_row = f"| local ({root.name}) | {branch_disp} | {head or 'none'} | {'yes' if dirty else 'no'} |"
    else:
        local_git_row = f"| local ({root.name}) | n/a | not-git | n/a |"

    last_done = plan["done"][-1] if plan["done"] else "none"
    computed_now = (
        "BLOCKED: plan revision / PI triage required (STUCK mode)"
        if mode.upper() == "STUCK"
        else plan["computed_now"]
    )
    active_total = len(plan["done"]) + len(plan["active_open"])
    anchor_suffix = f" · anchor=pass@{anchor_sha}" if anchor_sha else ""
    header_suffix = (
        f"\uff08\u4e00\u6b21\u6027\u63a5\u529b\u68d2\uff0c≤{max_lines} \u884c\uff09"
        if header_style == "zh"
        else f" (one-shot baton, <={max_lines} lines)"
    )
    return [
        f"# HANDOFF · {now_str} · mode={mode.upper()} · plan=v{plan_ver_disp}{anchor_suffix}{header_suffix}",
        "<!-- AUTO extract_handoff_state.py — do not hand-edit -->",
        (
            f"Plan: {plan['name']} (v{plan_ver_disp}) · {len(plan['done'])}/{active_total} active done "
            f"({len(plan['superseded'])} superseded) · AGENTS.md @ {agents_sha}"
        ),
        f"Last-[x]: {last_done}",
        f"Now:  - [ ] {computed_now}",
        "| repo | branch | HEAD | dirty |",
        "|---|---|---|---|",
        local_git_row,
        f"| gpu01 | {gpu01_info} | - | - |",
        "<!-- /AUTO -->",
    ]


def render_auto_block(
    project_dir: Path, gpu01_info: str, mode: str = "NORMAL", max_lines: int = 50
) -> str:
    return "\n".join(_build_auto_lines(project_dir.resolve(), gpu01_info, mode, max_lines=max_lines))


def _parse_bullets_strict(section_name: str, body: str, errors: list[str]) -> list[list[str]]:
    """Return list of bullets, where each bullet is a list of its physical stripped lines."""
    bullets: list[list[str]] = []
    sec_tag = section_name.upper().replace(" ", "_")
    for raw_ln in body.splitlines():
        stripped = raw_ln.strip()
        if not stripped:
            continue
        if "<!--" in raw_ln or "-->" in raw_ln:
            errors.append(f"FORBIDDEN_HTML_COMMENT_IN_BODY: HTML comments forbidden in {section_name}: {stripped}")
            continue
        if HTML_TAG_RE.search(stripped):
            errors.append(f"FORBIDDEN_HTML_IN_BODY: raw HTML forbidden in {section_name}: {stripped}")
            continue
        if ANY_HEADING_OR_FENCE_RE.match(raw_ln) or ANY_HEADING_OR_FENCE_RE.match(stripped):
            errors.append(f"INVALID_LINE_IN_{sec_tag}: headings/fences forbidden inside section: {stripped}")
            continue
        if SETEXT_UNDERLINE_RE.match(stripped):
            errors.append(f"INVALID_LINE_IN_{sec_tag}: setext underline forbidden inside section: {stripped}")
            continue
        if raw_ln.startswith("- "):
            bullets.append([stripped])
        elif raw_ln.startswith(("  ", "\t")) and bullets:
            if NESTED_LIST_RE.match(stripped):
                errors.append(f"NESTED_LIST_FORBIDDEN_IN_{sec_tag}: nested list items are forbidden: {stripped}")
                continue
            if NONE_BULLET_RE.fullmatch(bullets[-1][0]):
                errors.append(f"MIXED_NONE_BULLET: {section_name} cannot append continuation lines to '- none': {stripped}")
            else:
                bullets[-1].append(stripped)
        else:
            errors.append(f"INVALID_LINE_IN_{sec_tag}: only '- ' bullets allowed, got: {stripped}")
    if not bullets:
        errors.append(f"EMPTY_SECTION_{sec_tag}: write '- none' if empty")
    return bullets


def _validate_claim_evidence(bullet_lines: list[str], root: Path, errors: list[str]) -> None:
    joined = " ".join(bullet_lines)
    ev_m = None
    for ln in bullet_lines:
        m = EVIDENCE_ASSIGN_RE.search(ln)
        if m:
            ev_m = m
            break
    if not ev_m:
        errors.append(f"UNVERIFIED_CLAIM: must cite valid 'evidence=<path/run>': {joined}")
        return
    ev_tail = ev_m.group(1)
    if not ev_tail or ev_tail[0].isspace():
        errors.append(f"UNVERIFIED_CLAIM: empty 'evidence=' target: {joined}")
        return

    stripped_tail = ev_tail.strip()
    quoted_m = QUOTED_EV_RE.match(stripped_tail)
    if quoted_m:
        raw_ev = quoted_m.group(2).strip()
        first_tok = raw_ev
    else:
        raw_ev = stripped_tail
        first_tok = raw_ev.split()[0]

    if not raw_ev:
        errors.append(f"UNVERIFIED_CLAIM: empty 'evidence=' target: {joined}")
        return

    if first_tok.lower().startswith(REMOTE_EVIDENCE_PREFIXES):
        prefix, rest = first_tok.split(":", 1)
        rest_base = LINE_ANCHOR_RE.sub("", LINE_ANCHOR_RE.sub("", rest.strip()).strip().strip("\"'")).strip()
        rest_norm = rest_base.strip(EVIDENCE_STRIP_CHARS).lower()
        if not rest_base or rest_base.startswith(":") or not rest_norm or rest_norm in PLACEHOLDER_TOKENS:
            errors.append(f"INVALID_REMOTE_EVIDENCE: empty or placeholder target after '{prefix}:': {joined}")
        elif _is_circular_remote_target(rest, allow_archived_phase=True, block_governance=False):
            errors.append(f"CIRCULAR_CLAIM_EVIDENCE: {joined}")
        return

    first_norm = first_tok.strip(EVIDENCE_STRIP_CHARS).lower()
    if not first_norm or first_norm in PLACEHOLDER_TOKENS:
        errors.append(f"UNVERIFIED_CLAIM: placeholder 'evidence={first_tok}' is forbidden: {joined}")
        return

    ev_target = LINE_ANCHOR_RE.sub("", raw_ev).strip()
    ev_norm = ev_target.strip(EVIDENCE_STRIP_CHARS).lower()
    if not ev_target or not ev_norm or ev_norm in PLACEHOLDER_TOKENS:
        errors.append(f"UNVERIFIED_CLAIM: empty local 'evidence=' target: {joined}")
        return

    cand_path = Path(ev_target) if (WIN_ABS_PATH_RE.match(ev_target) or Path(ev_target).is_absolute()) else (root / ev_target)
    if not cand_path.is_file():
        errors.append(
            f"MISSING_LOCAL_EVIDENCE: '{ev_target}' is not an existing local file (prefix remote paths with 'remote:' or 'gpu01:'): {joined}"
        )
        return

    try:
        resolved = cand_path.resolve()
        stat = resolved.stat()
        if _is_verified_archived_card(root, cand_path, resolved, stat):
            return
        if (
            _is_circular_doc_name(cand_path.name) or _is_circular_doc_name(resolved.name)
            or _has_phase_component(root, cand_path) or _has_phase_component(root, resolved)
            or (stat.st_nlink > 1 and _links_to_nested_governance(root, resolved))
        ):
            errors.append(f"CIRCULAR_CLAIM_EVIDENCE: {joined}")
        elif _validate_verify_receipt_json(cand_path, resolved, stat, root=root) is False:
            errors.append(f"INVALID_VERIFY_RECEIPT: {joined}")
    except (OSError, RuntimeError, ValueError) as exc:
        errors.append(f"UNVERIFIED_CLAIM: cannot inspect '{ev_target}': {exc}")


def _has_valid_test_spec(bullet: str) -> bool:
    for m in TEST_SPEC_CAPTURE_RE.finditer(bullet):
        tok = m.group(1).strip(".,;:!?\u3002\uff1b\uff0c\uff01\uff1f\"'`()[]<>-—…")
        if tok and tok.lower() not in PLACEHOLDER_TOKENS:
            return True
    return False


def _matches_handoff_head(root: Path, sha: str) -> bool:
    if _git(root, "merge-base", "--is-ancestor", sha, "HEAD")[0] != 0:
        return False
    rc, diff = _git(root, "diff", "--no-ext-diff", "--no-renames", "--no-relative", "--name-only", "-z", sha, "HEAD", "--")
    return rc == 0 and diff in {"", "00_SESSION_HANDOFF.md\0"}


def lint_or_boot(
    project_dir: Path, max_lines: int = 50, *, anchor: dict | None = None, no_smoke: bool = False,
    plan: dict | None = None,
) -> tuple[int, list[str], str]:
    try:
        _validate_max_lines(max_lines)
    except ValueError as exc:
        return 1, [str(exc)], ""

    root = project_dir.resolve()
    if plan is None:
        plan = inspect_plan(root)
    errors: list[str] = list(plan["drift_errors"])
    probe_failed = bool(anchor and not anchor["ok"] and anchor["status"] == "BASELINE_PROBE_FAILED")
    if anchor and not anchor["ok"] and not probe_failed:
        errors.append(anchor["error"])

    path = root / "00_SESSION_HANDOFF.md"
    if not path.is_file():
        return 1, [*errors, "MISSING_HANDOFF: 00_SESSION_HANDOFF.md does not exist"], ""

    text = _normalize_newlines(path.read_bytes().decode("utf-8-sig", errors="replace"))
    lines = text.splitlines()
    if len(lines) > max_lines:
        errors.append(f"TOO_LONG: {len(lines)} lines > cap {max_lines} (overwrite, never append!)")

    hdr_m = HEADER_RE.match(lines[0]) if lines else None
    if not hdr_m:
        errors.append("BAD_HEADER: line 1 must match script-generated '# HANDOFF · ...' header")
        return 1, errors, ""
    ts_str, mode_str, hdr_plan_ver = hdr_m.group(1).strip(), hdr_m.group(2), hdr_m.group(3)
    header_style = "zh" if hdr_m.group("cap_zh") else "en"
    hdr_cap_str = hdr_m.group("cap_en") or hdr_m.group("cap_zh")
    anchor_sha = hdr_m.group("anchor_sha")
    _ = no_smoke
    valid_anchor = bool(
        anchor_sha and mode_str == "NORMAL" and anchor and anchor["ok"] and anchor["status"] == "PASS"
        and anchor["probe"] == "pass" and _matches_handoff_head(root, anchor_sha)
    )
    if anchor_sha and not valid_anchor:
        errors.append(f"INVALID_HANDOFF_ANCHOR: anchor=pass@{anchor_sha} is not verified for the current HEAD")
    if probe_failed and mode_str != "STUCK":
        errors.append(anchor["error"])
    if int(hdr_cap_str) > HARD_MAX_LINES:
        errors.append(f"INVALID_MAX_LINES: baton header cap {hdr_cap_str} > hard cap {HARD_MAX_LINES}")
    if plan["plan_version"] and hdr_plan_ver != plan["plan_version"]:
        errors.append(f"STALE_PLAN_VERSION: baton header v{hdr_plan_ver} != live plan v{plan['plan_version']}")

    try:
        raw_lines, close_idx, close_end_char = _locate_strict_auto_span(text)
    except ValueError as exc:
        errors.append(f"MISSING_OR_DISPLACED_AUTO_BLOCK: {exc}")
        return 1, errors, ""

    auto_lines = [ln.rstrip("\r\n") for ln in raw_lines[: close_idx + 1]]
    auto_block_text = "\n".join(auto_lines[1:])
    gpu_row_m = re.search(r"^\| gpu01 \| (.+?) \| - \| - \|$", auto_block_text, flags=re.MULTILINE)
    gpu01_cell = gpu_row_m.group(1).strip() if gpu_row_m else ""
    if not GPU01_INFO_RE.fullmatch(gpu01_cell):
        errors.append(
            f"UNPROBED_GPU01_STATE: '{gpu01_cell}' must match '<branch>@<sha> dirty=yes|no [jobs=...]' or 'N/A-local-only'"
        )

    expected_auto_lines = _build_auto_lines(
        root, gpu01_info=gpu01_cell, mode=mode_str, max_lines=max_lines,
        timestamp=ts_str, anchor_sha=anchor_sha, plan=plan, header_style=header_style,
    )
    if valid_anchor:
        local_row_idx = 2 + AUTO_BODY_PREFIXES.index("| local (")
        previous_head_row = expected_auto_lines[local_row_idx].split(" | ")
        previous_head_row[2] = anchor_sha
        if auto_lines[local_row_idx] == " | ".join(previous_head_row):
            expected_auto_lines[local_row_idx] = auto_lines[local_row_idx]
    if auto_lines != expected_auto_lines:
        for idx, (act, exp) in enumerate(zip(auto_lines, expected_auto_lines, strict=False), start=1):
            if act != exp:
                errors.append(f"STALE_OR_TAMPERED_AUTO_BLOCK (line {idx}): baton='{act}' != live='{exp}'")
        if len(auto_lines) != len(expected_auto_lines):
            errors.append("STALE_OR_TAMPERED_AUTO_BLOCK: line count mismatch inside AUTO block")

    tail = text[close_end_char:]
    if "<!--" in tail or "-->" in tail:
        errors.append("FORBIDDEN_HTML_COMMENT_IN_BODY: HTML comments are forbidden after <!-- /AUTO -->")
        return 1, errors, gpu01_cell

    h2_matches = list(H2_HEADING_RE.finditer(tail))
    h2_names = [m.group(1) for m in h2_matches]
    expected_h2 = ["Claims", "Hypotheses", "Ask PI"]
    if h2_names != expected_h2:
        errors.append(f"BAD_SECTIONS: H2 headings after AUTO must be exactly {expected_h2}, got {h2_names}")
        return 1, errors, gpu01_cell

    preamble = tail[: h2_matches[0].start()].strip()
    if preamble:
        errors.append(
            f"UNEXPECTED_TEXT_BEFORE_CLAIMS: free text between AUTO block and '## Claims' is forbidden: {preamble[:120]}"
        )

    sections: dict[str, str] = {}
    for i, m in enumerate(h2_matches):
        start = m.end()
        end = h2_matches[i + 1].start() if i + 1 < len(h2_matches) else len(tail)
        sections[m.group(1)] = tail[start:end]

    claim_bullets = _parse_bullets_strict("Claims", sections["Claims"], errors)
    if len(claim_bullets) > 4:
        errors.append(f"CLAIMS_BLOAT: {len(claim_bullets)} bullets > 4")
    if len(claim_bullets) > 1 and any(NONE_BULLET_RE.fullmatch(" ".join(b)) for b in claim_bullets):
        errors.append("MIXED_NONE_BULLET: Claims cannot mix '- none' with substantive bullets")
    for b_lines in claim_bullets:
        b = " ".join(b_lines)
        if NONE_BULLET_RE.fullmatch(b):
            continue
        if OPINION_WORDS_RE.search(b):
            errors.append(f"POISONED_BATON_OPINION_IN_CLAIMS: move speculation into Hypotheses: {b}")
        _validate_claim_evidence(b_lines, root, errors)

    hyp_bullets = _parse_bullets_strict("Hypotheses", sections["Hypotheses"], errors)
    if len(hyp_bullets) > 3:
        errors.append(f"HYPOTHESES_BLOAT: {len(hyp_bullets)} bullets > 3")
    if len(hyp_bullets) > 1 and any(NONE_BULLET_RE.fullmatch(" ".join(b)) for b in hyp_bullets):
        errors.append("MIXED_NONE_BULLET: Hypotheses cannot mix '- none' with substantive bullets")
    for b_lines in hyp_bullets:
        b = " ".join(b_lines)
        if NONE_BULLET_RE.fullmatch(b):
            continue
        if not _has_valid_test_spec(b):
            errors.append(f"UNTESTABLE_HYPOTHESIS: must state non-empty 'Test: <exp>': {b}")

    ask_bullets = _parse_bullets_strict("Ask PI", sections["Ask PI"], errors)
    if len(ask_bullets) > 1 and any(NONE_BULLET_RE.fullmatch(" ".join(b)) for b in ask_bullets):
        errors.append("MIXED_NONE_BULLET: Ask PI cannot mix '- none' with substantive bullets")
    has_question = any(
        not NONE_BULLET_RE.fullmatch(item) and item[1:].strip().casefold() not in PLACEHOLDER_TOKENS
        for item in (" ".join(bullet) for bullet in ask_bullets)
    )
    if mode_str == "STUCK" and not has_question:
        errors.append("STUCK_WITHOUT_QUESTION: mode=STUCK requires an explicit question in '## Ask PI'")
        if probe_failed:
            errors.append(anchor["error"])

    return (1 if errors else 0), errors, gpu01_cell


def _require_writable_plan(plan: dict) -> None:
    errors = list(plan["drift_errors"])
    if plan["plan_version"] is None:
        errors.insert(
            0, "INVALID_PLAN_VERSION: cannot write AUTO block while master plan has unparseable or missing plan_version",
        )
    if errors:
        raise ValueError("\n".join(errors))


def write_auto_in_place(
    project_dir: Path, gpu01_info: str, mode: str, max_lines: int = 50, *,
    anchor_sha: str | None = None,
) -> None:
    _validate_max_lines(max_lines)
    root = project_dir.resolve()
    plan = inspect_plan(root)
    _require_writable_plan(plan)
    path = root / "00_SESSION_HANDOFF.md"
    auto_lines = _build_auto_lines(
        root, gpu01_info=gpu01_info, mode=mode, max_lines=max_lines,
        anchor_sha=anchor_sha, local_head=anchor_sha, plan=plan,
    )
    if path.is_file():
        raw_bytes = path.read_bytes()
        has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
        body_bytes = raw_bytes[3:] if has_bom else raw_bytes
        close_marker_bytes = AUTO_CLOSE_LINE.encode("utf-8")
        head_bytes, sep, tail_bytes = body_bytes.partition(close_marker_bytes)
        if not sep:
            raise ValueError("CORRUPTED_AUTO_BLOCK: missing exact <!-- /AUTO --> marker")
        if tail_bytes and not tail_bytes.startswith((b"\n", b"\r")):
            raise ValueError("CORRUPTED_AUTO_BLOCK: trailing characters on <!-- /AUTO --> line")
        try:
            head_text = _normalize_newlines((head_bytes + sep).decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise ValueError(f"CORRUPTED_AUTO_BLOCK: non-UTF-8 bytes inside AUTO block: {exc}") from exc
        if AUTO_MARKER_RE.search(tail_bytes.decode("utf-8", errors="replace")):
            raise ValueError("CORRUPTED_AUTO_BLOCK: unexpected extra AUTO marker after closing marker")
        _locate_strict_auto_span(head_text)
        endings = re.findall(rb"\r\n|\r|\n", head_bytes) + [b""]
        new_header_and_auto = b"".join(
            line.encode("utf-8") + ending for line, ending in zip(auto_lines, endings, strict=True)
        )
        out_bytes = (b"\xef\xbb\xbf" if has_bom else b"") + new_header_and_auto + tail_bytes
        path.write_bytes(out_bytes)
        return
    new_header_and_auto = "\n".join(auto_lines)
    path.write_bytes(
        f"{new_header_and_auto}\n\n## Claims\n- none\n\n## Hypotheses\n- none\n\n## Ask PI\n- none\n".encode()
    )


def _already_initialized(root: Path) -> bool:
    return (root / "00_SESSION_HANDOFF.md").is_file() or (
        root.is_dir() and any(MASTER_PLAN_NAME_RE.fullmatch(path.name) for path in root.iterdir() if path.is_file())
    )


def _init_workspace_git(root: Path, project_name: str, plan_file: Path) -> None:
    ignore = root / ".gitignore"
    if not ignore.exists():
        ignore.write_text(
            "__pycache__/\n*.py[cod]\n.pytest_cache/\n.ruff_cache/\n.venv/\n"
            "*.parquet\n*.pt\n*.pth\n*.ckpt\n*.chk\n*.safetensors\n*.bin\n*.h5\n*.hdf5\n*.npz\n*.npy\n"
            "*.tar\n*.tar.gz\n*.tgz\n*.zip\n*.7z\ndata/raw/\ndata/sealed/\ncheckpoints/\n"
            "!*.sha256\n!split_manifest.json\n!DATASET_CARD.md\n!VERIFY_RECEIPT*.json\n",
            encoding="utf-8",
        )
    progress = root / "PROGRESS.md"
    if not progress.exists():
        progress.write_text(
            f"# {project_name} Progress\n\nRecord dated attempts, observations, and evidence links here.\n",
            encoding="utf-8",
        )

    def run(*args: str, required: bool = True) -> int:
        try:
            proc = _run_git(root, *args)
        except OSError as exc:
            raise ValueError(f"GIT_INIT_FAILED: git {' '.join(args)}: {exc}") from exc
        if required and proc.returncode != 0:
            detail = proc.stderr.decode("utf-8", errors="replace").strip()
            raise ValueError(f"GIT_INIT_FAILED: git {' '.join(args)} exited {proc.returncode}: {detail}")
        return proc.returncode

    if run("init", "-b", "main", required=False) != 0:
        run("init")
        run("symbolic-ref", "HEAD", "refs/heads/main")
    identity = ()
    for key in ("user.name", "user.email"):
        rc, value = _git(root, "config", key)
        if rc != 0 or not value:
            identity = ("-c", "user.name=anti-drift-init", "-c", "user.email=anti-drift-init@localhost")
            break
    run("add", "--", ignore.name, "AGENTS.md", plan_file.name, "phases/Phase_0_Contract.md", progress.name)
    run(*identity, "commit", "-m", f"chore(init): scaffold {project_name} coordinator workspace")
    run("checkout", "-b", "dev/workspace")


def init_coordinator_workspace(
    project_dir: Path, project_name: str, gpu01_info: str, *, init_git: bool = True, already_init: bool = False,
) -> None:
    project_name = _validate_project_slug(project_name)
    if gpu_err := _validate_gpu01_cli(gpu01_info):
        raise ValueError(gpu_err)
    root = project_dir.resolve()
    already_init = already_init or _already_initialized(root)
    root.mkdir(parents=True, exist_ok=True)
    rc_top, top = _git(root, "rev-parse", "--show-toplevel")
    has_own_git = rc_top == 0 and bool(top) and Path(top).resolve() == root
    is_local = gpu01_info == "N/A-local-only"
    agents_file = root / "AGENTS.md"
    if not agents_file.exists():
        wt_rule = (
            "- **Write/Review Separation & Worktree Isolation**: Never self-review in the same session; "
            "perform all code edits in a non-`main` `git worktree`, and never modify `locked/**` or a locked `contract.json`.\n"
            if is_local
            else "- **Write/Review Separation & Raw-Evidence Verification**: Never self-review in the same session; "
            "run coding workers only in a non-`main` `gpu01` `git worktree`, and never modify `locked/**` or a locked `contract.json`.\n"
        )
        agents_file.write_text(
            f"# AGENTS.md — {project_name} Coordination, Write/Review Separation & Anti-Drift Redlines\n\n"
            + wt_rule
            + "- **Dual-Site Git**: Version coordination on `main` and `dev/workspace` and experiments in their remote Git repo. "
            "Keep raw data, checkpoints and sealed hold-outs outside Git. Track immutable data SHA-256 manifests.\n"
            + "- **Language Isolation**: Keep all internal plans, docs, code, logs, commits, agent-to-agent briefs, "
            "and remote `gpu01`/`bwg` communications in 100% English; reply to the human user in plain ELI5 user language.\n"
            + "- **3-State Exit**: Every run MUST exit as `DONE` (with `VERIFY_RECEIPT.json`), "
            "`INCOMPLETE` (`PROGRESS.json`), or `BLOCKED` (`BLOCKED.json` + `--verify-blocked`); log dynamic notes in `PROGRESS.md`.\n"
            + "- **Two-Sided Anomaly Brake**: Treat anomalous failures and anomalous jumps identically as red flags; "
            "inspect leakage and test integrity first, or exit `UNEXPLAINED` if unproven within budget.\n"
            + "- **3-Tier Merge Rule**: Integrate only via standalone `git merge --ff-only <40-hex-sha>` with zero auto-push; "
            "control-plane, split/metric, and high-cost actions require human approval.\n"
            + "- **Canary & Circuit Breaker**: Scale strictly `N=1 -> N=4 -> N=32 -> full`, cap delegations at `<= 40` steps / 25 min, "
            "and forbid `sleep` polling.\n"
            "- Trust locked tests over docs for facts (paths, APIs, commands); flag the doc. "
            "Redlines, anchors, gates, BOUNDARY are never stale: on conflict, stop and ask.\n"
            "- Keep global anchors in `01_*_Master_Plan.md` and scope work in one live `phases/` card.\n",
            encoding="utf-8",
        )
    plan_file = root / f"01_{project_name}_Master_Plan.md"
    if not any(MASTER_PLAN_NAME_RE.fullmatch(p.name) for p in root.iterdir() if p.is_file()):
        if is_local:
            plan_title = f"{project_name} Master Plan"
            plan_h1 = f"# {project_name} Master Plan (v1.0)"
            steps_block = (
                "- [ ] S1 @v1.0 deps=data card=Phase_0_Contract.md Build end-to-end Walking Skeleton and lock contract.json targets\n"
                "- [ ] S2 @v1.0 deps=model card=Phase_1_Contract.md Implement core modules and DoD-1/DoD-2 positive/negative regression tests\n"
                "- [ ] S3 @v1.0 deps=model card=Phase_2_Contract.md Pass independent read-only two-stage review and close out release\n"
            )
        else:
            plan_title = f"{project_name} Research Master Plan"
            plan_h1 = f"# {project_name} Research Master Plan (v1.0)"
            steps_block = (
                "- [ ] S1 @v1.0 deps=data card=Phase_0_Contract.md Clean dataset, generate DATASET_CARD, and complete expkit freeze\n"
                "- [ ] S2 @v1.0 deps=model card=Phase_1_Contract.md Run 20-line cheap Floor baseline and N=32 overfit sanity check\n"
                "- [ ] S3 @v1.0 deps=model card=Phase_2_Contract.md Run Tuned Baseline (>=3 seeds) and validation error-slice audit table\n"
            )
        plan_file.write_text(
            f"---\ntitle: {plan_title}\nproject_code: {project_name.lower()}\n"
            "plan_schema: 2\nplan_version: 1.0\nstatus: ACTIVE\n---\n\n"
            f"{plan_h1}\n\n"
            "## 1. Global Constitution & Hard Anchors\n"
            "- Prove the end-to-end path against real inputs before expanding scope.\n"
            "- Preserve locked contracts and keep held-out inputs outside development.\n"
            "- Require independent review and a passing verification receipt before release.\n\n"
            "## 2. Coarse Phase Index & Go/No-Go Gates\n"
            "- Phase 0: establish input provenance and record the first end-to-end check.\n"
            "- Phase 1: enter only after reviewing the Phase 0 receipt.\n"
            "- Phase 2: review positive and negative regression results before release.\n\n"
            "## 3. Execution Checklist\n"
            + steps_block,
            encoding="utf-8",
        )
        phase = root / "phases" / "Phase_0_Contract.md"
        phase.parent.mkdir(exist_ok=True)
        if not phase.exists():
            phase.write_text(
                f"---\ntitle: Phase 0\nproject_code: {project_name.lower()}\n"
                f"plan_version: 1.0\nphase: 0\nstatus: DRAFT\nparent_plan: ../{plan_file.name}\n---\n\n"
                "## GOAL\nTODO: specify the concrete end-to-end result this phase must prove.\n\n"
                "## CONTEXT\nTODO: link frozen inputs, `contract.json`, and locked assumptions.\n"
                "Record dynamic observations and attempt logs in `PROGRESS.md` (keep this contract frozen).\n\n"
                "## OUTPUT\nTODO: list exact deliverable paths and acceptance criteria.\n\n"
                "## BOUNDARY\nTODO: specify allowed edit paths, frozen paths, and stop conditions.\n"
                "Every run exits in one of 3 states:\n"
                "- `DONE`: all `VERIFY` checks pass with `VERIFY_RECEIPT.json`.\n"
                "- `INCOMPLETE`: budget/step cap reached; checkpoint in `PROGRESS.json`.\n"
                "- `BLOCKED`: missing truth/access; emit `BLOCKED.json` and prove via `--verify-blocked`.\n\n"
                "### Threat Model & Non-Goals\n"
                "TODO: list top 2-3 in-scope failure modes and explicit non-goals.\n\n"
                "## VERIFY\nTODO: uncomment or replace with the executable check before setting `status: ACTIVE`.\n\n"
                "```bash\n"
                "# python -B -O skills/gemini/handoff/scripts/verify_runner.py --cwd . --output logs/VERIFY_RECEIPT.json -- python -B -O -m pytest -p no:cacheprovider -q tests\n"
                "```\n\n"
                "After closing the last step, set `status: COMPLETED`, `verify_exit_code: 0`, "
                "`verify_evidence: logs/VERIFY_RECEIPT.json`, and move this card to `phases/completed/`.\n",
                encoding="utf-8",
            )
    if init_git and not has_own_git and not already_init:
        _init_workspace_git(root, project_name, plan_file)
    write_auto_in_place(root, gpu01_info=gpu01_info, mode="NORMAL")


def _load_baseline_anchor():
    here = Path(__file__).resolve()
    candidates = [here.parent / "baseline_anchor.py"]
    if len(here.parents) >= 5:
        candidates.append(here.parents[4] / "local-guard" / "hooks" / "baseline_anchor.py")
    candidates.append(Path.home() / ".gemini" / "config" / "hooks" / "baseline_anchor.py")
    for cand in candidates:
        if cand.is_file():
            spec = importlib.util.spec_from_file_location("baseline_anchor", cand)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                previous = sys.dont_write_bytecode
                try:
                    sys.dont_write_bytecode = True
                    spec.loader.exec_module(mod)
                finally:
                    sys.dont_write_bytecode = previous
                return mod
    return None


def _require_clean_worktree(root: Path, allowed_untracked: str | None, *, boot: bool = False) -> str | None:
    if _git(root, "rev-parse", "--is-inside-work-tree") != (0, "true"):
        return None
    rc, dirty = _git_dirty(root, allowed_untracked)
    if not rc and not dirty:
        return None
    msg = (
        "DIRTY_WORKTREE: Git could not check worktree status."
        if rc else "DIRTY_WORKTREE: Uncommitted changes outside 00_SESSION_HANDOFF.md."
    )
    if boot:
        msg += " STOP and report to the user; NEVER stash, reset, or commit changes you did not make."
    return msg


def _check_baseline_anchor(
    root: Path, baseline_tag: str | None, run_smoke: bool, require_signed: bool = False
) -> dict | None:
    rc_in, inside = _git(root, "rev-parse", "--is-inside-work-tree")
    if not (rc_in == 0 and inside == "true"):
        if baseline_tag or require_signed:
            return {"ok": False, "status": "BASELINE_TAG_MISSING", "error": f"BASELINE_TAG_MISSING: {root} is not a git repository"}
        return None
    mod = _load_baseline_anchor()
    if mod is None:
        rc_t, out_t = _git(root, "for-each-ref", "--format=%(refname)", "refs/tags/baseline")
        rc_s, out_s = _git(root, "config", "--bool", "baseline.requireSigned")
        has_tags_or_err = rc_t != 0 or bool(out_t.strip()) or (rc_s == 0 and out_s == "true")
        if baseline_tag or require_signed or has_tags_or_err or (root / "contract.json").exists():
            return {
                "ok": False, "status": "BASELINE_VERIFIER_MISSING",
                "error": "BASELINE_VERIFIER_MISSING: baseline_anchor.py not found; refusing to silently skip baseline verification.",
            }
        return None
    return mod.verify_baseline_anchor(root, tag=baseline_tag, run_smoke=run_smoke, require_signed=require_signed)


def _validate_gpu01_cli(gpu01_info: str) -> str | None:
    if GPU01_INFO_RE.fullmatch(gpu01_info):
        return None
    return f"INVALID_GPU01_INFO: '{gpu01_info}' must match '<branch>@<sha> dirty=yes|no [jobs=...]' or 'N/A-local-only'"


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-dir", default=None, help="Explicit coordinator project folder (defaults to '.' for non---init modes)")
    parser.add_argument(
        "--projects-root",
        default=None,
        help="Root directory for --init <project_slug> (overrides ANTI_DRIFT_PROJECTS_ROOT; defaults to ./projects)",
    )
    parser.add_argument("--gpu01-info", default="N/A-local-only", help="'<branch>@<sha> dirty=yes|no [jobs=...]' or 'N/A-local-only'")
    parser.add_argument("--mode", choices=["NORMAL", "STUCK"], default="NORMAL")
    parser.add_argument("--max-lines", type=int, default=50)
    parser.add_argument("--baseline-tag", default=None, help="Explicit baseline/* Git tag to anchor against")
    parser.add_argument("--no-smoke", action="store_true", help="Skip baseline smoke_cmd execution")
    parser.add_argument("--require-signed", action="store_true", help="Require git verify-tag signature check")
    parser.add_argument("--init", metavar="PROJECT_SLUG", help="Scaffold a two-layer coordinator workspace using a strict ASCII slug")
    parser.add_argument("--no-git", action="store_true", help="Skip Git setup during --init")
    parser.add_argument("--write-auto", action="store_true", help="Refresh ONLY <!-- AUTO --> block in place")
    parser.add_argument("--lint", action="store_true", help="Outgoing pre-handoff anti-poisoning & plan-sync check")
    parser.add_argument("--boot", action="store_true", help="Incoming zero-trust cold-boot verification")
    raw_argv = list(sys.argv[1:])
    norm_argv: list[str] = []
    idx = 0
    while idx < len(raw_argv):
        tok = raw_argv[idx]
        if (
            tok == "--init"
            and idx + 1 < len(raw_argv)
            and raw_argv[idx + 1].startswith("-")
            and raw_argv[idx + 1] not in {"-h", "--help"}
            and not raw_argv[idx + 1].startswith("--")
        ):
            norm_argv.append(f"--init={raw_argv[idx + 1]}")
            idx += 2
            continue
        norm_argv.append(tok)
        idx += 1
    args = parser.parse_args(norm_argv)

    try:
        _validate_max_lines(args.max_lines)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if args.project_dir is not None and args.projects_root is not None:
        print("INVALID_ARGS: --project-dir and --projects-root are mutually exclusive", file=sys.stderr)
        return 1
    if args.projects_root is not None and args.init is None:
        print("INVALID_ARGS: --projects-root is only valid with --init <project_slug>", file=sys.stderr)
        return 1
    if args.no_git and args.init is None:
        print("INVALID_ARGS: --no-git is only valid with --init <project_slug>", file=sys.stderr)
        return 1
    if args.projects_root is not None and not args.projects_root.strip():
        print("INVALID_ARGS: --projects-root must be a non-empty directory path", file=sys.stderr)
        return 1

    if args.init is not None:
        try:
            slug = _validate_project_slug(args.init)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        if err := _validate_gpu01_cli(args.gpu01_info):
            print(err, file=sys.stderr)
            return 1
        root = _resolve_init_project_dir(slug, args.project_dir, args.projects_root)
        already_init = _already_initialized(root)
        if already_init:
            dirty_err = _require_clean_worktree(root, None)
            if dirty_err or inspect_plan(root)["untracked_card"] is not None:
                print(dirty_err or "DIRTY_WORKTREE: Uncommitted changes outside 00_SESSION_HANDOFF.md.", file=sys.stderr)
                return 1
        try:
            init_coordinator_workspace(root, slug, args.gpu01_info, init_git=not args.no_git, already_init=already_init)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        rc, errors, _ = lint_or_boot(root, max_lines=args.max_lines)
        if errors:
            for err in errors:
                print(err, file=sys.stderr)
            return rc
        print(f"INIT_OK: {root}")
        return 0

    root = Path(args.project_dir) if args.project_dir is not None else Path(".")

    anchor = None
    if args.write_auto or args.lint or args.boot:
        plan = inspect_plan(root)
        if args.write_auto:
            try:
                _require_writable_plan(plan)
            except ValueError as exc:
                print(str(exc), file=sys.stderr)
                return 1
        elif plan["drift_errors"]:
            if _load_baseline_anchor() is None:
                missing_anchor = _check_baseline_anchor(
                    root.resolve(), baseline_tag=args.baseline_tag, run_smoke=False, require_signed=args.require_signed,
                )
                if missing_anchor and not missing_anchor.get("ok") and missing_anchor.get("error"):
                    print(missing_anchor["error"], file=sys.stderr)
            for error in plan["drift_errors"]:
                print(error, file=sys.stderr)
            return 1
        dirty_err = _require_clean_worktree(root, None if args.write_auto else plan["untracked_card"], boot=args.boot)
        if dirty_err or (args.write_auto and plan["untracked_card"] is not None):
            print(dirty_err or "DIRTY_WORKTREE: Uncommitted changes outside 00_SESSION_HANDOFF.md.", file=sys.stderr)
            return 1
        anchor = _check_baseline_anchor(
            root.resolve(), baseline_tag=args.baseline_tag, run_smoke=not args.no_smoke, require_signed=args.require_signed,
        )

    if args.write_auto:
        if err := _validate_gpu01_cli(args.gpu01_info):
            print(err, file=sys.stderr)
            return 1
        try:
            mode = "STUCK" if anchor and not anchor["ok"] else args.mode
            anchor_sha = None
            if mode == "NORMAL" and anchor and anchor["status"] == "PASS" and anchor["probe"] == "pass":
                rc, anchor_sha = _git(root, "rev-parse", "--short", "HEAD")
                if rc != 0 or not re.fullmatch(r"[0-9a-f]{4,40}", anchor_sha):
                    raise ValueError("INVALID_HANDOFF_ANCHOR: cannot resolve the verified HEAD")
            write_auto_in_place(root, gpu01_info=args.gpu01_info, mode=mode, max_lines=args.max_lines, anchor_sha=anchor_sha)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print("WRITE_AUTO_OK")
        return 0

    if args.lint or args.boot:
        rc, errors, gpu01_cell = lint_or_boot(
            root, max_lines=args.max_lines, anchor=anchor, no_smoke=args.no_smoke, plan=plan,
        )
        if errors:
            for err in errors:
                print(err, file=sys.stderr)
            return rc
        tag = "COLD_BOOT_VERIFIED" if args.boot else "HANDOFF_LINT_OK"
        print(f"{tag}: plan=v{plan['plan_version']} | computed_next='{plan['computed_now']}' | gpu01_expect='{gpu01_cell}'")
        for notice in plan["notices"]:
            print(notice)
        for key in ("anchor_line", "effort_warning"):
            if anchor and anchor.get(key):
                print(anchor[key])
        if args.boot and anchor and anchor.get("status") == "PASS":
            if anchor.get("core_e2e_goal") is not None:
                print(f"CORE_E2E_GOAL ({anchor['tag']}): {anchor['core_e2e_goal']}")
            if (redlines := anchor.get("domain_redlines")) is not None:
                disp = "; ".join(str(x) for x in redlines) if isinstance(redlines, list) else str(redlines)
                print(f"DOMAIN_REDLINES ({anchor['tag']}): {disp}")
        return 0

    if err := _validate_gpu01_cli(args.gpu01_info):
        print(err, file=sys.stderr)
        return 1
    print(render_auto_block(root, gpu01_info=args.gpu01_info, mode=args.mode, max_lines=args.max_lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
