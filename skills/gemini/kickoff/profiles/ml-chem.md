# Kickoff Domain Profile — Scientific ML & Chemistry (`S0`/`S3` + `exp-kit`)

> **适用节点**：仅在 **S0 课题首次冻结前**（`expkit freeze` 之前）或 **S3 同假设连败触发 `PREMISE_STALL` 需换路线** 时启用。只做认知对齐、跑几分钟原型与立 `contract.json` 草案，**不写正式训练代码**。

## 1. 钉住问题、竞争解释与 Walking Skeleton 基线
1. **先查再问 + 人类先手**：先查本地文献库、`<NOTES_DIR>` 与 `DEAD_ENDS.md`；凡查库/跑统计可知的事实不反问用户。若描述对应多个子任务，用 ≤200 字大白话对齐口径与代价；先收 PI 直觉，过“换名词空壳自检”。
2. **竞争解释与防循环验证**：从失败/掉点切入时，列 ≥3 类竞争解释（数据泄漏/噪声、管线 Bug、基线欠调、真实机制瓶颈）与最便宜区分检验（`test_split ≠ discovery_slice`，含真阴性对照）；从新方向切入时追问“真机会还是无数据死坑”及“物理上限还是旧表示假象”。
3. **四刀验真与最糙端到端骨架**：外部候选/撞车 Top 3–5 篇复用 `/paper` 四刀瀑布与 HTML 热力矩阵（禁凭摘要判撞车）。数据就绪时先跑 20 行便宜强基线（如 `DRFP/Morgan + Ridge/RF` 严格分组切分）并设计**最糙端到端 Walking Skeleton**，确认投入紧扣核心端到端目标而非沉溺单子问题。

## 2. 防同质发散与 ≤3 张指挥官概念卡
1. **双模型发散**：确认非 Bug/噪声天花板后，用 Gemini + Claude 新鲜上下文从 2 个互补视角发散，过滤“代理指标 ≠ 真实化学目标”的假好点子；探索期不提前逼收口。
2. **≤3 张概念卡（每张 ≤4 行）**：只挑当前决定生死的 ≤3 个核心概念（全集转 `/reframe`）：
   - ① 一句话人话定义；
   - ② `<NOTES_DIR>` 笔记或 `concepts/` 玩具代码路径；
   - ③ 有论文/笔记出处的化学失效边界；
   - ④ 学会后指挥 AI 的一句杠杆话术。

## 3. 拍板收口与实验仓初始化
1. **初始化协调骨架（严禁省略 `--gpu01-info`）**：
   - S0 在本机运行（**必须显式传 `--gpu01-info`**，否则会静默回退为 `N/A-local-only` 导致漏掉远端 `gpu01` 检查清单）：
     ```bash
     python -B -O "<SKILLS_DIR>/handoff/scripts/extract_handoff_state.py" --project-dir "<ProjectDir>" --init <ProjectName> --gpu01-info "<branch>@<sha> dirty=no"
     ```
   - 在实验工作区运行 `expkit init-project` 生成含 `contract.json` 模板（`claim_id`、`core_e2e_goal`、`domain_redlines`、`min_clusters`、`alpha`、`passes: false`）、`locked/` 与 Git 钩子的实验仓；
   - S3 换路线同步升 `plan_version` 并过 `--lint`。
2. **锁定两层方案**：把预注册、硬锚点与 If-Then 止损门槛写进 `<= 80` 行的 Master Plan（`plan_schema: 2`）。S0 只写 `Phase_0_Contract.md`；Phase 1 及之后逐张展开，先查实上一阶段的完成凭据（如 `VERIFY_RECEIPT.json`）和真实错例切片。
3. **分歧实测裁决**：实现分歧不文字争论 >1 轮，直接拿 32 样本真实切片跑 5 分钟对比定胜负。
4. **跑前预测与探索启动**：请 PI 补一句**跑前预测**记入预注册后，再交由执行通道开工（探索期用 `expkit launch --stage scout`）。
