"""SpicePilot MCP Server — exposes deterministic SPICE simulation & tuning tools over MCP."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

try:
    from mcp.server import MCPServer as _MCPServer
except ImportError:
    from mcp.server.fastmcp import FastMCP as _MCPServer  # type: ignore[no-redef]

from spicepilot.spice.analysis import (
    optimize_circuit_parameters,
    run_monte_carlo,
    run_parameter_sweep,
)
from spicepilot.spice.backend import detect_ngspice_engine, run_spice_simulation
from spicepilot.spice.boundary_rca import (
    export_reproducible_project,
    localize_root_cause,
    search_failure_boundaries,
)
from spicepilot.spice.eda_bridge import generate_bom_diff, sanitize_eda_netlist
from spicepilot.spice.lceda_topology import topology_to_spice
from spicepilot.spice.metrics import extract_metrics
from spicepilot.spice.model_library import resolve_and_complete_models
from spicepilot.spice.parser import (
    nearest_e_series,
    parse_eng_value,
    update_netlist_values,
    validate_netlist,
)
from spicepilot.spice.plotter import plot_simulation
from spicepilot.tools.registry import list_example_circuits, load_example_circuit

mcp = _MCPServer(
    "SpicePilot",
    instructions=(
        "Deterministic SPICE circuit simulation, static netlist verification, E12/E24/E96 standard "
        "component snapping, Monte Carlo yield analysis, parameter sweeps, SciPy optimization, "
        "EDA netlist sanitization, BOM ECO diff generation, and waveform plotting powered by ngspice."
    ),
)


@mcp.tool()
def spice_engine_status() -> str:
    """Detect available ngspice backend (LCEDA Pro ngspice.dll or ngspice CLI)."""
    info = detect_ngspice_engine()
    return json.dumps(
        {"backend": info.backend, "path": info.path, "source": info.source},
        ensure_ascii=False,
    )


@mcp.tool()
def spice_validate_netlist(netlist: str) -> str:
    """Validate SPICE netlist syntax, ground connection, floating nodes, and extract components."""
    return json.dumps(validate_netlist(netlist), ensure_ascii=False)


@mcp.tool()
def spice_simulate(
    netlist: str,
    output_node: str = "out",
    input_node: str = "",
    analysis_override: str = "",
    check_freq_hz: float | None = None,
    save_plot_path: str = "",
) -> str:
    """Run real ngspice AC/Transient/OP simulation and extract quantitative circuit metrics."""
    sim = run_spice_simulation(
        netlist=netlist,
        analysis_override=analysis_override or None,
    )
    metrics = extract_metrics(
        sim,
        output_node=output_node or None,
        input_node=input_node or None,
        check_freq_hz=check_freq_hz,
    )
    result: dict[str, Any] = {"metrics": metrics}
    if save_plot_path and sim.ok:
        saved = plot_simulation(
            sim,
            save_path=Path(save_plot_path),
            output_node=output_node or None,
            input_node=input_node or None,
        )
        result["plot_file"] = str(saved) if saved else None
    return json.dumps(result, ensure_ascii=False)


@mcp.tool()
def spice_update_components(
    netlist: str,
    updates: dict[str, str],
    snap_e_series: str = "none",
) -> str:
    """Update component or .param values in a SPICE netlist, optionally snapping to E12/E24/E96."""
    snap = None if snap_e_series in ("", "none", None) else snap_e_series
    updated, changes = update_netlist_values(netlist, updates=updates, snap_e_series=snap)
    return json.dumps(
        {"updated_netlist": updated, "changes": changes},
        ensure_ascii=False,
    )


@mcp.tool()
def spice_match_e_series(value: str, series: str = "E24") -> str:
    """Snap a calculated value (e.g. '1.59k', '33.2n') to nearest E12/E24/E96 standard part."""
    val = parse_eng_value(value)
    return json.dumps(nearest_e_series(val, series=series), ensure_ascii=False)


@mcp.tool()
def spice_list_examples() -> str:
    """List built-in SPICE example circuits included with SpicePilot."""
    return json.dumps({"examples": list_example_circuits()}, ensure_ascii=False)


@mcp.tool()
def spice_load_example(name: str) -> str:
    """Load a built-in SPICE example circuit netlist by name."""
    return json.dumps({"name": name, "netlist": load_example_circuit(name)}, ensure_ascii=False)


@mcp.tool()
def spice_monte_carlo(
    netlist: str,
    output_node: str = "out",
    input_node: str = "",
    trials: int = 20,
    r_tol_pct: float = 1.0,
    c_tol_pct: float = 10.0,
    l_tol_pct: float = 10.0,
    spec_bounds_json: str = "",
) -> str:
    """Run Monte Carlo passive tolerance and yield analysis on a SPICE netlist."""
    spec_bounds: dict[str, dict[str, float]] | None = None
    if spec_bounds_json.strip():
        try:
            spec_bounds = json.loads(spec_bounds_json)
        except json.JSONDecodeError as exc:
            return json.dumps(
                {"ok": False, "error": f"Invalid spec_bounds_json: {exc}"},
                ensure_ascii=False,
            )

    res = run_monte_carlo(
        netlist=netlist,
        output_node=output_node or "out",
        input_node=input_node or None,
        trials=trials,
        r_tol_pct=r_tol_pct,
        c_tol_pct=c_tol_pct,
        l_tol_pct=l_tol_pct,
        spec_bounds=spec_bounds,
    )
    if not res.get("ok"):
        return json.dumps(res, ensure_ascii=False)

    compact_stats = {
        k: {mk: mv for mk, mv in v.items() if mk != "histogram"}
        for k, v in (res.get("stats") or {}).items()
    }
    payload = {
        "ok": True,
        "trials": res["trials"],
        "converged": res["converged"],
        "passed": res["passed"],
        "yield_pct": res["yield_pct"],
        "tolerances": res["tolerances"],
        "perturbed_components": res["perturbed_components"],
        "spec_bounds": res["spec_bounds"],
        "nominal_metrics": res["nominal_metrics"],
        "stats": compact_stats,
    }
    return json.dumps(payload, ensure_ascii=False)


@mcp.tool()
def spice_parameter_sweep(
    netlist: str,
    target: str,
    values_csv: str = "",
    start: str = "",
    stop: str = "",
    steps: int = 6,
    scale: str = "log",
    output_node: str = "out",
    input_node: str = "",
) -> str:
    """Run a 1D parameter sweep over a component or .param and compute normalized sensitivities."""
    values = [v.strip() for v in values_csv.split(",") if v.strip()] if values_csv.strip() else None
    res = run_parameter_sweep(
        netlist=netlist,
        target=target,
        values=values,
        start=start or None,
        stop=stop or None,
        steps=steps,
        scale=scale,
        output_node=output_node or "out",
        input_node=input_node or None,
    )
    if not res.get("ok"):
        return json.dumps(res, ensure_ascii=False)

    compact_points = [
        {
            "value": p["value"],
            "numeric_value": p["numeric_value"],
            "ok": p["ok"],
            "primary": p["primary"],
        }
        for p in res.get("points", [])
    ]
    payload = {
        "ok": True,
        "target": res["target"],
        "count": res["count"],
        "points": compact_points,
        "normalized_sensitivity": res.get("normalized_sensitivity", {}),
    }
    return json.dumps(payload, ensure_ascii=False)


@mcp.tool()
def spice_optimize(
    netlist: str,
    tunable_params_json: str,
    objectives_json: str,
    output_node: str = "out",
    input_node: str = "",
    snap_e_series: str = "E24",
    max_evals: int = 30,
) -> str:
    """Run SciPy Nelder-Mead + ngspice numerical optimization with optional E-series snapping."""
    try:
        tunable_params = json.loads(tunable_params_json)
    except json.JSONDecodeError as exc:
        return json.dumps(
            {"ok": False, "error": f"Invalid tunable_params_json: {exc}"},
            ensure_ascii=False,
        )
    try:
        objectives = json.loads(objectives_json)
    except json.JSONDecodeError as exc:
        return json.dumps(
            {"ok": False, "error": f"Invalid objectives_json: {exc}"},
            ensure_ascii=False,
        )

    res = optimize_circuit_parameters(
        netlist=netlist,
        tunable_params=tunable_params,
        objectives=objectives,
        output_node=output_node or "out",
        input_node=input_node or None,
        snap_e_series=snap_e_series,
        max_evals=max_evals,
    )
    if not res.get("ok"):
        return json.dumps(res, ensure_ascii=False)

    payload = {
        "ok": True,
        "evaluations": res["evaluations"],
        "snap_e_series": res["snap_e_series"],
        "baseline_loss": res["baseline_loss"],
        "final_loss": res["final_loss"],
        "baseline_metrics": res["baseline_metrics"],
        "final_metrics": res["final_metrics"],
        "continuous_optimum": res["continuous_optimum"],
        "changes": res["changes"],
        "final_netlist": res["final_netlist"],
    }
    return json.dumps(payload, ensure_ascii=False)


@mcp.tool()
def spice_sanitize_eda_netlist(
    raw_netlist: str,
    default_analysis: str = ".ac dec 50 1 1meg",
    inject_ac_if_missing: bool = False,
) -> str:
    """Clean and normalize SPICE netlists exported from LCEDA Pro, KiCad, or LTspice."""
    res = sanitize_eda_netlist(
        raw_netlist=raw_netlist,
        default_analysis=default_analysis,
        inject_ac_if_missing=inject_ac_if_missing,
    )
    return json.dumps(res, ensure_ascii=False)


@mcp.tool()
def spice_bom_diff(
    initial_netlist: str,
    final_netlist: str,
    series: str = "E24",
) -> str:
    """Generate a structured BOM Engineering Change Order (ECO) diff in JSON, Markdown, and CSV."""
    res = generate_bom_diff(
        initial_netlist=initial_netlist,
        final_netlist=final_netlist,
        series=series,
    )
    return json.dumps(res, ensure_ascii=False)


@mcp.tool()
def spice_complete_models(netlist: str) -> str:
    """Auto-detect missing SPICE device models (Op-Amps, Diodes, BJTs, MOSFETs, LDOs), inject verified models, and validate."""
    return json.dumps(resolve_and_complete_models(netlist), ensure_ascii=False)


@mcp.tool()
def spice_parse_lceda_topology(
    topology_json: str,
    goal: str = "",
    output_node: str = "",
    input_node: str = "",
) -> str:
    """Parse 嘉立创 EDA Pro schematic topology JSON into a model-completed, ngspice-ready SPICE netlist."""
    try:
        topo = json.loads(topology_json)
    except json.JSONDecodeError as exc:
        return json.dumps({"ok": False, "error": f"Invalid topology_json: {exc}"}, ensure_ascii=False)
    res = topology_to_spice(
        topology=topo,
        goal=goal,
        output_net=output_node or None,
        input_net=input_node or None,
    )
    return json.dumps(res, ensure_ascii=False)


@mcp.tool()
def spice_boundary_rca(
    netlist: str,
    spec_bounds_json: str,
    output_node: str = "out",
    input_node: str = "",
    r_tol_pct: float = 5.0,
    c_tol_pct: float = 10.0,
    l_tol_pct: float = 10.0,
) -> str:
    """Search extreme temperature (-40~125°C), load, and tolerance boundaries and localize root-cause components & network nodes."""
    try:
        spec_bounds = json.loads(spec_bounds_json)
    except json.JSONDecodeError as exc:
        return json.dumps({"ok": False, "error": f"Invalid spec_bounds_json: {exc}"}, ensure_ascii=False)
    bounds = search_failure_boundaries(
        netlist=netlist,
        spec_bounds=spec_bounds,
        output_node=output_node or "out",
        input_node=input_node or None,
        r_tol_pct=r_tol_pct,
        c_tol_pct=c_tol_pct,
        l_tol_pct=l_tol_pct,
    )
    if not bounds.get("ok"):
        return json.dumps(bounds, ensure_ascii=False)
    rca = localize_root_cause(netlist=netlist, boundary_result=bounds, spec_bounds=spec_bounds)
    return json.dumps({"ok": True, "boundaries": bounds, "rca": rca}, ensure_ascii=False)


@mcp.tool()
def spice_export_reproducible(
    project_name: str,
    initial_netlist: str,
    final_netlist: str,
    goal: str,
    output_node: str = "out",
    input_node: str = "",
    output_dir: str = "runs",
) -> str:
    """Export a self-contained reproducible simulation project folder & ZIP archive with waveforms, BOM ECO, and reproduce.py."""
    res = export_reproducible_project(
        output_dir=Path(output_dir),
        project_name=project_name,
        initial_netlist=initial_netlist,
        final_netlist=final_netlist,
        goal=goal,
        output_node=output_node or "out",
        input_node=input_node or None,
    )
    return json.dumps(res, ensure_ascii=False)


def run_mcp_server() -> None:
    """Run SpicePilot MCP server on stdio transport."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    run_mcp_server()
