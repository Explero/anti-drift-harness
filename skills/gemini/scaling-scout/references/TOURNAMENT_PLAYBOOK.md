# Scaling-Scout Tournament Playbook (`v3.3.6`)

Operational guide for running compute-constrained architecture tournaments with `check_scaling_ladder.py` and frozen `SCALING_SCHEMAS_V1.json`.

## 1. Ladder Modes

- **Mode A1 — `fixed_N_epoch_ladder` (Default)**: Fix model size `N` and dataset `D`; branch cooled snapshots off a shared WSD main trunk at monotonically increasing compute rungs `C_1 < ... < C_n`.
  - Scheduler MUST be `wsd_1_minus_sqrt`; `linear_d2z` is rejected with `DISALLOWED_SCHEDULER`.
  - Shared-trunk incremental GPU-hour accounting per `(arch_id, seed)` must satisfy `sum(inc_train) >= 0.95 * ((1 - f_max) * C_max + sum(f_k * C_k))`.
- **Mode A2 — `multi_N_envelope_ladder`**: Vary model width/depth `N` across rungs on a fixed compute or token budget to trace the compute-optimal envelope.
  - Accepts `wsd_1_minus_sqrt` or `linear_d2z` (with full-horizon `decay_frac >= 0.50`).
  - Run `--mode check-coord` before launching Mode A2 to catch `WIDTH_COORD_DRIFT`, `IRREP_BLOCK_STEP_DIVERGENCE`, or `LR_EDGE_OF_GRID`.
- **Mode B — `nested_subset_ladder`**: Evaluate nested data subsets at fixed epochs/steps (full validator deferred to `v3.3.7`). Each rung reports full incremental cost (`>= 0.95 * C_k` on `gpu_hours`).
- **Mode C — `hybrid_fixed_D_plus_probe`**: Fixed dataset `D` ladder plus a small targeted probe arm when testing a structural inductive bias before full scaling.

## 2. Scheduler & Cooldown Protocol (WSD `1-sqrt` D2Z)

- Use **Warmup-Stable-Decay (`wsd_1_minus_sqrt`)** decaying to zero (`lr_at_eval / peak_lr <= 0.10`) for every scored rung checkpoint.
- Cooldown fraction `decay_steps / total_steps` MUST stay in `[0.08, 0.25]` for `wsd_1_minus_sqrt` (or `>= 0.50` for `linear_d2z` outside Mode A1).
- Evaluate strictly at `selection_rule: "final_cooled"` with `eval_step == cooled_final_step == total_steps`; best-checkpoint selection triggers `BEST_CKPT_CHERRY_PICK_FORBIDDEN`.
- Run `--mode check-coord` on each candidate before scaling; if `LR_EDGE_OF_GRID` or `WIDTH_COORD_DRIFT` triggers, establish root cause via a targeted fork-probe before expanding the sweep.

## 3. Physical Floor (`E_0` / `e_phys`) Reference Policy

- Lock `e_phys >= 0` in `contract.json["scaling_tournament"]` before launching rungs; use `0.0` only when no defensible physical or Bayes floor exists.
- Never tune `e_phys` post hoc after observing rung losses.
- `e_phys >= 0.999 * min(L_bar)` fails immediately with exit `2` (`INVALID_E_PHYS`).
- When a fitted asymptote satisfies `E > 0.95 * min(L_bar)`, treat the curve as saturated (`NEAR_FLOOR_SATURATION`) and avoid pushing further compute without verifying headroom.

## 4. Regime & Point-Count Dispatch

- **`single_run`**: Only `max_proxy` is permitted; all architectures must share identical `C_max` (`INCOMPARABLE_MAX_PROXY_C` otherwise). Eliminations require non-overlapping Šidák CI, `P_best < 0.05`, non-inferior local slope, and zero blocking flags/shields.
- **`program_budget`**:
  - `n_i = 3` (`auto`): 2-param advisory only (`ADVISORY_3PT_ONLY`, `err_llo: null`, zero eliminations).
  - `n_i = 4` (`ci_union_4pt` / `auto`): conservative 2-param / 3-param bootstrap CI union; advisory only if `c_target / C_max > 3.0`.
  - `n_i >= 5` (`3param_ladder` / `auto`): 3-param Huber IRLS + LLO backtest veto; advisory only if `c_target / C_max > 10.0`; hard block above `30.0` (`EXTRAPOLATION_RATIO_EXCEEDED`).
- All seed draws are accounted 1-to-1 against `seed_plan`; missing/duplicate/ghost seeds exit `2`. Any `diverged`, `oom`, `nan`, or `nonfinite_steps > 0` blocks promotion (`SCALE_INSTABILITY_BLOCKED`).

## 5. 3-Tier Generative Evaluation Hierarchy (`eval_gpu_hours <= 25%`)

- **Tier 1 (Every rung, cheap continuous proxy)**: Fixed-denominator `val_main` continuous metric (`val_loss`, `energy_mae`, `force_mae`, `nll_pos`, `clean_rmse_logsnr`) matching `allowed_continuous_metrics`. Discrete metrics (`success_at_k`, `fraction_stable`, `validity_pct`) are forbidden (`DISCRETE_METRIC_FORBIDDEN`).
- **Tier 2 (Finalists / largest rung, bounded generative diagnostic)**: Continuous distributional or frozen-encoder metrics (`geom_w1`, `fcd_2d`, `frechet_3d_frozen`, `mlip_force_rms_w90`, `ts_kabsch_rmsd`, `ts_mlip_barrier_mae`).
- **Tier 3 (Post-tournament R3/R4 only)**: Full costly physics/DFT/MD or downstream benchmarks outside the scaling search budget. Total `eval_gpu_hours` across `RESULT` + `OVERHEAD` MUST stay `<= 0.25 * total_search_gpu_hours` (`EVAL_SUBCAP_EXCEEDED`).

## 6. Shields & R3 `0.3x` Finalist Comparison (Reusing `check_fork_probe.py`)

- **Shields**: `FAMILY_DIVERSITY_SHIELD` preserves at least `min_distinct_families` when available; `PARETO_CANARY_SHIELD` protects candidates with `>= 1.5x` throughput or passing canary vs a failing leader.
- **R3 `0.3x` Finalist A-vs-B Check**: After `scaling_verdict.json` narrows to finalists, run an R3 comparison at `0.3x` horizon reusing `skills/gemini/flight-guard/scripts/check_fork_probe.py --mode compare-forks`:
  - Pass a `fork_probe_v1` JSON with `"mode": "ablation"`, mapping `val_loss` to `"loss"` (or using `energy_mae`, `force_mae`, `mae`, `rmse`, `rmsd`, `nll`) per `SCHEMAS_V2.json` `metric_directions`.
  - Use `"mode": "wsd"` on the same CLI (`check_fork_probe.py --mode compare-forks`) to check `val_loss` `kill_criteria`, which escalates to `R4_KILL_ESCALATION` (exit `1`) if breached.
  - Persist standalone `scaling_verdict.json` outside `tracks/` and `phases/` for handoff evidence verification.
