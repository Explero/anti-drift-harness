# ExecPlan P1：exp-kit 启动、快照与运行记录

本计划已由用户批准。执行者按步骤连续完成，每完成一步勾选复选框、在「进度日志」追加一行（本地时间 + 做了什么），然后 `git commit`。中途不汇报、不请示。

## 目的

为所有新课题提供一个共用的实验启动工具 `expkit`：在任意 git 仓库里，用一条命令把训练命令放进后台队列运行，并保证「这次结果由哪份代码、哪个配置、哪个种子、哪个环境产生」可以精确追溯。

完成后，用户可以这样用：

    cd /home/lw/data/work/<课题仓库>
    expkit launch --project demo --config configs/a.yaml --seed 0 \
      --python /path/to/env/bin/python -- {python} train.py --cfg {config} --out {run_dir}
    expkit status --project demo

## 约束

- 仓库位置 `/home/lw/data/work/exp-kit`（当前工作目录）。只在此目录、`/tmp` 和 `/home/lw/data/runs/` 下创建文件。
- **不得复制或参考 `/home/lw/data/work/chemreaction` 及其它旧项目的代码。** 可以使用成熟的现成工具：git、task-spooler（`tsp`）、GNU `/usr/bin/time`、`nvidia-smi`、Python 标准库。
- 运行时只依赖 Python 3.12 标准库；开发依赖仅 `pytest`、`ruff`。用 `uv` 管理（`uv init --package`，`uv.lock` 提交入库），通过 console script 提供 `expkit` 命令。
- `src/` 总量不超过 280 行（不含测试）。关键校验一律 `if not cond: raise ...`，不用 `assert`；不写吞异常的代码。
- ruff 在默认规则上启用 `BLE001, E722, S110, TID251`。
- 长命令一律用 `tmux new-session -d` 或 `tsp` 放后台，不用 `nohup ... &`。

## 设计（按此实现，不要扩展）

**`expkit launch`** 参数：`--project`（必填）、`--config`（必填，仓库内相对路径）、`--seed`（必填）、`--python`（必填，训练所用解释器的绝对路径）、`--scale`（`proxy` 或 `full`，默认 `proxy`）、`--stage`（`exploratory` 或 `confirmatory`，默认 `exploratory`）、`--claim`（可选，如 `C1`，对应课题 `CLAIMS.md` 中的论点）、`--base`（比较基准分支，默认 `main`）、`--foreground`（不进队列，当前进程同步执行，供测试与调试），`--` 之后是训练命令。

可以在主仓库或其任意 git worktree 中执行；快照总是取当前 worktree 的 `HEAD`。expkit 从不执行 merge、rebase、checkout 等改动分支的操作。

执行顺序：
1. 当前目录必须是 git 仓库；`git status --porcelain --untracked-files=no` 必须为空（已跟踪文件不能有改动），否则报错退出。`--config` 必须已被 git 跟踪（`git ls-files --error-unmatch`）。
2. `run_id = YYYYMMDD-HHMMSS-<sha7>-<config 文件 sha256 前 6 位>-s<seed>`；运行目录 `RUNS_ROOT/<project>/<run_id>/`，`RUNS_ROOT` 取环境变量 `EXPKIT_RUNS_ROOT`，默认 `/home/lw/data/runs`。目录已存在则报错。
3. `git archive HEAD | tar -x -C <run_dir>/code` 生成快照；训练命令在 `<run_dir>/code` 中执行。
4. 命令中的占位符替换：`{python}` `{config}`（快照内配置的绝对路径）`{seed}` `{run_dir}` `{code_dir}`；同时设置环境变量 `EXPKIT_RUN_DIR`、`EXPKIT_SEED`、`EXPKIT_CONFIG`。
5. 环境采集：用 `--python` 执行 `-m pip freeze` 保存到 `<run_dir>/env/pip_freeze.txt` 并计算 sha256；用 `--python` 查询 python、torch、`torch.version.cuda`、rdkit、numpy 版本（未安装记为 `null`）；`nvidia-smi --query-gpu=name,uuid,driver_version --format=csv,noheader`（无 GPU 记为 `null`）。
6. 代码来源信息（全部只读 git 查询）：
   - `git_branch`：当前分支名（分离 HEAD 时为 `null`）；
   - `base_ref` 与 `base_sha`：`--base` 的值与 `git merge-base <base> HEAD`；基准分支不存在时两者记为 `null`，`diff_vs_base` 也为 `null`；
   - `diff_vs_base`：`git diff --numstat <base_sha> HEAD` 汇总为 `{added_lines, deleted_lines, changed_files: [路径列表]}`（二进制文件的 `-` 计为 0）；
   - `protected_tree_sha`：`git rev-parse HEAD:prepare_and_eval`（该目录的 git 树哈希；目录不存在时为 `null`）。P1 只记录，P3 才与冻结值比对。
7. 写 `<run_dir>/manifest.json`，字段：
   `run_id, project, scale, stage, claim_id, repo_path, git_branch, git_sha, base_ref, base_sha, diff_vs_base, protected_tree_sha, config_path, config_sha256, seed, command（替换后的完整命令列表）, python, env{python,torch,cuda,rdkit,numpy,pip_freeze_sha256}, gpu, host, created_at, started_at, ended_at, exit_code, peak_rss_mb, exec_status, tsp_job_id, test_read`。
   初始 `exec_status = "queued"`，`test_read = 0`。manifest 只记录「这次运行是什么、执行结果如何」；科研裁决（keep/discard 等）不写进 manifest，由 P2 记在 exp-records 中。
8. 入队：`tsp -L <run_id> <expkit 所在解释器> -m expkit.runner <run_dir>`，把 tsp 返回的作业号写入 manifest。tsp 的 socket 用环境变量 `TS_SOCKET`，默认 `/home/lw/data/runs/.expkit-tsp.socket`（单队列、单槽位，适配 gpu01 的一张卡）。`--foreground` 时直接在当前进程调用 runner。

**`expkit.runner <run_dir>`**（在 tsp 作业内执行）：把 manifest 的 `exec_status` 改为 `running` 并写 `started_at`；在 `code/` 目录下执行 `/usr/bin/time -v -o <run_dir>/time.txt` + 训练命令，标准输出和错误写入 `<run_dir>/train.log`；结束后从 `time.txt` 解析 `Maximum resident set size` 换算为 MB，写入 `ended_at`、`exit_code`、`peak_rss_mb`，`exec_status` 为 `ok`（退出码 0）或 `failed`。manifest 一律用「写临时文件再 `os.replace`」原子更新。

**`expkit status [--project P]`**：扫描 `RUNS_ROOT`，按 run_id 排序打印表格：run_id、project、stage、git_branch、exec_status、exit_code、开始时间、耗时、peak_rss_mb。若 manifest 为 `queued`/`running` 但对应 tsp 作业已结束且 manifest 没有 `ended_at`，显示为 `lost`（不修改 manifest）。

## 步骤

- [x] 1. 初始化：`git init -b main`；`uv init --package --name expkit --python 3.12`；配置 ruff 规则与 dev 依赖；`.gitignore` 忽略 `.venv/`；写入本计划到 `plans/p1-launch.md`；`uv sync`；提交。
- [x] 2. 验证 tsp 生命周期（实现之前先确认基础可靠）：用 `TS_SOCKET=/tmp/expkit-probe.socket tsp -L probe sleep 30` 入队，在**另一次工具调用**中用 `tsp -s`、`tsp -i` 查看状态，确认作业在运行、结束后能读到退出码。把观察写入「意外发现」。若 tsp 作业会随工具调用结束被清理，改用 `tmux new-session -d` 托管 runner，并在「决策记录」写明。
- [x] 3. 实现 `launch`（第 1–8 项）与 `runner`，提交。
- [x] 4. 实现 `status`，提交。
- [x] 5. 测试（`tests/`，使用 `tmp_path` 中临时建立的 git 仓库，全部用 `--foreground`，不依赖 GPU 与 tsp，总时长 < 30 秒）：
  - 已跟踪文件有改动时 `launch` 拒绝；配置文件未被 git 跟踪时拒绝；
  - run_id 格式正确；同一秒重复启动同一配置时报错而不覆盖；
  - 快照内容等于 HEAD：提交文件 A 后，只新增未跟踪文件 B，快照里有 A、没有 B；
  - 占位符和 `EXPKIT_*` 环境变量传给了训练命令（训练命令把它们写进文件后检查）；
  - 退出码 0 → `exec_status=ok`；退出码 3 → `exec_status=failed` 且 `exit_code=3`；`peak_rss_mb` 为正数；
  - manifest 包含第 7 项列出的全部字段；`--stage` 默认值为 `exploratory`；
  - 在 `feature` 分支上相对 `main` 新增 3 行、删除 1 行时，`diff_vs_base` 为 `{added_lines: 3, deleted_lines: 1, changed_files: [...]}`，`git_branch=feature`；在 worktree 中启动同样有效；仓库有 `prepare_and_eval/` 时 `protected_tree_sha` 等于 `git rev-parse HEAD:prepare_and_eval`，没有时为 `null`。
  运行 `uv run ruff check .` 与 `uv run python -O -m pytest -q` 直到全绿，提交。
- [x] 6. 端到端验收（真实 tsp）：在 `/tmp/expkit-demo` 建一个演示 git 仓库，含 `configs/a.yaml` 和 `train.py`（按 `--sleep` 参数睡眠，打印几行，按 `--exit` 参数退出）。设 `EXPKIT_RUNS_ROOT=/home/lw/data/runs`，项目名 `expkit-demo`：
  - 启动 A（sleep 20、exit 0）和 B（sleep 5、exit 3），确认 B 在 A 结束后才开始（单槽位排队），最终 A 为 `ok`、B 为 `failed`；
  - 用 `expkit status --project expkit-demo` 展示结果；
  - **最后**启动 C（sleep 300、exit 0），确认它已开始运行后，**不要等待它结束**，把 C 的 run_id 写进进度日志，然后进入步骤 7。（C 用于事后确认作业在执行者回合结束后仍能跑完。）
- [x] 7. 写 `README.md`（不超过 60 行：安装、三个命令的用法、manifest 字段说明、与 tsp 的关系），提交。最终汇报。

## 进度日志

- 2026-12-11 01:42 PST — 补记步骤 1 已完成：包结构、uv 锁文件、开发依赖、`.gitignore` 与初始计划已存在；恢复 Ruff 默认规则并补充禁止 API 的配置测试，提交初始化状态。
- 2026-12-11 01:43 PST — 步骤 2 完成：入队后另一次调用观察到 running，后续确认 finished；探测作业 ID 为 1。
- 2026-12-11 01:44 PST — 步骤 3、4 完成：实现快照、运行环境与来源 manifest、runner 原子结果更新及基于 tsp 状态的表格查询；Ruff 检查通过。
- 2026-12-11 01:46 PST — 步骤 5 部分验证：临时 git 仓库的快照、manifest、成功退出与输入拒绝测试通过；`uv run ruff check .` 及 `uv run python -O -m pytest -q` 通过（3 passed）。仍缺计划列出的退出码 3、占位符环境变量、重复 run_id、feature diff、worktree 与 protected tree 覆盖，因此步骤保持未完成。为开发虚拟环境补装 pip，使规定的 pip freeze 可运行。
- 2026-12-11 01:49 PST — 步骤 5 完成：补充失败退出、占位符/环境变量、重复 run_id、分支 diff、未知基准、worktree HEAD、protected tree 与 manifest 字段测试；ruff 通过，pytest 6 passed，src 共 193 行。

## 决策记录

- Ruff 保留默认规则，仅通过 `extend-select` 增加 BLE001、E722、S110、TID251，并禁止 `numpy.nan_to_num` 与 `torch.nan_to_num`。
- 排队 runner 使用 `sys.executable` 执行 `-m expkit.runner`，训练环境仍由 `--python` 指定；runner 入口仅在 `__main__` 时运行。
- 包清单由训练解释器的 `importlib.metadata.distributions()` 生成，兼容未安装 pip 的系统 Python。

## 意外发现

- `tsp -i` 对运行中的作业会报错，但不影响方案；作业状态可用 `tsp -s` 查询，退出码由 runner 写入 manifest。
- 在演示仓库执行 `uv run expkit` 时，uv 按当前目录解析项目，不会使用 exp-kit 的虚拟环境，需使用 `/home/lw/data/work/exp-kit/.venv/bin/expkit` 绝对路径。
- pip 与 uv freeze 看不到 Debian 系统包；通过训练解释器的 `importlib.metadata` 读取安装包信息。
- 演示 C 的 manifest 为 `exec_status=ok`、`exit_code=0`，train.log 末尾为空；tsp 作业 2 状态为 finished，退出码 0。
- 步骤 6 首轮作业因演示仓库内的 `uv run expkit` 找不到 `expkit.runner`，以 127 退出；使用 exp-kit venv 绝对路径后正常。

## 验收

- 7 个复选框全部勾选；ruff 与 `python -O -m pytest` 全绿；`src/` 不超过 280 行。
- `expkit status --project expkit-demo` 显示 A=`ok`、B=`failed`（exit_code=3）、C=`running`。
- 最终汇报包含：目录树、`src/` 与 `tests/` 行数、测试输出、步骤 2 的 tsp 观察、步骤 6 的 status 输出、C 的 run_id，以及 `RISK:` 条目（如有）。
