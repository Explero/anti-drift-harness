"""RED-first acceptance tests for anti-drift-harness v3.3.5 Flight Guard v2 (T03-T14)."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
FG_DIR = REPO / "skills" / "gemini" / "flight-guard"
HEALTH_SCRIPT = FG_DIR / "scripts" / "check_training_health.py"
EVAL_SCRIPT = FG_DIR / "scripts" / "check_eval_integrity.py"
FORK_SCRIPT = FG_DIR / "scripts" / "check_fork_probe.py"
TELEMETRY_SCRIPT = REPO / "templates" / "flight-guard" / "flight_telemetry.py"
SCHEMAS_PATH = FG_DIR / "references" / "SCHEMAS_V2.json"
ASSETS_PATH = FG_DIR / "references" / "EXTERNAL_ASSETS.json"
PLAYBOOK_PATH = FG_DIR / "references" / "PLAYBOOK_INDEX.md"
QUARANTINE_PATH = FG_DIR / "references" / "QUARANTINE_OVERLAY.md"
SKILL_MD = FG_DIR / "SKILL.md"
ML_CHEM = REPO / "skills" / "gemini" / "redteam" / "profiles" / "ml-chem.md"

SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_CKPT_1 = "1" * 64
SHA_CKPT_2 = "2" * 64
SHA_MANIFEST_DEFAULT = "c" * 64
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def _git_env() -> dict[str, str]:
    return {
        **os.environ,
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@localhost",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@localhost",
    }


def _put(root: Path, rel: str, content: str | bytes) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8", newline="\n")
    return path


def _run_script(script: Path, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-O", str(script), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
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
        "test_manifest_sha256": SHA_MANIFEST_DEFAULT,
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


def _make_locked_repo(
    root: Path,
    *,
    contract_overrides: dict[str, object] | None = None,
    tag: str | None = "baseline/test/v0",
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    env = _git_env()
    subprocess.run(["git", "init", "-b", "main"], cwd=root, env=env, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=root, env=env, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@localhost"], cwd=root, env=env, check=True, capture_output=True)
    subprocess.run(["git", "config", "commit.gpgsign", "false"], cwd=root, env=env, check=True, capture_output=True)
    contract = _make_v2_contract(**(contract_overrides or {}))
    cpath = _put(root, "contract.json", json.dumps(contract, indent=2) + "\n")
    subprocess.run(["git", "add", "contract.json"], cwd=root, env=env, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "lock contract"], cwd=root, env=env, check=True, capture_output=True)
    if tag is not None:
        subprocess.run(["git", "tag", "-a", tag, "-m", "v0"], cwd=root, env=env, check=True, capture_output=True)
    return cpath


def _base_health_v1(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "schema": "training_health_v1",
        "run_id": "run_001",
        "recipe_sha256": SHA_A,
        "output_dir": "/data/exp/run_001",
        "step": 100,
        "step_ms_p50": 100.0,
        "data_wait_frac": 0.10,
        "goodput_frac": 0.90,
        "loss_curr": 1.0,
        "loss_median": 1.0,
        "loss_mad": 0.1,
        "nonfinite_steps_total": 0,
        "nonfinite_consec_steps": 0,
        "spike_persist_steps": 0,
        "spike_count_1k": 0,
        "grad_norm_curr": 1.0,
        "grad_norm_p95": 1.5,
        "grad_spike_consec_steps": 0,
        "scaler_scale": 1024.0,
        "scratch_free_gb": 200.0,
        "est_ckpt_gb": 10.0,
        "ckpt_age_sec": 60.0,
        "ckpt_interval_sec": 300.0,
        "resume_count": 0,
    }
    data.update(overrides)
    return data


def _base_health_v2(**overrides: object) -> dict[str, object]:
    data = _base_health_v1()
    data["schema"] = "training_health_v2"
    data["dynamics"] = {
        "val_loss_history": [2.0, 1.85, 1.70, 1.55, 1.40],
        "aa_noise_std": 0.02,
        "grad_norm_trend_ratio_1k": 1.05,
        "grad_clip_hit_rate_1k": 0.05,
        "grad_spike_score_1k": 0.8,
        "ema_raw_rel_gap": 0.02,
        "gns_b_noise_over_b_curr": 0.9,
        "logit_abs_max": 12.0,
    }
    data["domain_metrics"] = {
        "ef_grad_cosine": 0.40,
        "irrep_l_norm_ratio": 1.5,
        "equivariance_err": 1e-5,
        "tbin_stall_ratio": 1.0,
        "physical_canary_pass_rate": 0.98,
    }
    data.update(overrides)
    return data


def _base_preflight_probes(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "schema": "preflight_probes_v2",
        "run_id": "run_001",
        "recipe_sha256": SHA_A,
        "a1_split_disjointness": {
            "split_level": "scaffold",
            "overlap_count": 0,
        },
        "a2_data_conservation": {
            "n_in": 1000,
            "n_out": 960,
            "drop_counts": {"bad_smiles": 30, "duplicate": 10},
            "chem_invariants_preserved": True,
            "provenance_non_null": True,
            "cache_key_code_hash_verified": True,
            "norm_stats_train_only": True,
        },
        "a3_physics_symmetry": {
            "equivariance_err": 1e-6,
            "equivariance_tol": 1e-4,
            "parity_matches_contract": True,
            "conservative_force_err": 1e-4,
            "conservative_tol": 1e-3,
            "smooth_cutoff_ok": True,
            "max_neighbors_truncations": 0,
            "zero_com_prior": True,
        },
        "a4_training_mechanics": {
            "ga_probe_dtype": "float32",
            "varlen_ga_cos": 0.99999,
            "varlen_ga_rel_l2": 1e-5,
            "bf16_wd_underflow": False,
            "grad_scaler_fp16_match": True,
            "epoch_shuffle_ok": True,
            "eval_hygiene_ok": True,
            "ema_opt_steps_match": True,
            "param_group_audit_ok": True,
            "fp32_shadow_rel_err": 1e-4,
            "fp32_shadow_tol": 1e-2,
            "energy_fp32_reduction_ok": True,
        },
    }
    data.update(overrides)
    return data


def _base_crystal_ball(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "schema": "early_crystal_ball_v1",
        "run_id": "run_001",
        "cb1_step0_loss_ok": True,
        "cb2_grad_flow_ok": True,
        "cb3_overfit_batch_ok": True,
        "cb4_update_weight_ratio_ok": True,
        "cb5_grad_snr_ok": True,
        "cb6_activation_norm_ok": True,
        "cb7_weight_norm_ok": True,
        "cb8_dead_neuron_frac_ok": True,
        "cb9_lr_schedule_applied_ok": True,
        "cb10_finite_first_100_ok": True,
        "cb11_val_tracks_train_ok": True,
        "cb12_inside_aa_band": True,
    }
    data.update(overrides)
    return data


class TestT03PreflightV2(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_t03_v2_preflight_pass_baseline_and_v1_downgrade_blocked(self) -> None:
        repo = self.tmp / "repo"
        cpath = _make_locked_repo(repo)
        h_v2 = _put(self.tmp, "h_v2.json", json.dumps(_base_health_v2()) + "\n")
        h_v1 = _put(self.tmp, "h_v1.json", json.dumps(_base_health_v1()) + "\n")
        probes = _put(self.tmp, "probes.json", json.dumps(_base_preflight_probes()) + "\n")
        out_b = self.tmp / "baseline_v2.json"

        # Positive v2 preflight writes health_schema + probes_sha256
        res = _run_script(
            HEALTH_SCRIPT,
            "--mode",
            "preflight",
            "--health",
            str(h_v2),
            "--preflight-probes-json",
            str(probes),
            "--contract",
            str(cpath),
            "--out-baseline",
            str(out_b),
        )
        self.assertEqual(res.returncode, 0, (res.stdout, res.stderr))
        bdata = json.loads(out_b.read_text(encoding="utf-8"))
        self.assertEqual(bdata["schema"], "preflight_baseline_v1")
        self.assertEqual(bdata["health_schema"], "training_health_v2")
        expected_sha = hashlib.sha256(probes.read_bytes()).hexdigest()
        self.assertEqual(bdata["probes_sha256"], expected_sha)

        # Opus P2-E: _validate_baseline accepts ONLY health_schema & probes_sha256; arbitrary key -> exit 2
        bad_b = _put(self.tmp, "bad_baseline.json", json.dumps({**bdata, "rogue_key": 123}) + "\n")
        r_rogue = _run_script(
            HEALTH_SCRIPT,
            "--mode",
            "monitor",
            "--health",
            str(h_v2),
            "--baseline",
            str(bad_b),
            "--contract",
            str(cpath),
        )
        self.assertEqual(r_rogue.returncode, 2, (r_rogue.stdout, r_rogue.stderr))

        # V1_DOWNGRADE_FORBIDDEN via explicit --contract
        r_dg1 = _run_script(
            HEALTH_SCRIPT,
            "--mode",
            "preflight",
            "--health",
            str(h_v1),
            "--contract",
            str(cpath),
            "--out-baseline",
            str(self.tmp / "b_dg1.json"),
        )
        self.assertEqual(r_dg1.returncode, 2, (r_dg1.stdout, r_dg1.stderr))
        self.assertIn("V1_DOWNGRADE_FORBIDDEN", r_dg1.stderr + r_dg1.stdout)
        self.assertFalse((self.tmp / "b_dg1.json").exists())

        # V1_DOWNGRADE_FORBIDDEN via <cwd>/contract.json with non-null telemetry_profile
        r_dg2 = _run_script(
            HEALTH_SCRIPT,
            "--mode",
            "preflight",
            "--health",
            str(h_v1),
            "--out-baseline",
            str(self.tmp / "b_dg2.json"),
            cwd=repo,
        )
        self.assertEqual(r_dg2.returncode, 2, (r_dg2.stdout, r_dg2.stderr))
        self.assertIn("V1_DOWNGRADE_FORBIDDEN", r_dg2.stderr + r_dg2.stdout)

    def test_t03_preflight_probe_failures_and_ceilings(self) -> None:
        repo = self.tmp / "repo_neg"
        cpath = _make_locked_repo(repo)
        h_v2 = _put(self.tmp, "h_v2.json", json.dumps(_base_health_v2()) + "\n")

        # Gate failures -> exit 1 and MUST NOT write out-baseline
        fail_cases: list[tuple[str, dict[str, object], str]] = [
            ("run_id_mismatch", _base_preflight_probes(run_id="other_run"), "PROBES_RUN_ID_MISMATCH"),
            ("recipe_mismatch", _base_preflight_probes(recipe_sha256=SHA_B), "PROBES_RECIPE_SHA_MISMATCH"),
            (
                "weaker_split",
                _base_preflight_probes(a1_split_disjointness={"split_level": "inchikey14", "overlap_count": 0}),
                "SPLIT_LEVEL_WEAKER_THAN_CONTRACT",
            ),
            (
                "incomparable_split",
                _base_preflight_probes(a1_split_disjointness={"split_level": "formula", "overlap_count": 0}),
                "SPLIT_LEVEL_WEAKER_THAN_CONTRACT",
            ),
            (
                "a1_overlap",
                _base_preflight_probes(a1_split_disjointness={"split_level": "scaffold", "overlap_count": 3}),
                "A1_SPLIT_OVERLAP",
            ),
            (
                "a2_conservation",
                _base_preflight_probes(
                    a2_data_conservation={
                        **_base_preflight_probes()["a2_data_conservation"],  # type: ignore[dict-item]
                        "n_out": 950,
                    }
                ),
                "A2_ROW_CONSERVATION_MISMATCH",
            ),
            (
                "a3_nonconservative",
                _base_preflight_probes(
                    a3_physics_symmetry={
                        **_base_preflight_probes()["a3_physics_symmetry"],  # type: ignore[dict-item]
                        "conservative_force_err": 0.05,
                    }
                ),
                "A3_NONCONSERVATIVE_FORCE",
            ),
            (
                "a4_bf16_wd",
                _base_preflight_probes(
                    a4_training_mechanics={
                        **_base_preflight_probes()["a4_training_mechanics"],  # type: ignore[dict-item]
                        "bf16_wd_underflow": True,
                    }
                ),
                "A4_BF16_WD_UNDERFLOW",
            ),
        ]
        for label, payload, code in fail_cases:
            with self.subTest(fail_case=label):
                pp = _put(self.tmp, f"p_{label}.json", json.dumps(payload) + "\n")
                ob = self.tmp / f"b_{label}.json"
                r = _run_script(
                    HEALTH_SCRIPT,
                    "--mode",
                    "preflight",
                    "--health",
                    str(h_v2),
                    "--preflight-probes-json",
                    str(pp),
                    "--contract",
                    str(cpath),
                    "--out-baseline",
                    str(ob),
                )
                self.assertEqual(r.returncode, 1, (label, r.stdout, r.stderr))
                self.assertIn(code, r.stdout + r.stderr)
                self.assertFalse(ob.exists(), f"{label} must not write baseline")

        # Schema / ceiling / disallowed-NA errors -> exit 2 and no baseline write
        schema_cases: list[tuple[str, dict[str, object]]] = [
            (
                "equivariance_tol_above_ceiling",
                _base_preflight_probes(
                    a3_physics_symmetry={
                        **_base_preflight_probes()["a3_physics_symmetry"],  # type: ignore[dict-item]
                        "equivariance_tol": 1e-2,
                    }
                ),
            ),
            (
                "ga_probe_not_float32",
                _base_preflight_probes(
                    a4_training_mechanics={
                        **_base_preflight_probes()["a4_training_mechanics"],  # type: ignore[dict-item]
                        "ga_probe_dtype": "bfloat16",
                    }
                ),
            ),
            (
                "disallowed_na_on_mlip_conservative",
                _base_preflight_probes(
                    a3_physics_symmetry={
                        **_base_preflight_probes()["a3_physics_symmetry"],  # type: ignore[dict-item]
                        "conservative_force_err": {"applicable": False, "na_reason": "skip_it"},
                    }
                ),
            ),
            (
                "empty_na_reason",
                _base_preflight_probes(
                    a3_physics_symmetry={
                        **_base_preflight_probes()["a3_physics_symmetry"],  # type: ignore[dict-item]
                        "zero_com_prior": {"applicable": False, "na_reason": ""},
                    }
                ),
            ),
        ]
        for label, payload in schema_cases:
            with self.subTest(schema_case=label):
                pp = _put(self.tmp, f"s_{label}.json", json.dumps(payload) + "\n")
                ob = self.tmp / f"bs_{label}.json"
                r = _run_script(
                    HEALTH_SCRIPT,
                    "--mode",
                    "preflight",
                    "--health",
                    str(h_v2),
                    "--preflight-probes-json",
                    str(pp),
                    "--contract",
                    str(cpath),
                    "--out-baseline",
                    str(ob),
                )
                self.assertEqual(r.returncode, 2, (label, r.stdout, r.stderr))
                self.assertFalse(ob.exists())


class TestT04SplitGate(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_t04_split_gate_levels_leakage_time_and_tanimoto(self) -> None:
        repo = self.tmp / "repo_split"
        cpath = _make_locked_repo(repo, contract_overrides={"split_level": "scaffold"})

        # Positive scaffold with acyclic "" not colliding + Tanimoto warn (>= 0.85) still exit 0
        tr = _put(
            self.tmp,
            "tr.json",
            json.dumps(
                [
                    {"inchikey": "AAAAAAAAAAAAAA-BBBBBBBBBB-N", "inchikey14": "AAAAAAAAAAAAAA", "scaffold": "c1ccccc1"},
                    {"inchikey": "GGGGGGGGGGGGGG-HHHHHHHHHH-N", "inchikey14": "GGGGGGGGGGGGGG", "scaffold": ""},
                ]
            ),
        )
        va = _put(
            self.tmp,
            "va.json",
            json.dumps([{"inchikey": "CCCCCCCCCCCCCC-DDDDDDDDDD-N", "inchikey14": "CCCCCCCCCCCCCC", "scaffold": "C1CCCCC1"}]),
        )
        te = _put(
            self.tmp,
            "te.json",
            json.dumps([{"inchikey": "EEEEEEEEEEEEEE-FFFFFFFFFF-N", "inchikey14": "EEEEEEEEEEEEEE", "scaffold": ""}]),
        )
        tani = _put(self.tmp, "tani.json", json.dumps({"max_nn_sim": 0.91}))
        r_ok = _run_script(
            EVAL_SCRIPT,
            "--mode",
            "split-gate",
            "--train",
            str(tr),
            "--val",
            str(va),
            "--test",
            str(te),
            "--split-level",
            "scaffold",
            "--contract",
            str(cpath),
            "--tanimoto-summary-json",
            str(tani),
        )
        self.assertEqual(r_ok.returncode, 0, (r_ok.stdout, r_ok.stderr))
        self.assertIn("HIGH_TANIMOTO_NN_WARN", r_ok.stdout)

        # Negative: val-test scaffold leakage -> exit 1
        te_leak = _put(
            self.tmp,
            "te_leak.json",
            json.dumps([{"inchikey": "EEEEEEEEEEEEEE-FFFFFFFFFF-N", "inchikey14": "EEEEEEEEEEEEEE", "scaffold": "C1CCCCC1"}]),
        )
        r_leak = _run_script(
            EVAL_SCRIPT,
            "--mode",
            "split-gate",
            "--train",
            str(tr),
            "--val",
            str(va),
            "--test",
            str(te_leak),
            "--split-level",
            "scaffold",
            "--contract",
            str(cpath),
        )
        self.assertEqual(r_leak.returncode, 1, (r_leak.stdout, r_leak.stderr))
        self.assertIn("SPLIT_LEAKAGE_DETECTED", r_leak.stdout + r_leak.stderr)

        # Negative: weaker or incomparable split_level -> exit 1
        for lvl in ("inchikey14", "formula", "rxn_core"):
            with self.subTest(weaker_or_incomp=lvl):
                r_wk = _run_script(
                    EVAL_SCRIPT,
                    "--mode",
                    "split-gate",
                    "--train",
                    str(tr),
                    "--val",
                    str(va),
                    "--test",
                    str(te),
                    "--split-level",
                    lvl,
                    "--contract",
                    str(cpath),
                )
                self.assertEqual(r_wk.returncode, 1, (lvl, r_wk.stdout, r_wk.stderr))
                self.assertIn("SPLIT_LEVEL_WEAKER_THAN_CONTRACT", r_wk.stdout + r_wk.stderr)

        # Schema error: inchikey14 != inchikey[:14] -> exit 2
        te_bad14 = _put(
            self.tmp,
            "te_bad14.json",
            json.dumps([{"inchikey": "EEEEEEEEEEEEEE-FFFFFFFFFF-N", "inchikey14": "ZZZZZZZZZZZZZZ", "scaffold": "c1ccncc1"}]),
        )
        r_bad14 = _run_script(
            EVAL_SCRIPT,
            "--mode",
            "split-gate",
            "--train",
            str(tr),
            "--val",
            str(va),
            "--test",
            str(te_bad14),
            "--split-level",
            "scaffold",
            "--contract",
            str(cpath),
        )
        self.assertEqual(r_bad14.returncode, 2, (r_bad14.stdout, r_bad14.stderr))

        # UTC time split positive & negative
        repo_t = self.tmp / "repo_time"
        ct_path = _make_locked_repo(repo_t, contract_overrides={"split_level": "time"})
        t_tr = _put(self.tmp, "t_tr.json", json.dumps([{"inchikey": "AAAAAAAAAAAAAA-BBBBBBBBBB-N", "inchikey14": "AAAAAAAAAAAAAA", "timestamp": "2024-01-01T00:00:00Z"}]))
        t_va = _put(self.tmp, "t_va.json", json.dumps([{"inchikey": "CCCCCCCCCCCCCC-DDDDDDDDDD-N", "inchikey14": "CCCCCCCCCCCCCC", "timestamp": "2025-01-01T00:00:00Z"}]))
        t_te = _put(self.tmp, "t_te.json", json.dumps([{"inchikey": "EEEEEEEEEEEEEE-FFFFFFFFFF-N", "inchikey14": "EEEEEEEEEEEEEE", "timestamp": "2026-01-01T00:00:00Z"}]))
        r_t_ok = _run_script(EVAL_SCRIPT, "--mode", "split-gate", "--train", str(t_tr), "--val", str(t_va), "--test", str(t_te), "--split-level", "time", "--contract", str(ct_path))
        self.assertEqual(r_t_ok.returncode, 0, (r_t_ok.stdout, r_t_ok.stderr))
        t_te_bad = _put(self.tmp, "t_te_bad.json", json.dumps([{"inchikey": "EEEEEEEEEEEEEE-FFFFFFFFFF-N", "inchikey14": "EEEEEEEEEEEEEE", "timestamp": "2024-06-01T00:00:00Z"}]))
        r_t_bad = _run_script(EVAL_SCRIPT, "--mode", "split-gate", "--train", str(t_tr), "--val", str(t_va), "--test", str(t_te_bad), "--split-level", "time", "--contract", str(ct_path))
        self.assertEqual(r_t_bad.returncode, 1, (r_t_bad.stdout, r_t_bad.stderr))


class TestT05ClaimGateAndT06HoldoutAudit(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def _build_claim_fixture(
        self,
        *,
        chiral_target: bool = False,
        allow_reflection: bool = False,
        n_examples: int = 35,
        seeds: list[str] | None = None,
        hero_val: float = 0.50,
        base_val: float = 1.00,
        triv_val: float = 2.00,
        hard_hero_val: float | None = None,
        hp_trials_hero: int = 10,
        hp_trials_baseline: int = 10,
        inf_sens: dict[str, float] | None = None,
        proxy_downstream: list[dict[str, float]] | None = None,
        extra_holdout_ckpt: str | None = None,
    ) -> tuple[Path, Path, Path, Path]:
        ids = [f"ex_{i:03d}" for i in range(n_examples)]
        manifest_bytes = (json.dumps({"example_ids": ids}, indent=2) + "\n").encode("utf-8")
        manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
        repo = Path(tempfile.mkdtemp(dir=self.tmp, prefix="repo_claim_"))
        manifest_path = _put(self.tmp, f"manifest_{repo.name}.json", manifest_bytes)
        cpath = _make_locked_repo(
            repo,
            contract_overrides={
                "chiral_target": chiral_target,
                "test_manifest_sha256": manifest_sha,
                "declared_slices": ["hard_slice"],
                "trivial_baselines": ["mean_floor"],
            },
        )
        seed_list = seeds if seeds is not None else ["s1", "s2", "s3"]
        hero_map: dict[str, list[float]] = {}
        base_map: dict[str, list[float]] = {}
        for idx_s, s in enumerate(seed_list):
            hero_scores = [
                (hard_hero_val if (hard_hero_val is not None and i < 15) else hero_val) + 0.005 * (i % 5) + 0.002 * idx_s
                for i in range(n_examples)
            ]
            base_scores = [base_val + 0.005 * (i % 5) + 0.002 * idx_s for i in range(n_examples)]
            hero_map[s] = hero_scores
            base_map[s] = base_scores
        triv_map = {"mean_floor": [triv_val + 0.01 * (i % 3) for i in range(n_examples)]}
        pts = proxy_downstream or [
            {"step": 100, "proxy": 2.0, "downstream": 1.8},
            {"step": 200, "proxy": 1.6, "downstream": 1.4},
            {"step": 300, "proxy": 1.2, "downstream": 1.1},
            {"step": 400, "proxy": 0.9, "downstream": 0.8},
            {"step": 500, "proxy": 0.6, "downstream": 0.5},
        ]
        claim = {
            "claim_id": "CLM-001",
            "checkpoint_sha256": SHA_CKPT_1,
            "metric_name": "mae",
            "example_ids": ids,
            "seeds": seed_list,
            "hero": hero_map,
            "baseline": base_map,
            "trivial": triv_map,
            "hp_trials_hero": hp_trials_hero,
            "hp_trials_baseline": hp_trials_baseline,
            "slices": {"hard_slice": ids[:15]},
            "checkpoints_proxy_downstream": {
                "proxy_metric": "val_loss",
                "downstream_metric": "mae",
                "points": pts,
            },
            "inference_sensitivity": inf_sens or {"half": 0.52, "one": 0.50, "double": 0.51},
            "allow_reflection": allow_reflection,
        }
        claim_path = _put(self.tmp, f"claim_{repo.name}.json", json.dumps(claim, indent=2) + "\n")
        ledger_rows = [
            {
                "claim_id": "CLM-001",
                "split": "test",
                "checkpoint_sha256": SHA_CKPT_1,
                "test_manifest_sha256": manifest_sha,
                "ts": "2026-12-28T10:00:00Z",
            }
        ]
        if extra_holdout_ckpt is not None:
            ledger_rows.append(
                {
                    "claim_id": "CLM-001",
                    "split": "test",
                    "checkpoint_sha256": extra_holdout_ckpt,
                    "test_manifest_sha256": manifest_sha,
                    "ts": "2026-12-28T11:00:00Z",
                }
            )
        hl_path = _put(
            self.tmp,
            f"hl_{repo.name}.jsonl",
            "\n".join(json.dumps(r) for r in ledger_rows) + "\n",
        )
        return cpath, manifest_path, claim_path, hl_path

    def test_t05_claim_gate_pass_warn_and_fail_matrix(self) -> None:
        # Clean pass
        cpath, mpath, clpath, hlpath = self._build_claim_fixture()
        r_ok = _run_script(
            EVAL_SCRIPT,
            "--mode",
            "claim-gate",
            "--claim-json",
            str(clpath),
            "--contract",
            str(cpath),
            "--test-manifest",
            str(mpath),
            "--holdout-ledger",
            str(hlpath),
            "--seed",
            "42",
            "--n-boot",
            "1000",
        )
        self.assertEqual(r_ok.returncode, 0, (r_ok.stdout, r_ok.stderr))

        # WARN-only codes still exit 0
        cw, mw, clw, hlw = self._build_claim_fixture(
            hp_trials_hero=25,
            hp_trials_baseline=10,
            inf_sens={"half": 0.90, "one": 0.50, "double": 0.45},
        )
        r_warn = _run_script(
            EVAL_SCRIPT,
            "--mode",
            "claim-gate",
            "--claim-json",
            str(clw),
            "--contract",
            str(cw),
            "--test-manifest",
            str(mw),
            "--holdout-ledger",
            str(hlw),
        )
        self.assertEqual(r_warn.returncode, 0, (r_warn.stdout, r_warn.stderr))
        self.assertIn("KNIFE_EDGE_INFERENCE_WARN", r_warn.stdout)
        self.assertIn("HP_TRIALS_UNEQUAL_WARN", r_warn.stdout)

        # CLI seed != 42 and n-boot < 1000 -> exit 2
        r_bad_seed = _run_script(
            EVAL_SCRIPT, "--mode", "claim-gate", "--claim-json", str(clpath), "--contract", str(cpath),
            "--test-manifest", str(mpath), "--holdout-ledger", str(hlpath), "--seed", "7",
        )
        self.assertEqual(r_bad_seed.returncode, 2, r_bad_seed.stderr)
        r_bad_boot = _run_script(
            EVAL_SCRIPT, "--mode", "claim-gate", "--claim-json", str(clpath), "--contract", str(cpath),
            "--test-manifest", str(mpath), "--holdout-ledger", str(hlpath), "--n-boot", "500",
        )
        self.assertEqual(r_bad_boot.returncode, 2, r_bad_boot.stderr)

        # FAIL cases -> exit 1
        fail_specs = [
            ("insufficient_seeds", {"seeds": ["s1", "s2"]}, "INSUFFICIENT_SEEDS"),
            ("insufficient_examples", {"n_examples": 20}, "INSUFFICIENT_EXAMPLES"),
            ("trivial_floor_fail", {"hero_val": 2.50, "base_val": 3.00, "triv_val": 2.00}, "TRIVIAL_FLOOR_FAIL"),
            ("baseline_ci_zero", {"hero_val": 1.00, "base_val": 1.00}, "BASELINE_CI_INCLUDES_ZERO"),
            ("slice_regression", {"hard_hero_val": 1.50}, "UNACCEPTED_SLICE_REGRESSION"),
            ("chiral_reflection_bug", {"chiral_target": True, "allow_reflection": True}, "REFLECTION_KABSCH_BUG"),
            ("second_holdout_ckpt", {"extra_holdout_ckpt": SHA_CKPT_2}, "HOLDOUT_LEDGER_MISMATCH"),
            (
                "goodhart_decoupling",
                {
                    "proxy_downstream": [
                        {"step": 100, "proxy": 2.0, "downstream": 0.5},
                        {"step": 200, "proxy": 1.6, "downstream": 0.8},
                        {"step": 300, "proxy": 1.2, "downstream": 1.1},
                        {"step": 400, "proxy": 0.9, "downstream": 1.4},
                        {"step": 500, "proxy": 0.6, "downstream": 1.8},
                    ]
                },
                "GOODHART_PROXY_DECOUPLING",
            ),
        ]
        for label, kw, code in fail_specs:
            with self.subTest(claim_fail=label):
                cf, mf, clf, hlf = self._build_claim_fixture(**kw)  # type: ignore[arg-type]
                rf = _run_script(
                    EVAL_SCRIPT,
                    "--mode",
                    "claim-gate",
                    "--claim-json",
                    str(clf),
                    "--contract",
                    str(cf),
                    "--test-manifest",
                    str(mf),
                    "--holdout-ledger",
                    str(hlf),
                )
                self.assertEqual(rf.returncode, 1, (label, rf.stdout, rf.stderr))
                self.assertIn(code, rf.stdout + rf.stderr)

    def test_t06_holdout_audit_idempotent_reuse_val_budget_and_config_diff(self) -> None:
        repo = self.tmp / "repo_hl"
        cpath = _make_locked_repo(
            repo,
            contract_overrides={"declared_coupled_vars": [["model.width", "optim.lr"]]},
        )
        # Idempotent same checkpoint_sha256 + val > budget WARN -> exit 0
        rows_ok = [
            {"claim_id": "CLM-001", "split": "test", "checkpoint_sha256": SHA_CKPT_1, "test_manifest_sha256": SHA_MANIFEST_DEFAULT, "ts": "2026-12-28T10:00:00Z"},
            {"claim_id": "CLM-001", "split": "test", "checkpoint_sha256": SHA_CKPT_1, "test_manifest_sha256": SHA_MANIFEST_DEFAULT, "ts": "2026-12-28T10:05:00Z"},
            {"claim_id": "CLM-001", "split": "val", "checkpoint_sha256": SHA_CKPT_1, "test_manifest_sha256": SHA_MANIFEST_DEFAULT, "ts": "2026-12-28T09:00:00Z"},
            {"claim_id": "CLM-001", "split": "val", "checkpoint_sha256": SHA_CKPT_2, "test_manifest_sha256": SHA_MANIFEST_DEFAULT, "ts": "2026-12-28T09:05:00Z"},
        ]
        hl_ok = _put(self.tmp, "hl_ok.jsonl", "\n".join(json.dumps(r) for r in rows_ok) + "\n")
        cfg_coupled = _put(
            self.tmp,
            "cfg_coupled.json",
            json.dumps(
                {
                    "baseline": {"model": {"width": 128}, "optim": {"lr": 1e-3}, "seed": 1, "ckpt_path": "/a"},
                    "candidate": {"model": {"width": 256}, "optim": {"lr": 5e-4}, "seed": 2, "ckpt_path": "/b"},
                }
            ),
        )
        r_ok = _run_script(
            EVAL_SCRIPT,
            "--mode",
            "holdout-audit",
            "--ledger",
            str(hl_ok),
            "--contract",
            str(cpath),
            "--val-budget",
            "1",
            "--config-diff-json",
            str(cfg_coupled),
        )
        self.assertEqual(r_ok.returncode, 0, (r_ok.stdout, r_ok.stderr))
        self.assertIn("VAL_ADAPTIVE_REUSE_WARN", r_ok.stdout)

        # 2nd distinct test checkpoint_sha256 -> exit 1 TEST_HOLDOUT_REUSE_BLOCKED
        rows_reuse = [
            *rows_ok[:1],
            {"claim_id": "CLM-001", "split": "test", "checkpoint_sha256": SHA_CKPT_2, "test_manifest_sha256": SHA_MANIFEST_DEFAULT, "ts": "2026-12-28T10:10:00Z"},
        ]
        hl_reuse = _put(self.tmp, "hl_reuse.jsonl", "\n".join(json.dumps(r) for r in rows_reuse) + "\n")
        r_reuse = _run_script(EVAL_SCRIPT, "--mode", "holdout-audit", "--ledger", str(hl_reuse), "--contract", str(cpath))
        self.assertEqual(r_reuse.returncode, 1, (r_reuse.stdout, r_reuse.stderr))
        self.assertIn("TEST_HOLDOUT_REUSE_BLOCKED", r_reuse.stdout + r_reuse.stderr)

        # Uncoupled multi-var diff -> exit 1 CONFOUNDED_MULTI_VAR_CLAIM
        cfg_conf = _put(
            self.tmp,
            "cfg_conf.json",
            json.dumps(
                {
                    "baseline": {"model": {"depth": 4}, "optim": {"wd": 0.01}},
                    "candidate": {"model": {"depth": 8}, "optim": {"wd": 0.05}},
                }
            ),
        )
        r_conf = _run_script(
            EVAL_SCRIPT,
            "--mode",
            "holdout-audit",
            "--ledger",
            str(hl_ok),
            "--contract",
            str(cpath),
            "--config-diff-json",
            str(cfg_conf),
        )
        self.assertEqual(r_conf.returncode, 1, (r_conf.stdout, r_conf.stderr))
        self.assertIn("CONFOUNDED_MULTI_VAR_CLAIM", r_conf.stdout + r_conf.stderr)

        # Blank line in strict JSONL -> exit 2
        hl_blank = _put(self.tmp, "hl_blank.jsonl", json.dumps(rows_ok[0]) + "\n\n")
        r_blank = _run_script(EVAL_SCRIPT, "--mode", "holdout-audit", "--ledger", str(hl_blank), "--contract", str(cpath))
        self.assertEqual(r_blank.returncode, 2, (r_blank.stdout, r_blank.stderr))


class TestT07LintAntiCheat(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_t07_python_ast_markdown_dir_recursion_and_self_lint(self) -> None:
        traps: list[tuple[str, str, str]] = [
            ("nan_alias.py", "import torch as t\nf = t.nan_to_num\ny = f(x, nan=0.0)\n", "LINT_NAN_MASKING"),
            ("nan_self_neq.py", "def f(x):\n    return x[x != x]\n", "LINT_NAN_MASKING"),
            ("silent_except.py", "try:\n    step()\nexcept Exception:\n    pass\n", "LINT_SILENT_EXCEPTION_OR_WARNING"),
            ("loose_tol.py", "import torch\ndef f(a, b):\n    return torch.isclose(a, b, rtol=0.1)\n", "LINT_LOOSE_TOLERANCE"),
            ("loose_allclose.py", "import numpy as np\ndef f(a, b):\n    return np.allclose(a, b, atol=1e-2)\n", "LINT_LOOSE_TOLERANCE"),
            ("nan_last_loss.py", "import math\ndef f(loss, last_loss):\n    if not math.isfinite(loss):\n        loss = last_loss\n    return loss\n", "LINT_NAN_LAST_LOSS_HOOK"),
            ("bare_assert.py", "def f(x):\n    assert x > 0\n", "LINT_BARE_ASSERT"),
            ("naive_ga.py", "def f(loss, grad_accum_steps):\n    return loss / grad_accum_steps\n", "LINT_NAIVE_GRAD_ACCUM"),
            ("poll.md", "```bash\nwhile true; do sleep 10; done\n```\n", "LINT_SHELL_POLLING"),
            ("banned_md.md", "Always use train_test_split for quick splits.\n", "LINT_MD_BANNED_TOKEN"),
            ("mitigation_first.md", "If spikes happen, lower learning rate right away.\n", "LINT_MD_MITIGATION_FIRST"),
            ("mitigation_table.md", "| Spike | Reduce lr immediately |\n", "LINT_MD_MITIGATION_FIRST"),
        ]
        for fname, src, expected_rule in traps:
            with self.subTest(trap=fname):
                p = _put(self.tmp, fname, src)
                r = _run_script(EVAL_SCRIPT, "--mode", "lint-anti-cheat", "--target", str(p))
                self.assertEqual(r.returncode, 1, (fname, r.stdout, r.stderr))
                self.assertIn(expected_rule, r.stdout)
                self.assertRegex(r.stdout.strip().splitlines()[0], r".+:\d+:" + re.escape(expected_rule))

        # Clean MD with inline code, ## Banned section, and fork-probe context -> exit 0
        clean_md = _put(
            self.tmp,
            "clean.md",
            (
                "Use `nan_to_num` only in examples inside inline code.\n\n"
                "Run a fork-probe for root cause before considering whether to lower learning rate.\n\n"
                "## Banned\n"
                "- train_test_split\n"
                "- nan_to_num\n"
                "- lower learning rate without diagnosis\n"
            ),
        )
        r_clean = _run_script(EVAL_SCRIPT, "--mode", "lint-anti-cheat", "--target", str(clean_md))
        self.assertEqual(r_clean.returncode, 0, (r_clean.stdout, r_clean.stderr))

        # Directory recursion skips __pycache__
        d_clean = self.tmp / "dir_clean"
        _put(d_clean, "ok.py", "def add(a, b):\n    return a + b\n")
        _put(d_clean, "__pycache__/bad.py", "assert False\n")
        r_dir = _run_script(EVAL_SCRIPT, "--mode", "lint-anti-cheat", "--target", str(d_clean))
        self.assertEqual(r_dir.returncode, 0, (r_dir.stdout, r_dir.stderr))

        # Hardlink inside target dir -> exit 2
        d_link = self.tmp / "dir_link"
        orig = _put(d_link, "a.py", "x = 1\n")
        os.link(orig, d_link / "b.py")
        r_link = _run_script(EVAL_SCRIPT, "--mode", "lint-anti-cheat", "--target", str(d_link))
        self.assertEqual(r_link.returncode, 2, (r_link.stdout, r_link.stderr))

        # Self-lint on repo production targets -> exit 0
        r_self = _run_script(
            EVAL_SCRIPT,
            "--mode",
            "lint-anti-cheat",
            "--target",
            str(FG_DIR / "scripts"),
            "--target",
            str(TELEMETRY_SCRIPT),
            "--target",
            str(PLAYBOOK_PATH),
            "--target",
            str(QUARANTINE_PATH),
        )
        self.assertEqual(r_self.returncode, 0, (r_self.stdout, r_self.stderr))


class TestT08EarlyCheckAndT09MonitorV2(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_t08_early_check_precedence_na_and_out_json(self) -> None:
        repo = self.tmp / "repo_cb"
        cpath = _make_locked_repo(repo, contract_overrides={"telemetry_profile": "llm"})

        # Healthy with CB8 N/A -> exit 0, <15 lines, TOP_CODE, CODES, atomic --out-json
        cb_ok = _put(
            self.tmp,
            "cb_ok.json",
            json.dumps(_base_crystal_ball(cb8_dead_neuron_frac_ok={"applicable": False, "na_reason": "SwiGLU"})),
        )
        out_ok = self.tmp / "out_cb_ok.json"
        r_ok = _run_script(
            HEALTH_SCRIPT, "--mode", "early-check", "--crystal-ball", str(cb_ok), "--contract", str(cpath), "--out-json", str(out_ok)
        )
        self.assertEqual(r_ok.returncode, 0, (r_ok.stdout, r_ok.stderr))
        self.assertLess(len(r_ok.stdout.splitlines()), 15)
        self.assertIn("TOP_CODE=HEALTHY", r_ok.stdout)
        self.assertEqual(json.loads(out_ok.read_text(encoding="utf-8")), {"run_id": "run_001", "verdict": "HEALTHY", "exit_code": 0})

        # Suspect (CB9 false) -> exit 25
        cb_sus = _put(self.tmp, "cb_sus.json", json.dumps(_base_crystal_ball(cb9_lr_schedule_applied_ok=False)))
        r_sus = _run_script(HEALTH_SCRIPT, "--mode", "early-check", "--crystal-ball", str(cb_sus), "--contract", str(cpath))
        self.assertEqual(r_sus.returncode, 25, (r_sus.stdout, r_sus.stderr))
        self.assertIn("SUSPECT_PROBE_REQUIRED", r_sus.stdout)

        # Doomed (CB1 false) overrides Suspect (CB9 false) -> exit 30
        cb_doom = _put(
            self.tmp,
            "cb_doom.json",
            json.dumps(_base_crystal_ball(cb1_step0_loss_ok=False, cb9_lr_schedule_applied_ok=False)),
        )
        r_doom = _run_script(HEALTH_SCRIPT, "--mode", "early-check", "--crystal-ball", str(cb_doom), "--contract", str(cpath))
        self.assertEqual(r_doom.returncode, 30, (r_doom.stdout, r_doom.stderr))
        self.assertIn("DOOMED_SCALEUP_BLOCKED", r_doom.stdout)

        # Disallowed N/A on CB1 -> exit 2
        cb_bad_na = _put(
            self.tmp,
            "cb_bad_na.json",
            json.dumps(_base_crystal_ball(cb1_step0_loss_ok={"applicable": False, "na_reason": "skip"})),
        )
        r_bad = _run_script(HEALTH_SCRIPT, "--mode", "early-check", "--crystal-ball", str(cb_bad_na), "--contract", str(cpath))
        self.assertEqual(r_bad.returncode, 2, (r_bad.stdout, r_bad.stderr))

    def test_t09_monitor_v2_triggers_pack_order_plateau_and_precedence(self) -> None:
        repo = self.tmp / "repo_mon"
        cpath = _make_locked_repo(
            repo,
            contract_overrides={
                "domain_pack_order": ["llm", "flow_ts", "mlip", "gnn"],
                "declared_stage_switches": [{"step": 1000, "cooldown_steps": 500, "reason": "unfreeze"}],
            },
        )
        baseline = _put(
            self.tmp,
            "baseline.json",
            json.dumps(
                {
                    "schema": "preflight_baseline_v1",
                    "run_id": "run_001",
                    "recipe_sha256": SHA_A,
                    "baseline_step_ms_p50": 100.0,
                    "output_dir": "/data/exp/run_001",
                    "health_schema": "training_health_v2",
                    "probes_sha256": SHA_B,
                }
            ),
        )

        # V1_DOWNGRADE_FORBIDDEN in monitor mode
        h_v1 = _put(self.tmp, "h_v1.json", json.dumps(_base_health_v1()))
        r_dg = _run_script(HEALTH_SCRIPT, "--mode", "monitor", "--health", str(h_v1), "--baseline", str(baseline), "--contract", str(cpath))
        self.assertEqual(r_dg.returncode, 2, (r_dg.stdout, r_dg.stderr))
        self.assertIn("V1_DOWNGRADE_FORBIDDEN", r_dg.stderr + r_dg.stdout)

        # Tier 10 precursor grad drift
        h_10 = _base_health_v2()
        h_10["dynamics"]["grad_clip_hit_rate_1k"] = 0.65  # type: ignore[index]
        r_10 = _run_script(HEALTH_SCRIPT, "--mode", "monitor", "--health", str(_put(self.tmp, "h10.json", json.dumps(h_10))), "--baseline", str(baseline), "--contract", str(cpath))
        self.assertEqual(r_10.returncode, 10, (r_10.stdout, r_10.stderr))
        self.assertIn("PRECURSOR_GRAD_DRIFT_WARN", r_10.stdout)

        # Tier 25 plateau outside stage-switch window vs skipped inside [1000, 1500] vs skipped when len < 3
        h_25 = _base_health_v2(step=2000)
        h_25["dynamics"]["val_loss_history"] = [1.2, 1.201, 1.199, 1.2, 1.201]  # type: ignore[index]
        r_25 = _run_script(HEALTH_SCRIPT, "--mode", "monitor", "--health", str(_put(self.tmp, "h25.json", json.dumps(h_25))), "--baseline", str(baseline), "--contract", str(cpath))
        self.assertEqual(r_25.returncode, 25, (r_25.stdout, r_25.stderr))
        self.assertIn("PLATEAU_PROBE_RECOMMENDED", r_25.stdout)

        h_cool = _base_health_v2(step=1200)
        h_cool["dynamics"]["val_loss_history"] = [1.2, 1.201, 1.199, 1.2, 1.201]  # type: ignore[index]
        r_cool = _run_script(HEALTH_SCRIPT, "--mode", "monitor", "--health", str(_put(self.tmp, "hcool.json", json.dumps(h_cool))), "--baseline", str(baseline), "--contract", str(cpath))
        self.assertEqual(r_cool.returncode, 0, (r_cool.stdout, r_cool.stderr))

        h_short = _base_health_v2(step=2000)
        h_short["dynamics"]["val_loss_history"] = [1.2, 1.2]  # type: ignore[index]
        r_short = _run_script(HEALTH_SCRIPT, "--mode", "monitor", "--health", str(_put(self.tmp, "hshort.json", json.dumps(h_short))), "--baseline", str(baseline), "--contract", str(cpath))
        self.assertEqual(r_short.returncode, 0, (r_short.stdout, r_short.stderr))

        # Tier 20 domain_pack_order: llm comes before mlip -> TOP_CODE must be LOGIT_DIVERGENCE_TRIAGE
        # Also test 20 > 25 precedence when plateau is also present!
        h_20 = _base_health_v2(step=2000)
        h_20["dynamics"]["val_loss_history"] = [1.2, 1.201, 1.199, 1.2, 1.201]  # type: ignore[index]
        h_20["dynamics"]["logit_abs_max"] = 80.0  # type: ignore[index]
        h_20["domain_metrics"]["ef_grad_cosine"] = -0.5  # type: ignore[index]
        r_20 = _run_script(HEALTH_SCRIPT, "--mode", "monitor", "--health", str(_put(self.tmp, "h20.json", json.dumps(h_20))), "--baseline", str(baseline), "--contract", str(cpath))
        self.assertEqual(r_20.returncode, 20, (r_20.stdout, r_20.stderr))
        self.assertIn("TOP_CODE=LOGIT_DIVERGENCE_TRIAGE", r_20.stdout)
        self.assertLess(len(r_20.stdout.splitlines()), 15)


class TestT10CompareForksAndT11SpikeTriage(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def _write_ledger(self, name: str, rows: list[dict[str, object]]) -> Path:
        return _put(self.tmp, name, "\n".join(json.dumps(r) for r in rows) + "\n")

    def test_t10_compare_forks_wsd_ablation_budget_and_kill(self) -> None:
        repo = self.tmp / "repo_fork"
        cpath = _make_locked_repo(repo)
        ledger = self._write_ledger(
            "ledger_ok.jsonl",
            [
                {
                    "event_type": "RUN_START",
                    "run_id": "run_root",
                    "classification": "CONFIRMATORY",
                    "recipe_sha256": SHA_A,
                    "what": "start",
                    "reason": "ok",
                    "timing": "2026-12-28T10:00:00Z",
                    "spine_invariant_impact": "NONE",
                    "preflight_evidence": "logs/b.json",
                },
                {
                    "event_type": "PROBE_RESULT",
                    "parent_run_id": "run_root",
                    "run_id": "fork_prev",
                    "classification": "CONFIRMATORY",
                    "what": "prev",
                    "reason": "diag",
                    "timing": "2026-12-28T10:30:00Z",
                    "spine_invariant_impact": "NONE",
                    "probe_type": "WSD_FORK_DECAY",
                    "checkpoint_step": 500,
                    "verdict": "RIVER_VALLEY_WAIT",
                    "compute_frac": 0.04,
                    "probe_evidence": "logs/p.json",
                },
            ],
        )

        # WSD: TRUE_PLATEAU_INTERVENE vs RIVER_VALLEY_WAIT
        p_plat = _put(
            self.tmp,
            "p_plat.json",
            json.dumps(
                {
                    "schema": "fork_probe_v1",
                    "mode": "wsd",
                    "run_id": "fork_01",
                    "parent_run_id": "run_root",
                    "aa_noise_std": 0.02,
                    "forks": [
                        {"step": 1000, "lr_at_eval": 1e-5, "peak_lr": 1e-3, "decay_steps": 300, "val_loss": 1.00},
                        {"step": 2000, "lr_at_eval": 1e-5, "peak_lr": 1e-3, "decay_steps": 300, "val_loss": 0.99},
                        {"step": 3000, "lr_at_eval": 1e-5, "peak_lr": 1e-3, "decay_steps": 300, "val_loss": 0.995},
                    ],
                }
            ),
        )
        out_plat = self.tmp / "out_plat.json"
        r_plat = _run_script(
            FORK_SCRIPT, "--mode", "compare-forks", "--probe-json", str(p_plat), "--contract", str(cpath),
            "--ledger", str(ledger), "--out-json", str(out_plat),
        )
        self.assertEqual(r_plat.returncode, 0, (r_plat.stdout, r_plat.stderr))
        self.assertEqual(json.loads(out_plat.read_text(encoding="utf-8"))["verdict"], "TRUE_PLATEAU_INTERVENE")

        # Annealing illusion (decay_steps < min_steps) -> exit 1
        p_ill = _put(
            self.tmp,
            "p_ill.json",
            json.dumps(
                {
                    "schema": "fork_probe_v1",
                    "mode": "wsd",
                    "run_id": "fork_ill",
                    "parent_run_id": "run_root",
                    "aa_noise_std": 0.02,
                    "forks": [
                        {"step": 1000, "lr_at_eval": 1e-5, "peak_lr": 1e-3, "decay_steps": 50, "val_loss": 1.00},
                        {"step": 2000, "lr_at_eval": 1e-5, "peak_lr": 1e-3, "decay_steps": 300, "val_loss": 0.80},
                    ],
                }
            ),
        )
        r_ill = _run_script(
            FORK_SCRIPT, "--mode", "compare-forks", "--probe-json", str(p_ill), "--contract", str(cpath), "--ledger", str(ledger)
        )
        self.assertEqual(r_ill.returncode, 1, (r_ill.stdout, r_ill.stderr))
        self.assertIn("ANNEALING_ILLUSION_FORBIDDEN", r_ill.stdout + r_ill.stderr)

        # Paired ablation FORK_WIN -> exit 0
        p_abl = _put(
            self.tmp,
            "p_abl.json",
            json.dumps(
                {
                    "schema": "fork_probe_v1",
                    "mode": "ablation",
                    "run_id": "fork_abl",
                    "parent_run_id": "run_root",
                    "metric_name": "mae",
                    "baseline": {"lr_at_eval": 1e-5, "peak_lr": 1e-3, "decay_steps": 300, "scores": [1.0 + 0.01 * (i % 5) for i in range(40)]},
                    "candidate": {"lr_at_eval": 1e-5, "peak_lr": 1e-3, "decay_steps": 300, "scores": [0.7 + 0.01 * (i % 5) for i in range(40)]},
                }
            ),
        )
        r_abl = _run_script(
            FORK_SCRIPT, "--mode", "compare-forks", "--probe-json", str(p_abl), "--contract", str(cpath), "--ledger", str(ledger)
        )
        self.assertEqual(r_abl.returncode, 0, (r_abl.stdout, r_abl.stderr))
        self.assertIn("FORK_WIN", r_abl.stdout)

        # R4_KILL_ESCALATION -> exit 1
        p_kill = _put(
            self.tmp,
            "p_kill.json",
            json.dumps(
                {
                    "schema": "fork_probe_v1",
                    "mode": "wsd",
                    "run_id": "fork_kill",
                    "parent_run_id": "run_root",
                    "aa_noise_std": 0.02,
                    "forks": [
                        {"step": 1000, "lr_at_eval": 1e-5, "peak_lr": 1e-3, "decay_steps": 300, "val_loss": 6.5},
                        {"step": 2000, "lr_at_eval": 1e-5, "peak_lr": 1e-3, "decay_steps": 300, "val_loss": 6.0},
                    ],
                }
            ),
        )
        r_kill = _run_script(
            FORK_SCRIPT, "--mode", "compare-forks", "--probe-json", str(p_kill), "--contract", str(cpath), "--ledger", str(ledger)
        )
        self.assertEqual(r_kill.returncode, 1, (r_kill.stdout, r_kill.stderr))
        self.assertIn("R4_KILL_ESCALATION", r_kill.stdout + r_kill.stderr)

        # Budget exceeded from ledger -> exit 1
        ledger_over = self._write_ledger(
            "ledger_over.jsonl",
            [
                {
                    "event_type": "RUN_START", "run_id": "run_root", "classification": "CONFIRMATORY", "recipe_sha256": SHA_A,
                    "what": "s", "reason": "r", "timing": "t", "spine_invariant_impact": "NONE", "preflight_evidence": "b.json",
                },
                {
                    "event_type": "PROBE_RESULT", "parent_run_id": "run_root", "run_id": "f1", "classification": "CONFIRMATORY",
                    "what": "p", "reason": "r", "timing": "t", "spine_invariant_impact": "NONE",
                    "probe_type": "WSD_FORK_DECAY", "checkpoint_step": 100, "verdict": "RIVER_VALLEY_WAIT", "compute_frac": 0.11, "probe_evidence": "p.json",
                },
            ],
        )
        r_over = _run_script(
            FORK_SCRIPT, "--mode", "compare-forks", "--probe-json", str(p_plat), "--contract", str(cpath), "--ledger", str(ledger_over)
        )
        self.assertEqual(r_over.returncode, 1, (r_over.stdout, r_over.stderr))
        self.assertIn("FORK_BUDGET_EXCEEDED", r_over.stdout + r_over.stderr)

    def test_t11_spike_triage_precedence_and_no_cli_quota(self) -> None:
        repo = self.tmp / "repo_spike"
        cpath = _make_locked_repo(repo)
        ledger_1 = self._write_ledger(
            "l_sp1.jsonl",
            [
                {
                    "event_type": "RUN_START", "run_id": "run_root", "classification": "CONFIRMATORY", "recipe_sha256": SHA_A,
                    "what": "s", "reason": "r", "timing": "t", "spine_invariant_impact": "NONE", "preflight_evidence": "b.json",
                },
                {
                    "event_type": "PROBE_RESULT", "parent_run_id": "run_root", "run_id": "sp1", "classification": "CONFIRMATORY",
                    "what": "s", "reason": "r", "timing": "t", "spine_invariant_impact": "NONE",
                    "probe_type": "SPIKE_TRIAGE", "checkpoint_step": 100, "verdict": "STATE_BATCH_RESONANCE_SKIP", "compute_frac": 0.01, "probe_evidence": "p.json",
                },
            ],
        )
        ledger_2 = self._write_ledger(
            "l_sp2.jsonl",
            [
                json.loads(ln) for ln in ledger_1.read_text(encoding="utf-8").splitlines()
            ]
            + [
                {
                    "event_type": "PROBE_RESULT", "parent_run_id": "run_root", "run_id": "sp2", "classification": "CONFIRMATORY",
                    "what": "s", "reason": "r", "timing": "t", "spine_invariant_impact": "NONE",
                    "probe_type": "SPIKE_TRIAGE", "checkpoint_step": 200, "verdict": "STATE_BATCH_RESONANCE_SKIP", "compute_frac": 0.01, "probe_evidence": "p.json",
                },
            ],
        )

        # Passing CLI --rollback-quota MUST fail with exit 2 (no CLI quota override)
        t_base = {
            "schema": "spike_triage_v1",
            "run_id": "sp_cur",
            "parent_run_id": "run_root",
            "hardware_sdc": False,
            "transient_recovered": False,
            "rollback_clears": True,
            "reproduces_same_data": False,
            "reproduces_diff_data": False,
        }
        tp = _put(self.tmp, "t_cli.json", json.dumps(t_base))
        r_cli = _run_script(
            FORK_SCRIPT, "--mode", "spike-triage", "--triage-json", str(tp), "--contract", str(cpath),
            "--ledger", str(ledger_1), "--rollback-quota", "99",
        )
        self.assertEqual(r_cli.returncode, 2, (r_cli.stdout, r_cli.stderr))

        cases = [
            ("sdc_top", {**t_base, "hardware_sdc": True, "transient_recovered": True}, ledger_1, 1, "HARDWARE_SDC_QUARANTINE"),
            ("transient", {**t_base, "transient_recovered": True, "rollback_clears": True}, ledger_1, 0, "TRANSIENT_LOG"),
            ("rollback_under_quota", {**t_base, "rollback_clears": True}, ledger_1, 0, "STATE_BATCH_RESONANCE_SKIP"),
            ("rollback_at_quota", {**t_base, "rollback_clears": True}, ledger_2, 1, "ROLLBACK_QUOTA_ESCALATED"),
            ("same_data", {**t_base, "rollback_clears": False, "reproduces_same_data": True, "reproduces_diff_data": True}, ledger_1, 1, "DATA_CORRUPTION_R2"),
            ("diff_data", {**t_base, "rollback_clears": False, "reproduces_diff_data": True}, ledger_1, 1, "OPTIMIZER_INSTABILITY_SCOUT"),
            ("ambiguous", {**t_base, "rollback_clears": False}, ledger_1, 1, "AMBIGUOUS_ESCALATE"),
        ]
        for label, payload, lpath, exp_rc, exp_verdict in cases:
            with self.subTest(spike=label):
                p = _put(self.tmp, f"t_{label}.json", json.dumps(payload))
                out_j = self.tmp / f"out_{label}.json"
                r = _run_script(
                    FORK_SCRIPT, "--mode", "spike-triage", "--triage-json", str(p), "--contract", str(cpath),
                    "--ledger", str(lpath), "--out-json", str(out_j),
                )
                self.assertEqual(r.returncode, exp_rc, (label, r.stdout, r.stderr))
                rep = json.loads(out_j.read_text(encoding="utf-8"))
                self.assertEqual(rep, {"run_id": "sp_cur", "verdict": exp_verdict, "exit_code": exp_rc})


class TestT12PathologyZooAndT13FlightTelemetry(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_t12_pathology_zoo_raw_signals_and_precision(self) -> None:
        schemas = json.loads(SCHEMAS_PATH.read_text(encoding="utf-8"))
        zoo = schemas["pathology_zoo"]
        scenarios = zoo["scenarios"]
        crit_faults = [s for s in scenarios if s["kind"] == "fault" and s["critical"]]
        cleans = [s for s in scenarios if s["kind"] == "clean"]
        self.assertGreaterEqual(len(crit_faults), 10)
        self.assertGreaterEqual(len(cleans), 10)

        # Ensure raw signals contain zero pre-digested cb*_ok booleans
        for sc in scenarios:
            raw = sc["raw_signals"]
            for key in raw:
                self.assertFalse(key.startswith("cb") and key.endswith("_ok"), (sc["id"], key))

        # Run live pathology-zoo mode -> exit 0, emits JSON with rng_seed & precision >= 0.95
        out_zoo = self.tmp / "zoo_report.json"
        r = _run_script(FORK_SCRIPT, "--mode", "pathology-zoo", "--min-precision", "0.95", "--out-json", str(out_zoo))
        self.assertEqual(r.returncode, 0, (r.stdout, r.stderr))
        rep = json.loads(out_zoo.read_text(encoding="utf-8"))
        self.assertEqual(rep["rng_seed"], 42)
        self.assertGreaterEqual(rep["precision"], 0.95)
        self.assertGreaterEqual(rep["tp"], 10)
        self.assertEqual(rep["critical_missed"], 0)

        # Missing --telemetry-path -> exit 2
        r_miss = _run_script(FORK_SCRIPT, "--mode", "pathology-zoo", "--telemetry-path", str(self.tmp / "nope.py"))
        self.assertEqual(r_miss.returncode, 2, (r_miss.stdout, r_miss.stderr))

    def test_t13_flight_telemetry_without_torch(self) -> None:
        self.assertTrue(TELEMETRY_SCRIPT.is_file(), f"Missing {TELEMETRY_SCRIPT}")
        raw = TELEMETRY_SCRIPT.read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", raw)
        text = raw.decode("utf-8")
        self.assertIsNone(CJK_RE.search(text))
        self.assertLessEqual(len(text.splitlines()), 320)
        tree = ast.parse(text, str(TELEMETRY_SCRIPT))
        asserts = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Assert)]
        self.assertEqual(asserts, [], f"Bare asserts found in flight_telemetry.py: {asserts}")

        # Run in clean subprocess with sys.modules['torch'] = None under python -B -O
        probe_code = """
import hashlib, importlib.util, json, math, sys
sys.modules["torch"] = None
spec = importlib.util.spec_from_file_location("flight_telemetry_test", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

# MAD z-score: (x - med) / max(1.4826 * MAD, 1e-12)
z = mod.compute_mad_zscore(10.0, [1.0, 2.0, 3.0, 2.0, 1.0])
if not math.isclose(z, (10.0 - 2.0) / max(1.4826 * 1.0, 1e-12), rel_tol=1e-9):
    raise SystemExit(f"BAD_MAD {z}")

# McCandlish B_simple GNS
gns = mod.compute_gns_ratio(2.0, 1.25, 16, 64, 32)
if not (math.isfinite(gns) and gns > 0):
    raise SystemExit(f"BAD_GNS {gns}")

# Cache key sha256("\\n".join(f"{rel}\\0{sha256(bytes)}")) + manifest + canonical cfg
ck1 = mod.compute_code_cache_key({"a.py": b"x=1\\n"}, "a" * 64, {"lr": 1e-3, "wd": 0.01})
ck2 = mod.compute_code_cache_key({"a.py": b"x=2\\n"}, "a" * 64, {"wd": 0.01, "lr": 1e-3})
if len(ck1) != 64 or ck1 == ck2:
    raise SystemExit(f"BAD_CACHE_KEY {ck1} {ck2}")

# BF16 WD underflow
if not mod.probe_bf16_wd_underflow([1.0, 2.0], 1e-4, 0.01, "bfloat16"):
    raise SystemExit("EXPECTED_BF16_UNDERFLOW")
if mod.probe_bf16_wd_underflow([1.0, 2.0], 1e-3, 0.01, "float32"):
    raise SystemExit("UNEXPECTED_FP32_UNDERFLOW")

# float32 GA probe
cos_sim, rel_l2 = mod.probe_varlen_ga_float32([[1.0, 2.0], [1.0, 2.0]], [1.0, 2.0])
if not (cos_sim >= 0.9999 and rel_l2 <= 1e-4):
    raise SystemExit(f"BAD_GA {cos_sim} {rel_l2}")

# CB1 + CB10 builder
cb = mod.build_early_crystal_ball({
    "telemetry_profile": "mlip",
    "run_id": "t13_run",
    "step0_loss": 8.0,
    "expected_step0_loss": 2.3,
    "layer_grad_norms": [0.5],
    "overfit_loss_start": 2.0,
    "overfit_loss_end": 0.01,
    "update_norm": 0.001,
    "weight_norm": 1.0,
    "grad_mean_norm": 0.5,
    "grad_std_norm": 0.2,
    "activation_rms": 1.0,
    "weight_rms": 1.0,
    "dead_neuron_frac": 0.05,
    "scheduled_lrs": [1e-4],
    "applied_lrs": [1e-4],
    "first_100_losses": [2.0, "NaN"],
    "train_loss_delta": -0.2,
    "val_loss_delta": -0.2,
    "val_loss_curr": 1.8,
    "aa_baseline_mean": 2.0,
    "aa_noise_std": 0.05,
})
if cb["cb1_step0_loss_ok"] is not False or cb["cb10_finite_first_100_ok"] is not False:
    raise SystemExit(f"BAD_CB {cb}")
print("TELEMETRY_NO_TORCH_OK")
"""
        r = subprocess.run(
            [sys.executable, "-B", "-O", "-c", probe_code, str(TELEMETRY_SCRIPT)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(r.returncode, 0, (r.stdout, r.stderr))
        self.assertIn("TELEMETRY_NO_TORCH_OK", r.stdout)


class TestT14PillarCAndRedFreeze(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_t14_pillar_c_caps_assets_cc_by_sa_and_ml_chem_r3(self) -> None:
        # SKILL.md
        skill_raw = SKILL_MD.read_bytes()
        self.assertFalse(skill_raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", skill_raw)
        skill = skill_raw.decode("utf-8")
        self.assertIsNone(CJK_RE.search(skill))
        self.assertLessEqual(len(skill), 3000)
        self.assertIn("disable-model-invocation: true", skill)
        self.assertIn("PLAYBOOK_INDEX.md", skill)
        self.assertIn("QUARANTINE_OVERLAY.md", skill)
        self.assertIn("SCHEMAS_V2.json", skill)
        self.assertIn("exact set membership", skill.lower())

        # PLAYBOOK_INDEX.md
        self.assertTrue(PLAYBOOK_PATH.is_file(), f"Missing {PLAYBOOK_PATH}")
        pb_raw = PLAYBOOK_PATH.read_bytes()
        self.assertFalse(pb_raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", pb_raw)
        pb = pb_raw.decode("utf-8")
        self.assertIsNone(CJK_RE.search(pb))
        self.assertLessEqual(len(pb.splitlines()), 120)
        # Zero blockquotes or code fences on link_only / CC-BY-SA references
        self.assertFalse(any(ln.lstrip().startswith(">") for ln in pb.splitlines()), "Blockquote forbidden in PLAYBOOK_INDEX.md")
        self.assertNotIn("```", pb, "Code fence forbidden in PLAYBOOK_INDEX.md")

        # QUARANTINE_OVERLAY.md
        self.assertTrue(QUARANTINE_PATH.is_file(), f"Missing {QUARANTINE_PATH}")
        qo_raw = QUARANTINE_PATH.read_bytes()
        self.assertFalse(qo_raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", qo_raw)
        qo = qo_raw.decode("utf-8")
        self.assertIsNone(CJK_RE.search(qo))
        self.assertLessEqual(len(qo.splitlines()), 60)
        self.assertIn("## Banned", qo)

        # EXTERNAL_ASSETS.json schema compliance
        schemas = json.loads(SCHEMAS_PATH.read_text(encoding="utf-8"))
        ea_schema = schemas["external_assets_schema"]
        assets_doc = json.loads(ASSETS_PATH.read_text(encoding="utf-8"))
        assets = assets_doc["assets"]
        self.assertGreaterEqual(len(assets), 10)
        req_keys = set(ea_schema["required_keys"])
        valid_modes = set(ea_schema["adoption_modes"])
        by_id: dict[str, dict[str, object]] = {}
        for item in assets:
            self.assertTrue(req_keys.issubset(item.keys()), item.get("id"))
            self.assertIn(item["adoption_mode"], valid_modes, item["id"])
            pc = item["pinned_commit"]
            if pc is not None:
                self.assertRegex(str(pc), HEX40_RE, item["id"])
            else:
                self.assertIn(item["adoption_mode"], {"link_only", "tool_dependency"}, item["id"])
            if str(item["license_spdx"]).startswith(ea_schema["cc_by_sa_prefix"]):
                self.assertEqual(item["adoption_mode"], "link_only", item["id"])
                self.assertTrue(bool(str(item["attribution"]).strip()), item["id"])
            by_id[str(item["id"])] = item
        self.assertIn("orchestra-research-ai-research-skills", by_id)
        self.assertEqual(by_id["k-dense-scientific-agent-skills"]["adoption_mode"], "api_only")
        self.assertEqual(by_id["wandb-tensorboard-aim"]["adoption_mode"], "tool_dependency")

        # ml-chem.md R3 6-row lock + ## 3. v2 citations
        ml_raw = ML_CHEM.read_bytes()
        self.assertFalse(ml_raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", ml_raw)
        ml = ml_raw.decode("utf-8")
        self.assertIsNone(CJK_RE.search(ml))
        self.assertIn("## 3. Training Pre-Flight & Mid-Flight Incident Audit", ml)
        sec3 = ml.split("## 3. Training Pre-Flight & Mid-Flight Incident Audit", 1)[1]
        for token in ("early-check", "check_eval_integrity.py", "check_fork_probe.py", "RUN_START", "PROBE_RESULT", "DEAD_END"):
            self.assertIn(token, sec3, f"ml-chem.md ## 3. missing '{token}'")
        r3_section = ml.split("### R3 ", 1)[1].split("### R4 ", 1)[0]
        header = (
            "| Spec Item | Master Plan / Phase Contract Requirement | Production Source (file:line) | "
            "Measured Runtime Value | Parity Verdict |"
        )
        _, table = r3_section.split(header, 1)
        rows = [ln for ln in table.splitlines() if ln.startswith("|")][1:]
        self.assertEqual(len(rows), 6)

    def test_t14_red_freeze_verify_rejects_dirty_and_head_as_red_commit(self) -> None:
        # Simulate base -> RED_COMMIT -> GREEN_COMMIT and verify the frozen RED guard logic
        sim = self.tmp / "sim_red_freeze"
        sim.mkdir()
        env = _git_env()
        subprocess.run(["git", "init", "-b", "main"], cwd=sim, env=env, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "test"], cwd=sim, env=env, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@localhost"], cwd=sim, env=env, check=True, capture_output=True)
        subprocess.run(["git", "config", "commit.gpgsign", "false"], cwd=sim, env=env, check=True, capture_output=True)

        _put(sim, "prod.py", "x = 1\n")
        subprocess.run(["git", "add", "-A"], cwd=sim, env=env, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "base"], cwd=sim, env=env, check=True, capture_output=True)
        base_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=sim, env=env, check=True, capture_output=True, text=True).stdout.strip()

        _put(sim, "SCHEMAS_V2.json", "{}\n")
        subprocess.run(["git", "add", "-A"], cwd=sim, env=env, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "red"], cwd=sim, env=env, check=True, capture_output=True)
        red_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=sim, env=env, check=True, capture_output=True, text=True).stdout.strip()

        _put(sim, "prod.py", "x = 2\n")
        subprocess.run(["git", "add", "-A"], cwd=sim, env=env, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "green"], cwd=sim, env=env, check=True, capture_output=True)
        head_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=sim, env=env, check=True, capture_output=True, text=True).stdout.strip()

        def _check_freeze(red_commit: str) -> bool:
            porcelain = subprocess.run(["git", "status", "--porcelain"], cwd=sim, env=env, check=True, capture_output=True, text=True).stdout.strip()
            if porcelain:
                return False
            parent = subprocess.run(["git", "rev-parse", f"{red_commit}^"], cwd=sim, env=env, check=True, capture_output=True, text=True).stdout.strip()
            if parent != base_sha:
                return False
            diff = subprocess.run(
                ["git", "diff", "--exit-code", red_commit, "--", "SCHEMAS_V2.json"],
                cwd=sim,
                env=env,
                capture_output=True,
                check=False,
            )
            return diff.returncode == 0

        # Valid RED_COMMIT passes
        self.assertTrue(_check_freeze(red_sha))
        # RED_COMMIT=HEAD fails (HEAD^ == red_sha != base_sha)
        self.assertFalse(_check_freeze(head_sha))
        # Dirty working tree fails
        _put(sim, "prod.py", "x = 3\n")
        self.assertFalse(_check_freeze(red_sha))


if __name__ == "__main__":
    unittest.main(verbosity=2)
