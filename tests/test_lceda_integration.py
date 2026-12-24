"""End-to-end integration tests for LCEDA Pro topology, SPICE model completion, boundary RCA, .eext package, and bridge API."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from spicepilot.spice import (
    export_reproducible_project,
    load_lceda_file,
    localize_root_cause,
    resolve_and_complete_models,
    run_spice_simulation,
    search_failure_boundaries,
    topology_to_spice,
    update_netlist_values,
)
from spicepilot.spice.metrics import extract_metrics
from spicepilot.web.app import app

ROOT = Path(__file__).resolve().parents[1]
LCEDA_DIR = ROOT / "examples" / "lceda"
EEXT_PATH = ROOT / "lceda-extension" / "dist" / "spicepilot-lceda.eext"


def test_model_library_auto_completes_missing_active_models() -> None:
    net = (
        "* Missing Models Test\n"
        "Vin in 0 AC 1\n"
        "Rf out fb 91k\n"
        "Rg fb 0 10k\n"
        "XU1 in fb out LM358DR\n"
        "D1 0 out SS34-E3\n"
        ".ac dec 20 10 1meg\n"
        ".end\n"
    )
    res = resolve_and_complete_models(net)
    assert res["ok"] is True
    assert not res["models_unresolved"]
    injected_map = {x["designator"]: x["resolved_model"] for x in res["models_injected"]}
    assert injected_map["XU1"] == "LM358"
    assert injected_map["D1"] == "SS34"
    assert ".subckt LM358" in res["completed_netlist"]
    assert ".model SS34" in res["completed_netlist"]

    sim = run_spice_simulation(res["completed_netlist"])
    assert sim.ok is True


def test_three_lceda_schematic_cases_convert_and_simulate() -> None:
    # Case 1: RC Low-Pass Filter
    topo1 = load_lceda_file(LCEDA_DIR / "case1_rc_filter_sch.json")
    conv1 = topology_to_spice(topo1, goal=topo1["default_goal"])
    assert conv1["ok"] is True
    assert conv1["component_map"]["R1"]["primitiveId"] == "e_rc_r1"
    sim1 = run_spice_simulation(conv1["spice_netlist"])
    assert sim1.ok is True
    m1 = extract_metrics(sim1, output_node=conv1["output_node"], input_node=conv1["input_node"])
    assert 150.0 <= m1["primary"]["f_3db_hz"] <= 195.0

    # Case 2: LM358DR Non-Inverting Amp (auto-completes 5-pin rail-aware LM358_5P on +5V/GND)
    topo2 = load_lceda_file(LCEDA_DIR / "case2_lm358_amp_sch.json")
    conv2 = topology_to_spice(topo2, goal=topo2["default_goal"])
    assert conv2["ok"] is True
    assert any(x["resolved_model"] == "LM358_5P" for x in conv2["model_completion"]["models_injected"])
    sim2 = run_spice_simulation(conv2["spice_netlist"])
    assert sim2.ok is True
    m2 = extract_metrics(sim2, output_node=conv2["output_node"], input_node=conv2["input_node"])
    assert 5.8 <= m2["primary"]["dc_gain_db"] <= 6.2

    # Case 3: Buck LC Output Filter (auto-completes SS34)
    topo3 = load_lceda_file(LCEDA_DIR / "case3_buck_filter_sch.json")
    conv3 = topology_to_spice(topo3, goal=topo3["default_goal"])
    assert conv3["ok"] is True
    assert any(x["resolved_model"] == "SS34" for x in conv3["model_completion"]["models_injected"])
    sim3 = run_spice_simulation(conv3["spice_netlist"])
    assert sim3.ok is True
    m3 = extract_metrics(sim3, output_node=conv3["output_node"], input_node=conv3["input_node"])
    assert 4.8 <= m3["primary"]["v_steady_mean_v"] <= 5.15
    assert m3["primary"]["ripple_mv"] > 50.0


def test_boundary_search_root_cause_and_reproducible_zip(tmp_path: Path) -> None:
    topo = load_lceda_file(LCEDA_DIR / "case1_rc_filter_sch.json")
    conv = topology_to_spice(topo, goal=topo["default_goal"])
    tuned_net, _ = update_netlist_values(conv["spice_netlist"], {"R1": "1.6k"})

    bounds = search_failure_boundaries(
        tuned_net,
        spec_bounds=topo["spec_bounds"],
        output_node=conv["output_node"],
        input_node=conv["input_node"],
    )
    assert bounds["ok"] is True
    assert bounds["nominal"]["passed"] is True
    assert bounds["temperature"]["failure_threshold_c"] is not None
    assert 50.0 <= bounds["temperature"]["failure_threshold_c"] <= 115.0
    assert bounds["load"]["found"] is True
    assert bounds["load"]["component"] == "Rload"

    rca = localize_root_cause(
        tuned_net, bounds, topo["spec_bounds"], topology_map=conv["component_map"]
    )
    assert rca["ok"] is True
    assert rca["root_cause_components"][0]["designator"] in ("C1", "R1")
    assert set(rca["highlight_targets"]["primitive_ids"]).issubset({"e_rc_c1", "e_rc_r1", "e_rc_rload"})
    assert "vout" in rca["highlight_targets"]["nets"]

    exp = export_reproducible_project(
        output_dir=tmp_path,
        project_name="case1_repro",
        initial_netlist=conv["spice_netlist"],
        final_netlist=tuned_net,
        goal=topo["default_goal"],
        output_node=conv["output_node"],
        input_node=conv["input_node"],
        topology=topo,
        model_completion=conv["model_completion"],
        boundary_after=bounds,
        rca_result=rca,
    )
    assert exp["ok"] is True
    zip_file = Path(exp["zip_path"])
    assert zip_file.is_file() and zip_file.stat().st_size > 2000
    with zipfile.ZipFile(zip_file, "r") as zf:
        names = "\n".join(zf.namelist())
        for req in ("initial.cir", "final.cir", "topology.json", "bom_eco.csv", "waveform_comparison.png", "boundary_rca_chart.png", "reproduce.py", "report.md"):
            assert req in names


def test_lceda_eext_package_structure() -> None:
    assert EEXT_PATH.is_file(), "Run lceda-extension/scripts/build_eext.py to build .eext"
    with zipfile.ZipFile(EEXT_PATH, "r") as zf:
        names = set(zf.namelist())
        assert {"extension.json", "dist/index.js", "iframe/panel.html", "images/logo.png"}.issubset(names)
        manifest = json.loads(zf.read("extension.json").decode("utf-8"))
        index_js = zf.read("dist/index.js").decode("utf-8")
        assert manifest["name"] == "spicepilot-lceda"
        assert "sch" in manifest["headerMenus"]
        for menu in manifest["headerMenus"]["sch"]:
            for item in menu["menuItems"]:
                assert item["registerFn"] in index_js


def test_lceda_bridge_fastapi_endpoints() -> None:
    client = TestClient(app)
    r_cases = client.get("/api/lceda/cases")
    assert r_cases.status_code == 200
    cases = r_cases.json()["cases"]
    assert len(cases) >= 3

    r_panel = client.get("/lceda-panel")
    assert r_panel.status_code == 200
    assert "嘉立创 EDA" in r_panel.text

    topo2 = client.get("/api/lceda/cases/case2_lm358_amp_sch").json()["topology"]
    r_parse = client.post("/api/lceda/parse-topology", json={"topology": topo2, "goal": topo2["default_goal"]})
    assert r_parse.status_code == 200
    parsed = r_parse.json()
    assert parsed["ok"] is True
    assert parsed["model_completion"]["models_injected"][0]["resolved_model"] == "LM358_5P"


def test_step1_eda_values_pins_rails_and_unresolved_models() -> None:
    from spicepilot.spice.lceda_topology import clean_eda_value, infer_goal_plan
    from spicepilot.spice.model_library import match_model_name

    assert clean_eda_value("1MΩ", "R") == "1meg"
    assert clean_eda_value("4K7", "R") == "4.7k"
    assert clean_eda_value("100nF 50V X7R ±10%", "C") == "100n"
    assert clean_eda_value("40mΩ", "R") == "40m"

    # M7 must never match inside LM7805 / STM32; unknown IC must NOT silently fallback
    assert match_model_name("LM7805", "X")[0] is None
    assert match_model_name("STM32F103C8T6", "X")[0] is None
    assert match_model_name("M7", "D")[0] == "1N4007"

    topo = {
        "document_name": "Mixed_Test.esch",
        "components": [
            {"designator": "CN1", "value": "Header_2P", "pins": [{"pinName": "1", "net": "VIN"}, {"pinName": "2", "net": "GND"}]},
            {"designator": "R1", "value": "1MΩ", "pins": [{"pinName": "1", "net": "VIN"}, {"pinName": "2", "net": "VOUT"}]},
            {"designator": "C1", "value": "100nF 50V X7R", "pins": [{"pinName": "1", "net": "VOUT"}, {"pinName": "2", "net": "GND"}]},
            {"designator": "LED1", "value": "LED_RED", "pins": [{"pinName": "A", "net": "+5V"}, {"pinName": "K", "net": "VOUT"}]},
            {"designator": "Q1", "value": "2N3904", "pins": [{"pinName": "E", "net": "GND"}, {"pinName": "B", "net": "VOUT"}, {"pinName": "C", "net": "+5V"}]},
            {"designator": "U9", "value": "MY_CUSTOM_IC", "pins": [{"pinName": "IN+", "net": "VIN"}, {"pinName": "IN-", "net": "VOUT"}, {"pinName": "OUT", "net": "VOUT"}]},
        ],
    }
    conv = topology_to_spice(topo, goal="将截止频率调至 1 kHz")
    assert conv["ok"] is False  # U9 unresolved -> explicit, not silent fallback!
    assert any(u["designator"] == "XU9" for u in conv["model_completion"]["models_unresolved"])
    net = conv["spice_netlist"]
    assert "R1 vin vout 1meg" in net
    assert "C1 vout 0 100n" in net
    assert "D_LED1 pos5v vout LED_RED" in net
    assert "Q1 pos5v vout 0 2N3904" in net  # mapped by pin name C B E!
    assert "Vpwr_pos5v pos5v 0 DC 5" in net   # power rail auto-injected without ± collision!
    assert "CN1" not in net             # connector skipped!
    assert conv["spice_to_designator"]["D_LED1"] == "LED1"
    assert "D_LED1" in conv["component_map"]

    # Ignoring unresolved U9 makes it resolve cleanly
    conv_ign = topology_to_spice(topo, goal="将截止频率调至 1 kHz", ignored_designators=["U9"])
    assert conv_ign["ok"] is True

    # Goal inference works on real schematic
    plan = infer_goal_plan(conv_ign["spice_netlist"], "将截止频率调至 2 kHz，纹波 < 20 mV", output_node="vout")
    assert plan["objectives"]["f_3db_hz"]["target"] == 2000.0
    assert plan["spec_bounds"]["ripple_mv"]["max"] == 20.0
    assert len(plan["tunable_params"]) >= 1


def test_step1_case3_buck_ss34_actually_freewheels_and_step2_metrics_bom() -> None:
    import numpy as np
    from spicepilot.spice.eda_bridge import generate_bom_diff

    topo3 = load_lceda_file(LCEDA_DIR / "case3_buck_filter_sch.json")
    conv3 = topology_to_spice(topo3, goal=topo3["default_goal"])
    assert conv3["ok"] is True
    sim3 = run_spice_simulation(conv3["spice_netlist"])
    assert sim3.ok is True
    # Verify SS34 genuinely conducts during switch OFF-time (Vsw drops below -0.15V)
    vsw = np.real(sim3.plots["tran1"]["sw"])
    assert float(np.min(vsw)) < -0.15

    # Step 2: Post-startup undershoot must NOT be falsely 100% from t=0 uic startup
    m3 = extract_metrics(sim3, output_node="vout")
    assert m3["primary"]["undershoot_pct"] < 80.0

    # Step 2: BOM diff filters virtual SPICE sources (Vin, Vctrl, S1)
    bom = generate_bom_diff(conv3["spice_netlist"], conv3["spice_netlist"], series="E24")
    bom_refs = {r["designator"].upper() for r in bom["rows"]}
    assert "VIN" not in bom_refs and "VCTRL" not in bom_refs and "S1" not in bom_refs
    assert {"D1", "L1", "C1", "RLOAD"}.issubset(bom_refs)


def test_step2_3axis_rca_report_and_step3_security_and_pool_speed(monkeypatch, tmp_path: Path) -> None:
    import time

    # 1. Bridge security middleware: untrusted Origin blocked (403) & token enforced (401 -> 200)
    monkeypatch.setenv("SPICEPILOT_BRIDGE_TOKEN", "secret-test-token-123")
    client = TestClient(app)
    r_bad_origin = client.get("/api/status", headers={"Origin": "https://evil.example.com"})
    assert r_bad_origin.status_code == 403
    r_no_tok = client.post("/api/config/provider", json={"provider": "deepseek", "model": "deepseek-chat"})
    assert r_no_tok.status_code == 401
    r_ok_tok = client.post(
        "/api/config/provider",
        json={"provider": "deepseek", "model": "deepseek-chat"},
        headers={"X-SpicePilot-Token": "secret-test-token-123"},
    )
    assert r_ok_tok.status_code == 200

    # 2. 3-axis RCA & enriched report.md check
    topo2 = load_lceda_file(LCEDA_DIR / "case2_lm358_amp_sch.json")
    conv2 = topology_to_spice(topo2, goal=topo2["default_goal"])
    tuned2, _ = update_netlist_values(conv2["spice_netlist"], {"Rf": "30k", "Rg": "3.3k"})
    bounds = search_failure_boundaries(tuned2, topo2["spec_bounds"], output_node="vout", input_node="vin")
    rca = localize_root_cause(tuned2, bounds, topo2["spec_bounds"], topology_map=conv2["component_map"])
    assert "temperature_attribution" in rca
    assert "load_attribution" in rca
    assert "tolerance_attribution" in rca
    assert "worst_case_high" in bounds["tolerance"] and "worst_case_low" in bounds["tolerance"]

    exp = export_reproducible_project(
        tmp_path,
        "case2_check",
        conv2["spice_netlist"],
        tuned2,
        topo2["default_goal"],
        output_node="vout",
        input_node="vin",
        boundary_after=bounds,
        rca_result=rca,
    )
    rep_text = (Path(exp["project_dir"]) / "report.md").read_text(encoding="utf-8")
    assert "修正前后核心物理指标对比表" in rep_text
    assert "极限温度 / 负载 / 容差边界对比表" in rep_text

    # 3. Resident ngspice.dll worker pool warm speed check (5 back-to-back AC sims should be fast!)
    t0 = time.perf_counter()
    for _ in range(5):
        sim = run_spice_simulation(tuned2)
        assert sim.ok
    avg_ms = ((time.perf_counter() - t0) * 1000.0) / 5.0
    assert avg_ms < 200.0, f"Resident worker pool too slow: avg {avg_ms:.1f}ms/sim"


def test_round2_dual_rail_10f_esch_slice_lcsc_soa_pcb_and_synth(monkeypatch, tmp_path: Path) -> None:
    from spicepilot.spice import (
        clean_eda_value,
        compare_pre_post_layout,
        estimate_mlcc_dc_bias_factor,
        infer_goal_plan,
        match_lcsc_basic_part,
        optimize_circuit_parameters,
        run_soa_derating_check,
        slice_subcircuit_topology,
        synthesize_datasheet_model,
    )
    from spicepilot.spice.lceda_topology import _sanitize_node
    from spicepilot.spice.parser import parse_eng_value

    # 1. Dual-rail +12V/-12V collision fix + 10F supercap vs 10f femto + negative dB goal
    assert _sanitize_node("+12V") == "pos12v"
    assert _sanitize_node("-12V") == "neg12v"
    assert clean_eda_value("10F", "C") == "10"
    assert clean_eda_value("10f", "C") == "10f"
    assert parse_eng_value("10F") == 10.0
    assert abs(parse_eng_value("10f") - 1e-14) < 1e-20
    assert parse_eng_value("4K7") == 4700.0
    plan_neg = infer_goal_plan(
        "* t\nVin in 0 AC 1\nR1 in out 10k\nR2 out 0 10k\n.ac dec 20 1 1meg\n.end",
        "将增益调至 -6 dB",
    )
    assert plan_neg["objectives"]["dc_gain_db"]["target"] == -6.0

    # 2. Native .epro containing plaintext JSON-Lines .esch
    esch_text = "\n".join(
        [
            json.dumps(["COMPONENT", "e1", "R", 0, 0]),
            json.dumps(["ATTR", "a1", "e1", "Designator", "R1"]),
            json.dumps(["ATTR", "a2", "e1", "Value", "4K7"]),
            json.dumps(["PIN", "p1", "e1", "1", "1", 0, 0, "VIN"]),
            json.dumps(["PIN", "p2", "e1", "2", "2", 10, 0, "VOUT"]),
            json.dumps(["COMPONENT", "e2", "C", 20, 0]),
            json.dumps(["ATTR", "a3", "e2", "Designator", "C1"]),
            json.dumps(["ATTR", "a4", "e2", "Value", "100nF 50V X7R"]),
            json.dumps(["PIN", "p3", "e2", "1", "1", 20, 0, "VOUT"]),
            json.dumps(["PIN", "p4", "e2", "2", "2", 20, -10, "GND"]),
        ]
    )
    epro_path = tmp_path / "demo.epro"
    with zipfile.ZipFile(epro_path, "w") as zf:
        zf.writestr("SHEET/1/main.esch", esch_text)
    loaded = load_lceda_file(epro_path)
    assert len(loaded["components"]) == 2
    conv_e = topology_to_spice(loaded, goal="截止频率 1 kHz")
    assert conv_e["ok"] is True
    assert "R1 vin vout 4.7k" in conv_e["spice_netlist"]

    # 3. Local subcircuit slicing (isolates analog RC slice away from MCU U_MCU)
    big_topo = {
        "document_name": "FullBoard.esch",
        "components": [
            {"primitiveId": "p_mcu", "designator": "U1", "value": "STM32F103C8T6", "pins": [{"pinName": "PA0", "net": "ADC_IN"}, {"pinName": "VDD", "net": "+3V3"}]},
            {"primitiveId": "p_r1", "designator": "R1", "value": "10k", "pins": [{"pinName": "1", "net": "SENSOR"}, {"pinName": "2", "net": "ADC_IN"}]},
            {"primitiveId": "p_c1", "designator": "C1", "value": "100n", "pins": [{"pinName": "1", "net": "ADC_IN"}, {"pinName": "2", "net": "GND"}]},
        ],
    }
    sl = slice_subcircuit_topology(big_topo, target_net="ADC_IN", max_hops=1)
    assert sl["ok"] is True
    sliced_des = {c["designator"] for c in sl["components"]}
    assert sliced_des == {"R1", "C1"}
    assert "U1" not in sliced_des

    # 4. 5-pin Op-Amp single-supply clipping + Datasheet synthesizer
    syn_op = synthesize_datasheet_model("SGM358", "opamp", {"gbw_hz": 1.4e6, "aol": 1e5, "pins": 5})
    assert syn_op["ok"] is True
    assert 19.5 <= syn_op["verification"]["measured_10x_gain_db"] <= 20.5

    # 5. LCSC SMT Basic Library + MLCC DC bias + Joint Basic-Library Optimization
    lcsc_r = match_lcsc_basic_part("R", "4.7k")
    assert lcsc_r["basic_library"] is True and lcsc_r["lcsc_part"] == "C23162"
    bias = estimate_mlcc_dc_bias_factor(22e-6, 12.0, dielectric="X5R", rated_v=16.0)
    assert bias["effective_pct"] < 80.0
    rc_net = (ROOT / "examples" / "rc_lowpass.cir").read_text(encoding="utf-8")
    opt_b = optimize_circuit_parameters(
        rc_net,
        tunable_params=[{"name": "R1", "min": "500", "max": "20k"}],
        objectives={"f_3db_hz": {"target": 1000.0}},
        output_node="out",
        snap_e_series="E24",
        prefer_lcsc_basic=True,
        max_evals=16,
    )
    assert opt_b["ok"] is True
    assert opt_b["lcsc_recommendations"] and opt_b["estimated_extended_fee_saved_cny"] >= 20.0

    # 6. SOA derating + PCB parasitics Pre/Post-Layout + AC Bandpass/PM metrics
    topo3 = load_lceda_file(LCEDA_DIR / "case3_buck_filter_sch.json")
    conv3 = topology_to_spice(topo3, goal=topo3["default_goal"])
    soa = run_soa_derating_check(conv3["spice_netlist"], topology_map=conv3["component_map"])
    assert soa["ok"] is True and soa["total_checked"] >= 4
    pcb = compare_pre_post_layout(
        conv3["spice_netlist"],
        [{"net": "sw", "length_mm": 25.0, "width_mm": 0.4, "vias": 2}],
        output_node="vout",
    )
    assert pcb["ok"] is True and len(pcb["parasitic_summary"]) == 1

    # Bandpass AC + Phase Margin test
    bp_net = (
        "* Bandpass Filter\nVin in 0 AC 1\nC1 in n1 1u\nR1 n1 0 1k\nR2 n1 out 1k\nC2 out 0 10n\n"
        ".ac dec 40 1 1meg\n.end\n"
    )
    sim_bp = run_spice_simulation(bp_net)
    m_bp = extract_metrics(sim_bp, output_node="out", input_node="in")["primary"]
    assert m_bp["filter_type"] == "bandpass"
    assert m_bp["f_low_3db_hz"] is not None and m_bp["f_high_3db_hz"] is not None and m_bp["bandwidth_hz"] > 0

    # 7. Security: Origin: null blocked when token enabled; paid /api/agent/stream protected; export allowed from localhost
    monkeypatch.setenv("SPICEPILOT_BRIDGE_TOKEN", "tok-abc-999")
    client = TestClient(app)
    assert client.get("/api/status", headers={"Origin": "null"}).status_code == 403
    assert client.get("/api/status", headers={"Origin": "null", "X-SpicePilot-Token": "tok-abc-999"}).status_code == 200
    assert client.post("/api/agent/stream", json={"netlist": rc_net, "goal": "test"}).status_code == 401


def test_round3_5p_clipping_esym_soa_pcb_pm_lcsc_and_21_mcp_tools(tmp_path: Path) -> None:
    import asyncio
    from spicepilot.mcp_server import mcp
    from spicepilot.spice import (
        compare_pre_post_layout,
        generate_bom_diff,
        match_lcsc_basic_part,
        run_soa_derating_check,
    )
    from spicepilot.tools.registry import SpiceToolRuntime, build_tool_definitions

    # 1. Single-supply Case 2 activates LM358_5P and clips at Vcc-1.5V (~3.46V) & Vee+0.05V (~0.05V)
    topo2 = load_lceda_file(LCEDA_DIR / "case2_lm358_amp_sch.json")
    conv2 = topology_to_spice(topo2, goal=topo2["default_goal"])
    assert any(x["resolved_model"] == "LM358_5P" for x in conv2["model_completion"]["models_injected"])
    tuned2, _ = update_netlist_values(conv2["spice_netlist"], {"Rf": "91k", "Rg": "10k"})
    clip_net = (
        tuned2.replace("Vin vin 0 DC 0.15 AC 1", "Vin vin 0 SIN(0.2 0.3 1k)")
        .replace(".ac dec 50 10 5meg", ".tran 10u 3m")
    )
    sim_clip = run_spice_simulation(clip_net)
    assert sim_clip.ok is True
    m_clip = extract_metrics(sim_clip, output_node="vout")["primary"]
    assert 3.3 <= m_clip["v_peak_v"] <= 3.65
    assert 0.0 <= m_clip["v_valley_v"] <= 0.12

    # 2. .epro with SYMBOL/*.esym relative pin coordinates + 90-deg COMPONENT rotation
    esym_r = "\n".join(
        [
            json.dumps(["PIN", "ep1", 1, 1, -10, 0, 10, 0]),
            json.dumps(["ATTR", "ea1", "ep1", "NUMBER", "1"]),
            json.dumps(["PIN", "ep2", 1, 1, 10, 0, 10, 180]),
            json.dumps(["ATTR", "ea2", "ep2", "NUMBER", "2"]),
        ]
    )
    esch_rot = "\n".join(
        [
            # R1 at (100, 100), rot=0 -> pins at (90,100) and (110,100)
            json.dumps(["COMPONENT", "c_r1", "sym_r.esym", 100, 100, 0, 0]),
            json.dumps(["ATTR", "a1", "c_r1", "Designator", "R1"]),
            json.dumps(["ATTR", "a2", "c_r1", "Value", "1k"]),
            # C1 at (110, 90), rot=90 -> (-10,0)->(0,-10)+(110,90)=(110,80); (10,0)->(0,10)+(110,90)=(110,100)
            json.dumps(["COMPONENT", "c_c1", "sym_r.esym", 110, 90, 90, 0]),
            json.dumps(["ATTR", "a3", "c_c1", "Designator", "C1"]),
            json.dumps(["ATTR", "a4", "c_c1", "Value", "100n"]),
            json.dumps(["NETLABEL", "nl1", "VIN", 90, 100]),
            json.dumps(["NETLABEL", "nl2", "VOUT", 110, 100]),
            json.dumps(["NETFLAG", "nf1", "GND", 110, 80]),
        ]
    )
    epro_esym = tmp_path / "esym_rot.epro"
    with zipfile.ZipFile(epro_esym, "w") as zf:
        zf.writestr("SYMBOL/sym_r.esym", esym_r)
        zf.writestr("SHEET/1/main.esch", esch_rot)
    loaded_esym = load_lceda_file(epro_esym)
    conv_esym = topology_to_spice(loaded_esym, goal="截止频率 1.5 kHz")
    assert conv_esym["ok"] is True
    assert "R1 vin vout 1k" in conv_esym["spice_netlist"]
    assert "C1 0 vout 100n" in conv_esym["spice_netlist"] or "C1 vout 0 100n" in conv_esym["spice_netlist"]

    # 3. SOA: Buck inductor Isat & diode conduction power + pure-AC INFO_AC_ONLY + steady window
    topo3 = load_lceda_file(LCEDA_DIR / "case3_buck_filter_sch.json")
    conv3 = topology_to_spice(topo3, goal=topo3["default_goal"])
    soa3 = run_soa_derating_check(conv3["spice_netlist"], topology_map=conv3["component_map"])
    assert soa3["steady_state_window"] == "last_40pct"
    l1_soa = next(it for it in soa3["items"] if it["designator"] == "L1")
    d1_soa = next(it for it in soa3["items"] if it["designator"] == "D1")
    assert l1_soa["i_peak_a"] > 0.5 and l1_soa["i_rated_a"] is not None
    assert d1_soa["p_avg_w"] > 0.05

    rc_net = (ROOT / "examples" / "rc_lowpass.cir").read_text(encoding="utf-8")
    soa_ac = run_soa_derating_check(rc_net)
    assert soa_ac["overall_status"] == "INFO_AC_ONLY" and soa_ac["pure_ac_only"] is True

    # 4. PCB parasitics splits downstream loads to post_node & measures load end regardless of line order
    pcb_rc = compare_pre_post_layout(rc_net, [{"net": "out", "length_mm": 50.0, "width_mm": 0.25, "vias": 2}], output_node="out")
    assert pcb_rc["ok"] is True
    assert pcb_rc["post_output_node"] == "pcb_out_post1"
    assert set(pcb_rc["parasitic_summary"][0]["downstream_components"]) == {"C1", "Rload"}

    # 5. Closed-loop AC does NOT mislabel phase_margin_deg; loop_gain=True does
    sim_ac2 = run_spice_simulation(conv2["spice_netlist"])
    m_closed = extract_metrics(sim_ac2, output_node="vout", input_node="vin")["primary"]
    m_open = extract_metrics(sim_ac2, output_node="vout", input_node="vin", loop_gain=True)["primary"]
    assert m_closed["phase_margin_deg"] is None and m_closed["phase_at_0db_deg"] is not None
    assert m_open["phase_margin_deg"] is not None and m_open["is_loop_gain"] is True

    # 6. Verified LCSC catalog matches, honest modified fee count, and strict Temp-RCA C0G non-substitution
    assert match_lcsc_basic_part("R", "3k")["lcsc_part"] == "C4211"
    assert match_lcsc_basic_part("R", "3.3k")["lcsc_part"] == "C22978"
    assert match_lcsc_basic_part("R", "27k")["lcsc_part"] == "C22967"
    topo1 = load_lceda_file(LCEDA_DIR / "case1_rc_filter_sch.json")
    conv1 = topology_to_spice(topo1, goal=topo1["default_goal"])
    tuned1, _ = update_netlist_values(conv1["spice_netlist"], {"R1": "5.1k", "C1": "33n"})
    b1 = search_failure_boundaries(tuned1, topo1["spec_bounds"], output_node="vout", input_node="vin")
    rca1 = localize_root_cause(tuned1, b1, topo1["spec_bounds"], topology_map=conv1["component_map"])
    bom_unchanged = generate_bom_diff(conv1["spice_netlist"], conv1["spice_netlist"], series="E24")
    assert bom_unchanged["estimated_extended_fee_saved_cny"] == 0.0
    bom1 = generate_bom_diff(conv1["spice_netlist"], tuned1, series="E24", rca_result=rca1)
    c1_row = next(r for r in bom1["rows"] if r["designator"] == "C1")
    # P0-1: 33nF MUST NOT be silently substituted with a 47nF part!
    assert c1_row["catalog_value"] == "33n" and c1_row["lcsc_part"] == "C21117"
    assert c1_row["supplier_writeback_allowed"] is False  # non-basic / C0G unavailable
    r1_row = next(r for r in bom1["rows"] if r["designator"] == "R1")
    assert r1_row["lcsc_part"] == "C23186" and r1_row["basic_library"] is True
    assert bom1["estimated_extended_fee_saved_cny"] == 20.0

    # 7. Agent 16 tools + MCP 21 tools sync verification
    assert len(build_tool_definitions()) == 16
    rt = SpiceToolRuntime(initial_netlist=conv3["spice_netlist"])
    rt_soa = rt.execute("run_soa_check", {})
    assert rt_soa["ok"] is True and rt.last_soa_result is not None
    rt_lcsc = rt.execute("match_lcsc_basic", {"kind": "R", "value_str": "3k"})
    assert rt_lcsc["lcsc_part"] == "C4211"

    async def _list_mcp_names() -> list[str]:
        if hasattr(mcp, "list_tools"):
            return [t.name for t in await mcp.list_tools()]
        return list(mcp._tool_manager._tools.keys())

    mcp_names = asyncio.run(_list_mcp_names())
    assert len(mcp_names) == 21
    assert {"spice_soa_check", "spice_lcsc_match", "spice_slice_topology", "spice_synthesize_model", "spice_pcb_parasitics"}.issubset(set(mcp_names))


def test_audit_p0_1_through_p0_5_and_p1_regressions() -> None:
    """Lock in all P0-1..P0-5 and P1 audit findings as strict automated regressions."""
    from spicepilot.spice import (
        estimate_trace_parasitics,
        infer_goal_plan,
        match_lcsc_basic_part,
        optimize_circuit_parameters,
        resolve_effective_spec,
        run_soa_derating_check,
    )

    # P0-1: Strict rating filters (NEVER fall back to weaker parts) + no approximate substitution
    m_v100 = match_lcsc_basic_part("C", "100n", min_voltage_v=100.0)
    assert m_v100["found"] is False and m_v100["lcsc_part"] == "" and m_v100["unmet_constraints"]
    m_p2w = match_lcsc_basic_part("R", "10", min_power_w=2.0)
    assert m_p2w["found"] is False and m_p2w["lcsc_part"] == "" and m_p2w["unmet_constraints"]
    m_l160 = match_lcsc_basic_part("L", "160u")
    assert m_l160["found"] is False and m_l160["lcsc_part"] == "" and m_l160["supplier_writeback_allowed"] is False
    assert m_l160["approximate_candidate"] is not None
    m_c33_c0g = match_lcsc_basic_part("C", "33n", prefer_c0g=True)
    assert m_c33_c0g["spice_value"] == "33n" and m_c33_c0g["c0g_unavailable"] is True

    # P0-2: Unified natural-language goal parsing & explicit override priority
    rc_net = (ROOT / "examples" / "rc_lowpass.cir").read_text(encoding="utf-8")
    p_tol5 = infer_goal_plan(rc_net, "截止频率 1 kHz ±5%")
    assert p_tol5["spec_bounds"]["f_3db_hz"] == {"min": 950.0, "max": 1050.0}
    p_gain = infer_goal_plan(rc_net, "增益 20 dB ±0.1 dB")
    assert p_gain["spec_bounds"]["dc_gain_db"] == {"min": 19.9, "max": 20.1}
    p_bw_min = infer_goal_plan(rc_net, "带宽不低于 100 kHz")
    assert p_bw_min["spec_bounds"]["f_3db_hz"] == {"min": 100000.0}
    assert "max" not in p_bw_min["spec_bounds"]["f_3db_hz"]
    p_buck = infer_goal_plan(rc_net, "输出 3.3 V，纹波 ≤20 mV")
    assert p_buck["spec_bounds"]["v_steady_mean_v"]["min"] < 3.3 < p_buck["spec_bounds"]["v_steady_mean_v"]["max"]
    assert p_buck["spec_bounds"]["ripple_mv"] == {"max": 20.0}

    topo1 = load_lceda_file(LCEDA_DIR / "case1_rc_filter_sch.json")
    conv1 = topology_to_spice(topo1, goal="截止频率 2 kHz")
    eff_2k = resolve_effective_spec(
        goal="截止频率 2 kHz",
        netlist=conv1["spice_netlist"],
        preset_spec_bounds=topo1["spec_bounds"],
        preset_objectives=topo1["objectives"],
        preset_tunable_params=topo1["tunable_params"],
        explicit_goal_override=True,
    )
    assert eff_2k["explicit_goal_override"] is True
    assert eff_2k["spec_bounds"]["f_3db_hz"] == {"min": 1840.0, "max": 2160.0}
    assert eff_2k["objectives"]["f_3db_hz"]["target"] == 2000.0

    # P0-4: Strict E-series parameter bounds + separated status reporting
    opt_tight = optimize_circuit_parameters(
        rc_net,
        tunable_params=[{"name": "R1", "min": "5k", "max": "5.2k"}],
        objectives={"f_3db_hz": {"target": 2000.0}},
        spec_bounds={"f_3db_hz": {"min": 1840.0, "max": 2160.0}},
        output_node="out",
        snap_e_series="E24",
        max_evals=12,
    )
    assert opt_tight["simulation_ok"] is True
    assert opt_tight["params_valid"] is True
    # Must pick 5.1k (strictly within [5k, 5.2k]), NEVER 4.7k!
    assert opt_tight["changes"][0]["new"] == "5.1k"
    assert opt_tight["nominal_passed"] is False
    assert opt_tight["can_auto_apply"] is False

    opt_empty_range = optimize_circuit_parameters(
        rc_net,
        tunable_params=[{"name": "R1", "min": "5.01k", "max": "5.05k"}],
        objectives={"f_3db_hz": {"target": 2000.0}},
        output_node="out",
        snap_e_series="E24",
        max_evals=10,
    )
    assert opt_empty_range["ok"] is False
    assert opt_empty_range["params_valid"] is False
    assert opt_empty_range["feasible"] is False
    assert opt_empty_range["changes"] == []

    # P0-5: Missing pin nets must STOP auto-optimization & NEVER merge onto shared 'NC'
    broken_topo = {
        "document_name": "MissingNets.esch",
        "components": [
            {"primitiveId": "p1", "designator": "R1", "value": "10k", "pins": [{"pinNumber": "1", "net": ""}, {"pinNumber": "2", "net": ""}]},
            {"primitiveId": "p2", "designator": "C1", "value": "100n", "pins": [{"pinNumber": "1", "net": ""}, {"pinNumber": "2", "net": "GND"}]},
        ],
    }
    conv_broken = topology_to_spice(broken_topo, goal="截止频率 1 kHz")
    assert conv_broken["ok"] is False
    assert conv_broken["topology_valid"] is False
    assert conv_broken["can_auto_optimize"] is False
    assert conv_broken["can_writeback"] is False
    assert len(conv_broken["missing_pin_connections"]) == 3
    assert "R1 NC NC" not in conv_broken["spice_netlist"]

    # P1: Model tier metadata, SOA rating_source transparency, segmented temp ranges, multi-rail supply, PCB assumptions
    topo2 = load_lceda_file(LCEDA_DIR / "case2_lm358_amp_sch.json")
    conv2 = topology_to_spice(topo2, goal=topo2["default_goal"])
    assert conv2["model_completion"]["models_injected"][0]["model_tier"] == "behavioral_5p"
    assert conv2["model_completion"]["models_injected"][0]["scope_and_limitations"]

    buck_160 = (ROOT / "examples" / "buck_converter.cir").read_text(encoding="utf-8").replace("22u", "160u", 1)
    soa_160 = run_soa_derating_check(buck_160)
    l1_160 = next(it for it in soa_160["items"] if it["designator"] == "L1")
    assert l1_160["rating_source"] == "estimated_default" and l1_160["rating_estimated"] is True

    pcb_est = estimate_trace_parasitics(30.0, 0.3, 1.0, 2)
    assert "assumptions" in pcb_est and "stackup" in pcb_est["assumptions"]

    # Round-4 Bug Hunt regressions: MCP + Agent synthesize_datasheet_model + explicit range goals
    import spicepilot.mcp_server as ms
    from spicepilot.tools.registry import SpiceToolRuntime

    mcp_syn = json.loads(ms.spice_synthesize_model("SGM358", "opamp", '{"gbw_hz": 1400000, "pins": 5}'))
    assert mcp_syn["ok"] is True and mcp_syn["model_tier"] == "datasheet_synthesized"
    rt_syn = SpiceToolRuntime(initial_netlist=rc_net).execute(
        "synthesize_datasheet_model",
        {"model_name": "SGM358", "category": "opamp", "specs": {"gbw_hz": 1.4e6, "pins": 5}, "inject_into_netlist": False},
    )
    assert rt_syn["ok"] is True and rt_syn["part_name"] == "SGM358"

    p_rng_f = infer_goal_plan(rc_net, "截止频率 1 kHz（允许范围 950Hz~1050Hz）")
    assert p_rng_f["spec_bounds"]["f_3db_hz"] == {"min": 950.0, "max": 1050.0}
    p_rng_g = infer_goal_plan(rc_net, "直流增益 20 dB（19.8~20.2 dB）")
    assert p_rng_g["spec_bounds"]["dc_gain_db"] == {"min": 19.8, "max": 20.2}




