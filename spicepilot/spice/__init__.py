"""SPICE simulation engine, netlist parser, metric extractor, advanced analyses, LCEDA topology, model completion, boundary RCA, and plotter."""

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
    load_lceda_file,
    topology_to_spice,
)
from spicepilot.spice.metrics import extract_metrics
from spicepilot.spice.model_library import (
    list_builtin_models,
    match_model_name,
    resolve_and_complete_models,
)
from spicepilot.spice.parser import (
    format_eng_value,
    nearest_e_series,
    parse_eng_value,
    parse_netlist,
    update_netlist_values,
    validate_netlist,
)
from spicepilot.spice.plotter import extract_chart_series, plot_simulation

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
    "load_lceda_file",
    "topology_to_spice",
    "inject_realistic_tempcos",
    "search_failure_boundaries",
    "localize_root_cause",
    "export_reproducible_project",
]
