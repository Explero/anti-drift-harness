# Kickoff Domain Profile — Scientific ML & Chemistry (`S0`/`S3` + `exp-kit`)

> **Applicable Gates**: Invoke ONLY at **S0 before initial project freeze** (prior to `expkit freeze`) or **S3 after repeated same-hypothesis failures trigger `PREMISE_STALL`** requiring a route pivot. Perform framing, minutes-long floor prototyping, and `contract.json` drafting only — **no production training code**.

## 1. Ground the Problem, Competing Explanations & Walking Skeleton Baseline
1. **Inspect First + Human Intuition First**: Inspect the local reference library, `<NOTES_DIR>`, and `DEAD_ENDS.md` before asking anything; never ask facts checkable via disk lookup or a quick stat script. If the request spans multiple sub-tasks, lay out their scope and cost in plain language (`<= 200` words); capture PI intuition first and pass a terminology-swap empty-shell check.
2. **Competing Explanations & Anti-Circular Validation**: When entering from a failure or metric drop, list `>= 3` competing explanations (data leakage/noise, pipeline bug, undertuned baseline, true mechanistic bottleneck) paired with the cheapest distinguishing test (`test_split != discovery_slice`, including a true negative control). When entering a new direction, probe whether it is a real opportunity or a zero-data dead end, and a true physical ceiling or a legacy-representation artifact.
3. **4-Cut Primary Verification & Roughest E2E Skeleton**: For the Top 3–5 candidate or colliding papers, reuse the `/paper` 4-cut primary-source waterfall and HTML capability matrix (never judge collision from abstracts alone). Once data is ready, run a 20-line cheap floor baseline (e.g., `DRFP`/`Morgan` + Ridge/RF under strict grouped splits) and design the roughest end-to-end **Walking Skeleton** tied to the final objective rather than an isolated proxy sub-task.

## 2. Anti-Homogeneous Divergence & `<= 3` Commander Concept Cards
1. **Cross-Model Divergence**: Once bug and noise ceilings are ruled out, diverge from two complementary perspectives using fresh Gemini + Claude contexts to filter out false-good ideas where proxy metrics diverge from the true chemical objective; do not prematurely force convergence during exploration.
2. **`<= 3` Concept Cards (`<= 4` lines each)**: Pick only the `<= 3` make-or-break concepts needed right now (defer the full 8–12 term glossary to `/reframe`):
   - (1) One-sentence plain-language definition;
   - (2) Path to a verified note in `<NOTES_DIR>` or runnable toy script under `concepts/`;
   - (3) Cited chemical failure boundary from primary papers/notes;
   - (4) One concrete steering phrase to direct AI execution.

## 3. Sign-Off Close-Out & Experiment Workspace Initialization
1. **Initialize Coordinator Workspace Under `<PROJECTS_ROOT>/<project_slug>` (NEVER omit `--gpu01-info`)**:
   - Choose a strict ASCII slug (`[A-Za-z0-9_-]`, `<= 64` chars, no spaces/CJK) and run locally with an **explicit `--gpu01-info`** (omitting it silently falls back to `N/A-local-only` and skips the remote `gpu01` checklist):
     ```bash
     python -B -O "<SKILLS_DIR>/handoff/scripts/extract_handoff_state.py" --projects-root "<PROJECTS_ROOT>" --init <project_slug> --gpu01-info "<branch>@<sha> dirty=no"
     ```
   - In the remote experiment workspace, run `expkit init-project` to scaffold the `contract.json` template (`claim_id`, `core_e2e_goal`, `domain_redlines`, `min_clusters`, `alpha`, `passes: false`), `locked/`, and Git hooks.
   - `--init` commits the local scaffold on `main`, installs a safe `.gitignore` if absent, and switches to `dev/workspace`. Version experiments in the remote experiment Git repo.
   - Keep raw data, checkpoints and sealed hold-outs outside Git on both sites. On POSIX, seal frozen data directories with `chmod 0555 <dir>` and files with `chmod 0444 <file>`. Commit `DATASET_CARD.md`, `data.sha256` and `split_manifest.json`. Generate `data.sha256` with `sha256sum <file>` and verify using `sha256sum -c data.sha256` from the recorded data root.
   - On an S3 route pivot, bump `plan_version` and pass `--lint`.
2. **Lock the Two-Layer Plan**: Write pre-registration, hard anchors, and If-Then stop gates into the `<= 80`-line Master Plan (`plan_schema: 2`) in English. At S0 author ONLY `Phase_0_Contract.md`; author Phase 1+ one card at a time only after inspecting prior completion receipts (`VERIFY_RECEIPT.json`) and real error slices.
3. **Empirical Dispute Resolution**: Never argue implementation disagreements in prose for `> 1` round — run a 5-minute comparison on a real 32-sample slice to decide.
4. **Pre-Run Prediction & Scout Launch**: Ask the PI to record a one-sentence **pre-run prediction** in pre-registration before handing off to execution (use `expkit launch --stage scout` during exploration).
