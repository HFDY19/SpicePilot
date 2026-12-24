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
    spec_bounds: dict[str, dict[str, float]] | None = None,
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
    n_dim = len(specs)
    budget = max(8, min(int(max_evals), 80))

    # P1-3.3: For >= 2D problems with sufficient budget, run deterministic LHS seed screening
    # so coupled multi-parameter circuits (e.g. Sallen-Key) escape bad local minima.
    best_x_start = x0.copy()
    best_seed_loss = best_state["loss"]
    lhs_budget = 0
    if n_dim >= 2 and budget >= 20:
        n_lhs = min(5, max(3, budget // 6))
        rng = np.random.default_rng(42)
        for k_idx in range(n_lhs):
            cand_x = np.zeros(n_dim, dtype=float)
            for d_idx, sp in enumerate(specs):
                lo_l, hi_l = sp["log_min"], sp["log_max"]
                frac = (k_idx + float(rng.uniform(0.15, 0.85))) / n_lhs
                cand_x[d_idx] = lo_l + frac * (hi_l - lo_l)
            l_val = _objective(cand_x)
            lhs_budget += 1
            if l_val < best_seed_loss:
                best_seed_loss = l_val
                best_x_start = cand_x.copy()

    # Construct scale-independent explicit initial_simplex in log10 space (0.25~0.30 decade step)
    # so Nelder-Mead never degenerates when log10(init) == 0 (e.g. R=1 Ohm) or overshoots at 100nF!
    simplex = np.zeros((n_dim + 1, n_dim), dtype=float)
    simplex[0] = best_x_start
    for d_idx, sp in enumerate(specs):
        vertex = best_x_start.copy()
        span = max(sp["log_max"] - sp["log_min"], 0.05)
        step = min(0.30, 0.28 * span)
        if vertex[d_idx] + step <= sp["log_max"]:
            vertex[d_idx] += step
        else:
            vertex[d_idx] = max(sp["log_min"], vertex[d_idx] - step)
        simplex[d_idx + 1] = vertex

    rem_fev = max(6, budget - lhs_budget)
    minimize(
        _objective,
        best_x_start,
        method="Nelder-Mead",
        options={
            "initial_simplex": simplex,
            "maxfev": rem_fev,
            "xatol": 0.015,
            "fatol": 0.01,
        },
    )

    # Apply best updates; if E-series snapping is enabled, run STRICT in-bounds discrete neighborhood search (P0-4)!
    snap_arg = None if snap_e_series in ("", "none", None) else snap_e_series
    discrete_evals = 0

    def _e_neighbors(val_num: float, series_name: str, lo: float, hi: float, radius: int = 1) -> list[str]:
        table = {"E12": E12_SERIES, "E24": E24_SERIES, "E96": E96_SERIES}.get(series_name.upper(), E24_SERIES)
        exp_lo = math.floor(math.log10(max(lo, 1e-18))) - 1
        exp_hi = math.floor(math.log10(max(hi, 1e-18))) + 1
        ladder: list[float] = []
        for dec in range(exp_lo, exp_hi + 1):
            sc = 10.0**dec
            for m_val in table:
                v = m_val * sc
                # STRICT P0-4 BOUND CHECK: never allow out-of-bounds standard values!
                if lo * (1.0 - 1e-9) <= v <= hi * (1.0 + 1e-9):
                    ladder.append(v)
        ladder.sort()
        if not ladder:
            return []
        idx_best = min(range(len(ladder)), key=lambda i: abs(math.log(ladder[i] / max(val_num, 1e-18))))
        cands: list[str] = []
        for offset in range(-radius, radius + 1):
            j = idx_best + offset
            if 0 <= j < len(ladder):
                s_val = format_eng_value(ladder[j], sig_figs=3)
                if s_val not in cands:
                    cands.append(s_val)
        return cands

    def _check_spec_pass(primary: dict[str, Any]) -> tuple[bool, list[str]]:
        bounds_to_use: dict[str, dict[str, float]] = {}
        if spec_bounds:
            bounds_to_use = spec_bounds
        else:
            for mk, rule in objectives.items():
                b: dict[str, float] = {}
                if "min" in rule and rule["min"] is not None:
                    b["min"] = float(rule["min"])
                if "max" in rule and rule["max"] is not None:
                    b["max"] = float(rule["max"])
                if "target" in rule and rule["target"] is not None and not b:
                    tgt = float(rule["target"])
                    if mk.lower().endswith("_db"):
                        b = {"min": tgt - 0.6, "max": tgt + 0.6}
                    else:
                        b = {"min": tgt * 0.92, "max": tgt * 1.08}
                if b:
                    bounds_to_use[mk] = b
        fails: list[str] = []
        for mk, bnd in bounds_to_use.items():
            mv = primary.get(mk)
            if not isinstance(mv, (int, float)):
                fails.append(f"{mk} missing")
                continue
            if "min" in bnd and bnd["min"] is not None and mv < float(bnd["min"]):
                fails.append(f"{mk}={mv} < min {bnd['min']}")
            if "max" in bnd and bnd["max"] is not None and mv > float(bnd["max"]):
                fails.append(f"{mk}={mv} > max {bnd['max']}")
        return (len(fails) == 0), fails

    def _check_params_valid(upd: dict[str, str]) -> tuple[bool, list[str]]:
        v_errors: list[str] = []
        for sp in specs:
            raw_s = upd.get(sp["name"])
            if not raw_s:
                continue
            try:
                vn = parse_eng_value(raw_s)
                if vn < sp["min"] * (1.0 - 1e-6) or vn > sp["max"] * (1.0 + 1e-6):
                    v_errors.append(
                        f"{sp['name']}={raw_s} 超出允许范围 [{format_eng_value(sp['min'],3)}, {format_eng_value(sp['max'],3)}]"
                    )
            except ValueError:
                v_errors.append(f"{sp['name']}={raw_s} 数值非法")
        return (len(v_errors) == 0), v_errors

    chosen_updates = dict(best_state["updates"])
    infeasible_reasons: list[str] = []
    if snap_arg:
        neighbor_lists: list[tuple[str, list[str]]] = []
        for sp in specs:
            try:
                opt_v = parse_eng_value(best_state["updates"][sp["name"]])
                cands = _e_neighbors(opt_v, snap_arg, sp["min"], sp["max"], radius=1)
                if not cands:
                    infeasible_reasons.append(
                        f"参数 {sp['name']} 在允许范围 [{format_eng_value(sp['min'],3)}, {format_eng_value(sp['max'],3)}] 内无可用 {snap_arg} 标准值"
                    )
                neighbor_lists.append((sp["name"], cands))
            except ValueError:
                infeasible_reasons.append(f"参数 {sp['name']} 最优值解析失败")
                neighbor_lists.append((sp["name"], []))

        if infeasible_reasons:
            return {
                "ok": False,
                "simulation_ok": True,
                "params_valid": False,
                "feasible": False,
                "nominal_passed": False,
                "all_specs_passed": False,
                "can_auto_apply": False,
                "infeasible_reason": "；".join(infeasible_reasons),
                "spec_failures": infeasible_reasons,
                "evaluations": len(history),
                "continuous_evaluations": len(history),
                "discrete_neighborhood_evaluations": 0,
                "snap_e_series": snap_arg,
                "prefer_lcsc_basic": prefer_lcsc_basic,
                "lcsc_recommendations": [],
                "estimated_extended_fee_saved_cny": 0.0,
                "baseline_loss": round(_compute_loss(base_metrics.get("primary", {})), 5),
                "final_loss": round(best_state["loss"], 5),
                "baseline_metrics": base_metrics.get("primary", {}),
                "final_metrics": base_metrics.get("primary", {}),
                "continuous_optimum": best_state["updates"],
                "changes": [],
                "final_netlist": netlist,
                "baseline_chart": base_chart,
                "final_chart": base_chart,
                "convergence": [{"eval": h["eval"], "loss": h["loss"]} for h in history],
            }

        # Evaluate Cartesian neighborhood for <= 3 params (at most 27 combos), else coordinate descent
        combos: list[dict[str, str]] = []
        if len(neighbor_lists) <= 3:
            names_k = [x[0] for x in neighbor_lists]
            for prod in itertools.product(*(x[1] for x in neighbor_lists)):
                combos.append(dict(zip(names_k, prod)))
        else:
            base_snap = {n: vals[len(vals) // 2] for n, vals in neighbor_lists}
            combos.append(base_snap)
            for n, vals in neighbor_lists:
                for v in vals:
                    c = dict(base_snap)
                    c[n] = v
                    if c not in combos:
                        combos.append(c)

        def _eval_discrete(
            upd: dict[str, str],
        ) -> tuple[tuple[int, int, float], float, dict[str, str], str, SimulationResult, dict[str, Any]]:
            c_net, _ = update_netlist_values(netlist, updates=upd)
            sim = run_spice_simulation(c_net, dll_override=dll_override, bin_override=bin_override)
            if not sim.ok:
                return (1, 999, 1e6), 1e6, upd, c_net, sim, {}
            m = extract_metrics(sim, output_node=output_node, input_node=input_node)
            primary = m.get("primary", {})
            raw_loss = _compute_loss(primary)
            passed_spec, _ = _check_spec_pass(primary)
            non_basic_cnt = 0
            if prefer_lcsc_basic:
                from spicepilot.spice.lcsc_basic_lib import match_lcsc_basic_part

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
                        if not (lm.get("basic_library") and lm.get("exact_match")):
                            non_basic_cnt += 1
            # P1-3.1 Lexicographic ranking: passing ALL spec_bounds ALWAYS strictly beats
            # non-passing candidates; among passing candidates, prefer fewer non-basic parts!
            rank_key = (0 if passed_spec else 1, non_basic_cnt if passed_spec else 0, raw_loss)
            return rank_key, raw_loss, upd, c_net, sim, m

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

    params_valid, param_errors = _check_params_valid(chosen_updates)
    final_primary = final_metrics.get("primary", {}) if final_sim.ok else {}
    nominal_passed, spec_failures = _check_spec_pass(final_primary) if final_sim.ok else (False, ["simulation_failed"])
    can_auto_apply = bool(final_sim.ok and params_valid and nominal_passed)

    if not params_valid:
        infeasible_reasons.extend(param_errors)
        final_netlist = netlist
        final_changes = []
        final_primary = base_metrics.get("primary", {})
    elif not nominal_passed:
        infeasible_reasons.append(
            f"在当前参数上下限约束内未找到同时满足全部指标的组合（越限项：{'; '.join(spec_failures)}，最小 loss={round(final_loss, 4)}）"
        )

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
            if lm.get("basic_library") and lm.get("exact_match"):
                fee_saved += float(lm.get("extended_fee_saved_cny", 0.0))

    final_chart = extract_chart_series(final_sim, output_node=output_node, input_node=input_node) if (final_sim.ok and params_valid) else base_chart

    return {
        "ok": bool(final_sim.ok and params_valid),
        "simulation_ok": bool(final_sim.ok),
        "params_valid": params_valid,
        "feasible": bool(final_sim.ok and params_valid and nominal_passed),
        "nominal_passed": nominal_passed,
        "all_specs_passed": nominal_passed,
        "can_auto_apply": can_auto_apply,
        "spec_failures": spec_failures,
        "infeasible_reason": "；".join(infeasible_reasons) if infeasible_reasons else "",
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
        "final_metrics": final_primary,
        "continuous_optimum": best_state["updates"],
        "changes": final_changes,
        "final_netlist": final_netlist,
        "baseline_chart": base_chart,
        "final_chart": final_chart,
        "convergence": [{"eval": h["eval"], "loss": h["loss"]} for h in history],
    }
