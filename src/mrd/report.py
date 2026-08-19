"""Self-contained HTML diff report.

One file, no external assets, no build step — it opens from a laptop, from an
S3 bucket, or as a GitHub Actions artifact, which is the only way a report
actually gets read. The chart is inline SVG for the same reason.

The report is ordered by what a reviewer needs, not by what is easy to render:
verdict first, then the numbers behind it, then the specific cases that
changed with old output beside new. Anyone who has debugged a regression from
a bar chart knows why the side-by-side is the point.
"""

from __future__ import annotations

import html
from datetime import datetime
from pathlib import Path

from .models import (
    CaseDiff,
    ComparisonReport,
    DriftReport,
    EvalRun,
    GoldenDataset,
    Status,
)

_STATUS_TEXT = {
    Status.PASS: ("PASS", "No regression above threshold"),
    Status.WARN: ("WARN", "Review before merging"),
    Status.FAIL: ("FAIL", "Blocking — critical regression"),
}


def render_report(
    *,
    run: EvalRun,
    comparison: ComparisonReport | None = None,
    drift: DriftReport | None = None,
    dataset: GoldenDataset | None = None,
) -> str:
    status = comparison.status if comparison else Status.PASS
    label, blurb = _STATUS_TEXT[status]
    title = f"Eval {run.metadata.run_id} — {label}"

    parts = [
        _head(title),
        _banner(run),
        _header(run, status, label, blurb),
        _metadata(run, dataset),
        _scorecard(run, comparison),
        _reasons(comparison),
        _drift_panel(drift),
        _trend_chart(drift, run),
        _diff_table(
            comparison.regressions if comparison else [],
            "Regressions",
            "Passed in the baseline, failed here. These are the cases to look at first.",
            "regression",
        ),
        _diff_table(
            comparison.improvements if comparison else [],
            "Improvements",
            "Failed in the baseline, passed here.",
            "improvement",
        ),
        _diff_table(
            comparison.churn if comparison else [],
            "Churn",
            "Failed in both runs but changed how. Not blocking; a growing pile "
            "of churn means the prompt is becoming unstable.",
            "churn",
        ),
        _category_table(run, comparison),
        _failures_table(run),
        _footer(run),
    ]
    return "\n".join(parts)


def write_report(path: Path | str, content: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


# -- sections --------------------------------------------------------------


def _head(title: str) -> str:
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
:root {{
  --bg:#fbfbfa; --panel:#fff; --ink:#1a1a18; --muted:#6b6b66; --line:#e4e4e0;
  --pass:#1a7f4b; --warn:#a86612; --fail:#b3261e; --accent:#2f5fd0;
  --pass-bg:#eaf6ef; --warn-bg:#fdf3e3; --fail-bg:#fdecea;
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --bg:#16161a; --panel:#1e1e23; --ink:#eceCe8; --muted:#9a9a95; --line:#32323a;
    --pass:#4ac68a; --warn:#e0a355; --fail:#f2796f; --accent:#7ba2ff;
    --pass-bg:#17301f; --warn-bg:#33260f; --fail-bg:#34191a;
  }}
}}
*{{box-sizing:border-box}}
body{{margin:0;padding:32px 20px 64px;background:var(--bg);color:var(--ink);
  font:15px/1.55 ui-sans-serif,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}}
.wrap{{max-width:1100px;margin:0 auto}}
h1{{font-size:26px;margin:0 0 4px;letter-spacing:-.02em}}
h2{{font-size:17px;margin:34px 0 10px;letter-spacing:-.01em}}
h2 .hint{{font-weight:400;font-size:13px;color:var(--muted);margin-left:8px}}
.sub{{color:var(--muted);font-size:14px;margin:0}}
.panel{{background:var(--panel);border:1px solid var(--line);border-radius:10px;
  padding:16px 18px;margin:14px 0}}
.pill{{display:inline-block;padding:5px 13px;border-radius:999px;font-weight:700;
  font-size:13px;letter-spacing:.06em}}
.pill.pass{{background:var(--pass-bg);color:var(--pass)}}
.pill.warn{{background:var(--warn-bg);color:var(--warn)}}
.pill.fail{{background:var(--fail-bg);color:var(--fail)}}
.banner{{background:var(--warn-bg);color:var(--warn);border:1px solid var(--warn);
  border-radius:8px;padding:11px 14px;margin-bottom:20px;font-size:14px}}
table{{width:100%;border-collapse:collapse;font-size:14px}}
th,td{{text-align:left;padding:9px 11px;border-bottom:1px solid var(--line);
  vertical-align:top}}
th{{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);
  font-weight:600}}
td.num,th.num{{text-align:right;font-variant-numeric:tabular-nums}}
.scroll{{overflow-x:auto}}
.up{{color:var(--pass);font-weight:600}}
.down{{color:var(--fail);font-weight:600}}
.flat{{color:var(--muted)}}
.meta{{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px 22px}}
.meta div{{font-size:13px}}
.meta dt{{color:var(--muted);font-size:11px;text-transform:uppercase;
  letter-spacing:.06em;margin-bottom:2px}}
.meta dd{{margin:0;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;
  word-break:break-word}}
.excerpt{{color:var(--muted);font-size:13px;margin:2px 0 8px;font-style:italic}}
.side{{display:grid;grid-template-columns:1fr 1fr;gap:12px}}
@media (max-width:700px){{.side{{grid-template-columns:1fr}}}}
.side > div{{border:1px solid var(--line);border-radius:8px;padding:10px 12px;
  background:var(--bg)}}
.side h4{{margin:0 0 6px;font-size:11px;text-transform:uppercase;
  letter-spacing:.06em;color:var(--muted)}}
code,.mono{{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13px}}
.tag{{display:inline-block;padding:1px 7px;border-radius:5px;font-size:11px;
  border:1px solid var(--line);color:var(--muted);margin-right:5px}}
ul.reasons{{margin:6px 0 0;padding-left:20px}}
ul.reasons li{{margin:4px 0}}
details summary{{cursor:pointer;color:var(--accent);font-size:14px;
  padding:4px 0;user-select:none}}
.empty{{color:var(--muted);font-size:14px;margin:6px 0 0}}
footer{{margin-top:44px;padding-top:16px;border-top:1px solid var(--line);
  color:var(--muted);font-size:12px}}
</style></head><body><div class="wrap">"""


def _banner(run: EvalRun) -> str:
    if not run.metadata.is_simulated:
        return ""
    return (
        '<div class="banner"><strong>Simulated run.</strong> Scored with the '
        f'offline <code>{html.escape(run.metadata.provider)}</code> provider — a '
        "rule-based stand-in, not a language model. Useful for exercising the "
        "pipeline; not evidence about production quality.</div>"
    )


def _header(run: EvalRun, status: Status, label: str, blurb: str) -> str:
    meta = run.metadata
    when = _fmt_time(meta.started_at)
    return f"""<span class="pill {status.value}">{label}</span>
<h1 style="margin-top:12px">Model regression report</h1>
<p class="sub">{html.escape(blurb)} · prompt
<code>{html.escape(meta.prompt_version)}</code> · {html.escape(meta.model)} · {when}</p>"""


def _metadata(run: EvalRun, dataset: GoldenDataset | None) -> str:
    m = run.metadata
    fields = [
        ("Run ID", m.run_id),
        ("Prompt version", m.prompt_version),
        ("Prompt fingerprint", m.prompt_fingerprint),
        ("Model", m.model),
        ("Judge model", m.judge_model or "disabled"),
        ("Dataset", f"v{m.dataset_version} ({m.dataset_fingerprint})"),
        ("Cases", str(len(dataset.cases) if dataset else run.summary.total)),
        ("Provider", m.provider),
        ("Git", f"{m.git_branch or '?'} @ {m.git_sha or 'unknown'}"),
        ("Started", _fmt_time(m.started_at)),
        ("Duration", _duration(run)),
        ("Cost", f"${run.summary.total_cost_usd:.4f}"),
    ]
    cells = "".join(
        f"<div><dt>{html.escape(k)}</dt><dd>{html.escape(v)}</dd></div>"
        for k, v in fields
    )
    return f'<h2>Run metadata</h2><div class="panel"><dl class="meta">{cells}</dl></div>'


def _scorecard(run: EvalRun, comparison: ComparisonReport | None) -> str:
    s = run.summary
    if comparison is None:
        rows = [
            ("Pass rate", f"{s.pass_rate:.1f}%", None),
            ("Category accuracy (strict)", f"{s.category_accuracy:.1f}%", None),
            ("Mean summary relevance", f"{s.mean_summary_relevance:.2f} / 5", None),
            ("p95 latency", f"{s.p95_latency_ms:.0f} ms", None),
            ("Total tokens", f"{s.total_tokens:,}", None),
            ("Errors", str(s.errors), None),
        ]
        body = "".join(
            f"<tr><td>{html.escape(n)}</td><td class='num'>{html.escape(v)}</td></tr>"
            for n, v, _ in rows
        )
        return (
            "<h2>Scorecard<span class='hint'>no baseline — first run on this "
            "dataset</span></h2>"
            f"<div class='panel scroll'><table><thead><tr><th>Metric</th>"
            f"<th class='num'>This run</th></tr></thead><tbody>{body}</tbody></table></div>"
        )

    c = comparison
    rows = [
        ("Pass rate", f"{s.pass_rate:.1f}%", c.pass_rate_delta, "pp", True),
        ("Category accuracy (strict)", f"{s.category_accuracy:.1f}%",
         c.category_accuracy_delta, "pp", True),
        ("Mean summary relevance", f"{s.mean_summary_relevance:.2f} / 5",
         c.mean_relevance_delta, "", True),
        ("p95 latency", f"{s.p95_latency_ms:.0f} ms", c.p95_latency_delta_ms, "ms", False),
        ("Cost per run", f"${s.total_cost_usd:.4f}", c.cost_delta_usd, "USD", False),
        ("Cases regressed", str(len(c.regressions)), None, "", None),
        ("Cases improved", str(len(c.improvements)), None, "", None),
        ("Unusable responses", str(s.errors), None, "", None),
    ]
    body = "".join(
        f"<tr><td>{html.escape(name)}</td><td class='num'>{html.escape(value)}</td>"
        f"<td class='num'>{_delta(delta, unit, higher_is_better)}</td></tr>"
        for name, value, delta, unit, higher_is_better in rows
    )
    return (
        f"<h2>Scorecard<span class='hint'>vs baseline "
        f"<code>{html.escape(c.baseline_run_id)}</code>, {c.shared_cases} shared "
        "cases</span></h2>"
        f"<div class='panel scroll'><table><thead><tr><th>Metric</th>"
        f"<th class='num'>This run</th><th class='num'>vs baseline</th></tr></thead>"
        f"<tbody>{body}</tbody></table></div>"
    )


def _reasons(comparison: ComparisonReport | None) -> str:
    if comparison is None:
        return ""
    items = "".join(f"<li>{html.escape(r)}</li>" for r in comparison.reasons)
    sig = ""
    if comparison.significance:
        sig = (
            f"<p class='sub' style='margin-top:12px'><strong>Significance:</strong> "
            f"{html.escape(comparison.significance.interpretation)} "
            "<span class='tag'>exact McNemar</span></p>"
        )
    return f"<h2>Verdict</h2><div class='panel'><ul class='reasons'>{items}</ul>{sig}</div>"


def _drift_panel(drift: DriftReport | None) -> str:
    if drift is None:
        return ""
    pill = "warn" if drift.triggered else "pass"
    label = "SLOW DRIFT" if drift.triggered else "STABLE"
    items = "".join(f"<li>{html.escape(r)}</li>" for r in drift.reasons)
    prev = (
        f"{drift.previous_average:.1f}%" if drift.previous_average is not None else "—"
    )
    return f"""<h2>Drift<span class="hint">{drift.window}-run moving average</span></h2>
<div class="panel"><span class="pill {pill}">{label}</span>
<p class="sub" style="margin-top:10px">
current {drift.current_average:.1f}% · previous window {prev} ·
trend {drift.slope_per_run:+.2f} pp/run · floor {drift.floor:.1f}% ·
{drift.runs_considered} run(s) on record</p>
<ul class="reasons">{items}</ul></div>"""


def _trend_chart(drift: DriftReport | None, run: EvalRun) -> str:
    series = list(drift.series) if drift and drift.series else []
    if len(series) < 2:
        return (
            "<h2>Trend</h2><div class='panel'><p class='empty'>Needs at least two "
            "runs on this dataset to plot a trend.</p></div>"
        )

    values = [v for _, v in series]
    floor = drift.floor if drift else 0.0
    low = max(0.0, min(min(values), floor) - 5)
    high = min(100.0, max(max(values), floor) + 5)
    span = high - low or 1.0
    w, h, pad = 900.0, 240.0, 34.0
    inner_w, inner_h = w - pad * 2, h - pad * 2

    def x(i: int) -> float:
        return pad + (inner_w * i / (len(values) - 1))

    def y(v: float) -> float:
        return pad + inner_h * (1 - (v - low) / span)

    points = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(values))
    dots = "".join(
        f'<circle cx="{x(i):.1f}" cy="{y(v):.1f}" r="{4 if i == len(values) - 1 else 3}" '
        f'fill="{"var(--accent)" if i < len(values) - 1 else "var(--ink)"}">'
        f"<title>{html.escape(series[i][0])}: {v:.1f}%</title></circle>"
        for i, v in enumerate(values)
    )
    gridlines = "".join(
        f'<line x1="{pad}" y1="{y(val):.1f}" x2="{w - pad}" y2="{y(val):.1f}" '
        f'stroke="var(--line)" stroke-width="1"/>'
        f'<text x="6" y="{y(val) + 4:.1f}" font-size="11" fill="var(--muted)">{val:.0f}%</text>'
        for val in _ticks(low, high)
    )
    floor_line = (
        f'<line x1="{pad}" y1="{y(floor):.1f}" x2="{w - pad}" y2="{y(floor):.1f}" '
        f'stroke="var(--warn)" stroke-width="1.5" stroke-dasharray="6 4"/>'
        f'<text x="{w - pad - 4}" y="{y(floor) - 6:.1f}" text-anchor="end" '
        f'font-size="11" fill="var(--warn)">drift floor {floor:.0f}%</text>'
        if drift and low <= floor <= high
        else ""
    )
    return f"""<h2>Trend<span class="hint">pass rate over the last {len(values)} runs
on this dataset</span></h2>
<div class="panel scroll"><svg viewBox="0 0 {w:.0f} {h:.0f}" width="100%"
  role="img" aria-label="Pass rate over the last {len(values)} runs"
  style="min-width:520px;display:block">
{gridlines}{floor_line}
<polyline points="{points}" fill="none" stroke="var(--accent)" stroke-width="2"
  stroke-linejoin="round"/>{dots}
<text x="{pad}" y="{h - 8:.0f}" font-size="11" fill="var(--muted)">oldest</text>
<text x="{w - pad:.0f}" y="{h - 8:.0f}" font-size="11" fill="var(--muted)"
  text-anchor="end">{html.escape(run.metadata.run_id)}</text>
</svg></div>"""


def _diff_table(diffs: list[CaseDiff], title: str, hint: str, kind: str) -> str:
    if not diffs:
        return (
            f"<h2>{html.escape(title)}</h2><div class='panel'>"
            f"<p class='empty'>None.</p></div>"
        )
    blocks = "".join(_diff_block(d) for d in diffs)
    open_attr = " open" if kind == "regression" else ""
    return f"""<h2>{html.escape(title)} ({len(diffs)})<span class="hint">{html.escape(hint)}</span></h2>
<details{open_attr}><summary>{"Hide" if open_attr else "Show"} {len(diffs)} case(s)</summary>
{blocks}</details>"""


def _diff_block(d: CaseDiff) -> str:
    return f"""<div class="panel">
<div><code>{html.escape(d.case_id)}</code>
<span class="tag">{html.escape(d.difficulty.value)}</span>
<span class="tag">expected: {html.escape(d.expected_category.value)}</span></div>
<p class="excerpt">{html.escape(d.input_excerpt)}</p>
<div class="side">
  <div><h4>Baseline</h4>{_snapshot_html(d)}</div>
  <div><h4>This run</h4>{_snapshot_html(d, candidate=True)}</div>
</div>
<p class="sub" style="margin-top:10px"><strong>Ideal summary:</strong>
{html.escape(d.ideal_summary)}</p></div>"""


def _snapshot_html(d: CaseDiff, candidate: bool = False) -> str:
    s = d.candidate if candidate else d.baseline
    if s.error:
        return f"<p class='down mono'>error: {html.escape(s.error)}</p>"
    correct = s.category == d.expected_category
    cat = html.escape(s.category.value if s.category else "—")
    cat_html = f"<span class='{'up' if correct else 'down'}'>{cat}</span>"
    relevance = (
        f"{s.summary_relevance}/5" if s.summary_relevance is not None else "not judged"
    )
    verdict = "pass" if s.passed else "fail"
    verdict_html = f"<span class='{'up' if s.passed else 'down'}'>{verdict}</span>"
    return (
        f"<p class='mono' style='margin:0 0 6px'>{cat_html} · {verdict_html} · "
        f"relevance {html.escape(relevance)}</p>"
        f"<p style='margin:0'>{html.escape(s.summary) or '<em>empty</em>'}</p>"
    )


def _category_table(run: EvalRun, comparison: ComparisonReport | None) -> str:
    deltas = comparison.per_category_delta if comparison else {}
    rows = []
    for name, stats in sorted(run.summary.per_category.items()):
        delta = deltas.get(name)
        rows.append(
            f"<tr><td>{html.escape(name)}</td>"
            f"<td class='num'>{stats.passed}/{stats.total}</td>"
            f"<td class='num'>{100 * stats.pass_rate:.1f}%</td>"
            f"<td class='num'>{_delta(delta, 'pp', True)}</td></tr>"
        )
    for name, stats in sorted(run.summary.per_difficulty.items()):
        rows.append(
            f"<tr><td class='mono' style='color:var(--muted)'>difficulty: "
            f"{html.escape(name)}</td>"
            f"<td class='num'>{stats.passed}/{stats.total}</td>"
            f"<td class='num'>{100 * stats.pass_rate:.1f}%</td>"
            f"<td class='num flat'>—</td></tr>"
        )
    return (
        "<h2>Breakdown<span class='hint'>a drop concentrated in one slice is a "
        "different bug from one spread evenly</span></h2>"
        "<div class='panel scroll'><table><thead><tr><th>Slice</th>"
        "<th class='num'>Passed</th><th class='num'>Rate</th>"
        "<th class='num'>vs baseline</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></div>"
    )


def _failures_table(run: EvalRun) -> str:
    failures = [r for r in run.results if not r.passed]
    if not failures:
        return ""
    rows = "".join(
        f"<tr><td><code>{html.escape(r.case_id)}</code></td>"
        f"<td>{html.escape(r.difficulty.value)}</td>"
        f"<td>{html.escape(r.expected_category.value)}</td>"
        f"<td class='down'>"
        f"{html.escape(r.predicted_category.value if r.predicted_category else '—')}</td>"
        f"<td class='num'>"
        f"{r.scores.summary_relevance if r.scores.summary_relevance is not None else '—'}</td>"
        f"<td>{html.escape(r.error or r.summary)}</td></tr>"
        for r in failures
    )
    return (
        f"<h2>All failing cases ({len(failures)})<span class='hint'>including those "
        "that also failed in the baseline</span></h2>"
        "<details><summary>Show</summary><div class='panel scroll'><table><thead><tr>"
        "<th>Case</th><th>Difficulty</th><th>Expected</th><th>Predicted</th>"
        "<th class='num'>Rel.</th><th>Output</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></div></details>"
    )


def _footer(run: EvalRun) -> str:
    return f"""<footer>Generated by the model regression detector ·
run <code>{html.escape(run.metadata.run_id)}</code> ·
dataset v{html.escape(run.metadata.dataset_version)}
({html.escape(run.metadata.dataset_fingerprint)}) ·
prompt fingerprint <code>{html.escape(run.metadata.prompt_fingerprint)}</code>
</footer></div></body></html>"""


# -- helpers ---------------------------------------------------------------


def _delta(value: float | None, unit: str, higher_is_better: bool | None) -> str:
    if value is None:
        return "<span class='flat'>—</span>"
    if abs(value) < 1e-9:
        return "<span class='flat'>no change</span>"
    text = f"{value:+.4f}" if unit == "USD" else f"{value:+.1f}"
    if unit and unit != "USD":
        text += f" {unit}"
    if higher_is_better is None:
        return f"<span class='flat'>{text}</span>"
    good = value > 0 if higher_is_better else value < 0
    return f"<span class='{'up' if good else 'down'}'>{text}</span>"


def _ticks(low: float, high: float, count: int = 4) -> list[float]:
    step = (high - low) / count
    return [low + step * i for i in range(count + 1)]


def _fmt_time(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M:%S %Z").strip()


def _duration(run: EvalRun) -> str:
    if not run.metadata.finished_at:
        return "—"
    seconds = (run.metadata.finished_at - run.metadata.started_at).total_seconds()
    return f"{seconds:.1f}s"
