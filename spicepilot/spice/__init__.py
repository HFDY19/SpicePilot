"""SPICE simulation engine, netlist parser, metric extractor, advanced analyses, EDA bridge, and plotter."""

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
from spicepilot.spice.eda_bridge import (
    generate_bom_diff,
    sanitize_eda_netlist,
)
from spicepilot.spice.metrics import extract_metrics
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
]
