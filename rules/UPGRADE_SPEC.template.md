---
spec_schema: upgrade_spec_v1
title: <short upgrade title>
target_release: vX.Y.Z
tier: 2
base_commit: 0000000000000000000000000000000000000000
status: DRAFT
layer1_unlock: false
spec_redteam_rounds: 0
spec_redteam_verdict: PENDING
---

# <Upgrade Title>

## GOAL
State the problem, scope, and concrete measurable outcomes of this upgrade.

## CONTEXT
Record base commit anchors, existing contracts, frozen SHA-256 locks, and reference workspaces.

## OUTPUT
List each module, deliverable path, behavior change, and backward-compatibility invariant.

## BOUNDARY
### Allowed Edit Paths
- `path/to/allowed_file.py`

### Frozen Paths
- `local-guard/hooks/runtime_guard.py`
- `local-guard/hooks/protected_paths.py`

### Threat Model & Non-Goals
List top abuse/bypass failure modes and explicit non-goals (including Layer-1 lock status).

### Execution & Worktree Constraints
Develop in an isolated non-`main` worktree, commit RED tests before GREEN implementation, pass independent review, and stop before `main` merge or live sync for Tier-3 approval.

## VERIFY
### `FAIL_TO_PASS` RED->GREEN Test Matrix

| ID | Target & Probe (Positive + Negative / Abuse Bypass) | Expected Verdict |
| --- | --- | --- |
| T01 | Describe positive and negative probe | PASS / Reject |

### Verification Commands

```powershell
python -B -O skills/gemini/upgrade/scripts/check_upgrade_spec.py docs/<SPEC>.md --require-approved --check-diff-scope <BASE_SHA> --repo .
```
