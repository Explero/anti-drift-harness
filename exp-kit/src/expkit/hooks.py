# ruff: noqa: E501
import shlex
import subprocess
import sys
from pathlib import Path

HOOK = """#!/bin/sh
# managed-by: expkit
export GIT_NO_REPLACE_OBJECTS=1
if [ "$1" = "prepared" ]; then
    rep_refs=$(git --no-replace-objects for-each-ref refs/replace/ 2>/dev/null || true)
    if [ -n "$rep_refs" ]; then
        echo "BLOCKED BY REFERENCE-TRANSACTION: git replace refs are forbidden" >&2
        exit 1
    fi
    if [ -n "${GIT_REPLACE_REF_BASE:-}" ]; then
        crep_refs=$(git --no-replace-objects for-each-ref "$GIT_REPLACE_REF_BASE" 2>/dev/null || true)
        if [ -n "$crep_refs" ]; then
            echo "BLOCKED BY REFERENCE-TRANSACTION: custom GIT_REPLACE_REF_BASE refs are forbidden" >&2
            exit 1
        fi
    fi
    graft_file=$(git --no-replace-objects rev-parse --git-path info/grafts 2>/dev/null || true)
    for gf in "$graft_file" "${GIT_GRAFT_FILE:-}"; do
        if [ -n "$gf" ] && [ -f "$gf" ] && grep -q '^[[:space:]]*[^#[:space:]]' "$gf" 2>/dev/null; then
            echo "BLOCKED BY REFERENCE-TRANSACTION: git grafts are forbidden" >&2
            exit 1
        fi
    done
    while read -r old new ref; do
        case "$ref" in refs/replace/*)
            echo "BLOCKED BY REFERENCE-TRANSACTION: refs/replace/* updates are forbidden" >&2
            exit 1
            ;; esac
        if [ -n "${GIT_REPLACE_REF_BASE:-}" ]; then
            rep_base="${GIT_REPLACE_REF_BASE%/}/"
            case "$ref" in "$rep_base"*)
                echo "BLOCKED BY REFERENCE-TRANSACTION: custom GIT_REPLACE_REF_BASE updates are forbidden" >&2
                exit 1
                ;; esac
        fi
        if [ "$ref" = "refs/heads/main" ]; then
            if [ "${HUMAN_MAIN_OVERRIDE:-0}" != "1" ]; then
                echo "main is protected: set HUMAN_MAIN_OVERRIDE=1 to override" >&2
                exit 1
            fi
        fi
        if [ "$ref" = "refs/heads/master" ]; then
            if [ "${HUMAN_MAIN_OVERRIDE:-0}" != "1" ]; then
                echo "master is protected: set HUMAN_MAIN_OVERRIDE=1 to override" >&2
                exit 1
            fi
        fi
        if [ "$ref" = "refs/remotes/origin/HEAD" ] && [ "${HUMAN_MAIN_OVERRIDE:-0}" != "1" ]; then
            echo "origin/HEAD is protected: set HUMAN_MAIN_OVERRIDE=1 to override" >&2
            exit 1
        fi
        default_ref=$(git --no-replace-objects symbolic-ref -q refs/remotes/origin/HEAD 2>/dev/null || true)
        default_branch="refs/heads/${default_ref#refs/remotes/origin/}"
        if [ -n "$default_ref" ] && [ "$ref" = "$default_branch" ]; then
            if [ "${HUMAN_MAIN_OVERRIDE:-0}" != "1" ]; then
                echo "default branch is protected: set HUMAN_MAIN_OVERRIDE=1 to override" >&2
                exit 1
            fi
        fi
        case "$ref" in refs/heads/*|HEAD) ;; *) continue;; esac
        case "$new" in ref:*) continue;; esac
        case "$new" in *[!0]*) ;; *) continue;; esac
        if [ "${COORDINATOR_UNLOCK:-0}" != "1" ]; then
            base="$old"
            case "$old" in *[!0]*) ;; *)
                base=
                for candidate in HEAD "$default_ref" refs/heads/main refs/heads/master; do
                    [ -n "$candidate" ] || continue
                    if git --no-replace-objects rev-parse -q --verify "$candidate" >/dev/null 2>&1; then
                        base="$candidate"
                        break
                    fi
                done
                ;; esac
            a=$(git --no-replace-objects rev-parse -q --verify "$base:locked" 2>/dev/null || true)
            b=$(git --no-replace-objects rev-parse -q --verify "$new:locked" 2>/dev/null || true)
            if [ "$a" != "$b" ]; then
                skip_locked=0
                if [ "$old" = "0000000000000000000000000000000000000000" ]; then
                    reachable=$(git --no-replace-objects for-each-ref --contains="$new" \
                        --format='%(refname)' refs/heads/ 2>/dev/null || true)
                    if [ -n "$reachable" ]; then
                        skip_locked=1
                    fi
                fi
                if [ "$skip_locked" -eq 0 ]; then
                    echo "BLOCKED BY REFERENCE-TRANSACTION: locked/ tree changed on $ref" >&2
                    exit 1
                fi
            fi
        fi
        if [ "${HUMAN_CONTRACT_UNLOCK:-0}" != "1" ]; then
            default_ref=$(git --no-replace-objects symbolic-ref -q refs/remotes/origin/HEAD 2>/dev/null || true)
            trunk_refs="refs/heads/main refs/heads/master"
            if [ -n "$default_ref" ]; then
                trunk_refs="$trunk_refs refs/heads/${default_ref#refs/remotes/origin/}"
            fi
            trunk_locked=0
            for trunk_ref in $trunk_refs; do
                git --no-replace-objects rev-parse -q --verify "$trunk_ref" >/dev/null 2>&1 || continue
                git --no-replace-objects cat-file -e "$trunk_ref:contract.json" 2>/dev/null || continue
                git --no-replace-objects show "$trunk_ref:contract.json" | python3 -c '
import json, math, subprocess, sys
def eq(a, b):
    if type(a) is not type(b): return False
    if isinstance(a, dict): return a.keys() == b.keys() and all(eq(a[k], b[k]) for k in a)
    if isinstance(a, list): return len(a) == len(b) and all(eq(x, y) for x, y in zip(a, b))
    return a == b
def nd(pairs):
    out = {}
    for k, v in pairs:
        if k in out: raise ValueError("dup")
        out[k] = v
    return out
def pf(s):
    v = float(s)
    if not math.isfinite(v): raise ValueError("inf")
    return v
def rc(tok): raise ValueError(tok)
def loads_strict(raw):
    return json.loads(raw.lstrip("\ufeff"), object_pairs_hook=nd, parse_constant=rc, parse_float=pf)
def norm_fp(raw):
    fp = str(raw).strip().replace("\\\\", "/").rstrip("/")
    while fp.startswith("./"): fp = fp[2:]
    return fp
protected=("claim_id", "core_e2e_goal", "domain_redlines", "min_clusters", "alpha", "frozen_paths", "target_slices", "data_manifest", "ablation_policy")
try:
    before = loads_strict(sys.stdin.buffer.read().decode("utf-8-sig"))
except Exception:
    print("BLOCKED BY REFERENCE-TRANSACTION: trunk contract.json is malformed or has duplicate keys", file=sys.stderr)
    raise SystemExit(1)
if not isinstance(before, dict):
    print("BLOCKED BY REFERENCE-TRANSACTION: trunk contract.json must be an object", file=sys.stderr)
    raise SystemExit(1)
locked = before.get("locked") is True or (before.get("locked") is not False and any(k in before for k in protected))
if not locked:
    raise SystemExit(2)
new, trunk = sys.argv[1:3]
try:
    after_b = subprocess.run(["git", "--no-replace-objects", "show", new + ":contract.json"], check=True, capture_output=True).stdout
    after = loads_strict(after_b.decode("utf-8-sig"))
except Exception:
    print("BLOCKED BY REFERENCE-TRANSACTION: locked contract deleted or invalid", file=sys.stderr)
    raise SystemExit(1)
if not isinstance(after, dict) or any((k in before)!=(k in after) or (k in before and not eq(before[k], after[k])) for k in protected) or (before.get("locked") is True and after.get("locked") is not True):
    print("BLOCKED BY REFERENCE-TRANSACTION: locked contract changed", file=sys.stderr)
    raise SystemExit(1)
for raw_fp in (before.get("frozen_paths") or []):
    fp = norm_fp(raw_fp)
    if not fp or fp.lower() == "contract.json": continue
    a = subprocess.run(["git", "--no-replace-objects", "rev-parse", "-q", "--verify", trunk + ":" + fp], capture_output=True, text=True).stdout.strip()
    b = subprocess.run(["git", "--no-replace-objects", "rev-parse", "-q", "--verify", new + ":" + fp], capture_output=True, text=True).stdout.strip()
    if a != b:
        print("BLOCKED BY REFERENCE-TRANSACTION: frozen_path " + fp + " changed", file=sys.stderr)
        raise SystemExit(1)
' "$new" "$trunk_ref"
                rc=$?
                if [ "$rc" -eq 2 ]; then
                    continue
                elif [ "$rc" -ne 0 ]; then
                    exit 1
                fi
                trunk_locked=1
            done
            if [ "$trunk_locked" -eq 0 ]; then
            base_oid="$old"
            skip_contract=0
            case "$old" in *[!0]*) ;; *)
                reachable=$(git --no-replace-objects for-each-ref --contains="$new" \
                    --format='%(refname)' refs/heads/ 2>/dev/null || true)
                if [ -n "$reachable" ]; then
                    base_oid=
                    skip_contract=1
                else
                    base_oid=$(git --no-replace-objects rev-parse --verify "${new}^" 2>/dev/null || true)
                fi
                ;; esac
            if [ "$skip_contract" -eq 0 ] && [ -n "$base_oid" ]; then
                if git --no-replace-objects cat-file -e "$base_oid:contract.json" 2>/dev/null; then
                git --no-replace-objects show "$base_oid:contract.json" | python3 -c '
import json, math, subprocess, sys
def eq(a, b):
    if type(a) is not type(b): return False
    if isinstance(a, dict): return a.keys() == b.keys() and all(eq(a[k], b[k]) for k in a)
    if isinstance(a, list): return len(a) == len(b) and all(eq(x, y) for x, y in zip(a, b))
    return a == b
def nd(pairs):
    out = {}
    for k, v in pairs:
        if k in out: raise ValueError("dup")
        out[k] = v
    return out
def pf(s):
    v = float(s)
    if not math.isfinite(v): raise ValueError("inf")
    return v
def rc(tok): raise ValueError(tok)
def loads_strict(raw):
    return json.loads(raw.lstrip("\ufeff"), object_pairs_hook=nd, parse_constant=rc, parse_float=pf)
def norm_fp(raw):
    fp = str(raw).strip().replace("\\\\", "/").rstrip("/")
    while fp.startswith("./"): fp = fp[2:]
    return fp
protected = ("claim_id", "core_e2e_goal", "domain_redlines", "min_clusters", "alpha", "frozen_paths", "target_slices", "data_manifest", "ablation_policy")
try:
    before = loads_strict(sys.stdin.buffer.read().decode("utf-8-sig"))
except Exception:
    print("BLOCKED BY REFERENCE-TRANSACTION: base contract.json is invalid", file=sys.stderr)
    raise SystemExit(1)
if not isinstance(before, dict):
    raise SystemExit(0)
locked = before.get("locked") is True or (
    before.get("locked") is not False and any(k in before for k in protected)
)
if not locked:
    raise SystemExit(0)
new, base_ref = sys.argv[1:3]
try:
    after_b = subprocess.run(["git", "--no-replace-objects", "show", new + ":contract.json"],
        check=True, capture_output=True).stdout
    after = loads_strict(after_b.decode("utf-8-sig"))
except Exception:
    print("BLOCKED BY REFERENCE-TRANSACTION: locked contract deleted or invalid",
          file=sys.stderr)
    raise SystemExit(1)
if not isinstance(after, dict) or any((k in before) != (k in after) or (k in before and not eq(before[k], after[k])) for k in protected) \
        or (before.get("locked") is True and after.get("locked") is not True):
    print("BLOCKED BY REFERENCE-TRANSACTION: locked contract changed", file=sys.stderr)
    raise SystemExit(1)
for raw_fp in (before.get("frozen_paths") or []):
    fp = norm_fp(raw_fp)
    if not fp or fp.lower() == "contract.json":
        continue
    a = subprocess.run(["git", "--no-replace-objects", "rev-parse", "-q", "--verify", base_ref + ":" + fp], capture_output=True, text=True).stdout.strip()
    b = subprocess.run(["git", "--no-replace-objects", "rev-parse", "-q", "--verify", new + ":" + fp], capture_output=True, text=True).stdout.strip()
    if a != b:
        print("BLOCKED BY REFERENCE-TRANSACTION: frozen_path " + fp + " changed", file=sys.stderr)
        raise SystemExit(1)
' "$new" "$base_oid" || exit 1
                fi
            elif [ "$skip_contract" -eq 0 ] \
                && [ "$old" = "0000000000000000000000000000000000000000" ]; then
                for existing_ref in $(git --no-replace-objects for-each-ref --format='%(refname)' refs/heads/); do
                    existing_oid=$(git --no-replace-objects rev-parse "$existing_ref" 2>/dev/null || true)
                    [ -n "$existing_oid" ] || continue
                    git --no-replace-objects cat-file -e "$existing_oid:contract.json" 2>/dev/null || continue
                    git --no-replace-objects show "$existing_oid:contract.json" | python3 -c '
import json, math, subprocess, sys
def eq(a, b):
    if type(a) is not type(b): return False
    if isinstance(a, dict): return a.keys() == b.keys() and all(eq(a[k], b[k]) for k in a)
    if isinstance(a, list): return len(a) == len(b) and all(eq(x, y) for x, y in zip(a, b))
    return a == b
def nd(pairs):
    out = {}
    for k, v in pairs:
        if k in out: raise ValueError("dup")
        out[k] = v
    return out
def pf(s):
    v = float(s)
    if not math.isfinite(v): raise ValueError("inf")
    return v
def rc(tok): raise ValueError(tok)
def loads_strict(raw):
    return json.loads(raw.lstrip("\ufeff"), object_pairs_hook=nd, parse_constant=rc, parse_float=pf)
try:
    before = loads_strict(sys.stdin.buffer.read().decode("utf-8-sig"))
except Exception:
    print("BLOCKED BY REFERENCE-TRANSACTION: existing branch contract.json is malformed", file=sys.stderr)
    raise SystemExit(1)
protected = ("claim_id", "core_e2e_goal", "domain_redlines", "min_clusters", "alpha", "frozen_paths", "target_slices", "data_manifest", "ablation_policy")
locked = isinstance(before, dict) and (before.get("locked") is True or
    (before.get("locked") is not False and any(k in before for k in protected)))
if not locked:
    raise SystemExit(0)
new, = sys.argv[1:]
try:
    after_b = subprocess.run(["git", "--no-replace-objects", "show", new + ":contract.json"],
        check=True, capture_output=True).stdout
    after = loads_strict(after_b.decode("utf-8-sig"))
except Exception:
    print(
        "BLOCKED BY REFERENCE-TRANSACTION: orphan commit cannot drop or alter locked contract",
        file=sys.stderr,
    )
    raise SystemExit(1)
if not isinstance(after, dict) or any(
    (k in before) != (k in after) or (k in before and not eq(before[k], after[k])) for k in protected
) or (before.get("locked") is True and after.get("locked") is not True):
    print(
        "BLOCKED BY REFERENCE-TRANSACTION: orphan commit cannot drop or alter locked contract",
        file=sys.stderr,
    )
    raise SystemExit(1)
' "$new" || exit 1
                done
            fi
            fi
        fi
    done
fi
exit 0
"""

PRE_COMMIT_HOOK = """#!/bin/sh
# managed-by: expkit
export GIT_NO_REPLACE_OBJECTS=1
rep_refs=$(git --no-replace-objects for-each-ref refs/replace/ 2>/dev/null || true)
if [ -n "$rep_refs" ]; then
    echo "BLOCKED BY PRE-COMMIT: git replace refs are forbidden" >&2
    exit 1
fi
if [ -n "${GIT_REPLACE_REF_BASE:-}" ]; then
    crep_refs=$(git --no-replace-objects for-each-ref "$GIT_REPLACE_REF_BASE" 2>/dev/null || true)
    if [ -n "$crep_refs" ]; then
        echo "BLOCKED BY PRE-COMMIT: custom GIT_REPLACE_REF_BASE refs are forbidden" >&2
        exit 1
    fi
fi
graft_file=$(git --no-replace-objects rev-parse --git-path info/grafts 2>/dev/null || true)
for gf in "$graft_file" "${GIT_GRAFT_FILE:-}"; do
    if [ -n "$gf" ] && [ -f "$gf" ] && grep -q '^[[:space:]]*[^#[:space:]]' "$gf" 2>/dev/null; then
        echo "BLOCKED BY PRE-COMMIT: git grafts are forbidden" >&2
        exit 1
    fi
done
if [ "${HUMAN_CONTRACT_UNLOCK:-0}" != "1" ]; then
    head_exists=0; stage_exists=0
    git --no-replace-objects cat-file -e HEAD:contract.json 2>/dev/null && head_exists=1
    git --no-replace-objects cat-file -e :contract.json 2>/dev/null && stage_exists=1
    if [ "$head_exists" -eq 1 ]; then git --no-replace-objects show HEAD:contract.json >/tmp/expkit-contract-head-$$; fi
    if [ "$stage_exists" -eq 1 ]; then git --no-replace-objects show :contract.json >/tmp/expkit-contract-staged-$$; fi
    default_ref=$(git --no-replace-objects symbolic-ref -q refs/remotes/origin/HEAD 2>/dev/null || true)
    trunk_dir=$(mktemp -d) || exit 1
    trap 'rm -rf "$trunk_dir"' EXIT
    trunk_index=0
    trunk_refs="refs/heads/main refs/heads/master"
    if [ -n "$default_ref" ]; then trunk_refs="$trunk_refs refs/heads/${default_ref#refs/remotes/origin/}"; fi
    for trunk_ref in $trunk_refs; do
        git --no-replace-objects rev-parse -q --verify "$trunk_ref" >/dev/null 2>&1 || continue
        git --no-replace-objects cat-file -e "$trunk_ref:contract.json" 2>/dev/null || continue
        git --no-replace-objects show "$trunk_ref:contract.json" >"$trunk_dir/$trunk_index" || exit 1
        trunk_index=$((trunk_index + 1))
    done
    python3 - "$head_exists" "$stage_exists" "$trunk_dir" \
        /tmp/expkit-contract-head-$$ /tmp/expkit-contract-staged-$$ /tmp/expkit-contract-trunk-$$ <<'PY'
import json, math, sys
from pathlib import Path
def eq(a, b):
    if type(a) is not type(b): return False
    if isinstance(a, dict): return a.keys() == b.keys() and all(eq(a[k], b[k]) for k in a)
    if isinstance(a, list): return len(a) == len(b) and all(eq(x, y) for x, y in zip(a, b))
    return a == b
def nd(pairs):
    out = {}
    for k, v in pairs:
        if k in out: raise ValueError("dup")
        out[k] = v
    return out
def pf(s):
    v = float(s)
    if not math.isfinite(v): raise ValueError("inf")
    return v
def rc(tok): raise ValueError(tok)
def load(path):
    try:
        raw = Path(path).read_bytes().decode("utf-8-sig")
        return json.loads(raw.lstrip("\ufeff"), object_pairs_hook=nd, parse_constant=rc, parse_float=pf)
    except Exception:
        return None
protected = ('claim_id', 'core_e2e_goal', 'domain_redlines', 'min_clusters', 'alpha', 'frozen_paths', 'target_slices', 'data_manifest', 'ablation_policy')
head_exists, stage_exists = map(int, sys.argv[1:3])
trunk_dir = Path(sys.argv[3])
paths = sys.argv[4:]
baselines = []
if head_exists:
    value = load(paths[0])
    if value is None:
        print('BLOCKED BY PRE-COMMIT: invalid HEAD contract', file=sys.stderr); raise SystemExit(1)
    baselines.append(value)
for trunk_path in sorted(trunk_dir.iterdir()):
    value = load(trunk_path)
    if value is None or not isinstance(value, dict):
        print('BLOCKED BY PRE-COMMIT: malformed trunk contract', file=sys.stderr); raise SystemExit(1)
    if value.get('locked') is True or (value.get('locked') is not False and any(k in value for k in protected)):
        baselines.append(value)
locked = [b for b in baselines if isinstance(b, dict) and (b.get('locked') is True or (b.get('locked') is not False and any(k in b for k in protected)))]
if not locked: raise SystemExit(0)
if not stage_exists:
    print('BLOCKED BY PRE-COMMIT: locked contract deleted', file=sys.stderr); raise SystemExit(1)
after = load(paths[1])
if not isinstance(after, dict) or any(any((k in b) != (k in after) or (k in b and not eq(b[k], after[k])) for k in protected) or (b.get('locked') is True and after.get('locked') is not True) for b in locked):
    print('BLOCKED BY PRE-COMMIT: locked contract protected keys changed', file=sys.stderr); raise SystemExit(1)
PY
    rc=$?
    rm -f /tmp/expkit-contract-head-$$ /tmp/expkit-contract-staged-$$; rm -rf "$trunk_dir"
    [ "$rc" -eq 0 ] || exit 1
fi
rc=0
git diff --cached --quiet --no-renames -- ':(top)locked' || rc=$?
if [ "$rc" -eq 1 ]; then
    if [ "${COORDINATOR_UNLOCK:-0}" != "1" ]; then
        echo "BLOCKED BY PRE-COMMIT: locked/** is coordinator-owned read-only exam territory." >&2
        exit 1
    fi
elif [ "$rc" -ne 0 ]; then
    echo "BLOCKED BY PRE-COMMIT: git diff check failed (rc=$rc)" >&2
    exit 1
fi
snap=$(mktemp -d) || exit 1
trap 'rm -rf "$snap"' EXIT
git checkout-index -a --prefix="$snap/" || exit 1
PYTHONPATH=__EXPKIT_SRC__ __EXPKIT_PYTHON__ -c '
from expkit.checks import assert_no_silent_defaults, assert_no_bandaid_comments
import sys
from pathlib import Path
root = Path(sys.argv[1])
files = [
    str(path) for path in root.rglob("*.py")
    if not any(part in ("locked", "tests", ".venv") for part in path.relative_to(root).parts)
]
assert_no_silent_defaults(files, {
    "solvent", "smd_solvent", "literature_solvent", "ligand", "temperature",
    "temp_k", "dft_energy", "native_dft_energy", "theory_level",
})
assert_no_bandaid_comments(files)
' "$snap" || exit 1
if [ -d "$snap/locked/tests" ]; then
    (
      unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE GIT_PREFIX PYTEST_ADDOPTS PYTEST_PLUGINS
      cd "$snap" && PYTHONPATH="$snap/src:$snap:__EXPKIT_SRC__" \\
        exec __EXPKIT_PYTHON__ -O -m pytest -q -p no:cacheprovider -c /dev/null \\
        --rootdir "$snap/locked" --confcutdir "$snap/locked" "$snap/locked/tests"
    ) || exit 1
fi
exit 0
"""


def install_hooks(python_executable=None, repo=None):
    python_executable = python_executable or sys.executable
    quoted_python = shlex.quote(str(python_executable))
    quoted_expkit_src = shlex.quote(str(Path(__file__).resolve().parents[1]))
    cwd = str(repo) if repo is not None else None
    hooks_config = subprocess.run(
        ["git", "config", "--get-all", "core.hooksPath"],
        cwd=cwd,
        text=True,
        capture_output=True,
        check=False,
    )
    if hooks_config.stdout.strip():
        raise RuntimeError("core.hooksPath is set and would bypass expkit hooks")
    result = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-path", "hooks"],
        text=True,
        capture_output=True,
        check=False,
        cwd=cwd,
    )
    if result.returncode:
        raise RuntimeError("not a git repository")
    hooks_dir = Path(result.stdout.strip())
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook_path = hooks_dir / "reference-transaction"
    if hook_path.exists() and "# managed-by: expkit" not in hook_path.read_text():
        raise RuntimeError(f"hook already exists and is not managed by expkit: {hook_path}")
    hook_path.write_text(HOOK)
    hook_path.chmod(0o755)
    pre_commit_path = hooks_dir / "pre-commit"
    if pre_commit_path.exists() and "# managed-by: expkit" not in pre_commit_path.read_text():
        raise RuntimeError(f"hook already exists and is not managed by expkit: {pre_commit_path}")
    pre_commit_path.write_text(
        PRE_COMMIT_HOOK.replace("__EXPKIT_PYTHON__", quoted_python).replace(
            "__EXPKIT_SRC__", quoted_expkit_src
        )
    )
    pre_commit_path.chmod(0o755)


def ensure_managed_hooks(repo=None):
    cwd = str(repo) if repo is not None else None
    config = subprocess.run(
        ["git", "config", "--get-all", "core.hooksPath"],
        cwd=cwd,
        text=True,
        capture_output=True,
        check=False,
    )
    if config.stdout.strip():
        return
    path = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-path", "hooks"],
        cwd=cwd,
        text=True,
        capture_output=True,
        check=False,
    )
    if path.returncode:
        raise RuntimeError("not a git repository")
    hooks_dir = Path(path.stdout.strip())
    python = shlex.quote(sys.executable)
    src = shlex.quote(str(Path(__file__).resolve().parents[1]))
    for name, body in (
        ("reference-transaction", HOOK),
        (
            "pre-commit",
            PRE_COMMIT_HOOK.replace("__EXPKIT_PYTHON__", python).replace("__EXPKIT_SRC__", src),
        ),
    ):
        target = hooks_dir / name
        if not target.exists() or "# managed-by: expkit" in target.read_text():
            target.write_text(body)
            target.chmod(0o755)
