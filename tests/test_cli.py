"""The CLI surface CI depends on — exit codes above all."""

from __future__ import annotations

import json

import pytest

from mrd.cli import EXIT_FAIL, EXIT_OK, EXIT_USAGE, EXIT_WARN, main


@pytest.fixture
def cli(tmp_path, monkeypatch):
    """Run the CLI against a scratch store so tests never touch data/."""
    config = tmp_path / "thresholds.yaml"
    config.write_text(
        "thresholds:\n"
        "  warn_pass_rate_drop: 3.0\n"
        "  critical_pass_rate_drop: 8.0\n"
        "paths:\n"
        f"  db_path: {tmp_path / 'runs.db'}\n"
        f"  runs_dir: {tmp_path / 'runs'}\n"
        f"  reports_dir: {tmp_path / 'out'}\n"
    )
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    def run(*args: str) -> int:
        return main(["--config", str(config), *args])

    def latest_run_id() -> str:
        """Read the newest run ID from the store rather than scraping stdout."""
        runs = sorted((tmp_path / "runs").glob("*.json"), key=lambda p: p.stat().st_mtime)
        assert runs, "no run was recorded"
        return runs[-1].stem

    run.tmp_path = tmp_path
    run.latest_run_id = latest_run_id
    return run


class TestValidate:
    def test_checked_in_artifacts_are_valid(self, cli, capsys):
        assert cli("validate") == EXIT_OK
        assert "dataset and prompts are valid" in capsys.readouterr().out

    def test_strict_mode_still_passes_on_the_real_dataset(self, cli):
        assert cli("validate", "--strict") == EXIT_OK


class TestRun:
    def test_first_run_records_a_baseline_and_exits_clean(self, cli, capsys):
        assert cli("run", "--prompt", "prompts/classifier.v1.1.yaml", "--limit", "12") == EXIT_OK
        out = capsys.readouterr().out
        assert "no comparable baseline found" in out
        assert "pass rate" in out

    def test_writes_an_html_report(self, cli):
        cli("run", "--prompt", "prompts/classifier.v1.1.yaml", "--limit", "12")
        reports = list((cli.tmp_path / "out").glob("report-*.html"))
        assert len(reports) == 1
        assert reports[0].read_text().startswith("<!doctype html>")

    def test_regression_exits_two(self, cli):
        assert cli("run", "--prompt", "prompts/classifier.v1.1.yaml") == EXIT_OK
        assert cli("run", "--prompt", "prompts/classifier.v2.yaml") == EXIT_FAIL

    def test_fail_on_none_never_blocks(self, cli):
        cli("run", "--prompt", "prompts/classifier.v1.1.yaml")
        assert cli("run", "--prompt", "prompts/classifier.v2.yaml", "--fail-on", "none") == EXIT_OK

    def test_json_verdict_matches_the_console_verdict(self, cli):
        verdict_path = cli.tmp_path / "verdict.json"
        cli("run", "--prompt", "prompts/classifier.v1.1.yaml")
        code = cli("run", "--prompt", "prompts/classifier.v2.yaml", "--json", str(verdict_path))
        verdict = json.loads(verdict_path.read_text())
        assert code == EXIT_FAIL
        assert verdict["status"] == "fail"
        assert len(verdict["regressions"]) > 5

    def test_markdown_summary_is_written(self, cli):
        md_path = cli.tmp_path / "comment.md"
        cli("run", "--prompt", "prompts/classifier.v1.1.yaml", "--markdown", str(md_path))
        assert "Model eval" in md_path.read_text()

    def test_step_summary_is_appended_in_ci(self, cli, monkeypatch):
        step_summary = cli.tmp_path / "step.md"
        monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(step_summary))
        cli("run", "--prompt", "prompts/classifier.v1.1.yaml", "--limit", "10")
        assert "Model eval" in step_summary.read_text()

    def test_no_baseline_flag_skips_comparison(self, cli, capsys):
        cli("run", "--prompt", "prompts/classifier.v1.1.yaml")
        assert cli("run", "--prompt", "prompts/classifier.v2.yaml", "--no-baseline") == EXIT_OK
        assert "vs baseline" not in capsys.readouterr().out

    def test_labels_must_be_key_value(self, cli):
        with pytest.raises(SystemExit):
            cli("run", "--label", "malformed", "--limit", "2")

    def test_unknown_prompt_is_a_usage_error(self, cli):
        assert cli("run", "--prompt", "prompts/does-not-exist.yaml") == EXIT_USAGE


class TestBaselinePinning:
    def test_pin_survives_a_repeated_bad_candidate(self, cli):
        cli("run", "--prompt", "prompts/classifier.v1.1.yaml")
        assert cli("baseline", "set", cli.latest_run_id()) == EXIT_OK
        assert cli("run", "--prompt", "prompts/classifier.v2.yaml") == EXIT_FAIL
        assert cli("run", "--prompt", "prompts/classifier.v2.yaml") == EXIT_FAIL

    def test_show_without_a_pin(self, cli, capsys):
        assert cli("baseline") == EXIT_OK
        assert "no baseline pinned" in capsys.readouterr().out

    def test_set_requires_a_run_id(self, cli):
        assert cli("baseline", "set") == EXIT_USAGE


class TestOtherCommands:
    def test_runs_listing(self, cli, capsys):
        cli("run", "--prompt", "prompts/classifier.v1.1.yaml", "--limit", "8")
        assert cli("runs") == EXIT_OK
        assert "RUN ID" in capsys.readouterr().out

    def test_runs_listing_when_empty(self, cli, capsys):
        assert cli("runs") == EXIT_OK
        assert "no runs recorded yet" in capsys.readouterr().out

    def test_compare_two_stored_runs(self, cli, capsys):
        cli("run", "--prompt", "prompts/classifier.v1.1.yaml")
        cli("run", "--prompt", "prompts/classifier.v2.yaml")
        capsys.readouterr()
        cli("runs")
        ids = [line.split()[0] for line in capsys.readouterr().out.splitlines()[1:]]
        assert cli("compare", ids[1], ids[0], "--fail-on", "critical") == EXIT_FAIL

    def test_report_regeneration(self, cli):
        cli("run", "--prompt", "prompts/classifier.v1.1.yaml", "--limit", "8")
        out = cli.tmp_path / "regenerated.html"
        assert cli("report", cli.latest_run_id(), "--output", str(out)) == EXIT_OK
        assert out.read_text().startswith("<!doctype html>")

    def test_drift_with_no_history(self, cli, capsys):
        assert cli("drift") == EXIT_OK
        assert "drift needs at least" in capsys.readouterr().out

    def test_case_history(self, cli, capsys):
        cli("run", "--prompt", "prompts/classifier.v1.1.yaml")
        capsys.readouterr()  # discard run output

        assert cli("history", "bil-001") == EXIT_OK
        assert "bil-001" in capsys.readouterr().out

    def test_history_for_an_unknown_case(self, cli, capsys):
        assert cli("history", "nope-999") == EXIT_OK
        assert "no history" in capsys.readouterr().out


class TestExitCodes:
    def test_warn_only_blocks_when_asked(self, cli, monkeypatch):
        """--fail-on warn is the stricter gate teams graduate to."""
        config = cli.tmp_path / "strict.yaml"
        config.write_text(
            "thresholds:\n"
            "  warn_pass_rate_drop: 1.0\n"
            "  critical_pass_rate_drop: 90.0\n"
            "  require_significance_for_warn: false\n"
            "paths:\n"
            f"  db_path: {cli.tmp_path / 'w.db'}\n"
            f"  runs_dir: {cli.tmp_path / 'wruns'}\n"
            f"  reports_dir: {cli.tmp_path / 'wout'}\n"
        )
        main(["--config", str(config), "run", "--prompt", "prompts/classifier.v1.1.yaml"])
        assert main(
            ["--config", str(config), "run", "--prompt", "prompts/classifier.v2.yaml"]
        ) == EXIT_OK
        assert main(
            ["--config", str(config), "run", "--prompt", "prompts/classifier.v2.yaml",
             "--fail-on", "warn"]
        ) == EXIT_WARN
