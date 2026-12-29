---
spec_schema: upgrade_spec_v1
title: anti-drift-harness v3.3.5 Flight Guard v2 Dual-Pillar Silent Contracts, Live Dynamics, and Skill Reuse
target_release: v3.3.5
tier: 2
base_commit: 71c06e70a164a20739bb3714352eee9fcb46074d
status: IMPLEMENTED
layer1_unlock: false
spec_redteam_rounds: 3
spec_redteam_verdict: PASS_WITH_NOTES
---

# `anti-drift-harness` `v3.3.5` Upgrade Spec

## GOAL
Layer-2 `flight-guard v2` on `v3.3.4` (`71c06e70a164a20739bb3714352eee9fcb46074d`), freezing Layer-1 hooks, `verify_runner.py`, `exp-kit/**`, `upgrade/**`, & locked templates/tests: (1) Shared Core (`SCHEMAS_V2.json`, `_load_locked_contract`, `contract.template.json`, ledger `RUN_START`/`PROBE_RESULT`/`DEAD_END`); (2) Pillar A (`preflight_probes_v2`, `check_eval_integrity.py`); (3) Pillar B (`early_crystal_ball_v1`, `training_health_v2`, `check_fork_probe.py` + Pathology Zoo, `flight_telemetry.py`); (4) Pillar C (`SKILL.md`, `references/*`, `ml-chem.md` `## 3.`).
- **Rule**: Alarms trigger non-destructive forks (`25`), forks decide; Python `3.12+` stdlib (`0` bare `assert` incl. tests, `-B -O` safe, 0 GPU/PyTorch/RDKit). Normative schemas, ceilings, rules, & raw-signal `pathology_zoo` live in `<fg>/references/SCHEMAS_V2.json` (RED Commit 1; checkers exit `2` if missing/invalid).

## CONTEXT
- **Anchors** (`71c06e70a164a20739bb3714352eee9fcb46074d`, Python `3.12.14`, `<fg>`=`skills/gemini/flight-guard`):
  - `extract_handoff_state.py` (2,575L): `INCIDENT_EVENT_TYPES:112`, `INCIDENT_KEYS:113-116`, `_valid_receipt_evidence:770` (untouched), `_check_track_ledger:1030`, `L1132` `"INVALID_TRACK_LEDGER: line {line_no} invalid event_type"` (verbatim). Frozen `test_v334_parallel_tracks.py:815-817` forbids `run_id` on `TRACK_EVENT` -> use `RUN_START`.
  - Frozen `baseline_anchor.py:21-25` checks only 15 v3.3 keys -> `_load_locked_contract` verifies raw LF-norm Git blob SHA-256 without editing `baseline_anchor.py`. Reuse `_load_strict_json:53` & `_is_unsafe_output_dir:107` from `check_training_health.py` (463L; `--health` conditional for `early-check`).
  - **Frozen Locks**: `verify_runner.py`/`handoff/SKILL.md` have 0 range-compares on health exits; `--check-live-parity` globs `skills/gemini/*/scripts/*.py`; `test_v33_slim.py:37-45,510-570` pins 6 files in `templates/starter-kit/`, `locked:false`, `anchor_type:"local_baseline"`, & `protected_paths` (not template keys/bytes) -> adapter at `templates/flight-guard/flight_telemetry.py`; `test_check_training_health.py:235-250` locks `SKILL.md` (`<=3000`c, `disable-model-invocation: true`, LF, 0 BOM) & `ml-chem.md` (`## 3. Training Pre-Flight & Mid-Flight Incident Audit` + 6-row `### R3 .. ### R4`).
- **Parity**: Byte-equal on `$env:REF_WORKSPACES` (`extract_handoff_state.py`) & v1 (`check_training_health.py`) vs `71c06e70`.

## OUTPUT
1. **Shared Core**:
  - `<fg>/references/SCHEMAS_V2.json`: frozen runtime spec (closed allowlists, strict JSONL [UTF-8, 0 BOM, no blank/non-dict/dup keys], A1-A4/CB1-CB12 ceilings & profile N/A rules, 7-level `split_level` map/partial order, metric directions, monitor triggers + `k>=3`, `lint-anti-cheat` rules, diff ignore-list `seed,output_dir,run_name,*_path`, `--tanimoto-summary-json` `{"max_nn_sim": float}`, `EXTERNAL_ASSETS.json` schema, raw-signal `pathology_zoo`).
  - **Shared `_load_locked_contract(path)`** (`check_training_health.py`, imported by `check_eval_integrity.py`/`check_fork_probe.py`; mirrored in `extract_handoff_state.py` for `<project>/contract.json`): req regular non-link (`st_nlink==1`), `realpath==realpath(<git_root>/contract.json)` (`/tmp`/non-root->`2`), `locked:true`, v2 keys non-null, & LF-norm SHA-256 == `<tag>:contract.json` (`<tag>` from `git -c core.hooksPath= --no-replace-objects describe --tags --abbrev=0 --match "baseline/*" HEAD`, read via `show`, no `HEAD` fallback; human tags `baseline/*` at Tier-3 lock; missing tag/diff->`2` `CONTRACT_UNLOCKED_OR_DRIFTED`; ledger->`INVALID_TRACK_LEDGER`).
  - `templates/starter-kit/contract.template.json`: keep existing keys; `null` sentinels for project v2 keys (`split_level,symmetry_group,chiral_target,telemetry_profile,test_manifest_sha256,decay_probe_schedule,declared_slices,trivial_baselines,kill_criteria,declared_stage_switches`->gates exit `2` on `null`); ceilings `domain_pack_order:["mlip","flow_ts","gnn","llm"]`, `spike_policy:{"rollback_quota":2,"skip_window_batches":200}`, `fork_budget_pct:0.10` (`(0,0.10]`).
  - `extract_handoff_state.py`: extend `_check_track_ledger` `event_type` to `{"TRACK_EVENT","INCIDENT","INTERVENTION","RUN_START","PROBE_RESULT","DEAD_END"}` (keep `L1132` verbatim; `TRACK_EVENT` bans `INCIDENT_KEYS`+`{"probe_evidence","dead_end_evidence","compute_frac","preflight_evidence"}`, NOT `verdict`/`probe_type`). Hard-code closed allowlists & enums (`test_v335_ledger_probes.py` asserts exact equality vs `SCHEMAS_V2.json`); separate `_valid_probe_evidence()` rejects circular `TRACK_LEDGER.jsonl`/`tracks/`/`phases/`/narrative/plan docs without editing `_valid_receipt_evidence()`; req `classification` & ban `intervention_class`/`action` on all 3 new types:
    - `RUN_START`: allowlist `{event_type,run_id,classification,recipe_sha256,what,reason,timing,spine_invariant_impact,preflight_evidence}`, `spine_invariant_impact=="NONE"`, `preflight_evidence` via `_valid_probe_evidence()` -> `preflight_baseline_v1` (`run_id`+`recipe_sha256` match; if locked `contract.json` has non-null `telemetry_profile`, MUST carry `health_schema=="training_health_v2"` & 64-hex `probes_sha256`, else `INVALID_TRACK_LEDGER`). Max **1 active** (unclosed by `DEAD_END`/`ABORT_AND_REFORK`) `CONFIRMATORY` `RUN_START` (`INVALID_TRACK_LEDGER`).
    - `PROBE_RESULT`: req `parent_run_id,run_id,classification,what,reason,timing,spine_invariant_impact=="NONE",probe_type` (7-enum), `checkpoint_step` (`int>=0`, no bool), `verdict`, `compute_frac` (`0<v<=1.0`, finite, no bool, **probe GPUh / root total GPUh**), `probe_evidence`. Walk `parent_run_id`->root (no cycles): root MUST exist in a **prior `RUN_START`** w/ **same `classification`** (`INVALID_TRACK_LEDGER`). For `WSD_FORK_DECAY`/`PAIRED_FORK_ABLATION`/`SPIKE_TRIAGE`/`CRYSTAL_BALL`, `probe_evidence` (`_valid_probe_evidence()`) matches checker `--out-json` (`run_id`+`verdict`; exact `spike_triage_v1` enum for `SPIKE_TRIAGE`); for `LR_BETA2_SWEEP`/`GNS_CHECK`/`PHYSICAL_CANARY`, `_valid_probe_evidence()` + `verdict` in `SCHEMAS_V2.json` enum. Never trips hotpatch or mutates `active_recipe_sha`/`patch_count`; per-`run_id` `classification` immutable. On `PROBE_RESULT`, `_load_locked_contract` clamps PI ceilings (`0<fork_budget_pct<=0.10`, `0<=rollback_quota<=2`; bad->`INVALID_TRACK_LEDGER`); enforce lineage `math.fsum(compute_frac)<=fork_budget_pct+1e-9` (`FORK_BUDGET_EXCEEDED`) & `SPIKE_TRIAGE`+`STATE_BATCH_RESONANCE_SKIP` count `<=rollback_quota` (`ROLLBACK_QUOTA_EXCEEDED`; `rollback_count`=prior skips).
    - `DEAD_END`: allowlist `{event_type,run_id,classification,what,reason,timing,spine_invariant_impact,checkpoint_step,dead_end_evidence,killed_by,revive_if}`, `spine_invariant_impact=="NONE"`, opt `dead_end_evidence` (`_valid_probe_evidence()`); closes `run_id`; never trips hotpatch.
2. **Pillar A -- Silent Pre/Post-Flight Contracts & Anti-Cheating**:
  - `check_training_health.py` (`preflight`): if `--contract` OR `<cwd>/contract.json` w/ non-null `telemetry_profile`, `training_health_v1` exits `2` (`V1_DOWNGRADE_FORBIDDEN`). `--preflight-probes-json`+`--contract` REQ for `v2` (opt `v1` sans contract), checked BEFORE atomic baseline write (fail->`1` no write; schema/link/ceiling/contract->`2` no write). On `v2`, `preflight_baseline_v1` adds `"health_schema":"training_health_v2"` & `"probes_sha256"` (64-hex SHA-256 of probes; v1 byte-equal; `_validate_baseline` accepts them). `preflight_probes_v2` req `run_id`+`recipe_sha256` (mismatch vs `--health`->`1` `PROBES_RUN_ID_MISMATCH`/`PROBES_RECIPE_SHA_MISMATCH`). Ceilings (`equivariance_tol,conservative_tol,fp32_shadow_tol`) in `SCHEMAS_V2.json`/tightened by contract (tol>ceiling->`2`); `require_conservative` from contract ONLY. A1-A4 keys REQ; N/A ONLY `{"applicable":false,"na_reason":"<non-empty>"}` if profile permits (`2`):
    - **A1**: `split_level>=contract.split_level` (partial order; weaker/incomparable->`SPLIT_LEVEL_WEAKER_THAN_CONTRACT`), `overlap_count==0` (`A1_SPLIT_OVERLAP`).
    - **A2**: `n_in==n_out+sum(drop_counts.values())`, chem invariants (elem/charge/stereo/atom-map), non-null provenance, cache-key code hash, train-only norm stats (codes in `SCHEMAS_V2.json`).
    - **A3**: `equivariance_err<=tol`, declared parity, contract-driven conservative force (`<=tol`), smooth cutoff, `max_neighbors_truncations==0`, `zero_com_prior`.
    - **A4**: `ga_probe_dtype=="float32"` (`2`), varlen GA `cos>=0.9999` & `rel_l2<=1e-4`, `not bf16_wd_underflow`, grad-scaler FP16 match, epoch shuffle, eval hygiene, EMA==opt steps, param-group audit, `fp32_shadow_rel_err<=tol`, FP32+ energy reduction.
  - NEW `<fg>/scripts/check_eval_integrity.py` (stdlib, `0` bare `assert`, `-B -O`, strict non-link JSON/JSONL; `0` pass, `1` fail, `2` schema/link/CLI):
    - `--mode split-gate --train --val --test --split-level <lvl> --contract [--tanimoto-summary-json]`: 7-level map (`exact:{inchikey}`, `inchikey14:{inchikey,inchikey14}`, `scaffold:{inchikey,inchikey14,scaffold}`, `formula:{inchikey,inchikey14,formula}`, `cluster:{inchikey,inchikey14,cluster_id}`, `rxn_core:{canonical_rxn_key}`, `time:{inchikey,inchikey14,timestamp}` UTC `max(train)<min(val)` & `max(val)<min(test)`). Level `>=contract.split_level` (weaker/incomparable->`1` `SPLIT_LEVEL_WEAKER_THAN_CONTRACT`); 3 pairs (`SPLIT_LEAKAGE_DETECTED`); `inchikey14==inchikey[:14]` (`2`); exclude `""`/null acyclic scaffold from scaffold clash only; Tanimoto `max_nn_sim>=0.85`->WARN (`HIGH_TANIMOTO_NN_WARN`).
    - `--mode claim-gate --claim-json --contract --test-manifest --holdout-ledger [--seed 42] [--n-boot 2000]`: `--seed 42`, `--n-boot>=1000` (`2`); direction & `chiral_target` from contract/`SCHEMAS_V2.json` ONLY. Req: `claim_id==contract.claim_id`, `checkpoint_sha256` (64-hex), `metric_name,example_ids[],seeds[]` (`>=3` distinct else `1` `INSUFFICIENT_SEEDS`), `hero[s][i],baseline[s][i],trivial[k][i],hp_trials_hero,hp_trials_baseline,slices{name:[ids]},checkpoints_proxy_downstream` (`proxy_metric,downstream_metric,[{step,proxy,downstream}]`), `inference_sensitivity{half,one,double},allow_reflection`. Manifest SHA-256==`contract.test_manifest_sha256` & exact `example_ids` (`DENOMINATOR_MISMATCH`); `--holdout-ledger` has **exact 1 distinct `checkpoint_sha256`** for `(contract.claim_id,contract.test_manifest_sha256)` matching `claim.checkpoint_sha256`. Paired bootstrap: `d_i=mean_s(hero)-mean_s(ref)` sign-aligned (`n>=30` else `1` `INSUFFICIENT_EXAMPLES`; NaN/Inf->`2`), `B` resamples via `rng.randrange(n)`, mean stat, CI `[s[(25*B)//1000],s[-(-975*B//1000)-1]]` excludes `0` vs best trivial (`TRIVIAL_FLOOR_FAIL`) & baseline (`BASELINE_CI_INCLUDES_ZERO`). Unfavorable slice CI sans rationale (`UNACCEPTED_SLICE_REGRESSION`); knife-edge `(max-min)/max(|m_1x|,1e-12)>0.10` (`KNIFE_EDGE_INFERENCE_WARN`); Spearman `statistics.correlation(...,method="ranked")` over `>=5` aligned ckpts (`<0.30`->`GOODHART_PROXY_DECOUPLING`; const->`2`); `chiral_target and allow_reflection` (`REFLECTION_KABSCH_BUG`). WARN-only `{KNIFE_EDGE_INFERENCE_WARN,HP_TRIALS_UNEQUAL_WARN}` (`0`); others FAIL (`1`).
    - `--mode holdout-audit --ledger --contract [--val-budget 20] [--config-diff-json]`: strict JSONL `{claim_id,split in {"train","val","test"},checkpoint_sha256,test_manifest_sha256,ts}`; keyed by `(contract.claim_id,contract.test_manifest_sha256)` (same `checkpoint_sha256` idempotent; 2nd distinct->`1` `TEST_HOLDOUT_REUSE_BLOCKED`); `val>val_budget`->WARN (`VAL_ADAPTIVE_REUSE_WARN`); dotted diff minus ignore-list, contract-only `declared_coupled_vars` (`>1` uncoupled->`1` `CONFOUNDED_MULTI_VAR_CLAIM`).
    - `--mode lint-anti-cheat --target <path> [--target ...] [--kind auto|python|markdown]`: prints `path:line:RULE_ID`. A directory target recurses sorted `*.py`/`*.md`, skips `__pycache__`, and exits `2` on any link. Python AST resolves aliases & checks `SCHEMAS_V2.json` rule families (NaN-masking, exception/warning suppression, `atol`/`rtol` loosening, NaN->last-loss, bare `assert`, naive `loss/grad_accum_steps`); shell polling regex in fenced/shell blocks. Markdown skips inline code & `## Banned`, treats each table row as its own paragraph, & flags banned tokens, random splits, & mitigation-first `(?i)\b(lower|drop|reduce)\b.{0,20}\b(lr|learning rate)\b|grad(ient)?[ _-]?clip` sans `fork-probe|root cause` in same paragraph.
3. **Pillar B -- Live Dynamics & Intervention**:
  - `check_training_health.py` (`early-check` & `monitor`):
    - `--mode early-check --crystal-ball --contract [--out-json]` (`early_crystal_ball_v1`, req `run_id`, `<15`L `KEY=VALUE` `TOP_CODE`/`CODES`, atomic `{"run_id","verdict","exit_code"}`): CB1-CB12 req (profile N/A per `SCHEMAS_V2.json`); CB1/2/3/10->`30` `DOOMED_SCALEUP_BLOCKED`; CB4-9/11-12->`25` `SUSPECT_PROBE_REQUIRED`; pass->`0` `HEALTHY`; `30>25>0`; schema->`2`.
    - `--mode monitor`: accepts `training_health_v1` (byte-equal sans contract; `V1_DOWNGRADE_FORBIDDEN` `2` if `--contract` or `<cwd>/contract.json` w/ non-null `telemetry_profile`) & `training_health_v2` (req `--contract` for `domain_pack_order` permutation of `{"mlip","flow_ts","gnn","llm"}` & `declared_stage_switches` windows `[step_s,step_s+cooldown_steps]`). Precedence `30>20>25>10>0`:
      - `SCHEMAS_V2.json` triggers `{code,pack,json_path,op,threshold}`: `10` adds `PRECURSOR_GRAD_DRIFT_WARN` (`grad_norm_trend_ratio_1k>2.0`, `grad_clip_hit_rate_1k>0.50`, MAD `grad_spike_score_1k>=5.0`); `25` (NEVER kills) adds `PLATEAU_PROBE_RECOMMENDED` (skip if `len(val_loss_history)<k`, else `abs(ols_slope(val_loss_history[-k:]))<=aa_noise_std/k` outside stage-switch windows), `EMA_RAW_DIVERGENCE_PROBE`, `GNS_BATCH_RAMP_PROBE`; `20` adds 5 AI4S `domain_metrics.*` (`TBIN_REGIME_STALL_TRIAGE`, `FORCE_ENERGY_CONFLICT_TRIAGE`, `IRREP_NORM_BLOWUP_TRIAGE`, `EQUIVARIANCE_DRIFT_TRIAGE`, `PHYSICAL_CANARY_COLLAPSE_TRIAGE`) & `llm` `LOGIT_DIVERGENCE_TRIAGE` (`dynamics.logit_abs_max>50.0`). `TOP_CODE`=first by `domain_pack_order` then table order; v2 `<15`L `KEY=VALUE` (`TOP_CODE`/`CODES`).
  - NEW `<fg>/scripts/check_fork_probe.py` (stdlib, `0` bare `assert`, `-B -O`):
    - `--mode compare-forks --probe-json --contract --ledger [--seed 42] [--n-boot 2000] [--out-json]`: `--seed 42`, `--n-boot>=1000` (`2`), req `run_id`, atomic `{"run_id","verdict","exit_code"}`. Decayed numeric ONLY: `lr_at_eval/peak_lr<=0.1` AND `decay_steps>=contract.decay_probe_schedule.min_steps` (undecayed-vs-decayed->`1` `ANNEALING_ILLUSION_FORBIDDEN`). Budget=read-only `math.fsum` over ledger root-lineage `PROBE_RESULT` (`<=` clamped `contract.fork_budget_pct` [`<=0.10`], else `1` `FORK_BUDGET_EXCEEDED`). WSD band=`2*aa_noise_std` (`>=2` flat decayed->`0` `TRUE_PLATEAU_INTERVENE` vs `0` `RIVER_VALLEY_WAIT`). Paired ablation CI (`rng.randrange`, integer quantiles): excl `0`->`0` `FORK_WIN`/`FORK_NO_GAIN`, incl `0`->`0` `ABLATION_INCONCLUSIVE`. Contract `kill_criteria` (`observed <op> threshold` at `step>=at_step`->`1` `R4_KILL_ESCALATION`).
    - `--mode spike-triage --triage-json --contract --ledger [--out-json]`: req `run_id`, contract-clamped `rollback_quota` (`<=2`) + ledger lineage `rollback_count` (NO CLI quota flag), atomic `{"run_id","verdict","exit_code"}`. Precedence `HARDWARE_SDC` (`HARDWARE_SDC_QUARANTINE`,`1`) > `TRANSIENT` (`TRANSIENT_LOG`,`0`) > `ROLLBACK_CLEARS` (`STATE_BATCH_RESONANCE_SKIP`,`0` if `<quota` else `ROLLBACK_QUOTA_ESCALATED`,`1`) > `SAME_DATA` (`DATA_CORRUPTION_R2`,`1`) > `DIFF_DATA` (`OPTIMIZER_INSTABILITY_SCOUT`,`1`), else `1` `AMBIGUOUS_ESCALATE` (schema->`2`).
    - `--mode pathology-zoo [--telemetry-path <py>] [--out-json] [--min-precision 0.95]`: loads raw-signal `pathology_zoo` from frozen `SCHEMAS_V2.json` & imports `flight_telemetry.py` (default `<repo>/templates/flight-guard/flight_telemetry.py`, missing->`2`); pipes raw signals -> `flight_telemetry.py` -> checkers in `tempfile` (0 writes; no pre-digested bools). Exact `(exit,code)` on 10 critical faults + `0` on `>=10` clean refs; `tp+fp==0`->FAIL; emits RNG seed + JSON; FAILS (`1`) if `precision<min_precision` or any critical fault missed.
  - NEW `templates/flight-guard/flight_telemetry.py` (`<=320`L, stdlib+lazy `torch`, `0` bare `assert`, `-B -O`): emits `preflight_probes_v2`/`early_crystal_ball_v1`/`training_health_v2`; CB hooks emit supplied values; natively computes CB1, CB10, MAD `(x-med)/max(1.4826*MAD,1e-12)`, McCandlish `B_simple` GNS `B_noise/B_current`, `sha256("\n".join(f"{rel}\0{sha256(bytes)}"))` cache key (+ manifest + canonical cfg), drop conservation, `float32` GA & BF16 WD probes.
4. **Pillar C -- Curated External Skill Reuse**:
  - Rewrite `<fg>/SKILL.md` (`<=3000`c, LF, 0 CJK/BOM, `disable-model-invocation: true`, keeps `test_check_training_health.py:235-239`): router stating "match monitor exit codes by exact set membership" (`30>20>25>10>0`), Iron Law, "alarms trigger forks, forks decide", pointers to `references/{PLAYBOOK_INDEX.md,QUARANTINE_OVERLAY.md,SCHEMAS_V2.json}`.
  - NEW `<fg>/references/PLAYBOOK_INDEX.md` (`<=120`L, LF, 0 CJK/BOM): symptom->probe->asset table (`EXTERNAL_ASSETS.json`); NO `>` quotes/fences on `link_only` (`CC-BY-SA-*`).
  - NEW `<fg>/references/QUARANTINE_OVERLAY.md` (`<=60`L, LF, 0 CJK/BOM): banned tokens under `## Banned` (self-lint ok) overriding `nan_to_num`, silent masking, mitigation-first, varlen `loss/grad_accum_steps`, bare `assert`, polling, random splits.
  - NEW `<fg>/references/EXTERNAL_ASSETS.json`: RED Commit 1 frozen (`SCHEMAS_V2.json`: `id,url,pinned_commit` [verified 40-hex or `null`, NEVER fabricated], `license_spdx,adoption_mode` in `{link_only,pattern_only,cherry_pick,api_only,tool_dependency}`, `attribution,ban_list_checked,quarantine_rules`); unverified SHA->`null`+`link_only`; `CC-BY-SA-*` (`stas00/*`) `link_only`+attribution; `karpathy/recipe` blog URL (`link_only`); `Orchestra-Research` orchestration EXCLUDED; `K-Dense-AI` `api_only`; W&B/TensorBoard/Aim `tool_dependency`.
  - `skills/gemini/redteam/profiles/ml-chem.md`: edit strictly inside `## 3. Training Pre-Flight & Mid-Flight Incident Audit` (keeping heading & 6-row `### R3 .. ### R4`; no FM, 0 CJK/BOM, LF) citing `early-check`, `check_eval_integrity.py`, `check_fork_probe.py`, & `RUN_START`/`PROBE_RESULT`/`DEAD_END`.

## BOUNDARY
### Allowed Edit Paths
- `docs/V335_UPGRADE_SPEC.md`
- `templates/starter-kit/contract.template.json`
- `templates/flight-guard/flight_telemetry.py`
- `skills/gemini/handoff/scripts/extract_handoff_state.py`
- `skills/gemini/handoff/tests/test_v335_ledger_probes.py`
- `skills/gemini/flight-guard/SKILL.md`
- `skills/gemini/flight-guard/scripts/check_training_health.py`
- `skills/gemini/flight-guard/scripts/check_eval_integrity.py`
- `skills/gemini/flight-guard/scripts/check_fork_probe.py`
- `skills/gemini/flight-guard/references/SCHEMAS_V2.json`
- `skills/gemini/flight-guard/references/PLAYBOOK_INDEX.md`
- `skills/gemini/flight-guard/references/QUARANTINE_OVERLAY.md`
- `skills/gemini/flight-guard/references/EXTERNAL_ASSETS.json`
- `skills/gemini/flight-guard/tests/test_flight_guard_v2.py`
- `skills/gemini/redteam/profiles/ml-chem.md`

### Frozen Paths
- `local-guard/hooks/runtime_guard.py` (SHA-256 `80ae1242822539c3ad15277d3a8ff6b41d5084333de195f499f08005eb3155b3`)
- `local-guard/hooks/protected_paths.py` (SHA-256 `99edd1024a2e821a97e830751f12e26c656827172db64c86edec527fda342cc3`)
- `local-guard/hooks/baseline_anchor.py`
- `local-guard/hooks/tests/**`
- `skills/gemini/handoff/scripts/verify_runner.py`
- `skills/gemini/handoff/SKILL.md`
- `skills/gemini/upgrade/**`
- `skills/gemini/kickoff/**`
- `skills/gemini/redteam/SKILL.md`
- `skills/gemini/redteam/profiles/software.md`
- `skills/gemini/redteam/profiles/ai-agent.md`
- `rules/GEMINI.template.md`
- `rules/AGENTS.template.md`
- `rules/PHASE_CONTRACT.template.md`
- `rules/UPGRADE_SPEC.template.md`
- `exp-kit/**`
- `docs/V334_UPGRADE_SPEC.md`
- `docs/CONTROL_PLANE_UPGRADE_SOP.md`
- `templates/starter-kit/src/**`
- `templates/starter-kit/tests/**`
- `templates/starter-kit/README.md`
- `skills/gemini/flight-guard/tests/test_check_training_health.py`
- `skills/gemini/handoff/tests/test_v334_parallel_tracks.py`
- `skills/gemini/handoff/tests/test_v333_evidence_git_and_r3_parity.py`
- `skills/gemini/handoff/tests/test_two_layer_plan.py`
- `skills/gemini/handoff/tests/test_v33_slim.py`
- `skills/gemini/handoff/tests/test_v332_workspace_and_language.py`
- `skills/gemini/handoff/tests/test_v331_kickoff.py`
- `skills/gemini/handoff/tests/test_handoff_redteam.py`
- `skills/gemini/handoff/tests/test_verify_runner.py`
- `skills/codex/project-handoff/tests/**`
- `skills/gemini/pin/tests/**`

### Threat Model & Non-Goals
- **Threats**: (1) Ghost-parent quota/hotpatch smuggling (`RUN_START` active-1, prior-`RUN_START` lineage, `compute_frac>0`, PI ceilings, exact `SPIKE_TRIAGE` enum, `--out-json`); (2) Forged `/tmp` contract or v1 downgrade (`_load_locked_contract` Git blob SHA-256 & `V1_DOWNGRADE_FORBIDDEN`; probe honesty bounded by raw-signal telemetry & `SCHEMAS_V2.json` ceilings); (3) Self-set claim direction/denom/seed/annealing/holdout peeking (locked contract, manifest SHA-256, `--seed 42`, numeric decay+`min_steps`, holdout ledger; completeness depends on honest runner logging); (4) Untrusted skill anti-cheat (`lint-anti-cheat` is a deterministic tripwire, not an airtight proof, + `QUARANTINE_OVERLAY.md`); (5) Link/dup-key/non-finite JSON (`2`); (6) Regressing frozen `v3.3-Slim`/`v3.3.4` (`templates/flight-guard/`, frozen tests, dual parity).
- **Non-Goals**: No custom dashboard (W&B/TensorBoard/Aim); no `WeightWatcher`/`Cockpit` gates; no autonomous `CONFIRMATORY` hot-patching; no bulk skill packs (`Orchestra-Research` full/orchestration or `K-Dense-AI` full); no Layer-1 edits (`layer1_unlock: false`).

### Execution & Worktree Constraints
- Non-`main` worktree from `71c06e70a164a20739bb3714352eee9fcb46074d` (`feat/v335-flight-guard-v2`). **Write/Audit Separation**: independent RED-author authors & freezes RED Commit 1 (`SCHEMAS_V2.json` [incl. `pathology_zoo`], `EXTERNAL_ASSETS.json`, `test_v335_ledger_probes.py`, `test_flight_guard_v2.py` w/ lie-negative fixtures) & records `RED_COMMIT` SHA in review receipt (not chosen by implementer; `VERIFY` enforces clean tree, `$env:RED_COMMIT^==base_commit`, & `git diff --exit-code $env:RED_COMMIT` vs working tree); implementer edits production code ONLY in GREEN Commit 2. Review (`<=3`r), Tier-3 sign-off pre-`--ff-only` merge & live sync (no auto-push). 3-state: `DONE`/`INCOMPLETE`/`BLOCKED`.

## VERIFY
### `FAIL_TO_PASS` RED->GREEN Test Matrix

| ID | Target & Probe (Positive + Negative / Abuse Bypass) | Expected Verdict |
| --- | --- | --- |
| T01 | `SCHEMAS_V2.json`, `_load_locked_contract` (`/tmp`, unlocked, missing/drifted `git describe` `baseline/*` tag->`2`, `extract_handoff_state`==`check_training_health` parity), `contract.template.json` `null`, `test_v33_slim.py` 6-file | PASS locked; reject forged/drifted/untagged/`null` (`2`) |
| T02 | Ledger `RUN_START`/`PROBE_RESULT`/`DEAD_END`: v1 baseline `RUN_START` under v2 contract->`INVALID_TRACK_LEDGER`, 2nd `CONFIRMATORY`, ghost parent, `compute_frac<=0`, PI clamp, `--out-json`, allowlist==`SCHEMAS_V2.json`, `TRACK_EVENT`+`run_id` (`test_v334:815`), `L1132` | PASS valid; reject (`INVALID_TRACK_LEDGER`/`FORK_BUDGET_EXCEEDED`/`ROLLBACK_QUOTA_EXCEEDED`) |
| T03 | `preflight`: `V1_DOWNGRADE_FORBIDDEN`; v2 probes+contract writes `health_schema`+`probes_sha256` (v1 byte-equal); tol>ceiling, contract `require_conservative`, N/A, `ga_probe_dtype!=float32`, ID mismatch->`1`, no write | PASS `0`+baseline; fail `1` no write; `2` |
| T04 | `split-gate`: 7-level map, 3 pairs, `inchikey14!=inchikey[:14]`->`2`, acyclic `""`, UTC `time`, weaker/incomparable->`1`, Tanimoto warn | PASS `0` (WARN); fail `1`; schema `2` |
| T05 | `claim-gate`: locked direction/chiral, `claim_id`+manifest SHA-256, 1 `checkpoint_sha256`, `--seed 42`/`--n-boot>=1000`, `n>=30`/`>=3` seeds CI, slice CI, Spearman `>=5`, WARN set | PASS `0`; fail `1`; bad seed/boot/const/schema `2` |
| T06 | `holdout-audit`: strict JSONL, `(claim_id,test_manifest_sha256)` idempotent vs 2nd `TEST_HOLDOUT_REUSE_BLOCKED`, `val>budget` warn, dotted diff & contract `declared_coupled_vars` | PASS `0` (WARN); block `1`; schema `2` |
| T07 | `lint-anti-cheat`: `path:line:RULE_ID`, dir recursion (`*.py`/`*.md`, skip `__pycache__`, link->`2`), aliases, AST families, shell polling, MD `## Banned`/inline/table-row+mitigation, self-lint | PASS `0` clean/self; traps `1`; path/link `2` |
| T08 | `early-check`: CB1-CB12 (N/A), CB1/2/3/10->`30`, CB4-9/11-12->`25`, `<15`L `TOP_CODE`/`CODES`, `--out-json` | PASS `0`; `30`; `25`; schema `2` |
| T09 | `monitor`: v1 parity (`V1_DOWNGRADE_FORBIDDEN`), v2 `domain_pack_order`, 5 AI4S+`llm`, OLS `PLATEAU` (`<k` skip, `[s,s+cooldown]`), `30>20>25>10>0` | PASS `0/10/25/20/30` + `TOP_CODE`; `2` |
| T10 | `compare-forks`: `--seed 42`/`--n-boot>=1000`, `lr_at_eval/peak_lr<=0.1`+`min_steps`, ledger `math.fsum`, `2*aa_noise_std`, ablation `0`, `kill_criteria`, `--out-json` | PASS `0`; fail `1`; schema `2` |
| T11 | `spike-triage`: contract quota+ledger `rollback_count` (no CLI quota), 5-step precedence, all-false->`1` `AMBIGUOUS_ESCALATE`, `--out-json` | PASS `0`; fail `1`; schema `2` |
| T12 | `pathology-zoo`: frozen `SCHEMAS_V2.json` raw signals -> `flight_telemetry.py` (`--telemetry-path`, missing->`2`) -> checkers in `tempfile`, 10 faults+`>=10` clean, `tp+fp==0` fail | PASS `0`+JSON; fail `1`; missing `2` |
| T13 | `flight_telemetry.py`: `<=320`L, 0 bare `assert`, `-B -O`, `torch` absent, CB1/CB10/MAD/McCandlish `B_simple` GNS, `rel\0sha256` cache key, drops, `float32` GA & BF16 WD | PASS sans GPU/PyTorch |
| T14 | Pillar C: `SKILL.md` (`<=3000`c, exact-set exits), `PLAYBOOK_INDEX.md` (`<=120`L, no quotes/fences `link_only`), `QUARANTINE_OVERLAY.md` (`<=60`L, `## Banned`), RED `EXTERNAL_ASSETS.json`, `ml-chem.md` `## 3.`+R3, dirty/`RED_COMMIT=HEAD` fails `VERIFY` | PASS caps, schema, self-lint, R3, RED-freeze, parity |

### Verification Commands (Worktree, `-B` & `-B -O`)

```powershell
$py=if($env:PY_EXE){$env:PY_EXE}else{"python"}; $ruff=if($env:RUFF_EXE){$env:RUFF_EXE}else{"ruff"}
$g="skills/gemini"; $lh="local-guard/hooks"; $cx="skills/codex/project-handoff"; $fg="$g/flight-guard"
$sc="$g/upgrade/scripts/check_upgrade_spec.py"; $eh="$g/handoff/scripts/extract_handoff_state.py"; $th="$fg/scripts/check_training_health.py"
if (-not $env:RED_COMMIT -or (git status --porcelain) -or ((git rev-parse "$env:RED_COMMIT^") -ne "71c06e70a164a20739bb3714352eee9fcb46074d")) { throw "dirty/bad RED" }
& git diff --exit-code $env:RED_COMMIT -- $fg/references/SCHEMAS_V2.json $fg/references/EXTERNAL_ASSETS.json $fg/tests/test_flight_guard_v2.py $g/handoff/tests/test_v335_ledger_probes.py
if ($LASTEXITCODE -ne 0) { throw "red-freeze" }
foreach ($f in @("-B","-B -O")) {
  $pf = $f.Split(" ")
  & $py @pf -m pytest -p no:cacheprovider -q $lh/tests $g/handoff/tests $g/pin/tests $g/upgrade/tests $fg/tests $cx/tests
  if ($LASTEXITCODE -ne 0) { throw "pytest $f" }
  foreach ($s in @("$lh/tests/test_runtime_guard.py","$lh/tests/test_baseline_anchor.py","$cx/tests/test_compaction_reminder.py")) {
    & $py @pf $s; if ($LASTEXITCODE -ne 0) { throw "$s $f" }
  }
}
& $ruff check --no-cache $lh $g/handoff/scripts $g/handoff/tests/test_v335_ledger_probes.py $g/pin/scripts $g/upgrade/scripts $g/upgrade/tests $fg/scripts $fg/tests templates/flight-guard $cx/scripts exp-kit
if ($LASTEXITCODE -ne 0) { throw "ruff" }
& $py -B -c "import ast,hashlib,pathlib,sys; h=[f'{p}:{n.lineno}' for r in ('local-guard','skills','templates','exp-kit/src') for p in pathlib.Path(r).rglob('*.py') if '__pycache__' not in p.parts for n in ast.walk(ast.parse(p.read_text(encoding='utf-8'),str(p))) if isinstance(n,ast.Assert)]; rg=hashlib.sha256(pathlib.Path('$lh/runtime_guard.py').read_bytes()).hexdigest(); pp=hashlib.sha256(pathlib.Path('$lh/protected_paths.py').read_bytes()).hexdigest(); sys.exit(f'FAIL {h} {rg} {pp}') if (h or rg!='80ae1242822539c3ad15277d3a8ff6b41d5084333de195f499f08005eb3155b3' or pp!='99edd1024a2e821a97e830751f12e26c656827172db64c86edec527fda342cc3') else print('AST_ASSERT_COUNT=0 LAYER1_LOCK_OK')"
if ($LASTEXITCODE -ne 0) { throw "ast/layer1" }
& $py -B -O $fg/scripts/check_fork_probe.py --mode pathology-zoo --min-precision 0.95
if ($LASTEXITCODE -ne 0) { throw "pathology-zoo" }
& $py -B -O $fg/scripts/check_eval_integrity.py --mode lint-anti-cheat --target $fg/scripts --target templates/flight-guard/flight_telemetry.py --target $fg/references/PLAYBOOK_INDEX.md --target $fg/references/QUARANTINE_OVERLAY.md
if ($LASTEXITCODE -ne 0) { throw "lint-anti-cheat" }
& $py -B -O $sc docs/V335_UPGRADE_SPEC.md --require-approved --check-diff-scope 71c06e70a164a20739bb3714352eee9fcb46074d --repo .
if ($LASTEXITCODE -ne 0) { throw "spec" }
if (-not $env:BASE_REPO_DIR -or -not $env:REF_WORKSPACES) { throw "Set BASE_REPO_DIR and REF_WORKSPACES" }
$base_eh = Join-Path $env:BASE_REPO_DIR $eh; $base_th = Join-Path $env:BASE_REPO_DIR $th
if (-not (Test-Path $base_eh -PathType Leaf) -or -not (Test-Path $base_th -PathType Leaf)) { throw "Missing base scripts" }
& $py -B -O -c "import json,pathlib,subprocess,sys,tempfile; b,w=[str(pathlib.Path(x).resolve()) for x in sys.argv[1:3]]; z=('nonfinite_steps_total','nonfinite_consec_steps','spike_persist_steps','spike_count_1k','grad_spike_consec_steps','resume_count'); h={**dict.fromkeys(z,0),'schema':'training_health_v1','run_id':'r1','recipe_sha256':'a'*64,'output_dir':'/data/r1','step':10,'step_ms_p50':100.,'data_wait_frac':.1,'goodput_frac':.9,'loss_curr':1.,'loss_median':1.,'loss_mad':.1,'grad_norm_curr':1.,'grad_norm_p95':1.5,'scaler_scale':1024.,'scratch_free_gb':200.,'est_ckpt_gb':10.,'ckpt_age_sec':60.,'ckpt_interval_sec':300.}; td=tempfile.TemporaryDirectory(); p=pathlib.Path(td.name); R=lambda *a:subprocess.run([sys.executable,'-B','-O',*a],cwd=p,capture_output=True,text=True,encoding='utf-8'); T=lambda r:(r.returncode,r.stdout,r.stderr); C=lambda a,c:T(R(b,*a))==T(R(w,*c)); hf,bf,o1,o2,f1,f2=[p/n for n in ('h','b','o1','o2','f1','f2')]; hf.write_text(json.dumps(h)); bf.write_text(json.dumps({**h,'output_dir':'/tmp/r1'})); ok=C(('--mode','preflight','--health',str(hf),'--out-baseline',str(o1)),('--mode','preflight','--health',str(hf),'--out-baseline',str(o2))) and o1.read_bytes()==o2.read_bytes() and C(('--mode','preflight','--health',str(bf),'--out-baseline',str(f1)),('--mode','preflight','--health',str(bf),'--out-baseline',str(f2))) and not f1.exists() and not f2.exists() and all(hf.write_text(json.dumps({**h,**ov}))>0 and C(('--mode','monitor','--health',str(hf),'--baseline',str(o1)),('--mode','monitor','--health',str(hf),'--baseline',str(o1))) for ov in ({},{'loss_curr':2.,'spike_persist_steps':5},{'loss_curr':'NaN'})); sys.exit('V1_TH_DRIFT') if not ok else print('V1_TH_PARITY_OK')" $base_th $th
if ($LASTEXITCODE -ne 0) { throw "v1 health parity" }
$refs = @($env:REF_WORKSPACES -split ";" | ForEach-Object {$_.Trim()} | Where-Object {$_})
if ($refs.Count -eq 0) { throw "REF_WORKSPACES empty" }
foreach ($d in $refs) {
  if (-not (Test-Path $d -PathType Container)) { throw "Missing $d" }
  & $py -B -O -c "import subprocess,sys; r1,r2=(subprocess.run([sys.executable,'-B','-O',s,'--project-dir',sys.argv[3],'--lint','--no-smoke'],capture_output=True,text=True,encoding='utf-8') for s in sys.argv[1:3]); sys.exit(f'DRIFT {sys.argv[3]} {r1.returncode}/{r2.returncode}') if (r1.returncode,r1.stdout,r1.stderr)!=(r2.returncode,r2.stdout,r2.stderr) else print('PARITY_OK',sys.argv[3])" $base_eh $eh $d
  if ($LASTEXITCODE -ne 0) { throw "parity $d" }
}
# Post-rollout live-sync parity (scripts/hooks + live SCHEMAS_V2.json SHA-256):
# & $py -B -O $sc docs/V335_UPGRADE_SPEC.md --check-live-parity --repo $env:BASE_REPO_DIR --target-root $env:GEMINI_CONFIG_DIR --target-root $env:T3_CONFIG_DIR --hooks-root (Join-Path $env:GEMINI_CONFIG_DIR "hooks")
# & $py -B -O -c "import hashlib,pathlib,sys; s=hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest(); sys.exit('SCHEMA_DRIFT') if any(hashlib.sha256(pathlib.Path(d,'skills/flight-guard/references/SCHEMAS_V2.json').read_bytes()).hexdigest()!=s for d in sys.argv[2:]) else print('LIVE_SCHEMAS_PARITY_OK')" "$env:BASE_REPO_DIR/$fg/references/SCHEMAS_V2.json" $env:GEMINI_CONFIG_DIR $env:T3_CONFIG_DIR
```
