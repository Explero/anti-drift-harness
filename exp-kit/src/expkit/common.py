import json
import os
import subprocess
from pathlib import Path

DEFAULT_RUNS_ROOT = str(Path.home() / ".local" / "share" / "expkit" / "runs")
DEFAULT_RECORDS_ROOT = str(Path.home() / ".local" / "share" / "expkit" / "records")
DEFAULT_TSP_SOCKET = str(Path(DEFAULT_RUNS_ROOT) / ".expkit-tsp.socket")


def tsp_environment():
    return {**os.environ, "TS_SOCKET": os.getenv("TS_SOCKET", DEFAULT_TSP_SOCKET)}


def command(*args, cwd=None, check=True, env=None, **kw):
    return subprocess.run(args, cwd=cwd, text=True, capture_output=True, check=check, env=env, **kw)


def effective_exec_status(manifest):
    status = manifest["exec_status"]
    if status in ("queued", "running") and manifest.get("tsp_job_id"):
        probe = command("tsp", "-s", manifest["tsp_job_id"], check=False, env=tsp_environment())
        if (probe.returncode != 0 or probe.stdout.strip() == "finished") and not manifest.get(
            "ended_at"
        ):
            return "lost"
    return status


def git(*args):
    return command("git", *args).stdout.strip()


def ensure_records_repo(records_root, project=None):
    records_root = Path(records_root)
    records_root.mkdir(parents=True, exist_ok=True)
    if project is not None and (records_root / project / ".git").exists():
        raise RuntimeError(f"nested git repository in records project: {records_root / project}")
    repository = command("git", "rev-parse", "--show-toplevel", cwd=records_root, check=False)
    if repository.returncode or Path(repository.stdout.strip()).resolve() != records_root.resolve():
        command("git", "init", "-b", "main", cwd=records_root)
    ignore_path = records_root / ".gitignore"
    ignored = ignore_path.read_text().splitlines() if ignore_path.exists() else []
    if ".launch.lock" not in ignored:
        with ignore_path.open("a") as stream:
            if ignored and ignore_path.read_text() and not ignore_path.read_text().endswith("\n"):
                stream.write("\n")
            stream.write(".launch.lock\n")


def write_manifest(path, manifest):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(manifest, indent=2))
    os.replace(temporary, path)


def atomic_write_text(path, contents):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(contents)
    os.replace(temporary, path)
