# anti-drift-harness

> **A minimal, zero-dependency, 3-layer engineering harness that prevents AI coding & research agents from drifting off-goal, degrading in long contexts, corrupting `main`, or faking empirical results.**
>
> 一套极简、零第三方依赖、科研与软件工程通用的三层防跑偏护栏框架：把容易被 AI 遗忘的长篇文字规矩下沉为代码级硬拦截。

## Why This Exists

Long-running multi-agent workflows fail in predictable ways:
1. **Context Rot**: Sessions balloon past several megabytes or trigger silent auto-compaction, causing agents to forget invariants and thrash.
2. **Goal Drift & Proxy Hacking**: Agents quietly edit evaluation contracts, cherry-pick easy subsets, or report verbal summaries without verifying raw outputs.
3. **Repository Chaos**: Direct commits to `main`, concurrent writers stepping on each other in the same checkout, or bypassing hooks with `--no-verify`.
4. **Empirical Blind Spots (in ML / Scientific Computing)**: Vacuous `all([]) == True` checks, underpowered statistical tests, mismatched baseline budgets (e.g., `maxiter=1`), or rigid `std > 0` rules that break deterministic solvers.

`anti-drift-harness` solves this with **three cleanly decoupled layers** — zero bloated third-party skill packs, minimal prose rules (`<= 100` lines), and machine-checked invariants.

```mermaid
flowchart TD
    L1["Layer 1: Universal Runtime Guard (local-guard/)<br/>Zero-dependency Python hooks for any software or research repo"]
    L2["Layer 2: Slim Maps & Core Governance Skills (rules/ + skills/)<br/><=100-line navigation maps + handoff, redteam, pin, sharpen"]
    L3["Layer 3: Experimental Workspace Gatekeeper (exp-kit/ v2.3)<br/>Optional — only for ML/scientific experiment workspaces"]

    L1 -->|"Enforces watermarks, worktree, main lock, single-writer, contract lock"| L2
    L2 -->|"Separates authoring from independent read-only audit"| L3
```

## Repository Structure

```text
anti-drift-harness/
├── local-guard/                         # Layer 1 — Universal runtime hooks (Research & Software)
│   ├── hooks/
│   │   ├── runtime_guard.py             # PreInvocation / PreToolUse / PostToolUse guard (stdlib only)
│   │   ├── baseline_anchor.py           # Signed/protected baseline/* Git tag verifier + git-log effort check
│   │   └── tests/
│   │       ├── test_runtime_guard.py    # DoD-1 unit + DoD-2 real subprocess bypass probes
│   │       └── test_baseline_anchor.py  # Baseline anchor, smoke_cmd, signed tag & effort-share tests
│   └── templates/
│       ├── antigravity.hooks.json       # Hook registration template for Antigravity / Gemini
│       └── codex.hooks.json             # Hook registration template for Codex CLI
├── rules/                               # Layer 2A — Slim <=100-line navigation map templates
│   ├── GEMINI.template.md
│   └── AGENTS.template.md
├── skills/                              # Layer 2B — Core governance & anti-drift skills
│   ├── gemini/
│   │   ├── handoff/                     # Deterministic <=50-line baton + anti-poisoning linter & tests
│   │   ├── redteam/                     # R1–R4 independent read-only verification protocol
│   │   ├── benchmark-checklist/         # 7-question fast empirical sanity check
│   │   ├── pin/                         # Human-gated <=45-line 1-page idea board + linter & tests
│   │   ├── bro/                         # Zero-jargon plain-language restatement
│   │   ├── ketchup/                     # 1-minute plain-language progress & decision briefing
│   │   ├── sharpen/                     # Prompt deepener (deeper, not bigger)
│   │   ├── reframe/                     # 8–12 high-leverage expert terms & cross-field analogies
│   │   └── chem-sharpen/                # S0/S3 scientific project framing & Walking Skeleton protocol
│   └── codex/
│       └── project-handoff/             # Codex compaction/size handoff reminder hook + tests
├── exp-kit/                             # Layer 3 — Experimental workspace gatekeeper (v2.3)
│   ├── pyproject.toml
│   ├── src/expkit/                      # Trunk-anchored locks, scout channel, empirical & v2.3 gates
│   └── tests/                           # 660+ tests (zero-assert -O safe)
└── docs/
    ├── ARCHITECTURE.md                  # Deep dive into all 3 layers & threat model
    └── INSTALLATION.md                  # Step-by-step setup & verification commands
```

## Key Capabilities

### Layer 1 — Universal Runtime Guard (`local-guard/hooks/runtime_guard.py`)
Pure Python standard library (`0` external dependencies). Enforces four invariants at real tool boundaries (`exit 0` + JSON `{"decision": "deny"}` contract for Antigravity, plus Codex `compaction_reminder.py`):
- **Two-Tier Context Watermark Handoff**:
  - *Yellow Advisory* (`PreInvocation`, deduplicated once per bucket): `>= 600 KB` transcript OR `>= 15` delegations OR `>= 120` steps.
  - *Red Brake* (`PreToolUse`): `>= 1.5 MB` transcript OR `>= 30` delegations OR `>= 1` auto-compaction blocks new heavy write delegations while whitelisting read-only tools and `/handoff` cold-start recovery.
- **Mandatory `worktree` & Direct `main`/`master` Protection**: Blocks write delegations missing `isolation: "worktree"` (with actionable fix instructions) and blocks direct `git commit`/`git push` on protected trunk branches unless explicitly overridden by a human (`HUMAN_MAIN_OVERRIDE=1`).
- **Single-Writer Lock per Repository**: Prevents concurrent write agents from colliding in the same repo while allowing parallel read-only `research`/`review` tasks (with TTL/release safety).
- **Tamper Protection on Locked `contract.json`, `.git/`, & `baseline/*` Tags**: Best-effort defense-in-depth shell/tool guard (not an OS sandbox) blocking `write_file`/`edit_file` on locked `contract.json` or `.git/` internals, whole-tree git resets/restores/stashes, output-flag overwrites, dangerous `git config` aliases/filters, `git replace`, and mutating `git tag`/`update-ref`/`fetch`/`push` operations on `baseline/*` tags unless overridden by a human (`HUMAN_CONTRACT_UNLOCK=1` / `HUMAN_REANCHOR=1`). The cryptographic backstop is `baseline_anchor.py` verifying signed/remote-protected Git tags directly against raw Git blob objects.
- **Signed/Protected Baseline-Anchored Handoff (`local-guard/hooks/baseline_anchor.py`)**: Prevents "poisoned batons" across session resets. After human sign-off on a signed (`git tag -s` + `git verify-tag`) or remote-protected `baseline/<project>/vN` tag, both outgoing `--lint` and incoming `--boot` read rules strictly from `git show refs/tags/<tag>:contract.json` (`--no-replace-objects`, rejecting `refs/replace/`), protect `target_slices` & `data_manifest` against tampering, verify optional external SHA-256 `data_manifest` files (JSON or `sha256sum`, `--data-root`, anti-traversal/symlink/junction), enforce signing ratchets, verify ancestry (`git merge-base --is-ancestor`), detect edits/untracked files/`--skip-worktree`/`--assume-unchanged` in `frozen_paths`, run mandatory `<=15s` E2E/golden `smoke_cmd` (pass `--no-smoke` on untrusted freshly cloned repos before inspecting), and emit `CORE_EFFORT_LOW` if `<30%` of recent non-merge commits touched `core_paths`.
- **Reuse-Before-Build Companion Wheels (Optional Plug-Ins)**: Pair `smoke_cmd` and data entrypoints with mature open-source tools instead of custom glue — `pytest-regressions` / `syrupy` (golden numeric & API snapshots), `Pandera` (row-conservation & physical range contracts like `T < Tc`), `Hypothesis` (property tests against hardcoded cheats), and `ast-grep` + `ruff` + `import-linter` (AST & layer checks).

### Layer 2 — Slim Maps & Core Skills (`rules/` + `skills/`)
- **Anti-Bloat Navigation Maps**: `rules/GEMINI.template.md` and `rules/AGENTS.template.md` stay well under 100 lines and include an automated character-ceiling test in `test_handoff_redteam.py`.
- **Anti-Poisoning Handoff Baton (`skills/gemini/handoff/`)**: Enforces `<= 50` lines, exact plan-version checklist sync (`@vX.Y`), zero opinion words in `## Claims`, real file/remote evidence pointers, and zero-trust `--boot` verification.
- **Human-Gated 1-Page Idea Board (`skills/gemini/pin/`)**: Overwrite-not-append 3-section Markdown board (`<= 45` lines, `<= 2400` chars) with mechanical `--lint` enforcement.
- **Two-Stage Independent Review (`skills/gemini/redteam/`)**: Stage 1 checks alignment with the original end-to-end goal & `contract.json`; Stage 2 audits line-by-line source, raw outputs, DoD-1 unit probes, and DoD-2 entrypoint failure tests.

### Layer 3 — `exp-kit` v2.3 (`exp-kit/`)
Scoped strictly to ML / scientific experiment workspaces (completely optional for general software projects):
- **Trunk-Anchored Git Hooks & External Data Sealing**: Locks `main`/`master`/`origin/HEAD`, `target_slices`, and `data_manifest` in locked `contract.json` even against `git commit --no-verify`, detached HEAD, orphan branches, or pre-lock branches (`reference-transaction` + `pre-commit`). Ships Vault Holdout runbook (`prepare_and_eval/VAULT_HOLDOUT.md`, opt-in via `--with-chem-templates`) and `verify_data_manifest` / `check_split_tanimoto_leakage`.
- **`--stage scout` & Karpathy Single-Variable Loop**: Allows fast prototyping without unlocking `verdict keep`; `expkit verdict <run_id> discard --reset-worktree <path>` durably logs dead-ends before safely removing verified secondary experiment worktrees; `assert_leave_one_out_ablation` (`--ablation-json`), `assert_single_hypothesis_scope`, and `--strict-simplicity` prevent redundant patch bloat.
- **Pre-Flight Sanity Gates**: `assert_y_scrambling_collapses` / `run_y_scrambling_check`, `assert_can_overfit` (Overfit N=32), and `assert_beats_floor_baseline` (Dummy + traditional ML floor), bundled into `<80`-line `prepare_and_eval/r2_sanity_gates.py`.
- **Pre-Registered `target_slices` & Error Diff Tables**: `assert_target_slices_pass` enforces overall pass + fixed-denominator non-regression/gain on pre-registered hard slices in `compare_arms` and `verdict keep`; `expkit inspect-errors <run_id> --compare-to <base> --diff-table --top-k 5` renders Top-K regressions and improvements on `dev-diag`/`val` (enforcing `FINAL_TEST_FORBIDDEN` without altering `receipt_sha` or `CASE_TARGETING_FORBIDDEN`), paired with optional `discover_error_slices`.
- **Empirical Anti-Falsification Guards (`checks.py`)**:
  - `assert_non_vacuous_checks`, `assert_domain_bounds_and_baseline_parity`, and stratified `variance_mode` (`stochastic` | `multistart` | `deterministic`).

## Quick Verification (Run All Tests)

All suites pass under `python -B -O` (ensuring zero reliance on bare `assert` statements):

```bash
# 1. Layer 1 — Local runtime guard, baseline anchor & Codex compaction reminder
python -B -O local-guard/hooks/tests/test_runtime_guard.py
python -B -O local-guard/hooks/tests/test_baseline_anchor.py
python -B -O skills/codex/project-handoff/tests/test_compaction_reminder.py

# 2. Layer 2 — Handoff anti-poisoning red-team suite (35 cases) & /pin board linter
python -B -O skills/gemini/handoff/tests/test_handoff_redteam.py
python -B -O skills/gemini/pin/tests/test_pin_board.py

# 3. Layer 3 — exp-kit v2.1-final (653 tests)
cd exp-kit
python -m pip install -e ".[dev]"
python -B -O -m pytest -q
```

See [docs/INSTALLATION.md](docs/INSTALLATION.md) for wiring hooks into Antigravity/Gemini and Codex CLI, and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full design rationale.

## License

MIT — see [LICENSE](LICENSE).
