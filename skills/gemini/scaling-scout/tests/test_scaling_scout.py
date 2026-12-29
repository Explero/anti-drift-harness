"""RED-first acceptance tests for anti-drift-harness v3.3.6 scaling-scout MVP (T01-T14)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import random
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType

REPO = Path(__file__).resolve().parents[4]
SS_DIR = REPO / "skills" / "gemini" / "scaling-scout"
LADDER_SCRIPT = SS_DIR / "scripts" / "check_scaling_ladder.py"
SCHEMAS_PATH = SS_DIR / "references" / "SCALING_SCHEMAS_V1.json"
PLAYBOOK_MD = SS_DIR / "references" / "TOURNAMENT_PLAYBOOK.md"
SKILL_MD = SS_DIR / "SKILL.md"
EVAL_INTEGRITY_SCRIPT = REPO / "skills" / "gemini" / "flight-guard" / "scripts" / "check_eval_integrity.py"
CONTRACT_TEMPLATE = REPO / "templates" / "starter-kit" / "contract.template.json"
ML_CHEM = REPO / "skills" / "gemini" / "redteam" / "profiles" / "ml-chem.md"

SHA_TEST_MANIFEST = "c" * 64
SHA_VAL_MANIFEST = "d" * 64
SHA_EVALUATOR = "e" * 64
SHA_ALT = "f" * 64
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
DEFAULT_5PT_RUNGS: list[tuple[str, float]] = [
    ("r1", 1.0),
    ("r2", 2.0),
    ("r3", 5.0),
    ("r4", 12.0),
    ("r5", 25.0),
]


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


def _write_jsonl(path: Path, rows: list[dict[str, object]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(json.dumps(r) for r in rows) + ("\n" if rows else "")
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _lf_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _power_curve(e_val: float, a_val: float, alpha: float, cs: list[float]) -> list[float]:
    return [e_val + a_val * (c ** (-alpha)) for c in cs]


def _make_seed_plan(
    archs: dict[str, tuple[str, list[str], list[int]]],
) -> dict[str, dict[str, object]]:
    plan: dict[str, dict[str, object]] = {}
    for arch_id, (family, rung_ids, seeds) in archs.items():
        plan[arch_id] = {
            "family": family,
            "rungs": {rid: list(seeds) for rid in rung_ids},
        }
    return plan


def _default_tournament(
    *,
    seed_plan: dict[str, dict[str, object]] | None = None,
    **overrides: object,
) -> dict[str, object]:
    if seed_plan is None:
        rids = [rid for rid, _ in DEFAULT_5PT_RUNGS]
        seed_plan = _make_seed_plan(
            {
                "arch_a": ("eq_gnn", rids, [101, 102]),
                "arch_b": ("eq_gnn", rids, [101, 102]),
            }
        )
    st: dict[str, object] = {
        "budget_regime": "program_budget",
        "ladder_mode": "fixed_N_epoch_ladder",
        "fit_policy": "3param_ladder",
        "compute_axis": "gpu_hours",
        "c_full_gpu_hours": 150.0,
        "program_budget_gpu_hours": 800.0,
        "c_target": 150.0,
        "search_budget_cap_gpu_hours": 150.0,
        "val_size": 500,
        "val_manifest_sha256": SHA_VAL_MANIFEST,
        "evaluator_sha256": SHA_EVALUATOR,
        "eval_protocol_id": "proto_v1",
        "metric_name": "val_loss",
        "gpu_sku": "H100-80GB",
        "precision": "bf16",
        "hp_trials_per_arch": 4,
        "delta_prac": 0.02,
        "e_phys": 0.05,
        "seed_plan": seed_plan,
        "max_cpu_hours": None,
        "preserve_family_diversity": True,
        "min_distinct_families": 2,
        "initial_candidates": 4,
    }
    st.update(overrides)
    return st


def _make_v2_contract(
    *,
    scaling_tournament: dict[str, object] | None = None,
    use_default_tournament: bool = True,
    **overrides: object,
) -> dict[str, object]:
    st_val = _default_tournament() if (scaling_tournament is None and use_default_tournament) else scaling_tournament
    data: dict[str, object] = {
        "claim_id": "CLM-001",
        "core_e2e_goal": "Keep end-to-end training and scaling-scout gates green.",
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
        "test_manifest_sha256": SHA_TEST_MANIFEST,
        "decay_probe_schedule": {"min_steps": 200, "lr_ratio_max": 0.1},
        "declared_slices": ["hard_slice"],
        "trivial_baselines": ["mean_floor"],
        "kill_criteria": [{"metric": "val_loss", "op": ">", "threshold": 5.0, "at_step": 1000}],
        "declared_stage_switches": [],
        "scaling_tournament": st_val,
        "domain_pack_order": ["mlip", "flow_ts", "gnn", "llm"],
        "spike_policy": {"rollback_quota": 2, "skip_window_batches": 200},
        "fork_budget_pct": 0.10,
    }
    data.update(overrides)
    return data


def _make_locked_repo(
    root: Path,
    *,
    scaling_tournament: dict[str, object] | None = None,
    use_default_tournament: bool = True,
    contract_overrides: dict[str, object] | None = None,
    tag: str | None = "baseline/test/v0",
) -> tuple[Path, str, dict[str, object]]:
    root.mkdir(parents=True, exist_ok=True)
    env = _git_env()
    subprocess.run(["git", "init", "-b", "main"], cwd=root, env=env, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=root, env=env, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@localhost"], cwd=root, env=env, check=True, capture_output=True)
    subprocess.run(["git", "config", "commit.gpgsign", "false"], cwd=root, env=env, check=True, capture_output=True)
    contract = _make_v2_contract(
        scaling_tournament=scaling_tournament,
        use_default_tournament=use_default_tournament,
        **(contract_overrides or {}),
    )
    cpath = _put(root, "contract.json", json.dumps(contract, indent=2) + "\n")
    subprocess.run(["git", "add", "contract.json"], cwd=root, env=env, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "lock contract"], cwd=root, env=env, check=True, capture_output=True)
    if tag is not None:
        subprocess.run(["git", "tag", "-a", tag, "-m", "v0"], cwd=root, env=env, check=True, capture_output=True)
    return cpath, _lf_sha256(cpath), contract


def _build_rows(
    contract: dict[str, object],
    contract_sha: str,
    *,
    arch_rungs: dict[str, list[tuple[str, float, list[float]]]],
    scheduler_type: str = "wsd_1_minus_sqrt",
    decay_frac: float = 0.15,
    lr_at_eval: float = 1e-5,
    peak_lr: float = 1e-3,
    eval_gpu_hours: float = 0.4,
    inc_train_non_gpu_hours: float = 2.0,
    overhead_rows: list[dict[str, object]] | None = None,
    result_extra: dict[tuple[str, str], dict[str, object]] | None = None,
) -> list[dict[str, object]]:
    """Build clean LAUNCH + RESULT (+ OVERHEAD) rows matching seed_plan."""
    st = contract["scaling_tournament"]
    if not isinstance(st, dict):
        raise TypeError("scaling_tournament must be a dict")
    seed_plan = st["seed_plan"]
    if not isinstance(seed_plan, dict):
        raise TypeError("seed_plan must be a dict")
    ladder_mode = str(st["ladder_mode"])
    compute_axis = str(st["compute_axis"])
    rows: list[dict[str, object]] = []
    for arch_id, rung_specs in arch_rungs.items():
        arch_plan = seed_plan[arch_id]
        if not isinstance(arch_plan, dict):
            raise TypeError(f"seed_plan[{arch_id}] must be a dict")
        family = str(arch_plan["family"])
        rungs_plan = arch_plan["rungs"]
        if not isinstance(rungs_plan, dict):
            raise TypeError(f"seed_plan[{arch_id}].rungs must be a dict")
        prev_c = 0.0
        for rung_id, compute_c, seed_vals in rung_specs:
            seeds = rungs_plan[rung_id]
            if not isinstance(seeds, list) or len(seeds) != len(seed_vals):
                raise ValueError(f"seed count mismatch for {arch_id}/{rung_id}")
            if compute_axis == "gpu_hours":
                if ladder_mode == "fixed_N_epoch_ladder":
                    inc_train = (1.0 - decay_frac) * (compute_c - prev_c) + decay_frac * compute_c
                else:
                    inc_train = compute_c
            else:
                inc_train = inc_train_non_gpu_hours
            prev_c = compute_c
            total_steps = max(100, round(1000.0 * compute_c))
            decay_steps = round(decay_frac * total_steps)
            for seed, val in zip(seeds, seed_vals, strict=True):
                rows.append(
                    {
                        "record_type": "LAUNCH",
                        "contract_sha256": contract_sha,
                        "arch_id": arch_id,
                        "family": family,
                        "rung_id": rung_id,
                        "seed": seed,
                        "compute_c": compute_c,
                    }
                )
                res: dict[str, object] = {
                    "record_type": "RESULT",
                    "arch_id": arch_id,
                    "rung_id": rung_id,
                    "seed": seed,
                    "status": "ok",
                    "nonfinite_steps": 0,
                    "compute_c": compute_c,
                    "metric_name": st["metric_name"],
                    "metric_value": val,
                    "scheduler_type": scheduler_type,
                    "peak_lr": peak_lr,
                    "lr_at_eval": lr_at_eval,
                    "decay_steps": decay_steps,
                    "total_steps": total_steps,
                    "eval_step": total_steps,
                    "cooled_final_step": total_steps,
                    "selection_rule": "final_cooled",
                    "eval_split": "val_main",
                    "n_eval": st["val_size"],
                    "val_manifest_sha256": st["val_manifest_sha256"],
                    "evaluator_sha256": st["evaluator_sha256"],
                    "eval_protocol_id": st["eval_protocol_id"],
                    "gpu_sku": st["gpu_sku"],
                    "precision": st["precision"],
                    "hp_trials": st["hp_trials_per_arch"],
                    "incremental_train_gpu_hours": round(inc_train, 6),
                    "eval_gpu_hours": eval_gpu_hours,
                }
                if result_extra and (arch_id, rung_id) in result_extra:
                    res.update(result_extra[(arch_id, rung_id)])
                rows.append(res)
    if overhead_rows:
        rows.extend(overhead_rows)
    return rows


def _clean_5pt_arch_rungs(
    *,
    rungs: list[tuple[str, float]] = DEFAULT_5PT_RUNGS,
    noise: float = 0.003,
) -> dict[str, list[tuple[str, float, list[float]]]]:
    cs = [c for _, c in rungs]
    la = _power_curve(0.20, 1.00, 0.45, cs)
    lb = _power_curve(0.50, 1.10, 0.35, cs)
    hi = math.exp(noise)
    lo = math.exp(-noise)
    return {
        "arch_a": [(rid, c, [v * hi, v * lo]) for (rid, c), v in zip(rungs, la, strict=True)],
        "arch_b": [(rid, c, [v * hi, v * lo]) for (rid, c), v in zip(rungs, lb, strict=True)],
    }


def _clean_coord(
    *,
    arch_id: str = "arch_a",
    arch_uses_equivariant_irreps: bool = True,
    width_checks: list[dict[str, object]] | None = None,
    irrep_checks: list[dict[str, object]] | None = None,
    lr_sweep: list[dict[str, object]] | None = None,
    include_irrep: bool = True,
) -> dict[str, object]:
    doc: dict[str, object] = {
        "schema": "scaling_coord_v1",
        "arch_id": arch_id,
        "arch_uses_equivariant_irreps": arch_uses_equivariant_irreps,
        "width_checks": width_checks
        if width_checks is not None
        else [
            {"width": 64, "layers": {"embed": 1.00, "block0": 0.98}},
            {"width": 128, "layers": {"embed": 1.05, "block0": 1.02}},
            {"width": 256, "layers": {"embed": 1.08, "block0": 1.04}},
        ],
        "lr_sweep": lr_sweep
        if lr_sweep is not None
        else [
            {"lr": 1e-4, "val_loss": 0.62},
            {"lr": 3e-4, "val_loss": 0.44},
            {"lr": 1e-3, "val_loss": 0.59},
        ],
    }
    if include_irrep:
        doc["irrep_checks"] = (
            irrep_checks
            if irrep_checks is not None
            else [
                {"width": 64, "layers": {"block0": {"l0": 1.00, "l1": 1.08, "l2": 1.12}}},
                {"width": 128, "layers": {"block0": {"l0": 1.04, "l1": 1.10, "l2": 1.15}}},
            ]
        )
    return doc


class _ScalingScoutBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def _load_module(self) -> ModuleType:
        self.assertTrue(LADDER_SCRIPT.is_file(), f"Missing production script: {LADDER_SCRIPT}")
        spec = importlib.util.spec_from_file_location("check_scaling_ladder", LADDER_SCRIPT)
        self.assertIsNotNone(spec, f"Failed to create spec for {LADDER_SCRIPT}")
        if spec is None or spec.loader is None:
            self.fail(f"Missing loader for {LADDER_SCRIPT}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def _run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        self.assertTrue(LADDER_SCRIPT.is_file(), f"Missing production script: {LADDER_SCRIPT}")
        return subprocess.run(
            [sys.executable, "-B", "-O", str(LADDER_SCRIPT), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    def _run_fit(
        self,
        ledger_path: Path,
        contract_path: Path,
        out_path: Path,
        *,
        seed: int = 42,
        n_boot: int = 1000,
    ) -> tuple[subprocess.CompletedProcess[str], dict[str, object] | None]:
        proc = self._run_cli(
            "--mode",
            "fit-ladder",
            "--ledger",
            str(ledger_path),
            "--contract",
            str(contract_path),
            "--seed",
            str(seed),
            "--n-boot",
            str(n_boot),
            "--out-json",
            str(out_path),
        )
        if out_path.is_file():
            return proc, json.loads(out_path.read_text(encoding="utf-8"))
        return proc, None

    def _run_coord(
        self,
        coord_path: Path,
        contract_path: Path,
        out_path: Path,
    ) -> tuple[subprocess.CompletedProcess[str], dict[str, object] | None]:
        proc = self._run_cli(
            "--mode",
            "check-coord",
            "--coord-json",
            str(coord_path),
            "--contract",
            str(contract_path),
            "--out-json",
            str(out_path),
        )
        if out_path.is_file():
            return proc, json.loads(out_path.read_text(encoding="utf-8"))
        return proc, None

    def _assert_kv_stdout(self, proc: subprocess.CompletedProcess[str]) -> None:
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        self.assertLess(len(lines), 15, f"Expected <15 lines on stdout, got {len(lines)}: {lines}")
        joined = "\n".join(lines)
        for key in ("VERDICT=", "EXIT_CODE=", "CODES=", "WARNINGS="):
            self.assertIn(key, joined, f"Missing {key} in stdout: {joined}")


class TestT01RegimeAndExtrapolation(_ScalingScoutBase):
    def test_t01_single_run_3param_forbidden(self) -> None:
        rungs = [("r1", 0.5), ("r2", 1.0), ("r3", 2.0), ("r4", 4.0), ("r5", 8.0)]
        rids = [r for r, _ in rungs]
        st = _default_tournament(
            budget_regime="single_run",
            fit_policy="3param_ladder",
            c_full_gpu_hours=200.0,
            program_budget_gpu_hours=None,
            c_target=200.0,
            search_budget_cap_gpu_hours=50.0,
            seed_plan=_make_seed_plan(
                {"arch_a": ("eq_gnn", rids, [101, 102]), "arch_b": ("eq_gnn", rids, [101, 102])}
            ),
        )
        cpath, csha, contract = _make_locked_repo(self.tmp / "r1", scaling_tournament=st)
        rows = _build_rows(contract, csha, arch_rungs=_clean_5pt_arch_rungs(rungs=rungs), eval_gpu_hours=0.1)
        lpath = _write_jsonl(self.tmp / "l1.jsonl", rows)
        proc, out = self._run_fit(lpath, cpath, self.tmp / "o1.json")
        self.assertEqual(proc.returncode, 1, (proc.stdout, proc.stderr))
        self.assertIsNotNone(out)
        if out is not None:
            self.assertEqual(out["verdict"], "GATE_FAIL")
            self.assertIn("SINGLE_RUN_3PARAM_FORBIDDEN", out["codes"])

    def test_t01_extrapolation_gt_30x_and_advisory_10_to_30x(self) -> None:
        rungs = [("r1", 0.5), ("r2", 1.0), ("r3", 2.0), ("r4", 5.0), ("r5", 10.0)]
        rids = [r for r, _ in rungs]
        # 40x extrapolation (>30x -> exit 1)
        st_bad = _default_tournament(
            c_full_gpu_hours=400.0,
            program_budget_gpu_hours=1000.0,
            c_target=400.0,
            search_budget_cap_gpu_hours=150.0,
            seed_plan=_make_seed_plan(
                {"arch_a": ("eq_gnn", rids, [101, 102]), "arch_b": ("eq_gnn", rids, [101, 102])}
            ),
        )
        cpath, csha, contract = _make_locked_repo(self.tmp / "r_ext40", scaling_tournament=st_bad)
        rows = _build_rows(contract, csha, arch_rungs=_clean_5pt_arch_rungs(rungs=rungs), eval_gpu_hours=0.2)
        proc, out = self._run_fit(_write_jsonl(self.tmp / "l_ext40.jsonl", rows), cpath, self.tmp / "o_ext40.json")
        self.assertEqual(proc.returncode, 1, (proc.stdout, proc.stderr))
        self.assertIsNotNone(out)
        if out is not None:
            self.assertEqual(out["verdict"], "GATE_FAIL")
            self.assertIn("EXTRAPOLATION_RATIO_EXCEEDED", out["codes"])

        # 20x extrapolation (10x < 20x <= 30x -> exit 0, KEEP_BOTH, ADVISORY_EXTRAPOLATION_ONLY)
        st_adv = _default_tournament(
            c_full_gpu_hours=200.0,
            program_budget_gpu_hours=600.0,
            c_target=200.0,
            search_budget_cap_gpu_hours=100.0,
            seed_plan=_make_seed_plan(
                {"arch_a": ("eq_gnn", rids, [101, 102]), "arch_b": ("eq_gnn", rids, [101, 102])}
            ),
        )
        cpath2, csha2, contract2 = _make_locked_repo(self.tmp / "r_ext20", scaling_tournament=st_adv)
        rows2 = _build_rows(contract2, csha2, arch_rungs=_clean_5pt_arch_rungs(rungs=rungs), eval_gpu_hours=0.2)
        proc2, out2 = self._run_fit(_write_jsonl(self.tmp / "l_ext20.jsonl", rows2), cpath2, self.tmp / "o_ext20.json")
        self.assertEqual(proc2.returncode, 0, (proc2.stdout, proc2.stderr))
        self.assertIsNotNone(out2)
        if out2 is not None:
            self.assertEqual(out2["verdict"], "KEEP_BOTH")
            self.assertIn("ADVISORY_EXTRAPOLATION_ONLY", out2["warnings"])
            per_arch = out2["per_arch"]
            self.assertIsInstance(per_arch, dict)
            if isinstance(per_arch, dict):
                verdicts = [v["verdict"] for v in per_arch.values()]
                self.assertNotIn("ELIMINATE", verdicts)

    def test_t01_single_run_max_proxy_promote_keep_both_and_mismatched_cmax(self) -> None:
        rids = ["r1", "r2"]
        base_st = _default_tournament(
            budget_regime="single_run",
            fit_policy="max_proxy",
            c_full_gpu_hours=200.0,
            program_budget_gpu_hours=None,
            c_target=200.0,
            search_budget_cap_gpu_hours=50.0,
            seed_plan=_make_seed_plan(
                {"arch_a": ("eq_gnn", rids, [101, 102]), "arch_b": ("eq_gnn", rids, [101, 102])}
            ),
        )
        # Clear winner (arch_a lower AND steeper) -> PROMOTE
        cpath, csha, contract = _make_locked_repo(self.tmp / "r_mp_win", scaling_tournament=base_st)
        rows = _build_rows(
            contract,
            csha,
            arch_rungs={
                "arch_a": [("r1", 2.0, [1.005, 0.995]), ("r2", 8.0, [0.452, 0.448])],
                "arch_b": [("r1", 2.0, [1.305, 1.295]), ("r2", 8.0, [0.903, 0.897])],
            },
            eval_gpu_hours=0.2,
        )
        proc, out = self._run_fit(_write_jsonl(self.tmp / "l_mp_win.jsonl", rows), cpath, self.tmp / "o_mp_win.json")
        self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
        self._assert_kv_stdout(proc)
        self.assertIsNotNone(out)
        if out is not None:
            self.assertEqual(out["verdict"], "PROMOTE")
            self.assertEqual(out["leader"], "arch_a")
            self.assertEqual(out["fit_policy_used"], "max_proxy")
            self.assertIsNone(out["extrap_ratio"])
            self.assertIsNone(out["r3_forecast_band"])
            self.assertEqual(out["per_arch"]["arch_b"]["verdict"], "ELIMINATE")

        # Close pair -> KEEP_BOTH
        rows_close = _build_rows(
            contract,
            csha,
            arch_rungs={
                "arch_a": [("r1", 2.0, [1.005, 0.995]), ("r2", 8.0, [0.702, 0.698])],
                "arch_b": [("r1", 2.0, [1.025, 1.015]), ("r2", 8.0, [0.712, 0.708])],
            },
            eval_gpu_hours=0.2,
        )
        proc_c, out_c = self._run_fit(
            _write_jsonl(self.tmp / "l_mp_close.jsonl", rows_close), cpath, self.tmp / "o_mp_close.json"
        )
        self.assertEqual(proc_c.returncode, 0, (proc_c.stdout, proc_c.stderr))
        self.assertIsNotNone(out_c)
        if out_c is not None:
            self.assertEqual(out_c["verdict"], "KEEP_BOTH")
            self.assertEqual(out_c["per_arch"]["arch_b"]["verdict"], "KEEP_BOTH")

        # Steeper runner-up -> KEEP_BOTH
        rows_steep = _build_rows(
            contract,
            csha,
            arch_rungs={
                "arch_a": [("r1", 2.0, [0.652, 0.648]), ("r2", 8.0, [0.502, 0.498])],
                "arch_b": [("r1", 2.0, [1.805, 1.795]), ("r2", 8.0, [0.753, 0.747])],
            },
            eval_gpu_hours=0.2,
        )
        proc_s, out_s = self._run_fit(
            _write_jsonl(self.tmp / "l_mp_steep.jsonl", rows_steep), cpath, self.tmp / "o_mp_steep.json"
        )
        self.assertEqual(proc_s.returncode, 0, (proc_s.stdout, proc_s.stderr))
        self.assertIsNotNone(out_s)
        if out_s is not None:
            self.assertEqual(out_s["verdict"], "KEEP_BOTH")
            self.assertEqual(out_s["per_arch"]["arch_b"]["verdict"], "KEEP_BOTH")

        # Mismatched C_max -> exit 1 INCOMPARABLE_MAX_PROXY_C
        rows_mis = _build_rows(
            contract,
            csha,
            arch_rungs={
                "arch_a": [("r1", 2.0, [1.005, 0.995]), ("r2", 8.0, [0.452, 0.448])],
                "arch_b": [("r1", 2.0, [1.305, 1.295]), ("r2", 6.0, [0.903, 0.897])],
            },
            eval_gpu_hours=0.2,
        )
        proc_m, out_m = self._run_fit(
            _write_jsonl(self.tmp / "l_mp_mis.jsonl", rows_mis), cpath, self.tmp / "o_mp_mis.json"
        )
        self.assertEqual(proc_m.returncode, 1, (proc_m.stdout, proc_m.stderr))
        self.assertIsNotNone(out_m)
        if out_m is not None:
            self.assertEqual(out_m["verdict"], "GATE_FAIL")
            self.assertIn("INCOMPARABLE_MAX_PROXY_C", out_m["codes"])


class TestT02PointCountTiers(_ScalingScoutBase):
    def test_t02_insufficient_points_and_3pt_auto_advisory(self) -> None:
        # n_i = 4 under 3param_ladder -> exit 1 INSUFFICIENT_POINTS_FOR_3PARAM
        r4 = [("r1", 1.0), ("r2", 3.0), ("r3", 8.0), ("r4", 20.0)]
        rids4 = [r for r, _ in r4]
        st4 = _default_tournament(
            fit_policy="3param_ladder",
            seed_plan=_make_seed_plan(
                {"arch_a": ("eq_gnn", rids4, [101, 102]), "arch_b": ("eq_gnn", rids4, [101, 102])}
            ),
        )
        c4, sha4, con4 = _make_locked_repo(self.tmp / "r_4p_3p", scaling_tournament=st4)
        rows4 = _build_rows(con4, sha4, arch_rungs=_clean_5pt_arch_rungs(rungs=r4))
        p4, o4 = self._run_fit(_write_jsonl(self.tmp / "l4.jsonl", rows4), c4, self.tmp / "o4.json")
        self.assertEqual(p4.returncode, 1, (p4.stdout, p4.stderr))
        self.assertIsNotNone(o4)
        if o4 is not None:
            self.assertIn("INSUFFICIENT_POINTS_FOR_3PARAM", o4["codes"])

        # n_i = 2 under auto -> exit 1 INSUFFICIENT_LADDER_POINTS
        r2 = [("r1", 2.0), ("r2", 20.0)]
        rids2 = [r for r, _ in r2]
        st2 = _default_tournament(
            fit_policy="auto",
            seed_plan=_make_seed_plan(
                {"arch_a": ("eq_gnn", rids2, [101, 102]), "arch_b": ("eq_gnn", rids2, [101, 102])}
            ),
        )
        c2, sha2, con2 = _make_locked_repo(self.tmp / "r_2p_auto", scaling_tournament=st2)
        rows2 = _build_rows(con2, sha2, arch_rungs=_clean_5pt_arch_rungs(rungs=r2))
        p2, o2 = self._run_fit(_write_jsonl(self.tmp / "l2.jsonl", rows2), c2, self.tmp / "o2.json")
        self.assertEqual(p2.returncode, 1, (p2.stdout, p2.stderr))
        self.assertIsNotNone(o2)
        if o2 is not None:
            self.assertIn("INSUFFICIENT_LADDER_POINTS", o2["codes"])

        # n_i = 3 under auto -> exit 0 KEEP_BOTH + ADVISORY_3PT_ONLY, err_llo is None
        r3 = [("r1", 1.0), ("r2", 5.0), ("r3", 25.0)]
        rids3 = [r for r, _ in r3]
        st3 = _default_tournament(
            fit_policy="auto",
            seed_plan=_make_seed_plan(
                {"arch_a": ("eq_gnn", rids3, [101, 102]), "arch_b": ("eq_gnn", rids3, [101, 102])}
            ),
        )
        c3, sha3, con3 = _make_locked_repo(self.tmp / "r_3p_auto", scaling_tournament=st3)
        rows3 = _build_rows(con3, sha3, arch_rungs=_clean_5pt_arch_rungs(rungs=r3))
        p3, o3 = self._run_fit(_write_jsonl(self.tmp / "l3.jsonl", rows3), c3, self.tmp / "o3.json")
        self.assertEqual(p3.returncode, 0, (p3.stdout, p3.stderr))
        self.assertIsNotNone(o3)
        if o3 is not None:
            self.assertEqual(o3["verdict"], "KEEP_BOTH")
            self.assertIn("ADVISORY_3PT_ONLY", o3["warnings"])
            self.assertIsNone(o3["per_arch"]["arch_a"]["err_llo"])
            self.assertIsNone(o3["per_arch"]["arch_b"]["err_llo"])
            self.assertNotIn("ELIMINATE", [v["verdict"] for v in o3["per_arch"].values()])

    def test_t02_4pt_ci_union_within_3x_and_beyond_3x(self) -> None:
        r4_ep = [("r1", 5.0), ("r2", 15.0), ("r3", 40.0), ("r4", 100.0)]
        rids = [r for r, _ in r4_ep]
        cs = [c for _, c in r4_ep]
        la = _power_curve(0.08, 1.00, 0.45, cs)
        lb = _power_curve(0.55, 1.00, 0.35, cs)
        hi, lo = math.exp(0.002), math.exp(-0.002)
        arch_rungs = {
            "arch_a": [(rid, c, [v * hi, v * lo]) for (rid, c), v in zip(r4_ep, la, strict=True)],
            "arch_b": [(rid, c, [v * hi, v * lo]) for (rid, c), v in zip(r4_ep, lb, strict=True)],
        }
        # extrap = 250 / 100 = 2.5 <= 3.0 -> PROMOTE
        st_ok = _default_tournament(
            fit_policy="ci_union_4pt",
            compute_axis="epochs",
            c_target=250.0,
            seed_plan=_make_seed_plan(
                {"arch_a": ("eq_gnn", rids, [101, 102]), "arch_b": ("eq_gnn", rids, [101, 102])}
            ),
        )
        c_ok, sha_ok, con_ok = _make_locked_repo(self.tmp / "r_4p_ok", scaling_tournament=st_ok)
        rows_ok = _build_rows(con_ok, sha_ok, arch_rungs=arch_rungs, inc_train_non_gpu_hours=3.0)
        p_ok, o_ok = self._run_fit(_write_jsonl(self.tmp / "l4_ok.jsonl", rows_ok), c_ok, self.tmp / "o4_ok.json")
        self.assertEqual(p_ok.returncode, 0, (p_ok.stdout, p_ok.stderr))
        self.assertIsNotNone(o_ok)
        if o_ok is not None:
            self.assertEqual(o_ok["verdict"], "PROMOTE")
            self.assertEqual(o_ok["leader"], "arch_a")
            self.assertEqual(o_ok["per_arch"]["arch_b"]["verdict"], "ELIMINATE")

        # extrap = 500 / 100 = 5.0 > 3.0 -> KEEP_BOTH + ADVISORY_EXTRAPOLATION_ONLY
        st_adv = _default_tournament(
            fit_policy="ci_union_4pt",
            compute_axis="epochs",
            c_target=500.0,
            seed_plan=_make_seed_plan(
                {"arch_a": ("eq_gnn", rids, [101, 102]), "arch_b": ("eq_gnn", rids, [101, 102])}
            ),
        )
        c_adv, sha_adv, con_adv = _make_locked_repo(self.tmp / "r_4p_adv", scaling_tournament=st_adv)
        rows_adv = _build_rows(con_adv, sha_adv, arch_rungs=arch_rungs, inc_train_non_gpu_hours=3.0)
        p_adv, o_adv = self._run_fit(_write_jsonl(self.tmp / "l4_adv.jsonl", rows_adv), c_adv, self.tmp / "o4_adv.json")
        self.assertEqual(p_adv.returncode, 0, (p_adv.stdout, p_adv.stderr))
        self.assertIsNotNone(o_adv)
        if o_adv is not None:
            self.assertEqual(o_adv["verdict"], "KEEP_BOTH")
            self.assertIn("ADVISORY_EXTRAPOLATION_ONLY", o_adv["warnings"])
            self.assertNotIn("ELIMINATE", [v["verdict"] for v in o_adv["per_arch"].values()])


class TestT03SchedulerAndCooldown(_ScalingScoutBase):
    def test_t03_scheduler_cooldown_and_positive_twin(self) -> None:
        cpath, csha, contract = _make_locked_repo(self.tmp / "r_sched")
        base_rungs = _clean_5pt_arch_rungs()

        # Banned scheduler -> DISALLOWED_SCHEDULER
        rows_ban = _build_rows(contract, csha, arch_rungs=base_rungs, scheduler_type="reduce_lr_on_plateau")
        p1, o1 = self._run_fit(_write_jsonl(self.tmp / "l_ban.jsonl", rows_ban), cpath, self.tmp / "o_ban.json")
        self.assertEqual(p1.returncode, 1, (p1.stdout, p1.stderr))
        self.assertIsNotNone(o1)
        if o1 is not None:
            self.assertIn("DISALLOWED_SCHEDULER", o1["codes"])

        # Mode A1 (fixed_N_epoch_ladder) with linear_d2z -> DISALLOWED_SCHEDULER
        rows_lin = _build_rows(contract, csha, arch_rungs=base_rungs, scheduler_type="linear_d2z", decay_frac=0.60)
        p2, o2 = self._run_fit(_write_jsonl(self.tmp / "l_lin.jsonl", rows_lin), cpath, self.tmp / "o_lin.json")
        self.assertEqual(p2.returncode, 1, (p2.stdout, p2.stderr))
        self.assertIsNotNone(o2)
        if o2 is not None:
            self.assertIn("DISALLOWED_SCHEDULER", o2["codes"])

        # Uncooled checkpoint (lr_at_eval / peak_lr = 0.25 > 0.10) -> UNCOOLED_CHECKPOINT_FORBIDDEN
        rows_unc = _build_rows(contract, csha, arch_rungs=base_rungs, lr_at_eval=2.5e-4, peak_lr=1e-3)
        p3, o3 = self._run_fit(_write_jsonl(self.tmp / "l_unc.jsonl", rows_unc), cpath, self.tmp / "o_unc.json")
        self.assertEqual(p3.returncode, 1, (p3.stdout, p3.stderr))
        self.assertIsNotNone(o3)
        if o3 is not None:
            self.assertIn("UNCOOLED_CHECKPOINT_FORBIDDEN", o3["codes"])

        # WSD decay_frac < 0.08 -> INVALID_COOLDOWN_FRAC
        rows_lo = _build_rows(contract, csha, arch_rungs=base_rungs, decay_frac=0.04)
        p4, o4 = self._run_fit(_write_jsonl(self.tmp / "l_lo.jsonl", rows_lo), cpath, self.tmp / "o_lo.json")
        self.assertEqual(p4.returncode, 1, (p4.stdout, p4.stderr))
        self.assertIsNotNone(o4)
        if o4 is not None:
            self.assertIn("INVALID_COOLDOWN_FRAC", o4["codes"])

        # WSD decay_frac > 0.25 -> INVALID_COOLDOWN_FRAC
        rows_hi = _build_rows(contract, csha, arch_rungs=base_rungs, decay_frac=0.35)
        p5, o5 = self._run_fit(_write_jsonl(self.tmp / "l_hi.jsonl", rows_hi), cpath, self.tmp / "o_hi.json")
        self.assertEqual(p5.returncode, 1, (p5.stdout, p5.stderr))
        self.assertIsNotNone(o5)
        if o5 is not None:
            self.assertIn("INVALID_COOLDOWN_FRAC", o5["codes"])

        # Positive twin: valid wsd_1_minus_sqrt cooled ladder -> exit 0
        rows_ok = _build_rows(contract, csha, arch_rungs=base_rungs)
        p6, o6 = self._run_fit(_write_jsonl(self.tmp / "l_ok.jsonl", rows_ok), cpath, self.tmp / "o_ok.json")
        self.assertEqual(p6.returncode, 0, (p6.stdout, p6.stderr))
        self.assertIsNotNone(o6)
        if o6 is not None:
            self.assertEqual(o6["verdict"], "PROMOTE")


class TestT04CheckpointCherryPicking(_ScalingScoutBase):
    def test_t04_best_ckpt_cherry_pick_variants_and_positive_twin(self) -> None:
        cpath, csha, contract = _make_locked_repo(self.tmp / "r_ckpt")
        base_rungs = _clean_5pt_arch_rungs()

        # Variant 1: eval_step < cooled_final_step
        rows1 = _build_rows(contract, csha, arch_rungs=base_rungs)
        for r in rows1:
            if r["record_type"] == "RESULT" and r["arch_id"] == "arch_a" and r["rung_id"] == "r5":
                r["eval_step"] = int(r["cooled_final_step"]) - 500
                break
        p1, o1 = self._run_fit(_write_jsonl(self.tmp / "l1.jsonl", rows1), cpath, self.tmp / "o1.json")
        self.assertEqual(p1.returncode, 1, (p1.stdout, p1.stderr))
        self.assertIsNotNone(o1)
        if o1 is not None:
            self.assertIn("BEST_CKPT_CHERRY_PICK_FORBIDDEN", o1["codes"])

        # Variant 2: cooled_final_step != total_steps
        rows2 = _build_rows(contract, csha, arch_rungs=base_rungs)
        for r in rows2:
            if r["record_type"] == "RESULT" and r["arch_id"] == "arch_a" and r["rung_id"] == "r5":
                cstep = int(r["total_steps"]) - 500
                r["cooled_final_step"] = cstep
                r["eval_step"] = cstep
                break
        p2, o2 = self._run_fit(_write_jsonl(self.tmp / "l2.jsonl", rows2), cpath, self.tmp / "o2.json")
        self.assertEqual(p2.returncode, 1, (p2.stdout, p2.stderr))
        self.assertIsNotNone(o2)
        if o2 is not None:
            self.assertIn("BEST_CKPT_CHERRY_PICK_FORBIDDEN", o2["codes"])

        # Variant 3: selection_rule == "min_over_steps"
        rows3 = _build_rows(contract, csha, arch_rungs=base_rungs)
        for r in rows3:
            if r["record_type"] == "RESULT" and r["arch_id"] == "arch_b" and r["rung_id"] == "r3":
                r["selection_rule"] = "min_over_steps"
                break
        p3, o3 = self._run_fit(_write_jsonl(self.tmp / "l3.jsonl", rows3), cpath, self.tmp / "o3.json")
        self.assertEqual(p3.returncode, 1, (p3.stdout, p3.stderr))
        self.assertIsNotNone(o3)
        if o3 is not None:
            self.assertIn("BEST_CKPT_CHERRY_PICK_FORBIDDEN", o3["codes"])

        # Positive twin -> exit 0
        rows_ok = _build_rows(contract, csha, arch_rungs=base_rungs)
        p4, o4 = self._run_fit(_write_jsonl(self.tmp / "l_ok.jsonl", rows_ok), cpath, self.tmp / "o_ok.json")
        self.assertEqual(p4.returncode, 0, (p4.stdout, p4.stderr))
        self.assertIsNotNone(o4)
        if o4 is not None:
            self.assertEqual(o4["verdict"], "PROMOTE")


class TestT05SeedAccountingAndInstability(_ScalingScoutBase):
    def test_t05_missing_duplicate_unregistered_seeds_exit2(self) -> None:
        cpath, csha, contract = _make_locked_repo(self.tmp / "r_seeds")
        base_rows = _build_rows(contract, csha, arch_rungs=_clean_5pt_arch_rungs())

        # Missing RESULT for a planned seed -> exit 2 MISSING_LAUNCHED_SEED
        rows_no_res = [
            r
            for r in base_rows
            if not (r["record_type"] == "RESULT" and r["arch_id"] == "arch_b" and r["rung_id"] == "r4" and r["seed"] == 102)
        ]
        out1 = self.tmp / "o_no_res.json"
        p1, _ = self._run_fit(_write_jsonl(self.tmp / "l_no_res.jsonl", rows_no_res), cpath, out1)
        self.assertEqual(p1.returncode, 2, (p1.stdout, p1.stderr))
        self.assertIn("MISSING_LAUNCHED_SEED:", p1.stderr)
        self.assertFalse(out1.exists())

        # Deleted BOTH LAUNCH and RESULT for a planned seed -> exit 2 MISSING_LAUNCHED_SEED
        rows_no_both = [
            r for r in base_rows if not (r.get("arch_id") == "arch_b" and r.get("rung_id") == "r4" and r.get("seed") == 102)
        ]
        out2 = self.tmp / "o_no_both.json"
        p2, _ = self._run_fit(_write_jsonl(self.tmp / "l_no_both.jsonl", rows_no_both), cpath, out2)
        self.assertEqual(p2.returncode, 2, (p2.stdout, p2.stderr))
        self.assertIn("MISSING_LAUNCHED_SEED:", p2.stderr)
        self.assertFalse(out2.exists())

        # Duplicate record -> exit 2 DUPLICATE_RUN_RECORD
        rows_dup = [*base_rows, dict(base_rows[0])]
        out3 = self.tmp / "o_dup.json"
        p3, _ = self._run_fit(_write_jsonl(self.tmp / "l_dup.jsonl", rows_dup), cpath, out3)
        self.assertEqual(p3.returncode, 2, (p3.stdout, p3.stderr))
        self.assertIn("DUPLICATE_RUN_RECORD:", p3.stderr)
        self.assertFalse(out3.exists())

        # Unregistered LAUNCH seed -> exit 2 UNREGISTERED_LAUNCH_SEED
        ghost_launch = dict(base_rows[0])
        ghost_launch["seed"] = 999
        out4 = self.tmp / "o_unreg_l.json"
        p4, _ = self._run_fit(_write_jsonl(self.tmp / "l_unreg_l.jsonl", [*base_rows, ghost_launch]), cpath, out4)
        self.assertEqual(p4.returncode, 2, (p4.stdout, p4.stderr))
        self.assertIn("UNREGISTERED_LAUNCH_SEED:", p4.stderr)
        self.assertFalse(out4.exists())

        # Unregistered RESULT seed -> exit 2 UNREGISTERED_RESULT_SEED
        ghost_res = dict(base_rows[1])
        ghost_res["seed"] = 999
        out5 = self.tmp / "o_unreg_r.json"
        p5, _ = self._run_fit(_write_jsonl(self.tmp / "l_unreg_r.jsonl", [*base_rows, ghost_res]), cpath, out5)
        self.assertEqual(p5.returncode, 2, (p5.stdout, p5.stderr))
        self.assertIn("UNREGISTERED_RESULT_SEED:", p5.stderr)
        self.assertFalse(out5.exists())

    def test_t05_contract_sha_mismatch_and_scale_instability(self) -> None:
        cpath, csha, contract = _make_locked_repo(self.tmp / "r_instab")
        base_rungs = _clean_5pt_arch_rungs()

        # LAUNCH.contract_sha256 mismatch -> exit 1 CONTRACT_SHA_MISMATCH
        rows_sha = _build_rows(contract, SHA_ALT, arch_rungs=base_rungs)
        p_sha, o_sha = self._run_fit(_write_jsonl(self.tmp / "l_sha.jsonl", rows_sha), cpath, self.tmp / "o_sha.json")
        self.assertEqual(p_sha.returncode, 1, (p_sha.stdout, p_sha.stderr))
        self.assertIsNotNone(o_sha)
        if o_sha is not None:
            self.assertEqual(o_sha["verdict"], "GATE_FAIL")
            self.assertIn("CONTRACT_SHA_MISMATCH", o_sha["codes"])

        # Each unstable status + nonfinite_steps > 0 -> exit 1 SCALE_INSTABILITY_BLOCKED
        for label, status, nf, mval in (
            ("diverged", "diverged", 0, None),
            ("oom", "oom", 0, None),
            ("nan", "nan", 0, None),
            ("nonfinite", "ok", 4, 0.90),
        ):
            rows_bad = _build_rows(contract, csha, arch_rungs=base_rungs)
            for r in rows_bad:
                if r["record_type"] == "RESULT" and r["arch_id"] == "arch_b" and r["rung_id"] == "r5":
                    r["status"] = status
                    r["nonfinite_steps"] = nf
                    r["metric_value"] = mval
                    break
            p_b, o_b = self._run_fit(
                _write_jsonl(self.tmp / f"l_{label}.jsonl", rows_bad),
                cpath,
                self.tmp / f"o_{label}.json",
            )
            self.assertEqual(p_b.returncode, 1, (label, p_b.stdout, p_b.stderr))
            self.assertIsNotNone(o_b)
            if o_b is not None:
                self.assertEqual(o_b["verdict"], "GATE_FAIL")
                self.assertIn("SCALE_INSTABILITY_BLOCKED", o_b["codes"])
                self.assertEqual(o_b["per_arch"]["arch_b"]["verdict"], "SCALE_INSTABILITY_BLOCKED")
                self.assertEqual(o_b["per_arch"]["arch_a"]["verdict"], "INCONCLUSIVE")


class TestT06EvalSplitDenominatorManifest(_ScalingScoutBase):
    def test_t06_split_denominator_manifest_and_positive_twin(self) -> None:
        cpath, csha, contract = _make_locked_repo(self.tmp / "r_eval")
        base_rungs = _clean_5pt_arch_rungs()

        for label, field, bad_val, expected_code in (
            ("split", "eval_split", "val_sub", "INVALID_EVAL_SPLIT"),
            ("denom", "n_eval", 450, "EVAL_DENOMINATOR_MISMATCH"),
            ("manifest", "val_manifest_sha256", SHA_ALT, "VAL_MANIFEST_MISMATCH"),
        ):
            rows = _build_rows(contract, csha, arch_rungs=base_rungs)
            for r in rows:
                if r["record_type"] == "RESULT" and r["arch_id"] == "arch_a" and r["rung_id"] == "r3":
                    r[field] = bad_val
                    break
            proc, out = self._run_fit(
                _write_jsonl(self.tmp / f"l_{label}.jsonl", rows),
                cpath,
                self.tmp / f"o_{label}.json",
            )
            self.assertEqual(proc.returncode, 1, (label, proc.stdout, proc.stderr))
            self.assertIsNotNone(out)
            if out is not None:
                self.assertIn(expected_code, out["codes"])

        rows_ok = _build_rows(contract, csha, arch_rungs=base_rungs)
        p_ok, o_ok = self._run_fit(_write_jsonl(self.tmp / "l_ok.jsonl", rows_ok), cpath, self.tmp / "o_ok.json")
        self.assertEqual(p_ok.returncode, 0, (p_ok.stdout, p_ok.stderr))
        self.assertIsNotNone(o_ok)
        if o_ok is not None:
            self.assertEqual(o_ok["verdict"], "PROMOTE")


class TestT07EvalProtocolAndMetricRules(_ScalingScoutBase):
    def test_t07_protocol_discrete_metric_nonpositive_and_positive_twin(self) -> None:
        cpath, csha, contract = _make_locked_repo(self.tmp / "r_proto")
        base_rungs = _clean_5pt_arch_rungs()

        # Mismatched evaluator_sha256 & eval_protocol_id -> INCOMPARABLE_EVAL_PROTOCOL
        for label, field, bad_val in (
            ("eval_sha", "evaluator_sha256", SHA_ALT),
            ("eval_proto", "eval_protocol_id", "proto_v2"),
        ):
            rows = _build_rows(contract, csha, arch_rungs=base_rungs)
            for r in rows:
                if r["record_type"] == "RESULT" and r["arch_id"] == "arch_b" and r["rung_id"] == "r2":
                    r[field] = bad_val
                    break
            proc, out = self._run_fit(
                _write_jsonl(self.tmp / f"l_{label}.jsonl", rows), cpath, self.tmp / f"o_{label}.json"
            )
            self.assertEqual(proc.returncode, 1, (label, proc.stdout, proc.stderr))
            self.assertIsNotNone(out)
            if out is not None:
                self.assertIn("INCOMPARABLE_EVAL_PROTOCOL", out["codes"])

        # Discrete metric success_at_k -> exit 1 DISCRETE_METRIC_FORBIDDEN
        c_disc, sha_disc, con_disc = _make_locked_repo(
            self.tmp / "r_disc",
            scaling_tournament=_default_tournament(metric_name="success_at_k"),
        )
        rows_disc = _build_rows(con_disc, sha_disc, arch_rungs=base_rungs)
        p_d, o_d = self._run_fit(_write_jsonl(self.tmp / "l_disc.jsonl", rows_disc), c_disc, self.tmp / "o_disc.json")
        self.assertEqual(p_d.returncode, 1, (p_d.stdout, p_d.stderr))
        self.assertIsNotNone(o_d)
        if o_d is not None:
            self.assertIn("DISCRETE_METRIC_FORBIDDEN", o_d["codes"])

        # metric_value <= 0 on status == "ok" -> exit 2 SCHEMA_ERROR
        for label, bad_val in (("zero", 0.0), ("neg", -0.15)):
            rows_np = _build_rows(contract, csha, arch_rungs=base_rungs)
            for r in rows_np:
                if r["record_type"] == "RESULT" and r["arch_id"] == "arch_a" and r["rung_id"] == "r1":
                    r["metric_value"] = bad_val
                    break
            out_np = self.tmp / f"o_{label}.json"
            p_np, _ = self._run_fit(_write_jsonl(self.tmp / f"l_{label}.jsonl", rows_np), cpath, out_np)
            self.assertEqual(p_np.returncode, 2, (label, p_np.stdout, p_np.stderr))
            self.assertIn("SCHEMA_ERROR:", p_np.stderr)
            self.assertFalse(out_np.exists())

        # Positive twin with continuous metric energy_mae -> exit 0
        c_em, sha_em, con_em = _make_locked_repo(
            self.tmp / "r_em",
            scaling_tournament=_default_tournament(metric_name="energy_mae"),
        )
        rows_em = _build_rows(con_em, sha_em, arch_rungs=base_rungs)
        p_em, o_em = self._run_fit(_write_jsonl(self.tmp / "l_em.jsonl", rows_em), c_em, self.tmp / "o_em.json")
        self.assertEqual(p_em.returncode, 0, (p_em.stdout, p_em.stderr))
        self.assertIsNotNone(o_em)
        if o_em is not None:
            self.assertEqual(o_em["verdict"], "PROMOTE")


class TestT08HardwareAndBudgetAccounting(_ScalingScoutBase):
    def test_t08_hardware_budget_eval_subcap_wsd_cost_and_positive_twin(self) -> None:
        st_hw = _default_tournament(
            c_full_gpu_hours=160.0,
            program_budget_gpu_hours=900.0,
            c_target=160.0,
            search_budget_cap_gpu_hours=160.0,
        )
        cpath, csha, contract = _make_locked_repo(self.tmp / "r_hw", scaling_tournament=st_hw)
        base_rungs = _clean_5pt_arch_rungs()

        # Mixed GPU SKU -> HARDWARE_SKU_MISMATCH
        rows_sku = _build_rows(contract, csha, arch_rungs=base_rungs)
        for r in rows_sku:
            if r["record_type"] == "RESULT" and r["arch_id"] == "arch_b" and r["rung_id"] == "r1":
                r["gpu_sku"] = "A100-80GB"
                break
        p_sku, o_sku = self._run_fit(_write_jsonl(self.tmp / "l_sku.jsonl", rows_sku), cpath, self.tmp / "o_sku.json")
        self.assertEqual(p_sku.returncode, 1, (p_sku.stdout, p_sku.stderr))
        self.assertIsNotNone(o_sku)
        if o_sku is not None:
            self.assertIn("HARDWARE_SKU_MISMATCH", o_sku["codes"])

        # Mixed precision -> PRECISION_MISMATCH
        rows_pr = _build_rows(contract, csha, arch_rungs=base_rungs)
        for r in rows_pr:
            if r["record_type"] == "RESULT" and r["arch_id"] == "arch_b" and r["rung_id"] == "r1":
                r["precision"] = "fp32"
                break
        p_pr, o_pr = self._run_fit(_write_jsonl(self.tmp / "l_pr.jsonl", rows_pr), cpath, self.tmp / "o_pr.json")
        self.assertEqual(p_pr.returncode, 1, (p_pr.stdout, p_pr.stderr))
        self.assertIsNotNone(o_pr)
        if o_pr is not None:
            self.assertIn("PRECISION_MISMATCH", o_pr["codes"])

        # Total search spend > cap -> BUDGET_CAP_EXCEEDED
        rows_cap = _build_rows(
            contract,
            csha,
            arch_rungs=base_rungs,
            overhead_rows=[
                {
                    "record_type": "OVERHEAD",
                    "stage": "hpo_coord",
                    "incremental_train_gpu_hours": 50.0,
                    "eval_gpu_hours": 2.0,
                }
            ],
        )
        p_cap, o_cap = self._run_fit(_write_jsonl(self.tmp / "l_cap.jsonl", rows_cap), cpath, self.tmp / "o_cap.json")
        self.assertEqual(p_cap.returncode, 1, (p_cap.stdout, p_cap.stderr))
        self.assertIsNotNone(o_cap)
        if o_cap is not None:
            self.assertIn("BUDGET_CAP_EXCEEDED", o_cap["codes"])

        # Eval > 25% of total (while total = 154.0 <= cap = 160.0) -> EVAL_SUBCAP_EXCEEDED
        rows_ev = _build_rows(
            contract,
            csha,
            arch_rungs=base_rungs,
            eval_gpu_hours=0.1,
            overhead_rows=[
                {
                    "record_type": "OVERHEAD",
                    "stage": "heavy_eval",
                    "incremental_train_gpu_hours": 0.0,
                    "eval_gpu_hours": 40.0,
                }
            ],
        )
        p_ev, o_ev = self._run_fit(_write_jsonl(self.tmp / "l_ev.jsonl", rows_ev), cpath, self.tmp / "o_ev.json")
        self.assertEqual(p_ev.returncode, 1, (p_ev.stdout, p_ev.stderr))
        self.assertIsNotNone(o_ev)
        if o_ev is not None:
            self.assertIn("EVAL_SUBCAP_EXCEEDED", o_ev["codes"])

        # WSD cost under-reported -> WSD_COST_UNDERREPORTED
        rows_wsd = _build_rows(contract, csha, arch_rungs=base_rungs)
        for r in rows_wsd:
            if r["record_type"] == "RESULT" and r["arch_id"] == "arch_a" and r["seed"] == 101:
                r["incremental_train_gpu_hours"] = round(float(r["incremental_train_gpu_hours"]) * 0.5, 6)
        p_wsd, o_wsd = self._run_fit(_write_jsonl(self.tmp / "l_wsd.jsonl", rows_wsd), cpath, self.tmp / "o_wsd.json")
        self.assertEqual(p_wsd.returncode, 1, (p_wsd.stdout, p_wsd.stderr))
        self.assertIsNotNone(o_wsd)
        if o_wsd is not None:
            self.assertIn("WSD_COST_UNDERREPORTED", o_wsd["codes"])

        # Positive twin within caps with small OVERHEAD -> exit 0
        rows_ok = _build_rows(
            contract,
            csha,
            arch_rungs=base_rungs,
            overhead_rows=[
                {
                    "record_type": "OVERHEAD",
                    "stage": "coord_check",
                    "incremental_train_gpu_hours": 2.0,
                    "eval_gpu_hours": 0.5,
                }
            ],
        )
        p_ok, o_ok = self._run_fit(_write_jsonl(self.tmp / "l_ok.jsonl", rows_ok), cpath, self.tmp / "o_ok.json")
        self.assertEqual(p_ok.returncode, 0, (p_ok.stdout, p_ok.stderr))
        self.assertIsNotNone(o_ok)
        if o_ok is not None:
            self.assertEqual(o_ok["verdict"], "PROMOTE")
            self.assertLessEqual(o_ok["budget"]["total_search_gpu_hours"], 160.0)


class TestT09HpoParityAndLrBoundaries(_ScalingScoutBase):
    def test_t09_unequal_hp_trials_and_lr_edge_of_grid(self) -> None:
        cpath, csha, contract = _make_locked_repo(self.tmp / "r_hpo")
        rows = _build_rows(contract, csha, arch_rungs=_clean_5pt_arch_rungs())
        for r in rows:
            if r["record_type"] == "RESULT" and r["arch_id"] == "arch_a" and r["rung_id"] == "r4":
                r["hp_trials"] = 8
                break
        p_hp, o_hp = self._run_fit(_write_jsonl(self.tmp / "l_hp.jsonl", rows), cpath, self.tmp / "o_hp.json")
        self.assertEqual(p_hp.returncode, 1, (p_hp.stdout, p_hp.stderr))
        self.assertIsNotNone(o_hp)
        if o_hp is not None:
            self.assertIn("UNEQUAL_HP_TRIALS", o_hp["codes"])

        # check-coord: best LR on min boundary, max boundary, tied boundary -> LR_EDGE_OF_GRID
        for label, sweep in (
            ("min_edge", [{"lr": 1e-4, "val_loss": 0.40}, {"lr": 3e-4, "val_loss": 0.52}, {"lr": 1e-3, "val_loss": 0.65}]),
            ("max_edge", [{"lr": 1e-4, "val_loss": 0.65}, {"lr": 3e-4, "val_loss": 0.52}, {"lr": 1e-3, "val_loss": 0.40}]),
            ("tied_edge", [{"lr": 1e-4, "val_loss": 0.65}, {"lr": 3e-4, "val_loss": 0.40}, {"lr": 1e-3, "val_loss": 0.40}]),
        ):
            coord = _clean_coord(lr_sweep=sweep)
            cp = _put(self.tmp, f"coord_{label}.json", json.dumps(coord) + "\n")
            pc, oc = self._run_coord(cp, cpath, self.tmp / f"out_{label}.json")
            self.assertEqual(pc.returncode, 1, (label, pc.stdout, pc.stderr))
            self.assertIsNotNone(oc)
            if oc is not None:
                self.assertEqual(oc["verdict"], "COORD_FAIL")
                self.assertIn("LR_EDGE_OF_GRID", oc["codes"])

        # Positive interior LR -> COORD_PASS
        cp_ok = _put(self.tmp, "coord_ok.json", json.dumps(_clean_coord()) + "\n")
        pc_ok, oc_ok = self._run_coord(cp_ok, cpath, self.tmp / "out_ok.json")
        self.assertEqual(pc_ok.returncode, 0, (pc_ok.stdout, pc_ok.stderr))
        self.assertIsNotNone(oc_ok)
        if oc_ok is not None:
            self.assertEqual(oc_ok["verdict"], "COORD_PASS")
            self.assertAlmostEqual(float(oc_ok["best_lr"]), 3e-4, places=12)


class TestT10OverfitSlopeCollapseAndOutlier(_ScalingScoutBase):
    def test_t10_overfit_turnup_slope_collapse_and_middle_outlier(self) -> None:
        cpath, csha, contract = _make_locked_repo(self.tmp / "r_f10")

        # 1. Validation turn-up -> exit 0, INCONCLUSIVE, EPOCH_OVERFIT_REGIME
        rungs_overfit = _clean_5pt_arch_rungs()
        r4_vals = rungs_overfit["arch_a"][3][2]
        rungs_overfit["arch_a"][4] = ("r5", 25.0, [v * 1.12 for v in r4_vals])
        p1, o1 = self._run_fit(
            _write_jsonl(self.tmp / "l_ovf.jsonl", _build_rows(contract, csha, arch_rungs=rungs_overfit)),
            cpath,
            self.tmp / "o_ovf.json",
        )
        self.assertEqual(p1.returncode, 0, (p1.stdout, p1.stderr))
        self.assertIsNotNone(o1)
        if o1 is not None:
            self.assertEqual(o1["verdict"], "INCONCLUSIVE")
            self.assertIn("EPOCH_OVERFIT_REGIME", o1["codes"])
            self.assertNotIn("ELIMINATE", [v["verdict"] for v in o1["per_arch"].values()])

        # 2. Slope collapse (alpha_last / alpha_first ~ 0.07 < 0.25, exact power law so zero outlier) -> KEEP_BOTH
        cs = [c for _, c in DEFAULT_5PT_RUNGS]
        ls_sc = _power_curve(0.80, 1.00, 1.30, cs)
        hi, lo = math.exp(0.002), math.exp(-0.002)
        rungs_sc = _clean_5pt_arch_rungs()
        rungs_sc["arch_b"] = [(rid, c, [v * hi, v * lo]) for (rid, c), v in zip(DEFAULT_5PT_RUNGS, ls_sc, strict=True)]
        p2, o2 = self._run_fit(
            _write_jsonl(self.tmp / "l_sc.jsonl", _build_rows(contract, csha, arch_rungs=rungs_sc)),
            cpath,
            self.tmp / "o_sc.json",
        )
        self.assertEqual(p2.returncode, 0, (p2.stdout, p2.stderr))
        self.assertIsNotNone(o2)
        if o2 is not None:
            self.assertEqual(o2["verdict"], "KEEP_BOTH")
            self.assertIn("REPETITION_SATURATION_WARN", o2["warnings"])
            self.assertNotIn("ELIMINATE", [v["verdict"] for v in o2["per_arch"].values()])

        # 3. +15% middle-rung outlier (still strictly decreasing so no turn-up) -> INCONCLUSIVE + LADDER_OUTLIER_DETECTED
        rungs_out = _clean_5pt_arch_rungs()
        rid3, c3, vals3 = rungs_out["arch_a"][2]
        rungs_out["arch_a"][2] = (rid3, c3, [v * 1.15 for v in vals3])
        p3, o3 = self._run_fit(
            _write_jsonl(self.tmp / "l_out.jsonl", _build_rows(contract, csha, arch_rungs=rungs_out)),
            cpath,
            self.tmp / "o_out.json",
        )
        self.assertEqual(p3.returncode, 0, (p3.stdout, p3.stderr))
        self.assertIsNotNone(o3)
        if o3 is not None:
            self.assertEqual(o3["verdict"], "INCONCLUSIVE")
            self.assertIn("LADDER_OUTLIER_DETECTED", o3["codes"])
            self.assertNotIn("ELIMINATE", [v["verdict"] for v in o3["per_arch"].values()])


class TestT11LloVetoShieldsAndCleanPromote(_ScalingScoutBase):
    def test_t11_coincident_seeds_llo_backtest_veto(self) -> None:
        # 2 coincident seeds (sigma_seed == 0, zero-safe) + smooth non-power-law bend causing LLO veto
        st = _default_tournament(delta_prac=0.005, e_phys=0.05)
        cpath, csha, contract = _make_locked_repo(self.tmp / "r_llo", scaling_tournament=st)
        cs = [c for _, c in DEFAULT_5PT_RUNGS]
        ls_a = [5.0 * (0.20 + 1.00 * (c ** (-0.45))) for c in cs]
        ls_b = [5.0 * (0.44 + 1.00 * (c ** (-0.45))) * math.exp(-0.009 * c) for c in cs]
        arch_rungs = {
            "arch_a": [(rid, c, [v, v]) for (rid, c), v in zip(DEFAULT_5PT_RUNGS, ls_a, strict=True)],
            "arch_b": [(rid, c, [v, v]) for (rid, c), v in zip(DEFAULT_5PT_RUNGS, ls_b, strict=True)],
        }
        rows = _build_rows(contract, csha, arch_rungs=arch_rungs)
        proc, out = self._run_fit(_write_jsonl(self.tmp / "l_llo.jsonl", rows), cpath, self.tmp / "o_llo.json")
        self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
        self.assertIsNotNone(out)
        if out is not None:
            self.assertEqual(out["verdict"], "KEEP_BOTH")
            self.assertIn("LLO_BACKTEST_VETO", out["codes"])
            self.assertNotIn("ELIMINATE", [v["verdict"] for v in out["per_arch"].values()])

    def test_t11_family_diversity_and_pareto_canary_shields_and_clean_promote(self) -> None:
        rids = [r for r, _ in DEFAULT_5PT_RUNGS]
        # 1. FAMILY_DIVERSITY_SHIELD with 2 distinct families
        st_fam = _default_tournament(
            preserve_family_diversity=True,
            min_distinct_families=2,
            seed_plan=_make_seed_plan(
                {"arch_a": ("eq_gnn", rids, [101, 102]), "arch_b": ("transformer", rids, [101, 102])}
            ),
        )
        c_f, sha_f, con_f = _make_locked_repo(self.tmp / "r_fam", scaling_tournament=st_fam)
        rows_f = _build_rows(con_f, sha_f, arch_rungs=_clean_5pt_arch_rungs())
        p_f, o_f = self._run_fit(_write_jsonl(self.tmp / "l_fam.jsonl", rows_f), c_f, self.tmp / "o_fam.json")
        self.assertEqual(p_f.returncode, 0, (p_f.stdout, p_f.stderr))
        self.assertIsNotNone(o_f)
        if o_f is not None:
            self.assertEqual(o_f["verdict"], "KEEP_BOTH")
            self.assertIn("FAMILY_DIVERSITY_SHIELD", o_f["codes"])
            self.assertNotIn("ELIMINATE", [v["verdict"] for v in o_f["per_arch"].values()])

        # Same-family base repo for Pareto throughput, Pareto canary, and clean PROMOTE
        c_same, sha_same, con_same = _make_locked_repo(self.tmp / "r_same")

        # 2a. PARETO_CANARY_SHIELD via throughput >= 1.5x
        rows_tp = _build_rows(
            con_same,
            sha_same,
            arch_rungs=_clean_5pt_arch_rungs(),
            result_extra={
                ("arch_a", "r5"): {"throughput_samples_per_sec": 100.0},
                ("arch_b", "r5"): {"throughput_samples_per_sec": 200.0},
            },
        )
        p_tp, o_tp = self._run_fit(_write_jsonl(self.tmp / "l_tp.jsonl", rows_tp), c_same, self.tmp / "o_tp.json")
        self.assertEqual(p_tp.returncode, 0, (p_tp.stdout, p_tp.stderr))
        self.assertIsNotNone(o_tp)
        if o_tp is not None:
            self.assertEqual(o_tp["verdict"], "KEEP_BOTH")
            self.assertIn("PARETO_CANARY_SHIELD", o_tp["codes"])
            self.assertNotIn("ELIMINATE", [v["verdict"] for v in o_tp["per_arch"].values()])

        # 2b. PARETO_CANARY_SHIELD via canary_pass True vs False
        rows_can = _build_rows(
            con_same,
            sha_same,
            arch_rungs=_clean_5pt_arch_rungs(),
            result_extra={
                ("arch_a", "r5"): {"canary_pass": False},
                ("arch_b", "r5"): {"canary_pass": True},
            },
        )
        p_can, o_can = self._run_fit(_write_jsonl(self.tmp / "l_can.jsonl", rows_can), c_same, self.tmp / "o_can.json")
        self.assertEqual(p_can.returncode, 0, (p_can.stdout, p_can.stderr))
        self.assertIsNotNone(o_can)
        if o_can is not None:
            self.assertEqual(o_can["verdict"], "KEEP_BOTH")
            self.assertIn("PARETO_CANARY_SHIELD", o_can["codes"])
            self.assertNotIn("ELIMINATE", [v["verdict"] for v in o_can["per_arch"].values()])

        # 3. Positive clean 5-pt ladder -> PROMOTE, runner-up ELIMINATE, valid r3_forecast_band
        rows_ok = _build_rows(con_same, sha_same, arch_rungs=_clean_5pt_arch_rungs())
        p_ok, o_ok = self._run_fit(_write_jsonl(self.tmp / "l_ok.jsonl", rows_ok), c_same, self.tmp / "o_ok.json")
        self.assertEqual(p_ok.returncode, 0, (p_ok.stdout, p_ok.stderr))
        self._assert_kv_stdout(p_ok)
        self.assertIsNotNone(o_ok)
        if o_ok is not None:
            self.assertEqual(o_ok["schema"], "scaling_verdict_v1")
            self.assertEqual(o_ok["verdict"], "PROMOTE")
            self.assertEqual(o_ok["leader"], "arch_a")
            self.assertEqual(o_ok["per_arch"]["arch_a"]["verdict"], "PROMOTE")
            self.assertEqual(o_ok["per_arch"]["arch_b"]["verdict"], "ELIMINATE")
            band = o_ok["r3_forecast_band"]
            self.assertIsNotNone(band)
            if isinstance(band, dict):
                self.assertEqual(band["arch_id"], "arch_a")
                self.assertAlmostEqual(float(band["c_target"]), 150.0, places=6)
                self.assertGreaterEqual(float(band["lo"]), 0.05)
                self.assertLessEqual(float(band["lo"]), float(band["point"]))
                self.assertLessEqual(float(band["point"]), float(band["hi"]))
                self.assertAlmostEqual(float(band["simultaneous_alpha"]), 0.025, places=6)


class TestT12CoordChecks(_ScalingScoutBase):
    def test_t12_irrep_blowup_width_drift_missing_irrep_and_clean_pass(self) -> None:
        cpath, _, _ = _make_locked_repo(self.tmp / "r_coord")

        # 1. Flat scalar RMS (1.1x <= 1.35x) hiding l=2 irrep spread (>2.0x)
        coord_irrep = _clean_coord(
            width_checks=[
                {"width": 64, "layers": {"block0": 1.00}},
                {"width": 128, "layers": {"block0": 1.05}},
                {"width": 256, "layers": {"block0": 1.10}},
            ],
            irrep_checks=[
                {"width": 64, "layers": {"block0": {"l0": 1.00, "l1": 1.10, "l2": 3.20}}},
                {"width": 128, "layers": {"block0": {"l0": 1.02, "l1": 1.12, "l2": 3.40}}},
            ],
        )
        p1, o1 = self._run_coord(
            _put(self.tmp, "c_irrep.json", json.dumps(coord_irrep) + "\n"), cpath, self.tmp / "o_irrep.json"
        )
        self.assertEqual(p1.returncode, 1, (p1.stdout, p1.stderr))
        self.assertIsNotNone(o1)
        if o1 is not None:
            self.assertEqual(o1["verdict"], "COORD_FAIL")
            self.assertIn("IRREP_BLOCK_STEP_DIVERGENCE", o1["codes"])
            self.assertLessEqual(float(o1["max_width_spread"]), 1.35)
            self.assertGreater(float(o1["max_irrep_spread"]), 2.0)

        # 2. Width spread > 1.35x -> WIDTH_COORD_DRIFT
        coord_w = _clean_coord(
            width_checks=[
                {"width": 64, "layers": {"block0": 1.00}},
                {"width": 128, "layers": {"block0": 1.35}},
                {"width": 256, "layers": {"block0": 1.85}},
            ]
        )
        p2, o2 = self._run_coord(
            _put(self.tmp, "c_width.json", json.dumps(coord_w) + "\n"), cpath, self.tmp / "o_width.json"
        )
        self.assertEqual(p2.returncode, 1, (p2.stdout, p2.stderr))
        self.assertIsNotNone(o2)
        if o2 is not None:
            self.assertEqual(o2["verdict"], "COORD_FAIL")
            self.assertIn("WIDTH_COORD_DRIFT", o2["codes"])
            self.assertGreater(float(o2["max_width_spread"]), 1.35)

        # 3. Missing irrep_checks when symmetry_group == "E3" and arch_uses_equivariant_irreps == True -> exit 2
        coord_miss = _clean_coord(arch_uses_equivariant_irreps=True, include_irrep=False)
        out3 = self.tmp / "o_miss.json"
        p3, _ = self._run_coord(_put(self.tmp, "c_miss.json", json.dumps(coord_miss) + "\n"), cpath, out3)
        self.assertEqual(p3.returncode, 2, (p3.stdout, p3.stderr))
        self.assertIn("MISSING_IRREP_CHECKS:", p3.stderr)
        self.assertFalse(out3.exists())

        # 4. Clean flat width + irrep + interior LR -> exit 0 COORD_PASS
        p4, o4 = self._run_coord(
            _put(self.tmp, "c_ok.json", json.dumps(_clean_coord()) + "\n"), cpath, self.tmp / "o_ok.json"
        )
        self.assertEqual(p4.returncode, 0, (p4.stdout, p4.stderr))
        self.assertIsNotNone(o4)
        if o4 is not None:
            self.assertEqual(o4["schema"], "scaling_coord_verdict_v1")
            self.assertEqual(o4["verdict"], "COORD_PASS")
            self.assertEqual(o4["codes"], [])
            self.assertLessEqual(float(o4["max_width_spread"]), 1.35)
            self.assertLessEqual(float(o4["max_irrep_spread"]), 2.0)


class TestT13AnalyticalAndBootstrapStress(_ScalingScoutBase):
    def test_t13_noiseless_recovery_and_near_floor_saturation(self) -> None:
        mod = self._load_module()
        cs = [1.0, 2.0, 5.0, 12.0, 25.0]
        e_true, a_true, alpha_true = 0.12, 1.50, 0.45
        ls = _power_curve(e_true, a_true, alpha_true, cs)
        params = mod.fit_power_law_huber(cs, ls, e_phys=0.0, delta=0.005, two_param=False)
        for key, target in (("E", e_true), ("A", a_true), ("alpha", alpha_true)):
            rel_err = abs(float(params[key]) - target) / target
            self.assertLessEqual(rel_err, 1e-8, f"{key} rel_err={rel_err}")
        c_target = 150.0
        true_pred = e_true + a_true * (c_target ** (-alpha_true))
        pred = float(mod.predict_power_law(params, c_target))
        self.assertLessEqual(abs(pred - true_pred) / true_pred, 1e-8)

        # NEAR_FLOOR_SATURATION on E = (0.97 / 0.03) * A * C_max^(-alpha)
        a_nf, alpha_nf = 1.0, 0.50
        e_nf = (0.97 / 0.03) * a_nf * (25.0 ** (-alpha_nf))
        ls_nf = _power_curve(e_nf, a_nf, alpha_nf, cs)
        params_nf = mod.fit_power_law_huber(cs, ls_nf, e_phys=0.0, delta=0.001, two_param=False)
        self.assertLessEqual(abs(float(params_nf["E"]) - e_nf) / e_nf, 1e-4)
        self.assertGreater(float(params_nf["E"]) / min(ls_nf), 0.96)

        schemas = json.loads(SCHEMAS_PATH.read_text(encoding="utf-8"))
        st = _default_tournament(e_phys=0.0)
        contract = _make_v2_contract(scaling_tournament=st)
        hi, lo = math.exp(0.0005), math.exp(-0.0005)
        arch_rungs = {
            "arch_a": [(rid, c, [v * hi, v * lo]) for (rid, c), v in zip(DEFAULT_5PT_RUNGS, ls_nf, strict=True)],
            "arch_b": [(rid, c, [v * 1.25 * hi, v * 1.25 * lo]) for (rid, c), v in zip(DEFAULT_5PT_RUNGS, ls_nf, strict=True)],
        }
        rows = _build_rows(contract, SHA_ALT, arch_rungs=arch_rungs)
        ec, verdict = mod.evaluate_ladder(contract, SHA_ALT, rows, schemas, seed=42, n_boot=1000)
        self.assertEqual(ec, 0)
        self.assertIn("NEAR_FLOOR_SATURATION", verdict["warnings"])

    def test_t13_bootstrap_draw_floor_fallback_no_crash(self) -> None:
        mod = self._load_module()
        schemas = json.loads(SCHEMAS_PATH.read_text(encoding="utf-8"))
        cs = [c for _, c in DEFAULT_5PT_RUNGS]
        ls_a = _power_curve(0.48, 0.50, 0.60, cs)
        ls_b = _power_curve(0.75, 0.60, 0.45, cs)
        # e_phys = 0.90 * min(ls_a) with moderate seed variance so L* draws cross below e_phys
        e_phys = round(0.90 * min(ls_a), 6)
        hi, lo = math.exp(0.08), math.exp(-0.08)
        st = _default_tournament(e_phys=e_phys)
        contract = _make_v2_contract(scaling_tournament=st)
        arch_rungs = {
            "arch_a": [(rid, c, [v * hi, v * lo]) for (rid, c), v in zip(DEFAULT_5PT_RUNGS, ls_a, strict=True)],
            "arch_b": [(rid, c, [v * hi, v * lo]) for (rid, c), v in zip(DEFAULT_5PT_RUNGS, ls_b, strict=True)],
        }
        rows = _build_rows(contract, SHA_ALT, arch_rungs=arch_rungs)
        ec, verdict = mod.evaluate_ladder(contract, SHA_ALT, rows, schemas, seed=42, n_boot=1000)
        self.assertEqual(ec, 0)
        band = verdict["r3_forecast_band"]
        self.assertIsNotNone(band)
        if isinstance(band, dict):
            self.assertGreaterEqual(float(band["lo"]), e_phys)
            self.assertTrue(math.isfinite(float(band["hi"])))

        # Also exercise 4-pt ci_union_4pt (2p + 3p bootstrap draws crossing e_phys)
        r4 = [("r1", 5.0), ("r2", 15.0), ("r3", 40.0), ("r4", 100.0)]
        rids4 = [r for r, _ in r4]
        cs4 = [c for _, c in r4]
        la4 = _power_curve(0.48, 0.50, 0.55, cs4)
        lb4 = _power_curve(0.75, 0.60, 0.45, cs4)
        e_phys4 = round(0.90 * min(la4), 6)
        st4 = _default_tournament(
            fit_policy="ci_union_4pt",
            compute_axis="epochs",
            c_target=250.0,
            e_phys=e_phys4,
            seed_plan=_make_seed_plan(
                {"arch_a": ("eq_gnn", rids4, [101, 102]), "arch_b": ("eq_gnn", rids4, [101, 102])}
            ),
        )
        con4 = _make_v2_contract(scaling_tournament=st4)
        ar4 = {
            "arch_a": [(rid, c, [v * hi, v * lo]) for (rid, c), v in zip(r4, la4, strict=True)],
            "arch_b": [(rid, c, [v * hi, v * lo]) for (rid, c), v in zip(r4, lb4, strict=True)],
        }
        rows4 = _build_rows(con4, SHA_ALT, arch_rungs=ar4, inc_train_non_gpu_hours=3.0)
        ec4, v4 = mod.evaluate_ladder(con4, SHA_ALT, rows4, schemas, seed=42, n_boot=1000)
        self.assertEqual(ec4, 0)
        self.assertIsNotNone(v4["r3_forecast_band"])

    def test_t13_determinism_and_bad_cli_seed_or_nboot(self) -> None:
        cpath, csha, contract = _make_locked_repo(self.tmp / "r_det")
        lpath = _write_jsonl(self.tmp / "l_det.jsonl", _build_rows(contract, csha, arch_rungs=_clean_5pt_arch_rungs()))
        out1 = self.tmp / "det1.json"
        out2 = self.tmp / "det2.json"
        p1, _ = self._run_fit(lpath, cpath, out1, seed=42, n_boot=1000)
        p2, _ = self._run_fit(lpath, cpath, out2, seed=42, n_boot=1000)
        self.assertEqual(p1.returncode, 0, (p1.stdout, p1.stderr))
        self.assertEqual(p2.returncode, 0, (p2.stdout, p2.stderr))
        self.assertEqual(out1.read_bytes(), out2.read_bytes(), "Determinism violation on --seed 42")

        # Bad --seed 7 and --n-boot 500 -> exit 2 SCHEMA_ERROR
        out_s = self.tmp / "bad_seed.json"
        ps, _ = self._run_fit(lpath, cpath, out_s, seed=7, n_boot=1000)
        self.assertEqual(ps.returncode, 2, (ps.stdout, ps.stderr))
        self.assertIn("SCHEMA_ERROR:", ps.stderr)
        self.assertFalse(out_s.exists())

        out_b = self.tmp / "bad_boot.json"
        pb, _ = self._run_fit(lpath, cpath, out_b, seed=42, n_boot=500)
        self.assertEqual(pb.returncode, 2, (pb.stdout, pb.stderr))
        self.assertIn("SCHEMA_ERROR:", pb.stderr)
        self.assertFalse(out_b.exists())

    def test_t13_monte_carlo_r3_forecast_band_coverage(self) -> None:
        mod = self._load_module()
        schemas = json.loads(SCHEMAS_PATH.read_text(encoding="utf-8"))
        cs = [c for _, c in DEFAULT_5PT_RUNGS]
        c_target = 100.0
        true_a = _power_curve(0.20, 1.00, 0.45, cs)
        true_b = _power_curve(0.55, 1.10, 0.35, cs)
        true_target_a = 0.20 + 1.00 * (c_target ** (-0.45))

        st = _default_tournament(
            c_full_gpu_hours=100.0,
            program_budget_gpu_hours=500.0,
            c_target=c_target,
            search_budget_cap_gpu_hours=100.0,
            compute_axis="epochs",
        )
        contract = _make_v2_contract(scaling_tournament=st)
        covered = 0
        trials = 20
        for trial in range(trials):
            rng = random.Random(1000 + trial)
            arch_rungs = {
                "arch_a": [
                    (
                        rid,
                        c,
                        [
                            math.exp(math.log(v) + rng.gauss(0.0, 0.015)),
                            math.exp(math.log(v) + rng.gauss(0.0, 0.015)),
                        ],
                    )
                    for (rid, c), v in zip(DEFAULT_5PT_RUNGS, true_a, strict=True)
                ],
                "arch_b": [
                    (
                        rid,
                        c,
                        [
                            math.exp(math.log(v) + rng.gauss(0.0, 0.015)),
                            math.exp(math.log(v) + rng.gauss(0.0, 0.015)),
                        ],
                    )
                    for (rid, c), v in zip(DEFAULT_5PT_RUNGS, true_b, strict=True)
                ],
            }
            rows = _build_rows(contract, SHA_ALT, arch_rungs=arch_rungs, inc_train_non_gpu_hours=2.0)
            ec, verdict = mod.evaluate_ladder(contract, SHA_ALT, rows, schemas, seed=42, n_boot=1000)
            self.assertEqual(ec, 0, f"trial={trial} failed with verdict={verdict}")
            band = verdict["r3_forecast_band"]
            self.assertIsNotNone(band)
            if isinstance(band, dict) and float(band["lo"]) <= true_target_a <= float(band["hi"]):
                covered += 1
        self.assertGreaterEqual(covered, 16, f"Coverage {covered}/{trials} below 80% floor")


class TestT14LocksHygieneAndSeams(_ScalingScoutBase):
    def test_t14_locked_contract_bypasses_and_strict_json(self) -> None:
        # 1. Contract outside git root -> exit 2 CONTRACT_UNLOCKED_OR_DRIFTED
        out_git = _put(self.tmp, "nogit/contract.json", json.dumps(_make_v2_contract(), indent=2) + "\n")
        csha_ng = _lf_sha256(out_git)
        l_ng = _write_jsonl(
            self.tmp / "l_ng.jsonl",
            _build_rows(_make_v2_contract(), csha_ng, arch_rungs=_clean_5pt_arch_rungs()),
        )
        o_ng = self.tmp / "o_ng.json"
        p_ng, _ = self._run_fit(l_ng, out_git, o_ng)
        self.assertEqual(p_ng.returncode, 2, (p_ng.stdout, p_ng.stderr))
        self.assertIn("CONTRACT_UNLOCKED_OR_DRIFTED:", p_ng.stderr)
        self.assertFalse(o_ng.exists())

        # 2. locked: false -> exit 2 CONTRACT_UNLOCKED_OR_DRIFTED
        c_ul, sha_ul, con_ul = _make_locked_repo(self.tmp / "r_ul", contract_overrides={"locked": False})
        l_ul = _write_jsonl(self.tmp / "l_ul.jsonl", _build_rows(con_ul, sha_ul, arch_rungs=_clean_5pt_arch_rungs()))
        o_ul = self.tmp / "o_ul.json"
        p_ul, _ = self._run_fit(l_ul, c_ul, o_ul)
        self.assertEqual(p_ul.returncode, 2, (p_ul.stdout, p_ul.stderr))
        self.assertIn("CONTRACT_UNLOCKED_OR_DRIFTED:", p_ul.stderr)
        self.assertFalse(o_ul.exists())

        # 3. Drifted vs baseline/* tag -> exit 2 CONTRACT_UNLOCKED_OR_DRIFTED
        c_dr, sha_dr, con_dr = _make_locked_repo(self.tmp / "r_dr")
        l_dr = _write_jsonl(self.tmp / "l_dr.jsonl", _build_rows(con_dr, sha_dr, arch_rungs=_clean_5pt_arch_rungs()))
        drifted = dict(con_dr)
        drifted["claim_id"] = "CLM-DRIFT"
        c_dr.write_text(json.dumps(drifted, indent=2) + "\n", encoding="utf-8", newline="\n")
        o_dr = self.tmp / "o_dr.json"
        p_dr, _ = self._run_fit(l_dr, c_dr, o_dr)
        self.assertEqual(p_dr.returncode, 2, (p_dr.stdout, p_dr.stderr))
        self.assertIn("CONTRACT_UNLOCKED_OR_DRIFTED:", p_dr.stderr)
        self.assertFalse(o_dr.exists())

        # 4. scaling_tournament: null -> exit 2 in fit-ladder, exit 0 in check-coord
        c_null, _, _ = _make_locked_repo(self.tmp / "r_null", scaling_tournament=None, use_default_tournament=False)
        o_nf = self.tmp / "o_nf.json"
        p_nf, _ = self._run_fit(l_ng, c_null, o_nf)
        self.assertEqual(p_nf.returncode, 2, (p_nf.stdout, p_nf.stderr))
        self.assertIn("SCHEMA_ERROR:", p_nf.stderr)
        self.assertFalse(o_nf.exists())

        cp_ok = _put(self.tmp, "c_null_ok.json", json.dumps(_clean_coord()) + "\n")
        p_nc, o_nc = self._run_coord(cp_ok, c_null, self.tmp / "o_nc.json")
        self.assertEqual(p_nc.returncode, 0, (p_nc.stdout, p_nc.stderr))
        self.assertIsNotNone(o_nc)
        if o_nc is not None:
            self.assertEqual(o_nc["verdict"], "COORD_PASS")

        # 5. JSON 1e999 overflow and bool-as-number -> exit 2 SCHEMA_ERROR
        c_ok, sha_ok, con_ok = _make_locked_repo(self.tmp / "r_json")
        rows_ok = _build_rows(con_ok, sha_ok, arch_rungs=_clean_5pt_arch_rungs())

        raw_lines = [json.dumps(r) for r in rows_ok]
        self.assertIn('"eval_gpu_hours": 0.4', raw_lines[1])
        raw_lines[1] = raw_lines[1].replace('"eval_gpu_hours": 0.4', '"eval_gpu_hours": 1e999')
        l_inf = _put(self.tmp, "l_inf.jsonl", "\n".join(raw_lines) + "\n")
        o_inf = self.tmp / "o_inf.json"
        p_inf, _ = self._run_fit(l_inf, c_ok, o_inf)
        self.assertEqual(p_inf.returncode, 2, (p_inf.stdout, p_inf.stderr))
        self.assertIn("SCHEMA_ERROR:", p_inf.stderr)
        self.assertFalse(o_inf.exists())

        rows_bool = _build_rows(con_ok, sha_ok, arch_rungs=_clean_5pt_arch_rungs())
        rows_bool[1]["hp_trials"] = True
        o_bool = self.tmp / "o_bool.json"
        p_bool, _ = self._run_fit(_write_jsonl(self.tmp / "l_bool.jsonl", rows_bool), c_ok, o_bool)
        self.assertEqual(p_bool.returncode, 2, (p_bool.stdout, p_bool.stderr))
        self.assertIn("SCHEMA_ERROR:", p_bool.stderr)
        self.assertFalse(o_bool.exists())

    def test_t14_repo_seams_docs_caps_and_lint_anti_cheat(self) -> None:
        # 1. SCALING_SCHEMAS_V1.json strict check
        sc_raw = SCHEMAS_PATH.read_bytes()
        self.assertFalse(sc_raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", sc_raw)
        sc_txt = sc_raw.decode("utf-8")
        self.assertIsNone(CJK_RE.search(sc_txt))
        schemas = json.loads(sc_txt)
        self.assertEqual(schemas["schema_version"], "scaling_schemas_v1")
        self.assertEqual(schemas["spec_release"], "v3.3.6")
        self.assertEqual(len(schemas["contract_scaling_tournament_required_keys"]), 19)
        self.assertEqual(len(schemas["contract_scaling_tournament_optional_keys"]), 4)

        # 2. contract.template.json has "scaling_tournament": null right after "declared_stage_switches"
        tpl_raw = CONTRACT_TEMPLATE.read_bytes()
        self.assertFalse(tpl_raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", tpl_raw)
        tpl_txt = tpl_raw.decode("utf-8")
        tpl = json.loads(tpl_txt)
        self.assertIn("scaling_tournament", tpl)
        self.assertIsNone(tpl["scaling_tournament"])
        keys = list(tpl.keys())
        self.assertEqual(keys.index("scaling_tournament"), keys.index("declared_stage_switches") + 1)

        # 3. SKILL.md
        self.assertTrue(SKILL_MD.is_file(), f"Missing {SKILL_MD}")
        sk_raw = SKILL_MD.read_bytes()
        self.assertFalse(sk_raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", sk_raw)
        sk = sk_raw.decode("utf-8")
        self.assertIsNone(CJK_RE.search(sk))
        self.assertLessEqual(len(sk), 3000)
        self.assertIn("disable-model-invocation: true", sk)

        # 4. TOURNAMENT_PLAYBOOK.md
        self.assertTrue(PLAYBOOK_MD.is_file(), f"Missing {PLAYBOOK_MD}")
        pb_raw = PLAYBOOK_MD.read_bytes()
        self.assertFalse(pb_raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", pb_raw)
        pb = pb_raw.decode("utf-8")
        self.assertIsNone(CJK_RE.search(pb))
        self.assertLessEqual(len(pb.splitlines()), 160)
        self.assertIn("--mode compare-forks", pb)

        # 5. ml-chem.md ## 3. citations + 6-row R3 table preserved
        ml_raw = ML_CHEM.read_bytes()
        self.assertFalse(ml_raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", ml_raw)
        ml = ml_raw.decode("utf-8")
        self.assertIsNone(CJK_RE.search(ml))
        sec3 = ml.split("## 3. Training Pre-Flight & Mid-Flight Incident Audit", 1)[1]
        for token in ("scaling-scout", "check_scaling_ladder.py", "SCALING_SCHEMAS_V1.json", "scaling_verdict.json"):
            self.assertIn(token, sec3, f"ml-chem.md ## 3. missing {token!r}")
        r3_sec = ml.split("### R3 ", 1)[1].split("### R4 ", 1)[0]
        header = (
            "| Spec Item | Master Plan / Phase Contract Requirement | Production Source (file:line) | "
            "Measured Runtime Value | Parity Verdict |"
        )
        _, table = r3_sec.split(header, 1)
        rows = [ln for ln in table.splitlines() if ln.startswith("|")][1:]
        self.assertEqual(len(rows), 6)

        # 6. check_eval_integrity.py --mode lint-anti-cheat exits 0
        self.assertTrue(LADDER_SCRIPT.is_file(), f"Missing {LADDER_SCRIPT}")
        lint_proc = subprocess.run(
            [
                sys.executable,
                "-B",
                "-O",
                str(EVAL_INTEGRITY_SCRIPT),
                "--mode",
                "lint-anti-cheat",
                "--target",
                str(SS_DIR / "scripts"),
                "--target",
                str(SKILL_MD),
                "--target",
                str(PLAYBOOK_MD),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(lint_proc.returncode, 0, (lint_proc.stdout, lint_proc.stderr))


if __name__ == "__main__":
    unittest.main(verbosity=2)
