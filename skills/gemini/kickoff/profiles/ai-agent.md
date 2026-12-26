# Kickoff Domain Profile — AI Agent, Harness & Eval Systems

## Initialization Mode
- Always initialize under `<PROJECTS_ROOT>/<project_slug>` (strict ASCII slug, no spaces/CJK) with `--gpu01-info N/A-local-only` (or set `ANTI_DRIFT_PROJECTS_ROOT`):
  ```bash
  python -B -O "<SKILLS_DIR>/handoff/scripts/extract_handoff_state.py" --projects-root "<PROJECTS_ROOT>" --init <project_slug> --gpu01-info N/A-local-only
  ```

## Framing Checks
- `--init` commits the local scaffold on `main`, installs a safe `.gitignore` if absent, and switches to `dev/workspace`. Track remote experiments in their own Git repo when used.
- Keep raw eval inputs, checkpoints and sealed hold-outs outside Git. On POSIX, seal frozen data directories with `chmod 0555 <dir>` and files with `chmod 0444 <file>`. Commit `DATASET_CARD.md`, `data.sha256` and `split_manifest.json`. Generate `data.sha256` with `sha256sum <file>` and verify using `sha256sum -c data.sha256` from the recorded data root.
1. **Replayable Fixed-Denominator Slice**: Define a frozen eval/task slice with locked denominator (`n_eval == n_expected`) before tuning prompts or tools. Timeouts, rate limits, malformed tool calls, and empty outputs MUST count as failures — never dropped.
2. **Failure-Mode Taxonomy**: Inspect raw traces (`history.jsonl` / logs) to categorize concrete failure modes before proposing new agent steps, retries, or prompts.
3. **Tool, Hook & Permission Contract**:
   - Enforce strict `Prompt <-> Tool Schema` parity (every tool name, flag, enum, and exit state in prompts must match runtime schemas).
   - Log exact effective config per run (`model`, `temperature`, `prompt_sha`, `tool_schema_sha`, commit SHA, retry budget).
   - Report `pass@1` under a fixed attempt budget; run deterministic invariants (exit codes, JSON schemas, unit tests) before any LLM-as-Judge.
4. **Walking Skeleton & Receipt Path**: Wire one replayable end-to-end eval slice through `verify_runner.py` -> `VERIFY_RECEIPT.json` before scaling task count or adding multi-agent orchestration.

## 3-State Exit Contract (Embed in `Phase_0_Contract.md`)
- `DONE`: Fixed-denominator eval & deterministic `VERIFY` checks pass with `VERIFY_RECEIPT.json`.
- `INCOMPLETE`: Step/budget cap reached cleanly; checkpoint progress in `PROGRESS.json`.
- `BLOCKED`: Missing API access, ground-truth labels, or contradictory spec; emit `BLOCKED.json` and prove with `verify_runner.py --verify-blocked BLOCKED.json`.
