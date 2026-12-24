import ast
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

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


def _write_run(runs_root, project, run_id, *, manifest=None, rows=None, slice_metrics=None,
               final_metrics=None):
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


def test_split_tanimoto_leakage_positive_and_negative(monkeypatch):
    # Precomputed bit-sets: disjoint -> passes
    res = check_split_tanimoto_leakage([{0, 1, 2}, {3, 4, 5}], [{6, 7, 8}], max_tanimoto=0.5)
    _req(res["ok"] and res["max_observed_tanimoto"] == 0.0)

    # Precomputed integer bitmask & binary vectors: high overlap -> rejected
    with pytest.raises(GuardError, match="SPLIT_TANIMOTO_LEAKAGE"):
        check_split_tanimoto_leakage([0b11111, 0b00001], [0b11110], max_tanimoto=0.75)
    with pytest.raises(GuardError, match="SPLIT_TANIMOTO_LEAKAGE"):
        check_split_tanimoto_leakage([[1, 1, 1, 0]], [[1, 1, 1, 0]], max_tanimoto=0.9)

    # fingerprints mapping + custom fp_fn
    fp_map = {"a": {1, 2}, "b": {3, 4}, "c": {1, 2, 3}}
    _req(check_split_tanimoto_leakage(["a"], ["b"], fingerprints=fp_map, max_tanimoto=0.5)["ok"])
    with pytest.raises(GuardError, match="SPLIT_TANIMOTO_LEAKAGE"):
        check_split_tanimoto_leakage(["a"], ["c"], fingerprints=fp_map, max_tanimoto=0.5)
    _req(
        check_split_tanimoto_leakage(
            ["xx"], ["yy"], fp_fn=lambda s: {ord(s[0])}, max_tanimoto=0.5
        )["ok"]
    )

    # Invalid inputs rejected
    with pytest.raises(ValueError):
        check_split_tanimoto_leakage([[1, 0]], [[1, 0, 1]], max_tanimoto=0.5)
    with pytest.raises(ValueError):
        check_split_tanimoto_leakage([{1}], [{2}], max_tanimoto=1.0)
    with pytest.raises(ValueError):
        check_split_tanimoto_leakage([], [{1}], max_tanimoto=0.5)

    # Missing rdkit/skfp backend raises FINGERPRINT_BACKEND_MISSING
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

    # Mismatch & missing
    f1.write_bytes(b"tampered")
    with pytest.raises(GuardError, match="DATA_MANIFEST_MISMATCH"):
        verify_data_manifest(m_txt, data_root)
    f1.unlink()
    with pytest.raises(GuardError, match="DATA_MANIFEST_MISSING"):
        verify_data_manifest(m_txt, data_root)

    # Traversal, empty, duplicate
    m_bad = tmp_path / "bad.json"
    m_bad.write_text(json.dumps({"../escape.csv": h1}))
    with pytest.raises(GuardError, match="DATA_MANIFEST_UNSAFE_PATH"):
        verify_data_manifest(m_bad, data_root)
    m_empty = tmp_path / "empty.json"
    m_empty.write_text(json.dumps({"files": []}))
    with pytest.raises(GuardError, match="DATA_MANIFEST_MISMATCH"):
        verify_data_manifest(m_empty, data_root)


def test_y_scrambling_and_floor_baseline_gates(monkeypatch):
    # Y-scrambling positive (higher_is_better=True & False)
    ok_hi = assert_y_scrambling_collapses(
        0.92, [0.50 + 0.001 * i for i in range(25)], 0.50, higher_is_better=True
    )
    _req(ok_hi["ok"] and ok_hi["p_value"] < 0.05)
    ok_lo = assert_y_scrambling_collapses(
        0.15, [1.02 - 0.001 * i for i in range(25)], 1.00, higher_is_better=False
    )
    _req(ok_lo["ok"] and ok_lo["p_value"] < 0.05)

    # Negative: scrambled does not collapse to dummy
    with pytest.raises(GuardError, match="Y_SCRAMBLE_LEAKAGE_DETECTED"):
        assert_y_scrambling_collapses(
            0.95, [0.75] * 25, 0.50, higher_is_better=True, max_margin_above_dummy=0.05
        )
    # Negative: p-value >= alpha (too few permutations or real not distinct)
    with pytest.raises(GuardError, match="Y_SCRAMBLE_LEAKAGE_DETECTED"):
        assert_y_scrambling_collapses(0.90, [0.50] * 10, 0.50, alpha=0.05)
    with pytest.raises(GuardError, match="Y_SCRAMBLE_LEAKAGE_DETECTED"):
        assert_y_scrambling_collapses(0.45, [0.50] * 25, 0.50)

    # Floor baseline positive & negative
    fl_ok = assert_beats_floor_baseline(
        [0.88, 0.89], [0.80, 0.81], [0.50, 0.50], higher_is_better=True, min_margin=0.05,
        min_seeds=2,
    )
    _req(fl_ok["ok"] and fl_ok["margin_vs_floor"] >= 0.05)
    _req(assert_beats_floor_baseline(0.20, 0.30, 0.80, higher_is_better=False)["ok"])
    with pytest.raises(GuardError, match="FLOOR_BASELINE_NOT_BEATEN"):
        assert_beats_floor_baseline(0.80, 0.80, 0.50, higher_is_better=True)  # tie fails!
    with pytest.raises(GuardError, match="FLOOR_BASELINE_NOT_BEATEN"):
        assert_beats_floor_baseline(0.35, 0.30, 0.80, higher_is_better=False)

    # Optional sklearn wrapper fails cleanly when sklearn absent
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

    # Single-hypothesis scope
    _req(assert_single_hypothesis_scope(["modules/mod_a.py", "configs/a.yaml", "docs/x.md"])["ok"])
    with pytest.raises(GuardError, match="MULTI_HYPOTHESIS_SCOPE"):
        assert_single_hypothesis_scope(["modules/mod_a.py", "modules/mod_b.py"])

    # Target slices
    specs = [
        {"name": "ood_scaffold", "metric": "mae", "direction": "lower", "min_delta": 0.05,
         "min_n": 20},
        {"name": "rare_fg", "metric": "r2", "direction": "higher", "min_delta": 0.0, "min_n": 15},
    ]
    validate_target_slices(specs)
    base_m = {"ood_scaffold": {"n": 25, "mae": 0.80}, "rare_fg": {"n": 20, "r2": 0.60}}
    good_m = {"ood_scaffold": {"n": 25, "mae": 0.70}, "rare_fg": {"n": 20, "r2": 0.62}}
    bad_reg = {"ood_scaffold": {"n": 25, "mae": 0.78}, "rare_fg": {"n": 20, "r2": 0.62}}
    bad_den = {"ood_scaffold": {"n": 24, "mae": 0.60}, "rare_fg": {"n": 20, "r2": 0.62}}
    bad_low_n = {"ood_scaffold": {"n": 10, "mae": 0.60}, "rare_fg": {"n": 20, "r2": 0.62}}

    _req(assert_target_slices_pass(good_m, base_m, specs)["ok"])
    with pytest.raises(GuardError, match="TARGET_SLICE_REGRESSION"):
        assert_target_slices_pass(bad_reg, base_m, specs)
    with pytest.raises(GuardError, match="TARGET_SLICE_DENOMINATOR_MISMATCH"):
        assert_target_slices_pass(bad_den, base_m, specs)
    with pytest.raises(GuardError, match="TARGET_SLICE_UNDERPOWERED"):
        assert_target_slices_pass(
            bad_low_n, {"ood_scaffold": {"n": 10, "mae": 0.80}, "rare_fg": {"n": 20, "r2": 0.60}},
            specs,
        )
    with pytest.raises(GuardError, match="TARGET_SLICE_FAILED"):
        assert_target_slices_pass(good_m, base_m, specs, overall_passed=False)

    # Integrated compare_arms with target_slices
    cmp_ok = compare_arms(
        minus_a, full, target_slices=specs, candidate_slice_metrics=good_m,
        baseline_slice_metrics=base_m,
    )
    _req(cmp_ok["verdict"] == "WIN" and cmp_ok["slice_results"]["ok"])
    with pytest.raises(GuardError, match="TARGET_SLICE_REGRESSION"):
        compare_arms(
            minus_a, full, target_slices=specs, candidate_slice_metrics=bad_reg,
            baseline_slice_metrics=base_m,
        )
    with pytest.raises(GuardError, match="TARGET_SLICE_FAILED"):
        compare_arms(
            full, minus_a, target_slices=specs, candidate_slice_metrics=good_m,
            baseline_slice_metrics=base_m,
        )


def test_contract_schema_validates_target_slices_and_data_manifest(tmp_path):
    base = {
        "claim_id": "C1",
        "core_e2e_goal": "goal text",
        "domain_redlines": [],
        "min_clusters": 5,
        "alpha": 0.05,
        "locked": True,
        "passes": False,
        "target_slices": [
            {"name": "ood", "metric": "mae", "direction": "lower", "min_delta": 0.0, "min_n": 10}
        ],
        "data_manifest": "prepare_and_eval/data.sha256",
    }
    (tmp_path / "contract.json").write_text(json.dumps(base))
    c = validate_contract_gate(tmp_path, claim="C1", command="goal text")
    _req(c["data_manifest"] == "prepare_and_eval/data.sha256")

    bad_dm = {**base, "data_manifest": "../escape.sha256"}
    (tmp_path / "contract.json").write_text(json.dumps(bad_dm))
    with pytest.raises(ValueError, match="CONTRACT_INVALID"):
        validate_contract_gate(tmp_path, claim="C1", command="goal text")

    bad_ts = {**base, "target_slices": []}
    (tmp_path / "contract.json").write_text(json.dumps(bad_ts))
    with pytest.raises(ValueError, match="CONTRACT_INVALID"):
        validate_contract_gate(tmp_path, claim="C1", command="goal text")


def test_error_diff_table_and_slice_discovery(monkeypatch):
    runs_root = os.environ["EXPKIT_RUNS_ROOT"]
    records_root = os.environ["EXPKIT_RECORDS_ROOT"]
    base_rows = _diag_rows(150)
    cand_rows = [dict(r) for r in base_rows]
    # Make rx030..rx034 regress (old error=1 -> new error=15..11)
    for idx, extra in enumerate((15.0, 14.0, 13.0, 12.0, 11.0), start=30):
        cand_rows[idx]["y_pred"] = 10.0 + extra
    # Make rx000..rx004 improve dramatically (old error ~20 -> new error 0.5)
    for idx in range(5):
        cand_rows[idx]["y_pred"] = 10.5

    _write_run(runs_root, "p", "base", rows=base_rows)
    _write_run(runs_root, "p", "cand", rows=cand_rows)

    before_receipt = inspect_errors("p", "cand", compare_to="base")
    receipt_file = Path(records_root) / "p" / "error_receipts" / "cand.json"
    before_bytes = receipt_file.read_bytes()

    diff = build_error_diff_table("p", "cand", "base", top_k=5)
    _req(diff["n_aligned"] == 150)
    _req(diff["receipt_sha"] == before_receipt["receipt_sha"])
    _req(receipt_file.read_bytes() == before_bytes)
    _req(
        [r["sample_id"] for r in diff["regressions"]]
        == ["rx|030", "rx031", "rx032", "rx033", "rx034"]
    )
    _req(
        [r["sample_id"] for r in diff["improvements"]]
        == ["rx000", "rx001", "rx002", "rx003", "rx004"]
    )
    # Check SMILES backslash preserved and pipe escaped in Markdown
    _req("C/C=C\\" in diff["markdown"] and r"rx\|030" in diff["markdown"])

    # CASE_TARGETING_FORBIDDEN still intact
    champ = inspect_errors("p", "base")
    with pytest.raises(GuardError, match="CASE_TARGETING_FORBIDDEN"):
        reflect_run(
            "p", "base", "cand", champ["receipt_sha"], before_receipt["receipt_sha"],
            "rx000 improves", "ring3", -0.5, "error rises",
        )

    # FINAL_TEST_FORBIDDEN on split arg and on test rows
    with pytest.raises(GuardError, match="FINAL_TEST_FORBIDDEN"):
        build_error_diff_table("p", "cand", "base", split="final_test")
    bad_test_rows = [*base_rows, {**base_rows[0], "sample_id": "t0", "split": "final_test"}]
    _write_run(runs_root, "p", "bad_test", rows=bad_test_rows)
    with pytest.raises(GuardError, match="FINAL_TEST_FORBIDDEN"):
        build_error_diff_table("p", "bad_test", "base")

    # y_true mismatch & sample ID mismatch rejected
    bad_y = [dict(r) for r in base_rows]
    bad_y[50]["y_true"] = 99.0
    _write_run(runs_root, "p", "bad_y", rows=bad_y)
    with pytest.raises(GuardError, match="MALFORMED_PREDS"):
        build_error_diff_table("p", "bad_y", "base")

    # discover_error_slices: run real sklearn if installed, else verify SKLEARN_MISSING
    if importlib.util.find_spec("sklearn") is not None:
        xs = [[float(i % 2), float(i)] for i in range(60)]
        errs = [5.0 if i % 2 == 1 else 0.5 for i in range(60)]
        found = discover_error_slices(
            xs, errs, feature_names=["is_ood", "idx"], min_samples_leaf=10
        )
        _req(len(found) >= 2 and found[0]["mean_error"] > found[-1]["mean_error"])
    else:
        with pytest.raises(GuardError, match="SKLEARN_MISSING"):
            discover_error_slices([[1.0], [2.0]], [0.1, 0.2], min_samples_leaf=1)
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
    monkey_env_backup = (os.environ.get("EXPKIT_RECORDS_ROOT"), os.environ.get("EXPKIT_RUNS_ROOT"))
    os.environ["EXPKIT_RECORDS_ROOT"] = str(records)
    os.environ["EXPKIT_RUNS_ROOT"] = str(runs)
    try:
        init_project("chem_proj", repo, with_chem_templates=True)
    finally:
        if monkey_env_backup[0] is not None:
            os.environ["EXPKIT_RECORDS_ROOT"] = monkey_env_backup[0]
        if monkey_env_backup[1] is not None:
            os.environ["EXPKIT_RUNS_ROOT"] = monkey_env_backup[1]

    _req((repo / "prepare_and_eval/r2_sanity_gates.py").is_file())
    _req((repo / "prepare_and_eval/VAULT_HOLDOUT.md").is_file())

    # Update contract with target_slices + lock it on main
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

    # Verify hook blocks tampering target_slices even with --no-verify
    _req(_git(repo, "checkout", "-b", "feat/exp1").returncode == 0)
    bad_c = json.loads(c_path.read_text())
    bad_c["target_slices"][0]["min_delta"] = 0.0
    c_path.write_text(json.dumps(bad_c, indent=2) + "\n")
    _git(repo, "add", "contract.json")
    tamper_res = _git(repo, "commit", "--no-verify", "-m", "tamper slices", env=env)
    _req(tamper_res.returncode != 0 and "BLOCKED" in tamper_res.stderr, tamper_res.stderr)
    _git(repo, "checkout", "--", "contract.json")
    _git(repo, "checkout", "main")

    # Create secondary worktree on feat/discard-me and another unrelated repo
    wt_good = tmp_path / "wt-discard"
    _req(
        _git(repo, "worktree", "add", "-b", "feat/discard-me", str(wt_good), "main").returncode
        == 0
    )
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

    # Create baseline and candidate runs
    (records / "chem_proj/project.toml").write_text(
        'primary_metric = "val_mae"\nrequire_audit = false\nhigher_is_better = false\n'
        'delta = 0.5\nbaseline_runs = ["base1"]\n\n[simplicity]\nmax_added_lines = 50\n'
        "max_peak_mem_increase = 0.05\n"
    )
    _write_run(
        runs,
        "chem_proj",
        "base1",
        manifest={"repo_path": str(repo), "git_branch": "main", "command": "predict yield mae"},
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
            "command": "predict yield mae",
            "config_path": "configs/baseline.yaml",
            "diff_vs_base": {"added_lines": 120, "deleted_lines": 0},
        },
        rows=_diag_rows(150, offset=-0.5),
        slice_metrics={"ood": {"n": 25, "mae": 0.79}},  # regresses min_delta=0.05
        final_metrics={"val_mae": 0.79},
    )
    (cand_dir / "code").mkdir()
    (cand_dir / "code/contract.json").write_text(c_path.read_text())

    # CLI inspect-errors --diff-table works and preserves receipt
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

    # Fix slice metric -> test ablation JSON failure & strict simplicity failure
    (cand_dir / "slice_metrics.json").write_text(json.dumps({"ood": {"n": 25, "mae": 0.70}}))
    ab_bad = tmp_path / "ab_bad.json"
    ab_bad.write_text(
        json.dumps(
            {
                "full_runs": _arm([0.30, 0.31, 0.29]),
                "minus_module_runs": {
                    "m1": _arm([0.60, 0.61, 0.59]),
                    "m2": _arm([0.31, 0.30, 0.32]),
                },
            }
        )
    )
    keep_ab = _cli(
        "verdict", "run1", "keep", "--project", "chem_proj", "--reason", "try",
        "--ablation-json", str(ab_bad), env=env,
    )
    _req(keep_ab.returncode != 0 and "ABLATION_REDUNDANT_MODULE" in keep_ab.stderr, keep_ab.stderr)

    keep_simp = _cli(
        "verdict", "run1", "keep", "--project", "chem_proj", "--reason", "try",
        "--strict-simplicity", env=env,
    )
    _req(
        keep_simp.returncode != 0 and "SIMPLICITY_SUGGEST_DISCARD" in keep_simp.stderr,
        keep_simp.stderr,
    )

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

    # Valid discard --reset-worktree removes ONLY wt_good after recording DEAD_ENDS.md
    ok_disc = _cli(
        "verdict", "run1", "discard", "--project", "chem_proj", "--reason", "no gain",
        "--reset-worktree", str(wt_good), env=env,
    )
    _req(ok_disc.returncode == 0 and not wt_good.exists(), ok_disc.stderr)
    _req("run1" in (records / "chem_proj/DEAD_ENDS.md").read_text())
