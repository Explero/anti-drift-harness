import tomllib
from pathlib import Path


def test_ruff_keeps_default_rules_and_bans_nan_to_num():
    config = tomllib.loads(Path("pyproject.toml").read_text())
    ruff = config["tool"]["ruff"]
    lint = ruff["lint"]

    assert ruff["line-length"] == 100
    assert "E501" in lint["extend-select"]

    assert "select" not in lint
    assert set(lint["extend-select"]) >= {"BLE001", "E722", "S110", "TID251"}
    assert set(lint["flake8-tidy-imports"]["banned-api"]) == {
        "numpy.nan_to_num",
        "torch.nan_to_num",
    }
