"""Read-only diagnostic diff tables and decision-tree error slice discovery (v2.3)."""

import hashlib
import html
import math
import statistics
from collections.abc import Sequence
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from ._strict_io import (
    FINAL_SPLITS,
    is_link_or_reparse,
    load_validated_diag_run,
    read_bytes_no_symlink,
    read_strict_json_file,
    validate_single_name,
)
from .checks import validate_safe_relative_path
from .v1_guards import GuardError, check_id_sets
from .v2_memory import (
    TAGGER_VERSION,
    _fail,
    _read,
    _state,
    load_predictions,
)

_ALLOWED_DIFF_SPLITS = frozenset({"dev-diag", "val"})
_INT_CHUNK_DIGITS = 500
_INT_CHUNK_BASE = 10**_INT_CHUNK_DIGITS
_DIFF_PROV_KEYS = (
    "data_hash",
    "split_manifest_hash",
    "split_manifest_sha256",
    "split_manifest_present",
    "data_manifest_sha256",
)


def _is_hex64(text: str) -> bool:
    return len(text) == 64 and all(c in "0123456789abcdefABCDEF" for c in text)


def _format_exact_int(val: int, *, signed: bool = False) -> str:
    try:
        return f"{val:+d}" if signed else f"{val:d}"
    except ValueError:
        sign = "-" if val < 0 else ("+" if signed else "")
        rem = abs(val)
        chunks: list[str] = []
        while rem >= _INT_CHUNK_BASE:
            rem, part = divmod(rem, _INT_CHUNK_BASE)
            chunks.append(f"{part:0{_INT_CHUNK_DIGITS}d}")
        chunks.append(str(rem))
        return sign + "".join(reversed(chunks))


def _is_exact_num(val: object) -> bool:
    if isinstance(val, bool):
        return False
    if isinstance(val, int):
        return True
    return isinstance(val, float) and math.isfinite(val)


def _escape_md_cell(value: object) -> str:
    text = "" if value is None else str(value)
    text = html.escape(text, quote=False)
    text = text.replace("\r", " ").replace("\n", " ").replace("|", r"\|")
    text = text.replace("![", "!&#91;").replace("](", "&#93;(")
    return text.replace("`", r"\`")


def _norm_prov_val(val: object) -> object:
    if isinstance(val, str):
        s = val.strip()
        if _is_hex64(s):
            return s.lower()
        return s
    return val


def _provenance_sig(run_dir: Path, manifest: dict) -> dict[str, object]:
    raw_sha = manifest.get("split_manifest_sha256")
    if isinstance(raw_sha, str) and raw_sha.strip():
        split_sha: str | None = raw_sha.strip().lower()
    else:
        rel = "prepare_and_eval/split_manifest.json"
        digests = []
        for path in (run_dir / "code" / rel, run_dir / rel):
            if path.is_file():
                raw, _ = read_bytes_no_symlink(
                    path, stop_at=run_dir, label=str(path), require_single_link=True
                )
                digests.append(hashlib.sha256(raw).hexdigest())
        if len(set(digests)) > 1:
            _fail("INVALID_ERROR_RECEIPT", "conflicting split_manifest.json digests in run_dir")
        split_sha = digests[0] if digests else None
    present = manifest.get("split_manifest_present", split_sha is not None)

    if "data_manifest_sha256" in manifest:
        raw_dm = manifest["data_manifest_sha256"]
        if not isinstance(raw_dm, str) or not _is_hex64(raw_dm.strip()):
            _fail("INVALID_ERROR_RECEIPT", "invalid data_manifest_sha256 in manifest")
        mf_dm_sha: str | None = raw_dm.strip().lower()
    else:
        mf_dm_sha = None
    dm_sha = mf_dm_sha
    code_dir = run_dir / "code"
    contract_path = code_dir / "contract.json"
    if (
        is_link_or_reparse(code_dir)
        or contract_path.is_symlink()
        or is_link_or_reparse(contract_path)
    ):
        _fail("INVALID_ERROR_RECEIPT", "symlink/reparse disallowed in archived contract.json")
    if contract_path.exists():
        if not contract_path.is_file():
            _fail("INVALID_ERROR_RECEIPT", "archived contract.json is not a regular file")
        try:
            c_obj, _, _ = read_strict_json_file(
                contract_path, str(contract_path), stop_at=run_dir, require_single_link=True
            )
        except (OSError, ValueError) as error:
            _fail("INVALID_ERROR_RECEIPT", f"invalid archived contract.json: {error}")
        if not isinstance(c_obj, dict):
            _fail("INVALID_ERROR_RECEIPT", "archived contract.json must be a JSON object")
        if "data_manifest" in c_obj:
            try:
                dm_rel = validate_safe_relative_path(c_obj["data_manifest"], "data_manifest")
            except ValueError as error:
                _fail("INVALID_ERROR_RECEIPT", f"invalid archived data_manifest path: {error}")
            dm_file = code_dir / dm_rel
            if dm_file.is_symlink() or is_link_or_reparse(dm_file) or not dm_file.is_file():
                _fail("INVALID_ERROR_RECEIPT", f"archived data_manifest missing: {dm_rel}")
            try:
                dm_bytes, _ = read_bytes_no_symlink(
                    dm_file, stop_at=code_dir, label=dm_rel, require_single_link=True
                )
            except (OSError, ValueError) as error:
                _fail("INVALID_ERROR_RECEIPT", f"unreadable archived data_manifest: {error}")
            disk_dm_sha = hashlib.sha256(dm_bytes).hexdigest()
            if mf_dm_sha is not None and mf_dm_sha != disk_dm_sha:
                _fail(
                    "INVALID_ERROR_RECEIPT",
                    "data_manifest_sha256 disagrees with archived data_manifest",
                )
            dm_sha = disk_dm_sha
        elif mf_dm_sha is not None:
            _fail(
                "INVALID_ERROR_RECEIPT",
                "manifest records data_manifest_sha256 but archived contract.json omits it",
            )

    return {
        "data_hash": _norm_prov_val(manifest.get("data_hash")),
        "split_manifest_hash": _norm_prov_val(manifest.get("split_manifest_hash")),
        "split_manifest_sha256": split_sha,
        "split_manifest_present": present,
        "data_manifest_sha256": dm_sha,
    }


def _load_validated_split(
    runs, project: str, cfg, run_id: str, split: str
) -> tuple[dict[str, dict], str, dict[str, object]]:
    # Fail closed (R3 P0-03): v2.3 diff-table requires local split_manifest.json whenever
    # a 64-hex split_manifest_hash is recorded; legacy v2.1 inspect_errors stays compatible.
    run_dir, manifest, dev_allowed, val_allowed, test_ids = load_validated_diag_run(
        runs.parent, project, run_id, cfg, require_local_split_if_hashed=True
    )
    eval_ver = manifest.get("eval_version", cfg.get("eval_version", TAGGER_VERSION))
    prov = _provenance_sig(run_dir, manifest)

    rows = load_predictions(run_dir, manifest.get("python"))
    for row in rows:
        sid = str(row["sample_id"]).strip()
        if not sid:
            _fail("MALFORMED_PREDS", "blank sample_id in predictions")
        sp_norm = str(row.get("split", "")).strip().casefold()
        if sp_norm in FINAL_SPLITS or sid in test_ids:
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
        if not (_is_exact_num(row["y_true"]) and _is_exact_num(row["y_pred"])):
            _fail("MALFORMED_PREDS", f"non-finite prediction values for sample_id {sid!r}")
        row["sample_id"] = sid
        by_id[sid] = row
    return by_id, eval_ver, prov


def _to_finite_num(val: Fraction, *, prefer_int: bool = False) -> int | float | Decimal:
    if prefer_int and val.denominator == 1:
        return val.numerator
    try:
        as_float = float(val)
    except OverflowError:
        as_float = math.inf if val >= 0 else -math.inf
    if math.isfinite(as_float):
        return as_float
    return Decimal(val.numerator) / Decimal(val.denominator)


def _fmt_cell(val: float | Decimal, *, signed: bool = False) -> str:
    if isinstance(val, int) and not isinstance(val, bool):
        return _format_exact_int(val, signed=signed)
    spec = "+.4g" if signed else ".4g"
    return format(val, spec)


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
                    _fmt_cell(item["y_true"]),
                    _fmt_cell(item["y_old"]),
                    _fmt_cell(item["y_new"]),
                    _fmt_cell(item["err_old"]),
                    _fmt_cell(item["err_new"]),
                    _fmt_cell(item["delta_err"], signed=True),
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
    if split_norm.casefold() in FINAL_SPLITS:
        _fail("FINAL_TEST_FORBIDDEN", f"final-test split {split!r} is forbidden")
    if split_norm not in _ALLOWED_DIFF_SPLITS:
        _fail("MALFORMED_PREDS", f"diff table only supports dev-diag or val, got {split!r}")

    try:
        validate_single_name(project, "project")
    except ValueError as error:
        _fail("MALFORMED_PREDS", str(error))
    runs, records, cfg, *_ = _state(project, runs_root, records_root)
    new_rows, new_ver, new_prov = _load_validated_split(runs, project, cfg, run_id, split_norm)
    old_rows, old_ver, old_prov = _load_validated_split(runs, project, cfg, compare_to, split_norm)
    if new_ver != old_ver:
        _fail("INVALID_ERROR_RECEIPT", "evaluation versions differ")
    for pkey in _DIFF_PROV_KEYS:
        if new_prov[pkey] != old_prov[pkey]:
            _fail(
                "INVALID_ERROR_RECEIPT",
                f"provenance mismatch on {pkey}: {old_prov[pkey]!r} vs {new_prov[pkey]!r}",
            )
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
        old_sm = prev.get("smiles")
        new_sm = cur.get("smiles")
        if (
            old_sm is not None
            and new_sm is not None
            and str(old_sm).strip() != str(new_sm).strip()
        ):
            _fail(
                "MALFORMED_PREDS",
                f"smiles mismatch for sample_id {sid!r}: {old_sm!r} vs {new_sm!r}",
            )
        raw_yt_new = cur["y_true"]
        raw_yt_old = prev["y_true"]
        f_yt_new = Fraction(raw_yt_new)
        f_yt_old = Fraction(raw_yt_old)
        if abs(f_yt_new - f_yt_old) > Fraction(1, 10**12):
            _fail(
                "MALFORMED_PREDS",
                f"y_true mismatch for sample_id {sid!r}: {raw_yt_old} vs {raw_yt_new}",
            )
        f_y_old = Fraction(prev["y_pred"])
        f_y_new = Fraction(cur["y_pred"])
        f_err_old = abs(f_y_old - f_yt_old)
        f_err_new = abs(f_y_new - f_yt_new)
        f_delta = f_err_new - f_err_old
        yt_new_int = isinstance(raw_yt_new, int) and not isinstance(raw_yt_new, bool)
        yt_old_int = isinstance(raw_yt_old, int) and not isinstance(raw_yt_old, bool)
        yo_int = isinstance(prev["y_pred"], int) and not isinstance(prev["y_pred"], bool)
        yn_int = isinstance(cur["y_pred"], int) and not isinstance(cur["y_pred"], bool)
        smiles = cur.get("smiles") if cur.get("smiles") is not None else prev.get("smiles")
        diffs.append(
            (
                f_delta,
                {
                    "sample_id": sid,
                    "smiles": smiles,
                    "y_true": _to_finite_num(f_yt_new, prefer_int=yt_new_int),
                    "y_old": _to_finite_num(f_y_old, prefer_int=yo_int),
                    "y_new": _to_finite_num(f_y_new, prefer_int=yn_int),
                    "err_old": _to_finite_num(f_err_old, prefer_int=yo_int or yt_old_int),
                    "err_new": _to_finite_num(f_err_new, prefer_int=yn_int or yt_new_int),
                    "delta_err": _to_finite_num(
                        f_delta, prefer_int=yo_int or yn_int or (yt_old_int and yt_new_int)
                    ),
                },
            )
        )

    regressions = [
        item
        for _, item in sorted(
            (pair for pair in diffs if pair[0] > 0),
            key=lambda pair: (-pair[0], pair[1]["sample_id"]),
        )[:top_k]
    ]
    improvements = [
        item
        for _, item in sorted(
            (pair for pair in diffs if pair[0] < 0),
            key=lambda pair: (pair[0], pair[1]["sample_id"]),
        )[:top_k]
    ]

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
            if not _is_exact_num(val):
                raise ValueError(f"feature value must be a finite number, got {val!r}")
            try:
                fval = float(val)
            except OverflowError as error:
                raise ValueError(f"feature value overflows float: {val!r}") from error
            if not math.isfinite(fval):
                raise ValueError(f"feature value must be a finite number, got {val!r}")
            clean_row.append(fval)
        clean_x.append(clean_row)
    clean_y = []
    for val in errs:
        if not _is_exact_num(val):
            raise ValueError(f"error value must be a finite number, got {val!r}")
        try:
            fval = float(val)
        except OverflowError as error:
            raise ValueError(f"error value overflows float: {val!r}") from error
        if not math.isfinite(fval):
            raise ValueError(f"error value must be a finite number, got {val!r}")
        clean_y.append(fval)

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
