"""Real ngspice physical integration tests for advanced engineering analyses & EDA bridge."""

from __future__ import annotations

import csv
import io

from spicepilot.spice.analysis import (
    optimize_circuit_parameters,
    run_monte_carlo,
    run_parameter_sweep,
    run_temp_sweep,
)
from spicepilot.spice.backend import run_spice_simulation
from spicepilot.spice.eda_bridge import generate_bom_diff, sanitize_eda_netlist
from spicepilot.spice.metrics import extract_metrics
from spicepilot.spice.parser import update_netlist_values
from spicepilot.tools.registry import load_example_circuit


def test_monte_carlo_rc_lowpass_yield_and_envelope() -> None:
    base_net = load_example_circuit("rc_lowpass")
    # Tune R1 to 1.6k (E24) with C1=100n -> nominal f_3db ≈ 996 Hz
    tuned_net, _ = update_netlist_values(base_net, {"R1": "1.6k"})

    res = run_monte_carlo(
        tuned_net,
        output_node="out",
        trials=10,
        r_tol_pct=1.0,
        c_tol_pct=5.0,
        spec_bounds={"f_3db_hz": {"min": 900.0, "max": 1100.0}},
        seed=42,
    )

    assert res["ok"] is True, f"Monte Carlo failed: {res}"
    assert res["converged"] == 10
    assert res["yield_pct"] >= 80.0
    assert "f_3db_hz" in res["stats"]
    assert res["stats"]["f_3db_hz"]["cpk"] is not None

    envelope = res["envelope"]
    assert envelope["kind"] == "ac"
    assert len(envelope["min_y"]) > 10
    assert len(envelope["min_y"]) == len(envelope["max_y"])


def test_parameter_sweep_rc_sensitivity() -> None:
    rc_net = load_example_circuit("rc_lowpass")
    res = run_parameter_sweep(
        rc_net,
        target="R1",
        values=["1k", "2.2k", "4.7k", "10k"],
        output_node="out",
    )

    assert res["ok"] is True
    assert res["count"] == 4
    points = res["points"]
    assert all(pt["ok"] for pt in points)

    cutoffs = [pt["primary"]["f_3db_hz"] for pt in points]
    assert all(c is not None for c in cutoffs)
    # Cutoff frequency f_3db = 1 / (2*pi*R1*C1) must strictly decrease as R1 increases
    assert cutoffs[0] > cutoffs[1] > cutoffs[2] > cutoffs[3]

    sens = res["normalized_sensitivity"].get("f_3db_hz")
    assert sens is not None
    # Theoretical normalized sensitivity of f_3db w.r.t. R1 is -1.0
    assert -1.15 <= sens <= -0.85


def test_temp_sweep_corners() -> None:
    rc_net = load_example_circuit("rc_lowpass")
    temps = [-40.0, 25.0, 85.0]
    res = run_temp_sweep(rc_net, temps_c=temps, output_node="out")

    assert res["ok"] is True
    corners = res["corners"]
    assert len(corners) == 3
    assert [c["temp_c"] for c in corners] == temps
    for corner in corners:
        assert corner["ok"] is True
        assert corner["primary"].get("f_3db_hz") is not None


def test_scipy_optimize_rc_lowpass_e24() -> None:
    rc_net = load_example_circuit("rc_lowpass")
    res = optimize_circuit_parameters(
        rc_net,
        tunable_params=[{"name": "R1", "min": "500", "max": "100k"}],
        objectives={"f_3db_hz": {"target": 1000.0, "weight": 2.0}},
        output_node="out",
        snap_e_series="E24",
        max_evals=35,
    )

    assert res["ok"] is True, f"Optimization failed: {res}"
    final_f3db = res["final_metrics"]["f_3db_hz"]
    assert final_f3db is not None
    assert 950.0 <= final_f3db <= 1050.0
    assert res["final_loss"] < res["baseline_loss"]


def test_scipy_optimize_opamp_gain_20db() -> None:
    opamp_net = load_example_circuit("opamp_noninv")
    res = optimize_circuit_parameters(
        opamp_net,
        tunable_params=[{"name": "Rf", "min": "10k", "max": "200k"}],
        objectives={"dc_gain_db": {"target": 20.0, "weight": 2.0}},
        output_node="out",
        input_node="in",
        snap_e_series="E24",
        max_evals=35,
    )

    assert res["ok"] is True, f"Op-amp optimization failed: {res}"
    final_gain_db = res["final_metrics"]["dc_gain_db"]
    assert final_gain_db is not None
    assert 19.2 <= final_gain_db <= 20.8
    assert res["final_loss"] < res["baseline_loss"]


def test_eda_netlist_sanitizer() -> None:
    messy_netlist = (
        "Vin in GND AC 1\n"
        "R1 in out 10kΩ\n"
        "C1 out AGND 10µ\n"
        ".backanno\n"
    )

    sanitized = sanitize_eda_netlist(
        messy_netlist,
        default_analysis=".ac dec 50 0.1 100k",
        inject_ac_if_missing=True,
    )
    assert sanitized["ok"] is True
    cleaned = sanitized["cleaned_netlist"]

    assert cleaned.startswith("*")
    assert "GND" not in cleaned
    assert "AGND" not in cleaned
    assert "10u" in cleaned
    assert "10k" in cleaned
    assert "Ω" not in cleaned
    assert "µ" not in cleaned
    assert "* [SpicePilot stripped] .backanno" in cleaned
    assert ".ac dec 50 0.1 100k" in cleaned
    assert cleaned.strip().lower().endswith(".end")
    assert len(sanitized["notes"]) >= 4

    sim = run_spice_simulation(cleaned)
    assert sim.ok is True, f"Sanitized netlist failed simulation: {sim.errors}"
    metrics = extract_metrics(sim, output_node="out")
    assert metrics["ok"] is True
    # R1=10k, C1=10u -> f_3db ≈ 1.59 Hz
    assert 1.3 <= metrics["primary"]["f_3db_hz"] <= 1.9


def test_bom_diff_generation() -> None:
    initial_net = load_example_circuit("rc_lowpass")
    optimized_net, _ = update_netlist_values(initial_net, {"R1": "1.6k"})

    diff = generate_bom_diff(initial_net, optimized_net, series="E24")
    assert diff["ok"] is True
    assert diff["modified_count"] == 1

    r1_rows = [r for r in diff["rows"] if r["designator"].upper() == "R1"]
    assert len(r1_rows) == 1
    assert r1_rows[0]["status"] == "MODIFIED"
    assert r1_rows[0]["old_value"] == "10k"
    assert r1_rows[0]["new_value"] == "1.6k"

    md = diff["markdown"]
    assert "| 位号 |" in md
    assert "|------|" in md
    assert "| R1 |" in md
    assert "**已修改**" in md

    reader = csv.DictReader(io.StringIO(diff["csv"]))
    csv_rows = list(reader)
    assert len(csv_rows) == diff["total_components"]
    assert "designator" in (reader.fieldnames or [])
    assert "status" in (reader.fieldnames or [])
    csv_r1 = [r for r in csv_rows if r["designator"].upper() == "R1"]
    assert len(csv_r1) == 1
    assert csv_r1[0]["status"] == "MODIFIED"
