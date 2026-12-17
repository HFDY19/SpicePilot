"""嘉立创 SMT 基础库 (LCSC Basic Library, 0元换料费) 索引与 MLCC 直流偏压降额模型."""

from __future__ import annotations

import math
from typing import Any

from spicepilot.spice.parser import parse_eng_value

# Curated authentic LCSC Basic Library (SMT 基础库 - 免 20 元/种 扩展库换料费) catalog
LCSC_BASIC_RESISTORS: list[dict[str, Any]] = [
    {"lcsc": "C22859", "val": "10", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C25190", "val": "22", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C23182", "val": "47", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C22775", "val": "100", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C22962", "val": "220", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C23138", "val": "330", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C23179", "val": "470", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C23193", "val": "510", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C21190", "val": "1k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C22765", "val": "1.2k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C22843", "val": "1.5k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C22820", "val": "1.6k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C22975", "val": "2k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C4190", "val": "2.2k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C13167", "val": "2.7k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C22976", "val": "3k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C22978", "val": "3.3k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C23162", "val": "4.7k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C23186", "val": "5.1k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C23189", "val": "5.6k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C23212", "val": "6.8k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C23244", "val": "8.2k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C25804", "val": "10k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C22790", "val": "12k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C22809", "val": "15k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C22827", "val": "18k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C4184", "val": "20k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C31850", "val": "22k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C22977", "val": "27k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C23024", "val": "30k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C22979", "val": "33k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C25819", "val": "47k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C23187", "val": "51k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C23231", "val": "68k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C23254", "val": "82k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C23262", "val": "91k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C25803", "val": "100k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C22965", "val": "200k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C23003", "val": "330k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C23178", "val": "470k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.004},
    {"lcsc": "C22935", "val": "1meg", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.005},
    {"lcsc": "C22960", "val": "2meg", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.005},
    {"lcsc": "C22967", "val": "10meg", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "price": 0.006},
    # Higher-power 1206 (0.25W) & 2512 (1.0W) LCSC Basic resistors for SOA power derating upgrades
    {"lcsc": "C17900", "val": "10", "pkg": "1206", "tol": "1%", "rated_w": 0.25, "price": 0.012},
    {"lcsc": "C17901", "val": "100", "pkg": "1206", "tol": "1%", "rated_w": 0.25, "price": 0.012},
    {"lcsc": "C4410", "val": "1k", "pkg": "1206", "tol": "1%", "rated_w": 0.25, "price": 0.012},
    {"lcsc": "C17936", "val": "4.7k", "pkg": "1206", "tol": "1%", "rated_w": 0.25, "price": 0.012},
    {"lcsc": "C17902", "val": "10k", "pkg": "1206", "tol": "1%", "rated_w": 0.25, "price": 0.012},
    {"lcsc": "C25478", "val": "10", "pkg": "2512", "tol": "1%", "rated_w": 1.0, "price": 0.045},
    {"lcsc": "C25461", "val": "100", "pkg": "2512", "tol": "1%", "rated_w": 1.0, "price": 0.045},
]

LCSC_BASIC_CAPACITORS: list[dict[str, Any]] = [
    {"lcsc": "C1644", "val": "22p", "pkg": "0603", "dielectric": "C0G", "rated_v": 50.0, "price": 0.007},
    {"lcsc": "C1671", "val": "47p", "pkg": "0603", "dielectric": "C0G", "rated_v": 50.0, "price": 0.007},
    {"lcsc": "C14858", "val": "100p", "pkg": "0603", "dielectric": "C0G", "rated_v": 50.0, "price": 0.008},
    {"lcsc": "C1588", "val": "1n", "pkg": "0603", "dielectric": "C0G", "rated_v": 50.0, "price": 0.009},
    {"lcsc": "C1589", "val": "2.2n", "pkg": "0603", "dielectric": "C0G", "rated_v": 50.0, "price": 0.011},
    {"lcsc": "C1618", "val": "4.7n", "pkg": "0603", "dielectric": "C0G", "rated_v": 50.0, "price": 0.014},
    {"lcsc": "C57112", "val": "10n", "pkg": "0603", "dielectric": "C0G", "rated_v": 50.0, "price": 0.018},
    {"lcsc": "C1804", "val": "22n", "pkg": "0805", "dielectric": "C0G", "rated_v": 50.0, "price": 0.032},
    {"lcsc": "C5378", "val": "47n", "pkg": "0805", "dielectric": "C0G", "rated_v": 50.0, "price": 0.045},
    {"lcsc": "C30926", "val": "100n", "pkg": "1206", "dielectric": "C0G", "rated_v": 50.0, "price": 0.085},
    {"lcsc": "C1592", "val": "22n", "pkg": "0603", "dielectric": "X7R", "rated_v": 50.0, "price": 0.010},
    {"lcsc": "C1593", "val": "33n", "pkg": "0603", "dielectric": "X7R", "rated_v": 50.0, "price": 0.010},
    {"lcsc": "C1622", "val": "47n", "pkg": "0603", "dielectric": "X7R", "rated_v": 50.0, "price": 0.011},
    {"lcsc": "C14663", "val": "100n", "pkg": "0603", "dielectric": "X7R", "rated_v": 50.0, "price": 0.008},
    {"lcsc": "C21120", "val": "220n", "pkg": "0603", "dielectric": "X7R", "rated_v": 25.0, "price": 0.015},
    {"lcsc": "C1623", "val": "470n", "pkg": "0603", "dielectric": "X7R", "rated_v": 25.0, "price": 0.020},
    {"lcsc": "C15849", "val": "1u", "pkg": "0603", "dielectric": "X7R", "rated_v": 25.0, "price": 0.018},
    {"lcsc": "C28323", "val": "1u", "pkg": "0805", "dielectric": "X7R", "rated_v": 50.0, "price": 0.035},
    {"lcsc": "C23630", "val": "2.2u", "pkg": "0603", "dielectric": "X5R", "rated_v": 25.0, "price": 0.025},
    {"lcsc": "C19666", "val": "4.7u", "pkg": "0805", "dielectric": "X7R", "rated_v": 25.0, "price": 0.045},
    {"lcsc": "C15850", "val": "10u", "pkg": "0805", "dielectric": "X5R", "rated_v": 25.0, "price": 0.050},
    {"lcsc": "C13585", "val": "10u", "pkg": "1206", "dielectric": "X7R", "rated_v": 50.0, "price": 0.140},
    {"lcsc": "C45783", "val": "22u", "pkg": "0805", "dielectric": "X5R", "rated_v": 25.0, "price": 0.095},
    {"lcsc": "C12891", "val": "22u", "pkg": "1206", "dielectric": "X5R", "rated_v": 25.0, "price": 0.120},
    {"lcsc": "C16780", "val": "47u", "pkg": "1206", "dielectric": "X5R", "rated_v": 16.0, "price": 0.180},
    {"lcsc": "C14859", "val": "100u", "pkg": "1210", "dielectric": "X5R", "rated_v": 16.0, "price": 0.350},
]

LCSC_BASIC_INDUCTORS: list[dict[str, Any]] = [
    {"lcsc": "C167217", "val": "4.7u", "pkg": "SWPA6045", "isat_a": 4.0, "dcr": 0.031, "price": 0.45},
    {"lcsc": "C167219", "val": "10u", "pkg": "SWPA6045", "isat_a": 3.0, "dcr": 0.052, "price": 0.45},
    {"lcsc": "C167221", "val": "22u", "pkg": "SWPA6045", "isat_a": 2.2, "dcr": 0.105, "price": 0.48},
    {"lcsc": "C167223", "val": "33u", "pkg": "SWPA6045", "isat_a": 1.8, "dcr": 0.140, "price": 0.48},
    {"lcsc": "C167225", "val": "47u", "pkg": "SWPA6045", "isat_a": 1.5, "dcr": 0.190, "price": 0.50},
    {"lcsc": "C167227", "val": "68u", "pkg": "SWPA6045", "isat_a": 1.3, "dcr": 0.280, "price": 0.52},
    {"lcsc": "C167229", "val": "100u", "pkg": "SWPA6045", "isat_a": 1.0, "dcr": 0.420, "price": 0.55},
    {"lcsc": "C167231", "val": "220u", "pkg": "SWPA6045", "isat_a": 0.7, "dcr": 0.850, "price": 0.62},
]

LCSC_BASIC_ACTIVES: dict[str, dict[str, Any]] = {
    "LM358": {"lcsc": "C7950", "mpn": "LM358DR", "pkg": "SOP-8", "price": 0.25},
    "TL072": {"lcsc": "C6962", "mpn": "TL072IDR", "pkg": "SOP-8", "price": 0.65},
    "NE5532": {"lcsc": "C7426", "mpn": "NE5532DR", "pkg": "SOP-8", "price": 0.58},
    "SS34": {"lcsc": "C8678", "mpn": "SS34", "pkg": "SMA", "rated_v": 40.0, "price": 0.10},
    "1N5819": {"lcsc": "C8599", "mpn": "SS14", "pkg": "SMA", "rated_v": 40.0, "price": 0.06},
    "1N4148": {"lcsc": "C81598", "mpn": "1N4148W", "pkg": "SOD-123", "rated_v": 75.0, "price": 0.03},
    "2N7002": {"lcsc": "C8545", "mpn": "2N7002", "pkg": "SOT-23", "rated_v": 60.0, "price": 0.05},
    "AO3400": {"lcsc": "C20917", "mpn": "AO3400A", "pkg": "SOT-23", "rated_v": 30.0, "price": 0.09},
    "AMS1117_3V3": {"lcsc": "C6186", "mpn": "AMS1117-3.3", "pkg": "SOT-223", "rated_v": 15.0, "price": 0.22},
}


def estimate_mlcc_dc_bias_factor(
    capacitance_f: float,
    dc_voltage_v: float,
    dielectric: str = "X7R",
    rated_v: float = 25.0,
) -> dict[str, Any]:
    """Estimate realistic MLCC effective capacitance derating under DC bias voltage."""
    diel = (dielectric or "X7R").strip().upper()
    v_dc = abs(float(dc_voltage_v))
    vr = max(float(rated_v), 1.0)
    ratio = min(v_dc / vr, 1.5)

    if diel in ("C0G", "NP0"):
        factor = 1.0
    else:
        # High-C Class-II ceramics (>= 4.7uF) suffer significantly stronger DC bias capacitance loss
        high_c_boost = 1.25 if capacitance_f >= 4.7e-6 else (1.05 if capacitance_f >= 1e-6 else 0.75)
        k = (0.78 if diel == "X5R" else 0.55) * high_c_boost
        factor = 1.0 / (1.0 + k * (ratio ** 1.6))
        factor = max(0.20, min(1.0, factor))

    return {
        "dielectric": diel,
        "dc_voltage_v": round(v_dc, 3),
        "rated_v": round(vr, 1),
        "voltage_ratio": round(ratio, 3),
        "effective_factor": round(factor, 3),
        "effective_pct": round(factor * 100.0, 1),
        "effective_capacitance_f": capacitance_f * factor,
    }


def match_lcsc_basic_part(
    kind: str,
    value_str: str,
    min_voltage_v: float = 0.0,
    min_power_w: float = 0.0,
    prefer_c0g: bool = False,
) -> dict[str, Any]:
    """Match a circuit component to the closest 嘉立创 SMT 基础库 (zero extended fee) part."""
    k = kind.strip().upper()

    if k in ("D", "Q", "M", "X", "U"):
        v_u = value_str.strip().upper()
        for key, item in LCSC_BASIC_ACTIVES.items():
            if v_u.startswith(key) or key in v_u:
                return {
                    "found": True,
                    "basic_library": True,
                    "lcsc_part": item["lcsc"],
                    "spice_value": item["mpn"],
                    "package": item["pkg"],
                    "rated_v": item.get("rated_v"),
                    "rated_w": None,
                    "dielectric": None,
                    "rel_error_pct": 0.0,
                    "unit_price_cny": item["price"],
                    "extended_fee_saved_cny": 20.0,
                    "description": f"嘉立创SMT基础库 {item['lcsc']} ({item['mpn']} {item['pkg']}, 0换料费)",
                }
        return {
            "found": False,
            "basic_library": False,
            "lcsc_part": "",
            "spice_value": value_str,
            "rel_error_pct": None,
            "extended_fee_saved_cny": 0.0,
            "description": f"未在内置SMT基础库命中 {value_str}（可能为扩展库，需留意换料费）",
        }

    try:
        target = parse_eng_value(value_str)
    except ValueError:
        return {"found": False, "basic_library": False, "lcsc_part": "", "spice_value": value_str, "extended_fee_saved_cny": 0.0}

    if target <= 0:
        return {"found": False, "basic_library": False, "lcsc_part": "", "spice_value": value_str, "extended_fee_saved_cny": 0.0}

    if k == "R":
        pool = [r for r in LCSC_BASIC_RESISTORS if r["rated_w"] >= min_power_w] or LCSC_BASIC_RESISTORS
    elif k == "C":
        pool = [c for c in LCSC_BASIC_CAPACITORS if c["rated_v"] >= min_voltage_v] or LCSC_BASIC_CAPACITORS
        if prefer_c0g:
            c0g_pool = [c for c in pool if c["dielectric"] == "C0G"]
            # Only lock to C0G when a C0G part exists reasonably close to target (<= 1.6x); else prefer X7R over X5R
            close_c0g = [c for c in c0g_pool if abs(math.log(parse_eng_value(c["val"]) / target)) <= math.log(1.6)]
            if close_c0g:
                pool = close_c0g
            else:
                x7r_pool = [c for c in pool if c["dielectric"] == "X7R"]
                if x7r_pool:
                    pool = x7r_pool
    elif k == "L":
        pool = LCSC_BASIC_INDUCTORS
    else:
        return {"found": False, "basic_library": False, "lcsc_part": "", "spice_value": value_str, "extended_fee_saved_cny": 0.0}

    # Tie-break equally close values by preferring smaller standard package when min_power/min_voltage already met
    best = min(
        pool,
        key=lambda item: (
            round(abs(math.log(parse_eng_value(item["val"]) / target)), 6),
            item.get("price", 0.0),
        ),
    )
    best_num = parse_eng_value(best["val"])
    rel_err = ((best_num - target) / target) * 100.0
    is_exact_basic = abs(rel_err) <= 5.5

    diel_s = f" {best['dielectric']} {int(best['rated_v'])}V" if best.get("dielectric") else ""
    return {
        "found": True,
        "basic_library": is_exact_basic,
        "lcsc_part": best["lcsc"],
        "spice_value": best["val"],
        "package": best["pkg"],
        "dielectric": best.get("dielectric"),
        "rated_v": best.get("rated_v"),
        "rated_w": best.get("rated_w"),
        "isat_a": best.get("isat_a"),
        "dcr": best.get("dcr"),
        "rel_error_pct": round(rel_err, 2),
        "unit_price_cny": best["price"],
        "extended_fee_saved_cny": 20.0 if is_exact_basic else 0.0,
        "description": (
            f"嘉立创SMT基础库 {best['lcsc']} ({best['val']} {best['pkg']}{diel_s}, 0换料费)"
            if is_exact_basic
            else f"最近基础库料号 {best['lcsc']} ({best['val']}, 偏差 {rel_err:+.1f}%)"
        ),
    }
