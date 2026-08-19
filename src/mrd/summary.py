"""Text renderings of a run: terminal output and the PR comment.

Same facts as the HTML report, sized for a surface where nobody scrolls. The
PR comment leads with the verdict and the regressed case IDs, because that is
what a reviewer needs before deciding whether to open the full report.
"""

from __future__ import annotations

from .models import ComparisonReport, DriftReport, EvalRun, Status

_MARK = {Status.PASS: "PASS", Status.WARN: "WARN", Status.FAIL: "FAIL"}
_EMOJI = {Status.PASS: "✅", Status.WARN: "⚠️", Status.FAIL: "🚨"}


def console_summary(
    run: EvalRun,
    comparison: ComparisonReport | None = None,
    drift: DriftReport | None = None,
) -> str:
    s, meta = run.summary, run.metadata
    status = comparison.status if comparison else Status.PASS
    lines = [
        "",
        f"  [{_MARK[status]}]  run {meta.run_id}",
        f"  prompt {meta.prompt_version} ({meta.prompt_fingerprint}) · model {meta.model}"
        + ("  · SIMULATED PROVIDER" if meta.is_simulated else ""),
        f"  dataset v{meta.dataset_version} ({meta.dataset_fingerprint}) · {s.total} cases",
        "",
        f"  pass rate            {s.pass_rate:6.1f}%   ({s.passed}/{s.total})",
        f"  strict accuracy      {s.category_accuracy:6.1f}%",
        f"  mean relevance       {s.mean_summary_relevance:6.2f} / 5",
        f"  p50 / p95 latency    {s.p50_latency_ms:.0f} / {s.p95_latency_ms:.0f} ms",
        f"  tokens / cost        {s.total_tokens:,} / ${s.total_cost_usd:.4f}",
        f"  unusable responses   {s.errors}",
    ]

    if comparison:
        lines += [
            "",
            f"  vs baseline {comparison.baseline_run_id} ({comparison.shared_cases} shared cases)",
            f"    pass rate      {comparison.pass_rate_delta:+.1f} pp",
            f"    strict accuracy{comparison.category_accuracy_delta:+.1f} pp",
            f"    relevance      {comparison.mean_relevance_delta:+.2f}",
            f"    regressed      {len(comparison.regressions)}",
            f"    improved       {len(comparison.improvements)}",
            f"    churn          {len(comparison.churn)}",
        ]
        if comparison.regressions:
            lines.append("")
            lines.append("  regressions:")
            for diff in comparison.regressions:
                before = diff.baseline.category.value if diff.baseline.category else "—"
                after = diff.candidate.category.value if diff.candidate.category else "—"
                detail = (
                    f"{before} -> {after}"
                    if before != after
                    else f"summary relevance {diff.baseline.summary_relevance} -> "
                    f"{diff.candidate.summary_relevance}"
                )
                lines.append(
                    f"    {diff.case_id:<10} [{diff.difficulty.value:<11}] {detail}"
                )
        if comparison.significance:
            lines += ["", f"  significance: {comparison.significance.interpretation}"]
        lines += [""] + [f"  · {r}" for r in comparison.reasons]

    if drift:
        marker = "SLOW DRIFT" if drift.triggered else "stable"
        lines += [
            "",
            f"  drift ({drift.window}-run avg): {marker} — {drift.current_average:.1f}%, "
            f"trend {drift.slope_per_run:+.2f} pp/run",
        ]
        for reason in drift.reasons:
            lines.append(f"    · {reason}")

    lines.append("")
    return "\n".join(lines)


def markdown_summary(
    run: EvalRun,
    comparison: ComparisonReport | None = None,
    drift: DriftReport | None = None,
    report_url: str | None = None,
) -> str:
    s, meta = run.summary, run.metadata
    status = comparison.status if comparison else Status.PASS
    out = [
        f"### {_EMOJI[status]} Model eval: **{_MARK[status]}**",
        "",
    ]

    if comparison:
        before = s.pass_rate - comparison.pass_rate_delta
        out.append(
            f"Pass rate **{before:.1f}% → {s.pass_rate:.1f}%** "
            f"({comparison.pass_rate_delta:+.1f} pp) across "
            f"{comparison.shared_cases} shared cases · "
            f"{len(comparison.regressions)} regressed, "
            f"{len(comparison.improvements)} improved."
        )
    else:
        out.append(
            f"First run on dataset v{meta.dataset_version} — pass rate "
            f"**{s.pass_rate:.1f}%** across {s.total} cases. No baseline to diff against."
        )

    if meta.is_simulated:
        out += ["", "> Scored with the offline simulated provider — not a production signal."]

    out += [
        "",
        "| Metric | This run | vs baseline |",
        "| --- | ---: | ---: |",
        f"| Pass rate | {s.pass_rate:.1f}% | {_d(comparison, 'pass_rate_delta', 'pp')} |",
        f"| Strict category accuracy | {s.category_accuracy:.1f}% | "
        f"{_d(comparison, 'category_accuracy_delta', 'pp')} |",
        f"| Mean summary relevance | {s.mean_summary_relevance:.2f}/5 | "
        f"{_d(comparison, 'mean_relevance_delta', '')} |",
        f"| p95 latency | {s.p95_latency_ms:.0f} ms | "
        f"{_d(comparison, 'p95_latency_delta_ms', 'ms')} |",
        f"| Cost per run | ${s.total_cost_usd:.4f} | "
        f"{_d(comparison, 'cost_delta_usd', 'USD')} |",
        f"| Unusable responses | {s.errors} | — |",
    ]

    if comparison and comparison.regressions:
        out += ["", "<details open><summary><b>Regressed cases</b></summary>", ""]
        out += ["| Case | Difficulty | Expected | Baseline | This run |", "| --- | --- | --- | --- | --- |"]
        for d in comparison.regressions:
            out.append(
                f"| `{d.case_id}` | {d.difficulty.value} | {d.expected_category.value} | "
                f"{_side(d.baseline.category, d.baseline.summary_relevance)} | "
                f"{_side(d.candidate.category, d.candidate.summary_relevance)} |"
            )
        out += ["", "</details>"]

    if comparison and comparison.reasons:
        out += ["", "**Why:**"] + [f"- {r}" for r in comparison.reasons]

    if comparison and comparison.significance:
        out += ["", f"_{comparison.significance.interpretation}_"]

    if drift and drift.triggered:
        out += ["", "**📉 Slow drift detected**"] + [f"- {r}" for r in drift.reasons]

    if report_url:
        out += ["", f"[Open the full diff report]({report_url})"]

    out += [
        "",
        f"<sub>prompt `{meta.prompt_version}` ({meta.prompt_fingerprint}) · "
        f"model `{meta.model}` · dataset v{meta.dataset_version} "
        f"({meta.dataset_fingerprint}) · run `{meta.run_id}`</sub>",
    ]
    return "\n".join(out)


def _d(comparison: ComparisonReport | None, field: str, unit: str) -> str:
    if comparison is None:
        return "—"
    value = getattr(comparison, field)
    if unit == "USD":
        return f"{value:+.4f}"
    return f"{value:+.1f}{(' ' + unit) if unit else ''}"


def _side(category, relevance) -> str:
    label = category.value if category else "error"
    return f"{label} · rel {relevance}/5" if relevance is not None else label
