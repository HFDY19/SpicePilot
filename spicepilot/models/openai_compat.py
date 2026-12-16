"""OpenAI (GPT) and DeepSeek (DS) unified client via official openai SDK."""

from __future__ import annotations

import json
import time
from typing import Any

from openai import OpenAI

from spicepilot.models.base import LLMResponse, ToolCall, ToolDefinition, UnifiedLLMClient


class OpenAICompatClient(UnifiedLLMClient):
    """Supports both OpenAI (GPT / o-series) and DeepSeek (deepseek-chat / deepseek-reasoner)."""

    def __init__(
        self,
        provider: str,
        api_key: str,
        model: str,
        base_url: str | None = None,
        timeout: float = 120.0,
    ) -> None:
        if not api_key:
            raise ValueError(f"Missing API key for provider '{provider}'.")
        self.provider = provider
        self.model = model
        self.base_url = base_url or None
        self._client = OpenAI(
            api_key=api_key,
            base_url=self.base_url,
            timeout=timeout,
        )

    def _is_reasoning_model(self) -> bool:
        m = self.model.lower()
        return (
            "reasoner" in m
            or m.startswith("o1")
            or m.startswith("o3")
            or m.startswith("o4")
        )

    def _convert_messages(
        self,
        messages: list[dict[str, Any]],
        system_prompt: str | None = None,
    ) -> list[dict[str, Any]]:
        converted: list[dict[str, Any]] = []
        if system_prompt:
            converted.append({"role": "system", "content": system_prompt})

        for msg in messages:
            role = msg["role"]
            if role == "user":
                converted.append({"role": "user", "content": msg.get("content", "")})
            elif role == "assistant":
                entry: dict[str, Any] = {
                    "role": "assistant",
                    "content": msg.get("content") or "",
                }
                if msg.get("reasoning") and self.provider == "deepseek":
                    entry["reasoning_content"] = msg["reasoning"]
                tool_calls = msg.get("tool_calls") or []
                if tool_calls:
                    entry["tool_calls"] = [
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {
                                "name": tc["name"],
                                "arguments": (
                                    tc["arguments"]
                                    if isinstance(tc["arguments"], str)
                                    else json.dumps(tc["arguments"], ensure_ascii=False)
                                ),
                            },
                        }
                        for tc in tool_calls
                    ]
                converted.append(entry)
            elif role == "tool":
                converted.append(
                    {
                        "role": "tool",
                        "tool_call_id": msg["tool_call_id"],
                        "content": (
                            msg["content"]
                            if isinstance(msg["content"], str)
                            else json.dumps(msg["content"], ensure_ascii=False)
                        ),
                    }
                )
        return converted

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[ToolDefinition] | None = None,
        system_prompt: str | None = None,
        temperature: float = 0.2,
    ) -> LLMResponse:
        t0 = time.perf_counter()
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": self._convert_messages(messages, system_prompt),
        }
        if tools:
            payload["tools"] = [t.to_openai_tool() for t in tools]
            payload["tool_choice"] = "auto"

        if not self._is_reasoning_model():
            payload["temperature"] = temperature

        completion = self._client.chat.completions.create(**payload)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        choice = completion.choices[0]
        message = choice.message
        text = message.content or ""
        reasoning = getattr(message, "reasoning_content", None)

        parsed_calls: list[ToolCall] = []
        for tc in message.tool_calls or []:
            raw_args = tc.function.arguments or "{}"
            try:
                args = json.loads(raw_args)
            except json.JSONDecodeError:
                args = {"_raw_arguments": raw_args}
            parsed_calls.append(
                ToolCall(
                    id=tc.id,
                    name=tc.function.name,
                    arguments=args if isinstance(args, dict) else {"value": args},
                )
            )

        usage: dict[str, int] = {}
        if completion.usage:
            usage = {
                "input_tokens": int(getattr(completion.usage, "prompt_tokens", 0) or 0),
                "output_tokens": int(getattr(completion.usage, "completion_tokens", 0) or 0),
                "total_tokens": int(getattr(completion.usage, "total_tokens", 0) or 0),
            }

        return LLMResponse(
            text=text,
            tool_calls=parsed_calls,
            reasoning=reasoning,
            usage=usage,
            provider=self.provider,
            model=self.model,
            latency_ms=elapsed_ms,
        )
