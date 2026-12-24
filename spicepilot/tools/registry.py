"""Tool definitions and stateful runtime for AI-driven SPICE simulation & closed-loop tuning."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from spicepilot.models.base import ToolDefinition
from spicepilot.spice.analysis import (
    optimize_circuit_parameters,
    run_monte_carlo,
    run_parameter_sweep,
)
from spicepilot.spice.backend import SimulationResult, run_spice_simulation
from spicepilot.spice.boundary_rca import (
    localize_root_cause,
    search_failure_boundaries,
)
from spicepilot.spice.eda_bridge import generate_bom_diff
from spicepilot.spice.lceda_topology import slice_subcircuit_topology
from spicepilot.spice.lcsc_basic_lib import match_lcsc_basic_part
from spicepilot.spice.metrics import extract_metrics
from spicepilot.spice.model_library import resolve_and_complete_models, synthesize_datasheet_model
from spicepilot.spice.parser import (
    nearest_e_series,
    parse_eng_value,
    update_netlist_values,
    validate_netlist,
)
from spicepilot.spice.pcb_parasitics import compare_pre_post_layout
from spicepilot.spice.plotter import extract_chart_series, plot_simulation
from spicepilot.spice.soa_stress import run_soa_derating_check

EXAMPLES_DIR = Path(__file__).resolve().parents[2] / "examples"


def list_example_circuits() -> list[dict[str, str]]:
    """Return metadata for built-in example/benchmark SPICE netlists."""
    items: list[dict[str, str]] = []
    if not EXAMPLES_DIR.is_dir():
        return items
    for p in sorted(EXAMPLES_DIR.glob("*.cir")):
        first_line = p.read_text(encoding="utf-8").splitlines()[0].lstrip("* ").strip()
        items.append({"name": p.stem, "filename": p.name, "title": first_line})
    return items


def load_example_circuit(name: str) -> str:
    stem = Path(name).stem
    path = EXAMPLES_DIR / f"{stem}.cir"
    if not path.is_file():
        available = [x["name"] for x in list_example_circuits()]
        raise FileNotFoundError(f"Example '{name}' not found. Available: {available}")
    return path.read_text(encoding="utf-8")


def build_tool_definitions() -> list[ToolDefinition]:
    """Return provider-agnostic ToolDefinitions usable by DeepSeek, GPT, and Gemini."""
    return [
        ToolDefinition(
            name="validate_netlist",
            description=(
                "Parse and statically validate a SPICE netlist before simulation. "
                "Checks ground reference, floating nodes, duplicate components, analysis directives, "
                "and returns all tunable components and .param entries."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "netlist": {
                        "type": "string",
                        "description": "Full SPICE netlist text (optional if using current working netlist).",
                    }
                },
                "required": [],
            },
        ),
        ToolDefinition(
            name="simulate_circuit",
            description=(
                "Run real ngspice physical circuit simulation (AC / Transient / DC / OP) on the "
                "current or supplied SPICE netlist and extract quantitative metrics (gain, -3dB cutoff, "
                "peaking, phase, rolloff, steady voltage, ripple, overshoot, rise/settling time)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "netlist": {
                        "type": "string",
                        "description": (
                            "Optional full SPICE netlist. If omitted, simulates the current working netlist."
                        ),
                    },
                    "output_node": {
                        "type": "string",
                        "description": "Target output node name to measure (e.g. 'out', 'vout').",
                    },
                    "input_node": {
                        "type": "string",
                        "description": "Optional input reference node for transfer function gain calculation (e.g. 'in').",
                    },
                    "analysis_override": {
                        "type": "string",
                        "description": "Optional SPICE analysis command override, e.g. '.ac dec 50 1 1meg' or '.tran 1u 5m'.",
                    },
                    "check_freq_hz": {
                        "type": "number",
                        "description": "Optional specific frequency in Hz to inspect gain (dB) during AC analysis.",
                    },
                    "note": {
                        "type": "string",
                        "description": "Short label for this simulation iteration (e.g. 'baseline', 'iter1_adjust_R1').",
                    },
                },
                "required": ["output_node"],
            },
        ),
        ToolDefinition(
            name="update_components",
            description=(
                "Safely update one or more component values (e.g. R1, R2, C1, L1) or .param values "
                "in the current working SPICE netlist, optionally snapping R/C/L to E12/E24/E96 standard values."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "updates": {
                        "type": "object",
                        "description": "Mapping of component/param name to new SPICE value, e.g. {'R1': '4.7k', 'C1': '10n'}.",
                        "additionalProperties": {"type": "string"},
                    },
                    "snap_e_series": {
                        "type": "string",
                        "enum": ["none", "E12", "E24", "E96"],
                        "description": "Optional standard preferred value series to snap R/C/L components to.",
                    },
                },
                "required": ["updates"],
            },
        ),
        ToolDefinition(
            name="match_e_series",
            description=(
                "Find the nearest standard industrial E12 / E24 / E96 component value for a calculated "
                "resistance, capacitance, or inductance, returning SPICE notation and relative error."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "value": {
                        "type": "string",
                        "description": "Target value in SPICE notation or numeric string, e.g. '1.59k', '31.8n', '4700'.",
                    },
                    "series": {
                        "type": "string",
                        "enum": ["E12", "E24", "E96"],
                        "description": "Standard series (default E24).",
                    },
                },
                "required": ["value"],
            },
        ),
        ToolDefinition(
            name="list_or_load_example",
            description="List available built-in SPICE example circuits or load one into the workspace.",
            parameters={
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Optional example name to load. If omitted, returns list of available examples.",
                    }
                },
                "required": [],
            },
        ),
        ToolDefinition(
            name="run_monte_carlo",
            description=(
                "Run Monte Carlo tolerance and production yield analysis across passive R/C/L components "
                "on the current working netlist. Returns yield %, passed/total trials, per-metric statistics "
                "(nominal, mean, std, min, p5, p95, max, Cpk), and tolerance settings."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "output_node": {
                        "type": "string",
                        "description": "Target output node name to evaluate (default 'out').",
                    },
                    "input_node": {
                        "type": "string",
                        "description": "Optional input reference node for transfer function gain.",
                    },
                    "trials": {
                        "type": "integer",
                        "description": "Number of Monte Carlo trials (3 to 100, default 20).",
                    },
                    "r_tol_pct": {
                        "type": "number",
                        "description": "Resistor tolerance percentage (default 1.0).",
                    },
                    "c_tol_pct": {
                        "type": "number",
                        "description": "Capacitor tolerance percentage (default 10.0).",
                    },
                    "l_tol_pct": {
                        "type": "number",
                        "description": "Inductor tolerance percentage (default 10.0).",
                    },
                    "spec_bounds": {
                        "type": "object",
                        "description": (
                            "Optional pass/fail specification bounds per metric, e.g. "
                            "{'f_3db_hz': {'min': 950, 'max': 1050}, 'peaking_db': {'max': 0.5}}."
                        ),
                        "additionalProperties": {
                            "type": "object",
                            "properties": {
                                "min": {"type": "number"},
                                "max": {"type": "number"},
                            },
                        },
                    },
                },
                "required": [],
            },
        ),
        ToolDefinition(
            name="run_parameter_sweep",
            description=(
                "Run a 1D parameter sweep over a component (e.g. R1, C1) or .param on the current working "
                "netlist, returning per-point metrics and normalized sensitivities."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": "Component or .param name to sweep (e.g. 'R1', 'C1').",
                    },
                    "values": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Explicit list of SPICE values to evaluate, e.g. ['1k', '2.2k', '4.7k'].",
                    },
                    "start": {
                        "type": "string",
                        "description": "Start value if sweeping a range instead of explicit values (e.g. '1k').",
                    },
                    "stop": {
                        "type": "string",
                        "description": "Stop value if sweeping a range (e.g. '100k').",
                    },
                    "steps": {
                        "type": "integer",
                        "description": "Number of sweep points between start and stop (2 to 15, default 6).",
                    },
                    "scale": {
                        "type": "string",
                        "enum": ["log", "linear"],
                        "description": "Spacing between start and stop (default 'log').",
                    },
                    "output_node": {
                        "type": "string",
                        "description": "Target output node name (default 'out').",
                    },
                    "input_node": {
                        "type": "string",
                        "description": "Optional input reference node.",
                    },
                },
                "required": ["target"],
            },
        ),
        ToolDefinition(
            name="optimize_parameters",
            description=(
                "Run SciPy Nelder-Mead numerical circuit optimization backed by real ngspice simulations, "
                "optionally snapping the optimum to E12/E24/E96 standard values and updating the working netlist."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "tunable_params": {
                        "type": "array",
                        "description": "List of tunable components/params with optional min/max/init bounds.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "min": {"type": "string"},
                                "max": {"type": "string"},
                                "init": {"type": "string"},
                            },
                            "required": ["name"],
                        },
                    },
                    "objectives": {
                        "type": "object",
                        "description": (
                            "Metric objectives mapping metric name to rules (target, min, max, weight), e.g. "
                            "{'f_3db_hz': {'target': 1000, 'weight': 2.0}, 'peaking_db': {'max': 0.3}}."
                        ),
                        "additionalProperties": {
                            "type": "object",
                            "properties": {
                                "target": {"type": "number"},
                                "min": {"type": "number"},
                                "max": {"type": "number"},
                                "weight": {"type": "number"},
                            },
                        },
                    },
                    "spec_bounds": {
                        "type": "object",
                        "description": "Optional strict pass/fail spec bounds used for lexicographic E-series + LCSC Basic ranking.",
                        "additionalProperties": {
                            "type": "object",
                            "properties": {
                                "min": {"type": "number"},
                                "max": {"type": "number"},
                            },
                        },
                    },
                    "prefer_lcsc_basic": {
                        "type": "boolean",
                        "description": "Prefer LCSC SMT Basic Library parts among passing discrete candidates (default true).",
                    },
                    "output_node": {
                        "type": "string",
                        "description": "Target output node name (default 'out').",
                    },
                    "input_node": {
                        "type": "string",
                        "description": "Optional input reference node.",
                    },
                    "snap_e_series": {
                        "type": "string",
                        "enum": ["none", "E12", "E24", "E96"],
                        "description": "Preferred standard value series for final snapping (default 'E24').",
                    },
                    "max_evals": {
                        "type": "integer",
                        "description": "Maximum ngspice evaluations for the optimizer (default 35).",
                    },
                },
                "required": ["tunable_params", "objectives"],
            },
        ),
        ToolDefinition(
            name="generate_bom_diff",
            description=(
                "Generate a BOM Engineering Change Order (ECO) diff comparing the initial baseline netlist "
                "against the current working netlist, including recommended E-series procurement specs."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "series": {
                        "type": "string",
                        "enum": ["E12", "E24", "E96"],
                        "description": "Standard component series for procurement recommendations (default 'E24').",
                    }
                },
                "required": [],
            },
        ),
        ToolDefinition(
            name="complete_models",
            description=(
                "Scan the current SPICE netlist for missing active device models (Op-Amps, Diodes, BJTs, "
                "MOSFETs, Switches, LDOs), auto-inject verified ngspice models, update the working netlist, "
                "and report any unresolved models."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "allow_generic_fallback": {
                        "type": "boolean",
                        "description": "Whether to substitute generic macro-models for unknown ICs (default false).",
                    },
                    "custom_lib_text": {
                        "type": "string",
                        "description": "Optional custom .model/.subckt SPICE library text to append.",
                    },
                    "ignored_designators": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional designators to comment out if unresolved.",
                    },
                },
                "required": [],
            },
        ),
        ToolDefinition(
            name="analyze_boundaries_and_rca",
            description=(
                "Search extreme temperature (-40~125°C), load (Rload), and dual-sided worst-case tolerance "
                "boundaries on the current working netlist, and localize root-cause components & network nodes "
                "with separated temperature, load, and tolerance attribution."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "spec_bounds": {
                        "type": "object",
                        "description": "Pass/fail design spec bounds, e.g. {'f_3db_hz': {'min': 920, 'max': 1080}}.",
                        "additionalProperties": {
                            "type": "object",
                            "properties": {
                                "min": {"type": "number"},
                                "max": {"type": "number"},
                            },
                        },
                    },
                    "output_node": {
                        "type": "string",
                        "description": "Target output node name (default 'out').",
                    },
                    "input_node": {
                        "type": "string",
                        "description": "Optional input reference node.",
                    },
                    "r_tol_pct": {"type": "number", "description": "Resistor tolerance % (default 5.0)."},
                    "c_tol_pct": {"type": "number", "description": "Capacitor tolerance % (default 10.0)."},
                    "l_tol_pct": {"type": "number", "description": "Inductor tolerance % (default 10.0)."},
                },
                "required": ["spec_bounds"],
            },
        ),
        ToolDefinition(
            name="run_soa_check",
            description=(
                "Run hardware Safe Operating Area (SOA) electrical & thermal derating check on the current working "
                "netlist (peak voltage vs rated V, steady power vs package rating, inductor peak current vs Isat, "
                "diode/LDO dissipation, and MLCC DC-bias capacitance loss)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "max_v_ratio": {"type": "number", "description": "Voltage derating ratio limit (default 0.70)."},
                    "max_p_ratio": {"type": "number", "description": "Power derating ratio limit (default 0.50)."},
                },
                "required": [],
            },
        ),
        ToolDefinition(
            name="match_lcsc_basic",
            description=(
                "Match a component value to 嘉立创 SMT 基础库 (LCSC Basic Library, zero extended feeder fee) "
                "with optional minimum voltage, minimum power, or C0G low-temp-drift dielectric preference."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "description": "Component kind: R, C, L, D, M, or X."},
                    "value_str": {"type": "string", "description": "Component value or part name, e.g. '4.7k', '100n', 'LM358'."},
                    "min_voltage_v": {"type": "number", "description": "Minimum rated voltage (V) for capacitors."},
                    "min_power_w": {"type": "number", "description": "Minimum rated power (W) for resistors."},
                    "prefer_c0g": {"type": "boolean", "description": "Prefer ultra-low-drift C0G/NP0 dielectric for capacitors."},
                },
                "required": ["kind", "value_str"],
            },
        ),
        ToolDefinition(
            name="slice_subcircuit",
            description=(
                "Slice a local analog/power subcircuit from a large multi-IC LCEDA Pro schematic topology JSON "
                "either by selected primitive IDs or by BFS hops from a target signal net (stopping at MCU/digital ICs)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "topology": {"type": "object", "description": "Full LCEDA Pro schematic topology JSON object."},
                    "selected_primitive_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional list of box-selected primitiveIds or designators.",
                    },
                    "target_net": {"type": "string", "description": "Optional seed signal net for BFS slicing (e.g. 'ADC_IN')."},
                    "max_hops": {"type": "integer", "description": "Maximum BFS hops from target_net (default 2)."},
                },
                "required": ["topology"],
            },
        ),
        ToolDefinition(
            name="synthesize_datasheet_model",
            description=(
                "Synthesize a parameterized ngspice .subckt/.model from datasheet specs (opamp/ldo/nmos/diode), "
                "run an automated ngspice testbench verification, and optionally append it into the working netlist."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "model_name": {"type": "string", "description": "Target SPICE model/subckt name, e.g. 'SGM358'."},
                    "category": {
                        "type": "string",
                        "enum": ["opamp", "ldo", "nmos", "diode"],
                        "description": "Device category.",
                    },
                    "specs": {"type": "object", "description": "Datasheet electrical parameters (e.g. gbw_hz, aol, pins, vout_v, vdrop_v, vto, rdson)."},
                    "inject_into_netlist": {"type": "boolean", "description": "Append synthesized model before .end of current working netlist (default true)."},
                },
                "required": ["model_name", "category"],
            },
        ),
        ToolDefinition(
            name="compare_pcb_parasitics",
            description=(
                "Back-annotate microstrip PCB trace inductance/resistance/capacitance parasitics onto specified nets "
                "and compare Pre-Layout vs Post-Layout simulation metrics."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "trace_specs": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "net": {"type": "string"},
                                "length_mm": {"type": "number"},
                                "width_mm": {"type": "number"},
                                "vias": {"type": "integer"},
                            },
                            "required": ["net", "length_mm"],
                        },
                        "description": "List of PCB trace specs to back-annotate.",
                    },
                    "output_node": {"type": "string", "description": "Target output node to compare."},
                    "input_node": {"type": "string", "description": "Optional input reference node."},
                },
                "required": ["trace_specs"],
            },
        ),
    ]


@dataclass
class IterationRecord:
    iteration: int
    note: str
    netlist: str
    metrics: dict[str, Any]
    changes: list[dict[str, Any]] = field(default_factory=list)
    chart_series: dict[str, Any] = field(default_factory=dict)
    plot_file: str | None = None


class SpiceToolRuntime:
    """Maintains working netlist, simulation history, and artifacts during an agent run."""

    def __init__(
        self,
        initial_netlist: str = "",
        output_dir: str | Path | None = None,
        dll_override: str = "",
        bin_override: str = "",
    ) -> None:
        self.current_netlist: str = initial_netlist
        self.initial_netlist: str = initial_netlist
        self.output_dir: Path | None = Path(output_dir) if output_dir else None
        self.dll_override = dll_override
        self.bin_override = bin_override

        self.iterations: list[IterationRecord] = []
        self.sim_results: list[SimulationResult] = []
        self._pending_changes: list[dict[str, Any]] = []
        self.last_output_node: str | None = None
        self.last_input_node: str | None = None
        self.last_soa_result: dict[str, Any] | None = None
        self.last_rca_result: dict[str, Any] | None = None

    def execute(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Dispatch a tool call from any LLM provider and return JSON-serializable result."""
        try:
            if tool_name == "validate_netlist":
                net = arguments.get("netlist") or self.current_netlist
                if arguments.get("netlist"):
                    self.current_netlist = net
                return validate_netlist(net)

            if tool_name == "update_components":
                updates = arguments.get("updates") or {}
                if not isinstance(updates, dict) or not updates:
                    return {"ok": False, "error": "updates must be a non-empty object mapping name->value."}
                snap = arguments.get("snap_e_series")
                if snap in (None, "", "none"):
                    snap = None
                updated_net, changes = update_netlist_values(
                    self.current_netlist, updates=updates, snap_e_series=snap
                )
                self.current_netlist = updated_net
                self._pending_changes.extend(changes)
                return {
                    "ok": True,
                    "changes": changes,
                    "updated_netlist": updated_net,
                }

            if tool_name == "simulate_circuit":
                net = arguments.get("netlist") or self.current_netlist
                if not net.strip():
                    return {"ok": False, "error": "No netlist provided or loaded."}
                self.current_netlist = net
                output_node = arguments.get("output_node")
                input_node = arguments.get("input_node")
                analysis_override = arguments.get("analysis_override")
                check_freq_hz = arguments.get("check_freq_hz")
                note = arguments.get("note") or f"sim_{len(self.iterations) + 1}"

                self.last_output_node = output_node or self.last_output_node
                self.last_input_node = input_node or self.last_input_node

                sim = run_spice_simulation(
                    netlist=net,
                    analysis_override=analysis_override,
                    dll_override=self.dll_override,
                    bin_override=self.bin_override,
                )
                metrics = extract_metrics(
                    sim,
                    output_node=output_node,
                    input_node=input_node,
                    check_freq_hz=float(check_freq_hz) if check_freq_hz is not None else None,
                )
                chart_series = extract_chart_series(
                    sim, output_node=output_node, input_node=input_node
                )

                iter_idx = len(self.iterations) + 1
                plot_file: str | None = None
                if self.output_dir and sim.ok:
                    baseline = self.sim_results[0] if self.sim_results else None
                    safe_note = re.sub(r"[^A-Za-z0-9_\-]", "_", str(note)).strip("_")[:40] or "sim"
                    png_path = self.output_dir / f"iter_{iter_idx:02d}_{safe_note}.png"
                    saved = plot_simulation(
                        sim,
                        save_path=png_path,
                        output_node=output_node,
                        input_node=input_node,
                        title=f"SpicePilot #{iter_idx}: {note}",
                        baseline_sim=baseline if iter_idx > 1 else None,
                    )
                    if saved:
                        plot_file = str(saved)

                rec = IterationRecord(
                    iteration=iter_idx,
                    note=note,
                    netlist=sim.netlist_used or net,
                    metrics=metrics,
                    changes=list(self._pending_changes),
                    chart_series=chart_series,
                    plot_file=plot_file,
                )
                self._pending_changes.clear()
                self.iterations.append(rec)
                self.sim_results.append(sim)

                # Return concise metrics to the LLM (omit raw chart arrays to save tokens)
                return {
                    "iteration": iter_idx,
                    "note": note,
                    "metrics": metrics,
                    "plot_file": plot_file,
                }

            if tool_name == "match_e_series":
                val = parse_eng_value(arguments["value"])
                series = arguments.get("series", "E24")
                return nearest_e_series(val, series=series)

            if tool_name == "list_or_load_example":
                name = arguments.get("name")
                if not name:
                    return {"examples": list_example_circuits()}
                net = load_example_circuit(name)
                self.current_netlist = net
                if not self.initial_netlist:
                    self.initial_netlist = net
                return {"ok": True, "name": name, "netlist": net}

            if tool_name == "run_monte_carlo":
                if not self.current_netlist.strip():
                    return {"ok": False, "error": "No working netlist loaded."}
                output_node = arguments.get("output_node") or self.last_output_node or "out"
                input_node = arguments.get("input_node") or self.last_input_node
                res = run_monte_carlo(
                    netlist=self.current_netlist,
                    output_node=output_node,
                    input_node=input_node,
                    trials=int(arguments.get("trials", 20)),
                    r_tol_pct=float(arguments.get("r_tol_pct", 1.0)),
                    c_tol_pct=float(arguments.get("c_tol_pct", 10.0)),
                    l_tol_pct=float(arguments.get("l_tol_pct", 10.0)),
                    spec_bounds=arguments.get("spec_bounds"),
                    dll_override=self.dll_override,
                    bin_override=self.bin_override,
                )
                if not res.get("ok"):
                    return res
                # Omit raw large envelope arrays and histogram bins to save LLM tokens
                compact_stats = {
                    k: {mk: mv for mk, mv in v.items() if mk != "histogram"}
                    for k, v in (res.get("stats") or {}).items()
                }
                return {
                    "ok": True,
                    "trials": res["trials"],
                    "converged": res["converged"],
                    "passed": res["passed"],
                    "yield_pct": res["yield_pct"],
                    "tolerances": res["tolerances"],
                    "perturbed_components": res["perturbed_components"],
                    "spec_bounds": res["spec_bounds"],
                    "stats": compact_stats,
                }

            if tool_name == "run_parameter_sweep":
                if not self.current_netlist.strip():
                    return {"ok": False, "error": "No working netlist loaded."}
                target = str(arguments.get("target") or "").strip()
                if not target:
                    return {"ok": False, "error": "target parameter or component name is required."}
                output_node = arguments.get("output_node") or self.last_output_node or "out"
                input_node = arguments.get("input_node") or self.last_input_node
                res = run_parameter_sweep(
                    netlist=self.current_netlist,
                    target=target,
                    values=arguments.get("values"),
                    start=arguments.get("start"),
                    stop=arguments.get("stop"),
                    steps=int(arguments.get("steps", 6)),
                    scale=str(arguments.get("scale", "log")),
                    output_node=output_node,
                    input_node=input_node,
                    dll_override=self.dll_override,
                    bin_override=self.bin_override,
                )
                if not res.get("ok"):
                    return res
                compact_points = [
                    {
                        "value": p["value"],
                        "ok": p["ok"],
                        "primary": p["primary"],
                    }
                    for p in res.get("points", [])
                ]
                return {
                    "ok": True,
                    "target": res["target"],
                    "count": res["count"],
                    "points": compact_points,
                    "normalized_sensitivity": res.get("normalized_sensitivity", {}),
                }

            if tool_name == "optimize_parameters":
                if not self.current_netlist.strip():
                    return {"ok": False, "error": "No working netlist loaded."}
                output_node = arguments.get("output_node") or self.last_output_node or "out"
                input_node = arguments.get("input_node") or self.last_input_node
                res = optimize_circuit_parameters(
                    netlist=self.current_netlist,
                    tunable_params=arguments.get("tunable_params") or [],
                    objectives=arguments.get("objectives") or {},
                    spec_bounds=arguments.get("spec_bounds"),
                    output_node=output_node,
                    input_node=input_node,
                    snap_e_series=str(arguments.get("snap_e_series", "E24")),
                    prefer_lcsc_basic=bool(arguments.get("prefer_lcsc_basic", True)),
                    max_evals=int(arguments.get("max_evals", 35)),
                    dll_override=self.dll_override,
                    bin_override=self.bin_override,
                )
                applied_to_working = False
                if res.get("can_auto_apply") and res.get("final_netlist"):
                    self.current_netlist = res["final_netlist"]
                    applied_to_working = True
                    if res.get("changes"):
                        self._pending_changes.extend(res["changes"])
                if not res.get("ok"):
                    return res
                return {
                    "ok": bool(res.get("ok")),
                    "simulation_ok": res.get("simulation_ok", True),
                    "params_valid": res.get("params_valid", True),
                    "feasible": res.get("feasible", True),
                    "nominal_passed": res.get("nominal_passed", False),
                    "can_auto_apply": res.get("can_auto_apply", False),
                    "applied_to_working_netlist": applied_to_working,
                    "spec_failures": res.get("spec_failures", []),
                    "infeasible_reason": res.get("infeasible_reason", ""),
                    "evaluations": res["evaluations"],
                    "snap_e_series": res["snap_e_series"],
                    "baseline_loss": res["baseline_loss"],
                    "final_loss": res["final_loss"],
                    "baseline_metrics": res["baseline_metrics"],
                    "final_metrics": res["final_metrics"],
                    "continuous_optimum": res["continuous_optimum"],
                    "changes": res["changes"],
                    "lcsc_recommendations": res.get("lcsc_recommendations", []),
                }

            if tool_name == "generate_bom_diff":
                if not self.initial_netlist.strip() or not self.current_netlist.strip():
                    return {"ok": False, "error": "Initial or current netlist is missing."}
                series = str(arguments.get("series", "E24"))
                res = generate_bom_diff(
                    self.initial_netlist,
                    self.current_netlist,
                    series=series,
                    soa_result=self.last_soa_result,
                    rca_result=self.last_rca_result,
                )
                return {
                    "ok": res["ok"],
                    "series": res["series"],
                    "total_components": res["total_components"],
                    "modified_count": res["modified_count"],
                    "basic_library_coverage": res.get("basic_library_coverage"),
                    "estimated_extended_fee_saved_cny": res.get("estimated_extended_fee_saved_cny"),
                    "changed_rows": res["changed_rows"],
                    "markdown": res["markdown"],
                }

            if tool_name == "complete_models":
                if not self.current_netlist.strip():
                    return {"ok": False, "error": "No working netlist loaded."}
                res = resolve_and_complete_models(
                    self.current_netlist,
                    allow_generic_fallback=bool(arguments.get("allow_generic_fallback", False)),
                    custom_lib_text=str(arguments.get("custom_lib_text") or ""),
                    ignored_designators=arguments.get("ignored_designators"),
                )
                if res.get("completed_netlist"):
                    self.current_netlist = res["completed_netlist"]
                return {
                    "ok": res["ok"],
                    "models_present": res["models_present"],
                    "models_injected": res["models_injected"],
                    "models_unresolved": res["models_unresolved"],
                    "notes": res["notes"],
                }

            if tool_name == "analyze_boundaries_and_rca":
                if not self.current_netlist.strip():
                    return {"ok": False, "error": "No working netlist loaded."}
                spec_bounds = arguments.get("spec_bounds") or {}
                output_node = arguments.get("output_node") or self.last_output_node or "out"
                input_node = arguments.get("input_node") or self.last_input_node
                bounds = search_failure_boundaries(
                    netlist=self.current_netlist,
                    spec_bounds=spec_bounds,
                    output_node=output_node,
                    input_node=input_node,
                    r_tol_pct=float(arguments.get("r_tol_pct", 5.0)),
                    c_tol_pct=float(arguments.get("c_tol_pct", 10.0)),
                    l_tol_pct=float(arguments.get("l_tol_pct", 10.0)),
                    dll_override=self.dll_override,
                    bin_override=self.bin_override,
                )
                if not bounds.get("ok"):
                    return bounds
                rca = localize_root_cause(
                    netlist=self.current_netlist,
                    boundary_result=bounds,
                    spec_bounds=spec_bounds,
                )
                self.last_rca_result = rca
                return {
                    "ok": True,
                    "nominal": bounds["nominal"],
                    "temperature": {k: v for k, v in bounds["temperature"].items() if k != "points"},
                    "load": {k: v for k, v in bounds["load"].items() if k != "points"},
                    "tolerance": {
                        k: v for k, v in bounds["tolerance"].items() if k not in ("oat_results", "corner_points")
                    },
                    "rca_summary": rca["summary_zh"],
                    "root_cause_components": rca["root_cause_components"][:5],
                    "critical_nodes": rca["critical_nodes"][:4],
                    "temperature_attribution": rca.get("temperature_attribution", []),
                    "load_attribution": rca.get("load_attribution", {}),
                }

            if tool_name == "run_soa_check":
                if not self.current_netlist.strip():
                    return {"ok": False, "error": "No working netlist loaded."}
                res = run_soa_derating_check(
                    self.current_netlist,
                    max_v_ratio=float(arguments.get("max_v_ratio", 0.70)),
                    max_p_ratio=float(arguments.get("max_p_ratio", 0.50)),
                    dll_override=self.dll_override,
                    bin_override=self.bin_override,
                )
                if res.get("ok"):
                    self.last_soa_result = res
                return res

            if tool_name == "match_lcsc_basic":
                return match_lcsc_basic_part(
                    kind=str(arguments.get("kind") or "R"),
                    value_str=str(arguments.get("value_str") or ""),
                    min_voltage_v=float(arguments.get("min_voltage_v", 0.0)),
                    min_power_w=float(arguments.get("min_power_w", 0.0)),
                    prefer_c0g=bool(arguments.get("prefer_c0g", False)),
                )

            if tool_name == "slice_subcircuit":
                topo = arguments.get("topology")
                if not isinstance(topo, dict):
                    return {"ok": False, "error": "topology must be a JSON object."}
                return slice_subcircuit_topology(
                    topology=topo,
                    selected_primitive_ids=arguments.get("selected_primitive_ids"),
                    target_net=arguments.get("target_net"),
                    max_hops=int(arguments.get("max_hops", 2)),
                )

            if tool_name == "synthesize_datasheet_model":
                res = synthesize_datasheet_model(
                    part_name=str(arguments.get("model_name") or arguments.get("part_name") or "CUSTOM_IC"),
                    category=str(arguments.get("category") or "opamp"),
                    specs=arguments.get("specs") or {},
                    dll_override=self.dll_override,
                    bin_override=self.bin_override,
                )
                if res.get("ok") and bool(arguments.get("inject_into_netlist", True)) and self.current_netlist.strip():
                    lines = self.current_netlist.splitlines()
                    while lines and lines[-1].strip().lower() == ".end":
                        lines.pop()
                    lines.extend(["", f"* Synthesized datasheet model: {res['model_name']}", res["spice_model"], ".end"])
                    self.current_netlist = "\n".join(lines) + "\n"
                return res

            if tool_name == "compare_pcb_parasitics":
                if not self.current_netlist.strip():
                    return {"ok": False, "error": "No working netlist loaded."}
                trace_specs = arguments.get("trace_specs") or []
                output_node = arguments.get("output_node") or self.last_output_node or "out"
                input_node = arguments.get("input_node") or self.last_input_node
                res = compare_pre_post_layout(
                    netlist=self.current_netlist,
                    trace_specs=trace_specs,
                    output_node=output_node,
                    input_node=input_node,
                    dll_override=self.dll_override,
                    bin_override=self.bin_override,
                )
                return {k: v for k, v in res.items() if k not in ("pre_chart", "post_chart", "post_netlist")}

            return {"ok": False, "error": f"Unknown tool: {tool_name}"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "total_simulations": len(self.iterations),
            "initial_netlist": self.initial_netlist,
            "final_netlist": self.current_netlist,
            "iterations": [
                {
                    "iteration": r.iteration,
                    "note": r.note,
                    "changes": r.changes,
                    "metrics": r.metrics,
                    "plot_file": r.plot_file,
                    "chart_series": r.chart_series,
                }
                for r in self.iterations
            ],
        }


def format_tool_result_json(result: dict[str, Any]) -> str:
    return json.dumps(result, ensure_ascii=False)
