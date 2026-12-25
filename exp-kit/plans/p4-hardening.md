# ExecPlan P4：红队审查与总验收发现的加固

本计划已由用户批准。按步骤连续完成；每完成一步勾选复选框、在「进度日志」追加一行（本地时间 + 做了什么），然后立即 `git commit`。中途不汇报、不请示；命令失败就排查修复后继续。勾选前确认该步要求的每项测试都已写好并通过。

## 通用约束

与 `plans/p3a-freeze.md` 的「通用约束」一节相同（先读该节）。每一项都**先写会失败的测试，再修实现**，并在「决策记录」写明。`src/` 合计不超过 1400 行。所有 git 写操作先确认当前目录是目标仓库。

## 范围

只处理「正常使用也可能踩到」的问题。「agent 故意删掉 `EXPKIT_AGENT` 绕过」一类问题不在本计划范围，它们需要操作系统层面的用户隔离，由用户另行决定。

| 编号 | 问题 | 修法 | 测试 |
|---|---|---|---|
| A | 课题未冻结或 `frozen.json` 缺失时，冻结检查被静默跳过 | `EXPKIT_AGENT=1` 时 `launch` 要求 `RECORDS_ROOT/<P>/frozen.json` 存在，否则拒绝并说明「agent 只能在冻结后运行」；人工启动不变 | agent 在未冻结课题中启动被拒绝；人工可以 |
| B | 两个分支并发启动可能都读到旧计数，一起突破夜间预算 | 在 `RECORDS_ROOT/<P>/.launch.lock` 上用 `fcntl.flock` 加排他锁，锁住「预算检查 + 写入 manifest」这一段；把 `.launch.lock` 加入台账仓库的忽略规则 | 上限设为 1，用两个子进程同时以 agent 身份从两个不同分支启动（`--foreground`，训练命令 sleep 1），恰好一个成功、一个因预算被拒 |
| C | `eval-test` 在命令结束后才写记录，中途被杀会留下「读了测试集但没有记录」 | 执行命令**之前**先追加一行 `{"event": "start", ...}` 并提交，结束后再追加 `{"event": "end", "exit_code": ...}` 并提交；`test_reads` 计数以 `start` 事件为准 | 执行后 jsonl 中有 start 与 end 两行；用一个会被自己 `kill -9` 的命令模拟中断，start 行存在、台账计数为 1 |
| G | `created_at` 不带时区时，预算检查抛 `TypeError` | 解析出的时间若没有时区，按本机本地时区补上 | 放一个不带时区 `created_at` 的 manifest，agent 启动不崩溃且计数正确 |
| N | `--python` 传入的不是 Python 解释器（例如误传了 expkit 本身）时，报错难以理解 | 版本采集前先执行 `<python> -c "import sys; print(sys.version_info[0])"`，失败或输出不是 `3` 时拒绝，并说明「--python 必须是 Python 3 解释器」 | 传入 `/bin/true` 与 expkit 可执行文件都被拒绝且信息清楚 |
| E | `ledger.jsonl` 与 `00-实验记录.md` 直接覆盖写入，中断会留下残缺文件 | 统一用「写临时文件再 `os.replace`」 | 写入函数被替换为写到一半抛异常时，原文件保持不变 |
| I | 课题仓库有 git 子模块时，快照只含指针、不含子模块代码 | 仓库根目录存在 `.gitmodules` 时 `launch` 拒绝，并说明原因 | 含 `.gitmodules` 的仓库启动被拒绝 |
| K | 基线配置无效时，所有提升量为空，容易被误读为「没有差异」 | 配置了 `primary_metric` 但没有任何可用基线时，`00-实验记录.md` 表格上方加一行「⚠ 基线无效：baseline_runs 中没有成功且含主指标的运行」 | 填一个不存在的 run_id 时出现该行；基线有效时不出现 |
| L | 快检遇到嵌套输出结构或 Python float 的 loss 时抛类型错误 | 递归比较张量、元组/列表、字典（键必须一致）；float/int 先用 `torch.as_tensor` 转换；其它类型抛 `QuickCheckError` 说明不支持 | 嵌套字典里的元组能比较并能发现差异；float loss 能比较 |
| M | 含 dropout 的模型过拟合检查结果随机波动 | 训练仍用 `train()` 模式，最终 loss 在 `eval()` 模式、`torch.no_grad()` 下重新计算后与阈值比较 | 含 dropout(0.5) 的小模型在固定种子下稳定通过 |
| O | runner 读取 `time.txt` 时若运行目录已被删除会直接崩溃，且 README 未提醒 tsp 残留任务 | runner 开始时若 manifest 不存在则以清楚的错误退出（返回码 2）；README 补一段：不要在有任务运行时执行 `tsp -C`，删除运行目录前先确认对应 tsp 任务已结束 | 对不存在的运行目录调用 runner，返回码 2 且 stderr 信息清楚 |

## 步骤

- [x] 0. 把本计划写入 `plans/p4-hardening.md` 并提交。
- [x] 1. 修 A、B、C、G、N（启动、预算、测试集留痕）。三项检查通过后提交。
- [x] 2. 修 E、I、K、L、M、O（台账、子模块、基线提示、快检、runner）。三项检查通过后提交。

## 进度日志

- 2026-12-11 — 按原文写入计划，校验字节数和 SHA-256 后提交。
- 2026-12-11 09:12 PST — 步骤 1 已完成 A、G、N，B、C 待做。
- 2026-12-11 — 完成 B、C；三项检查通过，步骤 1 提交。
- 2026-12-11 — 步骤 2 已完成 E、I、K、L、M，O 待做；三项验收通过（87 passed）。
- 2026-12-11 09:32 PST — 完成 O：新增缺失 manifest 的 runner 回归测试与清晰错误退出，补充 README 注意事项；三项检查通过（88 passed）。
- 2026-12-11 — 修复失败运行仍生成提升量与简洁性建议的问题；新增失败与成功运行回归测试，三项检查通过。

## 决策记录

- A 的 agent 启动测试补充冻结准备：`tests/test_budget.py` 的 `test_agent_launch_manifest_records_identity`、`test_agent_launch_counts_runs_root_manifests` 写入 `frozen.json`。
- C 的已有断言调整：`test_eval_test_records_success_and_ledger_count` 将「恰好 1 行、该行 run_id、exit_code、out_dir」改为「恰好 2 行，start 的 event/run_id/at/by/command/out_dir，end 的 event/run_id/exit_code/out_dir，并保留输出目录文件检查」；`test_eval_test_records_failure_and_cli_returns_exit_code` 将「首行 exit_code 为 7」改为「两次调用各有 start，且各有 exit_code 为 7 的 end」，保留 CLI 返回码和 test_eval 目录断言。
- B 并发预算锁已实现，并由双 worktree 并发回归测试验证。锁必须覆盖预算检查到初始 manifest 写入。
- C 中自 SIGKILL 子进程返回码 -9，父进程仍可追加 end 事件；新增测试验证 start 存在、非零返回码和台账 test_reads 为 1。
- L 修复前嵌套 tuple、Python float loss、字符串分别因传给 `torch.equal` 失败；递归比较测试通过。
- M 修复前固定种子 Dropout 测试的训练模式最终 loss 为 0.0098549，超过 0.005 阈值；eval/no_grad 重算后通过。
- O 修复前缺失运行目录的回归测试以返回码 1 失败，stderr 含未处理的 `FileNotFoundError` traceback；修复后返回码为 2，输出 `expkit: error: run manifest does not exist: .../manifest.json`。
- 台账只有在 `effective_exec_status == "ok"` 时计算 `delta_vs_baseline` 与 `simplicity_flag`；失败运行即使写出指标也保留两项为 null。


## 意外发现

- 临时移除加锁后，双 worktree 并发回归测试连续 5 次全部失败，均检测到超出夜间预算；随后恢复加锁，并确认该实验没有留下 `src/` 改动。
- 失败运行可能在退出前写出 `final_metrics.json`；此前台账依然将其算入提升量和简洁性规则，导致失败候选被误标 `suggest_discard`。

## 验收

- 3 个复选框全部勾选；`uv run ruff check .`、`uv run ruff format --check .`、`uv run python -O -m pytest -q` 全部通过；`src/` 合计不超过 1400 行。
- 最终汇报附：`git log --oneline -4`、`wc -l src/expkit/*.py`、pytest 输出。
- 2026-12-11 — 测试隔离回归修复：定位 `tests/test_launch.py::test_queued_runner_uses_expkit_interpreter` 仍断言默认 TS_SOCKET，导致全局临时 socket 环境与测试期望冲突；现已将断言改为测试临时路径。`tests/conftest.py` 为每个测试配置隔离根目录和 socket，并在会话级检测真实数据根目录新增顶层条目。

- 2026-12-11 — 所有测试进程通过 autouse fixture 设置 `EXPKIT_RUNS_ROOT`、`EXPKIT_RECORDS_ROOT` 和 `TS_SOCKET`，清除继承的 `EXPKIT_AGENT`；项目根目录函数目前仅实现于业务模块，本次防回归测试检查隔离环境变量对应路径。

- 2026-12-11 — 污染来自测试进程使用默认环境路径，无法根据现存 `p/` 内容唯一对应到单个用例；不保留污染目录，新增会话级顶层集合检查防止任何测试重新污染。
