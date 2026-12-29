"""RED-first tests for anti-drift-harness v3.3.4 Module 4: /upgrade & check_upgrade_spec.py (T10)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
SCRIPT = REPO / "skills" / "gemini" / "upgrade" / "scripts" / "check_upgrade_spec.py"
SPEC_FILE = REPO / "docs" / "V334_UPGRADE_SPEC.md"
UPGRADE_SKILL = REPO / "skills" / "gemini" / "upgrade" / "SKILL.md"
PHASE_TEMPLATE = REPO / "rules" / "PHASE_CONTRACT.template.md"


def _run_spec(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-O", str(SCRIPT), *args],
        cwd=cwd or REPO,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


class TestCheckUpgradeSpec(unittest.TestCase):
    def test_t10_approved_spec_and_docs(self) -> None:
        self.assertTrue(SCRIPT.is_file(), f"Missing {SCRIPT}")
        res = _run_spec(str(SPEC_FILE), "--require-approved")
        self.assertEqual(res.returncode, 0, res.stderr)

        skill_text = UPGRADE_SKILL.read_text(encoding="utf-8")
        self.assertLessEqual(len(skill_text), 3500)
        self.assertIn("disable-model-invocation: true", skill_text)
        self.assertFalse(skill_text.startswith("\ufeff"))
        self.assertNotIn("\r", UPGRADE_SKILL.read_bytes().decode("utf-8"))

        pc_text = PHASE_TEMPLATE.read_text(encoding="utf-8")
        self.assertLessEqual(len(pc_text.splitlines()), 60)

    def test_t10_mutations_rejected(self) -> None:
        self.assertTrue(SCRIPT.is_file(), f"Missing {SCRIPT}")
        orig = SPEC_FILE.read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            mutations = [
                ("bad_tier", orig.replace("tier: 2", "tier: 9")),
                ("bad_status", re.sub(r"(?m)^status: (?:APPROVED|IMPLEMENTED)$", "status: BOGUS", orig, count=1)),
                ("bom", "\ufeff" + orig),
                ("crlf", orig.replace("\n", "\r\n")),
                ("cjk", orig + "\n# \u6d4b\u8bd5\n"),
                ("unlock_hooks", orig.replace("### Allowed Edit Paths\n", "### Allowed Edit Paths\n- `local-guard/hooks/runtime_guard.py`\n")),
                ("unapproved_draft", re.sub(r"(?m)^status: (?:APPROVED|IMPLEMENTED)$", "status: DRAFT", orig, count=1)),
            ]
            for label, body in mutations:
                with self.subTest(case=label):
                    self.assertNotEqual(body, orig, f"Mutation was a no-op for {label}")
                    p = tmp / f"{label}.md"
                    p.write_bytes(body.encode("utf-8"))
                    extra = ["--require-approved"] if label == "unapproved_draft" else []
                    res = _run_spec(str(p), *extra)
                    self.assertNotEqual(res.returncode, 0, f"Expected failure for {label}")

    def test_t10_diff_scope_committed_dirty_untracked(self) -> None:
        self.assertTrue(SCRIPT.is_file(), f"Missing {SCRIPT}")
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            env = {
                **os.environ,
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@localhost",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@localhost",
            }
            subprocess.run(["git", "init", "-b", "main"], cwd=repo, env=env, check=True, capture_output=True)
            (repo / "local-guard" / "hooks").mkdir(parents=True)
            (repo / "local-guard" / "hooks" / "runtime_guard.py").write_text("# rg\n", encoding="utf-8")
            (repo / "local-guard" / "hooks" / "protected_paths.py").write_text("# pp\n", encoding="utf-8")
            (repo / "src").mkdir()
            (repo / "src" / "ok.py").write_text("# ok\n", encoding="utf-8")
            (repo / "src" / "bad.py").write_text("# bad\n", encoding="utf-8")
            subprocess.run(["git", "add", "-A"], cwd=repo, env=env, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "base"], cwd=repo, env=env, check=True, capture_output=True)
            base_sha = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=repo, env=env, check=True, capture_output=True, text=True
            ).stdout.strip()

            spec = repo / "spec.md"
            spec.write_text(
                "\n".join(
                    [
                        "---",
                        "spec_schema: upgrade_spec_v1",
                        "title: Test Spec",
                        "target_release: v1.0.0",
                        "tier: 2",
                        f"base_commit: {base_sha}",
                        "status: APPROVED",
                        "layer1_unlock: false",
                        "spec_redteam_rounds: 1",
                        "spec_redteam_verdict: PASS",
                        "---",
                        "",
                        "## GOAL",
                        "Test goal.",
                        "",
                        "## CONTEXT",
                        "Test context.",
                        "",
                        "## OUTPUT",
                        "Test output.",
                        "",
                        "## BOUNDARY",
                        "### Allowed Edit Paths",
                        "- `src/ok.py`",
                        "- `spec.md`",
                        "",
                        "### Frozen Paths",
                        "- `local-guard/hooks/runtime_guard.py`",
                        "- `local-guard/hooks/protected_paths.py`",
                        "",
                        "### Threat Model & Non-Goals",
                        "No hook changes.",
                        "",
                        "## VERIFY",
                        "| ID | Probe | Verdict |",
                        "| --- | --- | --- |",
                        "| T1 | positive and negative check | PASS / Reject |",
                        "",
                        "```bash",
                        "python -B -O -m pytest -q",
                        "```",
                        "",
                    ]
                ),
                encoding="utf-8",
                newline="\n",
            )
            # Allowed edit passes
            (repo / "src" / "ok.py").write_text("# ok2\n", encoding="utf-8")
            ok_res = _run_spec(str(spec), "--require-approved", "--check-diff-scope", base_sha, "--repo", str(repo))
            self.assertEqual(ok_res.returncode, 0, ok_res.stderr)

            # Untracked outside Allowed fails
            (repo / "untracked.py").write_text("# rogue\n", encoding="utf-8")
            bad_u = _run_spec(str(spec), "--check-diff-scope", base_sha, "--repo", str(repo))
            self.assertNotEqual(bad_u.returncode, 0)
            (repo / "untracked.py").unlink()

            # Dirty outside Allowed fails
            (repo / "src" / "bad.py").write_text("# dirty\n", encoding="utf-8")
            bad_d = _run_spec(str(spec), "--check-diff-scope", base_sha, "--repo", str(repo))
            self.assertNotEqual(bad_d.returncode, 0)

            # Committed outside Allowed fails
            subprocess.run(["git", "add", "src/bad.py"], cwd=repo, env=env, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "bad"], cwd=repo, env=env, check=True, capture_output=True)
            bad_c = _run_spec(str(spec), "--check-diff-scope", base_sha, "--repo", str(repo))
            self.assertNotEqual(bad_c.returncode, 0)

    def test_t10_live_parity(self) -> None:
        self.assertTrue(SCRIPT.is_file(), f"Missing {SCRIPT}")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            fake_repo = tmp / "repo"
            s_dir = fake_repo / "skills" / "gemini" / "flight-guard" / "scripts"
            s_dir.mkdir(parents=True)
            (s_dir / "check_training_health.py").write_text("# fg\n", encoding="utf-8")
            h_dir = fake_repo / "local-guard" / "hooks"
            h_dir.mkdir(parents=True)
            for name in ("runtime_guard.py", "protected_paths.py", "baseline_anchor.py"):
                (h_dir / name).write_text(f"# {name}\n", encoding="utf-8")

            target = tmp / "target"
            (target / "skills" / "flight-guard" / "scripts").mkdir(parents=True)
            (target / "skills" / "flight-guard" / "scripts" / "check_training_health.py").write_text("# fg\n", encoding="utf-8")
            hooks_t = tmp / "hooks_t"
            hooks_t.mkdir()
            for name in ("runtime_guard.py", "protected_paths.py", "baseline_anchor.py"):
                (hooks_t / name).write_text(f"# {name}\n", encoding="utf-8")

            ok = _run_spec(
                str(SPEC_FILE),
                "--check-live-parity",
                "--repo",
                str(fake_repo),
                "--target-root",
                str(target),
                "--hooks-root",
                str(hooks_t),
            )
            self.assertEqual(ok.returncode, 0, ok.stderr)

            # Drift fails
            (target / "skills" / "flight-guard" / "scripts" / "check_training_health.py").write_text("# DRIFT\n", encoding="utf-8")
            bad = _run_spec(
                str(SPEC_FILE),
                "--check-live-parity",
                "--repo",
                str(fake_repo),
                "--target-root",
                str(target),
                "--hooks-root",
                str(hooks_t),
            )
            self.assertNotEqual(bad.returncode, 0)

            # Missing target fails
            missing = _run_spec(
                str(SPEC_FILE),
                "--check-live-parity",
                "--repo",
                str(fake_repo),
                "--target-root",
                str(tmp / "nonexistent"),
            )
            self.assertNotEqual(missing.returncode, 0)

            # Combining --check-live-parity with --require-approved must NOT skip spec validation
            combo = _run_spec(
                str(tmp / "nonexistent_spec.md"),
                "--require-approved",
                "--check-live-parity",
                "--repo",
                str(fake_repo),
                "--target-root",
                str(target),
            )
            self.assertNotEqual(combo.returncode, 0)
            self.assertIn("MISSING_SPEC", combo.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
