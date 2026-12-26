#!/usr/bin/env python3
"""RED-first acceptance tests for the v3.1-rev1 two-layer plan contract."""

from __future__ import annotations

import codecs
import importlib.util
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "extract_handoff_state.py"
RULES = SCRIPT.parents[4] / "rules"
EFLOW = Path(r"D:\Obsidian_vault\AI4chem\eFlow3D")
MASTER = "01_Demo_Master_Plan.md"
EFLOW_MASTER = "01_eFlow3D_Master_Plan.md"
BATON = "00_SESSION_HANDOFF.md"
P0 = "Phase_0_Contract.md"
P1 = "Phase_1_Contract.md"
HEADINGS = ("GOAL", "CONTEXT", "OUTPUT", "BOUNDARY", "VERIFY")
CHECKLIST = "## 3. Execution Checklist"
ANCHORS = (
    "- Keep input manifest digests stable across verification and release.",
    "- Keep held-out samples unavailable until the release review.",
    "- Require a successful independent smoke run before release.",
)
S1 = f"- [ ] S1 @v1.0 deps=data card={P0} Validate the input manifest"
S2 = f"- [ ] S2 @v1.0 deps=model card={P0} Validate the sample split"
S3 = f"- [ ] S3 @v1.0 deps=model card={P1} Review the release candidate"
LIVE_ERROR = "PHASE_CARD_LIFECYCLE_ERROR"
RECEIPT_ERROR = "UNVERIFIED_COMPLETED_PHASE_CARD"
SECTIONS_ERROR = "PHASE_CARD_BAD_SECTIONS"
LOG = "logs/p0_verify.log"
RECEIPT = f"verify_exit_code: 0\nverify_evidence: {LOG}\n"
VERIFY_SCRIPT = (
    "from pathlib import Path\n\n"
    "if not Path('AGENTS.md').read_bytes():\n"
    "    raise RuntimeError('fixture rules are empty')\n"
)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def put(root: Path, relative: str, content: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))
    return path


def plan(
    *steps: str, schema: str = "plan_schema: 2\n", status: str = "ACTIVE",
    anchors: tuple[str, ...] = ANCHORS,
) -> str:
    return "\n".join((
        "---", "title: Demo master plan", f"{schema}plan_version: 1.0", f"status: {status}",
        "---", "", "# Demo master plan", "", "## 1. Global Constitution & Hard Anchors",
        *anchors, "", "## 2. Coarse Phase Index & Go/No-Go Gates",
        "- Phase 0 checks data. Enter Phase 1 only after inspecting the Phase 0 receipt.",
        "", CHECKLIST, *(steps or (S1, S3)), "",
    ))


def phase_card(
    *, status: str = "ACTIVE", version: str = "1.0", parent: str = MASTER, receipt: str = "",
) -> str:
    return (
        "---\ntitle: Input manifest checks\nproject_code: demo\nphase: 0\n"
        f"plan_version: {version}\nstatus: {status}\nparent_plan: ../{parent}\n{receipt}---\n\n"
        "# Input manifest checks\n\n"
        "## GOAL\nValidate the input manifest before preparing the candidate.\n\n"
        "## CONTEXT\nThe source manifest is frozen for the verification run.\n\n"
        "## OUTPUT\nRecord each checked input ID in the phase log.\n\n"
        "## BOUNDARY\nKeep the hold-out samples sealed.\n\n"
        "## VERIFY\nRun the manifest smoke test.\n\n```bash\npython verify_phase.py\n```\n"
    )


def tick(step: str) -> str:
    return step.replace("[ ]", "[x]", 1)


def legacy_plan() -> str:
    return "plan_version: 1.0\n# Demo legacy plan\n## Execution Checklist\n" + (
        S1.replace(f" card={P0}", "") + "\n"
    )


def inspect(root: Path) -> dict:
    spec = importlib.util.spec_from_file_location("extract_handoff_state", SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot import {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.inspect_plan(root)


def run_cli(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-O", str(SCRIPT), "--project-dir", str(root), *args],
        capture_output=True, encoding="utf-8", check=False, timeout=15,
    )


def cli_result(result: subprocess.CompletedProcess[str]) -> str:
    return (
        f"{subprocess.list2cmdline(result.args)}\n"
        f"exit={result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )


def cli_ok(root: Path, *args: str) -> str:
    result = run_cli(root, *args)
    require(result.returncode == 0, cli_result(result))
    return result.stdout


def cli_rejects(root: Path, flag: str, code: str) -> None:
    result = run_cli(root, flag)
    require(
        result.returncode == 1 and re.search(rf"(?m)^{re.escape(code)}\b", result.stderr) is not None,
        f"Expected exit 1 with {code}\n{cli_result(result)}",
    )


def refresh(root: Path) -> None:
    cli_ok(root, "--write-auto", "--gpu01-info", "N/A-local-only")


def lint_and_boot(root: Path, *, notice: str = "") -> None:
    for flag in ("--lint", "--boot"):
        stdout = cli_ok(root, flag)
        require(notice in stdout, f"{flag} stdout missing {notice!r}: {stdout!r}")


def assert_mode(root: Path, mode: str) -> None:
    result = inspect(root)
    require(result.get("mode") == mode and result["drift_errors"] == [],
            f"{root}: expected mode={mode} with no drift, got mode={result.get('mode')!r}, "
            f"drift_errors={result['drift_errors']!r}")


def git(root: Path, *args: str) -> None:
    result = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
         "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args],
        cwd=root, capture_output=True, encoding="utf-8", errors="replace", check=False,
    )
    require(result.returncode == 0, cli_result(result))


class TestTwoLayerPlan(unittest.TestCase):
    def setUp(self) -> None:
        self.sandbox = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def project(self) -> Path:
        root = Path(tempfile.mkdtemp(dir=self.sandbox))
        put(root, "AGENTS.md", "# Demo fixture rules\nKeep sealed inputs out of development.\n")
        return root

    def live_project(self, *steps: str) -> Path:
        root = self.project()
        put(root, MASTER, plan(*steps))
        put(root, f"phases/{P0}", phase_card())
        put(root, "verify_phase.py", VERIFY_SCRIPT)
        refresh(root)
        return root

    def archive_p0(self, root: Path, receipt: str = RECEIPT) -> Path:
        (root / "phases" / P0).unlink()
        put(root, LOG, "manifest smoke test: 4 input IDs verified\n")
        return put(root, f"phases/completed/{P0}", phase_card(status="COMPLETED", receipt=receipt))

    def test_01_init_creates_schema2_anchors_bindings_and_draft(self) -> None:
        root = self.sandbox / "new"
        cli_ok(root, "--init", "Demo")
        master = (root / MASTER).read_text(encoding="utf-8-sig")
        metadata = master.split("\n## ", 1)[0].splitlines()
        require(metadata.count("plan_schema: 2") == 1, "--init master plan is missing plan_schema: 2")
        require(metadata.count("plan_version: 1.0") == 1, "--init master plan is missing plan_version: 1.0")
        require(len(master.splitlines()) <= 35, "--init master plan exceeds 35 lines")
        constitution = "## 1. Global Constitution & Hard Anchors\n"
        gates = "## 2. Coarse Phase Index & Go/No-Go Gates\n"
        require(0 <= master.find(constitution) < master.find(gates) < master.find(CHECKLIST),
                "--init master plan must put anchors and phase gates before the checklist")
        anchor_text = master.split(constitution, 1)[1].split(gates, 1)[0]
        bullets = re.findall(r"(?m)^[-*+][ \t]+(\S[^\n]*)$", anchor_text)
        placeholders = re.compile(
            r"^(?:todo\b|tbd\b|none\b|n/a\b|\u5f85\u5b9a|\u5f85\u586b|\u5f85\u62cd\u677f|\u65e0|\u4eba\u5de5\u786e\u8ba4|<[^>]+>|\?|\.\.\.)", re.IGNORECASE,
        )
        substantive = [bullet for bullet in bullets if not placeholders.match(bullet.strip())]
        require(len(substantive) >= 3, f"--init requires three substantive anchor bullets, got {bullets!r}")
        steps = re.findall(r"(?m)^- \[[ x~]\] .+$", master.split(CHECKLIST, 1)[1])
        require(bool(steps), "--init did not create execution steps")
        for step in steps:
            bindings = re.findall(r"(?<!\w)card=(\S+)", step)
            require(len(bindings) == 1 and re.fullmatch(r"Phase_\d+_Contract\.md", bindings[0]) is not None,
                    f"Missing canonical phase binding: {step}")
        card = root / "phases" / P0
        require(card.is_file(), f"--init did not create {card}")
        require("status: DRAFT" in card.read_text(encoding="utf-8-sig").splitlines(),
                "--init did not scaffold the phase as DRAFT")
        lint_and_boot(root)

    def test_02_init_rerun_preserves_legacy_mode(self) -> None:
        root = self.project()
        master = put(root, MASTER, legacy_plan())
        original = master.read_bytes()
        refresh(root)
        cli_ok(root, "--init", "Demo")
        require(not (root / "phases").exists(), "--init created phases/ for a legacy project")
        require(master.read_bytes() == original, "--init changed the existing legacy master plan")
        lint_and_boot(root)
        assert_mode(root, "legacy")

    def test_03_promote_draft_to_active_and_show_card(self) -> None:
        root = self.sandbox / "promote"
        cli_ok(root, "--init", "Demo")
        card = root / "phases" / P0
        require(card.is_file(), f"--init did not create {card} for promotion")
        require("status: DRAFT" in card.read_text(encoding="utf-8-sig").splitlines(),
                "Promotion must start from the generated DRAFT card")
        put(root, "verify_phase.py", VERIFY_SCRIPT)
        put(root, f"phases/{P0}", phase_card())
        git(root, "add", "--", "verify_phase.py", f"phases/{P0}")
        git(root, "commit", "-m", "Promote Phase 0")
        refresh(root)
        for flag in ("--lint", "--boot"):
            stdout = cli_ok(root, flag).replace("\\", "/")
            lines = [line for line in stdout.splitlines() if f"active_card=phases/{P0}" in line]
            require(any(re.search(r"\bACTIVE\b", line) for line in lines),
                    f"{flag} stdout must report active_card=phases/{P0} with ACTIVE status: {stdout!r}")

    def test_04_shared_phase_checks_receipt_only_after_last_step(self) -> None:
        root = self.live_project(S1, S2, S3)
        lint_and_boot(root)
        put(root, MASTER, plan(tick(S1), S2, S3))
        refresh(root)
        lint_and_boot(root)
        put(root, MASTER, plan(tick(S1), tick(S2), S3))
        cli_rejects(root, "--lint", RECEIPT_ERROR)

    def test_05_between_phases_gap_reports_next_card(self) -> None:
        root = self.live_project(S1, S2, S3)
        put(root, MASTER, plan(tick(S1), tick(S2), S3))
        self.archive_p0(root)
        refresh(root)
        lint_and_boot(root, notice="NEXT_PHASE_CARD_REQUIRED")

    def test_06_blocked_live_card_passes(self) -> None:
        root = self.live_project()
        put(root, f"phases/{P0}", phase_card(status="BLOCKED"))
        refresh(root)
        lint_and_boot(root)

    def test_07_done_requires_zero_live_cards(self) -> None:
        root = self.live_project(S1)
        put(root, MASTER, plan(tick(S1), status="DONE"))
        self.archive_p0(root)
        refresh(root)
        lint_and_boot(root)
        put(root, f"phases/{P1}", phase_card())
        cli_rejects(root, "--lint", LIVE_ERROR)

    def test_08_legacy_long_plan_and_unrelated_phases_doc_pass(self) -> None:
        root = self.project()
        legacy = legacy_plan()
        master = legacy + "Input manifest provenance is tracked separately.\n" * (95 - len(legacy.splitlines()))
        put(root, MASTER, master)
        for diagram in (False, True):
            with self.subTest(unrelated_diagram=diagram):
                if diagram:
                    put(root, "phases/diagram.md", "# Architecture diagram\n\nInput manifest -> frozen report\n")
                refresh(root)
                lint_and_boot(root)
                assert_mode(root, "legacy")

    def test_09_autodetected_eflow3d_synthetic_and_real_copy(self) -> None:
        with self.subTest(fixture="synthetic"):
            root = self.project()
            master_start = "---\ntitle: eFlow3D\nplan_version: 2.0\n---\n\n## Global Anchors\n"
            checklist = "\n## Execution Checklist\n- [ ] S1 @v2.0 deps=data Validate the canary inputs\n"
            filler = "- Record the input origin before freezing the canary split.\n"
            master = master_start + filler * (46 - len((master_start + checklist).splitlines())) + checklist
            put(root, EFLOW_MASTER, master)
            start = (
                "---\ntitle: Canary inputs\nplan_version: 2.0\nstatus: ACTIVE\n"
                f"parent_plan: ../{EFLOW_MASTER}\n---\n\n"
                "## GOAL\nFreeze the input checks for the canary run.\n\n---\n\n"
                "## CONTEXT\n\n### Input partitions\n"
            )
            end = (
                "\n---\n\n## OUTPUT\nPublish the frozen manifest and verification log.\n"
                "\n---\n\n## BOUNDARY\nKeep calibration inputs separate from evaluation.\n"
                "\n---\n\n## VERIFY\n1. Run the local canary check from the project directory.\n\n"
                "     ```bash\n     python verify_phase.py\n     ```\n"
            )
            context = "".join(
                f"- Input partition {index:03d} records dataset provenance, a stable row identifier, "
                "the source manifest digest, a count of rejected duplicate rows, and a check that evaluation "
                "IDs are absent from the tuning set.\n"
                for index in range(131 - len((start + end).splitlines()))
            )
            card = put(root, "phases/Phase_0_Label_Canary_and_Unified_Dataset.md", start + context + end)
            put(root, "verify_phase.py", VERIFY_SCRIPT)
            require(len(master.splitlines()) == 46 and len((start + context + end).splitlines()) == 131,
                    "Synthetic eFlow3D fixture line counts changed")
            require(19 * 1024 <= card.stat().st_size <= 21 * 1024,
                    f"Synthetic eFlow3D card must be about 20 KiB, got {card.stat().st_size} bytes")
            refresh(root)
            lint_and_boot(root, notice="auto2_notice")
            assert_mode(root, "auto2")
        with self.subTest(fixture="real temp copy"):
            if not EFLOW.is_dir():
                self.skipTest(f"Live project unavailable: {EFLOW}")
            root = self.project()
            shutil.copy2(EFLOW / EFLOW_MASTER, root / EFLOW_MASTER)
            if (EFLOW / "AGENTS.md").is_file():
                shutil.copy2(EFLOW / "AGENTS.md", root / "AGENTS.md")
            shutil.copytree(EFLOW / "phases", root / "phases")
            for archived_card in (root / "phases").rglob("*.md"):
                ev_m = re.search(
                    r"(?m)^verify_evidence:[ \t]*(\S[^\r\n]*?)[ \t]*$",
                    archived_card.read_text(encoding="utf-8-sig"),
                )
                if ev_m and ":" not in ev_m.group(1):
                    src_ev = EFLOW / ev_m.group(1)
                    if src_ev.is_file():
                        dst_ev = root / ev_m.group(1)
                        dst_ev.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src_ev, dst_ev)
            refresh(root)
            lint_and_boot(root)

    def test_10_inspect_live_reference_projects_read_only(self) -> None:
        for project, master, fallback_mode in (
            (Path(r"E:\test"), "01_ADCR_TS_Master_Plan.md", "legacy"),
            (EFLOW, EFLOW_MASTER, "auto2"),
        ):
            with self.subTest(project=str(project)):
                master_path = project / master
                if not master_path.is_file():
                    self.skipTest(f"Live master plan unavailable: {master_path}")
                has_schema2 = bool(
                    re.search(r"(?m)^plan_schema:[ \t]*2[ \t]*$", master_path.read_text(encoding="utf-8-sig"))
                )
                assert_mode(project, "schema2" if has_schema2 else fallback_mode)

    def test_11_schema_and_card_metadata_ignore_fence_and_comment_smuggling(self) -> None:
        malformed = {
            "quoted": 'plan_schema: "2"\n',
            "spaced colon": "plan_schema : 2\n",
            "fullwidth colon": "plan_schema\uff1a2\n",
            "duplicate": "plan_schema: 2\nplan_schema: 2\n",
            "wrong value": "plan_schema: 1\n",
            "after H2": "",
        }
        for label, schema in malformed.items():
            with self.subTest(schema=label):
                root = self.live_project()
                master = plan(schema=schema)
                if label == "after H2":
                    master = master.replace(f"{CHECKLIST}\n", f"{CHECKLIST}\nplan_schema: 2\n")
                put(root, MASTER, master)
                cli_rejects(root, "--lint", "PLAN_SCHEMA_UNPARSEABLE")
        for wrapper in ("```text\n{}\n```", "<!-- {} -->", "<!--\n{}\n-->"):
            with self.subTest(wrapper=wrapper, key="plan_schema"):
                root = self.project()
                put(root, MASTER, legacy_plan() + "\n" + wrapper.format("plan_schema: 2") + "\n")
                refresh(root)
                lint_and_boot(root)
                assert_mode(root, "legacy")
        for wrapper in ("```text\n{}\n```", "<!--\n{}\n-->"):
            for real, code in (("status: ACTIVE", LIVE_ERROR), ("## VERIFY", SECTIONS_ERROR)):
                with self.subTest(wrapper=wrapper, hidden=real):
                    root = self.live_project()
                    put(root, f"phases/{P0}", phase_card().replace(real, wrapper.format(real), 1))
                    cli_rejects(root, "--lint", code)

    def test_12_git_history_rejects_deleted_or_hidden_schema(self) -> None:
        for marker in ("", "```text\nplan_schema: 2\n```\n", "<!-- plan_schema: 2 -->\n"):
            with self.subTest(replacement=marker):
                root = self.live_project()
                git(root, "init", "-b", "main")
                git(root, "add", "AGENTS.md", MASTER, "phases", "verify_phase.py")
                git(root, "commit", "-m", "Record explicit schema 2")
                refresh(root)
                shutil.rmtree(root / "phases")
                put(root, MASTER, marker + legacy_plan())
                git(root, "add", "-A", "--", MASTER, "phases")
                git(root, "commit", "-m", "Remove explicit schema 2 and phase bindings")
                cli_rejects(root, "--lint", "PLAN_SCHEMA_DOWNGRADE")

    def test_13_strict_bindings_anchors_and_superseded_reason(self) -> None:
        variants = (
            ("completed binding", plan(tick(S1).replace(f" card={P0}", ""), S2, S3), "MISSING_STEP_CARD_BINDING"),
            ("open binding", plan(S1.replace(f" card={P0}", ""), S3), "MISSING_STEP_CARD_BINDING"),
            ("placeholder anchors", plan(anchors=(ANCHORS[0], "- TODO: add gate", "- TBD.", "- ")),
             "MASTER_PLAN_MISSING_ANCHORS"),
            ("bare superseded step", plan(f"- [~] S1 @v1.0 card={P0}", status="DONE"), "INVALID_SUPERSEDED_STEP"),
        )
        for label, master, code in variants:
            with self.subTest(variant=label):
                root = self.live_project()
                if label == "bare superseded step":
                    (root / "phases" / P0).unlink()
                put(root, MASTER, master)
                cli_rejects(root, "--lint", code)

    def test_14_cannot_tick_draft_with_other_steps_still_open(self) -> None:
        root = self.live_project(S1, S2, S3)
        put(root, f"phases/{P0}", phase_card(status="DRAFT"))
        refresh(root)
        lint_and_boot(root)
        put(root, MASTER, plan(tick(S1), S2, S3))
        cli_rejects(root, "--lint", LIVE_ERROR)

    def test_15_lifecycle_attacks(self) -> None:
        variants = (
            ("two live cards", f"phases/{P1}", "ACTIVE", False, plan()),
            ("wrong live card", f"phases/{P1}", "ACTIVE", True, plan()),
            ("nested future card", f"phases/future/{P1}", "ACTIVE", False, plan()),
            ("completed card left live", f"phases/{P0}", "COMPLETED", False, plan()),
            ("active card archived", f"phases/completed/{P0}", "ACTIVE", True, plan()),
            ("duplicate basename", f"phases/completed/{P0.lower()}", "COMPLETED", False, plan()),
            ("first open step archived", f"phases/completed/{P0}", "COMPLETED", True, plan()),
            ("future open step archived", f"phases/completed/{P1}", "COMPLETED", False, plan()),
            ("unknown status", f"phases/{P0}", "PLANNED", False, plan()),
            ("status with trailing comment", f"phases/{P0}", "ACTIVE # comment", False, plan()),
            ("superseded card left live", f"phases/{P0}", "ACTIVE", False,
             plan(f"- [~] S1 @v1.0 deps=data card={P0} Replaced by the new review gate", S3)),
        )
        for label, relative, status, remove_live, master in variants:
            with self.subTest(variant=label):
                root = self.live_project()
                if remove_live:
                    (root / "phases" / P0).unlink()
                put(root, MASTER, master)
                put(root, LOG, "verification succeeded\n")
                put(root, relative, phase_card(status=status, receipt=RECEIPT if status == "COMPLETED" else ""))
                cli_rejects(root, "--lint", LIVE_ERROR)

    def test_16_completion_receipt_attacks_and_valid_formats(self) -> None:
        invalid_receipts = {
            "missing exit code": f"verify_evidence: {LOG}\n",
            "nonzero exit code": f"verify_exit_code: 1\nverify_evidence: {LOG}\n",
            "duplicate exit code": "verify_exit_code: 1\n" + RECEIPT,
        }
        for evidence in (
            "AGENTS.md", MASTER, BATON, f"phases/completed/{P0}", "logs/empty.log", "logs/missing.log",
            "run:never-ran", "commit:not-a-sha",
        ):
            invalid_receipts[evidence] = f"verify_exit_code: 0\nverify_evidence: {evidence}\n"
        for label, receipt in invalid_receipts.items():
            with self.subTest(rejected=label):
                root = self.live_project()
                put(root, MASTER, plan(tick(S1), S3))
                put(root, "logs/empty.log", "")
                self.archive_p0(root, receipt)
                cli_rejects(root, "--lint", RECEIPT_ERROR)
        for evidence in (LOG, "gpu01:runs/p0/verify.log", "commit:79953030"):
            with self.subTest(accepted=evidence):
                root = self.live_project()
                put(root, MASTER, plan(tick(S1), S3))
                self.archive_p0(root, f"verify_exit_code: 0\nverify_evidence: {evidence}\n")
                refresh(root)
                lint_and_boot(root)

    def test_17_line_and_byte_caps_are_independent(self) -> None:
        for relative, content, lines, size, code in (
            (MASTER, plan(), 80, 16384, "MASTER_PLAN_TOO_LONG"),
            (f"phases/{P0}", phase_card(), 200, 32768, "PHASE_CARD_TOO_LONG"),
        ):
            for metric, excess in (
                ("lines", "Additional scope constraint.\n" * (lines + 1 - len(content.splitlines()))),
                ("bytes", "é" * (size // 2 + 1) + "\n"),
            ):
                with self.subTest(file=relative, metric=metric):
                    root = self.live_project()
                    path = put(root, relative, content + excess)
                    count = len(path.read_text(encoding="utf-8").splitlines())
                    actual_bytes = path.stat().st_size
                    if metric == "lines":
                        require(count == lines + 1 and actual_bytes <= size, f"Wrong line-cap fixture: {path}")
                    else:
                        require(count <= lines and actual_bytes > size, f"Wrong byte-cap fixture: {path}")
                    cli_rejects(root, "--lint", code)

    def test_18_card_version_and_parent_drift(self) -> None:
        for content, code in (
            (phase_card(version="2.0"), "PHASE_CARD_VERSION_DRIFT"),
            (phase_card(parent="01_Another_Master_Plan.md"), "PHASE_CARD_BAD_PARENT"),
        ):
            with self.subTest(code=code):
                root = self.live_project()
                put(root, f"phases/{P0}", content)
                cli_rejects(root, "--lint", code)

    def test_19_card_section_order_and_fence_boundaries(self) -> None:
        card = phase_card()
        outer = "````text\nOuter fence starts here.\n```\n{}\n````\n"
        preamble = "Non-metadata preamble line.\n" * 26
        variants = {
            "missing": card.replace("## VERIFY\n", ""),
            "reordered": card.replace("## CONTEXT", "## OUTPUT", 1).replace("## OUTPUT\nRecord", "## CONTEXT\nRecord"),
            "extra H2": card + "\n## Extra\nAnother heading.\n",
            "Setext H2": card + "\nExtra Heading\n---\n",
            "H1 after first H2": card.replace("## CONTEXT", "# Smuggled\n\n## CONTEXT"),
            "over 25 preamble lines": card.replace("## GOAL", preamble + "\n## GOAL"),
            "VERIFY hidden by four-backtick block": card.split("## VERIFY", 1)[0] + outer.format("## VERIFY"),
        }
        with self.subTest(four_backtick_fence="valid context"):
            root = self.live_project()
            put(root, f"phases/{P0}", card.replace("## OUTPUT", outer.format("## NotAHeading") + "\n## OUTPUT"))
            refresh(root)
            lint_and_boot(root)
        for label, content in variants.items():
            with self.subTest(variant=label):
                root = self.live_project()
                put(root, f"phases/{P0}", content)
                cli_rejects(root, "--lint", SECTIONS_ERROR)

    def test_20_reject_placeholder_section_bodies(self) -> None:
        for body in ("", "- TODO: fill", "TBD.", "<!-- fill me -->", "\u4eba\u5de5\u786e\u8ba4", "<insert here>"):
            with self.subTest(body=body):
                root = self.live_project()
                card = phase_card().replace("Record each checked input ID in the phase log.", body)
                put(root, f"phases/{P0}", card)
                cli_rejects(root, "--lint", "PHASE_CARD_EMPTY_SECTION")

    def test_21_reject_non_executable_and_vacuous_verify(self) -> None:
        variants = {
            "prose only": "",
            "json fence": '```json\n{"command": "python verify_phase.py"}\n```\n',
            "text fence": "```text\npython verify_phase.py\n```\n",
            "python pass": "```python\npass\n```\n",
        }
        for command in ("# echo ok", "true", ":", "echo ok", "exit 0", "pytest -q || true", "python test.py; true"):
            variants[command] = f"```bash\n{command}\n```\n"
        for label, block in variants.items():
            with self.subTest(variant=label):
                root = self.live_project()
                card = phase_card().split("```bash", 1)[0] + block
                put(root, f"phases/{P0}", card)
                cli_rejects(root, "--lint", "PHASE_CARD_NO_EXECUTABLE_VERIFY")

    def test_22_reject_unsafe_and_duplicate_card_paths(self) -> None:
        for binding in (
            "../AGENTS.md", r"phases\Phase_0.md", "C:rel.md", r"\outside.md", "phases/completed/P0.md",
            "phases/sub/P0.md", f"{P0} card={P1}",
        ):
            with self.subTest(binding=binding):
                root = self.live_project()
                put(root, MASTER, plan(S1.replace(f"card={P0}", f"card={binding}"), S3))
                cli_rejects(root, "--lint", "INVALID_PHASE_CARD_PATH")

    def test_23_invalid_card_write_auto_preserves_or_does_not_create_baton(self) -> None:
        for existing in (True, False):
            with self.subTest(existing_baton=existing):
                root = self.live_project()
                baton = root / BATON
                before = codecs.BOM_UTF8 + baton.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8")
                if existing:
                    baton.write_bytes(before)
                else:
                    baton.unlink()
                put(root, MASTER, plan(S1.replace("input manifest", "sample manifest"), S3))
                put(root, f"phases/{P0}", phase_card().split("## VERIFY", 1)[0])
                result = run_cli(root, "--write-auto", "--gpu01-info", "N/A-local-only")
                unchanged = (baton.is_file() and baton.read_bytes() == before) if existing else not baton.exists()
                expected_error = re.search(rf"(?m)^{SECTIONS_ERROR}\b", result.stderr) is not None
                require(result.returncode == 1 and expected_error and unchanged,
                        f"Expected {SECTIONS_ERROR} and untouched baton state, unchanged={unchanged}\n"
                        f"{cli_result(result)}")

    def test_24_rule_template_budgets_and_directives(self) -> None:
        for name in ("GEMINI", "AGENTS", "PHASE_CONTRACT"):
            with self.subTest(template=name):
                path = RULES / f"{name}.template.md"
                require(path.is_file(), f"Missing rule template: {path.name}")
                template = path.read_text(encoding="utf-8-sig")
                if name == "PHASE_CONTRACT":
                    require(len(template.splitlines()) <= 60, f"{path.name} exceeds 60 lines")
                    headings = tuple(re.findall(r"(?m)^##[ \t]+([^\n]+)$", template))
                    require(headings == HEADINGS, f"{path.name} has headings {headings!r}, expected {HEADINGS!r}")
                    fragments = ("phases/completed/", "verify_exit_code", "verify_evidence")
                else:
                    require(len(template) <= 4000, f"{path.name}: {len(template)} chars > 4000")
                    fragments = ("01_*_Master_Plan.md", "phases/")
                    if name == "AGENTS":
                        fragments += ("Trust locked tests over docs for facts",
                                      "Redlines, anchors, gates, BOUNDARY are never stale")
                for fragment in fragments:
                    require(fragment in template, f"{path.name} is missing {fragment!r}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
