import datetime
import json
import os
from pathlib import Path

from .common import DEFAULT_RUNS_ROOT


def import_ledger_to_mlflow(project, rows):
    try:
        _import_ledger_to_mlflow(project, rows)
    except Exception as error:
        raise RuntimeError(str(error)) from error


def _import_ledger_to_mlflow(project, rows):
    import mlflow

    tracking_uri = os.getenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:5000")
    client = mlflow.tracking.MlflowClient(tracking_uri=tracking_uri)
    experiment_name = f"expkit-{project}"
    experiment = client.get_experiment_by_name(experiment_name)
    experiment_id = (
        experiment.experiment_id if experiment else client.create_experiment(experiment_name)
    )
    now = int(datetime.datetime.now().timestamp() * 1000)
    runs_root = Path(os.getenv("EXPKIT_RUNS_ROOT", DEFAULT_RUNS_ROOT)) / project
    for row in rows:
        status = row["effective_exec_status"]
        if status in ("queued", "running"):
            continue
        run_id = row["run_id"]
        existing = client.search_runs(
            [experiment_id], filter_string=f"tags.expkit.run_id = '{run_id}'", max_results=1
        )
        tags = {
            "expkit.run_id": run_id,
            "expkit.effective_verdict": row["effective_verdict"],
            "expkit.simplicity_flag": row["simplicity_flag"] or "",
            "expkit.effective_exec_status": status,
        }
        if existing:
            existing_tags = existing[0].data.tags
            for key, value in tags.items():
                if existing_tags.get(key) != value:
                    client.set_tag(existing[0].info.run_id, key, value)
            continue
        run_dir = runs_root / run_id
        m = run_dir / "metrics.jsonl"
        history = [json.loads(line) for line in m.read_text().splitlines()] if m.exists() else []
        max_step = max((item["step"] for item in history), default=0)
        started_at = (
            int(datetime.datetime.fromisoformat(row["started_at"]).timestamp() * 1000)
            if row.get("started_at")
            else now
        )
        run = client.create_run(experiment_id, start_time=started_at, tags=tags)
        for key in ("stage", "scale", "seed", "git_sha", "git_branch", "config_path", "claim_id"):
            client.log_param(run.info.run_id, key, "" if row.get(key) is None else row[key])
        for item in history:
            client.log_metric(
                run.info.run_id,
                item["name"],
                item["value"],
                timestamp=started_at,
                step=item["step"],
            )
        for key, value in (row["final_metrics"] or {}).items():
            client.log_metric(run.info.run_id, key, value, timestamp=started_at, step=max_step)
        end_time = (
            int(datetime.datetime.fromisoformat(row["ended_at"]).timestamp() * 1000)
            if row.get("ended_at")
            else now
        )
        mlflow_status = "FINISHED" if status == "ok" else "FAILED"
        client.set_terminated(run.info.run_id, status=mlflow_status, end_time=end_time)
