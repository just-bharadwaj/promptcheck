"""Pass/fail rules for a single case."""

from __future__ import annotations

import pytest

from mrd.models import Category, Classification, Difficulty, TestCase
from mrd.providers.base import LLMResponse
from mrd.scoring import score_case, summarise


@pytest.fixture
def case() -> TestCase:
    return TestCase(
        id="bil-006",
        input="The billing page is blank and the overage charge looks wrong.",
        expected_category=Category.BILLING,
        ideal_summary="Customer cannot load billing and disputes an overage charge.",
        expected_difficulty=Difficulty.HARD,
        notes="Ambiguous between billing and technical.",
        acceptable_categories=[Category.TECHNICAL],
    )


@pytest.fixture
def response() -> LLMResponse:
    return LLMResponse(
        text="{}", model="gpt-4o-mini", prompt_tokens=400, completion_tokens=50, latency_ms=312.0
    )


def classification(category: Category, summary: str = "Customer disputes a charge.") -> Classification:
    return Classification(category=category, summary=summary)


class TestCategoryScoring:
    def test_exact_match_scores_both_dimensions(self, case, response, settings):
        result = score_case(
            case=case,
            classification=classification(Category.BILLING),
            response=response,
            settings=settings,
            judge_score=5,
        )
        assert result.scores.category_exact
        assert result.scores.category_acceptable
        assert result.passed

    def test_accepted_second_label_passes_but_is_not_strictly_exact(
        self, case, response, settings
    ):
        """The design decision that keeps ambiguous cases from flapping."""
        result = score_case(
            case=case,
            classification=classification(Category.TECHNICAL),
            response=response,
            settings=settings,
            judge_score=4,
        )
        assert result.passed
        assert result.scores.category_acceptable
        assert not result.scores.category_exact

    def test_wrong_category_fails(self, case, response, settings):
        result = score_case(
            case=case,
            classification=classification(Category.ACCOUNT),
            response=response,
            settings=settings,
            judge_score=5,
        )
        assert not result.passed


class TestSummaryScoring:
    def test_low_relevance_fails_even_with_the_right_category(self, case, response, settings):
        result = score_case(
            case=case,
            classification=classification(Category.BILLING),
            response=response,
            settings=settings,
            judge_score=2,
        )
        assert not result.passed, "correct routing with a useless summary is a failure"

    def test_threshold_is_inclusive(self, case, response, settings):
        assert settings.thresholds.min_summary_relevance == 3
        result = score_case(
            case=case,
            classification=classification(Category.BILLING),
            response=response,
            settings=settings,
            judge_score=3,
        )
        assert result.passed

    def test_missing_judge_score_fails_closed(self, case, response, settings):
        """A judge that silently errors must not turn the eval green."""
        result = score_case(
            case=case,
            classification=classification(Category.BILLING),
            response=response,
            settings=settings,
            judge_score=None,
            judge_rationale="judge unavailable: timeout",
        )
        assert not result.passed

    def test_judge_disabled_scores_on_category_alone(self, case, response, settings):
        result = score_case(
            case=case,
            classification=classification(Category.BILLING),
            response=response,
            settings=settings,
            judge_score=None,
            judge_enabled=False,
        )
        assert result.passed


class TestErrorsAndCost:
    def test_error_is_a_failure_not_a_missing_data_point(self, case, response, settings):
        result = score_case(
            case=case,
            classification=None,
            response=response,
            settings=settings,
            error="FeatureError: response was not valid JSON",
        )
        assert not result.passed
        assert result.error
        assert result.scores.latency_ms == 312.0, "telemetry survives a parse failure"

    def test_cost_uses_the_configured_price_table(self, case, response, settings):
        result = score_case(
            case=case,
            classification=classification(Category.BILLING),
            response=response,
            settings=settings,
            judge_score=5,
        )
        expected = (400 * 0.15 + 50 * 0.60) / 1_000_000
        assert result.scores.cost_usd == pytest.approx(expected)

    def test_unknown_model_reports_zero_rather_than_guessing(self, case, settings):
        response = LLMResponse(
            text="{}", model="some-new-model", prompt_tokens=999, completion_tokens=99, latency_ms=1.0
        )
        result = score_case(
            case=case,
            classification=classification(Category.BILLING),
            response=response,
            settings=settings,
            judge_score=5,
        )
        assert result.scores.cost_usd == 0.0


class TestSummarise:
    def test_errors_stay_in_the_denominator(self, dataset, settings):
        from tests.conftest import make_run

        run = make_run(dataset, errors={"case-01", "case-02"})
        assert run.summary.total == 20
        assert run.summary.errors == 2
        assert run.summary.pass_rate == pytest.approx(90.0)

    def test_slices_by_category_and_difficulty(self, dataset, settings):
        from tests.conftest import make_run

        run = make_run(dataset, failing={"case-01", "case-11"})
        assert run.summary.per_category["billing"].passed == 4
        assert run.summary.per_category["technical"].passed == 5
        assert run.summary.per_difficulty["hard"].passed == 4

    def test_empty_results(self, dataset):
        assert summarise([], dataset).total == 0
