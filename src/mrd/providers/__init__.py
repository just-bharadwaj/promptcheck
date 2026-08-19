"""Provider registry."""

from __future__ import annotations

from ..config import Settings
from .base import ChatMessage, LLMProvider, LLMResponse, ProviderError, Purpose
from .simulated import SimulatedProvider

__all__ = [
    "ChatMessage",
    "LLMProvider",
    "LLMResponse",
    "ProviderError",
    "Purpose",
    "SimulatedProvider",
    "build_provider",
    "PROVIDERS",
]

PROVIDERS = ("openai", "simulated")


def build_provider(name: str, settings: Settings) -> LLMProvider:
    if name == "openai":
        from .openai_provider import OpenAIProvider

        return OpenAIProvider(settings)
    if name == "simulated":
        return SimulatedProvider()
    raise ProviderError(f"unknown provider {name!r}; expected one of {PROVIDERS}")
