import datetime
import fcntl
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import tomllib
from pathlib import Path

from ._strict_io import is_link_or_reparse, load_json_no_dups, read_bytes_no_symlink
from .audit import AuditError, audit_required, require_receipt
from .budget import check_night_budget
from .common import (
    DEFAULT_RECORDS_ROOT,
    DEFAULT_RUNS_ROOT,
    command,
    ensure_records_repo,
    git,
    tsp_environment,
    write_manifest,
)
from .contract import validate_contract_gate
from .hooks import ensure_managed_hooks
from .v2_memory import (
    canonical_lineage_root,
    check_novelty_gate,
    compute_hyp_fingerprint,
    derive_hyp_type,
)


def collect_versions(python):
    script = """import importlib.metadata, importlib.util, json, sys
versions = {"python": sys.version.split()[0]}
for name in ("torch", "rdkit", "numpy"):
    if importlib.util.find_spec(name) is None:
        versions[name] = None
    else:
        module = __import__(name)
        versions[name] = getattr(module, "__version__", None)
versions["cuda"] = (
    getattr(getattr(__import__("torch"), "version", None), "cuda", None)
    if versions["torch"]
    else None
)
packages = sorted(
    f"{distribution.metadata['Name']}=={distribution.version}"
    for distribution in importlib.metadata.distributions()
    if distribution.metadata.get("Name")
)
if not packages:
    raise RuntimeError("package inventory is empty")
versions["packages"] = packages
print(json.dumps(versions))
"""
    return json.loads(command(python, "-c", script).stdout)


def validate_python(python):
    try:
        result = command(python, "-c", "import sys; print(sys.version_info[0])", check=False)
    except OSError:
        raise RuntimeError("--python 必须是 Python 3 解释器")
    if result.returncode != 0 or result.stdout.strip() != "3":
        raise RuntimeError("--python 必须是 Python 3 解释器")


def validate_contract(root, options, config):
    if options.stage != "confirmatory":
        return None
    return validate_contract_gate(
        root,
        claim=options.claim,
        config_path=config,
        command=options.command,
        verify_manifest_data=True,
    )


def launch(options):
    repository_check = command("git", "rev-parse", "--is-inside-work-tree", check=False)
    if repository_check.returncode != 0 or repository_check.stdout.strip() != "true":
        raise RuntimeError("not a git repository")
    if getattr(options, "force_retest", False) and os.getenv("EXPKIT_AGENT") == "1":
        from .v1_guards import GuardError

        raise GuardError("FORCE_RETEST_FORBIDDEN", "agent cannot force a retest")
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
    hooks_path = command("git", "config", "--get-all", "core.hooksPath", check=False)
    if hooks_path.stdout.strip():
        raise RuntimeError("core.hooksPath must not be set")
    if (root / ".gitmodules").exists():
        raise RuntimeError("快照不包含子模块代码")
    if git("status", "--porcelain", "--untracked-files=no"):
        raise RuntimeError("tracked files have changes")
    config = Path(options.config)
    if command("git", "ls-files", "--error-unmatch", str(config), check=False).returncode:
        raise RuntimeError("config is not tracked")
    validate_python(options.python)

    records_project = Path(os.getenv("EXPKIT_RECORDS_ROOT", DEFAULT_RECORDS_ROOT)) / options.project
    runs_project = Path(os.getenv("EXPKIT_RUNS_ROOT", DEFAULT_RUNS_ROOT)) / options.project
    launched_by_agent = os.getenv("EXPKIT_AGENT") == "1"
    frozen_path = records_project / "frozen.json"
    if launched_by_agent and not frozen_path.is_file():
        raise RuntimeError("agent 只能在冻结后运行")
    launch_lock = None
    if launched_by_agent:
        ensure_records_repo(records_project.parent)
        launch_lock = (records_project / ".launch.lock").open("a")
        fcntl.flock(launch_lock, fcntl.LOCK_EX)
    if launched_by_agent or os.getenv("EXPKIT_NIGHT_ONLY") == "1":
        check_night_budget(
            records_project,
            git("branch", "--show-current"),
            options.base,
            options.stage,
            datetime.datetime.now().astimezone(),
            runs_project=runs_project,
        )
    if frozen_path.exists():
        frozen = json.loads(frozen_path.read_text())
        protected = command("git", "rev-parse", "HEAD:prepare_and_eval", check=False)
        protected_sha = protected.stdout.strip() if protected.returncode == 0 else None
        if protected_sha != frozen["protected_tree_sha"]:
            raise RuntimeError("prepare_and_eval/ 自冻结后已改动")
        if "locked_tree_sha" in frozen:
            locked = command("git", "rev-parse", "--verify", "-q", "HEAD:locked", check=False)
            if locked.returncode != 0 or locked.stdout.strip() != frozen["locked_tree_sha"]:
                raise RuntimeError("locked/ 自冻结后已改动")
        if frozen.get("require_audit") is True and not audit_required(records_project):
            raise AuditError("require_audit cannot be disabled after freeze")
    validated_contract = validate_contract(root, options, config)
    if options.stage == "confirmatory":
        require_receipt("R3", project_dir=records_project, root=root, repo=root)
    project_config = records_project / "project.toml"
    if project_config.exists():
        test_markers = tomllib.loads(project_config.read_text()).get("test_markers", [])
        config_content = config.read_text()
        for marker in test_markers:
            if marker in config_content or any(marker in value for value in options.command):
                raise RuntimeError(f"test marker '{marker}' is present in config or command")

    ledger_path = records_project / "ledger.jsonl"
    if options.stage == "exploratory" and options.claim and ledger_path.is_file():
        with ledger_path.open() as ledger:
            if any(
                row.get("claim_id") == options.claim and row.get("premise_stall")
                for row in map(json.loads, ledger)
            ):
                print(
                    f"WARNING [premise_stall]: claim '{options.claim}' has >=2 consecutive failed "
                    "runs; write down and test the shared premise on Val before trying "
                    "another variant",
                    file=sys.stderr,
                )

    git_sha = git("rev-parse", "HEAD")
    config_sha = hashlib.sha256(config.read_bytes()).hexdigest()
    run_id = (
        f"{datetime.datetime.now():%Y%m%d-%H%M%S}-{git_sha[:7]}-{config_sha[:6]}-s{options.seed}"
    )
    run_dir = Path(os.getenv("EXPKIT_RUNS_ROOT", DEFAULT_RUNS_ROOT)) / options.project / run_id
    if run_dir.exists():
        raise RuntimeError("run already exists")
    base_sha = None
    diff = None
    if command("git", "rev-parse", "--verify", options.base, check=False).returncode == 0:
        base_sha = git("merge-base", options.base, "HEAD")
        added = deleted = 0
        changed = []
        for line in command("git", "diff", "--numstat", base_sha, "HEAD").stdout.splitlines():
            additions, removals, filename = line.split("\t")
            added += int(additions) if additions != "-" else 0
            deleted += int(removals) if removals != "-" else 0
            changed.append(filename)
        diff = {
            "added_lines": added,
            "deleted_lines": deleted,
            "changed_files": changed,
        }
    protected_result = command("git", "rev-parse", "HEAD:prepare_and_eval", check=False)
    protected_tree = protected_result.stdout.strip() if protected_result.returncode == 0 else None
    diff_base = base_sha
    if diff_base is None:
        previous = command("git", "rev-parse", "--verify", "HEAD~1", check=False)
        diff_base = previous.stdout.strip() if previous.returncode == 0 else None
    changed_files = (
        command("git", "diff", "--name-only", diff_base, "HEAD").stdout.splitlines()
        if diff_base
        else []
    )
    hyp_type = derive_hyp_type(changed_files)
    scientific_files = [
        p for p in changed_files if p != str(config) and derive_hyp_type([p]) == "scientific"
    ]
    diff_text = (
        command(
            "git",
            "diff",
            "--no-ext-diff",
            "--unified=0",
            diff_base,
            "HEAD",
            "--",
            *scientific_files,
        ).stdout
        if diff_base and scientific_files
        else ""
    )
    hyp_fingerprint = compute_hyp_fingerprint(diff_text, config.read_bytes())
    provenance_config = tomllib.loads(project_config.read_text()) if project_config.exists() else {}
    split_path = root / "prepare_and_eval/split_manifest.json"
    if split_path.is_symlink() or is_link_or_reparse(split_path):
        raise RuntimeError("prepare_and_eval/split_manifest.json must not be a symlink")
    split_sha = None
    if split_path.exists():
        split_bytes, _ = read_bytes_no_symlink(
            split_path, stop_at=root, label="prepare_and_eval/split_manifest.json"
        )
        split_sha = hashlib.sha256(split_bytes).hexdigest()
    provenance = {
        "data_hash": provenance_config.get("data_hash") or protected_tree,
        "split_manifest_hash": provenance_config.get("split_manifest_hash")
        or (split_sha if split_sha is not None else protected_tree),
        "eval_version": provenance_config.get("eval_version", "v1"),
        "data_source_id": provenance_config.get("data_source_id"),
        "lineage_root": canonical_lineage_root(
            provenance_config.get("data_source_id"), provenance_config.get("lineage_root")
        ),
    }
    check_novelty_gate(
        options.project,
        hyp_fingerprint,
        hyp_type,
        tuple(provenance[k] for k in ("data_hash", "split_manifest_hash", "eval_version")),
        force_retest=getattr(options, "force_retest", False),
        retest_reason=getattr(options, "retest_reason", None),
    )
    code_dir = run_dir / "code"
    code_dir.mkdir(parents=True)
    (run_dir / "env").mkdir()
    archive = subprocess.run(["git", "archive", "HEAD"], check=True, capture_output=True)
    subprocess.run(["tar", "-x", "-C", str(code_dir)], input=archive.stdout, check=True)

    config_path = str(code_dir / config)
    training_command = [
        value.replace("{python}", options.python)
        .replace("{config}", config_path)
        .replace("{seed}", str(options.seed))
        .replace("{run_dir}", str(run_dir))
        .replace("{code_dir}", str(code_dir))
        for value in options.command
    ]
    versions = collect_versions(options.python)
    packages = "\n".join(versions.pop("packages")) + "\n"
    (run_dir / "env/packages.txt").write_text(packages)
    packages_hash = hashlib.sha256(packages.encode()).hexdigest()
    gpu_result = command(
        "nvidia-smi",
        "--query-gpu=name,uuid,driver_version",
        "--format=csv,noheader",
        check=False,
    )
    gpu = [line.strip() for line in gpu_result.stdout.splitlines()] or None
    contract_path = root / "contract.json"
    contract_extra = {}
    if contract_path.is_file():
        c_bytes = contract_path.read_bytes()
        try:
            c_obj = (
                validated_contract
                if isinstance(validated_contract, dict)
                else load_json_no_dups(c_bytes.decode("utf-8-sig"), "contract.json")
            )
        except (UnicodeDecodeError, ValueError):
            c_obj = None
        v23_keys = ("target_slices", "data_manifest", "ablation_policy")
        if isinstance(c_obj, dict) and any(k in c_obj for k in v23_keys):
            contract_extra["contract_sha256"] = hashlib.sha256(c_bytes).hexdigest()
            if split_sha is not None:
                contract_extra["split_manifest_present"] = True
                contract_extra["split_manifest_sha256"] = split_sha
    if isinstance(validated_contract, dict) and "data_manifest" in validated_contract:
        dm_path = root / str(validated_contract["data_manifest"])
        if dm_path.is_file():
            dm_bytes, _ = read_bytes_no_symlink(dm_path, stop_at=root, label="data_manifest")
            contract_extra["data_manifest_sha256"] = hashlib.sha256(dm_bytes).hexdigest()
        chosen_dr = (
            os.environ["EXPKIT_DATA_ROOT"]
            if "EXPKIT_DATA_ROOT" in os.environ
            else (
                os.environ["BASELINE_DATA_ROOT"]
                if "BASELINE_DATA_ROOT" in os.environ
                else str(root)
            )
        )
        contract_extra["data_root"] = str(Path(chosen_dr).resolve())
    manifest = {
        **provenance,
        **contract_extra,
        "hyp_type": hyp_type,
        "hyp_fingerprint": hyp_fingerprint,
        "failure_class": None,
        "run_id": run_id,
        "project": options.project,
        "scale": options.scale,
        "stage": options.stage,
        "launched_by_agent": launched_by_agent,
        "claim_id": options.claim,
        "repo_path": str(Path.cwd()),
        "git_branch": git("branch", "--show-current") or None,
        "git_sha": git_sha,
        "base_ref": options.base if base_sha else None,
        "base_sha": base_sha,
        "diff_vs_base": diff,
        "protected_tree_sha": protected_tree,
        "config_path": options.config,
        "config_sha256": config_sha,
        "seed": options.seed,
        "command": training_command,
        "python": options.python,
        "env": {**versions, "packages_sha256": packages_hash},
        "gpu": gpu,
        "host": socket.gethostname(),
        "created_at": datetime.datetime.now().astimezone().isoformat(),
        "started_at": None,
        "ended_at": None,
        "exit_code": None,
        "peak_rss_mb": None,
        "exec_status": "queued",
        "tsp_job_id": None,
        "test_read": 0,
    }
    manifest_path = run_dir / "manifest.json"
    write_manifest(manifest_path, manifest)
    if launch_lock is not None:
        fcntl.flock(launch_lock, fcntl.LOCK_UN)
        launch_lock.close()
    if options.foreground:
        runner(run_dir)
    else:
        job = command(
            "tsp",
            "-L",
            run_id,
            sys.executable,
            "-m",
            "expkit.runner",
            str(run_dir),
            env=tsp_environment(),
        ).stdout.strip()
        manifest["tsp_job_id"] = job
        write_manifest(manifest_path, manifest)
    print(run_id)


def runner(run_dir):
    run_dir = Path(run_dir)
    manifest_path = run_dir / "manifest.json"
    if not manifest_path.is_file():
        print(f"expkit: error: run manifest does not exist: {manifest_path}", file=sys.stderr)
        return 2
    manifest = json.loads(manifest_path.read_text())
    manifest["exec_status"] = "running"
    manifest["started_at"] = datetime.datetime.now().astimezone().isoformat()
    write_manifest(manifest_path, manifest)
    environment = {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "EXPKIT_RUN_DIR": str(run_dir),
        "EXPKIT_SEED": str(manifest["seed"]),
        "EXPKIT_CONFIG": str(run_dir / "code" / manifest["config_path"]),
    }
    with (run_dir / "train.log").open("w") as log:
        result = subprocess.run(
            [
                "/usr/bin/time",
                "-v",
                "-o",
                str(run_dir / "time.txt"),
                *manifest["command"],
            ],
            check=False,
            cwd=run_dir / "code",
            env=environment,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    usage = (run_dir / "time.txt").read_text()
    rss_lines = [line for line in usage.splitlines() if "Maximum resident set size" in line]
    peak_rss = int(rss_lines[0].split(":")[-1].strip()) / 1024 if rss_lines else None
    manifest.update(
        ended_at=datetime.datetime.now().astimezone().isoformat(),
        exit_code=result.returncode,
        peak_rss_mb=peak_rss,
        exec_status="ok" if result.returncode == 0 else "failed",
    )
    if result.returncode:
        blocked = run_dir / "BLOCKED.json"
        try:
            failure = (
                json.loads(blocked.read_text()).get("failure_class") if blocked.exists() else None
            )
        except (OSError, ValueError, TypeError):
            failure = "blocked_malformed"
        log_text = (run_dir / "train.log").read_text()
        manifest["failure_class"] = failure or (
            "nan_loss"
            if re.search(r"(?i)\b(?:nan|inf|-inf)\b", log_text)
            else "oom"
            if any(t in log_text for t in ("out of memory", "oom", "cuda error: memory"))
            else "exec_failed"
        )
    write_manifest(manifest_path, manifest)
    return result.returncode
