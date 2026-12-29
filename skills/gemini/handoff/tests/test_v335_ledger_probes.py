"""RED-first acceptance tests for anti-drift-harness v3.3.5 Shared Core & Ledger v2 (T01-T02)."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
HANDOFF_SCRIPT = REPO / "skills" / "gemini" / "handoff" / "scripts" / "extract_handoff_state.py"
HEALTH_SCRIPT = REPO / "skills" / "gemini" / "flight-guard" / "scripts" / "check_training_health.py"
SCHEMAS_PATH = REPO / "skills" / "gemini" / "flight-guard" / "references" / "SCHEMAS_V2.json"
TEMPLATE_DIR = REPO / "templates" / "starter-kit"
CONTRACT_TEMPLATE = TEMPLATE_DIR / "contract.template.json"

SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_MANIFEST = "c" * 64
SHA_PROBES = "d" * 64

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


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load module from {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_schemas() -> dict[str, object]:
    return json.loads(SCHEMAS_PATH.read_text(encoding="utf-8"))


def _put(root: Path, rel: str, content: str | bytes) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8", newline="\n")
    return path


def _git_env() -> dict[str, str]:
    return {
        **os.environ,
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@localhost",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@localhost",
    }


def _init_git(root: Path) -> None:
    env = _git_env()
    subprocess.run(["git", "init", "-b", "main"], cwd=root, env=env, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=root, env=env, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@localhost"], cwd=root, env=env, check=True, capture_output=True)
    subprocess.run(["git", "config", "commit.gpgsign", "false"], cwd=root, env=env, check=True, capture_output=True)


def _git_commit(root: Path, msg: str) -> str:
    env = _git_env()
    subprocess.run(["git", "add", "-A"], cwd=root, env=env, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", msg], cwd=root, env=env, check=True, capture_output=True)
    proc = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _git_tag_baseline(root: Path, tag: str = "baseline/test/v0") -> None:
    subprocess.run(
        ["git", "tag", "-a", tag, "-m", "v0"],
        cwd=root,
        env=_git_env(),
        check=True,
        capture_output=True,
    )


def _make_v2_contract(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "claim_id": "CLM-001",
        "core_e2e_goal": "Keep end-to-end training and evaluation gates green.",
        "domain_redlines": ["No silent fallbacks or mocked acceptance tests"],
        "anchor_type": "local_baseline",
        "locked": True,
        "smoke_import_pkg": "app",
        "core_paths": ["src/"],
        "frozen_paths": ["contract.json", "tests/acceptance/"],
        "smoke_cmd": "python -B -O -m unittest discover -s tests/acceptance/",
        "split_level": "scaffold",
        "symmetry_group": "E3",
        "chiral_target": False,
        "telemetry_profile": "mlip",
        "test_manifest_sha256": SHA_MANIFEST,
        "decay_probe_schedule": {"min_steps": 200, "lr_ratio_max": 0.1},
        "declared_slices": ["hard_slice"],
        "trivial_baselines": ["mean_floor"],
        "kill_criteria": [{"metric": "val_loss", "op": ">", "threshold": 5.0, "at_step": 1000}],
        "declared_stage_switches": [],
        "domain_pack_order": ["mlip", "flow_ts", "gnn", "llm"],
        "spike_policy": {"rollback_quota": 2, "skip_window_batches": 200},
        "fork_budget_pct": 0.10,
    }
    data.update(overrides)
    return data


def _setup_locked_project(
    root: Path,
    *,
    contract_overrides: dict[str, object] | None = None,
    tag: str | None = "baseline/test/v0",
    with_plan: bool = True,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _init_git(root)
    contract = _make_v2_contract(**(contract_overrides or {}))
    cpath = _put(root, "contract.json", json.dumps(contract, indent=2) + "\n")
    if with_plan:
        _put(root, "AGENTS.md", "# AGENTS\n")
        _put(
            root,
            "01_Demo_Master_Plan.md",
            (
                "---\n"
                "title: Demo Master Plan\n"
                "project_code: demo\n"
                "plan_schema: 2\n"
                "plan_version: 1.0\n"
                "status: ACTIVE\n"
                "---\n\n"
                "# Demo Master Plan\n\n"
                "## 1. Global Anchors\n"
                "- Anchor one.\n"
                "- Anchor two.\n"
                "- Anchor three.\n\n"
                "## 2. Execution Checklist\n"
                "- [ ] S1 @v1.0 card=Phase_1.md First active step\n"
            ),
        )
        _put(
            root,
            "phases/Phase_1.md",
            (
                "---\n"
                "title: Phase 1\n"
                "plan_version: 1.0\n"
                "status: ACTIVE\n"
                "parent_plan: ../01_Demo_Master_Plan.md\n"
                "---\n\n"
                "## GOAL\n"
                "Run training with flight-guard v2.\n\n"
                "## CONTEXT\n"
                "Use locked v2 contract.\n\n"
                "## OUTPUT\n"
                "Produce verified training receipts.\n\n"
                "## BOUNDARY\n"
                "Only edit scoped paths.\n\n"
                "## VERIFY\n"
                "```bash\n"
                "python -B -O -m pytest -q tests\n"
                "```\n"
            ),
        )
    _git_commit(root, "init locked v2 project")
    if tag is not None:
        _git_tag_baseline(root, tag)
    return cpath


def _write_baseline(
    root: Path,
    rel: str,
    *,
    run_id: str = "run_01",
    recipe_sha256: str = SHA_A,
    v2: bool = True,
) -> Path:
    payload: dict[str, object] = {
        "schema": "preflight_baseline_v1",
        "run_id": run_id,
        "recipe_sha256": recipe_sha256,
        "baseline_step_ms_p50": 100.0,
        "output_dir": "/data/exp/run_01",
    }
    if v2:
        payload["health_schema"] = "training_health_v2"
        payload["probes_sha256"] = SHA_PROBES
    return _put(root, rel, json.dumps(payload, indent=2) + "\n")


def _write_probe_report(root: Path, rel: str, *, run_id: str, verdict: str, exit_code: int = 0) -> Path:
    payload = {"run_id": run_id, "verdict": verdict, "exit_code": exit_code}
    return _put(root, rel, json.dumps(payload, indent=2) + "\n")


def _write_ledger(root: Path, rows: list[dict[str, object] | str]) -> Path:
    lines = [r if isinstance(r, str) else json.dumps(r) for r in rows]
    return _put(root, "tracks/TRACK_LEDGER.jsonl", "\n".join(lines) + "\n")


def _run_start_row(
    run_id: str = "run_01",
    *,
    classification: str = "CONFIRMATORY",
    recipe_sha256: str = SHA_A,
    preflight_evidence: str = "logs/baseline_01.json",
    **extra: object,
) -> dict[str, object]:
    row: dict[str, object] = {
        "event_type": "RUN_START",
        "run_id": run_id,
        "classification": classification,
        "recipe_sha256": recipe_sha256,
        "what": f"Start {run_id}",
        "reason": "Preflight passed",
        "timing": "2026-12-28T10:00:00Z",
        "spine_invariant_impact": "NONE",
        "preflight_evidence": preflight_evidence,
    }
    row.update(extra)
    return row


def _probe_result_row(
    run_id: str,
    parent_run_id: str,
    *,
    classification: str = "CONFIRMATORY",
    probe_type: str = "WSD_FORK_DECAY",
    checkpoint_step: int = 1000,
    verdict: str = "RIVER_VALLEY_WAIT",
    compute_frac: float = 0.03,
    probe_evidence: str = "logs/probe_01.json",
    **extra: object,
) -> dict[str, object]:
    row: dict[str, object] = {
        "event_type": "PROBE_RESULT",
        "parent_run_id": parent_run_id,
        "run_id": run_id,
        "classification": classification,
        "what": f"Run {probe_type} on {run_id}",
        "reason": "Diagnose plateau before intervening",
        "timing": "2026-12-28T11:00:00Z",
        "spine_invariant_impact": "NONE",
        "probe_type": probe_type,
        "checkpoint_step": checkpoint_step,
        "verdict": verdict,
        "compute_frac": compute_frac,
        "probe_evidence": probe_evidence,
    }
    row.update(extra)
    return row


def _dead_end_row(
    run_id: str,
    *,
    classification: str = "CONFIRMATORY",
    checkpoint_step: int = 2000,
    killed_by: str = "R4_KILL_ESCALATION",
    revive_if: str = "data:add_10k_labeled_samples",
    dead_end_evidence: str | None = None,
    **extra: object,
) -> dict[str, object]:
    row: dict[str, object] = {
        "event_type": "DEAD_END",
        "run_id": run_id,
        "classification": classification,
        "what": f"Close {run_id}",
        "reason": "Kill criterion triggered",
        "timing": "2026-12-28T12:00:00Z",
        "spine_invariant_impact": "NONE",
        "checkpoint_step": checkpoint_step,
        "killed_by": killed_by,
        "revive_if": revive_if,
    }
    if dead_end_evidence is not None:
        row["dead_end_evidence"] = dead_end_evidence
    row.update(extra)
    return row


class TestT01SharedCoreContractAndTemplate(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_t01_schemas_v2_and_contract_template_sentinels(self) -> None:
        schemas = _load_schemas()
        self.assertEqual(schemas["schema_version"], "schemas_v2")
        contract_spec = schemas["contract_v2"]
        self.assertIsInstance(contract_spec, dict)

        template = json.loads(CONTRACT_TEMPLATE.read_text(encoding="utf-8"))
        # Preserve v3.3 starter-kit anchors
        self.assertIs(template["locked"], False)
        self.assertEqual(template["anchor_type"], "local_baseline")
        self.assertEqual(template["claim_id"], "CLM-001")

        # All v2 project-specific keys MUST exist with null sentinels
        for key in contract_spec["null_sentinel_keys"]:
            self.assertIn(key, template, f"Missing v2 null sentinel '{key}' in contract.template.json")
            self.assertIsNone(template[key], f"Template key '{key}' must default to null")

        # PI ceilings & defaults
        self.assertEqual(template["domain_pack_order"], ["mlip", "flow_ts", "gnn", "llm"])
        self.assertEqual(template["spike_policy"], {"rollback_quota": 2, "skip_window_batches": 200})
        self.assertEqual(template["fork_budget_pct"], 0.10)

        # Starter-kit 6-file preservation (test_v33_slim.py invariant)
        actual_files = {
            p.relative_to(TEMPLATE_DIR).as_posix()
            for p in TEMPLATE_DIR.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts
        }
        self.assertEqual(actual_files, EXPECTED_STARTER_FILES)

    def test_t01_load_locked_contract_parity_and_bypass_rejections(self) -> None:
        eh_mod = _load_module("extract_handoff_state_v335_t01", HANDOFF_SCRIPT)
        th_mod = _load_module("check_training_health_v335_t01", HEALTH_SCRIPT)
        self.assertTrue(hasattr(eh_mod, "_load_locked_contract"), "extract_handoff_state missing _load_locked_contract")
        self.assertTrue(hasattr(th_mod, "_load_locked_contract"), "check_training_health missing _load_locked_contract")

        # Positive: valid locked repo with baseline/* tag -> both return identical dict
        ok_repo = self.tmp / "ok_repo"
        cpath = _setup_locked_project(ok_repo)
        c_eh = eh_mod._load_locked_contract(cpath)
        c_th = th_mod._load_locked_contract(cpath)
        self.assertEqual(c_eh, c_th)
        self.assertTrue(c_eh["locked"])

        # Negative 1: forged contract outside git root (/tmp-style)
        forged_dir = self.tmp / "forged_outside"
        forged_dir.mkdir()
        forged_c = _put(forged_dir, "contract.json", json.dumps(_make_v2_contract()) + "\n")
        for label, loader in (("handoff", eh_mod._load_locked_contract), ("health", th_mod._load_locked_contract)):
            with self.subTest(case="forged_outside", loader=label), self.assertRaises(ValueError):
                loader(forged_c)

        # Negative 2: unlocked contract (locked: false) even with baseline/* tag
        unlk_repo = self.tmp / "unlocked_repo"
        unlk_c = _setup_locked_project(unlk_repo, contract_overrides={"locked": False})
        for label, loader in (("handoff", eh_mod._load_locked_contract), ("health", th_mod._load_locked_contract)):
            with self.subTest(case="unlocked", loader=label), self.assertRaises(ValueError):
                loader(unlk_c)

        # Negative 3: missing baseline/* tag (no HEAD fallback allowed)
        notag_repo = self.tmp / "notag_repo"
        notag_c = _setup_locked_project(notag_repo, tag=None)
        for label, loader in (("handoff", eh_mod._load_locked_contract), ("health", th_mod._load_locked_contract)):
            with self.subTest(case="missing_tag", loader=label), self.assertRaises(ValueError):
                loader(notag_c)

        # Negative 4: drifted contract vs baseline/* tag (dirty modification)
        drift_repo = self.tmp / "drift_repo"
        drift_c = _setup_locked_project(drift_repo)
        drifted_data = _make_v2_contract(fork_budget_pct=0.05)
        drift_c.write_text(json.dumps(drifted_data, indent=2) + "\n", encoding="utf-8", newline="\n")
        for label, loader in (("handoff", eh_mod._load_locked_contract), ("health", th_mod._load_locked_contract)):
            with self.subTest(case="drifted_dirty", loader=label), self.assertRaises(ValueError):
                loader(drift_c)

        # Negative 5: drifted contract committed AFTER baseline/* tag
        drift_commit_repo = self.tmp / "drift_commit_repo"
        drift_commit_c = _setup_locked_project(drift_commit_repo)
        drift_commit_c.write_text(
            json.dumps(_make_v2_contract(split_level="exact"), indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        _git_commit(drift_commit_repo, "weaken contract after tag")
        for label, loader in (("handoff", eh_mod._load_locked_contract), ("health", th_mod._load_locked_contract)):
            with self.subTest(case="drifted_committed", loader=label), self.assertRaises(ValueError):
                loader(drift_commit_c)

        # Negative 6: null sentinel on required v2 key
        null_repo = self.tmp / "null_repo"
        null_c = _setup_locked_project(null_repo, contract_overrides={"telemetry_profile": None})
        for label, loader in (("handoff", eh_mod._load_locked_contract), ("health", th_mod._load_locked_contract)):
            with self.subTest(case="null_v2_key", loader=label), self.assertRaises(ValueError):
                loader(null_c)

        # Negative 7: hardlink to contract.json (st_nlink > 1)
        hl_repo = self.tmp / "hl_repo"
        hl_c = _setup_locked_project(hl_repo)
        os.link(hl_c, hl_repo / "contract_alias.json")
        for label, loader in (("handoff", eh_mod._load_locked_contract), ("health", th_mod._load_locked_contract)):
            with self.subTest(case="hardlinked", loader=label), self.assertRaises(ValueError):
                loader(hl_c)


class TestT02LedgerV2ProbesAndLineage(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.mod = _load_module("extract_handoff_state_v335_t02", HANDOFF_SCRIPT)
        self.schemas = _load_schemas()

    def test_t02_event_types_and_allowlists_match_schemas_v2(self) -> None:
        ledger_spec = self.schemas["ledger_v2"]
        self.assertEqual(set(self.mod.INCIDENT_EVENT_TYPES), set(ledger_spec["event_types"]))

        # Verify verbatim L1132 error string on invalid event_type
        root = self.tmp / "bad_et"
        _setup_locked_project(root)
        _write_ledger(
            root,
            [
                {
                    "event_type": "BOGUS_TYPE",
                    "classification": "CONFIRMATORY",
                    "what": "x",
                    "reason": "y",
                    "timing": "2026-12-28T10:00:00Z",
                    "spine_invariant_impact": "NONE",
                }
            ],
        )
        errs = self.mod.inspect_plan(root)["drift_errors"]
        self.assertTrue(
            any("INVALID_TRACK_LEDGER: line 1 invalid event_type" in e for e in errs),
            errs,
        )

        # TRACK_EVENT forbids run_id (v3.3.4 lock) AND extra probe keys, but NOT verdict/probe_type
        for banned_key, val in (
            ("run_id", "r1"),
            ("probe_evidence", "logs/p.json"),
            ("dead_end_evidence", "logs/d.json"),
            ("compute_frac", 0.02),
            ("preflight_evidence", "logs/b.json"),
        ):
            with self.subTest(banned_on_track_event=banned_key):
                _write_ledger(
                    root,
                    [
                        {
                            "event_type": "TRACK_EVENT",
                            "classification": "CONFIRMATORY",
                            "what": "obs",
                            "reason": "audit",
                            "timing": "2026-12-28T10:00:00Z",
                            "spine_invariant_impact": "NONE",
                            banned_key: val,
                        }
                    ],
                )
                te_errs = self.mod.inspect_plan(root)["drift_errors"]
                self.assertTrue(any("INVALID_TRACK_LEDGER" in e for e in te_errs), (banned_key, te_errs))

        # Allowed benign metadata keys on TRACK_EVENT: verdict, probe_type
        _write_ledger(
            root,
            [
                {
                    "event_type": "TRACK_EVENT",
                    "classification": "CONFIRMATORY",
                    "what": "obs",
                    "reason": "audit",
                    "timing": "2026-12-28T10:00:00Z",
                    "spine_invariant_impact": "NONE",
                    "verdict": "NOTE",
                    "probe_type": "CUSTOM_NOTE",
                }
            ],
        )
        self.assertEqual(self.mod.inspect_plan(root)["drift_errors"], [])

        # Hard-coded allowlists in extract_handoff_state MUST match SCHEMAS_V2.json
        allowlists_spec = ledger_spec["allowlists"]
        for attr_name in ("RUN_START_ALLOWLIST", "PROBE_RESULT_ALLOWLIST", "DEAD_END_ALLOWLIST"):
            self.assertTrue(hasattr(self.mod, attr_name), f"extract_handoff_state missing {attr_name}")
        self.assertEqual(set(self.mod.RUN_START_ALLOWLIST), set(allowlists_spec["RUN_START"]))
        self.assertEqual(set(self.mod.PROBE_RESULT_ALLOWLIST), set(allowlists_spec["PROBE_RESULT"]))
        self.assertEqual(set(self.mod.DEAD_END_ALLOWLIST), set(allowlists_spec["DEAD_END"]))
        self.assertTrue(hasattr(self.mod, "PROBE_TYPES"), "extract_handoff_state missing PROBE_TYPES")
        self.assertEqual(set(self.mod.PROBE_TYPES), set(ledger_spec["probe_types"]))
        self.assertTrue(hasattr(self.mod, "SPIKE_TRIAGE_VERDICTS"), "extract_handoff_state missing SPIKE_TRIAGE_VERDICTS")
        self.assertEqual(set(self.mod.SPIKE_TRIAGE_VERDICTS), set(ledger_spec["spike_triage_verdicts"]))

    def test_t02_run_start_v2_baseline_and_single_active_confirmatory(self) -> None:
        root = self.tmp / "run_start_proj"
        _setup_locked_project(root)
        _write_baseline(root, "logs/baseline_01.json", run_id="run_01", recipe_sha256=SHA_A, v2=True)
        _write_baseline(root, "logs/baseline_02.json", run_id="run_02", recipe_sha256=SHA_B, v2=True)
        _write_baseline(root, "logs/baseline_v1.json", run_id="run_v1", recipe_sha256=SHA_A, v2=False)

        # Positive: single active CONFIRMATORY RUN_START with v2 baseline
        _write_ledger(root, [_run_start_row("run_01", preflight_evidence="logs/baseline_01.json")])
        self.assertEqual(self.mod.inspect_plan(root)["drift_errors"], [])

        # Positive: close run_01 via DEAD_END, then start run_02 CONFIRMATORY
        _write_ledger(
            root,
            [
                _run_start_row("run_01", preflight_evidence="logs/baseline_01.json"),
                _dead_end_row("run_01"),
                _run_start_row("run_02", recipe_sha256=SHA_B, preflight_evidence="logs/baseline_02.json"),
            ],
        )
        self.assertEqual(self.mod.inspect_plan(root)["drift_errors"], [])

        # Adversarial negatives
        neg_cases: list[tuple[str, list[dict[str, object]]]] = [
            (
                "v1_baseline_under_v2_contract",
                [_run_start_row("run_v1", preflight_evidence="logs/baseline_v1.json")],
            ),
            (
                "two_active_confirmatory_runs",
                [
                    _run_start_row("run_01", preflight_evidence="logs/baseline_01.json"),
                    _run_start_row("run_02", recipe_sha256=SHA_B, preflight_evidence="logs/baseline_02.json"),
                ],
            ),
            (
                "baseline_run_id_mismatch",
                [_run_start_row("run_other", preflight_evidence="logs/baseline_01.json")],
            ),
            (
                "baseline_recipe_sha_mismatch",
                [_run_start_row("run_01", recipe_sha256=SHA_B, preflight_evidence="logs/baseline_01.json")],
            ),
            (
                "circular_preflight_evidence_ledger",
                [_run_start_row("run_01", preflight_evidence="tracks/TRACK_LEDGER.jsonl")],
            ),
            (
                "circular_preflight_evidence_phase",
                [_run_start_row("run_01", preflight_evidence="phases/Phase_1.md")],
            ),
            (
                "banned_action_on_run_start",
                [_run_start_row("run_01", action="LOG_ONLY")],
            ),
            (
                "banned_intervention_class_on_run_start",
                [_run_start_row("run_01", intervention_class="INFRA_EQUIVALENT")],
            ),
            (
                "stray_key_on_run_start",
                [_run_start_row("run_01", rogue_key="x")],
            ),
            (
                "non_none_impact_on_run_start",
                [_run_start_row("run_01", spine_invariant_impact="LOSS_CHANGE")],
            ),
        ]
        for label, rows in neg_cases:
            with self.subTest(case=label):
                _write_ledger(root, rows)
                errs = self.mod.inspect_plan(root)["drift_errors"]
                self.assertTrue(any("INVALID_TRACK_LEDGER" in e for e in errs), (label, errs))

    def test_t02_probe_result_lineage_budget_quota_and_out_json(self) -> None:
        root = self.tmp / "probe_proj"
        _setup_locked_project(root)
        _write_baseline(root, "logs/baseline_01.json", run_id="run_01", recipe_sha256=SHA_A, v2=True)
        _write_probe_report(root, "logs/p_wsd.json", run_id="fork_01", verdict="RIVER_VALLEY_WAIT", exit_code=0)
        _write_probe_report(root, "logs/p_wsd2.json", run_id="fork_02", verdict="TRUE_PLATEAU_INTERVENE", exit_code=0)
        _write_probe_report(root, "logs/p_spike1.json", run_id="sp_01", verdict="STATE_BATCH_RESONANCE_SKIP", exit_code=0)
        _write_probe_report(root, "logs/p_spike2.json", run_id="sp_02", verdict="STATE_BATCH_RESONANCE_SKIP", exit_code=0)
        _write_probe_report(root, "logs/p_spike3.json", run_id="sp_03", verdict="STATE_BATCH_RESONANCE_SKIP", exit_code=0)
        _write_probe_report(root, "logs/p_cb.json", run_id="cb_01", verdict="HEALTHY", exit_code=0)
        _put(root, "logs/sweep_note.txt", "LR_BETA2_SWEEP metrics ok\n")

        # Positive: multi-hop lineage, producer-backed + enum-only probes, <= 0.10 budget, <= 2 skips, no hotpatch drift
        _write_ledger(
            root,
            [
                _run_start_row("run_01"),
                _probe_result_row("fork_01", "run_01", probe_type="WSD_FORK_DECAY", verdict="RIVER_VALLEY_WAIT", compute_frac=0.03, probe_evidence="logs/p_wsd.json"),
                _probe_result_row("fork_02", "fork_01", probe_type="WSD_FORK_DECAY", verdict="TRUE_PLATEAU_INTERVENE", compute_frac=0.02, probe_evidence="logs/p_wsd2.json"),
                _probe_result_row("sw_01", "run_01", probe_type="LR_BETA2_SWEEP", verdict="SWEEP_PASS", compute_frac=0.02, probe_evidence="logs/sweep_note.txt"),
                _probe_result_row("sp_01", "run_01", probe_type="SPIKE_TRIAGE", verdict="STATE_BATCH_RESONANCE_SKIP", compute_frac=0.01, probe_evidence="logs/p_spike1.json"),
                _probe_result_row("sp_02", "run_01", probe_type="SPIKE_TRIAGE", verdict="STATE_BATCH_RESONANCE_SKIP", compute_frac=0.01, probe_evidence="logs/p_spike2.json"),
                {
                    "event_type": "INTERVENTION",
                    "classification": "CONFIRMATORY",
                    "intervention_class": "INFRA_EQUIVALENT",
                    "run_id": "run_01",
                    "checkpoint_step": 1500,
                    "action": "RESUME_SAME_ARM",
                    "recipe_sha256": SHA_A,
                    "what": "Resume after infra restart",
                    "reason": "Node preemption",
                    "timing": "2026-12-28T13:00:00Z",
                    "spine_invariant_impact": "NONE",
                },
            ],
        )
        self.assertEqual(self.mod.inspect_plan(root)["drift_errors"], [])

        # Negative: FORK_BUDGET_EXCEEDED (0.06 + 0.05 = 0.11 > 0.10)
        _write_ledger(
            root,
            [
                _run_start_row("run_01"),
                _probe_result_row("fork_01", "run_01", compute_frac=0.06, probe_evidence="logs/p_wsd.json"),
                _probe_result_row("fork_02", "fork_01", verdict="TRUE_PLATEAU_INTERVENE", compute_frac=0.05, probe_evidence="logs/p_wsd2.json"),
            ],
        )
        errs = self.mod.inspect_plan(root)["drift_errors"]
        self.assertTrue(any("FORK_BUDGET_EXCEEDED" in e for e in errs), errs)

        # Negative: ROLLBACK_QUOTA_EXCEEDED (3rd STATE_BATCH_RESONANCE_SKIP when quota=2)
        _write_ledger(
            root,
            [
                _run_start_row("run_01"),
                _probe_result_row("sp_01", "run_01", probe_type="SPIKE_TRIAGE", verdict="STATE_BATCH_RESONANCE_SKIP", compute_frac=0.01, probe_evidence="logs/p_spike1.json"),
                _probe_result_row("sp_02", "run_01", probe_type="SPIKE_TRIAGE", verdict="STATE_BATCH_RESONANCE_SKIP", compute_frac=0.01, probe_evidence="logs/p_spike2.json"),
                _probe_result_row("sp_03", "run_01", probe_type="SPIKE_TRIAGE", verdict="STATE_BATCH_RESONANCE_SKIP", compute_frac=0.01, probe_evidence="logs/p_spike3.json"),
            ],
        )
        errs = self.mod.inspect_plan(root)["drift_errors"]
        self.assertTrue(any("ROLLBACK_QUOTA_EXCEEDED" in e for e in errs), errs)

        # Adversarial INVALID_TRACK_LEDGER cases
        neg_cases: list[tuple[str, list[dict[str, object]]]] = [
            (
                "ghost_parent",
                [_probe_result_row("fork_01", "ghost_root", probe_evidence="logs/p_wsd.json")],
            ),
            (
                "parent_starts_after_probe",
                [
                    _probe_result_row("fork_01", "run_01", probe_evidence="logs/p_wsd.json"),
                    _run_start_row("run_01"),
                ],
            ),
            (
                "self_parent_cycle",
                [
                    _run_start_row("run_01"),
                    _probe_result_row("fork_01", "fork_01", probe_evidence="logs/p_wsd.json"),
                ],
            ),
            (
                "classification_mismatch_vs_root",
                [
                    _run_start_row("run_01", classification="CONFIRMATORY"),
                    _probe_result_row("fork_01", "run_01", classification="EXPLORATORY", probe_evidence="logs/p_wsd.json"),
                ],
            ),
            (
                "compute_frac_zero",
                [
                    _run_start_row("run_01"),
                    _probe_result_row("fork_01", "run_01", compute_frac=0.0, probe_evidence="logs/p_wsd.json"),
                ],
            ),
            (
                "compute_frac_negative",
                [
                    _run_start_row("run_01"),
                    _probe_result_row("fork_01", "run_01", compute_frac=-0.02, probe_evidence="logs/p_wsd.json"),
                ],
            ),
            (
                "compute_frac_bool",
                [
                    _run_start_row("run_01"),
                    _probe_result_row("fork_01", "run_01", compute_frac=True, probe_evidence="logs/p_wsd.json"),  # type: ignore[arg-type]
                ],
            ),
            (
                "checkpoint_step_bool",
                [
                    _run_start_row("run_01"),
                    _probe_result_row("fork_01", "run_01", checkpoint_step=True, probe_evidence="logs/p_wsd.json"),  # type: ignore[arg-type]
                ],
            ),
            (
                "out_json_verdict_mismatch",
                [
                    _run_start_row("run_01"),
                    _probe_result_row("fork_01", "run_01", verdict="TRUE_PLATEAU_INTERVENE", probe_evidence="logs/p_wsd.json"),
                ],
            ),
            (
                "out_json_run_id_mismatch",
                [
                    _run_start_row("run_01"),
                    _probe_result_row("fork_99", "run_01", verdict="RIVER_VALLEY_WAIT", probe_evidence="logs/p_wsd.json"),
                ],
            ),
            (
                "enum_only_bad_verdict",
                [
                    _run_start_row("run_01"),
                    _probe_result_row("sw_01", "run_01", probe_type="GNS_CHECK", verdict="BOGUS_VERDICT", probe_evidence="logs/sweep_note.txt"),
                ],
            ),
            (
                "spike_triage_bad_verdict",
                [
                    _run_start_row("run_01"),
                    _probe_result_row("sp_01", "run_01", probe_type="SPIKE_TRIAGE", verdict="BOGUS_SPIKE", probe_evidence="logs/p_spike1.json"),
                ],
            ),
            (
                "circular_probe_evidence",
                [
                    _run_start_row("run_01"),
                    _probe_result_row("sw_01", "run_01", probe_type="GNS_CHECK", verdict="GNS_OK", probe_evidence="tracks/TRACK_LEDGER.jsonl"),
                ],
            ),
            (
                "banned_action_on_probe_result",
                [
                    _run_start_row("run_01"),
                    _probe_result_row("fork_01", "run_01", probe_evidence="logs/p_wsd.json", action="LOG_ONLY"),
                ],
            ),
            (
                "dead_end_stray_key",
                [
                    _run_start_row("run_01"),
                    _dead_end_row("run_01", unknown_field="nope"),
                ],
            ),
            (
                "dead_end_circular_evidence",
                [
                    _run_start_row("run_01"),
                    _dead_end_row("run_01", dead_end_evidence="01_Demo_Master_Plan.md"),
                ],
            ),
        ]
        for label, rows in neg_cases:
            with self.subTest(case=label):
                _write_ledger(root, rows)
                n_errs = self.mod.inspect_plan(root)["drift_errors"]
                self.assertTrue(any("INVALID_TRACK_LEDGER" in e for e in n_errs), (label, n_errs))

        # PI ceiling clamp violations in contract -> INVALID_TRACK_LEDGER
        for label, ov in (
            ("budget_above_0.10", {"fork_budget_pct": 0.25}),
            ("quota_above_2", {"spike_policy": {"rollback_quota": 5, "skip_window_batches": 200}}),
        ):
            with self.subTest(pi_ceiling=label):
                bad_proj = self.tmp / f"pi_{label}"
                _setup_locked_project(bad_proj, contract_overrides=ov)
                _write_baseline(bad_proj, "logs/baseline_01.json", run_id="run_01", recipe_sha256=SHA_A, v2=True)
                _write_probe_report(bad_proj, "logs/p_wsd.json", run_id="fork_01", verdict="RIVER_VALLEY_WAIT", exit_code=0)
                _write_ledger(
                    bad_proj,
                    [
                        _run_start_row("run_01"),
                        _probe_result_row("fork_01", "run_01", compute_frac=0.02, probe_evidence="logs/p_wsd.json"),
                    ],
                )
                c_errs = self.mod.inspect_plan(bad_proj)["drift_errors"]
                self.assertTrue(any("INVALID_TRACK_LEDGER" in e for e in c_errs), (label, c_errs))


if __name__ == "__main__":
    unittest.main(verbosity=2)
