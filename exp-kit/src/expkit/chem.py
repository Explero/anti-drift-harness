import math
import numbers
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from .v1_guards import GuardError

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


def _smiles_to_bitmask(smiles: str) -> int:
    if not isinstance(smiles, str) or not smiles.strip():
        raise GuardError("MALFORMED_SMILES", f"invalid SMILES: {smiles!r}")
    try:
        from rdkit import Chem
        from rdkit.Chem import AllChem, rdFingerprintGenerator
    except ImportError:
        Chem = None
        AllChem = None
        rdFingerprintGenerator = None
    if Chem is not None:
        mol = Chem.MolFromSmiles(smiles)
        if mol is None:
            raise GuardError("MALFORMED_SMILES", f"RDKit failed to parse SMILES: {smiles!r}")
        if hasattr(rdFingerprintGenerator, "GetMorganGenerator"):
            gen = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=2048)
            fp = gen.GetFingerprint(mol)
        else:
            fp = AllChem.GetMorganFingerprintAsBitVect(mol, 2, nBits=2048)
        mask = 0
        for bit in fp.GetOnBits():
            mask |= 1 << int(bit)
        return mask
    try:
        from skfp.fingerprints import ECFPFingerprint
    except ImportError as error:
        raise GuardError(
            "FINGERPRINT_BACKEND_MISSING",
            "install rdkit or scikit-fingerprints, or pass precomputed fingerprints/fp_fn",
        ) from error
    arr = ECFPFingerprint(fp_size=2048, radius=2).transform([smiles])[0]
    mask = 0
    for idx, bit in enumerate(arr):
        if int(bit):
            mask |= 1 << idx
    return mask


def _is_bool_like(value: object) -> bool:
    return isinstance(value, bool) or type(value).__name__ == "bool_"


def _coerce_fingerprint(
    value: object, expected_width: int | None, expected_kind: str | None
) -> tuple[int, int | None, str]:
    if _is_bool_like(value):
        raise ValueError("fingerprint cannot be bool")
    if isinstance(value, numbers.Integral):
        if expected_kind is not None and expected_kind != "int":
            raise ValueError(
                f"mixed fingerprint representations disallowed: {expected_kind!r} vs 'int'"
            )
        ival = int(value)
        if ival < 0:
            raise ValueError("integer fingerprint bitmask must be >= 0")
        if expected_width is not None and ival.bit_length() > expected_width:
            raise ValueError(
                f"integer bitmask bit_length {ival.bit_length()} exceeds width {expected_width}"
            )
        if ival == 0:
            raise GuardError(
                "INVALID_FINGERPRINT",
                "all-zero fingerprint is uninformative and disallowed in leakage checks",
            )
        return ival, expected_width, "int"
    if isinstance(value, (set, frozenset)):
        if expected_kind is not None and expected_kind != "set":
            raise ValueError(
                f"mixed fingerprint representations disallowed: {expected_kind!r} vs 'set'"
            )
        mask = 0
        for bit in value:
            if _is_bool_like(bit) or not isinstance(bit, numbers.Integral) or int(bit) < 0:
                raise ValueError(f"fingerprint bit index must be non-negative int: {bit!r}")
            bidx = int(bit)
            if expected_width is not None and bidx >= expected_width:
                raise ValueError(f"fingerprint bit index {bidx} >= width {expected_width}")
            mask |= 1 << bidx
        if mask == 0:
            raise GuardError(
                "INVALID_FINGERPRINT",
                "all-zero fingerprint is uninformative and disallowed in leakage checks",
            )
        return mask, expected_width, "set"
    if isinstance(value, (str, bytes, bytearray, Mapping)):
        raise ValueError("unsupported fingerprint container type")  # noqa: TRY004
    if expected_kind is not None and expected_kind != "dense":
        raise ValueError(
            f"mixed fingerprint representations disallowed: {expected_kind!r} vs 'dense'"
        )
    try:
        seq = list(value)
    except TypeError as error:
        raise ValueError(f"unsupported fingerprint type: {type(value).__name__}") from error
    if not seq:
        raise ValueError("binary fingerprint sequence must not be empty")
    width = len(seq)
    if expected_width is not None and width != expected_width:
        raise ValueError(f"fingerprint length mismatch: {width} != {expected_width}")
    mask = 0
    for idx, bit in enumerate(seq):
        if _is_bool_like(bit):
            active = bool(bit)
        elif isinstance(bit, numbers.Integral) and int(bit) in (0, 1):
            active = int(bit) == 1
        else:
            raise ValueError(f"binary fingerprint entry must be 0/1/bool, got {bit!r}")
        if active:
            mask |= 1 << idx
    if mask == 0:
        raise GuardError(
            "INVALID_FINGERPRINT",
            "all-zero fingerprint is uninformative and disallowed in leakage checks",
        )
    return mask, width, "dense"


def check_split_tanimoto_leakage(
    train_items: Sequence[object],
    eval_items: Sequence[object],
    *,
    max_tanimoto: float = 0.85,
    fingerprints: Mapping[object, object] | None = None,
    fp_fn: Callable[[object], object] | None = None,
    train_ids: Sequence[object] | None = None,
    eval_ids: Sequence[object] | None = None,
    n_bits: int | None = None,
) -> dict[str, object]:
    if _is_bool_like(max_tanimoto) or not isinstance(max_tanimoto, (int, float)):
        raise ValueError("max_tanimoto must be a finite float in (0, 1)")
    threshold = float(max_tanimoto)
    if not math.isfinite(threshold) or not 0.0 < threshold < 1.0:
        raise ValueError("max_tanimoto must be a finite float in (0, 1)")
    if n_bits is not None and (
        _is_bool_like(n_bits) or not isinstance(n_bits, numbers.Integral) or int(n_bits) < 1
    ):
        raise ValueError("n_bits must be a positive integer")
    train_seq = list(train_items)
    eval_seq = list(eval_items)
    if not train_seq or not eval_seq:
        raise ValueError("train_items and eval_items must both be non-empty")
    t_ids = (
        list(train_ids)
        if train_ids is not None
        else [f"train[{i}]" for i in range(len(train_seq))]
    )
    e_ids = (
        list(eval_ids)
        if eval_ids is not None
        else [f"eval[{i}]" for i in range(len(eval_seq))]
    )
    if len(t_ids) != len(train_seq) or len(e_ids) != len(eval_seq):
        raise ValueError("train_ids/eval_ids lengths must match train_items/eval_items")
    if train_ids is not None and eval_ids is not None:
        overlap = {str(x).strip() for x in t_ids} & {str(x).strip() for x in e_ids}
        if overlap:
            raise GuardError(
                "SPLIT_TANIMOTO_LEAKAGE",
                f"overlapping train_ids and eval_ids: {sorted(overlap)[:5]}",
            )

    def resolve_fp(
        item: object, width: int | None, kind: str | None
    ) -> tuple[int, int | None, str]:
        if fingerprints is not None:
            if item not in fingerprints:
                raise ValueError(f"missing precomputed fingerprint for {item!r}")
            raw = fingerprints[item]
        elif fp_fn is not None:
            raw = fp_fn(item)
        elif isinstance(item, str):
            if kind is not None and kind != "smiles":
                raise ValueError(
                    f"mixed fingerprint representations disallowed: {kind!r} vs 'smiles'"
                )
            if width is not None and width != 2048:
                raise ValueError(f"SMILES ECFP width is 2048, got n_bits={width}")
            mask = _smiles_to_bitmask(item)
            if mask == 0:
                raise GuardError(
                    "INVALID_FINGERPRINT",
                    f"all-zero fingerprint for SMILES {item!r} is disallowed",
                )
            return mask, 2048, "smiles"
        else:
            raw = item
        return _coerce_fingerprint(raw, width, kind)

    width: int | None = int(n_bits) if n_bits is not None else None
    kind: str | None = None
    train_masks: list[int] = []
    for item in train_seq:
        mask, width, kind = resolve_fp(item, width, kind)
        train_masks.append(mask)
    eval_masks: list[int] = []
    for item in eval_seq:
        mask, width, kind = resolve_fp(item, width, kind)
        eval_masks.append(mask)

    max_sim = 0.0
    offenders: list[tuple[float, object, object]] = []
    for e_idx, e_mask in enumerate(eval_masks):
        for t_idx, t_mask in enumerate(train_masks):
            union = (e_mask | t_mask).bit_count()
            sim = ((e_mask & t_mask).bit_count() / union) if union else 0.0
            max_sim = max(max_sim, sim)
            if sim > threshold:
                offenders.append((sim, e_ids[e_idx], t_ids[t_idx]))
    if offenders:
        offenders.sort(key=lambda item: (-item[0], str(item[1]), str(item[2])))
        top = ", ".join(f"{e}->{t} ({s:.3f})" for s, e, t in offenders[:5])
        raise GuardError(
            "SPLIT_TANIMOTO_LEAKAGE",
            f"max observed Tanimoto {max_sim:.4f} > {threshold:.4f}; top pairs: {top}",
        )
    return {
        "ok": True,
        "max_observed_tanimoto": max_sim,
        "n_train": len(train_masks),
        "n_eval": len(eval_masks),
        "threshold": threshold,
    }
