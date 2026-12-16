"""嘉立创 EDA 专业版 (EasyEDA Pro) 原理图拓扑解析与 SPICE 网表自动生成引擎."""

from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path
from typing import Any

from spicepilot.spice.model_library import resolve_and_complete_models

GROUND_NET_ALIASES = {"0", "GND", "AGND", "DGND", "PGND", "VSS", "VSS_GND", "EARTH", "COM"}
POWER_RAIL_PATTERNS: list[tuple[re.Pattern[str], float]] = [
    (re.compile(r"^\+?12V", re.IGNORECASE), 12.0),
    (re.compile(r"^\+?9V", re.IGNORECASE), 9.0),
    (re.compile(r"^\+?5V|VBUS|VCC_5V", re.IGNORECASE), 5.0),
    (re.compile(r"^\+?3V3|\+?3\.3V|VDD_3V3", re.IGNORECASE), 3.3),
    (re.compile(r"^\+?1V8|\+?1\.8V", re.IGNORECASE), 1.8),
    (re.compile(r"^-12V", re.IGNORECASE), -12.0),
    (re.compile(r"^-5V", re.IGNORECASE), -5.0),
    (re.compile(r"^(VCC|VDD|\+VCC|\+VDD)$", re.IGNORECASE), 5.0),
    (re.compile(r"^(VEE|-VCC|-VDD)$", re.IGNORECASE), -5.0),
]


def _sanitize_node(net: str | None) -> str:
    if not net:
        return "NC"
    raw = str(net).strip()
    if raw.upper() in GROUND_NET_ALIASES:
        return "0"
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", raw)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return cleaned.lower() or "n_unnamed"


def _infer_kind(designator: str, device_type: str = "", value: str = "") -> str:
    dt = (device_type or "").strip().upper()
    if dt in ("R", "C", "L", "D", "Q", "M", "V", "I", "X", "U"):
        return "X" if dt == "U" else dt
    d = designator.strip().upper()
    if d.startswith(("R", "C", "L", "D", "Q", "M", "V", "I", "X")):
        return d[0]
    if d.startswith("U"):
        return "X"
    if any(kw in value.upper() for kw in ("LM358", "TL072", "NE5532", "OPA", "AMS1117", "XC6206")):
        return "X"
    return "X"


def _clean_value(raw: str) -> str:
    s = str(raw or "").strip()
    s = s.replace("µ", "u").replace("μ", "u").replace("Ω", "").replace("ω", "")
    # Strip trailing unit letters after standard SPICE suffixes (e.g. 100nF -> 100n, 10kOhm -> 10k, 22uH -> 22u)
    m = re.match(r"^([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*(meg|t|g|k|m|u|n|p|f)?(?:ohm|f|h|v|a)?$", s, re.IGNORECASE)
    if m:
        return f"{m.group(1)}{m.group(2) or ''}"
    return s


def _infer_analysis_mode(goal: str, components: list[dict[str, Any]], explicit: str | None = None) -> str:
    if explicit and explicit.strip().lower() in ("ac", "tran", "op"):
        return explicit.strip().lower()
    g = (goal or "").lower()
    tran_kws = ("瞬态", "纹波", "ripple", "过冲", "overshoot", "下冲", "buck", "boost", "ldo", "开关", "阶跃", "pwm", "tran", "稳压")
    ac_kws = ("交流", "滤波", "截止频率", "带宽", "增益", "波特", "bode", "ac", "f_3db", "sallen", "运放", "放大")
    if any(k in g for k in tran_kws):
        return "tran"
    if any(k in g for k in ac_kws):
        return "ac"
    # Fallback: check if any source already contains PULSE/SIN or if an inductor/switch node exists
    for c in components:
        val = str(c.get("value", "")).upper()
        if "PULSE" in val or "PWL" in val:
            return "tran"
    return "ac"


def load_lceda_file(file_path: str | Path) -> dict[str, Any]:
    """Load LCEDA Pro schematic topology from JSON or .epro archive."""
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"LCEDA schematic file not found: {path}")

    if path.suffix.lower() == ".epro" or zipfile.is_zipfile(path):
        with zipfile.ZipFile(path, "r") as zf:
            names = zf.namelist()
            # Look for embedded JSON netlist/topology or .esch records
            for cand in names:
                if cand.lower().endswith(".json"):
                    try:
                        data = json.loads(zf.read(cand).decode("utf-8", errors="replace"))
                        if isinstance(data, dict) and ("components" in data or "nets" in data):
                            data.setdefault("document_name", path.name)
                            return data
                    except Exception:
                        continue
        raise ValueError(
            f"Archive '{path.name}' does not contain a readable JSON topology. "
            "Export topology directly via the SpicePilot 嘉立创 EDA extension plugin or netlist JSON."
        )

    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("LCEDA topology JSON must be an object.")
    raw.setdefault("document_name", path.name)
    return raw


def _normalize_topology_components(topology: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize both Live Plugin JSON and Exported Netlist JSON into a uniform component list."""
    comps = topology.get("components")
    if isinstance(comps, list):
        return comps
    if isinstance(comps, dict):
        # Handle EasyEDA Pro exported netlist JSON format: {designator: {props, pins...}}
        normalized: list[dict[str, Any]] = []
        nets_map = topology.get("nets", {})
        pin_to_net: dict[tuple[str, str], str] = {}
        if isinstance(nets_map, dict):
            for net_name, pin_refs in nets_map.items():
                if isinstance(pin_refs, list):
                    for ref in pin_refs:
                        if isinstance(ref, str) and "." in ref:
                            d, p = ref.split(".", 1)
                            pin_to_net[(d, p)] = net_name
                        elif isinstance(ref, dict):
                            pin_to_net[(str(ref.get("designator", "")), str(ref.get("pin", "")))] = net_name
        for des, info in comps.items():
            if not isinstance(info, dict):
                continue
            raw_pins = info.get("pins", [])
            pins: list[dict[str, Any]] = []
            if isinstance(raw_pins, list):
                for p in raw_pins:
                    if isinstance(p, dict):
                        pnum = str(p.get("pinNumber") or p.get("number") or p.get("pin") or "")
                        pins.append(
                            {
                                "pinNumber": pnum,
                                "pinName": str(p.get("pinName") or p.get("name") or pnum),
                                "net": p.get("net") or pin_to_net.get((des, pnum), ""),
                            }
                        )
            elif isinstance(raw_pins, dict):
                for pnum, net in raw_pins.items():
                    pins.append({"pinNumber": str(pnum), "pinName": str(pnum), "net": str(net)})
            normalized.append(
                {
                    "primitiveId": info.get("primitiveId", f"netlist_{des}"),
                    "designator": des,
                    "name": info.get("name", ""),
                    "value": info.get("value") or info.get("name") or "",
                    "manufacturerPart": info.get("manufacturerPart") or info.get("mpn") or "",
                    "deviceType": info.get("deviceType", ""),
                    "pins": pins,
                }
            )
        return normalized
    return []


def topology_to_spice(
    topology: dict[str, Any],
    goal: str = "",
    input_net: str | None = None,
    output_net: str | None = None,
    explicit_analysis: str | None = None,
) -> dict[str, Any]:
    """Convert 嘉立创 EDA Pro schematic topology JSON into a verified, model-completed SPICE netlist."""
    doc_name = str(topology.get("document_name") or topology.get("title") or "LCEDA_Schematic")
    raw_comps = _normalize_topology_components(topology)
    if not raw_comps:
        return {"ok": False, "error": "原理图拓扑中未检测到任何器件（components 为空）。"}

    notes: list[str] = []
    component_map: dict[str, dict[str, Any]] = {}
    net_map: dict[str, list[str]] = {}
    all_nets: set[str] = set()
    power_rails: dict[str, float] = {}
    has_excitation_source = False
    load_component: str | None = None

    spice_body: list[str] = []

    for comp in raw_comps:
        des = str(comp.get("designator") or "").strip()
        if not des:
            continue
        # Skip non-electrical mechanical/mounting/testpoint symbols
        if des.upper().startswith(("H", "MNT", "FID", "TP", "J_NC")):
            continue

        prim_id = str(comp.get("primitiveId") or f"sim_{des}")
        raw_val = str(
            comp.get("spiceValue")
            or comp.get("value")
            or comp.get("manufacturerPart")
            or comp.get("name")
            or ""
        ).strip()
        mpn = str(comp.get("manufacturerPart") or comp.get("name") or "")
        kind = _infer_kind(des, str(comp.get("deviceType") or ""), raw_val or mpn)
        pins = comp.get("pins") or []

        pin_nets: list[str] = []
        pin_by_role: dict[str, str] = {}
        for p in pins:
            pnum = str(p.get("pinNumber") or p.get("number") or "").strip()
            pname = str(p.get("pinName") or p.get("name") or pnum).strip().upper()
            raw_net = str(p.get("net") or "").strip()
            snet = _sanitize_node(raw_net)
            pin_nets.append(snet)
            if snet not in ("0", "NC"):
                all_nets.add(snet)
                net_map.setdefault(snet, [])
                if des not in net_map[snet]:
                    net_map[snet].append(des)
                # Detect power rails
                for pat, volt in POWER_RAIL_PATTERNS:
                    if pat.match(raw_net):
                        power_rails[snet] = volt
                        break
            if pname in ("IN+", "+", "NONINV", "VP", "INP"):
                pin_by_role["inp"] = snet
            elif pname in ("IN-", "-", "INV", "VN", "INN"):
                pin_by_role["inn"] = snet
            elif pname in ("OUT", "VOUT", "OUTPUT", "VO"):
                pin_by_role["out"] = snet
            elif pname in ("IN", "VIN", "INPUT"):
                pin_by_role["in"] = snet
            elif pname in ("GND", "VSS", "0"):
                pin_by_role["gnd"] = "0"
            elif pname in ("A", "ANODE", "1") and kind == "D":
                pin_by_role["anode"] = snet
            elif pname in ("K", "C", "CATHODE", "2") and kind == "D":
                pin_by_role["cathode"] = snet

        # Identify load component
        if des.upper() in ("RLOAD", "RL", "R_LOAD", "ILOAD"):
            load_component = des

        component_map[des] = {
            "primitiveId": prim_id,
            "designator": des,
            "kind": kind,
            "value": raw_val,
            "manufacturerPart": mpn,
            "nets": [n for n in pin_nets if n != "NC"],
            "pins": pins,
        }

        if kind in ("R", "C", "L"):
            if len(pin_nets) < 2:
                notes.append(f"跳过引脚不足 2 个的无源器件 {des}")
                continue
            val = _clean_value(raw_val or "1k")
            spice_body.append(f"{des} {pin_nets[0]} {pin_nets[1]} {val}")

        elif kind in ("V", "I"):
            if len(pin_nets) < 2:
                continue
            has_excitation_source = True
            spice_body.append(f"{des} {pin_nets[0]} {pin_nets[1]} {raw_val or 'DC 5'}")

        elif kind == "D":
            if len(pin_nets) < 2:
                continue
            n_a = pin_by_role.get("anode", pin_nets[0])
            n_k = pin_by_role.get("cathode", pin_nets[1])
            model_name = re.sub(r"\s+", "_", (raw_val or mpn or "1N4148").strip())
            spice_body.append(f"{des} {n_a} {n_k} {model_name}")

        elif kind == "Q":
            if len(pin_nets) < 3:
                continue
            model_name = re.sub(r"\s+", "_", (raw_val or mpn or "2N3904").strip())
            spice_body.append(f"{des} {pin_nets[0]} {pin_nets[1]} {pin_nets[2]} {model_name}")

        elif kind == "M":
            if len(pin_nets) < 3:
                continue
            # 3-pin MOSFET in schematic: D, G, S -> SPICE 4-pin D G S B(S)
            n_d, n_g, n_s = pin_nets[0], pin_nets[1], pin_nets[2]
            n_b = pin_nets[3] if len(pin_nets) >= 4 else n_s
            model_name = re.sub(r"\s+", "_", (raw_val or mpn or "2N7002").strip())
            spice_body.append(f"{des} {n_d} {n_g} {n_s} {n_b} {model_name}")

        elif kind == "X":
            ref_x = des if des.upper().startswith("X") else f"X{des}"
            model_name = re.sub(r"\s+", "_", (raw_val or mpn or "OPAMP_GENERIC").strip())
            if "inp" in pin_by_role and "inn" in pin_by_role and "out" in pin_by_role:
                spice_body.append(
                    f"{ref_x} {pin_by_role['inp']} {pin_by_role['inn']} {pin_by_role['out']} {model_name}"
                )
            elif "in" in pin_by_role and "out" in pin_by_role:
                spice_body.append(
                    f"{ref_x} {pin_by_role['in']} {pin_by_role.get('gnd', '0')} {pin_by_role['out']} {model_name}"
                )
            else:
                usable = [n for n in pin_nets if n != "NC"][:3]
                if len(usable) >= 3:
                    spice_body.append(f"{ref_x} {' '.join(usable)} {model_name}")

    # Detect input and output nodes
    def _pick_net(override: str | None, preferred: list[str], exclude: set[str]) -> str:
        if override:
            return _sanitize_node(override)
        for cand in preferred:
            if cand in all_nets and cand not in exclude:
                return cand
        for net in sorted(all_nets):
            if net not in exclude and net not in power_rails:
                return net
        return "out"

    detected_out = _pick_net(
        output_net or topology.get("output_node"),
        ["vout", "out", "vo", "v_out", "load", "vload"],
        set(),
    )
    detected_in = _pick_net(
        input_net or topology.get("input_node"),
        ["vin", "in", "sig_in", "sw", "v_in"],
        {detected_out},
    )

    analysis_mode = _infer_analysis_mode(goal, raw_comps, explicit=explicit_analysis or topology.get("analysis_mode"))

    header = [f"* LCEDA Pro Schematic Topology: {doc_name}"]

    # Inject excitation source if the schematic had no SPICE V/I source
    if not has_excitation_source:
        if analysis_mode == "ac":
            spice_body.insert(0, f"Vin {detected_in} 0 AC 1")
            notes.append(f"原理图未含激励源，已自动在节点 `{detected_in}` 注入交流激励 `Vin {detected_in} 0 AC 1`")
        else:
            spice_body.insert(0, f"Vin {detected_in} 0 PULSE(0 5 10u 5u 5u 1m 2m)")
            notes.append(f"原理图未含瞬态激励源，已自动在节点 `{detected_in}` 注入阶跃激励源")

    # Inject analysis directive
    analysis_cmd = topology.get("analysis_directive")
    if not analysis_cmd:
        if analysis_mode == "ac":
            analysis_cmd = ".ac dec 50 1 10meg"
        elif analysis_mode == "tran":
            analysis_cmd = ".tran 0.5u 3m uic"
        else:
            analysis_cmd = ".op"

    raw_spice = "\n".join(header + spice_body + [analysis_cmd, ".end"]) + "\n"

    # Run automatic SPICE model completion & verification
    model_res = resolve_and_complete_models(raw_spice)
    notes.extend(model_res.get("notes", []))

    return {
        "ok": bool(model_res["ok"]),
        "document_name": doc_name,
        "spice_netlist": model_res["completed_netlist"],
        "detected_analysis": analysis_mode,
        "analysis_directive": analysis_cmd,
        "input_node": detected_in,
        "output_node": detected_out,
        "load_component": load_component,
        "power_rails": power_rails,
        "component_map": component_map,
        "net_map": net_map,
        "model_completion": model_res,
        "notes": notes,
    }
