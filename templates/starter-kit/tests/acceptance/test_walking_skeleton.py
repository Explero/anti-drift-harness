"""Walking-skeleton acceptance check (stdlib unittest, zero bare assert)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SRC_DIR = str(Path(__file__).resolve().parents[2] / "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import app


class TestWalkingSkeleton(unittest.TestCase):
    def test_healthcheck_returns_ok(self) -> None:
        result = app.healthcheck()
        if result != "ok":
            raise AssertionError(f"expected 'ok', got {result!r}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
