"""Component Electrical/Thermal Stress & Hardware Derating (SOA) Checker."""

from __future__ import annotations

import re
from typing import Any

import numpy as np

from spicepilot.spice.backend import run_spice_simulation
from spicepilot.spice.lcsc_basic_lib import estimate_mlcc_dc_bias_factor, match_lcsc_basic_part
from spicepilot.spice.parser import parse_eng_value, parse_netlist


def _get_node_waveform(vecs: dict[str, np.ndarray], node: str, n_pts: int) -> np.ndarray:
    n = node.strip().lower()
    if n in ("0", "gnd"):
        return np.zeros(n_pts, dtype=float)
    for cand in (n, f"v({n})"):
        if cand in vecs:
            return np.real(vecs[cand])
    return np.zeros(n_pts, dtype=float)


def _infer_rated_voltage(raw_val: str, mpn: str, kind: str) -> float:
    for text in (raw_val, mpn):
        m = re.search(r"\b(\d+(?:\.\d+)?)\s*V\b", text or "", re.IGNORECASE)
        if m:
            return float(m.group(1))
    lcsc = match_lcsc_basic_part(kind, raw_val.split()[0] if raw_val else "")
    if lcsc.get("rated_v"):
        return float(lcsc["rated_v"])
    return 25.0 if kind == "C" else (40.0 if kind == "D" else 50.0)


def _infer_rated_power(raw_val: str, mpn: str, r_ohm: float) -> float:
    text = f"{raw_val} {mpn}".upper()
    if "0402" in text:
        return 0.0625
    if "0805" in text:
        return 0.125
    if "1206" in text:
        return 0.25
    if "2512" in text:
        return 1.0
    # Low-ohm load resistors in test circuits often represent power loads unless 0603 specified
    if "0603" in text:
        return 0.1
    return 0.125 if r_ohm >= 10.0 else 5.0


def run_soa_derating_check(
    netlist: str,
    topology_map: dict[str, Any] | None = None,
    max_v_ratio: float = 0.70,
    max_p_ratio: float = 0.50,
    dll_override: str = "",
    bin_override: str = "",
) -> dict[str, Any]:
    """Run ngspice stress simulation and verify voltage, power, and MLCC DC-bias derating rules."""
    summary = parse_netlist(netlist)
    comp_meta = (topology_map or {}).get("component_map", topology_map or {})

    has_tran = any(a.lower().startswith(".tran") for a in summary.analyses)
    analysis_override = None if has_tran else ".op"

    sim = run_spice_simulation(
        netlist,
        analysis_override=analysis_override,
        dll_override=dll_override,
        bin_override=bin_override,
    )
    if not sim.ok:
        return {"ok": False, "error": f"SOA stress simulation failed: {sim.errors}"}

    # Select tran plot if available, else op plot
    plot_vecs: dict[str, np.ndarray] = {}
    t_arr: np.ndarray | None = None
    for pname, vecs in sim.plots.items():
        if pname.lower().startswith("tran") or "time" in vecs:
            plot_vecs = vecs
            t_arr = np.real(vecs.get("time", np.array([0.0])))
            break
    if not plot_vecs:
        plot_vecs = next(iter(sim.plots.values()))

    n_pts = len(next(iter(plot_vecs.values())))
    _trapz = getattr(np, "trapezoid", None) or np.trapz

    items: list[dict[str, Any]] = []
    risk_pids: list[str] = []
    risk_des: list[str] = []
    risk_nets: list[str] = []

    for comp in summary.components:
        if comp.kind not in ("R", "C", "L", "D"):
            continue
        if len(comp.nodes) < 2:
            continue

        v1 = _get_node_waveform(plot_vecs, comp.nodes[0], n_pts)
        v2 = _get_node_waveform(plot_vecs, comp.nodes[1], n_pts)
        vdiff = v1 - v2

        if t_arr is not None and len(t_arr) >= 2 and float(t_arr[-1] - t_arr[0]) > 1e-18:
            dur = float(t_arr[-1] - t_arr[0])
            v_dc = float(_trapz(vdiff, t_arr) / dur)
            v_rms = float(np.sqrt(max(0.0, float(_trapz(vdiff**2, t_arr)) / dur)))
        else:
            v_dc = float(np.mean(vdiff))
            v_rms = float(np.sqrt(np.mean(vdiff**2)))

        v_peak = float(np.max(np.abs(vdiff)))
        meta = comp_meta.get(comp.name) or comp_meta.get(comp.name.upper()) or {}
        prim_id = meta.get("primitiveId") or f"sim_{comp.name}"
        raw_val_full = str(meta.get("value") or comp.value)
        mpn = str(meta.get("manufacturerPart") or "")

        status = "PASS"
        diag = "电热应力在安全降额范围内"
        i_rms = 0.0
        p_avg = 0.0
        v_rated: float | None = None
        p_rated: float | None = None
        v_ratio: float | None = None
        p_ratio: float | None = None
        dc_bias_eff_pct: float | None = None

        if comp.kind == "R":
            try:
                r_val = parse_eng_value(comp.value.split()[0])
                if r_val > 0:
                    i_rms = v_rms / r_val
                    p_avg = (v_rms**2) / r_val
                    p_rated = _infer_rated_power(raw_val_full, mpn, r_val)
                    p_ratio = p_avg / p_rated if p_rated > 0 else 0.0
                    if p_ratio > 1.0:
                        status = "FAIL"
                        diag = f"过功率烧毁风险！实测功耗 {p_avg*1000:.1f} mW 超过额定 {p_rated*1000:.0f} mW ({p_ratio*100:.0f}%)"
                    elif p_ratio > max_p_ratio:
                        status = "WARNING"
                        diag = f"功耗超出 {int(max_p_ratio*100)}% 降额规范（实测 {p_avg*1000:.1f} mW / 额定 {p_rated*1000:.0f} mW），建议升封装"
            except ValueError:
                pass

        elif comp.kind == "C":
            v_rated = _infer_rated_voltage(raw_val_full, mpn, "C")
            v_ratio = v_peak / v_rated if v_rated > 0 else 0.0
            diel = "C0G" if any(k in raw_val_full.upper() for k in ("C0G", "NP0")) else ("X5R" if "X5R" in raw_val_full.upper() else "X7R")
            try:
                c_val = parse_eng_value(comp.value.split()[0])
                bias = estimate_mlcc_dc_bias_factor(c_val, abs(v_dc), dielectric=diel, rated_v=v_rated)
                dc_bias_eff_pct = bias["effective_pct"]
            except ValueError:
                dc_bias_eff_pct = 100.0

            if v_ratio > 1.0:
                status = "FAIL"
                diag = f"电容过压击穿风险！峰值 {v_peak:.2f}V 超过额定 {v_rated:.0f}V"
            elif v_ratio > max_v_ratio:
                status = "WARNING"
                diag = f"电容耐压裕量不足（峰值 {v_peak:.2f}V / 额定 {v_rated:.0f}V = {v_ratio*100:.0f}% > {int(max_v_ratio*100)}%）"
            elif dc_bias_eff_pct is not None and dc_bias_eff_pct < 70.0:
                status = "WARNING"
                diag = f"MLCC ({diel}) 直流偏压 {abs(v_dc):.2f}V 下有效容值衰减至 {dc_bias_eff_pct:.1f}%，建议换高耐压或大封装"

        elif comp.kind == "D":
            v_rated = _infer_rated_voltage(raw_val_full, mpn, "D")
            v_rev_peak = float(max(0.0, -np.min(vdiff)))
            v_peak = max(v_peak, v_rev_peak)
            v_ratio = v_rev_peak / v_rated if v_rated > 0 else 0.0
            if v_ratio > 1.0:
                status = "FAIL"
                diag = f"二极管反向击穿风险！峰值反压 {v_rev_peak:.2f}V > BV {v_rated:.0f}V"
            elif v_ratio > max_v_ratio:
                status = "WARNING"
                diag = f"二极管反压超过 {int(max_v_ratio*100)}% 降额（{v_rev_peak:.2f}V / {v_rated:.0f}V）"

        if status in ("FAIL", "WARNING"):
            risk_pids.append(prim_id)
            risk_des.append(comp.name)
            for n in comp.nodes:
                if n != "0" and n not in risk_nets:
                    risk_nets.append(n)

        items.append(
            {
                "designator": comp.name,
                "primitive_id": prim_id,
                "kind": comp.kind,
                "value": comp.value.split()[0],
                "nodes": comp.nodes,
                "v_peak_v": round(v_peak, 4),
                "v_dc_v": round(v_dc, 4),
                "i_rms_a": round(i_rms, 5),
                "p_avg_w": round(p_avg, 5),
                "v_rated_v": v_rated,
                "p_rated_w": p_rated,
                "v_ratio_pct": round(v_ratio * 100.0, 1) if v_ratio is not None else None,
                "p_ratio_pct": round(p_ratio * 100.0, 1) if p_ratio is not None else None,
                "dc_bias_eff_pct": dc_bias_eff_pct,
                "status": status,
                "diagnosis_zh": diag,
            }
        )

    fail_cnt = sum(1 for it in items if it["status"] == "FAIL")
    warn_cnt = sum(1 for it in items if it["status"] == "WARNING")
    overall = "FAIL" if fail_cnt > 0 else ("WARNING" if warn_cnt > 0 else "PASS")
    summary_zh = (
        f"SOA 降额审查发现 {fail_cnt} 个高危越限器件、{warn_cnt} 个降额/偏压预警器件（{', '.join(risk_des)}）。"
        if (fail_cnt + warn_cnt) > 0
        else f"全部 {len(items)} 个器件的耐压、功耗与 MLCC 直流偏压均符合硬件降额规范。"
    )

    return {
        "ok": True,
        "overall_status": overall,
        "fail_count": fail_cnt,
        "warning_count": warn_cnt,
        "total_checked": len(items),
        "summary_zh": summary_zh,
        "items": items,
        "highlight_targets": {
            "primitive_ids": risk_pids,
            "designators": risk_des,
            "nets": risk_nets,
        },
    }
