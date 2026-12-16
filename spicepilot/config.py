"""Unified configuration management for SpicePilot (DeepSeek, GPT, Gemini, ngspice)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

ProviderName = Literal["deepseek", "openai", "gemini"]

PROVIDER_ALIASES: dict[str, ProviderName] = {
    "ds": "deepseek",
    "deepseek": "deepseek",
    "gpt": "openai",
    "openai": "openai",
    "gemini": "gemini",
    "google": "gemini",
}

PRESET_MODELS: dict[ProviderName, list[str]] = {
    "deepseek": [
        "deepseek-chat",
        "deepseek-reasoner",
    ],
    "openai": [
        "gpt-4.1",
        "gpt-4.1-mini",
        "gpt-4o",
        "o4-mini",
    ],
    "gemini": [
        "gemini-4-hydrogen",
        "gemini-4-argon",
        "gemini-4-neon",
        "gemini-4-carbon",
        "gemini-3.5-flash-lite",
    ],
}

DEFAULT_BASE_URLS: dict[ProviderName, str] = {
    "deepseek": "https://api.deepseek.com",
    "openai": "https://api.openai.com/v1",
    "gemini": "",
}

DEFAULT_MODELS: dict[ProviderName, str] = {
    "deepseek": "deepseek-chat",
    "openai": "gpt-4.1",
    "gemini": "gemini-4-hydrogen",
}


def normalize_provider(name: str) -> ProviderName:
    key = name.strip().lower()
    if key not in PROVIDER_ALIASES:
        raise ValueError(
            f"Unsupported provider '{name}'. Choose from: deepseek (ds), openai (gpt), gemini."
        )
    return PROVIDER_ALIASES[key]


@dataclass
class ProviderConfig:
    provider: ProviderName
    api_key: str = ""
    base_url: str = ""
    model: str = ""

    def is_configured(self) -> bool:
        return bool(self.api_key.strip())


@dataclass
class SpicePilotConfig:
    default_provider: ProviderName = "deepseek"
    providers: dict[ProviderName, ProviderConfig] = field(default_factory=dict)
    ngspice_dll_path: str = ""
    ngspice_bin_path: str = ""
    output_dir: Path = field(default_factory=lambda: Path("runs"))
    max_steps: int = 10

    def get_provider_config(
        self,
        provider: str | None = None,
        model_override: str | None = None,
        api_key_override: str | None = None,
        base_url_override: str | None = None,
    ) -> ProviderConfig:
        prov = normalize_provider(provider or self.default_provider)
        base = self.providers.get(
            prov,
            ProviderConfig(
                provider=prov,
                base_url=DEFAULT_BASE_URLS[prov],
                model=DEFAULT_MODELS[prov],
            ),
        )
        return ProviderConfig(
            provider=prov,
            api_key=(api_key_override if api_key_override is not None else base.api_key).strip(),
            base_url=(base_url_override if base_url_override is not None else base.base_url).strip(),
            model=(model_override or base.model or DEFAULT_MODELS[prov]).strip(),
        )

    def update_provider(
        self,
        provider: str,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
    ) -> ProviderConfig:
        prov = normalize_provider(provider)
        cfg = self.providers[prov]
        if api_key is not None and api_key.strip():
            cfg.api_key = api_key.strip()
        if base_url is not None:
            cfg.base_url = base_url.strip()
        if model is not None and model.strip():
            cfg.model = model.strip()
        return cfg

    def public_summary(self) -> dict:
        return {
            "default_provider": self.default_provider,
            "max_steps": self.max_steps,
            "output_dir": str(self.output_dir),
            "providers": {
                name: {
                    "provider": name,
                    "configured": cfg.is_configured(),
                    "model": cfg.model,
                    "base_url": cfg.base_url,
                    "preset_models": PRESET_MODELS[name],
                    "key_preview": (
                        f"{cfg.api_key[:4]}...{cfg.api_key[-4:]}"
                        if len(cfg.api_key) >= 10
                        else ("***" if cfg.api_key else "")
                    ),
                }
                for name, cfg in self.providers.items()
            },
        }


def load_config(env_path: str | Path | None = None) -> SpicePilotConfig:
    """Load SpicePilotConfig from .env and process environment variables."""
    if env_path:
        load_dotenv(env_path, override=False)
    else:
        load_dotenv(override=False)

    raw_default = os.getenv("SPICEPILOT_DEFAULT_PROVIDER", "deepseek")
    try:
        default_provider = normalize_provider(raw_default)
    except ValueError:
        default_provider = "deepseek"

    providers: dict[ProviderName, ProviderConfig] = {
        "deepseek": ProviderConfig(
            provider="deepseek",
            api_key=os.getenv("DEEPSEEK_API_KEY", ""),
            base_url=os.getenv("DEEPSEEK_BASE_URL", DEFAULT_BASE_URLS["deepseek"]),
            model=os.getenv("DEEPSEEK_MODEL", DEFAULT_MODELS["deepseek"]),
        ),
        "openai": ProviderConfig(
            provider="openai",
            api_key=os.getenv("OPENAI_API_KEY", ""),
            base_url=os.getenv("OPENAI_BASE_URL", DEFAULT_BASE_URLS["openai"]),
            model=os.getenv("OPENAI_MODEL", DEFAULT_MODELS["openai"]),
        ),
        "gemini": ProviderConfig(
            provider="gemini",
            api_key=os.getenv("GEMINI_API_KEY", "") or os.getenv("GOOGLE_API_KEY", ""),
            base_url=os.getenv("GEMINI_BASE_URL", DEFAULT_BASE_URLS["gemini"]),
            model=os.getenv("GEMINI_MODEL", DEFAULT_MODELS["gemini"]),
        ),
    }

    output_dir = Path(os.getenv("SPICEPILOT_OUTPUT_DIR", "runs"))
    max_steps = int(os.getenv("SPICEPILOT_MAX_STEPS", "10"))

    return SpicePilotConfig(
        default_provider=default_provider,
        providers=providers,
        ngspice_dll_path=os.getenv("NGSPICE_DLL_PATH", ""),
        ngspice_bin_path=os.getenv("NGSPICE_BIN_PATH", ""),
        output_dir=output_dir,
        max_steps=max_steps,
    )
