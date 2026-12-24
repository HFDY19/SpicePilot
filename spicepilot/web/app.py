"""FastAPI backend for the SpicePilot EDA + AI Circuit Tuning Workbench."""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, AsyncIterator

from dotenv import set_key
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from spicepilot.agent.loop import SpicePilotAgent
from spicepilot.config import (
    ProviderName,
    SpicePilotConfig,
    load_config,
    normalize_provider,
)
from spicepilot.models.factory import create_llm_client
from spicepilot.spice.analysis import (
    optimize_circuit_parameters,
    run_monte_carlo,
    run_parameter_sweep,
)
from spicepilot.spice.backend import detect_ngspice_engine, run_spice_simulation
from spicepilot.spice.boundary_rca import (
    export_reproducible_project,
    localize_root_cause,
    search_failure_boundaries,
)
from spicepilot.spice.eda_bridge import generate_bom_diff, sanitize_eda_netlist
from spicepilot.spice.lceda_topology import (
    infer_goal_plan,
    load_lceda_file,
    slice_subcircuit_topology,
    topology_to_spice,
)
from spicepilot.spice.lcsc_basic_lib import match_lcsc_basic_part
from spicepilot.spice.metrics import extract_metrics
from spicepilot.spice.model_library import (
    resolve_and_complete_models,
    synthesize_datasheet_model,
)
from spicepilot.spice.parser import validate_netlist
from spicepilot.spice.pcb_parasitics import compare_pre_post_layout
from spicepilot.spice.plotter import extract_chart_series
from spicepilot.spice.soa_stress import run_soa_derating_check
from spicepilot.tools.registry import list_example_circuits, load_example_circuit

STATIC_DIR = Path(__file__).resolve().parent / "static"
INDEX_HTML = STATIC_DIR / "index.html"
PROJECT_ROOT = Path(__file__).resolve().parents[2]

ENV_KEY_MAP: dict[ProviderName, tuple[str, str, str]] = {
    "deepseek": ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "DEEPSEEK_MODEL"),
    "openai": ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL"),
    "gemini": ("GEMINI_API_KEY", "GEMINI_BASE_URL", "GEMINI_MODEL"),
}

EXAMPLE_PRESETS: dict[str, dict[str, str]] = {
    "rc_lowpass": {
        "label": "RC低通",
        "output_node": "out",
        "input_node": "in",
        "analysis": "ac",
        "default_goal": (
            "使用 E24 标准阻容值调整 R1、C1，将一阶 RC 低通滤波器的 -3dB 截止频率精确调整至 "
            "1 kHz（允许误差 ±5%），电阻优先保持在 1k~100k 合理工程范围。"
        ),
    },
    "opamp_noninv": {
        "label": "同相运放",
        "output_node": "out",
        "input_node": "in",
        "analysis": "ac",
        "default_goal": (
            "使用 E24 标准电阻调整反馈网络 Rf、Rg，使同相放大器的通带增益达到 20 dB（10 倍，误差 ±0.3 dB），"
            "并在 10MHz GBW 运放约束下验证其 -3dB 带宽接近 1 MHz。"
        ),
    },
    "sallen_key_lpf": {
        "label": "Sallen-Key有源滤波",
        "output_node": "out",
        "input_node": "in",
        "analysis": "ac",
        "default_goal": (
            "使用 E24 标准器件调整 R1、R2、C1、C2，将二阶 Sallen-Key 低通滤波器优化为 10 kHz "
            "Butterworth 平坦响应：-3dB 截止频率在 9.5~10.5 kHz 之间，通带谐振峰 peaking < 0.3 dB。"
        ),
    },
    "buck_converter": {
        "label": "Buck电源纹波",
        "output_node": "out",
        "input_node": "",
        "analysis": "tran",
        "default_goal": (
            "优化 12V→5V Buck 输出级 LC 滤波器件（L1、C1，必要时评估 Resr），在保持稳态输出电压约 5V 的前提下，"
            "将输出纹波压低至 < 30 mV，同时确保启动过冲 < 10%。"
        ),
    },
    "ldo_regulator": {
        "label": "LDO负载瞬态",
        "output_node": "out",
        "input_node": "",
        "analysis": "tran",
        "default_goal": (
            "优化 LDO 输出电容 Cout、ESR（Resr）与补偿电容 Ccomp，在 50mA→500mA 负载阶跃下保持稳态输出约 3.3V，"
            "将瞬态下冲（undershoot）与过冲（overshoot）均压低至 < 3%（约 < 100 mV）。"
        ),
    },
}

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_ALLOWED_RUN_EXTS = {".png", ".cir", ".md", ".json", ".zip", ".csv"}
LCEDA_CASES_DIR = PROJECT_ROOT / "examples" / "lceda"
LCEDA_PANEL_HTML = PROJECT_ROOT / "lceda-extension" / "iframe" / "panel.html"


# ---------------------------------------------------------------------------
# Pydantic Request Schemas
# ---------------------------------------------------------------------------


class ProviderUpdateRequest(BaseModel):
    provider: str
    api_key: str | None = None
    base_url: str | None = None
    model: str | None = None
    save_env: bool = False
    set_default: bool = False


class ProviderTestRequest(BaseModel):
    provider: str
    model: str | None = None
    api_key: str | None = None
    base_url: str | None = None


class SimulateRequest(BaseModel):
    netlist: str
    output_node: str | None = None
    input_node: str | None = None
    analysis_override: str | None = None
    check_freq_hz: float | None = None


class AgentStreamRequest(BaseModel):
    netlist: str
    goal: str
    provider: str | None = None
    model: str | None = None
    api_key: str | None = None
    base_url: str | None = None
    output_node: str = "out"
    input_node: str | None = None
    e_series: str = "E24"
    max_steps: int | None = Field(default=None, ge=1, le=30)


class CompareRequest(BaseModel):
    netlist: str
    goal: str
    providers: list[str]
    output_node: str = "out"
    input_node: str | None = None
    e_series: str = "E24"
    max_steps: int | None = Field(default=None, ge=1, le=30)
    models: dict[str, str] | None = None


class EdaSanitizeRequest(BaseModel):
    raw_netlist: str
    default_analysis: str = ".ac dec 50 1 1meg"
    inject_ac_if_missing: bool = False


class MonteCarloRequest(BaseModel):
    netlist: str
    output_node: str = "out"
    input_node: str | None = None
    trials: int = Field(default=20, ge=3, le=100)
    r_tol_pct: float = Field(default=1.0, ge=0.0, le=50.0)
    c_tol_pct: float = Field(default=10.0, ge=0.0, le=50.0)
    l_tol_pct: float = Field(default=10.0, ge=0.0, le=50.0)
    distribution: str = "gaussian"
    spec_bounds: dict[str, dict[str, float]] | None = None
    seed: int = 42
    max_workers: int = Field(default=4, ge=1, le=8)


class SweepRequest(BaseModel):
    netlist: str
    target: str
    values: list[str] | None = None
    start: str | None = None
    stop: str | None = None
    steps: int = Field(default=6, ge=2, le=15)
    scale: str = "log"
    output_node: str = "out"
    input_node: str | None = None
    max_workers: int = Field(default=4, ge=1, le=8)


class OptimizeRequest(BaseModel):
    netlist: str
    tunable_params: list[dict[str, Any]] | None = None
    objectives: dict[str, dict[str, float]] | None = None
    spec_bounds: dict[str, dict[str, float]] | None = None
    goal: str = ""
    output_node: str = "out"
    input_node: str | None = None
    snap_e_series: str = "E24"
    prefer_lcsc_basic: bool = False
    max_evals: int = Field(default=35, ge=8, le=80)


class BomDiffRequest(BaseModel):
    initial_netlist: str
    final_netlist: str
    series: str = "E24"
    soa_result: dict[str, Any] | None = None
    rca_result: dict[str, Any] | None = None
    spec_bounds: dict[str, dict[str, float]] | None = None
    output_node: str | None = None
    input_node: str | None = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _clean_opt(val: str | None) -> str | None:
    if val is None:
        return None
    stripped = val.strip()
    return stripped if stripped else None


def _persist_provider_to_env(
    provider: ProviderName,
    api_key: str | None,
    base_url: str | None,
    model: str | None,
    set_default: bool = False,
    env_path: Path | None = None,
) -> Path:
    target = env_path or (PROJECT_ROOT / ".env")
    if not target.exists():
        target.write_text("# SpicePilot environment configuration\n", encoding="utf-8")

    key_env, url_env, model_env = ENV_KEY_MAP[provider]
    if api_key is not None and api_key.strip():
        set_key(str(target), key_env, api_key.strip())
    if base_url is not None:
        set_key(str(target), url_env, base_url.strip())
    if model is not None and model.strip():
        set_key(str(target), model_env, model.strip())
    if set_default:
        set_key(str(target), "SPICEPILOT_DEFAULT_PROVIDER", provider)
    return target


def _enriched_examples() -> list[dict[str, Any]]:
    raw_items = list_example_circuits()
    enriched: list[dict[str, Any]] = []
    preferred_order = [
        "rc_lowpass",
        "opamp_noninv",
        "sallen_key_lpf",
        "buck_converter",
        "ldo_regulator",
    ]
    order_idx = {name: i for i, name in enumerate(preferred_order)}

    for item in raw_items:
        name = item["name"]
        preset = EXAMPLE_PRESETS.get(name, {})
        enriched.append(
            {
                "name": name,
                "filename": item["filename"],
                "title": item["title"],
                "label": preset.get("label", name),
                "default_goal": preset.get(
                    "default_goal",
                    "请先执行基线仿真并分析当前电路的关键频域/时域指标，再提出并验证参数优化方案。",
                ),
                "output_node": preset.get("output_node", "out"),
                "input_node": preset.get("input_node", ""),
                "analysis": preset.get("analysis", "ac"),
            }
        )

    enriched.sort(key=lambda x: (order_idx.get(x["name"], 999), x["name"]))
    return enriched


def _to_plot_url(plot_file: str | None, runs_root: Path) -> str | None:
    if not plot_file:
        return None
    try:
        p = Path(plot_file).resolve()
        root = runs_root.resolve()
        if not p.is_relative_to(root):
            return None
        rel = p.relative_to(root)
        parts = rel.parts
        if len(parts) == 2:
            return f"/api/runs/{parts[0]}/{parts[1]}"
    except Exception:
        return None
    return None


def _runs_root(config: SpicePilotConfig) -> Path:
    out_dir = Path(config.output_dir)
    if not out_dir.is_absolute():
        return (PROJECT_ROOT / out_dir).resolve()
    return out_dir.resolve()


# ---------------------------------------------------------------------------
# FastAPI App Factory
# ---------------------------------------------------------------------------


def create_app(initial_config: SpicePilotConfig | None = None) -> FastAPI:
    app = FastAPI(
        title="SpicePilot Workbench",
        description="AI Closed-Loop SPICE Circuit Simulation & Parameter Tuning Workbench",
        version="0.1.0",
    )

    _ALLOWED_ORIGIN_RE = re.compile(
        r"^(?:https?://(?:127\.0\.0\.1|localhost)(?::\d+)?|app://.*|https://(?:pro\.)?(?:lceda\.cn|easyeda\.com))$",
        re.IGNORECASE,
    )
    # When SPICEPILOT_BRIDGE_TOKEN is enabled, protect mutating/compute/file-serving API endpoints
    _TOKEN_PROTECTED_PATHS = {
        "/api/config/provider",
        "/api/config/test",
        "/api/agent/stream",
        "/api/compare",
        "/api/montecarlo",
        "/api/sweep",
        "/api/optimize",
        "/api/lceda/export-project",
    }

    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=_ALLOWED_ORIGIN_RE.pattern,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "X-SpicePilot-Token"],
    )

    @app.middleware("http")
    async def bridge_security_middleware(request: Request, call_next: Any) -> Any:
        origin = request.headers.get("origin")
        expected_token = os.getenv("SPICEPILOT_BRIDGE_TOKEN", "").strip()
        provided = request.headers.get("x-spicepilot-token", "").strip()
        token_valid = bool(expected_token and provided and secrets.compare_digest(provided, expected_token))

        if origin:
            o_low = origin.lower()
            if o_low == "null" or o_low.startswith("file://"):
                # Require valid X-SpicePilot-Token for sandboxed/local file:// origins when token auth is enabled
                if expected_token and not token_valid and request.method != "OPTIONS":
                    return JSONResponse(
                        status_code=403,
                        content={"detail": f"Origin '{origin}' requires a valid X-SpicePilot-Token when bridge token auth is enabled."},
                    )
            elif not _ALLOWED_ORIGIN_RE.match(origin):
                return JSONResponse(
                    status_code=403,
                    content={"detail": f"Blocked untrusted cross-origin request from Origin: {origin}"},
                )

        path = request.url.path
        is_protected = path in _TOKEN_PROTECTED_PATHS or path.startswith("/api/runs/")
        if expected_token and request.method != "OPTIONS" and is_protected and not token_valid:
            return JSONResponse(
                status_code=401,
                content={"detail": "Missing or invalid X-SpicePilot-Token for protected bridge endpoint."},
            )
        return await call_next(request)

    config: SpicePilotConfig = initial_config or load_config(PROJECT_ROOT / ".env")
    # Ensure relative output_dir anchors consistently under project root
    if not Path(config.output_dir).is_absolute():
        config.output_dir = PROJECT_ROOT / config.output_dir
    config_lock = threading.Lock()
    app.state.config = config

    @app.get("/", response_class=FileResponse)
    async def serve_index() -> FileResponse:
        if not INDEX_HTML.is_file():
            raise HTTPException(status_code=404, detail="Frontend index.html not found.")
        return FileResponse(str(INDEX_HTML), media_type="text/html; charset=utf-8")

    @app.get("/api/status")
    async def api_status() -> dict[str, Any]:
        with config_lock:
            public_cfg = config.public_summary()
            dll_override = config.ngspice_dll_path
            bin_override = config.ngspice_bin_path
        engine = detect_ngspice_engine(dll_override=dll_override, bin_override=bin_override)
        return {
            "ok": True,
            "config": public_cfg,
            "engine": {
                "backend": engine.backend,
                "path": engine.path,
                "source": engine.source,
                "available": engine.backend != "none",
            },
            "examples": _enriched_examples(),
        }

    @app.post("/api/config/provider")
    async def api_update_provider(req: ProviderUpdateRequest) -> dict[str, Any]:
        try:
            prov = normalize_provider(req.provider)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        saved_env = False
        with config_lock:
            config.update_provider(
                provider=prov,
                api_key=req.api_key,
                base_url=req.base_url,
                model=req.model,
            )
            if req.set_default:
                config.default_provider = prov
            if req.save_env:
                _persist_provider_to_env(
                    provider=prov,
                    api_key=req.api_key,
                    base_url=req.base_url,
                    model=req.model,
                    set_default=req.set_default,
                )
                saved_env = True
            summary = config.public_summary()

        return {
            "ok": True,
            "provider": prov,
            "saved_env": saved_env,
            "config": summary,
        }

    @app.post("/api/config/test")
    async def api_test_provider(req: ProviderTestRequest) -> dict[str, Any]:
        try:
            prov = normalize_provider(req.provider)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        def _run_probe() -> dict[str, Any]:
            try:
                client = create_llm_client(
                    provider=prov,
                    model=_clean_opt(req.model),
                    api_key=_clean_opt(req.api_key),
                    base_url=_clean_opt(req.base_url),
                    config=config,
                )
                return client.test_connection()
            except Exception as exc:
                return {
                    "ok": False,
                    "provider": prov,
                    "model": _clean_opt(req.model) or config.providers[prov].model,
                    "error": str(exc),
                }

        return await asyncio.to_thread(_run_probe)

    @app.get("/api/examples")
    async def api_list_examples() -> dict[str, Any]:
        return {"examples": _enriched_examples()}

    @app.get("/api/examples/{name}")
    async def api_get_example(name: str) -> dict[str, Any]:
        if not _SAFE_SEGMENT_RE.match(name) or ".." in name:
            raise HTTPException(status_code=400, detail="Invalid example name.")
        try:
            netlist = load_example_circuit(name)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        stem = Path(name).stem
        preset = EXAMPLE_PRESETS.get(stem, {})
        first_line = netlist.splitlines()[0].lstrip("* ").strip() if netlist.splitlines() else stem
        return {
            "name": stem,
            "title": first_line,
            "label": preset.get("label", stem),
            "netlist": netlist,
            "default_goal": preset.get(
                "default_goal",
                "请先执行基线仿真并分析当前电路的关键频域/时域指标，再提出并验证参数优化方案。",
            ),
            "output_node": preset.get("output_node", "out"),
            "input_node": preset.get("input_node", ""),
            "analysis": preset.get("analysis", "ac"),
        }

    @app.post("/api/simulate")
    async def api_simulate(req: SimulateRequest) -> dict[str, Any]:
        if not req.netlist or not req.netlist.strip():
            raise HTTPException(status_code=400, detail="SPICE netlist cannot be empty.")

        def _run_sim() -> dict[str, Any]:
            validation = validate_netlist(req.netlist)
            sim = run_spice_simulation(
                netlist=req.netlist,
                analysis_override=_clean_opt(req.analysis_override),
                dll_override=config.ngspice_dll_path,
                bin_override=config.ngspice_bin_path,
            )
            metrics = extract_metrics(
                sim,
                output_node=_clean_opt(req.output_node),
                input_node=_clean_opt(req.input_node),
                check_freq_hz=req.check_freq_hz,
            )
            chart_series = extract_chart_series(
                sim,
                output_node=_clean_opt(req.output_node),
                input_node=_clean_opt(req.input_node),
            )
            return {
                "ok": sim.ok,
                "validation": validation,
                "metrics": metrics,
                "chart_series": chart_series,
                "errors": sim.errors,
            }

        return await asyncio.to_thread(_run_sim)

    @app.post("/api/eda/sanitize")
    async def api_eda_sanitize(req: EdaSanitizeRequest) -> dict[str, Any]:
        if not req.raw_netlist or not req.raw_netlist.strip():
            raise HTTPException(status_code=400, detail="Raw netlist cannot be empty.")
        return sanitize_eda_netlist(
            raw_netlist=req.raw_netlist,
            default_analysis=req.default_analysis,
            inject_ac_if_missing=req.inject_ac_if_missing,
        )

    @app.post("/api/monte-carlo")
    async def api_monte_carlo(req: MonteCarloRequest) -> dict[str, Any]:
        if not req.netlist or not req.netlist.strip():
            raise HTTPException(status_code=400, detail="SPICE netlist cannot be empty.")

        def _run_mc() -> dict[str, Any]:
            return run_monte_carlo(
                netlist=req.netlist,
                output_node=_clean_opt(req.output_node) or "out",
                input_node=_clean_opt(req.input_node),
                trials=req.trials,
                r_tol_pct=req.r_tol_pct,
                c_tol_pct=req.c_tol_pct,
                l_tol_pct=req.l_tol_pct,
                distribution=req.distribution,
                spec_bounds=req.spec_bounds,
                seed=req.seed,
                max_workers=req.max_workers,
                dll_override=config.ngspice_dll_path,
                bin_override=config.ngspice_bin_path,
            )

        return await asyncio.to_thread(_run_mc)

    @app.post("/api/sweep")
    async def api_sweep(req: SweepRequest) -> dict[str, Any]:
        if not req.netlist or not req.netlist.strip():
            raise HTTPException(status_code=400, detail="SPICE netlist cannot be empty.")
        target = _clean_opt(req.target)
        if not target:
            raise HTTPException(status_code=400, detail="Sweep target component or param is required.")

        def _run_sw() -> dict[str, Any]:
            try:
                return run_parameter_sweep(
                    netlist=req.netlist,
                    target=target,
                    values=req.values,
                    start=_clean_opt(req.start),
                    stop=_clean_opt(req.stop),
                    steps=req.steps,
                    scale=req.scale,
                    output_node=_clean_opt(req.output_node) or "out",
                    input_node=_clean_opt(req.input_node),
                    max_workers=req.max_workers,
                    dll_override=config.ngspice_dll_path,
                    bin_override=config.ngspice_bin_path,
                )
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}

        return await asyncio.to_thread(_run_sw)

    @app.post("/api/optimize")
    async def api_optimize(req: OptimizeRequest) -> dict[str, Any]:
        if not req.netlist or not req.netlist.strip():
            raise HTTPException(status_code=400, detail="SPICE netlist cannot be empty.")

        tunable = req.tunable_params
        objectives = req.objectives
        inferred = None
        if not tunable or not objectives:
            inferred = infer_goal_plan(
                netlist=req.netlist,
                goal=req.goal,
                output_node=_clean_opt(req.output_node) or "out",
                input_node=_clean_opt(req.input_node),
            )
            tunable = tunable or inferred["tunable_params"]
            objectives = objectives or inferred["objectives"]
        if not tunable or not objectives:
            raise HTTPException(status_code=400, detail="No tunable passive components or optimization objectives found.")

        def _run_opt() -> dict[str, Any]:
            try:
                res = optimize_circuit_parameters(
                    netlist=req.netlist,
                    tunable_params=tunable,
                    objectives=objectives,
                    output_node=_clean_opt(req.output_node) or "out",
                    input_node=_clean_opt(req.input_node),
                    snap_e_series=req.snap_e_series,
                    max_evals=req.max_evals,
                    prefer_lcsc_basic=req.prefer_lcsc_basic,
                    spec_bounds=req.spec_bounds or (inferred["spec_bounds"] if inferred else None),
                    dll_override=config.ngspice_dll_path,
                    bin_override=config.ngspice_bin_path,
                )
                if inferred:
                    res["inferred_plan"] = inferred
                return res
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}

        return await asyncio.to_thread(_run_opt)

    @app.post("/api/bom-diff")
    async def api_bom_diff(req: BomDiffRequest) -> dict[str, Any]:
        if not req.initial_netlist or not req.initial_netlist.strip():
            raise HTTPException(status_code=400, detail="Initial netlist cannot be empty.")
        if not req.final_netlist or not req.final_netlist.strip():
            raise HTTPException(status_code=400, detail="Final netlist cannot be empty.")
        return generate_bom_diff(
            initial_netlist=req.initial_netlist,
            final_netlist=req.final_netlist,
            series=req.series or "E24",
            soa_result=req.soa_result,
            rca_result=req.rca_result,
            spec_bounds=req.spec_bounds,
            output_node=_clean_opt(req.output_node),
            input_node=_clean_opt(req.input_node),
            dll_override=config.ngspice_dll_path,
            bin_override=config.ngspice_bin_path,
        )

    @app.post("/api/agent/stream")
    async def api_agent_stream(req: AgentStreamRequest) -> StreamingResponse:
        if not req.netlist or not req.netlist.strip():
            raise HTTPException(status_code=400, detail="SPICE netlist cannot be empty.")
        if not req.goal or not req.goal.strip():
            raise HTTPException(status_code=400, detail="Tuning goal cannot be empty.")

        try:
            prov = normalize_provider(req.provider or config.default_provider)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        runs_dir = _runs_root(config)

        def _enrich_event(ev: dict[str, Any]) -> dict[str, Any]:
            etype = ev.get("type")
            if etype == "tool_result":
                res = ev.get("result")
                if isinstance(res, dict) and res.get("plot_file"):
                    url = _to_plot_url(res.get("plot_file"), runs_dir)
                    if url:
                        ev = {**ev, "result": {**res, "plot_url": url}}
            elif etype == "done":
                iters = ev.get("iterations")
                if isinstance(iters, list):
                    enriched_iters = []
                    for it in iters:
                        if isinstance(it, dict) and it.get("plot_file"):
                            url = _to_plot_url(it.get("plot_file"), runs_dir)
                            enriched_iters.append({**it, "plot_url": url})
                        else:
                            enriched_iters.append(it)
                    ev = {**ev, "iterations": enriched_iters}
            return ev

        def _worker() -> None:
            def _on_event(ev: dict[str, Any]) -> None:
                loop.call_soon_threadsafe(queue.put_nowait, _enrich_event(ev))

            try:
                agent = SpicePilotAgent(
                    provider=prov,
                    model=_clean_opt(req.model),
                    api_key=_clean_opt(req.api_key),
                    base_url=_clean_opt(req.base_url),
                    config=config,
                )
                agent.run(
                    netlist=req.netlist,
                    goal=req.goal,
                    output_node=_clean_opt(req.output_node) or "out",
                    input_node=_clean_opt(req.input_node),
                    max_steps=req.max_steps,
                    e_series=req.e_series or "E24",
                    on_event=_on_event,
                )
            except Exception as exc:
                loop.call_soon_threadsafe(
                    queue.put_nowait,
                    {"type": "error", "error": str(exc)},
                )
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        thread = threading.Thread(target=_worker, daemon=True, name=f"spicepilot-sse-{prov}")
        thread.start()

        async def _event_generator() -> AsyncIterator[str]:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"
                    continue
                if item is None:
                    break
                payload = json.dumps(item, ensure_ascii=False, default=str)
                yield f"data: {payload}\n\n"

        return StreamingResponse(
            _event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.post("/api/compare")
    async def api_compare(req: CompareRequest) -> dict[str, Any]:
        if not req.netlist or not req.netlist.strip():
            raise HTTPException(status_code=400, detail="SPICE netlist cannot be empty.")
        if not req.goal or not req.goal.strip():
            raise HTTPException(status_code=400, detail="Tuning goal cannot be empty.")
        if not req.providers:
            raise HTTPException(status_code=400, detail="Select at least one provider to compare.")

        # Deduplicate and normalize providers while preserving order
        unique_providers: list[ProviderName] = []
        for raw_p in req.providers:
            try:
                p = normalize_provider(raw_p)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if p not in unique_providers:
                unique_providers.append(p)

        runs_dir = _runs_root(config)

        def _run_one(prov: ProviderName) -> dict[str, Any]:
            model_override = _clean_opt((req.models or {}).get(prov))
            try:
                agent = SpicePilotAgent(
                    provider=prov,
                    model=model_override,
                    config=config,
                )
                res = agent.run(
                    netlist=req.netlist,
                    goal=req.goal,
                    output_node=_clean_opt(req.output_node) or "out",
                    input_node=_clean_opt(req.input_node),
                    max_steps=req.max_steps,
                    e_series=req.e_series or "E24",
                )
                baseline_iter = res.iterations[0] if res.iterations else None
                final_iter = res.iterations[-1] if res.iterations else None
                enriched_iters = []
                for it in res.iterations:
                    url = _to_plot_url(it.get("plot_file"), runs_dir) if isinstance(it, dict) else None
                    enriched_iters.append({**it, "plot_url": url} if url else it)

                return {
                    "ok": res.ok,
                    "provider": res.provider,
                    "model": res.model,
                    "run_id": res.run_id,
                    "steps_taken": res.steps_taken,
                    "total_simulations": res.total_simulations,
                    "simulations": res.total_simulations,
                    "total_tokens": res.total_tokens,
                    "elapsed_s": round(res.elapsed_s, 2),
                    "baseline_metrics": baseline_iter.get("metrics") if baseline_iter else None,
                    "metrics": final_iter.get("metrics") if final_iter else None,
                    "baseline_chart_series": baseline_iter.get("chart_series") if baseline_iter else None,
                    "chart_series": final_iter.get("chart_series") if final_iter else None,
                    "final_netlist": res.final_netlist,
                    "report_markdown": res.report_markdown,
                    "iterations": enriched_iters,
                    "error": res.error,
                }
            except Exception as exc:
                return {
                    "ok": False,
                    "provider": prov,
                    "model": model_override or config.providers[prov].model,
                    "run_id": "",
                    "steps_taken": 0,
                    "total_simulations": 0,
                    "simulations": 0,
                    "total_tokens": 0,
                    "elapsed_s": 0.0,
                    "baseline_metrics": None,
                    "metrics": None,
                    "baseline_chart_series": None,
                    "chart_series": None,
                    "final_netlist": req.netlist,
                    "report_markdown": "",
                    "iterations": [],
                    "error": str(exc),
                }

        def _run_all() -> list[dict[str, Any]]:
            with ThreadPoolExecutor(max_workers=min(3, len(unique_providers))) as pool:
                return list(pool.map(_run_one, unique_providers))

        results = await asyncio.to_thread(_run_all)
        return {
            "ok": any(r["ok"] for r in results),
            "goal": req.goal,
            "output_node": _clean_opt(req.output_node) or "out",
            "results": results,
        }

    @app.get("/api/runs/{run_id}/{filename}")
    async def api_serve_run_artifact(run_id: str, filename: str) -> FileResponse:
        if (
            not _SAFE_SEGMENT_RE.match(run_id)
            or not _SAFE_SEGMENT_RE.match(filename)
            or ".." in run_id
            or ".." in filename
        ):
            raise HTTPException(status_code=400, detail="Invalid artifact path.")

        ext = Path(filename).suffix.lower()
        if ext not in _ALLOWED_RUN_EXTS:
            raise HTTPException(status_code=403, detail="File type not permitted.")

        root = _runs_root(config)
        target = (root / run_id / filename).resolve()
        if not target.is_relative_to(root):
            raise HTTPException(status_code=403, detail="Path traversal denied.")
        if not target.is_file():
            raise HTTPException(status_code=404, detail="Run artifact not found.")

        media_map = {
            ".png": "image/png",
            ".cir": "text/plain; charset=utf-8",
            ".md": "text/markdown; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".zip": "application/zip",
            ".csv": "text/csv; charset=utf-8",
        }
        return FileResponse(str(target), media_type=media_map.get(ext, "application/octet-stream"))

    # ------------------------------------------------------------------
    # LCEDA Pro (.eext) Native Extension Bridge Endpoints
    # ------------------------------------------------------------------
    @app.get("/lceda-panel")
    async def serve_lceda_panel() -> FileResponse:
        if not LCEDA_PANEL_HTML.is_file():
            raise HTTPException(status_code=404, detail="LCEDA panel HTML not found.")
        return FileResponse(str(LCEDA_PANEL_HTML), media_type="text/html; charset=utf-8")

    @app.get("/api/lceda/cases")
    async def api_lceda_cases() -> dict[str, Any]:
        cases: list[dict[str, Any]] = []
        if LCEDA_CASES_DIR.is_dir():
            for p in sorted(LCEDA_CASES_DIR.glob("*.json")):
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    cases.append(
                        {
                            "id": p.stem,
                            "filename": p.name,
                            "label": data.get("title") or p.stem,
                            "document_name": data.get("document_name", p.name),
                            "analysis_mode": data.get("analysis_mode", "ac"),
                            "default_goal": data.get("default_goal", ""),
                        }
                    )
                except Exception:
                    continue
        return {"ok": True, "cases": cases}

    @app.get("/api/lceda/cases/{case_id}")
    async def api_lceda_case_detail(case_id: str) -> dict[str, Any]:
        if not _SAFE_SEGMENT_RE.match(case_id) or ".." in case_id:
            raise HTTPException(status_code=400, detail="Invalid case id.")
        path = LCEDA_CASES_DIR / f"{Path(case_id).stem}.json"
        if not path.is_file():
            raise HTTPException(status_code=404, detail=f"LCEDA case '{case_id}' not found.")
        topo = load_lceda_file(path)
        return {"ok": True, "id": path.stem, "topology": topo}

    @app.post("/api/lceda/parse-topology")
    async def api_lceda_parse_topology(payload: dict[str, Any]) -> dict[str, Any]:
        topo = payload.get("topology")
        if not isinstance(topo, dict):
            raise HTTPException(status_code=400, detail="Missing 'topology' object.")
        return topology_to_spice(
            topology=topo,
            goal=str(payload.get("goal") or ""),
            input_net=_clean_opt(payload.get("input_node")),
            output_net=_clean_opt(payload.get("output_node")),
            explicit_analysis=_clean_opt(payload.get("analysis_mode")),
            allow_generic_fallback=bool(payload.get("allow_generic_fallback", False)),
            custom_lib_text=str(payload.get("custom_lib_text") or ""),
            ignored_designators=payload.get("ignored_designators"),
        )

    @app.post("/api/lceda/infer-goal")
    async def api_lceda_infer_goal(payload: dict[str, Any]) -> dict[str, Any]:
        net = str(payload.get("netlist") or "")
        if not net.strip():
            raise HTTPException(status_code=400, detail="Empty netlist.")
        plan = infer_goal_plan(
            netlist=net,
            goal=str(payload.get("goal") or ""),
            output_node=_clean_opt(payload.get("output_node")) or "out",
            input_node=_clean_opt(payload.get("input_node")),
        )
        return {"ok": True, **plan}

    @app.post("/api/lceda/complete-models")
    async def api_lceda_complete_models(payload: dict[str, Any]) -> dict[str, Any]:
        net = str(payload.get("netlist") or "")
        if not net.strip():
            raise HTTPException(status_code=400, detail="Empty netlist.")
        return resolve_and_complete_models(
            net,
            allow_generic_fallback=bool(payload.get("allow_generic_fallback", False)),
            custom_lib_text=str(payload.get("custom_lib_text") or ""),
            ignored_designators=payload.get("ignored_designators"),
        )

    @app.post("/api/lceda/analyze")
    async def api_lceda_analyze(payload: dict[str, Any]) -> dict[str, Any]:
        net = str(payload.get("netlist") or "")
        if not net.strip():
            raise HTTPException(status_code=400, detail="Empty netlist.")
        out_node = _clean_opt(payload.get("output_node")) or "out"
        in_node = _clean_opt(payload.get("input_node"))
        spec_bounds = payload.get("spec_bounds")
        topo_map = payload.get("topology_map")

        def _run() -> dict[str, Any]:
            # If caller omitted spec_bounds, derive from goal first, then fallback to ±8% around nominal
            bounds = spec_bounds
            if not bounds and str(payload.get("goal") or "").strip():
                bounds = infer_goal_plan(
                    netlist=net,
                    goal=str(payload.get("goal") or ""),
                    output_node=out_node,
                    input_node=in_node,
                ).get("spec_bounds")
            if not bounds:
                sim0 = run_spice_simulation(
                    net, dll_override=config.ngspice_dll_path, bin_override=config.ngspice_bin_path
                )
                m0 = extract_metrics(sim0, output_node=out_node, input_node=in_node).get("primary", {})
                if m0.get("analysis") == "ac" and m0.get("f_3db_hz"):
                    fc = float(m0["f_3db_hz"])
                    bounds = {"f_3db_hz": {"min": round(fc * 0.92, 2), "max": round(fc * 1.08, 2)}}
                elif m0.get("analysis") == "tran":
                    v = float(m0.get("v_steady_mean_v") or 5.0)
                    bounds = {
                        "v_steady_mean_v": {"min": round(v * 0.95, 3), "max": round(v * 1.05, 3)},
                        "ripple_mv": {"max": 30.0},
                    }
                else:
                    bounds = {}

            b_res = search_failure_boundaries(
                netlist=net,
                spec_bounds=bounds,
                output_node=out_node,
                input_node=in_node,
                r_tol_pct=float(payload.get("r_tol_pct", 5.0)),
                c_tol_pct=float(payload.get("c_tol_pct", 10.0)),
                l_tol_pct=float(payload.get("l_tol_pct", 10.0)),
                dll_override=config.ngspice_dll_path,
                bin_override=config.ngspice_bin_path,
            )
            if not b_res.get("ok"):
                return {"ok": False, "error": b_res.get("error", "Boundary search failed.")}
            rca = localize_root_cause(
                netlist=net,
                boundary_result=b_res,
                spec_bounds=bounds,
                topology_map=topo_map,
            )
            return {"ok": True, "boundaries": b_res, "rca": rca}

        return await asyncio.to_thread(_run)

    @app.post("/api/lceda/export-project")
    async def api_lceda_export_project(payload: dict[str, Any]) -> dict[str, Any]:
        init_net = str(payload.get("initial_netlist") or "")
        final_net = str(payload.get("final_netlist") or init_net)
        if not init_net.strip():
            raise HTTPException(status_code=400, detail="initial_netlist is required.")
        root = _runs_root(config)
        root.mkdir(parents=True, exist_ok=True)

        def _exp() -> dict[str, Any]:
            res = export_reproducible_project(
                output_dir=root,
                project_name=str(payload.get("project_name") or "lceda_repro"),
                initial_netlist=init_net,
                final_netlist=final_net,
                goal=str(payload.get("goal") or ""),
                output_node=_clean_opt(payload.get("output_node")) or "out",
                input_node=_clean_opt(payload.get("input_node")),
                topology=payload.get("topology"),
                model_completion=payload.get("model_completion"),
                boundary_before=payload.get("boundary_before"),
                boundary_after=payload.get("boundary_after"),
                rca_result=payload.get("rca_result"),
                soa_result=payload.get("soa_result"),
                spec_bounds=payload.get("spec_bounds"),
                report_markdown=str(payload.get("report_markdown") or ""),
                e_series=str(payload.get("e_series") or "E24"),
                dll_override=config.ngspice_dll_path,
                bin_override=config.ngspice_bin_path,
            )
            res["download_url"] = f"/api/lceda/download/{res['zip_filename']}"
            return res

        return await asyncio.to_thread(_exp)

    @app.get("/api/lceda/download/{zip_filename}")
    async def api_lceda_download(zip_filename: str) -> FileResponse:
        if not _SAFE_SEGMENT_RE.match(zip_filename) or ".." in zip_filename or not zip_filename.endswith(".zip"):
            raise HTTPException(status_code=400, detail="Invalid zip filename.")
        root = _runs_root(config)
        target = (root / zip_filename).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise HTTPException(status_code=404, detail="Reproducible package not found.")
        return FileResponse(str(target), media_type="application/zip", filename=zip_filename)

    @app.post("/api/lceda/slice")
    async def api_lceda_slice(payload: dict[str, Any]) -> dict[str, Any]:
        topo = payload.get("topology")
        if not isinstance(topo, dict):
            raise HTTPException(status_code=400, detail="Missing 'topology' object.")
        return slice_subcircuit_topology(
            topology=topo,
            selected_primitive_ids=payload.get("selected_primitive_ids"),
            target_net=_clean_opt(payload.get("target_net")),
            max_hops=int(payload.get("max_hops", 2)),
        )

    @app.post("/api/lceda/soa-check")
    async def api_lceda_soa_check(payload: dict[str, Any]) -> dict[str, Any]:
        net = str(payload.get("netlist") or "")
        if not net.strip():
            raise HTTPException(status_code=400, detail="Empty netlist.")
        return await asyncio.to_thread(
            run_soa_derating_check,
            netlist=net,
            topology_map=payload.get("topology_map"),
            max_v_ratio=float(payload.get("max_v_ratio", 0.70)),
            max_p_ratio=float(payload.get("max_p_ratio", 0.50)),
            dll_override=config.ngspice_dll_path,
            bin_override=config.ngspice_bin_path,
        )

    @app.post("/api/lceda/lcsc-match")
    async def api_lceda_lcsc_match(payload: dict[str, Any]) -> dict[str, Any]:
        kind = str(payload.get("kind") or "R")
        value = str(payload.get("value") or "")
        if not value.strip():
            raise HTTPException(status_code=400, detail="Missing value.")
        return match_lcsc_basic_part(
            kind=kind,
            value_str=value,
            min_voltage_v=float(payload.get("min_voltage_v", 0.0)),
            min_power_w=float(payload.get("min_power_w", 0.0)),
            min_current_a=float(payload.get("min_current_a", 0.0)),
            prefer_c0g=bool(payload.get("prefer_c0g", False)),
        )

    @app.post("/api/lceda/synthesize-model")
    async def api_lceda_synthesize_model(payload: dict[str, Any]) -> dict[str, Any]:
        part_name = str(payload.get("part_name") or "").strip()
        category = str(payload.get("category") or "opamp").strip()
        specs = payload.get("specs") or {}
        if not part_name:
            raise HTTPException(status_code=400, detail="part_name is required.")
        return await asyncio.to_thread(
            synthesize_datasheet_model,
            part_name=part_name,
            category=category,
            specs=specs,
            verify=bool(payload.get("verify", True)),
            dll_override=config.ngspice_dll_path,
            bin_override=config.ngspice_bin_path,
        )

    @app.post("/api/lceda/pcb-parasitics")
    async def api_lceda_pcb_parasitics(payload: dict[str, Any]) -> dict[str, Any]:
        net = str(payload.get("netlist") or "")
        trace_specs = payload.get("trace_specs") or []
        if not net.strip() or not trace_specs:
            raise HTTPException(status_code=400, detail="Both netlist and trace_specs are required.")
        return await asyncio.to_thread(
            compare_pre_post_layout,
            netlist=net,
            trace_specs=trace_specs,
            output_node=_clean_opt(payload.get("output_node")) or "out",
            input_node=_clean_opt(payload.get("input_node")),
            dll_override=config.ngspice_dll_path,
            bin_override=config.ngspice_bin_path,
        )

    return app


app = create_app()
