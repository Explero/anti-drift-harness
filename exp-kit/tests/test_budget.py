import datetime
import json
import subprocess

import pytest

from expkit.budget import check_night_budget, night_window_start
from expkit.launch import launch


def write_budget(project, window=("20:00", "08:00"), maximum=2):
    project.mkdir(parents=True, exist_ok=True)
    (project / "budget.json").write_text(
        json.dumps({"night_window": list(window), "max_night_pivots": maximum})
    )


def write_run(project, name, branch, created_at, *, stage="exploratory", agent=True, base="main"):
    run = project / name
    run.mkdir()
    (run / "manifest.json").write_text(
        json.dumps(
            {
                "git_branch": branch,
                "base_ref": base,
                "created_at": created_at.isoformat(),
                "stage": stage,
                "launched_by_agent": agent,
            }
        )
    )


def test_agent_requires_budget_but_human_does_not(tmp_path):
    with pytest.raises(RuntimeError, match="budget.json"):
        check_night_budget(
            tmp_path / "missing",
            "feature",
            "main",
            "exploratory",
            datetime.datetime(2026, 12, 11, 22),
            tmp_path / "runs",
        )


def test_agent_launch_manifest_records_identity(tmp_path, monkeypatch):
    from test_launch import make_repo, options

    repo = make_repo(tmp_path)
    records = tmp_path / "records"
    write_budget(records / "p")
    (records / "p/frozen.json").write_text('{"protected_tree_sha": null}')
    monkeypatch.chdir(repo)
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records))
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(tmp_path / "runs"))
    monkeypatch.setenv("EXPKIT_AGENT", "1")
    launch(options(repo, tmp_path / "runs"))
    run_manifest = next((tmp_path / "runs" / "p").glob("*/manifest.json"))
    assert json.loads(run_manifest.read_text())["launched_by_agent"] is True


def test_window_branch_limit_allows_existing_branch_and_confirmatory(tmp_path):
    write_budget(tmp_path)
    now = datetime.datetime(2026, 12, 11, 22)
    start = datetime.datetime(2026, 12, 11, 20)
    check_night_budget(tmp_path, "branch-a", "main", "exploratory", now, tmp_path)
    write_run(tmp_path, "a", "branch-a", start)
    check_night_budget(tmp_path, "branch-b", "main", "exploratory", now, tmp_path)
    write_run(tmp_path, "b", "branch-b", start)
    with pytest.raises(RuntimeError, match="达到上限"):
        check_night_budget(tmp_path, "branch-c", "main", "exploratory", now, tmp_path)
    check_night_budget(tmp_path, "branch-a", "main", "exploratory", now, tmp_path)
    check_night_budget(tmp_path, "branch-c", "main", "confirmatory", now, tmp_path)
    check_night_budget(tmp_path, "main", "main", "exploratory", now, tmp_path)


def test_outside_window_and_prior_window_runs_do_not_count(tmp_path):
    write_budget(tmp_path)
    now = datetime.datetime(2026, 12, 11, 9)
    check_night_budget(tmp_path, "branch-c", "main", "exploratory", now, tmp_path)
    write_run(tmp_path, "old-a", "branch-a", datetime.datetime(2026, 12, 10, 20))
    write_run(tmp_path, "old-b", "branch-b", datetime.datetime(2026, 12, 10, 21))
    night_now = datetime.datetime(2026, 12, 12, 1)
    assert night_window_start(night_now, ["20:00", "08:00"]) == datetime.datetime(2026, 12, 11, 20)
    check_night_budget(tmp_path, "branch-c", "main", "exploratory", night_now, tmp_path)


def test_runs_before_midnight_count_after_midnight(tmp_path):
    write_budget(tmp_path)
    before_midnight = datetime.datetime(2026, 12, 11, 23, 30)
    after_midnight = datetime.datetime(2026, 12, 12, 1)
    write_run(tmp_path, "a", "branch-a", before_midnight)
    write_run(tmp_path, "b", "branch-b", before_midnight)
    assert night_window_start(after_midnight, ["20:00", "08:00"]) == datetime.datetime(
        2026, 12, 11, 20
    )
    with pytest.raises(RuntimeError, match="达到上限"):
        check_night_budget(tmp_path, "branch-c", "main", "exploratory", after_midnight, tmp_path)


def test_previous_run_categories_are_excluded(tmp_path):
    write_budget(tmp_path)
    now = datetime.datetime(2026, 12, 11, 22)
    start = datetime.datetime(2026, 12, 11, 20)
    write_run(tmp_path, "human", "branch-a", start, agent=False)
    write_run(tmp_path, "confirm", "branch-b", start, stage="confirmatory")
    write_run(tmp_path, "base", "main", start, base="main")
    check_night_budget(tmp_path, "branch-c", "main", "exploratory", now, tmp_path)


def test_agent_launch_counts_runs_root_manifests(tmp_path, monkeypatch):
    from test_launch import make_repo, options

    repo = make_repo(tmp_path)
    records = tmp_path / "records"
    runs = tmp_path / "runs"
    write_budget(records / "p", window=("00:00", "23:59"))
    (records / "p/frozen.json").write_text('{"protected_tree_sha": null}')
    created_at = datetime.datetime.now().astimezone()
    (runs / "p").mkdir(parents=True)
    write_run(runs / "p", "a", "night-a", created_at)
    write_run(runs / "p", "b", "night-b", created_at)
    monkeypatch.chdir(repo)
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records))
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs))
    monkeypatch.setenv("EXPKIT_AGENT", "1")
    subprocess.run(["git", "switch", "-c", "night-c"], cwd=repo, check=True, capture_output=True)
    with pytest.raises(RuntimeError, match="达到上限"):
        launch(options(repo, runs))


def test_night_budget_counts_only_runs_project_manifests(tmp_path):
    records = tmp_path / "records"
    runs = tmp_path / "runs"
    write_budget(records)
    runs.mkdir()
    created_at = datetime.datetime(2026, 12, 11, 20)
    write_run(runs, "a", "branch-a", created_at)
    write_run(runs, "b", "branch-b", created_at)
    now = datetime.datetime(2026, 12, 11, 22)
    with pytest.raises(RuntimeError, match="达到上限"):
        check_night_budget(records, "branch-c", "main", "exploratory", now, runs)


def test_naive_created_at_counts_in_local_timezone(tmp_path):
    write_budget(tmp_path, window=("00:00", "23:59"), maximum=1)
    runs = tmp_path / "runs"
    run = runs / "run-1"
    run.mkdir(parents=True)
    (run / "manifest.json").write_text(
        '{"created_at":"2026-12-11T20:30:00","launched_by_agent":true,'
        '"stage":"exploratory","git_branch":"branch-a","base_ref":"main"}'
    )
    now = datetime.datetime(2026, 12, 11, 22).astimezone()
    with pytest.raises(RuntimeError, match="达到上限"):
        check_night_budget(tmp_path, "branch-b", "main", "exploratory", now, runs)


def test_daytime_agent_outside_night_window_allowed(tmp_path, monkeypatch):
    monkeypatch.setenv("EXPKIT_AGENT", "1")
    monkeypatch.delenv("EXPKIT_NIGHT_ONLY", raising=False)
    write_budget(tmp_path, maximum=0)
    noon = datetime.datetime(2026, 12, 11, 12)
    for stage in ("exploratory", "confirmatory", "scout"):
        check_night_budget(tmp_path, "feature", "main", stage, noon, tmp_path)


def test_night_only_outside_window_blocked_all_stages_and_base_branch(tmp_path, monkeypatch):
    monkeypatch.setenv("EXPKIT_AGENT", "1")
    monkeypatch.setenv("EXPKIT_NIGHT_ONLY", "1")
    write_budget(tmp_path)
    noon = datetime.datetime(2026, 12, 11, 12)
    admitted = []
    for agent in (True, False):
        if not agent:
            monkeypatch.delenv("EXPKIT_AGENT")
        for stage in ("exploratory", "confirmatory", "scout"):
            for branch in ("feature", "main"):
                try:
                    check_night_budget(tmp_path, branch, "main", stage, noon, tmp_path)
                except RuntimeError:
                    continue
                admitted.append((stage, branch, agent))
    if admitted:
        raise AssertionError(f"Outside the window, night-only admitted {admitted!r}")


def test_night_only_inside_window_allowed_and_enforces_pivot_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("EXPKIT_AGENT", "1")
    monkeypatch.setenv("EXPKIT_NIGHT_ONLY", "1")
    write_budget(tmp_path, maximum=1)
    start = datetime.datetime(2026, 12, 11, 20)
    inside = datetime.datetime(2026, 12, 12, 7, 59)
    check_night_budget(tmp_path, "first", "main", "exploratory", inside, tmp_path)
    write_run(tmp_path, "first", "first", start)
    check_night_budget(tmp_path, "first", "main", "exploratory", inside, tmp_path)
    with pytest.raises(RuntimeError, match="达到上限"):
        check_night_budget(tmp_path, "second", "main", "exploratory", inside, tmp_path)
    check_night_budget(tmp_path, "second", "main", "confirmatory", inside, tmp_path)
    outside = datetime.datetime(2026, 12, 12, 8, 1)
    with pytest.raises(RuntimeError):
        check_night_budget(tmp_path, "first", "main", "exploratory", outside, tmp_path)


def test_launch_with_only_night_only_outside_window_blocked(tmp_path, monkeypatch):
    from test_launch import make_repo, options

    repo = make_repo(tmp_path)
    records = tmp_path / "records"
    write_budget(records / "p", window=("20:00", "08:00"))
    (records / "p/frozen.json").write_text('{"protected_tree_sha": null}')
    monkeypatch.chdir(repo)
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records))
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(tmp_path / "runs"))
    monkeypatch.delenv("EXPKIT_AGENT", raising=False)
    monkeypatch.setenv("EXPKIT_NIGHT_ONLY", "1")

    import expkit.launch as launch_module

    real_datetime = datetime.datetime

    class FixedDateTime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            value = real_datetime(2026, 12, 11, 12)
            return value.replace(tzinfo=tz) if tz else value

    monkeypatch.setattr(launch_module.datetime, "datetime", FixedDateTime)
    with pytest.raises(RuntimeError):
        launch(options(repo, tmp_path / "runs"))
