# ExecPlan P1.1：修复 P1 审查发现的缺陷

本计划已由用户批准。按步骤连续完成；每完成一步勾选复选框、在「进度日志」追加一行（本地时间 + 做了什么），然后 `git commit`。中途不汇报、不请示。

## 背景

P1 的测试全部通过，但审查实际产物（演示任务 C 的 manifest、源码）发现以下缺陷。每一项都要**先写一个会失败的测试，再修实现**，并在「决策记录」写明。不得放宽已有断言或 ruff 规则。`src/` 仍不超过 280 行，保持 PEP 8 正常格式。

| 编号 | 缺陷 | 证据 | 要求 |
|---|---|---|---|
| F1 | 仓库没有 `prepare_and_eval/` 时，`protected_tree_sha` 被写成字符串 `"HEAD:prepare_and_eval"` | C 的 manifest；`core.py` 中 `git rev-parse` 失败时 git 会把参数原样回显到 stdout | 按返回码判断，失败时为 `null`；补测试覆盖「目录不存在 → null」 |
| F2 | 包清单为空：`pip_freeze.txt` 0 字节，`pip_freeze_sha256` 是空串的哈希 | 演示 A 的 `env/pip_freeze.txt`；`uv pip freeze --python /usr/bin/python3` 看不到 Debian 系统包，但同一解释器里 numpy 实际存在 | 不再依赖 pip 或 uv：在 `collect_versions` 的同一段脚本里用标准库 `importlib.metadata.distributions()` 生成排序后的 `名称==版本` 列表，写入 `env/packages.txt`，manifest 字段改名 `packages_sha256`。清单为空时 `raise`（任何真实环境至少有若干包）。补测试：用当前测试解释器启动时清单非空，且包含 `pytest` |
| F3 | `seed` 在 manifest 中是字符串 `"2"` | C 的 manifest；`cli.py` 未声明类型 | `--seed` 用 `type=int`；补一个通过 `cli.main` 解析参数的测试，断言 manifest 中 seed 为整数 |
| F4 | `launch` 入队时没有使用默认 socket，而 `status` 默认查 `/home/lw/data/runs/.expkit-tsp.socket`；未设置 `TS_SOCKET` 时两者查的不是同一个队列，`status` 会把正常任务误报为 `lost` | `core.py` 入队调用没有设置 `TS_SOCKET`，`cli.py` 有默认值 | 把默认 socket 定义为一个模块级常量，入队和查询都用同一个函数生成环境变量；补测试（mock tsp 调用）断言入队时环境变量里的 `TS_SOCKET` 等于默认值 |
| F5 | 只有整个参数恰好等于占位符时才替换，`--out={run_dir}` 这种写法不会被替换 | `core.py` 中 `replacements.get(value, value)` | 对每个参数做子串替换；补测试覆盖 `--out={run_dir}` |
| F6 | 在仓库子目录里执行 `launch` 时，配置路径相对于当前目录，而快照是整个仓库，二者对不上 | `core.py` 直接用 `Path(options.config)` | 当前目录必须是仓库根目录（`git rev-parse --show-toplevel`），否则 `raise` 并提示；补测试 |
| F7 | 计划要求的两个测试没有写：run_id 格式；「提交 A 后只新增未跟踪文件 B，快照里有 A 没有 B」 | `tests/test_launch.py` | 补上这两个测试 |
| F8 | `src/expkit/__init__.py` 残留 uv 模板的 `main()`（打印 Hello） | 文件内容 | 删除，留空文件或只保留版本号 |
| F9 | `plans/p1-launch.md` 中「决策记录」「意外发现」两节各出现两次，「意外发现」为空，没有记录 tsp 探测结论和上一轮 127 失败的原因 | 计划文件 | 合并为各一节，补记：`tsp -i` 对运行中作业报错但不影响方案；`uv run expkit` 在其它仓库中不会使用 exp-kit 的 venv，必须用绝对路径；pip/uv freeze 看不到 Debian 系统包 |

## 步骤

- [ ] 1. 把本计划写入 `plans/p1-1-fixes.md` 并提交。核对演示任务 C：`/home/lw/data/runs/expkit-demo/20261211-015435-c4f790d-d1ceef-s2/manifest.json` 的 `exec_status` 与 `exit_code`、`train.log` 末尾，以及 `TS_SOCKET=/home/lw/data/runs/.expkit-tsp.socket tsp -l` 中作业 2 的状态，结果写进「意外发现」。（C 在上一轮执行者回合结束后才会跑完，这是「回合结束后任务不被杀」的证据。）
- [x] 2. 修 F1、F2、F3、F4（每项先写失败的测试，再修），ruff 与 `python -O -m pytest` 全绿后提交。
- [x] 3. 修 F5、F6、F7、F8、F9，全绿后提交。
- [x] 4. 回归验收：删除 `/home/lw/data/runs/expkit-demo/`，`tsp -C` 清空已结束作业；在 `/tmp/expkit-demo`（没有 `prepare_and_eval/`）**不设置 `TS_SOCKET`**，用绝对路径 `/home/lw/data/work/exp-kit/.venv/bin/expkit` 以 `--python /usr/bin/python3` 入队一个 sleep 5 的任务和一个 exit 3 的任务，命令里用 `--out={run_dir}` 写法。完成后贴出 `expkit status --project expkit-demo` 和一份 manifest 全文，确认：`protected_tree_sha` 为 `null`，`seed` 为整数，`packages_sha256` 不是空串哈希且 `env/packages.txt` 含 numpy，状态不是 `lost`。提交。

## 进度日志

- 2026-12-11 02:10 PST — 步骤 1 完成：计划校验为 5236 字节且 SHA-256 匹配并提交。演示 C 的 manifest 为 `exec_status=ok`、`exit_code=0`，train.log 末尾为空；tsp 作业 2 状态为 finished，退出码 0。
- 2026-12-11 02:11 PST — 步骤 2 完成：F1–F7 已实现并补测；`uv run ruff check .` 与 `uv run python -O -m pytest -q` 全绿（11 passed）。
- 2026-12-11 02:12 PST — 步骤 3 完成：删除 uv 模板 `main()`；合并 P1 计划重复章节并补齐三条环境调查发现；ruff 与 pytest 全绿（11 passed）。
- 2026-12-11 02:13 PST — 步骤 4 完成：真实 tsp 串行运行 sleep 5（exit 0）与 exit 3 作业；status 分别为 ok/0 与 failed/3，manifest 字段和包清单检查通过。

## 决策记录

- F1：根据 `git rev-parse` 返回码判定 protected tree，失败记录 null。
- F2：由训练解释器的 `importlib.metadata.distributions()` 产生排序包清单并计算哈希，空清单报错。
- F3：CLI 将 seed 解析为整数。
- F4：模块级默认 socket 由同一环境生成函数用于 tsp 入队及 status 查询。
- F5：命令参数逐个替换占位符子串。
- F6：launch 要求当前目录等于 git 根目录。
- F7：增加 run_id 格式和未跟踪文件排除的快照测试。
- F8：清除 uv 模板 main 函数。
- F9：合并原计划重复章节并记录调查结论。

## 意外发现

## 验收

- 4 个复选框全部勾选；ruff 与 `python -O -m pytest` 全绿；`src/` 不超过 280 行。
- F1–F9 各有对应测试或文件改动，且在「决策记录」逐条说明。
- 最终汇报附：`git log --oneline -6`、`wc -l src/expkit/*.py tests/*.py`、pytest 输出、步骤 1 的 C 核对结果、步骤 4 的 status 输出与 manifest 全文。
