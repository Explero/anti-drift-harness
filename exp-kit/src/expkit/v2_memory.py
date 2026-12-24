"""Deterministic helpers for V2 run provenance and diagnostic memory."""

import contextlib
import hashlib
import json
import math
import os
import posixpath
import re
import subprocess
import tomllib
import unicodedata
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from . import _strict_io as _sio
from .common import DEFAULT_RECORDS_ROOT, DEFAULT_RUNS_ROOT
from .v1_guards import GuardError, check_id_sets

TAGGER_VERSION = "v1"
_TAG_S = "ring3 ring4 hyperval_PS formal_charge metal atom_map_mismatch"
VALID_TAGS = frozenset(re.findall(r"\S+", f"{_TAG_S} heavy_le15 heavy_16_30 heavy_gt30"))
_CFG_S = "seed num_workers output_dir run_dir python device timestamp host"
_IGNORED_CFG = frozenset(re.findall(r"\S+", _CFG_S))
_M1 = "LiBeNaMgAlKCaScTiVCrMnFeCoNiCuZnGaRbSrYZrNbMoTcRuRhPdAgCdInSnCsBa"
_M2 = "LaCePrNdPmSmEuGdTbDyHoErTmYbLuHfTaWReOsIrPtAuHgTlPbBi"
_METALS = frozenset(re.findall(r"[A-Z][a-z]?", _M1 + _M2))
_TOKEN = re.compile(r"\[[^\]]+\]|Br|Cl|[BCNOPSFIbcnops]|%\d\d|\d|[().=#\-$:/\\@+]")
_FINAL_SPLITS = {"test", "final_test", "holdout", "holdout_test", "test_set", "eval_test"}
_PRED_REQ = {"sample_id", "split", "y_true", "y_pred"}
_PROV_KEYS = ("data_hash", "split_manifest_hash", "eval_version")


def _fail(code, msg):
    raise GuardError(code, msg)


def _is_num(val):
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _sha(data, n=16):
    return hashlib.sha256(data if isinstance(data, bytes) else str(data).encode()).hexdigest()[:n]


def _read(path, mode="json"):
    if not path.exists():
        return [] if mode == "lines" else {}
    t = path.read_text()
    if mode == "lines":
        return [json.loads(s) for s in t.splitlines() if s.strip()]
    return (tomllib.loads if mode == "toml" else json.loads)(t)


def _append(path, item):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(item, sort_keys=True, allow_nan=False) + "\n")


def _state(project, runs_root=None, records_root=None):
    r1 = Path(runs_root or os.getenv("EXPKIT_RUNS_ROOT", DEFAULT_RUNS_ROOT)) / project
    recs = Path(records_root or os.getenv("EXPKIT_RECORDS_ROOT", DEFAULT_RECORDS_ROOT))
    recs = recs / project
    cfg = _read(recs / "project.toml", "toml")
    verdicts = {v["run_id"]: v for v in _read(recs / "verdicts.jsonl", "lines")}
    ms = [{**_read(p), "run_id": p.parent.name} for p in sorted(r1.glob("*/manifest.json"))]
    top = max(ms, key=lambda m: (m.get("created_at", ""), m["run_id"])) if ms else {}
    cur = {**top, **{k: v for k, v in cfg.items() if v not in ("", None)}}
    prov = tuple(cur.get(k) for k in _PROV_KEYS)
    act = [m for m in ms if tuple(m.get(k) for k in _PROV_KEYS) == prov]
    ok_ids = {k for k, v in verdicts.items() if v.get("verdict") == "keep"}
    ok_ids |= set(cfg.get("baseline_runs", []))
    kept = [m for m in act if m.get("exec_status") == "ok" and m["run_id"] in ok_ids]
    return r1, recs, cfg, verdicts, ms, act, kept


def canonical_lineage_root(data_source_id, lineage_root=None):
    if not (val := str(lineage_root or data_source_id or "").strip()):
        return ""
    low = val.lower()
    m = re.match(r"qm[789]|rdb7|rgd1", re.sub(r"[^a-z0-9]", "", low))
    if m or (re.match(r"^[^a-z0-9]*[a-z]", low) and (m := re.search(r"[a-z]+", low))):
        return m[0]
    _fail("LINEAGE_UNRESOLVED", repr(val))


def derive_hyp_type(changed_files):
    if not (ps := [str(p).replace("\\", "/").strip() for p in changed_files]):
        return "scientific"
    ok_f = {"Makefile", "Dockerfile", ".gitignore"}
    for p in ps:
        bad = not p or p[0] == "/" or ".." in p.split("/") or bool(re.match(r"^[A-Za-z]:", p))
        n = ".." if bad else posixpath.normpath(p)
        ok = n.startswith(("infra/", "env/", ".github/", "docs/")) or n in ok_f
        ok = ok or ("/" not in n and n.endswith(".md"))
        if n.endswith(".py") or n in {".", ".."} or n.startswith("../") or not ok:
            return "scientific"
    return "infra"


def _normalize_config(config_bytes):
    raw = config_bytes.decode("utf-8") if isinstance(config_bytes, bytes) else str(config_bytes)
    for fn in (json.loads, tomllib.loads):
        with contextlib.suppress(ValueError, TypeError):
            val = fn(raw)
            break
    else:
        sec, out = "", []
        for ln in raw.splitlines():
            m = re.match(r"^(\w+)\s*:\s*$", ln)
            sec = m[1] if m else (sec if ln[:1].isspace() else "")
            km = re.match(r"^(\s*)(\w+)\s*:\s*([^\s{\[#].*)?$", ln)
            if not (km and km[2] in _IGNORED_CFG and km[3] and (not km[1] or sec in ("train", "runtime"))):  # noqa: E501
                out.append(ln)
        return "\n".join(out).encode()

    def clean(x):
        if not isinstance(x, dict):
            return [clean(v) for v in x] if isinstance(x, list) else x
        is_tr = isinstance(val, dict) and (x is val.get("train") or x is val.get("runtime"))
        drop_k = _IGNORED_CFG if (x is val or is_tr) else ()
        return {k: clean(v) for k, v in sorted(x.items()) if k not in drop_k or isinstance(v, (dict, list))}  # noqa: E501

    return json.dumps(clean(val), sort_keys=True, separators=(",", ":")).encode()


def compute_hyp_fingerprint(diff_signature, config_bytes):
    s, rx = diff_signature, r"(?m)^(?:\+\+\+ b/.*|[+-](?!(?:\+\+|--)(?:\s|$)|\s*(?:$|#)).*)$"
    d = isinstance(s, str) and ("diff --git " in s or s.startswith(("+++ ", "--- ")))
    b = "\n".join(re.findall(rx, s)).encode() if d else (s.encode() if isinstance(s, str) else s)
    return _sha(b + b"\0" + _normalize_config(config_bytes))


def persist_predictions(run_dir, rows):
    ok = all(isinstance(r, dict) and _PRED_REQ <= set(r) for r in rows)
    _ = ok or _fail("MALFORMED_PREDS", "prediction row missing required fields")
    (d := Path(run_dir)).mkdir(parents=True, exist_ok=True)
    clean = [{"hard_slice": True, **r} for r in rows]
    try:
        from pyarrow import Table, parquet

        parquet.write_table(Table.from_pylist(clean), d / "preds.parquet")
    except ImportError:
        (d / "preds.jsonl").write_text("".join(json.dumps(r) + "\n" for r in clean))


def load_predictions(run_dir, python_bin=None):
    d = Path(run_dir)
    jl, pq = d / "preds.jsonl", d / "preds.parquet"
    if jl.exists() and pq.exists():
        _fail("AMBIGUOUS_PREDICTIONS", "both preds.parquet and preds.jsonl exist")
    if jl.exists() or jl.is_symlink():
        try:
            rows = _sio.read_jsonl_no_dups(jl, stop_at=d, require_single_link=True)
        except (OSError, ValueError, UnicodeError) as err:
            _fail("MALFORMED_PREDS", str(err))
    else:
        _ = (not pq.is_symlink() and pq.exists()) or _fail("MALFORMED_PREDS", "missing/symlink")
        b = _sio.read_bytes_no_symlink(pq, stop_at=d, label="preds.parquet", require_single_link=True)[0]  # noqa: E501
        if len(b) < 8 or b[:4] != b"PAR1" or b[-4:] != b"PAR1":
            _fail("MALFORMED_PREDS", "invalid PAR1 magic")
        try:
            from pyarrow import parquet

            rows = parquet.read_table(pq).to_pylist()
        except ImportError:
            _ = python_bin or _fail("PARQUET_ENGINE_MISSING", "pyarrow or python_bin required")
            py = "import json,sys,pyarrow.parquet as p;"
            py += "print(json.dumps(p.read_table(sys.argv[1]).to_pylist()))"
            cmd = [str(python_bin), "-c", py, str(pq)]
            r = subprocess.run(cmd, capture_output=True, text=True, check=False)
            rows = _fail("MALFORMED_PREDS", r.stderr) if r.returncode else json.loads(r.stdout)
        except (ValueError, OSError) as err:
            _fail("MALFORMED_PREDS", str(err))
    ok_r = isinstance(rows, list) and all(isinstance(r, dict) and _PRED_REQ <= set(r) for r in rows)
    return rows if ok_r else _fail("MALFORMED_PREDS", "missing required prediction fields")


def check_novelty_gate(project, hyp_fingerprint, hyp_type, provenance_tuple, *a, **kw):
    ks = ("force_retest", "retest_reason", "runs_root", "records_root")
    opt = dict.fromkeys(ks) | dict(zip(ks, a, strict=False)) | kw
    if opt["force_retest"]:
        _ = os.getenv("EXPKIT_AGENT") != "1" or _fail("FORCE_RETEST_FORBIDDEN", "agent forbidden")
        _ = (opt["retest_reason"] or "").strip() or _fail("FORCE_RETEST_REASON_REQUIRED", "reason")
    _, records, _, verdicts, ms, *_ = _state(project, opt["runs_root"], opt["records_root"])
    matching, stale, seeds = [], [], set()
    for m in ms:
        rid = m["run_id"]
        disc = verdicts.get(rid, {}).get("verdict") == "discard"
        if m.get("hyp_fingerprint") != hyp_fingerprint or m.get("exec_status") != "ok" or not disc:
            continue
        if tuple(m.get(k) for k in _PROV_KEYS) != tuple(provenance_tuple):
            stale.append(rid)
        elif m.get("hyp_type") == "scientific":
            matching.append(rid)
            seeds.update([m["seed"]] if m.get("seed") is not None else [])
    rej = hyp_type == "scientific" and len(seeds) >= 3 and not opt["force_retest"]
    if hyp_fingerprint:
        ev = {"ts": datetime.now(UTC).isoformat(), "hyp_type": hyp_type, "rejected": rej}
        ev |= {"hyp_fingerprint": hyp_fingerprint, "retest_reason": opt["retest_reason"]}
        _append(records / "novelty_events.jsonl", ev)
    if rej:
        _fail("NOVELTY_GATE_REJECTED", f"fingerprint {hyp_fingerprint[:8]} refuted")
    return {"rejected": False, "matching": matching, "stale": stale}


def tag_reaction_smiles(smiles, eval_version="v1"):
    if eval_version != TAGGER_VERSION:
        _fail("UNSUPPORTED_EVAL_VERSION", str(eval_version))
    parts = smiles.split(">")
    tags, heavy, info, bmap = set(), 0, [], {"-": 1, "=": 2, "#": 3, "$": 4, ":": 1.5}
    for side in [parts[0], parts[-1]] if len(parts) > 1 else parts:
        if "".join(toks := _TOKEN.findall(side)) != side:
            _fail("MALFORMED_SMILES", "unsupported SMILES token")
        atoms, g, stk, rings, cur, bnd = [], [], [], {}, None, 1
        for t in toks:
            if t == "(":
                stk.append(cur)
            elif t == ")":
                cur = stk.pop() if stk else _fail("MALFORMED_SMILES", "unbalanced branch")
            elif t == "." or t in bmap:
                cur, bnd = (None, 1) if t == "." else (cur, bmap[t])
            elif t[0].isdigit() or t[0] == "%":
                _ = cur is not None or _fail("MALFORMED_SMILES", "ring without atom")
                if t not in rings:
                    rings[t] = (cur, bnd)
                else:
                    o, sb = rings.pop(t)
                    r3 = o not in g[cur] and bool(set(g[cur]) & set(g[o]))
                    r4 = o not in g[cur] and not r3 and any(v in g[u] for u in g[cur] for v in g[o])
                    tags.update(("ring3",) if r3 else ("ring4",) if r4 else ())
                    g[cur][o] = g[o][cur] = max(bnd, sb)
                bnd = 1
            elif t not in ("/", "\\", "@"):
                el = re.match(r"\[?\d*([A-Z][a-z]?|[bcnops])", t) or _fail("MALFORMED_SMILES", t)
                mp_m = re.search(r":(\d+)\]", t)
                atoms.append((el[1].capitalize(), mp_m[1] if mp_m else None))
                g.append({cur: bnd} if cur is not None else {})
                if cur is not None:
                    g[cur][len(atoms) - 1] = bnd
                if t[0] == "[" and re.search(r"[+-]", re.sub(r":\d+", "", t)):
                    tags.add("formal_charge")
                cur, bnd = len(atoms) - 1, 1
        _ = not (rings or stk or not atoms) or _fail("MALFORMED_SMILES", "invalid SMILES")
        mp, unm = {}, 0
        for i, (el, mid) in enumerate(atoms):
            heavy, unm = heavy + (el != "H"), unm + (el != "H" and not mid)
            if el in _METALS:
                tags.add("metal")
            if (el == "P" and sum(g[i].values()) >= 5) or (el == "S" and sum(g[i].values()) >= 4):
                tags.add("hyperval_PS")
            if mid:
                tags.update(("atom_map_mismatch",) if mid in mp else ())
                mp[mid] = el
        info.append((mp, unm))
    if len(info) == 2 and (info[0][0] or info[1][0]):
        (m0, _), (m1, u1) = info
        if not m0 or not m1 or u1 > 0 or not set(m1) <= set(m0) or any(m1[k] != m0[k] for k in m1):
            tags.add("atom_map_mismatch")
    tags.add("heavy_le15" if heavy <= 15 else "heavy_16_30" if heavy <= 30 else "heavy_gt30")
    return sorted(tags)


def inspect_errors(project, run_id, compare_to=None, runs_root=None, records_root=None):
    runs, records, cfg, *_ = _state(project, runs_root, records_root)

    def load_hard(rid):
        d, mf, dev_allowed, _, test_ids = _sio.load_validated_diag_run(
            runs.parent, project, rid, cfg
        )
        ver = mf.get("eval_version", cfg.get("eval_version", TAGGER_VERSION))
        rows = load_predictions(d, mf.get("python"))
        for r in rows:
            sid = str(r["sample_id"]).strip()
            sp_n = str(r.get("split", "")).strip().casefold()
            if not sid:
                _fail("MALFORMED_PREDS", "blank sample_id")
            if sp_n in _FINAL_SPLITS or sid in test_ids:
                _fail("FINAL_TEST_FORBIDDEN", "final-test predictions are forbidden")
            if r.get("split") not in {"train", "dev-diag", "val"}:
                _fail("MALFORMED_PREDS", f"invalid split {r.get('split')!r}")
        dev_ids = [str(r["sample_id"]).strip() for r in rows if r["split"] == "dev-diag"]
        val_ids = [str(r["sample_id"]).strip() for r in rows if r["split"] == "val"]
        if dev_ids and val_ids:
            check_id_sets(dev_ids, val_ids)
        hs = [dict(r) for r in rows if r.get("split") == "dev-diag" and r.get("hard_slice", True)]
        if len(hs) < 150:
            _fail("BLOCKED_INSUFFICIENT_DEV_DIAG", f"BLOCKED: n_hard_dev={len(hs)} < 150")
        if len({str(r["sample_id"]).strip() for r in hs}) != len(hs):
            _fail("MALFORMED_PREDS", "dup ID")
        for r in hs:
            sid = str(r["sample_id"]).strip()
            if dev_allowed is not None and sid not in dev_allowed:
                _fail("FINAL_TEST_FORBIDDEN", f"sample_id {sid!r} not in dev-diag manifest")
            _ = (_is_num(r["y_true"]) and _is_num(r["y_pred"])) or _fail("MALFORMED_PREDS", "nan")
            sm, raw = r.get("smiles"), set(r.get("tags", [])) & VALID_TAGS
            r["tags"] = tag_reaction_smiles(sm, ver) if sm else sorted(raw)
            r["abs_err"] = abs(r["y_pred"] - r["y_true"])
        return sorted(hs, key=lambda r: (-r["abs_err"], str(r["sample_id"]))), ver

    hard, ver = load_hard(run_id)
    n, enrich = len(hard), []
    for tag in sorted({t for r in hard for t in r["tags"]}):
        pop, obs = sum(tag in r["tags"] for r in hard), sum(tag in r["tags"] for r in hard[:20])
        rng = [i for i in range(obs, min(20, pop) + 1) if 0 <= 20 - i <= n - pop]
        p = sum(math.comb(pop, i) * math.comb(n - pop, 20 - i) / math.comb(n, 20) for i in rng)
        enrich.append((p, -obs, tag, obs, 100 * pop / n, (obs / 20) / (pop / n)))
    enrich.sort()
    top_tag, case_overfit = (enrich[0][2] if enrich and enrich[0][3] > 0 else None), False
    if compare_to:
        prev = inspect_errors(project, compare_to, runs_root=runs_root, records_root=records_root)
        old, old_ver = load_hard(compare_to)
        _ = old_ver == ver or _fail("INVALID_ERROR_RECEIPT", "evaluation versions differ")
        cur = {str(r["sample_id"]): r["abs_err"] for r in hard}

        def drop(sel):
            if not sel or any(str(r["sample_id"]) not in cur for r in sel):
                _fail("MALFORMED_PREDS", "comparison IDs are missing")
            return sum(r["abs_err"] - cur[str(r["sample_id"])] for r in sel) / len(sel)

        ds = drop([r for r in old if prev["top_tag"] in r["tags"]]) if prev["top_tag"] else 0.0
        case_overfit = (d3 := drop(old[:3])) > 0 and d3 > 2 * max(ds, 0.0)
    ev_r = [(str(r["sample_id"]), float(r["y_pred"]), float(r["y_true"]), r["tags"]) for r in hard]
    ev, enr_s = _sha(json.dumps(ev_r, sort_keys=True, allow_nan=False)), []
    for p, _, t, o, b, f in enrich[:4]:
        sfx = f"(x{f:.2g},p={p:.3g})" if p <= 0.01 else "(ns)"
        enr_s.append(f"{t[:14]} {o}/20 vs {b:.1f}%{sfx}")
    if not any("(ns)" in item for item in enr_s):
        enr_s.append("other 0/20(ns)")
    cs = []
    for r in hard[:3]:
        sid, tg = str(r["sample_id"])[:10], ",".join(r["tags"][:2])
        cs.append(f"{sid} p={r['y_pred']:.3g} t={r['y_true']:.3g}[{tg}]")
    ov, t3 = str(case_overfit).lower(), [r["sample_id"] for r in hard[:3]]
    blk = f"n={n} K=20\nenr: {'; '.join(enr_s)}\ntop3: {' '.join(cs)}\ncase_overfit={ov} data={ev}"
    blk = blk[:397] + "..." if len(blk) > 400 else blk
    res = {"run_id": run_id, "eval_version": ver, "n_hard_dev": n, "block": blk, "top_tag": top_tag}
    res |= {"receipt_sha": _sha(blk), "top3_ids": t3, "case_overfit": case_overfit}
    (out := records / "error_receipts" / f"{run_id}.json").parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, sort_keys=True))
    return res


def reflect_run(project, champion_run_id, latest_run_id, champion_sha, latest_sha, *a, **kw):
    ks = re.findall(r"\S+", "hypothesis tag predicted_slice_delta falsifier scope")
    ks += ["options_considered", "runs_root", "records_root"]
    opt = dict.fromkeys(ks) | {"scope": "project"} | dict(zip(ks, a, strict=False)) | kw
    hyp, tag, delta, fals, scope = (opt[k] for k in ks[:5])
    roots = {"runs_root": opt["runs_root"], "records_root": opt["records_root"]}
    champ = inspect_errors(project, champion_run_id, **roots)
    lat = inspect_errors(project, latest_run_id, compare_to=champion_run_id, **roots)
    if champion_sha != champ["receipt_sha"] or latest_sha != lat["receipt_sha"]:
        _fail("INVALID_ERROR_RECEIPT", "live receipt hashes must match")
    ok_d = _is_num(delta) and delta != 0 and scope in ("project", "candidate_general")
    if tag not in VALID_TAGS or not (ok_d and hyp.strip() and fals.strip()):
        _fail("INVALID_REFLECTION", "valid tag, nonzero delta, hypothesis, falsifier and scope")
    txts = [unicodedata.normalize("NFKC", s).strip().casefold() for s in (hyp, fals)]
    for i in champ["top3_ids"] + lat["top3_ids"]:
        if any(unicodedata.normalize("NFKC", str(i)).strip().casefold() in t for t in txts):
            _fail("CASE_TARGETING_FORBIDDEN", "reflection names a top-three sample ID")
    _, records, *_ = _state(project, **roots)
    recall, ts = records / "RECALL.md", datetime.now(UTC).isoformat()
    did, rsha = _sha(ts + hyp), _sha(recall.read_bytes() if recall.exists() else b"")
    c = {"decision_id": did, "ts": ts, "scope": scope, "case_overfit": lat["case_overfit"]}
    e = c | {"hypothesis": hyp, "tag": tag, "falsifier": fals, "predicted_slice_delta": delta}
    e |= {"champion_run_id": champion_run_id, "latest_run_id": latest_run_id}
    _append(records / "reflections.jsonl", e)
    _append(records / "predictions.jsonl", e)
    ev_p = [champ["receipt_sha"], lat["receipt_sha"]]
    d = c | {"event": "reflect", "recall_sha": rsha, "chosen": hyp, "predicted_delta": delta}
    d |= {"visible_run_ids": [champion_run_id, latest_run_id], "evidence_ptrs": ev_p}
    d["options_considered"] = opt["options_considered"] or []
    _append(records / "decisions.jsonl", d)
    compile_recall(project, **roots)
    return e


def compile_recall(project, runs_root=None, records_root=None):
    runs, records, cfg, verdicts, _, active, kept = _state(project, runs_root, records_root)
    ev = _read(records / "novelty_events.jsonl", "lines")
    hi = len(ev) >= 10 and sum(e.get("rejected", False) for e in ev[-10:]) / 10 > 0.2
    lo = len(ev) >= 20 and sum(e.get("rejected", False) for e in ev[-20:]) / 20 < 0.05
    lim, grp = 11 if hi else (9 if lo else 10), {}
    for m in active:
        sci = m.get("exec_status") == "ok" and m.get("hyp_type") == "scientific"
        disc = verdicts.get(m["run_id"], {}).get("verdict") == "discard"
        if sci and disc and m.get("hyp_fingerprint") and m.get("seed") is not None:
            grp.setdefault(m["hyp_fingerprint"], []).append(m)
    rej = []
    for fp, g in sorted(grp.items()):
        if len({m["seed"] for m in g}) >= 3 and len(rej) < lim:
            rsn = " ".join(verdicts[g[-1]["run_id"]].get("reason", "refuted").split()[:6])[:36]
            rej.append(f"{fp[:8]} {rsn}")
    metric, hib = cfg.get("primary_metric", ""), cfg.get("higher_is_better", True)
    kept_ids, cands, warns = {m["run_id"] for m in kept}, [], []
    for m in active:
        rid, rc = m["run_id"], _read(records / "error_receipts" / f"{m['run_id']}.json")
        if rid in kept_ids and _is_num(v := _read(runs / rid / "final_metrics.json").get(metric)):
            cands.append((v if hib else -v, rid, v, m.get("eval_version")))
        if m.get("failure_class") or m.get("premise_stall") or rc.get("case_overfit"):
            ph = _sha(json.dumps(tuple(m.get(k) for k in _PROV_KEYS)), 8)
            warns.append(f"{rid[:24]} {ph} {m.get('failure_class') or 'case_overfit/stall'}"[:75])
    ch, vmap, ins = max(cands, default=None), {"keep": "confirmed", "discard": "falsified"}, []
    c_str = f"{ch[1][:32]} {metric[:24]}={ch[2]:.5g} {ch[3]}" if ch else "unavailable"
    for r in _read(records / "reflections.jsonl", "lines")[-3:]:
        st = vmap.get(verdicts.get(r.get("latest_run_id"), {}).get("verdict"), "open")
        ins.append(f"{st} {r.get('tag', '')} {r.get('hypothesis', '')}"[:65])
    sk = "SKILLS paper chem-sharpen redteam handoff correct ketchup"
    tail = ["RECENT INSIGHTS", *ins, sk, f"PULL expkit recall --project {project[:40]}"]
    head = [f"CHAMPION {c_str}", "WARNINGS", *warns[-3:], "REJECTED"]
    for i in range(len(rej) + 1):
        if len(text := "\n".join([*head, *rej[i:], *tail]) + "\n") <= 1200:
            break
    records.mkdir(parents=True, exist_ok=True)
    (records / "RECALL.md").write_text(out_txt := text[:1200])
    return out_txt


def check_phase2_triggers(project, runs_root=None, records_root=None, vaccines_dir=None):
    runs, records, cfg, _, _, _, kept = _state(project, runs_root, records_root)
    decs = _read(records / "decisions.jsonl", "lines")
    outs = {d["decision_id"] for d in decs if d.get("event") == "verdict" and d.get("decision_id")}
    replay = len(outs & {d.get("decision_id") for d in decs if d.get("event") == "reflect"})
    vdir = Path(vaccines_dir or Path(__file__).parents[2] / "tests/vaccines")
    fs = sorted(vdir.glob("test_*.py"))
    p_cnt = Counter(p for f in fs for p in set(re.findall(r"# pattern: (\S+)", f.read_text())))
    pain, by_feat = (records / "PAIN.md").read_text() if (records / "PAIN.md").exists() else "", {}
    for ft, rid in re.findall(r"\[([a-zA-Z0-9_-]+)\][^\n]*?\brun_id=([A-Za-z0-9_.:-]+)", pain):
        by_feat.setdefault(ft, set()).add(rid)
    srcs = [_read(p) for p in runs.parent.glob("*/*/manifest.json")]
    srcs += [_read(p, "toml") for p in records.parent.glob("*/project.toml")]
    clr, rf = canonical_lineage_root, records.parent.glob("*/reflections.jsonl")
    roots = {r for s in srcs if (r := clr(s.get("data_source_id"), s.get("lineage_root")))}
    gen = sum(r.get("scope") == "candidate_general" for p in rf for r in _read(p, "lines"))
    slices, hib = {}, cfg.get("higher_is_better", True)
    for m in kept:
        met = _read(runs / m["run_id"] / "final_metrics.json")
        top_s = {k: v for k, v in met.items() if k.startswith("slice_")}
        for k, v in (top_s | met.get("slices", {})).items():
            if _is_num(v):
                slices.setdefault(k, []).append((v if hib else -v, m["run_id"]))
    win = len({max(vs)[1] for vs in slices.values() if vs})
    ms, mp = max(p_cnt.values(), default=0), max((len(v) for v in by_feat.values()), default=0)
    sp = (("replay_exam", replay, 15), ("slice_recombination", win, 2))
    sp += (("auto_vaccines", ms, 3), ("pain_override", mp, 3))
    res = {k: {"count": c, "required": r, "unlocked": c >= r} for k, c, r in sp}
    l2 = {"distinct_lineage_roots": len(roots), "candidate_general": gen}
    return res | {"lane2_state_machine": l2 | {"unlocked": len(roots) >= 2 and gen >= 3}}
