"""R2 pre-flight chemistry sanity gates (<80 lines, same frozen val evaluator)."""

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


def _build_floor_estimator(task: str):
    if importlib.util.find_spec("lightgbm") is not None:
        from lightgbm import LGBMClassifier, LGBMRegressor

        cls = LGBMClassifier if task == "clf" else LGBMRegressor
        return cls(random_state=0, verbose=-1)
    from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor

    cls = HistGradientBoostingClassifier if task == "clf" else HistGradientBoostingRegressor
    return cls(random_state=0)


def run_r2_sanity_gates(
    train_smiles, val_smiles, y_train, y_val, candidate_val_scores, score_fn, *,
    x_train=None, x_val=None, build_model, forward_and_loss, batch_32, model_config,
    overfit_threshold: float, task: str = "reg", max_tanimoto: float = 0.85,
    higher_is_better: bool = True, scoring=None, n_permutations: int = 20,
    fp_fn=None, domain_values=None, contract=None, baseline_budget=None, min_budget=None,
):
    from sklearn.dummy import DummyClassifier, DummyRegressor

    if x_train is None or x_val is None:
        x_train, x_val = _featurize_ecfp(train_smiles), _featurize_ecfp(val_smiles)
    split_rep = check_split_tanimoto_leakage(
        train_smiles, val_smiles, max_tanimoto=max_tanimoto, fp_fn=fp_fn
    )
    floor = _build_floor_estimator(task)
    dummy_cls = DummyClassifier if task == "clf" else DummyRegressor
    dummy = dummy_cls(strategy="most_frequent" if task == "clf" else "mean")
    y_scram = run_y_scrambling_check(
        floor, x_train, y_train, dummy_estimator=dummy, scoring=scoring,
        n_permutations=n_permutations, higher_is_better=True,
    )
    assert_can_overfit(build_model, forward_and_loss, batch_32, model_config, overfit_threshold)
    floor_score = float(score_fn(y_val, floor.fit(x_train, y_train).predict(x_val)))
    dummy_score = float(score_fn(y_val, dummy.fit(x_train, y_train).predict(x_val)))
    cand_seq = [candidate_val_scores] if isinstance(candidate_val_scores, (int, float)) else list(
        candidate_val_scores
    )
    floor_rep = assert_beats_floor_baseline(
        cand_seq, [floor_score] * len(cand_seq), [dummy_score] * len(cand_seq),
        higher_is_better=higher_is_better,
    )
    if any(v is not None for v in (domain_values, contract, baseline_budget, min_budget)):
        assert_domain_bounds_and_baseline_parity(
            domain_values, contract=contract, baseline_budget=baseline_budget,
            min_budget=min_budget,
        )
    return {
        "split": split_rep, "y_scrambling": y_scram, "floor": floor_rep,
        "cleanlab_ready": importlib.util.find_spec("cleanlab") is not None,
    }
