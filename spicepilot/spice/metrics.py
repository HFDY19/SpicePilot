"""Deterministic physical metric extraction from SPICE AC, Transient, DC, Noise, and OP simulations."""

from __future__ import annotations

from typing import Any

import numpy as np

from spicepilot.spice.backend import SimulationResult


def _find_vector(vecs: dict[str, np.ndarray], node: str) -> tuple[str, np.ndarray] | None:
    """Locate a voltage/current vector robustly (accepts 'out', 'v(out)', 'V(out)')."""
    target = node.strip().lower()
    candidates = [target]
    if target.startswith("v(") and target.endswith(")"):
        bare = target[2:-1]
        candidates.extend([bare, f"v({bare})"])
    else:
        candidates.extend([f"v({target})", target])

    for cand in candidates:
        if cand in vecs:
            return cand, vecs[cand]
    return None


def _auto_pick_output_node(vecs: dict[str, np.ndarray]) -> str | None:
    skip = {"frequency", "time", "v-sweep", "i-sweep", "temp-sweep"}
    preferred = ["out", "vout", "v_out", "vo", "load", "vload", "v(out)", "v(vout)"]
    for name in preferred:
        if name in vecs:
            return name
    for name in vecs:
        if name not in skip and not name.endswith("#branch") and not name.startswith("i("):
            return name
    return None


def _interp_log_crossing(
    freq: np.ndarray,
    y: np.ndarray,
    idx: int,
    target_y: float,
) -> tuple[float, float]:
    """Interpolate frequency and fraction at crossing between idx and idx+1."""
    denom = y[idx + 1] - y[idx]
    frac = float((target_y - y[idx]) / denom) if abs(denom) > 1e-18 else 0.0
    if freq[idx] > 0 and freq[idx + 1] > 0:
        log_f = np.log10(freq[idx]) + frac * (np.log10(freq[idx + 1]) - np.log10(freq[idx]))
        return float(10.0**log_f), frac
    return float(freq[idx] + frac * (freq[idx + 1] - freq[idx])), frac


def _extract_ac_metrics(
    vecs: dict[str, np.ndarray],
    output_node: str | None = None,
    input_node: str | None = None,
    check_freq_hz: float | None = None,
    loop_gain: bool = False,
) -> dict[str, Any]:
    freq_vec = vecs.get("frequency")
    if freq_vec is None:
        return {"error": "No frequency vector in AC plot."}
    freq = np.real(freq_vec)

    out_name = output_node or _auto_pick_output_node(vecs)
    if not out_name:
        return {"error": "Could not identify output node in AC plot."}
    found_out = _find_vector(vecs, out_name)
    if not found_out:
        return {"error": f"Output node '{out_name}' not found. Available: {sorted(vecs.keys())}"}
    resolved_out, v_out = found_out

    if input_node:
        found_in = _find_vector(vecs, input_node)
        if found_in:
            v_in = found_in[1]
            safe_in = np.where(np.abs(v_in) > 1e-18, v_in, 1e-18 + 0j)
            tf = v_out / safe_in
        else:
            tf = v_out
    else:
        tf = v_out

    mag = np.abs(tf)
    mag_db = 20.0 * np.log10(np.maximum(mag, 1e-15))
    phase_deg = np.unwrap(np.angle(tf)) * (180.0 / np.pi)

    dc_gain_linear = float(mag[0])
    dc_gain_db = float(mag_db[0])
    hf_gain_db = float(mag_db[-1])
    peak_idx = int(np.argmax(mag_db))
    peak_gain_db = float(mag_db[peak_idx])
    peak_freq_hz = float(freq[peak_idx])
    min_idx = int(np.argmin(mag_db))
    min_gain_db = float(mag_db[min_idx])
    min_freq_hz = float(freq[min_idx])

    # Auto-classify filter topology: lowpass / highpass / bandpass / notch / allpass
    dc_drop = peak_gain_db - dc_gain_db
    hf_drop = peak_gain_db - hf_gain_db
    notch_depth_db: float | None = None
    notch_freq_hz: float | None = None

    edge_min = min(dc_gain_db, hf_gain_db)
    if edge_min - min_gain_db >= 6.0 and 0 < min_idx < len(mag_db) - 1:
        filter_type = "notch"
        notch_freq_hz = round(min_freq_hz, 3)
        notch_depth_db = round(float(edge_min - min_gain_db), 3)
    elif dc_drop >= 6.0 and hf_drop >= 6.0:
        filter_type = "bandpass"
    elif dc_drop >= 6.0 and hf_drop < 3.0:
        filter_type = "highpass"
    elif hf_drop >= 3.0:
        filter_type = "lowpass"
    else:
        filter_type = "allpass"

    # Compute topology-aware passband peaking_db (never compare highpass peak to DC attenuation!)
    if filter_type == "highpass":
        peaking_db = float(peak_gain_db - hf_gain_db)
    elif filter_type == "lowpass":
        peaking_db = float(peak_gain_db - dc_gain_db)
    elif filter_type == "bandpass":
        pb_pts = mag_db[mag_db >= peak_gain_db - 3.0]
        peaking_db = float(peak_gain_db - float(np.median(pb_pts))) if len(pb_pts) >= 3 else 0.0
    elif filter_type == "notch":
        peaking_db = 0.0
    else:
        peaking_db = float(peak_gain_db - dc_gain_db)

    if filter_type == "lowpass" and abs(peaking_db) < 6.0:
        ref_db = dc_gain_db
    elif filter_type == "highpass" and abs(peaking_db) < 6.0:
        ref_db = hf_gain_db
    else:
        ref_db = peak_gain_db
    target_db = ref_db - 3.0

    f_low_3db: float | None = None
    f_high_3db: float | None = None
    phase_at_f3db: float | None = None

    # Rising -3dB crossing (before peak) -> highpass or bandpass lower cutoff
    if filter_type in ("highpass", "bandpass"):
        for i in range(0, peak_idx):
            if mag_db[i] < target_db and mag_db[i + 1] >= target_db:
                f_low_3db, frac = _interp_log_crossing(freq, mag_db, i, target_db)
                if filter_type == "highpass":
                    phase_at_f3db = float(phase_deg[i] + frac * (phase_deg[i + 1] - phase_deg[i]))
                break

    # Falling -3dB crossing (after peak or start) -> lowpass or bandpass upper cutoff
    start_idx = 0 if (filter_type == "lowpass" and abs(peaking_db) < 6.0) else peak_idx
    for i in range(start_idx, len(mag_db) - 1):
        if mag_db[i] >= target_db and mag_db[i + 1] < target_db:
            f_high_3db, frac = _interp_log_crossing(freq, mag_db, i, target_db)
            phase_at_f3db = float(phase_deg[i] + frac * (phase_deg[i + 1] - phase_deg[i]))
            break

    f_3db_hz = f_low_3db if filter_type == "highpass" else f_high_3db
    bandwidth_hz = (
        round(f_high_3db - f_low_3db, 3)
        if (f_low_3db is not None and f_high_3db is not None and f_high_3db > f_low_3db)
        else None
    )
    center_freq_hz = (
        round(float(np.sqrt(f_low_3db * f_high_3db)), 3)
        if (f_low_3db is not None and f_high_3db is not None and f_low_3db > 0)
        else (round(peak_freq_hz, 3) if filter_type == "bandpass" else None)
    )

    # Estimate rolloff slope (dB/decade) in the high-frequency tail
    rolloff_db_per_dec: float | None = None
    if len(freq) >= 5 and freq[-1] > freq[0] * 10:
        hi_f = freq[-1]
        lo_f = hi_f / 10.0
        if lo_f >= freq[0]:
            db_hi = float(np.interp(np.log10(hi_f), np.log10(np.maximum(freq, 1e-12)), mag_db))
            db_lo = float(np.interp(np.log10(lo_f), np.log10(np.maximum(freq, 1e-12)), mag_db))
            rolloff_db_per_dec = round(db_hi - db_lo, 2)

    # Unity-Gain (0 dB) Crossover & Phase; only label as open-loop Phase/Gain Margin when loop_gain is active
    is_loop = bool(loop_gain) or any(tok in resolved_out.lower() for tok in ("loop_gain", "t_loop", "open_loop", "aol"))
    f_0db_hz: float | None = None
    phase_at_0db_deg: float | None = None
    phase_margin_deg: float | None = None
    for i in range(len(mag_db) - 1):
        if mag_db[i] >= 0.0 and mag_db[i + 1] < 0.0:
            f_0db_hz, frac = _interp_log_crossing(freq, mag_db, i, 0.0)
            ph_0db = float(phase_deg[i] + frac * (phase_deg[i + 1] - phase_deg[i]))
            # Normalize phase into (-360, 0]
            while ph_0db > 0.0:
                ph_0db -= 360.0
            phase_at_0db_deg = round(ph_0db, 2)
            if is_loop:
                phase_margin_deg = round(180.0 + ph_0db, 2)
            break

    f_180_hz: float | None = None
    gain_margin_db: float | None = None
    for i in range(len(phase_deg) - 1):
        if phase_deg[i] >= -180.0 and phase_deg[i + 1] < -180.0:
            f_180_hz, frac = _interp_log_crossing(freq, phase_deg, i, -180.0)
            mag_180 = float(mag_db[i] + frac * (mag_db[i + 1] - mag_db[i]))
            if is_loop:
                gain_margin_db = round(-mag_180, 2)
            break

    result: dict[str, Any] = {
        "analysis": "ac",
        "filter_type": filter_type,
        "output_node": resolved_out,
        "freq_min_hz": float(freq[0]),
        "freq_max_hz": float(freq[-1]),
        "points": int(len(freq)),
        "dc_gain_linear": round(dc_gain_linear, 5),
        "dc_gain_db": round(dc_gain_db, 3),
        "peak_gain_db": round(peak_gain_db, 3),
        "peak_freq_hz": round(peak_freq_hz, 3),
        "peaking_db": round(peaking_db, 3),
        "f_3db_hz": round(f_3db_hz, 3) if f_3db_hz is not None else None,
        "f_low_3db_hz": round(f_low_3db, 3) if f_low_3db is not None else None,
        "f_high_3db_hz": round(f_high_3db, 3) if f_high_3db is not None else None,
        "bandwidth_hz": bandwidth_hz,
        "center_freq_hz": center_freq_hz,
        "notch_freq_hz": notch_freq_hz,
        "notch_depth_db": notch_depth_db,
        "phase_at_f3db_deg": round(phase_at_f3db, 2) if phase_at_f3db is not None else None,
        "rolloff_db_per_dec": rolloff_db_per_dec,
        "is_loop_gain": is_loop,
        "unity_gain_freq_hz": round(f_0db_hz, 3) if f_0db_hz is not None else None,
        "phase_at_0db_deg": phase_at_0db_deg,
        "phase_margin_deg": phase_margin_deg,
        "phase_180_freq_hz": round(f_180_hz, 3) if f_180_hz is not None else None,
        "gain_margin_db": gain_margin_db,
    }

    if check_freq_hz is not None and freq[0] <= check_freq_hz <= freq[-1]:
        gain_at_check = float(
            np.interp(np.log10(check_freq_hz), np.log10(np.maximum(freq, 1e-12)), mag_db)
        )
        result["gain_at_check_freq_db"] = round(gain_at_check, 3)
        result["check_freq_hz"] = check_freq_hz

    return result


def _find_edge_crossings(
    t: np.ndarray,
    v: np.ndarray,
    mid: float,
    hyst: float,
    rising: bool = True,
) -> list[float]:
    """Find hysteresis-filtered rising or falling threshold crossings with linear sub-sample interpolation."""
    crossings: list[float] = []
    if len(t) < 3:
        return crossings
    armed = (v[0] <= mid - hyst) if rising else (v[0] >= mid + hyst)
    # Catch exact boundary start if waveform begins right at mid heading in the target direction
    if rising and abs(v[0] - mid) <= max(1e-6, 0.02 * hyst) and v[1] > v[0]:
        crossings.append(float(t[0]))
    elif (not rising) and abs(v[0] - mid) <= max(1e-6, 0.02 * hyst) and v[1] < v[0]:
        crossings.append(float(t[0]))

    for i in range(len(v) - 1):
        v0, v1 = float(v[i]), float(v[i + 1])
        if rising:
            if v0 <= mid - hyst:
                armed = True
            if armed and v0 < mid <= v1:
                dv = v1 - v0
                frac = (mid - v0) / dv if abs(dv) > 1e-18 else 0.0
                crossings.append(float(t[i] + frac * (t[i + 1] - t[i])))
                armed = False
        else:
            if v0 >= mid + hyst:
                armed = True
            if armed and v0 > mid >= v1:
                dv = v1 - v0
                frac = (mid - v0) / dv if abs(dv) > 1e-18 else 0.0
                crossings.append(float(t[i] + frac * (t[i + 1] - t[i])))
                armed = False
    return crossings


def _select_steady_period_window(
    t: np.ndarray,
    v: np.ndarray,
    steady_window_frac: float = 0.25,
) -> tuple[np.ndarray, np.ndarray, int]:
    """Select steady-state window trimmed to an exact integer number of full cycles when periodic.

    Returns (t_steady, v_steady, exact_cycles).
    For switching converters with many cycles in the final 25%, stays strictly inside the final 25%.
    For lower-frequency periodic AC waveforms (e.g. 1 kHz sine over 3 ms) whose envelope is already
    settled earlier, expands back up to the settled start so >= 2 complete periods are captured.
    """
    t_end = float(t[-1])
    t_nom_start = t_end * (1.0 - steady_window_frac)
    nom_mask = t >= t_nom_start
    if int(np.sum(nom_mask)) < 5:
        nom_mask = np.ones_like(t, dtype=bool)
    t_nom, v_nom = t[nom_mask], v[nom_mask]

    def _detect_in_slice(ts: np.ndarray, vs: np.ndarray) -> tuple[list[float], float]:
        vmin, vmax = float(np.min(vs)), float(np.max(vs))
        vpp = vmax - vmin
        if vpp < 1e-5:
            return [], vpp
        mid = 0.5 * (vmax + vmin)
        hyst = 0.15 * (0.5 * vpp)
        c_rise = _find_edge_crossings(ts, vs, mid, hyst, rising=True)
        c_fall = _find_edge_crossings(ts, vs, mid, hyst, rising=False)
        best = c_rise if len(c_rise) >= len(c_fall) else c_fall
        return best, vpp

    def _is_regular_periodic(crossings: list[float]) -> bool:
        if len(crossings) < 3:
            return False
        periods = np.diff(crossings)
        mean_p = float(np.mean(periods))
        if mean_p <= 1e-12:
            return False
        return float(np.std(periods) / mean_p) <= 0.15

    # 1. Try nominal steady tail first
    cross_nom, vpp_nom = _detect_in_slice(t_nom, v_nom)
    chosen_crossings: list[float] = []
    if _is_regular_periodic(cross_nom):
        chosen_crossings = cross_nom
    else:
        # 2. If fewer than 2 full cycles in the last 25%, inspect progressively wider windows
        #    ONLY keeping cycles whose peak-to-peak amplitude and midpoint match the final cycle!
        for frac in (0.55, 0.85, 1.0):
            mask_w = t >= (t_end * (1.0 - frac))
            tw, vw = t[mask_w], v[mask_w]
            if len(tw) < 16:
                continue
            cw, vpp_w = _detect_in_slice(tw, vw)
            if not _is_regular_periodic(cw):
                continue
            # Verify earlier cycles match the last cycle's envelope (avoid pulling in startup ramp!)
            last_a, last_b = cw[-2], cw[-1]
            m_last = (tw >= last_a) & (tw <= last_b)
            if int(np.sum(m_last)) < 4:
                continue
            v_last = vw[m_last]
            ref_min, ref_max = float(np.min(v_last)), float(np.max(v_last))
            ref_vpp = max(ref_max - ref_min, 1e-9)
            ref_mid = 0.5 * (ref_max + ref_min)

            valid_start_idx = len(cw) - 2
            for idx_c in range(len(cw) - 3, -1, -1):
                mc = (tw >= cw[idx_c]) & (tw <= cw[idx_c + 1])
                if int(np.sum(mc)) < 4:
                    break
                vc = vw[mc]
                c_min, c_max = float(np.min(vc)), float(np.max(vc))
                c_vpp = c_max - c_min
                c_mid = 0.5 * (c_max + c_min)
                if abs(c_vpp - ref_vpp) / ref_vpp <= 0.12 and abs(c_mid - ref_mid) <= 0.12 * ref_vpp:
                    valid_start_idx = idx_c
                else:
                    break
            settled_cw = cw[valid_start_idx:]
            if len(settled_cw) >= 3:
                chosen_crossings = settled_cw
                break

    if len(chosen_crossings) >= 3:
        ta, tb = chosen_crossings[0], chosen_crossings[-1]
        n_cycles = len(chosen_crossings) - 1
        inner = (t > ta) & (t < tb)
        va = float(np.interp(ta, t, v))
        vb = float(np.interp(tb, t, v))
        t_trim = np.concatenate(([ta], t[inner], [tb]))
        v_trim = np.concatenate(([va], v[inner], [vb]))
        if len(t_trim) >= 8:
            return t_trim, v_trim, n_cycles

    return t_nom, v_nom, 0


def _compute_fft_thd(
    t_steady: np.ndarray,
    v_steady: np.ndarray,
    exact_cycles: int = 0,
) -> tuple[float | None, float | None]:
    """Compute fundamental frequency and Total Harmonic Distortion (THD %) on integer-period steady data."""
    if len(t_steady) < 32 or exact_cycles < 2:
        return None, None
    dur = float(t_steady[-1] - t_steady[0])
    if dur <= 1e-12:
        return None, None

    # Use trapezoidal mean on exact integer cycles for DC removal
    _trapz = getattr(np, "trapezoid", None) or np.trapz
    dc_mean = float(_trapz(v_steady, t_steady) / dur)
    ac_sig = v_steady - dc_mean
    if float(np.max(np.abs(ac_sig))) < 1e-3:
        return None, None

    n_fft = min(4096, max(256, int(2 ** np.ceil(np.log2(len(t_steady))))))
    # endpoint=False guarantees exact periodicity in DFT when window spans exact integer cycles!
    t_uni = np.linspace(t_steady[0], t_steady[-1], n_fft, endpoint=False)
    y_uni = np.interp(t_uni, t_steady, ac_sig)
    y_uni = y_uni - float(np.mean(y_uni))

    # Exact integer cycles -> rectangular window has zero leakage onto bin k = exact_cycles;
    # for many cycles (>= 8), Hann window adds extra protection against slight period jitter.
    if exact_cycles >= 8:
        spec = np.abs(np.fft.rfft(y_uni * np.hanning(n_fft)))
    else:
        spec = np.abs(np.fft.rfft(y_uni))
    freqs = np.fft.rfftfreq(n_fft, d=dur / n_fft)

    if len(spec) < 12:
        return None, None
    # Zero ONLY DC bin 0 (NEVER zero bins 1..2, which may hold the fundamental!)
    spec[0] = 0.0
    fund_idx = int(np.argmax(spec))
    if fund_idx < 1:
        return None, None
    fund_amp = float(spec[fund_idx])
    fund_hz = float(freqs[fund_idx])
    if fund_amp <= 1e-9 or fund_hz <= 0:
        return None, None

    # Sum harmonics 2..7 around h * fund_idx without overlapping fundamental bin
    harm_sq = 0.0
    search_rad = 1 if exact_cycles < 8 else 2
    for h in range(2, 8):
        target_f = fund_hz * h
        if target_f >= freqs[-1]:
            break
        h_idx = int(np.argmin(np.abs(freqs - target_f)))
        lo = max(fund_idx + 1, h_idx - search_rad)
        hi = min(len(spec), h_idx + search_rad + 1)
        if lo < hi:
            harm_sq += float(np.max(spec[lo:hi])) ** 2

    thd_pct = (np.sqrt(harm_sq) / fund_amp) * 100.0
    return round(fund_hz, 2), round(float(thd_pct), 3)


def _extract_tran_metrics(
    vecs: dict[str, np.ndarray],
    output_node: str | None = None,
    steady_window_frac: float = 0.25,
) -> dict[str, Any]:
    time_vec = vecs.get("time")
    if time_vec is None:
        return {"error": "No time vector in Transient plot."}
    t = np.real(time_vec)

    out_name = output_node or _auto_pick_output_node(vecs)
    if not out_name:
        return {"error": "Could not identify output node in Transient plot."}
    found_out = _find_vector(vecs, out_name)
    if not found_out:
        return {"error": f"Output node '{out_name}' not found. Available: {sorted(vecs.keys())}"}
    resolved_out, raw_v = found_out
    v = np.real(raw_v)

    t_end = float(t[-1])
    t_steady, v_steady, exact_cycles = _select_steady_period_window(
        t, v, steady_window_frac=steady_window_frac
    )
    _trapz = getattr(np, "trapezoid", None) or np.trapz
    dt_steady = float(t_steady[-1] - t_steady[0]) if len(t_steady) >= 2 else 0.0
    if dt_steady > 1e-18:
        v_mean = float(_trapz(v_steady, t_steady) / dt_steady)
        v_rms = float(np.sqrt(max(0.0, float(_trapz(v_steady**2, t_steady)) / dt_steady)))
    else:
        v_mean = float(np.mean(v_steady))
        v_rms = float(np.sqrt(np.mean(v_steady**2)))

    v_min_ss = float(np.min(v_steady))
    v_max_ss = float(np.max(v_steady))
    ripple_vpp = float(v_max_ss - v_min_ss)
    has_dc_ref = abs(v_mean) > max(1e-3, 0.05 * ripple_vpp)
    ripple_pct = float((ripple_vpp / abs(v_mean)) * 100.0) if has_dc_ref else 0.0

    v_peak = float(np.max(v))
    if v_mean > 0 and has_dc_ref and v[0] < 0.5 * v_mean:
        reached_90 = np.where(v >= 0.9 * v_mean)[0]
        v_post_startup = v[reached_90[0] :] if len(reached_90) > 0 else v_steady
    elif v_mean < 0 and has_dc_ref and v[0] > 0.5 * v_mean:
        reached_90 = np.where(v <= 0.9 * v_mean)[0]
        v_post_startup = v[reached_90[0] :] if len(reached_90) > 0 else v_steady
    else:
        v_post_startup = v

    v_valley = float(np.min(v_post_startup))
    overshoot_pct = (
        float(((v_peak - v_mean) / abs(v_mean)) * 100.0)
        if has_dc_ref and v_peak > v_mean
        else 0.0
    )
    undershoot_pct = (
        float(((v_mean - v_valley) / abs(v_mean)) * 100.0)
        if has_dc_ref and v_valley < v_mean
        else 0.0
    )

    rise_time_s: float | None = None
    if v_mean > 0 and has_dc_ref and v[0] < 0.1 * v_mean:
        idx_10 = np.where(v >= 0.1 * v_mean)[0]
        idx_90 = np.where(v >= 0.9 * v_mean)[0]
        if len(idx_10) > 0 and len(idx_90) > 0 and idx_90[0] >= idx_10[0]:
            rise_time_s = float(t[idx_90[0]] - t[idx_10[0]])

    settling_time_s: float | None = None
    if has_dc_ref:
        tol = max(0.02 * abs(v_mean), ripple_vpp * 0.6)
        outside = np.where(np.abs(v - v_mean) > tol)[0]
        if len(outside) > 0 and outside[-1] < len(t) - 1:
            settling_time_s = float(t[outside[-1]])
        elif len(outside) == 0:
            settling_time_s = 0.0

    fund_hz, thd_pct = _compute_fft_thd(t_steady, v_steady, exact_cycles=exact_cycles)

    return {
        "analysis": "tran",
        "output_node": resolved_out,
        "t_end_s": t_end,
        "points": int(len(t)),
        "v_steady_mean_v": round(v_mean, 5),
        "v_steady_rms_v": round(v_rms, 5),
        "ripple_vpp_v": round(ripple_vpp, 6),
        "ripple_mv": round(ripple_vpp * 1000.0, 4),
        "ripple_pct": round(ripple_pct, 3),
        "v_peak_v": round(v_peak, 5),
        "v_valley_v": round(v_valley, 5),
        "overshoot_pct": round(overshoot_pct, 3),
        "undershoot_pct": round(undershoot_pct, 3),
        "rise_time_us": round(rise_time_s * 1e6, 3) if rise_time_s is not None else None,
        "settling_time_us": round(settling_time_s * 1e6, 3) if settling_time_s is not None else None,
        "fundamental_hz": fund_hz,
        "thd_pct": thd_pct,
    }


def _extract_dc_metrics(
    vecs: dict[str, np.ndarray],
    output_node: str | None = None,
) -> dict[str, Any]:
    sweep_key = next((k for k in ("v-sweep", "i-sweep", "temp-sweep") if k in vecs), None)
    if not sweep_key:
        return _extract_op_metrics(vecs)
    x = np.real(vecs[sweep_key])
    out_name = output_node or _auto_pick_output_node(vecs)
    if not out_name:
        return {"error": "Could not identify output node in DC sweep plot."}
    found = _find_vector(vecs, out_name)
    if not found:
        return {"error": f"Output node '{out_name}' not found."}
    resolved_out, y_raw = found
    y = np.real(y_raw)
    mid = len(x) // 2
    dx = float(x[-1] - x[0]) if len(x) >= 2 else 0.0
    slope = float((y[-1] - y[0]) / dx) if abs(dx) > 1e-12 else 0.0
    return {
        "analysis": "dc",
        "sweep_var": sweep_key,
        "output_node": resolved_out,
        "points": int(len(x)),
        "sweep_min": round(float(x[0]), 5),
        "sweep_max": round(float(x[-1]), 5),
        "v_min_v": round(float(np.min(y)), 5),
        "v_max_v": round(float(np.max(y)), 5),
        "v_mid_v": round(float(y[mid]), 5),
        "avg_transfer_slope": round(slope, 5),
    }


def _extract_noise_metrics(vecs: dict[str, np.ndarray]) -> dict[str, Any]:
    out: dict[str, Any] = {"analysis": "noise"}
    for key in ("onoise_total", "inoise_total"):
        if key in vecs and len(vecs[key]) > 0:
            out[key] = float(np.real(vecs[key][0]))
    if "onoise_spectrum" in vecs and "frequency" in vecs:
        freq = np.real(vecs["frequency"])
        psd = np.real(vecs["onoise_spectrum"])
        out["onoise_peak_v_rt_hz"] = float(np.max(psd))
        _trapz = getattr(np, "trapezoid", None) or np.trapz
        if len(freq) >= 2:
            out["onoise_integrated_vrms"] = float(np.sqrt(max(0.0, float(_trapz(psd**2, freq)))))
    return out


def _extract_op_metrics(vecs: dict[str, np.ndarray]) -> dict[str, Any]:
    nodes: dict[str, float] = {}
    currents: dict[str, float] = {}
    for k, arr in vecs.items():
        val = float(np.real(arr[0])) if len(arr) > 0 else 0.0
        if k.endswith("#branch") or k.startswith("i("):
            currents[k] = round(val, 6)
        else:
            nodes[k] = round(val, 5)
    return {
        "analysis": "op",
        "node_voltages_v": nodes,
        "branch_currents_a": currents,
    }


def extract_metrics(
    sim: SimulationResult,
    output_node: str | None = None,
    input_node: str | None = None,
    check_freq_hz: float | None = None,
    loop_gain: bool = False,
) -> dict[str, Any]:
    """Extract structured metrics across all plots produced by a SimulationResult."""
    if not sim.ok:
        return {
            "ok": False,
            "backend": sim.backend,
            "elapsed_ms": round(sim.elapsed_ms, 1),
            "errors": sim.errors or ["Simulation failed with no plots produced."],
        }

    metrics_by_plot: dict[str, Any] = {}
    primary_metrics: dict[str, Any] = {}

    for plot_name, vecs in sim.plots.items():
        low = plot_name.lower()
        if "noise" in low or "onoise_spectrum" in vecs or "onoise_total" in vecs:
            m = _extract_noise_metrics(vecs)
        elif low.startswith("ac") or "frequency" in vecs:
            m = _extract_ac_metrics(
                vecs,
                output_node=output_node,
                input_node=input_node,
                check_freq_hz=check_freq_hz,
                loop_gain=loop_gain,
            )
        elif low.startswith("tran") or "time" in vecs:
            m = _extract_tran_metrics(vecs, output_node=output_node)
        elif low.startswith("dc") or any(k in vecs for k in ("v-sweep", "i-sweep", "temp-sweep")):
            m = _extract_dc_metrics(vecs, output_node=output_node)
        else:
            m = _extract_op_metrics(vecs)
        metrics_by_plot[plot_name] = m
        if not primary_metrics:
            primary_metrics = m

    return {
        "ok": True,
        "backend": sim.backend,
        "elapsed_ms": round(sim.elapsed_ms, 1),
        "plots": list(sim.plots.keys()),
        "primary": primary_metrics,
        "details": metrics_by_plot,
    }
