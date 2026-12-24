"""嘉立创 EDA 专业版 (EasyEDA Pro) 原理图拓扑解析、目标推导与 SPICE 网表自动生成引擎."""

from __future__ import annotations

from collections import deque
import json
import math
import re
import zipfile
from pathlib import Path
from typing import Any

from spicepilot.spice.model_library import MODEL_LIBRARY, match_model_name, resolve_and_complete_models
from spicepilot.spice.parser import format_eng_value, parse_eng_value, parse_netlist

GROUND_NET_ALIASES = {"0", "GND", "AGND", "DGND", "PGND", "VSS", "VSS_GND", "EARTH", "COM"}
EXPLICIT_NC_ALIASES = {"NC", "N/C", "NO_CONNECT", "NOCONNECT", "DNC"}
POWER_RAIL_PATTERNS: list[tuple[re.Pattern[str], float]] = [
    (re.compile(r"^\+?24V(?:_.*)?$", re.IGNORECASE), 24.0),
    (re.compile(r"^\+?15V(?:_.*)?$", re.IGNORECASE), 15.0),
    (re.compile(r"^\+?12V(?:_.*)?$", re.IGNORECASE), 12.0),
    (re.compile(r"^\+?9V(?:_.*)?$", re.IGNORECASE), 9.0),
    (re.compile(r"^(?:\+?5V(?:_.*)?|VBUS(?:_.*)?|VCC_5V(?:_.*)?|VDD_5V(?:_.*)?)$", re.IGNORECASE), 5.0),
    (re.compile(r"^(?:\+?3V3|\+?3\.3V)(?:_.*)?$", re.IGNORECASE), 3.3),
    (re.compile(r"^(?:VCC|VDD|AVCC|AVDD|DVCC|DVDD|PVDD)_3(?:V3|\.3V)(?:_.*)?$", re.IGNORECASE), 3.3),
    (re.compile(r"^(?:\+?2V5|\+?2\.5V)(?:_.*)?$", re.IGNORECASE), 2.5),
    (re.compile(r"^(?:\+?1V8|\+?1\.8V)(?:_.*)?$", re.IGNORECASE), 1.8),
    (re.compile(r"^(?:VCC|VDD|AVCC|AVDD|DVCC|DVDD|PVDD)_1(?:V8|\.8V)(?:_.*)?$", re.IGNORECASE), 1.8),
    (re.compile(r"^(?:VCC|VDD|AVCC|AVDD|DVCC|DVDD|PVDD)_12V(?:_.*)?$", re.IGNORECASE), 12.0),
    (re.compile(r"^(?:VCC|VDD|AVCC|AVDD|DVCC|DVDD|PVDD)_24V(?:_.*)?$", re.IGNORECASE), 24.0),
    (re.compile(r"^-24V(?:_.*)?$", re.IGNORECASE), -24.0),
    (re.compile(r"^-15V(?:_.*)?$", re.IGNORECASE), -15.0),
    (re.compile(r"^-12V(?:_.*)?$", re.IGNORECASE), -12.0),
    (re.compile(r"^-9V(?:_.*)?$", re.IGNORECASE), -9.0),
    (re.compile(r"^-5V(?:_.*)?$", re.IGNORECASE), -5.0),
    (re.compile(r"^(?:-3V3|-3\.3V)(?:_.*)?$", re.IGNORECASE), -3.3),
    (re.compile(r"^(?:VBAT|V_BAT|BAT\+)(?:_.*)?$", re.IGNORECASE), 3.7),
    (re.compile(r"^(?:VREF|V_REF)(?:_.*)?$", re.IGNORECASE), 2.5),
    (re.compile(r"^(?:\+?(?:VCC|VDD|AVCC|AVDD|DVCC|DVDD|PVDD|VSYS))(?:_.*)?$", re.IGNORECASE), 5.0),
    (re.compile(r"^(?:VEE|AVSS|DVSS|-VCC|-VDD)(?:_.*)?$", re.IGNORECASE), -5.0),
]

_LIKELY_POWER_SANITIZED_RE = re.compile(
    r"^(?:pos|neg)?(?:vcc|vdd|vee|vss|avcc|avdd|dvcc|dvdd|pvdd|avss|dvss|vbat|v_bat|vbus|vsys|vref|v_ref|\d+v\d*)(?:_.*)?$",
    re.IGNORECASE,
)

# Designator prefixes that represent non-SPICE mechanical/connector symbols
_SKIP_PREFIXES = ("CN", "CON", "J", "P", "H", "MNT", "FID", "TP", "MK", "MH", "NT", "BT_HOLDER")

# Digital / MCU / memory IC patterns used when slicing analog/power subcircuits from large boards
_DIGITAL_IC_PATTERNS = re.compile(
    r"(?:STM32|GD32|ESP32|ESP8266|RP2040|ATMEGA|ATTINY|NRF5[12]|CH32|CH340|CP210|FT232|"
    r"MSP430|PIC1[68]|PIC32|LPC1[78]|SAMD21|TMS320|FPGA|CPLD|ICE40|W25Q|AT24C|CAT24|"
    r"74HC|74LVC|74AHC|SN74|CD40|MCU|MPU|CPU|SDRAM|SRAM|EEPROM|FLASH|LAN87|W5500)",
    re.IGNORECASE,
)

# European RKM notation: 4K7 -> 4.7k, 2R2 -> 2.2, 1M5 -> 1.5meg, 3u3 -> 3.3u, 1n5 -> 1.5n
_RKM_RE = re.compile(r"^(\d+)([RrKkMmUuNnPp])(\d+)$")

# Multi-unit Op-Amp pin classification patterns
_OPAMP_INP_RE = re.compile(
    r"^(?:(?P<u1>[1-4A-D])_?)?(?:IN|NONINV)(?P<u2>[1-4A-D])?\+$|"
    r"^\+(?:IN|NONINV)(?P<u3>[1-4A-D])?$|"
    r"^(?:(?P<u4>[1-4A-D])_?)?(?:INP|VP)(?P<u5>[1-4A-D])?$|"
    r"^(?P<u6>[1-4A-D])?\+$"
)
_OPAMP_INN_RE = re.compile(
    r"^(?:(?P<u1>[1-4A-D])_?)?(?:IN|INV)(?P<u2>[1-4A-D])?-$|"
    r"^-(?:IN|INV)(?P<u3>[1-4A-D])?$|"
    r"^(?:(?P<u4>[1-4A-D])_?)?(?:INN|VN)(?P<u5>[1-4A-D])?$|"
    r"^(?P<u6>[1-4A-D])?-$"
)
_OPAMP_OUT_RE = re.compile(
    r"^(?:(?P<u1>[1-4A-D])_?)?(?:OUT|VOUT|OUTPUT|VO)(?:_?(?P<u2>[1-4A-D]))?$"
)
_OPAMP_VPOS_NAMES = {"V+", "VCC", "VDD", "VCC+", "VS+", "+VS", "VPLUS", "VPWR", "VPOS", "+VCC", "+VDD", "AVCC", "AVDD"}
_OPAMP_VNEG_NAMES = {"V-", "VEE", "VSS", "VCC-", "VS-", "-VS", "VMINUS", "VNEG", "-VCC", "-VDD", "AVSS"}


def _sanitize_node(net: str | None) -> str:
    if not net:
        return "NC"
    raw = str(net).strip()
    if raw.upper() in GROUND_NET_ALIASES:
        return "0"
    prefix = ""
    body = raw
    if body.startswith("-"):
        prefix = "neg"
        body = body[1:].strip()
    elif body.startswith("+"):
        prefix = "pos"
        body = body[1:].strip()
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", body)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_").lower()
    if prefix:
        return f"{prefix}{cleaned}" if cleaned else f"{prefix}_unnamed"
    return cleaned or "n_unnamed"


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
    if re.match(r"^F\d+", d) or d.startswith("FUSE"):
        return "F"
    if d.startswith("SW") and re.match(r"^SW\d*", d):
        return "S"
    if d.startswith(("RV", "VR", "POT", "RT", "RN")):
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

    # 2. Standard number + suffix + optional unit (F, H, V, A, R)
    # Note: case-sensitive for F/f and M/m so standalone uppercase 'F' (e.g. '10F', '0.47F')
    # means Farads (no femto suffix), whereas lowercase 'f' or 'fF' means femto (1e-15).
    m = re.match(
        r"^([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*"
        r"([Mm][Ee][Gg]|[TtGgKkMmUuNnPp]|f(?=F?$|f?$))?"
        r"([FfHhVvAaRr])?$",
        core,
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


def _is_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _extract_xy_and_tokens(items: list[Any]) -> tuple[tuple[float, float] | None, list[str]]:
    """Extract the first consecutive numeric (x, y) coordinate pair and remaining string/scalar tokens."""
    xy: tuple[float, float] | None = None
    xy_idx: set[int] = set()
    for i in range(len(items) - 1):
        if _is_number(items[i]) and _is_number(items[i + 1]):
            xy = (float(items[i]), float(items[i + 1]))
            xy_idx = {i, i + 1}
            break
    tokens: list[str] = []
    for i, item in enumerate(items):
        if i in xy_idx or isinstance(item, (dict, list)) or item is None:
            continue
        if isinstance(item, str):
            s = item.strip()
            if s:
                tokens.append(s)
        elif _is_number(item) and xy is not None and i < min(xy_idx):
            # Single numeric pin number before (x, y) coordinates
            tokens.append(str(int(item) if float(item).is_integer() else item))
    return xy, tokens


def _extract_wire_segments(rec: list[Any]) -> tuple[list[tuple[tuple[float, float], tuple[float, float]]], str]:
    """Extract geometric line segments and optional explicit net name from an .esch WIRE record."""
    segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
    explicit_net = ""

    def _add_polyline(coords: list[float]) -> None:
        pts = [(float(coords[i]), float(coords[i + 1])) for i in range(0, len(coords) - 1, 2)]
        for a, b in zip(pts, pts[1:]):
            segments.append((a, b))

    def _consume_list(obj: list[Any]) -> None:
        if not obj:
            return
        if all(_is_number(x) for x in obj) and len(obj) >= 4:
            _add_polyline([float(x) for x in obj])
            return
        if all(isinstance(x, list) and len(x) == 2 and all(_is_number(v) for v in x) for x in obj) and len(obj) >= 2:
            pts = [(float(p[0]), float(p[1])) for p in obj]
            for a, b in zip(pts, pts[1:]):
                segments.append((a, b))
            return
        for sub in obj:
            if isinstance(sub, list):
                _consume_list(sub)

    flat_nums: list[float] = []
    for item in rec[2:]:
        if isinstance(item, list):
            _consume_list(item)
        elif isinstance(item, dict):
            if item.get("net"):
                explicit_net = str(item["net"]).strip()
            if isinstance(item.get("points"), list):
                _consume_list(item["points"])
        elif _is_number(item):
            flat_nums.append(float(item))
        elif isinstance(item, str) and item.strip() and not explicit_net:
            cand = item.strip()
            if not cand.startswith("#") and cand.lower() not in ("solid", "dashed", "wire"):
                explicit_net = cand

    if not segments and len(flat_nums) >= 4:
        _add_polyline(flat_nums)

    return segments, explicit_net


def _point_on_segment(
    pt: tuple[float, float],
    a: tuple[float, float],
    b: tuple[float, float],
    tol: float = 0.5,
) -> bool:
    px, py = pt
    ax, ay = a
    bx, by = b
    if px < min(ax, bx) - tol or px > max(ax, bx) + tol:
        return False
    if py < min(ay, by) - tol or py > max(ay, by) + tol:
        return False
    dx = bx - ax
    dy = by - ay
    seg_len = (dx * dx + dy * dy) ** 0.5
    if seg_len < 1e-9:
        return ((px - ax) ** 2 + (py - ay) ** 2) ** 0.5 <= tol
    dist = abs(dy * px - dx * py + bx * ay - by * ax) / seg_len
    return dist <= tol


def _parse_esym_pins(text: str) -> list[dict[str, Any]]:
    """Parse relative pin coordinates & names from an EasyEDA Pro SYMBOL/*.esym JSON-Lines file."""
    pins_map: dict[str, dict[str, Any]] = {}
    attrs: list[tuple[str, str, str]] = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or not line.startswith("["):
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if not isinstance(rec, list) or len(rec) < 2:
            continue
        rtype = str(rec[0]).strip().upper()
        if rtype == "PIN":
            pid = str(rec[1]).strip()
            dict_payload = next((x for x in rec[2:] if isinstance(x, dict)), None)
            if dict_payload is not None and _is_number(dict_payload.get("x")) and _is_number(dict_payload.get("y")):
                pins_map[pid] = {
                    "pinNumber": str(dict_payload.get("pinNumber") or dict_payload.get("number") or ""),
                    "pinName": str(dict_payload.get("pinName") or dict_payload.get("name") or ""),
                    "rx": float(dict_payload["x"]),
                    "ry": float(dict_payload["y"]),
                }
            else:
                # EasyEDA Pro native .esym PIN format: ["PIN", "e1", show, kind, x, y, length, rot, ...]
                # or compact ["PIN", "e1", "1", "IN+", x, y]
                nums = [float(x) for x in rec[2:] if _is_number(x)]
                strs = [str(x).strip() for x in rec[2:] if isinstance(x, str) and str(x).strip()]
                if len(rec) >= 6 and all(_is_number(rec[i]) for i in (2, 3, 4, 5)):
                    rx, ry = float(rec[4]), float(rec[5])
                elif len(nums) >= 2:
                    rx, ry = nums[0], nums[1]
                else:
                    continue
                pnum = strs[0] if len(strs) >= 1 else ""
                pname = strs[1] if len(strs) >= 2 else pnum
                pins_map[pid] = {"pinNumber": pnum, "pinName": pname, "rx": rx, "ry": ry}
        elif rtype == "ATTR":
            if len(rec) >= 5:
                attrs.append((str(rec[2]).strip(), str(rec[3]).strip(), str(rec[4]).strip() if rec[4] is not None else ""))
            elif len(rec) == 4:
                attrs.append((str(rec[1]).strip(), str(rec[2]).strip(), str(rec[3]).strip() if rec[3] is not None else ""))

    for parent_id, key, val in attrs:
        if parent_id not in pins_map:
            continue
        kl = key.lower()
        if kl in ("number", "pin number", "pinnumber"):
            pins_map[parent_id]["pinNumber"] = val
        elif kl in ("name", "pin name", "pinname"):
            pins_map[parent_id]["pinName"] = val

    out: list[dict[str, Any]] = []
    for idx, p in enumerate(pins_map.values(), start=1):
        pnum = p["pinNumber"] or str(idx)
        pname = p["pinName"] or pnum
        out.append({"pinNumber": pnum, "pinName": pname, "rx": p["rx"], "ry": p["ry"]})
    return out


def _transform_symbol_pin(
    rx: float,
    ry: float,
    cx: float,
    cy: float,
    rotation_deg: float = 0.0,
    mirror: int = 0,
) -> tuple[float, float]:
    """Transform a symbol-relative pin coordinate (rx, ry) into schematic world coordinates."""
    x_loc = -rx if mirror else rx
    y_loc = ry
    rad = math.radians(float(rotation_deg or 0.0))
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    if abs(cos_a) < 1e-12:
        cos_a = 0.0
    if abs(sin_a) < 1e-12:
        sin_a = 0.0
    wx = cx + (x_loc * cos_a - y_loc * sin_a)
    wy = cy + (x_loc * sin_a + y_loc * cos_a)
    return (round(wx, 3), round(wy, 3))


def _parse_esch_jsonl(
    text: str,
    document_name: str = "schematic.esch",
    symbol_pins: dict[str, list[dict[str, Any]]] | None = None,
    sheet_prefix: str = "",
) -> dict[str, Any]:
    """Parse native EasyEDA Pro plaintext JSON-Lines (.esch) schematic records into uniform topology."""
    components: dict[str, dict[str, Any]] = {}
    pins: dict[str, dict[str, Any]] = {}
    netflags: dict[str, dict[str, Any]] = {}
    wires: dict[str, dict[str, Any]] = {}
    attrs: list[tuple[str, str, str]] = []
    last_comp_id: str | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or not line.startswith("["):
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if not isinstance(rec, list) or len(rec) < 2:
            continue

        rtype = str(rec[0]).strip().upper()
        if rtype == "COMPONENT":
            comp_id = str(rec[1]).strip()
            last_comp_id = comp_id
            comp_rec: dict[str, Any] = {
                "primitiveId": comp_id,
                "designator": "",
                "name": "",
                "value": "",
                "manufacturerPart": "",
                "lcscPart": "",
                "deviceType": "",
                "otherProperty": {},
                "pins": [],
                "xy": None,
                "symbol_id": "",
                "rotation": 0.0,
                "mirror": 0,
            }
            for item in rec[2:]:
                if isinstance(item, dict):
                    for k, v in item.items():
                        kl = str(k).lower()
                        if kl in ("designator", "ref", "refdes"):
                            comp_rec["designator"] = str(v).strip()
                        elif kl == "value":
                            comp_rec["value"] = str(v).strip()
                        elif kl == "name":
                            comp_rec["name"] = str(v).strip()
                        elif kl in ("manufacturerpart", "manufacturer part", "mpn"):
                            comp_rec["manufacturerPart"] = str(v).strip()
                        elif kl in ("lcscpart", "lcsc part", "supplier part"):
                            comp_rec["lcscPart"] = str(v).strip()
                        elif kl in ("devicetype", "spiceprefix"):
                            comp_rec["deviceType"] = str(v).strip()
                        elif kl in ("symbol", "symbolid", "symbol_id", "uuid", "device"):
                            comp_rec["symbol_id"] = str(v).strip()
                        elif kl in ("rotation", "rot", "angle") and _is_number(v):
                            comp_rec["rotation"] = float(v)
                        elif kl == "mirror":
                            comp_rec["mirror"] = 1 if (v in (1, True, "1", "true", "Y")) else 0
                        elif kl == "otherproperty" and isinstance(v, dict):
                            comp_rec["otherProperty"].update(v)
                        elif kl == "pins" and isinstance(v, list):
                            comp_rec["pins"].extend(v)
                        else:
                            comp_rec["otherProperty"][str(k)] = v
            xy, tokens = _extract_xy_and_tokens(rec[2:])
            comp_rec["xy"] = xy
            nums_tail = [float(x) for x in rec[2:] if _is_number(x)]
            if len(nums_tail) >= 3 and comp_rec["rotation"] == 0.0:
                comp_rec["rotation"] = nums_tail[2]
            if len(nums_tail) >= 4 and comp_rec["mirror"] == 0:
                comp_rec["mirror"] = 1 if int(nums_tail[3]) != 0 else 0
            if tokens and not comp_rec["symbol_id"]:
                first_tok = tokens[0]
                if "." in first_tok or (symbol_pins and (first_tok in symbol_pins or Path(first_tok).stem in symbol_pins)):
                    comp_rec["symbol_id"] = first_tok
            # Heuristic fallback if symbol name is inline (e.g. ["COMPONENT", "e1", "R1", "10k", 100, 200])
            if tokens and not comp_rec["designator"]:
                if len(tokens) >= 2 and re.match(r"^[A-Za-z]{1,4}\d+[A-Za-z]?$", tokens[0]):
                    comp_rec["designator"] = tokens[0]
                    if not comp_rec["value"]:
                        comp_rec["value"] = tokens[1]
                elif len(tokens) == 1 and not re.match(r"^[0-9a-fA-F\-]{16,}$", tokens[0]):
                    comp_rec["name"] = comp_rec["name"] or tokens[0]
            components[comp_id] = comp_rec

        elif rtype == "PIN":
            pin_id = str(rec[1]).strip()
            dict_payload = next((x for x in rec[2:] if isinstance(x, dict)), None)
            if dict_payload is not None:
                parent_id = str(
                    dict_payload.get("parent")
                    or dict_payload.get("componentId")
                    or (rec[2] if len(rec) >= 3 and str(rec[2]) in components else last_comp_id)
                    or ""
                ).strip()
                px = dict_payload.get("x")
                py = dict_payload.get("y")
                xy = (float(px), float(py)) if _is_number(px) and _is_number(py) else None
                pins[pin_id] = {
                    "id": pin_id,
                    "parent_id": parent_id,
                    "pinNumber": str(dict_payload.get("pinNumber") or dict_payload.get("number") or ""),
                    "pinName": str(dict_payload.get("pinName") or dict_payload.get("name") or ""),
                    "net": str(dict_payload.get("net") or "").strip(),
                    "xy": xy,
                }
            else:
                if len(rec) >= 3 and str(rec[2]).strip() in components:
                    parent_id = str(rec[2]).strip()
                    rest = rec[3:]
                elif len(rec) >= 4 and str(rec[3]).strip() in components:
                    parent_id = str(rec[3]).strip()
                    rest = rec[4:]
                else:
                    parent_id = last_comp_id or ""
                    rest = rec[2:]
                # EasyEDA Pro native PIN record may begin with two enum flags before (x, y):
                # e.g. ["PIN", "e1", show_flag, type_flag, x, y, length, rotation, ...]
                if len(rest) >= 4 and all(_is_number(rest[i]) for i in (0, 1, 2, 3)):
                    xy = (float(rest[2]), float(rest[3]))
                    tokens = [str(x).strip() for x in rest[4:] if isinstance(x, str) and str(x).strip()]
                else:
                    xy, tokens = _extract_xy_and_tokens(rest)
                pin_num = tokens[0] if len(tokens) >= 1 else ""
                pin_name = tokens[1] if len(tokens) >= 2 else pin_num
                pin_net = tokens[2] if len(tokens) >= 3 else ""
                pins[pin_id] = {
                    "id": pin_id,
                    "parent_id": parent_id,
                    "pinNumber": pin_num,
                    "pinName": pin_name,
                    "net": pin_net,
                    "xy": xy,
                }

        elif rtype in ("NETFLAG", "NETPORT", "NETLABEL"):
            nf_id = str(rec[1]).strip()
            dict_payload = next((x for x in rec[2:] if isinstance(x, dict)), None)
            xy, tokens = _extract_xy_and_tokens(rec[2:])
            net_name = ""
            if dict_payload is not None:
                net_name = str(dict_payload.get("net") or dict_payload.get("name") or "").strip()
                if xy is None and _is_number(dict_payload.get("x")) and _is_number(dict_payload.get("y")):
                    xy = (float(dict_payload["x"]), float(dict_payload["y"]))
            if not net_name:
                for tok in tokens:
                    tl = tok.lower()
                    if tl in ("ground", "gnd_flag"):
                        net_name = "GND"
                        break
                    if tl not in ("power", "netport", "netflag", "netlabel", "flag", "in", "out", "bi"):
                        net_name = tok
                        break
            netflags[nf_id] = {"id": nf_id, "net": net_name, "xy": xy}

        elif rtype == "WIRE":
            wire_id = str(rec[1]).strip()
            segs, explicit_net = _extract_wire_segments(rec)
            wires[wire_id] = {"id": wire_id, "segments": segs, "net": explicit_net}

        elif rtype == "ATTR":
            if len(rec) >= 5:
                parent_id = str(rec[2]).strip()
                key = str(rec[3]).strip()
                val = str(rec[4]).strip() if rec[4] is not None else ""
                attrs.append((parent_id, key, val))
            elif len(rec) == 4:
                parent_id = str(rec[1]).strip()
                key = str(rec[2]).strip()
                val = str(rec[3]).strip() if rec[3] is not None else ""
                attrs.append((parent_id, key, val))

    # Apply ATTR records to components, pins, netflags, and wires
    for parent_id, key, val in attrs:
        kl = key.strip().lower()
        if parent_id in components:
            c = components[parent_id]
            c["otherProperty"][key] = val
            if kl in ("designator", "ref", "refdes"):
                c["designator"] = val
            elif kl == "value":
                c["value"] = val
            elif kl == "name":
                c["name"] = val
            elif kl in ("manufacturer part", "manufacturerpart", "mpn"):
                c["manufacturerPart"] = val
            elif kl in ("supplier part", "lcsc part", "lcscpart", "lcsc"):
                c["lcscPart"] = val
            elif kl in ("devicetype", "spiceprefix", "spice prefix"):
                c["deviceType"] = val
            elif kl in ("symbol", "symbolid", "device", "uuid") and not c["symbol_id"]:
                c["symbol_id"] = val
        elif parent_id in pins:
            p = pins[parent_id]
            if kl in ("number", "pin number", "pinnumber"):
                p["pinNumber"] = val
            elif kl in ("name", "pin name", "pinname"):
                p["pinName"] = val
            elif kl in ("net", "netname"):
                p["net"] = val
        elif parent_id in netflags:
            if kl in ("net", "name", "value", "netname"):
                netflags[parent_id]["net"] = val
        elif parent_id in wires:
            if kl in ("net", "name", "netname"):
                wires[parent_id]["net"] = val

    # Synthesize world-coordinate pins from SYMBOL/*.esym for components without inline PIN records
    if symbol_pins:
        comps_with_pins = {p.get("parent_id", "") for p in pins.values()}
        for comp_id, c in components.items():
            if comp_id in comps_with_pins or c["pins"] or c["xy"] is None:
                continue
            cand_keys = [
                c.get("symbol_id", ""),
                Path(c.get("symbol_id", "")).stem if c.get("symbol_id") else "",
                c.get("symbol_id", "").split(".")[0] if "." in c.get("symbol_id", "") else "",
                c.get("name", ""),
                c.get("deviceType", ""),
            ]
            matched_rel_pins: list[dict[str, Any]] | None = None
            for ck in cand_keys:
                if ck and ck in symbol_pins:
                    matched_rel_pins = symbol_pins[ck]
                    break
            if not matched_rel_pins:
                continue
            cx, cy = c["xy"]
            rot = float(c.get("rotation", 0.0))
            mir = int(c.get("mirror", 0))
            for idx_p, rp in enumerate(matched_rel_pins, start=1):
                wx, wy = _transform_symbol_pin(rp["rx"], rp["ry"], cx, cy, rotation_deg=rot, mirror=mir)
                synth_id = f"{comp_id}_esym_p{idx_p}"
                pins[synth_id] = {
                    "id": synth_id,
                    "parent_id": comp_id,
                    "pinNumber": rp["pinNumber"],
                    "pinName": rp["pinName"],
                    "net": "",
                    "xy": (wx, wy),
                }

    # Union-Find over quantized geometric points to resolve wire + netflag connectivity
    def _qpt(pt: tuple[float, float]) -> tuple[float, float]:
        return (round(pt[0], 2), round(pt[1], 2))

    uf_parent: dict[tuple[float, float], tuple[float, float]] = {}

    def _find(x: tuple[float, float]) -> tuple[float, float]:
        uf_parent.setdefault(x, x)
        while uf_parent[x] != x:
            uf_parent[x] = uf_parent[uf_parent[x]]
            x = uf_parent[x]
        return x

    def _union(a: tuple[float, float], b: tuple[float, float]) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            uf_parent[rb] = ra

    all_segments: list[tuple[tuple[float, float], tuple[float, float], str]] = []
    for w in wires.values():
        wnet = w.get("net", "")
        for a, b in w["segments"]:
            qa, qb = _qpt(a), _qpt(b)
            _union(qa, qb)
            all_segments.append((qa, qb, wnet))

    # Collect all pin & netflag points and snap T-junctions onto wire segments
    all_points: list[tuple[float, float]] = []
    for p in pins.values():
        if p["xy"] is not None:
            qp = _qpt(p["xy"])
            _find(qp)
            all_points.append(qp)
    for nf in netflags.values():
        if nf["xy"] is not None:
            qp = _qpt(nf["xy"])
            _find(qp)
            all_points.append(qp)

    for pt in all_points:
        for a, b, _wnet in all_segments:
            if _point_on_segment(pt, a, b):
                _union(pt, a)

    # Also merge intersecting/touching wire endpoints onto other wire segments (T-junctions between wires)
    wire_endpoints = list({pt for a, b, _ in all_segments for pt in (a, b)})
    for pt in wire_endpoints:
        for a, b, _wnet in all_segments:
            if pt != a and pt != b and _point_on_segment(pt, a, b):
                _union(pt, a)

    # Gather candidate net labels per connected geometric group
    root_labels: dict[tuple[float, float], list[str]] = {}
    for nf in netflags.values():
        if nf["xy"] is not None and nf.get("net"):
            root = _find(_qpt(nf["xy"]))
            root_labels.setdefault(root, []).append(nf["net"])
    for a, _b, wnet in all_segments:
        if wnet:
            root = _find(a)
            root_labels.setdefault(root, []).append(wnet)
    for p in pins.values():
        if p["xy"] is not None and p.get("net"):
            root = _find(_qpt(p["xy"]))
            root_labels.setdefault(root, []).append(p["net"])

    def _choose_net_label(labels: list[str]) -> str:
        # Prefer explicit ground, then power rail, then first explicit net name
        for lb in labels:
            if lb.strip().upper() in GROUND_NET_ALIASES:
                return lb.strip()
        for lb in labels:
            if any(pat.match(lb.strip()) for pat, _v in POWER_RAIL_PATTERNS):
                return lb.strip()
        return labels[0].strip()

    # Count pins per geometric root so unnamed multi-pin nets get deterministic names N$1, N$2, ...
    root_pin_count: dict[tuple[float, float], int] = {}
    for p in pins.values():
        if p["xy"] is not None:
            r = _find(_qpt(p["xy"]))
            root_pin_count[r] = root_pin_count.get(r, 0) + 1

    root_to_net: dict[tuple[float, float], str] = {}
    auto_idx = 1
    for root in sorted(uf_parent.keys()):
        r = _find(root)
        if r in root_to_net:
            continue
        if r in root_labels and root_labels[r]:
            root_to_net[r] = _choose_net_label(root_labels[r])
        elif root_pin_count.get(r, 0) >= 2:
            root_to_net[r] = f"{sheet_prefix}N${auto_idx}"
            auto_idx += 1

    # Attach pins to their parent components with resolved nets
    for p in pins.values():
        pid = p.get("parent_id", "")
        if pid not in components:
            continue
        resolved_net = p.get("net", "")
        if not resolved_net and p["xy"] is not None:
            resolved_net = root_to_net.get(_find(_qpt(p["xy"])), "")
        components[pid]["pins"].append(
            {
                "pinNumber": p["pinNumber"] or str(len(components[pid]["pins"]) + 1),
                "pinName": p["pinName"] or p["pinNumber"] or str(len(components[pid]["pins"]) + 1),
                "net": resolved_net,
            }
        )

    comp_list: list[dict[str, Any]] = []
    for c in components.values():
        if not c["designator"] and not c["pins"]:
            continue
        c.pop("xy", None)
        c.pop("symbol_id", None)
        c.pop("rotation", None)
        c.pop("mirror", None)
        if not c["designator"]:
            c["designator"] = c["primitiveId"]
        if not c["value"]:
            c["value"] = c["name"] or c["manufacturerPart"]
        comp_list.append(c)

    return {
        "source": "lceda_pro_esch",
        "document_name": document_name,
        "components": comp_list,
    }


def load_lceda_file(file_path: str | Path) -> dict[str, Any]:
    """Load LCEDA Pro schematic topology from JSON, native .esch JSON-Lines, or .epro archive."""
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"LCEDA schematic file not found: {path}")

    if path.suffix.lower() == ".epro" or zipfile.is_zipfile(path):
        with zipfile.ZipFile(path, "r") as zf:
            names = zf.namelist()
            # 1. Check exported JSON topology inside archive
            for cand in names:
                if cand.lower().endswith(".json"):
                    try:
                        data = json.loads(zf.read(cand).decode("utf-8", errors="replace"))
                        if isinstance(data, dict) and ("components" in data or "nets" in data):
                            data.setdefault("document_name", path.name)
                            return data
                    except Exception:
                        continue

            # 2. Parse SYMBOL/*.esym symbol pin libraries (for components referencing external .esym pins)
            symbol_pins: dict[str, list[dict[str, Any]]] = {}
            for sf in [n for n in names if n.lower().endswith(".esym") and not n.endswith("/")]:
                try:
                    sp = _parse_esym_pins(zf.read(sf).decode("utf-8", errors="replace"))
                    if sp:
                        symbol_pins[sf] = sp
                        symbol_pins[Path(sf).name] = sp
                        symbol_pins[Path(sf).stem] = sp
                except Exception:
                    continue

            # 2b. Parse DEVICE/*.edev mapping (device_uuid -> symbol_uuid) so .esch components resolve .esym pins
            for df in [n for n in names if n.lower().endswith(".edev") and not n.endswith("/")]:
                try:
                    dev_text = zf.read(df).decode("utf-8", errors="replace")
                    dev_keys: set[str] = {df, Path(df).name, Path(df).stem}
                    sym_refs: list[str] = []
                    stripped_dev = dev_text.lstrip()
                    if stripped_dev.startswith("{"):
                        d_obj = json.loads(stripped_dev)
                        if isinstance(d_obj, dict):
                            for k in ("uuid", "id", "deviceUuid", "device_id"):
                                if d_obj.get(k):
                                    dev_keys.add(str(d_obj[k]).strip())
                            for k in ("symbol", "symbolUuid", "symbol_id", "symbolId"):
                                if d_obj.get(k):
                                    sym_refs.append(str(d_obj[k]).strip())
                            attrs_obj = d_obj.get("attributes") or d_obj.get("attrs") or {}
                            if isinstance(attrs_obj, dict):
                                for k in ("Symbol", "symbol", "symbolUuid"):
                                    if attrs_obj.get(k):
                                        sym_refs.append(str(attrs_obj[k]).strip())
                    else:
                        for raw_dl in dev_text.splitlines():
                            dl = raw_dl.strip()
                            if not dl.startswith("["):
                                continue
                            rec = json.loads(dl)
                            if not isinstance(rec, list) or len(rec) < 2:
                                continue
                            rt = str(rec[0]).strip().upper()
                            if rt in ("HEAD", "DEVICE", "COMPONENT"):
                                for it in rec[1:]:
                                    if isinstance(it, dict):
                                        for k in ("uuid", "id", "deviceUuid"):
                                            if it.get(k):
                                                dev_keys.add(str(it[k]).strip())
                                        for k in ("symbol", "symbolUuid", "symbolId"):
                                            if it.get(k):
                                                sym_refs.append(str(it[k]).strip())
                            elif rt == "ATTR" and len(rec) >= 4:
                                ak = str(rec[-2]).strip().lower()
                                av = str(rec[-1]).strip()
                                if ak in ("symbol", "symboluuid", "symbol_id") and av:
                                    sym_refs.append(av)
                    for sref in sym_refs:
                        matched_sp = (
                            symbol_pins.get(sref)
                            or symbol_pins.get(Path(sref).name)
                            or symbol_pins.get(Path(sref).stem)
                        )
                        if matched_sp:
                            for dk in dev_keys:
                                symbol_pins.setdefault(dk, matched_sp)
                            break
                except Exception:
                    continue

            # 3. Parse native EasyEDA Pro SHEET/*/*.esch (or any *.esch) JSON-Lines schematic sheets
            esch_files = [n for n in names if n.lower().endswith(".esch") and not n.endswith("/")]
            # Prioritize SHEET/*/*.esch first
            esch_files.sort(key=lambda n: (0 if n.upper().startswith("SHEET/") else 1, n))
            if esch_files:
                merged_components: list[dict[str, Any]] = []
                parsed_sheets: list[str] = []
                multi_sheet = len(esch_files) > 1
                for sheet_idx, ef in enumerate(esch_files, start=1):
                    text = zf.read(ef).decode("utf-8", errors="replace")
                    spref = f"S{sheet_idx}_" if multi_sheet else ""
                    parsed = _parse_esch_jsonl(
                        text,
                        document_name=ef,
                        symbol_pins=symbol_pins or None,
                        sheet_prefix=spref,
                    )
                    if parsed.get("components"):
                        merged_components.extend(parsed["components"])
                        parsed_sheets.append(ef)
                if merged_components:
                    return {
                        "source": "lceda_pro_epro",
                        "document_name": path.name,
                        "sheets": parsed_sheets,
                        "components": merged_components,
                    }

        raise ValueError(
            f"Archive '{path.name}' does not contain a readable JSON or .esch topology. "
            "Use the SpicePilot LCEDA Pro (.eext) extension to capture schematic topology directly."
        )

    raw_text = path.read_text(encoding="utf-8", errors="replace")
    stripped = raw_text.lstrip()
    if path.suffix.lower() == ".esch" and not stripped.startswith("{"):
        return _parse_esch_jsonl(raw_text, document_name=path.name)

    raw = json.loads(raw_text)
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


def _is_power_rail_net(raw_net: str) -> bool:
    s = str(raw_net or "").strip()
    if not s:
        return False
    if s.upper() in GROUND_NET_ALIASES:
        return True
    return any(pat.match(s) for pat, _v in POWER_RAIL_PATTERNS)


def _is_digital_or_mcu_ic(comp: dict[str, Any]) -> bool:
    """Detect digital/MCU/memory ICs that should form boundary ports rather than enter analog BFS."""
    des = str(comp.get("designator") or "").strip().upper()
    kind = _infer_kind(des, str(comp.get("deviceType") or ""), str(comp.get("value") or ""))
    if kind != "X":
        return False
    pins = comp.get("pins") or []
    blob = " ".join(
        str(comp.get(k) or "") for k in ("designator", "name", "value", "manufacturerPart")
    )
    if _DIGITAL_IC_PATTERNS.search(blob):
        return True
    # High pin-count ICs (> 14 pins) without explicit op-amp/analog names are typically MCUs/digital ICs
    if len(pins) > 14 and not re.search(r"(?:OPAMP|LM358|LM324|TL07|NE553|OPA|INA|AD8|AD6|LTC)", blob, re.IGNORECASE):
        return True
    return False


def slice_subcircuit_topology(
    topology: dict[str, Any],
    selected_primitive_ids: list[str] | None = None,
    target_net: str | None = None,
    max_hops: int = 2,
) -> dict[str, Any]:
    """Extract a clean local analog/power subcircuit from a large multi-IC board schematic.

    Supports two modes:
    1. User box-selection (`selected_primitive_ids`): keeps exactly the selected components.
    2. Signal-net BFS (`target_net`, `max_hops`): expands hop-by-hop across non-power signal nets
       while stopping at digital/MCU ICs so the entire MCU is never dragged into analog simulation.

    Boundary nets shared between included and excluded components are tagged as `boundary_ports`
    so downstream `topology_to_spice()` treats them cleanly as input/load ports.
    """
    doc_name = str(topology.get("document_name") or topology.get("title") or "LCEDA_Schematic")
    raw_comps = _normalize_topology_components(topology)
    if not raw_comps:
        return {
            "ok": False,
            "error": "原理图拓扑中未检测到任何器件（components 为空）。",
            "components": [],
            "boundary_ports": [],
        }

    # Index components and their nets
    comp_entries: list[dict[str, Any]] = []
    net_to_indices: dict[str, list[int]] = {}
    snet_to_raw: dict[str, str] = {}
    power_snets: set[str] = set()

    for idx, comp in enumerate(raw_comps):
        prim_id = str(comp.get("primitiveId") or f"sim_{comp.get('designator') or idx}").strip()
        des = str(comp.get("designator") or "").strip()
        pins = comp.get("pins") or []
        comp_snets: set[str] = set()
        signal_snets: set[str] = set()
        for p in pins:
            raw_net = str(p.get("net") or "").strip()
            snet = _sanitize_node(raw_net)
            if snet in ("0", "NC"):
                continue
            comp_snets.add(snet)
            snet_to_raw.setdefault(snet, raw_net)
            if _is_power_rail_net(raw_net):
                power_snets.add(snet)
            else:
                signal_snets.add(snet)
            net_to_indices.setdefault(snet, [])
            if idx not in net_to_indices[snet]:
                net_to_indices[snet].append(idx)

        comp_entries.append(
            {
                "idx": idx,
                "comp": comp,
                "primitiveId": prim_id,
                "designator": des,
                "all_snets": comp_snets,
                "signal_snets": signal_snets,
                "is_digital": _is_digital_or_mcu_ic(comp),
            }
        )

    included_indices: set[int] = set()
    slice_mode = "selection"
    sanitized_target: str | None = _sanitize_node(target_net) if target_net else None
    notes: list[str] = []

    if selected_primitive_ids:
        sel_set = {str(x).strip() for x in selected_primitive_ids if str(x).strip()}
        sel_upper = {s.upper() for s in sel_set}
        for entry in comp_entries:
            if entry["primitiveId"] in sel_set or entry["designator"].upper() in sel_upper:
                included_indices.add(entry["idx"])
        notes.append(f"按框选图元提取局部子电路：命中 {len(included_indices)}/{len(raw_comps)} 个器件")
    elif sanitized_target and sanitized_target not in ("0", "NC"):
        slice_mode = "bfs_net"
        hops = max(1, int(max_hops))
        visited_nets: set[str] = {sanitized_target}
        frontier: deque[tuple[str, int]] = deque([(sanitized_target, 0)])

        while frontier:
            cur_net, depth = frontier.popleft()
            if depth >= hops:
                continue
            for c_idx in net_to_indices.get(cur_net, []):
                entry = comp_entries[c_idx]
                if entry["is_digital"]:
                    # Stop at MCU/digital IC boundary; do not drag digital IC into analog slice
                    continue
                if _is_skipped_designator(entry["designator"], str(entry["comp"].get("deviceType") or "")):
                    continue
                included_indices.add(c_idx)
                for nxt_net in entry["signal_snets"]:
                    if nxt_net not in visited_nets and nxt_net not in power_snets:
                        visited_nets.add(nxt_net)
                        frontier.append((nxt_net, depth + 1))

        notes.append(
            f"从目标网络 `{sanitized_target}` 执行 {hops} 跳信号拓扑扩展：提取 {len(included_indices)}/{len(raw_comps)} 个模拟/电源器件"
        )
    else:
        return {
            "ok": False,
            "error": "请提供 `selected_primitive_ids`（框选器件）或 `target_net`（目标网络）以切片局部子电路。",
            "components": [],
            "boundary_ports": [],
        }

    included_components = [comp_entries[i]["comp"] for i in sorted(included_indices)]
    excluded_entries = [e for e in comp_entries if e["idx"] not in included_indices]
    excluded_designators = [e["designator"] for e in excluded_entries if e["designator"]]

    # Identify boundary ports: signal nets shared between at least one included and one excluded component
    included_nets: dict[str, list[str]] = {}
    for i in sorted(included_indices):
        e = comp_entries[i]
        for snet in e["signal_snets"]:
            included_nets.setdefault(snet, []).append(e["designator"])

    boundary_ports: list[dict[str, Any]] = []
    for snet, inc_des_list in sorted(included_nets.items()):
        exc_touching = [e for e in excluded_entries if snet in e["all_snets"]]
        if not exc_touching:
            continue
        exc_des_list = [e["designator"] for e in exc_touching if e["designator"]]
        exc_ic_names = [
            f"{e['designator']}({e['comp'].get('value') or e['comp'].get('name') or 'IC'})"
            for e in exc_touching
            if e["is_digital"] or _infer_kind(e["designator"], str(e["comp"].get("deviceType") or ""), "") == "X"
        ]
        sn_low = snet.lower()
        if any(k in sn_low for k in ("in", "dac", "pwm", "tx", "sig", "src", "stim", "ctrl", "drv")):
            role = "input"
        elif any(k in sn_low for k in ("out", "adc", "sense", "fb", "rx", "load", "mon", "meas")):
            role = "output"
        else:
            role = "port"

        boundary_ports.append(
            {
                "net": snet,
                "raw_net": snet_to_raw.get(snet, snet),
                "included_components": inc_des_list,
                "excluded_components": exc_des_list,
                "excluded_ic_names": exc_ic_names,
                "suggested_role": role,
            }
        )

    if boundary_ports:
        port_desc = ", ".join(f"{bp['net']}({bp['suggested_role']})" for bp in boundary_ports)
        notes.append(f"识别到 {len(boundary_ports)} 个边界端口网络（已隔离外围/数字器件）：{port_desc}")

    inferred_out = topology.get("output_node")
    inferred_in = topology.get("input_node")
    if not inferred_out:
        if sanitized_target and sanitized_target in included_nets:
            inferred_out = sanitized_target
        else:
            out_bp = next((bp["net"] for bp in boundary_ports if bp["suggested_role"] == "output"), None)
            if out_bp:
                inferred_out = out_bp
    if not inferred_in:
        in_bp = next((bp["net"] for bp in boundary_ports if bp["suggested_role"] == "input" and bp["net"] != inferred_out), None)
        if in_bp:
            inferred_in = in_bp

    result: dict[str, Any] = {
        "ok": len(included_components) > 0,
        "document_name": f"{doc_name} [Sliced]",
        "source": topology.get("source", "lceda_pro_sliced"),
        "slice_mode": slice_mode,
        "target_net": sanitized_target,
        "max_hops": max_hops,
        "components": included_components,
        "excluded_designators": excluded_designators,
        "boundary_ports": boundary_ports,
        "boundary_port_nets": [bp["net"] for bp in boundary_ports],
        "stats": {
            "original_component_count": len(raw_comps),
            "sliced_component_count": len(included_components),
            "excluded_component_count": len(excluded_entries),
            "boundary_port_count": len(boundary_ports),
        },
        "notes": notes,
    }
    if inferred_out:
        result["output_node"] = inferred_out
    if inferred_in:
        result["input_node"] = inferred_in
    for passthrough in ("analysis_mode", "analysis_directive", "default_goal", "spec_bounds", "tunable_params", "objectives"):
        if passthrough in topology:
            result[passthrough] = topology[passthrough]
    return result


def _extract_subckt_ports(spice_text: str, subckt_name: str) -> list[str] | None:
    m = re.search(
        rf"(?im)^\s*\.subckt\s+{re.escape(subckt_name)}\s+(.+)$",
        spice_text,
    )
    if not m:
        return None
    ports = [tok for tok in m.group(1).strip().split() if "=" not in tok]
    return ports


def _resolve_5p_subckt(model_name: str, custom_lib_text: str = "") -> tuple[str | None, list[str] | None]:
    """Check if a 5-pin rail-aware Op-Amp subcircuit (`<MODEL>_5P`) is defined in MODEL_LIBRARY or custom_lib_text."""
    raw_u = model_name.strip().upper()
    candidates: list[str] = []
    if raw_u.endswith("_5P"):
        candidates.append(raw_u)
    else:
        candidates.append(f"{raw_u}_5P")
        canonical, _ = match_model_name(model_name, comp_kind="X", allow_generic_fallback=False)
        if canonical:
            cand_c = canonical if canonical.endswith("_5P") else f"{canonical}_5P"
            if cand_c not in candidates:
                candidates.append(cand_c)

    for cand in candidates:
        if custom_lib_text:
            ports = _extract_subckt_ports(custom_lib_text, cand)
            if ports and len(ports) == 5:
                return cand, ports
        if cand in MODEL_LIBRARY and MODEL_LIBRARY[cand].get("kind") == "subckt":
            ports = _extract_subckt_ports(MODEL_LIBRARY[cand].get("spice", ""), cand)
            if ports and len(ports) == 5:
                return cand, ports
    return None, None


def _format_5p_pin_order(
    ports: list[str] | None,
    inp: str,
    inn: str,
    vpos: str,
    vneg: str,
    out: str,
) -> list[str]:
    """Arrange 5-pin op-amp instance nets to match the target .subckt formal port order."""
    if ports and len(ports) == 5:
        p2 = ports[2].lower()
        if p2 in ("out", "vout", "vo", "output"):
            return [inp, inn, out, vpos, vneg]
    return [inp, inn, vpos, vneg, out]


def _classify_opamp_signal_pin(pname: str) -> tuple[str | None, str]:
    """Classify single- or multi-unit Op-Amp signal pin names (1IN+/2IN+/IN1+, 1IN-/2IN-/IN1-, 1OUT/2OUT/OUT1)."""
    m_p = _OPAMP_INP_RE.match(pname)
    if m_p:
        unit = next((g for g in m_p.groupdict().values() if g), "")
        return "inp", unit
    m_n = _OPAMP_INN_RE.match(pname)
    if m_n:
        unit = next((g for g in m_n.groupdict().values() if g), "")
        return "inn", unit
    m_o = _OPAMP_OUT_RE.match(pname)
    if m_o:
        unit = next((g for g in m_o.groupdict().values() if g), "")
        return "out", unit
    return None, ""


def _split_unit_designator(designator: str) -> tuple[str, str]:
    """Normalize EasyEDA Pro multi-unit IC designators (U1.1/U1.2, U1A/U1B) into (base, unit_suffix)."""
    d = str(designator or "").strip()
    m_dot = re.match(r"^([A-Za-z]+\d+)\.(\d+)$", d)
    if m_dot:
        return m_dot.group(1), m_dot.group(2)
    m_let = re.match(r"^((?:U|IC|X)\d+)([A-Da-d])$", d, re.IGNORECASE)
    if m_let:
        return m_let.group(1), m_let.group(2).upper()
    return d, ""


def _merge_multi_unit_components(raw_comps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pre-merge multi-unit IC symbols (e.g. dual op-amp U1A/U1B or duplicate U1 entries).

    Combines shared power rails (VCC/VDD/VEE/VSS/GND) from whichever unit carries them onto all
    units, assigns unique unit tags to each sub-unit's signal pins so generic IN+/IN-/OUT names
    never overwrite each other, and preserves per-unit primitiveIds for highlight/writeback.
    """
    groups: dict[str, list[tuple[int, dict[str, Any], str, str]]] = {}
    for idx, comp in enumerate(raw_comps):
        des = str(comp.get("designator") or "").strip()
        if not des:
            continue
        base, usuf = _split_unit_designator(des)
        val = str(comp.get("spiceValue") or comp.get("value") or comp.get("manufacturerPart") or comp.get("name") or "")
        kind = _infer_kind(base, str(comp.get("deviceType") or ""), val)
        if kind == "X":
            groups.setdefault(base.upper(), []).append((idx, comp, base, usuf))

    merge_indices: set[int] = set()
    merged_by_first_idx: dict[int, dict[str, Any]] = {}

    for _base_u, items in groups.items():
        if len(items) < 2:
            continue
        first_idx = items[0][0]
        base_des = items[0][2]
        merged_pins: list[dict[str, Any]] = []
        unit_meta: list[dict[str, Any]] = []
        merged_other: dict[str, Any] = {}
        val = ""
        mpn = ""
        name = ""
        lcsc = ""
        dev_type = ""

        for u_ord, (orig_idx, comp, _b, usuf) in enumerate(items, start=1):
            merge_indices.add(orig_idx)
            orig_des = str(comp.get("designator") or base_des).strip()
            unit_key = usuf or str(u_ord)
            unit_meta.append(
                {
                    "unit_key": unit_key,
                    "designator": orig_des,
                    "primitiveId": str(comp.get("primitiveId") or f"sim_{orig_des}_{u_ord}"),
                }
            )
            if not val:
                val = str(comp.get("spiceValue") or comp.get("value") or "").strip()
            if not mpn:
                mpn = str(comp.get("manufacturerPart") or "").strip()
            if not name:
                name = str(comp.get("name") or "").strip()
            if not lcsc:
                lcsc = str(comp.get("lcscPart") or "").strip()
            if not dev_type:
                dev_type = str(comp.get("deviceType") or "").strip()
            if isinstance(comp.get("otherProperty"), dict):
                merged_other.update(comp["otherProperty"])

            for p in comp.get("pins") or []:
                p_copy = dict(p)
                pname_u = str(p.get("pinName") or p.get("name") or p.get("pinNumber") or "").strip().upper()
                op_role, parsed_uk = _classify_opamp_signal_pin(pname_u)
                if op_role and not parsed_uk:
                    # Tag unnumbered unit signal pins (IN+/IN-/OUT) with this sub-unit's unique key
                    p_copy["_unit_key"] = unit_key
                p_copy["_source_primitiveId"] = str(comp.get("primitiveId") or "")
                p_copy["_source_designator"] = orig_des
                merged_pins.append(p_copy)

        merged_comp = dict(items[0][1])
        merged_comp["designator"] = base_des
        merged_comp["value"] = val or merged_comp.get("value") or ""
        merged_comp["manufacturerPart"] = mpn or merged_comp.get("manufacturerPart") or ""
        merged_comp["name"] = name or merged_comp.get("name") or ""
        if lcsc:
            merged_comp["lcscPart"] = lcsc
        if dev_type:
            merged_comp["deviceType"] = dev_type
        merged_comp["otherProperty"] = merged_other
        merged_comp["pins"] = merged_pins
        merged_comp["_merged_units"] = unit_meta
        merged_by_first_idx[first_idx] = merged_comp

    out: list[dict[str, Any]] = []
    for idx, comp in enumerate(raw_comps):
        if idx in merged_by_first_idx:
            out.append(merged_by_first_idx[idx])
        elif idx not in merge_indices:
            out.append(comp)
    return out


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
    raw_comps = _merge_multi_unit_components(raw_comps)

    notes: list[str] = []
    missing_pin_connections: list[dict[str, str]] = []
    topology_errors: list[str] = []
    component_map: dict[str, dict[str, Any]] = {}
    spice_to_designator: dict[str, str] = {}
    net_map: dict[str, list[str]] = {}
    all_nets: set[str] = set()
    power_rails: dict[str, float] = {}
    opamp_supply_nets: set[str] = set()
    driven_nets: set[str] = set()
    node_degree: dict[str, int] = {}
    resistor_edges: list[tuple[str, str, float]] = []
    single_supply_opamps: list[dict[str, Any]] = []
    has_excitation_source = False
    has_single_supply_opamp = False
    load_component: str | None = None

    spice_body: list[str] = []

    def _register_spice_ref(entry: dict[str, Any], des: str, spice_ref: str) -> None:
        entry["spice_ref"] = spice_ref
        component_map[des] = entry
        spice_to_designator[spice_ref] = des
        if spice_ref != des:
            component_map[spice_ref] = entry

    def _bump_degree(nets: list[str]) -> None:
        for n in nets:
            if n not in ("0", "NC"):
                node_degree[n] = node_degree.get(n, 0) + 1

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
        pin_by_num: dict[str, str] = {}
        pin_names_upper: list[str] = []
        opamp_units: dict[str, dict[str, str]] = {}

        for p_idx, p in enumerate(pins, start=1):
            pnum = str(p.get("pinNumber") or p.get("number") or "").strip()
            pname = str(p.get("pinName") or p.get("name") or pnum).strip().upper()
            pin_names_upper.append(pname)
            raw_net = str(p.get("net") or "").strip()
            if not raw_net:
                # P0-5: Distinguish missing/empty net from explicit NC; never merge missing pins onto shared 'NC'
                snet = f"__missing_{_sanitize_node(des)}_p{p_idx}"
                missing_pin_connections.append(
                    {
                        "designator": des,
                        "primitiveId": prim_id,
                        "pinNumber": pnum or str(p_idx),
                        "pinName": pname or pnum or str(p_idx),
                        "reason": "empty_net",
                    }
                )
            elif raw_net.upper() in EXPLICIT_NC_ALIASES:
                snet = "NC"
            else:
                snet = _sanitize_node(raw_net)
            pin_nets.append(snet)
            if pnum:
                pin_by_num[pnum] = snet
            is_unconnected = snet == "NC" or snet.startswith("__missing_")
            if snet != "0" and not is_unconnected:
                all_nets.add(snet)
                net_map.setdefault(snet, [])
                if des not in net_map[snet]:
                    net_map[snet].append(des)
                for pat, volt in POWER_RAIL_PATTERNS:
                    if pat.match(raw_net):
                        power_rails[snet] = volt
                        break

            # Supply rail pins checked FIRST so V+/V-/VCC/VDD/VEE/VSS never collide with signal pins
            if pname in _OPAMP_VPOS_NAMES:
                if not is_unconnected:
                    pin_by_role["vpos"] = snet
                    opamp_supply_nets.add(snet)
            elif pname in _OPAMP_VNEG_NAMES:
                if not is_unconnected:
                    pin_by_role["vneg"] = snet
                    if snet != "0":
                        opamp_supply_nets.add(snet)
                if pname == "VSS":
                    pin_by_role["gnd"] = snet if not is_unconnected else "0"
            elif pname in ("GND", "0"):
                pin_by_role["gnd"] = "0"
            elif pname in ("IN", "VIN", "INPUT"):
                if not is_unconnected:
                    pin_by_role["in"] = snet
            else:
                op_role, unit_key = _classify_opamp_signal_pin(pname)
                if op_role and not is_unconnected:
                    eff_ukey = str(p.get("_unit_key") or unit_key or "")
                    opamp_units.setdefault(eff_ukey, {})[op_role] = snet
                    if op_role not in pin_by_role:
                        pin_by_role[op_role] = snet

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

        comp_entry: dict[str, Any] = {
            "primitiveId": prim_id,
            "designator": des,
            "spice_ref": des,
            "kind": kind,
            "value": raw_val,
            "manufacturerPart": mpn,
            "lcscPart": str(comp.get("lcscPart") or (comp.get("otherProperty") or {}).get("Supplier Part") or ""),
            "otherProperty": comp.get("otherProperty") or {},
            "nets": [n for n in pin_nets if n != "NC" and not n.startswith("__missing_")],
            "pins": pins,
        }
        component_map[des] = comp_entry

        def _emit_pin(n: str, idx_p: int) -> str:
            if n.startswith("__missing_"):
                return f"unconn_{_sanitize_node(des)}_p{idx_p}"
            return n

        if kind == "F":
            if len(pin_nets) < 2:
                topology_errors.append(f"保险丝 `{des}` ({prim_id}) 引脚不足 2 个，无法构成完整支路")
                continue
            ref_f = f"R_{des}"
            p0, p1 = _emit_pin(pin_nets[0], 1), _emit_pin(pin_nets[1], 2)
            _register_spice_ref(comp_entry, des, ref_f)
            spice_body.append(f"{ref_f} {p0} {p1} 50m")
            resistor_edges.append((p0, p1, 0.05))
            _bump_degree([p0, p1])
            notes.append(f"保险丝 `{des}` ({raw_val or 'Fuse'}) 已建模为 50mΩ 导通等效电阻 `{ref_f}`")

        elif kind in ("R", "C", "L"):
            if len(pin_nets) < 2:
                topology_errors.append(f"无源器件 `{des}` ({prim_id}) 引脚不足 2 个，无法构成完整支路")
                notes.append(f"跳过引脚不足 2 个的无源器件 {des}")
                continue
            if any(pn.startswith("__missing_") or pn == "NC" for pn in pin_nets[:2]):
                topology_errors.append(f"无源器件 `{des}` ({prim_id}) 存在缺失/悬空网络引脚，已阻断自动优化与回写")
            des_u = des.upper()
            # 3-pin Potentiometer (RV/VR/POT): split into two 50% series resistors around wiper pin
            if kind == "R" and des_u.startswith(("RV", "VR", "POT")) and len(pin_nets) >= 3:
                val = clean_eda_value(raw_val, kind="R")
                try:
                    half_val = format_eng_value(parse_eng_value(val) * 0.5, sig_figs=4)
                except ValueError:
                    half_val = "5k"
                p0, p1, p2 = _emit_pin(pin_nets[0], 1), _emit_pin(pin_nets[1], 2), _emit_pin(pin_nets[2], 3)
                # Detect wiper if explicitly named (default pin 2 is wiper in standard 3-pin pots)
                wiper_idx = 1
                for wi, pn_nm in enumerate(pin_names_upper[:3]):
                    if pn_nm in ("W", "WIPER", "CW", "TAP"):
                        wiper_idx = wi
                        break
                others_p = [p for pi, p in enumerate((p0, p1, p2)) if pi != wiper_idx]
                w_net = (p0, p1, p2)[wiper_idx]
                ra, rb = f"R_{des}_a", f"R_{des}_b"
                _register_spice_ref(comp_entry, des, ra)
                spice_to_designator[rb] = des
                component_map[rb] = comp_entry
                spice_body.append(f"{ra} {others_p[0]} {w_net} {half_val}")
                spice_body.append(f"{rb} {w_net} {others_p[1]} {half_val}")
                try:
                    hv_num = parse_eng_value(half_val)
                    resistor_edges.append((others_p[0], w_net, hv_num))
                    resistor_edges.append((w_net, others_p[1], hv_num))
                except ValueError:
                    pass
                _bump_degree([others_p[0], w_net, others_p[1]])
                notes.append(f"3 脚电位器 `{des}` ({val}) 已按 50% 中心抽头拆分为 `{ra}` + `{rb}` (各 {half_val})")
            # Resistor Array (RN*, 4+ even pins): split into paired resistors
            elif kind == "R" and des_u.startswith("RN") and len(pin_nets) >= 4 and len(pin_nets) % 2 == 0:
                val = clean_eda_value(raw_val, kind="R")
                n_pairs = len(pin_nets) // 2
                for pair_i in range(n_pairs):
                    pa = _emit_pin(pin_nets[2 * pair_i], 2 * pair_i + 1)
                    pb = _emit_pin(pin_nets[2 * pair_i + 1], 2 * pair_i + 2)
                    r_sub = f"R_{des}_{pair_i + 1}"
                    if pair_i == 0:
                        _register_spice_ref(comp_entry, des, r_sub)
                    else:
                        spice_to_designator[r_sub] = des
                        component_map[r_sub] = comp_entry
                    spice_body.append(f"{r_sub} {pa} {pb} {val}")
                    _bump_degree([pa, pb])
                notes.append(f"排阻 `{des}` ({len(pin_nets)} 脚) 已拆分为 {n_pairs} 个独立电阻 ({val})")
            else:
                ref_name = des
                if des_u.startswith("FB"):
                    # Ferrite bead modeled as small inductor (e.g. 1uH) if impedance specified in Ohm
                    ref_name = f"L_{des}"
                    val = "1u" if "ohm" in raw_val.lower() or "Ω" in raw_val else clean_eda_value(raw_val, kind="L")
                    notes.append(f"磁珠 `{des}` ({raw_val}) 已建模为等效电感 `{ref_name} = {val}`")
                else:
                    val = clean_eda_value(raw_val, kind=kind)
                _register_spice_ref(comp_entry, des, ref_name)
                p0, p1 = _emit_pin(pin_nets[0], 1), _emit_pin(pin_nets[1], 2)
                spice_body.append(f"{ref_name} {p0} {p1} {val}")
                if kind == "R":
                    try:
                        resistor_edges.append((p0, p1, parse_eng_value(val)))
                    except ValueError:
                        pass
                _bump_degree([p0, p1])

        elif kind in ("V", "I"):
            if len(pin_nets) < 2:
                continue
            has_excitation_source = True
            driven_nets.add(pin_nets[0])
            _register_spice_ref(comp_entry, des, des)
            spice_body.append(f"{des} {pin_nets[0]} {pin_nets[1]} {raw_val or 'DC 5'}")
            _bump_degree(pin_nets[:2])

        elif kind == "S":
            if len(pin_nets) >= 4:
                n1 = pin_by_role.get("sw_p", pin_nets[0])
                n2 = pin_by_role.get("sw_n", pin_nets[1])
                nc1 = pin_by_role.get("ctrl_p", pin_nets[2])
                nc2 = pin_by_role.get("ctrl_n", pin_nets[3])
                ref_s = des if des.upper().startswith("S") else f"S{des}"
                model_name = re.sub(r"\s+", "_", (raw_val or mpn or "SW_BUCK").strip())
                _register_spice_ref(comp_entry, des, ref_s)
                spice_body.append(f"{ref_s} {n1} {n2} {nc1} {nc2} {model_name}")
                _bump_degree([n1, n2, nc1, nc2])
            else:
                notes.append(f"机械开关 `{des}` 引脚不足 4 脚（非受控开关），已跳过仿真")

        elif kind == "D":
            if len(pin_nets) < 2:
                continue
            ref_d = des if des.upper().startswith("D") else f"D_{des}"
            default_d = "LED_RED" if des.upper().startswith("LED") else "1N4148"
            model_name = re.sub(r"\s+", "_", (raw_val or mpn or default_d).strip())
            dual_tag = (raw_val + " " + mpn).upper()
            if len(pin_nets) == 3 and any(k in dual_tag for k in ("BAV99", "BAT54S", "BAT54C", "BAT54A", "BAV70", "BAW56")):
                p1, p2, p3 = _emit_pin(pin_nets[0], 1), _emit_pin(pin_nets[1], 2), _emit_pin(pin_nets[2], 3)
                d1_ref, d2_ref = f"{ref_d}_1", f"{ref_d}_2"
                _register_spice_ref(comp_entry, des, d1_ref)
                spice_to_designator[d2_ref] = des
                component_map[d2_ref] = comp_entry
                if any(k in dual_tag for k in ("BAT54C", "BAV70")):
                    # Common cathode on pin 3
                    spice_body.append(f"{d1_ref} {p1} {p3} {model_name}")
                    spice_body.append(f"{d2_ref} {p2} {p3} {model_name}")
                elif any(k in dual_tag for k in ("BAT54A", "BAW56")):
                    # Common anode on pin 3
                    spice_body.append(f"{d1_ref} {p3} {p1} {model_name}")
                    spice_body.append(f"{d2_ref} {p3} {p2} {model_name}")
                else:
                    # Series dual diode (BAV99 / BAT54S): pin1(A1)->pin3(mid)->pin2(K2)
                    spice_body.append(f"{d1_ref} {p1} {p3} {model_name}")
                    spice_body.append(f"{d2_ref} {p3} {p2} {model_name}")
                _bump_degree([p1, p2, p3])
                notes.append(f"3 脚双二极管 `{des}` ({model_name}) 已自动拆分为 `{d1_ref}` 与 `{d2_ref}`")
            else:
                n_a = pin_by_role.get("anode", pin_nets[0])
                n_k = pin_by_role.get("cathode", pin_nets[1])
                _register_spice_ref(comp_entry, des, ref_d)
                spice_body.append(f"{ref_d} {n_a} {n_k} {model_name}")
                _bump_degree([n_a, n_k])

        elif kind == "Q":
            if len(pin_nets) < 3:
                continue
            ref_q = des if des.upper().startswith("Q") else f"Q_{des}"
            nc = pin_by_role.get("c", pin_nets[0])
            nb = pin_by_role.get("b", pin_nets[1])
            ne = pin_by_role.get("e", pin_nets[2])
            model_name = re.sub(r"\s+", "_", (raw_val or mpn or "2N3904").strip())
            _register_spice_ref(comp_entry, des, ref_q)
            spice_body.append(f"{ref_q} {nc} {nb} {ne} {model_name}")
            _bump_degree([nc, nb, ne])

        elif kind == "M":
            if len(pin_nets) < 3:
                continue
            ref_m = des if des.upper().startswith("M") else f"M_{des}"
            # SOT-23 MOSFETs often carry numeric-only pin names 1/2/3 (standard JEDEC SOT-23: 1=G, 2=S, 3=D)
            if not {"d", "g", "s"}.issubset(pin_by_role) and {"1", "2", "3"}.issubset(pin_by_num):
                pkg_blob = (raw_val + " " + mpn + " " + str(comp.get("otherProperty") or "")).upper()
                all_numeric_names = all(pn in ("1", "2", "3", "4", "") for pn in pin_names_upper[:3])
                if all_numeric_names or any(k in pkg_blob for k in ("SOT-23", "SOT23", "2N7002", "AO340", "SI230", "BSS138", "IRLML")):
                    pin_by_role.setdefault("g", pin_by_num["1"])
                    pin_by_role.setdefault("s", pin_by_num["2"])
                    pin_by_role.setdefault("d", pin_by_num["3"])
                    notes.append(
                        f"MOSFET `{des}` ({raw_val or mpn}) 引脚为纯数字 1/2/3，已按标准 SOT-23 引脚序 (1=G, 2=S, 3=D) 映射；如使用 TO-220 (1=G,2=D,3=S) 请核对引脚名"
                    )
            nd = pin_by_role.get("d", pin_nets[0])
            ng = pin_by_role.get("g", pin_nets[1])
            ns = pin_by_role.get("s", pin_nets[2])
            nb = pin_by_role.get("bulk", pin_nets[3] if len(pin_nets) >= 4 else ns)
            model_name = re.sub(r"\s+", "_", (raw_val or mpn or "2N7002").strip())
            _register_spice_ref(comp_entry, des, ref_m)
            spice_body.append(f"{ref_m} {nd} {ng} {ns} {nb} {model_name}")
            _bump_degree([nd, ng, ns, nb])

        elif kind == "X":
            ref_x = des if des.upper().startswith("X") else f"X{des}"
            model_name = re.sub(r"\s+", "_", (raw_val or mpn or "UNKNOWN_IC").strip())

            # Collect complete Op-Amp units (supports both single-unit and multi-unit 1IN+/2IN+ or merged U1A/U1B symbols)
            complete_units = [
                (ukey, umap)
                for ukey, umap in sorted(opamp_units.items(), key=lambda kv: kv[0])
                if "inp" in umap and "inn" in umap and "out" in umap
            ]
            if not complete_units and "inp" in pin_by_role and "inn" in pin_by_role and "out" in pin_by_role:
                complete_units = [("", {"inp": pin_by_role["inp"], "inn": pin_by_role["inn"], "out": pin_by_role["out"]})]

            if complete_units:
                # Single-supply LCEDA op-amps commonly name their negative supply pin 'GND' (e.g. LM358 pin 4)
                if "vpos" in pin_by_role and "vneg" not in pin_by_role and "gnd" in pin_by_role:
                    pin_by_role["vneg"] = pin_by_role["gnd"]
                has_both_rails = (
                    "vpos" in pin_by_role
                    and "vneg" in pin_by_role
                    and pin_by_role["vpos"] != "NC"
                    and pin_by_role["vneg"] != "NC"
                )
                model_5p: str | None = None
                ports_5p: list[str] | None = None
                if has_both_rails:
                    model_5p, ports_5p = _resolve_5p_subckt(model_name, custom_lib_text=custom_lib_text)
                    if model_5p:
                        if pin_by_role["vneg"] == "0":
                            has_single_supply_opamp = True
                        notes.append(
                            f"运放 `{des}` 已连接正负电源轨 ({pin_by_role['vpos']}/{pin_by_role['vneg']})，自动启用 5 脚轨感知模型 `{model_5p}`"
                        )
                    else:
                        notes.append(
                            f"运放 `{des}` 检测到正负电源轨 ({pin_by_role['vpos']}/{pin_by_role['vneg']})，但未定义 `{model_name}_5P`，已优雅降级为 3 脚模型 `{model_name}`"
                        )

                merged_units_meta = comp.get("_merged_units") or []
                if merged_units_meta:
                    comp_entry["unit_primitive_ids"] = [m["primitiveId"] for m in merged_units_meta]
                    notes.append(
                        f"已归并多子件符号 `{des}`（共 {len(merged_units_meta)} 个子单元），共享供电轨并分配唯一 SPICE 实例名"
                    )

                for u_idx, (ukey, umap) in enumerate(complete_units):
                    inst_ref = ref_x if len(complete_units) == 1 else f"{ref_x}_{ukey or (u_idx + 1)}"
                    unit_entry = comp_entry
                    if u_idx < len(merged_units_meta):
                        um = merged_units_meta[u_idx]
                        unit_entry = dict(comp_entry)
                        unit_entry["primitiveId"] = um["primitiveId"]
                        unit_entry["designator"] = um["designator"]
                        unit_entry["spice_ref"] = inst_ref
                        if um["designator"] != des:
                            component_map[um["designator"]] = unit_entry
                    if u_idx == 0:
                        _register_spice_ref(comp_entry, des, inst_ref)
                        if unit_entry is not comp_entry:
                            component_map[inst_ref] = unit_entry
                            spice_to_designator[inst_ref] = unit_entry["designator"]
                    else:
                        spice_to_designator[inst_ref] = unit_entry["designator"]
                        component_map[inst_ref] = unit_entry
                    if model_5p:
                        if pin_by_role["vneg"] == "0":
                            single_supply_opamps.append(
                                {
                                    "ref": inst_ref,
                                    "model": model_5p,
                                    "inp": umap["inp"],
                                    "inn": umap["inn"],
                                    "out": umap["out"],
                                    "vpos": pin_by_role["vpos"],
                                }
                            )
                        ordered_5p = _format_5p_pin_order(
                            ports_5p,
                            umap["inp"],
                            umap["inn"],
                            pin_by_role["vpos"],
                            pin_by_role["vneg"],
                            umap["out"],
                        )
                        spice_body.append(f"{inst_ref} {' '.join(ordered_5p)} {model_5p}")
                        _bump_degree(ordered_5p)
                    else:
                        spice_body.append(f"{inst_ref} {umap['inp']} {umap['inn']} {umap['out']} {model_name}")
                        _bump_degree([umap["inp"], umap["inn"], umap["out"]])
            elif "in" in pin_by_role and "out" in pin_by_role:
                _register_spice_ref(comp_entry, des, ref_x)
                gnd_n = pin_by_role.get("gnd", "0")
                spice_body.append(f"{ref_x} {pin_by_role['in']} {gnd_n} {pin_by_role['out']} {model_name}")
                _bump_degree([pin_by_role["in"], gnd_n, pin_by_role["out"]])
            else:
                usable = [n for n in pin_nets if n != "NC" and not n.startswith("__missing_")][:3]
                if len(usable) >= 3:
                    _register_spice_ref(comp_entry, des, ref_x)
                    spice_body.append(f"{ref_x} {' '.join(usable)} {model_name}")
                    _bump_degree(usable)
                else:
                    notes.append(f"警告：器件 `{des}` ({raw_val or mpn}) 可用引脚不足 3 个且无法识别为标准无源器件，已跳过")

    # Leverage boundary_ports from slice_subcircuit_topology when picking input/output nodes
    boundary_ports = topology.get("boundary_ports") or []
    bp_out_cands = [
        _sanitize_node(bp["net"])
        for bp in boundary_ports
        if isinstance(bp, dict) and bp.get("net") and bp.get("suggested_role") == "output"
    ]
    bp_in_cands = [
        _sanitize_node(bp["net"])
        for bp in boundary_ports
        if isinstance(bp, dict) and bp.get("net") and bp.get("suggested_role") == "input"
    ]
    bp_any_cands = [
        _sanitize_node(bp["net"])
        for bp in boundary_ports
        if isinstance(bp, dict) and bp.get("net")
    ]

    def _is_likely_power_sanitized(net: str) -> bool:
        return (
            net in power_rails
            or net in opamp_supply_nets
            or bool(_LIKELY_POWER_SANITIZED_RE.match(net))
        )

    # Detect input and output nodes (NEVER pick a power rail or op-amp supply pin as AC/Tran input!)
    def _pick_net(override: str | None, preferred: list[str], exclude: set[str]) -> str:
        if override:
            return _sanitize_node(override)
        for cand in preferred:
            if cand in all_nets and cand not in exclude and not _is_likely_power_sanitized(cand):
                return cand
        for net in sorted(all_nets):
            if net not in exclude and not _is_likely_power_sanitized(net):
                return net
        for net in sorted(all_nets):
            if net not in exclude and net not in power_rails:
                return net
        return "out"

    detected_out = _pick_net(
        output_net or topology.get("output_node"),
        ["vout", "out", "vo", "v_out", "load", "vload"] + bp_out_cands + bp_any_cands,
        set(),
    )
    detected_in = _pick_net(
        input_net or topology.get("input_node"),
        ["vin", "in", "sig", "sig_in", "sw", "v_in"] + bp_in_cands + bp_any_cands,
        {detected_out},
    )

    analysis_mode = _infer_analysis_mode(
        goal, raw_comps, explicit=explicit_analysis or topology.get("analysis_mode")
    )

    header = [f"* LCEDA Pro Schematic Topology: {doc_name}"]

    # High-Z port termination on single-pin boundary ports (prevents floating-node errors after MCU slicing)
    for bp in boundary_ports:
        if not isinstance(bp, dict) or not bp.get("net"):
            continue
        bp_net = _sanitize_node(bp["net"])
        if bp_net not in ("0", "NC", detected_in) and bp_net in all_nets and node_degree.get(bp_net, 0) == 1:
            spice_body.append(f"Rport_{bp_net} {bp_net} 0 1meg")
            notes.append(f"已为隔离边界端口 `{bp_net}` 添加 1MΩ 高阻观测端接 `Rport_{bp_net}`")

    # Auto-inject DC supply voltage sources for detected power rails (if not already driven!)
    # Avoid shorting out a series fuse/bead by skipping downstream fused rails connected directly
    # through a low-ohm fuse (<= 0.5 ohm) to an upstream rail of the same nominal voltage.
    fused_downstream: set[str] = set()
    for ra, rb, rval in resistor_edges:
        if rval <= 0.5 and ra in power_rails and rb in power_rails and abs(power_rails[ra] - power_rails[rb]) < 1e-6:
            # Prefer keeping the shorter/base rail name as upstream supply source
            if len(rb) > len(ra):
                fused_downstream.add(rb)
            elif len(ra) > len(rb):
                fused_downstream.add(ra)

    injected_rails: list[str] = []
    for rail_net, volts in power_rails.items():
        if rail_net in fused_downstream:
            continue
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
            if has_single_supply_opamp:
                # Compute adaptive DC operating point bias so high-gain single-supply op-amps
                # stay centered inside their linear region instead of saturating the upper rail!
                v_bias = 0.15
                bias_reason = "0.15V 默认偏置"
                # Check if detected_in already has an external resistive bias divider from a power rail
                r_to_rail: list[tuple[float, float]] = []
                r_to_gnd: list[float] = []
                for ra, rb, rval in resistor_edges:
                    if rval <= 0:
                        continue
                    if ra == detected_in and rb in power_rails:
                        r_to_rail.append((rval, power_rails[rb]))
                    elif rb == detected_in and ra in power_rails:
                        r_to_rail.append((rval, power_rails[ra]))
                    elif (ra == detected_in and rb == "0") or (rb == detected_in and ra == "0"):
                        r_to_gnd.append(rval)
                if r_to_rail and r_to_gnd:
                    r_hi, v_rail = r_to_rail[0]
                    r_lo = r_to_gnd[0]
                    v_bias = round(v_rail * r_lo / (r_hi + r_lo), 4)
                    bias_reason = f"沿用外部分压虚地偏置 {v_bias:g}V"
                else:
                    # Estimate closed-loop DC gain across single-supply op-amp stages
                    max_est_gain = 1.0
                    min_v_avail = 3.5
                    for oa in single_supply_opamps:
                        vcc_v = float(power_rails.get(oa["vpos"], 5.0))
                        v_hi_headroom = 0.1 if "LMV" in oa["model"].upper() else 1.5
                        v_avail = max(0.8, vcc_v - v_hi_headroom)
                        min_v_avail = min(min_v_avail, v_avail)
                        if oa["inn"] == oa["out"]:
                            stage_gain = 1.0
                        else:
                            rf_vals = [
                                rv for (ra, rb, rv) in resistor_edges
                                if {ra, rb} == {oa["out"], oa["inn"]} and rv > 0
                            ]
                            rg_vals = [
                                rv for (ra, rb, rv) in resistor_edges
                                if {ra, rb} == {oa["inn"], "0"} and rv > 0
                            ]
                            if rf_vals and rg_vals:
                                stage_gain = 1.0 + (min(rf_vals) / min(rg_vals))
                            else:
                                stage_gain = 10.0
                        max_est_gain = max(max_est_gain, stage_gain)
                    # Aim Vout_dc near 45% of available linear headroom (plus ~2mV Vos compensation)
                    v_target_out = 0.45 * min_v_avail
                    v_bias = min(0.15, max(0.004, round((v_target_out / max_est_gain) + 0.002, 4)))
                    bias_reason = f"按估算闭环增益 {max_est_gain:.1f}x 自适应计算 {v_bias:g}V 线性工作点偏置"

                spice_body.insert(0, f"Vin {detected_in} 0 DC {v_bias:g} AC 1")
                notes.append(
                    f"检测到单电源 5 脚轨感知运放，已在节点 `{detected_in}` 自动注入交流激励 `Vin {detected_in} 0 DC {v_bias:g} AC 1`（{bias_reason}，避免 0V 截止或高增益顶轨饱和）"
                )
            else:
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

    if missing_pin_connections:
        sample = ", ".join(f"{m['designator']}.{m['pinName']}(pin {m['pinNumber']})" for m in missing_pin_connections[:6])
        msg = f"检测到 {len(missing_pin_connections)} 个引脚缺失网络名（{sample}），可能存在采集遗漏或未连线，已停止自动优化与原理图回写。"
        if msg not in topology_errors:
            topology_errors.append(msg)
        notes.append(msg)

    topology_valid = len(missing_pin_connections) == 0 and len(topology_errors) == 0
    overall_ok = bool(model_res["ok"]) and topology_valid

    return {
        "ok": overall_ok,
        "topology_valid": topology_valid,
        "can_auto_optimize": overall_ok,
        "can_writeback": overall_ok,
        "missing_pin_connections": missing_pin_connections,
        "topology_errors": topology_errors,
        "document_name": doc_name,
        "spice_netlist": model_res["completed_netlist"],
        "detected_analysis": analysis_mode,
        "analysis_directive": analysis_cmd,
        "input_node": detected_in,
        "output_node": detected_out,
        "load_component": load_component,
        "power_rails": power_rails,
        "boundary_ports": boundary_ports,
        "component_map": component_map,
        "spice_to_designator": spice_to_designator,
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


def _detect_comparator(op_str: str) -> str:
    """Classify comparator phrase into 'min', 'max', or 'target'."""
    s = (op_str or "").strip().lower()
    if any(k in s for k in ("不低于", "至少", "大于", "以上", ">=", "≥", ">")):
        return "min"
    if any(k in s for k in ("不高于", "不超过", "小于", "以下", "低于", "压低至", "降至", "<=", "≤", "<")):
        return "max"
    return "target"


def infer_goal_plan(
    netlist: str,
    goal: str,
    output_node: str = "out",
    input_node: str | None = None,
) -> dict[str, Any]:
    """Deterministically infer spec_bounds, tunable_params, and objectives from a 1-sentence goal + netlist.

    Analysis-scoped & unified parser guarantees:
    - Respects explicit ±% / ±dB / ±V tolerances and explicit numeric ranges.
    - Respects one-sided bounds (e.g. '带宽不低于 100 kHz' -> {'min': 100000.0} only).
    - Isolates AC-only vs Tran-only metrics so AC circuits never hallucinate transient voltage specs
      (e.g. '5V 单电源' is never misparsed as v_steady_mean_v).
    - Supports center_freq_hz, bandwidth_hz, notch_freq_hz, phase_margin_deg, thd_pct,
      undershoot_pct, and settling_time_us in addition to core metrics.
    - Reports explicit_metrics, default_assumptions, unrecognized_clauses, and needs_user_confirmation.
    """
    text = goal or ""
    summary = parse_netlist(netlist)
    has_ac = any(a.lower().startswith(".ac") for a in summary.analyses)
    has_tran = any(a.lower().startswith(".tran") for a in summary.analyses)
    is_pure_ac = has_ac and not has_tran
    is_pure_tran = has_tran and not has_ac

    spec_bounds: dict[str, dict[str, float]] = {}
    objectives: dict[str, dict[str, float]] = {}
    explicit_metrics: list[str] = []
    default_assumptions: list[str] = []
    notes: list[str] = []
    matched_spans: list[tuple[int, int]] = []

    is_bandpass_ctx = bool(re.search(r"带通|bandpass|中心频率", text, re.IGNORECASE))

    # 1a. Parse bandpass center frequency (中心频率 / f0) and notch frequency (陷波频率)
    if not is_pure_tran:
        m_cf = re.search(
            r"(?:中心频率|center[_\s]*freq|谐振频率|f0)([^\d]{0,16})(\d+(?:\.\d+)?)\s*(MHz|kHz|Hz)"
            r"(?:\s*(?:±|\+/-)\s*(\d+(?:\.\d+)?)\s*%)?",
            text,
            re.IGNORECASE,
        )
        if m_cf:
            matched_spans.append(m_cf.span())
            cf = _parse_freq_hz(m_cf.group(2), m_cf.group(3))
            tol_frac = (float(m_cf.group(4)) / 100.0) if m_cf.group(4) else 0.08
            if not m_cf.group(4):
                default_assumptions.append(f"中心频率未注明容差，默认按 ±8%（{round(cf*0.92,2)}~{round(cf*1.08,2)} Hz）验收")
            explicit_metrics.append("center_freq_hz")
            spec_bounds["center_freq_hz"] = {"min": round(cf * (1.0 - tol_frac), 2), "max": round(cf * (1.0 + tol_frac), 2)}
            objectives["center_freq_hz"] = {"target": cf, "weight": 2.5}
            notes.append(f"推导带通中心频率目标 center_freq_hz = {cf:g} Hz (±{tol_frac*100:g}%)")

        m_nf = re.search(
            r"(?:陷波频率|阻带中心|notch[_\s]*freq)([^\d]{0,16})(\d+(?:\.\d+)?)\s*(MHz|kHz|Hz)"
            r"(?:\s*(?:±|\+/-)\s*(\d+(?:\.\d+)?)\s*%)?",
            text,
            re.IGNORECASE,
        )
        if m_nf:
            matched_spans.append(m_nf.span())
            nf = _parse_freq_hz(m_nf.group(2), m_nf.group(3))
            tol_frac = (float(m_nf.group(4)) / 100.0) if m_nf.group(4) else 0.05
            explicit_metrics.append("notch_freq_hz")
            spec_bounds["notch_freq_hz"] = {"min": round(nf * (1.0 - tol_frac), 2), "max": round(nf * (1.0 + tol_frac), 2)}
            objectives["notch_freq_hz"] = {"target": nf, "weight": 2.5}
            notes.append(f"推导陷波频率目标 notch_freq_hz = {nf:g} Hz (±{tol_frac*100:g}%)")

        # 1b. If bandpass context, bind '带宽' to bandwidth_hz instead of f_3db_hz
        if is_bandpass_ctx:
            m_bw = re.search(
                r"(?:通带宽度|带宽|bandwidth|bw)([^\d]{0,16})(\d+(?:\.\d+)?)\s*(MHz|kHz|Hz)"
                r"(?:\s*(?:±|\+/-)\s*(\d+(?:\.\d+)?)\s*%)?",
                text,
                re.IGNORECASE,
            )
            if m_bw:
                matched_spans.append(m_bw.span())
                op_bw = _detect_comparator(m_bw.group(1))
                bw = _parse_freq_hz(m_bw.group(2), m_bw.group(3))
                tol_bw_s = m_bw.group(4)
                explicit_metrics.append("bandwidth_hz")
                if op_bw == "min":
                    spec_bounds["bandwidth_hz"] = {"min": round(bw, 2)}
                    objectives["bandwidth_hz"] = {"min": round(bw, 2), "weight": 2.0}
                elif op_bw == "max":
                    spec_bounds["bandwidth_hz"] = {"max": round(bw, 2)}
                    objectives["bandwidth_hz"] = {"max": round(bw, 2), "weight": 2.0}
                else:
                    tol_frac = (float(tol_bw_s) / 100.0) if tol_bw_s else 0.10
                    if not tol_bw_s:
                        default_assumptions.append(f"通带宽度未注明容差，默认按 ±10%（{round(bw*0.9,2)}~{round(bw*1.1,2)} Hz）验收")
                    spec_bounds["bandwidth_hz"] = {"min": round(bw * (1.0 - tol_frac), 2), "max": round(bw * (1.0 + tol_frac), 2)}
                    objectives["bandwidth_hz"] = {"target": bw, "weight": 2.0}
                notes.append(f"推导带通宽度目标 bandwidth_hz = {bw:g} Hz")

        # 1c. Parse cutoff / bandwidth target or one-sided bound (with optional explicit ±X% tolerance!)
        fc_kw = r"(?:截止频率|f_?-?3db|fc)" if is_bandpass_ctx else r"(?:截止频率|f_?-?3db|带宽|fc)"
        m_fc = re.search(
            fc_kw
            + r"([^\d]{0,18})(\d+(?:\.\d+)?)\s*(MHz|kHz|Hz)"
            + r"(?:\s*(?:±|\+/-)\s*(\d+(?:\.\d+)?)\s*%)?",
            text,
            re.IGNORECASE,
        )
        if m_fc:
            matched_spans.append(m_fc.span())
            op_kind = _detect_comparator(m_fc.group(1))
            fc = _parse_freq_hz(m_fc.group(2), m_fc.group(3))
            tol_pct_s = m_fc.group(4)
            explicit_metrics.append("f_3db_hz")
            if op_kind == "min":
                spec_bounds["f_3db_hz"] = {"min": round(fc, 2)}
                objectives["f_3db_hz"] = {"min": round(fc, 2), "weight": 2.5}
                notes.append(f"推导单边带宽/截止频率下限 f_-3dB >= {fc:g} Hz")
            elif op_kind == "max":
                spec_bounds["f_3db_hz"] = {"max": round(fc, 2)}
                objectives["f_3db_hz"] = {"max": round(fc, 2), "weight": 2.5}
                notes.append(f"推导单边截止频率上限 f_-3dB <= {fc:g} Hz")
            else:
                tail_fc = text[m_fc.end() : m_fc.end() + 36]
                m_fc_rng = re.search(
                    r"(\d+(?:\.\d+)?)\s*(MHz|kHz|Hz)?\s*[~～\-–至]\s*(\d+(?:\.\d+)?)\s*(MHz|kHz|Hz)",
                    tail_fc,
                    re.IGNORECASE,
                )
                if m_fc_rng and not tol_pct_s:
                    matched_spans.append((m_fc.end() + m_fc_rng.start(), m_fc.end() + m_fc_rng.end()))
                    u2 = m_fc_rng.group(4)
                    u1 = m_fc_rng.group(2) or u2
                    f_lo = _parse_freq_hz(m_fc_rng.group(1), u1)
                    f_hi = _parse_freq_hz(m_fc_rng.group(3), u2)
                    if f_hi > f_lo:
                        spec_bounds["f_3db_hz"] = {"min": round(f_lo, 2), "max": round(f_hi, 2)}
                        objectives["f_3db_hz"] = {"target": fc, "weight": 2.5}
                        notes.append(f"推导目标截止频率 f_-3dB = {fc:g} Hz（显式范围 {f_lo:g}~{f_hi:g} Hz）")
                    else:
                        spec_bounds["f_3db_hz"] = {"min": round(fc * 0.92, 2), "max": round(fc * 1.08, 2)}
                        objectives["f_3db_hz"] = {"target": fc, "weight": 2.5}
                else:
                    tol_frac = (float(tol_pct_s) / 100.0) if tol_pct_s else 0.08
                    if not tol_pct_s:
                        default_assumptions.append(f"截止频率未注明容差，默认按 ±8%（{round(fc*0.92,2)}~{round(fc*1.08,2)} Hz）验收")
                    spec_bounds["f_3db_hz"] = {"min": round(fc * (1.0 - tol_frac), 2), "max": round(fc * (1.0 + tol_frac), 2)}
                    objectives["f_3db_hz"] = {"target": fc, "weight": 2.5}
                    notes.append(f"推导目标截止频率 f_-3dB = {fc:g} Hz (±{tol_frac*100:g}% 规格窗口)")

        # 1d. Phase margin (相位裕度 >= X°)
        m_pm = re.search(
            r"(?:相位裕度|phase\s*margin|\bpm\b)([^\d]{0,14})(\d+(?:\.\d+)?)\s*(?:°|度|deg)?",
            text,
            re.IGNORECASE,
        )
        if m_pm:
            matched_spans.append(m_pm.span())
            pm = float(m_pm.group(2))
            explicit_metrics.append("phase_margin_deg")
            spec_bounds["phase_margin_deg"] = {"min": pm}
            objectives["phase_margin_deg"] = {"min": pm, "weight": 2.5}
            notes.append(f"推导相位裕度下限 phase_margin_deg >= {pm:g}°")

        # 2. Parse peaking / Butterworth flatness BEFORE standalone signed dB fallback
        m_pk = re.search(r"(?:谐振峰|peaking)([^\d]{0,12})(\d+(?:\.\d+)?)\s*dB", text, re.IGNORECASE)
        if m_pk:
            matched_spans.append(m_pk.span())
            pk = float(m_pk.group(2))
            explicit_metrics.append("peaking_db")
            spec_bounds["peaking_db"] = {"max": pk}
            objectives["peaking_db"] = {"max": pk, "weight": 2.0}
            notes.append(f"推导通带谐振峰上限 <= {pk} dB")
        elif "巴特沃斯" in text or "butterworth" in text.lower():
            explicit_metrics.append("peaking_db")
            spec_bounds["peaking_db"] = {"max": 0.4}
            objectives["peaking_db"] = {"max": 0.3, "weight": 2.0}
            default_assumptions.append("检测到巴特沃斯需求，默认按谐振峰 <= 0.4 dB 验收")
            notes.append("检测到巴特沃斯需求：谐振峰 <= 0.4 dB")

        # 3. Parse signed gain target / one-sided bound in dB (with optional explicit ±X dB tolerance!)
        m_db = re.search(
            r"(?:直流增益|增益|gain|衰减)([^\d+-]{0,14})([+-]?\d+(?:\.\d+)?)\s*dB"
            r"(?:\s*(?:±|\+/-)\s*(\d+(?:\.\d+)?)\s*dB)?",
            text,
            re.IGNORECASE,
        )
        op_db_str = ""
        tol_db_s: str | None = None
        if m_db:
            matched_spans.append(m_db.span())
            op_db_str = m_db.group(1)
            g_db_val = float(m_db.group(2))
            tol_db_s = m_db.group(3)
        else:
            g_db_val = None  # type: ignore[assignment]
            for cand in re.finditer(
                r"(?<![A-Za-z0-9_])([+-]\d+(?:\.\d+)?)\s*dB(?:\s*(?:±|\+/-)\s*(\d+(?:\.\d+)?)\s*dB)?",
                text,
                re.IGNORECASE,
            ):
                if m_pk and m_pk.start() <= cand.start() <= m_pk.end():
                    continue
                prefix_ctx = text[max(0, cand.start() - 8) : cand.start()].lower()
                suffix_ctx = text[cand.end() : cand.end() + 8].lower()
                if "f" in prefix_ctx[-2:] or "截止" in prefix_ctx or "截止" in suffix_ctx:
                    continue
                matched_spans.append(cand.span())
                g_db_val = float(cand.group(1))
                tol_db_s = cand.group(2)
                break

        if g_db_val is not None:
            explicit_metrics.append("dc_gain_db")
            op_kind_g = _detect_comparator(op_db_str)
            if op_kind_g == "min" and not tol_db_s:
                spec_bounds["dc_gain_db"] = {"min": round(g_db_val, 3)}
                objectives["dc_gain_db"] = {"min": round(g_db_val, 3), "weight": 3.0}
                notes.append(f"推导单边增益下限 >= {g_db_val:g} dB")
            elif op_kind_g == "max" and not tol_db_s:
                spec_bounds["dc_gain_db"] = {"max": round(g_db_val, 3)}
                objectives["dc_gain_db"] = {"max": round(g_db_val, 3), "weight": 3.0}
                notes.append(f"推导单边增益上限 <= {g_db_val:g} dB")
            else:
                tail_db = text[m_db.end() : m_db.end() + 28] if m_db else ""
                m_db_rng = re.search(
                    r"([+-]?\d+(?:\.\d+)?)\s*(?:dB)?\s*[~～\-–至]\s*([+-]?\d+(?:\.\d+)?)\s*dB",
                    tail_db,
                    re.IGNORECASE,
                )
                if m_db and m_db_rng and not tol_db_s:
                    matched_spans.append((m_db.end() + m_db_rng.start(), m_db.end() + m_db_rng.end()))
                    g_lo, g_hi = float(m_db_rng.group(1)), float(m_db_rng.group(2))
                    spec_bounds["dc_gain_db"] = {"min": round(min(g_lo, g_hi), 3), "max": round(max(g_lo, g_hi), 3)}
                    objectives["dc_gain_db"] = {"target": g_db_val, "weight": 3.0}
                    notes.append(f"推导目标直流增益 = {g_db_val:g} dB（显式范围 {g_lo:g}~{g_hi:g} dB）")
                else:
                    tol_db = float(tol_db_s) if tol_db_s else 0.6
                    if not tol_db_s:
                        default_assumptions.append(f"增益未注明容差，默认按 ±0.6 dB（{round(g_db_val-0.6,2)}~{round(g_db_val+0.6,2)} dB）验收")
                    spec_bounds["dc_gain_db"] = {"min": round(g_db_val - tol_db, 3), "max": round(g_db_val + tol_db, 3)}
                    objectives["dc_gain_db"] = {"target": g_db_val, "weight": 3.0}
                    notes.append(f"推导目标直流增益 = {g_db_val:g} dB (±{tol_db:g} dB)")

    # 4..6 Transient / waveform metrics (always parse explicit ripple/overshoot/undershoot/THD/settling;
    # guard ambiguous '输出 ... V' against supply-rail context like '输出在 5V 单电源下工作' on AC circuits!)
    # 4. Output ripple target (e.g. "纹波 < 30 mV", "纹波 ≤20 mV")
    m_rip = re.search(r"(?:纹波|ripple)[^\d]{0,14}(\d+(?:\.\d+)?)\s*(mV|V)", text, re.IGNORECASE)
    if m_rip:
        matched_spans.append(m_rip.span())
        rip_mv = float(m_rip.group(1)) * (1000.0 if m_rip.group(2).lower() == "v" else 1.0)
        explicit_metrics.append("ripple_mv")
        spec_bounds["ripple_mv"] = {"max": rip_mv}
        objectives["ripple_mv"] = {"max": round(rip_mv * 0.85, 2), "weight": 3.0}
        notes.append(f"推导输出纹波上限 <= {rip_mv:g} mV")

    # 5. Steady output voltage (exclude supply descriptions like '输出在 5V 单电源下工作' / '5V 供电')
    has_tran_hint_in_text = bool(
        re.search(r"(?:纹波|ripple|稳态|buck|boost|ldo|稳压|转\s*\d|过冲|下冲)", text, re.IGNORECASE)
    )
    if (not is_pure_ac) or has_tran_hint_in_text or not explicit_metrics:
        for m_vout in re.finditer(
            r"(?:稳态(?:输出)?电压|输出电压|输出|转)([^\d]{0,10})(\d+(?:\.\d+)?)\s*V(?![a-zA-Z])"
            r"(?:\s*(?:±|\+/-)\s*(\d+(?:\.\d+)?)\s*(%|mV|V))?",
            text,
            re.IGNORECASE,
        ):
            mid_ctx = m_vout.group(1) or ""
            after_ctx = text[m_vout.end() : m_vout.end() + 12]
            if "在" in mid_ctx or re.match(r"^\s*(?:单电源|双电源|电源|供电|输入|母线|轨|下工作)", after_ctx):
                continue
            matched_spans.append(m_vout.span())
            v_tgt = float(m_vout.group(2))
            tol_v_num = m_vout.group(3)
            tol_v_unit = (m_vout.group(4) or "").lower()
            explicit_metrics.append("v_steady_mean_v")
            if tol_v_num:
                if tol_v_unit == "%":
                    dv = v_tgt * (float(tol_v_num) / 100.0)
                elif tol_v_unit == "mv":
                    dv = float(tol_v_num) / 1000.0
                else:
                    dv = float(tol_v_num)
            else:
                dv = v_tgt * 0.05
                default_assumptions.append(f"输出电压未注明容差，默认按 ±5%（{round(v_tgt-dv,3)}~{round(v_tgt+dv,3)} V）验收")
            spec_bounds["v_steady_mean_v"] = {"min": round(v_tgt - dv, 3), "max": round(v_tgt + dv, 3)}
            objectives["v_steady_mean_v"] = {"target": v_tgt, "weight": 1.5}
            notes.append(f"推导稳态电压目标 = {v_tgt:g} V (±{round(dv, 3):g} V)")
            break

    # 6a. Overshoot limit
    m_ov = re.search(r"(?:过冲|overshoot)[^\d]{0,10}(\d+(?:\.\d+)?)\s*%", text, re.IGNORECASE)
    if m_ov:
        matched_spans.append(m_ov.span())
        ov = float(m_ov.group(1))
        explicit_metrics.append("overshoot_pct")
        spec_bounds["overshoot_pct"] = {"max": ov}
        objectives["overshoot_pct"] = {"max": ov, "weight": 2.0}
        notes.append(f"推导过冲上限 <= {ov:g}%")

    # 6b. Undershoot limit
    m_un = re.search(r"(?:下冲|undershoot)[^\d]{0,10}(\d+(?:\.\d+)?)\s*%", text, re.IGNORECASE)
    if m_un:
        matched_spans.append(m_un.span())
        un = float(m_un.group(1))
        explicit_metrics.append("undershoot_pct")
        spec_bounds["undershoot_pct"] = {"max": un}
        objectives["undershoot_pct"] = {"max": un, "weight": 2.0}
        notes.append(f"推导下冲上限 <= {un:g}%")

    # 6c. Total Harmonic Distortion (THD) limit
    m_thd = re.search(r"(?:总谐波失真|谐波失真|\bTHD\b)[^\d]{0,12}(\d+(?:\.\d+)?)\s*%", text, re.IGNORECASE)
    if m_thd:
        matched_spans.append(m_thd.span())
        thd_max = float(m_thd.group(1))
        explicit_metrics.append("thd_pct")
        spec_bounds["thd_pct"] = {"max": thd_max}
        objectives["thd_pct"] = {"max": thd_max, "weight": 2.5}
        notes.append(f"推导总谐波失真上限 thd_pct <= {thd_max:g}%")

    # 6d. Settling time limit
    m_st = re.search(
        r"(?:建立时间|稳定时间|settling(?:\s*time)?)[^\d]{0,12}(\d+(?:\.\d+)?)\s*(ms|us|µs|μs|ns|s)\b",
        text,
        re.IGNORECASE,
    )
    if m_st:
        matched_spans.append(m_st.span())
        st_val = float(m_st.group(1))
        st_u = m_st.group(2).lower().replace("µ", "u").replace("μ", "u")
        st_us = st_val * {"s": 1e6, "ms": 1e3, "us": 1.0, "ns": 1e-3}.get(st_u, 1.0)
        explicit_metrics.append("settling_time_us")
        spec_bounds["settling_time_us"] = {"max": round(st_us, 3)}
        objectives["settling_time_us"] = {"max": round(st_us, 3), "weight": 2.0}
        notes.append(f"推导建立时间上限 settling_time_us <= {st_us:g} us")

    # Detect clauses with numbers/units that were NOT matched by any rule (transparency for user!)
    unrecognized_clauses: list[str] = []
    pos = 0
    for clause in re.split(r"[，,。；;\n]+", text):
        c_strip = clause.strip()
        idx = text.find(c_strip, pos)
        if idx >= 0:
            c_end = idx + len(c_strip)
            pos = c_end
            covered = any(not (c_end <= s0 or idx >= s1) for s0, s1 in matched_spans)
            is_builtin_temp_clause = bool(re.search(r"温度.*°C|-?\d+\s*°C\s*[~～\-–至]\s*\d+\s*°C", c_strip, re.IGNORECASE))
            is_supply_desc_clause = bool(re.search(r"\d+(?:\.\d+)?\s*V\s*(?:单电源|双电源|电源|供电)", c_strip, re.IGNORECASE))
            if (
                not covered
                and not is_builtin_temp_clause
                and not is_supply_desc_clause
                and re.search(r"\d+\s*(?:Hz|kHz|MHz|dB|mV|V|mA|A|%|Ω|ohm|°C|ms|us|ns)", c_strip, re.IGNORECASE)
            ):
                unrecognized_clauses.append(c_strip)

    # 7. Auto-select tunable passive R/C/L components from netlist (excluding parasitic/load parts by default)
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

    # Only fall back to default objective when user gave a generic goal with NO unrecognized numeric clauses!
    needs_user_confirmation = False
    if not objectives:
        if unrecognized_clauses:
            needs_user_confirmation = True
            notes.append(
                f"未能将条款 {unrecognized_clauses} 映射为当前仿真模式下的可测指标，请用户确认或补充规格约束（未静默套用无关默认目标）"
            )
        elif has_tran and not has_ac:
            objectives["ripple_mv"] = {"max": 30.0, "weight": 2.0}
            spec_bounds["ripple_mv"] = {"max": 30.0}
            default_assumptions.append("未检测到显式数值指标，默认按瞬态纹波 <= 30 mV 推导优化目标")
            notes.append("未检测到显式数值指标，默认按瞬态纹波 <= 30 mV 推导优化目标")
        else:
            objectives["f_3db_hz"] = {"target": 1000.0, "weight": 2.0}
            spec_bounds["f_3db_hz"] = {"min": 920.0, "max": 1080.0}
            default_assumptions.append("未检测到显式数值指标，默认按 -3dB 截止频率 1 kHz (±8%) 推导优化目标")
            notes.append("未检测到显式数值指标，默认按 -3dB 截止频率 1 kHz 推导优化目标")

    return {
        "output_node": output_node,
        "input_node": input_node,
        "spec_bounds": spec_bounds,
        "tunable_params": tunable_params,
        "objectives": objectives,
        "explicit_metrics": list(dict.fromkeys(explicit_metrics)),
        "default_assumptions": default_assumptions,
        "unrecognized_clauses": unrecognized_clauses,
        "needs_user_confirmation": needs_user_confirmation,
        "notes": notes,
    }


def resolve_effective_spec(
    goal: str,
    netlist: str,
    output_node: str = "out",
    input_node: str | None = None,
    preset_spec_bounds: dict[str, dict[str, float]] | None = None,
    preset_objectives: dict[str, dict[str, float]] | None = None,
    preset_tunable_params: list[dict[str, Any]] | None = None,
    explicit_goal_override: bool = False,
) -> dict[str, Any]:
    """Single source of truth for effective acceptance spec_bounds & optimization objectives across CLI, API, Panel, and Export.

    When `explicit_goal_override=True` (user supplied a custom `--goal` or edited the goal input),
    every explicit constraint parsed from `goal` OVERRIDES conflicting keys in `preset_spec_bounds`
    and `preset_objectives`, while independent non-conflicting preset constraints are preserved.
    """
    inferred = infer_goal_plan(netlist, goal, output_node=output_node, input_node=input_node)
    explicit_keys = set(inferred.get("explicit_metrics") or [])

    eff_bounds: dict[str, dict[str, float]] = {
        k: dict(v) for k, v in (preset_spec_bounds or {}).items()
    }
    eff_objs: dict[str, dict[str, float]] = {
        k: dict(v) for k, v in (preset_objectives or {}).items()
    }

    if explicit_goal_override and explicit_keys:
        for mk in explicit_keys:
            if mk in inferred["spec_bounds"]:
                eff_bounds[mk] = dict(inferred["spec_bounds"][mk])
            if mk in inferred["objectives"]:
                eff_objs[mk] = dict(inferred["objectives"][mk])
    else:
        if not eff_bounds:
            eff_bounds = {k: dict(v) for k, v in inferred["spec_bounds"].items()}
        if not eff_objs:
            eff_objs = {k: dict(v) for k, v in inferred["objectives"].items()}

    eff_tunable = list(preset_tunable_params) if preset_tunable_params else list(inferred["tunable_params"])

    return {
        "goal": goal,
        "output_node": output_node,
        "input_node": input_node,
        "spec_bounds": eff_bounds,
        "objectives": eff_objs,
        "tunable_params": eff_tunable,
        "explicit_goal_override": bool(explicit_goal_override and explicit_keys),
        "explicit_metrics": sorted(explicit_keys),
        "default_assumptions": inferred.get("default_assumptions") or [],
        "unrecognized_clauses": inferred.get("unrecognized_clauses") or [],
        "notes": inferred.get("notes") or [],
    }
