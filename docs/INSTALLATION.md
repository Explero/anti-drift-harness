# Installation & Setup

All components are modular. Install only the layers you need.

## Prerequisites
- Python `>= 3.10` (Layers 1 & 2 use the Python standard library only).
- Git `>= 2.30` (with `worktree` and `reference-transaction` hook support).
- Optional for Layer 3 (`exp-kit`): `pytest` and `ruff` for running the test & lint suite.

## 1. Install Layer 1 — Antigravity / Gemini Runtime Guard

1. Clone this repository to a stable local path, e.g. `<INSTALL_DIR>`.
2. Copy `local-guard/templates/antigravity.hooks.json` into your Antigravity global hooks file:
   - Standalone Antigravity: `~/.gemini/config/hooks.json`
   - T3 Code managed Antigravity: `<T3_USERDATA>/providers/antigravity/<profile>/config/hooks.json`
3. Replace `<PYTHON_EXE>` with your absolute Python executable path (e.g., `/usr/bin/python3` or `C:\Python312\python.exe`) and `<INSTALL_DIR>` with your clone path.
   > **Windows Tip**: Do not wrap the executable path in outer double quotes inside `hooks.json` if the path contains no spaces; Windows `cmd /c` misparses nested quotes.
4. Verify locally:
   ```bash
   python -B -O local-guard/hooks/tests/test_runtime_guard.py
   ```

### Optional Environment Overrides
- `HUMAN_MAIN_OVERRIDE=1`: Temporarily allow a human operator to commit/push directly on `main`/`master`.
- `RUNTIME_GUARD_ALLOW_HANDOFF_BYPASS=1`: Emergency one-shot bypass for red-zone handoff blocking.

## 2. Install Layer 1 (Codex Companion) — Compaction & Size Reminder

1. Copy `skills/codex/project-handoff/` into `~/.codex/skills/project-handoff/`.
2. Merge the hook entries from `local-guard/templates/codex.hooks.json` into `~/.codex/hooks.json`, replacing `<PYTHON_EXE>`, `<INSTALL_DIR>`, and `<STATE_DIR>`.
3. Verify:
   ```bash
   python -B -O skills/codex/project-handoff/tests/test_compaction_reminder.py
   ```

## 3. Install Layer 2 — Slim Maps & Core Skills

1. Copy `rules/GEMINI.template.md` to your global Gemini instructions path (e.g., `~/.gemini/config/GEMINI.md`) and replace `<PROJECTS_ROOT>`, `<NOTES_DIR>`, `<REFERENCE_MANAGER>`, and `<COMPUTE_HANDBOOK_PATH>` with your local paths (or remove optional sections).
2. Copy `rules/AGENTS.template.md` to your repository root as `AGENTS.md`.
3. Copy any desired skills from `skills/gemini/` into your `~/.gemini/config/skills/` directory and replace `<SKILLS_DIR>`, `<PROJECTS_ROOT>`, and `<NOTES_DIR>` placeholders in `SKILL.md` and domain profiles. Also copy `local-guard/hooks/baseline_anchor.py` into `~/.gemini/config/hooks/baseline_anchor.py` (or next to `extract_handoff_state.py`) so `--lint`/`--boot` always find the baseline anchor verifier.
4. **Unified Project Root & English-Internal Isolation (v3.3.2)**:
   - Set `ANTI_DRIFT_PROJECTS_ROOT` (or pass `--projects-root <dir>` on `--init <project_slug>`) so every new coordinator workspace is scaffolded cleanly under `<PROJECTS_ROOT>/<project_slug>` (defaults portably to `./projects/<project_slug>` when unset; `--project-dir` remains supported for explicit overrides and is mutually exclusive with `--projects-root`):
     ```bash
     export ANTI_DRIFT_PROJECTS_ROOT="/path/to/projects"
     python -B -O skills/gemini/handoff/scripts/extract_handoff_state.py --init my-project --gpu01-info N/A-local-only
     ```
   - `--init <project_slug>` enforces a strict ASCII slug (`^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`, rejecting spaces, CJK, traversal, and Windows reserved names `CON`/`PRN`/`AUX`/`NUL`/`COM1`..`9`/`LPT1`..`9`) before touching disk.
   - All newly scaffolded plans, phase contracts, rules, skills, and handoff batons are **100% English** (`(one-shot baton, <=50 lines)`, `- none`) while coordinators communicate with humans in plain ELI5 user language. Existing in-flight legacy Chinese batons continue passing `--lint` and `--boot` untouched, and cleanly upgrade to the canonical English header on `--write-auto` while preserving tail bytes bit-for-bit.
   - In v3.3.3, `--init` starts new workspaces with an initial commit on `main`, a safe `.gitignore` if absent, and `PROGRESS.md`, then checks out `dev/workspace`. Use `--no-git` only with `--init` to opt out. Existing repositories keep their branches and history. Schema-2 workspaces outside Git receive `LOCAL_WORKSPACE_NOT_GIT_WARNING` during lint and boot.
   - Version local coordination and the remote experiment repo separately. Keep raw data, checkpoints and sealed hold-outs outside Git and track `DATASET_CARD.md`, `data.sha256` and `split_manifest.json`. Lint and boot reject circular `## Claims` and verify local `VERIFY_RECEIPT*.json` citations. ML R3 requires the opening Plan-to-Code Parity Table and full production source inspection.
   - Verify the updated harness with `python -B -O -m pytest -p no:cacheprovider -q local-guard/hooks/tests skills/gemini/handoff/tests skills/gemini/pin/tests skills/codex/project-handoff/tests`.
5. Optional: set `PIN_BOARD_DIR` if you want `/pin` boards stored in a central notes folder instead of `./ideas`:
   ```bash
   export PIN_BOARD_DIR="/path/to/your/notes/ideas"
   ```
6. Verify skill linters:
   ```bash
   python -B -O skills/gemini/handoff/tests/test_handoff_redteam.py
   python -B -O skills/gemini/handoff/tests/test_v332_workspace_and_language.py
   python -B -O skills/gemini/pin/tests/test_pin_board.py
   ```

## 4. Install Layer 3 — `exp-kit` (Experimental Workspaces Only)

Install `exp-kit` inside a dedicated virtual environment on your experiment machine (e.g., GPU workstation):

```bash
cd exp-kit
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Verify full test suite and linter
ruff check
python -B -O -m pytest -q
```

Initialize a new experiment repository (pass `--with-chem-templates` to also scaffold `prepare_and_eval/r2_sanity_gates.py` and `prepare_and_eval/VAULT_HOLDOUT.md`):
```bash
expkit init-project --name my-experiment --repo /path/to/experiment-repo --with-chem-templates
```

Run exploratory iterations freely without unlocking `keep`, inspect Top-5 regressions/improvements vs baseline, and safely discard failed worktrees:
```bash
expkit launch --project my-experiment --stage scout ...
expkit inspect-errors <run_id> --project my-experiment --compare-to <base_id> --diff-table --top-k 5
expkit verdict <run_id> discard --project my-experiment --reason "no slice gain" --reset-worktree /path/to/wt
```

Verify external dataset manifests against a signed baseline tag (Layer 1, stdlib-only):
```bash
python -B -O local-guard/hooks/baseline_anchor.py --repo /path/to/repo --data-root /data/public
```
