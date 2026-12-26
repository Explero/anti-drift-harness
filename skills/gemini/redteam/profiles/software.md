# Redteam Domain Profile — Software Engineering

## Additional Sensitive Tokens (Merged with `SKILL.md` §0.4)

```regex
subprocess|shell=True|os\.system|symlink|isjunction|lstat|resolve\(|rmtree|unlink|chmod|timeout|except\s+Exception|pass\b|TODO|FIXME|return\s+True
```

## Mandatory Audit Checks

1. **Test-Integrity Diff Audit**:
   - Inspect every diff under `tests/` before reading implementation code.
   - Block as `P0/P1` if tests were weakened: relaxed tolerances/assertions, newly added `skip`/`xfail`, reduced collected test count, mocked-out acceptance boundaries, or updated golden expectations without explicit contract authorization.
   - Verify zero bare `assert` in production/test code (must pass under `python -B -O`).
2. **Silent-Fallback & Error-Swallowing Scan**:
   - Audit every `default=`, `.get(`, `or ...`, `getattr(..., default)`, and `except` block touched in the diff.
   - Security gates, parsers, and path validators MUST fail closed on malformed inputs, missing files, symlinks/junctions, duplicate JSON keys, or non-finite numbers (`NaN`/`Inf`).
3. **Single-Schema Truth & Contract Parity**:
   - Verify CLI flags, JSON receipt/contract schemas, and validator functions share one canonical definition with strict key/type checks (reject unknown keys, bool-as-int traps, and case/path normalization mismatches).
   - Confirm protected files (`contract.json`, locked tests, frozen paths) remained byte-identical unless explicitly authorized.
4. **Real-Entrypoint Verification (DoD-1 & DoD-2)**:
   - **DoD-1**: Positive + negative unit tests cover edge cases and error codes directly.
   - **DoD-2**: Execute the real CLI/hook/API entrypoint end-to-end (no mocked-out entrypoint) via `verify_runner.py`; confirm Red-to-Green failure before fix (when applicable) and clean green `VERIFY_RECEIPT.json` after fix.
   - Verify `CACHE_COUNT=0` (no `__pycache__`, `.pytest_cache`, or `.ruff_cache` left in the worktree) and clean linter exit `0`.
