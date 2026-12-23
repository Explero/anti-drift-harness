import datetime
import json
import os
import subprocess
from pathlib import Path

from .common import DEFAULT_RECORDS_ROOT, DEFAULT_RUNS_ROOT, command, ensure_records_repo


def _records_root():
    return Path(os.getenv("EXPKIT_RECORDS_ROOT", DEFAULT_RECORDS_ROOT))


def _commit_read(records_root, project, run_id, event):
    command("git", "add", f"{project}/test_reads.jsonl", cwd=records_root)
    command(
        "git",
        "-c",
        "user.name=expkit",
        "-c",
        "user.email=expkit@localhost",
        "commit",
        "-m",
        f"eval-test {event}: {project} {run_id}",
        cwd=records_root,
    )


def eval_test(project, run_id, command_args):
    if os.getenv("EXPKIT_AGENT") == "1":
        raise RuntimeError("eval-test is unavailable when EXPKIT_AGENT=1")
    runs_root = Path(os.getenv("EXPKIT_RUNS_ROOT", DEFAULT_RUNS_ROOT))
    run_dir = runs_root / project / run_id
    manifest_path = run_dir / "manifest.json"
    if not manifest_path.is_file():
        raise RuntimeError(f"unknown run_id: {run_id}")
    records_project = _records_root() / project
    ensure_records_repo(_records_root(), project)
    frozen_path = records_project / "frozen.json"
    if not frozen_path.is_file():
        raise RuntimeError("eval-test requires a frozen project")
    manifest = json.loads(manifest_path.read_text())
    frozen = json.loads(frozen_path.read_text())
    if manifest.get("protected_tree_sha") != frozen.get("protected_tree_sha"):
        raise RuntimeError("run protected_tree_sha differs from frozen value")
    if manifest.get("exec_status") != "ok":
        raise RuntimeError("eval-test requires exec_status=ok")

    code_dir = run_dir / "code"
    out_dir = (
        run_dir / "test_eval" / datetime.datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f%z")
    )
    out_dir.mkdir(parents=True)
    resolved_command = [
        value.replace("{python}", str(manifest["python"]))
        .replace("{run_dir}", str(run_dir))
        .replace("{code_dir}", str(code_dir))
        .replace("{out_dir}", str(out_dir))
        for value in command_args
    ]
    records_project.mkdir(parents=True, exist_ok=True)
    reads_path = records_project / "test_reads.jsonl"
    with reads_path.open("a") as stream:
        stream.write(
            json.dumps(
                {
                    "event": "start",
                    "run_id": run_id,
                    "at": datetime.datetime.now().astimezone().isoformat(),
                    "by": os.getenv("USER", "unknown"),
                    "command": resolved_command,
                    "out_dir": str(out_dir),
                },
                ensure_ascii=False,
            )
            + "\n"
        )
    _commit_read(_records_root(), project, run_id, "start")
    with (out_dir / "eval.log").open("w") as log:
        result = subprocess.run(
            resolved_command,
            cwd=code_dir,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
        )

    read = {
        "event": "end",
        "run_id": run_id,
        "at": datetime.datetime.now().astimezone().isoformat(),
        "exit_code": result.returncode,
        "out_dir": str(out_dir),
    }
    with reads_path.open("a") as stream:
        stream.write(json.dumps(read, ensure_ascii=False) + "\n")
    _commit_read(_records_root(), project, run_id, "end")
    return result.returncode
