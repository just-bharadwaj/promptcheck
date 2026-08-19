"""The test runner: every golden case through the feature, concurrently.

Cases are independent, so they run in parallel behind a semaphore rather than
one at a time. On 64 cases at 8-way concurrency that is the difference between
a two-minute PR check and a fifteen-minute one — and a check slow enough to
annoy people is a check that gets skipped.

One case failing never fails the run. A provider error is recorded on that
case and counted against the pass rate, because "the model returned garbage
for 5 cases" is itself the regression we are looking for.
"""

from __future__ import annotations

import asyncio
import subprocess
import uuid
from collections.abc import Callable
from datetime import datetime

from .config import Settings
from .dataset import GoldenDataset
from .feature import FeatureError, classify_email
from .judge import JudgeError, score_summary
from .models import (
    CaseResult,
    EvalRun,
    PromptConfig,
    RunMetadata,
    TestCase,
    utcnow,
)
from .providers.base import LLMProvider, ProviderError
from .scoring import score_case, summarise

ProgressFn = Callable[[int, int, CaseResult], None]


async def run_eval(
    *,
    dataset: GoldenDataset,
    prompt: PromptConfig,
    provider: LLMProvider,
    settings: Settings,
    judge_provider: LLMProvider | None = None,
    judge_model: str = "gpt-4o-mini",
    use_judge: bool = True,
    run_id: str | None = None,
    labels: dict[str, str] | None = None,
    progress: ProgressFn | None = None,
) -> EvalRun:
    """Execute the full golden dataset against one prompt version."""
    started = utcnow()
    run_id = run_id or _new_run_id(started)
    judge_provider = judge_provider or provider
    semaphore = asyncio.Semaphore(max(1, settings.concurrency))
    completed = 0

    async def run_one(case: TestCase) -> CaseResult:
        nonlocal completed
        async with semaphore:
            result = await _evaluate_case(
                case=case,
                prompt=prompt,
                provider=provider,
                judge_provider=judge_provider,
                judge_model=judge_model,
                use_judge=use_judge,
                settings=settings,
            )
        completed += 1
        if progress:
            progress(completed, len(dataset.cases), result)
        return result

    results = await asyncio.gather(*(run_one(case) for case in dataset.cases))
    # gather preserves input order, but sort explicitly so a stored run is
    # byte-identical regardless of completion order.
    ordered = sorted(results, key=lambda r: r.case_id)

    metadata = RunMetadata(
        run_id=run_id,
        started_at=started,
        finished_at=utcnow(),
        prompt_version=prompt.version,
        prompt_fingerprint=prompt.fingerprint(),
        model=prompt.model,
        judge_model=judge_model if use_judge else None,
        dataset_version=dataset.version,
        dataset_fingerprint=dataset.fingerprint(),
        provider=provider.name,
        git_sha=_git("rev-parse", "--short", "HEAD"),
        git_branch=_git("rev-parse", "--abbrev-ref", "HEAD"),
        labels=labels or {},
    )
    return EvalRun(
        metadata=metadata, summary=summarise(ordered, dataset), results=ordered
    )


async def _evaluate_case(
    *,
    case: TestCase,
    prompt: PromptConfig,
    provider: LLMProvider,
    judge_provider: LLMProvider,
    judge_model: str,
    use_judge: bool,
    settings: Settings,
) -> CaseResult:
    try:
        classification, response = await classify_email(case.input, prompt, provider)
    except (FeatureError, ProviderError) as exc:
        return score_case(
            case=case,
            classification=None,
            response=None,
            settings=settings,
            error=f"{type(exc).__name__}: {exc}",
            judge_enabled=use_judge,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - one bad case must not kill the run
        return score_case(
            case=case,
            classification=None,
            response=None,
            settings=settings,
            error=f"unexpected {type(exc).__name__}: {exc}",
            judge_enabled=use_judge,
        )

    judge_score: int | None = None
    judge_rationale: str | None = None
    if use_judge:
        try:
            judge_score, judge_rationale = await score_summary(
                email=case.input,
                reference_summary=case.ideal_summary,
                candidate_summary=classification.summary,
                provider=judge_provider,
                model=judge_model,
            )
        except (JudgeError, ProviderError) as exc:
            judge_rationale = f"judge unavailable: {exc}"

    return score_case(
        case=case,
        classification=classification,
        response=response,
        settings=settings,
        judge_score=judge_score,
        judge_rationale=judge_rationale,
        judge_enabled=use_judge,
    )


def _new_run_id(when: datetime) -> str:
    return f"{when.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"


def _git(*args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", *args], capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = out.stdout.strip()
    return value or None
