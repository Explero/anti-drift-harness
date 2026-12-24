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
    # R3 P2-02: mixed fingerprint representations & out-of-bounds bit indices rejected
    with pytest.raises(ValueError, match="mixed fingerprint representations"):
        check_split_tanimoto_leakage([[1, 0]], [{9}], max_tanimoto=0.5)
    with pytest.raises(ValueError, match=">= width"):
        check_split_tanimoto_leakage([{0}], [{9}], max_tanimoto=0.5, n_bits=4)
    with pytest.raises(ValueError, match="exceeds width"):
        check_split_tanimoto_leakage([0b1], [0b100000], max_tanimoto=0.5, n_bits=4)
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

    # R3 P1-07: GNU sha256sum '<hash>  *train.csv' refers to '*train.csv', not train.csv
    m_star = tmp_path / "star.sha256"
    m_star.write_text(f"{h1}  *train.csv\n")
    with pytest.raises(GuardError, match="DATA_MANIFEST_MISSING|DATA_MANIFEST_MISMATCH"):
        verify_data_manifest(m_star, data_root)
    if not IS_WINDOWS:
        star_f = data_root / "*train.csv"
        star_f.write_bytes(b"CORRUPTED")
        with pytest.raises(GuardError, match="DATA_MANIFEST_MISMATCH"):
            verify_data_manifest(m_star, data_root)
        star_f.write_bytes(f1.read_bytes())
        _req(verify_data_manifest(m_star, data_root)["checked"] == 1)
        star_f.unlink()
    m_esc = tmp_path / "esc.sha256"
    m_esc.write_text(f"\\{h1}  train.csv\n")
    with pytest.raises(GuardError, match="DATA_MANIFEST_UNSAFE_PATH"):
        verify_data_manifest(m_esc, data_root)

    # R3 P2-01: load_json_no_dups rejects NaN / Infinity / -Infinity / float overflow 1e999
    from expkit._strict_io import load_json_no_dups

    for bad_json in ("[NaN]", "[Infinity]", "[-Infinity]", "[1e999]"):
        with pytest.raises(ValueError, match="non-finite JSON"):
            load_json_no_dups(bad_json)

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
    # R3 P2-03: exact IEEE-754 boundary (0.55 - 0.5 == 0.050000000000000044) passes; 0.5501 fails
    _req(
        assert_y_scrambling_collapses(
            0.9, [0.55] * 20, 0.5, max_margin_above_dummy=0.05
        )["ok"]
    )
    with pytest.raises(GuardError, match="Y_SCRAMBLE_LEAKAGE_DETECTED"):
        assert_y_scrambling_collapses(0.9, [0.5501] * 20, 0.5, max_margin_above_dummy=0.05)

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

    # R18 P2-2: bool / None / blank / float seeds rejected, legacy string seeds ("0","1","2")
    # preserved 100% identically to v2.1/v2.2 while int-vs-str mismatches still fail SEED_MISMATCH!
    for bad_seed in (False, True, None, "", "   ", 0.5):
        bad_seeds = [{**full[0], "seed": bad_seed}, full[1], full[2]]
        with pytest.raises(ValueError, match="INVALID_SEED"):
            compare_arms(bad_seeds, full)
    str_base = [{**r, "seed": str(i)} for i, r in enumerate(_arm([0.5, 0.6, 0.7]))]
    str_cand = [{**r, "seed": str(i)} for i, r in enumerate(_arm([0.1, 0.2, 0.3]))]
    str_res = compare_arms(str_base, str_cand)
    _req(
        str_res["verdict"] == "WIN" and abs(str_res["delta"] - 0.4) < 1e-12,
        f"legacy string seeds broken: {str_res}",
    )
    with pytest.raises(ValueError, match="SEED_MISMATCH"):
        compare_arms(_arm([0.5, 0.6, 0.7]), str_cand)

    # Single-hypothesis scope (including P2-02 case & R3 POSIX case-sensitive distinct files)
    _req(assert_single_hypothesis_scope(["modules/mod_a.py", "configs/a.yaml", "docs/x.md"])["ok"])
    with pytest.raises(GuardError, match="MULTI_HYPOTHESIS_SCOPE"):
        assert_single_hypothesis_scope(["MODULES/mod_a.py", "modules/mod_b.py"])
    if not IS_WINDOWS:
        with pytest.raises(GuardError, match="MULTI_HYPOTHESIS_SCOPE"):
            assert_single_hypothesis_scope(["modules/a.py", "modules/A.py"])
        # R4 P2-2: POSIX ignored_prefixes must be case-sensitive (Docs/ != docs/)
        with pytest.raises(GuardError, match="MULTI_HYPOTHESIS_SCOPE"):
            assert_single_hypothesis_scope(["Docs/a.py", "Docs/b.py"], max_files=1)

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

    # R3 P0-03: removing/replacing/breaking symlink on split_manifest with recorded hash -> blocked;
    # and cross-project run_id traversal '../q/new' blocked!
    sm_bytes = json.dumps({"val": ["V"], "final_test": ["T"]}).encode()
    sm_sha = hashlib.sha256(sm_bytes).hexdigest()
    p03_b = _write_run(
        runs_root, "p", "p03_b", manifest={"split_manifest_hash": sm_sha},
        rows=[{"sample_id": "T", "split": "val", "y_true": 43.0, "y_pred": 43.0}],
    )
    p03_c = _write_run(
        runs_root, "p", "p03_c", manifest={"split_manifest_hash": sm_sha},
        rows=[{"sample_id": "T", "split": "val", "y_true": 43.0, "y_pred": 8.0}],
    )
    # (a) both manifests removed while split_manifest_hash recorded -> FINAL_TEST_FORBIDDEN
    with pytest.raises(GuardError, match="FINAL_TEST_FORBIDDEN"):
        build_error_diff_table("p", "p03_c", "p03_b", split="val")
    # (b) replaced with different content -> FINAL_TEST_FORBIDDEN
    for d in (p03_b, p03_c):
        (d / "prepare_and_eval").mkdir(exist_ok=True)
        (d / "prepare_and_eval/split_manifest.json").write_text('{"val":["T"]}')
    with pytest.raises(GuardError, match="FINAL_TEST_FORBIDDEN"):
        build_error_diff_table("p", "p03_c", "p03_b", split="val")
    # (c) replaced with broken symlink -> FINAL_TEST_FORBIDDEN
    if not IS_WINDOWS:
        for d in (p03_b, p03_c):
            sm_p = d / "prepare_and_eval/split_manifest.json"
            sm_p.unlink()
            sm_p.symlink_to(d / "nonexistent_target.json")
        with pytest.raises(GuardError, match="FINAL_TEST_FORBIDDEN"):
            build_error_diff_table("p", "p03_c", "p03_b", split="val")
    # (d) cross-project traversal rejected in both build_error_diff_table and inspect_errors
    _write_run(
        runs_root, "q", "q_old",
        rows=[{"sample_id": "S1", "split": "val", "y_true": 1.0, "y_pred": 1.0}],
    )
    _write_run(
        runs_root, "q", "q_new",
        rows=[{"sample_id": "S1", "split": "val", "y_true": 1.0, "y_pred": 2.0}],
    )
    with pytest.raises(GuardError, match="MALFORMED_PREDS"):
        build_error_diff_table("p", "../q/q_new", "../q/q_old", split="val")
    # (e) R4 P0-2 & P1-3 + R5 P0-B, P1-5, P2-1, P2-2:
    # split_manifest_present=True requires explicit split_manifest_sha256;
    # project.toml split_manifest_hash cannot be cleared by empty/null manifest hash;
    # explicit null project/run_id rejected; C1 Unicode control chars (U+0080..U+009F) rejected!
    p02_b = _write_run(
        runs_root, "p", "p02_b",
        manifest={"split_manifest_present": True, "split_manifest_sha256": None},
        rows=[{"sample_id": "T", "split": "val", "y_true": 43.0, "y_pred": 43.0}],
    )
    p02_c = _write_run(
        runs_root, "p", "p02_c",
        manifest={"split_manifest_present": True, "split_manifest_sha256": None},
        rows=[{"sample_id": "T", "split": "val", "y_true": 43.0, "y_pred": 0.0}],
    )
    for d in (p02_b, p02_c):
        (d / "prepare_and_eval").mkdir(exist_ok=True)
        (d / "prepare_and_eval/split_manifest.json").write_text('{"val":["T"]}')
    with pytest.raises(GuardError, match="FINAL_TEST_FORBIDDEN"):
        build_error_diff_table("p", "p02_c", "p02_b", split="val")

    # R5 P2-1: split_manifest_present=True WITHOUT explicit split_manifest_sha256 rejected
    no_dedicated_b = _write_run(
        runs_root, "p", "nod_b",
        manifest={"split_manifest_present": True, "split_manifest_hash": sm_sha},
        rows=[{"sample_id": "V", "split": "val", "y_true": 1.0, "y_pred": 1.0}],
    )
    no_dedicated_c = _write_run(
        runs_root, "p", "nod_c",
        manifest={"split_manifest_present": True, "split_manifest_hash": sm_sha},
        rows=[{"sample_id": "V", "split": "val", "y_true": 1.0, "y_pred": 2.0}],
    )
    for d in (no_dedicated_b, no_dedicated_c):
        (d / "prepare_and_eval").mkdir(exist_ok=True)
        (d / "prepare_and_eval/split_manifest.json").write_bytes(sm_bytes)
    with pytest.raises(GuardError, match="FINAL_TEST_FORBIDDEN"):
        build_error_diff_table("p", "nod_c", "nod_b", split="val")

    # R5 P0-B: empty/null manifest split_manifest_hash cannot override project.toml hash!
    (Path(records_root) / "p_r5").mkdir(parents=True, exist_ok=True)
    (Path(records_root) / "p_r5" / "project.toml").write_text(
        f'split_manifest_hash = "{sm_sha}"\n'
    )
    for rid, pred_v in (("r5_old", 43.0), ("r5_new", 0.0)):
        r5d = _write_run(
            runs_root, "p_r5", rid,
            manifest={"split_manifest_hash": ""},
            rows=[{"sample_id": "T", "split": "val", "y_true": 43.0, "y_pred": pred_v}],
        )
        (r5d / "prepare_and_eval").mkdir(exist_ok=True)
        (r5d / "prepare_and_eval/split_manifest.json").write_text('{"val":["T"]}')
    with pytest.raises(GuardError, match="FINAL_TEST_FORBIDDEN"):
        build_error_diff_table("p_r5", "r5_new", "r5_old", split="val")

    # R5 P1-5: explicit null project or run_id rejected
    null_id_dir = _write_run(runs_root, "p", "null_id", rows=base_rows)
    (null_id_dir / "manifest.json").write_text(json.dumps({"run_id": None, "project": None}))
    with pytest.raises(GuardError, match="MALFORMED_PREDS"):
        inspect_errors("p", "null_id")

    # R14 P1-2: legacy run with external 64-hex split_manifest_hash and NO local split_manifest.json
    # passes legacy inspect_errors cleanly; R14 P2-1: extreme float diff table does not overflow!
    ext_sha = "c" * 64
    _write_run(
        runs_root, "p", "r14_ext_hash",
        manifest={"split_manifest_hash": ext_sha},
        rows=[
            {"sample_id": f"e{i:03}", "split": "dev-diag", "y_true": 1.0, "y_pred": 1.5}
            for i in range(150)
        ],
    )
    res_ext = inspect_errors("p", "r14_ext_hash")
    _req(len(res_ext["receipt_sha"]) == 16, f"legacy external split hash failed: {res_ext}")
    _write_run(
        runs_root, "p", "r14_ov_old",
        rows=[{"sample_id": "big1", "split": "val", "y_true": -1e308, "y_pred": 1e308}],
    )
    _write_run(
        runs_root, "p", "r14_ov_new",
        rows=[{"sample_id": "big1", "split": "val", "y_true": -1e308, "y_pred": 1.1e308}],
    )
    ov_res = build_error_diff_table("p", "r14_ov_new", "r14_ov_old", split="val")
    _req(
        len(ov_res["regressions"]) == 1
        and ov_res["regressions"][0]["sample_id"] == "big1"
        and ov_res["regressions"][0]["delta_err"] > 0,
        f"overflow regression dropped: {ov_res}",
    )
    # R15 P2-1: catastrophic cancellation (-1e308 vs 1.0/2.0) MUST preserve exact delta_err == +1
    _write_run(
        runs_root, "p", "r15_can_old",
        rows=[{"sample_id": "c1", "split": "val", "y_true": -1e308, "y_pred": 1.0}],
    )
    _write_run(
        runs_root, "p", "r15_can_new",
        rows=[{"sample_id": "c1", "split": "val", "y_true": -1e308, "y_pred": 2.0}],
    )
    can_res = build_error_diff_table("p", "r15_can_new", "r15_can_old", split="val")
    _req(
        len(can_res["regressions"]) == 1
        and can_res["regressions"][0]["sample_id"] == "c1"
        and can_res["regressions"][0]["delta_err"] == 1.0,
        f"cancellation regression dropped: {can_res}",
    )
    # R16 P2-1: large exact integers (> 2^53) MUST NOT round to float before Fraction subtraction!
    _write_run(
        runs_root, "p", "r16_int_old",
        rows=[{"sample_id": "s", "split": "val", "y_true": 0, "y_pred": 9007199254740992}],
    )
    _write_run(
        runs_root, "p", "r16_int_new",
        rows=[{"sample_id": "s", "split": "val", "y_true": 0, "y_pred": 9007199254740993}],
    )
    int_res = build_error_diff_table("p", "r16_int_new", "r16_int_old", split="val")
    _req(
        len(int_res["regressions"]) == 1
        and int_res["regressions"][0]["sample_id"] == "s"
        and int_res["regressions"][0]["y_old"] == 9007199254740992
        and int_res["regressions"][0]["y_new"] == 9007199254740993
        and int_res["regressions"][0]["err_old"] == 9007199254740992
        and int_res["regressions"][0]["err_new"] == 9007199254740993
        and int_res["regressions"][0]["delta_err"] == 1
        and "9007199254740992" in int_res["markdown"]
        and "9007199254740993" in int_res["markdown"]
        and "9.007e+15" not in int_res["markdown"],
        f"large-int regression dropped or rounded: {int_res}",
    )
    # R18 P2-1: huge finite integer 10**400 MUST NOT raise OverflowError in diff table or _is_num
    huge_val = 10**400
    _write_run(
        runs_root, "p", "r18_huge_int",
        rows=[{"sample_id": "s", "split": "val", "y_true": 0, "y_pred": huge_val}],
    )
    huge_res = build_error_diff_table("p", "r18_huge_int", "r16_int_old", split="val")
    _req(
        len(huge_res["regressions"]) == 1
        and huge_res["regressions"][0]["y_new"] == huge_val
        and huge_res["regressions"][0]["err_new"] == huge_val
        and huge_res["regressions"][0]["delta_err"] == huge_val - 9007199254740992
        and str(huge_val) in huge_res["markdown"],
        f"10**400 diff table failed: {huge_res}",
    )
    from expkit.v2_memory import _is_num as _v2_is_num

    _req(_v2_is_num(huge_val) is False, "v2_memory._is_num must return False without OverflowError")
    # R18 P1: diff table MUST reject differing data_manifest_sha256 (manifest or archived file)!
    dm_sha_a = hashlib.sha256(b"frozen-list-A").hexdigest()
    dm_sha_b = hashlib.sha256(b"frozen-list-B").hexdigest()
    _write_run(
        runs_root, "p", "r18_dm_old",
        manifest={"data_hash": "a" * 64, "data_manifest_sha256": dm_sha_a},
        rows=[{"sample_id": "s", "split": "val", "smiles": "C", "y_true": 0, "y_pred": 0}],
    )
    _write_run(
        runs_root, "p", "r18_dm_new",
        manifest={"data_hash": "a" * 64, "data_manifest_sha256": dm_sha_b},
        rows=[{"sample_id": "s", "split": "val", "smiles": "C", "y_true": 0, "y_pred": 1}],
    )
    with pytest.raises(GuardError, match="INVALID_ERROR_RECEIPT"):
        build_error_diff_table("p", "r18_dm_new", "r18_dm_old", split="val")
    _write_run(
        runs_root, "p", "r18_dm_none",
        manifest={"data_hash": "a" * 64},
        rows=[{"sample_id": "s", "split": "val", "smiles": "C", "y_true": 0, "y_pred": 1}],
    )
    with pytest.raises(GuardError, match="INVALID_ERROR_RECEIPT"):
        build_error_diff_table("p", "r18_dm_none", "r18_dm_old", split="val")
    _write_run(
        runs_root, "p", "r18_dm_same_upper",
        manifest={"data_hash": "a" * 64, "data_manifest_sha256": dm_sha_a.upper()},
        rows=[{"sample_id": "s", "split": "val", "smiles": "C", "y_true": 0, "y_pred": 1}],
    )
    dm_ok = build_error_diff_table("p", "r18_dm_same_upper", "r18_dm_old", split="val")
    _req(len(dm_ok["regressions"]) == 1, f"matching data_manifest_sha256 failed: {dm_ok}")
    d_arc_a = _write_run(
        runs_root, "p", "r18_arc_a",
        manifest={"data_hash": "a" * 64, "data_manifest_sha256": dm_sha_a},
        rows=[{"sample_id": "s", "split": "val", "smiles": "C", "y_true": 0, "y_pred": 0}],
    )
    (d_arc_a / "code/locked").mkdir(parents=True)
    (d_arc_a / "code/contract.json").write_text(json.dumps({"data_manifest": "locked/data.sha256"}))
    (d_arc_a / "code/locked/data.sha256").write_bytes(b"frozen-list-B")
    with pytest.raises(GuardError, match="INVALID_ERROR_RECEIPT"):
        build_error_diff_table("p", "r18_arc_a", "r18_dm_old", split="val")
    # R19/R20 P1: non-64-hex / padded / null data_manifest_sha256 & bad archived contract.json
    for bad_dm, suffix in (("garbage", "nonhex"), (None, "null"), (f" {dm_sha_a}\n", "padded")):
        _write_run(
            runs_root, "p", f"r19_{suffix}_old",
            manifest={"data_hash": "a" * 64, "data_manifest_sha256": bad_dm},
            rows=[{"sample_id": "s", "split": "val", "y_true": 0, "y_pred": 0}],
        )
        _write_run(
            runs_root, "p", f"r19_{suffix}_new",
            manifest={"data_hash": "a" * 64, "data_manifest_sha256": bad_dm},
            rows=[{"sample_id": "s", "split": "val", "y_true": 0, "y_pred": 1}],
        )
        with pytest.raises(GuardError, match="INVALID_ERROR_RECEIPT"):
            build_error_diff_table("p", f"r19_{suffix}_new", f"r19_{suffix}_old", split="val")
    for raw_c, suffix in (("[]", "nonobj"), ("{}", "stripped"), ('{"data_manifest":null}', "dmn")):
        d_bad_c = _write_run(
            runs_root, "p", f"r19_{suffix}",
            manifest={"data_hash": "a" * 64, "data_manifest_sha256": dm_sha_a},
            rows=[{"sample_id": "s", "split": "val", "y_true": 0, "y_pred": 1}],
        )
        (d_bad_c / "code").mkdir(parents=True)
        (d_bad_c / "code/contract.json").write_text(raw_c)
        with pytest.raises(GuardError, match="INVALID_ERROR_RECEIPT"):
            build_error_diff_table("p", f"r19_{suffix}", "r18_dm_old", split="val")
    # R19 P2: 4300-digit JSON ints whose derived error has 4301 digits MUST render without crash!
    int_limit = sys.get_int_max_str_digits()
    max_json_int = 10**int_limit - 1
    _write_run(
        runs_root, "p", "r19_lim_old",
        rows=[{"sample_id": "s", "split": "val", "y_true": -max_json_int, "y_pred": -max_json_int}],
    )
    _write_run(
        runs_root, "p", "r19_lim_new",
        rows=[{"sample_id": "s", "split": "val", "y_true": -max_json_int, "y_pred": max_json_int}],
    )
    lim_res = build_error_diff_table("p", "r19_lim_new", "r19_lim_old", split="val")
    _req(
        len(lim_res["regressions"]) == 1
        and lim_res["regressions"][0]["err_new"] == 2 * max_json_int
        and lim_res["regressions"][0]["delta_err"] == 2 * max_json_int
        and ("+1" + "9" * (int_limit - 1) + "8") in lim_res["markdown"],
        "4301-digit derived error render failed",
    )
    # R17 P1-2: diff table MUST reject differing data_hash OR differing SMILES for same sample_id!
    _write_run(
        runs_root, "p", "r17_dh_old",
        manifest={"data_hash": "a" * 64},
        rows=[{"sample_id": "s", "split": "val", "smiles": "C", "y_true": 0.0, "y_pred": 0.0}],
    )
    _write_run(
        runs_root, "p", "r17_dh_new",
        manifest={"data_hash": "b" * 64},
        rows=[{"sample_id": "s", "split": "val", "smiles": "C", "y_true": 0.0, "y_pred": 2.0}],
    )
    with pytest.raises(GuardError, match="INVALID_ERROR_RECEIPT"):
        build_error_diff_table("p", "r17_dh_new", "r17_dh_old", split="val")
    _write_run(
        runs_root, "p", "r17_sm_old",
        manifest={"data_hash": "a" * 64},
        rows=[{"sample_id": "s", "split": "val", "smiles": "C", "y_true": 0.0, "y_pred": 0.0}],
    )
    _write_run(
        runs_root, "p", "r17_sm_new",
        manifest={"data_hash": "a" * 64},
        rows=[{"sample_id": "s", "split": "val", "smiles": "CC", "y_true": 0.0, "y_pred": 2.0}],
    )
    with pytest.raises(GuardError, match="MALFORMED_PREDS"):
        build_error_diff_table("p", "r17_sm_new", "r17_sm_old", split="val")
    # R17 compat: v2.1 baseline (no split_manifest_sha256/present keys) vs v2.3 run on identical
    # split_manifest.json MUST pass, while different split_manifest.json bytes MUST fail!
    sm_bytes = json.dumps({"val": ["s"]}).encode()
    sm_sha = hashlib.sha256(sm_bytes).hexdigest()
    sm_alt = json.dumps({"val": ["s"], "test": ["T9"]}).encode()
    d_v21 = _write_run(
        runs_root, "p", "r17_v21_base",
        manifest={"data_hash": "A" * 64, "split_manifest_hash": sm_sha},
        rows=[{"sample_id": "s", "split": "val", "smiles": "C", "y_true": 0.0, "y_pred": 0.5}],
    )
    (d_v21 / "code/prepare_and_eval").mkdir(parents=True)
    (d_v21 / "code/prepare_and_eval/split_manifest.json").write_bytes(sm_bytes)
    d_v23 = _write_run(
        runs_root, "p", "r17_v23_cand",
        manifest={
            "data_hash": "a" * 64,
            "split_manifest_hash": sm_sha,
            "split_manifest_sha256": sm_sha,
            "split_manifest_present": True,
        },
        rows=[{"sample_id": "s", "split": "val", "smiles": "C", "y_true": 0.0, "y_pred": 0.2}],
    )
    (d_v23 / "code/prepare_and_eval").mkdir(parents=True)
    (d_v23 / "code/prepare_and_eval/split_manifest.json").write_bytes(sm_bytes)
    compat_res = build_error_diff_table("p", "r17_v23_cand", "r17_v21_base", split="val")
    _req(len(compat_res["improvements"]) == 1, f"v2.1 vs v2.3 diff failed: {compat_res}")
    d_alt = _write_run(
        runs_root, "p", "r17_alt_split",
        manifest={"data_hash": "a" * 64},
        rows=[{"sample_id": "s", "split": "val", "smiles": "C", "y_true": 0.0, "y_pred": 0.2}],
    )
    (d_alt / "code/prepare_and_eval").mkdir(parents=True)
    (d_alt / "code/prepare_and_eval/split_manifest.json").write_bytes(sm_alt)
    d_alt2 = _write_run(
        runs_root, "p", "r17_alt_split2",
        manifest={"data_hash": "a" * 64},
        rows=[{"sample_id": "s", "split": "val", "smiles": "C", "y_true": 0.0, "y_pred": 0.5}],
    )
    (d_alt2 / "code/prepare_and_eval").mkdir(parents=True)
    (d_alt2 / "code/prepare_and_eval/split_manifest.json").write_bytes(sm_bytes)
    with pytest.raises(GuardError, match="INVALID_ERROR_RECEIPT"):
        build_error_diff_table("p", "r17_alt_split", "r17_alt_split2", split="val")

    # R5 P2-2: C1 Unicode control characters U+0080..U+009F rejected
    from expkit._strict_io import validate_single_name

    for codept in range(0x80, 0xA0):
        with pytest.raises(ValueError, match="invalid"):
            validate_single_name(f"proj{chr(codept)}x", "project")

    dup_mf_dir = _write_run(runs_root, "p", "dup_mf", rows=base_rows)
    (dup_mf_dir / "manifest.json").write_text(
        '{"run_id":"dup_mf","project":"p","split_manifest_hash":"a","split_manifest_hash":"b"}'
    )
    with pytest.raises(GuardError, match="MALFORMED_PREDS"):
        inspect_errors("p", "dup_mf")

    # P2-02: HTML & Markdown image injection escaped in diff table
    val_ok_b = [
        {
            "sample_id": "V1",
            "split": "val",
            "smiles": "![img](https://evil)<b>X</b>",
            "y_true": 1.0,
            "y_pred": 1.0,
        }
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

    # R3 P2-04: execute real template helpers (batch size < 32 rejected, 1-D preds handled cleanly)
    spec = importlib.util.spec_from_file_location("r2_sanity_tmpl", sanity)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _req(mod._batch_n(([[1.0]] * 32, [0.0] * 32)) == 32 and mod._batch_n([0] * 32) == 32)
    _req(mod._cand_items([0, 1, 0, 1]) == [[0, 1, 0, 1]])
    _req(mod._cand_items([[0, 1], [1, 0]]) == [[0, 1], [1, 0]])
    if importlib.util.find_spec("sklearn") is not None:
        with pytest.raises(ValueError, match="OVERFIT_BATCH_TOO_SMALL"):
            mod.run_r2_sanity_gates(
                [{1}], [{2}], [0], [0], [0], lambda yt, yp: 1.0,
                x_train=[[0.0]], x_val=[[0.0]],
                build_model=lambda cfg: None, forward_and_loss=lambda m, b: (None, None),
                batch_32=[0], model_config={}, overfit_threshold=0.1,
            )
        # R4 P2-1: min_overfit_n cannot be lowered below 32
        with pytest.raises(ValueError, match=">= 32"):
            mod.run_r2_sanity_gates(
                [{1}], [{2}], [0], [0], [0], lambda yt, yp: 1.0,
                x_train=[[0.0]], x_val=[[0.0]],
                build_model=lambda cfg: None, forward_and_loss=lambda m, b: (None, None),
                batch_32=[0], model_config={}, overfit_threshold=0.1, min_overfit_n=1,
            )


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

    # R3 P0-01 + R4 P0-1/P1-2: assume-unchanged, skip-worktree, chmod +x under filemode=false,
    # and locked worktree (zero ledger pollution!) all blocked!
    tracked_f = wt_good / "contract.json"
    orig_bytes = tracked_f.read_bytes()
    for idx_flag, unset_flag in (
        ("--assume-unchanged", "--no-assume-unchanged"),
        ("--skip-worktree", "--no-skip-worktree"),
    ):
        _req(_git(wt_good, "update-index", idx_flag, "contract.json").returncode == 0)
        tracked_f.write_bytes(b"UNSAVED-unique")
        hid_disc = _cli(
            "verdict", "run1", "discard", "--project", "chem_proj", "--reason", "hid",
            "--reset-worktree", str(wt_good), env=env,
        )
        _req(
            hid_disc.returncode != 0 and "WORKTREE_RESET_UNSAFE" in hid_disc.stderr,
            f"{idx_flag}: {hid_disc.stderr}",
        )
        _req(wt_good.exists() and tracked_f.read_bytes() == b"UNSAVED-unique")
        tracked_f.write_bytes(orig_bytes)
        _req(_git(wt_good, "update-index", unset_flag, "contract.json").returncode == 0)

    # R4 P0-1: core.filemode=false + chmod +x on 100644 tracked file MUST block worktree reset!
    _req(_git(wt_good, "config", "core.filemode", "false").returncode == 0)
    os.chmod(tracked_f, 0o755)
    mode_disc = _cli(
        "verdict", "run1", "discard", "--project", "chem_proj", "--reason", "mode",
        "--reset-worktree", str(wt_good), env=env,
    )
    _req(mode_disc.returncode != 0 and "WORKTREE_RESET_UNSAFE" in mode_disc.stderr, mode_disc.stderr)  # noqa: E501
    _req(wt_good.exists())
    os.chmod(tracked_f, 0o644)
    _req(_git(wt_good, "config", "--unset", "core.filemode").returncode == 0)

    # R4 P1-2: locked worktree rejected BEFORE writing verdicts.jsonl!
    v_file_pre = records / "chem_proj/verdicts.jsonl"
    before_v_lines = len(v_file_pre.read_text().splitlines()) if v_file_pre.exists() else 0
    _req(_git(repo, "worktree", "lock", str(wt_good)).returncode == 0)
    lock_disc = _cli(
        "verdict", "run1", "discard", "--project", "chem_proj", "--reason", "locked",
        "--reset-worktree", str(wt_good), env=env,
    )
    _req(lock_disc.returncode != 0 and "WORKTREE_RESET_UNSAFE" in lock_disc.stderr, lock_disc.stderr)  # noqa: E501
    after_v_lines = len(v_file_pre.read_text().splitlines()) if v_file_pre.exists() else 0
    _req(wt_good.exists() and after_v_lines == before_v_lines)
    _req(_git(repo, "worktree", "unlock", str(wt_good)).returncode == 0)

    # R3 P0-02: cross-project run_id '../q_proj/q_run' cannot delete q_proj's worktree!
    wt_q = tmp_path / "wt-q"
    _req(_git(other_repo, "worktree", "add", "-b", "feat/q", str(wt_q), "main").returncode == 0)
    q_sha = _git(wt_q, "rev-parse", "HEAD").stdout.strip()
    _write_run(
        runs, "q_proj", "q_run",
        manifest={"repo_path": str(other_repo), "git_branch": "feat/q", "git_sha": q_sha},
    )
    cross_disc = _cli(
        "verdict", "../q_proj/q_run", "discard", "--project", "chem_proj", "--reason", "steal",
        "--reset-worktree", str(wt_q), env=env,
    )
    _req(cross_disc.returncode != 0 and wt_q.exists(), cross_disc.stderr)
    v_file = records / "chem_proj/verdicts.jsonl"
    _req(not v_file.exists() or "../q_proj/q_run" not in v_file.read_text())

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
    mods_cfg_b = json.dumps({"epochs": 50}).encode()
    mods_cfg_sha = hashlib.sha256(mods_cfg_b).hexdigest()
    mod_run = _write_run(
        runs, "chem_proj", "run_mods",
        manifest={
            "repo_path": str(repo), "git_branch": "feat/x", "git_sha": head_sha,
            "command": "predict yield mae", "seed": 7, "diff_vs_base": {},
            "config_path": "cfg.json", "config_sha256": mods_cfg_sha,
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
    (mod_run / "code/cfg.json").write_bytes(mods_cfg_b)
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

    # Empty diff_vs_base rejected under --strict-simplicity; R3 P0-05/P1-04 real run-bound
    # Stage-4 ablation (forged reuse, mismatched scores, alias/junk blocked; real runs pass!)
    alt_sha_a = "a" * 40
    alt_sha_b = "b" * 40
    for rname, rseed, rval, rmods, rsha in [
        ("full_s8", 8, 0.61, ("alpha", "beta"), head_sha),
        ("full_s9", 9, 0.59, ("alpha", "beta"), head_sha),
        ("ma_s7", 7, 0.90, ("beta",), alt_sha_a),
        ("ma_s8", 8, 0.91, ("beta",), alt_sha_a),
        ("ma_s9", 9, 0.89, ("beta",), alt_sha_a),
        ("mb_s7", 7, 0.92, ("alpha",), alt_sha_b),
        ("mb_s8", 8, 0.91, ("alpha",), alt_sha_b),
        ("mb_s9", 9, 0.93, ("alpha",), alt_sha_b),
    ]:
        rd = _write_run(
            runs, "chem_proj", rname,
            manifest={
                "repo_path": str(repo), "git_branch": "feat/x", "git_sha": rsha,
                "command": "predict yield mae", "seed": rseed,
                "config_path": "cfg.json", "config_sha256": mods_cfg_sha,
            },
            rows=_diag_rows(150), final_metrics={"val_mae": rval},
        )
        (rd / "code/seal").mkdir(parents=True)
        (rd / "code/modules").mkdir(parents=True)
        (rd / "code/contract.json").write_bytes(main_c2)
        (rd / "code/seal/train.sha256").write_text("orig\n")
        for m in rmods:
            (rd / f"code/modules/{m}.py").write_text("x = 1\n" if m == "alpha" else "y = 2\n")
        (rd / "code/cfg.json").write_bytes(mods_cfg_b)

    def _bound_arm(items):
        return [
            {
                "run_id": rid, "seed": sd, "val_error": val,
                "tuning_trials": 2, "search_space_id": "grid", "selected_on": "val",
            }
            for rid, sd, val in items
        ]

    # R3 P0-05: reusing full runs with fabricated opposite scores MUST FAIL!
    ab_forged = tmp_path / "ab_forged.json"
    ab_forged.write_text(
        json.dumps(
            {
                "full_runs": _bound_arm([("run_mods", 7, 0.60), ("full_s8", 8, 0.61), ("full_s9", 9, 0.59)]),  # noqa: E501
                "minus_module_runs": {
                    "alpha": _bound_arm([("run_mods", 7, 0.90), ("full_s8", 8, 0.91), ("full_s9", 9, 0.89)]),  # noqa: E501
                    "beta": _bound_arm([("run_mods", 7, 0.92), ("full_s8", 8, 0.91), ("full_s9", 9, 0.93)]),  # noqa: E501
                },
            }
        )
    )
    k_forged = _cli(
        "verdict", "run_mods", "keep", "--project", "chem_proj", "--reason", "forged",
        "--ablation-json", str(ab_forged), env=env,
    )
    _req(k_forged.returncode != 0 and "ABLATION_EVIDENCE_MISMATCH" in k_forged.stderr, k_forged.stderr)  # noqa: E501

    # R3 P1-04: canonical 1-to-1 module bijection (a.py & mod_a.py cannot be satisfied by a + junk!)
    alias_run = _write_run(
        runs, "chem_proj", "run_alias_mods",
        manifest={
            "repo_path": str(repo), "git_branch": "feat/x", "git_sha": head_sha,
            "command": "predict yield mae", "seed": 7,
        },
        rows=_diag_rows(150), slice_metrics={"ood": {"n": 25, "mae": 0.60}},
        final_metrics={"val_mae": 0.60},
    )
    (alias_run / "code/seal").mkdir(parents=True)
    (alias_run / "code/modules").mkdir(parents=True)
    (alias_run / "code/contract.json").write_bytes(main_c2)
    (alias_run / "code/seal/train.sha256").write_text("orig\n")
    (alias_run / "code/modules/a.py").write_text("x = 1\n")
    (alias_run / "code/modules/mod_a.py").write_text("y = 2\n")
    ab_alias = tmp_path / "ab_alias.json"
    ab_alias.write_text(
        json.dumps(
            {
                "full_runs": _bound_arm([("run_alias_mods", 7, 0.60), ("full_s8", 8, 0.61), ("full_s9", 9, 0.59)]),  # noqa: E501
                "minus_module_runs": {
                    "a": _bound_arm([("ma_s7", 7, 0.90), ("ma_s8", 8, 0.91), ("ma_s9", 9, 0.89)]),
                    "junk": _bound_arm([("mb_s7", 7, 0.92), ("mb_s8", 8, 0.91), ("mb_s9", 9, 0.93)]),  # noqa: E501
                },
            }
        )
    )
    k_alias = _cli(
        "verdict", "run_alias_mods", "keep", "--project", "chem_proj", "--reason", "alias",
        "--ablation-json", str(ab_alias), env=env,
    )
    _req(
        k_alias.returncode != 0
        and (
            "ABLATION_INSUFFICIENT_MODULES" in k_alias.stderr
            or "ABLATION_EVIDENCE_MISMATCH" in k_alias.stderr
        ),
        k_alias.stderr,
    )

    # Genuine distinct run-bound ablation passes keep (and still fails empty diff under strict)
    ab_good = tmp_path / "ab_good.json"
    ab_good.write_text(
        json.dumps(
            {
                "full_runs": _bound_arm([("run_mods", 7, 0.60), ("full_s8", 8, 0.61), ("full_s9", 9, 0.59)]),  # noqa: E501
                "minus_module_runs": {
                    "alpha": _bound_arm([("ma_s7", 7, 0.90), ("ma_s8", 8, 0.91), ("ma_s9", 9, 0.89)]),  # noqa: E501
                    "beta": _bound_arm([("mb_s7", 7, 0.92), ("mb_s8", 8, 0.91), ("mb_s9", 9, 0.93)]),  # noqa: E501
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
    k_real_ok = _cli(
        "verdict", "run_mods", "keep", "--project", "chem_proj", "--reason", "genuine pass",
        "--ablation-json", str(ab_good), env=env,
    )
    _req(k_real_ok.returncode == 0, k_real_ok.stderr)

    # R3 P1-01: null and missing exec_status MUST fail keep!
    for bad_st_name, bad_mf in (
        ("run_null_st", {"exec_status": None}),
        ("run_no_st", {}),
    ):
        rdir_s = runs / "chem_proj" / bad_st_name
        (rdir_s / "code/seal").mkdir(parents=True)
        (rdir_s / "code/contract.json").write_bytes(main_c2)
        (rdir_s / "code/seal/train.sha256").write_text("orig\n")
        mf_s = {
            "run_id": bad_st_name, "project": "chem_proj", "repo_path": str(repo),
            "git_sha": head_sha, "command": "predict yield mae", "stage": "confirmatory",
            **bad_mf,
        }
        (rdir_s / "manifest.json").write_text(json.dumps(mf_s))
        (rdir_s / "final_metrics.json").write_text(json.dumps({"val_mae": 0.60}))
        (rdir_s / "slice_metrics.json").write_text(json.dumps({"ood": {"n": 25, "mae": 0.60}}))
        k_bs = _cli("verdict", bad_st_name, "keep", "--project", "chem_proj", "--reason", "s", env=env)  # noqa: E501
        _req(k_bs.returncode != 0 and "RUN_NOT_OK" in k_bs.stderr, f"{bad_st_name}: {k_bs.stderr}")

    # R3 P1-02: tampering repo_path + contract_sha256=null + dropping target_slices MUST fail!
    r_dg = _write_run(
        runs, "chem_proj", "run_dg",
        manifest={
            "repo_path": str(tmp_path / "nonexistent_repo"),
            "contract_sha256": None,
            "command": "predict yield mae",
        },
        final_metrics={"val_mae": 0.60},
    )
    (r_dg / "code").mkdir()
    c_no_ts = {k: v for k, v in json.loads(main_c2.decode()).items() if k != "target_slices"}
    (r_dg / "code/contract.json").write_text(json.dumps(c_no_ts))
    k_dg = _cli("verdict", "run_dg", "keep", "--project", "chem_proj", "--reason", "dg", env=env)
    _req(k_dg.returncode != 0 and "CONTRACT_TAMPERED" in k_dg.stderr, k_dg.stderr)

    # R3 P1-03: symlinking or hardlinking slice_metrics.json to baseline MUST fail!
    for link_mode in ("symlink", "hardlink"):
        r_sl = _write_run(
            runs, "chem_proj", f"run_{link_mode}",
            manifest={"repo_path": str(repo), "git_sha": head_sha, "command": "predict yield mae"},
            final_metrics={"val_mae": 0.60},
        )
        (r_sl / "code/seal").mkdir(parents=True)
        (r_sl / "code/contract.json").write_bytes(main_c2)
        (r_sl / "code/seal/train.sha256").write_text("orig\n")
        base_sm = runs / "chem_proj/base1/slice_metrics.json"
        if link_mode == "symlink":
            (r_sl / "slice_metrics.json").symlink_to(base_sm)
        else:
            os.link(base_sm, r_sl / "slice_metrics.json")
        k_sl = _cli("verdict", f"run_{link_mode}", "keep", "--project", "chem_proj", "--reason", "sl", env=env)  # noqa: E501
        _req(k_sl.returncode != 0 and "TARGET_SLICE" in k_sl.stderr, f"{link_mode}: {k_sl.stderr}")
        (r_sl / "slice_metrics.json").unlink()

    # R3 P0-06: unsetting EXPKIT_DATA_ROOT/BASELINE_DATA_ROOT cannot bypass data_manifest seal;
    # and validate_contract_gate reads data_manifest ONCE (no 3-read TOCTOU)!
    dm_repo = tmp_path / "dm_seal_repo"
    dm_repo.mkdir()
    _git(dm_repo, "init", "-b", "main")
    _git(dm_repo, "config", "user.email", "t@e.com")
    _git(dm_repo, "config", "user.name", "T")
    (dm_repo / "seal").mkdir()
    (dm_repo / "data.bin").write_bytes(b"GOOD_DATA")
    h_good = hashlib.sha256(b"GOOD_DATA").hexdigest()
    (dm_repo / "seal/m.sha256").write_text(f"{h_good}  data.bin\n")
    c_dm = {
        "claim_id": "C-DM", "core_e2e_goal": "seal test", "domain_redlines": [],
        "min_clusters": 5, "alpha": 0.05, "locked": True, "passes": False,
        "frozen_paths": ["contract.json", "seal/m.sha256"],
        "data_manifest": "seal/m.sha256",
    }
    (dm_repo / "contract.json").write_text(json.dumps(c_dm))
    _git(dm_repo, "add", ".")
    _git(dm_repo, "commit", "-m", "init dm")
    dm_sha = _git(dm_repo, "rev-parse", "HEAD").stdout.strip()
    dm_run = _write_run(
        runs, "dm_proj", "seal_check",
        manifest={
            "claim_id": "C-DM", "core_e2e_goal": "seal test",
            "repo_path": str(dm_repo), "git_sha": dm_sha, "command": "seal test",
        },
        final_metrics={"val_mae": 0.1},
    )
    (dm_run / "code/seal").mkdir(parents=True)
    (dm_run / "code/contract.json").write_bytes((dm_repo / "contract.json").read_bytes())
    (dm_run / "code/seal/m.sha256").write_bytes((dm_repo / "seal/m.sha256").read_bytes())
    (dm_run / "code/data.bin").write_bytes(b"CORRUPTED")
    (records / "dm_proj").mkdir(parents=True, exist_ok=True)
    (records / "dm_proj/project.toml").write_text('require_audit = false\n')
    env_no_dr = {k: v for k, v in env.items() if k not in {"EXPKIT_DATA_ROOT", "BASELINE_DATA_ROOT"}}  # noqa: E501
    k_dm_unset = _cli("verdict", "seal_check", "keep", "--project", "dm_proj", "--reason", "t", env=env_no_dr)  # noqa: E501
    _req(k_dm_unset.returncode != 0 and "DATA_MANIFEST_MISMATCH" in k_dm_unset.stderr, k_dm_unset.stderr)  # noqa: E501

    # Single-read check on data_manifest in validate_contract_gate
    (dm_run / "code/data.bin").write_bytes(b"GOOD_DATA")
    m_opens = []

    def _audit(ev, args):
        if ev == "open" and args and str(args[0]).endswith("seal/m.sha256"):
            m_opens.append(args[0])

    sys.addaudithook(_audit)
    validate_contract_gate(
        dm_run / "code", claim="C-DM", command="seal test",
        trunk_repo=dm_repo, verify_manifest_data=True,
    )
    _req(len(m_opens) == 1, f"expected 1 read of data_manifest, got {len(m_opens)}")

    # R3 P0-04 & P1-05: git replace blocked by hook & contract gate; UTF-8 BOM + trunk blocked!
    rep_repo = tmp_path / "rep_repo"
    os.environ["EXPKIT_RECORDS_ROOT"] = str(records)
    os.environ["EXPKIT_RUNS_ROOT"] = str(runs)
    try:
        init_project("rep_proj", rep_repo)
    finally:
        if prev_env[0] is not None:
            os.environ["EXPKIT_RECORDS_ROOT"] = prev_env[0]
        if prev_env[1] is not None:
            os.environ["EXPKIT_RUNS_ROOT"] = prev_env[1]
    _git(rep_repo, "config", "user.name", "T")
    _git(rep_repo, "config", "user.email", "t@e.com")
    rc_obj = json.loads((rep_repo / "contract.json").read_text())
    rc_obj.update(
        core_e2e_goal="rep goal", locked=True, passes=False,
        target_slices=[{"name": "s", "metric": "mae", "direction": "lower", "min_delta": 0.0, "min_n": 10}],  # noqa: E501
    )
    # Write with UTF-8 BOM (R3 P1-05)
    (rep_repo / "contract.json").write_bytes(b"\xef\xbb\xbf" + json.dumps(rc_obj).encode())
    _git(rep_repo, "add", "contract.json")
    _req(_git(rep_repo, "commit", "-m", "bom lock", env={**env, "HUMAN_MAIN_OVERRIDE": "1"}).returncode == 0)  # noqa: E501
    _req(_git(rep_repo, "checkout", "-b", "feat/bom").returncode == 0)
    rc_drop = {k: v for k, v in rc_obj.items() if k != "target_slices"}
    (rep_repo / "contract.json").write_bytes(b"\xef\xbb\xbf" + json.dumps(rc_drop).encode())
    _git(rep_repo, "add", "contract.json")
    bom_blk = _git(rep_repo, "commit", "--no-verify", "-m", "drop ts", env=env)
    _req(bom_blk.returncode != 0 and "BLOCKED" in bom_blk.stderr, bom_blk.stderr)
    _git(rep_repo, "reset", "HEAD", "--", "contract.json")
    _git(rep_repo, "checkout", "--", "contract.json")
    # Now inject git replace ref -> BOTH hook AND validate_contract_gate MUST block!
    old_c = _git(rep_repo, "rev-parse", "HEAD").stdout.strip()
    alt_tree = _git(rep_repo, "write-tree").stdout.strip()
    alt_c = _git(rep_repo, "commit-tree", alt_tree, "-p", old_c, "-m", "alt").stdout.strip()
    rep_add = _git(rep_repo, "replace", old_c, alt_c)
    _req(rep_add.returncode != 0, "hook must block creating refs/replace/*")
    # Force-create replace ref bypassing hook to verify validate_contract_gate ALSO blocks!
    (rep_repo / ".git/refs/replace").mkdir(parents=True, exist_ok=True)
    (rep_repo / ".git/refs/replace" / old_c).write_text(alt_c + "\n")
    with pytest.raises(ValueError, match="CONTRACT_TAMPERED"):
        validate_contract_gate(rep_repo, command="rep goal")
    (rep_repo / "other.txt").write_text("x\n")
    _git(rep_repo, "add", "other.txt")
    rep_blk = _git(rep_repo, "commit", "--no-verify", "-m", "with replace", env=env)
    _req(rep_blk.returncode != 0 and "BLOCKED" in rep_blk.stderr, rep_blk.stderr)

    # R3 P1-05: duplicate JSON key in trunk main:contract.json MUST fail closed (not be skipped!)
    dup_trunk = tmp_path / "dup_trunk_repo"
    dup_trunk.mkdir()
    _git(dup_trunk, "init", "-b", "main")
    _git(dup_trunk, "config", "user.email", "t@e.com")
    _git(dup_trunk, "config", "user.name", "T")
    (dup_trunk / "contract.json").write_text(
        '{"claim_id":"C1","claim_id":"C2","core_e2e_goal":"g","domain_redlines":[],'
        '"min_clusters":5,"alpha":0.05,"locked":true,"passes":false}\n'
    )
    _git(dup_trunk, "add", "contract.json")
    _git(dup_trunk, "commit", "-m", "dup trunk")
    with pytest.raises(ValueError, match="CONTRACT_INVALID"):
        validate_contract_gate(dup_trunk, command="g")

    # R3 P0-06: parent-dir symlink on manifest_path and symlinked data_root rejected!
    if not IS_WINDOWS:
        sym_parent = tmp_path / "dm_sym_parent"
        sym_parent.symlink_to(dm_repo / "seal", target_is_directory=True)
        with pytest.raises(GuardError, match="DATA_MANIFEST_UNSAFE_PATH"):
            verify_data_manifest(sym_parent / "m.sha256", dm_run / "code")
        sym_dr = tmp_path / "dm_sym_root"
        sym_dr.symlink_to(dm_run / "code", target_is_directory=True)
        with pytest.raises(GuardError, match="DATA_MANIFEST_UNSAFE_PATH"):
            verify_data_manifest(dm_repo / "seal/m.sha256", sym_dr)

    # R3 P1-08 + R4 P1-10 + P0-3 + P0-4 + P0-5 + P1-4 + P1-6 + P1-7 + P1-8 + P1-9 probes:
    # (1) R4 P0-3: project.toml [ablation] min_modules=3 cannot weaken contract min_modules=2!
    (records / "chem_proj/project.toml").write_text(
        'primary_metric = "val_mae"\nrequire_audit = false\nhigher_is_better = false\n'
        'delta = 0.5\nbaseline_runs = ["base1"]\n\n[ablation]\nmin_modules = 3\n'
    )
    k_weak_mm = _cli("verdict", "run_mods", "keep", "--project", "chem_proj", "--reason", "w", env=env)  # noqa: E501
    _req(k_weak_mm.returncode != 0 and "ABLATION_REQUIRED" in k_weak_mm.stderr, k_weak_mm.stderr)

    # (2) R4 P0-4: config-toggle ablation changing epochs=100->1 or tampering config MUST fail!
    cfg_full_b = json.dumps({"epochs": 100, "modules": {"alpha": True, "beta": True}}).encode()
    cfg_bad_b = json.dumps({"epochs": 1, "modules": {"alpha": False, "beta": True}}).encode()
    cfg_good_a = json.dumps({"epochs": 100, "modules": {"alpha": False, "beta": True}}).encode()
    cfg_good_b = json.dumps({"epochs": 100, "modules": {"alpha": True, "beta": False}}).encode()
    for rname, rseed, rval, cfg_b in [
        ("cf_s7", 7, 0.60, cfg_full_b), ("cf_s8", 8, 0.61, cfg_full_b), ("cf_s9", 9, 0.59, cfg_full_b),  # noqa: E501
        ("ca_bad7", 7, 0.90, cfg_bad_b), ("ca_bad8", 8, 0.91, cfg_bad_b), ("ca_bad9", 9, 0.89, cfg_bad_b),  # noqa: E501
        ("cb_ok7", 7, 0.92, cfg_good_b), ("cb_ok8", 8, 0.91, cfg_good_b), ("cb_ok9", 9, 0.93, cfg_good_b),  # noqa: E501
    ]:
        rd = _write_run(
            runs, "chem_proj", rname,
            manifest={
                "repo_path": str(repo), "git_sha": head_sha, "command": "predict yield mae",
                "seed": rseed, "config_path": "cfg.json",
                "config_sha256": hashlib.sha256(cfg_b).hexdigest(),
            },
            rows=_diag_rows(150), slice_metrics={"ood": {"n": 25, "mae": 0.60}},
            final_metrics={"val_mae": rval},
        )
        (rd / "code/seal").mkdir(parents=True)
        (rd / "code/modules").mkdir(parents=True)
        (rd / "code/contract.json").write_bytes(main_c2)
        (rd / "code/seal/train.sha256").write_text("orig\n")
        (rd / "code/modules/alpha.py").write_text("x = 1\n")
        (rd / "code/modules/beta.py").write_text("y = 2\n")
        (rd / "code/cfg.json").write_bytes(cfg_b)
    ab_epochs = tmp_path / "ab_epochs.json"
    ab_epochs.write_text(json.dumps({
        "full_runs": _bound_arm([("cf_s7", 7, 0.60), ("cf_s8", 8, 0.61), ("cf_s9", 9, 0.59)]),
        "minus_module_runs": {
            "alpha": _bound_arm([("ca_bad7", 7, 0.90), ("ca_bad8", 8, 0.91), ("ca_bad9", 9, 0.89)]),
            "beta": _bound_arm([("cb_ok7", 7, 0.92), ("cb_ok8", 8, 0.91), ("cb_ok9", 9, 0.93)]),
        },
    }))
    k_ep = _cli("verdict", "cf_s7", "keep", "--project", "chem_proj", "--reason", "ep", "--ablation-json", str(ab_epochs), env=env)  # noqa: E501
    _req(k_ep.returncode != 0 and "ABLATION_EVIDENCE_MISMATCH" in k_ep.stderr, k_ep.stderr)
    # Tamper cfg.json on disk without updating config_sha256 -> MUST still fail!
    for rname in ("ca_bad7", "ca_bad8", "ca_bad9"):
        (runs / "chem_proj" / rname / "code/cfg.json").write_bytes(cfg_good_a)
    k_ctamp = _cli("verdict", "cf_s7", "keep", "--project", "chem_proj", "--reason", "ct", "--ablation-json", str(ab_epochs), env=env)  # noqa: E501
    _req(k_ctamp.returncode != 0 and "ABLATION_EVIDENCE_MISMATCH" in k_ctamp.stderr, k_ctamp.stderr)

    # (3) R4 P1-4: third-party hardlink on slice_metrics.json (st_nlink=2) MUST fail!
    hl3_src = tmp_path / "third_party_slice.json"
    hl3_src.write_text(json.dumps({"ood": {"n": 25, "mae": 0.60}}))
    r_hl3 = _write_run(
        runs, "chem_proj", "run_hl3",
        manifest={"repo_path": str(repo), "git_sha": head_sha, "command": "predict yield mae"},
        final_metrics={"val_mae": 0.60},
    )
    (r_hl3 / "code/seal").mkdir(parents=True)
    (r_hl3 / "code/contract.json").write_bytes(main_c2)
    (r_hl3 / "code/seal/train.sha256").write_text("orig\n")
    os.link(hl3_src, r_hl3 / "slice_metrics.json")
    k_hl3 = _cli("verdict", "run_hl3", "keep", "--project", "chem_proj", "--reason", "hl3", env=env)
    _req(k_hl3.returncode != 0 and "TARGET_SLICE" in k_hl3.stderr, k_hl3.stderr)

    # (4) R4 P1-9: differing split_manifest_sha256 under same split_manifest_hash MUST fail!
    r_sm_mis = _write_run(
        runs, "chem_proj", "run_sm_mis",
        manifest={
            "repo_path": str(repo), "git_sha": head_sha, "command": "predict yield mae",
            "split_manifest_hash": "fold-one", "split_manifest_sha256": "a" * 64,
        },
        slice_metrics={"ood": {"n": 25, "mae": 0.60}}, final_metrics={"val_mae": 0.60},
    )
    (r_sm_mis / "code/seal").mkdir(parents=True)
    (r_sm_mis / "code/contract.json").write_bytes(main_c2)
    (r_sm_mis / "code/seal/train.sha256").write_text("orig\n")
    k_smm = _cli("verdict", "run_sm_mis", "keep", "--project", "chem_proj", "--reason", "sm", env=env)  # noqa: E501
    _req(k_smm.returncode != 0 and "TARGET_SLICE_FAILED" in k_smm.stderr, k_smm.stderr)

    # (5) R4 P0-5, P1-6, P1-7, P1-8:
    # P0-5: historical run without contract_sha256 bound to git_sha:contract.json
    hist_repo = tmp_path / "hist_repo"
    hist_repo.mkdir()
    _git(hist_repo, "init", "-b", "main")
    _git(hist_repo, "config", "user.email", "t@e.com")
    _git(hist_repo, "config", "user.name", "T")
    (hist_repo / "readme.txt").write_text("hi\n")
    _git(hist_repo, "add", ".")
    _git(hist_repo, "commit", "-m", "main without contract")
    _git(hist_repo, "checkout", "-b", "feat/exp")
    hc = {
        "claim_id": "C-H", "core_e2e_goal": "h goal", "domain_redlines": [],
        "min_clusters": 5, "alpha": 0.05, "locked": True, "passes": False,
        "target_slices": [{"name": "s", "metric": "mae", "direction": "lower", "min_delta": 0.0, "min_n": 10}],  # noqa: E501
    }
    (hist_repo / "contract.json").write_text(json.dumps(hc))
    _git(hist_repo, "add", "contract.json")
    _git(hist_repo, "commit", "-m", "branch contract with target_slices")
    hist_sha = _git(hist_repo, "rev-parse", "HEAD").stdout.strip()
    hist_snap = tmp_path / "hist_snap"
    hist_snap.mkdir()
    (hist_snap / "contract.json").write_text(json.dumps({k: v for k, v in hc.items() if k != "target_slices"}))  # noqa: E501
    with pytest.raises(ValueError, match="CONTRACT_TAMPERED"):
        validate_contract_gate(
            hist_snap, claim="C-H", command="h goal", trunk_repo=hist_repo,
            manifest={"repo_path": str(hist_repo), "git_sha": hist_sha},
        )

    # P1-6: custom GIT_REPLACE_REF_BASE blocked on very first creation!
    crep_repo = tmp_path / "crep_repo"
    os.environ["EXPKIT_RECORDS_ROOT"] = str(records)
    os.environ["EXPKIT_RUNS_ROOT"] = str(runs)
    try:
        init_project("crep_proj", crep_repo)
    finally:
        if prev_env[0] is not None:
            os.environ["EXPKIT_RECORDS_ROOT"] = prev_env[0]
        if prev_env[1] is not None:
            os.environ["EXPKIT_RUNS_ROOT"] = prev_env[1]
    _git(crep_repo, "config", "user.name", "T")
    _git(crep_repo, "config", "user.email", "t@e.com")
    c_old = _git(crep_repo, "rev-parse", "HEAD").stdout.strip()
    c_alt = _git(crep_repo, "commit-tree", _git(crep_repo, "write-tree").stdout.strip(), "-p", c_old, "-m", "a").stdout.strip()  # noqa: E501
    crep_res = _git(
        crep_repo, "replace", c_old, c_alt, env={**env, "GIT_REPLACE_REF_BASE": "refs/myrep/"}
    )
    _req(crep_res.returncode != 0 and "BLOCKED" in crep_res.stderr, crep_res.stderr)

    # P1-7: invalid trunk field type (locked="wrong") MUST fail closed!
    bad_t_repo = tmp_path / "bad_trunk_type"
    bad_t_repo.mkdir()
    _git(bad_t_repo, "init", "-b", "main")
    _git(bad_t_repo, "config", "user.email", "t@e.com")
    _git(bad_t_repo, "config", "user.name", "T")
    (bad_t_repo / "contract.json").write_text(json.dumps({**hc, "locked": "wrong"}))
    _git(bad_t_repo, "add", "contract.json")
    _git(bad_t_repo, "commit", "-m", "bad trunk")
    with pytest.raises(ValueError, match="CONTRACT_INVALID"):
        validate_contract_gate(bad_t_repo, claim="C-H", command="h goal")

    # P1-8: symlink ancestor ABOVE repo_path rejected by validate_contract_gate for data_manifest!
    sym_above = tmp_path / "sym_above_dm"
    sym_above.symlink_to(dm_run, target_is_directory=True)
    with pytest.raises(ValueError, match="CONTRACT_TAMPERED"):
        validate_contract_gate(
            sym_above / "code", claim="C-DM", command="seal test",
            trunk_repo=dm_repo, verify_manifest_data=True,
        )

    # P1-10: Unicode project name (e.g. '化学') remains backward compatible!
    uni_run = _write_run(
        runs, "化学", "uni_r1",
        manifest={"claim_id": "C-LEG", "core_e2e_goal": "legacy goal", "command": "legacy goal"},
        final_metrics={"val_mae": 0.4},
    )
    (uni_run / "code").mkdir()
    (records / "化学").mkdir(parents=True, exist_ok=True)
    (records / "化学/project.toml").write_text('require_audit = false\n')
    k_uni = _cli("verdict", "uni_r1", "keep", "--project", "化学", "--reason", "ok", env=env)
    _req(k_uni.returncode == 0, k_uni.stderr)

    # R5 P0-A: file-removal ablation with tampered/missing config OR full_runs seed2 epochs=1
    # MUST ALL FAIL!
    fc_cfg = json.dumps({"epochs": 100}).encode()
    fc_bad = json.dumps({"epochs": 1}).encode()
    fc_sha = hashlib.sha256(fc_cfg).hexdigest()
    for rname, rseed, rval, rmods, rsha, rcfg in [
        ("fr_s7", 7, 0.60, ("alpha", "beta"), head_sha, fc_cfg),
        ("fr_s8", 8, 0.61, ("alpha", "beta"), head_sha, fc_cfg),
        ("fr_s9", 9, 0.59, ("alpha", "beta"), head_sha, fc_cfg),
        ("fma_7", 7, 0.90, ("beta",), alt_sha_a, fc_cfg),
        ("fma_8", 8, 0.91, ("beta",), alt_sha_a, fc_cfg),
        ("fma_9", 9, 0.89, ("beta",), alt_sha_a, fc_cfg),
        ("fmb_7", 7, 0.92, ("alpha",), alt_sha_b, fc_cfg),
        ("fmb_8", 8, 0.91, ("alpha",), alt_sha_b, fc_cfg),
        ("fmb_9", 9, 0.93, ("alpha",), alt_sha_b, fc_cfg),
    ]:
        rd = _write_run(
            runs, "chem_proj", rname,
            manifest={
                "repo_path": str(repo), "git_sha": rsha, "command": "predict yield mae",
                "seed": rseed, "config_path": "cfg.json", "config_sha256": fc_sha,
            },
            rows=_diag_rows(150), slice_metrics={"ood": {"n": 25, "mae": 0.60}},
            final_metrics={"val_mae": rval},
        )
        (rd / "code/seal").mkdir(parents=True)
        (rd / "code/modules").mkdir(parents=True)
        (rd / "code/contract.json").write_bytes(main_c2)
        (rd / "code/seal/train.sha256").write_text("orig\n")
        for m in rmods:
            (rd / f"code/modules/{m}.py").write_text("x = 1\n" if m == "alpha" else "y = 2\n")
        (rd / "code/cfg.json").write_bytes(rcfg)
    ab_fr = tmp_path / "ab_fr.json"
    ab_fr.write_text(json.dumps({
        "full_runs": _bound_arm([("fr_s7", 7, 0.60), ("fr_s8", 8, 0.61), ("fr_s9", 9, 0.59)]),
        "minus_module_runs": {
            "alpha": _bound_arm([("fma_7", 7, 0.90), ("fma_8", 8, 0.91), ("fma_9", 9, 0.89)]),
            "beta": _bound_arm([("fmb_7", 7, 0.92), ("fmb_8", 8, 0.91), ("fmb_9", 9, 0.93)]),
        },
    }))
    # (a) Tamper fma_7 cfg on disk keeping old hash -> FAIL
    (runs / "chem_proj/fma_7/code/cfg.json").write_bytes(fc_bad)
    k_fr1 = _cli("verdict", "fr_s7", "keep", "--project", "chem_proj", "--reason", "t1", "--ablation-json", str(ab_fr), env=env)  # noqa: E501
    _req(k_fr1.returncode != 0 and "ABLATION_EVIDENCE_MISMATCH" in k_fr1.stderr, k_fr1.stderr)
    # (b) Delete fma_7 cfg completely -> FAIL
    (runs / "chem_proj/fma_7/code/cfg.json").unlink()
    k_fr2 = _cli("verdict", "fr_s7", "keep", "--project", "chem_proj", "--reason", "t2", "--ablation-json", str(ab_fr), env=env)  # noqa: E501
    _req(k_fr2.returncode != 0 and "ABLATION_EVIDENCE_MISMATCH" in k_fr2.stderr, k_fr2.stderr)
    (runs / "chem_proj/fma_7/code/cfg.json").write_bytes(fc_cfg)
    # (c) Full model seed 2 (fr_s8) changes epochs=1 with updated hash -> FAIL
    (runs / "chem_proj/fr_s8/code/cfg.json").write_bytes(fc_bad)
    mf_s8 = json.loads((runs / "chem_proj/fr_s8/manifest.json").read_text())
    mf_s8["config_sha256"] = hashlib.sha256(fc_bad).hexdigest()
    (runs / "chem_proj/fr_s8/manifest.json").write_text(json.dumps(mf_s8))
    k_fr3 = _cli("verdict", "fr_s7", "keep", "--project", "chem_proj", "--reason", "t3", "--ablation-json", str(ab_fr), env=env)  # noqa: E501
    _req(k_fr3.returncode != 0 and "ABLATION_EVIDENCE_MISMATCH" in k_fr3.stderr, k_fr3.stderr)

    # R5 P1-4: unlocked trunk contract with invalid target_slices MUST fail closed!
    unl_bad = tmp_path / "unl_bad_trunk"
    unl_bad.mkdir()
    _git(unl_bad, "init", "-b", "main")
    _git(unl_bad, "config", "user.email", "t@e.com")
    _git(unl_bad, "config", "user.name", "T")
    (unl_bad / "contract.json").write_text(json.dumps({**hc, "locked": False, "target_slices": "wrong"}))  # noqa: E501
    _git(unl_bad, "add", "contract.json")
    _git(unl_bad, "commit", "-m", "unlocked bad ts")
    _git(unl_bad, "checkout", "-b", "feat/valid")
    (unl_bad / "contract.json").write_text(json.dumps(hc))
    _git(unl_bad, "add", "contract.json")
    _git(unl_bad, "commit", "-m", "valid branch")
    with pytest.raises(ValueError, match="CONTRACT_INVALID"):
        validate_contract_gate(unl_bad, claim="C-H", command="h goal")

    # R5 P1-2: historical archived snapshot without repo_path (retaining 40-char git_sha) passes!
    arch_run = _write_run(
        runs, "leg_proj", "arch_r1",
        manifest={
            "claim_id": "C-LEG", "core_e2e_goal": "legacy goal", "git_sha": "1" * 40,
            "command": "legacy goal", "diff_vs_base": {"added_lines": 10, "deleted_lines": 0},
        },
        final_metrics={"val_mae": 0.4},
    )
    (arch_run / "code").mkdir()
    (arch_run / "code/contract.json").write_text(json.dumps({
        "claim_id": "C-LEG", "core_e2e_goal": "legacy goal", "domain_redlines": [],
        "min_clusters": 5, "alpha": 0.05, "locked": True, "passes": False,
    }))
    (records / "leg_proj").mkdir(parents=True, exist_ok=True)
    (records / "leg_proj/project.toml").write_text('require_audit = false\n')
    k_arch = _cli(
        "verdict", "arch_r1", "keep", "--project", "leg_proj", "--reason", "arch", env=env
    )
    _req(k_arch.returncode == 0, k_arch.stderr)

    # R5 P1-3: strict_simplicity (no target_slices) rejects hardlinked baseline manifest.json!
    _write_run(runs, "leg_proj", "leg_b1", final_metrics={"val_mae": 0.5})
    (records / "leg_proj/project.toml").write_text(
        'primary_metric = "val_mae"\nhigher_is_better = false\nrequire_audit = false\n'
        'baseline_runs = ["leg_b1"]\n'
    )
    hl_base_link = tmp_path / "hl_base_manifest.json"
    os.link(runs / "leg_proj/leg_b1/manifest.json", hl_base_link)
    k_ss_hl = _cli(
        "verdict", "arch_r1", "keep", "--project", "leg_proj", "--reason", "shl",
        "--strict-simplicity", env=env,
    )
    _req(
        k_ss_hl.returncode != 0
        and "SIMPLICITY_EVIDENCE_MISSING" in k_ss_hl.stderr
        and "hardlink disallowed" in k_ss_hl.stderr,
        k_ss_hl.stderr,
    )
    hl_base_link.unlink()

    # R3 P1-08: Backward compat — legacy v2.1/v2.2 contract (no ablation_policy) with 2 modules
    # still passes verdict keep without --ablation-json!
    leg_repo = tmp_path / "leg_repo"
    leg_repo.mkdir()
    _git(leg_repo, "init", "-b", "main")
    _git(leg_repo, "config", "user.email", "t@e.com")
    _git(leg_repo, "config", "user.name", "T")
    leg_c = {
        "claim_id": "C-LEG", "core_e2e_goal": "legacy goal", "domain_redlines": [],
        "min_clusters": 5, "alpha": 0.05, "locked": True, "passes": False,
    }
    (leg_repo / "contract.json").write_text(json.dumps(leg_c))
    _git(leg_repo, "add", "contract.json")
    _git(leg_repo, "commit", "-m", "legacy contract")
    leg_sha = _git(leg_repo, "rev-parse", "HEAD").stdout.strip()
    leg_run = _write_run(
        runs, "leg_proj", "leg_r1",
        manifest={"claim_id": "C-LEG", "core_e2e_goal": "legacy goal", "repo_path": str(leg_repo), "git_sha": leg_sha, "command": "legacy goal"},  # noqa: E501
        final_metrics={"val_mae": 0.5},
    )
    (leg_run / "code/modules").mkdir(parents=True)
    (leg_run / "code/contract.json").write_bytes((leg_repo / "contract.json").read_bytes())
    (leg_run / "code/modules/m1.py").write_text("a = 1\n")
    (leg_run / "code/modules/m2.py").write_text("b = 2\n")
    (records / "leg_proj").mkdir(parents=True, exist_ok=True)
    (records / "leg_proj/project.toml").write_text('require_audit = false\n')
    k_leg = _cli("verdict", "leg_r1", "keep", "--project", "leg_proj", "--reason", "v2.1 ok", env=env)  # noqa: E501
    _req(k_leg.returncode == 0, k_leg.stderr)

    # Missing higher_is_better in project.toml rejected
    (records / "chem_proj/project.toml").write_text(
        'primary_metric = "val_mae"\nrequire_audit = false\nbaseline_runs = ["base1"]\n'
    )
    k_no_hib = _cli(
        "verdict", "run_mods", "keep", "--project", "chem_proj", "--reason", "h",
        "--ablation-json", str(ab_good), env=env,
    )
    _req(k_no_hib.returncode != 0 and "TARGET_SLICE_FAILED" in k_no_hib.stderr, k_no_hib.stderr)


def test_r6_runtime_config_fingerprint_and_module_discovery(tmp_path):
    # R6 P0-2 & R12 P1-3:
    # - v2.1/v2.2 novelty-gate hyp_fingerprint preserves exact v2.1 runtime stripping so legacy
    #   discard ledgers keep matching across upgrades.
    # - v2.3 ablation config normalizer strictly preserves runtime.epochs in JSON and YAML!
    from expkit._strict_io import canonicalize_cfg_bytes
    from expkit.v2_memory import compute_hyp_fingerprint

    _benign = frozenset(
        {"seed", "num_workers", "output_dir", "run_dir", "python", "device", "timestamp", "host"}
    )
    _req(
        canonicalize_cfg_bytes({"runtime": {"epochs": 100}}, _benign)
        != canonicalize_cfg_bytes({"runtime": {"epochs": 1}}, _benign),
        "ablation canonicalizer collapsed JSON runtime.epochs",
    )
    # Benign leaf runtime.host and seed still collapse identically
    _req(
        compute_hyp_fingerprint("d", json.dumps({"seed": 1, "runtime": {"host": "a"}, "lr": 0.1}))
        == compute_hyp_fingerprint(
            "d", json.dumps({"seed": 2, "runtime": {"host": "b"}, "lr": 0.1})
        ),
        "benign runtime.host/seed should still match",
    )
    # R7 P1-2, R8 P1-2/P2-1: v2.3 strict ablation normalizer preserves nested YAML/JSON keys,
    # YAML block-scalar chomping ('end' vs 'end\n'), quoted '#' before direct train.device,
    # and bool vs string YAML keys
    from expkit._strict_io import normalize_yaml_text_cfg

    _req(
        normalize_yaml_text_cfg("train:\n  optimizer:\n    device: cuda\n", _benign)
        != normalize_yaml_text_cfg("train:\n  optimizer:\n    device: cpu\n", _benign),
        "ablation YAML nested train.optimizer.device was collapsed",
    )
    _req(
        normalize_yaml_text_cfg("train:\n  train:\n    device: cuda\n", _benign)
        != normalize_yaml_text_cfg("train:\n  train:\n    device: cpu\n", _benign),
        "ablation YAML nested train.train.device was collapsed",
    )
    _req(
        canonicalize_cfg_bytes({"train": {"train": {"device": "cuda"}}}, _benign)
        != canonicalize_cfg_bytes({"train": {"train": {"device": "cpu"}}}, _benign),
        "ablation JSON nested train.train.device was collapsed",
    )
    _req(
        normalize_yaml_text_cfg("train:\n  device: cuda\n  epochs: 10\n", _benign)
        == normalize_yaml_text_cfg("train:\n  device: cpu\n  epochs: 10\n", _benign),
        "ablation direct train.device leaf should still collapse",
    )
    _req(
        normalize_yaml_text_cfg("recipe: |\n  end", _benign)
        != normalize_yaml_text_cfg("recipe: |\n  end\n", _benign),
        "ablation YAML block-scalar trailing newline difference was collapsed",
    )
    q_cpu = 'metadata: {note: "x # harmless"}\ntrain:\n  device: cpu\n'
    q_cuda = 'metadata: {note: "x # harmless"}\ntrain:\n  device: cuda\n'
    _req(
        normalize_yaml_text_cfg(q_cpu, _benign) == normalize_yaml_text_cfg(q_cuda, _benign),
        "ablation quoted '#' broke benign train.device normalization",
    )
    _req(
        normalize_yaml_text_cfg("a: {true: 9}\n", _benign)
        != normalize_yaml_text_cfg('a: {"true": 9}\n', _benign),
        "ablation YAML bool key collided with string key",
    )
    if not IS_WINDOWS:
        from expkit.ledger import _normalize_ablation_text_cfg

        _req(
            _normalize_ablation_text_cfg("recipe: |\n  end")
            != _normalize_ablation_text_cfg("recipe: |\n  end\n"),
            "ablation normalizer collapsed block-scalar trailing newline",
        )
        _req(
            _normalize_ablation_text_cfg(q_cpu) == _normalize_ablation_text_cfg(q_cuda),
            "ablation normalizer failed on quoted '#' before train.device",
        )
    # R9 P1-3 & R10 P1-2: exact v2.1/v2.2 JSON hyp_fingerprint backward compatibility
    expected_v21_fp = hashlib.sha256(b"diff-sig\0" + b'{"lr":0.1}').hexdigest()[:16]
    _req(
        compute_hyp_fingerprint("diff-sig", json.dumps({"lr": 0.1, "seed": 1})) == expected_v21_fp,
        "v2.1 JSON hyp_fingerprint backward compatibility broken",
    )
    _req(
        compute_hyp_fingerprint(
            "diff-sig", json.dumps({"lr": 0.1, "runtime": {"host": "fixture"}})
        )
        == expected_v21_fp,
        "v2.1 benign runtime dict hyp_fingerprint backward compatibility broken",
    )
    _req(
        compute_hyp_fingerprint("diff-sig", json.dumps({"lr": 0.1, "runtime": ["x"]}))
        == expected_v21_fp,
        "v2.1 list-valued runtime hyp_fingerprint backward compatibility broken",
    )
    _req(
        compute_hyp_fingerprint("diff-sig", json.dumps({"lr": 0.1, "runtime": {"epochs": 100}}))
        == expected_v21_fp,
        "v2.1 runtime.epochs hyp_fingerprint backward compatibility broken",
    )
    # R13 P1-2: exact v2.1/v2.2 compatibility for train.runtime and list-valued seed
    _req(
        compute_hyp_fingerprint(
            "diff-sig", json.dumps({"lr": 0.1, "train": {"runtime": "fixture"}})
        )
        == hashlib.sha256(b"diff-sig\0" + b'{"lr":0.1,"train":{}}').hexdigest()[:16],
        "v2.1 train.runtime hyp_fingerprint backward compatibility broken",
    )
    _req(
        compute_hyp_fingerprint("diff-sig", json.dumps({"lr": 0.1, "seed": [7, 8]}))
        == expected_v21_fp,
        "v2.1 list-valued seed hyp_fingerprint backward compatibility broken",
    )
    # R14 P1-1: exact v2.1/v2.2 compatibility for TOML inf and JSON 1e400
    expected_inf_fp = hashlib.sha256(
        b"diff-sig\0" + b'{"lr":0.1,"upper_bound":Infinity}'
    ).hexdigest()[:16]
    _req(
        compute_hyp_fingerprint("diff-sig", b"upper_bound = inf\nlr=0.1\n") == expected_inf_fp,
        "v2.1 TOML inf hyp_fingerprint backward compatibility broken",
    )
    _req(
        compute_hyp_fingerprint("diff-sig", b'{"upper_bound":1e400,"lr":0.1}') == expected_inf_fp,
        "v2.1 JSON 1e400 hyp_fingerprint backward compatibility broken",
    )
    # R15 P1-1 & R16 P1-1: UTF-8 BOM configs (no trailing LF, LF, CRLF) match exact v2.1 hashes
    bom_json = bytes.fromhex("efbbbf") + b'{"lr":0.1, "seed":1}'
    exp_bom_fp = hashlib.sha256(b"diff-sig\0" + bom_json).hexdigest()[:16]
    _req(
        compute_hyp_fingerprint("diff-sig", bom_json) == exp_bom_fp
        and compute_hyp_fingerprint("diff-sig", bom_json + b"\n") == exp_bom_fp
        and compute_hyp_fingerprint("diff-sig", bom_json + b"\r\n") == exp_bom_fp,
        "v2.1 UTF-8 BOM JSON (LF/CRLF) hyp_fingerprint backward compatibility broken",
    )
    bom_multi = bytes.fromhex("efbbbf") + b'{\r\n  "lr": 0.1,\r\n  "seed": 1\r\n}\r\n'
    bom_multi_norm = "\n".join(bom_multi.decode("utf-8").splitlines()).encode("utf-8")
    _req(
        compute_hyp_fingerprint("diff-sig", bom_multi)
        == hashlib.sha256(b"diff-sig\0" + bom_multi_norm).hexdigest()[:16],
        "v2.1 multiline UTF-8 BOM CRLF hyp_fingerprint backward compatibility broken",
    )
    # R17 P1-1: exact v2.1/v2.2 compatibility for ordinary YAML configs (7cf3dbe208439e14)
    legacy_yaml = b"lr: 0.1\nseed: 7\nmodel:\n  width: 64\n"
    _req(
        compute_hyp_fingerprint("diff-sig", legacy_yaml)
        == hashlib.sha256(b"diff-sig\0" + b"lr: 0.1\nmodel:\n  width: 64").hexdigest()[:16],
        "v2.1 legacy YAML hyp_fingerprint backward compatibility broken",
    )
    # R10 P2-1: YAML bool key {true: 9} MUST NOT collide with string key {"true": 9}
    _req(
        compute_hyp_fingerprint("diff-sig", "a: {true: 9}\n")
        != compute_hyp_fingerprint("diff-sig", 'a: {"true": 9}\n'),
        "YAML bool key collided with string key in compute_hyp_fingerprint",
    )
    # R9 P2-1 & R10 P1-4: strict YAML loader rejects cross-type merge, !!set, and inline merge dups
    if not IS_WINDOWS:
        from expkit._strict_io import parse_yaml_strict

        with pytest.raises(ValueError, match="colliding YAML key"):
            parse_yaml_strict("defaults: &base\n  true: one\nmerged:\n  <<: *base\n  1: two\n")
        with pytest.raises(ValueError, match="duplicate YAML key"):
            parse_yaml_strict("settings: !!set {true: null, 1: null}\n")
        with pytest.raises(ValueError, match="duplicate YAML key"):
            parse_yaml_strict("<<: {epochs: 99, epochs: 10}\n")
        # R11 P1-2 & R12 P1-2: reusing merged anchors (standalone or inline) MUST succeed!
        reused = parse_yaml_strict(
            "defaults: &d {<<: {epochs: 90}, epochs: 10}\njob: {<<: *d}\n"
        )
        _req(
            reused == {"defaults": {"epochs": 10}, "job": {"epochs": 10}},
            f"valid reused merged anchor failed: {reused}",
        )
        inline_reused = parse_yaml_strict(
            "job: {<<: &d {<<: {epochs: 90}, epochs: 10}}\nnext_job: {<<: *d}\n"
        )
        _req(
            inline_reused == {"job": {"epochs": 10}, "next_job": {"epochs": 10}},
            f"valid inline reused merged anchor failed: {inline_reused}",
        )
        _req(
            _normalize_ablation_text_cfg("runtime: {epochs: 100}\n")
            != _normalize_ablation_text_cfg("runtime: {epochs: 1}\n"),
            "ablation YAML normalizer collapsed runtime.epochs",
        )
        # R11 P1-1 & R12 P1-1: '--', '--label=--seed=', and quoted '--seed' MUST NOT mask seed!
        from expkit.ledger import _normalize_ablation_command

        a_dd = [
            _normalize_ablation_command(
                tmp_path / "arm", {"seed": s, "command": ["train.py", "--", "--seed", str(s)]},
                "cfg.yaml", "r11",
            )
            for s in (17, 29)
        ]
        b_lbl = [
            _normalize_ablation_command(
                tmp_path / "arm", {"seed": s, "command": f"train.py --label=--seed={s}"},
                "cfg.yaml", "r11",
            )
            for s in (17, 29)
        ]
        c_quoted = [
            _normalize_ablation_command(
                tmp_path / "arm",
                {"seed": s, "command": f"train.py --label 'label --seed {s} tail'"},
                "cfg.yaml", "r12",
            )
            for s in (17, 29)
        ]
        # R13 P1-1: --label='label --seed <seed> tail' MUST NOT mask seed inside quoted value!
        d_qeq = [
            _normalize_ablation_command(
                tmp_path / "arm",
                {"seed": s, "command": f"train.py --label='label --seed {s} tail' --seed {s}"},
                "cfg.yaml", "r13",
            )
            for s in (7, 8)
        ]
        _req(a_dd[0] != a_dd[1], f"'-- --seed' was masked: {a_dd}")
        _req(b_lbl[0] != b_lbl[1], f"'--label=--seed=' was masked: {b_lbl}")
        _req(c_quoted[0] != c_quoted[1], f"quoted '--seed' inside label was masked: {c_quoted}")
        _req(d_qeq[0] != d_qeq[1], f"--label='... --seed ...' was masked: {d_qeq}")
        # R12 P1-4: contract ablation_policy.min_modules=3 MUST be rejected (cannot skip 2-mod)!
        from expkit.contract import validate_contract_gate

        bad_mm_dir = tmp_path / "bad_mm_contract"
        bad_mm_dir.mkdir()
        (bad_mm_dir / "contract.json").write_text(
            json.dumps(
                {
                    "claim_id": "C",
                    "core_e2e_goal": "goal",
                    "domain_redlines": [],
                    "min_clusters": 5,
                    "alpha": 0.05,
                    "locked": True,
                    "passes": False,
                    "ablation_policy": {"min_modules": 3},
                }
            )
        )
        with pytest.raises(ValueError, match="CONTRACT_INVALID"):
            validate_contract_gate(bad_mm_dir, claim="C", command="goal")
    if not IS_WINDOWS:
        from expkit.ledger import _discover_candidate_modules

        # P1-1: deleted module in diff_vs_base.changed_files MUST NOT be re-added when code/ exists
        rdir = tmp_path / "run_del"
        (rdir / "code/modules").mkdir(parents=True)
        (rdir / "code/modules/beta.py").write_text("x = 1\n")
        mf = {"diff_vs_base": {"changed_files": ["modules/alpha.py"]}}
        _req(_discover_candidate_modules(rdir, mf) == ["beta"], "deleted alpha was re-added")


@pytest.mark.skipif(IS_WINDOWS, reason="POSIX expkit CLI/launch integration test")
def test_r6_cli_ablation_simplicity_contract_and_launch_regressions(tmp_path, monkeypatch):
    from test_launch import make_repo, options

    from expkit.launch import launch

    runs = tmp_path / "runs"
    records = tmp_path / "records"
    env = {
        **os.environ,
        "EXPKIT_RUNS_ROOT": str(runs),
        "EXPKIT_RECORDS_ROOT": str(records),
        "EXPKIT_AGENT": "0",
    }

    def _conf(proj, extra=""):
        pdir = records / proj
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "project.toml").write_text(
            'primary_metric = "val_mae"\nhigher_is_better = false\nrequire_audit = false\n'
            + extra
        )

    def _run_ab(case, kind, target_rid, change):
        proj = f"ab_{case}"
        _conf(proj, "[ablation]\nmin_modules = 2\n")
        full, minus = [], {"alpha": [], "beta": []}
        for grp, bucket, center in [
            ("full", full, 0.6),
            ("alpha", minus["alpha"], 0.90),
            ("beta", minus["beta"], 0.92),
        ]:
            for seed, delta in [(7, 0.0), (8, 0.01), (9, -0.01)]:
                rid = f"{grp}{seed}"
                is_tgt = rid == target_rid
                mods = ["alpha", "beta"]
                cfg = {"epochs": 100}
                if kind == "toggle":
                    cfg["modules"] = {m: m != grp for m in mods}
                elif grp != "full":
                    mods.remove(grp)
                if kind == "none":
                    mods = []
                if change == "nested":
                    cfg = {"runtime": {"epochs": 100}}
                    if kind == "toggle":
                        cfg["modules"] = {m: m != grp for m in ["alpha", "beta"]}
                raw = b"runtime: {epochs: 100}\n" if change == "flow" else json.dumps(cfg).encode()
                rel = "cfg.yaml" if change == "flow" else "cfg.json"
                gsha = (
                    "1" if grp == "full" or kind == "toggle" else ("2" if grp == "alpha" else "3")
                ) * 40
                mf = {
                    "seed": seed,
                    "config_path": rel,
                    "config_sha256": hashlib.sha256(raw).hexdigest(),
                    "git_sha": gsha,
                }
                if is_tgt:
                    if change in ("tamper", "epoch", "nested", "flow", "redirect"):
                        raw = raw.replace(b"100", b"1")
                    if change in ("epoch", "nested", "flow"):
                        mf["config_sha256"] = hashlib.sha256(raw).hexdigest()
                    if change == "nohash":
                        mf.pop("config_sha256")
                    if change == "redirect":
                        mf["config_path"] = "../copy.json"
                        (runs / proj / rid).mkdir(parents=True, exist_ok=True)
                        (runs / proj / rid / "copy.json").write_text('{"epochs": 100}')
                rd = _write_run(runs, proj, rid, manifest=mf, final_metrics={"val_mae": center + delta})  # noqa: E501
                (rd / "code/modules").mkdir(parents=True, exist_ok=True)
                for m in mods:
                    (rd / f"code/modules/{m}.py").write_text("x = 1\n")
                if not (is_tgt and change == "missing"):
                    (rd / "code" / rel).write_bytes(raw)
                bucket.append({
                    "run_id": rid,
                    "seed": seed,
                    "val_error": center + delta,
                    "tuning_trials": 2,
                    "search_space_id": "grid",
                    "selected_on": "val",
                })
        ab_file = tmp_path / f"{case}.json"
        ab_file.write_text(json.dumps({"full_runs": full, "minus_module_runs": minus}))
        res = _cli(
            "verdict", "full7", "keep", "--project", proj, "--reason", "r6",
            "--ablation-json", str(ab_file), env=env,
        )
        return res, (records / proj / "verdicts.jsonl").exists()

    # P0-1 & P0-2: all 10 extended negative ablation cases MUST fail with 0 verdicts written
    for kind, rid, change in [
        ("none", "alpha7", "missing"),
        ("none", "alpha7", "tamper"),
        ("none", "alpha7", "epoch"),
        ("files", "full8", "nohash"),
        ("files", "alpha7", "nohash"),
        ("files", "full8", "nested"),
        ("files", "alpha7", "nested"),
        ("toggle", "beta9", "nested"),
        ("files", "alpha7", "flow"),
        ("files", "alpha7", "redirect"),
    ]:
        res, persisted = _run_ab(f"{kind}_{rid}_{change}", kind, rid, change)
        _req(
            res.returncode == 1 and "ABLATION_EVIDENCE_MISMATCH" in res.stderr and not persisted,
            f"{kind}/{rid}/{change}: rc={res.returncode} err={res.stderr}",
        )

    # P1-2: multi-baseline strict-simplicity rejects hardlinked final_metrics (no denominator drop)
    _conf("simp_multi", 'baseline_runs = ["strong", "weak"]\ndelta = 0.05\n')
    for rid, val in [("strong", 0.1), ("weak", 0.9), ("cand", 0.5)]:
        _write_run(
            runs, "simp_multi", rid,
            manifest={"diff_vs_base": {"added_lines": 100, "deleted_lines": 0}},
            final_metrics={"val_mae": val},
        )
    hl_fm = tmp_path / "extra_strong_fm.json"
    os.link(runs / "simp_multi/strong/final_metrics.json", hl_fm)
    res_hl = _cli(
        "verdict", "cand", "keep", "--project", "simp_multi", "--reason", "r6",
        "--strict-simplicity", env=env,
    )
    hl_fm.unlink()
    _req(
        res_hl.returncode == 1
        and "SIMPLICITY_EVIDENCE_MISSING" in res_hl.stderr
        and not (records / "simp_multi/verdicts.jsonl").exists(),
        res_hl.stderr,
    )

    # P1-3 & P1-4: outer-git archive passes; non-git repo_path with bad/null SHA fails
    legacy_c = {
        "claim_id": "C",
        "core_e2e_goal": "legacy goal",
        "domain_redlines": [],
        "min_clusters": 5,
        "alpha": 0.05,
        "locked": True,
        "passes": False,
    }
    _conf("arch_proj")
    for rid, extra_mf, expect_rc in [
        ("nested_git_arch", {}, 0),
        ("bad_sha_nongit", {"repo_path": str(tmp_path), "git_sha": "bad"}, 1),
        ("null_sha_nongit", {"repo_path": str(tmp_path), "git_sha": None}, 1),
        ("missing_sha_nongit", {"repo_path": str(tmp_path)}, 1),
    ]:
        base_mf = {"claim_id": "C", "command": "legacy goal", **extra_mf}
        if rid != "missing_sha_nongit":
            base_mf.setdefault("git_sha", "1" * 40)
        rd = _write_run(runs, "arch_proj", rid, manifest=base_mf, final_metrics={"val_mae": 0.5})
        (rd / "code").mkdir(parents=True, exist_ok=True)
        (rd / "code/contract.json").write_text(json.dumps(legacy_c))
        if rid == "nested_git_arch":
            _git(rd, "init", "-b", "main")
        r_arch = _cli("verdict", rid, "keep", "--project", "arch_proj", "--reason", "r6", env=env)
        _req(
            r_arch.returncode == expect_rc
            and (expect_rc == 0 or "CONTRACT_TAMPERED" in r_arch.stderr),
            f"{rid}: rc={r_arch.returncode} err={r_arch.stderr}",
        )

    # P1-5: legacy contract with frozen_paths stays 37 keys; ablation_policy adds contract_sha256
    monkeypatch.setenv("EXPKIT_RECORDS_ROOT", str(records))
    monkeypatch.setenv("EXPKIT_AGENT", "0")
    old_cwd = Path.cwd()
    try:
        for mode, extra_c, expect_sha in [
            ("frozen_only", {"frozen_paths": ["contract.json"]}, False),
            ("with_ablation", {"ablation_policy": {"min_seeds": 3}}, True),
        ]:
            l_parent = tmp_path / f"launch_{mode}"
            l_parent.mkdir()
            rdir_repo = make_repo(l_parent)
            c_raw = json.dumps({**legacy_c, **extra_c}).encode()
            (rdir_repo / "contract.json").write_bytes(c_raw)
            _git(rdir_repo, "add", "contract.json")
            _git(rdir_repo, "commit", "-m", mode)
            os.chdir(rdir_repo)
            l_runs = tmp_path / f"lruns_{mode}"
            monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(l_runs))
            opt = options(rdir_repo, l_runs)
            opt.project = f"lp_{mode}"
            opt.claim = "C"
            opt.stage = "confirmatory"
            opt.command = [*opt.command, "legacy goal"]
            launch(opt)
            mf_l = json.loads(next((l_runs / opt.project).glob("*/manifest.json")).read_text())
            _req(
                ("contract_sha256" in mf_l) is expect_sha,
                f"{mode}: keys={len(mf_l)} has_sha={'contract_sha256' in mf_l}",
            )
            _req(len(mf_l) == (38 if expect_sha else 37), f"{mode}: len={len(mf_l)}")

        # P1-1 end-to-end: real launch with base=main after git rm modules/alpha.py passes keep!
        monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs))
        rm_parent = tmp_path / "rm_repo"
        rm_parent.mkdir()
        rm_repo = make_repo(rm_parent)
        (rm_repo / "modules").mkdir()
        for m in ("alpha", "beta"):
            (rm_repo / f"modules/{m}.py").write_text("x = 1\n")
        (rm_repo / "train.py").write_text(
            "import json, os, pathlib\n"
            "mods = sorted(p.stem for p in pathlib.Path('modules').glob('*.py'))\n"
            "val = {('alpha', 'beta'): 0.6, ('beta',): 0.9, ('alpha',): 0.92}[tuple(mods)]"
            " + (int(os.environ['EXPKIT_SEED']) - 8) * 0.01\n"
            "(pathlib.Path(os.environ['EXPKIT_RUN_DIR']) / 'final_metrics.json')"
            ".write_text(json.dumps({'val_mae': val}))\n"
        )
        _git(rm_repo, "add", ".")
        _git(rm_repo, "commit", "-m", "add modules")
        for m in ("alpha", "beta"):
            _git(rm_repo, "checkout", "-b", f"feat/minus_{m}", "main")
            _git(rm_repo, "rm", f"modules/{m}.py")
            _git(rm_repo, "commit", "-m", f"rm {m}")
        os.chdir(rm_repo)
        _conf("main_base_ab", "[ablation]\nmin_modules = 2\n")
        full_e, minus_e = [], {"alpha": [], "beta": []}
        for grp, bucket in [("main", full_e), ("alpha", minus_e["alpha"]), ("beta", minus_e["beta"])]:  # noqa: E501
            _git(rm_repo, "checkout", "main" if grp == "main" else f"feat/minus_{grp}")
            for seed in (7, 8, 9):
                opt = options(rm_repo, runs)
                opt.project = "main_base_ab"
                opt.base = "main"
                opt.seed = seed
                opt.command = [sys.executable, "train.py", "--seed", "{seed}", "--out", "{run_dir}"]
                prev = set((runs / "main_base_ab").glob("*")) if (runs / "main_base_ab").exists() else set()  # noqa: E501
                launch(opt)
                (new_rd,) = set((runs / "main_base_ab").glob("*")) - prev
                val = json.loads((new_rd / "final_metrics.json").read_text())["val_mae"]
                bucket.append({
                    "run_id": new_rd.name,
                    "seed": seed,
                    "val_error": val,
                    "tuning_trials": 2,
                    "search_space_id": "grid",
                    "selected_on": "val",
                })
        ab_real = tmp_path / "ab_real_main.json"
        ab_real.write_text(json.dumps({"full_runs": full_e, "minus_module_runs": minus_e}))
        r_real = _cli(
            "verdict", full_e[0]["run_id"], "keep", "--project", "main_base_ab",
            "--reason", "real main base", "--ablation-json", str(ab_real), env=env,
        )
        _req(r_real.returncode == 0, r_real.stderr)

        # R7 P1-1: all 9 ablation manifests omitting config_path/config_sha256 MUST fail closed
        _conf("r7_no_cfg", "[ablation]\nmin_modules = 2\n")
        nc_full, nc_minus = [], {"alpha": [], "beta": []}
        for grp, bucket, center in [
            ("full", nc_full, 0.6),
            ("alpha", nc_minus["alpha"], 0.90),
            ("beta", nc_minus["beta"], 0.92),
        ]:
            for seed, delta in [(7, 0.0), (8, 0.01), (9, -0.01)]:
                rid = f"{grp}{seed}"
                mods = ["alpha", "beta"] if grp == "full" else [m for m in ("alpha", "beta") if m != grp]  # noqa: E501
                gsha = ("1" if grp == "full" else ("2" if grp == "alpha" else "3")) * 40
                rd = _write_run(
                    runs, "r7_no_cfg", rid,
                    manifest={"seed": seed, "git_sha": gsha},
                    final_metrics={"val_mae": center + delta},
                )
                (rd / "code/modules").mkdir(parents=True)
                for m in mods:
                    (rd / f"code/modules/{m}.py").write_text("x = 1\n")
                (rd / "code/cfg.yaml").write_text(
                    "epochs: 1\n" if grp == "alpha" else "epochs: 100\n"
                )
                bucket.append({
                    "run_id": rid, "seed": seed, "val_error": center + delta,
                    "tuning_trials": 2, "search_space_id": "grid", "selected_on": "val",
                })
        ab_nc = tmp_path / "r7_no_cfg.json"
        ab_nc.write_text(json.dumps({"full_runs": nc_full, "minus_module_runs": nc_minus}))
        r_nc = _cli(
            "verdict", "full7", "keep", "--project", "r7_no_cfg", "--reason", "r7",
            "--ablation-json", str(ab_nc), env=env,
        )
        _req(
            r_nc.returncode == 1
            and "ABLATION_EVIDENCE_MISMATCH" in r_nc.stderr
            and not (records / "r7_no_cfg/verdicts.jsonl").exists(),
            f"r7_no_cfg: rc={r_nc.returncode} err={r_nc.stderr}",
        )

        # R7 P1-2: nested YAML train.optimizer.device cuda->cpu in ablation MUST fail closed
        _conf("r7_nested_yaml", "[ablation]\nmin_modules = 2\n")
        ny_full, ny_minus = [], {"alpha": [], "beta": []}
        for grp, bucket, center in [
            ("full", ny_full, 0.6),
            ("alpha", ny_minus["alpha"], 0.90),
            ("beta", ny_minus["beta"], 0.92),
        ]:
            for seed, delta in [(7, 0.0), (8, 0.01), (9, -0.01)]:
                rid = f"{grp}{seed}"
                mods = ["alpha", "beta"] if grp == "full" else [m for m in ("alpha", "beta") if m != grp]  # noqa: E501
                gsha = ("1" if grp == "full" else ("2" if grp == "alpha" else "3")) * 40
                raw_y = (
                    b"train:\n  optimizer:\n    device: cpu\n"
                    if grp == "alpha"
                    else b"train:\n  optimizer:\n    device: cuda\n"
                )
                rd = _write_run(
                    runs, "r7_nested_yaml", rid,
                    manifest={
                        "seed": seed, "git_sha": gsha,
                        "config_path": "cfg.yaml",
                        "config_sha256": hashlib.sha256(raw_y).hexdigest(),
                    },
                    final_metrics={"val_mae": center + delta},
                )
                (rd / "code/modules").mkdir(parents=True)
                for m in mods:
                    (rd / f"code/modules/{m}.py").write_text("x = 1\n")
                (rd / "code/cfg.yaml").write_bytes(raw_y)
                bucket.append({
                    "run_id": rid, "seed": seed, "val_error": center + delta,
                    "tuning_trials": 2, "search_space_id": "grid", "selected_on": "val",
                })
        ab_ny = tmp_path / "r7_nested_yaml.json"
        ab_ny.write_text(json.dumps({"full_runs": ny_full, "minus_module_runs": ny_minus}))
        r_ny = _cli(
            "verdict", "full7", "keep", "--project", "r7_nested_yaml", "--reason", "r7",
            "--ablation-json", str(ab_ny), env=env,
        )
        _req(
            r_ny.returncode == 1
            and "ABLATION_EVIDENCE_MISMATCH" in r_ny.stderr
            and not (records / "r7_nested_yaml/verdicts.jsonl").exists(),
            f"r7_nested_yaml: rc={r_ny.returncode} err={r_ny.stderr}",
        )

        # R7 P1-3: legacy contract + frozen_paths + split_manifest.json stays 37 keys;
        # v2.3 contract + split_manifest.json adds contract_sha256 + split_manifest_present/sha256
        for mode, extra_c, expect_len, expect_sm in [
            ("legacy_split", {"frozen_paths": ["contract.json"]}, 37, False),
            ("v23_split", {"ablation_policy": {"min_seeds": 3}}, 40, True),
        ]:
            sp_parent = tmp_path / f"launch_{mode}"
            sp_parent.mkdir()
            sp_repo = make_repo(sp_parent)
            (sp_repo / "prepare_and_eval").mkdir()
            (sp_repo / "prepare_and_eval/split_manifest.json").write_text('{"val":["s1"]}\n')
            (sp_repo / "contract.json").write_text(json.dumps({**legacy_c, **extra_c}))
            _git(sp_repo, "add", ".")
            _git(sp_repo, "commit", "-m", mode)
            os.chdir(sp_repo)
            sp_runs = tmp_path / f"lruns_{mode}"
            monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(sp_runs))
            opt = options(sp_repo, sp_runs)
            opt.project = f"lp_{mode}"
            opt.claim = "C"
            opt.stage = "confirmatory"
            opt.command = [*opt.command, "legacy goal"]
            launch(opt)
            mf_sp = json.loads(next((sp_runs / opt.project).glob("*/manifest.json")).read_text())
            _req(len(mf_sp) == expect_len, f"{mode}: len={len(mf_sp)} keys={sorted(mf_sp)}")
            _req(("split_manifest_present" in mf_sp) is expect_sm, f"{mode}: present mismatch")
            _req(("split_manifest_sha256" in mf_sp) is expect_sm, f"{mode}: sha256 mismatch")

        # R7 P2-1: archived snapshot inside an UNRELATED outer Git repo with DIFFERENT HEAD contract
        # MUST validate against recorded original repo_path, NOT the outer archive repo!
        monkeypatch.setenv("EXPKIT_RUNS_ROOT", str(runs))
        orig_repo = tmp_path / "r7_orig_repo"
        orig_repo.mkdir()
        _git(orig_repo, "init", "-b", "main")
        _git(orig_repo, "config", "user.email", "t@e.com")
        _git(orig_repo, "config", "user.name", "T")
        (orig_repo / "contract.json").write_text(json.dumps(legacy_c))
        _git(orig_repo, "add", "contract.json")
        _git(orig_repo, "commit", "-m", "orig contract")
        orig_sha = _git(orig_repo, "rev-parse", "HEAD").stdout.strip()

        outer_arch = tmp_path / "r7_outer_archive_git"
        outer_arch.mkdir()
        _git(outer_arch, "init", "-b", "main")
        _git(outer_arch, "config", "user.email", "t@e.com")
        _git(outer_arch, "config", "user.name", "T")
        (outer_arch / "contract.json").write_text(
            json.dumps({**legacy_c, "claim_id": "DIFFERENT_OUTER"})
        )
        _git(outer_arch, "add", "contract.json")
        _git(outer_arch, "commit", "-m", "outer unrelated contract")

        outer_runs = outer_arch / "runs"
        _conf("r7_outer_proj")
        rd_exp = _write_run(
            outer_runs, "r7_outer_proj", "explicit_snap",
            manifest={
                "claim_id": "C", "command": "legacy goal",
                "repo_path": str(orig_repo), "git_sha": orig_sha,
            },
            final_metrics={"val_mae": 0.5},
        )
        (rd_exp / "code").mkdir(parents=True)
        (rd_exp / "code/contract.json").write_bytes((orig_repo / "contract.json").read_bytes())
        r_exp = _cli(
            "verdict", "explicit_snap", "keep", "--project", "r7_outer_proj", "--reason", "r7",
            env={**env, "EXPKIT_RUNS_ROOT": str(outer_runs)},
        )
        _req(r_exp.returncode == 0, f"r7_outer_explicit: rc={r_exp.returncode} err={r_exp.stderr}")

        # R8 P1-1: file-based ablation mutating surviving modules/beta.py MUST fail closed
        _conf("r8_confounded", "[ablation]\nmin_modules = 2\n")
        c8_cfg = b"epochs: 100\n"
        c8_sha = hashlib.sha256(c8_cfg).hexdigest()
        c8_full, c8_minus = [], {"alpha": [], "beta": []}
        for grp, bucket, center in [
            ("full", c8_full, 0.6),
            ("alpha", c8_minus["alpha"], 0.90),
            ("beta", c8_minus["beta"], 0.92),
        ]:
            for seed, delta in [(7, 0.0), (8, 0.01), (9, -0.01)]:
                rid = f"{grp}{seed}"
                mods = ["alpha", "beta"] if grp == "full" else [m for m in ("alpha", "beta") if m != grp]  # noqa: E501
                gsha = ("1" if grp == "full" else ("2" if grp == "alpha" else "3")) * 40
                rd = _write_run(
                    runs, "r8_confounded", rid,
                    manifest={
                        "seed": seed, "git_sha": gsha,
                        "config_path": "cfg.yaml", "config_sha256": c8_sha,
                    },
                    final_metrics={"val_mae": center + delta},
                )
                (rd / "code/modules").mkdir(parents=True)
                for m in mods:
                    body = "x = 999  # mutated\n" if (grp == "alpha" and m == "beta") else "x = 1\n"
                    (rd / f"code/modules/{m}.py").write_text(body)
                (rd / "code/cfg.yaml").write_bytes(c8_cfg)
                bucket.append({
                    "run_id": rid, "seed": seed, "val_error": center + delta,
                    "tuning_trials": 2, "search_space_id": "grid", "selected_on": "val",
                })
        ab_c8 = tmp_path / "r8_confounded.json"
        ab_c8.write_text(json.dumps({"full_runs": c8_full, "minus_module_runs": c8_minus}))
        r_c8 = _cli(
            "verdict", "full7", "keep", "--project", "r8_confounded", "--reason", "r8",
            "--ablation-json", str(ab_c8), env=env,
        )
        _req(
            r_c8.returncode == 1
            and "ABLATION_EVIDENCE_MISMATCH" in r_c8.stderr
            and not (records / "r8_confounded/verdicts.jsonl").exists(),
            f"r8_confounded: rc={r_c8.returncode} err={r_c8.stderr}",
        )

        # R8 P1-2: YAML block-scalar 'end' vs 'end\n' in ablation MUST fail closed
        _conf("r8_block_scalar", "[ablation]\nmin_modules = 2\n")
        b8_full, b8_minus = [], {"alpha": [], "beta": []}
        for grp, bucket, center in [
            ("full", b8_full, 0.6),
            ("alpha", b8_minus["alpha"], 0.90),
            ("beta", b8_minus["beta"], 0.92),
        ]:
            for seed, delta in [(7, 0.0), (8, 0.01), (9, -0.01)]:
                rid = f"{grp}{seed}"
                mods = ["alpha", "beta"] if grp == "full" else [m for m in ("alpha", "beta") if m != grp]  # noqa: E501
                gsha = ("1" if grp == "full" else ("2" if grp == "alpha" else "3")) * 40
                raw_b = b"recipe: |\n  end\n" if grp == "alpha" else b"recipe: |\n  end"
                rd = _write_run(
                    runs, "r8_block_scalar", rid,
                    manifest={
                        "seed": seed, "git_sha": gsha,
                        "config_path": "cfg.yaml",
                        "config_sha256": hashlib.sha256(raw_b).hexdigest(),
                    },
                    final_metrics={"val_mae": center + delta},
                )
                (rd / "code/modules").mkdir(parents=True)
                for m in mods:
                    (rd / f"code/modules/{m}.py").write_text("x = 1\n")
                (rd / "code/cfg.yaml").write_bytes(raw_b)
                bucket.append({
                    "run_id": rid, "seed": seed, "val_error": center + delta,
                    "tuning_trials": 2, "search_space_id": "grid", "selected_on": "val",
                })
        ab_b8 = tmp_path / "r8_block_scalar.json"
        ab_b8.write_text(json.dumps({"full_runs": b8_full, "minus_module_runs": b8_minus}))
        r_b8 = _cli(
            "verdict", "full7", "keep", "--project", "r8_block_scalar", "--reason", "r8",
            "--ablation-json", str(ab_b8), env=env,
        )
        _req(
            r_b8.returncode == 1
            and "ABLATION_EVIDENCE_MISMATCH" in r_b8.stderr
            and not (records / "r8_block_scalar/verdicts.jsonl").exists(),
            f"r8_block_scalar: rc={r_b8.returncode} err={r_b8.stderr}",
        )

        # R9 P1-1: switching config_path from cfg.yaml to other.yaml while editing other.yaml
        # MUST fail closed!
        _conf("r9_cfg_switch", "[ablation]\nmin_modules = 2\n")
        s9_cfg = b"epochs: 20\n"
        s9_sha = hashlib.sha256(s9_cfg).hexdigest()
        s9_full, s9_minus = [], {"alpha": [], "beta": []}
        for grp, bucket, center in [
            ("full", s9_full, 0.6),
            ("alpha", s9_minus["alpha"], 0.90),
            ("beta", s9_minus["beta"], 0.92),
        ]:
            for seed, delta in [(7, 0.0), (8, 0.01), (9, -0.01)]:
                rid = f"{grp}{seed}"
                mods = ["alpha", "beta"] if grp == "full" else [m for m in ("alpha", "beta") if m != grp]  # noqa: E501
                gsha = ("1" if grp == "full" else ("2" if grp == "alpha" else "3")) * 40
                cpath = "other.yaml" if grp == "alpha" else "cfg.yaml"
                rd = _write_run(
                    runs, "r9_cfg_switch", rid,
                    manifest={
                        "seed": seed, "git_sha": gsha,
                        "config_path": cpath, "config_sha256": s9_sha,
                    },
                    final_metrics={"val_mae": center + delta},
                )
                (rd / "code/modules").mkdir(parents=True)
                for m in mods:
                    (rd / f"code/modules/{m}.py").write_text("x = 1\n")
                (rd / "code/cfg.yaml").write_bytes(
                    b"recipe: |\n  end" if grp == "alpha" else s9_cfg
                )
                (rd / "code/other.yaml").write_bytes(s9_cfg)
                bucket.append({
                    "run_id": rid, "seed": seed, "val_error": center + delta,
                    "tuning_trials": 2, "search_space_id": "grid", "selected_on": "val",
                })
        ab_s9 = tmp_path / "r9_cfg_switch.json"
        ab_s9.write_text(json.dumps({"full_runs": s9_full, "minus_module_runs": s9_minus}))
        r_s9 = _cli(
            "verdict", "full7", "keep", "--project", "r9_cfg_switch", "--reason", "r9",
            "--ablation-json", str(ab_s9), env=env,
        )
        _req(
            r_s9.returncode == 1
            and "ABLATION_EVIDENCE_MISMATCH" in r_s9.stderr
            and not (records / "r9_cfg_switch/verdicts.jsonl").exists(),
            f"r9_cfg_switch: rc={r_s9.returncode} err={r_s9.stderr}",
        )

        # R9 P1-2: CLI arg tampering (--extra-epochs 0 -> 20) in full_runs, file-removal, or
        # config-toggle ablation MUST fail closed!
        for case_mode in ("full_arg", "files_arg", "toggle_arg"):
            proj_cmd = f"r9_cmd_{case_mode}"
            _conf(proj_cmd, "[ablation]\nmin_modules = 2\n")
            cm_full, cm_minus = [], {"alpha": [], "beta": []}
            for grp, bucket, center in [
                ("full", cm_full, 0.6),
                ("alpha", cm_minus["alpha"], 0.90),
                ("beta", cm_minus["beta"], 0.92),
            ]:
                for seed, delta in [(7, 0.0), (8, 0.01), (9, -0.01)]:
                    rid = f"{grp}{seed}"
                    is_tog = case_mode == "toggle_arg"
                    mods = (
                        ["alpha", "beta"]
                        if (grp == "full" or is_tog)
                        else [m for m in ("alpha", "beta") if m != grp]
                    )
                    cfg_obj = {"epochs": 10}
                    if is_tog:
                        cfg_obj["modules"] = {m: m != grp for m in ("alpha", "beta")}
                    cfg_b = json.dumps(cfg_obj).encode()
                    gsha = (
                        "1" if (grp == "full" or is_tog) else ("2" if grp == "alpha" else "3")
                    ) * 40
                    tamper_cmd = (
                        (case_mode == "full_arg" and rid == "full8")
                        or (case_mode != "full_arg" and grp == "alpha")
                    )
                    extra_ep = "20" if tamper_cmd else "0"
                    rd = _write_run(
                        runs, proj_cmd, rid,
                        manifest={
                            "seed": seed, "git_sha": gsha,
                            "config_path": "cfg.json",
                            "config_sha256": hashlib.sha256(cfg_b).hexdigest(),
                            "command": [
                                "python", "train.py", "--seed", str(seed),
                                "--extra-epochs", extra_ep,
                            ],
                        },
                        final_metrics={"val_mae": center + delta},
                    )
                    (rd / "code/modules").mkdir(parents=True)
                    for m in mods:
                        (rd / f"code/modules/{m}.py").write_text("x = 1\n")
                    (rd / "code/cfg.json").write_bytes(cfg_b)
                    bucket.append({
                        "run_id": rid, "seed": seed, "val_error": center + delta,
                        "tuning_trials": 2, "search_space_id": "grid", "selected_on": "val",
                    })
            ab_cm = tmp_path / f"{proj_cmd}.json"
            ab_cm.write_text(json.dumps({"full_runs": cm_full, "minus_module_runs": cm_minus}))
            r_cm = _cli(
                "verdict", "full7", "keep", "--project", proj_cmd, "--reason", "r9",
                "--ablation-json", str(ab_cm), env=env,
            )
            _req(
                r_cm.returncode == 1
                and "ABLATION_EVIDENCE_MISMATCH" in r_cm.stderr
                and not (records / proj_cmd / "verdicts.jsonl").exists(),
                f"{proj_cmd}: rc={r_cm.returncode} err={r_cm.stderr}",
            )

        # R9 P1-4: archived v2.1 37-key run whose original repo_path was moved/deleted MUST pass
        # verdict keep, while a v2.3 run with missing repo_path still fails CONTRACT_TAMPERED!
        _conf("r9_v21_arch")
        moved_repo = tmp_path / "moved_away_v21_repo"
        rd_v21 = _write_run(
            runs, "r9_v21_arch", "v21_snap",
            manifest={
                "claim_id": "C", "command": "legacy goal",
                "repo_path": str(moved_repo), "git_sha": "a" * 40,
            },
            final_metrics={"val_mae": 0.5},
        )
        (rd_v21 / "code").mkdir(parents=True)
        (rd_v21 / "code/contract.json").write_text(json.dumps(legacy_c))
        r_v21 = _cli("verdict", "v21_snap", "keep", "--project", "r9_v21_arch", "--reason", "r9", env=env)  # noqa: E501
        _req(r_v21.returncode == 0, f"r9_v21_arch: rc={r_v21.returncode} err={r_v21.stderr}")

        rd_v23_miss = _write_run(
            runs, "r9_v21_arch", "v23_snap_miss",
            manifest={
                "claim_id": "C", "command": "legacy goal",
                "repo_path": str(moved_repo), "git_sha": "a" * 40,
                "contract_sha256": hashlib.sha256(json.dumps(legacy_c).encode()).hexdigest(),
            },
            final_metrics={"val_mae": 0.5},
        )
        (rd_v23_miss / "code").mkdir(parents=True)
        (rd_v23_miss / "code/contract.json").write_text(json.dumps(legacy_c))
        r_v23m = _cli(
            "verdict", "v23_snap_miss", "keep", "--project", "r9_v21_arch", "--reason", "r9",
            env=env,
        )
        _req(
            r_v23m.returncode == 1 and "CONTRACT_TAMPERED" in r_v23m.stderr,
            f"r9_v23_miss: rc={r_v23m.returncode} err={r_v23m.stderr}",
        )

        # R10 P1-3: moved v2.2 archive with frozen_paths-only contract (37-key manifest) passes!
        rd_v22_fp = _write_run(
            runs, "r9_v21_arch", "v22_frozen_moved",
            manifest={
                "claim_id": "C", "command": "legacy goal",
                "repo_path": str(moved_repo), "git_sha": "b" * 40,
            },
            final_metrics={"val_mae": 0.5},
        )
        (rd_v22_fp / "code").mkdir(parents=True)
        (rd_v22_fp / "code/contract.json").write_text(
            json.dumps({**legacy_c, "frozen_paths": ["contract.json"]})
        )
        r_v22fp = _cli(
            "verdict", "v22_frozen_moved", "keep", "--project", "r9_v21_arch", "--reason", "r10",
            env=env,
        )
        _req(r_v22fp.returncode == 0, f"r10_v22_fp: rc={r_v22fp.returncode} err={r_v22fp.stderr}")

        # R10 P1-1: positional integer equal to seed MUST NOT be masked in ablation!
        _conf("r10_pos_arg", "[ablation]\nmin_modules = 2\n")
        p10_cfg = b"epochs: 10\n"
        p10_sha = hashlib.sha256(p10_cfg).hexdigest()
        p10_full, p10_minus = [], {"alpha": [], "beta": []}
        for grp, bucket, center in [
            ("full", p10_full, 0.6),
            ("alpha", p10_minus["alpha"], 0.90),
            ("beta", p10_minus["beta"], 0.92),
        ]:
            for seed, delta in [(7, 0.0), (8, 0.01), (9, -0.01)]:
                rid = f"{grp}{seed}"
                mods = ["alpha", "beta"] if grp == "full" else [m for m in ("alpha", "beta") if m != grp]  # noqa: E501
                gsha = ("1" if grp == "full" else ("2" if grp == "alpha" else "3")) * 40
                rd = _write_run(
                    runs, "r10_pos_arg", rid,
                    manifest={
                        "seed": seed, "git_sha": gsha,
                        "config_path": "cfg.yaml", "config_sha256": p10_sha,
                        "command": ["python", "train.py", str(seed), "--seed", str(seed)],
                    },
                    final_metrics={"val_mae": center + delta},
                )
                (rd / "code/modules").mkdir(parents=True)
                for m in mods:
                    (rd / f"code/modules/{m}.py").write_text("x = 1\n")
                (rd / "code/cfg.yaml").write_bytes(p10_cfg)
                bucket.append({
                    "run_id": rid, "seed": seed, "val_error": center + delta,
                    "tuning_trials": 2, "search_space_id": "grid", "selected_on": "val",
                })
        ab_p10 = tmp_path / "r10_pos_arg.json"
        ab_p10.write_text(json.dumps({"full_runs": p10_full, "minus_module_runs": p10_minus}))
        r_p10 = _cli(
            "verdict", "full7", "keep", "--project", "r10_pos_arg", "--reason", "r10",
            "--ablation-json", str(ab_p10), env=env,
        )
        _req(
            r_p10.returncode == 1
            and "ABLATION_EVIDENCE_MISMATCH" in r_p10.stderr
            and not (records / "r10_pos_arg/verdicts.jsonl").exists(),
            f"r10_pos_arg: rc={r_p10.returncode} err={r_p10.stderr}",
        )

        # R10 P1-4: inline YAML merge with duplicate key '<<: {epochs: 99, epochs: 10}' rejected!
        _conf("r10_inline_dup", "[ablation]\nmin_modules = 2\n")
        d10_full, d10_minus = [], {"alpha": [], "beta": []}
        for grp, bucket, center in [
            ("full", d10_full, 0.6),
            ("alpha", d10_minus["alpha"], 0.90),
            ("beta", d10_minus["beta"], 0.92),
        ]:
            for seed, delta in [(7, 0.0), (8, 0.01), (9, -0.01)]:
                rid = f"{grp}{seed}"
                mods = ["alpha", "beta"] if grp == "full" else [m for m in ("alpha", "beta") if m != grp]  # noqa: E501
                gsha = ("1" if grp == "full" else ("2" if grp == "alpha" else "3")) * 40
                raw_d = b"<<: {epochs: 99, epochs: 10}\n" if grp == "alpha" else b"epochs: 10\n"
                rd = _write_run(
                    runs, "r10_inline_dup", rid,
                    manifest={
                        "seed": seed, "git_sha": gsha,
                        "config_path": "cfg.yaml",
                        "config_sha256": hashlib.sha256(raw_d).hexdigest(),
                    },
                    final_metrics={"val_mae": center + delta},
                )
                (rd / "code/modules").mkdir(parents=True)
                for m in mods:
                    (rd / f"code/modules/{m}.py").write_text("x = 1\n")
                (rd / "code/cfg.yaml").write_bytes(raw_d)
                bucket.append({
                    "run_id": rid, "seed": seed, "val_error": center + delta,
                    "tuning_trials": 2, "search_space_id": "grid", "selected_on": "val",
                })
        ab_d10 = tmp_path / "r10_inline_dup.json"
        ab_d10.write_text(json.dumps({"full_runs": d10_full, "minus_module_runs": d10_minus}))
        r_d10 = _cli(
            "verdict", "full7", "keep", "--project", "r10_inline_dup", "--reason", "r10",
            "--ablation-json", str(ab_d10), env=env,
        )
        _req(
            r_d10.returncode == 1
            and "ABLATION_EVIDENCE_MISMATCH" in r_d10.stderr
            and not (records / "r10_inline_dup/verdicts.jsonl").exists(),
            f"r10_inline_dup: rc={r_d10.returncode} err={r_d10.stderr}",
        )
    finally:
        os.chdir(old_cwd)
