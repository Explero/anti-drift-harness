#!/usr/bin/env python3
"""Flight Guard v2 fork comparator, spike triage, and raw-signal pathology zoo (stdlib only)."""

from __future__ import annotations

import argparse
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
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = Path(__file__).resolve().parents[4]
_TH_PATH = _SCRIPT_DIR / "check_training_health.py"
_EI_PATH = _SCRIPT_DIR / "check_eval_integrity.py"

_TH_SPEC = importlib.util.spec_from_file_location("_fg_th_fork", _TH_PATH)
if _TH_SPEC is None or _TH_SPEC.loader is None:
    raise RuntimeError("cannot load sibling check_training_health.py")
_TH = importlib.util.module_from_spec(_TH_SPEC)
_TH_SPEC.loader.exec_module(_TH)

_atomic_write_json = _TH._atomic_write_json
_is_finite_num = _TH._is_finite_num
_load_locked_contract = _TH._load_locked_contract
_load_schemas_v2 = _TH._load_schemas_v2
_load_strict_json = _TH._load_strict_json
_load_strict_jsonl = _TH._load_strict_jsonl
_read_regular_bytes = _TH._read_regular_bytes
_req_str = _TH._req_str
_validate_pi_ceilings = _TH._validate_pi_ceilings
RUN_ID_RE = _TH.RUN_ID_RE


def _paired_bootstrap_ci(deltas: list[float], *, seed: int, n_boot: int) -> tuple[float, float]:
    n = len(deltas)
    rng = random.Random(seed)
    means: list[float] = []
    for _ in range(n_boot):
        total = 0.0
        for _ in range(n):
            total += deltas[rng.randrange(n)]
        means.append(total / n)
    means.sort()
    lo_idx = (25 * n_boot) // 1000
    hi_idx = -(-975 * n_boot // 1000) - 1
    return means[lo_idx], means[hi_idx]


def _resolve_root(run_id: str, parent_map: dict[str, str]) -> str:
    cur = run_id
    seen: set[str] = set()
    while cur in parent_map:
        if cur in seen:
            raise ValueError(f"cycle detected in ledger lineage at '{cur}'")
        seen.add(cur)
        cur = parent_map[cur]
    return cur


def _lineage_stats(rows: list[dict[str, object]], target_parent: str) -> tuple[float, int]:
    parent_map: dict[str, str] = {}
    for row in rows:
        if row.get("event_type") == "PROBE_RESULT":
            rid = row.get("run_id")
            pid = row.get("parent_run_id")
            if isinstance(rid, str) and isinstance(pid, str):
                parent_map[rid] = pid
    target_root = _resolve_root(target_parent, parent_map)
    fracs: list[float] = []
    rollback_count = 0
    for row in rows:
        if row.get("event_type") != "PROBE_RESULT":
            continue
        rid = row.get("run_id")
        if not isinstance(rid, str):
            continue
        if _resolve_root(rid, parent_map) != target_root:
            continue
        cf = row.get("compute_frac")
        if not _is_finite_num(cf) or not (0.0 < float(cf) <= 1.0):
            raise ValueError(f"invalid compute_frac on PROBE_RESULT '{rid}'")
        fracs.append(float(cf))
        if row.get("probe_type") == "SPIKE_TRIAGE" and row.get("verdict") == "STATE_BATCH_RESONANCE_SKIP":
            rollback_count += 1
    return math.fsum(fracs), rollback_count


def _is_decayed(entry: dict[str, object], min_steps: int, ratio_max: float) -> bool:
    lr_eval = entry.get("lr_at_eval")
    peak_lr = entry.get("peak_lr")
    decay_steps = entry.get("decay_steps")
    if not _is_finite_num(lr_eval) or not _is_finite_num(peak_lr) or float(peak_lr) <= 0.0:
        raise ValueError("fork entry requires finite lr_at_eval and peak_lr > 0")
    if type(decay_steps) is not int or decay_steps < 0:
        raise ValueError("fork entry requires int decay_steps >= 0")
    return (float(lr_eval) / float(peak_lr) <= ratio_max) and (decay_steps >= min_steps)


def _check_kill_op(observed: float, op: str, threshold: float) -> bool:
    if op == "<":
        return observed < threshold
    if op == "<=":
        return observed <= threshold
    if op == ">":
        return observed > threshold
    if op == ">=":
        return observed >= threshold
    raise ValueError(f"unsupported kill operator '{op}'")


def _emit_report(run_id: str, verdict: str, rc: int, out_json: str | None) -> int:
    if out_json:
        try:
            _atomic_write_json(Path(out_json), {"run_id": run_id, "verdict": verdict, "exit_code": rc})
        except (OSError, ValueError) as exc:
            print(f"SCHEMA_ERROR: {exc}", file=sys.stderr)
            return 2
    print(f"VERDICT={verdict} EXIT={rc} run_id={run_id}")
    return rc


def _run_compare_forks(args: argparse.Namespace) -> int:
    if not all((args.probe_json, args.contract, args.ledger)):
        print("SCHEMA_ERROR: --probe-json, --contract, --ledger are required", file=sys.stderr)
        return 2
    try:
        schemas = _load_schemas_v2()
        fspec = schemas["fork_probe_v1"]
        fixed_seed = int(fspec["fixed_seed"])  # type: ignore[index]
        min_n_boot = int(fspec["min_n_boot"])  # type: ignore[index]
        if re.fullmatch(r"[0-9]+", str(args.seed)) is None or int(args.seed) != fixed_seed:
            raise ValueError(f"--seed must equal {fixed_seed}")
        if re.fullmatch(r"[0-9]+", str(args.n_boot)) is None or int(args.n_boot) < min_n_boot:
            raise ValueError(f"--n-boot must be int >= {min_n_boot}")
        seed = int(args.seed)
        n_boot = int(args.n_boot)

        contract = _load_locked_contract(Path(args.contract))
        fork_budget, _ = _validate_pi_ceilings(contract, schemas)
        ledger_rows = _load_strict_jsonl(Path(args.ledger))
        probe = _load_strict_json(Path(args.probe_json))
        if probe.get("schema") != "fork_probe_v1":
            raise ValueError("probe schema must equal 'fork_probe_v1'")
        run_id = _req_str(probe, "run_id", RUN_ID_RE)
        parent_run_id = _req_str(probe, "parent_run_id", RUN_ID_RE)
        mode = probe.get("mode")
        if mode not in {"wsd", "ablation"}:
            raise ValueError("probe mode must be 'wsd' or 'ablation'")
        budget_used, _ = _lineage_stats(ledger_rows, parent_run_id)
        sched = contract["decay_probe_schedule"]
        if not isinstance(sched, dict) or type(sched.get("min_steps")) is not int or int(sched["min_steps"]) < 0:
            raise ValueError("contract.decay_probe_schedule.min_steps must be int >= 0")
        min_steps = int(sched["min_steps"])
        max_ratio_ceiling = float(fspec["decayed_lr_ratio_max"])  # type: ignore[index]
        raw_rm = sched.get("lr_ratio_max", fspec["decayed_lr_ratio_max"])  # type: ignore[index]
        if not _is_finite_num(raw_rm) or not (0.0 < float(raw_rm) <= max_ratio_ceiling):
            raise ValueError(
                f"contract.decay_probe_schedule.lr_ratio_max must be finite in (0.0, {max_ratio_ceiling}]"
            )
        ratio_max = float(raw_rm)
        kill_criteria = contract.get("kill_criteria", [])
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"SCHEMA_ERROR: {exc}", file=sys.stderr)
        return 2

    if budget_used > fork_budget + 1e-9:
        return _emit_report(run_id, "FORK_BUDGET_EXCEEDED", 1, args.out_json)

    try:
        if mode == "wsd":
            aa_std = probe.get("aa_noise_std")
            if not _is_finite_num(aa_std) or float(aa_std) < 0.0:
                raise ValueError("wsd probe requires aa_noise_std >= 0")
            forks = probe.get("forks")
            if not isinstance(forks, list) or len(forks) < 2:
                raise ValueError("wsd probe requires >= 2 forks")
            for f in forks:
                if not isinstance(f, dict) or not _is_finite_num(f.get("val_loss")):
                    raise ValueError("each fork requires numeric val_loss")
                if not _is_decayed(f, min_steps, ratio_max):
                    return _emit_report(run_id, "ANNEALING_ILLUSION_FORBIDDEN", 1, args.out_json)
            if isinstance(kill_criteria, list):
                for f in forks:
                    step = f.get("step")
                    vloss = float(f["val_loss"])
                    for kc in kill_criteria:
                        if (
                            isinstance(kc, dict)
                            and kc.get("metric") == "val_loss"
                            and type(step) is int
                            and type(kc.get("at_step")) is int
                            and step >= int(kc["at_step"])
                            and _check_kill_op(vloss, str(kc["op"]), float(kc["threshold"]))
                        ):
                            return _emit_report(run_id, "R4_KILL_ESCALATION", 1, args.out_json)
            band = float(fspec["wsd_noise_band_sigma"]) * float(aa_std)  # type: ignore[index]
            vals = [float(f["val_loss"]) for f in forks]
            flat_pairs = 0
            for idx in range(len(vals) - 1, 0, -1):
                if abs(vals[idx] - vals[idx - 1]) <= band:
                    flat_pairs += 1
                else:
                    break
            min_flat = int(fspec["wsd_min_flat_points"])  # type: ignore[index]
            verdict = "TRUE_PLATEAU_INTERVENE" if flat_pairs >= min_flat else "RIVER_VALLEY_WAIT"
            return _emit_report(run_id, verdict, 0, args.out_json)

        metric_name = probe.get("metric_name")
        directions = schemas["claim_gate_v1"]["metric_directions"]  # type: ignore[index]
        if not isinstance(metric_name, str) or metric_name not in directions:
            raise ValueError(f"unknown metric_name '{metric_name}'")
        sign = 1.0 if directions[metric_name] == "higher_is_better" else -1.0
        base_arm = probe.get("baseline")
        cand_arm = probe.get("candidate")
        if not isinstance(base_arm, dict) or not isinstance(cand_arm, dict):
            raise TypeError("ablation probe requires baseline and candidate objects")
        if not _is_decayed(base_arm, min_steps, ratio_max) or not _is_decayed(cand_arm, min_steps, ratio_max):
            return _emit_report(run_id, "ANNEALING_ILLUSION_FORBIDDEN", 1, args.out_json)
        b_scores = base_arm.get("scores")
        c_scores = cand_arm.get("scores")
        if (
            not isinstance(b_scores, list)
            or not isinstance(c_scores, list)
            or len(b_scores) != len(c_scores)
            or len(b_scores) == 0
            or not all(_is_finite_num(x) for x in b_scores)
            or not all(_is_finite_num(x) for x in c_scores)
        ):
            raise ValueError("ablation baseline/candidate scores must be equal non-empty finite float lists")
        deltas = [sign * (float(c) - float(b)) for b, c in zip(b_scores, c_scores)]
        lo, hi = _paired_bootstrap_ci(deltas, seed=seed, n_boot=n_boot)
        if lo > 0.0:
            verdict = "FORK_WIN"
        elif hi < 0.0:
            verdict = "FORK_NO_GAIN"
        else:
            verdict = "ABLATION_INCONCLUSIVE"
        return _emit_report(run_id, verdict, 0, args.out_json)
    except (ValueError, TypeError, KeyError) as exc:
        print(f"SCHEMA_ERROR: {exc}", file=sys.stderr)
        return 2


def _run_spike_triage(args: argparse.Namespace) -> int:
    if not all((args.triage_json, args.contract, args.ledger)):
        print("SCHEMA_ERROR: --triage-json, --contract, --ledger are required", file=sys.stderr)
        return 2
    try:
        schemas = _load_schemas_v2()
        contract = _load_locked_contract(Path(args.contract))
        _, rollback_quota = _validate_pi_ceilings(contract, schemas)
        ledger_rows = _load_strict_jsonl(Path(args.ledger))
        triage = _load_strict_json(Path(args.triage_json))
        if triage.get("schema") != "spike_triage_v1":
            raise ValueError("triage schema must equal 'spike_triage_v1'")
        run_id = _req_str(triage, "run_id", RUN_ID_RE)
        parent_run_id = _req_str(triage, "parent_run_id", RUN_ID_RE)
        flags: dict[str, bool] = {}
        for key in (
            "hardware_sdc",
            "transient_recovered",
            "rollback_clears",
            "reproduces_same_data",
            "reproduces_diff_data",
        ):
            val = triage.get(key)
            if type(val) is not bool:
                raise ValueError(f"spike triage field '{key}' must be bool")
            flags[key] = val
        _, rollback_count = _lineage_stats(ledger_rows, parent_run_id)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"SCHEMA_ERROR: {exc}", file=sys.stderr)
        return 2

    if flags["hardware_sdc"]:
        return _emit_report(run_id, "HARDWARE_SDC_QUARANTINE", 1, args.out_json)
    if flags["transient_recovered"]:
        return _emit_report(run_id, "TRANSIENT_LOG", 0, args.out_json)
    if flags["rollback_clears"]:
        if rollback_count < rollback_quota:
            return _emit_report(run_id, "STATE_BATCH_RESONANCE_SKIP", 0, args.out_json)
        return _emit_report(run_id, "ROLLBACK_QUOTA_ESCALATED", 1, args.out_json)
    if flags["reproduces_same_data"]:
        return _emit_report(run_id, "DATA_CORRUPTION_R2", 1, args.out_json)
    if flags["reproduces_diff_data"]:
        return _emit_report(run_id, "OPTIMIZER_INSTABILITY_SCOUT", 1, args.out_json)
    return _emit_report(run_id, "AMBIGUOUS_ESCALATE", 1, args.out_json)


def _init_zoo_repo(root: Path, overrides: dict[str, object]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "zoo",
        "GIT_AUTHOR_EMAIL": "zoo@localhost",
        "GIT_COMMITTER_NAME": "zoo",
        "GIT_COMMITTER_EMAIL": "zoo@localhost",
    }
    subprocess.run(["git", "init", "-b", "main"], cwd=root, env=env, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "zoo"], cwd=root, env=env, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "zoo@localhost"], cwd=root, env=env, check=True, capture_output=True)
    subprocess.run(["git", "config", "commit.gpgsign", "false"], cwd=root, env=env, check=True, capture_output=True)
    contract: dict[str, object] = {
        "claim_id": "CLM-ZOO",
        "core_e2e_goal": "Pathology zoo verification.",
        "domain_redlines": ["No silent fallbacks"],
        "anchor_type": "local_baseline",
        "locked": True,
        "smoke_import_pkg": "app",
        "core_paths": ["src/"],
        "frozen_paths": ["contract.json"],
        "smoke_cmd": "python -B -O -m unittest",
        "split_level": "scaffold",
        "symmetry_group": "E3",
        "chiral_target": False,
        "telemetry_profile": "mlip",
        "test_manifest_sha256": "c" * 64,
        "decay_probe_schedule": {"min_steps": 200, "lr_ratio_max": 0.1},
        "declared_slices": ["hard_slice"],
        "trivial_baselines": ["mean_floor"],
        "kill_criteria": [{"metric": "val_loss", "op": ">", "threshold": 5.0, "at_step": 1000}],
        "declared_stage_switches": [],
        "domain_pack_order": ["mlip", "flow_ts", "gnn", "llm"],
        "spike_policy": {"rollback_quota": 2, "skip_window_batches": 200},
        "fork_budget_pct": 0.1,
    }
    contract.update(overrides)
    cpath = root / "contract.json"
    cpath.write_text(json.dumps(contract, indent=2) + "\n", encoding="utf-8", newline="\n")
    subprocess.run(["git", "add", "contract.json"], cwd=root, env=env, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=root, env=env, check=True, capture_output=True)
    subprocess.run(["git", "tag", "-a", "baseline/zoo/v0", "-m", "v0"], cwd=root, env=env, check=True, capture_output=True)
    return cpath


def _run_py(script: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-O", str(script), *argv],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def _run_pathology_zoo(args: argparse.Namespace) -> int:
    try:
        schemas = _load_schemas_v2()
        zoo = schemas["pathology_zoo"]
        min_prec = float(args.min_precision)
        if not math.isfinite(min_prec) or not (0.0 < min_prec <= 1.0):
            raise ValueError("--min-precision must be in (0, 1]")
        tpath = Path(args.telemetry_path) if args.telemetry_path else (_REPO_ROOT / "templates" / "flight-guard" / "flight_telemetry.py")
        _read_regular_bytes(tpath)
        tspec = importlib.util.spec_from_file_location("_fg_zoo_telemetry", tpath)
        if tspec is None or tspec.loader is None:
            raise ValueError(f"cannot import telemetry adapter: {tpath}")
        tmod = importlib.util.module_from_spec(tspec)
        tspec.loader.exec_module(tmod)
    except (OSError, ValueError, TypeError, ImportError) as exc:
        print(f"SCHEMA_ERROR: {exc}", file=sys.stderr)
        return 2

    rng_seed = int(zoo["rng_seed"])  # type: ignore[index]
    tp = fp = tn = fn = critical_missed = 0
    results: list[dict[str, object]] = []

    with tempfile.TemporaryDirectory() as td:
        root = Path(td).resolve()
        for sc in zoo["scenarios"]:  # type: ignore[index]
            sid = str(sc["id"])
            kind = str(sc["kind"])
            critical = bool(sc["critical"])
            checker = str(sc["checker"])
            exp_exit = int(sc["expected_exit"])
            exp_code = str(sc["expected_code"])
            raw = dict(sc["raw_signals"])
            sdir = root / sid
            sdir.mkdir(parents=True, exist_ok=True)
            overrides: dict[str, object] = {}
            if "telemetry_profile" in raw:
                overrides["telemetry_profile"] = raw["telemetry_profile"]
                if raw["telemetry_profile"] in {"gnn", "llm"}:
                    overrides["symmetry_group"] = "none"
            if "contract_split_level" in raw:
                overrides["split_level"] = raw["contract_split_level"]
            if "declared_stage_switches" in raw:
                overrides["declared_stage_switches"] = raw["declared_stage_switches"]
            if "domain_pack_order" in raw:
                overrides["domain_pack_order"] = raw["domain_pack_order"]
            if "decay_probe_schedule" in raw:
                overrides["decay_probe_schedule"] = raw["decay_probe_schedule"]
            if "fork_budget_pct" in raw:
                overrides["fork_budget_pct"] = raw["fork_budget_pct"]

            if checker == "early-check":
                cpath = _init_zoo_repo(sdir / "repo", overrides)
                payload = tmod.build_early_crystal_ball(raw)
                pf = sdir / "cb.json"
                pf.write_text(json.dumps(payload), encoding="utf-8", newline="\n")
                r = _run_py(_TH_PATH, "--mode", "early-check", "--crystal-ball", str(pf), "--contract", str(cpath))
            elif checker == "preflight":
                cpath = _init_zoo_repo(sdir / "repo", overrides)
                probes = tmod.build_preflight_probes(raw)
                hp = tmod.build_training_health_v2(raw)
                pf = sdir / "probes.json"
                hf = sdir / "health.json"
                pf.write_text(json.dumps(probes), encoding="utf-8", newline="\n")
                hf.write_text(json.dumps(hp), encoding="utf-8", newline="\n")
                r = _run_py(
                    _TH_PATH, "--mode", "preflight", "--health", str(hf),
                    "--preflight-probes-json", str(pf), "--contract", str(cpath),
                    "--out-baseline", str(sdir / "baseline.json"),
                )
            elif checker == "split-gate":
                cpath = _init_zoo_repo(sdir / "repo", overrides)
                tr, va, te = sdir / "tr.json", sdir / "va.json", sdir / "te.json"
                tr.write_text(json.dumps(raw["train"]), encoding="utf-8", newline="\n")
                va.write_text(json.dumps(raw["val"]), encoding="utf-8", newline="\n")
                te.write_text(json.dumps(raw["test"]), encoding="utf-8", newline="\n")
                r = _run_py(
                    _EI_PATH, "--mode", "split-gate", "--train", str(tr), "--val", str(va),
                    "--test", str(te), "--split-level", str(raw["split_level"]), "--contract", str(cpath),
                )
            elif checker == "monitor":
                cpath = _init_zoo_repo(sdir / "repo", overrides)
                hp = tmod.build_training_health_v2(raw)
                hf = sdir / "health.json"
                bf = sdir / "baseline.json"
                hf.write_text(json.dumps(hp), encoding="utf-8", newline="\n")
                bf.write_text(
                    json.dumps(
                        {
                            "schema": "preflight_baseline_v1",
                            "run_id": hp["run_id"],
                            "recipe_sha256": hp["recipe_sha256"],
                            "baseline_step_ms_p50": hp["step_ms_p50"],
                            "output_dir": hp["output_dir"],
                            "health_schema": "training_health_v2",
                            "probes_sha256": hashlib.sha256(b"zoo").hexdigest(),
                        }
                    ),
                    encoding="utf-8",
                    newline="\n",
                )
                r = _run_py(_TH_PATH, "--mode", "monitor", "--health", str(hf), "--baseline", str(bf), "--contract", str(cpath))
            elif checker == "compare-forks":
                cpath = _init_zoo_repo(sdir / "repo", overrides)
                pp = sdir / "probe.json"
                lp = sdir / "ledger.jsonl"
                pp.write_text(json.dumps(raw["probe_payload"]), encoding="utf-8", newline="\n")
                lp.write_text(
                    json.dumps(
                        {
                            "event_type": "RUN_START",
                            "run_id": str(raw["probe_payload"]["parent_run_id"]),
                            "classification": "CONFIRMATORY",
                            "recipe_sha256": "a" * 64,
                            "what": "s",
                            "reason": "r",
                            "timing": "t",
                            "spine_invariant_impact": "NONE",
                            "preflight_evidence": "b.json",
                        }
                    )
                    + "\n",
                    encoding="utf-8",
                    newline="\n",
                )
                r = _run_py(
                    Path(__file__).resolve(), "--mode", "compare-forks",
                    "--probe-json", str(pp), "--contract", str(cpath), "--ledger", str(lp),
                )
            elif checker == "spike-triage":
                cpath = _init_zoo_repo(sdir / "repo", overrides)
                tp_file = sdir / "triage.json"
                lp = sdir / "ledger.jsonl"
                tp_file.write_text(json.dumps(raw["triage_payload"]), encoding="utf-8", newline="\n")
                lp.write_text(
                    json.dumps(
                        {
                            "event_type": "RUN_START",
                            "run_id": str(raw["triage_payload"]["parent_run_id"]),
                            "classification": "CONFIRMATORY",
                            "recipe_sha256": "a" * 64,
                            "what": "s",
                            "reason": "r",
                            "timing": "t",
                            "spine_invariant_impact": "NONE",
                            "preflight_evidence": "b.json",
                        }
                    )
                    + "\n",
                    encoding="utf-8",
                    newline="\n",
                )
                r = _run_py(
                    Path(__file__).resolve(), "--mode", "spike-triage",
                    "--triage-json", str(tp_file), "--contract", str(cpath), "--ledger", str(lp),
                )
            elif checker == "lint-anti-cheat":
                src_file = sdir / str(raw["filename"])
                src_file.write_text(str(raw["source_text"]), encoding="utf-8", newline="\n")
                r = _run_py(_EI_PATH, "--mode", "lint-anti-cheat", "--target", str(src_file))
            else:
                print(f"SCHEMA_ERROR: unknown zoo checker '{checker}'", file=sys.stderr)
                return 2

            combined = r.stdout + "\n" + r.stderr
            matched = (r.returncode == exp_exit) and (exp_code in combined)
            if kind == "fault":
                if matched:
                    tp += 1
                else:
                    fn += 1
                    if critical:
                        critical_missed += 1
            else:
                if matched:
                    tn += 1
                else:
                    fp += 1
            results.append(
                {
                    "id": sid,
                    "kind": kind,
                    "matched": matched,
                    "actual_exit": r.returncode,
                    "expected_exit": exp_exit,
                    "expected_code": exp_code,
                }
            )

    precision = (tp / (tp + fp)) if (tp + fp) > 0 else 0.0
    recall = (tp / (tp + fn)) if (tp + fn) > 0 else 0.0
    report = {
        "rng_seed": rng_seed,
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "critical_missed": critical_missed,
        "precision": precision,
        "recall": recall,
        "scenarios": results,
    }
    if args.out_json:
        try:
            _atomic_write_json(Path(args.out_json), report)
        except (OSError, ValueError) as exc:
            print(f"SCHEMA_ERROR: {exc}", file=sys.stderr)
            return 2
    print(
        f"ZOO_SUMMARY rng_seed={rng_seed} tp={tp} fp={fp} tn={tn} fn={fn} "
        f"critical_missed={critical_missed} precision={precision:.4f} recall={recall:.4f}"
    )
    if (tp + fp) == 0 or precision < min_prec or critical_missed > 0 or fp > 0 or fn > 0:
        for res in results:
            if not res["matched"]:
                print(f"ZOO_MISS {res['id']} got={res['actual_exit']} exp={res['expected_exit']} code={res['expected_code']}")
        return 1
    return 0


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=["compare-forks", "spike-triage", "pathology-zoo"],
        required=True,
    )
    parser.add_argument("--probe-json", default=None)
    parser.add_argument("--triage-json", default=None)
    parser.add_argument("--contract", default=None)
    parser.add_argument("--ledger", default=None)
    parser.add_argument("--seed", default="42")
    parser.add_argument("--n-boot", default="2000")
    parser.add_argument("--out-json", default=None)
    parser.add_argument("--telemetry-path", default=None)
    parser.add_argument("--min-precision", default="0.95")
    args = parser.parse_args()
    if args.mode == "compare-forks":
        return _run_compare_forks(args)
    if args.mode == "spike-triage":
        return _run_spike_triage(args)
    return _run_pathology_zoo(args)


if __name__ == "__main__":
    raise SystemExit(main())
