# Architecture & Threat Model

`anti-drift-harness` is organized into three strictly decoupled layers so teams can adopt Layer 1 + Layer 2 on any ordinary software repository and opt into Layer 3 (`exp-kit`) only on empirical ML or scientific computing workspaces.

## Design Principles

1. **Mechanical Enforcement Over Prose**: Prose rules decay as context grows. Every deterministic invariant (context limits, worktree isolation, trunk protection, single-writer exclusion, contract immutability, non-vacuous checks) is enforced by code hooks or linters.
2. **Physical Write/Review Separation**: Authoring sessions never self-certify. Independent read-only review sessions run a **two-stage audit**:
   - **Stage 1 (Goal Alignment)**: Does the change actually advance the original end-to-end goal in `contract.json`, rather than gaming a proxy metric?
   - **Stage 2 (Empirical Quality)**: Line-by-line diff, raw numeric outputs, fresh command exit codes, DoD-1 unit positive/negative tests, and DoD-2 real entrypoint failure probes.
3. **Explicit Exceptions (`python -O` Safe)**: All guard logic uses explicit `if not ...: raise ...` instead of bare `assert` so checks remain active under `python -B -O`.
4. **Walking Skeleton & Canary Scaling**: Validate the roughest real end-to-end pipeline first, then scale `N=1 -> N=4 -> N=32 -> full`, inspecting error slices by eye before large compute spend.

## Layer Breakdown

### Layer 1: Universal Runtime Guard (`local-guard/`)
- **Entrypoint**: `local-guard/hooks/runtime_guard.py` (standard library only).
- **Hook Contract (Antigravity / Gemini)**:
  - `PreInvocation`: Emits a deduplicated yellow advisory at `>= 600 KB` transcript, `>= 15` delegations, or `>= 120` steps.
  - `PreToolUse`: Returns `exit 0` with JSON `{"decision": "deny", "reason": "..."}` (note: non-zero exit codes fail open in Antigravity, so `exit 0` + JSON deny is mandatory).
  - `PostToolUse`: Releases per-repo single-writer locks when write delegations terminate.
- **Review Convergence & Worktree Sprawl Circuit Breakers (v3.2)**:
  - `MAX_RED_REVIEWS = 1` (`RED_REVIEW_LIMIT_EXCEEDED`): limits RED-zone review delegates per conversation after `WORKTREE_REQUIRED` and `WORKTREE_SPRAWL_LIMIT` checks.
  - `MAX_REVIEW_ROUNDS = 3` (`REVIEW_LOOP_CIRCUIT_BREAKER`): tracks per-(repo, `HEAD`) review rounds in `.review_rounds.json` with automatic reset on `HEAD` advance or `RUNTIME_GUARD_RESET_REVIEWS=1`.
  - `MAX_WORKTREES = 8` / `MAX_PRUNABLE_WORKTREES = 3` (`WORKTREE_SPRAWL_LIMIT`): rejects new local worktree delegations before acquiring locks or consuming review rounds when stale worktrees accumulate.
- **Codex Companion**: `skills/codex/project-handoff/scripts/compaction_reminder.py` aligns Codex sessions to the same `1`-compaction / `600 KB` yellow / `1.5 MB` red watermark policy.
- **Bypass Defenses Verified by Red-Team Tests**:
  - Shell wrapper bypasses (`cmd /c`, `powershell -c`, chained `&&`/`;`, `git push +main`).
  - Stale `lastUserInput` replay when a monotonic `transcriptPath` exists.
  - Contract tampering via `write_file`, `edit_file`, or shell redirection/deletion.
  - Concurrent write delegations colliding on the same repository (read-only `research`/`review` remain unblocked).

### Layer 2: Slim Maps & Core Governance Skills (`rules/` + `skills/`)
- **Navigation Maps (`rules/`)**: Compact templates (`<= 3,500` chars) defining multi-model roles, source-of-truth pointers, and plain-language reporting defaults (`ELI5` for humans, exact `file:line` + verbatim exit codes for machines).
- **Two-Layer Plan & Execution-Based Verification Receipts (v3.2)**: With `plan_schema: 2`, an 80-line Master Plan binds versioned steps to at most one live `phases/` card (`<= 200` lines). Static `## VERIFY` linting in `extract_handoff_state.py` is frozen at `<= 40` LOC (`_validate_verify_section_static`); real runtime non-vacuity is enforced by stdlib-only `verify_runner.py` (`shell=False`, forbidden shell/eval rejection, `PYTEST_ADDOPTS` stripping, `pytest` exit-code-5 + JUnit counts, optional Red-to-Green check) emitting tamper-evident `VERIFY_RECEIPT.json` (`verify_receipt_v1`) validated first-class on archived phase cards. Scoped Code-Over-Stale-Doc Precedence lets locked tests settle paths/APIs/commands while escalating redline/anchor/gate/boundary conflicts.
- **3-Round Convergent Review (`skills/gemini/redteam/`)**: Locks Threat Model / Non-Goals, splits `P0/P1` blockers from non-blocking `P2 -> PASS WITH NOTES`, limits Rounds 2–3 to scoped delta re-checks on the Round-1 ledger + `git diff`, enforces per-round worktree cleanup, and escalates via `--mode STUCK` if unresolved after Round 3.
- **Quarantined Cold-Start Handoff (`skills/gemini/handoff/`)**:
  - `extract_handoff_state.py` separates machine-generated `<!-- AUTO -->` state from human/agent `## Claims` and `## Hypotheses`.
  - Rejects opinion words in claims, unverified local paths, placeholder remote tokens, version-drifted checklist items, and oversized batons (`> 50` lines).
  - Supports `--gpu01-info N/A-local-only` for purely local software repositories.
- **Human-Gated Idea Board (`skills/gemini/pin/`)**:
  - `pin_board.py` enforces overwrite-not-append 3-section boards (`<= 45` lines, `<= 2400` chars) with mandatory `reason:` entries on rejected dead-ends.
- **Adversarial Verification (`skills/gemini/redteam/`)**:
  - `R1` (plan feasibility, data/compute floor, novelty collision), `R2` (data pipeline & zero-leakage split), `R3` (model/mask/loss/fixed-denominator checks), `R4` (raw-prediction recomputation, target-slice regression check, matched-HPO multi-seed `compare_arms`).

### Layer 3: Experimental Workspace Gatekeeper (`exp-kit/` v2.3)
- **Trunk-Anchored Immutability & External Data Sealing**: `reference-transaction` and `pre-commit` hooks protect `main`/`master`/`origin/HEAD` and locked `contract.json` (including `target_slices` and `data_manifest`) against `--no-verify`, detached HEAD commits, orphan branches, and pre-lock branch forks. `baseline_anchor.py` (Layer 1) and `verify_data_manifest` (Layer 3) hash raw external dataset bytes with anti-traversal/anti-symlink/anti-junction checks.
- **Physical Vault Holdout & Chemical Split Guard**: Human-owned `chmod 700 private_test/` + read-only Apptainer mounts (`optional__prepare_and_eval--VAULT_HOLDOUT.md`) isolate final held-out labels at the OS level, while `check_split_tanimoto_leakage` blocks near-duplicate molecule leakage across train/val/test splits.
- **Karpathy Single-Variable Loop & Ablation**: `--stage scout` isolates prototyping from `keep`; `verdict discard --reset-worktree <path>` logs dead-ends first and removes only verified secondary worktrees matching the run's repo and non-trunk branch; `assert_leave_one_out_ablation` (`--ablation-json`), `assert_single_hypothesis_scope`, and `--strict-simplicity` reject redundant complexity.
- **Pre-Flight Sanity Gates**: `assert_y_scrambling_collapses` / `run_y_scrambling_check`, `assert_can_overfit` (N=32), and `assert_beats_floor_baseline` catch leakage, broken gradients, and weak deep models before large GPU runs.
- **Pre-Registered Hard Slices & Error Diffs**: `assert_target_slices_pass` prevents gaming averages across easy subsets in `compare_arms` and `verdict keep`; `expkit inspect-errors --compare-to <base> --diff-table --top-k 5` surfaces Top-K regressions and improvements strictly on `dev-diag`/`val` while preserving `FINAL_TEST_FORBIDDEN`, `receipt_sha`, and `CASE_TARGETING_FORBIDDEN`.
- **Statistical & Domain Integrity (`expkit.checks`)**:
  - `assert_non_vacuous_checks`, `assert_domain_bounds_and_baseline_parity`, and `compare_arms(..., variance_mode=...)`.
