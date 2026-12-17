---
name: spicepilot
description: Use SpicePilot LCEDA Pro extension, 16-tool MCP server, or CLI to parse EasyEDA Pro schematic topologies, auto-complete SPICE models, run resident ngspice simulations, search temperature/load/tolerance failure boundaries, localize root-cause components & nodes, and perform closed-loop E24/E96 parameter optimization.
---

# SpicePilot Circuit Simulation, Boundary RCA & Closed-Loop Tuning Skill

Use this skill whenever the user wants to simulate, diagnose failure boundaries, troubleshoot root-cause components/nodes, or automatically tune an analog/power circuit from **嘉立创 EDA 专业版 (LCEDA Pro)** or SPICE netlists.

## Core Workflow (Strict Physical Closed Loop)

1. **Parse Topology & Complete Models**:
   - From LCEDA Pro topology JSON: `spice_parse_lceda_topology` (automatically normalizes `1MΩ→1meg`, `4K7`, `100nF 50V`, maps BJT/MOSFET/Diode pins, injects DC rail supplies, and checks models).
   - From raw SPICE netlist: `spice_sanitize_eda_netlist` + `spice_complete_models` (unrecognized ICs are explicitly reported in `models_unresolved` with ignore / custom `.lib` / generic macro choices — never silently guessed).
2. **Baseline Simulation**: Always run `spice_simulate` on the unmodified netlist first to obtain ground-truth baseline metrics (`f_3db_hz`, `dc_gain_db`, `peaking_db`, `v_steady_mean_v` via trapezoidal integration, `ripple_mv`, `overshoot_pct`, post-startup `undershoot_pct`).
3. **Extreme Boundary Search & 3-Axis Root-Cause Localization**:
   - Run `spice_boundary_rca` to search **extreme temperature (-40~125°C)**, **load (Rload)**, and **dual-sided worst-case tolerance + active device drift** boundaries, returning separated temperature/load/tolerance attributions and LCEDA `highlight_targets` (`primitive_ids` + `nets`).
4. **Closed-Loop Parameter Fix (E24/E96 Discrete Neighborhood Search)**:
   - Use `spice_optimize` (SciPy Nelder-Mead + discrete E12/E24/E96 neighborhood combinatorial search) or `spice_update_components` + `spice_match_e_series` + `spice_simulate`.
5. **Production Yield, BOM ECO & Reproducible Project Package**:
   - Verify yield/Cpk via `spice_monte_carlo` and sensitivity via `spice_parameter_sweep`.
   - Generate physical-only BOM diff via `spice_bom_diff` (filters out virtual SPICE sources).
   - Package full reproducible deliverables (`initial.cir`, `final.cir`, `models.lib`, `waveform_comparison.png`, `boundary_rca_chart.png`, `bom_eco.csv`, `report.md`, `reproduce.py`) via `spice_export_reproducible`.

## MCP Tools Reference (16 Tools)

- `spice_engine_status` — Detect resident `ngspice.dll` (LCEDA Pro) or `ngspice` CLI
- `spice_validate_netlist` — Static syntax, ground, floating node & component check
- `spice_sanitize_eda_netlist` — Clean LCEDA Pro / KiCad / LTspice netlists
- `spice_parse_lceda_topology` — Parse LCEDA Pro schematic JSON into SPICE netlist
- `spice_complete_models` — Auto-complete & validate missing SPICE `.model`/`.subckt` definitions
- `spice_simulate` — Execute AC / Transient / OP physical simulation & extract metrics
- `spice_update_components` — Update R/C/L or `.param` values with optional E-series snap
- `spice_match_e_series` — Snap calculated values to nearest E12 / E24 / E96 part
- `spice_monte_carlo` — Parallel Monte Carlo tolerance yield & Cpk analysis
- `spice_parameter_sweep` — 1D parameter sweep & normalized sensitivity
- `spice_optimize` — SciPy + discrete E24/E96 neighborhood numerical optimization
- `spice_boundary_rca` — Extreme temperature/load/tolerance boundary search + 3-axis RCA
- `spice_bom_diff` — Physical PCB BOM ECO diff (Markdown + CSV, filters virtual sources)
- `spice_export_reproducible` — Export full reproducible simulation project folder & `.zip`
- `spice_list_examples` / `spice_load_example` — Built-in analog/power circuit benchmarks

## CLI Shortcuts

- Environment check: `spicepilot doctor`
- Start LCEDA Pro local bridge (with random anti-CSRF token): `spicepilot bridge --port 18765`
- Run full LCEDA schematic closed-loop case: `spicepilot lceda case2_lm358_amp_sch`
- AI closed-loop agent (DeepSeek / GPT / Gemini): `spicepilot agent rc_lowpass --goal "..." --provider deepseek`
- Multi-model benchmark: `spicepilot benchmark --providers deepseek,openai,gemini`
- Start MCP Server (stdio): `spicepilot mcp`
