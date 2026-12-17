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
            plot_vecs: dict[str, Any] = {}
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
