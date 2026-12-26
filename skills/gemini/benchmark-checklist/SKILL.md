---
name: benchmark-checklist
description: "Quick 7-question empirical sanity check for ad-hoc runtime speedups or benchmark numbers before quoting them. For full ML/AI+Chem result promotion (verdict keep), use the single-source `redteam` R4 gate instead. Use ONLY for /benchmark-checklist."
disable-model-invocation: true
---

# `/benchmark-checklist` — 7-Question Speedup & Micro-Benchmark Sanity Check

> **Scope Boundary (Single Source of Truth)**: Full ML/scientific result promotion and `expkit verdict keep` ALWAYS use **`redteam` R4**. This skill is strictly for 2-minute sanity checks on code speedups, micro-benchmarks, or ad-hoc numbers (never a substitute for R4).

Answer these **7 questions from real run evidence, never code guesses**:
1. **Limiter**: What physical, statistical, or hardware bottleneck caps it?
2. **Fairness**: Same split/inputs, matched tuning & compute budget, tuned baseline?
3. **Bounds**: Does the jump beat noise/spread without breaking theoretical limits (else suspect leak/bug)?
4. **Denominator**: Zero silent drops, timeouts, `NaN`, or mismatched `n_eval`?
5. **Reproducibility**: Mean/median and spread across ≥3 seeds or alternating runs?
6. **Target slice**: Did the target path/OOD slice improve without regressing sibling slices?
7. **Execution proof**: Did the new code path actually execute (not cached, dead flag, or no-op)?

**Reply**: Verdict (`real gain` / `regression` / `no measurable difference` / `inconclusive — suspected leak/bug`) + key number, run count, spread, limiter, and any failed gate Q1–Q7.
