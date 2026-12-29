"""Acceptance tests for v3.3.3 evidence, R3 parity, and coordinator Git."""

import ast
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TEST_FILE = Path(__file__).resolve()
REPO = TEST_FILE.parents[4]
SCRIPT = TEST_FILE.parents[1] / "scripts/extract_handoff_state.py"
RUNNER = SCRIPT.with_name("verify_runner.py")
HOOKS = REPO / "local-guard/hooks"
SPEC = importlib.util.spec_from_file_location("handoff_v333", SCRIPT)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError(f"Cannot import {SCRIPT}")
HANDOFF = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HANDOFF)
CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff\U00020000-\U000323af]")


class TestEvidence(unittest.TestCase):
    def setUp(self):
        self.sandbox = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.sandbox / "Demo"
        self.root.mkdir()

    def put(self, path, content="recorded output\n"):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def claim(self, evidence, expected=None):
        errors = []
        HANDOFF._validate_claim_evidence([f'- Measured evidence="{evidence}"'], self.root, errors)
        if expected is None:
            self.assertEqual(errors, [], evidence)
        else:
            self.assertEqual(len(errors), 1, (evidence, errors))
            self.assertTrue(errors[0].startswith(expected + ":"), errors)

    def archived(self, evidence, name="Phase_0_Action_Plan.md", metadata=""):
        return self.put(
            f"phases/completed/{name}",
            f"---\nstatus: COMPLETED\nverify_exit_code: 0\nverify_evidence: {evidence}\n{metadata}---\n",
        )

    def verify_archive(self, evidence, expected):
        card = self.archived(evidence)
        master = self.put("01_Demo_Master_Plan.md", "---\nplan_schema: 2\nplan_version: 1.0\nstatus: DONE\n---\n\n"
                          "## Hard Anchors\n- Keep inputs frozen.\n- Verify outputs.\n- Require independent review.\n\n"
                          f"## Checklist\n- [x] S1 @v1.0 card={card.name} Verify the phase\n")
        errors = HANDOFF.inspect_plan(self.root)["drift_errors"]
        if expected:
            self.assertEqual(errors, [], master)
        else:
            self.assertTrue(any(e.startswith("UNVERIFIED_COMPLETED_PHASE_CARD:") for e in errors), errors)

    def receipt(self):
        probe = self.put("test_probe.py", "import unittest\n\nclass Probe(unittest.TestCase):\n"
                         "    def test_value(self):\n        self.assertEqual(len('ok'), 2)\n")
        path = self.root / "logs/VERIFY_RECEIPT_wave1.json"
        path.parent.mkdir(exist_ok=True)
        run = subprocess.run(
            [sys.executable, "-B", "-O", str(RUNNER), "--cwd", str(self.root), "--output", str(path), "--",
             sys.executable, "-B", "-O", "-m", "pytest", "-p", "no:cacheprovider", "-q", probe.name],
            capture_output=True, text=True, encoding="utf-8", check=False,
        )
        self.assertEqual(run.returncode, 0, (run.stdout, run.stderr))
        return path

    def symlink(self, link, target, directory=False):
        try:
            link.symlink_to(target, target_is_directory=directory)
        except OSError as exc:
            self.skipTest(f"Symlinks unavailable: {exc}")

    def test_local_claim_name_boundaries(self):
        for path in ("reports/Recovery_Plan.md", "RECOVERY_PLAN2.md", "PLAN.md", "MigrationPlan.md", "PlanV2.md",
                     "Release_Roadmap.md", "SystemBlueprint.md", "PROGRESS.md", "00_SESSION_HANDOFF.md",
                     "01_Demo_Master_Plan.md", "phases/Phase_0_Contract.md", "Phases/Phase_0_Contract.md"):
            with self.subTest(path=path):
                self.put(path)
                self.claim(path, "CIRCULAR_CLAIM_EVIDENCE")
        for path in ("explanation.md", "EXPLANATION.md", "planar.md", "PLANAR.md", "myPLANAR.md",
                     "Research_Proposal_v2.md", "AGENTS.md"):
            with self.subTest(path=path):
                self.put(path)
                self.claim(path)

    def test_remote_claim_paths(self):
        for target in ("remote:`PROGRESS.md`:L2-L3,", "gpu01:/srv/phases/Phase_0_Contract.md",
                       "cluster:/srv/tmp/../phases/Phase_0_Contract.md",
                       r"gpu01:C:\srv\phases\Phase_0_Contract.md", "run:01_Demo_Master_Plan.md!",
                       "commit:(`00_SESSION_HANDOFF.md:L2`)", "remote:/phases/completed/PROGRESS.md"):
            with self.subTest(target=target):
                self.claim(target, "CIRCULAR_CLAIM_EVIDENCE")
        for target in ("remote:/srv/results.log", "gpu01:/phases/archived/Phase_0_Contract.md",
                       "run:Research_Proposal_v2.md", "commit:1234567"):
            self.claim(target)

    def test_archived_claim_exceptions(self):
        self.put("logs/pass.log")
        good = self.archived("logs/pass.log")
        self.claim(good.relative_to(self.root).as_posix())
        good_other = self.archived("logs/pass.log", "Phase_1.md")
        archived_dir = self.root / "phases/archived"
        archived_dir.mkdir()
        good_other.rename(archived_dir / good_other.name)
        self.claim("phases/archived/Phase_1.md")
        self.claim(f"phases/../phases/completed/{good.name}", "CIRCULAR_CLAIM_EVIDENCE")
        for name, evidence, metadata in (("PROGRESS.md", "logs/pass.log", ""),
                                         ("Phase_2.md", "missing.log", ""),
                                         ("Phase_3.md", "logs/pass.log", "status: COMPLETED\n")):
            with self.subTest(name=name):
                bad = self.archived(evidence, name, metadata)
                self.claim(bad.relative_to(self.root).as_posix(), "CIRCULAR_CLAIM_EVIDENCE")

    def test_claim_hardlink_alias(self):
        for index, target in enumerate(("PROGRESS.md", "docs/Recovery_Plan.md", "phases/Phase_0.md")):
            with self.subTest(target=target):
                alias = self.root / f"out{index}.log"
                os.link(self.put(target), alias)
                self.claim(alias.name, "CIRCULAR_CLAIM_EVIDENCE")

    def test_claim_symlink_alias(self):
        good = self.archived("logs/pass.log")
        self.put("logs/pass.log")
        self.symlink(self.root / "alias.md", good)
        self.claim("alias.md", "CIRCULAR_CLAIM_EVIDENCE")
        self.symlink(self.root / "alias-dir", good.parent, directory=True)
        self.claim(f"alias-dir/{good.name}", "CIRCULAR_CLAIM_EVIDENCE")

    def test_real_receipt_and_corruption_in_both_contexts(self):
        receipt = self.receipt()
        raw = receipt.read_text(encoding="utf-8")
        path = receipt.relative_to(self.root).as_posix()
        self.claim(path)
        self.verify_archive(path, True)
        parsed = json.loads(raw)
        stripped = {key: val for key, val in parsed.items() if key != "schema"}
        mutations = {
            "missing schema": json.dumps(stripped),
            "tampered digest": json.dumps({**parsed, "receipt_sha256": "0" * 64}),
            "corrupt JSON": "{",
            "duplicate key": raw.replace("{", '{"passed": true,', 1),
        }
        for key, value in (("passed", False), ("exit_code", 1), ("exit_code", False), ("red_exit_code", 0)):
            body = {k: v for k, v in parsed.items() if k != "receipt_sha256"}
            body[key] = value
            canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
            mutations[f"{key}={value}"] = json.dumps({**body, "receipt_sha256": hashlib.sha256(canonical).hexdigest()})
        for name, bad in mutations.items():
            with self.subTest(name=name):
                receipt.write_text(bad, encoding="utf-8")
                self.claim(path, "INVALID_VERIFY_RECEIPT")
                self.verify_archive(path, False)

    def test_receipt_path_integrity(self):
        receipt = self.receipt()
        external = self.sandbox / receipt.name
        external.write_bytes(receipt.read_bytes())
        for path in (external.as_posix(), f"../{external.name}", f"logs/../logs/{receipt.name}"):
            with self.subTest(path=path):
                self.claim(path, "INVALID_VERIFY_RECEIPT")
                self.verify_archive(path, False)
        hardlink = receipt.with_name("hardlink.json")
        os.link(receipt, hardlink)
        self.claim("logs/hardlink.json", "INVALID_VERIFY_RECEIPT")
        self.verify_archive("logs/hardlink.json", False)

    def test_receipt_symlinks(self):
        receipt = self.receipt()
        self.symlink(self.root / "VERIFY_RECEIPT_link.json", receipt)
        self.symlink(self.root / "alias-dir", receipt.parent, directory=True)
        for path in ("VERIFY_RECEIPT_link.json", f"alias-dir/{receipt.name}"):
            with self.subTest(path=path):
                self.claim(path, "INVALID_VERIFY_RECEIPT")
                self.verify_archive(path, False)

    @unittest.skipUnless(os.name == "nt", "Windows junctions only")
    def test_receipt_parent_junction(self):
        receipt = self.receipt()
        junction = self.root / "junction"
        run = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(receipt.parent)],
                             capture_output=True, check=False)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.addCleanup(junction.rmdir)
        target = f"junction/{receipt.name}"
        self.claim(target, "INVALID_VERIFY_RECEIPT")
        self.verify_archive(target, False)

    def test_archived_receipt_target_circularity(self):
        for target in ("PROGRESS.md", "AGENTS.md", "00_SESSION_HANDOFF.md", "reports/Recovery_Plan.md",
                       "phases/completed/output.log"):
            with self.subTest(target=target):
                self.put(target)
                self.verify_archive(target, False)
        for target in ("gpu01:`PROGRESS.md`!", "remote:/srv/phases/completed/Phase_1.md",
                       "cluster:/srv/AGENTS.md", "run:PROGRESS.md", "commit:PROGRESS.md"):
            with self.subTest(target=target):
                self.verify_archive(target, False)
        other = self.archived("commit:1234567", "Phase_1.md")
        self.verify_archive(other.relative_to(self.root).as_posix(), False)
        alias = self.root / "aliased.log"
        os.link(self.root / "reports/Recovery_Plan.md", alias)
        self.verify_archive(alias.name, False)
        self.put("archive/Research_Proposal_v2.md")
        self.verify_archive("archive/Research_Proposal_v2.md", True)
        self.verify_archive("gpu01:/srv/logs/VERIFY_RECEIPT_wave1.json", True)


class TestParityAndBudgets(unittest.TestCase):
    def test_r3_requires_opening_parity_table(self):
        profile = (REPO / "skills/gemini/redteam/profiles/ml-chem.md").read_text(encoding="utf-8")
        section = profile.split("### R3 ", 1)[1].split("### R4 ", 1)[0]
        header = ("| Spec Item | Master Plan / Phase Contract Requirement | Production Source (file:line) | "
                  "Measured Runtime Value | Parity Verdict |")
        self.assertTrue(header in section, "R3 parity table header is missing")
        preamble, table = section.split(header, 1)
        self.assertRegex(preamble.lower(), r"diff-only[^\n]*forbidden")
        self.assertIn("full production source", preamble.lower())
        self.assertIn("01_*_Master_Plan.md", preamble)
        self.assertIn("phases/", preamble)
        self.assertNotIn("Line-by-Line Tensor", preamble)
        rows = [line.lower() for line in table.splitlines() if line.startswith("|")][1:]
        self.assertEqual(len(rows), 6)
        for row, terms in zip(rows, (("backbone", "parameter count"),
                                      ("timestep", "noise", "sampling", "single-pass", "lr schedule", "non-generative"),
                                      ("loss", "masking", "denominator"), ("input features", "units", "scaler"),
                                      ("baseline", "control"), ("inference", "post-processing")), strict=True):
            for term in terms:
                self.assertIn(term, row)
        self.assertIn("P0 FAIL", section)
        skill = (REPO / "skills/gemini/redteam/SKILL.md").read_text(encoding="utf-8")
        item = re.search(r"(?m)^2\. .*Two-Stage Audit.*$", skill)
        self.assertIsNotNone(item)
        self.assertIn("never diff-only", item.group())
        self.assertIn("R3", item.group())

    def test_doc_budgets_and_language(self):
        limits = {
            "rules/GEMINI.template.md": (4000, None), "rules/AGENTS.template.md": (4000, None),
            "skills/gemini/redteam/SKILL.md": (3850, 40), "skills/gemini/redteam/profiles/ml-chem.md": (None, None),
            "skills/gemini/kickoff/SKILL.md": (4187, 55), "skills/gemini/kickoff/profiles/software.md": (None, 40),
            "skills/gemini/kickoff/profiles/ai-agent.md": (None, 40),
            "skills/gemini/kickoff/profiles/ml-chem.md": (None, 65),
            "skills/gemini/handoff/SKILL.md": (None, None), "README.md": (None, None),
            "docs/INSTALLATION.md": (None, None),
        }
        for path, (chars, lines) in limits.items():
            with self.subTest(path=path):
                doc = (REPO / path).read_text(encoding="utf-8")
                self.assertIsNone(CJK.search(doc), path)
                self.assertFalse(doc.startswith("\ufeff"))
                if chars is not None:
                    self.assertLessEqual(len(doc), chars)
                if lines is not None:
                    self.assertLessEqual(len(doc.splitlines()), lines)
                if "/profiles/" in path:
                    self.assertFalse(doc.lstrip().startswith("---"))

    def test_python_hygiene_and_locked_hashes(self):
        python_files = [SCRIPT, TEST_FILE, *(TEST_FILE.with_name(name) for name in (
            "test_handoff_redteam.py", "test_two_layer_plan.py", "test_v331_kickoff.py",
        ))]
        for path in python_files:
            with self.subTest(path=path.name):
                code = path.read_text(encoding="utf-8")
                self.assertEqual([node.lineno for node in ast.walk(ast.parse(code)) if isinstance(node, ast.Assert)], [])
                self.assertIsNone(CJK.search(code), path.name)
        self.assertNotIn("E:" + chr(92), SCRIPT.read_text(encoding="utf-8"))
        self.assertEqual(hashlib.sha256((HOOKS / "protected_paths.py").read_bytes()).hexdigest(),
                         "99edd1024a2e821a97e830751f12e26c656827172db64c86edec527fda342cc3")
        self.assertEqual(hashlib.sha256((HOOKS / "runtime_guard.py").read_bytes()).hexdigest(),
                         "80ae1242822539c3ad15277d3a8ff6b41d5084333de195f499f08005eb3155b3")


class TestCoordinatorGit(unittest.TestCase):
    def setUp(self):
        self.sandbox = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.sandbox / "Demo"
        self.home = self.sandbox / "home"
        self.home.mkdir()
        self.env = {**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home),
                    "GIT_CONFIG_GLOBAL": str(self.home / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_AUTHOR_NAME": "", "GIT_AUTHOR_EMAIL": " ",
                    "GIT_COMMITTER_NAME": " ", "GIT_COMMITTER_EMAIL": ""}

    def run_cmd(self, *argv, cwd=None, env=None, body=None, expected=0):
        run = subprocess.run(argv, cwd=cwd or self.sandbox, env=env, input=body, capture_output=True,
                             text=True, encoding="utf-8", check=False)
        self.assertEqual(run.returncode, expected, (argv, run.stdout, run.stderr))
        return run

    def git(self, *args, cwd=None):
        return self.run_cmd("git", *args, cwd=cwd or self.root).stdout.strip()

    def cli(self, *args, **kwargs):
        return self.run_cmd(sys.executable, "-B", "-O", str(SCRIPT), "--project-dir", str(self.root), *args, **kwargs)

    def test_init_commits_exact_scaffold_and_fallback_identity(self):
        self.cli("--init", "Demo", env=self.env)
        self.assertEqual(self.git("branch", "--show-current"), "dev/workspace")
        self.assertEqual(self.git("rev-parse", "main"), self.git("rev-parse", "HEAD"))
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")
        self.assertEqual(self.git("log", "-1", "--format=%an|%ae|%cn|%ce"),
                         "anti-drift-init|anti-drift-init@localhost|anti-drift-init|anti-drift-init@localhost")
        self.assertEqual(set(self.git("ls-files").splitlines()), {".gitignore", "AGENTS.md", "PROGRESS.md",
                         "01_Demo_Master_Plan.md", "phases/Phase_0_Contract.md"})
        ignore = (self.root / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertTrue({"__pycache__/", "*.py[cod]", ".pytest_cache/", ".ruff_cache/", ".venv/", "*.parquet",
                         "*.pt", "*.pth", "*.ckpt", "*.chk", "*.safetensors", "*.bin", "*.h5", "*.hdf5", "*.npz",
                         "*.npy", "*.tar", "*.tar.gz", "*.tgz", "*.zip", "*.7z", "data/raw/", "data/sealed/",
                         "checkpoints/", "!*.sha256", "!split_manifest.json", "!DATASET_CARD.md",
                         "!VERIFY_RECEIPT*.json"}.issubset(ignore))
        handoff = (self.root / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
        self.assertIn(f"| local (Demo) | dev/workspace | {self.git('rev-parse', '--short', 'HEAD')} | no |", handoff)
        self.cli("--lint")
        self.cli("--boot")

    def test_nested_init_ignores_stray_git_environment(self):
        self.git("init", "-b", "ancestor", cwd=self.sandbox)
        self.git("-c", "user.name=Test", "-c", "user.email=test@localhost", "commit", "--allow-empty", "-m", "Seed",
                 cwd=self.sandbox)
        head = self.git("rev-parse", "HEAD", cwd=self.sandbox)
        env = {**self.env, "GIT_DIR": str(self.sandbox / ".git"), "GIT_WORK_TREE": str(self.sandbox)}
        self.cli("--init", "Demo", env=env)
        self.assertEqual(Path(self.git("rev-parse", "--show-toplevel")).resolve(), self.root)
        self.assertEqual(self.git("branch", "--show-current"), "dev/workspace")
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.sandbox), head)
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=no", cwd=self.sandbox), "")

    def test_direct_python_init_preserves_preexisting_workspaces(self):
        self.root.mkdir()
        HANDOFF.init_coordinator_workspace(self.root, "Demo", "N/A-local-only", init_git=False)
        HANDOFF.init_coordinator_workspace(self.root, "Demo", "N/A-local-only")
        self.assertFalse((self.root / ".git").exists())
        (self.root / "00_SESSION_HANDOFF.md").unlink()
        HANDOFF.init_coordinator_workspace(self.root, "Demo", "N/A-local-only")
        self.assertFalse((self.root / ".git").exists())
        self.cli("--lint")

    def test_existing_git_toplevel_is_untouched(self):
        self.root.mkdir()
        self.git("init", "-b", "existing")
        self.git("-c", "user.name=Test", "-c", "user.email=test@localhost", "commit", "--allow-empty", "-m", "Seed")
        head = self.git("rev-parse", "HEAD")
        self.cli("--init", "Demo")
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("branch", "--list"), "* existing")
        self.assertEqual(self.git("ls-files"), "")
        self.assertFalse((self.root / ".gitignore").exists())
        self.assertFalse((self.root / "PROGRESS.md").exists())

    def test_no_git_opt_out_and_legacy_warning(self):
        result = self.cli("--lint", "--no-git", expected=1)
        self.assertIn("INVALID_ARGS: --no-git is only valid with --init <project_slug>", result.stderr)
        self.cli("--init", "Demo", "--no-git")
        self.assertFalse((self.root / ".git").exists())
        for mode in ("--lint", "--boot"):
            self.assertIn("LOCAL_WORKSPACE_NOT_GIT_WARNING", self.cli(mode).stdout)

    def test_runtime_guard_git_branch_compatibility(self):
        self.cli("--init", "Demo", env=self.env)
        for branch, decision in (("dev/workspace", "allow"), ("main", "deny")):
            self.git("checkout", branch)
            for cmd in ("git add -- AGENTS.md", 'git commit -m "docs: update coordinator"'):
                with self.subTest(branch=branch, cmd=cmd):
                    payload = {"hookEventName": "PreToolUse", "conversationId": "v333-init",
                               "cwd": str(self.root), "toolCall": {"id": "cmd-1", "name": "run_command",
                               "args": {"CommandLine": cmd}}}
                    run = self.run_cmd(sys.executable, "-B", "-O", str(HOOKS / "runtime_guard.py"),
                                       cwd=self.root, body=json.dumps(payload), env=self.env)
                    self.assertEqual(json.loads(run.stdout)["decision"], decision, run.stdout)
