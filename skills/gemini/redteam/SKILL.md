---
name: redteam
description: "Universal automatic and manual (/redteam) independent adversarial verification gate for software engineering, AI agent systems, and scientific ML (automatically activate at R1-R4 transitions without waiting for user /redteam)."
---

# `redteam` — Universal Independent Adversarial Verification Protocol

> **Domain Profile Routing**: Before auditing, read the active domain profile `profiles/<domain>.md` **relative to this `SKILL.md`'s parent directory** (never from the target repo):
> - Scientific ML / Chemistry (`R1–R4`, `exp-kit`) -> `profiles/ml-chem.md`
> - Software Engineering -> `profiles/software.md`
> - AI Agent / Eval Systems -> `profiles/ai-agent.md`

## 0. Universal Invariants (All Domains)

1. **Physical Write/Review Isolation**: Never self-review in the authoring thread. Launch a fresh isolated read-only review session (`auditor_session_id != builder_session_id`, zero shared history). Use cross-family model review for high-stakes design/result promotions.
2. **Two-Stage Audit**: **Stage 1** checks alignment with the original end-to-end goal and `contract.json` (no drifting to proxy goals). Only after Stage 1 passes, **Stage 2** inspects source lines, fresh command runs, and raw outputs. For full-system gates (e.g., ML `R3`), audit full production source against the Master Plan/Phase Contract — never diff-only.
3. **Counterexample or Silence**: Every blocking `FAIL` item MUST cite `file:line` + executed failing command + observed raw value vs threshold. Drop unsupported style nitpicks. Missing ground-truth inputs -> `BLOCKED` (verified via `--verify-blocked`).
4. **Raw-Evidence Rule**: Inspect the raw `git diff`, full test/eval output, and raw failure cases directly. Never sign off on summaries, hashes alone, or self-reported prose.
5. **Two-Sided Anomaly Brake**: Treat *both* unexpected failures AND suspiciously good results (sudden instant-green, dropped test count, first-try ~100% jump, or >2x expected gain) as red flags. Inspect code, tests, and leakage paths BEFORE rationalizing an explanation. Use a bounded debug budget; if the cause remains unproven, emit an explicit `UNEXPLAINED` exit instead of inventing a plausible story.

## 0.3 Three-Round Convergence Protocol

- **Threat Model / Non-Goals**: Respect the contract's Threat Model and Non-Goals; never raise out-of-scope fuzzing or style preferences as `P0/P1`.
- **Severity Tiers**: Only **`P0`** (security, data corruption, core contract breach) and **`P1`** (functional defect, regression, failing test) block release. **`P2`** items MUST return `PASS WITH NOTES` without triggering a re-review loop.
- **Round 1 (Locked Ledger)**: Run full Stage 1 + Stage 2 audit and emit a numbered, locked `P0/P1` ledger (`P0-1`, `P1-1`, ...).
- **Rounds 2–3 (Scoped Delta Re-Check ONLY)**: Verify ONLY closed Round-1 ledger items plus regressions introduced in `git diff <prev_sha>..<curr_sha>`. Do not invent new out-of-diff blockers.
- **Hard Cap = 3 Rounds**: Align with `runtime_guard.py` (`REVIEW_LOOP_CIRCUIT_BREAKER` / `RED_REVIEW_LIMIT_EXCEEDED`). If `P0/P1` remains after Round 3, stop and escalate via handoff `--mode STUCK`.
- **Worktree Cleanup**: Remove temporary review worktrees and branches immediately after recording each round's verdict.

## 0.4 Universal Sensitive-Symbol Floor & Exemption Whitelist

Pure docs, comments, formatting, type-annotation, or byte-identical refactors with `< 150` cumulative changed lines may skip full redteam **ONLY** when `git diff -U0` has **zero hits** on both the universal floor regex below AND the active profile's sensitive tokens:

```regex
contract\.json|frozen_paths|smoke_cmd|skip|xfail|mock|patch|default=|\.get\(|eval\(
```

Any single match forces a full domain-profile audit regardless of diff size.
