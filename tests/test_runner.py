"""The runner, end to end, against the offline provider."""

from __future__ import annotations

import asyncio

import pytest

from mrd.judge import JudgeError, _parse_verdict
from mrd.providers.base import LLMProvider, LLMResponse, ProviderError
from mrd.providers.simulated import SimulatedProvider
from mrd.runner import run_eval


class ExplodingProvider(LLMProvider):
    """Fails on a chosen case; succeeds otherwise."""

    name = "exploding"

    def __init__(self, fail_containing: str, exc: Exception | None = None):
        self.fail_containing = fail_containing
        self.exc = exc or ProviderError("rate limited")
        self.calls = 0

    async def complete(self, *, model, messages, temperature=0.0, max_output_tokens=300,
                       json_mode=True, purpose="classify"):
        self.calls += 1
        user = messages[-1]["content"]
        if self.fail_containing in user:
            raise self.exc
        return await SimulatedProvider().complete(
            model=model, messages=messages, temperature=temperature,
            max_output_tokens=max_output_tokens, json_mode=json_mode, purpose=purpose,
        )

    async def aclose(self):
        return None


class GarbageProvider(LLMProvider):
    name = "garbage"

    async def complete(self, **kwargs):
        return LLMResponse(
            text="I'm sorry, I can't help with that.",
            model="gpt-4o-mini", prompt_tokens=10, completion_tokens=8, latency_ms=1.0,
        )

    async def aclose(self):
        return None


class TestRunEval:
    async def test_scores_every_case(self, dataset, prompt, settings):
        run = await run_eval(
            dataset=dataset, prompt=prompt, provider=SimulatedProvider(), settings=settings
        )
        assert run.summary.total == len(dataset.cases)
        assert len(run.results) == len(dataset.cases)
        assert run.summary.errors == 0

    async def test_results_are_ordered_deterministically(self, dataset, prompt, settings):
        first = await run_eval(
            dataset=dataset, prompt=prompt, provider=SimulatedProvider(), settings=settings
        )
        second = await run_eval(
            dataset=dataset, prompt=prompt, provider=SimulatedProvider(), settings=settings
        )
        assert [r.case_id for r in first.results] == [r.case_id for r in second.results]
        assert first.summary.pass_rate == second.summary.pass_rate

    async def test_metadata_records_provenance(self, dataset, prompt, settings):
        run = await run_eval(
            dataset=dataset, prompt=prompt, provider=SimulatedProvider(),
            settings=settings, labels={"pr": "482"},
        )
        meta = run.metadata
        assert meta.prompt_fingerprint == prompt.fingerprint()
        assert meta.dataset_fingerprint == dataset.fingerprint()
        assert meta.provider == "simulated"
        assert meta.labels == {"pr": "482"}
        assert meta.is_simulated
        assert meta.finished_at >= meta.started_at

    async def test_progress_callback_fires_once_per_case(self, dataset, prompt, settings):
        seen = []
        await run_eval(
            dataset=dataset, prompt=prompt, provider=SimulatedProvider(),
            settings=settings, progress=lambda done, total, result: seen.append(done),
        )
        assert sorted(seen) == list(range(1, len(dataset.cases) + 1))

    async def test_runs_concurrently(self, dataset, prompt, settings):
        """A serial runner on 20 cases would take 20x the per-call latency."""
        settings.concurrency = 8
        slow = SimulatedProvider()
        original = slow.complete

        async def delayed(**kwargs):
            await asyncio.sleep(0.02)
            return await original(**kwargs)

        slow.complete = delayed
        started = asyncio.get_running_loop().time()
        await run_eval(dataset=dataset, prompt=prompt, provider=slow, settings=settings)
        elapsed = asyncio.get_running_loop().time() - started
        # 20 cases x 2 calls (classify + judge) x 20ms = 800ms serial.
        assert elapsed < 0.5


class TestFailureIsolation:
    async def test_one_provider_error_does_not_kill_the_run(self, dataset, prompt, settings):
        provider = ExplodingProvider("email number 3 ")
        run = await run_eval(
            dataset=dataset, prompt=prompt, provider=provider, settings=settings
        )
        assert run.summary.total == len(dataset.cases)
        assert run.summary.errors == 1
        failed = [r for r in run.results if r.error]
        assert "ProviderError" in failed[0].error
        assert not failed[0].passed

    async def test_unexpected_exceptions_are_contained(self, dataset, prompt, settings):
        provider = ExplodingProvider("email number 5 ", exc=ZeroDivisionError("nope"))
        run = await run_eval(
            dataset=dataset, prompt=prompt, provider=provider, settings=settings
        )
        assert run.summary.errors == 1
        assert "unexpected ZeroDivisionError" in [r for r in run.results if r.error][0].error

    async def test_unparseable_model_output_counts_as_a_failure(self, dataset, prompt, settings):
        run = await run_eval(
            dataset=dataset, prompt=prompt, provider=GarbageProvider(), settings=settings
        )
        assert run.summary.errors == len(dataset.cases)
        assert run.summary.pass_rate == 0.0

    async def test_judge_failure_degrades_that_case_only(self, dataset, prompt, settings):
        class NoJudge(SimulatedProvider):
            async def complete(self, *, purpose="classify", **kwargs):
                if purpose == "judge":
                    raise ProviderError("judge is down")
                return await super().complete(purpose=purpose, **kwargs)

        run = await run_eval(
            dataset=dataset, prompt=prompt, provider=NoJudge(), settings=settings
        )
        assert run.summary.errors == 0, "classification still succeeded"
        assert run.summary.pass_rate == 0.0, "but no case can pass without a judge score"
        assert "judge unavailable" in run.results[0].scores.judge_rationale


class TestJudgeDisabled:
    async def test_scores_on_category_alone(self, dataset, prompt, settings):
        run = await run_eval(
            dataset=dataset, prompt=prompt, provider=SimulatedProvider(),
            settings=settings, use_judge=False,
        )
        assert run.metadata.judge_model is None
        assert all(r.scores.summary_relevance is None for r in run.results)
        assert run.summary.pass_rate > 0


class TestJudgeVerdictParsing:
    def test_valid_verdict(self):
        assert _parse_verdict('{"score": 4, "rationale": "close enough"}') == (4, "close enough")

    def test_fenced_verdict(self):
        assert _parse_verdict('```json\n{"score": 5, "rationale": "x"}\n```')[0] == 5

    @pytest.mark.parametrize("raw", ['{"score": 9}', '{"score": 0}', "not json", '{"rationale": "x"}'])
    def test_rejects_bad_verdicts(self, raw):
        with pytest.raises(JudgeError):
            _parse_verdict(raw)
