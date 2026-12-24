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


def _infer_rated_voltage(raw_val: str, mpn: str, kind: str) -> tuple[float, str]:
    for text in (raw_val, mpn):
        m = re.search(r"\b(\d+(?:\.\d+)?)\s*V\b", text or "", re.IGNORECASE)
        if m:
            return float(m.group(1)), "explicit_metadata"
    lcsc = match_lcsc_basic_part(kind, raw_val.split()[0] if raw_val else "")
    if lcsc.get("found") and lcsc.get("exact_match") and lcsc.get("rated_v"):
        return float(lcsc["rated_v"]), "catalog_exact"
    return (25.0 if kind == "C" else (40.0 if kind == "D" else 50.0)), "estimated_default"


def _infer_rated_power(raw_val: str, mpn: str, r_ohm: float) -> tuple[float, str]:
    text = f"{raw_val} {mpn}".upper()
    if "0402" in text:
        return 0.0625, "explicit_metadata"
    if "0805" in text:
        return 0.125, "explicit_metadata"
    if "1206" in text:
        return 0.25, "explicit_metadata"
    if "2512" in text:
        return 1.0, "explicit_metadata"
    if "0603" in text:
        return 0.1, "explicit_metadata"
    return (0.125 if r_ohm >= 10.0 else 5.0), "estimated_default"


def _get_branch_current(vecs: dict[str, np.ndarray], comp_name: str) -> np.ndarray | None:
    cn = comp_name.strip().lower()
    for cand in (f"{cn}#branch", f"i({cn})", f"@{cn}[i]"):
        if cand in vecs:
            return np.real(vecs[cand])
    return None


def _infer_rated_current(raw_val: str, mpn: str, kind: str) -> tuple[float, str]:
    for text in (raw_val, mpn):
        m = re.search(r"\b(\d+(?:\.\d+)?)\s*A\b", text or "", re.IGNORECASE)
        if m:
            return float(m.group(1)), "explicit_metadata"
    lcsc = match_lcsc_basic_part(kind, raw_val.split()[0] if raw_val else "")
    if lcsc.get("found") and lcsc.get("exact_match") and lcsc.get("isat_a"):
        return float(lcsc["isat_a"]), "catalog_exact"
    return (1.5 if kind == "L" else 1.0), "estimated_default"


def _infer_diode_rated_power(raw_val: str, mpn: str) -> float:
    text = f"{raw_val} {mpn}".upper()
    if any(k in text for k in ("SS34", "SS54", "SMB", "SMC", "DO-41", "1N4007", "MBR")):
        return 1.0
    if any(k in text for k in ("SS14", "SS24", "1N5819", "SMA")):
        return 0.5
    return 0.25


def _is_pure_ac_no_dc_bias(summary: Any, plot_vecs: dict[str, np.ndarray], has_tran: bool) -> bool:
    """Detect pure small-signal .ac netlists that have zero DC/transient excitation bias."""
    if has_tran:
        return False
    has_ac = any(a.lower().startswith(".ac") for a in summary.analyses)
    if not has_ac:
        return False
    for c in summary.components:
        if c.kind in ("V", "I"):
            up = c.value.upper()
            if any(k in up for k in ("PULSE", "SIN", "PWL")):
                return False
            m_dc = re.search(r"\bDC\s+([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?[a-zA-Z]*)", c.value, re.IGNORECASE)
            if m_dc:
                try:
                    if abs(parse_eng_value(m_dc.group(1))) > 1e-6:
                        return False
                except ValueError:
                    pass
            # Also detect shorthand SPICE DC sources without 'DC' keyword (e.g. 'Vcc vcc 0 5')
            first_tok = c.value.split()[0] if c.value.split() else ""
            if first_tok and not re.match(r"^(?:AC|DC|PULSE|SIN|PWL|EXP|SFFM)", first_tok, re.IGNORECASE):
                try:
                    if abs(parse_eng_value(first_tok)) > 1e-6:
                        return False
                except ValueError:
                    pass
    max_v = 0.0
    for k, arr in plot_vecs.items():
        if k.endswith("#branch") or k.startswith("i("):
            continue
        if len(arr) > 0:
            max_v = max(max_v, float(np.max(np.abs(np.real(arr)))))
    return max_v < 1e-6


def run_soa_derating_check(
    netlist: str,
    topology_map: dict[str, Any] | None = None,
    max_v_ratio: float = 0.70,
    max_p_ratio: float = 0.50,
    dll_override: str = "",
    bin_override: str = "",
) -> dict[str, Any]:
    """Run ngspice stress simulation and verify voltage, power, inductor Isat, diode/LDO thermal, and MLCC DC-bias derating."""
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

    # Steady-state thermal window (last 40% of transient duration) excludes t=0 soft-start ramp
    steady_mask: np.ndarray | None = None
    t_steady: np.ndarray | None = None
    if t_arr is not None and len(t_arr) >= 4 and float(t_arr[-1] - t_arr[0]) > 1e-18:
        t_cut = float(t_arr[0] + 0.60 * (t_arr[-1] - t_arr[0]))
        cand_mask = t_arr >= t_cut
        if int(np.sum(cand_mask)) >= 2:
            steady_mask = cand_mask
            t_steady = t_arr[cand_mask]

    def _steady_mean(wave: np.ndarray) -> float:
        if t_steady is not None and steady_mask is not None and float(t_steady[-1] - t_steady[0]) > 1e-18:
            return float(_trapz(wave[steady_mask], t_steady) / float(t_steady[-1] - t_steady[0]))
        if t_arr is not None and len(t_arr) >= 2 and float(t_arr[-1] - t_arr[0]) > 1e-18:
            return float(_trapz(wave, t_arr) / float(t_arr[-1] - t_arr[0]))
        return float(np.mean(wave))

    def _steady_rms(wave: np.ndarray) -> float:
        if t_steady is not None and steady_mask is not None and float(t_steady[-1] - t_steady[0]) > 1e-18:
            w = wave[steady_mask]
            return float(np.sqrt(max(0.0, float(_trapz(w**2, t_steady)) / float(t_steady[-1] - t_steady[0]))))
        if t_arr is not None and len(t_arr) >= 2 and float(t_arr[-1] - t_arr[0]) > 1e-18:
            return float(np.sqrt(max(0.0, float(_trapz(wave**2, t_arr)) / float(t_arr[-1] - t_arr[0]))))
        return float(np.sqrt(np.mean(wave**2)))

    pure_ac_only = _is_pure_ac_no_dc_bias(summary, plot_vecs, has_tran)

    # Pre-index node -> components and inductor current waveforms for KCL diode/LDO current estimation
    node_comps: dict[str, list[Any]] = {}
    inductor_currents: dict[str, np.ndarray] = {}
    for c in summary.components:
        for nd in c.nodes:
            nl = nd.strip().lower()
            if nl != "0":
                node_comps.setdefault(nl, []).append(c)

    def _resolve_inductor_current(ind_comp: Any) -> np.ndarray | None:
        direct = _get_branch_current(plot_vecs, ind_comp.name)
        if direct is not None and len(direct) == n_pts:
            return direct
        # Fallback: series DCR / sense resistor sharing a 2-component node with this inductor
        for nd in ind_comp.nodes:
            nl = nd.strip().lower()
            if nl == "0":
                continue
            peers = [p for p in node_comps.get(nl, []) if p.name != ind_comp.name]
            if len(peers) == 1 and peers[0].kind == "R" and len(peers[0].nodes) >= 2:
                try:
                    rv = parse_eng_value(peers[0].value.split()[0])
                    if rv > 0:
                        vr1 = _get_node_waveform(plot_vecs, peers[0].nodes[0], n_pts)
                        vr2 = _get_node_waveform(plot_vecs, peers[0].nodes[1], n_pts)
                        return (vr1 - vr2) / rv
                except ValueError:
                    pass
        return None

    for c in summary.components:
        if c.kind == "L":
            iw = _resolve_inductor_current(c)
            if iw is not None:
                inductor_currents[c.name.upper()] = iw

    items: list[dict[str, Any]] = []
    risk_pids: list[str] = []
    risk_des: list[str] = []
    risk_nets: list[str] = []

    for comp in summary.components:
        if comp.kind not in ("R", "C", "L", "D", "X", "M", "Q"):
            continue
        if len(comp.nodes) < 2:
            continue
        # Inspect X subcircuits for both LDO/regulators AND 5-pin rail-aware op-amps
        is_x_ldo = False
        is_x_opamp_5p = False
        if comp.kind == "X":
            model_tok = comp.value.split()[-1].upper() if comp.value else ""
            is_x_ldo = bool(re.search(r"(?:AMS1117|LM1117|XC6206|ME6211|LM78|LDO|REG)", model_tok))
            is_x_opamp_5p = len(comp.nodes) == 5 and (
                model_tok.endswith("_5P")
                or bool(re.search(r"(?:LM358|LMV358|TL072|NE5532|OPA2134|OPAMP)", model_tok))
            )
            if not (is_x_ldo or is_x_opamp_5p):
                continue

        if comp.kind == "X" and is_x_opamp_5p:
            # 5-pin Op-Amp supply span V(vcc) - V(vee)
            v1 = _get_node_waveform(plot_vecs, comp.nodes[2], n_pts)
            v2 = _get_node_waveform(plot_vecs, comp.nodes[3], n_pts)
        elif comp.kind == "X" and len(comp.nodes) >= 3:
            v1 = _get_node_waveform(plot_vecs, comp.nodes[0], n_pts)
            v2 = _get_node_waveform(plot_vecs, comp.nodes[2], n_pts)
        elif comp.kind in ("M", "Q") and len(comp.nodes) >= 3:
            # Vds (D-S) for MOSFET, Vce (C-E) for BJT
            v1 = _get_node_waveform(plot_vecs, comp.nodes[0], n_pts)
            v2 = _get_node_waveform(plot_vecs, comp.nodes[2], n_pts)
        else:
            v1 = _get_node_waveform(plot_vecs, comp.nodes[0], n_pts)
            v2 = _get_node_waveform(plot_vecs, comp.nodes[1], n_pts)
        vdiff = v1 - v2

        v_dc = _steady_mean(vdiff)
        v_rms = _steady_rms(vdiff)
        v_peak = float(np.max(np.abs(vdiff)))

        meta = comp_meta.get(comp.name) or comp_meta.get(comp.name.upper()) or {}
        prim_id = meta.get("primitiveId") or f"sim_{comp.name}"
        raw_val_full = str(meta.get("value") or comp.value)
        mpn = str(meta.get("manufacturerPart") or "")

        status = "INFO" if pure_ac_only else "PASS"
        diag = (
            "纯小信号 AC 网表无直流工作点/瞬态偏置，无法评估直流电热应力（请补充供电轨或切换 .tran 瞬态仿真）"
            if pure_ac_only
            else "电热应力在安全降额范围内"
        )
        i_rms = 0.0
        i_peak = 0.0
        p_avg = 0.0
        v_rated: float | None = None
        i_rated: float | None = None
        p_rated: float | None = None
        v_ratio: float | None = None
        i_ratio: float | None = None
        p_ratio: float | None = None
        dc_bias_eff_pct: float | None = None
        rating_source = "not_applicable"

        if not pure_ac_only and comp.kind == "R":
            try:
                r_val = parse_eng_value(comp.value.split()[0])
                if r_val > 0:
                    i_wave = vdiff / r_val
                    i_rms = v_rms / r_val
                    i_peak = float(np.max(np.abs(i_wave)))
                    p_avg = (v_rms**2) / r_val
                    p_rated, rating_source = _infer_rated_power(raw_val_full, mpn, r_val)
                    p_ratio = p_avg / p_rated if p_rated > 0 else 0.0
                    est_tag = "（额定功耗按经验估算，请核实封装规格）" if rating_source == "estimated_default" else ""
                    if p_ratio > 1.0:
                        status = "FAIL"
                        diag = f"过功率烧毁风险！稳态功耗 {p_avg*1000:.1f} mW 超过额定 {p_rated*1000:.0f} mW ({p_ratio*100:.0f}%){est_tag}"
                    elif p_ratio > max_p_ratio:
                        status = "WARNING"
                        diag = f"功耗超出 {int(max_p_ratio*100)}% 降额规范（稳态 {p_avg*1000:.1f} mW / 额定 {p_rated*1000:.0f} mW），建议升封装{est_tag}"
                    elif est_tag:
                        diag = f"电热应力在估算安全范围内{est_tag}"
            except ValueError:
                pass

        elif not pure_ac_only and comp.kind == "C":
            v_rated, rating_source = _infer_rated_voltage(raw_val_full, mpn, "C")
            v_ratio = v_peak / v_rated if v_rated > 0 else 0.0
            diel = "C0G" if any(k in raw_val_full.upper() for k in ("C0G", "NP0")) else ("X5R" if "X5R" in raw_val_full.upper() else "X7R")
            try:
                c_val = parse_eng_value(comp.value.split()[0])
                bias = estimate_mlcc_dc_bias_factor(c_val, abs(v_dc), dielectric=diel, rated_v=v_rated)
                dc_bias_eff_pct = bias["effective_pct"]
            except ValueError:
                dc_bias_eff_pct = 100.0
            est_tag = "（耐压按经验估算，请核实具体型号耐压）" if rating_source == "estimated_default" else ""

            if v_ratio > 1.0:
                status = "FAIL"
                diag = f"电容过压击穿风险！峰值 {v_peak:.2f}V 超过额定 {v_rated:.0f}V{est_tag}"
            elif v_ratio > max_v_ratio:
                status = "WARNING"
                diag = f"电容耐压裕量不足（峰值 {v_peak:.2f}V / 额定 {v_rated:.0f}V = {v_ratio*100:.0f}% > {int(max_v_ratio*100)}%）{est_tag}"
            elif dc_bias_eff_pct is not None and dc_bias_eff_pct < 70.0:
                status = "WARNING"
                diag = f"MLCC ({diel}) 直流偏压 {abs(v_dc):.2f}V 下有效容值衰减至 {dc_bias_eff_pct:.1f}%，建议换高耐压或大封装{est_tag}"
            elif est_tag:
                diag = f"电热应力在估算安全范围内{est_tag}"

        elif not pure_ac_only and comp.kind == "L":
            i_wave = inductor_currents.get(comp.name.upper())
            i_rated, rating_source = _infer_rated_current(raw_val_full, mpn, "L")
            lcsc_l = match_lcsc_basic_part("L", comp.value.split()[0])
            dcr_est = float(lcsc_l.get("dcr") or 0.1) if lcsc_l.get("found") else 0.1
            est_tag = "（无具体型号元数据，Isat 按 1.5A 经验估算，请核实实选电感规格书）" if rating_source == "estimated_default" else ""
            if i_wave is not None:
                i_peak = float(np.max(np.abs(i_wave)))
                i_rms = _steady_rms(i_wave)
                p_avg = (i_rms**2) * dcr_est
                i_ratio = i_peak / i_rated if i_rated > 0 else 0.0
                if i_ratio > 1.0:
                    status = "FAIL"
                    diag = f"电感磁饱和风险！峰值电流 {i_peak:.2f}A 超过参考饱和电流 Isat={i_rated:.2f}A ({i_ratio*100:.0f}%){est_tag}"
                elif i_ratio > 0.80:
                    status = "WARNING"
                    diag = f"电感电流接近饱和边界（峰值 {i_peak:.2f}A / Isat={i_rated:.2f}A = {i_ratio*100:.0f}% > 80%）{est_tag}"
                else:
                    diag = f"电感电流在安全范围内（峰值 {i_peak:.2f}A / Isat={i_rated:.2f}A，稳态 RMS {i_rms:.2f}A）{est_tag}"
            else:
                diag = "未能提取该电感支路电流波形（建议确认网表连接）"

        elif not pure_ac_only and comp.kind == "D":
            v_rated, rating_source = _infer_rated_voltage(raw_val_full, mpn, "D")
            p_rated = _infer_diode_rated_power(raw_val_full, mpn)
            v_rev_peak = float(max(0.0, -np.min(vdiff)))
            v_peak = max(v_peak, v_rev_peak)
            v_ratio = v_rev_peak / v_rated if v_rated > 0 else 0.0

            # Estimate forward conduction current: direct branch vector or KCL from attached inductor during freewheeling
            i_fwd = _get_branch_current(plot_vecs, comp.name)
            if i_fwd is None:
                for nd in comp.nodes:
                    nl = nd.strip().lower()
                    if nl == "0":
                        continue
                    for peer in node_comps.get(nl, []):
                        if peer.kind == "L" and peer.name.upper() in inductor_currents:
                            il = np.abs(inductor_currents[peer.name.upper()])
                            # Diode conducts when forward-biased (vdiff > 0.15V)
                            i_fwd = np.where(vdiff > 0.15, il, 0.0)
                            break
                    if i_fwd is not None:
                        break
            if i_fwd is not None:
                i_pos = np.maximum(0.0, i_fwd)
                i_peak = float(np.max(i_pos))
                i_rms = _steady_rms(i_pos)
                p_inst = np.maximum(0.0, vdiff * i_pos)
                p_avg = _steady_mean(p_inst)
                p_ratio = p_avg / p_rated if p_rated > 0 else 0.0

            if v_ratio > 1.0:
                status = "FAIL"
                diag = f"二极管反向击穿风险！峰值反压 {v_rev_peak:.2f}V > BV {v_rated:.0f}V"
            elif p_ratio is not None and p_ratio > 1.0:
                status = "FAIL"
                diag = f"二极管正向导通热过载！稳态损耗 {p_avg*1000:.1f} mW > 额定 {p_rated*1000:.0f} mW"
            elif v_ratio > max_v_ratio:
                status = "WARNING"
                diag = f"二极管反压超过 {int(max_v_ratio*100)}% 降额（{v_rev_peak:.2f}V / {v_rated:.0f}V）"
            elif p_ratio is not None and p_ratio > max_p_ratio:
                status = "WARNING"
                diag = f"二极管导通功耗超出 {int(max_p_ratio*100)}% 降额（稳态 {p_avg*1000:.1f} mW / 额定 {p_rated*1000:.0f} mW）"

        elif not pure_ac_only and comp.kind == "X" and is_x_opamp_5p:
            # 5-pin Op-Amp thermal dissipation: V_supply * Iq + |V_rail - V_out| * I_load
            vcc_w = _get_node_waveform(plot_vecs, comp.nodes[2], n_pts)
            vee_w = _get_node_waveform(plot_vecs, comp.nodes[3], n_pts)
            vout_w = _get_node_waveform(plot_vecs, comp.nodes[4], n_pts)
            out_nd = comp.nodes[4].strip().lower()
            i_load = np.zeros(n_pts, dtype=float)
            for peer in node_comps.get(out_nd, []):
                if peer.kind == "R" and len(peer.nodes) >= 2:
                    try:
                        rv = parse_eng_value(peer.value.split()[0])
                        if rv > 0:
                            pa_n = peer.nodes[0].strip().lower()
                            pb_n = peer.nodes[1].strip().lower()
                            va_w = _get_node_waveform(plot_vecs, pa_n, n_pts)
                            vb_w = _get_node_waveform(plot_vecs, pb_n, n_pts)
                            # Positive = leaving op-amp output pin into peer resistor
                            i_out_peer = (va_w - vb_w) / rv if pa_n == out_nd else (vb_w - va_w) / rv
                            i_load += i_out_peer
                    except ValueError:
                        pass
            v_sup = np.maximum(0.0, vcc_w - vee_w)
            p_out_stage = np.where(
                i_load >= 0.0,
                np.maximum(0.0, vcc_w - vout_w) * i_load,
                np.maximum(0.0, vout_w - vee_w) * (-i_load),
            )
            p_inst = v_sup * 1e-3 + p_out_stage
            i_peak = float(np.max(np.abs(i_load)))
            i_rms = _steady_rms(np.abs(i_load))
            p_avg = _steady_mean(p_inst)
            p_rated = 0.5
            rating_source = "estimated_default"
            p_ratio = p_avg / p_rated if p_rated > 0 else 0.0
            if p_ratio > 1.0:
                status = "FAIL"
                diag = f"运放输出级热过载！稳态功耗 {p_avg*1000:.1f} mW 超过 SOIC-8 估算额定 {p_rated*1000:.0f} mW"
            elif p_ratio > max_p_ratio:
                status = "WARNING"
                diag = f"运放输出级功耗偏高（{p_avg*1000:.1f} mW / 额定 {p_rated*1000:.0f} mW），建议增大负载电阻"
            else:
                diag = f"运放输出电流与功耗在安全范围内（Iout_pk={i_peak*1000:.1f}mA, P={p_avg*1000:.1f}mW）"

        elif not pure_ac_only and comp.kind == "X":
            # Power LDO thermal dissipation: (Vin - Vout) * I_load
            out_nd = comp.nodes[2].strip().lower()
            i_load = np.zeros(n_pts, dtype=float)
            for peer in node_comps.get(out_nd, []):
                if peer.kind == "R" and len(peer.nodes) >= 2:
                    try:
                        rv = parse_eng_value(peer.value.split()[0])
                        if rv > 0:
                            vr = _get_node_waveform(plot_vecs, peer.nodes[0], n_pts) - _get_node_waveform(plot_vecs, peer.nodes[1], n_pts)
                            i_load += np.abs(vr) / rv
                    except ValueError:
                        pass
            i_peak = float(np.max(i_load))
            i_rms = _steady_rms(i_load)
            p_avg = _steady_mean(np.maximum(0.0, vdiff * i_load))
            p_rated = 0.25 if any(k in raw_val_full.upper() for k in ("XC6206", "ME6211", "SOT-23")) else 1.0
            p_ratio = p_avg / p_rated if p_rated > 0 else 0.0
            if p_ratio > 1.0:
                status = "FAIL"
                diag = f"LDO 压差热过载！功耗 {p_avg*1000:.1f} mW 超过封装额定 {p_rated*1000:.0f} mW"
            elif p_ratio > max_p_ratio:
                status = "WARNING"
                diag = f"LDO 功耗偏高（{p_avg*1000:.1f} mW / 额定 {p_rated*1000:.0f} mW），建议加散热铜皮或改用 DC-DC"

        elif not pure_ac_only and comp.kind in ("M", "Q"):
            v_rated, rating_source = _infer_rated_voltage(raw_val_full, mpn, comp.kind)
            v_ratio = v_peak / v_rated if v_rated > 0 else 0.0

            # P1-1.5: Compute MOSFET/BJT drain/collector current via direct branch or KCL on D/C or S/E node
            i_dev = _get_branch_current(plot_vecs, comp.name)
            if i_dev is None and len(comp.nodes) >= 3:
                for term_nd in (comp.nodes[0].strip().lower(), comp.nodes[2].strip().lower()):
                    if term_nd in ("0", "gnd"):
                        continue
                    peers = [p for p in node_comps.get(term_nd, []) if p.name != comp.name]
                    if not peers:
                        continue
                    kcl_i = np.zeros(n_pts, dtype=float)
                    resolved_all = True
                    for peer in peers:
                        if peer.kind == "R" and len(peer.nodes) >= 2:
                            try:
                                rv = parse_eng_value(peer.value.split()[0])
                                if rv > 0:
                                    pa_n = peer.nodes[0].strip().lower()
                                    pb_n = peer.nodes[1].strip().lower()
                                    va_w = _get_node_waveform(plot_vecs, pa_n, n_pts)
                                    vb_w = _get_node_waveform(plot_vecs, pb_n, n_pts)
                                    # Current flowing INTO term_nd from peer
                                    i_in = (vb_w - va_w) / rv if pa_n == term_nd else (va_w - vb_w) / rv
                                    kcl_i += i_in
                                    continue
                            except ValueError:
                                pass
                        elif peer.kind == "L" and peer.name.upper() in inductor_currents:
                            kcl_i += np.abs(inductor_currents[peer.name.upper()])
                            continue
                        elif peer.kind == "V":
                            vb = _get_branch_current(plot_vecs, peer.name)
                            if vb is not None and len(vb) == n_pts:
                                kcl_i += np.abs(vb)
                                continue
                        resolved_all = False
                        break
                    if resolved_all:
                        i_dev = np.abs(kcl_i)
                        break

            pkg_txt = f"{raw_val_full} {mpn}".upper()
            if any(k in pkg_txt for k in ("TO-220", "TO220", "DPAK", "TO-252", "D2PAK", "IRF")):
                p_rated = 2.0
            elif any(k in pkg_txt for k in ("SOT-223", "SOP-8", "SOIC-8", "DFN")):
                p_rated = 1.0
            else:
                p_rated = 0.25

            if i_dev is not None:
                i_abs = np.abs(i_dev)
                i_peak = float(np.max(i_abs))
                i_rms = _steady_rms(i_abs)
                p_avg = _steady_mean(np.abs(vdiff) * i_abs)
                p_ratio = p_avg / p_rated if p_rated > 0 else 0.0

            if v_ratio > 1.0:
                status = "FAIL"
                diag = f"有源管耐压越限！峰值 Vds/Vce={v_peak:.2f}V > 额定 {v_rated:.0f}V"
            elif p_ratio is not None and p_ratio > 1.0:
                status = "FAIL"
                diag = f"有源管热功耗超限！稳态功耗 {p_avg*1000:.1f} mW > 封装估算额定 {p_rated*1000:.0f} mW ({p_ratio*100:.0f}%)"
            elif v_ratio > max_v_ratio:
                status = "WARNING"
                diag = f"有源管耐压裕量不足（{v_peak:.2f}V / {v_rated:.0f}V = {v_ratio*100:.0f}%）"
            elif p_ratio is not None and p_ratio > max_p_ratio:
                status = "WARNING"
                diag = f"有源管功耗超出 {int(max_p_ratio*100)}% 降额（稳态 {p_avg*1000:.1f} mW / 额定 {p_rated*1000:.0f} mW）"
            elif p_ratio is not None:
                diag = f"有源管耐压与功耗在安全范围内（Vpk={v_peak:.2f}V, Irms={i_rms*1000:.1f}mA, P={p_avg*1000:.1f}mW）"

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
                "i_peak_a": round(i_peak, 5),
                "i_rms_a": round(i_rms, 5),
                "p_avg_w": round(p_avg, 5),
                "v_rated_v": v_rated,
                "i_rated_a": i_rated,
                "p_rated_w": p_rated,
                "v_ratio_pct": round(v_ratio * 100.0, 1) if v_ratio is not None else None,
                "i_ratio_pct": round(i_ratio * 100.0, 1) if i_ratio is not None else None,
                "p_ratio_pct": round(p_ratio * 100.0, 1) if p_ratio is not None else None,
                "dc_bias_eff_pct": dc_bias_eff_pct,
                "rating_source": rating_source,
                "rating_estimated": rating_source == "estimated_default",
                "status": status,
                "diagnosis_zh": diag,
            }
        )

    fail_cnt = sum(1 for it in items if it["status"] == "FAIL")
    warn_cnt = sum(1 for it in items if it["status"] == "WARNING")
    if pure_ac_only:
        overall = "INFO_AC_ONLY"
        summary_zh = (
            "当前为纯小信号 .ac 网表（无直流电源轨或瞬态激励偏置），不适用直流电热应力判定；"
            "建议补充电源轨或切换 .tran 瞬态分析后重新执行 SOA 降额审查。"
        )
    else:
        overall = "FAIL" if fail_cnt > 0 else ("WARNING" if warn_cnt > 0 else "PASS")
        summary_zh = (
            f"SOA 降额审查发现 {fail_cnt} 个高危越限器件、{warn_cnt} 个降额/偏压/饱和预警器件（{', '.join(risk_des)}）。"
            if (fail_cnt + warn_cnt) > 0
            else f"全部 {len(items)} 个器件的耐压、稳态功耗、电感饱和电流与 MLCC 直流偏压均符合硬件降额规范。"
        )

    return {
        "ok": True,
        "overall_status": overall,
        "pure_ac_only": pure_ac_only,
        "steady_state_window": "last_40pct" if steady_mask is not None else "op_or_full",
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
