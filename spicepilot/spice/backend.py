"""SPICE simulation runner supporting libngspice DLL (LCEDA Pro / KiCad) and ngspice CLI."""

from __future__ import annotations

import atexit
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np


CANDIDATE_DLL_PATHS = [
    r"C:\Program Files\lceda-pro-sim\ngspice.dll",
    r"C:\Program Files (x86)\lceda-pro-sim\ngspice.dll",
    r"C:\Program Files\KiCad\9.0\bin\ngspice.dll",
    r"C:\Program Files\KiCad\8.0\bin\ngspice.dll",
    r"C:\Program Files\KiCad\7.0\bin\ngspice.dll",
    r"C:\Spice64\bin_dll\ngspice.dll",
]


@dataclass
class EngineInfo:
    backend: str  # "ngspice_dll" | "ngspice_cli" | "none"
    path: str
    source: str


@dataclass
class SimulationResult:
    ok: bool
    backend: str
    elapsed_ms: float
    plots: dict[str, dict[str, np.ndarray]] = field(default_factory=dict)
    stdout: str = ""
    stderr: str = ""
    errors: list[str] = field(default_factory=list)
    netlist_used: str = ""

    def plot_names(self) -> list[str]:
        return list(self.plots.keys())

    def get_plot_by_prefix(self, prefix: str) -> tuple[str, dict[str, np.ndarray]] | None:
        prefix_l = prefix.lower()
        for name, vecs in self.plots.items():
            if name.lower().startswith(prefix_l):
                return name, vecs
        return None


def detect_ngspice_engine(
    dll_override: str = "",
    bin_override: str = "",
) -> EngineInfo:
    """Detect the best available ngspice simulation engine on the host machine."""
    # 1. Explicit DLL override or env var
    for candidate, src in [
        (dll_override, "config"),
        (os.getenv("NGSPICE_DLL_PATH", ""), "env"),
    ]:
        if candidate and Path(candidate).is_file():
            return EngineInfo(backend="ngspice_dll", path=str(Path(candidate).resolve()), source=src)

    # 2. Explicit CLI binary override or env var
    for candidate, src in [
        (bin_override, "config"),
        (os.getenv("NGSPICE_BIN_PATH", ""), "env"),
    ]:
        if candidate and Path(candidate).is_file():
            return EngineInfo(backend="ngspice_cli", path=str(Path(candidate).resolve()), source=src)

    # 3. Well-known Windows DLL locations (including 嘉立创EDA Pro 仿真插件自带 ngspice.dll)
    for candidate in CANDIDATE_DLL_PATHS:
        if Path(candidate).is_file():
            src = "lceda-pro-sim" if "lceda-pro-sim" in candidate.lower() else "system"
            return EngineInfo(backend="ngspice_dll", path=candidate, source=src)

    # 4. System ngspice CLI on PATH
    cli = shutil.which("ngspice")
    if cli:
        return EngineInfo(backend="ngspice_cli", path=cli, source="PATH")

    return EngineInfo(backend="none", path="", source="missing")


def _normalize_netlist(netlist: str, analysis_override: str | None = None) -> str:
    """Ensure the netlist has a title line, optional analysis override, and .end."""
    lines = [line.rstrip() for line in netlist.strip().splitlines()]
    if not lines:
        raise ValueError("Empty SPICE netlist.")

    # First line in SPICE is always treated as title/comment; if user started with a component
    # or directive directly, prepend a title line so ngspice does not swallow line 1!
    first = lines[0].strip()
    if first and not first.startswith("*"):
        if re.match(r"^[RrCcLlVvIiDdQqMmJjXxEeFfGgHhBbKk]\w*\s+", first) or first.startswith("."):
            lines.insert(0, "* SpicePilot Auto-Titled Netlist")

    if analysis_override:
        cleaned = []
        for line in lines:
            low = line.strip().lower()
            if low.startswith((".ac ", ".tran ", ".dc ", ".op", ".noise ")):
                cleaned.append(f"* [overridden] {line}")
            else:
                cleaned.append(line)
        lines = cleaned

    # Remove trailing .end temporarily to inject analysis_override cleanly
    has_end = False
    while lines and lines[-1].strip().lower() == ".end":
        lines.pop()
        has_end = True

    if analysis_override:
        for cmd in analysis_override.strip().splitlines():
            if cmd.strip():
                lines.append(cmd.strip())

    lines.append(".end")
    _ = has_end
    return "\n".join(lines) + "\n"


class _ResidentDllWorker:
    """Single resident Python subprocess holding an initialized ngspice.dll instance."""

    def __init__(self, dll_path: str) -> None:
        self.dll_path = dll_path
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "spicepilot.spice._dll_worker", "--daemon", dll_path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
            cwd=str(Path(__file__).resolve().parents[2]),
        )
        ready = self._readline_timeout(timeout=10.0)
        if ready is None or ready.strip() != "READY":
            self.kill()
            raise RuntimeError(f"Failed to start resident ngspice.dll worker (got: {ready!r})")

    def _readline_timeout(self, timeout: float) -> str | None:
        result_box: list[str] = []

        def _reader() -> None:
            try:
                assert self.proc.stdout is not None
                line = self.proc.stdout.readline()
                result_box.append(line)
            except Exception:
                pass

        t = threading.Thread(target=_reader, daemon=True)
        t.start()
        t.join(timeout=timeout)
        if t.is_alive():
            return None
        return result_box[0] if result_box else ""

    def is_alive(self) -> bool:
        return self.proc.poll() is None

    def execute(self, cir_path: str, out_path: str, timeout: float) -> tuple[bool, bool, str]:
        """Run one netlist on this resident worker. Returns (ok_reply, poisoned, error_msg)."""
        if not self.is_alive() or self.proc.stdin is None:
            return False, True, "Worker process exited unexpectedly."
        try:
            self.proc.stdin.write(json.dumps({"netlist_path": cir_path, "out_json_path": out_path}) + "\n")
            self.proc.stdin.flush()
        except Exception as exc:
            self.kill()
            return False, True, f"Failed writing to resident worker: {exc}"

        line = self._readline_timeout(timeout=timeout)
        if line is None:
            self.kill()
            return False, True, f"Simulation timed out after {timeout:.1f}s (possible convergence issue or overly dense timestep)."
        if not line.strip():
            self.kill()
            return False, True, "Resident ngspice worker crashed during simulation."
        try:
            ack = json.loads(line)
            poisoned = bool(ack.get("poisoned", False))
            if poisoned:
                self.kill()
            return bool(ack.get("done")), poisoned, str(ack.get("error") or "")
        except json.JSONDecodeError:
            self.kill()
            return False, True, f"Malformed worker response: {line.strip()[:120]}"

    def kill(self) -> None:
        try:
            if self.proc.poll() is None:
                if self.proc.stdin:
                    try:
                        self.proc.stdin.write("QUIT\n")
                        self.proc.stdin.flush()
                    except Exception:
                        pass
                self.proc.kill()
                self.proc.wait(timeout=2.0)
        except Exception:
            pass


class _ResidentDllPool:
    """Thread-safe pool of resident ngspice.dll worker processes (5x-10x speedup with full isolation)."""

    def __init__(self, max_workers: int = 4) -> None:
        self._max_workers = max_workers
        self._lock = threading.Lock()
        self._sem = threading.Semaphore(self._max_workers)
        self._pools: dict[str, queue.LifoQueue[_ResidentDllWorker]] = {}

    def acquire(self, dll_path: str) -> _ResidentDllWorker:
        self._sem.acquire()
        try:
            with self._lock:
                q = self._pools.setdefault(dll_path, queue.LifoQueue(maxsize=self._max_workers))
            while True:
                try:
                    worker = q.get_nowait()
                    if worker.is_alive():
                        return worker
                    worker.kill()
                except queue.Empty:
                    return _ResidentDllWorker(dll_path)
        except BaseException:
            self._sem.release()
            raise

    def release(self, worker: _ResidentDllWorker) -> None:
        try:
            if not worker.is_alive():
                worker.kill()
                return
            with self._lock:
                q = self._pools.setdefault(worker.dll_path, queue.LifoQueue(maxsize=self._max_workers))
            try:
                q.put_nowait(worker)
            except queue.Full:
                worker.kill()
        finally:
            self.release_slot()

    def release_slot(self) -> None:
        """Release a concurrency semaphore slot (used when a poisoned/crashed worker is discarded)."""
        self._sem.release()

    def shutdown(self) -> None:
        with self._lock:
            pools = list(self._pools.values())
            self._pools.clear()
        for q in pools:
            while True:
                try:
                    w = q.get_nowait()
                    w.kill()
                except queue.Empty:
                    break


_WORKER_POOL = _ResidentDllPool(max_workers=4)
atexit.register(_WORKER_POOL.shutdown)


def _run_via_dll(
    dll_path: str,
    netlist_text: str,
    timeout: float,
) -> SimulationResult:
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="spicepilot_") as tmpdir:
        cir_path = Path(tmpdir) / "circuit.cir"
        out_path = Path(tmpdir) / "result.json"
        cir_path.write_text(netlist_text, encoding="utf-8")

        worker = _WORKER_POOL.acquire(dll_path)
        ok_reply = False
        poisoned = True
        err_msg = ""
        try:
            ok_reply, poisoned, err_msg = worker.execute(str(cir_path), str(out_path), timeout=timeout)
        finally:
            if not poisoned:
                _WORKER_POOL.release(worker)
            else:
                worker.kill()
                _WORKER_POOL.release_slot()

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if not out_path.is_file():
            return SimulationResult(
                ok=False,
                backend="ngspice_dll",
                elapsed_ms=elapsed_ms,
                errors=[err_msg or f"ngspice resident worker produced no output (ok_reply={ok_reply})."],
                netlist_used=netlist_text,
            )

        raw = json.loads(out_path.read_text(encoding="utf-8"))
        plots: dict[str, dict[str, np.ndarray]] = {}
        for pname, pvecs in raw.get("plots", {}).items():
            vec_map: dict[str, np.ndarray] = {}
            for vname, vdata in pvecs.items():
                if vdata.get("complex"):
                    vec_map[vname.lower()] = np.array(vdata["real"], dtype=float) + 1j * np.array(
                        vdata["imag"], dtype=float
                    )
                else:
                    vec_map[vname.lower()] = np.array(vdata["real"], dtype=float)
            plots[pname] = vec_map

        return SimulationResult(
            ok=bool(raw.get("ok")) and bool(plots),
            backend="ngspice_dll",
            elapsed_ms=elapsed_ms,
            plots=plots,
            stdout=raw.get("stdout", ""),
            stderr=raw.get("stderr", ""),
            errors=raw.get("errors", []),
            netlist_used=netlist_text,
        )


def _parse_ascii_raw(raw_text: str) -> dict[str, dict[str, np.ndarray]]:
    """Parse ngspice ASCII raw file format produced by `ngspice -b -r ...` with filetype=ascii."""
    plots: dict[str, dict[str, np.ndarray]] = {}
    lines = raw_text.splitlines()
    i = 0
    plot_idx = 0
    while i < len(lines):
        if not lines[i].startswith("Title:"):
            i += 1
            continue
        plot_idx += 1
        plotname = f"plot{plot_idx}"
        is_complex = False
        n_vars = 0
        n_pts = 0
        var_names: list[str] = []

        while i < len(lines) and not lines[i].startswith("Values:"):
            line = lines[i]
            if line.startswith("Plotname:"):
                raw_pn = line.split(":", 1)[1].strip().lower()
                if "ac" in raw_pn:
                    plotname = f"ac{plot_idx}"
                elif "transient" in raw_pn:
                    plotname = f"tran{plot_idx}"
                elif "operating" in raw_pn:
                    plotname = f"op{plot_idx}"
                elif "noise" in raw_pn:
                    plotname = f"noise{plot_idx}"
                elif "dc" in raw_pn:
                    plotname = f"dc{plot_idx}"
            elif line.startswith("Flags:"):
                is_complex = "complex" in line.lower()
            elif line.startswith("No. Variables:"):
                n_vars = int(line.split(":", 1)[1].strip())
            elif line.startswith("No. Points:"):
                n_pts = int(line.split(":", 1)[1].strip())
            elif line.startswith("Variables:"):
                i += 1
                while i < len(lines) and not lines[i].startswith("Values:"):
                    parts = lines[i].strip().split()
                    if len(parts) >= 2:
                        var_names.append(parts[1].lower())
                    i += 1
                continue
            i += 1

        if i < len(lines) and lines[i].startswith("Values:"):
            i += 1
        if n_vars == 0 or n_pts == 0:
            continue

        data: list[list[Any]] = [[] for _ in range(n_vars)]
        pt = 0
        while pt < n_pts and i < len(lines):
            # First var line starts with index\tval
            line = lines[i].strip()
            if not line:
                i += 1
                continue
            parts = line.split()
            if len(parts) < 2:
                i += 1
                continue
            vals_this_pt = [parts[1]]
            i += 1
            for _ in range(n_vars - 1):
                while i < len(lines) and not lines[i].strip():
                    i += 1
                if i < len(lines):
                    vals_this_pt.append(lines[i].strip().split()[0])
                    i += 1
            if len(vals_this_pt) == n_vars:
                for v_idx, raw_val in enumerate(vals_this_pt):
                    if is_complex and "," in raw_val:
                        r_s, im_s = raw_val.split(",", 1)
                        data[v_idx].append(complex(float(r_s), float(im_s)))
                    else:
                        data[v_idx].append(float(raw_val.split(",")[0]))
            pt += 1

        vec_map: dict[str, np.ndarray] = {}
        for vname, arr in zip(var_names, data):
            vec_map[vname] = np.array(arr, dtype=complex if is_complex else float)
        plots[plotname] = vec_map

    return plots


def _run_via_cli(
    bin_path: str,
    netlist_text: str,
    timeout: float,
) -> SimulationResult:
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="spicepilot_cli_") as tmpdir:
        cir_path = Path(tmpdir) / "circuit.cir"
        raw_path = Path(tmpdir) / "out.raw"
        # Inject ascii rawfile option strictly before the final .end directive (never matching .ends)
        if re.search(r"(?im)^\s*\.end\s*$", netlist_text):
            injected = re.sub(
                r"(?im)^\s*\.end\s*$",
                ".options filetype=ascii\n.end",
                netlist_text,
                count=1,
            )
        else:
            injected = netlist_text.rstrip() + "\n.options filetype=ascii\n.end\n"
        cir_path.write_text(injected, encoding="utf-8")

        try:
            proc = subprocess.run(
                [bin_path, "-b", "-r", str(raw_path), str(cir_path)],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return SimulationResult(
                ok=False,
                backend="ngspice_cli",
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                errors=[f"ngspice CLI timed out after {timeout:.1f}s."],
                netlist_used=netlist_text,
            )

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        plots: dict[str, dict[str, np.ndarray]] = {}
        if raw_path.is_file():
            plots = _parse_ascii_raw(raw_path.read_text(encoding="utf-8", errors="replace"))

        errors = [
            line
            for line in (proc.stderr + "\n" + proc.stdout).splitlines()
            if any(kw in line.lower() for kw in ("error", "fatal", "aborted", "singular matrix"))
        ]
        return SimulationResult(
            ok=proc.returncode == 0 and bool(plots),
            backend="ngspice_cli",
            elapsed_ms=elapsed_ms,
            plots=plots,
            stdout=proc.stdout,
            stderr=proc.stderr,
            errors=errors,
            netlist_used=netlist_text,
        )


def run_spice_simulation(
    netlist: str,
    analysis_override: str | None = None,
    timeout: float = 15.0,
    dll_override: str = "",
    bin_override: str = "",
) -> SimulationResult:
    """Run a SPICE netlist using detected ngspice engine and return parsed numpy vectors."""
    engine = detect_ngspice_engine(dll_override=dll_override, bin_override=bin_override)
    if engine.backend == "none":
        return SimulationResult(
            ok=False,
            backend="none",
            elapsed_ms=0.0,
            errors=[
                "No ngspice engine found. Install 嘉立创EDA Pro 仿真插件 (ngspice.dll) or ngspice CLI, "
                "or set NGSPICE_DLL_PATH / NGSPICE_BIN_PATH."
            ],
            netlist_used=netlist,
        )

    normalized = _normalize_netlist(netlist, analysis_override=analysis_override)
    if engine.backend == "ngspice_dll":
        return _run_via_dll(engine.path, normalized, timeout=timeout)
    return _run_via_cli(engine.path, normalized, timeout=timeout)
