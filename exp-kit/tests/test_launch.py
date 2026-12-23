import datetime
import json
import subprocess
import sys
from pathlib import Path

import pytest

from expkit.launch import launch


def make_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "configs").mkdir()
    (repo / "configs/a.yaml").write_text("value: 1\n")
    (repo / "train.py").write_text(
        "import os,sys\nfrom pathlib import Path\n"
        "Path('result').write_text('|'.join(sys.argv[1:])+'|'+os.environ['EXPKIT_SEED']+'|'+os.environ['EXPKIT_CONFIG']+'|'+os.environ['EXPKIT_RUN_DIR'])\n"
        "raise SystemExit(int(os.getenv('EXIT', '0')))\n"
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return repo


def options(repo, runs, command=None):
    from argparse import Namespace

    return Namespace(
        project="p",
        config="configs/a.yaml",
        seed=7,
        python=sys.executable,
        scale="proxy",
        stage="exploratory",
        claim=None,
        base="main",
        foreground=True,
        command=command or [sys.executable, "train.py", "{seed}", "{run_dir}"],
    )


def test_launch_snapshots_runs_and_records_exit(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path)
    runs = tmp_path / "runs"
    monkeypatch.chdir(repo)
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs))
    launch(options(repo, runs))
    run_dir = next((runs / "p").iterdir())
    manifest = json.loads((run_dir / "manifest.json").read_text())
    assert manifest["exec_status"] == "ok"
    assert manifest["exit_code"] == 0
    assert manifest["peak_rss_mb"] > 0
    assert manifest["stage"] == "exploratory"
    assert manifest["launched_by_agent"] is False
    assert set(manifest) == {
        "hyp_type",
        "hyp_fingerprint",
        "failure_class",
        "data_hash",
        "split_manifest_hash",
        "eval_version",
        "data_source_id",
        "lineage_root",
        "run_id",
        "project",
        "scale",
        "stage",
        "launched_by_agent",
        "claim_id",
        "repo_path",
        "git_branch",
        "git_sha",
        "base_ref",
        "base_sha",
        "diff_vs_base",
        "protected_tree_sha",
        "config_path",
        "config_sha256",
        "seed",
        "command",
        "python",
        "env",
        "gpu",
        "host",
        "created_at",
        "started_at",
        "ended_at",
        "exit_code",
        "peak_rss_mb",
        "exec_status",
        "tsp_job_id",
        "test_read",
    }
    assert (run_dir / "code/configs/a.yaml").read_text() == "value: 1\n"
    assert (run_dir / "code/result").exists()
    assert manifest["protected_tree_sha"] is None
    assert manifest["seed"] == 7 and isinstance(manifest["seed"], int)
    assert (
        manifest["env"]["packages_sha256"]
        != "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    )
    packages = (run_dir / "env/packages.txt").read_text()
    assert "pytest==" in packages


def test_launch_rejects_git_submodules(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    (repo / ".gitmodules").write_text(
        '[submodule "nested"]\n\tpath = nested\n\turl = https://example.invalid/nested\n'
    )
    subprocess.run(["git", "add", ".gitmodules"], cwd=repo, check=True)
    subprocess.run(
        ["git", "commit", "-m", "submodule metadata"], cwd=repo, check=True, capture_output=True
    )
    monkeypatch.chdir(repo)
    with pytest.raises(RuntimeError, match="快照不包含子模块代码"):
        launch(options(repo, tmp_path / "runs"))


def test_launch_rejects_tracked_changes_and_untracked_config(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    (repo / "train.py").write_text("dirty")
    try:
        launch(options(repo, tmp_path / "runs"))
    except RuntimeError as error:
        assert "tracked files" in str(error)
    else:
        raise AssertionError("tracked modification accepted")
    subprocess.run(["git", "checkout", "--", "train.py"], cwd=repo, check=True)
    (repo / "configs/new.yaml").write_text("x")
    opts = options(repo, tmp_path / "runs")
    opts.config = "configs/new.yaml"
    try:
        launch(opts)
    except RuntimeError as error:
        assert "not tracked" in str(error)
    else:
        raise AssertionError("untracked config accepted")


def test_exit_three_and_command_inputs(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    runs = tmp_path / "runs"
    monkeypatch.chdir(repo)
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs))
    monkeypatch.setenv("EXIT", "3")
    opts = options(
        repo,
        runs,
        ["{python}", "train.py", "{config}", "{seed}", "{run_dir}", "{code_dir}"],
    )
    launch(opts)
    run_dir = next((runs / "p").iterdir())
    manifest = json.loads((run_dir / "manifest.json").read_text())
    assert manifest["exec_status"] == "failed"
    assert manifest["exit_code"] == 3
    assert manifest["peak_rss_mb"] > 0
    result = (run_dir / "code/result").read_text()
    assert result == (
        f"{run_dir / 'code/configs/a.yaml'}|7|{run_dir}|{run_dir / 'code'}|"
        f"7|{run_dir / 'code/configs/a.yaml'}|{run_dir}"
    )
    assert manifest["command"] == [
        sys.executable,
        "train.py",
        str(run_dir / "code/configs/a.yaml"),
        "7",
        str(run_dir),
        str(run_dir / "code"),
    ]


def test_duplicate_run_id_does_not_overwrite(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    (repo / "train.py").write_text("original\n")
    subprocess.run(["git", "add", "train.py"], cwd=repo, check=True)
    subprocess.run(
        ["git", "commit", "-m", "normalize train"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    monkeypatch.chdir(repo)
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(tmp_path / "runs"))
    from expkit import launch as launch_module

    class FixedDateTime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 1, tzinfo=tz)

    monkeypatch.setattr(launch_module.datetime, "datetime", FixedDateTime)
    launch(options(repo, tmp_path / "runs"))
    run_dir = next((tmp_path / "runs/p").iterdir())
    original = (run_dir / "manifest.json").read_bytes()
    try:
        launch(options(repo, tmp_path / "runs"))
    except RuntimeError as error:
        assert "already exists" in str(error)
    else:
        raise AssertionError("duplicate run accepted")
    assert (run_dir / "manifest.json").read_bytes() == original


def test_queued_runner_uses_expkit_interpreter(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    runs = tmp_path / "runs"
    monkeypatch.chdir(repo)
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs))
    opts = options(repo, runs)
    opts.foreground = False
    opts.python = "/usr/bin/python3"
    from expkit import launch as launch_module

    calls = []

    original_command = launch_module.command

    def fake_command(*args, **kwargs):
        if args[0] == "tsp":
            calls.append(args)
            assert kwargs["env"]["TS_SOCKET"] == str(tmp_path / "expkit.socket")
            return subprocess.CompletedProcess(args, 0, "12\n", "")
        if args[:3] == ("/usr/bin/python3", "-m", "pip"):
            return subprocess.CompletedProcess(args, 0, "", "")
        return original_command(*args, **kwargs)

    monkeypatch.setattr(
        launch_module,
        "collect_versions",
        lambda python: {
            "python": "3.12",
            "torch": None,
            "cuda": None,
            "rdkit": None,
            "numpy": None,
            "packages": ["pytest==9"],
        },
    )

    monkeypatch.setattr(launch_module, "command", fake_command)
    launch(opts)
    tsp_call = next(args for args in calls if args[0] == "tsp")
    assert tsp_call[3] == sys.executable
    assert tsp_call[4:6] == ("-m", "expkit.runner")


def test_cli_parses_seed_as_integer(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(tmp_path / "runs"))
    from expkit import cli

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "expkit",
            "launch",
            "--project",
            "p",
            "--config",
            "configs/a.yaml",
            "--seed",
            "2",
            "--python",
            sys.executable,
            "--foreground",
            "--",
            sys.executable,
            "train.py",
        ],
    )
    cli.main()
    manifest = json.loads(next((tmp_path / "runs/p").glob("*/manifest.json")).read_text())
    assert manifest["seed"] == 2
    assert isinstance(manifest["seed"], int)


@pytest.mark.parametrize("python", ["/bin/true", str(Path(sys.executable).parent / "expkit")])
def test_launch_rejects_non_python_interpreters(tmp_path, monkeypatch, python):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    opts = options(repo, tmp_path / "runs")
    opts.python = python
    with pytest.raises(RuntimeError, match="--python 必须是 Python 3 解释器"):
        launch(opts)


def test_ledger_reports_metrics_errors_and_is_deterministic(tmp_path, monkeypatch):
    from expkit.ledger import build_ledger

    runs = tmp_path / "runs"
    records = tmp_path / "records"
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs))
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records))
    for run_id, metrics in (
        ("a", '{"loss": 0.5}'),
        ("b", '{"loss": NaN}'),
        ("c", None),
    ):
        run_dir = runs / "demo" / run_id
        run_dir.mkdir(parents=True)
        (run_dir / "manifest.json").write_text(
            json.dumps(
                {
                    "run_id": run_id,
                    "project": "demo",
                    "exec_status": "failed",
                    "tsp_job_id": None,
                    "ended_at": "done",
                    "exit_code": 1,
                }
            )
        )
        if metrics:
            (run_dir / "final_metrics.json").write_text(metrics)
    assert build_ledger("demo") == 3
    ledger = (records / "demo" / "ledger.jsonl").read_bytes()
    markdown = (records / "demo" / "00-实验记录.md").read_bytes()
    rows = [json.loads(line) for line in ledger.decode().splitlines()]
    assert [row["run_id"] for row in rows] == ["a", "b", "c"]
    assert rows[0]["final_metrics"] == {"loss": 0.5}
    assert rows[1]["metrics_error"]
    assert rows[2]["final_metrics"] is None
    build_ledger("demo")
    assert (records / "demo" / "ledger.jsonl").read_bytes() == ledger
    assert (records / "demo" / "00-实验记录.md").read_bytes() == markdown


def test_ledger_formats_markdown_floats_without_changing_json_values(tmp_path, monkeypatch):
    from expkit.ledger import build_ledger

    runs = tmp_path / "runs"
    records = tmp_path / "records"
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs))
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records))
    for run_id, value in (("baseline", 0.0), ("candidate", -0.01)):
        run_dir = runs / "demo" / run_id
        run_dir.mkdir(parents=True)
        (run_dir / "manifest.json").write_text(
            json.dumps(
                {
                    "run_id": run_id,
                    "exec_status": "ok",
                    "tsp_job_id": None,
                    "ended_at": "done",
                }
            )
        )
        (run_dir / "final_metrics.json").write_text(json.dumps({"loss": value}))
    build_ledger("demo")
    ledger = [json.loads(line) for line in (records / "demo/ledger.jsonl").read_text().splitlines()]
    markdown = (records / "demo/00-实验记录.md").read_text()
    assert ledger[1]["final_metrics"]["loss"] == -0.01
    assert "-0.0100" in markdown


def test_verdict_append_and_agent_discard_preserve_manifest(tmp_path, monkeypatch):
    from expkit.ledger import record_verdict

    run_dir = tmp_path / "runs/demo/run-1"
    run_dir.mkdir(parents=True)
    manifest = run_dir / "manifest.json"
    manifest.write_text(
        '{"run_id":"run-1","git_branch":"feature","exec_status":"ok",'
        '"tsp_job_id":null,"ended_at":"done"}\n'
    )
    original = manifest.read_bytes()
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(tmp_path / "runs"))
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(tmp_path / "records"))
    monkeypatch.setenv("EXPKIT_AGENT", "1")
    records_dir = tmp_path / "records/demo"
    records_dir.mkdir(parents=True)
    subprocess.run(
        ["git", "init", "-b", "main"],
        cwd=tmp_path / "records",
        check=True,
        capture_output=True,
    )
    (records_dir / "DEAD_ENDS.md").write_text("existing\n")
    record_verdict("run-1", "keep", "works", "demo")
    record_verdict("run-1", "discard", "weak result", "demo")
    records = tmp_path / "records/demo"
    verdicts = [json.loads(line) for line in (records / "verdicts.jsonl").read_text().splitlines()]
    assert verdicts[-1]["verdict"] == "discard"
    assert verdicts[-1]["by"].startswith("agent:")
    dead_ends = (records / "DEAD_ENDS.md").read_text()
    assert "existing" in dead_ends
    assert "- run-1（feature，" in dead_ends
    assert "  原因：weak result" in dead_ends
    assert manifest.read_bytes() == original
    from expkit.ledger import build_ledger

    build_ledger("demo")
    row = json.loads((records / "ledger.jsonl").read_text().splitlines()[0])
    assert row["verdict"] == "discard"
    assert row["effective_verdict"] == "discard"


def test_ledger_uses_last_verdict_after_keep_then_discard(tmp_path, monkeypatch):
    from expkit.ledger import build_ledger, record_verdict

    run_dir = tmp_path / "runs/demo/run-1"
    run_dir.mkdir(parents=True)
    (run_dir / "manifest.json").write_text(
        '{"run_id":"run-1","git_branch":"main","exec_status":"ok",'
        '"tsp_job_id":null,"ended_at":"done"}\n'
    )
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(tmp_path / "runs"))
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(tmp_path / "records"))
    records = tmp_path / "records"
    records.mkdir()
    subprocess.run(
        ["git", "init", "-b", "main"],
        cwd=records,
        check=True,
        capture_output=True,
    )
    record_verdict("run-1", "keep", "initial result", "demo")
    record_verdict("run-1", "discard", "follow-up result", "demo")

    build_ledger("demo")
    row = json.loads((records / "demo/ledger.jsonl").read_text().splitlines()[0])
    assert row["verdict"] == "discard"
    assert row["effective_verdict"] == "discard"


def test_verdict_rejects_missing_run_and_empty_reason(tmp_path, monkeypatch):
    from expkit.ledger import record_verdict

    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(tmp_path / "runs"))
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(tmp_path / "records"))
    for run_id, reason in (("missing", "valid"), ("present", "  ")):
        run_dir = tmp_path / "runs/demo/present"
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "manifest.json").write_text('{"run_id":"present"}')
        try:
            record_verdict(run_id, "keep", reason, "demo")
        except ValueError:
            pass
        else:
            raise AssertionError("invalid verdict input accepted")


def test_parameter_substitution_inside_argument(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    runs = tmp_path / "runs"
    monkeypatch.chdir(repo)
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs))
    launch(options(repo, runs, [sys.executable, "train.py", "--out={run_dir}"]))
    run_dir = next((runs / "p").iterdir())
    assert f"--out={run_dir}" in json.loads((run_dir / "manifest.json").read_text())["command"]


def test_launch_from_subdirectory_resolves_repository_root(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    (repo / "nested").mkdir()
    runs = tmp_path / "runs"
    monkeypatch.chdir(repo / "nested")
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs))
    launch(options(repo, runs))
    run_dirs = list((runs / "p").iterdir())
    if len(run_dirs) != 1 or not (run_dirs[0] / "code/result").is_file():
        raise RuntimeError(f"launch from subdirectory did not complete: {run_dirs}")


def test_run_id_format_and_snapshot_excludes_untracked(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    (repo / "A").write_text("committed\n")
    subprocess.run(["git", "add", "A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "A"], cwd=repo, check=True, capture_output=True)
    (repo / "B").write_text("untracked\n")
    runs = tmp_path / "runs"
    monkeypatch.chdir(repo)
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs))
    launch(options(repo, runs))
    run_dir = next((runs / "p").iterdir())
    manifest = json.loads((run_dir / "manifest.json").read_text())
    import re

    assert re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{7}-[0-9a-f]{6}-s7", manifest["run_id"])
    assert (run_dir / "code/A").exists()
    assert not (run_dir / "code/B").exists()


def test_branch_diff_worktree_and_protected_tree(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    (repo / "train.py").write_text("original\n")
    subprocess.run(["git", "add", "train.py"], cwd=repo, check=True)
    subprocess.run(
        ["git", "commit", "-m", "normalize train"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    (repo / "prepare_and_eval").mkdir()
    (repo / "prepare_and_eval/file").write_text("protected\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "protected"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "checkout", "-b", "feature"], cwd=repo, check=True, capture_output=True)
    (repo / "train.py").write_text("one\ntwo\nthree\n")
    subprocess.run(["git", "commit", "-am", "feature"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "checkout", "main"], cwd=repo, check=True, capture_output=True)
    worktree = tmp_path / "worktree"
    subprocess.run(
        ["git", "worktree", "add", str(worktree), "feature"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    runs = tmp_path / "runs"
    monkeypatch.chdir(worktree)
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs))
    launch(options(worktree, runs))
    manifest = json.loads(next((runs / "p").iterdir()).joinpath("manifest.json").read_text())
    assert manifest["git_branch"] == "feature"
    assert manifest["diff_vs_base"] == {
        "added_lines": 3,
        "deleted_lines": 1,
        "changed_files": ["train.py"],
    }
    assert (
        manifest["git_sha"]
        == subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=worktree,
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()
    )
    tree = subprocess.run(
        ["git", "rev-parse", "HEAD:prepare_and_eval"],
        cwd=worktree,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()
    assert manifest["protected_tree_sha"] == tree
    opts = options(worktree, runs)
    opts.base = "missing-branch"
    opts.seed = 8
    launch(opts)
    missing = next(
        json.loads(path.read_text())
        for path in (runs / "p").glob("*/manifest.json")
        if json.loads(path.read_text())["seed"] == 8
    )
    assert missing["base_ref"] is missing["base_sha"] is missing["diff_vs_base"] is None


def test_ledger_rejects_missing_metric_name_without_affecting_other_runs(tmp_path, monkeypatch):
    from expkit.ledger import build_ledger

    runs = tmp_path / "runs"
    records = tmp_path / "records"
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs))
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records))
    for run_id in ("bad", "good"):
        run_dir = runs / "demo" / run_id
        run_dir.mkdir(parents=True)
        (run_dir / "manifest.json").write_text(
            json.dumps(
                {
                    "run_id": run_id,
                    "exec_status": "failed",
                    "tsp_job_id": None,
                    "ended_at": "done",
                }
            )
        )
    (runs / "demo/bad/metrics.jsonl").write_text('{"step": 1, "value": 2}\n')
    (runs / "demo/good/final_metrics.json").write_text('{"loss": 0.25}\n')
    build_ledger("demo")
    rows = [json.loads(line) for line in (records / "demo/ledger.jsonl").read_text().splitlines()]
    assert rows[0]["metrics_error"]
    assert rows[1]["final_metrics"] == {"loss": 0.25}
    assert rows[1]["metrics_error"] is None


def test_ledger_rejects_string_and_nan_final_metrics(tmp_path, monkeypatch):
    from expkit.ledger import build_ledger

    runs = tmp_path / "runs"
    records = tmp_path / "records"
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs))
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records))
    for run_id, content in (("string", '{"loss": "bad"}'), ("nan", '{"loss": NaN}')):
        run_dir = runs / "demo" / run_id
        run_dir.mkdir(parents=True)
        (run_dir / "manifest.json").write_text(
            json.dumps(
                {
                    "run_id": run_id,
                    "exec_status": "failed",
                    "tsp_job_id": None,
                    "ended_at": "done",
                }
            )
        )
        (run_dir / "final_metrics.json").write_text(content)
    build_ledger("demo")
    rows = [json.loads(line) for line in (records / "demo/ledger.jsonl").read_text().splitlines()]
    assert all(row["metrics_error"] for row in rows)


def test_ledger_preserves_notes_and_commits_only_changes(tmp_path, monkeypatch):
    from expkit.ledger import build_ledger

    runs = tmp_path / "runs"
    records = tmp_path / "records"
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs))
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records))
    run_dir = runs / "demo" / "failed"
    run_dir.mkdir(parents=True)
    (run_dir / "manifest.json").write_text(
        json.dumps(
            {
                "run_id": "failed",
                "exec_status": "failed",
                "tsp_job_id": None,
                "ended_at": "done",
                "exit_code": 2,
            }
        )
    )
    records.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=records, check=True, capture_output=True)
    project_dir = records / "demo"
    project_dir.mkdir(parents=True)
    (project_dir / "CLAIMS.md").write_text("custom claim\n")
    (project_dir / "DEAD_ENDS.md").write_text("custom dead end\n")
    build_ledger("demo")
    assert (project_dir / "CLAIMS.md").read_text() == "custom claim\n"
    assert (project_dir / "DEAD_ENDS.md").read_text() == "custom dead end\n"
    log = subprocess.run(
        ["git", "rev-list", "--count", "HEAD"],
        cwd=records,
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()
    ledger = (project_dir / "ledger.jsonl").read_bytes()
    markdown = (project_dir / "00-实验记录.md").read_bytes()
    row = json.loads(ledger.decode())
    assert row["run_id"] == "failed"
    assert "| failed |" in markdown.decode()
    build_ledger("demo")
    assert (project_dir / "ledger.jsonl").read_bytes() == ledger
    assert (project_dir / "00-实验记录.md").read_bytes() == markdown
    assert (
        subprocess.run(
            ["git", "rev-list", "--count", "HEAD"],
            cwd=records,
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()
        == log
    )


def test_ledger_initializes_missing_records_repository(tmp_path, monkeypatch):
    from expkit.ledger import build_ledger

    records = tmp_path / "new-records"
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(tmp_path / "runs"))
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records))
    build_ledger("demo")
    assert (
        subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=records,
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()
        == "true"
    )
    assert (
        subprocess.run(
            ["git", "rev-list", "--count", "HEAD"],
            cwd=records,
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()
        == "1"
    )


def _write_verdict_fixture(tmp_path, monkeypatch, config, runs):
    from expkit.ledger import build_ledger

    runs_root = tmp_path / "runs"
    records_root = tmp_path / "records"
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs_root))
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records_root))
    project_dir = records_root / "demo"
    project_dir.mkdir(parents=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=records_root, check=True, capture_output=True)
    (project_dir / "project.toml").write_text(config)
    for run_id, manifest, metrics in runs:
        run_dir = runs_root / "demo" / run_id
        run_dir.mkdir(parents=True)
        (run_dir / "manifest.json").write_text(
            json.dumps(
                {
                    "run_id": run_id,
                    "exec_status": "ok",
                    "tsp_job_id": None,
                    "ended_at": "done",
                    **manifest,
                }
            )
        )
        if metrics is not None:
            (run_dir / "final_metrics.json").write_text(json.dumps(metrics))
    build_ledger("demo")
    rows = [json.loads(line) for line in (project_dir / "ledger.jsonl").read_text().splitlines()]
    return {row["run_id"]: row for row in rows}, project_dir


def _config(
    metric="score",
    higher_is_better=True,
    delta=0.05,
    baselines=("base",),
    simplicity=None,
):
    simplicity = simplicity or {"max_added_lines": 50, "max_peak_mem_increase": 0.05}
    return (
        f'primary_metric = "{metric}"\n'
        f"higher_is_better = {str(higher_is_better).lower()}\n"
        f"delta = {delta}\n"
        f"baseline_runs = {json.dumps(list(baselines))}\n\n"
        "[simplicity]\n"
        f"max_added_lines = {simplicity['max_added_lines']}\n"
        f"max_peak_mem_increase = {simplicity['max_peak_mem_increase']}\n"
    )


def test_ledger_failed_run_has_crash_effective_verdict(tmp_path, monkeypatch):
    runs = [("failed", {"exec_status": "failed", "exit_code": 1}, {"score": 1.0})]
    rows, _ = _write_verdict_fixture(tmp_path, monkeypatch, _config(baselines=()), runs)
    assert rows["failed"]["effective_verdict"] == "crash"


@pytest.mark.parametrize("reset", ["keep", "delta"])
def test_ledger_premise_stall_tracks_and_resets_claims(tmp_path, monkeypatch, reset):
    from expkit.ledger import build_ledger, record_verdict

    claim = {"claim_id": "C1", "stage": "exploratory"}
    rows, records = _write_verdict_fixture(
        tmp_path,
        monkeypatch,
        _config(delta=0.125),
        [
            ("base", {}, {"score": 1.0}),
            ("run-01", claim, {"score": 1.0}),
            ("run-02", {**claim, "exec_status": "failed"}, {"score": 2.0}),
            ("run-03", {**claim, "stage": "confirmatory"}, {"score": 1.0}),
            ("run-04", claim, None),
            ("run-05", {**claim, "claim_id": "C2"}, {"score": 1.0}),
            ("run-06", {**claim, "claim_id": ""}, {"score": 1.0}),
            ("run-07", {**claim, "claim_id": ""}, {"score": 1.0}),
        ],
    )
    markdown = records / "00-实验记录.md"
    assert all(row["premise_stall"] is False for row in rows.values())
    assert "[PREMISE_STALL]" not in markdown.read_text()

    record_verdict("run-04", "discard", "No improvement", "demo")
    build_ledger("demo")
    ledger = records / "ledger.jsonl"
    for line in ledger.read_text().splitlines():
        row = json.loads(line)
        assert row["premise_stall"] is (row.get("claim_id") == "C1")
    assert "[PREMISE_STALL]" in markdown.read_text()

    run = tmp_path / "runs/demo/run-08"
    run.mkdir()
    (run / "manifest.json").write_text(
        json.dumps({"run_id": "run-08", "exec_status": "ok", **claim})
    )
    score = 1.125 if reset == "delta" else 1.0
    (run / "final_metrics.json").write_text(json.dumps({"score": score}))
    if reset == "keep":
        record_verdict("run-08", "keep", "Retain the simpler model", "demo")
    build_ledger("demo")
    assert all(not json.loads(line)["premise_stall"] for line in ledger.read_text().splitlines())
    assert "[PREMISE_STALL]" not in markdown.read_text()


@pytest.mark.parametrize(
    "stage, claim_id, expect_warning",
    [
        ("exploratory", "C1", True),
        ("exploratory", "C2", False),
        ("confirmatory", "C1", False),
    ],
)
def test_launch_warns_only_for_stalled_exploratory_claim(
    tmp_path, monkeypatch, stage, claim_id, expect_warning
):
    claim = {"claim_id": "C1", "stage": "exploratory"}
    _write_verdict_fixture(
        tmp_path,
        monkeypatch,
        _config(),
        [
            ("base", {}, {"score": 1.0}),
            ("run-01", claim, {"score": 1.0}),
            ("run-02", claim, {"score": 1.0}),
        ],
    )
    repo = make_repo(tmp_path)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from expkit.cli import main; raise SystemExit(main())",
            "launch",
            "--project",
            "demo",
            "--config",
            "configs/a.yaml",
            "--seed",
            "7",
            "--python",
            sys.executable,
            "--stage",
            stage,
            "--claim",
            claim_id,
            "--foreground",
            "--",
            sys.executable,
            "train.py",
        ],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    warning = (
        "WARNING [premise_stall]: claim 'C1' has >=2 consecutive failed runs; "
        "write down and test the shared premise on Val before trying another variant"
    )
    assert result.stderr.strip() == (warning if expect_warning else "")
    run_dir = tmp_path / "runs/demo" / result.stdout.strip()
    assert json.loads((run_dir / "manifest.json").read_text())["exec_status"] == "ok"


def test_ledger_invalid_baseline_warning(tmp_path, monkeypatch):
    runs = [("candidate", {}, {"score": 1.0})]
    _, project_dir = _write_verdict_fixture(
        tmp_path, monkeypatch, _config(baselines=("missing",)), runs
    )
    assert (
        "⚠ 基线无效：baseline_runs 中没有成功且含主指标的运行"
        in (project_dir / "00-实验记录.md").read_text()
    )


def test_ledger_valid_baseline_has_no_warning(tmp_path, monkeypatch):
    runs = [("base", {}, {"score": 1.0}), ("candidate", {}, {"score": 1.1})]
    _, project_dir = _write_verdict_fixture(tmp_path, monkeypatch, _config(), runs)
    assert "⚠ 基线无效" not in (project_dir / "00-实验记录.md").read_text()


def test_ledger_empty_primary_metric_has_no_warning(tmp_path, monkeypatch):
    _, project_dir = _write_verdict_fixture(
        tmp_path, monkeypatch, _config(metric="", baselines=("missing",)), []
    )
    assert "⚠ 基线无效" not in (project_dir / "00-实验记录.md").read_text()


def test_ledger_render_failure_preserves_existing_outputs(tmp_path, monkeypatch):
    from expkit import ledger

    runs_root = tmp_path / "runs"
    records_root = tmp_path / "records"
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs_root))
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records_root))
    project_dir = records_root / "demo"
    project_dir.mkdir(parents=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=records_root, check=True, capture_output=True)
    (project_dir / "project.toml").write_text(_config())
    ledger_path = project_dir / "ledger.jsonl"
    markdown_path = project_dir / "00-实验记录.md"
    ledger_path.write_text("old ledger\n")
    markdown_path.write_text("old markdown\n")
    monkeypatch.setattr(ledger, "render_markdown", lambda _: (_ for _ in ()).throw(ValueError()))
    with pytest.raises(ValueError):
        ledger.build_ledger("demo")
    assert ledger_path.read_text() == "old ledger\n"
    assert markdown_path.read_text() == "old markdown\n"


def test_ledger_lower_is_better_delta_is_positive(tmp_path, monkeypatch):
    runs = [
        ("base", {}, {"loss": 1.0}),
        ("candidate", {}, {"loss": 0.8}),
    ]
    rows, _ = _write_verdict_fixture(
        tmp_path, monkeypatch, _config(metric="loss", higher_is_better=False), runs
    )
    assert rows["candidate"]["delta_vs_baseline"] == pytest.approx(0.2)


def test_ledger_added_lines_and_small_gain_suggest_discard(tmp_path, monkeypatch):
    runs = [
        ("base", {}, {"score": 1.0}),
        (
            "candidate",
            {"diff_vs_base": {"added_lines": 60, "deleted_lines": 0}},
            {"score": 1.02},
        ),
    ]
    rows, _ = _write_verdict_fixture(tmp_path, monkeypatch, _config(delta=0.05), runs)
    assert rows["candidate"]["simplicity_flag"] == "suggest_discard"


def test_ledger_failed_run_has_no_delta_or_simplicity_guidance(tmp_path, monkeypatch):
    runs = [
        ("base", {}, {"score": 1.0}),
        (
            "candidate",
            {
                "exec_status": "failed",
                "exit_code": 3,
                "diff_vs_base": {"added_lines": 60, "deleted_lines": 0},
            },
            {"score": 1.02},
        ),
    ]
    rows, _ = _write_verdict_fixture(tmp_path, monkeypatch, _config(delta=0.05), runs)
    assert rows["candidate"]["delta_vs_baseline"] is None
    assert rows["candidate"]["simplicity_flag"] is None
    assert rows["base"]["simplicity_flag"] is None
    assert rows["candidate"]["effective_exec_status"] == "failed"


def test_ledger_successful_run_with_added_lines_still_suggests_discard(tmp_path, monkeypatch):
    runs = [
        ("base", {}, {"score": 1.0}),
        (
            "candidate",
            {"diff_vs_base": {"added_lines": 60, "deleted_lines": 0}},
            {"score": 1.02},
        ),
    ]
    rows, _ = _write_verdict_fixture(tmp_path, monkeypatch, _config(delta=0.05), runs)
    assert rows["candidate"]["delta_vs_baseline"] == pytest.approx(0.02)
    assert rows["candidate"]["simplicity_flag"] == "suggest_discard"


def test_ledger_added_lines_and_large_gain_has_no_simplicity_flag(tmp_path, monkeypatch):
    runs = [
        ("base", {}, {"score": 1.0}),
        (
            "candidate",
            {"diff_vs_base": {"added_lines": 60, "deleted_lines": 0}},
            {"score": 1.2},
        ),
    ]
    rows, _ = _write_verdict_fixture(tmp_path, monkeypatch, _config(delta=0.05), runs)
    assert rows["candidate"]["simplicity_flag"] is None


def test_ledger_rss_increase_and_small_gain_suggest_discard(tmp_path, monkeypatch):
    runs = [
        ("base", {"peak_rss_mb": 100}, {"score": 1.0}),
        (
            "candidate",
            {
                "peak_rss_mb": 110,
                "diff_vs_base": {"added_lines": 10, "deleted_lines": 0},
            },
            {"score": 1.02},
        ),
    ]
    rows, _ = _write_verdict_fixture(tmp_path, monkeypatch, _config(delta=0.05), runs)
    assert rows["candidate"]["simplicity_flag"] == "suggest_discard"


def test_ledger_gpu_memory_takes_priority_over_rss(tmp_path, monkeypatch):
    runs = [
        ("base", {"peak_rss_mb": 100}, {"score": 1.0, "peak_gpu_mem_mb": 200}),
        (
            "candidate",
            {
                "peak_rss_mb": 110,
                "diff_vs_base": {"added_lines": 10, "deleted_lines": 0},
            },
            {"score": 1.02, "peak_gpu_mem_mb": 200},
        ),
    ]
    rows, _ = _write_verdict_fixture(tmp_path, monkeypatch, _config(delta=0.05), runs)
    assert rows["candidate"]["simplicity_flag"] is None


def test_ledger_deleting_more_lines_with_flat_metric_suggests_keep(tmp_path, monkeypatch):
    runs = [
        ("base", {}, {"score": 1.0}),
        (
            "candidate",
            {"diff_vs_base": {"added_lines": 10, "deleted_lines": 20}},
            {"score": 1.0},
        ),
    ]
    rows, _ = _write_verdict_fixture(tmp_path, monkeypatch, _config(delta=0.05), runs)
    assert rows["candidate"]["simplicity_flag"] == "suggest_keep"


def test_ledger_without_primary_metric_has_null_guidance(tmp_path, monkeypatch):
    runs = [
        ("base", {}, {"score": 1.0}),
        (
            "candidate",
            {"diff_vs_base": {"added_lines": 60, "deleted_lines": 0}},
            {"score": 1.02},
        ),
    ]
    rows, _ = _write_verdict_fixture(tmp_path, monkeypatch, _config(metric="", delta=0.05), runs)
    assert rows["candidate"]["delta_vs_baseline"] is None
    assert rows["candidate"]["simplicity_flag"] is None


def test_ledger_project_config_is_preserved_and_template_is_created(tmp_path, monkeypatch):
    from expkit.ledger import build_ledger

    runs_root = tmp_path / "runs"
    records_root = tmp_path / "records"
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs_root))
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records_root))
    run_dir = runs_root / "demo" / "run"
    run_dir.mkdir(parents=True)
    (run_dir / "manifest.json").write_text(
        json.dumps(
            {
                "run_id": "run",
                "exec_status": "failed",
                "tsp_job_id": None,
                "ended_at": "done",
            }
        )
    )
    build_ledger("demo")
    project_dir = records_root / "demo"
    template = (project_dir / "project.toml").read_text()
    assert 'primary_metric = ""' in template
    (project_dir / "project.toml").write_text('primary_metric = "custom"\n')
    build_ledger("demo")
    assert (project_dir / "project.toml").read_text() == 'primary_metric = "custom"\n'


def test_ledger_imports_mlflow_deduplicates_and_updates_tags(tmp_path, monkeypatch):
    from mlflow.tracking import MlflowClient

    from expkit.ledger import build_ledger, record_verdict

    runs_root = tmp_path / "runs"
    records_root = tmp_path / "records"
    mlruns = tmp_path / "mlruns"
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs_root))
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records_root))
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"file://{mlruns}")
    monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
    for run_id, status in (("ok", "ok"), ("failed", "failed"), ("queued", "queued")):
        run_dir = runs_root / "demo" / run_id
        run_dir.mkdir(parents=True)
        (run_dir / "manifest.json").write_text(
            json.dumps(
                {
                    "run_id": run_id,
                    "exec_status": status,
                    "tsp_job_id": None,
                    "started_at": "2026-12-11T04:00:00+00:00",
                    "ended_at": "2026-12-11T05:00:00+00:00",
                    "stage": "exploratory",
                    "scale": "proxy",
                    "seed": 3,
                    "git_sha": "abc123",
                    "git_branch": "main",
                    "config_path": "configs/a.yaml",
                    "claim_id": None,
                }
            )
        )
        (run_dir / "metrics.jsonl").write_text(
            "\n".join(
                json.dumps({"step": step, "name": "score", "value": step / 10})
                for step in (1, 2, 3)
            )
        )
        (run_dir / "final_metrics.json").write_text('{"score": 0.3}')

    assert build_ledger("demo", import_mlflow=True) == 3
    client = MlflowClient(f"file://{mlruns}")
    experiment = client.get_experiment_by_name("expkit-demo")
    imported = client.search_runs([experiment.experiment_id])
    assert len(imported) == 2
    assert {run.info.status for run in imported} == {"FINISHED", "FAILED"}
    ok_run = next(run for run in imported if run.data.tags["expkit.run_id"] == "ok")
    history = client.get_metric_history(ok_run.info.run_id, "score")
    assert [item.step for item in history] == [1, 2, 3, 3]
    assert history[-1].value == 0.3

    record_verdict("ok", "discard", "changed decision", "demo")
    assert build_ledger("demo", import_mlflow=True) == 3
    imported_again = client.search_runs([experiment.experiment_id])
    assert len(imported_again) == 2
    ok_again = next(run for run in imported_again if run.data.tags["expkit.run_id"] == "ok")
    assert ok_again.data.tags["expkit.effective_verdict"] == "discard"


def test_ledger_mlflow_failure_keeps_ledger_and_returns_nonzero(tmp_path, monkeypatch):
    from expkit import cli

    runs_root = tmp_path / "runs"
    records_root = tmp_path / "records"
    run_dir = runs_root / "demo" / "run-1"
    run_dir.mkdir(parents=True)
    (run_dir / "manifest.json").write_text(
        json.dumps(
            {
                "run_id": "run-1",
                "exec_status": "ok",
                "tsp_job_id": None,
                "ended_at": "done",
            }
        )
    )
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs_root))
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records_root))
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:9")
    monkeypatch.setenv("MLFLOW_HTTP_REQUEST_MAX_RETRIES", "0")
    monkeypatch.setattr(sys, "argv", ["expkit", "ledger", "build", "--project", "demo"])

    assert cli.main() == 1
    assert (records_root / "demo/ledger.jsonl").is_file()


def test_cli_errors_do_not_print_tracebacks(tmp_path):
    executable = Path(sys.prefix) / "bin" / "expkit"
    result = subprocess.run(
        [
            str(executable),
            "launch",
            "--project",
            "p",
            "--config",
            "missing.yaml",
            "--seed",
            "1",
            "--python",
            sys.executable,
            "--",
            sys.executable,
            "train.py",
        ],
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert result.stderr.startswith("expkit: error:")
    assert "Traceback" not in result.stderr
