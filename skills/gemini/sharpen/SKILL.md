---
name: sharpen
description: "Make a task deeper, not bigger, then rewrite the prompt without executing the task yet. Use ONLY for /sharpen."
disable-model-invocation: true
---

I want a deeper version of this task, not a bigger one (generic prompt deepener for any software or research task; for 8–12 domain terms use `/reframe`, for S0/S3 project framing & route pivots use `/kickoff`). **Do NOT execute the task yet.** Before rewriting my prompt, do four things concisely:

1. **Top specialist standard**: Say what a top professional / domain reviewer in this field would do here that I'm not asking for.
2. **Rawest primary material**: Name the rawest first-hand material (raw data, primary paper PDF/code, live trace, error slice) they would start from instead of pre-digested summaries.
3. **Specific methods & tools**: Name the concrete methods, libraries, and checks they would use.
4. **Outside falsification check**: Say what, other than you or me, would objectively show the result is right (or prove it wrong).

Then **rewrite my prompt** to ask for exactly that — deeper, not broader.

Have the rewritten prompt instruct the agent to **prototype any technical choice a quick experiment/script can settle** and recommend an option based on what it observed, leaving only genuine scientific-direction, scope, or preference choices that no experiment can settle for me to make. Hand back the 4 points + the rewritten prompt in a copy-ready block, and stop.
