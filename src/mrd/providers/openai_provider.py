"""OpenAI-backed provider.

The SDK is imported lazily so the rest of the pipeline — tests, the offline
demo, dataset validation — runs on a machine that has neither the package nor
an API key installed.
"""

from __future__ import annotations

import asyncio
import random
import time

from ..config import Settings
from .base import ChatMessage, LLMProvider, LLMResponse, ProviderError, Purpose

_RETRYABLE_STATUS = {408, 409, 429, 500, 502, 503, 504}


class OpenAIProvider(LLMProvider):
    name = "openai"

    def __init__(self, settings: Settings) -> None:
        api_key = settings.openai_api_key
        if not api_key:
            raise ProviderError(
                "OPENAI_API_KEY is not set. Export it, or run with "
                "`--provider simulated` for an offline run."
            )
        try:
            from openai import AsyncOpenAI
        except ImportError as exc:  # pragma: no cover - depends on env
            raise ProviderError(
                "The `openai` package is not installed. `pip install -e .` or "
                "run with `--provider simulated`."
            ) from exc

        self._client = AsyncOpenAI(api_key=api_key, timeout=settings.request_timeout_s)
        self._max_retries = settings.max_retries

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
        kwargs: dict = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_output_tokens,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            started = time.perf_counter()
            try:
                response = await self._client.chat.completions.create(**kwargs)
            except Exception as exc:  # noqa: BLE001 - normalised below
                last_error = exc
                if not _is_retryable(exc) or attempt == self._max_retries:
                    raise ProviderError(f"{type(exc).__name__}: {exc}") from exc
                # Full jitter: retrying a rate limit in lockstep across 8
                # concurrent workers just reproduces the rate limit.
                await asyncio.sleep(random.uniform(0, 2**attempt))
                continue

            latency_ms = (time.perf_counter() - started) * 1000
            usage = response.usage
            return LLMResponse(
                text=response.choices[0].message.content or "",
                model=response.model,
                prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
                completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
                latency_ms=latency_ms,
            )

        raise ProviderError(str(last_error))  # pragma: no cover - unreachable

    async def aclose(self) -> None:
        await self._client.close()


def _is_retryable(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    if status in _RETRYABLE_STATUS:
        return True
    name = type(exc).__name__
    return name in {
        "RateLimitError",
        "APIConnectionError",
        "APITimeoutError",
        "InternalServerError",
    }
