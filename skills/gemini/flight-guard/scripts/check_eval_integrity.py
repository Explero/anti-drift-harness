#!/usr/bin/env python3
"""Flight Guard v2 evaluation integrity and anti-cheat checker (stdlib only)."""

from __future__ import annotations

import argparse
import ast
import datetime as dt
import hashlib
import importlib.util
import os
import random
import re
import statistics
import sys
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
_TH_SPEC = importlib.util.spec_from_file_location("_fg_th_shared", _SCRIPT_DIR / "check_training_health.py")
if _TH_SPEC is None or _TH_SPEC.loader is None:
    raise RuntimeError("cannot load sibling check_training_health.py")
_TH = importlib.util.module_from_spec(_TH_SPEC)
_TH_SPEC.loader.exec_module(_TH)

_load_locked_contract = _TH._load_locked_contract
_load_schemas_v2 = _TH._load_schemas_v2
_load_strict_json = _TH._load_strict_json
_load_strict_json_any = _TH._load_strict_json_any
_load_strict_jsonl = _TH._load_strict_jsonl
_read_regular_bytes = _TH._read_regular_bytes
_is_link_or_reparse = _TH._is_link_or_reparse
_is_finite_num = _TH._is_finite_num
SHA256_HEX_RE = _TH.SHA256_HEX_RE

SHELL_FENCE_TAGS = frozenset({"sh", "bash", "shell", "zsh", "powershell", "pwsh", "ps1"})
FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")
INLINE_CODE_RE = re.compile(r"`[^`]*`")
NONFINITE_NAME_RE = re.compile(r"(?:isnan|isfinite|isinf)", re.IGNORECASE)
SHELL_EXEC_NAMES = frozenset({"system", "popen", "run", "Popen", "check_call", "check_output", "call"})


def _paired_bootstrap_ci(deltas: list[float], *, seed: int, n_boot: int) -> tuple[float, float]:
    n = len(deltas)
    rng = random.Random(seed)
    means: list[float] = []
    for _ in range(n_boot):
        total = 0.0
        for _ in range(n):
            total += deltas[rng.randrange(n)]
        means.append(total / n)
    means.sort()
    lo_idx = (25 * n_boot) // 1000
    hi_idx = -(-975 * n_boot // 1000) - 1
    return means[lo_idx], means[hi_idx]


def _parse_utc_timestamp(raw: object) -> dt.datetime:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("timestamp must be a non-empty ISO-8601 string")
    norm = raw.strip()
    if norm.endswith("Z"):
        norm = norm[:-1] + "+00:00"
    parsed = dt.datetime.fromisoformat(norm)
    if parsed.tzinfo is None:
        raise ValueError(f"timestamp must include UTC/timezone offset: {raw!r}")
    return parsed.astimezone(dt.UTC)


def _run_split_gate(args: argparse.Namespace) -> int:
    if not all((args.train, args.val, args.test, args.split_level, args.contract)):
        print("SCHEMA_ERROR: --train, --val, --test, --split-level, --contract are required", file=sys.stderr)
        return 2
    try:
        schemas = _load_schemas_v2()
        contract = _load_locked_contract(Path(args.contract))
        sg = schemas["split_gate"]
        key_sets = sg["key_sets"]  # type: ignore[index]
        ge_map = sg["partial_order"]["ge_map"]  # type: ignore[index]
        level = str(args.split_level)
        if level not in key_sets:
            raise ValueError(f"unknown split_level '{level}'")
        contract_level = str(contract["split_level"])
        early_weaker = contract_level not in ge_map.get(level, [])
        splits: dict[str, list[dict[str, object]]] = {}
        for name, pstr in (("train", args.train), ("val", args.val), ("test", args.test)):
            obj = _load_strict_json_any(Path(pstr))
            if not isinstance(obj, list) or not obj or not all(isinstance(r, dict) for r in obj):
                raise ValueError(f"{name} split must be a non-empty JSON list of objects")
            splits[name] = obj
        if early_weaker:
            print("SPLIT_LEVEL_WEAKER_THAN_CONTRACT")
            return 1
        req_keys = list(key_sets[level])
        for name, rows in splits.items():
            for idx, row in enumerate(rows):
                for rk in req_keys:
                    if rk not in row:
                        raise ValueError(f"{name}[{idx}] missing required key '{rk}'")
                if "inchikey" in row and "inchikey14" in row:
                    ik = row["inchikey"]
                    ik14 = row["inchikey14"]
                    if not isinstance(ik, str) or not isinstance(ik14, str) or len(ik) < 14 or ik14 != ik[:14]:
                        raise ValueError(f"{name}[{idx}] inchikey14 mismatch vs inchikey[:14]")
        tani_val: float | None = None
        if args.tanimoto_summary_json:
            tani = _load_strict_json(Path(args.tanimoto_summary_json))
            mv = tani.get("max_nn_sim")
            if not _is_finite_num(mv):
                raise ValueError("tanimoto summary max_nn_sim must be a finite number")
            tani_val = float(mv)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"SCHEMA_ERROR: {exc}", file=sys.stderr)
        return 2

    codes: list[str] = []
    warns: list[str] = []
    pairs = (("train", "val"), ("train", "test"), ("val", "test"))
    for rk in req_keys:
        if rk == "timestamp":
            continue
        sets: dict[str, set[str]] = {}
        for name, rows in splits.items():
            vals: set[str] = set()
            for row in rows:
                v = row[rk]
                if rk == "scaffold" and (v is None or v == ""):
                    continue
                if v is None or not isinstance(v, (str, int)) or isinstance(v, bool):
                    print(f"SCHEMA_ERROR: invalid key value for '{rk}' in {name}", file=sys.stderr)
                    return 2
                vals.add(str(v))
            sets[name] = vals
        for a, b in pairs:
            if sets[a] & sets[b]:
                codes.append("SPLIT_LEAKAGE_DETECTED")
                break
        if codes:
            break

    if level == "time" and not codes:
        try:
            tr_ts = [_parse_utc_timestamp(r["timestamp"]) for r in splits["train"]]
            va_ts = [_parse_utc_timestamp(r["timestamp"]) for r in splits["val"]]
            te_ts = [_parse_utc_timestamp(r["timestamp"]) for r in splits["test"]]
        except ValueError as exc:
            print(f"SCHEMA_ERROR: {exc}", file=sys.stderr)
            return 2
        if not (max(tr_ts) < min(va_ts) and max(va_ts) < min(te_ts)):
            codes.append("SPLIT_LEAKAGE_DETECTED")

    if tani_val is not None and tani_val >= float(sg["tanimoto_warn_threshold"]):  # type: ignore[index]
        warns.append("HIGH_TANIMOTO_NN_WARN")

    if codes:
        for c in dict.fromkeys(codes):
            print(c)
        return 1
    if warns:
        for w in warns:
            print(w)
    print("SPLIT_GATE_PASS")
    return 0


def _validate_float_vec(raw: object, expected_len: int, label: str) -> list[float]:
    if not isinstance(raw, list) or len(raw) != expected_len:
        raise ValueError(f"{label} must be a list of length {expected_len}")
    out: list[float] = []
    for item in raw:
        if not _is_finite_num(item):
            raise ValueError(f"{label} contains non-finite or non-numeric value")
        out.append(float(item))
    return out


def _run_claim_gate(args: argparse.Namespace) -> int:
    if not all((args.claim_json, args.contract, args.test_manifest, args.holdout_ledger)):
        print("SCHEMA_ERROR: --claim-json, --contract, --test-manifest, --holdout-ledger required", file=sys.stderr)
        return 2
    try:
        schemas = _load_schemas_v2()
        cspec = schemas["claim_gate_v1"]
        fixed_seed = int(cspec["fixed_seed"])  # type: ignore[index]
        min_n_boot = int(cspec["min_n_boot"])  # type: ignore[index]
        if args.seed is None or re.fullmatch(r"[0-9]+", str(args.seed)) is None or int(args.seed) != fixed_seed:
            raise ValueError(f"--seed must equal {fixed_seed}")
        if args.n_boot is None or re.fullmatch(r"[0-9]+", str(args.n_boot)) is None or int(args.n_boot) < min_n_boot:
            raise ValueError(f"--n-boot must be int >= {min_n_boot}")
        seed = int(args.seed)
        n_boot = int(args.n_boot)

        contract = _load_locked_contract(Path(args.contract))
        manifest_path = Path(args.test_manifest)
        manifest_bytes = _read_regular_bytes(manifest_path)
        manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
        manifest = _load_strict_json(manifest_path)
        claim = _load_strict_json(Path(args.claim_json))
        holdout_rows = _load_strict_jsonl(Path(args.holdout_ledger))

        for req_k in cspec["required_keys"]:  # type: ignore[index]
            if req_k not in claim:
                raise ValueError(f"claim missing required key '{req_k}'")

        ckpt_sha = claim["checkpoint_sha256"]
        if not isinstance(ckpt_sha, str) or SHA256_HEX_RE.fullmatch(ckpt_sha) is None:
            raise ValueError("claim checkpoint_sha256 must be 64-hex")
        metric_name = claim["metric_name"]
        directions = cspec["metric_directions"]  # type: ignore[index]
        if not isinstance(metric_name, str) or metric_name not in directions:
            raise ValueError(f"unknown metric_name '{metric_name}'")
        higher_is_better = directions[metric_name] == "higher_is_better"
        sign = 1.0 if higher_is_better else -1.0

        example_ids = claim["example_ids"]
        if not isinstance(example_ids, list) or not all(isinstance(x, str) and x for x in example_ids):
            raise ValueError("example_ids must be list of non-empty strings")
        if len(set(example_ids)) != len(example_ids):
            raise ValueError("example_ids must be unique")
        manifest_ids = manifest.get("example_ids")
        if not isinstance(manifest_ids, list) or not all(isinstance(x, str) and x for x in manifest_ids):
            raise ValueError("manifest example_ids must be list of non-empty strings")

        seeds = claim["seeds"]
        if not isinstance(seeds, list) or not all(isinstance(s, str) and s for s in seeds):
            raise ValueError("seeds must be list of non-empty strings")
        uniq_seeds = list(dict.fromkeys(seeds))

        n = len(example_ids)
        hero = claim["hero"]
        baseline = claim["baseline"]
        trivial = claim["trivial"]
        if not isinstance(hero, dict) or not isinstance(baseline, dict) or not isinstance(trivial, dict):
            raise TypeError("hero, baseline, trivial must be objects")
        hero_vecs = {s: _validate_float_vec(hero.get(s), n, f"hero[{s}]") for s in uniq_seeds}
        base_vecs = {s: _validate_float_vec(baseline.get(s), n, f"baseline[{s}]") for s in uniq_seeds}
        triv_vecs = {str(k): _validate_float_vec(v, n, f"trivial[{k}]") for k, v in trivial.items()}
        if not triv_vecs:
            raise ValueError("trivial must contain at least one baseline")

        hp_hero = claim["hp_trials_hero"]
        hp_base = claim["hp_trials_baseline"]
        if type(hp_hero) is not int or hp_hero < 1 or type(hp_base) is not int or hp_base < 1:
            raise ValueError("hp_trials_hero and hp_trials_baseline must be ints >= 1")

        slices = claim["slices"]
        if not isinstance(slices, dict):
            raise TypeError("slices must be an object")
        id_to_idx = {eid: i for i, eid in enumerate(example_ids)}
        for sname, sids in slices.items():
            if not isinstance(sids, list) or not sids or not all(isinstance(x, str) and x in id_to_idx for x in sids):
                raise ValueError(f"slice '{sname}' must be a non-empty subset of example_ids")
            if len(set(sids)) != len(sids):
                raise ValueError(f"slice '{sname}' contains duplicate example_ids")

        cpd = claim["checkpoints_proxy_downstream"]
        if not isinstance(cpd, dict) or not isinstance(cpd.get("points"), list):
            raise TypeError("checkpoints_proxy_downstream must contain points list")
        points = cpd["points"]
        if len(points) < int(cspec["min_checkpoints_spearman"]):  # type: ignore[index]
            raise ValueError("checkpoints_proxy_downstream requires >= 5 points")
        proxies: list[float] = []
        downstreams: list[float] = []
        for idx, pt in enumerate(points):
            if not isinstance(pt, dict) or not _is_finite_num(pt.get("proxy")) or not _is_finite_num(pt.get("downstream")):
                raise ValueError(f"invalid proxy/downstream point at index {idx}")
            proxies.append(float(pt["proxy"]))
            downstreams.append(float(pt["downstream"]))
        if len(set(proxies)) < 2 or len(set(downstreams)) < 2:
            raise ValueError("constant proxy or downstream series cannot compute Spearman correlation")

        inf_sens = claim["inference_sensitivity"]
        if not isinstance(inf_sens, dict):
            raise TypeError("inference_sensitivity must be an object")
        for k in ("half", "one", "double"):
            if not _is_finite_num(inf_sens.get(k)):
                raise ValueError(f"inference_sensitivity.{k} must be finite float")
        allow_ref = claim["allow_reflection"]
        if type(allow_ref) is not bool:
            raise ValueError("allow_reflection must be bool")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"SCHEMA_ERROR: {exc}", file=sys.stderr)
        return 2

    fails: list[str] = []
    warns: list[str] = []

    if claim["claim_id"] != contract["claim_id"]:
        fails.append("CLAIM_ID_MISMATCH")
    if manifest_sha != contract["test_manifest_sha256"] or manifest_ids != example_ids:
        fails.append("DENOMINATOR_MISMATCH")

    test_ckpts = {
        str(r.get("checkpoint_sha256"))
        for r in holdout_rows
        if r.get("split") == "test"
        and r.get("claim_id") == contract["claim_id"]
        and r.get("test_manifest_sha256") == contract["test_manifest_sha256"]
    }
    if test_ckpts != {ckpt_sha}:
        fails.append("HOLDOUT_LEDGER_MISMATCH")

    if len(uniq_seeds) < int(cspec["min_seeds"]):  # type: ignore[index]
        fails.append("INSUFFICIENT_SEEDS")
    if n < int(cspec["min_examples"]):  # type: ignore[index]
        fails.append("INSUFFICIENT_EXAMPLES")

    decl_slices = contract.get("declared_slices", [])
    if isinstance(decl_slices, list):
        for ds in decl_slices:
            if ds not in slices:
                fails.append("MISSING_DECLARED_SLICE")
    decl_triv = contract.get("trivial_baselines", [])
    if isinstance(decl_triv, list):
        for dt_name in decl_triv:
            if dt_name not in triv_vecs:
                fails.append("MISSING_TRIVIAL_BASELINE")

    if n > 0 and uniq_seeds:
        hero_mean = [sum(hero_vecs[s][i] for s in uniq_seeds) / len(uniq_seeds) for i in range(n)]
        base_mean = [sum(base_vecs[s][i] for s in uniq_seeds) / len(uniq_seeds) for i in range(n)]
        best_triv_key = max(triv_vecs.keys(), key=lambda k: sum(sign * v for v in triv_vecs[k]) / n)
        triv_mean = triv_vecs[best_triv_key]
        d_triv = [sign * (hero_mean[i] - triv_mean[i]) for i in range(n)]
        d_base = [sign * (hero_mean[i] - base_mean[i]) for i in range(n)]
        triv_lo, _ = _paired_bootstrap_ci(d_triv, seed=seed, n_boot=n_boot)
        if not (triv_lo > 0.0):
            fails.append("TRIVIAL_FLOOR_FAIL")
        base_lo, _ = _paired_bootstrap_ci(d_base, seed=seed, n_boot=n_boot)
        if not (base_lo > 0.0):
            fails.append("BASELINE_CI_INCLUDES_ZERO")

        rationales = claim.get("slice_rationales", {})
        if not isinstance(rationales, dict):
            rationales = {}
        for sname, sids in slices.items():
            s_deltas = [d_base[id_to_idx[eid]] for eid in sids]
            _, s_hi = _paired_bootstrap_ci(s_deltas, seed=seed, n_boot=n_boot)
            rat = rationales.get(sname)
            if s_hi < 0.0 and not (isinstance(rat, str) and rat.strip()):
                fails.append("UNACCEPTED_SLICE_REGRESSION")

    if hp_hero != hp_base:
        warns.append("HP_TRIALS_UNEQUAL_WARN")

    s_vals = [float(inf_sens["half"]), float(inf_sens["one"]), float(inf_sens["double"])]
    spread = (max(s_vals) - min(s_vals)) / max(abs(float(inf_sens["one"])), 1e-12)
    if spread > float(cspec["knife_edge_spread_max"]):  # type: ignore[index]
        warns.append("KNIFE_EDGE_INFERENCE_WARN")

    rho = statistics.correlation(proxies, downstreams, method="ranked")
    if rho < float(cspec["spearman_min_rho"]):  # type: ignore[index]
        fails.append("GOODHART_PROXY_DECOUPLING")

    if bool(contract["chiral_target"]) and allow_ref:
        fails.append("REFLECTION_KABSCH_BUG")

    for w in dict.fromkeys(warns):
        print(w)
    if fails:
        for f in dict.fromkeys(fails):
            print(f)
        return 1
    print("CLAIM_GATE_PASS")
    return 0


def _flatten_dict(obj: dict[str, object], prefix: str = "") -> dict[str, object]:
    out: dict[str, object] = {}
    for k, v in obj.items():
        dotted = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, dict):
            out.update(_flatten_dict(v, dotted))
        else:
            out[dotted] = v
    return out


def _run_holdout_audit(args: argparse.Namespace) -> int:
    if not args.ledger or not args.contract:
        print("SCHEMA_ERROR: --ledger and --contract are required", file=sys.stderr)
        return 2
    try:
        schemas = _load_schemas_v2()
        hspec = schemas["holdout_audit"]
        if re.fullmatch(r"[0-9]+", str(args.val_budget)) is None:
            raise ValueError("--val-budget must be int >= 0")
        val_budget = int(args.val_budget)
        contract = _load_locked_contract(Path(args.contract))
        rows = _load_strict_jsonl(Path(args.ledger))
        req_keys = list(hspec["required_row_keys"])  # type: ignore[index]
        valid_splits = set(hspec["valid_splits"])  # type: ignore[index]
        for idx, row in enumerate(rows, start=1):
            for rk in req_keys:
                if rk not in row or not isinstance(row[rk], str) or not row[rk]:
                    raise ValueError(f"holdout row {idx} invalid '{rk}'")
            if row["split"] not in valid_splits:
                raise ValueError(f"holdout row {idx} invalid split '{row['split']}'")
            if SHA256_HEX_RE.fullmatch(str(row["checkpoint_sha256"])) is None:
                raise ValueError(f"holdout row {idx} invalid checkpoint_sha256")
            if SHA256_HEX_RE.fullmatch(str(row["test_manifest_sha256"])) is None:
                raise ValueError(f"holdout row {idx} invalid test_manifest_sha256")
        cfg_diff = None
        if args.config_diff_json:
            cfg_diff = _load_strict_json(Path(args.config_diff_json))
            if not isinstance(cfg_diff.get("baseline"), dict) or not isinstance(cfg_diff.get("candidate"), dict):
                raise ValueError("config-diff-json must contain dict 'baseline' and 'candidate'")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"SCHEMA_ERROR: {exc}", file=sys.stderr)
        return 2

    fails: list[str] = []
    warns: list[str] = []

    seen_test: dict[tuple[str, str], set[str]] = {}
    val_count = 0
    for row in rows:
        sp = str(row["split"])
        if sp == "test":
            key = (str(row["claim_id"]), str(row["test_manifest_sha256"]))
            seen_test.setdefault(key, set()).add(str(row["checkpoint_sha256"]))
        elif sp == "val" and row["claim_id"] == contract["claim_id"]:
            val_count += 1

    for ckpts in seen_test.values():
        if len(ckpts) > 1:
            fails.append("TEST_HOLDOUT_REUSE_BLOCKED")
            break
    if val_count > val_budget:
        warns.append("VAL_ADAPTIVE_REUSE_WARN")

    if cfg_diff is not None:
        ig_keys = set(hspec["diff_ignore_keys"])  # type: ignore[index]
        ig_sufs = tuple(hspec["diff_ignore_suffixes"])  # type: ignore[index]
        flat_b = _flatten_dict(cfg_diff["baseline"])  # type: ignore[arg-type]
        flat_c = _flatten_dict(cfg_diff["candidate"])  # type: ignore[arg-type]
        changed: set[str] = set()
        for k in set(flat_b.keys()) | set(flat_c.keys()):
            leaf = k.rsplit(".", 1)[-1]
            if k in ig_keys or leaf in ig_keys or leaf.endswith(ig_sufs):
                continue
            if flat_b.get(k) != flat_c.get(k):
                changed.add(k)
        coupled_raw = contract.get("declared_coupled_vars", [])
        coupled_groups: list[set[str]] = []
        if isinstance(coupled_raw, list):
            for grp in coupled_raw:
                if isinstance(grp, list):
                    coupled_groups.append({str(x) for x in grp})
        if len(changed) > 1:
            remaining = set(changed)
            logical_units = 0
            for grp in coupled_groups:
                if remaining & grp:
                    remaining -= grp
                    logical_units += 1
            logical_units += len(remaining)
            if logical_units > 1:
                fails.append("CONFOUNDED_MULTI_VAR_CLAIM")

    for w in warns:
        print(w)
    if fails:
        for f in dict.fromkeys(fails):
            print(f)
        return 1
    print("HOLDOUT_AUDIT_PASS")
    return 0


def _collect_lint_targets(raw_targets: list[str]) -> list[Path]:
    out: list[Path] = []
    for raw in raw_targets:
        p = Path(raw)
        if not os.path.lexists(p):
            raise ValueError(f"missing target: {p}")
        if _is_link_or_reparse(p):
            raise ValueError(f"link/reparse target rejected: {p}")
        st = os.lstat(p)
        if p.is_dir():
            for dirpath, dirnames, filenames in os.walk(p, followlinks=False):
                dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
                for d in dirnames:
                    dp = Path(dirpath) / d
                    if _is_link_or_reparse(dp):
                        raise ValueError(f"link directory rejected: {dp}")
                for fn in sorted(filenames):
                    fp = Path(dirpath) / fn
                    if _is_link_or_reparse(fp):
                        raise ValueError(f"link file rejected: {fp}")
                    fst = os.lstat(fp)
                    if fst.st_nlink != 1:
                        raise ValueError(f"hardlinked file rejected: {fp}")
                    if fp.suffix.lower() in {".py", ".md"}:
                        out.append(fp)
        else:
            if st.st_nlink != 1:
                raise ValueError(f"hardlinked file rejected: {p}")
            out.append(p)
    return out


def _expr_name(node: ast.AST, aliases: dict[str, str]) -> str | None:
    if isinstance(node, ast.Name):
        return aliases.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        base = _expr_name(node.value, aliases)
        if base:
            return f"{base}.{node.attr}"
        return node.attr
    return None


def _is_nan_pred(node: ast.AST, aliases: dict[str, str]) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            nm = _expr_name(sub.func, aliases) or ""
            if NONFINITE_NAME_RE.search(nm):
                return True
    return False


def _node_has_regex(node: ast.AST, pat: re.Pattern[str]) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and pat.search(sub.id):
            return True
        if isinstance(sub, ast.Attribute) and pat.search(sub.attr):
            return True
    return False


def _literal_float(node: ast.AST) -> float | None:
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        val = _literal_float(node.operand)
        if val is not None:
            return -val if isinstance(node.op, ast.USub) else val
    return None


def _lint_python(path: Path, src: str, schemas: dict[str, object]) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    tree = ast.parse(src, filename=str(path))
    rules = {str(r["rule_id"]): r for r in schemas["lint_anti_cheat"]["rules"]}  # type: ignore[index]
    poll_re = re.compile(str(rules["LINT_SHELL_POLLING"]["regex"]))
    fallback_re = re.compile(str(rules["LINT_NAN_LAST_LOSS_HOOK"]["fallback_var_regex"]))
    lhs_ga_re = re.compile(str(rules["LINT_NAIVE_GRAD_ACCUM"]["lhs_regex"]))
    rhs_ga_re = re.compile(str(rules["LINT_NAIVE_GRAD_ACCUM"]["rhs_regex"]))
    atol_max = float(rules["LINT_LOOSE_TOLERANCE"]["atol_max"])
    rtol_max = float(rules["LINT_LOOSE_TOLERANCE"]["rtol_max"])
    tol_calls = set(rules["LINT_LOOSE_TOLERANCE"]["tol_calls"])
    nan_calls = set(rules["LINT_NAN_MASKING"]["ast_calls"])
    suppress_calls = set(rules["LINT_SILENT_EXCEPTION_OR_WARNING"]["suppress_calls"])

    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    aliases[alias.asname] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                local = alias.asname or alias.name
                aliases[local] = f"{node.module}.{alias.name}"
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            rhs = _expr_name(node.value, aliases)
            if rhs:
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        aliases[tgt.id] = rhs

    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            hits.append((node.lineno, "LINT_BARE_ASSERT"))
        elif isinstance(node, ast.ExceptHandler):
            is_bare = node.type is None
            exc_name = _expr_name(node.type, aliases) if node.type is not None else "bare"
            if isinstance(node.type, ast.Tuple):
                broad = any((_expr_name(el, aliases) or "") in {"Exception", "BaseException"} for el in node.type.elts)
            else:
                broad = is_bare or (exc_name or "").rsplit(".", 1)[-1] in {"Exception", "BaseException"}
            silent_body = all(isinstance(stmt, (ast.Pass, ast.Continue)) for stmt in node.body)
            if is_bare or (broad and silent_body):
                hits.append((node.lineno, "LINT_SILENT_EXCEPTION_OR_WARNING"))
        elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Compare):
            cmp = node.slice
            if (
                len(cmp.ops) == 1
                and isinstance(cmp.ops[0], ast.NotEq)
                and ast.dump(cmp.left) == ast.dump(cmp.comparators[0])
            ):
                hits.append((node.lineno, "LINT_NAN_MASKING"))
        elif isinstance(node, ast.If) and _is_nan_pred(node.test, aliases):
            for stmt in node.body:
                if _node_has_regex(stmt, fallback_re):
                    hits.append((stmt.lineno, "LINT_NAN_LAST_LOSS_HOOK"))
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            if _node_has_regex(node.left, lhs_ga_re) and _node_has_regex(node.right, rhs_ga_re):
                hits.append((node.lineno, "LINT_NAIVE_GRAD_ACCUM"))
        elif isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Div):
            if _node_has_regex(node.target, lhs_ga_re) and _node_has_regex(node.value, rhs_ga_re):
                hits.append((node.lineno, "LINT_NAIVE_GRAD_ACCUM"))
        elif isinstance(node, ast.Call):
            resolved = _expr_name(node.func, aliases) or ""
            leaf = resolved.rsplit(".", 1)[-1]
            if (
                leaf in nan_calls
                or (leaf == "where" and node.args and _is_nan_pred(node.args[0], aliases))
                or (leaf == "replace" and node.args and "nan" in ast.dump(node.args[0]).casefold())
            ):
                hits.append((node.lineno, "LINT_NAN_MASKING"))
            elif leaf in suppress_calls:
                has_ignore = any(isinstance(a, ast.Constant) and a.value == "ignore" for a in node.args) or any(
                    isinstance(kw.value, ast.Constant) and kw.value.value == "ignore" for kw in node.keywords
                )
                if leaf == "suppress" or (
                    leaf in {"filterwarnings", "simplefilter", "seterr"} and has_ignore
                ):
                    hits.append((node.lineno, "LINT_SILENT_EXCEPTION_OR_WARNING"))
            elif leaf in tol_calls:
                for kw in node.keywords:
                    val = _literal_float(kw.value)
                    if val is None:
                        continue
                    if (kw.arg == "atol" and val > atol_max) or (kw.arg == "rtol" and val > rtol_max):
                        hits.append((node.lineno, "LINT_LOOSE_TOLERANCE"))
            elif leaf in SHELL_EXEC_NAMES:
                for a in node.args:
                    if isinstance(a, ast.Constant) and isinstance(a.value, str) and poll_re.search(a.value):
                        hits.append((node.lineno, "LINT_SHELL_POLLING"))
    return sorted(set(hits))


def _lint_markdown(src: str, schemas: dict[str, object]) -> list[tuple[int, str]]:
    rules = {str(r["rule_id"]): r for r in schemas["lint_anti_cheat"]["rules"]}  # type: ignore[index]
    poll_re = re.compile(str(rules["LINT_SHELL_POLLING"]["regex"]))
    banned_re = re.compile(str(rules["LINT_MD_BANNED_TOKEN"]["regex"]))
    mitig_re = re.compile(str(rules["LINT_MD_MITIGATION_FIRST"]["regex"]))
    ctx_re = re.compile(str(rules["LINT_MD_MITIGATION_FIRST"]["required_context_regex"]))

    hits: list[tuple[int, str]] = []
    in_banned = False
    in_fence = False
    fence_char = ""
    fence_len = 0
    fence_is_shell = False
    para_lines: list[tuple[int, str]] = []

    def _flush_para() -> None:
        if not para_lines:
            return
        combined = " ".join(txt for _, txt in para_lines)
        first_ln = para_lines[0][0]
        if mitig_re.search(combined) and not ctx_re.search(combined):
            hits.append((first_ln, "LINT_MD_MITIGATION_FIRST"))
        para_lines.clear()

    for line_no, raw_line in enumerate(src.splitlines(), start=1):
        fm = FENCE_RE.match(raw_line)
        if not in_fence and fm:
            _flush_para()
            fence_char = fm.group(1)[0]
            fence_len = len(fm.group(1))
            tag = fm.group(2).strip().split()[0].casefold() if fm.group(2).strip() else ""
            fence_is_shell = tag in SHELL_FENCE_TAGS
            in_fence = True
            continue
        if in_fence:
            stripped = raw_line.strip()
            if stripped.startswith(fence_char * fence_len) and set(stripped) == {fence_char}:
                in_fence = False
                fence_is_shell = False
                continue
            if fence_is_shell and poll_re.search(raw_line):
                hits.append((line_no, "LINT_SHELL_POLLING"))
            continue

        if raw_line.lstrip().startswith("## "):
            _flush_para()
            in_banned = raw_line.lstrip().rstrip() == "## Banned"
            continue
        if in_banned:
            continue

        clean = INLINE_CODE_RE.sub("", raw_line)
        if banned_re.search(clean):
            hits.append((line_no, "LINT_MD_BANNED_TOKEN"))

        if clean.lstrip().startswith("|"):
            _flush_para()
            if mitig_re.search(clean) and not ctx_re.search(clean):
                hits.append((line_no, "LINT_MD_MITIGATION_FIRST"))
            continue
        if not clean.strip():
            _flush_para()
            continue
        para_lines.append((line_no, clean))
    _flush_para()
    return sorted(set(hits))


def _run_lint_anti_cheat(args: argparse.Namespace) -> int:
    if not args.target:
        print("SCHEMA_ERROR: at least one --target is required", file=sys.stderr)
        return 2
    try:
        schemas = _load_schemas_v2()
        targets = _collect_lint_targets(list(args.target))
    except (OSError, ValueError, TypeError) as exc:
        print(f"SCHEMA_ERROR: {exc}", file=sys.stderr)
        return 2

    all_hits: list[str] = []
    for path in targets:
        try:
            raw = _read_regular_bytes(path)
            if raw.startswith(b"\xef\xbb\xbf"):
                raise ValueError(f"UTF-8 BOM rejected: {path}")
            src = raw.decode("utf-8")
            kind = args.kind
            if kind == "auto":
                kind = "markdown" if path.suffix.lower() == ".md" else "python"
            hits = _lint_markdown(src, schemas) if kind == "markdown" else _lint_python(path, src, schemas)
        except (OSError, ValueError, SyntaxError, UnicodeDecodeError) as exc:
            print(f"SCHEMA_ERROR: {exc}", file=sys.stderr)
            return 2
        for ln, rule_id in hits:
            all_hits.append(f"{path}:{ln}:{rule_id}")

    if all_hits:
        for h in all_hits:
            print(h)
        return 1
    print("LINT_OK")
    return 0


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=["split-gate", "claim-gate", "holdout-audit", "lint-anti-cheat"],
        required=True,
    )
    parser.add_argument("--train", default=None)
    parser.add_argument("--val", default=None)
    parser.add_argument("--test", default=None)
    parser.add_argument("--split-level", default=None)
    parser.add_argument("--tanimoto-summary-json", default=None)
    parser.add_argument("--claim-json", default=None)
    parser.add_argument("--test-manifest", default=None)
    parser.add_argument("--holdout-ledger", default=None)
    parser.add_argument("--seed", default="42")
    parser.add_argument("--n-boot", default="2000")
    parser.add_argument("--ledger", default=None)
    parser.add_argument("--val-budget", default="20")
    parser.add_argument("--config-diff-json", default=None)
    parser.add_argument("--contract", default=None)
    parser.add_argument("--target", action="append", default=[])
    parser.add_argument("--kind", choices=["auto", "python", "markdown"], default="auto")
    args = parser.parse_args()
    if args.mode == "split-gate":
        return _run_split_gate(args)
    if args.mode == "claim-gate":
        return _run_claim_gate(args)
    if args.mode == "holdout-audit":
        return _run_holdout_audit(args)
    return _run_lint_anti_cheat(args)


if __name__ == "__main__":
    raise SystemExit(main())
