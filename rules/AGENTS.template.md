# AGENTS.md — Multi-Model Navigation Map, Write/Review Separation & Empirical Redlines

Single source of truth for project conventions (`CLAUDE.md` can reference `@AGENTS.md`). Core ethos: **Walking Skeleton First · Reuse Before Build · Separate Write & Review · Emit `BLOCKED` on Missing Data · Self-Enforcing Code**.

## 1. Multi-Model Roles & Boundaries
| Role | Core Responsibility | Hard Boundaries |
|---|---|---|
| **Coordinator** (e.g., Gemini) | Literature/domain reading, error-slice analysis, canary delegation, raw-byte verification | No strategy debates with coding worker; no same-session self-review; never verify by summary/hash alone without raw values |
| **Advisor / Cross-Reviewer** (e.g., Claude) | Scope sharpening, falsification challenges, read-only test fixtures, cross-model review | Cap design debates at 1 round; active feature code lives in isolated Git `worktree` checkouts |
| **Coding Worker / Independent Red-Team** (e.g., Codex) | (1) Scoped `worktree` implementation & fast tests; (2) **Fresh isolated session** read-only red-team audit | Never edit `locked/**` or locked `contract.json`; emit `BLOCKED.json` when real data is missing; <= 40 steps / 25 min; no polling loops |

## 2. Execution, Two-Layer Plan & 3-Round Convergent Review
- **Scoped Precedence**: Trust locked tests over docs for facts (paths, APIs, commands); flag the doc. Redlines, anchors, gates, BOUNDARY are never stale: on conflict, stop and ask.
- **Two-Layer Plan**: Keep `01_*_Master_Plan.md` at `<= 80` lines (`plan_schema: 2`). Author one live `phases/` card after inspecting prior receipts, verify via `verify_runner.py` (`VERIFY_RECEIPT.json`), and archive closed cards to `phases/completed/`.
- **Walking Skeleton & Canary Scaling**: Build the roughest real end-to-end path first, then scale `N=1 -> N=4 -> N=32 -> full`; write `PROGRESS.json` at step 30 if unfinished.
- **Convergent Read-Only Audit**: Authoring and review sessions must be physically isolated. Round 1 runs full Stage 1 (goal/`contract.json` alignment) + Stage 2 (source, raw outputs, DoD-1/DoD-2) locking P0/P1 items (`P2 -> PASS WITH NOTES`); Rounds 2–3 run scoped delta re-checks only. Prune review worktrees after each round; escalate via `--mode STUCK` if unresolved after Round 3.

## 3. Self-Enforcing Code Redlines (Machine-Checked, Minimal Prose)
- **Runtime Guardrails (Layer 1)**: `local-guard/hooks/runtime_guard.py` caps RED-zone reviews at 1 (`RED_REVIEW_LIMIT_EXCEEDED`), per-HEAD reviews at 3 rounds (`REVIEW_LOOP_CIRCUIT_BREAKER`), and worktrees at `< 8` total / `<= 3` prunable (`WORKTREE_SPRAWL_LIMIT`), enforcing worktree isolation, single-writer lock, and locked contract protection.
- **Integration Branches**: Integrate into `main`, `master`, or `release/*` only via human-run `git merge --ff-only <40-hex-sha>` after verification.
- **Hard Code Rules**: Use explicit `if not ...: raise ...` (never bare `assert` — must pass `python -B -O -m pytest` and `ruff`). Forbid silent fallback defaults on scientific conditions/labels, cross-fidelity value copying, variable-denominator evaluation, or non-finite losses. In experimental workspaces, `exp-kit` locks `main`, `contract.json`, `locked/`, and `R2-R4` audits.
- **Plain Human Reporting (ELI5 Default)**: Report in plain language ("what changed, real numbers/verdicts, decisions needed") while keeping machine checks 100% exact (`file:line`, commands, exit codes, raw outputs).
