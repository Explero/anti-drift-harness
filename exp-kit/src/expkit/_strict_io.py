"""Shared strict JSON, JSONL, path containment, and split_manifest validation helpers."""

import datetime
import errno
import hashlib
import json
import math
import os
import re
import stat
import subprocess
import tomllib
import unicodedata
from pathlib import Path

from .v1_guards import GuardError, check_id_sets

FINAL_SPLITS = frozenset({"test", "final_test", "holdout", "holdout_test", "test_set", "eval_test"})
_TEST_MANIFEST_KEYS = frozenset({*FINAL_SPLITS, *(f"{name}_ids" for name in FINAL_SPLITS)})
_DEV_MANIFEST_KEYS = frozenset({"dev-diag", "dev_diag", "dev-diag_ids", "dev_diag_ids"})
_VAL_MANIFEST_KEYS = frozenset({"val", "val_ids"})
_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_FORBIDDEN_NAME_CHARS = frozenset('/\\:*?"<>|')
_WIN_RESERVED_RE = re.compile(
    r"^(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9\u00b2\u00b3\u00b9])$",
    re.IGNORECASE,
)


def is_link_or_reparse(path: Path) -> bool:
    if path.is_symlink():
        return True
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None and isjunction(path):
        return True
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return bool(getattr(st, "st_file_attributes", 0) & 0x400)


def validate_single_name(value: object, label: str = "name") -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"invalid {label}: must be a single non-empty directory name")
    if value in {".", ".."} or value.startswith("-"):
        raise ValueError(f"invalid {label}: {value!r}")
    if any(
        unicodedata.category(ch) == "Cc" or ch in _FORBIDDEN_NAME_CHARS for ch in value
    ):
        raise ValueError(f"invalid {label}: {value!r}")
    stem = value.split(".", 1)[0].rstrip(" ")
    if value.endswith(".") or _WIN_RESERVED_RE.fullmatch(stem):
        raise ValueError(f"invalid {label}: {value!r}")
    return value


def assert_no_link_components(path: Path, stop_at: Path | None = None, label: str = "path") -> None:
    cur = path
    stop_res = stop_at.resolve() if stop_at is not None else None
    while True:
        if is_link_or_reparse(cur):
            raise ValueError(f"symlink/reparse point disallowed in {label}: {cur}")
        if stop_res is not None:
            try:
                if cur.resolve() == stop_res:
                    break
            except OSError:
                pass
        parent = cur.parent
        if parent == cur:
            break
        cur = parent


def assert_no_link_ancestors(path: Path, label: str = "path") -> None:
    import sys

    cur = path
    while True:
        if sys.platform == "darwin" and str(cur) in {"/var", "/tmp", "/etc"}:
            break
        if is_link_or_reparse(cur):
            raise ValueError(f"symlink/reparse point disallowed in {label}: {cur}")
        parent = cur.parent
        if parent == cur:
            break
        cur = parent


def read_bytes_no_symlink(
    path: Path,
    *,
    stop_at: Path | None = None,
    label: str = "file",
    require_single_link: bool = False,
) -> tuple[bytes, tuple[int, int]]:
    assert_no_link_components(path, stop_at=stop_at, label=label)
    if os.name != "nt" and hasattr(os, "O_NOFOLLOW"):
        flags = (
            os.O_RDONLY
            | os.O_NOFOLLOW
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )
        fd = None
        try:
            fd = os.open(str(path), flags)
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"{label} is not a regular file: {path}")
            if require_single_link and getattr(st, "st_nlink", 1) > 1:
                raise ValueError(f"hardlink disallowed for {label}: st_nlink={st.st_nlink}")
            with os.fdopen(fd, "rb") as fh:
                fd = None
                data = fh.read()
            return data, (int(st.st_dev), int(st.st_ino))
        except OSError as error:
            if error.errno in {errno.ELOOP, errno.ENOTDIR}:
                raise ValueError(f"symlink/unsafe {label}: {path}") from error
            raise
        finally:
            if fd is not None:
                os.close(fd)
    st_lstat = os.lstat(path)
    if not stat.S_ISREG(st_lstat.st_mode):
        raise ValueError(f"{label} is not a regular file: {path}")
    fd = None
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_BINARY", 0))
        st_fd = os.fstat(fd)
        if not stat.S_ISREG(st_fd.st_mode) or (st_fd.st_dev, st_fd.st_ino) != (
            st_lstat.st_dev,
            st_lstat.st_ino,
        ) or is_link_or_reparse(path):
            raise ValueError(f"{label} changed during open: {path}")
        if require_single_link and getattr(st_fd, "st_nlink", 1) > 1:
            raise ValueError(f"hardlink disallowed for {label}: st_nlink={st_fd.st_nlink}")
        with os.fdopen(fd, "rb") as fh:
            fd = None
            data = fh.read()
        return data, (int(st_fd.st_dev), int(st_fd.st_ino))
    finally:
        if fd is not None:
            os.close(fd)


def resolve_run_dir(
    runs_base: Path, project: str, run_id: str, *, error_cls=ValueError, error_code=None
) -> tuple[Path, Path]:
    def _raise(msg: str):
        if error_code is not None:
            raise error_cls(error_code, msg)
        raise error_cls(msg)

    try:
        proj = validate_single_name(project, "project")
        rid = validate_single_name(run_id, "run_id")
    except ValueError as error:
        _raise(str(error))
    base = Path(runs_base)
    proj_dir = base / proj
    run_dir = proj_dir / rid
    if is_link_or_reparse(proj_dir) or is_link_or_reparse(run_dir):
        _raise(f"symlink/reparse point disallowed in run path: {proj}/{rid}")
    if not run_dir.is_dir():
        _raise(f"unknown run_id: {rid}")
    if (
        proj_dir.resolve().parent != base.resolve()
        or run_dir.resolve().parent != proj_dir.resolve()
    ):
        _raise(f"run path escapes project runs root: {proj}/{rid}")
    return proj_dir, run_dir


def resolve_diag_run_dir(runs_base: Path, project: str, run_id: str) -> tuple[Path, Path]:
    return resolve_run_dir(
        runs_base, project, run_id, error_cls=GuardError, error_code="MALFORMED_PREDS"
    )


def assert_git_no_replace_or_grafts(repo: Path, *, error_prefix: str = "CONTRACT_TAMPERED") -> None:
    env = {**os.environ, "GIT_NO_REPLACE_OBJECTS": "1"}
    inside = subprocess.run(
        ["git", "--no-replace-objects", "rev-parse", "--is-inside-work-tree"],
        cwd=repo,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        return
    rep = subprocess.run(
        ["git", "--no-replace-objects", "for-each-ref", "refs/replace/"],
        cwd=repo,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if rep.returncode != 0:
        raise ValueError(f"{error_prefix}: failed checking refs/replace/: {rep.stderr.strip()}")
    if rep.stdout.strip():
        raise ValueError(f"{error_prefix}: git replace refs detected in repo")
    custom_rep = os.environ.get("GIT_REPLACE_REF_BASE", "").strip()
    if custom_rep:
        crep = subprocess.run(
            ["git", "--no-replace-objects", "for-each-ref", custom_rep],
            cwd=repo,
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        if crep.returncode != 0 or crep.stdout.strip():
            raise ValueError(f"{error_prefix}: custom GIT_REPLACE_REF_BASE refs detected")
    graft_paths: list[Path] = []
    gr = subprocess.run(
        ["git", "--no-replace-objects", "rev-parse", "--git-path", "info/grafts"],
        cwd=repo,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if gr.returncode == 0 and gr.stdout.strip():
        gp = Path(gr.stdout.strip())
        graft_paths.append(gp if gp.is_absolute() else (repo / gp))
    env_graft = os.environ.get("GIT_GRAFT_FILE", "").strip()
    if env_graft:
        graft_paths.append(Path(env_graft))
    for gp in graft_paths:
        if gp.is_file() and any(
            ln.strip() and not ln.strip().startswith("#")
            for ln in gp.read_text(encoding="utf-8", errors="replace").splitlines()
        ):
            raise ValueError(f"{error_prefix}: git grafts file detected at {gp}")


def load_json_no_dups(raw_text: str, label: str = "JSON"):
    def _no_dup_pairs(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ValueError(f"duplicate JSON key {key!r} in {label}")
            out[key] = value
        return out

    def _reject_constant(token: str):
        raise ValueError(f"non-finite JSON constant {token!r} in {label}")

    def _parse_finite_float(raw: str) -> float:
        val = float(raw)
        if not math.isfinite(val):
            raise ValueError(f"non-finite JSON float {raw!r} in {label}")
        return val

    return json.loads(
        raw_text.lstrip("\ufeff"),
        object_pairs_hook=_no_dup_pairs,
        parse_constant=_reject_constant,
        parse_float=_parse_finite_float,
    )


def read_strict_json_file(
    path: Path,
    label: str | None = None,
    *,
    stop_at: Path | None = None,
    require_single_link: bool = False,
) -> tuple[object, tuple[int, int], bytes]:
    lbl = label or str(path)
    raw_bytes, ident = read_bytes_no_symlink(
        path, stop_at=stop_at, label=lbl, require_single_link=require_single_link
    )
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError(f"invalid UTF-8 in {lbl}: {error}") from error
    return load_json_no_dups(text, lbl), ident, raw_bytes


def read_jsonl_no_dups(
    path: Path, *, stop_at: Path | None = None, require_single_link: bool = False
) -> list[dict]:
    rows = []
    raw_bytes, _ = read_bytes_no_symlink(
        path, stop_at=stop_at, label=path.name, require_single_link=require_single_link
    )
    text = raw_bytes.decode("utf-8-sig")
    for line_no, line in enumerate(text.splitlines(), start=1):
        if line.strip():
            rows.append(load_json_no_dups(line, f"{path.name}:{line_no}"))
    return rows


def _norm_id_list(raw: object, key_name: str) -> set[str]:
    if not isinstance(raw, list):
        raise GuardError("MALFORMED_PREDS", f"split_manifest entry {key_name!r} must be a list")
    out: set[str] = set()
    for item in raw:
        norm = str(item).strip()
        if not norm:
            raise GuardError("EMPTY_SPLIT_SET", f"blank sample ID in split_manifest[{key_name!r}]")
        out.add(norm)
    return out


def _parse_single_manifest(
    obj: object,
) -> tuple[set[str] | None, set[str] | None, set[str]]:
    if not isinstance(obj, dict):
        raise GuardError("MALFORMED_PREDS", "split_manifest.json must be a JSON object")
    containers: list[dict] = [obj]
    nested = obj.get("splits")
    if nested is not None:
        if not isinstance(nested, dict):
            raise GuardError("MALFORMED_PREDS", "split_manifest['splits'] must be a JSON object")
        containers.append(nested)

    dev_sets: list[set[str]] = []
    val_sets: list[set[str]] = []
    test_ids: set[str] = set()
    for mapping in containers:
        for raw_key, raw_val in mapping.items():
            if raw_key == "splits":
                continue
            key_norm = str(raw_key).strip().casefold()
            if (
                key_norm in _TEST_MANIFEST_KEYS
                or ("test" in key_norm and key_norm not in _DEV_MANIFEST_KEYS)
                or "holdout" in key_norm
            ):
                test_ids |= _norm_id_list(raw_val, str(raw_key))
            elif key_norm in _DEV_MANIFEST_KEYS:
                dev_sets.append(_norm_id_list(raw_val, str(raw_key)))
            elif key_norm in _VAL_MANIFEST_KEYS:
                val_sets.append(_norm_id_list(raw_val, str(raw_key)))

    if len(dev_sets) > 1 and any(s != dev_sets[0] for s in dev_sets[1:]):
        raise GuardError("MALFORMED_PREDS", "ambiguous dev-diag entries in split_manifest.json")
    if len(val_sets) > 1 and any(s != val_sets[0] for s in val_sets[1:]):
        raise GuardError("MALFORMED_PREDS", "ambiguous val entries in split_manifest.json")
    return (dev_sets[0] if dev_sets else None), (val_sets[0] if val_sets else None), test_ids


def load_run_split_manifest(
    run_dir: Path,
    manifest: dict | None = None,
    *,
    project_split_hash: object = None,
    require_local_split_if_hashed: bool = True,
) -> tuple[set[str] | None, set[str] | None, set[str]]:
    rel = "prepare_and_eval/split_manifest.json"
    probe_paths = (run_dir / "code" / rel, run_dir / rel)
    for anc in (
        run_dir / "code",
        run_dir / "code" / "prepare_and_eval",
        run_dir / "prepare_and_eval",
    ):
        if is_link_or_reparse(anc):
            raise GuardError(
                "FINAL_TEST_FORBIDDEN", f"symlink/reparse directory in split_manifest path: {anc}"
            )
    candidates: list[Path] = []
    for path in probe_paths:
        if path.is_symlink() or is_link_or_reparse(path):
            raise GuardError(
                "FINAL_TEST_FORBIDDEN", f"split_manifest symlink/reparse disallowed: {path}"
            )
        if path.exists():
            if not path.is_file():
                raise GuardError(
                    "FINAL_TEST_FORBIDDEN", f"split_manifest is not a regular file: {path}"
                )
            candidates.append(path)

    expected_sha: str | None = None
    must_exist = False
    proj_sha: str | None = None
    if isinstance(project_split_hash, str) and _HEX64_RE.fullmatch(project_split_hash.strip()):
        proj_sha = project_split_hash.strip().lower()
        expected_sha = proj_sha
        if require_local_split_if_hashed:
            must_exist = True

    if isinstance(manifest, dict):
        has_present = "split_manifest_present" in manifest
        sm_present = manifest.get("split_manifest_present")
        if has_present and not isinstance(sm_present, bool):
            raise GuardError("FINAL_TEST_FORBIDDEN", "split_manifest_present must be boolean")
        has_sha_key = "split_manifest_sha256" in manifest
        sm_sha = manifest.get("split_manifest_sha256")
        has_hash_key = "split_manifest_hash" in manifest
        sm_hash = manifest.get("split_manifest_hash")
        if sm_present is True:
            if (
                not has_sha_key
                or not isinstance(sm_sha, str)
                or not _HEX64_RE.fullmatch(sm_sha.strip())
            ):
                raise GuardError(
                    "FINAL_TEST_FORBIDDEN",
                    "split_manifest_present=true requires explicit 64-hex split_manifest_sha256",
                )
            must_exist = True
        if has_sha_key:
            if sm_sha is None:
                if sm_present is not False or proj_sha is not None:
                    raise GuardError(
                        "FINAL_TEST_FORBIDDEN",
                        "split_manifest_sha256 cannot be null unless split_manifest_present=false",
                    )
            else:
                if not isinstance(sm_sha, str) or not _HEX64_RE.fullmatch(sm_sha.strip()):
                    raise GuardError(
                        "FINAL_TEST_FORBIDDEN", "invalid split_manifest_sha256 in manifest"
                    )
                norm_sm_sha = sm_sha.strip().lower()
                if expected_sha is not None and norm_sm_sha != expected_sha:
                    raise GuardError(
                        "FINAL_TEST_FORBIDDEN",
                        "split_manifest_sha256 disagrees with project split_manifest_hash",
                    )
                expected_sha = norm_sm_sha
                must_exist = True
        if has_hash_key:
            if sm_hash is None or (isinstance(sm_hash, str) and not sm_hash.strip()):
                if proj_sha is not None or expected_sha is not None:
                    raise GuardError(
                        "FINAL_TEST_FORBIDDEN",
                        "run manifest cannot clear recorded split_manifest_hash with empty/null",
                    )
            elif isinstance(sm_hash, str) and _HEX64_RE.fullmatch(sm_hash.strip()):
                norm_sm_hash = sm_hash.strip().lower()
                if expected_sha is not None and norm_sm_hash != expected_sha:
                    raise GuardError(
                        "FINAL_TEST_FORBIDDEN",
                        "run split_manifest_hash disagrees with recorded split_manifest digest",
                    )
                expected_sha = norm_sm_hash
                if require_local_split_if_hashed:
                    must_exist = True
            elif proj_sha is not None:
                raise GuardError(
                    "FINAL_TEST_FORBIDDEN",
                    "run split_manifest_hash disagrees with project 64-hex split_manifest_hash",
                )

    if not candidates:
        if must_exist:
            raise GuardError(
                "FINAL_TEST_FORBIDDEN",
                "recorded split_manifest is missing from run directory",
            )
        return None, None, set()

    parsed = []
    for path in candidates:
        try:
            raw_bytes, _ = read_bytes_no_symlink(
                path, stop_at=run_dir, label=str(path), require_single_link=True
            )
            if expected_sha is not None:
                actual_sha = hashlib.sha256(raw_bytes).hexdigest()
                if actual_sha != expected_sha:
                    raise GuardError(
                        "FINAL_TEST_FORBIDDEN",
                        f"split_manifest hash mismatch for {path.name}: "
                        f"expected {expected_sha[:12]}, got {actual_sha[:12]}",
                    )
            obj = load_json_no_dups(raw_bytes.decode("utf-8-sig"), str(path))
        except GuardError:
            raise
        except (OSError, UnicodeError, ValueError) as error:
            raise GuardError("MALFORMED_PREDS", f"invalid split_manifest: {error}") from error
        parsed.append(_parse_single_manifest(obj))

    all_dev = [d for d, _, _ in parsed if d is not None]
    all_val = [v for _, v, _ in parsed if v is not None]
    test_ids: set[str] = set().union(*(t for _, _, t in parsed))

    if len(all_dev) > 1 and any(d != all_dev[0] for d in all_dev[1:]):
        raise GuardError("MALFORMED_PREDS", "conflicting dev-diag split manifests in run_dir")
    if len(all_val) > 1 and any(v != all_val[0] for v in all_val[1:]):
        raise GuardError("MALFORMED_PREDS", "conflicting val split manifests in run_dir")
    dev_allowed = all_dev[0] if all_dev else None
    val_allowed = all_val[0] if all_val else None

    if dev_allowed and val_allowed:
        check_id_sets(sorted(dev_allowed), sorted(val_allowed), sorted(test_ids))
    elif dev_allowed and test_ids and (dev_allowed & test_ids):
        raise GuardError("TEST_SET_CONTAMINATION", "dev-diag IDs overlap held-out test IDs")
    elif val_allowed and test_ids and (val_allowed & test_ids):
        raise GuardError("TEST_SET_CONTAMINATION", "val IDs overlap held-out test IDs")
    return dev_allowed, val_allowed, test_ids


def load_validated_diag_run(
    runs_base: Path,
    project: str,
    run_id: str,
    cfg: dict | None = None,
    *,
    require_local_split_if_hashed: bool = True,
):
    _, run_dir = resolve_diag_run_dir(runs_base, project, run_id)
    manifest_path = run_dir / "manifest.json"
    if manifest_path.exists() or manifest_path.is_symlink():
        try:
            manifest, _, _ = read_strict_json_file(
                manifest_path, str(manifest_path), stop_at=run_dir, require_single_link=True
            )
        except (OSError, ValueError) as error:
            raise GuardError(
                "MALFORMED_PREDS", f"invalid manifest.json for {run_id}: {error}"
            ) from error
        if not isinstance(manifest, dict):
            raise GuardError("MALFORMED_PREDS", f"manifest.json for {run_id} must be an object")
    else:
        manifest = {}
    if "run_id" in manifest and manifest["run_id"] != run_id:
        raise GuardError("MALFORMED_PREDS", f"manifest run_id mismatch for {run_id!r}")
    if "project" in manifest and manifest["project"] != project:
        raise GuardError("MALFORMED_PREDS", f"manifest project mismatch for {run_id!r}")
    proj_hash = cfg.get("split_manifest_hash") if isinstance(cfg, dict) else None
    dev_allowed, val_allowed, test_ids = load_run_split_manifest(
        run_dir,
        manifest,
        project_split_hash=proj_hash,
        require_local_split_if_hashed=require_local_split_if_hashed,
    )
    return run_dir, manifest, dev_allowed, val_allowed, test_ids


def _strip_yaml_comment(line: str) -> str:
    in_sq = False
    in_dq = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_dq:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_dq = False
        elif in_sq:
            if ch == "'":
                if i + 1 < n and line[i + 1] == "'":
                    i += 2
                    continue
                in_sq = False
        else:
            if ch == '"':
                in_dq = True
            elif ch == "'":
                in_sq = True
            elif ch == "#" and (i == 0 or line[i - 1].isspace()):
                return line[:i]
        i += 1
    return line


def parse_yaml_strict(text: str):
    import yaml

    class _StrictYamlLoader(yaml.SafeLoader):
        def __init__(self, stream):
            super().__init__(stream)
            self._flattened_map_nodes: set[int] = set()

        def flatten_mapping(self, node):
            _validate_mapping_node(self, node, deep=True)
            super().flatten_mapping(node)
            self._flattened_map_nodes.add(id(node))
            merged_types: dict[object, type] = {}
            for key_node, _ in node.value:
                key = self.construct_object(key_node, deep=True)
                try:
                    hash((type(key), key))
                except TypeError as exc:
                    raise ValueError(f"unhashable YAML mapping key: {key!r}") from exc
                prev_type = merged_types.get(key)
                if prev_type is not None and prev_type is not type(key):
                    raise ValueError(f"colliding YAML key types across merge: {key!r}")
                merged_types[key] = type(key)

    def _validate_mapping_node(loader, node, deep=False, *, visited=None):
        if not isinstance(node, yaml.MappingNode):
            raise yaml.constructor.ConstructorError(
                None, None, f"expected a mapping node, but found {node.id}", node.start_mark
            )
        node_id = id(node)
        if node_id in loader._flattened_map_nodes:
            return
        if visited is None:
            visited = set()
        if node_id in visited:
            return
        visited.add(node_id)
        seen_keys: set[object] = set()
        seen_typed: set[tuple[type, object]] = set()
        merge_seen = False
        for key_node, val_node in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                if merge_seen:
                    raise ValueError("duplicate YAML merge key '<<'")
                merge_seen = True
                if isinstance(val_node, yaml.MappingNode):
                    _validate_mapping_node(loader, val_node, deep=deep, visited=visited)
                elif isinstance(val_node, yaml.SequenceNode):
                    for item_node in val_node.value:
                        if isinstance(item_node, yaml.MappingNode):
                            _validate_mapping_node(loader, item_node, deep=deep, visited=visited)
                continue
            key = loader.construct_object(key_node, deep=deep)
            try:
                key_tag = (type(key), key)
                hash(key_tag)
            except TypeError as exc:
                raise ValueError(f"unhashable YAML mapping key: {key!r}") from exc
            if key in seen_keys or key_tag in seen_typed:
                raise ValueError(f"duplicate YAML key: {key!r}")
            seen_keys.add(key)
            seen_typed.add(key_tag)

    def _construct_strict_mapping(loader, node, deep=False):
        loader.flatten_mapping(node)
        return loader.construct_mapping(node, deep=deep)

    def _construct_strict_set(loader, node):
        mapping = _construct_strict_mapping(loader, node, deep=True)
        return set(mapping.keys())

    _StrictYamlLoader.add_constructor(
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_strict_mapping
    )
    _StrictYamlLoader.add_constructor("tag:yaml.org,2002:set", _construct_strict_set)
    try:
        return yaml.load(text.lstrip("\ufeff"), Loader=_StrictYamlLoader)
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid YAML: {exc}") from exc


def strip_benign_cfg(obj, ignored_keys: frozenset[str], *, depth: int = 0):
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if (
                depth in (0, 1)
                and isinstance(k, str)
                and k in ignored_keys
                and not isinstance(v, (dict, list, set, tuple))
            ):
                continue
            child_depth = (
                1
                if (
                    depth == 0
                    and isinstance(k, str)
                    and k in ("train", "runtime")
                    and isinstance(v, dict)
                )
                else 2
            )
            out[k] = strip_benign_cfg(v, ignored_keys, depth=child_depth)
        return out
    if isinstance(obj, list):
        return [strip_benign_cfg(x, ignored_keys, depth=2) for x in obj]
    if isinstance(obj, set):
        return {strip_benign_cfg(x, ignored_keys, depth=2) for x in obj}
    if isinstance(obj, tuple):
        return tuple(strip_benign_cfg(x, ignored_keys, depth=2) for x in obj)
    return obj


def _strip_legacy_v2_cfg(obj, ignored_keys: frozenset[str], *, depth: int = 0):
    """Exact v2.1/v2.2 novelty-gate cleaner (depth 0 root and depth 1 train/runtime)."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if depth in (0, 1) and isinstance(k, str) and k in ignored_keys:
                continue
            child_depth = (
                1
                if (
                    depth == 0
                    and isinstance(k, str)
                    and k in ("train", "runtime")
                    and isinstance(v, dict)
                )
                else 2
            )
            out[k] = _strip_legacy_v2_cfg(v, ignored_keys, depth=child_depth)
        return out
    if isinstance(obj, list):
        return [_strip_legacy_v2_cfg(x, ignored_keys, depth=2) for x in obj]
    return obj


def _canon_cfg_val(obj):
    if obj is None:
        return ["null"]
    if isinstance(obj, bool):
        return ["bool", obj]
    if isinstance(obj, int):
        return ["int", obj]
    if isinstance(obj, float):
        return ["float", "nan" if math.isnan(obj) else repr(obj)]
    if isinstance(obj, str):
        return ["str", obj]
    if isinstance(obj, bytes):
        return ["bytes", obj.hex()]
    if isinstance(obj, (datetime.datetime, datetime.date, datetime.time)):
        return ["dt", type(obj).__name__, obj.isoformat()]
    if isinstance(obj, list):
        return ["list", [_canon_cfg_val(x) for x in obj]]
    if isinstance(obj, tuple):
        return ["tuple", [_canon_cfg_val(x) for x in obj]]
    if isinstance(obj, set):
        items = sorted(
            (_canon_cfg_val(x) for x in obj),
            key=lambda v: json.dumps(v, separators=(",", ":")),
        )
        return ["set", items]
    if isinstance(obj, dict):
        pairs = [(_canon_cfg_val(k), _canon_cfg_val(v)) for k, v in obj.items()]
        pairs.sort(key=lambda kv: json.dumps(kv[0], separators=(",", ":")))
        return ["dict", pairs]
    return ["repr", type(obj).__name__, repr(obj)]


def canonicalize_cfg_bytes(obj, ignored_keys: frozenset[str]) -> bytes:
    cleaned = strip_benign_cfg(obj, ignored_keys, depth=0)
    return json.dumps(_canon_cfg_val(cleaned), separators=(",", ":")).encode("utf-8")


def _normalize_yaml_text_fallback(text: str, ignored_keys: frozenset[str]) -> bytes:
    lines = text.splitlines(keepends=True)
    stack: list[tuple[int, str]] = []
    flow_depth = 0
    out: list[str] = []
    for idx, raw_ln in enumerate(lines):
        ln = raw_ln.rstrip("\r\n")
        stripped = ln.strip()
        if not stripped or stripped.startswith("#"):
            out.append(raw_ln)
            continue
        lead = ln[: len(ln) - len(ln.lstrip(" \t"))]
        indent = len(lead)
        if "\t" not in lead:
            while stack and stack[-1][0] >= indent:
                stack.pop()
        km = re.match(r"^([ ]*)(\w+)\s*:(.*)$", ln) if "\t" not in lead else None
        raw_val = km.group(3) if km else ""
        val = _strip_yaml_comment(raw_val).strip() if km else ""
        has_child = False
        for nxt_raw in lines[idx + 1 :]:
            nxt = nxt_raw.rstrip("\r\n")
            nxt_s = nxt.strip()
            if not nxt_s or nxt_s.startswith("#"):
                continue
            nxt_lead = nxt[: len(nxt) - len(nxt.lstrip(" \t"))]
            has_child = ("\t" in nxt_lead) or (len(nxt_lead) > indent)
            break
        parent_path = [name for _, name in stack]
        can_strip_parent = parent_path in ([], ["train"], ["runtime"])
        safe_scalar = (
            bool(val)
            and val[0] not in "{[|>&*!?"
            and not any(ch in val for ch in "{}[]")
            and val.count('"') % 2 == 0
            and val.count("'") % 2 == 0
        )
        if (
            flow_depth == 0
            and "\t" not in lead
            and km is not None
            and km.group(2) in ignored_keys
            and can_strip_parent
            and safe_scalar
            and not has_child
        ):
            continue
        no_comment = _strip_yaml_comment(ln)
        no_quotes = re.sub(r'"(?:\\.|[^"])*"|\'(?:\'\'|[^\'])*\'', "", no_comment)
        flow_delta = (
            no_quotes.count("{")
            + no_quotes.count("[")
            - no_quotes.count("}")
            - no_quotes.count("]")
        )
        flow_depth = max(0, flow_depth + flow_delta)
        if "\t" in lead:
            stack.append((indent, "<tab>"))
        elif km is not None and not val and flow_depth == 0:
            stack.append((indent, km.group(2)))
        else:
            stack.append((indent, "<v>"))
        out.append(raw_ln)
    return "".join(out).encode("utf-8")


def normalize_yaml_text_cfg(text: str, ignored_keys: frozenset[str]) -> bytes:
    """Normalize YAML config via strict PyYAML (falling back safely if unavailable/non-YAML)."""
    try:
        parsed = parse_yaml_strict(text)
    except (ImportError, ValueError):
        return _normalize_yaml_text_fallback(text, ignored_keys)
    return canonicalize_cfg_bytes(parsed, ignored_keys)


def _all_dict_keys_str(obj) -> bool:
    if isinstance(obj, dict):
        return all(isinstance(k, str) and _all_dict_keys_str(v) for k, v in obj.items())
    if isinstance(obj, list):
        return all(_all_dict_keys_str(x) for x in obj)
    return True


def encode_v2_compat_cfg(obj, ignored_keys: frozenset[str]) -> bytes:
    """Encode cleaned config identically to v2.1 JSON canonical form when JSON-representable."""
    cleaned = _strip_legacy_v2_cfg(obj, ignored_keys, depth=0)
    if _all_dict_keys_str(cleaned):
        try:
            return json.dumps(cleaned, sort_keys=True, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError):
            pass
    return json.dumps(_canon_cfg_val(cleaned), separators=(",", ":")).encode("utf-8")


def _normalize_v21_legacy_text(raw: str, ignored_keys: frozenset[str]) -> bytes:
    """Exact v2.1/v2.2 line-based fallback (preserves legacy fingerprints for BOM configs)."""
    sec, out = "", []
    for ln in raw.splitlines():
        m = re.match(r"^(\w+)\s*:\s*$", ln)
        sec = m[1] if m else (sec if ln[:1].isspace() else "")
        km = re.match(r"^(\s*)(\w+)\s*:", ln)
        if not (km and km[2] in ignored_keys and (not km[1] or sec in ("train", "runtime"))):
            out.append(ln)
    return "\n".join(out).encode("utf-8")


def normalize_config_bytes(config_bytes: bytes | str, ignored_keys: frozenset[str]) -> bytes:
    if isinstance(config_bytes, bytes):
        try:
            raw = config_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return config_bytes
    else:
        raw = str(config_bytes)
    try:
        return encode_v2_compat_cfg(json.loads(raw), ignored_keys)
    except (ValueError, TypeError):
        pass
    try:
        return encode_v2_compat_cfg(tomllib.loads(raw), ignored_keys)
    except (ValueError, TypeError):
        pass
    if raw.startswith("\ufeff"):
        return _normalize_v21_legacy_text(raw, ignored_keys)
    try:
        return encode_v2_compat_cfg(parse_yaml_strict(raw), ignored_keys)
    except (ImportError, ValueError):
        return _normalize_yaml_text_fallback(raw, ignored_keys)
