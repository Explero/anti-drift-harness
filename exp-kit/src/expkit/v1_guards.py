"""Deterministic validation guards for exp-kit v1 artifacts."""

import csv
import json
import math
import os
import re
import warnings
from pathlib import Path


class GuardError(ValueError):
    """A failed v1 validation guard with a stable machine-readable code."""

    def __init__(self, code, message):
        self.code = code
        super().__init__(f"{code}: {message}")


def _fail(code, message):
    raise GuardError(code, message)


def check_n2(source_path):
    """Check a local artifact path independently of its contents or value claims."""
    raw = source_path.get("source_path") if isinstance(source_path, dict) else source_path
    if not isinstance(raw, (str, os.PathLike)):
        _fail("UNRESOLVABLE_PATH", "source path must be a local path")
    try:
        raw = os.fspath(raw)
        if (
            not isinstance(raw, str)
            or not raw.strip()
            or "\x00" in raw
            or re.match(r"^[\w+.-]+:", raw)
        ):
            _fail("UNRESOLVABLE_PATH", f"invalid source path {raw!r}")
        path = Path(raw)
        path.stat()
        if not path.is_file():
            _fail("NOT_A_FILE", f"{path} is not a regular file")
        with path.open("rb") as stream:
            stream.read(1)
    except FileNotFoundError as error:
        _fail("NONEXISTENT_PATH", str(error))
    except NotADirectoryError as error:
        _fail("UNRESOLVABLE_PATH", str(error))
    except GuardError:
        raise
    except (ValueError, TypeError) as error:
        _fail("UNRESOLVABLE_PATH", str(error))
    except OSError as error:
        _fail("INACCESSIBLE_PATH", str(error))
    try:
        text = path.read_text()
    except UnicodeDecodeError as error:
        _fail("MALFORMED_SOURCE_FILE", str(error))
    except OSError as error:
        _fail("INACCESSIBLE_PATH", str(error))
    if not text.strip():
        _fail("EMPTY_SOURCE_FILE", f"{path} is empty")
    suffix = path.suffix.lower()
    try:
        if suffix == ".json":
            json.loads(text)
        elif suffix == ".jsonl":
            for line in text.splitlines():
                if line.strip():
                    json.loads(line)
    except json.JSONDecodeError as error:
        _fail("MALFORMED_SOURCE_FILE", str(error))
    return True


def _record_matches(record, rid):
    return (
        isinstance(record, dict)
        and str(record.get("record_id", record.get("id", ""))).strip() == str(rid).strip()
    )


def verify_value(claim):
    check_n2(claim)
    path = Path(claim["source_path"])
    rid = claim.get("record_id")
    try:
        suffix = path.suffix.lower()
        if suffix == ".json":
            data = json.loads(path.read_text())
            if isinstance(data, list):
                data = next(item for item in data if _record_matches(item, rid))
            elif isinstance(data, dict) and not _record_matches(data, rid):
                # A keyed mapping carries provenance in its record key.
                key = str(rid).strip()
                if key not in data or not isinstance(data[key], dict):
                    _fail("INVALID_RECORD_ID", "record ID does not match the source")
                data = data[key]
                if ("id" in data or "record_id" in data) and not _record_matches(data, rid):
                    _fail("INVALID_RECORD_ID", "record ID conflicts with its mapping key")
            value = data
            for part in str(claim["field"]).split("."):
                value = value[part]
            unit = value.get("unit") if isinstance(value, dict) else None
            if isinstance(value, dict) and "value" in value:
                value = value["value"]
            if unit is None and isinstance(data, dict):
                unit = data.get(f"{claim['field']}_unit", data.get("unit"))
        elif suffix in {".jsonl", ".ndjson", ".csv"}:
            if suffix == ".csv":
                with path.open(newline="") as stream:
                    rows = list(csv.DictReader(stream))
            else:
                rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
            data = next(item for item in rows if _record_matches(item, rid))
            value = data[claim["field"]]
            unit = data.get(f"{claim['field']}_unit", data.get("unit"))
            if isinstance(value, dict):
                unit = value.get("unit", unit)
                value = value.get("value", value)
        else:
            _fail("PATH_UNPARSEABLE", f"unsupported artifact format {suffix!r}")
    except GuardError:
        raise
    except OSError as error:
        _fail("INACCESSIBLE_PATH", str(error))
    except StopIteration:
        _fail("INVALID_RECORD_ID", "record ID does not match the source")
    except (ValueError, KeyError, TypeError, csv.Error) as error:
        _fail("PATH_UNPARSEABLE", str(error))
    if rid is None or not str(rid).strip():
        _fail("INVALID_RECORD_ID", "a non-empty record ID is required")
    expected_unit = claim.get("unit")
    if (
        not isinstance(expected_unit, str)
        or not expected_unit.strip()
        or not isinstance(unit, str)
        or not unit.strip()
        or unit != expected_unit
    ):
        _fail("VALUE_MISMATCH", "non-empty matching units are required")
    expected = claim.get("expected_value")
    if isinstance(value, bool) or isinstance(expected, bool):
        _fail("VALUE_MISMATCH", "boolean values are not numeric observations")
    try:
        observed_number, expected_number = float(value), float(expected)
        tolerance = float(claim.get("tol", 1e-6))
    except (TypeError, ValueError, OverflowError):
        _fail("VALUE_MISMATCH", "values and tolerance must be finite numbers")
    if not all(math.isfinite(x) for x in (observed_number, expected_number, tolerance)):
        _fail("VALUE_MISMATCH", "values and tolerance must be finite numbers")
    if tolerance < 0 or not math.isclose(
        observed_number, expected_number, rel_tol=0.0, abs_tol=tolerance
    ):
        _fail("VALUE_MISMATCH", f"found {value!r}, expected {expected!r}")
    return True


def check_promotion(gates, target_verdict="keep"):
    if str(target_verdict).lower() in {"keep", "pilot", "confirmatory"} and not any(
        g.get("type") == "B" for g in gates
    ):
        _fail("NO_CROSS_FAMILY_ACQUIT", "promotion requires an independent type B gate")
    return True


def normalize_model_family(model):
    name = re.split(r"[/:]", str(model or "").strip().lower())[-1].strip()
    for prefixes, family in (
        (("claude",), "claude"),
        (("gpt", "codex", "chatgpt", "o1", "o3", "o4"), "openai"),
        (("gemini",), "gemini"),
        (("grok",), "xai"),
        (("deepseek",), "deepseek"),
        (("qwen",), "qwen"),
        (("llama",), "meta"),
    ):
        if name.startswith(prefixes):
            return family
    return name


def check_identity(judge_model, author_models, auditor_session_id, builder_session_ids):
    author_models = [author_models] if isinstance(author_models, str) else author_models or []
    if isinstance(builder_session_ids, str):
        builder_session_ids = [builder_session_ids]
    models = [judge_model, *author_models]
    sessions = [auditor_session_id, *(builder_session_ids or [])]
    if (
        not author_models
        or not builder_session_ids
        or any(not isinstance(x, str) or not x.strip() for x in models + sessions)
        or any(not normalize_model_family(x) for x in models)
    ):
        _fail("INVALID_IDENTITY", "non-empty model names and session IDs are required")
    if auditor_session_id.strip() in {x.strip() for x in builder_session_ids} or (
        normalize_model_family(judge_model) in {normalize_model_family(x) for x in author_models}
    ):
        _fail("SELF_ACQUIT", "reviewer shares a model family or session with the builder")
    return True


def check_revive_if(text):
    candidate = (
        Path(text)
        if isinstance(text, Path)
        or isinstance(text, str)
        and "\n" not in text
        and text.endswith(".md")
        else None
    )
    if candidate is not None and candidate.is_file():
        try:
            text = candidate.read_text()
        except (OSError, PermissionError) as error:
            _fail("PATH_UNREADABLE", str(error))
    for line in str(text).splitlines():
        if "revive_if=" not in line:
            continue
        value = line.split("revive_if=", 1)[1].strip()
        match = re.fullmatch(r"(data|compute|tool|method|literature):\s*(.+)", value)
        condition = match.group(2).strip() if match else ""
        condition = re.sub(r"^[\W_]+|[\W_]+$", "", condition).casefold()
        if not condition or condition in {"todo", "tbd", "none", "null", "n/a", "na", "无"}:
            _fail("REVIVE_NOT_CONDITION", f"invalid revive_if value {value!r}")
    return True


def _ids(value):
    if isinstance(value, (list, set, tuple)):
        data = value
    else:
        path = Path(value)
        if not path.is_file():
            _fail("PATH_MISSING", f"ID file {path} is missing")
        data = (
            json.loads(path.read_text())
            if path.suffix == ".json"
            else path.read_text().splitlines()
        )
    result = {str(item).strip() for item in data}
    if "" in result:
        _fail("EMPTY_SPLIT_SET", "blank split IDs are forbidden")
    return result


def check_id_sets(
    discovery_ids,
    validation_ids,
    heldout_test_ids=None,
    discovery_split=None,
    validation_split=None,
):
    final_names = {"test", "final_test", "holdout_test", "test_set", "eval_test"}
    labels = {str(discovery_split).strip().casefold(), str(validation_split).strip().casefold()}
    if labels & final_names:
        _fail("FINAL_TEST_FORBIDDEN", "final test splits cannot be opened")
    discovery, validation = _ids(discovery_ids), _ids(validation_ids)
    names = discovery | validation
    if any(name.strip().casefold() in final_names for name in names):
        _fail(
            "FINAL_TEST_FORBIDDEN", "final test splits cannot be used for discovery or validation"
        )
    if not discovery or not validation:
        _fail("EMPTY_SPLIT_SET", "discovery and validation sets must both be non-empty")
    if discovery & validation:
        _fail("CIRCULAR_TEST", f"overlapping IDs {sorted(discovery & validation)!r}")
    if heldout_test_ids is not None and validation & _ids(heldout_test_ids):
        _fail("TEST_SET_CONTAMINATION", "validation IDs overlap held-out test IDs")
    return True


def check_receipt(stage, verdict, review_status, receipt_path):
    if stage == "exploratory" or not (stage in {"confirmatory", "promote"} or verdict == "keep"):
        return True
    if (
        review_status is None
        or str(review_status).strip().upper() in {"", "MISSING", "REVIEW_UNAVAILABLE"}
        or not receipt_path
    ):
        _fail("FAIL_CLOSED", "formal promotion requires an available independent audit receipt")
    try:
        path = Path(receipt_path)
        content = path.read_text(encoding="utf-8")
        if not content.strip():
            _fail("FAIL_CLOSED", "audit receipt is empty")
        if path.suffix.lower() == ".json":
            receipt = json.loads(content)
            if not isinstance(receipt, dict) or not receipt:
                _fail("FAIL_CLOSED", "JSON audit receipt must be a non-empty object")
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        _fail("FAIL_CLOSED", str(error))
    except GuardError:
        raise
    except (ValueError, TypeError) as error:
        _fail("FAIL_CLOSED", str(error))
    return True


def validate(data):
    """Run checks listed as objects with a `check` name and check-specific fields."""
    mode = os.getenv("EXPKIT_V1_GUARDS", "strict").lower()
    if mode == "off":
        return True
    if mode not in {"warn", "strict"}:
        raise ValueError("EXPKIT_V1_GUARDS must be off, warn, or strict")
    funcs = {
        "N1": verify_value,
        "N2": check_n2,
        "N3": lambda x: check_promotion(x["gates"], x.get("target_verdict", "keep")),
        "N4": lambda x: check_identity(
            x.get("judge_model"),
            x.get("author_models", []),
            x.get("auditor_session_id"),
            x.get("builder_session_ids"),
        ),
        "N6": lambda x: check_revive_if(x["text"]),
        "N7": lambda x: check_id_sets(
            x["discovery_ids"],
            x["validation_ids"],
            x.get("heldout_test_ids"),
            x.get("discovery_split"),
            x.get("validation_split"),
        ),
        "N12": lambda x: check_receipt(
            x.get("stage"), x.get("verdict"), x.get("review_status"), x.get("receipt_path")
        ),
    }
    for item in data.get("checks", []):
        name = item.get("check")
        if name not in funcs:
            raise ValueError(f"unknown v1 guard {name!r}")
        try:
            funcs[name](item)
        except GuardError as error:
            if mode == "strict":
                raise
            warnings.warn(str(error), UserWarning, stacklevel=2)
    return True


check_n1 = verify_value
check_n3 = check_promotion
check_n4 = check_identity
check_n6 = check_revive_if
check_n7 = check_id_sets
check_n12 = check_receipt
