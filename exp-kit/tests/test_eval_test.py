import json
import subprocess
import sys

import pytest
from test_launch import make_repo, options

from expkit.eval_test import eval_test
from expkit.freeze import freeze
from expkit.launch import launch
from expkit.ledger import build_ledger


def commit_all(repo, message):
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", message], cwd=repo, check=True, capture_output=True)


def prepare_frozen_run(tmp_path, monkeypatch, *, exit_code=0):
    repo = make_repo(tmp_path)
    (repo / "prepare_and_eval").mkdir()
    (repo / "prepare_and_eval/split.py").write_text("VALUE = 1\n")
    commit_all(repo, "add protected tree")
    monkeypatch.chdir(repo)
    runs = tmp_path / "runs"
    records = tmp_path / "records"
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs))
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records))
    freeze("p")
    if exit_code:
        monkeypatch.setenv("EXIT", str(exit_code))
    launch(options(repo, runs))
    run_dir = next((runs / "p").iterdir())
    return repo, runs, records, run_dir


def test_eval_test_rejects_agent_and_unfrozen_runs(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    runs = tmp_path / "runs"
    records = tmp_path / "records"
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs))
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records))
    launch(options(repo, runs))
    run_id = next((runs / "p").iterdir()).name
    monkeypatch.setenv("EXPKIT_AGENT", "1")
    with pytest.raises(RuntimeError, match="EXPKIT_AGENT=1"):
        eval_test("p", run_id, [sys.executable, "-c", "pass"])
    monkeypatch.delenv("EXPKIT_AGENT")
    with pytest.raises(RuntimeError, match="frozen"):
        eval_test("p", run_id, [sys.executable, "-c", "pass"])


def test_eval_test_rejects_changed_tree_and_failed_run(tmp_path, monkeypatch):
    _, _, records, run_dir = prepare_frozen_run(tmp_path, monkeypatch)
    manifest_path = run_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["protected_tree_sha"] = "different-tree"
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(RuntimeError, match="protected_tree_sha"):
        eval_test("p", run_dir.name, [sys.executable, "-c", "pass"])

    # Restore the manifest and verify that a failed training run is gated.
    manifest["protected_tree_sha"] = json.loads((records / "p/frozen.json").read_text())[
        "protected_tree_sha"
    ]
    manifest_path.write_text(json.dumps(manifest))
    manifest["exec_status"] = "failed"
    manifest["exit_code"] = 3
    manifest_path.write_text(json.dumps(manifest))
    failed_run = run_dir
    with pytest.raises(RuntimeError, match="exec_status"):
        eval_test("p", failed_run.name, [sys.executable, "-c", "pass"])


def test_eval_test_records_success_and_ledger_count(tmp_path, monkeypatch):
    _, _, records, run_dir = prepare_frozen_run(tmp_path, monkeypatch)
    script = (
        "from pathlib import Path; import sys; "
        "Path(sys.argv[1]).mkdir(parents=True, exist_ok=True); "
        "Path(sys.argv[1], 'seen.txt').write_text('|'.join(sys.argv[1:]))"
    )
    exit_code = eval_test(
        "p",
        run_dir.name,
        ["{python}", "-c", script, "{out_dir}", "{run_dir}", "{code_dir}"],
    )
    assert exit_code == 0
    reads = [json.loads(line) for line in (records / "p/test_reads.jsonl").read_text().splitlines()]
    assert len(reads) == 2
    start, end = reads
    assert start["event"] == "start"
    assert start["run_id"] == run_dir.name
    assert {"at", "by", "command", "out_dir"} <= start.keys()
    assert end["event"] == "end"
    assert end["run_id"] == run_dir.name
    assert end["exit_code"] == 0
    assert end["out_dir"] == start["out_dir"]
    out_dir = start["out_dir"]
    output_path = run_dir / "test_eval" / out_dir.rsplit("/test_eval/", 1)[-1]
    assert (output_path / "eval.log").exists()
    assert (output_path / "seen.txt").exists()
    build_ledger("p", import_mlflow=False)
    row = json.loads((records / "p/ledger.jsonl").read_text().splitlines()[0])
    assert row["test_reads"] == 1
    assert "测试集累计读取 1 次" in (records / "p/00-实验记录.md").read_text()


def test_eval_test_records_failure_and_cli_returns_exit_code(tmp_path, monkeypatch):
    _, _, records, run_dir = prepare_frozen_run(tmp_path, monkeypatch)
    command = ["{python}", "-c", "import sys; sys.exit(7)"]
    assert eval_test("p", run_dir.name, command) == 7
    from expkit import cli

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "expkit",
            "eval-test",
            "--project",
            "p",
            "--run",
            run_dir.name,
            "--",
            "{python}",
            "-c",
            "import sys; sys.exit(7)",
        ],
    )
    assert cli.main() == 7
    reads = [json.loads(line) for line in (records / "p/test_reads.jsonl").read_text().splitlines()]
    assert sum(read["event"] == "start" for read in reads) == 2
    assert sum(read["event"] == "end" and read["exit_code"] == 7 for read in reads) == 2
    assert (run_dir / "test_eval").exists()


def test_eval_test_kill_records_start_before_command(tmp_path, monkeypatch):
    _, _, records, run_dir = prepare_frozen_run(tmp_path, monkeypatch)
    exit_code = eval_test(
        "p",
        run_dir.name,
        [sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"],
    )
    assert exit_code != 0
    reads = [json.loads(line) for line in (records / "p/test_reads.jsonl").read_text().splitlines()]
    assert any(read["event"] == "start" and read["run_id"] == run_dir.name for read in reads)
    build_ledger("p", import_mlflow=False)
    row = json.loads((records / "p/ledger.jsonl").read_text().splitlines()[0])
    assert row["test_reads"] == 1
