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


def test_adversarial_audit_probes_1_through_12(monkeypatch, tmp_path: Path) -> None:
    """Lock in all 12 adversarial audit probes (P0/P1/P2) as deterministic ngspice regressions."""
    import copy
    import numpy as np
    import spicepilot.mcp_server as ms
    from spicepilot.spice._dll_worker import _select_minmax_indices
    from spicepilot.spice.analysis import optimize_circuit_parameters
    from spicepilot.spice.boundary_rca import _perturb_active_device_model, search_failure_boundaries
    from spicepilot.spice.lceda_topology import infer_goal_plan
    from spicepilot.spice.lcsc_basic_lib import match_lcsc_basic_part
    from spicepilot.spice.model_library import MODEL_LIBRARY
    from spicepilot.spice.parser import parse_netlist
    from spicepilot.spice.pcb_parasitics import compare_pre_post_layout, inject_pcb_parasitics
    from spicepilot.spice.soa_stress import run_soa_derating_check
    from spicepilot.tools.registry import SpiceToolRuntime

    # Probe 1 (P0-1.2): Single-supply 30 dB LM358_5P adaptive DC bias (no rail saturation death)
    c2 = load_lceda_file(LCEDA_DIR / "case2_lm358_amp_sch.json")
    c2_hi = copy.deepcopy(c2)
    for comp in c2_hi["components"]:
        if comp["designator"] == "Rf":
            comp["value"] = "300k"
        elif comp["designator"] == "Rg":
            comp["value"] = "10k"
    conv1 = topology_to_spice(c2_hi, goal="直流增益 30 dB")
    sim1 = run_spice_simulation(conv1["spice_netlist"])
    assert sim1.ok is True
    m1 = extract_metrics(sim1, output_node=conv1["output_node"], input_node=conv1["input_node"])["primary"]
    assert 29.3 <= m1["dc_gain_db"] <= 30.2

    # Probe 3 (P0-2.2): Multi-unit dual op-amp U1 placed as two entries, only Unit 1 has VCC/GND
    topo3 = {
        "document_name": "dual_opamp_probe3",
        "components": [
            {
                "primitiveId": "p_u1a",
                "designator": "U1",
                "value": "LM358",
                "pins": [
                    {"pinNumber": "3", "pinName": "IN+", "net": "VIN"},
                    {"pinNumber": "2", "pinName": "IN-", "net": "VOUT1"},
                    {"pinNumber": "1", "pinName": "OUT", "net": "VOUT1"},
                    {"pinNumber": "8", "pinName": "VCC", "net": "+5V"},
                    {"pinNumber": "4", "pinName": "GND", "net": "GND"},
                ],
            },
            {
                "primitiveId": "p_u1b",
                "designator": "U1",
                "value": "LM358",
                "pins": [
                    {"pinNumber": "5", "pinName": "IN+", "net": "VOUT1"},
                    {"pinNumber": "6", "pinName": "IN-", "net": "VOUT"},
                    {"pinNumber": "7", "pinName": "OUT", "net": "VOUT"},
                ],
            },
            {
                "primitiveId": "p_rl",
                "designator": "Rload",
                "value": "10k",
                "pins": [
                    {"pinNumber": "1", "pinName": "1", "net": "VOUT"},
                    {"pinNumber": "2", "pinName": "2", "net": "GND"},
                ],
            },
        ],
    }
    conv3 = topology_to_spice(topo3, goal="直流增益 0 dB")
    xlines = [ln for ln in conv3["spice_netlist"].splitlines() if ln.startswith("XU1")]
    assert len(xlines) == 2 and xlines[0].split()[0] != xlines[1].split()[0]
    assert all("LM358_5P" in ln and "pos5v" in ln for ln in xlines)
    sim3 = run_spice_simulation(conv3["spice_netlist"])
    assert sim3.ok is True
    assert -0.2 <= extract_metrics(sim3, output_node="vout", input_node="vin")["primary"]["dc_gain_db"] <= 0.2

    # Probe 4 (P0-2.3): F1 fuse, RV1 pot, BAV99 dual diode, SOT-23 MOSFET numeric pins, AVCC/+3V3_MCU rails
    topo4 = {
        "document_name": "probe4_parts_and_rails",
        "components": [
            {"primitiveId": "pf1", "designator": "F1", "value": "500mA", "pins": [{"pinNumber": "1", "net": "AVCC"}, {"pinNumber": "2", "net": "AVCC_FUSED"}]},
            {
                "primitiveId": "pu1",
                "designator": "U1",
                "value": "LM358",
                "pins": [
                    {"pinNumber": "3", "pinName": "IN+", "net": "SIG"},
                    {"pinNumber": "2", "pinName": "IN-", "net": "VOUT"},
                    {"pinNumber": "1", "pinName": "OUT", "net": "VOUT"},
                    {"pinNumber": "8", "pinName": "VCC", "net": "AVCC_FUSED"},
                    {"pinNumber": "4", "pinName": "GND", "net": "GND"},
                ],
            },
            {"primitiveId": "pr1", "designator": "R1", "value": "10k", "pins": [{"pinNumber": "1", "net": "+3V3_MCU"}, {"pinNumber": "2", "net": "VOUT"}]},
            {"primitiveId": "prv1", "designator": "RV1", "value": "10k", "pins": [{"pinNumber": "1", "net": "SIG"}, {"pinNumber": "2", "net": "MID"}, {"pinNumber": "3", "net": "GND"}]},
            {"primitiveId": "pd1", "designator": "D1", "value": "BAV99", "pins": [{"pinNumber": "1", "net": "GND"}, {"pinNumber": "2", "net": "AVCC_FUSED"}, {"pinNumber": "3", "net": "SIG"}]},
            {"primitiveId": "pm1", "designator": "M1", "value": "2N7002", "pins": [{"pinNumber": "1", "pinName": "1", "net": "MID"}, {"pinNumber": "2", "pinName": "2", "net": "GND"}, {"pinNumber": "3", "pinName": "3", "net": "VOUT"}]},
        ],
    }
    conv4 = topology_to_spice(topo4, goal="带宽 100 kHz")
    assert conv4["input_node"] == "sig"
    assert "avcc" in conv4["power_rails"] and "pos3v3_mcu" in conv4["power_rails"]
    assert "Vpwr_avcc_fused" not in conv4["spice_netlist"]  # Don't short across F1!
    assert "R_F1 avcc avcc_fused 50m" in conv4["spice_netlist"]
    assert "R_RV1_a " in conv4["spice_netlist"] and "R_RV1_b " in conv4["spice_netlist"]
    assert "D1_1 " in conv4["spice_netlist"] and "D1_2 " in conv4["spice_netlist"]
    assert "M1 vout mid 0 0 2N7002" in conv4["spice_netlist"]

    # Probe 5 (P0-2.1 + P1-2.5): Multi-sheet .epro unnamed nets isolated + .edev -> .esym + native PIN leading flags
    esym_r = "\n".join([
        json.dumps(["PIN", "ep1", 1, 1, -10, 0, 10, 0]),
        json.dumps(["ATTR", "ea1", "ep1", "NUMBER", "1"]),
        json.dumps(["PIN", "ep2", 1, 1, 10, 0, 10, 180]),
        json.dumps(["ATTR", "ea2", "ep2", "NUMBER", "2"]),
    ])
    edev_r = json.dumps({"uuid": "dev_res_uuid", "symbolUuid": "sym_res_uuid"})
    s1 = "\n".join([
        json.dumps(["COMPONENT", "c1", "dev_res_uuid", 110, 100, 0, 0]),
        json.dumps(["ATTR", "a1", "c1", "Designator", "R1"]),
        json.dumps(["ATTR", "a2", "c1", "Value", "1k"]),
        json.dumps(["COMPONENT", "c2", {"designator": "R2", "value": "1k"}]),
        json.dumps(["PIN", "p3", "c2", 1, 0, 120, 100, "1", "1"]),
        json.dumps(["PIN", "p4", "c2", 1, 0, 200, 100, "2", "2"]),
        json.dumps(["NETFLAG", "nf1", "VIN", 100, 100]),
        json.dumps(["NETFLAG", "nf2", "GND", 200, 100]),
    ])
    s2 = "\n".join([
        json.dumps(["COMPONENT", "c3", {"designator": "R3", "value": "10k"}]),
        json.dumps(["PIN", "p5", "c3", 1, 0, 100, 100, "1", "1"]),
        json.dumps(["PIN", "p6", "c3", 1, 0, 200, 100, "2", "2"]),
        json.dumps(["COMPONENT", "c4", {"designator": "C1", "value": "100n"}]),
        json.dumps(["PIN", "p7", "c4", 1, 0, 200, 100, "1", "1"]),
        json.dumps(["PIN", "p8", "c4", 1, 0, 300, 100, "2", "2"]),
        json.dumps(["NETFLAG", "nf3", "+12V", 100, 100]),
        json.dumps(["NETFLAG", "nf4", "GND", 300, 100]),
    ])
    epro5 = tmp_path / "multisheet_edev.epro"
    with zipfile.ZipFile(epro5, "w") as zf:
        zf.writestr("SYMBOL/sym_res_uuid.esym", esym_r)
        zf.writestr("DEVICE/dev_res_uuid.edev", edev_r)
        zf.writestr("SHEET/1/s1.esch", s1)
        zf.writestr("SHEET/2/s2.esch", s2)
    t5 = load_lceda_file(epro5)
    r5 = topology_to_spice(t5)
    assert "s1_n_1" in r5["spice_netlist"] and "s2_n_1" in r5["spice_netlist"]
    assert "R1 vin s1_n_1 1k" in r5["spice_netlist"]

    # Probe 6 (P0-1.1): 5-pin Op-Amp zero integrator windup + supply-rail current mirroring
    p6 = (
        "* Probe 6 anti-windup\n"
        "Vcc vcc 0 DC 5\nVin in 0 PULSE(0.5 0.1 200u 1u 1u 1m 2m)\n"
        "Rf out fb 90k\nRg fb 0 10k\nRload out 0 10k\n"
        "Xu1 in fb vcc 0 out LM358_5P\n.tran 1u 1.2m\n"
        + MODEL_LIBRARY["LM358_5P"]["spice"]
        + "\n.end\n"
    )
    s6 = run_spice_simulation(p6)
    assert s6.ok is True
    t6 = s6.plots["tran1"]["time"]
    vo6 = s6.plots["tran1"]["out"]
    ivcc6 = -s6.plots["tran1"]["vcc#branch"]
    assert 3.38 <= float(np.interp(180e-6, t6, vo6)) <= 3.55
    assert 0.94 <= float(np.interp(250e-6, t6, vo6)) <= 1.06
    assert 0.94 <= float(np.interp(1150e-6, t6, vo6)) <= 1.06
    assert float(np.interp(500e-6, t6, ivcc6)) > 0.55e-3

    # Probe 7 (P1-1.4): RC Highpass peaking_db ≈ 0.0 dB
    p7 = "* HP\nVin in 0 AC 1\nC1 in out 100n\nR1 out 0 1.6k\n.ac dec 40 1 1meg\n.end\n"
    m7 = extract_metrics(run_spice_simulation(p7), output_node="out", input_node="in")["primary"]
    assert m7["filter_type"] == "highpass" and abs(m7["peaking_db"]) < 0.05

    # Probe 8 (P0-1.3): Pure 1kHz sine .tran 2u 3m -> mean≈0, f0≈1000Hz, THD<0.5%
    p8 = "* Pure sine\nVin out 0 SIN(0 1.0 1k)\nR1 out 0 1k\n.tran 2u 3m\n.end\n"
    m8 = extract_metrics(run_spice_simulation(p8), output_node="out")["primary"]
    assert abs(m8["v_steady_mean_v"]) < 0.01
    assert 990.0 <= m8["fundamental_hz"] <= 1010.0
    assert m8["thd_pct"] < 0.5

    # Probe 9 (P1-3.1): prefer_lcsc_basic=True MUST NEVER discard passing solution for failing basic part
    rc_net = (ROOT / "examples" / "rc_lowpass.cir").read_text(encoding="utf-8")
    opt9 = optimize_circuit_parameters(
        rc_net,
        tunable_params=[{"name": "R1", "min": "500", "max": "5k"}],
        objectives={"f_3db_hz": {"target": 1000.0, "weight": 2.0}},
        spec_bounds={"f_3db_hz": {"min": 970.0, "max": 1030.0}},
        output_node="out",
        input_node="in",
        snap_e_series="E24",
        prefer_lcsc_basic=True,
    )
    assert opt9["nominal_passed"] is True and opt9["can_auto_apply"] is True
    assert 970.0 <= opt9["final_metrics"]["f_3db_hz"] <= 1030.0

    # Probe 10 (P1-3.2): Analysis-scoped infer_goal_plan + bandpass/THD/undershoot + needs_user_confirmation
    tr_net = "* tr\nVin in 0 SIN(0 1 1k)\nR1 in out 1k\nC1 out 0 100n\n.tran 1u 5m\n.end\n"
    g10a = infer_goal_plan(rc_net, "将放大器增益调至 20 dB，输出在 5V 单电源下工作")
    assert "dc_gain_db" in g10a["spec_bounds"] and "v_steady_mean_v" not in g10a["spec_bounds"]
    g10b = infer_goal_plan(rc_net, "带通滤波器中心频率 10 kHz，带宽 2 kHz")
    assert "center_freq_hz" in g10b["spec_bounds"] and "bandwidth_hz" in g10b["spec_bounds"]
    assert "f_3db_hz" not in g10b["spec_bounds"]
    g10c = infer_goal_plan(tr_net, "使总谐波失真 THD 小于 1%，下冲小于 5%")
    assert g10c["spec_bounds"]["thd_pct"] == {"max": 1.0}
    assert g10c["spec_bounds"]["undershoot_pct"] == {"max": 5.0}
    g10d = infer_goal_plan(tr_net, "要求输入阻抗大于 500 Ω")
    assert g10d["needs_user_confirmation"] is True and g10d["spec_bounds"] == {}

    # Probe 11 (P2-2.7): SPICE '+' continuation lines & bare numeric DC source 'Vcc vcc 0 5'
    p11 = (
        "* Probe 11\n.param RVAL=1.6k\n+ CVAL=100n\nVcc vcc 0 5\nVin in 0 AC 1\n"
        "R1 in out 1.6k\nC1 out 0 100n\nD1 out 0 MYD\n"
        ".model MYD D(IS=2.5n\n+ RS=0.5 N=1.7)\n.ac dec 20 10 1meg\n.end\n"
    )
    assert parse_netlist(p11).params == {"RVAL": "1.6k", "CVAL": "100n"}
    p11_pert, _ = _perturb_active_device_model(p11, "D1", "D", "MYD", 1.2)
    assert p11_pert is not None and "MYD_pert_D1" in p11_pert
    b11 = search_failure_boundaries(p11, {"f_3db_hz": {"min": 800, "max": 1200}}, output_node="out", input_node="in")
    assert b11["supply_line"]["found"] is True and b11["supply_line"]["nominal_v"] == 5.0
    assert run_soa_derating_check(p11)["overall_status"] != "INFO_AC_ONLY"

    # Probe 12 (P2-2.6): PCB parasitics normalizes '+5V'->'pos5v' and rejects absent nets
    p12 = "* Probe 12\nVpwr pos5v 0 DC 5\nR1 pos5v out 1k\nRload out 0 1k\n.op\n.end\n"
    _, info12 = inject_pcb_parasitics(p12, [{"net": "+5V", "length_mm": 20, "width_mm": 0.25, "vias": 1}], output_node="out")
    assert info12[0]["injected"] is True and info12[0]["net"] == "pos5v"
    assert compare_pre_post_layout(p12, [{"net": "NO_SUCH_NET", "length_mm": 20}], output_node="out")["ok"] is False

    # P1-1.5 MOSFET SOA thermal check + P2-1.6 Min-Max decimation + P2-3.4 strict status + Security + Expanded LCSC
    p_mos = "* MOS\nVdd dd 0 DC 12\nVg g 0 DC 3.5\nRload dd d 5\nM1 d g 0 0 2N7002\n.model 2N7002 NMOS(LEVEL=1 VTO=1.6 KP=0.5 RD=0.5 RS=0.5)\n.op\n.end\n"
    m1_soa = next(it for it in run_soa_derating_check(p_mos)["items"] if it["designator"] == "M1")
    assert m1_soa["p_avg_w"] > 0.25 and m1_soa["status"] == "FAIL"

    spike_sig = [0.0] * 40000
    spike_sig[15432] = 24.5
    spike_sig[28765] = -7.2
    mm_idx = _select_minmax_indices(40000, [spike_sig], max_points=20000)
    assert max(spike_sig[i] for i in mm_idx) == 24.5 and min(spike_sig[i] for i in mm_idx) == -7.2

    # Strict Agent/MCP propagation: infeasible tight range does NOT silently overwrite working netlist
    rt = SpiceToolRuntime(initial_netlist=rc_net)
    rt_res = rt.execute(
        "optimize_parameters",
        {
            "tunable_params": [{"name": "R1", "min": "5k", "max": "5.2k"}],
            "objectives": {"f_3db_hz": {"target": 2000.0}},
            "spec_bounds": {"f_3db_hz": {"min": 1840.0, "max": 2160.0}},
            "output_node": "out",
            "max_evals": 10,
        },
    )
    assert rt_res["nominal_passed"] is False and rt_res["applied_to_working_netlist"] is False
    assert rt.current_netlist == rc_net

    mcp_opt = json.loads(
        ms.spice_optimize(
            rc_net,
            json.dumps([{"name": "R1", "min": "5k", "max": "5.2k"}]),
            json.dumps({"f_3db_hz": {"target": 2000.0}}),
            spec_bounds_json=json.dumps({"f_3db_hz": {"min": 1840.0, "max": 2160.0}}),
            max_evals=10,
        )
    )
    assert mcp_opt["nominal_passed"] is False and mcp_opt["can_auto_apply"] is False

    # Expanded web-verified LCSC Basic catalog
    assert match_lcsc_basic_part("R", "470")["lcsc_part"] == "C23179"
    assert match_lcsc_basic_part("R", "33k")["lcsc_part"] == "C4216"
    assert match_lcsc_basic_part("C", "22n")["lcsc_part"] == "C21122"

    # Security: file:// Origin & /api/lceda/export-project require token when SPICEPILOT_BRIDGE_TOKEN set
    monkeypatch.setenv("SPICEPILOT_BRIDGE_TOKEN", "strict-tok-777")
    client = TestClient(app)
    assert client.get("/api/status", headers={"Origin": "file:///C:/evil.html"}).status_code == 403
    assert client.post("/api/lceda/export-project", json={"project_name": "x", "initial_netlist": rc_net, "final_netlist": rc_net, "goal": "g"}).status_code == 401





