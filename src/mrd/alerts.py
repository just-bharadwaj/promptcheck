"""Slack alerting.

Rules the payload follows, learned from channels people mute:

  * The verdict and the two numbers behind it are in the first line, so the
    notification preview on a phone is already useful.
  * Named cases, not just counts — "bil-006, tec-015" is something a person
    can act on from their phone.
  * A link to the full report, because Slack is a notification surface, not an
    analysis surface.
  * PASS is silent by default. A bot that posts "all good" 40 times a day
    trains everyone to ignore the one message that matters.

Payload construction is pure and unit-tested; only `send_slack` touches the
network. The webhook URL is a secret and is never logged, echoed, or written
into a report.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass

from .models import ComparisonReport, DriftReport, EvalRun, Status

_EMOJI = {Status.PASS: ":white_check_mark:", Status.WARN: ":warning:", Status.FAIL: ":rotating_light:"}
_HEADLINE = {
    Status.PASS: "Eval passed",
    Status.WARN: "Eval warning — review before merging",
    Status.FAIL: "Eval failed — merge blocked",
}


@dataclass
class AlertResult:
    sent: bool
    reason: str
    payload: dict


def build_payload(
    *,
    run: EvalRun,
    comparison: ComparisonReport | None,
    drift: DriftReport | None = None,
    report_url: str | None = None,
) -> dict:
    status = comparison.status if comparison else Status.PASS
    meta, summary = run.metadata, run.summary

    headline = f"{_EMOJI[status]} {_HEADLINE[status]}"
    if comparison:
        direction = "up" if comparison.pass_rate_delta >= 0 else "down"
        before = summary.pass_rate - comparison.pass_rate_delta
        detail = (
            f"{len(comparison.regressions)} regression(s), "
            f"{len(comparison.improvements)} improvement(s) — pass rate {direction} "
            f"from {before:.1f}% to {summary.pass_rate:.1f}%"
        )
    else:
        detail = (
            f"First run on this dataset — pass rate {summary.pass_rate:.1f}% "
            f"across {summary.total} cases"
        )

    context = " · ".join(
        filter(
            None,
            [
                f"prompt `{meta.prompt_version}`",
                f"model `{meta.model}`",
                f"dataset v{meta.dataset_version}",
                f"`{meta.git_branch}@{meta.git_sha}`" if meta.git_sha else None,
                "*simulated provider*" if meta.is_simulated else None,
            ],
        )
    )

    blocks: list[dict] = [
        {"type": "header", "text": {"type": "plain_text", "text": _HEADLINE[status]}},
        {"type": "section", "text": {"type": "mrkdwn", "text": f"{_EMOJI[status]} {detail}"}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": context}]},
    ]

    fields = [
        ("Pass rate", f"{summary.pass_rate:.1f}%"),
        ("Strict accuracy", f"{summary.category_accuracy:.1f}%"),
        ("Mean relevance", f"{summary.mean_summary_relevance:.2f}/5"),
        ("Unusable responses", str(summary.errors)),
    ]
    blocks.append(
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*{name}*\n{value}"} for name, value in fields
            ],
        }
    )

    if comparison and comparison.regressions:
        named = ", ".join(f"`{d.case_id}`" for d in comparison.regressions[:8])
        extra = (
            f" and {len(comparison.regressions) - 8} more"
            if len(comparison.regressions) > 8
            else ""
        )
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"*Regressed cases:* {named}{extra}"},
            }
        )

    if comparison and comparison.reasons:
        reasons = "\n".join(f"• {r}" for r in comparison.reasons[:5])
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": reasons}})

    if drift and drift.triggered:
        drift_text = "\n".join(f"• {r}" for r in drift.reasons)
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f":chart_with_downwards_trend: *Slow drift detected*\n{drift_text}",
                },
            }
        )

    if report_url:
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Open full diff report"},
                        "url": report_url,
                    }
                ],
            }
        )

    return {"text": f"{headline}: {detail}", "blocks": blocks}


def should_alert(
    status: Status, drift: DriftReport | None, *, alert_on_pass: bool = False
) -> bool:
    if status in (Status.WARN, Status.FAIL):
        return True
    if drift and drift.triggered:
        return True
    return alert_on_pass


def send_slack(payload: dict, webhook_url: str | None, *, timeout: float = 10.0) -> AlertResult:
    """POST to an incoming webhook. Never raises — a failed alert must not fail CI."""
    if not webhook_url:
        return AlertResult(False, "SLACK_WEBHOOK_URL is not set; alert not sent.", payload)

    request = urllib.request.Request(
        webhook_url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode(errors="replace").strip()
            if response.status == 200 and body == "ok":
                return AlertResult(True, "Alert delivered to Slack.", payload)
            return AlertResult(False, f"Slack responded {response.status}: {body[:120]}", payload)
    except urllib.error.HTTPError as exc:
        # Deliberately does not include the URL — it is a bearer credential.
        return AlertResult(False, f"Slack rejected the alert: HTTP {exc.code}", payload)
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        return AlertResult(False, f"Could not reach Slack: {type(exc).__name__}", payload)
