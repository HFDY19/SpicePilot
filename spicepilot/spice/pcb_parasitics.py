"""PCB Trace Parasitics Back-Annotation Engine (Pre-Layout vs Post-Layout SPICE Comparison)."""

from __future__ import annotations

import re
from typing import Any

from spicepilot.spice.backend import run_spice_simulation
from spicepilot.spice.lceda_topology import _sanitize_node
from spicepilot.spice.metrics import extract_metrics
from spicepilot.spice.parser import format_eng_value
from spicepilot.spice.plotter import extract_chart_series


def estimate_trace_parasitics(
    length_mm: float,
    width_mm: float = 0.25,
    copper_oz: float = 1.0,
    vias: int = 0,
) -> dict[str, Any]:
    """Estimate microstrip PCB trace inductance (nH), DC resistance (Ohm), and stray capacitance (pF)."""
    length = max(0.1, float(length_mm))
    width = max(0.05, float(width_mm))
    oz = max(0.5, float(copper_oz))
    n_vias = max(0, int(vias))

    # Typical FR4 1oz Cu microstrip estimates (~0.85 nH/mm + 0.6 nH/via, 0.49 mOhm/sq, ~0.08 pF/mm)
    l_nh = 0.85 * length + 0.6 * n_vias
    r_ohm = (0.49e-3 / oz) * (length / width) + 0.002 * n_vias
    c_pf = 0.08 * length * ((width / 0.25) ** 0.3) + 0.3 * n_vias

    return {
        "length_mm": round(length, 2),
        "width_mm": round(width, 3),
        "copper_oz": oz,
        "vias": n_vias,
        "L_nh": round(l_nh, 3),
        "R_ohm": round(r_ohm, 5),
        "C_pf": round(c_pf, 3),
        "L_spice": format_eng_value(l_nh * 1e-9, sig_figs=3),
        "R_spice": format_eng_value(r_ohm, sig_figs=3),
        "C_spice": format_eng_value(c_pf * 1e-12, sig_figs=3),
        "assumptions": {
            "stackup": "FR4 1.6mm 标准微带线近似 (Er≈4.4)",
            "copper_oz": oz,
            "length_mm": round(length, 2),
            "width_mm": round(width, 3),
            "vias": n_vias,
            "model_scope": "单段集总 R-L-C 寄生估算（~0.85 nH/mm + 0.6 nH/via）",
            "unmodeled_effects": "未建模完整地平面回流路径、相邻走线互耦与分支拓扑色散",
        },
    }


def inject_pcb_parasitics(
    netlist: str,
    trace_specs: list[dict[str, Any]],
    output_node: str | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Inject lumped PCB trace R/L/C parasitics onto specified schematic nets for Post-Layout simulation.

    Physically separates the upstream driver on `net` from downstream load/shunt branches by inserting
    `R_pcb` + `L_pcb` in series and attaching stray `C_pcb` at the downstream `split_node`.
    """
    lines = netlist.splitlines()
    injected_info: list[dict[str, Any]] = []
    extra_lines: list[str] = []
    out_low = (output_node or "").strip().lower()

    for idx, spec in enumerate(trace_specs, start=1):
        raw_net = str(spec.get("net") or "").strip()
        if not raw_net:
            continue
        san_net = _sanitize_node(raw_net).lower()
        raw_low = raw_net.lower()
        if san_net in ("0", "gnd", "nc") or raw_low in ("0", "gnd"):
            continue
        est = estimate_trace_parasitics(
            length_mm=float(spec.get("length_mm", 25.0)),
            width_mm=float(spec.get("width_mm", 0.25)),
            copper_oz=float(spec.get("copper_oz", 1.0)),
            vias=int(spec.get("vias", 1)),
        )

        # Match either sanitized LCEDA node name (e.g. '+5V' -> 'pos5v') or literal raw net name
        def _collect_touching(target_net: str) -> list[tuple[int, list[str], int, bool]]:
            found_list: list[tuple[int, list[str], int, bool]] = []
            in_subckt = False
            for li, line in enumerate(lines):
                s = line.strip()
                low = s.lower()
                if li == 0 or not s or s.startswith("*"):
                    continue
                if low.startswith(".subckt"):
                    in_subckt = True
                    continue
                if low.startswith(".ends"):
                    in_subckt = False
                    continue
                if in_subckt or low.startswith("."):
                    continue
                parts = s.split()
                if len(parts) < 3:
                    continue
                kind = parts[0][0].upper()
                if kind in ("V", "I", "E", "G", "B", "R", "C", "L", "D"):
                    pin_end = 3
                elif kind in ("S", "M"):
                    pin_end = 5
                elif kind == "Q":
                    pin_end = 4
                elif kind == "X":
                    pin_end = len(parts) - 1
                else:
                    continue

                pin_slots = [pi for pi in range(1, min(pin_end, len(parts))) if parts[pi].lower() == target_net]
                if not pin_slots:
                    continue
                other_pins = [parts[pi].lower() for pi in range(1, min(pin_end, len(parts))) if pi not in pin_slots]
                is_shunt_to_gnd = kind in ("R", "C", "D") and ("0" in other_pins or "gnd" in other_pins)
                is_load_name = parts[0].upper() in ("RLOAD", "RL", "R_LOAD", "ILOAD")
                is_driver = (
                    kind in ("V", "I", "S", "E", "B")
                    or (kind == "X" and pin_slots[-1] == pin_end - 1)
                    or (not is_shunt_to_gnd and not is_load_name and kind in ("R", "L"))
                )
                found_list.append((li, parts, pin_slots[0], is_driver))
            return found_list

        net = san_net
        touching = _collect_touching(san_net)
        if not touching and raw_low != san_net:
            alt_touching = _collect_touching(raw_low)
            if alt_touching:
                net = raw_low
                touching = alt_touching

        if not touching:
            injected_info.append(
                {
                    "net": san_net,
                    "raw_net": raw_net,
                    "post_node": None,
                    "injected": False,
                    "mode": "not_found",
                    "error": f"目标网络 '{raw_net}' (归一化 '{san_net}') 在网表中未找到任何连接器件，已拒绝静默挂载悬空寄生电容。",
                    **est,
                }
            )
            continue

        mid_r = f"pcb_{net}_r{idx}"
        split_node = f"pcb_{net}_post{idx}"

        # Keep upstream driver(s) on `net`, move downstream/load branches onto `split_node`
        downstream_indices: list[int] = []
        if len(touching) >= 2:
            drivers = [t for t in touching if t[3]]
            loads = [t for t in touching if not t[3]]
            if loads:
                # Move all downstream loads (e.g. C1 + Rload on output net, or D1) onto split_node
                downstream_indices = [t[0] for t in loads]
                # If net is a switching/intermediate node (not output_node) driven by V/S/X, also move series L/R downstream
                if net != out_low and any(t[1][0][0].upper() in ("V", "I", "S", "X") for t in drivers):
                    for t in drivers:
                        if t[1][0][0].upper() in ("L", "R"):
                            downstream_indices.append(t[0])
            else:
                # All branches look like series elements: keep first driver on `net`, move remaining downstream
                downstream_indices = [t[0] for t in touching[1:]]

        moved_refs: list[str] = []
        for li, parts, _first_pi, _is_drv in touching:
            if li not in downstream_indices:
                continue
            kind = parts[0][0].upper()
            pin_end = 3 if kind in ("R", "C", "L", "D", "V", "I") else (5 if kind in ("S", "M") else len(parts) - 1)
            for pi in range(1, min(pin_end, len(parts))):
                if parts[pi].lower() == net:
                    parts[pi] = split_node
            lines[li] = " ".join(parts)
            moved_refs.append(parts[0])

        if moved_refs:
            extra_lines.append(f"R_pcb_{idx} {net} {mid_r} {est['R_spice']}")
            extra_lines.append(f"L_pcb_{idx} {mid_r} {split_node} {est['L_spice']}")
            extra_lines.append(f"C_pcb_{idx} {split_node} 0 {est['C_spice']}")
            injected_info.append(
                {
                    "net": net,
                    "raw_net": raw_net,
                    "post_node": split_node,
                    "downstream_components": moved_refs,
                    "injected": True,
                    **est,
                }
            )
        else:
            extra_lines.append(f"C_pcb_{idx} {net} 0 {est['C_spice']}")
            injected_info.append(
                {"net": net, "raw_net": raw_net, "post_node": net, "injected": True, "mode": "shunt_only", **est}
            )

    # Insert parasitic elements right before .end
    while lines and lines[-1].strip().lower() == ".end":
        lines.pop()
    if extra_lines:
        lines.append("")
        lines.append("* === Back-Annotated PCB Trace Parasitics (SpicePilot) ===")
        lines.extend(extra_lines)
    lines.append(".end")
    return "\n".join(lines) + "\n", injected_info


def compare_pre_post_layout(
    netlist: str,
    trace_specs: list[dict[str, Any]],
    output_node: str = "out",
    input_node: str | None = None,
    dll_override: str = "",
    bin_override: str = "",
) -> dict[str, Any]:
    """Compare Pre-Layout (ideal schematic) vs Post-Layout (PCB trace parasitics) simulations."""
    if not trace_specs:
        return {"ok": False, "error": "trace_specs must contain at least one net trace specification."}

    pre_sim = run_spice_simulation(netlist, dll_override=dll_override, bin_override=bin_override)
    if not pre_sim.ok:
        return {"ok": False, "error": f"Pre-layout simulation failed: {pre_sim.errors}"}
    pre_m = extract_metrics(pre_sim, output_node=output_node, input_node=input_node).get("primary", {})
    pre_chart = extract_chart_series(pre_sim, output_node=output_node, input_node=input_node)

    post_net, par_summary = inject_pcb_parasitics(netlist, trace_specs, output_node=output_node)
    injected_any = any(info.get("injected") for info in par_summary)
    if not injected_any:
        missing_errs = [str(info.get("error") or info.get("raw_net")) for info in par_summary]
        return {
            "ok": False,
            "error": "；".join(missing_errs) or "指定的 PCB 走线网络在网表中未找到，未注入寄生参数。",
            "parasitic_summary": par_summary,
            "post_netlist": post_net,
        }
    # If the output_node itself was split by a PCB trace, measure the load end (post_node) of the trace!
    out_san = _sanitize_node(output_node).lower()
    effective_post_out = output_node
    for info in par_summary:
        if info.get("injected") and str(info.get("net", "")).lower() in (output_node.strip().lower(), out_san) and info.get("post_node"):
            effective_post_out = str(info["post_node"])
            break

    post_sim = run_spice_simulation(post_net, dll_override=dll_override, bin_override=bin_override)
    if not post_sim.ok:
        return {"ok": False, "error": f"Post-layout simulation failed: {post_sim.errors}", "post_netlist": post_net}
    post_m = extract_metrics(post_sim, output_node=effective_post_out, input_node=input_node).get("primary", {})
    post_chart = extract_chart_series(post_sim, output_node=effective_post_out, input_node=input_node)

    deltas: list[str] = []
    for k, label in (
        ("f_3db_hz", "截止频率"),
        ("peaking_db", "谐振峰"),
        ("ripple_mv", "输出纹波"),
        ("overshoot_pct", "过冲"),
        ("v_steady_mean_v", "稳态电压"),
    ):
        v0, v1 = pre_m.get(k), post_m.get(k)
        if isinstance(v0, (int, float)) and isinstance(v1, (int, float)) and abs(v1 - v0) > 1e-4:
            deltas.append(f"{label}: {v0} → {v1} ({v1 - v0:+.3g})")

    return {
        "ok": True,
        "pre_output_node": output_node,
        "post_output_node": effective_post_out,
        "pre_metrics": pre_m,
        "post_metrics": post_m,
        "pre_chart": pre_chart,
        "post_chart": post_chart,
        "parasitic_summary": par_summary,
        "delta_summary_zh": "；".join(deltas) if deltas else "注入 PCB 走线寄生参数后关键指标变化微小，布局鲁棒性良好。",
        "post_netlist": post_net,
    }
