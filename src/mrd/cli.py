"""Command line entry point.

One binary does everything CI needs: run the eval, diff it against the
baseline, write the report, post to Slack, and exit non-zero when the change
should not merge. Exit codes are the contract with GitHub Actions:

    0  pass (or the verdict was below --fail-on)
    1  warn, when --fail-on warn
    2  fail — critical regression, block the merge
    3  usage or configuration error
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from . import alerts, report as report_mod, summary as summary_mod
from .compare import compare_runs
from .config import load_settings
from .dataset import DatasetError, describe, latest_dataset, load_dataset, validate
from .drift import detect_drift
from .models import EvalRun, GoldenDataset, Status
from .prompts import PromptLoadError, latest_prompt, list_prompts, load_prompt
from .providers import ProviderError, build_provider
from .runner import run_eval
from .storage import RunStore

EXIT_OK, EXIT_WARN, EXIT_FAIL, EXIT_USAGE = 0, 1, 2, 3


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except (DatasetError, PromptLoadError, ProviderError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE


# -- commands --------------------------------------------------------------


def cmd_run(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    if args.concurrency:
        settings.concurrency = args.concurrency

    prompt = load_prompt(args.prompt) if args.prompt else latest_prompt()
    if args.model:
        prompt = prompt.model_copy(update={"model": args.model})

    dataset = load_dataset(args.dataset or latest_dataset())
    if args.limit:
        dataset = GoldenDataset(
            version=dataset.version,
            created_at=dataset.created_at,
            description=dataset.description,
            cases=dataset.cases[: args.limit],
        )
        print(
            f"note: --limit {args.limit} changes the dataset fingerprint, so this "
            "run will not be diffed against full-dataset baselines.",
            file=sys.stderr,
        )

    provider = build_provider(args.provider, settings)
    store = RunStore(settings)

    print(
        f"running {len(dataset.cases)} cases · prompt {prompt.version} "
        f"({prompt.fingerprint()}) · model {prompt.model} · provider {provider.name} "
        f"· concurrency {settings.concurrency}"
    )

    def progress(done: int, total: int, _result) -> None:
        if done == total or done % max(1, total // 10) == 0:
            print(f"  {done}/{total}", end="\r", file=sys.stderr, flush=True)

    run = asyncio.run(
        _execute(
            dataset=dataset,
            prompt=prompt,
            provider=provider,
            settings=settings,
            judge_model=args.judge_model,
            use_judge=not args.no_judge,
            labels=_parse_labels(args.label),
            progress=progress,
        )
    )
    store.save(run)

    comparison = None
    if not args.no_baseline:
        baseline_id = args.baseline or store.find_baseline(run)
        if baseline_id:
            comparison = compare_runs(store.load(baseline_id), run, dataset, settings)
        else:
            print("no comparable baseline found; recording this run as the baseline.")

    history = store.pass_rate_history(
        dataset_fingerprint=run.metadata.dataset_fingerprint,
        provider=run.metadata.provider,
        limit=max(30, settings.thresholds.drift_window * 3),
    )
    drift = detect_drift(history, settings)

    print(summary_mod.console_summary(run, comparison, drift))

    report_path = Path(args.report) if args.report else (
        settings.reports_dir / f"report-{run.metadata.run_id}.html"
    )
    report_mod.write_report(
        report_path,
        report_mod.render_report(
            run=run, comparison=comparison, drift=drift, dataset=dataset
        ),
    )
    print(f"  report: {report_path}")

    report_url = _report_url(settings, report_path)
    markdown = summary_mod.markdown_summary(run, comparison, drift, report_url)
    if args.markdown:
        Path(args.markdown).write_text(markdown)
        print(f"  markdown: {args.markdown}")
    _append_step_summary(markdown)

    status = comparison.status if comparison else Status.PASS
    if args.slack and alerts.should_alert(status, drift, alert_on_pass=args.alert_on_pass):
        payload = alerts.build_payload(
            run=run, comparison=comparison, drift=drift, report_url=report_url
        )
        result = alerts.send_slack(payload, settings.slack_webhook_url)
        print(f"  slack: {result.reason}")

    if args.json:
        Path(args.json).write_text(
            json.dumps(
                {
                    "run_id": run.metadata.run_id,
                    "status": status.value,
                    "pass_rate": run.summary.pass_rate,
                    "regressions": [d.case_id for d in comparison.regressions] if comparison else [],
                    "improvements": [d.case_id for d in comparison.improvements] if comparison else [],
                    "drift_triggered": drift.triggered,
                    "report_path": str(report_path),
                },
                indent=2,
            )
        )

    return _exit_code(status, args.fail_on)


def cmd_compare(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    store = RunStore(settings)
    baseline, candidate = store.load(args.baseline), store.load(args.candidate)
    dataset = load_dataset(args.dataset or latest_dataset())
    comparison = compare_runs(baseline, candidate, dataset, settings)
    print(summary_mod.console_summary(candidate, comparison))
    if args.report:
        report_mod.write_report(
            args.report,
            report_mod.render_report(run=candidate, comparison=comparison, dataset=dataset),
        )
        print(f"  report: {args.report}")
    return _exit_code(comparison.status, args.fail_on)


def cmd_report(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    store = RunStore(settings)
    run = store.load(args.run_id)
    dataset = load_dataset(args.dataset or latest_dataset())
    baseline_id = args.baseline or store.find_baseline(run)
    comparison = (
        compare_runs(store.load(baseline_id), run, dataset, settings) if baseline_id else None
    )
    drift = detect_drift(
        store.pass_rate_history(
            dataset_fingerprint=run.metadata.dataset_fingerprint,
            provider=run.metadata.provider,
        ),
        settings,
    )
    path = Path(args.output or settings.reports_dir / f"report-{run.metadata.run_id}.html")
    report_mod.write_report(
        path,
        report_mod.render_report(run=run, comparison=comparison, drift=drift, dataset=dataset),
    )
    print(f"report written to {path}")
    return EXIT_OK


def cmd_runs(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    rows = RunStore(settings).list_runs(limit=args.limit, prompt_version=args.prompt_version)
    if not rows:
        print("no runs recorded yet")
        return EXIT_OK
    print(f"{'RUN ID':<24} {'PROMPT':<10} {'PROVIDER':<10} {'PASS':>7} {'STRICT':>7} {'REL':>5}  STARTED")
    for meta, summary in rows:
        print(
            f"{meta.run_id:<24} {meta.prompt_version:<10} {meta.provider:<10} "
            f"{summary.pass_rate:6.1f}% {summary.category_accuracy:6.1f}% "
            f"{summary.mean_summary_relevance:5.2f}  {meta.started_at:%Y-%m-%d %H:%M}"
        )
    return EXIT_OK


def cmd_drift(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    store = RunStore(settings)
    dataset = load_dataset(args.dataset or latest_dataset())
    history = store.pass_rate_history(
        dataset_fingerprint=dataset.fingerprint(), provider=args.provider
    )
    drift = detect_drift(history, settings)
    marker = "SLOW DRIFT" if drift.triggered else "stable"
    print(
        f"\n  [{marker}] {drift.window}-run average {drift.current_average:.1f}% "
        f"(trend {drift.slope_per_run:+.2f} pp/run over {drift.runs_considered} runs)\n"
    )
    for reason in drift.reasons:
        print(f"  · {reason}")
    print()
    return EXIT_WARN if (drift.triggered and args.fail_on != "none") else EXIT_OK


def cmd_validate(args: argparse.Namespace) -> int:
    dataset_path = Path(args.dataset or latest_dataset())
    dataset = load_dataset(dataset_path)
    print(describe(dataset))
    warnings = validate(dataset)

    prompt_problems: list[str] = []
    for path in list_prompts():
        try:
            config = load_prompt(path)
            print(f"  prompt ok: {path.name} -> {config.version} ({config.fingerprint()})")
        except PromptLoadError as exc:
            prompt_problems.append(str(exc))

    for problem in prompt_problems:
        print(f"  PROMPT ERROR: {problem}", file=sys.stderr)
    for warning in warnings:
        print(f"  warning: {warning}", file=sys.stderr)

    if prompt_problems:
        return EXIT_FAIL
    if warnings and args.strict:
        return EXIT_WARN
    print("\ndataset and prompts are valid")
    return EXIT_OK


def cmd_serve(args: argparse.Namespace) -> int:
    """Run the local dashboard."""
    try:
        import uvicorn
    except ImportError:
        print(
            "error: the dashboard needs its extra dependencies.\n"
            '       pip install -e ".[dashboard]"',
            file=sys.stderr,
        )
        return EXIT_USAGE

    from .dashboard import create_app

    settings = load_settings(args.config)
    app = create_app(settings, Path(args.dataset) if args.dataset else None)

    if args.host not in ("127.0.0.1", "localhost"):
        print(
            f"warning: binding to {args.host}. This exposes endpoints that edit the "
            "golden dataset and can spend money on model calls — put an auth layer "
            "in front of it before leaving it reachable.",
            file=sys.stderr,
        )

    print(f"dashboard: http://{args.host}:{args.port}")
    print(f"API docs:  http://{args.host}:{args.port}/api/docs")
    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level)
    return EXIT_OK


def cmd_baseline(args: argparse.Namespace) -> int:
    """Pin the known-good run that PR checks are measured against."""
    settings = load_settings(args.config)
    store = RunStore(settings)
    dataset = load_dataset(args.dataset or latest_dataset())
    fingerprint = dataset.fingerprint()

    if args.action == "set":
        if not args.run_id:
            print("error: `baseline set` needs a run ID", file=sys.stderr)
            return EXIT_USAGE
        store.set_baseline(args.run_id, note=args.note)
        run = store.load(args.run_id)
        print(
            f"baseline pinned: {args.run_id} (prompt {run.metadata.prompt_version}, "
            f"pass rate {run.summary.pass_rate:.1f}%)"
        )
        return EXIT_OK

    if args.action == "clear":
        store.clear_baseline(fingerprint, args.provider)
        print(f"baseline cleared for dataset {fingerprint} / provider {args.provider}")
        return EXIT_OK

    run_id = store.get_baseline(fingerprint, args.provider)
    if not run_id:
        print(
            f"no baseline pinned for dataset {fingerprint} / provider "
            f"{args.provider}; comparisons fall back to the most recent run "
            "using a different prompt."
        )
        return EXIT_OK
    run = store.load(run_id)
    print(
        f"baseline {run_id} · prompt {run.metadata.prompt_version} "
        f"({run.metadata.prompt_fingerprint}) · pass rate "
        f"{run.summary.pass_rate:.1f}% · {run.metadata.started_at:%Y-%m-%d %H:%M}"
    )
    return EXIT_OK


def cmd_history(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    rows = RunStore(settings).case_history(args.case_id, limit=args.limit)
    if not rows:
        print(f"no history for case {args.case_id!r}")
        return EXIT_OK
    print(f"history for {args.case_id}:")
    for row in rows:
        verdict = "pass" if row["passed"] else "FAIL"
        print(
            f"  {row['started_at'][:19]}  {row['prompt_version']:<10} {verdict:<5} "
            f"predicted={row['predicted_category'] or '—':<10} "
            f"rel={row['summary_relevance'] if row['summary_relevance'] is not None else '—'}"
        )
    return EXIT_OK


# -- helpers ---------------------------------------------------------------


async def _execute(**kwargs) -> EvalRun:
    provider = kwargs["provider"]
    try:
        return await run_eval(**kwargs)
    finally:
        await provider.aclose()


def _exit_code(status: Status, fail_on: str) -> int:
    if fail_on == "none":
        return EXIT_OK
    if status is Status.FAIL:
        return EXIT_FAIL
    if status is Status.WARN and fail_on == "warn":
        return EXIT_WARN
    return EXIT_OK


def _parse_labels(pairs: list[str] | None) -> dict[str, str]:
    labels: dict[str, str] = {}
    for pair in pairs or []:
        key, _, value = pair.partition("=")
        if not key or not value:
            raise SystemExit(f"--label expects key=value, got {pair!r}")
        labels[key] = value
    return labels


def _report_url(settings, report_path: Path) -> str | None:
    base = settings.report_base_url
    return f"{base.rstrip('/')}/{report_path.name}" if base else None


def _append_step_summary(markdown: str) -> None:
    """Render the summary on the Actions run page when running in CI."""
    target = os.getenv("GITHUB_STEP_SUMMARY")
    if not target:
        return
    try:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(markdown + "\n")
    except OSError:
        pass


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mrd", description="Regression detection for LLM-powered features."
    )
    parser.add_argument("--config", help="path to thresholds.yaml")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="evaluate a prompt against the golden dataset")
    run.add_argument("--prompt", help="prompt YAML (default: newest in prompts/)")
    run.add_argument("--dataset", help="golden dataset JSON (default: newest)")
    run.add_argument("--provider", default="simulated", choices=["openai", "simulated"])
    run.add_argument("--model", help="override the model in the prompt file")
    run.add_argument("--judge-model", default="gpt-4o-mini")
    run.add_argument("--no-judge", action="store_true", help="skip summary scoring")
    run.add_argument("--baseline", help="run ID to diff against (default: auto)")
    run.add_argument("--no-baseline", action="store_true")
    run.add_argument("--report", help="where to write the HTML report")
    run.add_argument("--markdown", help="write a PR-comment-shaped summary here")
    run.add_argument("--json", help="write a machine-readable verdict here")
    run.add_argument("--slack", action="store_true", help="send a Slack alert")
    run.add_argument("--alert-on-pass", action="store_true", help="alert even when green")
    run.add_argument("--fail-on", default="critical", choices=["none", "warn", "critical"])
    run.add_argument("--concurrency", type=int)
    run.add_argument("--limit", type=int, help="run only the first N cases (smoke test)")
    run.add_argument("--label", action="append", help="key=value metadata, repeatable")
    run.set_defaults(handler=cmd_run)

    compare = sub.add_parser("compare", help="diff two stored runs")
    compare.add_argument("baseline")
    compare.add_argument("candidate")
    compare.add_argument("--dataset")
    compare.add_argument("--report")
    compare.add_argument("--fail-on", default="none", choices=["none", "warn", "critical"])
    compare.set_defaults(handler=cmd_compare)

    rep = sub.add_parser("report", help="regenerate the HTML report for a stored run")
    rep.add_argument("run_id")
    rep.add_argument("--baseline")
    rep.add_argument("--dataset")
    rep.add_argument("--output")
    rep.set_defaults(handler=cmd_report)

    runs = sub.add_parser("runs", help="list recorded runs")
    runs.add_argument("--limit", type=int, default=20)
    runs.add_argument("--prompt-version")
    runs.set_defaults(handler=cmd_runs)

    drift = sub.add_parser("drift", help="check the rolling average for slow decay")
    drift.add_argument("--dataset")
    drift.add_argument("--provider", default="simulated")
    drift.add_argument("--fail-on", default="none", choices=["none", "warn"])
    drift.set_defaults(handler=cmd_drift)

    validate_cmd = sub.add_parser("validate", help="lint the golden dataset and prompts")
    validate_cmd.add_argument("--dataset")
    validate_cmd.add_argument("--strict", action="store_true", help="warnings are failures")
    validate_cmd.set_defaults(handler=cmd_validate)

    serve = sub.add_parser("serve", help="run the local dashboard")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--dataset")
    serve.add_argument("--log-level", default="warning",
                       choices=["critical", "error", "warning", "info", "debug"])
    serve.set_defaults(handler=cmd_serve)

    baseline = sub.add_parser(
        "baseline", help="show, pin, or clear the known-good reference run"
    )
    baseline.add_argument("action", nargs="?", default="show", choices=["show", "set", "clear"])
    baseline.add_argument("run_id", nargs="?")
    baseline.add_argument("--dataset")
    baseline.add_argument("--provider", default="simulated")
    baseline.add_argument("--note", help="why this run is the reference")
    baseline.set_defaults(handler=cmd_baseline)

    history = sub.add_parser("history", help="show every verdict for one case")
    history.add_argument("case_id")
    history.add_argument("--limit", type=int, default=20)
    history.set_defaults(handler=cmd_history)

    return parser


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
