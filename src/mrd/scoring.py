"""Turning raw model output into scores.

Four dimensions, because a single accuracy number hides the failures that
actually reach customers:

  category_exact       strict match against the hand-written label
  category_acceptable  match against the label plus any second label a human
                       reviewer accepted; this is what pass/fail uses
  summary_relevance    LLM-as-judge, 1-5, against the reference summary
  latency / tokens     a prompt that is 3x slower or 2x more expensive has
                       regressed even if quality held

The split between `exact` and `acceptable` is the important one. Scoring
ambiguous cases strictly makes them flip between runs on model temperature
alone, and a channel that cries wolf on ambiguity is a channel people mute.
Strict accuracy is still tracked, so genuine drift on ambiguous cases stays
visible.
"""

from __future__ import annotations

from collections import defaultdict

from .config import Settings
from .models import (
    CaseResult,
    CaseScores,
    CategoryStats,
    Classification,
    GoldenDataset,
    RunSummary,
    TestCase,
)
from .providers.base import LLMResponse
from .stats import percentile


def score_case(
    *,
    case: TestCase,
    classification: Classification | None,
    response: LLMResponse | None,
    settings: Settings,
    judge_score: int | None = None,
    judge_rationale: str | None = None,
    error: str | None = None,
    judge_enabled: bool = True,
) -> CaseResult:
    scores = CaseScores()

    if response is not None:
        pricing = settings.price_for(response.model)
        scores.latency_ms = response.latency_ms
        scores.prompt_tokens = response.prompt_tokens
        scores.completion_tokens = response.completion_tokens
        scores.cost_usd = pricing.cost(
            response.prompt_tokens, response.completion_tokens
        )

    if error is not None or classification is None:
        # An unparseable response is a failure, not a missing data point.
        # Excluding errors from the denominator is how a pipeline reports 100%
        # while half the calls are failing.
        return CaseResult(
            case_id=case.id,
            difficulty=case.expected_difficulty,
            expected_category=case.expected_category,
            error=error or "no classification returned",
            scores=scores,
            passed=False,
        )

    scores.category_exact = classification.category == case.expected_category
    scores.category_acceptable = classification.category in case.accepted
    scores.summary_relevance = judge_score
    scores.judge_rationale = judge_rationale

    summary_ok = True
    if judge_enabled:
        # A missing judge score is treated as a failure rather than a pass:
        # the judge silently erroring out must not turn the eval green.
        summary_ok = (
            judge_score is not None
            and judge_score >= settings.thresholds.min_summary_relevance
        )

    return CaseResult(
        case_id=case.id,
        difficulty=case.expected_difficulty,
        expected_category=case.expected_category,
        predicted_category=classification.category,
        summary=classification.summary,
        scores=scores,
        passed=bool(scores.category_acceptable and summary_ok),
    )


def summarise(results: list[CaseResult], dataset: GoldenDataset) -> RunSummary:
    total = len(results)
    if total == 0:
        return RunSummary()

    by_id = {c.id: c for c in dataset.cases}
    passed = sum(1 for r in results if r.passed)
    errors = sum(1 for r in results if r.error)

    per_category: dict[str, CategoryStats] = defaultdict(CategoryStats)
    per_difficulty: dict[str, CategoryStats] = defaultdict(CategoryStats)
    latencies: list[float] = []
    relevances: list[int] = []
    exact_hits = 0
    tokens = 0
    cost = 0.0

    for result in results:
        case = by_id.get(result.case_id)
        category_key = (
            case.expected_category.value if case else result.expected_category.value
        )
        per_category[category_key].total += 1
        per_difficulty[result.difficulty.value].total += 1
        if result.passed:
            per_category[category_key].passed += 1
            per_difficulty[result.difficulty.value].passed += 1
        if result.scores.category_exact:
            exact_hits += 1
        if result.scores.summary_relevance is not None:
            relevances.append(result.scores.summary_relevance)
        if result.scores.latency_ms:
            latencies.append(result.scores.latency_ms)
        tokens += result.scores.total_tokens
        cost += result.scores.cost_usd

    return RunSummary(
        total=total,
        passed=passed,
        failed=total - passed,
        errors=errors,
        pass_rate=100.0 * passed / total,
        category_accuracy=100.0 * exact_hits / total,
        mean_summary_relevance=(sum(relevances) / len(relevances)) if relevances else 0.0,
        per_category=dict(per_category),
        per_difficulty=dict(per_difficulty),
        p50_latency_ms=percentile(latencies, 50),
        p95_latency_ms=percentile(latencies, 95),
        total_tokens=tokens,
        total_cost_usd=round(cost, 6),
    )
