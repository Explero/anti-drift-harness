import ast
import errno
import hashlib
import json
import math
import numbers
import os
import re
import stat
import statistics
import unicodedata
from collections.abc import Mapping
from pathlib import Path

from ._strict_io import (
    assert_no_link_ancestors,
    load_json_no_dups,
    read_bytes_no_symlink,
)
from ._strict_io import (
    is_link_or_reparse as _is_link_or_reparse,
)
from .chem import check_split_tanimoto_leakage  # noqa: F401
from .v1_guards import GuardError

_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_SHA256SUM_LINE_RE = re.compile(r"^([0-9a-fA-F]{64}) ([ *])(.+)$")
_TARGET_SLICE_KEYS = frozenset({"name", "metric", "direction", "min_delta", "min_n"})
_WIN_RESERVED_RE = re.compile(
    r"^(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9\u00b2\u00b3\u00b9])$",
    re.IGNORECASE,
)
_BOUNDARY_TOL = 1e-12


def _is_win_reserved_segment(part: str) -> bool:
    stem = part.split(".", 1)[0].rstrip(" ")
    if _WIN_RESERVED_RE.fullmatch(stem):
        return True
    isreserved = getattr(os.path, "isreserved", None)
    return bool(isreserved is not None and isreserved(part))

_REDLINE_KEYS = {
    "field",
    "op",
    "limit",
    "ref_field",
    "max_exclusive",
    "min",
    "max",
    "min_inclusive",
    "max_inclusive",
}


def validate_redline_rule(rule):
    if not isinstance(rule, dict):
        raise ValueError("invalid redline rule: expected a dict")  # noqa: TRY004
    if "field" not in rule or not isinstance(rule["field"], str) or not rule["field"].strip():
        raise ValueError("invalid redline rule: field is required")
    unknown = set(rule) - _REDLINE_KEYS
    if unknown:
        raise ValueError(f"invalid redline rule: unknown keys {sorted(unknown)}")
    keys = set(rule) - {"field"}
    if keys == {"max_exclusive"}:
        if rule["max_exclusive"] is None:
            raise ValueError("invalid redline rule: bound cannot be None")
    elif keys in ({"op", "limit"}, {"op", "ref_field"}):
        if rule["op"] not in {"<", "<=", ">", ">="} or rule[next(iter(keys - {"op"}))] is None:
            raise ValueError("invalid redline rule: invalid op bound")
    elif keys and keys <= {"min", "max", "min_inclusive", "max_inclusive"}:
        if ("min" in keys and "min_inclusive" in keys) or (
            "max" in keys and "max_inclusive" in keys
        ):
            raise ValueError("invalid redline rule: duplicate bound types")
        if any(rule[key] is None for key in keys):
            raise ValueError("invalid redline rule: bound cannot be None")
    else:
        raise ValueError("invalid redline rule: invalid bound types")
    return True


def assert_no_silent_defaults(paths, protected_fields):
    from pathlib import Path

    roots = [paths] if isinstance(paths, (str, Path)) else list(paths)
    protected = {str(field).lower() for field in protected_fields}
    offenders = []
    for root_value in roots:
        root = Path(root_value)
        candidates = [root] if root.is_file() and root.suffix == ".py" else []
        if root.is_dir():
            for directory, child_dirs, filenames in os.walk(root):
                child_dirs[:] = [
                    name for name in child_dirs if name not in {".git", ".venv", "__pycache__"}
                ]
                candidates.extend(
                    Path(directory) / name for name in filenames if name.endswith(".py")
                )
        for path in candidates:
            tree = ast.parse(path.read_text(), filename=str(path))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"get", "setdefault"}
                    and len(node.args) >= 2
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                    and node.args[0].value.lower() in protected
                    and isinstance(node.args[1], ast.Constant)
                    and node.args[1].value is not None
                ):
                    offenders.append(f"{path}:{node.lineno}")
                if (
                    isinstance(node, ast.BoolOp)
                    and isinstance(node.op, ast.Or)
                    and len(node.values) >= 2
                ):
                    left = node.values[0]
                    field_names = set()
                    for child in ast.walk(left):
                        if (
                            isinstance(child, ast.Call)
                            and isinstance(child.func, ast.Attribute)
                            and child.func.attr in {"get", "setdefault"}
                            and child.args
                            and isinstance(child.args[0], ast.Constant)
                            and isinstance(child.args[0].value, str)
                        ):
                            field_names.add(child.args[0].value.lower())
                        elif isinstance(child, ast.Name):
                            field_names.add(child.id.lower())
                        elif isinstance(child, ast.Attribute):
                            field_names.add(child.attr.lower())
                    if field_names & protected and any(
                        isinstance(value, ast.Constant)
                        and isinstance(value.value, (str, int, float))
                        and not isinstance(value.value, bool)
                        and value.value is not None
                        for value in node.values[1:]
                    ):
                        offenders.append(f"{path}:{node.lineno}")
    if offenders:
        raise ValueError(
            f"silent defaults for protected fields at {', '.join(sorted(set(offenders)))}"
        )


def assert_physical_scale_and_disjoint(
    values,
    *,
    min_value=None,
    max_value=None,
    forbidden_reference_values=None,
    rtol=0.0,
    atol=1e-9,
    label="values",
):
    converted = []
    for index, value in enumerate(values):
        if isinstance(value, bool):
            raise ValueError(f"{label}[{index}] is bool: {value!r}")  # noqa: TRY004
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError(f"{label}[{index}] is not a finite number: {value!r}") from error
        if not math.isfinite(number):
            raise ValueError(f"{label}[{index}] is not finite: {number!r}")
        if (
            min_value is not None
            and number < min_value
            or max_value is not None
            and number > max_value
        ):
            raise ValueError(f"{label}[{index}] out of range: {number!r}")
        converted.append(number)
    if not converted:
        raise ValueError(f"{label} must not be empty")
    if forbidden_reference_values is not None:
        references = []
        for reference in forbidden_reference_values:
            if isinstance(reference, bool):
                continue
            try:
                reference = float(reference)
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(reference):
                references.append(reference)
        for index, number in enumerate(converted):
            if any(
                math.isclose(number, reference, rel_tol=rtol, abs_tol=atol)
                for reference in references
            ):
                raise ValueError(f"{label}[{index}] matches forbidden reference value: {number!r}")
    return converted


class QuickCheckError(AssertionError):
    pass


class _OutputDifference(QuickCheckError):
    def __init__(self, message):
        super().__init__(
            f"{message}; ensure flag=False skips candidate initialization and forward logic"
        )


def _assert_values_equal(base, off, location):
    import torch

    if isinstance(base, torch.Tensor) and isinstance(off, torch.Tensor):
        if not torch.equal(base, off):
            raise _OutputDifference(f"output differs at {location}")
        return
    if isinstance(base, dict) and isinstance(off, dict):
        if not base.keys() == off.keys():
            raise _OutputDifference(f"output dictionary keys differ at {location}")
        for key in base:
            _assert_values_equal(base[key], off[key], f"{location}[{key!r}]")
        return
    if isinstance(base, (tuple, list)) and type(base) is type(off):
        if not len(base) == len(off):
            raise _OutputDifference(f"output sequence lengths differ at {location}")
        for index, (base_item, off_item) in enumerate(zip(base, off)):
            _assert_values_equal(base_item, off_item, f"{location}[{index}]")
        return
    if isinstance(base, (float, int)) and isinstance(off, (float, int)):
        if not torch.equal(torch.as_tensor(base), torch.as_tensor(off)):
            raise _OutputDifference(f"output differs at {location}")
        return
    raise QuickCheckError(
        f"unsupported value types at {location}; return matching tensor, number, "
        "dictionary, or sequence types from forward_and_loss"
    )


def assert_flag_off_identical(
    build_model, forward_and_loss, batch, base_config, off_config, seed=0
):
    import torch

    results = []
    for config in (base_config, off_config):
        torch.manual_seed(seed)
        model = build_model(config)
        model.eval()
        output, loss = forward_and_loss(model, batch)
        results.append((output, loss))

    base_output, base_loss = results[0]
    off_output, off_loss = results[1]
    _assert_values_equal(base_output, off_output, "output")
    _assert_values_equal(base_loss, off_loss, "loss")


def assert_flag_on_differs(
    build_model, forward_and_loss, batch, base_config, on_config, seed=0, step_fn=None
):
    import torch

    """Compare eval outputs. Use step_fn(model, batch) to update only new parameters."""
    torch.manual_seed(seed)
    baseline = build_model(base_config).eval()
    torch.manual_seed(seed)
    base_output, _ = forward_and_loss(baseline, batch)
    torch.manual_seed(seed)
    candidate = build_model(on_config).eval()
    for step in (None, step_fn) if step_fn is not None else (None,):
        if step is not None:
            step(candidate, batch)
        torch.manual_seed(seed)
        output, _ = forward_and_loss(candidate.eval(), batch)
        try:
            _assert_values_equal(base_output, output, "output")
        except _OutputDifference:
            return
    raise ValueError(
        "flag=True produced output identical to flag=False baseline; "
        "verify the config flag is wired into forward() and new module parameters "
        "receive non-zero gradients in the optimizer"
    )


def assert_can_overfit(
    build_model,
    forward_and_loss,
    batch,
    config,
    loss_threshold,
    steps=200,
    lr=1e-3,
    seed=0,
):
    import torch

    torch.manual_seed(seed)
    model = build_model(config)
    model.train()
    optimizer = torch.optim.Adam(model.parameters(), lr=lr)
    first_loss = None
    last_loss = None

    for _ in range(steps):
        optimizer.zero_grad()
        _, loss = forward_and_loss(model, batch)
        if first_loss is None:
            first_loss = loss.detach().item()
        last_loss = loss.detach().item()
        if not loss.requires_grad:
            break
        loss.backward()
        optimizer.step()

    model.eval()
    with torch.no_grad():
        _, final_loss = forward_and_loss(model, batch)
    last_loss = final_loss.detach().item()
    if not last_loss < loss_threshold:
        raise QuickCheckError(
            f"model did not overfit: first loss={first_loss}, last loss={last_loss}; "
            "check batch targets, trainable parameters, and optimizer settings"
        )


def discover_module_files(modules_dir):
    from pathlib import Path

    return sorted(Path(modules_dir).glob("mod_*.py"))


def verify_discovered_modules(modules_dir, registered_module_names):
    files = discover_module_files(modules_dir)
    registered = set(registered_module_names)
    orphans = [
        path.name
        for path in files
        if path.stem not in registered and path.stem.removeprefix("mod_") not in registered
    ]
    if orphans:
        raise RuntimeError(f"unregistered module files: {', '.join(orphans)}")
    return [path.stem for path in files]


def assert_no_bandaid_comments(paths):
    import io
    import tokenize
    from pathlib import Path

    markers = ("# temporary hack", "# temp hack", "# bandaid", "# workaround: skip")
    roots = [paths] if isinstance(paths, (Path, str)) else paths
    offenders = []
    for root in roots:
        root = Path(root)
        if root.is_file():
            candidates = [root]
        else:
            candidates = []
            for directory, child_dirs, filenames in __import__("os").walk(root):
                child_dirs[:] = [
                    name for name in child_dirs if name not in {".venv", "__pycache__", ".git"}
                ]
                candidates.extend(
                    Path(directory) / name for name in filenames if name.endswith(".py")
                )
        for path in candidates:
            relative = path.relative_to(root) if root.is_dir() else path
            if any(part in {".venv", "__pycache__", ".git"} for part in relative.parts):
                continue
            for token in tokenize.generate_tokens(io.StringIO(path.read_text()).readline):
                if token.type == tokenize.COMMENT and any(
                    marker in token.string.lower() for marker in markers
                ):
                    offenders.append(f"{path}:{token.start[0]}")
    if offenders:
        raise ValueError(
            f"bandaid comments found at {', '.join(offenders)}; replace with a code-level fix"
        )


def _finite_number(value, label):
    if isinstance(value, (bool, str, bytes)) or type(value).__name__ == "bool_":
        raise ValueError(f"{label} must be a finite float")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(f"{label} must be a finite float") from error
    if not math.isfinite(number):
        raise ValueError(f"{label} must be a finite float")
    return number


def assert_conditioning_used(
    base_error,
    permuted_errors,
    *,
    cond_only_gain=None,
    min_degradation=None,
    min_frac=0.25,
    feature_name="conditioning",
):
    base = _finite_number(base_error, "base_error")
    try:
        permuted = list(permuted_errors)
    except TypeError as error:
        raise ValueError("permuted_errors must be a non-empty sequence") from error
    if not permuted:
        raise ValueError("permuted_errors must be a non-empty sequence")
    permuted = [_finite_number(value, "permuted_errors") for value in permuted]
    if min_degradation is not None:
        threshold = _finite_number(min_degradation, "min_degradation")
        if threshold <= 0:
            raise ValueError("min_degradation must be > 0")
    else:
        if cond_only_gain is None or _finite_number(cond_only_gain, "cond_only_gain") <= 0:
            raise ValueError("cond_only_gain must be > 0")
        fraction = _finite_number(min_frac, "min_frac")
        if fraction <= 0:
            raise ValueError("min_frac must be > 0")
        threshold = fraction * float(cond_only_gain)
    mean_drop = statistics.fmean(permuted) - base
    if mean_drop < threshold:
        raise ValueError(f"COND_IGNORED: {feature_name} mean degradation {mean_drop} < {threshold}")
    return mean_drop


def _train_id_digest(train_ids):
    try:
        values = sorted({str(value) for value in train_ids})
    except TypeError as error:
        raise ValueError("train_ids must be a non-empty iterable") from error
    if not values:
        raise ValueError("train_ids must be a non-empty iterable")
    payload = json.dumps(values).encode()
    return hashlib.sha256(payload).hexdigest(), len(values)


def stamp_train_fit(transform, train_ids):
    digest, count = _train_id_digest(train_ids)
    try:
        transform._expkit_fit_sha = digest
        transform._expkit_fit_n = count
    except (AttributeError, TypeError) as error:
        raise ValueError("transform must accept fit provenance attributes") from error
    return transform


def fit_on_train(transform, train_data, train_ids, train_targets=None):
    if len(train_data) != len({str(value) for value in train_ids}):
        raise ValueError("train_data length must match unique train_ids")
    if train_targets is None:
        transform.fit(train_data)
    else:
        transform.fit(train_data, train_targets)
    return stamp_train_fit(transform, train_ids)


def assert_train_fit_provenance(transforms, train_ids):
    expected_sha, expected_count = _train_id_digest(train_ids)
    if not hasattr(transforms, "values"):
        raise ValueError("transforms must be a non-empty mapping")
    values = list(transforms.values())
    if not values:
        raise ValueError("transforms must be a non-empty mapping")
    for transform in values:
        actual_sha = getattr(transform, "_expkit_fit_sha", None)
        if actual_sha is None:
            raise ValueError("FIT_UNSTAMPED: transform has no fit provenance")
        if actual_sha != expected_sha:
            raise ValueError("FIT_LEAK: transform fit provenance does not match train_ids")
        if getattr(transform, "_expkit_fit_n", None) != expected_count:
            raise ValueError("FIT_LEAK: transform fit count does not match train_ids")
    return True


def _run_field(run, name):
    if isinstance(run, dict):
        return run.get(name)
    return getattr(run, name, None)


def assert_non_vacuous_checks(
    results, *, expected_count, n_clusters=None, n_comparisons=1, alpha=0.05
):
    try:
        checks = list(results.values()) if isinstance(results, Mapping) else list(results)
    except TypeError as error:
        raise ValueError("results must be a collection") from error
    if (
        isinstance(expected_count, bool)
        or not isinstance(expected_count, int)
        or expected_count < 1
        or len(checks) != expected_count
    ):
        raise ValueError(f"expected {expected_count} checks, got {len(checks)}")
    for result in checks:
        if not (isinstance(result, bool) or type(result).__name__ == "bool_"):
            raise ValueError("checks must contain strictly boolean results")
        if bool(result) is not True:
            raise ValueError("one or more checks failed")
    for name, value in (("n_clusters", n_clusters), ("n_comparisons", n_comparisons)):
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, int) or value < 1
        ):
            raise ValueError(f"{name} must be an integer >= 1")
    if (
        isinstance(alpha, bool)
        or not isinstance(alpha, (int, float))
        or not math.isfinite(alpha)
        or not 0 < alpha < 1
    ):
        raise ValueError("alpha must be finite and between 0 and 1")
    if n_clusters is not None and 2 ** (-n_clusters) * n_comparisons >= alpha:
        raise ValueError("minimum attainable p-value is not below alpha")
    return True


def assert_seed_variance(values, *, variance_mode="stochastic", min_seeds=2, distinct_inits=None):
    if variance_mode not in {"stochastic", "multistart", "deterministic"}:
        raise ValueError("variance_mode must be stochastic, multistart, or deterministic")
    if isinstance(min_seeds, bool) or not isinstance(min_seeds, int) or min_seeds < 1:
        raise ValueError("min_seeds must be >= 1")
    try:
        samples = list(values)
    except TypeError as error:
        raise ValueError("values must be a sequence") from error
    if len(samples) < min_seeds:
        raise ValueError(f"expected at least {min_seeds} values, got {len(samples)}")
    for value in samples:
        _finite_number(value, "seed value")
    if variance_mode != "deterministic" and statistics.pvariance(samples) == 0:
        raise ValueError("ZERO_VARIANCE: values are identical")
    if variance_mode == "multistart" and distinct_inits is not None:
        inits = list(distinct_inits)
        if len(inits) != len(samples) or len({repr(item) for item in inits}) != len(inits):
            raise ValueError("multistart requires distinct starting points")
    return True


def assert_domain_bounds_and_baseline_parity(
    values=None, *, contract=None, domain_bounds=None, baseline_budget=None, min_budget=None
):
    observed = {} if values is None else values
    rules = []
    for field, bounds in (domain_bounds or {}).items():
        if isinstance(bounds, tuple) and len(bounds) == 2 and isinstance(bounds[0], str):
            rules.append({"field": field, "op": bounds[0], "limit": bounds[1]})
        else:
            rule = {"field": field}
            if bounds[0] is not None:
                rule["min"] = bounds[0]
            if bounds[1] is not None:
                rule["max"] = bounds[1]
            rules.append(rule)
    if contract:
        rules.extend(contract.get("domain_redlines", []))
    for rule in rules:
        validate_redline_rule(rule)
        field = rule["field"]
        if field not in observed:
            raise ValueError(f"missing domain field {field}")
        value = observed[field]
        _finite_number(value, field)
        if "max_exclusive" in rule:
            limit = observed.get(rule["max_exclusive"], rule["max_exclusive"])
            _finite_number(limit, str(rule["max_exclusive"]))
            bad = value >= limit
            bound = f"< {limit}"
        elif "op" in rule:
            limit = observed[rule["ref_field"]] if "ref_field" in rule else rule["limit"]
            _finite_number(limit, rule.get("ref_field", "limit"))
            bad = {
                "<": value >= limit,
                "<=": value > limit,
                ">": value <= limit,
                ">=": value < limit,
            }.get(rule["op"], True)
            bound = f"{rule['op']} {limit}"
        else:
            low, high = (
                rule.get("min", rule.get("min_inclusive")),
                rule.get("max", rule.get("max_inclusive")),
            )
            if low is not None:
                _finite_number(low, "min")
            if high is not None:
                _finite_number(high, "max")
            bad = (low is not None and value < low) or (high is not None and value > high)
            bound = f"[{low}, {high}]"
        if bad:
            raise ValueError(f"{field} observed {value!r} violates bound {bound}")
    if min_budget is not None and baseline_budget is None:
        raise ValueError("missing baseline_budget")
    if baseline_budget is not None and min_budget is None:
        raise ValueError("missing min_budget")
    if isinstance(baseline_budget, dict) and len(baseline_budget) == 0:
        raise ValueError("baseline_budget cannot be empty")
    if isinstance(min_budget, dict) and len(min_budget) == 0:
        raise ValueError("min_budget cannot be empty")
    if baseline_budget is not None and min_budget is not None:
        pairs = (
            baseline_budget.items()
            if isinstance(baseline_budget, dict)
            else [("budget", baseline_budget)]
        )
        for key, amount in pairs:
            minimum = min_budget.get(key) if isinstance(min_budget, dict) else min_budget
            if minimum is None:
                raise ValueError(f"missing minimum budget for {key}")
            _finite_number(amount, key)
            _finite_number(minimum, key)
            if amount < minimum:
                raise ValueError(f"{key} observed {amount!r} is below minimum budget {minimum!r}")
        if isinstance(min_budget, dict):
            for key in min_budget:
                if key not in baseline_budget:
                    raise ValueError(f"baseline budget missing {key}")
    return True


def _normalize_seed(seed, label: str):
    if isinstance(seed, bool) or type(seed).__name__ == "bool_":
        raise ValueError(f"INVALID_SEED: seed in {label} must not be bool")
    if isinstance(seed, numbers.Integral):
        return int(seed)
    if isinstance(seed, str):
        if not seed.strip():
            raise ValueError(f"INVALID_SEED: seed in {label} must not be blank")
        return seed
    raise ValueError(f"INVALID_SEED: seed in {label} must be an integer or non-empty string")


def compare_arms(
    baseline_runs,
    candidate_runs,
    *,
    min_seeds=3,
    z=2.0,
    variance_mode="stochastic",
    target_slices=None,
    candidate_slice_metrics=None,
    baseline_slice_metrics=None,
):
    if isinstance(min_seeds, bool) or not isinstance(min_seeds, numbers.Integral) or min_seeds < 2:
        raise ValueError("min_seeds must be >= 2")
    z_value = _finite_number(z, "z")
    if z_value <= 0:
        raise ValueError("z must be > 0")
    try:
        baseline = list(baseline_runs)
        candidate = list(candidate_runs)
    except TypeError as error:
        raise ValueError("arms must be sequences") from error
    arm_seed_sets = {}
    for label, arm in (("baseline", baseline), ("candidate", candidate)):
        if len(arm) < min_seeds:
            raise ValueError(f"UNDER_SEEDED: {label} has {len(arm)} runs, need {min_seeds}")
        seeds = [_normalize_seed(_run_field(run, "seed"), label) for run in arm]
        if len(seeds) != len(set(seeds)):
            raise ValueError(f"duplicate seed in {label}")
        arm_seed_sets[label] = set(seeds)
    if arm_seed_sets["baseline"] != arm_seed_sets["candidate"]:
        raise ValueError("SEED_MISMATCH: baseline and candidate must evaluate identical seeds")
    nuisance = None
    values = []
    for label, arm in (("baseline", baseline), ("candidate", candidate)):
        arm_values = []
        for run in arm:
            selected_on = _run_field(run, "selected_on")
            if selected_on != "val":
                raise ValueError(f"SELECTED_NOT_ON_VAL: {label} seed {_run_field(run, 'seed')}")
            error = _finite_number(_run_field(run, "val_error"), "val_error")
            trials = _run_field(run, "tuning_trials")
            if isinstance(trials, bool) or not isinstance(trials, numbers.Integral) or trials < 1:
                raise ValueError(f"NUISANCE_CONFOUND: invalid tuning_trials in {label}")
            search_space = _run_field(run, "search_space_id")
            if not isinstance(search_space, str) or not search_space.strip():
                raise ValueError(f"NUISANCE_CONFOUND: invalid search_space_id in {label}")
            current = (trials, search_space)
            if nuisance is None:
                nuisance = current
            elif nuisance != current:
                raise ValueError("NUISANCE_CONFOUND: tuning/search space differs across arms")
            arm_values.append(error)
        values.append(arm_values)
    baseline_values, candidate_values = values
    if variance_mode not in {"stochastic", "multistart", "deterministic"}:
        raise ValueError("variance_mode must be stochastic, multistart, or deterministic")
    if variance_mode != "deterministic" and (
        statistics.variance(baseline_values) == 0 or statistics.variance(candidate_values) == 0
    ):
        raise ValueError("ZERO_VARIANCE: identical val_error across seeds; verify seed is plumbed")
    mean_base = statistics.fmean(baseline_values)
    mean_candidate = statistics.fmean(candidate_values)
    delta = mean_base - mean_candidate
    se = math.sqrt(
        statistics.variance(baseline_values) / len(baseline_values)
        + statistics.variance(candidate_values) / len(candidate_values)
    )
    threshold = z_value * se
    if (se > 0 and delta > threshold) or (se == 0 and delta > 0):
        verdict = "WIN"
    elif (se > 0 and delta < -threshold) or (se == 0 and delta < 0):
        verdict = "LOSS"
    else:
        verdict = "NOISE"
    result = {
        "verdict": verdict,
        "delta": delta,
        "se": se,
        "threshold": threshold,
        "mean_baseline": mean_base,
        "mean_candidate": mean_candidate,
    }
    if target_slices is not None:
        overall_non_regressed = verdict != "LOSS" and delta >= -_BOUNDARY_TOL
        result["slice_results"] = assert_target_slices_pass(
            candidate_slice_metrics,
            baseline_slice_metrics,
            target_slices,
            overall_passed=overall_non_regressed,
        )
    return result


def validate_safe_relative_path(raw_path, field_name="path"):
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError(f"{field_name} must be a non-empty relative path string")
    if any(unicodedata.category(ch) == "Cc" for ch in raw_path):
        raise ValueError(f"{field_name} contains control characters: {raw_path!r}")
    if raw_path != raw_path.strip():
        raise ValueError(f"{field_name} must not have leading/trailing whitespace: {raw_path!r}")
    if ":" in raw_path:
        raise ValueError(f"{field_name} contains forbidden colon: {raw_path!r}")
    norm = raw_path.replace("\\", "/")
    if norm.startswith(("/", "-")) or norm.endswith("/") or "//" in norm:
        raise ValueError(f"{field_name} is unsafe: {raw_path!r}")
    while norm.startswith("./"):
        norm = norm[2:]
    if not norm or norm.startswith(("/", "-")) or "//" in norm:
        raise ValueError(f"{field_name} is unsafe: {raw_path!r}")
    for part in norm.split("/"):
        if (
            not part
            or part in {".", ".."}
            or part != part.strip()
            or part.endswith(".")
            or _is_win_reserved_segment(part)
        ):
            raise ValueError(f"{field_name} has unsafe path segment: {raw_path!r}")
    parsed = Path(norm)
    if parsed.is_absolute() or any(part in {"", ".", ".."} for part in parsed.parts):
        raise ValueError(f"{field_name} is unsafe: {raw_path!r}")
    return norm


def _open_and_hash_safe_file(
    root_resolved: Path, rel: str, *, root_fd: int | None = None
) -> tuple[str, tuple[int, int]]:
    parts = Path(rel).parts
    if os.name != "nt" and hasattr(os, "O_NOFOLLOW"):
        dir_flags = (
            os.O_RDONLY
            | getattr(os, "O_DIRECTORY", 0)
            | os.O_NOFOLLOW
            | getattr(os, "O_CLOEXEC", 0)
        )
        file_flags = (
            os.O_RDONLY
            | os.O_NOFOLLOW
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )
        cur_fd = None
        owns_cur = False
        file_fd = None
        try:
            if root_fd is not None:
                cur_fd = root_fd
                owns_cur = False
            else:
                cur_fd = os.open(str(root_resolved), dir_flags)
                owns_cur = True
            for part in parts[:-1]:
                next_fd = os.open(part, dir_flags, dir_fd=cur_fd)
                if owns_cur:
                    os.close(cur_fd)
                cur_fd = next_fd
                owns_cur = True
            file_fd = os.open(parts[-1], file_flags, dir_fd=cur_fd)
            if owns_cur:
                os.close(cur_fd)
                cur_fd = None
                owns_cur = False
            st_fd = os.fstat(file_fd)
            if not stat.S_ISREG(st_fd.st_mode):
                raise GuardError("DATA_MANIFEST_MISSING", f"not a regular file: {rel}")
            digest_obj = hashlib.sha256()
            with os.fdopen(file_fd, "rb") as stream:
                file_fd = None
                while chunk := stream.read(65536):
                    digest_obj.update(chunk)
            return digest_obj.hexdigest(), (int(st_fd.st_dev), int(st_fd.st_ino))
        except GuardError:
            raise
        except FileNotFoundError as error:
            raise GuardError("DATA_MANIFEST_MISSING", f"missing data file: {rel}") from error
        except OSError as error:
            if error.errno in {errno.ELOOP, errno.ENOTDIR}:
                raise GuardError(
                    "DATA_MANIFEST_UNSAFE_PATH", f"symlink/unsafe path: {rel}"
                ) from error
            raise GuardError("DATA_MANIFEST_MISSING", f"cannot open data file: {rel}") from error
        finally:
            if owns_cur and cur_fd is not None:
                os.close(cur_fd)
            if file_fd is not None:
                os.close(file_fd)

    cur = root_resolved
    for part in parts:
        cur = cur / part
        if _is_link_or_reparse(cur):
            raise GuardError("DATA_MANIFEST_UNSAFE_PATH", f"symlink disallowed: {rel}")
    try:
        st_lstat = os.lstat(cur)
    except OSError as error:
        raise GuardError("DATA_MANIFEST_MISSING", f"missing data file: {rel}") from error
    if not stat.S_ISREG(st_lstat.st_mode):
        raise GuardError("DATA_MANIFEST_MISSING", f"not a regular file: {rel}")
    resolved = cur.resolve()
    if not resolved.is_relative_to(root_resolved):
        raise GuardError("DATA_MANIFEST_UNSAFE_PATH", f"path escapes data_root: {rel}")
    file_fd = None
    try:
        file_fd = os.open(str(cur), os.O_RDONLY | getattr(os, "O_BINARY", 0))
        st_fd = os.fstat(file_fd)
        if not stat.S_ISREG(st_fd.st_mode):
            raise GuardError("DATA_MANIFEST_MISSING", f"not a regular file: {rel}")
        if (st_fd.st_dev, st_fd.st_ino) != (st_lstat.st_dev, st_lstat.st_ino) or (
            _is_link_or_reparse(cur)
        ):
            raise GuardError(
                "DATA_MANIFEST_UNSAFE_PATH", f"file identity changed during open: {rel}"
            )
        digest_obj = hashlib.sha256()
        with os.fdopen(file_fd, "rb") as stream:
            file_fd = None
            while chunk := stream.read(65536):
                digest_obj.update(chunk)
        return digest_obj.hexdigest(), (int(st_fd.st_dev), int(st_fd.st_ino))
    except GuardError:
        raise
    except OSError as error:
        raise GuardError("DATA_MANIFEST_MISSING", f"cannot read data file: {rel}") from error
    finally:
        if file_fd is not None:
            os.close(file_fd)


def verify_data_manifest_bytes(raw_bytes, manifest_name, data_root):
    if not isinstance(data_root, (str, os.PathLike)) or not str(data_root).strip():
        raise GuardError("DATA_MANIFEST_MISSING", "data_root must be a non-empty directory path")
    rpath = Path(data_root)
    try:
        assert_no_link_ancestors(rpath, label="data_root")
    except ValueError as error:
        raise GuardError("DATA_MANIFEST_UNSAFE_PATH", str(error)) from error
    if not rpath.exists() or not rpath.is_dir():
        raise GuardError("DATA_MANIFEST_MISSING", f"data_root missing: {rpath}")
    root_resolved = rpath.resolve()
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise GuardError("DATA_MANIFEST_MISMATCH", f"cannot decode manifest: {error}") from error

    entries = []
    seen_cf = set()
    if str(manifest_name).lower().endswith(".json"):
        try:
            obj = load_json_no_dups(text, str(manifest_name))
        except ValueError as error:
            raise GuardError("DATA_MANIFEST_MISMATCH", f"invalid JSON manifest: {error}") from error
        if not isinstance(obj, dict):
            raise GuardError("DATA_MANIFEST_MISMATCH", "JSON manifest must be an object")
        if set(obj.keys()) == {"files"} and isinstance(obj["files"], list):
            raw_pairs = []
            for idx, item in enumerate(obj["files"]):
                if not isinstance(item, dict) or set(item.keys()) != {"path", "sha256"}:
                    raise GuardError(
                        "DATA_MANIFEST_MISMATCH",
                        f"manifest files[{idx}] must have exact keys path and sha256",
                    )
                raw_pairs.append((item["path"], item["sha256"]))
        else:
            raw_pairs = list(obj.items())
        for raw_rel, digest in raw_pairs:
            try:
                norm = validate_safe_relative_path(raw_rel, "manifest entry")
            except ValueError as error:
                raise GuardError("DATA_MANIFEST_UNSAFE_PATH", str(error)) from error
            if not isinstance(digest, str) or not _HEX64_RE.fullmatch(digest):
                raise GuardError("DATA_MANIFEST_MISMATCH", f"invalid sha256 for {norm}")
            if norm.casefold() in seen_cf:
                raise GuardError("DATA_MANIFEST_MISMATCH", f"duplicate manifest entry: {norm}")
            seen_cf.add(norm.casefold())
            entries.append((norm, digest.lower()))
    else:
        for line_no, raw_line in enumerate(text.split("\n"), start=1):
            raw_line = raw_line.removesuffix("\r")
            if "\r" in raw_line:
                raise GuardError("DATA_MANIFEST_MISMATCH", f"bare CR at line {line_no}")
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if raw_line.startswith("\\"):
                raise GuardError(
                    "DATA_MANIFEST_UNSAFE_PATH",
                    f"escaped sha256sum filename disallowed at line {line_no}",
                )
            match = _SHA256SUM_LINE_RE.fullmatch(raw_line)
            if not match:
                raise GuardError("DATA_MANIFEST_MISMATCH", f"malformed line {line_no}")
            digest, raw_rel = match.group(1).lower(), match.group(3)
            try:
                norm = validate_safe_relative_path(raw_rel, "manifest entry")
            except ValueError as error:
                raise GuardError("DATA_MANIFEST_UNSAFE_PATH", str(error)) from error
            if norm.casefold() in seen_cf:
                raise GuardError("DATA_MANIFEST_MISMATCH", f"duplicate manifest entry: {norm}")
            seen_cf.add(norm.casefold())
            entries.append((norm, digest))
    if not entries:
        raise GuardError("DATA_MANIFEST_MISMATCH", "manifest contains zero entries")

    root_fd = None
    if os.name != "nt" and hasattr(os, "O_NOFOLLOW"):
        try:
            st_root_lstat = os.lstat(root_resolved)
            root_fd = os.open(
                str(root_resolved),
                os.O_RDONLY
                | getattr(os, "O_DIRECTORY", 0)
                | os.O_NOFOLLOW
                | getattr(os, "O_CLOEXEC", 0),
            )
            st_root_fd = os.fstat(root_fd)
            if not stat.S_ISDIR(st_root_fd.st_mode) or (
                st_root_fd.st_dev,
                st_root_fd.st_ino,
            ) != (st_root_lstat.st_dev, st_root_lstat.st_ino):
                raise GuardError(
                    "DATA_MANIFEST_UNSAFE_PATH", f"data_root changed during open: {rpath}"
                )
        except GuardError:
            if root_fd is not None:
                os.close(root_fd)
            raise
        except OSError as error:
            if root_fd is not None:
                os.close(root_fd)
            code = (
                "DATA_MANIFEST_UNSAFE_PATH"
                if error.errno in {errno.ELOOP, errno.ENOTDIR}
                else "DATA_MANIFEST_MISSING"
            )
            raise GuardError(code, f"unsafe or unreadable data_root {rpath}: {error}") from error

    seen_identities = set()
    try:
        for rel, expected_sha in entries:
            actual_sha, ident = _open_and_hash_safe_file(root_resolved, rel, root_fd=root_fd)
            if ident in seen_identities:
                raise GuardError(
                    "DATA_MANIFEST_MISMATCH", f"duplicate underlying file identity: {rel}"
                )
            seen_identities.add(ident)
            if actual_sha != expected_sha:
                raise GuardError(
                    "DATA_MANIFEST_MISMATCH",
                    f"{rel}: expected {expected_sha[:12]}, got {actual_sha[:12]}",
                )
    finally:
        if root_fd is not None:
            os.close(root_fd)
    return {"ok": True, "checked": len(entries)}


def verify_data_manifest(manifest_path, data_root):
    if not isinstance(data_root, (str, os.PathLike)) or not str(data_root).strip():
        raise GuardError("DATA_MANIFEST_MISSING", "data_root must be a non-empty directory path")
    mpath = Path(manifest_path)
    try:
        assert_no_link_ancestors(mpath, label=str(mpath))
    except ValueError as error:
        raise GuardError("DATA_MANIFEST_UNSAFE_PATH", str(error)) from error
    if not mpath.exists():
        raise GuardError("DATA_MANIFEST_MISSING", f"manifest file missing: {mpath}")
    try:
        raw_bytes, _ = read_bytes_no_symlink(mpath, stop_at=mpath.parent, label=str(mpath))
    except ValueError as error:
        raise GuardError("DATA_MANIFEST_UNSAFE_PATH", str(error)) from error
    except OSError as error:
        raise GuardError("DATA_MANIFEST_MISMATCH", f"cannot read manifest: {error}") from error
    return verify_data_manifest_bytes(raw_bytes, mpath.name, data_root)


def validate_target_slice_spec(spec):
    if not isinstance(spec, dict):
        raise ValueError("target slice spec must be a dict")  # noqa: TRY004
    if set(spec.keys()) != _TARGET_SLICE_KEYS:
        raise ValueError(
            f"target slice spec must have exact keys {sorted(_TARGET_SLICE_KEYS)}"
        )
    name = spec["name"]
    metric = spec["metric"]
    direction = spec["direction"]
    min_delta = spec["min_delta"]
    min_n = spec["min_n"]
    if not isinstance(name, str) or not name.strip():
        raise ValueError("target slice name must be a non-empty string")
    if not isinstance(metric, str) or not metric.strip():
        raise ValueError("target slice metric must be a non-empty string")
    if direction not in {"higher", "lower"}:
        raise ValueError("target slice direction must be 'higher' or 'lower'")
    delta_val = _finite_number(min_delta, "min_delta")
    if delta_val < 0.0:
        raise ValueError("target slice min_delta must be >= 0")
    if isinstance(min_n, bool) or not isinstance(min_n, int) or min_n < 1:
        raise ValueError("target slice min_n must be an integer >= 1")
    return True


def validate_target_slices(target_slices):
    if not isinstance(target_slices, list) or not target_slices:
        raise ValueError("target_slices must be a non-empty list")
    seen = set()
    for spec in target_slices:
        validate_target_slice_spec(spec)
        key = spec["name"].strip()
        if key in seen:
            raise ValueError(f"duplicate target slice name: {key!r}")
        seen.add(key)
    return True


def assert_target_slices_pass(
    candidate_slice_metrics,
    baseline_slice_metrics,
    target_slices,
    *,
    overall_passed=True,
):
    if not isinstance(overall_passed, bool):
        raise ValueError("overall_passed must be a boolean")  # noqa: TRY004
    if not overall_passed:
        raise GuardError("TARGET_SLICE_FAILED", "overall metric did not pass")
    validate_target_slices(target_slices)
    if not isinstance(candidate_slice_metrics, Mapping) or not isinstance(
        baseline_slice_metrics, Mapping
    ):
        raise GuardError(
            "TARGET_SLICE_MISSING",
            "candidate_slice_metrics and baseline_slice_metrics must be mappings",
        )
    summary = {}
    for spec in target_slices:
        name = spec["name"]
        metric = spec["metric"]
        direction = spec["direction"]
        min_delta = float(spec["min_delta"])
        min_n = spec["min_n"]
        cand = candidate_slice_metrics.get(name)
        base = baseline_slice_metrics.get(name)
        if not isinstance(cand, Mapping) or not isinstance(base, Mapping):
            raise GuardError("TARGET_SLICE_MISSING", f"missing metrics for slice {name!r}")
        if "n" not in cand or "n" not in base or metric not in cand or metric not in base:
            raise GuardError(
                "TARGET_SLICE_MISSING",
                f"slice {name!r} requires 'n' and metric {metric!r} in both arms",
            )
        cand_n, base_n = cand["n"], base["n"]
        if (
            isinstance(cand_n, bool)
            or not isinstance(cand_n, int)
            or isinstance(base_n, bool)
            or not isinstance(base_n, int)
        ):
            raise GuardError("TARGET_SLICE_MISSING", f"slice {name!r} 'n' must be an integer")
        if cand_n < min_n or base_n < min_n:
            raise GuardError(
                "TARGET_SLICE_UNDERPOWERED",
                f"slice {name!r} n={cand_n}/{base_n} < min_n={min_n}",
            )
        if cand_n != base_n:
            raise GuardError(
                "TARGET_SLICE_DENOMINATOR_MISMATCH",
                f"slice {name!r} candidate n={cand_n} != baseline n={base_n}",
            )
        cand_val = _finite_number(cand[metric], f"candidate[{name}][{metric}]")
        base_val = _finite_number(base[metric], f"baseline[{name}][{metric}]")
        gain = (cand_val - base_val) if direction == "higher" else (base_val - cand_val)
        tol = min(_BOUNDARY_TOL, min_delta * 1e-9) if min_delta > 0.0 else _BOUNDARY_TOL
        if (min_delta > 0.0 and gain <= 0.0) or (gain + tol < min_delta):
            raise GuardError(
                "TARGET_SLICE_REGRESSION",
                f"slice {name!r} ({metric}): gain={gain:.6g} < min_delta={min_delta:.6g} "
                f"(base={base_val:.6g}, cand={cand_val:.6g})",
            )
        summary[name] = {
            "metric": metric,
            "direction": direction,
            "n": cand_n,
            "baseline": base_val,
            "candidate": cand_val,
            "gain": gain,
        }
    return {"ok": True, "slices": summary}


def assert_leave_one_out_ablation(
    full_runs,
    minus_module_runs,
    *,
    min_seeds=3,
    z=2.0,
    variance_mode="stochastic",
    min_modules=2,
):
    if isinstance(min_modules, bool) or not isinstance(min_modules, int) or min_modules < 1:
        raise ValueError("min_modules must be an integer >= 1")
    if not isinstance(minus_module_runs, Mapping) or len(minus_module_runs) < min_modules:
        raise GuardError(
            "ABLATION_INSUFFICIENT_MODULES",
            f"need at least {min_modules} ablated modules, got "
            f"{len(minus_module_runs) if isinstance(minus_module_runs, Mapping) else 0}",
        )
    results = {}
    redundant = []
    for mod_name, ablated in minus_module_runs.items():
        if not isinstance(mod_name, str) or not mod_name.strip():
            raise ValueError("ablation module name must be a non-empty string")
        cmp = compare_arms(
            ablated,
            full_runs,
            min_seeds=min_seeds,
            z=z,
            variance_mode=variance_mode,
        )
        results[mod_name] = cmp
        if cmp["verdict"] != "WIN":
            redundant.append(
                f"{mod_name}(verdict={cmp['verdict']}, delta={cmp['delta']:.4g}, "
                f"threshold={cmp['threshold']:.4g})"
            )
    if redundant:
        raise GuardError(
            "ABLATION_REDUNDANT_MODULE",
            "removing module(s) did not significantly degrade full model: " + "; ".join(redundant),
        )
    return {"ok": True, "modules": results}


def assert_single_hypothesis_scope(
    changed_files,
    *,
    max_files=3,
    max_modules=1,
    ignored_prefixes=("docs/", "tests/", "plans/"),
    repo_root=None,
):
    if isinstance(max_files, bool) or not isinstance(max_files, int) or max_files < 1:
        raise ValueError("max_files must be an integer >= 1")
    if isinstance(max_modules, bool) or not isinstance(max_modules, int) or max_modules < 1:
        raise ValueError("max_modules must be an integer >= 1")
    if isinstance(changed_files, (str, bytes, Mapping)):
        raise ValueError(  # noqa: TRY004
            "changed_files must be a non-empty sequence of relative paths"
        )
    files = list(changed_files)
    if not files:
        raise ValueError("changed_files must be a non-empty sequence of relative paths")
    raw_prefixes = tuple(str(p).replace("\\", "/").lstrip("./") for p in ignored_prefixes)
    prefixes = tuple(p.casefold() for p in raw_prefixes) if os.name == "nt" else raw_prefixes
    scoped = []
    modules = []
    seen = set()
    root_p = Path(repo_root) if repo_root is not None else None
    for raw in files:
        norm = validate_safe_relative_path(raw, "changed_files")
        norm_cf = norm.casefold()
        dedup_key = norm_cf if os.name == "nt" else norm
        if root_p is not None:
            cand = root_p / norm
            try:
                st = os.lstat(cand)
                dedup_key = (int(st.st_dev), int(st.st_ino))
            except OSError:
                pass
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        match_str = norm_cf if os.name == "nt" else norm
        if any(match_str == p.rstrip("/") or match_str.startswith(p) for p in prefixes):
            continue
        scoped.append(norm)
        if (
            norm_cf.startswith("modules/")
            and norm_cf.endswith(".py")
            and Path(norm).name.casefold() not in {"__init__.py", "registry.py"}
        ):
            modules.append(norm)
    if len(scoped) > max_files or len(modules) > max_modules:
        raise GuardError(
            "MULTI_HYPOTHESIS_SCOPE",
            f"scoped files={len(scoped)} (max {max_files}), "
            f"modules={len(modules)} (max {max_modules}): {scoped}",
        )
    return {"ok": True, "scoped_files": scoped, "modules": modules}


def assert_y_scrambling_collapses(
    real_score,
    scrambled_scores,
    dummy_score,
    *,
    higher_is_better=True,
    alpha=0.05,
    max_margin_above_dummy=0.05,
    min_permutations=5,
):
    if not isinstance(higher_is_better, bool):
        raise ValueError("higher_is_better must be a boolean")  # noqa: TRY004
    real_val = _finite_number(real_score, "real_score")
    dummy_val = _finite_number(dummy_score, "dummy_score")
    alpha_val = _finite_number(alpha, "alpha")
    if not 0.0 < alpha_val < 1.0:
        raise ValueError("alpha must be between 0 and 1")
    margin_val = _finite_number(max_margin_above_dummy, "max_margin_above_dummy")
    if margin_val < 0.0:
        raise ValueError("max_margin_above_dummy must be >= 0")
    if isinstance(min_permutations, bool) or not isinstance(min_permutations, int) or (
        min_permutations < 1
    ):
        raise ValueError("min_permutations must be an integer >= 1")
    if isinstance(scrambled_scores, (str, bytes, Mapping)):
        raise ValueError("scrambled_scores must be a non-empty sequence")  # noqa: TRY004
    try:
        scram = [_finite_number(v, "scrambled_scores") for v in scrambled_scores]
    except TypeError as error:
        raise ValueError("scrambled_scores must be a non-empty sequence") from error
    if len(scram) < min_permutations:
        raise ValueError(f"need at least {min_permutations} scrambled_scores, got {len(scram)}")

    beats_dummy = (real_val > dummy_val) if higher_is_better else (real_val < dummy_val)
    if not beats_dummy:
        raise GuardError(
            "Y_SCRAMBLE_LEAKAGE_DETECTED",
            f"real_score ({real_val:.6g}) does not beat dummy_score ({dummy_val:.6g})",
        )
    n_extreme = sum((s >= real_val) if higher_is_better else (s <= real_val) for s in scram)
    p_value = (n_extreme + 1) / (len(scram) + 1)
    if p_value >= alpha_val:
        raise GuardError(
            "Y_SCRAMBLE_LEAKAGE_DETECTED",
            f"permutation p-value {p_value:.6g} >= alpha {alpha_val:.6g} "
            f"(n_permutations={len(scram)})",
        )
    mean_scram = statistics.fmean(scram)
    gain_over_dummy = (
        (mean_scram - dummy_val) if higher_is_better else (dummy_val - mean_scram)
    )
    margin_tol = (
        _BOUNDARY_TOL * max(1.0, abs(margin_val), abs(dummy_val)) if margin_val > 0.0 else 0.0
    )
    if gain_over_dummy > margin_val + margin_tol:
        raise GuardError(
            "Y_SCRAMBLE_LEAKAGE_DETECTED",
            f"scrambled mean ({mean_scram:.6g}) exceeds dummy ({dummy_val:.6g}) by "
            f"{gain_over_dummy:.6g} > max_margin_above_dummy={margin_val:.6g}",
        )
    return {
        "ok": True,
        "p_value": p_value,
        "mean_scrambled": mean_scram,
        "gain_over_dummy": gain_over_dummy,
    }


def run_y_scrambling_check(
    estimator,
    features,
    targets,
    *,
    dummy_estimator=None,
    cv=5,
    scoring=None,
    n_permutations=20,
    higher_is_better=True,
    alpha=0.05,
    max_margin_above_dummy=0.05,
    random_state=0,
):
    if not isinstance(higher_is_better, bool):
        raise ValueError("higher_is_better must be a boolean")  # noqa: TRY004
    if not higher_is_better:
        raise ValueError(
            "run_y_scrambling_check uses sklearn scorers which follow higher-is-better "
            "convention (e.g. neg_mean_absolute_error); pass higher_is_better=True or call "
            "assert_y_scrambling_collapses directly for lower-is-better raw metrics"
        )
    try:
        from sklearn.base import is_classifier
        from sklearn.dummy import DummyClassifier, DummyRegressor
        from sklearn.model_selection import cross_val_score, permutation_test_score
    except ImportError as error:
        raise GuardError(
            "SKLEARN_MISSING",
            "install scikit-learn to use run_y_scrambling_check, or call "
            "assert_y_scrambling_collapses directly",
        ) from error
    real_score, perm_scores, sk_pvalue = permutation_test_score(
        estimator,
        features,
        targets,
        scoring=scoring,
        cv=cv,
        n_permutations=n_permutations,
        random_state=random_state,
    )
    sk_p = _finite_number(sk_pvalue, "sk_pvalue")
    if not 0.0 < sk_p <= 1.0 or sk_p >= float(alpha):
        raise GuardError(
            "Y_SCRAMBLE_LEAKAGE_DETECTED",
            f"sklearn permutation_test_score p={sk_p:.6g} >= alpha={alpha}",
        )
    dummy = dummy_estimator
    if dummy is None:
        dummy = (
            DummyClassifier(strategy="most_frequent")
            if is_classifier(estimator)
            else DummyRegressor(strategy="mean")
        )
    dummy_scores = cross_val_score(dummy, features, targets, scoring=scoring, cv=cv)
    dummy_mean = statistics.fmean(float(v) for v in dummy_scores)
    return assert_y_scrambling_collapses(
        float(real_score),
        [float(v) for v in perm_scores],
        dummy_mean,
        higher_is_better=True,
        alpha=alpha,
        max_margin_above_dummy=max_margin_above_dummy,
        min_permutations=n_permutations,
    )


def _coerce_score_series(values, label, min_seeds):
    if isinstance(values, (str, bytes, Mapping)):
        raise ValueError(  # noqa: TRY004
            f"{label} must be a finite number or non-empty sequence"
        )
    if isinstance(values, (int, float)) and not isinstance(values, bool):
        if min_seeds > 1:
            raise ValueError(f"{label} requires at least {min_seeds} seeds, got scalar")
        return [_finite_number(values, label)]
    if isinstance(values, bool):
        raise ValueError(f"{label} cannot be bool")  # noqa: TRY004
    try:
        seq = [_finite_number(v, label) for v in values]
    except TypeError as error:
        raise ValueError(f"{label} must be a finite number or sequence") from error
    if len(seq) < min_seeds:
        raise ValueError(f"{label} requires at least {min_seeds} seeds, got {len(seq)}")
    return seq


def assert_beats_floor_baseline(
    candidate_scores,
    floor_scores,
    dummy_scores,
    *,
    higher_is_better=True,
    min_margin=0.0,
    min_seeds=1,
):
    if not isinstance(higher_is_better, bool):
        raise ValueError("higher_is_better must be a boolean")  # noqa: TRY004
    margin = _finite_number(min_margin, "min_margin")
    if margin < 0.0:
        raise ValueError("min_margin must be >= 0")
    if isinstance(min_seeds, bool) or not isinstance(min_seeds, int) or min_seeds < 1:
        raise ValueError("min_seeds must be an integer >= 1")
    cand = _coerce_score_series(candidate_scores, "candidate_scores", min_seeds)
    floor = _coerce_score_series(floor_scores, "floor_scores", min_seeds)
    dummy = _coerce_score_series(dummy_scores, "dummy_scores", min_seeds)
    if not (len(cand) == len(floor) == len(dummy)):
        raise ValueError(
            "candidate_scores, floor_scores, and dummy_scores must have aligned seed counts "
            f"(got {len(cand)}, {len(floor)}, {len(dummy)})"
        )
    margin_tol = min(_BOUNDARY_TOL, margin * 1e-9)
    for idx, (c_val, f_val, d_val) in enumerate(zip(cand, floor, dummy, strict=True)):
        d_diff = (c_val - d_val) if higher_is_better else (d_val - c_val)
        f_diff = (c_val - f_val) if higher_is_better else (f_val - c_val)
        if d_diff <= 0.0:
            raise GuardError(
                "FLOOR_BASELINE_NOT_BEATEN",
                f"seed[{idx}] candidate ({c_val:.6g}) fails to beat dummy ({d_val:.6g})",
            )
        seed_beats = f_diff > 0.0 and (margin == 0.0 or f_diff + margin_tol >= margin)
        if not seed_beats:
            raise GuardError(
                "FLOOR_BASELINE_NOT_BEATEN",
                f"seed[{idx}] candidate ({c_val:.6g}) fails to beat floor ({f_val:.6g}) "
                f"by margin {margin:.6g} (observed={f_diff:.6g})",
            )
    cand_mean = statistics.fmean(cand)
    floor_mean = statistics.fmean(floor)
    dummy_mean = statistics.fmean(dummy)
    margin_vs_dummy = (cand_mean - dummy_mean) if higher_is_better else (dummy_mean - cand_mean)
    margin_vs_floor = (cand_mean - floor_mean) if higher_is_better else (floor_mean - cand_mean)
    if margin_vs_dummy <= 0.0:
        raise GuardError(
            "FLOOR_BASELINE_NOT_BEATEN",
            f"candidate ({cand_mean:.6g}) fails to beat dummy ({dummy_mean:.6g})",
        )
    beat_floor = margin_vs_floor > 0.0 and (
        margin == 0.0 or margin_vs_floor + margin_tol >= margin
    )
    if not beat_floor:
        raise GuardError(
            "FLOOR_BASELINE_NOT_BEATEN",
            f"candidate ({cand_mean:.6g}) fails to beat floor ({floor_mean:.6g}) "
            f"by margin {margin:.6g} (observed margin={margin_vs_floor:.6g})",
        )
    return {
        "ok": True,
        "candidate_mean": cand_mean,
        "floor_mean": floor_mean,
        "dummy_mean": dummy_mean,
        "margin_vs_floor": margin_vs_floor,
        "margin_vs_dummy": margin_vs_dummy,
    }
