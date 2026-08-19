"""LLM-as-judge for summary quality.

Category correctness is a string comparison. Summary quality is not, and
skipping it is how a pipeline ends up green while shipping summaries that say
nothing. The judge is reference-based: it sees the hand-written ideal summary
from the golden dataset, which makes it far more stable than asking a model to
rate quality in the abstract.

Two deliberate constraints:
  * the judge runs at temperature 0 on a pinned model, and the judge model is
    recorded in run metadata — changing it invalidates comparisons, so it must
    be visible in the diff;
  * the judge never sees the expected *category*, only the summaries, so it
    cannot leak the classification answer into the relevance score.
"""

from __future__ import annotations

import json

from .models import PromptConfig
from .providers.base import ChatMessage, LLMProvider

JUDGE_SYSTEM_PROMPT = """You are an impartial evaluator scoring the quality of \
one-sentence summaries of customer support emails.

You will receive JSON with three fields: `email`, `reference_summary` (written \
by a human support lead), and `candidate_summary` (produced by the system under \
test).

Score the candidate 1-5 on whether a support agent triaging a queue would be \
equally well served by it:
5 - captures the customer's request and the key specifics; equal to or better \
than the reference.
4 - captures the request; misses a minor specific.
3 - broadly correct but vague or missing an important detail.
2 - partially wrong, misleading, or too fragmentary to act on.
1 - wrong, empty, or unrelated to the email.

Judge only the summary. Ignore grammar, tone, and length except where they \
affect what an agent would understand. Do not reward padding.

Respond with JSON only: {"score": <1-5>, "rationale": "<max 15 words>"}"""


class JudgeError(RuntimeError):
    pass


def default_judge_config(model: str = "gpt-4o-mini") -> PromptConfig:
    from .models import utcnow

    return PromptConfig(
        version="judge-v1",
        created_at=utcnow(),
        model=model,
        temperature=0.0,
        max_output_tokens=120,
        system_prompt=JUDGE_SYSTEM_PROMPT,
        notes="Reference-based summary relevance judge.",
    )


async def score_summary(
    *,
    email: str,
    reference_summary: str,
    candidate_summary: str,
    provider: LLMProvider,
    model: str = "gpt-4o-mini",
) -> tuple[int, str]:
    """Return (score 1-5, short rationale)."""
    payload = json.dumps(
        {
            "email": email,
            "reference_summary": reference_summary,
            "candidate_summary": candidate_summary,
        },
        ensure_ascii=False,
    )
    messages: list[ChatMessage] = [
        {"role": "system", "content": JUDGE_SYSTEM_PROMPT},
        {"role": "user", "content": payload},
    ]
    response = await provider.complete(
        model=model,
        messages=messages,
        temperature=0.0,
        max_output_tokens=120,
        json_mode=True,
        purpose="judge",
    )
    return _parse_verdict(response.text)


def _parse_verdict(text: str) -> tuple[int, str]:
    try:
        data = json.loads(text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip())
    except json.JSONDecodeError as exc:
        raise JudgeError(f"judge returned non-JSON: {text[:120]!r}") from exc

    try:
        score = int(data["score"])
    except (KeyError, TypeError, ValueError) as exc:
        raise JudgeError(f"judge returned no usable score: {data!r}") from exc

    if not 1 <= score <= 5:
        raise JudgeError(f"judge score {score} out of range 1-5")

    rationale = str(data.get("rationale", ""))[:200]
    return score, rationale
