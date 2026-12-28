#!/usr/bin/env python3
"""Pre-flight readiness gate, early crystal-ball check, and mid-flight health monitor (stdlib only)."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import stat
import subprocess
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
GIT_STRIP_ENV = frozenset(
    {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
        "GIT_NAMESPACE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    }
)
GIT_IDENTITY_ENV = frozenset(
    {"GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"}
)
BASELINE_V1_KEYS = frozenset(
    {"schema", "run_id", "recipe_sha256", "baseline_step_ms_p50", "output_dir"}
)
BASELINE_V2_EXTRA_KEYS = frozenset({"health_schema", "probes_sha256"})
SCHEMAS_V2_PATH = Path(__file__).resolve().parents[1] / "references" / "SCHEMAS_V2.json"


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


def _reject_nonfinite(token: str) -> object:
    raise ValueError(f"non-finite JSON constant rejected: {token}")


def _read_regular_bytes(path: Path) -> bytes:
    if not os.path.lexists(path):
        raise ValueError(f"missing JSON file: {path}")
    if _is_link_or_reparse(path):
        raise ValueError(f"link or reparse point rejected: {path}")
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"not a regular file: {path}")
    if st.st_nlink != 1:
        raise ValueError(f"hardlinked file rejected (st_nlink={st.st_nlink}): {path}")
    return path.read_bytes()


def _load_strict_json_any(path: Path) -> object:
    raw_bytes = _read_regular_bytes(path)
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        raise ValueError(f"UTF-8 BOM rejected: {path}")
    raw = raw_bytes.decode("utf-8")
    return json.loads(raw, object_pairs_hook=_no_dups, parse_constant=_reject_nonfinite)


def _load_strict_json(path: Path) -> dict[str, object]:
    data = _load_strict_json_any(path)
    if not isinstance(data, dict):
        raise TypeError(f"JSON root must be an object: {path}")
    return data


def _load_strict_jsonl(path: Path) -> list[dict[str, object]]:
    raw_bytes = _read_regular_bytes(path)
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        raise ValueError(f"UTF-8 BOM rejected in JSONL: {path}")
    text = raw_bytes.decode("utf-8")
    if not text:
        return []
    rows: list[dict[str, object]] = []
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        if not raw_line.strip():
            raise ValueError(f"blank line forbidden in strict JSONL line {line_no}: {path}")
        obj = json.loads(raw_line, object_pairs_hook=_no_dups, parse_constant=_reject_nonfinite)
        if not isinstance(obj, dict):
            raise TypeError(f"JSONL line {line_no} must be a JSON object: {path}")
        rows.append(obj)
    return rows


def _load_schemas_v2() -> dict[str, object]:
    data = _load_strict_json(SCHEMAS_V2_PATH)
    if data.get("schema_version") != "schemas_v2":
        raise ValueError("invalid SCHEMAS_V2.json schema_version")
    return data


def _run_git_ro(cwd: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in GIT_STRIP_ENV and (k not in GIT_IDENTITY_ENV or v.strip())
    }
    return subprocess.run(
        ["git", "-c", "core.hooksPath=", "--no-replace-objects", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        check=False,
    )


def _lf_sha256(raw: bytes) -> str:
    return hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()


def _load_locked_contract(path: Path) -> dict[str, object]:
    """Validate a locked v2 contract.json bound to the baseline/* Git tag."""
    schemas = _load_schemas_v2()
    cspec = schemas["contract_v2"]
    if not isinstance(cspec, dict):
        raise TypeError("CONTRACT_UNLOCKED_OR_DRIFTED: invalid contract_v2 schema")
    raw_bytes = _read_regular_bytes(path)
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        raise ValueError("CONTRACT_UNLOCKED_OR_DRIFTED: UTF-8 BOM rejected")
    data = json.loads(
        raw_bytes.decode("utf-8"),
        object_pairs_hook=_no_dups,
        parse_constant=_reject_nonfinite,
    )
    if not isinstance(data, dict):
        raise TypeError("CONTRACT_UNLOCKED_OR_DRIFTED: contract must be a JSON object")

    rc_top = _run_git_ro(path.parent, "rev-parse", "--show-toplevel")
    if rc_top.returncode != 0 or not rc_top.stdout.strip():
        raise ValueError("CONTRACT_UNLOCKED_OR_DRIFTED: contract is not inside a Git repository")
    git_root = Path(rc_top.stdout.decode("utf-8", errors="replace").strip())
    expected_path = os.path.normcase(os.path.realpath(git_root / "contract.json"))
    actual_path = os.path.normcase(os.path.realpath(path))
    if actual_path != expected_path:
        raise ValueError("CONTRACT_UNLOCKED_OR_DRIFTED: contract path must equal <git_root>/contract.json")

    if data.get("locked") is not True:
        raise ValueError("CONTRACT_UNLOCKED_OR_DRIFTED: contract locked must be true")

    req_keys = cspec.get("required_v2_keys", [])
    if isinstance(req_keys, list):
        for key in req_keys:
            if key not in data or data[key] is None:
                raise ValueError(f"CONTRACT_UNLOCKED_OR_DRIFTED: required v2 key '{key}' is missing or null")

    tag_glob = str(cspec.get("locked_tag_glob", "baseline/*"))
    rc_tag = _run_git_ro(git_root, "describe", "--tags", "--abbrev=0", "--match", tag_glob, "HEAD")
    tag = rc_tag.stdout.decode("utf-8", errors="replace").strip()
    if rc_tag.returncode != 0 or not tag:
        raise ValueError("CONTRACT_UNLOCKED_OR_DRIFTED: missing baseline/* tag on HEAD lineage")

    rc_blob = _run_git_ro(git_root, "show", f"{tag}:contract.json")
    if rc_blob.returncode != 0:
        raise ValueError(f"CONTRACT_UNLOCKED_OR_DRIFTED: tag '{tag}' missing contract.json")
    if _lf_sha256(raw_bytes) != _lf_sha256(rc_blob.stdout):
        raise ValueError(f"CONTRACT_UNLOCKED_OR_DRIFTED: contract.json drifted from tag '{tag}'")
    return data


def _validate_pi_ceilings(contract: dict[str, object], schemas: dict[str, object]) -> tuple[float, int]:
    cspec = schemas["contract_v2"]
    ceilings = cspec["pi_ceilings"]  # type: ignore[index]
    fb_max = float(ceilings["fork_budget_pct_max"])
    rq_min = int(ceilings["rollback_quota_min"])
    rq_max = int(ceilings["rollback_quota_max"])
    fb = contract.get("fork_budget_pct")
    if not _is_finite_num(fb) or not (0.0 < float(fb) <= fb_max):
        raise ValueError(f"fork_budget_pct must be in (0, {fb_max}]")
    sp = contract.get("spike_policy")
    if not isinstance(sp, dict):
        raise TypeError("spike_policy must be an object")
    rq = sp.get("rollback_quota")
    if type(rq) is not int or not (rq_min <= rq <= rq_max):
        raise ValueError(f"spike_policy.rollback_quota must be int in [{rq_min}, {rq_max}]")
    return float(fb), rq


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


def _is_na_obj(val: object) -> bool:
    return isinstance(val, dict) and val.get("applicable") is False


def _validate_na_obj(val: object, dotted_key: str, allowed_na: set[str]) -> bool:
    """Return True if val is a valid allowed N/A object, False if non-dict normal value; raise on illegal N/A."""
    if not isinstance(val, dict):
        return False
    if set(val.keys()) != {"applicable", "na_reason"} or val.get("applicable") is not False:
        raise ValueError(f"invalid N/A object for '{dotted_key}'")
    reason = val.get("na_reason")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError(f"N/A na_reason must be non-empty string for '{dotted_key}'")
    if dotted_key not in allowed_na:
        raise ValueError(f"N/A not permitted for '{dotted_key}' under contract telemetry_profile")
    return True


def _validate_health(data: dict[str, object], *, allow_v2: bool = False) -> dict[str, object]:
    schema = data.get("schema")
    if not (schema == "training_health_v1" or (allow_v2 and schema == "training_health_v2")):
        raise ValueError("health schema must equal 'training_health_v1'")
    out: dict[str, object] = {
        "schema": schema,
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

    if schema == "training_health_v2":
        dyn = data.get("dynamics")
        if not isinstance(dyn, dict):
            raise ValueError("training_health_v2 requires 'dynamics' object")
        dm = data.get("domain_metrics")
        if not isinstance(dm, dict):
            raise ValueError("training_health_v2 requires 'domain_metrics' object")
        out["dynamics"] = dyn
        out["domain_metrics"] = dm
    return out


def _validate_baseline(data: dict[str, object]) -> dict[str, object]:
    if data.get("schema") != "preflight_baseline_v1":
        raise ValueError("baseline schema must equal 'preflight_baseline_v1'")
    extra_keys = set(data.keys()) - BASELINE_V1_KEYS
    if extra_keys and extra_keys != BASELINE_V2_EXTRA_KEYS:
        raise ValueError(f"baseline contains disallowed keys: {sorted(extra_keys)}")
    out: dict[str, object] = {
        "schema": "preflight_baseline_v1",
        "run_id": _req_str(data, "run_id", RUN_ID_RE),
        "recipe_sha256": _req_str(data, "recipe_sha256", SHA256_HEX_RE),
        "baseline_step_ms_p50": _req_finite_float(data, "baseline_step_ms_p50", gt=0.0),
        "output_dir": _req_str(data, "output_dir"),
    }
    if extra_keys == BASELINE_V2_EXTRA_KEYS:
        if data.get("health_schema") != "training_health_v2":
            raise ValueError("baseline health_schema must equal 'training_health_v2'")
        out["health_schema"] = "training_health_v2"
        out["probes_sha256"] = _req_str(data, "probes_sha256", SHA256_HEX_RE)
    return out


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


def _cwd_has_v2_contract() -> bool:
    cwd_contract = Path.cwd() / "contract.json"
    if not os.path.lexists(cwd_contract):
        return False
    try:
        data = _load_strict_json(cwd_contract)
    except (OSError, ValueError, TypeError):
        return False
    return data.get("telemetry_profile") is not None


def _split_ge(split_level: str, contract_level: str, schemas: dict[str, object]) -> bool:
    sg = schemas["split_gate"]
    ge_map = sg["partial_order"]["ge_map"]  # type: ignore[index]
    if split_level not in ge_map or contract_level not in ge_map:
        return False
    return contract_level in ge_map[split_level]


def _check_preflight_probes_v2(
    probes: dict[str, object],
    health: dict[str, object],
    contract: dict[str, object],
    schemas: dict[str, object],
) -> list[str]:
    """Validate preflight_probes_v2 schema (raise ValueError -> 2) and return gate failure codes (-> 1)."""
    pspec = schemas["preflight_probes_v2"]
    if probes.get("schema") != "preflight_probes_v2":
        raise ValueError("probes schema must equal 'preflight_probes_v2'")
    for key in pspec["required_top_keys"]:  # type: ignore[index]
        if key not in probes:
            raise ValueError(f"probes missing required key '{key}'")
    probe_run_id = _req_str(probes, "run_id", RUN_ID_RE)
    probe_recipe = _req_str(probes, "recipe_sha256", SHA256_HEX_RE)

    profile = str(contract["telemetry_profile"])
    sym_group = str(contract["symmetry_group"])
    na_allowed_map = pspec["profile_na_allowed"]  # type: ignore[index]
    if profile not in na_allowed_map:
        raise ValueError(f"unknown telemetry_profile '{profile}'")
    allowed_na = set(na_allowed_map[profile])
    cons_spec = pspec["conservative_profiles"]  # type: ignore[index]
    cons_na_fields = {
        "a3_physics_symmetry.conservative_force_err",
        "a3_physics_symmetry.conservative_tol",
    }
    raw_req_cons = contract.get("require_conservative")
    if raw_req_cons is not None and type(raw_req_cons) is not bool:
        raise ValueError("contract.require_conservative must be bool")
    profile_allows_cons_na = cons_na_fields.issubset(allowed_na)
    require_conservative = (
        raw_req_cons is True
        or profile in set(cons_spec["telemetry_profiles"])
        or (sym_group in set(cons_spec["symmetry_groups"]) and not (profile == "flow_ts" and profile_allows_cons_na))
    )
    if require_conservative:
        allowed_na.difference_update(cons_na_fields)

    schema_tol_ceilings = pspec["tolerance_ceilings"]  # type: ignore[index]
    tol_ceilings = {k: float(v) for k, v in schema_tol_ceilings.items()}  # type: ignore[union-attr]
    contract_tols = contract.get("tolerance_ceilings")
    if contract_tols is not None:
        if not isinstance(contract_tols, dict):
            raise ValueError("contract.tolerance_ceilings must be an object")
        for tk, tv in contract_tols.items():
            if tk not in tol_ceilings:
                raise ValueError(f"unknown contract.tolerance_ceilings key '{tk}'")
            if not _is_finite_num(tv) or float(tv) <= 0.0:
                raise ValueError(f"contract.tolerance_ceilings.{tk} must be finite > 0")
            schema_ceil = tol_ceilings[tk]
            if float(tv) > schema_ceil:
                raise ValueError(
                    f"contract.tolerance_ceilings.{tk} ({float(tv)}) exceeds schema ceiling {schema_ceil}"
                )
            tol_ceilings[tk] = min(schema_ceil, float(tv))
    a4_thresh = pspec["a4_training_mechanics"]["thresholds"]  # type: ignore[index]

    for sec in ("a1_split_disjointness", "a2_data_conservation", "a3_physics_symmetry", "a4_training_mechanics"):
        sec_obj = probes.get(sec)
        if not isinstance(sec_obj, dict):
            raise TypeError(f"probes section '{sec}' must be an object")
        for req_k in pspec[sec]["required_keys"]:  # type: ignore[index]
            if req_k not in sec_obj:
                raise ValueError(f"probes '{sec}.{req_k}' is required")

    a1 = probes["a1_split_disjointness"]
    a2 = probes["a2_data_conservation"]
    a3 = probes["a3_physics_symmetry"]
    a4 = probes["a4_training_mechanics"]

    def _check_bool(sec_name: str, sec_dict: dict[str, object], key: str) -> bool | None:
        dotted = f"{sec_name}.{key}"
        val = sec_dict[key]
        if _validate_na_obj(val, dotted, allowed_na):
            return None
        if type(val) is not bool:
            raise ValueError(f"probes '{dotted}' must be bool")
        return val

    def _check_float(
        sec_name: str, sec_dict: dict[str, object], key: str, *, ceiling: float | None = None, ge: float | None = 0.0
    ) -> float | None:
        dotted = f"{sec_name}.{key}"
        val = sec_dict[key]
        if _validate_na_obj(val, dotted, allowed_na):
            return None
        if not _is_finite_num(val):
            raise ValueError(f"probes '{dotted}' must be a finite number")
        num = float(val)
        if ge is not None and num < ge:
            raise ValueError(f"probes '{dotted}' must be >= {ge}")
        if ceiling is not None and num > ceiling:
            raise ValueError(f"probes '{dotted}' ({num}) exceeds ceiling {ceiling}")
        return num

    def _check_nonneg_int(sec_name: str, sec_dict: dict[str, object], key: str) -> int | None:
        dotted = f"{sec_name}.{key}"
        val = sec_dict[key]
        if _validate_na_obj(val, dotted, allowed_na):
            return None
        if type(val) is not int or val < 0:
            raise ValueError(f"probes '{dotted}' must be int >= 0")
        return val

    # Validate schema/ceilings strictly before collecting gate failures
    a1_level = a1["split_level"]  # type: ignore[index]
    if not isinstance(a1_level, str) or a1_level not in schemas["split_gate"]["key_sets"]:  # type: ignore[index]
        raise ValueError(f"invalid a1_split_disjointness.split_level '{a1_level}'")
    a1_overlap = _check_nonneg_int("a1_split_disjointness", a1, "overlap_count")  # type: ignore[arg-type]

    n_in = _check_nonneg_int("a2_data_conservation", a2, "n_in")  # type: ignore[arg-type]
    n_out = _check_nonneg_int("a2_data_conservation", a2, "n_out")  # type: ignore[arg-type]
    drop_counts = a2["drop_counts"]  # type: ignore[index]
    if not isinstance(drop_counts, dict) or not all(type(v) is int and v >= 0 for v in drop_counts.values()):
        raise ValueError("a2_data_conservation.drop_counts must map keys to int >= 0")
    chem_ok = _check_bool("a2_data_conservation", a2, "chem_invariants_preserved")  # type: ignore[arg-type]
    prov_ok = _check_bool("a2_data_conservation", a2, "provenance_non_null")  # type: ignore[arg-type]
    cache_ok = _check_bool("a2_data_conservation", a2, "cache_key_code_hash_verified")  # type: ignore[arg-type]
    norm_ok = _check_bool("a2_data_conservation", a2, "norm_stats_train_only")  # type: ignore[arg-type]

    eq_tol = _check_float(
        "a3_physics_symmetry", a3, "equivariance_tol", ceiling=float(tol_ceilings["equivariance_tol"])  # type: ignore[arg-type]
    )
    eq_err = _check_float("a3_physics_symmetry", a3, "equivariance_err")  # type: ignore[arg-type]
    parity_ok = _check_bool("a3_physics_symmetry", a3, "parity_matches_contract")  # type: ignore[arg-type]
    cons_tol = _check_float(
        "a3_physics_symmetry", a3, "conservative_tol", ceiling=float(tol_ceilings["conservative_tol"])  # type: ignore[arg-type]
    )
    cons_err = _check_float("a3_physics_symmetry", a3, "conservative_force_err")  # type: ignore[arg-type]
    cutoff_ok = _check_bool("a3_physics_symmetry", a3, "smooth_cutoff_ok")  # type: ignore[arg-type]
    nbr_trunc = _check_nonneg_int("a3_physics_symmetry", a3, "max_neighbors_truncations")  # type: ignore[arg-type]
    com_ok = _check_bool("a3_physics_symmetry", a3, "zero_com_prior")  # type: ignore[arg-type]

    ga_dtype = a4["ga_probe_dtype"]  # type: ignore[index]
    if ga_dtype != a4_thresh["ga_probe_dtype_required"]:
        raise ValueError(f"a4_training_mechanics.ga_probe_dtype must be '{a4_thresh['ga_probe_dtype_required']}'")
    ga_cos = _check_float("a4_training_mechanics", a4, "varlen_ga_cos", ge=-1.0)  # type: ignore[arg-type]
    ga_rel_l2 = _check_float("a4_training_mechanics", a4, "varlen_ga_rel_l2")  # type: ignore[arg-type]
    bf16_uf = _check_bool("a4_training_mechanics", a4, "bf16_wd_underflow")  # type: ignore[arg-type]
    gs_ok = _check_bool("a4_training_mechanics", a4, "grad_scaler_fp16_match")  # type: ignore[arg-type]
    shuf_ok = _check_bool("a4_training_mechanics", a4, "epoch_shuffle_ok")  # type: ignore[arg-type]
    eval_ok = _check_bool("a4_training_mechanics", a4, "eval_hygiene_ok")  # type: ignore[arg-type]
    ema_ok = _check_bool("a4_training_mechanics", a4, "ema_opt_steps_match")  # type: ignore[arg-type]
    pg_ok = _check_bool("a4_training_mechanics", a4, "param_group_audit_ok")  # type: ignore[arg-type]
    sh_tol = _check_float(
        "a4_training_mechanics", a4, "fp32_shadow_tol", ceiling=float(tol_ceilings["fp32_shadow_tol"])  # type: ignore[arg-type]
    )
    sh_err = _check_float("a4_training_mechanics", a4, "fp32_shadow_rel_err")  # type: ignore[arg-type]
    en_fp32_ok = _check_bool("a4_training_mechanics", a4, "energy_fp32_reduction_ok")  # type: ignore[arg-type]

    failures: list[str] = []
    if probe_run_id != health["run_id"]:
        failures.append("PROBES_RUN_ID_MISMATCH")
    if probe_recipe != health["recipe_sha256"]:
        failures.append("PROBES_RECIPE_SHA_MISMATCH")
    if not _split_ge(a1_level, str(contract["split_level"]), schemas):
        failures.append("SPLIT_LEVEL_WEAKER_THAN_CONTRACT")
    if a1_overlap is not None and a1_overlap != 0:
        failures.append("A1_SPLIT_OVERLAP")
    if n_in is not None and n_out is not None and n_in != (n_out + sum(drop_counts.values())):
        failures.append("A2_ROW_CONSERVATION_MISMATCH")
    if chem_ok is False:
        failures.append("A2_CHEM_INVARIANT_LOST")
    if prov_ok is False:
        failures.append("A2_NULL_PROVENANCE")
    if cache_ok is False:
        failures.append("A2_STALE_CACHE_KEY")
    if norm_ok is False:
        failures.append("A2_NORM_LEAKAGE")
    if eq_err is not None and eq_tol is not None and eq_err > eq_tol:
        failures.append("A3_EQUIVARIANCE_FAIL")
    if parity_ok is False:
        failures.append("A3_PARITY_MISMATCH")
    if (
        (require_conservative and (cons_err is None or cons_tol is None or cons_err > cons_tol))
        or (cons_err is not None and cons_tol is not None and cons_err > cons_tol)
    ):
        failures.append("A3_NONCONSERVATIVE_FORCE")
    if cutoff_ok is False:
        failures.append("A3_CUTOFF_DISCONTINUITY")
    if nbr_trunc is not None and nbr_trunc != 0:
        failures.append("A3_NEIGHBOR_TRUNCATION")
    if com_ok is False:
        failures.append("A3_COM_LEAK")
    if (
        (ga_cos is not None and ga_cos < float(a4_thresh["varlen_ga_cos_min"]))
        or (ga_rel_l2 is not None and ga_rel_l2 > float(a4_thresh["varlen_ga_rel_l2_max"]))
    ):
        failures.append("A4_GA_EQUIV_FAIL")
    if bf16_uf is True:
        failures.append("A4_BF16_WD_UNDERFLOW")
    if gs_ok is False:
        failures.append("A4_GRAD_SCALER_MISMATCH")
    if shuf_ok is False:
        failures.append("A4_SAMPLER_SHUFFLE_FAIL")
    if eval_ok is False:
        failures.append("A4_EVAL_HYGIENE_FAIL")
    if ema_ok is False:
        failures.append("A4_EMA_STEP_DRIFT")
    if pg_ok is False:
        failures.append("A4_PARAM_GROUP_FAIL")
    if sh_err is not None and sh_tol is not None and sh_err > sh_tol:
        failures.append("A4_AMP_SHADOW_DRIFT")
    if en_fp32_ok is False:
        failures.append("A4_ENERGY_FP16_REDUCTION")
    return failures


def _run_preflight(args: argparse.Namespace) -> int:
    if not args.health:
        print("SCHEMA_ERROR: --health is required for --mode preflight", file=sys.stderr)
        return 2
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

        raw_health = _load_strict_json(Path(args.health))
        is_v2_health = raw_health.get("schema") == "training_health_v2"
        if raw_health.get("schema") == "training_health_v1" and (args.contract or _cwd_has_v2_contract()):
            print("V1_DOWNGRADE_FORBIDDEN: training_health_v1 rejected under v2 contract", file=sys.stderr)
            return 2

        health = _validate_health(raw_health, allow_v2=True)
        parity = None
        if args.resume_parity_json:
            parity = _validate_parity(_load_strict_json(Path(args.resume_parity_json)))

        contract = None
        probes = None
        probes_sha: str | None = None
        schemas = None
        if is_v2_health or args.contract or args.preflight_probes_json:
            if not args.contract or not args.preflight_probes_json:
                raise ValueError("--contract and --preflight-probes-json are required for training_health_v2 preflight")
            schemas = _load_schemas_v2()
            contract = _load_locked_contract(Path(args.contract))
            probes_path = Path(args.preflight_probes_json)
            probes_bytes = _read_regular_bytes(probes_path)
            probes_sha = hashlib.sha256(probes_bytes).hexdigest()
            probes = _load_strict_json(probes_path)
    except (OSError, ValueError, TypeError) as exc:
        print(f"SCHEMA_ERROR: {exc}", file=sys.stderr)
        return 2

    failures: list[str] = []
    if _is_unsafe_output_dir(str(health["output_dir"])):
        failures.append("GATE1_UNSAFE_OUTPUT_DIR")
    min_req_scratch = max(min_scratch_gb, 3.0 * float(health["est_ckpt_gb"]))
    if float(health["scratch_free_gb"]) < min_req_scratch:
        failures.append(f"GATE1_LOW_SCRATCH ({health['scratch_free_gb']} < {min_req_scratch})")
    if float(health["data_wait_frac"]) > max_data_wait:
        failures.append(f"GATE2_HIGH_DATA_WAIT ({health['data_wait_frac']} > {max_data_wait})")
    scaler = health["scaler_scale"]
    if (
        bool(health["loss_curr_nonfinite"])
        or int(health["nonfinite_steps_total"]) != 0
        or int(health["nonfinite_consec_steps"]) != 0
        or (scaler is not None and float(scaler) <= 1.0)
    ):
        failures.append("GATE3_NUMERIC_UNHEALTHY")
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

    if probes is not None and contract is not None and schemas is not None:
        try:
            failures.extend(_check_preflight_probes_v2(probes, health, contract, schemas))
        except (ValueError, TypeError, KeyError) as exc:
            print(f"SCHEMA_ERROR: {exc}", file=sys.stderr)
            return 2

    if failures:
        print("PREFLIGHT_FAIL")
        for f in failures[:12]:
            print(f"- {f}")
        return 1

    baseline: dict[str, object] = {
        "schema": "preflight_baseline_v1",
        "run_id": health["run_id"],
        "recipe_sha256": health["recipe_sha256"],
        "baseline_step_ms_p50": health["step_ms_p50"],
        "output_dir": health["output_dir"],
    }
    if is_v2_health and probes_sha is not None:
        baseline["health_schema"] = "training_health_v2"
        baseline["probes_sha256"] = probes_sha
    try:
        _atomic_write_json(Path(args.out_baseline), baseline)
    except (OSError, ValueError) as exc:
        print(f"SCHEMA_ERROR: {exc}", file=sys.stderr)
        return 2
    print(f"PREFLIGHT_PASS: run_id={health['run_id']} baseline_step_ms_p50={health['step_ms_p50']}")
    return 0


def _ols_slope(values: list[float]) -> float:
    n = len(values)
    mean_x = (n - 1) / 2.0
    mean_y = sum(values) / n
    num = sum((i - mean_x) * (y - mean_y) for i, y in enumerate(values))
    den = sum((i - mean_x) ** 2 for i in range(n))
    return num / den if den > 0.0 else 0.0


def _get_json_path(root: dict[str, object], dotted: str) -> object:
    cur: object = root
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _in_stage_switch_window(step: int, switches: object) -> bool:
    if not isinstance(switches, list):
        return False
    for sw in switches:
        if not isinstance(sw, dict):
            continue
        s0 = sw.get("step")
        cd = sw.get("cooldown_steps")
        if type(s0) is int and type(cd) is int and s0 <= step <= s0 + cd:
            return True
    return False


def _run_early_check(args: argparse.Namespace) -> int:
    if not args.crystal_ball or not args.contract:
        print("SCHEMA_ERROR: --crystal-ball and --contract are required for --mode early-check", file=sys.stderr)
        return 2
    try:
        schemas = _load_schemas_v2()
        contract = _load_locked_contract(Path(args.contract))
        cb_data = _load_strict_json(Path(args.crystal_ball))
        cspec = schemas["early_crystal_ball_v1"]
        if cb_data.get("schema") != "early_crystal_ball_v1":
            raise ValueError("crystal-ball schema must equal 'early_crystal_ball_v1'")
        for key in cspec["required_top_keys"]:  # type: ignore[index]
            if key not in cb_data:
                raise ValueError(f"crystal-ball missing key '{key}'")
        run_id = _req_str(cb_data, "run_id", RUN_ID_RE)
        profile = str(contract["telemetry_profile"])
        na_map = cspec["profile_na_allowed"]  # type: ignore[index]
        if profile not in na_map:
            raise ValueError(f"unknown telemetry_profile '{profile}'")
        allowed_na = set(na_map[profile])
        doomed_keys = set(cspec["doomed_keys"])  # type: ignore[index]
        suspect_keys = set(cspec["suspect_keys"])  # type: ignore[index]
        doomed_hits: list[str] = []
        suspect_hits: list[str] = []
        for cb_key in cspec["cb_keys"]:  # type: ignore[index]
            val = cb_data[cb_key]
            if _validate_na_obj(val, cb_key, allowed_na):
                continue
            if type(val) is not bool:
                raise ValueError(f"crystal-ball field '{cb_key}' must be bool or permitted N/A object")
            if not val:
                if cb_key in doomed_keys:
                    doomed_hits.append(cb_key)
                elif cb_key in suspect_keys:
                    suspect_hits.append(cb_key)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"SCHEMA_ERROR: {exc}", file=sys.stderr)
        return 2

    if doomed_hits:
        rc, verdict = 30, "DOOMED_SCALEUP_BLOCKED"
        codes = [verdict, *doomed_hits, *suspect_hits]
    elif suspect_hits:
        rc, verdict = 25, "SUSPECT_PROBE_REQUIRED"
        codes = [verdict, *suspect_hits]
    else:
        rc, verdict = 0, "HEALTHY"
        codes = [verdict]

    if args.out_json:
        try:
            _atomic_write_json(Path(args.out_json), {"run_id": run_id, "verdict": verdict, "exit_code": rc})
        except (OSError, ValueError) as exc:
            print(f"SCHEMA_ERROR: {exc}", file=sys.stderr)
            return 2

    print(f"TOP_CODE={verdict}")
    print(f"EXIT={rc}")
    print(f"CODES={','.join(codes[:12])}")
    print(f"run_id={run_id}")
    return rc


def _run_monitor(args: argparse.Namespace) -> int:
    if not args.health or not args.baseline:
        print("SCHEMA_ERROR: --health and --baseline are required for --mode monitor", file=sys.stderr)
        return 2
    try:
        if re.fullmatch(r"[0-9]+", args.max_resumes) is None:
            raise ValueError("--max-resumes must be an integer >= 0")
        max_resumes = int(args.max_resumes)
        raw_health = _load_strict_json(Path(args.health))
        is_v2 = raw_health.get("schema") == "training_health_v2"
        if raw_health.get("schema") == "training_health_v1" and (args.contract or _cwd_has_v2_contract()):
            print("V1_DOWNGRADE_FORBIDDEN: training_health_v1 rejected under v2 contract", file=sys.stderr)
            return 2
        health = _validate_health(raw_health, allow_v2=True)
        baseline = _validate_baseline(_load_strict_json(Path(args.baseline)))
        if health["run_id"] != baseline["run_id"]:
            raise ValueError("run_id mismatch between health and baseline")
        schemas = None
        contract = None
        if is_v2:
            if not args.contract:
                raise ValueError("--contract is required for training_health_v2 monitor")
            schemas = _load_schemas_v2()
            contract = _load_locked_contract(Path(args.contract))
            pack_order = contract.get("domain_pack_order")
            expected_packs = set(schemas["contract_v2"]["domain_packs"])  # type: ignore[index]
            if not isinstance(pack_order, list) or len(pack_order) != len(expected_packs) or set(pack_order) != expected_packs:
                raise ValueError("contract.domain_pack_order must be a permutation of domain_packs")
    except (OSError, ValueError, TypeError, KeyError) as exc:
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

    codes_25: list[str] = []
    codes_10: list[str] = []
    if (not loss_nonfinite) and moderate and int(health["spike_persist_steps"]) < 20:
        codes_10.append("TRANSIENT_SPIKE_WARN")
    if (1.5 < step_ratio <= 2.0) or float(health["data_wait_frac"]) > 0.30:
        codes_10.append("SLOWDOWN_WARN")

    if is_v2 and schemas is not None and contract is not None:
        mspec = schemas["monitor_v2"]
        pack_order = list(contract["domain_pack_order"])  # type: ignore[arg-type]
        pack_rank = {p: i for i, p in enumerate(pack_order)}
        pack_rank["core"] = len(pack_order)
        k_min = int(mspec["plateau_k_min"])  # type: ignore[index]
        switches = contract.get("declared_stage_switches", [])
        dyn = health["dynamics"]
        step = int(health["step"])
        v2_hits: dict[int, list[tuple[int, int, str]]] = {30: [], 20: [], 25: [], 10: []}

        for idx, trig in enumerate(mspec["triggers"]):  # type: ignore[index]
            code = str(trig["code"])
            ec = int(trig["exit_code"])
            pack = str(trig["pack"])
            op = str(trig["op"])
            val = _get_json_path(health, str(trig["json_path"]))
            fired = False
            if op == "ols_plateau":
                if (
                    isinstance(val, list)
                    and len(val) >= k_min
                    and all(_is_finite_num(x) for x in val)
                    and not _in_stage_switch_window(step, switches)
                ):
                    aa_std = dyn.get("aa_noise_std")  # type: ignore[union-attr]
                    if _is_finite_num(aa_std):
                        k = len(val)
                        slope = _ols_slope([float(x) for x in val[-k:]])
                        if abs(slope) <= float(aa_std) / k:
                            fired = True
            elif _is_finite_num(val):
                fval = float(val)
                thr = float(trig["threshold"])
                if op == "<":
                    fired = fval < thr
                elif op == "<=":
                    fired = fval <= thr
                elif op == ">":
                    fired = fval > thr
                elif op == ">=":
                    fired = fval >= thr
            if fired:
                v2_hits[ec].append((pack_rank.get(pack, len(pack_order) + 1), idx, code))

        for ec, target in ((30, codes_30), (20, codes_20), (25, codes_25), (10, codes_10)):
            seen = set(target)
            for _, _, c in sorted(v2_hits[ec]):
                if c not in seen:
                    target.append(c)
                    seen.add(c)
            if ec == 20 and v2_hits[20]:
                ordered = [c for _, _, c in sorted(v2_hits[20])]
                rem = [c for c in target if c not in set(ordered)]
                target[:] = [*dict.fromkeys(ordered), *rem]

    if codes_30:
        rc, tier, codes = 30, "HARD_ABORT_OR_INVALIDATED", codes_30
    elif codes_20:
        rc, tier, codes = 20, "TRIAGE_REQUIRED", codes_20
    elif codes_25:
        rc, tier, codes = 25, "PROBE_RECOMMENDED", codes_25
    elif codes_10:
        rc, tier, codes = 10, "WARN_WATCH", codes_10
    else:
        rc, tier, codes = 0, "HEALTHY", ["HEALTHY"]

    print(f"TIER={tier} EXIT={rc} TOP_CODE={codes[0]}")
    print(f"run_id={health['run_id']} step={health['step']} step_ratio={step_ratio:.2f}")
    if is_v2:
        print(f"CODES={','.join(codes[:12])}")
    elif len(codes) > 1:
        print(f"codes={','.join(codes[:10])}")
    return rc


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["preflight", "monitor", "early-check"], required=True)
    parser.add_argument("--health", default=None)
    parser.add_argument("--out-baseline", default=None)
    parser.add_argument("--baseline", default=None)
    parser.add_argument("--preflight-probes-json", default=None)
    parser.add_argument("--contract", default=None)
    parser.add_argument("--crystal-ball", default=None)
    parser.add_argument("--out-json", default=None)
    parser.add_argument("--min-scratch-gb", default="50.0")
    parser.add_argument("--max-data-wait", default="0.30")
    parser.add_argument("--resume-parity-json", default=None)
    parser.add_argument("--parity-tol", default="1e-6")
    parser.add_argument("--max-resumes", default="3")
    args = parser.parse_args()
    if args.mode == "preflight":
        return _run_preflight(args)
    if args.mode == "early-check":
        return _run_early_check(args)
    return _run_monitor(args)


if __name__ == "__main__":
    raise SystemExit(main())
