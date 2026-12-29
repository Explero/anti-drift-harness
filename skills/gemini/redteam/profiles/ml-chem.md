# Redteam Domain Profile — Scientific ML & Chemistry (`R1–R4` + `exp-kit`)

> **Two-Layer Automatic Lock**:
> 1. **Coordinator Auto-Activation (Layer 1)**: Whenever work reaches **R1 plan freeze / major version bump**, **R2 data pipeline freeze**, **R3 confirmatory training launch**, or **R4 result promotion / claim advancement**, automatically activate this profile for an independent audit (including `/redteam [R1|R2|R3|R4]`).
> 2. **`exp-kit` Code Hard Gate (Experimental Workspaces Only)**: When `project.toml` sets `require_audit = true`, `expkit freeze`, `expkit launch --stage confirmatory`, and `expkit verdict <run_id> keep` refuse to run (`AUDIT_REQUIRED`) unless a matching `records/<project>/audits/R{2,3,4}__*.json` receipt matches the current Git/file `sha256`. Use `--stage scout` for isolated exploration.
> 3. **Cross-Family Verification Iron Rule**: `R1` and `R4` require an independent cross-family reviewer plus raw-byte inspection on the experiment host; `R2` and `R3` require cross-family review whenever core mathematical/physical equations change. Hard gates block only formal freeze/confirmatory/keep transitions — never budgeted overnight scouting (`budget.json` / `MAX_NIGHT_PIVOTS=2`). Use academic peer-review phrasing (`Independent Verification / Falsification Check / Error-Slice Audit`) in cross-model prompts.

## Extended Sensitive Symbol Regex (Merged with `SKILL.md` §0.4 Universal Floor)

```regex
split|scaler|fit\(|mask|reduction|\.mean\(|\.sum\(|denom|fillna|default=|\.get\(|errors=.coerce|dropna|drop_duplicates|unit|convert|seed|metric|eval\(|no_grad
```

## Universal Physical & Train-Eval Consistency Quick Pointers
- **Train-Eval Tolerance Check**: Verify that training and evaluation pipelines use identical feature scaling, coordinate frames, precision, and mask tolerances (re-evaluating the same batch under `eval()` must match within `<= 1e-5`; forbid train/eval preprocessing drift).
- **QC/MD Sanity Check**: For quantum chemistry / molecular dynamics data, verify SCF convergence flags, imaginary-frequency filters, energy/force units and sign conventions, energy conservation, and geometric collapse / unphysical bond-length outliers.

## 1. Four Mandatory Audit Gates: File-by-File, Line-by-Line & Raw-Byte Evidence Checklist

### R1 — Plan Freeze & Major Version Bump (New `01_*_Master_Plan.md` or `vX.0` Upgrade)
- **Files to Open**: `01_*_Master_Plan.md`, raw data manifest / on-disk files on the experiment host, and cluster compute queue state.
- **Two-Layer Plan Audit**: Verify the Master Plan is `<= 80` lines and `<= 16 KiB` (`plan_schema: 2`), at most 1 live phase contract card exists in `phases/`, and zero future phase cards are pre-authored; run handoff `--lint` to verify the five-section schema (`GOAL/CONTEXT/OUTPUT/BOUNDARY/VERIFY`) and static `VERIFY` fence.
- **Mandatory `<= 200`-Word Worst-Case Desk-Reject Memo**: Assume the plan will be desk-rejected at a top venue and write `<= 200` words pinpointing the 1–2 most fatal physical, data, leakage, or baseline flaws and their cheapest empirical falsification tests.
- **5 Mandatory Empirical Checks (Including T1–T4 Falsification Gates)**:
  1. **T4 On-Disk Ground Truth & Statistical Power Floor**: Verify actual non-empty filtered sample count $N_{\text{total}}$ and hard target-slice test count $N_{\text{slice,test}}$ on disk; verify $N_{\text{slice,test}} \ge (1.96\sigma/\delta)^2$. Mark `FAIL / BLOCKED` if underpowered or critical physical conditions are missing.
  2. **T1 Zero-Step Mathematical/Physical Symmetry Probe & T3 Train-Inference Replay**: Verify without training that core representations/equations satisfy permutation/rotation/conservation/stereochemical constraints (`T1`); replay the real inference input schema to confirm every input is available at deployment with zero privileged training-label leakage (`T3`).
  3. **Compute Budget Feasibility**: Verify $\text{GPUh} = N_{\text{HPO}} \times N_{\text{seeds}} \times N_{\text{arms}} \times \text{epochs} \times t_{\text{epoch}} \le 50\%$ of available budget.
  4. **3-Year Literature Collision Audit, Code-First 4-Cut Primary Verification & Silent Archiving**: Check the local reference library and `<NOTES_DIR>` notes first, then query Semantic Scholar / arXiv / ChemRxiv (2024–2026) with `>= 3` queries. For the Top 3–5 high-risk works, follow the primary-source waterfall (official open-source code -> `arxiv.org/html` or `.tex` -> local PDF page jump & formula crops -> PDF page parser) across all 4 cuts (single-reaction retrain vs cross-reaction generalization protocol, hard theorem/prior assumptions, element coverage & inference compute cost, final-page `Limitations`). Archive legal OA PDFs with `<= 8`-line child notes (staged under `<NOTES_DIR>/.inbox_staging/`) and render the Capability/Gap/Reusable-Wheel Matrix (`p.X / Prop.Y`; mark abstract-only works as abstract-only and never claim collision). Mark `FAIL` on identical task + data + method class or reinvented off-the-shelf wheels.
  5. **T2 20-Line Floor Baseline & Oracle Ceiling Bracket**: Run mean/median and `Morgan`/`DRFP` + kNN/RF floor baselines on the planned split (overall + target hard slice) and check headroom against the experimental noise / Oracle ceiling; mark `FAIL` if the simple floor already clears the goal or Oracle headroom is flat.

### R2 — Data Ingestion, Cleaning & Splitting Code (Hard Gate Unlocking `expkit freeze`)
- **Mandatory Line-by-Line Source Audit** (`prepare_and_eval/`, `*ingest*`, `*clean*`, `*split*`):
  1. **Parsing & Column Mapping**: Regex extraction, header alignment, file encodings, and explicit line-numbered errors on malformed rows (`CleanSmiles` / `parse_inputs_strict`).
  2. **Physical Units & Sign Conventions**: Audit every `Eh <-> kcal/mol <-> kJ/mol <-> eV`, `log/pX` base, and barrier sign conversion line by line, **hand-verifying at least 1 conversion factor**.
  3. **Filtering, Deduplication & Chemical Rules**: Valence/charge/coordination predicates, deduplication keys, salt/solvent stripping order, and stereochemistry retention.
  4. **Zero Silent Fallbacks Scan**: Any `fillna`, `.get(k, default)`, `or 0`, `errors='coerce'`, or error-swallowing `try/except` on scientific conditions or ground-truth columns is an immediate `FAIL` (missing ground truth must emit `BLOCKED.json`).
- **5 Mandatory Raw-Byte Checks**:
  1. **First-20-Row Side-by-Side Trace**: Compare the first 20 raw input rows against the first 20 processed rows for magnitude, sign, and units.
  2. **5-Sample Vertical Trace (Including `>= 3` Boundary Cases)**: Using a fixed seed, trace 5 samples (including salts/mixtures, stereoisomers, extreme values, or missing-field edge cases) by hand from raw log / SI page `Evidence` to the final table.
  3. **Exact Row-Count Waterfall Reconciliation**: `raw_rows - sum(dropped_per_filter_with_reason) == final_rows`; even a 1-row discrepancy is `FAIL`.
  4. **Full-Column Distributions & Anti-Copy Guard**: Print per-column histograms, null rates, unique counts, and extrema; run `assert_physical_scale_and_disjoint` (blocking `xTB`-copied-as-`DFT`); investigate any categorical scientific field where one value exceeds `30%` for silent default fills.
  5. **Zero-Leakage Splits & Failing Negative Fixtures**: Verify `0` overlap across `Train / Val / Test` on full InChIKey, 14-char connectivity block (blocking stereoisomer leakage), and Bemis-Murcko scaffolds; run `locked/tests/` negative lie fixtures and confirm they fail red.

### R3 — Deep Learning Model, Training & Evaluation Code (Hard Gate Unlocking `expkit launch --stage confirmatory`)
- **Diff-Only R3 Audits Forbidden**. Inspect full production source against `01_*_Master_Plan.md` and the active `phases/` contract. Diffs and verbal summaries alone are insufficient.
- **Mandatory Opening Plan-to-Code Parity Table**. Start every R3 report with this table. An unverified row or mismatch is a blocking `P0 FAIL`.

| Spec Item | Master Plan / Phase Contract Requirement | Production Source (file:line) | Measured Runtime Value | Parity Verdict |
| --- | --- | --- | --- | --- |
| Backbone architecture and measured parameter count | | | | |
| Timestep, noise and sampling schedule (explicit single-pass inference or LR schedule for non-generative predictors) | | | | |
| Loss terms, masking and denominator | | | | |
| Input features, physical units and scaler provenance | | | | |
| Baseline and control arms parity | | | | |
| Inference and post-processing steps | | | | |

- **Mandatory Line-by-Line Tensor & Loop Audit** (`modules/mod_*.py`, `src/` models / losses / eval):
  1. **Live Submodule Wiring & Gradient Flow**: Every layer defined in `__init__` participates in `forward`, with zero dead branches, accidental overwrites, or stray `.detach()`.
  2. **Padding / Attention Mask Polarity & Normalization**: `key_padding_mask` / `attn_mask` propagates through every message-passing and attention layer; pooling divides by true valid atom/node counts (forbid `.mean(dim=1)` over zero-padded tensors; verify `True=keep` vs `True=mask` polarity).
  3. **Symmetry & Permutation Invariance**: Graph/set readouts are invariant to node permutation (forbid `x[:, 0]` or cross-node `flatten`); 3D modules obey exact rotational/translational invariance or equivariance contracts.
  4. **Masked Loss & Finite-Value Guard**: Reduce loss strictly over valid target masks (forbid `nan_to_num(target, 0)`) and enforce `if not torch.isfinite(loss): raise FloatingPointError(...)` every step.
  5. **Eval Mode & Fixed-Denominator Lock**: `evaluate()` enables both `model.eval()` and `torch.no_grad()`, eval `DataLoader` sets `drop_last=False`, and `evaluate_fixed_denominator` enforces `n_eval == n_expected` (forbid `dropna` or `preds[~isnan(preds)]` silently discarding failed predictions).
  6. **Leakage-Free Preprocessing**: Fit scalers, normalizers, and vocabularies strictly on `Train` and record `stamp_train_fit` provenance.
- **6 Mandatory Runtime Probes**:
  - `assert_flag_off_identical` (flag off matches baseline bit-for-bit)
  - `assert_flag_on_differs` (flag on changes output with non-zero backward gradient norm on the new branch)
  - `assert_mask_invariance` (2x zero-padding + node permutation on the same sample stays within `<= 1e-5`)
  - `assert_conditioning_used` (shuffling reaction-condition columns 5x on val must significantly degrade error; otherwise `FAIL`)
  - `assert_train_fit_provenance` (saved mean/std matches train-only recomputation to `1e-8` and differs from full-dataset stats)
  - **Overfit-32 Proof**: On 32 fixed samples with regularization disabled for `<= 500` steps, `overfit32.log` training loss drops by `>= 2` orders of magnitude.

### R4 — Experimental Results & Scientific Claim Promotion (Hard Gate Unlocking `expkit verdict <run_id> keep`)
- **Mandatory Raw Artifacts to Inspect**: `runs/<run_id>/manifest.json` (clean `git_sha`, `protected_tree_sha`, config hash, seeds), per-sample raw prediction tables, `CLAIMS.md`, and `verdicts.jsonl`.
- **Mandatory `<= 200`-Word Worst-Case Desk-Reject Memo & Automatic `DataRefuted` `KILL` Rule**: Target the single weakest point a reviewer can break. When a fair comparison (matched HPO budget, multi-seed, zero implementation bugs) ties or loses to baseline on the pre-registered hard target slice, mark `FAIL (DataRefuted -> Reject & Pivot)` and log immediately in `DEAD_ENDS.md` (with `killed_by= / evidence= / valid_under= / revive_if=<data|compute|tool|method|literature>:<non-empty condition>`); never delay stop-loss.
- **5 Mandatory Raw Reconciliation Checks**:
  1. **Independent Metric Recomputation Outside Project Scripts**: Recompute all metrics directly from per-sample raw prediction tables (fixed denominator, counting failures); discrepancy `> 1e-6` vs `final_metrics.json` is `FAIL`.
  2. **Pre-Registered Hard Target-Slice Differential Audit**: Report $\Delta\text{Metric}$ (with $n$ and multi-seed spread) separately for the pre-registered hard slice, complementary slice, and overall set; overall gain with flat/regressed target slice is Masked Regression -> `FAIL`.
  3. **Matched-HPO Multi-Seed Statistical Verdict (`compare_arms`)**: Same HPO budget and model selection criterion as Tuned Baseline, `>= 3` matched seeds, stratified variance check by `variance_mode` (`stochastic`/`multistart` requires `std > 0`, `deterministic` permits `std == 0`), and `compare_arms` verdict == `WIN`.
  4. **Top-3 Largest Gains & Top-3 Worst Errors Physical Trace**: Verify physical units/ranges of predictions, trace back to raw molecules and experimental sources, and screen for training-set nearest-neighbor copying.
  5. **Y-Scrambling Shortcut Audit on Anomalous Jumps**: Whenever gains exceed `2x` expectation or pierce the experimental noise ceiling, retrain the identical pipeline with shuffled training labels — if test performance fails to collapse to the mean floor baseline, a shortcut/leak exists -> `FAIL`.

## 2. Single-Command `exp-kit` Audit Receipt Issuance (Run After Full `PASS`)

Only after every item passes `PASS`, the coordinator runs `expkit record-audit` outside builder mode (`EXPKIT_AGENT=0`) — NEVER hand-craft audit JSON:

```bash
<EXPKIT_VENV>/bin/expkit record-audit \
  --project <project> \
  --gate <R2|R3|R4> \
  --repo <worktree_path> \
  --builder-session <builder_thread_id> \
  --auditor-model <cross_family_auditor_model> \
  --auditor-session <auditor_thread_id> \
  --inspect <prepare_and_eval_or_src_or_manifest_file> \
  --run-check "<verification_command>"
```

## 3. Training Pre-Flight & Mid-Flight Incident Audit

- **R3 Addition — Silent Pre-Flight Contracts, Crystal-Ball & Split Gates (`check_training_health.py`, `check_eval_integrity.py`)**: Before launching confirmatory training, run `check_training_health.py --mode preflight` with `--preflight-probes-json` and locked `--contract` (verifying A1-A4 silent contracts, storage, throughput, numeric health, and resume parity; `V1_DOWNGRADE_FORBIDDEN` blocks v1 under v2 contracts), run `check_training_health.py --mode early-check` on step 0-100 CB1-CB12 signals, and run `check_eval_integrity.py --mode split-gate` and `--mode lint-anti-cheat`. Persist the emitted `preflight_baseline_v1` artifact carrying `health_schema` and `probes_sha256`.
- **R4 Addition — Mid-Flight Incident Ledger, Fork Probes & Claim Promotion (`check_fork_probe.py`, `check_eval_integrity.py`)**: Inspect `tracks/TRACK_LEDGER.jsonl` for every `RUN_START`, `PROBE_RESULT`, `DEAD_END`, `INCIDENT`, and `INTERVENTION` row on the promoted `run_id`: confirm single active `CONFIRMATORY` `RUN_START`, rooted probe lineage within `fork_budget_pct <= 0.10` and `rollback_quota <= 2`, `--out-json` matching `check_fork_probe.py --mode {compare-forks,spike-triage}` verdicts (no annealing illusion, explicit `DEAD_END` closure), `recipe_sha256` continuity, zero `CONFIRMATORY` hot-patches (`SCIENTIFIC_CHANGE` requires `ABORT_AND_REFORK` + `invalidates_receipt`; `INFRA_EQUIVALENT` forbids patching), matched-control parity for any Class II `NUMERIC_STABILITY` patch (valid `equiv_evidence`, `<= 1` patch per `run_id`), and passing `check_eval_integrity.py --mode {claim-gate,holdout-audit}` receipts.
- **R3 Addition — Scaling-Scout Tournament Gate (`scaling-scout`, `check_scaling_ladder.py`)**: When `contract.json["scaling_tournament"]` is active, validate `tournament.jsonl` against frozen `SCALING_SCHEMAS_V1.json` via `check_scaling_ladder.py --mode fit-ladder` (and `--mode check-coord` for width/irrep/LR sweeps), verifying zero exit-1 gate failures and deterministic `scaling_verdict.json`.
  - Confirm `scaling_verdict.json` is stored outside `tracks/` and `phases/` and honors `TOURNAMENT_PLAYBOOK.md` cooldown, budget (`eval_gpu_hours <= 25%`), and continuous-metric rules.
  - For R3 `0.3x` Finalist A-vs-B promotion, confirm a passing `check_fork_probe.py --mode compare-forks` receipt (`"mode": "ablation"` mapping `val_loss -> loss`, and `"mode": "wsd"` for `val_loss` `kill_criteria` -> `R4_KILL_ESCALATION`).
