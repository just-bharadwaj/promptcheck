"""Run-over-run diffing — the core of the system.

An absolute score answers "how good is it". Only a diff answers the question a
team actually has at merge time: "is this change safe to ship?"

Three deliberate choices:

  * Deltas are computed over the *shared* cases only. If the dataset grew
    between runs, comparing 64-case and 71-case pass rates silently mixes "the
    prompt got worse" with "we added harder cases".
  * Regressions are per-case and named. "Pass rate fell 4 points" starts a
    debate; "bil-006, tec-015 and acc-011 flipped, here is the old output next
    to the new one" starts a fix.
  * Cases that fail in both runs but changed *how* they fail are tracked
    separately as churn. They do not move the score and do not block a merge,
    but a pile of churn is an early sign the prompt is becoming unstable.
"""

from __future__ import annotations

from .config import Settings
from .models import (
    CaseDiff,
    CaseResult,
    CaseSnapshot,
    ComparisonReport,
    EvalRun,
    GoldenDataset,
    Significance,
    Status,
)
from .stats import interpret, mcnemar_exact_p

_ORDER = {Status.PASS: 0, Status.WARN: 1, Status.FAIL: 2}


def compare_runs(
    baseline: EvalRun,
    candidate: EvalRun,
    dataset: GoldenDataset,
    settings: Settings,
) -> ComparisonReport:
    thresholds = settings.thresholds
    base_by_id = baseline.result_by_id()
    cand_by_id = candidate.result_by_id()
    case_by_id = {c.id: c for c in dataset.cases}
    shared = sorted(set(base_by_id) & set(cand_by_id))

    if not shared:
        return ComparisonReport(
            baseline_run_id=baseline.metadata.run_id,
            candidate_run_id=candidate.metadata.run_id,
            shared_cases=0,
            pass_rate_delta=0.0,
            category_accuracy_delta=0.0,
            mean_relevance_delta=0.0,
            p95_latency_delta_ms=0.0,
            cost_delta_usd=0.0,
            status=Status.WARN,
            reasons=["No cases in common between the two runs; nothing to compare."],
        )

    regressions: list[CaseDiff] = []
    improvements: list[CaseDiff] = []
    churn: list[CaseDiff] = []

    for case_id in shared:
        before, after = base_by_id[case_id], cand_by_id[case_id]
        kind = _classify_change(before, after)
        if kind is None:
            continue
        case = case_by_id.get(case_id)
        diff = CaseDiff(
            case_id=case_id,
            input_excerpt=_excerpt(case.input if case else ""),
            difficulty=after.difficulty,
            expected_category=after.expected_category,
            ideal_summary=case.ideal_summary if case else "",
            baseline=_snapshot(before),
            candidate=_snapshot(after),
            kind=kind,
        )
        {"regression": regressions, "improvement": improvements, "churn": churn}[
            kind
        ].append(diff)

    base_rate = _rate(base_by_id, shared)
    cand_rate = _rate(cand_by_id, shared)
    pass_rate_delta = cand_rate - base_rate

    significance = _significance(len(regressions), len(improvements), thresholds.significance_alpha)
    status, reasons = _decide(
        pass_rate_delta=pass_rate_delta,
        candidate_rate=cand_rate,
        baseline=baseline,
        candidate=candidate,
        significance=significance,
        regressions=len(regressions),
        improvements=len(improvements),
        settings=settings,
    )

    return ComparisonReport(
        baseline_run_id=baseline.metadata.run_id,
        candidate_run_id=candidate.metadata.run_id,
        shared_cases=len(shared),
        pass_rate_delta=round(pass_rate_delta, 2),
        category_accuracy_delta=round(
            _exact_rate(cand_by_id, shared) - _exact_rate(base_by_id, shared), 2
        ),
        mean_relevance_delta=round(
            _mean_relevance(cand_by_id, shared) - _mean_relevance(base_by_id, shared), 2
        ),
        p95_latency_delta_ms=round(
            candidate.summary.p95_latency_ms - baseline.summary.p95_latency_ms, 1
        ),
        cost_delta_usd=round(
            candidate.summary.total_cost_usd - baseline.summary.total_cost_usd, 6
        ),
        per_category_delta=_per_category_delta(base_by_id, cand_by_id, shared),
        regressions=sorted(regressions, key=lambda d: (d.difficulty.value, d.case_id)),
        improvements=sorted(improvements, key=lambda d: d.case_id),
        churn=sorted(churn, key=lambda d: d.case_id),
        significance=significance,
        status=status,
        reasons=reasons,
    )


def _classify_change(before: CaseResult, after: CaseResult) -> str | None:
    if before.passed and not after.passed:
        return "regression"
    if not before.passed and after.passed:
        return "improvement"
    if not before.passed and not after.passed:
        changed_category = before.predicted_category != after.predicted_category
        changed_error = bool(before.error) != bool(after.error)
        if changed_category or changed_error:
            return "churn"
    return None


def _snapshot(result: CaseResult) -> CaseSnapshot:
    return CaseSnapshot(
        category=result.predicted_category,
        summary=result.summary,
        summary_relevance=result.scores.summary_relevance,
        passed=result.passed,
        error=result.error,
    )


def _rate(by_id: dict[str, CaseResult], shared: list[str]) -> float:
    return 100.0 * sum(1 for cid in shared if by_id[cid].passed) / len(shared)


def _exact_rate(by_id: dict[str, CaseResult], shared: list[str]) -> float:
    return (
        100.0
        * sum(1 for cid in shared if by_id[cid].scores.category_exact)
        / len(shared)
    )


def _mean_relevance(by_id: dict[str, CaseResult], shared: list[str]) -> float:
    scores = [
        by_id[cid].scores.summary_relevance
        for cid in shared
        if by_id[cid].scores.summary_relevance is not None
    ]
    return sum(scores) / len(scores) if scores else 0.0


def _per_category_delta(
    base: dict[str, CaseResult], cand: dict[str, CaseResult], shared: list[str]
) -> dict[str, float]:
    buckets: dict[str, list[str]] = {}
    for cid in shared:
        buckets.setdefault(cand[cid].expected_category.value, []).append(cid)
    return {
        category: round(_rate(cand, ids) - _rate(base, ids), 2)
        for category, ids in sorted(buckets.items())
    }


def _significance(regressed: int, improved: int, alpha: float) -> Significance:
    p_value = mcnemar_exact_p(regressed, improved)
    return Significance(
        regressed=regressed,
        improved=improved,
        p_value=round(p_value, 4),
        alpha=alpha,
        significant=p_value <= alpha,
        interpretation=interpret(regressed, improved, p_value, alpha),
    )


def _decide(
    *,
    pass_rate_delta: float,
    candidate_rate: float,
    baseline: EvalRun,
    candidate: EvalRun,
    significance: Significance,
    regressions: int,
    improvements: int,
    settings: Settings,
) -> tuple[Status, list[str]]:
    t = settings.thresholds
    status = Status.PASS
    reasons: list[str] = []

    def escalate(new: Status, reason: str) -> None:
        nonlocal status
        if _ORDER[new] > _ORDER[status]:
            status = new
        reasons.append(reason)

    if pass_rate_delta <= -t.critical_pass_rate_drop:
        escalate(
            Status.FAIL,
            f"Pass rate fell {abs(pass_rate_delta):.1f} points "
            f"(critical threshold is {t.critical_pass_rate_drop:.1f}).",
        )
    elif pass_rate_delta <= -t.warn_pass_rate_drop:
        if t.require_significance_for_warn and not significance.significant:
            reasons.append(
                f"Pass rate fell {abs(pass_rate_delta):.1f} points, but the "
                f"{regressions} regression(s) against {improvements} improvement(s) "
                f"are within noise (p={significance.p_value:.3f}); not alerting."
            )
        else:
            escalate(
                Status.WARN,
                f"Pass rate fell {abs(pass_rate_delta):.1f} points "
                f"(warning threshold is {t.warn_pass_rate_drop:.1f}).",
            )

    if t.min_absolute_pass_rate > 0 and candidate_rate < t.min_absolute_pass_rate:
        escalate(
            Status.FAIL,
            f"Pass rate {candidate_rate:.1f}% is below the absolute floor of "
            f"{t.min_absolute_pass_rate:.1f}%.",
        )

    new_errors = candidate.summary.errors - baseline.summary.errors
    if new_errors > 0:
        escalate(
            Status.WARN,
            f"{new_errors} more case(s) returned an unusable response than in the "
            "baseline; the output contract may be breaking.",
        )

    latency_delta = candidate.summary.p95_latency_ms - baseline.summary.p95_latency_ms
    if latency_delta > t.max_p95_latency_increase_ms:
        escalate(
            Status.WARN,
            f"p95 latency rose {latency_delta:.0f}ms (limit "
            f"{t.max_p95_latency_increase_ms:.0f}ms).",
        )

    base_cost = baseline.summary.total_cost_usd
    if base_cost > 0:
        cost_pct = 100.0 * (candidate.summary.total_cost_usd - base_cost) / base_cost
        if cost_pct > t.max_cost_increase_pct:
            escalate(
                Status.WARN,
                f"Cost per run rose {cost_pct:.0f}% (limit {t.max_cost_increase_pct:.0f}%).",
            )

    if baseline.metadata.dataset_fingerprint != candidate.metadata.dataset_fingerprint:
        escalate(
            Status.WARN,
            "Baseline and candidate ran against different dataset versions; the "
            "delta mixes prompt changes with eval-bar changes.",
        )
    if baseline.metadata.judge_model != candidate.metadata.judge_model:
        escalate(
            Status.WARN,
            f"Judge model changed ({baseline.metadata.judge_model} -> "
            f"{candidate.metadata.judge_model}); relevance scores are not comparable.",
        )

    if status is Status.PASS and not reasons:
        if pass_rate_delta > 0:
            reasons.append(f"Pass rate improved {pass_rate_delta:.1f} points.")
        else:
            reasons.append("No threshold was crossed.")
    return status, reasons


def _excerpt(text: str, limit: int = 180) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"
