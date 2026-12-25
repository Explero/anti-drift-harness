# ExecPlan P3a：评测资产冻结与测试集门禁

本计划已由用户批准。按步骤连续完成；每完成一步勾选复选框、在「进度日志」追加一行（本地时间 + 做了什么），然后 `git commit`。中途不汇报、不请示；命令失败就排查修复后继续。勾选前确认该步要求的每项测试都已写好并通过。

## 通用约束

与 `plans/p2a-ledger.md` 的「通用约束」一节相同（先读该节），另加：每步验收要求 `uv run ruff check .`、`uv run ruff format --check .`、`uv run python -O -m pytest -q` 全部通过；不得用 `# noqa`、调大 `line-length` 或删规则来绕过检查；不得删除或放宽已有测试的断言。

## 目的

让「数据划分、规范化、评测代码」（课题仓库中的 `prepare_and_eval/`）在冻结后无法被悄悄改动，并让测试集只能通过一个留痕的、只有人能执行的命令读取。

## 设计

**冻结记录** `RECORDS_ROOT/<P>/frozen.json`：`{"protected_tree_sha", "git_sha", "frozen_at", "by", "history": [...]}`。

**`expkit freeze --project P`**（在课题仓库根目录执行）：
- 工作树必须干净；`prepare_and_eval/` 必须存在于 HEAD；环境变量 `EXPKIT_AGENT=1` 时拒绝。
- 若 `frozen.json` 已存在：值相同则提示「已冻结」并正常退出；值不同则拒绝，除非加 `--refreeze --reason "..."`（reason 必填），此时把旧记录追加进 `history` 后更新。
- 写完后在 `RECORDS_ROOT` 提交（提交信息 `freeze: <P> <sha7>`）。

**`launch` 新增检查**（项目名取 `--project`）：
1. 若 `RECORDS_ROOT/P/frozen.json` 存在，manifest 的 `protected_tree_sha` 必须与之相等，否则拒绝并说明「prepare_and_eval/ 自冻结后已改动」。不存在时照常启动（冻结前阶段）。
2. `project.toml` 新增键 `test_markers = []`（模板同步更新）。若 `RECORDS_ROOT/P/project.toml` 存在且 `test_markers` 非空，任何 marker 出现在配置文件内容或训练命令的任一参数中，都拒绝启动。

**`expkit eval-test --project P --run <run_id> -- <命令…>`**：
- `EXPKIT_AGENT=1` 时拒绝；`frozen.json` 必须存在；该运行 manifest 的 `protected_tree_sha` 必须等于冻结值；该运行 `exec_status` 必须为 `ok`。
- 在该运行的快照目录 `code/` 中同步执行命令；占位符 `{python}`（manifest 中的解释器）、`{run_dir}`、`{code_dir}`、`{out_dir}`；`out_dir = <run_dir>/test_eval/<时间戳>/`，日志写入其中的 `eval.log`。
- 无论命令成功与否，都向 `RECORDS_ROOT/P/test_reads.jsonl` 追加一行 `{"run_id", "at", "by", "command", "exit_code", "out_dir"}`，并在 `RECORDS_ROOT` 提交。命令的退出码作为 `eval-test` 的退出码。
- manifest 中的 `test_read` 字段保持为 0（它表示 `launch` 从不读测试集）；测试集读取次数以 `test_reads.jsonl` 为准。

**台账**：每行新增 `test_reads`（该运行在 `test_reads.jsonl` 中的条数）；`00-实验记录.md` 表格新增该列，并在表格前加一行「测试集累计读取 N 次」。

## 步骤

- [x] 0. 把本计划写入 `plans/p3a-freeze.md` 并提交。P2 审查遗留：（a）`00-实验记录.md` 中的浮点数显示为四位小数（如 `-0.0100`），`ledger.jsonl` 保留原始值；补测试。（b）`core.py` 已有 534 行，按职责拆成模块（例如 `launch.py`、`ledger.py`、`mlflow_sync.py`），**行为不变**、已有测试不改断言即通过；拆分后 `src/` 的总行数上限改为 1000 行，不要为了行数压缩代码。提交。
- [x] 1. 实现 `freeze` 与 `launch` 的两项新检查，测试：未冻结时正常启动；冻结后改动并提交 `prepare_and_eval/` 中的文件再启动被拒绝；冻结后改动其它目录正常启动；`EXPKIT_AGENT=1` 时 `freeze` 被拒绝；不同值且无 `--refreeze` 时被拒绝，带 `--refreeze --reason` 时 `history` 多一条；marker 出现在配置内容中、出现在命令参数中都被拒绝；`test_markers` 为空时不检查。提交。
- [x] 2. 实现 `eval-test` 与台账的 `test_reads`，测试：`EXPKIT_AGENT=1` 被拒绝；未冻结被拒绝；运行的 `protected_tree_sha` 与冻结值不同被拒绝；失败运行被拒绝；成功执行后 `test_reads.jsonl` 多一行、台账该运行 `test_reads == 1`、Markdown 出现「测试集累计读取 1 次」；命令失败时也记录且退出码透传。提交。
- [x] 3. 端到端验收（真实仓库，非 tmp_path）：在 `/tmp/expkit-p3a` 建演示仓库（含 `prepare_and_eval/split.py`、`configs/a.yaml`、`train.py`），项目名 `expkit-p3a`，用绝对路径的 expkit：`freeze` → `launch --foreground` 成功 → 改 `prepare_and_eval/split.py` 并提交 → `launch` 被拒绝（贴出错误信息）→ 还原并提交 → 在 `project.toml` 写 `test_markers = ["test.csv"]`，用含 `test.csv` 的命令 `launch` 被拒绝（贴出错误信息）→ `EXPKIT_AGENT=1 expkit eval-test ...` 被拒绝（贴出错误信息）→ 不带该变量执行 `eval-test` 成功 → `ledger build --no-mlflow` 后贴出 `00-实验记录.md` 全文与 `test_reads.jsonl`。提交（只提交 exp-kit 的改动）。

## 进度日志

- 2026-12-11 12:00 PST — 补充 Markdown 浮点四位小数回归测试并通过；按职责拆分 core.py 为 common、launch、ledger、mlflow_sync 模块，更新调用与测试导入。Ruff 检查、格式检查及优化模式 pytest 全部通过（31 passed）。
- 2026-12-11 07:28 PST — 新增 freeze 命令、launch 冻结与测试 marker 检查、project.toml 模板字段，以及步骤 1 的回归测试。Ruff 检查、格式检查及优化模式 pytest 全部通过（39 passed）。

- 2026-12-11 07:44 PST — 实现 eval-test、测试集读取台账字段与 CLI 退出码透传；三项检查通过（43 passed）。
- 2026-12-11 07:47 PST — 在 `/tmp/expkit-p3a` 完成真实仓库端到端验收：冻结、成功训练、冻结资产改动拦截、test marker 拦截、agent eval 拦截、人工 eval 成功及 ledger build；三项检查通过（43 passed）。

## 决策记录

## 意外发现

- 初次执行 `git revert` 时误在 exp-kit 仓库运行，立即用反向 revert 恢复并移除这两个临时提交；演示仓库随后按计划完成 revert，最终 exp-kit 历史仅保留本步骤提交。

## 验收

- 4 个复选框全部勾选；三项检查全部通过；`src/` 合计不超过 1000 行。
- 最终汇报附：`git log --oneline -6`、`wc -l src/expkit/*.py tests/*.py`、pytest 输出、步骤 3 要求贴出的全部内容。

- 2026-12-11 11:?? PST — 写入计划并通过字节数、SHA-256 校验；已提交计划。检查基线时发现 `core.py` 当前 534 行，Markdown delta 尚未格式化；`core.py` 模块拆分和针对四位小数的测试仍未完成，因此步骤 0 未勾选。
