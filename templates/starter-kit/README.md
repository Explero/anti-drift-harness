# Anti-Drift Harness `v3.3-Slim` Starter Kit

5-minute Day-1 onboarding for software and AI-agent repositories:

1. Initialize Git and copy this starter kit into your repository root:
   `git init -b main`
2. Scaffold the two-layer plan and handoff baton:
   `python -B -O <harness>/skills/gemini/handoff/scripts/extract_handoff_state.py --project-dir . --init <Name> --gpu01-info N/A-local-only`
3. Copy `contract.template.json` to `contract.json`, set `"locked": true`, commit, and tag the baseline anchor:
   `git add . && git commit -m "v0 baseline" && git tag -a baseline/<name>/v0 -m "v0"`
4. Refresh the auto handoff block and run the lint gate:
   `python -B -O <harness>/skills/gemini/handoff/scripts/extract_handoff_state.py --project-dir . --write-auto --gpu01-info N/A-local-only`
   `python -B -O <harness>/skills/gemini/handoff/scripts/extract_handoff_state.py --project-dir . --lint`

> Tip: Always pass `-B` when running local Python tests so `__pycache__` never dirties frozen `tests/acceptance/`.
