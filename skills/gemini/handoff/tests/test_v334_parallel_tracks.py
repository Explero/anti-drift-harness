"""RED-first tests for anti-drift-harness v3.3.4 Modules 1, 2, and 5A (T01-T09, T11)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
SCRIPT = REPO / "skills" / "gemini" / "handoff" / "scripts" / "extract_handoff_state.py"


def _load_handoff_module():
    spec = importlib.util.spec_from_file_location("extract_handoff_state_v334", SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {SCRIPT}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _put(root: Path, rel: str, content: str | bytes) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8", newline="\n")
    return path


def _init_git(root: Path) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@localhost",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@localhost",
    }
    subprocess.run(["git", "init", "-b", "main"], cwd=root, env=env, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=root, env=env, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@localhost"], cwd=root, env=env, check=True, capture_output=True)


def _git_commit_all(root: Path, msg: str = "commit") -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@localhost",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@localhost",
    }
    subprocess.run(["git", "add", "-A"], cwd=root, env=env, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", msg], cwd=root, env=env, check=True, capture_output=True)
    proc = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root, env=env, check=True, capture_output=True, text=True)
    return proc.stdout.strip()


def _run_cli(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-O", str(SCRIPT), "--project-dir", str(root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def _make_schema2_plan(
    steps: list[str],
    *,
    version: str = "1.0",
    status: str = "ACTIVE",
) -> str:
    lines = [
        "---",
        "title: Demo Master Plan",
        "project_code: demo",
        "plan_schema: 2",
        f"plan_version: {version}",
        f"status: {status}",
        "---",
        "",
        "# Demo Master Plan",
        "",
        "## 1. Global Anchors",
        "- Anchor one for real inputs.",
        "- Anchor two for frozen contracts.",
        "- Anchor three for independent receipts.",
        "",
        "## 2. Execution Checklist",
        *steps,
        "",
    ]
    return "\n".join(lines)


def _make_legacy_plan(steps: list[str], *, version: str = "1.0") -> str:
    return "\n".join(
        [
            f"plan_version: {version}",
            "",
            "# Legacy Plan",
            "",
            "## Checklist",
            *steps,
            "",
        ]
    )


def _make_phase_card(
    *,
    status: str = "ACTIVE",
    version: str = "1.0",
    parent: str = "../01_Demo_Master_Plan.md",
    extra_fm: list[str] | None = None,
    verify_cmd: str = "python -B -O -m pytest -q tests",
    include_verify_fence: bool = True,
) -> str:
    fm = [
        "---",
        "title: Phase Card",
        f"plan_version: {version}",
        f"status: {status}",
        f"parent_plan: {parent}",
    ]
    if extra_fm:
        fm.extend(extra_fm)
    fm.append("---")
    verify_body = f"```bash\n{verify_cmd}\n```" if include_verify_fence else "TBD draft."
    return "\n".join(
        [
            *fm,
            "",
            "## GOAL",
            "Prove one concrete end-to-end deliverable.",
            "",
            "## CONTEXT",
            "Use frozen inputs and record logs in PROGRESS.md.",
            "",
            "## OUTPUT",
            "Produce target artifact under src/app.",
            "",
            "## BOUNDARY",
            "Only touch scoped paths. Exit DONE, INCOMPLETE, or BLOCKED.",
            "",
            "## VERIFY",
            verify_body,
            "",
        ]
    )


def _make_draft(
    *,
    status: str = "DRAFT",
    extra_fm: list[str] | None = None,
    body_lines: int = 12,
    pad_bytes: int = 0,
) -> str:
    fm = ["---", "title: Draft Phase", f"status: {status}"]
    if extra_fm:
        fm.extend(extra_fm)
    fm.append("---")
    lines = [*fm, "", "## GOAL", "Stage next phase safely without activating."]
    while len(lines) < body_lines:
        lines.append(f"- Draft note line {len(lines)}")
    text = "\n".join(lines) + "\n"
    if pad_bytes > 0:
        text += "x" * pad_bytes + "\n"
    return text


def _make_valid_receipt(root: Path, rel: str = "logs/VERIFY_RECEIPT.json") -> Path:
    body = {
        "schema": "verify_receipt_v1",
        "git_head": "a" * 40,
        "argv": ["python", "-B", "-O", "-m", "pytest", "-q"],
        "red_argv": ["python", "-B", "-O", "-m", "pytest", "-q", "-k", "red"],
        "exit_code": 0,
        "red_exit_code": 1,
        "passed": True,
        "duration_ms": 120,
        "stdout_sha256": "1" * 64,
        "stderr_sha256": "2" * 64,
        "tests_collected": 4,
        "tests_passed": 4,
        "tests_failed": 0,
        "tests_errors": 0,
    }
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    body["receipt_sha256"] = hashlib.sha256(canonical).hexdigest()
    return _put(root, rel, json.dumps(body, indent=2) + "\n")


def _make_ledger_row(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "classification": "CONFIRMATORY",
        "what": "Log baseline stability observation",
        "reason": "Keep audit trail intact",
        "timing": "2026-12-28T10:00:00Z",
        "spine_invariant_impact": "NONE",
    }
    row.update(overrides)
    return row


def _write_ledger(root: Path, rows: list[dict[str, object] | str]) -> Path:
    lines = [r if isinstance(r, str) else json.dumps(r) for r in rows]
    return _put(root, "tracks/TRACK_LEDGER.jsonl", "\n".join(lines) + "\n")


def _setup_schema2(root: Path, steps: list[str], cards: dict[str, str] | None = None, *, version: str = "1.0") -> None:
    _put(root, "AGENTS.md", "# AGENTS\n")
    _put(root, "01_Demo_Master_Plan.md", _make_schema2_plan(steps, version=version))
    if cards:
        for rel, body in cards.items():
            _put(root, rel, body)


class TestDraftStaging(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.tmp / "proj"
        self.root.mkdir()

    def test_t01_valid_draft_in_schema2_and_legacy(self) -> None:
        _setup_schema2(
            self.root,
            ["- [ ] S1 @v1.0 card=Phase_1.md First active step"],
            {
                "phases/Phase_1.md": _make_phase_card(),
                "phases/drafts/Phase_2_DRAFT.md": _make_draft(),
            },
        )
        wr = _run_cli(self.root, "--write-auto", "--gpu01-info", "N/A-local-only")
        self.assertEqual(wr.returncode, 0, wr.stderr)
        lr = _run_cli(self.root, "--lint", "--no-smoke")
        self.assertEqual(lr.returncode, 0, lr.stderr)
        self.assertIn("STAGED_DRAFT_NOTICE: phases/drafts/Phase_2_DRAFT.md", lr.stdout)
        self.assertIn("read-only staging; do not ingest into cold-boot", lr.stdout)

        # Legacy mode with valid draft stays legacy
        legacy = self.tmp / "legacy"
        legacy.mkdir()
        _put(legacy, "AGENTS.md", "# AGENTS\n")
        _put(legacy, "01_Demo_Master_Plan.md", _make_legacy_plan(["- [ ] S1 @v1.0 First legacy step"]))
        _put(legacy, "phases/drafts/Phase_2_DRAFT.md", _make_draft())
        mod = _load_handoff_module()
        plan = mod.inspect_plan(legacy)
        self.assertEqual(plan["mode"], "legacy")
        self.assertEqual(plan["drift_errors"], [])

    def test_t02_draft_rejections(self) -> None:
        cases: list[tuple[str, str, dict[str, str]]] = [
            ("bad_status", "PHASE_CARD_LIFECYCLE_ERROR", {"phases/drafts/D1.md": _make_draft(status="ACTIVE")}),
            (
                "third_draft",
                "DRAFT_CARD_LIMIT_EXCEEDED",
                {
                    "phases/drafts/D1.md": _make_draft(),
                    "phases/drafts/D2.md": _make_draft(),
                    "phases/drafts/D3.md": _make_draft(),
                },
            ),
            ("too_many_lines", "PHASE_CARD_TOO_LONG", {"phases/drafts/D1.md": _make_draft(body_lines=125)}),
            ("too_many_bytes", "PHASE_CARD_TOO_LONG", {"phases/drafts/D1.md": _make_draft(pad_bytes=25000)}),
            ("subdir", "PHASE_CARD_LIFECYCLE_ERROR", {"phases/drafts/sub/D1.md": _make_draft()}),
            ("clash_live", "PHASE_CARD_LIFECYCLE_ERROR", {"phases/drafts/Phase_1.md": _make_draft()}),
        ]
        for label, err_code, extras in cases:
            with self.subTest(case=label):
                case_dir = self.tmp / f"t02_{label}"
                case_dir.mkdir()
                cards = {"phases/Phase_1.md": _make_phase_card(), **extras}
                _setup_schema2(case_dir, ["- [ ] S1 @v1.0 card=Phase_1.md Step one"], cards)
                res = _run_cli(case_dir, "--write-auto", "--gpu01-info", "N/A-local-only")
                self.assertNotEqual(res.returncode, 0, res.stdout)
                self.assertIn(err_code, res.stderr)

        # Hardlink draft rejection (st_nlink > 1)
        hl_dir = self.tmp / "t02_hardlink"
        hl_dir.mkdir()
        _setup_schema2(hl_dir, ["- [ ] S1 @v1.0 card=Phase_1.md Step one"], {"phases/Phase_1.md": _make_phase_card()})
        src = _put(hl_dir, "outside_draft.md", _make_draft())
        (hl_dir / "phases" / "drafts").mkdir(parents=True, exist_ok=True)
        os.link(src, hl_dir / "phases" / "drafts" / "HL.md")
        res = _run_cli(hl_dir, "--write-auto", "--gpu01-info", "N/A-local-only")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("PHASE_CARD_LIFECYCLE_ERROR", res.stderr)

        # Symlink / junction dir rejection
        j_dir = self.tmp / "t02_junction"
        j_dir.mkdir()
        _setup_schema2(j_dir, ["- [ ] S1 @v1.0 card=Phase_1.md Step one"], {"phases/Phase_1.md": _make_phase_card()})
        target_dir = self.tmp / "ext_drafts"
        target_dir.mkdir()
        _put(target_dir, "D1.md", _make_draft())
        j_path = j_dir / "phases" / "drafts"
        if os.name == "nt":
            mk = subprocess.run(["cmd", "/c", "mklink", "/J", str(j_path), str(target_dir)], check=False, capture_output=True)
            self.assertEqual(mk.returncode, 0, mk.stderr)
        else:
            os.symlink(target_dir, j_path)
        res = _run_cli(j_dir, "--write-auto", "--gpu01-info", "N/A-local-only")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("PHASE_CARD_LIFECYCLE_ERROR", res.stderr)

    def test_t03_draft_expires_after_step(self) -> None:
        # S10 done does not expire S1 draft
        d1 = self.tmp / "t03_s10"
        d1.mkdir()
        _make_valid_receipt(d1, "logs/VERIFY_RECEIPT.json")
        _setup_schema2(
            d1,
            [
                "- [x] S10 @v1.0 card=Phase_0.md Completed ten",
                "- [ ] S1 @v1.0 card=Phase_1.md Still open one",
            ],
            {
                "phases/completed/Phase_0.md": _make_phase_card(
                    status="COMPLETED",
                    extra_fm=["verify_exit_code: 0", "verify_evidence: logs/VERIFY_RECEIPT.json"],
                ),
                "phases/Phase_1.md": _make_phase_card(),
                "phases/drafts/Next.md": _make_draft(extra_fm=["expires_after_step: S1"]),
            },
        )
        wr = _run_cli(d1, "--write-auto", "--gpu01-info", "N/A-local-only")
        self.assertEqual(wr.returncode, 0, wr.stderr)

        # S1 done and archived triggers EXPIRED_DRAFT_ERROR
        d2 = self.tmp / "t03_expired"
        d2.mkdir()
        _make_valid_receipt(d2, "logs/VERIFY_RECEIPT.json")
        _setup_schema2(
            d2,
            [
                "- [x] S1 @v1.0 card=Phase_0.md Completed one",
                "- [ ] S2 @v1.0 card=Phase_1.md Active two",
            ],
            {
                "phases/completed/Phase_0.md": _make_phase_card(
                    status="COMPLETED",
                    extra_fm=["verify_exit_code: 0", "verify_evidence: logs/VERIFY_RECEIPT.json"],
                ),
                "phases/Phase_1.md": _make_phase_card(),
                "phases/drafts/Next.md": _make_draft(extra_fm=["expires_after_step: S1"]),
            },
        )
        res = _run_cli(d2, "--write-auto", "--gpu01-info", "N/A-local-only")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("EXPIRED_DRAFT_ERROR", res.stderr)

        # 0-match and bad key
        for label, extra in (
            ("zero_match", ["expires_after_step: S99"]),
            ("bad_val", ["expires_after_step: bad/step"]),
        ):
            with self.subTest(case=label):
                dx = self.tmp / f"t03_{label}"
                dx.mkdir()
                _setup_schema2(
                    dx,
                    ["- [ ] S1 @v1.0 card=Phase_1.md Open one"],
                    {
                        "phases/Phase_1.md": _make_phase_card(),
                        "phases/drafts/Next.md": _make_draft(extra_fm=extra),
                    },
                )
                r = _run_cli(dx, "--write-auto", "--gpu01-info", "N/A-local-only")
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("PHASE_CARD_LIFECYCLE_ERROR", r.stderr)

    def test_t04_circular_draft_and_ledger_evidence(self) -> None:
        _setup_schema2(
            self.root,
            ["- [ ] S1 @v1.0 card=Phase_1.md Active one"],
            {
                "phases/Phase_1.md": _make_phase_card(),
                "phases/drafts/Next.md": _make_draft(),
            },
        )
        _write_ledger(self.root, [_make_ledger_row()])
        # Hardlink aliases
        os.link(self.root / "phases/drafts/Next.md", self.root / "draft_alias.log")
        os.link(self.root / "tracks/TRACK_LEDGER.jsonl", self.root / "ledger_alias.log")
        mod = _load_handoff_module()
        for target in (
            "phases/drafts/Next.md",
            "remote:phases/drafts/Next.md",
            "tracks/TRACK_LEDGER.jsonl",
            "remote:tracks/TRACK_LEDGER.jsonl",
            "draft_alias.log",
            "ledger_alias.log",
        ):
            with self.subTest(claim=target):
                errs: list[str] = []
                mod._validate_claim_evidence([f"- Did thing evidence={target}"], self.root, errs)
                self.assertTrue(any("CIRCULAR_CLAIM_EVIDENCE" in e for e in errs), errs)
                ok = mod._valid_receipt_evidence(self.root, self.root / "phases/completed/P0.md", target)
                self.assertFalse(ok, f"Expected archived verify_evidence rejection for {target}")


class TestMultiTrackAndLedger(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.tmp / "proj"
        self.root.mkdir()

    def test_t05_single_track_default_compat(self) -> None:
        _setup_schema2(
            self.root,
            ["- [ ] S1 @v1.0 deps=data card=Phase_1.md Single track work"],
            {"phases/Phase_1.md": _make_phase_card()},
        )
        wr = _run_cli(self.root, "--write-auto", "--gpu01-info", "N/A-local-only")
        self.assertEqual(wr.returncode, 0, wr.stderr)
        baton = (self.root / "00_SESSION_HANDOFF.md").read_text(encoding="utf-8")
        auto_lines = baton.splitlines()[:10]
        self.assertEqual(auto_lines[9], "<!-- /AUTO -->")
        self.assertTrue(auto_lines[4].startswith("Now:  - [ ] S1"))
        self.assertTrue(auto_lines[8].startswith("| gpu01 | N/A-local-only | - | - |"))

    def test_t06_multi_track_rejections(self) -> None:
        cases = [
            (
                "bad_track_id",
                ["- [ ] S1 @v1.0 track=BAD_ID card=P1.md Bad uppercase"],
                {"phases/P1.md": _make_phase_card(extra_fm=["track: bad"])},
                "INVALID_TRACK_ID",
            ),
            (
                "three_tracks",
                [
                    "- [ ] S1 @v1.0 track=a card=P1.md One",
                    "- [ ] S2 @v1.0 track=b card=P2.md Two",
                    "- [ ] S3 @v1.0 track=c card=P3.md Three",
                ],
                {},
                "PHASE_CARD_LIFECYCLE_ERROR",
            ),
            (
                "shared_card",
                [
                    "- [ ] S1 @v1.0 track=a card=P1.md One",
                    "- [ ] S2 @v1.0 track=b card=p1.md Two",
                ],
                {},
                "PHASE_CARD_LIFECYCLE_ERROR",
            ),
            (
                "track_sans_card",
                ["- [ ] S1 @v1.0 track=a Missing card"],
                {},
                "MISSING_STEP_CARD_BINDING",
            ),
            (
                "mixed_tagged_untagged",
                [
                    "- [ ] S1 @v1.0 track=a card=P1.md Tagged",
                    "- [ ] S2 @v1.0 card=P2.md Untagged",
                ],
                {},
                "PHASE_CARD_LIFECYCLE_ERROR",
            ),
            (
                "two_confirmatory",
                [
                    "- [ ] S1 @v1.0 track=main_t card=P1.md Main",
                    "- [ ] S2 @v1.0 track=other_t card=P2.md Other",
                ],
                {
                    "phases/P1.md": _make_phase_card(
                        extra_fm=["track: main_t", "track_class: CONFIRMATORY", "write_scope: src/a", "remote_worktree: exp/a"]
                    ),
                    "phases/P2.md": _make_phase_card(
                        extra_fm=["track: other_t", "write_scope: src/b", "remote_worktree: exp/b"]
                    ),
                },
                "MULTIPLE_CONFIRMATORY_TRACKS",
            ),
            (
                "two_exploratory",
                [
                    "- [ ] S1 @v1.0 track=sc1 card=P1.md Scout one",
                    "- [ ] S2 @v1.0 track=sc2 card=P2.md Scout two",
                ],
                {
                    "phases/P1.md": _make_phase_card(
                        extra_fm=[
                            "track: sc1",
                            "track_class: EXPLORATORY",
                            "spine_invariant_impact: NONE",
                            "max_delegations: 5",
                            "write_scope: src/a",
                            "remote_worktree: exp/a",
                        ]
                    ),
                    "phases/P2.md": _make_phase_card(
                        extra_fm=[
                            "track: sc2",
                            "track_class: EXPLORATORY",
                            "spine_invariant_impact: NONE",
                            "max_delegations: 5",
                            "write_scope: src/b",
                            "remote_worktree: exp/b",
                        ]
                    ),
                },
                "PHASE_CARD_LIFECYCLE_ERROR",
            ),
            (
                "superseded_track_no_reason",
                [
                    "- [~] S1 @v1.0 track=foo",
                    "- [x] S2 @v1.0 card=P0.md Done",
                ],
                {},
                "INVALID_SUPERSEDED_STEP",
            ),
        ]
        for label, steps, cards, err_code in cases:
            with self.subTest(case=label):
                case_dir = self.tmp / f"t06_{label}"
                case_dir.mkdir()
                _setup_schema2(case_dir, steps, cards)
                res = _run_cli(case_dir, "--write-auto", "--gpu01-info", "N/A-local-only")
                self.assertNotEqual(res.returncode, 0, res.stdout)
                self.assertIn(err_code, res.stderr)

        # track= in legacy mode rejected
        leg = self.tmp / "t06_legacy"
        leg.mkdir()
        _put(leg, "AGENTS.md", "# AGENTS\n")
        _put(leg, "01_Demo_Master_Plan.md", _make_legacy_plan(["- [ ] S1 @v1.0 track=foo Step"]))
        res = _run_cli(leg, "--write-auto", "--gpu01-info", "N/A-local-only")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("PHASE_CARD_LIFECYCLE_ERROR", res.stderr)

    def test_t07_spawn_time_fence(self) -> None:
        # Disjoint src/app vs src/app2 passes
        ok_dir = self.tmp / "t07_ok"
        ok_dir.mkdir()
        _setup_schema2(
            ok_dir,
            [
                "- [ ] S1 @v1.0 track=core card=P1.md Core step",
                "- [ ] S2 @v1.0 track=scout card=P2.md Scout step",
            ],
            {
                "phases/P1.md": _make_phase_card(
                    extra_fm=["track: core", "track_class: CONFIRMATORY", "write_scope: src/app", "remote_worktree: exp/core"]
                ),
                "phases/P2.md": _make_phase_card(
                    extra_fm=[
                        "track: scout",
                        "track_class: EXPLORATORY",
                        "spine_invariant_impact: NONE",
                        "max_delegations: 4",
                        "write_scope: src/app2",
                        "remote_worktree: exp/scout",
                    ]
                ),
            },
        )
        wr = _run_cli(
            ok_dir,
            "--write-auto",
            "--track-remote",
            "core=exp/core@1234567 dirty=no",
            "--track-remote",
            "scout=exp/scout@abcdef0 dirty=no",
        )
        self.assertEqual(wr.returncode, 0, wr.stderr)

        neg_cases = [
            ("overlap_ci", "Models/A", "models/a", "exp/a", "exp/b", "NONE", "4", "TRACK_BOUNDARY_OVERLAP"),
            ("spine_git", ".git/config", "src/b", "exp/a", "exp/b", "NONE", "4", "TRACK_BOUNDARY_OVERLAP"),
            ("spine_tracks", "tracks", "src/b", "exp/a", "exp/b", "NONE", "4", "TRACK_BOUNDARY_OVERLAP"),
            ("spine_contract", "contract.json", "src/b", "exp/a", "exp/b", "NONE", "4", "TRACK_BOUNDARY_OVERLAP"),
            ("wt_refs", "src/a", "src/b", "exp/a", "refs/heads/x", "NONE", "4", "TRACK_WORKTREE_COLLISION"),
            ("wt_main", "src/a", "src/b", "exp/a", "Main", "NONE", "4", "TRACK_WORKTREE_COLLISION"),
            ("wt_lock", "src/a", "src/b", "exp/a", "exp/b.lock", "NONE", "4", "TRACK_WORKTREE_COLLISION"),
            ("wt_dup", "src/a", "src/b", "exp/a", "EXP/A", "NONE", "4", "TRACK_WORKTREE_COLLISION"),
            ("scout_spine", "src/a", "src/b", "exp/a", "exp/b", "LOSS_CHANGE", "4", "EXPLORATORY_SPINE_IMPACT_FORBIDDEN"),
            ("scout_budget", "src/a", "src/b", "exp/a", "exp/b", "NONE", "0", "MISSING_SCOUT_BUDGET"),
        ]
        for label, s1, s2, w1, w2, impact, budget, err_code in neg_cases:
            with self.subTest(case=label):
                cd = self.tmp / f"t07_{label}"
                cd.mkdir()
                _setup_schema2(
                    cd,
                    [
                        "- [ ] S1 @v1.0 track=core card=P1.md Core",
                        "- [ ] S2 @v1.0 track=scout card=P2.md Scout",
                    ],
                    {
                        "phases/P1.md": _make_phase_card(
                            extra_fm=["track: core", "track_class: CONFIRMATORY", f"write_scope: {s1}", f"remote_worktree: {w1}"]
                        ),
                        "phases/P2.md": _make_phase_card(
                            extra_fm=[
                                "track: scout",
                                "track_class: EXPLORATORY",
                                f"spine_invariant_impact: {impact}",
                                f"max_delegations: {budget}",
                                f"write_scope: {s2}",
                                f"remote_worktree: {w2}",
                            ]
                        ),
                    },
                )
                res = _run_cli(
                    cd,
                    "--write-auto",
                    "--track-remote",
                    "core=exp/a@1234567 dirty=no",
                    "--track-remote",
                    "scout=exp/b@abcdef0 dirty=no",
                )
                self.assertNotEqual(res.returncode, 0, res.stdout)
                self.assertIn(err_code, res.stderr)

    def test_t08_two_track_round_trip_and_cli(self) -> None:
        _init_git(self.root)
        _setup_schema2(
            self.root,
            [
                "- [ ] S1 @v1.0 track=core card=P1.md Core work",
                "- [ ] S2 @v1.0 track=scout card=P2.md Scout work",
            ],
            {
                "phases/P1.md": _make_phase_card(
                    extra_fm=["track: core", "track_class: CONFIRMATORY", "write_scope: src/core", "remote_worktree: exp/core"]
                ),
                "phases/P2.md": _make_phase_card(
                    extra_fm=[
                        "track: scout",
                        "track_class: EXPLORATORY",
                        "spine_invariant_impact: NONE",
                        "max_delegations: 3",
                        "write_scope: src/scout",
                        "remote_worktree: exp/scout",
                    ]
                ),
            },
        )
        _git_commit_all(self.root, "init 2-track")

        # Write 2-track AUTO
        wr = _run_cli(
            self.root,
            "--write-auto",
            "--track-remote",
            "core=exp/core@1111111 dirty=no",
            "--track-remote",
            "scout=exp/scout@2222222 dirty=yes jobs=99",
        )
        self.assertEqual(wr.returncode, 0, wr.stderr)
        lr = _run_cli(self.root, "--lint", "--no-smoke")
        self.assertEqual(lr.returncode, 0, lr.stderr)
        self.assertIn("gpu01_expect='core=exp/core@1111111 dirty=no; scout=exp/scout@2222222 dirty=yes jobs=99'", lr.stdout)
        self.assertIn("computed_next='[core] S1 @v1.0 track=core card=P1.md Core work | [scout] S2 @v1.0 track=scout card=P2.md Scout work'", lr.stdout)

        # CLI conflicts / malformed --track-remote
        bad1 = _run_cli(self.root, "--write-auto", "--track-remote", "core_no_equals")
        self.assertNotEqual(bad1.returncode, 0)
        self.assertIn("INVALID_TRACK_REMOTE", bad1.stderr)
        bad2 = _run_cli(self.root, "--write-auto", "--track-remote", "core=bad_info", "--track-remote", "scout=exp/scout@2222222 dirty=no")
        self.assertNotEqual(bad2.returncode, 0)
        self.assertTrue("INVALID_GPU01_INFO" in bad2.stderr or "INVALID_TRACK_REMOTE" in bad2.stderr, bad2.stderr)
        bad3 = _run_cli(self.root, "--write-auto", "--gpu01-info", "N/A-local-only", "--track-remote", "core=exp/core@1111111 dirty=no")
        self.assertNotEqual(bad3.returncode, 0)
        self.assertIn("INVALID_TRACK_REMOTE", bad3.stderr)

        # Preserve CRLF, BOM, and post-/AUTO tail on rewrite
        baton_path = self.root / "00_SESSION_HANDOFF.md"
        orig = baton_path.read_text(encoding="utf-8").replace("\n", "\r\n")
        orig = orig.replace("## Ask PI\r\n- none", "## Ask PI\r\n- Keep me?")
        baton_path.write_bytes(b"\xef\xbb\xbf" + orig.encode("utf-8"))
        wr2 = _run_cli(
            self.root,
            "--write-auto",
            "--mode",
            "STUCK",
            "--track-remote",
            "core=exp/core@1111111 dirty=no",
            "--track-remote",
            "scout=exp/scout@2222222 dirty=no",
        )
        self.assertEqual(wr2.returncode, 0, wr2.stderr)
        raw_after = baton_path.read_bytes()
        self.assertTrue(raw_after.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"\r\n", raw_after)
        self.assertIn(b"- Keep me?", raw_after)
        lr2 = _run_cli(self.root, "--lint", "--no-smoke")
        self.assertEqual(lr2.returncode, 0, lr2.stderr)

        # K=1 uses live track's first open step & emits NEXT_PHASE_CARD_REQUIRED
        (self.root / "phases/P1.md").unlink()
        _git_commit_all(self.root, "drop P1")
        mod = _load_handoff_module()
        p_info = mod.inspect_plan(self.root)
        self.assertTrue(p_info["computed_now"].startswith("S2 "), p_info["computed_now"])
        self.assertTrue(any("NEXT_PHASE_CARD_REQUIRED" in n for n in p_info["notices"]), p_info["notices"])
        self.assertIsInstance(p_info["untracked_cards"], list)

    def test_t09_track_ledger_basic_validation(self) -> None:
        _setup_schema2(
            self.root,
            ["- [ ] S1 @v1.2 card=Phase_1.md Step one"],
            {"phases/Phase_1.md": _make_phase_card(version="1.2")},
            version="1.2",
        )
        # Historical version 1.1 on 1.2 passes
        _write_ledger(
            self.root,
            [_make_ledger_row(plan_version="1.1", spine_invariant_impact="ANCHOR_CHANGE")],
        )
        mod = _load_handoff_module()
        p = mod.inspect_plan(self.root)
        self.assertEqual(p["drift_errors"], [])

        # Future version 1.3 fails
        _write_ledger(
            self.root,
            [_make_ledger_row(plan_version="1.3", spine_invariant_impact="ANCHOR_CHANGE")],
        )
        p = mod.inspect_plan(self.root)
        self.assertTrue(any("INVALID_TRACK_LEDGER" in e for e in p["drift_errors"]), p["drift_errors"])

        # Duplicate JSON keys fail
        _write_ledger(self.root, ['{"classification":"CONFIRMATORY","classification":"CONFIRMATORY","what":"a","reason":"b","timing":"t","spine_invariant_impact":"NONE"}'])
        p = mod.inspect_plan(self.root)
        self.assertTrue(any("INVALID_TRACK_LEDGER" in e for e in p["drift_errors"]), p["drift_errors"])

        # EXPLORATORY non-NONE fails
        _write_ledger(self.root, [_make_ledger_row(classification="EXPLORATORY", spine_invariant_impact="METRIC_EDIT")])
        p = mod.inspect_plan(self.root)
        self.assertTrue(any("EXPLORATORY_SPINE_IMPACT_FORBIDDEN" in e for e in p["drift_errors"]), p["drift_errors"])

    def test_t11_incident_and_intervention_matrix(self) -> None:
        _setup_schema2(
            self.root,
            ["- [ ] S1 @v1.0 card=Phase_1.md Step one"],
            {"phases/Phase_1.md": _make_phase_card()},
            version="1.0",
        )
        _make_valid_receipt(self.root, "logs/VERIFY_RECEIPT_eq.json")
        sha_a = "a" * 64
        sha_b = "b" * 64
        mod = _load_handoff_module()

        # Valid: INCIDENT(LOG_ONLY) + INTERVENTION(PATCH_WITH_EQUIV_CHECK) + INFRA_EQUIVALENT RESUME_SAME_ARM on sha_b
        _write_ledger(
            self.root,
            [
                _make_ledger_row(
                    event_type="INCIDENT",
                    intervention_class="NUMERIC_STABILITY",
                    run_id="run_01",
                    checkpoint_step=100,
                    action="LOG_ONLY",
                    recipe_sha256=sha_a,
                ),
                _make_ledger_row(
                    event_type="INTERVENTION",
                    intervention_class="NUMERIC_STABILITY",
                    run_id="run_01",
                    checkpoint_step=100,
                    action="PATCH_WITH_EQUIV_CHECK",
                    recipe_sha256=sha_b,
                    equiv_evidence="logs/VERIFY_RECEIPT_eq.json",
                ),
                _make_ledger_row(
                    event_type="INTERVENTION",
                    intervention_class="INFRA_EQUIVALENT",
                    run_id="run_01",
                    checkpoint_step=200,
                    action="RESUME_SAME_ARM",
                    recipe_sha256=sha_b,
                ),
            ],
        )
        self.assertEqual(mod.inspect_plan(self.root)["drift_errors"], [])

        # Valid: SCIENTIFIC_CHANGE ABORT_AND_REFORK with invalidates_receipt
        _write_ledger(
            self.root,
            [
                _make_ledger_row(
                    event_type="INTERVENTION",
                    intervention_class="SCIENTIFIC_CHANGE",
                    run_id="run_02",
                    checkpoint_step=50,
                    action="ABORT_AND_REFORK",
                    recipe_sha256=sha_a,
                    invalidates_receipt="logs/VERIFY_RECEIPT_eq.json",
                )
            ],
        )
        self.assertEqual(mod.inspect_plan(self.root)["drift_errors"], [])

        neg_ledgers = [
            (
                "stray_track_event_key",
                [_make_ledger_row(run_id="run_01")],
                "INVALID_TRACK_LEDGER",
            ),
            (
                "intervention_log_only",
                [
                    _make_ledger_row(
                        event_type="INTERVENTION",
                        intervention_class="INFRA_EQUIVALENT",
                        run_id="run_01",
                        checkpoint_step=1,
                        action="LOG_ONLY",
                        recipe_sha256=sha_a,
                    )
                ],
                "INVALID_TRACK_LEDGER",
            ),
            (
                "infra_patch_forbidden",
                [
                    _make_ledger_row(
                        event_type="INTERVENTION",
                        intervention_class="INFRA_EQUIVALENT",
                        run_id="run_01",
                        checkpoint_step=1,
                        action="PATCH_WITH_EQUIV_CHECK",
                        recipe_sha256=sha_a,
                        equiv_evidence="logs/VERIFY_RECEIPT_eq.json",
                    )
                ],
                "CONFIRMATORY_HOTPATCH_FORBIDDEN",
            ),
            (
                "numeric_resume_forbidden",
                [
                    _make_ledger_row(
                        event_type="INTERVENTION",
                        intervention_class="NUMERIC_STABILITY",
                        run_id="run_01",
                        checkpoint_step=1,
                        action="RESUME_SAME_ARM",
                        recipe_sha256=sha_a,
                    )
                ],
                "CONFIRMATORY_HOTPATCH_FORBIDDEN",
            ),
            (
                "scientific_resume_forbidden",
                [
                    _make_ledger_row(
                        event_type="INTERVENTION",
                        intervention_class="SCIENTIFIC_CHANGE",
                        run_id="run_01",
                        checkpoint_step=1,
                        action="RESUME_SAME_ARM",
                        recipe_sha256=sha_a,
                    )
                ],
                "CONFIRMATORY_HOTPATCH_FORBIDDEN",
            ),
            (
                "scientific_patch_forbidden",
                [
                    _make_ledger_row(
                        event_type="INTERVENTION",
                        intervention_class="SCIENTIFIC_CHANGE",
                        run_id="run_01",
                        checkpoint_step=1,
                        action="PATCH_WITH_EQUIV_CHECK",
                        recipe_sha256=sha_a,
                        equiv_evidence="logs/VERIFY_RECEIPT_eq.json",
                    )
                ],
                "CONFIRMATORY_HOTPATCH_FORBIDDEN",
            ),
            (
                "second_patch_forbidden",
                [
                    _make_ledger_row(
                        event_type="INTERVENTION",
                        intervention_class="NUMERIC_STABILITY",
                        run_id="run_01",
                        checkpoint_step=10,
                        action="PATCH_WITH_EQUIV_CHECK",
                        recipe_sha256=sha_a,
                        equiv_evidence="logs/VERIFY_RECEIPT_eq.json",
                    ),
                    _make_ledger_row(
                        event_type="INTERVENTION",
                        intervention_class="NUMERIC_STABILITY",
                        run_id="run_01",
                        checkpoint_step=20,
                        action="PATCH_WITH_EQUIV_CHECK",
                        recipe_sha256=sha_b,
                        equiv_evidence="logs/VERIFY_RECEIPT_eq.json",
                    ),
                ],
                "CONFIRMATORY_HOTPATCH_FORBIDDEN",
            ),
            (
                "recipe_drift_on_resume",
                [
                    _make_ledger_row(
                        event_type="INCIDENT",
                        intervention_class="INFRA_EQUIVALENT",
                        run_id="run_01",
                        checkpoint_step=10,
                        action="LOG_ONLY",
                        recipe_sha256=sha_a,
                    ),
                    _make_ledger_row(
                        event_type="INTERVENTION",
                        intervention_class="INFRA_EQUIVALENT",
                        run_id="run_01",
                        checkpoint_step=10,
                        action="RESUME_SAME_ARM",
                        recipe_sha256=sha_b,
                    ),
                ],
                "CONFIRMATORY_HOTPATCH_FORBIDDEN",
            ),
            (
                "zombie_resume",
                [
                    _make_ledger_row(
                        event_type="INTERVENTION",
                        intervention_class="SCIENTIFIC_CHANGE",
                        run_id="run_01",
                        checkpoint_step=10,
                        action="ABORT_AND_REFORK",
                        recipe_sha256=sha_a,
                        invalidates_receipt="logs/VERIFY_RECEIPT_eq.json",
                    ),
                    _make_ledger_row(
                        event_type="INTERVENTION",
                        intervention_class="INFRA_EQUIVALENT",
                        run_id="run_01",
                        checkpoint_step=20,
                        action="RESUME_SAME_ARM",
                        recipe_sha256=sha_a,
                    ),
                ],
                "CONFIRMATORY_HOTPATCH_FORBIDDEN",
            ),
            (
                "unhashable_enum",
                [_make_ledger_row(classification=["CONFIRMATORY"])],
                "INVALID_TRACK_LEDGER",
            ),
            (
                "unstripped_value",
                [_make_ledger_row(what=" padded ")],
                "INVALID_TRACK_LEDGER",
            ),
        ]
        for label, rows, err_code in neg_ledgers:
            with self.subTest(case=label):
                _write_ledger(self.root, rows)
                errs = mod.inspect_plan(self.root)["drift_errors"]
                self.assertTrue(any(err_code in e for e in errs), (label, errs))

    def test_p1_01_return_to_single_track_after_closed_or_superseded_track(self) -> None:
        mod = _load_handoff_module()
        # Case A: completed [x] step with track=core followed by untagged open step + single-track live card
        d_done = self.tmp / "p1_01_done"
        d_done.mkdir()
        _make_valid_receipt(d_done, "logs/VERIFY_RECEIPT.json")
        _setup_schema2(
            d_done,
            [
                "- [x] S1 @v1.0 track=core card=P0.md Closed tracked step",
                "- [ ] S2 @v1.0 card=P1.md Single-track open step",
            ],
            {
                "phases/completed/P0.md": _make_phase_card(
                    status="COMPLETED",
                    extra_fm=["verify_exit_code: 0", "verify_evidence: logs/VERIFY_RECEIPT.json"],
                ),
                "phases/P1.md": _make_phase_card(),
            },
        )
        p_done = mod.inspect_plan(d_done)
        self.assertEqual(p_done["drift_errors"], [])
        self.assertEqual(p_done["open_tracks"], [])
        self.assertEqual(p_done["active_tracks"], [])

        # Case B: superseded [~] step with track=scout followed by untagged open step + 0-card Go/No-Go notice
        d_sup = self.tmp / "p1_01_sup"
        d_sup.mkdir()
        _setup_schema2(
            d_sup,
            [
                "- [~] S1 @v1.0 track=scout Replaced by S2",
                "- [ ] S2 @v1.0 card=P1.md Single-track open step",
            ],
        )
        p_sup = mod.inspect_plan(d_sup)
        self.assertEqual(p_sup["drift_errors"], [])
        self.assertEqual(p_sup["open_tracks"], [])
        self.assertTrue(any("NEXT_PHASE_CARD_REQUIRED" in n for n in p_sup["notices"]), p_sup["notices"])

    def test_p2_02_invalid_patch_evidence_does_not_mutate_active_recipe(self) -> None:
        _setup_schema2(
            self.root,
            ["- [ ] S1 @v1.0 card=Phase_1.md Step one"],
            {"phases/Phase_1.md": _make_phase_card()},
            version="1.0",
        )
        _make_valid_receipt(self.root, "logs/VERIFY_RECEIPT_eq.json")
        sha_a = "a" * 64
        sha_b = "b" * 64
        _write_ledger(
            self.root,
            [
                _make_ledger_row(
                    event_type="INCIDENT",
                    intervention_class="NUMERIC_STABILITY",
                    run_id="run_p2",
                    checkpoint_step=10,
                    action="LOG_ONLY",
                    recipe_sha256=sha_a,
                ),
                _make_ledger_row(
                    event_type="INTERVENTION",
                    intervention_class="NUMERIC_STABILITY",
                    run_id="run_p2",
                    checkpoint_step=10,
                    action="PATCH_WITH_EQUIV_CHECK",
                    recipe_sha256=sha_b,
                    equiv_evidence="logs/VERIFY_RECEIPT_eq.json",
                    resume_parity_evidence="logs/missing_parity.json",
                ),
                _make_ledger_row(
                    event_type="INTERVENTION",
                    intervention_class="INFRA_EQUIVALENT",
                    run_id="run_p2",
                    checkpoint_step=20,
                    action="RESUME_SAME_ARM",
                    recipe_sha256=sha_a,
                ),
            ],
        )
        errs = _load_handoff_module().inspect_plan(self.root)["drift_errors"]
        self.assertTrue(any("invalid resume_parity_evidence" in e for e in errs), errs)
        self.assertFalse(any("recipe_sha256 drifted" in e for e in errs), errs)


if __name__ == "__main__":
    unittest.main(verbosity=2)
