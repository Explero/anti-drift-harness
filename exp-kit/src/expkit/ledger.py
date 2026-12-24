import datetime
import json
import math
import os
import re
import tomllib
from importlib.resources import files
from pathlib import Path

from ._strict_io import (
    assert_git_no_replace_or_grafts,
    canonicalize_cfg_bytes,
    is_link_or_reparse,
    load_json_no_dups,
    normalize_yaml_text_cfg,
    parse_yaml_strict,
    read_bytes_no_symlink,
    read_strict_json_file,
    resolve_run_dir,
    strip_benign_cfg,
)
from .audit import require_receipt
from .checks import (
    assert_leave_one_out_ablation,
    assert_target_slices_pass,
    validate_safe_relative_path,
)
from .common import (
    DEFAULT_RECORDS_ROOT,
    DEFAULT_RUNS_ROOT,
    atomic_write_text,
    command,
    effective_exec_status,
    ensure_records_repo,
)
from .contract import validate_contract_gate
from .mlflow_sync import import_ledger_to_mlflow
from .v1_guards import GuardError

_GIT_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
_PROV_COMPARE_KEYS = (
    "data_hash",
    "split_manifest_hash",
    "split_manifest_sha256",
    "split_manifest_present",
    "eval_version",
)
_BENIGN_CFG_KEYS = frozenset(
    {"seed", "num_workers", "output_dir", "run_dir", "python", "device", "timestamp", "host"}
)
_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def _git_clean_cmd(repo, *args, text=True):
    import subprocess

    env = {**os.environ, "GIT_NO_REPLACE_OBJECTS": "1"}
    return subprocess.run(
        ["git", "--no-replace-objects", "-C", str(repo), *args],
        capture_output=True,
        text=text,
        env=env,
        check=False,
    )


def _blobs_match(disk_bytes: bytes, blob_bytes: bytes, autocrlf: bool) -> bool:
    if disk_bytes == blob_bytes:
        return True
    if autocrlf and b"\x00" not in blob_bytes and b"\r" not in blob_bytes:
        return disk_bytes.replace(b"\r\n", b"\n") == blob_bytes
    return False


def render_markdown(lines):
    return "\n".join(lines) + "\n"


def is_finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _read_metrics_with_ident(run_dir):
    final_path = run_dir / "final_metrics.json"
    history_path = run_dir / "metrics.jsonl"
    final_ident = None
    try:
        final_metrics = None
        if final_path.exists() or final_path.is_symlink():
            final_metrics, final_ident, _ = read_strict_json_file(
                final_path, str(final_path), stop_at=run_dir, require_single_link=True
            )
            if not isinstance(final_metrics, dict):
                raise ValueError("final_metrics.json must be an object")
            for name, value in final_metrics.items():
                if not isinstance(name, str) or not is_finite_number(value):
                    raise ValueError(f"final_metrics.json invalid value for {name!r}")
        if history_path.exists() or history_path.is_symlink():
            raw_hist, _ = read_bytes_no_symlink(
                history_path, stop_at=run_dir, label=str(history_path), require_single_link=True
            )
            for line_number, line in enumerate(
                raw_hist.decode("utf-8-sig").splitlines(), 1
            ):
                if not line.strip():
                    continue
                item = load_json_no_dups(line, f"{history_path.name}:{line_number}")
                if (
                    not isinstance(item, dict)
                    or not isinstance(item.get("step"), int)
                    or isinstance(item.get("step"), bool)
                    or not isinstance(item.get("name"), str)
                    or not is_finite_number(item.get("value"))
                ):
                    raise ValueError(
                        f"metrics.jsonl line {line_number}: expected step, name, "
                        "and finite numeric value"
                    )
                if "epoch" in item and (
                    isinstance(item["epoch"], bool) or not isinstance(item["epoch"], int)
                ):
                    raise ValueError(f"metrics.jsonl line {line_number}: epoch must be an integer")
    except (OSError, UnicodeDecodeError, ValueError, TypeError, json.JSONDecodeError) as error:
        return None, None, str(error)
    return final_metrics, final_ident, None


def read_metrics(run_dir):
    final_metrics, _, error = _read_metrics_with_ident(run_dir)
    return final_metrics, error


def _compute_simplicity_flag(row, baselines, config, baseline_value):
    metric = config.get("primary_metric", "")
    metrics = row.get("final_metrics")
    if baseline_value is None or not metric or not metrics or metric not in metrics:
        return None, None
    delta = metrics[metric] - baseline_value
    if not config.get("higher_is_better", True):
        delta = -delta
    rules = config.get("simplicity", {})
    diff = row.get("diff_vs_base") or {}
    memory_key = "peak_rss_mb"
    if (
        metrics
        and "peak_gpu_mem_mb" in metrics
        and all("peak_gpu_mem_mb" in base["final_metrics"] for base in baselines)
    ):
        memory_key = "peak_gpu_mem_mb"
        run_memory = metrics[memory_key]
        baseline_memories = [base["final_metrics"][memory_key] for base in baselines]
    else:
        run_memory = row.get(memory_key)
        baseline_memories = [base.get(memory_key) for base in baselines]
    memory_increase = False
    if run_memory is not None and all(value is not None for value in baseline_memories):
        mean_memory = sum(baseline_memories) / len(baseline_memories)
        if mean_memory > 0:
            memory_increase = run_memory / mean_memory - 1 > rules.get(
                "max_peak_mem_increase", 0.05
            )
    if delta < config.get("delta", 0.5) and (
        diff.get("added_lines", 0) > rules.get("max_added_lines", 50) or memory_increase
    ):
        return delta, "suggest_discard"
    if diff.get("deleted_lines", 0) > diff.get("added_lines", 0) and abs(delta) < config.get(
        "delta", 0.5
    ):
        return delta, "suggest_keep"
    return delta, None


def _check_strict_simplicity(run_id, manifest, run_dir, runs_root, project_dir):
    config = read_project_config(project_dir)
    metric = str(config.get("primary_metric", "")).strip()
    if not metric:
        raise GuardError(
            "SIMPLICITY_EVIDENCE_MISSING",
            "primary_metric must be configured in project.toml for --strict-simplicity",
        )
    diff = manifest.get("diff_vs_base")
    if (
        not isinstance(diff, dict)
        or isinstance(diff.get("added_lines"), bool)
        or not isinstance(diff.get("added_lines"), int)
        or diff["added_lines"] < 0
        or isinstance(diff.get("deleted_lines"), bool)
        or not isinstance(diff.get("deleted_lines"), int)
        or diff["deleted_lines"] < 0
    ):
        raise GuardError(
            "SIMPLICITY_EVIDENCE_MISSING",
            f"run {run_id} requires non-negative integer diff_vs_base.added_lines and "
            "deleted_lines for --strict-simplicity",
        )
    final_metrics, cand_final_ident, metrics_error = _read_metrics_with_ident(run_dir)
    if metrics_error or not final_metrics or metric not in final_metrics:
        raise GuardError(
            "SIMPLICITY_EVIDENCE_MISSING",
            f"run {run_id} is missing valid final_metrics.json[{metric!r}] for --strict-simplicity",
        )
    baseline_ids = set(config.get("baseline_runs", []))
    if not baseline_ids:
        raise GuardError(
            "SIMPLICITY_EVIDENCE_MISSING",
            "no valid baseline_runs with primary_metric available for --strict-simplicity",
        )
    baselines = []
    seen_base_idents: set[tuple[int, int]] = set()
    for base_id in sorted(baseline_ids):
        try:
            _, base_dir = resolve_run_dir(runs_root.parent, runs_root.name, str(base_id))
        except ValueError as error:
            raise GuardError(
                "SIMPLICITY_EVIDENCE_MISSING", f"invalid baseline run {base_id!r}: {error}"
            ) from error
        base_manifest_path = base_dir / "manifest.json"
        if base_manifest_path.is_symlink() or not base_manifest_path.is_file():
            raise GuardError(
                "SIMPLICITY_EVIDENCE_MISSING",
                f"baseline {base_id!r} missing valid manifest.json for --strict-simplicity",
            )
        try:
            base_manifest, _, _ = read_strict_json_file(
                base_manifest_path,
                str(base_manifest_path),
                stop_at=base_dir,
                require_single_link=True,
            )
        except (OSError, ValueError) as error:
            raise GuardError(
                "SIMPLICITY_EVIDENCE_MISSING",
                f"invalid baseline manifest.json for {base_id!r}: {error}",
            ) from error
        if not isinstance(base_manifest, dict):
            raise GuardError(
                "SIMPLICITY_EVIDENCE_MISSING", f"baseline manifest for {base_id!r} must be object"
            )
        if (
            "exec_status" not in base_manifest
            or not isinstance(base_manifest.get("exec_status"), str)
            or effective_exec_status(base_manifest) != "ok"
        ):
            raise GuardError(
                "SIMPLICITY_EVIDENCE_MISSING",
                f"baseline {base_id!r} exec_status is not ok for --strict-simplicity",
            )
        base_metrics, base_final_ident, base_err = _read_metrics_with_ident(base_dir)
        if base_err or not base_metrics or metric not in base_metrics or base_final_ident is None:
            raise GuardError(
                "SIMPLICITY_EVIDENCE_MISSING",
                f"baseline {base_id!r} missing valid final_metrics.json[{metric!r}] "
                f"for --strict-simplicity: {base_err or 'missing metric'}",
            )
        if base_final_ident == cand_final_ident or base_final_ident in seen_base_idents:
            raise GuardError(
                "SIMPLICITY_EVIDENCE_MISSING",
                f"baseline {base_id!r} final_metrics.json aliases candidate or another baseline",
            )
        seen_base_idents.add(base_final_ident)
        baselines.append({**base_manifest, "final_metrics": base_metrics})
    baseline_value = sum(b["final_metrics"][metric] for b in baselines) / len(baselines)
    _, flag = _compute_simplicity_flag(
        {**manifest, "final_metrics": final_metrics}, baselines, config, baseline_value
    )
    if flag == "suggest_discard":
        raise GuardError(
            "SIMPLICITY_SUGGEST_DISCARD",
            f"run {run_id} flagged suggest_discard under --strict-simplicity",
        )


def _check_target_slices_for_keep(
    project, run_id, manifest, run_dir, runs_root, project_dir, contract, baseline_id
):
    slices_spec = contract.get("target_slices")
    if slices_spec is None:
        return
    cand_path = run_dir / "slice_metrics.json"
    if cand_path.is_symlink() or is_link_or_reparse(cand_path):
        raise GuardError(
            "TARGET_SLICE_FAILED",
            f"candidate {cand_path.name} symlink/reparse point is disallowed",
        )
    if not cand_path.is_file():
        raise GuardError(
            "TARGET_SLICE_MISSING",
            f"contract requires target_slices but {cand_path.name} is missing for run {run_id}",
        )
    try:
        cand_metrics, cand_slice_ident, _ = read_strict_json_file(
            cand_path, str(cand_path), stop_at=run_dir, require_single_link=True
        )
    except (OSError, ValueError) as error:
        raise GuardError(
            "TARGET_SLICE_FAILED", f"invalid candidate slice_metrics.json: {error}"
        ) from error
    if (
        isinstance(cand_metrics, dict)
        and "run_id" in cand_metrics
        and cand_metrics["run_id"] != run_id
    ):
        raise GuardError(
            "TARGET_SLICE_FAILED",
            f"candidate slice_metrics.json run_id={cand_metrics['run_id']!r} != {run_id!r}",
        )

    config = read_project_config(project_dir)
    base_runs = [str(b) for b in (config.get("baseline_runs") or [])]
    resolved_base = baseline_id
    if not resolved_base:
        if len(base_runs) == 1:
            resolved_base = base_runs[0]
        else:
            raise GuardError(
                "TARGET_SLICE_MISSING",
                "provide --baseline-run (or single baseline_runs entry in project.toml) "
                "for target_slices verification",
            )
    resolved_base = str(resolved_base)
    if base_runs and resolved_base not in set(base_runs):
        raise GuardError(
            "TARGET_SLICE_MISSING",
            f"baseline run {resolved_base!r} is not in registered baseline_runs {base_runs}",
        )
    _, base_dir = resolve_run_dir(
        runs_root.parent,
        project,
        resolved_base,
        error_cls=GuardError,
        error_code="TARGET_SLICE_MISSING",
    )
    if os.path.samefile(run_dir, base_dir):
        raise GuardError(
            "TARGET_SLICE_MISSING", "baseline_run_id cannot resolve to candidate run directory"
        )

    base_manifest_path = base_dir / "manifest.json"
    if base_manifest_path.is_symlink() or not base_manifest_path.is_file():
        raise GuardError(
            "TARGET_SLICE_MISSING", f"baseline run {resolved_base!r} is missing manifest.json"
        )
    try:
        base_manifest, _, _ = read_strict_json_file(
            base_manifest_path, str(base_manifest_path), stop_at=base_dir, require_single_link=True
        )
    except (OSError, ValueError) as error:
        raise GuardError(
            "TARGET_SLICE_MISSING", f"invalid baseline manifest.json: {error}"
        ) from error
    if not isinstance(base_manifest, dict) or base_manifest.get("run_id") != resolved_base:
        raise GuardError(
            "TARGET_SLICE_MISSING",
            f"baseline manifest run_id mismatch for {resolved_base!r}",
        )
    if (
        "exec_status" not in base_manifest
        or not isinstance(base_manifest.get("exec_status"), str)
        or effective_exec_status(base_manifest) != "ok"
    ):
        raise GuardError(
            "TARGET_SLICE_FAILED",
            f"baseline run {resolved_base!r} exec_status is not ok",
        )
    if base_manifest.get("project") != project:
        raise GuardError(
            "TARGET_SLICE_MISSING",
            f"baseline run {resolved_base!r} belongs to project {base_manifest.get('project')!r}",
        )
    for pkey in _PROV_COMPARE_KEYS:
        c_val, b_val = manifest.get(pkey), base_manifest.get(pkey)
        if (c_val is not None or b_val is not None) and b_val != c_val:
            raise GuardError(
                "TARGET_SLICE_FAILED",
                f"baseline provenance mismatch on {pkey}: {b_val!r} != {c_val!r}",
            )

    primary_metric = str(config.get("primary_metric", "")).strip()
    if not primary_metric:
        raise GuardError(
            "TARGET_SLICE_FAILED",
            "primary_metric must be configured in project.toml to verify overall non-regression",
        )
    if "higher_is_better" not in config or not isinstance(config["higher_is_better"], bool):
        raise GuardError(
            "TARGET_SLICE_FAILED",
            "project.toml must declare boolean higher_is_better for target_slices verification",
        )
    higher_is_better = config["higher_is_better"]
    cand_final, cand_final_ident, cand_err = _read_metrics_with_ident(run_dir)
    base_final, base_final_ident, base_err = _read_metrics_with_ident(base_dir)
    if (
        cand_err
        or base_err
        or not cand_final
        or not base_final
        or primary_metric not in cand_final
        or primary_metric not in base_final
    ):
        raise GuardError(
            "TARGET_SLICE_FAILED",
            f"both candidate and baseline require valid final_metrics.json[{primary_metric!r}]",
        )
    if cand_final_ident is not None and cand_final_ident == base_final_ident:
        raise GuardError(
            "TARGET_SLICE_FAILED",
            "candidate and baseline final_metrics.json alias the same underlying file",
        )
    overall_delta = (
        (cand_final[primary_metric] - base_final[primary_metric])
        if higher_is_better
        else (base_final[primary_metric] - cand_final[primary_metric])
    )
    overall_passed = overall_delta >= -1e-12

    base_path = base_dir / "slice_metrics.json"
    if base_path.is_symlink() or is_link_or_reparse(base_path):
        raise GuardError(
            "TARGET_SLICE_FAILED",
            f"baseline {base_path.name} symlink/reparse point is disallowed",
        )
    if not base_path.is_file():
        raise GuardError(
            "TARGET_SLICE_MISSING",
            f"baseline run {resolved_base!r} is missing slice_metrics.json",
        )
    try:
        base_metrics, base_slice_ident, _ = read_strict_json_file(
            base_path, str(base_path), stop_at=base_dir, require_single_link=True
        )
    except (OSError, ValueError) as error:
        raise GuardError(
            "TARGET_SLICE_FAILED", f"invalid baseline slice_metrics.json: {error}"
        ) from error
    if cand_slice_ident == base_slice_ident:
        raise GuardError(
            "TARGET_SLICE_FAILED",
            "candidate and baseline slice_metrics.json alias the same underlying file",
        )
    if (
        isinstance(base_metrics, dict)
        and "run_id" in base_metrics
        and base_metrics["run_id"] != resolved_base
    ):
        raise GuardError(
            "TARGET_SLICE_FAILED",
            f"baseline slice_metrics.json run_id={base_metrics['run_id']!r} != {resolved_base!r}",
        )
    assert_target_slices_pass(
        cand_metrics, base_metrics, slices_spec, overall_passed=overall_passed
    )


def _discover_candidate_modules(run_dir, manifest):
    ignored = {"__init__.py", "registry.py"}
    mods = set()
    code_dir = run_dir / "code"
    modules_dir = code_dir / "modules"
    if is_link_or_reparse(code_dir) or is_link_or_reparse(modules_dir):
        raise GuardError("ABLATION_EVIDENCE_MISMATCH", "symlink disallowed in code/modules")
    has_code_dir = code_dir.is_dir()
    if modules_dir.is_dir():
        for path in sorted(modules_dir.rglob("*.py")):
            if is_link_or_reparse(path):
                raise GuardError(
                    "ABLATION_EVIDENCE_MISMATCH", f"symlink disallowed in code/modules: {path}"
                )
            if path.name.casefold() not in ignored:
                mods.add(path.relative_to(modules_dir).with_suffix("").as_posix())
    if not has_code_dir:
        diff = manifest.get("diff_vs_base") or {}
        for changed in diff.get("changed_files") or []:
            norm = str(changed).replace("\\", "/")
            if (
                norm.casefold().startswith("modules/")
                and norm.casefold().endswith(".py")
                and Path(norm).name.casefold() not in ignored
            ):
                mods.add(norm[len("modules/") : -3])
    return sorted(mods)


def _normalize_ablation_text_cfg(text: str) -> bytes:
    return normalize_yaml_text_cfg(text, _BENIGN_CFG_KEYS)


_SEED_FLAGS = frozenset({"--seed", "-s", "--random-seed", "--random_seed"})
_SEED_EQ_RE = re.compile(r"^(--seed|--random-seed|--random_seed|-s)=(.+)$", re.IGNORECASE)


def _split_shell_words_preserve_quotes(text: str) -> list[str] | None:
    tokens: list[str] = []
    buf: list[str] = []
    in_sq = False
    in_dq = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_sq:
            buf.append(ch)
            if ch == "'":
                in_sq = False
            i += 1
        elif in_dq:
            if ch == "\\" and i + 1 < n:
                buf.append(ch)
                buf.append(text[i + 1])
                i += 2
            else:
                buf.append(ch)
                if ch == '"':
                    in_dq = False
                i += 1
        elif ch == "\\" and i + 1 < n:
            buf.append(ch)
            buf.append(text[i + 1])
            i += 2
        elif ch == "'":
            in_sq = True
            buf.append(ch)
            i += 1
        elif ch == '"':
            in_dq = True
            buf.append(ch)
            i += 1
        elif ch.isspace():
            if buf:
                tokens.append("".join(buf))
                buf = []
            i += 1
        else:
            buf.append(ch)
            i += 1
    if in_sq or in_dq:
        return None
    if buf:
        tokens.append("".join(buf))
    return tokens


def _normalize_ablation_command(run_dir: Path, manifest: dict, norm_cfg_rel: str, label: str):
    if "command" not in manifest:
        return None
    cmd = manifest["command"]
    seed_val = manifest.get("seed")
    seed_str = (
        str(seed_val) if isinstance(seed_val, int) and not isinstance(seed_val, bool) else None
    )
    code_dir = run_dir / "code"
    cfg_path = code_dir / norm_cfg_rel
    repls = sorted(
        {
            (str(cfg_path.resolve()), "<CONFIG>"),
            (str(cfg_path), "<CONFIG>"),
            (str(code_dir.resolve()), "<CODE_DIR>"),
            (str(code_dir), "<CODE_DIR>"),
            (str(run_dir.resolve()), "<RUN_DIR>"),
            (str(run_dir), "<RUN_DIR>"),
        },
        key=lambda item: len(item[0]),
        reverse=True,
    )

    def _norm_paths(text: str) -> str:
        out = text
        for src, dst in repls:
            if src:
                out = out.replace(src, dst)
        return out

    def _norm_token_list(tokens: list[str]) -> tuple[str, ...]:
        out_tokens = []
        after_ddash = False
        prev_seed_flag = False
        for tok in tokens:
            cur = _norm_paths(tok)
            if not after_ddash and cur == "--":
                after_ddash = True
                prev_seed_flag = False
            elif not after_ddash:
                if prev_seed_flag and seed_str is not None and cur == seed_str:
                    cur = "<SEED>"
                    prev_seed_flag = False
                else:
                    m_eq = _SEED_EQ_RE.fullmatch(cur)
                    if m_eq and seed_str is not None and m_eq.group(2) == seed_str:
                        cur = f"{m_eq.group(1)}=<SEED>"
                    prev_seed_flag = cur.lower() in _SEED_FLAGS
            out_tokens.append(cur)
        return tuple(out_tokens)

    if isinstance(cmd, str):
        if not cmd.strip():
            raise GuardError("ABLATION_EVIDENCE_MISMATCH", f"{label} empty command string")
        norm = _norm_paths(cmd)
        tokens = _split_shell_words_preserve_quotes(norm)
        if tokens is None:
            return ("raw_str", norm)
        return ("str", _norm_token_list(tokens))
    if isinstance(cmd, list) and cmd and all(isinstance(tok, str) for tok in cmd):
        return ("list", _norm_token_list(cmd))
    raise GuardError("ABLATION_EVIDENCE_MISMATCH", f"{label} invalid command in manifest")


def _code_snapshot_matches_full(
    cand_all: dict[str, str],
    ref_all: dict[str, str],
    cand_cfg_rel: str,
    ref_cfg_rel: str,
    *,
    allow_cfg_path_switch: bool,
) -> bool:
    if cand_cfg_rel == ref_cfg_rel:
        return {k: v for k, v in cand_all.items() if k != cand_cfg_rel} == {
            k: v for k, v in ref_all.items() if k != ref_cfg_rel
        }
    if not allow_cfg_path_switch or ref_cfg_rel.casefold().startswith("modules/"):
        return False
    if ref_cfg_rel in cand_all:
        return ref_all == cand_all
    return {k: v for k, v in ref_all.items() if k != ref_cfg_rel} == cand_all


def _snapshot_code_hashes(code_root: Path, *, exclude_rels: set[str], label: str) -> dict[str, str]:
    import hashlib

    if is_link_or_reparse(code_root) or not code_root.is_dir():
        raise GuardError(
            "ABLATION_EVIDENCE_MISMATCH", f"{label} missing code snapshot for verification"
        )
    hashes: dict[str, str] = {}
    for entry in sorted(code_root.rglob("*")):
        if is_link_or_reparse(entry):
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH",
                f"{label} symlink disallowed in code snapshot: {entry}",
            )
        if entry.is_dir():
            continue
        if not entry.is_file():
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH",
                f"{label} non-regular file in code snapshot: {entry}",
            )
        rel = entry.relative_to(code_root).as_posix()
        if rel in exclude_rels:
            continue
        try:
            raw, _ = read_bytes_no_symlink(
                entry, stop_at=code_root, label=f"{label}:{rel}", require_single_link=True
            )
        except (OSError, ValueError) as error:
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH",
                f"{label} unreadable code snapshot file {rel}: {error}",
            ) from error
        hashes[rel] = hashlib.sha256(raw).hexdigest()
    return hashes


def _require_verified_run_config(run_dir, manifest, label):
    import hashlib

    cfg_rel = manifest.get("config_path")
    if not isinstance(cfg_rel, str) or not cfg_rel.strip():
        raise GuardError(
            "ABLATION_EVIDENCE_MISMATCH", f"{label} missing config_path for config verification"
        )
    try:
        norm_rel = validate_safe_relative_path(cfg_rel, "config_path")
    except ValueError as error:
        raise GuardError(
            "ABLATION_EVIDENCE_MISMATCH", f"{label} unsafe config_path {cfg_rel!r}: {error}"
        ) from error
    code_root = run_dir / "code"
    if is_link_or_reparse(code_root) or not code_root.is_dir():
        raise GuardError(
            "ABLATION_EVIDENCE_MISMATCH", f"{label} missing code snapshot for config verification"
        )
    cfg_path = code_root / norm_rel
    if cfg_path.is_symlink() or is_link_or_reparse(cfg_path) or not cfg_path.is_file():
        raise GuardError(
            "ABLATION_EVIDENCE_MISMATCH", f"{label} config file missing or symlink: {norm_rel}"
        )
    if not cfg_path.resolve().is_relative_to(code_root.resolve()):
        raise GuardError(
            "ABLATION_EVIDENCE_MISMATCH", f"{label} config_path escapes code snapshot: {cfg_rel!r}"
        )
    try:
        raw, _ = read_bytes_no_symlink(
            cfg_path, stop_at=code_root, label=norm_rel, require_single_link=True
        )
    except (OSError, ValueError) as error:
        raise GuardError(
            "ABLATION_EVIDENCE_MISMATCH", f"{label} cannot read config {norm_rel}: {error}"
        ) from error
    expected_sha = manifest.get("config_sha256")
    if (
        not isinstance(expected_sha, str)
        or not _HEX64_RE.fullmatch(expected_sha.strip())
        or hashlib.sha256(raw).hexdigest() != expected_sha.strip().lower()
    ):
        raise GuardError(
            "ABLATION_EVIDENCE_MISMATCH",
            f"{label} missing or mismatched config_sha256 for {norm_rel}",
        )
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise GuardError(
            "ABLATION_EVIDENCE_MISMATCH", f"{label} config {norm_rel} is not valid UTF-8"
        ) from error
    low_rel = norm_rel.lower()
    if low_rel.endswith(".json"):
        try:
            obj = load_json_no_dups(text, norm_rel)
        except ValueError as error:
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH", f"{label} invalid JSON config: {error}"
            ) from error
        if not isinstance(obj, dict):
            raise GuardError("ABLATION_EVIDENCE_MISMATCH", f"{label} JSON config must be object")
        return obj, canonicalize_cfg_bytes(obj, _BENIGN_CFG_KEYS), norm_rel
    if low_rel.endswith(".toml"):
        try:
            obj = tomllib.loads(text)
        except ValueError as error:
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH", f"{label} invalid TOML config: {error}"
            ) from error
        if not isinstance(obj, dict):
            raise GuardError("ABLATION_EVIDENCE_MISMATCH", f"{label} TOML config must be object")
        return obj, canonicalize_cfg_bytes(obj, _BENIGN_CFG_KEYS), norm_rel
    if low_rel.endswith((".yaml", ".yml")):
        try:
            obj = parse_yaml_strict(text)
        except (ImportError, ValueError) as error:
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH", f"{label} invalid YAML config: {error}"
            ) from error
        if not isinstance(obj, dict):
            raise GuardError("ABLATION_EVIDENCE_MISMATCH", f"{label} YAML config must be mapping")
        return obj, canonicalize_cfg_bytes(obj, _BENIGN_CFG_KEYS), norm_rel
    return None, _normalize_ablation_text_cfg(text), norm_rel


def _load_verified_run_config(run_dir, manifest):
    try:
        parsed, _, _ = _require_verified_run_config(run_dir, manifest, "ablation")
    except GuardError:
        return None
    return parsed


def _strip_benign_cfg(obj, *, depth=0):
    return strip_benign_cfg(obj, _BENIGN_CFG_KEYS, depth=depth)


def _strict_cfg_eq(a, b):
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_strict_cfg_eq(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_strict_cfg_eq(x, y) for x, y in zip(a, b, strict=True))
    return a == b


def _config_disables_only_module(ref_dir, ref_mf, cand_dir, cand_mf, mod, all_mods):
    if (
        not ref_mf.get("config_sha256")
        or not cand_mf.get("config_sha256")
        or ref_mf["config_sha256"] == cand_mf["config_sha256"]
    ):
        return False
    ref_cfg = _load_verified_run_config(ref_dir, ref_mf)
    cand_cfg = _load_verified_run_config(cand_dir, cand_mf)
    if not isinstance(ref_cfg, dict) or not isinstance(cand_cfg, dict):
        return False
    norm_ref = _strip_benign_cfg(ref_cfg)
    norm_cand = _strip_benign_cfg(cand_cfg)

    toggled_key = None
    c_mods = norm_cand.get("modules")
    r_mods = norm_ref.get("modules")
    if (
        isinstance(c_mods, dict)
        and isinstance(r_mods, dict)
        and c_mods.get(mod) is True
        and r_mods.get(mod) is False
    ):
        patched_cand = {**norm_cand, "modules": {**c_mods, mod: False}}
        toggled_key = ("modules", mod)
    else:
        patched_cand = None
        for key in (f"use_{mod}", f"enable_{mod}", mod):
            if norm_cand.get(key) is True and norm_ref.get(key) is False:
                patched_cand = {**norm_cand, key: False}
                toggled_key = (key,)
                break
    if toggled_key is None or patched_cand is None:
        return False
    for other in all_mods:
        if other == mod:
            continue
        if isinstance(r_mods, dict) and r_mods.get(other) is False:
            return False
        if any(norm_ref.get(k) is False for k in (f"use_{other}", f"enable_{other}", other)):
            return False
    return canonicalize_cfg_bytes(patched_cand, _BENIGN_CFG_KEYS) == canonicalize_cfg_bytes(
        norm_ref, _BENIGN_CFG_KEYS
    )


def _check_ablation_for_keep(
    project, run_id, ablation_runs, run_dir, runs_root, manifest, project_dir, contract
):
    config = read_project_config(project_dir)
    proj_pol = config.get("ablation") if isinstance(config.get("ablation"), dict) else {}
    cont_pol = (
        contract.get("ablation_policy")
        if isinstance(contract, dict) and isinstance(contract.get("ablation_policy"), dict)
        else {}
    )
    has_ablation_policy = (
        isinstance(contract, dict) and "ablation_policy" in contract
    ) or bool(proj_pol)
    for label, pol in (("project.toml", proj_pol), ("contract", cont_pol)):
        for k in ("min_seeds", "min_modules"):
            if k in pol and (isinstance(pol[k], bool) or not isinstance(pol[k], int)):
                raise ValueError(f"invalid {label} ablation {k}")
        if "z" in pol and (
            isinstance(pol["z"], bool)
            or not isinstance(pol["z"], (int, float))
            or not math.isfinite(pol["z"])
        ):
            raise ValueError(f"invalid {label} ablation z")
    min_seeds = max(3, proj_pol.get("min_seeds", 3), cont_pol.get("min_seeds", 3))
    z = max(2.0, float(proj_pol.get("z", 2.0)), float(cont_pol.get("z", 2.0)))
    # Plan B hard invariant: >=2 cumulative modules ALWAYS require Stage-4 ablation.
    min_modules = 2
    modes = {
        m for m in (proj_pol.get("variance_mode"), cont_pol.get("variance_mode")) if m is not None
    }
    if modes - {"stochastic", "deterministic"}:
        raise ValueError(f"invalid ablation variance_mode: {sorted(modes)}")
    variance_mode = "stochastic" if ("stochastic" in modes or not modes) else "deterministic"

    discovered_mods = _discover_candidate_modules(run_dir, manifest)
    if ablation_runs is None:
        if has_ablation_policy and len(discovered_mods) >= min_modules:
            raise GuardError(
                "ABLATION_REQUIRED",
                f"candidate has {len(discovered_mods)} cumulative modules ({discovered_mods}); "
                "Stage-4 leave-one-out ablation evidence (--ablation-json) is required for keep",
            )
        return
    if not isinstance(ablation_runs, dict):
        raise ValueError("ablation_runs must be a JSON object")  # noqa: TRY004
    allowed = {"full_runs", "minus_module_runs"}
    unknown = set(ablation_runs) - allowed
    if unknown or set(ablation_runs) != allowed:
        raise ValueError(
            "ablation_runs must contain ONLY full_runs and minus_module_runs "
            f"(policy overrides forbidden; unexpected={sorted(unknown)})"
        )

    full_runs = ablation_runs["full_runs"]
    minus_runs = ablation_runs["minus_module_runs"]
    if not isinstance(full_runs, list) or not isinstance(minus_runs, dict):
        raise ValueError(  # noqa: TRY004
            "ablation_runs.full_runs must be list and minus_module_runs must be dict"
        )

    if discovered_mods:
        expected_set = set(discovered_mods)
        submitted_set = set(minus_runs.keys())
        missing = sorted(expected_set - submitted_set)
        extra = sorted(submitted_set - expected_set)
        if missing:
            raise GuardError(
                "ABLATION_INSUFFICIENT_MODULES",
                f"ablation evidence missing canonical modules: {missing}",
            )
        if extra:
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH",
                f"ablation evidence contains unknown/aliased modules: {extra}",
            )

    primary_metric = str(config.get("primary_metric", "")).strip()
    if not primary_metric:
        raise GuardError(
            "ABLATION_EVIDENCE_MISMATCH",
            "primary_metric must be configured in project.toml for ablation verification",
        )
    if "higher_is_better" not in config or not isinstance(config["higher_is_better"], bool):
        raise GuardError(
            "ABLATION_EVIDENCE_MISMATCH",
            "project.toml must declare boolean higher_is_better for ablation verification",
        )
    higher_is_better = config["higher_is_better"]

    seen_run_ids: dict[str, str] = {}
    seen_dir_idents: set[tuple[int, int]] = set()
    seen_metric_idents: set[tuple[int, int]] = set()
    cand_git_sha = manifest.get("git_sha")
    cand_contract_sha = manifest.get("contract_sha256")
    cand_found_in_full = False

    def _validate_arm_entry(entry, arm_label, removed_mod=None):
        nonlocal cand_found_in_full
        if not isinstance(entry, dict):
            raise GuardError("ABLATION_EVIDENCE_MISMATCH", f"entry in {arm_label} must be object")
        ref_id = entry.get("run_id")
        if not isinstance(ref_id, str) or not ref_id.strip():
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH",
                f"every entry in {arm_label} must reference a real run_id",
            )
        if ref_id in seen_run_ids:
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH",
                f"run_id {ref_id!r} reused across ablation arms "
                f"({seen_run_ids[ref_id]} and {arm_label})",
            )
        seen_run_ids[ref_id] = arm_label
        _, ref_dir = resolve_run_dir(
            runs_root.parent,
            project,
            ref_id,
            error_cls=GuardError,
            error_code="ABLATION_EVIDENCE_MISMATCH",
        )
        dir_st = os.lstat(ref_dir)
        dir_ident = (int(dir_st.st_dev), int(dir_st.st_ino))
        if dir_ident in seen_dir_idents:
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH",
                f"ablation run {ref_id!r} aliases another run directory",
            )
        seen_dir_idents.add(dir_ident)
        ref_mf_path = ref_dir / "manifest.json"
        if ref_mf_path.is_symlink() or not ref_mf_path.is_file():
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH", f"referenced ablation run missing manifest: {ref_id}"
            )
        try:
            ref_mf, _, _ = read_strict_json_file(
                ref_mf_path, str(ref_mf_path), stop_at=ref_dir, require_single_link=True
            )
        except (OSError, ValueError) as error:
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH", f"invalid ablation manifest for {ref_id}: {error}"
            ) from error
        if not isinstance(ref_mf, dict):
            raise GuardError("ABLATION_EVIDENCE_MISMATCH", f"invalid manifest for {ref_id}")
        entry_seed = entry.get("seed")
        if isinstance(entry_seed, bool) or not isinstance(entry_seed, int):
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH", f"invalid seed in {arm_label} for {ref_id}"
            )
        if (
            ref_mf.get("run_id") != ref_id
            or ref_mf.get("project") != project
            or "exec_status" not in ref_mf
            or not isinstance(ref_mf.get("exec_status"), str)
            or effective_exec_status(ref_mf) != "ok"
            or ref_mf.get("seed") != entry_seed
        ):
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH",
                f"ablation run {ref_id} status/project/seed does not match evidence",
            )
        for pkey in _PROV_COMPARE_KEYS:
            c_val, r_val = manifest.get(pkey), ref_mf.get(pkey)
            if (c_val is not None or r_val is not None) and r_val != c_val:
                raise GuardError(
                    "ABLATION_EVIDENCE_MISMATCH",
                    f"ablation run {ref_id} provenance mismatch on {pkey}: {r_val!r} != {c_val!r}",
                )
        if (
            cand_contract_sha is not None or ref_mf.get("contract_sha256") is not None
        ) and ref_mf.get("contract_sha256") != cand_contract_sha:
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH",
                f"ablation run {ref_id} contract_sha256 differs from candidate",
            )
        ref_metrics, fm_ident, fm_err = _read_metrics_with_ident(ref_dir)
        if fm_err or not ref_metrics or primary_metric not in ref_metrics or fm_ident is None:
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH",
                f"ablation run {ref_id} missing valid final_metrics.json[{primary_metric!r}]",
            )
        if fm_ident in seen_metric_idents:
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH",
                f"ablation run {ref_id} final_metrics.json aliases another run's metrics",
            )
        seen_metric_idents.add(fm_ident)
        raw_metric = float(ref_metrics[primary_metric])
        auth_err = -raw_metric if higher_is_better else raw_metric
        if "val_error" in entry and (
            not is_finite_number(entry["val_error"])
            or not math.isclose(
                float(entry["val_error"]), auth_err, rel_tol=1e-6, abs_tol=1e-9
            )
        ):
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH",
                f"ablation {arm_label} run {ref_id} declared val_error="
                f"{entry['val_error']} != authoritative {auth_err}",
            )
        _, cand_norm_cfg, cand_cfg_rel = _require_verified_run_config(
            run_dir, manifest, f"cand:{run_id}"
        )
        _, ref_norm_cfg, ref_cfg_rel = _require_verified_run_config(
            ref_dir, ref_mf, f"{arm_label}:{ref_id}"
        )
        for exec_key in ("python", "scale", "stage"):
            c_v, r_v = manifest.get(exec_key), ref_mf.get(exec_key)
            if (c_v is not None or r_v is not None) and r_v != c_v:
                raise GuardError(
                    "ABLATION_EVIDENCE_MISMATCH",
                    f"ablation run {ref_id} {exec_key} mismatch: {r_v!r} != {c_v!r}",
                )
        cand_cmd_norm = _normalize_ablation_command(
            run_dir, manifest, cand_cfg_rel, f"cand:{run_id}"
        )
        ref_cmd_norm = _normalize_ablation_command(
            ref_dir, ref_mf, ref_cfg_rel, f"{arm_label}:{ref_id}"
        )
        if cand_cmd_norm != ref_cmd_norm:
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH",
                f"ablation {arm_label} run {ref_id} command differs from candidate",
            )
        cand_all_hashes = _snapshot_code_hashes(
            run_dir / "code", exclude_rels=set(), label=f"cand:{run_id}"
        )
        ref_all_hashes = _snapshot_code_hashes(
            ref_dir / "code", exclude_rels=set(), label=f"{arm_label}:{ref_id}"
        )
        if removed_mod is None:
            if ref_id == run_id:
                cand_found_in_full = True
            if discovered_mods:
                ref_mods = _discover_candidate_modules(ref_dir, ref_mf)
                if ref_mods != discovered_mods:
                    raise GuardError(
                        "ABLATION_EVIDENCE_MISMATCH",
                        f"full_runs entry {ref_id} modules {ref_mods} != candidate "
                        f"{discovered_mods}",
                    )
            if cand_git_sha and ref_mf.get("git_sha") and ref_mf["git_sha"] != cand_git_sha:
                raise GuardError(
                    "ABLATION_EVIDENCE_MISMATCH",
                    f"full_runs entry {ref_id} git_sha differs from candidate",
                )
            if not _code_snapshot_matches_full(
                cand_all_hashes,
                ref_all_hashes,
                cand_cfg_rel,
                ref_cfg_rel,
                allow_cfg_path_switch=False,
            ):
                raise GuardError(
                    "ABLATION_EVIDENCE_MISMATCH",
                    f"full_runs entry {ref_id} code snapshot differs from candidate",
                )
            if not _strict_cfg_eq(cand_norm_cfg, ref_norm_cfg):
                raise GuardError(
                    "ABLATION_EVIDENCE_MISMATCH",
                    f"full_runs entry {ref_id} normalized config differs from candidate",
                )
        else:
            if discovered_mods:
                ref_mods = _discover_candidate_modules(ref_dir, ref_mf)
                expected_minus = sorted(set(discovered_mods) - {removed_mod})
                target_mod_rel = f"modules/{removed_mod}.py"
                expected_minus_hashes = {
                    k: v
                    for k, v in cand_all_hashes.items()
                    if k not in {cand_cfg_rel, target_mod_rel}
                }
                ref_minus_hashes = {
                    k: v for k, v in ref_all_hashes.items() if k != ref_cfg_rel
                }
                removed_by_files = (
                    ref_cfg_rel == cand_cfg_rel
                    and ref_mods == expected_minus
                    and target_mod_rel in cand_all_hashes
                    and target_mod_rel not in ref_all_hashes
                    and ref_minus_hashes == expected_minus_hashes
                    and (
                        not (cand_git_sha and ref_mf.get("git_sha"))
                        or ref_mf["git_sha"] != cand_git_sha
                    )
                    and _strict_cfg_eq(cand_norm_cfg, ref_norm_cfg)
                )
                removed_by_cfg = (
                    ref_mods == discovered_mods
                    and _code_snapshot_matches_full(
                        cand_all_hashes,
                        ref_all_hashes,
                        cand_cfg_rel,
                        ref_cfg_rel,
                        allow_cfg_path_switch=True,
                    )
                    and _config_disables_only_module(
                        ref_dir, ref_mf, run_dir, manifest, removed_mod, discovered_mods
                    )
                )
                if not (removed_by_files or removed_by_cfg):
                    raise GuardError(
                        "ABLATION_EVIDENCE_MISMATCH",
                        f"minus_{removed_mod} run {ref_id} did not genuinely remove/disable "
                        f"only module {removed_mod!r} (observed modules={ref_mods})",
                    )
            else:
                removed_by_cfg = (
                    _code_snapshot_matches_full(
                        cand_all_hashes,
                        ref_all_hashes,
                        cand_cfg_rel,
                        ref_cfg_rel,
                        allow_cfg_path_switch=True,
                    )
                    and _config_disables_only_module(
                        ref_dir, ref_mf, run_dir, manifest, removed_mod, sorted(minus_runs.keys())
                    )
                )
                if not removed_by_cfg:
                    raise GuardError(
                        "ABLATION_EVIDENCE_MISMATCH",
                        f"minus_{removed_mod} run {ref_id} cannot verify module removal "
                        f"(no code/modules files discovered and no verified config toggle)",
                    )
        return {**entry, "val_error": auth_err}

    auth_full = [_validate_arm_entry(e, "full_runs") for e in full_runs]
    if not cand_found_in_full:
        raise GuardError(
            "ABLATION_EVIDENCE_MISMATCH",
            f"candidate run_id {run_id!r} must be included in ablation full_runs",
        )
    auth_minus = {}
    for mod_name, arm_entries in minus_runs.items():
        if not isinstance(mod_name, str) or not mod_name.strip():
            raise ValueError("ablation module name must be a non-empty string")
        if not isinstance(arm_entries, list):
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH", f"minus_module_runs[{mod_name!r}] must be a list"
            )
        auth_minus[mod_name] = [
            _validate_arm_entry(e, f"minus:{mod_name}", removed_mod=mod_name)
            for e in arm_entries
        ]

    assert_leave_one_out_ablation(
        auth_full,
        auth_minus,
        min_seeds=min_seeds,
        z=z,
        variance_mode=variance_mode,
        min_modules=min_modules,
    )


def _assert_worktree_tree_matches_head(wt: Path) -> None:
    status_res = _git_clean_cmd(
        wt, "status", "--porcelain", "--ignored", "--untracked-files=all"
    )
    if status_res.returncode != 0 or status_res.stdout.strip():
        raise ValueError(
            f"WORKTREE_RESET_UNSAFE: worktree has uncommitted, untracked, or ignored files: {wt}"
        )
    idx_res = _git_clean_cmd(wt, "ls-files", "-v", "-z", text=False)
    if idx_res.returncode != 0:
        raise ValueError("WORKTREE_RESET_UNSAFE: git ls-files -v failed")
    abnormal = [
        rec.decode("utf-8", "replace")
        for rec in idx_res.stdout.split(b"\x00")
        if rec and not rec.startswith(b"H ")
    ]
    if abnormal:
        raise ValueError(
            "WORKTREE_RESET_UNSAFE: abnormal git index flags (assume-unchanged/skip-worktree): "
            f"{abnormal[:5]}"
        )
    tree_res = _git_clean_cmd(wt, "ls-tree", "-r", "-z", "HEAD", text=False)
    if tree_res.returncode != 0:
        raise ValueError("WORKTREE_RESET_UNSAFE: git ls-tree HEAD failed")
    autocrlf = _git_clean_cmd(wt, "config", "--get", "core.autocrlf").stdout.strip() == "true"
    for entry in tree_res.stdout.split(b"\x00"):
        if not entry:
            continue
        meta_b, path_b = entry.split(b"\t", 1)
        parts = meta_b.decode("ascii").split()
        mode, blob_sha = parts[0], parts[2]
        rel = path_b.decode("utf-8", "surrogateescape")
        if mode == "160000":
            raise ValueError(f"WORKTREE_RESET_UNSAFE: submodule present in worktree: {rel}")
        disk = wt / rel
        blob_res = _git_clean_cmd(wt, "cat-file", "blob", blob_sha, text=False)
        if blob_res.returncode != 0:
            raise ValueError(f"WORKTREE_RESET_UNSAFE: cannot read HEAD blob for {rel}")
        if mode == "120000":
            if not disk.is_symlink():
                raise ValueError(f"WORKTREE_RESET_UNSAFE: tracked symlink changed: {rel}")
            if os.readlink(disk).encode("utf-8", "surrogateescape") != blob_res.stdout:
                raise ValueError(f"WORKTREE_RESET_UNSAFE: tracked symlink target changed: {rel}")
        else:
            if is_link_or_reparse(disk) or not disk.exists():
                raise ValueError(
                    f"WORKTREE_RESET_UNSAFE: tracked file missing or symlinked: {rel}"
                )
            if os.name != "nt" and mode in {"100644", "100755"}:
                try:
                    st_mode = os.lstat(disk).st_mode
                except OSError as error:
                    raise ValueError(f"WORKTREE_RESET_UNSAFE: cannot stat {rel}: {error}") from error  # noqa: E501
                if bool(st_mode & 0o111) != (mode == "100755"):
                    raise ValueError(
                        f"WORKTREE_RESET_UNSAFE: file mode differs from HEAD ({mode}): {rel}"
                    )
            try:
                disk_bytes, _ = read_bytes_no_symlink(disk, stop_at=wt, label=rel)
            except (OSError, ValueError) as error:
                raise ValueError(f"WORKTREE_RESET_UNSAFE: {error}") from error
            if not _blobs_match(disk_bytes, blob_res.stdout, autocrlf):
                raise ValueError(
                    f"WORKTREE_RESET_UNSAFE: tracked file content differs from HEAD: {rel}"
                )


def _validate_discard_worktree(
    reset_worktree, manifest, records_root=None, runs_root=None
) -> tuple[Path, Path]:
    raw_str = os.fspath(reset_worktree) if isinstance(reset_worktree, (str, os.PathLike)) else ""
    if not isinstance(raw_str, str) or not raw_str.strip():
        raise ValueError("WORKTREE_RESET_UNSAFE: reset_worktree path must be non-empty")
    raw_path = Path(raw_str)
    for anc in (raw_path, *raw_path.parents):
        if is_link_or_reparse(anc):
            raise ValueError(
                f"WORKTREE_RESET_UNSAFE: symlink/reparse path component disallowed: {anc}"
            )
    if not raw_path.exists() or not raw_path.is_dir():
        raise ValueError(f"WORKTREE_RESET_UNSAFE: worktree directory does not exist: {raw_path}")
    wt = raw_path.resolve()
    if Path(os.path.abspath(raw_str)) != wt:
        raise ValueError(f"WORKTREE_RESET_UNSAFE: path resolves through symlink: {raw_path}")
    cwd = Path.cwd().resolve()
    if cwd == wt or cwd.is_relative_to(wt):
        raise ValueError(
            f"WORKTREE_RESET_UNSAFE: refusing to remove current working directory: {wt}"
        )
    for protected_root, label in ((records_root, "records_root"), (runs_root, "runs_root")):
        if protected_root is not None:
            pr = Path(protected_root).resolve()
            if pr == wt or pr.is_relative_to(wt):
                raise ValueError(
                    f"WORKTREE_RESET_UNSAFE: refusing to remove worktree containing {label}: {wt}"
                )
    if (
        "exec_status" not in manifest
        or not isinstance(manifest.get("exec_status"), str)
        or effective_exec_status(manifest) not in {"ok", "failed", "lost"}
    ):
        raise ValueError(
            f"WORKTREE_RESET_UNSAFE: run exec_status={manifest.get('exec_status')!r} "
            "is not terminated"
        )
    git_pointer = wt / ".git"
    if is_link_or_reparse(git_pointer) or not git_pointer.is_file():
        raise ValueError(
            f"WORKTREE_RESET_UNSAFE: {wt} is not a linked secondary worktree (.git file missing)"
        )
    assert_git_no_replace_or_grafts(wt, error_prefix="WORKTREE_RESET_UNSAFE")
    top_res = _git_clean_cmd(wt, "rev-parse", "--show-toplevel")
    if top_res.returncode != 0 or Path(top_res.stdout.strip()).resolve() != wt:
        raise ValueError(f"WORKTREE_RESET_UNSAFE: {wt} is not a git worktree root")
    wt_list_res = _git_clean_cmd(wt, "worktree", "list", "--porcelain")
    if wt_list_res.returncode != 0:
        raise ValueError(f"WORKTREE_RESET_UNSAFE: git worktree list failed: {wt_list_res.stderr}")
    wt_blocks = []
    cur_block = None
    for line in wt_list_res.stdout.splitlines():
        if line.startswith("worktree "):
            cur_block = {"path": Path(line[len("worktree ") :].strip()).resolve(), "locked": False, "prunable": False}  # noqa: E501
            wt_blocks.append(cur_block)
        elif cur_block is not None and (line == "locked" or line.startswith("locked ")):
            cur_block["locked"] = True
        elif cur_block is not None and (line == "prunable" or line.startswith("prunable ")):
            cur_block["prunable"] = True
    worktrees = [b["path"] for b in wt_blocks]
    if len(worktrees) < 2 or wt == worktrees[0] or wt not in worktrees[1:]:
        raise ValueError(
            f"WORKTREE_RESET_UNSAFE: {wt} is main checkout or not a registered secondary worktree"
        )
    target_block = next(b for b in wt_blocks[1:] if b["path"] == wt)
    if target_block["locked"] or target_block["prunable"]:
        raise ValueError(
            f"WORKTREE_RESET_UNSAFE: worktree {wt} is locked or prunable in git"
        )
    main_wt = worktrees[0]
    branch_res = _git_clean_cmd(wt, "branch", "--show-current")
    wt_branch = branch_res.stdout.strip() if branch_res.returncode == 0 else ""
    if not wt_branch:
        raise ValueError(f"WORKTREE_RESET_UNSAFE: detached HEAD worktree disallowed: {wt}")
    protected = {"main", "master"}
    origin_head = _git_clean_cmd(
        main_wt, "symbolic-ref", "-q", "refs/remotes/origin/HEAD"
    ).stdout.strip()
    if origin_head.startswith("refs/remotes/origin/"):
        protected.add(origin_head.removeprefix("refs/remotes/origin/"))
    if wt_branch in protected or wt_branch.startswith("release/"):
        raise ValueError(
            f"WORKTREE_RESET_UNSAFE: refusing to reset protected branch {wt_branch!r}"
        )
    wt_common_res = _git_clean_cmd(wt, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if wt_common_res.returncode != 0:
        raise ValueError("WORKTREE_RESET_UNSAFE: failed resolving worktree git-common-dir")
    wt_common = Path(wt_common_res.stdout.strip()).resolve()
    recorded_repo = manifest.get("repo_path")
    if not recorded_repo:
        raise ValueError("WORKTREE_RESET_UNSAFE: manifest is missing repo_path")
    rec_path = Path(recorded_repo)
    if not rec_path.is_dir():
        raise ValueError(
            f"WORKTREE_RESET_UNSAFE: manifest repo_path does not exist: {recorded_repo}"
        )
    assert_git_no_replace_or_grafts(rec_path, error_prefix="WORKTREE_RESET_UNSAFE")
    rec_common_res = _git_clean_cmd(
        rec_path, "rev-parse", "--path-format=absolute", "--git-common-dir"
    )
    if rec_common_res.returncode != 0:
        raise ValueError(
            f"WORKTREE_RESET_UNSAFE: manifest repo_path is not a git repo: {recorded_repo}"
        )
    if Path(rec_common_res.stdout.strip()).resolve() != wt_common:
        raise ValueError(
            f"WORKTREE_RESET_UNSAFE: worktree {wt} belongs to a different repository"
        )
    recorded_branch = manifest.get("git_branch")
    if not recorded_branch:
        raise ValueError("WORKTREE_RESET_UNSAFE: manifest is missing git_branch")
    if wt_branch != recorded_branch:
        raise ValueError(
            f"WORKTREE_RESET_UNSAFE: worktree branch {wt_branch!r} != manifest branch "
            f"{recorded_branch!r}"
        )
    recorded_sha = str(manifest.get("git_sha") or "").strip().lower()
    if not _GIT_SHA40_RE.fullmatch(recorded_sha):
        raise ValueError("WORKTREE_RESET_UNSAFE: manifest is missing valid 40-char git_sha")
    head_res = _git_clean_cmd(wt, "rev-parse", "HEAD")
    live_sha = head_res.stdout.strip().lower() if head_res.returncode == 0 else ""
    if live_sha != recorded_sha:
        raise ValueError(
            f"WORKTREE_RESET_UNSAFE: worktree HEAD {live_sha[:12]} != manifest git_sha "
            f"{recorded_sha[:12]}"
        )
    _assert_worktree_tree_matches_head(wt)
    return main_wt, wt


def _execute_remove_worktree(main_wt: Path, wt: Path) -> None:
    _assert_worktree_tree_matches_head(wt)
    remove_res = _git_clean_cmd(main_wt, "worktree", "remove", str(wt))
    if remove_res.returncode != 0 or wt.exists():
        raise ValueError(
            f"WORKTREE_RESET_UNSAFE: git worktree remove failed: {remove_res.stderr.strip()}"
        )


def record_verdict(
    run_id,
    verdict,
    reason,
    project,
    failure_class=None,
    decision_id=None,
    *,
    reset_worktree=None,
    ablation_runs=None,
    baseline_run_id=None,
    strict_simplicity=False,
):
    runs_base = Path(os.getenv("EXPKIT_RUNS_ROOT", DEFAULT_RUNS_ROOT))
    runs_root, run_dir = resolve_run_dir(runs_base, project, run_id)
    manifest_path = run_dir / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError(f"unknown run_id: {run_id}")
    if not reason.strip():
        raise ValueError("reason must not be empty")
    if reset_worktree is not None and verdict != "discard":
        raise ValueError(
            "RESET_WORKTREE_ONLY_FOR_DISCARD: --reset-worktree is only valid for discard verdicts"
        )
    if ablation_runs is not None and verdict != "keep":
        raise ValueError(
            "ABLATION_ONLY_FOR_KEEP: --ablation-json is only valid for keep verdicts"
        )
    try:
        manifest, _, _ = read_strict_json_file(
            manifest_path, str(manifest_path), stop_at=run_dir, require_single_link=True
        )
    except (OSError, ValueError) as error:
        raise ValueError(f"invalid manifest.json for {run_id}: {error}") from error
    if not isinstance(manifest, dict):
        raise ValueError(f"invalid manifest.json for {run_id}: must be object")  # noqa: TRY004
    if "run_id" in manifest and manifest["run_id"] != run_id:
        raise ValueError(
            f"MANIFEST_MISMATCH: manifest run_id={manifest['run_id']!r} != {run_id!r}"
        )
    if "project" in manifest and manifest["project"] != project:
        raise ValueError(
            f"MANIFEST_MISMATCH: manifest project={manifest['project']!r} != {project!r}"
        )
    records_root = Path(os.getenv("EXPKIT_RECORDS_ROOT", DEFAULT_RECORDS_ROOT))
    pending_wt_remove = None
    if verdict == "discard" and reset_worktree is not None:
        if manifest.get("project") != project or manifest.get("run_id") != run_id:
            raise ValueError(
                "WORKTREE_RESET_UNSAFE: manifest must explicitly match project and run_id"
            )
        pending_wt_remove = _validate_discard_worktree(
            reset_worktree, manifest, records_root=records_root, runs_root=runs_base
        )
    if verdict == "keep" and manifest.get("stage") == "scout":
        raise ValueError("SCOUT_CANNOT_KEEP: scout runs cannot be kept")
    contract = None
    if verdict == "keep":
        cfg_rel = manifest.get("config_path")
        config_path = run_dir / "code" / (cfg_rel if isinstance(cfg_rel, str) else "")
        for rp_key in ("repo_path", "repo_root"):
            if rp_key in manifest and (
                not isinstance(manifest[rp_key], str) or not manifest[rp_key].strip()
            ):
                raise ValueError(f"CONTRACT_TAMPERED: manifest {rp_key} is null or empty")
        recorded = manifest.get("repo_path") or manifest.get("repo_root")
        trunk_repo = Path(recorded) if recorded else None
        if "EXPKIT_DATA_ROOT" in os.environ:
            chosen_data_root = os.environ["EXPKIT_DATA_ROOT"]
        elif "BASELINE_DATA_ROOT" in os.environ:
            chosen_data_root = os.environ["BASELINE_DATA_ROOT"]
        elif manifest.get("data_root") is not None:
            chosen_data_root = manifest["data_root"]
        else:
            chosen_data_root = None
        contract = validate_contract_gate(
            run_dir / "code",
            claim=manifest.get("claim_id"),
            config_path=config_path,
            command=manifest.get("command"),
            manifest=manifest,
            trunk_repo=trunk_repo,
            verify_manifest_data=True,
            data_root=chosen_data_root,
        )
        if (
            "exec_status" not in manifest
            or not isinstance(manifest.get("exec_status"), str)
            or effective_exec_status(manifest) != "ok"
        ):
            raise ValueError(
                f"RUN_NOT_OK: cannot keep run {run_id} with "
                f"exec_status={manifest.get('exec_status')!r}"
            )
    ensure_records_repo(records_root, project)
    project_dir = records_root / project
    project_dir.mkdir(parents=True, exist_ok=True)
    if verdict == "keep":
        require_receipt("R4", project_dir=project_dir, root=run_dir, run_id=run_id)
        if isinstance(contract, dict):
            _check_target_slices_for_keep(
                project, run_id, manifest, run_dir, runs_root, project_dir, contract,
                baseline_run_id,
            )
        _check_ablation_for_keep(
            project, run_id, ablation_runs, run_dir, runs_root, manifest, project_dir, contract
        )
        if strict_simplicity:
            _check_strict_simplicity(run_id, manifest, run_dir, runs_root, project_dir)
    now = datetime.datetime.now().astimezone()
    user = os.getenv("USER", "unknown")
    by = f"agent:{user}" if os.getenv("EXPKIT_AGENT") == "1" else user
    failure_class = (
        failure_class
        or manifest.get("failure_class")
        or ("data_refuted" if verdict == "discard" else None)
    )
    entry = {
        "failure_class": failure_class,
        "decision_id": decision_id,
        "run_id": run_id,
        "verdict": verdict,
        "reason": reason,
        "by": by,
        "at": now.isoformat(),
    }
    with (project_dir / "verdicts.jsonl").open("a") as stream:
        stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
    if verdict == "discard":
        with (project_dir / "DEAD_ENDS.md").open("a") as stream:
            stream.write(f"- {run_id}（{manifest.get('git_branch')}，{now.date()}）\n")
            stream.write(f"  原因：{reason}\n")
    from .v2_memory import _append, compile_recall

    recall = project_dir / "RECALL.md"
    import hashlib

    _append(
        project_dir / "decisions.jsonl",
        {
            "event": "verdict",
            "ts": now.isoformat(),
            "run_id": run_id,
            "verdict": verdict,
            "failure_class": failure_class,
            "outcome_run_id": run_id,
            "decision_id": decision_id,
            "recall_sha": hashlib.sha256(
                recall.read_bytes() if recall.exists() else b""
            ).hexdigest()[:16],
        },
    )
    compile_recall(project, runs_root=runs_base, records_root=records_root)
    if pending_wt_remove is not None:
        _execute_remove_worktree(*pending_wt_remove)


def read_project_config(project_dir):
    path = project_dir / "project.toml"
    if not path.exists():
        path.write_bytes(project_config_template())

    return tomllib.loads(path.read_text())


def project_config_template():
    return files("expkit").joinpath("templates/records__project.toml").read_bytes()


def test_read_count(project_dir, run_id):
    path = project_dir / "test_reads.jsonl"
    if not path.exists():
        return 0
    return sum(
        1
        for line in path.read_text().splitlines()
        if line.strip()
        and json.loads(line).get("run_id") == run_id
        and json.loads(line).get("event") == "start"
    )


def build_ledger(project, import_mlflow=False):
    runs_root = Path(os.getenv("EXPKIT_RUNS_ROOT", DEFAULT_RUNS_ROOT)) / project
    records_root = Path(os.getenv("EXPKIT_RECORDS_ROOT", DEFAULT_RECORDS_ROOT))
    ensure_records_repo(records_root, project)
    project_dir = records_root / project
    project_dir.mkdir(parents=True, exist_ok=True)
    config = read_project_config(project_dir)
    verdicts = {}
    verdict_path = project_dir / "verdicts.jsonl"
    if verdict_path.exists():
        for line in verdict_path.read_text().splitlines():
            item = json.loads(line)
            verdicts[item["run_id"]] = item["verdict"]
    skeletons = {
        "CLAIMS.md": "# Claims\n\nRecord claims and their supporting evidence.\n",
        "DEAD_ENDS.md": "# Dead ends\n\nRecord approaches that did not work and why.\n",
    }
    for name, body in skeletons.items():
        path = project_dir / name
        if not path.exists():
            path.write_text(body)
    rows = []
    for manifest_path in sorted(runs_root.glob("*/manifest.json")):
        manifest = json.loads(manifest_path.read_text())
        final_metrics, metrics_error = read_metrics(manifest_path.parent)
        status = effective_exec_status(manifest)
        rows.append(
            {
                **manifest,
                "final_metrics": final_metrics,
                "metrics_error": metrics_error,
                "effective_exec_status": status,
                "verdict": verdicts.get(manifest["run_id"], "pending"),
                "test_reads": test_read_count(project_dir, manifest["run_id"]),
                "effective_verdict": "crash"
                if status in ("failed", "lost")
                else verdicts.get(manifest["run_id"], "pending"),
            }
        )
    baseline_ids = set(config.get("baseline_runs", []))
    metric = config.get("primary_metric", "")
    baselines = [
        row
        for row in rows
        if row["run_id"] in baseline_ids
        and row["effective_exec_status"] == "ok"
        and row["final_metrics"]
        and metric in row["final_metrics"]
    ]
    baseline_value = (
        sum(row["final_metrics"][metric] for row in baselines) / len(baselines)
        if baselines
        else None
    )
    for row in rows:
        row["delta_vs_baseline"] = None
        row["simplicity_flag"] = None
        if row["effective_exec_status"] != "ok":
            continue
        delta, flag = _compute_simplicity_flag(row, baselines, config, baseline_value)
        row["delta_vs_baseline"] = delta
        row["simplicity_flag"] = flag
    failure_streaks = {}
    threshold = config.get("delta", 0.5)
    for row in rows:
        claim = row.get("claim_id")
        if not claim or row["effective_exec_status"] != "ok":
            continue
        verdict = row["verdict"]
        delta = row["delta_vs_baseline"]
        if verdict == "keep" or (verdict != "discard" and delta is not None and delta >= threshold):
            failure_streaks[claim] = 0
        elif row.get("stage") == "exploratory" and (
            verdict == "discard" or (delta is not None and delta < threshold)
        ):
            failure_streaks[claim] = failure_streaks.get(claim, 0) + 1
    for row in rows:
        row["premise_stall"] = failure_streaks.get(row.get("claim_id"), 0) >= 2
    ledger_text = "".join(json.dumps(row, sort_keys=True, allow_nan=False) + "\n" for row in rows)
    metric_names = sorted(
        {name for row in rows if row["final_metrics"] for name in row["final_metrics"]}
    )
    columns = [
        "run_id",
        "git_branch",
        "stage",
        "claim_id",
        "effective_exec_status",
        "exit_code",
        "added_lines",
        "deleted_lines",
        "effective_verdict",
        "test_reads",
        "delta_vs_baseline",
        "simplicity_flag",
        "premise_stall",
        *metric_names,
    ]
    lines = [
        "本文件由 expkit ledger build 自动生成，请勿手改",
        f"测试集累计读取 {sum(row['test_reads'] for row in rows)} 次",
    ]
    if metric and not baselines:
        lines.append("⚠ 基线无效：baseline_runs 中没有成功且含主指标的运行")
    lines.extend(
        ["", "| " + " | ".join(columns) + " |", "|" + "|".join("---" for _ in columns) + "|"]
    )
    for row in rows:
        diff = row.get("diff_vs_base") or {}
        values = [
            row.get("run_id"),
            row.get("git_branch"),
            row.get("stage"),
            row.get("claim_id"),
            row.get("effective_exec_status"),
            row.get("exit_code"),
            diff.get("added_lines"),
            diff.get("deleted_lines"),
            row["effective_verdict"],
            row["test_reads"],
            row["delta_vs_baseline"],
            row["simplicity_flag"],
            "[PREMISE_STALL]" if row["premise_stall"] else "",
        ]
        values.extend((row["final_metrics"] or {}).get(name, "") for name in metric_names)
        lines.append(
            "| "
            + " | ".join(
                "" if value is None else f"{value:.4f}" if isinstance(value, float) else str(value)
                for value in values
            )
            + " |"
        )
    markdown_text = render_markdown(lines)
    atomic_write_text(project_dir / "ledger.jsonl", ledger_text)
    atomic_write_text(project_dir / "00-实验记录.md", markdown_text)
    command("git", "add", f"{project}/", cwd=records_root)
    if command("git", "diff", "--cached", "--quiet", cwd=records_root, check=False).returncode:
        command(
            "git",
            "-c",
            "user.name=expkit",
            "-c",
            "user.email=expkit@localhost",
            "commit",
            "-m",
            f"ledger: {project} {len(rows)} runs",
            cwd=records_root,
        )
    if import_mlflow:
        import_ledger_to_mlflow(project, rows)
    return len(rows)
