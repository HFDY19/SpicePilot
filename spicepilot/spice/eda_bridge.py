"""EDA netlist sanitizer (LCEDA Pro / KiCad / LTspice) and BOM Engineering Change Order (ECO) exporter."""

from __future__ import annotations

import csv
import io
import re
from typing import Any

from spicepilot.spice.lcsc_basic_lib import match_lcsc_basic_part
from spicepilot.spice.lceda_topology import clean_eda_value
from spicepilot.spice.parser import (
    nearest_e_series,
    parse_eng_value,
    parse_netlist,
)


def sanitize_eda_netlist(
    raw_netlist: str,
    default_analysis: str = ".ac dec 50 1 1meg",
    inject_ac_if_missing: bool = False,
) -> dict[str, Any]:
    """Clean and normalize SPICE netlists exported from 嘉立创EDA Pro, KiCad, or LTspice.

    Fixes common portability issues:
    - Normalizes GND/AGND/DGND node aliases to SPICE ground node '0'
    - Comments out LTspice-only directives (.backanno, .savebias)
    - Replaces unicode micro symbol 'µ' / 'μ' with SPICE 'u' and 'Ω' with ''
    - Ensures valid title line and trailing '.end'
    - Optionally injects an analysis command if none is present
    """
    notes: list[str] = []
    text = raw_netlist.replace("\r\n", "\n").replace("\r", "\n")

    if "µ" in text or "μ" in text:
        text = text.replace("µ", "u").replace("μ", "u")
        notes.append("已将微法/微亨符号 'µ/μ' 标准化为 SPICE 'u'")
    if "Ω" in text or "ω" in text:
        text = text.replace("Ω", "").replace("ω", "")
        notes.append("已清除非标准欧姆符号 'Ω'")

    lines = text.splitlines()
    cleaned_lines: list[str] = []
    has_analysis = False
    gnd_replaced = False
    ltspice_stripped = False

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if idx == 0:
            if not stripped:
                cleaned_lines.append("* Imported EDA Netlist (Cleaned by SpicePilot)")
                continue
            if not stripped.startswith("*") and (
                re.match(r"^[RrCcLlVvIiDdQqMmJjXxEeFfGgHhBbKk]\w*\s+", stripped)
                or stripped.startswith(".")
            ):
                cleaned_lines.append("* Imported EDA Netlist (Cleaned by SpicePilot)")
                notes.append("自动补全首行 SPICE 标题注释，防止首行器件被 ngspice 忽略")
            else:
                cleaned_lines.append(line)
                continue

        low = stripped.lower()
        if low.startswith((".backanno", ".savebias", ".loadbias")):
            cleaned_lines.append(f"* [SpicePilot stripped] {stripped}")
            ltspice_stripped = True
            continue

        if low.startswith((".ac ", ".tran ", ".dc ", ".op")):
            has_analysis = True

        # Normalize standalone GND / AGND / DGND node tokens and EDA values on component lines
        if stripped and not stripped.startswith(("*", ".")):
            tokens = stripped.split()
            if len(tokens) >= 4:
                ref_u = tokens[0].upper()
                kind = ref_u[0]
                new_tokens = [tokens[0]]
                for idx_t, tok in enumerate(tokens[1:], start=1):
                    if tok.upper() in ("GND", "AGND", "DGND", "VSS_GND"):
                        new_tokens.append("0")
                        gnd_replaced = True
                    elif idx_t == 3 and kind in ("R", "C", "L"):
                        cleaned_v = clean_eda_value(tok, kind=kind)
                        new_tokens.append(cleaned_v)
                    else:
                        new_tokens.append(tok)
                cleaned_lines.append(" ".join(new_tokens))
                continue

        cleaned_lines.append(line)

    if gnd_replaced:
        notes.append("已将节点名 GND/AGND/DGND 统一映射为 SPICE 参考地 '0'")
    if ltspice_stripped:
        notes.append("已注释掉仅 LTspice 支持的非标准指令 (.backanno 等)")

    # Remove trailing .end to inspect/inject cleanly
    while cleaned_lines and cleaned_lines[-1].strip().lower() == ".end":
        cleaned_lines.pop()

    if not has_analysis and inject_ac_if_missing and default_analysis:
        cleaned_lines.append(default_analysis.strip())
        notes.append(f"原网表缺少仿真指令，已自动补全 `{default_analysis.strip()}`")

    cleaned_lines.append(".end")
    result_netlist = "\n".join(cleaned_lines) + "\n"
    summary = parse_netlist(result_netlist)

    return {
        "ok": True,
        "cleaned_netlist": result_netlist,
        "notes": notes,
        "summary": summary.to_dict(),
    }


def _recommend_package_spec(kind: str, spice_val: str, series: str) -> str:
    if kind == "R":
        tol = "±1%" if series == "E96" else "±5%"
        return f"贴片电阻 {spice_val}Ω {tol} (0603/0805)"
    if kind == "C":
        return f"贴片电容 {spice_val}F X7R/C0G (0603/0805)"
    if kind == "L":
        return f"功率/贴片电感 {spice_val}H (注意饱和电流与 DCR)"
    return f"{kind} {spice_val}"


_VIRTUAL_SPICE_KINDS = {"V", "I", "E", "G", "F", "H", "B", "S"}


def generate_bom_diff(
    initial_netlist: str,
    final_netlist: str,
    series: str = "E24",
    include_virtual: bool = False,
    soa_result: dict[str, Any] | None = None,
    rca_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate a structured BOM Engineering Change Order (ECO) diff in JSON, Markdown, and CSV.

    By default (`include_virtual=False`), virtual SPICE sources/behavioral helpers (V/I/E/G/F/H/B/S)
    are filtered out so the BOM only contains physical PCB components.
    When `soa_result` or `rca_result` is supplied, LCSC Basic Library matching automatically respects
    SOA voltage/power derating (70% V / 50% P) and upgrades temperature-drift culprit capacitors to C0G!
    """
    init_sum = parse_netlist(initial_netlist)
    final_sum = parse_netlist(final_netlist)

    # Index SOA stress items & Temp-RCA culprit capacitors for intelligent LCSC Basic selection
    soa_map: dict[str, dict[str, Any]] = {}
    if isinstance(soa_result, dict):
        for it in soa_result.get("items") or []:
            if isinstance(it, dict) and it.get("designator"):
                soa_map[str(it["designator"]).upper()] = it

    temp_culprit_caps: set[str] = set()
    if isinstance(rca_result, dict):
        for ta in rca_result.get("temperature_attribution") or []:
            if isinstance(ta, dict) and str(ta.get("kind", "")).upper() == "C":
                if float(ta.get("temp_contribution_pct", 0.0)) >= 30.0:
                    temp_culprit_caps.add(str(ta.get("designator", "")).upper())

    init_comps = {
        c.name.upper(): c
        for c in init_sum.components
        if include_virtual or c.kind not in _VIRTUAL_SPICE_KINDS
    }
    final_comps = {
        c.name.upper(): c
        for c in final_sum.components
        if include_virtual or c.kind not in _VIRTUAL_SPICE_KINDS
    }

    rows: list[dict[str, Any]] = []
    all_keys = list(dict.fromkeys(list(init_comps.keys()) + list(final_comps.keys())))

    for key in all_keys:
        c0 = init_comps.get(key)
        c1 = final_comps.get(key)
        if c0 and c1:
            v0 = c0.value.split()[0]
            v1 = c1.value.split()[0]
            changed = v0.lower() != v1.lower()
            status = "MODIFIED" if changed else "UNCHANGED"
            kind = c1.kind
            ref = c1.name
        elif c1 and not c0:
            v0, v1, changed, status, kind, ref = "-", c1.value.split()[0], True, "ADDED", c1.kind, c1.name
        else:
            v0, v1, changed, status, kind, ref = c0.value.split()[0], "-", True, "REMOVED", c0.kind, c0.name

        delta_pct: float | None = None
        std_match: dict[str, Any] | None = None
        if v0 != "-" and v1 != "-":
            try:
                n0 = parse_eng_value(v0)
                n1 = parse_eng_value(v1)
                if n0 != 0:
                    delta_pct = round(((n1 - n0) / n0) * 100.0, 2)
            except ValueError:
                pass
        if v1 != "-" and kind in ("R", "C", "L"):
            try:
                std_match = nearest_e_series(parse_eng_value(v1), series=series)
            except ValueError:
                pass

        # SOA + Temp-RCA smart derating constraints passed into LCSC Basic Library matching
        min_v = 0.0
        min_p = 0.0
        prefer_c0g = False
        upgrade_tags: list[str] = []
        soa_item = soa_map.get(ref.upper())
        if soa_item and soa_item.get("status") != "INFO":
            if kind == "C" and float(soa_item.get("v_peak_v") or 0.0) > 0:
                req_v = float(soa_item["v_peak_v"]) / 0.70
                if req_v > 16.0:
                    min_v = req_v
                    upgrade_tags.append(f"SOA耐压降额≥{req_v:.0f}V")
            elif kind == "R" and float(soa_item.get("p_avg_w") or 0.0) > 0:
                req_p = float(soa_item["p_avg_w"]) / 0.50
                if req_p > 0.10:
                    min_p = req_p
                    upgrade_tags.append(f"SOA功耗降额≥{req_p*1000:.0f}mW")
        if kind == "C" and ref.upper() in temp_culprit_caps:
            prefer_c0g = True
            upgrade_tags.append("温漂RCA推荐升级C0G")

        lcsc_info = (
            match_lcsc_basic_part(
                kind,
                std_match["spice_notation"] if std_match else v1,
                min_voltage_v=min_v,
                min_power_w=min_p,
                prefer_c0g=prefer_c0g,
            )
            if v1 != "-"
            else {}
        )
        base_note = lcsc_info.get("description") or _recommend_package_spec(
            kind, std_match["spice_notation"] if std_match else v1, series
        )
        if upgrade_tags:
            base_note = f"[{' / '.join(upgrade_tags)}] {base_note}"

        rows.append(
            {
                "designator": ref,
                "kind": kind,
                "status": status,
                "changed": changed,
                "old_value": v0,
                "new_value": v1,
                "delta_pct": delta_pct,
                "recommended_e_series": std_match["spice_notation"] if std_match else v1,
                "e_series_error_pct": std_match["relative_error_pct"] if std_match else None,
                "lcsc_part": lcsc_info.get("lcsc_part", ""),
                "package": lcsc_info.get("package", ""),
                "dielectric": lcsc_info.get("dielectric"),
                "basic_library": bool(lcsc_info.get("basic_library", False)),
                "extended_fee_saved_cny": float(lcsc_info.get("extended_fee_saved_cny", 0.0)),
                "upgrade_reasons": upgrade_tags,
                "procurement_note": base_note,
            }
        )

    changed_rows = [r for r in rows if r["changed"]]
    basic_cnt = sum(1 for r in rows if r["basic_library"])
    mod_basic_cnt = sum(1 for r in changed_rows if r["basic_library"])
    # Honest fee-saving metric: only modified/added basic-library parts avoid introducing new extended-lib feeder fees!
    modified_fee_saved = round(sum(r["extended_fee_saved_cny"] for r in changed_rows if r["basic_library"]), 2)
    all_basic_equiv = round(sum(r["extended_fee_saved_cny"] for r in rows if r["basic_library"]), 2)

    # Build Markdown table
    md_lines = [
        f"## BOM 工程变更单 (ECO · 标准系列 {series} · 嘉立创 SMT 基础库覆盖 {basic_cnt}/{len(rows)} 款)",
        "",
        "| 位号 | 类型 | 状态 | 原参数 | 优化后参数 | 变化幅度 | 推荐标准件 | 立创编号 (基础库) | 建议采购规格 |",
        "|------|------|------|--------|------------|----------|------------|-------------------|--------------|",
    ]
    for r in rows:
        delta_s = f"{r['delta_pct']:+.1f}%" if r["delta_pct"] is not None else "-"
        badge = "**已修改**" if r["status"] == "MODIFIED" else r["status"]
        lcsc_cell = f"`{r['lcsc_part']}` (基础库)" if r["basic_library"] and r["lcsc_part"] else (f"`{r['lcsc_part']}`" if r["lcsc_part"] else "-")
        md_lines.append(
            f"| {r['designator']} | {r['kind']} | {badge} | `{r['old_value']}` | `{r['new_value']}` | "
            f"{delta_s} | `{r['recommended_e_series']}` | {lcsc_cell} | {r['procurement_note']} |"
        )
    markdown = "\n".join(md_lines) + "\n"

    # Build CSV string (UTF-8 friendly for LCEDA / Excel import)
    buf = io.StringIO()
    writer = csv.DictWriter(
        buf,
        fieldnames=[
            "designator",
            "kind",
            "status",
            "old_value",
            "new_value",
            "delta_pct",
            "recommended_e_series",
            "lcsc_part",
            "basic_library",
            "procurement_note",
        ],
    )
    writer.writeheader()
    for r in rows:
        writer.writerow({k: r[k] for k in writer.fieldnames})

    return {
        "ok": True,
        "series": series,
        "total_components": len(rows),
        "modified_count": len(changed_rows),
        "basic_library_count": basic_cnt,
        "basic_library_coverage": f"{basic_cnt}/{len(rows)}",
        "modified_basic_count": mod_basic_cnt,
        "estimated_extended_fee_saved_cny": modified_fee_saved,
        "all_basic_fee_equivalent_cny": all_basic_equiv,
        "rows": rows,
        "changed_rows": changed_rows,
        "markdown": markdown,
        "csv": buf.getvalue(),
    }
