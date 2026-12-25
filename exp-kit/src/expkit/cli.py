import argparse
import datetime
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from ._strict_io import read_strict_json_file
from .audit import AuditError, expected_target, write_receipt
from .common import (
    DEFAULT_RECORDS_ROOT,
    DEFAULT_RUNS_ROOT,
    effective_exec_status,
    ensure_records_repo,
    git,
)
from .diagnostics import build_error_diff_table
from .eval_test import eval_test
from .freeze import freeze
from .hooks import install_hooks
from .init_project import init_project
from .launch import launch
from .ledger import build_ledger, record_verdict
from .night import dispatch_night, register_night_parser
from .v1_guards import GuardError, validate
from .v2_memory import check_phase2_triggers, compile_recall, inspect_errors, reflect_run


def _main():
    parser = argparse.ArgumentParser()
    subcommands = parser.add_subparsers(dest="action", required=True)
    register_night_parser(subcommands)
    launch_parser = subcommands.add_parser("launch")
    for name in ("project", "config", "seed", "python"):
        launch_parser.add_argument(f"--{name}", required=True, type=int if name == "seed" else str)
    launch_parser.add_argument("--scale", choices=("proxy", "full"), default="proxy")
    launch_parser.add_argument(
        "--stage", choices=("exploratory", "confirmatory", "scout"), default="exploratory"
    )
    launch_parser.add_argument("--claim")
    launch_parser.add_argument("--base", default="main")
    launch_parser.add_argument("--foreground", action="store_true")
    launch_parser.add_argument("--force-retest", action="store_true")
    launch_parser.add_argument("--retest-reason")
    launch_parser.add_argument("command", nargs=argparse.REMAINDER)
    status_parser = subcommands.add_parser("status")
    status_parser.add_argument("--project")
    status_parser.add_argument("--phase2", action="store_true")
    ledger_parser = subcommands.add_parser("ledger")
    ledger_subcommands = ledger_parser.add_subparsers(dest="ledger_action", required=True)
    build_parser = ledger_subcommands.add_parser("build")
    build_parser.add_argument("--project", required=True)
    build_parser.add_argument("--no-mlflow", action="store_true")
    verdict_parser = subcommands.add_parser("verdict")
    verdict_parser.add_argument("run_id")
    verdict_parser.add_argument("verdict", choices=("keep", "discard"))
    verdict_parser.add_argument("--project", required=True)
    verdict_parser.add_argument("--reason", required=True)
    verdict_parser.add_argument("--failure-class")
    verdict_parser.add_argument("--decision-id")
    verdict_parser.add_argument("--reset-worktree")
    verdict_parser.add_argument("--ablation-json")
    verdict_parser.add_argument("--baseline-run")
    verdict_parser.add_argument("--strict-simplicity", action="store_true")
    freeze_parser = subcommands.add_parser("freeze")
    freeze_parser.add_argument("--project", required=True)
    freeze_parser.add_argument("--refreeze", action="store_true")
    freeze_parser.add_argument("--reason")
    eval_parser = subcommands.add_parser("eval-test")
    eval_parser.add_argument("--project", required=True)
    eval_parser.add_argument("--run", required=True)
    eval_parser.add_argument("command", nargs=argparse.REMAINDER)
    init_parser = subcommands.add_parser("init-project")
    init_parser.add_argument("name", nargs="?")
    init_parser.add_argument("--name", dest="project_name")
    init_parser.add_argument("--repo", required=True)
    init_parser.add_argument("--with-chem-templates", action="store_true")
    install_parser = subcommands.add_parser("install-hooks")
    install_parser.add_argument("--repo")
    install_parser.add_argument("--python")
    audit_parser = subcommands.add_parser("record-audit")
    audit_parser.add_argument("--project", required=True)
    audit_parser.add_argument("--receipt")
    audit_parser.add_argument("--gate", choices=("R2", "R3", "R4"))
    audit_parser.add_argument("--builder-model", default="codex")
    audit_parser.add_argument("--builder-session")
    audit_parser.add_argument("--auditor-model")
    audit_parser.add_argument("--auditor-session")
    audit_parser.add_argument("--inspect", nargs="+")
    audit_parser.add_argument("--run-check", action="append")
    audit_parser.add_argument("--repo", default=os.getcwd())
    audit_parser.add_argument("--run-id")
    v1_parser = subcommands.add_parser("check-v1")
    v1_parser.add_argument("input", help="JSON file containing a checks list")
    inspect_parser = subcommands.add_parser("inspect-errors")
    inspect_parser.add_argument("run_id")
    inspect_parser.add_argument("--project", required=True)
    inspect_parser.add_argument("--compare-to")
    inspect_parser.add_argument("--print-sha", action="store_true")
    inspect_parser.add_argument("--diff-table", action="store_true")
    inspect_parser.add_argument("--top-k", type=int, default=5)
    inspect_parser.add_argument("--split", default="dev-diag")
    reflect_parser = subcommands.add_parser("reflect")
    for name in ("project", "champion", "latest", "hypothesis", "tag", "falsifier"):
        reflect_parser.add_argument("--" + name, required=True)
    reflect_parser.add_argument("--champion-sha")
    reflect_parser.add_argument("--latest-sha")
    reflect_parser.add_argument("--predicted-slice-delta", type=float, required=True)
    reflect_parser.add_argument("--scope", default="project")
    reflect_parser.add_argument("--options-considered", nargs="*", default=[])
    recall_parser = subcommands.add_parser("recall")
    recall_parser.add_argument("--project", required=True)
    options = parser.parse_args()
    if options.action == "night":
        return dispatch_night(options)
    if options.action == "inspect-errors":
        if options.diff_table:
            if not options.compare_to:
                parser.error("inspect-errors --diff-table requires --compare-to")
            if options.print_sha:
                parser.error("inspect-errors --diff-table cannot be combined with --print-sha")
            diff_result = build_error_diff_table(
                options.project,
                options.run_id,
                options.compare_to,
                top_k=options.top_k,
                split=options.split,
            )
            print(diff_result["markdown"], end="")
            return 0
        if options.split != "dev-diag":
            parser.error("inspect-errors --split is only valid with --diff-table")
        result = inspect_errors(options.project, options.run_id, compare_to=options.compare_to)
        print(result["receipt_sha"] if options.print_sha else result["block"])
        return 0
    if options.action == "reflect":
        print(
            json.dumps(
                reflect_run(
                    options.project,
                    options.champion,
                    options.latest,
                    options.champion_sha,
                    options.latest_sha,
                    options.hypothesis,
                    options.tag,
                    options.predicted_slice_delta,
                    options.falsifier,
                    options.scope,
                    options.options_considered,
                )
            )
        )
        return 0
    if options.action == "recall":
        print(compile_recall(options.project), end="")
        return 0
    if options.action == "status" and options.phase2:
        if not options.project:
            parser.error("status --phase2 requires --project")
        print(json.dumps(check_phase2_triggers(options.project)))
        return 0
    if options.action == "check-v1":
        try:
            validate(json.loads(Path(options.input).read_text()))
        except GuardError as error:
            print(f"expkit: error: {error}", file=sys.stderr)
            return 1
        return 0
    if options.action == "record-audit":
        if os.getenv("EXPKIT_AGENT") == "1":
            raise AuditError("record-audit is unavailable when EXPKIT_AGENT=1")
        records_root = Path(os.getenv("EXPKIT_RECORDS_ROOT", DEFAULT_RECORDS_ROOT))
        ensure_records_repo(records_root, options.project)
        project_dir = records_root / options.project
        data = json.loads(Path(options.receipt).read_text()) if options.receipt else None
        gate = options.gate or (data.get("gate") if data else None)
        if gate in ("R2", "R3"):
            repo_root = Path(git("-C", options.repo, "rev-parse", "--show-toplevel"))
            root = repo_root
            want = expected_target(gate, repo=repo_root)
        elif gate == "R4":
            rid = options.run_id or data.get("target_id")
            root = (
                Path(os.getenv("EXPKIT_RUNS_ROOT", DEFAULT_RUNS_ROOT))
                / options.project
                / str(rid)
            )
            if not (root / "manifest.json").is_file():
                raise AuditError("run manifest does not exist")
            want = expected_target("R4", run_id=str(rid))
        else:
            raise AuditError("receipt gate is required")
        if data is None:
            required = {
                "--builder-session": options.builder_session,
                "--auditor-model": options.auditor_model,
                "--auditor-session": options.auditor_session,
                "--inspect": options.inspect,
                "--run-check": options.run_check,
            }
            missing = [name for name, value in required.items() if not value]
            if missing:
                raise AuditError(
                    "direct audit requires " + ", ".join(missing) + " when --receipt is omitted"
                )
            inspected_files = []
            for raw_path in options.inspect:
                path = Path(raw_path)
                if path.is_absolute() or ".." in path.parts:
                    raise AuditError(f"invalid inspected path: {raw_path}")
                full_path = (root / path).resolve()
                if not full_path.is_file() or not full_path.is_relative_to(root.resolve()):
                    raise AuditError(f"inspected file is missing or escapes root: {raw_path}")
                inspected_files.append(
                    {"path": raw_path, "sha256": hashlib.sha256(full_path.read_bytes()).hexdigest()}
                )
            executed_checks = []
            for check in options.run_check:
                result = subprocess.run(
                    check,
                    shell=True,
                    cwd=root,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                if result.returncode != 0:
                    raise AuditError(f"audit check failed ({result.returncode}): {check}")
                evidence = (result.stdout + result.stderr).strip() or "(no output)"
                executed_checks.append(
                    {"cmd": check, "exit_code": result.returncode, "evidence_snippet": evidence}
                )
            data = {
                "schema": 1,
                "gate": gate,
                "target_id": want,
                "builder_model": options.builder_model,
                "auditor_model": options.auditor_model,
                "builder_session_id": options.builder_session,
                "auditor_session_id": options.auditor_session,
                "verdict": "PASS",
                "inspected_files": inspected_files,
                "executed_checks": executed_checks,
            }
        print(
            write_receipt(
                data, project_dir=project_dir, root=root, want_target=want, expected_gate=gate
            )
        )
        return
    if options.action == "launch":
        options.command = options.command[1:] if options.command[:1] == ["--"] else options.command
        if not options.command:
            parser.error("launch requires a command after --")
        launch(options)
        return
    if options.action == "init-project":
        if bool(options.name) == bool(options.project_name):
            init_parser.error("provide one project name as a positional argument or --name")
        init_project(
            options.project_name or options.name,
            options.repo,
            with_chem_templates=options.with_chem_templates,
        )
        return
    if options.action == "install-hooks":
        install_hooks(options.python, options.repo)
        return
    if options.action == "ledger":
        try:
            build_ledger(options.project, import_mlflow=not options.no_mlflow)
        except RuntimeError as error:
            print(f"MLflow import failed: {error}", file=sys.stderr)
            return 1
        return 0
    if options.action == "verdict":
        ablation_runs = None
        if options.ablation_json:
            ab_path = Path(options.ablation_json)
            try:
                ablation_runs, _, _ = read_strict_json_file(
                    ab_path, options.ablation_json, stop_at=ab_path.parent
                )
            except (OSError, ValueError) as error:
                raise ValueError(f"invalid --ablation-json file: {error}") from error
            if not isinstance(ablation_runs, dict):
                raise ValueError("invalid --ablation-json file: must be a JSON object")
        record_verdict(
            options.run_id,
            options.verdict,
            options.reason,
            options.project,
            failure_class=options.failure_class,
            decision_id=options.decision_id,
            reset_worktree=options.reset_worktree,
            ablation_runs=ablation_runs,
            baseline_run_id=options.baseline_run,
            strict_simplicity=options.strict_simplicity,
        )
        return
    if options.action == "freeze":
        freeze(options.project, refreeze=options.refreeze, reason=options.reason)
        return
    if options.action == "eval-test":
        options.command = options.command[1:] if options.command[:1] == ["--"] else options.command
        if not options.command:
            parser.error("eval-test requires a command after --")
        return eval_test(options.project, options.run, options.command)

    runs_root = Path(os.getenv("EXPKIT_RUNS_ROOT", DEFAULT_RUNS_ROOT))
    print("run_id project stage git_branch exec_status exit_code started_at duration peak_rss_mb")
    for manifest_path in sorted(runs_root.glob("*/*/manifest.json")):
        manifest = json.loads(manifest_path.read_text())
        if options.project and manifest["project"] != options.project:
            continue
        status = effective_exec_status(manifest)
        started = manifest["started_at"]
        ended = manifest["ended_at"]
        duration = ""
        if started and ended:
            begin = datetime.datetime.fromisoformat(started)
            finish = datetime.datetime.fromisoformat(ended)
            duration = str(int((finish - begin).total_seconds()))
        print(
            manifest["run_id"],
            manifest["project"],
            manifest["stage"],
            manifest["git_branch"],
            status,
            manifest["exit_code"],
            started,
            duration,
            manifest["peak_rss_mb"],
        )


def main():
    try:
        return _main()
    except (RuntimeError, ValueError) as error:
        print(f"expkit: error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
