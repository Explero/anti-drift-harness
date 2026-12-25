# ExecPlan P3c：上卡前快检与课题一键初始化

本计划已由用户批准。按步骤连续完成；每完成一步勾选复选框、在「进度日志」追加一行（本地时间 + 做了什么），然后立即 `git commit`。中途不汇报、不请示；命令失败就排查修复后继续。勾选前确认该步要求的每项测试都已写好并通过。

## 通用约束

与 `plans/p3a-freeze.md` 的「通用约束」一节相同（先读该节）。`src/` 总行数上限从本计划起调整为 1400 行，不要为了行数压缩代码。所有 git 写操作先确认当前目录是目标仓库。

## 目的

1. 给每个课题提供两项上卡前快检，挡住「代码能跑、测试全绿、但科学上是错的」模块：模块开关关闭时必须与基线逐位一致；模型必须能在 32 个样本上过拟合。
2. 用一条命令生成新课题的代码仓库与台账目录，使每个新课题天然遵守本工作流的全部约定。

## 设计

### `expkit.checks`（供课题仓库的测试调用）

- 只依赖 torch，在模块顶部 import torch；`expkit` 的命令行与其它模块**不得** import 它。
- `class QuickCheckError(AssertionError)`。
- `assert_flag_off_identical(build_model, forward_and_loss, batch, base_config, off_config, seed=0)`：对两个配置分别执行 `torch.manual_seed(seed)` → `model = build_model(config)` → `model.eval()` → `output, loss = forward_and_loss(model, batch)`；输出可以是张量、张量元组或以字符串为键的张量字典。用 `torch.equal` 逐项比较输出与 loss，任何不一致都抛出 `QuickCheckError`，信息中说明是哪一项不一致。注意：模块关闭时若仍构造了带参数的子模块，会消耗随机数、改变基线初始化，这个检查**应当**失败，这正是它要抓的问题。
- `assert_can_overfit(build_model, forward_and_loss, batch, config, loss_threshold, steps=200, lr=1e-3, seed=0)`：固定种子、构造模型、`model.train()`，用 Adam 在同一个 batch 上训练 `steps` 步；最终 loss 不低于阈值时抛出 `QuickCheckError`，信息中给出首、末 loss。
- 测试依赖：`torch` 加入 dev 依赖组，通过 `[[tool.uv.index]]`（`https://download.pytorch.org/whl/cpu`，`explicit = true`）与 `[tool.uv.sources]` 安装 CPU 版。
- 课题的训练环境中使用方式：`uv pip install --python <训练环境的 python> --no-deps -e /home/lw/data/work/exp-kit`，然后 `from expkit.checks import ...`。

### `expkit init-project NAME --repo PATH`

- `EXPKIT_AGENT=1` 时拒绝；`PATH` 已存在且非空时拒绝；`RECORDS_ROOT/NAME` 已存在时拒绝。
- 代码仓库 `PATH`（`git init -b main`）包含以下文件，最后做一次初始提交并执行 `install-hooks`：
  - `PROGRAM.md`：课题宪法模板，含以下小节（每节一两句说明 + 待填写处）：化学主假设（一句话、可证伪）；主任务、数据集与主指标（指标方向与 δ 在 `project.toml` 中配置）；冻结资产 `prepare_and_eval/`（冻结后只能由人执行 `expkit freeze --refreeze --reason`）；测试集纪律（只能通过 `expkit eval-test` 读取，方案冻结后读取）；探索性与确认性（`exploratory` 结果不得写入 CLAIMS，确认性结论必须用新的 seed 或新的数据折以 `--stage confirmatory --claim Cn` 重跑）；简洁性（新增超过 50 行或峰值显存增加超过 5% 而提升小于 δ 时建议 discard）；夜间自主探索（只在 worktree 分支上、以 `EXPKIT_AGENT=1` 运行，预算见 `budget.json`，不得改动 main）。
  - `AGENTS.md`：给执行者的项目级规则：用绝对路径 `/home/lw/data/work/exp-kit/.venv/bin/expkit`，在仓库根目录、工作树干净时启动；多步任务按 `plans/*.md` 执行；新模块写成 `modules/<名称>.py` 单文件并在注册表登记、用配置开关控制、默认关闭，且必须通过 `tests/test_quickchecks.py` 的两项快检；不得修改已冻结的 `prepare_and_eval/`，不得读取测试集；agent 运行时设置 `EXPKIT_AGENT=1`，只在分支或 worktree 上工作，不合并 main。
  - `README.md`（课题名与指向 PROGRAM.md、AGENTS.md 的说明）、`.gitignore`（`__pycache__/`、`*.pyc`、`.venv/`）、`configs/baseline.yaml`（占位，`modules: []`）、`prepare_and_eval/README.md`、`refs/README.md`、`plans/README.md`。
  - `modules/__init__.py` 与 `modules/registry.py`：`REGISTRY` 字典；`register(name)` 装饰器（重名时 `raise ValueError`）；`build_enabled(config)` 按 `config["modules"]` 列表实例化已登记的模块。
  - `tests/test_quickchecks.py`：调用 `expkit.checks` 两项快检的模板，在课题填写 `build_model` 之前用 `pytest.mark.skip(reason=...)` 跳过，注释写明如何填写。
- 台账目录 `RECORDS_ROOT/NAME/`：`project.toml`（与 ledger 模板相同，含 `test_markers = []`）、`budget.json`（`{"night_window": ["20:00", "08:00"], "max_night_pivots": 2}`）、`CLAIMS.md`（说明格式：`C1 | 论点 | pending / supported(run_id) / invalidated`）、`DEAD_ENDS.md`（说明格式：每条两行，run_id 与原因）。在 `RECORDS_ROOT` 提交。
- 模板文本放在 `src/expkit/templates/` 下的文件中（作为包数据），不要写成 Python 里的长字符串。

## 步骤

- [x] 0. 把本计划写入 `plans/p3c-scaffold.md` 并提交。
- [x] 1. 实现 `expkit.checks` 与 torch dev 依赖，测试（新文件 `tests/test_checks.py`，用很小的 MLP，CPU 上几秒内跑完）：开关关闭且关闭时不构造子模块 → 通过；关闭时仍构造了带参数子模块 → 抛出 `QuickCheckError`；输出为字典时也能比较；32 个样本、合理学习率 → 过拟合通过；所有参数 `requires_grad=False` 的模型 → 抛出 `QuickCheckError` 且信息含首末 loss。另加一个测试：在一个全新的 Python 子进程中 `import expkit.cli`，断言 `"torch" not in sys.modules`。提交。
- [x] 2. 实现 `init-project` 与模板，测试：生成的文件清单完全符合设计；代码仓库有且仅有一次提交且工作树干净；钩子已安装（agent 在 main 上提交失败）；台账目录四个文件内容可被解析（`tomllib`、`json`）；`PATH` 非空、台账目录已存在、`EXPKIT_AGENT=1` 三种情况被拒绝；生成的 `modules/registry.py` 能被导入、重名注册会报错。提交。
- [x] 3. 端到端验收：`init-project expkit-p3c-demo --repo /tmp/expkit-p3c-demo`（先删除旧目录与旧台账目录）。贴出代码仓库的 `find . -path ./.git -prune -o -type f -print | sort` 与 `PROGRAM.md` 全文。在该仓库新建分支、加一个最小 `train.py` 后提交，用 `launch --foreground` 跑一次成功。另建一个临时 venv（`/tmp/expkit-qc-env`，安装 CPU 版 torch 与 `--no-deps -e /home/lw/data/work/exp-kit`），在其中运行一个调用两项快检的小脚本，贴出输出。提交（只提交 exp-kit 的改动）。

## 进度日志

- 2026-12-11 14:20 PST — 修复夜间预算清单扫描根目录回退，新增 init-project 生成器、模板、CLI 与覆盖测试；ruff 检查、格式检查及优化模式 pytest 全部通过（71 passed）。
- 2026-12-11 08:44 PST — 重新生成 `/tmp/expkit-p3c-demo` 与台账，创建 `p3c-demo` 分支并提交最小 `train.py`，`launch --foreground` 与 `ledger build --no-mlflow` 成功；运行临时环境快检脚本通过；ruff、格式检查及优化模式 pytest 全部通过（71 passed）。

- 2026-12-11 08:25 PST：按批准内容写入计划并校验字节数与 SHA-256。
- 2026-12-11 08:30 PST：实现 quick checks、CPU torch dev 依赖并通过测试与静态检查。
- 2026-12-11 08:55 PST：修复 P3c 台账嵌套仓库、统一 project.toml 模板并更新 AGENTS 模板。将现有 gitlink 改为台账跟踪的普通目录并提交。三项检查通过（72 passed）。

## 决策记录

- `check_night_budget` 的 `runs_project` 改为必填，由调用方明确提供运行台账根目录，防止 records 目录被误扫。模板以文本文件打包，并在安装包资源中读取。
- P3c 修复：台账 git 仓库统一在 `RECORDS_ROOT` 初始化，并对课题目录中的嵌套 `.git` 直接报错。`project.toml` 统一读取 `records__project.toml` 模板。既有 P3c 课题目录原本被上层索引为 gitlink，需先移除该索引项再将目录内容加入台账提交。

## 意外发现

## 验收

- 4 个复选框全部勾选；`uv run ruff check .`、`uv run ruff format --check .`、`uv run python -O -m pytest -q` 全部通过；`src/` 合计不超过 1400 行（模板文件不计入）。
- 最终汇报附：`git log --oneline -5`、`wc -l src/expkit/*.py tests/*.py`、pytest 输出、步骤 3 要求贴出的全部内容。
