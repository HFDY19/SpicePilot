---
name: spicepilot
description: Use SpicePilot LCEDA Pro extension, 21-tool MCP server, or CLI to parse EasyEDA Pro schematic topologies (.json/.esch/.epro), slice local subcircuits, auto-complete or datasheet-synthesize SPICE models, run resident ngspice simulations, check hardware SOA derating & PCB parasitics, search temperature/load/tolerance failure boundaries, localize root-cause components & nodes, and perform closed-loop E24/E96 + LCSC SMT Basic Library optimization.
---

# SpicePilot Circuit Simulation, Boundary RCA & Closed-Loop Tuning Skill

Use this skill whenever the user wants to simulate, diagnose failure boundaries, troubleshoot root-cause components/nodes, or automatically tune an analog/power circuit from **嘉立创 EDA 专业版 (LCEDA Pro)** or SPICE netlists.

## Core Workflow (Strict Physical Closed Loop)

1. **Parse Topology, Slice Subcircuit & Complete Models**:
   - From large multi-IC LCEDA Pro schematics: optionally call `spice_slice_topology` (box selection or signal-net BFS stopping at MCU/digital ICs).
   - Convert to SPICE: `spice_parse_lceda_topology` (handles `±12V` rails, `10F` vs `10f`, `1MΩ→1meg`, `4K7`, `100nF 50V`, BJT/MOSFET/Diode pin mapping, and 5-pin rail-aware single/dual-supply op-amps like `LM358_5P`).
   - Missing/custom ICs: `spice_complete_models` or `spice_synthesize_model` (generates and ngspice-verifies parameterized macro-models from datasheet electrical specs).
2. **Baseline Simulation**: Always run `spice_simulate` on the unmodified netlist first to obtain ground-truth baseline metrics (`f_3db_hz`, filter classification lowpass/highpass/bandpass/notch, `dc_gain_db`, `peaking_db`, `v_steady_mean_v`, `ripple_mv`, `overshoot_pct`, post-startup `undershoot_pct`, FFT `thd_pct`).
3. **Extreme Boundary Search & 3-Axis Per-Instance Root-Cause Localization**:
   - Run `spice_boundary_rca` to search **extreme temperature (-40~125°C, multi-transition)**, **load (Rload)**, **supply line (±10%)**, and **multi-metric worst-case tolerance + per-instance active drift** boundaries, returning separated attributions and LCEDA `highlight_targets`.
4. **Closed-Loop Parameter Fix (E24/E96 + LCSC SMT Basic Library)**:
   - Use `spice_optimize` (SciPy Nelder-Mead + discrete E12/E24/E96 + LCSC Basic Library neighborhood search) or `spice_update_components` + `spice_lcsc_match` + `spice_simulate`.
5. **Hardware SOA Derating, PCB Parasitics & Reproducible Project Package**:
   - Verify component voltage/power/inductor-`Isat`/diode-LDO thermal derating & MLCC DC bias via `spice_soa_check`.
   - Evaluate Pre-Layout vs Post-Layout PCB trace ringing/drop via `spice_pcb_parasitics`.
   - Generate physical-only BOM ECO with LCSC Basic Library IDs (auto-upgrading Temp-RCA culprit caps to C0G & SOA-stressed parts) via `spice_bom_diff`.
   - Package full reproducible deliverables via `spice_export_reproducible`.

## MCP Tools Reference (21 Tools)

- `spice_engine_status` — Detect resident `ngspice.dll` (LCEDA Pro) or `ngspice` CLI
- `spice_validate_netlist` — Static syntax, ground, floating node & component check
- `spice_sanitize_eda_netlist` — Clean LCEDA Pro / KiCad / LTspice netlists
- `spice_parse_lceda_topology` — Parse LCEDA Pro schematic JSON into SPICE netlist
- `spice_slice_topology` — Extract local analog/power subcircuit via box selection or BFS net hops
- `spice_complete_models` — Auto-complete & validate missing SPICE `.model`/`.subckt` definitions
- `spice_synthesize_model` — Synthesize & ngspice-verify parameterized macro-model from datasheet specs
- `spice_simulate` — Execute AC / Transient / DC / Noise / OP physical simulation & extract metrics
- `spice_update_components` — Update R/C/L or `.param` values with optional E-series snap
- `spice_match_e_series` — Snap calculated values to nearest E12 / E24 / E96 part
- `spice_lcsc_match` — Match 嘉立创 SMT 基础库 (zero extended fee) part with V/W/C0G constraints
- `spice_monte_carlo` — Parallel Monte Carlo tolerance yield & Cpk analysis
- `spice_parameter_sweep` — 1D parameter sweep & normalized sensitivity
- `spice_optimize` — SciPy + discrete E24/E96 + LCSC Basic neighborhood numerical optimization
- `spice_boundary_rca` — Extreme temperature/load/supply/tolerance boundary search + 3-axis RCA
- `spice_soa_check` — Hardware SOA electrical/thermal derating & MLCC DC-bias stress check
- `spice_pcb_parasitics` — Pre-Layout vs Post-Layout PCB microstrip trace parasitic comparison
- `spice_bom_diff` — Physical PCB BOM ECO diff with LCSC Basic IDs (Markdown + CSV)
- `spice_export_reproducible` — Export full reproducible simulation project folder & `.zip`
- `spice_list_examples` / `spice_load_example` — Built-in analog/power circuit benchmarks

## CLI Shortcuts

- Environment check: `spicepilot doctor`
- Start LCEDA Pro local bridge (with random anti-CSRF token): `spicepilot bridge --port 18765`
- Run full LCEDA schematic closed-loop case: `spicepilot lceda case2_lm358_amp_sch`
- Hardware SOA derating check: `spicepilot soa examples/buck_converter.cir`
- AI closed-loop agent (DeepSeek / GPT / Gemini): `spicepilot agent rc_lowpass --goal "..." --provider deepseek`
- Multi-model benchmark: `spicepilot benchmark --providers deepseek,openai,gemini`
- Start MCP Server (stdio): `spicepilot mcp`
