"""Waveform & Bode plot generator (PNG images + compact JSON series for Web UI)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from spicepilot.spice.backend import SimulationResult
from spicepilot.spice.metrics import _auto_pick_output_node, _find_vector


def _downsample(arr: np.ndarray, max_points: int = 400) -> list[float]:
    if len(arr) <= max_points:
        return [round(float(x), 7) for x in arr]
    idx = np.linspace(0, len(arr) - 1, max_points, dtype=int)
    return [round(float(arr[i]), 7) for i in idx]


def extract_chart_series(
    sim: SimulationResult,
    output_node: str | None = None,
    input_node: str | None = None,
) -> dict[str, Any]:
    """Return compact JSON-serializable chart series for frontend interactive plotting."""
    if not sim.ok:
        return {"kind": "none"}

    for plot_name, vecs in sim.plots.items():
        low = plot_name.lower()
        if low.startswith("ac") or "frequency" in vecs:
            freq = np.real(vecs["frequency"])
            out_name = output_node or _auto_pick_output_node(vecs)
            if not out_name:
                continue
            found = _find_vector(vecs, out_name)
            if not found:
                continue
            resolved_out, v_out = found
            tf = v_out
            if input_node:
                fin = _find_vector(vecs, input_node)
                if fin:
                    v_in = fin[1]
                    tf = v_out / np.where(np.abs(v_in) > 1e-18, v_in, 1e-18 + 0j)
            mag_db = 20.0 * np.log10(np.maximum(np.abs(tf), 1e-15))
            phase_deg = np.unwrap(np.angle(tf)) * (180.0 / np.pi)
            return {
                "kind": "ac",
                "output_node": resolved_out,
                "frequency_hz": _downsample(freq),
                "magnitude_db": _downsample(mag_db),
                "phase_deg": _downsample(phase_deg),
            }

        if low.startswith("tran") or "time" in vecs:
            t = np.real(vecs["time"])
            out_name = output_node or _auto_pick_output_node(vecs)
            if not out_name:
                continue
            found = _find_vector(vecs, out_name)
            if not found:
                continue
            resolved_out, v_out = found
            series: dict[str, Any] = {
                "kind": "tran",
                "output_node": resolved_out,
                "time_s": _downsample(t),
                "voltage_v": _downsample(np.real(v_out)),
            }
            if input_node:
                fin = _find_vector(vecs, input_node)
                if fin:
                    series["input_voltage_v"] = _downsample(np.real(fin[1]))
            return series

    return {"kind": "op"}


def plot_simulation(
    sim: SimulationResult,
    save_path: str | Path,
    output_node: str | None = None,
    input_node: str | None = None,
    title: str = "SpicePilot Simulation",
    baseline_sim: SimulationResult | None = None,
) -> Path | None:
    """Render a clean PNG plot (Bode or Transient), optionally overlaying baseline vs tuned."""
    if not sim.ok:
        return None

    out_path = Path(save_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    series = extract_chart_series(sim, output_node=output_node, input_node=input_node)
    base_series = (
        extract_chart_series(baseline_sim, output_node=output_node, input_node=input_node)
        if baseline_sim and baseline_sim.ok
        else None
    )

    plt.style.use("dark_background")

    if series.get("kind") == "ac":
        fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(8.5, 6.0), sharex=True, dpi=140)
        fig.patch.set_facecolor("#0f172a")
        for ax in (ax1, ax2):
            ax.set_facecolor("#1e293b")
            ax.grid(True, which="both", alpha=0.25, linestyle="--")

        if base_series and base_series.get("kind") == "ac":
            ax1.semilogx(
                base_series["frequency_hz"],
                base_series["magnitude_db"],
                linestyle="--",
                color="#94a3b8",
                linewidth=1.5,
                label="Baseline",
            )
            ax2.semilogx(
                base_series["frequency_hz"],
                base_series["phase_deg"],
                linestyle="--",
                color="#94a3b8",
                linewidth=1.5,
                label="Baseline",
            )

        ax1.semilogx(
            series["frequency_hz"],
            series["magnitude_db"],
            color="#38bdf8",
            linewidth=2.2,
            label=f"V({series['output_node']}) Tuned" if base_series else f"V({series['output_node']})",
        )
        ax1.set_ylabel("Magnitude (dB)", color="#e2e8f0")
        ax1.set_title(title, color="#f8fafc", fontsize=12, fontweight="bold")
        ax1.legend(loc="best", facecolor="#0f172a", edgecolor="#334155")

        ax2.semilogx(
            series["frequency_hz"],
            series["phase_deg"],
            color="#a78bfa",
            linewidth=2.0,
            label="Phase (deg)",
        )
        ax2.set_xlabel("Frequency (Hz)", color="#e2e8f0")
        ax2.set_ylabel("Phase (deg)", color="#e2e8f0")
        ax2.legend(loc="best", facecolor="#0f172a", edgecolor="#334155")

        fig.tight_layout()
        fig.savefig(out_path, dpi=140, facecolor=fig.get_facecolor())
        plt.close(fig)
        return out_path

    if series.get("kind") == "tran":
        fig, ax = plt.subplots(figsize=(8.5, 4.5), dpi=140)
        fig.patch.set_facecolor("#0f172a")
        ax.set_facecolor("#1e293b")
        ax.grid(True, alpha=0.25, linestyle="--")

        t_ms = np.array(series["time_s"]) * 1000.0
        if base_series and base_series.get("kind") == "tran":
            bt_ms = np.array(base_series["time_s"]) * 1000.0
            ax.plot(
                bt_ms,
                base_series["voltage_v"],
                linestyle="--",
                color="#94a3b8",
                linewidth=1.5,
                label="Baseline",
            )

        ax.plot(
            t_ms,
            series["voltage_v"],
            color="#34d399",
            linewidth=2.1,
            label=f"V({series['output_node']}) Tuned" if base_series else f"V({series['output_node']})",
        )
        if "input_voltage_v" in series:
            ax.plot(
                t_ms,
                series["input_voltage_v"],
                color="#f59e0b",
                linewidth=1.2,
                alpha=0.75,
                label="Input",
            )

        ax.set_xlabel("Time (ms)", color="#e2e8f0")
        ax.set_ylabel("Voltage (V)", color="#e2e8f0")
        ax.set_title(title, color="#f8fafc", fontsize=12, fontweight="bold")
        ax.legend(loc="best", facecolor="#0f172a", edgecolor="#334155")

        fig.tight_layout()
        fig.savefig(out_path, dpi=140, facecolor=fig.get_facecolor())
        plt.close(fig)
        return out_path

    return None
