import datetime
import json
import math
import os
import re
import tomllib
from importlib.resources import files
from pathlib import Path

from .audit import require_receipt
from .checks import (
    _is_link_or_reparse,
    assert_leave_one_out_ablation,
    assert_target_slices_pass,
    load_json_no_dups,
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

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_GIT_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
_PROV_COMPARE_KEYS = ("data_hash", "split_manifest_hash", "eval_version")


def render_markdown(lines):
    return "\n".join(lines) + "\n"


def is_finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def read_metrics(run_dir):
    final_path = run_dir / "final_metrics.json"
    history_path = run_dir / "metrics.jsonl"
    try:
        final_metrics = (
            load_json_no_dups(final_path.read_text(), str(final_path))
            if final_path.exists()
            else None
        )
        if final_metrics is not None:
            if not isinstance(final_metrics, dict):
                raise ValueError("final_metrics.json must be an object")
            for name, value in final_metrics.items():
                if not isinstance(name, str) or not is_finite_number(value):
                    raise ValueError(f"final_metrics.json invalid value for {name!r}")
        if history_path.exists():
            for line_number, line in enumerate(history_path.read_text().splitlines(), 1):
                item = json.loads(line)
                if (
                    not isinstance(item, dict)
                    or not isinstance(item.get("step"), int)
                    or not isinstance(item.get("name"), str)
                    or not is_finite_number(item.get("value"))
                ):
                    raise ValueError(
                        f"metrics.jsonl line {line_number}: expected step, name, "
                        "and finite numeric value"
                    )
                if "epoch" in item and not isinstance(item["epoch"], int):
                    raise ValueError(f"metrics.jsonl line {line_number}: epoch must be an integer")
    except (ValueError, TypeError, json.JSONDecodeError) as error:
        return None, str(error)
    return final_metrics, None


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
    final_metrics, metrics_error = read_metrics(run_dir)
    if metrics_error or not final_metrics or metric not in final_metrics:
        raise GuardError(
            "SIMPLICITY_EVIDENCE_MISSING",
            f"run {run_id} is missing valid final_metrics.json[{metric!r}] for --strict-simplicity",
        )
    baseline_ids = set(config.get("baseline_runs", []))
    baselines = []
    for base_id in sorted(baseline_ids):
        base_dir = runs_root / str(base_id)
        base_manifest_path = base_dir / "manifest.json"
        if not base_manifest_path.is_file():
            continue
        base_manifest = json.loads(base_manifest_path.read_text())
        base_metrics, base_err = read_metrics(base_dir)
        if (
            effective_exec_status(base_manifest) == "ok"
            and not base_err
            and base_metrics
            and metric in base_metrics
        ):
            baselines.append({**base_manifest, "final_metrics": base_metrics})
    if not baselines:
        raise GuardError(
            "SIMPLICITY_EVIDENCE_MISSING",
            "no valid baseline_runs with primary_metric available for --strict-simplicity",
        )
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
    if not cand_path.is_file():
        raise GuardError(
            "TARGET_SLICE_MISSING",
            f"contract requires target_slices but {cand_path.name} is missing for run {run_id}",
        )
    try:
        cand_metrics = load_json_no_dups(cand_path.read_text(), str(cand_path))
    except (OSError, ValueError) as error:
        raise GuardError(
            "TARGET_SLICE_MISSING", f"invalid candidate slice_metrics.json: {error}"
        ) from error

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
    if resolved_base in {".", ".."} or not _RUN_ID_RE.fullmatch(resolved_base):
        raise GuardError(
            "TARGET_SLICE_MISSING",
            f"baseline_run_id must be a single run directory name: {resolved_base!r}",
        )
    base_dir = runs_root / resolved_base
    if _is_link_or_reparse(base_dir) or not base_dir.is_dir():
        raise GuardError(
            "TARGET_SLICE_MISSING", f"baseline run directory does not exist: {resolved_base!r}"
        )
    if base_dir.resolve().parent != runs_root.resolve():
        raise GuardError(
            "TARGET_SLICE_MISSING",
            f"baseline run {resolved_base!r} escapes project runs root",
        )
    if os.path.samefile(run_dir, base_dir):
        raise GuardError(
            "TARGET_SLICE_MISSING", "baseline_run_id cannot resolve to candidate run directory"
        )

    base_manifest_path = base_dir / "manifest.json"
    if not base_manifest_path.is_file():
        raise GuardError(
            "TARGET_SLICE_MISSING", f"baseline run {resolved_base!r} is missing manifest.json"
        )
    try:
        base_manifest = load_json_no_dups(base_manifest_path.read_text(), str(base_manifest_path))
    except (OSError, ValueError) as error:
        raise GuardError(
            "TARGET_SLICE_MISSING", f"invalid baseline manifest.json: {error}"
        ) from error
    if not isinstance(base_manifest, dict) or base_manifest.get("run_id") != resolved_base:
        raise GuardError(
            "TARGET_SLICE_MISSING",
            f"baseline manifest run_id mismatch for {resolved_base!r}",
        )
    if effective_exec_status(base_manifest) != "ok":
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
    cand_final, cand_err = read_metrics(run_dir)
    base_final, base_err = read_metrics(base_dir)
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
    overall_delta = (
        (cand_final[primary_metric] - base_final[primary_metric])
        if higher_is_better
        else (base_final[primary_metric] - cand_final[primary_metric])
    )
    overall_passed = overall_delta >= -1e-12

    base_path = base_dir / "slice_metrics.json"
    if not base_path.is_file():
        raise GuardError(
            "TARGET_SLICE_MISSING",
            f"baseline run {resolved_base!r} is missing slice_metrics.json",
        )
    try:
        base_metrics = load_json_no_dups(base_path.read_text(), str(base_path))
    except (OSError, ValueError) as error:
        raise GuardError(
            "TARGET_SLICE_MISSING", f"invalid baseline slice_metrics.json: {error}"
        ) from error
    assert_target_slices_pass(
        cand_metrics, base_metrics, slices_spec, overall_passed=overall_passed
    )


def _discover_candidate_modules(run_dir, manifest):
    ignored = {"__init__.py", "registry.py"}
    mods = set()
    modules_dir = run_dir / "code" / "modules"
    if modules_dir.is_dir():
        for path in sorted(modules_dir.rglob("*.py")):
            if path.name.casefold() not in ignored:
                mods.add(path.relative_to(modules_dir).with_suffix("").as_posix())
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


def _check_ablation_for_keep(ablation_runs, run_dir, runs_root, manifest, project_dir, contract):
    discovered_mods = _discover_candidate_modules(run_dir, manifest)
    if ablation_runs is None:
        if len(discovered_mods) >= 2:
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
    config = read_project_config(project_dir)
    proj_pol = config.get("ablation") if isinstance(config.get("ablation"), dict) else {}
    cont_pol = (
        contract.get("ablation_policy")
        if isinstance(contract, dict) and isinstance(contract.get("ablation_policy"), dict)
        else {}
    )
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
    min_modules = max(2, proj_pol.get("min_modules", 2), cont_pol.get("min_modules", 2))
    modes = {
        m for m in (proj_pol.get("variance_mode"), cont_pol.get("variance_mode")) if m is not None
    }
    if modes - {"stochastic", "deterministic"}:
        raise ValueError(f"invalid ablation variance_mode: {sorted(modes)}")
    variance_mode = "stochastic" if ("stochastic" in modes or not modes) else "deterministic"

    full_runs = ablation_runs["full_runs"]
    minus_runs = ablation_runs["minus_module_runs"]
    if len(discovered_mods) >= 2 and isinstance(minus_runs, dict):
        covered = set(minus_runs.keys()) | {
            f"mod_{k}" if not str(k).startswith("mod_") else str(k) for k in minus_runs
        }
        missing = [m for m in discovered_mods if m not in covered]
        if missing:
            raise GuardError(
                "ABLATION_INSUFFICIENT_MODULES",
                f"ablation evidence missing active modules: {missing}",
            )

    # Bind ablation evidence to the real candidate run (seed, metric, and optional run_id refs)
    cand_seed = manifest.get("seed")
    cand_final, _ = read_metrics(run_dir)
    primary_metric = str(config.get("primary_metric", "")).strip()
    higher_is_better = config.get("higher_is_better")
    if isinstance(full_runs, list) and cand_seed is not None:
        matched = [
            r for r in full_runs if isinstance(r, dict) and r.get("seed") == cand_seed
        ]
        if not matched:
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH",
                f"candidate seed {cand_seed!r} is missing from ablation full_runs",
            )
        expected_err = (
            cand_final.get(primary_metric)
            if (cand_final and higher_is_better is False and primary_metric in cand_final)
            else (cand_final.get("val_error") if cand_final else None)
        )
        if (
            expected_err is not None
            and is_finite_number(matched[0].get("val_error"))
            and not math.isclose(
                float(matched[0]["val_error"]),
                float(expected_err),
                rel_tol=1e-6,
                abs_tol=1e-9,
            )
        ):
            raise GuardError(
                "ABLATION_EVIDENCE_MISMATCH",
                f"ablation full_runs val_error={matched[0]['val_error']} != candidate "
                f"final_metrics={expected_err}",
            )
    if isinstance(full_runs, list) and isinstance(minus_runs, dict):
        all_entries = [*full_runs]
        for arm in minus_runs.values():
            if isinstance(arm, list):
                all_entries.extend(arm)
        for entry in all_entries:
            if isinstance(entry, dict) and entry.get("run_id") is not None:
                ref_id = str(entry["run_id"])
                if ref_id in {".", ".."} or not _RUN_ID_RE.fullmatch(ref_id):
                    raise GuardError("ABLATION_EVIDENCE_MISMATCH", f"invalid run_id {ref_id!r}")
                ref_dir = runs_root / ref_id
                ref_mf_path = ref_dir / "manifest.json"
                if not ref_mf_path.is_file():
                    raise GuardError(
                        "ABLATION_EVIDENCE_MISMATCH", f"referenced ablation run missing: {ref_id}"
                    )
                ref_mf = load_json_no_dups(ref_mf_path.read_text(), str(ref_mf_path))
                if (
                    not isinstance(ref_mf, dict)
                    or ref_mf.get("run_id") != ref_id
                    or (
                        manifest.get("project")
                        and ref_mf.get("project") != manifest.get("project")
                    )
                    or effective_exec_status(ref_mf) != "ok"
                    or ref_mf.get("seed") != entry.get("seed")
                ):
                    raise GuardError(
                        "ABLATION_EVIDENCE_MISMATCH",
                        f"ablation run {ref_id} status/project/seed does not match evidence",
                    )

    assert_leave_one_out_ablation(
        full_runs,
        minus_runs,
        min_seeds=min_seeds,
        z=z,
        variance_mode=variance_mode,
        min_modules=min_modules,
    )


def _safe_remove_discarded_worktree(reset_worktree, manifest, records_root=None, runs_root=None):
    raw_str = os.fspath(reset_worktree) if isinstance(reset_worktree, (str, os.PathLike)) else ""
    if not isinstance(raw_str, str) or not raw_str.strip():
        raise ValueError("WORKTREE_RESET_UNSAFE: reset_worktree path must be non-empty")
    raw_path = Path(raw_str)
    for anc in (raw_path, *raw_path.parents):
        if _is_link_or_reparse(anc):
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
    if effective_exec_status(manifest) not in {"ok", "failed", "lost"}:
        raise ValueError(
            f"WORKTREE_RESET_UNSAFE: run exec_status={manifest.get('exec_status')!r} "
            "is not terminated"
        )
    git_pointer = wt / ".git"
    if _is_link_or_reparse(git_pointer) or not git_pointer.is_file():
        raise ValueError(
            f"WORKTREE_RESET_UNSAFE: {wt} is not a linked secondary worktree (.git file missing)"
        )
    top_res = command("git", "-C", str(wt), "rev-parse", "--show-toplevel", check=False)
    if top_res.returncode != 0 or Path(top_res.stdout.strip()).resolve() != wt:
        raise ValueError(f"WORKTREE_RESET_UNSAFE: {wt} is not a git worktree root")
    wt_list_res = command("git", "-C", str(wt), "worktree", "list", "--porcelain", check=False)
    if wt_list_res.returncode != 0:
        raise ValueError(f"WORKTREE_RESET_UNSAFE: git worktree list failed: {wt_list_res.stderr}")
    worktrees = [
        Path(line[len("worktree ") :].strip()).resolve()
        for line in wt_list_res.stdout.splitlines()
        if line.startswith("worktree ")
    ]
    if len(worktrees) < 2 or wt == worktrees[0] or wt not in worktrees[1:]:
        raise ValueError(
            f"WORKTREE_RESET_UNSAFE: {wt} is main checkout or not a registered secondary worktree"
        )
    main_wt = worktrees[0]
    branch_res = command("git", "-C", str(wt), "branch", "--show-current", check=False)
    wt_branch = branch_res.stdout.strip() if branch_res.returncode == 0 else ""
    if not wt_branch:
        raise ValueError(f"WORKTREE_RESET_UNSAFE: detached HEAD worktree disallowed: {wt}")
    protected = {"main", "master"}
    origin_head = command(
        "git", "-C", str(main_wt), "symbolic-ref", "-q", "refs/remotes/origin/HEAD", check=False
    ).stdout.strip()
    if origin_head.startswith("refs/remotes/origin/"):
        protected.add(origin_head.removeprefix("refs/remotes/origin/"))
    if wt_branch in protected or wt_branch.startswith("release/"):
        raise ValueError(
            f"WORKTREE_RESET_UNSAFE: refusing to reset protected branch {wt_branch!r}"
        )
    wt_common_res = command(
        "git", "-C", str(wt), "rev-parse", "--path-format=absolute", "--git-common-dir", check=False
    )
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
    rec_common_res = command(
        "git",
        "-C",
        str(rec_path),
        "rev-parse",
        "--path-format=absolute",
        "--git-common-dir",
        check=False,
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
    head_res = command("git", "-C", str(wt), "rev-parse", "HEAD", check=False)
    live_sha = head_res.stdout.strip().lower() if head_res.returncode == 0 else ""
    if live_sha != recorded_sha:
        raise ValueError(
            f"WORKTREE_RESET_UNSAFE: worktree HEAD {live_sha[:12]} != manifest git_sha "
            f"{recorded_sha[:12]}"
        )
    status_res = command(
        "git",
        "-C",
        str(wt),
        "status",
        "--porcelain",
        "--ignored",
        "--untracked-files=all",
        check=False,
    )
    if status_res.returncode != 0 or status_res.stdout.strip():
        raise ValueError(
            f"WORKTREE_RESET_UNSAFE: worktree has uncommitted, untracked, or ignored files: {wt}"
        )
    remove_res = command(
        "git", "-C", str(main_wt), "worktree", "remove", str(wt), check=False
    )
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
    runs_root = Path(os.getenv("EXPKIT_RUNS_ROOT", DEFAULT_RUNS_ROOT)) / project
    run_dir = runs_root / run_id
    manifest_path = run_dir / "manifest.json"
    if not manifest_path.is_file():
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
        manifest = load_json_no_dups(manifest_path.read_text(), str(manifest_path))
    except (OSError, ValueError) as error:
        raise ValueError(f"invalid manifest.json for {run_id}: {error}") from error
    if not isinstance(manifest, dict):
        raise ValueError(f"invalid manifest.json for {run_id}: must be object")  # noqa: TRY004
    if verdict == "keep" and manifest.get("stage") == "scout":
        raise ValueError("SCOUT_CANNOT_KEEP: scout runs cannot be kept")
    if (
        verdict == "keep"
        and manifest.get("exec_status") is not None
        and effective_exec_status(manifest) != "ok"
    ):
        raise ValueError(
            f"RUN_NOT_OK: cannot keep run {run_id} with exec_status={manifest.get('exec_status')!r}"
        )
    contract = None
    if verdict == "keep":
        config_path = run_dir / "code" / manifest.get("config_path", "")
        recorded = manifest.get("repo_path") or manifest.get("repo_root")
        trunk_repo = Path(recorded) if recorded else None
        contract = validate_contract_gate(
            run_dir / "code",
            claim=manifest.get("claim_id"),
            config_path=config_path,
            command=manifest.get("command"),
            manifest=manifest,
            trunk_repo=trunk_repo,
            verify_manifest_data=(
                ("EXPKIT_DATA_ROOT" in os.environ) or ("BASELINE_DATA_ROOT" in os.environ)
            ),
        )
    records_root = Path(os.getenv("EXPKIT_RECORDS_ROOT", DEFAULT_RECORDS_ROOT))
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
            ablation_runs, run_dir, runs_root, manifest, project_dir, contract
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
    compile_recall(project, runs_root=runs_root.parent, records_root=records_root)
    if verdict == "discard" and reset_worktree is not None:
        _safe_remove_discarded_worktree(
            reset_worktree, manifest, records_root=records_root, runs_root=runs_root.parent
        )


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
