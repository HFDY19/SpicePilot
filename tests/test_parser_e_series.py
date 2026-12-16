"""Unit tests for SPICE engineering value parsing, E-series snapping, netlist parser & updater."""

from __future__ import annotations

import pytest

from spicepilot.spice.parser import (
    format_eng_value,
    nearest_e_series,
    parse_eng_value,
    parse_netlist,
    update_netlist_values,
    validate_netlist,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("10f", 10e-15),
        ("47p", 47e-12),
        ("100n", 100e-9),
        ("4.7u", 4.7e-6),
        ("50m", 50e-3),
        ("1.59k", 1.59e3),
        ("2.2meg", 2.2e6),
        ("1.5G", 1.5e9),
        ("470", 470.0),
        ("10kOhm", 10e3),
        ("22uF", 22e-6),
        (3300, 3300.0),
    ],
)
def test_parse_eng_value_across_all_suffixes(text: str | float, expected: float) -> None:
    assert parse_eng_value(text) == pytest.approx(expected, rel=1e-9)


def test_parse_eng_value_invalid_raises() -> None:
    with pytest.raises(ValueError):
        parse_eng_value("not_a_number")


@pytest.mark.parametrize(
    ("value", "expected_str"),
    [
        (10e-15, "10f"),
        (47e-12, "47p"),
        (100e-9, "100n"),
        (4.7e-6, "4.7u"),
        (50e-3, "50m"),
        (1.6e3, "1.6k"),
        (2.2e6, "2.2meg"),
        (1.5e9, "1.5G"),
        (0.0, "0"),
        (-4.7e3, "-4.7k"),
    ],
)
def test_format_eng_value_across_all_suffixes(value: float, expected_str: str) -> None:
    formatted = format_eng_value(value)
    assert formatted == expected_str
    if value != 0:
        assert parse_eng_value(formatted) == pytest.approx(value, rel=1e-3)


def test_nearest_e_series_e12_e24_e96() -> None:
    # 1.59k -> 1.5k (E12), 1.6k (E24), 1.58k (E96)
    val = parse_eng_value("1.59k")

    e12 = nearest_e_series(val, series="E12")
    assert e12["series"] == "E12"
    assert e12["spice_notation"] == "1.5k"
    assert e12["standard_value"] == pytest.approx(1500.0, rel=1e-6)

    e24 = nearest_e_series(val, series="E24")
    assert e24["series"] == "E24"
    assert e24["spice_notation"] == "1.6k"
    assert e24["standard_value"] == pytest.approx(1600.0, rel=1e-6)
    assert abs(e24["relative_error_pct"]) < 1.0

    e96 = nearest_e_series(val, series="E96")
    assert e96["series"] == "E96"
    assert e96["spice_notation"] == "1.58k"
    assert e96["standard_value"] == pytest.approx(1580.0, rel=1e-6)
    assert abs(e96["relative_error_pct"]) < 1.0

    # Capacitance snapping in nanofarad range: 31.8n -> 33n in E12/E24
    cap_e24 = nearest_e_series(parse_eng_value("31.8n"), series="E24")
    assert cap_e24["spice_notation"] == "33n"


def test_nearest_e_series_validation_errors() -> None:
    with pytest.raises(ValueError):
        nearest_e_series(0.0, series="E24")
    with pytest.raises(ValueError):
        nearest_e_series(-100.0, series="E24")
    with pytest.raises(ValueError):
        nearest_e_series(1000.0, series="E48")


def test_parse_and_validate_netlist_valid_and_fault_cases() -> None:
    # 1. Valid circuit with .param and .subckt
    valid_net = """* Valid Amplifier Netlist
.param RF_VAL=10k RG_VAL=10k
Vin in 0 AC 1
Rf out fb {RF_VAL}
Rg fb 0 {RG_VAL}
Rload out 0 10k
Xop1 in fb out OPAMP_TEST
.subckt OPAMP_TEST inp inn out
R1 inp inn 10meg
.ends
.ac dec 50 10 10meg
.end
"""
    summary = parse_netlist(valid_net)
    assert summary.title == "* Valid Amplifier Netlist"
    assert summary.params == {"RF_VAL": "10k", "RG_VAL": "10k"}
    assert summary.subckts == ["OPAMP_TEST"]
    assert len(summary.analyses) == 1
    comp_names = [c.name for c in summary.components]
    assert set(comp_names) == {"Vin", "Rf", "Rg", "Rload", "Xop1"}
    # Subcircuit internal R1 must not leak into top-level components
    assert "R1" not in comp_names

    val_ok = validate_netlist(valid_net)
    assert val_ok["valid"] is True
    assert val_ok["errors"] == []
    assert val_ok["warnings"] == []

    # 2. Missing ground reference -> invalid
    no_gnd_net = """* Missing Ground
Vin in n_ref AC 1
R1 in out 1k
C1 out n_ref 100n
.ac dec 20 1 1meg
.end
"""
    val_no_gnd = validate_netlist(no_gnd_net)
    assert val_no_gnd["valid"] is False
    assert any("ground" in e.lower() for e in val_no_gnd["errors"])

    # 3. Duplicate component designator -> invalid
    dup_net = """* Duplicate Component
Vin in 0 AC 1
R1 in out 1k
R1 out 0 2k
.ac dec 20 1 1meg
.end
"""
    val_dup = validate_netlist(dup_net)
    assert val_dup["valid"] is False
    assert any("duplicate" in e.lower() and "r1" in e.lower() for e in val_dup["errors"])

    # 4. Floating node (single pin connection) & missing analysis -> warning
    floating_net = """* Floating Node Warning
Vin in 0 AC 1
R1 in out 1k
C1 out 0 100n
Rfloat out dangling_node 10k
.end
"""
    val_float = validate_netlist(floating_net)
    assert val_float["valid"] is True
    assert any("dangling_node" in w.lower() for w in val_float["warnings"])
    assert any("analysis" in w.lower() for w in val_float["warnings"])


def test_update_netlist_values_components_params_subckt_and_e24_snap() -> None:
    netlist = """* RC + Param + Subckt Update Test
.param RLOAD_VAL=10k GAIN_K=2.0
Vin in 0 AC 1
R1 in out 10k ; series resistor
C1 out 0 100n
Rload out 0 {RLOAD_VAL}
Xbuf out out2 BUF_SUB
.subckt BUF_SUB a b
R1 a b 999k
C1 b 0 999n
.ends
.ac dec 50 1 1meg
.end
"""
    updated, changes = update_netlist_values(
        netlist,
        updates={"R1": "1.59k", "C1": "31.8n", "RLOAD_VAL": "4.7k", "GAIN_K": "5.0"},
        snap_e_series="E24",
    )

    # Top-level R1 and C1 snapped to E24: 1.59k -> 1.6k, 31.8n -> 33n
    assert "R1 in out 1.6k ; series resistor" in updated
    assert "C1 out 0 33n" in updated

    # .param lines updated (RLOAD_VAL starts with R -> snapped to E24 4.7k; GAIN_K stays 5.0)
    assert ".param RLOAD_VAL=4.7k GAIN_K=5.0" in updated

    # Subcircuit internals with identical names R1/C1 MUST remain completely untouched!
    assert "R1 a b 999k" in updated
    assert "C1 b 0 999n" in updated

    # Change log records all 4 updates cleanly
    by_target = {c["target"].upper(): c for c in changes if "target" in c}
    assert by_target["R1"] == {"target": "R1", "kind": "component", "old": "10k", "new": "1.6k", "line": 4}
    assert by_target["C1"] == {"target": "C1", "kind": "component", "old": "100n", "new": "33n", "line": 5}
    assert by_target["RLOAD_VAL"]["kind"] == "param"
    assert by_target["RLOAD_VAL"]["new"] == "4.7k"
    assert by_target["GAIN_K"]["kind"] == "param"
    assert by_target["GAIN_K"]["new"] == "5.0"

    # Missing target emits warning without crashing
    _, missing_log = update_netlist_values(netlist, updates={"R999": "1k"})
    assert any("warning" in item and "R999" in item["warning"] for item in missing_log)
