"""SPICE simulation engine, parser, metrics, analyses, LCEDA topology, LCSC basic lib, SOA stress, PCB parasitics, boundary RCA, and plotter."""

from spicepilot.spice.analysis import (
    optimize_circuit_parameters,
    run_monte_carlo,
    run_parameter_sweep,
    run_temp_sweep,
)
from spicepilot.spice.backend import (
    SimulationResult,
    detect_ngspice_engine,
    run_spice_simulation,
)
from spicepilot.spice.boundary_rca import (
    export_reproducible_project,
    inject_realistic_tempcos,
    localize_root_cause,
    search_failure_boundaries,
)
from spicepilot.spice.eda_bridge import (
    generate_bom_diff,
    sanitize_eda_netlist,
)
from spicepilot.spice.lceda_topology import (
    clean_eda_value,
    infer_goal_plan,
    load_lceda_file,
    resolve_effective_spec,
    slice_subcircuit_topology,
    topology_to_spice,
)
from spicepilot.spice.lcsc_basic_lib import (
    estimate_mlcc_dc_bias_factor,
    match_lcsc_basic_part,
)
from spicepilot.spice.metrics import extract_metrics
from spicepilot.spice.model_library import (
    list_builtin_models,
    match_model_name,
    resolve_and_complete_models,
    synthesize_datasheet_model,
)
from spicepilot.spice.parser import (
    format_eng_value,
    nearest_e_series,
    parse_eng_value,
    parse_netlist,
    update_netlist_values,
    validate_netlist,
)
from spicepilot.spice.pcb_parasitics import (
    compare_pre_post_layout,
    estimate_trace_parasitics,
    inject_pcb_parasitics,
)
from spicepilot.spice.plotter import extract_chart_series, plot_simulation
from spicepilot.spice.soa_stress import run_soa_derating_check

__all__ = [
    "SimulationResult",
    "detect_ngspice_engine",
    "run_spice_simulation",
    "extract_metrics",
    "extract_chart_series",
    "format_eng_value",
    "nearest_e_series",
    "parse_eng_value",
    "parse_netlist",
    "update_netlist_values",
    "validate_netlist",
    "plot_simulation",
    "run_monte_carlo",
    "run_parameter_sweep",
    "run_temp_sweep",
    "optimize_circuit_parameters",
    "sanitize_eda_netlist",
    "generate_bom_diff",
    "list_builtin_models",
    "match_model_name",
    "resolve_and_complete_models",
    "synthesize_datasheet_model",
    "clean_eda_value",
    "infer_goal_plan",
    "load_lceda_file",
    "resolve_effective_spec",
    "slice_subcircuit_topology",
    "topology_to_spice",
    "estimate_mlcc_dc_bias_factor",
    "match_lcsc_basic_part",
    "run_soa_derating_check",
    "estimate_trace_parasitics",
    "inject_pcb_parasitics",
    "compare_pre_post_layout",
    "inject_realistic_tempcos",
    "search_failure_boundaries",
    "localize_root_cause",
    "export_reproducible_project",
]
