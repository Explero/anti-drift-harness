import json
import os
import subprocess
from importlib.resources import files
from pathlib import Path

from .common import DEFAULT_RECORDS_ROOT, ensure_records_repo
from .hooks import install_hooks


def init_project(name, repo, *, with_chem_templates=False):
    if os.getenv("EXPKIT_AGENT") == "1":
        raise RuntimeError("init-project is unavailable to agents")
    repo = Path(repo).resolve()
    if repo.exists() and any(repo.iterdir()):
        raise RuntimeError(f"repository path is not empty: {repo}")
    records_root = Path(os.getenv("EXPKIT_RECORDS_ROOT", DEFAULT_RECORDS_ROOT))
    ensure_records_repo(records_root, name)
    records = records_root / name
    if records.exists():
        raise RuntimeError(f"records directory already exists: {records}")
    repo.mkdir(parents=True, exist_ok=True)
    for source in files("expkit").joinpath("templates").iterdir():
        if not source.is_file() or source.name.startswith("records__"):
            continue
        source_name = source.name
        if source_name.startswith("optional__"):
            if not with_chem_templates:
                continue
            source_name = source_name.removeprefix("optional__")
        relative = source_name.replace("--", "/")
        target = repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes().replace(b"{{NAME}}", name.encode()))
    (repo / "contract.json").write_text(
        json.dumps(
            {
                "claim_id": f"{name}-claim-1",
                "core_e2e_goal": "",
                "domain_redlines": [],
                "min_clusters": 10,
                "alpha": 0.05,
                "locked": False,
                "passes": False,
            },
            indent=2,
        )
        + "\n"
    )
    records.mkdir(parents=True)
    project_template = files("expkit").joinpath("templates/records__project.toml").read_bytes()
    for source in files("expkit").joinpath("templates").iterdir():
        if source.name.startswith("records__"):
            content = (
                project_template if source.name == "records__project.toml" else source.read_bytes()
            )
            (records / source.name.removeprefix("records__")).write_bytes(content)
    (records / "budget.json").write_text(
        json.dumps({"night_window": ["20:00", "08:00"], "max_night_pivots": 2}, indent=2) + "\n"
    )
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=expkit",
            "-c",
            "user.email=expkit@localhost",
            "commit",
            "-m",
            "init: scaffold project",
        ],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    install_hooks_at(repo)
    subprocess.run(["git", "add", "."], cwd=records, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=expkit",
            "-c",
            "user.email=expkit@localhost",
            "commit",
            "-m",
            f"init: {name}",
        ],
        cwd=records,
        check=True,
        capture_output=True,
    )


def install_hooks_at(repo):
    previous = Path.cwd()
    os.chdir(repo)
    try:
        install_hooks()
    finally:
        os.chdir(previous)
