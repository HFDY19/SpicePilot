"""Advanced SPICE engineering analyses: Monte Carlo yield, parameter/temp sweeps, and SciPy optimization."""

from __future__ import annotations

import itertools
import math
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import numpy as np
from scipy.optimize import minimize

from spicepilot.spice.backend import SimulationResult, run_spice_simulation
from spicepilot.spice.metrics import extract_metrics
from spicepilot.spice.parser import (
    E12_SERIES,
    E24_SERIES,
    E96_SERIES,
    format_eng_value,
    nearest_e_series,
    parse_eng_value,
    parse_netlist,
    update_netlist_values,
)
from spicepilot.spice.plotter import extract_chart_series


def _metric_passes_bounds(
    primary: dict[str, Any],
    spec_bounds: dict[str, dict[str, float]] | None,
) -> tuple[bool, list[str]]:
    if not spec_bounds:
        return True, []
    failures: list[str] = []
    for metric_key, rule in spec_bounds.items():
        val = primary.get(metric_key)
        if val is None or not isinstance(val, (int, float)):
            failures.append(f"{metric_key}=missing")
            continue
        lo = rule.get("min")
        hi = rule.get("max")
        if lo is not None and val < lo:
            failures.append(f"{metric_key}={val:.4g}<{lo}")
        if hi is not None and val > hi:
            failures.append(f"{metric_key}={val:.4g}>{hi}")
    return len(failures) == 0, failures


def _compute_cpk(
    values: np.ndarray,
    lo: float | None,
    hi: float | None,
) -> float | None:
    if len(values) < 2:
        return None
    std = float(np.std(values, ddof=1))
    if std <= 1e-12:
        return None
    mean = float(np.mean(values))
    parts: list[float] = []
    if hi is not None:
        parts.append((hi - mean) / (3.0 * std))
    if lo is not None:
        parts.append((mean - lo) / (3.0 * std))
    if not parts:
        return None
    return round(min(parts), 3)


def run_monte_carlo(
    netlist: str,
    output_node: str = "out",
    input_node: str | None = None,
    trials: int = 24,
    r_tol_pct: float = 1.0,
    c_tol_pct: float = 10.0,
    l_tol_pct: float = 10.0,
    distribution: str = "gaussian",
    spec_bounds: dict[str, dict[str, float]] | None = None,
    seed: int = 42,
    max_workers: int = 4,
    dll_override: str = "",
    bin_override: str = "",
) -> dict[str, Any]:
    """Run Monte Carlo tolerance & production yield analysis across passive R/C/L parts."""
    trials = max(3, min(int(trials), 100))
    summary = parse_netlist(netlist)

    tol_map = {"R": r_tol_pct / 100.0, "C": c_tol_pct / 100.0, "L": l_tol_pct / 100.0}
    tunable: list[tuple[str, str, float, float]] = []
    for comp in summary.components:
        if comp.kind in tol_map and tol_map[comp.kind] > 0:
            try:
                nominal = parse_eng_value(comp.value.split()[0])
                if nominal > 0:
                    tunable.append((comp.name, comp.kind, nominal, tol_map[comp.kind]))
            except ValueError:
                continue

    if not tunable:
        return {"ok": False, "error": "No passive R/C/L components with positive tolerances found."}

    # Run nominal simulation first
    nom_sim = run_spice_simulation(
        netlist, dll_override=dll_override, bin_override=bin_override
    )
    nom_metrics = extract_metrics(nom_sim, output_node=output_node, input_node=input_node)
    if not nom_sim.ok:
        return {"ok": False, "error": f"Nominal simulation failed: {nom_sim.errors}"}
    nom_chart = extract_chart_series(nom_sim, output_node=output_node, input_node=input_node)

    rng = np.random.default_rng(seed)
    trial_netlists: list[tuple[int, str, dict[str, str]]] = []
    for idx in range(trials):
        updates: dict[str, str] = {}
        for name, _kind, nominal, tol in tunable:
            if distribution == "uniform":
                delta = float(rng.uniform(-tol, tol))
            else:
                # 3-sigma = tolerance, clipped at ±1.5*tol to avoid non-physical negatives
                delta = float(np.clip(rng.normal(0.0, tol / 3.0), -1.5 * tol, 1.5 * tol))
            perturbed = max(nominal * (1.0 + delta), nominal * 0.05)
            updates[name] = format_eng_value(perturbed, sig_figs=4)
        updated_net, _ = update_netlist_values(netlist, updates=updates)
        trial_netlists.append((idx + 1, updated_net, updates))

    def _run_one(item: tuple[int, str, dict[str, str]]) -> dict[str, Any]:
        t_idx, t_net, t_updates = item
        sim = run_spice_simulation(
            t_net, dll_override=dll_override, bin_override=bin_override
        )
        m = extract_metrics(sim, output_node=output_node, input_node=input_node)
        chart = extract_chart_series(sim, output_node=output_node, input_node=input_node) if sim.ok else {}
        passed, fails = _metric_passes_bounds(m.get("primary", {}), spec_bounds) if m.get("ok") else (False, ["sim_failed"])
        return {
            "trial": t_idx,
            "ok": bool(m.get("ok")),
            "passed": passed,
            "failures": fails,
            "updates": t_updates,
            "primary": m.get("primary", {}),
            "chart": chart,
        }

    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, trials))) as pool:
        trial_results = list(pool.map(_run_one, trial_netlists))

    ok_trials = [r for r in trial_results if r["ok"]]
    if not ok_trials:
        return {"ok": False, "error": "All Monte Carlo trials failed to converge."}

    # Aggregate statistics across all numeric primary metrics
    numeric_keys = [
        k
        for k, v in ok_trials[0]["primary"].items()
        if isinstance(v, (int, float))
        and k not in ("points", "freq_min_hz", "freq_max_hz", "t_end_s")
    ]
    stats: dict[str, Any] = {}
    for k in numeric_keys:
        vals = np.array([r["primary"][k] for r in ok_trials if isinstance(r["primary"].get(k), (int, float))], dtype=float)
        if len(vals) == 0:
            continue
        rule = (spec_bounds or {}).get(k, {})
        hist_counts, hist_edges = np.histogram(vals, bins=min(12, max(5, len(vals) // 2)))
        stats[k] = {
            "nominal": nom_metrics.get("primary", {}).get(k),
            "mean": round(float(np.mean(vals)), 4),
            "std": round(float(np.std(vals, ddof=1)) if len(vals) > 1 else 0.0, 4),
            "min": round(float(np.min(vals)), 4),
            "p5": round(float(np.percentile(vals, 5)), 4),
            "p95": round(float(np.percentile(vals, 95)), 4),
            "max": round(float(np.max(vals)), 4),
            "cpk": _compute_cpk(vals, rule.get("min"), rule.get("max")),
            "histogram": {
                "counts": [int(c) for c in hist_counts],
                "edges": [round(float(e), 4) for e in hist_edges],
            },
        }

    # Compute curve envelope (min / mean / max) interpolated onto nominal X grid
    envelope: dict[str, Any] = {"kind": nom_chart.get("kind", "none")}
    if nom_chart.get("kind") == "ac":
        x_ref = np.array(nom_chart["frequency_hz"], dtype=float)
        curves = []
        for r in ok_trials:
            c = r["chart"]
            if c.get("kind") == "ac" and len(c.get("frequency_hz", [])) > 2:
                y_interp = np.interp(x_ref, np.array(c["frequency_hz"], dtype=float), np.array(c["magnitude_db"], dtype=float))
                curves.append(y_interp)
        if curves:
            mat = np.vstack(curves)
            envelope = {
                "kind": "ac",
                "output_node": nom_chart.get("output_node"),
                "x": nom_chart["frequency_hz"],
                "nominal_y": nom_chart["magnitude_db"],
                "min_y": [round(float(v), 4) for v in np.min(mat, axis=0)],
                "mean_y": [round(float(v), 4) for v in np.mean(mat, axis=0)],
                "max_y": [round(float(v), 4) for v in np.max(mat, axis=0)],
            }
    elif nom_chart.get("kind") == "tran":
        x_ref = np.array(nom_chart["time_s"], dtype=float)
        curves = []
        for r in ok_trials:
            c = r["chart"]
            if c.get("kind") == "tran" and len(c.get("time_s", [])) > 2:
                y_interp = np.interp(x_ref, np.array(c["time_s"], dtype=float), np.array(c["voltage_v"], dtype=float))
                curves.append(y_interp)
        if curves:
            mat = np.vstack(curves)
            envelope = {
                "kind": "tran",
                "output_node": nom_chart.get("output_node"),
                "x": nom_chart["time_s"],
                "nominal_y": nom_chart["voltage_v"],
                "min_y": [round(float(v), 5) for v in np.min(mat, axis=0)],
                "mean_y": [round(float(v), 5) for v in np.mean(mat, axis=0)],
                "max_y": [round(float(v), 5) for v in np.max(mat, axis=0)],
            }

    passed_count = sum(1 for r in trial_results if r["passed"])
    yield_pct = round((passed_count / len(trial_results)) * 100.0, 2)

    # Identify worst-case failing/extreme trials
    sample_trials = [
        {
            "trial": r["trial"],
            "passed": r["passed"],
            "failures": r["failures"],
            "updates": r["updates"],
            "primary": r["primary"],
        }
        for r in trial_results[:20]
    ]

    return {
        "ok": True,
        "trials": len(trial_results),
        "converged": len(ok_trials),
        "passed": passed_count,
        "yield_pct": yield_pct,
        "tolerances": {"R_pct": r_tol_pct, "C_pct": c_tol_pct, "L_pct": l_tol_pct, "distribution": distribution},
        "perturbed_components": [t[0] for t in tunable],
        "spec_bounds": spec_bounds or {},
        "nominal_metrics": nom_metrics.get("primary", {}),
        "stats": stats,
        "envelope": envelope,
        "sample_trials": sample_trials,
    }


def run_parameter_sweep(
    netlist: str,
    target: str,
    values: list[str] | None = None,
    start: str | None = None,
    stop: str | None = None,
    steps: int = 6,
    scale: str = "log",
    output_node: str = "out",
    input_node: str | None = None,
    max_workers: int = 4,
    dll_override: str = "",
    bin_override: str = "",
) -> dict[str, Any]:
    """Run a 1D parameter sweep over a component or .param and compute normalized sensitivities."""
    sweep_vals: list[str] = []
    if values:
        sweep_vals = [str(v).strip() for v in values if str(v).strip()]
    elif start is not None and stop is not None:
        v0 = parse_eng_value(start)
        v1 = parse_eng_value(stop)
        n = max(2, min(int(steps), 15))
        if scale == "log" and v0 > 0 and v1 > 0:
            arr = np.geomspace(v0, v1, n)
        else:
            arr = np.linspace(v0, v1, n)
        sweep_vals = [format_eng_value(float(x), sig_figs=3) for x in arr]
    else:
        return {"ok": False, "error": "Provide either 'values' list or both 'start' and 'stop'."}

    def _run_pt(val_str: str) -> dict[str, Any]:
        updated, changes = update_netlist_values(netlist, {target: val_str})
        sim = run_spice_simulation(
            updated, dll_override=dll_override, bin_override=bin_override
        )
        m = extract_metrics(sim, output_node=output_node, input_node=input_node)
        chart = extract_chart_series(sim, output_node=output_node, input_node=input_node) if sim.ok else {}
        try:
            num_val = parse_eng_value(val_str)
        except ValueError:
            num_val = None
        return {
            "value": val_str,
            "numeric_value": num_val,
            "ok": bool(m.get("ok")),
            "primary": m.get("primary", {}),
            "chart_series": chart,
            "changes": changes,
            "errors": m.get("errors", []),
        }

    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(sweep_vals)))) as pool:
        points = list(pool.map(_run_pt, sweep_vals))

    ok_pts = [p for p in points if p["ok"] and p["numeric_value"] is not None]
    sensitivities: dict[str, float] = {}
    if len(ok_pts) >= 2:
        p0, p1 = ok_pts[0], ok_pts[-1]
        x0, x1 = float(p0["numeric_value"]), float(p1["numeric_value"])
        if x0 != 0 and x1 != x0:
            rel_dx = (x1 - x0) / ((x0 + x1) / 2.0)
            for k, y0 in p0["primary"].items():
                y1 = p1["primary"].get(k)
                if isinstance(y0, (int, float)) and isinstance(y1, (int, float)):
                    ym = (abs(y0) + abs(y1)) / 2.0
                    if ym > 1e-9 and k not in ("points", "freq_min_hz", "freq_max_hz", "t_end_s"):
                        rel_dy = (y1 - y0) / ym
                        sensitivities[k] = round(rel_dy / rel_dx, 3)

    return {
        "ok": bool(ok_pts),
        "target": target,
        "count": len(points),
        "points": points,
        "normalized_sensitivity": sensitivities,
    }


def run_temp_sweep(
    netlist: str,
    temps_c: list[float] | None = None,
    output_node: str = "out",
    input_node: str | None = None,
    dll_override: str = "",
    bin_override: str = "",
) -> dict[str, Any]:
    """Run temperature corner analysis (default -40, 25, 85, 125 °C) by injecting .temp directives."""
    corners = temps_c or [-40.0, 25.0, 85.0, 125.0]
    results: list[dict[str, Any]] = []

    for temp in corners:
        cleaned = "\n".join(
            line for line in netlist.splitlines() if not line.strip().lower().startswith(".temp ")
        )
        # Inject .temp right before .end
        injected = re.sub(r"(?im)^\s*\.end\s*$", f".temp {temp}\n.end", cleaned)
        if ".temp " not in injected.lower():
            injected = cleaned + f"\n.temp {temp}\n.end\n"
        sim = run_spice_simulation(injected, dll_override=dll_override, bin_override=bin_override)
        m = extract_metrics(sim, output_node=output_node, input_node=input_node)
        results.append(
            {
                "temp_c": temp,
                "ok": bool(m.get("ok")),
                "primary": m.get("primary", {}),
                "chart_series": extract_chart_series(sim, output_node=output_node, input_node=input_node)
                if sim.ok
                else {},
            }
        )

    return {
        "ok": any(r["ok"] for r in results),
        "corners": results,
    }


def optimize_circuit_parameters(
    netlist: str,
    tunable_params: list[dict[str, Any]],
    objectives: dict[str, dict[str, float]],
    output_node: str = "out",
    input_node: str | None = None,
    snap_e_series: str = "E24",
    max_evals: int = 35,
    prefer_lcsc_basic: bool = False,
    prefer_c0g: bool = False,
    min_cap_voltage_v: float = 0.0,
    min_res_power_w: float = 0.0,
    dll_override: str = "",
    bin_override: str = "",
) -> dict[str, Any]:
    """SciPy Nelder-Mead + real ngspice numerical circuit optimizer with E-series snapping.

    tunable_params example:
        [{"name": "R1", "min": "500", "max": "100k"}, {"name": "C1", "min": "1n", "max": "1u"}]
    objectives example:
        {"f_3db_hz": {"target": 1000.0, "weight": 2.0}, "peaking_db": {"max": 0.3, "weight": 1.5}}
    """
    if not tunable_params or not objectives:
        return {"ok": False, "error": "Both tunable_params and objectives must be non-empty."}

    summary = parse_netlist(netlist)
    comp_val_map = {c.name.upper(): c.value.split()[0] for c in summary.components}
    comp_val_map.update({k.upper(): v for k, v in summary.params.items()})

    specs: list[dict[str, Any]] = []
    for p in tunable_params:
        name = str(p["name"]).strip()
        raw_init = p.get("init") or comp_val_map.get(name.upper())
        if not raw_init:
            return {"ok": False, "error": f"Parameter/component '{name}' not found in netlist."}
        v_init = parse_eng_value(raw_init)
        v_min = parse_eng_value(p["min"]) if p.get("min") is not None else v_init * 0.05
        v_max = parse_eng_value(p["max"]) if p.get("max") is not None else v_init * 20.0
        if v_min <= 0 or v_max <= v_min or v_init <= 0:
            return {"ok": False, "error": f"Invalid bounds for '{name}': min={v_min}, init={v_init}, max={v_max}"}
        specs.append(
            {
                "name": name,
                "init": v_init,
                "min": v_min,
                "max": v_max,
                "log_min": math.log10(v_min),
                "log_max": math.log10(v_max),
            }
        )

    # Baseline simulation
    base_sim = run_spice_simulation(netlist, dll_override=dll_override, bin_override=bin_override)
    base_metrics = extract_metrics(base_sim, output_node=output_node, input_node=input_node)
    if not base_sim.ok:
        return {"ok": False, "error": f"Baseline simulation failed: {base_sim.errors}"}
    base_chart = extract_chart_series(base_sim, output_node=output_node, input_node=input_node)

    def _compute_loss(primary: dict[str, Any]) -> float:
        loss = 0.0
        for m_key, rule in objectives.items():
            w = float(rule.get("weight", 1.0))
            val = primary.get(m_key)
            if val is None or not isinstance(val, (int, float)):
                loss += 1e4 * w
                continue
            if "target" in rule and rule["target"] is not None:
                tgt = float(rule["target"])
                denom = max(abs(tgt), 1.0)
                loss += w * (((val - tgt) / denom) ** 2) * 100.0
            if "max" in rule and rule["max"] is not None:
                hi = float(rule["max"])
                if val > hi:
                    denom = max(abs(hi), 1.0)
                    loss += w * (((val - hi) / denom) ** 2) * 200.0
            if "min" in rule and rule["min"] is not None:
                lo = float(rule["min"])
                if val < lo:
                    denom = max(abs(lo), 1.0)
                    loss += w * (((lo - val) / denom) ** 2) * 200.0
        return float(loss)

    history: list[dict[str, Any]] = []
    best_state: dict[str, Any] = {
        "loss": _compute_loss(base_metrics.get("primary", {})),
        "updates": {s["name"]: format_eng_value(s["init"], sig_figs=4) for s in specs},
        "primary": base_metrics.get("primary", {}),
    }

    def _objective(x_log: np.ndarray) -> float:
        updates: dict[str, str] = {}
        penalty = 0.0
        for val_log, sp in zip(x_log, specs):
            clamped = float(np.clip(val_log, sp["log_min"], sp["log_max"]))
            if abs(clamped - float(val_log)) > 1e-9:
                penalty += 50.0 * ((float(val_log) - clamped) ** 2)
            updates[sp["name"]] = format_eng_value(10.0**clamped, sig_figs=4)

        cand_net, _ = update_netlist_values(netlist, updates=updates)
        sim = run_spice_simulation(cand_net, dll_override=dll_override, bin_override=bin_override)
        if not sim.ok:
            return 1e5 + penalty
        m = extract_metrics(sim, output_node=output_node, input_node=input_node)
        primary = m.get("primary", {})
        loss = _compute_loss(primary) + penalty
        history.append({"eval": len(history) + 1, "updates": updates, "loss": round(loss, 5), "primary": primary})
        if loss < best_state["loss"]:
            best_state["loss"] = loss
            best_state["updates"] = updates
            best_state["primary"] = primary
        return loss

    x0 = np.array([math.log10(s["init"]) for s in specs], dtype=float)
    minimize(
        _objective,
        x0,
        method="Nelder-Mead",
        options={"maxfev": max(8, min(int(max_evals), 80)), "xatol": 0.015, "fatol": 0.01},
    )

    # Apply best updates; if E-series snapping is enabled, run discrete neighborhood combinatorial search!
    snap_arg = None if snap_e_series in ("", "none", None) else snap_e_series
    discrete_evals = 0

    def _e_neighbors(val_num: float, series_name: str, lo: float, hi: float, radius: int = 1) -> list[str]:
        table = {"E12": E12_SERIES, "E24": E24_SERIES, "E96": E96_SERIES}.get(series_name.upper(), E24_SERIES)
        exp = math.floor(math.log10(max(val_num, 1e-18)))
        ladder: list[float] = []
        for dec in (exp - 1, exp, exp + 1):
            sc = 10.0**dec
            for m_val in table:
                ladder.append(m_val * sc)
        ladder.sort()
        idx_best = min(range(len(ladder)), key=lambda i: abs(math.log(ladder[i] / max(val_num, 1e-18))))
        cands: list[str] = []
        for offset in range(-radius, radius + 1):
            j = idx_best + offset
            if 0 <= j < len(ladder):
                v = ladder[j]
                if lo * 0.9 <= v <= hi * 1.1:
                    s_val = format_eng_value(v, sig_figs=3)
                    if s_val not in cands:
                        cands.append(s_val)
        return cands or [format_eng_value(ladder[idx_best], sig_figs=3)]

    chosen_updates = dict(best_state["updates"])
    if snap_arg:
        neighbor_lists: list[tuple[str, list[str]]] = []
        for sp in specs:
            try:
                opt_v = parse_eng_value(best_state["updates"][sp["name"]])
                neighbor_lists.append((sp["name"], _e_neighbors(opt_v, snap_arg, sp["min"], sp["max"], radius=1)))
            except ValueError:
                neighbor_lists.append((sp["name"], [best_state["updates"][sp["name"]]]))

        # Evaluate Cartesian neighborhood for <= 3 params (at most 27 combos), else coordinate descent
        combos: list[dict[str, str]] = []
        if len(neighbor_lists) <= 3:
            names_k = [x[0] for x in neighbor_lists]
            for prod in itertools.product(*(x[1] for x in neighbor_lists)):
                combos.append(dict(zip(names_k, prod)))
        else:
            # Start from nearest snapped values, then perturb 1 param at a time
            base_snap = {n: vals[len(vals) // 2] for n, vals in neighbor_lists}
            combos.append(base_snap)
            for n, vals in neighbor_lists:
                for v in vals:
                    c = dict(base_snap)
                    c[n] = v
                    if c not in combos:
                        combos.append(c)

        def _eval_discrete(upd: dict[str, str]) -> tuple[float, float, dict[str, str], str, SimulationResult, dict[str, Any]]:
            c_net, _ = update_netlist_values(netlist, updates=upd)
            sim = run_spice_simulation(c_net, dll_override=dll_override, bin_override=bin_override)
            if not sim.ok:
                return 1e6, 1e6, upd, c_net, sim, {}
            m = extract_metrics(sim, output_node=output_node, input_node=input_node)
            raw_loss = _compute_loss(m.get("primary", {}))
            rank_loss = raw_loss
            if prefer_lcsc_basic:
                from spicepilot.spice.lcsc_basic_lib import match_lcsc_basic_part

                non_basic_cnt = 0
                for p_name, p_val in upd.items():
                    kind = p_name[0].upper()
                    if kind in ("R", "C", "L"):
                        lm = match_lcsc_basic_part(
                            kind,
                            p_val,
                            min_voltage_v=min_cap_voltage_v if kind == "C" else 0.0,
                            min_power_w=min_res_power_w if kind == "R" else 0.0,
                            prefer_c0g=prefer_c0g if kind == "C" else False,
                        )
                        if not lm.get("basic_library"):
                            non_basic_cnt += 1
                # Small cost penalty for extended-library parts (prefers 0-fee SMT basic parts when loss is close!)
                rank_loss = raw_loss + non_basic_cnt * 0.35
            return rank_loss, raw_loss, upd, c_net, sim, m

        with ThreadPoolExecutor(max_workers=4) as pool:
            disc_results = list(pool.map(_eval_discrete, combos))
        discrete_evals = len(disc_results)
        best_disc = min(disc_results, key=lambda r: r[0])
        chosen_updates = best_disc[2]
        final_netlist, final_changes = update_netlist_values(netlist, updates=chosen_updates)
        final_sim = best_disc[4]
        final_metrics = best_disc[5]
        final_loss = best_disc[1]
    else:
        final_netlist, final_changes = update_netlist_values(netlist, updates=chosen_updates)
        final_sim = run_spice_simulation(final_netlist, dll_override=dll_override, bin_override=bin_override)
        final_metrics = extract_metrics(final_sim, output_node=output_node, input_node=input_node)
        final_loss = _compute_loss(final_metrics.get("primary", {})) if final_sim.ok else 1e5

    from spicepilot.spice.lcsc_basic_lib import match_lcsc_basic_part

    lcsc_recs: list[dict[str, Any]] = []
    fee_saved = 0.0
    for ch in final_changes:
        if "target" in ch and "new" in ch:
            k = str(ch["target"])[0].upper()
            lm = match_lcsc_basic_part(
                k,
                str(ch["new"]),
                min_voltage_v=min_cap_voltage_v if k == "C" else 0.0,
                min_power_w=min_res_power_w if k == "R" else 0.0,
                prefer_c0g=prefer_c0g if k == "C" else False,
            )
            lcsc_recs.append({"designator": ch["target"], "value": ch["new"], **lm})
            fee_saved += float(lm.get("extended_fee_saved_cny", 0.0))

    final_chart = extract_chart_series(final_sim, output_node=output_node, input_node=input_node) if final_sim.ok else {}

    return {
        "ok": bool(final_sim.ok),
        "evaluations": len(history) + discrete_evals,
        "continuous_evaluations": len(history),
        "discrete_neighborhood_evaluations": discrete_evals,
        "snap_e_series": snap_arg or "none",
        "prefer_lcsc_basic": prefer_lcsc_basic,
        "lcsc_recommendations": lcsc_recs,
        "estimated_extended_fee_saved_cny": round(fee_saved, 2),
        "baseline_loss": round(_compute_loss(base_metrics.get("primary", {})), 5),
        "final_loss": round(final_loss, 5),
        "baseline_metrics": base_metrics.get("primary", {}),
        "final_metrics": final_metrics.get("primary", {}),
        "continuous_optimum": best_state["updates"],
        "changes": final_changes,
        "final_netlist": final_netlist,
        "baseline_chart": base_chart,
        "final_chart": final_chart,
        "convergence": [{"eval": h["eval"], "loss": h["loss"]} for h in history],
    }
