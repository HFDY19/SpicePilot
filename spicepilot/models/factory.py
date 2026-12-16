"""Factory for instantiating DeepSeek, OpenAI GPT, or Google Gemini clients."""

from __future__ import annotations

from spicepilot.config import SpicePilotConfig, load_config
from spicepilot.models.base import UnifiedLLMClient
from spicepilot.models.gemini_client import GeminiInteractionsClient
from spicepilot.models.openai_compat import OpenAICompatClient


def create_llm_client(
    provider: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    config: SpicePilotConfig | None = None,
) -> UnifiedLLMClient:
    """Create a UnifiedLLMClient for deepseek (ds), openai (gpt), or gemini."""
    cfg = config or load_config()
    pcfg = cfg.get_provider_config(
        provider=provider,
        model_override=model,
        api_key_override=api_key,
        base_url_override=base_url,
    )

    if pcfg.provider == "gemini":
        # If user points Gemini to an OpenAI-compatible relay (e.g. ending in /v1),
        # automatically route via OpenAI-compatible client for maximum compatibility.
        if pcfg.base_url and pcfg.base_url.rstrip("/").endswith("/v1"):
            return OpenAICompatClient(
                provider="gemini",
                api_key=pcfg.api_key,
                model=pcfg.model,
                base_url=pcfg.base_url,
            )
        return GeminiInteractionsClient(
            api_key=pcfg.api_key,
            model=pcfg.model,
            base_url=pcfg.base_url or None,
        )

    return OpenAICompatClient(
        provider=pcfg.provider,
        api_key=pcfg.api_key,
        model=pcfg.model,
        base_url=pcfg.base_url or None,
    )
