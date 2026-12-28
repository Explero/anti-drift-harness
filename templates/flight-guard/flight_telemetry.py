#!/usr/bin/env python3
"""Stdlib-only Flight Guard v2 telemetry adapter with lazy optional torch import."""

from __future__ import annotations

import hashlib
import importlib
import json
import math
import statistics
from typing import Any


def _is_na(val: object) -> bool:
    return isinstance(val, dict) and val.get("applicable") is False


def _fin(val: object) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val))


def _lazy_torch() -> Any:
    try:
        return importlib.import_module("torch")
    except (ImportError, ModuleNotFoundError):
        return None


def _to_floats(vals: object) -> list[float]:
    if hasattr(vals, "detach"):
        vals = vals.detach().cpu().float().tolist()
    if not isinstance(vals, (list, tuple)):
        raise TypeError("expected sequence of numeric values")
    out: list[float] = []
    for item in vals:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise TypeError("expected numeric element")
        out.append(float(item))
    return out


def compute_mad_zscore(value: float, history: list[float] | tuple[float, ...]) -> float:
    """Compute robust MAD z-score: (x - med) / max(1.4826 * MAD, 1e-12)."""
    if not history:
        return 0.0
    hist = _to_floats(history)
    if not all(math.isfinite(v) for v in hist) or not math.isfinite(float(value)):
        return math.inf
    med = float(statistics.median(hist))
    mad = float(statistics.median(abs(v - med) for v in hist))
    return (float(value) - med) / max(1.4826 * mad, 1e-12)


def compute_gns_ratio(
    g_small_norm_sq: float,
    g_big_norm_sq: float,
    b_small: float,
    b_big: float,
    b_current: float,
) -> float:
    """Compute McCandlish B_simple GNS ratio B_noise / B_current."""
    bs, bb, bc = float(b_small), float(b_big), float(b_current)
    gs, gb = float(g_small_norm_sq), float(g_big_norm_sq)
    if bs <= 0.0 or bb <= 0.0 or bc <= 0.0 or math.isclose(bs, bb):
        raise ValueError("invalid batch sizes for GNS computation")
    s_est = (gs - gb) / ((1.0 / bs) - (1.0 / bb))
    g_sq = (bb * gb - bs * gs) / (bb - bs)
    return (max(s_est, 0.0) / max(g_sq, 1e-12)) / max(bc, 1e-12)


def compute_code_cache_key(files: dict[str, bytes], manifest_sha256: str, config: dict[str, Any]) -> str:
    """Compute content-addressed cache key binding code, manifest, and config."""
    lines = [f"{rel}\0{hashlib.sha256(files[rel]).hexdigest()}" for rel in sorted(files.keys())]
    canon_cfg = json.dumps(config, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    lines.extend((f"manifest\0{manifest_sha256}", f"config\0{canon_cfg}"))
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def probe_bf16_wd_underflow(
    weights: list[float] | tuple[float, ...],
    lr: float,
    weight_decay: float,
    weight_dtype: str,
) -> bool:
    """Return True if decoupled weight decay rounds to zero in bfloat16."""
    if str(weight_dtype).casefold() not in {"bfloat16", "bf16"}:
        return False
    step = float(lr) * float(weight_decay)
    if step <= 0.0:
        return False
    # bfloat16 has 7 explicit mantissa bits; half-ULP relative spacing is 2^-8.
    half_rel_ulp = 2.0 ** -8
    return any(abs(w) > 0.0 and (step * abs(w)) < (half_rel_ulp * abs(w)) for w in _to_floats(weights))


def probe_varlen_ga_float32(
    microbatch_grads: list[list[float]] | tuple[tuple[float, ...], ...],
    fullbatch_grad: list[float] | tuple[float, ...],
    weights: list[float] | None = None,
) -> tuple[float, float]:
    """Compare weighted float32 accumulated gradient vs full-batch reference."""
    if not microbatch_grads:
        raise ValueError("microbatch_grads must be non-empty")
    mgrads = [_to_floats(g) for g in microbatch_grads]
    fgrad = _to_floats(fullbatch_grad)
    dim = len(fgrad)
    if dim == 0 or any(len(g) != dim for g in mgrads):
        raise ValueError("gradient dimension mismatch")
    if weights is None:
        w = [1.0 / len(mgrads)] * len(mgrads)
    else:
        tw = float(sum(weights))
        if tw <= 0.0:
            raise ValueError("weights must sum to > 0")
        w = [float(x) / tw for x in weights]
    acc = [sum(wi * g[j] for wi, g in zip(w, mgrads)) for j in range(dim)]
    norm_a = math.sqrt(sum(a * a for a in acc))
    norm_b = math.sqrt(sum(b * b for b in fgrad))
    if norm_a == 0.0 and norm_b == 0.0:
        return 1.0, 0.0
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0, 1.0
    cos_sim = sum(a * b for a, b in zip(acc, fgrad)) / (norm_a * norm_b)
    rel_l2 = math.sqrt(sum((a - b) ** 2 for a, b in zip(acc, fgrad))) / norm_b
    return cos_sim, rel_l2


def _first_na(*vals: object) -> Any:
    return next((v for v in vals if _is_na(v)), None)


def build_early_crystal_ball(raw: dict[str, Any]) -> dict[str, Any]:
    """Build early_crystal_ball_v1 payload from raw step 0-100 signals."""
    s0, s0_exp = raw.get("step0_loss"), raw.get("expected_step0_loss")
    cb1 = _first_na(s0) or bool(_fin(s0) and _fin(s0_exp) and float(s0_exp) != 0.0 and abs(float(s0) - float(s0_exp)) / abs(float(s0_exp)) <= 0.25)
    norms = raw.get("layer_grad_norms")
    cb2 = _first_na(norms) or bool((nl := _to_floats(norms)) and all(math.isfinite(x) and x > 0.0 for x in nl))
    ov_s, ov_e = raw.get("overfit_loss_start"), raw.get("overfit_loss_end")
    cb3 = _first_na(ov_s, ov_e) or bool(_fin(ov_s) and _fin(ov_e) and float(ov_s) > 0.0 and (float(ov_e) / float(ov_s)) <= 0.05)
    u_n, w_n = raw.get("update_norm"), raw.get("weight_norm")
    cb4 = _first_na(u_n, w_n) or bool(_fin(u_n) and _fin(w_n) and 1e-5 <= (float(u_n) / max(float(w_n), 1e-12)) <= 0.1)
    g_m, g_s = raw.get("grad_mean_norm"), raw.get("grad_std_norm")
    cb5 = _first_na(g_m, g_s) or bool(_fin(g_m) and _fin(g_s) and (float(g_m) / max(float(g_s), 1e-12)) >= 0.05)
    act_rms, wt_rms, dead = raw.get("activation_rms"), raw.get("weight_rms"), raw.get("dead_neuron_frac")
    cb6 = _first_na(act_rms) or bool(_fin(act_rms) and 0.05 <= float(act_rms) <= 50.0)
    cb7 = _first_na(wt_rms) or bool(_fin(wt_rms) and 0.001 <= float(wt_rms) <= 20.0)
    cb8 = _first_na(dead) or bool(_fin(dead) and float(dead) <= 0.5)
    sched, appl = raw.get("scheduled_lrs"), raw.get("applied_lrs")
    if (na := _first_na(sched, appl)) is not None:
        cb9: Any = na
    else:
        sl, al = _to_floats(sched), _to_floats(appl)
        cb9 = bool(sl and len(sl) == len(al) and all(math.isclose(a, b, rel_tol=1e-4, abs_tol=1e-12) for a, b in zip(sl, al)))
    f100 = raw.get("first_100_losses")
    cb10 = _first_na(f100) or bool(isinstance(f100, list) and f100 and all(_fin(v) for v in f100))
    td, vd = raw.get("train_loss_delta"), raw.get("val_loss_delta")
    cb11 = _first_na(td, vd) or bool(_fin(td) and _fin(vd) and not (float(td) < 0.0 and float(vd) > 0.0))
    vc, am, astd = raw.get("val_loss_curr"), raw.get("aa_baseline_mean"), raw.get("aa_noise_std")
    cb12 = _first_na(vc, am, astd) or bool(_fin(vc) and _fin(am) and _fin(astd) and float(vc) <= float(am) + 2.0 * max(float(astd), 0.0))
    return {
        "schema": "early_crystal_ball_v1",
        "run_id": str(raw["run_id"]),
        "cb1_step0_loss_ok": cb1,
        "cb2_grad_flow_ok": cb2,
        "cb3_overfit_batch_ok": cb3,
        "cb4_update_weight_ratio_ok": cb4,
        "cb5_grad_snr_ok": cb5,
        "cb6_activation_norm_ok": cb6,
        "cb7_weight_norm_ok": cb7,
        "cb8_dead_neuron_frac_ok": cb8,
        "cb9_lr_schedule_applied_ok": cb9,
        "cb10_finite_first_100_ok": cb10,
        "cb11_val_tracks_train_ok": cb11,
        "cb12_inside_aa_band": cb12,
    }


def build_preflight_probes(raw: dict[str, Any]) -> dict[str, Any]:
    """Build preflight_probes_v2 payload from raw A1-A4 telemetry signals."""
    if "microbatch_grads" in raw and "fullbatch_grad" in raw and not _is_na(raw.get("microbatch_grads")):
        cos_sim, rel_l2 = probe_varlen_ga_float32(raw["microbatch_grads"], raw["fullbatch_grad"])
    else:
        cos_sim, rel_l2 = raw.get("varlen_ga_cos"), raw.get("varlen_ga_rel_l2")
    if "weights" in raw and "weight_dtype" in raw and not _is_na(raw.get("weights")):
        bf16_uf = probe_bf16_wd_underflow(raw["weights"], float(raw["lr"]), float(raw["weight_decay"]), str(raw["weight_dtype"]))
    else:
        bf16_uf = raw.get("bf16_wd_underflow")
    return {
        "schema": "preflight_probes_v2",
        "run_id": str(raw["run_id"]),
        "recipe_sha256": str(raw.get("recipe_sha256", "a" * 64)),
        "a1_split_disjointness": {"split_level": raw["split_level"], "overlap_count": raw["overlap_count"]},
        "a2_data_conservation": {
            "n_in": raw["n_in"], "n_out": raw["n_out"], "drop_counts": raw["drop_counts"],
            "chem_invariants_preserved": raw["chem_invariants_preserved"],
            "provenance_non_null": raw["provenance_non_null"],
            "cache_key_code_hash_verified": raw["cache_key_code_hash_verified"],
            "norm_stats_train_only": raw["norm_stats_train_only"],
        },
        "a3_physics_symmetry": {
            "equivariance_err": raw["equivariance_err"], "equivariance_tol": raw["equivariance_tol"],
            "parity_matches_contract": raw["parity_matches_contract"],
            "conservative_force_err": raw["conservative_force_err"], "conservative_tol": raw["conservative_tol"],
            "smooth_cutoff_ok": raw["smooth_cutoff_ok"],
            "max_neighbors_truncations": raw["max_neighbors_truncations"],
            "zero_com_prior": raw["zero_com_prior"],
        },
        "a4_training_mechanics": {
            "ga_probe_dtype": raw["ga_probe_dtype"], "varlen_ga_cos": cos_sim, "varlen_ga_rel_l2": rel_l2,
            "bf16_wd_underflow": bf16_uf, "grad_scaler_fp16_match": raw["grad_scaler_fp16_match"],
            "epoch_shuffle_ok": raw["epoch_shuffle_ok"], "eval_hygiene_ok": raw["eval_hygiene_ok"],
            "ema_opt_steps_match": raw["ema_opt_steps_match"], "param_group_audit_ok": raw["param_group_audit_ok"],
            "fp32_shadow_rel_err": raw["fp32_shadow_rel_err"], "fp32_shadow_tol": raw["fp32_shadow_tol"],
            "energy_fp32_reduction_ok": raw["energy_fp32_reduction_ok"],
        },
    }


def build_training_health_v2(raw: dict[str, Any]) -> dict[str, Any]:
    """Build training_health_v2 payload from raw monitor dynamics signals."""
    grad_hist = raw.get("grad_norm_history", [])
    grad_curr = float(raw.get("grad_norm_curr", 1.0))
    grad_spike = compute_mad_zscore(grad_curr, grad_hist) if grad_hist else float(raw.get("grad_spike_score_1k", 0.0))
    gs = raw.get("gns_samples")
    gns_val = (
        compute_gns_ratio(gs["g_small_norm_sq"], gs["g_big_norm_sq"], gs["b_small"], gs["b_big"], gs["b_current"])
        if isinstance(gs, dict)
        else float(raw.get("gns_b_noise_over_b_curr", 0.9))
    )
    return {
        "schema": "training_health_v2",
        "run_id": str(raw["run_id"]),
        "recipe_sha256": str(raw.get("recipe_sha256", "a" * 64)),
        "output_dir": str(raw.get("output_dir", "/data/exp/run")),
        "step": int(raw.get("step", 0)),
        "step_ms_p50": float(raw.get("step_ms_p50", 100.0)),
        "data_wait_frac": float(raw.get("data_wait_frac", 0.1)),
        "goodput_frac": float(raw.get("goodput_frac", 0.9)),
        "loss_curr": raw.get("loss_curr", 1.0),
        "loss_median": float(raw.get("loss_median", 1.0)),
        "loss_mad": float(raw.get("loss_mad", 0.1)),
        "nonfinite_steps_total": int(raw.get("nonfinite_steps_total", 0)),
        "nonfinite_consec_steps": int(raw.get("nonfinite_consec_steps", 0)),
        "spike_persist_steps": int(raw.get("spike_persist_steps", 0)),
        "spike_count_1k": int(raw.get("spike_count_1k", 0)),
        "grad_norm_curr": grad_curr,
        "grad_norm_p95": float(raw.get("grad_norm_p95", 1.5)),
        "grad_spike_consec_steps": int(raw.get("grad_spike_consec_steps", 0)),
        "scaler_scale": raw.get("scaler_scale", 1024.0),
        "scratch_free_gb": float(raw.get("scratch_free_gb", 200.0)),
        "est_ckpt_gb": float(raw.get("est_ckpt_gb", 10.0)),
        "ckpt_age_sec": float(raw.get("ckpt_age_sec", 60.0)),
        "ckpt_interval_sec": float(raw.get("ckpt_interval_sec", 300.0)),
        "resume_count": int(raw.get("resume_count", 0)),
        "dynamics": {
            "val_loss_history": list(raw.get("val_loss_history", [])),
            "aa_noise_std": float(raw.get("aa_noise_std", 0.02)),
            "grad_norm_trend_ratio_1k": float(raw.get("grad_norm_trend_ratio_1k", 1.0)),
            "grad_clip_hit_rate_1k": float(raw.get("grad_clip_hit_rate_1k", 0.0)),
            "grad_spike_score_1k": grad_spike,
            "ema_raw_rel_gap": float(raw.get("ema_raw_rel_gap", 0.0)),
            "gns_b_noise_over_b_curr": gns_val,
            "logit_abs_max": float(raw.get("logit_abs_max", 0.0)),
        },
        "domain_metrics": dict(raw.get("domain_metrics", {})),
    }
