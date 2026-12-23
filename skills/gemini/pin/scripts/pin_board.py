#!/usr/bin/env python3
"""Deterministic 1-page Idea/Concept State Board manager & anti-bloat linter for /pin.

Enforces human-gated, overwrite-not-append 3-section Markdown boards (<=45 lines, <=2400 chars)
using explicit `if not ...: raise ValueError(...)` checks (immune to `python -O`).
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
import unicodedata
from pathlib import Path

DEFAULT_IDEAS_DIR = (
    Path(os.environ["PIN_BOARD_DIR"]).expanduser()
    if os.environ.get("PIN_BOARD_DIR")
    else (Path.cwd() / "ideas")
)
HARD_MAX_LINES = 45
MIN_ALLOWED_MAX_LINES = 12
HARD_MAX_CHARS = 2400
MAX_BULLET_CHARS = 180
MAX_FRONTMATTER_VAL_CHARS = 120

EXPECTED_SECTIONS: tuple[tuple[str, int], ...] = (
    ("✅ 核心共识与灵感", 7),
    ("❌ 已排除的弯路", 7),
    ("❓ 待想通的卡点", 5),
)
ALLOWED_FRONTMATTER_KEYS = frozenset({"title", "kind", "updated", "tags"})
WIN_RESERVED_STEMS = frozenset(
    {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
)
EXTRA_BLANK_CODEPOINTS = frozenset(
    {"\u2800", "\u3164", "\u115f", "\u1160", "\uffa0", "\u00ad", "\u034f", "\u180e"}
)
INVISIBLE_CATEGORIES = frozenset({"Cf", "Cc", "Cs", "Zl", "Zp", "Zs", "Mn", "Me"})

TOPIC_SLUG_RE = re.compile(
    r"^[A-Za-z0-9\u4e00-\u9fff](?:[A-Za-z0-9_\u4e00-\u9fff.-]{0,62}[A-Za-z0-9_\u4e00-\u9fff-])?$"
)
H1_RE = re.compile(r"^# 📌[ \t]+(\S[^\r\n]*)$")
H2_RE = re.compile(r"^[ ]{0,3}##[ \t]+([^\r\n]+?)(?:[ \t]+#+)?[ \t]*$")
ANY_HEADING_RE = re.compile(r"^[ ]{0,3}#{1,6}(?:[ \t]|$)")
CODE_FENCE_OR_DATAVIEW_RE = re.compile(r"`{3,}|~{3,}|`\$?=")
MARKDOWN_OR_OBSIDIAN_EMBED_RE = re.compile(r"!\[")
SETEXT_RE = re.compile(r"^[=-]{2,}[ \t]*$")
NESTED_LIST_RE = re.compile(r"^(?:[-*+>](?:[ \t]|$)|\d+[.)](?:[ \t]|$))")
HTML_BLOCK_OR_COMMENT_RE = re.compile(
    r"<!--|</[a-zA-Z]|<[a-zA-Z][a-zA-Z0-9-]*[\t ]+[^>\n]*>|"
    r"<(?:ul|ol|li|dl|dt|dd|pre|code|h[1-6]|blockquote|p|br|hr|div|span|table|thead|tbody|tr|td|th|"
    r"details|summary|script|style|iframe|object|embed|svg|img|video|audio|a|form|input|button|"
    r"textarea|select|section|article|header|footer|nav|main|aside)\b",
    flags=re.IGNORECASE,
)
NONE_BULLET_RE = re.compile(r"^-[ \t]*(?:none|无)[.。!！ \t]*$", flags=re.IGNORECASE)
REASON_RE = re.compile(r"(?:原因|reason)[ \t]*[:：][ \t]*(\S.*)$", flags=re.IGNORECASE)
PLACEHOLDER_WORDS = frozenset(
    {"todo", "tbd", "fixme", "null", "na", "none", "待补充", "待填写", "待填", "待定", "暂无", "略", "未知"}
)
CJK_PLACEHOLDER_SUBSTR_RE = re.compile(r"(?:待补充|待填写|待填|待定|此处略|占位)")
ASCII_PLACEHOLDER_WORD_RE = re.compile(r"\b(?:todo|tbd|fixme)\b", flags=re.IGNORECASE)


def _strip_format_chars(text: str) -> str:
    return "".join(
        ch
        for ch in text
        if ch not in EXTRA_BLANK_CODEPOINTS and unicodedata.category(ch) not in {"Cf", "Mn", "Me"}
    )


def _visible_text(text: str) -> str:
    return "".join(
        ch
        for ch in text
        if not ch.isspace()
        and ch not in EXTRA_BLANK_CODEPOINTS
        and unicodedata.category(ch) not in INVISIBLE_CATEGORIES
    )


def _substantive_text(text: str) -> str:
    norm = unicodedata.normalize("NFKC", _visible_text(text))
    return "".join(ch for ch in norm if unicodedata.category(ch)[0] in {"L", "N"})


def _is_reserved_win_stem(name_or_stem: str) -> bool:
    base = name_or_stem.split(".", 1)[0]
    norm = unicodedata.normalize("NFKC", base).strip().upper()
    return norm in WIN_RESERVED_STEMS


def _is_empty_or_bare_placeholder(raw: str) -> bool:
    sub = _substantive_text(raw).lower()
    return not sub or sub in PLACEHOLDER_WORDS


def _is_invalid_reason(raw: str) -> bool:
    sub = _substantive_text(raw).lower()
    if len(sub) < 2 or sub in PLACEHOLDER_WORDS:
        return True
    compact_vis = unicodedata.normalize("NFKC", _visible_text(raw))
    if CJK_PLACEHOLDER_SUBSTR_RE.search(compact_vis):
        return True
    cleaned_ascii = unicodedata.normalize("NFKC", _strip_format_chars(raw))
    return bool(ASCII_PLACEHOLDER_WORD_RE.search(cleaned_ascii))


def validate_topic_slug(topic: str) -> str:
    cleaned = topic.strip()
    if cleaned.lower().endswith(".md"):
        cleaned = cleaned[:-3]
    if (
        not cleaned
        or ".." in cleaned
        or "/" in cleaned
        or "\\" in cleaned
        or ":" in cleaned
        or cleaned.endswith(".")
        or _is_reserved_win_stem(cleaned)
        or not TOPIC_SLUG_RE.match(cleaned)
    ):
        raise ValueError(
            f"INVALID_TOPIC_SLUG: topic {topic!r} must be a safe non-reserved filename slug without trailing dot or path separators"
        )
    return cleaned


def resolve_board_path(file_arg: str | None, topic_arg: str | None, dir_arg: str | None) -> Path:
    if file_arg and topic_arg:
        raise ValueError("AMBIGUOUS_TARGET: specify either --file or --topic, not both")
    if file_arg:
        raw_p = Path(file_arg).expanduser()
        if raw_p.suffix.lower() != ".md":
            raise ValueError(f"INVALID_FILE_EXTENSION: board file must end with .md (got {raw_p.name!r})")
        if _is_reserved_win_stem(raw_p.stem):
            raise ValueError(f"INVALID_TOPIC_SLUG: reserved Windows filename {raw_p.name!r}")
        return raw_p.resolve()
    if not topic_arg:
        raise ValueError("MISSING_TARGET: provide --file <path.md> or --topic <slug>")
    base_dir = Path(dir_arg).expanduser().resolve() if dir_arg else DEFAULT_IDEAS_DIR
    slug = validate_topic_slug(topic_arg)
    return base_dir / f"{slug}.md"


def render_template(title: str, today: str | None = None) -> str:
    clean_title = title.strip()
    if not _substantive_text(clean_title) or "\n" in clean_title or "\r" in clean_title:
        raise ValueError("INVALID_TITLE: --title must be a non-empty single-line string")
    date_str = today or dt.date.today().isoformat()
    return (
        f"---\n"
        f"title: {clean_title}\n"
        f"kind: idea_board\n"
        f"updated: {date_str}\n"
        f"---\n\n"
        f"# 📌 {clean_title}\n\n"
        f"## ✅ 核心共识与灵感\n"
        f"- 无\n\n"
        f"## ❌ 已排除的弯路\n"
        f"- 无\n\n"
        f"## ❓ 待想通的卡点\n"
        f"- 无\n"
    )


def init_board(path: Path, title: str, force: bool = False) -> Path:
    if path.exists() and not force:
        raise ValueError(
            f"BOARD_ALREADY_EXISTS: {path} already exists; edit it in place instead of overwriting"
        )
    content = render_template(title)
    lint_board_text(content)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _parse_frontmatter(lines: list[str]) -> tuple[dict[str, str], int]:
    if not lines or lines[0].strip() != "---":
        raise ValueError("INVALID_FRONTMATTER: line 1 must be exact YAML opening '---'")
    close_idx = -1
    for idx in range(1, min(len(lines), 10)):
        if lines[idx].strip() == "---":
            close_idx = idx
            break
    if close_idx == -1:
        raise ValueError("INVALID_FRONTMATTER: missing closing '---' within first 10 lines")
    meta: dict[str, str] = {}
    for raw in lines[1:close_idx]:
        if ":" not in raw:
            raise ValueError(f"INVALID_FRONTMATTER: malformed line {raw!r}")
        key, val = raw.split(":", 1)
        k = key.strip()
        v = val.strip()
        if not k or not _substantive_text(v):
            raise ValueError(f"INVALID_FRONTMATTER: empty key or value in {raw!r}")
        if k not in ALLOWED_FRONTMATTER_KEYS:
            raise ValueError(
                f"INVALID_FRONTMATTER: key {k!r} not in allowed keys {sorted(ALLOWED_FRONTMATTER_KEYS)}"
            )
        if k in meta:
            raise ValueError(f"INVALID_FRONTMATTER: duplicate frontmatter key {k!r}")
        if len(v) > MAX_FRONTMATTER_VAL_CHARS:
            raise ValueError(
                f"INVALID_FRONTMATTER: frontmatter value for {k!r} exceeds {MAX_FRONTMATTER_VAL_CHARS} chars"
            )
        meta[k] = v
    if meta.get("kind") != "idea_board":
        raise ValueError("INVALID_FRONTMATTER: frontmatter must contain exact 'kind: idea_board'")
    if not _substantive_text(meta.get("title", "")):
        raise ValueError("INVALID_FRONTMATTER: frontmatter must contain non-empty 'title'")
    updated_val = meta.get("updated", "")
    try:
        dt.date.fromisoformat(updated_val)
    except ValueError as exc:
        raise ValueError(
            f"INVALID_FRONTMATTER: 'updated' must be YYYY-MM-DD ISO date (got {updated_val!r})"
        ) from exc
    return meta, close_idx + 1


def lint_board_text(text: str, max_lines: int = HARD_MAX_LINES) -> dict[str, int | str]:
    if max_lines < MIN_ALLOWED_MAX_LINES or max_lines > HARD_MAX_LINES:
        raise ValueError(
            f"INVALID_MAX_LINES: --max-lines must be between {MIN_ALLOWED_MAX_LINES} and {HARD_MAX_LINES} "
            f"(got {max_lines})"
        )
    text = text.removeprefix("\ufeff")
    if not _substantive_text(text):
        raise ValueError("EMPTY_BOARD: board file is empty")
    if len(text) > HARD_MAX_CHARS:
        raise ValueError(
            f"BOARD_CHARS_EXCEEDED: {len(text)} chars > {HARD_MAX_CHARS}; "
            "rewrite/merge superseded items instead of appending"
        )
    if HTML_BLOCK_OR_COMMENT_RE.search(text):
        raise ValueError("FORBIDDEN_HTML: HTML comments and HTML tags are forbidden in idea boards")
    if MARKDOWN_OR_OBSIDIAN_EMBED_RE.search(text):
        raise ValueError("FORBIDDEN_EMBED: '![...]' / '![[...]]' embeds are forbidden; use '[[...]]' link instead")

    lines = [ln.rstrip("\r") for ln in text.splitlines()]
    if len(lines) > max_lines:
        raise ValueError(
            f"BOARD_TOO_LONG: {len(lines)} lines > {max_lines}; "
            "merge or move outdated items to dead-ends instead of appending"
        )

    meta, idx = _parse_frontmatter(lines)

    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    if idx >= len(lines):
        raise ValueError("MISSING_H1_HEADER: missing '# 📌 <标题>' header after frontmatter")
    h1_match = H1_RE.match(lines[idx])
    if not h1_match or not _substantive_text(h1_match.group(1)):
        raise ValueError(
            f"MISSING_H1_HEADER: expected '# 📌 <标题>' after frontmatter, got {lines[idx]!r}"
        )
    if CODE_FENCE_OR_DATAVIEW_RE.search(lines[idx]):
        raise ValueError("FORBIDDEN_CODE_DUMP: code fence or Dataview execution is forbidden in board header")
    idx += 1

    for ln_no, raw_ln in enumerate(lines[idx:], start=idx + 1):
        if CODE_FENCE_OR_DATAVIEW_RE.search(raw_ln):
            raise ValueError(
                f"FORBIDDEN_CODE_DUMP: code fence or executable Dataview query at line {ln_no} is forbidden"
            )

    h2_positions: list[tuple[int, str]] = []
    for pos in range(idx, len(lines)):
        m = H2_RE.match(lines[pos])
        if m:
            if "###" in lines[pos]:
                raise ValueError(f"BAD_SECTIONS: malformed heading {lines[pos]!r}")
            h2_positions.append((pos, m.group(1).strip()))
        elif ANY_HEADING_RE.match(lines[pos]):
            raise ValueError(
                f"FORBIDDEN_SUBHEADING: unexpected heading at line {pos + 1}: {lines[pos]!r}"
            )

    expected_names = [name for name, _ in EXPECTED_SECTIONS]
    actual_names = [name for _, name in h2_positions]
    if actual_names != expected_names:
        raise ValueError(
            f"BAD_SECTIONS: expected exact H2 sections {expected_names}, got {actual_names}"
        )

    first_h2_pos = h2_positions[0][0]
    for pre_ln in lines[idx:first_h2_pos]:
        if pre_ln.strip() or _visible_text(pre_ln):
            raise ValueError(
                f"UNEXPECTED_TEXT_BEFORE_SECTIONS: stray text {pre_ln!r} before first H2 section"
            )

    bullet_counts: dict[str, int] = {}
    for sec_i, (sec_pos, sec_name) in enumerate(h2_positions):
        sec_end = h2_positions[sec_i + 1][0] if sec_i + 1 < len(h2_positions) else len(lines)
        max_cap = EXPECTED_SECTIONS[sec_i][1]
        body_lines = lines[sec_pos + 1 : sec_end]

        bullets: list[str] = []
        has_none = False
        can_continue_current_bullet = False

        for rel_i, raw in enumerate(body_lines, start=sec_pos + 2):
            if not _visible_text(raw):
                if any(not ch.isspace() for ch in raw):
                    raise ValueError(f"PLACEHOLDER_FORBIDDEN: invisible-only line at line {rel_i}")
                can_continue_current_bullet = False
                continue
            if SETEXT_RE.match(raw.strip()):
                raise ValueError(f"INVALID_SECTION_LINE: setext underline forbidden at line {rel_i}")
            if raw.startswith("- ") or NONE_BULLET_RE.match(raw):
                if NONE_BULLET_RE.match(raw):
                    has_none = True
                    bullets.append("无")
                    can_continue_current_bullet = False
                    continue
                item_text = raw[2:].strip()
                if _is_empty_or_bare_placeholder(item_text):
                    raise ValueError(
                        f"PLACEHOLDER_FORBIDDEN: empty or placeholder bullet at line {rel_i}: {raw!r}"
                    )
                bullets.append(item_text)
                can_continue_current_bullet = True
            elif raw.startswith("  ") and not raw.startswith("    ") and bullets and not has_none:
                cont = raw.strip()
                if NESTED_LIST_RE.match(cont) or SETEXT_RE.match(cont):
                    raise ValueError(
                        f"NESTED_LIST_FORBIDDEN: nested list or quote at line {rel_i} is forbidden"
                    )
                if not can_continue_current_bullet:
                    raise ValueError(
                        f"MULTI_LINE_PARAGRAPH_FORBIDDEN: bullet continuation at line {rel_i} "
                        "exceeds 1 adjacent continuation line"
                    )
                if _is_empty_or_bare_placeholder(cont):
                    raise ValueError(
                        f"PLACEHOLDER_FORBIDDEN: placeholder continuation at line {rel_i}: {raw!r}"
                    )
                bullets[-1] = f"{bullets[-1]} {cont}"
                can_continue_current_bullet = False
            else:
                if NESTED_LIST_RE.match(raw.lstrip()):
                    raise ValueError(
                        f"NESTED_LIST_FORBIDDEN: use flat '- ' bullets only (line {rel_i}: {raw!r})"
                    )
                raise ValueError(
                    f"INVALID_SECTION_LINE: non-bullet prose at line {rel_i}: {raw!r}"
                )

        if not bullets:
            raise ValueError(f"EMPTY_SECTION: section '{sec_name}' must have at least one '- ' bullet (or '- 无')")
        if has_none and len(bullets) > 1:
            raise ValueError(f"MIXED_NONE_BULLET: section '{sec_name}' mixes '- 无' with real bullets")
        if len(bullets) > max_cap:
            raise ValueError(
                f"SECTION_BULLET_CAP_EXCEEDED: section '{sec_name}' has {len(bullets)} bullets > cap {max_cap}"
            )

        if not has_none:
            for item in bullets:
                if len(item) > MAX_BULLET_CHARS:
                    raise ValueError(
                        f"BULLET_TOO_LONG: bullet in '{sec_name}' has {len(item)} chars > {MAX_BULLET_CHARS}"
                    )
                if sec_name == "❌ 已排除的弯路":
                    m_reason = REASON_RE.search(item)
                    if not m_reason:
                        raise ValueError(
                            f"DEAD_END_MISSING_REASON: dead-end bullet must include '原因：<具体原因>' ({item!r})"
                        )
                    reason_body = m_reason.group(1).strip()
                    if _is_invalid_reason(reason_body):
                        raise ValueError(
                            f"DEAD_END_MISSING_REASON: dead-end reason missing or contains placeholder ({item!r})"
                        )

        bullet_counts[sec_name] = 0 if has_none else len(bullets)

    return {
        "title": meta["title"],
        "updated": meta["updated"],
        "lines": len(lines),
        "chars": len(text),
        "consensus": bullet_counts["✅ 核心共识与灵感"],
        "dead_ends": bullet_counts["❌ 已排除的弯路"],
        "blockers": bullet_counts["❓ 待想通的卡点"],
    }


def lint_board_file(path: Path, max_lines: int = HARD_MAX_LINES) -> dict[str, int | str]:
    if not path.is_file():
        raise ValueError(f"MISSING_BOARD_FILE: file does not exist: {path}")
    text = path.read_text(encoding="utf-8")
    return lint_board_text(text, max_lines=max_lines)


def list_boards(base_dir: Path) -> list[str]:
    if not base_dir.is_dir():
        return []
    files = sorted(base_dir.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
    rows: list[str] = []
    for f in files:
        try:
            stats = lint_board_file(f)
            rows.append(
                f"{f.name} | lines={stats['lines']}/{HARD_MAX_LINES} | updated={stats['updated']} "
                f"| ✅{stats['consensus']} ❌{stats['dead_ends']} ❓{stats['blockers']} | {stats['title']}"
            )
        except ValueError as exc:
            code = str(exc).split(":", 1)[0]
            rows.append(f"{f.name} | INVALID({code})")
    return rows


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="1-page human-gated idea/concept board manager for /pin")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--init", action="store_true", help="Initialize a new 1-page idea board")
    mode.add_argument("--lint", action="store_true", help="Validate structural & anti-bloat invariants")
    mode.add_argument("--list", action="store_true", help="List existing idea boards")
    parser.add_argument("--file", help="Explicit .md file path")
    parser.add_argument("--topic", help="Board slug inside --dir (default $PIN_BOARD_DIR or ./ideas)")
    parser.add_argument("--dir", help="Target directory for --topic or --list")
    parser.add_argument("--title", help="Human-readable board title for --init")
    parser.add_argument("--force", action="store_true", help="Allow overwriting an existing board on --init")
    parser.add_argument("--max-lines", type=int, default=HARD_MAX_LINES, help="Max allowed lines (<=45)")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.list:
            base_dir = Path(args.dir).expanduser().resolve() if args.dir else DEFAULT_IDEAS_DIR
            rows = list_boards(base_dir)
            if not rows:
                print(f"(empty) {base_dir}")
            else:
                for row in rows:
                    print(row)
            return 0

        target = resolve_board_path(args.file, args.topic, args.dir)
        if args.init:
            if not args.title:
                raise ValueError("MISSING_TITLE: --init requires --title '<标题>'")
            init_board(target, args.title, force=args.force)
            print(f"OK_INIT: {target}")
            return 0

        stats = lint_board_file(target, max_lines=args.max_lines)
        print(
            f"OK_LINT: {target} ({stats['lines']}/{args.max_lines} lines, {stats['chars']}/{HARD_MAX_CHARS} chars, "
            f"✅{stats['consensus']} ❌{stats['dead_ends']} ❓{stats['blockers']})"
        )
        return 0
    except ValueError as exc:
        print(f"PIN_BOARD_ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
