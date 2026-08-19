"""Provider interface.

The eval engine talks to this, never to a vendor SDK directly. Swapping
gpt-4o-mini for Claude or a local model is a new class in this package, not a
rewrite of the pipeline.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol, TypedDict


class ChatMessage(TypedDict):
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass
class LLMResponse:
    text: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: float


Purpose = Literal["classify", "judge"]


class LLMProvider(Protocol):
    """Minimal surface the pipeline depends on."""

    name: str

    async def complete(
        self,
        *,
        model: str,
        messages: list[ChatMessage],
        temperature: float = 0.0,
        max_output_tokens: int = 300,
        json_mode: bool = True,
        purpose: Purpose = "classify",
    ) -> LLMResponse:
        """Return a single completion.

        `purpose` is metadata: real providers ignore it, the offline simulator
        uses it to decide whether it is being asked to classify or to judge.
        """
        ...

    async def aclose(self) -> None: ...


class ProviderError(RuntimeError):
    """Raised when a provider fails after exhausting retries."""
