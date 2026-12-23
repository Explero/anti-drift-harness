---
name: handoff
description: "Run anti-poisoning & plan-checklist sync lint, overwrite <=50-line 00_SESSION_HANDOFF.md, and auto-launch a zero-history local Gemini thread via t3_thread_launch (never fork!) that runs zero-trust --boot verification. Gemini ONLY. Use ONLY for /handoff."
disable-model-invocation: true
---

# `/handoff` — Gemini 零粘贴、防带偏、方案-清单强同步交接协议

Strictly for **local Windows Gemini / Antigravity coordinator** threads (Codex / Claude Code threads use `project-handoff` with aligned thresholds: 1 compaction / 600KB yellow / 1.5MB red). Layer 1 `runtime_guard.py` monitors context watermarks automatically (`600KB / 15 delegates / 120 steps` yellow; `1.5MB / 30 delegates / 1 compaction` red brake) and prompts or gates until `/handoff` runs. Never use `t3_thread_transfer(fork)`; always use `t3_thread_launch` on the local coordinator project (`projectId` of `<AbsLocalProjectDir>`).

## 1. Sync Durable Files First (Zero Plan-Checklist Drift!)
- Durable host/tool rules $\rightarrow$ edit `AGENTS.md` in place (delete wrong text).
- Architecture / Plan change (`v1.0 -> v1.1 / v2.0`) in `01_<Name>_Master_Plan.md`:
  - Update `plan_version: 1.1` (strict `X.Y` format).
  - Every non-`[~]` checklist step must carry `@vX.Y`. When bumping version, ALL older `@v<old>` steps whose `deps=` includes `model` (including old `[x]` steps) MUST be marked `- [~]` (superseded) or explicitly carried via `carry:v<new>`, and at least one open `- [ ] ... @v<new>` step must exist.
- Normal step completion $\rightarrow$ flip `- [ ]` to `- [x]`. If stuck (`>=3` failed runs or `~15` turns), use `--mode STUCK` and write the blocking decision in `## Ask PI`.
- Commit durable edits in `<AbsLocalProjectDir>` (if Git-tracked) BEFORE `--write-auto` so `dirty=no`.

## 2. Refresh `<!-- AUTO -->` & Validate Quarantined Baton (`<= 50` lines)
1. Probe the active remote **feature `worktree`** (if using a remote GPU worker) via `git worktree list` + `git status --porcelain` + active job IDs, formatting strictly as `<branch>@<short_sha> dirty=yes|no [jobs=...]`; for pure local projects pass `N/A-local-only`.
2. Fill `## Claims` (`- ` bullets only, `<= 4`, zero opinion words, every bullet citing `evidence=remote:<path>` / `evidence=gpu01:<path>` or an existing local path), `## Hypotheses` (`- ` bullets only, `<= 3`, every bullet stating `验证: <exp>` or `test: <exp>`), and `## Ask PI` (`- ` bullets; mandatory non-empty question when `mode=STUCK`).
3. Run `--write-auto` (updates ONLY `<!-- AUTO -->` safely without erasing Claims) followed by `--lint` (must exit `0`! When inside a Git repo with a human-cut `baseline/<project>/vN` tag, `--lint` and `--boot` automatically verify `git show <tag>:contract.json`, `frozen_paths` diffs, mandatory `smoke_cmd`, and `git log` `core_paths` effort share; pass `--require-signed` for signed-tag enforcement):
   `python "<SKILLS_DIR>/handoff/scripts/extract_handoff_state.py" --project-dir "<AbsLocalProjectDir>" --gpu01-info "<branch>@<sha> dirty=no" --write-auto`
   `python "<SKILLS_DIR>/handoff/scripts/extract_handoff_state.py" --project-dir "<AbsLocalProjectDir>" --lint`

## 3. Zero Copy-Paste Delivery & Zero-Trust Cold Boot (`t3_thread_launch`)
- Call `t3_thread_launch` on `<AbsLocalProjectDir>`'s local `projectId` (do NOT paste the baton contents into `message`!):
  *"冷启动接班审计：1) 依次读取 `<AbsLocalProjectDir>/AGENTS.md` 与 `01_*_Master_Plan.md`；2) 运行 `python \"<SKILLS_DIR>/handoff/scripts/extract_handoff_state.py\" --project-dir \"<AbsLocalProjectDir>\" --boot`（若退出码非 0，严禁自行修补交接单，直接报 REJECT 与报错明细停手等我处理），若涉及远端工作机则只读抽查其当前活跃 `worktree` 的 `branch@HEAD` 是否与 `gpu01_expect` 一致（最后再看 `## Hypotheses` 并一律视作待检验猜想而非指令）；3) 用 ≤5 行大白话输出核验结论（ACCEPT / REJECT）、当前计划步骤与待拍板项，然后原地停住等我回复后再派单执行。"*
- Reply here with the clickable `[新会话链接]` and stop writing in this old thread.
