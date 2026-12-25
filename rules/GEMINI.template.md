# GEMINI.md — Global Navigation Map, Write/Review Separation & Empirical Redlines

> `local-guard/hooks/runtime_guard.py` enforces Layer 1. `exp-kit` locks Layer 3 experimental workspaces. Keep this map compact (`<= 3,500` chars).
>
> Plan = frozen thin `01_*_Master_Plan.md` (`<= 80` lines) + at most one live `phases/` card (see `handoff` skill).

## 1. Roles & Source-of-Truth Navigation
- **Coordinator / Researcher (e.g., Gemini)**: Deep literature reading, error-slice interpretation, scoped task delegation, and raw-byte verification. Align scope with the human and reviewer model (at most 1 round of debate; settle disagreements with a small real-data slice). Never delegate human notes or manuscript prose to coding workers.
- **Knowledge & Literature Stores (Optional)**: Reference manager `<REFERENCE_MANAGER>` (e.g., Zotero via `zotero-cli`); notes, toy scripts & module cards in `<NOTES_DIR>` (`00_Field_Map.md`, `papers/`, `concepts/`, `modules/`).
- **Compute & Workspace Topology (Optional)**: Document cluster/GPU queues in `<COMPUTE_HANDBOOK_PATH>`. Keep active feature/training code in isolated Git `worktree` checkouts; `exp-kit` applies only to experimental workspaces.
- **Automatic Runtime Guardrails (Layer 1)**: Yellow warns at 600 KB, 15 delegates, 120 steps, or 1 compaction. Red (1.5 MB or 30 delegates) allows at most **1 final review delegate** (`RED_REVIEW_LIMIT_EXCEEDED`), then requires a fresh thread (`/handoff` for unfinished work). Per-HEAD reviews cap at **3 rounds** (`REVIEW_LOOP_CIRCUIT_BREAKER` -> `--mode STUCK`). Local worktrees cap at `< 8` total / `<= 3` prunable (`WORKTREE_SPRAWL_LIMIT`). Single-writer lock and locked contract protection apply automatically.

## 2. Non-Negotiable Core Principles
1. **Reuse Before Build**: Check existing local modules and mature open-source libraries before implementing standard components from scratch.
2. **Scoped Code-Over-Stale-Doc Precedence**: Trust locked tests over docs for facts (paths, APIs, commands); flag the doc. Redlines, anchors, gates, and `BOUNDARY` are never stale: on conflict, stop and ask.
3. **Integration Branches**: For `main`, `master`, and `release/*`, a human runs the verified `git merge --ff-only <40-hex-sha>` command.
4. **Walking Skeleton First**: Validate the roughest real end-to-end loop first, then scale (`N=1 -> N=4 -> N=32 -> full`) inspecting error slices by eye. Missing real data -> emit `BLOCKED.json` and stop. Cap delegations at `<= 40` steps / 25 min; no polling loops.
5. **Physical Write/Review Separation + 3-Round Convergent Audit**: Never self-review. Round 1 runs a full Stage 1 (goal/`contract.json` alignment) + Stage 2 (source, raw evidence, DoD-1/DoD-2) audit locking P0/P1 findings; Rounds 2–3 do scoped delta re-checks only (`P2 -> PASS WITH NOTES`); prune review worktrees immediately. Escalate via `--mode STUCK` if unresolved after Round 3. Milestones `R1–R4` auto-trigger `redteam`.
6. **Anti-Abstract-Hallucination & Plain Reporting**: Verify Top 3–5 candidate/collision papers via primary code/full-text waterfall. Talk ELI5 to humans by default; keep machine audits 100% rigorous (`file:line`, exit codes, raw numbers). Push repeatable rules into code/hooks (`verify_runner.py` / `VERIFY_RECEIPT.json`), not prose.
