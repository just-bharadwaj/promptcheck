"""Slow-drift detection over a rolling window."""

from __future__ import annotations

import pytest

from mrd.drift import detect_drift


def series(values: list[float]) -> list[tuple[str, float]]:
    return [(f"run-{i:02d}", v) for i, v in enumerate(values)]


class TestInsufficientHistory:
    def test_says_so_rather_than_guessing(self, settings):
        report = detect_drift(series([92.0, 91.0, 90.0]), settings)
        assert not report.triggered
        assert "at least 7" in report.reasons[0]
        assert report.runs_considered == 3

    def test_empty_history(self, settings):
        report = detect_drift([], settings)
        assert not report.triggered
        assert report.current_average == 0.0


class TestStable:
    def test_flat_history_does_not_alert(self, settings):
        report = detect_drift(series([92.0] * 14), settings)
        assert not report.triggered
        assert report.slope_per_run == pytest.approx(0.0)
        assert "stable" in report.reasons[0]

    def test_noisy_but_level_history_does_not_alert(self, settings):
        report = detect_drift(
            series([92.0, 89.0, 93.0, 90.0, 92.0, 91.0, 90.0] * 2), settings
        )
        assert not report.triggered

    def test_improving_history_does_not_alert(self, settings):
        report = detect_drift(series([80.0 + i for i in range(14)]), settings)
        assert not report.triggered
        assert report.slope_per_run > 0


class TestTriggers:
    def test_the_case_the_pairwise_diff_cannot_see(self, settings):
        """Every step is under the 3pp per-run threshold; the window is not."""
        values = [92.0 - 0.8 * i for i in range(14)]
        steps = [abs(values[i] - values[i - 1]) for i in range(1, len(values))]
        assert max(steps) < settings.thresholds.warn_pass_rate_drop

        report = detect_drift(series(values), settings)
        assert report.triggered
        assert report.window_delta <= -settings.thresholds.drift_window_drop

    def test_absolute_floor(self, settings):
        report = detect_drift(series([84.0] * 14), settings)
        assert report.triggered
        assert "below the 85.0% floor" in " ".join(report.reasons)

    def test_slope_catches_a_decline_the_average_hides(self, settings):
        """Recent window averages above the floor but is falling steeply."""
        settings.thresholds.drift_floor_pass_rate = 50.0
        values = [90.0] * 7 + [96.0, 95.0, 93.0, 91.0, 89.0, 87.0, 85.0]
        report = detect_drift(series(values), settings)
        assert report.triggered
        assert report.current_average > report.floor
        assert any("Downward trend" in r for r in report.reasons)

    def test_window_comparison_needs_two_full_windows(self, settings):
        report = detect_drift(series([92.0 - 0.8 * i for i in range(7)]), settings)
        assert report.previous_average is None
        assert report.window_delta == 0.0

    def test_configurable_window(self, settings):
        settings.thresholds.drift_window = 3
        report = detect_drift(series([92.0, 91.0, 90.0, 89.0]), settings)
        assert report.window == 3
        assert report.runs_considered == 4

    def test_series_is_carried_through_for_the_chart(self, settings):
        values = [90.0] * 14
        report = detect_drift(series(values), settings)
        assert len(report.series) == 14
        assert report.series[0][0] == "run-00"
