# Control-Plane Upgrade SOP (`anti-drift-harness`)

This SOP governs every modification to the `anti-drift-harness` control plane (hooks, verification scripts, templates, skill protocols, and schemas).

## 1. Change Tiers

| Tier | Scope | Required Gates |
| --- | --- | --- |
| Tier 0 | Docs or typo fixes with zero runtime effect | Read-only check, `--ff-only` merge |
| Tier 1 | Scoped Layer-2 fix outside `local-guard/hooks/**` and frozen templates | Unit tests + independent review, `--ff-only` merge |
| Tier 2 | Multi-module release or governance upgrade | `upgrade_spec_v1`, Spec Red-Team (`<= 3` rounds), isolated worktree RED->GREEN, independent review, human Tier-3 sign-off, dual live sync + `--check-live-parity` |

## 2. Five-Stage Pipeline

1. **Stage 1 — Anchor & Reuse Audit**: Record the exact 40-hex `base_commit`, frozen SHA-256 locks (`runtime_guard.py`, `protected_paths.py`), and active reference workspaces.
2. **Stage 2 — Spec Freeze (`upgrade_spec_v1`)**: Copy `rules/UPGRADE_SPEC.template.md` to `docs/<REL>_UPGRADE_SPEC.md` (`<= 200` lines, `<= 32768` bytes, pure LF, zero BOM/CJK). Enumerate disjoint `Allowed Edit Paths` and `Frozen Paths`, `### Threat Model & Non-Goals`, and `FAIL_TO_PASS` matrix.
3. **Stage 3 — Spec Red-Team (`<= 3` rounds)**: Independent read-only review until `PASS` or `PASS_WITH_NOTES`. Validate with `check_upgrade_spec.py --require-approved`.
4. **Stage 4 — Isolated Worktree RED -> GREEN**:
   - Create a feature worktree branching from `base_commit`. Never edit `main` or live configs.
   - Commit 1 (`test(...)`): add approved spec and failing RED test suites; record non-zero RED exit.
   - Commit 2 (`feat(...)`): implement deliverables cleanly; do not weaken Commit 1 tests.
   - Run all `VERIFY` checks under both `python -B` and `python -B -O`, `ruff check --no-cache`, AST assert scan (`0`), Layer-1 SHA-256 lock check, differential parity, and `check_upgrade_spec.py --require-approved --check-diff-scope <base_commit>`.
5. **Stage 5 — Independent Code Review & Tier-3 Sign-Off**:
   - Launch a physically isolated read-only reviewer (`isolation: "worktree"`) for Test-Integrity Diff Audit, spec-to-code audit, and live command re-execution.
   - Cap review loops at 3 rounds until `0 P0 / 0 P1` (`PASS` or `PASS_WITH_NOTES`).
   - Stop before merging to `main` or syncing live configs. After explicit human sign-off:
     1. Run standalone `git merge --ff-only <40-hex-sha>` (no auto-push).
     2. Back up live config directories before copying.
     3. Sync scripts and skills to dual Windows config roots.
     4. Verify live parity via `check_upgrade_spec.py --check-live-parity --target-root ... --hooks-root ...`.

## 3. Rollback

Because every release records its pre-merge `main` 40-hex anchor and backs up live configs prior to sync, revert safely by restoring the backup and resetting the unpushed branch or creating a forward revert commit under human sign-off.
