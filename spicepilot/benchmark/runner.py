"""Benchmark suite and multi-provider runner for SpicePilot."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from spicepilot.agent.loop import SpicePilotAgent
from spicepilot.config import SpicePilotConfig, load_config, normalize_provider
from spicepilot.spice.backend import run_spice_simulation
from spicepilot.spice.metrics import extract_metrics
from spicepilot.tools.registry import load_example_circuit


@dataclass(frozen=True)
class MetricCheck:
    """Single quantitative pass/fail threshold check on an extracted SPICE metric."""

    metric: str
    min_val: float | None = None
    max_val: float | None = None
    unit: str = ""
    label: str = ""

    def format_target(self) -> str:
        u = f" {self.unit}" if self.unit else ""
        if self.min_val is not None and self.max_val is not None:
            return f"{self.min_val:g} ~ {self.max_val:g}{u}"
        if self.min_val is not None:
            return f">= {self.min_val:g}{u}"
        if self.max_val is not None:
            return f"<= {self.max_val:g}{u}"
        return "any"


@dataclass(frozen=True)
class BenchmarkCase:
    """Definition of a single circuit-tuning benchmark case."""

    name: str
    example: str
    goal: str
    output_node: str = "out"
    input_node: str | None = None
    e_series: str = "E24"
    analysis: str = "ac"
    checks: tuple[MetricCheck, ...] = field(default_factory=tuple)


BENCHMARK_CASES: list[BenchmarkCase] = [
    BenchmarkCase(
        name="rc_lowpass",
        example="rc_lowpass",
        goal="将一阶 RC 低通滤波器的 -3dB 截止频率调至 1 kHz（允许误差 ±5%），使用 E24 标准阻容值",
        output_node="out",
        input_node="in",
        e_series="E24",
        analysis="ac",
        checks=(
            MetricCheck(
                metric="f_3db_hz",
                min_val=950.0,
                max_val=1050.0,
                unit="Hz",
                label="-3dB Cutoff",
            ),
        ),
    ),
    BenchmarkCase(
        name="opamp_noninv",
        example="opamp_noninv",
        goal="将同相运放放大器的直流增益调至 20 dB（10倍，允许误差 ±0.5 dB），使用 E24 标准电阻并验证 -3dB 带宽",
        output_node="out",
        input_node="in",
        e_series="E24",
        analysis="ac",
        checks=(
            MetricCheck(
                metric="dc_gain_db",
                min_val=19.5,
                max_val=20.5,
                unit="dB",
                label="DC Gain",
            ),
        ),
    ),
    BenchmarkCase(
        name="sallen_key_lpf",
        example="sallen_key_lpf",
        goal="将二阶 Sallen-Key 低通滤波器调至 10 kHz 巴特沃斯平坦响应（-3dB 截止频率在 9.2kHz~10.8kHz，通带峰值 peaking_db < 0.5 dB），使用 E24 标准件",
        output_node="out",
        input_node="in",
        e_series="E24",
        analysis="ac",
        checks=(
            MetricCheck(
                metric="f_3db_hz",
                min_val=9200.0,
                max_val=10800.0,
                unit="Hz",
                label="-3dB Cutoff",
            ),
            MetricCheck(
                metric="peaking_db",
                max_val=0.5,
                unit="dB",
                label="Passband Peaking",
            ),
        ),
    ),
    BenchmarkCase(
        name="buck_converter",
        example="buck_converter",
        goal="将 12V 转 5V Buck 输出滤波级的稳态输出纹波降至 30 mV 以下，同时保持稳态输出电压在 4.75V~5.15V 且过冲低于 15%",
        output_node="out",
        input_node=None,
        e_series="E24",
        analysis="tran",
        checks=(
            MetricCheck(
                metric="ripple_mv",
                max_val=30.0,
                unit="mV",
                label="Steady Ripple",
            ),
            MetricCheck(
                metric="v_steady_mean_v",
                min_val=4.75,
                max_val=5.15,
                unit="V",
                label="Steady Output Voltage",
            ),
            MetricCheck(
                metric="overshoot_pct",
                max_val=15.0,
                unit="%",
                label="Overshoot",
            ),
        ),
    ),
    BenchmarkCase(
        name="ldo_regulator",
        example="ldo_regulator",
        goal="优化 5V 转 3.3V LDO 负载阶跃响应，使稳态电压保持在 3.2V~3.4V 且过冲和下冲均低于 12%",
        output_node="out",
        input_node=None,
        e_series="E24",
        analysis="tran",
        checks=(
            MetricCheck(
                metric="v_steady_mean_v",
                min_val=3.2,
                max_val=3.4,
                unit="V",
                label="Steady Output Voltage",
            ),
            MetricCheck(
                metric="overshoot_pct",
                max_val=12.0,
                unit="%",
                label="Overshoot",
            ),
            MetricCheck(
                metric="undershoot_pct",
                max_val=12.0,
                unit="%",
                label="Undershoot",
            ),
        ),
    ),
]

BENCHMARK_CASES_BY_NAME: dict[str, BenchmarkCase] = {
    case.name: case for case in BENCHMARK_CASES
}


def get_benchmark_case(name: str) -> BenchmarkCase:
    """Look up a benchmark case by name (case-insensitive)."""
    key = name.strip().lower()
    if key not in BENCHMARK_CASES_BY_NAME:
        available = ", ".join(BENCHMARK_CASES_BY_NAME.keys())
        raise ValueError(f"Unknown benchmark case '{name}'. Available: {available}")
    return BENCHMARK_CASES_BY_NAME[key]


def _lookup_metric(final_metrics: dict[str, Any], key: str) -> Any:
    """Locate a metric value in either a full extract_metrics() dict or a flat primary dict."""
    primary = final_metrics.get("primary")
    if isinstance(primary, dict) and key in primary:
        return primary[key]
    if key in final_metrics:
        return final_metrics[key]
    details = final_metrics.get("details")
    if isinstance(details, dict):
        for plot_metrics in details.values():
            if isinstance(plot_metrics, dict) and key in plot_metrics:
                return plot_metrics[key]
    return None


def evaluate_case_metrics(
    case: BenchmarkCase,
    final_metrics: dict[str, Any] | None,
) -> tuple[bool, list[str]]:
    """Evaluate a case's quantitative checks against extracted simulation metrics."""
    if not final_metrics or not isinstance(final_metrics, dict):
        return False, ["[FAIL] No simulation metrics available."]

    if final_metrics.get("ok") is False:
        errors = final_metrics.get("errors") or ["Simulation failed."]
        err_text = "; ".join(str(e) for e in errors) if isinstance(errors, list) else str(errors)
        return False, [f"[FAIL] Simulation failed: {err_text}"]

    primary = final_metrics.get("primary")
    if isinstance(primary, dict) and "error" in primary and len(primary) == 1:
        return False, [f"[FAIL] Metric extraction error: {primary['error']}"]

    if "error" in final_metrics and "primary" not in final_metrics:
        return False, [f"[FAIL] Metric extraction error: {final_metrics['error']}"]

    all_passed = True
    breakdown: list[str] = []

    for chk in case.checks:
        val = _lookup_metric(final_metrics, chk.metric)
        target_str = chk.format_target()
        unit_suffix = f" {chk.unit}" if chk.unit else ""

        if val is None or not isinstance(val, (int, float)):
            all_passed = False
            breakdown.append(
                f"[FAIL] {chk.metric}: missing (target: {target_str})"
            )
            continue

        fval = float(val)
        passed = True
        if chk.min_val is not None and fval < chk.min_val:
            passed = False
        if chk.max_val is not None and fval > chk.max_val:
            passed = False

        if not passed:
            all_passed = False
        tag = "PASS" if passed else "FAIL"
        breakdown.append(
            f"[{tag}] {chk.metric} = {fval:g}{unit_suffix} (target: {target_str})"
        )

    return all_passed, breakdown


def _verify_final_netlist_metrics(
    case: BenchmarkCase,
    final_netlist: str,
    fallback_metrics: dict[str, Any] | None,
    config: SpicePilotConfig,
) -> dict[str, Any]:
    """Deterministically re-verify the final netlist on ngspice for fair cross-model scoring."""
    if final_netlist and final_netlist.strip():
        sim = run_spice_simulation(
            netlist=final_netlist,
            dll_override=config.ngspice_dll_path,
            bin_override=config.ngspice_bin_path,
        )
        verified = extract_metrics(
            sim,
            output_node=case.output_node,
            input_node=case.input_node,
        )
        if verified.get("ok"):
            return verified
        if fallback_metrics is None:
            return verified
    return fallback_metrics or {"ok": False, "errors": ["No simulation output produced."]}


def render_benchmark_markdown(report_dict: dict[str, Any]) -> str:
    """Render a multi-provider benchmark report dictionary to structured Markdown."""
    bench_id = report_dict.get("benchmark_id", "benchmark")
    created_at = report_dict.get("created_at", "")
    max_steps = report_dict.get("max_steps", 8)
    case_names: list[str] = report_dict.get("cases_requested", [])
    providers_data: dict[str, dict[str, Any]] = report_dict.get("providers", {})

    lines: list[str] = [
        f"# SpicePilot Benchmark Report (`{bench_id}`)",
        "",
        f"- **Generated At**: {created_at}",
        f"- **Max Steps per Case**: `{max_steps}`",
        f"- **Test Cases ({len(case_names)})**: {', '.join(f'`{c}`' for c in case_names)}",
        "",
        "## Provider Summary",
        "",
        "| Provider | Model | Status | Pass Rate | Passed / Total | Avg Sims | Avg Tokens | Avg Latency (s) |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |",
    ]

    for prov, pdata in providers_data.items():
        status = "OK" if pdata.get("configured", True) else "UNCONFIGURED"
        pass_rate = f"{pdata.get('pass_rate', 0.0):.1f}%"
        passed_str = f"{pdata.get('passed_cases', 0)}/{pdata.get('total_cases', 0)}"
        avg_sims = f"{pdata.get('avg_simulations', 0.0):.2f}"
        avg_tokens = f"{pdata.get('avg_tokens', 0.0):.0f}"
        avg_lat = f"{pdata.get('avg_latency_s', 0.0):.2f}"
        lines.append(
            f"| `{prov}` | `{pdata.get('model', '')}` | {status} | {pass_rate} | {passed_str} | {avg_sims} | {avg_tokens} | {avg_lat} |"
        )

    if providers_data and case_names:
        lines.extend(["", "## Case-by-Case Matrix", ""])
        prov_keys = list(providers_data.keys())
        header = "| Case | " + " | ".join(f"`{p}`" for p in prov_keys) + " |"
        sep = "| --- | " + " | ".join(":---:" for _ in prov_keys) + " |"
        lines.extend([header, sep])

        for cname in case_names:
            cells: list[str] = []
            for p in prov_keys:
                p_cases = {c["case"]: c for c in providers_data[p].get("cases", [])}
                rec = p_cases.get(cname)
                if not rec:
                    cells.append("-")
                elif rec.get("passed"):
                    cells.append(
                        f"PASS ({rec.get('total_simulations', 0)} sims, {rec.get('elapsed_s', 0.0):.1f}s)"
                    )
                else:
                    cells.append(
                        f"FAIL ({rec.get('total_simulations', 0)} sims, {rec.get('elapsed_s', 0.0):.1f}s)"
                    )
            lines.append(f"| `{cname}` | " + " | ".join(cells) + " |")

    lines.extend(["", "## Detailed Results", ""])
    for prov, pdata in providers_data.items():
        lines.append(f"### `{prov}` (`{pdata.get('model', '')}`)")
        lines.append("")
        if not pdata.get("configured", True):
            lines.append(f"> Skipped: {pdata.get('error', 'API key not configured.')}")
            lines.append("")
            continue

        for c in pdata.get("cases", []):
            status = "PASS" if c.get("passed") else "FAIL"
            lines.append(
                f"#### `{c['case']}` — **{status}** "
                f"(steps={c.get('steps_taken', 0)}, sims={c.get('total_simulations', 0)}, "
                f"tokens={c.get('total_tokens', 0)}, latency={c.get('elapsed_s', 0.0):.2f}s)"
            )
            lines.append(f"- **Goal**: {c.get('goal', '')}")
            if c.get("error"):
                lines.append(f"- **Error**: `{c['error']}`")
            for chk_line in c.get("checks", []):
                lines.append(f"- {chk_line}")
            if c.get("output_dir"):
                lines.append(f"- **Artifacts**: `{c['output_dir']}`")
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def run_benchmark(
    providers: list[str],
    cases: list[str] | None = None,
    max_steps: int = 8,
    config: SpicePilotConfig | None = None,
    model_overrides: dict[str, str] | None = None,
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Run SpicePilotAgent across multiple LLM providers and benchmark circuits."""
    cfg = config or load_config()
    t0_all = time.perf_counter()

    # Normalize & deduplicate provider names while preserving order
    normalized_providers: list[str] = []
    normalized_overrides: dict[str, str] = {}
    if model_overrides:
        for k, v in model_overrides.items():
            if v and v.strip():
                normalized_overrides[normalize_provider(k)] = v.strip()

    for raw_p in providers:
        if not raw_p or not raw_p.strip():
            continue
        p = normalize_provider(raw_p)
        if p not in normalized_providers:
            normalized_providers.append(p)

    if not normalized_providers:
        raise ValueError("At least one provider must be specified.")

    # Select benchmark cases
    if cases:
        selected_cases = [get_benchmark_case(c) for c in cases if c and c.strip()]
    else:
        selected_cases = list(BENCHMARK_CASES)

    if not selected_cases:
        raise ValueError("At least one benchmark case must be selected.")

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    benchmark_id = f"benchmark_{timestamp}"
    bench_dir = Path(cfg.output_dir) / benchmark_id
    bench_dir.mkdir(parents=True, exist_ok=True)

    def emit(event_type: str, payload: dict[str, Any]) -> None:
        if on_event:
            try:
                on_event({"type": event_type, **payload})
            except Exception:
                pass

    emit(
        "benchmark_start",
        {
            "benchmark_id": benchmark_id,
            "providers": normalized_providers,
            "cases": [c.name for c in selected_cases],
            "max_steps": max_steps,
            "output_dir": str(bench_dir),
        },
    )

    provider_reports: dict[str, dict[str, Any]] = {}
    summary_rows: list[dict[str, Any]] = []

    for prov in normalized_providers:
        model_override = normalized_overrides.get(prov)
        pcfg = cfg.get_provider_config(provider=prov, model_override=model_override)

        emit(
            "provider_start",
            {
                "provider": prov,
                "model": pcfg.model,
                "configured": pcfg.is_configured(),
            },
        )

        case_results: list[dict[str, Any]] = []
        if not pcfg.is_configured():
            err_msg = f"Provider '{prov}' API key is not configured."
            for case in selected_cases:
                case_results.append(
                    {
                        "case": case.name,
                        "goal": case.goal,
                        "passed": False,
                        "checks": [f"[FAIL] {err_msg}"],
                        "steps_taken": 0,
                        "total_simulations": 0,
                        "total_tokens": 0,
                        "elapsed_s": 0.0,
                        "final_metrics": {},
                        "output_dir": "",
                        "error": err_msg,
                    }
                )
            p_summary = {
                "provider": prov,
                "model": pcfg.model,
                "configured": False,
                "error": err_msg,
                "passed_cases": 0,
                "total_cases": len(selected_cases),
                "pass_rate": 0.0,
                "avg_simulations": 0.0,
                "avg_tokens": 0.0,
                "avg_latency_s": 0.0,
                "total_tokens": 0,
                "total_latency_s": 0.0,
                "cases": case_results,
            }
            provider_reports[prov] = p_summary
            summary_rows.append(
                {k: p_summary[k] for k in (
                    "provider",
                    "model",
                    "configured",
                    "passed_cases",
                    "total_cases",
                    "pass_rate",
                    "avg_simulations",
                    "avg_tokens",
                    "avg_latency_s",
                )}
            )
            emit("provider_done", p_summary)
            continue

        for case in selected_cases:
            emit(
                "case_start",
                {
                    "provider": prov,
                    "model": pcfg.model,
                    "case": case.name,
                    "goal": case.goal,
                },
            )
            netlist = load_example_circuit(case.example)
            case_output_root = bench_dir / prov / case.name
            case_cfg = SpicePilotConfig(
                default_provider=cfg.default_provider,
                providers=cfg.providers,
                ngspice_dll_path=cfg.ngspice_dll_path,
                ngspice_bin_path=cfg.ngspice_bin_path,
                output_dir=case_output_root,
                max_steps=max_steps,
            )

            try:
                agent = SpicePilotAgent(
                    provider=prov,
                    model=model_override,
                    config=case_cfg,
                )
                run_res = agent.run(
                    netlist=netlist,
                    goal=case.goal,
                    output_node=case.output_node,
                    input_node=case.input_node,
                    max_steps=max_steps,
                    e_series=case.e_series,
                )
                last_iter_metrics = (
                    run_res.iterations[-1]["metrics"] if run_res.iterations else None
                )
                verified_metrics = _verify_final_netlist_metrics(
                    case=case,
                    final_netlist=run_res.final_netlist,
                    fallback_metrics=last_iter_metrics,
                    config=case_cfg,
                )
                passed, checks = evaluate_case_metrics(case, verified_metrics)
                if run_res.error and run_res.total_simulations == 0:
                    passed = False
                    checks = [f"[FAIL] Agent error: {run_res.error}"]

                rec = {
                    "case": case.name,
                    "goal": case.goal,
                    "passed": passed,
                    "checks": checks,
                    "steps_taken": run_res.steps_taken,
                    "total_simulations": run_res.total_simulations,
                    "total_tokens": run_res.total_tokens,
                    "elapsed_s": round(run_res.elapsed_s, 2),
                    "final_metrics": (
                        verified_metrics.get("primary", verified_metrics)
                        if isinstance(verified_metrics, dict)
                        else {}
                    ),
                    "output_dir": run_res.output_dir,
                    "error": run_res.error,
                }
            except Exception as exc:
                rec = {
                    "case": case.name,
                    "goal": case.goal,
                    "passed": False,
                    "checks": [f"[FAIL] Exception: {exc}"],
                    "steps_taken": 0,
                    "total_simulations": 0,
                    "total_tokens": 0,
                    "elapsed_s": 0.0,
                    "final_metrics": {},
                    "output_dir": str(case_output_root),
                    "error": str(exc),
                }

            case_results.append(rec)
            emit("case_done", {"provider": prov, "model": pcfg.model, **rec})

        n_cases = len(case_results)
        passed_count = sum(1 for c in case_results if c["passed"])
        total_sims = sum(c["total_simulations"] for c in case_results)
        total_toks = sum(c["total_tokens"] for c in case_results)
        total_lat = sum(c["elapsed_s"] for c in case_results)

        p_summary = {
            "provider": prov,
            "model": pcfg.model,
            "configured": True,
            "error": None,
            "passed_cases": passed_count,
            "total_cases": n_cases,
            "pass_rate": round((passed_count / n_cases) * 100.0, 1) if n_cases else 0.0,
            "avg_simulations": round(total_sims / n_cases, 2) if n_cases else 0.0,
            "avg_tokens": round(total_toks / n_cases, 1) if n_cases else 0.0,
            "avg_latency_s": round(total_lat / n_cases, 2) if n_cases else 0.0,
            "total_tokens": total_toks,
            "total_latency_s": round(total_lat, 2),
            "cases": case_results,
        }
        provider_reports[prov] = p_summary
        summary_rows.append(
            {k: p_summary[k] for k in (
                "provider",
                "model",
                "configured",
                "passed_cases",
                "total_cases",
                "pass_rate",
                "avg_simulations",
                "avg_tokens",
                "avg_latency_s",
            )}
        )
        emit("provider_done", p_summary)

    md_path = bench_dir / "benchmark_report.md"
    json_path = bench_dir / "benchmark_results.json"

    report: dict[str, Any] = {
        "benchmark_id": benchmark_id,
        "timestamp": timestamp,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "output_dir": str(bench_dir),
        "max_steps": max_steps,
        "elapsed_s": round(time.perf_counter() - t0_all, 2),
        "cases_requested": [c.name for c in selected_cases],
        "providers": provider_reports,
        "summary_table": summary_rows,
        "report_markdown_path": str(md_path),
        "results_json_path": str(json_path),
    }

    report_md = render_benchmark_markdown(report)
    md_path.write_text(report_md, encoding="utf-8")
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    emit("benchmark_done", report)
    return report
