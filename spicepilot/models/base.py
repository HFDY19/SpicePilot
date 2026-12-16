"""Provider-agnostic LLM data models and base interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ToolDefinition:
    """Provider-agnostic function tool declaration."""

    name: str
    description: str
    parameters: dict[str, Any]

    def to_openai_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def to_gemini_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }


@dataclass
class ToolCall:
    """Normalized function/tool call emitted by any LLM provider."""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMResponse:
    """Normalized response returned by any LLM provider."""

    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    reasoning: str | None = None
    usage: dict[str, int] = field(default_factory=dict)
    raw_steps: list[dict[str, Any]] | None = None
    provider: str = ""
    model: str = ""
    latency_ms: float = 0.0


class UnifiedLLMClient(ABC):
    """Unified chat + tool-calling interface across DeepSeek, GPT, and Gemini."""

    provider: str
    model: str

    @abstractmethod
    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[ToolDefinition] | None = None,
        system_prompt: str | None = None,
        temperature: float = 0.2,
    ) -> LLMResponse:
        """Send conversation history and optional tools, returning a normalized LLMResponse."""

    def test_connection(self) -> dict[str, Any]:
        """Run a minimal ping to verify API key and model accessibility."""
        try:
            resp = self.chat(
                messages=[{"role": "user", "content": "Reply with exactly: OK"}],
                tools=None,
                system_prompt="You are a connectivity probe. Reply concisely.",
                temperature=0.0,
            )
            return {
                "ok": True,
                "provider": self.provider,
                "model": self.model,
                "reply": resp.text.strip()[:100],
                "latency_ms": round(resp.latency_ms, 1),
            }
        except Exception as exc:
            return {
                "ok": False,
                "provider": self.provider,
                "model": self.model,
                "error": str(exc),
            }
