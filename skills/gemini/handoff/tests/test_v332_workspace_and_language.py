#!/usr/bin/env python3
"""Locked RED-first acceptance tests for Anti-Drift Harness v3.3.2
(unified project root, ASCII slug validation, English-internal isolation,
and 100% backward compatibility for in-flight legacy Chinese batons).
"""

from __future__ import annotations

import ast
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parents[3]
SCRIPTS_DIR = TESTS_DIR.parent / "scripts"
HANDOFF_SCRIPT = SCRIPTS_DIR / "extract_handoff_state.py"
RULES_DIR = REPO_ROOT / "rules"
SKILLS_GEMINI = REPO_ROOT / "skills" / "gemini"
PROTECTED_PATHS_FILE = REPO_ROOT / "local-guard" / "hooks" / "protected_paths.py"

EXPECTED_PROTECTED_PATHS_SHA256 = "99edd1024a2e821a97e830751f12e26c656827172db64c86edec527fda342cc3"
CJK_RE = re.compile(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]")
ML_REGEX = (
    r"split|scaler|fit\(|mask|reduction|\.mean\(|\.sum\(|denom|fillna|"
    r"default=|\.get\(|errors=.coerce|dropna|drop_duplicates|unit|convert|seed|metric|eval\(|no_grad"
)
ENGLISH_RULES_AND_SKILLS = (
    RULES_DIR / "GEMINI.template.md",
    RULES_DIR / "AGENTS.template.md",
    SKILLS_GEMINI / "kickoff" / "SKILL.md",
    SKILLS_GEMINI / "kickoff" / "profiles" / "software.md",
    SKILLS_GEMINI / "kickoff" / "profiles" / "ai-agent.md",
    SKILLS_GEMINI / "kickoff" / "profiles" / "ml-chem.md",
    SKILLS_GEMINI / "handoff" / "SKILL.md",
    SKILLS_GEMINI / "reframe" / "SKILL.md",
    SKILLS_GEMINI / "redteam" / "profiles" / "ml-chem.md",
    SKILLS_GEMINI / "benchmark-checklist" / "SKILL.md",
    SKILLS_GEMINI / "ketchup" / "SKILL.md",
)


def _expect(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def _fmt_proc(proc: subprocess.CompletedProcess[str]) -> str:
    return (
        f"cmd={proc.args!r}\n"
        f"rc={proc.returncode}\n"
        f"stdout:\n{proc.stdout}\n"
        f"stderr:\n{proc.stderr}"
    )


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _run_cli(
    *args: str,
    cwd: Path | None = None,
    env_overrides: dict[str, str | None] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    env.pop("ANTI_DRIFT_PROJECTS_ROOT", None)
    if env_overrides:
        for k, v in env_overrides.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
    return subprocess.run(
        [sys.executable, "-B", "-O", str(HANDOFF_SCRIPT), *args],
        cwd=cwd,
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=25.0,
        check=False,
    )


def _ast_bare_asserts(path: Path) -> list[tuple[str, int]]:
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    return [(path.name, node.lineno) for node in ast.walk(tree) if isinstance(node, ast.Assert)]


def _cjk_lines(text: str) -> list[tuple[int, str]]:
    return [
        (lineno, line)
        for lineno, line in enumerate(text.splitlines(), start=1)
        if CJK_RE.search(line)
    ]


def _write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


class TestV332WorkspaceAndLanguage(unittest.TestCase):
    def setUp(self) -> None:
        self.sandbox = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_01_init_slug_validation_positive_and_negative(self) -> None:
        # Positive ASCII slugs (1 char, hyphen/underscore, max 64 chars)
        pos_root = self.sandbox / "pos_projects"
        for slug in ("Demo", "a", "my-project_01", "A" * 64):
            with self.subTest(valid_slug=slug):
                res = _run_cli("--projects-root", str(pos_root), "--init", slug)
                _expect(res.returncode == 0, f"Valid slug {slug!r} failed:\n{_fmt_proc(res)}")
                proj = pos_root / slug
                _expect(proj.is_dir(), f"Expected project directory at {proj}")
                _expect(
                    (proj / f"01_{slug}_Master_Plan.md").is_file(),
                    f"Missing Master Plan for {slug}",
                )
                _expect((proj / "AGENTS.md").is_file(), f"Missing AGENTS.md for {slug}")
                _expect(
                    (proj / "phases" / "Phase_0_Contract.md").is_file(),
                    f"Missing Phase_0_Contract.md for {slug}",
                )
                _expect(
                    (proj / "00_SESSION_HANDOFF.md").is_file(),
                    f"Missing 00_SESSION_HANDOFF.md for {slug}",
                )
                for flag in ("--lint", "--boot"):
                    chk = _run_cli("--project-dir", str(proj), flag)
                    _expect(chk.returncode == 0, f"{flag} failed for {slug}:\n{_fmt_proc(chk)}")

        # Negative slugs MUST fail closed with INVALID_PROJECT_SLUG and ZERO filesystem side effects
        bad_slugs = (
            "化学项目",
            "demo项目",
            "my project",
            " demo",
            "demo ",
            "../escape",
            "a/b",
            r"a\b",
            "demo.v1",
            ".",
            "..",
            "-bad",
            "_bad",
            "",
            "a" * 65,
            "CON",
            "con",
            "PRN",
            "Aux",
            "NUL",
            "COM1",
            "com9",
            "LPT1",
            "lpt9",
            "café",
            "demo@1",
        )
        for idx, bad_slug in enumerate(bad_slugs):
            with self.subTest(invalid_slug=bad_slug):
                fresh_root = self.sandbox / f"neg_root_{idx}"
                res = _run_cli("--projects-root", str(fresh_root), "--init", bad_slug)
                _expect(
                    res.returncode == 1 and "INVALID_PROJECT_SLUG" in res.stderr,
                    f"Bad slug {bad_slug!r} MUST exit 1 with INVALID_PROJECT_SLUG:\n{_fmt_proc(res)}",
                )
                _expect(
                    not fresh_root.exists(),
                    f"Bad slug {bad_slug!r} MUST NOT create projects root {fresh_root}",
                )

                # Explicit --project-dir MUST also reject invalid slug with zero filesystem side effects
                fresh_dir = self.sandbox / f"neg_dir_{idx}"
                res_dir = _run_cli("--project-dir", str(fresh_dir), "--init", bad_slug)
                _expect(
                    res_dir.returncode == 1 and "INVALID_PROJECT_SLUG" in res_dir.stderr,
                    f"Bad slug {bad_slug!r} with --project-dir MUST exit 1 with INVALID_PROJECT_SLUG:\n{_fmt_proc(res_dir)}",
                )
                _expect(
                    not fresh_dir.exists(),
                    f"Bad slug {bad_slug!r} MUST NOT create --project-dir {fresh_dir}",
                )

    def test_02_projects_root_resolution_and_flag_guards(self) -> None:
        # 1. Explicit --projects-root overrides ANTI_DRIFT_PROJECTS_ROOT and CWD
        cli_root = self.sandbox / "cli_root"
        env_root = self.sandbox / "env_root"
        work_cwd = self.sandbox / "work_cwd"
        work_cwd.mkdir()

        res_cli = _run_cli(
            "--projects-root",
            str(cli_root),
            "--init",
            "CliProj",
            cwd=work_cwd,
            env_overrides={"ANTI_DRIFT_PROJECTS_ROOT": str(env_root)},
        )
        _expect(res_cli.returncode == 0, f"--projects-root init failed:\n{_fmt_proc(res_cli)}")
        _expect((cli_root / "CliProj" / "00_SESSION_HANDOFF.md").is_file(), "Expected project under --projects-root")
        _expect(not (env_root / "CliProj").exists(), "Env root must not be used when --projects-root is passed")
        _expect(not (work_cwd / "projects").exists(), "CWD default must not be used when --projects-root is passed")

        # 2. Env ANTI_DRIFT_PROJECTS_ROOT used when neither --project-dir nor --projects-root is passed
        res_env = _run_cli(
            "--init",
            "EnvProj",
            cwd=work_cwd,
            env_overrides={"ANTI_DRIFT_PROJECTS_ROOT": str(env_root)},
        )
        _expect(res_env.returncode == 0, f"Env root init failed:\n{_fmt_proc(res_env)}")
        _expect((env_root / "EnvProj" / "00_SESSION_HANDOFF.md").is_file(), "Expected project under ANTI_DRIFT_PROJECTS_ROOT")
        _expect(not (work_cwd / "projects" / "EnvProj").exists(), "CWD fallback must not be used when env root is set")

        # 3. Portable OSS default: <cwd>/projects/<slug> when env unset or whitespace-only
        for label, env_val in (("unset", None), ("whitespace", "   ")):
            with self.subTest(default_fallback=label):
                sub_cwd = self.sandbox / f"cwd_{label}"
                sub_cwd.mkdir()
                res_def = _run_cli(
                    "--init",
                    "DefaultProj",
                    cwd=sub_cwd,
                    env_overrides={"ANTI_DRIFT_PROJECTS_ROOT": env_val},
                )
                _expect(res_def.returncode == 0, f"Default OSS init ({label}) failed:\n{_fmt_proc(res_def)}")
                _expect(
                    (sub_cwd / "projects" / "DefaultProj" / "00_SESSION_HANDOFF.md").is_file(),
                    f"Expected portable default at {sub_cwd / 'projects' / 'DefaultProj'}",
                )

        # 4. Explicit --project-dir overrides ANTI_DRIFT_PROJECTS_ROOT and initializes directly in target dir
        direct_dir = self.sandbox / "direct_override"
        res_dir = _run_cli(
            "--project-dir",
            str(direct_dir),
            "--init",
            "OverrideProj",
            cwd=work_cwd,
            env_overrides={"ANTI_DRIFT_PROJECTS_ROOT": str(env_root)},
        )
        _expect(res_dir.returncode == 0, f"--project-dir override failed:\n{_fmt_proc(res_dir)}")
        _expect((direct_dir / "00_SESSION_HANDOFF.md").is_file(), "Expected files directly inside --project-dir")
        _expect(not (direct_dir / "OverrideProj").exists(), "--project-dir must not nest slug subdir")
        _expect(not (env_root / "OverrideProj").exists(), "Env root must not be used when --project-dir is explicit")

        # 5. Non---init modes still default --project-dir to Path('.')
        for flag in ("--lint", "--boot", "--write-auto"):
            res_cwd_mode = _run_cli(flag, cwd=direct_dir)
            _expect(res_cwd_mode.returncode == 0, f"{flag} with default CWD failed:\n{_fmt_proc(res_cwd_mode)}")

        # 6. Conflict & misuse guards (INVALID_ARGS, exit 1, zero side effects)
        conflict_dir = self.sandbox / "conflict_dir"
        conflict_root = self.sandbox / "conflict_root"
        res_both = _run_cli(
            "--project-dir",
            str(conflict_dir),
            "--projects-root",
            str(conflict_root),
            "--init",
            "BothProj",
        )
        _expect(
            res_both.returncode == 1 and "INVALID_ARGS" in res_both.stderr,
            f"Passing both --project-dir and --projects-root MUST exit 1 with INVALID_ARGS:\n{_fmt_proc(res_both)}",
        )
        _expect(not conflict_dir.exists() and not conflict_root.exists(), "Conflict guard must have zero disk side effects")

        for non_init_args in (
            ("--projects-root", str(cli_root), "--lint"),
            ("--projects-root", str(cli_root), "--boot"),
            ("--projects-root", str(cli_root), "--write-auto"),
            ("--projects-root", str(cli_root)),
        ):
            with self.subTest(projects_root_without_init=non_init_args):
                res_misuse = _run_cli(*non_init_args, cwd=direct_dir)
                _expect(
                    res_misuse.returncode == 1 and "INVALID_ARGS" in res_misuse.stderr,
                    f"--projects-root without --init MUST exit 1 with INVALID_ARGS:\n{_fmt_proc(res_misuse)}",
                )

        res_empty_root = _run_cli("--projects-root", "   ", "--init", "EmptyRootProj")
        _expect(
            res_empty_root.returncode == 1 and "INVALID_ARGS" in res_empty_root.stderr,
            f"Whitespace --projects-root MUST exit 1 with INVALID_ARGS:\n{_fmt_proc(res_empty_root)}",
        )

        # 7. Invalid --gpu01-info on --init fails closed BEFORE creating any directory or file
        bad_gpu_root = self.sandbox / "bad_gpu_root"
        res_bad_gpu = _run_cli(
            "--projects-root",
            str(bad_gpu_root),
            "--init",
            "BadGpuProj",
            "--gpu01-info",
            "not-a-valid-gpu01-string",
        )
        _expect(
            res_bad_gpu.returncode == 1 and "INVALID_GPU01_INFO" in res_bad_gpu.stderr,
            f"Invalid --gpu01-info on --init MUST exit 1 with INVALID_GPU01_INFO:\n{_fmt_proc(res_bad_gpu)}",
        )
        _expect(
            not bad_gpu_root.exists(),
            f"Invalid --gpu01-info MUST NOT leave partial dirs/files on disk: {bad_gpu_root}",
        )

    def test_03_init_outputs_100_percent_english_local_and_remote(self) -> None:
        modes = (
            ("local", "N/A-local-only"),
            ("remote", "feat/a@76219ff dirty=no"),
        )
        for label, gpu_info in modes:
            with self.subTest(mode=label):
                root = self.sandbox / f"eng_{label}"
                res = _run_cli("--projects-root", str(root), "--init", "AlphaProj", "--gpu01-info", gpu_info)
                _expect(res.returncode == 0, f"English init ({label}) failed:\n{_fmt_proc(res)}")
                proj = root / "AlphaProj"
                generated = (
                    proj / "AGENTS.md",
                    proj / "01_AlphaProj_Master_Plan.md",
                    proj / "phases" / "Phase_0_Contract.md",
                    proj / "00_SESSION_HANDOFF.md",
                )
                for path in generated:
                    _expect(path.is_file(), f"Missing generated file: {path}")
                    text = path.read_text(encoding="utf-8-sig")
                    hits = _cjk_lines(text)
                    _expect(hits == [], f"{path.name} ({label}) contains CJK characters: {hits!r}")

                baton = (proj / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8-sig")
                first_line = baton.splitlines()[0]
                _expect(
                    first_line.endswith(" (one-shot baton, <=50 lines)"),
                    f"Expected English baton header suffix, got: {first_line!r}",
                )
                for section in ("## Claims\n- none", "## Hypotheses\n- none", "## Ask PI\n- none"):
                    _expect(section in baton, f"Expected English empty bullet {section!r} in baton:\n{baton}")
                _expect("- 无" not in baton, "Generated baton must not contain '- 无'")

                agents = (proj / "AGENTS.md").read_text(encoding="utf-8-sig")
                _expect(
                    "English" in agents and "ELI5" in agents and ("gpu01" in agents or label == "local"),
                    f"Generated AGENTS.md must state English-Internal and ELI5 user-reply rules:\n{agents}",
                )
                _expect(
                    re.search(r"gpu01.*bwg|gpu01/bwg", agents, re.IGNORECASE) is not None,
                    f"Generated AGENTS.md must state English-Internal for agent/remote gpu01/bwg comms:\n{agents}",
                )

                for flag in ("--lint", "--boot"):
                    chk = _run_cli("--project-dir", str(proj), flag)
                    _expect(chk.returncode == 0, f"{flag} failed for {label}:\n{_fmt_proc(chk)}")

        # Also verify lint hints are English (no '- 无' or '验证:' in stderr)
        hint_proj = self.sandbox / "eng_local" / "AlphaProj"
        baton_path = hint_proj / "00_SESSION_HANDOFF.md"
        _expect(baton_path.is_file(), f"Missing initialized baton for lint-hint test: {baton_path}")
        orig = baton_path.read_text(encoding="utf-8")
        empty_claims = orig.replace("## Claims\n- none", "## Claims\n", 1)
        _expect(empty_claims != orig, "Failed to craft empty Claims fixture")
        baton_path.write_text(empty_claims, encoding="utf-8")
        res_empty = _run_cli("--project-dir", str(hint_proj), "--lint")
        _expect(
            res_empty.returncode == 1
            and "EMPTY_SECTION_CLAIMS" in res_empty.stderr
            and "- none" in res_empty.stderr
            and _cjk_lines(res_empty.stderr) == [],
            f"Empty section lint hint must be 100% English with '- none':\n{_fmt_proc(res_empty)}",
        )

    def test_04_backward_compat_legacy_chinese_baton_boot_lint_and_upgrade(self) -> None:
        # Fixture A: schema2 ADCR-like live Chinese baton
        adcr = self.sandbox / "legacy_zh_adcr"
        agents_a = _write_text(adcr / "AGENTS.md", "# ADCR 项目规则\n严禁泄漏测试集。\n")
        agents_a_sha = _sha256_bytes(agents_a.read_bytes())[:7]
        _write_text(
            adcr / "01_ADCR_TS_Master_Plan.md",
            (
                "---\n"
                "title: ADCR 主计划\n"
                "plan_schema: 2\n"
                "plan_version: 4.0\n"
                "status: ACTIVE\n"
                "---\n\n"
                "# ADCR 主计划 (v4.0)\n\n"
                "## 1. Global Constitution & Hard Anchors\n"
                "- 锚点一：固定分母 dev-1k (n=1,024) 不可更改。\n"
                "- 锚点二：dev-2 独立封存仅允许 R4 后盲测一次。\n"
                "- 锚点三：所有阶段验收须附实证凭据。\n\n"
                "## 2. Coarse Phase Index & Go/No-Go Gates\n"
                "- Phase 0 已完成；Phase 1 正在推进。\n\n"
                "## 3. Execution Checklist\n"
                "- [x] S7 @v4.0 deps=data card=Phase_0_Contract.md 完成数据隔离与冻结\n"
                "- [ ] S8 @v4.0 deps=model card=Phase_1_Contract.md 修复漏洞并恢复基线\n"
            ),
        )
        _write_text(adcr / "logs" / "p0.log", "phase 0 ok\n")
        _write_text(
            adcr / "phases" / "completed" / "Phase_0_Contract.md",
            (
                "---\n"
                "title: Phase 0\n"
                "plan_version: 4.0\n"
                "status: COMPLETED\n"
                "parent_plan: ../01_ADCR_TS_Master_Plan.md\n"
                "verify_exit_code: 0\n"
                "verify_evidence: logs/p0.log\n"
                "---\n\n"
                "## GOAL\n完成数据冻结。\n\n"
                "## CONTEXT\n已校验数据哈希。\n\n"
                "## OUTPUT\n生成清单与日志。\n\n"
                "## BOUNDARY\n不触碰 dev-2。\n\n"
                "## VERIFY\n```bash\npython verify_p0.py\n```\n"
            ),
        )
        _write_text(
            adcr / "phases" / "Phase_1_Contract.md",
            (
                "---\n"
                "title: Phase 1\n"
                "plan_version: 4.0\n"
                "status: ACTIVE\n"
                "parent_plan: ../01_ADCR_TS_Master_Plan.md\n"
                "---\n\n"
                "## GOAL\n修复模型漏洞并恢复基线。\n\n"
                "## CONTEXT\n基于 Phase 0 冻结数据。\n\n"
                "## OUTPUT\n提交疫苗测试与基线指标。\n\n"
                "## BOUNDARY\n禁止触碰 dev-2 测试集。\n\n"
                "## VERIFY\n```bash\npython -B -O -m unittest discover -s tests\n```\n"
            ),
        )
        adcr_baton_text = (
            "# HANDOFF · 2026-12-26 21:12 · mode=NORMAL · plan=v4.0（一次性接力棒，≤50 行）\n"
            "<!-- AUTO extract_handoff_state.py — do not hand-edit -->\n"
            f"Plan: 01_ADCR_TS_Master_Plan.md (v4.0) · 1/2 active done (0 superseded) · AGENTS.md @ {agents_a_sha}\n"
            "Last-[x]: S7 @v4.0 deps=data card=Phase_0_Contract.md 完成数据隔离与冻结\n"
            "Now:  - [ ] S8 @v4.0 deps=model card=Phase_1_Contract.md 修复漏洞并恢复基线\n"
            "| repo | branch | HEAD | dirty |\n"
            "|---|---|---|---|\n"
            f"| local ({adcr.name}) | n/a | not-git | n/a |\n"
            "| gpu01 | main@41c7d82 dirty=no | - | - |\n"
            "<!-- /AUTO -->\n\n"
            "## Claims\n"
            "- Phase 0 已归档 COMPLETED evidence=phases/completed/Phase_0_Contract.md\n\n"
            "## Hypotheses\n"
            "- 干净重训可恢复基线水位 验证: phase1_control_recovery\n\n"
            "## Ask PI\n"
            "- 无\n"
        )
        adcr_baton = _write_text(adcr / "00_SESSION_HANDOFF.md", adcr_baton_text)

        # Fixture B: legacy EquiBE-GM-like Chinese baton (without plan_schema: 2)
        equibe = self.sandbox / "legacy_zh_equibe"
        agents_b = _write_text(equibe / "AGENTS.md", "# EquiBE-GM 项目规则\n保持数据隔离。\n")
        agents_b_sha = _sha256_bytes(agents_b.read_bytes())[:7]
        _write_text(
            equibe / "01_EquiBE_GM_Master_Plan.md",
            (
                "---\n"
                "title: EquiBE-GM 主计划\n"
                "plan_version: 2.8\n"
                "status: ACTIVE\n"
                "---\n\n"
                "# EquiBE-GM 主计划\n\n"
                "## Execution Checklist\n"
                "- [x] S3 @v2.7 carry:v2.8 deps=model 完成前置整改\n"
                "- [ ] S5 @v2.8 deps=data,model 完成治理锁死\n"
            ),
        )
        equibe_baton_text = (
            "# HANDOFF · 2026-12-26 21:40 · mode=NORMAL · plan=v2.8（一次性接力棒，≤50 行）\n"
            "<!-- AUTO extract_handoff_state.py — do not hand-edit -->\n"
            f"Plan: 01_EquiBE_GM_Master_Plan.md (v2.8) · 1/2 active done (0 superseded) · AGENTS.md @ {agents_b_sha}\n"
            "Last-[x]: S3 @v2.7 carry:v2.8 deps=model 完成前置整改\n"
            "Now:  - [ ] S5 @v2.8 deps=data,model 完成治理锁死\n"
            "| repo | branch | HEAD | dirty |\n"
            "|---|---|---|---|\n"
            f"| local ({equibe.name}) | n/a | not-git | n/a |\n"
            "| gpu01 | feat/s5-v27-aligned@6ff9365 dirty=no | - | - |\n"
            "<!-- /AUTO -->\n\n"
            "## Claims\n"
            "- 前置整改已完成 evidence=AGENTS.md\n\n"
            "## Hypotheses\n"
            "- 无\n\n"
            "## Ask PI\n"
            "- 无\n"
        )
        equibe_baton = _write_text(equibe / "00_SESSION_HANDOFF.md", equibe_baton_text)

        # Untouched legacy Chinese batons MUST pass --lint and --boot with zero mutations
        for label, proj, baton_file in (
            ("schema2_adcr", adcr, adcr_baton),
            ("legacy_equibe", equibe, equibe_baton),
        ):
            with self.subTest(legacy_pass=label):
                before_bytes = baton_file.read_bytes()
                res_lint = _run_cli("--project-dir", str(proj), "--lint")
                _expect(
                    res_lint.returncode == 0 and "HANDOFF_LINT_OK" in res_lint.stdout,
                    f"Legacy Chinese {label} --lint MUST pass:\n{_fmt_proc(res_lint)}",
                )
                res_boot = _run_cli("--project-dir", str(proj), "--boot")
                _expect(
                    res_boot.returncode == 0 and "COLD_BOOT_VERIFIED" in res_boot.stdout,
                    f"Legacy Chinese {label} --boot MUST pass:\n{_fmt_proc(res_boot)}",
                )
                _expect(baton_file.read_bytes() == before_bytes, f"{label} baton was unexpectedly modified")

        # Tampering AGENTS.md, cap, opinion word, or mixed '- 无' on legacy Chinese baton MUST still fail closed
        agents_a_orig = agents_a.read_bytes()
        agents_a.write_text("# Tampered AGENTS\n", encoding="utf-8")
        res_tamper_agents = _run_cli("--project-dir", str(adcr), "--boot")
        _expect(
            res_tamper_agents.returncode == 1 and "STALE_OR_TAMPERED_AUTO_BLOCK" in res_tamper_agents.stderr,
            f"Tampered AGENTS.md MUST fail closed on legacy Chinese baton:\n{_fmt_proc(res_tamper_agents)}",
        )
        agents_a.write_bytes(agents_a_orig)

        for bad_cap, expected_err in (("≤40 行", "STALE_OR_TAMPERED_AUTO_BLOCK"), ("≤51 行", "INVALID_MAX_LINES")):
            with self.subTest(tampered_cap=bad_cap):
                tampered = adcr_baton_text.replace("≤50 行", bad_cap, 1)
                _expect(tampered != adcr_baton_text, "Failed to replace cap in Chinese header")
                adcr_baton.write_text(tampered, encoding="utf-8")
                res_cap = _run_cli("--project-dir", str(adcr), "--lint")
                _expect(
                    res_cap.returncode == 1 and expected_err in res_cap.stderr,
                    f"Tampered cap {bad_cap!r} MUST fail with {expected_err}:\n{_fmt_proc(res_cap)}",
                )
        adcr_baton.write_text(adcr_baton_text, encoding="utf-8")

        # Chinese opinion word in Claims & mixed '- 无' still rejected
        opinion_baton = adcr_baton_text.replace(
            "- Phase 0 已归档 COMPLETED evidence=phases/completed/Phase_0_Contract.md",
            "- 我觉得 Phase 0 已归档 evidence=phases/completed/Phase_0_Contract.md",
            1,
        )
        adcr_baton.write_text(opinion_baton, encoding="utf-8")
        res_op = _run_cli("--project-dir", str(adcr), "--lint")
        _expect(
            res_op.returncode == 1 and "POISONED_BATON_OPINION_IN_CLAIMS" in res_op.stderr,
            f"Chinese opinion word in Claims MUST still fail closed:\n{_fmt_proc(res_op)}",
        )

        mixed_zh = adcr_baton_text.replace(
            "## Ask PI\n- 无",
            "## Ask PI\n- 无\n- Should we proceed?",
            1,
        )
        adcr_baton.write_text(mixed_zh, encoding="utf-8")
        res_mix = _run_cli("--project-dir", str(adcr), "--lint")
        _expect(
            res_mix.returncode == 1 and "MIXED_NONE_BULLET" in res_mix.stderr,
            f"Mixed '- 无' MUST still fail closed:\n{_fmt_proc(res_mix)}",
        )

        # --write-auto cleanly upgrades legacy Chinese header to canonical English while preserving tail bytes bit-for-bit
        bom_crlf_raw = b"\xef\xbb\xbf" + adcr_baton_text.replace("\n", "\r\n").encode("utf-8")
        adcr_baton.write_bytes(bom_crlf_raw)
        tail_before = bom_crlf_raw.split(b"<!-- /AUTO -->", 1)[1]
        res_up = _run_cli(
            "--project-dir",
            str(adcr),
            "--write-auto",
            "--gpu01-info",
            "main@41c7d82 dirty=no",
        )
        _expect(res_up.returncode == 0, f"--write-auto upgrade failed:\n{_fmt_proc(res_up)}")
        upgraded_raw = adcr_baton.read_bytes()
        _expect(upgraded_raw.startswith(b"\xef\xbb\xbf"), "BOM must be preserved during English header upgrade")
        tail_after = upgraded_raw.split(b"<!-- /AUTO -->", 1)[1]
        _expect(tail_after == tail_before, "Tail bytes after <!-- /AUTO --> MUST be preserved bit-for-bit")
        first_upgraded_line = upgraded_raw.decode("utf-8-sig").splitlines()[0]
        _expect(
            first_upgraded_line.endswith(" (one-shot baton, <=50 lines)"),
            f"Upgraded header MUST use canonical English suffix, got: {first_upgraded_line!r}",
        )
        for flag in ("--lint", "--boot"):
            res_post = _run_cli("--project-dir", str(adcr), flag)
            _expect(res_post.returncode == 0, f"Post-upgrade {flag} failed:\n{_fmt_proc(res_post)}")

    def test_05_rules_and_core_skills_english_and_budget_gates(self) -> None:
        # 1. Zero CJK in all 11 updated rules and core skills
        for path in ENGLISH_RULES_AND_SKILLS:
            with self.subTest(english_only=path.relative_to(REPO_ROOT).as_posix()):
                _expect(path.is_file(), f"Missing expected rule/skill file: {path}")
                text = path.read_text(encoding="utf-8-sig")
                hits = _cjk_lines(text)
                _expect(hits == [], f"{path.relative_to(REPO_ROOT)} contains CJK characters: {hits!r}")

        # 2. Rule template budgets & v3.3.2 directives
        for name in ("GEMINI.template.md", "AGENTS.template.md"):
            text = (RULES_DIR / name).read_text(encoding="utf-8-sig")
            _expect(len(text) <= 3350, f"{name} exceeds 3,350 char budget ({len(text)} chars)")
            _expect("<PROJECTS_ROOT>/<project_slug>" in text, f"{name} missing <PROJECTS_ROOT>/<project_slug>")
            _expect(
                "English" in text and "ELI5" in text,
                f"{name} must specify English-Internal and ELI5 user-language external rule",
            )

        # 3. Kickoff SKILL.md and profiles
        kickoff_skill = (SKILLS_GEMINI / "kickoff" / "SKILL.md").read_text(encoding="utf-8-sig")
        _expect(len(kickoff_skill.splitlines()) <= 55, "kickoff/SKILL.md > 55 lines")
        _expect(len(kickoff_skill) <= 3800, "kickoff/SKILL.md > 3,800 chars")
        _expect("<PROJECTS_ROOT>/<project_slug>" in kickoff_skill, "kickoff/SKILL.md missing <PROJECTS_ROOT>/<project_slug>")
        _expect("ASCII" in kickoff_skill and "English" in kickoff_skill, "kickoff/SKILL.md missing ASCII slug & English rule")

        for prof_name, line_cap in (("software.md", 40), ("ai-agent.md", 40), ("ml-chem.md", 65)):
            prof_text = (SKILLS_GEMINI / "kickoff" / "profiles" / prof_name).read_text(encoding="utf-8-sig")
            _expect(len(prof_text.splitlines()) <= line_cap, f"kickoff/profiles/{prof_name} > {line_cap} lines")
            _expect(re.match(r"\A---\r?\n", prof_text) is None, f"kickoff/profiles/{prof_name} must not have frontmatter")
            _expect("--projects-root" in prof_text, f"kickoff/profiles/{prof_name} must use --projects-root")
            _expect("<PROJECTS_ROOT>" in prof_text, f"kickoff/profiles/{prof_name} must reference <PROJECTS_ROOT>")

        ml_kickoff = (SKILLS_GEMINI / "kickoff" / "profiles" / "ml-chem.md").read_text(encoding="utf-8-sig")
        _expect("pre-run prediction" in ml_kickoff.lower(), "kickoff/profiles/ml-chem.md missing 'pre-run prediction'")

        # 4. Handoff SKILL.md cold-boot prompt
        handoff_skill = (SKILLS_GEMINI / "handoff" / "SKILL.md").read_text(encoding="utf-8-sig")
        for tok in ("t3_thread_launch", "--boot", "ACCEPT", "REJECT", "ELI5"):
            _expect(tok in handoff_skill, f"handoff/SKILL.md missing cold-boot token {tok!r}")

        # 5. Reframe SKILL.md invariants
        reframe_skill = (SKILLS_GEMINI / "reframe" / "SKILL.md").read_text(encoding="utf-8-sig")
        _expect(re.match(r"\A---\r?\n.*?disable-model-invocation:\s*true\b.*?\r?\n---\r?\n", reframe_skill, re.DOTALL) is not None,
                "reframe/SKILL.md must preserve frontmatter with disable-model-invocation: true")
        _expect("/kickoff" in reframe_skill and "<NOTES_DIR>" in reframe_skill, "reframe/SKILL.md missing /kickoff or <NOTES_DIR>")

        # 6. Redteam ml-chem profile invariants
        ml_redteam = (SKILLS_GEMINI / "redteam" / "profiles" / "ml-chem.md").read_text(encoding="utf-8-sig")
        _expect(re.match(r"\A---\r?\n", ml_redteam) is None, "redteam/profiles/ml-chem.md must NOT have frontmatter")
        for tok in ("R1", "R2", "R3", "R4", "expkit record-audit", ML_REGEX, "<NOTES_DIR>", "<EXPKIT_VENV>"):
            _expect(tok in ml_redteam, f"redteam/profiles/ml-chem.md missing {tok!r}")
        _expect(
            re.search(r"train[-–—/ ]?eval", ml_redteam, re.IGNORECASE) is not None
            and re.search(r"tolerance", ml_redteam, re.IGNORECASE) is not None
            and re.search(r"QC\s*/\s*MD", ml_redteam) is not None,
            "redteam/profiles/ml-chem.md missing train-eval tolerance or QC/MD pointer",
        )

        # 7. Docs mention v3.3.2 --projects-root & ANTI_DRIFT_PROJECTS_ROOT
        for doc_rel in ("README.md", "docs/INSTALLATION.md"):
            doc_text = (REPO_ROOT / doc_rel).read_text(encoding="utf-8-sig")
            for tok in ("--projects-root", "ANTI_DRIFT_PROJECTS_ROOT"):
                _expect(tok in doc_text, f"{doc_rel} must document {tok!r}")

        # 8. Portable OSS check: extract_handoff_state.py must NOT hardcode Windows E:\ drive paths
        script_text = HANDOFF_SCRIPT.read_text(encoding="utf-8-sig")
        _expect(
            re.search(r"E:[\\/]", script_text) is None,
            "extract_handoff_state.py MUST NOT hardcode local E:\\ paths in OSS repo code",
        )

        # 9. protected_paths.py invariance & zero bare assert in new/modified Python files
        actual_sha = _sha256_bytes(PROTECTED_PATHS_FILE.read_bytes())
        _expect(
            actual_sha == EXPECTED_PROTECTED_PATHS_SHA256,
            f"protected_paths.py SHA-256 drifted: expected {EXPECTED_PROTECTED_PATHS_SHA256}, got {actual_sha}",
        )
        py_files = (
            HANDOFF_SCRIPT,
            Path(__file__).resolve(),
            TESTS_DIR / "test_handoff_redteam.py",
            TESTS_DIR / "test_v331_kickoff.py",
            TESTS_DIR / "test_two_layer_plan.py",
            REPO_ROOT / "local-guard" / "hooks" / "tests" / "test_v3_acceptance.py",
        )
        for py_file in py_files:
            found = _ast_bare_asserts(py_file)
            _expect(found == [], f"Bare assert statement(s) forbidden under -O in {py_file.name}: {found!r}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
