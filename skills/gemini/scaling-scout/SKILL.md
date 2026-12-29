---
name: scaling-scout
description: "Run compute-constrained scaling ladder evaluation and coord checks against locked v2 contracts. Use ONLY for /scaling-scout."
disable-model-invocation: true
---

# `/scaling-scout` — Scaling Ladder & Coord Router (v3.3.6)

Governs **compute-constrained architecture screening**, cooled checkpoint provenance, power-law ladder gating, and width/irrep/LR coordinate checks. Model math stays in training code; this skill only validates ledgers and emits deterministic verdicts.

## Entry Gate & Dual Regimes
- Skip formal tournaments (emit `TOURNAMENT_SKIP_ADVISORY`) when `c_full_gpu_hours < 24.0` or fewer than `4` initial candidates exist; run a direct 2-arm comparison instead.
- **`single_run`**: `program_budget_gpu_hours` is `null`; `search_budget_cap_gpu_hours <= 0.25 * c_full_gpu_hours`. Only `max_proxy` is allowed (`3param_ladder` and `ci_union_4pt` fail with `SINGLE_RUN_3PARAM_FORBIDDEN`).
- **`program_budget`**: `program_budget_gpu_hours >= 2.0 * c_full_gpu_hours`; `search_budget_cap_gpu_hours <= min(0.20 * program_budget_gpu_hours, 1.0 * c_full_gpu_hours)`. Supports `max_proxy`, `ci_union_4pt`, `3param_ladder`, and `auto` (hard extrapolation cap `30x`).

## CLI Invocations
```bash
python -B -O skills/gemini/scaling-scout/scripts/check_scaling_ladder.py \
  --mode fit-ladder \
  --ledger <tournament.jsonl> \
  --contract <contract.json> \
  --seed 42 --n-boot 2000 \
  --out-json <scaling_verdict.json>

python -B -O skills/gemini/scaling-scout/scripts/check_scaling_ladder.py \
  --mode check-coord \
  --coord-json <coord.json> \
  --contract <contract.json> \
  --out-json <coord_verdict.json>
```

## Exit Codes
- `0` — Clean evaluation (`PROMOTE`, `KEEP_BOTH`, `INCONCLUSIVE` for `fit-ladder`; `COORD_PASS` for `check-coord`). Writes `--out-json` and prints `<15` `KEY=VALUE` lines.
- `1` — Hard gate violation (`GATE_FAIL` or `COORD_FAIL`). Writes `--out-json` with all sorted gate codes and prints `<15` `KEY=VALUE` lines.
- `2` — Schema, contract lock, seed accounting, `INVALID_E_PHYS`, `MISSING_IRREP_CHECKS`, or `INTERNAL_ERROR`. Prints `<CODE>: <detail>` to stderr and writes **no** `--out-json`.

## Normative References
- [SCALING_SCHEMAS_V1.json](references/SCALING_SCHEMAS_V1.json) — frozen schemas, allowlists, numerical constants, error/warning/exit-2 codes.
- [TOURNAMENT_PLAYBOOK.md](references/TOURNAMENT_PLAYBOOK.md) — Mode A1/A2/B/C protocols, WSD `1-sqrt` D2Z, `E0` policy, 3-Tier generative eval hierarchy, and R3 `0.3x` Finalist check via `check_fork_probe.py`.
