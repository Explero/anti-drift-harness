import hashlib
import json
import shlex
import subprocess
import sys
from pathlib import Path

from check_track2_loc import ROOT

from expkit.protected_paths import touches_protected_path


def test_protected_paths_fixtures():
    expected_hashes = {
        "src/expkit/protected_paths.py": (
            "99edd1024a2e821a97e830751f12e26c656827172db64c86edec527fda342cc3"
        ),
        "tests/protected_paths_fixtures.json": (
            "9dc9f2c74b47752f36320abec46706bb74b21c1cdc43240f1bf02dd39e561d6e"
        ),
    }
    for relative, expected in expected_hashes.items():
        actual = hashlib.sha256((ROOT / relative).read_bytes()).hexdigest()
        if actual != expected:
            raise AssertionError(f"{relative}: expected SHA-256 {expected}, got {actual}")
    cases = json.loads((ROOT / "tests/protected_paths_fixtures.json").read_bytes())["cases"]
    if len(cases) != 21 or len({case["id"] for case in cases}) != 21:
        raise AssertionError("The canonical table must contain 21 distinct fixtures")
    for case in cases:
        hit, paths = touches_protected_path(case["changed_paths"], case["contract"])
        if hit is not case["expected"] or bool(paths) != hit:
            raise AssertionError(f"{case['id']}: expected {case['expected']}, got {(hit, paths)}")
        if any(path not in case["changed_paths"] for path in paths):
            raise AssertionError(f"{case['id']}: reported paths outside diff: {paths}")


def directives(path):
    result = {}
    section = None
    for line in path.read_text().replace("\\\n", " ").splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            continue
        key, delimiter, value = line.partition("=")
        if section is None or not delimiter:
            raise AssertionError(f"{path}: invalid directive {line!r}")
        result.setdefault(section, {}).setdefault(key.strip(), []).append(value.strip())
    return result


def expect(section, **expected):
    for key, value in expected.items():
        if section.get(key, [None])[-1] != value:
            raise AssertionError(f"{key}: expected {value!r}, got {section.get(key)!r}")


def environment(service):
    return dict(
        token.split("=", 1)
        for value in service.get("Environment", [])
        for token in shlex.split(value)
    )


def commands(service, name):
    return [shlex.split(value) for value in service.get(name, []) if value]


def check_unit_directives(directory):
    tick = directives(directory / "night-tick.service")["Service"]
    expect(tick, Type="oneshot", TimeoutStartSec="2m", MemoryMax="512M")
    if not any(Path(arg).name == "flock" for argv in commands(tick, "ExecStart") for arg in argv):
        raise AssertionError("night-tick.service needs flock")
    for unit, runtime in [("night-worker@", "20m"), ("night-verify@", "10m")]:
        parsed = directives(directory / f"{unit}.service")
        unit_section = parsed["Unit"]
        service = parsed["Service"]
        expect(unit_section, CollectMode="inactive-or-failed")
        if service.get("Type", [None])[-1] not in {"exec", "simple"}:
            raise AssertionError(
                f"{unit}: Type=exec or Type=simple is required for RuntimeMaxSec enforcement"
            )
        expect(
            service,
            RuntimeMaxSec=runtime,
            MemoryMax="4G",
            MemorySwapMax="0",
            KillMode="control-group",
        )
        unset = {item for line in service.get("UnsetEnvironment", []) for item in shlex.split(line)}
        if "SSH_AUTH_SOCK" not in unset or not commands(service, "ExecStopPost"):
            raise AssertionError(f"{unit} must unset SSH_AUTH_SOCK and run ExecStopPost")
        env = environment(service)
        expected = {"PIP_NO_INDEX": "1", "PIP_REQUIRE_VIRTUALENV": "1"}
        if unit == "night-worker@":
            expected.update(EXPKIT_AGENT="1", EXPKIT_NIGHT_ONLY="1", UV_OFFLINE="1")
        if any(env.get(key) != value for key, value in expected.items()):
            raise AssertionError(f"{unit}: {env!r} does not include {expected!r}")
        if unit == "night-verify@" and "EXPKIT_NIGHT_ONLY" in env:
            raise AssertionError("verify must not set EXPKIT_NIGHT_ONLY")
    if "EXPKIT_NIGHT_ONLY" in environment(tick):
        raise AssertionError("tick must not set EXPKIT_NIGHT_ONLY")
    tsp = directives(directory / "tsp-server.service")["Service"]
    expect(tsp, Type="forking", ExitType="cgroup")
    for directive, flag in [("ExecStart", "-l"), ("ExecStop", "-K")]:
        if not any(argv[0] == "/usr/bin/tsp" and flag in argv for argv in commands(tsp, directive)):
            raise AssertionError(f"tsp-server.service needs {directive}=/usr/bin/tsp {flag}")
    for name in ("night-tick", "night-report"):
        timer = directives(directory / f"{name}.timer")["Timer"]
        triggers = {
            "OnCalendar",
            "OnActiveSec",
            "OnStartupSec",
            "OnBootSec",
            "OnUnitActiveSec",
            "OnUnitInactiveSec",
        }
        if not timer.keys() & triggers:
            raise AssertionError(f"{name}.timer has no trigger")
        if timer.get("Unit", [f"{name}.service"])[-1] != f"{name}.service":
            raise AssertionError(f"{name}.timer targets the wrong service")
    if not commands(directives(directory / "night-report.service")["Service"], "ExecStart"):
        raise AssertionError("night-report.service has no ExecStart")


def test_track2_loc_and_systemd_gates():
    result = subprocess.run(
        [sys.executable, "-B", str(ROOT / "tests/check_track2_loc.py"), "--max-loc", "900"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if result.returncode:
        raise AssertionError(result.stdout + result.stderr)
    report = json.loads(result.stdout)
    if report["errors"] or report["total"] != sum(report["files"].values()):
        raise AssertionError(report)
    if report["total"] > 900:
        raise AssertionError(report)
    check_unit_directives(Path(ROOT / "ops/systemd"))
