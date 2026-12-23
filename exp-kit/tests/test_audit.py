import hashlib
import subprocess

import pytest

from expkit.audit import AuditError, expected_target, require_receipt, write_receipt


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, text=True, capture_output=True, check=True)


def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.email", "t@e")
    git(root, "config", "user.name", "t")
    for d in ("prepare_and_eval", "locked", "tests"):
        (root / d).mkdir()
    (root / "prepare_and_eval/a.py").write_text("A=1\n")
    (root / "locked/a.py").write_text("A=1\n")
    (root / "tests/t.py").write_text("T=1\n")
    (root / "README.md").write_text("read\n")
    (root / "manifest.json").write_text("{}\n")
    git(root, "add", ".")
    git(root, "commit", "-m", "init")
    return root


def receipt(root, gate, files=None, target=None, **over):
    files = files or (
        ["prepare_and_eval/a.py"]
        if gate == "R2"
        else ["app.py"]
        if gate == "R3"
        else ["manifest.json"]
    )
    items = [
        {"path": p, "sha256": hashlib.sha256((root / p).read_bytes()).hexdigest()} for p in files
    ]
    data = {
        "schema": 1,
        "gate": gate,
        "target_id": target or (expected_target(gate, repo=root) if gate != "R4" else "run1"),
        "builder_model": "b",
        "auditor_model": "a",
        "builder_session_id": "bs",
        "auditor_session_id": "as",
        "verdict": "PASS",
        "inspected_files": items,
        "executed_checks": [{"cmd": "true", "exit_code": 0, "evidence_snippet": "ok"}],
    }
    data.update(over)
    return data


def test_receipts_and_validation(tmp_path, monkeypatch):
    root = repo(tmp_path)
    (root / "app.py").write_text("x=1\n")
    git(root, "add", "app.py")
    git(root, "commit", "-m", "app")
    project = tmp_path / "records"
    (project / "audits").mkdir(parents=True)
    (project / "project.toml").write_text("require_audit = true\n")
    for gate in ("R2", "R3"):
        r = receipt(root, gate)
        path = write_receipt(r, project_dir=project, root=root, want_target=r["target_id"])
        assert require_receipt(gate, project_dir=project, root=root, repo=root) == path
    r4 = receipt(root, "R4")
    path = write_receipt(r4, project_dir=project, root=root, want_target="run1")
    assert require_receipt("R4", project_dir=project, root=root, run_id="run1") == path

    bad = receipt(root, "R3", builder_session_id="same", auditor_session_id="same")
    with pytest.raises(AuditError):
        write_receipt(bad, project_dir=project, root=root, want_target=bad["target_id"])
    monkeypatch.setenv("EXPKIT_AGENT", "1")
    with pytest.raises(AuditError):
        write_receipt(
            receipt(root, "R3"),
            project_dir=project,
            root=root,
            want_target=expected_target("R3", repo=root),
        )


@pytest.mark.parametrize(
    "gate,files",
    [("R2", ["README.md"]), ("R3", ["tests/t.py"]), ("R3", ["README.md"]), ("R4", ["app.py"])],
)
def test_scope_and_shapes(tmp_path, gate, files):
    root = repo(tmp_path)
    (root / "app.py").write_text("x=1\n")
    git(root, "add", "app.py")
    git(root, "commit", "-m", "app")
    r = receipt(
        root,
        gate,
        files=files,
        target=("run1" if gate == "R4" else expected_target(gate, repo=root)),
    )
    with pytest.raises(AuditError):
        write_receipt(r, project_dir=tmp_path / "p", root=root, want_target=r["target_id"])


def test_tamper_and_config(tmp_path, monkeypatch):
    root = repo(tmp_path)
    (root / "app.py").write_text("x=1\n")
    git(root, "add", "app.py")
    git(root, "commit", "-m", "app")
    project = tmp_path / "p"
    (project / "audits").mkdir(parents=True)
    (project / "project.toml").write_text("require_audit = true\n")
    r = receipt(root, "R3")
    write_receipt(r, project_dir=project, root=root, want_target=r["target_id"])
    (root / "app.py").write_text("x=2\n")
    with pytest.raises(AuditError):
        require_receipt("R3", project_dir=project, root=root, repo=root)
    monkeypatch.setenv("EXPKIT_REQUIRE_AUDIT", "0")
    (project / "project.toml").write_text('require_audit = "true"\n')
    with pytest.raises(AuditError):
        require_receipt("R3", project_dir=project, root=root, repo=root)
