"""RED-first tests for anti-drift-harness v3.3.4 Module 5B & 5C: Flight Guard (T12)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
SCRIPT = REPO / "skills" / "gemini" / "flight-guard" / "scripts" / "check_training_health.py"
SKILL_MD = REPO / "skills" / "gemini" / "flight-guard" / "SKILL.md"
ML_CHEM = REPO / "skills" / "gemini" / "redteam" / "profiles" / "ml-chem.md"
SHA_A = "a" * 64
SHA_B = "b" * 64


def _base_health(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "schema": "training_health_v1",
        "run_id": "run_001",
        "recipe_sha256": SHA_A,
        "output_dir": "/data/exp/run_001",
        "step": 100,
        "step_ms_p50": 100.0,
        "data_wait_frac": 0.10,
        "goodput_frac": 0.90,
        "loss_curr": 1.0,
        "loss_median": 1.0,
        "loss_mad": 0.1,
        "nonfinite_steps_total": 0,
        "nonfinite_consec_steps": 0,
        "spike_persist_steps": 0,
        "spike_count_1k": 0,
        "grad_norm_curr": 1.0,
        "grad_norm_p95": 1.5,
        "grad_spike_consec_steps": 0,
        "scaler_scale": 1024.0,
        "scratch_free_gb": 200.0,
        "est_ckpt_gb": 10.0,
        "ckpt_age_sec": 60.0,
        "ckpt_interval_sec": 300.0,
        "resume_count": 0,
    }
    data.update(overrides)
    return data


def _base_parity(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "continuous_batch_ids": ["b1", "b2"],
        "resumed_batch_ids": ["b1", "b2"],
        "lr_abs_err": 0.0,
        "loss_rel_err": 1e-8,
        "grad_norm_rel_err": 1e-8,
    }
    data.update(overrides)
    return data


def _run_fg(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-O", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


class TestCheckTrainingHealth(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def _write(self, name: str, payload: object) -> Path:
        p = self.tmp / name
        if isinstance(payload, str):
            p.write_text(payload, encoding="utf-8", newline="\n")
        else:
            p.write_text(json.dumps(payload), encoding="utf-8", newline="\n")
        return p

    def test_t12_preflight_gates_and_atomic_baseline(self) -> None:
        self.assertTrue(SCRIPT.is_file(), f"Missing {SCRIPT}")
        # /tmpfs_archive must PASS (not confused with /tmp)
        health = self._write("h.json", _base_health(output_dir="/tmpfs_archive/run_001"))
        parity = self._write("p.json", _base_parity())
        out_b = self.tmp / "baseline.json"
        res = _run_fg(
            "--mode",
            "preflight",
            "--health",
            str(health),
            "--out-baseline",
            str(out_b),
            "--resume-parity-json",
            str(parity),
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        baseline = json.loads(out_b.read_text(encoding="utf-8"))
        self.assertEqual(baseline["schema"], "preflight_baseline_v1")
        self.assertEqual(baseline["run_id"], "run_001")

        # Gate failures return 1 and MUST NOT write out_baseline
        gate_fails = [
            ("ephemeral_tmp", _base_health(output_dir="/tmp/run_001"), None),
            ("ephemeral_win_temp", _base_health(output_dir="C:/Windows/Temp/run"), None),
            ("low_scratch", _base_health(scratch_free_gb=20.0, est_ckpt_gb=10.0), None),
            ("high_data_wait", _base_health(data_wait_frac=0.5), None),
            ("scaler_one", _base_health(scaler_scale=1.0), None),
            ("nan_str_loss", _base_health(loss_curr="NaN"), None),
            ("parity_batch_mismatch", _base_health(), _base_parity(resumed_batch_ids=["b1", "b3"])),
            ("parity_loss_err", _base_health(), _base_parity(loss_rel_err=1e-2)),
        ]
        for label, h_data, p_data in gate_fails:
            with self.subTest(case=label):
                hp = self._write(f"h_{label}.json", h_data)
                bp = self.tmp / f"b_{label}.json"
                argv = ["--mode", "preflight", "--health", str(hp), "--out-baseline", str(bp)]
                if p_data is not None:
                    pp = self._write(f"p_{label}.json", p_data)
                    argv.extend(["--resume-parity-json", str(pp)])
                r = _run_fg(*argv)
                self.assertEqual(r.returncode, 1, (label, r.stdout, r.stderr))
                self.assertFalse(bp.exists(), f"{label} must not write baseline")

        # Schema & CLI bound failures return 2
        bad_cli = _run_fg(
            "--mode",
            "preflight",
            "--health",
            str(health),
            "--out-baseline",
            str(self.tmp / "b_inf.json"),
            "--parity-tol",
            "inf",
        )
        self.assertEqual(bad_cli.returncode, 2, bad_cli.stderr)

        bad_parity = self._write("p_bad.json", _base_parity(continuous_batch_ids=[]))
        r_bp = _run_fg(
            "--mode",
            "preflight",
            "--health",
            str(health),
            "--out-baseline",
            str(self.tmp / "b_bp.json"),
            "--resume-parity-json",
            str(bad_parity),
        )
        self.assertEqual(r_bp.returncode, 2, r_bp.stderr)

        # Integer batch IDs pass, boolean batch IDs fail schema (exit 2)
        int_parity = self._write("p_int.json", _base_parity(continuous_batch_ids=[1, 2], resumed_batch_ids=[1, 2]))
        r_int = _run_fg(
            "--mode",
            "preflight",
            "--health",
            str(health),
            "--out-baseline",
            str(self.tmp / "b_int.json"),
            "--resume-parity-json",
            str(int_parity),
        )
        self.assertEqual(r_int.returncode, 0, r_int.stderr)
        bool_parity = self._write("p_bool.json", _base_parity(continuous_batch_ids=[True], resumed_batch_ids=[True]))
        r_bool = _run_fg(
            "--mode",
            "preflight",
            "--health",
            str(health),
            "--out-baseline",
            str(self.tmp / "b_bool.json"),
            "--resume-parity-json",
            str(bool_parity),
        )
        self.assertEqual(r_bool.returncode, 2, r_bool.stderr)

        # Hardlinked input rejected with exit 2
        hl_in = self.tmp / "hl_in.json"
        os.link(health, hl_in)
        r_hl = _run_fg("--mode", "preflight", "--health", str(hl_in), "--out-baseline", str(self.tmp / "b_hl.json"))
        self.assertEqual(r_hl.returncode, 2, r_hl.stderr)

    def test_t12_monitor_tiers_and_negative_loss_spikes(self) -> None:
        self.assertTrue(SCRIPT.is_file(), f"Missing {SCRIPT}")
        baseline = self._write(
            "baseline.json",
            {
                "schema": "preflight_baseline_v1",
                "run_id": "run_001",
                "recipe_sha256": SHA_A,
                "baseline_step_ms_p50": 100.0,
                "output_dir": "/data/exp/run_001",
            },
        )
        cases = [
            ("healthy", _base_health(), 0, "HEALTHY"),
            ("warn_persist_19", _base_health(loss_curr=2.0, spike_persist_steps=19), 10, "TRANSIENT_SPIKE_WARN"),
            ("triage_persist_20", _base_health(loss_curr=2.0, spike_persist_steps=20), 20, "LOSS_SPIKE_TRIAGE"),
            (
                "neg_loss_spike_triage",
                _base_health(loss_median=-10.0, loss_mad=0.1, loss_curr=-9.0, spike_persist_steps=20),
                20,
                "LOSS_SPIKE_TRIAGE",
            ),
            (
                "neg_loss_severe_abort",
                _base_health(loss_median=-10.0, loss_mad=0.1, loss_curr=-8.0, spike_persist_steps=10),
                30,
                "SEVERE_SPIKE_ABORT",
            ),
            ("slowdown_warn", _base_health(step_ms_p50=170.0), 10, "SLOWDOWN_WARN"),
            ("slowdown_triage", _base_health(step_ms_p50=250.0), 20, "SLOWDOWN_TRIAGE"),
            ("disk_triage", _base_health(output_dir="/tmp/run_001"), 20, "DISK_HEADROOM_TRIAGE"),
            ("recipe_drift_abort", _base_health(recipe_sha256=SHA_B), 30, "RECIPE_DRIFT_ON_RESUME"),
            ("nan_str_short_circuit", _base_health(loss_curr="-infinity", spike_persist_steps=25), 30, "NONFINITE_LOSS_ABORT"),
            ("scaler_abort", _base_health(scaler_scale=0.5), 30, "SCALER_COLLAPSE_ABORT"),
            ("stale_heartbeat_abort", _base_health(ckpt_age_sec=2000.0, ckpt_interval_sec=300.0), 30, "STALE_HEARTBEAT_ABORT"),
            ("run_id_mismatch", _base_health(run_id="other_run"), 2, ""),
        ]
        for label, h_data, expected_rc, expected_code in cases:
            with self.subTest(case=label):
                hp = self._write(f"m_{label}.json", h_data)
                r = _run_fg("--mode", "monitor", "--health", str(hp), "--baseline", str(baseline))
                self.assertEqual(r.returncode, expected_rc, (label, r.stdout, r.stderr))
                if expected_rc != 2:
                    self.assertLess(len(r.stdout.splitlines()), 15, r.stdout)
                    self.assertIn(expected_code, r.stdout)

    def test_t12_skill_and_ml_chem_r3_lock(self) -> None:
        text = SKILL_MD.read_text(encoding="utf-8")
        self.assertLessEqual(len(text), 3000)
        self.assertIn("disable-model-invocation: true", text)
        self.assertFalse(text.startswith("\ufeff"))
        self.assertNotIn("\r", text)

        ml = ML_CHEM.read_text(encoding="utf-8")
        self.assertIn("## 3. Training Pre-Flight & Mid-Flight Incident Audit", ml)
        r3_section = ml.split("### R3 ", 1)[1].split("### R4 ", 1)[0]
        header = (
            "| Spec Item | Master Plan / Phase Contract Requirement | Production Source (file:line) | "
            "Measured Runtime Value | Parity Verdict |"
        )
        _, table = r3_section.split(header, 1)
        rows = [ln for ln in table.splitlines() if ln.startswith("|")][1:]
        self.assertEqual(len(rows), 6)


if __name__ == "__main__":
    unittest.main(verbosity=2)
