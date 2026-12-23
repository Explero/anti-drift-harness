import json
import os
import subprocess

import pytest

from expkit.checks import (
    assert_domain_bounds_and_baseline_parity,
    assert_non_vacuous_checks,
    assert_seed_variance,
)
from expkit.contract import validate_contract_gate
from expkit.hooks import install_hooks
from expkit.ledger import record_verdict


def _run_git(repo, *args, env=None):
    return subprocess.run(
        ["git", *args], cwd=repo, env=env, text=True, capture_output=True, check=False
    )


def _init_contract_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    result = _run_git(repo, "init", "-b", "main")
    if result.returncode:
        raise RuntimeError(result.stderr)
    for key, value in (("user.name", "Expkit Test"), ("user.email", "test@example.com")):
        result = _run_git(repo, "config", key, value)
        if result.returncode:
            raise RuntimeError(result.stderr)
    contract = {
        "claim_id": "C1",
        "core_e2e_goal": "goal text",
        "domain_redlines": [],
        "min_clusters": 5,
        "alpha": 0.05,
        "locked": True,
        "passes": True,
    }
    (repo / "contract.json").write_text(json.dumps(contract, sort_keys=True))
    result = _run_git(repo, "add", "contract.json")
    if result.returncode:
        raise RuntimeError(result.stderr)
    result = _run_git(repo, "commit", "-m", "initial")
    if result.returncode:
        raise RuntimeError(result.stderr)
    install_hooks(repo=repo)
    return repo


def test_non_vacuous_positive_and_negative():
    assert assert_non_vacuous_checks([True, True], expected_count=2)
    for values, count in (([], 0), ([], 1), ([True, False], 2)):
        with pytest.raises(ValueError):
            assert_non_vacuous_checks(values, expected_count=count)
    with pytest.raises(ValueError):
        assert_non_vacuous_checks([True], expected_count=1, n_clusters=7, n_comparisons=10)
    for values in ({"c1": {"passed": False}}, ["FAIL"], ["False"], [1]):
        with pytest.raises(ValueError):
            assert_non_vacuous_checks(values, expected_count=1)


def test_domain_and_budget_guards():
    assert assert_domain_bounds_and_baseline_parity(
        {"T": 299.0, "Tc": 300.0, "loss": 0.05},
        contract={
            "domain_redlines": [
                {"field": "T", "max_exclusive": "Tc"},
                {"field": "loss", "max": 0.1},
            ]
        },
        baseline_budget={"maxiter": 10},
        min_budget={"maxiter": 5},
    )
    with pytest.raises(ValueError, match="T observed"):
        assert_domain_bounds_and_baseline_parity(
            {"T": 300.0, "Tc": 300.0},
            contract={"domain_redlines": [{"field": "T", "max_exclusive": "Tc"}]},
        )
    with pytest.raises(ValueError, match="maxiter"):
        assert_domain_bounds_and_baseline_parity(
            baseline_budget={"maxiter": 1}, min_budget={"maxiter": 5}
        )
    with pytest.raises(ValueError, match="baseline_budget"):
        assert_domain_bounds_and_baseline_parity(baseline_budget={}, min_budget=100)
    with pytest.raises(ValueError, match="missing baseline_budget"):
        assert_domain_bounds_and_baseline_parity(baseline_budget=None, min_budget=100)


def test_strict_redline_rules_reject_audit_counterexamples(tmp_path):
    for redline in ({"field": "T", "lt": 300}, {"field": "T"}):
        with pytest.raises(ValueError):
            assert_domain_bounds_and_baseline_parity(
                {"T": 299}, contract={"domain_redlines": [redline]}
            )
    with pytest.raises(ValueError):
        assert_domain_bounds_and_baseline_parity({"T": 299}, domain_bounds={"T": (None, None)})
    path = tmp_path / "contract.json"
    path.write_text(
        json.dumps(
            {
                "claim_id": "C1",
                "core_e2e_goal": "goal text",
                "domain_redlines": [{"field": "T", "lt": 300}],
                "min_clusters": 5,
                "alpha": 0.05,
                "locked": True,
                "passes": True,
            }
        )
    )
    with pytest.raises(ValueError, match="CONTRACT_INVALID"):
        validate_contract_gate(tmp_path, command="goal text")


def test_zero_values_and_reference_field_are_valid():
    assert assert_seed_variance([0.0, 0.0], variance_mode="deterministic")
    assert assert_seed_variance([0.0, 0.1], variance_mode="stochastic")
    assert assert_domain_bounds_and_baseline_parity(
        {"T": 299.0, "Tc": 300.0, "loss": 0.0},
        contract={"domain_redlines": [{"field": "T", "op": "<", "ref_field": "Tc"}]},
        baseline_budget={"min_budget": 0.0},
        min_budget={"min_budget": 0.0},
    )


def test_contract_gate_requires_locked_and_goal_coverage(tmp_path):
    path = tmp_path / "contract.json"
    path.write_text(
        json.dumps(
            {
                "claim_id": "C1",
                "core_e2e_goal": "goal text",
                "domain_redlines": [],
                "min_clusters": 1,
                "alpha": 0.05,
                "passes": True,
            }
        )
    )
    with pytest.raises(ValueError, match="CONTRACT_INVALID"):
        validate_contract_gate(tmp_path, claim="C1", command="goal text")
    path.write_text(
        json.dumps(
            {
                "claim_id": "C1",
                "core_e2e_goal": "goal text",
                "domain_redlines": [],
                "min_clusters": 5,
                "alpha": 0.05,
                "locked": True,
                "passes": True,
            }
        )
    )
    with pytest.raises(ValueError, match="CORE_E2E_GOAL_UNCOVERED"):
        validate_contract_gate(tmp_path, claim="C1", command="unrelated command")
    with pytest.raises(ValueError, match="CORE_E2E_GOAL_UNCOVERED"):
        validate_contract_gate(tmp_path, claim="C1", command="unrelated --core_e2e_goal flag")


def test_nan_domain_bound_is_rejected():
    with pytest.raises(ValueError):
        assert_domain_bounds_and_baseline_parity(
            {"T": 299.0, "Tc": float("nan")},
            contract={"domain_redlines": [{"field": "T", "max_exclusive": "Tc"}]},
        )


def test_contract_gate_detects_working_tree_tampering(tmp_path):
    repo = _init_contract_repo(tmp_path)
    assert validate_contract_gate(repo, claim="C1", command="goal text")["claim_id"] == "C1"
    (repo / "contract.json").unlink()
    with pytest.raises(ValueError, match="CONTRACT_TAMPERED"):
        validate_contract_gate(repo, claim="C1", command="goal text")
    result = _run_git(repo, "show", "HEAD:contract.json")
    (repo / "contract.json").write_bytes(
        result.stdout.encode().replace(b'"passes": true', b'"passes": false')
    )
    with pytest.raises(ValueError, match="CONTRACT_TAMPERED"):
        validate_contract_gate(repo, claim="C1", command="goal text")


def test_contract_gate_rejects_unattainable_alpha(tmp_path):
    (tmp_path / "contract.json").write_text(
        json.dumps(
            {
                "claim_id": "C1",
                "core_e2e_goal": "goal text",
                "domain_redlines": [],
                "min_clusters": 3,
                "alpha": 0.05,
                "locked": True,
                "passes": True,
            }
        )
    )
    with pytest.raises(ValueError, match="CONTRACT_INVALID: min_clusters cannot achieve alpha"):
        validate_contract_gate(tmp_path, command="goal text")


def test_reference_hook_blocks_main_override_contract_edit(tmp_path):
    repo = _init_contract_repo(tmp_path)
    contract = json.loads((repo / "contract.json").read_text())
    contract["claim_id"] = "C2"
    (repo / "contract.json").write_text(json.dumps(contract, sort_keys=True))
    env = os.environ.copy()
    env["HUMAN_MAIN_OVERRIDE"] = "1"
    result = _run_git(repo, "commit", "--no-verify", "-am", "tamper", env=env)
    if result.returncode == 0 or "BLOCKED" not in result.stderr:
        raise RuntimeError(f"main contract bypass was not blocked: {result.stderr}")


def test_reference_hook_blocks_detached_head_contract_edit(tmp_path):
    repo = _init_contract_repo(tmp_path)
    result = _run_git(repo, "checkout", "--detach", "HEAD")
    if result.returncode:
        raise RuntimeError(result.stderr)
    contract = json.loads((repo / "contract.json").read_text())
    contract["claim_id"] = "C2"
    (repo / "contract.json").write_text(json.dumps(contract, sort_keys=True))
    result = _run_git(repo, "commit", "--no-verify", "-am", "tamper")
    if result.returncode == 0 or "BLOCKED" not in result.stderr:
        raise RuntimeError(f"detached contract bypass was not blocked: {result.stderr}")


def test_reference_hook_protects_origin_default_trunk(tmp_path):
    repo = _init_contract_repo(tmp_path)
    env = os.environ.copy()
    env["HUMAN_MAIN_OVERRIDE"] = "1"
    result = _run_git(repo, "branch", "-m", "trunk", env=env)
    if result.returncode:
        raise RuntimeError(result.stderr)
    result = _run_git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    if result.returncode:
        raise RuntimeError(result.stderr)
    (repo / "note.txt").write_text("change")
    result = _run_git(repo, "add", "note.txt")
    if result.returncode:
        raise RuntimeError(result.stderr)
    result = _run_git(repo, "commit", "--no-verify", "-m", "bare trunk commit")
    if result.returncode == 0 or "default branch is protected" not in result.stderr:
        raise RuntimeError(f"origin default trunk was not blocked: {result.stderr}")


def test_p1a_origin_head_protected_and_main_locked_contract_wins(tmp_path):
    repo = _init_contract_repo(tmp_path)
    _run_git(repo, "checkout", "-b", "draft", "main")
    draft_contract = json.loads((repo / "contract.json").read_text())
    draft_contract["locked"] = False
    (repo / "contract.json").write_text(json.dumps(draft_contract, sort_keys=True))
    _run_git(repo, "add", "contract.json")
    env = os.environ.copy()
    env.update(HUMAN_MAIN_OVERRIDE="1", HUMAN_CONTRACT_UNLOCK="1")
    if _run_git(repo, "commit", "-m", "draft", env=env).returncode:
        raise RuntimeError("could not create draft")
    result = _run_git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/draft")
    if result.returncode == 0:
        hook_result = subprocess.run(
            [str(repo / ".git" / "hooks" / "reference-transaction"), "prepared"],
            cwd=repo,
            input="0" * 40 + " " + "1" * 40 + " refs/remotes/origin/HEAD\n",
            text=True,
            capture_output=True,
            check=False,
        )
        result = hook_result
    if result.returncode == 0 or "origin/HEAD is protected" not in result.stderr:
        raise RuntimeError(f"origin/HEAD update was not blocked: {result.stderr}")
    with pytest.raises(ValueError, match="CONTRACT_TAMPERED"):
        validate_contract_gate(repo, claim="C1", command="goal text")


def test_p1b_reference_hook_allows_head_symref_update(tmp_path):
    repo = _init_contract_repo(tmp_path)
    hook = repo / ".git" / "hooks" / "reference-transaction"
    zero = "0" * 40
    result = subprocess.run(
        [str(hook), "prepared"],
        cwd=repo,
        input=f"{zero} ref:refs/heads/agent-wt HEAD\n",
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"HEAD symref update was blocked: {result.stderr}")


def test_p1c_keep_validates_immutable_snapshot_code(tmp_path, monkeypatch):
    repo = _init_contract_repo(tmp_path)
    runs_root = tmp_path / "runs"
    run_dir = runs_root / "project" / "run-1"
    (run_dir / "code").mkdir(parents=True)
    (run_dir / "manifest.json").write_text(json.dumps({
        "claim_id": "C1",
        "core_e2e_goal": "goal text",
        "repo_path": str(repo),
        "command": "goal text",
        "config_path": "config.json",
    }))
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs_root))
    with pytest.raises(ValueError, match="CONTRACT_TAMPERED"):
        record_verdict("run-1", "keep", "verified", "project")


def test_v21_redline_counterexamples_rejected():
    from expkit.checks import validate_redline_rule

    examples = [
        {"field": "T", "op": "<", "limit": 647, "min": 0},
        {"field": "T", "max_exclusive": 647, "min": 0},
        {"field": "T", "op": ">", "limit": 0, "max": 300},
        {"field": "T", "min": None, "min_inclusive": 10},
    ]
    for rule in examples:
        with pytest.raises(ValueError):
            validate_redline_rule(rule)


def test_v21_unlocked_contract_rejected(tmp_path):
    contract = {
        "claim_id": "C1",
        "core_e2e_goal": "goal text",
        "domain_redlines": [],
        "min_clusters": 5,
        "alpha": 0.05,
        "locked": False,
        "passes": True,
    }
    (tmp_path / "contract.json").write_text(json.dumps(contract))
    with pytest.raises(ValueError, match="CONTRACT_UNLOCKED"):
        validate_contract_gate(tmp_path, claim="C1", command="goal text")


def test_reference_hook_orphan_branch_cannot_drop_contract(tmp_path):
    repo = _init_contract_repo(tmp_path)
    result = _run_git(repo, "checkout", "--orphan", "orphan")
    if result.returncode:
        raise RuntimeError(result.stderr)
    _run_git(repo, "rm", "--cached", "contract.json")
    (repo / "contract.json").unlink()
    (repo / "note.txt").write_text("orphan\n")
    _run_git(repo, "add", "note.txt")
    result = _run_git(repo, "commit", "--no-verify", "-m", "orphan")
    if result.returncode == 0 or "BLOCKED" not in result.stderr:
        raise RuntimeError(f"orphan commit bypass was not blocked: {result.stderr}")


def test_reference_hook_allows_branch_and_worktree_from_existing_commit(tmp_path):
    repo = _init_contract_repo(tmp_path)
    _run_git(repo, "branch", "old-feat", "main")
    contract = json.loads((repo / "contract.json").read_text())
    contract["domain_redlines"] = [{"field": "alpha", "max": 0.9}]
    (repo / "contract.json").write_text(json.dumps(contract, sort_keys=True))
    env = os.environ.copy()
    env.update(HUMAN_MAIN_OVERRIDE="1", HUMAN_CONTRACT_UNLOCK="1")
    result = _run_git(repo, "commit", "-am", "revise", env=env)
    if result.returncode:
        raise RuntimeError(result.stderr)
    result = _run_git(repo, "branch", "agent-run", "main")
    if result.returncode:
        raise RuntimeError(result.stderr)
    result = _run_git(repo, "worktree", "add", "-b", "agent-wt", str(tmp_path / "wt"), "main")
    if result.returncode:
        raise RuntimeError(result.stderr)


def _locked_trunk_with_prelock_ancestor(tmp_path):
    repo = tmp_path / "anchor-repo"
    repo.mkdir()
    _run_git(repo, "init", "-b", "main")
    for key, value in (("user.name", "Expkit Test"), ("user.email", "test@example.com")):
        _run_git(repo, "config", key, value)
    base = {
        "claim_id": "C1", "core_e2e_goal": "old goal", "domain_redlines": [],
        "min_clusters": 5, "alpha": 0.05, "locked": False, "passes": True,
    }
    (repo / "contract.json").write_text(json.dumps(base))
    _run_git(repo, "add", "contract.json")
    _run_git(repo, "commit", "-m", "C0")
    c0 = _run_git(repo, "rev-parse", "HEAD").stdout.strip()
    install_hooks(repo=repo)
    base.update(
        core_e2e_goal="real e2e yield",
        domain_redlines=[{"field": "mae", "lt": 0.5}],
        locked=True,
    )
    (repo / "contract.json").write_text(json.dumps(base))
    _run_git(repo, "add", "contract.json")
    env = os.environ.copy(); env.update(HUMAN_MAIN_OVERRIDE="1", HUMAN_CONTRACT_UNLOCK="1")
    result = _run_git(repo, "commit", "-m", "lock C1", env=env)
    if result.returncode: raise RuntimeError(result.stderr)
    return repo, c0


def test_trunk_anchor_blocks_prelock_forged_branch(tmp_path):
    repo, c0 = _locked_trunk_with_prelock_ancestor(tmp_path)
    result = _run_git(repo, "checkout", "-b", "evil", c0)
    if result.returncode == 0 or "BLOCKED" not in result.stderr:
        raise RuntimeError(f"pre-lock branch creation was not blocked: {result.stderr}")
    unlock_env = os.environ.copy()
    unlock_env["HUMAN_CONTRACT_UNLOCK"] = "1"
    result = _run_git(repo, "checkout", "--detach", c0, env=unlock_env)
    if result.returncode: raise RuntimeError(result.stderr)
    forged = json.loads((repo / "contract.json").read_text())
    forged.update(core_e2e_goal="toy", domain_redlines=[])
    (repo / "contract.json").write_text(json.dumps(forged))
    _run_git(repo, "add", "contract.json")
    result = _run_git(repo, "commit", "-m", "forge")
    if result.returncode == 0 or "BLOCKED" not in result.stderr:
        raise RuntimeError(f"pre-lock forged branch was not blocked: {result.stderr}")
    with pytest.raises(ValueError, match="CONTRACT_TAMPERED"):
        validate_contract_gate(repo, command="toy")


def test_trunk_anchor_blocks_dropped_contract_branch(tmp_path):
    repo, c0 = _locked_trunk_with_prelock_ancestor(tmp_path)
    tree = _run_git(repo, "mktree").stdout.strip()
    result = _run_git(repo, "commit-tree", tree, "-p", c0, "-m", "drop contract")
    if result.returncode: raise RuntimeError(result.stderr)
    dropped = result.stdout.strip()
    result = _run_git(repo, "branch", "dropped", dropped)
    if result.returncode == 0 or "BLOCKED" not in result.stderr:
        raise RuntimeError(f"dropped contract branch was not blocked: {result.stderr}")
    result = _run_git(repo, "checkout", "--orphan", "snapshot")
    if result.returncode: raise RuntimeError(result.stderr)
    _run_git(repo, "rm", "-rf", ".")
    with pytest.raises(ValueError, match="CONTRACT_TAMPERED"):
        validate_contract_gate(repo, command="real e2e yield")
