"""The statistics behind "is this signal or noise?".

Two runs over the same golden dataset are *paired*: every case appears in
both. That rules out the two-sample tests people reach for by default, and
points at McNemar's test, which looks only at the cases that changed verdict.

Concretely: of the cases that flipped, `b` went pass to fail and `c` went fail
to pass. Under the null hypothesis that the prompt change did nothing, each
flip is a coin toss, so the count follows Binomial(b + c, 0.5). The exact
two-sided p-value is the probability of a split at least this lopsided.

Why it matters here: 2 regressions out of 80 cases is a 2.5 point drop that
looks alarming on a dashboard and is entirely consistent with noise
(p = 0.50). 9 out of 80 is not (p = 0.004). Without this, a team either
chases every flip or learns to ignore the alert channel.
"""

from __future__ import annotations

from math import comb


def mcnemar_exact_p(regressed: int, improved: int) -> float:
    """Exact two-sided McNemar p-value for paired binary outcomes.

    `regressed` = cases that went pass -> fail, `improved` = fail -> pass.
    Cases whose verdict did not change carry no information about the change
    and are correctly ignored.
    """
    if regressed < 0 or improved < 0:
        raise ValueError("counts must be non-negative")

    n = regressed + improved
    if n == 0:
        return 1.0  # nothing changed verdict; no evidence of any effect

    k = min(regressed, improved)
    # Two-sided: sum both tails of Binomial(n, 0.5).
    tail = sum(comb(n, i) for i in range(k + 1)) / (2**n)
    return min(1.0, 2 * tail)


def interpret(regressed: int, improved: int, p_value: float, alpha: float) -> str:
    if regressed + improved == 0:
        return "No case changed verdict."
    if p_value <= alpha:
        direction = "regressions" if regressed > improved else "improvements"
        return (
            f"{regressed} regressed vs {improved} improved (p={p_value:.3f}); "
            f"the {direction} are unlikely to be chance at alpha={alpha}."
        )
    return (
        f"{regressed} regressed vs {improved} improved (p={p_value:.3f}); "
        f"consistent with run-to-run noise at alpha={alpha}."
    )


def linear_slope(values: list[float]) -> float:
    """Least-squares slope of `values` against their index.

    Used for drift: the average answers "where are we", the slope answers
    "which way are we heading". A flat average hiding a steady decline is
    exactly the case the per-run diff cannot see.
    """
    n = len(values)
    if n < 2:
        return 0.0
    mean_x = (n - 1) / 2
    mean_y = sum(values) / n
    numerator = sum((i - mean_x) * (y - mean_y) for i, y in enumerate(values))
    denominator = sum((i - mean_x) ** 2 for i in range(n))
    return numerator / denominator if denominator else 0.0


def percentile(values: list[float], pct: float) -> float:
    """Linear-interpolated percentile. `pct` in [0, 100]."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (pct / 100) * (len(ordered) - 1)
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    weight = rank - low
    return ordered[low] * (1 - weight) + ordered[high] * weight
