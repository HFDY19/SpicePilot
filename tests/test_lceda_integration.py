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

    # Case 2: LM358DR Non-Inverting Amp (auto-completes LM358)
    topo2 = load_lceda_file(LCEDA_DIR / "case2_lm358_amp_sch.json")
    conv2 = topology_to_spice(topo2, goal=topo2["default_goal"])
    assert conv2["ok"] is True
    assert any(x["resolved_model"] == "LM358" for x in conv2["model_completion"]["models_injected"])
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
    assert parsed["model_completion"]["models_injected"][0]["resolved_model"] == "LM358"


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
    assert "D_LED1 5v vout LED_RED" in net
    assert "Q1 5v vout 0 2N3904" in net  # mapped by pin name C B E!
    assert "Vpwr_5v 5v 0 DC 5" in net   # power rail auto-injected!
    assert "CN1" not in net             # connector skipped!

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

