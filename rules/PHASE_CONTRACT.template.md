---
title: <phase title>
project_code: <project code>
plan_version: 1.0
phase: 0
status: ACTIVE
parent_plan: ../01_<Project>_Master_Plan.md
---

## GOAL
State the result this phase must prove and link to the matching Master Plan steps.

## CONTEXT
Link to inputs and prior receipts. Record the locked equations, invariants, and assumptions that govern this phase.

### Surprises & Discoveries
Summarize the prior phase's observed errors and explain how they affect this contract.

## OUTPUT
List the artifact paths and the measurable conditions each artifact must meet.

## BOUNDARY
Record allowed files, protected data, and the conditions that stop the phase.

## VERIFY
Run structured verification via `verify_runner.py` (producing tamper-evident `VERIFY_RECEIPT.json`), or replace with the project's executable check:

```bash
python -B -O skills/gemini/handoff/scripts/verify_runner.py --cwd . --output logs/VERIFY_RECEIPT.json -- python -B -O -m pytest -p no:cacheprovider -q tests
```

After closing the last step, set `status: COMPLETED`, add `verify_exit_code: 0` and
`verify_evidence: logs/VERIFY_RECEIPT.json` (or a non-empty log, `commit:<sha>`, or `remote:`/`gpu01:`/`cluster:` receipt),
and move the card to `phases/completed/`. Keep the Master Plan's `card=` basename.
