# AGENTS.md — Multi-Model Navigation Map, Write/Review Separation & Empirical Redlines

Single source of truth for project conventions (`CLAUDE.md` can reference `@AGENTS.md`). Core ethos: **Walking Skeleton First · Reuse Before Build · Separate Write & Review · Emit `BLOCKED` on Missing Data · Self-Enforcing Code**.

## 1. Multi-Model Roles & Boundaries
| Role | Core Responsibility | Hard Boundaries |
|---|---|---|
| **Coordinator** (e.g., Gemini) | Literature/domain reading, error-slice analysis, canary delegation, raw-byte verification | No strategy debates with coding worker; no same-session self-review; never verify by summary/hash alone without raw values |
| **Advisor / Cross-Reviewer** (e.g., Claude) | Scope sharpening, falsification challenges, read-only test fixtures, cross-model review | Cap design debates at 1 round; active feature code lives in isolated Git `worktree` checkouts |
| **Coding Worker / Independent Red-Team** (e.g., Codex) | (1) Scoped `worktree` implementation & fast tests; (2) **Fresh isolated session** read-only red-team audit | Never edit `locked/**` or locked `contract.json`; emit `BLOCKED.json` when real data is missing; <= 40 steps / 25 min; no polling loops |

## 2. Execution & Two-Stage Independent Review Contract
- **Walking Skeleton & Canary Scaling**: Build the roughest real end-to-end path first, then scale `N=1 -> N=4 -> N=32 -> full`; write `PROGRESS.json` at step 30 if unfinished.
- **Two-Stage Read-Only Audit**: Authoring and review sessions must be physically isolated. **Stage 1** verifies alignment with the original end-to-end goal and `contract.json` (no drifting onto proxy goals). **Stage 2** inspects line-by-line source, first-20-row/raw-log physical scales, full distributions, DoD-1 positive+negative unit tests, DoD-2 real entrypoint failure probes, and fresh verbatim command exit codes.
- **Root-Cause Over Patches**: When encountering mathematical, physical, or algorithmic defects, consult primary papers/specs and fix the root cause instead of stacking heuristics.

## 3. Self-Enforcing Code Redlines (Machine-Checked, Minimal Prose)
- **Universal Runtime Guardrails (Layer 1)**: `local-guard/hooks/runtime_guard.py` allows only reviews in the red zone, requires isolated worktrees for Git reviews and writers, and blocks concurrent writers and locked contract edits.
- **Integration branch rule**: Integrate into `main`, `master`, or `release/*` only by human-run `git merge --ff-only <40-hex-sha>` after verification.
- **Hard Code Rules**: Use explicit `if not ...: raise ...` validation (never bare `assert` — must pass `python -B -O -m pytest` and `ruff`). Forbid silent fallback defaults on scientific conditions/labels, cross-fidelity value copying, variable-denominator evaluation, or non-finite losses. In experimental workspaces, `exp-kit` locks `main`, `contract.json`, `locked/`, and `R2-R4` audit records.
- **Plain Human Reporting (ELI5 Default)**: Report progress to humans in plain language ("what changed, real numbers/verdicts, decisions needed") while keeping automated checks and audit trails 100% exact (`file:line`, commands, exit codes, raw outputs).
