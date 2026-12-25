import datetime
import json
import os
from pathlib import Path


def night_window_start(now, window):
    start_time = datetime.time.fromisoformat(window[0])
    end_time = datetime.time.fromisoformat(window[1])
    current_time = now.timetz().replace(tzinfo=None)
    end_inclusive = end_time.replace(second=59, microsecond=999999)
    if start_time < end_time:
        if start_time <= current_time <= end_inclusive:
            return now.replace(
                hour=start_time.hour, minute=start_time.minute, second=0, microsecond=0
            )
        return None
    if current_time >= start_time:
        return now.replace(hour=start_time.hour, minute=start_time.minute, second=0, microsecond=0)
    if current_time <= end_inclusive:
        previous_day = now - datetime.timedelta(days=1)
        return previous_day.replace(
            hour=start_time.hour, minute=start_time.minute, second=0, microsecond=0
        )
    return None


def check_night_budget(records_project, branch, base_ref, stage, now, runs_project):
    budget_path = Path(records_project) / "budget.json"
    if not budget_path.is_file():
        raise RuntimeError("agent launch requires budget.json")
    budget = json.loads(budget_path.read_text())
    window_start = night_window_start(now, budget["night_window"])
    if os.getenv("EXPKIT_NIGHT_ONLY") == "1" and window_start is None:
        raise RuntimeError("EXPKIT_NIGHT_ONLY launch is outside the night window")
    if window_start is None or stage != "exploratory" or branch == base_ref:
        return
    branches = set()
    for manifest_path in Path(runs_project).glob("*/manifest.json"):
        manifest = json.loads(manifest_path.read_text())
        created_at = datetime.datetime.fromisoformat(manifest["created_at"])
        local_timezone = datetime.datetime.now().astimezone().tzinfo
        if window_start.tzinfo is None:
            window_start = window_start.replace(tzinfo=local_timezone)
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=local_timezone)
        if (
            created_at >= window_start
            and manifest.get("launched_by_agent")
            and manifest.get("stage") == "exploratory"
            and manifest.get("git_branch") != manifest.get("base_ref")
        ):
            branches.add(manifest["git_branch"])
    maximum = budget["max_night_pivots"]
    if branch not in branches and len(branches) >= maximum:
        raise RuntimeError(f"本晚已开出 {len(branches)} 个探索分支，达到上限 {maximum}")
