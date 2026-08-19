"""Run-over-run diffing and the merge-gate verdict."""

from __future__ import annotations

import pytest

from mrd.compare import compare_runs
from mrd.models import Category, Status
from tests.conftest import make_run


class TestChangeDetection:
    def test_identifies_regressions_by_name(self, dataset, settings):
        baseline = make_run(dataset, run_id="base")
        candidate = make_run(dataset, run_id="cand", failing={"case-03", "case-07"})
        report = compare_runs(baseline, candidate, dataset, settings)
        assert [d.case_id for d in report.regressions] == ["case-03", "case-07"]
        assert report.improvements == []

    def test_identifies_improvements(self, dataset, settings):
        baseline = make_run(dataset, run_id="base", failing={"case-04"})
        candidate = make_run(dataset, run_id="cand")
        report = compare_runs(baseline, candidate, dataset, settings)
        assert [d.case_id for d in report.improvements] == ["case-04"]
        assert report.regressions == []

    def test_churn_is_tracked_separately_and_does_not_block(self, dataset, settings):
        """Failed before, fails now, but differently. Worth seeing, not worth blocking."""
        baseline = make_run(
            dataset, run_id="base", failing={"case-01"}, predicted={"case-01": Category.TECHNICAL}
        )
        candidate = make_run(
            dataset, run_id="cand", failing={"case-01"}, predicted={"case-01": Category.ACCOUNT}
        )
        report = compare_runs(baseline, candidate, dataset, settings)
        assert [d.case_id for d in report.churn] == ["case-01"]
        assert report.regressions == []
        assert report.status is Status.PASS

    def test_a_case_failing_identically_in_both_runs_is_not_a_change(self, dataset, settings):
        baseline = make_run(dataset, run_id="base", failing={"case-01"})
        candidate = make_run(dataset, run_id="cand", failing={"case-01"})
        report = compare_runs(baseline, candidate, dataset, settings)
        assert not report.regressions and not report.improvements and not report.churn

    def test_side_by_side_snapshots_carry_both_outputs(self, dataset, settings):
        baseline = make_run(dataset, run_id="base")
        candidate = make_run(dataset, run_id="cand", failing={"case-02"})
        diff = compare_runs(baseline, candidate, dataset, settings).regressions[0]
        assert diff.baseline.passed and not diff.candidate.passed
        assert diff.baseline.category is Category.BILLING
        assert diff.ideal_summary, "the human reference must be shown alongside"
        assert diff.input_excerpt


class TestThresholds:
    def test_small_drop_stays_green(self, dataset, settings):
        """1 case in 20 is 5pp — over the warn line, but statistically noise."""
        baseline = make_run(dataset, run_id="base")
        candidate = make_run(dataset, run_id="cand", failing={"case-05"})
        report = compare_runs(baseline, candidate, dataset, settings)
        assert report.status is Status.PASS
        assert not report.significance.significant
        assert "within noise" in " ".join(report.reasons)

    def test_significant_drop_below_critical_warns(self, dataset, settings):
        settings.thresholds.critical_pass_rate_drop = 50.0
        baseline = make_run(dataset, run_id="base")
        candidate = make_run(
            dataset, run_id="cand", failing={f"case-{i:02d}" for i in range(1, 8)}
        )
        report = compare_runs(baseline, candidate, dataset, settings)
        assert report.status is Status.WARN
        assert report.significance.significant

    def test_large_drop_blocks_the_merge(self, dataset, settings):
        baseline = make_run(dataset, run_id="base")
        candidate = make_run(
            dataset, run_id="cand", failing={f"case-{i:02d}" for i in range(1, 9)}
        )
        report = compare_runs(baseline, candidate, dataset, settings)
        assert report.status is Status.FAIL
        assert "critical threshold" in " ".join(report.reasons)

    def test_critical_is_never_downgraded_by_the_noise_gate(self, dataset, settings):
        """8pp is acted on even if the flips could technically be chance."""
        settings.thresholds.critical_pass_rate_drop = 4.0
        settings.thresholds.require_significance_for_warn = True
        baseline = make_run(dataset, run_id="base")
        candidate = make_run(dataset, run_id="cand", failing={"case-01"})
        report = compare_runs(baseline, candidate, dataset, settings)
        assert report.status is Status.FAIL
        assert not report.significance.significant

    def test_noise_gate_can_be_switched_off(self, dataset, settings):
        settings.thresholds.require_significance_for_warn = False
        baseline = make_run(dataset, run_id="base")
        candidate = make_run(dataset, run_id="cand", failing={"case-05"})
        assert compare_runs(baseline, candidate, dataset, settings).status is Status.WARN

    def test_absolute_floor_fails_even_without_a_drop(self, dataset, settings):
        """A run can be flat against its baseline and still be unacceptable."""
        settings.thresholds.min_absolute_pass_rate = 96.0
        baseline = make_run(dataset, run_id="base", failing={"case-01"})
        candidate = make_run(dataset, run_id="cand", failing={"case-01"})
        report = compare_runs(baseline, candidate, dataset, settings)
        assert report.pass_rate_delta == 0.0
        assert report.status is Status.FAIL
        assert "absolute floor" in " ".join(report.reasons)

    def test_floor_is_not_tripped_when_exactly_met(self, dataset, settings):
        settings.thresholds.min_absolute_pass_rate = 95.0
        baseline = make_run(dataset, run_id="base", failing={"case-01"})
        candidate = make_run(dataset, run_id="cand", failing={"case-01"})
        assert compare_runs(baseline, candidate, dataset, settings).status is Status.PASS


class TestNonQualityRegressions:
    def test_new_unusable_responses_warn(self, dataset, settings):
        baseline = make_run(dataset, run_id="base")
        candidate = make_run(dataset, run_id="cand", errors={"case-09"})
        report = compare_runs(baseline, candidate, dataset, settings)
        assert report.status is Status.WARN
        assert "output contract" in " ".join(report.reasons)

    def test_latency_blowup_warns(self, dataset, settings):
        baseline = make_run(dataset, run_id="base", latency_ms=200)
        candidate = make_run(dataset, run_id="cand", latency_ms=5000)
        report = compare_runs(baseline, candidate, dataset, settings)
        assert report.status is Status.WARN
        assert "p95 latency" in " ".join(report.reasons)

    def test_cost_blowup_warns(self, dataset, settings):
        baseline = make_run(dataset, run_id="base", cost_per_case=0.0001)
        candidate = make_run(dataset, run_id="cand", cost_per_case=0.001)
        report = compare_runs(baseline, candidate, dataset, settings)
        assert report.status is Status.WARN
        assert "Cost per run" in " ".join(report.reasons)

    def test_a_changed_judge_model_invalidates_the_comparison(self, dataset, settings):
        baseline = make_run(dataset, run_id="base", judge_model="gpt-4o-mini")
        candidate = make_run(dataset, run_id="cand", judge_model="gpt-4o")
        report = compare_runs(baseline, candidate, dataset, settings)
        assert report.status is Status.WARN
        assert "Judge model changed" in " ".join(report.reasons)


class TestDeltas:
    def test_pass_rate_delta_is_in_percentage_points(self, dataset, settings):
        baseline = make_run(dataset, run_id="base")
        candidate = make_run(dataset, run_id="cand", failing={"case-01", "case-02"})
        report = compare_runs(baseline, candidate, dataset, settings)
        assert report.pass_rate_delta == pytest.approx(-10.0)

    def test_per_category_deltas_localise_the_damage(self, dataset, settings):
        baseline = make_run(dataset, run_id="base")
        candidate = make_run(dataset, run_id="cand", failing={"case-06", "case-07"})
        report = compare_runs(baseline, candidate, dataset, settings)
        assert report.per_category_delta["technical"] == pytest.approx(-40.0)
        assert report.per_category_delta["billing"] == pytest.approx(0.0)

    def test_improvement_is_reported_positively(self, dataset, settings):
        baseline = make_run(dataset, run_id="base", failing={"case-01", "case-02"})
        candidate = make_run(dataset, run_id="cand")
        report = compare_runs(baseline, candidate, dataset, settings)
        assert report.pass_rate_delta == pytest.approx(10.0)
        assert report.status is Status.PASS
        assert "improved" in " ".join(report.reasons)

    def test_deltas_use_shared_cases_only(self, dataset, settings):
        """A grown dataset must not be mistaken for a quality change."""
        baseline = make_run(dataset, run_id="base")
        candidate = make_run(dataset, run_id="cand")
        candidate.results = [r for r in candidate.results if r.case_id != "case-20"]
        report = compare_runs(baseline, candidate, dataset, settings)
        assert report.shared_cases == 19
        assert report.pass_rate_delta == pytest.approx(0.0)

    def test_no_overlap_is_reported_rather_than_divided_by_zero(self, dataset, settings):
        baseline = make_run(dataset, run_id="base")
        candidate = make_run(dataset, run_id="cand")
        candidate.results = []
        report = compare_runs(baseline, candidate, dataset, settings)
        assert report.shared_cases == 0
        assert report.status is Status.WARN
