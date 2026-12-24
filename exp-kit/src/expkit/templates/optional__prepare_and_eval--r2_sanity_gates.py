"""R2 pre-flight chemistry sanity gates (<80 lines, optional ML/chem deps)."""

from __future__ import annotations

import importlib.util

from expkit.checks import (
    assert_beats_floor_baseline,
    assert_can_overfit,
    run_y_scrambling_check,
)
from expkit.chem import check_split_tanimoto_leakage


def _build_floor_estimator(task: str):
    if importlib.util.find_spec("lightgbm") is not None:
        from lightgbm import LGBMClassifier, LGBMRegressor

        cls = LGBMClassifier if task == "clf" else LGBMRegressor
        return cls(random_state=0, verbose=-1)
    from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor

    cls = HistGradientBoostingClassifier if task == "clf" else HistGradientBoostingRegressor
    return cls(random_state=0)


def run_r2_sanity_gates(
    train_smiles,
    val_smiles,
    x_train,
    y_train,
    candidate_val_scores,
    *,
    build_model,
    forward_and_loss,
    batch_32,
    model_config,
    overfit_threshold: float,
    task: str = "reg",
    max_tanimoto: float = 0.85,
    higher_is_better: bool = True,
    n_permutations: int = 20,
    fp_fn=None,
):
    from sklearn.dummy import DummyClassifier, DummyRegressor
    from sklearn.model_selection import cross_val_score

    split_report = check_split_tanimoto_leakage(
        train_smiles, val_smiles, max_tanimoto=max_tanimoto, fp_fn=fp_fn
    )
    floor_model = _build_floor_estimator(task)
    dummy_cls = DummyClassifier if task == "clf" else DummyRegressor
    dummy_model = dummy_cls(strategy="most_frequent" if task == "clf" else "mean")
    y_scramble = run_y_scrambling_check(
        floor_model,
        x_train,
        y_train,
        dummy_estimator=dummy_model,
        n_permutations=n_permutations,
        higher_is_better=higher_is_better,
    )
    assert_can_overfit(build_model, forward_and_loss, batch_32, model_config, overfit_threshold)
    floor_scores = [float(v) for v in cross_val_score(floor_model, x_train, y_train, cv=3)]
    dummy_scores = [float(v) for v in cross_val_score(dummy_model, x_train, y_train, cv=3)]
    floor_report = assert_beats_floor_baseline(
        candidate_val_scores, floor_scores, dummy_scores, higher_is_better=higher_is_better
    )
    return {
        "split": split_report,
        "y_scrambling": y_scramble,
        "floor": floor_report,
        "cleanlab_ready": importlib.util.find_spec("cleanlab") is not None,
    }
