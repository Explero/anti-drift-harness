"""R2 pre-flight chemistry sanity gates (<80 lines, unified frozen val evaluator)."""
from __future__ import annotations

import importlib.util

from expkit.checks import (
    assert_beats_floor_baseline,
    assert_can_overfit,
    assert_domain_bounds_and_baseline_parity,
    run_y_scrambling_check,
)
from expkit.chem import check_split_tanimoto_leakage


def _featurize_ecfp(smiles_list):
    if importlib.util.find_spec("skfp") is not None:
        from skfp.fingerprints import ECFPFingerprint
        return ECFPFingerprint(fp_size=2048, radius=2).transform(list(smiles_list))
    from rdkit import Chem
    from rdkit.Chem import rdFingerprintGenerator
    gen = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=2048)
    return [list(gen.GetFingerprintAsNumPy(Chem.MolFromSmiles(s))) for s in smiles_list]


def _build_floor(task: str):
    if importlib.util.find_spec("lightgbm") is not None:
        from lightgbm import LGBMClassifier, LGBMRegressor
        return (LGBMClassifier if task == "clf" else LGBMRegressor)(random_state=0, verbose=-1)
    from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
    cls = HistGradientBoostingClassifier if task == "clf" else HistGradientBoostingRegressor
    return cls(random_state=0)


def _batch_n(b) -> int:
    if hasattr(b, "num_graphs"):
        return int(b.num_graphs)
    v = next(iter(b.values())) if isinstance(b, dict) and b else (b[0] if isinstance(b, tuple) and b else (b[0] if isinstance(b, list) and b and hasattr(b[0], "shape") and len(b[0].shape) > 0 else b))  # noqa: E501
    return int(v.shape[0]) if hasattr(v, "shape") and len(v.shape) > 0 else len(v)


def _cand_items(cand):
    if hasattr(cand, "predict") or callable(cand) or getattr(cand, "ndim", None) == 1:
        return [cand]
    seq = list(cand)
    nested = bool(seq) and (
        hasattr(seq[0], "predict") or callable(seq[0])
        or isinstance(seq[0], (list, tuple)) or getattr(seq[0], "ndim", 0) >= 1
    )
    return seq if nested else [cand]


def run_r2_sanity_gates(
    train_smiles, val_smiles, y_train, y_val, candidate_or_preds, score_fn, *,
    x_train=None, x_val=None, build_model, forward_and_loss, batch_32, model_config,
    overfit_threshold: float, min_overfit_n: int = 32, task: str = "reg", max_tanimoto: float = 0.85,  # noqa: E501
    higher_is_better: bool = True, scoring=None, n_permutations: int = 20, fp_fn=None,
    domain_values=None, contract=None, baseline_budget=None, min_budget=None,
):
    from sklearn.dummy import DummyClassifier, DummyRegressor
    if isinstance(min_overfit_n, bool) or not isinstance(min_overfit_n, int) or min_overfit_n < 32:
        raise ValueError("min_overfit_n must be an integer >= 32")
    if _batch_n(batch_32) < min_overfit_n:
        raise ValueError(f"OVERFIT_BATCH_TOO_SMALL: {_batch_n(batch_32)} < {min_overfit_n}")
    if x_train is None or x_val is None:
        x_train, x_val = _featurize_ecfp(train_smiles), _featurize_ecfp(val_smiles)
    split_rep = check_split_tanimoto_leakage(train_smiles, val_smiles, max_tanimoto=max_tanimoto, fp_fn=fp_fn)  # noqa: E501
    floor = _build_floor(task)
    dummy = (DummyClassifier if task == "clf" else DummyRegressor)(strategy="most_frequent" if task == "clf" else "mean")  # noqa: E501
    y_scram = run_y_scrambling_check(floor, x_train, y_train, dummy_estimator=dummy, scoring=scoring, n_permutations=n_permutations, higher_is_better=True)  # noqa: E501
    assert_can_overfit(build_model, forward_and_loss, batch_32, model_config, overfit_threshold)
    cand_s = [
        float(score_fn(y_val, m.predict(x_val) if hasattr(m, "predict") else (m(x_val) if callable(m) else m)))  # noqa: E501
        for m in _cand_items(candidate_or_preds)
    ]
    fl_s, dm_s = float(score_fn(y_val, floor.fit(x_train, y_train).predict(x_val))), float(score_fn(y_val, dummy.fit(x_train, y_train).predict(x_val)))  # noqa: E501
    fl_rep = assert_beats_floor_baseline(cand_s, [fl_s] * len(cand_s), [dm_s] * len(cand_s), higher_is_better=higher_is_better)  # noqa: E501
    if any(v is not None for v in (domain_values, contract, baseline_budget, min_budget)):
        assert_domain_bounds_and_baseline_parity(domain_values, contract=contract, baseline_budget=baseline_budget, min_budget=min_budget)  # noqa: E501
    return {"split": split_rep, "y_scrambling": y_scram, "floor": fl_rep, "cleanlab_ready": importlib.util.find_spec("cleanlab") is not None}  # noqa: E501
