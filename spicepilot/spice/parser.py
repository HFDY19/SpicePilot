"""SPICE netlist parser, syntax validator, value updater, and E24/E96 standard series matcher."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

# Standard E24 (5%) & E96 (1%) preferred component mantissas
E24_SERIES = [
    1.0, 1.1, 1.2, 1.3, 1.5, 1.6, 1.8, 2.0, 2.2, 2.4, 2.7, 3.0,
    3.3, 3.6, 3.9, 4.3, 4.7, 5.1, 5.6, 6.2, 6.8, 7.5, 8.2, 9.1,
]

E96_SERIES = [
    1.00, 1.02, 1.05, 1.07, 1.10, 1.13, 1.15, 1.18, 1.21, 1.24, 1.27, 1.30,
    1.33, 1.37, 1.40, 1.43, 1.47, 1.50, 1.54, 1.58, 1.62, 1.65, 1.69, 1.74,
    1.78, 1.82, 1.87, 1.91, 1.96, 2.00, 2.05, 2.10, 2.15, 2.21, 2.26, 2.32,
    2.37, 2.43, 2.49, 2.55, 2.61, 2.67, 2.74, 2.80, 2.87, 2.94, 3.01, 3.09,
    3.16, 3.24, 3.32, 3.40, 3.48, 3.57, 3.65, 3.74, 3.83, 3.92, 4.02, 4.12,
    4.22, 4.32, 4.42, 4.53, 4.64, 4.75, 4.87, 4.99, 5.11, 5.23, 5.36, 5.49,
    5.62, 5.76, 5.90, 6.04, 6.19, 6.34, 6.49, 6.65, 6.81, 6.98, 7.15, 7.32,
    7.50, 7.68, 7.87, 8.06, 8.25, 8.45, 8.66, 8.87, 9.09, 9.31, 9.53, 9.76,
]

E12_SERIES = [1.0, 1.2, 1.5, 1.8, 2.2, 2.7, 3.3, 3.9, 4.7, 5.6, 6.8, 8.2]

SPICE_SUFFIXES: dict[str, float] = {
    "t": 1e12,
    "g": 1e9,
    "meg": 1e6,
    "x": 1e6,
    "k": 1e3,
    "m": 1e-3,
    "u": 1e-6,
    "n": 1e-9,
    "p": 1e-12,
    "f": 1e-15,
}

# European RKM notation: 4K7 -> 4700, 2R2 -> 2.2, 3u3 -> 3.3e-6, 1M5 -> 1.5e6, 2m2 -> 2.2e-3
_RKM_RE = re.compile(
    r"^\s*([+-]?\d+)([RrKkMmUuNnPpFfGgTt])(\d+)\s*(?:ohms?|Ω|ω|Ω|Hz|hz|[FfHhVvAa])?\s*$"
)

_RKM_SCALES: dict[str, float] = {
    "T": 1e12,
    "t": 1e12,
    "G": 1e9,
    "g": 1e9,
    "M": 1e6,
    "K": 1e3,
    "k": 1e3,
    "R": 1.0,
    "r": 1.0,
    "F": 1.0,
    "m": 1e-3,
    "U": 1e-6,
    "u": 1e-6,
    "N": 1e-9,
    "n": 1e-9,
    "P": 1e-12,
    "p": 1e-12,
    "f": 1e-15,
}

_ENG_RE = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([a-zA-ZΩωΩ]*)\s*$"
)


def parse_eng_value(raw: str | float | int) -> float:
    """Parse a SPICE/EDA engineering string into float.

    Supports standard SPICE suffixes ('4.7k', '100n', '2.2meg', '10f'), case-aware units
    ('10F' -> 10.0 Farads vs '10f' -> 1e-14 femto; '1MΩ'/'1MOhm'/'1MHz' -> 1e6),
    Unicode micro/ohm symbols ('22µF', '10kΩ'), and European RKM notation ('4K7', '2R2', '3u3').
    """
    if isinstance(raw, (int, float)):
        return float(raw)
    s = str(raw).strip().replace("µ", "u").replace("μ", "u")

    # 1. European RKM notation (e.g. 4K7 -> 4700.0, 2R2 -> 2.2, 3u3 -> 3.3e-6, 1M5 -> 1.5e6)
    rkm = _RKM_RE.match(s)
    if rkm:
        int_part, letter, frac_part = rkm.group(1), rkm.group(2), rkm.group(3)
        num = float(f"{int_part}.{frac_part}")
        return num * _RKM_SCALES[letter]

    # 2. Standard number + optional engineering prefix + optional unit
    m = _ENG_RE.match(s)
    if not m:
        raise ValueError(f"Cannot parse SPICE engineering value: '{raw}'")
    num = float(m.group(1))
    tail = m.group(2) or ""
    if not tail:
        return num

    tail_low = tail.lower()
    if tail_low.startswith("meg"):
        return num * 1e6

    # Uppercase 'F' with no preceding SI prefix is unit Farad (e.g. '10F', '0.47F', '10Farad'),
    # whereas lowercase 'f' ('10f', '10fF') is femto (1e-15).
    if tail[0] == "F":
        return num

    # Uppercase 'M' followed by explicit SI unit (Ω/Ohm/Hz) means Mega (1e6),
    # while lowercase 'm' ('50m', '40mΩ') remains milli (1e-3).
    if tail[0] == "M":
        rest = tail[1:]
        if rest in ("Ω", "ω", "Ω") or rest.lower() in ("ohm", "ohms", "hz"):
            return num * 1e6

    first_low = tail[0].lower()
    if first_low in ("t", "g", "k", "m", "u", "n", "p", "f"):
        return num * SPICE_SUFFIXES[first_low]
    return num


def format_eng_value(value: float, sig_figs: int = 3) -> str:
    """Format a positive float into SPICE-friendly engineering suffix notation (e.g. 4.7k, 100n)."""
    if value == 0:
        return "0"
    sign = "-" if value < 0 else ""
    av = abs(value)
    scales = [
        (1e9, "G"),
        (1e6, "meg"),
        (1e3, "k"),
        (1.0, ""),
        (1e-3, "m"),
        (1e-6, "u"),
        (1e-9, "n"),
        (1e-12, "p"),
        (1e-15, "f"),
    ]
    for factor, suffix in scales:
        if av >= factor * 0.999999:
            scaled = av / factor
            formatted = f"{scaled:.{sig_figs}g}"
            return f"{sign}{formatted}{suffix}"
    return f"{sign}{av:.{sig_figs}g}"


def nearest_e_series(value: float, series: str = "E24") -> dict[str, Any]:
    """Snap a positive component value to the nearest E12 / E24 / E96 standard value."""
    if value <= 0:
        raise ValueError("Component value must be positive for E-series matching.")
    series_u = series.strip().upper()
    table = {"E12": E12_SERIES, "E24": E24_SERIES, "E96": E96_SERIES}.get(series_u)
    if table is None:
        raise ValueError(f"Unsupported E-series '{series}'. Choose from E12, E24, E96.")

    exp = math.floor(math.log10(value))
    candidates: list[float] = []
    for decade in (exp - 1, exp, exp + 1):
        scale = 10.0**decade
        for mant in table:
            candidates.append(mant * scale)

    best = min(candidates, key=lambda c: abs(math.log(c / value)))
    rel_err_pct = ((best - value) / value) * 100.0
    return {
        "requested": value,
        "series": series_u,
        "standard_value": best,
        "spice_notation": format_eng_value(best, sig_figs=3),
        "relative_error_pct": round(rel_err_pct, 3),
    }


@dataclass
class ComponentInfo:
    name: str
    kind: str
    nodes: list[str]
    value: str
    line_no: int
    raw_line: str


@dataclass
class NetlistSummary:
    title: str
    components: list[ComponentInfo] = field(default_factory=list)
    params: dict[str, str] = field(default_factory=dict)
    analyses: list[str] = field(default_factory=list)
    nodes: list[str] = field(default_factory=list)
    subckts: list[str] = field(default_factory=list)
    models: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "components": [
                {
                    "name": c.name,
                    "kind": c.kind,
                    "nodes": c.nodes,
                    "value": c.value,
                    "line_no": c.line_no,
                }
                for c in self.components
            ],
            "params": self.params,
            "analyses": self.analyses,
            "nodes": self.nodes,
            "subckts": self.subckts,
            "models": self.models,
        }


def join_spice_continuations(netlist: str) -> list[tuple[int, str]]:
    """Join standard SPICE '+' continuation lines with their preceding statement, preserving start line_no."""
    lines = netlist.splitlines()
    joined: list[tuple[int, str]] = []
    for idx, raw in enumerate(lines, start=1):
        if idx == 1:
            joined.append((1, raw))
            continue
        stripped = raw.strip()
        if stripped.startswith("+") and joined:
            # Attach to the last non-blank, non-comment statement
            cont_body = stripped[1:].strip()
            for j in range(len(joined) - 1, 0, -1):
                prev_no, prev_text = joined[j]
                ps = prev_text.strip()
                if ps and not ps.startswith("*"):
                    joined[j] = (prev_no, f"{prev_text.rstrip()} {cont_body}")
                    break
            continue
        joined.append((idx, raw))
    return joined


def parse_netlist(netlist: str) -> NetlistSummary:
    """Parse a SPICE netlist (including LCEDA/KiCad exported netlists and '+' continuation lines) into structured info."""
    logical_lines = join_spice_continuations(netlist)
    title = logical_lines[0][1].strip() if logical_lines else ""
    components: list[ComponentInfo] = []
    params: dict[str, str] = {}
    analyses: list[str] = []
    subckts: list[str] = []
    models: list[str] = []
    node_set: set[str] = set()

    in_subckt = False
    for idx, raw in logical_lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("*") or idx == 1:
            continue
        # Strip inline semicolon/dollar comments
        clean = re.split(r"\s+[;$]", stripped, maxsplit=1)[0].strip()
        low = clean.lower()

        if low.startswith(".subckt"):
            in_subckt = True
            parts = clean.split()
            if len(parts) >= 2:
                subckts.append(parts[1])
            continue
        if low.startswith(".ends"):
            in_subckt = False
            continue
        if in_subckt:
            continue

        if low.startswith(".param"):
            body = clean[6:].strip()
            for m in re.finditer(r"([A-Za-z_]\w*)\s*=\s*([^\s]+)", body):
                params[m.group(1)] = m.group(2)
            continue

        if low.startswith((".ac", ".tran", ".dc", ".op", ".noise", ".tf")):
            analyses.append(clean)
            continue

        if low.startswith(".model"):
            parts = clean.split()
            if len(parts) >= 2:
                models.append(parts[1])
            continue

        if low.startswith("."):
            continue

        parts = clean.split()
        if len(parts) < 3:
            continue
        ref = parts[0]
        kind = ref[0].upper()

        # Two-terminal elements: R, C, L, D, V, I
        if kind in ("R", "C", "L", "D", "V", "I") and len(parts) >= 4:
            nodes = parts[1:3]
            val = " ".join(parts[3:])
            node_set.update(nodes)
            components.append(ComponentInfo(ref, kind, nodes, val, idx, raw))
        elif kind in ("Q",) and len(parts) >= 5:
            nodes = parts[1:4]
            val = " ".join(parts[4:])
            node_set.update(nodes)
            components.append(ComponentInfo(ref, kind, nodes, val, idx, raw))
        elif kind in ("M", "E", "G") and len(parts) >= 6:
            nodes = parts[1:5]
            val = " ".join(parts[5:])
            node_set.update(nodes)
            components.append(ComponentInfo(ref, kind, nodes, val, idx, raw))
        elif kind == "X" and len(parts) >= 3:
            nodes = parts[1:-1]
            val = parts[-1]
            node_set.update(nodes)
            components.append(ComponentInfo(ref, kind, nodes, val, idx, raw))

    return NetlistSummary(
        title=title,
        components=components,
        params=params,
        analyses=analyses,
        nodes=sorted(node_set),
        subckts=subckts,
        models=models,
    )


def validate_netlist(netlist: str) -> dict[str, Any]:
    """Perform static electrical/syntax checks before invoking ngspice."""
    summary = parse_netlist(netlist)
    errors: list[str] = []
    warnings: list[str] = []

    if not summary.components:
        errors.append("Netlist contains no top-level circuit components.")

    # Ground check
    lower_nodes = {n.lower() for n in summary.nodes}
    if "0" not in lower_nodes and "gnd" not in lower_nodes:
        errors.append("No reference ground node ('0' or 'GND') detected.")

    # Duplicate reference designator check
    seen: set[str] = set()
    for comp in summary.components:
        key = comp.name.upper()
        if key in seen:
            errors.append(f"Duplicate component designator: {comp.name} (line {comp.line_no}).")
        seen.add(key)

    # Single-connected (potentially floating) node check
    node_degree: dict[str, int] = {}
    for comp in summary.components:
        for n in comp.nodes:
            nl = n.lower()
            node_degree[nl] = node_degree.get(nl, 0) + 1
    floating = [n for n, deg in node_degree.items() if deg == 1 and n not in ("0", "gnd")]
    if floating:
        warnings.append(f"Nodes connected to only one pin (possibly floating): {', '.join(floating)}")

    if not summary.analyses:
        warnings.append("No analysis directive (.ac, .tran, .dc, .op) found in netlist.")

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "summary": summary.to_dict(),
    }


def update_netlist_values(
    netlist: str,
    updates: dict[str, str],
    snap_e_series: str | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Update component values (e.g. {'R1': '4.7k', 'C1': '10n'}) or .param entries cleanly.

    Returns (updated_netlist, change_log).
    """
    change_log: list[dict[str, Any]] = []
    normalized_updates: dict[str, str] = {}
    for k, v in updates.items():
        val_str = str(v).strip()
        if snap_e_series and re.match(r"^[RCLrcl]", k.strip()):
            try:
                num = parse_eng_value(val_str)
                snapped = nearest_e_series(num, series=snap_e_series)
                val_str = snapped["spice_notation"]
            except ValueError:
                pass
        normalized_updates[k.strip().upper()] = val_str

    updated_keys: set[str] = set()
    out_lines: list[str] = []
    in_subckt = False

    for idx, line in enumerate(netlist.splitlines(), start=1):
        stripped = line.strip()
        low = stripped.lower()

        if idx == 1 or not stripped or stripped.startswith("*"):
            out_lines.append(line)
            continue
        if low.startswith(".subckt"):
            in_subckt = True
            out_lines.append(line)
            continue
        if low.startswith(".ends"):
            in_subckt = False
            out_lines.append(line)
            continue
        if in_subckt:
            out_lines.append(line)
            continue

        # 1. Check .param updates
        if low.startswith(".param"):
            new_line = line
            for key_u, new_val in normalized_updates.items():
                pat = re.compile(rf"(\b{re.escape(key_u)}\s*=\s*)([^\s]+)", re.IGNORECASE)
                m = pat.search(new_line)
                if m:
                    old_val = m.group(2)
                    new_line = pat.sub(rf"\g<1>{new_val}", new_line, count=1)
                    updated_keys.add(key_u)
                    change_log.append(
                        {"target": key_u, "kind": "param", "old": old_val, "new": new_val, "line": idx}
                    )
            out_lines.append(new_line)
            continue

        # 2. Check component line updates (R, C, L, V, I)
        parts = stripped.split()
        if len(parts) >= 4:
            ref_u = parts[0].upper()
            if ref_u in normalized_updates:
                old_val = parts[3]
                new_val = normalized_updates[ref_u]
                # Preserve trailing parameters or comments after parts[3]
                rest = " ".join(parts[4:])
                rebuilt = f"{parts[0]} {parts[1]} {parts[2]} {new_val}" + (f" {rest}" if rest else "")
                out_lines.append(rebuilt)
                updated_keys.add(ref_u)
                change_log.append(
                    {"target": parts[0], "kind": "component", "old": old_val, "new": new_val, "line": idx}
                )
                continue

        out_lines.append(line)

    missing = [k for k in normalized_updates if k not in updated_keys]
    if missing:
        change_log.append({"warning": f"Targets not found in netlist: {', '.join(missing)}"})

    return "\n".join(out_lines) + "\n", change_log
