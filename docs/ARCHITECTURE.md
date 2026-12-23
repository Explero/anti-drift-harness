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
- **Codex Companion**: `skills/codex/project-handoff/scripts/compaction_reminder.py` aligns Codex sessions to the same `1`-compaction / `600 KB` yellow / `1.5 MB` red watermark policy.
- **Bypass Defenses Verified by Red-Team Tests**:
  - Shell wrapper bypasses (`cmd /c`, `powershell -c`, chained `&&`/`;`, `git push +main`).
  - Stale `lastUserInput` replay when a monotonic `transcriptPath` exists.
  - Contract tampering via `write_file`, `edit_file`, or shell redirection/deletion.
  - Concurrent write delegations colliding on the same repository (read-only `research`/`review` remain unblocked).

### Layer 2: Slim Maps & Core Governance Skills (`rules/` + `skills/`)
- **Navigation Maps (`rules/`)**: Compact templates (`<= 100` lines) defining multi-model roles, source-of-truth pointers, and plain-language reporting defaults (`ELI5` for humans, exact `file:line` + verbatim exit codes for machines).
- **Quarantined Cold-Start Handoff (`skills/gemini/handoff/`)**:
  - `extract_handoff_state.py` separates machine-generated `<!-- AUTO -->` state from human/agent `## Claims` and `## Hypotheses`.
  - Rejects opinion words in claims, unverified local paths, placeholder remote tokens, version-drifted checklist items, and oversized batons (`> 50` lines).
  - Supports `--gpu01-info N/A-local-only` for purely local software repositories.
- **Human-Gated Idea Board (`skills/gemini/pin/`)**:
  - `pin_board.py` enforces overwrite-not-append 3-section boards (`<= 45` lines, `<= 2400` chars) with mandatory `reason:` entries on rejected dead-ends.
- **Adversarial Verification (`skills/gemini/redteam/`)**:
  - `R1` (plan feasibility, data/compute floor, novelty collision), `R2` (data pipeline & zero-leakage split), `R3` (model/mask/loss/fixed-denominator checks), `R4` (raw-prediction recomputation, target-slice regression check, matched-HPO multi-seed `compare_arms`).

### Layer 3: Experimental Workspace Gatekeeper (`exp-kit/` v2.1-final)
- **Trunk-Anchored Immutability**: `reference-transaction` and `pre-commit` hooks protect `main`/`master`/`origin/HEAD` and locked `contract.json` against `--no-verify`, detached HEAD commits, orphan branches, and pre-lock branch forks.
- **Exploration vs. Confirmatory Separation**:
  - `--stage scout`: Fast prototyping without bureaucratic lockouts, structurally unable to pass `verdict keep`.
  - `--stage confirmatory` & `verdict keep`: Require intact trunk-anchored `contract.json`, verified goal coverage, clean working tree, and matching audit records when `require_audit = true`.
- **Statistical & Domain Integrity (`expkit.checks`)**:
  - `assert_non_vacuous_checks`: Non-empty checks + expected key count + discrete test power reachability (`2^(-n_clusters) * n_comparisons < alpha`).
  - `assert_domain_bounds_and_baseline_parity`: Physical/domain hard bounds + fair baseline budget verification.
  - `compare_arms(..., variance_mode=...)`: Explicit `stochastic` / `multistart` / `deterministic` modes.
