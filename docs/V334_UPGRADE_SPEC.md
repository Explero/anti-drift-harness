---
spec_schema: upgrade_spec_v1
title: anti-drift-harness v3.3.4 Draft Staging, Multi-Track Phase Cards, Upgrade SOP, and Flight Guard
target_release: v3.3.4
tier: 2
base_commit: fb944953463750efb0ac0417bbe53bacf280923f
status: IMPLEMENTED
layer1_unlock: false
spec_redteam_rounds: 3
spec_redteam_verdict: PASS
---

# `anti-drift-harness` `v3.3.4` Upgrade Spec

## GOAL
5 backward-compatible Layer-2 upgrades on `v3.3.3` (`fb944953463750efb0ac0417bbe53bacf280923f`), freezing Layer-1 hooks, `verify_runner.py`, `exp-kit/**`, & tight templates:
(1) `phases/drafts/*.md` staging; (2) 2-track cards (`track=<id>`), fence, multi-row `<!-- AUTO -->`, `tracks/TRACK_LEDGER.jsonl`; (3) Single-branch `dev/workspace`; (4) 5-stage `/upgrade` (`upgrade_spec_v1`+`check_upgrade_spec.py`); (5) Flight Guard (telemetry, ledger incidents, `/flight-guard`, `ml-chem.md` R3/R4).
- **Principle**: Harness governs **observability, pre-flight readiness, provenance, boundaries, and recovery eligibility -- NEVER hardcoded model-specific PyTorch optimization math** (QK-Norm, Z-loss, LR, `beta2` stay in model code / `EXPLORATORY` scouts).

## CONTEXT
- **Anchors** (`skills/gemini/handoff/scripts/extract_handoff_state.py`, 1,719L @`fb944953`):
  - `L22-34`: `HARD_MAX_LINES = 50`, `PHASE_CARD_HARD_MAX_LINES = 200`, `PHASE_CARD_HARD_MAX_BYTES = 32768`, `METADATA_RE` (`L285-289`, `PlanMarkdown.field()` `L291-297`, `card.duplicates()` `L299-300`); `L85-92`/`L145-172`: 7L `AUTO_BODY_PREFIXES`, `_locate_strict_auto_span()` (1 `Now:`+`| gpu01 |`).
  - `_check_live_card:341, _phase_files:379, _is_circular_doc_name:392, _is_circular_remote_target:399, _has_phase_component:418, _links_to_nested_governance:422, _is_verified_archived_card:482, _valid_receipt_evidence:620, _validate_claim_evidence:1050`.
  - `_parse_card_bindings:699` (`L715` strips `@v|carry:v|card=|deps=` pre-`[~]`), `_check_card_lifecycle:748` (`<= 1` card `L779-781`, rejects `phases/drafts/` `L759-765`, `plan["untracked_card"]` `L809`).
  - `L892-896, _git_dirty:947, _build_auto_lines:953, lint_or_boot:1139` (`local_row_idx:1207`), `write_auto_in_place:1293` (`L1323-1326` `zip(auto_lines, endings, strict=True)`), `main:1552` (`computed_next` `L1697`).
- **Pins & Contracts**:
  - `test_v333_evidence_git_and_r3_parity.py:220-285`: FROZEN SHA-256 (`runtime_guard.py`/`protected_paths.py`, Frozen), `ml-chem.md` R3 (`L233-234`: `len(rows) == 6` in `### R3 `..`### R4 `, no FM, 0 CJK/BOM), `0` bare `assert`, 0 CJK, 0 drive paths.
  - Frozen: `rules/GEMINI.template.md` (3,966/4,000), `rules/AGENTS.template.md` (3,953/4,000), `skills/gemini/kickoff/SKILL.md` (4,168/4,187, 40/55L), `skills/gemini/redteam/SKILL.md` (3,797/3,850, 38/40L).
  - `rules/PHASE_CONTRACT.template.md` (`test_two_layer_plan.py:580-600`, `test_v33_slim.py:322-345`): <=60L, H2s `(GOAL, CONTEXT, OUTPUT, BOUNDARY, VERIFY)`, no `### Surprises & Discoveries`, needs `PROGRESS.md, DONE, INCOMPLETE, BLOCKED, --verify-blocked, phases/completed/, verify_exit_code, verify_evidence`.
- **Ref Workspaces**: Parity `$env:REF_WORKSPACES` (0 edits on 1-track).

## OUTPUT
1. **Draft Staging (`phases/drafts/*.md`, Option 1A Hardened)** (`skills/gemini/handoff/scripts/extract_handoff_state.py`; default `PHASE_CARD_LIFECYCLE_ERROR`):
  - Scan `phases/` & `phases/drafts/` (`os.scandir()`+`_is_link_or_reparse()`): reject link/junction `phases/drafts`, nested symlink subdir, broken link, draft `st_nlink != 1`, failed `_has_safe_uncollapsed_path()`, `path.resolve() != path`, or nested subpath.
  - Direct `phases/drafts/*.md` (`len(rel.parts) == 3`, `rel.parts[1] == "drafts"`): excluded from `live_cards`/`indexed` & `auto2` detection (keeps `legacy`).
  - `schema2`/auto2: `status: DRAFT`, 0 dup metadata, no CI basename clash (live/archived/draft/`[x]`); `MAX_DRAFT_CARDS = 2` (`DRAFT_CARD_LIMIT_EXCEEDED`); `DRAFT_CARD_HARD_MAX_LINES = 120`, `DRAFT_CARD_HARD_MAX_BYTES = 24576` (`PHASE_CARD_TOO_LONG`). Non-active; no `VERIFY` fence until promoted to `phases/<card>.md`.
  - Opt `expires_after_step: <step_id>` (`^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$`): check `"expires_after_step" in card.metadata` first (reject bad/0 matches, no vacuous `all([]) == True`); exact token (`body.split()[0] == step_id`, not `S1`->`S10`). Emit `EXPIRED_DRAFT_ERROR` when all matches are [x] (archived in `phases/{completed,archived}/` if `card=` bound; auto2 sans card= done) or [~].
  - `_has_phase_component:418, _links_to_nested_governance:422, _is_circular_remote_target:399, _valid_receipt_evidence:620` block `phases/drafts/*.md` (+aliases) as `CIRCULAR_CLAIM_EVIDENCE`/`UNVERIFIED_COMPLETED_PHASE_CARD`. Non-fatal `STAGED_DRAFT_NOTICE: phases/drafts/<name>.md (read-only staging; do not ingest into cold-boot)` on `--lint`/`--boot`.
2. **Opt-In Multi-Track Cards (`track=<id>`)** (`extract_handoff_state.py`; default `PHASE_CARD_LIFECYCLE_ERROR`):
  - **Single-Track Default**: 0 open `track=<id>` -> byte-for-byte `v3.3.3` (`<= 1` card==`first_card`, 10L `<!-- AUTO -->`, `NEXT_PHASE_CARD_REQUIRED`, `deps=`/`"model" in deps_tokens`, unchanged `--gpu01-info`). Reject live card with `track:` + 0 tagged open steps.
  - **Checklist & Frontmatter**: `track=<id>` (`(?<!\w)track=(\S*)`, ASCII `^[a-z][a-z0-9_-]{0,23}$`; bad/dup->`INVALID_TRACK_ID`). Tagged open step needs card= (`MISSING_STEP_CARD_BINDING`); reject `track=` in legacy. Strip `track=\S+` at `_parse_card_bindings:715` ([~] reason kept). Add 7 keys to `METADATA_RE` (`L31-34`): `track, track_class, spine_invariant_impact, write_scope, remote_worktree, expires_after_step, max_delegations`; check `"key" in card.metadata` BEFORE `card.field(...)` (bad present values fail closed).
  - **State Machine & Ceiling**: `MAX_ACTIVE_TRACKS = 2` (`<= 1 CONFIRMATORY` + `<= 1 EXPLORATORY`). Reject `> 2` tracks, mixed tagged/untagged, shared card= (CI), bad `track_class`, `>= 2 EXPLORATORY`; `>= 2` CONFIRMATORY/omitted->`MULTIPLE_CONFIRMATORY_TRACKS`. Tagged `K == 1` with live card for `t`: `Now:` uses `t`'s first open step (not `active_open[0]`); emit `NEXT_PHASE_CARD_REQUIRED` per open track sans live card (`K == 0`/K==1).
  - **Spawn-Time Fence (Option A Hardened, `K == 1` & `K == 2`)**:
    - (a) Each live card sets `track: <id>` for distinct open track==`first_card_by_track[track_id]`.
    - (b) `write_scope`: CSV, strip outer spaces & `<= 1` trailing `/`; reject empty, `., .., \, ~, :, *, ?, [, ], //`, leading `/`, trailing `.`/space/seg, `WINDOWS_DEVICE_RE`. Block spine dirs (`.git, locked, phases, tracks, prepare_and_eval`) & exact/nested basenames (`01_*_Master_Plan.md` via `MASTER_PLAN_NAME_RE`, `00_SESSION_HANDOFF.md, AGENTS.md, CLAUDE.md, GEMINI.md, contract.json, data.sha256, split_manifest.json, DATASET_CARD.md, TRACK_LEDGER.jsonl`). Pairwise containment via **casefolded segment tuples** (`parts_a[:len(parts_b)] == parts_b` or vice versa). Check if set; req on all EXPLORATORY & BOTH cards at `K == 2` (`TRACK_BOUNDARY_OVERLAP`).
    - (c) `remote_worktree`: ASCII `^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$` + `.casefold()` rejecting `refs/heads/*, head, main, master, dev/workspace, release/*, .., //, .lock`, leading/trailing `/`. Check if set; distinct non-empty on BOTH cards at `K == 2` (`TRACK_WORKTREE_COLLISION`).
    - (d) All EXPLORATORY cards need `spine_invariant_impact: NONE` (`EXPLORATORY_SPINE_IMPACT_FORBIDDEN`) & `max_delegations` `^[1-9][0-9]*$` (`MISSING_SCOUT_BUDGET`). `EXPLORATORY -> CONFIRMATORY` or non-NONE impact needs Red-Team gate + `plan_version` bump on spine-anchor change.
  - **Multi-Row `<!-- AUTO -->`, Lint/Boot & Fixes**:
    - CLI: `--gpu01-info` `default=None` (`"N/A-local-only"` if `K <= 1` & omitted). Repeatable `--track-remote <track_id>=<gpu01_info>` in `--write-auto` & stdout `render_auto_block()`; `split("=", 1)` (reject sans `=`) + `_validate_gpu01_cli()` (`GPU01_INFO_RE`->`INVALID_GPU01_INFO`/`INVALID_TRACK_REMOTE`) pre-write/stdout. Reject `--track-remote` on `K <= 1`, `--init`, `--lint`, `--boot`, with `--gpu01-info`, or missing/dup/unknown tracks (`INVALID_TRACK_REMOTE`).
    - Render (K==2, Master Plan open order): `Now [<track_id>]: - [ ] <step>` (`mode=STUCK`: `Now [<track_id>]: - [ ] BLOCKED: plan revision / PI triage required (STUCK mode)`/track, 12L invariant) & `| gpu01 (<track_id>) | <info> | - | - |`, baton `<= HARD_MAX_LINES` (50). `len(live_cards) <= 1` keeps 10L layout.
    - Self-contained `--lint`/`--boot`: `_locate_strict_auto_span()` validates 10L 1-track or 12L 2-track schema & ordered track-ID match (`Now [<track_id>]:` vs `| gpu01 (<track_id>) |`, else `CORRUPTED_AUTO_BLOCK`). Parse `| gpu01 (<track_id>) | <info> | - | - |` sans `--track-remote`, checking `<info>` via `GPU01_INFO_RE` (`UNPROBED_GPU01_STATE`). Stdout: `gpu01_expect='<t1>=<info1>; <t2>=<info2>'`, `computed_next='[<t1>] <step1> | [<t2>] <step2>'` (`plan["computed_now"]`, `L1697`). `1 <-> 2` or `2 <-> 2` drift (`(a, b)` vs `(a, c)`)->`STALE_OR_TAMPERED_AUTO_BLOCK` cleanly (no `ValueError`/`IndexError`/`KeyError`).
    - Dynamic `| local (` anchor (`local_row_idx:1207`): apply `valid_anchor` HEAD sub ONLY if `len(auto_lines) == len(expected_auto_lines)` & same `| local (` index.
    - `plan["untracked_card"]`->`plan["untracked_cards"]: list[str]` (keep scalar); `str | Sequence[str] | None` in `_git_dirty:947`/`_require_clean_worktree`. Replace `write_auto_in_place:1323-1326` `zip(..., strict=True)` with dominant-EOL (`\r\n`/`\r`/`\n`), keeping BOM & post-`<!-- /AUTO -->` tail across `1 <-> 2`.
  - **Track Ledger (`tracks/TRACK_LEDGER.jsonl`) & Anti-Circular Guard** (default `INVALID_TRACK_LEDGER`):
    - If `os.path.lexists(root / "tracks")` or `os.path.lexists(root / "tracks" / "TRACK_LEDGER.jsonl")`: reject link/junction/reparse (`_is_link_or_reparse`), failed `_has_safe_uncollapsed_path()`, non-dir `tracks/`/non-regular ledger, or regular ledger `st_nlink != 1` (file only, not POSIX dir `st_nlink >= 2`).
    - In `inspect_plan()` (all modes) if ledger exists: UTF-8, reject `_no_dups` & non-dict lines; non-empty stripped `str` for `what, reason, timing, spine_invariant_impact`; `isinstance(val, str)` on enums (`classification` in `{"EXPLORATORY", "CONFIRMATORY"}`); opt `plan_version` via `^v?(\d+)\.(\d+)$` (strip `"v"`, `L854`) as `(int(major), int(minor))`, needing `plan["plan_version"] is not None` & `(entry_maj, entry_min) <= (cur_maj, cur_min)` (req for `classification == "CONFIRMATORY"` & `spine_invariant_impact != "NONE"`; blocks future/unbumped, keeps history); EXPLORATORY needs `spine_invariant_impact == "NONE"` (`EXPLORATORY_SPINE_IMPACT_FORBIDDEN`); opt `invalidates_receipt`: `None`, non-empty stripped `str`, or non-empty `list[str]` of same.
    - Block `tracks/` & `TRACK_LEDGER.jsonl` (local/remote aliases/hardlinks/links/junctions) as `CIRCULAR_CLAIM_EVIDENCE` & bad `verify_evidence:` (`UNVERIFIED_COMPLETED_PHASE_CARD`).
3. **Local Git**: Single-branch `dev/workspace`; parallel code in `gpu01` `exp/*` or Layer-1 transient worktrees.
4. **5-Stage Upgrade Pipeline (`/upgrade` + `upgrade_spec_v1`)**:
  - `skills/gemini/upgrade/SKILL.md` (`<= 3,500`c, 0 CJK/BOM, LF, `disable-model-invocation: true`): 3-Tier Ladder (0/1/2), 5-Stage Pipeline (Research->Spec->Red-Team <=3r->Worktree RED->GREEN->Review+Tier-3), 5 Anti-Drift Barriers.
  - `rules/UPGRADE_SPEC.template.md` (`<= 60`L, 0 CJK/BOM, LF): `upgrade_spec_v1` FM + 5 H2s (`GOAL, CONTEXT, OUTPUT, BOUNDARY, VERIFY`).
  - `skills/gemini/upgrade/scripts/check_upgrade_spec.py` (stdlib, `0` bare `assert`, 0 CJK, 0 personal paths):
    - FM (`spec_schema: upgrade_spec_v1`, non-empty `title`/`target_release`, `tier` in `{0,1,2}`, 40-hex `base_commit`, `status` in `{DRAFT,SPEC_REVIEW,APPROVED,IMPLEMENTED,SUPERSEDED}`, `layer1_unlock` in `{true,false}`, `0 <= spec_redteam_rounds <= 3`, `spec_redteam_verdict` in `{PENDING,PASS,PASS_WITH_NOTES,STUCK}`, 0 dup keys), caps (`<= 200`L, `<= 32768`B, 0 CJK/BOM, LF), 5 H2s, `### Threat Model & Non-Goals`, non-placeholder `FAIL_TO_PASS` (`>= 1` pos+neg)+fence, `layer1_unlock: false` (no `local-guard/hooks/**` in Allowed; `runtime_guard.py`+`protected_paths.py` in Frozen).
    - Path regex `` ^-\s+`([^`]+)` `` (ignores notes), `/**` glob, Allowed/Frozen disjoint; `--require-approved` (`status` in `{APPROVED,IMPLEMENTED}`, `spec_redteam_verdict` in `{PASS,PASS_WITH_NOTES}`, `1 <= spec_redteam_rounds <= 3`).
    - `--check-diff-scope <base_sha> [--repo <dir>]`: committed (`git diff --name-only <base>..HEAD`), dirty (`git diff --name-only <base>`), untracked (`git ls-files --others --exclude-standard`) in Allowed \ Frozen.
    - `--check-live-parity --target-root <dir> [--target-root <dir> ...] [--hooks-root <dir> ...] [--repo <dir>]`: `>= 1` `--target-root`; maps `skills/gemini/<skill>/scripts/*.py`->`<target-root>/skills/<skill>/scripts/*.py` (drop `gemini/`, covers `check_training_health.py`) & `local-guard/hooks/{runtime_guard,protected_paths,baseline_anchor}.py`->`<hooks-root>/<name>.py`; fail-closed on missing/SHA-256 drift.
  - `docs/CONTROL_PLANE_UPGRADE_SOP.md`, `docs/V334_UPGRADE_SPEC.md`, `skills/gemini/handoff/SKILL.md`, `rules/PHASE_CONTRACT.template.md` (`<= 60`L, 5 H2s, `test_v33_slim.py:322-345` tokens). Keep `docs/PROJECT_OVERVIEW.md` untracked/non-OSS.
  - RED tests (`0` bare `assert`, 0 CJK): `skills/gemini/handoff/tests/test_v334_parallel_tracks.py`, `skills/gemini/upgrade/tests/test_check_upgrade_spec.py`, `skills/gemini/flight-guard/tests/test_check_training_health.py`.
5. **Flight Guard (Mid-Flight Training Telemetry & Incident Governance)**:
  - **5A. Ledger `INCIDENT`/`INTERVENTION`** (Item 2 in `inspect_plan()`, all modes; `isinstance(val, str)` guard; default `INVALID_TRACK_LEDGER`):
    - Opt `event_type` (default `"TRACK_EVENT"`; `{"TRACK_EVENT","INCIDENT","INTERVENTION"}`). `TRACK_EVENT` (explicit/omitted): reject incident keys (`intervention_class, run_id, checkpoint_step, action, recipe_sha256, equiv_evidence, resume_parity_evidence`). Reject `event_type == "INTERVENTION"`+`action == "LOG_ONLY"`.
    - `INCIDENT`/`INTERVENTION` req: `intervention_class` in `{"INFRA_EQUIVALENT","NUMERIC_STABILITY","SCIENTIFIC_CHANGE"}` (unproven fails up I->II->III), `run_id` (`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`), `checkpoint_step` (`type is int and >= 0`, no bool), `action` in `{"LOG_ONLY","RESUME_SAME_ARM","PATCH_WITH_EQUIV_CHECK","ABORT_AND_REFORK"}`, `recipe_sha256` (`^[0-9a-f]{64}$`); opt `equiv_evidence`/`resume_parity_evidence` (non-`None`: non-empty `str`, `val == val.strip()`, passes `_valid_receipt_evidence()`, rejecting circular docs/`phases/`/`tracks/`/`TRACK_LEDGER.jsonl`/missing/bad receipts).
    - Anti-Cheating & Per-`run_id` (file order; `[H]`=`CONFIRMATORY_HOTPATCH_FORBIDDEN`): (i) CONFIRMATORY+SCIENTIFIC_CHANGE: `action in {"RESUME_SAME_ARM","PATCH_WITH_EQUIV_CHECK"}` `[H]`; ABORT_AND_REFORK needs non-empty `invalidates_receipt` (else `INVALID_TRACK_LEDGER`), step-0 fresh arm; (ii) CONFIRMATORY+NUMERIC_STABILITY: `action == "RESUME_SAME_ARM"` `[H]` (unchanged=INFRA_EQUIVALENT); PATCH_WITH_EQUIV_CHECK needs valid `equiv_evidence` & (`spine_invariant_impact == "NONE"` or valid `plan_version <= current`), cap <=1 PATCH_WITH_EQUIV_CHECK/run_id on CONFIRMATORY (INCIDENT(LOG_ONLY)+INTERVENTION(PATCH_WITH_EQUIV_CHECK) valid; >=2 `[H]`); (iii) INFRA_EQUIVALENT: `spine_invariant_impact == "NONE"`, reject `action == "PATCH_WITH_EQUIV_CHECK"` (`[H]`/`INVALID_TRACK_LEDGER` on EXPLORATORY; patches MUST be NUMERIC_STABILITY/SCIENTIFIC_CHANGE), allows RESUME_SAME_ARM sans `plan_version` bump (`/tmp`->ZFS/NVMe, `--exclude`, DataLoader, async ckpt); (iv) Per `run_id`: immutable `classification`; `active_recipe_sha` (init 1st row, updated ONLY by valid PATCH_WITH_EQUIV_CHECK; RESUME_SAME_ARM with `recipe_sha256 != active_recipe_sha`->`[H]`/`INVALID_TRACK_LEDGER` on EXPLORATORY); post-ABORT_AND_REFORK bans later RESUME_SAME_ARM/PATCH_WITH_EQUIV_CHECK (`[H]`/`INVALID_TRACK_LEDGER`).
  - **5B. Stdlib Gatekeeper** (`skills/gemini/flight-guard/scripts/check_training_health.py`, `skills/gemini/flight-guard/SKILL.md`, `skills/gemini/flight-guard/tests/test_check_training_health.py`):
    - Stdlib, `0` bare `assert`, 0 CJK/BOM/non-ASCII, LF, 0 personal paths, `python -B -O` safe, `verify_runner.py`-wrappable (0 edits). CLI bounds (`math.isfinite()` on floats): finite `min_scratch_gb > 0`, finite `0 < max_data_wait <= 1`, finite `parity_tol >= 0`, int `max_resumes >= 0` (else 2; rejects `--parity-tol`/`--min-scratch-gb` inf/nan).
    - Strict JSON loader (`--health, --baseline, --resume-parity-json`): regular file, non-link/reparse, `st_nlink == 1`, UTF-8, `_no_dups`; floats need `type(v) in (int, float)` (no bool) & `math.isfinite(v)` (else 2), EXCEPT `loss_curr` also permits non-finite float (`NaN`/`Infinity`/`-Infinity`) or casefolded `str` in `{"nan","+nan","-nan","inf","+inf","-inf","infinity","+infinity","-infinity"}` (other str->2; non-finite->1 preflight Gate 3, 30 `NONFINITE_LOSS_ABORT` monitor).
    - Shared `_is_unsafe_output_dir(path_str)` (preflight 1, monitor 20): canonical forward-slash abs POSIX `/...` (not `//...`) or Windows `[A-Za-z]:/...`; reject NUL, `\`, `~`, `$VAR`/`${VAR}`/`%VAR%`, `C:rel`, empty/`.`/`..` segs; ephemeral roots by **casefolded segment-tuple prefixes**: `/tmp, /var/tmp, /dev/shm, /scratch, /private/tmp, /private/var/tmp, [a-z]:/temp, [a-z]:/windows/temp` + non-empty normalized abs env vars (`TMPDIR, SCRATCH_DIR, TEMP, TMP`) with `len(parts) >= 2`.
    - Schemas: `training_health_v1`: `schema` (`"training_health_v1"`), `run_id` (5A regex), `recipe_sha256` (64-hex), `output_dir` (non-empty str); `int>=0` (no bool): `step, nonfinite_steps_total, nonfinite_consec_steps, spike_persist_steps, spike_count_1k, grad_spike_consec_steps, resume_count`; `>0`: `step_ms_p50, est_ckpt_gb, ckpt_interval_sec`; `[0,1]`: `data_wait_frac, goodput_frac`; `>=0`: `loss_mad, grad_norm_curr, grad_norm_p95, scratch_free_gb, ckpt_age_sec`; `loss_curr`; `loss_median` (finite `int|float`, no bool); `scaler_scale` (`None` or `>=0`). `preflight_baseline_v1`: `schema` (`"preflight_baseline_v1"`), `run_id` (5A), `recipe_sha256` (64-hex), `baseline_step_ms_p50 > 0`, `output_dir`.
    - `--mode preflight --health <json> --out-baseline <json> [--min-scratch-gb 50.0] [--max-data-wait 0.30] [--resume-parity-json <json>] [--parity-tol 1e-6]` (0+atomic `preflight_baseline_v1`; no write on 1/2; reject link/reparse/`st_nlink > 1` target pre-temp+`os.replace()`): (1) Storage: `not _is_unsafe_output_dir(output_dir)` & `scratch_free_gb >= max(min_scratch_gb, 3.0 * est_ckpt_gb)`; (2) Throughput: `data_wait_frac <= max_data_wait` (`step_ms_p50 > 0` schema->2); (3) Numeric: finite `loss_curr`, `nonfinite_steps_total == 0`, `nonfinite_consec_steps == 0`, `scaler_scale is None or scaler_scale > 1.0`; (4) Parity (`--resume-parity-json`, `10 == 5 + 5`): schema->2 (bad types, empty `list`, `bool`/empty-str batch IDs, `*_err < 0`, bad opt `run_id`/`recipe_sha256`); gate->1 (`continuous_batch_ids != resumed_batch_ids`, `lr_abs_err > 1e-12`, `loss_rel_err > parity_tol`, `grad_norm_rel_err > parity_tol`, opt `run_id`/`recipe_sha256 != --health`).
    - `--mode monitor --health <json> --baseline <json> [--max-resumes 3]`: `health.run_id == baseline.run_id` (else 2); non-finite `loss_curr` (float/9-set str) short-circuits `z`/`r` arithmetic -> 30 `NONFINITE_LOSS_ABORT` before `SEVERE_SPIKE_ABORT` (no `str`-`float` `TypeError`); else `z = (loss_curr - loss_median) / (1.4826 * loss_mad + 1e-8)`, `r = (loss_curr / loss_median) if loss_median > 1e-8 else None`, `severe = (r is not None and r >= 5.0) or z >= 10.0`, `moderate = (r is not None and r >= 1.5) or z >= 5.0`, `step_ratio = step_ms_p50 / baseline_step_ms_p50`; <15L summary, top code, `30 > 20 > 10 > 0` (bad JSON/schema/link->2): 30 (`HARD_ABORT_OR_INVALIDATED`): `recipe_sha256 != baseline.recipe_sha256` (`RECIPE_DRIFT_ON_RESUME`), `resume_count > max_resumes` (`MAX_RESUMES_EXCEEDED`), `nonfinite_consec_steps >= 3` (`NONFINITE_LOSS_ABORT`), `severe and spike_persist_steps >= 10` (`SEVERE_SPIKE_ABORT`), `scaler_scale is not None and scaler_scale <= 1.0` (`SCALER_COLLAPSE_ABORT`), `ckpt_age_sec > max(3.0 * ckpt_interval_sec, 1800.0)` (`STALE_HEARTBEAT_ABORT`); 20 (`TRIAGE_REQUIRED`): `(moderate and spike_persist_steps >= 20) or spike_count_1k >= 3` (`LOSS_SPIKE_TRIAGE`), `grad_norm_p95 > 0 and grad_norm_curr > 10.0 * grad_norm_p95 and grad_spike_consec_steps >= 5` (`GRAD_EXPLOSION_TRIAGE`), `step_ratio > 2.0` or `goodput_frac < 0.65` (`SLOWDOWN_TRIAGE`), `scratch_free_gb < 2.0 * est_ckpt_gb` or `_is_unsafe_output_dir(output_dir)` (`DISK_HEADROOM_TRIAGE`); 10 (`WARN_WATCH`, KILL FORBIDDEN): `moderate and spike_persist_steps < 20` (`TRANSIENT_SPIKE_WARN`), `1.5 < step_ratio <= 2.0` or `data_wait_frac > 0.30` (`SLOWDOWN_WARN`); 0 (`HEALTHY`).
    - `skills/gemini/flight-guard/SKILL.md` (<=3,000c, 0 CJK/BOM, LF, `disable-model-invocation: true`): 4 Pre-Flight gates, `training_health_v1`, 3-Tier Taxonomy, anti-panic/anti-boiling-frog/anti-polling, <10m ladder (`data_wait_pct, torch.profiler, nvidia-smi` throttle/ECC, PaLM rollback+skip, FP32 attn/softmax, `beta2=0.95`/ZClip/QK-Norm/Z-loss Class III scouts).
  - **5C. ML-Chem Red-Team & Handoff**:
    - `skills/gemini/redteam/profiles/ml-chem.md`: add `## 3. Training Pre-Flight & Mid-Flight Incident Audit` **AFTER `### R4` & `## 2.`** (0 new `|`-table in `### R3 `..`### R4 `, `test_v333_evidence_git_and_r3_parity.py:233-234` `len(rows) == 6`; no FM, 0 CJK/BOM): R3->4 Pre-Flight gates; R4->ledger+`recipe_sha256`+Class II matched-control parity.
    - `skills/gemini/handoff/SKILL.md`: 2L pointer (`INCIDENT`/`INTERVENTION` ledger & `/flight-guard`).

## BOUNDARY
### Allowed Edit Paths
- `skills/gemini/handoff/scripts/extract_handoff_state.py`
- `skills/gemini/handoff/SKILL.md`
- `skills/gemini/handoff/tests/test_v334_parallel_tracks.py`
- `skills/gemini/upgrade/SKILL.md`
- `skills/gemini/upgrade/scripts/check_upgrade_spec.py`
- `skills/gemini/upgrade/tests/test_check_upgrade_spec.py`
- `skills/gemini/flight-guard/SKILL.md`
- `skills/gemini/flight-guard/scripts/check_training_health.py`
- `skills/gemini/flight-guard/tests/test_check_training_health.py`
- `skills/gemini/redteam/profiles/ml-chem.md`
- `rules/PHASE_CONTRACT.template.md`
- `rules/UPGRADE_SPEC.template.md`
- `docs/CONTROL_PLANE_UPGRADE_SOP.md`
- `docs/V334_UPGRADE_SPEC.md`

### Frozen Paths
- `local-guard/hooks/runtime_guard.py` (SHA-256 `80ae1242822539c3ad15277d3a8ff6b41d5084333de195f499f08005eb3155b3`)
- `local-guard/hooks/protected_paths.py` (SHA-256 `99edd1024a2e821a97e830751f12e26c656827172db64c86edec527fda342cc3`)
- `local-guard/hooks/baseline_anchor.py`
- `skills/gemini/handoff/scripts/verify_runner.py`
- `rules/GEMINI.template.md`
- `rules/AGENTS.template.md`
- `skills/gemini/kickoff/SKILL.md`
- `skills/gemini/kickoff/profiles/**`
- `skills/gemini/redteam/SKILL.md`
- `skills/gemini/redteam/profiles/software.md`
- `skills/gemini/redteam/profiles/ai-agent.md`
- `exp-kit/**`
- `local-guard/hooks/tests/**`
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
- **Threats**: (1) Draft smuggling (link/junction/hardlink `phases/drafts/`, active status, circular claims, backlog); (2) Dual-confirmatory drift, silent EXPLORATORY spine mutation, bad metadata defaulting; (3) Overlapping `write_scope`/shared `remote_worktree`; (4) [~] bypass via `track=<id>`; (5) Self-certification/link spoofing via `tracks/TRACK_LEDGER.jsonl`; (6) Upgrade mutating Layer-1/frozen templates or personal-path leak; (7) Confirmatory hot-patching (SCIENTIFIC_CHANGE/NUMERIC_STABILITY resume, INFRA_EQUIVALENT patch, 2nd patch, zombie resume), `recipe_sha256` drift, ephemeral scratch, panic-killing blips, boiling-frog slowdown.
- **Non-Goals**: No OS sandboxing/offline SSH; append-only ledger is Git/review convention; no `MAX_ACTIVE_TRACKS > 2`; no multi-branch local workspaces; no Layer-1 (`layer1_unlock: false`), `verify_runner.py`, `exp-kit/**`, or frozen template edits; NEVER hardcode PyTorch math (QK-Norm, Z-loss, LR, `beta2`) in control plane.

### Execution & Worktree Constraints
- `MAIN_BRANCH_PROTECTED` blocks `main`; MUST use worktree (`feat/v334-parallel-tracks`) via `isolation: "worktree"` or `git -C <REPO_ROOT> worktree add -b feat/v334-parallel-tracks <WT_PATH> fb944953463750efb0ac0417bbe53bacf280923f`.
- RED `test(...)`->GREEN `feat(...)`, review (<=3r), Tier-3 sign-off pre-`--ff-only` merge & dual live sync (no auto-push).
- **3-State Exit**: `DONE` (`VERIFY_RECEIPT.json`), `INCOMPLETE` (`PROGRESS.json`), `BLOCKED` (`BLOCKED.json`, `verify_runner.py --verify-blocked`).

## VERIFY
### `FAIL_TO_PASS` RED->GREEN Test Matrix

| ID | Target & Probe (Positive + Negative / Abuse Bypass) | Expected Verdict |
| --- | --- | --- |
| T01 | Valid `phases/drafts/Phase_2_DRAFT.md` (`status: DRAFT`, `<= 120`L/`<= 24`KiB) in schema2/legacy (keeps legacy) | PASS+`STAGED_DRAFT_NOTICE` (schema2); legacy ok |
| T02 | Draft: bad status, 3rd draft, `> 120`L/`> 24`KiB, subdir, link/junction dir/file, broken link, `st_nlink > 1`, clash | Reject (`PHASE_CARD_LIFECYCLE_ERROR`/`DRAFT_CARD_LIMIT_EXCEEDED`/`PHASE_CARD_TOO_LONG`) |
| T03 | Draft `expires_after_step: S1` vs `S10` (exact), 0-match, bad key, pre/post `S1` [x]/[~]/auto2 [x] | Reject 0-match/bad (`PHASE_CARD_LIFECYCLE_ERROR`); S10 keeps S1; `EXPIRED_DRAFT_ERROR` on close |
| T04 | Claim/archived `verify_evidence:` citing `phases/drafts/*.md`/`tracks/TRACK_LEDGER.jsonl` (local/remote/hardlink/link/junction) | Reject (`CIRCULAR_CLAIM_EVIDENCE`/`UNVERIFIED_COMPLETED_PHASE_CARD`) |
| T05 | Untagged 1-track (0 `track=` steps) vs `v3.3.3` | Byte-for-byte identical AUTO, notices, exits |
| T06 | Multi-track: bad `track=`, >2 tracks, shared card=, `track=` sans card=/legacy, mixed, 2 CONFIRMATORY, 2 EXPLORATORY, bad keys, `[~] S1 @v1.0 track=foo` | Reject (`INVALID_TRACK_ID`/`MISSING_STEP_CARD_BINDING`/`PHASE_CARD_LIFECYCLE_ERROR`/`MULTIPLE_CONFIRMATORY_TRACKS`/`INVALID_SUPERSEDED_STEP`) |
| T07 | Fence (K=1/2): overlap (`Models/A`/`models/a`), disjoint (`src/app`/`src/app2`), spine (`.git, tracks, contract.json`), `remote_worktree` (`refs/heads/x, Main, .lock`, dup), EXPLORATORY spine/budget | PASS disjoint; reject (`TRACK_BOUNDARY_OVERLAP`/`TRACK_WORKTREE_COLLISION`/`EXPLORATORY_SPINE_IMPACT_FORBIDDEN`/`MISSING_SCOUT_BUDGET`) |
| T08 | 2-track round-trip (`--write-auto --track-remote`, `render_auto_block`, `--lint`/`--boot`, `mode=STUCK`, CLI conflicts, bad `--track-remote` sans =/`<gpu01_info>`, `1 <-> 2`/`2 <-> 2` drift+CRLF/BOM/tail, K=1 Now:+`NEXT_PHASE_CARD_REQUIRED`, `untracked_cards`) | PASS (`gpu01_expect, computed_next`, BOM/tail); reject CLI/payload (`INVALID_TRACK_REMOTE`/`INVALID_GPU01_INFO`) pre-write; drift->`STALE_OR_TAMPERED_AUTO_BLOCK` |
| T09 | `tracks/TRACK_LEDGER.jsonl`: valid/hist `plan_version` (1.1 on 1.2) vs future/unbumped (1.1 on 1.0), dup keys, bad types, CONFIRMATORY non-NONE sans `plan_version`, EXPLORATORY non-NONE, link/junction/hardlink | PASS valid/hist; reject future/bad/linked (`INVALID_TRACK_LEDGER`/`EXPLORATORY_SPINE_IMPACT_FORBIDDEN`) |
| T10 | `check_upgrade_spec.py` on `docs/V334_UPGRADE_SPEC.md`, enum/cap/CJK/BOM/table mutations, `--require-approved`, `--check-diff-scope` (committed+dirty+untracked), `--check-live-parity --target-root --hooks-root`, `upgrade/SKILL.md` (<=3,500c), `PHASE_CONTRACT.template.md` (<=60L) | PASS valid; reject neg/drift/missing-target (non-zero) |
| T11 | Ledger INCIDENT/INTERVENTION: valid INFRA_EQUIVALENT, INCIDENT(LOG_ONLY)+INTERVENTION(PATCH_WITH_EQUIV_CHECK), SCIENTIFIC_CHANGE ABORT_AND_REFORK+`invalidates_receipt` vs stray TRACK_EVENT keys, INTERVENTION+LOG_ONLY, INFRA_EQUIVALENT+PATCH_WITH_EQUIV_CHECK, NUMERIC_STABILITY+RESUME_SAME_ARM, 2nd patch, `recipe_sha256` drift on RESUME_SAME_ARM, zombie resume, `classification` flip, `val != val.strip()`, unhashable enum, SCIENTIFIC_CHANGE hotpatch | PASS valid; reject (`INVALID_TRACK_LEDGER`/`CONFIRMATORY_HOTPATCH_FORBIDDEN`) |
| T12 | `check_training_health.py` preflight (4 gates, `scaler_scale > 1.0`, atomic `preflight_baseline_v1`, `_is_unsafe_output_dir`+`/tmpfs_archive` pass, parity 1 vs 2, CLI bounds+`--parity-tol inf/nan`) & monitor (`30 > 20 > 10 > 0`, `loss_median < 0` spikes, `spike_persist_steps` `19 -> 20`, `run_id` mismatch, NaN/Inf short-circuit, bad schema/dup/link->2), `flight-guard/SKILL.md` (<=3,000c), `ml-chem.md` R3 6-row | PASS exits 0/1/2/10/20/30 & <15L; `flight-guard/SKILL.md` & `ml-chem.md` ok |

### Verification Commands (Worktree, `-B` & `-B -O`)

```powershell
$py=if($env:PY_EXE){$env:PY_EXE}else{"python"}; $ruff=if($env:RUFF_EXE){$env:RUFF_EXE}else{"ruff"}
$g="skills/gemini"; $lh="local-guard/hooks"; $cx="skills/codex/project-handoff"
$sc="$g/upgrade/scripts/check_upgrade_spec.py"; $eh="$g/handoff/scripts/extract_handoff_state.py"
foreach ($f in @("-B","-B -O")) {
  $pf = $f.Split(" ")
  & $py @pf -m pytest -p no:cacheprovider -q $lh/tests $g/handoff/tests $g/pin/tests $g/upgrade/tests $g/flight-guard/tests $cx/tests
  if ($LASTEXITCODE -ne 0) { throw "pytest $f" }
  foreach ($s in @("$lh/tests/test_runtime_guard.py","$lh/tests/test_baseline_anchor.py","$cx/tests/test_compaction_reminder.py")) {
    & $py @pf $s; if ($LASTEXITCODE -ne 0) { throw "$s $f" }
  }
}
& $ruff check --no-cache $lh $g/handoff/scripts $g/handoff/tests/test_v334_parallel_tracks.py $g/pin/scripts $g/upgrade/scripts $g/upgrade/tests $g/flight-guard/scripts $g/flight-guard/tests $cx/scripts exp-kit
if ($LASTEXITCODE -ne 0) { throw "ruff" }
& $py -B -c "import ast,hashlib,pathlib,sys; h=[f'{p}:{n.lineno}' for r in ('local-guard','skills','templates','exp-kit/src') for p in pathlib.Path(r).rglob('*.py') if '__pycache__' not in p.parts for n in ast.walk(ast.parse(p.read_text(encoding='utf-8'),str(p))) if isinstance(n,ast.Assert)]; rg=hashlib.sha256(pathlib.Path('$lh/runtime_guard.py').read_bytes()).hexdigest(); pp=hashlib.sha256(pathlib.Path('$lh/protected_paths.py').read_bytes()).hexdigest(); sys.exit(f'FAIL {h} {rg} {pp}') if (h or rg!='80ae1242822539c3ad15277d3a8ff6b41d5084333de195f499f08005eb3155b3' or pp!='99edd1024a2e821a97e830751f12e26c656827172db64c86edec527fda342cc3') else print('AST_ASSERT_COUNT=0 LAYER1_LOCK_OK')"
if ($LASTEXITCODE -ne 0) { throw "ast/layer1" }
& $py -B -O $sc docs/V334_UPGRADE_SPEC.md --require-approved --check-diff-scope fb944953463750efb0ac0417bbe53bacf280923f --repo .
if ($LASTEXITCODE -ne 0) { throw "spec" }
if (-not $env:BASE_REPO_DIR -or -not $env:REF_WORKSPACES) { throw "Set BASE_REPO_DIR and REF_WORKSPACES" }
$base = Join-Path $env:BASE_REPO_DIR $eh
if (-not (Test-Path $base -PathType Leaf)) { throw "Missing $base" }
$refs = @($env:REF_WORKSPACES -split ";" | ForEach-Object {$_.Trim()} | Where-Object {$_})
if ($refs.Count -eq 0) { throw "REF_WORKSPACES empty" }
foreach ($d in $refs) {
  if (-not (Test-Path $d -PathType Container)) { throw "Missing $d" }
  & $py -B -O -c "import subprocess,sys; r1,r2=(subprocess.run([sys.executable,'-B','-O',s,'--project-dir',sys.argv[3],'--lint','--no-smoke'],capture_output=True,text=True,encoding='utf-8') for s in sys.argv[1:3]); sys.exit(f'DRIFT {sys.argv[3]} {r1.returncode}/{r2.returncode}') if (r1.returncode,r1.stdout,r1.stderr)!=(r2.returncode,r2.stdout,r2.stderr) else print('PARITY_OK',sys.argv[3])" $base $eh $d
  if ($LASTEXITCODE -ne 0) { throw "parity $d" }
}
# Post-rollout live-sync parity:
# & $py -B -O $sc docs/V334_UPGRADE_SPEC.md --check-live-parity --repo $env:BASE_REPO_DIR --target-root $env:GEMINI_CONFIG_DIR --target-root $env:T3_CONFIG_DIR --hooks-root (Join-Path $env:GEMINI_CONFIG_DIR "hooks")
```
