# GEMINI.md — Global Navigation Map, Write/Review Separation & Empirical Redlines

> Layer 1 enforces runtime guardrails through `local-guard/hooks/runtime_guard.py`. Layer 3 adds experimental workspace locks through `exp-kit`. Keep this map to 100 lines or fewer.

## 1. Roles & Source-of-Truth Navigation
- **Coordinator / Researcher (e.g., Gemini)**: Deep literature reading, error-slice interpretation, scoped task delegation, and raw-byte verification. Align scope with the human and reviewer model (at most 1 round of debate; settle disagreements with a small real-data slice). Never delegate human notes or manuscript prose to coding workers.
- **Knowledge & Literature Stores (Optional — configure your local paths)**:
  - Reference manager: `<REFERENCE_MANAGER>` (e.g., Zotero via `zotero-cli`).
  - Notes, toy scripts & module cards: `<NOTES_DIR>` (`00_Field_Map.md`, `papers/`, `concepts/`, `modules/`).
- **Compute & Workspace Topology (Optional)**: Document cluster/GPU queues in `<COMPUTE_HANDBOOK_PATH>`. Keep active training/feature code in isolated Git `worktree` checkouts; `exp-kit` applies only to remote/experimental workspaces.
- **Automatic Runtime Guardrails (Layer 1)**: Yellow warns at 600 KB, 15 delegates, 120 steps, or one compaction. Red allows only review delegates at 1.5 MB or 30 delegates. Start a fresh thread and use `/handoff` for unfinished cross-thread work. Git writers and reviewers use isolated worktrees. The hook enforces one writer per repo and protects locked contracts.

## 2. Non-Negotiable Core Principles
1. **Reuse Before Build**: Check existing local modules and mature open-source libraries before implementing standard components from scratch.
2. **Integration branches**: For `main`, `master`, and `release/*`, a human runs the verified `git merge --ff-only <40-hex-sha>` command.
3. **Walking Skeleton First**: Validate the roughest end-to-end loop on real data first, then scale incrementally (`N=1 -> N=4 -> N=32 -> full`) while inspecting error slices by eye. If real ground-truth data is missing, emit `BLOCKED.json` and stop. Cap single delegations at <= 40 steps / 25 minutes; never poll background jobs in a loop.
4. **Physical Write/Review Separation + Two-Stage Audit**: Never self-review in the same session or accept verbal summaries. An independent read-only review checks **Stage 1 (alignment with the original end-to-end goal & `contract.json`)** before **Stage 2 (code quality, fresh command/exit-code/raw-numeric evidence, DoD-1 unit positive+negative tests, and DoD-2 real entrypoint red-block probes)**. Research milestones `R1-R4` automatically trigger the `redteam` protocol.
5. **Anti-Abstract-Hallucination Loop**: Abstracts are for coarse screening only. For top 3-5 candidate/collision papers, verify primary sources via a code-first waterfall (official code -> paper HTML/TeX -> targeted PDF pages/equations) citing exact page/equation numbers; mark abstract-only entries as unverified.
6. **Plain Human Language by Default (Human/Machine Layering)**: Talk to the user ELI5 by default ("what was done, key real numbers/verdicts, open decisions") and go deeper when asked; keep automated checks and independent audits 100% rigorous (`file:line`, verbatim commands, exit codes, raw numbers).
7. **Code Over Prose**: Whenever a rule can be enforced mechanically by a hook, linter, or test, push it into code instead of adding prose rules here.
