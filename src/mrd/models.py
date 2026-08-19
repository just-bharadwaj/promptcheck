"""Typed contracts shared by every layer of the pipeline.

Everything that crosses a boundary — the LLM feature's output, a golden test
case, a stored run, a comparison verdict — is a Pydantic model. The eval
pipeline never passes raw dicts around, so a malformed prompt file or a
truncated model response fails loudly at the edge instead of silently
corrupting a score.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Category(str, Enum):
    """The label space of the feature under test."""

    BILLING = "billing"
    TECHNICAL = "technical"
    ACCOUNT = "account"
    GENERAL = "general"


class Difficulty(str, Enum):
    """How hard we expect a case to be, assigned by hand when authoring it.

    Used to slice scores: a drop concentrated in `adversarial` is a very
    different signal from a drop spread across `easy`.
    """

    EASY = "easy"
    MEDIUM = "medium"
    HARD = "hard"
    ADVERSARIAL = "adversarial"


class Status(str, Enum):
    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"


# --------------------------------------------------------------------------
# Phase 1 — the feature under test and its versioned configuration
# --------------------------------------------------------------------------


class FewShotExample(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str
    category: Category
    summary: str


class PromptConfig(BaseModel):
    """A versioned prompt. This is the 'code' the CI pipeline runs against.

    Loaded from `prompts/*.yaml`. Two configs with identical semantic content
    produce the same `fingerprint`, so we can tell an actual prompt edit apart
    from a cosmetic one (a comment, a reordered key) when attributing a
    regression.
    """

    model_config = ConfigDict(extra="forbid")

    version: str
    created_at: datetime
    model: str = "gpt-4o-mini"
    temperature: float = 0.0
    max_output_tokens: int = 300
    system_prompt: str
    few_shot: list[FewShotExample] = Field(default_factory=list)
    notes: str | None = None

    @field_validator("system_prompt")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("system_prompt must not be empty")
        return v

    def fingerprint(self) -> str:
        """Stable hash over the fields that change model behaviour."""
        payload = {
            "model": self.model,
            "temperature": self.temperature,
            "max_output_tokens": self.max_output_tokens,
            "system_prompt": self.system_prompt.strip(),
            "few_shot": [e.model_dump(mode="json") for e in self.few_shot],
        }
        blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode()).hexdigest()[:16]


class Classification(BaseModel):
    """The feature's output contract: what a caller in production would get."""

    model_config = ConfigDict(extra="forbid")

    category: Category
    summary: str

    @field_validator("summary")
    @classmethod
    def _trim(cls, v: str) -> str:
        return v.strip()


# --------------------------------------------------------------------------
# Phase 2 — the golden dataset
# --------------------------------------------------------------------------


class TestCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Named for the domain, not for pytest. Tell the collector to leave it
    # alone rather than renaming a concept the whole project is built around.
    __test__ = False

    id: str
    input: str
    expected_category: Category
    ideal_summary: str
    expected_difficulty: Difficulty
    notes: str
    acceptable_categories: list[Category] = Field(default_factory=list)
    """Secondary labels a reasonable human would also accept.

    Only populated for genuinely ambiguous emails. Strict accuracy is scored
    against `expected_category` alone; pass/fail uses the acceptable set, so a
    defensible reading of an ambiguous email does not masquerade as a
    regression run after run.
    """

    @property
    def accepted(self) -> set[Category]:
        return {self.expected_category, *self.acceptable_categories}


class GoldenDataset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str
    created_at: datetime
    description: str
    cases: list[TestCase]

    @field_validator("cases")
    @classmethod
    def _unique_ids(cls, cases: list[TestCase]) -> list[TestCase]:
        seen: set[str] = set()
        for case in cases:
            if case.id in seen:
                raise ValueError(f"duplicate test case id: {case.id}")
            seen.add(case.id)
        if not cases:
            raise ValueError("dataset must contain at least one case")
        return cases

    def fingerprint(self) -> str:
        blob = json.dumps(
            [c.model_dump(mode="json") for c in self.cases],
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(blob.encode()).hexdigest()[:16]


# --------------------------------------------------------------------------
# Phase 3 — results of a single evaluation run
# --------------------------------------------------------------------------


class CaseScores(BaseModel):
    """Multi-dimensional score for one case.

    Category match alone hides the failure mode that matters most in support
    tooling: correct routing with a useless summary. Latency and tokens are
    scored too, because a prompt change that doubles cost is a regression even
    when quality holds.
    """

    model_config = ConfigDict(extra="forbid")

    category_exact: bool = False
    category_acceptable: bool = False
    summary_relevance: int | None = None  # LLM-as-judge, 1-5
    judge_rationale: str | None = None
    latency_ms: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class CaseResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    difficulty: Difficulty
    expected_category: Category
    predicted_category: Category | None = None
    summary: str = ""
    error: str | None = None
    scores: CaseScores = Field(default_factory=CaseScores)
    passed: bool = False


class CategoryStats(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total: int = 0
    passed: int = 0

    @property
    def pass_rate(self) -> float:
        return self.passed / self.total if self.total else 0.0


class RunMetadata(BaseModel):
    """Everything needed to reproduce or attribute a run.

    A score with no provenance is not evidence. Prompt fingerprint, dataset
    fingerprint and git sha are all recorded so a regression can be traced to
    the exact change that caused it.
    """

    model_config = ConfigDict(extra="forbid")

    run_id: str
    started_at: datetime
    finished_at: datetime | None = None
    prompt_version: str
    prompt_fingerprint: str
    model: str
    judge_model: str | None = None
    dataset_version: str
    dataset_fingerprint: str
    provider: str = "openai"
    git_sha: str | None = None
    git_branch: str | None = None
    labels: dict[str, str] = Field(default_factory=dict)

    @property
    def is_simulated(self) -> bool:
        """True when no real model was called — never report these as prod signal."""
        return self.provider != "openai"


class RunSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total: int = 0
    passed: int = 0
    failed: int = 0
    errors: int = 0
    pass_rate: float = 0.0
    category_accuracy: float = 0.0  # strict exact-match rate
    mean_summary_relevance: float = 0.0
    per_category: dict[str, CategoryStats] = Field(default_factory=dict)
    per_difficulty: dict[str, CategoryStats] = Field(default_factory=dict)
    p50_latency_ms: float = 0.0
    p95_latency_ms: float = 0.0
    total_tokens: int = 0
    total_cost_usd: float = 0.0


class EvalRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metadata: RunMetadata
    summary: RunSummary
    results: list[CaseResult] = Field(default_factory=list)

    def result_by_id(self) -> dict[str, CaseResult]:
        return {r.case_id: r for r in self.results}


# --------------------------------------------------------------------------
# Phase 3/4 — comparison against a baseline
# --------------------------------------------------------------------------


class CaseSnapshot(BaseModel):
    """One side of a side-by-side diff."""

    model_config = ConfigDict(extra="forbid")

    category: Category | None = None
    summary: str = ""
    summary_relevance: int | None = None
    passed: bool = False
    error: str | None = None


class CaseDiff(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    input_excerpt: str
    difficulty: Difficulty
    expected_category: Category
    ideal_summary: str = ""
    baseline: CaseSnapshot
    candidate: CaseSnapshot
    kind: str  # regression | improvement | churn


class Significance(BaseModel):
    """Result of an exact McNemar test over the paired pass/fail outcomes."""

    model_config = ConfigDict(extra="forbid")

    regressed: int
    improved: int
    p_value: float
    alpha: float
    significant: bool
    interpretation: str


class ComparisonReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    baseline_run_id: str
    candidate_run_id: str
    shared_cases: int
    pass_rate_delta: float  # percentage points
    category_accuracy_delta: float
    mean_relevance_delta: float
    p95_latency_delta_ms: float
    cost_delta_usd: float
    per_category_delta: dict[str, float] = Field(default_factory=dict)
    regressions: list[CaseDiff] = Field(default_factory=list)
    improvements: list[CaseDiff] = Field(default_factory=list)
    churn: list[CaseDiff] = Field(default_factory=list)
    significance: Significance | None = None
    status: Status = Status.PASS
    reasons: list[str] = Field(default_factory=list)


class DriftReport(BaseModel):
    """Slow-degradation signal computed across many runs, not just the last two."""

    model_config = ConfigDict(extra="forbid")

    window: int
    runs_considered: int
    current_average: float
    previous_average: float | None = None
    window_delta: float = 0.0
    slope_per_run: float = 0.0
    floor: float
    triggered: bool = False
    reasons: list[str] = Field(default_factory=list)
    series: list[tuple[str, float]] = Field(default_factory=list)
