import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

_MAP_TAG = re.compile(r"\[[^\[\]]*:\d+\]")
_MAP_SUFFIX = re.compile(r"(\[[^\[\]]*?):\d+(\])")


class CleanSmiles(str):
    def __new__(cls, value: str):
        if not isinstance(value, str):
            raise TypeError("CleanSmiles requires str; use CleanSmiles.from_raw(...) for raw input")
        if not value.strip():
            raise ValueError("SMILES must not be empty or whitespace")
        if _MAP_TAG.search(value):
            raise ValueError("atom-mapped SMILES is not clean; use CleanSmiles.from_raw(...)")
        return super().__new__(cls, value)

    @classmethod
    def from_raw(
        cls,
        raw: str,
        *,
        canonicalize_fn: Callable[[str], str | None] | None = None,
    ) -> "CleanSmiles":
        if not isinstance(raw, str):
            raise TypeError("raw SMILES must be str")
        cleaned = _MAP_SUFFIX.sub(r"\1\2", raw)
        if canonicalize_fn is not None:
            cleaned = canonicalize_fn(cleaned)
            if cleaned is None or not cleaned.strip():
                raise ValueError("canonicalize_fn returned no SMILES")
        return cls(cleaned)


def require_clean_smiles(value: object) -> CleanSmiles:
    if not isinstance(value, CleanSmiles):
        raise TypeError("expected CleanSmiles; construct with CleanSmiles.from_raw(...) first")
    return value


def parse_inputs_strict[T](
    raw_items: Sequence[str],
    *,
    parse_fn: Callable[[str], T | None],
    max_reject_rate: float = 0.0,
) -> list[T]:
    if not raw_items:
        raise ValueError("raw_items must not be empty")
    if not 0.0 <= max_reject_rate <= 1.0:
        raise ValueError("max_reject_rate must be between 0 and 1")
    parsed: list[T] = []
    failures: list[int] = []
    for row_index, raw in enumerate(raw_items, start=1):
        result = parse_fn(raw)
        if result is None:
            failures.append(row_index)
            if max_reject_rate == 0.0:
                raise ValueError(f"invalid input at row {row_index}: {raw!r}")
        else:
            parsed.append(result)
    if len(failures) / len(raw_items) > max_reject_rate:
        raise ValueError(f"rejected rows {failures}; reject rate exceeds {max_reject_rate}")
    return parsed


@dataclass(frozen=True)
class EvalSummary:
    n_expected: int
    n_eval: int
    n_valid: int
    n_invalid: int
    n_correct: int
    accuracy: float
    invalid_rate: float


def evaluate_fixed_denominator[T](
    raw_predictions: Sequence[str],
    expected_targets: Sequence[T],
    *,
    normalize_pred_fn: Callable[[str], T | None],
    is_match_fn: Callable[[T, T], bool] | None = None,
) -> EvalSummary:
    if len(expected_targets) == 0:
        raise ValueError("expected_targets must not be empty")
    if len(raw_predictions) != len(expected_targets):
        raise ValueError("raw_predictions and expected_targets must have equal lengths")
    matcher = is_match_fn or (lambda prediction, target: prediction == target)
    n_valid = n_correct = 0
    for prediction, target in zip(raw_predictions, expected_targets):
        normalized = normalize_pred_fn(prediction)
        if normalized is not None:
            n_valid += 1
            if matcher(normalized, target):
                n_correct += 1
    n_expected = len(expected_targets)
    n_invalid = n_expected - n_valid
    return EvalSummary(
        n_expected,
        n_expected,
        n_valid,
        n_invalid,
        n_correct,
        n_correct / n_expected,
        n_invalid / n_expected,
    )
