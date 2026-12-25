#!/usr/bin/env python3
"""Locked RED-first acceptance tests for Anti-Drift Harness v3.2 verify_runner & receipts."""

from __future__ import annotations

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
