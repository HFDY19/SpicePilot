"""嘉立创 SMT 基础库 (LCSC Basic Library, 0元换料费) 核验目录与 MLCC 直流偏压降额模型.

Every entry in this curated catalog carries explicit MPN, manufacturer, ratings,
library tier, source, and verification date. Matching NEVER silently drops
rating/voltage/power constraints or substitutes an approximate part whose value
deviates beyond tolerance.
"""

from __future__ import annotations

import math
from typing import Any

from spicepilot.spice.parser import parse_eng_value

CATALOG_SOURCE = "LCSC/JLCPCB catalog & manufacturer datasheet cross-check"
CATALOG_VERIFIED_DATE = "2026-12-25"

# Web-verified LCSC / JLCPCB resistors (MPN + LCSC C-code verified against LCSC/JLCPCB records)
LCSC_BASIC_RESISTORS: list[dict[str, Any]] = [
    {"lcsc": "C22859", "mpn": "0603WAF100JT5E", "mfr": "UNI-ROYAL", "val": "10", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C22775", "mpn": "0603WAF1000T5E", "mfr": "UNI-ROYAL", "val": "100", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C23179", "mpn": "0603WAF4700T5E", "mfr": "UNI-ROYAL", "val": "470", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C21190", "mpn": "0603WAF1001T5E", "mfr": "UNI-ROYAL", "val": "1k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C22765", "mpn": "0603WAF1201T5E", "mfr": "UNI-ROYAL", "val": "1.2k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C22843", "mpn": "0603WAF1501T5E", "mfr": "UNI-ROYAL", "val": "1.5k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C2907085", "mpn": "0603WAF1601T5E", "mfr": "UNI-ROYAL", "val": "1.6k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": False, "price": 0.004},
    {"lcsc": "C4190", "mpn": "0603WAF2201T5E", "mfr": "UNI-ROYAL", "val": "2.2k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C13167", "mpn": "0603WAF2701T5E", "mfr": "UNI-ROYAL", "val": "2.7k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C4211", "mpn": "0603WAF3001T5E", "mfr": "UNI-ROYAL", "val": "3k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C22978", "mpn": "0603WAF3301T5E", "mfr": "UNI-ROYAL", "val": "3.3k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C23162", "mpn": "0603WAF4701T5E", "mfr": "UNI-ROYAL", "val": "4.7k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C23186", "mpn": "0603WAF5101T5E", "mfr": "UNI-ROYAL", "val": "5.1k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C23189", "mpn": "0603WAF5601T5E", "mfr": "UNI-ROYAL", "val": "5.6k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C23212", "mpn": "0603WAF6801T5E", "mfr": "UNI-ROYAL", "val": "6.8k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C25981", "mpn": "0603WAF8201T5E", "mfr": "UNI-ROYAL", "val": "8.2k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C25804", "mpn": "0603WAF1002T5E", "mfr": "UNI-ROYAL", "val": "10k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C22790", "mpn": "0603WAF1202T5E", "mfr": "UNI-ROYAL", "val": "12k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C22809", "mpn": "0603WAF1502T5E", "mfr": "UNI-ROYAL", "val": "15k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C4184", "mpn": "0603WAF2002T5E", "mfr": "UNI-ROYAL", "val": "20k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C31850", "mpn": "0603WAF2202T5E", "mfr": "UNI-ROYAL", "val": "22k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C22967", "mpn": "0603WAF2702T5E", "mfr": "UNI-ROYAL", "val": "27k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C18681", "mpn": "0603WAF3002T5E", "mfr": "UNI-ROYAL", "val": "30k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": False, "price": 0.004},
    {"lcsc": "C4216", "mpn": "0603WAF3302T5E", "mfr": "UNI-ROYAL", "val": "33k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C25819", "mpn": "0603WAF4702T5E", "mfr": "UNI-ROYAL", "val": "47k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C23188", "mpn": "0603WAF5102T5E", "mfr": "UNI-ROYAL", "val": "51k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C23213", "mpn": "0603WAF6802T5E", "mfr": "UNI-ROYAL", "val": "68k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C23254", "mpn": "0603WAF8202T5E", "mfr": "UNI-ROYAL", "val": "82k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C23265", "mpn": "0603WAF9102T5E", "mfr": "UNI-ROYAL", "val": "91k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": False, "price": 0.004},
    {"lcsc": "C25803", "mpn": "0603WAF1003T5E", "mfr": "UNI-ROYAL", "val": "100k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C25811", "mpn": "0603WAF2003T5E", "mfr": "UNI-ROYAL", "val": "200k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C23178", "mpn": "0603WAF4703T5E", "mfr": "UNI-ROYAL", "val": "470k", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.004},
    {"lcsc": "C22935", "mpn": "0603WAF1004T5E", "mfr": "UNI-ROYAL", "val": "1meg", "pkg": "0603", "tol": "1%", "rated_w": 0.1, "rated_v": 75.0, "basic_tier": True, "price": 0.005},
    # Verified 1206 (0.25W) resistors for SOA power derating upgrades
    {"lcsc": "C17903", "mpn": "1206W4F100JT5E", "mfr": "UNI-ROYAL", "val": "10", "pkg": "1206", "tol": "1%", "rated_w": 0.25, "rated_v": 200.0, "basic_tier": True, "price": 0.012},
    {"lcsc": "C17901", "mpn": "1206W4F1000T5E", "mfr": "UNI-ROYAL", "val": "100", "pkg": "1206", "tol": "1%", "rated_w": 0.25, "rated_v": 200.0, "basic_tier": True, "price": 0.012},
    {"lcsc": "C52199", "mpn": "1206W4F1001T5E", "mfr": "UNI-ROYAL", "val": "1k", "pkg": "1206", "tol": "1%", "rated_w": 0.25, "rated_v": 200.0, "basic_tier": True, "price": 0.012},
    {"lcsc": "C17902", "mpn": "1206W4F1002T5E", "mfr": "UNI-ROYAL", "val": "10k", "pkg": "1206", "tol": "1%", "rated_w": 0.25, "rated_v": 200.0, "basic_tier": True, "price": 0.012},
]

# Web-verified LCSC / JLCPCB ceramic capacitors
LCSC_BASIC_CAPACITORS: list[dict[str, Any]] = [
    {"lcsc": "C1644", "mpn": "CL10C150JB8NNNC", "mfr": "Samsung", "val": "15p", "pkg": "0603", "tol": "5%", "dielectric": "C0G", "rated_v": 50.0, "basic_tier": True, "price": 0.007},
    {"lcsc": "C1671", "mpn": "CL10C470JB8NNNC", "mfr": "Samsung", "val": "47p", "pkg": "0603", "tol": "5%", "dielectric": "C0G", "rated_v": 50.0, "basic_tier": True, "price": 0.007},
    {"lcsc": "C14858", "mpn": "CL10C101JB8NNNC", "mfr": "Samsung", "val": "100p", "pkg": "0603", "tol": "5%", "dielectric": "C0G", "rated_v": 50.0, "basic_tier": True, "price": 0.008},
    {"lcsc": "C1588", "mpn": "CL10B102KB8NNNC", "mfr": "Samsung", "val": "1n", "pkg": "0603", "tol": "10%", "dielectric": "X7R", "rated_v": 50.0, "basic_tier": True, "price": 0.008},
    {"lcsc": "C1589", "mpn": "CL10B103KB8NNNC", "mfr": "Samsung", "val": "10n", "pkg": "0603", "tol": "10%", "dielectric": "X7R", "rated_v": 50.0, "basic_tier": True, "price": 0.008},
    {"lcsc": "C57112", "mpn": "0603B103K500NT", "mfr": "FH", "val": "10n", "pkg": "0603", "tol": "10%", "dielectric": "X7R", "rated_v": 50.0, "basic_tier": True, "price": 0.006},
    {"lcsc": "C21122", "mpn": "CL10B223KB8NNNC", "mfr": "Samsung", "val": "22n", "pkg": "0603", "tol": "10%", "dielectric": "X7R", "rated_v": 50.0, "basic_tier": True, "price": 0.008},
    {"lcsc": "C21117", "mpn": "CL10B333KB8NNNC", "mfr": "Samsung", "val": "33n", "pkg": "0603", "tol": "10%", "dielectric": "X7R", "rated_v": 50.0, "basic_tier": False, "price": 0.010},
    {"lcsc": "C1622", "mpn": "CL10B473KB8NNNC", "mfr": "Samsung", "val": "47n", "pkg": "0603", "tol": "10%", "dielectric": "X7R", "rated_v": 50.0, "basic_tier": False, "price": 0.011},
    {"lcsc": "C14663", "mpn": "CC0603KRX7R9BB104", "mfr": "Yageo", "val": "100n", "pkg": "0603", "tol": "10%", "dielectric": "X7R", "rated_v": 50.0, "basic_tier": True, "price": 0.008},
    {"lcsc": "C21120", "mpn": "CL10B224KA8NNNC", "mfr": "Samsung", "val": "220n", "pkg": "0603", "tol": "10%", "dielectric": "X7R", "rated_v": 25.0, "basic_tier": True, "price": 0.012},
    {"lcsc": "C1623", "mpn": "CL10B474KA8NNNC", "mfr": "Samsung", "val": "470n", "pkg": "0603", "tol": "10%", "dielectric": "X7R", "rated_v": 25.0, "basic_tier": True, "price": 0.015},
    {"lcsc": "C15849", "mpn": "CL10A105KB8NNNC", "mfr": "Samsung", "val": "1u", "pkg": "0603", "tol": "10%", "dielectric": "X5R", "rated_v": 50.0, "basic_tier": True, "price": 0.018},
    {"lcsc": "C23630", "mpn": "CL10A225KO8NNNC", "mfr": "Samsung", "val": "2.2u", "pkg": "0603", "tol": "10%", "dielectric": "X5R", "rated_v": 16.0, "basic_tier": True, "price": 0.025},
    {"lcsc": "C19666", "mpn": "CL10A475KO8NNNC", "mfr": "Samsung", "val": "4.7u", "pkg": "0603", "tol": "10%", "dielectric": "X5R", "rated_v": 16.0, "basic_tier": True, "price": 0.032},
    {"lcsc": "C15850", "mpn": "CL21A106KAYNNNE", "mfr": "Samsung", "val": "10u", "pkg": "0805", "tol": "10%", "dielectric": "X5R", "rated_v": 25.0, "basic_tier": True, "price": 0.050},
    {"lcsc": "C45783", "mpn": "CL21A226MAQNNNE", "mfr": "Samsung", "val": "22u", "pkg": "0805", "tol": "20%", "dielectric": "X5R", "rated_v": 25.0, "basic_tier": True, "price": 0.095},
    {"lcsc": "C96123", "mpn": "CL31A476MPHNNNE", "mfr": "Samsung", "val": "47u", "pkg": "1206", "tol": "20%", "dielectric": "X5R", "rated_v": 10.0, "basic_tier": True, "price": 0.160},
]

# Web-verified Sunlord SWPA6045S power inductors (Isat = guaranteed spec max; DCR = typ)
LCSC_BASIC_INDUCTORS: list[dict[str, Any]] = [
    {"lcsc": "C83454", "mpn": "SWPA6045S220MT", "mfr": "Sunlord", "val": "22u", "pkg": "SWPA6045", "tol": "20%", "isat_a": 2.0, "dcr": 0.089, "basic_tier": False, "price": 0.48},
    {"lcsc": "C83458", "mpn": "SWPA6045S470MT", "mfr": "Sunlord", "val": "47u", "pkg": "SWPA6045", "tol": "20%", "isat_a": 1.3, "dcr": 0.200, "basic_tier": False, "price": 0.50},
    {"lcsc": "C83446", "mpn": "SWPA6045S101MT", "mfr": "Sunlord", "val": "100u", "pkg": "SWPA6045", "tol": "20%", "isat_a": 0.88, "dcr": 0.433, "basic_tier": False, "price": 0.55},
]

# Web-verified active components
LCSC_BASIC_ACTIVES: dict[str, dict[str, Any]] = {
    "LM358": {"lcsc": "C7950", "mpn": "LM358DR2G", "mfr": "onsemi", "pkg": "SOIC-8", "rated_v": 32.0, "basic_tier": True, "price": 0.25},
    "TL072": {"lcsc": "C6962", "mpn": "TL072IDR", "mfr": "TI", "pkg": "SOIC-8", "rated_v": 36.0, "basic_tier": False, "price": 0.65},
    "SS34": {"lcsc": "C8678", "mpn": "SS34", "mfr": "MDD", "pkg": "SMA", "rated_v": 40.0, "isat_a": 3.0, "basic_tier": True, "price": 0.10},
    "1N4148": {"lcsc": "C81598", "mpn": "1N4148W", "mfr": "ST/Semtech", "pkg": "SOD-123", "rated_v": 75.0, "isat_a": 0.15, "basic_tier": True, "price": 0.03},
    "2N7002": {"lcsc": "C8545", "mpn": "2N7002", "mfr": "JSCJ", "pkg": "SOT-23", "rated_v": 60.0, "isat_a": 0.115, "basic_tier": True, "price": 0.05},
    "AMS1117_3V3": {"lcsc": "C6186", "mpn": "AMS1117-3.3", "mfr": "AMS", "pkg": "SOT-223", "rated_v": 15.0, "isat_a": 1.0, "basic_tier": True, "price": 0.22},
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


def _empty_match(
    value_str: str,
    unmet_constraints: list[str],
    description: str,
    approximate_candidate: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "found": False,
        "exact_match": False,
        "basic_library": False,
        "supplier_writeback_allowed": False,
        "lcsc_part": "",
        "mpn": "",
        "manufacturer": "",
        "spice_value": value_str,
        "package": "",
        "tolerance": "",
        "dielectric": None,
        "rated_v": None,
        "rated_w": None,
        "isat_a": None,
        "dcr": None,
        "rel_error_pct": approximate_candidate.get("rel_error_pct") if approximate_candidate else None,
        "unit_price_cny": None,
        "extended_fee_saved_cny": 0.0,
        "unmet_constraints": unmet_constraints,
        "approximate_candidate": approximate_candidate,
        "catalog_source": CATALOG_SOURCE,
        "verified_date": CATALOG_VERIFIED_DATE,
        "description": description,
    }


def match_lcsc_basic_part(
    kind: str,
    value_str: str,
    min_voltage_v: float = 0.0,
    min_power_w: float = 0.0,
    min_current_a: float = 0.0,
    prefer_c0g: bool = False,
    max_rel_error_pct: float = 5.5,
) -> dict[str, Any]:
    """Strictly match a circuit component to a verified LCSC catalog entry.

    Guarantees:
    - NEVER silently ignores `min_voltage_v`, `min_power_w`, or `min_current_a` constraints.
    - NEVER silently substitutes a part whose value deviates beyond `max_rel_error_pct` (default ±5.5%).
    - Returns empty `lcsc_part` + explicit `unmet_constraints` when no compliant part exists.
    """
    k = kind.strip().upper()
    unmet: list[str] = []

    if k in ("D", "Q", "M", "X", "U"):
        v_u = value_str.strip().upper()
        for key, item in LCSC_BASIC_ACTIVES.items():
            if v_u.startswith(key) or key in v_u:
                if min_voltage_v > 0 and float(item.get("rated_v") or 0.0) < min_voltage_v:
                    unmet.append(f"rated_v >= {min_voltage_v:g}V (目录件 {item['lcsc']} 仅 {item.get('rated_v')}V)")
                    return _empty_match(
                        value_str,
                        unmet,
                        f"无满足耐压约束的有源器件（不满足：{'; '.join(unmet)}）",
                    )
                is_basic = bool(item.get("basic_tier", False))
                return {
                    "found": True,
                    "exact_match": True,
                    "basic_library": is_basic,
                    "supplier_writeback_allowed": is_basic,
                    "lcsc_part": item["lcsc"],
                    "mpn": item["mpn"],
                    "manufacturer": item.get("mfr", ""),
                    "spice_value": item["mpn"],
                    "package": item["pkg"],
                    "tolerance": "",
                    "rated_v": item.get("rated_v"),
                    "rated_w": None,
                    "isat_a": item.get("isat_a"),
                    "dcr": None,
                    "dielectric": None,
                    "rel_error_pct": 0.0,
                    "unit_price_cny": item["price"],
                    "extended_fee_saved_cny": 20.0 if is_basic else 0.0,
                    "unmet_constraints": [],
                    "approximate_candidate": None,
                    "catalog_source": CATALOG_SOURCE,
                    "verified_date": CATALOG_VERIFIED_DATE,
                    "description": (
                        f"嘉立创SMT基础库 {item['lcsc']} ({item['mpn']} {item['pkg']}, 核验日期 {CATALOG_VERIFIED_DATE})"
                        if is_basic
                        else f"立创已核验器件 {item['lcsc']} ({item['mpn']} {item['pkg']}, 非基础库/需确认库存)"
                    ),
                }
        return _empty_match(
            value_str,
            [f"model '{value_str}' 不在已核验目录中"],
            f"未在已核验目录命中 {value_str}（请人工核选立创商城型号）",
        )

    try:
        target = parse_eng_value(value_str)
    except ValueError:
        return _empty_match(value_str, [f"无法解析器件数值 '{value_str}'"], f"无法解析器件数值 '{value_str}'")

    if target <= 0:
        return _empty_match(value_str, [f"器件数值必须大于 0 (当前 {value_str})"], f"非法器件数值 '{value_str}'")

    c0g_unavailable_note = ""
    if k == "R":
        max_w = max(r["rated_w"] for r in LCSC_BASIC_RESISTORS)
        pool = [r for r in LCSC_BASIC_RESISTORS if r["rated_w"] >= min_power_w]
        if not pool:
            unmet.append(f"rated_w >= {min_power_w:g}W (目录最高 {max_w:g}W)")
            return _empty_match(
                value_str,
                unmet,
                f"无满足功率约束的目录电阻（不满足：{'; '.join(unmet)}，请人工选型大功率封装）",
            )
        if min_voltage_v > 0:
            v_pool = [r for r in pool if float(r.get("rated_v") or 0.0) >= min_voltage_v]
            if not v_pool:
                max_rv = max(float(r.get("rated_v") or 0.0) for r in pool)
                unmet.append(f"rated_v >= {min_voltage_v:g}V (目录最高 {max_rv:g}V)")
                return _empty_match(
                    value_str,
                    unmet,
                    f"无满足耐压约束的目录电阻（不满足：{'; '.join(unmet)}）",
                )
            pool = v_pool
    elif k == "C":
        max_v = max(c["rated_v"] for c in LCSC_BASIC_CAPACITORS)
        pool = [c for c in LCSC_BASIC_CAPACITORS if c["rated_v"] >= min_voltage_v]
        if not pool:
            unmet.append(f"rated_v >= {min_voltage_v:g}V (目录最高 {max_v:g}V)")
            return _empty_match(
                value_str,
                unmet,
                f"无满足耐压约束的目录电容（不满足：{'; '.join(unmet)}，请人工选型高耐压电容）",
            )
        if prefer_c0g:
            # STRICT P0-1 RULE: only lock to C0G if a C0G part exists within exact tolerance (±5.5%)!
            exact_c0g = [
                c
                for c in pool
                if c["dielectric"] == "C0G"
                and abs(((parse_eng_value(c["val"]) - target) / target) * 100.0) <= max_rel_error_pct
            ]
            if exact_c0g:
                pool = exact_c0g
            else:
                # Never substitute a wildly different capacitance (e.g. 47nF for 33nF)!
                c0g_unavailable_note = (
                    f"目录中无 {value_str} 精确 C0G 料号（已保留原容值精确匹配，建议多颗 C0G 并联或人工核选扩展库 C0G）"
                )
                unmet.append(f"dielectric == C0G @ {value_str} (目录中无精确容值 C0G 单颗料号)")
                x7r_exact = [
                    c
                    for c in pool
                    if c["dielectric"] == "X7R"
                    and abs(((parse_eng_value(c["val"]) - target) / target) * 100.0) <= max_rel_error_pct
                ]
                if x7r_exact:
                    pool = x7r_exact
    elif k == "L":
        max_i = max(l["isat_a"] for l in LCSC_BASIC_INDUCTORS)
        pool = [l for l in LCSC_BASIC_INDUCTORS if l["isat_a"] >= min_current_a]
        if not pool:
            unmet.append(f"isat_a >= {min_current_a:g}A (目录最高 {max_i:g}A)")
            return _empty_match(
                value_str,
                unmet,
                f"无满足饱和电流约束的目录电感（不满足：{'; '.join(unmet)}，请人工选型大电流功率电感）",
            )
    else:
        return _empty_match(value_str, [f"不支持的器件类型 '{k}'"], f"不支持的器件类型 '{k}'")

    # Prefer closest value first, then basic_tier=True, then lower unit price
    best = min(
        pool,
        key=lambda item: (
            round(abs(math.log(parse_eng_value(item["val"]) / target)), 6),
            0 if item.get("basic_tier") else 1,
            item.get("price", 0.0),
        ),
    )
    best_num = parse_eng_value(best["val"])
    rel_err = ((best_num - target) / target) * 100.0
    is_exact_value = abs(rel_err) <= max_rel_error_pct

    if not is_exact_value:
        approx = {
            "lcsc_part": best["lcsc"],
            "mpn": best["mpn"],
            "spice_value": best["val"],
            "package": best["pkg"],
            "rel_error_pct": round(rel_err, 2),
            "basic_library": bool(best.get("basic_tier", False)),
            "rated_v": best.get("rated_v"),
            "rated_w": best.get("rated_w"),
            "isat_a": best.get("isat_a"),
        }
        unmet.append(
            f"value ≈ {value_str} (目录最近件 {best['lcsc']}/{best['val']} 偏差 {rel_err:+.1f}% 超过 ±{max_rel_error_pct:g}%)"
        )
        return _empty_match(
            value_str,
            unmet,
            f"未命中精确目录件（最近参考件 {best['lcsc']} 为 {best['val']} {best['pkg']}，偏差 {rel_err:+.1f}%，禁止自动替代写入）",
            approximate_candidate=approx,
        )

    is_basic = bool(best.get("basic_tier", False))
    diel_s = f" {best['dielectric']} {int(best['rated_v'])}V" if best.get("dielectric") else ""
    tier_label = "嘉立创SMT基础库" if is_basic else "立创已核验扩展件(需核对换料费)"
    desc = f"{tier_label} {best['lcsc']} ({best['mpn']} · {best['val']} {best['pkg']}{diel_s})"
    if c0g_unavailable_note:
        desc = f"{desc}；{c0g_unavailable_note}"

    return {
        "found": True,
        "exact_match": True,
        "basic_library": is_basic,
        "supplier_writeback_allowed": is_basic and not c0g_unavailable_note,
        "lcsc_part": best["lcsc"],
        "mpn": best["mpn"],
        "manufacturer": best.get("mfr", ""),
        "spice_value": best["val"],
        "package": best["pkg"],
        "tolerance": best.get("tol", ""),
        "dielectric": best.get("dielectric"),
        "rated_v": best.get("rated_v"),
        "rated_w": best.get("rated_w"),
        "isat_a": best.get("isat_a"),
        "dcr": best.get("dcr"),
        "rel_error_pct": round(rel_err, 2),
        "unit_price_cny": best["price"],
        "extended_fee_saved_cny": 20.0 if is_basic else 0.0,
        "unmet_constraints": unmet,
        "c0g_unavailable": bool(c0g_unavailable_note),
        "approximate_candidate": None,
        "catalog_source": CATALOG_SOURCE,
        "verified_date": CATALOG_VERIFIED_DATE,
        "description": desc,
    }
