---
name: spicepilot
description: Use SpicePilot MCP tools or CLI to validate/sanitize SPICE netlists, run real ngspice AC/Transient/OP simulations, Monte Carlo yield analysis, parameter sweeps, SciPy numerical optimization, E12/E24/E96 snapping, and BOM ECO diff export.
---

# SpicePilot Circuit Simulation & Tuning Skill

Use this skill whenever the user wants to simulate, verify, troubleshoot, analyze yield/sensitivity, import EDA netlists, or automatically optimize an analog or power SPICE circuit.

## Core Workflow (Strict Physical Closed Loop)

1. **Sanitize & Validate First**: For raw LCEDA Pro / KiCad / LTspice exports, clean with `spice_sanitize_eda_netlist` (MCP) or `spicepilot import-eda`. Then run `spice_validate_netlist` (MCP) or `spicepilot sim` to inspect components, `.param` values, ground reference, and floating nodes.
2. **Baseline Simulation**: Always run `spice_simulate` on the unmodified netlist first to obtain ground-truth baseline metrics (`f_3db_hz`, `dc_gain_db`, `peaking_db`, `ripple_mv`, `overshoot_pct`, `settling_time_us`).
3. **Sensitivity & Optimization**:
   - Use `spice_parameter_sweep` to explore 1D parameter sensitivity before tuning.
   - Calculate analytical R/C/L values with `spice_match_e_series` (`E12`/`E24`/`E96`), or run numerical Nelder-Mead + ngspice optimization directly via `spice_optimize`.
4. **Update, Re-Simulate & Verify Yield**: Apply surgical edits via `spice_update_components` and verify with `spice_simulate`. Run `spice_monte_carlo` with passive tolerances (`r_tol_pct`, `c_tol_pct`, `l_tol_pct`) and `spec_bounds_json` to confirm production yield and $C_{pk}$.
5. **Visual Verification & BOM ECO Report**: Save Bode / transient comparison plots via `save_plot_path` and generate a procurement-ready BOM ECO diff table via `spice_bom_diff`.

## MCP Tools Reference

- `spice_engine_status`: Detect available ngspice backend (LCEDA Pro `ngspice.dll` or CLI).
- `spice_sanitize_eda_netlist`: Clean LCEDA Pro / KiCad / LTspice netlists (`GND` -> `0`, `µ`/`Ω`, strip `.backanno`, optional `.ac` injection).
- `spice_validate_netlist`: Static syntax, ground, floating node, and component/param check.
- `spice_simulate`: Run real ngspice AC/Transient/DC/OP simulation and extract quantitative metrics.
- `spice_update_components`: Surgically update R/C/L or `.param` values with optional E12/E24/E96 snapping.
- `spice_match_e_series`: Find nearest standard E12/E24/E96 value and relative error.
- `spice_monte_carlo`: Run Monte Carlo tolerance & production yield analysis (yield %, stats, $C_{pk}$).
- `spice_parameter_sweep`: Run 1D parameter sweep (`values_csv` or `start`/`stop`/`steps`) with normalized sensitivities.
- `spice_optimize`: Run SciPy Nelder-Mead + ngspice multi-objective optimization with E-series snapping.
- `spice_bom_diff`: Generate structured JSON/Markdown/CSV BOM ECO diff between initial and final netlists.
- `spice_list_examples` / `spice_load_example`: Inspect and load built-in example circuits.

## CLI Shortcuts

- Environment check: `spicepilot doctor`
- Single simulation + plot: `spicepilot sim examples/rc_lowpass.cir --node out --plot out.png`
- Monte Carlo yield & Cpk analysis:
  - `spicepilot mc rc_lowpass --node out --trials 20 --r-tol 1 --c-tol 10 --spec "f_3db_hz:900:1100"`
- 1D Parameter sweep & normalized sensitivity:
  - `spicepilot sweep rc_lowpass --target R1 --values "1k,2.2k,4.7k,10k" --node out`
  - `spicepilot sweep rc_lowpass --target R1 --start 1k --stop 100k --steps 6 --node out`
- SciPy + ngspice numerical optimization:
  - `spicepilot optimize rc_lowpass --param "R1:500:20k" --target "f_3db_hz=1000" --e-series E24 --max-evals 30 --out final.cir`
  - `spicepilot optimize rlc_lowpass --param "R1:10:500" --target "f_3db_hz=1000" --max "peaking_db=0.3" --out rlc_opt.cir`
- EDA netlist sanitizer (LCEDA Pro / KiCad / LTspice):
  - `spicepilot import-eda raw_export.cir --out cleaned.cir --inject-ac`
- BOM Engineering Change Order (ECO) diff:
  - `spicepilot bom examples/rc_lowpass.cir final.cir --series E24 --csv bom_eco.csv`
- Closed-loop AI tuning (DeepSeek / GPT / Gemini):
  - `spicepilot agent examples/rc_lowpass.cir --goal "将-3dB截止频率调至1kHz（误差<3%），使用E24标准件" --provider deepseek`
  - `spicepilot agent examples/opamp_noninv.cir --goal "调至20dB增益并验证带宽" --provider openai`
  - `spicepilot agent examples/buck_converter.cir --goal "将输出纹波降至30mV以下" --provider gemini`
- Multi-model benchmark: `spicepilot benchmark --providers deepseek,openai,gemini`
- Start MCP Server (stdio): `spicepilot mcp`
- Start Web Workbench: `spicepilot web`
