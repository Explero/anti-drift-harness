import json
import os
import subprocess
import sys

import pytest

from expkit.v1_guards import (
    GuardError,
    check_id_sets,
    check_identity,
    check_n2,
    check_promotion,
    check_receipt,
    check_revive_if,
    validate,
    verify_value,
)


def code(call):
    with pytest.raises(GuardError) as error:
        call()
    return error.value.code


def test_n1_structured_rows_and_canary(tmp_path):
    path = tmp_path / "values.csv"
    path.write_text("id,val,val_unit\nA,1,eV\nB,2,eV\n")
    assert verify_value(
        {
            "record_id": "A",
            "field": "val",
            "expected_value": 1,
            "unit": "eV",
            "source_path": str(path),
        }
    )
    assert (
        code(
            lambda: verify_value(
                {
                    "record_id": "A",
                    "field": "val",
                    "expected_value": 2,
                    "unit": "eV",
                    "source_path": str(path),
                }
            )
        )
        == "VALUE_MISMATCH"
    )
    for size in (1, 4, 32):
        artifact = tmp_path / f"{size}.jsonl"
        artifact.write_text(
            "".join(json.dumps({"id": str(i), "v": i, "v_unit": "eV"}) + "\n" for i in range(size))
        )
        for i in range(size):
            if not verify_value(
                {
                    "record_id": str(i),
                    "field": "v",
                    "expected_value": i,
                    "unit": "eV",
                    "source_path": str(artifact),
                }
            ):
                raise AssertionError("canary value check failed")


def test_n2_path_codes(tmp_path):
    assert (
        code(
            lambda: verify_value(
                {"field": "x", "expected_value": 1, "source_path": str(tmp_path / "none.json")}
            )
        )
        == "NONEXISTENT_PATH"
    )
    assert (
        code(
            lambda: verify_value({"field": "x", "expected_value": 1, "source_path": str(tmp_path)})
        )
        == "NOT_A_FILE"
    )
    malformed = tmp_path / "bad.json"
    malformed.write_text("{")
    assert (
        code(
            lambda: verify_value({"field": "x", "expected_value": 1, "source_path": str(malformed)})
        )
        == "MALFORMED_SOURCE_FILE"
    )


def test_n3_type_b_required():
    assert code(lambda: check_promotion([{"type": "A"}], "keep")) == "NO_CROSS_FAMILY_ACQUIT"
    assert check_promotion([{"type": "A"}, {"type": "B"}], "confirmatory")


def test_n4_model_and_session_identity():
    assert code(lambda: check_identity("claude-opus-5-5", ["claude"], "a", ["b"])) == "SELF_ACQUIT"
    assert code(lambda: check_identity("gemini", ["claude"], "same", ["same"])) == "SELF_ACQUIT"
    assert check_identity("gemini", ["claude"], "aud", ["build"])


def test_n6_revive_if_categories():
    assert check_revive_if("dead end\nrevive_if=method:retune calibration with DFT-D4")
    assert code(lambda: check_revive_if("revive_if=:empty")) == "REVIVE_NOT_CONDITION"
    assert code(lambda: check_revive_if("revive_if=unknown:condition")) == "REVIVE_NOT_CONDITION"


def test_n7_frozen_sets():
    assert code(lambda: check_id_sets([1, 2], [2, 3])) == "CIRCULAR_TEST"
    assert code(lambda: check_id_sets([1], [2], [2])) == "TEST_SET_CONTAMINATION"
    assert check_id_sets([1], [2], [3])


def test_n12_formal_fail_closed_and_exploration(tmp_path):
    assert (
        code(lambda: check_receipt("confirmatory", "keep", "MISSING", tmp_path / "no"))
        == "FAIL_CLOSED"
    )
    assert check_receipt("exploratory", "discard", "REVIEW_UNAVAILABLE", None)
    receipt = tmp_path / "receipt.json"
    receipt.write_text("{}")
    assert code(lambda: check_receipt("promote", "keep", "PASS", receipt)) == "FAIL_CLOSED"


def test_cli_negative_positive_and_off(tmp_path):
    payload = tmp_path / "checks.json"
    payload.write_text(
        json.dumps(
            {"checks": [{"check": "N3", "gates": [{"type": "A"}], "target_verdict": "keep"}]}
        )
    )
    command = [sys.executable, "-O", "-m", "expkit.cli", "check-v1", str(payload)]
    bad = subprocess.run(command, capture_output=True, text=True, check=False)
    if bad.returncode == 0 or "NO_CROSS_FAMILY_ACQUIT" not in bad.stderr:
        raise AssertionError(f"unexpected CLI result: {bad.returncode} {bad.stderr}")
    off = subprocess.run(
        command,
        env={**os.environ, "EXPKIT_V1_GUARDS": "off"},
        capture_output=True,
        text=True,
        check=False,
    )
    if off.returncode != 0:
        raise AssertionError(f"off mode failed: {off.stderr}")
    payload.write_text(
        json.dumps(
            {"checks": [{"check": "N3", "gates": [{"type": "B"}], "target_verdict": "keep"}]}
        )
    )
    good = subprocess.run(command, capture_output=True, text=True, check=False)
    if good.returncode != 0:
        raise AssertionError(f"positive CLI failed: {good.stderr}")


def test_validate_dispatches():
    assert validate({"checks": [{"check": "N6", "text": "legacy line"}]})


# Regression cases run through the unit dispatcher and both installed CLI entry points.
@pytest.fixture(params=("unit", "console", "module"))
def guard_runner(request, tmp_path):
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]

    def run(item, expected=None):
        if request.param == "unit":
            if expected is None:
                if validate({"checks": [item]}) is not True:
                    raise AssertionError("positive guard did not pass")
            else:
                with pytest.raises(GuardError) as error:
                    validate({"checks": [item]})
                if error.value.code != expected:
                    raise AssertionError(f"expected {expected}, got {error.value.code}")
            return
        payload = tmp_path / "regression-checks.json"
        payload.write_text(json.dumps({"checks": [item]}))
        command = (
            [str(root / ".venv/bin/expkit")]
            if request.param == "console"
            else [str(root / ".venv/bin/python"), "-O", "-m", "expkit"]
        )
        result = subprocess.run(
            [*command, "check-v1", str(payload)],
            cwd=root,
            env={**os.environ, "EXPKIT_V1_GUARDS": "strict"},
            capture_output=True,
            text=True,
            check=False,
        )
        if expected is None:
            if result.returncode != 0:
                raise AssertionError(f"positive CLI failed {result.returncode}: {result.stderr}")
        elif (
            result.returncode != 1 or expected not in result.stderr or "Traceback" in result.stderr
        ):
            raise AssertionError(f"expected {expected}, got {result.returncode}: {result.stderr}")

    return run


def value_claim(tmp_path, record=None, suffix=".json"):
    path = tmp_path / ("observation" + suffix)
    if record is None:
        record = {"id": "A", "v": 1.25, "unit": "eV"}
    if suffix == ".csv":
        import csv

        with path.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(record))
            writer.writeheader()
            writer.writerow(record)
    else:
        path.write_text(json.dumps(record) + "\n")
    return {
        "check": "N1",
        "source_path": str(path),
        "record_id": "A",
        "field": "v",
        "expected_value": 1.25,
        "unit": "eV",
    }


@pytest.mark.parametrize("side", ("observed", "expected"))
@pytest.mark.parametrize("value", (float("nan"), float("inf"), -float("inf"), True, False))
def test_regression_n1_invalid_numbers(guard_runner, tmp_path, side, value):
    claim = value_claim(
        tmp_path, {"id": "A", "v": value if side == "observed" else 1.25, "unit": "eV"}
    )
    if side == "expected":
        claim["expected_value"] = value
    guard_runner(claim, "VALUE_MISMATCH")


@pytest.mark.parametrize("suffix", (".json", ".jsonl", ".csv"))
@pytest.mark.parametrize(
    "field,value",
    (
        ("record_id", None),
        ("record_id", ""),
        ("record_id", " "),
        ("record_id", "wrong"),
        ("unit", None),
        ("unit", ""),
        ("unit", " "),
        ("unit", "kcal/mol"),
    ),
)
def test_regression_n1_required_provenance(guard_runner, tmp_path, suffix, field, value):
    claim = value_claim(tmp_path, suffix=suffix)
    if value is None:
        claim.pop(field)
    else:
        claim[field] = value
    guard_runner(claim, "INVALID_RECORD_ID" if field == "record_id" else "VALUE_MISMATCH")


@pytest.mark.parametrize("unit", (None, "", " ", "kcal/mol"))
def test_regression_n1_record_unit(guard_runner, tmp_path, unit):
    record = {"id": "A", "v": 1.25}
    if unit is not None:
        record["unit"] = unit
    guard_runner(value_claim(tmp_path, record), "VALUE_MISMATCH")


@pytest.mark.parametrize("suffix", (".json", ".jsonl", ".csv"))
def test_regression_n1_positive(guard_runner, tmp_path, suffix):
    guard_runner(value_claim(tmp_path, suffix=suffix))


@pytest.mark.parametrize("raw", (None, "", " ", "\x00bad", "gpu01:/artifact", {}, 17))
def test_regression_n2_unresolvable(guard_runner, raw):
    guard_runner({"check": "N2", "source_path": raw}, "UNRESOLVABLE_PATH")


@pytest.mark.parametrize(
    "kind,expected",
    (
        ("missing", "NONEXISTENT_PATH"),
        ("directory", "NOT_A_FILE"),
        ("unreadable", "INACCESSIBLE_PATH"),
        ("file", None),
    ),
)
def test_regression_n2_paths(guard_runner, tmp_path, kind, expected):
    path = tmp_path / "artifact.bin"
    if kind == "directory":
        path.mkdir()
    elif kind != "missing":
        path.write_bytes(b"arbitrary unstructured artifact")
    try:
        if kind == "unreadable":
            path.chmod(0)
        guard_runner({"check": "N2", "source_path": str(path)}, expected)
    finally:
        if kind == "unreadable":
            path.chmod(0o600)


def test_regression_n2_standalone_and_n1_integration(tmp_path):
    path = tmp_path / "source.txt"
    path.write_text("unstructured data")
    if not check_n2(path):
        raise AssertionError("N2 incorrectly required a value claim")
    path.chmod(0)
    try:
        with pytest.raises(GuardError, match="INACCESSIBLE_PATH"):
            verify_value({"source_path": str(path)})
    finally:
        path.chmod(0o600)


@pytest.mark.parametrize(
    "suffix,content,expected",
    (
        (".json", "", "EMPTY_SOURCE_FILE"),
        (".json", "{", "MALFORMED_SOURCE_FILE"),
        (".jsonl", '{"id": 1}\n{', "MALFORMED_SOURCE_FILE"),
        (".txt", "readable text", None),
        (".json", '{"id": 1}', None),
    ),
)
def test_regression_n2_source_content(guard_runner, tmp_path, suffix, content, expected):
    path = tmp_path / ("source" + suffix)
    path.write_text(content)
    item = {"check": "N2", "source_path": str(path)}
    guard_runner(item, expected)
    if expected is None and not check_n2(path):
        raise AssertionError("valid source content was rejected")


@pytest.mark.parametrize(
    "judge,author",
    (
        ("anthropic/claude-opus-5-5", "claude-opus-5-5"),
        (" OPENAI:gpt-6.2-sol ", "codex-next"),
        ("openai/chatgpt-v2", "gpt6"),
        ("openai:o1-preview", "o3-pro"),
        ("o4-mini", "gpt6"),
        ("google/gemini-4-neon", "vertex/gemini-pro"),
        ("provider/grok4", "grok3"),
        ("provider:deepseek-v4", "deepseek-r2"),
        ("provider/qwen3", "qwen4"),
        ("meta/llama4", "llama3"),
    ),
)
def test_regression_n4_family(guard_runner, judge, author):
    guard_runner(
        {
            "check": "N4",
            "judge_model": judge,
            "author_models": [author],
            "auditor_session_id": "a",
            "builder_session_ids": ["b"],
        },
        "SELF_ACQUIT",
    )


@pytest.mark.parametrize(
    "field,value",
    (
        ("judge_model", ""),
        ("judge_model", "  "),
        ("judge_model", "provider/"),
        ("author_models", [""]),
        ("author_models", [" "]),
        ("author_models", []),
        ("auditor_session_id", ""),
        ("auditor_session_id", " "),
        ("builder_session_ids", [""]),
        ("builder_session_ids", [" "]),
    ),
)
def test_regression_n4_invalid_identity(guard_runner, field, value):
    claim = {
        "check": "N4",
        "judge_model": "gemini",
        "author_models": ["claude"],
        "auditor_session_id": "a",
        "builder_session_ids": ["b"],
    }
    claim[field] = value
    guard_runner(claim, "INVALID_IDENTITY")


def test_regression_n4_positive(guard_runner):
    guard_runner(
        {
            "check": "N4",
            "judge_model": "google/gemini-pro",
            "author_models": ["anthropic/claude-opus-5-5"],
            "auditor_session_id": "a",
            "builder_session_ids": ["b"],
        }
    )


@pytest.mark.parametrize(
    "condition",
    (
        "TODO",
        "TBD",
        "none",
        "null",
        "null.",
        "n/a",
        "na",
        "?",
        "-",
        "...",
        "无",
        " **tOdO!** ",
        "(NULL.)",
        " [n/A] ",
    ),
)
def test_regression_n6_placeholders(guard_runner, condition):
    guard_runner({"check": "N6", "text": "revive_if=data:" + condition}, "REVIVE_NOT_CONDITION")


@pytest.mark.parametrize("category", ("data", "compute", "tool", "method", "literature"))
def test_regression_n6_positive_and_legacy(guard_runner, category):
    guard_runner({"check": "N6", "text": f"revive_if={category}:new verified evidence arrives"})
    guard_runner({"check": "N6", "text": "legacy dead end\nold entry without a condition"})


@pytest.mark.parametrize(
    "discovery,validation,expected",
    (
        ([], ["a"], "EMPTY_SPLIT_SET"),
        (["a"], [], "EMPTY_SPLIT_SET"),
        (["final_test"], [], "FINAL_TEST_FORBIDDEN"),
        (["a"], ["TEST"], "FINAL_TEST_FORBIDDEN"),
        (["a"], ["holdout_test"], "FINAL_TEST_FORBIDDEN"),
        (["test_set"], ["a"], "FINAL_TEST_FORBIDDEN"),
        (["a"], ["eval_test"], "FINAL_TEST_FORBIDDEN"),
        ([1], ["1"], "CIRCULAR_TEST"),
        ([" a "], ["a"], "CIRCULAR_TEST"),
        ([" "], ["a"], "EMPTY_SPLIT_SET"),
        (["a"], [""], "EMPTY_SPLIT_SET"),
        (["a"], ["b"], None),
    ),
)
def test_regression_n7_sets(guard_runner, discovery, validation, expected):
    guard_runner(
        {"check": "N7", "discovery_ids": discovery, "validation_ids": validation}, expected
    )


@pytest.mark.parametrize("label", ("discovery_split", "validation_split"))
@pytest.mark.parametrize("name", ("test", "final_test", "holdout_test", "test_set", " EVAL_TEST "))
def test_regression_n7_split_labels(guard_runner, label, name):
    guard_runner(
        {"check": "N7", "discovery_ids": ["a"], "validation_ids": ["b"], label: name},
        "FINAL_TEST_FORBIDDEN",
    )


@pytest.mark.parametrize(
    "suffix,content",
    (
        (".json", ""),
        (".json", " "),
        (".json", "{"),
        (".json", "{}"),
        (".json", "[]"),
        (".json", "[1]"),
        (".json", "null"),
        (".json", '"receipt"'),
        (".txt", ""),
        (".txt", "  \n"),
        (".txt", b"\xff"),
    ),
)
def test_regression_n12_bad_receipts(guard_runner, tmp_path, suffix, content):
    path = tmp_path / ("receipt" + suffix)
    path.write_bytes(content if isinstance(content, bytes) else content.encode())
    guard_runner(
        {
            "check": "N12",
            "stage": "promote",
            "verdict": "keep",
            "review_status": "PASS",
            "receipt_path": str(path),
        },
        "FAIL_CLOSED",
    )


@pytest.mark.parametrize("suffix", (".json", ".txt"))
def test_regression_n12_unreadable(guard_runner, tmp_path, suffix):
    path = tmp_path / ("receipt" + suffix)
    path.write_text('{"verdict": "PASS"}')
    path.chmod(0)
    try:
        guard_runner(
            {
                "check": "N12",
                "stage": "confirmatory",
                "verdict": "keep",
                "review_status": "PASS",
                "receipt_path": str(path),
            },
            "FAIL_CLOSED",
        )
    finally:
        path.chmod(0o600)


@pytest.mark.parametrize("suffix", (".json", ".txt"))
def test_regression_n12_positive(guard_runner, tmp_path, suffix):
    path = tmp_path / ("receipt" + suffix)
    path.write_text('{"verdict": "PASS"}' if suffix == ".json" else "independent audit PASS")
    guard_runner(
        {
            "check": "N12",
            "stage": "promote",
            "verdict": "keep",
            "review_status": "PASS",
            "receipt_path": str(path),
        }
    )


@pytest.mark.parametrize("verdict", ("keep", "discard"))
def test_regression_n12_exploratory_exemption(guard_runner, verdict):
    guard_runner(
        {
            "check": "N12",
            "stage": "exploratory",
            "verdict": verdict,
            "review_status": "REVIEW_UNAVAILABLE",
            "receipt_path": None,
        }
    )


@pytest.mark.parametrize("shape", ("list", "mapping", "nested"))
def test_regression_n1_json_record_shapes(guard_runner, tmp_path, shape):
    claim = value_claim(tmp_path)
    path = tmp_path / "observation.json"
    record = {"id": "A", "v": 1.25, "unit": "eV"}
    if shape == "list":
        data = [{"id": "other", "v": 99, "unit": "eV"}, record]
    elif shape == "mapping":
        data = {"A": {"v": 1.25, "unit": "eV"}}
    else:
        data = {"id": "A", "measurement": {"v": {"value": 1.25, "unit": "eV"}}}
        claim["field"] = "measurement.v"
    path.write_text(json.dumps(data))
    guard_runner(claim)


@pytest.mark.parametrize("label", ("discovery_split", "validation_split"))
def test_regression_n7_final_label_prevents_open(guard_runner, tmp_path, label):
    guard_runner(
        {
            "check": "N7",
            "discovery_ids": str(tmp_path / "must-not-open"),
            "validation_ids": ["b"],
            label: "final_test",
        },
        "FINAL_TEST_FORBIDDEN",
    )


@pytest.mark.parametrize(
    "model,family",
    (
        ("anthropic/claude-opus-5-5", "claude"),
        ("openai:gpt-6.2-sol", "openai"),
        (" codex-next ", "openai"),
        ("CHATGPT", "openai"),
        ("o1", "openai"),
        ("o3", "openai"),
        ("o4", "openai"),
        ("vertex/gemini-pro", "gemini"),
        ("xai/grok4", "xai"),
        ("provider/deepseek-r1", "deepseek"),
        ("provider/qwen3", "qwen"),
        ("meta/llama4", "meta"),
    ),
)
def test_regression_n4_exact_family_names(model, family):
    from expkit.v1_guards import normalize_model_family

    actual = normalize_model_family(model)
    if actual != family:
        raise AssertionError(f"{model} normalized to {actual}, expected {family}")
