"""Shared strict JSON, JSONL, and split_manifest validation helpers."""

import json
from pathlib import Path

from .v1_guards import GuardError, check_id_sets

FINAL_SPLITS = frozenset({"test", "final_test", "holdout", "holdout_test", "test_set", "eval_test"})
_TEST_MANIFEST_KEYS = frozenset({*FINAL_SPLITS, *(f"{name}_ids" for name in FINAL_SPLITS)})
_DEV_MANIFEST_KEYS = frozenset({"dev-diag", "dev_diag", "dev-diag_ids", "dev_diag_ids"})
_VAL_MANIFEST_KEYS = frozenset({"val", "val_ids"})


def load_json_no_dups(raw_text: str, label: str = "JSON"):
    def _no_dup_pairs(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ValueError(f"duplicate JSON key {key!r} in {label}")
            out[key] = value
        return out

    return json.loads(raw_text.lstrip("\ufeff"), object_pairs_hook=_no_dup_pairs)


def read_jsonl_no_dups(path: Path) -> list[dict]:
    rows = []
    text = path.read_text(encoding="utf-8")
    for line_no, line in enumerate(text.splitlines(), start=1):
        if line.strip():
            rows.append(load_json_no_dups(line, f"{path.name}:{line_no}"))
    return rows


def _norm_id_list(raw: object, key_name: str) -> set[str]:
    if not isinstance(raw, list):
        raise GuardError("MALFORMED_PREDS", f"split_manifest entry {key_name!r} must be a list")
    out: set[str] = set()
    for item in raw:
        norm = str(item).strip()
        if not norm:
            raise GuardError("EMPTY_SPLIT_SET", f"blank sample ID in split_manifest[{key_name!r}]")
        out.add(norm)
    return out


def _parse_single_manifest(
    obj: object,
) -> tuple[set[str] | None, set[str] | None, set[str]]:
    if not isinstance(obj, dict):
        raise GuardError("MALFORMED_PREDS", "split_manifest.json must be a JSON object")
    containers: list[dict] = [obj]
    nested = obj.get("splits")
    if nested is not None:
        if not isinstance(nested, dict):
            raise GuardError("MALFORMED_PREDS", "split_manifest['splits'] must be a JSON object")
        containers.append(nested)

    dev_sets: list[set[str]] = []
    val_sets: list[set[str]] = []
    test_ids: set[str] = set()
    for mapping in containers:
        for raw_key, raw_val in mapping.items():
            if raw_key == "splits":
                continue
            key_norm = str(raw_key).strip().casefold()
            if (
                key_norm in _TEST_MANIFEST_KEYS
                or ("test" in key_norm and key_norm not in _DEV_MANIFEST_KEYS)
                or "holdout" in key_norm
            ):
                test_ids |= _norm_id_list(raw_val, str(raw_key))
            elif key_norm in _DEV_MANIFEST_KEYS:
                dev_sets.append(_norm_id_list(raw_val, str(raw_key)))
            elif key_norm in _VAL_MANIFEST_KEYS:
                val_sets.append(_norm_id_list(raw_val, str(raw_key)))

    if len(dev_sets) > 1 and any(s != dev_sets[0] for s in dev_sets[1:]):
        raise GuardError("MALFORMED_PREDS", "ambiguous dev-diag entries in split_manifest.json")
    if len(val_sets) > 1 and any(s != val_sets[0] for s in val_sets[1:]):
        raise GuardError("MALFORMED_PREDS", "ambiguous val entries in split_manifest.json")
    return (dev_sets[0] if dev_sets else None), (val_sets[0] if val_sets else None), test_ids


def load_run_split_manifest(
    run_dir: Path,
) -> tuple[set[str] | None, set[str] | None, set[str]]:
    rel = "prepare_and_eval/split_manifest.json"
    candidates = [p for p in (run_dir / "code" / rel, run_dir / rel) if p.is_file()]
    if not candidates:
        return None, None, set()
    parsed = []
    for path in candidates:
        try:
            obj = load_json_no_dups(path.read_text(encoding="utf-8"), str(path))
        except (OSError, UnicodeError, ValueError) as error:
            raise GuardError("MALFORMED_PREDS", f"invalid split_manifest: {error}") from error
        parsed.append(_parse_single_manifest(obj))

    all_dev = [d for d, _, _ in parsed if d is not None]
    all_val = [v for _, v, _ in parsed if v is not None]
    test_ids: set[str] = set().union(*(t for _, _, t in parsed))

    if len(all_dev) > 1 and any(d != all_dev[0] for d in all_dev[1:]):
        raise GuardError("MALFORMED_PREDS", "conflicting dev-diag split manifests in run_dir")
    if len(all_val) > 1 and any(v != all_val[0] for v in all_val[1:]):
        raise GuardError("MALFORMED_PREDS", "conflicting val split manifests in run_dir")
    dev_allowed = all_dev[0] if all_dev else None
    val_allowed = all_val[0] if all_val else None

    if dev_allowed and val_allowed:
        check_id_sets(sorted(dev_allowed), sorted(val_allowed), sorted(test_ids))
    elif dev_allowed and test_ids and (dev_allowed & test_ids):
        raise GuardError("TEST_SET_CONTAMINATION", "dev-diag IDs overlap held-out test IDs")
    elif val_allowed and test_ids and (val_allowed & test_ids):
        raise GuardError("TEST_SET_CONTAMINATION", "val IDs overlap held-out test IDs")
    return dev_allowed, val_allowed, test_ids
