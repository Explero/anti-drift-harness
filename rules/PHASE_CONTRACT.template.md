---
title: <phase title>
project_code: <project code>
plan_version: 1.0
phase: 0
status: ACTIVE
parent_plan: ../01_<Project>_Master_Plan.md
---

## GOAL
State the single concrete result this phase must prove and link to the matching Master Plan steps.

## CONTEXT
Link to frozen inputs, `contract.json`, and prior receipts. Record the locked invariants and assumptions governing this phase.
Record dynamic observations, surprises, and attempt logs in `PROGRESS.md` (do not append running logs to this locked contract).

## OUTPUT
List exact artifact paths and the measurable conditions each deliverable must satisfy.

## BOUNDARY
Record allowed edit paths, frozen paths, and stop conditions. Every run must exit in one of three states:
- `DONE`: all `VERIFY` checks pass with a valid `VERIFY_RECEIPT.json`.
- `INCOMPLETE`: budget/step cap reached cleanly; save checkpoint in `PROGRESS.json`.
- `BLOCKED`: missing truth/access/contradiction; emit `BLOCKED.json` and prove it with `verify_runner.py --verify-blocked BLOCKED.json`.

## VERIFY
Run structured verification via `verify_runner.py` (producing tamper-evident `VERIFY_RECEIPT.json`), or replace with the project's executable check:

```bash
python -B -O skills/gemini/handoff/scripts/verify_runner.py --cwd . --output logs/VERIFY_RECEIPT.json -- python -B -O -m pytest -p no:cacheprovider -q tests
```

After closing the last step, set `status: COMPLETED`, add `verify_exit_code: 0` and
`verify_evidence: logs/VERIFY_RECEIPT.json` (or a non-empty log, `commit:<sha>`, or `remote:`/`gpu01:`/`cluster:` receipt),
and move the card to `phases/completed/`. Keep the Master Plan's `card=` basename.
