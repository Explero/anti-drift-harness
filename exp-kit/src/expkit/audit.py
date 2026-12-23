import hashlib
import json
import os
import subprocess
import tomllib
from pathlib import Path

GATES = ("R2", "R3", "R4")


class AuditError(RuntimeError):
    pass


def _nonempty_str(obj, key):
    value = obj.get(key) if isinstance(obj, dict) else None
    if not isinstance(value, str) or not value.strip():
        raise AuditError(f"{key} must be a non-empty string")
    return value.strip()


def audit_required(project_dir):
    if os.environ.get("EXPKIT_REQUIRE_AUDIT") == "1":
        return True
    path = Path(project_dir) / "project.toml"
    if not path.is_file():
        return False
    value = tomllib.loads(path.read_text()).get("require_audit", False)
    if not isinstance(value, bool):
        raise AuditError("project.toml require_audit must be a boolean")
    return value


def _git(repo, *args):
    result = subprocess.run(
        ("git", "-C", str(repo), *args), text=True, capture_output=True, check=False
    )
    if result.returncode:
        raise AuditError(result.stderr.strip() or f"git command failed: {' '.join(args)}")
    return result.stdout.strip()


def expected_target(gate, repo=None, run_id=None):
    if gate not in GATES:
        raise AuditError(f"unsupported gate: {gate!r}")
    if gate == "R4":
        if not isinstance(run_id, str) or not run_id.strip():
            raise AuditError("R4 requires non-empty run_id")
        return run_id.strip()
    if repo is None:
        raise AuditError(f"{gate} requires repo")
    if gate == "R2":
        prep = _git(repo, "rev-parse", "HEAD:prepare_and_eval")
        locked = subprocess.run(
            ("git", "-C", str(repo), "rev-parse", "--verify", "-q", "HEAD:locked"),
            text=True,
            capture_output=True,
            check=False,
        )
        return f"{prep}:{locked.stdout.strip() if locked.returncode == 0 else 'nolocked'}"
    return _git(repo, "rev-parse", "HEAD")


def validate_receipt(receipt, *, root, want_target, expected_gate=None):
    if (
        not isinstance(receipt, dict)
        or receipt.get("schema") != 1
        or type(receipt.get("schema")) is not int
    ):
        raise AuditError("receipt schema must be integer 1")
    gate = receipt.get("gate")
    if gate not in GATES or (expected_gate is not None and gate != expected_gate):
        raise AuditError("invalid receipt gate")
    if _nonempty_str(receipt, "target_id") != want_target:
        raise AuditError("target_id mismatch")
    _nonempty_str(receipt, "builder_model")
    _nonempty_str(receipt, "auditor_model")
    builder = _nonempty_str(receipt, "builder_session_id")
    auditor = _nonempty_str(receipt, "auditor_session_id")
    if builder == auditor:
        raise AuditError("auditor_session_id must differ from builder_session_id")
    if receipt.get("verdict") != "PASS":
        raise AuditError("verdict must be PASS")
    files = receipt.get("inspected_files")
    if (
        not isinstance(files, list)
        or not files
        or not all(isinstance(item, dict) for item in files)
    ):
        raise AuditError("inspected_files must be a non-empty list of objects")
    root = Path(root)
    root_resolved = root.resolve()
    paths = []
    for item in files:
        raw = _nonempty_str(item, "path")
        rel = Path(raw)
        if rel.is_absolute() or ".." in rel.parts:
            raise AuditError(f"invalid inspected path: {raw}")
        full = (root / rel).resolve()
        if not full.is_relative_to(root_resolved) or not full.is_file():
            raise AuditError(f"inspected file is missing or escapes root: {raw}")
        digest = hashlib.sha256(full.read_bytes()).hexdigest()
        if digest != _nonempty_str(item, "sha256"):
            raise AuditError(f"sha256 mismatch for {raw}")
        if gate in ("R2", "R3"):
            status = subprocess.run(
                ("git", "-C", str(root), "status", "--porcelain", "--", raw),
                text=True,
                capture_output=True,
                check=False,
            )
            if status.stdout:
                raise AuditError(f"inspected file is uncommitted: {raw}")
        paths.append(rel)
    if gate == "R2" and not any(
        p.parts and p.parts[0] in ("prepare_and_eval", "locked") for p in paths
    ):
        raise AuditError(
            "R2 receipt must inspect at least one file in prepare_and_eval/ or locked/"
        )
    if gate == "R3" and not any(
        p.suffix == ".py" and p.parts[0] not in ("tests", "locked") for p in paths
    ):
        raise AuditError("R3 receipt must inspect at least one non-test .py source file")
    if gate == "R4" and not any(p.as_posix() == "manifest.json" for p in paths):
        raise AuditError("R4 receipt must inspect run manifest.json")
    checks = receipt.get("executed_checks")
    if not isinstance(checks, list) or not checks or not all(isinstance(c, dict) for c in checks):
        raise AuditError("executed_checks must be a non-empty list of objects")
    for check in checks:
        _nonempty_str(check, "cmd")
        _nonempty_str(check, "evidence_snippet")
        if type(check.get("exit_code")) is not int or check["exit_code"] != 0:
            raise AuditError("executed check exit_code must be integer 0")


def write_receipt(receipt, *, project_dir, root, want_target, expected_gate=None):
    if os.environ.get("EXPKIT_AGENT") == "1":
        raise AuditError("record-audit is unavailable when EXPKIT_AGENT=1")
    validate_receipt(receipt, root=root, want_target=want_target, expected_gate=expected_gate)
    body = (
        json.dumps(receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"
    ).encode()
    digest = hashlib.sha256(body).hexdigest()[:16]
    audits = Path(project_dir) / "audits"
    audits.mkdir(parents=True, exist_ok=True)
    out = audits / f"{receipt['gate']}__{digest}.json"
    try:
        with out.open("xb") as stream:
            stream.write(body)
    except FileExistsError as error:
        raise AuditError(f"receipt already exists: {out.name}") from error
    return out


def require_receipt(gate, *, project_dir, root, repo=None, run_id=None):
    if not audit_required(project_dir):
        return None
    want = expected_target(gate, repo=repo, run_id=run_id)
    errors = []
    for path in sorted((Path(project_dir) / "audits").glob(f"{gate}__*.json")):
        body = path.read_bytes()
        if hashlib.sha256(body).hexdigest()[:16] != path.stem.split("__", 1)[1]:
            errors.append("content hash mismatch (tampered)")
            continue
        try:
            validate_receipt(json.loads(body), root=root, want_target=want, expected_gate=gate)
            return path
        except (AuditError, json.JSONDecodeError) as error:
            errors.append(str(error))
    detail = "; ".join(errors)
    message = (
        f"AUDIT_REQUIRED: no valid {gate} receipt for target {want}. {detail} -> "
        "run independent audit and stamp via: expkit record-audit "
        f"--project {Path(project_dir).name} "
        f"--gate {gate} --builder-session <id> --auditor-model <model> "
        f"--auditor-session <id> --inspect <path> --run-check '<command>'"
    )
    raise AuditError(message)
