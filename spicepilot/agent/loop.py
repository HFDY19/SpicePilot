"""SpicePilot closed-loop AI Agent for circuit verification and automated parameter tuning."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from spicepilot.config import SpicePilotConfig, load_config
from spicepilot.models.base import UnifiedLLMClient
from spicepilot.models.factory import create_llm_client
from spicepilot.tools.registry import SpiceToolRuntime, build_tool_definitions

SYSTEM_PROMPT = """You are SpicePilot, a senior analog & power electronics design engineer equipped with a real ngspice physical circuit simulator.

Your workflow for EVERY circuit verification or parameter tuning task:
1. Inspect & validate the initial netlist (`validate_netlist`) and run `complete_models` if active devices (Op-Amps, Diodes, BJTs, MOSFETs, LDOs) may lack SPICE models. ALWAYS run an initial `simulate_circuit` with `note="baseline"` first to measure real baseline physics. Never guess simulation outcomes without running ngspice.
2. When the user requests boundary verification, worst-case analysis, or root-cause localization (temperature / load / tolerance), call `analyze_boundaries_and_rca` with explicit `spec_bounds` to pinpoint root-cause components & critical network nodes BEFORE and/or AFTER tuning.
3. Compare the measured baseline metrics against the user's design specification.
4. Use circuit theory (e.g. f_c = 1/(2*pi*R*C), G = 1 + Rf/Rg, Butterworth Q = 0.7071, LC ripple ΔV = ΔI/(8*f*C) + ΔI*ESR) to calculate improved component values, or call `optimize_parameters` for multi-variable discrete E24/E96 optimization.
5. When the user requests standard components (or in general for practical hardware design), use `snap_e_series` ("E24" or "E96") in `update_components` or check 嘉立创 SMT 基础库 parts with `match_lcsc_basic` (zero extended feeder fee).
6. Call `update_components` and then `simulate_circuit` again to verify the updated circuit quantitatively. Repeat until ALL design goals are satisfied within tolerance or you reach the step limit.
7. Before concluding, run `run_soa_check` on power/biased circuits (to catch over-power resistors, over-voltage capacitors, inductor saturation, or MLCC DC-bias loss) and `generate_bom_diff` (which automatically links SOA derating and temperature-RCA C0G upgrades to LCSC Basic Library part numbers). If requested, use `compare_pcb_parasitics` to evaluate layout trace impact or `synthesize_datasheet_model` for unmodeled ICs.
8. Keep changes surgical and realistic (avoid absurd component values like 0.001 Ohm or 10 Farad unless explicitly needed).
9. Once all target specifications are verified by ngspice, stop calling tools and present a concise, structured Chinese engineering report including:
   - 目标规格与最终达标结论（逐项对比：初始基线 vs 最终实测）
   - 极限温度 / 负载 / 容差边界与根因器件/节点分析（若已执行）
   - SOA 电热降额与立创 SMT 基础库选型清单（原值 → 新值，注明标准系列与立创编号）
   - 简明电路理论依据与工程注意事项
"""


@dataclass
class AgentStepLog:
    step: int
    kind: str  # "llm" | "tool" | "done" | "error"
    summary: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class AgentRunResult:
    ok: bool
    provider: str
    model: str
    goal: str
    run_id: str
    output_dir: str
    report_markdown: str
    final_netlist: str
    initial_netlist: str
    steps_taken: int
    total_simulations: int
    total_tokens: int
    elapsed_s: float
    iterations: list[dict[str, Any]] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    reached_max_steps: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "reached_max_steps": self.reached_max_steps,
            "provider": self.provider,
            "model": self.model,
            "goal": self.goal,
            "run_id": self.run_id,
            "output_dir": self.output_dir,
            "report_markdown": self.report_markdown,
            "final_netlist": self.final_netlist,
            "initial_netlist": self.initial_netlist,
            "steps_taken": self.steps_taken,
            "total_simulations": self.total_simulations,
            "total_tokens": self.total_tokens,
            "elapsed_s": round(self.elapsed_s, 2),
            "iterations": self.iterations,
            "trace": self.trace,
            "error": self.error,
        }


EventCallback = Callable[[dict[str, Any]], None]


class SpicePilotAgent:
    """Provider-agnostic closed-loop SPICE tuning agent (DeepSeek / GPT / Gemini)."""

    def __init__(
        self,
        client: UnifiedLLMClient | None = None,
        provider: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        config: SpicePilotConfig | None = None,
    ) -> None:
        self.config = config or load_config()
        self.client = client or create_llm_client(
            provider=provider,
            model=model,
            api_key=api_key,
            base_url=base_url,
            config=self.config,
        )
        self.tools = build_tool_definitions()

    def run(
        self,
        netlist: str,
        goal: str,
        output_node: str = "out",
        input_node: str | None = None,
        max_steps: int | None = None,
        e_series: str = "E24",
        temperature: float = 0.2,
        on_event: EventCallback | None = None,
    ) -> AgentRunResult:
        t0 = time.perf_counter()
        step_limit = max_steps or self.config.max_steps
        run_id = datetime.now().strftime("%Y%m%d_%H%M%S") + f"_{self.client.provider}"
        run_dir = Path(self.config.output_dir) / run_id
        run_dir.mkdir(parents=True, exist_ok=True)

        runtime = SpiceToolRuntime(
            initial_netlist=netlist,
            output_dir=run_dir,
            dll_override=self.config.ngspice_dll_path,
            bin_override=self.config.ngspice_bin_path,
        )

        def emit(event_type: str, payload: dict[str, Any]) -> None:
            if on_event:
                try:
                    on_event({"type": event_type, **payload})
                except Exception:
                    pass

        user_prompt = (
            f"### 设计与仿真目标\n{goal}\n\n"
            f"- 重点测量输出节点：`{output_node}`\n"
            + (f"- 参考输入节点：`{input_node}`\n" if input_node else "")
            + f"- 推荐标准器件系列：`{e_series}`（如目标允许，优先使用该系列标准值）\n\n"
            f"### 初始 SPICE 网表\n```spice\n{netlist.strip()}\n```\n\n"
            "请先执行基线仿真（`simulate_circuit`, `note='baseline'`），再根据实测物理数据迭代调参并验证达标。"
        )

        messages: list[dict[str, Any]] = [{"role": "user", "content": user_prompt}]
        trace: list[dict[str, Any]] = []
        total_tokens = 0
        final_report = ""
        error_msg: str | None = None
        reached_max_steps = False

        emit(
            "start",
            {
                "run_id": run_id,
                "provider": self.client.provider,
                "model": self.client.model,
                "goal": goal,
                "max_steps": step_limit,
            },
        )

        steps_taken = 0
        try:
            for step in range(1, step_limit + 1):
                steps_taken = step
                emit("llm_request", {"step": step, "provider": self.client.provider, "model": self.client.model})

                resp = self.client.chat(
                    messages=messages,
                    tools=self.tools,
                    system_prompt=SYSTEM_PROMPT,
                    temperature=temperature,
                )
                total_tokens += int(resp.usage.get("total_tokens", 0))

                assistant_msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": resp.text,
                    "reasoning": resp.reasoning,
                    "raw_steps": resp.raw_steps,
                    "tool_calls": [
                        {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
                        for tc in resp.tool_calls
                    ],
                }
                messages.append(assistant_msg)

                step_entry = {
                    "step": step,
                    "kind": "llm",
                    "latency_ms": round(resp.latency_ms, 1),
                    "usage": resp.usage,
                    "text": resp.text,
                    "reasoning": resp.reasoning,
                    "tool_calls": [
                        {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
                        for tc in resp.tool_calls
                    ],
                }
                trace.append(step_entry)
                emit("llm_response", step_entry)

                if not resp.tool_calls:
                    final_report = resp.text.strip()
                    break

                # Execute each requested deterministic SPICE tool
                for tc in resp.tool_calls:
                    emit("tool_start", {"step": step, "tool": tc.name, "arguments": tc.arguments})
                    tool_out = runtime.execute(tc.name, tc.arguments)
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "name": tc.name,
                            "content": json.dumps(tool_out, ensure_ascii=False),
                        }
                    )
                    tool_entry = {
                        "step": step,
                        "kind": "tool",
                        "tool": tc.name,
                        "arguments": tc.arguments,
                        "result": tool_out,
                    }
                    trace.append(tool_entry)
                    emit("tool_result", tool_entry)
            else:
                # Reached max_steps while still calling tools -> ask for final summary
                reached_max_steps = True
                messages.append(
                    {
                        "role": "user",
                        "content": "已达到最大迭代步数上限，请不要再调用工具，直接基于目前最新仿真数据输出最终工程报告。",
                    }
                )
                resp = self.client.chat(
                    messages=messages,
                    tools=None,
                    system_prompt=SYSTEM_PROMPT,
                    temperature=temperature,
                )
                total_tokens += int(resp.usage.get("total_tokens", 0))
                final_report = resp.text.strip()
        except Exception as exc:
            error_msg = str(exc)
            emit("error", {"error": error_msg})

        elapsed_s = time.perf_counter() - t0
        summary = runtime.to_summary_dict()

        # Persist artifacts to runs/<run_id>/
        (run_dir / "initial.cir").write_text(runtime.initial_netlist, encoding="utf-8")
        (run_dir / "final.cir").write_text(runtime.current_netlist, encoding="utf-8")
        full_md = self._build_markdown_artifact(
            run_id=run_id,
            goal=goal,
            report=final_report,
            summary=summary,
            elapsed_s=elapsed_s,
            total_tokens=total_tokens,
        )
        (run_dir / "report.md").write_text(full_md, encoding="utf-8")
        (run_dir / "trace.json").write_text(
            json.dumps(trace, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        result = AgentRunResult(
            ok=error_msg is None and runtime.iterations != [] and not reached_max_steps,
            provider=self.client.provider,
            model=self.client.model,
            goal=goal,
            run_id=run_id,
            output_dir=str(run_dir),
            report_markdown=final_report or (f"运行异常：{error_msg}" if error_msg else ""),
            final_netlist=runtime.current_netlist,
            initial_netlist=runtime.initial_netlist,
            steps_taken=steps_taken,
            total_simulations=len(runtime.iterations),
            total_tokens=total_tokens,
            elapsed_s=elapsed_s,
            iterations=summary["iterations"],
            trace=trace,
            error=error_msg,
            reached_max_steps=reached_max_steps,
        )
        emit("done", result.to_dict())
        return result

    def _build_markdown_artifact(
        self,
        run_id: str,
        goal: str,
        report: str,
        summary: dict[str, Any],
        elapsed_s: float,
        total_tokens: int,
    ) -> str:
        lines = [
            f"# SpicePilot 电路仿真与调优报告 (`{run_id}`)",
            "",
            f"- **模型**: `{self.client.provider} / {self.client.model}`",
            f"- **设计目标**: {goal}",
            f"- **总仿真次数**: {summary['total_simulations']}",
            f"- **耗时**: {elapsed_s:.2f}s | **Tokens**: {total_tokens}",
            "",
            "---",
            "",
            report or "_未生成总结报告_",
            "",
            "---",
            "",
            "## 最终优化网表 (`final.cir`)",
            "```spice",
            summary["final_netlist"].strip(),
            "```",
        ]
        return "\n".join(lines) + "\n"
