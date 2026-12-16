"""Isolated worker process for executing SPICE netlists via libngspice (ngspice.dll).

Running ngspice.dll inside a short-lived subprocess isolates global DLL state,
prevents native crashes from terminating the host process, and enforces timeouts.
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


def run_worker(dll_path: str, netlist_path: str, out_json_path: str) -> int:
    dll_file = Path(dll_path).resolve()
    dll_dir = str(dll_file.parent)

    # Ensure ngspice finds its sibling DLLs and spinit/codemoels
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

    stdout_logs: list[str] = []
    stderr_logs: list[str] = []
    exit_triggered: list[int] = []

    @SEND_CHAR
    def _cb_char(msg: bytes, _ident: int, _userdata: Any) -> int:
        if msg:
            text = msg.decode("utf-8", errors="replace")
            if text.startswith("stderr "):
                stderr_logs.append(text[7:])
            elif text.startswith("stdout "):
                stdout_logs.append(text[7:])
            else:
                stdout_logs.append(text)
        return 0

    @SEND_STAT
    def _cb_stat(msg: bytes, _ident: int, _userdata: Any) -> int:
        return 0

    @CONTROLLED_EXIT
    def _cb_exit(status: int, _immediate: bool, _quit: bool, _ident: int, _userdata: Any) -> int:
        exit_triggered.append(status)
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

    lib.ngSpice_Init(_cb_char, _cb_stat, _cb_exit, _cb_data, _cb_init, _cb_bg, None)

    # Load netlist directly via ngSpice_Circ (avoids Windows path quoting/encoding quirks)
    netlist_lines = Path(netlist_path).read_text(encoding="utf-8").splitlines()
    encoded = [line.encode("utf-8") for line in netlist_lines]
    arr_type = ctypes.c_char_p * (len(encoded) + 1)
    circ_array = arr_type(*encoded, None)
    lib.ngSpice_Circ(circ_array)

    # Check if sourcing already produced non-const plots (e.g. via .control block)
    def _list_plots() -> list[str]:
        ptr = lib.ngSpice_AllPlots()
        names: list[str] = []
        if not ptr:
            return names
        idx = 0
        while ptr[idx]:
            names.append(ptr[idx].decode("utf-8", errors="replace"))
            idx += 1
        return names

    plots_before = [p for p in _list_plots() if p != "const"]
    if not plots_before:
        lib.ngSpice_Command(b"run")

    plots: dict[str, dict[str, Any]] = {}
    all_plots = [p for p in _list_plots() if p != "const"]

    for plot_name in all_plots:
        vec_ptr = lib.ngSpice_AllVecs(plot_name.encode("utf-8"))
        if not vec_ptr:
            continue
        plot_vecs: dict[str, Any] = {}
        idx = 0
        while vec_ptr[idx]:
            vname = vec_ptr[idx].decode("utf-8", errors="replace")
            idx += 1
            full_name = f"{plot_name}.{vname}"
            info_ptr = lib.ngGet_Vec_Info(full_name.encode("utf-8"))
            if not info_ptr:
                continue
            info = info_ptr.contents
            length = int(info.v_length)
            if length <= 0:
                continue

            # Downsample very dense outputs only if extreme (> 50000 pts)
            step = max(1, length // 20000) if length > 20000 else 1

            if (info.v_flags & VF_COMPLEX) and info.v_compdata:
                real_vals = [_safe_float(info.v_compdata[i].cx_real) for i in range(0, length, step)]
                imag_vals = [_safe_float(info.v_compdata[i].cx_imag) for i in range(0, length, step)]
                plot_vecs[vname] = {"complex": True, "real": real_vals, "imag": imag_vals}
            elif info.v_realdata:
                real_vals = [_safe_float(info.v_realdata[i]) for i in range(0, length, step)]
                plot_vecs[vname] = {"complex": False, "real": real_vals}
        if plot_vecs:
            plots[plot_name] = plot_vecs

    error_lines = [
        line
        for line in stderr_logs + stdout_logs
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

    payload = {
        "ok": bool(plots) and not exit_triggered,
        "plots": plots,
        "stdout": "\n".join(stdout_logs),
        "stderr": "\n".join(stderr_logs),
        "errors": error_lines,
        "exit_triggered": exit_triggered,
    }
    Path(out_json_path).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 4:
        print("Usage: python -m spicepilot.spice._dll_worker <dll_path> <netlist_path> <out_json_path>")
        sys.exit(2)
    sys.exit(run_worker(sys.argv[1], sys.argv[2], sys.argv[3]))
