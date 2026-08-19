"""The statistics that decide whether an alert fires at all."""

from __future__ import annotations

import pytest

from mrd.stats import linear_slope, mcnemar_exact_p, percentile


class TestMcNemar:
    def test_no_flips_is_no_evidence(self):
        assert mcnemar_exact_p(0, 0) == 1.0

    @pytest.mark.parametrize(
        ("regressed", "improved", "expected"),
        [
            (1, 0, 1.0),      # one flip proves nothing
            (2, 0, 0.5),
            (3, 0, 0.25),
            (5, 0, 0.0625),   # still not significant at 0.05
            (6, 0, 0.03125),  # the point where six one-way flips become signal
            (1, 1, 1.0),      # symmetric churn: no directional evidence
            (3, 3, 1.0),
        ],
    )
    def test_known_binomial_values(self, regressed, improved, expected):
        assert mcnemar_exact_p(regressed, improved) == pytest.approx(expected)

    def test_the_case_the_docstring_promises(self):
        """2 regressions in 80 cases is noise; 9 is not."""
        assert mcnemar_exact_p(2, 0) > 0.05
        assert mcnemar_exact_p(9, 0) < 0.05

    def test_symmetric_in_its_arguments(self):
        assert mcnemar_exact_p(7, 2) == mcnemar_exact_p(2, 7)

    def test_never_exceeds_one(self):
        for regressed in range(6):
            for improved in range(6):
                assert 0.0 <= mcnemar_exact_p(regressed, improved) <= 1.0

    def test_rejects_negative_counts(self):
        with pytest.raises(ValueError):
            mcnemar_exact_p(-1, 3)


class TestLinearSlope:
    def test_flat_series_has_no_trend(self):
        assert linear_slope([90.0] * 7) == pytest.approx(0.0)

    def test_steady_decline(self):
        assert linear_slope([95.0, 94.0, 93.0, 92.0]) == pytest.approx(-1.0)

    def test_steady_climb(self):
        assert linear_slope([80.0, 82.0, 84.0]) == pytest.approx(2.0)

    def test_detects_decline_a_flat_average_would_hide(self):
        """Same mean as a flat series, but every recent run is worse."""
        series = [95.0, 94.0, 93.0, 90.0, 89.0, 88.0, 86.0]
        assert sum(series) / len(series) == pytest.approx(90.71, abs=0.01)
        assert linear_slope(series) < -1.0

    def test_too_few_points(self):
        assert linear_slope([]) == 0.0
        assert linear_slope([91.0]) == 0.0


class TestPercentile:
    def test_empty(self):
        assert percentile([], 95) == 0.0

    def test_single_value(self):
        assert percentile([42.0], 95) == 42.0

    def test_median_interpolates(self):
        assert percentile([1.0, 2.0, 3.0, 4.0], 50) == pytest.approx(2.5)

    def test_p95_is_near_the_top(self):
        values = [float(i) for i in range(100)]
        assert percentile(values, 95) == pytest.approx(94.05, abs=0.1)

    def test_ignores_input_order(self):
        assert percentile([9.0, 1.0, 5.0], 50) == percentile([1.0, 5.0, 9.0], 50)
