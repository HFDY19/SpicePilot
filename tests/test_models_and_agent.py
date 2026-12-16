"""Unit tests for provider normalization, LLM message converters, and full closed-loop Agent."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from spicepilot.agent.loop import SpicePilotAgent
from spicepilot.config import SpicePilotConfig, normalize_provider
from spicepilot.models.base import LLMResponse, ToolCall, ToolDefinition, UnifiedLLMClient
from spicepilot.models.gemini_client import GeminiInteractionsClient
from spicepilot.models.openai_compat import OpenAICompatClient
from spicepilot.tools.registry import load_example_circuit


@pytest.mark.parametrize(
    ("alias", "expected"),
    [
        ("ds", "deepseek"),
        ("DEEPSEEK", "deepseek"),
        ("  ds ", "deepseek"),
        ("gpt", "openai"),
        ("OpenAI", "openai"),
        ("gemini", "gemini"),
        ("google", "gemini"),
    ],
)
def test_normalize_provider_aliases(alias: str, expected: str) -> None:
    assert normalize_provider(alias) == expected


def test_normalize_provider_invalid_raises() -> None:
    with pytest.raises(ValueError):
        normalize_provider("unknown_llm")


def test_openai_compat_message_conversion_and_deepseek_reasoning() -> None:
    ds_client = OpenAICompatClient(
        provider="deepseek",
        api_key="sk-test-dummy",
        model="deepseek-reasoner",
        base_url="https://api.deepseek.com",
    )
    gpt_client = OpenAICompatClient(
        provider="openai",
        api_key="sk-test-dummy",
        model="gpt-4.1",
        base_url="https://api.openai.com/v1",
    )

    assert ds_client._is_reasoning_model() is True
    assert gpt_client._is_reasoning_model() is False

    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "Tune R1 for 1 kHz."},
        {
            "role": "assistant",
            "content": "Let me simulate first.",
            "reasoning": "Need baseline f_3db before computing R1 = 1/(2*pi*fc*C1).",
            "tool_calls": [
                {
                    "id": "call_1",
                    "name": "simulate_circuit",
                    "arguments": {"output_node": "out", "note": "baseline"},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call_1",
            "name": "simulate_circuit",
            "content": {"metrics": {"primary": {"f_3db_hz": 160.3}}},
        },
    ]

    ds_msgs = ds_client._convert_messages(messages, system_prompt="You are SpicePilot.")
    assert ds_msgs[0] == {"role": "system", "content": "You are SpicePilot."}
    assert ds_msgs[1] == {"role": "user", "content": "Tune R1 for 1 kHz."}
    # DeepSeek preserves reasoning_content for multi-turn tool calls
    assert ds_msgs[2]["role"] == "assistant"
    assert ds_msgs[2]["reasoning_content"] == "Need baseline f_3db before computing R1 = 1/(2*pi*fc*C1)."
    assert ds_msgs[2]["tool_calls"][0]["id"] == "call_1"
    assert ds_msgs[2]["tool_calls"][0]["function"]["name"] == "simulate_circuit"
    assert json.loads(ds_msgs[2]["tool_calls"][0]["function"]["arguments"]) == {
        "output_node": "out",
        "note": "baseline",
    }
    assert ds_msgs[3]["role"] == "tool"
    assert ds_msgs[3]["tool_call_id"] == "call_1"
    assert json.loads(ds_msgs[3]["content"])["metrics"]["primary"]["f_3db_hz"] == 160.3

    # OpenAI GPT client does NOT attach DeepSeek's reasoning_content field
    gpt_msgs = gpt_client._convert_messages(messages, system_prompt="You are SpicePilot.")
    assert "reasoning_content" not in gpt_msgs[2]


def test_gemini_interactions_history_conversion_raw_steps_and_function_result() -> None:
    gem_client = GeminiInteractionsClient(api_key="AIza-test-dummy", model="gemini-4-hydrogen")

    raw_thought_and_call = [
        {"type": "thought", "signature": "sig_abc123", "summary": [{"type": "text", "text": "Compute R1"}]},
        {
            "type": "function_call",
            "id": "gem_call_1",
            "name": "simulate_circuit",
            "arguments": {"output_node": "out", "note": "baseline"},
        },
    ]

    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "Run baseline simulation."},
        {
            "role": "assistant",
            "content": "",
            "raw_steps": raw_thought_and_call,
            "tool_calls": [
                {"id": "gem_call_1", "name": "simulate_circuit", "arguments": {"output_node": "out"}}
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "gem_call_1",
            "name": "simulate_circuit",
            "content": '{"ok": true, "f_3db_hz": 160.3}',
        },
        # Cross-provider assistant message without raw_steps -> fallback conversion
        {
            "role": "assistant",
            "content": "Now updating R1.",
            "tool_calls": [
                {"id": "x_call_2", "name": "update_components", "arguments": {"updates": {"R1": "1.6k"}}}
            ],
        },
    ]

    history = gem_client._build_history(messages)

    assert history[0] == {
        "type": "user_input",
        "content": [{"type": "text", "text": "Run baseline simulation."}],
    }
    # raw_steps preserved verbatim (including thought signature)
    assert history[1] == raw_thought_and_call[0]
    assert history[2] == raw_thought_and_call[1]
    # tool result converted to Gemini function_result format
    assert history[3] == {
        "type": "function_result",
        "name": "simulate_circuit",
        "call_id": "gem_call_1",
        "result": [{"type": "text", "text": '{"ok": true, "f_3db_hz": 160.3}'}],
    }
    # Fallback conversion when raw_steps absent
    assert history[4] == {
        "type": "model_output",
        "content": [{"type": "text", "text": "Now updating R1."}],
    }
    assert history[5] == {
        "type": "function_call",
        "id": "x_call_2",
        "name": "update_components",
        "arguments": {"updates": {"R1": "1.6k"}},
    }


class ScriptedRCClosedLoopLLM(UnifiedLLMClient):
    """Deterministic scripted LLM executing the full 4-step RC low-pass tuning closed loop."""

    def __init__(self) -> None:
        self.provider = "mock"
        self.model = "scripted-rc-tuner"
        self.turn = 0
        self.observed_tool_results: list[dict[str, Any]] = []

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[ToolDefinition] | None = None,
        system_prompt: str | None = None,
        temperature: float = 0.2,
    ) -> LLMResponse:
        self.turn += 1
        if messages and messages[-1]["role"] == "tool":
            self.observed_tool_results.append(json.loads(messages[-1]["content"]))

        if self.turn == 1:
            return LLMResponse(
                text="Step 1: Running baseline ngspice simulation.",
                tool_calls=[
                    ToolCall(
                        id="tc_1",
                        name="simulate_circuit",
                        arguments={"output_node": "out", "note": "baseline"},
                    )
                ],
                usage={"input_tokens": 120, "output_tokens": 30, "total_tokens": 150},
                provider=self.provider,
                model=self.model,
                latency_ms=12.0,
            )

        if self.turn == 2:
            # Verify baseline measurement reached the LLM
            baseline_f3db = self.observed_tool_results[-1]["metrics"]["primary"]["f_3db_hz"]
            assert 155.0 <= baseline_f3db <= 165.0
            return LLMResponse(
                text="Step 2: Baseline is ~160 Hz; setting R1=1.59k snapped to E24.",
                tool_calls=[
                    ToolCall(
                        id="tc_2",
                        name="update_components",
                        arguments={"updates": {"R1": "1.59k"}, "snap_e_series": "E24"},
                    )
                ],
                usage={"input_tokens": 180, "output_tokens": 35, "total_tokens": 215},
                provider=self.provider,
                model=self.model,
                latency_ms=11.0,
            )

        if self.turn == 3:
            # Verify E24 snap occurred (1.59k -> 1.6k)
            changes = self.observed_tool_results[-1]["changes"]
            assert changes[0]["target"] == "R1"
            assert changes[0]["new"] == "1.6k"
            return LLMResponse(
                text="Step 3: Re-simulating tuned E24 circuit.",
                tool_calls=[
                    ToolCall(
                        id="tc_3",
                        name="simulate_circuit",
                        arguments={"output_node": "out", "note": "tuned_e24"},
                    )
                ],
                usage={"input_tokens": 220, "output_tokens": 30, "total_tokens": 250},
                provider=self.provider,
                model=self.model,
                latency_ms=10.0,
            )

        # Step 4: Final verified engineering report
        tuned_f3db = self.observed_tool_results[-1]["metrics"]["primary"]["f_3db_hz"]
        return LLMResponse(
            text=(
                "## 闭环调参工程报告\n\n"
                f"- **基线实测**：`f_3db ≈ 160.3 Hz` (`R1 = 10k`, `C1 = 100n`)\n"
                f"- **最终实测**：`f_3db = {tuned_f3db:.1f} Hz` (`R1 = 1.6k` E24 标准件)\n"
                "- **结论**：满足 1 kHz ±5% 目标规格。"
            ),
            tool_calls=[],
            usage={"input_tokens": 260, "output_tokens": 80, "total_tokens": 340},
            provider=self.provider,
            model=self.model,
            latency_ms=9.0,
        )


def test_spicepilot_agent_closed_loop_end_to_end(tmp_path: Path) -> None:
    rc_netlist = load_example_circuit("rc_lowpass")
    mock_llm = ScriptedRCClosedLoopLLM()
    cfg = SpicePilotConfig(output_dir=tmp_path, max_steps=6)

    events: list[str] = []
    agent = SpicePilotAgent(client=mock_llm, config=cfg)
    result = agent.run(
        netlist=rc_netlist,
        goal="将一阶 RC 低通滤波器的 -3dB 截止频率调至 1 kHz（允许误差 ±5%），使用 E24 标准电阻",
        output_node="out",
        e_series="E24",
        on_event=lambda ev: events.append(ev["type"]),
    )

    assert result.ok is True
    assert result.error is None
    assert result.total_simulations == 2
    assert result.steps_taken == 4
    assert result.total_tokens == 150 + 215 + 250 + 340
    assert "R1 in out 1.6k" in result.final_netlist
    assert "闭环调参工程报告" in result.report_markdown

    # Verify baseline vs tuned physical metrics
    baseline_metrics = result.iterations[0]["metrics"]["primary"]
    final_metrics = result.iterations[-1]["metrics"]["primary"]
    assert 155.0 <= baseline_metrics["f_3db_hz"] <= 165.0
    assert 950.0 <= final_metrics["f_3db_hz"] <= 1050.0

    # Verify persisted run artifacts inside tmp_path
    run_dir = Path(result.output_dir)
    assert run_dir.is_dir()
    assert run_dir.parent == tmp_path
    assert (run_dir / "report.md").is_file()
    assert (run_dir / "final.cir").is_file()
    assert (run_dir / "initial.cir").is_file()
    assert (run_dir / "trace.json").is_file()
    assert "R1 in out 1.6k" in (run_dir / "final.cir").read_text(encoding="utf-8")

    png_files = sorted(run_dir.glob("*.png"))
    assert len(png_files) == 2
    for png in png_files:
        assert png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

    # Verify event callback lifecycle
    assert events[0] == "start"
    assert events[-1] == "done"
    assert "tool_start" in events and "tool_result" in events
