"""Real ngspice backend integration tests across all 5 benchmark circuits and plotting."""

from __future__ import annotations

from pathlib import Path

import pytest

from spicepilot.spice.backend import detect_ngspice_engine, run_spice_simulation
from spicepilot.spice.metrics import extract_metrics
from spicepilot.spice.parser import update_netlist_values
from spicepilot.spice.plotter import extract_chart_series, plot_simulation
from spicepilot.tools.registry import load_example_circuit

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def test_detect_ngspice_engine_finds_backend() -> None:
    info = detect_ngspice_engine()
    assert info.backend in ("ngspice_dll", "ngspice_cli"), (
        f"Expected ngspice_dll or ngspice_cli, got {info}"
    )
    assert info.path
    assert Path(info.path).is_file()


def test_example_rc_lowpass_baseline() -> None:
    netlist = load_example_circuit("rc_lowpass")
    sim = run_spice_simulation(netlist)
    assert sim.ok, f"rc_lowpass simulation failed: {sim.errors}"
    assert sim.backend in ("ngspice_dll", "ngspice_cli")

    metrics = extract_metrics(sim, output_node="out", check_freq_hz=1000.0)
    assert metrics["ok"] is True
    primary = metrics["primary"]
    assert primary["analysis"] == "ac"
    # Baseline: R1=10k, C1=100n, Rload=1meg -> Req=9.901k -> fc ≈ 160.7 Hz, DC gain ≈ -0.087 dB
    assert -0.5 <= primary["dc_gain_db"] <= 0.1
    assert 155.0 <= primary["f_3db_hz"] <= 165.0
    assert -47.0 <= primary["phase_at_f3db_deg"] <= -43.0
    assert -21.0 <= primary["rolloff_db_per_dec"] <= -19.0
    assert -18.0 <= primary["gain_at_check_freq_db"] <= -14.0


def test_example_opamp_noninv_baseline() -> None:
    netlist = load_example_circuit("opamp_noninv")
    sim = run_spice_simulation(netlist)
    assert sim.ok, f"opamp_noninv simulation failed: {sim.errors}"

    metrics = extract_metrics(sim, output_node="out", input_node="in")
    assert metrics["ok"] is True
    primary = metrics["primary"]
    assert primary["analysis"] == "ac"
    # Baseline: Gain = 1 + Rf/Rg = 1 + 10k/10k = 2x (6.02 dB), GBW = 10 MHz -> f_3db ≈ 5 MHz
    assert 1.95 <= primary["dc_gain_linear"] <= 2.05
    assert 5.9 <= primary["dc_gain_db"] <= 6.15
    assert 4.5e6 <= primary["f_3db_hz"] <= 5.5e6


def test_example_sallen_key_lpf_baseline() -> None:
    netlist = load_example_circuit("sallen_key_lpf")
    sim = run_spice_simulation(netlist)
    assert sim.ok, f"sallen_key_lpf simulation failed: {sim.errors}"

    metrics = extract_metrics(sim, output_node="out")
    assert metrics["ok"] is True
    primary = metrics["primary"]
    assert primary["analysis"] == "ac"
    # Baseline: Unity-gain DC, underdamped Q ≈ 1.08 -> peaking ~ 1.7 dB, f_3db ~ 2.05 kHz
    assert -0.2 <= primary["dc_gain_db"] <= 0.2
    assert 1.0 <= primary["peaking_db"] <= 2.5
    assert 1800.0 <= primary["f_3db_hz"] <= 2300.0


def test_example_buck_converter_baseline() -> None:
    netlist = load_example_circuit("buck_converter")
    sim = run_spice_simulation(netlist)
    assert sim.ok, f"buck_converter simulation failed: {sim.errors}"

    metrics = extract_metrics(sim, output_node="out")
    assert metrics["ok"] is True
    primary = metrics["primary"]
    assert primary["analysis"] == "tran"
    # Baseline: 12V -> 5V (D=41.67%), small L1=22u/C1=22u -> steady ~4.98V, ripple ~105mV, high overshoot
    assert 4.8 <= primary["v_steady_mean_v"] <= 5.15
    assert 70.0 <= primary["ripple_mv"] <= 200.0
    assert primary["overshoot_pct"] > 20.0


def test_example_ldo_regulator_baseline() -> None:
    netlist = load_example_circuit("ldo_regulator")
    sim = run_spice_simulation(netlist)
    assert sim.ok, f"ldo_regulator simulation failed: {sim.errors}"

    metrics = extract_metrics(sim, output_node="out")
    assert metrics["ok"] is True
    primary = metrics["primary"]
    assert primary["analysis"] == "tran"
    # Baseline: Vref=1.2V, Rtop=17.5k, Rbot=10k -> 3.3V nominal; 50mA->500mA load step causes large droop/overshoot
    assert 3.15 <= primary["v_steady_mean_v"] <= 3.45
    assert primary["v_valley_v"] < 2.8
    assert primary["v_peak_v"] > 3.6


def test_plot_simulation_ac_and_transient_with_overlay(tmp_path: Path) -> None:
    # 1. AC Bode plot (single + baseline-vs-tuned overlay)
    rc_base_net = load_example_circuit("rc_lowpass")
    rc_tuned_net, _ = update_netlist_values(rc_base_net, {"R1": "1.6k"})
    sim_ac_base = run_spice_simulation(rc_base_net)
    sim_ac_tuned = run_spice_simulation(rc_tuned_net)
    assert sim_ac_base.ok and sim_ac_tuned.ok

    ac_single_path = tmp_path / "rc_bode.png"
    ac_overlay_path = tmp_path / "rc_bode_overlay.png"
    saved_ac_single = plot_simulation(
        sim_ac_base, save_path=ac_single_path, output_node="out", title="RC Baseline"
    )
    saved_ac_overlay = plot_simulation(
        sim_ac_tuned,
        save_path=ac_overlay_path,
        output_node="out",
        title="RC Tuned vs Baseline",
        baseline_sim=sim_ac_base,
    )

    for path in (saved_ac_single, saved_ac_overlay):
        assert path is not None and path.is_file()
        raw = path.read_bytes()
        assert raw.startswith(PNG_MAGIC)
        assert len(raw) > 2000

    # Verify JSON chart series extraction for AC
    ac_series = extract_chart_series(sim_ac_tuned, output_node="out")
    assert ac_series["kind"] == "ac"
    assert len(ac_series["frequency_hz"]) > 10
    assert len(ac_series["magnitude_db"]) == len(ac_series["frequency_hz"])

    # 2. Transient waveform plot (single + baseline-vs-tuned overlay)
    buck_base_net = load_example_circuit("buck_converter")
    buck_tuned_net, _ = update_netlist_values(buck_base_net, {"L1": "68u", "C1": "100u"})
    sim_tran_base = run_spice_simulation(buck_base_net)
    sim_tran_tuned = run_spice_simulation(buck_tuned_net)
    assert sim_tran_base.ok and sim_tran_tuned.ok

    tran_single_path = tmp_path / "buck_tran.png"
    tran_overlay_path = tmp_path / "buck_tran_overlay.png"
    saved_tran_single = plot_simulation(
        sim_tran_base, save_path=tran_single_path, output_node="out", title="Buck Baseline"
    )
    saved_tran_overlay = plot_simulation(
        sim_tran_tuned,
        save_path=tran_overlay_path,
        output_node="out",
        title="Buck Tuned vs Baseline",
        baseline_sim=sim_tran_base,
    )

    for path in (saved_tran_single, saved_tran_overlay):
        assert path is not None and path.is_file()
        raw = path.read_bytes()
        assert raw.startswith(PNG_MAGIC)
        assert len(raw) > 2000

    # Verify JSON chart series extraction for Transient
    tran_series = extract_chart_series(sim_tran_tuned, output_node="out")
    assert tran_series["kind"] == "tran"
    assert len(tran_series["time_s"]) > 10
    assert len(tran_series["voltage_v"]) == len(tran_series["time_s"])


def test_invalid_netlist_fails_gracefully() -> None:
    broken_netlist = """* Intentionally Broken Netlist
R1 n1 n2 ???bad_value
Xmissing n1 0 NON_EXISTENT_SUBCKT
.ac dec 10 1 1k
.end
"""
    sim = run_spice_simulation(broken_netlist)
    assert sim.ok is False
    assert isinstance(sim.errors, list)
    assert len(sim.errors) > 0

    metrics = extract_metrics(sim, output_node="out")
    assert metrics["ok"] is False
    assert len(metrics["errors"]) > 0
