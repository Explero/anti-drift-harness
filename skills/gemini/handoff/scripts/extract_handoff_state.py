#!/usr/bin/env python3
"""Hardened handoff state generator, --write-auto updater, --lint & zero-trust --boot verifier.

Incorporates all P0/P1 red-team fixes from Claude Opus 5.5 cross-model review (F1-F16).
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import re
import subprocess
import sys
from pathlib import Path

HARD_MAX_LINES = 50
FENCED_CODE_RE = re.compile(r"^[ \t]*```.*?^[ \t]*```[ \t]*$", flags=re.MULTILINE | re.DOTALL)
HEADER_RE = re.compile(
    r"^# HANDOFF · ([^·]+) · mode=(NORMAL|STUCK) · plan=v(\d+\.\d+)(?: · anchor=pass@(?P<anchor_sha>[0-9a-f]{4,40}))?（一次性接力棒，≤(?P<cap>\d+) 行）$"
)
RAW_PLAN_VER_RE = re.compile(r"^[ \t]*\W*plan_version\W*:.*$", flags=re.MULTILINE | re.IGNORECASE)
STRICT_PLAN_VER_RE = re.compile(r"^plan_version:[ \t]*v?(\d+\.\d+)[ \t]*$", flags=re.MULTILINE)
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
    r"|我觉得|可能是|大概|猜测|疑似|应该|估计|似乎|看起来|好像|也许|或许|推测|感觉)",
    flags=re.IGNORECASE,
)
PLACEHOLDER_TOKENS = frozenset({"none", "todo", "tbd", "null", "n/a", "na", "?", "-", "...", "无"})
EVIDENCE_ASSIGN_RE = re.compile(r"(?:^|\s)evidence=(.*)$", flags=re.IGNORECASE)
QUOTED_EV_RE = re.compile(r'^([\'"])(.+?)\1(?::L?\d+(?:-L?\d+)?)?(?:\s|$)', flags=re.IGNORECASE)
TEST_SPEC_CAPTURE_RE = re.compile(r"(?:(?<!\w)test|验证)[ \t]*[:：][ \t]*(\S+)", flags=re.IGNORECASE)
REMOTE_EVIDENCE_PREFIXES = ("remote:", "gpu01:", "cluster:", "run:", "commit:")
LINE_ANCHOR_RE = re.compile(r":L?\d+(?:-L?\d+)?$", flags=re.IGNORECASE)
WIN_ABS_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")
NONE_BULLET_RE = re.compile(r"^-[ \t]*(?:none|无)[.。!！ \t]*$", flags=re.IGNORECASE)
H2_HEADING_RE = re.compile(r"^[ ]{0,3}##[ \t]+([^\r\n]+?)(?:[ \t]+#+)?[ \t]*\r?$", flags=re.MULTILINE)
ANY_HEADING_OR_FENCE_RE = re.compile(r"^[ ]{0,3}(?:#{1,6}(?:[ \t]|$)|`{3,}|~{3,})", flags=re.MULTILINE)
SETEXT_UNDERLINE_RE = re.compile(r"^[=-]{2,}[ \t]*$")
NESTED_LIST_RE = re.compile(r"^(?:[-*+>](?:[ \t]|$)|\d+[.)](?:[ \t]|$))")
HTML_TAG_RE = re.compile(r"<[a-zA-Z!/]")
AUTO_OPEN_LINE = "<!-- AUTO extract_handoff_state.py — do not hand-edit -->"
AUTO_CLOSE_LINE = "<!-- /AUTO -->"
AUTO_MARKER_RE = re.compile(r"<!--\s*/?\s*AUTO\b", flags=re.IGNORECASE)
AUTO_BODY_PREFIXES = (
    "Plan: ",
    "Last-[x]: ",
    "Now:  - [ ] ",
    "| repo | branch | HEAD | dirty |",
    "|---|---|---|---|",
    "| local (",
    "| gpu01 | ",
)


def _validate_max_lines(max_lines: int) -> None:
    if max_lines < 1 or max_lines > HARD_MAX_LINES:
        raise ValueError(
            f"INVALID_MAX_LINES: --max-lines must be between 1 and {HARD_MAX_LINES} (got {max_lines})"
        )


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

    # Reject duplicated, pasted, or stray AUTO markers anywhere in the file.
    if len(AUTO_MARKER_RE.findall(text)) != 2:
        raise ValueError("CORRUPTED_AUTO_BLOCK: expected exactly one AUTO open marker and one close marker")

    close_indices = [
        idx for idx, ln in enumerate(raw_lines) if ln.rstrip("\r\n") == AUTO_CLOSE_LINE
    ]
    if close_indices != [expected_close_idx]:
        raise ValueError(
            f"CORRUPTED_AUTO_BLOCK: expected single exact <!-- /AUTO --> on line {expected_close_idx + 1}, "
            f"got lines {[i + 1 for i in close_indices]}"
        )
    close_idx = close_indices[0]

    # Validate exact 7-line AUTO schema so no displaced user bullet/heading can ever be swallowed.
    for offset, expected_prefix in enumerate(AUTO_BODY_PREFIXES):
        body_ln = raw_lines[2 + offset].rstrip("\r\n")
        if "<!--" in body_ln or "-->" in body_ln or not body_ln.startswith(expected_prefix):
            raise ValueError(
                f"CORRUPTED_AUTO_BLOCK: line {3 + offset} inside AUTO block violates schema "
                f"(expected prefix {expected_prefix!r}): {body_ln[:80]}"
            )

    close_end_char = sum(len(ln) for ln in raw_lines[:close_idx]) + len(AUTO_CLOSE_LINE)
    return raw_lines, close_idx, close_end_char


def _git(cwd: Path, *args: str) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "--no-replace-objects", *args],
            cwd=cwd,
            text=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except FileNotFoundError:
        return 127, ""
    return proc.returncode, proc.stdout.strip()


def inspect_plan(root: Path) -> dict:
    matches = sorted(
        p for p in root.iterdir() if p.is_file() and re.fullmatch(r"01_.*_master_plan\.md", p.name, re.IGNORECASE)
    )
    if not matches:
        return {
            "name": "none",
            "plan_version": None,
            "done": [],
            "active_open": [],
            "superseded": [],
            "computed_now": "NONE",
            "drift_errors": ["MISSING_PLAN: expected exactly one 01_*_Master_Plan.md"],
        }
    if len(matches) > 1:
        return {
            "name": "ambiguous",
            "plan_version": None,
            "done": [],
            "active_open": [],
            "superseded": [],
            "computed_now": "NONE",
            "drift_errors": [f"AMBIGUOUS_PLAN: multiple master plans found: {[p.name for p in matches]}"],
        }

    cand = matches[0]
    raw_text = cand.read_text(encoding="utf-8-sig", errors="replace")
    stripped = FENCED_CODE_RE.sub("", raw_text)

    drift_errors: list[str] = []
    raw_vers = RAW_PLAN_VER_RE.findall(stripped)
    strict_vers = STRICT_PLAN_VER_RE.findall(stripped)
    if len(raw_vers) != 1 or len(strict_vers) != 1:
        drift_errors.append(
            f"PLAN_VERSION_UNPARSEABLE: expected single 'plan_version: X.Y', found {raw_vers}"
        )
        plan_ver = None
    else:
        plan_ver = strict_vers[0]

    done: list[str] = []
    active_open: list[str] = []
    superseded: list[str] = []

    for state, body in STEP_LINE_RE.findall(stripped):
        clean = body.strip()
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

        if (
            plan_ver
            and step_ver
            and step_ver != plan_ver
            and "model" in deps_tokens
            and carry_ver != plan_ver
        ):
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

    status_done = bool(re.search(r"^status:[ \t]*DONE[ \t]*$", stripped, flags=re.MULTILINE))
    if plan_ver and not active_open and not status_done:
        drift_errors.append(
            f"PLAN_CHECKLIST_DRIFT: plan_version is v{plan_ver}, but zero active open steps exist in {cand.name}!"
        )

    return {
        "name": cand.name,
        "plan_version": plan_ver,
        "done": done,
        "active_open": active_open,
        "superseded": superseded,
        "computed_now": active_open[0] if active_open else ("DONE" if status_done else "NONE"),
        "drift_errors": drift_errors,
    }


def _build_auto_lines(
    root: Path, gpu01_info: str, mode: str, max_lines: int = 50, timestamp: str | None = None,
    *, anchor_sha: str | None = None, local_head: str | None = None,
) -> list[str]:
    now_str = timestamp or dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    agents_path = root / "AGENTS.md"
    agents_sha = (
        hashlib.sha256(agents_path.read_bytes()).hexdigest()[:7]
        if agents_path.is_file()
        else "missing"
    )
    plan = inspect_plan(root)
    plan_ver_disp = plan["plan_version"] or "INVALID"
    rc, inside = _git(root, "rev-parse", "--is-inside-work-tree")
    if rc == 0 and inside == "true":
        _, branch = _git(root, "branch", "--show-current")
        _, head = _git(root, "rev-parse", "--short", "HEAD")
        head = local_head or head
        _, dirty = _git(root, "status", "--porcelain", "--", ".", ":!00_SESSION_HANDOFF.md")
        _, wt_raw = _git(root, "worktree", "list", "--porcelain")
        wt_count = sum(1 for ln in wt_raw.splitlines() if ln.startswith("worktree "))
        branch_disp = f"{branch or 'HEAD'} ({wt_count} worktrees)" if wt_count > 1 else (branch or "HEAD")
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
    return [
        f"# HANDOFF · {now_str} · mode={mode.upper()} · plan=v{plan_ver_disp}{anchor_suffix}（一次性接力棒，≤{max_lines} 行）",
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
                errors.append(
                    f"NESTED_LIST_FORBIDDEN_IN_{sec_tag}: nested list items are forbidden: {stripped}"
                )
                continue
            if NONE_BULLET_RE.fullmatch(bullets[-1][0]):
                errors.append(
                    f"MIXED_NONE_BULLET: {section_name} cannot append continuation lines to '- 无': {stripped}"
                )
            else:
                bullets[-1].append(stripped)
        else:
            errors.append(
                f"INVALID_LINE_IN_{sec_tag}: only '- ' bullets allowed, got: {stripped}"
            )
    if not bullets:
        errors.append(f"EMPTY_SECTION_{sec_tag}: write '- 无' if empty")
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
        rest_stripped = LINE_ANCHOR_RE.sub("", rest.strip()).strip().strip("\"'")
        rest_base = LINE_ANCHOR_RE.sub("", rest_stripped).strip()
        rest_norm = rest_base.strip(".,;:!?。；，！？\"'`()[]<>-—…").lower()
        if not rest_base or rest_base.startswith(":") or not rest_norm or rest_norm in PLACEHOLDER_TOKENS:
            errors.append(
                f"INVALID_REMOTE_EVIDENCE: empty or placeholder target after '{prefix}:': {joined}"
            )
        return

    first_norm = first_tok.strip(".,;:!?。；，！？\"'`()[]<>-—…").lower()
    if not first_norm or first_norm in PLACEHOLDER_TOKENS:
        errors.append(f"UNVERIFIED_CLAIM: placeholder 'evidence={first_tok}' is forbidden: {joined}")
        return

    ev_target = LINE_ANCHOR_RE.sub("", raw_ev).strip()
    ev_norm = ev_target.strip(".,;:!?。；，！？\"'`()[]<>-—…").lower()
    if not ev_target or not ev_norm or ev_norm in PLACEHOLDER_TOKENS:
        errors.append(f"UNVERIFIED_CLAIM: empty local 'evidence=' target: {joined}")
        return

    cand_path = (
        Path(ev_target)
        if (WIN_ABS_PATH_RE.match(ev_target) or Path(ev_target).is_absolute())
        else (root / ev_target)
    )
    if not cand_path.is_file():
        errors.append(
            f"MISSING_LOCAL_EVIDENCE: '{ev_target}' is not an existing local file (prefix remote paths with 'remote:' or 'gpu01:'): {joined}"
        )


def _has_valid_test_spec(bullet: str) -> bool:
    for m in TEST_SPEC_CAPTURE_RE.finditer(bullet):
        tok = m.group(1).strip(".,;:!?。；，！？\"'`()[]<>-—…")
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
) -> tuple[int, list[str], str]:
    try:
        _validate_max_lines(max_lines)
    except ValueError as exc:
        return 1, [str(exc)], ""

    root = project_dir.resolve()
    plan = inspect_plan(root)
    errors: list[str] = list(plan["drift_errors"])
    probe_failed = bool(anchor and not anchor["ok"] and anchor["status"] == "BASELINE_PROBE_FAILED")
    if anchor and not anchor["ok"] and not probe_failed:
        errors.append(anchor["error"])

    path = root / "00_SESSION_HANDOFF.md"
    if not path.is_file():
        return 1, [*errors, "MISSING_HANDOFF: 00_SESSION_HANDOFF.md does not exist"], ""

    text = path.read_bytes().decode("utf-8-sig", errors="replace")
    lines = text.splitlines()
    if len(lines) > max_lines:
        errors.append(f"TOO_LONG: {len(lines)} lines > cap {max_lines} (overwrite, never append!)")

    hdr_m = HEADER_RE.match(lines[0]) if lines else None
    if not hdr_m:
        errors.append("BAD_HEADER: line 1 must match script-generated '# HANDOFF · ...' header")
        return 1, errors, ""
    ts_str, mode_str, hdr_plan_ver, hdr_cap_str = (
        hdr_m.group(1).strip(),
        hdr_m.group(2),
        hdr_m.group(3),
        hdr_m.group("cap"),
    )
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

    # Full line-by-line live recomputation check (F1: catches stale HEAD, AGENTS.md edits, Now hijacks & hand-edits!)
    expected_auto_lines = _build_auto_lines(
        root, gpu01_info=gpu01_cell, mode=mode_str, max_lines=max_lines, timestamp=ts_str, anchor_sha=anchor_sha,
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

    # Parse exact H2 sections after <!-- /AUTO -->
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

    # 1. Claims: strict bullets, <=4, no opinion words, valid evidence=
    claim_bullets = _parse_bullets_strict("Claims", sections["Claims"], errors)
    if len(claim_bullets) > 4:
        errors.append(f"CLAIMS_BLOAT: {len(claim_bullets)} bullets > 4")
    if len(claim_bullets) > 1 and any(NONE_BULLET_RE.fullmatch(" ".join(b)) for b in claim_bullets):
        errors.append("MIXED_NONE_BULLET: Claims cannot mix '- 无' with substantive bullets")
    for b_lines in claim_bullets:
        b = " ".join(b_lines)
        if NONE_BULLET_RE.fullmatch(b):
            continue
        if OPINION_WORDS_RE.search(b):
            errors.append(f"POISONED_BATON_OPINION_IN_CLAIMS: move speculation into Hypotheses: {b}")
        _validate_claim_evidence(b_lines, root, errors)

    # 2. Hypotheses: strict bullets, <=3, valid Test:/验证:
    hyp_bullets = _parse_bullets_strict("Hypotheses", sections["Hypotheses"], errors)
    if len(hyp_bullets) > 3:
        errors.append(f"HYPOTHESES_BLOAT: {len(hyp_bullets)} bullets > 3")
    if len(hyp_bullets) > 1 and any(NONE_BULLET_RE.fullmatch(" ".join(b)) for b in hyp_bullets):
        errors.append("MIXED_NONE_BULLET: Hypotheses cannot mix '- 无' with substantive bullets")
    for b_lines in hyp_bullets:
        b = " ".join(b_lines)
        if NONE_BULLET_RE.fullmatch(b):
            continue
        if not _has_valid_test_spec(b):
            errors.append(f"UNTESTABLE_HYPOTHESIS: must state non-empty 'Test: <exp>' or '验证: <exp>': {b}")

    # 3. Ask PI: strict bullets; in STUCK mode, MUST NOT be 'none/无'!
    ask_bullets = _parse_bullets_strict("Ask PI", sections["Ask PI"], errors)
    if len(ask_bullets) > 1 and any(NONE_BULLET_RE.fullmatch(" ".join(b)) for b in ask_bullets):
        errors.append("MIXED_NONE_BULLET: Ask PI cannot mix '- 无' with substantive bullets")
    has_question = any(
        not NONE_BULLET_RE.fullmatch(item) and item[1:].strip().casefold() not in PLACEHOLDER_TOKENS
        for item in (" ".join(bullet) for bullet in ask_bullets)
    )
    if mode_str == "STUCK" and not has_question:
        errors.append("STUCK_WITHOUT_QUESTION: mode=STUCK requires an explicit question in '## Ask PI'")
        if probe_failed:
            errors.append(anchor["error"])

    return (1 if errors else 0), errors, gpu01_cell


def write_auto_in_place(
    project_dir: Path, gpu01_info: str, mode: str, max_lines: int = 50, *, anchor_sha: str | None = None,
) -> None:
    _validate_max_lines(max_lines)
    root = project_dir.resolve()
    plan = inspect_plan(root)
    if plan["plan_version"] is None:
        raise ValueError(
            "INVALID_PLAN_VERSION: cannot write AUTO block while master plan has unparseable or missing plan_version"
        )
    path = root / "00_SESSION_HANDOFF.md"
    auto_lines = _build_auto_lines(
        root, gpu01_info=gpu01_info, mode=mode, max_lines=max_lines, anchor_sha=anchor_sha, local_head=anchor_sha,
    )
    if path.is_file():
        raw_bytes = path.read_bytes()
        has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
        body_bytes = raw_bytes[3:] if has_bom else raw_bytes
        close_marker_bytes = AUTO_CLOSE_LINE.encode("utf-8")
        head_bytes, sep, tail_bytes = body_bytes.partition(close_marker_bytes)
        if not sep:
            raise ValueError("CORRUPTED_AUTO_BLOCK: missing exact <!-- /AUTO --> marker")
        if tail_bytes and not tail_bytes.startswith((b"\n", b"\r\n")):
            raise ValueError("CORRUPTED_AUTO_BLOCK: trailing characters on <!-- /AUTO --> line")
        try:
            head_text = (head_bytes + sep).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"CORRUPTED_AUTO_BLOCK: non-UTF-8 bytes inside AUTO block: {exc}") from exc
        if AUTO_MARKER_RE.search(tail_bytes.decode("utf-8", errors="replace")):
            raise ValueError("CORRUPTED_AUTO_BLOCK: unexpected extra AUTO marker after closing marker")
        _locate_strict_auto_span(head_text)
        eol = "\r\n" if b"\r\n" in body_bytes else "\n"
        new_header_and_auto = eol.join(auto_lines).encode("utf-8")
        out_bytes = (b"\xef\xbb\xbf" if has_bom else b"") + new_header_and_auto + tail_bytes
        path.write_bytes(out_bytes)
        return
    new_header_and_auto = "\n".join(auto_lines)
    path.write_bytes(
        f"{new_header_and_auto}\n\n## Claims\n- 无\n\n## Hypotheses\n- 无\n\n## Ask PI\n- 无\n".encode()
    )


def init_coordinator_workspace(project_dir: Path, project_name: str, gpu01_info: str) -> None:
    root = project_dir.resolve()
    root.mkdir(parents=True, exist_ok=True)
    agents_file = root / "AGENTS.md"
    if not agents_file.exists():
        wt_rule = (
            "- **写审物理分离与隔离开发**：严禁同会话自审；写代码仅在非 `main` 的 `git worktree` 进行，严禁改 `locked/**` 或已锁定 `contract.json`。\n"
            if gpu01_info == "N/A-local-only"
            else "- **写审物理分离与三看硬查物**：严禁同会话自审；Codex 仅在 `gpu01` 非 `main` `git worktree` 开发，严禁改 `locked/**`。\n"
        )
        agents_file.write_text(
            f"# AGENTS.md — {project_name} 三模型协同、写审分离与防伪红线\n\n"
            + wt_rule
            + "- **零静默兜底与合法 `BLOCKED.json`**：关键条件与真值严禁默认填充或跨方法拷贝；缺数交 `BLOCKED.json` 停手。\n"
            + "- **金丝雀与熔断**：严格走 `N=1 -> N=4 -> N=32 -> 批量`，单次 ≤40 步/25 分钟，禁 `sleep` 轮询。\n",
            encoding="utf-8",
        )
    plan_file = root / f"01_{project_name}_Master_Plan.md"
    if not any(re.fullmatch(r"01_.*_master_plan\.md", p.name, re.IGNORECASE) for p in root.iterdir() if p.is_file()):
        if gpu01_info == "N/A-local-only":
            steps_block = (
                "- [ ] S1 @v1.0 deps=data 跑通最糙端到端 Walking Skeleton 并固化 contract.json 目标\n"
                "- [ ] S2 @v1.0 deps=model 实现核心模块与 DoD-1/DoD-2 正反回归测试\n"
                "- [ ] S3 @v1.0 deps=model 通过独立只读双段审稿并收口发布\n"
            )
        else:
            steps_block = (
                "- [ ] S1 @v1.0 deps=data 清洗数据、生成 DATASET_CARD 并完成 expkit freeze\n"
                "- [ ] S2 @v1.0 deps=model 跑通 20 行便宜基线 Floor 与 32 样本过拟合快检\n"
                "- [ ] S3 @v1.0 deps=model 跑 Tuned Baseline (≥3 Seeds) 与验证集化学错例切片表\n"
            )
        plan_file.write_text(
            f"---\ntitle: {project_name} 研究立项与执行总纲\nproject_code: {project_name.lower()}\n"
            "plan_version: 1.0\n---\n\n"
            f"# {project_name} 主方案 (v1.0)\n\n"
            "## 一、核心假设与评测锁定口径\n- 待拍板填入。\n\n"
            "## 二、执行步骤清单（里程碑完成后提交）\n"
            + steps_block,
            encoding="utf-8",
        )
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
                spec.loader.exec_module(mod)
                return mod
    return None


def _check_baseline_anchor(
    root: Path, baseline_tag: str | None, run_smoke: bool, require_signed: bool = False
) -> dict | None:
    rc_in, inside = _git(root, "rev-parse", "--is-inside-work-tree")
    in_git = rc_in == 0 and inside == "true"
    if not in_git:
        if baseline_tag or require_signed:
            return {
                "ok": False,
                "status": "BASELINE_TAG_MISSING",
                "error": f"BASELINE_TAG_MISSING: {root} is not a git repository",
            }
        return None
    mod = _load_baseline_anchor()
    if mod is None:
        rc_t, out_t = _git(root, "for-each-ref", "--format=%(refname)", "refs/tags/baseline")
        rc_s, out_s = _git(root, "config", "--bool", "baseline.requireSigned")
        has_tags_or_err = rc_t != 0 or bool(out_t.strip()) or (rc_s == 0 and out_s == "true")
        if baseline_tag or require_signed or has_tags_or_err or (root / "contract.json").exists():
            return {
                "ok": False,
                "status": "BASELINE_VERIFIER_MISSING",
                "error": (
                    "BASELINE_VERIFIER_MISSING: baseline_anchor.py not found next to extract_handoff_state.py "
                    "or under ~/.gemini/config/hooks/; refusing to silently skip baseline verification."
                ),
            }
        return None
    return mod.verify_baseline_anchor(root, tag=baseline_tag, run_smoke=run_smoke, require_signed=require_signed)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-dir", default=".", help="Coordinator project folder")
    parser.add_argument(
        "--gpu01-info",
        default="N/A-local-only",
        help="Format: '<branch>@<sha> dirty=yes|no [jobs=...]' or 'N/A-local-only'",
    )
    parser.add_argument("--mode", choices=["NORMAL", "STUCK"], default="NORMAL")
    parser.add_argument("--max-lines", type=int, default=50)
    parser.add_argument("--baseline-tag", default=None, help="Explicit baseline/* Git tag to anchor against")
    parser.add_argument("--no-smoke", action="store_true", help="Skip baseline smoke_cmd execution")
    parser.add_argument("--require-signed", action="store_true", help="Require git verify-tag signature check")
    parser.add_argument("--init", metavar="PROJECT_NAME", help="Scaffold standard 3-file coordinator folder")
    parser.add_argument("--write-auto", action="store_true", help="Refresh ONLY <!-- AUTO --> block in place")
    parser.add_argument("--lint", action="store_true", help="Outgoing pre-handoff anti-poisoning & plan-sync check")
    parser.add_argument("--boot", action="store_true", help="Incoming zero-trust cold-boot verification")
    args = parser.parse_args()
    root = Path(args.project_dir)

    try:
        _validate_max_lines(args.max_lines)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if args.init:
        init_coordinator_workspace(root, args.init, gpu01_info=args.gpu01_info)
        rc, errors, _ = lint_or_boot(root, max_lines=args.max_lines)
        if errors:
            for err in errors:
                print(err, file=sys.stderr)
            return rc
        print(f"INIT_OK: scaffolded {root} (AGENTS.md + 01_{args.init}_Master_Plan.md + 00_SESSION_HANDOFF.md)")
        return 0

    anchor = None
    if args.write_auto or args.lint or args.boot:
        if _git(root, "rev-parse", "--is-inside-work-tree") == (0, "true"):
            rc, dirty = _git(root, "status", "--porcelain", "--untracked-files=all", "--", ".", ":!00_SESSION_HANDOFF.md")
            if rc or dirty:
                message = (
                    "DIRTY_WORKTREE: Git could not check worktree status."
                    if rc else "DIRTY_WORKTREE: Uncommitted changes outside 00_SESSION_HANDOFF.md."
                )
                if args.boot:
                    message += " STOP and report to the user; NEVER stash, reset, or commit changes you did not make."
                print(message, file=sys.stderr)
                return 1
        anchor = _check_baseline_anchor(
            root.resolve(), baseline_tag=args.baseline_tag, run_smoke=not args.no_smoke,
            require_signed=args.require_signed,
        )

    if args.write_auto:
        if not GPU01_INFO_RE.fullmatch(args.gpu01_info):
            print(
                f"INVALID_GPU01_INFO: '{args.gpu01_info}' must match '<branch>@<sha> dirty=yes|no [jobs=...]' or 'N/A-local-only'",
                file=sys.stderr,
            )
            return 1
        try:
            mode = "STUCK" if anchor and not anchor["ok"] else args.mode
            anchor_sha = None
            if mode == "NORMAL" and anchor and anchor["status"] == "PASS" and anchor["probe"] == "pass":
                rc, anchor_sha = _git(root, "rev-parse", "--short", "HEAD")
                if rc != 0 or not re.fullmatch(r"[0-9a-f]{4,40}", anchor_sha):
                    raise ValueError("INVALID_HANDOFF_ANCHOR: cannot resolve the verified HEAD")
            write_auto_in_place(
                root, gpu01_info=args.gpu01_info, mode=mode, max_lines=args.max_lines, anchor_sha=anchor_sha,
            )
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print("WRITE_AUTO_OK")
        return 0

    if args.lint or args.boot:
        rc, errors, gpu01_cell = lint_or_boot(root, max_lines=args.max_lines, anchor=anchor, no_smoke=args.no_smoke)
        plan = inspect_plan(root)
        if errors:
            for err in errors:
                print(err, file=sys.stderr)
            return rc
        tag = "COLD_BOOT_VERIFIED" if args.boot else "HANDOFF_LINT_OK"
        print(
            f"{tag}: plan=v{plan['plan_version']} | computed_next='{plan['computed_now']}' | gpu01_expect='{gpu01_cell}'"
        )
        if anchor and anchor.get("anchor_line"):
            print(anchor["anchor_line"])
        if anchor and anchor.get("effort_warning"):
            print(anchor["effort_warning"])
        if args.boot and anchor and anchor.get("status") == "PASS":
            if anchor.get("core_e2e_goal") is not None:
                print(f"CORE_E2E_GOAL ({anchor['tag']}): {anchor['core_e2e_goal']}")
            redlines = anchor.get("domain_redlines")
            if redlines is not None:
                disp = "; ".join(str(x) for x in redlines) if isinstance(redlines, list) else str(redlines)
                print(f"DOMAIN_REDLINES ({anchor['tag']}): {disp}")
        return 0

    if not GPU01_INFO_RE.fullmatch(args.gpu01_info):
        print(
            f"INVALID_GPU01_INFO: '{args.gpu01_info}' must match '<branch>@<sha> dirty=yes|no [jobs=...]' or 'N/A-local-only'",
            file=sys.stderr,
        )
        return 1
    print(render_auto_block(root, gpu01_info=args.gpu01_info, mode=args.mode, max_lines=args.max_lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
