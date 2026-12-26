---
name: kickoff
description: >-
  Use ONLY when the user explicitly invokes /kickoff at S0 project framing
  (before locking contract.json / expkit freeze) or S3 route pivot (on
  PREMISE_STALL). Disambiguates the task, plans a Walking Skeleton + cheap
  floor baseline, loads the active domain profile, and asks at most 2-3
  irreversible strategic questions before initializing the Two-Layer Plan.
disable-model-invocation: true
---

# `/kickoff` — Universal Project Framing & Route-Pivot Protocol

> **Hard Boundary**: Invoke manually ONLY at **S0** (initial framing before locking `contract.json` / `expkit freeze`) or **S3** (route pivot on `PREMISE_STALL`). Framing, quick floor prototype, and `contract.json` draft only — **no production code**. Defer 8–12 domain terms to `/reframe`, full-text paper matrices to `/paper`, and single-prompt deepening to `/sharpen`.

> **Domain Profile Routing**: Before framing, read the active domain profile `profiles/<domain>.md` **relative to this `SKILL.md`'s parent directory** (never from the target repo):
> - Software / CLI / Backend / Tools -> `profiles/software.md`
> - AI Agent / Harness / Eval / Workflow Systems -> `profiles/ai-agent.md`
> - Scientific ML / Chemistry (`S0`/`S3`, `exp-kit`) -> `profiles/ml-chem.md`

## 1. Ground, Disambiguate & Expose Competing Explanations
1. **Inspect Disk First**: Read the existing repo, notes, `DEAD_ENDS.md`, and `PROGRESS.md` before asking anything; never ask facts checkable on disk or via a quick stat script.
2. **Disambiguate Multi-Task Requests**: If the goal maps to 2–3 distinct underlying tasks, lay out their scope and cost in plain language before committing.
3. **Competing Explanations (`>= 3`)**: List at least 3 competing explanations or dead-end failure modes (data/input defect, pipeline bug, weak baseline, true mechanism bottleneck) paired with the cheapest distinguishing probe.

## 2. Reuse-Before-Build & Cheap Walking Skeleton Floor
1. **Reuse Audit**: Search local modules and mature open-source tools before designing custom code.
2. **Floor + Walking Skeleton**: Before expanding scope, plan (or run a minutes-long prototype of) a cheap floor baseline and the roughest end-to-end **Walking Skeleton** tied directly to the final deliverable rather than a proxy sub-metric.

## 3. Single-Round Subtraction & `<= 2–3` Strategic Questions
- Run 1 subtraction pass: replace only broken parts; module and claim counts must be non-increasing.
- Settle factual choices with quick probes and assign documented defaults for reversible implementation details.
- Present **at most 2–3 irreversible strategic questions** (each with a concrete recommendation and empirical evidence), then **stop for user sign-off**.

## 4. Post-Sign-Off Close-Out (Two-Layer Plan + Contract Draft)
1. **Initialize Workspace (`<PROJECTS_ROOT>/<project_slug>`)**: Choose a strict ASCII slug (`^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`, no spaces, CJK, traversal, or reserved Windows device names) and run `extract_handoff_state.py --projects-root "<PROJECTS_ROOT>" --init <project_slug> --gpu01-info <profile_value>` (or set `ANTI_DRIFT_PROJECTS_ROOT`) using the `--gpu01-info` rule from the active domain profile. Keep all internal plans, phase contracts, logs, and agent/remote briefs in **100% English**; report to the human user in plain ELI5 user language.
   `--init` creates `main`, `dev/workspace` and a safe `.gitignore` for new workspaces. Follow the profile for dual-site Git and immutable data SHA-256 anchors.
2. **Lock Two-Layer Plan**: Author the frozen `<= 80`-line `plan_schema: 2` Master Plan (`01_*_Master_Plan.md`) and **ONLY** `phases/Phase_0_Contract.md` (`GOAL`/`CONTEXT`/`OUTPUT`/`BOUNDARY` with `### Threat Model & Non-Goals` under `## BOUNDARY`, plus an executable `VERIFY` block using `verify_runner.py`). Leave later phases unauthored until prior receipts are inspected.
3. **Draft Execution Artifacts**: Create `PROGRESS.md` (dynamic observations log) and draft `contract.json` (plus any profile-specific hooks/anchors).
4. **Cap Prose Debate**: Never argue implementation disagreements for more than 1 round in prose — settle them on a small real slice.
