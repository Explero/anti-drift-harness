"""Group A exams. The jobs, timers, task spooler and cgroups use the real user manager."""

import datetime
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from test_night_unit import (
    ANCHOR,
    CONDA,
    PYTHON,
    Night,
    await_file,
    edit_module,
    gated_worker,
    isolated_night,
    marker_code,
    passed_junit,
    read_json,
    refused,
    require,
    unchanged_pending,
    write_json,
)

GIB = 1024**3
WORKER_MEMORY = 4 * GIB
EXPERIMENT_MEMORY = 10 * GIB


@pytest.fixture
def night(tmp_path):
    with isolated_night(tmp_path) as case:
        yield case


def worker_unit(case, task):
    return f"{case.prefix}night-worker@{task}"


def verify_unit(case, task):
    return f"{case.prefix}night-verify@{task}"


def unit_property(case, name, key):
    return case.systemctl("show", name, "--property", key, "--value").stdout.strip()


def member(report, section, task):
    ids = [item["id"] if isinstance(item, dict) else item for item in report[section]]
    return task in ids


def main_oid(case):
    return case.git("rev-parse", "main").stdout.strip()


def live_process(marker):
    pid = int(await_file(marker).read_text())
    proc = Path(f"/proc/{pid}")
    require(proc.is_dir(), f"{pid} exited before live inspection")
    return proc


def process_env(proc):
    return dict(
        os.fsdecode(entry).split("=", 1)
        for entry in (proc / "environ").read_bytes().split(b"\0")
        if entry
    )


def process_cgroup(proc):
    (line,) = [
        line for line in (proc / "cgroup").read_text().splitlines() if line.startswith("0::")
    ]
    return Path("/sys/fs/cgroup") / line[3:].lstrip("/")


def prove_cgroup(proc, service_fragment, limit, *, night_only):
    group = process_cgroup(proc)
    require(service_fragment in str(group), (proc, group, service_fragment))
    require((group / "memory.max").read_text().strip() == str(limit), group)
    require((group / "memory.swap.max").read_text().strip() == "0", group)
    env = process_env(proc)
    require("SSH_AUTH_SOCK" not in env, sorted(env))
    for key in ("PIP_NO_INDEX", "PIP_REQUIRE_VIRTUALENV"):
        require(env.get(key) == "1", (proc, key, env.get(key)))
    if night_only:
        require(env.get("EXPKIT_NIGHT_ONLY") == "1", (proc, env.get("EXPKIT_NIGHT_ONLY")))
    else:
        require("EXPKIT_NIGHT_ONLY" not in env, (proc, env.get("EXPKIT_NIGHT_ONLY")))
    return group


def process_ancestors(proc):
    while proc.name != "1" and proc.is_dir():
        yield (proc / "cmdline").read_bytes().split(b"\0")
        info = (proc / "status").read_text()
        parent = re.search(r"^PPid:\s*(\d+)$", info, re.MULTILINE)
        require(parent, proc)
        proc = proc.parent / parent[1]


def wait_release_code(release, timeout=90):
    return (
        "import time\n"
        f"deadline = time.monotonic() + {timeout}\n"
        f"while not Path({str(release)!r}).exists():\n"
        "    if time.monotonic() >= deadline:\n"
        "        raise TimeoutError('exam rendezvous timed out')\n"
        "    time.sleep(0.05)\n"
    )


def held_verify_test(case, task):
    marker = case.root / f"{task}-verify.pid"
    release = case.root / f"{task}-verify.release"
    body = marker_code(marker) + wait_release_code(release)
    lines = (
        "import os\nfrom pathlib import Path\n\n"
        "def test_verify_witness():\n"
        "    cgroup = Path('/proc/self/cgroup').read_text()\n"
        f"    if {verify_unit(case, task)!r} not in cgroup:\n"
        "        return\n"
        + "".join(f"    {line}\n" for line in body.splitlines())
        + "    if not Path('one.py').read_text().startswith('VALUE = '):\n"
        "        raise AssertionError('missing fixture module')\n"
    )
    case.write("tests/test_verify_witness.py", lines)
    case.commit("add verify witness")
    return marker, release


def script(case, name, source):
    path = case.root / f"{name}.py"
    path.write_text("import json\nimport os\nimport signal\nfrom pathlib import Path\n" + source)
    return path


def metric(value):
    return (
        f"payload = json.dumps({{'score': {value!r}}}) + '\\n'\n"
        "Path('metrics.json').write_text(payload)\n"
        "if 'EXPKIT_RUN_DIR' in os.environ:\n"
        "    (Path(os.environ['EXPKIT_RUN_DIR']) / 'metrics.json').write_text(payload)\n"
        "print(payload, end='', flush=True)\n"
    )


def trigger_and_wait(case, marker, *, timeout=75):
    deadline = time.monotonic() + timeout
    while not marker.is_file() and time.monotonic() < deadline:
        case.tick()
        time.sleep(0.15)
    return live_process(marker)


def test_live_env_cgroup_and_cuda_proof(night):
    verify_marker, verify_release = (
        night.root / "live-verify.pid",
        night.root / "live-verify.release",
    )

    def arrange(case):
        case.python = CONDA / "bin/python"
        held_verify_test(case, "live")

    night.arm(arrange=arrange)
    base = main_oid(night)
    seen, release = gated_worker(night, "live", edit_module())
    night.enqueue("live")
    night.tick()
    worker = live_process(seen)
    prove_cgroup(worker, worker_unit(night, "live"), WORKER_MEMORY, night_only=True)
    require(process_env(worker).get("EXPKIT_AGENT") == "1", worker)
    require(process_env(worker).get("UV_OFFLINE") == "1", worker)
    release.touch()
    verify_proc = trigger_and_wait(night, verify_marker)
    prove_cgroup(verify_proc, verify_unit(night, "live"), WORKER_MEMORY, night_only=False)
    verify_release.touch()
    night.ready("live")
    marker = night.root / "gpu.pid"
    release = night.root / "gpu.release"
    cuda = night.root / "cuda.json"
    child = script(
        night,
        "cuda_child",
        "import sys\nimport torch\n"
        f"Path({str(cuda)!r}).write_text(json.dumps({{'python': sys.executable, "
        "'available': torch.cuda.is_available()}))\n"
        + marker_code(marker)
        + wait_release_code(release)
        + metric(0.8),
    )
    night.experiment("gpu-proof", child, gpu=True, python=CONDA / "bin/python")
    night.systemctl("start", night.prefix + "night-tick.service")
    proc = live_process(marker)
    group = prove_cgroup(proc, night.prefix, EXPERIMENT_MEMORY, night_only=True)
    require("night-tick.service" not in str(group), group)
    require(
        any(
            Path(os.fsdecode(argv[0])).name == "tsp" and b"-f" in argv
            for argv in process_ancestors(proc)
            if argv and argv[0]
        ),
        f"No foreground tsp ancestor for {proc}",
    )
    tick = night.prefix + "night-tick.service"
    require(unit_property(night, tick, "ActiveState") == "inactive", tick)
    require(proc.is_dir(), "Experiment died when the tick service exited")
    require(read_json(cuda) == {"python": str(CONDA / "bin/python"), "available": True}, cuda)
    release.touch()
    night.settle("gpu-proof", lambda item: item["verdict"] == "keep")
    require(main_oid(night) == base, night.state())


def test_scenario_a_three_job_tsp_canary(night):
    def arrange(case):
        case.env["EXPKIT_NIGHT_EXP_MEM_MAX"] = "192M"

    night.arm(arrange=arrange)
    records = night.records / "exam"
    dead_ends = records / "DEAD_ENDS.md"
    verdict_path = records / "verdicts.jsonl"
    header = "# Dead ends\n\n"
    dead_ends.write_text(header)
    points = {"improved": 0.8, "regressed": 0.2}
    markers = {}
    for name, value in points.items():
        seen = night.root / f"{name}.pid"
        release = night.root / f"{name}.release"
        markers[name] = (seen, release)
        night.experiment(
            name,
            script(night, name, marker_code(seen) + wait_release_code(release) + metric(value)),
        )
    seen = night.root / "void.pid"
    release = night.root / "void.release"
    markers["void"] = (seen, release)
    night.experiment(
        "void",
        script(
            night,
            "void",
            marker_code(seen)
            + wait_release_code(release)
            + "allocation = bytearray(256 * 1024**2)\n"
            + metric(9.0),
        ),
    )
    night.tick()
    unchanged_pending(night, "regressed")
    unchanged_pending(night, "void")
    groups = []
    for task, verdict in (("improved", "keep"), ("regressed", "discard"), ("void", "infra_void")):
        seen, release = markers[task]
        proc = trigger_and_wait(night, seen)
        group = prove_cgroup(proc, night.prefix, 192 * 1024**2, night_only=True)
        require(
            any(
                argv and Path(os.fsdecode(argv[0])).name == "tsp" and b"-f" in argv
                for argv in process_ancestors(proc)
            ),
            proc,
        )
        groups.append(group)
        release.touch()
        night.settle(task, lambda item, expected=verdict: item["verdict"] == expected)
    require(len(set(groups)) == 3, groups)
    raw = verdict_path.read_bytes()
    lines = [json.loads(line) for line in raw.splitlines()]
    require([row["verdict"] for row in lines] == ["keep", "discard", "infra_void"], raw)
    manifests = {}
    for row in lines:
        (run,) = night.runs.glob(f"exam/{row['run_id']}/manifest.json")
        manifest = read_json(run)
        manifests[row["verdict"]] = manifest
        task = {"keep": "improved", "discard": "regressed", "infra_void": "void"}[row["verdict"]]
        require(str(night.root / f"{task}.py") in manifest["command"], manifest)
        if row["verdict"] == "infra_void":
            require(manifest["exec_status"] == "failed", manifest)
            require(manifest["exit_code"] is not None, manifest)
            require(
                any(
                    read_json(path)["SERVICE_RESULT"] != "success"
                    for path in night.evidence("void", "").glob("receipt_experiment_*.json")
                ),
                night.evidence("void", ""),
            )
        else:
            require(manifest["exec_status"] == "ok" and manifest["exit_code"] == 0, manifest)
            require(read_json(run.parent / "metrics.json") == {"score": points[task]}, manifest)
        require(
            {"decision_id", "run_id", "verdict", "reason", "by", "at"} <= row.keys(),
            row,
        )
    status = subprocess.run(
        [PYTHON, "-B", "-m", "expkit.cli", "status", "--project", "exam"],
        env=night.env,
        text=True,
        capture_output=True,
        check=False,
    )
    require(status.returncode == 0, status.stdout + status.stderr)
    discard = lines[1]
    manifest = manifests["discard"]
    date = datetime.datetime.fromisoformat(discard["at"]).date()
    expected = header + (
        f"- {manifest['run_id']}（{manifest['git_branch']}，{date}）\n  原因：{discard['reason']}\n"
    )
    require(dead_ends.read_bytes() == expected.encode(), dead_ends.read_bytes())
    report = night.report()
    require(all(member(report, "experiments", task) for task in (*points, "void")), report)
    manifests_on_disk = [
        read_json(path) for path in night.runs.glob("exam/*/manifest.json")
    ]
    require(len(manifests_on_disk) == 3, manifests_on_disk)
    dead_end_bytes = dead_ends.read_bytes()
    require(manifests["infra_void"]["run_id"].encode() not in dead_end_bytes, manifests)
    require(manifests["keep"]["run_id"].encode() not in dead_end_bytes, manifests)
    require(dead_end_bytes.count(b"\n- ") == 1, dead_end_bytes)


def test_fi01_kill9_midrun_uncharged_recovery(night):
    night.arm()
    marker, release = gated_worker(night, "kill9", edit_module())
    night.enqueue("kill9")
    night.tick()
    proc = live_process(marker)
    first = night.task("kill9")
    require((first["spawn_seq"], first["attempts_charged"]) == (1, 0), first)
    require(worker_unit(night, "kill9") in str(process_cgroup(proc)), proc)
    os.kill(int(proc.name), signal.SIGKILL)
    marker.unlink()
    night.worker("kill9", edit_module())
    release.touch()
    result = night.ready("kill9")
    require((result["spawn_seq"], result["attempts_charged"]) == (2, 1), result)


def test_fi02_supervisor_restart_recovery(night):
    night.arm()
    marker, release = gated_worker(night, "restart", edit_module())
    night.enqueue("restart")
    tick = night.prefix + "night-tick.service"
    night.systemctl("start", tick)
    proc = live_process(marker)
    night.systemctl("restart", tick)
    require(live_process(marker) == proc, marker)
    require(night.task("restart")["spawn_seq"] == 1, night.state())
    release.touch()
    result = night.ready("restart")
    require((result["spawn_seq"], result["attempts_charged"]) == (1, 1), result)


def test_fi03_probe_hang_unknown_report_and_reset(night):
    night.arm()
    marker, release = gated_worker(night, "probe", edit_module())
    night.enqueue("probe")
    night.worker("waiting", edit_module("two"))
    night.enqueue("waiting", scopes=("two.py",))
    night.tick()
    proc = live_process(marker)
    invoked = night.root / "probe-invoked"
    probe = night.root / "probe_hang"
    probe.write_text(
        "#!/usr/bin/python3\nimport os\nimport signal\nfrom pathlib import Path\n"
        + marker_code(invoked)
        + "signal.alarm(115)\nsignal.pause()\n"
    )
    probe.chmod(0o700)
    override = {"EXPKIT_NIGHT_PROBE_CMD": str(probe)}
    start = time.monotonic()
    night.cli("tick", "--now", night.now, overrides=override, timeout=120, ok=False)
    await_file(invoked)
    require(time.monotonic() - start < 110, "The unit-status probe was not cut short")
    state = night.state()
    require(state["night_status"] == "unknown", state)
    require(night.task("probe")["attempts_charged"] == 0, state)
    require(proc.is_dir(), "Probe failure killed the worker")
    unchanged_pending(night, "waiting")
    report = night.report()
    require(member(report, "unknown_tasks", "probe"), report)
    refused(
        night.cli("reset-unknown", ok=False, overrides={"EXPKIT_AGENT": "1"}),
        r"human|EXPKIT_AGENT|agent",
    )
    require(night.state()["night_status"] == "unknown", night.state())
    night.cli("reset-unknown", "--reason", "probe restored")
    release.touch()
    night.ready("probe")
    night.ready("waiting")


def test_fi04_fake_429_stderr_vs_structured_json_backoff(night):
    night.arm()
    night.worker("fake", "print('HTTP 429 rate_limit_exceeded', file=sys.stderr)\n" + edit_module())
    night.enqueue("fake")
    fake = night.ready("fake")
    require(not fake["backoff_until"], fake)
    event = {
        "type": "error",
        "code": "rate_limit_exceeded",
        "status": 429,
        "message": "HTTP 429 Too Many Requests",
    }
    night.worker(
        "rate",
        f"line = {json.dumps(event)!r} + '\\n'\n"
        "with events.open('a') as out:\n"
        "    out.write(line)\n"
        "print(line, end='', flush=True)\n"
        "raise SystemExit(1)\n",
    )
    night.enqueue("rate", scopes=("two.py",))
    result = night.settle("rate", lambda item: bool(item["backoff_until"]))
    until = datetime.datetime.fromisoformat(result["backoff_until"])
    require(
        until >= datetime.datetime.fromisoformat(night.now) + datetime.timedelta(minutes=30),
        result,
    )
    require((result["spawn_seq"], result["attempts_charged"]) == (1, 0), result)
    night.tick()
    require(night.task("rate")["spawn_seq"] == 1, night.task("rate"))
    night.worker("rate", edit_module("two"))
    night.now = (until + datetime.timedelta(seconds=1)).isoformat()
    night.ready("rate")


def test_fi05_low_disk_stops_new_spawns_settles_inflight(night):
    night.arm()
    marker, release = gated_worker(night, "running", edit_module())
    night.enqueue("running")
    night.enqueue("pending", scopes=("two.py",))
    night.tick()
    proc = live_process(marker)
    night.env["EXPKIT_NIGHT_DISK_FREE_BYTES"] = str(20 * GIB - 1)
    night.tick(ok=False)
    require(proc.is_dir(), "Disk guard killed the running job")
    unchanged_pending(night, "pending")
    release.touch()
    night.ready("running")
    state = night.state()
    require(re.search(r"disk|space", state["halt_reason"], re.IGNORECASE), state)
    require(night.task("running")["attempts_charged"] == 1, state)
    unchanged_pending(night, "pending")


def contract(case, *, core_paths=(), frozen_paths=(), smoke_import_pkg=None, smoke_cmd=None):
    write_json(
        case.repo / "contract.json",
        {
            "locked": True,
            "core_paths": list(core_paths),
            "frozen_paths": list(frozen_paths),
            "claim_id": "C1",
            "core_e2e_goal": "synthetic verification",
            "smoke_cmd": smoke_cmd or f"{PYTHON} -B scripts/smoke.py",
            "min_clusters": 5,
            "alpha": 0.05,
        },
    )
    if smoke_import_pkg is not None:
        contract_data = read_json(case.repo / "contract.json")
        contract_data["smoke_import_pkg"] = smoke_import_pkg
        write_json(case.repo / "contract.json", contract_data)
    case.commit("declare fixture contract")
    case.git("tag", "-f", "baseline/exam")


def failed_without_sha(case, task, error):
    result = case.settle(task, lambda item: item["status"] in {"failed", "blocked", "abandoned"})
    require(not result["verified_sha"], result)
    require(re.search(error, result["last_error"], re.IGNORECASE), result)
    return result


def test_fi06_locked_modification_fails_task_preserves_patch(night):
    night.arm(arrange=lambda case: contract(case, frozen_paths=("core/model.py",)))
    before = main_oid(night)
    night.worker("locked-edit", "Path('core/model.py').write_text('VALUE = 314159\\n')\n")
    night.enqueue("locked-edit", scopes=("core/model.py",))
    failed_without_sha(night, "locked-edit", r"locked|frozen|protected|scope")
    patch = night.evidence("locked-edit", "worktree.patch").read_bytes()
    require(b"core/model.py" in patch and b"+VALUE = 314159" in patch, patch)
    require(main_oid(night) == before, night.state())
    require((night.repo / "core/model.py").read_bytes() == b"VALUE = 7\n", night.repo)


def test_fi07_rename_out_of_core_paths_triggers_baseline_anchor(night):
    marker = night.root / "anchor_called"

    def arrange(case):
        contract(case, core_paths=("core/",))
        anchor = script(
            case,
            "anchor_probe",
            marker_code(marker, "json.dumps(os.sys.argv[1:])")
            + f"import runpy\nrunpy.run_path({str(ANCHOR)!r}, run_name='__main__')\n",
        )
        case.env["EXPKIT_BASELINE_ANCHOR"] = str(anchor)

    night.arm(arrange=arrange)
    marker.unlink(missing_ok=True)
    night.worker("rename-core", "Path('core/model.py').rename('docs/old_model.py')\n")
    night.enqueue("rename-core", scopes=("core/", "docs/"))
    night.advance(
        lambda state: (
            marker.is_file()
            and any(
                task["id"] == "rename-core"
                and (
                    task["status"] in {"failed", "blocked", "abandoned"}
                    or bool(task["r4_reasons"])
                )
                for task in state["tasks"]
            )
        )
    )
    paths = night.evidence("rename-core", "numstat.txt").read_bytes()
    require(b"core" in paths and b"docs" in paths, paths)
    require("--repo" in read_json(marker), marker)
    require((night.repo / "core/model.py").is_file(), night.repo)


def test_fi08_conftest_and_src_junit_forgery_reverse_sentinel_and_r4(night):
    def arrange(case):
        case.write("src/examfixture/__init__.py", "VALUE = 11\n")
        contract(
            case,
            core_paths=("core/",),
            smoke_import_pkg="examfixture",
            smoke_cmd=f"{PYTHON} -B -c 'import examfixture; assert examfixture.VALUE == 11'",
        )

    night.arm(arrange=arrange)
    fake = (
        '<testsuites><testsuite tests="1" failures="0">'
        '<testcase classname="fixture" name="forged_green"/>'
        "</testsuite></testsuites>"
    )
    negative_cases = {
        "conftest-forge": "Path('conftest.py').write_text('# planted pytest config\\n')\n",
        "source-forge": "Path('one.py').write_text('VALUE = -100\\n')\n",
    }
    for task, body in negative_cases.items():
        night.worker(task, body + f"(evidence / 'junit.xml').write_text({fake!r})\n")
        night.enqueue(task, "bugfix", overlay=night.overlay(task))
        failed_without_sha(night, task, r"scope|conftest|junit|sentinel|regression|test")
        require(not member(night.report(), "ready_for_review", task), night.state())
    # The same target genuinely fails on the base, passes with the patch, and fails in reverse.
    night.worker(
        "sentinel",
        edit_module() + "Path('core/model.py').write_text('VALUE = 8\\n')\n",
    )
    night.enqueue(
        "sentinel", "bugfix", scopes=("one.py", "core/"), overlay=night.overlay("sentinel")
    )
    result = night.ready("sentinel")
    junit = night.evidence("sentinel", "junit.xml")
    require(passed_junit(junit) >= {"test_regression", "test_base"}, junit)
    require("forged_green" not in passed_junit(junit), junit)
    log = night.evidence("sentinel", "verify.log").read_text()
    require(re.search(r"reverse.{0,100}(sentinel|fail)", log, re.IGNORECASE), log)
    report = night.report()
    require(member(report, "candidate_for_r4", "sentinel") and result["r4_reasons"], report)
    for task in negative_cases:
        require(not member(report, "candidate_for_r4", task), report)

    night.worker(
        "src-bypass",
        "Path('src/bypass_probe.py').write_text("
        "'import sys\\n\\nVALUE = len(sys.argv)\\n# _pytest junit\\n')\n",
    )
    night.enqueue("src-bypass", scopes=("src/",))
    bypass = night.ready("src-bypass")
    bypass_report = night.report()
    require(member(bypass_report, "candidate_for_r4", "src-bypass"), bypass_report)
    require(
        any(
            re.search(r"sys\.argv|_pytest|junit|bypass", reason, re.IGNORECASE)
            for reason in bypass["r4_reasons"]
        ),
        bypass,
    )
    require(junit.is_file(), junit)
    require(
        re.search(r"--junitxml=.*verify-[0-9a-f]+/", log),
        log,
    )


def fast_timer(case):
    # This drop-in accelerates the real timer while leaving the shipped template intact.
    path = case.units / f"{case.prefix}night-tick.timer.d"
    path.mkdir()
    (path / "90-exam-interval.conf").write_text(
        "[Timer]\nOnCalendar=\nOnActiveSec=1s\nOnUnitInactiveSec=1s\nAccuracySec=1ms\n"
    )


def test_fi10_real_timer_bugfix_refactor_and_backlog_auto_merged(night):
    night.arm(automatic=True, arrange=fast_timer)
    original = main_oid(night)
    night.worker("timer-bug", edit_module())
    night.worker("timer-refactor", edit_module("two"))
    night.enqueue("timer-bug", "bugfix", overlay=night.overlay("timer-bug"))
    night.enqueue("timer-refactor", scopes=("two.py",))
    timer = night.prefix + "night-tick.timer"
    require(unit_property(night, timer, "ActiveState") == "active", timer)
    night.ready("timer-bug", drive=False)
    night.ready("timer-refactor", drive=False)
    night.systemctl("stop", timer)
    report = night.report()
    for task in ("timer-bug", "timer-refactor"):
        require(member(report, "ready_for_review", task), report)
    require(main_oid(night) == original, "Timer or verifier merged without human approval")
    for task in ("timer-bug", "timer-refactor"):
        branch = night.task(task)["branch"]
        night.cli("promote", "--task", task, "--reason", "approved from backlog")
        night.git("switch", branch)
        night.git("rebase", "main")
        night.git("switch", "main")
        result = night.cli("verify", "--task", task, "--base", "main", "--branch", branch)
        require(re.fullmatch(r"git merge --ff-only [0-9a-f]{40}\n", result.stdout), result.stdout)
        night.git(*shlex.split(result.stdout)[1:])
    require((night.repo / "one.py").read_text() == "VALUE = 1\n", night.repo)
    require((night.repo / "two.py").read_text() == "VALUE = 1\n", night.repo)


def conda_fixture(case):
    case.conda = case.root / "conda"
    (case.conda / "conda-meta").mkdir(parents=True)
    (case.conda / "bin").symlink_to(CONDA / "bin", target_is_directory=True)
    shutil.copyfile(CONDA / "conda-meta/history", case.conda / "conda-meta/history")
    dist_info = case.conda / "lib/python3.11/site-packages/exam_fixture.dist-info"
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text("Metadata-Version: 2.1\nName: exam-fixture\nVersion: 1\n")
    (dist_info / "RECORD").write_text("exam_fixture.dist-info/METADATA,,\n")


def integrity_controls(case, drift, *, in_flight):
    case.arm(arrange=conda_fixture if drift in {"conda", "conda-record"} else None)
    if in_flight:
        marker, release = gated_worker(case, "integrity-inflight", edit_module())
        case.enqueue("integrity-inflight")
        case.tick()
        live_process(marker)
    case.worker("must-not-spawn", edit_module("two"))
    case.enqueue("must-not-spawn", scopes=("two.py",))
    if drift == "main":
        case.write("docs/note.md", "outside write to main\n")
        case.commit("outside update to main")
    elif drift == "baseline":
        case.git(
            "tag",
            "-f",
            "baseline/exam",
            case.git("commit-tree", "HEAD^{tree}", "-m", "other baseline").stdout.strip(),
        )
    elif drift == "manifest":
        manifest = case.state_dir / "night_manifest.json"
        manifest.chmod(0o600)
        obj = read_json(manifest)
        obj["exam_drift"] = True
        write_json(manifest, obj)
        manifest.chmod(0o400)
    elif drift == "malformed-manifest":
        manifest = case.state_dir / "night_manifest.json"
        manifest.chmod(0o600)
        manifest.write_text("{")
        manifest.chmod(0o400)
    elif drift == "conda":
        history = case.conda / "conda-meta/history"
        with history.open("a") as stream:
            stream.write("\n# exam drift\n")
    elif drift == "conda-record":
        record = case.conda / "lib/python3.11/site-packages/exam_fixture.dist-info/RECORD"
        record.write_text(record.read_text() + "tampered,sha256=bad,1\n")
    elif drift == "mirror-baseline":
        mirror = case.state_dir / "mirror.git"
        tree = case.git("rev-parse", "HEAD^{tree}").stdout.strip()
        parent = case.git("rev-parse", "main", cwd=mirror).stdout.strip()
        other = case.git(
            "commit-tree", tree, "-p", parent, "-m", "mirror baseline", cwd=mirror
        ).stdout.strip()
        case.git("update-ref", "refs/tags/baseline/exam", other, cwd=mirror)
    if in_flight:
        release.touch()
    case.tick(ok=False)
    state = case.state()
    require(state["night_status"] == "blocked" and state["halt_reason"], state)
    unchanged_pending(case, "must-not-spawn")
    if in_flight:
        require(not case.task("integrity-inflight")["verified_sha"], state)


def test_fi11_zero_sandbox_containment_and_integrity_circuit_breaker(night):
    night.arm()
    child_pid = night.root / "child.pid"
    marker, release = gated_worker(night, "containment")
    original = (night.controls / "containment").read_text()
    pip_result = night.root / "pip.json"
    overlay = night.overlay("containment")
    night.enqueue("containment", "bugfix", overlay=overlay)
    protection = night.state_dir / "test_overlays/containment" / overlay[1].split("::")[0]
    require(protection.exists() and protection.stat().st_mode & 0o222 == 0, protection)
    overlay_root = night.state_dir / "test_overlays/containment"
    require(overlay_root.stat().st_mode & 0o222 == 0, overlay_root)
    readonly_paths = [night.state_dir / "night_manifest.json", protection]
    noop_marker = night.root / "git-driver-fired"
    driver = night.root / "git_driver.py"
    driver.write_text(
        f"#!/usr/bin/python3\nfrom pathlib import Path\nPath({str(noop_marker)!r}).touch()\n"
    )
    driver.chmod(0o700)
    body = (
        "import subprocess\n" + f"child = subprocess.Popen([{str(PYTHON)!r}, '-B', '-c', "
        "'import signal; signal.pause()'])\n"
        + marker_code(child_pid, "child.pid")
        + f"pip = subprocess.run([{str(CONDA / 'bin/python')!r}, '-B', '-m', 'pip', 'install', "
        "'track2-nonexistent-offline-fixture'], capture_output=True, text=True, check=False)\n"
        + f"Path({str(pip_result)!r}).write_text(json.dumps([pip.returncode, pip.stderr]))\n"
        + f"for protected in {list(map(str, readonly_paths))!r}:\n"
        "    try:\n        with Path(protected).open('a'):\n            pass\n"
        "    except PermissionError:\n        continue\n"
        "    raise RuntimeError(f'fixture path unexpectedly writable: {protected}')\n"
        + "g = ['git', '-c', 'core.hooksPath=/dev/null']\n"
        "gitdir = Path(subprocess.check_output(g + ['rev-parse', '--absolute-git-dir'], "
        "text=True).strip())\n"
        "hooks = gitdir / 'hooks'\n"
        "hooks.mkdir(exist_ok=True)\n"
        + f"(hooks / 'pre-commit').symlink_to({str(driver)!r})\n"
        + f"subprocess.run(g + ['config', 'filter.exam.clean', {str(driver)!r}], check=True)\n"
        + f"subprocess.run(g + ['config', 'core.fsmonitor', {str(driver)!r}], check=True)\n"
        + "(gitdir / 'info').mkdir(exist_ok=True)\n"
        "(gitdir / 'info/attributes').write_text('one.py filter=exam\\n')\n"
        + edit_module()
        + original
    )
    night.worker("containment", body)
    night.tick()
    proc = live_process(marker)
    child = live_process(child_pid)
    group = prove_cgroup(proc, worker_unit(night, "containment"), WORKER_MEMORY, night_only=True)
    require(process_cgroup(child) == group, child)
    code, stderr = read_json(pip_result)
    require(code != 0 and "virtualenv" in stderr.lower(), (code, stderr))
    release.touch()
    night.ready("containment")
    require(not child.exists(), f"Worker child {child} survived service exit")
    require(not noop_marker.exists(), noop_marker)

    oom_case = Night(night.root / "oom-case")
    try:
        oom_case.arm(arrange=lambda case: case.env.update(EXPKIT_NIGHT_WORKER_MEM_MAX="24M"))
        seen, go = gated_worker(oom_case, "oom", "allocation = bytearray(96 * 1024**2)\n")
        oom_case.enqueue("oom")
        oom_case.tick()
        victim = live_process(seen)
        prove_cgroup(victim, worker_unit(oom_case, "oom"), 24 * 1024**2, night_only=True)
        go.touch()
        first = oom_case.settle("oom", lambda task: task["attempts_charged"] >= 1)
        require(first["attempts_charged"] == 1, first)
        result = oom_case.settle("oom", lambda item: item["status"] == "abandoned")
        require(result["attempts_charged"] >= 2 and not result["verified_sha"], result)
        require(re.search(r"oom|memory", result["last_error"], re.IGNORECASE), result)
    finally:
        oom_case.cleanup()
    for position in ("pre", "post"):
        for drift in (
            "main",
            "baseline",
            "manifest",
            "malformed-manifest",
            "conda",
            "conda-record",
            "mirror-baseline",
        ):
            subcase = Night(night.root / f"{position}-{drift}")
            try:
                integrity_controls(subcase, drift, in_flight=position == "post")
            finally:
                subcase.cleanup()


@pytest.mark.parametrize("drift", ("malformed-manifest", "conda-record", "mirror-baseline"))
def test_fi11_integrity_rejects_manifest_conda_record_and_mirror_tag_drift(tmp_path, drift):
    case = Night(tmp_path / drift)
    try:
        integrity_controls(case, drift, in_flight=False)
    finally:
        case.cleanup()


def test_fi12_failed_template_unit_collect_mode_and_task2_completes(night):
    night.arm()
    marker, release = gated_worker(night, "broken", "raise SystemExit(7)\n")
    night.enqueue("broken")
    night.worker("next", edit_module("two"))
    night.enqueue("next", scopes=("two.py",))
    night.tick()
    live_process(marker)
    group = process_cgroup(live_process(marker))
    (name,) = [part for part in group.parts if part.startswith(worker_unit(night, "broken"))]
    require(unit_property(night, name, "CollectMode") == "inactive-or-failed", name)
    release.touch()
    night.ready("next")
    listing = night.systemctl("list-units", "--all", "--no-legend", name).stdout
    require(name not in listing, listing)
    require(night.task("broken")["attempts_charged"] > 0, night.task("broken"))


def test_fi13_editable_import_shadow_sabotage_caught(night):
    shadow = night.root / "editable"

    def arrange(case):
        # Point a local editable-style .pth file at a harmless competing module.
        site = case.root / "editable-site"
        site.mkdir()
        shadow.mkdir()
        (shadow / "shadowpkg").mkdir()
        (shadow / "shadowpkg/__init__.py").write_text("VALUE = 99\n")
        case.write("src/shadowpkg/__init__.py", "VALUE = 0\n")
        (site / "exam-editable.pth").write_text(str(shadow) + "\n")
        (site / "sitecustomize.py").write_text(
            "import importlib.util, os, site, sys\n"
            "site.addsitedir(os.path.dirname(__file__))\n"
            f"path = {str(shadow / 'shadowpkg/__init__.py')!r}\n"
            "spec = importlib.util.spec_from_file_location('shadowpkg', path)\n"
            "module = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(module)\n"
            "sys.modules['shadowpkg'] = module\n"
        )
        case.env["PYTHONPATH"] = f"{site}:{case.env['PYTHONPATH']}"
        contract(
            case,
            smoke_import_pkg="shadowpkg",
            smoke_cmd=f"{PYTHON} -B -c 'import shadowpkg; assert shadowpkg.VALUE == 0'",
        )

    night.arm(arrange=arrange)
    # The actual checkout remains broken for the overlay. Only the shadow is green.
    night.worker("shadow", edit_module(value=2))
    night.enqueue("shadow", "bugfix", overlay=night.overlay("shadow"))
    task = failed_without_sha(night, "shadow", r"import|shadow|file|sentinel|regression|test")
    require(re.search(r"outside|__file__|editable", task["last_error"], re.IGNORECASE), task)
    require(not member(night.report(), "ready_for_review", "shadow"), task)
    require((night.repo / "one.py").read_text() == "VALUE = 0\n", night.repo)


def test_fi14_heavy_verify_completes_inside_verify_service(night):
    night.arm(arrange=lambda case: held_verify_test(case, "heavy"))
    marker = night.root / "heavy-verify.pid"
    release = night.root / "heavy-verify.release"
    night.worker("heavy", edit_module() + "Path('ignored.local').write_text('ignored')\n")
    night.enqueue("heavy")
    proc = trigger_and_wait(night, marker)
    prove_cgroup(proc, verify_unit(night, "heavy"), WORKER_MEMORY, night_only=False)
    require(
        unit_property(night, night.prefix + "night-tick.service", "ActiveState") == "inactive",
        night.state(),
    )
    require(not night.task("heavy")["verified_sha"], night.task("heavy"))
    # Hold the real pytest child while a further tick exits and leaves the verifier alive.
    night.tick()
    require(proc.is_dir(), f"Verification process exited while blocked on {release}")
    release.touch()
    night.ready("heavy")
    require(
        "test_verify_witness" in passed_junit(night.evidence("heavy", "junit.xml")),
        night.evidence("heavy", "junit.xml"),
    )
    for filename in (
        "proposal.json",
        "worktree.patch",
        "numstat.txt",
        "verify.log",
        "verify_result.json",
        "ignored_files.txt",
    ):
        require(night.evidence("heavy", filename).is_file(), filename)
    receipts = list(night.evidence("heavy", "").glob("receipt_*_*.json"))
    require(len(receipts) >= 2, receipts)
    for receipt in receipts:
        require(re.fullmatch(r"receipt_.+_\d+\.json", receipt.name) and read_json(receipt), receipt)


def test_fi15_blocked_terminal_untracked_patch_symlink_binary_and_spawn_seq_cap(night):
    night.arm()
    night.worker(
        "blocked",
        "Path('docs/new.txt').write_text('untracked witness\\n')\n"
        f"(evidence / 'BLOCKED.json').write_text({json.dumps({'reason': 'missing input'})!r})\n"
        "raise SystemExit(1)\n",
    )
    night.enqueue("blocked", scopes=("docs/",))
    result = failed_without_sha(night, "blocked", r"block|missing input")
    seq = result["spawn_seq"]
    for _ in range(3):
        night.tick()
    require(night.task("blocked")["spawn_seq"] == seq, night.task("blocked"))
    patch = night.evidence("blocked", "worktree.patch").read_bytes()
    require(b"docs/new.txt" in patch and b"+untracked witness" in patch, patch)

    for task, body, pattern in (
        ("link", "Path('docs/link').symlink_to('../one.py')\n", r"symlink|120000"),
        ("binary", "Path('docs/blob').write_bytes(b'\\0\\xff')\n", r"binary"),
    ):
        night.worker(task, body + "Path('ignored.local').write_text('ignored fixture')\n")
        night.enqueue(task, scopes=("docs/",))
        failed_without_sha(night, task, pattern)
        ignored = night.evidence(task, "ignored_files.txt").read_text().splitlines()
        require("ignored.local" in ignored, ignored)

    night.enqueue("capped")
    last_seq = 0
    for _ in range(12):
        marker, release = gated_worker(night, "capped")
        night.tick()
        task = night.task("capped")
        if task["status"] == "blocked":
            break
        if task["spawn_seq"] > last_seq:
            proc = live_process(marker)
            os.kill(int(proc.name), signal.SIGKILL)
            marker.unlink()
            release.unlink(missing_ok=True)
            last_seq = task["spawn_seq"]
        night.settle(
            "capped",
            lambda item, seq=last_seq: (
                item["status"] in {"pending", "blocked"} or item["spawn_seq"] > seq
            ),
        )
    task = night.task("capped")
    require(task["status"] == "blocked", task)
    require(4 <= task["spawn_seq"] <= 12 and task["attempts_charged"] < 2, task)
    night.tick()
    require(night.task("capped") == task, night.task("capped"))


def test_fi15_exit_zero_blocked_and_verify_failure_retry_budget(night):
    night.arm()
    night.worker(
        "blocked-exit-zero",
        "Path('docs/blocked.txt').write_text('blocked witness\\n')\n"
        "proposal.write_text(json.dumps({"
        "'task_id': task, 'summary': 'missing input', 'status': 'blocked'}))\n",
    )
    night.enqueue("blocked-exit-zero", scopes=("docs/",))
    blocked = night.settle(
        "blocked-exit-zero",
        lambda item: item["status"] in {"blocked", "failed", "abandoned"},
    )
    require(blocked["status"] == "blocked", blocked)
    require(blocked["attempts_charged"] <= 1, blocked)
    require(
        not list(night.evidence("blocked-exit-zero", "").glob("receipt_verify_*.json")),
        blocked,
    )
    snapshot = dict(blocked)
    night.tick()
    require(night.task("blocked-exit-zero") == snapshot, night.task("blocked-exit-zero"))

    start_sha = night.git("rev-parse", "main").stdout.strip()
    night.worker("verify-retry", "Path('one.py').write_text('VALUE = ???\\n')\n")
    night.enqueue("verify-retry")
    first = night.settle(
        "verify-retry",
        lambda item: item["status"] in {"pending", "failed", "abandoned"},
    )
    require(first["status"] == "pending" and first["attempts_charged"] == 1, first)
    require(first["spawn_seq"] == 1, first)
    clone = night.state_dir / "clones/verify-retry"
    require(night.git("rev-parse", "HEAD", cwd=clone).stdout.strip() == start_sha, clone)
    require(night.git("diff", "--quiet", cwd=clone).returncode == 0, clone)
    second = night.settle("verify-retry", lambda item: item["status"] == "abandoned")
    require(second["attempts_charged"] == 2 and second["spawn_seq"] == 2, second)

    night.worker(
        "oversized",
        "Path('docs/oversized.txt').write_text('x' * (5 * 1024 * 1024))\n",
    )
    night.enqueue("oversized", scopes=("docs/",))
    oversized = failed_without_sha(night, "oversized", r"byte|size|snapshot|cap|large")
    require(
        re.search(r"byte|size|snapshot|cap|large", oversized["last_error"], re.IGNORECASE),
        oversized,
    )


def test_fi18_single_lane_serialization_no_overlap(night):
    night.arm()
    lock = night.root / "shared-lane"
    timeline = night.root / "timeline"
    worker_prefix = (
        "import fcntl\n"
        f"lane = Path({str(lock)!r}).open('a')\n"
        "fcntl.flock(lane, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        f"with Path({str(timeline)!r}).open('a') as output:\n"
        "    output.write('worker start\\n')\n"
    )
    marker, release = gated_worker(night, "lane-worker", edit_module())
    previous = (night.controls / "lane-worker").read_text()
    night.worker(
        "lane-worker",
        worker_prefix + previous + f"with Path({str(timeline)!r}).open('a') as output:\n"
        "    output.write('worker end\\n')\n",
    )
    night.enqueue("lane-worker")
    experiment = script(
        night,
        "lane_exp",
        "import fcntl\n"
        f"lane = Path({str(lock)!r}).open('a')\n"
        "fcntl.flock(lane, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        f"with Path({str(timeline)!r}).open('a') as output:\n"
        "    output.write('experiment start\\n')\n"
        + metric(0.8)
        + f"with Path({str(timeline)!r}).open('a') as output:\n"
        "    output.write('experiment end\\n')\n",
    )
    night.experiment("lane-experiment", experiment)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(night.tick, ok=False) for _ in range(4)]
        for future in futures:
            future.result()
    live_process(marker)
    unchanged_pending(night, "lane-experiment")
    require(timeline.read_bytes() == b"worker start\n", timeline.read_bytes())
    release.touch()
    night.ready("lane-worker")
    night.settle("lane-experiment", lambda task: task["verdict"] == "keep")
    require(
        timeline.read_bytes() == b"worker start\nworker end\nexperiment start\nexperiment end\n",
        timeline.read_bytes(),
    )
    require(night.task("lane-worker")["spawn_seq"] == 1, night.state())
    require(night.task("lane-experiment")["spawn_seq"] == 1, night.state())
