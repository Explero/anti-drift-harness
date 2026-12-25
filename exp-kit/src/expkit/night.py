"""Human-owned overnight queue with external verification and one active job."""

import datetime as dt
import fcntl
import hashlib
import json
import math
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
import xml.etree.ElementTree as ET
from contextlib import nullcontext, suppress
from functools import partial
from pathlib import Path
from zoneinfo import ZoneInfo

from . import common
from .budget import night_window_start
from .common import command, write_manifest
from .protected_paths import touches_protected_path

PUBLIC = "arm enqueue tick verify promote reject reset-unknown report"
ROLES = ("worker", "verify", "experiment")
PRIVATE = ("_worker", "_verify", "_receipt")
HUMAN = set(PUBLIC.split()) - {"tick", "report"}
FORBIDDEN_NAMES = (
    ".. tests locked gates prepare_and_eval .git .gitmodules .gitattributes conftest.py "
    "pyproject.toml ruff.toml .ruff.toml pytest.ini setup.cfg tox.ini sitecustomize.py "
    "usercustomize.py"
)
FORBIDDEN = frozenset(FORBIDDEN_NAMES.split())
GIT_CONFIG = ("core.hooksPath=/dev/null", "core.quotePath=false", "core.fsmonitor=false")
GIT = ["git", "--no-replace-objects", *(f for c in GIT_CONFIG for f in ("-c", c))]
IDENTITY = ("-c", "user.name=ExpKit", "-c", "user.email=expkit@localhost")
SYSTEMCTL = ("systemctl", "--user")
UNIT_DIR = Path(__file__).resolve().parents[2] / "ops/systemd"
OFFLINE = {"PIP_NO_INDEX": "1", "PIP_REQUIRE_VIRTUALENV": "1", "UV_OFFLINE": "1"}
AGENT = {"EXPKIT_AGENT": "1", "EXPKIT_NIGHT_ONLY": "1", **OFFLINE}
ERRORS = (OSError, ValueError, RuntimeError, subprocess.SubprocessError, ET.ParseError)
PYTEST_FLAGS = "-p no:cacheprovider -o junit_family=xunit1"
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
PATCH_LIMIT = 4 * 1024**2
STEPS = ("snapshot", "scope", "restore", "pytest", "protected", "archive")

PYTEST_RUNNER = """
import importlib
import sys
from pathlib import Path

if name := sys.argv.pop(1):
    module = importlib.import_module(name)
    paths = [*getattr(module, "__path__", ()), getattr(module, "__file__", None)]
    paths = list(filter(None, paths))
    print(f"{name} __file__/__path__: {paths}", file=sys.stderr)
    if not paths or any(Path.cwd() not in Path(p).resolve().parents for p in paths):
        raise ImportError(f"{name} resolves outside the verifier")
import pytest
raise SystemExit(pytest.main(sys.argv[1:]))
"""


def register_night_parser(subcommands):
    actions = subcommands.add_parser("night").add_subparsers(
        dest="night_action", required=True, metavar="{" + PUBLIC.replace(" ", ",") + "}"
    )
    req = {"required": True}
    grouped = {
        "arm": (
            ("repo project tz window codex-home conda-prefix python systemd-dir", req),
            ("base", {"choices": ["main"], "default": "main"}),
            ("tsp-service", {"default": "tsp-server.service"}),
        ),
        "enqueue": (
            ("id", req),
            ("prompt overlay cmd project metric", {}),
            ("kind", {**req, "choices": ("bugfix", "refactor", "experiment")}),
            ("scope target-test", {"action": "append", "default": []}),
            ("gpu higher-is-better", {"action": "store_true"}),
            ("baseline-val delta", {"type": float}),
            ("timeout-sec", {"type": int, "default": 60}),
        ),
        "verify": (("branch data-root", {}), ("base", {"choices": ["main"]})),
        "_receipt": (("role", {"choices": ROLES, **req}),),
    }
    for name in (*PUBLIC.split(), *PRIVATE):
        parser = actions.add_parser(name)
        options = [("state-dir", {"type": Path}), ("now", {}), *grouped.get(name, ())]
        if name in {"verify", "promote", "reject", *PRIVATE}:
            options.append(("task", req))
        if name in {"promote", "reject", "reset-unknown"}:
            options.append(("reason", {}))
        for names, options_for_name in options:
            for option in names.split():
                parser.add_argument("--" + option, **options_for_name)


def git_env():
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return dict(env, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")


def git(repo, *args, env=None):
    return command(*GIT, *args, cwd=repo, env=env or git_env()).stdout.rstrip("\n")


def read(path):
    return json.loads(path.read_bytes())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def local_time(value, tz):
    zone = ZoneInfo(tz)
    if not (value := value or os.getenv("EXPKIT_NIGHT_NOW")):
        return dt.datetime.now(zone)
    now = dt.datetime.fromisoformat(value)
    return (now if now.tzinfo else now.replace(tzinfo=zone)).astimezone(zone)


def night_id(now):
    return (now - dt.timedelta(hours=12)).date().isoformat()


def enough_disk(root):
    free = shutil.disk_usage(root).free
    return min(free, int(os.getenv("EXPKIT_NIGHT_DISK_FREE_BYTES", free))) >= 20 * 1024**3


def refs(repo):
    tags = git(repo, "for-each-ref", "--format=%(refname) %(objectname)", "refs/tags/baseline/")
    return git(repo, "rev-parse", "refs/heads/main"), dict(row.split() for row in tags.splitlines())


def pins(root, m):
    repo, config, budget, conda, units = map(Path, m["inputs"])
    git_dir = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    paths = [config, budget, repo / "contract.json", git_dir / "config"]
    paths.extend((root / "proposal_schema.json", conda / "conda-meta/history"))
    folders = [repo / p for p in ("locked", "gates", "prepare_and_eval")]
    folders += [git_dir / "hooks", Path(__file__).parent, root / "test_overlays"]
    folders.append(root / "pinned_verifier")
    for folder in folders:
        paths.extend(p for p in folder.rglob("*") if p.is_file() and p.suffix != ".pyc")
    paths.extend(units / (m["prefix"] + unit.name) for unit in UNIT_DIR.iterdir())
    for pattern in ("*.pth", "*.dist-info/METADATA", "*.dist-info/RECORD"):
        paths.extend(conda.glob(f"lib/python*/site-packages/{pattern}"))
    return {str(path): digest(path) for path in paths}


def integrity(root, m, s, live_main=None):
    if digest(root / "night_manifest.json") != s["manifest_pin"]:
        raise RuntimeError("night manifest drift")
    main, tags = m["main_oid"], m["baseline_tags"]
    if refs(root / "mirror.git") != (main, tags) or refs(m["repo"]) != (live_main or main, tags):
        raise RuntimeError("main or baseline ref drift")
    if pins(root, m) != m["pins"]:
        raise RuntimeError("pinned inputs drift (including Conda)")


def readonly(*paths):
    command("chmod", "-R", "a-w", *paths)


def publish(root, m, s):
    m["pins"] = pins(root, m)
    path = root / "night_manifest.json"
    write_manifest(path, m)
    readonly(path)
    s["manifest_pin"] = digest(path)
    write_manifest(root / "state.json", s)


def arm(root, o):
    if (root / "night_manifest.json").exists():
        raise RuntimeError("night already armed")
    repo, conda, units = (Path(p).resolve() for p in (o.repo, o.conda_prefix, o.systemd_dir))
    config = Path(o.codex_home).resolve() / "config.toml"
    records = os.getenv("EXPKIT_RECORDS_ROOT", common.DEFAULT_RECORDS_ROOT)
    budget = Path(records, o.project, "budget.json").resolve()
    version = re.search(r"(\d+)\.(\d+)\.(\d+)", command("codex", "--version").stdout)
    if not version or tuple(map(int, version.groups())) < (0, 149, 0):
        raise RuntimeError("Codex >= 0.149.0 required")
    settings = tomllib.loads(config.read_text())
    if settings.get("web_search") != "disabled" or settings.get("mcp_servers"):
        raise RuntimeError("disable Codex web_search and MCP servers")
    if not enough_disk(root):
        raise RuntimeError("arm requires 20 GiB free disk space")
    window = o.window.split(",")
    start, end = map(dt.time.fromisoformat, window)
    if start == end or window != read(budget)["night_window"]:
        raise ValueError("night window must match the pinned project budget")
    main, tags = refs(repo)
    m = {"repo": str(repo), "main_oid": main, "baseline_tags": tags, "tz": o.tz}
    m.update(night_window=window, python=os.path.abspath(o.python), project=o.project)
    prefix = m["prefix"] = os.getenv("EXPKIT_NIGHT_UNIT_PREFIX", "")
    m["worker_cmd"] = json.loads(os.getenv("EXPKIT_NIGHT_WORKER_CMD", "null"))
    m["inputs"] = list(map(str, (repo, config, budget, conda, units)))
    m["runs"] = str(Path(os.getenv("EXPKIT_RUNS_ROOT", common.DEFAULT_RUNS_ROOT)).resolve())
    m["data_root"] = os.getenv("EXPKIT_DATA_ROOT")
    mirror = root / "mirror.git"
    git(root, "init", "--bare", "-b", "main", mirror)
    git(repo, "push", "--atomic", mirror, "refs/heads/main", *tags)
    if refs(mirror) != (main, tags) or refs(repo) != (main, tags):
        raise RuntimeError("repository refs drifted during arm")
    verifier, overlays = root / "pinned_verifier", root / "test_overlays"
    verifier.mkdir(exist_ok=True)
    overlays.mkdir(exist_ok=True)
    trusted = Path.home() / ".gemini/config/hooks"
    anchor = Path(os.getenv("EXPKIT_BASELINE_ANCHOR", trusted / "baseline_anchor.py"))
    sources = {"baseline_anchor.py": anchor, "protected_paths.py": trusted / "protected_paths.py"}
    capture = partial(subprocess.run, cwd=repo, env=git_env(), capture_output=True, check=False)
    for name, source in sources.items():
        blob = capture((*GIT, "show", f"{main}:{name}"))
        (verifier / name).write_bytes(source.read_bytes() if blob.returncode else blob.stdout)
    schema = root / "proposal_schema.json"
    write_manifest(schema, {"type": "object", "required": ["task_id", "summary"]})
    readonly(schema, overlays, verifier)
    for unit in UNIT_DIR.iterdir():
        if not (target := units / (prefix + unit.name)).exists():
            shutil.copyfile(unit, target)
    command(*SYSTEMCTL, "daemon-reload")
    command(*SYSTEMCTL, "start", prefix + o.tsp_service)
    s = {"night_id": night_id(local_time(o.now, o.tz)), "night_status": "armed", "tasks": []}
    s.update(halt_reason=None, active=None)
    publish(root, m, s)
    command(*SYSTEMCTL, "start", prefix + "night-tick.timer", prefix + "night-report.timer")


def check_scope(scopes):
    seen = []
    for raw in scopes:
        path = Path(raw)
        invalid = not path.parts or path.is_absolute() or "\\" in raw
        parts = (p.casefold() for p in path.parts)
        if invalid or any(p in FORBIDDEN or p.endswith(".pth") for p in parts):
            raise ValueError(f"forbidden scope: {raw}")
        if any(path.is_relative_to(p) or p.is_relative_to(path) for p in seen):
            raise ValueError(f"overlapping scope: {raw}")
        seen.append(path)


def python_env(clone=None):
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTHON")}
    path = os.pathsep.join(map(str, (clone / "src", clone))) if clone else ""
    return dict(env, **OFFLINE, PYTHONPATH=path, PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1")


def pytest_ids(clone, junit, m, task, rc, log=None, package=""):
    junit.unlink(missing_ok=True)
    env = python_env(clone)
    env.update(PYTEST_ADDOPTS="", PYTEST_PLUGINS="", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
    with tempfile.TemporaryDirectory(dir=clone.parent) as temp:
        output = Path(temp) / f"verify-{secrets.token_hex(8)}" / junit.name
        args = (*PYTEST_FLAGS.split(), f"--junitxml={output}")
        argv = (m["python"], "-s", "-B", "-c", PYTEST_RUNNER, package, *args)
        run = command(*argv, cwd=clone, env=env, check=False, timeout=task["timeout_sec"])
        if log:
            log.write(f"pytest {shlex.join(args)} rc={run.returncode}\n{run.stdout}{run.stderr}")
        if output.is_file():
            shutil.copyfile(output, junit)
    if run.returncode != rc or not junit.is_file():
        raise RuntimeError(f"{junit.stem} expected {int(rc)}, got {run.returncode}: {run.stderr}")
    passed, failed = set(), set()
    for case in ET.parse(junit).iter("testcase"):
        path = case.attrib["file"]
        klass = case.attrib["classname"].removeprefix(path.removesuffix(".py").replace("/", "."))
        node = "::".join(filter(None, (path, *klass.lstrip(".").split("."), case.attrib["name"])))
        if case.find("error") is not None:
            raise RuntimeError(f"pytest error in {node}")
        if case.find("skipped") is None:
            (failed if case.find("failure") is not None else passed).add(node)
    required = set(task["target_test"])
    if not (passed or failed) or (failed != required if rc else failed or required - passed):
        raise RuntimeError(f"{junit.stem} collected IDs or target regression changed")
    return passed


def copy_overlay(overlay, clone):
    for path in overlay.rglob("*"):
        rel = path.relative_to(overlay)
        dst = clone / rel
        unsafe = path.is_symlink() or dst != dst.resolve() or rel.parts[0] != "tests"
        if unsafe or any(p.casefold() in FORBIDDEN for p in rel.parts[1:]):
            raise ValueError(f"forbidden overlay path: {rel}")
        if path.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            with dst.open("xb") as target:
                target.write(path.read_bytes())


def enqueue(root, o, m, s):
    check_scope(o.scope)
    duplicate = any(task["id"] == o.id for task in s["tasks"])
    if duplicate or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}", o.id):
        raise ValueError("invalid or duplicate task ID")
    if o.timeout_sec <= 0 or (o.kind == "bugfix" and (not o.overlay or not o.target_test)):
        raise ValueError("positive timeout required; bugfix needs overlay and target tests")
    excluded = {"state_dir", "action", "night_action", "now"}
    task = {k: v for k, v in vars(o).items() if k not in excluded}
    task.update(dict.fromkeys(["backoff_until", "verified_sha", "branch", "last_error", "verdict"]))
    task.update(status="pending", attempts_charged=0, spawn_seq=0, r4_reasons=[])
    evidence = root / "evidence" / o.id
    evidence.mkdir(parents=True)
    clone, overlay = root / "clones" / o.id, root / "test_overlays" / o.id
    try:
        if o.kind == "experiment":
            finite = all(v is not None and math.isfinite(v) for v in (o.baseline_val, o.delta))
            if not finite or o.delta <= 0 or not o.metric or o.project != m["project"]:
                raise ValueError("experiment requires a pinned project and finite metric threshold")
            task["cmd"] = shlex.split(o.cmd or "")
            if not task["cmd"]:
                raise ValueError("experiment requires a command")
            if o.gpu:
                python = Path(m["inputs"][3]) / "bin/python"
                probe = "import torch; raise SystemExit(not torch.cuda.is_available())"
                command(python, "-E", "-B", "-c", probe)
        else:
            git(root, "clone", "--no-hardlinks", root / "mirror.git", clone)
            staged = evidence / "overlay"
            if o.overlay:
                copy_overlay(shutil.copytree(o.overlay, staged, symlinks=True), clone)
            rc, junit = o.kind == "bugfix", evidence / "baseline.xml"
            task["base_passed_ids"] = sorted(pytest_ids(clone, junit, m, task, rc))
            integrity(root, m, s)
            if o.overlay:
                overlay.parent.chmod(0o700)
                try:
                    staged.rename(overlay)
                    readonly(overlay)
                finally:
                    readonly(overlay.parent)
        s["tasks"].append(task)
        publish(root, m, s)
    except ERRORS:
        shutil.rmtree(clone, ignore_errors=True)
        shutil.rmtree(evidence, ignore_errors=True)
        raise


def snapshot(clone, evidence, tree, work):
    if work.resolve() != work or not work.is_dir():
        raise RuntimeError("invalid worker worktree")
    with tempfile.TemporaryDirectory(prefix="expkit-idx-", dir=clone.parent) as temp:
        env = dict(git_env(), GIT_DIR=str(clone / ".git"), GIT_INDEX_FILE=str(Path(temp) / "index"))
        capture = partial(git, work, env=env)
        capture("read-tree", tree)
        ignored = capture("ls-files", "-oiz", "--exclude-standard")
        (evidence / "ignored_files.txt").write_text(ignored.replace("\0", "\n"))
        changes = capture("status", "--porcelain", "-z", "-uall", "--no-renames").split("\0")
        size = sum((work / row[3:]).lstat().st_size for row in changes if row and row[1] != "D")
        if size > PATCH_LIMIT:
            raise RuntimeError("snapshot size exceeds 4 MiB")
        capture("add", "-A")
        diff = ("diff", "--cached", "--no-renames", "--no-ext-diff", "--no-textconv")
        argv = (*GIT, *diff, "--binary", "--full-index", tree)
        with subprocess.Popen(argv, cwd=work, env=env, stdout=subprocess.PIPE) as process:
            patch = process.stdout.read(PATCH_LIMIT + 1)
            if len(patch) > PATCH_LIMIT:
                process.kill()
                raise RuntimeError("patch size exceeds 4 MiB")
            if process.wait():
                raise RuntimeError("git could not materialize snapshot")
        stat = capture(*diff, "--numstat", "-z", tree)
        raw = capture(*diff, "--raw", tree)
        source_diff = capture(*diff, "-U0", tree, "--", "src/")
        proposed = capture("write-tree")
    (evidence / "worktree.patch").write_bytes(patch)
    rows = [row.split("\t", 2) for row in stat.split("\0") if row]
    (evidence / "numstat.txt").write_text(stat.replace("\0", "\n"))
    if re.search(r"^:(120000|160000) |^:\d+ (120000|160000) ", raw, re.MULTILINE):
        raise RuntimeError("symlink or submodule change")
    if any(a == "-" for a, _, _ in rows):
        raise RuntimeError("binary change")
    if sum(int(a) + int(b) for a, b, _ in rows) > 300:
        raise RuntimeError("diff exceeds 300 LOC")
    tokens = ("os._exit", "sys.argv", "_pytest", "junit")
    lines = "\n".join(re.findall(r"^\+(?!\+\+).*", source_diff, re.MULTILINE))
    reasons = [f"added src/ line contains {token}" for token in tokens if token in lines]
    return proposed, [path for _, _, path in rows], reasons


def verify(root, m, s, task, *, candidate=None, data_root=None):
    tid = task["id"]
    evidence, overlay = root / "evidence" / tid, root / "test_overlays" / tid
    base = refs(m["repo"])[0] if candidate else m["main_oid"]
    integrity(root, m, s, base)
    mirror = root / "mirror.git"
    log_path = evidence / "verify.log"
    with tempfile.TemporaryDirectory(dir=root) as temp, log_path.open("w") as log:
        clone = Path(temp) / "code"
        checkout = partial(git, clone)
        git(root, "clone", "--no-hardlinks", m["repo"] if candidate else mirror, clone)
        checkout("checkout", "--detach", base)
        contract = read(clone / "contract.json")
        package = contract.get("smoke_import_pkg", "")
        if overlay.is_dir():
            copy_overlay(overlay, clone)
        checkout("add", "-A")
        tree, baseline = checkout("write-tree"), task["base_passed_ids"]
        rc, branch = int(task["kind"] == "bugfix"), candidate or f"night/{tid}"
        if candidate:
            rebased = checkout("rev-parse", f"refs/remotes/origin/{candidate}")
            checkout("merge-base", "--is-ancestor", base, rebased)
            baseline = sorted(pytest_ids(clone, evidence / "baseline.xml", m, task, rc))
            checkout("read-tree", "--reset", "-u", rebased)
        work = clone if candidate else root / "clones" / tid
        proposed, changed, reasons = snapshot(clone, evidence, tree, work)
        blocked = evidence / "BLOCKED.json"
        if not candidate and blocked.is_file():
            raise RuntimeError("worker blocked: " + str(read(blocked).get("reason", "")))
        if not changed:
            raise RuntimeError("empty no-op diff")
        check_scope(changed)
        scopes = tuple(map(Path, task["scope"]))
        if any(not any(p.is_relative_to(q) for q in scopes) for p in map(Path, changed)):
            raise RuntimeError("out-of-scope edit")
        if not candidate:
            proposal = read(evidence / "proposal.json")
            required = read(root / "proposal_schema.json")["required"]
            fields = [proposal.get(key) for key in required] if isinstance(proposal, dict) else []
            complete = fields and all(isinstance(v, str) and v.strip() for v in fields)
            if not complete or proposal.get("task_id") != tid:
                raise RuntimeError("invalid proposal manifest")
        plan = (("junit.xml", proposed, 0), ("reverse-sentinel.xml", tree, 1))
        for filename, desired, expected in plan[: 1 + rc]:
            checkout("read-tree", "--reset", "-u", desired)
            checkout("clean", "-fdx")
            passed = pytest_ids(clone, evidence / filename, m, task, expected, log, package)
            if not expected and not set(baseline) <= passed:
                raise RuntimeError("pytest baseline collected IDs regressed")
            checkout("add", "-A")
            if checkout("write-tree") != desired:
                raise RuntimeError("verification changed the tested tree")
        checkout("read-tree", "--reset", "-u", proposed)
        checkout("clean", "-fdx")
        targets = [p for p in changed if p.endswith((".py", ".pyi")) and (clone / p).is_file()]
        if targets:
            command("ruff", "check", "--no-cache", "--", *targets, cwd=clone)
        checkout(*IDENTITY, "commit", "--no-gpg-sign", "-m", f"night {tid}")
        reasons += touches_protected_path(changed, contract)[1]
        script = root / "pinned_verifier/baseline_anchor.py"
        anchor = [m["python"], "-E", "-B", script, "--repo", clone, "--integration-base", base]
        if data := data_root or m["data_root"]:
            anchor += ["--data-root", data]
        result = command(*anchor, env=python_env(), check=False)
        detail = result.stdout + result.stderr
        log.write(detail)
        if result.returncode:
            raise RuntimeError(f"baseline anchor rejected candidate: {detail.strip()}")
        integrity(root, m, s, base)
        if candidate:
            sha = git(m["repo"], "rev-parse", f"refs/heads/{branch}")
            if sha != rebased or checkout("rev-parse", f"{sha}^{{tree}}") != proposed:
                raise RuntimeError("rebased candidate drift")
        else:
            checkout("push", mirror, f"HEAD:refs/heads/{branch}")
            sha = checkout("rev-parse", "HEAD")
        report = {"steps": STEPS, "base_passed_ids": baseline, "branch": branch}
        report.update(verified_sha=sha, r4_reasons=reasons)
        write_manifest(evidence / "verify_result.json", report)
        return report


def receipt(root, task, role):
    values = {name: os.getenv(name) for name in ("SERVICE_RESULT", "EXIT_CODE", "EXIT_STATUS")}
    if not values["SERVICE_RESULT"]:
        raise RuntimeError("receipt requires a service exit")
    values["boot_id"] = BOOT_ID.read_text().strip()
    write_manifest(root / "evidence" / task / f"receipt_{role}_{time.time_ns()}.json", values)


def worker(root, m, s, task):
    integrity(root, m, s)
    if not (argv := m["worker_cmd"]):
        raise RuntimeError("configure EXPKIT_NIGHT_WORKER_CMD before arming")
    task_id = task["id"]
    evidence = root / "evidence" / task_id
    clone = root / "clones" / task_id
    env = os.environ | AGENT
    env.update(EXPKIT_TASK_ID=task_id, EXPKIT_WORKER_PROMPT=task["prompt"] or "")
    env.update(EXPKIT_WORKER_CLONE=str(clone), EXPKIT_WORKER_EVIDENCE=str(evidence))
    env["EXPKIT_WORKER_PROPOSAL"] = str(evidence / "proposal.json")
    env["EXPKIT_WORKER_EVENTS"] = str(evidence / "events.jsonl")
    os.chdir(clone)
    os.execvpe(argv[0], argv, env)


def run_dir(m, task):
    return Path(m["runs"]) / task["project"] / task["run_id"]


def experiment_command(root, m, task, unit):
    task["run_id"] = f"night-{task['id']}-{time.time_ns()}"
    run = run_dir(m, task)
    run.mkdir(parents=True)
    manifest = {key: task[key] for key in ("run_id", "project")}
    now = dt.datetime.now().astimezone().isoformat()
    manifest.update(command=task["cmd"], git_sha=m["main_oid"], git_branch="main", base_ref="main")
    manifest.update(stage="exploratory", launched_by_agent=True, created_at=now, started_at=now)
    manifest.update(exec_status="queued", ended_at=None, exit_code=None, peak_rss_mb=None)
    write_manifest(run / "manifest.json", manifest)
    inherited = ("TS_SOCKET", "TMPDIR", "CUDA_VISIBLE_DEVICES")
    env = AGENT | {key: os.environ[key] for key in inherited if key in os.environ}
    env.update(EXPKIT_RUN_DIR=str(run), EXPKIT_NIGHT_ROOT=str(root))
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    receipt_args = ("-B", "-m", "expkit.cli", "night", "_receipt", "--role", "experiment")
    stop = (sys.executable, *receipt_args, "--task", task["id"])
    stop_line = " ".join(json.dumps(arg.replace("%", "%%").replace("$", "$$")) for arg in stop)
    memory = os.getenv("EXPKIT_NIGHT_EXP_MEM_MAX", "10G")
    props = "MemorySwapMax=0 KillMode=control-group OOMPolicy=kill UnsetEnvironment=SSH_AUTH_SOCK"
    limits = f"MemoryMax={memory} RuntimeMaxSec={task['timeout_sec']}"
    runner = ("systemd-run", "--user", "--collect", "--service-type=exec")
    runner += (f"--unit={unit}", f"--working-directory={run}")
    runner += tuple(f"--property={prop}" for prop in (*props.split(), *limits.split()))
    runner += (f"--property=ExecStopPost={stop_line}",)
    runner += tuple(f"--setenv={k}={v}" for k, v in env.items())
    return (*runner, "/usr/bin/tsp", "-f", *task["cmd"])


def settle_experiment(m, task, result, receipt_data):
    run = run_dir(m, task)
    path, rid = run / "manifest.json", task["run_id"]
    manifest, now = read(path), dt.datetime.now().astimezone()
    status, ok = receipt_data["EXIT_STATUS"] or "", result == "success"
    code = int(status) if status.isdecimal() else int(not ok)
    if receipt_data["EXIT_CODE"] in {"killed", "dumped"}:
        sig = "SIG" + status.removeprefix("SIG")
        code = -int(status) if status.isdecimal() else -getattr(signal, sig, signal.SIGKILL)
    manifest.update(exec_status="ok" if ok else "failed", ended_at=now.isoformat(), exit_code=code)
    write_manifest(path, manifest)
    verdict, reason = "infra_void", f"{result} (exit_code={code})"
    if ok:
        try:
            metric, baseline, delta = task["metric"], task["baseline_val"], task["delta"]
            value = read(run / "metrics.json")[metric]
            if isinstance(value, bool) or not math.isfinite(value):
                raise ValueError("metric must be finite")
            gain = value - baseline if task["higher_is_better"] else baseline - value
            verdict = "keep" if gain >= delta else "discard"
            reason = f"{metric}={value}, baseline={baseline}, delta={delta}"
        except (OSError, ValueError, TypeError, KeyError) as error:
            reason = f"missing or invalid metric: {error}"
    error = reason if verdict == "infra_void" else None
    task.update(status="finished", verdict=verdict, last_error=error)
    records = Path(m["inputs"][2]).parent
    failure = {"infra_void": "infra", "discard": "data_refuted"}
    decision = {"failure_class": failure.get(verdict), "decision_id": rid, "run_id": rid}
    user, timestamp = os.getenv("USER", "unknown"), now.isoformat()
    decision.update(verdict=verdict, reason=reason, by=f"agent:{user}", at=timestamp)
    with (records / "verdicts.jsonl").open("a") as stream:
        print(json.dumps(decision, ensure_ascii=False), file=stream)
    if verdict == "discard":
        with (records / "DEAD_ENDS.md").open("a") as stream:
            stream.write(f"- {rid}（{manifest['git_branch']}，{now.date()}）\n  原因：{reason}\n")


def start(root, m, s, task, role):
    integrity(root, m, s)
    tid = task["id"]
    unit = f"{m['prefix']}night-{role}@{tid}.service"
    evidence = root / "evidence" / tid
    argv = (*SYSTEMCTL, "start", unit)
    worker_files = "proposal.json BLOCKED.json events.jsonl junit.xml"
    stale = {"worker": worker_files, "verify": "verify_result.json verify_error.txt"}
    for path in evidence.glob(f"receipt_{role}_*.json"):
        path.unlink()
    for name in stale.get(role, "").split():
        (evidence / name).unlink(missing_ok=True)
    if role == "worker":
        overlay = root / "test_overlays" / tid
        if task["spawn_seq"] and overlay.is_dir():
            copy_overlay(overlay, root / "clones" / tid)
        memory = os.getenv("EXPKIT_NIGHT_WORKER_MEM_MAX")
        settings = f"[Service]\nRuntimeMaxSec={min(task['timeout_sec'], 1200)}\n"
        if memory:
            settings += f"MemoryMax={memory}\n"
        dropin = Path(os.environ["XDG_RUNTIME_DIR"]) / "systemd/user" / f"{unit}.d"
        dropin.mkdir(parents=True, exist_ok=True)
        common.atomic_write_text(dropin / "50-night-limits.conf", settings)
        command(*SYSTEMCTL, "daemon-reload")
    if role == "experiment":
        argv = experiment_command(root, m, task, unit)
    task["status"] = "verifying" if role == "verify" else "running"
    task["spawn_seq"] += role != "verify"
    active = {"task": tid, "role": role, "unit": unit, "boot_id": BOOT_ID.read_text().strip()}
    s.update(active=active, night_status="running")
    write_manifest(root / "state.json", s)
    try:
        command(*argv)
    except ERRORS:
        status = command(*SYSTEMCTL, "show", "-p", "ActiveState", "--value", unit)
        if status.stdout.strip() in {"inactive", "failed"}:
            s["active"] = None
            task["status"] = "blocked"
        raise


def reset_clone(root, m, task):
    if task["kind"] == "experiment":
        return
    clone = root / "clones" / task["id"]
    # Discard worker-modified Git configuration before any reset or checkout.
    shutil.rmtree(clone)
    git(root, "clone", "--no-checkout", "--no-hardlinks", root / "mirror.git", clone)
    git(clone, "reset", "--hard", m["main_oid"])
    git(clone, "clean", "-fdx")


def rate_event(path):
    for line in path.read_text().splitlines() if path.is_file() else ():
        with suppress(ValueError):
            event = json.loads(line)
            if not isinstance(event, dict) or event.get("type") != "error":
                continue
            if event.get("code") == "rate_limit_exceeded" or event.get("status") == 429:
                return True
    return False


def settle(root, m, s, now):
    active = s["active"]
    task = find_task(s, active["task"])
    role = active["role"]
    evidence = root / "evidence" / task["id"]
    pattern = f"receipt_{role}_*.json"
    latest = max(evidence.glob(pattern), default=None)
    if latest is None:
        probe = os.getenv("EXPKIT_NIGHT_PROBE_CMD")
        argv = shlex.split(probe) if probe else [*SYSTEMCTL, "is-active", active["unit"]]
        try:
            status = command(*argv, timeout=3, check=False).stdout.strip()
        except (OSError, subprocess.TimeoutExpired) as error:
            status = str(error)
        if status in {"active", "activating", "reloading", "deactivating"}:
            return
        latest = max(evidence.glob(pattern), default=None)
        if latest is None:
            reboot = active.get("boot_id") not in {None, BOOT_ID.read_text().strip()}
            if reboot and status in {"inactive", "failed", "unknown"}:
                task["spawn_seq"] += 1
                reset_clone(root, m, task)
                task["status"] = "blocked" if task["spawn_seq"] >= 4 else "pending"
                s.update(active=None, night_status="armed")
            else:
                s.update(night_status="unknown", halt_reason=f"missing service receipt ({status})")
                task["status"] = "unknown"
            return True
    data = read(latest)
    result = data["SERVICE_RESULT"]
    s.update(active=None, night_status="armed")
    blocked = (evidence / "BLOCKED.json").is_file()
    if role == "worker" and (result == "success" or blocked):
        with suppress(OSError, ValueError):
            if result == "success" and not blocked:
                proposal = read(evidence / "proposal.json")
                blocked = isinstance(proposal, dict) and proposal.get("status") == "blocked"
        if blocked and result == "success":
            task.update(status="blocked", last_error="worker proposal blocked")
            return True
        return start(root, m, s, task, "verify")
    charged = result not in {"signal", "core-dump"} if role != "experiment" else result == "success"
    backoff = role == "worker" and rate_event(evidence / "events.jsonl")
    task["attempts_charged"] += charged and not backoff
    if role == "experiment":
        return settle_experiment(m, task, result, data)
    if role == "verify" and result == "success":
        report = read(evidence / "verify_result.json")
        branch, sha, reasons = (report[k] for k in ("branch", "verified_sha", "r4_reasons"))
        integrity(root, m, s)
        git(root / "mirror.git", "push", m["repo"], f"{sha}:refs/heads/{branch}")
        task.update(branch=branch, verified_sha=sha, r4_reasons=reasons, last_error=None)
        task["status"] = "candidate_for_r4" if reasons else "ready_for_review"
        return
    error = evidence / "verify_error.txt"
    task["last_error"] = error.read_text() if role == "verify" and error.is_file() else result
    if backoff:
        task["backoff_until"] = (now + dt.timedelta(minutes=30)).isoformat()
    capped = task["spawn_seq"] >= 4 and (role == "worker" or not charged)
    if task["attempts_charged"] >= 2 or blocked or capped:
        task["status"] = "abandoned" if task["attempts_charged"] >= 2 else "blocked"
        return
    reset_clone(root, m, task)
    task["status"] = "pending"
    return role == "verify"


def tick(root, s, value):
    try:
        m = read(root / "night_manifest.json")
        integrity(root, m, s)
        if s["night_status"] in {"unknown", "blocked"}:
            return
        now = local_time(value, m["tz"])
        s["night_id"] = night_id(now)
        if s["active"] and settle(root, m, s, now):
            return
        space = "disk space below 20 GiB"
        if s["halt_reason"] in {None, space}:
            s["halt_reason"] = None if enough_disk(root) else space
        window = m["night_window"]
        if s["active"] or s["halt_reason"] or not (start_at := night_window_start(now, window)):
            return
        close = dt.time.fromisoformat(window[1])
        date = start_at.date() + dt.timedelta(days=close <= start_at.time())
        end = dt.datetime.combine(date, close, tzinfo=now.tzinfo).timestamp()
        for task in s["tasks"]:
            waiting = task["backoff_until"]
            if task["status"] != "pending" or waiting and now < dt.datetime.fromisoformat(waiting):
                continue
            if now.timestamp() + task["timeout_sec"] <= end:
                role = "experiment" if task["kind"] == "experiment" else "worker"
                return start(root, m, s, task, role)
    except ERRORS as error:
        s.update(night_status="blocked", halt_reason=str(error))
    finally:
        write_manifest(root / "state.json", s)


def find_task(state, task_id):
    if task := next((item for item in state["tasks"] if item["id"] == task_id), None):
        return task
    raise ValueError(f"unknown task: {task_id}")


def report(root, s):
    r = {key: s[key] for key in ("night_id", "night_status", "halt_reason", "tasks")}
    for key in ("unknown_tasks", "ready_for_review", "candidate_for_r4"):
        r[key] = [task for task in s["tasks"] if task["status"] == key.removesuffix("_tasks")]
    r["experiments"] = [task for task in s["tasks"] if task["kind"] == "experiment"]
    write_manifest(root / "MORNING_REPORT.json", r)
    print(json.dumps(r, indent=2))


def dispatch_night(o):
    action = o.night_action
    if action in HUMAN and os.getenv("EXPKIT_AGENT") == "1":
        raise RuntimeError(f"{action} requires a human (EXPKIT_AGENT=1)")
    root = Path(o.state_dir or os.environ["EXPKIT_NIGHT_ROOT"]).resolve()
    root.mkdir(parents=True, exist_ok=True)
    state = root / "state.json"
    lock_context = nullcontext() if action in PRIVATE else (root / "queue.lock").open("a")
    with lock_context as lock:
        if lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
        if action == "arm":
            return arm(root, o)
        s = read(state)
        if action == "tick":
            return tick(root, s, o.now)
        if action == "report":
            return report(root, s)
        if action == "_receipt":
            return receipt(root, find_task(s, o.task)["id"], o.role)
        m = read(root / "night_manifest.json")
        if action == "enqueue":
            integrity(root, m, s)
            return enqueue(root, o, m, s)
        if action == "reset-unknown":
            if s["night_status"] != "unknown":
                raise RuntimeError("night is not unknown")
            find_task(s, s["active"]["task"])["status"] = "pending"
            s.update(night_status="running", halt_reason=None)
            return write_manifest(state, s)
        task = find_task(s, o.task)
        if action == "_worker":
            return worker(root, m, s, task)
        if action == "_verify":
            evidence = root / "evidence" / o.task
            try:
                verify(root, m, s, task)
            except ERRORS as error:
                common.atomic_write_text(evidence / "verify_error.txt", str(error))
                return 1
            return
        if action == "verify":
            approved = task.get("approved") and o.branch == task["branch"]
            if s["active"] or o.base != "main" or not approved:
                raise RuntimeError("verify needs an idle queue and approved branch rebased on main")
            result = verify(root, m, s, task, candidate=o.branch, data_root=o.data_root)
            print(f"git merge --ff-only {result['verified_sha']}")
            return
        if task["status"] not in {"ready_for_review", "candidate_for_r4"}:
            raise RuntimeError("task is not ready for human review")
        task.update(approved=action == "promote", review_reason=o.reason)
        if action == "reject":
            task["status"] = "rejected"
        write_manifest(state, s)
