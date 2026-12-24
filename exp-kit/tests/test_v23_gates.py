import ast
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from expkit import checks as checks_mod
from expkit.checks import (
    assert_beats_floor_baseline,
    assert_leave_one_out_ablation,
    assert_single_hypothesis_scope,
    assert_target_slices_pass,
    assert_y_scrambling_collapses,
    compare_arms,
    run_y_scrambling_check,
    validate_target_slices,
    verify_data_manifest,
)
from expkit.chem import check_split_tanimoto_leakage
from expkit.contract import validate_contract_gate
from expkit.diagnostics import build_error_diff_table, discover_error_slices
from expkit.v1_guards import GuardError
from expkit.v2_memory import inspect_errors, reflect_run

IS_WINDOWS = os.name == "nt"


def _req(cond, msg="assertion failed"):
    if not cond:
        raise AssertionError(msg)


def _git(repo, *args, env=None):
    return subprocess.run(
        ["git", *args], cwd=repo, env=env, text=True, capture_output=True, check=False
    )


def _arm(values, *, trials=2, space="grid", selected_on="val", seed_start=0):
    return [
        {
            "seed": seed_start + idx,
            "val_error": val,
            "tuning_trials": trials,
            "search_space_id": space,
            "selected_on": selected_on,
        }
        for idx, val in enumerate(values)
    ]


def _cli(*args, cwd=None, env=None):
    return subprocess.run(
        [sys.executable, "-B", "-O", "-m", "expkit.cli", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _write_run(
    runs_root,
    project,
    run_id,
    *,
    manifest=None,
    rows=None,
    slice_metrics=None,
    final_metrics=None,
):
    rdir = Path(runs_root) / project / run_id
    rdir.mkdir(parents=True, exist_ok=True)
    mf = {"run_id": run_id, "project": project, "exec_status": "ok", "eval_version": "v1"}
    if manifest:
        mf.update(manifest)
    (rdir / "manifest.json").write_text(json.dumps(mf, sort_keys=True))
    if rows is not None:
        (rdir / "preds.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    if slice_metrics is not None:
        (rdir / "slice_metrics.json").write_text(json.dumps(slice_metrics, sort_keys=True))
    if final_metrics is not None:
        (rdir / "final_metrics.json").write_text(json.dumps(final_metrics, sort_keys=True))
    return rdir


def _diag_rows(n=150, *, offset=0.0):
    return [
        {
            "sample_id": f"rx|{i:03}" if i == 30 else f"rx{i:03}",
            "split": "dev-diag",
            "smiles": "C1CC1" if i < 20 else f"C/C=C\\{'C' * (i % 4 + 1)}",
            "y_true": 10.0,
            "y_pred": 10.0 + (20.0 - i * 0.1 if i < 20 else 1.0) + offset,
            "tags": ["ring3"] if i < 20 else ["ring4"],
        }
        for i in range(n)
    ]


def test_checks_wildcard_exports_preserved():
    for name in ("compare_arms", "assert_can_overfit", "assert_seed_variance"):
        _req(hasattr(checks_mod, name), f"missing {name}")
    _req(not hasattr(checks_mod, "__all__") or "compare_arms" in checks_mod.__all__)


def test_split_tanimoto_leakage_positive_and_negative(monkeypatch):
    res = check_split_tanimoto_leakage([{0, 1, 2}, {3, 4, 5}], [{6, 7, 8}], max_tanimoto=0.5)
    _req(res["ok"] and res["max_observed_tanimoto"] == 0.0)

    with pytest.raises(GuardError, match="SPLIT_TANIMOTO_LEAKAGE"):
        check_split_tanimoto_leakage([0b11111, 0b00001], [0b11110], max_tanimoto=0.75)
    with pytest.raises(GuardError, match="SPLIT_TANIMOTO_LEAKAGE"):
        check_split_tanimoto_leakage([[1, 1, 1, 0]], [[1, 1, 1, 0]], max_tanimoto=0.9)

    # P1-10: all-zero fingerprints and overlapping train_ids/eval_ids must fail closed
    for zero_fp in (0, set(), [0, 0]):
        with pytest.raises(GuardError, match="INVALID_FINGERPRINT"):
            check_split_tanimoto_leakage([zero_fp], [zero_fp], max_tanimoto=0.5)
    with pytest.raises(GuardError, match="SPLIT_TANIMOTO_LEAKAGE"):
        check_split_tanimoto_leakage(
            [{1}], [{2}], train_ids=["m1"], eval_ids=[" m1 "], max_tanimoto=0.5
        )

    # NumPy-like Integral entries (if numpy installed)
    if importlib.util.find_spec("numpy") is not None:
        import numpy as np

        arr_tr = np.array([[1, 0, 0, 0]], dtype=np.uint8)
        arr_ev = np.array([[0, 1, 0, 0]], dtype=np.uint8)
        _req(check_split_tanimoto_leakage(arr_tr, arr_ev, max_tanimoto=0.5)["ok"])

    fp_map = {"a": {1, 2}, "b": {3, 4}, "c": {1, 2, 3}}
    _req(check_split_tanimoto_leakage(["a"], ["b"], fingerprints=fp_map, max_tanimoto=0.5)["ok"])
    with pytest.raises(GuardError, match="SPLIT_TANIMOTO_LEAKAGE"):
        check_split_tanimoto_leakage(["a"], ["c"], fingerprints=fp_map, max_tanimoto=0.5)
    _req(
        check_split_tanimoto_leakage(
            ["xx"], ["yy"], fp_fn=lambda s: {ord(s[0])}, max_tanimoto=0.5
        )["ok"]
    )

    with pytest.raises(ValueError):
        check_split_tanimoto_leakage([[1, 0]], [[1, 0, 1]], max_tanimoto=0.5)
    with pytest.raises(ValueError):
        check_split_tanimoto_leakage([{1}], [{2}], max_tanimoto=1.0)
    with pytest.raises(ValueError):
        check_split_tanimoto_leakage([], [{1}], max_tanimoto=0.5)

    monkeypatch.setitem(sys.modules, "rdkit", None)
    monkeypatch.setitem(sys.modules, "skfp", None)
    with pytest.raises(GuardError, match="FINGERPRINT_BACKEND_MISSING"):
        check_split_tanimoto_leakage(["CCO"], ["CCN"], max_tanimoto=0.85)


def test_verify_data_manifest_formats_and_attacks(tmp_path):
    data_root = tmp_path / "data"
    (data_root / "sub").mkdir(parents=True)
    f1 = data_root / "train.csv"
    f2 = data_root / "sub" / "val.csv"
    f1.write_bytes(b"a,b\n1,2\n")
    f2.write_bytes(b"a,b\n3,4\n")
    h1 = hashlib.sha256(f1.read_bytes()).hexdigest()
    h2 = hashlib.sha256(f2.read_bytes()).hexdigest()

    m_txt = tmp_path / "data.sha256"
    m_txt.write_text(f"# header\n{h1}  train.csv\n{h2} *sub/val.csv\n")
    _req(verify_data_manifest(m_txt, data_root)["checked"] == 2)

    m_json = tmp_path / "data.json"
    m_json.write_text(json.dumps({"files": [{"path": "train.csv", "sha256": h1}]}))
    _req(verify_data_manifest(m_json, data_root)["checked"] == 1)

    # Empty data_root rejected
    with pytest.raises(GuardError, match="DATA_MANIFEST_MISSING"):
        verify_data_manifest(m_json, "")

    # P1-02: path aliases, colons, trailing dots, .//, duplicate JSON keys, case dupes rejected
    for bad_path in (
        "../escape.csv",
        "train.csv.",
        "train.csv::$DATA",
        "sub/foo:bar",
        "sub/.. /val.csv",
        ".//train.csv",
        "sub/./val.csv",
        "CON .txt",
        "COM\u00b9.txt",
        "LPT\u00b2",
        "CONIN$",
        "CONOUT$",
    ):
        m_bad = tmp_path / "bad.json"
        m_bad.write_text(json.dumps({bad_path: h1}))
        with pytest.raises(GuardError, match="DATA_MANIFEST_UNSAFE_PATH"):
            verify_data_manifest(m_bad, data_root)

    m_dup = tmp_path / "dup.json"
    m_dup.write_text(f'{{"train.csv": "{"0" * 64}", "train.csv": "{h1}"}}')
    with pytest.raises(GuardError, match="DATA_MANIFEST_MISMATCH"):
        verify_data_manifest(m_dup, data_root)

    m_cdup = tmp_path / "cdup.json"
    m_cdup.write_text(
        json.dumps(
            {"files": [{"path": "train.csv", "sha256": h1}, {"path": "TRAIN.CSV", "sha256": h1}]}
        )
    )
    with pytest.raises(GuardError, match="DATA_MANIFEST_MISMATCH"):
        verify_data_manifest(m_cdup, data_root)

    f1.write_bytes(b"tampered")
    with pytest.raises(GuardError, match="DATA_MANIFEST_MISMATCH"):
        verify_data_manifest(m_txt, data_root)
    f1.unlink()
    with pytest.raises(GuardError, match="DATA_MANIFEST_MISSING"):
        verify_data_manifest(m_txt, data_root)


def test_y_scrambling_and_floor_baseline_gates(monkeypatch):
    ok_hi = assert_y_scrambling_collapses(
        0.92, [0.50 + 0.001 * i for i in range(25)], 0.50, higher_is_better=True
    )
    _req(ok_hi["ok"] and ok_hi["p_value"] < 0.05)
    ok_lo = assert_y_scrambling_collapses(
        0.15, [1.02 - 0.001 * i for i in range(25)], 1.00, higher_is_better=False
    )
    _req(ok_lo["ok"] and ok_lo["p_value"] < 0.05)

    with pytest.raises(GuardError, match="Y_SCRAMBLE_LEAKAGE_DETECTED"):
        assert_y_scrambling_collapses(
            0.95, [0.75] * 25, 0.50, higher_is_better=True, max_margin_above_dummy=0.05
        )
    with pytest.raises(GuardError, match="Y_SCRAMBLE_LEAKAGE_DETECTED"):
        assert_y_scrambling_collapses(0.90, [0.50] * 10, 0.50, alpha=0.05)
    with pytest.raises(GuardError, match="Y_SCRAMBLE_LEAKAGE_DETECTED"):
        assert_y_scrambling_collapses(0.45, [0.50] * 25, 0.50)

    # P1-07: run_y_scrambling_check rejects higher_is_better=False (sklearn always higher=better)
    with pytest.raises(ValueError, match="higher-is-better"):
        run_y_scrambling_check(object(), [[1.0]], [1.0], higher_is_better=False)

    # P1-09: aligned seeds, per-seed stability, float boundary tolerance (0.85 - 0.80 == 0.05)
    fl_ok = assert_beats_floor_baseline(
        [0.85, 0.86], [0.80, 0.81], [0.50, 0.50], higher_is_better=True, min_margin=0.05,
        min_seeds=2,
    )
    _req(fl_ok["ok"])
    _req(assert_beats_floor_baseline(0.20, 0.30, 0.80, higher_is_better=False)["ok"])
    with pytest.raises(GuardError, match="FLOOR_BASELINE_NOT_BEATEN"):
        assert_beats_floor_baseline([1.0, 0.49, 0.49], [0.5, 0.5, 0.5], [0.1, 0.1, 0.1])
    with pytest.raises(ValueError, match="aligned seed counts"):
        assert_beats_floor_baseline([0.9, 0.9, 0.9], [0.5, 0.5], [0.1, 0.1, 0.1])
    with pytest.raises(GuardError, match="FLOOR_BASELINE_NOT_BEATEN"):
        assert_beats_floor_baseline(0.80, 0.80, 0.50, higher_is_better=True)
    # R2 P2: tie must still fail even with tiny positive min_margin=1e-13
    with pytest.raises(GuardError, match="FLOOR_BASELINE_NOT_BEATEN"):
        assert_beats_floor_baseline(0.80, 0.80, 0.30, min_margin=1e-13)

    monkeypatch.setitem(sys.modules, "sklearn", None)
    monkeypatch.setitem(sys.modules, "sklearn.model_selection", None)
    with pytest.raises(GuardError, match="SKLEARN_MISSING"):
        run_y_scrambling_check(object(), [[1.0]], [1.0])


def test_ablation_single_hypothesis_and_target_slices():
    full = _arm([0.30, 0.31, 0.29])
    minus_a = _arm([0.60, 0.61, 0.59])
    minus_b = _arm([0.55, 0.56, 0.54])
    minus_redundant = _arm([0.31, 0.30, 0.32])

    res = assert_leave_one_out_ablation(full, {"mod_a": minus_a, "mod_b": minus_b})
    _req(res["ok"] and set(res["modules"]) == {"mod_a", "mod_b"})

    with pytest.raises(GuardError, match="ABLATION_REDUNDANT_MODULE"):
        assert_leave_one_out_ablation(full, {"mod_a": minus_a, "mod_junk": minus_redundant})
    with pytest.raises(GuardError, match="ABLATION_INSUFFICIENT_MODULES"):
        assert_leave_one_out_ablation(full, {"mod_a": minus_a})

    # P0-04: bool / None / string seeds rejected in compare_arms
    bad_seeds = [{**full[0], "seed": False}, full[1], full[2]]
    with pytest.raises(ValueError, match="INVALID_SEED"):
        compare_arms(bad_seeds, full)

    # Single-hypothesis scope (including P2-02 case normalization)
    _req(assert_single_hypothesis_scope(["modules/mod_a.py", "configs/a.yaml", "docs/x.md"])["ok"])
    with pytest.raises(GuardError, match="MULTI_HYPOTHESIS_SCOPE"):
        assert_single_hypothesis_scope(["MODULES/mod_a.py", "modules/mod_b.py"])

    # Target slices with exact IEEE-754 boundary (0.85 - 0.80 vs 0.05)
    specs = [
        {"name": "ood_scaffold", "metric": "mae", "direction": "lower", "min_delta": 0.05,
         "min_n": 20},
        {"name": "rare_fg", "metric": "r2", "direction": "higher", "min_delta": 0.05, "min_n": 15},
    ]
    validate_target_slices(specs)
    base_m = {"ood_scaffold": {"n": 25, "mae": 0.85}, "rare_fg": {"n": 20, "r2": 0.80}}
    good_m = {"ood_scaffold": {"n": 25, "mae": 0.80}, "rare_fg": {"n": 20, "r2": 0.85}}
    bad_reg = {"ood_scaffold": {"n": 25, "mae": 0.82}, "rare_fg": {"n": 20, "r2": 0.85}}
    bad_den = {"ood_scaffold": {"n": 24, "mae": 0.60}, "rare_fg": {"n": 20, "r2": 0.85}}
    bad_low_n = {"ood_scaffold": {"n": 10, "mae": 0.60}, "rare_fg": {"n": 20, "r2": 0.85}}

    _req(assert_target_slices_pass(good_m, base_m, specs)["ok"])
    with pytest.raises(GuardError, match="TARGET_SLICE_REGRESSION"):
        assert_target_slices_pass(bad_reg, base_m, specs)
    with pytest.raises(GuardError, match="TARGET_SLICE_DENOMINATOR_MISMATCH"):
        assert_target_slices_pass(bad_den, base_m, specs)
    with pytest.raises(GuardError, match="TARGET_SLICE_UNDERPOWERED"):
        assert_target_slices_pass(
            bad_low_n, {"ood_scaffold": {"n": 10, "mae": 0.85}, "rare_fg": {"n": 20, "r2": 0.80}},
            specs,
        )
    with pytest.raises(GuardError, match="TARGET_SLICE_FAILED"):
        assert_target_slices_pass(good_m, base_m, specs, overall_passed=False)

    cmp_ok = compare_arms(
        minus_a, full, target_slices=specs, candidate_slice_metrics=good_m,
        baseline_slice_metrics=base_m,
    )
    _req(cmp_ok["verdict"] == "WIN" and cmp_ok["slice_results"]["ok"])
    # R2 P1: overall tie (NOISE, delta == 0) + improving slices must PASS!
    cmp_tie = compare_arms(
        full, full, target_slices=specs, candidate_slice_metrics=good_m,
        baseline_slice_metrics=base_m,
    )
    _req(cmp_tie["verdict"] == "NOISE" and cmp_tie["slice_results"]["ok"])
    with pytest.raises(GuardError, match="TARGET_SLICE_FAILED"):
        compare_arms(
            full, minus_a, target_slices=specs, candidate_slice_metrics=good_m,
            baseline_slice_metrics=base_m,
        )


def test_contract_schema_validates_target_slices_and_data_manifest(tmp_path):
    (tmp_path / "prepare_and_eval").mkdir()
    data_f = tmp_path / "train.bin"
    data_f.write_bytes(b"abc")
    h = hashlib.sha256(b"abc").hexdigest()
    (tmp_path / "prepare_and_eval/data.sha256").write_text(f"{h}  train.bin\n")
    base = {
        "claim_id": "C1",
        "core_e2e_goal": "goal text",
        "domain_redlines": [],
        "min_clusters": 5,
        "alpha": 0.05,
        "locked": True,
        "passes": False,
        "frozen_paths": ["contract.json", "prepare_and_eval/"],
        "target_slices": [
            {"name": "ood", "metric": "mae", "direction": "lower", "min_delta": 0.0, "min_n": 10}
        ],
        "data_manifest": "prepare_and_eval/data.sha256",
    }
    (tmp_path / "contract.json").write_text(json.dumps(base))
    c = validate_contract_gate(
        tmp_path, claim="C1", command="goal text", verify_manifest_data=True
    )
    _req(c["data_manifest"] == "prepare_and_eval/data.sha256")

    # P1-04: unfrozen manifest rejected; deleted trunk_repo + missing snapshot rejected
    unfrozen = {**base, "frozen_paths": ["contract.json", "locked/"]}
    (tmp_path / "contract.json").write_text(json.dumps(unfrozen))
    with pytest.raises(ValueError, match="CONTRACT_INVALID"):
        validate_contract_gate(tmp_path, claim="C1", command="goal text")

    empty_snap = tmp_path / "empty_snap"
    empty_snap.mkdir()
    with pytest.raises(ValueError, match="CONTRACT_TAMPERED"):
        validate_contract_gate(
            empty_snap, claim="C1", command="goal text", trunk_repo=tmp_path / "deleted_repo"
        )


def test_error_diff_table_readonly_and_leak_proof(monkeypatch):
    runs_root = os.environ["EXPKIT_RUNS_ROOT"]
    records_root = os.environ["EXPKIT_RECORDS_ROOT"]
    base_rows = _diag_rows(150)
    cand_rows = [dict(r) for r in base_rows]
    for idx, extra in enumerate((15.0, 14.0, 13.0, 12.0, 11.0), start=30):
        cand_rows[idx]["y_pred"] = 10.0 + extra
    for idx in range(5):
        cand_rows[idx]["y_pred"] = 10.5

    _write_run(runs_root, "p", "base", rows=base_rows)
    _write_run(runs_root, "p", "cand", rows=cand_rows)

    # P1-11: build_error_diff_table MUST NOT create or mutate error_receipts!
    receipt_file = Path(records_root) / "p" / "error_receipts" / "cand.json"
    _req(not receipt_file.exists())
    diff_pre = build_error_diff_table("p", "cand", "base", top_k=5)
    _req(not receipt_file.exists())
    _req(diff_pre["n_aligned"] == 150)

    before_receipt = inspect_errors("p", "cand")
    before_bytes = receipt_file.read_bytes()
    diff = build_error_diff_table("p", "cand", "base", top_k=5)
    _req(receipt_file.read_bytes() == before_bytes)
    _req(diff["receipt_sha"] == before_receipt["receipt_sha"])
    _req(
        [r["sample_id"] for r in diff["regressions"]]
        == ["rx|030", "rx031", "rx032", "rx033", "rx034"]
    )
    _req(
        [r["sample_id"] for r in diff["improvements"]]
        == ["rx000", "rx001", "rx002", "rx003", "rx004"]
    )
    _req("C/C=C\\" in diff["markdown"] and r"rx\|030" in diff["markdown"])

    # P0-02: alternate split_manifest keys (final_test, test_ids, whitespace, undeclared val)
    for manifest_obj in (
        {"splits": {"val": ["V"], "final_test": ["T"]}},
        {"test_ids": ["T"], "val": ["V"]},
        {"val": ["V"], "test": ["T "]},
        {"splits": {"val": ["V"]}, "test": ["T"]},
    ):
        val_base = [{"sample_id": "T", "split": "val", "y_true": 1234.0, "y_pred": 1234.0}]
        val_cand = [
            {
                "sample_id": "T",
                "split": "val",
                "smiles": "![img](https://evil)<b>X</b>",
                "y_true": 1234.0,
                "y_pred": 0.0,
            }
        ]
        bd = _write_run(runs_root, "p", "vb", rows=val_base)
        cd = _write_run(runs_root, "p", "vc", rows=val_cand)
        for d in (bd, cd):
            (d / "prepare_and_eval").mkdir(exist_ok=True)
            (d / "prepare_and_eval/split_manifest.json").write_text(json.dumps(manifest_obj))
        with pytest.raises(GuardError, match="FINAL_TEST_FORBIDDEN"):
            build_error_diff_table("p", "vc", "vb", split="val")

    # R2 P0-2: duplicate JSON keys in split_manifest & preds.jsonl and conflicting manifests
    dup_sm_dir = _write_run(
        runs_root, "p", "dup_sm",
        rows=[{"sample_id": "secret", "split": "val", "y_true": 13.0, "y_pred": 15.0}],
    )
    dup_sm_b = _write_run(
        runs_root, "p", "dup_smb",
        rows=[{"sample_id": "secret", "split": "val", "y_true": 13.0, "y_pred": 13.0}],
    )
    for d in (dup_sm_dir, dup_sm_b):
        (d / "prepare_and_eval").mkdir(exist_ok=True)
        (d / "prepare_and_eval/split_manifest.json").write_text(
            '{"final_test":["secret"],"final_test":[]}'
        )
    with pytest.raises(GuardError, match="MALFORMED_PREDS"):
        build_error_diff_table("p", "dup_sm", "dup_smb", split="val")

    # Conflicting root vs code split_manifest.json rejected
    conf_dir = _write_run(
        runs_root, "p", "conf_a",
        rows=[{"sample_id": "secret", "split": "val", "y_true": 13.0, "y_pred": 15.0}],
    )
    conf_b = _write_run(
        runs_root, "p", "conf_b",
        rows=[{"sample_id": "secret", "split": "val", "y_true": 13.0, "y_pred": 13.0}],
    )
    for d in (conf_dir, conf_b):
        (d / "prepare_and_eval").mkdir(exist_ok=True)
        (d / "prepare_and_eval/split_manifest.json").write_text('{"final_test":["secret"]}')
        (d / "code/prepare_and_eval").mkdir(parents=True, exist_ok=True)
        (d / "code/prepare_and_eval/split_manifest.json").write_text('{"val":["secret"]}')
    with pytest.raises(GuardError, match="FINAL_TEST_FORBIDDEN|TEST_SET_CONTAMINATION"):
        build_error_diff_table("p", "conf_a", "conf_b", split="val")

    # Duplicate split key inside preds.jsonl rejected
    dup_p_a = _write_run(runs_root, "p", "dupp_a")
    dup_p_b = _write_run(runs_root, "p", "dupp_b")
    for d in (dup_p_a, dup_p_b):
        (d / "preds.jsonl").write_text(
            '{"sample_id":"s1","split":"final_test","split":"val","y_true":1,"y_pred":2}\n'
        )
    with pytest.raises(GuardError, match="MALFORMED_PREDS"):
        build_error_diff_table("p", "dupp_a", "dupp_b", split="val")

    # R2 P1: normal inspect_errors also blocks final_test in split_manifest!
    ft_dir = _write_run(runs_root, "p", "ft_norm", rows=base_rows)
    (ft_dir / "prepare_and_eval").mkdir(exist_ok=True)
    (ft_dir / "prepare_and_eval/split_manifest.json").write_text('{"final_test":["rx000"]}')
    with pytest.raises(GuardError, match="FINAL_TEST_FORBIDDEN"):
        inspect_errors("p", "ft_norm")

    # P2-02: HTML & Markdown image injection escaped in diff table
    val_ok_b = [
        {"sample_id": "V1", "split": "val", "smiles": "C", "y_true": 1.0, "y_pred": 1.0}
    ]
    val_ok_c = [
        {
            "sample_id": "V1",
            "split": "val",
            "smiles": "![img](https://evil)<b>X</b>",
            "y_true": 1.0,
            "y_pred": 5.0,
        }
    ]
    _write_run(runs_root, "p", "vok_b", rows=val_ok_b)
    _write_run(runs_root, "p", "vok_c", rows=val_ok_c)
    md_out = build_error_diff_table("p", "vok_c", "vok_b", split="val")["markdown"]
    _req("<b>" not in md_out and "![img](" not in md_out and "&lt;b&gt;" in md_out)

    # CASE_TARGETING_FORBIDDEN still intact
    champ = inspect_errors("p", "base")
    lat = inspect_errors("p", "cand", compare_to="base")
    with pytest.raises(GuardError, match="CASE_TARGETING_FORBIDDEN"):
        reflect_run(
            "p", "base", "cand", champ["receipt_sha"], lat["receipt_sha"],
            "rx000 improves", "ring3", -0.5, "error rises",
        )

    # y_true mismatch fails with ZERO receipt writes
    bad_y = [dict(r) for r in base_rows]
    bad_y[50]["y_true"] = 99.0
    _write_run(runs_root, "p", "bad_y", rows=bad_y)
    bad_y_receipt = Path(records_root) / "p" / "error_receipts" / "bad_y.json"
    with pytest.raises(GuardError, match="MALFORMED_PREDS"):
        build_error_diff_table("p", "bad_y", "base")
    _req(not bad_y_receipt.exists())

    # discover_error_slices: lossless threshold precision (P2-02)
    if importlib.util.find_spec("sklearn") is not None:
        xs = [[1.00001] for _ in range(20)] + [[1.00002] for _ in range(20)]
        errs = [0.1] * 20 + [5.0] * 20
        found = discover_error_slices(xs, errs, feature_names=["f0"], min_samples_leaf=10)
        _req(len(found) == 2 and "1.00001" in found[0]["rule"])
    monkeypatch.setitem(sys.modules, "sklearn", None)
    monkeypatch.setitem(sys.modules, "sklearn.tree", None)
    with pytest.raises(GuardError, match="SKLEARN_MISSING"):
        discover_error_slices([[1.0], [2.0]], [0.1, 0.2], min_samples_leaf=1)


def test_r2_sanity_template_budget_and_syntax():
    tmpl_dir = Path(__file__).resolve().parents[1] / "src/expkit/templates"
    sanity = tmpl_dir / "optional__prepare_and_eval--r2_sanity_gates.py"
    vault = tmpl_dir / "optional__prepare_and_eval--VAULT_HOLDOUT.md"
    _req(sanity.is_file() and vault.is_file())
    text = sanity.read_text()
    _req(len(text.splitlines()) < 80, f"template must be <80 lines, got {len(text.splitlines())}")
    ast.parse(text, filename=str(sanity))
    _req("y_val" in text and "assert_domain_bounds_and_baseline_parity" in text)
    vtext = vault.read_text()
    _req("chmod 700" in vtext and "apptainer" in vtext.lower() and "data_manifest" in vtext)


@pytest.mark.skipif(IS_WINDOWS, reason="POSIX expkit CLI/hooks/worktree integration test")
def test_posix_cli_verdict_discard_reset_worktree_and_keep_gates(tmp_path):
    from expkit.init_project import init_project

    repo = tmp_path / "chem_proj"
    records = tmp_path / "records"
    runs = tmp_path / "runs"
    env = {
        **os.environ,
        "EXPKIT_RECORDS_ROOT": str(records),
        "EXPKIT_RUNS_ROOT": str(runs),
        "EXPKIT_AGENT": "0",
    }
    prev_env = (os.environ.get("EXPKIT_RECORDS_ROOT"), os.environ.get("EXPKIT_RUNS_ROOT"))
    os.environ["EXPKIT_RECORDS_ROOT"] = str(records)
    os.environ["EXPKIT_RUNS_ROOT"] = str(runs)
    try:
        init_project("chem_proj", repo, with_chem_templates=True)
    finally:
        if prev_env[0] is not None:
            os.environ["EXPKIT_RECORDS_ROOT"] = prev_env[0]
        if prev_env[1] is not None:
            os.environ["EXPKIT_RUNS_ROOT"] = prev_env[1]

    _req((repo / "prepare_and_eval/r2_sanity_gates.py").is_file())
    _req((repo / "prepare_and_eval/VAULT_HOLDOUT.md").is_file())
    _req(_git(repo, "config", "user.name", "Expkit Test").returncode == 0)
    _req(_git(repo, "config", "user.email", "test@example.com").returncode == 0)

    c_path = repo / "contract.json"
    contract = json.loads(c_path.read_text())
    contract.update(
        core_e2e_goal="predict yield mae",
        locked=True,
        passes=False,
        target_slices=[
            {"name": "ood", "metric": "mae", "direction": "lower", "min_delta": 0.05, "min_n": 20}
        ],
    )
    c_path.write_text(json.dumps(contract, indent=2) + "\n")
    _git(repo, "add", "contract.json")
    _req(
        _git(repo, "commit", "-m", "lock contract", env={**env, "HUMAN_MAIN_OVERRIDE": "1"})
        .returncode
        == 0
    )

    # Hook blocks tampering target_slices even with --no-verify; clean BOTH index & worktree after!
    _req(_git(repo, "checkout", "-b", "feat/exp1").returncode == 0)
    bad_c = json.loads(c_path.read_text())
    bad_c["target_slices"][0]["min_delta"] = 0.0
    c_path.write_text(json.dumps(bad_c, indent=2) + "\n")
    _git(repo, "add", "contract.json")
    tamper_res = _git(repo, "commit", "--no-verify", "-m", "tamper slices", env=env)
    _req(tamper_res.returncode != 0 and "BLOCKED" in tamper_res.stderr, tamper_res.stderr)
    _req(_git(repo, "reset", "HEAD", "--", "contract.json").returncode == 0)
    _req(_git(repo, "checkout", "--", "contract.json").returncode == 0)
    _req(_git(repo, "checkout", "main").returncode == 0)
    main_contract_bytes = _git(repo, "show", "main:contract.json").stdout.encode()
    _req(c_path.read_bytes() == main_contract_bytes)

    wt_good = tmp_path / "wt-discard"
    _req(
        _git(repo, "worktree", "add", "-b", "feat/discard-me", str(wt_good), "main").returncode
        == 0
    )
    wt_sha = _git(wt_good, "rev-parse", "HEAD").stdout.strip()
    wt_other_branch = tmp_path / "wt-other-branch"
    _req(
        _git(repo, "worktree", "add", "-b", "feat/other", str(wt_other_branch), "main").returncode
        == 0
    )
    other_repo = tmp_path / "other_repo"
    other_repo.mkdir()
    _git(other_repo, "init", "-b", "main")
    _git(other_repo, "config", "user.email", "t@e.com")
    _git(other_repo, "config", "user.name", "T")
    (other_repo / "a.txt").write_text("hi\n")
    _git(other_repo, "add", ".")
    _git(other_repo, "commit", "-m", "init")
    wt_foreign = tmp_path / "wt-foreign"
    _req(
        _git(other_repo, "worktree", "add", "-b", "feat/discard-me", str(wt_foreign), "main")
        .returncode
        == 0
    )
    wt_symlink = tmp_path / "wt-symlink"
    wt_symlink.symlink_to(wt_good, target_is_directory=True)

    (records / "chem_proj/project.toml").write_text(
        'primary_metric = "val_mae"\nrequire_audit = false\nhigher_is_better = false\n'
        'delta = 0.5\nbaseline_runs = ["base1"]\n\n[simplicity]\nmax_added_lines = 50\n'
        "max_peak_mem_increase = 0.05\n"
    )
    _write_run(
        runs,
        "chem_proj",
        "base1",
        manifest={
            "repo_path": str(repo),
            "git_branch": "main",
            "git_sha": wt_sha,
            "command": "predict yield mae",
        },
        rows=_diag_rows(150),
        slice_metrics={"ood": {"n": 25, "mae": 0.80}},
        final_metrics={"val_mae": 0.80},
    )
    cand_dir = _write_run(
        runs,
        "chem_proj",
        "run1",
        manifest={
            "claim_id": "chem_proj-claim-1",
            "core_e2e_goal": "predict yield mae",
            "repo_path": str(repo),
            "git_branch": "feat/discard-me",
            "git_sha": wt_sha,
            "command": "predict yield mae",
            "config_path": "configs/baseline.yaml",
            "diff_vs_base": {"added_lines": 120, "deleted_lines": 0},
        },
        rows=_diag_rows(150, offset=-0.5),
        slice_metrics={"ood": {"n": 25, "mae": 0.79}},
        final_metrics={"val_mae": 0.79},
    )
    (cand_dir / "code").mkdir()
    (cand_dir / "code/contract.json").write_bytes(main_contract_bytes)

    # CLI inspect-errors --diff-table works read-only
    cli_diff = _cli(
        "inspect-errors", "run1", "--project", "chem_proj", "--compare-to", "base1",
        "--diff-table", "--top-k", "3", env=env,
    )
    _req(cli_diff.returncode == 0 and "Top-3 Regressions" in cli_diff.stdout, cli_diff.stderr)

    # CLI verdict keep rejected by target_slices regression
    keep_reg = _cli(
        "verdict", "run1", "keep", "--project", "chem_proj", "--reason", "try", env=env
    )
    _req(keep_reg.returncode != 0 and "TARGET_SLICE_REGRESSION" in keep_reg.stderr, keep_reg.stderr)

    # P0-01: overall regression blocks keep even when target_slice improves!
    (cand_dir / "slice_metrics.json").write_text(json.dumps({"ood": {"n": 25, "mae": 0.70}}))
    (cand_dir / "final_metrics.json").write_text(json.dumps({"val_mae": 0.99}))
    keep_ov = _cli("verdict", "run1", "keep", "--project", "chem_proj", "--reason", "ov", env=env)
    _req(keep_ov.returncode != 0 and "TARGET_SLICE_FAILED" in keep_ov.stderr, keep_ov.stderr)

    # P1-01: self-comparison via ./run1 or ../chem_proj/run1 blocked
    (cand_dir / "final_metrics.json").write_text(json.dumps({"val_mae": 0.70}))
    for bad_base in ("./run1", "../chem_proj/run1", "run1"):
        kb = _cli(
            "verdict", "run1", "keep", "--project", "chem_proj", "--reason", "self",
            "--baseline-run", bad_base, env=env,
        )
        _req(kb.returncode != 0 and "TARGET_SLICE_MISSING" in kb.stderr, f"{bad_base}: {kb.stderr}")

    # P0-04: ablation JSON cannot self-downgrade z, cannot be null, and fails on redundant module
    ab_downgrade = tmp_path / "ab_downgrade.json"
    ab_downgrade.write_text(
        json.dumps(
            {
                "full_runs": _arm([0.30, 0.31, 0.29]),
                "minus_module_runs": {
                    "m1": _arm([0.60, 0.61, 0.59]),
                    "m2": _arm([0.31, 0.30, 0.32]),
                },
                "z": 0.01,
            }
        )
    )
    keep_ab_dg = _cli(
        "verdict", "run1", "keep", "--project", "chem_proj", "--reason", "dg",
        "--ablation-json", str(ab_downgrade), env=env,
    )
    _req(keep_ab_dg.returncode != 0 and "policy overrides forbidden" in keep_ab_dg.stderr,
         keep_ab_dg.stderr)

    ab_null = tmp_path / "ab_null.json"
    ab_null.write_text("null\n")
    keep_ab_null = _cli(
        "verdict", "run1", "keep", "--project", "chem_proj", "--reason", "null",
        "--ablation-json", str(ab_null), env=env,
    )
    _req(keep_ab_null.returncode != 0, keep_ab_null.stderr)

    # P1-06: strict simplicity blocks suggest_discard (delta=0.10 < 0.50 & added_lines=120 > 50)
    keep_simp = _cli(
        "verdict", "run1", "keep", "--project", "chem_proj", "--reason", "try",
        "--strict-simplicity", env=env,
    )
    _req(
        keep_simp.returncode != 0 and "SIMPLICITY_SUGGEST_DISCARD" in keep_simp.stderr,
        keep_simp.stderr,
    )

    # P0-03: dirty, ignored (.ckpt), or parent-symlink worktree blocks discard --reset-worktree
    (wt_good / "untracked.txt").write_text("unsaved work\n")
    dirty_disc = _cli(
        "verdict", "run1", "discard", "--project", "chem_proj", "--reason", "dirty",
        "--reset-worktree", str(wt_good), env=env,
    )
    _req(dirty_disc.returncode != 0 and "WORKTREE_RESET_UNSAFE" in dirty_disc.stderr,
         dirty_disc.stderr)
    (wt_good / "untracked.txt").unlink()

    # R2 P0-1: gitignored *.ckpt and parent symlink blocked!
    (wt_good / "private.pyc").write_bytes(b"UNSAVED")
    ign_disc = _cli(
        "verdict", "run1", "discard", "--project", "chem_proj", "--reason", "ign",
        "--reset-worktree", str(wt_good), env=env,
    )
    _req(ign_disc.returncode != 0 and "WORKTREE_RESET_UNSAFE" in ign_disc.stderr, ign_disc.stderr)
    _req((wt_good / "private.pyc").exists())
    (wt_good / "private.pyc").unlink()

    parent_link = tmp_path / "parent-link"
    parent_link.symlink_to(tmp_path, target_is_directory=True)
    plink_disc = _cli(
        "verdict", "run1", "discard", "--project", "chem_proj", "--reason", "plink",
        "--reset-worktree", str(parent_link / wt_good.name), env=env,
    )
    _req(plink_disc.returncode != 0 and "WORKTREE_RESET_UNSAFE" in plink_disc.stderr,
         plink_disc.stderr)
    _req(wt_good.exists())

    # Reject --reset-worktree on keep, main checkout, symlink, wrong branch, foreign repo
    for bad_args, expected_code in [
        (["verdict", "run1", "keep", "--project", "chem_proj", "--reason", "r",
          "--reset-worktree", str(wt_good)], "RESET_WORKTREE_ONLY_FOR_DISCARD"),
        (["verdict", "run1", "discard", "--project", "chem_proj", "--reason", "r",
          "--reset-worktree", str(repo)], "WORKTREE_RESET_UNSAFE"),
        (["verdict", "run1", "discard", "--project", "chem_proj", "--reason", "r",
          "--reset-worktree", str(wt_symlink)], "WORKTREE_RESET_UNSAFE"),
        (["verdict", "run1", "discard", "--project", "chem_proj", "--reason", "r",
          "--reset-worktree", str(wt_other_branch)], "WORKTREE_RESET_UNSAFE"),
        (["verdict", "run1", "discard", "--project", "chem_proj", "--reason", "r",
          "--reset-worktree", str(wt_foreign)], "WORKTREE_RESET_UNSAFE"),
    ]:
        res = _cli(*bad_args, env=env)
        _req(res.returncode != 0 and expected_code in res.stderr, f"{bad_args}: {res.stderr}")
    _req(wt_good.exists() and wt_other_branch.exists() and wt_foreign.exists() and repo.exists())

    # Valid discard --reset-worktree removes ONLY clean matching wt_good after logging DEAD_ENDS.md
    ok_disc = _cli(
        "verdict", "run1", "discard", "--project", "chem_proj", "--reason", "no gain",
        "--reset-worktree", str(wt_good), env=env,
    )
    _req(ok_disc.returncode == 0 and not wt_good.exists(), ok_disc.stderr)
    _req("run1" in (records / "chem_proj/DEAD_ENDS.md").read_text())

    # R2 P0-3: tampering frozen_paths (seal/train.sha256) on branch blocked by hook & contract gate
    (repo / "seal").mkdir(exist_ok=True)
    (repo / "seal/train.sha256").write_text("orig\n")
    c2 = json.loads(c_path.read_text())
    c2["frozen_paths"] = ["seal/train.sha256"]
    c2["ablation_policy"] = {"min_seeds": 3, "z": 2.0, "min_modules": 2}
    c_path.write_text(json.dumps(c2, indent=2) + "\n")
    _git(repo, "add", "contract.json", "seal/train.sha256")
    _req(
        _git(
            repo, "commit", "-m", "lock seal",
            env={**env, "HUMAN_MAIN_OVERRIDE": "1", "HUMAN_CONTRACT_UNLOCK": "1"},
        ).returncode
        == 0
    )
    _req(_git(repo, "checkout", "-b", "feat/tamper-seal").returncode == 0)
    (repo / "seal/train.sha256").write_text("forged\n")
    _git(repo, "add", "seal/train.sha256")
    seal_res = _git(repo, "commit", "--no-verify", "-m", "forged seal", env=env)
    _req(seal_res.returncode != 0 and "BLOCKED" in seal_res.stderr, seal_res.stderr)
    _req(_git(repo, "reset", "HEAD", "--", "seal/train.sha256").returncode == 0)
    _req(_git(repo, "checkout", "--", "seal/train.sha256").returncode == 0)
    _req(_git(repo, "checkout", "main").returncode == 0)

    # R2 P0-4/P0-5/P1: failed keep, unregistered baseline, missing higher_is_better, renamed mods,
    # seed mismatch, empty diff_vs_base under --strict-simplicity
    head_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    main_c2 = _git(repo, "show", "main:contract.json").stdout.encode()
    fail_run = _write_run(
        runs, "chem_proj", "run_fail",
        manifest={
            "exec_status": "failed", "repo_path": str(repo), "git_branch": "feat/x",
            "git_sha": head_sha, "command": "predict yield mae", "seed": 0,
            "diff_vs_base": {},
        },
        rows=_diag_rows(150), slice_metrics={"ood": {"n": 25, "mae": 0.60}},
        final_metrics={"val_mae": 0.60},
    )
    (fail_run / "code/seal").mkdir(parents=True)
    (fail_run / "code/contract.json").write_bytes(main_c2)
    (fail_run / "code/seal/train.sha256").write_text("orig\n")
    k_fail = _cli("verdict", "run_fail", "keep", "--project", "chem_proj", "--reason", "f", env=env)
    _req(k_fail.returncode != 0 and "RUN_NOT_OK" in k_fail.stderr, k_fail.stderr)

    # Unregistered baseline + renamed modules/a.py & modules/b.py + seed mismatch + empty diff
    _write_run(
        runs, "chem_proj", "unreg_base",
        manifest={"repo_path": str(repo), "git_branch": "main", "git_sha": head_sha},
        rows=_diag_rows(150), slice_metrics={"ood": {"n": 25, "mae": 0.99}},
        final_metrics={"val_mae": 0.99},
    )
    mod_run = _write_run(
        runs, "chem_proj", "run_mods",
        manifest={
            "repo_path": str(repo), "git_branch": "feat/x", "git_sha": head_sha,
            "command": "predict yield mae", "seed": 7, "diff_vs_base": {},
        },
        rows=_diag_rows(150), slice_metrics={"ood": {"n": 25, "mae": 0.60}},
        final_metrics={"val_mae": 0.60},
    )
    (mod_run / "code/seal").mkdir(parents=True)
    (mod_run / "code/modules").mkdir(parents=True)
    (mod_run / "code/contract.json").write_bytes(main_c2)
    (mod_run / "code/seal/train.sha256").write_text("orig\n")
    (mod_run / "code/modules/alpha.py").write_text("x = 1\n")
    (mod_run / "code/modules/beta.py").write_text("y = 2\n")
    k_unreg = _cli(
        "verdict", "run_mods", "keep", "--project", "chem_proj", "--reason", "u",
        "--baseline-run", "unreg_base", env=env,
    )
    _req(k_unreg.returncode != 0 and "TARGET_SLICE_MISSING" in k_unreg.stderr, k_unreg.stderr)

    k_req_ab = _cli(
        "verdict", "run_mods", "keep", "--project", "chem_proj", "--reason", "m", env=env
    )
    _req(k_req_ab.returncode != 0 and "ABLATION_REQUIRED" in k_req_ab.stderr, k_req_ab.stderr)

    ab_bad_seed = tmp_path / "ab_bad_seed.json"
    ab_bad_seed.write_text(
        json.dumps(
            {
                "full_runs": _arm([0.60, 0.61, 0.59]),
                "minus_module_runs": {
                    "alpha": _arm([0.90, 0.91, 0.89]),
                    "beta": _arm([0.92, 0.91, 0.93]),
                },
            }
        )
    )
    k_seed = _cli(
        "verdict", "run_mods", "keep", "--project", "chem_proj", "--reason", "s",
        "--ablation-json", str(ab_bad_seed), env=env,
    )
    _req(k_seed.returncode != 0 and "ABLATION_EVIDENCE_MISMATCH" in k_seed.stderr, k_seed.stderr)

    # Empty diff_vs_base rejected under --strict-simplicity
    ab_good = tmp_path / "ab_good.json"
    ab_good.write_text(
        json.dumps(
            {
                "full_runs": _arm([0.60, 0.61, 0.59], seed_start=7),
                "minus_module_runs": {
                    "alpha": _arm([0.90, 0.91, 0.89], seed_start=7),
                    "beta": _arm([0.92, 0.91, 0.93], seed_start=7),
                },
            }
        )
    )
    k_ediff = _cli(
        "verdict", "run_mods", "keep", "--project", "chem_proj", "--reason", "d",
        "--ablation-json", str(ab_good), "--strict-simplicity", env=env,
    )
    _req(
        k_ediff.returncode != 0 and "SIMPLICITY_EVIDENCE_MISSING" in k_ediff.stderr,
        k_ediff.stderr,
    )

    # Missing higher_is_better in project.toml rejected
    (records / "chem_proj/project.toml").write_text(
        'primary_metric = "val_mae"\nrequire_audit = false\nbaseline_runs = ["base1"]\n'
    )
    k_no_hib = _cli(
        "verdict", "run_mods", "keep", "--project", "chem_proj", "--reason", "h",
        "--ablation-json", str(ab_good), env=env,
    )
    _req(k_no_hib.returncode != 0 and "TARGET_SLICE_FAILED" in k_no_hib.stderr, k_no_hib.stderr)
