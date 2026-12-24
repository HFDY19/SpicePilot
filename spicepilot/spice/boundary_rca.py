"""Extreme boundary search (temperature / load / dual-sided tolerance + active drift), separated 3-axis RCA, and reproducible project packaging."""

from __future__ import annotations

import json
import re
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from spicepilot.spice.analysis import _metric_passes_bounds
from spicepilot.spice.backend import run_spice_simulation
from spicepilot.spice.eda_bridge import generate_bom_diff
from spicepilot.spice.metrics import extract_metrics
from spicepilot.spice.parser import (
    format_eng_value,
    join_spice_continuations,
    parse_eng_value,
    parse_netlist,
    update_netlist_values,
)
from spicepilot.spice.plotter import plot_simulation


def inject_realistic_tempcos(
    netlist: str,
    r_tc1: float = 100e-6,
    c_tc1: float = -600e-6,
    l_tc1: float = 300e-6,
    only_designator: str | None = None,
    dielectric_hints: dict[str, str] | None = None,
) -> str:
    """Append realistic physical temperature coefficients (tc1/tc2) to top-level R/C/L components.

    Distinguishes C0G/NP0 (near-zero 30 ppm/°C) vs EIA X7R (±15% over -55~125°C, tc1=-600ppm/°C, tc2=-9e-6/°C²)
    vs X5R. Default resistor tc1=+100ppm/°C matches thick-film 1% specs and report documentation.
    """
    tc_map = {"R": f"tc1={r_tc1:.6g}", "L": f"tc1={l_tc1:.6g}"}
    only_u = only_designator.strip().upper() if only_designator else None
    hints = {k.upper(): v.upper() for k, v in (dielectric_hints or {}).items()}
    out_lines: list[str] = []
    in_subckt = False

    for idx, line in enumerate(netlist.splitlines(), start=1):
        s = line.strip()
        low = s.lower()
        if idx == 1 or not s or s.startswith("*"):
            out_lines.append(line)
            continue
        if low.startswith(".subckt"):
            in_subckt = True
            out_lines.append(line)
            continue
        if low.startswith(".ends"):
            in_subckt = False
            out_lines.append(line)
            continue
        if in_subckt or low.startswith("."):
            out_lines.append(line)
            continue

        parts = s.split()
        if len(parts) >= 4:
            ref_u = parts[0].upper()
            kind = ref_u[0]
            if (only_u is None or ref_u == only_u) and "tc1=" not in low and "tc=" not in low:
                if kind in tc_map:
                    out_lines.append(f"{line} {tc_map[kind]}")
                    continue
                if kind == "C":
                    diel = hints.get(ref_u, "")
                    if any(tag in (diel + " " + line.upper()) for tag in ("C0G", "NP0")):
                        out_lines.append(f"{line} tc1=3e-5")
                    elif "X5R" in (diel + " " + line.upper()):
                        out_lines.append(f"{line} tc1=-1e-3 tc2=-1.6e-5")
                    else:
                        # Realistic EIA X7R linear+parabolic drift (~-15% at 125°C, within ±15% over -55~125°C)
                        out_lines.append(f"{line} tc1={c_tc1:.6g} tc2=-9e-6")
                    continue
        out_lines.append(line)
    return "\n".join(out_lines) + "\n"


def _set_temp_directive(netlist: str, temp_c: float) -> str:
    cleaned = "\n".join(
        line for line in netlist.splitlines() if not line.strip().lower().startswith(".temp ")
    )
    injected = re.sub(r"(?im)^\s*\.end\s*$", f".temp {temp_c:.2f}\n.end", cleaned)
    if ".temp " not in injected.lower():
        injected = cleaned + f"\n.temp {temp_c:.2f}\n.end\n"
    return injected


def _spec_violation_score(
    primary: dict[str, Any],
    spec_bounds: dict[str, dict[str, float]],
) -> float:
    score = 0.0
    for key, rule in spec_bounds.items():
        val = primary.get(key)
        if not isinstance(val, (int, float)):
            score += 10.0
            continue
        lo = rule.get("min")
        hi = rule.get("max")
        if lo is not None and val < lo:
            score += (lo - val) / max(abs(lo), 1.0)
        if hi is not None and val > hi:
            score += (val - hi) / max(abs(hi), 1.0)
    return float(score)


def _primary_metric_distance(
    base_primary: dict[str, Any],
    cand_primary: dict[str, Any],
    spec_bounds: dict[str, dict[str, float]],
) -> tuple[float, str, float]:
    keys = list(spec_bounds.keys()) or [
        k for k in ("f_3db_hz", "dc_gain_db", "ripple_mv", "v_steady_mean_v", "overshoot_pct")
        if isinstance(base_primary.get(k), (int, float))
    ]
    best_rel = 0.0
    best_key = keys[0] if keys else "unknown"
    best_delta = 0.0
    for k in keys:
        b = base_primary.get(k)
        c = cand_primary.get(k)
        if isinstance(b, (int, float)) and isinstance(c, (int, float)):
            delta = float(c - b)
            rel = abs(delta) / max(abs(b), 1.0)
            if rel >= best_rel:
                best_rel = rel
                best_key = k
                best_delta = delta
    return best_rel, best_key, best_delta


def _perturb_active_device_model(
    netlist: str,
    designator: str,
    kind: str,
    model_name: str,
    scale: float,
) -> tuple[str | None, str]:
    """Per-instance isolated perturbation: clones model/subckt for ONLY `designator` so shared models aren't coupled."""
    safe_des = re.sub(r"[^A-Za-z0-9_]", "_", designator)
    clone_name = f"{model_name}_pert_{safe_des}"

    def _rebind_instance(net: str) -> str:
        out_lines = []
        in_sub = False
        for li, line in enumerate(net.splitlines()):
            s = line.strip()
            low = s.lower()
            if li == 0 or not s or s.startswith("*"):
                out_lines.append(line)
                continue
            if low.startswith(".subckt"):
                in_sub = True
                out_lines.append(line)
                continue
            if low.startswith(".ends"):
                in_sub = False
                out_lines.append(line)
                continue
            if not in_sub:
                parts = s.split()
                if parts and parts[0].upper() == designator.upper():
                    for j in range(len(parts) - 1, 0, -1):
                        if parts[j].upper() == model_name.upper():
                            parts[j] = clone_name
                            line = " ".join(parts)
                            break
            out_lines.append(line)
        return "\n".join(out_lines) + "\n"

    def _inject_before_end(net: str, block: str) -> str:
        if re.search(r"(?im)^\s*\.end\s*$", net):
            return re.sub(r"(?im)^\s*\.end\s*$", f"\n{block}\n.end", net, count=1)
        return net.rstrip() + f"\n{block}\n.end\n"

    if kind == "X":
        sub_pat = re.compile(
            rf"(?ims)^\.subckt\s+{re.escape(model_name)}\b(.*?)^\.ends(?:\s+{re.escape(model_name)})?[^\n]*",
        )
        m = sub_pat.search(netlist)
        if m:
            orig_block = m.group(0)
            cp_pat = re.compile(r"(?im)^(Cp\s+\S+\s+\S+\s+)([^\s]+)")
            mc = cp_pat.search(orig_block)
            if mc:
                try:
                    old_v = parse_eng_value(mc.group(2))
                    new_v = format_eng_value(old_v * scale, sig_figs=4)
                    cloned = re.sub(rf"(?i)^(\.subckt\s+){re.escape(model_name)}\b", rf"\g<1>{clone_name}", orig_block, count=1)
                    cloned = re.sub(rf"(?im)^(\.ends\s+){re.escape(model_name)}\b", rf"\g<1>{clone_name}", cloned)
                    cloned = cp_pat.sub(rf"\g<1>{new_v}", cloned, count=1)
                    return _inject_before_end(_rebind_instance(netlist), cloned), f"GBW/Cp({mc.group(2)}->{new_v})"
                except ValueError:
                    return None, ""
    elif kind in ("D", "Q", "M"):
        # Join SPICE '+' continuation lines so multi-line .model blocks are matched cleanly
        joined_net = "\n".join(line_txt for _ln, line_txt in join_spice_continuations(netlist))
        mod_pat = re.compile(rf"(?im)^\.model\s+{re.escape(model_name)}\s+\w+\s*\([^\n]+\)")
        m = mod_pat.search(joined_net)
        if m:
            orig_line = m.group(0)
            param_key = "RS" if kind == "D" else ("BF" if kind == "Q" else "VTO")
            pp = re.compile(rf"(?i)(\b{param_key}\s*=\s*)([^\s\)]+)")
            mp = pp.search(orig_line)
            if mp:
                try:
                    old_v = parse_eng_value(mp.group(2))
                    new_v = format_eng_value(old_v * scale, sig_figs=4)
                    cloned = re.sub(rf"(?i)^(\.model\s+){re.escape(model_name)}\b", rf"\g<1>{clone_name}", orig_line, count=1)
                    cloned = pp.sub(rf"\g<1>{new_v}", cloned, count=1)
                    return _inject_before_end(_rebind_instance(netlist), cloned), f"{kind} {param_key}({mp.group(2)}->{new_v})"
                except ValueError:
                    return None, ""
    return None, ""


def search_failure_boundaries(
    netlist: str,
    spec_bounds: dict[str, dict[str, float]],
    output_node: str = "out",
    input_node: str | None = None,
    load_component: str | None = None,
    r_tol_pct: float = 5.0,
    c_tol_pct: float = 10.0,
    l_tol_pct: float = 10.0,
    temp_min: float = -40.0,
    temp_max: float = 125.0,
    max_workers: int = 4,
    dll_override: str = "",
    bin_override: str = "",
) -> dict[str, Any]:
    """Search extreme temperature, load, and dual-sided worst-case tolerance boundaries (including active drift)."""
    summary = parse_netlist(netlist)
    nom_sim = run_spice_simulation(netlist, dll_override=dll_override, bin_override=bin_override)
    if not nom_sim.ok:
        return {"ok": False, "error": f"Nominal simulation failed: {nom_sim.errors}"}
    nom_m = extract_metrics(nom_sim, output_node=output_node, input_node=input_node)
    nom_primary = nom_m.get("primary", {})
    nom_passed, nom_failures = _metric_passes_bounds(nom_primary, spec_bounds)

    # ------------------------------------------------------------------
    # 1. Extreme Temperature Boundary Search (-40°C ~ 125°C) + Per-Component Temp Attribution
    # ------------------------------------------------------------------
    tc_netlist = inject_realistic_tempcos(netlist)
    temp_grid = [round(float(t), 1) for t in np.linspace(temp_min, temp_max, 7)]
    if 25.0 not in temp_grid and temp_min <= 25.0 <= temp_max:
        temp_grid.append(25.0)
        temp_grid.sort()

    def _eval_temp(t_c: float) -> dict[str, Any]:
        sim = run_spice_simulation(
            _set_temp_directive(tc_netlist, t_c),
            dll_override=dll_override,
            bin_override=bin_override,
        )
        m = extract_metrics(sim, output_node=output_node, input_node=input_node)
        prim = m.get("primary", {})
        passed, fails = _metric_passes_bounds(prim, spec_bounds) if m.get("ok") else (False, ["sim_failed"])
        return {
            "temp_c": round(t_c, 1),
            "ok": bool(m.get("ok")),
            "passed": passed,
            "failures": fails,
            "violation": _spec_violation_score(prim, spec_bounds),
            "primary": prim,
        }

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        temp_points = list(pool.map(_eval_temp, temp_grid))

    # Binary search refinement on ALL pass<->fail transitions (captures both low-temp and high-temp failure bounds!)
    failure_thresholds_c: list[float] = []
    base_temp_len = len(temp_points)
    for idx in range(base_temp_len - 1):
        p0, p1 = temp_points[idx], temp_points[idx + 1]
        if p0["passed"] != p1["passed"]:
            lo_t, hi_t = p0["temp_c"], p1["temp_c"]
            lo_pass = p0["passed"]
            for _ in range(3):
                mid_t = (lo_t + hi_t) / 2.0
                mid_pt = _eval_temp(mid_t)
                temp_points.append(mid_pt)
                if mid_pt["passed"] == lo_pass:
                    lo_t = mid_t
                else:
                    hi_t = mid_t
            failure_thresholds_c.append(round(hi_t if lo_pass else lo_t, 1))
    failure_threshold_c = failure_thresholds_c[0] if failure_thresholds_c else None

    temp_points.sort(key=lambda x: x["temp_c"])
    passing_temps = [p["temp_c"] for p in temp_points if p["passed"]]

    # P1: Segment contiguous passing temperature intervals so a mid-range failure is NEVER merged into one safe range!
    safe_ranges_c: list[list[float]] = []
    cur_start: float | None = None
    cur_end: float | None = None
    for pt in temp_points:
        if pt["passed"]:
            if cur_start is None:
                cur_start = pt["temp_c"]
            cur_end = pt["temp_c"]
        else:
            if cur_start is not None and cur_end is not None:
                safe_ranges_c.append([cur_start, cur_end])
            cur_start, cur_end = None, None
    if cur_start is not None and cur_end is not None:
        safe_ranges_c.append([cur_start, cur_end])

    worst_temp_pt = max(temp_points, key=lambda p: (p["violation"], abs(p["temp_c"] - 25.0)))
    probe_temp = worst_temp_pt["temp_c"] if abs(worst_temp_pt["temp_c"] - 25.0) >= 15.0 else temp_max

    # Dedicated Temperature Attribution: isolate each passive's tc1 & intrinsic active temp drift at probe_temp!
    temp_attr_tasks: list[tuple[str, str, str]] = []
    for comp in summary.components:
        if comp.kind in ("R", "C", "L"):
            temp_attr_tasks.append((comp.name, comp.kind, inject_realistic_tempcos(netlist, only_designator=comp.name)))
    # Also test intrinsic semiconductor/subckt temperature drift alone (no passive tempcos)
    if any(c.kind in ("D", "Q", "M", "X") for c in summary.components):
        temp_attr_tasks.append(("ACTIVE_SEMIS", "ACTIVE", netlist))

    def _eval_temp_attr(item: tuple[str, str, str]) -> dict[str, Any]:
        des, kind, net_t = item
        sim = run_spice_simulation(_set_temp_directive(net_t, probe_temp), dll_override=dll_override, bin_override=bin_override)
        prim = extract_metrics(sim, output_node=output_node, input_node=input_node).get("primary", {}) if sim.ok else {}
        rel, mk, delta = _primary_metric_distance(nom_primary, prim, spec_bounds)
        return {
            "designator": des,
            "kind": kind,
            "probe_temp_c": probe_temp,
            "rel_drift": round(rel, 5),
            "metric": mk,
            "delta": round(delta, 4),
        }

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        temp_oat = list(pool.map(_eval_temp_attr, temp_attr_tasks))

    temp_result = {
        "passed_all": all(p["passed"] for p in temp_points),
        "safe_range_c": safe_ranges_c[0] if len(safe_ranges_c) == 1 else ([min(passing_temps), max(passing_temps)] if passing_temps and not safe_ranges_c else (safe_ranges_c[0] if safe_ranges_c else None)),
        "safe_ranges_c": safe_ranges_c,
        "has_discontinuous_pass_bands": len(safe_ranges_c) > 1,
        "failure_threshold_c": failure_threshold_c,
        "failure_thresholds_c": failure_thresholds_c,
        "worst_temp_c": worst_temp_pt["temp_c"],
        "worst_failures": worst_temp_pt["failures"],
        "worst_metrics": worst_temp_pt["primary"],
        "temp_oat": temp_oat,
        "points": temp_points,
    }

    # ------------------------------------------------------------------
    # 2. Extreme Load Boundary Search (Rload / RL / Iload)
    # ------------------------------------------------------------------
    detected_load = load_component
    if not detected_load:
        for comp in summary.components:
            if comp.name.upper() in ("RLOAD", "RL", "R_LOAD", "ILOAD"):
                detected_load = comp.name
                break

    load_result: dict[str, Any] = {"found": False, "component": None, "points": []}
    if detected_load:
        load_comp = next((c for c in summary.components if c.name.upper() == detected_load.upper()), None)
        if load_comp and load_comp.kind == "R":
            try:
                nom_load_val = parse_eng_value(load_comp.value.split()[0])
                multipliers = [0.2, 0.35, 0.5, 0.75, 1.0, 1.5, 2.5, 5.0]

                def _eval_load(mult: float) -> dict[str, Any]:
                    val_num = nom_load_val * mult
                    val_str = format_eng_value(val_num, sig_figs=3)
                    cand_net, _ = update_netlist_values(netlist, {load_comp.name: val_str})
                    sim = run_spice_simulation(cand_net, dll_override=dll_override, bin_override=bin_override)
                    m = extract_metrics(sim, output_node=output_node, input_node=input_node)
                    prim = m.get("primary", {})
                    passed, fails = _metric_passes_bounds(prim, spec_bounds) if m.get("ok") else (False, ["sim_failed"])
                    return {
                        "multiplier": mult,
                        "value_str": val_str,
                        "value_num": val_num,
                        "ok": bool(m.get("ok")),
                        "passed": passed,
                        "failures": fails,
                        "violation": _spec_violation_score(prim, spec_bounds),
                        "primary": prim,
                    }

                with ThreadPoolExecutor(max_workers=max_workers) as pool:
                    load_pts = list(pool.map(_eval_load, multipliers))

                fail_load_thresholds: list[str] = []
                base_ld_len = len(load_pts)
                for idx in range(base_ld_len - 1):
                    p0, p1 = load_pts[idx], load_pts[idx + 1]
                    if p0["passed"] != p1["passed"]:
                        lo_m, hi_m = p0["multiplier"], p1["multiplier"]
                        lo_pass = p0["passed"]
                        for _ in range(3):
                            mid_m = (lo_m + hi_m) / 2.0
                            mid_pt = _eval_load(mid_m)
                            load_pts.append(mid_pt)
                            if mid_pt["passed"] == lo_pass:
                                lo_m = mid_m
                            else:
                                hi_m = mid_m
                        thresh_m = hi_m if lo_pass else lo_m
                        fail_load_thresholds.append(format_eng_value(nom_load_val * thresh_m, sig_figs=3))
                fail_load_thresh = fail_load_thresholds[0] if fail_load_thresholds else None

                load_pts.sort(key=lambda x: x["value_num"])
                safe_loads = [p["value_str"] for p in load_pts if p["passed"]]
                worst_load = max(load_pts, key=lambda p: p["violation"])
                rel_ld, mk_ld, d_ld = _primary_metric_distance(nom_primary, worst_load["primary"], spec_bounds)
                load_result = {
                    "found": True,
                    "component": load_comp.name,
                    "nominal_value": load_comp.value.split()[0],
                    "passed_all": all(p["passed"] for p in load_pts),
                    "safe_range": [safe_loads[0], safe_loads[-1]] if safe_loads else None,
                    "failure_threshold_value": fail_load_thresh,
                    "failure_thresholds": fail_load_thresholds,
                    "worst_point": worst_load,
                    "worst_rel_impact": round(rel_ld, 5),
                    "most_affected_metric": mk_ld,
                    "metric_delta": round(d_ld, 4),
                    "points": load_pts,
                }
            except ValueError:
                pass

    # ------------------------------------------------------------------
    # 3. OAT Sensitivity (Passive + Active Device Perturbation) & Dual-Sided Worst-Case Corners
    # ------------------------------------------------------------------
    tol_map = {"R": r_tol_pct / 100.0, "C": c_tol_pct / 100.0, "L": l_tol_pct / 100.0}
    passives: list[tuple[str, str, float, float, list[str]]] = []
    actives: list[tuple[str, str, str, list[str]]] = []
    for comp in summary.components:
        if comp.kind in tol_map and tol_map[comp.kind] > 0:
            try:
                nom_v = parse_eng_value(comp.value.split()[0])
                if nom_v > 0:
                    passives.append((comp.name, comp.kind, nom_v, tol_map[comp.kind], comp.nodes))
            except ValueError:
                continue
        elif comp.kind in ("X", "D", "Q", "M"):
            actives.append((comp.name, comp.kind, comp.value.split()[-1], comp.nodes))

    primary_spec_key = next(iter(spec_bounds.keys()), None)

    def _eval_oat(item: tuple[str, str, float, float, list[str]]) -> dict[str, Any]:
        name, kind, nom_v, tol, nodes = item
        plus_str = format_eng_value(nom_v * (1.0 + tol), sig_figs=4)
        minus_str = format_eng_value(nom_v * (1.0 - tol), sig_figs=4)

        net_p, _ = update_netlist_values(netlist, {name: plus_str})
        net_m, _ = update_netlist_values(netlist, {name: minus_str})
        sim_p = run_spice_simulation(net_p, dll_override=dll_override, bin_override=bin_override)
        sim_m = run_spice_simulation(net_m, dll_override=dll_override, bin_override=bin_override)
        mp = extract_metrics(sim_p, output_node=output_node, input_node=input_node).get("primary", {}) if sim_p.ok else {}
        mm = extract_metrics(sim_m, output_node=output_node, input_node=input_node).get("primary", {}) if sim_m.ok else {}

        rel_p, key_p, delta_p = _primary_metric_distance(nom_primary, mp, spec_bounds)
        rel_m, key_m, delta_m = _primary_metric_distance(nom_primary, mm, spec_bounds)
        viol_p = _spec_violation_score(mp, spec_bounds)
        viol_m = _spec_violation_score(mm, spec_bounds)

        # Signed direction per spec metric (enables true multi-metric worst-case corners!)
        dir_by_metric: dict[str, tuple[str, str]] = {}
        for sk in (list(spec_bounds.keys()) or [key_p]):
            vp_v = mp.get(sk) if isinstance(mp.get(sk), (int, float)) else 0.0
            vm_v = mm.get(sk) if isinstance(mm.get(sk), (int, float)) else 0.0
            hd = "+" if vp_v >= vm_v else "-"
            ld = "-" if hd == "+" else "+"
            dir_by_metric[sk] = (hd, ld)

        k_ref = primary_spec_key or key_p
        high_dir, low_dir = dir_by_metric.get(k_ref, ("+", "-"))

        worst_dir = "+" if (viol_p, rel_p) >= (viol_m, rel_m) else "-"
        worst_rel = max(rel_p, rel_m)
        worst_key = key_p if worst_dir == "+" else key_m
        worst_delta = delta_p if worst_dir == "+" else delta_m

        return {
            "designator": name,
            "kind": kind,
            "nominal_value": format_eng_value(nom_v, sig_figs=3),
            "tol_pct": round(tol * 100.0, 2),
            "nodes": nodes,
            "high_direction": high_dir,
            "low_direction": low_dir,
            "dir_by_metric": dir_by_metric,
            "worst_direction": worst_dir,
            "worst_value": plus_str if worst_dir == "+" else minus_str,
            "max_rel_impact": round(worst_rel, 5),
            "most_affected_metric": worst_key,
            "metric_delta": round(worst_delta, 4),
            "plus_violation": round(viol_p, 5),
            "minus_violation": round(viol_m, 5),
            "sensitivity": round((rel_p + rel_m) / (2.0 * max(tol, 1e-6)), 3),
        }

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        oat_results = list(pool.map(_eval_oat, passives))

    # Active device parameter perturbation (GBW/Cp ±15%, Diode RS ±25%, BJT BF ±20%)
    active_oat: list[dict[str, Any]] = []
    for des, kind, mname, nodes in actives:
        tol_a = 0.15 if kind == "X" else (0.25 if kind == "D" else 0.20)
        net_p, desc_p = _perturb_active_device_model(netlist, des, kind, mname, 1.0 + tol_a)
        net_m, desc_m = _perturb_active_device_model(netlist, des, kind, mname, 1.0 - tol_a)
        if not net_p or not net_m:
            continue
        sim_p = run_spice_simulation(net_p, dll_override=dll_override, bin_override=bin_override)
        sim_m = run_spice_simulation(net_m, dll_override=dll_override, bin_override=bin_override)
        mp = extract_metrics(sim_p, output_node=output_node, input_node=input_node).get("primary", {}) if sim_p.ok else {}
        mm = extract_metrics(sim_m, output_node=output_node, input_node=input_node).get("primary", {}) if sim_m.ok else {}
        rel_p, key_p, delta_p = _primary_metric_distance(nom_primary, mp, spec_bounds)
        rel_m, key_m, delta_m = _primary_metric_distance(nom_primary, mm, spec_bounds)
        worst_dir = "+" if rel_p >= rel_m else "-"
        active_oat.append(
            {
                "designator": des,
                "kind": kind,
                "nominal_value": mname,
                "tol_pct": round(tol_a * 100.0, 1),
                "nodes": nodes,
                "perturbation": desc_p if worst_dir == "+" else desc_m,
                "worst_direction": worst_dir,
                "max_rel_impact": round(max(rel_p, rel_m), 5),
                "most_affected_metric": key_p if worst_dir == "+" else key_m,
                "metric_delta": round(delta_p if worst_dir == "+" else delta_m, 4),
                "sensitivity": round((rel_p + rel_m) / (2.0 * tol_a), 3),
            }
        )

    # Multi-metric Dual-Sided Worst-Case Corners across tolerance scales!
    spec_metric_keys = list(spec_bounds.keys()) or ([primary_spec_key] if primary_spec_key else [])
    tol_scales = [0.5, 1.0, 1.5, 2.0]
    corner_points: list[dict[str, Any]] = []
    wc_1x_high: dict[str, Any] = {}
    wc_1x_low: dict[str, Any] = {}
    corners_by_metric_1x: dict[str, Any] = {}

    for scale in tol_scales:
        scale_all_pass = True
        scale_high: dict[str, Any] = {}
        scale_low: dict[str, Any] = {}
        for m_idx, mk in enumerate(spec_metric_keys or ["default"]):
            upd_high: dict[str, str] = {}
            upd_low: dict[str, str] = {}
            for item, oat in zip(passives, oat_results):
                name, _k, nom_v, tol, _nodes = item
                hd, ld = (oat.get("dir_by_metric") or {}).get(mk, (oat["high_direction"], oat["low_direction"]))
                sh = 1.0 if hd == "+" else -1.0
                sl = 1.0 if ld == "+" else -1.0
                upd_high[name] = format_eng_value(nom_v * max(0.1, 1.0 + sh * tol * scale), sig_figs=4)
                upd_low[name] = format_eng_value(nom_v * max(0.1, 1.0 + sl * tol * scale), sig_figs=4)

            net_h, _ = update_netlist_values(netlist, upd_high)
            net_l, _ = update_netlist_values(netlist, upd_low)
            sim_h = run_spice_simulation(net_h, dll_override=dll_override, bin_override=bin_override)
            sim_l = run_spice_simulation(net_l, dll_override=dll_override, bin_override=bin_override)
            mh = extract_metrics(sim_h, output_node=output_node, input_node=input_node).get("primary", {}) if sim_h.ok else {}
            ml = extract_metrics(sim_l, output_node=output_node, input_node=input_node).get("primary", {}) if sim_l.ok else {}
            pass_h, fails_h = _metric_passes_bounds(mh, spec_bounds) if sim_h.ok else (False, ["sim_failed"])
            pass_l, fails_l = _metric_passes_bounds(ml, spec_bounds) if sim_l.ok else (False, ["sim_failed"])
            if not (pass_h and pass_l):
                scale_all_pass = False
            h_obj = {"passed": pass_h, "failures": fails_h, "updates": upd_high, "primary": mh}
            l_obj = {"passed": pass_l, "failures": fails_l, "updates": upd_low, "primary": ml}
            if m_idx == 0:
                scale_high, scale_low = h_obj, l_obj
            if abs(scale - 1.0) < 1e-6:
                corners_by_metric_1x[mk] = {"high": h_obj, "low": l_obj, "passed": pass_h and pass_l}

        pt = {
            "tol_scale": scale,
            "passed": scale_all_pass,
            "high_corner": scale_high,
            "low_corner": scale_low,
        }
        corner_points.append(pt)
        if abs(scale - 1.0) < 1e-6:
            wc_1x_high = scale_high
            wc_1x_low = scale_low

    passed_wc_1x = all(c["passed"] for c in corners_by_metric_1x.values()) if corners_by_metric_1x else True
    safe_scales = [p["tol_scale"] for p in corner_points if p["passed"]]
    worst_side = wc_1x_high if not wc_1x_high.get("passed", True) else wc_1x_low

    # P1/P2-2.7: Multi-rail Supply Line Regulation (±10% DC supply voltage check across ALL DC rails,
    # supporting both explicit 'DC <val>' and standard SPICE shorthand 'Vcc vcc 0 5')
    supply_line: dict[str, Any] = {"found": False, "rails": [], "points": []}

    def _extract_pure_dc_voltage(val_str: str) -> float | None:
        up = val_str.upper()
        if any(k in up for k in ("AC", "PULSE", "SIN", "PWL", "EXP", "SFFM")):
            return None
        m_dc = re.search(r"\bDC\s+([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?[a-zA-Z]*)", val_str, re.IGNORECASE)
        if m_dc:
            try:
                return parse_eng_value(m_dc.group(1))
            except ValueError:
                return None
        toks = val_str.split()
        if toks:
            try:
                return parse_eng_value(toks[0])
            except ValueError:
                return None
        return None

    dc_sources = [c for c in summary.components if c.kind == "V" and _extract_pure_dc_voltage(c.value) is not None]
    if dc_sources:
        rails_results: list[dict[str, Any]] = []
        for vsrc in dc_sources:
            v_nom = _extract_pure_dc_voltage(vsrc.value)
            if v_nom is None or abs(v_nom) < 1e-6:
                continue
            s_pts: list[dict[str, Any]] = []
            for factor in (0.9, 1.0, 1.1):
                new_v = f"DC {v_nom * factor:.4g}"
                cand_net = re.sub(
                    rf"(?im)^({re.escape(vsrc.name)}\s+\S+\s+\S+\s+).*$",
                    rf"\g<1>{new_v}",
                    netlist,
                    count=1,
                )
                sim_s = run_spice_simulation(cand_net, dll_override=dll_override, bin_override=bin_override)
                mp_s = extract_metrics(sim_s, output_node=output_node, input_node=input_node).get("primary", {}) if sim_s.ok else {}
                ok_s, fail_s = _metric_passes_bounds(mp_s, spec_bounds) if sim_s.ok else (False, ["sim_failed"])
                s_pts.append({"factor": factor, "voltage_v": round(v_nom * factor, 3), "passed": ok_s, "failures": fail_s, "primary": mp_s})
            rails_results.append(
                {
                    "source": vsrc.name,
                    "nominal_v": v_nom,
                    "passed_all": all(p["passed"] for p in s_pts),
                    "failures_summary": [f"{p['voltage_v']}V: {', '.join(p['failures'])}" for p in s_pts if not p["passed"]],
                    "points": s_pts,
                }
            )
        if rails_results:
            primary_rail = rails_results[0]
            supply_line = {
                "found": True,
                "source": primary_rail["source"],
                "nominal_v": primary_rail["nominal_v"],
                "passed_all": all(r["passed_all"] for r in rails_results),
                "rails": rails_results,
                "points": primary_rail["points"],
            }

    tol_result = {
        "tolerances": {"R_pct": r_tol_pct, "C_pct": c_tol_pct, "L_pct": l_tol_pct},
        "passed_worst_case": passed_wc_1x,
        "max_safe_tol_scale": max(safe_scales) if safe_scales else 0.0,
        "worst_case_high": wc_1x_high,
        "worst_case_low": wc_1x_low,
        "corners_by_metric": corners_by_metric_1x,
        "worst_case_updates": worst_side.get("updates", {}),
        "worst_case_metrics": worst_side.get("primary", {}),
        "worst_case_failures": (wc_1x_high.get("failures", []) + wc_1x_low.get("failures", [])),
        "corner_points": corner_points,
        "oat_results": oat_results,
        "active_oat_results": active_oat,
    }

    return {
        "ok": True,
        "output_node": output_node,
        "spec_bounds": spec_bounds,
        "nominal": {
            "passed": nom_passed,
            "failures": nom_failures,
            "primary": nom_primary,
        },
        "temperature": temp_result,
        "load": load_result,
        "supply_line": supply_line,
        "tolerance": tol_result,
    }


def localize_root_cause(
    netlist: str,
    boundary_result: dict[str, Any],
    spec_bounds: dict[str, dict[str, float]],
    topology_map: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Pinpoint root-cause components & nodes with separated Temperature, Load, and Tolerance attribution."""
    summary = parse_netlist(netlist)
    comp_meta = (topology_map or {}).get("component_map", topology_map or {})
    tol_block = boundary_result.get("tolerance", {})
    oat_list = list(tol_block.get("oat_results", [])) + list(tol_block.get("active_oat_results", []))

    total_impact = sum(max(float(o.get("max_rel_impact", 0.0)), 0.0) for o in oat_list)
    ranked_oat = sorted(oat_list, key=lambda o: float(o.get("max_rel_impact", 0.0)), reverse=True)

    root_components: list[dict[str, Any]] = []
    node_scores: dict[str, dict[str, Any]] = {}

    for rank, o in enumerate(ranked_oat, start=1):
        des = o["designator"]
        impact = float(o.get("max_rel_impact", 0.0))
        contrib_pct = round((impact / total_impact) * 100.0, 1) if total_impact > 1e-9 else 0.0
        # Match XU1 -> U1 in topology map as well
        meta = comp_meta.get(des) or comp_meta.get(des.upper()) or (comp_meta.get(des[1:]) if des.startswith("X") else {}) or {}
        prim_id = meta.get("primitiveId") or f"sim_{des}"
        nets = [n for n in (meta.get("nets") or o.get("nodes") or []) if str(n) != "0"]
        metric_k = o.get("most_affected_metric", "metric")
        delta_v = o.get("metric_delta", 0.0)
        tol_pct = o.get("tol_pct", 5.0)
        wdir = o.get("worst_direction", "+")

        if o["kind"] == "C":
            fix_hint = f"建议改用更低温漂/高精度电容（如 C0G/NP0 ±1%~±5%）或通过闭环重新匹配 {des} 标称值"
        elif o["kind"] == "R":
            fix_hint = f"建议升级为 ±1% (E96) 低温漂贴片电阻（≤50ppm/°C）并微调 {des} 阻值留出裕量"
        elif o["kind"] == "L":
            fix_hint = f"建议增大电感 {des} 感值或选用更低 DCR 功率电感以抑制纹波/压降"
        else:
            fix_hint = f"有源器件 {des}（{o.get('perturbation', o['nominal_value'])}）参数离散显著，建议选用更高 GBW/更低导通压降型号"

        diag = (
            f"器件 {des}（当前 {o['nominal_value']}，±{tol_pct}% 扰动）沿 `{wdir}` 方向偏移时，"
            f"对 `{metric_k}` 造成 {delta_v:+.4g} 变化，灵敏度={o.get('sensitivity', 0)}，容差贡献占比 {contrib_pct}%。"
        )
        root_components.append(
            {
                "rank": rank,
                "designator": des,
                "primitive_id": prim_id,
                "kind": o["kind"],
                "value": o["nominal_value"],
                "contribution_pct": contrib_pct,
                "sensitivity": o.get("sensitivity", 0.0),
                "worst_metric": metric_k,
                "delta_value": delta_v,
                "worst_direction": wdir,
                "connected_nets": nets,
                "diagnosis_zh": diag,
                "suggested_fix_zh": fix_hint,
            }
        )

        for net in nets:
            rec = node_scores.setdefault(net, {"net": net, "score": 0.0, "connected_components": []})
            rec["score"] += contrib_pct
            if des not in rec["connected_components"]:
                rec["connected_components"].append(des)

    # Separated 1: Temperature Attribution
    temp_oat = boundary_result.get("temperature", {}).get("temp_oat", [])
    temp_total = sum(max(float(x.get("rel_drift", 0.0)), 0.0) for x in temp_oat)
    temperature_attribution = []
    for item in sorted(temp_oat, key=lambda x: float(x.get("rel_drift", 0.0)), reverse=True):
        pct = round((float(item.get("rel_drift", 0.0)) / temp_total) * 100.0, 1) if temp_total > 1e-9 else 0.0
        temperature_attribution.append(
            {
                "designator": item["designator"],
                "kind": item["kind"],
                "probe_temp_c": item["probe_temp_c"],
                "temp_contribution_pct": pct,
                "metric": item["metric"],
                "delta": item["delta"],
            }
        )

    # Separated 2: Load Attribution
    load_info = boundary_result.get("load", {})
    load_attribution = {
        "found": bool(load_info.get("found")),
        "component": load_info.get("component"),
        "nominal_value": load_info.get("nominal_value"),
        "passed_all": load_info.get("passed_all"),
        "safe_range": load_info.get("safe_range"),
        "failure_threshold_value": load_info.get("failure_threshold_value"),
        "worst_rel_impact": load_info.get("worst_rel_impact", 0.0),
        "most_affected_metric": load_info.get("most_affected_metric"),
        "metric_delta": load_info.get("metric_delta"),
    }

    # Separated 3: Tolerance Attribution (top components + dual-sided corner status)
    tolerance_attribution = {
        "passed_dual_worst_case": tol_block.get("passed_worst_case"),
        "high_corner_passed": (tol_block.get("worst_case_high") or {}).get("passed"),
        "low_corner_passed": (tol_block.get("worst_case_low") or {}).get("passed"),
        "max_safe_tol_scale": tol_block.get("max_safe_tol_scale"),
        "top_contributors": [
            {"designator": c["designator"], "kind": c["kind"], "contribution_pct": c["contribution_pct"]}
            for c in root_components[:5]
        ],
    }

    out_node = boundary_result.get("output_node", "out")
    if out_node and out_node != "0" and out_node not in node_scores:
        connected = [c.name for c in summary.components if out_node.lower() in [n.lower() for n in c.nodes]]
        node_scores[out_node] = {"net": out_node, "score": 50.0, "connected_components": connected}

    critical_nodes: list[dict[str, Any]] = []
    for rec in sorted(node_scores.values(), key=lambda x: x["score"], reverse=True):
        net = rec["net"]
        score = round(min(100.0, rec["score"]), 1)
        is_out = net.lower() == str(out_node).lower()
        is_fb = "fb" in net.lower()
        role = "输出观测节点" if is_out else ("反馈敏感节点" if is_fb else "关键支路节点")
        risk = "high" if (score >= 45.0 or is_out or is_fb) else ("medium" if score >= 20.0 else "low")
        critical_nodes.append(
            {
                "net": net,
                "role": role,
                "risk_level": risk,
                "impact_score": score,
                "connected_components": rec["connected_components"],
                "diagnosis_zh": f"网络节点 `{net}`（{role}）连接 {', '.join(rec['connected_components'])}，直接承载关键指标偏移。",
            }
        )

    top_comps = [c for c in root_components[:2] if c["contribution_pct"] >= 10.0] or root_components[:1]
    highlight_targets = {
        "primitive_ids": [c["primitive_id"] for c in top_comps],
        "designators": [c["designator"] for c in top_comps],
        "nets": [n["net"] for n in critical_nodes[:2]],
    }

    parts: list[str] = []
    if top_comps:
        names = "、".join(f"{c['designator']} ({c['contribution_pct']}%)" for c in top_comps)
        parts.append(f"容差主要根因器件：{names}")
    if temperature_attribution and temperature_attribution[0]["temp_contribution_pct"] > 0:
        t0 = temperature_attribution[0]
        parts.append(f"温漂主导器件：{t0['designator']} ({t0['temp_contribution_pct']}% @ {t0['probe_temp_c']}°C)")
    if critical_nodes:
        parts.append(f"敏感网络节点：`{critical_nodes[0]['net']}`")
    temp_info = boundary_result.get("temperature", {})
    if temp_info.get("failure_threshold_c") is not None:
        parts.append(f"温度越界阈值约 {temp_info['failure_threshold_c']}°C")
    elif not temp_info.get("passed_all", True):
        parts.append(f"全温区(-40~125°C)均未达标（最差温度 {temp_info.get('worst_temp_c')}°C）")
    if load_info.get("found") and load_info.get("failure_threshold_value"):
        parts.append(f"负载越界阈值 {load_info['component']} ≈ {load_info['failure_threshold_value']}")

    return {
        "ok": True,
        "root_cause_components": root_components,
        "critical_nodes": critical_nodes,
        "temperature_attribution": temperature_attribution,
        "load_attribution": load_attribution,
        "tolerance_attribution": tolerance_attribution,
        "highlight_targets": highlight_targets,
        "summary_zh": "；".join(parts) if parts else "当前电路在扫描边界内无显著越界根因。",
    }


def _plot_boundary_rca_chart(
    save_path: Path,
    boundary_result: dict[str, Any] | None,
    rca_result: dict[str, Any] | None,
) -> Path | None:
    if not boundary_result and not rca_result:
        return None
    plt.style.use("dark_background")
    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(14.5, 4.3), dpi=140)
    fig.patch.set_facecolor("#0f172a")
    for ax in (ax1, ax2, ax3):
        ax.set_facecolor("#1e293b")
        ax.grid(True, alpha=0.25, linestyle="--")

    spec_bounds = (boundary_result or {}).get("spec_bounds", {})
    spec_key = next(iter(spec_bounds.keys()), None)

    # Panel 1: Temperature boundary sweep
    temp_pts = (boundary_result or {}).get("temperature", {}).get("points", [])
    if temp_pts and spec_key:
        xs = [p["temp_c"] for p in temp_pts if isinstance(p["primary"].get(spec_key), (int, float))]
        ys = [p["primary"][spec_key] for p in temp_pts if isinstance(p["primary"].get(spec_key), (int, float))]
        if xs:
            ax1.plot(xs, ys, marker="o", color="#38bdf8", linewidth=2.0, label=spec_key)
            rule = spec_bounds[spec_key]
            if rule.get("min") is not None:
                ax1.axhline(rule["min"], color="#ef4444", linestyle="--", linewidth=1.2, label="Spec Min")
            if rule.get("max") is not None:
                ax1.axhline(rule["max"], color="#f59e0b", linestyle="--", linewidth=1.2, label="Spec Max")
            ax1.set_xlabel("Temperature (°C)", color="#e2e8f0")
            ax1.set_ylabel(spec_key, color="#e2e8f0")
            ax1.set_title("Temperature Boundary", color="#f8fafc", fontsize=10.5)
            ax1.legend(loc="best", facecolor="#0f172a", edgecolor="#334155", fontsize=8)
    else:
        ax1.text(0.5, 0.5, "No Temp Sweep", ha="center", va="center", color="#94a3b8")

    # Panel 2: Load boundary sweep
    load_block = (boundary_result or {}).get("load", {})
    load_pts = load_block.get("points", [])
    if load_block.get("found") and load_pts and spec_key:
        lx = [p["value_num"] for p in load_pts if isinstance(p["primary"].get(spec_key), (int, float))]
        ly = [p["primary"][spec_key] for p in load_pts if isinstance(p["primary"].get(spec_key), (int, float))]
        if lx:
            ax2.semilogx(lx, ly, marker="s", color="#34d399", linewidth=2.0, label=spec_key)
            rule = spec_bounds[spec_key]
            if rule.get("min") is not None:
                ax2.axhline(rule["min"], color="#ef4444", linestyle="--", linewidth=1.2)
            if rule.get("max") is not None:
                ax2.axhline(rule["max"], color="#f59e0b", linestyle="--", linewidth=1.2)
            ax2.set_xlabel(f"{load_block.get('component', 'Rload')} (Ω)", color="#e2e8f0")
            ax2.set_title("Load Boundary", color="#f8fafc", fontsize=10.5)
    else:
        ax2.text(0.5, 0.5, "No Load Sweep", ha="center", va="center", color="#94a3b8")

    # Panel 3: Root-Cause Component Contribution %
    rc_comps = (rca_result or {}).get("root_cause_components", [])[:6]
    if rc_comps:
        labels = [f"{c['designator']} ({c['value']})" for c in rc_comps][::-1]
        vals = [c["contribution_pct"] for c in rc_comps][::-1]
        colors = ["#38bdf8" if v < 40 else "#f59e0b" if v < 65 else "#ef4444" for v in vals]
        ax3.barh(labels, vals, color=colors)
        ax3.set_xlabel("Contribution (%)", color="#e2e8f0")
        ax3.set_title("Root-Cause Ranking", color="#f8fafc", fontsize=10.5)
        ax3.set_xlim(0, max(100.0, max(vals) * 1.15))
    else:
        ax3.text(0.5, 0.5, "No RCA Ranking", ha="center", va="center", color="#94a3b8")

    fig.tight_layout()
    save_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(save_path, dpi=140, facecolor=fig.get_facecolor())
    plt.close(fig)
    return save_path


def export_reproducible_project(
    output_dir: str | Path,
    project_name: str,
    initial_netlist: str,
    final_netlist: str,
    goal: str,
    output_node: str = "out",
    input_node: str | None = None,
    topology: dict[str, Any] | None = None,
    model_completion: dict[str, Any] | None = None,
    boundary_before: dict[str, Any] | None = None,
    boundary_after: dict[str, Any] | None = None,
    rca_result: dict[str, Any] | None = None,
    soa_result: dict[str, Any] | None = None,
    spec_bounds: dict[str, dict[str, float]] | None = None,
    report_markdown: str = "",
    e_series: str = "E24",
    dll_override: str = "",
    bin_override: str = "",
) -> dict[str, Any]:
    """Export a self-contained, reproducible simulation engineering package (folder + .zip)."""
    safe_name = re.sub(r"[^A-Za-z0-9_\-]", "_", project_name).strip("_") or "spicepilot_project"
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    folder_name = f"{safe_name}_{ts}"
    proj_dir = Path(output_dir) / folder_name
    proj_dir.mkdir(parents=True, exist_ok=True)

    created_files: list[str] = []

    def _write(rel: str, content: str) -> None:
        p = proj_dir / rel
        p.write_text(content, encoding="utf-8")
        created_files.append(rel)

    _write("initial.cir", initial_netlist)
    _write("final.cir", final_netlist)

    if topology:
        _write("topology.json", json.dumps(topology, ensure_ascii=False, indent=2))
    if model_completion and model_completion.get("model_lib_text"):
        _write("models.lib", model_completion["model_lib_text"])

    eff_spec_bounds = (
        spec_bounds
        or (boundary_after or {}).get("spec_bounds")
        or (boundary_before or {}).get("spec_bounds")
        or (topology or {}).get("spec_bounds")
        or {}
    )
    bom = generate_bom_diff(
        initial_netlist,
        final_netlist,
        series=e_series,
        include_virtual=False,
        soa_result=soa_result,
        rca_result=rca_result,
        spec_bounds=eff_spec_bounds or None,
        output_node=output_node,
        input_node=input_node,
        dll_override=dll_override,
        bin_override=bin_override,
    )
    _write("bom_eco.csv", bom["csv"])
    _write("bom_eco.md", bom["markdown"])

    # Real Baseline vs Final Waveform comparison PNG + metrics
    sim_init = run_spice_simulation(initial_netlist, dll_override=dll_override, bin_override=bin_override)
    sim_final = run_spice_simulation(final_netlist, dll_override=dll_override, bin_override=bin_override)
    m_init = extract_metrics(sim_init, output_node=output_node, input_node=input_node).get("primary", {}) if sim_init.ok else {}
    m_final = extract_metrics(sim_final, output_node=output_node, input_node=input_node).get("primary", {}) if sim_final.ok else {}

    if sim_final.ok:
        wf_path = plot_simulation(
            sim_final,
            save_path=proj_dir / "waveform_comparison.png",
            output_node=output_node,
            input_node=input_node,
            title=f"SpicePilot Reproducible Waveform: {safe_name}",
            baseline_sim=sim_init if sim_init.ok else None,
        )
        if wf_path:
            created_files.append("waveform_comparison.png")

    rca_chart = _plot_boundary_rca_chart(
        proj_dir / "boundary_rca_chart.png",
        boundary_result=boundary_after or boundary_before,
        rca_result=rca_result,
    )
    if rca_chart:
        created_files.append("boundary_rca_chart.png")

    repro_script = f'''"""Standalone reproducible verification script generated by SpicePilot.

Usage:
  python reproduce.py          # Re-run initial & final netlists and verify against effective spec_bounds
  python reproduce.py --full   # Also re-run extreme boundary search, RCA, SOA derating & BOM diff
"""
import argparse
import json
import sys
from pathlib import Path

from spicepilot.spice import (
    extract_metrics,
    generate_bom_diff,
    localize_root_cause,
    run_soa_derating_check,
    run_spice_simulation,
    search_failure_boundaries,
)

HERE = Path(__file__).resolve().parent
OUTPUT_NODE = {output_node!r}
INPUT_NODE = {input_node!r}
E_SERIES = {e_series!r}
EFFECTIVE_SPEC_BOUNDS = {json.dumps(eff_spec_bounds, ensure_ascii=False)}


def _check_specs(primary: dict) -> list[str]:
    fails = []
    for k, bnd in EFFECTIVE_SPEC_BOUNDS.items():
        val = primary.get(k)
        if not isinstance(val, (int, float)):
            fails.append(f"{{k}}: missing")
            continue
        if bnd.get("min") is not None and val < bnd["min"]:
            fails.append(f"{{k}}={{val}} < min {{bnd['min']}}")
        if bnd.get("max") is not None and val > bnd["max"]:
            fails.append(f"{{k}}={{val}} > max {{bnd['max']}}")
    return fails


def main() -> int:
    parser = argparse.ArgumentParser(description="SpicePilot reproducible circuit verification")
    parser.add_argument("--full", action="store_true", help="Also run boundary search, RCA, SOA & BOM diff")
    args = parser.parse_args()

    init_net = (HERE / "initial.cir").read_text(encoding="utf-8")
    final_net = (HERE / "final.cir").read_text(encoding="utf-8")
    print("Effective spec_bounds:", json.dumps(EFFECTIVE_SPEC_BOUNDS, ensure_ascii=False))

    final_fails = []
    for label, net in [("Baseline (initial.cir)", init_net), ("Optimized (final.cir)", final_net)]:
        sim = run_spice_simulation(net)
        metrics = extract_metrics(sim, output_node=OUTPUT_NODE, input_node=INPUT_NODE)
        prim = metrics.get("primary", {{}})
        fails = _check_specs(prim) if metrics.get("ok") else ["simulation_failed"]
        if "Optimized" in label:
            final_fails = fails
        print(f"=== {{label}} ===")
        print("OK:", metrics.get("ok"), "| Backend:", metrics.get("backend"), "| Spec PASS:", len(fails) == 0)
        print("Primary Metrics:", json.dumps(prim, ensure_ascii=False))
        if fails:
            print("Spec Violations:", fails)

    if args.full and EFFECTIVE_SPEC_BOUNDS:
        print("=== Full Boundary Search + RCA + SOA + BOM Verification ===")
        b = search_failure_boundaries(final_net, EFFECTIVE_SPEC_BOUNDS, output_node=OUTPUT_NODE, input_node=INPUT_NODE)
        rca = localize_root_cause(final_net, b, EFFECTIVE_SPEC_BOUNDS)
        soa = run_soa_derating_check(final_net)
        bom = generate_bom_diff(init_net, final_net, series=E_SERIES, soa_result=soa, rca_result=rca, spec_bounds=EFFECTIVE_SPEC_BOUNDS, output_node=OUTPUT_NODE, input_node=INPUT_NODE)
        print("Temp Safe Ranges:", (b.get("temperature") or {{}}).get("safe_ranges_c"))
        print("RCA Summary:", rca.get("summary_zh"))
        print("SOA Status:", soa.get("overall_status"), "|", soa.get("summary_zh"))
        print("BOM Coverage:", bom.get("basic_library_coverage"), "| Modified Basic Fee Saved: ¥", bom.get("estimated_extended_fee_saved_cny"))

    return 0 if not final_fails else 1


if __name__ == "__main__":
    sys.exit(main())
'''
    _write("reproduce.py", repro_script)

    # Full Markdown Engineering Report with Acceptance Specs, Assumptions, Metrics, Boundaries & 3-Axis RCA
    md_parts = [
        f"# SpicePilot 可复现仿真工程报告 · `{folder_name}`",
        "",
        f"- **验证目标**: {goal}",
        f"- **观测输出节点**: `{output_node}`" + (f" | **输入节点**: `{input_node}`" if input_node else ""),
        f"- **标准器件系列**: `{e_series}`",
        f"- **仿真后端**: `{sim_final.backend if sim_final.ok else 'ngspice'}` | **报告生成时间**: `{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}`",
        "",
    ]
    if eff_spec_bounds:
        md_parts.extend([
            "## 0. 生效验收规格与仿真假设",
            "",
            "| 验收指标 | 下限 (min) | 上限 (max) |",
            "|----------|------------|------------|",
        ])
        for sk, sb in eff_spec_bounds.items():
            md_parts.append(f"| `{sk}` | `{sb.get('min', '-')}` | `{sb.get('max', '-')}` |")
        tol_cfg = ((boundary_after or boundary_before or {}).get("tolerance") or {}).get("tolerances") or {"R_pct": 5.0, "C_pct": 10.0, "L_pct": 10.0}
        md_parts.extend([
            "",
            f"> **默认仿真假设**：温度扫描 `-40°C~125°C`（电阻 `tc1=+100ppm/°C`，X7R 电容抛物线温漂，C0G 近似零温漂）；默认容差 `R ±{tol_cfg.get('R_pct')}% / C ±{tol_cfg.get('C_pct')}% / L ±{tol_cfg.get('L_pct')}%`；供电波动扫描 `±10%`。各项结果仅反映当前 SPICE 模型与假设条件。",
            "",
        ])

    # Section 1: Before vs After Core Metrics Table
    metric_keys = [
        k for k in ("f_3db_hz", "dc_gain_db", "peaking_db", "phase_at_f3db_deg", "rolloff_db_per_dec",
                    "v_steady_mean_v", "v_steady_rms_v", "ripple_mv", "overshoot_pct", "undershoot_pct", "settling_time_us")
        if k in m_init or k in m_final
    ]
    if metric_keys:
        md_parts.extend([
            "## 1. 修正前后核心物理指标对比表",
            "",
            "| 物理指标 | 修正前 (Baseline) | 修正后 (Tuned) | 变化 |",
            "|----------|-------------------|----------------|------|",
        ])
        for k in metric_keys:
            v0 = m_init.get(k)
            v1 = m_final.get(k)
            delta_s = f"{v1 - v0:+.4g}" if isinstance(v0, (int, float)) and isinstance(v1, (int, float)) else "-"
            md_parts.append(f"| `{k}` | `{v0}` | **`{v1}`** | {delta_s} |")
        md_parts.append("")

    # Section 2: Boundary Comparison Table (Temperature / Load / Dual-Sided Tolerance)
    if boundary_before or boundary_after:
        bb = boundary_before or {}
        ba = boundary_after or bb
        md_parts.extend([
            "## 2. 极限温度 / 负载 / 容差边界对比表",
            "",
            "| 边界维度 | 修正前 (Baseline) | 修正后 (Tuned) |",
            "|----------|-------------------|----------------|",
            f"| 标称工况达标 | `{(bb.get('nominal') or {}).get('passed')}` | **`{(ba.get('nominal') or {}).get('passed')}`** |",
            f"| 安全温度区间 (°C) | `{(bb.get('temperature') or {}).get('safe_ranges_c') or (bb.get('temperature') or {}).get('safe_range_c')}` | **`{(ba.get('temperature') or {}).get('safe_ranges_c') or (ba.get('temperature') or {}).get('safe_range_c')}`** |",
            f"| 温度越界阈值 (°C) | `{(bb.get('temperature') or {}).get('failure_thresholds_c') or (bb.get('temperature') or {}).get('failure_threshold_c')}` | **`{(ba.get('temperature') or {}).get('failure_thresholds_c') or (ba.get('temperature') or {}).get('failure_threshold_c')}`** |",
            f"| 极限负载安全范围 | `{(bb.get('load') or {}).get('safe_range')}` | **`{(ba.get('load') or {}).get('safe_range')}`** |",
            f"| 负载越界阈值 | `{(bb.get('load') or {}).get('failure_threshold_value')}` | **`{(ba.get('load') or {}).get('failure_threshold_value')}`** |",
            f"| 供电 ±10% 稳压检查 | `{(bb.get('supply_line') or {}).get('passed_all', '-')}` | **`{(ba.get('supply_line') or {}).get('passed_all', '-')}`** |",
            f"| 双边 1x 容差最坏角 | `{(bb.get('tolerance') or {}).get('passed_worst_case')}` | **`{(ba.get('tolerance') or {}).get('passed_worst_case')}`** |",
            f"| 最大安全容差倍率 | `{(bb.get('tolerance') or {}).get('max_safe_tol_scale')}x` | **`{(ba.get('tolerance') or {}).get('max_safe_tol_scale')}x`** |",
            "",
        ])
        s_rails = (ba.get("supply_line") or {}).get("rails") or []
        if s_rails:
            md_parts.extend([
                "### 2.1 供电电压 ±10% 工况明细",
                "| 电源轨 | 标称电压 | 全工况达标 | 越界详情 |",
                "|--------|----------|------------|----------|",
            ])
            for sr in s_rails:
                f_str = "；".join(sr.get("failures_summary") or []) or "全部通过"
                md_parts.append(f"| `{sr['source']}` | `{sr['nominal_v']} V` | `{sr['passed_all']}` | {f_str} |")
            md_parts.append("")

    if model_completion and model_completion.get("models_injected"):
        md_parts.append("## 3. SPICE 器件模型自动补全、精度层级与局限")
        for item in model_completion["models_injected"]:
            tier_s = item.get("model_tier", "behavioral_macro")
            lim_s = item.get("scope_and_limitations", "")
            md_parts.append(
                f"- `{item['designator']}`: `{item['raw_model']}` → **`{item['resolved_model']}`** "
                f"[`{tier_s}`] — {item['description']}" + (f"（{lim_s}）" if lim_s else "")
            )
        md_parts.append("")

    if rca_result:
        md_parts.append("## 4. 三类归因与根因定位（温度 / 负载 / 容差 + 节点）")
        md_parts.append(f"**诊断结论**：{rca_result.get('summary_zh', '')}")
        md_parts.append("")
        md_parts.append("### 4.1 容差与有源器件根因排名")
        md_parts.append("| 排名 | 位号 | 嘉立创图元 ID | 贡献占比 | 关联网络 | 诊断建议 |")
        md_parts.append("|------|------|---------------|----------|----------|----------|")
        for c in rca_result.get("root_cause_components", [])[:6]:
            md_parts.append(
                f"| #{c['rank']} | `{c['designator']}` | `{c['primitive_id']}` | **{c['contribution_pct']}%** | "
                f"`{', '.join(c['connected_nets'])}` | {c['suggested_fix_zh']} |"
            )
        md_parts.append("")
        if rca_result.get("temperature_attribution"):
            md_parts.append("### 4.2 温度漂移归因明细")
            md_parts.append("| 器件/域 | 探针温度 (°C) | 温漂贡献占比 | 受影响指标 | 漂移量 |")
            md_parts.append("|---------|---------------|--------------|------------|--------|")
            for ta in rca_result["temperature_attribution"][:5]:
                md_parts.append(
                    f"| `{ta['designator']}` ({ta['kind']}) | {ta['probe_temp_c']} | **{ta['temp_contribution_pct']}%** | `{ta['metric']}` | `{ta['delta']:+.4g}` |"
                )
            md_parts.append("")

    if soa_result and soa_result.get("items"):
        md_parts.extend([
            "## 4.5 硬件安全工作区 (SOA) 降额审查",
            f"**总评**：`{soa_result.get('overall_status')}` — {soa_result.get('summary_zh', '')}",
            "",
            "| 位号 | 峰值电压 (V) | 峰值电流 (A) | 稳态功耗 (mW) | 额定来源 | 状态 | 审查意见 |",
            "|------|--------------|--------------|---------------|----------|------|----------|",
        ])
        for it in soa_result["items"]:
            md_parts.append(
                f"| `{it['designator']}` | `{it['v_peak_v']}` | `{it.get('i_peak_a', 0)}` | "
                f"`{round(float(it.get('p_avg_w', 0))*1000, 1)}` | `{it.get('rating_source', '-')}` | "
                f"**{it['status']}** | {it['diagnosis_zh']} |"
            )
        md_parts.append("")

    if report_markdown:
        md_parts.append("## 5. AI 闭环分析总结")
        md_parts.append(report_markdown)
        md_parts.append("")
    md_parts.append(bom["markdown"])
    md_parts.append("## 复现命令")
    md_parts.append("```bash")
    md_parts.append("python reproduce.py          # 复算标称指标与验收规格")
    md_parts.append("python reproduce.py --full   # 完整复现极限边界、RCA、SOA 与 BOM 核验")
    md_parts.append("```")
    _write("report.md", "\n".join(md_parts) + "\n")

    zip_path = Path(output_dir) / f"{folder_name}.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in created_files:
            zf.write(proj_dir / rel, arcname=f"{folder_name}/{rel}")

    return {
        "ok": True,
        "folder_name": folder_name,
        "project_dir": str(proj_dir),
        "zip_path": str(zip_path),
        "zip_filename": zip_path.name,
        "files": created_files,
        "baseline_metrics": m_init,
        "final_metrics": m_final,
        "bom": bom,
    }
