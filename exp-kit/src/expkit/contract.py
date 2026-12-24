import hashlib
import math
import os
import re
import subprocess
from pathlib import Path

from ._strict_io import (
    assert_git_no_replace_or_grafts,
    assert_no_link_ancestors,
    is_link_or_reparse,
    read_bytes_no_symlink,
)
from .checks import (
    load_json_no_dups,
    validate_redline_rule,
    validate_safe_relative_path,
    validate_target_slices,
    verify_data_manifest_bytes,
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
_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_HEX40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_ABLATION_POLICY_KEYS = frozenset({"min_seeds", "z", "min_modules", "variance_mode"})


def _git_clean(repo: Path, *args: str, text: bool = False):
    env = {**os.environ, "GIT_NO_REPLACE_OBJECTS": "1"}
    return subprocess.run(
        ["git", "--no-replace-objects", *args],
        cwd=repo,
        capture_output=True,
        text=text,
        env=env,
        check=False,
    )


def _strict_json_equal(a, b):
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_strict_json_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_strict_json_equal(x, y) for x, y in zip(a, b, strict=True))
    return a == b


def _validate_ablation_policy(policy):
    if not isinstance(policy, dict):
        raise ValueError("CONTRACT_INVALID: ablation_policy must be a JSON object")  # noqa: TRY004
    unknown = set(policy) - _ABLATION_POLICY_KEYS
    if unknown:
        raise ValueError(f"CONTRACT_INVALID: unknown ablation_policy keys {sorted(unknown)}")
    if "min_seeds" in policy and (
        isinstance(policy["min_seeds"], bool)
        or not isinstance(policy["min_seeds"], int)
        or policy["min_seeds"] < 3
    ):
        raise ValueError("CONTRACT_INVALID: ablation_policy.min_seeds must be int >= 3")
    if "min_modules" in policy and (
        isinstance(policy["min_modules"], bool)
        or not isinstance(policy["min_modules"], int)
        or policy["min_modules"] != 2
    ):
        raise ValueError(
            "CONTRACT_INVALID: ablation_policy.min_modules must be 2 "
            "(cannot weaken 2-module Stage-4 ablation floor)"
        )
    if "z" in policy and (
        isinstance(policy["z"], bool)
        or not isinstance(policy["z"], (int, float))
        or not math.isfinite(policy["z"])
        or float(policy["z"]) < 2.0
    ):
        raise ValueError("CONTRACT_INVALID: ablation_policy.z must be finite >= 2.0")
    if "variance_mode" in policy and policy["variance_mode"] not in {
        "stochastic",
        "deterministic",
    }:
        raise ValueError("CONTRACT_INVALID: invalid ablation_policy.variance_mode")


def _validate_contract_fields(
    contract, *, label="contract.json", require_all=True, validate_redlines=True
):
    required = (
        "claim_id",
        "core_e2e_goal",
        "domain_redlines",
        "min_clusters",
        "alpha",
        "locked",
        "passes",
    )
    if not isinstance(contract, dict) or (require_all and any(k not in contract for k in required)):
        raise ValueError(f"CONTRACT_INVALID: {label} schema is invalid")
    if "claim_id" in contract and (
        not isinstance(contract["claim_id"], str) or not contract["claim_id"].strip()
    ):
        raise ValueError(f"CONTRACT_INVALID: {label} invalid claim_id")
    if "core_e2e_goal" in contract:
        goal = contract["core_e2e_goal"]
        if (
            not isinstance(goal, str)
            or not goal.strip()
            or goal.strip().lower() in {"none", "null"}
            or goal.strip().lower().startswith(("tbd", "todo"))
        ):
            raise ValueError(f"CONTRACT_INVALID: {label} invalid core_e2e_goal")
    if "domain_redlines" in contract:
        if not isinstance(contract["domain_redlines"], list):
            raise ValueError(f"CONTRACT_INVALID: {label} domain_redlines must be a list")
        if validate_redlines:
            for rule in contract["domain_redlines"]:
                try:
                    validate_redline_rule(rule)
                except ValueError as error:
                    raise ValueError(f"CONTRACT_INVALID: {error}") from error
    if "min_clusters" in contract and (
        isinstance(contract["min_clusters"], bool)
        or not isinstance(contract["min_clusters"], int)
        or contract["min_clusters"] < 1
    ):
        raise ValueError(f"CONTRACT_INVALID: {label} invalid min_clusters")
    if "alpha" in contract:
        alpha = contract["alpha"]
        if (
            isinstance(alpha, bool)
            or not isinstance(alpha, (int, float))
            or not math.isfinite(alpha)
            or not 0 < alpha < 1
        ):
            raise ValueError(f"CONTRACT_INVALID: {label} invalid alpha")
    if "locked" in contract and not isinstance(contract["locked"], bool):
        raise ValueError(f"CONTRACT_INVALID: {label} locked must be boolean")
    if "passes" in contract and not isinstance(contract["passes"], bool):
        raise ValueError(f"CONTRACT_INVALID: {label} passes must be boolean")
    if "target_slices" in contract:
        try:
            validate_target_slices(contract["target_slices"])
        except ValueError as error:
            raise ValueError(f"CONTRACT_INVALID: {error}") from error
    if "ablation_policy" in contract:
        _validate_ablation_policy(contract["ablation_policy"])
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
            validate_safe_relative_path(contract["data_manifest"], "data_manifest")
        except ValueError as error:
            raise ValueError(f"CONTRACT_INVALID: {error}") from error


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
    if isinstance(manifest, dict) and "contract_sha256" in manifest:
        csha = manifest["contract_sha256"]
        if not isinstance(csha, str) or not _HEX64_RE.fullmatch(csha.strip()):
            raise ValueError("CONTRACT_TAMPERED: manifest contract_sha256 is null or invalid")
    if is_link_or_reparse(repo_path / ".git"):
        raise ValueError("CONTRACT_TAMPERED: .git symlink is disallowed")
    is_archived_snapshot = isinstance(manifest, dict) and not (repo_path / ".git").exists()
    effective_trunk = None
    if trunk_repo is not None:
        if isinstance(manifest, dict):
            gsha_check = manifest.get("git_sha")
            if not isinstance(gsha_check, str) or not _HEX40_RE.fullmatch(gsha_check.strip()):
                raise ValueError("CONTRACT_TAMPERED: manifest git_sha is missing or invalid")
        trunk_path = Path(trunk_repo)
        if trunk_path.exists():
            if not trunk_path.is_dir():
                raise ValueError("CONTRACT_TAMPERED: recorded trunk repository is not a git repo")
            assert_git_no_replace_or_grafts(trunk_path)
            inside = _git_clean(trunk_path, "rev-parse", "--is-inside-work-tree", text=True)
            if inside.returncode != 0 or inside.stdout.strip() != "true":
                raise ValueError("CONTRACT_TAMPERED: recorded trunk repository is not a git repo")
            effective_trunk = trunk_path
        else:
            v23_mf_keys = (
                "contract_sha256",
                "data_manifest_sha256",
                "data_root",
                "split_manifest_present",
                "split_manifest_sha256",
            )
            v23_c_keys = ("target_slices", "data_manifest", "ablation_policy")
            legacy_offline_ok = is_archived_snapshot and not any(
                k in manifest for k in v23_mf_keys
            )
            if legacy_offline_ok and (path.is_file() or is_link_or_reparse(path)):
                if is_link_or_reparse(path):
                    raise ValueError("CONTRACT_TAMPERED: contract.json symlink is disallowed")
                try:
                    snap_b, _ = read_bytes_no_symlink(
                        path, stop_at=repo_path, label="contract.json"
                    )
                    snap_c = load_json_no_dups(snap_b.decode("utf-8-sig"), "contract.json")
                except (OSError, UnicodeDecodeError, ValueError):
                    legacy_offline_ok = False
                else:
                    if not isinstance(snap_c, dict) or any(k in snap_c for k in v23_c_keys):
                        legacy_offline_ok = False
            if not legacy_offline_ok:
                raise ValueError("CONTRACT_TAMPERED: recorded trunk repository does not exist")
    if repo_path.is_dir() and not is_archived_snapshot:
        assert_git_no_replace_or_grafts(repo_path)
    anchor_repo = (
        effective_trunk
        if effective_trunk is not None
        else (None if is_archived_snapshot else repo_path)
    )
    commit_contract_bytes = None
    if anchor_repo is not None and anchor_repo.is_dir():
        if effective_trunk is None:
            assert_git_no_replace_or_grafts(anchor_repo)
        if isinstance(manifest, dict) and (effective_trunk is not None or "git_sha" in manifest):
            gsha = manifest.get("git_sha")
            if not isinstance(gsha, str) or not _HEX40_RE.fullmatch(gsha.strip()):
                raise ValueError("CONTRACT_TAMPERED: manifest git_sha is missing or invalid")
            inside = _git_clean(anchor_repo, "rev-parse", "--is-inside-work-tree", text=True)
            is_git_repo = inside.returncode == 0 and inside.stdout.strip() == "true"
            if not is_git_repo:
                if effective_trunk is not None:
                    raise ValueError(
                        "CONTRACT_TAMPERED: recorded trunk repository is not a git repo"
                    )
            else:
                has_sha = _git_clean(
                    anchor_repo, "cat-file", "-e", f"{gsha.strip()}^{{commit}}"
                )
                if has_sha.returncode != 0:
                    raise ValueError(
                        "CONTRACT_TAMPERED: recorded git_sha not found in trunk repository"
                    )
                has_cc = _git_clean(
                    anchor_repo, "cat-file", "-e", f"{gsha.strip()}:contract.json"
                )
                if has_cc.returncode == 0:
                    cc_res = _git_clean(anchor_repo, "show", f"{gsha.strip()}:contract.json")
                    if cc_res.returncode != 0:
                        raise ValueError(
                            "CONTRACT_TAMPERED: failed reading contract.json from git_sha"
                        )
                    commit_contract_bytes = cc_res.stdout

    source = None
    if repo_path.is_dir():
        head_contract = (
            _git_clean(repo_path, "show", "HEAD:contract.json")
            if not is_archived_snapshot
            else None
        )
        if head_contract is not None and head_contract.returncode == 0:
            if is_link_or_reparse(path) or not path.is_file():
                raise ValueError(
                    "CONTRACT_TAMPERED: working-tree contract.json missing or symlink"
                )
            try:
                disk_bytes, _ = read_bytes_no_symlink(
                    path, stop_at=repo_path, label="contract.json"
                )
            except (OSError, ValueError) as error:
                raise ValueError(f"CONTRACT_TAMPERED: {error}") from error
            if disk_bytes != head_contract.stdout:
                raise ValueError(
                    "CONTRACT_TAMPERED: working-tree contract.json differs from HEAD:contract.json"
                )
            source = head_contract.stdout
        elif is_link_or_reparse(path):
            raise ValueError("CONTRACT_TAMPERED: contract.json symlink is disallowed")
        elif path.is_file():
            try:
                source, _ = read_bytes_no_symlink(path, stop_at=repo_path, label="contract.json")
            except (OSError, ValueError) as error:
                raise ValueError(f"CONTRACT_TAMPERED: {error}") from error
    elif is_link_or_reparse(path):
        raise ValueError("CONTRACT_TAMPERED: contract.json symlink is disallowed")
    elif path.is_file():
        source = path.read_bytes()

    if source is None:
        contract = None
    else:
        try:
            contract = load_json_no_dups(source.decode("utf-8-sig"), "contract.json")
        except (UnicodeDecodeError, ValueError) as error:
            raise ValueError(f"CONTRACT_INVALID: {error}") from error

    default_ref = ""
    if anchor_repo is not None and anchor_repo.is_dir():
        default_ref = _git_clean(
            anchor_repo, "symbolic-ref", "-q", "refs/remotes/origin/HEAD", text=True
        ).stdout.strip()
    candidates = ["refs/heads/main", "refs/heads/master"]
    if default_ref.startswith("refs/remotes/origin/"):
        candidate_ref = "refs/heads/" + default_ref.removeprefix("refs/remotes/origin/")
        if candidate_ref not in candidates:
            candidates.append(candidate_ref)
    trunk_contract = None
    trunk_ref = None
    for ref in candidates if (anchor_repo is not None and anchor_repo.is_dir()) else ():
        exists = _git_clean(anchor_repo, "cat-file", "-e", f"{ref}:contract.json")
        if exists.returncode != 0:
            continue
        result = _git_clean(anchor_repo, "show", f"{ref}:contract.json")
        if result.returncode != 0:
            raise ValueError(f"CONTRACT_INVALID: failed reading {ref}:contract.json")
        try:
            candidate = load_json_no_dups(
                result.stdout.decode("utf-8-sig"), f"{ref}:contract.json"
            )
        except (UnicodeDecodeError, ValueError) as error:
            raise ValueError(f"CONTRACT_INVALID: malformed {ref}:contract.json: {error}") from error
        if not isinstance(candidate, dict):
            raise ValueError(  # noqa: TRY004
                f"CONTRACT_INVALID: {ref}:contract.json must be a JSON object"
            )
        _validate_contract_fields(
            candidate, label=f"{ref}:contract.json", require_all=False, validate_redlines=False
        )
        if candidate.get("locked") is True or (
            candidate.get("locked") is not False and any(k in candidate for k in PROTECTED_KEYS)
        ):
            trunk_contract = candidate
            trunk_ref = ref
            break
    if commit_contract_bytes is not None and (source is None or source != commit_contract_bytes):
        raise ValueError(
            "CONTRACT_TAMPERED: snapshot contract.json missing or differs from recorded git_sha"
        )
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
        and (
            source is None
            or hashlib.sha256(source).hexdigest() != manifest["contract_sha256"].strip().lower()
        )
    ):
        raise ValueError(
            "CONTRACT_TAMPERED: snapshot contract.json missing or hash differs from manifest"
        )
    if source is None:
        return None
    if trunk_contract is not None:
        _validate_contract_fields(
            trunk_contract, label=f"{trunk_ref}:contract.json", require_all=False
        )
    _validate_contract_fields(contract, label="contract.json", require_all=True)
    if require_locked and contract.get("locked") is not True:
        raise ValueError(
            "CONTRACT_UNLOCKED: contract.json must be locked (locked=true) for "
            "confirmatory launch or verdict keep"
        )
    goal = contract["core_e2e_goal"]
    alpha = contract["alpha"]

    verified_dm_norm = None
    if "data_manifest" in contract:
        dm_norm = validate_safe_relative_path(contract["data_manifest"], "data_manifest")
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
            try:
                assert_no_link_ancestors(manifest_file, label=dm_norm)
            except ValueError as error:
                raise ValueError(f"CONTRACT_TAMPERED: {error}") from error
            if not manifest_file.exists():
                raise ValueError(f"CONTRACT_INVALID: data_manifest file missing at {dm_norm}")
            try:
                dm_bytes, _ = read_bytes_no_symlink(
                    manifest_file, stop_at=repo_path, label=dm_norm
                )
            except (OSError, ValueError) as error:
                raise ValueError(f"CONTRACT_TAMPERED: {error}") from error
            if trunk_ref is not None and anchor_repo.is_dir():
                trunk_dm = _git_clean(anchor_repo, "show", f"{trunk_ref}:{dm_norm}")
                if trunk_dm.returncode != 0:
                    raise ValueError(
                        f"CONTRACT_TAMPERED: data_manifest '{dm_norm}' missing on locked trunk"
                    )
                if dm_bytes != trunk_dm.stdout:
                    raise ValueError(
                        f"CONTRACT_TAMPERED: data_manifest '{dm_norm}' differs from locked trunk"
                    )
                verified_dm_norm = dm_norm
            if isinstance(manifest, dict) and "data_manifest_sha256" in manifest:
                rec_dm_sha = manifest["data_manifest_sha256"]
                if (
                    not isinstance(rec_dm_sha, str)
                    or hashlib.sha256(dm_bytes).hexdigest() != rec_dm_sha.strip().lower()
                ):
                    raise ValueError(
                        f"CONTRACT_TAMPERED: data_manifest '{dm_norm}' sha256 differs from manifest"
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
                verify_data_manifest_bytes(dm_bytes, Path(dm_norm).name, chosen_root)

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
            ls_trunk = _git_clean(anchor_repo, "ls-tree", "-r", "-z", trunk_ref, "--", fp_norm)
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
            if is_link_or_reparse(target):
                raise ValueError(
                    f"CONTRACT_TAMPERED: frozen_path '{fp_norm}' symlink is disallowed"
                )
            actual_files = set()
            if target.is_file():
                actual_files.add(target.relative_to(repo_path).as_posix())
            elif target.is_dir():
                for child in target.rglob("*"):
                    if is_link_or_reparse(child):
                        raise ValueError(
                            f"CONTRACT_TAMPERED: symlink inside frozen_path '{fp_norm}': {child}"
                        )
                    if child.is_file():
                        actual_files.add(child.relative_to(repo_path).as_posix())
            if actual_files != set(expected_files):
                raise ValueError(
                    f"CONTRACT_TAMPERED: frozen_path '{fp_norm}' file set differs from locked trunk"
                )
            for rel_f, blob_sha in expected_files.items():
                if rel_f == verified_dm_norm:
                    continue
                blob = _git_clean(anchor_repo, "cat-file", "blob", blob_sha)
                if blob.returncode != 0:
                    raise ValueError(
                        f"CONTRACT_TAMPERED: failed reading trunk blob for '{rel_f}'"
                    )
                try:
                    file_bytes, _ = read_bytes_no_symlink(
                        repo_path / rel_f, stop_at=repo_path, label=rel_f
                    )
                except (OSError, ValueError) as error:
                    raise ValueError(f"CONTRACT_TAMPERED: {error}") from error
                if file_bytes != blob.stdout:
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
