import json
import os
import subprocess
import sys
from pathlib import Path

EXPKIT = Path(sys.executable).parent / "expkit"


def run(command, cwd, env=None):
    return subprocess.run(command, cwd=cwd, env=env, text=True, capture_output=True, check=True)


def test_concurrent_agent_launches_respect_night_budget(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    run(["git", "init", "-b", "main"], repo)
    run(["git", "config", "user.email", "test@example.com"], repo)
    run(["git", "config", "user.name", "Test"], repo)
    (repo / "configs").mkdir()
    (repo / "configs/a.yaml").write_text("value: 1\n")
    (repo / "prepare_and_eval").mkdir()
    (repo / "prepare_and_eval/split.py").write_text("SPLIT = 1\n")
    run(["git", "add", "."], repo)
    run(["git", "commit", "-m", "init"], repo)

    env = {
        **os.environ,
        "EXPKIT_RUNS_ROOT": str(tmp_path / "runs"),
        "EXPKIT_RECORDS_ROOT": str(tmp_path / "records"),
    }
    env.pop("EXPKIT_AGENT", None)
    run([str(EXPKIT), "freeze", "--project", "p"], repo, env)
    budget = {"night_window": ["00:00", "23:59"], "max_night_pivots": 1}
    (tmp_path / "records/p/budget.json").write_text(json.dumps(budget))

    worktrees = []
    for name in ("night-x", "night-y"):
        path = tmp_path / name
        run(["git", "worktree", "add", str(path), "-b", name], repo)
        (path / f"{name}.txt").write_text(f"{name}\n")
        run(["git", "add", "."], path)
        run(["git", "commit", "-m", name], path)
        worktrees.append(path)

    agent_env = {**env, "EXPKIT_AGENT": "1"}
    command = [
        str(EXPKIT),
        "launch",
        "--project",
        "p",
        "--config",
        "configs/a.yaml",
        "--seed",
        "0",
        "--python",
        sys.executable,
        "--foreground",
        "--",
        "{python}",
        "-c",
        "import time; time.sleep(1)",
    ]
    processes = [
        subprocess.Popen(
            command,
            cwd=path,
            env=agent_env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for path in worktrees
    ]
    outputs = [process.communicate(timeout=120) for process in processes]
    codes = [process.returncode for process in processes]

    assert sorted(codes) == [0, 1], outputs
    rejected_stderr = outputs[codes.index(1)][1]
    assert "达到上限" in rejected_stderr
