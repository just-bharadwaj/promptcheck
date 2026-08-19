from __future__ import annotations

from datetime import timedelta

import pytest

from mrd.config import ModelPricing, Settings, Thresholds
from mrd.models import (
    CaseResult,
    CaseScores,
    Category,
    Difficulty,
    EvalRun,
    GoldenDataset,
    PromptConfig,
    RunMetadata,
    TestCase,
    utcnow,
)
from mrd.scoring import summarise


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        thresholds=Thresholds(),
        pricing={"gpt-4o-mini": ModelPricing(0.15, 0.60)},
        concurrency=4,
        db_path=tmp_path / "runs.db",
        runs_dir=tmp_path / "runs",
        reports_dir=tmp_path / "out",
    )


@pytest.fixture
def dataset() -> GoldenDataset:
    def case(idx: int, category: Category, difficulty=Difficulty.EASY, acceptable=None):
        return TestCase(
            id=f"case-{idx:02d}",
            input=f"This is support email number {idx} about a {category.value} problem.",
            expected_category=category,
            ideal_summary=f"Customer reports a {category.value} problem numbered {idx}.",
            expected_difficulty=difficulty,
            notes=f"Synthetic fixture case {idx}.",
            acceptable_categories=acceptable or [],
        )

    cases = [case(i, Category.BILLING) for i in range(1, 6)]
    cases += [case(i, Category.TECHNICAL) for i in range(6, 11)]
    cases += [case(i, Category.ACCOUNT, Difficulty.HARD) for i in range(11, 16)]
    cases += [
        case(i, Category.GENERAL, Difficulty.ADVERSARIAL, [Category.BILLING])
        for i in range(16, 21)
    ]
    return GoldenDataset(
        version="test-1",
        created_at=utcnow(),
        description="Fixture dataset for unit tests.",
        cases=cases,
    )


@pytest.fixture
def prompt() -> PromptConfig:
    return PromptConfig(
        version="test-v1",
        created_at=utcnow(),
        model="gpt-4o-mini",
        system_prompt=(
            "Classify the email by primary intent into billing, technical, "
            "account or general. Write one specific sentence in the third person."
        ),
        notes="Fixture prompt.",
    )


def make_run(
    dataset: GoldenDataset,
    *,
    run_id: str = "run-a",
    failing: set[str] | None = None,
    relevance: dict[str, int] | None = None,
    predicted: dict[str, Category] | None = None,
    errors: set[str] | None = None,
    prompt_fingerprint: str = "fp-aaaa",
    prompt_version: str = "test-v1",
    provider: str = "simulated",
    judge_model: str | None = "gpt-4o-mini",
    latency_ms: float = 200.0,
    cost_per_case: float = 0.0001,
    started_offset_s: int = 0,
) -> EvalRun:
    """Build a fully-formed EvalRun with the given cases forced to fail."""
    failing, errors = failing or set(), errors or set()
    relevance, predicted = relevance or {}, predicted or {}
    results: list[CaseResult] = []

    for case in dataset.cases:
        if case.id in errors:
            results.append(
                CaseResult(
                    case_id=case.id,
                    difficulty=case.expected_difficulty,
                    expected_category=case.expected_category,
                    error="ProviderError: boom",
                    scores=CaseScores(latency_ms=latency_ms),
                    passed=False,
                )
            )
            continue

        fails = case.id in failing
        category = predicted.get(
            case.id,
            Category.GENERAL
            if fails and case.expected_category is not Category.GENERAL
            else case.expected_category,
        )
        score = relevance.get(case.id, 2 if fails else 5)
        results.append(
            CaseResult(
                case_id=case.id,
                difficulty=case.expected_difficulty,
                expected_category=case.expected_category,
                predicted_category=category,
                summary=f"Customer reports issue {case.id}.",
                scores=CaseScores(
                    category_exact=category == case.expected_category,
                    category_acceptable=category in case.accepted,
                    summary_relevance=score,
                    latency_ms=latency_ms,
                    prompt_tokens=100,
                    completion_tokens=20,
                    cost_usd=cost_per_case,
                ),
                passed=not fails,
            )
        )

    started = utcnow() + timedelta(seconds=started_offset_s)
    metadata = RunMetadata(
        run_id=run_id,
        started_at=started,
        finished_at=started + timedelta(seconds=5),
        prompt_version=prompt_version,
        prompt_fingerprint=prompt_fingerprint,
        model="gpt-4o-mini",
        judge_model=judge_model,
        dataset_version=dataset.version,
        dataset_fingerprint=dataset.fingerprint(),
        provider=provider,
    )
    return EvalRun(metadata=metadata, summary=summarise(results, dataset), results=results)
