---
name: chem-sharpen
description: >-
  Use ONLY when the user explicitly invokes /chem-sharpen at S0 topic framing
  (before expkit freeze) or S3 module pivot (on PREMISE_STALL). Disambiguates
  the problem, plans a Walking Skeleton + cheap baseline number, anchors <=3
  steering concepts (deferring full vocabulary to /reframe and full-text matrix
  to /paper), and asks at most 2-3 irreversible strategic questions.
disable-model-invocation: true
---

# `/chem-sharpen` — AI+Chem 课题立项与破局协议（单一真相源）

> **硬边界**：仅在 **S0 课题首次冻结前** 或 **S3 同假设连败需换路线** 时手动调用。日常小改严禁调用；本流程只做认知对齐、跑几分钟原型与立 `contract.json` 草案，**不写正式训练代码**。需要 8–12 词术语全景转 `/reframe`，需要批量文献精读与四刀热力矩阵转 `/paper`，需要通用提示词深化转 `/sharpen`。

## 1. 钉住问题、竞争解释与 Walking Skeleton 基线
1. **先查再问 + 人类先手**：先查本地文献库、`<NOTES_DIR>` 与 `DEAD_ENDS.md`；凡查库/跑统计可知的事实不反问用户。若描述对应多个子任务，用 ≤200 字大白话对齐口径与代价；先收 PI 直觉，过“换名词空壳自检”。
2. **竞争解释与防循环验证**：从失败/掉点切入时，列 ≥3 类竞争解释（数据泄漏/噪声、管线 Bug、基线欠调、真实机制瓶颈）与最便宜区分检验（`test_split ≠ discovery_slice`，含真阴性对照）；从新方向切入时追问“真机会还是无数据死坑”及“物理上限还是旧表示假象”。
3. **四刀验真与最糙端到端骨架**：外部候选/撞车 Top 3–5 篇复用 `/paper` 四刀瀑布与 HTML 热力矩阵（禁凭摘要判撞车）。数据就绪时先跑 20 行便宜强基线（如 `DRFP/Morgan + Ridge/RF` 严格分组切分）并设计**最糙端到端 Walking Skeleton**，确认投入紧扣核心端到端目标而非沉溺单子问题。

## 2. 防同质发散与 ≤3 张指挥官概念卡
1. **双模型发散**：确认非 Bug/噪声天花板后，用 Gemini + Claude 新鲜上下文从 2 个互补视角发散，过滤“代理指标 ≠ 真实化学目标”的假好点子；探索期不提前逼收口。
2. **≤3 张概念卡（每张 ≤4 行）**：只挑当前决定生死的 ≤3 个核心概念（全集转 `/reframe`）：① 一句话人话定义；② `<NOTES_DIR>` 笔记或 `concepts/` 玩具代码路径；③ 有论文/笔记出处的化学失效边界；④ 学会后指挥 AI 的一句杠杆话术。

## 3. 单轮减法演化与 2–3 道不可逆战略题
- 初定方向后做 1 轮减法对比（只替失效零件，模块与主张数只降不升）。
- 事实/小实验可定项机器测完直报，可逆实现细节 AI 拟默认值记账，**只端上 2–3 道不可逆战略大题**（含建议方案与实证依据），停手等 PI 拍板。

## 拍板收口
1. **初始化骨架**：S0 在本机运行 `extract_handoff_state.py --init <ProjectName>`，并在实验工作区运行 `expkit init-project` 生成含 `contract.json` 模板（`claim_id`、`core_e2e_goal`、`domain_redlines`、`min_clusters`、`alpha`、`passes: false`）、`locked/` 与 Git 钩子的实验仓；S3 换路线同步升 `plan_version` 并过 `--lint`。
2. **锁定两层方案**：把预注册、硬锚点与 If-Then 止损门槛写进 `<= 80` 行的 Master Plan（`plan_schema: 2`）。S0 只写 Phase 0 合同卡；Phase 1 及之后的合同卡逐张展开，先查实上一阶段的完成凭据（如 `VERIFY_RECEIPT.json`）和真实错例切片。
3. **分歧实测裁决**：实现分歧不文字争论 >1 轮，直接拿 32 样本真实切片跑 5 分钟对比定胜负。
4. 请 PI 补一句**跑前预测**记入预注册后，再交由执行通道开工（探索期用 `expkit launch --stage scout`）。
