import datetime
import json
import math
import os
import tomllib
from importlib.resources import files
from pathlib import Path

from .audit import require_receipt
from .common import (
    DEFAULT_RECORDS_ROOT,
    DEFAULT_RUNS_ROOT,
    atomic_write_text,
    command,
    effective_exec_status,
    ensure_records_repo,
)
from .contract import validate_contract_gate
from .mlflow_sync import import_ledger_to_mlflow


def render_markdown(lines):
    return "\n".join(lines) + "\n"


def is_finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def read_metrics(run_dir):
    final_path = run_dir / "final_metrics.json"
    history_path = run_dir / "metrics.jsonl"
    try:
        final_metrics = json.loads(final_path.read_text()) if final_path.exists() else None
        if final_metrics is not None:
            if not isinstance(final_metrics, dict):
                raise ValueError("final_metrics.json must be an object")
            for name, value in final_metrics.items():
                if not isinstance(name, str) or not is_finite_number(value):
                    raise ValueError(f"final_metrics.json invalid value for {name!r}")
        if history_path.exists():
            for line_number, line in enumerate(history_path.read_text().splitlines(), 1):
                item = json.loads(line)
                if (
                    not isinstance(item, dict)
                    or not isinstance(item.get("step"), int)
                    or not isinstance(item.get("name"), str)
                    or not is_finite_number(item.get("value"))
                ):
                    raise ValueError(
                        f"metrics.jsonl line {line_number}: expected step, name, "
                        "and finite numeric value"
                    )
                if "epoch" in item and not isinstance(item["epoch"], int):
                    raise ValueError(f"metrics.jsonl line {line_number}: epoch must be an integer")
    except (ValueError, TypeError, json.JSONDecodeError) as error:
        return None, str(error)
    return final_metrics, None


def record_verdict(run_id, verdict, reason, project, failure_class=None, decision_id=None):
    runs_root = Path(os.getenv("EXPKIT_RUNS_ROOT", DEFAULT_RUNS_ROOT)) / project
    run_dir = runs_root / run_id
    manifest_path = run_dir / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError(f"unknown run_id: {run_id}")
    if not reason.strip():
        raise ValueError("reason must not be empty")
    manifest = json.loads(manifest_path.read_text())
    if verdict == "keep" and manifest.get("stage") == "scout":
        raise ValueError("SCOUT_CANNOT_KEEP: scout runs cannot be kept")
    if verdict == "keep":
        config_path = run_dir / "code" / manifest.get("config_path", "")
        recorded = manifest.get("repo_path") or manifest.get("repo_root")
        trunk_repo = Path(recorded) if recorded else None
        validate_contract_gate(
            run_dir / "code",
            claim=manifest.get("claim_id"),
            config_path=config_path,
            command=manifest.get("command"),
            manifest=manifest,
            trunk_repo=trunk_repo,
        )
    records_root = Path(os.getenv("EXPKIT_RECORDS_ROOT", DEFAULT_RECORDS_ROOT))
    ensure_records_repo(records_root, project)
    project_dir = records_root / project
    project_dir.mkdir(parents=True, exist_ok=True)
    if verdict == "keep":
        require_receipt("R4", project_dir=project_dir, root=run_dir, run_id=run_id)
    now = datetime.datetime.now().astimezone()
    user = os.getenv("USER", "unknown")
    by = f"agent:{user}" if os.getenv("EXPKIT_AGENT") == "1" else user
    failure_class = (
        failure_class
        or manifest.get("failure_class")
        or ("data_refuted" if verdict == "discard" else None)
    )
    entry = {
        "failure_class": failure_class,
        "decision_id": decision_id,
        "run_id": run_id,
        "verdict": verdict,
        "reason": reason,
        "by": by,
        "at": now.isoformat(),
    }
    with (project_dir / "verdicts.jsonl").open("a") as stream:
        stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
    if verdict == "discard":
        with (project_dir / "DEAD_ENDS.md").open("a") as stream:
            stream.write(f"- {run_id}（{manifest.get('git_branch')}，{now.date()}）\n")
            stream.write(f"  原因：{reason}\n")
    from .v2_memory import _append, compile_recall

    recall = project_dir / "RECALL.md"
    import hashlib

    _append(
        project_dir / "decisions.jsonl",
        {
            "event": "verdict",
            "ts": now.isoformat(),
            "run_id": run_id,
            "verdict": verdict,
            "failure_class": failure_class,
            "outcome_run_id": run_id,
            "decision_id": decision_id,
            "recall_sha": hashlib.sha256(
                recall.read_bytes() if recall.exists() else b""
            ).hexdigest()[:16],
        },
    )
    compile_recall(project, runs_root=runs_root.parent, records_root=records_root)


def read_project_config(project_dir):
    path = project_dir / "project.toml"
    if not path.exists():
        path.write_bytes(project_config_template())

    return tomllib.loads(path.read_text())


def project_config_template():
    return files("expkit").joinpath("templates/records__project.toml").read_bytes()


def test_read_count(project_dir, run_id):
    path = project_dir / "test_reads.jsonl"
    if not path.exists():
        return 0
    return sum(
        1
        for line in path.read_text().splitlines()
        if line.strip()
        and json.loads(line).get("run_id") == run_id
        and json.loads(line).get("event") == "start"
    )


def build_ledger(project, import_mlflow=False):
    runs_root = Path(os.getenv("EXPKIT_RUNS_ROOT", DEFAULT_RUNS_ROOT)) / project
    records_root = Path(os.getenv("EXPKIT_RECORDS_ROOT", DEFAULT_RECORDS_ROOT))
    ensure_records_repo(records_root, project)
    project_dir = records_root / project
    project_dir.mkdir(parents=True, exist_ok=True)
    config = read_project_config(project_dir)
    verdicts = {}
    verdict_path = project_dir / "verdicts.jsonl"
    if verdict_path.exists():
        for line in verdict_path.read_text().splitlines():
            item = json.loads(line)
            verdicts[item["run_id"]] = item["verdict"]
    skeletons = {
        "CLAIMS.md": "# Claims\n\nRecord claims and their supporting evidence.\n",
        "DEAD_ENDS.md": "# Dead ends\n\nRecord approaches that did not work and why.\n",
    }
    for name, body in skeletons.items():
        path = project_dir / name
        if not path.exists():
            path.write_text(body)
    rows = []
    for manifest_path in sorted(runs_root.glob("*/manifest.json")):
        manifest = json.loads(manifest_path.read_text())
        final_metrics, metrics_error = read_metrics(manifest_path.parent)
        status = effective_exec_status(manifest)
        rows.append(
            {
                **manifest,
                "final_metrics": final_metrics,
                "metrics_error": metrics_error,
                "effective_exec_status": status,
                "verdict": verdicts.get(manifest["run_id"], "pending"),
                "test_reads": test_read_count(project_dir, manifest["run_id"]),
                "effective_verdict": "crash"
                if status in ("failed", "lost")
                else verdicts.get(manifest["run_id"], "pending"),
            }
        )
    baseline_ids = set(config.get("baseline_runs", []))
    metric = config.get("primary_metric", "")
    baselines = [
        row
        for row in rows
        if row["run_id"] in baseline_ids
        and row["effective_exec_status"] == "ok"
        and row["final_metrics"]
        and metric in row["final_metrics"]
    ]
    baseline_value = (
        sum(row["final_metrics"][metric] for row in baselines) / len(baselines)
        if baselines
        else None
    )
    for row in rows:
        row["delta_vs_baseline"] = None
        row["simplicity_flag"] = None
        if row["effective_exec_status"] != "ok":
            continue
        metrics = row["final_metrics"]
        if baseline_value is None or not metric or not metrics or metric not in metrics:
            continue
        delta = metrics[metric] - baseline_value
        if not config.get("higher_is_better", True):
            delta = -delta
        row["delta_vs_baseline"] = delta
        rules = config.get("simplicity", {})
        diff = row.get("diff_vs_base") or {}
        memory_key = "peak_rss_mb"
        if (
            metrics
            and "peak_gpu_mem_mb" in metrics
            and all("peak_gpu_mem_mb" in base["final_metrics"] for base in baselines)
        ):
            memory_key = "peak_gpu_mem_mb"
            run_memory = metrics[memory_key]
            baseline_memories = [base["final_metrics"][memory_key] for base in baselines]
        else:
            run_memory = row.get(memory_key)
            baseline_memories = [base.get(memory_key) for base in baselines]
        memory_increase = False
        if run_memory is not None and all(value is not None for value in baseline_memories):
            mean_memory = sum(baseline_memories) / len(baseline_memories)
            if mean_memory > 0:
                memory_increase = run_memory / mean_memory - 1 > rules.get(
                    "max_peak_mem_increase", 0.05
                )
        if delta < config.get("delta", 0.5) and (
            diff.get("added_lines", 0) > rules.get("max_added_lines", 50) or memory_increase
        ):
            row["simplicity_flag"] = "suggest_discard"
        elif diff.get("deleted_lines", 0) > diff.get("added_lines", 0) and abs(delta) < config.get(
            "delta", 0.5
        ):
            row["simplicity_flag"] = "suggest_keep"
    failure_streaks = {}
    threshold = config.get("delta", 0.5)
    for row in rows:
        claim = row.get("claim_id")
        if not claim or row["effective_exec_status"] != "ok":
            continue
        verdict = row["verdict"]
        delta = row["delta_vs_baseline"]
        if verdict == "keep" or (verdict != "discard" and delta is not None and delta >= threshold):
            failure_streaks[claim] = 0
        elif row.get("stage") == "exploratory" and (
            verdict == "discard" or (delta is not None and delta < threshold)
        ):
            failure_streaks[claim] = failure_streaks.get(claim, 0) + 1
    for row in rows:
        row["premise_stall"] = failure_streaks.get(row.get("claim_id"), 0) >= 2
    ledger_text = "".join(json.dumps(row, sort_keys=True, allow_nan=False) + "\n" for row in rows)
    metric_names = sorted(
        {name for row in rows if row["final_metrics"] for name in row["final_metrics"]}
    )
    columns = [
        "run_id",
        "git_branch",
        "stage",
        "claim_id",
        "effective_exec_status",
        "exit_code",
        "added_lines",
        "deleted_lines",
        "effective_verdict",
        "test_reads",
        "delta_vs_baseline",
        "simplicity_flag",
        "premise_stall",
        *metric_names,
    ]
    lines = [
        "本文件由 expkit ledger build 自动生成，请勿手改",
        f"测试集累计读取 {sum(row['test_reads'] for row in rows)} 次",
    ]
    if metric and not baselines:
        lines.append("⚠ 基线无效：baseline_runs 中没有成功且含主指标的运行")
    lines.extend(
        ["", "| " + " | ".join(columns) + " |", "|" + "|".join("---" for _ in columns) + "|"]
    )
    for row in rows:
        diff = row.get("diff_vs_base") or {}
        values = [
            row.get("run_id"),
            row.get("git_branch"),
            row.get("stage"),
            row.get("claim_id"),
            row.get("effective_exec_status"),
            row.get("exit_code"),
            diff.get("added_lines"),
            diff.get("deleted_lines"),
            row["effective_verdict"],
            row["test_reads"],
            row["delta_vs_baseline"],
            row["simplicity_flag"],
            "[PREMISE_STALL]" if row["premise_stall"] else "",
        ]
        values.extend((row["final_metrics"] or {}).get(name, "") for name in metric_names)
        lines.append(
            "| "
            + " | ".join(
                "" if value is None else f"{value:.4f}" if isinstance(value, float) else str(value)
                for value in values
            )
            + " |"
        )
    markdown_text = render_markdown(lines)
    atomic_write_text(project_dir / "ledger.jsonl", ledger_text)
    atomic_write_text(project_dir / "00-实验记录.md", markdown_text)
    command("git", "add", f"{project}/", cwd=records_root)
    if command("git", "diff", "--cached", "--quiet", cwd=records_root, check=False).returncode:
        command(
            "git",
            "-c",
            "user.name=expkit",
            "-c",
            "user.email=expkit@localhost",
            "commit",
            "-m",
            f"ledger: {project} {len(rows)} runs",
            cwd=records_root,
        )
    if import_mlflow:
        import_ledger_to_mlflow(project, rows)
    return len(rows)
