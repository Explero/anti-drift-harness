import subprocess
import sys


def test_runner_reports_missing_run_manifest(tmp_path):
    missing_run = tmp_path / "missing-run"
    result = subprocess.run(
        [sys.executable, "-m", "expkit.runner", str(missing_run)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2
    assert result.stderr.startswith("expkit: error:")
    assert "manifest.json" in result.stderr
    assert "Traceback" not in result.stderr
