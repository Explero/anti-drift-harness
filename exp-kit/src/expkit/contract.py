import hashlib
import math
import os
import subprocess
from pathlib import Path

from .checks import (
    load_json_no_dups,
    validate_redline_rule,
    validate_safe_relative_path,
    validate_target_slices,
    verify_data_manifest,
)

PROTECTED_KEYS = (
    "claim_id",
    "core_e2e_goal",
    "domain_redlines",
    "min_clusters",
    "alpha",
    "frozen_paths",
    "target_slices",
    "data_manifest",
    "ablation_policy",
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
    verify_manifest_data=False,
    data_root=None,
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
            contract = load_json_no_dups(source.decode("utf-8-sig"), "contract.json")
        except (UnicodeDecodeError, ValueError) as error:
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
    trunk_ref = None
    for ref in candidates if anchor_repo.is_dir() else ():
        result = subprocess.run(
            ["git", "show", f"{ref}:contract.json"],
            cwd=anchor_repo,
            capture_output=True,
            check=False,
        )
        if result.returncode == 0:
            try:
                candidate = load_json_no_dups(
                    result.stdout.decode("utf-8-sig"), f"{ref}:contract.json"
                )
            except (UnicodeDecodeError, ValueError):
                continue
            if isinstance(candidate, dict) and (
                candidate.get("locked") is True
                or (
                    candidate.get("locked") is not False
                    and any(k in candidate for k in PROTECTED_KEYS)
                )
            ):
                trunk_contract = candidate
                trunk_ref = ref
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
    if (
        isinstance(manifest, dict)
        and manifest.get("contract_sha256")
        and (source is None or hashlib.sha256(source).hexdigest() != manifest["contract_sha256"])
    ):
        raise ValueError(
            "CONTRACT_TAMPERED: snapshot contract.json missing or hash differs from manifest"
        )
    if source is None:
        expects_contract = claim is not None or (
            isinstance(manifest, dict)
            and any(manifest.get(k) for k in ("claim_id", "core_e2e_goal", "contract_sha256"))
        )
        if trunk_repo is not None and not Path(trunk_repo).is_dir() and expects_contract:
            raise ValueError(
                "CONTRACT_TAMPERED: trunk repository unavailable and snapshot contract.json "
                "is missing"
            )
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
    if "frozen_paths" in contract:
        raw_fp = contract["frozen_paths"]
        if not isinstance(raw_fp, list):
            raise ValueError("CONTRACT_INVALID: frozen_paths must be a list of relative paths")
        for fp_item in raw_fp:
            if not isinstance(fp_item, str) or not fp_item.strip():
                raise ValueError("CONTRACT_INVALID: frozen_paths contains invalid entry")
            try:
                validate_safe_relative_path(fp_item.rstrip("/"), "frozen_paths")
            except ValueError as error:
                raise ValueError(f"CONTRACT_INVALID: {error}") from error
    if "data_manifest" in contract:
        try:
            dm_norm = validate_safe_relative_path(contract["data_manifest"], "data_manifest")
        except ValueError as error:
            raise ValueError(f"CONTRACT_INVALID: {error}") from error
        frozen_raw = contract.get("frozen_paths")
        if not isinstance(frozen_raw, list) or not frozen_raw:
            raise ValueError(
                "CONTRACT_INVALID: data_manifest requires non-empty frozen_paths covering it"
            )
        frozen_clean = [
            validate_safe_relative_path(p.rstrip("/"), "frozen_paths")
            for p in frozen_raw
            if isinstance(p, str) and p.strip().rstrip("/").lower() != "contract.json"
        ]
        if not any(dm_norm == px or dm_norm.startswith(px + "/") for px in frozen_clean):
            raise ValueError(
                f"CONTRACT_INVALID: data_manifest '{dm_norm}' must be covered by frozen_paths"
            )
        manifest_file = repo_path / dm_norm
        if repo_path.is_dir():
            if not manifest_file.is_file():
                raise ValueError(
                    f"CONTRACT_INVALID: data_manifest file missing at {dm_norm}"
                )
            if trunk_ref is not None and anchor_repo.is_dir():
                trunk_dm = subprocess.run(
                    ["git", "show", f"{trunk_ref}:{dm_norm}"],
                    cwd=anchor_repo,
                    capture_output=True,
                    check=False,
                )
                if trunk_dm.returncode != 0:
                    raise ValueError(
                        f"CONTRACT_TAMPERED: data_manifest '{dm_norm}' missing on locked trunk"
                    )
                if manifest_file.read_bytes() != trunk_dm.stdout:
                    raise ValueError(
                        f"CONTRACT_TAMPERED: data_manifest '{dm_norm}' differs from locked trunk"
                    )
            env_set = ("EXPKIT_DATA_ROOT" in os.environ) or ("BASELINE_DATA_ROOT" in os.environ)
            if verify_manifest_data or data_root is not None or env_set:
                if data_root is not None:
                    chosen_root = data_root
                elif "EXPKIT_DATA_ROOT" in os.environ:
                    chosen_root = os.environ["EXPKIT_DATA_ROOT"]
                elif "BASELINE_DATA_ROOT" in os.environ:
                    chosen_root = os.environ["BASELINE_DATA_ROOT"]
                else:
                    chosen_root = repo_path
                verify_data_manifest(manifest_file, chosen_root)
    if (
        trunk_contract is not None
        and trunk_ref is not None
        and anchor_repo.is_dir()
        and repo_path.is_dir()
        and isinstance(trunk_contract.get("frozen_paths"), list)
    ):
        for raw_fp in trunk_contract["frozen_paths"]:
            if not isinstance(raw_fp, str) or not raw_fp.strip():
                continue
            fp_norm = validate_safe_relative_path(raw_fp.rstrip("/"), "frozen_paths")
            if fp_norm.lower() == "contract.json":
                continue
            ls_trunk = subprocess.run(
                ["git", "ls-tree", "-r", "-z", trunk_ref, "--", fp_norm],
                cwd=anchor_repo,
                capture_output=True,
                check=False,
            )
            if ls_trunk.returncode != 0 or not ls_trunk.stdout:
                raise ValueError(
                    f"CONTRACT_TAMPERED: frozen_path '{fp_norm}' missing on locked trunk"
                )
            expected_files = {}
            for entry in ls_trunk.stdout.split(b"\x00"):
                if not entry:
                    continue
                meta_b, path_b = entry.split(b"\t", 1)
                expected_files[path_b.decode("utf-8", "surrogateescape")] = (
                    meta_b.decode("ascii").split()[2]
                )
            target = repo_path / fp_norm
            actual_files = set()
            if target.is_file():
                actual_files.add(target.relative_to(repo_path).as_posix())
            elif target.is_dir():
                for child in target.rglob("*"):
                    if child.is_file():
                        actual_files.add(child.relative_to(repo_path).as_posix())
            if actual_files != set(expected_files):
                raise ValueError(
                    f"CONTRACT_TAMPERED: frozen_path '{fp_norm}' file set differs from locked trunk"
                )
            for rel_f, blob_sha in expected_files.items():
                blob = subprocess.run(
                    ["git", "cat-file", "blob", blob_sha],
                    cwd=anchor_repo,
                    capture_output=True,
                    check=False,
                )
                if blob.returncode != 0 or (repo_path / rel_f).read_bytes() != blob.stdout:
                    raise ValueError(
                        f"CONTRACT_TAMPERED: frozen file '{rel_f}' differs from locked trunk"
                    )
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
