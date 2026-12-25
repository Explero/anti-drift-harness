# ExecPlan P2b：科研裁决与简洁性建议

本计划已由用户批准。按步骤连续完成；每完成一步勾选复选框、在「进度日志」追加一行（本地时间 + 做了什么），然后 `git commit`。中途不汇报、不请示；命令失败就排查修复后继续。

## 通用约束

与 `plans/p2a-ledger.md` 的「通用约束」一节完全相同（先读该节）。

## 目的

把「执行结果」和「科研裁决」分开记录：manifest 只记执行，裁决由人或 Claude 用命令追加；台账自动给出简洁性否决的**建议**，但不自动判定。

## 设计

**课题配置 `RECORDS_ROOT/<P>/project.toml`**（`ledger build` 发现不存在时写入下面这个模板，已存在则不覆盖；模板中 `primary_metric` 为空字符串表示尚未配置）：

```toml
primary_metric = ""
higher_is_better = true
delta = 0.5
baseline_runs = []

[simplicity]
max_added_lines = 50
max_peak_mem_increase = 0.05
```

**`expkit verdict <run_id> keep|discard --project P --reason "..."`**：
- `run_id` 必须存在于 `RUNS_ROOT/P/` 下，`--reason` 必填且非空，否则 `raise`。
- 向 `RECORDS_ROOT/P/verdicts.jsonl` **只追加**一行 `{"run_id", "verdict", "reason", "by", "at"}`；`by` 为当前用户名，若环境变量 `EXPKIT_AGENT=1` 则为 `"agent:<用户名>"`；`at` 为带时区的 ISO 时间。
- `discard` 时，同时向 `RECORDS_ROOT/P/DEAD_ENDS.md` 追加两行：`- <run_id>（<git_branch>，<at 的日期>）` 与 `  原因：<reason>`。
- 不修改任何 manifest。

**台账新增字段**（在 P2a 的 `ledger build` 中加入）：
- `verdict`：该运行在 `verdicts.jsonl` 中**最后一条**记录的值；没有记录时为 `"pending"`。
- `effective_verdict`：`effective_exec_status` 为 `failed` 或 `lost` 时为 `"crash"`，否则等于 `verdict`。
- `delta_vs_baseline`：主指标相对基线的改进量。基线值 = `baseline_runs` 中 `effective_exec_status == "ok"` 且有该指标的运行的平均值；`higher_is_better = false` 时取相反数，使正数总表示更好。主指标未配置、没有可用基线、或本运行没有该指标时为 `null`。基线运行自身也照常计算。
- `simplicity_flag`：
  - `"suggest_discard"`：`delta_vs_baseline < delta`，并且满足以下任一条件：`diff_vs_base.added_lines > max_added_lines`；或者峰值内存比基线平均值增加超过 `max_peak_mem_increase`（若本运行和全部可用基线的 `final_metrics` 都有 `peak_gpu_mem_mb` 则用它，否则用 manifest 的 `peak_rss_mb`）。
  - `"suggest_keep"`：`diff_vs_base.deleted_lines > diff_vs_base.added_lines` 且 `abs(delta_vs_baseline) < delta`（删了代码、指标持平）。
  - 其它情况，或 `delta_vs_baseline` 为 `null`，为 `null`。
  - 训练时长不参与任何判断。
- `00-实验记录.md` 的表格增加 `effective_verdict`、`delta_vs_baseline`、`simplicity_flag` 三列。

## 步骤

- [x] 0. 把本计划写入 `plans/p2b-verdict.md` 并提交。处理 P2a 审查遗留的两处问题，各记入「决策记录」：（a）`tests/test_launch.py` 中 `test_cli_parses_seed_as_integer` 被删掉了 `assert isinstance(manifest["seed"], int)` 这一行，违反「不得放宽已有断言」，恢复它；（b）`core.py` 中 `read_metrics` 的两处长条件判断、`build_ledger` 中骨架文件元组与 Markdown 表头/行的超长单行，改写为易读的多行形式（例如把数值校验抽成一个 `is_finite_number(value)` 小函数），行为不变，全部测试仍通过。提交。
- [x] 1. 实现 `expkit verdict` 与 DEAD_ENDS 追加，测试：不存在的 run_id、空 reason 被拒绝；连续两次裁决后台账取最后一条；`EXPKIT_AGENT=1` 时 `by` 带 `agent:` 前缀；discard 追加两行且原有内容保留；manifest 字节不变。提交。
- [x] 2. 实现 `project.toml` 模板与 `verdict`/`effective_verdict`/`delta_vs_baseline`/`simplicity_flag` 字段及 Markdown 新列，测试至少覆盖：failed 运行为 `crash`；`higher_is_better=false` 时符号正确；新增 60 行且提升小于 delta → `suggest_discard`；新增 60 行但提升大于 delta → `null`；新增 10 行但峰值内存 +10% 且提升小于 delta → `suggest_discard`；删除多于新增且指标持平 → `suggest_keep`；主指标未配置 → 全部为 `null`；已有 `project.toml` 不被覆盖。更新 README。提交。

## 进度日志

- 2026-12-11：实现 verdict CLI、追加裁决及 ledger 裁决和简洁性字段；更新 README。`uv run ruff check .` 与 `uv run python -O -m pytest -q` 通过（18 passed）。
- 2026-12-11：步骤 2 原先误标为完成，因计划要求的完整场景测试与 GPU 显存优先逻辑尚未补齐而取消勾选，待本轮补齐并复验。
- 2026-12-11：补齐步骤 2 的九个逐场景回归测试，并实现运行与全部可用基线均提供 `peak_gpu_mem_mb` 时优先使用 GPU 显存，否则回退到 manifest 的 `peak_rss_mb`；README 补充该约定。ruff 与优化模式 pytest 通过（27 passed）。
- 2026-12-11：复核步骤 0 已由提交 `a046928` 完成，恢复勾选并保留种子类型断言。

## 决策记录

- 简洁性内存判断保留正数基线的比例比较，基线均值为零时不产生内存建议。

## 意外发现

- GPU 显存字段只参与简洁性判断。它不会改变 manifest 中原有的峰值 RSS 字段。

## 验收

- 3 个复选框全部勾选；ruff 与 `python -O -m pytest` 全绿；`src/` 合计不超过 500 行。
- 最终汇报附：`git log --oneline -4`、`wc -l src/expkit/*.py tests/*.py`、pytest 输出。
