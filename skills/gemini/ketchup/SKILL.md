---
name: ketchup
description: "Catch the user up on what changed since their last message (or overnight runs) in plain human words, leading immediately with decisions waiting on them. Use ONLY for /ketchup."
disable-model-invocation: true
---

# `/ketchup` — 1-Minute Plain-Language Progress & Decision Briefing

Catch the user up on what happened since their last message (including subagents or overnight remote runs) in **`/bro` plain human language** — read-only, zero jargon, under ~120 words for the summary.

1. **Open with 1 sentence naming what waits on the user right now** (or say nothing waits on them).
2. **What changed (plain spoken bullets)**:
   - Say what came of each task ("Baseline reproduced with 1.8% seed spread", not "CI job #42 exited 0"). Skip commit hashes, internal paths, and raw logs unless needed to act. Verify every number against the real artifact/manifest first.
3. **Calls waiting on the user (decidable from this reply alone)**:
   - List only genuine decisions or approvals only the human can make (merge to `main`, discard vs pivot, unlock `eval-test`, scope choice). Never invent busywork calls.
   - For each call: **the decision needed** + **your recommended pick** + **the 1-line evidence** + **the risk/cost**.
4. **Overnight Trail Audit (`Attention`, include whenever overnight or autonomous runs occurred)**:
   - Inspect `night_decisions.tsv` (if present) and underlying run manifests/transcripts (cross-model reviewed whenever an autonomous agent ran overnight) for decisions lacking real file/commit evidence pointers, skipped verification gates, or silent threshold relaxation.
   - Output `Attention (reviewed by <model>): 0 flagged decisions` when clean, or list the 1–3 suspicious decisions in plain spoken bullets right below the action items.
