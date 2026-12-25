---
name: redteam
description: "Automatic and manual (/redteam) independent adversarial verification gate for R1 (Master Plan feasibility, data/compute floor & 3-year novelty collision), R2 (Data processing & split source-logic, 20-row raw-byte trace, histograms & zero-leakage audit before expkit freeze), R3 (Deep learning model/masking/loss/fixed-denominator code & 6-check audit before confirmatory launch), and R4 (Raw-prediction metric recomputation, pre-registered chemical target-slice delta, matched-HPO >=3-seed compare_arms & top-3 case trace before verdict keep). Automatically activate at R1-R4 transitions without waiting for user /redteam."
---

# `redteam` — R1–R4 四关全自动独立红队审查与实证签收协议

> **触发铁律（双层自动锁，职责单一真相源）**：
> 1. **总控自动唤醒（Layer 1）**：推进到 **R1 方案定稿/大升代**、**R2 数据管线冻结**、**R3 正式确认训练**、**R4 实验报喜与论点晋升** 四节点时，Gemini **必须自动激活本协议**发起独立审查（含日常 `/redteam [R1|R2|R3|R4]`）。所有审查执行**双段审稿**：**Stage 1 先查是否对齐原始端到端目标与 `contract.json`**（防偏题刷副目标），通过后再进 **Stage 2 逐行源码、最新实跑命令与原始数值验证**。通用运行时护栏（`worktree`/单写手/锁 `main`/锁 `contract.json`）由本机 `runtime_guard.py` 自动接管。
> 2. **`exp-kit` 代码硬门禁（仅实验工作区）**：`project.toml: require_audit = true` 时，无匹配当前 Git/文件 `sha256` 的 `records/<project>/audits/R{2,3,4}__*.json` 凭证，`expkit freeze`、`expkit launch --stage confirmatory` 与 `expkit verdict <run_id> keep` 直接拒跑（`AUDIT_REQUIRED`）；探索期可用 `--stage scout` 隔离试水。

---

## 0. 写审物理隔离、反空洞挑刺契约与免审白名单

1. **物理隔离（严禁同会话自审）**：
   - 审查必须通过全新 `delegate_task(..., role="review")` 独立会话执行（`auditor_session_id != builder_session_id`，零共享对话历史）。
   - **模型分配与异构铁律**：`R1`（课题方案）与 `R4`（实验结果晋升）强制拉独立异构模型（如 Claude）跨模型对抗复核 + 实验机磁盘原始字节实测；`R2`（数据代码）与 `R3`（训练代码）派实验工作区独立只读会话逐行查源码跑实证，涉及核心数学/物理方程同步拉异构模型复核。凡原审查者与构建/起草者经归一化后属于同一模型家族，必须追加异构模型家族独立复核，绝不允许仅靠机械门禁（Type-A）或同家族自审放行正式晋升；本硬门禁仅阻断正式冻结/确认/晋升，**绝不阻断既有预算内夜间探索（`budget.json` / `MAX_NIGHT_PIVOTS=2`）**。（*注：跨模型评审提示词一律使用学术同行评审术语 `Independent Verification / Falsification Check / Error-Slice Audit`*）。
2. **反空洞挑刺契约（`Counterexample or Silence`）**：
   - 每条 `FAIL` 阻塞项必须同时给出 **`file:line` + 实跑失败命令 + 观测到的原始数值 vs 阈值**；无实跑反例的风格挑刺一律丢弃。缺原始真值数据直接判 `BLOCKED`。
3. **3-Round Convergence Protocol（三轮收敛审查协议，防无限拉扯与 Worktree 泛滥）**：
   - **Threat Model / Non-Goals 约束**：审查必须严格遵守规范中的 Threat Model 与 Non-Goals；**严禁**将明确列为 Non-Goals 的范围外 Fuzzing 或风格偏好作为 `P0/P1` 阻塞项。
   - **严重度分级**：仅 **`P0`（安全/数据损坏/核心契约失效）与 `P1`（功能缺陷/回归/测试未过）** 可阻塞放行；**`P2`（建议/打磨/非阻断改进）一律输出 `PASS WITH NOTES` 放行**，绝不因 P2 打回重审。
   - **Round 1（全量首审并锁定台账）**：执行完整 Stage 1（目标与 `contract.json` 对齐）+ Stage 2（逐行源码、实跑命令与原始数值证据）审计，输出**编号锁定的 P0/P1 问题台账**（如 `P0-1`, `P1-1`）。
   - **Round 2 & Round 3（严格增量复核 Scoped Delta Re-Check ONLY）**：只允许核验 Round-1 已锁定 P0/P1 台账的闭环情况，以及 `git diff <prev_sha>..<curr_sha>` 引入的新回归；**严禁**在增量复核中发散新造 diff 之外或 Threat Model 之外的阻塞项。
   - **硬上限 = 3 轮（自动熔断转人工）**：与 Layer 1 `runtime_guard.py`（同 `HEAD` 最多 3 轮审查 `REVIEW_LOOP_CIRCUIT_BREAKER`、红灯区最多 1 次最终审查 `RED_REVIEW_LIMIT_EXCEEDED`）对齐；若 Round 3 结束仍有未解 P0/P1，立即停手，运行 handoff `--mode STUCK` 将阻塞分歧升级交由人类拍板。
   - **每轮审查结束强制清理 Worktree**：记录完该轮审查结论后，立即 `git worktree remove` / `git worktree prune` 清理临时审查 worktree 与临时分支，避免触发 `WORKTREE_SPRAWL_LIMIT`。
4. **免审白名单（防无效损耗）**：
   - 仅改文档注释、纯格式化/类型注解、或全量输出逐字节不变的重构，且 `git diff -U0` **未命中任何敏感符号**（`split|scaler|fit\(|mask|reduction|\.mean\(|\.sum\(|denom|fillna|default=|\.get\(|errors=.coerce|dropna|drop_duplicates|unit|convert|seed|metric|eval\(|no_grad`）、累计免审改动 `< 150` 行时免跑完整红队；一旦命中敏感符号，无论改几行均强制触发。

---

## 1. 四大必审关卡：逐文件、逐行逻辑与原始字节实证清单

### R1 — 课题方案定稿与大版本升代（`01_*_Master_Plan.md` 新建或 `vX.0` 升代）
- **必打开文件**：`01_*_Master_Plan.md`、实验机原始数据清单/磁盘文件、集群算力队列状态。
- **核验两层方案**：确认 Master Plan `<= 80` 行且 `<= 16 KiB`（`plan_schema: 2`），只在 `phases/` 展开至多 1 张当前阶段合同卡，提前写好的后续阶段卡为零；运行 handoff `--lint`，确认当前卡通过五节结构（`GOAL/CONTEXT/OUTPUT/BOUNDARY/VERIFY`）与静态 `VERIFY` 检查。
- **必交 ≤200 字最坏情形必拒备忘录**：取代不痛不痒的均衡优缺点表——审查者先假设该方案将在顶会/顶刊被直接拒稿，用 ≤200 字直击最致命的 1–2 个物理、数据、泄漏或基线死穴及对应实测证伪路径。
- **必跑 5 项实证核查（含 T1–T4 四关证伪）**：
  1. **T4 磁盘真值与统计功效底数**：实查磁盘上真实存在且非空（严禁假设“应该有 DFT/溶剂标签”）的过筛总样本数 $N_{\text{total}}$ 与目标难切片测试样本数 $N_{\text{slice,test}}$；校验 $N_{\text{slice,test}} \ge (1.96\sigma/\delta)^2$，不达标或关键物理条件缺失直接判 `FAIL / BLOCKED`。
  2. **T1 数学物理 0 步对称性实测 & T3 训练–推理路径回放**：不训练直接核验核心表示/方程是否满足置换/旋转/守恒/立体化学约束（`T1`）；沿真实推理输入字段回放一遍，确认部署时所有输入可得、无训练期特权标签悄悄泄漏（`T3`）。
  3. **算力预算可行性**：核算 $\text{GPUh} = N_{\text{HPO}} \times N_{\text{seeds}} \times N_{\text{arms}} \times \text{epochs} \times t_{\text{epoch}} \le 50\%$ 可用预算。
  4. **近 3 年文献撞车检索、代码优先四刀全文验真与静默归档**：先查本地文献库与 `<NOTES_DIR>` 已存体检笔记防重复搜索，再用 $\ge 3$ 组检索式查 Semantic Scholar / arXiv / ChemRxiv（2024–2026）。**严禁仅凭摘要误报撞车或盲选基线**：对最接近的 **Top 3–5 篇**高危工作必走省 Token 一手瀑布（官方开源代码优先 $\rightarrow$ `arxiv.org/html` 或 `.tex` 章节直抽 $\rightarrow$ 本地 PDF 工具跳页与公式截图 $\rightarrow$ 公开 PDF 切页工具）核实 **4 刀位点**（单反应重训 vs 跨反应泛化协议、定理/先验硬假设、元素范围与推理算力账单、末页 `Limitations`），合法 OA PDF 可归档至文献库并挂 $\le 8$ 行体检子笔记（暂存 `<NOTES_DIR>/.inbox_staging/`）；汇成 **《实证能力·缺口与可复用轮子热力矩阵》**（带 `p.X / Prop.Y` 精确坐标，无全文标 `⚪ 仅摘要·禁判撞车`）；确属“同任务 + 同数据 + 同方法类”或放着现成开源轮子重复自研的判 `FAIL`。
  5. **T2 20 行傻瓜基线地板（Floor）与 Oracle 天花板夹逼**：在计划切分（全集 + 目标难切片）上实跑均值/中位数与 `Morgan/DRFP + kNN/RF` 地板分，并在可得理想特征或实验噪声上界处校验提升空间；若简单基线已达成功线或连 Oracle 天花板都提不动，判题目病态（`FAIL`）。

### R2 — 数据处理与切分代码（解锁 `expkit freeze` 的前置硬门槛）
- **必逐行精读的源码逻辑**（`prepare_and_eval/`、`*ingest*`、`*clean*`、`*split*`）：
  1. **解析与列映射**：正则提取、表头对齐、文件编码与异常行显式行号报错（`CleanSmiles` / `parse_inputs_strict`）。
  2. **物理单位与正负号换算**：逐行核对 `Eh ↔ kcal/mol ↔ kJ/mol ↔ eV`、`log/pX` 底数与能垒正负号约定，**手算复核至少 1 处转换系数**。
  3. **过滤、去重与化学规则**：价态/电荷/配位数判据、去重主键、盐/溶剂剥离顺序与立体化学保留逻辑。
  4. **零静默兜底扫描**：科学条件与真值列出现 `fillna`、`.get(k, default)`、`or 0`、`errors='coerce'` 或 `try/except` 吞错直接判 `FAIL`（缺数必须输出 `BLOCKED.json`）。
- **必跑 5 项原始字节检验**：
  1. **前 20 行并排溯源**：原始输入前 20 行与处理后前 20 行逐列比对数值量级、符号与单位。
  2. **5 样本垂直穿透（含 $\ge 3$ 条边界样本）**：固定种子抽取 5 个样本（必含盐/混合物、立体异构、极端数值或缺失项边界），从原始日志/SI 页码 `Evidence` 一路手算追踪至终表。
  3. **行数瀑布精确平账**：`原始总行数 - 各过滤步骤剔除数(附原因) == 最终行数`，差 1 行即判 `FAIL`。
  4. **全列分布与防拷贝**：输出每列直方图、空值率、唯一值数、极值；过 `assert_physical_scale_and_disjoint`（防把 `xTB` 拷进 `DFT`），分类科学字段单一值占比 $>30\%$ 强制排查默认填充。
  5. **零泄漏切分与负例必红**：`Train / Val / Test` 在全长 InChIKey、14 位连通性骨架块（防立体异构泄漏）及 Bemis–Murcko 骨架上交集严格为 `0`；跑 `locked/tests/` 负例谎言夹具必须红灯拦截。

### R3 — 深度学习模型、训练与评测代码（解锁 `expkit launch --stage confirmatory` 的前置硬门槛）
- **必逐行精读的张量与循环源码**（`modules/mod_*.py`、`src/` 模型/Loss/评测）：
  1. **子模块真接通与梯度流**：`__init__` 定义的每一层在 `forward` 均参与输出计算，无死分支、无覆盖写、无误加 `.detach()`。
  2. **Padding / Attention Mask 极性与归一化**：`key_padding_mask` / `attn_mask` 透传至**每一层**消息传递与注意力；池化分母为真实有效原子/节点数（严禁对含 pad 零向量的张量直接 `.mean(dim=1)`，核对 `True=保留` vs `True=屏蔽` 极性）。
  3. **对称性与置换不变性**：图/集合读出对节点重排不变（禁 `x[:, 0]` 或跨节点 `flatten`），3D 模块满足旋转/平移不变或等变契约。
  4. **Loss 掩码与有限值护栏**：Loss 仅在有效标签掩码上归约（禁 `nan_to_num(target, 0)`），每步强制 `if not torch.isfinite(loss): raise FloatingPointError(...)`。
  5. **评测模式与固定分母锁**：`evaluate()` 同时开启 `model.eval()` + `torch.no_grad()`，评测 `DataLoader` 必为 `drop_last=False`，且走 `evaluate_fixed_denominator` 锁死 `n_eval == n_expected`（严禁 `dropna` 或 `preds[~isnan(preds)]` 偷删失败预测抬高指标）。
  6. **预处理防泄漏**：Scaler / Normalizer / 词表仅在 `Train` 切分上 `fit` 并盖 `stamp_train_fit` 指纹戳。
- **必跑 6 项运行期实证**：
  - `assert_flag_off_identical`（开关关闭与 Baseline 逐位一致）
  - `assert_flag_on_differs`（开关开启输出有差异且新分支反传梯度范数非零）
  - `assert_mask_invariance`（同一样本 2 倍零填充 + 节点顺序打乱，输出误差 $\le 10^{-5}$）
  - `assert_conditioning_used`（在验证集上打乱反应条件特征列 5 次，误差必须显著劣化；不掉点说明条件分支被架空，直接判 `FAIL`）
  - `assert_train_fit_provenance`（保存的均值方差与仅训练集重算一致至 $10^{-8}$，且与全表统计量不同）
  - **Overfit-32 收敛铁证**：32 条固定样本关正则跑 $\le 500$ 步，`overfit32.log` 训练损失下降 $\ge 2$ 个数量级。

### R4 — 实验结果与科学结论晋升（解锁 `expkit verdict <run_id> keep` 与报喜的前置硬门槛）
- **必打开核验的原始产物**：`runs/<run_id>/manifest.json`（核对干净 `git_sha`、`protected_tree_sha`、配置哈希与种子）、逐样本原始预测表、`CLAIMS.md`、`verdicts.jsonl`。
- **必交 ≤200 字最坏情形必拒备忘录 & `DataRefuted` 自动 `KILL` 铁律**：先用 ≤200 字直击结果最易被审稿人击穿的弱点（如难切片掉点、基线调参不公或泄漏嫌疑）；**一旦公平对照（同 HPO 预算、多 Seed、无实现 Bug）证明核心假设在预注册目标难切片上与基线打平或被击败，直接判 `FAIL (DataRefuted -> Reject & Pivot)`，立即记入 `DEAD_ENDS.md`（行尾附 `killed_by= / evidence= / valid_under= / revive_if=<data|compute|tool|method|literature>:<非空条件>`），严禁以“再多跑几天/再加几个 Seed”拖延止损！**
- **必跑 5 项硬核对账（严禁采信 Codex 摘要或单看总体均分）**：
  1. **脱离项目脚本独立重算指标**：审计会话自带独立几行公式直接从逐样本原始预测表重算全量指标（固定分母，计入失败样本），与 `final_metrics.json` 偏差 $>10^{-6}$ 直接判 `FAIL`。
  2. **预注册目标难切片差分核验（回答“结果到底是不是我们想要的结果”）**：分别输出 **预注册目标难切片**、其余互补切片与全集的 $\Delta\text{Metric}$（带样本数 $n$ 与多 Seed 区间）。**若全集平均分上涨但目标难切片持平或恶化，定性为“简单多数样本掩盖核心退化（Masked Regression）”，直接判 `FAIL` 拒收！**
  3. **同调参预算多 Seed 统计裁决（`compare_arms`）**：核实新模块与 Tuned Baseline 享有完全相同的 HPO 预算与选模准则，$\ge 3$ 个完全相同 Seed，按 `variance_mode` 分层验方差（`stochastic`/`multistart` 须 `std > 0`，`deterministic` 确定性求解器允许 `std == 0` 不强造假抖动），且 `compare_arms` 裁决为 `WIN`。
  4. **Top-3 最大改善与 Top-3 最大错例个例物理溯源**：核查预测值物理量纲/合理区间，回溯原始分子与实验出处，排查与训练集近邻拷贝。
  5. **反常暴涨的标签打乱（Y-Scrambling）捷径排查**：当涨幅 $>2\times$ 预期或突破实验重复噪声天花板时，用打乱后的训练集标签重训同管线——若测试分未跌回均值傻瓜基线，必有特征/ID/排序捷径泄漏，直接判 `FAIL`。

---

## 2. 一行命令免手写 JSON 签发 `exp-kit` 摘要凭证（通过审查后执行）

仅当上述审查全项 `PASS` 后，由总控在**非构建模式**（`EXPKIT_AGENT=0`）下调用 `expkit record-audit`——工具会**自动计算 Git 目标摘要、自动计算 `--inspect` 文件 SHA-256、现场实跑 `--run-check` 校验退出码并截取真实输出写入只读单次凭证**（绝不手搓 JSON）：

```bash
<EXPKIT_VENV>/bin/expkit record-audit \
  --project <project> \
  --gate <R2|R3|R4> \
  --repo <worktree_path> \
  --builder-session <builder_thread_id> \
  --auditor-model <cross_family_auditor_model> \
  --auditor-session <auditor_thread_id> \
  --inspect <prepare_and_eval_or_src_or_manifest_file> \
  --run-check "<verification_command>"
```
