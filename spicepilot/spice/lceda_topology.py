"""嘉立创 EDA 专业版 (EasyEDA Pro) 原理图拓扑解析、目标推导与 SPICE 网表自动生成引擎."""

from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path
from typing import Any

from spicepilot.spice.model_library import resolve_and_complete_models
from spicepilot.spice.parser import format_eng_value, parse_eng_value, parse_netlist

GROUND_NET_ALIASES = {"0", "GND", "AGND", "DGND", "PGND", "VSS", "VSS_GND", "EARTH", "COM"}
POWER_RAIL_PATTERNS: list[tuple[re.Pattern[str], float]] = [
    (re.compile(r"^\+?24V(?:_.*)?$", re.IGNORECASE), 24.0),
    (re.compile(r"^\+?15V(?:_.*)?$", re.IGNORECASE), 15.0),
    (re.compile(r"^\+?12V(?:_.*)?$", re.IGNORECASE), 12.0),
    (re.compile(r"^\+?9V(?:_.*)?$", re.IGNORECASE), 9.0),
    (re.compile(r"^(?:\+?5V(?:_.*)?|VBUS|VCC_5V)$", re.IGNORECASE), 5.0),
    (re.compile(r"^(?:\+?3V3|\+?3\.3V|VDD_3V3)$", re.IGNORECASE), 3.3),
    (re.compile(r"^(?:\+?1V8|\+?1\.8V)$", re.IGNORECASE), 1.8),
    (re.compile(r"^-15V(?:_.*)?$", re.IGNORECASE), -15.0),
    (re.compile(r"^-12V(?:_.*)?$", re.IGNORECASE), -12.0),
    (re.compile(r"^-5V(?:_.*)?$", re.IGNORECASE), -5.0),
    (re.compile(r"^(?:VCC|VDD|\+VCC|\+VDD)$", re.IGNORECASE), 5.0),
    (re.compile(r"^(?:VEE|-VCC|-VDD)$", re.IGNORECASE), -5.0),
]

# Designator prefixes that represent non-SPICE mechanical/connector symbols
_SKIP_PREFIXES = ("CN", "CON", "J", "P", "H", "MNT", "FID", "TP", "MK", "MH", "NT", "BT_HOLDER")

# European RKM notation: 4K7 -> 4.7k, 2R2 -> 2.2, 1M5 -> 1.5meg, 3u3 -> 3.3u, 1n5 -> 1.5n
_RKM_RE = re.compile(r"^(\d+)([RrKkMmUuNnPp])(\d+)$")


def _sanitize_node(net: str | None) -> str:
    if not net:
        return "NC"
    raw = str(net).strip()
    if raw.upper() in GROUND_NET_ALIASES:
        return "0"
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", raw)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    # SPICE node names starting with a digit are legal, but prefixing power nets like 5v -> p5v avoids ambiguity
    return cleaned.lower() or "n_unnamed"


def _is_skipped_designator(designator: str, device_type: str = "") -> bool:
    if device_type and device_type.strip().upper() in ("R", "C", "L", "D", "Q", "M", "V", "I", "S", "X", "U"):
        return False
    d = designator.strip().upper()
    for pref in _SKIP_PREFIXES:
        if re.match(rf"^{re.escape(pref)}\d*$", d) or d.startswith(pref + "_"):
            return True
    return False


def _infer_kind(designator: str, device_type: str = "", value: str = "") -> str:
    """Infer SPICE primitive kind accurately, handling LED, FB, CN, SW, etc."""
    dt = (device_type or "").strip().upper()
    if dt in ("R", "C", "L", "D", "Q", "M", "V", "I", "S", "X"):
        return dt
    if dt == "U":
        return "X"

    d = designator.strip().upper()
    # Multi-character prefixes MUST be checked BEFORE single-character prefixes!
    if d.startswith("LED"):
        return "D"
    if d.startswith("FB") and re.match(r"^FB\d*", d):
        return "L"
    if d.startswith("SW") and re.match(r"^SW\d*", d):
        return "S"
    if d.startswith(("RV", "RT", "RN")):
        return "R"
    if d.startswith(("TVS", "ZD", "ESD")):
        return "D"

    # Single-character standard prefixes
    if d.startswith(("R", "C", "L", "D", "Q", "M", "V", "I", "S", "X")):
        return d[0]
    if d.startswith("U"):
        return "X"

    val_u = value.upper()
    if any(kw in val_u for kw in ("LM358", "TL072", "NE5532", "OPA", "AMS1117", "XC6206")):
        return "X"
    return "X"


def clean_eda_value(raw: str, kind: str = "R") -> str:
    """Normalize real-world EDA component strings into valid ngspice engineering values.

    Handles:
    - Compound strings: '100nF 50V X7R ±10%' -> '100n', '10kΩ ±1% 0603' -> '10k'
    - European RKM notation: '4K7' -> '4.7k', '2R2' -> '2.2', '3u3' -> '3.3u', '1M5' -> '1.5meg'
    - Mega-ohm vs milli-ohm: '1MΩ' / '1M' on resistors -> '1meg', while '40mΩ' / '40m' -> '40m'
    - Micro/Ohm unicode symbols: '22µF' -> '22u', '4.7kΩ' -> '4.7k'
    """
    s = str(raw or "").strip()
    if not s:
        return {"R": "1k", "C": "100n", "L": "10u"}.get(kind, "1k")

    # Preserve SPICE expression / waveform values verbatim (PULSE, SIN, DC, AC, PWL)
    if re.match(r"^(?:PULSE|SIN|PWL|EXP|SFFM|DC|AC)\b", s, re.IGNORECASE):
        return s

    s = s.replace("µ", "u").replace("μ", "u")
    # Take the first meaningful value token before voltage/tolerance/package descriptors (e.g. '100nF 50V X7R')
    tokens = re.split(r"[\s/,;]+", s)
    primary = ""
    for tok in tokens:
        t = tok.strip()
        if not t:
            continue
        # Skip pure voltage/percentage/package tokens if another token is the primary value
        if re.match(r"^\d+(?:\.\d+)?[Vv]$", t) and kind in ("C", "R", "L"):
            continue
        if re.match(r"^[±+-]?\d+(?:\.\d+)?%$", t):
            continue
        primary = t
        break
    if not primary:
        primary = tokens[0]

    # Strip trailing ohm symbols while remembering whether Ohm was present
    has_ohm = bool(re.search(r"(?:Ω|ω|ohm)$", primary, re.IGNORECASE))
    core = re.sub(r"(?:Ω|ω|ohms?)$", "", primary, flags=re.IGNORECASE).strip()

    # 1. European RKM notation (e.g. 4K7, 2R2, 1M5, 3u3, 1n5, 4p7)
    rkm = _RKM_RE.match(core)
    if rkm:
        int_part, letter, frac_part = rkm.group(1), rkm.group(2), rkm.group(3)
        if letter in ("R", "r"):
            return f"{int_part}.{frac_part}"
        if letter == "M" and kind == "R":
            return f"{int_part}.{frac_part}meg"
        if letter == "m":
            return f"{int_part}.{frac_part}m"
        return f"{int_part}.{frac_part}{letter.lower()}"

    # 2. Standard number + suffix + optional unit (F, H, V, A)
    m = re.match(
        r"^([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(meg|t|g|k|m|u|n|p|f)?([FfHhVvAaRr])?$",
        core,
        re.IGNORECASE,
    )
    if m:
        num = m.group(1)
        raw_suf = m.group(2) or ""
        unit = m.group(3) or ""
        # Critical SPICE rule: uppercase 'M' on a resistor (1M, 1MΩ, 10M) means Mega-ohm ('meg'), NOT milli ('m')!
        if raw_suf == "M" and (kind == "R" or has_ohm):
            suf = "meg"
        elif raw_suf.lower() == "meg":
            suf = "meg"
        elif raw_suf == "" and unit in ("R", "r"):
            suf = ""
        else:
            suf = raw_suf.lower()
        return f"{num}{suf}"

    # Fallback: strip trailing Ω/F/H safely
    return re.sub(r"(?:Ω|ω|ohm|F|H)$", "", primary, flags=re.IGNORECASE).strip() or primary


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
            for cand in zf.namelist():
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
            "Use the SpicePilot LCEDA Pro (.eext) extension to capture schematic topology directly."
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
                    "otherProperty": info.get("otherProperty") or {},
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
    allow_generic_fallback: bool = False,
    custom_lib_text: str = "",
    ignored_designators: list[str] | None = None,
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
    driven_nets: set[str] = set()
    has_excitation_source = False
    load_component: str | None = None

    spice_body: list[str] = []

    for comp in raw_comps:
        des = str(comp.get("designator") or "").strip()
        if not des:
            continue
        if _is_skipped_designator(des, str(comp.get("deviceType") or "")):
            notes.append(f"已忽略非仿真连接器/机械/测试点符号 `{des}`")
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
                for pat, volt in POWER_RAIL_PATTERNS:
                    if pat.match(raw_net):
                        power_rails[snet] = volt
                        break

            # Pin role mapping across Op-Amp, LDO, Diode, BJT, MOSFET, Switch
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

            # Diode pins
            if kind == "D":
                if pname in ("A", "ANODE", "+", "P", "1"):
                    pin_by_role["anode"] = snet
                elif pname in ("K", "C", "CATHODE", "-", "N", "2"):
                    pin_by_role["cathode"] = snet
            # BJT pins (SPICE order: C B E)
            elif kind == "Q":
                if pname in ("C", "COL", "COLLECTOR"):
                    pin_by_role["c"] = snet
                elif pname in ("B", "BASE"):
                    pin_by_role["b"] = snet
                elif pname in ("E", "EMIT", "EMITTER"):
                    pin_by_role["e"] = snet
            # MOSFET pins (SPICE order: D G S B)
            elif kind == "M":
                if pname in ("D", "DRN", "DRAIN"):
                    pin_by_role["d"] = snet
                elif pname in ("G", "GAT", "GATE"):
                    pin_by_role["g"] = snet
                elif pname in ("S", "SRC", "SOURCE"):
                    pin_by_role["s"] = snet
                elif pname in ("B", "BLK", "BULK", "SUB"):
                    pin_by_role["bulk"] = snet
            # Voltage-controlled switch pins (SPICE order: n+ n- nc+ nc- model)
            elif kind == "S":
                if pname in ("N+", "P+", "IN", "D", "1"):
                    pin_by_role["sw_p"] = snet
                elif pname in ("N-", "P-", "OUT", "S", "2"):
                    pin_by_role["sw_n"] = snet
                elif pname in ("NC+", "CTRL+", "CTRL", "G", "3"):
                    pin_by_role["ctrl_p"] = snet
                elif pname in ("NC-", "CTRL-", "4"):
                    pin_by_role["ctrl_n"] = snet

        if des.upper() in ("RLOAD", "RL", "R_LOAD", "ILOAD"):
            load_component = des

        component_map[des] = {
            "primitiveId": prim_id,
            "designator": des,
            "kind": kind,
            "value": raw_val,
            "manufacturerPart": mpn,
            "otherProperty": comp.get("otherProperty") or {},
            "nets": [n for n in pin_nets if n != "NC"],
            "pins": pins,
        }

        if kind in ("R", "C", "L"):
            if len(pin_nets) < 2:
                notes.append(f"跳过引脚不足 2 个的无源器件 {des}")
                continue
            ref_name = des
            if des.upper().startswith("FB"):
                # Ferrite bead modeled as small inductor (e.g. 1uH) if impedance specified in Ohm
                ref_name = f"L_{des}"
                val = "1u" if "ohm" in raw_val.lower() or "Ω" in raw_val else clean_eda_value(raw_val, kind="L")
                notes.append(f"磁珠 `{des}` ({raw_val}) 已建模为等效电感 `{ref_name} = {val}`")
            else:
                val = clean_eda_value(raw_val, kind=kind)
            spice_body.append(f"{ref_name} {pin_nets[0]} {pin_nets[1]} {val}")

        elif kind in ("V", "I"):
            if len(pin_nets) < 2:
                continue
            has_excitation_source = True
            driven_nets.add(pin_nets[0])
            spice_body.append(f"{des} {pin_nets[0]} {pin_nets[1]} {raw_val or 'DC 5'}")

        elif kind == "S":
            if len(pin_nets) >= 4:
                n1 = pin_by_role.get("sw_p", pin_nets[0])
                n2 = pin_by_role.get("sw_n", pin_nets[1])
                nc1 = pin_by_role.get("ctrl_p", pin_nets[2])
                nc2 = pin_by_role.get("ctrl_n", pin_nets[3])
                ref_s = des if des.upper().startswith("S") else f"S{des}"
                model_name = re.sub(r"\s+", "_", (raw_val or mpn or "SW_BUCK").strip())
                spice_body.append(f"{ref_s} {n1} {n2} {nc1} {nc2} {model_name}")
            else:
                notes.append(f"机械开关 `{des}` 引脚不足 4 脚（非受控开关），已跳过仿真")

        elif kind == "D":
            if len(pin_nets) < 2:
                continue
            ref_d = des if des.upper().startswith("D") else f"D_{des}"
            n_a = pin_by_role.get("anode", pin_nets[0])
            n_k = pin_by_role.get("cathode", pin_nets[1])
            default_d = "LED_RED" if des.upper().startswith("LED") else "1N4148"
            model_name = re.sub(r"\s+", "_", (raw_val or mpn or default_d).strip())
            spice_body.append(f"{ref_d} {n_a} {n_k} {model_name}")

        elif kind == "Q":
            if len(pin_nets) < 3:
                continue
            nc = pin_by_role.get("c", pin_nets[0])
            nb = pin_by_role.get("b", pin_nets[1])
            ne = pin_by_role.get("e", pin_nets[2])
            model_name = re.sub(r"\s+", "_", (raw_val or mpn or "2N3904").strip())
            spice_body.append(f"{des} {nc} {nb} {ne} {model_name}")

        elif kind == "M":
            if len(pin_nets) < 3:
                continue
            nd = pin_by_role.get("d", pin_nets[0])
            ng = pin_by_role.get("g", pin_nets[1])
            ns = pin_by_role.get("s", pin_nets[2])
            nb = pin_by_role.get("bulk", pin_nets[3] if len(pin_nets) >= 4 else ns)
            model_name = re.sub(r"\s+", "_", (raw_val or mpn or "2N7002").strip())
            spice_body.append(f"{des} {nd} {ng} {ns} {nb} {model_name}")

        elif kind == "X":
            ref_x = des if des.upper().startswith("X") else f"X{des}"
            model_name = re.sub(r"\s+", "_", (raw_val or mpn or "UNKNOWN_IC").strip())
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

    analysis_mode = _infer_analysis_mode(
        goal, raw_comps, explicit=explicit_analysis or topology.get("analysis_mode")
    )

    header = [f"* LCEDA Pro Schematic Topology: {doc_name}"]

    # Auto-inject DC supply voltage sources for detected power rails (if not already driven!)
    injected_rails: list[str] = []
    for rail_net, volts in power_rails.items():
        if rail_net not in driven_nets and rail_net not in (detected_in, detected_out, "0"):
            vname = f"Vpwr_{rail_net}"
            spice_body.insert(0, f"{vname} {rail_net} 0 DC {volts:g}")
            driven_nets.add(rail_net)
            injected_rails.append(f"{vname}={volts:g}V")
    if injected_rails:
        notes.append(f"检测到电源轨并自动注入直流供电：{', '.join(injected_rails)}")

    # Inject excitation source if the schematic had no SPICE V/I source
    if not has_excitation_source:
        if analysis_mode == "ac":
            spice_body.insert(0, f"Vin {detected_in} 0 AC 1")
            notes.append(f"原理图未含激励源，已自动在节点 `{detected_in}` 注入交流激励 `Vin {detected_in} 0 AC 1`")
        else:
            spice_body.insert(0, f"Vin {detected_in} 0 PULSE(0 5 10u 5u 5u 1m 2m)")
            notes.append(f"原理图未含瞬态激励源，已自动在节点 `{detected_in}` 注入阶跃激励源")

    analysis_cmd = topology.get("analysis_directive")
    if not analysis_cmd:
        if analysis_mode == "ac":
            analysis_cmd = ".ac dec 50 1 10meg"
        elif analysis_mode == "tran":
            analysis_cmd = ".tran 0.5u 3m uic"
        else:
            analysis_cmd = ".op"

    raw_spice = "\n".join(header + spice_body + [analysis_cmd, ".end"]) + "\n"

    # Run automatic SPICE model completion & verification (respecting explicit unresolved policy)
    model_res = resolve_and_complete_models(
        raw_spice,
        allow_generic_fallback=allow_generic_fallback,
        custom_lib_text=custom_lib_text,
        ignored_designators=ignored_designators,
    )
    notes.extend(model_res.get("notes", []))

    inferred_plan = infer_goal_plan(
        model_res["completed_netlist"],
        goal=goal,
        output_node=detected_out,
        input_node=detected_in,
    )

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
        "inferred_plan": inferred_plan,
        "notes": notes,
    }


def _parse_freq_hz(num_str: str, unit: str) -> float:
    val = float(num_str)
    u = unit.lower()
    if u.startswith("m"):
        return val * 1e6
    if u.startswith("k"):
        return val * 1e3
    return val


def infer_goal_plan(
    netlist: str,
    goal: str,
    output_node: str = "out",
    input_node: str | None = None,
) -> dict[str, Any]:
    """Deterministically infer spec_bounds, tunable_params, and objectives from a 1-sentence goal + netlist."""
    text = goal or ""
    spec_bounds: dict[str, dict[str, float]] = {}
    objectives: dict[str, dict[str, float]] = {}
    notes: list[str] = []

    # 1. Parse cutoff / bandwidth target (e.g. "截止频率 1 kHz", "f_3db 10kHz", "带宽 500kHz")
    m_fc = re.search(
        r"(?:截止频率|f_?-?3db|带宽|fc)[^\d]{0,16}(\d+(?:\.\d+)?)\s*(MHz|kHz|Hz)",
        text,
        re.IGNORECASE,
    )
    if m_fc:
        fc = _parse_freq_hz(m_fc.group(1), m_fc.group(2))
        spec_bounds["f_3db_hz"] = {"min": round(fc * 0.92, 2), "max": round(fc * 1.08, 2)}
        objectives["f_3db_hz"] = {"target": fc, "weight": 2.5}
        notes.append(f"推导目标截止频率 f_-3dB = {fc:g} Hz (±8% 规格窗口)")

    # 2. Parse gain target in dB (e.g. "增益 20 dB", "20dB")
    m_db = re.search(r"(?:增益|gain)[^\d]{0,12}(\d+(?:\.\d+)?)\s*dB", text, re.IGNORECASE)
    if m_db:
        g_db = float(m_db.group(1))
        spec_bounds["dc_gain_db"] = {"min": round(g_db - 0.6, 2), "max": round(g_db + 0.6, 2)}
        objectives["dc_gain_db"] = {"target": g_db, "weight": 3.0}
        notes.append(f"推导目标直流增益 = {g_db:g} dB (±0.6 dB)")

    # 3. Parse peaking / Butterworth flatness
    m_pk = re.search(r"(?:谐振峰|peaking)[^\d]{0,10}(\d+(?:\.\d+)?)\s*dB", text, re.IGNORECASE)
    if m_pk:
        pk = float(m_pk.group(1))
        spec_bounds["peaking_db"] = {"max": pk}
        objectives["peaking_db"] = {"max": pk, "weight": 2.0}
        notes.append(f"推导通带谐振峰上限 <= {pk} dB")
    elif "巴特沃斯" in text or "butterworth" in text.lower():
        spec_bounds["peaking_db"] = {"max": 0.4}
        objectives["peaking_db"] = {"max": 0.3, "weight": 2.0}
        notes.append("检测到巴特沃斯需求：谐振峰 <= 0.4 dB")

    # 4. Parse output ripple target (e.g. "纹波 < 30 mV", "纹波降至 25mV")
    m_rip = re.search(r"(?:纹波|ripple)[^\d]{0,14}(\d+(?:\.\d+)?)\s*(mV|V)", text, re.IGNORECASE)
    if m_rip:
        rip_mv = float(m_rip.group(1)) * (1000.0 if m_rip.group(2).lower() == "v" else 1.0)
        spec_bounds["ripple_mv"] = {"max": rip_mv}
        objectives["ripple_mv"] = {"max": round(rip_mv * 0.85, 2), "weight": 3.0}
        notes.append(f"推导输出纹波上限 <= {rip_mv:g} mV")

    # 5. Parse steady output voltage (e.g. "稳态电压 5V", "输出 3.3V", "12V转5V")
    m_vout = re.search(
        r"(?:稳态(?:输出)?电压|输出电压|转)[^\d]{0,10}(\d+(?:\.\d+)?)\s*V",
        text,
        re.IGNORECASE,
    )
    if m_vout:
        v_tgt = float(m_vout.group(1))
        spec_bounds["v_steady_mean_v"] = {"min": round(v_tgt * 0.95, 3), "max": round(v_tgt * 1.05, 3)}
        objectives["v_steady_mean_v"] = {"target": v_tgt, "weight": 1.5}
        notes.append(f"推导稳态电压目标 = {v_tgt:g} V (±5%)")

    # 6. Parse overshoot limit (e.g. "过冲 < 10%")
    m_ov = re.search(r"(?:过冲|overshoot)[^\d]{0,10}(\d+(?:\.\d+)?)\s*%", text, re.IGNORECASE)
    if m_ov:
        ov = float(m_ov.group(1))
        spec_bounds["overshoot_pct"] = {"max": ov}
        objectives["overshoot_pct"] = {"max": ov, "weight": 2.0}
        notes.append(f"推导过冲上限 <= {ov:g}%")

    # 7. Auto-select tunable passive R/C/L components from netlist (excluding parasitic/load parts by default)
    summary = parse_netlist(netlist)
    excluded = {"RLOAD", "RL", "R_LOAD", "RDCR", "RESR", "RBLEED"}
    tunable_params: list[dict[str, str]] = []
    for comp in summary.components:
        if comp.kind in ("R", "C", "L") and comp.name.upper() not in excluded:
            try:
                nom = parse_eng_value(comp.value.split()[0])
                if nom > 0:
                    tunable_params.append(
                        {
                            "name": comp.name,
                            "min": format_eng_value(nom * 0.1, sig_figs=3),
                            "max": format_eng_value(nom * 10.0, sig_figs=3),
                        }
                    )
            except ValueError:
                continue
        if len(tunable_params) >= 4:
            break

    # Fallback objective if user typed a generic goal with no explicit numbers
    if not objectives:
        is_tran = any(a.lower().startswith(".tran") for a in summary.analyses)
        if is_tran:
            objectives["ripple_mv"] = {"max": 30.0, "weight": 2.0}
            spec_bounds["ripple_mv"] = {"max": 30.0}
            notes.append("未检测到显式数值指标，默认按瞬态纹波 <= 30 mV 推导优化目标")
        else:
            objectives["f_3db_hz"] = {"target": 1000.0, "weight": 2.0}
            spec_bounds["f_3db_hz"] = {"min": 920.0, "max": 1080.0}
            notes.append("未检测到显式数值指标，默认按 -3dB 截止频率 1 kHz 推导优化目标")

    return {
        "output_node": output_node,
        "input_node": input_node,
        "spec_bounds": spec_bounds,
        "tunable_params": tunable_params,
        "objectives": objectives,
        "notes": notes,
    }
