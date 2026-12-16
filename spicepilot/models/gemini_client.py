"""Google Gemini client using the official google-genai SDK (Interactions API)."""

from __future__ import annotations

import json
import time
from typing import Any

from google import genai

from spicepilot.models.base import LLMResponse, ToolCall, ToolDefinition, UnifiedLLMClient


class GeminiInteractionsClient(UnifiedLLMClient):
    """Gemini adapter powered by google-genai Interactions API (stateless history mode)."""

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-4-hydrogen",
        base_url: str | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("Missing API key for provider 'gemini'.")
        self.provider = "gemini"
        self.model = model
        self.base_url = (base_url or "").strip()

        client_kwargs: dict[str, Any] = {"api_key": api_key}
        if self.base_url:
            client_kwargs["http_options"] = {"base_url": self.base_url}
        self._client = genai.Client(**client_kwargs)

    def _build_history(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Convert normalized conversation messages into Gemini Interactions step history."""
        history: list[dict[str, Any]] = []
        for msg in messages:
            role = msg["role"]
            if role == "user":
                history.append(
                    {
                        "type": "user_input",
                        "content": [{"type": "text", "text": str(msg.get("content", ""))}],
                    }
                )
            elif role == "assistant":
                raw_steps = msg.get("raw_steps")
                if raw_steps:
                    # Preserve exact Gemini steps (including thought signatures & function_call)
                    history.extend(raw_steps)
                else:
                    # Cross-provider fallback if history came from another model
                    text = msg.get("content") or ""
                    if text:
                        history.append(
                            {
                                "type": "model_output",
                                "content": [{"type": "text", "text": text}],
                            }
                        )
                    for tc in msg.get("tool_calls") or []:
                        history.append(
                            {
                                "type": "function_call",
                                "id": tc["id"],
                                "name": tc["name"],
                                "arguments": tc["arguments"],
                            }
                        )
            elif role == "tool":
                result_text = (
                    msg["content"]
                    if isinstance(msg["content"], str)
                    else json.dumps(msg["content"], ensure_ascii=False)
                )
                history.append(
                    {
                        "type": "function_result",
                        "name": msg.get("name", "tool"),
                        "call_id": msg["tool_call_id"],
                        "result": [{"type": "text", "text": result_text}],
                    }
                )
        return history

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[ToolDefinition] | None = None,
        system_prompt: str | None = None,
        temperature: float = 0.2,
    ) -> LLMResponse:
        t0 = time.perf_counter()
        history = self._build_history(messages)

        kwargs: dict[str, Any] = {
            "model": self.model,
            "input": history,
            "store": False,
        }
        if system_prompt:
            kwargs["system_instruction"] = system_prompt
        if tools:
            kwargs["tools"] = [t.to_gemini_tool() for t in tools]
        if temperature is not None:
            kwargs["generation_config"] = {"temperature": temperature}

        interaction = self._client.interactions.create(**kwargs)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        text = interaction.output_text or ""
        tool_calls: list[ToolCall] = []
        thought_parts: list[str] = []
        raw_steps: list[dict[str, Any]] = []

        for step in interaction.steps or []:
            if hasattr(step, "model_dump"):
                raw_steps.append(step.model_dump(exclude_none=True))
            step_type = getattr(step, "type", None)
            if step_type == "function_call":
                args = getattr(step, "arguments", None) or {}
                if not isinstance(args, dict):
                    args = {"value": args}
                tool_calls.append(
                    ToolCall(
                        id=str(getattr(step, "id", "")),
                        name=str(getattr(step, "name", "")),
                        arguments=args,
                    )
                )
            elif step_type == "thought":
                summary = getattr(step, "summary", None) or []
                for item in summary:
                    t = getattr(item, "text", None)
                    if t:
                        thought_parts.append(str(t))

        usage_obj = getattr(interaction, "usage", None)
        usage: dict[str, int] = {}
        if usage_obj is not None:
            usage = {
                "input_tokens": int(getattr(usage_obj, "total_input_tokens", 0) or 0),
                "output_tokens": int(getattr(usage_obj, "total_output_tokens", 0) or 0),
                "total_tokens": int(getattr(usage_obj, "total_tokens", 0) or 0),
            }

        return LLMResponse(
            text=text,
            tool_calls=tool_calls,
            reasoning="\n".join(thought_parts) if thought_parts else None,
            usage=usage,
            raw_steps=raw_steps,
            provider=self.provider,
            model=self.model,
            latency_ms=elapsed_ms,
        )
