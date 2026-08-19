"""The LLM feature under test: a support email classifier.

This is deliberately the whole feature — one function, one typed output, the
prompt injected as a parameter. Production code would import `classify_email`
and never think about evaluation; the eval pipeline calls exactly the same
function the product calls, which is the only way the scores mean anything.
"""

from __future__ import annotations

import json
import re

from pydantic import ValidationError

from .models import Classification, PromptConfig
from .providers.base import ChatMessage, LLMProvider, LLMResponse

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)


class FeatureError(RuntimeError):
    """The model returned something that is not a valid Classification."""


def build_messages(email: str, config: PromptConfig) -> list[ChatMessage]:
    """Assemble the chat payload: system prompt, few-shot turns, then the email.

    Few-shot examples are replayed as real user/assistant turns rather than
    pasted into the system prompt — the model treats them as demonstrated
    behaviour instead of instructions to reason about.
    """
    messages: list[ChatMessage] = [{"role": "system", "content": config.system_prompt}]
    for example in config.few_shot:
        messages.append({"role": "user", "content": example.email})
        messages.append(
            {
                "role": "assistant",
                "content": json.dumps(
                    {"category": example.category.value, "summary": example.summary}
                ),
            }
        )
    messages.append({"role": "user", "content": email})
    return messages


async def classify_email(
    email: str,
    config: PromptConfig,
    provider: LLMProvider,
) -> tuple[Classification, LLMResponse]:
    """Classify one support email. Returns the result and the raw call telemetry."""
    if not email.strip():
        raise FeatureError("email body is empty")

    response = await provider.complete(
        model=config.model,
        messages=build_messages(email, config),
        temperature=config.temperature,
        max_output_tokens=config.max_output_tokens,
        json_mode=True,
        purpose="classify",
    )
    return parse_classification(response.text), response


def parse_classification(text: str) -> Classification:
    """Parse the model's response into the output contract.

    Tolerates a fenced code block, which some models emit even in JSON mode.
    Everything past that is a hard error: silently coercing a malformed
    response into a default category would hide the exact failure the eval
    exists to catch.
    """
    payload = text.strip()
    fenced = _FENCE_RE.search(payload)
    if fenced:
        payload = fenced.group(1).strip()

    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise FeatureError(f"response was not valid JSON: {payload[:160]!r}") from exc

    if not isinstance(data, dict):
        raise FeatureError(f"expected a JSON object, got {type(data).__name__}")

    # Normalise the two harmless shape variations models actually produce,
    # rather than failing a run over a capitalised label.
    if isinstance(data.get("category"), str):
        data["category"] = data["category"].strip().lower()
    data = {k: v for k, v in data.items() if k in {"category", "summary"}}

    try:
        return Classification.model_validate(data)
    except ValidationError as exc:
        raise FeatureError(f"response did not match the output contract: {exc}") from exc
