---
name: upgrade
description: "Run the 5-stage control-plane upgrade SOP (upgrade_spec_v1, spec Red-Team, isolated worktree RED->GREEN, review, Tier-3 sign-off & live parity). Use ONLY for /upgrade."
disable-model-invocation: true
---

# `/upgrade` — Control-Plane Upgrade Protocol (`upgrade_spec_v1`)

Use this protocol for any change to the `anti-drift-harness` control plane. Never edit `main`, live `~/.gemini/config/`, or T3 profile configs directly.

## 1. Three-Tier Change Ladder
- **Tier 0 (Docs / Typo Only)**: Zero executable, hook, or template contract changes. Fast review and `--ff-only` merge.
- **Tier 1 (Small Layer-2 Fix)**: Scoped fix outside `local-guard/hooks/**`, `contract.json`, and frozen templates. Tests + independent review before `--ff-only` merge.
- **Tier 2 (Release / Multi-Module / Control-Plane Upgrade)**: Full `upgrade_spec_v1` spec, Spec Red-Team (`<= 3` rounds), isolated worktree RED->GREEN, independent code review, and mandatory human Tier-3 sign-off prior to `--ff-only` merge and dual live-config sync.

## 2. Five-Stage Pipeline
1. **Research & Anchor**: Capture exact `base_commit` (40-hex), frozen SHA-256 locks, and active reference workspaces. Check compatibility before designing new modules.
2. **Author `upgrade_spec_v1`**: Copy `rules/UPGRADE_SPEC.template.md` to `docs/<REL>_UPGRADE_SPEC.md` (`<= 200` lines, `<= 32 KiB`, pure LF, zero BOM/CJK). Declare exact `Allowed Edit Paths`, `Frozen Paths`, `### Threat Model & Non-Goals`, and `FAIL_TO_PASS` matrix.
3. **Spec Red-Team (`<= 3` rounds)**: Independent reviewer audits scope, edge cases, and threat model until `PASS` or `PASS_WITH_NOTES` (`spec_redteam_rounds` in `1..3`). Set `status: APPROVED` and validate:
   ```powershell
   python -B -O skills/gemini/upgrade/scripts/check_upgrade_spec.py docs/<REL>_UPGRADE_SPEC.md --require-approved
   ```
4. **Isolated Worktree RED -> GREEN**: Branch from `base_commit` in a separate worktree. Commit genuine failing RED tests first (`test(...)`), then implement minimal GREEN code (`feat(...)`). Run all `VERIFY` commands (`-B` and `-B -O`), AST assert scan (`0`), Layer-1 SHA-256 lock check, differential parity, and `--check-diff-scope <base_commit>`.
5. **Independent Review & Tier-3 Sign-Off**: Run isolated read-only code review (zero P0/P1, Test-Integrity Diff Audit). Stop before merging to `main` or syncing live configs. After explicit human approval: `--ff-only` merge, backup live configs, sync dual Windows roots, and run `--check-live-parity`.

## 3. Five Anti-Drift Barriers
1. **Layer-1 Freeze**: `layer1_unlock: false` blocks any `local-guard/hooks/**` entry in Allowed and requires `runtime_guard.py` + `protected_paths.py` in Frozen.
2. **Diff-Scope Lock**: `--check-diff-scope` rejects committed, dirty, and untracked files outside `Allowed \ Frozen`.
3. **RED-First Proof**: Tests are committed failing before implementation and audited for zero weakening.
4. **Differential Parity**: Existing single-track reference workspaces must remain byte-for-byte identical.
5. **Live Parity Lock**: `--check-live-parity` verifies SHA-256 equality between repo scripts/hooks and live config roots.
