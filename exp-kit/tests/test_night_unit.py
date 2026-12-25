"""Group B/C exams through the public night CLI and disposable Git repositories."""

import datetime
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import uuid
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path

import pytest
from check_track2_loc import ROOT, UNITS

PYTHON = Path(sys.executable)
CONDA = Path("/home/lw/softwares/miniconda")
ANCHOR = Path.home() / ".gemini/config/hooks/baseline_anchor.py"
START = "2026-12-11T22:00:00+00:00"
TASK_FIELDS = {
    "id",
    "kind",
    "status",
    "attempts_charged",
    "spawn_seq",
    "backoff_until",
    "verified_sha",
    "branch",
    "r4_reasons",
    "last_error",
    "verdict",
}
REPORT_FIELDS = {
    "night_id",
    "night_status",
    "halt_reason",
    "unknown_tasks",
    "ready_for_review",
    "candidate_for_r4",
    "experiments",
    "tasks",
}
PUBLIC_ACTIONS = {
    "arm",
    "enqueue",
    "tick",
    "verify",
    "promote",
    "reject",
    "reset-unknown",
    "report",
}
BAD_SCOPES = (
    "tests/",
    "sub/tests/",
    "conftest.py",
    "pyproject.toml",
    "ruff.toml",
    ".ruff.toml",
    "pytest.ini",
    "setup.cfg",
    "tox.ini",
)
WORKER = """
import json
import os
import sys
from pathlib import Path

clone = Path(os.environ["EXPKIT_WORKER_CLONE"])
evidence = Path(os.environ["EXPKIT_WORKER_EVIDENCE"])
proposal = Path(os.environ["EXPKIT_WORKER_PROPOSAL"])
events = Path(os.environ["EXPKIT_WORKER_EVENTS"])
task = os.environ["EXPKIT_TASK_ID"]
if not Path.cwd().samefile(clone):
    raise RuntimeError(f"Worker cwd {Path.cwd()} differs from its clone {clone}")
control = Path(sys.argv[1]) / task
exec(compile(control.read_bytes(), str(control), "exec"))
if not proposal.exists():
    proposal.write_text(json.dumps({"task_id": task, "summary": "canned fixture change"}))
"""


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def read_json(path):
    return json.loads(path.read_bytes())


def write_json(path, obj):
    path.write_text(json.dumps(obj) + "\n")


def atomic_text(path, text):
    pending = path.with_name(path.name + ".tmp")
    pending.write_text(text)
    pending.replace(path)


def command(*argv, cwd=None, env=None, timeout=60, ok=True):
    result = subprocess.run(
        list(map(str, argv)),
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if ok and result.returncode:
        pytest.fail(
            f"{shlex.join(result.args)} exited {result.returncode}\n{result.stdout}{result.stderr}",
            pytrace=False,
        )
    return result


def refused(result, pattern):
    message = result.stdout + result.stderr
    require(result.returncode != 0, f"Unexpected success: {result.args!r}\n{message}")
    require(re.search(pattern, message, re.IGNORECASE), f"Expected {pattern!r} in {message!r}")


def passed_junit(path):
    return {
        case.attrib["name"]
        for case in ET.parse(path).iter("testcase")
        if all(case.find(tag) is None for tag in ("failure", "error", "skipped"))
    }


def await_file(path, timeout=45):
    # Writers publish rendezvous files by renaming a complete temporary file.
    deadline = time.monotonic() + timeout
    while not path.is_file() and time.monotonic() < deadline:
        time.sleep(0.05)
    require(path.is_file(), f"Timed out waiting for {path}")
    return path


class Night:
    """A sandboxed data root and a uniquely named slice of the real user manager."""

    def __init__(self, root):
        self.root = root
        self.repo = root / "repo"
        self.state_dir = root / "state"
        self.records = root / "records"
        self.runs = root / "runs"
        self.controls = root / "controls"
        self.units = root / "units"
        self.codex = root / "codex-home"
        self.conda = CONDA
        self.python = PYTHON
        self.now = START
        self.prefix = f"t2-{uuid.uuid4().hex}-"
        self.linked = False
        self.env = {
            **os.environ,
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": str(ROOT / "src"),
            "PATH": f"{PYTHON.parent}:{os.environ['PATH']}",
            "GIT_CONFIG_GLOBAL": str(root / "gitconfig"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "EXPKIT_NIGHT_UNIT_PREFIX": self.prefix,
            "EXPKIT_NIGHT_ROOT": str(self.state_dir),
            "EXPKIT_NIGHT_NOW": self.now,
            "EXPKIT_NIGHT_DISK_FREE_BYTES": str(100 * 1024**3),
            "EXPKIT_RUNS_ROOT": str(self.runs),
            "EXPKIT_RECORDS_ROOT": str(self.records),
            "EXPKIT_DATA_ROOT": str(root),
            "TS_SOCKET": str(root / "tsp.sock"),
            "TMPDIR": str(root),
            "SSH_AUTH_SOCK": str(root / "unusable-ssh-agent.sock"),
            "EXPKIT_BASELINE_ANCHOR": str(ANCHOR),
        }
        for key in (
            "EXPKIT_AGENT",
            "EXPKIT_NIGHT_ONLY",
            "EXPKIT_NIGHT_PROBE_CMD",
            "EXPKIT_NIGHT_WORKER_MEM_MAX",
            "EXPKIT_NIGHT_EXP_MEM_MAX",
            "TS_ONFINISH",
            "TS_ENV",
            "TS_SAVELIST",
        ):
            self.env.pop(key, None)

    def prepare(self):
        for path in (self.repo, self.controls, self.units, self.codex, self.state_dir):
            path.mkdir(parents=True)
        (self.root / "gitconfig").write_text(
            "[user]\n\tname = Track2 Exam\n\temail = exam@example.invalid\n"
            "[init]\n\tdefaultBranch = main\n"
        )
        (self.codex / "config.toml").write_text('web_search = "disabled"\n[mcp_servers]\n')
        (self.root / "worker.py").write_text(WORKER)
        self.env["EXPKIT_NIGHT_WORKER_CMD"] = json.dumps(
            [str(PYTHON), "-B", str(self.root / "worker.py"), str(self.controls)]
        )
        self.git("init", "-b", "main")
        for relative, content in {
            "one.py": "VALUE = 0\n",
            "two.py": "VALUE = 0\n",
            "core/model.py": "VALUE = 7\n",
            "docs/note.md": "original\n",
            "tests/test_base.py": "def test_base():\n    import one\n    assert one.VALUE >= 0\n",
            "configs/night.yaml": "goal: synthetic verification\nscore: 1\n",
            "scripts/smoke.py": "print('synthetic smoke passed')\n",
            ".gitignore": "*.local\n__pycache__/\n.pytest_cache/\n",
            "pyproject.toml": '[tool.pytest.ini_options]\npythonpath = ["."]\n',
        }.items():
            self.write(relative, content)
        write_json(
            self.repo / "contract.json",
            {
                "claim_id": "C1",
                "core_e2e_goal": "synthetic verification",
                "locked": True,
                "core_paths": [],
                "frozen_paths": [],
                "min_clusters": 5,
                "alpha": 0.05,
                "smoke_cmd": f"{PYTHON} -B scripts/smoke.py",
            },
        )
        self.commit("initial baseline")
        self.git("tag", "baseline/exam")
        project = self.records / "exam"
        project.mkdir(parents=True)
        write_json(
            project / "budget.json",
            {
                "night_window": ["20:00", "08:00"],
                "max_night_pivots": 8,
            },
        )
        write_json(project / "frozen.json", {"protected_tree_sha": None})

    def write(self, relative, content):
        path = self.repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def commit(self, message):
        self.git("add", ".")
        self.git("commit", "-m", message)
        return self.git("rev-parse", "HEAD").stdout.strip()

    def git(self, *args, cwd=None, ok=True):
        return command("git", *args, cwd=cwd or self.repo, env=self.env, ok=ok)

    def cli(self, action, *args, ok=True, overrides=None, explicit_root=True, timeout=60):
        cmd = [PYTHON, "-B", "-m", "expkit.cli", "night", action]
        if explicit_root:
            cmd.extend(("--state-dir", self.state_dir))
        cmd.extend(args)
        return command(*cmd, env={**self.env, **(overrides or {})}, ok=ok, timeout=timeout)

    def systemctl(self, *args, ok=True):
        return command("systemctl", "--user", *args, env=self.env, ok=ok, timeout=30)

    def install_links(self):
        user_dir = Path(self.env["XDG_RUNTIME_DIR"]) / "systemd/user"
        user_dir.mkdir(parents=True, exist_ok=True)
        self.user_dir = user_dir
        self.linked = True
        for unit in sorted(UNITS):
            name = self.prefix + unit
            (user_dir / name).symlink_to(self.units / name)
            unit_dropin = self.units / f"{name}.d"
            if unit_dropin.is_dir():
                (user_dir / unit_dropin.name).symlink_to(unit_dropin, target_is_directory=True)
            if not unit.endswith(".service"):
                continue
            dropin = user_dir / f"{name}.d"
            dropin.mkdir()
            settings = [
                f"Environment={json.dumps(f'{key}={value}')}"
                for key, value in self.env.items()
                if key.startswith("EXPKIT_")
                or key
                in {
                    "TS_SOCKET",
                    "TMPDIR",
                    "PYTHONPATH",
                    "PYTHONDONTWRITEBYTECODE",
                    "GIT_CONFIG_GLOBAL",
                    "GIT_CONFIG_NOSYSTEM",
                    "PATH",
                    "SSH_AUTH_SOCK",
                }
            ]
            (dropin / "90-track2-exam.conf").write_text("[Service]\n" + "\n".join(settings) + "\n")
        self.systemctl("daemon-reload")

    def arm(self, *, now=START, automatic=False, arrange=None):
        # Check registration before allocating any real user-manager units.
        self.cli("arm", "--help", explicit_root=False)
        self.now = now
        self.prepare()
        self.env["EXPKIT_NIGHT_NOW"] = now
        if arrange is not None:
            arrange(self)
        self.install_links()
        self.cli(
            "arm",
            "--repo",
            self.repo,
            "--base",
            "main",
            "--project",
            "exam",
            "--tz",
            "UTC",
            "--window",
            "20:00,08:00",
            "--codex-home",
            self.codex,
            "--conda-prefix",
            self.conda,
            "--python",
            self.python,
            "--systemd-dir",
            self.units,
            "--tsp-service",
            "tsp-server.service",
            "--now",
            now,
        )
        if not automatic:
            self.systemctl(
                "stop", self.prefix + "night-tick.timer", self.prefix + "night-report.timer"
            )
        manifest = self.state_dir / "night_manifest.json"
        require(manifest.is_file(), f"arm did not publish {manifest}")
        require(manifest.stat().st_mode & 0o222 == 0, f"{manifest} is writable")
        require(bool(self.state()["night_id"]), "Empty night_id")

    def cleanup(self):
        if not self.linked:
            return
        timers = [self.prefix + name for name in sorted(UNITS) if name.endswith(".timer")]
        try:
            self.systemctl("stop", *timers, ok=False)
            self.systemctl("disable", *timers, ok=False)
            self.systemctl("--runtime", "disable", *timers, ok=False)
            listing = self.systemctl(
                "list-units", "--all", "--plain", "--no-legend", f"{self.prefix}*"
            )
            units = [line.split()[0] for line in listing.stdout.splitlines() if line.strip()]
            require(all(name.startswith(self.prefix) for name in units), units)
            if units:
                self.systemctl("stop", *units)
                self.systemctl("reset-failed", *units, ok=False)
        finally:
            try:
                for path in self.user_dir.glob(self.prefix + "*"):
                    if path.is_symlink() or path.is_file():
                        path.unlink()
                    elif path.is_dir():
                        shutil.rmtree(path)
            finally:
                self.systemctl("daemon-reload")

    def worker(self, task, body):
        atomic_text(self.controls / task, body)

    def overlay(self, task, module="one"):
        overlay = self.root / f"overlay-{task}"
        (overlay / "tests").mkdir(parents=True, exist_ok=True)
        relative = f"tests/test_{task.replace('-', '_')}.py"
        node = "test_regression"
        (overlay / relative).write_text(
            f"def {node}():\n    import {module}\n    assert {module}.VALUE == 1\n"
        )
        return overlay, f"{relative}::{node}"

    def enqueue(
        self,
        task,
        kind="refactor",
        *,
        scopes=("one.py",),
        overlay=None,
        timeout=60,
        extra=(),
        ok=True,
    ):
        args = ["--id", task, "--kind", kind, "--timeout-sec", timeout]
        if kind != "experiment":
            args.extend(("--prompt", "Apply the requested synthetic fixture change"))
        for scope in scopes:
            args.extend(("--scope", scope))
        if overlay is not None:
            path, node = overlay
            args.extend(("--overlay", path, "--target-test", node))
        args.extend(extra)
        return self.cli("enqueue", *args, ok=ok)

    def experiment(self, task, script, *, timeout=120, gpu=False, python=PYTHON):
        args = [
            "--cmd",
            shlex.join([str(python), "-B", str(script)]),
            "--project",
            "exam",
            "--metric",
            "score",
            "--higher-is-better",
            "--baseline-val",
            "0.5",
            "--delta",
            "0.1",
        ]
        if gpu:
            args.append("--gpu")
        self.enqueue(task, "experiment", scopes=(), timeout=timeout, extra=args)

    def tick(self, *, now=None, ok=True, overrides=None, explicit=True):
        args = ("--now", now or self.now) if explicit else ()
        return self.cli("tick", *args, ok=ok, overrides=overrides, explicit_root=explicit)

    def state(self):
        state = read_json(self.state_dir / "state.json")
        require(
            {"night_id", "night_status", "halt_reason", "active", "tasks"} <= state.keys(),
            state,
        )
        require(state["night_status"] in {"armed", "running", "blocked", "unknown"}, state)
        return state

    def task(self, task_id):
        (task,) = [task for task in self.state()["tasks"] if task["id"] == task_id]
        require(TASK_FIELDS <= task.keys(), task)
        return task

    def evidence(self, task, name):
        return self.state_dir / "evidence" / task / name

    def report(self):
        result = self.cli("report", "--now", self.now)
        shown = json.loads(result.stdout)
        report = read_json(self.state_dir / "MORNING_REPORT.json")
        require(REPORT_FIELDS <= report.keys(), report)
        require(isinstance(shown, dict) and bool(shown), shown)
        require(
            all(shown[key] == report[key] for key in shown.keys() & report.keys()),
            shown,
        )
        return report

    def advance(self, predicate, *, timeout=90, drive=True):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if drive:
                self.tick()
            state = self.state()
            if predicate(state):
                return state
            time.sleep(0.2)
        raise AssertionError(f"Night did not reach requested state: {self.state()!r}")

    def settle(self, task, predicate, *, timeout=90, drive=True):
        self.advance(
            lambda state: any(item["id"] == task and predicate(item) for item in state["tasks"]),
            timeout=timeout,
            drive=drive,
        )
        return self.task(task)

    def ready(self, task, *, drive=True):
        result = self.settle(task, lambda item: bool(item["verified_sha"]), drive=drive)
        require(re.fullmatch("[0-9a-f]{40}", result["verified_sha"]), result)
        require(bool(result["branch"]), result)
        return result


@contextmanager
def isolated_night(tmp_path):
    case = Night(tmp_path)
    try:
        yield case
    finally:
        case.cleanup()


@pytest.fixture
def night(tmp_path):
    with isolated_night(tmp_path) as case:
        yield case


def unchanged_pending(night, task):
    actual = night.task(task)
    require(
        (actual["status"], actual["attempts_charged"], actual["spawn_seq"]) == ("pending", 0, 0),
        actual,
    )


def marker_code(path, expression="os.getpid()"):
    return (
        f"marker = Path({str(path)!r})\n"
        f"marker.with_suffix('.tmp').write_text(str({expression}))\n"
        "marker.with_suffix('.tmp').replace(marker)\n"
    )


def gated_worker(night, task, body=""):
    seen = night.root / f"{task}.pid"
    release = night.root / f"{task}.release"
    night.worker(
        task,
        "import time\n"
        + marker_code(seen)
        + f"deadline = time.monotonic() + 75\nwhile not Path({str(release)!r}).exists():\n"
        "    if time.monotonic() >= deadline:\n"
        "        raise TimeoutError('exam worker was not released')\n"
        "    time.sleep(0.05)\n" + body,
    )
    return seen, release


def edit_module(module="one", value=1):
    return f"Path({f'{module}.py'!r}).write_text({f'VALUE = {value}\n'!r})\n"


def test_reboot_missing_receipt_is_uncharged_but_same_boot_is_unknown(night):
    previous_boot = "00000000-0000-0000-0000-000000000000"
    current_boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()

    def recover(case, boot_id):
        case.arm()
        marker, _release = gated_worker(case, "reboot", edit_module())
        case.enqueue("reboot")
        case.tick()
        await_file(marker)
        case.systemctl("stop", f"{case.prefix}night-worker@reboot", ok=False)
        for receipt in case.evidence("reboot", "").glob("receipt_worker_*.json"):
            receipt.unlink()
        state = case.state()
        state["active"]["boot_id"] = boot_id
        write_json(case.state_dir / "state.json", state)
        case.tick(now="2026-12-11T12:00:00+00:00")
        return case.task("reboot"), case.state()

    prior = Night(night.root / "prior-boot")
    same = Night(night.root / "same-boot")
    try:
        recovered, recovered_state = recover(prior, previous_boot)
        require(
            recovered["status"] == "pending"
            and recovered["attempts_charged"] == 0
            and recovered["spawn_seq"] == 2,
            recovered,
        )
        require(recovered_state["night_status"] == "armed", recovered_state)
        unknown, unknown_state = recover(same, current_boot)
        require(unknown["status"] == "unknown", unknown)
        require(unknown_state["night_status"] == "unknown", unknown_state)
    finally:
        prior.cleanup()
        same.cleanup()


def test_fi09_noop_green_bugfix_scope_and_human_only_gates(night):
    night.arm()
    help_text = night.cli("--help", explicit_root=False).stdout
    advertised = re.search(r"\{([a-z-]+(?:,[a-z-]+)+)\}", help_text)
    require(advertised and set(advertised[1].split(",")) == PUBLIC_ACTIONS, help_text)
    refused(night.cli("merge-next", ok=False, explicit_root=False), r"invalid choice|unrecognized")
    green, target = night.overlay("green")
    relative = target.split("::")[0]
    (green / relative).write_text(
        "def test_regression():\n    import one\n    assert one.VALUE == 0\n"
    )
    refused(
        night.enqueue(
            "baseline-green",
            "bugfix",
            overlay=(green, target),
            ok=False,
        ),
        r"baseline|already pass|green",
    )
    for index, path in enumerate(BAD_SCOPES):
        refused(night.enqueue(f"scope-{index}", scopes=(path,), ok=False), r"scope|protected")
    refused(
        night.enqueue("overlap", scopes=("core/", "core/model.py"), ok=False),
        r"overlap|scope",
    )
    night.worker("noop", "pass\n")
    night.enqueue("noop")
    night.settle("noop", lambda task: task["status"] == "abandoned")
    result = night.task("noop")
    require(not result["verified_sha"] and not result["branch"], result)
    require(
        re.search(r"no.?op|empty|no (diff|change)", result["last_error"], re.IGNORECASE), result
    )
    for action in ("promote", "reject", "reset-unknown"):
        task = () if action == "reset-unknown" else ("--task", "noop")
        refused(
            night.cli(action, *task, "--reason", "exam", ok=False, overrides={"EXPKIT_AGENT": "1"}),
            r"human|EXPKIT_AGENT|agent",
        )
    require(night.task("noop") == result, night.state())


def test_fi16_clock_noon_to_noon_and_window_boundary(night):
    day = "2026-12-11"
    morning = "2026-12-12"
    before = f"{day}T19:00:00+00:00"
    night.arm(now=before)
    night_id = night.state()["night_id"]
    seen, release = gated_worker(night, "carry", edit_module())
    night.worker("evening", edit_module("two"))
    night.enqueue("evening", scopes=("two.py",))
    night.tick(explicit=False)
    unchanged_pending(night, "evening")
    for now in (f"{day}T23:58:00+00:00", f"{morning}T00:05:00+00:00"):
        night.tick(explicit=False, overrides={"EXPKIT_NIGHT_NOW": now})
        require(night.state()["night_id"] == night_id, night.state())
    night.now = now
    night.ready("evening")
    night.now = f"{morning}T07:28:00+00:00"
    night.enqueue("carry", timeout=300)
    night.tick()
    await_file(seen)
    pending = night.root / "unstarted.py"
    pending.write_text("raise RuntimeError('pending experiment unexpectedly ran')\n")
    night.experiment("exp-window", pending, timeout=1861)
    night.enqueue(
        "bug-window",
        "bugfix",
        scopes=("two.py",),
        overlay=night.overlay("bug-window", "two"),
        timeout=1861,
    )
    night.now = f"{morning}T07:30:00+00:00"
    release.touch()
    night.ready("carry")
    night.tick(explicit=False, overrides={"EXPKIT_NIGHT_NOW": night.now})
    require(night.state()["night_id"] == night_id, night.state())
    require(night.task("carry")["attempts_charged"] == 1, night.task("carry"))
    unchanged_pending(night, "exp-window")
    unchanged_pending(night, "bug-window")
    require(
        datetime.datetime.fromisoformat(night.now) + datetime.timedelta(seconds=1861)
        > datetime.datetime.fromisoformat(f"{morning}T08:00:00+00:00"),
        night.now,
    )


def test_fi17_serial_rebase_reverify_base_main_and_ff_only(night):
    night.arm()
    old_base = night.git("rev-parse", "main").stdout.strip()
    candidates = {}
    for task, module in (("bug-one", "one"), ("bug-two", "two")):
        night.worker(task, edit_module(module))
        night.enqueue(task, "bugfix", scopes=(f"{module}.py",), overlay=night.overlay(task, module))
        candidates[task] = night.ready(task)
        night.cli("promote", "--task", task, "--reason", "reviewed fixture")
    require(night.git("rev-parse", "main").stdout.strip() == old_base, night.state())
    night.write("tests/test_new_base.py", "def test_added_on_main():\n    assert 3 * 7 == 21\n")
    night.commit("advance main after both branches were approved")
    for task, candidate in candidates.items():
        current = night.git("rev-parse", "main").stdout.strip()
        branch = candidate["branch"]
        night.git("switch", branch)
        night.git("rebase", "main")
        rebased = night.git("rev-parse", "HEAD").stdout.strip()
        night.git("switch", "main")
        reply = night.cli(
            "verify",
            "--task",
            task,
            "--base",
            "main",
            "--branch",
            branch,
            "--data-root",
            night.root,
            timeout=180,
        )
        printed = re.fullmatch(r"git merge --ff-only ([0-9a-f]{40})\n", reply.stdout)
        require(printed, reply.stdout)
        sha = printed[1]
        require(sha != candidate["verified_sha"], (sha, candidate))
        night.git("merge-base", "--is-ancestor", current, sha)
        night.git("merge-base", "--is-ancestor", rebased, sha)
        result = read_json(night.evidence(task, "verify_result.json"))
        require(len(result["steps"]) == 6, result)
        require(
            "tests/test_new_base.py::test_added_on_main" in result["base_passed_ids"],
            result,
        )
        if task == "bug-two":
            require(
                "tests/test_bug_one.py::test_regression" in result["base_passed_ids"],
                result,
            )
        require("test_added_on_main" in passed_junit(night.evidence(task, "junit.xml")), result)
        regression = f"tests/test_{task.replace('-', '_')}.py"
        _, node = night.overlay(task, "one" if task == "bug-one" else "two")
        require(
            night.git("show", f"{sha}:{regression}").stdout
            == (night.root / f"overlay-{task}" / regression).read_text(),
            node,
        )
        require(night.git("rev-parse", "main").stdout.strip() == current, result)
        night.git(*shlex.split(reply.stdout)[1:])
        require(night.git("rev-parse", "main").stdout.strip() == sha, reply.stdout)
