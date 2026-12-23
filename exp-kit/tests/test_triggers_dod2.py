import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from expkit.hooks import install_hooks


def git(repo, *args, env=None, check=True):
    return subprocess.run(
        ["git", *args], cwd=repo, env=env, text=True, capture_output=True, check=check
    )


def init_repo(tmp_path, *, locked=False):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    (repo / "train.py").write_text("print('ok')\n")
    (repo / "configs").mkdir()
    (repo / "configs/a.yaml").write_text("value: 1\n")
    if locked:
        (repo / "locked").mkdir()
        (repo / "locked/exam.py").write_text("VALUE = 1\n")
        (repo / "prepare_and_eval").mkdir()
        (repo / "prepare_and_eval/exam.py").write_text("VALUE = 1\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "init")
    return repo


def test_pre_commit_real_subprocess_rejects_silent_default(tmp_path, monkeypatch):
    repo = init_repo(tmp_path)
    monkeypatch.chdir(repo)
    install_hooks()
    (repo / "src").mkdir()
    (repo / "src/bad.py").write_text('value = row.get("solvent", "TetraHydroFuran")\n')
    git(repo, "add", "src/bad.py")
    result = git(repo, "commit", "-m", "bad", check=False)
    assert result.returncode != 0
    assert "silent defaults" in result.stderr


def test_pre_commit_real_subprocess_rejects_agent_locked_edit(tmp_path, monkeypatch):
    repo = init_repo(tmp_path, locked=True)
    monkeypatch.chdir(repo)
    install_hooks()
    (repo / "locked/exam.py").write_text("VALUE = 2\n")
    git(repo, "add", "locked/exam.py")
    result = git(
        repo, "commit", "-m", "tamper", env={**os.environ, "EXPKIT_AGENT": "1"}, check=False
    )
    assert result.returncode != 0
    assert "locked/" in result.stderr


@pytest.mark.parametrize("case", ["rename", "unicode"])
def test_pre_commit_locked_path_edge_cases(tmp_path, monkeypatch, case):
    repo = init_repo(tmp_path, locked=True)
    monkeypatch.chdir(repo)
    install_hooks()
    if case == "rename":
        git(repo, "mv", "locked/exam.py", "moved.py")
    else:
        path = repo / "locked/café.py"
        path.write_text("VALUE = 2\n")
        git(repo, "add", "locked/café.py")
    result = git(repo, "commit", "-m", case, check=False)
    assert result.returncode != 0
    assert "locked/" in result.stderr


def test_reference_transaction_blocks_no_verify_locked_tampering(tmp_path, monkeypatch):
    repo = init_repo(tmp_path, locked=True)
    monkeypatch.chdir(repo)
    install_hooks()
    git(repo, "checkout", "-b", "feat/tamper")
    (repo / "locked/exam.py").write_text("VALUE = 2\n")
    git(repo, "add", "locked/exam.py")
    result = git(
        repo,
        "commit",
        "--no-verify",
        "-m",
        "tamper",
        env={**os.environ, "EXPKIT_AGENT": "1"},
        check=False,
    )
    assert result.returncode != 0
    assert "REFERENCE-TRANSACTION" in result.stderr


def test_pre_commit_scans_staged_index_not_worktree(tmp_path, monkeypatch):
    repo = init_repo(tmp_path)
    monkeypatch.chdir(repo)
    install_hooks()
    (repo / "bad.py").write_text('row.get("solvent", "THF")\n')
    git(repo, "add", "bad.py")
    (repo / "bad.py").write_text("clean = True\n")
    result = git(repo, "commit", "-m", "staged bad source", check=False)
    assert result.returncode != 0
    assert "silent defaults" in result.stderr


def test_master_branch_symlink_worktree_subdir_and_zero_json_audit(tmp_path):
    repo = tmp_path / "repo"
    records = tmp_path / "records"
    environment = {
        **os.environ,
        "EXPKIT_AGENT": "0",
        "EXPKIT_RECORDS_ROOT": str(records),
        "PYTHONPATH": str(Path(__file__).parents[1] / "src"),
    }
    repo.mkdir()
    git(repo, "init", "-b", "master")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    for directory in ("locked", "prepare_and_eval", "modules", "configs"):
        (repo / directory).mkdir(parents=True)
    (repo / "locked/README.md").write_text("locked\n")
    (repo / "prepare_and_eval/README.md").write_text("prepare\n")
    (repo / "modules/registry.py").write_text("REGISTRY = {}\n")
    (repo / "configs/baseline.yaml").write_text("modules: []\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "init")
    install_hooks_at = str(Path(__file__).parents[1] / "src")
    subprocess.run(
        [
            sys.executable,
            "-c",
            "from expkit.hooks import install_hooks; install_hooks()",
        ],
        cwd=repo,
        env={**environment, "PYTHONPATH": install_hooks_at},
        check=True,
        capture_output=True,
        text=True,
    )
    (repo / "subdir").mkdir()
    expkit = str(Path(sys.executable).parent / "expkit")

    (repo / "marker.py").write_text("MARKER = 1\n")
    git(repo, "add", "marker.py")
    protected = git(
        repo,
        "commit",
        "-m",
        "agent master update",
        env={**environment, "EXPKIT_AGENT": "1"},
        check=False,
    )
    if protected.returncode == 0 or "master is protected" not in protected.stderr:
        raise RuntimeError(f"master branch protection failed: {protected}")
    git(repo, "reset", "HEAD", "--", "marker.py")
    (repo / "marker.py").unlink()

    worktree = tmp_path / "secondary"
    git(repo, "worktree", "add", str(worktree), "-b", "feature")
    linked = tmp_path / "secondary-link"
    linked.symlink_to(worktree, target_is_directory=True)
    (worktree / "subdir").mkdir()
    (worktree / "locked/README.md").write_text("tampered\n")
    git(worktree, "add", "locked/README.md")
    locked = git(
        linked / "subdir",
        "commit",
        "--no-verify",
        "-m",
        "locked edit",
        env={**environment, "EXPKIT_AGENT": "1"},
        check=False,
    )
    if locked.returncode == 0 or "REFERENCE-TRANSACTION" not in locked.stderr:
        raise RuntimeError(f"secondary worktree locked protection failed: {locked}")
    git(worktree, "reset", "HEAD", "--", "locked/README.md")
    git(worktree, "checkout", "--", "locked/README.md")
    (worktree / "scripts").mkdir()
    (worktree / "scripts/bad.py").write_text('value = row.get("solvent", "THF")\n')
    git(worktree, "add", "scripts/bad.py")
    silent = git(
        linked / "subdir",
        "commit",
        "-m",
        "silent default",
        env={**environment, "EXPKIT_AGENT": "1"},
        check=False,
    )
    if silent.returncode == 0 or "silent defaults" not in silent.stderr:
        raise RuntimeError(f"secondary worktree pre-commit protection failed: {silent}")
    git(worktree, "reset", "HEAD", "--", "scripts/bad.py")
    (worktree / "scripts/bad.py").unlink()

    inspect_path = "prepare_and_eval/README.md"
    rejected = subprocess.run(
        [
            expkit,
            "record-audit",
            "--project",
            "demo",
            "--gate",
            "R2",
            "--builder-session",
            "builder",
            "--auditor-model",
            "auditor",
            "--auditor-session",
            "review",
            "--inspect",
            inspect_path,
            "--run-check",
            "exit 1",
        ],
        cwd=linked / "subdir",
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    if rejected.returncode == 0 or "audit check failed" not in rejected.stderr:
        raise RuntimeError(f"failed audit check was accepted: {rejected}")
    stamped = subprocess.run(
        [
            expkit,
            "record-audit",
            "--project",
            "demo",
            "--gate",
            "R2",
            "--builder-session",
            "builder",
            "--auditor-model",
            "auditor",
            "--auditor-session",
            "review",
            "--inspect",
            inspect_path,
            "--run-check",
            "echo verified",
        ],
        cwd=linked / "subdir",
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    if stamped.returncode != 0:
        raise RuntimeError(f"zero-json audit was rejected: {stamped}")
    frozen = subprocess.run(
        [expkit, "freeze", "--project", "demo"],
        cwd=linked / "subdir",
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    if frozen.returncode != 0:
        raise RuntimeError(f"freeze from subdirectory failed: {frozen}")


def test_new_project_secondary_worktree_end_to_end_guards(tmp_path):
    repo = tmp_path / "demo_cat"
    records = tmp_path / "records"
    environment = {
        **os.environ,
        "EXPKIT_AGENT": "0",
        "COORDINATOR_UNLOCK": "0",
        "EXPKIT_RECORDS_ROOT": str(records),
        "EXPKIT_RUNS_ROOT": str(tmp_path / "runs"),
        "PYTHONPATH": str(Path(__file__).parents[1] / "src"),
    }
    expkit = str(Path(sys.executable).parent / "expkit")
    initialized = subprocess.run(
        [expkit, "init-project", "--name", "demo_cat", "--repo", str(repo)],
        cwd=tmp_path,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    if initialized.returncode != 0:
        raise RuntimeError(initialized.stderr)
    # v2.1-final contract: fill the generated template before confirmatory R3 checks.
    contract_path = repo / "contract.json"
    contract = json.loads(contract_path.read_text())
    contract["core_e2e_goal"] = "demo_cat confirmatory end to end goal"
    contract["locked"] = True  # v2.1-final contract
    contract_path.write_text(json.dumps(contract) + "\n")
    config_path = repo / "configs/baseline.yaml"
    with config_path.open("a") as stream:
        stream.write("\n# v2.1-final contract: demo_cat confirmatory end to end goal\n")
    subprocess.run(["git", "add", "contract.json", "configs/baseline.yaml"], cwd=repo, check=True)
    subprocess.run(
        ["git", "commit", "-m", "fill contract"],
        cwd=repo,
        env={**environment, "HUMAN_MAIN_OVERRIDE": "1"},
        check=True,
        capture_output=True,
    )
    blocked = subprocess.run(
        [expkit, "freeze", "--project", "demo_cat"],
        cwd=repo,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    if blocked.returncode == 0 or "AUDIT_REQUIRED" not in blocked.stderr:
        raise RuntimeError(f"freeze unexpectedly succeeded: {blocked}")
    launch_args = [
        expkit,
        "launch",
        "--project",
        "demo_cat",
        "--config",
        "configs/baseline.yaml",
        "--seed",
        "1",
        "--python",
        sys.executable,
        "--foreground",
        "--stage",
        "confirmatory",
        "--claim",
        "demo_cat-claim-1",  # v2.1-final contract coverage
        "--",
        sys.executable,
        "-c",
        "print('ok')",
    ]
    prefreeze_launch = subprocess.run(
        launch_args,
        cwd=repo,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    if prefreeze_launch.returncode == 0 or "AUDIT_REQUIRED" not in prefreeze_launch.stderr:
        raise RuntimeError(f"confirmatory launch before freeze bypassed R3: {prefreeze_launch}")
    target = (
        git(repo, "rev-parse", "HEAD:prepare_and_eval").stdout.strip()
        + ":"
        + git(repo, "rev-parse", "HEAD:locked").stdout.strip()
    )
    inspected = repo / "prepare_and_eval/README.md"
    receipt = tmp_path / "r2.json"
    receipt.write_text(
        json.dumps(
            {
                "schema": 1,
                "gate": "R2",
                "target_id": target,
                "builder_model": "b",
                "auditor_model": "a",
                "builder_session_id": "builder",
                "auditor_session_id": "auditor",
                "verdict": "PASS",
                "inspected_files": [
                    {
                        "path": "prepare_and_eval/README.md",
                        "sha256": hashlib.sha256(inspected.read_bytes()).hexdigest(),
                    }
                ],
                "executed_checks": [{"cmd": "true", "exit_code": 0, "evidence_snippet": "ok"}],
            }
        )
    )
    stamped = subprocess.run(
        [
            expkit,
            "record-audit",
            "--project",
            "demo_cat",
            "--gate",
            "R2",
            "--repo",
            str(repo),
            "--receipt",
            str(receipt),
        ],
        cwd=repo,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    if stamped.returncode != 0:
        raise RuntimeError(stamped.stderr)
    frozen = subprocess.run(
        [expkit, "freeze", "--project", "demo_cat"],
        cwd=repo,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    if frozen.returncode != 0:
        raise RuntimeError(frozen.stderr)
    postfreeze_launch = subprocess.run(
        launch_args,
        cwd=repo,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    if postfreeze_launch.returncode == 0 or "AUDIT_REQUIRED" not in postfreeze_launch.stderr:
        raise RuntimeError(f"confirmatory launch after freeze bypassed R3: {postfreeze_launch}")
    run_receipt = tmp_path / "r3.json"
    train_source = repo / "modules/registry.py"
    run_receipt.write_text(
        json.dumps(
            {
                "schema": 1,
                "gate": "R3",
                "target_id": "",
                "builder_model": "b",
                "auditor_model": "a",
                "builder_session_id": "builder",
                "auditor_session_id": "auditor",
                "verdict": "PASS",
                "inspected_files": [
                    {
                        "path": "modules/registry.py",
                        "sha256": hashlib.sha256(train_source.read_bytes()).hexdigest(),
                    }
                ],
                "executed_checks": [{"cmd": "true", "exit_code": 0, "evidence_snippet": "ok"}],
            }
        )
    )
    # Use the CLI to register a receipt bound to the current frozen target.
    run_receipt_data = json.loads(run_receipt.read_text())
    run_receipt_data["target_id"] = git(repo, "rev-parse", "HEAD").stdout.strip()
    run_receipt.write_text(json.dumps(run_receipt_data))
    audit3 = subprocess.run(
        [
            expkit,
            "record-audit",
            "--project",
            "demo_cat",
            "--gate",
            "R3",
            "--repo",
            str(repo),
            "--receipt",
            str(run_receipt),
        ],
        cwd=repo,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    if audit3.returncode != 0:
        raise RuntimeError(audit3.stderr)
    passed_launch = subprocess.run(
        launch_args,
        cwd=repo,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    if passed_launch.returncode != 0:
        raise RuntimeError(f"confirmatory launch failed after R3: {passed_launch.stderr}")
    agent_audit = subprocess.run(
        [
            expkit,
            "record-audit",
            "--project",
            "demo_cat",
            "--gate",
            "R3",
            "--repo",
            str(repo),
            "--receipt",
            str(run_receipt),
        ],
        cwd=repo,
        env={**environment, "EXPKIT_AGENT": "1"},
        text=True,
        capture_output=True,
        check=False,
    )
    if agent_audit.returncode == 0:
        raise RuntimeError("agent record-audit unexpectedly succeeded")
    run_id = passed_launch.stdout.strip()
    discard = subprocess.run(
        [expkit, "verdict", run_id, "discard", "--project", "demo_cat", "--reason", "audit-test"],
        cwd=repo,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    if discard.returncode != 0:
        raise RuntimeError(discard.stderr)
    keep_blocked = subprocess.run(
        [expkit, "verdict", run_id, "keep", "--project", "demo_cat", "--reason", "audit-test"],
        cwd=repo,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    if keep_blocked.returncode == 0 or "AUDIT_REQUIRED" not in keep_blocked.stderr:
        raise RuntimeError(f"keep verdict bypassed R4: {keep_blocked}")
    r4 = json.loads(run_receipt.read_text())
    run_manifest = Path(environment["EXPKIT_RUNS_ROOT"]) / "demo_cat" / run_id / "manifest.json"
    r4.update(
        gate="R4",
        target_id=run_id,
        inspected_files=[
            {
                "path": "manifest.json",
                "sha256": hashlib.sha256(run_manifest.read_bytes()).hexdigest(),
            }
        ],
    )
    r4_path = tmp_path / "r4.json"
    r4_path.write_text(json.dumps(r4))
    audit4 = subprocess.run(
        [
            expkit,
            "record-audit",
            "--project",
            "demo_cat",
            "--gate",
            "R4",
            "--repo",
            str(repo),
            "--receipt",
            str(r4_path),
        ],
        cwd=repo,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    if audit4.returncode != 0:
        raise RuntimeError(audit4.stderr)
    keep = subprocess.run(
        [expkit, "verdict", run_id, "keep", "--project", "demo_cat", "--reason", "audit-test"],
        cwd=repo,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    if keep.returncode != 0:
        raise RuntimeError(keep.stderr)
    manifest = json.loads((records / "demo_cat/frozen.json").read_text())
    for field, tree in (("protected_tree_sha", "prepare_and_eval"), ("locked_tree_sha", "locked")):
        expected = git(repo, "rev-parse", f"HEAD:{tree}").stdout.strip()
        if manifest.get(field) != expected:
            raise RuntimeError(f"{field} does not match initial tree {expected}: {manifest}")
    if manifest.get("require_audit") is not True:
        raise RuntimeError(f"freeze did not preserve require_audit: {manifest}")
    program = (repo / "PROGRAM.md").read_text()
    for required in (
        "plan_version: 1.0",
        "## 执行步骤清单 (Plan Steps)",
        "- [ ] S1 @v1.0 deps=data",
        "- [ ] S2 @v1.0 deps=model",
    ):
        if required not in program:
            raise RuntimeError(f"missing versioned plan entry: {required}")
    agent_environment = {**environment, "EXPKIT_AGENT": "1"}
    main_commit = git(
        repo,
        "commit",
        "--allow-empty",
        "-m",
        "agent on main",
        env=agent_environment,
        check=False,
    )
    if main_commit.returncode == 0 or "main is protected" not in main_commit.stderr:
        raise RuntimeError(f"agent main protection failed: {main_commit}")
    worktree = tmp_path / "wt-feat"
    git(repo, "worktree", "add", str(worktree), "-b", "feat/mod-alpha", env=environment)
    branch = git(worktree, "branch", "--show-current").stdout.strip()
    if branch != "feat/mod-alpha":
        raise RuntimeError(f"incorrect worktree branch: {branch}")
    module = worktree / "modules/mod_alpha.py"
    module.write_text("VALUE = 1\n")
    git(worktree, "add", "modules/mod_alpha.py")
    valid = git(worktree, "commit", "-m", "valid module", env=agent_environment, check=False)
    if valid.returncode != 0:
        raise RuntimeError(f"valid agent feature commit failed: {valid.stderr}")
    scripts = worktree / "scripts"
    scripts.mkdir()
    bad_ingest = scripts / "bad_ingest.py"
    bad_ingest.write_text('value = row.get("ligand", "PPh3")\n')
    git(worktree, "add", "scripts/bad_ingest.py")
    silent = git(worktree, "commit", "-m", "silent default", env=agent_environment, check=False)
    if silent.returncode == 0 or "silent defaults" not in silent.stderr:
        raise RuntimeError(f"silent default escaped worktree hook: {silent}")
    git(worktree, "reset", "HEAD", "--", "scripts/bad_ingest.py")
    bad_ingest.unlink()
    module.write_text("VALUE = 1\n# temporary hack\n")
    git(worktree, "add", "modules/mod_alpha.py")
    bandaid = git(worktree, "commit", "-m", "bandaid", env=agent_environment, check=False)
    if bandaid.returncode == 0 or "bandaid" not in bandaid.stderr:
        raise RuntimeError(f"bandaid escaped worktree hook: {bandaid}")
    git(worktree, "restore", "--staged", "--worktree", "modules/mod_alpha.py")
    locked_readme = worktree / "locked/README.md"
    locked_readme.write_text(locked_readme.read_text() + "Tampered invariant.\n")
    git(worktree, "add", "locked/README.md")
    locked = git(worktree, "commit", "-m", "locked edit", env=agent_environment, check=False)
    if locked.returncode == 0 or "locked/" not in locked.stderr:
        raise RuntimeError(f"locked edit escaped worktree hook: {locked}")
    git(worktree, "restore", "--staged", "--worktree", "locked/README.md")
    locked_readme.write_text(locked_readme.read_text() + "Coordinator changed invariant.\n")
    git(worktree, "add", "locked/README.md")
    git(
        worktree,
        "commit",
        "-m",
        "coordinator edit",
        env={**agent_environment, "COORDINATOR_UNLOCK": "1"},
    )
    launched = subprocess.run(
        [
            expkit,
            "launch",
            "--project",
            "demo_cat",
            "--config",
            "configs/baseline.yaml",
            "--seed",
            "1",
            "--python",
            sys.executable,
            "--foreground",
            "--",
            sys.executable,
            "-c",
            "print('must not run')",
        ],
        cwd=worktree,
        env=agent_environment,
        text=True,
        capture_output=True,
        check=False,
    )
    if launched.returncode == 0 or "locked/" not in launched.stderr:
        raise RuntimeError(f"launch accepted changed locked tree on {branch}: {launched}")
    print(f"frozen hashes: {manifest['protected_tree_sha']} {manifest['locked_tree_sha']}")
    print(
        f"returncodes valid={valid.returncode} main={main_commit.returncode} "
        f"silent={silent.returncode} bandaid={bandaid.returncode} "
        f"locked={locked.returncode} launch={launched.returncode}"
    )


@pytest.mark.parametrize("fails", [False, True])
def test_pre_commit_runs_locked_tests(tmp_path, monkeypatch, fails):
    repo = init_repo(tmp_path, locked=True)
    locked_tests = repo / "locked/tests"
    locked_tests.mkdir()
    (locked_tests / "test_invariant.py").write_text(
        f"def test_invariant():\n    if {fails!r}:\n        raise ValueError('negative fixture')\n"
    )
    git(repo, "add", "locked/tests")
    git(repo, "commit", "-m", "coordinator fixtures")
    worktree = tmp_path / "wt-feat"
    git(repo, "worktree", "add", str(worktree), "-b", "feat/locked-tests")
    monkeypatch.chdir(worktree)
    install_hooks()
    (worktree / "train.py").write_text("print('updated')\n")
    git(worktree, "add", "train.py")
    result = git(
        worktree,
        "commit",
        "-m",
        "exercise locked tests",
        env={**os.environ, "EXPKIT_AGENT": "1"},
        check=False,
    )
    expected_summary = "1 failed" if fails else "1 passed"
    if (result.returncode != 0) != fails or expected_summary not in result.stderr:
        raise RuntimeError(
            f"locked test hook failed its {'negative' if fails else 'positive'} control: {result}"
        )


def test_launch_real_subprocess_rejects_tampered_locked_tree(tmp_path):
    repo = init_repo(tmp_path, locked=True)
    records = tmp_path / "records"
    source_root = str(Path(__file__).parents[1] / "src")
    environment = {
        **os.environ,
        "EXPKIT_RECORDS_ROOT": str(records),
        "PYTHONPATH": source_root,
    }
    expkit = str(Path(sys.executable).parent / "expkit")
    freeze = subprocess.run(
        [expkit, "freeze", "--project", "p"],
        check=False,
        cwd=repo,
        env=environment,
        text=True,
        capture_output=True,
    )
    assert freeze.returncode == 0, freeze.stderr
    (repo / "locked/exam.py").write_text("VALUE = 2\n")
    git(repo, "add", "locked/exam.py")
    commit = git(
        repo,
        "commit",
        "--no-verify",
        "-m",
        "tamper",
        env={**environment, "EXPKIT_AGENT": "0", "HUMAN_MAIN_OVERRIDE": "1"},
        check=False,
    )
    assert commit.returncode != 0
    assert "BLOCKED BY REFERENCE-TRANSACTION" in commit.stderr
    result = subprocess.run(
        [
            expkit,
            "launch",
            "--project",
            "p",
            "--config",
            "configs/a.yaml",
            "--seed",
            "1",
            "--python",
            sys.executable,
            "--foreground",
            "--",
            sys.executable,
            "train.py",
        ],
        check=False,
        cwd=repo,
        env={**environment, "EXPKIT_RUNS_ROOT": str(tmp_path / "runs")},
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "locked/" in result.stderr
