from pathlib import Path

from expkit.common import DEFAULT_RECORDS_ROOT, DEFAULT_RUNS_ROOT


def test_expkit_roots_use_test_temporary_directory(tmp_path):
    import os

    runs_root = Path(os.environ["EXPKIT_RUNS_ROOT"]).resolve()
    records_root = Path(os.environ["EXPKIT_RECORDS_ROOT"]).resolve()

    assert runs_root.is_relative_to(tmp_path.resolve())
    assert records_root.is_relative_to(tmp_path.resolve())
    assert runs_root != Path(DEFAULT_RUNS_ROOT).resolve()
    assert records_root != Path(DEFAULT_RECORDS_ROOT).resolve()
