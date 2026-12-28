#!/usr/bin/env python3
"""Pre-flight readiness gate and mid-flight training health monitor (stdlib only)."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
NONFINITE_STRINGS = frozenset(
    {"nan", "+nan", "-nan", "inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"}
)
ENV_VAR_TOKEN_RE = re.compile(r"\$[A-Za-z_]|\$\{|%[^%]+%")
WIN_ABS_RE = re.compile(r"^([A-Za-z]):/(.*)$")
WIN_DRIVE_REL_RE = re.compile(r"^[A-Za-z]:(?!/)")
EPHEMERAL_POSIX_ROOTS = (
    ("/", "tmp"),
    ("/", "var", "tmp"),
    ("/", "dev", "shm"),
    ("/", "scratch"),
    ("/", "private", "tmp"),
    ("/", "private", "var", "tmp"),
)


def _is_link_or_reparse(path: Path) -> bool:
    isj = getattr(os.path, "isjunction", None)
    if path.is_symlink() or (isj is not None and isj(path)):
        return True
    try:
        return bool(getattr(os.lstat(path), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False


def _no_dups(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate JSON key: {k!r}")
        out[k] = v
    return out


def _load_strict_json(path: Path) -> dict[str, object]:
    if not os.path.lexists(path):
        raise ValueError(f"missing JSON file: {path}")
    if _is_link_or_reparse(path):
        raise ValueError(f"link or reparse point rejected: {path}")
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"not a regular file: {path}")
    if st.st_nlink != 1:
        raise ValueError(f"hardlinked file rejected (st_nlink={st.st_nlink}): {path}")
    raw = path.read_bytes().decode("utf-8")
    data = json.loads(raw, object_pairs_hook=_no_dups)
    if not isinstance(data, dict):
        raise TypeError(f"JSON root must be an object: {path}")
    return data


def _norm_abs_parts(raw: str, *, allow_backslash: bool = False) -> tuple[str, ...] | None:
    if not isinstance(raw, str) or not raw or "\x00" in raw or "~" in raw:
        return None
    if ENV_VAR_TOKEN_RE.search(raw):
        return None
    p = raw.replace("\\", "/") if allow_backslash else raw
    if not allow_backslash and "\\" in p:
        return None
    if WIN_DRIVE_REL_RE.match(p):
        return None
    if p.startswith("//"):
        return None
    m = WIN_ABS_RE.match(p)
    if m:
        root_tok = f"{m.group(1).casefold()}:"
        rest = m.group(2).removesuffix("/")
        if rest == "":
            return (root_tok,)
        segs = rest.split("/")
        if any(seg in ("", ".", "..") for seg in segs):
            return None
        return (root_tok, *(seg.casefold() for seg in segs))
    if p.startswith("/"):
        rest = p[1:].removesuffix("/")
        if rest == "":
            return ("/",)
        segs = rest.split("/")
        if any(seg in ("", ".", "..") for seg in segs):
            return None
        return ("/", *(seg.casefold() for seg in segs))
    return None


def _is_prefix_tuple(parts: tuple[str, ...], prefix: tuple[str, ...]) -> bool:
    return len(parts) >= len(prefix) and parts[: len(prefix)] == prefix


def _is_unsafe_output_dir(path_str: str) -> bool:
    parts = _norm_abs_parts(path_str, allow_backslash=False)
    if parts is None:
        return True
    if parts[0] == "/":
        for root in EPHEMERAL_POSIX_ROOTS:
            if _is_prefix_tuple(parts, root):
                return True
    else:
        drive = parts[0]
        if _is_prefix_tuple(parts, (drive, "temp")) or _is_prefix_tuple(parts, (drive, "windows", "temp")):
            return True
    for env_key in ("TMPDIR", "SCRATCH_DIR", "TEMP", "TMP"):
        env_val = os.environ.get(env_key, "").strip()
        if not env_val:
            continue
        env_parts = _norm_abs_parts(env_val, allow_backslash=True)
        if env_parts is not None and len(env_parts) >= 2 and _is_prefix_tuple(parts, env_parts):
            return True
    return False


def _is_finite_num(val: object) -> bool:
    return type(val) in (int, float) and math.isfinite(float(val))


def _req_nonneg_int(data: dict[str, object], key: str) -> int:
    val = data.get(key)
    if type(val) is not int or val < 0:
        raise ValueError(f"field '{key}' must be an int >= 0")
    return val


def _req_finite_float(
    data: dict[str, object],
    key: str,
    *,
    gt: float | None = None,
    ge: float | None = None,
    le: float | None = None,
) -> float:
    val = data.get(key)
    if not _is_finite_num(val):
        raise ValueError(f"field '{key}' must be a finite number")
    num = float(val)
    if gt is not None and not (num > gt):
        raise ValueError(f"field '{key}' must be > {gt}")
    if ge is not None and not (num >= ge):
        raise ValueError(f"field '{key}' must be >= {ge}")
    if le is not None and not (num <= le):
        raise ValueError(f"field '{key}' must be <= {le}")
    return num


def _req_str(data: dict[str, object], key: str, pattern: re.Pattern[str] | None = None) -> str:
    val = data.get(key)
    if not isinstance(val, str) or not val:
        raise ValueError(f"field '{key}' must be a non-empty string")
    if pattern is not None and pattern.fullmatch(val) is None:
        raise ValueError(f"field '{key}' has invalid format")
    return val


def _validate_health(data: dict[str, object]) -> dict[str, object]:
    if data.get("schema") != "training_health_v1":
        raise ValueError("health schema must equal 'training_health_v1'")
    out: dict[str, object] = {
        "schema": "training_health_v1",
        "run_id": _req_str(data, "run_id", RUN_ID_RE),
        "recipe_sha256": _req_str(data, "recipe_sha256", SHA256_HEX_RE),
        "output_dir": _req_str(data, "output_dir"),
    }
    for key in (
        "step",
        "nonfinite_steps_total",
        "nonfinite_consec_steps",
        "spike_persist_steps",
        "spike_count_1k",
        "grad_spike_consec_steps",
        "resume_count",
    ):
        out[key] = _req_nonneg_int(data, key)
    for key in ("step_ms_p50", "est_ckpt_gb", "ckpt_interval_sec"):
        out[key] = _req_finite_float(data, key, gt=0.0)
    for key in ("data_wait_frac", "goodput_frac"):
        out[key] = _req_finite_float(data, key, ge=0.0, le=1.0)
    for key in ("loss_mad", "grad_norm_curr", "grad_norm_p95", "scratch_free_gb", "ckpt_age_sec"):
        out[key] = _req_finite_float(data, key, ge=0.0)
    out["loss_median"] = _req_finite_float(data, "loss_median")

    loss_curr = data.get("loss_curr")
    if type(loss_curr) in (int, float):
        out["loss_curr_nonfinite"] = not math.isfinite(float(loss_curr))
        out["loss_curr"] = float(loss_curr)
    elif type(loss_curr) is str and loss_curr.casefold() in NONFINITE_STRINGS:
        out["loss_curr_nonfinite"] = True
        out["loss_curr"] = loss_curr
    else:
        raise ValueError("field 'loss_curr' must be a number or non-finite string sentinel")

    scaler = data.get("scaler_scale")
    if scaler is None:
        out["scaler_scale"] = None
    elif _is_finite_num(scaler) and float(scaler) >= 0.0:
        out["scaler_scale"] = float(scaler)
    else:
        raise ValueError("field 'scaler_scale' must be null or a finite number >= 0")
    return out


def _validate_baseline(data: dict[str, object]) -> dict[str, object]:
    if data.get("schema") != "preflight_baseline_v1":
        raise ValueError("baseline schema must equal 'preflight_baseline_v1'")
    return {
        "schema": "preflight_baseline_v1",
        "run_id": _req_str(data, "run_id", RUN_ID_RE),
        "recipe_sha256": _req_str(data, "recipe_sha256", SHA256_HEX_RE),
        "baseline_step_ms_p50": _req_finite_float(data, "baseline_step_ms_p50", gt=0.0),
        "output_dir": _req_str(data, "output_dir"),
    }


def _validate_parity(data: dict[str, object]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key in ("continuous_batch_ids", "resumed_batch_ids"):
        val = data.get(key)
        if not isinstance(val, list) or not val or not all(
            type(x) is int or (type(x) is str and bool(x)) for x in val
        ):
            raise ValueError(f"parity field '{key}' must be a non-empty list of ints or non-empty strings")
        out[key] = val
    for key in ("lr_abs_err", "loss_rel_err", "grad_norm_rel_err"):
        out[key] = _req_finite_float(data, key, ge=0.0)
    if "run_id" in data and data["run_id"] is not None:
        out["run_id"] = _req_str(data, "run_id", RUN_ID_RE)
    if "recipe_sha256" in data and data["recipe_sha256"] is not None:
        out["recipe_sha256"] = _req_str(data, "recipe_sha256", SHA256_HEX_RE)
    return out


def _atomic_write_json(target: Path, payload: dict[str, object]) -> None:
    if os.path.lexists(target):
        if _is_link_or_reparse(target):
            raise ValueError(f"refusing to overwrite link/reparse target: {target}")
        st = os.lstat(target)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink > 1:
            raise ValueError(f"refusing to overwrite non-regular or hardlinked target: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    body = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".fg_tmp_", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(body)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _parse_finite_float(raw: str, name: str) -> float:
    try:
        val = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a finite float") from exc
    if not math.isfinite(val):
        raise ValueError(f"{name} must be finite")
    return val


def _run_preflight(args: argparse.Namespace) -> int:
    if not args.out_baseline:
        print("SCHEMA_ERROR: --out-baseline is required for --mode preflight", file=sys.stderr)
        return 2
    try:
        min_scratch_gb = _parse_finite_float(args.min_scratch_gb, "--min-scratch-gb")
        max_data_wait = _parse_finite_float(args.max_data_wait, "--max-data-wait")
        parity_tol = _parse_finite_float(args.parity_tol, "--parity-tol")
        if min_scratch_gb <= 0.0:
            raise ValueError("--min-scratch-gb must be > 0")
        if not (0.0 < max_data_wait <= 1.0):
            raise ValueError("--max-data-wait must be in (0, 1]")
        if parity_tol < 0.0:
            raise ValueError("--parity-tol must be >= 0")
        health = _validate_health(_load_strict_json(Path(args.health)))
        parity = None
        if args.resume_parity_json:
            parity = _validate_parity(_load_strict_json(Path(args.resume_parity_json)))
    except (OSError, ValueError, TypeError) as exc:
        print(f"SCHEMA_ERROR: {exc}", file=sys.stderr)
        return 2

    failures: list[str] = []
    # Gate 1: Storage
    if _is_unsafe_output_dir(str(health["output_dir"])):
        failures.append("GATE1_UNSAFE_OUTPUT_DIR")
    min_req_scratch = max(min_scratch_gb, 3.0 * float(health["est_ckpt_gb"]))
    if float(health["scratch_free_gb"]) < min_req_scratch:
        failures.append(f"GATE1_LOW_SCRATCH ({health['scratch_free_gb']} < {min_req_scratch})")
    # Gate 2: Throughput
    if float(health["data_wait_frac"]) > max_data_wait:
        failures.append(f"GATE2_HIGH_DATA_WAIT ({health['data_wait_frac']} > {max_data_wait})")
    # Gate 3: Numeric
    scaler = health["scaler_scale"]
    if (
        bool(health["loss_curr_nonfinite"])
        or int(health["nonfinite_steps_total"]) != 0
        or int(health["nonfinite_consec_steps"]) != 0
        or (scaler is not None and float(scaler) <= 1.0)
    ):
        failures.append("GATE3_NUMERIC_UNHEALTHY")
    # Gate 4: Resume parity
    if parity is not None:
        if parity["continuous_batch_ids"] != parity["resumed_batch_ids"]:
            failures.append("GATE4_BATCH_ID_MISMATCH")
        if float(parity["lr_abs_err"]) > 1e-12:
            failures.append("GATE4_LR_ERR")
        if float(parity["loss_rel_err"]) > parity_tol:
            failures.append("GATE4_LOSS_ERR")
        if float(parity["grad_norm_rel_err"]) > parity_tol:
            failures.append("GATE4_GRAD_NORM_ERR")
        if "run_id" in parity and parity["run_id"] != health["run_id"]:
            failures.append("GATE4_RUN_ID_MISMATCH")
        if "recipe_sha256" in parity and parity["recipe_sha256"] != health["recipe_sha256"]:
            failures.append("GATE4_RECIPE_SHA_MISMATCH")

    if failures:
        print("PREFLIGHT_FAIL")
        for f in failures[:12]:
            print(f"- {f}")
        return 1

    baseline = {
        "schema": "preflight_baseline_v1",
        "run_id": health["run_id"],
        "recipe_sha256": health["recipe_sha256"],
        "baseline_step_ms_p50": health["step_ms_p50"],
        "output_dir": health["output_dir"],
    }
    try:
        _atomic_write_json(Path(args.out_baseline), baseline)
    except (OSError, ValueError) as exc:
        print(f"SCHEMA_ERROR: {exc}", file=sys.stderr)
        return 2
    print(f"PREFLIGHT_PASS: run_id={health['run_id']} baseline_step_ms_p50={health['step_ms_p50']}")
    return 0


def _run_monitor(args: argparse.Namespace) -> int:
    if not args.baseline:
        print("SCHEMA_ERROR: --baseline is required for --mode monitor", file=sys.stderr)
        return 2
    try:
        if re.fullmatch(r"[0-9]+", args.max_resumes) is None:
            raise ValueError("--max-resumes must be an integer >= 0")
        max_resumes = int(args.max_resumes)
        health = _validate_health(_load_strict_json(Path(args.health)))
        baseline = _validate_baseline(_load_strict_json(Path(args.baseline)))
        if health["run_id"] != baseline["run_id"]:
            raise ValueError("run_id mismatch between health and baseline")
    except (OSError, ValueError, TypeError) as exc:
        print(f"SCHEMA_ERROR: {exc}", file=sys.stderr)
        return 2

    loss_nonfinite = bool(health["loss_curr_nonfinite"])
    severe = False
    moderate = False
    if not loss_nonfinite:
        loss_curr = float(health["loss_curr"])
        loss_med = float(health["loss_median"])
        loss_mad = float(health["loss_mad"])
        z = (loss_curr - loss_med) / (1.4826 * loss_mad + 1e-8)
        r = (loss_curr / loss_med) if loss_med > 1e-8 else None
        severe = (r is not None and r >= 5.0) or z >= 10.0
        moderate = (r is not None and r >= 1.5) or z >= 5.0

    step_ratio = float(health["step_ms_p50"]) / float(baseline["baseline_step_ms_p50"])
    scaler = health["scaler_scale"]

    codes_30: list[str] = []
    if health["recipe_sha256"] != baseline["recipe_sha256"]:
        codes_30.append("RECIPE_DRIFT_ON_RESUME")
    if int(health["resume_count"]) > max_resumes:
        codes_30.append("MAX_RESUMES_EXCEEDED")
    if loss_nonfinite or int(health["nonfinite_consec_steps"]) >= 3:
        codes_30.append("NONFINITE_LOSS_ABORT")
    if (not loss_nonfinite) and severe and int(health["spike_persist_steps"]) >= 10:
        codes_30.append("SEVERE_SPIKE_ABORT")
    if scaler is not None and float(scaler) <= 1.0:
        codes_30.append("SCALER_COLLAPSE_ABORT")
    if float(health["ckpt_age_sec"]) > max(3.0 * float(health["ckpt_interval_sec"]), 1800.0):
        codes_30.append("STALE_HEARTBEAT_ABORT")

    codes_20: list[str] = []
    if (not loss_nonfinite and moderate and int(health["spike_persist_steps"]) >= 20) or int(
        health["spike_count_1k"]
    ) >= 3:
        codes_20.append("LOSS_SPIKE_TRIAGE")
    if (
        float(health["grad_norm_p95"]) > 0.0
        and float(health["grad_norm_curr"]) > 10.0 * float(health["grad_norm_p95"])
        and int(health["grad_spike_consec_steps"]) >= 5
    ):
        codes_20.append("GRAD_EXPLOSION_TRIAGE")
    if step_ratio > 2.0 or float(health["goodput_frac"]) < 0.65:
        codes_20.append("SLOWDOWN_TRIAGE")
    if float(health["scratch_free_gb"]) < 2.0 * float(health["est_ckpt_gb"]) or _is_unsafe_output_dir(
        str(health["output_dir"])
    ):
        codes_20.append("DISK_HEADROOM_TRIAGE")

    codes_10: list[str] = []
    if (not loss_nonfinite) and moderate and int(health["spike_persist_steps"]) < 20:
        codes_10.append("TRANSIENT_SPIKE_WARN")
    if (1.5 < step_ratio <= 2.0) or float(health["data_wait_frac"]) > 0.30:
        codes_10.append("SLOWDOWN_WARN")

    if codes_30:
        rc, tier, codes = 30, "HARD_ABORT_OR_INVALIDATED", codes_30
    elif codes_20:
        rc, tier, codes = 20, "TRIAGE_REQUIRED", codes_20
    elif codes_10:
        rc, tier, codes = 10, "WARN_WATCH", codes_10
    else:
        rc, tier, codes = 0, "HEALTHY", ["HEALTHY"]

    print(f"TIER={tier} EXIT={rc} TOP_CODE={codes[0]}")
    print(f"run_id={health['run_id']} step={health['step']} step_ratio={step_ratio:.2f}")
    if len(codes) > 1:
        print(f"codes={','.join(codes[:10])}")
    return rc


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["preflight", "monitor"], required=True)
    parser.add_argument("--health", required=True)
    parser.add_argument("--out-baseline", default=None)
    parser.add_argument("--baseline", default=None)
    parser.add_argument("--min-scratch-gb", default="50.0")
    parser.add_argument("--max-data-wait", default="0.30")
    parser.add_argument("--resume-parity-json", default=None)
    parser.add_argument("--parity-tol", default="1e-6")
    parser.add_argument("--max-resumes", default="3")
    args = parser.parse_args()
    if args.mode == "preflight":
        return _run_preflight(args)
    return _run_monitor(args)


if __name__ == "__main__":
    raise SystemExit(main())
