# AGENTS.md — Universal Anti-Drift Map, Write/Review Separation & Redlines

Single source of truth for project conventions (`CLAUDE.md` can reference `@AGENTS.md`). Core ethos: **Walking Skeleton First · Reuse Before Build · Separate Write & Review · 3-State Exit (`DONE`/`INCOMPLETE`/`BLOCKED`) · Self-Enforcing Code**.

## 1. Multi-Model Roles & Boundaries
| Role | Core Responsibility | Hard Boundaries |
|---|---|---|
| **Coordinator** (e.g., Gemini) | Domain/spec reading, error-slice analysis, scoped delegation, raw-evidence checks | Cap debate at 1 round; no same-session self-review; never verify by summary/hash alone |
| **Advisor / Cross-Reviewer** (e.g., Claude) | Scope sharpening, falsification, read-only test fixtures, cross-model review | Active code lives in isolated Git `worktree` checkouts; inspect raw diffs & outputs |
| **Coding Worker / Red-Team** (e.g., Codex) | (1) Scoped `worktree` code & tests; (2) **Fresh isolated session** read-only audit | Never edit `locked/**` or locked `contract.json`; `<= 40` steps / 25 min; no polling |

## 2. Execution, Two-Layer Plan & 3-Round Convergent Review
- **Workspace Root & Language Isolation**: Place new coordinator projects under `<PROJECTS_ROOT>/<project_slug>` using a strict ASCII slug (`^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`, no spaces, CJK, traversal, or reserved Windows device names). Keep all internal plans, docs, code, logs, commits, agent-to-agent briefs, and remote communications in 100% English; report ELI5 in the user's language to humans.
- **Scoped Precedence**: Trust locked tests over docs for facts (paths, APIs, commands); flag the doc. Redlines, anchors, gates, BOUNDARY are never stale: on conflict, stop and ask.
- **Two-Layer Plan**: Keep `01_*_Master_Plan.md` `<= 80` lines (`plan_schema: 2`). Author one live `phases/` card, log dynamic notes in `PROGRESS.md`, verify via `verify_runner.py` (`VERIFY_RECEIPT.json`), and archive closed cards to `phases/completed/`.
- **Walking Skeleton & 3-State Exit**: Prove the roughest real E2E path first, then scale (`N=1 -> N=4 -> N=32 -> full`). Exit as `DONE` (`VERIFY_RECEIPT.json`), `INCOMPLETE` (`PROGRESS.json`), or `BLOCKED` (`BLOCKED.json` via `--verify-blocked`).
- **Two-Sided Anomaly Brake**: Treat sudden instant-green, dropped test counts, or first-try ~100% jumps as red flags—inspect code/tests/leakage before explaining, or exit `UNEXPLAINED`.
- **Convergent Audit**: Round 1 locks Stage 1 + Stage 2 `P0/P1` (`P2 -> PASS WITH NOTES`); Rounds 2–3 run delta re-checks only. Prune review worktrees immediately; escalate via `--mode STUCK` after Round 3.

## 3. Self-Enforcing Redlines & 3-Tier Merge Rule
- **Dual-Site Git**. `--init` sets up `main` + `dev/workspace` at `<PROJECTS_ROOT>/<project_slug>`. Use a remote experiment repo. Track immutable data SHA-256 anchors. Keep raw binaries, checkpoints and sealed hold-outs out of Git objects. Require non-circular `## Claims`, strict `VERIFY_RECEIPT*.json` and the R3 Plan-to-Code Parity Table.
- **Runtime Guardrails (Layer 1)**: `runtime_guard.py` enforces worktree isolation, single-writer lock, locked `contract.json`, RED-zone cap (1 final review), 3-round per-HEAD review cap, and worktree cap (`< 8` total / `<= 3` prunable).
- **3-Tier Merge Rule**: Integrate via standalone `git [-C <repo>] merge --ff-only <40-hex-sha>`, **never auto-push**: (1) engineering/tool repos: low-risk non-control-plane edits may auto-merge to `main` after green tests + independent `PASS` + pre-merge `HEAD` anchor; (2) research/training repos: auto-advance `dev/*`/`exp/*`, human-gated `main`/`release/*`; (3) control-plane, splits, eval metrics, and high-cost actions require human approval.
- **Hard Code Rules**: Zero bare `assert` (`python -B -O` & `ruff`). Forbid test-weakening, mocked acceptance, best-of-N cherry-picking, silent fallbacks, or variable denominators. Report ELI5 to humans; keep machine checks exact (`file:line`, exit codes, raw values).
