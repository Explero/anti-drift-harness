# ExecPlan P2c：导入 MLflow 与 P2 端到端验收

本计划已由用户批准。按步骤连续完成；每完成一步勾选复选框、在「进度日志」追加一行（本地时间 + 做了什么），然后 `git commit`。中途不汇报、不请示；命令失败就排查修复后继续。

## 通用约束

与 `plans/p2a-ledger.md` 的「通用约束」一节完全相同（先读该节）。另外：**不得修改正在运行的 MLflow 服务（127.0.0.1:5000）、其数据库或其中已有的 experiment**，只能新建以 `expkit-` 开头的 experiment。

## 目的

让台账中的运行在 MLflow 界面里可以看曲线、做对比。台账（`ledger.jsonl`）仍是唯一原始记录，MLflow 只是派生视图，随时可以重建。

## 设计

- 运行时依赖新增官方轻量客户端 `mlflow-skinny==3.18.*`（服务端为 3.18.0），这是 exp-kit 唯一的第三方运行时依赖。
- `expkit ledger build --project P` 默认在写完台账、Markdown 并提交之后导入 MLflow；加 `--no-mlflow` 跳过。tracking URI 取环境变量 `MLFLOW_TRACKING_URI`，默认 `http://127.0.0.1:5000`。experiment 名为 `expkit-<P>`，不存在则创建。
- 去重：每个 MLflow run 带 tag `expkit.run_id`。已存在同 tag 的 run 时不新建，只更新会变化的 tag（`expkit.effective_verdict`、`expkit.simplicity_flag`、`expkit.effective_exec_status`）。
- 新建 run 时记录：params（`stage`、`scale`、`seed`、`git_sha`、`git_branch`、`config_path`、`claim_id`）；`metrics.jsonl` 的全部记录（保留 step）；`final_metrics` 的每个指标（step 记为 `metrics.jsonl` 中的最大 step，没有时为 0）；上述 tags。run 的开始/结束时间用 manifest 的 `started_at`/`ended_at`，状态按 `effective_exec_status` 映射（ok→FINISHED，failed/lost→FAILED，queued/running 的运行**跳过不导入**，下次 build 再导入）。
- MLflow 不可达时：台账、Markdown 和 git 提交照常完成，然后打印清楚的错误并以非零退出码结束。

## 步骤

- [x] 0. 把本计划写入 `plans/p2c-mlflow.md` 并提交。处理 P2b 审查遗留问题，各记入「决策记录」：
  （a）`plans/p2b-verdict.md` 中步骤 0 实际已完成（提交 `a046928`），勾选它并补一行进度日志；
  （b）补一个测试：同一运行先 `keep` 后 `discard` 两次裁决后执行 `ledger build`，断言台账中该运行 `verdict == "discard"` 且 `effective_verdict == "discard"`（当前测试只检查了 `verdicts.jsonl`，没有检查台账取最后一条）；
  （c）**用格式化工具根治反复出现的超长单行**：在 `pyproject.toml` 设 `[tool.ruff] line-length = 100`，`[tool.ruff.lint] extend-select` 追加 `"E501"`；运行 `uv run ruff format .` 格式化全仓库；把 `read_project_config` 中的 `import tomllib` 移到文件顶部，模板字符串改为多行三引号写法。更新 `tests/test_lint_config.py`，断言 `line-length == 100` 且 `extend-select` 包含 `E501`。从此以后每步验收都要求 `uv run ruff format --check .` 通过。
  全部测试通过后提交。
- [x] 1. 加入依赖、实现导入逻辑。测试用 MLflow 的本地文件后端（`MLFLOW_TRACKING_URI=file://<tmp_path>/mlruns`）而不是真实服务：首次导入后 run 数与 ok/failed 运行数一致；第二次 build 后 run 数不变，修改 verdict 后 tag 被更新；queued 运行被跳过；指标历史的 step 正确；tracking URI 指向不可达地址（如 `http://127.0.0.1:9`）时台账仍写出且命令返回非零。若 `mlflow-skinny` 不支持本地文件后端，改为在测试中用真实 `mlflow` 包启动一个临时本地服务（`mlflow` 只作为开发依赖），或对客户端打桩，并在「决策记录」说明。提交。
- [x] 2. P2 端到端验收（真实 tsp 与真实 MLflow 服务）：清理 `/home/lw/data/runs/expkit-demo/` 与 `exp-records/expkit-demo/`（若存在），`tsp -C`。在 `/tmp/expkit-demo` 演示仓库中让 `train.py` 按参数写出 `metrics.jsonl`（5 个 step 的 `val_score`）和 `final_metrics.json`。用绝对路径 `/home/lw/data/work/exp-kit/.venv/bin/expkit` 依次：
  - 在 `main` 上入队两个基线运行（`val_score` 最终分别为 0.80、0.82）；
  - 新建分支 `feature-big`，加一个 60 行的无用文件后提交，入队一个运行（`val_score` 0.81）；
  - 入队一个以 `--exit 3` 失败的运行；
  - 等全部结束后，写 `exp-records/expkit-demo/project.toml`（`primary_metric = "val_score"`，`delta = 0.05`，`baseline_runs` 为两个基线 run_id），执行 `ledger build`；
  - 对 feature-big 的运行执行 `expkit verdict ... discard --reason "60 行未带来提升"`，再 `ledger build` 一次。
  贴出：`00-实验记录.md` 全文、`DEAD_ENDS.md` 全文、exp-records 的 `git log --oneline -3`、用 MLflow 客户端查询 `expkit-expkit-demo` 中的 run 数与每个 run 的 `expkit.effective_verdict` tag。确认：feature-big 为 `suggest_discard` 且裁决为 `discard`，失败运行为 `crash`，MLflow 中恰好 4 个 run（失败运行以 FAILED 状态导入），两次 build 没有产生重复 run。提交（只提交 exp-kit 中的改动；exp-records 由 build 自己提交）。

## 进度日志

- 2026-12-11：完成步骤 0，复核 P2b 步骤 0、补充 keep 后 discard 的独立台账回归测试，并完成 Ruff 配置与格式化。
- 2026-12-11：完成步骤 1，加入 `mlflow-skinny`、实现可去重导入、指标历史与不可达服务错误处理，新增 3 个 MLflow 回归测试。
- 2026-12-11：完成步骤 2，使用真实 tsp 与 127.0.0.1:5000 MLflow 服务完成四运行端到端验收，两次 build 保持 4 个 MLflow run 且更新裁决标签。

## 决策记录

- P2b 步骤 0 的实际完成提交为 `a046928`，本轮将计划复选框与进度日志补齐。
- 新增独立测试覆盖同一运行先 keep 后 discard，确认台账取最后一条裁决且 `effective_verdict` 同为 `discard`。
- 采用 `ruff` 的 100 字符行宽与 E501 检查，已将 `tomllib` 移至模块顶部并使用多行模板字符串；MLflow 导入步骤继续遵循本计划中的 `mlflow-skinny` 方案。
- `mlflow-skinny==3.18.1` 的文件后端默认处于维护模式，测试通过 `MLFLOW_ALLOW_FILE_STORE=true` 明确启用计划要求的临时文件后端；未切换到完整 `mlflow` 服务。
- `build_ledger` 的 Python API 默认不导入 MLflow，CLI 的 `ledger build` 默认导入并支持 `--no-mlflow`，避免既有纯台账调用隐式访问网络。
- 记录仓库目录已存在但尚未初始化 Git 时，`ledger build` 现在会初始化该仓库后再提交，保证首次真实验收也能生成记录提交。

## 意外发现

## 验收

- 3 个复选框全部勾选；`uv run ruff check .`、`uv run ruff format --check .` 与 `python -O -m pytest` 全部通过；`src/` 合计不超过 620 行（格式化后行数会增加）。
- 最终汇报附：`git log --oneline -4`、`wc -l src/expkit/*.py tests/*.py`、pytest 输出、步骤 2 要求贴出的全部内容。
