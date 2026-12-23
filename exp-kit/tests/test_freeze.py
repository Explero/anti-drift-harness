import json
import os
import subprocess
import sys

import pytest
from test_launch import make_repo, options

from expkit.freeze import freeze
from expkit.launch import launch


def setup_records(tmp_path, monkeypatch):
    records = tmp_path / "records"
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records))
    return records


def commit_all(repo, message):
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    env = {**os.environ, "HUMAN_MAIN_OVERRIDE": "1"}
    subprocess.run(
        ["git", "commit", "-m", message], cwd=repo, env=env, check=True, capture_output=True
    )


def test_launch_works_before_freeze(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(tmp_path / "runs"))
    setup_records(tmp_path, monkeypatch)
    launch(options(repo, tmp_path / "runs"))


def test_agent_launch_requires_freeze_but_human_does_not(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    records = tmp_path / "records"
    (records / "p").mkdir(parents=True)
    (records / "p/budget.json").write_text(
        json.dumps({"night_window": ["00:00", "23:59"], "max_night_pivots": 2})
    )
    monkeypatch.chdir(repo)
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records))
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(tmp_path / "runs"))
    monkeypatch.setenv("EXPKIT_AGENT", "1")
    with pytest.raises(RuntimeError, match="冻结"):
        launch(options(repo, tmp_path / "runs"))
    monkeypatch.delenv("EXPKIT_AGENT")
    launch(options(repo, tmp_path / "runs"))
    assert len(list((tmp_path / "runs/p").glob("*/manifest.json"))) == 1


def test_launch_rejects_changed_protected_tree_after_freeze(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    (repo / "prepare_and_eval").mkdir()
    (repo / "prepare_and_eval/.keep").write_text("")
    (repo / "prepare_and_eval/split.py").write_text("VALUE = 1\n")
    commit_all(repo, "add protected tree")
    records = setup_records(tmp_path, monkeypatch)
    monkeypatch.chdir(repo)
    freeze("p")
    (repo / "prepare_and_eval/split.py").write_text("VALUE = 2\n")
    commit_all(repo, "change protected tree")
    with pytest.raises(RuntimeError, match="prepare_and_eval/ 自冻结后已改动"):
        launch(options(repo, tmp_path / "runs"))
    assert not (tmp_path / "runs/p").exists()
    assert (records / "p/frozen.json").is_file()


def test_launch_allows_changes_outside_protected_tree(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    (repo / "prepare_and_eval").mkdir()
    (repo / "prepare_and_eval/.keep").write_text("")
    (repo / "prepare_and_eval/split.py").write_text("VALUE = 1\n")
    commit_all(repo, "add protected tree")
    setup_records(tmp_path, monkeypatch)
    monkeypatch.chdir(repo)
    freeze("p")
    (repo / "train.py").write_text("print('changed')\n")
    commit_all(repo, "change training script")
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(tmp_path / "runs"))
    launch(options(repo, tmp_path / "runs"))
    assert len(list((tmp_path / "runs/p").glob("*/manifest.json"))) == 1


def test_freeze_rejects_agent(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    (repo / "prepare_and_eval").mkdir()
    (repo / "prepare_and_eval/.keep").write_text("")
    commit_all(repo, "add protected tree")
    monkeypatch.chdir(repo)
    setup_records(tmp_path, monkeypatch)
    monkeypatch.setenv("EXPKIT_AGENT", "1")
    with pytest.raises(RuntimeError, match="EXPKIT_AGENT=1"):
        freeze("p")


def test_refreeze_requires_reason_and_appends_history(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    (repo / "prepare_and_eval").mkdir()
    (repo / "prepare_and_eval/.keep").write_text("")
    (repo / "prepare_and_eval/split.py").write_text("VALUE = 1\n")
    commit_all(repo, "initial protected tree")
    monkeypatch.chdir(repo)
    records = setup_records(tmp_path, monkeypatch)
    freeze("p")
    (repo / "prepare_and_eval/split.py").write_text("VALUE = 2\n")
    commit_all(repo, "second protected tree")
    with pytest.raises(RuntimeError, match="--refreeze --reason"):
        freeze("p")
    freeze("p", refreeze=True, reason="approved update")
    record = json.loads((records / "p/frozen.json").read_text())
    assert len(record["history"]) == 1
    assert record["history"][0]["protected_tree_sha"] != record["protected_tree_sha"]
    assert record["history"][0]["reason"] == "approved update"


@pytest.mark.parametrize("location", ["config", "argument"])
def test_launch_rejects_test_markers(tmp_path, monkeypatch, location):
    repo = make_repo(tmp_path)
    records = setup_records(tmp_path, monkeypatch)
    project = records / "p"
    project.mkdir(parents=True)
    (project / "project.toml").write_text('test_markers = ["test.csv"]\n')
    monkeypatch.chdir(repo)
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(tmp_path / "runs"))
    opts = options(repo, tmp_path / "runs")
    if location == "config":
        (repo / "configs/a.yaml").write_text("dataset: test.csv\n")
        commit_all(repo, "add test marker to config")
    else:
        opts.command.append("--data=test.csv")
    with pytest.raises(RuntimeError, match="test marker 'test.csv'"):
        launch(opts)


def test_empty_test_markers_do_not_check(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    records = setup_records(tmp_path, monkeypatch)
    project = records / "p"
    project.mkdir(parents=True)
    (project / "project.toml").write_text("test_markers = []\n")
    monkeypatch.chdir(repo)
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(tmp_path / "runs"))
    opts = options(repo, tmp_path / "runs", [sys.executable, "train.py", "test.csv"])
    launch(opts)
    assert len(list((tmp_path / "runs/p").glob("*/manifest.json"))) == 1
