#!/usr/bin/env python3
"""Compute-constrained scaling ladder evaluator and coord checker (stdlib only)."""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import random
import re
import sys
from pathlib import Path
from typing import NoReturn

_TH_PATH = Path(__file__).resolve().parents[2] / "flight-guard" / "scripts" / "check_training_health.py"
_TH_SPEC = importlib.util.spec_from_file_location("_ss_fg_th", _TH_PATH)
if _TH_SPEC is None or _TH_SPEC.loader is None:
    raise RuntimeError(f"cannot load sibling check_training_health.py from {_TH_PATH}")
_TH = importlib.util.module_from_spec(_TH_SPEC)
_TH_SPEC.loader.exec_module(_TH)

_atomic_write_json = _TH._atomic_write_json
_is_finite_num = _TH._is_finite_num
_lf_sha256 = _TH._lf_sha256
_load_locked_contract = _TH._load_locked_contract
_load_strict_json = _TH._load_strict_json
_load_strict_jsonl = _TH._load_strict_jsonl
_read_regular_bytes = _TH._read_regular_bytes
RUN_ID_RE = _TH.RUN_ID_RE
SHA256_HEX_RE = _TH.SHA256_HEX_RE

SCHEMAS_V1_PATH = Path(__file__).resolve().parents[1] / "references" / "SCALING_SCHEMAS_V1.json"
INT_STR_RE = re.compile(r"^[0-9]+$")
EXP_CLAMP = 700.0
EXIT2_CODES = frozenset(
    {
        "SCHEMA_ERROR",
        "CONTRACT_UNLOCKED_OR_DRIFTED",
        "INVALID_E_PHYS",
        "MISSING_LAUNCHED_SEED",
        "UNREGISTERED_LAUNCH_SEED",
        "UNREGISTERED_RESULT_SEED",
        "DUPLICATE_RUN_RECORD",
        "MISSING_IRREP_CHECKS",
        "INTERNAL_ERROR",
    }
)


class _StrictArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        print(f"SCHEMA_ERROR: {message}", file=sys.stderr)
        raise SystemExit(2)


def _load_schemas_v1() -> dict[str, object]:
    data = _load_strict_json(SCHEMAS_V1_PATH)
    if data.get("schema_version") != "scaling_schemas_v1" or data.get("spec_release") != "v3.3.6":
        raise ValueError("SCHEMA_ERROR: invalid SCALING_SCHEMAS_V1.json header")
    return data


def _req_nonempty_str(obj: dict[str, object], key: str, label: str) -> str:
    val = obj.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"SCHEMA_ERROR: {label}.{key} must be a non-empty string")
    return val


def _req_sha256(obj: dict[str, object], key: str, label: str) -> str:
    val = _req_nonempty_str(obj, key, label)
    if SHA256_HEX_RE.fullmatch(val) is None:
        raise ValueError(f"SCHEMA_ERROR: {label}.{key} must be 64-hex sha256")
    return val


def _req_int(obj: dict[str, object], key: str, label: str, *, min_val: int = 0) -> int:
    val = obj.get(key)
    if type(val) is not int or val < min_val:
        raise ValueError(f"SCHEMA_ERROR: {label}.{key} must be int >= {min_val}")
    return val


def _req_float(
    obj: dict[str, object],
    key: str,
    label: str,
    *,
    gt: float | None = None,
    ge: float | None = None,
) -> float:
    val = obj.get(key)
    if not _is_finite_num(val):
        raise ValueError(f"SCHEMA_ERROR: {label}.{key} must be a finite number")
    num = float(val)
    if gt is not None and not (num > gt):
        raise ValueError(f"SCHEMA_ERROR: {label}.{key} must be > {gt}")
    if ge is not None and not (num >= ge):
        raise ValueError(f"SCHEMA_ERROR: {label}.{key} must be >= {ge}")
    return num


def _opt_float(obj: dict[str, object], key: str, label: str, *, gt: float | None = None, ge: float | None = None) -> float | None:
    if key not in obj or obj[key] is None:
        return None
    return _req_float(obj, key, label, gt=gt, ge=ge)


def _check_keys(obj: dict[str, object], required: set[str], optional: set[str], label: str) -> None:
    keys = set(obj.keys())
    missing = required - keys
    if missing:
        raise ValueError(f"SCHEMA_ERROR: {label} missing keys {sorted(missing)}")
    extra = keys - (required | optional)
    if extra:
        raise ValueError(f"SCHEMA_ERROR: {label} unexpected keys {sorted(extra)}")


def _huber_sum(resids: list[float], delta: float) -> float:
    half_d = 0.5 * delta
    total = 0.0
    for r in resids:
        ar = abs(r)
        total += 0.5 * r * r if ar <= delta else delta * (ar - half_d)
    return total


def _solve_2x2(a00: float, a01: float, a11: float, b0: float, b1: float) -> tuple[float, float] | None:
    det = a00 * a11 - a01 * a01
    if abs(det) <= 1e-30:
        return None
    return (a11 * b0 - a01 * b1) / det, (-a01 * b0 + a00 * b1) / det


def _solve_3x3(mat: list[list[float]], rhs: list[float]) -> list[float] | None:
    aug = [row[:] + [rhs[i]] for i, row in enumerate(mat)]
    for col in range(3):
        piv = max(range(col, 3), key=lambda r: abs(aug[r][col]))
        if abs(aug[piv][col]) <= 1e-30:
            return None
        if piv != col:
            aug[col], aug[piv] = aug[piv], aug[col]
        diag = aug[col][col]
        for r in range(col + 1, 3):
            fac = aug[r][col] / diag
            for c in range(col, 4):
                aug[r][c] -= fac * aug[col][c]
    sol = [0.0, 0.0, 0.0]
    for r in range(2, -1, -1):
        val = aug[r][3]
        for c in range(r + 1, 3):
            val -= aug[r][c] * sol[c]
        sol[r] = val / aug[r][r]
    if not all(math.isfinite(v) for v in sol):
        return None
    return sol


def _fit_const_huber(log_ls: list[float], e_val: float, delta: float) -> tuple[float, float]:
    """Fit beta0 for alpha=0 with fixed E=e_val under Huber loss in log(L) space."""
    shifted = [math.log(max(math.exp(ll) - e_val, 1e-300)) for ll in log_ls]
    beta0 = sum(shifted) / len(shifted)
    for _ in range(12):
        num = 0.0
        den = 0.0
        for ll in log_ls:
            eb = math.exp(max(min(beta0, EXP_CLAMP), -EXP_CLAMP))
            fv = e_val + eb
            if fv <= 0.0 or not math.isfinite(fv):
                return beta0, float("inf")
            r = ll - math.log(fv)
            ar = abs(r)
            w = 1.0 if ar <= delta else delta / ar
            s = eb / fv
            num += w * s * r
            den += w * s * s
        if den <= 1e-30:
            break
        step = num / den
        beta0_new = max(min(beta0 + step, EXP_CLAMP), -EXP_CLAMP)
        if abs(beta0_new - beta0) < 1e-12:
            beta0 = beta0_new
            break
        beta0 = beta0_new
    eb = math.exp(max(min(beta0, EXP_CLAMP), -EXP_CLAMP))
    fv = e_val + eb
    lf = math.log(fv)
    return beta0, _huber_sum([ll - lf for ll in log_ls], delta)


def _eval_resids(log_cs: list[float], log_ls: list[float], e_val: float, beta0: float, alpha: float) -> tuple[list[float], list[float], float] | None:
    resids: list[float] = []
    eb_list: list[float] = []
    for lc, ll in zip(log_cs, log_ls, strict=True):
        eta = beta0 - alpha * lc
        if eta > EXP_CLAMP or eta < -EXP_CLAMP:
            return None
        eb = math.exp(eta)
        fv = e_val + eb
        if fv <= 0.0 or not math.isfinite(fv):
            return None
        resids.append(ll - math.log(fv))
        eb_list.append(eb)
    return resids, eb_list, _huber_sum(resids, 1e300)


def _init_linear_fixed_e(log_cs: list[float], ls: list[float], e_val: float) -> tuple[float, float]:
    n = len(log_cs)
    ys = [math.log(max(lv - e_val, 1e-300)) for lv in ls]
    xm = sum(log_cs) / n
    ym = sum(ys) / n
    sxx = 0.0
    sxy = 0.0
    for xc, yv in zip(log_cs, ys, strict=True):
        dx = xc - xm
        sxx += dx * dx
        sxy += dx * (yv - ym)
    if sxx <= 1e-30:
        return ym, 0.0
    alpha = max(0.0, -sxy / sxx)
    beta0 = ym + alpha * xm
    beta0 = max(min(beta0, EXP_CLAMP), -EXP_CLAMP)
    return beta0, alpha


def _refine_2p(
    log_cs: list[float],
    ls: list[float],
    log_ls: list[float],
    e_val: float,
    delta: float,
    *,
    beta0_init: float | None = None,
    alpha_init: float | None = None,
    max_iter: int = 18,
    check_const: bool = True,
) -> tuple[float, float, float]:
    if beta0_init is None or alpha_init is None:
        beta0, alpha = _init_linear_fixed_e(log_cs, ls, e_val)
    else:
        beta0, alpha = beta0_init, max(0.0, alpha_init)

    cur = _eval_resids(log_cs, log_ls, e_val, beta0, alpha)
    if cur is None:
        beta0, alpha = _init_linear_fixed_e(log_cs, ls, e_val)
        cur = _eval_resids(log_cs, log_ls, e_val, beta0, alpha)
    if cur is None:
        b0, loss0 = _fit_const_huber(log_ls, e_val, delta)
        return b0, 0.0, loss0

    resids, eb_list, _ = cur
    loss = _huber_sum(resids, delta)
    lam = 1e-6

    for _ in range(max_iter):
        a00 = lam
        a01 = 0.0
        a11 = lam
        b0 = 0.0
        b1 = 0.0
        for xc, r, eb in zip(log_cs, resids, eb_list, strict=True):
            ar = abs(r)
            w = 1.0 if ar <= delta else delta / ar
            fv = e_val + eb
            j0 = eb / fv
            j1 = -j0 * xc
            a00 += w * j0 * j0
            a01 += w * j0 * j1
            a11 += w * j1 * j1
            b0 += w * j0 * r
            b1 += w * j1 * r
        sol = _solve_2x2(a00, a01, a11, b0, b1)
        if sol is None:
            break
        db0, da = sol
        if alpha + da < 0.0:
            da = -alpha
            db0 = b0 / a00 if a00 > 1e-30 else 0.0
        nb0 = beta0 + db0
        na = max(0.0, alpha + da)
        trial = _eval_resids(log_cs, log_ls, e_val, nb0, na)
        if trial is not None:
            t_res, t_eb, _ = trial
            t_loss = _huber_sum(t_res, delta)
            if t_loss <= loss:
                d_loss = loss - t_loss
                beta0, alpha = nb0, na
                resids, eb_list, loss = t_res, t_eb, t_loss
                lam = max(lam * 0.25, 1e-12)
                if d_loss <= 1e-15 * max(1.0, loss) and max(abs(db0), abs(da)) <= 1e-11:
                    break
                continue
        lam = min(lam * 10.0, 1e10)
        if lam >= 1e10:
            break

    if check_const or alpha <= 0.01:
        bc, lc_loss = _fit_const_huber(log_ls, e_val, delta)
        if lc_loss < loss:
            return bc, 0.0, lc_loss
    return beta0, alpha, loss


def _refine_3p(
    log_cs: list[float],
    log_ls: list[float],
    e_init: float,
    beta0_init: float,
    alpha_init: float,
    e_min: float,
    e_max: float,
    delta: float,
    *,
    max_iter: int = 30,
) -> tuple[float, float, float, float]:
    e_val = min(max(e_init, e_min), e_max)
    beta0 = max(min(beta0_init, EXP_CLAMP), -EXP_CLAMP)
    alpha = max(0.0, alpha_init)

    cur = _eval_resids(log_cs, log_ls, e_val, beta0, alpha)
    if cur is None:
        return e_val, beta0, alpha, float("inf")
    resids, eb_list, _ = cur
    loss = _huber_sum(resids, delta)
    lam = 1e-6

    for _ in range(max_iter):
        g = [0.0, 0.0, 0.0]
        h = [[lam, 0.0, 0.0], [0.0, lam, 0.0], [0.0, 0.0, lam]]
        for xc, r, eb in zip(log_cs, resids, eb_list, strict=True):
            ar = abs(r)
            w = 1.0 if ar <= delta else delta / ar
            fv = e_val + eb
            je = 1.0 / fv
            jb = eb / fv
            ja = -jb * xc
            jac = (je, jb, ja)
            for p in range(3):
                g[p] += w * jac[p] * r
                for q in range(3):
                    h[p][q] += w * jac[p] * jac[q]
        sol = _solve_3x3(h, g)
        if sol is None:
            break
        de, db0, da = sol
        ne = min(max(e_val + de, e_min), e_max)
        nb0 = beta0 + db0
        na = max(0.0, alpha + da)
        if na == 0.0 and alpha == 0.0:
            break
        trial = _eval_resids(log_cs, log_ls, ne, nb0, na)
        if trial is not None:
            t_res, t_eb, _ = trial
            t_loss = _huber_sum(t_res, delta)
            if t_loss <= loss:
                d_loss = loss - t_loss
                step_sz = max(abs(ne - e_val), abs(nb0 - beta0), abs(na - alpha))
                e_val, beta0, alpha = ne, nb0, na
                resids, eb_list, loss = t_res, t_eb, t_loss
                lam = max(lam * 0.25, 1e-12)
                if d_loss <= 1e-18 * max(1.0, loss) and step_sz <= 1e-12:
                    break
                continue
        lam = min(lam * 10.0, 1e10)
        if lam >= 1e10:
            break

    return e_val, beta0, alpha, loss


def _pack_fit(
    log_cs: list[float],
    log_ls: list[float],
    e_val: float,
    beta0: float,
    alpha: float,
    e_phys: float,
    delta: float,
) -> dict[str, float]:
    if alpha <= 0.0:
        alpha = 0.0
        e_val = e_phys
        beta0, _ = _fit_const_huber(log_ls, e_val, delta)
    a_val = math.exp(beta0)
    resids: list[float] = []
    for lc, ll in zip(log_cs, log_ls, strict=True):
        fv = e_val + math.exp(beta0 - alpha * lc)
        resids.append(ll - math.log(fv))
    max_abs = max(abs(r) for r in resids)
    mse = math.fsum(r * r for r in resids) / len(resids)
    return {
        "E": float(e_val),
        "A": float(a_val),
        "alpha": float(alpha),
        "beta0": float(beta0),
        "max_abs_log_resid": float(max_abs),
        "mse_log_resid": float(mse),
    }


def fit_power_law_huber(
    cs: list[float],
    ls: list[float],
    *,
    e_phys: float = 0.0,
    delta: float = 0.005,
    two_param: bool = False,
    warm_e: float | None = None,
) -> dict[str, float]:
    """Fit L(C) = E + A * C^(-alpha) via Huber IRLS with 1D profile and damped LM polish."""
    if len(cs) != len(ls) or len(cs) < 2:
        raise ValueError("SCHEMA_ERROR: fit_power_law_huber requires equal-length cs and ls with len >= 2")
    if not _is_finite_num(e_phys) or float(e_phys) < 0.0:
        raise ValueError("INVALID_E_PHYS: e_phys must be finite >= 0")
    if not _is_finite_num(delta) or float(delta) <= 0.0:
        raise ValueError("SCHEMA_ERROR: delta must be finite > 0")
    f_cs: list[float] = []
    f_ls: list[float] = []
    for c_val, l_val in zip(cs, ls, strict=True):
        if not _is_finite_num(c_val) or float(c_val) <= 0.0:
            raise ValueError("SCHEMA_ERROR: compute_c values must be finite > 0")
        if not _is_finite_num(l_val) or float(l_val) <= 0.0:
            raise ValueError("SCHEMA_ERROR: loss values must be finite > 0")
        f_cs.append(float(c_val))
        f_ls.append(float(l_val))
    ep = float(e_phys)
    dl = float(delta)
    min_l = min(f_ls)
    e_max = 0.999 * min_l
    if two_param:
        if ep >= min_l:
            raise ValueError("INVALID_E_PHYS: e_phys >= min(L) for two-param fit")
    elif ep >= e_max:
        raise ValueError("INVALID_E_PHYS: e_phys >= 0.999 * min(L)")

    log_cs = [math.log(c) for c in f_cs]
    log_ls = [math.log(lv) for lv in f_ls]

    if two_param:
        b0, al, _ = _refine_2p(log_cs, f_ls, log_ls, ep, dl)
        return _pack_fit(log_cs, log_ls, ep, b0, al, ep, dl)

    # 3-param fit: start with exact 2-param candidate at e_phys
    b0_best, al_best, best_loss = _refine_2p(log_cs, f_ls, log_ls, ep, dl)
    best_e = ep
    span = e_max - ep

    if warm_e is not None and _is_finite_num(warm_e):
        we = min(max(float(warm_e), ep), e_max)
        # Fast warm-start: solve directly from warm_e, then polish via 3x3 LM
        b_w, a_w, l_w = _refine_2p(log_cs, f_ls, log_ls, we, dl, max_iter=8, check_const=False)
        if l_w < best_loss:
            best_e, b0_best, al_best, best_loss = we, b_w, a_w, l_w
        e_lm, b0_lm, al_lm, loss_lm = _refine_3p(
            log_cs, log_ls, we, b_w, a_w, ep, e_max, dl, max_iter=15
        )
        if loss_lm < best_loss:
            best_e, b0_best, al_best, best_loss = e_lm, b0_lm, al_lm, loss_lm
        # Also verify upper boundary e_max if warm_e is already high
        if we > ep + 0.5 * span:
            b_hi, a_hi, l_hi = _refine_2p(log_cs, f_ls, log_ls, e_max, dl, max_iter=8, check_const=False)
            if l_hi < best_loss:
                best_e, b0_best, al_best, best_loss = e_max, b_hi, a_hi, l_hi
                e_lm2, b0_lm2, al_lm2, loss_lm2 = _refine_3p(
                    log_cs, log_ls, e_max, b_hi, a_hi, ep, e_max, dl, max_iter=12
                )
                if loss_lm2 < best_loss:
                    best_e, b0_best, al_best, best_loss = e_lm2, b0_lm2, al_lm2, loss_lm2
    else:
        # Full cold scan: uniform + upper-tail points to resolve near-floor E accurately
        grid: list[float] = [ep + span * (i / 16.0) for i in range(17)]
        for frac in (0.75, 0.85, 0.90, 0.93, 0.95, 0.97, 0.985, 0.995):
            pt = frac * min_l
            if ep < pt < e_max:
                grid.append(pt)
        grid.sort()
        scored: list[tuple[float, float, float, float]] = []
        best_idx = 0
        for idx, ce in enumerate(grid):
            b0, al, ls_val = _refine_2p(log_cs, f_ls, log_ls, ce, dl, max_iter=16)
            scored.append((ls_val, ce, b0, al))
            if ls_val < scored[best_idx][0]:
                best_idx = idx
            if ls_val < best_loss:
                best_e, b0_best, al_best, best_loss = ce, b0, al, ls_val
        # Bracket around best grid point with golden-section search
        lo_e = grid[max(0, best_idx - 1)]
        hi_e = grid[min(len(grid) - 1, best_idx + 1)]
        inv_phi = (math.sqrt(5.0) - 1.0) / 2.0
        if hi_e - lo_e > 1e-12 * max(1.0, min_l):
            c_pt = hi_e - inv_phi * (hi_e - lo_e)
            d_pt = lo_e + inv_phi * (hi_e - lo_e)
            b_c, a_c, f_c = _refine_2p(log_cs, f_ls, log_ls, c_pt, dl, max_iter=12)
            b_d, a_d, f_d = _refine_2p(log_cs, f_ls, log_ls, d_pt, dl, max_iter=12)
            for _ in range(24):
                if hi_e - lo_e <= 1e-10 * max(1.0, min_l):
                    break
                if f_c <= f_d:
                    hi_e = d_pt
                    d_pt, b_d, a_d, f_d = c_pt, b_c, a_c, f_c
                    c_pt = hi_e - inv_phi * (hi_e - lo_e)
                    b_c, a_c, f_c = _refine_2p(log_cs, f_ls, log_ls, c_pt, dl, max_iter=12)
                else:
                    lo_e = c_pt
                    c_pt, b_c, a_c, f_c = d_pt, b_d, a_d, f_d
                    d_pt = lo_e + inv_phi * (hi_e - lo_e)
                    b_d, a_d, f_d = _refine_2p(log_cs, f_ls, log_ls, d_pt, dl, max_iter=12)
            if f_c < best_loss:
                best_e, b0_best, al_best, best_loss = c_pt, b_c, a_c, f_c
            if f_d < best_loss:
                best_e, b0_best, al_best, best_loss = d_pt, b_d, a_d, f_d
        # Quadratic-convergence 3x3 LM polish from best bracket point
        for e_s, b_s, a_s in ((best_e, b0_best, al_best), (scored[best_idx][1], scored[best_idx][2], scored[best_idx][3])):
            e_lm, b0_lm, al_lm, loss_lm = _refine_3p(
                log_cs, log_ls, e_s, b_s, a_s, ep, e_max, dl, max_iter=35
            )
            if loss_lm < best_loss:
                best_e, b0_best, al_best, best_loss = e_lm, b0_lm, al_lm, loss_lm

    return _pack_fit(log_cs, log_ls, best_e, b0_best, al_best, ep, dl)


def predict_power_law(params: dict[str, float], c: float) -> float:
    """Predict L(C) = E + exp(beta0 - alpha * ln(C)) for positive finite C."""
    if not _is_finite_num(c) or float(c) <= 0.0:
        raise ValueError("SCHEMA_ERROR: predict_power_law requires finite c > 0")
    e_val = float(params["E"])
    if "beta0" in params:
        b0 = float(params["beta0"])
    else:
        b0 = math.log(float(params["A"]))
    alpha = float(params["alpha"])
    eta = b0 - alpha * math.log(float(c))
    if eta > EXP_CLAMP:
        raise ValueError("INTERNAL_ERROR: power-law prediction overflow")
    return e_val + (0.0 if eta < -EXP_CLAMP else math.exp(eta))


def _validate_scaling_tournament(contract: dict[str, object], schemas: dict[str, object]) -> dict[str, object]:
    st = contract.get("scaling_tournament")
    if not isinstance(st, dict):
        raise ValueError("SCHEMA_ERROR: contract.scaling_tournament is required and must be an object")  # noqa: TRY004
    req_keys = set(schemas["contract_scaling_tournament_required_keys"])  # type: ignore[arg-type]
    opt_keys = set(schemas["contract_scaling_tournament_optional_keys"])  # type: ignore[arg-type]
    _check_keys(st, req_keys, opt_keys, "contract.scaling_tournament")

    allow = schemas["allowlists"]  # type: ignore[index]
    consts = schemas["constants"]  # type: ignore[index]

    budget_regime = _req_nonempty_str(st, "budget_regime", "scaling_tournament")
    if budget_regime not in allow["budget_regimes"]:  # type: ignore[operator]
        raise ValueError(f"SCHEMA_ERROR: invalid budget_regime '{budget_regime}'")
    ladder_mode = _req_nonempty_str(st, "ladder_mode", "scaling_tournament")
    if ladder_mode not in allow["ladder_modes"]:  # type: ignore[operator]
        raise ValueError(f"SCHEMA_ERROR: invalid ladder_mode '{ladder_mode}'")
    fit_policy = _req_nonempty_str(st, "fit_policy", "scaling_tournament")
    if fit_policy not in allow["fit_policies"]:  # type: ignore[operator]
        raise ValueError(f"SCHEMA_ERROR: invalid fit_policy '{fit_policy}'")
    compute_axis = _req_nonempty_str(st, "compute_axis", "scaling_tournament")
    if compute_axis not in allow["compute_axes"]:  # type: ignore[operator]
        raise ValueError(f"SCHEMA_ERROR: invalid compute_axis '{compute_axis}'")

    c_full = _req_float(st, "c_full_gpu_hours", "scaling_tournament", gt=0.0)
    raw_pb = st["program_budget_gpu_hours"]
    if budget_regime == "single_run":
        if raw_pb is not None:
            raise ValueError("SCHEMA_ERROR: program_budget_gpu_hours must be null under single_run")
        program_budget: float | None = None
    else:
        if not _is_finite_num(raw_pb):
            raise ValueError("SCHEMA_ERROR: program_budget_gpu_hours must be finite under program_budget")
        program_budget = float(raw_pb)
        min_pb = float(consts["program_budget_min_c_full_mult"]) * c_full  # type: ignore[index]
        if program_budget + 1e-9 < min_pb:
            raise ValueError(f"SCHEMA_ERROR: program_budget_gpu_hours must be >= {min_pb}")

    c_target = _req_float(st, "c_target", "scaling_tournament", gt=0.0)
    if compute_axis == "gpu_hours" and not math.isclose(c_target, c_full, rel_tol=1e-9, abs_tol=1e-12):
        raise ValueError("SCHEMA_ERROR: c_target must equal c_full_gpu_hours when compute_axis == 'gpu_hours'")

    cap = _req_float(st, "search_budget_cap_gpu_hours", "scaling_tournament", gt=0.0)
    if budget_regime == "single_run":
        max_cap = float(consts["single_run_cap_frac_max"]) * c_full  # type: ignore[index]
    else:
        max_cap = min(
            float(consts["program_budget_cap_frac_max"]) * float(program_budget),  # type: ignore[index,arg-type]
            float(consts["program_budget_c_full_mult_max"]) * c_full,  # type: ignore[index]
        )
    if cap > max_cap + 1e-9:
        raise ValueError(f"SCHEMA_ERROR: search_budget_cap_gpu_hours ({cap}) exceeds regime cap ({max_cap})")

    val_size = _req_int(st, "val_size", "scaling_tournament", min_val=1)
    val_manifest_sha = _req_sha256(st, "val_manifest_sha256", "scaling_tournament")
    evaluator_sha = _req_sha256(st, "evaluator_sha256", "scaling_tournament")
    eval_protocol_id = _req_nonempty_str(st, "eval_protocol_id", "scaling_tournament")
    metric_name = _req_nonempty_str(st, "metric_name", "scaling_tournament")
    gpu_sku = _req_nonempty_str(st, "gpu_sku", "scaling_tournament")
    precision = _req_nonempty_str(st, "precision", "scaling_tournament")
    hp_trials = _req_int(st, "hp_trials_per_arch", "scaling_tournament", min_val=1)
    delta_prac = _req_float(st, "delta_prac", "scaling_tournament", ge=0.0)
    e_phys = _req_float(st, "e_phys", "scaling_tournament", ge=0.0)

    raw_plan = st["seed_plan"]
    if not isinstance(raw_plan, dict) or len(raw_plan) < 2:
        raise ValueError("SCHEMA_ERROR: seed_plan must be an object with >= 2 architectures")
    seed_plan: dict[str, dict[str, object]] = {}
    for arch_id, entry in raw_plan.items():
        if not isinstance(arch_id, str) or not arch_id.strip():
            raise ValueError("SCHEMA_ERROR: seed_plan arch_id must be a non-empty string")
        if not isinstance(entry, dict):
            raise ValueError(f"SCHEMA_ERROR: seed_plan[{arch_id}] must be an object")  # noqa: TRY004
        _check_keys(entry, {"family", "rungs"}, set(), f"seed_plan[{arch_id}]")
        family = _req_nonempty_str(entry, "family", f"seed_plan[{arch_id}]")
        raw_rungs = entry["rungs"]
        if not isinstance(raw_rungs, dict) or not raw_rungs:
            raise ValueError(f"SCHEMA_ERROR: seed_plan[{arch_id}].rungs must be a non-empty object")
        rungs_out: dict[str, list[int]] = {}
        for rung_id, seeds in raw_rungs.items():
            if not isinstance(rung_id, str) or not rung_id.strip():
                raise ValueError(f"SCHEMA_ERROR: seed_plan[{arch_id}] rung_id must be a non-empty string")
            if not isinstance(seeds, list) or not seeds:
                raise ValueError(f"SCHEMA_ERROR: seed_plan[{arch_id}].rungs[{rung_id}] must be non-empty list")
            seen_seeds: set[int] = set()
            clean_seeds: list[int] = []
            for s in seeds:
                if type(s) is not int:
                    raise ValueError(f"SCHEMA_ERROR: seed_plan[{arch_id}].rungs[{rung_id}] seed must be int")
                if s in seen_seeds:
                    raise ValueError(f"SCHEMA_ERROR: duplicate seed {s} in seed_plan[{arch_id}].rungs[{rung_id}]")
                seen_seeds.add(s)
                clean_seeds.append(s)
            rungs_out[rung_id] = clean_seeds
        seed_plan[arch_id] = {"family": family, "rungs": rungs_out}

    max_cpu = _opt_float(st, "max_cpu_hours", "scaling_tournament", ge=0.0)
    raw_pfd = st.get("preserve_family_diversity", True)
    if type(raw_pfd) is not bool:
        raise ValueError("SCHEMA_ERROR: preserve_family_diversity must be bool")
    if "min_distinct_families" not in st or st["min_distinct_families"] is None:
        min_fams = 2
    else:
        min_fams = _req_int(st, "min_distinct_families", "scaling_tournament", min_val=1)
    raw_ic = st.get("initial_candidates")
    if raw_ic is None:
        initial_candidates: int | None = None
    elif type(raw_ic) is int and raw_ic >= 2:
        initial_candidates = raw_ic
    else:
        raise ValueError("SCHEMA_ERROR: initial_candidates must be null or int >= 2")

    return {
        "budget_regime": budget_regime,
        "ladder_mode": ladder_mode,
        "fit_policy": fit_policy,
        "compute_axis": compute_axis,
        "c_full_gpu_hours": c_full,
        "program_budget_gpu_hours": program_budget,
        "c_target": c_target,
        "search_budget_cap_gpu_hours": cap,
        "val_size": val_size,
        "val_manifest_sha256": val_manifest_sha,
        "evaluator_sha256": evaluator_sha,
        "eval_protocol_id": eval_protocol_id,
        "metric_name": metric_name,
        "gpu_sku": gpu_sku,
        "precision": precision,
        "hp_trials_per_arch": hp_trials,
        "delta_prac": delta_prac,
        "e_phys": e_phys,
        "seed_plan": seed_plan,
        "max_cpu_hours": max_cpu,
        "preserve_family_diversity": raw_pfd,
        "min_distinct_families": min_fams,
        "initial_candidates": initial_candidates,
    }


def _validate_and_pair_ledger(
    rows: list[dict[str, object]],
    st: dict[str, object],
    schemas: dict[str, object],
) -> tuple[
    dict[tuple[str, str, int], dict[str, object]],
    dict[tuple[str, str, int], dict[str, object]],
    list[dict[str, object]],
    dict[str, list[tuple[str, float, list[int]]]],
]:
    rec_schemas = schemas["ledger_record_schemas"]  # type: ignore[index]
    run_statuses = set(schemas["allowlists"]["run_statuses"])  # type: ignore[index]
    seed_plan: dict[str, dict[str, object]] = st["seed_plan"]  # type: ignore[assignment]

    expected: set[tuple[str, str, int]] = set()
    for arch_id, info in seed_plan.items():
        rungs_map: dict[str, list[int]] = info["rungs"]  # type: ignore[assignment]
        for rung_id, seeds in rungs_map.items():
            for s in seeds:
                expected.add((arch_id, rung_id, s))

    launches: dict[tuple[str, str, int], dict[str, object]] = {}
    results: dict[tuple[str, str, int], dict[str, object]] = {}
    overheads: list[dict[str, object]] = []

    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"SCHEMA_ERROR: ledger row {idx} must be an object")  # noqa: TRY004
        rtype = row.get("record_type")
        if rtype not in rec_schemas:  # type: ignore[operator]
            raise ValueError(f"SCHEMA_ERROR: ledger row {idx} has invalid record_type {rtype!r}")
        spec = rec_schemas[rtype]  # type: ignore[index]
        _check_keys(row, set(spec["required_keys"]), set(spec["optional_keys"]), f"row[{idx}]({rtype})")

        if rtype == "LAUNCH":
            csha = _req_sha256(row, "contract_sha256", f"LAUNCH[{idx}]")
            arch_id = _req_nonempty_str(row, "arch_id", f"LAUNCH[{idx}]")
            family = _req_nonempty_str(row, "family", f"LAUNCH[{idx}]")
            rung_id = _req_nonempty_str(row, "rung_id", f"LAUNCH[{idx}]")
            seed = row["seed"]
            if type(seed) is not int:
                raise ValueError(f"SCHEMA_ERROR: LAUNCH[{idx}].seed must be int")
            compute_c = _req_float(row, "compute_c", f"LAUNCH[{idx}]", gt=0.0)
            key = (arch_id, rung_id, seed)
            if key in launches:
                raise ValueError(f"DUPLICATE_RUN_RECORD: duplicate LAUNCH for {key}")
            if key not in expected:
                raise ValueError(f"UNREGISTERED_LAUNCH_SEED: unexpected LAUNCH for {key}")
            if family != seed_plan[arch_id]["family"]:
                raise ValueError(f"SCHEMA_ERROR: LAUNCH[{idx}].family mismatch for {arch_id}")
            launches[key] = {
                "contract_sha256": csha,
                "arch_id": arch_id,
                "family": family,
                "rung_id": rung_id,
                "seed": seed,
                "compute_c": compute_c,
            }
        elif rtype == "RESULT":
            arch_id = _req_nonempty_str(row, "arch_id", f"RESULT[{idx}]")
            rung_id = _req_nonempty_str(row, "rung_id", f"RESULT[{idx}]")
            seed = row["seed"]
            if type(seed) is not int:
                raise ValueError(f"SCHEMA_ERROR: RESULT[{idx}].seed must be int")
            status = _req_nonempty_str(row, "status", f"RESULT[{idx}]")
            if status not in run_statuses:
                raise ValueError(f"SCHEMA_ERROR: RESULT[{idx}].status invalid: {status!r}")
            nf_steps = _req_int(row, "nonfinite_steps", f"RESULT[{idx}]", min_val=0)
            compute_c = _req_float(row, "compute_c", f"RESULT[{idx}]", gt=0.0)
            metric_name = _req_nonempty_str(row, "metric_name", f"RESULT[{idx}]")
            raw_mv = row["metric_value"]
            if status == "ok":
                if not _is_finite_num(raw_mv) or float(raw_mv) <= 0.0:
                    raise ValueError(f"SCHEMA_ERROR: RESULT[{idx}].metric_value must be finite > 0 when status=='ok'")
                metric_value: float | None = float(raw_mv)
            else:
                if raw_mv is None:
                    metric_value = None
                elif _is_finite_num(raw_mv):
                    metric_value = float(raw_mv)
                else:
                    raise ValueError(f"SCHEMA_ERROR: RESULT[{idx}].metric_value must be null or finite")
            scheduler_type = _req_nonempty_str(row, "scheduler_type", f"RESULT[{idx}]")
            peak_lr = _req_float(row, "peak_lr", f"RESULT[{idx}]", gt=0.0)
            lr_at_eval = _req_float(row, "lr_at_eval", f"RESULT[{idx}]", ge=0.0)
            total_steps = _req_int(row, "total_steps", f"RESULT[{idx}]", min_val=1)
            decay_steps = _req_int(row, "decay_steps", f"RESULT[{idx}]", min_val=0)
            if decay_steps > total_steps:
                raise ValueError(f"SCHEMA_ERROR: RESULT[{idx}].decay_steps > total_steps")
            eval_step = _req_int(row, "eval_step", f"RESULT[{idx}]", min_val=0)
            cooled_final_step = _req_int(row, "cooled_final_step", f"RESULT[{idx}]", min_val=1)
            selection_rule = _req_nonempty_str(row, "selection_rule", f"RESULT[{idx}]")
            eval_split = _req_nonempty_str(row, "eval_split", f"RESULT[{idx}]")
            n_eval = _req_int(row, "n_eval", f"RESULT[{idx}]", min_val=1)
            val_manifest_sha = _req_sha256(row, "val_manifest_sha256", f"RESULT[{idx}]")
            evaluator_sha = _req_sha256(row, "evaluator_sha256", f"RESULT[{idx}]")
            eval_protocol_id = _req_nonempty_str(row, "eval_protocol_id", f"RESULT[{idx}]")
            gpu_sku = _req_nonempty_str(row, "gpu_sku", f"RESULT[{idx}]")
            precision = _req_nonempty_str(row, "precision", f"RESULT[{idx}]")
            hp_trials = _req_int(row, "hp_trials", f"RESULT[{idx}]", min_val=1)
            inc_train = _req_float(row, "incremental_train_gpu_hours", f"RESULT[{idx}]", ge=0.0)
            eval_gpu = _req_float(row, "eval_gpu_hours", f"RESULT[{idx}]", ge=0.0)
            cpu_h = _opt_float(row, "cpu_hours", f"RESULT[{idx}]", ge=0.0)
            throughput = _opt_float(row, "throughput_samples_per_sec", f"RESULT[{idx}]", gt=0.0)
            raw_cp = row.get("canary_pass")
            if raw_cp is not None and type(raw_cp) is not bool:
                raise ValueError(f"SCHEMA_ERROR: RESULT[{idx}].canary_pass must be bool or null")
            key = (arch_id, rung_id, seed)
            if key in results:
                raise ValueError(f"DUPLICATE_RUN_RECORD: duplicate RESULT for {key}")
            if key not in expected:
                raise ValueError(f"UNREGISTERED_RESULT_SEED: unexpected RESULT for {key}")
            results[key] = {
                "arch_id": arch_id,
                "rung_id": rung_id,
                "seed": seed,
                "status": status,
                "nonfinite_steps": nf_steps,
                "compute_c": compute_c,
                "metric_name": metric_name,
                "metric_value": metric_value,
                "scheduler_type": scheduler_type,
                "peak_lr": peak_lr,
                "lr_at_eval": lr_at_eval,
                "total_steps": total_steps,
                "decay_steps": decay_steps,
                "eval_step": eval_step,
                "cooled_final_step": cooled_final_step,
                "selection_rule": selection_rule,
                "eval_split": eval_split,
                "n_eval": n_eval,
                "val_manifest_sha256": val_manifest_sha,
                "evaluator_sha256": evaluator_sha,
                "eval_protocol_id": eval_protocol_id,
                "gpu_sku": gpu_sku,
                "precision": precision,
                "hp_trials": hp_trials,
                "incremental_train_gpu_hours": inc_train,
                "eval_gpu_hours": eval_gpu,
                "cpu_hours": cpu_h,
                "throughput_samples_per_sec": throughput,
                "canary_pass": raw_cp,
            }
        else:
            stage = _req_nonempty_str(row, "stage", f"OVERHEAD[{idx}]")
            inc_train = _req_float(row, "incremental_train_gpu_hours", f"OVERHEAD[{idx}]", ge=0.0)
            eval_gpu = _req_float(row, "eval_gpu_hours", f"OVERHEAD[{idx}]", ge=0.0)
            cpu_h = _opt_float(row, "cpu_hours", f"OVERHEAD[{idx}]", ge=0.0)
            overheads.append(
                {
                    "stage": stage,
                    "incremental_train_gpu_hours": inc_train,
                    "eval_gpu_hours": eval_gpu,
                    "cpu_hours": cpu_h,
                }
            )

    missing_l = sorted(expected - set(launches.keys()))
    if missing_l:
        raise ValueError(f"MISSING_LAUNCHED_SEED: missing LAUNCH for {missing_l[0]}")
    missing_r = sorted(expected - set(results.keys()))
    if missing_r:
        raise ValueError(f"MISSING_LAUNCHED_SEED: missing RESULT for {missing_r[0]}")

    for key in sorted(expected):
        lc = float(launches[key]["compute_c"])
        rc = float(results[key]["compute_c"])
        if not math.isclose(lc, rc, rel_tol=1e-9, abs_tol=1e-12):
            raise ValueError(f"SCHEMA_ERROR: compute_c mismatch between LAUNCH and RESULT for {key}")

    arch_rungs_sorted: dict[str, list[tuple[str, float, list[int]]]] = {}
    max_c_obs = 0.0
    for arch_id in sorted(seed_plan.keys()):
        rungs_map = seed_plan[arch_id]["rungs"]  # type: ignore[assignment]
        rung_entries: list[tuple[str, float, list[int]]] = []
        seen_cs: list[float] = []
        for rung_id, seeds in rungs_map.items():
            c0 = float(launches[(arch_id, rung_id, seeds[0])]["compute_c"])
            for s in seeds[1:]:
                cs_val = float(launches[(arch_id, rung_id, s)]["compute_c"])
                if not math.isclose(c0, cs_val, rel_tol=1e-9, abs_tol=1e-12):
                    raise ValueError(f"SCHEMA_ERROR: mismatched compute_c across seeds for {arch_id}/{rung_id}")
            for prev_c in seen_cs:
                if math.isclose(prev_c, c0, rel_tol=1e-9, abs_tol=1e-12):
                    raise ValueError(f"SCHEMA_ERROR: duplicate compute_c {c0} across rungs of {arch_id}")
            seen_cs.append(c0)
            rung_entries.append((rung_id, c0, list(seeds)))
        rung_entries.sort(key=lambda item: item[1])
        arch_rungs_sorted[arch_id] = rung_entries
        max_c_obs = max(max_c_obs, rung_entries[-1][1])

    c_target = float(st["c_target"])
    if c_target < max_c_obs - 1e-9:
        raise ValueError(f"SCHEMA_ERROR: c_target ({c_target}) < max observed compute_c ({max_c_obs})")

    return launches, results, overheads, arch_rungs_sorted


def _quantile_indices(alpha_two_sided: float, n_boot: int) -> tuple[int, int]:
    lo_idx = math.floor((alpha_two_sided / 2.0) * n_boot)
    hi_idx = min(n_boot - 1, math.ceil((1.0 - alpha_two_sided / 2.0) * n_boot) - 1)
    return max(0, min(lo_idx, n_boot - 1)), max(0, min(hi_idx, n_boot - 1))


def _check_overfit(z_bars: list[float], s_counts: list[int], sigma_seed: float, floor: float) -> bool:
    if len(z_bars) < 2:
        return False
    for k in range(1, len(z_bars)):
        thresh = max(floor, 2.0 * sigma_seed * math.sqrt(1.0 / s_counts[k] + 1.0 / s_counts[k - 1]))
        if z_bars[k] - z_bars[k - 1] > thresh:
            return True
    return (z_bars[-1] - min(z_bars[:-1])) > floor


def evaluate_ladder(
    contract: dict[str, object],
    contract_sha256: str,
    rows: list[dict[str, object]],
    schemas: dict[str, object],
    *,
    seed: int = 42,
    n_boot: int = 2000,
) -> tuple[int, dict[str, object]]:
    """Validate and evaluate a scaling tournament ladder against a locked contract."""
    consts = schemas["constants"]  # type: ignore[index]
    allow = schemas["allowlists"]  # type: ignore[index]
    req_seed = int(consts["required_seed"])  # type: ignore[index]
    min_boot = int(consts["min_n_boot"])  # type: ignore[index]
    if type(seed) is not int or seed != req_seed:
        raise ValueError(f"SCHEMA_ERROR: seed must equal {req_seed}")
    if type(n_boot) is not int or n_boot < min_boot:
        raise ValueError(f"SCHEMA_ERROR: n_boot must be int >= {min_boot}")
    if not isinstance(contract_sha256, str) or SHA256_HEX_RE.fullmatch(contract_sha256) is None:
        raise ValueError("SCHEMA_ERROR: contract_sha256 must be 64-hex")

    st = _validate_scaling_tournament(contract, schemas)
    launches, results, overheads, arch_rungs_sorted = _validate_and_pair_ledger(rows, st, schemas)

    seed_plan: dict[str, dict[str, object]] = st["seed_plan"]  # type: ignore[assignment]
    arch_ids = sorted(seed_plan.keys())
    budget_regime = str(st["budget_regime"])
    ladder_mode = str(st["ladder_mode"])
    fit_policy = str(st["fit_policy"])
    compute_axis = str(st["compute_axis"])
    c_full = float(st["c_full_gpu_hours"])
    c_target = float(st["c_target"])
    cap = float(st["search_budget_cap_gpu_hours"])
    delta_prac = float(st["delta_prac"])
    e_phys = float(st["e_phys"])
    alpha_level = float(consts["alpha"])  # type: ignore[index]
    p_best_max = float(consts["p_best_elim_max"])  # type: ignore[index]

    # Collect ALL hard exit-1 gates
    gate_codes: set[str] = set()
    instability_archs: set[str] = set()
    allowed_metrics = set(allow["allowed_continuous_metrics"])  # type: ignore[index]
    banned_metrics = set(allow["banned_discrete_metrics"])  # type: ignore[index]
    allowed_schedulers = set(allow["schedulers"])  # type: ignore[index]
    wsd_schedulers = set(allow["wsd_schedulers"])  # type: ignore[index]

    contract_metric = str(st["metric_name"])
    if contract_metric in banned_metrics:
        gate_codes.add("DISCRETE_METRIC_FORBIDDEN")
    elif contract_metric not in allowed_metrics:
        gate_codes.add("DISALLOWED_METRIC")

    for lrow in launches.values():
        if lrow["contract_sha256"] != contract_sha256:
            gate_codes.add("CONTRACT_SHA_MISMATCH")

    lr_ratio_max = float(consts["lr_ratio_max"])  # type: ignore[index]
    wsd_min = float(consts["wsd_decay_frac_min"])  # type: ignore[index]
    wsd_max = float(consts["wsd_decay_frac_max"])  # type: ignore[index]
    fh_min = float(consts["full_horizon_decay_frac_min"])  # type: ignore[index]
    wsd_tol = float(consts["wsd_cost_tol_frac"])  # type: ignore[index]

    for rrow in results.values():
        aid = str(rrow["arch_id"])
        if rrow["status"] in {"diverged", "oom", "nan"} or int(rrow["nonfinite_steps"]) > 0:
            gate_codes.add("SCALE_INSTABILITY_BLOCKED")
            instability_archs.add(aid)
        sched = str(rrow["scheduler_type"])
        if sched not in allowed_schedulers or (ladder_mode == "fixed_N_epoch_ladder" and sched not in wsd_schedulers):
            gate_codes.add("DISALLOWED_SCHEDULER")
        if float(rrow["lr_at_eval"]) / float(rrow["peak_lr"]) > lr_ratio_max + 1e-12:
            gate_codes.add("UNCOOLED_CHECKPOINT_FORBIDDEN")
        df = int(rrow["decay_steps"]) / int(rrow["total_steps"])
        if (sched in wsd_schedulers and not (wsd_min - 1e-12 <= df <= wsd_max + 1e-12)) or (
            sched == "linear_d2z" and df < fh_min - 1e-12
        ):
            gate_codes.add("INVALID_COOLDOWN_FRAC")
        if (
            int(rrow["cooled_final_step"]) != int(rrow["total_steps"])
            or int(rrow["eval_step"]) != int(rrow["cooled_final_step"])
            or rrow["selection_rule"] != "final_cooled"
        ):
            gate_codes.add("BEST_CKPT_CHERRY_PICK_FORBIDDEN")
        if rrow["eval_split"] != "val_main":
            gate_codes.add("INVALID_EVAL_SPLIT")
        if int(rrow["n_eval"]) != int(st["val_size"]):
            gate_codes.add("EVAL_DENOMINATOR_MISMATCH")
        if rrow["val_manifest_sha256"] != st["val_manifest_sha256"]:
            gate_codes.add("VAL_MANIFEST_MISMATCH")
        if rrow["evaluator_sha256"] != st["evaluator_sha256"] or rrow["eval_protocol_id"] != st["eval_protocol_id"]:
            gate_codes.add("INCOMPARABLE_EVAL_PROTOCOL")
        rm = str(rrow["metric_name"])
        if rm in banned_metrics:
            gate_codes.add("DISCRETE_METRIC_FORBIDDEN")
        elif rm not in allowed_metrics or rm != contract_metric:
            gate_codes.add("DISALLOWED_METRIC")
        if rrow["gpu_sku"] != st["gpu_sku"]:
            gate_codes.add("HARDWARE_SKU_MISMATCH")
        if rrow["precision"] != st["precision"]:
            gate_codes.add("PRECISION_MISMATCH")
        if int(rrow["hp_trials"]) != int(st["hp_trials_per_arch"]):
            gate_codes.add("UNEQUAL_HP_TRIALS")

    # Budget accounting
    train_gpu = math.fsum(
        [float(r["incremental_train_gpu_hours"]) for r in results.values()]
        + [float(o["incremental_train_gpu_hours"]) for o in overheads]
    )
    eval_gpu = math.fsum(
        [float(r["eval_gpu_hours"]) for r in results.values()]
        + [float(o["eval_gpu_hours"]) for o in overheads]
    )
    total_search = math.fsum([train_gpu, eval_gpu])
    cpu_hours = math.fsum(
        [float(r["cpu_hours"]) for r in results.values() if r["cpu_hours"] is not None]
        + [float(o["cpu_hours"]) for o in overheads if o["cpu_hours"] is not None]
    )
    budget_obj = {
        "train_gpu_hours": train_gpu,
        "eval_gpu_hours": eval_gpu,
        "total_search_gpu_hours": total_search,
        "cap_gpu_hours": cap,
        "cpu_hours": cpu_hours,
    }
    if total_search > cap + 1e-9:
        gate_codes.add("BUDGET_CAP_EXCEEDED")
    if eval_gpu > float(consts["eval_subcap_frac_max"]) * total_search + 1e-9:  # type: ignore[index]
        gate_codes.add("EVAL_SUBCAP_EXCEEDED")
    if st["max_cpu_hours"] is not None and cpu_hours > float(st["max_cpu_hours"]) + 1e-9:
        gate_codes.add("CPU_BUDGET_EXCEEDED")

    # WSD cost checks
    if compute_axis == "gpu_hours":
        if ladder_mode == "fixed_N_epoch_ladder":
            for aid in arch_ids:
                rungs = arch_rungs_sorted[aid]
                seeds_all: set[int] = set()
                for _, _, s_list in rungs:
                    seeds_all.update(s_list)
                for s in sorted(seeds_all):
                    seq = [results[(aid, rid, s)] for rid, _, s_list in rungs if s in s_list]
                    if not seq:
                        continue
                    c_max_s = float(seq[-1]["compute_c"])
                    f_max_s = int(seq[-1]["decay_steps"]) / int(seq[-1]["total_steps"])
                    sum_fk_ck = math.fsum(
                        (int(rr["decay_steps"]) / int(rr["total_steps"])) * float(rr["compute_c"]) for rr in seq
                    )
                    req_cost = wsd_tol * ((1.0 - f_max_s) * c_max_s + sum_fk_ck)
                    actual_cost = math.fsum(float(rr["incremental_train_gpu_hours"]) for rr in seq)
                    if actual_cost + 1e-9 < req_cost:
                        gate_codes.add("WSD_COST_UNDERREPORTED")
        else:
            for rrow in results.values():
                if float(rrow["incremental_train_gpu_hours"]) + 1e-9 < wsd_tol * float(rrow["compute_c"]):
                    gate_codes.add("WSD_COST_UNDERREPORTED")
    else:
        for rrow in results.values():
            if rrow["status"] == "ok" and float(rrow["incremental_train_gpu_hours"]) <= 0.0:
                gate_codes.add("WSD_COST_UNDERREPORTED")

    # Regime x policy dispatch
    n_rungs_map = {aid: len(arch_rungs_sorted[aid]) for aid in arch_ids}
    c_max_map = {aid: arch_rungs_sorted[aid][-1][1] for aid in arch_ids}
    use_max_proxy = False
    fit_policy_used = fit_policy
    arch_tier: dict[str, str] = {}
    extrap_ratio: float | None = None

    if budget_regime == "single_run":
        if fit_policy in {"3param_ladder", "ci_union_4pt"}:
            gate_codes.add("SINGLE_RUN_3PARAM_FORBIDDEN")
        else:
            use_max_proxy = True
            fit_policy_used = "max_proxy"
    elif fit_policy == "max_proxy":
        use_max_proxy = True
        fit_policy_used = "max_proxy"
    else:
        min_c_max = min(c_max_map.values())
        extrap_ratio = c_target / min_c_max
        if extrap_ratio > float(consts["extrap_hard_max"]) + 1e-12:  # type: ignore[index]
            gate_codes.add("EXTRAPOLATION_RATIO_EXCEEDED")
        if fit_policy == "3param_ladder":
            if any(n_rungs_map[a] < 5 for a in arch_ids):
                gate_codes.add("INSUFFICIENT_POINTS_FOR_3PARAM")
            arch_tier = {a: "3param_ladder" for a in arch_ids}
            fit_policy_used = "3param_ladder"
        elif fit_policy == "ci_union_4pt":
            if any(n_rungs_map[a] < 4 for a in arch_ids):
                gate_codes.add("INSUFFICIENT_POINTS_FOR_3PARAM")
            arch_tier = {a: "ci_union_4pt" for a in arch_ids}
            fit_policy_used = "ci_union_4pt"
        else:
            if any(n_rungs_map[a] < 3 for a in arch_ids):
                gate_codes.add("INSUFFICIENT_LADDER_POINTS")
                fit_policy_used = "2param_advisory" if all(n_rungs_map[a] < 4 for a in arch_ids) else "auto_mixed"
            else:
                for a in arch_ids:
                    if n_rungs_map[a] == 3:
                        arch_tier[a] = "2param_advisory"
                    elif n_rungs_map[a] == 4:
                        arch_tier[a] = "ci_union_4pt"
                    else:
                        arch_tier[a] = "3param_ladder"
                uniq_tiers = set(arch_tier.values())
                fit_policy_used = next(iter(uniq_tiers)) if len(uniq_tiers) == 1 else "auto_mixed"

    if use_max_proxy:
        ref_c = c_max_map[arch_ids[0]]
        if any(not math.isclose(c_max_map[a], ref_c, rel_tol=1e-9, abs_tol=1e-12) for a in arch_ids[1:]):
            gate_codes.add("INCOMPARABLE_MAX_PROXY_C")

    e_max_frac = float(consts["e_max_frac"])  # type: ignore[index]
    if budget_regime == "program_budget" and fit_policy != "max_proxy":
        min_l_bar_pre = float("inf")
        for aid in arch_ids:
            for rid, _c_val, seeds in arch_rungs_sorted[aid]:
                vals = [
                    float(results[(aid, rid, s)]["metric_value"])
                    for s in seeds
                    if results[(aid, rid, s)]["status"] == "ok"
                    and results[(aid, rid, s)]["metric_value"] is not None
                    and float(results[(aid, rid, s)]["metric_value"]) > 0.0
                ]
                if vals:
                    zb_pre = math.fsum(math.log(v) for v in vals) / len(vals)
                    min_l_bar_pre = min(min_l_bar_pre, math.exp(zb_pre))
        if math.isfinite(min_l_bar_pre) and e_phys >= e_max_frac * min_l_bar_pre:
            raise ValueError(f"INVALID_E_PHYS: e_phys ({e_phys}) >= {e_max_frac} * min(L_bar) ({min_l_bar_pre})")

    if gate_codes:
        per_arch_fail: dict[str, dict[str, object]] = {}
        for aid in arch_ids:
            per_arch_fail[aid] = {
                "family": str(seed_plan[aid]["family"]),
                "verdict": "SCALE_INSTABILITY_BLOCKED" if aid in instability_archs else "INCONCLUSIVE",
                "n_rungs": n_rungs_map[aid],
                "fit_params": None,
                "l_hat_target": None,
                "l_max_obs": None,
                "err_llo": None,
                "p_best": None,
                "delta_vs_leader_ci": None,
                "flags": ["SCALE_INSTABILITY_BLOCKED"] if aid in instability_archs else [],
            }
        return 1, {
            "schema": "scaling_verdict_v1",
            "exit_code": 1,
            "verdict": "GATE_FAIL",
            "leader": None,
            "codes": sorted(gate_codes),
            "warnings": [],
            "seed": seed,
            "n_boot": n_boot,
            "budget_regime": budget_regime,
            "fit_policy_used": fit_policy_used,
            "extrap_ratio": None if use_max_proxy else extrap_ratio,
            "budget": budget_obj,
            "per_arch": per_arch_fail,
            "r3_forecast_band": None,
        }

    # Aggregate rung statistics (all status == "ok" and metric_value > 0 guaranteed)
    cs_map: dict[str, list[float]] = {}
    z_bars_map: dict[str, list[float]] = {}
    l_bars_map: dict[str, list[float]] = {}
    s_counts_map: dict[str, list[int]] = {}
    nu_map: dict[str, int] = {}
    ss_map: dict[str, float] = {}
    var_seed_map: dict[str, float] = {}
    sigma_seed_map: dict[str, float] = {}
    min_l_bar_all = float("inf")

    for aid in arch_ids:
        cs_a: list[float] = []
        zb_a: list[float] = []
        lb_a: list[float] = []
        sc_a: list[int] = []
        nu_a = 0
        ss_a = 0.0
        for rid, c_val, seeds in arch_rungs_sorted[aid]:
            vals = [float(results[(aid, rid, s)]["metric_value"]) for s in seeds]
            zs = [math.log(v) for v in vals]
            zb = math.fsum(zs) / len(zs)
            lb = math.exp(zb)
            cs_a.append(c_val)
            zb_a.append(zb)
            lb_a.append(lb)
            sc_a.append(len(zs))
            min_l_bar_all = min(min_l_bar_all, lb)
            if len(zs) >= 2:
                nu_a += len(zs) - 1
                ss_a += math.fsum((z - zb) ** 2 for z in zs)
        cs_map[aid] = cs_a
        z_bars_map[aid] = zb_a
        l_bars_map[aid] = lb_a
        s_counts_map[aid] = sc_a
        nu_map[aid] = nu_a
        ss_map[aid] = ss_a
        var_a = ss_a / nu_a if nu_a > 0 else 0.0
        var_seed_map[aid] = var_a
        sigma_seed_map[aid] = math.sqrt(var_a)

    # Homoscedastic variance pooling
    pos = [a for a in arch_ids if nu_map[a] > 0]
    nu_eff = dict(nu_map)
    var_eff = dict(var_seed_map)
    pool_nu_thr = int(consts["pool_nu_threshold"])  # type: ignore[index]
    pool_ratio_max = float(consts["homoscedastic_var_ratio_max"])  # type: ignore[index]
    pool_floor_frac = float(consts["pool_var_floor_frac"])  # type: ignore[index]
    if len(pos) >= 2 and any(nu_map[a] < pool_nu_thr for a in pos):
        min_v = min(var_seed_map[a] for a in pos)
        max_v = max(var_seed_map[a] for a in pos)
        if min_v > 0.0 and max_v / min_v <= pool_ratio_max:
            nu_pool = sum(nu_map[a] for a in pos)
            var_pool = math.fsum(ss_map[a] for a in pos) / nu_pool
            for a in pos:
                if nu_map[a] < pool_nu_thr:
                    nu_eff[a] = nu_pool
                    var_eff[a] = max(var_seed_map[a], pool_floor_frac * var_pool)
    sigma_eff = {a: math.sqrt(var_eff[a]) for a in arch_ids}

    top_codes: set[str] = set()
    top_warnings: set[str] = set()
    arch_flags: dict[str, set[str]] = {a: set() for a in arch_ids}
    overfit_floor = float(consts["overfit_rel_floor"])  # type: ignore[index]
    blocking_flags = set(schemas["elimination_blocking_flags"])  # type: ignore[index]

    n_init = int(st["initial_candidates"]) if st["initial_candidates"] is not None else len(arch_ids)
    if c_full < float(consts["entry_min_c_full_gpu_h"]) or n_init < int(consts["entry_min_candidates"]):  # type: ignore[index]
        top_warnings.add("TOURNAMENT_SKIP_ADVISORY")

    rng = random.Random(seed)
    k_archs = len(arch_ids)
    alpha_pair = 1.0 - (1.0 - alpha_level) ** (1.0 / max(1, k_archs - 1))
    pair_lo_idx, pair_hi_idx = _quantile_indices(alpha_pair, n_boot)
    alpha_sim = alpha_level / k_archs
    sim_lo_idx, sim_hi_idx = _quantile_indices(alpha_sim, n_boot)

    l_max_obs = {a: l_bars_map[a][-1] for a in arch_ids}
    fit_map: dict[str, dict[str, float] | None] = {a: None for a in arch_ids}
    l_hat_map: dict[str, float | None] = {a: None for a in arch_ids}
    err_llo_map: dict[str, float | None] = {a: None for a in arch_ids}

    pred_lo: dict[str, list[float]] = {a: [] for a in arch_ids}
    pred_hi: dict[str, list[float]] = {a: [] for a in arch_ids}

    if use_max_proxy:
        extrap_ratio = None
        for aid in arch_ids:
            if _check_overfit(z_bars_map[aid], s_counts_map[aid], sigma_seed_map[aid], overfit_floor):
                arch_flags[aid].add("EPOCH_OVERFIT_REGIME")
                top_codes.add("EPOCH_OVERFIT_REGIME")
        for aid in arch_ids:
            zb_m = z_bars_map[aid][-1]
            s_m = s_counts_map[aid][-1]
            nu_e = nu_eff[aid]
            sig_e = sigma_eff[aid]
            draws: list[float] = []
            for _ in range(n_boot):
                if nu_e > 0 and sig_e > 0.0:
                    chi2 = max(2.0 * rng.gammavariate(nu_e / 2.0, 1.0), 1e-12)
                    sig_t = sig_e * math.sqrt(nu_e / chi2)
                    z_d = zb_m + (sig_t / math.sqrt(s_m)) * rng.gauss(0.0, 1.0)
                else:
                    z_d = zb_m
                draws.append(math.exp(min(z_d, EXP_CLAMP)))
            pred_lo[aid] = draws
            pred_hi[aid] = draws
        leader = min(arch_ids, key=lambda a: (l_max_obs[a], a))
        r3_band: dict[str, object] | None = None
    else:
        near_floor_frac = float(consts["near_floor_warn_frac"])  # type: ignore[index]
        slope_ratio = float(consts["slope_collapse_ratio"])  # type: ignore[index]
        outlier_abs = float(consts["outlier_abs_floor"])  # type: ignore[index]
        outlier_sig = float(consts["outlier_sigma_mult"])  # type: ignore[index]
        min_decades = float(consts["min_compute_decades"])  # type: ignore[index]
        min_ms_rungs = int(consts["min_multi_seed_rungs"])  # type: ignore[index]
        extrap_4pt = float(consts["extrap_4pt_max"])  # type: ignore[index]
        extrap_5pt = float(consts["extrap_5pt_decision_max"])  # type: ignore[index]
        huber_min = float(consts["huber_delta_min"])  # type: ignore[index]
        huber_max = float(consts["huber_delta_max"])  # type: ignore[index]
        huber_mult = float(consts["huber_sigma_mult"])  # type: ignore[index]
        llo_mult = float(consts["llo_gap_mult"])  # type: ignore[index]

        resids_map: dict[str, list[float]] = {}
        gamma_map: dict[str, float] = {}
        delta_huber_map: dict[str, float] = {}

        for aid in arch_ids:
            cs_a = cs_map[aid]
            lb_a = l_bars_map[aid]
            zb_a = z_bars_map[aid]
            sc_a = s_counts_map[aid]
            n_a = len(cs_a)
            tier = arch_tier[aid]
            dl_h = min(huber_max, max(huber_min, huber_mult * sigma_seed_map[aid]))
            delta_huber_map[aid] = dl_h

            fit_a = fit_power_law_huber(cs_a, lb_a, e_phys=e_phys, delta=dl_h, two_param=(tier == "2param_advisory"))
            fit_map[aid] = fit_a
            l_hat_map[aid] = predict_power_law(fit_a, c_target)

            if fit_a["E"] > near_floor_frac * min(lb_a):
                arch_flags[aid].add("NEAR_FLOOR_SATURATION")
                top_warnings.add("NEAR_FLOOR_SATURATION")
            if tier == "2param_advisory":
                arch_flags[aid].add("ADVISORY_3PT_ONLY")
                top_warnings.add("ADVISORY_3PT_ONLY")
            elif (tier == "ci_union_4pt" and c_target / cs_a[-1] > extrap_4pt + 1e-12) or (
                tier == "3param_ladder" and c_target / cs_a[-1] > extrap_5pt + 1e-12
            ):
                arch_flags[aid].add("ADVISORY_EXTRAPOLATION_ONLY")
                top_warnings.add("ADVISORY_EXTRAPOLATION_ONLY")
            if n_a >= 5:
                if math.log10(cs_a[-1] / cs_a[0]) < min_decades - 1e-12:
                    arch_flags[aid].add("INSUFFICIENT_COMPUTE_SPAN")
                    top_warnings.add("INSUFFICIENT_COMPUTE_SPAN")
                if sum(1 for s in sc_a if s >= 2) < min_ms_rungs:
                    arch_flags[aid].add("INSUFFICIENT_MULTI_SEED_RUNGS")
                    top_warnings.add("INSUFFICIENT_MULTI_SEED_RUNGS")
            if n_a >= 2:
                alpha_first = -math.log(lb_a[1] / lb_a[0]) / math.log(cs_a[1] / cs_a[0])
                alpha_last = -math.log(lb_a[-1] / lb_a[-2]) / math.log(cs_a[-1] / cs_a[-2])
                if alpha_first > 0.0 and alpha_last < slope_ratio * alpha_first:
                    arch_flags[aid].add("REPETITION_SATURATION_WARN")
                    top_warnings.add("REPETITION_SATURATION_WARN")

            r_list = [math.log(lb_a[j]) - math.log(predict_power_law(fit_a, cs_a[j])) for j in range(n_a)]
            resids_map[aid] = r_list
            if max(abs(r) for r in r_list) > max(outlier_abs, outlier_sig * sigma_seed_map[aid]):
                arch_flags[aid].add("LADDER_OUTLIER_DETECTED")
                top_codes.add("LADDER_OUTLIER_DETECTED")
            if _check_overfit(zb_a, sc_a, sigma_seed_map[aid], overfit_floor):
                arch_flags[aid].add("EPOCH_OVERFIT_REGIME")
                top_codes.add("EPOCH_OVERFIT_REGIME")

            p_cnt = 2 if tier == "2param_advisory" else 3
            mse_fit = math.fsum(r * r for r in r_list) / n_a
            var_seed_avg = var_eff[aid] * math.fsum(1.0 / s for s in sc_a) / n_a
            if mse_fit <= 1e-30:
                gamma_map[aid] = 0.0
            else:
                gamma_map[aid] = math.sqrt(max(0.0, 1.0 - var_seed_avg / mse_fit) * n_a / max(1, n_a - p_cnt))

            if n_a == 3:
                err_llo_map[aid] = None
            else:
                llo_two = (n_a - 1) == 3
                llo_fit = fit_power_law_huber(
                    cs_a[:-1], lb_a[:-1], e_phys=e_phys, delta=dl_h, two_param=llo_two
                )
                err_llo_map[aid] = abs(predict_power_law(llo_fit, cs_a[-1]) - lb_a[-1])

        # Bootstrap refits with strict L* floor before fitting
        l_floor = e_phys * (1.0 + 1e-9) + 1e-12
        for aid in arch_ids:
            cs_a = cs_map[aid]
            zb_a = z_bars_map[aid]
            sc_a = s_counts_map[aid]
            r_list = resids_map[aid]
            gam = gamma_map[aid]
            nu_e = nu_eff[aid]
            sig_e = sigma_eff[aid]
            dl_h = delta_huber_map[aid]
            tier = arch_tier[aid]
            warm_e = float(fit_map[aid]["E"])  # type: ignore[index]
            lo_draws: list[float] = []
            hi_draws: list[float] = []
            for _ in range(n_boot):
                if nu_e > 0 and sig_e > 0.0:
                    chi2 = max(2.0 * rng.gammavariate(nu_e / 2.0, 1.0), 1e-12)
                    sig_t = sig_e * math.sqrt(nu_e / chi2)
                else:
                    sig_t = 0.0
                l_star: list[float] = []
                for j in range(len(cs_a)):
                    z_noise = (sig_t / math.sqrt(sc_a[j])) * rng.gauss(0.0, 1.0) if sig_t > 0.0 else 0.0
                    w_sign = 1.0 if rng.random() < 0.5 else -1.0
                    z_d = zb_a[j] + z_noise + w_sign * gam * r_list[j]
                    lv = math.exp(min(z_d, EXP_CLAMP))
                    l_star.append(max(l_floor, lv))
                can_3p = e_max_frac * min(l_star) > e_phys
                if tier == "2param_advisory":
                    f2 = fit_power_law_huber(cs_a, l_star, e_phys=e_phys, delta=dl_h, two_param=True)
                    pv = predict_power_law(f2, c_target)
                    lo_draws.append(pv)
                    hi_draws.append(pv)
                elif tier == "3param_ladder":
                    f3 = fit_power_law_huber(
                        cs_a, l_star, e_phys=e_phys, delta=dl_h, two_param=(not can_3p), warm_e=warm_e
                    )
                    pv = predict_power_law(f3, c_target)
                    lo_draws.append(pv)
                    hi_draws.append(pv)
                else:
                    f2 = fit_power_law_huber(cs_a, l_star, e_phys=e_phys, delta=dl_h, two_param=True)
                    p2 = predict_power_law(f2, c_target)
                    if can_3p:
                        f3 = fit_power_law_huber(
                            cs_a, l_star, e_phys=e_phys, delta=dl_h, two_param=False, warm_e=warm_e
                        )
                        p3 = predict_power_law(f3, c_target)
                    else:
                        p3 = p2
                    lo_draws.append(min(p2, p3))
                    hi_draws.append(max(p2, p3))
            pred_lo[aid] = lo_draws
            pred_hi[aid] = hi_draws

        leader = min(arch_ids, key=lambda a: (float(l_hat_map[a]), l_max_obs[a], a))  # type: ignore[arg-type]
        q_lo = sorted(pred_lo[leader])[sim_lo_idx]
        q_hi = sorted(pred_hi[leader])[sim_hi_idx]
        pt_lead = float(l_hat_map[leader])  # type: ignore[arg-type]
        llo_lead = err_llo_map[leader]
        if llo_lead is not None:
            b_lo = max(e_phys, min(q_lo, pt_lead - llo_mult * llo_lead))
            b_hi = max(q_hi, pt_lead + llo_mult * llo_lead)
        else:
            b_lo = max(e_phys, q_lo)
            b_hi = q_hi
        r3_band = {
            "arch_id": leader,
            "c_target": c_target,
            "point": pt_lead,
            "lo": b_lo,
            "hi": b_hi,
            "err_llo": llo_lead,
            "simultaneous_alpha": alpha_sim,
        }

    # P_best and pairwise delta CIs
    best_counts = {a: 0 for a in arch_ids}
    for b in range(n_boot):
        winner_b = min(arch_ids, key=lambda m: (pred_lo[m][b], m))
        best_counts[winner_b] += 1
    p_best_map = {a: best_counts[a] / n_boot for a in arch_ids}

    delta_ci_map: dict[str, list[float] | None] = {leader: None}
    for aid in arch_ids:
        if aid == leader:
            continue
        d_lo = sorted(pred_lo[aid][b] - pred_hi[leader][b] for b in range(n_boot))
        d_hi = sorted(pred_hi[aid][b] - pred_lo[leader][b] for b in range(n_boot))
        delta_ci_map[aid] = [d_lo[pair_lo_idx], d_hi[pair_hi_idx]]

    # Determine elimination candidates (before shields)
    elig_elim: set[str] = set()
    llo_mult = float(consts["llo_gap_mult"])  # type: ignore[index]
    for aid in arch_ids:
        if aid == leader:
            continue
        d_ci = delta_ci_map[aid]
        d_lo_q = float(d_ci[0]) if d_ci is not None else -float("inf")
        cond_ii = (d_lo_q > delta_prac) and (p_best_map[aid] < p_best_max)
        cond_iv = not ((arch_flags[aid] | arch_flags[leader]) & blocking_flags)
        if use_max_proxy:
            s_i = s_counts_map[aid][-1]
            s_l = s_counts_map[leader][-1]
            sig_pair = math.sqrt(
                (l_max_obs[aid] * sigma_eff[aid] / math.sqrt(s_i)) ** 2
                + (l_max_obs[leader] * sigma_eff[leader] / math.sqrt(s_l)) ** 2
            )
            cond_gap = (l_max_obs[aid] - l_max_obs[leader]) > max(delta_prac, 2.0 * sig_pair)
            cond_slope = True
            if len(cs_map[aid]) >= 2 and len(cs_map[leader]) >= 2:
                ad_i = -math.log(l_bars_map[aid][-1] / l_bars_map[aid][-2]) / math.log(cs_map[aid][-1] / cs_map[aid][-2])
                ad_l = -math.log(l_bars_map[leader][-1] / l_bars_map[leader][-2]) / math.log(cs_map[leader][-1] / cs_map[leader][-2])
                cond_slope = ad_i <= ad_l
            if cond_gap and cond_ii and cond_slope and cond_iv:
                elig_elim.add(aid)
        else:
            cond_i = l_max_obs[leader] < l_max_obs[aid]
            llo_i = err_llo_map[aid]
            llo_l = err_llo_map[leader]
            if llo_i is not None and llo_l is not None:
                cond_iii = abs(float(l_hat_map[aid]) - float(l_hat_map[leader])) > llo_mult * (llo_i + llo_l)  # type: ignore[arg-type]
            else:
                cond_iii = True
            if cond_i and cond_ii and cond_iv:
                if cond_iii:
                    elig_elim.add(aid)
                else:
                    arch_flags[aid].add("LLO_BACKTEST_VETO")
                    top_codes.add("LLO_BACKTEST_VETO")

    # Apply Pareto / canary shields
    pareto_ratio = float(consts["pareto_throughput_ratio"])  # type: ignore[index]
    lead_rid, _, lead_seeds = arch_rungs_sorted[leader][-1]
    lead_tps = [results[(leader, lead_rid, s)]["throughput_samples_per_sec"] for s in lead_seeds]
    lead_cps = [results[(leader, lead_rid, s)]["canary_pass"] for s in lead_seeds]
    shielded: set[str] = set()
    for aid in sorted(elig_elim):
        a_rid, _, a_seeds = arch_rungs_sorted[aid][-1]
        a_tps = [results[(aid, a_rid, s)]["throughput_samples_per_sec"] for s in a_seeds]
        a_cps = [results[(aid, a_rid, s)]["canary_pass"] for s in a_seeds]
        tp_shield = (
            all(x is not None for x in a_tps)
            and all(x is not None for x in lead_tps)
            and (math.fsum(float(x) for x in a_tps) / len(a_tps))  # type: ignore[arg-type]
            >= pareto_ratio * (math.fsum(float(x) for x in lead_tps) / len(lead_tps))  # type: ignore[arg-type]
        )
        cp_shield = (
            bool(a_cps)
            and bool(lead_cps)
            and all(type(x) is bool for x in a_cps)
            and all(type(x) is bool for x in lead_cps)
            and all(x is True for x in a_cps)
            and not all(x is True for x in lead_cps)
        )
        if tp_shield or cp_shield:
            shielded.add(aid)
            arch_flags[aid].add("PARETO_CANARY_SHIELD")
            top_codes.add("PARETO_CANARY_SHIELD")

    # Apply family diversity shield
    if st["preserve_family_diversity"]:
        min_fams = int(st["min_distinct_families"])
        distinct_all = {str(seed_plan[a]["family"]) for a in arch_ids}
        if len(distinct_all) >= min_fams:
            kept = {a for a in arch_ids if a == leader or a not in elig_elim or a in shielded}
            kept_fams = {str(seed_plan[a]["family"]) for a in kept}
            while len(kept_fams) < min_fams:
                rem = [a for a in elig_elim - shielded if str(seed_plan[a]["family"]) not in kept_fams]
                if not rem:
                    break
                if use_max_proxy:
                    pick = min(rem, key=lambda a: (l_max_obs[a], a))
                else:
                    pick = min(rem, key=lambda a: (float(l_hat_map[a]), l_max_obs[a], a))  # type: ignore[arg-type]
                shielded.add(pick)
                kept_fams.add(str(seed_plan[pick]["family"]))
                arch_flags[pick].add("FAMILY_DIVERSITY_SHIELD")
                top_codes.add("FAMILY_DIVERSITY_SHIELD")

    # Final per-arch & top-level verdicts
    severe_codes = {"LADDER_OUTLIER_DETECTED", "EPOCH_OVERFIT_REGIME"}
    arch_verdicts: dict[str, str] = {}
    if arch_flags[leader] & severe_codes:
        for aid in arch_ids:
            arch_verdicts[aid] = "INCONCLUSIVE"
        top_verdict = "INCONCLUSIVE"
    else:
        for aid in arch_ids:
            if aid == leader:
                continue
            if arch_flags[aid] & severe_codes:
                arch_verdicts[aid] = "INCONCLUSIVE"
            elif aid in elig_elim and aid not in shielded:
                arch_verdicts[aid] = "ELIMINATE"
            else:
                arch_verdicts[aid] = "KEEP_BOTH"
        others = [arch_verdicts[a] for a in arch_ids if a != leader]
        if all(v == "ELIMINATE" for v in others):
            arch_verdicts[leader] = "PROMOTE"
            top_verdict = "PROMOTE"
        elif not any(v == "KEEP_BOTH" for v in others):
            arch_verdicts[leader] = "INCONCLUSIVE"
            top_verdict = "INCONCLUSIVE"
        else:
            arch_verdicts[leader] = "KEEP_BOTH"
            top_verdict = "KEEP_BOTH"

    per_arch_out: dict[str, dict[str, object]] = {}
    for aid in arch_ids:
        fp_full = fit_map[aid]
        fp_out = {"E": fp_full["E"], "A": fp_full["A"], "alpha": fp_full["alpha"]} if fp_full is not None else None
        per_arch_out[aid] = {
            "family": str(seed_plan[aid]["family"]),
            "verdict": arch_verdicts[aid],
            "n_rungs": n_rungs_map[aid],
            "fit_params": fp_out,
            "l_hat_target": l_hat_map[aid],
            "l_max_obs": l_max_obs[aid],
            "err_llo": err_llo_map[aid],
            "p_best": p_best_map[aid],
            "delta_vs_leader_ci": delta_ci_map[aid],
            "flags": sorted(arch_flags[aid]),
        }

    return 0, {
        "schema": "scaling_verdict_v1",
        "exit_code": 0,
        "verdict": top_verdict,
        "leader": leader,
        "codes": sorted(top_codes),
        "warnings": sorted(top_warnings),
        "seed": seed,
        "n_boot": n_boot,
        "budget_regime": budget_regime,
        "fit_policy_used": fit_policy_used,
        "extrap_ratio": extrap_ratio,
        "budget": budget_obj,
        "per_arch": per_arch_out,
        "r3_forecast_band": r3_band,
    }


def _evaluate_coord(
    coord: dict[str, object],
    contract: dict[str, object],
    schemas: dict[str, object],
) -> tuple[int, dict[str, object]]:
    cspec = schemas["coord_schema"]  # type: ignore[index]
    consts = schemas["constants"]  # type: ignore[index]
    eq_groups = set(schemas["allowlists"]["equivariant_symmetry_groups"])  # type: ignore[index]

    _check_keys(coord, set(cspec["required_keys"]), set(cspec["optional_keys"]), "coord")
    if coord["schema"] != cspec["schema"]:
        raise ValueError(f"SCHEMA_ERROR: coord.schema must equal {cspec['schema']!r}")
    arch_id = _req_nonempty_str(coord, "arch_id", "coord")
    uses_irreps = coord["arch_uses_equivariant_irreps"]
    if type(uses_irreps) is not bool:
        raise ValueError("SCHEMA_ERROR: coord.arch_uses_equivariant_irreps must be bool")

    width_checks = coord.get("width_checks")
    irrep_checks = coord.get("irrep_checks")
    lr_sweep = coord.get("lr_sweep")
    if width_checks is None and irrep_checks is None and lr_sweep is None:
        raise ValueError("SCHEMA_ERROR: coord requires at least one of width_checks, irrep_checks, lr_sweep")

    if contract.get("symmetry_group") in eq_groups and uses_irreps and irrep_checks is None:
        raise ValueError("MISSING_IRREP_CHECKS: irrep_checks required for equivariant arch under E3/SE3/SO3 contract")

    codes: set[str] = set()
    warnings: set[str] = set()
    max_width_spread: float | None = None
    max_irrep_spread: float | None = None
    best_lr: float | None = None

    if width_checks is not None:
        if not isinstance(width_checks, list) or len(width_checks) < int(cspec["min_width_checks"]):
            raise ValueError(f"SCHEMA_ERROR: width_checks requires >= {cspec['min_width_checks']} entries")
        seen_w: set[int] = set()
        ref_layers: set[str] | None = None
        by_layer: dict[str, list[float]] = {}
        for idx, item in enumerate(width_checks):
            if not isinstance(item, dict):
                raise ValueError(f"SCHEMA_ERROR: width_checks[{idx}] must be object")  # noqa: TRY004
            _check_keys(item, {"width", "layers"}, set(), f"width_checks[{idx}]")
            w = _req_int(item, "width", f"width_checks[{idx}]", min_val=1)
            if w in seen_w:
                raise ValueError(f"SCHEMA_ERROR: duplicate width {w} in width_checks")
            seen_w.add(w)
            layers = item["layers"]
            if not isinstance(layers, dict) or not layers:
                raise ValueError(f"SCHEMA_ERROR: width_checks[{idx}].layers must be non-empty object")
            lkeys = set(layers.keys())
            if ref_layers is None:
                ref_layers = lkeys
                by_layer = {k: [] for k in lkeys}
            elif lkeys != ref_layers:
                raise ValueError(f"SCHEMA_ERROR: width_checks[{idx}].layers keys mismatch")
            for k, v in layers.items():
                if not isinstance(k, str) or not k.strip():
                    raise ValueError("SCHEMA_ERROR: layer name must be non-empty string")
                if not _is_finite_num(v) or float(v) <= 0.0:
                    raise ValueError(f"SCHEMA_ERROR: width_checks[{idx}].layers[{k}] must be finite > 0")
                by_layer[k].append(float(v))
        max_width_spread = max(max(vs) / min(vs) for vs in by_layer.values())
        if max_width_spread > float(consts["width_spread_max"]):  # type: ignore[index]
            codes.add("WIDTH_COORD_DRIFT")

    if irrep_checks is not None:
        if not isinstance(irrep_checks, list) or len(irrep_checks) < int(cspec["min_irrep_checks"]):
            raise ValueError(f"SCHEMA_ERROR: irrep_checks requires >= {cspec['min_irrep_checks']} entries")
        min_irreps = int(cspec["min_irreps_per_layer"])
        seen_iw: set[int] = set()
        spreads: list[float] = []
        by_layer_irrep: dict[tuple[str, str], list[float]] = {}
        for idx, item in enumerate(irrep_checks):
            if not isinstance(item, dict):
                raise ValueError(f"SCHEMA_ERROR: irrep_checks[{idx}] must be object")  # noqa: TRY004
            _check_keys(item, {"width", "layers"}, set(), f"irrep_checks[{idx}]")
            w = _req_int(item, "width", f"irrep_checks[{idx}]", min_val=1)
            if w in seen_iw:
                raise ValueError(f"SCHEMA_ERROR: duplicate width {w} in irrep_checks")
            seen_iw.add(w)
            layers = item["layers"]
            if not isinstance(layers, dict) or not layers:
                raise ValueError(f"SCHEMA_ERROR: irrep_checks[{idx}].layers must be non-empty object")
            for lname, imap in layers.items():
                if not isinstance(lname, str) or not lname.strip():
                    raise ValueError("SCHEMA_ERROR: irrep layer name must be non-empty string")
                if not isinstance(imap, dict) or len(imap) < min_irreps:
                    raise ValueError(f"SCHEMA_ERROR: irrep_checks[{idx}].layers[{lname}] requires >= {min_irreps} irreps")
                vals: list[float] = []
                for ik, iv in imap.items():
                    if not isinstance(ik, str) or not ik.strip():
                        raise ValueError("SCHEMA_ERROR: irrep key must be non-empty string")
                    if not _is_finite_num(iv) or float(iv) <= 0.0:
                        raise ValueError(f"SCHEMA_ERROR: irrep_checks[{idx}].layers[{lname}][{ik}] must be finite > 0")
                    fv = float(iv)
                    vals.append(fv)
                    by_layer_irrep.setdefault((lname, ik), []).append(fv)
                spreads.append(max(vals) / min(vals))
        for vs in by_layer_irrep.values():
            if len(vs) >= 2:
                spreads.append(max(vs) / min(vs))
        max_irrep_spread = max(spreads)
        if max_irrep_spread > float(consts["irrep_spread_max"]):  # type: ignore[index]
            codes.add("IRREP_BLOCK_STEP_DIVERGENCE")

    if lr_sweep is not None:
        if not isinstance(lr_sweep, list) or len(lr_sweep) < int(cspec["min_lr_sweep"]):
            raise ValueError(f"SCHEMA_ERROR: lr_sweep requires >= {cspec['min_lr_sweep']} entries")
        seen_lr: set[float] = set()
        entries: list[tuple[float, float]] = []
        for idx, item in enumerate(lr_sweep):
            if not isinstance(item, dict):
                raise ValueError(f"SCHEMA_ERROR: lr_sweep[{idx}] must be object")  # noqa: TRY004
            _check_keys(item, {"lr", "val_loss"}, set(), f"lr_sweep[{idx}]")
            lr_v = _req_float(item, "lr", f"lr_sweep[{idx}]", gt=0.0)
            vl_v = _req_float(item, "val_loss", f"lr_sweep[{idx}]")
            if lr_v in seen_lr:
                raise ValueError(f"SCHEMA_ERROR: duplicate lr {lr_v} in lr_sweep")
            seen_lr.add(lr_v)
            entries.append((lr_v, vl_v))
        min_loss = min(vl for _, vl in entries)
        min_lr = min(lr for lr, _ in entries)
        max_lr = max(lr for lr, _ in entries)
        argmins = [lr for lr, vl in entries if abs(vl - min_loss) <= 1e-12]
        best_lr = min(argmins)
        if any(lr == min_lr or lr == max_lr for lr in argmins):
            codes.add("LR_EDGE_OF_GRID")

    ec = 1 if codes else 0
    return ec, {
        "schema": "scaling_coord_verdict_v1",
        "exit_code": ec,
        "verdict": "COORD_FAIL" if codes else "COORD_PASS",
        "arch_id": arch_id,
        "codes": sorted(codes),
        "warnings": sorted(warnings),
        "max_width_spread": max_width_spread,
        "max_irrep_spread": max_irrep_spread,
        "best_lr": best_lr,
    }


def _print_kv(payload: dict[str, object]) -> None:
    codes = payload.get("codes") or []
    warns = payload.get("warnings") or []
    leader = payload.get("leader")
    print(f"VERDICT={payload['verdict']}")
    print(f"EXIT_CODE={payload['exit_code']}")
    if "leader" in payload:
        print(f"LEADER={leader if leader is not None else 'NONE'}")
    else:
        print(f"ARCH_ID={payload.get('arch_id', 'NONE')}")
    print(f"CODES={','.join(str(c) for c in codes) if codes else 'NONE'}")
    print(f"WARNINGS={','.join(str(w) for w in warns) if warns else 'NONE'}")


def _parse_int_flag(raw: str, name: str) -> int:
    if INT_STR_RE.fullmatch(raw) is None:
        raise ValueError(f"SCHEMA_ERROR: {name} must be a non-negative integer")
    return int(raw)


def _format_exit2(exc: BaseException) -> str:
    msg = str(exc)
    if ":" in msg:
        prefix = msg.split(":", 1)[0].strip()
        if prefix in EXIT2_CODES:
            return msg
    return f"SCHEMA_ERROR: {msg}"


def main(argv: list[str] | None = None) -> int:
    try:
        parser = _StrictArgumentParser(description="Scaling-scout ladder evaluator and coord checker")
        parser.add_argument("--mode", required=True, choices=("fit-ladder", "check-coord"))
        parser.add_argument("--ledger")
        parser.add_argument("--coord-json")
        parser.add_argument("--contract", required=True)
        parser.add_argument("--seed", default="42")
        parser.add_argument("--n-boot", default="2000")
        parser.add_argument("--out-json")
        args = parser.parse_args(argv)

        schemas = _load_schemas_v1()
        contract_path = Path(args.contract)
        contract = _load_locked_contract(contract_path)

        if args.mode == "fit-ladder":
            if not args.ledger:
                raise ValueError("SCHEMA_ERROR: --ledger is required for --mode fit-ladder")
            seed = _parse_int_flag(str(args.seed), "--seed")
            n_boot = _parse_int_flag(str(args.n_boot), "--n-boot")
            contract_sha = _lf_sha256(_read_regular_bytes(contract_path))
            rows = _load_strict_jsonl(Path(args.ledger))
            ec, payload = evaluate_ladder(contract, contract_sha, rows, schemas, seed=seed, n_boot=n_boot)
        else:
            if not args.coord_json:
                raise ValueError("SCHEMA_ERROR: --coord-json is required for --mode check-coord")
            coord = _load_strict_json(Path(args.coord_json))
            ec, payload = _evaluate_coord(coord, contract, schemas)

        if args.out_json:
            _atomic_write_json(Path(args.out_json), payload)
        _print_kv(payload)
        return ec
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    except (ValueError, TypeError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(_format_exit2(exc), file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        print(f"INTERNAL_ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
