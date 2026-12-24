"""Isolated worker process for executing SPICE netlists via libngspice (ngspice.dll).

Supports both one-shot mode and high-speed resident `--daemon <dll_path>` mode (5x-10x faster
by loading ngspice.dll once and resetting state between runs via `destroy all` + `remcirc`).
"""

from __future__ import annotations

import ctypes
import json
import math
import os
import sys
from pathlib import Path
from typing import Any


class NGComplex(ctypes.Structure):
    _fields_ = [("cx_real", ctypes.c_double), ("cx_imag", ctypes.c_double)]


class VectorInfo(ctypes.Structure):
    _fields_ = [
        ("v_name", ctypes.c_char_p),
        ("v_type", ctypes.c_int),
        ("v_flags", ctypes.c_short),
        ("v_realdata", ctypes.POINTER(ctypes.c_double)),
        ("v_compdata", ctypes.POINTER(NGComplex)),
        ("v_length", ctypes.c_int),
    ]


VF_REAL = 1 << 0
VF_COMPLEX = 1 << 1

SEND_CHAR = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p)
SEND_STAT = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p)
CONTROLLED_EXIT = ctypes.CFUNCTYPE(
    ctypes.c_int, ctypes.c_int, ctypes.c_bool, ctypes.c_bool, ctypes.c_int, ctypes.c_void_p
)
SEND_DATA = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p)
SEND_INIT_DATA = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p)
BG_THREAD_RUNNING = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_bool, ctypes.c_int, ctypes.c_void_p)


def _safe_float(val: float) -> float:
    if math.isnan(val) or math.isinf(val):
        return 0.0
    return float(val)


def _select_minmax_indices(
    length: int,
    signal_arrays: list[list[float]],
    max_points: int = 20000,
) -> list[int]:
    """Select strictly increasing indices preserving per-bucket Min/Max spikes across all signals."""
    if length <= max_points:
        return list(range(length))
    if not signal_arrays:
        step = max(1, length // max_points)
        idx = list(range(0, length, step))
        if idx[-1] != length - 1:
            idx.append(length - 1)
        return idx

    # Rank signals by dynamic range so switching/active nodes get highest bucket resolution
    ranked: list[tuple[float, list[float]]] = []
    for arr in signal_arrays:
        if len(arr) != length:
            continue
        span = max(arr) - min(arr)
        if math.isfinite(span) and span > 1e-12:
            ranked.append((span, arr))
    ranked.sort(key=lambda item: item[0], reverse=True)

    if not ranked:
        step = max(1, length // max_points)
        idx = list(range(0, length, step))
        if idx[-1] != length - 1:
            idx.append(length - 1)
        return idx

    keep: set[int] = {0, length - 1}
    primary = [arr for _, arr in ranked[:4]]
    secondary = [arr for _, arr in ranked[4:12]]

    # Budget buckets so total unique indices stay comfortably within max_points
    sec_budget = min(2000, len(secondary) * 400)
    prim_budget = max(2000, max_points - sec_budget - 16)
    n_buckets = max(500, min(9000, prim_budget // (2 * len(primary))))

    for b in range(n_buckets):
        s = (b * length) // n_buckets
        e = ((b + 1) * length) // n_buckets
        if e <= s:
            continue
        for arr in primary:
            sub = arr[s:e]
            v_min = min(sub)
            v_max = max(sub)
            keep.add(s + sub.index(v_min))
            keep.add(s + sub.index(v_max))

    if secondary:
        n_sec = max(100, min(400, sec_budget // (2 * len(secondary))))
        for b in range(n_sec):
            s = (b * length) // n_sec
            e = ((b + 1) * length) // n_sec
            if e <= s:
                continue
            for arr in secondary:
                sub = arr[s:e]
                keep.add(s + sub.index(min(sub)))
                keep.add(s + sub.index(max(sub)))

    sorted_idx = sorted(keep)
    if len(sorted_idx) > max_points:
        # Preserve global extrema of every signal while trimming evenly to max_points
        must_keep: set[int] = {0, length - 1}
        for _, arr in ranked:
            must_keep.add(arr.index(min(arr)))
            must_keep.add(arr.index(max(arr)))
        others = [i for i in sorted_idx if i not in must_keep]
        rem_slots = max(1, max_points - len(must_keep))
        stride = max(1, len(others) // rem_slots)
        sorted_idx = sorted(must_keep.union(others[::stride]))
    return sorted_idx


class _NgSpiceSession:
    """Holds an initialized libngspice DLL handle and runs multiple netlists cleanly."""

    def __init__(self, dll_path: str) -> None:
        dll_file = Path(dll_path).resolve()
        dll_dir = str(dll_file.parent)

        if hasattr(os, "add_dll_directory"):
            os.add_dll_directory(dll_dir)
        os.environ["PATH"] = dll_dir + os.pathsep + os.environ.get("PATH", "")
        os.environ.setdefault("SPICE_LIB_DIR", dll_dir)

        lib = ctypes.CDLL(str(dll_file))
        lib.ngSpice_Init.argtypes = [
            SEND_CHAR,
            SEND_STAT,
            CONTROLLED_EXIT,
            SEND_DATA,
            SEND_INIT_DATA,
            BG_THREAD_RUNNING,
            ctypes.c_void_p,
        ]
        lib.ngSpice_Init.restype = ctypes.c_int

        lib.ngSpice_Circ.argtypes = [ctypes.POINTER(ctypes.c_char_p)]
        lib.ngSpice_Circ.restype = ctypes.c_int

        lib.ngSpice_Command.argtypes = [ctypes.c_char_p]
        lib.ngSpice_Command.restype = ctypes.c_int

        lib.ngSpice_AllPlots.argtypes = []
        lib.ngSpice_AllPlots.restype = ctypes.POINTER(ctypes.c_char_p)

        lib.ngSpice_AllVecs.argtypes = [ctypes.c_char_p]
        lib.ngSpice_AllVecs.restype = ctypes.POINTER(ctypes.c_char_p)

        lib.ngGet_Vec_Info.argtypes = [ctypes.c_char_p]
        lib.ngGet_Vec_Info.restype = ctypes.POINTER(VectorInfo)

        self.lib = lib
        self.stdout_logs: list[str] = []
        self.stderr_logs: list[str] = []
        self.exit_triggered: list[int] = []
        self.poisoned = False

        # Keep strong references to callbacks so GC never collects them
        @SEND_CHAR
        def _cb_char(msg: bytes, _ident: int, _userdata: Any) -> int:
            if msg:
                text = msg.decode("utf-8", errors="replace")
                if text.startswith("stderr "):
                    self.stderr_logs.append(text[7:])
                elif text.startswith("stdout "):
                    self.stdout_logs.append(text[7:])
                else:
                    self.stdout_logs.append(text)
            return 0

        @SEND_STAT
        def _cb_stat(_msg: bytes, _ident: int, _userdata: Any) -> int:
            return 0

        @CONTROLLED_EXIT
        def _cb_exit(status: int, _immediate: bool, _quit: bool, _ident: int, _userdata: Any) -> int:
            self.exit_triggered.append(status)
            self.poisoned = True
            return status

        @SEND_DATA
        def _cb_data(_vec: Any, _count: int, _ident: int, _userdata: Any) -> int:
            return 0

        @SEND_INIT_DATA
        def _cb_init(_vec: Any, _ident: int, _userdata: Any) -> int:
            return 0

        @BG_THREAD_RUNNING
        def _cb_bg(_running: bool, _ident: int, _userdata: Any) -> int:
            return 0

        self._callbacks = (_cb_char, _cb_stat, _cb_exit, _cb_data, _cb_init, _cb_bg)
        lib.ngSpice_Init(*self._callbacks, None)
        self._has_run_once = False

    def _list_plots(self) -> list[str]:
        ptr = self.lib.ngSpice_AllPlots()
        names: list[str] = []
        if not ptr:
            return names
        idx = 0
        while ptr[idx]:
            names.append(ptr[idx].decode("utf-8", errors="replace"))
            idx += 1
        return names

    def run_netlist(self, netlist_path: str, out_json_path: str) -> bool:
        """Execute a single netlist and write parsed vectors to out_json_path. Returns poisoned flag."""
        if self._has_run_once:
            # Cleanly reset prior plots & circuit state inside the resident DLL
            self.lib.ngSpice_Command(b"destroy all")
            self.lib.ngSpice_Command(b"remcirc")
        self._has_run_once = True

        self.stdout_logs.clear()
        self.stderr_logs.clear()
        self.exit_triggered.clear()

        netlist_lines = Path(netlist_path).read_text(encoding="utf-8").splitlines()
        encoded = [line.encode("utf-8") for line in netlist_lines]
        arr_type = ctypes.c_char_p * (len(encoded) + 1)
        circ_array = arr_type(*encoded, None)
        self.lib.ngSpice_Circ(circ_array)

        plots_before = [p for p in self._list_plots() if p != "const"]
        if not plots_before and not self.exit_triggered:
            self.lib.ngSpice_Command(b"run")

        plots: dict[str, dict[str, Any]] = {}
        all_plots = [p for p in self._list_plots() if p != "const"]

        for plot_name in all_plots:
            vec_ptr = self.lib.ngSpice_AllVecs(plot_name.encode("utf-8"))
            if not vec_ptr:
                continue
            raw_entries: list[tuple[str, bool, int, list[float], list[float] | None]] = []
            idx = 0
            while vec_ptr[idx]:
                vname = vec_ptr[idx].decode("utf-8", errors="replace")
                idx += 1
                full_name = f"{plot_name}.{vname}"
                info_ptr = self.lib.ngGet_Vec_Info(full_name.encode("utf-8"))
                if not info_ptr:
                    continue
                info = info_ptr.contents
                length = int(info.v_length)
                if length <= 0:
                    continue

                if (info.v_flags & VF_COMPLEX) and info.v_compdata:
                    step = max(1, length // 20000) if length > 20000 else 1
                    idxs = list(range(0, length, step))
                    if idxs[-1] != length - 1:
                        idxs.append(length - 1)
                    real_vals = [_safe_float(info.v_compdata[i].cx_real) for i in idxs]
                    imag_vals = [_safe_float(info.v_compdata[i].cx_imag) for i in idxs]
                    raw_entries.append((vname, True, len(idxs), real_vals, imag_vals))
                elif info.v_realdata:
                    # Fast bulk ctypes slice copy into Python list
                    raw_real = info.v_realdata[0:length]
                    raw_entries.append((vname, False, length, raw_real, None))

            # Apply shared Min-Max envelope decimation for real vectors exceeding 20,000 points
            real_lengths = {
                length for (_vn, is_c, length, _rv, _iv) in raw_entries if not is_c and length > 20000
            }
            decim_idx_by_len: dict[int, list[int]] = {}
            axis_names = {"time", "frequency", "v-sweep", "i-sweep", "temp-sweep"}
            for rlen in real_lengths:
                sig_arrays = [
                    rv
                    for (vn, is_c, length, rv, _iv) in raw_entries
                    if not is_c and length == rlen and vn.lower() not in axis_names
                ]
                decim_idx_by_len[rlen] = _select_minmax_indices(rlen, sig_arrays, max_points=20000)

            plot_vecs: dict[str, Any] = {}
            for vname, is_complex, length, real_arr, imag_arr in raw_entries:
                if is_complex:
                    plot_vecs[vname] = {"complex": True, "real": real_arr, "imag": imag_arr}
                elif length in decim_idx_by_len:
                    keep = decim_idx_by_len[length]
                    plot_vecs[vname] = {
                        "complex": False,
                        "real": [_safe_float(real_arr[i]) for i in keep],
                    }
                else:
                    plot_vecs[vname] = {
                        "complex": False,
                        "real": [_safe_float(v) for v in real_arr],
                    }
            if plot_vecs:
                plots[plot_name] = plot_vecs

        error_lines = [
            line
            for line in self.stderr_logs + self.stdout_logs
            if any(
                kw in line.lower()
                for kw in (
                    "error",
                    "fatal",
                    "aborted",
                    "singular matrix",
                    "timestep too small",
                    "couldn't find",
                    "unknown subckt",
                    "no such",
                )
            )
        ]

        # Check if ngspice reported unrecoverable DLL state
        if any("cannot recover" in line.lower() for line in error_lines):
            self.poisoned = True

        payload = {
            "ok": bool(plots) and not self.exit_triggered,
            "plots": plots,
            "stdout": "\n".join(self.stdout_logs),
            "stderr": "\n".join(self.stderr_logs),
            "errors": error_lines,
            "exit_triggered": list(self.exit_triggered),
        }
        Path(out_json_path).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return self.poisoned


def run_worker(dll_path: str, netlist_path: str, out_json_path: str) -> int:
    session = _NgSpiceSession(dll_path)
    session.run_netlist(netlist_path, out_json_path)
    return 0


def run_daemon(dll_path: str) -> int:
    session = _NgSpiceSession(dll_path)
    sys.stdout.write("READY\n")
    sys.stdout.flush()

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        if line == "QUIT":
            break
        try:
            req = json.loads(line)
            poisoned = session.run_netlist(req["netlist_path"], req["out_json_path"])
            sys.stdout.write(json.dumps({"done": True, "poisoned": poisoned}) + "\n")
            sys.stdout.flush()
            if poisoned:
                break
        except Exception as exc:
            sys.stdout.write(json.dumps({"done": False, "poisoned": True, "error": str(exc)}) + "\n")
            sys.stdout.flush()
            break
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--daemon":
        sys.exit(run_daemon(sys.argv[2]))
    if len(sys.argv) == 4:
        sys.exit(run_worker(sys.argv[1], sys.argv[2], sys.argv[3]))
    print("Usage: python -m spicepilot.spice._dll_worker [--daemon <dll_path> | <dll_path> <netlist_path> <out_json_path>]")
    sys.exit(2)
