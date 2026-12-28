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
import math
import os
import posixpath
import re
import stat
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path, PureWindowsPath

HARD_MAX_LINES = 50
MASTER_PLAN_HARD_MAX_LINES = 80
MASTER_PLAN_HARD_MAX_BYTES = 16384
PHASE_CARD_HARD_MAX_LINES = 200
PHASE_CARD_HARD_MAX_BYTES = 32768
MAX_DRAFT_CARDS = 2
DRAFT_CARD_HARD_MAX_LINES = 120
DRAFT_CARD_HARD_MAX_BYTES = 24576
MAX_ACTIVE_TRACKS = 2
WORKTREE_WARN_THRESHOLD = 6
FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")
SCHEMA_MARKER_RE = re.compile(r"\bplan[_-]?schema\b\s*[:\uff1a]", re.IGNORECASE)
MASTER_PLAN_NAME_RE = re.compile(r"01_.*_master_plan\.md", re.IGNORECASE)
METADATA_RE = re.compile(
    r"^[ \t]*(plan_schema|plan_version|status|parent_plan|verify_exit_code|verify_evidence"
    r"|track|track_class|spine_invariant_impact|write_scope|remote_worktree|expires_after_step|max_delegations)"
    r"[ \t]*[:\uff1a]",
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
AUTO_NOW_2TRACK_RE = re.compile(r"^Now \[([a-z][a-z0-9_-]{0,23})\]: - \[ \] (.+)$")
AUTO_GPU_2TRACK_RE = re.compile(r"^\| gpu01 \(([a-z][a-z0-9_-]{0,23})\) \| (.+?) \| - \| - \|$")
TRACK_TOKEN_RE = re.compile(r"(?<!\w)track=(\S*)")
TRACK_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,23}$")
EXPIRES_AFTER_STEP_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
REMOTE_WORKTREE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
SCOUT_BUDGET_RE = re.compile(r"^[1-9][0-9]*$")
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
PLAN_VER_OPT_RE = re.compile(r"^v?(\d+)\.(\d+)$")
TRACK_CLASSES = frozenset({"CONFIRMATORY", "EXPLORATORY"})
SPINE_DIRS = frozenset({".git", "locked", "phases", "tracks", "prepare_and_eval"})
SPINE_BASENAMES = frozenset({
    "00_session_handoff.md", "agents.md", "claude.md", "gemini.md",
    "contract.json", "data.sha256", "split_manifest.json", "dataset_card.md", "track_ledger.jsonl",
})
INCIDENT_EVENT_TYPES = frozenset({
    "TRACK_EVENT", "INCIDENT", "INTERVENTION", "RUN_START", "PROBE_RESULT", "DEAD_END",
})
INCIDENT_KEYS = frozenset({
    "intervention_class", "run_id", "checkpoint_step", "action",
    "recipe_sha256", "equiv_evidence", "resume_parity_evidence",
})
TRACK_EVENT_BANNED_EXTRA_KEYS = frozenset({
    "probe_evidence", "dead_end_evidence", "compute_frac", "preflight_evidence",
})
BANNED_ON_NEW_EVENT_TYPES = frozenset({"intervention_class", "action"})
RUN_START_ALLOWLIST = frozenset({
    "event_type", "run_id", "classification", "recipe_sha256", "what",
    "reason", "timing", "spine_invariant_impact", "preflight_evidence",
})
PROBE_RESULT_ALLOWLIST = frozenset({
    "event_type", "parent_run_id", "run_id", "classification", "what",
    "reason", "timing", "spine_invariant_impact", "probe_type",
    "checkpoint_step", "verdict", "compute_frac", "probe_evidence",
})
DEAD_END_ALLOWLIST = frozenset({
    "event_type", "run_id", "classification", "what", "reason", "timing",
    "spine_invariant_impact", "checkpoint_step", "dead_end_evidence",
    "killed_by", "revive_if",
})
DEAD_END_REQUIRED_KEYS = frozenset({
    "event_type", "run_id", "classification", "what", "reason", "timing",
    "spine_invariant_impact", "checkpoint_step", "killed_by", "revive_if",
})
PROBE_TYPES = frozenset({
    "WSD_FORK_DECAY", "PAIRED_FORK_ABLATION", "SPIKE_TRIAGE", "CRYSTAL_BALL",
    "LR_BETA2_SWEEP", "GNS_CHECK", "PHYSICAL_CANARY",
})
PRODUCER_BACKED_PROBE_TYPES = frozenset({
    "WSD_FORK_DECAY", "PAIRED_FORK_ABLATION", "SPIKE_TRIAGE", "CRYSTAL_BALL",
})
SPIKE_TRIAGE_VERDICTS = frozenset({
    "HARDWARE_SDC_QUARANTINE", "TRANSIENT_LOG", "STATE_BATCH_RESONANCE_SKIP",
    "ROLLBACK_QUOTA_ESCALATED", "DATA_CORRUPTION_R2",
    "OPTIMIZER_INSTABILITY_SCOUT", "AMBIGUOUS_ESCALATE",
})
PRODUCER_BACKED_VERDICTS = {
    "WSD_FORK_DECAY": frozenset({
        "TRUE_PLATEAU_INTERVENE", "RIVER_VALLEY_WAIT",
        "ANNEALING_ILLUSION_FORBIDDEN", "FORK_BUDGET_EXCEEDED", "R4_KILL_ESCALATION",
    }),
    "PAIRED_FORK_ABLATION": frozenset({
        "FORK_WIN", "FORK_NO_GAIN", "ABLATION_INCONCLUSIVE",
        "ANNEALING_ILLUSION_FORBIDDEN", "FORK_BUDGET_EXCEEDED", "R4_KILL_ESCALATION",
    }),
    "SPIKE_TRIAGE": SPIKE_TRIAGE_VERDICTS,
    "CRYSTAL_BALL": frozenset({"HEALTHY", "SUSPECT_PROBE_REQUIRED", "DOOMED_SCALEUP_BLOCKED"}),
}
ENUM_ONLY_PROBE_VERDICTS = {
    "LR_BETA2_SWEEP": frozenset({"SWEEP_PASS", "SWEEP_REDUCE_LR", "SWEEP_LOWER_BETA2", "SWEEP_UNSTABLE"}),
    "GNS_CHECK": frozenset({"GNS_OK", "GNS_RAMP_BATCH", "GNS_SATURATED"}),
    "PHYSICAL_CANARY": frozenset({"CANARY_PASS", "CANARY_DRIFT", "CANARY_COLLAPSE"}),
}
CONTRACT_V2_REQUIRED_KEYS = (
    "split_level", "symmetry_group", "chiral_target", "telemetry_profile",
    "test_manifest_sha256", "decay_probe_schedule", "declared_slices",
    "trivial_baselines", "kill_criteria", "declared_stage_switches",
    "domain_pack_order", "spike_policy", "fork_budget_pct",
)
INTERVENTION_CLASSES = frozenset({"INFRA_EQUIVALENT", "NUMERIC_STABILITY", "SCIENTIFIC_CHANGE"})
INTERVENTION_ACTIONS = frozenset({"LOG_ONLY", "RESUME_SAME_ARM", "PATCH_WITH_EQUIV_CHECK", "ABORT_AND_REFORK"})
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
    if len(raw_lines) < 10:
        raise ValueError("CORRUPTED_AUTO_BLOCK: file too short to contain header and fixed AUTO block")
    if not HEADER_RE.match(raw_lines[0].rstrip("\r\n")):
        raise ValueError("CORRUPTED_AUTO_BLOCK: line 1 does not match script-generated HANDOFF header")
    if raw_lines[1].rstrip("\r\n") != AUTO_OPEN_LINE:
        raise ValueError("CORRUPTED_AUTO_BLOCK: line 2 must be exact AUTO opening marker")
    if len(AUTO_MARKER_RE.findall(text)) != 2:
        raise ValueError("CORRUPTED_AUTO_BLOCK: expected exactly one AUTO open marker and one close marker")
    close_indices = [idx for idx, ln in enumerate(raw_lines) if ln.rstrip("\r\n") == AUTO_CLOSE_LINE]
    expected_1track = 2 + len(AUTO_BODY_PREFIXES)  # 9 (10 lines)
    expected_2track = expected_1track + 2          # 11 (12 lines)
    if len(close_indices) != 1 or close_indices[0] not in (expected_1track, expected_2track):
        raise ValueError(
            f"CORRUPTED_AUTO_BLOCK: expected single exact <!-- /AUTO --> on line {expected_1track + 1} "
            f"or {expected_2track + 1}, got lines {[i + 1 for i in close_indices]}"
        )
    close_idx = close_indices[0]
    body_lines = [raw_lines[i].rstrip("\r\n") for i in range(2, close_idx)]
    for offset, body_ln in enumerate(body_lines):
        if "<!--" in body_ln or "-->" in body_ln:
            raise ValueError(f"CORRUPTED_AUTO_BLOCK: HTML comment marker inside AUTO line {3 + offset}")

    if close_idx == expected_1track:
        for offset, expected_prefix in enumerate(AUTO_BODY_PREFIXES):
            body_ln = body_lines[offset]
            if not body_ln.startswith(expected_prefix):
                raise ValueError(
                    f"CORRUPTED_AUTO_BLOCK: line {3 + offset} inside AUTO block violates schema "
                    f"(expected prefix {expected_prefix!r}): {body_ln[:80]}"
                )
    else:
        fixed_prefixes = (
            (0, "Plan: "),
            (1, "Last-[x]: "),
            (4, "| repo | branch | HEAD | dirty |"),
            (5, "|---|---|---|---|"),
            (6, "| local ("),
        )
        for offset, expected_prefix in fixed_prefixes:
            if not body_lines[offset].startswith(expected_prefix):
                raise ValueError(
                    f"CORRUPTED_AUTO_BLOCK: line {3 + offset} inside 2-track AUTO block violates schema "
                    f"(expected prefix {expected_prefix!r}): {body_lines[offset][:80]}"
                )
        now_m1 = AUTO_NOW_2TRACK_RE.fullmatch(body_lines[2])
        now_m2 = AUTO_NOW_2TRACK_RE.fullmatch(body_lines[3])
        gpu_m1 = AUTO_GPU_2TRACK_RE.fullmatch(body_lines[7])
        gpu_m2 = AUTO_GPU_2TRACK_RE.fullmatch(body_lines[8])
        if not (now_m1 and now_m2 and gpu_m1 and gpu_m2):
            raise ValueError("CORRUPTED_AUTO_BLOCK: invalid 2-track Now or gpu01 rows inside AUTO block")
        now_tracks = (now_m1.group(1), now_m2.group(1))
        gpu_tracks = (gpu_m1.group(1), gpu_m2.group(1))
        if now_tracks[0] == now_tracks[1] or now_tracks != gpu_tracks:
            raise ValueError(
                f"CORRUPTED_AUTO_BLOCK: 2-track AUTO track IDs mismatch or duplicate: "
                f"now={now_tracks} gpu01={gpu_tracks}"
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


def _scan_phases_dir(root: Path) -> tuple[list[Path], list[Path], list[str]]:
    """Scan phases/ & phases/drafts/ without following links; return (cards, drafts, scan_errors)."""
    phases = root / "phases"
    card_paths: list[Path] = []
    draft_paths: list[Path] = []
    scan_errors: list[str] = []
    lifecycle = "PHASE_CARD_LIFECYCLE_ERROR:"
    if not os.path.lexists(phases):
        return card_paths, draft_paths, scan_errors
    if _is_link_or_reparse(phases):
        scan_errors.append(f"{lifecycle} phases/ must not be a symlink, junction, or reparse point")
        return card_paths, draft_paths, scan_errors
    try:
        phases_resolved = phases.resolve()
    except (OSError, RuntimeError):
        scan_errors.append(f"{lifecycle} cannot resolve phases/")
        return card_paths, draft_paths, scan_errors
    if not phases.is_dir() or not _has_safe_uncollapsed_path(root, phases, phases_resolved):
        scan_errors.append(f"{lifecycle} phases/ is unsafe or not a directory")
        return card_paths, draft_paths, scan_errors

    def _walk(directory: Path, rel_parts: tuple[str, ...]) -> None:
        try:
            entries = sorted(os.scandir(directory), key=lambda e: e.name)
        except OSError as exc:
            scan_errors.append(f"{lifecycle} cannot scan {directory.name}: {exc}")
            return
        in_drafts = len(rel_parts) >= 2 and rel_parts[1].casefold() == "drafts"
        for entry in entries:
            p = Path(entry.path)
            entry_parts = (*rel_parts, entry.name)
            rel_posix = "/".join(entry_parts)
            is_link = _is_link_or_reparse(p)
            if is_link:
                scan_errors.append(f"{lifecycle} {rel_posix} must not be a symlink, junction, or broken link")
                continue
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                scan_errors.append(f"{lifecycle} broken or unreadable entry {rel_posix}")
                continue
            if is_dir:
                if in_drafts:
                    scan_errors.append(f"{lifecycle} nested subdirectory {rel_posix} is forbidden inside phases/drafts/")
                _walk(p, entry_parts)
                continue
            if p.suffix.lower() != ".md":
                continue
            if len(entry_parts) == 2 and entry.name.casefold() == "readme.md":
                continue
            if in_drafts:
                try:
                    st = os.lstat(p)
                    p_res = p.resolve()
                except (OSError, RuntimeError):
                    scan_errors.append(f"{lifecycle} broken or unreadable draft {rel_posix}")
                    continue
                if (
                    len(entry_parts) != 3
                    or entry_parts[1] != "drafts"
                    or not stat.S_ISREG(st.st_mode)
                    or st.st_nlink != 1
                    or p_res != p
                    or not _has_safe_uncollapsed_path(root, p, p_res)
                ):
                    scan_errors.append(f"{lifecycle} {rel_posix} violates draft path or hardlink invariants")
                else:
                    draft_paths.append(p)
            else:
                card_paths.append(p)

    _walk(phases, ("phases",))
    return sorted(card_paths), sorted(draft_paths), scan_errors


def _phase_files(root: Path) -> list[Path]:
    cards, _, _ = _scan_phases_dir(root)
    return cards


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
    if base.casefold() == "track_ledger.jsonl":
        return True
    if _is_circular_doc_name(base) or (block_governance and GOVERNANCE_NAME_RE.fullmatch(base)):
        return True
    for index, segment in enumerate(segs):
        if segment.casefold() == "tracks":
            return True
        if segment.casefold() == "phases" and base.lower().endswith(".md"):
            rest = segs[index + 1:]
            if not allow_archived_phase or len(rest) != 2 or rest[0].casefold() not in {"completed", "archived"}:
                return True
    return False


def _has_phase_component(root: Path, path: Path) -> bool:
    return path.is_relative_to(root) and any(part.casefold() == "phases" for part in path.relative_to(root).parts)


def _has_tracks_component(root: Path, path: Path) -> bool:
    return path.is_relative_to(root) and any(part.casefold() == "tracks" for part in path.relative_to(root).parts)


def _links_to_nested_governance(root: Path, resolved: Path) -> bool:
    for directory, subdirs, files in os.walk(root, onerror=_raise_walk_error):
        subdirs[:] = [name for name in subdirs if name.casefold() != ".git"]
        parent = Path(directory)
        in_phases = _has_phase_component(root, parent)
        in_tracks = _has_tracks_component(root, parent)
        for name in files:
            if (
                in_phases
                or in_tracks
                or name.casefold() == "track_ledger.jsonl"
                or GOVERNANCE_NAME_RE.fullmatch(name)
                or _is_circular_doc_name(name)
            ) and resolved.samefile(parent / name):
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
        if _is_link_or_reparse(candidate) or (resolved.is_relative_to(root) and not _has_safe_uncollapsed_path(root, candidate, resolved)):
            return False
        if any(
            GOVERNANCE_NAME_RE.fullmatch(path.name)
            or _is_circular_doc_name(path.name)
            or path.name.casefold() == "track_ledger.jsonl"
            or _has_phase_component(root, path)
            or _has_tracks_component(root, path)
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


def _reject_nonfinite_json(token: str) -> object:
    raise ValueError(f"non-finite JSON constant rejected: {token}")


def _no_dup_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate JSON key: {k!r}")
        out[k] = v
    return out


def _lf_sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()


def _load_locked_contract(path: Path) -> dict[str, object]:
    """Validate a locked v2 contract.json bound to the baseline/* Git tag."""
    if not os.path.lexists(path):
        raise ValueError(f"CONTRACT_UNLOCKED_OR_DRIFTED: missing {path}")
    if _is_link_or_reparse(path):
        raise ValueError(f"CONTRACT_UNLOCKED_OR_DRIFTED: link/reparse rejected: {path}")
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise ValueError(f"CONTRACT_UNLOCKED_OR_DRIFTED: non-regular or hardlinked file: {path}")
    raw_bytes = path.read_bytes()
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        raise ValueError("CONTRACT_UNLOCKED_OR_DRIFTED: UTF-8 BOM rejected")
    data = json.loads(
        raw_bytes.decode("utf-8"),
        object_pairs_hook=_no_dup_json_keys,
        parse_constant=_reject_nonfinite_json,
    )
    if not isinstance(data, dict):
        raise TypeError("CONTRACT_UNLOCKED_OR_DRIFTED: contract must be a JSON object")
    rc_top, top = _git(path.parent, "rev-parse", "--show-toplevel")
    if rc_top != 0 or not top:
        raise ValueError("CONTRACT_UNLOCKED_OR_DRIFTED: contract is not inside a Git repository")
    git_root = Path(top)
    if os.path.normcase(os.path.realpath(path)) != os.path.normcase(os.path.realpath(git_root / "contract.json")):
        raise ValueError("CONTRACT_UNLOCKED_OR_DRIFTED: contract path must equal <git_root>/contract.json")
    if data.get("locked") is not True:
        raise ValueError("CONTRACT_UNLOCKED_OR_DRIFTED: contract locked must be true")
    for key in CONTRACT_V2_REQUIRED_KEYS:
        if key not in data or data[key] is None:
            raise ValueError(f"CONTRACT_UNLOCKED_OR_DRIFTED: required v2 key '{key}' is missing or null")
    rc_tag, tag = _git(git_root, "describe", "--tags", "--abbrev=0", "--match", "baseline/*", "HEAD")
    if rc_tag != 0 or not tag:
        raise ValueError("CONTRACT_UNLOCKED_OR_DRIFTED: missing baseline/* tag on HEAD lineage")
    rc_blob, blob = _git_bytes(git_root, "show", f"{tag}:contract.json")
    if rc_blob != 0:
        raise ValueError(f"CONTRACT_UNLOCKED_OR_DRIFTED: tag '{tag}' missing contract.json")
    if _lf_sha256_bytes(raw_bytes) != _lf_sha256_bytes(blob):
        raise ValueError(f"CONTRACT_UNLOCKED_OR_DRIFTED: contract.json drifted from tag '{tag}'")
    return data


def _valid_probe_evidence(root: Path, ledger_path: Path, evidence: str) -> Path | None:
    if not _is_nonempty_stripped_str(evidence):
        return None
    if re.match(r"^(?:remote|gpu01|cluster|commit|run):", evidence, flags=re.IGNORECASE):
        return None
    p = PureWindowsPath(evidence)
    if p.anchor or ":" in evidence or evidence.startswith("~"):
        return None
    if any(part.endswith((".", " ")) or WINDOWS_DEVICE_RE.match(part) for part in p.parts):
        return None
    candidate = root.joinpath(*p.parts)
    try:
        resolved = candidate.resolve()
        if _is_link_or_reparse(candidate) or not _has_safe_uncollapsed_path(root, candidate, resolved):
            return None
        if any(
            GOVERNANCE_NAME_RE.fullmatch(x.name)
            or _is_circular_doc_name(x.name)
            or x.name.casefold() == "track_ledger.jsonl"
            or _has_phase_component(root, x)
            or _has_tracks_component(root, x)
            for x in (candidate, resolved)
        ):
            return None
        if not resolved.is_relative_to(root) or not resolved.is_file() or resolved.samefile(ledger_path):
            return None
        st = os.lstat(candidate)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size == 0:
            return None
        return resolved
    except (OSError, RuntimeError, ValueError):
        return None


def _load_strict_probe_json(path: Path) -> dict[str, object] | None:
    try:
        raw = path.read_bytes()
        if raw.startswith(b"\xef\xbb\xbf"):
            return None
        data = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_no_dup_json_keys,
            parse_constant=_reject_nonfinite_json,
        )
        return data if isinstance(data, dict) else None
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def _resolve_probe_root(run_id: str, probe_parent: dict[str, str]) -> str | None:
    cur = run_id
    seen: set[str] = set()
    while cur in probe_parent:
        if cur in seen:
            return None
        seen.add(cur)
        cur = probe_parent[cur]
    return cur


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


def _parse_and_validate_write_scope(raw: str) -> tuple[list[tuple[str, ...]] | None, str | None]:
    items: list[tuple[str, ...]] = []
    for part in raw.split(","):
        tok = part.strip(" \t").removesuffix("/")
        if (
            not tok
            or tok.endswith("/")
            or tok.startswith("/")
            or "\\" in tok
            or "~" in tok
            or ":" in tok
            or "*" in tok
            or "?" in tok
            or "[" in tok
            or "]" in tok
            or "//" in tok
            or "\x00" in tok
        ):
            return None, f"invalid write_scope entry '{part.strip()}'"
        segs = tok.split("/")
        for seg in segs:
            if not seg or seg in (".", "..") or seg.endswith((".", " ")) or WINDOWS_DEVICE_RE.match(seg):
                return None, f"invalid write_scope segment '{seg}' in '{tok}'"
        cf_tuple = tuple(seg.casefold() for seg in segs)
        for seg_cf in cf_tuple:
            if seg_cf in SPINE_DIRS or seg_cf in SPINE_BASENAMES or MASTER_PLAN_NAME_RE.fullmatch(seg_cf):
                return None, f"write_scope touches protected spine path '{tok}'"
        items.append(cf_tuple)
    if not items:
        return None, "write_scope must not be empty"
    return items, None


def _scopes_overlap(scopes_a: list[tuple[str, ...]], scopes_b: list[tuple[str, ...]]) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
    for pa in scopes_a:
        for pb in scopes_b:
            if pa[: len(pb)] == pb or pb[: len(pa)] == pa:
                return pa, pb
    return None


def _parse_and_validate_remote_worktree(raw: str) -> tuple[str | None, str | None]:
    if not raw or REMOTE_WORKTREE_RE.fullmatch(raw) is None:
        return None, f"invalid remote_worktree '{raw}'"
    if raw.endswith("/") or ".." in raw or "//" in raw:
        return None, f"invalid remote_worktree '{raw}'"
    cf = raw.casefold()
    segs = cf.split("/")
    if any(seg == ".lock" or seg.endswith(".lock") for seg in segs):
        return None, f"remote_worktree must not contain '.lock': '{raw}'"
    if cf.startswith(("refs/heads/", "release/")) or cf in {"head", "main", "master", "dev/workspace"}:
        return None, f"remote_worktree targets forbidden ref '{raw}'"
    return cf, None


def _parse_card_bindings(
    steps: list[tuple[str, str]], strict: bool, errors: list[str], *, is_legacy: bool = False,
) -> tuple[dict[str, str], dict[str, str], bool]:
    bindings: dict[str, str] = {}
    track_bindings: dict[str, str] = {}
    has_track_issue = False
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

        t_tokens = TRACK_TOKEN_RE.findall(body)
        if t_tokens:
            has_track_issue = True
            if is_legacy:
                errors.append(f"PHASE_CARD_LIFECYCLE_ERROR: track= is forbidden in legacy mode: '{body}'")
            elif len(t_tokens) > 1 or TRACK_ID_RE.fullmatch(t_tokens[0]) is None:
                errors.append(f"INVALID_TRACK_ID: invalid or duplicate track= token in '{body}'")
            else:
                track_bindings[body] = t_tokens[0]
                if state == " " and not tokens:
                    errors.append(f"MISSING_STEP_CARD_BINDING: tagged open step requires card= binding: '{body}'")

        if strict and state == "~" and not has_follow_up:
            note = re.sub(r"(?<!\w)(?:@v|carry:v|card=|deps=|track=)\S+", "", body)
            note = note.strip().split(maxsplit=1)
            if len(note) < 2 or not _substantive(note[1]):
                errors.append(f"INVALID_SUPERSEDED_STEP: add a replacement step or a reason for '{body}'")
        has_follow_up |= state == " "
    return bindings, track_bindings, has_track_issue


def _check_draft_cards(
    root: Path,
    draft_paths: list[Path],
    scan_errors: list[str],
    plan: dict,
    steps: list[tuple[str, str]],
    bindings: dict[str, str],
    indexed: dict[str, tuple[Path, str, bool]],
    done_names: set[str],
) -> None:
    errors = plan["drift_errors"]
    lifecycle = "PHASE_CARD_LIFECYCLE_ERROR:"
    errors.extend(scan_errors)
    if len(draft_paths) > MAX_DRAFT_CARDS:
        errors.append(f"DRAFT_CARD_LIMIT_EXCEEDED: found {len(draft_paths)} drafts (max {MAX_DRAFT_CARDS})")
    draft_seen: set[str] = set()
    archived_names = {name for name, (_, _, arch) in indexed.items() if arch}
    for path in draft_paths:
        rel = path.relative_to(root).as_posix()
        try:
            md = PlanMarkdown(path)
        except OSError as exc:
            errors.append(f"{lifecycle} cannot read draft {rel}: {exc}")
            continue
        ok = True
        status = (md.field("status", r"[A-Za-z_]+") or "").upper()
        if status != "DRAFT":
            errors.append(f"{lifecycle} draft {rel} must declare status: DRAFT")
            ok = False
        dups = md.duplicates()
        if dups:
            errors.append(f"{lifecycle} draft {rel} has duplicate metadata: {', '.join(dups)}")
            ok = False
        name_cf = path.name.casefold()
        if name_cf in draft_seen or name_cf in indexed or name_cf in done_names:
            errors.append(f"{lifecycle} draft {rel} collides with existing card basename")
            ok = False
        draft_seen.add(name_cf)
        if len(md.visible) > DRAFT_CARD_HARD_MAX_LINES or md.byte_count > DRAFT_CARD_HARD_MAX_BYTES:
            errors.append(
                f"PHASE_CARD_TOO_LONG: draft {rel} exceeds {DRAFT_CARD_HARD_MAX_LINES} lines or {DRAFT_CARD_HARD_MAX_BYTES} bytes"
            )
            ok = False
        if "expires_after_step" in md.metadata:
            exp_step = md.field("expires_after_step", r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}")
            if exp_step is None or EXPIRES_AFTER_STEP_RE.fullmatch(exp_step) is None:
                errors.append(f"{lifecycle} draft {rel} has invalid expires_after_step")
                ok = False
            else:
                matches = [(st, b) for st, b in steps if b.split() and b.split()[0] == exp_step]
                if not matches:
                    errors.append(f"{lifecycle} draft {rel} expires_after_step '{exp_step}' matches zero checklist steps")
                    ok = False
                else:
                    def _step_done(st: str, body: str) -> bool:
                        if st == "~":
                            return True
                        if st in ("x", "X"):
                            bound = bindings.get(body)
                            return True if bound is None else bound.casefold() in archived_names
                        return False

                    if all(_step_done(st, b) for st, b in matches):
                        errors.append(f"EXPIRED_DRAFT_ERROR: draft {rel} expired after step '{exp_step}'")
                        ok = False
        if ok:
            plan["notices"].append(
                f"STAGED_DRAFT_NOTICE: {rel} (read-only staging; do not ingest into cold-boot)"
            )


def _is_nonempty_stripped_str(val: object) -> bool:
    return isinstance(val, str) and bool(val) and val == val.strip()


def _parse_ver_tuple(val: str) -> tuple[int, int] | None:
    m = PLAN_VER_OPT_RE.fullmatch(val)
    if m is None:
        return None
    return int(m.group(1)), int(m.group(2))


def _check_track_ledger(root: Path, plan: dict) -> None:
    errors = plan["drift_errors"]
    tracks_dir = root / "tracks"
    ledger_path = tracks_dir / "TRACK_LEDGER.jsonl"
    if not os.path.lexists(tracks_dir) and not os.path.lexists(ledger_path):
        return
    if _is_link_or_reparse(tracks_dir):
        errors.append("INVALID_TRACK_LEDGER: tracks/ must not be a symlink, junction, or reparse point")
        return
    if not os.path.lexists(tracks_dir):
        return
    try:
        tracks_res = tracks_dir.resolve()
    except (OSError, RuntimeError):
        errors.append("INVALID_TRACK_LEDGER: cannot resolve tracks/")
        return
    if not tracks_dir.is_dir() or not _has_safe_uncollapsed_path(root, tracks_dir, tracks_res):
        errors.append("INVALID_TRACK_LEDGER: tracks/ is unsafe or not a directory")
        return
    if not os.path.lexists(ledger_path):
        return
    if _is_link_or_reparse(ledger_path):
        errors.append("INVALID_TRACK_LEDGER: tracks/TRACK_LEDGER.jsonl must not be a symlink or reparse point")
        return
    try:
        st = os.lstat(ledger_path)
        ledger_res = ledger_path.resolve()
    except (OSError, RuntimeError):
        errors.append("INVALID_TRACK_LEDGER: cannot stat tracks/TRACK_LEDGER.jsonl")
        return
    if (
        not stat.S_ISREG(st.st_mode)
        or st.st_nlink != 1
        or not _has_safe_uncollapsed_path(root, ledger_path, ledger_res)
    ):
        errors.append("INVALID_TRACK_LEDGER: tracks/TRACK_LEDGER.jsonl must be a regular unlinked file")
        return

    try:
        raw_text = ledger_res.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(f"INVALID_TRACK_LEDGER: unreadable or invalid UTF-8: {exc}")
        return

    def _no_dups(pairs: list[tuple[str, object]]) -> dict[str, object]:
        out: dict[str, object] = {}
        for k, v in pairs:
            if k in out:
                raise ValueError(f"duplicate key {k!r}")
            out[k] = v
        return out

    cur_ver_tuple = _parse_ver_tuple(plan["plan_version"]) if plan["plan_version"] else None
    run_states: dict[str, dict[str, object]] = {}
    run_starts: dict[str, str] = {}
    run_classes: dict[str, str] = {}
    probe_parent: dict[str, str] = {}
    active_confirmatory_runs: set[str] = set()
    lineage_fracs: dict[str, list[float]] = {}
    lineage_rollbacks: dict[str, int] = {}
    cached_contract: tuple[bool, dict[str, object] | None, str] = (False, None, "")

    def _get_locked_contract() -> tuple[dict[str, object] | None, str]:
        nonlocal cached_contract
        if not cached_contract[0]:
            try:
                cached_contract = (True, _load_locked_contract(root / "contract.json"), "")
            except (OSError, ValueError, TypeError) as exc:
                cached_contract = (True, None, str(exc))
        return cached_contract[1], cached_contract[2]

    for line_no, raw_line in enumerate(raw_text.splitlines(), start=1):
        if not raw_line.strip():
            continue
        try:
            row = json.loads(raw_line, object_pairs_hook=_no_dups)
        except ValueError as exc:
            errors.append(f"INVALID_TRACK_LEDGER: line {line_no}: {exc}")
            continue
        if not isinstance(row, dict):
            errors.append(f"INVALID_TRACK_LEDGER: line {line_no} must be a JSON object")
            continue

        for req_key in ("what", "reason", "timing", "spine_invariant_impact"):
            if not _is_nonempty_stripped_str(row.get(req_key)):
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} '{req_key}' must be non-empty stripped string")
        cls = row.get("classification")
        if not isinstance(cls, str) or cls not in TRACK_CLASSES:
            errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid classification")
            continue
        impact = row.get("spine_invariant_impact")
        if cls == "EXPLORATORY" and impact != "NONE":
            errors.append(f"EXPLORATORY_SPINE_IMPACT_FORBIDDEN: line {line_no} EXPLORATORY must have NONE impact")

        has_valid_ver = False
        if "plan_version" in row and row["plan_version"] is not None:
            pv = row["plan_version"]
            pv_t = _parse_ver_tuple(pv) if isinstance(pv, str) else None
            if pv_t is None or cur_ver_tuple is None or pv_t > cur_ver_tuple:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid or future plan_version {pv!r}")
            else:
                has_valid_ver = True
        if cls == "CONFIRMATORY" and impact != "NONE" and not has_valid_ver:
            errors.append(f"INVALID_TRACK_LEDGER: line {line_no} CONFIRMATORY non-NONE impact requires valid plan_version")

        inv_rec = row.get("invalidates_receipt")
        inv_valid = False
        if "invalidates_receipt" in row and inv_rec is not None:
            if _is_nonempty_stripped_str(inv_rec) or (
                isinstance(inv_rec, list) and inv_rec and all(_is_nonempty_stripped_str(x) for x in inv_rec)
            ):
                inv_valid = True
            else:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid invalidates_receipt")

        if "event_type" in row:
            et = row["event_type"]
            if not isinstance(et, str) or et not in INCIDENT_EVENT_TYPES:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid event_type")
                continue
            event_type = et
        else:
            event_type = "TRACK_EVENT"

        if event_type == "TRACK_EVENT":
            stray = sorted(INCIDENT_KEYS.union(TRACK_EVENT_BANNED_EXTRA_KEYS).intersection(row.keys()))
            if stray:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} TRACK_EVENT forbids incident keys {stray}")
            continue

        if event_type == "RUN_START":
            banned = sorted(BANNED_ON_NEW_EVENT_TYPES.intersection(row.keys()))
            if banned or set(row.keys()) != RUN_START_ALLOWLIST:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} RUN_START keys mismatch")
                continue
            run_id = row.get("run_id")
            recipe_sha = row.get("recipe_sha256")
            ev_raw = row.get("preflight_evidence")
            if not isinstance(run_id, str) or RUN_ID_RE.fullmatch(run_id) is None:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid run_id")
                continue
            if not isinstance(recipe_sha, str) or SHA256_HEX_RE.fullmatch(recipe_sha) is None:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid recipe_sha256")
                continue
            if impact != "NONE":
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} RUN_START requires NONE impact")
                continue
            if run_id in run_classes and run_classes[run_id] != cls:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} run_id '{run_id}' flipped classification")
                continue
            existing_state = run_states.get(run_id)
            if existing_state is not None:
                if existing_state["classification"] != cls:
                    errors.append(f"INVALID_TRACK_LEDGER: line {line_no} run_id '{run_id}' flipped classification")
                    continue
                if existing_state["active_recipe_sha"] != recipe_sha:
                    errors.append(
                        f"INVALID_TRACK_LEDGER: line {line_no} RUN_START '{run_id}' conflicts with existing recipe_sha256"
                    )
                    continue
            if run_id in run_starts:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} duplicate RUN_START '{run_id}'")
                continue
            ev_path = _valid_probe_evidence(root, ledger_path, str(ev_raw)) if isinstance(ev_raw, str) else None
            if ev_path is None:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid preflight_evidence")
                continue
            base_obj = _load_strict_probe_json(ev_path)
            if (
                base_obj is None
                or base_obj.get("schema") != "preflight_baseline_v1"
                or base_obj.get("run_id") != run_id
                or base_obj.get("recipe_sha256") != recipe_sha
            ):
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} preflight_evidence mismatch")
                continue
            contract, cerr = _get_locked_contract()
            if contract is None:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} {cerr}")
                continue
            if contract.get("telemetry_profile") is not None:
                psha = base_obj.get("probes_sha256")
                if (
                    base_obj.get("health_schema") != "training_health_v2"
                    or not isinstance(psha, str)
                    or SHA256_HEX_RE.fullmatch(psha) is None
                ):
                    errors.append(f"INVALID_TRACK_LEDGER: line {line_no} v1 baseline forbidden under v2 contract")
                    continue
            if cls == "CONFIRMATORY" and active_confirmatory_runs:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} multiple active CONFIRMATORY RUN_START entries")
                continue
            run_starts[run_id] = cls
            run_classes[run_id] = cls
            if existing_state is None:
                run_states[run_id] = {
                    "classification": cls,
                    "active_recipe_sha": recipe_sha,
                    "patch_count": 0,
                    "aborted": False,
                }
            if cls == "CONFIRMATORY":
                active_confirmatory_runs.add(run_id)
            continue

        if event_type == "PROBE_RESULT":
            banned = sorted(BANNED_ON_NEW_EVENT_TYPES.intersection(row.keys()))
            if banned or set(row.keys()) != PROBE_RESULT_ALLOWLIST:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} PROBE_RESULT keys mismatch")
                continue
            run_id = row.get("run_id")
            parent_id = row.get("parent_run_id")
            probe_type = row.get("probe_type")
            ckpt_step = row.get("checkpoint_step")
            verdict = row.get("verdict")
            cfrac = row.get("compute_frac")
            ev_raw = row.get("probe_evidence")
            if not isinstance(run_id, str) or RUN_ID_RE.fullmatch(run_id) is None:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid run_id")
                continue
            if not isinstance(parent_id, str) or RUN_ID_RE.fullmatch(parent_id) is None or parent_id == run_id:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid parent_run_id")
                continue
            if impact != "NONE":
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} PROBE_RESULT requires NONE impact")
                continue
            if not isinstance(probe_type, str) or probe_type not in PROBE_TYPES:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid probe_type")
                continue
            if type(ckpt_step) is not int or ckpt_step < 0:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} checkpoint_step must be int >= 0")
                continue
            if not isinstance(verdict, str) or not verdict:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid verdict")
                continue
            if type(cfrac) not in (int, float) or not math.isfinite(float(cfrac)) or not (0.0 < float(cfrac) <= 1.0):
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid compute_frac")
                continue
            contract, cerr = _get_locked_contract()
            if contract is None:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} {cerr}")
                continue
            fb = contract.get("fork_budget_pct")
            sp = contract.get("spike_policy")
            rq = sp.get("rollback_quota") if isinstance(sp, dict) else None
            if (
                type(fb) not in (int, float)
                or not math.isfinite(float(fb))
                or not (0.0 < float(fb) <= 0.10)
                or type(rq) is not int
                or not (0 <= rq <= 2)
            ):
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} contract PI ceilings out of bounds")
                continue
            root_id = _resolve_probe_root(parent_id, probe_parent)
            if root_id is None or root_id not in run_starts:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} ghost or cyclic parent_run_id '{parent_id}'")
                continue
            if run_starts[root_id] != cls:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} PROBE_RESULT classification mismatch vs root")
                continue
            if run_id in run_classes and run_classes[run_id] != cls:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} run_id '{run_id}' flipped classification")
                continue
            if run_id in run_starts:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} PROBE_RESULT run_id '{run_id}' collides with RUN_START")
                continue
            if run_id in probe_parent:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} duplicate PROBE_RESULT run_id '{run_id}'")
                continue
            anc_cur = parent_id
            anc_seen: set[str] = set()
            creates_cycle = False
            while True:
                if anc_cur == run_id:
                    creates_cycle = True
                    break
                if anc_cur not in probe_parent or anc_cur in anc_seen:
                    break
                anc_seen.add(anc_cur)
                anc_cur = probe_parent[anc_cur]
            if creates_cycle:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} PROBE_RESULT run_id '{run_id}' creates lineage cycle")
                continue
            ev_path = _valid_probe_evidence(root, ledger_path, str(ev_raw)) if isinstance(ev_raw, str) else None
            if ev_path is None:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid probe_evidence")
                continue
            if probe_type in PRODUCER_BACKED_PROBE_TYPES:
                if verdict not in PRODUCER_BACKED_VERDICTS[probe_type]:
                    errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid verdict '{verdict}' for {probe_type}")
                    continue
                rep = _load_strict_probe_json(ev_path)
                if (
                    rep is None
                    or rep.get("run_id") != run_id
                    or rep.get("verdict") != verdict
                    or type(rep.get("exit_code")) is not int
                ):
                    errors.append(f"INVALID_TRACK_LEDGER: line {line_no} probe_evidence report mismatch")
                    continue
            else:
                if verdict not in ENUM_ONLY_PROBE_VERDICTS[probe_type]:
                    errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid enum verdict '{verdict}' for {probe_type}")
                    continue
            fracs = lineage_fracs.setdefault(root_id, [])
            fracs.append(float(cfrac))
            if math.fsum(fracs) > float(fb) + 1e-9:
                errors.append(f"FORK_BUDGET_EXCEEDED: line {line_no} lineage '{root_id}' exceeded fork_budget_pct")
                continue
            if probe_type == "SPIKE_TRIAGE" and verdict == "STATE_BATCH_RESONANCE_SKIP":
                cnt = lineage_rollbacks.get(root_id, 0) + 1
                lineage_rollbacks[root_id] = cnt
                if cnt > rq:
                    errors.append(f"ROLLBACK_QUOTA_EXCEEDED: line {line_no} lineage '{root_id}' exceeded rollback_quota")
                    continue
            probe_parent[run_id] = parent_id
            run_classes[run_id] = cls
            continue

        if event_type == "DEAD_END":
            banned = sorted(BANNED_ON_NEW_EVENT_TYPES.intersection(row.keys()))
            keys = set(row.keys())
            if banned or not DEAD_END_REQUIRED_KEYS.issubset(keys) or not keys.issubset(DEAD_END_ALLOWLIST):
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} DEAD_END keys mismatch")
                continue
            run_id = row.get("run_id")
            ckpt_step = row.get("checkpoint_step")
            if not isinstance(run_id, str) or RUN_ID_RE.fullmatch(run_id) is None:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid run_id")
                continue
            if impact != "NONE":
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} DEAD_END requires NONE impact")
                continue
            if type(ckpt_step) is not int or ckpt_step < 0:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} checkpoint_step must be int >= 0")
                continue
            if not _is_nonempty_stripped_str(row.get("killed_by")) or not _is_nonempty_stripped_str(row.get("revive_if")):
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} DEAD_END killed_by/revive_if invalid")
                continue
            if "dead_end_evidence" in row and row["dead_end_evidence"] is not None:
                dev = row["dead_end_evidence"]
                if not isinstance(dev, str) or _valid_probe_evidence(root, ledger_path, dev) is None:
                    errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid dead_end_evidence")
                    continue
            if run_id in run_classes and run_classes[run_id] != cls:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} run_id '{run_id}' flipped classification")
                continue
            run_classes[run_id] = cls
            active_confirmatory_runs.discard(run_id)
            continue

        iclass = row.get("intervention_class")
        run_id = row.get("run_id")
        ckpt_step = row.get("checkpoint_step")
        action = row.get("action")
        recipe_sha = row.get("recipe_sha256")
        if not isinstance(iclass, str) or iclass not in INTERVENTION_CLASSES:
            errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid intervention_class")
            continue
        if not isinstance(run_id, str) or RUN_ID_RE.fullmatch(run_id) is None:
            errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid run_id")
            continue
        if type(ckpt_step) is not int or ckpt_step < 0:
            errors.append(f"INVALID_TRACK_LEDGER: line {line_no} checkpoint_step must be int >= 0")
            continue
        if not isinstance(action, str) or action not in INTERVENTION_ACTIONS:
            errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid action")
            continue
        if not isinstance(recipe_sha, str) or SHA256_HEX_RE.fullmatch(recipe_sha) is None:
            errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid recipe_sha256")
            continue
        if event_type == "INTERVENTION" and action == "LOG_ONLY":
            errors.append(f"INVALID_TRACK_LEDGER: line {line_no} INTERVENTION cannot have action LOG_ONLY")
            continue

        equiv_ok = False
        ev_ok = True
        for ev_key in ("equiv_evidence", "resume_parity_evidence"):
            if ev_key in row and row[ev_key] is not None:
                ev_val = row[ev_key]
                if not _is_nonempty_stripped_str(ev_val) or not _valid_receipt_evidence(root, ledger_path, str(ev_val)):
                    errors.append(f"INVALID_TRACK_LEDGER: line {line_no} invalid {ev_key}")
                    ev_ok = False
                elif ev_key == "equiv_evidence":
                    equiv_ok = True

        if run_id in run_classes and run_classes[run_id] != cls:
            errors.append(f"INVALID_TRACK_LEDGER: line {line_no} run_id '{run_id}' flipped classification")
            continue

        hotpatch_code = "CONFIRMATORY_HOTPATCH_FORBIDDEN" if cls == "CONFIRMATORY" else "INVALID_TRACK_LEDGER"
        rstate = run_states.get(run_id)
        if rstate is None:
            rstate = {
                "classification": cls,
                "active_recipe_sha": recipe_sha,
                "patch_count": 0,
                "aborted": False,
            }
            run_states[run_id] = rstate
            run_classes[run_id] = cls
        else:
            if rstate["classification"] != cls:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} run_id '{run_id}' flipped classification")
                continue
            if rstate["aborted"] and action in {"RESUME_SAME_ARM", "PATCH_WITH_EQUIV_CHECK"}:
                errors.append(f"{hotpatch_code}: line {line_no} run_id '{run_id}' resumed/patched after ABORT_AND_REFORK")
                continue
            if action == "RESUME_SAME_ARM" and recipe_sha != rstate["active_recipe_sha"]:
                errors.append(f"{hotpatch_code}: line {line_no} run_id '{run_id}' recipe_sha256 drifted on RESUME_SAME_ARM")
                continue

        if iclass == "INFRA_EQUIVALENT":
            if impact != "NONE":
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} INFRA_EQUIVALENT requires NONE impact")
            if action == "PATCH_WITH_EQUIV_CHECK":
                errors.append(f"{hotpatch_code}: line {line_no} INFRA_EQUIVALENT forbids PATCH_WITH_EQUIV_CHECK")
        elif iclass == "NUMERIC_STABILITY":
            if cls == "CONFIRMATORY" and action == "RESUME_SAME_ARM":
                errors.append(f"CONFIRMATORY_HOTPATCH_FORBIDDEN: line {line_no} CONFIRMATORY NUMERIC_STABILITY forbids RESUME_SAME_ARM")
            elif action == "PATCH_WITH_EQUIV_CHECK":
                if cls == "CONFIRMATORY":
                    if not equiv_ok:
                        errors.append(f"CONFIRMATORY_HOTPATCH_FORBIDDEN: line {line_no} NUMERIC_STABILITY patch requires valid equiv_evidence")
                    elif not ev_ok:
                        continue
                    elif impact != "NONE" and not has_valid_ver:
                        errors.append(f"INVALID_TRACK_LEDGER: line {line_no} non-NONE patch impact requires valid plan_version")
                    elif int(rstate["patch_count"]) >= 1:
                        errors.append(f"CONFIRMATORY_HOTPATCH_FORBIDDEN: line {line_no} exceeds max 1 patch per run_id")
                    else:
                        rstate["patch_count"] = int(rstate["patch_count"]) + 1
                        rstate["active_recipe_sha"] = recipe_sha
                elif ev_ok:
                    rstate["active_recipe_sha"] = recipe_sha
        elif iclass == "SCIENTIFIC_CHANGE":
            if cls == "CONFIRMATORY" and action in {"RESUME_SAME_ARM", "PATCH_WITH_EQUIV_CHECK"}:
                errors.append(f"CONFIRMATORY_HOTPATCH_FORBIDDEN: line {line_no} CONFIRMATORY SCIENTIFIC_CHANGE forbids {action}")
            elif cls == "CONFIRMATORY" and action == "ABORT_AND_REFORK" and not inv_valid:
                errors.append(f"INVALID_TRACK_LEDGER: line {line_no} SCIENTIFIC_CHANGE ABORT_AND_REFORK requires invalidates_receipt")
            elif cls == "EXPLORATORY" and action == "PATCH_WITH_EQUIV_CHECK" and ev_ok:
                rstate["active_recipe_sha"] = recipe_sha

        if action == "ABORT_AND_REFORK":
            rstate["aborted"] = True
            if cls == "CONFIRMATORY":
                active_confirmatory_runs.discard(run_id)


def _check_two_layer_plan(
    root: Path, master: Path, markdown: PlanMarkdown, plan: dict, steps: list[tuple[str, str]],
    cards: dict[Path, PlanMarkdown], git_root: Path | None,
) -> tuple[dict[str, str], dict[str, tuple[Path, str, bool]], set[str]]:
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

    bindings, track_bindings, has_track_issue = _parse_card_bindings(steps, strict, errors, is_legacy=False)
    indexed, done_names = _check_card_lifecycle(
        root, master, plan, cards, bindings, track_bindings, has_track_issue, git_root
    )
    return bindings, indexed, done_names


def _check_card_lifecycle(
    root: Path, master: Path, plan: dict, cards: dict[Path, PlanMarkdown],
    bindings: dict[str, str], track_bindings: dict[str, str], has_track_issue: bool,
    git_root: Path | None,
) -> tuple[dict[str, tuple[Path, str, bool]], set[str]]:
    errors = plan["drift_errors"]
    lifecycle = "PHASE_CARD_LIFECYCLE_ERROR:"
    receipt = "UNVERIFIED_COMPLETED_PHASE_CARD:"
    indexed: dict[str, tuple[Path, str, bool]] = {}
    live_cards: list[tuple[Path, str]] = []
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
    superseded = {bindings[step].casefold() for step in plan["superseded"] if step in bindings}

    tagged_opens = [s for s in opens if s in track_bindings]
    untagged_opens = [s for s in opens if s not in track_bindings]
    open_tracks = list(dict.fromkeys(track_bindings[s] for s in tagged_opens))
    _ = has_track_issue
    multi_track = bool(open_tracks) or any(TRACK_TOKEN_RE.search(s) for s in opens)
    plan["open_tracks"] = open_tracks

    if not multi_track:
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

        for path, status in live_cards:
            name = path.name.casefold()
            rel = path.relative_to(root).as_posix()
            if "track" in cards[path].metadata:
                errors.append(f"{lifecycle} {rel} declares track: but no open step is tagged with track=<id>")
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
                    plan["untracked_cards"].append(git_path)
                    plan["untracked_card"] = plan["untracked_cards"][0]
                    plan["notices"].append(f"UNTRACKED_PHASE_CARD_WARNING: commit {rel} alongside the Master Plan")
    else:
        if tagged_opens and untagged_opens:
            errors.append(f"{lifecycle} cannot mix track=-tagged and untagged open steps")
        if len(open_tracks) > MAX_ACTIVE_TRACKS:
            errors.append(f"{lifecycle} at most {MAX_ACTIVE_TRACKS} active tracks allowed (got {len(open_tracks)})")

        first_step_by_track: dict[str, str] = {}
        first_card_by_track: dict[str, str] = {}
        cards_by_track: dict[str, set[str]] = {}
        for s in tagged_opens:
            tid = track_bindings[s]
            if tid not in first_step_by_track:
                first_step_by_track[tid] = s
                if s in bindings:
                    first_card_by_track[tid] = bindings[s]
            if s in bindings:
                cards_by_track.setdefault(tid, set()).add(bindings[s].casefold())

        seen_card_owner: dict[str, str] = {}
        for tid, cset in cards_by_track.items():
            for cname in sorted(cset):
                owner = seen_card_owner.get(cname)
                if owner is not None and owner != tid:
                    errors.append(f"{lifecycle} tracks '{owner}' and '{tid}' cannot share card '{cname}'")
                seen_card_owner[cname] = tid

        if len(live_cards) > MAX_ACTIVE_TRACKS or (live_cards and (not opens or plan["status_done"])):
            errors.append(f"{lifecycle} expected at most {MAX_ACTIVE_TRACKS} live cards, and none when the plan is closed")
        if open_names & {name for name, (_, _, archived) in indexed.items() if archived}:
            errors.append(f"{lifecycle} open steps reference archived cards")
        for name in sorted((done_names & open_names) - live_names):
            errors.append(f"{lifecycle} partially completed phase {name} requires a live card")

        live_by_track: dict[str, tuple[Path, str, PlanMarkdown]] = {}
        for path, status in live_cards:
            name = path.name.casefold()
            rel = path.relative_to(root).as_posix()
            md = cards[path]
            if status == "DRAFT" and name in done_names:
                errors.append(f"{lifecycle} completed steps reference DRAFT card {rel}")
            if name in superseded - open_names:
                errors.append(f"{lifecycle} superseded card {rel} must be archived")
            errors.extend(_check_live_card(rel, md, status, master.name, plan["version_field"]))
            plan["notices"].append(f"active_card={rel} ({status})")

            if "track" not in md.metadata:
                errors.append(f"{lifecycle} multi-track live card {rel} must declare 'track: <id>'")
            else:
                tid = md.field("track", r"[a-z][a-z0-9_-]{0,23}")
                if tid is None or TRACK_ID_RE.fullmatch(tid) is None:
                    errors.append(f"INVALID_TRACK_ID: {rel} has invalid track metadata")
                elif tid not in open_tracks:
                    errors.append(f"{lifecycle} {rel} track '{tid}' has no open steps")
                elif tid in live_by_track:
                    errors.append(f"{lifecycle} duplicate live card for track '{tid}': {rel}")
                else:
                    expected_card = first_card_by_track.get(tid)
                    if expected_card and name != expected_card.casefold():
                        errors.append(f"{lifecycle} {rel} does not match first open card {expected_card} for track '{tid}'")
                    live_by_track[tid] = (path, status, md)

            if git_root is not None:
                git_path = path.relative_to(git_root).as_posix()
                if _git(git_root, "--literal-pathspecs", "ls-files", "--error-unmatch", "--", git_path)[0] == 1:
                    plan["untracked_cards"].append(git_path)
                    plan["untracked_card"] = plan["untracked_cards"][0]
                    plan["notices"].append(f"UNTRACKED_PHASE_CARD_WARNING: commit {rel} alongside the Master Plan")

        ordered_live_tracks = [tid for tid in open_tracks if tid in live_by_track]
        plan["active_tracks"] = ordered_live_tracks

        if not plan["status_done"]:
            for tid in open_tracks:
                if tid not in live_by_track:
                    fc = first_card_by_track.get(tid)
                    if fc and fc.casefold() not in indexed and fc.casefold() not in done_names:
                        plan["notices"].append(
                            f"NEXT_PHASE_CARD_REQUIRED: inspect prior receipts, then author phases/{fc}"
                        )

        if len(ordered_live_tracks) == 1:
            t0 = ordered_live_tracks[0]
            plan["computed_now"] = first_step_by_track[t0]
        elif len(ordered_live_tracks) == 2:
            t1, t2 = ordered_live_tracks[0], ordered_live_tracks[1]
            plan["computed_now"] = f"[{t1}] {first_step_by_track[t1]} | [{t2}] {first_step_by_track[t2]}"
            plan["track_now"] = [(t1, first_step_by_track[t1]), (t2, first_step_by_track[t2])]

        k_live = len(ordered_live_tracks)
        conf_count = 0
        expl_count = 0
        scopes_by_track: dict[str, list[tuple[str, ...]]] = {}
        wt_by_track: dict[str, str] = {}
        for tid in ordered_live_tracks:
            path, _, md = live_by_track[tid]
            rel = path.relative_to(root).as_posix()
            if "track_class" in md.metadata:
                tcls = md.field("track_class", r"[A-Z_]+")
                if tcls not in TRACK_CLASSES:
                    errors.append(f"{lifecycle} {rel} has invalid track_class")
                    tcls = "CONFIRMATORY"
            else:
                tcls = "CONFIRMATORY"
            if tcls == "CONFIRMATORY":
                conf_count += 1
            else:
                expl_count += 1

            if "write_scope" in md.metadata:
                ws_raw = md.field("write_scope", r"\S(?:.*?\S)?")
                parsed_ws, ws_err = _parse_and_validate_write_scope(ws_raw) if ws_raw else (None, "empty or invalid write_scope")
                if ws_err or parsed_ws is None:
                    errors.append(f"TRACK_BOUNDARY_OVERLAP: {rel}: {ws_err}")
                else:
                    scopes_by_track[tid] = parsed_ws
            elif tcls == "EXPLORATORY" or k_live == 2:
                errors.append(f"TRACK_BOUNDARY_OVERLAP: {rel} requires write_scope")

            if "remote_worktree" in md.metadata:
                wt_raw = md.field("remote_worktree", r"\S+")
                wt_cf, wt_err = _parse_and_validate_remote_worktree(wt_raw) if wt_raw else (None, "empty or invalid remote_worktree")
                if wt_err or wt_cf is None:
                    errors.append(f"TRACK_WORKTREE_COLLISION: {rel}: {wt_err}")
                else:
                    wt_by_track[tid] = wt_cf
            elif k_live == 2:
                errors.append(f"TRACK_WORKTREE_COLLISION: {rel} requires remote_worktree for 2-track execution")

            if tcls == "EXPLORATORY":
                imp = md.field("spine_invariant_impact", r"\S(?:.*?\S)?") if "spine_invariant_impact" in md.metadata else None
                if imp != "NONE":
                    errors.append(f"EXPLORATORY_SPINE_IMPACT_FORBIDDEN: {rel} must set 'spine_invariant_impact: NONE'")
                bud = md.field("max_delegations", r"\S+") if "max_delegations" in md.metadata else None
                if bud is None or SCOUT_BUDGET_RE.fullmatch(bud) is None:
                    errors.append(f"MISSING_SCOUT_BUDGET: {rel} must set positive integer max_delegations")
            else:
                if "spine_invariant_impact" in md.metadata and md.field("spine_invariant_impact", r"\S(?:.*?\S)?") is None:
                    errors.append(f"{lifecycle} {rel} has invalid spine_invariant_impact")
                if "max_delegations" in md.metadata:
                    bud = md.field("max_delegations", r"\S+")
                    if bud is None or SCOUT_BUDGET_RE.fullmatch(bud) is None:
                        errors.append(f"{lifecycle} {rel} has invalid max_delegations")

        if conf_count >= 2:
            errors.append(f"MULTIPLE_CONFIRMATORY_TRACKS: found {conf_count} CONFIRMATORY/default tracks (max 1)")
        if expl_count >= 2:
            errors.append(f"{lifecycle} found {expl_count} EXPLORATORY tracks (max 1)")
        if k_live == 2:
            t1, t2 = ordered_live_tracks[0], ordered_live_tracks[1]
            if t1 in scopes_by_track and t2 in scopes_by_track:
                overlap = _scopes_overlap(scopes_by_track[t1], scopes_by_track[t2])
                if overlap is not None:
                    errors.append(
                        f"TRACK_BOUNDARY_OVERLAP: tracks '{t1}' and '{t2}' overlap on "
                        f"'{'/'.join(overlap[0])}' vs '{'/'.join(overlap[1])}'"
                    )
            if t1 in wt_by_track and t2 in wt_by_track and wt_by_track[t1] == wt_by_track[t2]:
                errors.append(
                    f"TRACK_WORKTREE_COLLISION: tracks '{t1}' and '{t2}' share remote_worktree '{wt_by_track[t1]}'"
                )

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

    return indexed, done_names


def _empty_plan(name: str, error: str) -> dict:
    return {
        "mode": "legacy", "name": name, "plan_version": None, "done": [], "active_open": [],
        "superseded": [], "computed_now": "NONE", "notices": [], "untracked_card": None,
        "untracked_cards": [], "active_tracks": [], "open_tracks": [], "track_now": [],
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

    card_paths, draft_paths, scan_errors = _scan_phases_dir(root)
    cards = {path: PlanMarkdown(path) for path in card_paths}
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
        "untracked_cards": [], "active_tracks": [], "open_tracks": [], "track_now": [],
    }
    if plan["mode"] != "legacy":
        bindings, indexed, done_names = _check_two_layer_plan(root, cand, markdown, plan, steps, cards, git_root)
    else:
        for _, body in steps:
            if TRACK_TOKEN_RE.search(body):
                plan["drift_errors"].append(f"PHASE_CARD_LIFECYCLE_ERROR: track= is forbidden in legacy mode: '{body}'")
        bindings, indexed, done_names = {}, {}, set()
    if draft_paths or scan_errors:
        _check_draft_cards(root, draft_paths, scan_errors, plan, steps, bindings, indexed, done_names)
    _check_track_ledger(root, plan)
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


def _git_dirty(root: Path, untracked_card: str | Sequence[str] | None = None) -> tuple[int, bool]:
    rc, status = _git(root, "status", "--porcelain", "-z", "--untracked-files=all", "--", ".", ":!00_SESSION_HANDOFF.md")
    if isinstance(untracked_card, str):
        allowed = {f"?? {untracked_card}"} if untracked_card else set()
    elif untracked_card:
        allowed = {f"?? {item}" for item in untracked_card if item}
    else:
        allowed = set()
    return rc, any(entry and entry not in allowed for entry in status.split("\0"))


def _build_auto_lines(
    root: Path, gpu01_info: str | None = None, mode: str = "NORMAL", max_lines: int = 50,
    timestamp: str | None = None, *, anchor_sha: str | None = None, local_head: str | None = None,
    plan: dict | None = None, header_style: str = "en", track_remotes: dict[str, str] | None = None,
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
        _, dirty = _git_dirty(root, plan["untracked_cards"])
        wt_count, prunable = _git_worktree_stats(root)
        live_wt_count = max(0, wt_count - prunable)
        branch_disp = f"{branch or 'HEAD'} ({live_wt_count} worktrees)" if live_wt_count > 1 else (branch or "HEAD")
        local_git_row = f"| local ({root.name}) | {branch_disp} | {head or 'none'} | {'yes' if dirty else 'no'} |"
    else:
        local_git_row = f"| local ({root.name}) | n/a | not-git | n/a |"

    last_done = plan["done"][-1] if plan["done"] else "none"
    active_total = len(plan["done"]) + len(plan["active_open"])
    anchor_suffix = f" · anchor=pass@{anchor_sha}" if anchor_sha else ""
    header_suffix = (
        f"\uff08\u4e00\u6b21\u6027\u63a5\u529b\u68d2\uff0c≤{max_lines} \u884c\uff09"
        if header_style == "zh"
        else f" (one-shot baton, <={max_lines} lines)"
    )
    active_tracks = plan.get("active_tracks") or []
    if len(active_tracks) == 2 and plan.get("track_now"):
        t_map = track_remotes or {}
        now_lines = []
        gpu_lines = []
        for tid, step_text in plan["track_now"]:
            disp = (
                "BLOCKED: plan revision / PI triage required (STUCK mode)"
                if mode.upper() == "STUCK"
                else step_text
            )
            now_lines.append(f"Now [{tid}]: - [ ] {disp}")
            info = t_map.get(tid, "N/A-local-only")
            gpu_lines.append(f"| gpu01 ({tid}) | {info} | - | - |")
        return [
            f"# HANDOFF · {now_str} · mode={mode.upper()} · plan=v{plan_ver_disp}{anchor_suffix}{header_suffix}",
            "<!-- AUTO extract_handoff_state.py — do not hand-edit -->",
            (
                f"Plan: {plan['name']} (v{plan_ver_disp}) · {len(plan['done'])}/{active_total} active done "
                f"({len(plan['superseded'])} superseded) · AGENTS.md @ {agents_sha}"
            ),
            f"Last-[x]: {last_done}",
            *now_lines,
            "| repo | branch | HEAD | dirty |",
            "|---|---|---|---|",
            local_git_row,
            *gpu_lines,
            "<!-- /AUTO -->",
        ]

    computed_now = (
        "BLOCKED: plan revision / PI triage required (STUCK mode)"
        if mode.upper() == "STUCK"
        else plan["computed_now"]
    )
    info = gpu01_info if gpu01_info is not None else "N/A-local-only"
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
        f"| gpu01 | {info} | - | - |",
        "<!-- /AUTO -->",
    ]


def render_auto_block(
    project_dir: Path, gpu01_info: str | None = None, mode: str = "NORMAL", max_lines: int = 50,
    *, track_remotes: dict[str, str] | None = None,
) -> str:
    return "\n".join(
        _build_auto_lines(
            project_dir.resolve(), gpu01_info, mode, max_lines=max_lines, track_remotes=track_remotes
        )
    )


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
        stat_res = resolved.stat()
        if _is_verified_archived_card(root, cand_path, resolved, stat_res):
            return
        if (
            _is_circular_doc_name(cand_path.name) or _is_circular_doc_name(resolved.name)
            or cand_path.name.casefold() == "track_ledger.jsonl"
            or resolved.name.casefold() == "track_ledger.jsonl"
            or _has_phase_component(root, cand_path) or _has_phase_component(root, resolved)
            or _has_tracks_component(root, cand_path) or _has_tracks_component(root, resolved)
            or (stat_res.st_nlink > 1 and _links_to_nested_governance(root, resolved))
        ):
            errors.append(f"CIRCULAR_CLAIM_EVIDENCE: {joined}")
        elif _validate_verify_receipt_json(cand_path, resolved, stat_res, root=root) is False:
            errors.append(f"INVALID_VERIFY_RECEIPT: {joined}")
        elif _is_link_or_reparse(cand_path) or (
            resolved.is_relative_to(root) and not _has_safe_uncollapsed_path(root, cand_path, resolved)
        ):
            errors.append(f"CIRCULAR_CLAIM_EVIDENCE: {joined}")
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
    parsed_track_remotes: dict[str, str] | None = None
    gpu01_cell = ""
    if len(auto_lines) == 12:
        t_rows = [AUTO_GPU_2TRACK_RE.fullmatch(ln) for ln in auto_lines[9:11]]
        if not all(t_rows):
            errors.append("UNPROBED_GPU01_STATE: malformed 2-track gpu01 rows in AUTO block")
            return 1, errors, ""
        parsed_track_remotes = {}
        expect_parts: list[str] = []
        for m in t_rows:
            assert_tid, assert_info = m.group(1), m.group(2).strip()
            if not GPU01_INFO_RE.fullmatch(assert_info):
                errors.append(
                    f"UNPROBED_GPU01_STATE: '{assert_info}' for track '{assert_tid}' must match "
                    "'<branch>@<sha> dirty=yes|no [jobs=...]' or 'N/A-local-only'"
                )
            parsed_track_remotes[assert_tid] = assert_info
            expect_parts.append(f"{assert_tid}={assert_info}")
        gpu01_cell = "; ".join(expect_parts)
    else:
        gpu_row_m = re.search(r"^\| gpu01 \| (.+?) \| - \| - \|$", auto_block_text, flags=re.MULTILINE)
        gpu01_cell = gpu_row_m.group(1).strip() if gpu_row_m else ""
        if not GPU01_INFO_RE.fullmatch(gpu01_cell):
            errors.append(
                f"UNPROBED_GPU01_STATE: '{gpu01_cell}' must match '<branch>@<sha> dirty=yes|no [jobs=...]' or 'N/A-local-only'"
            )

    expected_auto_lines = _build_auto_lines(
        root, gpu01_info=gpu01_cell if parsed_track_remotes is None else None, mode=mode_str, max_lines=max_lines,
        timestamp=ts_str, anchor_sha=anchor_sha, plan=plan, header_style=header_style,
        track_remotes=parsed_track_remotes,
    )
    if valid_anchor and len(auto_lines) == len(expected_auto_lines):
        local_row_idx = 2 + AUTO_BODY_PREFIXES.index("| local (")
        if len(auto_lines) == 12:
            local_row_idx = 8
        if (
            local_row_idx < len(auto_lines)
            and auto_lines[local_row_idx].startswith("| local (")
            and expected_auto_lines[local_row_idx].startswith("| local (")
        ):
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


def _dominant_eol(head_bytes: bytes) -> bytes:
    counts = {b"\r\n": 0, b"\r": 0, b"\n": 0}
    for tok in re.findall(rb"\r\n|\r|\n", head_bytes):
        counts[tok] += 1
    best_tok = b"\n"
    best_cnt = -1
    for tok in (b"\r\n", b"\n", b"\r"):
        if counts[tok] > best_cnt:
            best_cnt = counts[tok]
            best_tok = tok
    return best_tok if best_cnt > 0 else b"\n"


def write_auto_in_place(
    project_dir: Path, gpu01_info: str | None = None, mode: str = "NORMAL", max_lines: int = 50, *,
    anchor_sha: str | None = None, track_remotes: dict[str, str] | None = None,
) -> None:
    _validate_max_lines(max_lines)
    root = project_dir.resolve()
    plan = inspect_plan(root)
    _require_writable_plan(plan)
    path = root / "00_SESSION_HANDOFF.md"
    auto_lines = _build_auto_lines(
        root, gpu01_info=gpu01_info, mode=mode, max_lines=max_lines,
        anchor_sha=anchor_sha, local_head=anchor_sha, plan=plan, track_remotes=track_remotes,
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
        eol = _dominant_eol(head_bytes)
        new_header_and_auto = eol.join(line.encode("utf-8") for line in auto_lines)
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


def _require_clean_worktree(
    root: Path, allowed_untracked: str | Sequence[str] | None, *, boot: bool = False
) -> str | None:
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


def _parse_track_remotes(raw_items: list[str] | None) -> tuple[dict[str, str] | None, str | None]:
    if not raw_items:
        return None, None
    out: dict[str, str] = {}
    for item in raw_items:
        if "=" not in item:
            return None, f"INVALID_TRACK_REMOTE: expected '<track_id>=<gpu01_info>', got '{item}'"
        tid, info = item.split("=", 1)
        if TRACK_ID_RE.fullmatch(tid) is None:
            return None, f"INVALID_TRACK_REMOTE: invalid track id '{tid}'"
        if tid in out:
            return None, f"INVALID_TRACK_REMOTE: duplicate track id '{tid}'"
        if gpu_err := _validate_gpu01_cli(info):
            return None, f"INVALID_TRACK_REMOTE: {gpu_err}"
        out[tid] = info
    return out, None


def _validate_remote_args_for_plan(
    plan: dict, gpu01_info: str | None, raw_track_remotes: list[str] | None
) -> tuple[str | None, dict[str, str] | None, str | None]:
    active_tracks = plan.get("active_tracks") or []
    k_live = len(active_tracks)
    if raw_track_remotes and gpu01_info is not None:
        return None, None, "INVALID_TRACK_REMOTE: cannot combine --track-remote with --gpu01-info"
    if k_live == 2:
        if gpu01_info is not None:
            return None, None, "INVALID_TRACK_REMOTE: 2-track plan requires --track-remote instead of --gpu01-info"
        t_map, err = _parse_track_remotes(raw_track_remotes)
        if err:
            return None, None, err
        if t_map is None or set(t_map.keys()) != set(active_tracks):
            return (
                None,
                None,
                f"INVALID_TRACK_REMOTE: must provide exact track remotes for {active_tracks}",
            )
        return None, t_map, None
    if raw_track_remotes:
        return None, None, "INVALID_TRACK_REMOTE: --track-remote is only valid for 2-track plans"
    resolved_gpu = gpu01_info if gpu01_info is not None else "N/A-local-only"
    if err := _validate_gpu01_cli(resolved_gpu):
        return None, None, err
    return resolved_gpu, None, None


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
    parser.add_argument("--gpu01-info", default=None, help="'<branch>@<sha> dirty=yes|no [jobs=...]' or 'N/A-local-only'")
    parser.add_argument(
        "--track-remote",
        action="append",
        default=None,
        help="Repeatable '<track_id>=<gpu01_info>' for 2-track AUTO blocks",
    )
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
    if args.track_remote and (args.init is not None or args.lint or args.boot):
        print("INVALID_TRACK_REMOTE: --track-remote is not allowed with --init, --lint, or --boot", file=sys.stderr)
        return 1

    if args.init is not None:
        try:
            slug = _validate_project_slug(args.init)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        gpu_val = args.gpu01_info if args.gpu01_info is not None else "N/A-local-only"
        if err := _validate_gpu01_cli(gpu_val):
            print(err, file=sys.stderr)
            return 1
        root = _resolve_init_project_dir(slug, args.project_dir, args.projects_root)
        already_init = _already_initialized(root)
        if already_init:
            dirty_err = _require_clean_worktree(root, None)
            if dirty_err or inspect_plan(root)["untracked_cards"]:
                print(dirty_err or "DIRTY_WORKTREE: Uncommitted changes outside 00_SESSION_HANDOFF.md.", file=sys.stderr)
                return 1
        try:
            init_coordinator_workspace(root, slug, gpu_val, init_git=not args.no_git, already_init=already_init)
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
        dirty_err = _require_clean_worktree(root, None if args.write_auto else plan["untracked_cards"], boot=args.boot)
        if dirty_err or (args.write_auto and plan["untracked_cards"]):
            print(dirty_err or "DIRTY_WORKTREE: Uncommitted changes outside 00_SESSION_HANDOFF.md.", file=sys.stderr)
            return 1
        anchor = _check_baseline_anchor(
            root.resolve(), baseline_tag=args.baseline_tag, run_smoke=not args.no_smoke, require_signed=args.require_signed,
        )

    if args.write_auto:
        resolved_gpu, t_map, err = _validate_remote_args_for_plan(plan, args.gpu01_info, args.track_remote)
        if err:
            print(err, file=sys.stderr)
            return 1
        try:
            mode = "STUCK" if anchor and not anchor["ok"] else args.mode
            anchor_sha = None
            if mode == "NORMAL" and anchor and anchor["status"] == "PASS" and anchor["probe"] == "pass":
                rc, anchor_sha = _git(root, "rev-parse", "--short", "HEAD")
                if rc != 0 or not re.fullmatch(r"[0-9a-f]{4,40}", anchor_sha):
                    raise ValueError("INVALID_HANDOFF_ANCHOR: cannot resolve the verified HEAD")
            write_auto_in_place(
                root, gpu01_info=resolved_gpu, mode=mode, max_lines=args.max_lines,
                anchor_sha=anchor_sha, track_remotes=t_map,
            )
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

    plan = inspect_plan(root)
    resolved_gpu, t_map, err = _validate_remote_args_for_plan(plan, args.gpu01_info, args.track_remote)
    if err:
        print(err, file=sys.stderr)
        return 1
    print(
        render_auto_block(
            root, gpu01_info=resolved_gpu, mode=args.mode, max_lines=args.max_lines, track_remotes=t_map
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
