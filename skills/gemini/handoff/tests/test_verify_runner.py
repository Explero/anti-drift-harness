#!/usr/bin/env python3
"""Locked RED-first acceptance tests for Anti-Drift Harness v3.2 verify_runner & receipts."""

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

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
VERIFY_RUNNER = SCRIPTS_DIR / "verify_runner.py"
HANDOFF_SCRIPT = SCRIPTS_DIR / "extract_handoff_state.py"
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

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


def _load_verify_runner_module():
    _expect(VERIFY_RUNNER.is_file(), f"Missing verify_runner.py: {VERIFY_RUNNER}")
    spec = importlib.util.spec_from_file_location("verify_runner_v32", VERIFY_RUNNER)
    _expect(spec is not None and spec.loader is not None, f"Cannot load module spec for {VERIFY_RUNNER}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _expect(hasattr(module, "verify_receipt_file"), "verify_runner.py must expose verify_receipt_file(path)")
    return module


def _run_runner(
    *args: str,
    cwd: Path,
    extra_env: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> subprocess.CompletedProcess[str]:
    _expect(VERIFY_RUNNER.is_file(), f"Missing verify_runner.py: {VERIFY_RUNNER}")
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
        timeout=timeout,
        check=False,
    )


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
        timeout=20.0,
        check=False,
    )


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


def _pytest_argv(*extra: str) -> list[str]:
    return [sys.executable, "-B", "-O", "-m", "pytest", *extra]


def _write_text(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))
    return path


def _assert_no_passing_receipt(receipt_path: Path, label: str) -> None:
    if not receipt_path.is_file():
        return
    try:
        data = json.loads(receipt_path.read_text(encoding="utf-8"))
    except ValueError:
        return
    _expect(
        data.get("passed") is not True,
        f"{label}: rejected command MUST NOT emit a passing receipt: {data!r}",
    )


def _schema2_master_plan(*, s1_done: bool) -> str:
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


class TestVerifyRunner(unittest.TestCase):
    def setUp(self) -> None:
        self.sandbox = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_01_rejects_raw_shell_binaries(self) -> None:
        cases = (
            ("bash -c", ["bash", "-c", "true"]),
            ("sh -c", ["sh", "-c", "true"]),
            ("cmd /c", ["cmd", "/c", "echo ok"]),
            ("powershell -Command", ["powershell", "-Command", "Write-Output ok"]),
            ("pwsh -Command", ["pwsh", "-Command", "Write-Output ok"]),
        )
        for idx, (label, argv) in enumerate(cases):
            with self.subTest(case=label):
                receipt = self.sandbox / f"shell_reject_{idx}.json"
                res = _run_runner(
                    "--cwd",
                    str(self.sandbox),
                    "--output",
                    str(receipt),
                    "--argv-json",
                    json.dumps(argv),
                    cwd=self.sandbox,
                )
                _expect(res.returncode != 0, f"{label} MUST fail non-zero:\n{_fmt_proc(res)}")
                _assert_no_passing_receipt(receipt, label)

    def test_02_rejects_inline_eval_flags(self) -> None:
        cases = (
            ("python -c exit(0)", ["python", "-c", "exit(0)"]),
            ("python -c print(1)", ["python", "-c", "print(1)"]),
            ("sys.executable -c exit(0)", [sys.executable, "-c", "exit(0)"]),
            ("sys.executable -c print(1)", [sys.executable, "-c", "print(1)"]),
            ("attached -c flag", [sys.executable, "-cprint(1)"]),
        )
        for idx, (label, argv) in enumerate(cases):
            with self.subTest(case=label):
                receipt = self.sandbox / f"eval_reject_{idx}.json"
                res = _run_runner(
                    "--cwd",
                    str(self.sandbox),
                    "--output",
                    str(receipt),
                    "--argv-json",
                    json.dumps(argv),
                    cwd=self.sandbox,
                )
                _expect(res.returncode != 0, f"{label} MUST fail non-zero:\n{_fmt_proc(res)}")
                _assert_no_passing_receipt(receipt, label)

    def test_03_strips_pytest_addopts_and_pythonwarnings(self) -> None:
        work = self.sandbox / "env_strip"
        work.mkdir()
        check_script = _write_text(
            work / "check_clean_env.py",
            (
                "import os\n"
                "import sys\n\n"
                "leaked = [k for k in ('PYTEST_ADDOPTS', 'PYTHONWARNINGS') if k in os.environ]\n"
                "if leaked:\n"
                "    sys.stderr.write(f'LEAKED_VARS={leaked!r}\\n')\n"
                "    raise SystemExit(2)\n"
                "print('CLEAN_ENV_OK')\n"
            ),
        )
        receipt = work / "VERIFY_RECEIPT.json"
        res = _run_runner(
            "--cwd",
            str(work),
            "--output",
            str(receipt),
            "--argv-json",
            json.dumps([sys.executable, "-B", "-O", str(check_script)]),
            cwd=work,
            extra_env={
                "PYTEST_ADDOPTS": "-k nonexistent_test_name",
                "PYTHONWARNINGS": "error",
            },
        )
        _expect(res.returncode == 0, f"Child env stripping failed:\n{_fmt_proc(res)}")
        _expect(receipt.is_file(), f"Receipt was not created at {receipt}")
        data = json.loads(receipt.read_text(encoding="utf-8"))
        _expect(data.get("passed") is True and data.get("exit_code") == 0, f"Unexpected receipt: {data!r}")

    def test_04_native_pytest_exit_code_5_rejected(self) -> None:
        work = self.sandbox / "pytest_zero"
        work.mkdir()
        empty_test = _write_text(work / "test_empty.py", "# Zero test functions in this file.\n")
        receipt = work / "VERIFY_RECEIPT.json"
        res = _run_runner(
            "--cwd",
            str(work),
            "--output",
            str(receipt),
            "--argv-json",
            json.dumps(_pytest_argv(str(empty_test))),
            cwd=work,
        )
        _expect(res.returncode != 0, f"pytest exit code 5 MUST fail non-zero:\n{_fmt_proc(res)}")
        _expect(receipt.is_file(), f"Expected receipt file at {receipt}")
        data = json.loads(receipt.read_text(encoding="utf-8"))
        _expect(data.get("schema") == "verify_receipt_v1", f"Bad schema: {data!r}")
        _expect(data.get("passed") is False, f"Expected passed=False, got {data!r}")
        _expect(data.get("exit_code") == 5, f"Expected exit_code=5, got {data!r}")

    def test_05_native_pytest_happy_path_and_min_collected(self) -> None:
        repo = self.sandbox / "pytest_happy"
        repo.mkdir()
        _git(repo, "init", "-b", "main")
        test_file = _write_text(
            repo / "test_two_pass.py",
            (
                "def test_alpha() -> None:\n"
                "    if 2 + 2 != 4:\n"
                "        raise AssertionError('unexpected arithmetic failure')\n\n\n"
                "def test_beta() -> None:\n"
                "    if 'v3.2' not in 'anti-drift-v3.2':\n"
                "        raise AssertionError('unexpected substring failure')\n"
            ),
        )
        _git(repo, "add", "test_two_pass.py")
        _git(repo, "commit", "-m", "add passing tests")
        expected_head = _git(repo, "rev-parse", "HEAD")

        receipt = repo / "VERIFY_RECEIPT.json"
        res = _run_runner(
            "--cwd",
            str(repo),
            "--output",
            str(receipt),
            "--argv-json",
            json.dumps(_pytest_argv(str(test_file))),
            cwd=repo,
        )
        _expect(res.returncode == 0, f"Happy path pytest run failed:\n{_fmt_proc(res)}")
        _expect(receipt.is_file(), f"Missing receipt file: {receipt}")
        _expect(not (repo / ".pytest_cache").exists(), "verify_runner must enforce -p no:cacheprovider")

        data = json.loads(receipt.read_text(encoding="utf-8"))
        _expect(data.get("schema") == "verify_receipt_v1", f"Unexpected schema: {data!r}")
        _expect(data.get("exit_code") == 0, f"Expected exit_code=0: {data!r}")
        _expect(data.get("passed") is True, f"Expected passed=True: {data!r}")
        _expect(data.get("tests_collected") == 2, f"Expected tests_collected=2: {data!r}")
        _expect(data.get("tests_passed") == 2, f"Expected tests_passed=2: {data!r}")
        _expect(data.get("tests_failed") == 0, f"Expected tests_failed=0: {data!r}")
        _expect(data.get("tests_errors") == 0, f"Expected tests_errors=0: {data!r}")
        for digest_key in ("receipt_sha256", "stdout_sha256", "stderr_sha256"):
            val = data.get(digest_key)
            _expect(
                isinstance(val, str) and SHA256_HEX_RE.match(val) is not None,
                f"Expected 64-hex {digest_key}, got {val!r}",
            )
        dur = data.get("duration_ms")
        _expect(
            isinstance(dur, (int, float)) and not isinstance(dur, bool) and dur >= 0,
            f"Expected duration_ms >= 0, got {dur!r}",
        )
        _expect(data.get("git_head") == expected_head, f"Expected git_head={expected_head}, got {data.get('git_head')!r}")

        mod = _load_verify_runner_module()
        ok, msg = mod.verify_receipt_file(receipt)
        _expect(ok is True, f"verify_receipt_file rejected valid receipt: ok={ok}, msg={msg!r}")
        cli_ver = _run_runner("--verify-receipt", str(receipt), cwd=repo)
        _expect(cli_ver.returncode == 0, f"--verify-receipt failed on valid receipt:\n{_fmt_proc(cli_ver)}")

        receipt_min = repo / "VERIFY_RECEIPT_MIN5.json"
        res_min = _run_runner(
            "--cwd",
            str(repo),
            "--output",
            str(receipt_min),
            "--min-collected",
            "5",
            "--argv-json",
            json.dumps(_pytest_argv(str(test_file))),
            cwd=repo,
        )
        _expect(res_min.returncode != 0, f"--min-collected 5 with 2 tests MUST fail:\n{_fmt_proc(res_min)}")
        _expect(receipt_min.is_file(), f"Expected receipt file at {receipt_min}")
        data_min = json.loads(receipt_min.read_text(encoding="utf-8"))
        _expect(data_min.get("passed") is False, f"Expected passed=False when below --min-collected: {data_min!r}")
        _expect(data_min.get("tests_collected") == 2, f"Expected tests_collected=2: {data_min!r}")

    def test_06_red_to_green_fails_when_red_exits_0(self) -> None:
        work = self.sandbox / "r2g_vacuous"
        work.mkdir()
        pass_test = _write_text(
            work / "test_pass.py",
            "def test_ok() -> None:\n    if False:\n        raise AssertionError('never')\n",
        )
        receipt = work / "VERIFY_RECEIPT.json"
        res = _run_runner(
            "--cwd",
            str(work),
            "--output",
            str(receipt),
            "--red-argv-json",
            json.dumps(_pytest_argv(str(pass_test))),
            "--argv-json",
            json.dumps(_pytest_argv(str(pass_test))),
            cwd=work,
        )
        _expect(res.returncode != 0, f"Vacuous red-exit-0 MUST fail:\n{_fmt_proc(res)}")
        _expect(receipt.is_file(), f"Expected receipt file at {receipt}")
        data = json.loads(receipt.read_text(encoding="utf-8"))
        _expect(data.get("passed") is False, f"Expected passed=False: {data!r}")
        _expect(data.get("red_exit_code") == 0, f"Expected red_exit_code=0: {data!r}")

    def test_07_red_to_green_fails_when_red_pytest_exits_5(self) -> None:
        work = self.sandbox / "r2g_red5"
        work.mkdir()
        empty_test = _write_text(work / "test_zero.py", "# zero tests\n")
        pass_test = _write_text(
            work / "test_pass.py",
            "def test_ok() -> None:\n    if False:\n        raise AssertionError('never')\n",
        )
        receipt = work / "VERIFY_RECEIPT.json"
        res = _run_runner(
            "--cwd",
            str(work),
            "--output",
            str(receipt),
            "--red-argv-json",
            json.dumps(_pytest_argv(str(empty_test))),
            "--argv-json",
            json.dumps(_pytest_argv(str(pass_test))),
            cwd=work,
        )
        _expect(res.returncode != 0, f"Red pytest exit 5 MUST fail:\n{_fmt_proc(res)}")
        _expect(receipt.is_file(), f"Expected receipt file at {receipt}")
        data = json.loads(receipt.read_text(encoding="utf-8"))
        _expect(data.get("passed") is False, f"Expected passed=False: {data!r}")
        _expect(data.get("red_exit_code") == 5, f"Expected red_exit_code=5: {data!r}")

    def test_08_red_to_green_succeeds_on_real_failure_and_pass(self) -> None:
        work = self.sandbox / "r2g_good"
        work.mkdir()
        red_test = _write_text(
            work / "test_red_fail.py",
            "def test_fails_red() -> None:\n    raise AssertionError('intentional red assertion failure')\n",
        )
        green_test = _write_text(
            work / "test_green_pass.py",
            (
                "def test_one() -> None:\n    if 1 != 1:\n        raise AssertionError('bad')\n\n\n"
                "def test_two() -> None:\n    if 2 != 2:\n        raise AssertionError('bad')\n"
            ),
        )
        receipt = work / "VERIFY_RECEIPT.json"
        res = _run_runner(
            "--cwd",
            str(work),
            "--output",
            str(receipt),
            "--red-argv-json",
            json.dumps(_pytest_argv(str(red_test))),
            "--argv-json",
            json.dumps(_pytest_argv(str(green_test))),
            cwd=work,
        )
        _expect(res.returncode == 0, f"Valid Red-to-Green MUST succeed:\n{_fmt_proc(res)}")
        _expect(receipt.is_file(), f"Missing receipt file: {receipt}")
        data = json.loads(receipt.read_text(encoding="utf-8"))
        _expect(data.get("schema") == "verify_receipt_v1", f"Unexpected schema: {data!r}")
        _expect(data.get("passed") is True, f"Expected passed=True: {data!r}")
        _expect(data.get("red_exit_code") == 1, f"Expected red_exit_code=1: {data!r}")
        _expect(data.get("exit_code") == 0, f"Expected exit_code=0: {data!r}")
        _expect(data.get("tests_collected") == 2 and data.get("tests_passed") == 2, f"Bad counts: {data!r}")

        mod = _load_verify_runner_module()
        ok, msg = mod.verify_receipt_file(receipt)
        _expect(ok is True, f"verify_receipt_file failed on valid Red-to-Green receipt: {msg!r}")

    def test_09_tamper_detection(self) -> None:
        work = self.sandbox / "tamper"
        work.mkdir()
        pass_test = _write_text(
            work / "test_pass.py",
            "def test_ok() -> None:\n    if False:\n        raise AssertionError('never')\n",
        )
        receipt = work / "VERIFY_RECEIPT.json"
        res = _run_runner(
            "--cwd",
            str(work),
            "--output",
            str(receipt),
            "--argv-json",
            json.dumps(_pytest_argv(str(pass_test))),
            cwd=work,
        )
        _expect(res.returncode == 0 and receipt.is_file(), f"Baseline receipt run failed:\n{_fmt_proc(res)}")
        original = json.loads(receipt.read_text(encoding="utf-8"))
        mod = _load_verify_runner_module()

        mutations = (
            ("exit_code", 1),
            ("passed", False),
            ("tests_passed", 99),
            ("argv", [*original["argv"], "--tampered"]),
        )
        for field, mutated_value in mutations:
            with self.subTest(tampered_field=field):
                tampered = dict(original)
                tampered[field] = mutated_value
                t_path = work / f"tampered_{field}.json"
                t_path.write_text(json.dumps(tampered, indent=2) + "\n", encoding="utf-8")

                ok, _ = mod.verify_receipt_file(t_path)
                _expect(ok is False, f"verify_receipt_file MUST reject tampered {field}")

                cli_res = _run_runner("--verify-receipt", str(t_path), cwd=work)
                _expect(
                    cli_res.returncode != 0,
                    f"--verify-receipt MUST reject tampered {field}:\n{_fmt_proc(cli_res)}",
                )

    def test_10_extract_handoff_state_receipt_integration(self) -> None:
        proj = self.sandbox / "handoff_receipt_proj"
        proj.mkdir()
        _write_text(proj / "AGENTS.md", "# Demo project rules\nKeep held-out splits sealed.\n")
        _write_text(proj / MASTER_PLAN, _schema2_master_plan(s1_done=True))
        _write_text(
            proj / "verify_phase.py",
            "from pathlib import Path\nif not Path('AGENTS.md').is_file():\n    raise RuntimeError('missing')\n",
        )
        pass_test = _write_text(
            proj / "test_phase0_pass.py",
            (
                "def test_manifest_one() -> None:\n    if 1 != 1:\n        raise AssertionError('bad')\n\n\n"
                "def test_manifest_two() -> None:\n    if 2 != 2:\n        raise AssertionError('bad')\n"
            ),
        )
        fail_test = _write_text(
            proj / "test_phase0_fail.py",
            "def test_manifest_broken() -> None:\n    raise AssertionError('broken phase 0')\n",
        )

        receipt = proj / "logs" / "VERIFY_RECEIPT.json"
        receipt.parent.mkdir(parents=True, exist_ok=True)
        run_ok = _run_runner(
            "--cwd",
            str(proj),
            "--output",
            str(receipt),
            "--argv-json",
            json.dumps(_pytest_argv(str(pass_test))),
            cwd=proj,
        )
        _expect(run_ok.returncode == 0 and receipt.is_file(), f"Failed to generate valid receipt:\n{_fmt_proc(run_ok)}")

        _write_text(
            proj / "phases" / "completed" / P0_CARD,
            _completed_phase_card("logs/VERIFY_RECEIPT.json"),
        )
        wa = _run_handoff(proj, "--write-auto", "--gpu01-info", "N/A-local-only")
        _expect(wa.returncode == 0, f"--write-auto failed with valid VERIFY_RECEIPT.json:\n{_fmt_proc(wa)}")

        for flag in ("--lint", "--boot"):
            chk = _run_handoff(proj, flag)
            _expect(chk.returncode == 0, f"{flag} MUST pass with valid VERIFY_RECEIPT.json:\n{_fmt_proc(chk)}")

        # Tampered receipt -> UNVERIFIED_COMPLETED_PHASE_CARD
        tampered = json.loads(receipt.read_text(encoding="utf-8"))
        tampered["tests_passed"] = 999
        receipt.write_text(json.dumps(tampered, indent=2) + "\n", encoding="utf-8")
        lint_tampered = _run_handoff(proj, "--lint")
        _expect(
            lint_tampered.returncode != 0 and "UNVERIFIED_COMPLETED_PHASE_CARD" in lint_tampered.stderr,
            f"Tampered VERIFY_RECEIPT.json MUST fail with UNVERIFIED_COMPLETED_PHASE_CARD:\n{_fmt_proc(lint_tampered)}",
        )

        # Genuine failing receipt (valid sha256, but exit_code != 0 / passed == False) -> UNVERIFIED_COMPLETED_PHASE_CARD
        run_fail = _run_runner(
            "--cwd",
            str(proj),
            "--output",
            str(receipt),
            "--argv-json",
            json.dumps(_pytest_argv(str(fail_test))),
            cwd=proj,
        )
        _expect(run_fail.returncode != 0 and receipt.is_file(), f"Expected failing receipt:\n{_fmt_proc(run_fail)}")
        fail_data = json.loads(receipt.read_text(encoding="utf-8"))
        _expect(fail_data.get("passed") is False and fail_data.get("exit_code") != 0, f"Unexpected fail receipt: {fail_data!r}")

        lint_failed = _run_handoff(proj, "--lint")
        _expect(
            lint_failed.returncode != 0 and "UNVERIFIED_COMPLETED_PHASE_CARD" in lint_failed.stderr,
            f"Failing VERIFY_RECEIPT.json MUST fail with UNVERIFIED_COMPLETED_PHASE_CARD:\n{_fmt_proc(lint_failed)}",
        )

    def test_11_worktree_sprawl_warning_in_extract_handoff_state(self) -> None:
        repo = self.sandbox / "wt_sprawl_repo"
        repo.mkdir()
        _git(repo, "init", "-b", "main")
        _write_text(repo / "AGENTS.md", "# Demo fixture rules\n")
        _write_text(
            repo / MASTER_PLAN,
            "plan_version: 1.0\n# Demo legacy plan\n## Execution Checklist\n- [ ] S1 @v1.0 deps=data Check inputs\n",
        )
        _git(repo, "add", "AGENTS.md", MASTER_PLAN)
        _git(repo, "commit", "-m", "initial commit")

        wa = _run_handoff(repo, "--write-auto", "--gpu01-info", "N/A-local-only")
        _expect(wa.returncode == 0, f"--write-auto failed:\n{_fmt_proc(wa)}")

        stale_wt = self.sandbox / "wt_prunable_leaf"
        _git(repo, "worktree", "add", str(stale_wt), "-b", "feat/prunable-leaf")
        shutil.rmtree(stale_wt)
        porcelain = _git(repo, "worktree", "list", "--porcelain")
        _expect("prunable" in porcelain, f"Expected prunable entry in worktree list:\n{porcelain}")

        lint_res = _run_handoff(repo, "--lint")
        _expect(lint_res.returncode == 0, f"Worktree sprawl warning MUST be non-fatal (exit 0):\n{_fmt_proc(lint_res)}")
        combined = lint_res.stdout + "\n" + lint_res.stderr
        _expect(
            "WORKTREE_SPRAWL_WARNING" in combined,
            f"Expected WORKTREE_SPRAWL_WARNING in --lint output:\n{_fmt_proc(lint_res)}",
        )

    def _make_dir_link(self, link_path: Path, target_dir: Path) -> None:
        link_path.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            proc = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
                capture_output=True,
                check=False,
            )
            _expect(proc.returncode == 0, f"mklink /J failed: {proc.stderr!r}")

            def _cleanup() -> None:
                if link_path.exists() or os.path.lexists(link_path):
                    os.rmdir(link_path)

            self.addCleanup(_cleanup)
        else:
            os.symlink(target_dir, link_path)

            def _cleanup() -> None:
                if link_path.is_symlink():
                    link_path.unlink()

            self.addCleanup(_cleanup)

    def test_12_p0_1_spawn_error_and_red_timeout(self) -> None:
        work = self.sandbox / "p0_1_spawn"
        work.mkdir()
        ok_script = _write_text(work / "ok_script.py", "print('ok')\n")
        slow_script = _write_text(work / "slow_script.py", "import time\ntime.sleep(10)\n")
        missing_bin = "nonexistent_v33_probe_binary_xyz987"

        # 1. Nonexistent binary in --red-argv-json -> fails red (rc=1), passed=False, red_exit_code=127, no traceback
        r_red_miss = work / "receipt_red_miss.json"
        res_red_miss = _run_runner(
            "--cwd",
            str(work),
            "--output",
            str(r_red_miss),
            "--red-argv-json",
            json.dumps([missing_bin, "--version"]),
            "--argv-json",
            json.dumps([sys.executable, "-B", "-O", str(ok_script)]),
            cwd=work,
        )
        _expect(res_red_miss.returncode == 1, f"Missing red binary must exit 1:\n{_fmt_proc(res_red_miss)}")
        _expect("Traceback" not in res_red_miss.stderr, f"Unexpected traceback:\n{_fmt_proc(res_red_miss)}")
        _expect(r_red_miss.is_file(), f"Missing receipt: {r_red_miss}")
        d_rm = json.loads(r_red_miss.read_text(encoding="utf-8"))
        _expect(
            d_rm.get("passed") is False and d_rm.get("red_exit_code") == 127,
            f"Expected passed=False & red_exit_code=127, got {d_rm!r}",
        )

        # 2. Timed-out (124) non-pytest red probe -> fails red (rc=1), passed=False, red_exit_code=124
        r_red_to = work / "receipt_red_timeout.json"
        res_red_to = _run_runner(
            "--cwd",
            str(work),
            "--output",
            str(r_red_to),
            "--timeout",
            "1",
            "--red-argv-json",
            json.dumps([sys.executable, "-B", "-O", str(slow_script)]),
            "--argv-json",
            json.dumps([sys.executable, "-B", "-O", str(ok_script)]),
            cwd=work,
        )
        _expect(res_red_to.returncode == 1, f"Timed-out non-pytest red probe must exit 1:\n{_fmt_proc(res_red_to)}")
        _expect(r_red_to.is_file(), f"Missing receipt: {r_red_to}")
        d_rt = json.loads(r_red_to.read_text(encoding="utf-8"))
        _expect(
            d_rt.get("passed") is False and d_rt.get("red_exit_code") == 124,
            f"Expected passed=False & red_exit_code=124, got {d_rt!r}",
        )

        # 3. Nonexistent binary in main run -> rc=127 in receipt, passed=False, no traceback
        r_main_miss = work / "receipt_main_miss.json"
        res_main_miss = _run_runner(
            "--cwd",
            str(work),
            "--output",
            str(r_main_miss),
            "--argv-json",
            json.dumps([missing_bin]),
            cwd=work,
        )
        _expect(res_main_miss.returncode == 1, f"Missing main binary must exit 1:\n{_fmt_proc(res_main_miss)}")
        _expect("Traceback" not in res_main_miss.stderr, f"Unexpected traceback:\n{_fmt_proc(res_main_miss)}")
        _expect(r_main_miss.is_file(), f"Missing receipt: {r_main_miss}")
        d_mm = json.loads(r_main_miss.read_text(encoding="utf-8"))
        _expect(
            d_mm.get("passed") is False and d_mm.get("exit_code") == 127,
            f"Expected passed=False & exit_code=127, got {d_mm!r}",
        )

    def test_13_p1_4_contract_binding_and_reparse_guards(self) -> None:
        work = self.sandbox / "p1_4_contract"
        work.mkdir()
        ok_script = _write_text(work / "ok.py", "print('ok')\n")
        contract_bytes = b'{\n  "claim_id": "CLM-P14",\n  "locked": true\n}\n'
        contract_path = work / "contract.json"
        contract_path.write_bytes(contract_bytes)
        expected_sha = hashlib.sha256(contract_bytes).hexdigest()

        # 1. Auto-bind contract_sha256 on passing receipt
        pass_receipt = work / "pass_receipt.json"
        res_pass = _run_runner(
            "--cwd",
            str(work),
            "--output",
            str(pass_receipt),
            "--argv-json",
            json.dumps([sys.executable, "-B", "-O", str(ok_script)]),
            cwd=work,
        )
        _expect(res_pass.returncode == 0 and pass_receipt.is_file(), f"Pass run failed:\n{_fmt_proc(res_pass)}")
        pass_data = json.loads(pass_receipt.read_text(encoding="utf-8"))
        _expect(
            pass_data.get("contract_sha256") == expected_sha,
            f"Expected auto-bound contract_sha256={expected_sha}, got {pass_data!r}",
        )

        # 2. Auto-bind contract_sha256 on red-fail receipt too
        red_receipt = work / "red_fail_receipt.json"
        res_red = _run_runner(
            "--cwd",
            str(work),
            "--output",
            str(red_receipt),
            "--red-argv-json",
            json.dumps([sys.executable, "-B", "-O", str(ok_script)]),
            "--argv-json",
            json.dumps([sys.executable, "-B", "-O", str(ok_script)]),
            cwd=work,
        )
        _expect(res_red.returncode == 1 and red_receipt.is_file(), f"Red-fail run failed:\n{_fmt_proc(res_red)}")
        red_data = json.loads(red_receipt.read_text(encoding="utf-8"))
        _expect(
            red_data.get("passed") is False and red_data.get("contract_sha256") == expected_sha,
            f"Red-fail receipt must also auto-bind contract_sha256: {red_data!r}",
        )

        # 3. --verify-receipt --bind-contract & case-insensitive --expected-contract-sha match/mismatch
        v_bind = _run_runner("--cwd", str(work), "--verify-receipt", str(pass_receipt), "--bind-contract", cwd=work)
        _expect(v_bind.returncode == 0, f"--verify-receipt --bind-contract must pass:\n{_fmt_proc(v_bind)}")

        v_upper = _run_runner(
            "--verify-receipt",
            str(pass_receipt),
            "--expected-contract-sha",
            expected_sha.upper(),
            cwd=work,
        )
        _expect(v_upper.returncode == 0, f"Case-insensitive --expected-contract-sha must pass:\n{_fmt_proc(v_upper)}")

        v_wrong = _run_runner(
            "--verify-receipt",
            str(pass_receipt),
            "--expected-contract-sha",
            "0" * 64,
            cwd=work,
        )
        _expect(v_wrong.returncode != 0, f"Mismatched --expected-contract-sha must fail:\n{_fmt_proc(v_wrong)}")

        # Mutating contract.json makes --verify-receipt --bind-contract fail
        contract_path.write_bytes(b'{"claim_id": "MUTATED"}\n')
        v_drift = _run_runner("--cwd", str(work), "--verify-receipt", str(pass_receipt), "--bind-contract", cwd=work)
        _expect(v_drift.returncode != 0, f"Drifted contract.json must fail --bind-contract:\n{_fmt_proc(v_drift)}")
        contract_path.write_bytes(contract_bytes)

        # 4. --bind-contract fails closed (exit 2) when contract.json is missing
        no_contract = self.sandbox / "no_contract_dir"
        no_contract.mkdir()
        r_miss_c = no_contract / "r.json"
        res_mc = _run_runner(
            "--cwd",
            str(no_contract),
            "--output",
            str(r_miss_c),
            "--bind-contract",
            "--argv-json",
            json.dumps([sys.executable, "-B", "-O", str(ok_script)]),
            cwd=no_contract,
        )
        _expect(res_mc.returncode == 2, f"--bind-contract without contract.json must exit 2:\n{_fmt_proc(res_mc)}")
        _assert_no_passing_receipt(r_miss_c, "missing contract --bind-contract")

        v_mc = _run_runner(
            "--cwd",
            str(no_contract),
            "--verify-receipt",
            str(pass_receipt),
            "--bind-contract",
            cwd=no_contract,
        )
        _expect(v_mc.returncode == 2, f"--verify-receipt --bind-contract missing contract must exit 2:\n{_fmt_proc(v_mc)}")

        # 5. Directory or junction/symlink on contract.json or --output fails closed
        ext_target = self.sandbox / "ext_reparse_target"
        ext_target.mkdir()
        _write_text(ext_target / "contract.json", '{"claim_id": "EXT"}\n')

        # 5a. contract.json is a directory
        dir_c_work = self.sandbox / "contract_is_dir"
        (dir_c_work / "contract.json").mkdir(parents=True)
        res_cdir = _run_runner(
            "--cwd",
            str(dir_c_work),
            "--output",
            str(dir_c_work / "out.json"),
            "--argv-json",
            json.dumps([sys.executable, "-B", "-O", str(ok_script)]),
            cwd=dir_c_work,
        )
        _expect(res_cdir.returncode == 2, f"Directory contract.json must fail closed (exit 2):\n{_fmt_proc(res_cdir)}")
        _assert_no_passing_receipt(dir_c_work / "out.json", "dir contract.json")

        # 5b. contract.json is a junction/symlink (and parent segment junction via --contract)
        junc_c_work = self.sandbox / "contract_is_junc"
        junc_c_work.mkdir()
        self._make_dir_link(junc_c_work / "contract.json", ext_target)
        res_cj = _run_runner(
            "--cwd",
            str(junc_c_work),
            "--output",
            str(junc_c_work / "out.json"),
            "--argv-json",
            json.dumps([sys.executable, "-B", "-O", str(ok_script)]),
            cwd=junc_c_work,
        )
        _expect(res_cj.returncode == 2, f"Junction contract.json must fail closed (exit 2):\n{_fmt_proc(res_cj)}")
        _assert_no_passing_receipt(junc_c_work / "out.json", "junction contract.json")

        junc_parent_work = self.sandbox / "junc_parent_work"
        junc_parent_work.mkdir()
        self._make_dir_link(junc_parent_work / "junc", ext_target)
        res_cpj = _run_runner(
            "--cwd",
            str(junc_parent_work),
            "--contract",
            str(junc_parent_work / "junc" / "contract.json"),
            "--output",
            str(junc_parent_work / "out.json"),
            "--argv-json",
            json.dumps([sys.executable, "-B", "-O", str(ok_script)]),
            cwd=junc_parent_work,
        )
        _expect(res_cpj.returncode == 2, f"Parent-junction --contract must fail closed (exit 2):\n{_fmt_proc(res_cpj)}")

        # 5c. --output is a directory or passes through a junction/symlink
        out_dir = junc_parent_work / "existing_out_dir"
        out_dir.mkdir()
        res_odir = _run_runner(
            "--cwd",
            str(junc_parent_work),
            "--output",
            str(out_dir),
            "--argv-json",
            json.dumps([sys.executable, "-B", "-O", str(ok_script)]),
            cwd=junc_parent_work,
        )
        _expect(res_odir.returncode == 2, f"Directory --output must fail closed (exit 2):\n{_fmt_proc(res_odir)}")

        res_oj = _run_runner(
            "--cwd",
            str(junc_parent_work),
            "--output",
            str(junc_parent_work / "junc" / "escaped_receipt.json"),
            "--argv-json",
            json.dumps([sys.executable, "-B", "-O", str(ok_script)]),
            cwd=junc_parent_work,
        )
        _expect(res_oj.returncode == 2, f"Junction --output must fail closed (exit 2):\n{_fmt_proc(res_oj)}")
        _expect(not (ext_target / "escaped_receipt.json").exists(), "Junction --output MUST NOT write outside target")

    def test_14_p1_3_p2_3_verify_blocked_runtime(self) -> None:
        work = self.sandbox / "p1_3_blocked"
        work.mkdir()
        _write_text(
            work / "repro_fail.py",
            "import sys\nsys.stderr.write('MISSING_API_TOKEN_DETAIL_42\\n')\nraise SystemExit(3)\n",
        )
        _write_text(work / "repro_ok.py", "print('unexpectedly passed')\n")
        _write_text(work / "repro_slow.py", "import time\ntime.sleep(10)\n")
        _write_text(
            work / "test_unit_blocked.py",
            (
                "import unittest\n\n"
                "class TestDep(unittest.TestCase):\n"
                "    def test_missing_truth(self) -> None:\n"
                "        raise AssertionError('missing fixture')\n"
            ),
        )
        _write_text(
            work / "test_pytest_fail.py",
            "def test_blocked_case() -> None:\n    raise AssertionError('blocked pytest fail')\n",
        )
        _write_text(work / "test_pytest_empty.py", "# zero tests here\n")

        def _write_blocked(name: str, payload: dict[str, object]) -> Path:
            p = work / name
            _write_text(p, json.dumps(payload, indent=2) + "\n")
            return p

        def _base_blocked(repro_argv: list[str], **extra: object) -> dict[str, object]:
            doc: dict[str, object] = {
                "schema": "blocked_v1",
                "reason_code": "MISSING_TRUTH",
                "missing_object": "dataset/labels.parquet",
                "owner": "data-team",
                "unblock_condition": "Provide signed labels.parquet manifest",
                "repro_argv": repro_argv,
            }
            doc.update(extra)
            return doc

        # Positive 1: valid .py repro script -> exit 0, prints reason_code, exit_code, and stderr excerpt
        b_py = _write_blocked(
            "blocked_py.json",
            _base_blocked([sys.executable, "-B", "-O", "repro_fail.py"], expected_exit_codes=[3]),
        )
        res_py = _run_runner("--cwd", str(work), "--verify-blocked", str(b_py), cwd=work)
        _expect(res_py.returncode == 0, f"Valid .py --verify-blocked must exit 0:\n{_fmt_proc(res_py)}")
        out_py = res_py.stdout + "\n" + res_py.stderr
        _expect(
            "MISSING_TRUTH" in out_py and "3" in out_py and "MISSING_API_TOKEN_DETAIL_42" in out_py,
            f"--verify-blocked must print reason_code, exit_code, and stderr excerpt:\n{_fmt_proc(res_py)}",
        )

        # Positive 2: valid python -m unittest repro (confirms stdlib -m is NOT blocked!)
        b_unit = _write_blocked(
            "blocked_unittest.json",
            _base_blocked([sys.executable, "-B", "-O", "-m", "unittest", "test_unit_blocked"]),
        )
        res_unit = _run_runner("--cwd", str(work), "--verify-blocked", str(b_unit), cwd=work)
        _expect(res_unit.returncode == 0, f"Valid python -m unittest --verify-blocked must exit 0:\n{_fmt_proc(res_unit)}")

        # Positive 3: valid pytest failing test (collected >= 1, rc == 1) -> exit 0
        b_pt = _write_blocked(
            "blocked_pytest.json",
            _base_blocked(_pytest_argv("test_pytest_fail.py")),
        )
        res_pt = _run_runner("--cwd", str(work), "--verify-blocked", str(b_pt), cwd=work)
        _expect(res_pt.returncode == 0, f"Valid failing pytest --verify-blocked must exit 0:\n{_fmt_proc(res_pt)}")

        # Negative cases
        neg_specs: list[tuple[str, dict[str, object], str, float]] = [
            (
                "exit_0_not_reproduced",
                _base_blocked([sys.executable, "-B", "-O", "repro_ok.py"]),
                "BLOCKED_NOT_REPRODUCED",
                30.0,
            ),
            (
                "invalid_reason_code",
                _base_blocked([sys.executable, "-B", "-O", "repro_fail.py"], reason_code="BOGUS_REASON"),
                "",
                30.0,
            ),
            (
                "unknown_json_key",
                _base_blocked([sys.executable, "-B", "-O", "repro_fail.py"], unknown_extra_key="nope"),
                "",
                30.0,
            ),
            (
                "nonexistent_executable",
                _base_blocked(["nonexistent_blocked_exe_xyz123"]),
                "BLOCKED_REPRO_UNEXECUTABLE",
                30.0,
            ),
            (
                "missing_py_script_expected_2",
                _base_blocked([sys.executable, "-B", "does_not_exist.py"], expected_exit_codes=[2]),
                "BLOCKED_REPRO_UNEXECUTABLE",
                30.0,
            ),
            (
                "stdin_dash_script",
                _base_blocked(["python", "-B", "-"]),
                "BLOCKED_REPRO_UNEXECUTABLE",
                30.0,
            ),
            (
                "pytest_nonexistent_file",
                _base_blocked(_pytest_argv("no_such_test_file.py")),
                "BLOCKED_REPRO_UNEXECUTABLE",
                30.0,
            ),
            (
                "pytest_zero_collected",
                _base_blocked(_pytest_argv("test_pytest_empty.py")),
                "BLOCKED_REPRO_UNEXECUTABLE",
                30.0,
            ),
            (
                "timeout_124",
                _base_blocked([sys.executable, "-B", "-O", "repro_slow.py"]),
                "BLOCKED_REPRO_TIMEOUT",
                1.0,
            ),
            (
                "expected_exit_codes_contains_124",
                _base_blocked([sys.executable, "-B", "-O", "repro_fail.py"], expected_exit_codes=[3, 124]),
                "",
                30.0,
            ),
            (
                "expected_exit_codes_mismatch",
                _base_blocked([sys.executable, "-B", "-O", "repro_fail.py"], expected_exit_codes=[2]),
                "BLOCKED_EXIT_MISMATCH",
                30.0,
            ),
            (
                "repro_cwd_traversal",
                _base_blocked([sys.executable, "-B", "-O", "repro_fail.py"], repro_cwd="../outside"),
                "",
                30.0,
            ),
        ]
        for label, payload, expected_code, timeout_s in neg_specs:
            with self.subTest(blocked_neg=label):
                bp = _write_blocked(f"neg_{label}.json", payload)
                cli_args = ["--cwd", str(work), "--verify-blocked", str(bp)]
                if timeout_s != 30.0:
                    cli_args.extend(["--timeout", str(timeout_s)])
                res = _run_runner(*cli_args, cwd=work)
                _expect(res.returncode != 0, f"{label} MUST fail non-zero:\n{_fmt_proc(res)}")
                if expected_code:
                    _expect(
                        expected_code in (res.stdout + "\n" + res.stderr),
                        f"{label} MUST report {expected_code}:\n{_fmt_proc(res)}",
                    )

        # Junction/symlink negative tests on BLOCKED.json, repro_cwd, and script path
        ext_dir = self.sandbox / "ext_blocked_target"
        ext_dir.mkdir()
        _write_text(ext_dir / "ext_repro.py", "raise SystemExit(3)\n")
        _write_text(
            ext_dir / "ext_blocked.json",
            json.dumps(_base_blocked([sys.executable, "-B", "-O", "ext_repro.py"])) + "\n",
        )
        self._make_dir_link(work / "junc_blocked", ext_dir)

        res_j_file = _run_runner(
            "--cwd", str(work), "--verify-blocked", str(work / "junc_blocked" / "ext_blocked.json"), cwd=work
        )
        _expect(res_j_file.returncode != 0, f"Junction BLOCKED.json must fail:\n{_fmt_proc(res_j_file)}")

        b_j_cwd = _write_blocked(
            "neg_junc_cwd.json",
            _base_blocked([sys.executable, "-B", "-O", "ext_repro.py"], repro_cwd="junc_blocked"),
        )
        res_j_cwd = _run_runner("--cwd", str(work), "--verify-blocked", str(b_j_cwd), cwd=work)
        _expect(res_j_cwd.returncode != 0, f"Junction repro_cwd must fail:\n{_fmt_proc(res_j_cwd)}")

        b_j_script = _write_blocked(
            "neg_junc_script.json",
            _base_blocked([sys.executable, "-B", "-O", "junc_blocked/ext_repro.py"]),
        )
        res_j_script = _run_runner("--cwd", str(work), "--verify-blocked", str(b_j_script), cwd=work)
        _expect(res_j_script.returncode != 0, f"Junction script path must fail:\n{_fmt_proc(res_j_script)}")

        # Invalid CLI combos -> exit 2
        invalid_combos: list[tuple[str, list[str]]] = [
            ("blocked_plus_argv", ["--verify-blocked", str(b_py), "--argv-json", json.dumps([sys.executable, "repro_ok.py"])]),
            ("blocked_plus_receipt", ["--verify-blocked", str(b_py), "--verify-receipt", str(b_py)]),
            ("blocked_plus_bind", ["--verify-blocked", str(b_py), "--bind-contract"]),
            ("blocked_plus_clean", ["--verify-blocked", str(b_py), "--require-clean"]),
            ("receipt_plus_argv", ["--verify-receipt", str(b_py), "--argv-json", json.dumps([sys.executable, "repro_ok.py"])]),
            (
                "receipt_bind_and_expected_sha",
                ["--verify-receipt", str(b_py), "--bind-contract", "--expected-contract-sha", "a" * 64],
            ),
            ("main_plus_check_files", ["--check-files", "--argv-json", json.dumps([sys.executable, "repro_ok.py"])]),
            (
                "main_plus_expected_sha",
                ["--expected-contract-sha", "a" * 64, "--argv-json", json.dumps([sys.executable, "repro_ok.py"])],
            ),
            ("timeout_nan", ["--timeout", "nan", "--argv-json", json.dumps([sys.executable, "repro_ok.py"])]),
        ]
        for label, cli_args in invalid_combos:
            with self.subTest(invalid_cli=label):
                res = _run_runner(*cli_args, cwd=work)
                _expect(res.returncode == 2, f"Invalid CLI combo {label} must exit 2:\n{_fmt_proc(res)}")

    def test_15_p1_1_opt_in_two_phase_provenance(self) -> None:
        repo = self.sandbox / "p1_1_prov_repo"
        repo.mkdir()
        _git(repo, "init", "-b", "main")
        in_path = _write_text(repo / "data" / "input.txt", "sample-input-payload\n")
        _write_text(
            repo / "job_clean.py",
            (
                "from pathlib import Path\n"
                "src = Path('data/input.txt').read_bytes()\n"
                "out = Path('out/result.txt')\n"
                "out.parent.mkdir(parents=True, exist_ok=True)\n"
                "out.write_bytes(b'RES:' + src)\n"
            ),
        )
        _write_text(
            repo / "job_mutate_input.py",
            (
                "from pathlib import Path\n"
                "Path('data/input.txt').write_text('TAMPERED\\n', encoding='utf-8')\n"
                "out = Path('out/result.txt')\n"
                "out.parent.mkdir(parents=True, exist_ok=True)\n"
                "out.write_text('done\\n', encoding='utf-8')\n"
            ),
        )
        _write_text(
            repo / "job_extra_file.py",
            (
                "from pathlib import Path\n"
                "out = Path('out/result.txt')\n"
                "out.parent.mkdir(parents=True, exist_ok=True)\n"
                "out.write_text('done\\n', encoding='utf-8')\n"
                "Path('out/undeclared_side_effect.txt').write_text('sneaky\\n', encoding='utf-8')\n"
            ),
        )
        _write_text(repo / "job_noop.py", "print('noop')\n")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "clean provenance fixture")

        # 1. Clean happy path with --require-clean --input --artifact + --verify-receipt --check-files
        receipt = repo / "logs" / "VERIFY_RECEIPT.json"
        res_ok = _run_runner(
            "--cwd",
            str(repo),
            "--output",
            str(receipt),
            "--require-clean",
            "--input",
            "data/input.txt",
            "--artifact",
            "out/result.txt",
            "--argv-json",
            json.dumps([sys.executable, "-B", "-O", "job_clean.py"]),
            cwd=repo,
        )
        _expect(res_ok.returncode == 0 and receipt.is_file(), f"Clean provenance run failed:\n{_fmt_proc(res_ok)}")
        data = json.loads(receipt.read_text(encoding="utf-8"))
        out_path = repo / "out" / "result.txt"
        _expect(data.get("passed") is True and data.get("git_clean") is True, f"Expected git_clean=True: {data!r}")
        _expect(
            data.get("inputs") == {"data/input.txt": hashlib.sha256(in_path.read_bytes()).hexdigest()},
            f"Unexpected inputs digest map: {data.get('inputs')!r}",
        )
        _expect(
            data.get("artifacts") == {"out/result.txt": hashlib.sha256(out_path.read_bytes()).hexdigest()},
            f"Unexpected artifacts digest map: {data.get('artifacts')!r}",
        )

        v_ok = _run_runner("--cwd", str(repo), "--verify-receipt", str(receipt), "--check-files", cwd=repo)
        _expect(v_ok.returncode == 0, f"--verify-receipt --check-files must pass:\n{_fmt_proc(v_ok)}")

        # 2. 1-byte modification of recorded artifact or input fails --verify-receipt --check-files
        orig_out = out_path.read_bytes()
        out_path.write_bytes(orig_out[:-1] + b"X")
        v_bad_art = _run_runner("--cwd", str(repo), "--verify-receipt", str(receipt), "--check-files", cwd=repo)
        _expect(v_bad_art.returncode != 0, f"1-byte artifact edit must fail --check-files:\n{_fmt_proc(v_bad_art)}")
        out_path.write_bytes(orig_out)

        orig_in = in_path.read_bytes()
        in_path.write_bytes(orig_in[:-1] + b"Y")
        v_bad_in = _run_runner("--cwd", str(repo), "--verify-receipt", str(receipt), "--check-files", cwd=repo)
        _expect(v_bad_in.returncode != 0, f"1-byte input edit must fail --check-files:\n{_fmt_proc(v_bad_in)}")
        in_path.write_bytes(orig_in)

        # Clean up generated files so repo is clean again
        shutil.rmtree(repo / "out")
        shutil.rmtree(repo / "logs")

        # 3. Dirty pre-run tree fails closed
        stray = _write_text(repo / "stray_dirty.txt", "dirty\n")
        r_dirty = repo / "logs" / "r_dirty.json"
        res_dirty = _run_runner(
            "--cwd",
            str(repo),
            "--output",
            str(r_dirty),
            "--require-clean",
            "--input",
            "data/input.txt",
            "--artifact",
            "out/result.txt",
            "--argv-json",
            json.dumps([sys.executable, "-B", "-O", "job_clean.py"]),
            cwd=repo,
        )
        _expect(res_dirty.returncode == 1, f"Dirty pre-run tree must fail (exit 1):\n{_fmt_proc(res_dirty)}")
        _assert_no_passing_receipt(r_dirty, "dirty pre-run tree")
        stray.unlink()
        if (repo / "out").exists():
            shutil.rmtree(repo / "out")

        # 4. Mutated --input during run fails
        r_mut = repo / "logs" / "r_mut.json"
        res_mut = _run_runner(
            "--cwd",
            str(repo),
            "--output",
            str(r_mut),
            "--require-clean",
            "--input",
            "data/input.txt",
            "--artifact",
            "out/result.txt",
            "--argv-json",
            json.dumps([sys.executable, "-B", "-O", "job_mutate_input.py"]),
            cwd=repo,
        )
        _expect(res_mut.returncode == 1, f"Mutated --input during run must fail:\n{_fmt_proc(res_mut)}")
        _assert_no_passing_receipt(r_mut, "mutated input")
        in_path.write_bytes(orig_in)
        if (repo / "out").exists():
            shutil.rmtree(repo / "out")
        if (repo / "logs").exists():
            shutil.rmtree(repo / "logs")

        # 5. Undeclared extra untracked file created during run fails
        r_extra = repo / "logs" / "r_extra.json"
        res_extra = _run_runner(
            "--cwd",
            str(repo),
            "--output",
            str(r_extra),
            "--require-clean",
            "--input",
            "data/input.txt",
            "--artifact",
            "out/result.txt",
            "--argv-json",
            json.dumps([sys.executable, "-B", "-O", "job_extra_file.py"]),
            cwd=repo,
        )
        _expect(res_extra.returncode == 1, f"Undeclared untracked file must fail --require-clean:\n{_fmt_proc(res_extra)}")
        _assert_no_passing_receipt(r_extra, "undeclared extra file")
        if r_extra.is_file():
            d_ex = json.loads(r_extra.read_text(encoding="utf-8"))
            _expect(d_ex.get("git_clean") is False, f"Expected git_clean=False on extra file, got {d_ex!r}")
        if (repo / "out").exists():
            shutil.rmtree(repo / "out")
        if (repo / "logs").exists():
            shutil.rmtree(repo / "logs")

        # 6. Missing --artifact fails
        r_noart = repo / "logs" / "r_noart.json"
        res_noart = _run_runner(
            "--cwd",
            str(repo),
            "--output",
            str(r_noart),
            "--require-clean",
            "--input",
            "data/input.txt",
            "--artifact",
            "out/missing_artifact.txt",
            "--argv-json",
            json.dumps([sys.executable, "-B", "-O", "job_noop.py"]),
            cwd=repo,
        )
        _expect(res_noart.returncode == 1, f"Missing --artifact must fail:\n{_fmt_proc(res_noart)}")
        _assert_no_passing_receipt(r_noart, "missing artifact")
        if (repo / "logs").exists():
            shutil.rmtree(repo / "logs")

        # 7. --require-clean in non-git dir exits 2
        nongit = self.sandbox / "nongit_prov"
        nongit.mkdir()
        _write_text(nongit / "noop.py", "print('ok')\n")
        res_ng = _run_runner(
            "--cwd",
            str(nongit),
            "--output",
            str(nongit / "r.json"),
            "--require-clean",
            "--argv-json",
            json.dumps([sys.executable, "-B", "-O", "noop.py"]),
            cwd=nongit,
        )
        _expect(res_ng.returncode == 2, f"--require-clean in non-git dir must exit 2:\n{_fmt_proc(res_ng)}")

        # 8. --input / --artifact path escape or junction/symlink fails closed (exit 2)
        ext_prov = self.sandbox / "ext_prov_dir"
        ext_prov.mkdir()
        _write_text(ext_prov / "ext_in.txt", "ext\n")
        self._make_dir_link(repo / "junc_prov", ext_prov)

        for label, bad_flag, bad_val in (
            ("input_escape", "--input", "../outside.txt"),
            ("artifact_escape", "--artifact", "../outside_art.txt"),
            ("input_junction", "--input", "junc_prov/ext_in.txt"),
            ("artifact_junction", "--artifact", "junc_prov/ext_out.txt"),
        ):
            with self.subTest(prov_path_guard=label):
                r_badp = repo / "logs" / f"r_{label}.json"
                res_bp = _run_runner(
                    "--cwd",
                    str(repo),
                    "--output",
                    str(r_badp),
                    bad_flag,
                    bad_val,
                    "--argv-json",
                    json.dumps([sys.executable, "-B", "-O", "job_noop.py"]),
                    cwd=repo,
                )
                _expect(res_bp.returncode == 2, f"{label} must fail closed (exit 2):\n{_fmt_proc(res_bp)}")
                _assert_no_passing_receipt(r_badp, label)


if __name__ == "__main__":
    unittest.main(verbosity=2)
