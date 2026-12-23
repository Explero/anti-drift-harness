import pytest

from expkit.chem import (
    CleanSmiles,
    evaluate_fixed_denominator,
    parse_inputs_strict,
    require_clean_smiles,
)


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("[C:1]", "[C]"),
        ("[CH3:2]", "[CH3]"),
        ("[O-:3]", "[O-]"),
        ("[13CH3:4]", "[13CH3]"),
        ("[C@H:5]", "[C@H]"),
    ],
)
def test_clean_smiles_removes_mapping(raw, expected):
    assert CleanSmiles.from_raw(raw) == expected


def test_clean_smiles_rejects_invalid_and_mapped():
    for value in ("", "  ", "[CH3:1]"):
        with pytest.raises(ValueError):
            CleanSmiles(value)
    with pytest.raises(TypeError):
        CleanSmiles(3)


def test_clean_smiles_canonicalize_and_require():
    assert CleanSmiles.from_raw("C", canonicalize_fn=str.lower) == "c"
    with pytest.raises(ValueError):
        CleanSmiles.from_raw("C", canonicalize_fn=lambda _: None)
    with pytest.raises(TypeError):
        require_clean_smiles("C")
    assert require_clean_smiles(CleanSmiles("C")) == "C"


def test_parse_inputs_strict_rejects_rows_and_empty():
    with pytest.raises(ValueError, match="row 2"):
        parse_inputs_strict(["ok", "bad"], parse_fn=lambda x: x if x == "ok" else None)
    with pytest.raises(ValueError, match="reject rate"):
        parse_inputs_strict(
            ["ok", "bad"], parse_fn=lambda x: x if x == "ok" else None, max_reject_rate=0.4
        )
    with pytest.raises(ValueError, match="empty"):
        parse_inputs_strict([], parse_fn=lambda x: x)


def test_evaluate_fixed_denominator_counts_invalid():
    summary = evaluate_fixed_denominator(
        ["a", "?", "b"], ["a", "b", "b"], normalize_pred_fn=lambda x: None if x == "?" else x
    )
    assert (summary.n_eval, summary.n_valid, summary.n_invalid, summary.n_correct) == (3, 2, 1, 2)
    assert summary.accuracy == pytest.approx(2 / 3)
    assert summary.invalid_rate == pytest.approx(1 / 3)
    with pytest.raises(ValueError, match="must not be empty"):
        evaluate_fixed_denominator([], [], normalize_pred_fn=lambda x: x)
    with pytest.raises(ValueError, match="equal lengths"):
        evaluate_fixed_denominator([], ["a"], normalize_pred_fn=lambda x: x)
