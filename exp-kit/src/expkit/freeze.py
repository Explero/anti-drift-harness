import datetime
import json
import os
from pathlib import Path

from .audit import audit_required, require_receipt
from .common import DEFAULT_RECORDS_ROOT, command, ensure_records_repo, git
from .hooks import ensure_managed_hooks


def freeze(project, refreeze=False, reason=None):
    if os.getenv("EXPKIT_AGENT") == "1":
        raise RuntimeError("freeze is unavailable when EXPKIT_AGENT=1")
    if git("rev-parse", "--is-inside-work-tree") != "true":
        raise RuntimeError("not a git repository")
    root = Path(git("rev-parse", "--show-toplevel")).resolve()
    if Path.cwd().resolve() != root:
        os.chdir(root)
    ensure_managed_hooks(root)
    protected_status = command(
        "git",
        "status",
        "--porcelain",
        "--untracked-files=all",
        "--",
        ":(top)prepare_and_eval",
        ":(top)locked",
    )
    if protected_status.stdout:
        raise RuntimeError("prepare_and_eval/ or locked/ has uncommitted or untracked changes")
    if git("status", "--porcelain"):
        raise RuntimeError("working tree must be clean to freeze")
    protected = command("git", "rev-parse", "HEAD:prepare_and_eval", check=False)
    if protected.returncode:
        raise RuntimeError("prepare_and_eval/ must exist in HEAD")
    protected_sha = protected.stdout.strip()
    locked = command("git", "rev-parse", "--verify", "-q", "HEAD:locked", check=False)
    git_sha = git("rev-parse", "HEAD")
    records_root = Path(os.getenv("EXPKIT_RECORDS_ROOT", DEFAULT_RECORDS_ROOT))
    ensure_records_repo(records_root, project)
    project_dir = records_root / project
    project_dir.mkdir(parents=True, exist_ok=True)
    require_receipt("R2", project_dir=project_dir, root=root, repo=root)
    path = project_dir / "frozen.json"
    history = []
    if path.exists():
        previous = json.loads(path.read_text())
        if previous["protected_tree_sha"] == protected_sha:
            print("已冻结")
            return
        if not refreeze or not reason or not reason.strip():
            raise RuntimeError("冻结值不同，请使用 --refreeze --reason 提供原因")
        history = previous.get("history", []) + [
            {
                **previous,
                "reason": reason,
                "recorded_at": datetime.datetime.now().astimezone().isoformat(),
            }
        ]
    record = {
        "protected_tree_sha": protected_sha,
        "git_sha": git_sha,
        "frozen_at": datetime.datetime.now().astimezone().isoformat(),
        "by": os.getenv("USER", "unknown"),
        "history": history,
        "require_audit": audit_required(project_dir),
    }
    if locked.returncode == 0:
        record["locked_tree_sha"] = locked.stdout.strip()
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n")
    command("git", "add", f"{project}/frozen.json", cwd=records_root)
    command("git", "commit", "-m", f"freeze: {project} {protected_sha[:7]}", cwd=records_root)
