---
name: reframe
description: >-
  Use ONLY when the user explicitly invokes /reframe, asks to "reframe" an idea
  or problem description, or asks for the 8-12 expert domain terms and
  neighboring-field analogies to sharpen a rough idea into precise steering
  language.
disable-model-invocation: true
---

# `/reframe` — Extract Expert Vocabulary & Steering Levers (Single Source of Truth)

> **Boundary**: This skill builds ONLY **8–12 precise expert terms + isomorphic neighboring-field analogies and breakdown boundaries**. It does NOT replace general prompt deepening (`/sharpen`) or S0/S3 universal project framing and route pivots (`/kickoff`).

Start from the user's actual files, code, and verbatim problem statement (never fill a generic template from vague summaries), and equip the user with the **exact expert terms and steering handles** needed to direct AI systems. For scientific computing or deep learning, search and anchor against the local knowledge base `<NOTES_DIR>` (full-text paper notes and runnable toy code under `concepts/`).

## Execution Steps

### 0. Problem Disambiguation (Mandatory — Prevent Solving the Wrong Problem)
If the user's rough description could map to **2–3 distinct underlying problems** (e.g., "reaction prediction" could mean forward product generation, single-step retrosynthesis, yield/condition regression, or 3D transition-state and barrier prediction), **split and list all 2–3 problems first**:
- Give each problem its **exact canonical name** + the **discriminating feature / experimental cost** that separates them at a glance;
- State explicitly which one best matches the current goal with a 1-sentence justification (so the user can switch immediately if they meant another).

### 1. Extract 8–12 High-Leverage Expert Terms (Ranked by Impact, Split into Two Tiers)
Order the 8–12 terms by how strongly they change the final system, presented in two tiers to avoid info-dumping:
- **Tier 1 (Top 3 Make-or-Break Terms — Know Before Building)**: Terms that directly govern evaluation splits, core architecture, or project viability;
- **Tier 2 (5–9 Control Terms — Reference During Iteration)**: Terms used for module design, debugging, and ablations.

**Every term MUST contain all 4 elements below (drop any term that lacks element #4; never pad):**
1. **Term Name + One-Sentence Plain Definition**: Explain the core mechanism clearly without jargon bloat;
2. **Mapping to the User's Own Words**: Point out which vague phrase or pain point in the user's prompt this term names precisely;
3. **Verifiable Grounded Anchor**:
   - Prefer linking verified local notes in `<NOTES_DIR>` (e.g., `[[Domain_Benchmark_Note]]`) or runnable toy scripts in `concepts/` (e.g., `<NOTES_DIR>/concepts/optimal_transport/sinkhorn_min.py`, noting which parameter to tweak to observe the effect directly);
   - When citing external open-source repos or papers, **verify directly that the link exists and uses the term with this exact meaning**; delete unverified citations rather than inventing them.
4. **Commander Steering Lever**: Give one concrete directive the user can speak or paste to constrain AI plans or expose hand-wavy shortcuts.

### 2. Borrow 2–3 Isomorphic Solutions from Neighboring Fields (Zero Analogy Hallucination)
Select 2–3 neighboring fields that solve the same mathematical or structural problem under a different name. For each, state explicitly:
- **What transfers cleanly** (the shared mathematical/structural mechanism);
- **Where the analogy breaks down** (under domain constraints such as atomic permutation symmetry, mass/charge conservation, enantiomer chirality collapse, or scaffold OOD shifts);
- **Which exact vocabulary transfers back**.
> **Hard Redline**: Every breakdown boundary MUST have an explicit mechanistic or cited paper/note basis; drop any analogy whose failure mode cannot be verified.

### 3. Surface Unstated Make-or-Break Blind Spots
List 2–3 crisp bullets naming critical failure points the user did not mention that reviewers or production runs will hit immediately (e.g., cheap floor baselines, label-noise ceilings, leakage-free split definitions).

### 4. Rewrite the Specification in Expert Steering Language
Using the newly established terms, rewrite the user's rough statement into a **compact, unambiguous expert specification ready to hand straight into architecture or `/kickoff` framing** — zero filler, zero padding.
