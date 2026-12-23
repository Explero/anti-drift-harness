# {{NAME}}

plan_version: 1.0

## 执行步骤清单 (Plan Steps)

- [ ] S1 @v1.0 deps=data 核实数据来源、条件与划分。
- [ ] S2 @v1.0 deps=model 实现模型并验证基线。

## 化学主假设
一句话提出可证伪的化学假设。待填写：……

## 主任务、数据集与主指标
说明任务、数据集及指标方向，指标方向与 δ 在 `project.toml` 中配置。待填写：……

## 冻结资产
`prepare_and_eval/` 是冻结资产，冻结后只能由人执行 `expkit freeze --refreeze --reason`。待填写：……

## 测试集纪律
只能通过 `expkit eval-test` 读取测试集，并且只能在方案冻结后读取。待填写：……

## 探索性与确认性
`exploratory` 结果不得写入 CLAIMS。确认性结论必须用新的 seed 或新的数据折以 `--stage confirmatory --claim Cn` 重跑。待填写：……

## 简洁性
新增超过 50 行或峰值显存增加超过 5% 而提升小于 δ 时，建议 discard。待填写：……

## Rules
- `locked/` tests and invariants are coordinator-owned and read-only.
- Missing upstream data or conditions must emit `BLOCKED.json`, with zero silent literal defaults or cross-method proxy copying.
- Scale via `N=1 -> N=4 -> N=32` canary slices without `sleep` polling.

## 夜间自主探索
只在 worktree 分支上以 `EXPKIT_AGENT=1` 运行，预算见 `budget.json`，不得改动 main。待填写：……

## 科研判断三铁律

- **数字先于故事**：涨点写入 `CLAIMS.md` 前，必经新 seed 或新折的 `confirmatory` 验证。上卡前必过 `assert_flag_on_differs`。反常暴涨时，先查数据泄漏、评估口径和最便宜的可证伪推论，禁先编化学机理解释。
- **premise_stall 必停手测前提**：台账标出 `[PREMISE_STALL]`（同一假设连败 ≥2 次）时，禁试第 3 个同类变体。先用一句话写明共享的隐含前提，再用最小脚本在 `Val` 上直接验证。
- **加法前先减法**：挂载新模块前，先删净上一轮已 `discard` 的配置开关与死分支。

## 防重犯与经验沉积表（Rule → Enforcer & Known Pitfalls）

| 历史踩坑 / 规则 | 守护层级 (架构 / Ruff / Pytest / 纯判断) | 守护位置 (file::check) |
| --- | --- | --- |
| 禁止静默回退 | Ruff | `pyproject.toml::ruff check` |
| 开关关闭时输出相同，开启时输出有差异 | Pytest | `expkit.checks::assert_flag_off_identical` / `expkit.checks::assert_flag_on_differs` |

凡被人工纠正第二次的纯文字规则，必须升级为 Ruff / Pytest / exp-kit 检查并删掉啰嗦提示词。

### 数据集与基线已知暗坑 (Known Pitfalls)

- 待填写：数据集或基线、触发条件、症状和最小复查方法。

Use `expkit.chem.CleanSmiles` and `evaluate_fixed_denominator` for chemistry input and evaluation. Use `verify_discovered_modules` and `assert_no_bandaid_comments` as project guards.

Verify saved manifests, logs, metrics, and the allowed `git diff --stat` before claiming completion.
