"""Runtime configuration: thresholds, pricing, paths, secrets.

Thresholds live in `config/thresholds.yaml` so that tightening the eval bar is
a reviewable diff rather than a code change. Secrets only ever come from the
environment.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

PACKAGE_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_ROOT.parent.parent

DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "thresholds.yaml"


@dataclass(frozen=True)
class ModelPricing:
    """USD per 1M tokens. Editable — provider pricing changes over time."""

    input_per_1m: float
    output_per_1m: float

    def cost(self, prompt_tokens: int, completion_tokens: int) -> float:
        return (
            prompt_tokens * self.input_per_1m + completion_tokens * self.output_per_1m
        ) / 1_000_000


@dataclass
class Thresholds:
    # Pass criteria for a single case
    min_summary_relevance: int = 3

    # Run-over-run alerting, in percentage points of pass rate
    warn_pass_rate_drop: float = 3.0
    critical_pass_rate_drop: float = 8.0

    # A single hard-fail guard independent of the delta
    min_absolute_pass_rate: float = 0.0

    # Statistical gate
    significance_alpha: float = 0.05
    require_significance_for_warn: bool = True
    """When true, a WARN whose flips are statistically indistinguishable from
    noise (exact McNemar p > alpha) is downgraded to PASS and annotated.
    CRITICAL is never downgraded — an 8pt drop is acted on regardless."""

    # Cost/latency guards
    max_p95_latency_increase_ms: float = 2000.0
    max_cost_increase_pct: float = 50.0

    # Slow-drift detection
    drift_window: int = 7
    drift_window_drop: float = 2.0
    drift_floor_pass_rate: float = 85.0


@dataclass
class Settings:
    thresholds: Thresholds = field(default_factory=Thresholds)
    pricing: dict[str, ModelPricing] = field(default_factory=dict)
    concurrency: int = 8
    request_timeout_s: float = 60.0
    max_retries: int = 3
    db_path: Path = PROJECT_ROOT / "data" / "runs.db"
    runs_dir: Path = PROJECT_ROOT / "data" / "runs"
    reports_dir: Path = PROJECT_ROOT / "out"

    # Secrets — environment only, never written to disk or into a report.
    @property
    def openai_api_key(self) -> str | None:
        return os.getenv("OPENAI_API_KEY")

    @property
    def slack_webhook_url(self) -> str | None:
        return os.getenv("SLACK_WEBHOOK_URL")

    @property
    def report_base_url(self) -> str | None:
        """Where the published HTML report can be reached, for Slack links."""
        return os.getenv("REPORT_BASE_URL")

    def price_for(self, model: str) -> ModelPricing:
        if model in self.pricing:
            return self.pricing[model]
        # Unknown model: cost is reported as zero rather than guessed. A wrong
        # number is worse than an obviously absent one.
        return ModelPricing(0.0, 0.0)


_DEFAULT_PRICING = {
    "gpt-4o": ModelPricing(2.50, 10.00),
    "gpt-4o-mini": ModelPricing(0.15, 0.60),
}


def load_settings(path: Path | str | None = None) -> Settings:
    """Load settings from YAML, falling back to documented defaults."""
    settings = Settings(pricing=dict(_DEFAULT_PRICING))
    config_path = Path(path) if path else DEFAULT_CONFIG_PATH
    if not config_path.exists():
        return settings

    raw = yaml.safe_load(config_path.read_text()) or {}

    thresholds = raw.get("thresholds") or {}
    known = {f.name for f in Thresholds.__dataclass_fields__.values()}
    unknown = set(thresholds) - known
    if unknown:
        raise ValueError(
            f"unknown threshold keys in {config_path}: {sorted(unknown)}. "
            f"Valid keys: {sorted(known)}"
        )
    settings.thresholds = Thresholds(**thresholds)

    for model, prices in (raw.get("pricing") or {}).items():
        settings.pricing[model] = ModelPricing(
            input_per_1m=float(prices["input_per_1m"]),
            output_per_1m=float(prices["output_per_1m"]),
        )

    runtime = raw.get("runtime") or {}
    settings.concurrency = int(runtime.get("concurrency", settings.concurrency))
    settings.request_timeout_s = float(
        runtime.get("request_timeout_s", settings.request_timeout_s)
    )
    settings.max_retries = int(runtime.get("max_retries", settings.max_retries))

    paths = raw.get("paths") or {}
    if "db_path" in paths:
        settings.db_path = _resolve(paths["db_path"])
    if "runs_dir" in paths:
        settings.runs_dir = _resolve(paths["runs_dir"])
    if "reports_dir" in paths:
        settings.reports_dir = _resolve(paths["reports_dir"])

    return settings


def _resolve(value: str) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else PROJECT_ROOT / path
