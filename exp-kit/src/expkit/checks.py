import ast
import hashlib
import json
import math
import numbers
import os
import statistics
from collections.abc import Mapping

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


def compare_arms(baseline_runs, candidate_runs, *, min_seeds=3, z=2.0, variance_mode="stochastic"):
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
    for label, arm in (("baseline", baseline), ("candidate", candidate)):
        if len(arm) < min_seeds:
            raise ValueError(f"UNDER_SEEDED: {label} has {len(arm)} runs, need {min_seeds}")
        seeds = [_run_field(run, "seed") for run in arm]
        if len(seeds) != len(set(seeds)):
            raise ValueError(f"duplicate seed in {label}")
    if {_run_field(r, "seed") for r in baseline} != {_run_field(r, "seed") for r in candidate}:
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
    return {
        "verdict": verdict,
        "delta": delta,
        "se": se,
        "threshold": threshold,
        "mean_baseline": mean_base,
        "mean_candidate": mean_candidate,
    }
