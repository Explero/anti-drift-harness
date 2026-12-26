# Kickoff Domain Profile — Software Engineering (CLI / Backend / Tools)

## Initialization Mode
- Always initialize with `--gpu01-info N/A-local-only`:
  ```bash
  python -B -O "<SKILLS_DIR>/handoff/scripts/extract_handoff_state.py" --project-dir "<ProjectDir>" --init <ProjectName> --gpu01-info N/A-local-only
  ```

## Framing Checks
1. **Reuse-Before-Build Audit**: Inventory existing repo modules, stdlib capabilities, and mature OSS libraries before approving any new abstraction or custom glue.
2. **Walking Skeleton E2E Smoke**: Define one real end-to-end command/API path (`smoke_cmd`) that exercises real inputs and exits `0` in `<= 15s` before adding secondary features or optimizations.
3. **Starter-Kit & Baseline Anchor**:
   - Bootstrap new standalone repos from `templates/starter-kit/` (`contract.template.json` -> `contract.json` with `anchor_type: "local_baseline"`).
   - Once Phase 0 passes, seal the v0 baseline with an annotated or signed `baseline/<name>/v0` Git tag so `--lint` and `--boot` verify `frozen_paths` and `smoke_cmd`.
4. **Acceptance Boundary (DoD-1 & DoD-2)**:
   - **DoD-1**: Positive and negative unit tests covering malformed inputs, fail-closed parsers, and exact error codes (zero bare `assert`, `python -B -O` safe).
   - **DoD-2**: Real CLI/entrypoint verification (never mocked-out) run via `verify_runner.py` to emit a tamper-evident `VERIFY_RECEIPT.json`.

## 3-State Exit Contract (Embed in `Phase_0_Contract.md`)
- `DONE`: All `VERIFY` checks pass with a valid `VERIFY_RECEIPT.json`.
- `INCOMPLETE`: Step/time budget hit cleanly; checkpoint state in `PROGRESS.json`.
- `BLOCKED`: Missing credentials, ground truth, or spec contradiction; write `BLOCKED.json` and verify with `verify_runner.py --verify-blocked BLOCKED.json`.
