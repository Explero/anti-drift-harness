# Redteam Domain Profile — AI Agent & Evaluation Systems

## Additional Sensitive Tokens (Merged with `SKILL.md` §0.4)

```regex
system_prompt|tool_schema|parameters|temperature|top_p|max_tokens|pass@|judge|rubric|retry|fallback|timeout|truncate|history\.jsonl|stop_reason
```

## Mandatory Audit Checks

1. **Prompt <-> Tool Schema Parity**:
   - Diff every tool name, argument name, enum value, required field, and exit state referenced in prompts against the actual JSON tool schema and runtime dispatcher.
   - Flag any prompt instruction referencing nonexistent tools/flags or silently diverging from runtime validation as `P1`.
2. **Fixed Denominator & Deterministic Invariants Before LLM-as-Judge**:
   - Lock evaluation denominator (`n_eval == n_expected`): timeouts, rate limits, malformed tool calls, and empty outputs MUST count as failures in the denominator—never dropped or filtered out.
   - Run deterministic invariants first (exit code, JSON schema validity, unit tests, exact regex/state checks) before invoking any LLM-as-Judge; never let a soft judge override a failed deterministic gate.
3. **Effective Config Logging & Reproducibility**:
   - Verify every eval/agent run logs the exact effective config: `model`, `temperature`, `prompt_sha`, `tool_schema_sha`, harness/commit SHA, and seed/retry policy.
   - Block unlogged silent model fallbacks, hidden prompt mutations, or mismatched baseline vs candidate budgets.
4. **Raw Trajectory, `history.jsonl` & `pass@1` Integrity**:
   - Require `pass@1` reporting under fixed attempt budgets; block best-of-N cherry-picking or hidden retries reported as single-shot success.
   - Inspect raw `history.jsonl` / run traces and manually trace the **Top-3 raw failure cases** (and any sudden 100% jump per the Two-Sided Anomaly Brake) to verify no prompt leakage, test-file peeking, or vacuous tool short-circuits.
5. **Bounded Execution & 3-State Exit Compliance**:
   - Confirm agent loops enforce explicit step/time budgets and terminate cleanly in `DONE` (with `VERIFY_RECEIPT.json`), `INCOMPLETE` (with `PROGRESS.json`), or `BLOCKED` (with `BLOCKED.json` verified via `--verify-blocked`)—never infinite polling or silent no-ops.
