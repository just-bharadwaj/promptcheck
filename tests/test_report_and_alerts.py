"""Reporting and alerting: the surfaces a human actually reads."""

from __future__ import annotations

from mrd import alerts, report as report_mod, summary as summary_mod
from mrd.compare import compare_runs
from mrd.drift import detect_drift
from mrd.models import Status
from tests.conftest import make_run


def build(dataset, settings, **kwargs):
    baseline = make_run(dataset, run_id="base")
    candidate = make_run(dataset, run_id="cand", **kwargs)
    return baseline, candidate, compare_runs(baseline, candidate, dataset, settings)


class TestHtmlReport:
    def test_renders_a_complete_document(self, dataset, settings):
        _, candidate, comparison = build(dataset, settings, failing={"case-01"})
        html = report_mod.render_report(run=candidate, comparison=comparison, dataset=dataset)
        assert html.startswith("<!doctype html>")
        assert html.rstrip().endswith("</html>")
        assert "http://" not in html and "https://" not in html, "must be self-contained"

    def test_names_the_regressed_cases(self, dataset, settings):
        _, candidate, comparison = build(dataset, settings, failing={"case-03", "case-08"})
        html = report_mod.render_report(run=candidate, comparison=comparison, dataset=dataset)
        assert "case-03" in html and "case-08" in html
        assert "Baseline" in html and "This run" in html

    def test_shows_the_verdict(self, dataset, settings):
        _, candidate, comparison = build(
            dataset, settings, failing={f"case-{i:02d}" for i in range(1, 9)}
        )
        assert comparison.status is Status.FAIL
        html = report_mod.render_report(run=candidate, comparison=comparison, dataset=dataset)
        assert 'class="pill fail"' in html

    def test_works_with_no_baseline(self, dataset, settings):
        run = make_run(dataset, run_id="first")
        html = report_mod.render_report(run=run, dataset=dataset)
        assert "first run on this dataset" in html

    def test_flags_simulated_runs(self, dataset, settings):
        run = make_run(dataset, run_id="sim", provider="simulated")
        assert "Simulated run" in report_mod.render_report(run=run, dataset=dataset)

    def test_no_banner_for_a_real_provider(self, dataset, settings):
        run = make_run(dataset, run_id="real", provider="openai")
        assert "Simulated run" not in report_mod.render_report(run=run, dataset=dataset)

    def test_escapes_case_content(self, dataset, settings):
        """Golden-dataset text is untrusted input to the renderer."""
        dataset.cases[0].input = "<script>alert('xss')</script> & \"quoted\""
        _, candidate, comparison = build(dataset, settings, failing={"case-01"})
        html = report_mod.render_report(run=candidate, comparison=comparison, dataset=dataset)
        assert "<script>alert" not in html
        assert "&lt;script&gt;" in html

    def test_trend_chart_appears_with_enough_history(self, dataset, settings):
        _, candidate, comparison = build(dataset, settings, failing={"case-01"})
        drift = detect_drift([(f"r{i}", 90.0 - i) for i in range(14)], settings)
        html = report_mod.render_report(
            run=candidate, comparison=comparison, drift=drift, dataset=dataset
        )
        assert "<svg" in html and "polyline" in html
        assert "SLOW DRIFT" in html

    def test_written_to_disk(self, dataset, settings, tmp_path):
        run = make_run(dataset, run_id="x")
        path = report_mod.write_report(
            tmp_path / "nested" / "report.html", report_mod.render_report(run=run, dataset=dataset)
        )
        assert path.exists() and path.read_text().startswith("<!doctype html>")


class TestSlackPayload:
    def test_headline_carries_the_numbers(self, dataset, settings):
        _, candidate, comparison = build(dataset, settings, failing={"case-01", "case-02"})
        payload = alerts.build_payload(run=candidate, comparison=comparison)
        assert "2 regression(s)" in payload["text"]
        assert "100.0%" in payload["text"] and "90.0%" in payload["text"]

    def test_names_regressed_cases(self, dataset, settings):
        _, candidate, comparison = build(dataset, settings, failing={"case-04"})
        payload = alerts.build_payload(run=candidate, comparison=comparison)
        assert "`case-04`" in str(payload["blocks"])

    def test_truncates_a_long_regression_list(self, dataset, settings):
        _, candidate, comparison = build(
            dataset, settings, failing={f"case-{i:02d}" for i in range(1, 12)}
        )
        assert "and 3 more" in str(alerts.build_payload(run=candidate, comparison=comparison))

    def test_includes_a_report_link_when_available(self, dataset, settings):
        _, candidate, comparison = build(dataset, settings, failing={"case-01"})
        payload = alerts.build_payload(
            run=candidate, comparison=comparison, report_url="https://ci.example/report.html"
        )
        assert "https://ci.example/report.html" in str(payload["blocks"])

    def test_marks_simulated_runs(self, dataset, settings):
        run = make_run(dataset, run_id="sim", provider="simulated")
        assert "simulated provider" in str(alerts.build_payload(run=run, comparison=None))

    def test_drift_appears_even_when_the_diff_is_clean(self, dataset, settings):
        baseline, candidate, comparison = build(dataset, settings)
        drift = detect_drift([(f"r{i}", 92.0 - 0.8 * i) for i in range(14)], settings)
        payload = alerts.build_payload(run=candidate, comparison=comparison, drift=drift)
        assert "Slow drift detected" in str(payload["blocks"])

    def test_first_run_has_no_baseline_language(self, dataset, settings):
        run = make_run(dataset, run_id="first")
        assert "First run" in alerts.build_payload(run=run, comparison=None)["text"]


class TestShouldAlert:
    def test_silent_when_green(self):
        assert not alerts.should_alert(Status.PASS, None)

    def test_alerts_on_warn_and_fail(self):
        assert alerts.should_alert(Status.WARN, None)
        assert alerts.should_alert(Status.FAIL, None)

    def test_alerts_on_drift_even_when_green(self, settings):
        drift = detect_drift([(f"r{i}", 92.0 - 0.8 * i) for i in range(14)], settings)
        assert alerts.should_alert(Status.PASS, drift)

    def test_can_be_forced(self):
        assert alerts.should_alert(Status.PASS, None, alert_on_pass=True)


class TestSendSlack:
    def test_missing_webhook_is_reported_not_raised(self):
        result = alerts.send_slack({"text": "hi"}, None)
        assert not result.sent and "not set" in result.reason

    def test_unreachable_host_never_raises(self):
        result = alerts.send_slack(
            {"text": "hi"}, "http://127.0.0.1:9/none", timeout=0.3
        )
        assert not result.sent, "a failed alert must not fail the build"


class TestMarkdownSummary:
    def test_leads_with_the_verdict(self, dataset, settings):
        _, candidate, comparison = build(
            dataset, settings, failing={f"case-{i:02d}" for i in range(1, 9)}
        )
        md = summary_mod.markdown_summary(candidate, comparison)
        assert md.startswith("### 🚨 Model eval: **FAIL**")
        assert "| Metric |" in md
        assert "case-01" in md

    def test_no_baseline_variant(self, dataset):
        md = summary_mod.markdown_summary(make_run(dataset, run_id="first"))
        assert "No baseline to diff against" in md

    def test_console_summary_is_plain_text(self, dataset, settings):
        _, candidate, comparison = build(dataset, settings, failing={"case-01"})
        text = summary_mod.console_summary(candidate, comparison)
        assert "pass rate" in text and "regressions:" in text
        assert "<" not in text
