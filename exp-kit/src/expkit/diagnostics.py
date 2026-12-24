"""Read-only diagnostic diff tables and decision-tree error slice discovery (v2.3)."""

import html
import math
import statistics
from collections.abc import Sequence

from .v1_guards import GuardError, check_id_sets
from .v2_memory import (
    _FINAL_SPLITS,
    TAGGER_VERSION,
    _fail,
    _is_num,
    _read,
    _state,
    load_predictions,
)

_ALLOWED_DIFF_SPLITS = frozenset({"dev-diag", "val"})
_TEST_MANIFEST_KEYS = frozenset(
    {*_FINAL_SPLITS, *(f"{name}_ids" for name in _FINAL_SPLITS)}
)
_DEV_MANIFEST_KEYS = frozenset({"dev-diag", "dev_diag", "dev-diag_ids", "dev_diag_ids"})
_VAL_MANIFEST_KEYS = frozenset({"val", "val_ids"})


def _escape_md_cell(value: object) -> str:
    text = "" if value is None else str(value)
    text = html.escape(text, quote=False)
    text = text.replace("\r", " ").replace("\n", " ").replace("|", r"\|")
    text = text.replace("![", "!&#91;").replace("](", "&#93;(")
    return text.replace("`", r"\`")


def _normalize_id_list(raw: object, key_name: str) -> set[str]:
    if not isinstance(raw, list):
        _fail("MALFORMED_PREDS", f"split_manifest entry {key_name!r} must be a list")
    out: set[str] = set()
    for item in raw:
        norm = str(item).strip()
        if not norm:
            _fail("EMPTY_SPLIT_SET", f"blank sample ID in split_manifest[{key_name!r}]")
        out.add(norm)
    return out


def _extract_split_manifest_sets(
    split_manifest: object,
) -> tuple[set[str] | None, set[str] | None, set[str]]:
    if not isinstance(split_manifest, dict):
        _fail("MALFORMED_PREDS", "split_manifest.json must be a JSON object")
    containers: list[dict] = [split_manifest]
    nested = split_manifest.get("splits")
    if nested is not None:
        if not isinstance(nested, dict):
            _fail("MALFORMED_PREDS", "split_manifest['splits'] must be a JSON object")
        containers.append(nested)

    dev_sets: list[set[str]] = []
    val_sets: list[set[str]] = []
    test_ids: set[str] = set()
    for mapping in containers:
        for raw_key, raw_val in mapping.items():
            if raw_key == "splits":
                continue
            key_norm = str(raw_key).strip().casefold()
            if key_norm in _TEST_MANIFEST_KEYS or (
                "test" in key_norm and key_norm not in _DEV_MANIFEST_KEYS
            ) or "holdout" in key_norm:
                test_ids |= _normalize_id_list(raw_val, str(raw_key))
            elif key_norm in _DEV_MANIFEST_KEYS:
                dev_sets.append(_normalize_id_list(raw_val, str(raw_key)))
            elif key_norm in _VAL_MANIFEST_KEYS:
                val_sets.append(_normalize_id_list(raw_val, str(raw_key)))

    if len(dev_sets) > 1 and any(s != dev_sets[0] for s in dev_sets[1:]):
        _fail("MALFORMED_PREDS", "ambiguous dev-diag entries in split_manifest.json")
    if len(val_sets) > 1 and any(s != val_sets[0] for s in val_sets[1:]):
        _fail("MALFORMED_PREDS", "ambiguous val entries in split_manifest.json")
    dev_allowed = dev_sets[0] if dev_sets else None
    val_allowed = val_sets[0] if val_sets else None

    if dev_allowed and val_allowed:
        check_id_sets(sorted(dev_allowed), sorted(val_allowed), sorted(test_ids))
    elif dev_allowed and test_ids and (dev_allowed & test_ids):
        _fail("TEST_SET_CONTAMINATION", "dev-diag IDs overlap held-out test IDs")
    elif val_allowed and test_ids and (val_allowed & test_ids):
        _fail("TEST_SET_CONTAMINATION", "val IDs overlap held-out test IDs")
    return dev_allowed, val_allowed, test_ids


def _load_validated_split(runs, cfg, run_id: str, split: str) -> tuple[dict[str, dict], str]:
    run_dir = runs / run_id
    manifest = _read(run_dir / "manifest.json")
    eval_ver = manifest.get("eval_version", cfg.get("eval_version", TAGGER_VERSION))
    rel = "prepare_and_eval/split_manifest.json"
    code_sp = _read(run_dir / "code" / rel)
    root_sp = _read(run_dir / rel)
    split_manifest = code_sp or root_sp
    dev_allowed: set[str] | None = None
    val_allowed: set[str] | None = None
    test_ids: set[str] = set()
    if split_manifest:
        dev_allowed, val_allowed, test_ids = _extract_split_manifest_sets(split_manifest)

    rows = load_predictions(run_dir, manifest.get("python"))
    for row in rows:
        sid = str(row["sample_id"]).strip()
        if not sid:
            _fail("MALFORMED_PREDS", "blank sample_id in predictions")
        sp_norm = str(row.get("split", "")).strip().casefold()
        if sp_norm in _FINAL_SPLITS or sid in test_ids:
            _fail("FINAL_TEST_FORBIDDEN", "final-test predictions are forbidden")
        if row.get("split") not in {"train", "dev-diag", "val"}:
            _fail("MALFORMED_PREDS", f"invalid split {row.get('split')!r}")

    dev_ids = [str(row["sample_id"]).strip() for row in rows if row["split"] == "dev-diag"]
    val_ids = [str(row["sample_id"]).strip() for row in rows if row["split"] == "val"]
    if dev_ids and val_ids:
        check_id_sets(dev_ids, val_ids)

    selected = [
        dict(row)
        for row in rows
        if row.get("split") == split and (split != "dev-diag" or row.get("hard_slice", True))
    ]
    if split == "dev-diag" and len(selected) < 150:
        _fail("BLOCKED_INSUFFICIENT_DEV_DIAG", f"BLOCKED: n_hard_dev={len(selected)} < 150")
    if not selected:
        _fail("MALFORMED_PREDS", f"no prediction rows found for split {split!r} in run {run_id}")

    allowed_for_split = dev_allowed if split == "dev-diag" else val_allowed
    by_id: dict[str, dict] = {}
    for row in selected:
        sid = str(row["sample_id"]).strip()
        if sid in by_id:
            _fail("MALFORMED_PREDS", f"duplicate sample_id {sid!r} in run {run_id}")
        if allowed_for_split is not None and sid not in allowed_for_split:
            _fail(
                "FINAL_TEST_FORBIDDEN",
                f"sample_id {sid!r} is not listed in split_manifest[{split!r}]",
            )
        if not (_is_num(row["y_true"]) and _is_num(row["y_pred"])):
            _fail("MALFORMED_PREDS", f"non-finite prediction values for sample_id {sid!r}")
        row["sample_id"] = sid
        by_id[sid] = row
    return by_id, eval_ver


def _render_diff_table(title: str, items: Sequence[dict]) -> list[str]:
    lines = [
        f"### {title}",
        "| sample_id | smiles | y_true | y_old | y_new | err_old | err_new | delta_err |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    if not items:
        lines.append("| (none) | - | - | - | - | - | - | - |")
        return lines
    for item in items:
        lines.append(
            "| "
            + " | ".join(
                [
                    _escape_md_cell(item["sample_id"]),
                    _escape_md_cell(item.get("smiles") or "-"),
                    f"{item['y_true']:.4g}",
                    f"{item['y_old']:.4g}",
                    f"{item['y_new']:.4g}",
                    f"{item['err_old']:.4g}",
                    f"{item['err_new']:.4g}",
                    f"{item['delta_err']:+.4g}",
                ]
            )
            + " |"
        )
    return lines


def build_error_diff_table(
    project: str,
    run_id: str,
    compare_to: str,
    *,
    top_k: int = 5,
    split: str = "dev-diag",
    runs_root=None,
    records_root=None,
) -> dict:
    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
        raise ValueError("top_k must be an integer >= 1")
    if not isinstance(split, str) or not split.strip():
        _fail("MALFORMED_PREDS", "split must be 'dev-diag' or 'val'")
    split_norm = split.strip()
    if split_norm.casefold() in _FINAL_SPLITS:
        _fail("FINAL_TEST_FORBIDDEN", f"final-test split {split!r} is forbidden")
    if split_norm not in _ALLOWED_DIFF_SPLITS:
        _fail("MALFORMED_PREDS", f"diff table only supports dev-diag or val, got {split!r}")

    runs, records, cfg, *_ = _state(project, runs_root, records_root)
    new_rows, new_ver = _load_validated_split(runs, cfg, run_id, split_norm)
    old_rows, old_ver = _load_validated_split(runs, cfg, compare_to, split_norm)
    if new_ver != old_ver:
        _fail("INVALID_ERROR_RECEIPT", "evaluation versions differ")
    if set(new_rows) != set(old_rows):
        missing_in_new = sorted(set(old_rows) - set(new_rows))[:5]
        extra_in_new = sorted(set(new_rows) - set(old_rows))[:5]
        _fail(
            "MALFORMED_PREDS",
            f"sample IDs not aligned between {compare_to} and {run_id} "
            f"(missing={missing_in_new}, extra={extra_in_new})",
        )

    diffs = []
    for sid in sorted(new_rows):
        cur = new_rows[sid]
        prev = old_rows[sid]
        y_true_new = float(cur["y_true"])
        y_true_old = float(prev["y_true"])
        if not math.isclose(y_true_new, y_true_old, rel_tol=0.0, abs_tol=1e-12):
            _fail(
                "MALFORMED_PREDS",
                f"y_true mismatch for sample_id {sid!r}: {y_true_old} vs {y_true_new}",
            )
        y_old = float(prev["y_pred"])
        y_new = float(cur["y_pred"])
        err_old = abs(y_old - y_true_old)
        err_new = abs(y_new - y_true_new)
        delta_err = err_new - err_old
        smiles = cur.get("smiles") if cur.get("smiles") is not None else prev.get("smiles")
        diffs.append(
            {
                "sample_id": sid,
                "smiles": smiles,
                "y_true": y_true_new,
                "y_old": y_old,
                "y_new": y_new,
                "err_old": err_old,
                "err_new": err_new,
                "delta_err": delta_err,
            }
        )

    regressions = sorted(
        (d for d in diffs if d["delta_err"] > 0.0),
        key=lambda d: (-d["delta_err"], d["sample_id"]),
    )[:top_k]
    improvements = sorted(
        (d for d in diffs if d["delta_err"] < 0.0),
        key=lambda d: (d["delta_err"], d["sample_id"]),
    )[:top_k]

    existing_receipt = _read(records / "error_receipts" / f"{run_id}.json")
    receipt_sha = (
        existing_receipt.get("receipt_sha") if isinstance(existing_receipt, dict) else None
    )

    safe_run = _escape_md_cell(run_id)
    safe_base = _escape_md_cell(compare_to)
    md_lines = [
        f"## Error Diff Table: {safe_run} vs {safe_base} (split={split_norm}, n={len(diffs)})",
        "",
        *_render_diff_table(f"Top-{top_k} Regressions (old right -> new wrong)", regressions),
        "",
        *_render_diff_table(f"Top-{top_k} Improvements (old wrong -> new right)", improvements),
    ]
    return {
        "run_id": run_id,
        "compare_to": compare_to,
        "split": split_norm,
        "top_k": top_k,
        "n_aligned": len(diffs),
        "receipt_sha": receipt_sha,
        "regressions": regressions,
        "improvements": improvements,
        "markdown": "\n".join(md_lines) + "\n",
    }


def discover_error_slices(
    features,
    errors,
    *,
    feature_names: Sequence[str] | None = None,
    max_depth: int = 3,
    min_samples_leaf: int = 20,
    random_state: int = 0,
) -> list[dict]:
    if isinstance(max_depth, bool) or not isinstance(max_depth, int) or max_depth < 1:
        raise ValueError("max_depth must be an integer >= 1")
    if (
        isinstance(min_samples_leaf, bool)
        or not isinstance(min_samples_leaf, int)
        or min_samples_leaf < 1
    ):
        raise ValueError("min_samples_leaf must be an integer >= 1")
    if isinstance(random_state, bool) or not isinstance(random_state, int):
        raise ValueError("random_state must be an integer")  # noqa: TRY004

    rows = [list(row) for row in features]
    errs = list(errors)
    if not rows or len(rows) != len(errs):
        raise ValueError("features and errors must be non-empty and have identical lengths")
    n_features = len(rows[0])
    if n_features < 1 or any(len(row) != n_features for row in rows):
        raise ValueError("features must be a rectangular 2D numeric matrix with >= 1 feature")
    clean_x = []
    for row in rows:
        clean_row = []
        for val in row:
            if not _is_num(val):
                raise ValueError(f"feature value must be a finite number, got {val!r}")
            clean_row.append(float(val))
        clean_x.append(clean_row)
    clean_y = []
    for val in errs:
        if not _is_num(val):
            raise ValueError(f"error value must be a finite number, got {val!r}")
        clean_y.append(float(val))

    if feature_names is not None:
        names = list(feature_names)
        if len(names) != n_features or any(
            not isinstance(name, str) or not name.strip() for name in names
        ):
            raise ValueError("feature_names must match feature width with non-empty strings")
    else:
        names = [f"f{idx}" for idx in range(n_features)]

    try:
        from sklearn.tree import DecisionTreeRegressor
    except ImportError as error:
        raise GuardError(
            "SKLEARN_MISSING", "install scikit-learn to use discover_error_slices"
        ) from error

    tree = DecisionTreeRegressor(
        max_depth=max_depth,
        min_samples_leaf=min_samples_leaf,
        random_state=random_state,
    )
    tree.fit(clean_x, clean_y)
    t = tree.tree_
    overall_mean = statistics.fmean(clean_y)
    slices: list[dict] = []

    def walk(node: int, clauses: list[str]) -> None:
        left = int(t.children_left[node])
        right = int(t.children_right[node])
        if left == right:
            mean_err = float(t.value[node][0][0])
            count = int(t.n_node_samples[node])
            lift = (mean_err / overall_mean) if overall_mean > 0.0 else 1.0
            slices.append(
                {
                    "rule": " AND ".join(clauses) if clauses else "ALL",
                    "n": count,
                    "mean_error": mean_err,
                    "lift": lift,
                }
            )
            return
        fname = names[int(t.feature[node])]
        thresh = repr(float(t.threshold[node]))
        walk(left, [*clauses, f"{fname} <= {thresh}"])
        walk(right, [*clauses, f"{fname} > {thresh}"])

    walk(0, [])
    slices.sort(key=lambda item: (-item["mean_error"], -item["n"], item["rule"]))
    return slices
