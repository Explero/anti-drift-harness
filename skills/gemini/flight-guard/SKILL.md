---
name: flight-guard
description: "Run Flight Guard v2 silent contracts, crystal-ball screening, live dynamics triage, fork probes, and anti-cheat checks. Use ONLY for /flight-guard."
disable-model-invocation: true
---

# `/flight-guard` — Dual-Pillar Training Safety Router (v2)

Governs **observability, silent contracts, provenance, boundaries, and recovery eligibility**. Model math stays in training code or `EXPLORATORY` scouts.

## Iron Law
**Alarms trigger non-destructive forks (`exit 25`), forks decide.** Never apply mitigation-first fixes without a fork-probe diagnosis establishing root cause. Never downgrade a locked `training_health_v2` contract to `training_health_v1`.

## Exit-Code Dispatch Rule
**Match monitor exit codes by exact set membership** (precedence `30 > 20 > 25 > 10 > 0`):
- `30` `HARD_ABORT_OR_INVALIDATED`: stop immediately (`RECIPE_DRIFT_ON_RESUME`, `NONFINITE_LOSS_ABORT`, `DOOMED_SCALEUP_BLOCKED`, etc.).
- `20` `TRIAGE_REQUIRED`: pause and triage (`FORCE_ENERGY_CONFLICT_TRIAGE`, `LOGIT_DIVERGENCE_TRIAGE`, `LOSS_SPIKE_TRIAGE`, etc.).
- `25` `PROBE_RECOMMENDED`: NEVER kill; launch a non-destructive fork probe (`PLATEAU_PROBE_RECOMMENDED`, `SUSPECT_PROBE_REQUIRED`, `GNS_BATCH_RAMP_PROBE`).
- `10` `WARN_WATCH`: NEVER kill; log precursor drift (`PRECURSOR_GRAD_DRIFT_WARN`, `SLOWDOWN_WARN`).
- `0` `HEALTHY`.

## Pillar Entry Points
1. **Shared Core & Ledger v2**: `extract_handoff_state.py` enforces `RUN_START`, `PROBE_RESULT`, and `DEAD_END` lineage, budget (`<= 0.10`), and rollback quota (`<= 2`). All locked contracts must match the `baseline/*` Git tag via `_load_locked_contract`.
2. **Pillar A (Contracts & Anti-Cheating)**:
   - `check_training_health.py --mode preflight --health <h.json> --preflight-probes-json <p.json> --contract <c.json> --out-baseline <b.json>`
   - `check_eval_integrity.py --mode {split-gate,claim-gate,holdout-audit,lint-anti-cheat}`
3. **Pillar B (Live Dynamics & Probes)**:
   - `check_training_health.py --mode {early-check,monitor}`
   - `check_fork_probe.py --mode {compare-forks,spike-triage,pathology-zoo}`
   - Telemetry adapter: `templates/flight-guard/flight_telemetry.py` (stdlib core, optional lazy `torch`).
4. **Pillar C (References)**:
   - [SCHEMAS_V2.json](references/SCHEMAS_V2.json) — normative schemas, ceilings, triggers, and `pathology_zoo`.
   - [PLAYBOOK_INDEX.md](references/PLAYBOOK_INDEX.md) — symptom-to-probe index over curated external assets.
   - [QUARANTINE_OVERLAY.md](references/QUARANTINE_OVERLAY.md) — banned anti-cheat patterns overriding external guides.
