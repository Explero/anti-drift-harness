# Pstack safeguards

## Progress

- [x] Verify gpu01, inspect the clean main worktree, and create the feature branch.
- [x] Add regressions and implement the quick check, ledger stall warning, and template.
- [x] Back up and verify the local project-handoff hook change.
- [x] Run Ruff and the optimized pytest suite, verify records isolation, and commit.

## Decisions

- Use the ledger's existing run order and persist the current stall flag on rows for the claim.
- Launch reads the most recent ledger build. A keep verdict or an eligible gain resets
  the claim; an explicit discard takes precedence over the metric.
- The optional quick-check callback receives the candidate model and the batch.

## Verification notes

- Main collected 91 tests. Before implementation, the focused regression run
  reported 9 failures for the missing features and 2 passes for warning exclusions.
- The real records root had only its existing untracked `.gitignore` outside
  `.git` before testing.
- The hook matched backup output with `EXPKIT_AGENT` unset or set to `0`.
  With `EXPKIT_AGENT=1`, it exited zero with no output or new state.
- Both Ruff checks passed. Optimized pytest reported `102 passed, 2 warnings in 32.99s`.
  The real records root retained the same HEAD and ignore file and had zero test artifacts.
