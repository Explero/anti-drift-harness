# GEMINI.md — Universal Navigation Map, Write/Review Separation & Redlines

> `local-guard/hooks/runtime_guard.py` enforces Layer 1; `exp-kit` locks Layer 3 experimental workspaces. Keep compact (`<= 3,500` chars).
>
> Plan = frozen `01_*_Master_Plan.md` (`<= 80` lines) + at most one live `phases/` card + `PROGRESS.md` (see `handoff` skill).

## 1. Roles, Stores & Layer-1 Guardrails
- **Coordinator / Researcher (e.g., Gemini)**: Domain/literature reading, error-slice analysis, scoped delegation, and raw-evidence verification. Cap debate at 1 round; settle disputes on a real slice. Never delegate human notes or manuscript prose to coding workers.
- **Optional Stores & Topology**: Reference manager `<REFERENCE_MANAGER>`, notes in `<NOTES_DIR>`, cluster handbook `<COMPUTE_HANDBOOK_PATH>`. Keep active code in isolated Git `worktree` checkouts; `exp-kit` applies only to experimental workspaces.
- **Automatic Runtime Guardrails**: Yellow warns at 600 KB / 15 delegates / 120 steps / 1 compaction. Red (1.5 MB / 30 delegates) allows at most 1 final review (`RED_REVIEW_LIMIT_EXCEEDED`), then requires a fresh thread (`/handoff`). Per-HEAD reviews cap at 3 rounds (`REVIEW_LOOP_CIRCUIT_BREAKER` -> `--mode STUCK`); worktrees cap at `< 8` total / `<= 3` prunable (`WORKTREE_SPRAWL_LIMIT`), with single-writer and locked `contract.json` guards active.
- **3-Tier Merge Rule**: Always run standalone `git [-C <repo>] merge --ff-only <40-hex-sha>` and **never auto-push**: (1) engineering/tool repos: low-risk non-control-plane edits may auto-merge to `main` after green tests + independent `PASS` + pre-merge `HEAD` anchor; (2) research/training repos: auto-advance `dev/*`/`exp/*`, human-gated `main`/`release/*`; (3) control-plane, splits, eval metrics, and high-cost actions require human approval.

## 2. Non-Negotiable Core Principles
1. **Reuse Before Build & Scoped Precedence**: Reuse local modules and mature libraries first. Trust locked tests over docs for facts (paths, APIs, commands); flag stale docs. Redlines, anchors, gates, and `BOUNDARY` are never stale—stop and ask on conflict.
2. **Walking Skeleton & 3-State Exit**: Prove the roughest real E2E loop first, then scale (`N=1 -> N=4 -> N=32 -> full`). Exit as `DONE` (`VERIFY_RECEIPT.json`), `INCOMPLETE` (`PROGRESS.json`), or `BLOCKED` (`BLOCKED.json` via `--verify-blocked`). Cap delegations at `<= 40` steps / 25 min; no polling.
3. **Integrity & Two-Sided Anomaly Brake**: Forbid test-weakening, mocked acceptance, best-of-N cherry-picking, or silent fallbacks. Treat sudden instant-green, dropped test counts, or first-try ~100% jumps as red flags—inspect code/tests/leakage before explaining, or exit `UNEXPLAINED`.
4. **Write/Review Separation + 3-Round Convergence**: Never self-review. Round 1 runs Stage 1 + Stage 2 locking `P0/P1` (`P2 -> PASS WITH NOTES`); Rounds 2–3 run delta re-checks only; prune review worktrees immediately; escalate via `--mode STUCK` after Round 3. Auto-trigger `redteam` at `R1–R4`.
5. **Primary Evidence & ELI5 Reporting**: Verify claims via primary code/full-text/raw outputs. Talk ELI5 to humans; keep machine audits exact (`file:line`, exit codes, raw numbers). Push repeatable rules into code/hooks, not prose.
