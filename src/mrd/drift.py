"""Slow-drift detection.

Per-run diffing is blind to gradual decay. Ten runs that each lose half a point
never trip a 3-point threshold, and five points of quality quietly disappear.
That is the failure mode teams actually hit, because prompts are edited a
little at a time and models are updated underneath them.

So drift is evaluated over a window rather than a pair, on three signals:

  floor        the current 7-run average has fallen below an absolute bar
  window shift the current window is materially worse than the one before it
  slope        the least-squares trend within the window is downward

Slope matters on its own: a window that starts high and ends low can average
out to something unremarkable while every recent run is worse than the last.
"""

from __future__ import annotations

from .config import Settings
from .models import DriftReport
from .stats import linear_slope


def detect_drift(
    history: list[tuple[str, float]], settings: Settings
) -> DriftReport:
    """`history` is (run_id, pass_rate) ordered oldest to newest."""
    t = settings.thresholds
    window = max(2, t.drift_window)
    series = list(history)

    if len(series) < window:
        return DriftReport(
            window=window,
            runs_considered=len(series),
            current_average=_mean([v for _, v in series]) if series else 0.0,
            floor=t.drift_floor_pass_rate,
            triggered=False,
            reasons=[
                f"Only {len(series)} run(s) recorded; drift needs at least "
                f"{window} to say anything meaningful."
            ],
            series=series,
        )

    current_values = [v for _, v in series[-window:]]
    previous_values = [v for _, v in series[-2 * window : -window]]

    current_avg = _mean(current_values)
    previous_avg = _mean(previous_values) if previous_values else None
    window_delta = (current_avg - previous_avg) if previous_avg is not None else 0.0
    slope = linear_slope(current_values)

    reasons: list[str] = []
    triggered = False

    if current_avg < t.drift_floor_pass_rate:
        triggered = True
        reasons.append(
            f"{window}-run average pass rate is {current_avg:.1f}%, below the "
            f"{t.drift_floor_pass_rate:.1f}% floor."
        )

    if previous_avg is not None and window_delta <= -t.drift_window_drop:
        triggered = True
        reasons.append(
            f"{window}-run average fell {abs(window_delta):.1f} points versus the "
            f"previous {window} runs ({previous_avg:.1f}% -> {current_avg:.1f}%)."
        )

    projected = slope * window
    if projected <= -t.drift_window_drop:
        triggered = True
        reasons.append(
            f"Downward trend within the window: {slope:.2f} points per run "
            f"({projected:.1f} points across {window} runs). No single run "
            "crossed the per-run threshold."
        )

    if not triggered:
        reasons.append(
            f"{window}-run average is {current_avg:.1f}% with a trend of "
            f"{slope:+.2f} points per run; stable."
        )

    return DriftReport(
        window=window,
        runs_considered=len(series),
        current_average=round(current_avg, 2),
        previous_average=round(previous_avg, 2) if previous_avg is not None else None,
        window_delta=round(window_delta, 2),
        slope_per_run=round(slope, 3),
        floor=t.drift_floor_pass_rate,
        triggered=triggered,
        reasons=reasons,
        series=series,
    )


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0
