import os
import subprocess

import pytest
from test_launch import make_repo

from expkit.hooks import install_hooks


def git(repo, *args, env=None, check=True):
    return subprocess.run(
        ["git", *args], cwd=repo, env=env, text=True, capture_output=True, check=check
    )


def install(repo):
    install_hooks()
    return repo / ".git/hooks/reference-transaction"


def agent_env():
    return {**os.environ, "EXPKIT_AGENT": "1"}


def test_agent_commit_on_main_is_rejected(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    install(repo)
    (repo / "train.py").write_text("changed\n")
    git(repo, "add", "train.py")
    result = git(repo, "commit", "-m", "agent", env=agent_env(), check=False)
    assert result.returncode != 0
    assert "main is protected" in result.stderr


def test_agent_fast_forward_to_main_is_rejected(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    install(repo)
    git(repo, "switch", "-c", "feature")
    (repo / "new").write_text("x")
    git(repo, "add", "new")
    git(repo, "commit", "-m", "feature")
    git(repo, "switch", "main")
    result = git(repo, "merge", "--ff-only", "feature", env=agent_env(), check=False)
    assert result.returncode != 0
    assert "main is protected" in result.stderr


@pytest.mark.parametrize("operation", ["branch", "update-ref"])
def test_agent_ref_updates_to_main_are_rejected(tmp_path, monkeypatch, operation):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    install(repo)
    sha = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "switch", "-c", "feature")
    (repo / "new").write_text("x")
    git(repo, "add", "new")
    git(repo, "commit", "-m", "feature")
    args = (
        ("branch", "-f", "main", sha)
        if operation == "branch"
        else ("update-ref", "refs/heads/main", sha)
    )
    result = git(repo, *args, env=agent_env(), check=False)
    assert result.returncode != 0
    assert "main is protected" in result.stderr


def test_agent_commit_on_feature_succeeds(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    install(repo)
    git(repo, "switch", "-c", "feature")
    (repo / "new").write_text("x")
    git(repo, "add", "new")
    git(repo, "commit", "-m", "feature", env=agent_env())


def test_agent_commit_in_feature_worktree_succeeds(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    install(repo)
    git(repo, "branch", "feature")
    worktree = tmp_path / "feature-worktree"
    git(repo, "worktree", "add", str(worktree), "feature")
    (worktree / "new").write_text("x")
    git(worktree, "add", "new")
    git(worktree, "commit", "-m", "feature", env=agent_env())


def test_main_commit_without_agent_succeeds(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    install(repo)
    (repo / "train.py").write_text("changed\n")
    git(repo, "add", "train.py")
    # v2.1-final contract: human main commits require an explicit override.
    monkeypatch.setenv("HUMAN_MAIN_OVERRIDE", "1")
    git(repo, "commit", "-m", "human")


def test_install_refuses_to_overwrite_existing_hook(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    hook = repo / ".git/hooks/reference-transaction"
    hook.write_text("#!/bin/sh\necho custom\n")
    with pytest.raises(RuntimeError, match="already exists"):
        install_hooks()
    assert hook.read_text() == "#!/bin/sh\necho custom\n"
