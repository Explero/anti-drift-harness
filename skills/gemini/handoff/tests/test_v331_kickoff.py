#!/usr/bin/env python3
"""Locked RED-first acceptance tests for Anti-Drift Harness v3.3.1 (/kickoff & --init sync)."""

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
SKILLS_GEMINI = REPO_ROOT / "skills" / "gemini"
CHEM_SHARPEN_DIR = SKILLS_GEMINI / "chem-sharpen"
KICKOFF_DIR = SKILLS_GEMINI / "kickoff"
KICKOFF_SKILL = KICKOFF_DIR / "SKILL.md"
KICKOFF_PROFILES_DIR = KICKOFF_DIR / "profiles"
PROTECTED_PATHS_FILE = REPO_ROOT / "local-guard" / "hooks" / "protected_paths.py"

EXPECTED_PROTECTED_PATHS_SHA256 = "99edd1024a2e821a97e830751f12e26c656827172db64c86edec527fda342cc3"
PHASE_HEADINGS = ("GOAL", "CONTEXT", "OUTPUT", "BOUNDARY", "VERIFY")
EXPECTED_PROFILES = frozenset({"software.md", "ai-agent.md", "ml-chem.md"})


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


def _run_handoff(proj: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    return subprocess.run(
        [sys.executable, "-B", "-O", str(HANDOFF_SCRIPT), "--project-dir", str(proj), *args],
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


class TestV331KickoffAndInitSync(unittest.TestCase):
    def setUp(self) -> None:
        self.sandbox = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_01_kickoff_skill_structure_frontmatter_and_routing(self) -> None:
        _expect(
            not CHEM_SHARPEN_DIR.exists(),
            f"Legacy directory skills/gemini/chem-sharpen MUST be removed: {CHEM_SHARPEN_DIR}",
        )
        _expect(KICKOFF_SKILL.is_file(), f"Missing kickoff SKILL.md: {KICKOFF_SKILL}")

        skill_text = KICKOFF_SKILL.read_text(encoding="utf-8-sig")
        lines = skill_text.splitlines()
        _expect(len(lines) <= 55, f"kickoff/SKILL.md must be <= 55 lines, got {len(lines)}")
        _expect(len(skill_text) <= 4200, f"kickoff/SKILL.md must be <= 4200 chars, got {len(skill_text)}")

        fm_match = re.match(r"\A---\r?\n(.*?)\r?\n---\r?\n", skill_text, re.DOTALL)
        _expect(fm_match is not None, "kickoff/SKILL.md must have valid YAML frontmatter")
        fm = fm_match.group(1)
        _expect(re.search(r"(?m)^name:\s*kickoff\s*$", fm) is not None, f"Frontmatter missing name: kickoff:\n{fm}")
        _expect(
            re.search(r"(?m)^disable-model-invocation:\s*true\s*$", fm) is not None,
            f"Frontmatter missing disable-model-invocation: true:\n{fm}",
        )
        _expect(re.search(r"(?m)^description:\s*\S", fm) is not None, f"Frontmatter missing description:\n{fm}")

        _expect(
            "SKILL.md" in skill_text
            and "relative" in skill_text.lower()
            and "parent" in skill_text.lower(),
            "kickoff/SKILL.md must route profiles relative to SKILL.md's parent directory",
        )
        for rel_profile in ("profiles/software.md", "profiles/ai-agent.md", "profiles/ml-chem.md"):
            _expect(rel_profile in skill_text, f"kickoff/SKILL.md must route to {rel_profile}")

        for tok in (
            "--init",
            "plan_schema: 2",
            "Phase_0_Contract.md",
            "Threat Model",
            "PROGRESS.md",
            "contract.json",
            "verify_runner.py",
            "DEAD_ENDS.md",
            "/reframe",
            "/paper",
            "/sharpen",
        ):
            _expect(tok in skill_text, f"kickoff/SKILL.md missing universal framing/close-out token {tok!r}")

        _expect(
            re.search(r"2[-–—]3", skill_text) is not None,
            "kickoff/SKILL.md must cap irreversible strategic questions at 2-3 / 2–3",
        )

    def test_02_kickoff_domain_profiles_and_lossless_ml_chem(self) -> None:
        _expect(KICKOFF_PROFILES_DIR.is_dir(), f"Missing kickoff profiles directory: {KICKOFF_PROFILES_DIR}")
        all_files = [p for p in KICKOFF_PROFILES_DIR.rglob("*") if p.is_file()]
        actual_names = {p.relative_to(KICKOFF_PROFILES_DIR).as_posix() for p in all_files}
        _expect(
            actual_names == EXPECTED_PROFILES,
            f"Expected exact profiles {sorted(EXPECTED_PROFILES)}, got {sorted(actual_names)}",
        )

        for p in all_files:
            _expect(p.name.casefold() != "skill.md", f"profiles/ MUST NOT contain any SKILL.md filename: {p}")
            text = p.read_text(encoding="utf-8-sig")
            _expect(
                re.match(r"\A---\r?\n", text) is None,
                f"Profile {p.name} MUST NOT contain YAML frontmatter",
            )

        sw_text = (KICKOFF_PROFILES_DIR / "software.md").read_text(encoding="utf-8-sig")
        ai_text = (KICKOFF_PROFILES_DIR / "ai-agent.md").read_text(encoding="utf-8-sig")
        ml_text = (KICKOFF_PROFILES_DIR / "ml-chem.md").read_text(encoding="utf-8-sig")

        _expect(len(sw_text.splitlines()) <= 40, f"profiles/software.md must be <= 40 lines, got {len(sw_text.splitlines())}")
        _expect(len(ai_text.splitlines()) <= 40, f"profiles/ai-agent.md must be <= 40 lines, got {len(ai_text.splitlines())}")
        _expect(len(ml_text.splitlines()) <= 65, f"profiles/ml-chem.md must be <= 65 lines, got {len(ml_text.splitlines())}")

        for tok in (
            "N/A-local-only",
            "starter-kit",
            "baseline/",
            "DoD-1",
            "DoD-2",
            "verify_runner.py",
            "VERIFY_RECEIPT.json",
            "--verify-blocked",
            "DONE",
            "INCOMPLETE",
            "BLOCKED",
        ):
            _expect(tok in sw_text, f"profiles/software.md missing required token {tok!r}")

        for tok in (
            "N/A-local-only",
            "n_eval",
            "pass@1",
            "DONE",
            "INCOMPLETE",
            "BLOCKED",
            "--verify-blocked",
            "verify_runner.py",
            "VERIFY_RECEIPT.json",
        ):
            _expect(tok in ai_text, f"profiles/ai-agent.md missing required token {tok!r}")

        for tok in (
            "expkit freeze",
            "PREMISE_STALL",
            "DEAD_ENDS.md",
            "/paper",
            "DRFP",
            "Morgan",
            "test_split",
            "expkit init-project",
            "expkit launch --stage scout",
            "32",
            "pre-run prediction",
            "<NOTES_DIR>",
            "claim_id",
            "core_e2e_goal",
            "domain_redlines",
            "min_clusters",
            "alpha",
            "passes: false",
            "locked/",
            "plan_version",
            "--lint",
            "--gpu01-info",
        ):
            _expect(tok in ml_text, f"profiles/ml-chem.md missing migrated clause token {tok!r}")

        _expect(
            re.search(r"extract_handoff_state\.py[^\n]*--init[^\n]*--gpu01-info", ml_text) is not None,
            "profiles/ml-chem.md MUST explicitly pass --gpu01-info on extract_handoff_state.py --init",
        )

    def test_03_cross_references_updated(self) -> None:
        targets = (
            SKILLS_GEMINI / "reframe" / "SKILL.md",
            SKILLS_GEMINI / "sharpen" / "SKILL.md",
            SKILLS_GEMINI / "handoff" / "SKILL.md",
            REPO_ROOT / "README.md",
        )
        for path in targets:
            with self.subTest(file=path.relative_to(REPO_ROOT).as_posix()):
                _expect(path.is_file(), f"Missing expected reference file: {path}")
                text = path.read_text(encoding="utf-8-sig")
                _expect(
                    "chem-sharpen" not in text.lower(),
                    f"{path.relative_to(REPO_ROOT)} still references chem-sharpen",
                )
                _expect(
                    "/kickoff" in text,
                    f"{path.relative_to(REPO_ROOT)} must reference /kickoff",
                )

        reframe_text = (SKILLS_GEMINI / "reframe" / "SKILL.md").read_text(encoding="utf-8-sig")
        _expect("<NOTES_DIR>" in reframe_text, "reframe/SKILL.md must preserve <NOTES_DIR> placeholder")

        handoff_text = (SKILLS_GEMINI / "handoff" / "SKILL.md").read_text(encoding="utf-8-sig")
        for tok in ("v3.3-Slim", "PROGRESS.md", "--verify-blocked", "contract_sha256"):
            _expect(tok in handoff_text, f"handoff/SKILL.md missing {tok!r}")

        readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8-sig")
        for tok in ("kickoff/", "templates/starter-kit/", "v3.3-Slim"):
            _expect(tok in readme_text, f"README.md missing {tok!r}")

    def test_04_init_local_mode_v33_slim_alignment(self) -> None:
        proj = self.sandbox / "local_demo"
        init_res = _run_handoff(proj, "--init", "Demo")
        _expect(init_res.returncode == 0, f"--init Demo failed:\n{_fmt_proc(init_res)}")

        master_text = (proj / "01_Demo_Master_Plan.md").read_text(encoding="utf-8-sig")
        _expect(
            "Research Master Plan" not in master_text and "\u7814\u7a76\u7acb\u9879" not in master_text,
            f"Local-mode Master Plan must use domain-neutral title:\n{master_text}",
        )
        _expect("title: Demo Master Plan" in master_text, "Local-mode Master Plan missing domain-neutral title")
        _expect(len(master_text.splitlines()) <= 35, f"Local-mode Master Plan > 35 lines: {len(master_text.splitlines())}")
        _expect("plan_schema: 2" in master_text and "plan_version: 1.0" in master_text, "Master Plan missing schema/version")

        agents_text = (proj / "AGENTS.md").read_text(encoding="utf-8-sig")
        for tok in ("PROGRESS.md", "DONE", "INCOMPLETE", "BLOCKED", "--verify-blocked", "UNEXPLAINED", "merge --ff-only"):
            _expect(tok in agents_text, f"Local-mode AGENTS.md missing {tok!r}")

        card_text = (proj / "phases" / "Phase_0_Contract.md").read_text(encoding="utf-8-sig")
        _expect(len(card_text.splitlines()) <= 55, f"Phase_0_Contract.md > 55 lines: {len(card_text.splitlines())}")
        headings = tuple(re.findall(r"(?m)^##[ \t]+([^\n]+)$", card_text))
        _expect(headings == PHASE_HEADINGS, f"Expected H2s {PHASE_HEADINGS!r}, got {headings!r}")
        for tok in (
            "project_code: demo",
            "phase: 0",
            "status: DRAFT",
            "PROGRESS.md",
            "DONE",
            "INCOMPLETE",
            "BLOCKED",
            "--verify-blocked",
            "### Threat Model & Non-Goals",
            "verify_runner.py",
            "phases/completed/",
            "verify_exit_code",
            "verify_evidence",
        ):
            _expect(tok in card_text, f"Local-mode Phase_0_Contract.md missing {tok!r}")

        for flag in ("--lint", "--boot"):
            res = _run_handoff(proj, flag)
            _expect(res.returncode == 0, f"Local-mode {flag} failed:\n{_fmt_proc(res)}")

    def test_05_init_remote_gpu01_mode_alignment(self) -> None:
        proj = self.sandbox / "remote_demo"
        init_res = _run_handoff(proj, "--init", "Demo", "--gpu01-info", "feat/a@76219ff dirty=no")
        _expect(init_res.returncode == 0, f"--init Demo (remote) failed:\n{_fmt_proc(init_res)}")

        master_text = (proj / "01_Demo_Master_Plan.md").read_text(encoding="utf-8-sig")
        _expect(len(master_text.splitlines()) <= 35, f"Remote-mode Master Plan > 35 lines: {len(master_text.splitlines())}")
        for tok in ("Research Master Plan", "expkit freeze", "DATASET_CARD"):
            _expect(tok in master_text, f"Remote-mode Master Plan must preserve {tok!r}")

        agents_text = (proj / "AGENTS.md").read_text(encoding="utf-8-sig")
        for tok in (
            "gpu01",
            "PROGRESS.md",
            "DONE",
            "INCOMPLETE",
            "BLOCKED",
            "--verify-blocked",
            "UNEXPLAINED",
            "merge --ff-only",
        ):
            _expect(tok in agents_text, f"Remote-mode AGENTS.md missing {tok!r}")

        card_text = (proj / "phases" / "Phase_0_Contract.md").read_text(encoding="utf-8-sig")
        _expect(len(card_text.splitlines()) <= 55, f"Remote-mode Phase_0_Contract.md > 55 lines: {len(card_text.splitlines())}")
        for tok in (
            "project_code: demo",
            "phase: 0",
            "status: DRAFT",
            "PROGRESS.md",
            "DONE",
            "INCOMPLETE",
            "BLOCKED",
            "--verify-blocked",
            "### Threat Model & Non-Goals",
            "verify_runner.py",
            "phases/completed/",
            "verify_exit_code",
            "verify_evidence",
        ):
            _expect(tok in card_text, f"Remote-mode Phase_0_Contract.md missing {tok!r}")

        for flag in ("--lint", "--boot"):
            res = _run_handoff(proj, flag)
            _expect(res.returncode == 0, f"Remote-mode {flag} failed:\n{_fmt_proc(res)}")

    def test_06_phase0_promotion_negative_and_positive(self) -> None:
        proj = self.sandbox / "promote_demo"
        init_res = _run_handoff(proj, "--init", "Demo")
        _expect(init_res.returncode == 0, f"--init Demo failed:\n{_fmt_proc(init_res)}")

        card_path = proj / "phases" / "Phase_0_Contract.md"
        scaffold = card_path.read_text(encoding="utf-8-sig")

        # Negative probe: blindly flipping DRAFT -> ACTIVE without filling TODOs or uncommenting VERIFY MUST fail
        blind_active = scaffold.replace("status: DRAFT", "status: ACTIVE", 1)
        _expect(blind_active != scaffold, "Scaffolded Phase_0_Contract.md must contain status: DRAFT")
        card_path.write_text(blind_active, encoding="utf-8")
        neg_lint = _run_handoff(proj, "--lint")
        _expect(
            neg_lint.returncode != 0
            and "PHASE_CARD_EMPTY_SECTION" in neg_lint.stderr
            and "PHASE_CARD_NO_EXECUTABLE_VERIFY" in neg_lint.stderr,
            f"Blind DRAFT->ACTIVE promotion MUST fail with both empty section and no executable verify:\n{_fmt_proc(neg_lint)}",
        )

        # Positive probe: fill TODO lines, uncomment verify_runner.py command, and set ACTIVE
        filled_lines: list[str] = []
        todo_replaced = 0
        uncommented = 0
        for line in scaffold.splitlines():
            if line.strip() == "status: DRAFT":
                filled_lines.append("status: ACTIVE")
            elif re.match(r"^[ \t]*(?:[-*+][ \t]+)?TODO:", line):
                todo_replaced += 1
                filled_lines.append(f"Concrete Phase 0 requirement item {todo_replaced} verified against contract.json.")
            elif re.match(r"^[ \t]*#[ \t]*python\b.*verify_runner\.py", line):
                uncommented += 1
                filled_lines.append(re.sub(r"^([ \t]*)#[ \t]*", r"\1", line, count=1))
            else:
                filled_lines.append(line)

        _expect(todo_replaced >= 4, f"Expected >= 4 TODO lines replaced in scaffold, got {todo_replaced}")
        _expect(uncommented >= 1, "Expected commented verify_runner.py example in scaffold to uncomment")

        card_path.write_text("\n".join(filled_lines) + "\n", encoding="utf-8")
        subprocess.run(["git", "add", "--", "phases/Phase_0_Contract.md"], cwd=proj, check=True)
        subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
             "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
             "commit", "-m", "Promote Phase 0"],
            cwd=proj, check=True, capture_output=True,
        )
        wa = _run_handoff(proj, "--write-auto", "--gpu01-info", "N/A-local-only")
        _expect(wa.returncode == 0, f"--write-auto failed after Phase 0 promotion:\n{_fmt_proc(wa)}")

        for flag in ("--lint", "--boot"):
            res = _run_handoff(proj, flag)
            _expect(res.returncode == 0, f"Promoted Phase 0 {flag} failed:\n{_fmt_proc(res)}")
            norm_out = res.stdout.replace("\\", "/")
            _expect(
                "active_card=phases/Phase_0_Contract.md (ACTIVE)" in norm_out,
                f"{flag} stdout must report 'active_card=phases/Phase_0_Contract.md (ACTIVE)':\n{norm_out}",
            )

    def test_07_boundary_invariants_and_zero_bare_asserts(self) -> None:
        actual_sha = _sha256_bytes(PROTECTED_PATHS_FILE.read_bytes())
        _expect(
            actual_sha == EXPECTED_PROTECTED_PATHS_SHA256,
            f"protected_paths.py SHA-256 drifted: expected {EXPECTED_PROTECTED_PATHS_SHA256}, got {actual_sha}",
        )
        for py_file in (Path(__file__).resolve(), HANDOFF_SCRIPT):
            found = _ast_bare_asserts(py_file)
            _expect(found == [], f"Bare assert statement(s) forbidden under -O: {found!r}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
