from pathlib import Path

import pytest

from expkit.common import DEFAULT_RECORDS_ROOT, DEFAULT_RUNS_ROOT


@pytest.fixture(autouse=True)
def isolate_expkit_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(tmp_path / "runs"))
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(tmp_path / "records"))
    monkeypatch.setenv("TS_SOCKET", str(tmp_path / "expkit.socket"))
    monkeypatch.delenv("EXPKIT_AGENT", raising=False)


@pytest.fixture(scope="session", autouse=True)
def prevent_real_data_root_pollution():
    protected_roots = (
        Path(DEFAULT_RUNS_ROOT),
        Path(DEFAULT_RECORDS_ROOT),
    )
    initial_entries = {
        root: (set(root.iterdir()) if root.exists() else set()) for root in protected_roots
    }
    yield
    added_entries = {
        root: ((set(root.iterdir()) if root.exists() else set()) - entries)
        for root, entries in initial_entries.items()
    }
    changes = []
    for root, entries in added_entries.items():
        if entries:
            changes.append(f"{root}: {sorted(map(str, entries))}")
    if changes:
        pytest.fail("Tests added entries to protected data roots: " + "; ".join(changes))
