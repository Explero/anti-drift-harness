---
name: flight-guard
description: "Run pre-flight readiness gates and mid-flight training health triage (training_health_v1, 3-tier taxonomy, recovery ladder). Use ONLY for /flight-guard."
disable-model-invocation: true
---

# `/flight-guard` — Training Pre-Flight & Mid-Flight Incident Protocol

Governs **observability, readiness, provenance, boundaries, and recovery eligibility** — never model-specific PyTorch math (QK-Norm, Z-loss, LR, `beta2` stay in model code or `EXPLORATORY` scouts).

## 1. Four Pre-Flight Gates (`--mode preflight`)
Run `skills/gemini/flight-guard/scripts/check_training_health.py --mode preflight --health <h.json> --out-baseline <b.json> [--resume-parity-json <p.json>]`:
1. **Storage**: Non-ephemeral `output_dir` (blocks `/tmp`, `/var/tmp`, `/dev/shm`, `/scratch`, Windows Temp, env roots) and `scratch_free_gb >= max(min_scratch_gb, 3 * est_ckpt_gb)`.
2. **Throughput**: `data_wait_frac <= max_data_wait` (`0.30`) and `step_ms_p50 > 0`.
3. **Numeric**: Finite `loss_curr`, zero non-finite steps, `scaler_scale is None or scaler_scale > 1.0`.
4. **Parity** (`--resume-parity-json`): Equal batch IDs, `lr_abs_err <= 1e-12`, `loss_rel_err`/`grad_norm_rel_err <= parity_tol`, matching optional `run_id`/`recipe_sha256`.

Exits `0` (atomic `preflight_baseline_v1`), `1` (gate fail, no write), `2` (schema/link/CLI error, no write).

## 2. Mid-Flight Monitor (`--mode monitor`)
Run `--mode monitor --health <h.json> --baseline <b.json> [--max-resumes 3]`:
- **30 `HARD_ABORT_OR_INVALIDATED`**: `RECIPE_DRIFT_ON_RESUME`, `MAX_RESUMES_EXCEEDED`, `NONFINITE_LOSS_ABORT`, `SEVERE_SPIKE_ABORT`, `SCALER_COLLAPSE_ABORT`, `STALE_HEARTBEAT_ABORT`.
- **20 `TRIAGE_REQUIRED`**: `LOSS_SPIKE_TRIAGE` (`persist >= 20` or `spike_count_1k >= 3`), `GRAD_EXPLOSION_TRIAGE`, `SLOWDOWN_TRIAGE`, `DISK_HEADROOM_TRIAGE`.
- **10 `WARN_WATCH`** (KILL FORBIDDEN): `TRANSIENT_SPIKE_WARN` (`persist < 20`), `SLOWDOWN_WARN`.
- **0 `HEALTHY`**.

## 3. Intervention Taxonomy & `<10`-Min Ladder
- **Class I `INFRA_EQUIVALENT`**: Unchanged recipe (`/tmp`->NVMe/ZFS, `--exclude`, DataLoader, async ckpt); `RESUME_SAME_ARM` allowed sans `plan_version` bump.
- **Class II `NUMERIC_STABILITY`**: Proven-equivalent fix (`equiv_evidence`, `<= 1` `PATCH_WITH_EQUIV_CHECK`/run on `CONFIRMATORY`). `RESUME_SAME_ARM` forbidden.
- **Class III `SCIENTIFIC_CHANGE`**: `ABORT_AND_REFORK` only (`invalidates_receipt`). Examples: `beta2=0.95`, ZClip, QK-Norm, Z-loss, LR/arch changes.

**Anti-Panic / Anti-Boiling-Frog / Anti-Polling**: Never kill on `exit 10`; never ignore `>1.5x` slowdown or `data_wait_frac > 0.30`; never `sleep`-poll. Triage in `<10` min: `data_wait_pct`, `torch.profiler`, `nvidia-smi` throttle/ECC, PaLM rollback+skip, FP32 attn/softmax, or Class III scout.
