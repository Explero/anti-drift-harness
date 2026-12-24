import json
import math
import subprocess
from pathlib import Path

from .checks import (
    validate_redline_rule,
    validate_safe_relative_path,
    validate_target_slices,
)

PROTECTED_KEYS = (
    "claim_id",
    "core_e2e_goal",
    "domain_redlines",
    "min_clusters",
    "alpha",
    "target_slices",
    "data_manifest",
)


def _strict_json_equal(a, b):
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_strict_json_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_strict_json_equal(x, y) for x, y in zip(a, b, strict=True))
    return a == b


def validate_contract_gate(
    repo,
    *,
    claim=None,
    config_path=None,
    command=None,
    manifest=None,
    require_coverage=True,
    require_locked=True,
    trunk_repo=None,
):
    repo_path = Path(repo)
    path = repo_path / "contract.json"
    source = None
    if repo_path.is_dir():
        head_contract = subprocess.run(
            ["git", "show", "HEAD:contract.json"],
            cwd=repo_path,
            capture_output=True,
            check=False,
        )
        if head_contract.returncode == 0:
            if not path.is_file() or path.read_bytes() != head_contract.stdout:
                raise ValueError(
                    "CONTRACT_TAMPERED: working-tree contract.json differs from HEAD:contract.json"
                )
            source = head_contract.stdout
        elif path.is_file():
            source = path.read_bytes()
    elif path.is_file():
        source = path.read_bytes()
    if source is None:
        contract = None
    else:
        try:
            contract = json.loads(source)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError(f"CONTRACT_INVALID: {error}") from error
    anchor_repo = Path(trunk_repo) if trunk_repo is not None else repo_path
    default_ref = ""
    if anchor_repo.is_dir():
        default_ref = subprocess.run(
            ["git", "symbolic-ref", "-q", "refs/remotes/origin/HEAD"],
            cwd=anchor_repo,
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
    candidates = ["refs/heads/main", "refs/heads/master"]
    if default_ref.startswith("refs/remotes/origin/"):
        candidate_ref = "refs/heads/" + default_ref.removeprefix("refs/remotes/origin/")
        if candidate_ref not in candidates:
            candidates.append(candidate_ref)
    trunk_contract = None
    for ref in candidates if anchor_repo.is_dir() else ():
        result = subprocess.run(
            ["git", "show", f"{ref}:contract.json"],
            cwd=anchor_repo,
            capture_output=True,
            check=False,
        )
        if result.returncode == 0:
            try:
                candidate = json.loads(result.stdout)
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if isinstance(candidate, dict) and (
                candidate.get("locked") is True
                or (
                    candidate.get("locked") is not False
                    and any(k in candidate for k in PROTECTED_KEYS)
                )
            ):
                trunk_contract = candidate
                break
    if trunk_contract is not None and (
        not isinstance(contract, dict)
        or any(
            (k in trunk_contract) != (k in contract)
            or (k in trunk_contract and not _strict_json_equal(contract[k], trunk_contract[k]))
            for k in PROTECTED_KEYS
        )
        or contract.get("locked") is not True
    ):
        raise ValueError("CONTRACT_TAMPERED: contract differs from locked trunk contract")
    if source is None:
        return None
    required = (
        "claim_id",
        "core_e2e_goal",
        "domain_redlines",
        "min_clusters",
        "alpha",
        "locked",
        "passes",
    )
    if not isinstance(contract, dict) or any(key not in contract for key in required):
        raise ValueError("CONTRACT_INVALID: contract.json schema is invalid")
    if require_locked and contract.get("locked") is not True:
        raise ValueError(
            "CONTRACT_UNLOCKED: contract.json must be locked (locked=true) for "
            "confirmatory launch or verdict keep"
        )
    goal = contract["core_e2e_goal"]
    alpha = contract["alpha"]
    if (
        not isinstance(contract["claim_id"], str)
        or not contract["claim_id"].strip()
        or not isinstance(goal, str)
        or not goal.strip()
        or goal.strip().lower() in {"none", "null"}
        or goal.strip().lower().startswith(("tbd", "todo"))
        or not isinstance(contract["domain_redlines"], list)
        or isinstance(contract["min_clusters"], bool)
        or not isinstance(contract["min_clusters"], int)
        or contract["min_clusters"] < 1
        or isinstance(alpha, bool)
        or not isinstance(alpha, (int, float))
        or not math.isfinite(alpha)
        or not 0 < alpha < 1
        or not isinstance(contract["locked"], bool)
        or not isinstance(contract["passes"], bool)
    ):
        raise ValueError("CONTRACT_INVALID: contract.json field types or values are invalid")
    for rule in contract["domain_redlines"]:
        try:
            validate_redline_rule(rule)
        except ValueError as error:
            raise ValueError(f"CONTRACT_INVALID: {error}") from error
    if "target_slices" in contract:
        try:
            validate_target_slices(contract["target_slices"])
        except ValueError as error:
            raise ValueError(f"CONTRACT_INVALID: {error}") from error
    if "data_manifest" in contract:
        try:
            validate_safe_relative_path(contract["data_manifest"], "data_manifest")
        except ValueError as error:
            raise ValueError(f"CONTRACT_INVALID: {error}") from error
    if 2 ** (-contract["min_clusters"]) >= alpha:
        raise ValueError("CONTRACT_INVALID: min_clusters cannot achieve alpha")
    if claim is not None and claim != contract["claim_id"]:
        raise ValueError("CONTRACT_INVALID: claim does not match contract claim_id")
    if require_coverage:
        config_text = ""
        if config_path and Path(config_path).is_file():
            config_text = Path(config_path).read_text()
        command_text = command if isinstance(command, str) else " ".join(map(str, command or []))
        config_lower = config_text.lower()
        command_lower = command_text.lower()
        covered = goal.lower() in config_lower or goal.lower() in command_lower
        covered = covered or (isinstance(manifest, dict) and manifest.get("core_e2e_goal") == goal)
        if not covered:
            raise ValueError("CORE_E2E_GOAL_UNCOVERED: run does not cover contract goal")
    return contract
