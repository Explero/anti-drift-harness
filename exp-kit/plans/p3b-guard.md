# ExecPlan P3b：锁住 main 与夜间探索预算

本计划已由用户批准。按步骤连续完成；每完成一步勾选复选框、在「进度日志」追加一行（本地时间 + 做了什么），然后立即 `git commit`。中途不汇报、不请示；命令失败就排查修复后继续。勾选前确认该步要求的每项测试都已写好并通过。

## 通用约束

与 `plans/p3a-freeze.md` 的「通用约束」一节相同（先读该节）。

## 目的

夜间由 agent 自主探索时，有两道必须写在代码里的熔断：agent 不能改动任何仓库的 `main` 分支；agent 一晚上最多只能开出 `max_night_pivots` 个新探索分支。agent 的身份以环境变量 `EXPKIT_AGENT=1` 标识。

## 设计

**main 保护钩子 `expkit install-hooks`**（在课题仓库根目录执行）：
- 写入 `$(git rev-parse --git-common-dir)/hooks/reference-transaction`（可执行，POSIX sh），使主仓库和它的所有 worktree 共用。已存在同名但不是 expkit 生成的钩子时拒绝覆盖并报错（文件首行之后用一行注释 `# managed-by: expkit` 识别）。
- 钩子逻辑：仅当第一个参数为 `prepared` 且环境变量 `EXPKIT_AGENT` 为 `1` 时，逐行读取标准输入（`<旧值> <新值> <引用名>`），只要引用名为 `refs/heads/main` 就向标准错误输出「main is protected: agents may not update refs/heads/main」并以 1 退出；其它情况以 0 退出。
- 这个钩子能拦住所有更新 `main` 的途径：在 main 上提交、fast-forward 合并、`git branch -f main`、`git update-ref`、`git reset`。

**夜间预算 `RECORDS_ROOT/<P>/budget.json`**：`{"night_window": ["20:00", "08:00"], "max_night_pivots": 2}`（时间为本机本地时间，窗口可跨午夜）。

**manifest 新增字段** `launched_by_agent`（`EXPKIT_AGENT == "1"` 时为 `true`，否则为 `false`）。更新已有的「manifest 字段齐全」测试的字段集合（这是对字段集合的同步，不算放宽断言）。

**`launch` 新增检查**（只在 `EXPKIT_AGENT=1` 时生效，人工启动不受限）：
- `budget.json` 不存在时拒绝：agent 必须在有预算的课题里运行。
- 若当前时间在夜间窗口内、`--stage` 为 `exploratory`、当前分支不是 `--base` 指向的分支：统计本课题中 `created_at` 落在本次窗口内（窗口开始时刻取「最近一次进入窗口的时刻」）、`launched_by_agent` 为真、`stage` 为 `exploratory`、`git_branch` 不等于 `base_ref` 的运行，取它们的不同 `git_branch` 集合。若当前分支不在集合中，且集合大小已达到 `max_night_pivots`，拒绝启动，并说明「本晚已开出 N 个探索分支，达到上限」。同一分支重复启动（如换 seed）不受限。
- 时间判断写成一个接收「当前时间」参数的函数，测试中直接传入固定时间，不依赖真实时钟。

## 步骤

- [x] 0. 把本计划写入 `plans/p3b-guard.md` 并提交。P3a 审查遗留，各记入「决策记录」：
  （a）**有一个测试从未被执行**：`tests/test_launch.py` 中 `test_ledger_project_config_is_preserved_and_template_is_created` 被缩进定义在另一个测试函数内部，pytest 不会收集它，而且它仍在 import 已删除的 `expkit.core`。把它移到模块顶层、改为 `from expkit.ledger import build_ledger`，确认它被收集并通过（测试总数应 +1）。
  （b）**防止再次出现**：新增 `tests/test_meta.py`，用 `ast` 解析 `tests/` 下所有文件，断言所有名字以 `test_` 开头的函数都定义在模块顶层；先确认在修复 (a) 之前它会失败。
  （c）**命令行报错不再打印 Python 调用栈**：在 `cli.py` 的入口统一捕获 `RuntimeError` 与 `ValueError`，向标准错误输出一行 `expkit: error: <信息>` 并以退出码 1 结束；其它异常照常抛出。补测试：用 `subprocess` 调用 venv 中的 `expkit` 触发一个已知错误（例如在非 git 目录中 `launch`），断言退出码为 1、stderr 以 `expkit: error:` 开头且不含 `Traceback`。
  三项检查通过后提交。
- [x] 1. 实现 `install-hooks`，测试（每个用例在 `tmp_path` 中新建仓库并安装钩子，用 `subprocess` 带或不带 `EXPKIT_AGENT=1` 执行 git 命令）：agent 在 main 上提交失败；agent 把 feature 分支 fast-forward 合并进 main 失败；agent 执行 `git branch -f main <sha>` 失败；agent 执行 `git update-ref refs/heads/main <sha>` 失败；agent 在 feature 分支上提交成功；agent 在 `git worktree add` 出来的 feature 工作树中提交成功；不带该变量时在 main 上提交成功；已存在非 expkit 钩子时 `install-hooks` 拒绝覆盖。提交。
- [x] 2. 实现 `launched_by_agent` 与夜间预算检查，测试：agent 且缺少 `budget.json` 被拒绝；人工启动不需要 `budget.json`；窗口内 agent 开第 1、2 个探索分支成功、第 3 个被拒绝；同一分支再次启动成功；`confirmatory` 不受限；在 base 分支上启动不受限；窗口外不受限；跨午夜窗口（例如 23:30 与次日 01:00 属于同一窗口）计数正确；上一个窗口的运行不计入本次窗口。提交。
- [x] 3. 端到端验收（真实仓库）：在 `/tmp/expkit-p3b` 建演示仓库并 `install-hooks`，项目名 `expkit-p3b`，写 `budget.json`（窗口设为包含当前时刻，例如 `["00:00", "23:59"]`，上限 2）。以 `EXPKIT_AGENT=1` 依次：在 main 上提交（贴出被拒绝的错误）；在 `night-a`、`night-b` 两个分支各 `launch --foreground` 一次成功；在 `night-c` 分支 `launch` 被拒绝（贴出错误）；把 `night-a` fast-forward 合并进 main 被拒绝（贴出错误）。再不带该变量把 `night-a` 合并进 main 成功。贴出 `expkit status --project expkit-p3b` 与其中一份 manifest 的 `launched_by_agent` 字段。提交（只提交 exp-kit 的改动）。

## 进度日志

- 2026-12-11 07:58 PST — 修复嵌套测试并新增 AST 顶层测试，新增 CLI 简洁报错及非 git 目录回归测试；三个质量检查通过（45 passed）。
- 2026-12-11 08:01 PST — 比较 `48b7d07` 与当前 HEAD 的收集列表，新增 2 个测试（CLI 简洁报错、AST 顶层测试），无测试删除或改名；实现并验证 `install-hooks` 八种场景，质量检查通过（53 passed）。
- 2026-12-11 08:07 PST — 实现 agent 夜间预算窗口和分支上限检查，记录 manifest 的 `launched_by_agent`；新增固定时钟预算测试并同步 manifest 字段集合。Ruff、格式检查及优化模式 pytest 全部通过（58 passed）。
- 2026-12-11 08:19 PST — 完成真实演示仓库验收，修复 agent 预算检查误读记录目录而未统计运行 manifest 的缺陷，新增回归测试；Ruff、格式检查及优化模式 pytest 全部通过（60 passed）。

## 决策记录

- P3a 留存的嵌套 ledger 测试此前未被 pytest 收集，且导入路径已失效。将其移至模块顶层并使用 `expkit.ledger`，测试数量从 42 增至 43；新增 meta 和 CLI 回归测试后共 45 项。
- CLI 非 git 仓库报错原由 `subprocess.run(check=True)` 抛出 `CalledProcessError`，不在入口捕获范围内。将仓库检测改为检查返回码并统一转成 `RuntimeError`，维持其余异常行为。

## 意外发现

- 步骤 0 的报告称新增 3 个测试，但 `48b7d07` 收集 43 项、当前步骤 0 的 HEAD 收集 45 项。逐名 diff 显示实际净增 2 项，即 `test_cli_errors_do_not_print_tracebacks` 与 `test_test_functions_are_defined_at_module_level`，没有测试被删除或改名。
- 端到端验收首次运行时，agent 夜间预算检查只扫描 `exp-records`，没有扫描实际保存运行 manifest 的 `EXPKIT_RUNS_ROOT`，导致第三个探索分支错误放行；新增回归测试并让 launch 传入运行项目目录后修复。

## 验收

- 4 个复选框全部勾选；`uv run ruff check .`、`uv run ruff format --check .`、`uv run python -O -m pytest -q` 全部通过；`src/` 合计不超过 1000 行。
- 最终汇报附：`git log --oneline -5`、`wc -l src/expkit/*.py tests/*.py`、pytest 输出、步骤 3 要求贴出的全部内容。
