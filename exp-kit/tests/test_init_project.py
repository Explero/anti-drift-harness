import importlib.util
import json
import os
import subprocess
import sys
import tomllib

import pytest

from expkit.init_project import init_project


def test_scaffold_project(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    records_root = tmp_path / "records"
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records_root))
    init_project("sample", repo)
    expected = {
        ".gitignore",
        "AGENTS.md",
        "PROGRAM.md",
        "README.md",
        "locked/README.md",
        "configs/baseline.yaml",
        "modules/__init__.py",
        "modules/registry.py",
        "plans/README.md",
        "prepare_and_eval/README.md",
        "prepare_and_eval/DATASET_CARD.md",
        "refs/README.md",
        "tests/test_quickchecks.py",
        "contract.json",  # v2.1-final contract
    }
    assert {
        str(path.relative_to(repo))
        for path in repo.rglob("*")
        if path.is_file() and ".git" not in path.parts
    } == expected
    assert (
        subprocess.run(
            ["git", "rev-list", "--count", "HEAD"],
            cwd=repo,
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()
        == "1"
    )
    assert not subprocess.run(
        ["git", "status", "--porcelain"], cwd=repo, text=True, capture_output=True, check=True
    ).stdout
    assert (repo / ".git/hooks/reference-transaction").exists()
    with pytest.raises(subprocess.CalledProcessError):
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=x",
                "-c",
                "user.email=x@y",
                "commit",
                "--allow-empty",
                "-m",
                "agent",
            ],
            cwd=repo,
            env={**os.environ, "EXPKIT_AGENT": "1"},
            check=True,
            capture_output=True,
        )
    record = records_root / "sample"
    assert (
        "uv pip install --python <训练环境 python> --no-deps -e <EXPKIT_DIR>"
        in (repo / "AGENTS.md").read_text()
    )
    assert not (record / ".git").exists()
    tracked = subprocess.run(
        ["git", "ls-files", "sample"], cwd=records_root, text=True, capture_output=True, check=True
    ).stdout.splitlines()
    assert "sample/project.toml" in tracked
    ledger_template = (record / "project.toml").read_bytes()
    assert ledger_template == init_project_config_template()
    config = tomllib.loads(ledger_template.decode())
    assert {
        "primary_metric",
        "higher_is_better",
        "delta",
        "baseline_runs",
        "test_markers",
    } <= config.keys()
    assert {"max_added_lines", "max_peak_mem_increase"} <= config["simplicity"].keys()
    assert {path.name for path in record.iterdir() if path.is_file()} == {
        "project.toml",
        "budget.json",
        "CLAIMS.md",
        "DEAD_ENDS.md",
    }
    tomllib.loads((record / "project.toml").read_text())
    json.loads((record / "budget.json").read_text())
    assert (
        subprocess.run(
            ["git", "rev-list", "--count", "HEAD"],
            cwd=record,
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()
        == "1"
    )
    spec = importlib.util.spec_from_file_location("registry", repo / "modules/registry.py")
    registry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(registry)

    @registry.register("a")
    class Module:
        def __init__(self, config):
            self.config = config

    assert registry.build_enabled({"modules": ["a"]})[0].config == {"modules": ["a"]}
    with pytest.raises(ValueError):
        registry.register("a")(Module)


def test_init_project_program_contains_safeguards(tmp_path):
    repo = tmp_path / "repo"
    subprocess.run(
        [
            sys.executable,
            "-c",
            "from expkit.cli import main; raise SystemExit(main())",
            "init-project",
            "sample",
            "--repo",
            str(repo),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    program = (repo / "PROGRAM.md").read_text()
    for item in (
        "## 科研判断三铁律",
        "数字先于故事",
        "新 seed",
        "新折",
        "`CLAIMS.md`",
        "[PREMISE_STALL]",
        "`Val`",
        "加法前先减法",
        "`discard`",
        "## 防重犯与经验沉积表",
        "守护层级",
        "`pyproject.toml::ruff check`",
        "`expkit.checks::assert_flag_off_identical`",
        "`expkit.checks::assert_flag_on_differs`",
        "凡被人工纠正第二次的纯文字规则",
        "### 数据集与基线已知暗坑 (Known Pitfalls)\n\n- ",
    ):
        assert item in program


def init_project_config_template():
    from expkit.ledger import project_config_template

    return project_config_template()


@pytest.mark.parametrize("case", ["nonempty", "records", "agent"])
def test_init_project_rejects_invalid_state(tmp_path, monkeypatch, case):
    repo = tmp_path / "repo"
    records = tmp_path / "records"
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records))
    if case == "nonempty":
        repo.mkdir()
        (repo / "file").touch()
    if case == "records":
        (records / "sample").mkdir(parents=True)
    if case == "agent":
        monkeypatch.setenv("EXPKIT_AGENT", "1")
    with pytest.raises(RuntimeError):
        init_project("sample", repo)


def test_ledger_rejects_nested_records_repo(tmp_path, monkeypatch):
    from expkit.ledger import build_ledger

    records_root = tmp_path / "records"
    project = records_root / "sample"
    project.mkdir(parents=True)
    (project / ".git").mkdir()
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records_root))
    with pytest.raises(RuntimeError, match="nested git repository"):
        build_ledger("sample", import_mlflow=False)


def test_init_scaffolds_dataset_card(tmp_path, monkeypatch):
    from expkit.init_project import init_project

    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(tmp_path / "records-root"))
    repo = tmp_path / "project"
    init_project("sample", repo)
    card = repo / "prepare_and_eval" / "DATASET_CARD.md"
    assert card.is_file()
    content = card.read_text()
    assert len(content.splitlines()) <= 15
    for section in ("Scope & Split", "Entry CLI", "Verification", "What Usually Lies"):
        assert section in content
