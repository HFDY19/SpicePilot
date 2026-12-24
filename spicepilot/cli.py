"""SpicePilot Typer + Rich Command-Line Interface."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, List, Optional

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

from spicepilot.agent.loop import SpicePilotAgent
from spicepilot.benchmark.runner import BENCHMARK_CASES_BY_NAME, run_benchmark
from spicepilot.config import load_config
from spicepilot.models.factory import create_llm_client
from spicepilot.spice.analysis import (
    optimize_circuit_parameters,
    run_monte_carlo,
    run_parameter_sweep,
)
from spicepilot.spice.backend import detect_ngspice_engine, run_spice_simulation
from spicepilot.spice.eda_bridge import generate_bom_diff, sanitize_eda_netlist
from spicepilot.spice.metrics import extract_metrics
from spicepilot.spice.parser import parse_eng_value
from spicepilot.spice.plotter import plot_simulation
from spicepilot.tools.registry import list_example_circuits, load_example_circuit

app = typer.Typer(
    name="spicepilot",
    help="SpicePilot: AI-driven SPICE circuit simulation, verification, and closed-loop parameter tuning CLI.",
    no_args_is_help=True,
    rich_markup_mode="rich",
)

console = Console()


def _resolve_netlist(netlist_or_example: str) -> tuple[str, str]:
    """Resolve a file path or built-in example name to (label, netlist_text)."""
    candidate = Path(netlist_or_example)
    if candidate.is_file():
        return str(candidate), candidate.read_text(encoding="utf-8")

    try:
        text = load_example_circuit(netlist_or_example)
        return f"example:{Path(netlist_or_example).stem}", text
    except FileNotFoundError as exc:
        console.print(f"[bold red]Error:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc


def _format_primary_metrics_brief(metrics: dict[str, Any]) -> str:
    """Format key AC/Transient metrics into a compact one-line summary."""
    if not metrics or metrics.get("ok") is False:
        errs = metrics.get("errors") if isinstance(metrics, dict) else None
        return f"FAILED ({errs})"

    primary = metrics.get("primary", metrics)
    if not isinstance(primary, dict):
        return ""

    keys_order = [
        ("dc_gain_db", "DC Gain", "dB"),
        ("f_3db_hz", "f_-3dB", "Hz"),
        ("peaking_db", "Peak", "dB"),
        ("v_steady_mean_v", "Vss", "V"),
        ("ripple_mv", "Ripple", "mV"),
        ("overshoot_pct", "Overshoot", "%"),
        ("undershoot_pct", "Undershoot", "%"),
    ]
    parts: list[str] = []
    for k, label, unit in keys_order:
        if k in primary and primary[k] is not None:
            parts.append(f"{label}={primary[k]:g}{unit}")
    return ", ".join(parts) if parts else str(primary.get("analysis", "done"))


def _parse_model_overrides(raw: str | None) -> dict[str, str]:
    """Parse 'deepseek=deepseek-reasoner,openai=gpt-4.1-mini' into a dict."""
    overrides: dict[str, str] = {}
    if not raw:
        return overrides
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        if "=" not in item:
            raise typer.BadParameter(
                f"Invalid --models entry '{item}'. Expected format: provider=model"
            )
        prov, model = item.split("=", 1)
        overrides[prov.strip()] = model.strip()
    return overrides


def _parse_numeric_or_eng(raw: str) -> float:
    text = raw.strip()
    try:
        return float(text)
    except ValueError:
        return parse_eng_value(text)


def _parse_spec_bounds(spec_items: list[str] | None) -> dict[str, dict[str, float]] | None:
    if not spec_items:
        return None
    bounds: dict[str, dict[str, float]] = {}
    for item in spec_items:
        parts = item.split(":")
        if len(parts) != 3 or not parts[0].strip():
            raise typer.BadParameter(
                f"Invalid --spec '{item}'. Expected format: metric:min:max (e.g. f_3db_hz:950:1050 or peaking_db::0.5)"
            )
        metric = parts[0].strip()
        rule: dict[str, float] = {}
        if parts[1].strip():
            rule["min"] = _parse_numeric_or_eng(parts[1])
        if parts[2].strip():
            rule["max"] = _parse_numeric_or_eng(parts[2])
        if not rule:
            raise typer.BadParameter(f"Invalid --spec '{item}': specify at least min or max.")
        bounds[metric] = rule
    return bounds


def _parse_tunable_params(param_items: list[str]) -> list[dict[str, Any]]:
    specs: list[dict[str, Any]] = []
    for item in param_items:
        parts = [p.strip() for p in item.split(":")]
        if not parts[0]:
            raise typer.BadParameter(
                f"Invalid --param '{item}'. Expected format: NAME:MIN:MAX (e.g. R1:500:20k)"
            )
        entry: dict[str, Any] = {"name": parts[0]}
        if len(parts) == 3:
            if parts[1]:
                entry["min"] = parts[1]
            if parts[2]:
                entry["max"] = parts[2]
        elif len(parts) == 1:
            pass
        else:
            raise typer.BadParameter(
                f"Invalid --param '{item}'. Expected NAME:MIN:MAX or NAME."
            )
        specs.append(entry)
    return specs


def _parse_metric_kv(
    items: list[str] | None,
    rule_key: str,
    objectives: dict[str, dict[str, float]],
) -> None:
    if not items:
        return
    for item in items:
        if "=" not in item:
            raise typer.BadParameter(
                f"Invalid --{rule_key} '{item}'. Expected format: metric=value (e.g. f_3db_hz=1000)"
            )
        metric, raw_val = item.split("=", 1)
        metric = metric.strip()
        if not metric or not raw_val.strip():
            raise typer.BadParameter(f"Invalid --{rule_key} '{item}'.")
        objectives.setdefault(metric, {})[rule_key] = _parse_numeric_or_eng(raw_val)


@app.command()
def doctor(
    ping: bool = typer.Option(
        False,
        "--ping",
        help="Send a live probe request to each configured LLM provider API.",
    ),
) -> None:
    """Check Python environment, ngspice engine detection, and LLM provider configs."""
    cfg = load_config()
    engine = detect_ngspice_engine(
        dll_override=cfg.ngspice_dll_path,
        bin_override=cfg.ngspice_bin_path,
    )

    # Environment & Engine table
    env_table = Table(title="SpicePilot Environment & SPICE Engine", show_header=True)
    env_table.add_column("Component", style="bold cyan")
    env_table.add_column("Status")
    env_table.add_column("Details")

    py_ver = sys.version.split()[0]
    env_table.add_row("Python", "[green]OK[/green]", f"{py_ver} ({sys.executable})")

    if engine.backend != "none":
        env_table.add_row(
            "ngspice Engine",
            f"[green]OK ({engine.backend})[/green]",
            f"{engine.path} [dim](source: {engine.source})[/dim]",
        )
    else:
        env_table.add_row(
            "ngspice Engine",
            "[bold red]MISSING[/bold red]",
            "Install LCEDA Pro sim plugin (ngspice.dll) or ngspice CLI, or set NGSPICE_DLL_PATH / NGSPICE_BIN_PATH",
        )

    env_table.add_row(
        "Default Provider",
        "[cyan]INFO[/cyan]",
        f"{cfg.default_provider} | output_dir={cfg.output_dir} | max_steps={cfg.max_steps}",
    )
    console.print(env_table)

    # Providers table
    prov_table = Table(title="LLM Provider Configuration", show_header=True)
    prov_table.add_column("Provider", style="bold")
    prov_table.add_column("Configured")
    prov_table.add_column("Model")
    prov_table.add_column("Base URL")
    prov_table.add_column("API Key")
    if ping:
        prov_table.add_column("Live Ping")

    summary = cfg.public_summary()["providers"]
    for pname in ("deepseek", "openai", "gemini"):
        info = summary[pname]
        configured = info["configured"]
        cfg_badge = "[green]YES[/green]" if configured else "[yellow]NO[/yellow]"
        row = [
            pname,
            cfg_badge,
            info["model"],
            info["base_url"] or "(SDK default)",
            info["key_preview"] or "-",
        ]
        if ping:
            if not configured:
                row.append("[dim]SKIP[/dim]")
            else:
                try:
                    client = create_llm_client(provider=pname, config=cfg)
                    res = client.test_connection()
                    if res.get("ok"):
                        row.append(
                            f"[green]OK[/green] ({res.get('latency_ms', 0)} ms)"
                        )
                    else:
                        row.append(f"[red]FAIL[/red]: {str(res.get('error', ''))[:80]}")
                except Exception as exc:
                    row.append(f"[red]FAIL[/red]: {str(exc)[:80]}")
        prov_table.add_row(*row)

    console.print(prov_table)


@app.command()
def sim(
    netlist_or_example: str = typer.Argument(
        ...,
        help="Path to a SPICE .cir netlist file or built-in example name (e.g. rc_lowpass).",
    ),
    node: str = typer.Option("out", "--node", "-n", help="Output node name to measure."),
    input_node: Optional[str] = typer.Option(
        None, "--input", "-i", help="Optional input reference node (e.g. in)."
    ),
    analysis: Optional[str] = typer.Option(
        None,
        "--analysis",
        "-a",
        help="Optional SPICE analysis command override, e.g. '.ac dec 50 1 1meg'.",
    ),
    plot: Optional[Path] = typer.Option(
        None,
        "--plot",
        "-p",
        help="Optional output PNG path to save Bode or Transient waveform plot.",
    ),
    check_freq: Optional[float] = typer.Option(
        None,
        "--check-freq",
        help="Optional frequency (Hz) to evaluate gain during AC analysis.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Print extracted metrics as raw JSON.",
    ),
) -> None:
    """Run ngspice simulation on a netlist file or built-in example circuit."""
    cfg = load_config()
    label, netlist_text = _resolve_netlist(netlist_or_example)

    sim_res = run_spice_simulation(
        netlist=netlist_text,
        analysis_override=analysis,
        dll_override=cfg.ngspice_dll_path,
        bin_override=cfg.ngspice_bin_path,
    )
    metrics = extract_metrics(
        sim_res,
        output_node=node,
        input_node=input_node,
        check_freq_hz=check_freq,
    )

    saved_plot: Path | None = None
    if plot and sim_res.ok:
        saved_plot = plot_simulation(
            sim_res,
            save_path=plot,
            output_node=node,
            input_node=input_node,
            title=f"SpicePilot Simulation: {label}",
        )

    if json_output:
        payload = dict(metrics)
        if saved_plot:
            payload["plot_file"] = str(saved_plot)
        console.print_json(json.dumps(payload, ensure_ascii=False))
        if not sim_res.ok:
            raise typer.Exit(code=1)
        return

    if not sim_res.ok:
        console.print(
            Panel(
                "\n".join(sim_res.errors or ["Simulation failed with unknown error."]),
                title=f"[bold red]Simulation Failed ({label})[/bold red]",
                border_style="red",
            )
        )
        raise typer.Exit(code=1)

    primary = metrics.get("primary", {})
    table = Table(
        title=f"Simulation Metrics: {label} ({sim_res.backend}, {sim_res.elapsed_ms:.1f} ms)",
        show_header=True,
    )
    table.add_column("Metric", style="bold cyan")
    table.add_column("Value")

    for k, v in primary.items():
        if isinstance(v, dict):
            table.add_row(k, json.dumps(v, ensure_ascii=False))
        else:
            table.add_row(str(k), "-" if v is None else str(v))

    console.print(table)
    if saved_plot:
        console.print(f"[green]Plot saved:[/green] {saved_plot.resolve()}")


@app.command()
def agent(
    netlist_or_example: str = typer.Argument(
        ...,
        help="Path to a SPICE .cir netlist file or built-in example name (e.g. rc_lowpass).",
    ),
    goal: str = typer.Option(
        ...,
        "--goal",
        "-g",
        help="Design or parameter tuning objective in natural language.",
    ),
    provider: Optional[str] = typer.Option(
        None,
        "--provider",
        "-p",
        help="LLM provider: ds/deepseek, gpt/openai, or gemini.",
    ),
    model: Optional[str] = typer.Option(
        None,
        "--model",
        "-m",
        help="Optional model override for the chosen provider.",
    ),
    node: str = typer.Option("out", "--node", "-n", help="Target output node name."),
    input_node: Optional[str] = typer.Option(
        None, "--input", "-i", help="Optional input reference node name."
    ),
    e_series: str = typer.Option(
        "E24", "--e-series", "-e", help="Preferred standard component series (E12/E24/E96)."
    ),
    max_steps: Optional[int] = typer.Option(
        None, "--max-steps", help="Maximum agent reasoning/tool-calling steps."
    ),
) -> None:
    """Run closed-loop AI circuit verification and parameter tuning agent."""
    cfg = load_config()
    label, netlist_text = _resolve_netlist(netlist_or_example)

    try:
        sp_agent = SpicePilotAgent(
            provider=provider,
            model=model,
            config=cfg,
        )
    except Exception as exc:
        console.print(f"[bold red]Failed to initialize agent:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc

    def on_event(ev: dict[str, Any]) -> None:
        etype = ev.get("type")
        if etype == "start":
            console.print(
                Panel(
                    f"[bold]Circuit:[/bold] {label}\n"
                    f"[bold]Provider / Model:[/bold] {ev.get('provider')} / {ev.get('model')}\n"
                    f"[bold]Goal:[/bold] {ev.get('goal')}\n"
                    f"[bold]Max Steps:[/bold] {ev.get('max_steps')} | [bold]Run ID:[/bold] {ev.get('run_id')}",
                    title="SpicePilot Agent Run",
                    border_style="cyan",
                )
            )
        elif etype == "llm_request":
            console.print(
                f"[dim][Step {ev.get('step')}][/dim] Requesting [cyan]{ev.get('provider')}/{ev.get('model')}[/cyan]..."
            )
        elif etype == "llm_response":
            tcs = ev.get("tool_calls") or []
            usage = ev.get("usage") or {}
            toks = usage.get("total_tokens", 0)
            lat = ev.get("latency_ms", 0)
            if tcs:
                names = ", ".join(tc["name"] for tc in tcs)
                console.print(
                    f"  [green]LLM[/green] ({lat} ms, {toks} tok) -> tools: [bold]{names}[/bold]"
                )
            else:
                console.print(
                    f"  [green]LLM[/green] ({lat} ms, {toks} tok) -> final engineering report"
                )
        elif etype == "tool_start":
            tname = ev.get("tool")
            args = ev.get("arguments") or {}
            compact_args = {
                k: v for k, v in args.items() if k != "netlist"
            }
            console.print(
                f"  [yellow]Tool[/yellow] [bold]{tname}[/bold]({json.dumps(compact_args, ensure_ascii=False)})"
            )
        elif etype == "tool_result":
            tname = ev.get("tool")
            res = ev.get("result") or {}
            if tname == "simulate_circuit":
                brief = _format_primary_metrics_brief(res.get("metrics", {}))
                console.print(
                    f"    [blue]Sim #{res.get('iteration')}[/blue] [{res.get('note')}]: {brief}"
                )
            elif tname == "update_components":
                changes = res.get("changes") or []
                desc = ", ".join(
                    f"{c.get('target') or c.get('name')}: {c.get('old')} -> {c.get('new')}"
                    for c in changes
                    if "old" in c and "new" in c
                )
                console.print(f"    [magenta]Updated[/magenta]: {desc or res.get('error', 'no changes')}")
            elif tname == "match_e_series":
                console.print(
                    f"    [magenta]E-Series[/magenta]: {res.get('spice_notation', res)} "
                    f"(err={res.get('relative_error_pct')}%)"
                )
            elif tname == "validate_netlist":
                comp_cnt = len((res.get("summary") or {}).get("components", []))
                console.print(
                    f"    [magenta]Validate[/magenta]: valid={res.get('valid')}, "
                    f"components={comp_cnt}, warnings={len(res.get('warnings', []))}"
                )
            elif tname == "complete_models":
                inj = [f"{x['designator']}->{x['resolved_model']}" for x in res.get("models_injected", [])]
                unres = [x["designator"] for x in res.get("models_unresolved", [])]
                console.print(
                    f"    [magenta]Models[/magenta]: injected={inj or 'none'}, unresolved={unres or 'none'}"
                )
            elif tname == "analyze_boundaries_and_rca":
                console.print(
                    f"    [magenta]Boundary RCA[/magenta]: {res.get('rca_summary', '')}"
                )
            elif tname == "run_monte_carlo":
                console.print(
                    f"    [magenta]Monte Carlo[/magenta]: yield={res.get('yield_pct')}% "
                    f"({res.get('passed')}/{res.get('trials')})"
                )
            elif tname == "run_parameter_sweep":
                console.print(
                    f"    [magenta]Sweep[/magenta]: target={res.get('target')}, "
                    f"points={res.get('count')}, sens={res.get('normalized_sensitivity')}"
                )
            elif tname == "optimize_parameters":
                console.print(
                    f"    [magenta]Optimize[/magenta]: evals={res.get('evaluations')}, "
                    f"loss={res.get('baseline_loss')} -> {res.get('final_loss')}"
                )
            elif tname == "generate_bom_diff":
                console.print(
                    f"    [magenta]BOM Diff[/magenta]: modified={res.get('modified_count')}/{res.get('total_components')}, "
                    f"basic={res.get('basic_library_coverage', '-')}"
                )
            elif tname == "run_soa_check":
                console.print(
                    f"    [magenta]SOA Check[/magenta]: status={res.get('overall_status')}, "
                    f"fail={res.get('fail_count')}, warn={res.get('warning_count')}"
                )
            elif tname == "match_lcsc_basic":
                console.print(
                    f"    [magenta]LCSC Basic[/magenta]: {res.get('lcsc_part', '-')} "
                    f"({res.get('spice_value', '')}, basic={res.get('basic_library')})"
                )
            elif tname == "compare_pcb_parasitics":
                console.print(
                    f"    [magenta]PCB Parasitics[/magenta]: {res.get('delta_summary_zh', '')}"
                )
            elif tname == "synthesize_datasheet_model":
                console.print(
                    f"    [magenta]Synth Model[/magenta]: {res.get('model_name')} ok={res.get('ok')}"
                )
            elif tname == "slice_subcircuit":
                console.print(
                    f"    [magenta]Slice[/magenta]: {res.get('included_count')}/{res.get('total_components')} components"
                )
        elif etype == "error":
            console.print(f"[bold red]Agent Error:[/bold red] {ev.get('error')}")

    result = sp_agent.run(
        netlist=netlist_text,
        goal=goal,
        output_node=node,
        input_node=input_node,
        max_steps=max_steps,
        e_series=e_series,
        on_event=on_event,
    )

    console.print()
    console.print(
        Panel(
            Markdown(result.report_markdown or "_No report generated._"),
            title=f"Final Engineering Report ({result.provider}/{result.model})",
            border_style="green" if result.ok else "red",
        )
    )
    console.print(
        f"[bold]Status:[/bold] {'[green]OK[/green]' if result.ok else '[red]ERROR[/red]'} | "
        f"[bold]Steps:[/bold] {result.steps_taken} | "
        f"[bold]Simulations:[/bold] {result.total_simulations} | "
        f"[bold]Tokens:[/bold] {result.total_tokens} | "
        f"[bold]Elapsed:[/bold] {result.elapsed_s:.2f}s"
    )
    console.print(f"[bold cyan]Artifacts Directory:[/bold cyan] {Path(result.output_dir).resolve()}")

    if not result.ok:
        raise typer.Exit(code=1)


@app.command()
def benchmark(
    providers: str = typer.Option(
        "deepseek,openai,gemini",
        "--providers",
        "-p",
        help="Comma-separated list of providers (e.g. deepseek,openai,gemini).",
    ),
    cases: Optional[str] = typer.Option(
        None,
        "--cases",
        "-c",
        help="Optional comma-separated benchmark case names (default: all 5 cases).",
    ),
    max_steps: int = typer.Option(
        8,
        "--max-steps",
        help="Maximum steps per benchmark case.",
    ),
    models: Optional[str] = typer.Option(
        None,
        "--models",
        "-m",
        help="Optional comma-separated provider=model overrides (e.g. deepseek=deepseek-reasoner,openai=gpt-4.1-mini).",
    ),
) -> None:
    """Run multi-model benchmark suite across built-in analog & power circuits."""
    cfg = load_config()
    provider_list = [p.strip() for p in providers.split(",") if p.strip()]
    case_list = [c.strip() for c in cases.split(",") if c.strip()] if cases else None
    model_overrides = _parse_model_overrides(models)

    def on_event(ev: dict[str, Any]) -> None:
        etype = ev.get("type")
        if etype == "benchmark_start":
            console.print(
                Panel(
                    f"[bold]Benchmark ID:[/bold] {ev.get('benchmark_id')}\n"
                    f"[bold]Providers:[/bold] {', '.join(ev.get('providers', []))}\n"
                    f"[bold]Cases:[/bold] {', '.join(ev.get('cases', []))}\n"
                    f"[bold]Max Steps:[/bold] {ev.get('max_steps')}",
                    title="SpicePilot Multi-Model Benchmark",
                    border_style="cyan",
                )
            )
        elif etype == "provider_start":
            status = "configured" if ev.get("configured") else "NOT CONFIGURED (skipping)"
            console.print(
                f"\n[bold cyan]>>> Provider: {ev.get('provider')} ({ev.get('model')})[/bold cyan] - {status}"
            )
        elif etype == "case_start":
            console.print(
                f"  [dim]Running[/dim] [bold]{ev.get('case')}[/bold] on {ev.get('provider')}/{ev.get('model')}..."
            )
        elif etype == "case_done":
            badge = "[green]PASS[/green]" if ev.get("passed") else "[red]FAIL[/red]"
            console.print(
                f"  {badge} [bold]{ev.get('case')}[/bold] "
                f"(sims={ev.get('total_simulations')}, tokens={ev.get('total_tokens')}, "
                f"time={ev.get('elapsed_s')}s)"
            )
            for chk in ev.get("checks", []):
                console.print(f"    [dim]{chk}[/dim]")

    try:
        report = run_benchmark(
            providers=provider_list,
            cases=case_list,
            max_steps=max_steps,
            config=cfg,
            model_overrides=model_overrides or None,
            on_event=on_event,
        )
    except Exception as exc:
        console.print(f"[bold red]Benchmark error:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc

    # Rich summary table
    summary_table = Table(title="Benchmark Summary", show_header=True)
    summary_table.add_column("Provider", style="bold cyan")
    summary_table.add_column("Model")
    summary_table.add_column("Pass Rate", justify="right")
    summary_table.add_column("Passed", justify="right")
    summary_table.add_column("Avg Sims", justify="right")
    summary_table.add_column("Avg Tokens", justify="right")
    summary_table.add_column("Avg Latency (s)", justify="right")

    for row in report.get("summary_table", []):
        rate_val = row["pass_rate"]
        rate_style = "green" if rate_val >= 80 else ("yellow" if rate_val >= 40 else "red")
        summary_table.add_row(
            row["provider"],
            row["model"],
            f"[{rate_style}]{rate_val:.1f}%[/{rate_style}]"
            if row["configured"]
            else "[dim]UNCONFIGURED[/dim]",
            f"{row['passed_cases']}/{row['total_cases']}",
            f"{row['avg_simulations']:.2f}",
            f"{row['avg_tokens']:.0f}",
            f"{row['avg_latency_s']:.2f}",
        )

    console.print()
    console.print(summary_table)
    console.print(
        f"[bold cyan]Markdown Report:[/bold cyan] {Path(report['report_markdown_path']).resolve()}"
    )
    console.print(
        f"[bold cyan]JSON Results:[/bold cyan]    {Path(report['results_json_path']).resolve()}"
    )


@app.command()
def mcp() -> None:
    """Start the SpicePilot MCP server over stdio transport."""
    from spicepilot.mcp_server import run_mcp_server

    run_mcp_server()


@app.command()
def web(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host address."),
    port: int = typer.Option(8765, "--port", help="Bind TCP port."),
    reload: bool = typer.Option(False, "--reload", help="Enable auto-reload for development."),
) -> None:
    """Start the SpicePilot FastAPI Web UI server."""
    import uvicorn

    console.print(
        f"[bold cyan]Starting SpicePilot Web UI[/bold cyan] at [underline]http://{host}:{port}[/underline]"
    )
    uvicorn.run("spicepilot.web.app:app", host=host, port=port, reload=reload)


@app.command()
def examples() -> None:
    """List all built-in SPICE example & benchmark circuits."""
    items = list_example_circuits()
    if not items:
        console.print("[yellow]No example circuits found in examples/.[/yellow]")
        return

    table = Table(title="Built-in SpicePilot Example Circuits", show_header=True)
    table.add_column("Name", style="bold cyan")
    table.add_column("File")
    table.add_column("Description")
    table.add_column("Default Benchmark Goal")

    for item in items:
        bcase = BENCHMARK_CASES_BY_NAME.get(item["name"])
        goal_text = bcase.goal if bcase else "-"
        table.add_row(item["name"], item["filename"], item["title"], goal_text)

    console.print(table)


@app.command()
def mc(
    netlist_or_example: str = typer.Argument(
        ...,
        help="Path to a SPICE .cir netlist file or built-in example name (e.g. rc_lowpass).",
    ),
    node: str = typer.Option("out", "--node", "-n", help="Output node name to evaluate."),
    input_node: Optional[str] = typer.Option(
        None, "--input", "-i", help="Optional input reference node (e.g. in)."
    ),
    trials: int = typer.Option(20, "--trials", "-t", help="Number of Monte Carlo trials (3-100)."),
    r_tol: float = typer.Option(1.0, "--r-tol", help="Resistor tolerance in % (default 1.0)."),
    c_tol: float = typer.Option(10.0, "--c-tol", help="Capacitor tolerance in % (default 10.0)."),
    l_tol: float = typer.Option(10.0, "--l-tol", help="Inductor tolerance in % (default 10.0)."),
    spec: Optional[List[str]] = typer.Option(
        None,
        "--spec",
        help="Repeatable spec bound 'metric:min:max' (e.g. f_3db_hz:950:1050 or peaking_db::0.5).",
    ),
) -> None:
    """Run Monte Carlo passive component tolerance and production yield analysis."""
    cfg = load_config()
    label, netlist_text = _resolve_netlist(netlist_or_example)
    spec_bounds = _parse_spec_bounds(spec)

    res = run_monte_carlo(
        netlist=netlist_text,
        output_node=node,
        input_node=input_node,
        trials=trials,
        r_tol_pct=r_tol,
        c_tol_pct=c_tol,
        l_tol_pct=l_tol,
        spec_bounds=spec_bounds,
        dll_override=cfg.ngspice_dll_path,
        bin_override=cfg.ngspice_bin_path,
    )
    if not res.get("ok"):
        console.print(f"[bold red]Monte Carlo failed:[/bold red] {res.get('error', 'unknown error')}")
        raise typer.Exit(code=1)

    yield_pct = res["yield_pct"]
    yield_color = "green" if yield_pct >= 95 else ("yellow" if yield_pct >= 75 else "red")
    tol = res["tolerances"]
    console.print(
        Panel(
            f"[bold]Circuit:[/bold] {label} | [bold]Node:[/bold] {node}\n"
            f"[bold]Yield:[/bold] [{yield_color}]{yield_pct:.2f}%[/{yield_color}] "
            f"({res['passed']}/{res['trials']} passed, {res['converged']} converged)\n"
            f"[bold]Tolerances:[/bold] R=±{tol['R_pct']}%, C=±{tol['C_pct']}%, L=±{tol['L_pct']}% "
            f"({tol['distribution']})\n"
            f"[bold]Perturbed:[/bold] {', '.join(res.get('perturbed_components', []))}",
            title="Monte Carlo Yield Analysis",
            border_style=yield_color,
        )
    )

    table = Table(title="Monte Carlo Metric Statistics & Cpk", show_header=True)
    table.add_column("Metric", style="bold cyan")
    table.add_column("Nominal", justify="right")
    table.add_column("Mean", justify="right")
    table.add_column("Std", justify="right")
    table.add_column("Min", justify="right")
    table.add_column("P5", justify="right")
    table.add_column("P95", justify="right")
    table.add_column("Max", justify="right")
    table.add_column("Cpk", justify="right")

    def _fmt(val: Any) -> str:
        if val is None:
            return "-"
        if isinstance(val, (int, float)):
            return f"{val:g}"
        return str(val)

    for metric_name, st in (res.get("stats") or {}).items():
        cpk_val = st.get("cpk")
        if cpk_val is None:
            cpk_str = "-"
        elif cpk_val >= 1.33:
            cpk_str = f"[green]{cpk_val:.3f}[/green]"
        elif cpk_val >= 1.0:
            cpk_str = f"[yellow]{cpk_val:.3f}[/yellow]"
        else:
            cpk_str = f"[red]{cpk_val:.3f}[/red]"
        table.add_row(
            metric_name,
            _fmt(st.get("nominal")),
            _fmt(st.get("mean")),
            _fmt(st.get("std")),
            _fmt(st.get("min")),
            _fmt(st.get("p5")),
            _fmt(st.get("p95")),
            _fmt(st.get("max")),
            cpk_str,
        )
    console.print(table)


@app.command()
def sweep(
    netlist_or_example: str = typer.Argument(
        ...,
        help="Path to a SPICE .cir netlist file or built-in example name (e.g. rc_lowpass).",
    ),
    target: str = typer.Option(..., "--target", "-t", help="Component or .param name to sweep (e.g. R1)."),
    values: Optional[str] = typer.Option(
        None, "--values", "-v", help="Comma-separated values (e.g. '1k,2.2k,4.7k,10k')."
    ),
    start: Optional[str] = typer.Option(None, "--start", help="Sweep start value (e.g. 1k)."),
    stop: Optional[str] = typer.Option(None, "--stop", help="Sweep stop value (e.g. 100k)."),
    steps: int = typer.Option(6, "--steps", help="Number of sweep points when using --start/--stop."),
    scale: str = typer.Option("log", "--scale", help="Sweep scale: log or linear."),
    node: str = typer.Option("out", "--node", "-n", help="Output node name."),
    input_node: Optional[str] = typer.Option(
        None, "--input", "-i", help="Optional input reference node."
    ),
) -> None:
    """Run a 1D parameter sweep over a component or .param and display normalized sensitivity."""
    cfg = load_config()
    label, netlist_text = _resolve_netlist(netlist_or_example)
    val_list = [v.strip() for v in values.split(",") if v.strip()] if values else None

    res = run_parameter_sweep(
        netlist=netlist_text,
        target=target,
        values=val_list,
        start=start,
        stop=stop,
        steps=steps,
        scale=scale,
        output_node=node,
        input_node=input_node,
        dll_override=cfg.ngspice_dll_path,
        bin_override=cfg.ngspice_bin_path,
    )
    if not res.get("ok"):
        console.print(f"[bold red]Parameter sweep failed:[/bold red] {res.get('error', 'unknown error')}")
        raise typer.Exit(code=1)

    points = res.get("points", [])
    skip_keys = {"analysis", "output_node", "points", "freq_min_hz", "freq_max_hz", "t_end_s"}
    metric_cols: list[str] = []
    for p in points:
        if p.get("ok") and isinstance(p.get("primary"), dict):
            for k, v in p["primary"].items():
                if k not in skip_keys and k not in metric_cols and isinstance(v, (int, float)):
                    metric_cols.append(k)
    metric_cols = metric_cols[:7]

    sweep_table = Table(
        title=f"Parameter Sweep: {label} ({target}, node={node})",
        show_header=True,
    )
    sweep_table.add_column(target, style="bold cyan")
    sweep_table.add_column("Status")
    for col in metric_cols:
        sweep_table.add_column(col, justify="right")

    for p in points:
        ok = p.get("ok", False)
        primary = p.get("primary") or {}
        row = [str(p.get("value", "")), "[green]OK[/green]" if ok else "[red]FAIL[/red]"]
        for col in metric_cols:
            val = primary.get(col)
            row.append("-" if val is None else f"{val:g}")
        sweep_table.add_row(*row)
    console.print(sweep_table)

    sens = res.get("normalized_sensitivity") or {}
    if sens:
        sens_table = Table(
            title=f"Normalized Sensitivity wrt {target} ((ΔY/Y) / (ΔX/X))",
            show_header=True,
        )
        sens_table.add_column("Metric", style="bold cyan")
        sens_table.add_column("Sensitivity", justify="right")
        for k, v in sens.items():
            sens_table.add_row(k, f"{v:+.3f}")
        console.print(sens_table)


@app.command()
def optimize(
    netlist_or_example: str = typer.Argument(
        ...,
        help="Path to a SPICE .cir netlist file or built-in example name (e.g. rc_lowpass).",
    ),
    param: List[str] = typer.Option(
        ...,
        "--param",
        "-p",
        help="Repeatable tunable parameter 'NAME:MIN:MAX' (e.g. 'R1:500:20k').",
    ),
    target: Optional[List[str]] = typer.Option(
        None,
        "--target",
        "-t",
        help="Repeatable target objective 'metric=value' (e.g. 'f_3db_hz=1000').",
    ),
    max_obj: Optional[List[str]] = typer.Option(
        None,
        "--max",
        help="Repeatable upper bound objective 'metric=value' (e.g. 'peaking_db=0.3').",
    ),
    min_obj: Optional[List[str]] = typer.Option(
        None,
        "--min",
        help="Repeatable lower bound objective 'metric=value' (e.g. 'dc_gain_db=19.5').",
    ),
    node: str = typer.Option("out", "--node", "-n", help="Output node name."),
    input_node: Optional[str] = typer.Option(
        None, "--input", "-i", help="Optional input reference node."
    ),
    e_series: str = typer.Option(
        "E24", "--e-series", "-e", help="Preferred standard value series (E12/E24/E96/none)."
    ),
    max_evals: int = typer.Option(30, "--max-evals", help="Maximum ngspice evaluations (8-80)."),
    out: Optional[Path] = typer.Option(
        None, "--out", "-o", help="Optional file path to save the optimized SPICE netlist."
    ),
) -> None:
    """Optimize circuit component values using SciPy Nelder-Mead + real ngspice simulations."""
    cfg = load_config()
    label, netlist_text = _resolve_netlist(netlist_or_example)
    tunable_params = _parse_tunable_params(param)

    objectives: dict[str, dict[str, float]] = {}
    _parse_metric_kv(target, "target", objectives)
    _parse_metric_kv(max_obj, "max", objectives)
    _parse_metric_kv(min_obj, "min", objectives)
    if not objectives:
        console.print(
            "[bold red]Error:[/bold red] Specify at least one objective via --target, --max, or --min."
        )
        raise typer.Exit(code=1)

    res = optimize_circuit_parameters(
        netlist=netlist_text,
        tunable_params=tunable_params,
        objectives=objectives,
        output_node=node,
        input_node=input_node,
        snap_e_series=e_series,
        max_evals=max_evals,
        dll_override=cfg.ngspice_dll_path,
        bin_override=cfg.ngspice_bin_path,
    )
    if not res.get("ok"):
        console.print(f"[bold red]Optimization failed:[/bold red] {res.get('error', 'unknown error')}")
        raise typer.Exit(code=1)

    console.print(
        Panel(
            f"[bold]Circuit:[/bold] {label} | [bold]Node:[/bold] {node}\n"
            f"[bold]Evaluations:[/bold] {res['evaluations']} | [bold]E-Series:[/bold] {res['snap_e_series']}\n"
            f"[bold]Loss:[/bold] {res['baseline_loss']} -> [bold green]{res['final_loss']}[/bold green]",
            title="SciPy + ngspice Optimization Result",
            border_style="green",
        )
    )

    changes = res.get("changes") or []
    if changes:
        chg_table = Table(title="Optimized Component Changes", show_header=True)
        chg_table.add_column("Component", style="bold cyan")
        chg_table.add_column("Old Value", justify="right")
        chg_table.add_column("Continuous Opt", justify="right")
        chg_table.add_column("Final Value", justify="right", style="bold green")
        cont_opt = {k.upper(): v for k, v in (res.get("continuous_optimum") or {}).items()}
        for c in changes:
            if "warning" in c:
                console.print(f"[yellow]Warning:[/yellow] {c['warning']}")
                continue
            cname = str(c.get("target") or c.get("name") or "")
            chg_table.add_row(
                cname,
                str(c.get("old", "-")),
                str(cont_opt.get(cname.upper(), "-")),
                str(c.get("new", "-")),
            )
        console.print(chg_table)

    base_m = res.get("baseline_metrics") or {}
    final_m = res.get("final_metrics") or {}
    skip_keys = {"analysis", "output_node", "points", "freq_min_hz", "freq_max_hz", "t_end_s"}
    all_keys = list(dict.fromkeys(list(base_m.keys()) + list(final_m.keys())))
    cmp_table = Table(title="Before vs After Metrics", show_header=True)
    cmp_table.add_column("Metric", style="bold cyan")
    cmp_table.add_column("Baseline", justify="right")
    cmp_table.add_column("Optimized", justify="right")
    cmp_table.add_column("Objective", justify="right")

    for k in all_keys:
        if k in skip_keys:
            continue
        v0, v1 = base_m.get(k), final_m.get(k)
        if not isinstance(v0, (int, float)) and not isinstance(v1, (int, float)):
            continue
        rule = objectives.get(k)
        rule_str = ", ".join(f"{rk}={rv:g}" for rk, rv in rule.items()) if rule else "-"
        cmp_table.add_row(
            k,
            "-" if v0 is None else f"{v0:g}",
            "-" if v1 is None else f"{v1:g}",
            rule_str,
        )
    console.print(cmp_table)

    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(res["final_netlist"], encoding="utf-8")
        console.print(f"[green]Optimized netlist saved:[/green] {out.resolve()}")


@app.command()
def bom(
    initial_file: Path = typer.Argument(..., help="Baseline/initial SPICE netlist file."),
    final_file: Path = typer.Argument(..., help="Modified/optimized SPICE netlist file."),
    series: str = typer.Option("E24", "--series", "-s", help="Preferred standard component series (E12/E24/E96)."),
    csv_out: Optional[Path] = typer.Option(
        None, "--csv", help="Optional output path to save the BOM ECO diff CSV."
    ),
) -> None:
    """Generate a BOM Engineering Change Order (ECO) diff between two SPICE netlists."""
    for label_name, fp in (("Initial file", initial_file), ("Final file", final_file)):
        if not fp.is_file():
            console.print(f"[bold red]Error:[/bold red] {label_name} not found: {fp}")
            raise typer.Exit(code=1)

    init_text = initial_file.read_text(encoding="utf-8")
    final_text = final_file.read_text(encoding="utf-8")
    res = generate_bom_diff(init_text, final_text, series=series)

    console.print(Markdown(res["markdown"]))
    console.print(
        f"[bold]Summary:[/bold] {res['modified_count']} modified / {res['total_components']} total components "
        f"(series={res['series']})"
    )
    if csv_out:
        csv_out.parent.mkdir(parents=True, exist_ok=True)
        csv_out.write_text(res["csv"], encoding="utf-8-sig")
        console.print(f"[green]BOM CSV saved:[/green] {csv_out.resolve()}")


@app.command(name="import-eda")
def import_eda(
    file: Path = typer.Argument(..., help="Path to raw LCEDA Pro / KiCad / LTspice netlist file."),
    out: Optional[Path] = typer.Option(
        None, "--out", "-o", help="Optional path to save the cleaned ngspice-ready netlist."
    ),
    inject_ac: bool = typer.Option(
        False,
        "--inject-ac",
        help="Inject default .ac analysis command if the netlist has no analysis directive.",
    ),
    default_analysis: str = typer.Option(
        ".ac dec 50 1 1meg",
        "--default-analysis",
        help="Default analysis directive injected when --inject-ac is enabled.",
    ),
) -> None:
    """Sanitize a SPICE netlist exported from LCEDA Pro, KiCad, or LTspice for ngspice."""
    if not file.is_file():
        console.print(f"[bold red]Error:[/bold red] File not found: {file}")
        raise typer.Exit(code=1)

    raw_text = file.read_text(encoding="utf-8")
    res = sanitize_eda_netlist(
        raw_netlist=raw_text,
        default_analysis=default_analysis,
        inject_ac_if_missing=inject_ac,
    )

    notes = res.get("notes") or []
    notes_body = "\n".join(f"• {n}" for n in notes) if notes else "No portability issues found; netlist normalized."
    summary = res.get("summary") or {}
    console.print(
        Panel(
            f"{notes_body}\n\n"
            f"[bold]Components:[/bold] {len(summary.get('components', []))} | "
            f"[bold]Analyses:[/bold] {', '.join(summary.get('analyses', [])) or 'none'}",
            title=f"EDA Netlist Sanitizer ({file.name})",
            border_style="cyan",
        )
    )

    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(res["cleaned_netlist"], encoding="utf-8")
        console.print(f"[green]Cleaned netlist saved:[/green] {out.resolve()}")
    else:
        console.print(Panel(res["cleaned_netlist"].rstrip(), title="Cleaned Netlist", border_style="dim"))


@app.command()
def bridge(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host for LCEDA Pro local bridge."),
    port: int = typer.Option(18765, "--port", "-p", help="Bind port for LCEDA Pro local bridge (default 18765)."),
    no_token: bool = typer.Option(
        False,
        "--no-token",
        help="Disable random X-SpicePilot-Token auth (still enforces strict Origin allowlist).",
    ),
) -> None:
    """Start the local SpicePilot bridge daemon for the 嘉立创 EDA 专业版 (.eext) extension."""
    import os
    import secrets
    import uvicorn

    if not no_token:
        token = os.getenv("SPICEPILOT_BRIDGE_TOKEN", "").strip() or secrets.token_urlsafe(18)
        os.environ["SPICEPILOT_BRIDGE_TOKEN"] = token
    else:
        os.environ.pop("SPICEPILOT_BRIDGE_TOKEN", None)
        token = "(已禁用，仅启用 Origin 白名单)"

    eng = detect_ngspice_engine()
    console.print(
        Panel(
            f"[bold green]SpicePilot 嘉立创 EDA 本地桥接服务已启动[/bold green]\n"
            f"• 桥接地址: [cyan]http://{host}:{port}[/cyan]\n"
            f"• 安全 Token: [bold yellow]{token}[/bold yellow]（在插件右上角「模型配置」填入以防本地 CSRF）\n"
            f"• 仿真引擎: [bold]{eng.backend}[/bold] ({eng.source}) -> {eng.path or 'none'}\n"
            f"• 插件安装包: [bold]lceda-extension/dist/spicepilot-lceda.eext[/bold]\n"
            f"• 嘉立创操作: 打开嘉立创 EDA 专业版原理图 → 顶部菜单 [bold cyan]「SpicePilot AI仿真」[/bold cyan]",
            title="SpicePilot LCEDA Pro Bridge",
            border_style="cyan",
        )
    )
    uvicorn.run("spicepilot.web.app:app", host=host, port=port, reload=False)


@app.command()
def lceda(
    case_or_file: str = typer.Argument(
        ...,
        help="Built-in LCEDA case name (case1_rc_filter_sch / case2_lm358_amp_sch / case3_buck_filter_sch) or JSON/.epro file path.",
    ),
    goal: Optional[str] = typer.Option(None, "--goal", "-g", help="Optional one-sentence verification goal override."),
    mode: str = typer.Option(
        "scipy",
        "--mode",
        "-m",
        help="Closed-loop fix mode: 'scipy' (no API key required) or 'ai' (DeepSeek/GPT/Gemini).",
    ),
    provider: Optional[str] = typer.Option(None, "--provider", "-p", help="AI provider when --mode ai (deepseek/openai/gemini)."),
    e_series: str = typer.Option("E24", "--e-series", help="Preferred standard component series (E12/E24/E96)."),
    export_dir: Path = typer.Option(Path("runs"), "--export-dir", help="Directory to export reproducible simulation project & ZIP."),
) -> None:
    """Run full LCEDA Pro closed-loop verification: topology parse -> model completion -> boundary search -> RCA -> fix -> reproducible ZIP."""
    from spicepilot.spice.boundary_rca import (
        export_reproducible_project,
        localize_root_cause,
        search_failure_boundaries,
    )
    from spicepilot.spice.lceda_topology import load_lceda_file, resolve_effective_spec, topology_to_spice

    cfg = load_config()
    p = Path(case_or_file)
    if not p.is_file():
        cand = Path(__file__).resolve().parents[1] / "examples" / "lceda" / f"{Path(case_or_file).stem}.json"
        if not cand.is_file():
            console.print(f"[bold red]Error:[/bold red] LCEDA schematic file/case not found: {case_or_file}")
            raise typer.Exit(code=1)
        p = cand

    topo = load_lceda_file(p)
    active_goal = goal or topo.get("default_goal", "验证电路指标并搜索极限边界")
    conv = topology_to_spice(topo, goal=active_goal)
    if not conv.get("topology_valid", True):
        console.print(f"[bold red]原理图存在缺失引脚网络，已停止自动优化:[/bold red] {conv.get('topology_errors')}")
        raise typer.Exit(code=1)
    if not conv.get("ok"):
        console.print(f"[bold red]Topology conversion failed:[/bold red] {conv}")
        raise typer.Exit(code=1)

    init_net = conv["spice_netlist"]
    out_node = conv["output_node"]
    in_node = conv["input_node"]

    # P0-2: Unified effective spec resolution — explicit `--goal` OVERRIDES conflicting case preset specs!
    explicit_override = bool(goal and goal.strip())
    eff_spec = resolve_effective_spec(
        goal=active_goal,
        netlist=init_net,
        output_node=out_node,
        input_node=in_node,
        preset_spec_bounds=topo.get("spec_bounds"),
        preset_objectives=topo.get("objectives"),
        preset_tunable_params=topo.get("tunable_params"),
        explicit_goal_override=explicit_override,
    )
    spec_bounds = eff_spec["spec_bounds"]

    console.print(
        Panel(
            f"[bold]文档:[/bold] {conv['document_name']}\n"
            f"[bold]目标:[/bold] {active_goal}"
            + (" [yellow](显式覆盖预设规格)[/yellow]" if eff_spec["explicit_goal_override"] else "")
            + f"\n[bold]生效验收规格:[/bold] {json.dumps(spec_bounds, ensure_ascii=False)}\n"
            f"[bold]工况:[/bold] {conv['detected_analysis'].upper()} | 输出节点: `{out_node}` | 输入节点: `{in_node}`\n"
            f"[bold]自动补全模型:[/bold] "
            + (
                ", ".join(
                    f"{x['designator']}:{x['raw_model']}->{x['resolved_model']}"
                    for x in conv["model_completion"]["models_injected"]
                )
                or "纯无源器件，无需补全"
            ),
            title="① 嘉立创原理图拓扑解析与模型自动补全",
            border_style="cyan",
        )
    )

    # Step 2: Baseline boundary search + RCA
    console.print("[cyan]② 正在执行基线极限温度/负载/容差边界搜索与根因定位...[/cyan]")
    b_before = search_failure_boundaries(
        init_net,
        spec_bounds=spec_bounds,
        output_node=out_node,
        input_node=in_node,
        dll_override=cfg.ngspice_dll_path,
        bin_override=cfg.ngspice_bin_path,
    )
    rca_before = localize_root_cause(init_net, b_before, spec_bounds, topology_map=conv["component_map"])
    console.print(f"  [yellow]基线诊断:[/yellow] {rca_before['summary_zh']}")
    console.print(f"  [yellow]画布高亮目标:[/yellow] {rca_before['highlight_targets']}")

    # Step 3: Closed-loop parameter fix
    final_net = init_net
    report_md = ""
    if mode.lower() == "ai":
        console.print(f"[magenta]③ 启动 AI 闭环修正 ({provider or cfg.default_provider})...[/magenta]")
        sp_agent = SpicePilotAgent(provider=provider, config=cfg)
        ag_res = sp_agent.run(
            netlist=init_net,
            goal=active_goal,
            output_node=out_node,
            input_node=in_node,
            e_series=e_series,
        )
        final_net = ag_res.final_netlist
        report_md = ag_res.report_markdown
    else:
        console.print(f"[green]③ 启动 SciPy + ngspice 物理闭环自动寻优 ({e_series})...[/green]")
        t_params = eff_spec["tunable_params"]
        objs = eff_spec["objectives"]
        if t_params and objs:
            opt = optimize_circuit_parameters(
                netlist=init_net,
                tunable_params=t_params,
                objectives=objs,
                output_node=out_node,
                input_node=in_node,
                snap_e_series=e_series,
                prefer_lcsc_basic=True,
                spec_bounds=spec_bounds,
                max_evals=28,
                dll_override=cfg.ngspice_dll_path,
                bin_override=cfg.ngspice_bin_path,
            )
            if opt.get("can_auto_apply"):
                final_net = opt["final_netlist"]
                console.print(
                    f"  [green]寻优完成 (标称达标):[/green] evals={opt['evaluations']} | "
                    f"loss {opt['baseline_loss']} -> {opt['final_loss']} | changes={opt['changes']}"
                )
            elif opt.get("ok") and opt.get("params_valid"):
                console.print(
                    f"  [bold yellow]寻优未达标（已拒绝自动覆盖网表）:[/bold yellow] "
                    f"{opt.get('infeasible_reason') or opt.get('spec_failures')} "
                    f"(最小 loss={opt.get('final_loss')})"
                )
            else:
                console.print(
                    f"  [bold red]寻优未应用（约束不可行）:[/bold red] {opt.get('infeasible_reason') or opt.get('error')}"
                )

    # Step 4: Post-fix boundary re-verification + RCA
    console.print("[cyan]④ 正在对修正后电路复测极限温度/负载/容差边界...[/cyan]")
    b_after = search_failure_boundaries(
        final_net,
        spec_bounds=spec_bounds,
        output_node=out_node,
        input_node=in_node,
        dll_override=cfg.ngspice_dll_path,
        bin_override=cfg.ngspice_bin_path,
    )
    rca_after = localize_root_cause(final_net, b_after, spec_bounds, topology_map=conv["component_map"])

    tbl = Table(title="闭环修正前后对比", show_header=True)
    tbl.add_column("项目", style="bold")
    tbl.add_column("修正前 (Baseline)")
    tbl.add_column("修正后 (Tuned)", style="green")
    tbl.add_row("标称达标", str(b_before["nominal"]["passed"]), str(b_after["nominal"]["passed"]))
    tbl.add_row(
        "安全温区 (°C)",
        str(b_before["temperature"].get("safe_ranges_c") or b_before["temperature"].get("safe_range_c")),
        str(b_after["temperature"].get("safe_ranges_c") or b_after["temperature"].get("safe_range_c")),
    )
    tbl.add_row("温度越界阈值 (°C)", str(b_before["temperature"]["failure_threshold_c"]), str(b_after["temperature"]["failure_threshold_c"]))
    tbl.add_row("负载安全范围", str(b_before["load"].get("safe_range")), str(b_after["load"].get("safe_range")))
    tbl.add_row("1x 容差最坏角", str(b_before["tolerance"]["passed_worst_case"]), str(b_after["tolerance"]["passed_worst_case"]))
    console.print(tbl)

    from spicepilot.spice.soa_stress import run_soa_derating_check

    soa_after = run_soa_derating_check(
        final_net,
        topology_map=conv["component_map"],
        dll_override=cfg.ngspice_dll_path,
        bin_override=cfg.ngspice_bin_path,
    )

    # Step 5: Export reproducible project package (.zip)
    exp = export_reproducible_project(
        output_dir=export_dir,
        project_name=p.stem,
        initial_netlist=init_net,
        final_netlist=final_net,
        goal=active_goal,
        output_node=out_node,
        input_node=in_node,
        topology=topo,
        model_completion=conv["model_completion"],
        boundary_before=b_before,
        boundary_after=b_after,
        rca_result=rca_after,
        soa_result=soa_after if soa_after.get("ok") else None,
        spec_bounds=spec_bounds,
        report_markdown=report_md,
        e_series=e_series,
        dll_override=cfg.ngspice_dll_path,
        bin_override=cfg.ngspice_bin_path,
    )
    final_passed = bool(b_after["nominal"]["passed"])
    console.print(
        Panel(
            f"[bold {'green' if final_passed else 'yellow'}]可复现仿真工程包已交付（最终标称验收：{'PASS' if final_passed else 'FAIL - 未满足全部规格'}）[/bold {'green' if final_passed else 'yellow'}]\n"
            f"• 工程目录: [cyan]{Path(exp['project_dir']).resolve()}[/cyan]\n"
            f"• 压缩包:   [cyan]{Path(exp['zip_path']).resolve()}[/cyan]\n"
            f"• 包含文件: {', '.join(exp['files'])}",
            title="⑤ 可复现仿真工程与关键波形交付",
            border_style="green" if final_passed else "yellow",
        )
    )
    if not final_passed:
        raise typer.Exit(code=2)


@app.command()
def soa(
    netlist_or_example: str = typer.Argument(..., help="Path to SPICE netlist or built-in example name."),
    max_v_ratio: float = typer.Option(0.70, "--max-v-ratio", help="Max voltage derating ratio (default 0.70)."),
    max_p_ratio: float = typer.Option(0.50, "--max-p-ratio", help="Max power derating ratio (default 0.50)."),
) -> None:
    """Run hardware SOA electrical/thermal stress & MLCC DC-bias derating check."""
    from spicepilot.spice.soa_stress import run_soa_derating_check

    cfg = load_config()
    label, netlist_text = _resolve_netlist(netlist_or_example)
    res = run_soa_derating_check(
        netlist_text,
        max_v_ratio=max_v_ratio,
        max_p_ratio=max_p_ratio,
        dll_override=cfg.ngspice_dll_path,
        bin_override=cfg.ngspice_bin_path,
    )
    if not res.get("ok"):
        console.print(f"[bold red]SOA check failed:[/bold red] {res.get('error')}")
        raise typer.Exit(code=1)

    t = Table(title=f"SOA Stress & Derating Check ({label}) — {res['overall_status']}", show_header=True)
    t.add_column("Part", style="bold")
    t.add_column("Value")
    t.add_column("Vpeak (V)", justify="right")
    t.add_column("Pavg / Ipk", justify="right")
    t.add_column("Bias Eff%", justify="right")
    t.add_column("Status")
    t.add_column("Diagnosis")
    for it in res.get("items", []):
        st = it["status"]
        style = "red" if st == "FAIL" else ("yellow" if st == "WARNING" else ("cyan" if st == "INFO" else "green"))
        if it["kind"] == "L" and it.get("i_peak_a", 0) > 0:
            pwr_cell = f"{it['i_peak_a']:.2f}A pk"
        elif it.get("p_avg_w", 0) > 0:
            pwr_cell = f"{it['p_avg_w']*1000:.1f} mW"
        else:
            pwr_cell = "-"
        t.add_row(
            it["designator"],
            it["value"],
            f"{it['v_peak_v']:.3f}",
            pwr_cell,
            f"{it['dc_bias_eff_pct']}%" if it["dc_bias_eff_pct"] is not None else "-",
            f"[{style}]{st}[/{style}]",
            it["diagnosis_zh"],
        )
    console.print(t)
    console.print(f"[bold]Summary:[/bold] {res['summary_zh']}")


if __name__ == "__main__":
    app()
