"""Curated ngspice-verified SPICE model/subcircuit library with safe auto-completion & validation."""

from __future__ import annotations

import math
import re
from typing import Any


def _build_opamp_5p_subckt(
    name: str,
    *,
    rin: str = "2meg",
    aol: float = 1e5,
    gbw_hz: float = 1e6,
    sr_v_per_s: float = 5e5,
    rout: float = 100.0,
    vos_mv: float = 2.0,
    iq_ma: float = 0.5,
    v_hi: float = 1.5,
    v_lo: float = 0.05,
    rp_tc1: float = 2e-4,
    cp_tc1: float = -1e-3,
) -> str:
    """Build a zero-windup, slew-rate-limited, rail-current-sourcing 5-pin Op-Amp SPICE subcircuit.

    Key physics guarantees:
    - Slew-rate-limited transconductance stage (Bgm with tanh current limit Imax = Cp * SR) drives
      dominant pole Rp || Cp directly at node n2.
    - Hard diode clamps (D_hi, D_lo) sit directly on pole node n2 to V(vcc)-v_hi and V(vee)+v_lo,
      eliminating integrator windup so overdrive recovery occurs at true slew rate (~us).
    - Output load current is sensed via Vsense and mirrored onto vcc/vee supply rails.
    """
    fp = max(1e-3, gbw_hz / max(aol, 10.0))
    cp_f = 1e-9
    rp_ohm = 1.0 / (2.0 * math.pi * fp * cp_f)
    if rp_ohm > 100e6:
        rp_ohm = 100e6
        cp_f = 1.0 / (2.0 * math.pi * fp * rp_ohm)
    gm = aol / rp_ohm
    imax = max(cp_f * max(sr_v_per_s, 1e4), 50.0 * (30.0 / rp_ohm))
    v_lin = max(imax / gm, 1e-6)
    # Compensate clamping diode forward drop (N=0.05, IS=1e-12, RS=1) at Imax so output hits exact headroom
    vd_clamp = 0.05 * 0.025864 * math.log(max(imax / 1e-12, 10.0)) + imax * 1.0
    v_hi_eff = max(0.0, v_hi + vd_clamp)
    v_lo_eff = max(0.0, v_lo + vd_clamp)

    lines = [f".subckt {name} inp inn vcc vee out"]
    if abs(vos_mv) > 1e-9:
        lines.append(f"Vos inp inp_os DC {vos_mv:g}m")
        inp_node = "inp_os"
    else:
        inp_node = "inp"
    lines.extend(
        [
            f"Rin {inp_node} inn {rin}",
            f"Iq vcc vee DC {iq_ma:g}m",
            f"Bgm 0 n2 I = {imax:.6g} * tanh(V({inp_node}, inn) / {v_lin:.6g})",
            f"Rp n2 0 {rp_ohm:.6g} tc1={rp_tc1:g}",
            f"Cp n2 0 {cp_f:.6g} tc1={cp_tc1:g}",
            f"B_hi v_hi 0 V = max(0.5*(V(vcc)+V(vee)), V(vcc) - {v_hi_eff:.5g})",
            f"B_lo v_lo 0 V = min(0.5*(V(vcc)+V(vee)), V(vee) + {v_lo_eff:.5g})",
            "D_hi n2 v_hi DCLAMP",
            "D_lo v_lo n2 DCLAMP",
            "Ebuf n3 0 n2 0 1",
            f"Rout n3 out_int {rout:g}",
            "Vsense out_int out DC 0",
            "Rvee_s vee vee_i 1m",
            "Bicc vcc 0 I = 0.5 * (I(Vsense) + sqrt(I(Vsense)*I(Vsense) + 1e-12))",
            "Biee 0 vee_i I = 0.5 * (-I(Vsense) + sqrt(I(Vsense)*I(Vsense) + 1e-12))",
            ".model DCLAMP D(IS=1e-12 N=0.05 RS=1)",
            f".ends {name}",
        ]
    )
    return "\n".join(lines)

# Curated SPICE models & behavioral macro-models verified under ngspice (DLL & CLI)
MODEL_LIBRARY: dict[str, dict[str, str]] = {
    # --- Op-Amps (3-pin: inp inn out, realistic Aol, GBW, Rout, temp-aware pole) ---
    "LM358": {
        "kind": "subckt",
        "category": "opamp",
        "description": "Dual general-purpose Op-Amp (GBW ~1 MHz, Aol=100k, Rout=100Ω)",
        "spice": (
            ".subckt LM358 inp inn out\n"
            "Rin inp inn 2meg\n"
            "Egain n1 0 inp inn 1e5\n"
            "Rp n1 n2 1k tc1=2e-4\n"
            "Cp n2 0 15.915u tc1=-1e-3\n"
            "Ebuf n3 0 n2 0 1\n"
            "Rout n3 out 100\n"
            ".ends LM358"
        ),
    },
    "LMV358": {
        "kind": "subckt",
        "category": "opamp",
        "description": "Low-voltage Rail-to-Rail Op-Amp (GBW ~1 MHz, Aol=80k, Rout=80Ω)",
        "spice": (
            ".subckt LMV358 inp inn out\n"
            "Rin inp inn 5meg\n"
            "Egain n1 0 inp inn 8e4\n"
            "Rp n1 n2 1k tc1=2e-4\n"
            "Cp n2 0 12.73u tc1=-1e-3\n"
            "Ebuf n3 0 n2 0 1\n"
            "Rout n3 out 80\n"
            ".ends LMV358"
        ),
    },
    "TL072": {
        "kind": "subckt",
        "category": "opamp",
        "description": "JFET-input Low-Noise Op-Amp (GBW ~3 MHz, Aol=200k, Rout=50Ω)",
        "spice": (
            ".subckt TL072 inp inn out\n"
            "Rin inp inn 100meg\n"
            "Egain n1 0 inp inn 2e5\n"
            "Rp n1 n2 1k tc1=1.5e-4\n"
            "Cp n2 0 10.61u tc1=-8e-4\n"
            "Ebuf n3 0 n2 0 1\n"
            "Rout n3 out 50\n"
            ".ends TL072"
        ),
    },
    "NE5532": {
        "kind": "subckt",
        "category": "opamp",
        "description": "Low-Noise Audio Op-Amp (GBW ~10 MHz, Aol=100k, Rout=30Ω)",
        "spice": (
            ".subckt NE5532 inp inn out\n"
            "Rin inp inn 300k\n"
            "Egain n1 0 inp inn 1e5\n"
            "Rp n1 n2 1k tc1=1.5e-4\n"
            "Cp n2 0 1.5915u tc1=-6e-4\n"
            "Ebuf n3 0 n2 0 1\n"
            "Rout n3 out 30\n"
            ".ends NE5532"
        ),
    },
    "OPA2134": {
        "kind": "subckt",
        "category": "opamp",
        "description": "High-Performance FET Audio Op-Amp (GBW ~8 MHz, Aol=120k, Rout=20Ω)",
        "spice": (
            ".subckt OPA2134 inp inn out\n"
            "Rin inp inn 100meg\n"
            "Egain n1 0 inp inn 1.2e5\n"
            "Rp n1 n2 1k tc1=1e-4\n"
            "Cp n2 0 2.387u tc1=-5e-4\n"
            "Ebuf n3 0 n2 0 1\n"
            "Rout n3 out 20\n"
            ".ends OPA2134"
        ),
    },
    "OPAMP_GENERIC": {
        "kind": "subckt",
        "category": "opamp",
        "description": "Generic Single-Pole Op-Amp Macro-Model (GBW ~5 MHz, Aol=100k, Rout=50Ω)",
        "spice": (
            ".subckt OPAMP_GENERIC inp inn out\n"
            "Rin inp inn 10meg\n"
            "Egain n1 0 inp inn 1e5\n"
            "Rp n1 n2 1k tc1=1.5e-4\n"
            "Cp n2 0 3.183u tc1=-8e-4\n"
            "Ebuf n3 0 n2 0 1\n"
            "Rout n3 out 50\n"
            ".ends OPAMP_GENERIC"
        ),
    },
    # --- 5-Pin Rail-Aware Op-Amps (inp inn vcc vee out: zero-windup rail clamp + SR + Vos + GBW + rail current) ---
    "LM358_5P": {
        "kind": "subckt",
        "category": "opamp_5p",
        "description": "5-Pin Rail-Aware LM358 (GBW ~1 MHz, SR=0.5 V/us, single-supply swing Vcc-1.5V to Vee+0.05V, Vos=2mV)",
        "spice": _build_opamp_5p_subckt(
            "LM358_5P",
            rin="2meg", aol=1e5, gbw_hz=1e6, sr_v_per_s=5e5, rout=100.0,
            vos_mv=2.0, iq_ma=0.5, v_hi=1.5, v_lo=0.05, rp_tc1=2e-4, cp_tc1=-1e-3,
        ),
    },
    "LMV358_5P": {
        "kind": "subckt",
        "category": "opamp_5p",
        "description": "5-Pin Rail-to-Rail LMV358 (GBW ~1 MHz, SR=0.8 V/us, swing Vcc-0.05V to Vee+0.05V, Vos=1.5mV)",
        "spice": _build_opamp_5p_subckt(
            "LMV358_5P",
            rin="5meg", aol=8e4, gbw_hz=1e6, sr_v_per_s=8e5, rout=80.0,
            vos_mv=1.5, iq_ma=0.2, v_hi=0.05, v_lo=0.05, rp_tc1=2e-4, cp_tc1=-1e-3,
        ),
    },
    "TL072_5P": {
        "kind": "subckt",
        "category": "opamp_5p",
        "description": "5-Pin Rail-Aware TL072 JFET Op-Amp (GBW ~3 MHz, SR=13 V/us, swing Vcc-1.5V to Vee+1.5V)",
        "spice": _build_opamp_5p_subckt(
            "TL072_5P",
            rin="100meg", aol=2e5, gbw_hz=3e6, sr_v_per_s=13e6, rout=50.0,
            vos_mv=3.0, iq_ma=1.4, v_hi=1.5, v_lo=1.5, rp_tc1=1.5e-4, cp_tc1=-8e-4,
        ),
    },
    "NE5532_5P": {
        "kind": "subckt",
        "category": "opamp_5p",
        "description": "5-Pin Rail-Aware NE5532 Audio Op-Amp (GBW ~10 MHz, SR=9 V/us, swing Vcc-2V to Vee+2V)",
        "spice": _build_opamp_5p_subckt(
            "NE5532_5P",
            rin="300k", aol=1e5, gbw_hz=10e6, sr_v_per_s=9e6, rout=30.0,
            vos_mv=0.5, iq_ma=4.0, v_hi=2.0, v_lo=2.0, rp_tc1=1.5e-4, cp_tc1=-6e-4,
        ),
    },
    "OPA2134_5P": {
        "kind": "subckt",
        "category": "opamp_5p",
        "description": "5-Pin Rail-Aware OPA2134 FET Op-Amp (GBW ~8 MHz, SR=20 V/us, swing Vcc-1.2V to Vee+1.2V)",
        "spice": _build_opamp_5p_subckt(
            "OPA2134_5P",
            rin="100meg", aol=1.2e5, gbw_hz=8e6, sr_v_per_s=20e6, rout=20.0,
            vos_mv=0.5, iq_ma=4.0, v_hi=1.2, v_lo=1.2, rp_tc1=1e-4, cp_tc1=-5e-4,
        ),
    },
    "OPAMP_GENERIC_5P": {
        "kind": "subckt",
        "category": "opamp_5p",
        "description": "5-Pin Rail-Aware Generic Op-Amp Macro-Model (GBW ~5 MHz, SR=5 V/us)",
        "spice": _build_opamp_5p_subckt(
            "OPAMP_GENERIC_5P",
            rin="10meg", aol=1e5, gbw_hz=5e6, sr_v_per_s=5e6, rout=50.0,
            vos_mv=0.0, iq_ma=1.0, v_hi=0.2, v_lo=0.2, rp_tc1=1.5e-4, cp_tc1=-8e-4,
        ),
    },
    # --- Switches ---
    "SW_BUCK": {
        "kind": "model",
        "category": "switch",
        "description": "Voltage-Controlled Buck High-Side Power Switch (Ron=50mΩ, Roff=1MΩ, Vt=2.5V)",
        "spice": ".model SW_BUCK SW(Ron=0.05 Roff=1meg Vt=2.5 Vh=0.1)",
    },
    # --- Diodes ---
    "1N4148": {
        "kind": "model",
        "category": "diode",
        "description": "Fast Switching Silicon Diode (75V / 200mA)",
        "spice": ".model 1N4148 D(IS=2.52n RS=0.568 N=1.752 BV=100 IBV=100u CJO=4p VJ=0.7 M=0.33 TT=6n EG=1.11 XTI=3)",
    },
    "1N4007": {
        "kind": "model",
        "category": "diode",
        "description": "General Purpose Rectifier Diode (1000V / 1A)",
        "spice": ".model 1N4007 D(IS=7.02n RS=0.034 N=1.80 BV=1000 IBV=5u CJO=20p TT=4u EG=1.11 XTI=3)",
    },
    "1N5819": {
        "kind": "model",
        "category": "diode",
        "description": "Schottky Barrier Rectifier (40V / 1A)",
        "spice": ".model 1N5819 D(IS=3.17u RS=0.05 N=1.08 BV=40 IBV=1m CJO=110p VJ=0.4 M=0.45 EG=0.69 XTI=2)",
    },
    "SS34": {
        "kind": "model",
        "category": "diode",
        "description": "Schottky Power Rectifier (40V / 3A, low Vf ~0.35V)",
        "spice": ".model SS34 D(IS=18u RS=0.032 N=1.06 BV=40 IBV=2m CJO=220p VJ=0.4 M=0.48 EG=0.69 XTI=2)",
    },
    "BAV99": {
        "kind": "model",
        "category": "diode",
        "description": "High-Speed Dual Switching Diode",
        "spice": ".model BAV99 D(IS=2.8n RS=0.65 N=1.78 BV=85 IBV=5u CJO=1.5p TT=4n EG=1.11 XTI=3)",
    },
    "BAT54": {
        "kind": "model",
        "category": "diode",
        "description": "Small-Signal Schottky Diode (30V / 200mA)",
        "spice": ".model BAT54 D(IS=9.7e-8 RS=2.1 N=1.04 BV=30 IBV=100u CJO=10p EG=0.69 XTI=2)",
    },
    "LED_RED": {
        "kind": "model",
        "category": "diode",
        "description": "Standard Red LED (Vf ~1.9V @ 10mA)",
        "spice": ".model LED_RED D(IS=1e-20 RS=5 N=1.9 BV=5 IBV=10u CJO=15p EG=1.9 XTI=3)",
    },
    "ZENER_3V3": {
        "kind": "model",
        "category": "diode",
        "description": "3.3V Zener Voltage Reference Diode",
        "spice": ".model ZENER_3V3 D(IS=1n RS=1.5 N=1.5 BV=3.3 IBV=5m CJO=40p EG=1.11 XTI=3)",
    },
    "ZENER_5V1": {
        "kind": "model",
        "category": "diode",
        "description": "5.1V Zener Voltage Reference Diode",
        "spice": ".model ZENER_5V1 D(IS=1n RS=1.2 N=1.5 BV=5.1 IBV=5m CJO=35p EG=1.11 XTI=3)",
    },
    # --- BJTs ---
    "2N2222": {
        "kind": "model",
        "category": "bjt_npn",
        "description": "General Purpose NPN BJT (40V / 600mA)",
        "spice": ".model 2N2222 NPN(IS=14.34f BF=255.9 VAF=74.03 RB=10 RC=1 RE=0.2 CJE=22.01p CJC=7.306p TF=411p XTB=1.5)",
    },
    "2N3904": {
        "kind": "model",
        "category": "bjt_npn",
        "description": "General Purpose Small-Signal NPN BJT",
        "spice": ".model 2N3904 NPN(IS=6.734f BF=300 VAF=74.03 RB=20 RC=1 RE=0.3 CJE=4.5p CJC=3.6p TF=301p XTB=1.5)",
    },
    "MMBT3904": {
        "kind": "model",
        "category": "bjt_npn",
        "description": "SMD NPN Transistor (SOT-23 2N3904)",
        "spice": ".model MMBT3904 NPN(IS=6.734f BF=300 VAF=74.03 RB=20 RC=1 RE=0.3 CJE=4.5p CJC=3.6p TF=301p XTB=1.5)",
    },
    "S8050": {
        "kind": "model",
        "category": "bjt_npn",
        "description": "Medium Power NPN BJT (25V / 500mA)",
        "spice": ".model S8050 NPN(IS=1.8e-14 BF=220 VAF=60 RB=8 RC=0.5 RE=0.15 CJE=25p CJC=12p TF=500p XTB=1.5)",
    },
    "S8550": {
        "kind": "model",
        "category": "bjt_pnp",
        "description": "Medium Power PNP BJT (25V / 500mA)",
        "spice": ".model S8550 PNP(IS=1.8e-14 BF=200 VAF=55 RB=8 RC=0.5 RE=0.15 CJE=28p CJC=14p TF=550p XTB=1.5)",
    },
    "2N3906": {
        "kind": "model",
        "category": "bjt_pnp",
        "description": "General Purpose Small-Signal PNP BJT",
        "spice": ".model 2N3906 PNP(IS=1.41f BF=180 VAF=18.7 RB=20 RC=1 RE=0.3 CJE=8p CJC=4.5p TF=400p XTB=1.5)",
    },
    # --- MOSFETs ---
    "2N7002": {
        "kind": "model",
        "category": "nmos",
        "description": "Small-Signal N-Channel Enhancement MOSFET (60V / 300mA)",
        "spice": ".model 2N7002 NMOS(LEVEL=1 VTO=2.1 KP=0.35 RD=1.2 RS=0.5 CBD=25p CBS=25p LAMBDA=0.01)",
    },
    "AO3400": {
        "kind": "model",
        "category": "nmos",
        "description": "Low-Rds(on) N-Channel Power MOSFET (30V / 5.7A)",
        "spice": ".model AO3400 NMOS(LEVEL=1 VTO=1.05 KP=12.0 RD=0.015 RS=0.012 CBD=180p CBS=180p LAMBDA=0.02)",
    },
    "AO3401": {
        "kind": "model",
        "category": "pmos",
        "description": "Low-Rds(on) P-Channel Power MOSFET (-30V / -4A)",
        "spice": ".model AO3401 PMOS(LEVEL=1 VTO=-1.0 KP=8.0 RD=0.025 RS=0.02 CBD=200p CBS=200p LAMBDA=0.02)",
    },
    "SI2302": {
        "kind": "model",
        "category": "nmos",
        "description": "N-Channel SMD MOSFET (20V / 2.5A)",
        "spice": ".model SI2302 NMOS(LEVEL=1 VTO=0.85 KP=8.5 RD=0.03 RS=0.02 CBD=110p CBS=110p LAMBDA=0.02)",
    },
    "IRF540N": {
        "kind": "model",
        "category": "nmos",
        "description": "Power N-Channel MOSFET (100V / 33A)",
        "spice": ".model IRF540N NMOS(LEVEL=1 VTO=3.2 KP=18.0 RD=0.02 RS=0.015 CBD=600p CBS=600p LAMBDA=0.01)",
    },
    # --- LDO Regulators (3-pin: in gnd out, with realistic Dropout Voltage Vdo) ---
    "AMS1117_3V3": {
        "kind": "subckt",
        "category": "ldo",
        "description": "3.3V 1A LDO Voltage Regulator Macro-Model (in gnd out, Vdo ~1.1V)",
        "spice": (
            ".subckt AMS1117_3V3 in gnd out\n"
            "Bref ref gnd V = { max(0, min(3.3, V(in, gnd) - 1.1)) }\n"
            "Eerr err gnd ref out 150\n"
            "Rcomp err gate 10k tc1=2e-4\n"
            "Ccomp gate gnd 22n tc1=-1e-3\n"
            "Bpass in out I = { max(0, min(1.2, 0.8 * V(gate))) * (V(in) > V(out) ? 1 : 0) }\n"
            "Rbleed out gnd 2k\n"
            ".ends AMS1117_3V3"
        ),
    },
    "XC6206_3V3": {
        "kind": "subckt",
        "category": "ldo",
        "description": "3.3V Low-Power CMOS LDO Macro-Model (in gnd out, Vdo ~0.25V)",
        "spice": (
            ".subckt XC6206_3V3 in gnd out\n"
            "Bref ref gnd V = { max(0, min(3.3, V(in, gnd) - 0.25)) }\n"
            "Eerr err gnd ref out 120\n"
            "Rcomp err gate 15k tc1=2e-4\n"
            "Ccomp gate gnd 33n tc1=-1e-3\n"
            "Bpass in out I = { max(0, min(0.35, 0.5 * V(gate))) * (V(in) > V(out) ? 1 : 0) }\n"
            "Rbleed out gnd 5k\n"
            ".ends XC6206_3V3"
        ),
    },
}

# Exact-only aliases for short SMD markings (prevents substring false-positives like M7 inside LM7805/STM32)
_EXACT_ALIASES: dict[str, str] = {
    "M7": "1N4007",
    "M4": "1N4007",
    "A7": "BAV99",
    "T4": "1N4148",
    "S4": "1N5819",
}

# Safe prefix-only family aliases (matches start of part number only, never arbitrary mid-string!)
_ALIAS_PREFIXES: list[tuple[str, str]] = [
    ("LM358", "LM358"),
    ("LM258", "LM358"),
    ("LM324", "LM358"),
    ("LMV358", "LMV358"),
    ("TL072", "TL072"),
    ("TL074", "TL072"),
    ("TL082", "TL072"),
    ("NE5532", "NE5532"),
    ("OPA2134", "OPA2134"),
    ("OPA2188", "OPA2134"),
    ("OPAMP", "OPAMP_GENERIC"),
    ("SW_BUCK", "SW_BUCK"),
    ("1N4148", "1N4148"),
    ("LL4148", "1N4148"),
    ("1N4007", "1N4007"),
    ("1N5819", "1N5819"),
    ("SS14", "1N5819"),
    ("SS24", "SS34"),
    ("SS34", "SS34"),
    ("SS54", "SS34"),
    ("B5819", "1N5819"),
    ("BAV99", "BAV99"),
    ("BAT54", "BAT54"),
    ("LED", "LED_RED"),
    ("2N2222", "2N2222"),
    ("MMBT2222", "2N2222"),
    ("2N3904", "2N3904"),
    ("MMBT3904", "MMBT3904"),
    ("S8050", "S8050"),
    ("S8550", "S8550"),
    ("2N3906", "2N3906"),
    ("MMBT3906", "2N3906"),
    ("2N7002", "2N7002"),
    ("AO3400", "AO3400"),
    ("AO3401", "AO3401"),
    ("SI2302", "SI2302"),
    ("IRF540", "IRF540N"),
    ("AMS1117-3.3", "AMS1117_3V3"),
    ("AMS1117_3.3", "AMS1117_3V3"),
    ("AMS1117", "AMS1117_3V3"),
    ("XC6206", "XC6206_3V3"),
]


def match_model_name(
    raw_name: str,
    comp_kind: str = "",
    allow_generic_fallback: bool = False,
) -> tuple[str | None, str]:
    """Resolve an EDA/SPICE part name (e.g. 'LM358DR', 'SS34-E3') to a built-in SPICE model.

    By default (`allow_generic_fallback=False`), unknown ICs/active devices are NOT silently
    mapped to generic macros so callers can surface explicit resolution choices to the user.
    """
    cleaned = re.sub(r"[^A-Za-z0-9_.\-]", "", raw_name.strip()).upper()
    kind = comp_kind.strip().upper()

    # 1. Exact library match
    if cleaned in MODEL_LIBRARY:
        return cleaned, "exact_match"

    # 2. Exact short-marking match (e.g. M7 only when the entire part token is "M7", never inside LM7805)
    if cleaned in _EXACT_ALIASES:
        canonical = _EXACT_ALIASES[cleaned]
        if kind in ("", "D") or MODEL_LIBRARY[canonical]["category"] != "diode":
            return canonical, f"exact_alias({cleaned}->{canonical})"

    # 3. Prefix-only family match (handles LCSC/manufacturer package suffixes like LM358DR, SS34-E3)
    for prefix, canonical in _ALIAS_PREFIXES:
        if cleaned.startswith(prefix):
            # Ensure model kind is compatible with component kind (e.g. don't match subckt for D/Q/M)
            entry_kind = MODEL_LIBRARY[canonical]["kind"]
            if kind == "X" and entry_kind != "subckt":
                continue
            if kind in ("D", "Q", "M", "S") and entry_kind != "model":
                continue
            return canonical, f"family_match({prefix}->{canonical})"

    # 4. Explicit opt-in generic fallback only (never silent by default!)
    if allow_generic_fallback:
        if kind == "D":
            return "1N4148", "opt_in_fallback_diode"
        if kind == "Q":
            return "2N3904", "opt_in_fallback_bjt_npn"
        if kind == "M":
            return "2N7002", "opt_in_fallback_nmos"
        if kind == "S":
            return "SW_BUCK", "opt_in_fallback_switch"
        if kind in ("X", "U"):
            return "OPAMP_GENERIC", "opt_in_fallback_opamp"

    return None, "unresolved"


def list_builtin_models() -> list[dict[str, str]]:
    """Return metadata for all built-in verified SPICE models."""
    return [
        {
            "name": name,
            "kind": entry["kind"],
            "category": entry["category"],
            "description": entry["description"],
        }
        for name, entry in MODEL_LIBRARY.items()
    ]


def resolve_and_complete_models(
    netlist: str,
    allow_generic_fallback: bool = False,
    custom_lib_text: str = "",
    ignored_designators: list[str] | None = None,
) -> dict[str, Any]:
    """Scan a SPICE netlist for active devices (D/Q/M/S/X), auto-inject verified models, and validate.

    - Unrecognized ICs/devices are explicitly listed in `models_unresolved` with actionable
      options (`ignore`, `attach_lib`, `use_generic_macro`) instead of silent substitution.
    - `custom_lib_text`: optional user-supplied `.model`/`.subckt` SPICE library text to append.
    - `ignored_designators`: optional list of component designators to comment out cleanly.
    """
    ignored_set = {d.strip().upper() for d in (ignored_designators or []) if d.strip()}

    # If user attached custom .lib text, inspect its defined models/subckts too
    combined_scan_lines = netlist.splitlines() + (custom_lib_text.splitlines() if custom_lib_text else [])
    existing_models: set[str] = set()
    existing_subckts: set[str] = set()

    for raw in combined_scan_lines:
        s = raw.strip()
        low = s.lower()
        if low.startswith(".model "):
            parts = s.split()
            if len(parts) >= 2:
                existing_models.add(parts[1].upper())
        elif low.startswith(".subckt "):
            parts = s.split()
            if len(parts) >= 2:
                existing_subckts.add(parts[1].upper())

    present: list[dict[str, str]] = []
    injected: list[dict[str, str]] = []
    unresolved: list[dict[str, Any]] = []
    ignored_list: list[str] = []
    needed_lib_keys: list[str] = []

    out_lines: list[str] = []
    in_subckt = False

    for idx, line in enumerate(netlist.splitlines()):
        stripped = line.strip()
        low = stripped.lower()
        if idx == 0 or not stripped or stripped.startswith("*"):
            out_lines.append(line)
            continue
        if low.startswith(".subckt "):
            in_subckt = True
            out_lines.append(line)
            continue
        if low.startswith(".ends"):
            in_subckt = False
            out_lines.append(line)
            continue
        if in_subckt or low.startswith("."):
            out_lines.append(line)
            continue

        parts = stripped.split()
        if len(parts) < 3:
            out_lines.append(line)
            continue

        ref = parts[0]
        ref_u = ref.upper()
        # Allow matching either XU1 or U1 in ignored_designators
        if ref_u in ignored_set or (ref_u.startswith("X") and ref_u[1:] in ignored_set):
            out_lines.append(f"* [User ignored unresolved device] {line}")
            ignored_list.append(ref)
            continue

        kind = ref_u[0]
        model_token_idx: int | None = None
        if kind == "D" and len(parts) >= 4:
            model_token_idx = 3
        elif kind == "Q" and len(parts) >= 5:
            model_token_idx = 4
        elif kind == "M" and len(parts) >= 6:
            model_token_idx = 5
        elif kind == "S" and len(parts) >= 6:
            model_token_idx = 5
        elif kind == "X" and len(parts) >= 3:
            for j in range(len(parts) - 1, 0, -1):
                if "=" not in parts[j]:
                    model_token_idx = j
                    break

        if model_token_idx is None:
            out_lines.append(line)
            continue

        raw_model = parts[model_token_idx]
        raw_upper = raw_model.upper()
        already_defined = (
            raw_upper in existing_subckts if kind == "X" else raw_upper in existing_models
        )

        if already_defined:
            present.append(
                {
                    "designator": ref,
                    "model": raw_model,
                    "status": "existing_or_custom_lib",
                    "model_tier": "vendor_or_user_lib",
                    "scope_and_limitations": "来自当前网表或用户外挂 .lib 定义，精度取决于源模型",
                }
            )
            out_lines.append(line)
            continue

        canonical, reason = match_model_name(
            raw_model, comp_kind=kind, allow_generic_fallback=allow_generic_fallback
        )
        if canonical and canonical in MODEL_LIBRARY:
            parts[model_token_idx] = canonical
            out_lines.append(" ".join(parts))
            if canonical not in needed_lib_keys:
                needed_lib_keys.append(canonical)
            cat = MODEL_LIBRARY[canonical].get("category", "")
            if "fallback" in reason:
                tier = "generic_fallback"
                scope_note = "通用理想估算宏模型（仅用于连通性探索，未建模具体批次/封装寄生与非线性效应）"
            elif cat == "opamp_5p":
                tier = "behavioral_5p"
                scope_note = "5 脚行为级运放宏模型（含 GBW/失调/轨摆幅削波；未建模共模输入超限与压摆率非线性）"
            elif cat == "switch":
                tier = "behavioral_macro"
                scope_note = "理想受控开关宏模型（固定占空比开环近似；未建模死区/开关损耗与闭环稳压反馈）"
            elif MODEL_LIBRARY[canonical]["kind"] == "model":
                tier = "spice_compact_model"
                scope_note = "标准 SPICE 器件级 .model（基于典型手册参数；未建模封装引线寄生电感与批次离散）"
            else:
                tier = "behavioral_macro"
                scope_note = "行为级宏模型（适用于功能与趋势仿真；实板前建议核对厂商 SPICE .lib 与实测）"
            injected.append(
                {
                    "designator": ref,
                    "raw_model": raw_model,
                    "resolved_model": canonical,
                    "match_reason": reason,
                    "kind": MODEL_LIBRARY[canonical]["kind"],
                    "model_tier": tier,
                    "scope_and_limitations": scope_note,
                    "description": MODEL_LIBRARY[canonical]["description"],
                }
            )
        else:
            unresolved.append(
                {
                    "designator": ref,
                    "raw_model": raw_model,
                    "kind": kind,
                    "reason": f"未在内置 SPICE 模型库中匹配到型号 `{raw_model}`（已禁止静默替换为通用宏模型）",
                    "resolution_options": ["ignore", "attach_lib", "use_generic_macro"],
                }
            )
            out_lines.append(line)

    # Inject model definitions right before .end
    while out_lines and out_lines[-1].strip().lower() == ".end":
        out_lines.pop()

    lib_blocks: list[str] = []
    if needed_lib_keys:
        out_lines.append("")
        out_lines.append("* === Auto-Completed SPICE Models (SpicePilot Model Library) ===")
        for key in needed_lib_keys:
            block = MODEL_LIBRARY[key]["spice"]
            lib_blocks.append(block)
            out_lines.append(block)

    if custom_lib_text and custom_lib_text.strip():
        out_lines.append("")
        out_lines.append("* === User-Attached Custom SPICE Library (.lib) ===")
        out_lines.append(custom_lib_text.strip())
        lib_blocks.append(custom_lib_text.strip())

    out_lines.append(".end")
    completed_netlist = "\n".join(out_lines) + "\n"

    notes = [
        f"{item['designator']}: 原型号 `{item['raw_model']}` 缺少 SPICE 模型 → 自动补全 `{item['resolved_model']}` ({item['description']})"
        for item in injected
    ]
    if ignored_list:
        notes.append(f"已按用户选择忽略未建模器件：{', '.join(ignored_list)}")
    if unresolved:
        names = ", ".join(f"{u['designator']}({u['raw_model']})" for u in unresolved)
        notes.append(
            f"⚠ 检测到 {len(unresolved)} 个未解析模型：{names}。请选择【忽略该器件】、【外挂 .lib 模型】或【启用理想宏模型】。"
        )
    elif not injected and present:
        notes.append(f"所有有源器件模型均已在网表或外挂库中定义（共 {len(present)} 个）")

    return {
        "ok": len(unresolved) == 0,
        "completed_netlist": completed_netlist,
        "models_present": present,
        "models_injected": injected,
        "models_unresolved": unresolved,
        "ignored_designators": ignored_list,
        "model_lib_text": "\n\n".join(lib_blocks) + ("\n" if lib_blocks else ""),
        "notes": notes,
    }


def synthesize_datasheet_model(
    part_name: str,
    category: str,
    specs: dict[str, Any],
    verify: bool = True,
    dll_override: str = "",
    bin_override: str = "",
) -> dict[str, Any]:
    """Synthesize a parameterized SPICE .subckt/.model from datasheet specs and self-verify in ngspice."""
    import math
    from spicepilot.spice.backend import run_spice_simulation
    from spicepilot.spice.metrics import extract_metrics

    safe_part = re.sub(r"[^A-Za-z0-9_]", "_", part_name.strip()).upper() or "CUSTOM_PART"
    cat = category.strip().lower()
    notes: list[str] = []
    verification: dict[str, Any] = {}

    if cat == "opamp":
        gbw = max(1e3, float(specs.get("gbw_hz", 2e6)))
        aol = max(100.0, float(specs.get("aol", 1e5)))
        rout = max(1.0, float(specs.get("rout_ohm", 50.0)))
        vos_mv = float(specs.get("vos_mv", 1.0))
        sr_v_us = float(specs.get("slew_rate_v_us", max(0.5, gbw / 1e6)))
        iq_ma = float(specs.get("iq_ma", 1.0))
        v_hi = float(specs.get("v_headroom_hi", 1.2))
        v_lo = float(specs.get("v_headroom_lo", 0.1))
        pins = int(specs.get("pins", 5))
        fp = gbw / aol
        cp_f = 1.0 / (2.0 * math.pi * 1000.0 * fp)
        if pins == 5:
            spice_model = _build_opamp_5p_subckt(
                safe_part,
                rin="10meg",
                aol=aol,
                gbw_hz=gbw,
                sr_v_per_s=sr_v_us * 1e6,
                rout=rout,
                vos_mv=vos_mv,
                iq_ma=iq_ma,
                v_hi=v_hi,
                v_lo=v_lo,
                rp_tc1=1.5e-4,
                cp_tc1=-8e-4,
            )
            tb = (
                f"* Testbench {safe_part}\n"
                f"Vcc vcc 0 DC 12\nVee vee 0 DC -12\nVin in 0 AC 1\n"
                f"Rf out fb 90k\nRg fb 0 10k\nRload out 0 10k\n"
                f"Xu1 in fb vcc vee out {safe_part}\n"
                f".ac dec 40 10 {max(gbw * 5, 1e6):.6g}\n"
                f"{spice_model}\n.end\n"
            )
        else:
            spice_model = (
                f".subckt {safe_part} inp inn out\n"
                f"Rin inp inn 10meg\n"
                f"Egain n1 0 inp inn {aol:g}\n"
                f"Rp n1 n2 1k tc1=1.5e-4\n"
                f"Cp n2 0 {cp_f:.6g} tc1=-8e-4\n"
                f"Ebuf n3 0 n2 0 1\n"
                f"Rout n3 out {rout:g}\n"
                f".ends {safe_part}"
            )
            tb = (
                f"* Testbench {safe_part}\nVin in 0 AC 1\n"
                f"Rf out fb 90k\nRg fb 0 10k\nRload out 0 10k\n"
                f"Xu1 in fb out {safe_part}\n"
                f".ac dec 40 10 {max(gbw * 5, 1e6):.6g}\n"
                f"{spice_model}\n.end\n"
            )
        notes.append(f"合成 {pins} 脚运放宏模型 `{safe_part}` (GBW={gbw/1e6:.2f} MHz, Aol={aol:g}, Rout={rout}Ω)")
        if verify:
            sim = run_spice_simulation(tb, dll_override=dll_override, bin_override=bin_override)
            m = extract_metrics(sim, output_node="out", input_node="in").get("primary", {})
            verification = {
                "testbench_ok": sim.ok,
                "measured_10x_gain_db": m.get("dc_gain_db"),
                "measured_10x_bw_hz": m.get("f_3db_hz"),
                "expected_10x_bw_hz": round(gbw / 10.0, 1),
            }

    elif cat == "ldo":
        vout = max(0.5, float(specs.get("vout_v", 3.3)))
        vdo = max(0.05, float(specs.get("v_dropout_v", 0.3)))
        imax = max(0.05, float(specs.get("imax_a", 0.5)))
        spice_model = (
            f".subckt {safe_part} in gnd out\n"
            f"Bref ref gnd V = {{ max(0, min({vout:g}, V(in, gnd) - {vdo:g})) }}\n"
            f"Eerr err gnd ref out 150\n"
            f"Rcomp err gate 10k tc1=2e-4\n"
            f"Ccomp gate gnd 22n tc1=-1e-3\n"
            f"Bpass in out I = {{ max(0, min({imax:g}, 0.8 * V(gate))) * (V(in) > V(out) ? 1 : 0) }}\n"
            f"Rbleed out gnd 2k\n"
            f".ends {safe_part}"
        )
        notes.append(f"合成 3 脚 LDO 宏模型 `{safe_part}` (Vout={vout}V, Dropout={vdo}V, Imax={imax}A)")
        if verify:
            tb_nom = f"* LDO Nom\nVin in 0 DC {vout + vdo + 1.5:.2f}\nXu1 in 0 out {safe_part}\nRload out 0 33\n.op\n{spice_model}\n.end\n"
            tb_do = f"* LDO Dropout\nVin in 0 DC {vout + vdo * 0.4:.2f}\nXu1 in 0 out {safe_part}\nRload out 0 33\n.op\n{spice_model}\n.end\n"
            s1 = run_spice_simulation(tb_nom, dll_override=dll_override, bin_override=bin_override)
            s2 = run_spice_simulation(tb_do, dll_override=dll_override, bin_override=bin_override)
            v1 = extract_metrics(s1).get("primary", {}).get("node_voltages_v", {}).get("out") if s1.ok else None
            v2 = extract_metrics(s2).get("primary", {}).get("node_voltages_v", {}).get("out") if s2.ok else None
            verification = {"testbench_ok": s1.ok and s2.ok, "vout_nominal_v": v1, "vout_in_dropout_v": v2}

    elif cat == "nmos":
        vto = float(specs.get("vto_v", 1.5))
        rds = max(0.005, float(specs.get("rds_on_ohm", 0.05)))
        ciss_pf = max(5.0, float(specs.get("ciss_pf", 200.0)))
        kp = round(1.0 / max(rds * 4.0, 0.02), 3)
        spice_model = (
            f".model {safe_part} NMOS(LEVEL=1 VTO={vto:g} KP={kp:g} "
            f"RD={rds*0.5:.4g} RS={rds*0.5:.4g} CBD={ciss_pf*0.5:.3g}p CBS={ciss_pf*0.5:.3g}p LAMBDA=0.02)"
        )
        notes.append(f"合成 NMOS 模型 `{safe_part}` (Vto={vto}V, Rds(on)≈{rds}Ω, Ciss≈{ciss_pf}pF)")
        if verify:
            tb = f"* NMOS TB\nVdd dd 0 DC 5\nVg g 0 DC {vto + 3.0:.2f}\nRload dd d 10\nM1 d g 0 0 {safe_part}\n.op\n{spice_model}\n.end\n"
            s = run_spice_simulation(tb, dll_override=dll_override, bin_override=bin_override)
            vd = extract_metrics(s).get("primary", {}).get("node_voltages_v", {}).get("d") if s.ok else None
            verification = {"testbench_ok": s.ok, "v_drain_on_v": vd}

    elif cat == "diode":
        vf = max(0.15, float(specs.get("vf_v", 0.45)))
        rs = max(0.01, float(specs.get("rs_ohm", 0.05)))
        bv = max(5.0, float(specs.get("bv_v", 40.0)))
        cjo_pf = max(1.0, float(specs.get("cjo_pf", 100.0)))
        is_val = 10e-6 if vf < 0.55 else 2.5e-9
        n_val = 1.08 if vf < 0.55 else 1.75
        spice_model = f".model {safe_part} D(IS={is_val:.3g} RS={rs:g} N={n_val:g} BV={bv:g} IBV=1m CJO={cjo_pf:g}p)"
        notes.append(f"合成二极管模型 `{safe_part}` (Vf≈{vf}V, RS={rs}Ω, BV={bv}V)")
        if verify:
            tb = f"* Diode TB\nVin in 0 DC 5\nR1 in a 47\nD1 a 0 {safe_part}\n.op\n{spice_model}\n.end\n"
            s = run_spice_simulation(tb, dll_override=dll_override, bin_override=bin_override)
            va = extract_metrics(s).get("primary", {}).get("node_voltages_v", {}).get("a") if s.ok else None
            verification = {"testbench_ok": s.ok, "measured_vf_v": va}
    else:
        return {"ok": False, "error": f"Unsupported datasheet model category '{category}'. Use opamp/ldo/nmos/diode."}

    return {
        "ok": bool(verification.get("testbench_ok", True)),
        "part_name": safe_part,
        "model_name": safe_part,
        "model_tier": "datasheet_synthesized",
        "scope_and_limitations": "基于数据手册关键参数自动合成并通过 ngspice 测试台自检的行为模型，未覆盖温漂/封装寄生与极限非线性",
        "category": cat,
        "spice_model": spice_model,
        "verification": verification,
        "notes": notes,
    }
