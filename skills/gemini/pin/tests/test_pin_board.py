#!/usr/bin/env python3
"""DoD-1 (function-level) + DoD-2 (real CLI subprocess under python -O) tests for pin_board.py.

Covers all initial invariants plus Red-Team R1 (B1-B7) and R2 (N1-N13) bypass regressions.
Runnable both standalone (`python -O test_pin_board.py`) and via `pytest -v`.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = SKILL_ROOT / "scripts" / "pin_board.py"
if str(SKILL_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import pin_board


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(
        [sys.executable, "-O", str(SCRIPT_PATH), *args],
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )


def _expect_value_error(fn: Callable[[], object], expected_code: str) -> None:
    try:
        fn()
    except ValueError as exc:
        if expected_code not in str(exc):
            raise RuntimeError(f"Expected {expected_code!r} in error, got {exc!r}") from exc
        return
    raise RuntimeError(f"Expected ValueError({expected_code!r}), but call succeeded!")


# --- DoD-1: Function-level positive & negative tests ---


def test_dod1_positive_realistic_chem_board() -> None:
    text = (
        "---\n"
        "title: 跨骨架分子性质预测与探路策略\n"
        "kind: idea_board\n"
        "updated: 2026-12-22\n"
        "tags: [research, methodology]\n"
        "---\n\n"
        "# 📌 跨骨架分子性质预测与探路策略\n\n"
        "## ✅ 核心共识与灵感\n"
        "- 开局先把 Murcko Scaffold 切分与独立 test.csv 锁死，仅开放 train/val 给模型自主探路（MAE < 0.2 eV）\n"
        "- 允许 GPT-6.3 在算力预算内对比 Morgan+XGBoost 与 Vec<atom> 图网络，参考 [[01_Research_Workflow_SOP]]\n"
        "  且传统指纹基线必须获得同等超参搜索预算\n\n"
        "## ❌ 已排除的弯路\n"
        "- 让 AI 每轮自动后台记笔记 — 原因：AI 分不清试探废话与真灵感，十轮后状态板会变成第二个垃圾桶\n"
        "- 全图暴力采样与 methodology 盲搜 — 原因：太慢了\n\n"
        "## ❓ 待想通的卡点\n"
        "- 当同分异构体立体化学占比 > 15% 时，2D 指纹强基线是否应默认拼入 RDKit 3D 构象描述符？\n"
    )
    stats = pin_board.lint_board_text(text)
    if stats["consensus"] != 2 or stats["dead_ends"] != 2 or stats["blockers"] != 1:
        raise RuntimeError(f"Unexpected bullet stats: {stats}")


def test_dod1_positive_crlf_and_bom() -> None:
    raw = "\ufeff" + pin_board.render_template("对称性流匹配讨论", today="2026-12-22").replace("\n", "\r\n")
    stats = pin_board.lint_board_text(raw)
    if stats["consensus"] != 0 or stats["dead_ends"] != 0 or stats["blockers"] != 0:
        raise RuntimeError(f"Template with '- 无' should report 0 active bullets: {stats}")


def test_dod1_negative_invariants() -> None:
    base = pin_board.render_template("测试话题", today="2026-12-22")
    cases: list[tuple[str, Callable[[str], str], str]] = [
        ("over_45_lines", lambda t: "\n".join([t.rstrip("\n")] + [f"- 填充行 {i}" for i in range(35)]), "BOARD_TOO_LONG"),
        ("over_2400_chars", lambda t: t + "x" * 2500, "BOARD_CHARS_EXCEEDED"),
        ("missing_reason", lambda t: t.replace("## ❌ 已排除的弯路\n- 无", "## ❌ 已排除的弯路\n- 放弃随机切分但没写理由"), "DEAD_END_MISSING_REASON"),
        ("placeholder_reason_todo", lambda t: t.replace("## ❌ 已排除的弯路\n- 无", "## ❌ 已排除的弯路\n- 放弃方案A — 原因：TODO"), "DEAD_END_MISSING_REASON"),
        ("B4_vague_placeholder_reason", lambda t: t.replace("## ❌ 已排除的弯路\n- 无", "## ❌ 已排除的弯路\n- 放弃方案B — 原因：待补充原因"), "DEAD_END_MISSING_REASON"),
        ("N1_spaced_placeholder_reason", lambda t: t.replace("## ❌ 已排除的弯路\n- 无", "## ❌ 已排除的弯路\n- 放弃方案C — 原因：待 补充"), "DEAD_END_MISSING_REASON"),
        ("N2_zwsp_placeholder_reason", lambda t: t.replace("## ❌ 已排除的弯路\n- 无", "## ❌ 已排除的弯路\n- 放弃方案D — 原因：待\u200b补充"), "DEAD_END_MISSING_REASON"),
        ("N3_fullwidth_qmark_reason", lambda t: t.replace("## ❌ 已排除的弯路\n- 无", "## ❌ 已排除的弯路\n- 放弃方案E — 原因：？？"), "DEAD_END_MISSING_REASON"),
        ("N4_ellipsis_reason", lambda t: t.replace("## ❌ 已排除的弯路\n- 无", "## ❌ 已排除的弯路\n- 放弃方案F — 原因：……"), "DEAD_END_MISSING_REASON"),
        ("mixed_none", lambda t: t.replace("## ✅ 核心共识与灵感\n- 无", "## ✅ 核心共识与灵感\n- 无\n- 又塞一条真内容"), "MIXED_NONE_BULLET"),
        ("bullet_too_long", lambda t: t.replace("## ✅ 核心共识与灵感\n- 无", "## ✅ 核心共识与灵感\n- " + "长" * 185), "BULLET_TOO_LONG"),
        (
            "section_cap_exceeded",
            lambda t: t.replace(
                "## ✅ 核心共识与灵感\n- 无",
                "## ✅ 核心共识与灵感\n" + "\n".join(f"- 共识条目 {i}" for i in range(8)),
            ),
            "SECTION_BULLET_CAP_EXCEEDED",
        ),
        ("extra_section", lambda t: t + "\n## 🗂️ 历史流水账\n- 偷偷加第四栏\n", "BAD_SECTIONS"),
        ("code_fence_dump", lambda t: t.replace("## ❓ 待想通的卡点\n- 无", "## ❓ 待想通的卡点\n```python\nprint(1)\n```"), "FORBIDDEN_CODE_DUMP"),
        ("B2_inline_bullet_code_fence", lambda t: t.replace("## ❓ 待想通的卡点\n- 无", "## ❓ 待想通的卡点\n- ```python\n  import os"), "FORBIDDEN_CODE_DUMP"),
        ("B2_inline_bullet_tilde_fence", lambda t: t.replace("## ❓ 待想通的卡点\n- 无", "## ❓ 待想通的卡点\n- ~~~bash\n  rm -rf"), "FORBIDDEN_CODE_DUMP"),
        ("N12_dataview_js_query", lambda t: t.replace("## ✅ 核心共识与灵感\n- 无", "## ✅ 核心共识与灵感\n- 动态统计 `$= dv.pages().length`"), "FORBIDDEN_CODE_DUMP"),
        ("nested_sublist", lambda t: t.replace("## ❓ 待想通的卡点\n- 无", "## ❓ 待想通的卡点\n- 外层\n  - 嵌套子列表"), "NESTED_LIST_FORBIDDEN"),
        ("multi_line_essay", lambda t: t.replace("## ✅ 核心共识与灵感\n- 无", "## ✅ 核心共识与灵感\n- 第一行\n  第二行续写\n  第三行偷塞长段落"), "MULTI_LINE_PARAGRAPH_FORBIDDEN"),
        ("B1_blank_line_reset_paragraphs", lambda t: t.replace("## ✅ 核心共识与灵感\n- 无", "## ✅ 核心共识与灵感\n- a\n  b\n\n  c\n\n  d"), "MULTI_LINE_PARAGRAPH_FORBIDDEN"),
        ("B1_indented_after_blank_line", lambda t: t.replace("## ✅ 核心共识与灵感\n- 无", "## ✅ 核心共识与灵感\n- a\n\n  b"), "MULTI_LINE_PARAGRAPH_FORBIDDEN"),
        ("B3_zero_width_space_bullet", lambda t: t.replace("## ✅ 核心共识与灵感\n- 无", "## ✅ 核心共识与灵感\n- \u200b"), "PLACEHOLDER_FORBIDDEN"),
        ("N5_braille_blank_bullet", lambda t: t.replace("## ✅ 核心共识与灵感\n- 无", "## ✅ 核心共识与灵感\n- \u2800"), "PLACEHOLDER_FORBIDDEN"),
        ("N6_hangul_filler_bullet", lambda t: t.replace("## ✅ 核心共识与灵感\n- 无", "## ✅ 核心共识与灵感\n- \u3164"), "PLACEHOLDER_FORBIDDEN"),
        ("html_details_smuggle", lambda t: t.replace("## ❓ 待想通的卡点\n- 无", "<details><summary>偷藏折叠块</summary></details>\n## ❓ 待想通的卡点\n- 无"), "FORBIDDEN_HTML"),
        ("B5_html_object_tag", lambda t: t.replace("## ❓ 待想通的卡点\n- 无", "## ❓ 待想通的卡点\n- <object data='x'></object>"), "FORBIDDEN_HTML"),
        ("N8_html_ul_li_tag", lambda t: t.replace("## ❓ 待想通的卡点\n- 无", "## ❓ 待想通的卡点\n- <ul><li>嵌套</li></ul>"), "FORBIDDEN_HTML"),
        ("N9_html_pre_tag", lambda t: t.replace("## ❓ 待想通的卡点\n- 无", "## ❓ 待想通的卡点\n- <pre>code</pre>"), "FORBIDDEN_HTML"),
        ("N10_html_img_tag", lambda t: t.replace("## ❓ 待想通的卡点\n- 无", "## ❓ 待想通的卡点\n- <img src=x.png>"), "FORBIDDEN_HTML"),
        ("N11_html_h1_tag", lambda t: t.replace("## ❓ 待想通的卡点\n- 无", "## ❓ 待想通的卡点\n- <h1>fake</h1>"), "FORBIDDEN_HTML"),
        ("B5_obsidian_transclusion_embed", lambda t: t.replace("## ✅ 核心共识与灵感\n- 无", "## ✅ 核心共识与灵感\n- 嵌入整篇笔记 ![[huge_note]]"), "FORBIDDEN_EMBED"),
        ("N7_markdown_note_embed", lambda t: t.replace("## ✅ 核心共识与灵感\n- 无", "## ✅ 核心共识与灵感\n- 嵌入外部文档 ![x](other_note.md)"), "FORBIDDEN_EMBED"),
        ("html_comment_smuggle", lambda t: t + "\n<!-- 偷塞注释 -->\n", "FORBIDDEN_HTML"),
        ("wrong_kind", lambda t: t.replace("kind: idea_board", "kind: random_note"), "INVALID_FRONTMATTER"),
        ("B6_unknown_frontmatter_key", lambda t: t.replace("kind: idea_board", "kind: idea_board\nnotes: " + "x" * 200), "INVALID_FRONTMATTER"),
        ("B6_duplicate_frontmatter_key", lambda t: t.replace("kind: idea_board", "kind: wrong\nkind: idea_board"), "INVALID_FRONTMATTER"),
        ("bad_date", lambda t: t.replace("updated: 2026-12-22", "updated: yesterday"), "INVALID_FRONTMATTER"),
        ("placeholder_bullet", lambda t: t.replace("## ✅ 核心共识与灵感\n- 无", "## ✅ 核心共识与灵感\n- TBD"), "PLACEHOLDER_FORBIDDEN"),
        ("stray_text_before_h2", lambda t: t.replace("# 📌 测试话题\n", "# 📌 测试话题\n偷塞导言段落\n"), "UNEXPECTED_TEXT_BEFORE_SECTIONS"),
    ]
    for label, mutator, expected_code in cases:
        corrupted = mutator(base)
        try:
            _expect_value_error(lambda c=corrupted: pin_board.lint_board_text(c), expected_code)
        except RuntimeError as exc:
            raise RuntimeError(f"Negative case {label!r} failed: {exc}") from exc


def test_dod1_slug_traversal_and_reserved_blocked() -> None:
    for bad_slug in [
        "../escape",
        r"..\escape",
        "sub/topic",
        "C:evil",
        "",
        "   ",
        "CON",
        "con.md",
        "COM1",
        "COM¹",
        "LPT³",
        "LPT9",
        "a.",
    ]:
        _expect_value_error(lambda s=bad_slug: pin_board.validate_topic_slug(s), "INVALID_TOPIC_SLUG")


# --- DoD-2: Real CLI subprocess tests (positive + negative lie fixtures on disk) ---


def test_dod2_cli_init_list_lint_and_negative_exit(tmp_path: Path | None = None) -> None:
    if tmp_path is None:
        with tempfile.TemporaryDirectory() as td:
            _run_dod2_in_dir(Path(td))
    else:
        _run_dod2_in_dir(tmp_path)


def _run_dod2_in_dir(work_dir: Path) -> None:
    # 1. Init positive board via real CLI under python -O
    r_init = run_cli("--init", "--dir", str(work_dir), "--topic", "flow_matching", "--title", "流匹配过渡态灵感板")
    if r_init.returncode != 0 or "OK_INIT:" not in r_init.stdout:
        raise RuntimeError(f"CLI --init failed: rc={r_init.returncode}, stderr={r_init.stderr!r}")

    board_file = work_dir / "flow_matching.md"
    base_text = board_file.read_text(encoding="utf-8")
    r_lint_ok = run_cli("--lint", "--file", str(board_file))
    if r_lint_ok.returncode != 0 or "OK_LINT:" not in r_lint_ok.stdout:
        raise RuntimeError(f"CLI --lint failed on clean board: {r_lint_ok.stderr!r}")

    # 2. Refuses accidental overwrite without --force, and blocks reserved Windows device names (B7 + N13)
    r_dup = run_cli("--init", "--dir", str(work_dir), "--topic", "flow_matching", "--title", "覆盖测试")
    if r_dup.returncode == 0 or "BOARD_ALREADY_EXISTS" not in r_dup.stderr:
        raise RuntimeError(f"Expected BOARD_ALREADY_EXISTS failure, got rc={r_dup.returncode}, stderr={r_dup.stderr!r}")

    for bad_topic in ["CON", "COM¹", "LPT²"]:
        r_res = run_cli("--init", "--dir", str(work_dir), "--topic", bad_topic, "--title", "设备名测试")
        if r_res.returncode == 0 or "INVALID_TOPIC_SLUG" not in r_res.stderr:
            raise RuntimeError(
                f"Expected INVALID_TOPIC_SLUG for {bad_topic!r}, got rc={r_res.returncode}, stderr={r_res.stderr!r}"
            )

    # 3. --list shows board summary
    r_list = run_cli("--list", "--dir", str(work_dir))
    if r_list.returncode != 0 or "flow_matching.md | lines=" not in r_list.stdout:
        raise RuntimeError(f"CLI --list output unexpected: {r_list.stdout!r}")

    # 4. Negative CLI lie fixtures on disk (covering B1-B6 and N1-N12)
    cli_lie_fixtures: list[tuple[str, str, str]] = [
        ("lie_no_reason.md", base_text.replace("## ❌ 已排除的弯路\n- 无", "## ❌ 已排除的弯路\n- 试过全原子笛卡尔直出但不行"), "DEAD_END_MISSING_REASON"),
        ("lie_b1_blank_cont.md", base_text.replace("## ✅ 核心共识与灵感\n- 无", "## ✅ 核心共识与灵感\n- a\n  b\n\n  c\n\n  d"), "MULTI_LINE_PARAGRAPH_FORBIDDEN"),
        ("lie_b2_inline_fence.md", base_text.replace("## ❓ 待想通的卡点\n- 无", "## ❓ 待想通的卡点\n- ```python\n  import os"), "FORBIDDEN_CODE_DUMP"),
        ("lie_b3_zwsp.md", base_text.replace("## ✅ 核心共识与灵感\n- 无", "## ✅ 核心共识与灵感\n- \u200b"), "PLACEHOLDER_FORBIDDEN"),
        ("lie_n5_braille.md", base_text.replace("## ✅ 核心共识与灵感\n- 无", "## ✅ 核心共识与灵感\n- \u2800"), "PLACEHOLDER_FORBIDDEN"),
        ("lie_n6_hangul.md", base_text.replace("## ✅ 核心共识与灵感\n- 无", "## ✅ 核心共识与灵感\n- \u3164"), "PLACEHOLDER_FORBIDDEN"),
        ("lie_n1_spaced_reason.md", base_text.replace("## ❌ 已排除的弯路\n- 无", "## ❌ 已排除的弯路\n- 某死路 — 原因：待 补充"), "DEAD_END_MISSING_REASON"),
        ("lie_n2_zwsp_reason.md", base_text.replace("## ❌ 已排除的弯路\n- 无", "## ❌ 已排除的弯路\n- 某死路 — 原因：待\u200b补充"), "DEAD_END_MISSING_REASON"),
        ("lie_n3_qmark_reason.md", base_text.replace("## ❌ 已排除的弯路\n- 无", "## ❌ 已排除的弯路\n- 某死路 — 原因：？？"), "DEAD_END_MISSING_REASON"),
        ("lie_n4_ellipsis_reason.md", base_text.replace("## ❌ 已排除的弯路\n- 无", "## ❌ 已排除的弯路\n- 某死路 — 原因：……"), "DEAD_END_MISSING_REASON"),
        ("lie_n7_md_embed.md", base_text.replace("## ✅ 核心共识与灵感\n- 无", "## ✅ 核心共识与灵感\n- 偷嵌 ![x](other_note.md)"), "FORBIDDEN_EMBED"),
        ("lie_n8_html_ul.md", base_text.replace("## ❓ 待想通的卡点\n- 无", "## ❓ 待想通的卡点\n- <ul><li>x</li></ul>"), "FORBIDDEN_HTML"),
        ("lie_n9_html_pre.md", base_text.replace("## ❓ 待想通的卡点\n- 无", "## ❓ 待想通的卡点\n- <pre>x</pre>"), "FORBIDDEN_HTML"),
        ("lie_n10_html_img.md", base_text.replace("## ❓ 待想通的卡点\n- 无", "## ❓ 待想通的卡点\n- <img src=x.png>"), "FORBIDDEN_HTML"),
        ("lie_n11_html_h1.md", base_text.replace("## ❓ 待想通的卡点\n- 无", "## ❓ 待想通的卡点\n- <h1>fake</h1>"), "FORBIDDEN_HTML"),
        ("lie_n12_dataview.md", base_text.replace("## ✅ 核心共识与灵感\n- 无", "## ✅ 核心共识与灵感\n- 查询 `$= dv.pages().length`"), "FORBIDDEN_CODE_DUMP"),
        ("lie_b6_frontmatter.md", base_text.replace("kind: idea_board", "kind: idea_board\nnotes: smuggled"), "INVALID_FRONTMATTER"),
        ("lie_bloated.md", base_text + "\n".join(f"- 追加废话 {i}" for i in range(40)), "BOARD_TOO_LONG"),
    ]
    for fname, payload, exp_err in cli_lie_fixtures:
        fpath = work_dir / fname
        fpath.write_text(payload, encoding="utf-8")
        r_neg = run_cli("--lint", "--file", str(fpath))
        if r_neg.returncode == 0 or exp_err not in r_neg.stderr:
            raise RuntimeError(
                f"CLI negative fixture {fname!r} expected exit!=0 with {exp_err!r}, "
                f"got rc={r_neg.returncode}, stderr={r_neg.stderr!r}"
            )

    # 5. --max-lines > 45 bypass attempt MUST exit non-zero
    r_cap = run_cli("--lint", "--file", str(board_file), "--max-lines", "99")
    if r_cap.returncode == 0 or "INVALID_MAX_LINES" not in r_cap.stderr:
        raise RuntimeError(f"Expected INVALID_MAX_LINES CLI exit 1, got rc={r_cap.returncode}, stderr={r_cap.stderr!r}")


def main() -> int:
    test_dod1_positive_realistic_chem_board()
    test_dod1_positive_crlf_and_bom()
    test_dod1_negative_invariants()
    test_dod1_slug_traversal_and_reserved_blocked()
    test_dod2_cli_init_list_lint_and_negative_exit()
    print("ALL PIN_BOARD DoD-1 (54 FUNCTION CASES) & DoD-2 (24 CLI SUBPROCESS PROBES) PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
