#!/usr/bin/env python3
"""Locked RED-first acceptance tests for Anti-Drift Harness v3.3-Slim."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parents[3]
SCRIPTS_DIR = TESTS_DIR.parent / "scripts"
VERIFY_RUNNER = SCRIPTS_DIR / "verify_runner.py"
HANDOFF_SCRIPT = SCRIPTS_DIR / "extract_handoff_state.py"
REDTEAM_DIR = REPO_ROOT / "skills" / "gemini" / "redteam"
RULES_DIR = REPO_ROOT / "rules"
STARTER_KIT_DIR = REPO_ROOT / "templates" / "starter-kit"
HOOKS_DIR = REPO_ROOT / "local-guard" / "hooks"
PROTECTED_PATHS_FILE = HOOKS_DIR / "protected_paths.py"

EXPECTED_PROTECTED_PATHS_SHA256 = "99edd1024a2e821a97e830751f12e26c656827172db64c86edec527fda342cc3"
UNIVERSAL_FLOOR_REGEX = r"contract\.json|frozen_paths|smoke_cmd|skip|xfail|mock|patch|default=|\.get\(|eval\("
ML_REGEX = (
    r"split|scaler|fit\(|mask|reduction|\.mean\(|\.sum\(|denom|fillna|"
    r"default=|\.get\(|errors=.coerce|dropna|drop_duplicates|unit|convert|seed|metric|eval\(|no_grad"
)
PHASE_HEADINGS = ("GOAL", "CONTEXT", "OUTPUT", "BOUNDARY", "VERIFY")
EXPECTED_STARTER_FILES = frozenset(
    {
        "contract.template.json",
        ".gitattributes",
        "src/app/__init__.py",
        "tests/acceptance/test_walking_skeleton.py",
        "PROGRESS.md",
        "README.md",
    }
)
FORBIDDEN_STARTER_FILES = ("PLAN.md", "AGENTS.md", "contract.json", "evals/README.md")

MASTER_PLAN = "01_Demo_Master_Plan.md"
P0_CARD = "Phase_0_Contract.md"
P1_CARD = "Phase_1_Contract.md"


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


def _load_module(name: str, path: Path):
    _expect(path.is_file(), f"Missing Python module: {path}")
    spec = importlib.util.spec_from_file_location(name, path)
    _expect(spec is not None and spec.loader is not None, f"Cannot load module spec for {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_bytes(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _write_text(path: Path, text: str) -> Path:
    return _write_bytes(path, text.encode("utf-8"))


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Fixture User",
        "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
        "GIT_COMMITTER_NAME": "Fixture User",
        "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    }
    proc = subprocess.run(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "user.name=Fixture User",
            "-c",
            "user.email=fixture@example.invalid",
            *args,
        ],
        cwd=repo,
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )
    _expect(proc.returncode == 0, f"git {args} failed in {repo}:\n{_fmt_proc(proc)}")
    return proc.stdout.strip()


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


def _run_runner(
    *args: str,
    cwd: Path,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-B", "-O", str(VERIFY_RUNNER), *args],
        cwd=cwd,
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=30.0,
        check=False,
    )


def _schema2_master_plan(*, s1_done: bool = True) -> str:
    mark = "x" if s1_done else " "
    return (
        "---\n"
        "title: Demo master plan\n"
        "plan_schema: 2\n"
        "plan_version: 1.0\n"
        "status: ACTIVE\n"
        "---\n\n"
        "# Demo master plan\n\n"
        "## 1. Global Constitution & Hard Anchors\n"
        "- Keep input manifest digests stable across verification and release.\n"
        "- Keep held-out samples sealed until final release evaluation.\n"
        "- Require execution-based verification receipts before phase archival.\n\n"
        "## 2. Coarse Phase Index & Go/No-Go Gates\n"
        "- Phase 0 verifies manifest checks; enter Phase 1 after Phase 0 receipt passes.\n\n"
        "## 3. Execution Checklist\n"
        f"- [{mark}] S1 @v1.0 deps=data card={P0_CARD} Run manifest verification suite\n"
        f"- [ ] S2 @v1.0 deps=model card={P1_CARD} Review release candidate\n"
    )


def _completed_phase_card(evidence_path: str) -> str:
    return (
        "---\n"
        "title: Phase 0 verification\n"
        "project_code: demo\n"
        "phase: 0\n"
        "plan_version: 1.0\n"
        "status: COMPLETED\n"
        f"parent_plan: ../{MASTER_PLAN}\n"
        "verify_exit_code: 0\n"
        f"verify_evidence: {evidence_path}\n"
        "---\n\n"
        "# Phase 0 verification\n\n"
        "## GOAL\nVerify manifest integrity before proceeding to Phase 1.\n\n"
        "## CONTEXT\nSource manifest inputs are frozen for this run.\n\n"
        "## OUTPUT\nEmit tamper-evident verification receipt.\n\n"
        "## BOUNDARY\nDo not modify held-out evaluation splits.\n\n"
        "## VERIFY\nRun the structured verification runner.\n\n"
        "```bash\n"
        "python -B -O verify_phase.py\n"
        "```\n"
    )


def _write_signed_receipt(path: Path, **overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "schema": "verify_receipt_v1",
        "git_head": None,
        "argv": [sys.executable, "-B", "-O", "verify_phase.py"],
        "red_argv": None,
        "exit_code": 0,
        "red_exit_code": None,
        "passed": True,
        "duration_ms": 12,
        "stdout_sha256": _sha256_bytes(b"ok\n"),
        "stderr_sha256": _sha256_bytes(b""),
        "tests_collected": None,
        "tests_passed": None,
        "tests_failed": None,
        "tests_errors": None,
    }
    body.update(overrides)
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    payload = dict(body)
    payload["receipt_sha256"] = _sha256_bytes(canonical)
    _write_text(path, json.dumps(payload, indent=2, sort_keys=True) + "\n")
    return payload


class TestV33Slim(unittest.TestCase):
    def setUp(self) -> None:
        self.sandbox = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_01_module1_redteam_skill_slim_and_domain_profiles(self) -> None:
        skill_path = REDTEAM_DIR / "SKILL.md"
        _expect(skill_path.is_file(), f"Missing redteam SKILL.md: {skill_path}")
        skill_text = skill_path.read_text(encoding="utf-8")
        lines = skill_text.splitlines()
        _expect(len(lines) <= 60, f"redteam/SKILL.md must be <= 60 lines, got {len(lines)}")
        _expect(len(skill_text) <= 4000, f"redteam/SKILL.md must be <= 4000 chars, got {len(skill_text)}")

        fm_match = re.match(r"\A---\r?\n(.*?)\r?\n---\r?\n", skill_text, re.DOTALL)
        _expect(fm_match is not None, "redteam/SKILL.md must keep YAML frontmatter")
        fm = fm_match.group(1)
        _expect(re.search(r"(?m)^name:\s*redteam\s*$", fm) is not None, f"Frontmatter missing name: redteam:\n{fm}")
        _expect(
            re.search(r"R1.{0,4}R4", fm) is not None and "auto" in fm.lower(),
            f"Frontmatter must preserve R1-R4 auto-activation wording:\n{fm}",
        )

        _expect(
            UNIVERSAL_FLOOR_REGEX in skill_text,
            f"redteam/SKILL.md missing §0.4 universal floor regex: {UNIVERSAL_FLOOR_REGEX}",
        )
        _expect(
            re.search(r"two-sided\s+anomaly\s+brake", skill_text, re.IGNORECASE) is not None
            and "UNEXPLAINED" in skill_text,
            "redteam/SKILL.md must document Two-Sided Anomaly Brake and UNEXPLAINED exit",
        )
        _expect(
            re.search(r"raw[- ]evidence", skill_text, re.IGNORECASE) is not None,
            "redteam/SKILL.md must include Raw-Evidence rule",
        )
        _expect(
            "SKILL.md" in skill_text
            and "relative" in skill_text.lower()
            and "parent" in skill_text.lower(),
            "redteam/SKILL.md must direct reading profiles relative to SKILL.md's parent directory",
        )
        for rel_profile in ("profiles/ml-chem.md", "profiles/software.md", "profiles/ai-agent.md"):
            _expect(rel_profile in skill_text, f"redteam/SKILL.md must route to {rel_profile}")

        profiles_dir = REDTEAM_DIR / "profiles"
        _expect(profiles_dir.is_dir(), f"Missing redteam profiles directory: {profiles_dir}")
        all_profile_files = [p for p in profiles_dir.rglob("*") if p.is_file()]
        for p in all_profile_files:
            _expect(
                p.name.casefold() != "skill.md",
                f"profiles/ must NOT contain any SKILL.md filename: {p}",
            )
            p_text = p.read_text(encoding="utf-8-sig")
            _expect(
                re.match(r"\A---\r?\n", p_text) is None,
                f"Profile {p.name} must NOT contain YAML frontmatter",
            )

        ml_path = profiles_dir / "ml-chem.md"
        sw_path = profiles_dir / "software.md"
        ai_path = profiles_dir / "ai-agent.md"
        for req in (ml_path, sw_path, ai_path):
            _expect(req.is_file(), f"Missing redteam profile: {req}")

        sw_lines = sw_path.read_text(encoding="utf-8").splitlines()
        ai_lines = ai_path.read_text(encoding="utf-8").splitlines()
        _expect(len(sw_lines) <= 45, f"profiles/software.md must be <= 45 lines, got {len(sw_lines)}")
        _expect(len(ai_lines) <= 50, f"profiles/ai-agent.md must be <= 50 lines, got {len(ai_lines)}")

        ml_text = ml_path.read_text(encoding="utf-8")
        for gate in ("R1", "R2", "R3", "R4"):
            _expect(re.search(rf"\b{gate}\b", ml_text) is not None, f"profiles/ml-chem.md missing {gate}")
        _expect("expkit record-audit" in ml_text, "profiles/ml-chem.md must preserve expkit record-audit")
        _expect(ML_REGEX in ml_text, f"profiles/ml-chem.md must preserve exact ML regex: {ML_REGEX}")
        _expect(
            re.search(r"train[-–—/ ]?eval", ml_text, re.IGNORECASE) is not None
            and re.search(r"tolerance", ml_text, re.IGNORECASE) is not None,
            "profiles/ml-chem.md must include train-eval tolerance pointer",
        )
        _expect(
            re.search(r"QC\s*/\s*MD", ml_text) is not None,
            "profiles/ml-chem.md must include QC/MD sanity pointer",
        )

    def test_02_module2_phase_contract_and_rule_templates(self) -> None:
        pc_path = RULES_DIR / "PHASE_CONTRACT.template.md"
        _expect(pc_path.is_file(), f"Missing {pc_path}")
        pc_text = pc_path.read_text(encoding="utf-8-sig")
        pc_lines = pc_text.splitlines()
        _expect(len(pc_lines) <= 60, f"PHASE_CONTRACT.template.md must be <= 60 lines, got {len(pc_lines)}")
        headings = tuple(re.findall(r"(?m)^##[ \t]+([^\n]+)$", pc_text))
        _expect(headings == PHASE_HEADINGS, f"Expected H2s {PHASE_HEADINGS!r}, got {headings!r}")
        _expect(
            "### Surprises & Discoveries" not in pc_text,
            "PHASE_CONTRACT.template.md must remove ### Surprises & Discoveries",
        )
        for token in (
            "PROGRESS.md",
            "DONE",
            "INCOMPLETE",
            "BLOCKED",
            "--verify-blocked",
            "phases/completed/",
            "verify_exit_code",
            "verify_evidence",
        ):
            _expect(token in pc_text, f"PHASE_CONTRACT.template.md missing {token!r}")

        agents_path = RULES_DIR / "AGENTS.template.md"
        gemini_path = RULES_DIR / "GEMINI.template.md"
        agents_locked = (
            "01_*_Master_Plan.md",
            "phases/",
            "Trust locked tests over docs for facts",
            "Redlines, anchors, gates, BOUNDARY are never stale",
            "release/*",
            "merge --ff-only",
        )
        gemini_locked = (
            "01_*_Master_Plan.md",
            "phases/",
            "release/*",
            "merge --ff-only",
        )
        for path, locked_tokens in ((agents_path, agents_locked), (gemini_path, gemini_locked)):
            with self.subTest(template=path.name):
                _expect(path.is_file(), f"Missing {path}")
                text = path.read_text(encoding="utf-8-sig")
                _expect(
                    len(text) <= 4000,
                    f"{path.name} must be <= 4000 chars (English fidelity cap), got {len(text)}",
                )
                for tok in locked_tokens:
                    _expect(tok in text, f"{path.name} missing locked substring {tok!r}")
                for state in ("DONE", "INCOMPLETE", "BLOCKED"):
                    _expect(state in text, f"{path.name} missing 3-state exit token {state!r}")
                _expect(
                    re.search(r"two-sided\s+anomaly\s+brake", text, re.IGNORECASE) is not None,
                    f"{path.name} missing Two-Sided Anomaly Brake",
                )
                _expect(
                    re.search(r"dev/\*|exp/\*", text) is not None
                    and re.search(r"control[- ]plane", text, re.IGNORECASE) is not None
                    and re.search(r"auto[- ]?push", text, re.IGNORECASE) is not None,
                    f"{path.name} missing 3-Tier Merge Rule (dev/*/exp/*, control-plane, no auto-push)",
                )

    def test_03_module3_handoff_2tier_contract_sha256(self) -> None:
        repo = self.sandbox / "handoff_2tier"
        repo.mkdir()
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "core.autocrlf", "false")

        _write_text(repo / ".gitignore", "logs/\n")
        _write_text(repo / "AGENTS.md", "# Demo project rules\nKeep held-out splits sealed.\n")
        _write_text(repo / MASTER_PLAN, _schema2_master_plan(s1_done=True))
        _write_text(repo / "verify_phase.py", "print('ok')\n")
        _write_text(repo / "phases" / "completed" / P0_CARD, _completed_phase_card("logs/VERIFY_RECEIPT.json"))

        v1_lf = b'{\n  "claim_id": "CLM-V1"\n}\n'
        v1_crlf = v1_lf.replace(b"\n", b"\r\n")
        v2_lf = b'{\n  "claim_id": "CLM-V2"\n}\n'
        _write_bytes(repo / "contract.json", v1_lf)

        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "commit v1 contract")
        sha_v1 = _git(repo, "rev-parse", "HEAD")

        receipt_path = repo / "logs" / "VERIFY_RECEIPT.json"

        # Pass Path 1a: disk contract.json exact LF match
        _write_signed_receipt(receipt_path, git_head=sha_v1, contract_sha256=_sha256_bytes(v1_lf))
        wa = _run_handoff(repo, "--write-auto", "--gpu01-info", "N/A-local-only")
        _expect(wa.returncode == 0, f"--write-auto failed on LF match:\n{_fmt_proc(wa)}")
        lint_lf = _run_handoff(repo, "--lint")
        _expect(lint_lf.returncode == 0, f"Pass Path 1 (LF) MUST pass:\n{_fmt_proc(lint_lf)}")

        # Pass Path 1b: disk LF vs receipt CRLF sha256 (LF/CRLF normalized)
        _write_signed_receipt(receipt_path, git_head=sha_v1, contract_sha256=_sha256_bytes(v1_crlf))
        lint_crlf1 = _run_handoff(repo, "--lint")
        _expect(lint_crlf1.returncode == 0, f"Pass Path 1 (disk LF, receipt CRLF) MUST pass:\n{_fmt_proc(lint_crlf1)}")

        # Pass Path 1c: disk CRLF vs receipt LF sha256 (separate clean repo)
        repo_crlf = self.sandbox / "handoff_2tier_crlf"
        repo_crlf.mkdir()
        _git(repo_crlf, "init", "-b", "main")
        _git(repo_crlf, "config", "core.autocrlf", "false")
        _write_text(repo_crlf / ".gitignore", "logs/\n")
        _write_text(repo_crlf / "AGENTS.md", "# Demo project rules\nKeep held-out splits sealed.\n")
        _write_text(repo_crlf / MASTER_PLAN, _schema2_master_plan(s1_done=True))
        _write_text(repo_crlf / "verify_phase.py", "print('ok')\n")
        _write_text(repo_crlf / "phases" / "completed" / P0_CARD, _completed_phase_card("logs/VERIFY_RECEIPT.json"))
        _write_bytes(repo_crlf / "contract.json", v1_crlf)
        _git(repo_crlf, "add", ".")
        _git(repo_crlf, "commit", "-m", "commit v1 crlf contract")
        sha_crlf = _git(repo_crlf, "rev-parse", "HEAD")
        _write_signed_receipt(
            repo_crlf / "logs" / "VERIFY_RECEIPT.json",
            git_head=sha_crlf,
            contract_sha256=_sha256_bytes(v1_lf),
        )
        wa_crlf = _run_handoff(repo_crlf, "--write-auto", "--gpu01-info", "N/A-local-only")
        _expect(wa_crlf.returncode == 0, f"--write-auto failed on CRLF repo:\n{_fmt_proc(wa_crlf)}")
        lint_crlf2 = _run_handoff(repo_crlf, "--lint")
        _expect(lint_crlf2.returncode == 0, f"Pass Path 1 (disk CRLF, receipt LF) MUST pass:\n{_fmt_proc(lint_crlf2)}")

        # v3.2 backward compat: receipt WITHOUT contract_sha256 still passes when contract.json exists
        _write_signed_receipt(receipt_path, git_head=sha_v1)
        lint_v32 = _run_handoff(repo, "--lint")
        _expect(lint_v32.returncode == 0, f"v3.2 receipt without contract_sha256 MUST pass:\n{_fmt_proc(lint_v32)}")

        # Pass Path 2: historical archived card after contract.json updated in a later commit
        _write_bytes(repo / "contract.json", v2_lf)
        _git(repo, "add", "contract.json")
        _git(repo, "commit", "-m", "update contract to v2")
        wa_v2 = _run_handoff(repo, "--write-auto", "--gpu01-info", "N/A-local-only")
        _expect(wa_v2.returncode == 0, f"--write-auto failed after v2 commit:\n{_fmt_proc(wa_v2)}")
        _write_signed_receipt(receipt_path, git_head=sha_v1, contract_sha256=_sha256_bytes(v1_lf))
        lint_hist = _run_handoff(repo, "--lint")
        _expect(
            lint_hist.returncode == 0,
            f"Pass Path 2 (historical ancestor git_head:contract.json) MUST pass:\n{_fmt_proc(lint_hist)}",
        )

        # Create a non-ancestor forged commit on a side orphan branch
        forged_bytes = b'{\n  "claim_id": "FORGED"\n}\n'
        _git(repo, "checkout", "--orphan", "side-forged")
        _write_bytes(repo / "contract.json", forged_bytes)
        _git(repo, "add", "contract.json")
        _git(repo, "commit", "-m", "forged non-ancestor commit")
        forged_sha = _git(repo, "rev-parse", "HEAD")
        _git(repo, "checkout", "-f", "main")

        # Negative cases -> UNVERIFIED_COMPLETED_PHASE_CARD
        neg_cases: list[tuple[str, dict[str, object]]] = [
            ("mismatched_contract_sha256", {"git_head": sha_v1, "contract_sha256": "0" * 64}),
            (
                "non_ancestor_forged_git_head",
                {"git_head": forged_sha, "contract_sha256": _sha256_bytes(forged_bytes)},
            ),
            ("uppercase_contract_sha256", {"git_head": sha_v1, "contract_sha256": _sha256_bytes(v2_lf).upper()}),
            ("short_contract_sha256", {"git_head": sha_v1, "contract_sha256": _sha256_bytes(v2_lf)[:32]}),
            (
                "invalid_inputs_traversal",
                {"git_head": sha_v1, "contract_sha256": _sha256_bytes(v2_lf), "inputs": {"../escape.txt": "a" * 64}},
            ),
            (
                "invalid_inputs_bad_sha",
                {"git_head": sha_v1, "contract_sha256": _sha256_bytes(v2_lf), "inputs": {"ok.txt": "NOT_HEX"}},
            ),
            (
                "invalid_artifacts_abs_path",
                {"git_head": sha_v1, "contract_sha256": _sha256_bytes(v2_lf), "artifacts": {"/abs/out.txt": "b" * 64}},
            ),
            (
                "invalid_artifacts_non_dict",
                {"git_head": sha_v1, "contract_sha256": _sha256_bytes(v2_lf), "artifacts": ["out.txt"]},
            ),
            (
                "git_clean_false",
                {"git_head": sha_v1, "contract_sha256": _sha256_bytes(v2_lf), "git_clean": False},
            ),
        ]
        for label, overrides in neg_cases:
            with self.subTest(negative_case=label):
                _write_signed_receipt(receipt_path, **overrides)
                res = _run_handoff(repo, "--lint")
                _expect(
                    res.returncode != 0 and "UNVERIFIED_COMPLETED_PHASE_CARD" in res.stderr,
                    f"{label} MUST fail with UNVERIFIED_COMPLETED_PHASE_CARD:\n{_fmt_proc(res)}",
                )

    def test_04_module6_starter_kit_files_and_protected_paths_invariants(self) -> None:
        _expect(STARTER_KIT_DIR.is_dir(), f"Missing templates/starter-kit directory: {STARTER_KIT_DIR}")
        actual_files = {
            p.relative_to(STARTER_KIT_DIR).as_posix()
            for p in STARTER_KIT_DIR.rglob("*")
            if p.is_file()
        }
        _expect(
            actual_files == EXPECTED_STARTER_FILES,
            f"starter-kit must have exact 6 files {sorted(EXPECTED_STARTER_FILES)}, got {sorted(actual_files)}",
        )
        for forbidden in FORBIDDEN_STARTER_FILES:
            _expect(
                not (STARTER_KIT_DIR / forbidden).exists(),
                f"Forbidden file MUST NOT exist in starter-kit: {forbidden}",
            )

        readme_text = (STARTER_KIT_DIR / "README.md").read_text(encoding="utf-8")
        readme_lines = readme_text.splitlines()
        _expect(len(readme_lines) <= 20, f"starter-kit/README.md must be <= 20 lines, got {len(readme_lines)}")
        for tok in ("--init", "--gpu01-info N/A-local-only", "baseline/", "--write-auto", "--lint"):
            _expect(tok in readme_text, f"starter-kit/README.md missing Day-1 token {tok!r}")

        contract_tpl = json.loads((STARTER_KIT_DIR / "contract.template.json").read_text(encoding="utf-8"))
        _expect(contract_tpl.get("locked") is False, f"contract.template.json must have locked=false: {contract_tpl!r}")
        _expect(
            contract_tpl.get("anchor_type") == "local_baseline",
            f"contract.template.json must have anchor_type='local_baseline': {contract_tpl!r}",
        )

        pp = _load_module("protected_paths_v33", PROTECTED_PATHS_FILE)
        _expect(
            pp.touches_protected_path(["pyproject.toml"], contract_tpl) == (False, []),
            "starter-kit contract must leave pyproject.toml unprotected",
        )
        _expect(
            pp.touches_protected_path(["tests/unit/test_x.py"], contract_tpl) == (False, []),
            "starter-kit contract must leave tests/unit/test_x.py unprotected",
        )
        hit_acc, _ = pp.touches_protected_path(["tests/acceptance/test_walking_skeleton.py"], contract_tpl)
        _expect(hit_acc is True, "starter-kit contract MUST protect tests/acceptance/test_walking_skeleton.py")
        hit_src, _ = pp.touches_protected_path(["src/app/__init__.py"], contract_tpl)
        _expect(hit_src is True, "starter-kit contract MUST protect src/app/__init__.py")

    def test_05_module6_starter_kit_e2e_baseline_anchor_and_verify_runner(self) -> None:
        _expect(STARTER_KIT_DIR.is_dir(), f"Missing templates/starter-kit directory: {STARTER_KIT_DIR}")
        tmp_repo = self.sandbox / "starter_e2e"
        shutil.copytree(STARTER_KIT_DIR, tmp_repo)
        _git(tmp_repo, "init", "-b", "main")

        tpl = json.loads((tmp_repo / "contract.template.json").read_text(encoding="utf-8"))
        tpl["locked"] = True
        _write_text(tmp_repo / "contract.json", json.dumps(tpl, indent=2) + "\n")
        _git(tmp_repo, "add", ".")
        _git(tmp_repo, "commit", "-m", "v0 starter baseline")
        _git(tmp_repo, "tag", "-a", "baseline/demo/v0", "-m", "v0")

        py_dirs = [str(Path(sys.executable).parent), str(Path(sys.executable).resolve().parent)]
        old_path = os.environ.get("PATH", "")
        new_path = os.pathsep.join([*dict.fromkeys(py_dirs), old_path])

        ba = _load_module("baseline_anchor_v33", HOOKS_DIR / "baseline_anchor.py")
        with patch.dict(os.environ, {"PATH": new_path}):
            anchor_res = ba.verify_baseline_anchor(tmp_repo, run_smoke=True)

        _expect(
            anchor_res.get("ok") is True
            and anchor_res.get("status") == "PASS"
            and anchor_res.get("probe") == "pass"
            and anchor_res.get("anchor_type") == "local_baseline"
            and anchor_res.get("anchor_comparable") is True,
            f"starter-kit E2E verify_baseline_anchor failed: {anchor_res!r}",
        )

        receipt = tmp_repo / "logs" / "VERIFY_RECEIPT.json"
        run_res = _run_runner(
            "--cwd",
            str(tmp_repo),
            "--output",
            str(receipt),
            "--argv-json",
            json.dumps([sys.executable, "-B", "-O", "-m", "unittest", "discover", "-s", "tests/acceptance/"]),
            cwd=tmp_repo,
            extra_env={"PATH": new_path},
        )
        _expect(run_res.returncode == 0 and receipt.is_file(), f"starter-kit verify_runner failed:\n{_fmt_proc(run_res)}")
        data = json.loads(receipt.read_text(encoding="utf-8"))
        expected_csha = _sha256_bytes((tmp_repo / "contract.json").read_bytes())
        _expect(
            data.get("passed") is True and data.get("contract_sha256") == expected_csha,
            f"starter-kit receipt must auto-bind contract_sha256={expected_csha}, got {data!r}",
        )

        ver_res = _run_runner(
            "--cwd",
            str(tmp_repo),
            "--verify-receipt",
            str(receipt),
            "--bind-contract",
            cwd=tmp_repo,
        )
        _expect(
            ver_res.returncode == 0,
            f"starter-kit --verify-receipt --bind-contract MUST exit 0:\n{_fmt_proc(ver_res)}",
        )

    def test_06_boundary_invariants(self) -> None:
        actual_sha = _sha256_bytes(PROTECTED_PATHS_FILE.read_bytes())
        _expect(
            actual_sha == EXPECTED_PROTECTED_PATHS_SHA256,
            f"protected_paths.py SHA-256 drifted: expected {EXPECTED_PROTECTED_PATHS_SHA256}, got {actual_sha}",
        )
        _expect(
            not (SCRIPTS_DIR / "provenance_check.py").exists(),
            "provenance_check.py MUST NOT exist in skills/gemini/handoff/scripts/",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
