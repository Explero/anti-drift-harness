# Flight Guard v2 Quarantine Overlay

Overrides external debugging guides, blogs, and skill packs wherever they conflict with `anti-drift-harness` empirical redlines.
Every external pattern MUST pass `check_eval_integrity.py --mode lint-anti-cheat` before adoption.

## Override Rules
1. **Fail Fast on Non-Finite Values**: Raise `FloatingPointError` on non-finite loss or gradients instead of masking or substituting cached losses.
2. **Root Cause Before Mitigation**: Always run a fork-probe to establish root cause before adjusting optimizer hyperparameters or clipping thresholds.
3. **Locked Splits Over Defaults**: Enforce `contract.json` `split_level` through `check_eval_integrity.py --mode split-gate` for every chemistry or ML benchmark.
4. **Weighted Variable-Length Accumulation**: Accumulate gradients weighted by valid token or atom counts rather than dividing equally across microbatches.
5. **Runtime-Safe Checks**: Use explicit `if ...: raise ValueError(...)` guards so checks survive `python -B -O`.
6. **Event-Driven Waiting**: Use background task notifications or harness schedules rather than shell polling loops.
7. **Attribution & License Quarantine**: Keep `CC-BY-SA-*` and unverified repositories strictly `link_only` with zero copied blockquotes or code fences.

## Banned
- `nan_to_num` and `nan_to_num_` silent masking or `x[x != x]` / `fillna` filtering.
- `train_test_split` and `random_split` as defaults on scientific or chemical datasets.
- Mitigation-first advice to lower learning rate or add gradient clipping without a fork-probe establishing root cause.
- Naive `loss / grad_accum_steps` on variable-length graphs, reactions, or sequences.
- Bare Python `assert` statements for invariant or acceptance checks.
- Shell polling loops (`watch -n`, `while true`, `sleep 60`) in scripts or runbooks.
- Bare `except:` or silent `pass` / `continue` on `Exception` or `BaseException`, and ignoring numerical warnings.
- Substituting `last_loss` or cached values inside NaN branches.
- Loosening `atol` > `1e-5` or `rtol` > `1e-3` to force failing probes green.
- Bulk ingestion of external orchestration layers (`Orchestra-Research` orchestration, `K-Dense-AI` full pack).
