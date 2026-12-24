# exp-kit

A small Python 3.12 CLI that snapshots a Git commit and queues a reproducible training run with task-spooler (`tsp`).

## Install

Install `uv` and `task-spooler`, then run `uv sync` in this repository. The project installs the `expkit` console command in `.venv/bin`.

## Use

From a clean Git repository with a tracked config:

```sh
cd /path/to/project
<EXPKIT_VENV>/bin/expkit launch \
  --project demo --config configs/a.yaml --seed 0 \
  --python /path/to/training-env/bin/python -- \
  {python} train.py --cfg {config} --out {run_dir}
<EXPKIT_VENV>/bin/expkit status --project demo
```

Call `expkit` using its absolute path in the exp-kit virtual environment, including when launching from another repository. `--python` selects the training interpreter. The launch command accepts `--scale`, `--stage`, `--claim`, `--base`, and `--foreground`. Placeholders include `{python}`, `{config}`, `{seed}`, `{run_dir}`, and `{code_dir}`.

## Run record

Each run stores `manifest.json` with its ID, project, scale, stage, claim, repository and Git source, base comparison, protected tree hash, config and hash, seed, command, Python and package versions, GPU, host, timestamps, exit code, peak RSS, execution status, tsp job ID, and test-read count. The run directory also contains the Git snapshot, pip freeze output, training log, and resource timing.

`tsp` runs jobs in its queue, one at a time using the configured task-spooler socket. `expkit status` reports queued, running, completed, failed, or lost jobs without changing manifests.

## 注意事项

- 有任务运行时不要执行 `tsp -C`。
- 删除运行目录前，先用 `tsp -l` 确认对应任务已结束。
- `--python` 必须是训练环境的 Python 3 解释器。
- 课题仓库不能含 git 子模块。
- agent 只能在课题冻结后运行。

## Ledger

Training code may write `final_metrics.json` as a JSON object of finite numeric validation metrics and `metrics.jsonl` as one JSON object per line with integer `step`, string `name`, and finite numeric `value` fields. Both files are optional. Invalid metric files are recorded as `metrics_error` without excluding the run. `final_metrics.json` may include `peak_gpu_mem_mb` for GPU memory comparisons.

Build or refresh a project ledger with `expkit ledger build --project demo`. The command reads runs from `EXPKIT_RUNS_ROOT` (default `~/.local/share/expkit/runs`) and writes `ledger.jsonl` and `00-实验记录.md` under `EXPKIT_RECORDS_ROOT` (default `~/.local/share/expkit/records`). The records root is initialized as a Git repository when needed.

Record a human research decision with `expkit verdict RUN_ID keep|discard --project demo --reason "..."`. Decisions append to `verdicts.jsonl`; discards also append to `DEAD_ENDS.md`. Pass `--reset-worktree <path>` on `discard` to safely remove a verified secondary worktree for the discarded branch after logging. On `keep`, `expkit` enforces pre-registered `target_slices` (comparing `slice_metrics.json` against `--baseline-run` or `baseline_runs`), optional Stage-4 leave-one-out ablation (`--ablation-json <path>`), and optional `--strict-simplicity` rejection when flagged `suggest_discard`.

Inspect Top-K regressions and improvements on `dev-diag` or `val` (enforcing `FINAL_TEST_FORBIDDEN` without altering `error_receipts` or `CASE_TARGETING_FORBIDDEN`):

```sh
expkit inspect-errors <run_id> --project demo --compare-to <base_id> --diff-table --top-k 5
```

Configure `primary_metric`, `higher_is_better`, `delta`, and `baseline_runs` in the generated `project.toml`. Pass `--with-chem-templates` to `expkit init-project` to also scaffold `prepare_and_eval/r2_sanity_gates.py` (Y-Scrambling + Overfit N=32 + Floor baseline + Tanimoto split guard) and `prepare_and_eval/VAULT_HOLDOUT.md` (`chmod 700` vault + Apptainer read-only mount runbook).
