---
name: pin
description: "Human-gated distillation of chat insights, rejected dead-ends, and open blockers into a 1-page (<=45 lines) Obsidian Markdown state board verified by pin_board.py --lint. Zero passive overhead. Use ONLY for /pin."
disable-model-invocation: true
---

# `/pin` — 人工把门的一页纸灵感与概念状态板（防上下文淹没 · 零膨胀）

只在用户显式输入 `/pin` 时执行；平时严禁在后台自动记笔记。状态板默认存于 `$PIN_BOARD_DIR/<topic>.md`（未设置环境变量时为 `./ideas/<topic>.md`；也可通过 `--dir` 或 `--file` 指定路径）。

## 1. 两种人工把门模式（绝不自作主张塞垃圾）

1. **用户仅敲 `/pin`（未指明具体记哪条 $\rightarrow$ 先审后落）**：
   - 运行 `python "<SKILLS_DIR>/pin/scripts/pin_board.py" --list` 查看已有状态板；
   - 从近期对话提炼 **≤ 3 条**候选变更（标明 `[新增共识]` / `[改写旧条]` / `[移入弯路+原因]` / `[更新卡点]`）与目标文件名，**用 ≤ 8 行大白话请用户拍板，未获确认前不写盘**。
2. **用户敲 `/pin <明确要记的要点或指令>`（已拍板 $\rightarrow$ 以改代增落盘 + 亮改动）**：
   - 若目标板不存在，先运行 `pin_board.py --init --topic "<slug>" --title "<标题>"` 初始化；
   - **以改代增（Overwrite, Never Append-Only）**：新讨论推翻或深化旧想法时，**直接原地改写旧条，或将旧想法移入 `## ❌ 已排除的弯路` 并写明 `原因：...`**，同时同步顶部 `updated: YYYY-MM-DD`。

## 2. 强制机检门禁（未过 `--lint` 严禁交卷）

每次写盘后必须运行：
`python "<SKILLS_DIR>/pin/scripts/pin_board.py" --lint --file "<target.md>"`

- 硬约束：全文 **≤ 45 行 / ≤ 2400 字**；固定三栏 `## ✅ 核心共识与灵感`（≤7 条）、`## ❌ 已排除的弯路`（≤7 条，每条必含 `原因：`）、`## ❓ 待想通的卡点`（≤5 条）；单条 ≤ 180 字，禁塞代码块、嵌套子列表或流水账。若 `--lint` 退出码非 `0`，必须当场合并压缩至 `0` 退出。
- 交卷仅输出：可点击链接 `[<topic>.md](file:///...)` + 本次变更的 2–3 行摘要（若当前对话已超 20 轮，附一句提示可随时新开空白窗口读该 `.md` 满血续聊）。
