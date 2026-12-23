import hashlib
import json
import math
import os
import subprocess
import sys
from pathlib import Path

import pytest

from expkit.v1_guards import GuardError
from expkit.v2_memory import (
    _append,
    canonical_lineage_root,
    check_novelty_gate,
    check_phase2_triggers,
    compile_recall,
    compute_hyp_fingerprint,
    derive_hyp_type,
    inspect_errors,
    load_predictions,
    persist_predictions,
    reflect_run,
    tag_reaction_smiles,
)


def require(condition, message="regression"):
    if not condition:
        raise AssertionError(message)


def cli(*args, cwd=None):
    return subprocess.run(
        [sys.executable, "-O", "-m", "expkit.cli", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def roots():
    return Path(os.environ["EXPKIT_RUNS_ROOT"]) / "p", Path(os.environ["EXPKIT_RECORDS_ROOT"]) / "p"


def write_run(name="a", rows=None, **manifest):
    runs, _ = roots()
    directory = runs / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "manifest.json").write_text(
        json.dumps({"run_id": name, "exec_status": "ok", "eval_version": "v1", **manifest})
    )
    if rows is not None:
        (directory / "preds.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return directory


def predictions(n=150):
    return [
        {
            "sample_id": f"rx{i:03}",
            "split": "dev-diag",
            "y_true": 0,
            "y_pred": 100 - i if i < 20 else 1,
            "tags": ["ring3"] if i < 20 else ["ring4"],
        }
        for i in range(n)
    ]


def _require_line_budget(text, ceiling=450):
    if len(text.splitlines()) > ceiling:
        raise ValueError("LINE_BUDGET_EXCEEDED")


def test_v2_memory_line_budget_and_single_tag_ns(tmp_path):
    try:
        _require_line_budget("x\n" * 451, 450)
    except ValueError as exc:
        require(str(exc) == "LINE_BUDGET_EXCEEDED")
    else:
        raise ValueError("NEGATIVE_CHECK_FAILED")

    source = Path(__file__).resolve().parents[1] / "src/expkit/v2_memory.py"
    source_text = source.read_text()
    _require_line_budget(source_text, 450)
    require(len(source_text.splitlines()) >= 100)

    rows = [
        {
            "sample_id": f"single-tag-{index:03}",
            "split": "dev-diag",
            "y_true": 0.0,
            "y_pred": 2.0 if index < 20 else 0.1,
            "tags": ["ring3"],
        }
        for index in range(160)
    ]
    run_dir = write_run(name="single-tag-budget")
    persist_predictions(run_dir, rows)
    result = inspect_errors("p", "single-tag-budget")
    require(
        "(ns)" in result["block"] and "ring3" in result["block"] and len(result["block"]) <= 400
    )


@pytest.mark.parametrize(
    "kind,code",
    [
        ("small", "BLOCKED_INSUFFICIENT_DEV_DIAG"),
        ("overlap", "CIRCULAR_TEST"),
        ("test", "FINAL_TEST_FORBIDDEN"),
        ("parquet", "MALFORMED_PREDS"),
        ("nan", "MALFORMED_PREDS"),
        ("manifest", "CIRCULAR_TEST"),
    ],
)
def test_inspect_negative_function_and_cli(kind, code):
    rows = predictions(149 if kind == "small" else 150)
    if kind in ("overlap", "test"):
        rows.append({**rows[0], "split": "val" if kind == "overlap" else "test"})
    if kind == "nan":
        rows[0]["y_pred"] = float("nan")
    directory = write_run(rows=rows)
    if kind == "parquet":
        (directory / "preds.jsonl").unlink()
        (directory / "preds.parquet").write_bytes(b"lying parquet")
    if kind == "manifest":
        (directory / "prepare_and_eval").mkdir()
        (directory / "prepare_and_eval/split_manifest.json").write_text(
            json.dumps({"dev-diag": ["rx000"], "val": ["rx000"]})
        )
    with pytest.raises(GuardError, match=code):
        inspect_errors("p", "a")
    result = cli("inspect-errors", "a", "--project", "p")
    require(result.returncode != 0 and code in result.stderr, result.stderr)


def test_enrichment_comparison_and_receipt():
    rows = predictions()
    for i, row in enumerate(rows):
        row["tags"] += ["metal"] if i % 5 == 0 else []
    write_run(rows=rows)
    baseline = inspect_errors("p", "a")
    p = sum(math.comb(20, i) * math.comb(130, 20 - i) / math.comb(150, 20) for i in range(20, 21))
    require(f"p={p:.3g}" in baseline["block"] and "metal 4/20 vs 20.0%(ns)" in baseline["block"])
    require(baseline["top3_ids"] == ["rx000", "rx001", "rx002"] and len(baseline["block"]) <= 400)
    for row in rows[:3]:
        row["y_pred"] -= 50
    write_run("b", rows)
    latest = inspect_errors("p", "b", compare_to="a")
    require(latest["case_overfit"])
    result = cli("inspect-errors", "b", "--project", "p", "--compare-to", "a", "--print-sha")
    require(
        result.returncode == 0 and result.stdout.strip() == latest["receipt_sha"], result.stderr
    )
    require(hashlib.sha256(latest["block"].encode()).hexdigest()[:16] == latest["receipt_sha"])


@pytest.mark.parametrize(
    "smiles,tag",
    [
        ("C1CC1", "ring3"),
        ("C1CCC1", "ring4"),
        ("P(=O)(O)(O)O", "hyperval_PS"),
        ("S(=O)(=O)O", "hyperval_PS"),
        ("[NH4+]", "formal_charge"),
        ("[Fe+2]", "metal"),
        ("[C:1][O:2]>>[O:1][C:2]", "atom_map_mismatch"),
        ("C%10CC%10", "ring3"),
        ("C" * 16, "heavy_16_30"),
        ("C" * 31, "heavy_gt30"),
    ],
)
def test_python_tagger(monkeypatch, smiles, tag):
    monkeypatch.setitem(sys.modules, "rdkit", None)
    require(tag in tag_reaction_smiles(smiles))


def test_smiles_overrides_tags():
    rows = predictions()
    for row in rows:
        row.update(smiles="C", tags=["ring3"])
    write_run(rows=rows)
    result = inspect_errors("p", "a")
    require("ring3" not in result["block"] and "heavy_le15 20/20 vs 100.0%(ns)" in result["block"])


@pytest.mark.parametrize(
    "mode,code",
    [
        ("forged", "INVALID_ERROR_RECEIPT"),
        ("missing", "INVALID_ERROR_RECEIPT"),
        ("target", "CASE_TARGETING_FORBIDDEN"),
        ("valid", None),
    ],
)
def test_reflect_function_and_cli(mode, code):
    write_run(rows=predictions())
    write_run("b", predictions())
    champion = inspect_errors("p", "a")
    latest = inspect_errors("p", "b", compare_to="a")
    sha = "forged" if mode == "forged" else None if mode == "missing" else champion["receipt_sha"]
    hypothesis = "rx000 improves" if mode == "target" else "small rings improve"
    args = (
        "p",
        "a",
        "b",
        sha,
        latest["receipt_sha"],
        hypothesis,
        "ring3",
        -0.5,
        "slice error rises",
    )
    if code:
        with pytest.raises(GuardError, match=code):
            reflect_run(*args)
    else:
        reflect_run(*args)
    command = [
        "reflect",
        "--project",
        "p",
        "--champion",
        "a",
        "--latest",
        "b",
        "--latest-sha",
        latest["receipt_sha"],
        "--hypothesis",
        hypothesis,
        "--tag",
        "ring3",
        "--predicted-slice-delta",
        "-0.5",
        "--falsifier",
        "slice error rises",
    ]
    if sha is not None:
        command += ["--champion-sha", sha]
    _, records = roots()
    before = (
        (records / "decisions.jsonl").read_bytes()
        if (records / "decisions.jsonl").exists()
        else b""
    )
    result = cli(*command)
    require(
        (result.returncode != 0 and code in result.stderr) if code else result.returncode == 0,
        result.stderr,
    )
    if not code:
        for filename in ("reflections.jsonl", "predictions.jsonl", "decisions.jsonl", "RECALL.md"):
            require((records / filename).is_file())
        require((records / "decisions.jsonl").read_bytes().startswith(before))


def discarded(fp="deadbeef12345678", count=3):
    _, records = roots()
    for seed in range(count):
        name = f"{fp}-{seed}"
        write_run(
            name,
            hyp_fingerprint=fp,
            hyp_type="scientific",
            seed=seed,
            data_hash="d",
            split_manifest_hash="s",
        )
        _append(
            records / "verdicts.jsonl", {"run_id": name, "verdict": "discard", "reason": "no gain"}
        )


def test_novelty_and_recall(monkeypatch):
    discarded()
    with pytest.raises(GuardError, match="NOVELTY_GATE_REJECTED"):
        check_novelty_gate("p", "deadbeef12345678", "scientific", ("d", "s", "v1"))
    for provenance in (("new", "s", "v1"), ("d", "new", "v1"), ("d", "s", "v2")):
        require(
            len(check_novelty_gate("p", "deadbeef12345678", "scientific", provenance)["stale"]) == 3
        )
    check_novelty_gate("p", "deadbeef12345678", "infra", ("d", "s", "v1"))
    with pytest.raises(GuardError, match="FORCE_RETEST_REASON_REQUIRED"):
        check_novelty_gate("p", "x", "scientific", (), force_retest=True)
    monkeypatch.setenv("EXPKIT_AGENT", "1")
    with pytest.raises(GuardError, match="FORCE_RETEST_FORBIDDEN"):
        check_novelty_gate("p", "x", "scientific", (), force_retest=True, retest_reason="human")
    for i in range(32):
        discarded(f"{i:016x}")
    _, records = roots()
    for rejected, expected in ((True, 11), (False, 9)):
        (records / "novelty_events.jsonl").write_text(
            "".join(json.dumps({"rejected": rejected}) + "\n" for _ in range(20))
        )
        text = compile_recall("p")
        require(
            len(text) <= 1200
            and len(text.split("REJECTED\n")[1].split("RECENT INSIGHTS")[0].splitlines())
            == expected
        )
        result = cli("recall", "--project", "p")
        require(result.returncode == 0 and result.stdout == text, result.stderr)


def test_phase2_lineage_and_pain():
    require(canonical_lineage_root("USPTO-50k") == canonical_lineage_root("USPTO_MIT") == "uspto")
    write_run("a", data_source_id="USPTO-50k")
    write_run("b", data_source_id="USPTO_MIT")
    require(check_phase2_triggers("p")["lane2_state_machine"]["distinct_lineage_roots"] == 1)
    result = cli("status", "--project", "p", "--phase2")
    require(
        result.returncode == 0 and not json.loads(result.stdout)["lane2_state_machine"]["unlocked"]
    )
    write_run("c", data_source_id="pistachio")
    _, records = roots()
    for _ in range(3):
        _append(records / "reflections.jsonl", {"scope": "candidate_general"})
    (records / "PAIN.md").write_text(
        "[replay_exam] run_id=r1\n[replay_exam] run_id=r2\n[replay_exam] run_id=r3\n"
    )
    result = cli("status", "--project", "p", "--phase2")
    state = json.loads(result.stdout)
    require(
        result.returncode == 0
        and state["lane2_state_machine"]["unlocked"]
        and state["pain_override"]["unlocked"]
    )
    require(check_phase2_triggers("p")["pain_override"]["count"] == 3)


def test_phase2_lineage_and_reflections_across_projects():
    runs_root = Path(os.environ["EXPKIT_RUNS_ROOT"])
    records_root = Path(os.environ["EXPKIT_RECORDS_ROOT"])

    def write_project_run(project, name, data_source_id):
        directory = runs_root / project / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "manifest.json").write_text(
            json.dumps(
                {
                    "run_id": name,
                    "exec_status": "ok",
                    "eval_version": "v1",
                    "data_source_id": data_source_id,
                }
            )
        )

    def write_project_config(project, data_source_id):
        directory = records_root / project
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "project.toml").write_text(f'data_source_id = "{data_source_id}"\n')
        return directory

    write_project_run("proj1", "run1", "USPTO-50k")
    write_project_run("proj2", "run2", "uspto50k")
    write_project_config("proj1", "USPTO-50k")
    write_project_config("proj2", "uspto50k")
    state = check_phase2_triggers("proj1")
    require(state["lane2_state_machine"]["distinct_lineage_roots"] == 1)
    require(not state["lane2_state_machine"]["unlocked"])

    write_project_run("proj3", "run3", "Pistachio")
    proj1_records = records_root / "proj1"
    proj3_records = write_project_config("proj3", "Pistachio")
    (proj1_records / "reflections.jsonl").write_text(
        json.dumps({"scope": "candidate_general"}) + "\n"
    )
    (proj3_records / "reflections.jsonl").write_text(
        "".join(json.dumps({"scope": "candidate_general"}) + "\n" for _ in range(2))
    )
    result = cli("status", "--project", "proj1", "--phase2")
    require(result.returncode == 0, result.stderr)
    state = json.loads(result.stdout)
    require(state["lane2_state_machine"]["distinct_lineage_roots"] == 2)
    require(state["lane2_state_machine"]["unlocked"])


def test_fingerprint_and_diff():
    require(
        len(
            {
                compute_hyp_fingerprint(
                    "change", json.dumps({"seed": s, "runtime": {"host": str(s)}, "lr": 0.1})
                )
                for s in range(3)
            }
        )
        == 1
    )
    require(derive_hyp_type(["infra/a.sh"]) == "infra")
    require(derive_hyp_type(["infra/a.sh", "modules/mod_x.py"]) == "scientific")
    require(derive_hyp_type([]) == "scientific")
    require(compute_hyp_fingerprint("a", "{}") != compute_hyp_fingerprint("b", "{}"))
    with pytest.raises(GuardError, match="MALFORMED_PREDS"):
        load_predictions(roots()[0] / "missing")


@pytest.mark.parametrize("mode", ["scientific", "mixed", "spoof", "infra", "stale", "agent"])
def test_launch_real_cli_and_function(tmp_path, monkeypatch, mode):
    from argparse import Namespace

    from expkit.launch import launch

    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=repo, capture_output=True, text=True, check=True
        ).stdout.strip()

    git("init", "-b", "main")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    (repo / "config.json").write_text('{"seed": 3, "lr": 0.1}')
    git("add", ".")
    git("commit", "-m", "base")
    git("checkout", "-b", "candidate")
    changed = ["infra/a.sh"] if mode == "infra" else ["modules/mod_x.py"]
    if mode in ("mixed", "spoof"):
        changed += ["infra/a.sh"]
    for filename in changed:
        path = repo / filename
        path.parent.mkdir(exist_ok=True)
        path.write_text("value = 1\n")
    git("add", ".")
    git("commit", "-m", "hypothesis")
    scientific = [p for p in changed if derive_hyp_type([p]) == "scientific"]
    diff = (
        git("diff", "--no-ext-diff", "--unified=0", "main", "HEAD", "--", *scientific) + "\n"
        if scientific
        else ""
    )
    fp = compute_hyp_fingerprint(diff, (repo / "config.json").read_bytes())
    discarded(fp)
    _, records = roots()
    records.mkdir(parents=True, exist_ok=True)
    (records / "project.toml").write_text(
        'data_hash = "'
        + ("new" if mode == "stale" else "d")
        + '"\nsplit_manifest_hash = "s"\neval_version = "v1"\n'
    )
    if mode == "spoof":
        monkeypatch.setenv("EXPKIT_HYP_TYPE", "infra")
    if mode == "agent":
        monkeypatch.setenv("EXPKIT_AGENT", "1")
    command = [
        "launch",
        "--project",
        "p",
        "--config",
        "config.json",
        "--seed",
        "3",
        "--python",
        sys.executable,
        "--foreground",
    ]
    if mode == "agent":
        command += ["--force-retest", "--retest-reason", "attempt"]
    command += ["--", sys.executable, "-c", "print('canary')"]
    result = cli(*command, cwd=repo)
    code = "FORCE_RETEST_FORBIDDEN" if mode == "agent" else "NOVELTY_GATE_REJECTED"
    if mode not in ("infra", "stale"):
        require(result.returncode != 0 and code in result.stderr, result.stderr)
        monkeypatch.chdir(repo)
        options = Namespace(
            project="p",
            config="config.json",
            seed=4,
            python=sys.executable,
            scale="proxy",
            stage="exploratory",
            claim=None,
            base="main",
            foreground=True,
            command=[sys.executable, "-c", "print('canary')"],
            force_retest=mode == "agent",
            retest_reason="attempt",
        )
        with pytest.raises(GuardError, match=code):
            launch(options)
    else:
        require(result.returncode == 0, result.stderr)
        manifest = json.loads((roots()[0] / result.stdout.strip() / "manifest.json").read_text())
        require(manifest["hyp_type"] == ("infra" if mode == "infra" else "scientific"))
        require(manifest["exec_status"] == "ok" and manifest["failure_class"] is None)


def test_receipt_binds_live_prediction_values():
    rows = predictions()
    write_run(rows=rows)
    before = inspect_errors("p", "a")["receipt_sha"]
    rows[-1]["y_pred"] = 1.001
    write_run(rows=rows)
    require(inspect_errors("p", "a")["receipt_sha"] != before)


@pytest.mark.parametrize(
    "field,value",
    [
        ("tag", "fake"),
        ("predicted_slice_delta", 0),
        ("predicted_slice_delta", float("nan")),
        ("hypothesis", ""),
        ("falsifier", ""),
        ("scope", "global"),
    ],
)
def test_invalid_reflection(field, value):
    write_run(rows=predictions())
    write_run("b", predictions())
    options = {
        "project": "p",
        "champion_run_id": "a",
        "latest_run_id": "b",
        "champion_sha": inspect_errors("p", "a")["receipt_sha"],
        "latest_sha": inspect_errors("p", "b", compare_to="a")["receipt_sha"],
        "hypothesis": "ring strain",
        "tag": "ring3",
        "predicted_slice_delta": -1,
        "falsifier": "error rises",
        "scope": "project",
    }
    options[field] = value
    with pytest.raises(GuardError, match="INVALID_REFLECTION"):
        reflect_run(**options)


def test_verdict_backlink_and_failure_class(tmp_path):
    from expkit.ledger import record_verdict

    write_run("a", failure_class="oom")
    record_verdict("a", "discard", "memory failure", "p", decision_id="d1")
    _, records = roots()
    verdict = json.loads((records / "verdicts.jsonl").read_text().splitlines()[-1])
    decision = json.loads((records / "decisions.jsonl").read_text().splitlines()[-1])
    require(verdict["failure_class"] == "oom" and decision["decision_id"] == "d1")
    require(decision["outcome_run_id"] == "a" and decision["event"] == "verdict")
    result = cli(
        "verdict",
        "a",
        "discard",
        "--project",
        "p",
        "--reason",
        "refuted",
        "--failure-class",
        "data_refuted",
        "--decision-id",
        "d2",
    )
    require(result.returncode == 0, result.stderr)
    require(
        json.loads((records / "decisions.jsonl").read_text().splitlines()[-1])["decision_id"]
        == "d2"
    )


@pytest.mark.parametrize(
    "text,code", [("nan loss", "nan_loss"), ("out of memory", "oom"), ("failure", "exec_failed")]
)
def test_runner_classification(tmp_path, text, code):
    from expkit.launch import runner

    directory = write_run(
        "a",
        seed=0,
        config_path="config.json",
        command=[sys.executable, "-c", f"print({text!r}); raise SystemExit(1)"],
    )
    (directory / "code").mkdir()
    require(runner(directory) == 1)
    manifest = json.loads((directory / "manifest.json").read_text())
    require(manifest["failure_class"] == code)


def test_v2_memory_opensmiles_and_edge_cases(monkeypatch, tmp_path):
    require(tag_reaction_smiles("CSc1ccccc1") == ["heavy_le15"])
    require(tag_reaction_smiles("C1Cc2ccccc2C1") == ["heavy_le15"])
    require(tag_reaction_smiles("C1COc2ccccc21") == ["heavy_le15"])
    require(tag_reaction_smiles("CCCCCCCCCc1ccccc1") == ["heavy_le15"])
    require(tag_reaction_smiles("CCCCCCCCCCc1ccccc1") == ["heavy_16_30"])
    require("metal" in tag_reaction_smiles("CC(C)C[Al]CC(C)C"))
    require("metal" in tag_reaction_smiles("C[Be]C"))
    require("metal" in tag_reaction_smiles("Cl[Ce](Cl)Cl"))
    require(
        compute_hyp_fingerprint("x", "train:\n  seed: 1")
        == compute_hyp_fingerprint("x", "train:\n  seed: 2")
    )
    require(
        compute_hyp_fingerprint("x", "split:\n  seed: 1")
        != compute_hyp_fingerprint("x", "split:\n  seed: 2")
    )
    require(compute_hyp_fingerprint("x", b'[{"seed": 1}]'))
    require(
        compute_hyp_fingerprint("---lr 0.1", "{}")
        != compute_hyp_fingerprint("---dropout 0.5", "{}")
    )
    pq = tmp_path / "preds.parquet"
    pq.write_bytes(b"PAR1xxxxPAR1")

    class Table:
        def to_pylist(self):
            return [{"split": "dev-diag", "y_true": 1.0, "y_pred": 1.0}]

    class Parquet:
        @staticmethod
        def read_table(path):
            return Table()

    monkeypatch.setitem(sys.modules, "pyarrow", type("PyArrow", (), {"parquet": Parquet})())
    with pytest.raises(GuardError) as err:
        load_predictions(tmp_path)
    require(err.value.code == "MALFORMED_PREDS")
