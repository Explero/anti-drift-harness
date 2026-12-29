# Kickoff Domain Profile — Software Engineering (CLI / Backend / Tools)

## Initialization Mode
- Always initialize under `<PROJECTS_ROOT>/<project_slug>` (strict ASCII slug, no spaces/CJK) with `--gpu01-info N/A-local-only` (or set `ANTI_DRIFT_PROJECTS_ROOT`):
  ```bash
  python -B -O "<SKILLS_DIR>/handoff/scripts/extract_handoff_state.py" --projects-root "<PROJECTS_ROOT>" --init <project_slug> --gpu01-info N/A-local-only
  ```

## Framing Checks
- `--init` commits the local scaffold on `main`, installs a safe `.gitignore` if absent, and switches to `dev/workspace`. Track remote experiments in their own Git repo when used.
- Keep raw data, checkpoints and sealed hold-outs outside Git. On POSIX, seal frozen data directories with `chmod 0555 <dir>` and files with `chmod 0444 <file>`. Commit `DATASET_CARD.md`, `data.sha256` and `split_manifest.json`. Generate `data.sha256` with `sha256sum <file>` and verify using `sha256sum -c data.sha256` from the recorded data root.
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
