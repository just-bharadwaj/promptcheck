"""Background evaluation jobs.

Triggering a run from the browser has to survive the request that started it,
report progress while it works, and never let two runs stomp each other. This
is an in-process manager — deliberately, because the whole project's premise is
zero infrastructure. It holds jobs in memory; the runs themselves are durable
because `RunStore` writes them to disk the moment they finish.

One job at a time. A second concurrent evaluation would double the API spend
and race on the same SQLite file for no benefit.
"""

from __future__ import annotations

import asyncio
import traceback
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from ..compare import compare_runs
from ..config import Settings
from ..models import utcnow
from ..prompts import load_prompt
from ..providers import build_provider
from ..runner import run_eval
from .service import EvalService

JobState = Literal["queued", "running", "done", "failed", "cancelled"]


@dataclass
class Job:
    id: str
    prompt_file: str
    provider: str
    use_judge: bool
    state: JobState = "queued"
    created_at: datetime = field(default_factory=utcnow)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    completed: int = 0
    total: int = 0
    run_id: str | None = None
    error: str | None = None
    log: list[str] = field(default_factory=list)

    def payload(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "state": self.state,
            "prompt_file": self.prompt_file,
            "provider": self.provider,
            "use_judge": self.use_judge,
            "completed": self.completed,
            "total": self.total,
            "percent": round(100 * self.completed / self.total, 1) if self.total else 0.0,
            "run_id": self.run_id,
            "error": self.error,
            "log": self.log[-40:],
            "created_at": self.created_at.isoformat(),
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
        }


class JobManager:
    def __init__(self, settings: Settings, service: EvalService) -> None:
        self.settings = settings
        self.service = service
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._task: asyncio.Task | None = None
        # The event loop only holds a weak reference to a task. Without a
        # strong one of our own, a running evaluation can be garbage-collected
        # and cancelled mid-flight the moment `_task` is reassigned.
        self._running: set[asyncio.Task] = set()
        self._lock = asyncio.Lock()

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def recent(self, limit: int = 10) -> list[dict[str, Any]]:
        return [self._jobs[i].payload() for i in reversed(self._order[-limit:])]

    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    async def submit(
        self, *, prompt_file: str, provider: str, use_judge: bool = True
    ) -> Job:
        async with self._lock:
            if self.busy:
                raise RuntimeError(
                    "an evaluation is already running; wait for it to finish"
                )
            # Validate the prompt path before accepting the job. Rejecting a bad
            # request with 202 and a failure buried in a log is not an answer.
            _resolve_prompt(prompt_file)
            job = Job(
                id=uuid.uuid4().hex[:10],
                prompt_file=prompt_file,
                provider=provider,
                use_judge=use_judge,
            )
            self._jobs[job.id] = job
            self._order.append(job.id)
            task = asyncio.create_task(self._execute(job))
            self._running.add(task)
            task.add_done_callback(self._running.discard)
            self._task = task
            return job

    async def cancel(self, job_id: str) -> bool:
        job = self._jobs.get(job_id)
        if not job or job.state not in ("queued", "running"):
            return False
        if self._task and not self._task.done():
            self._task.cancel()
        job.state = "cancelled"
        job.finished_at = utcnow()
        job.log.append("cancelled by user")
        return True

    async def _execute(self, job: Job) -> None:
        job.state = "running"
        job.started_at = utcnow()
        provider = None
        try:
            prompt_path = _resolve_prompt(job.prompt_file)
            prompt = load_prompt(prompt_path)
            dataset = self.service.dataset()
            job.total = len(dataset.cases)
            job.log.append(
                f"prompt {prompt.version} ({prompt.fingerprint()}) · "
                f"{job.total} cases · provider {job.provider}"
            )

            provider = build_provider(job.provider, self.settings)

            def progress(done: int, total: int, result) -> None:
                job.completed = done
                if not result.passed:
                    reason = result.error or (
                        f"{result.predicted_category.value if result.predicted_category else '—'} "
                        f"(expected {result.expected_category.value})"
                    )
                    job.log.append(f"fail {result.case_id}: {reason}")

            run = await run_eval(
                dataset=dataset,
                prompt=prompt,
                provider=provider,
                settings=self.settings,
                use_judge=job.use_judge,
                labels={"source": "dashboard", "job": job.id},
                progress=progress,
            )
            self.service.store.save(run)
            job.run_id = run.metadata.run_id
            job.log.append(
                f"pass rate {run.summary.pass_rate:.1f}% ({run.summary.passed}/{run.summary.total})"
            )

            baseline_id = self.service.store.find_baseline(run)
            if baseline_id:
                report = compare_runs(
                    self.service.get_run(baseline_id), run, dataset, self.settings
                )
                job.log.append(
                    f"vs {baseline_id}: {report.status.value.upper()} "
                    f"({report.pass_rate_delta:+.1f} pp, {len(report.regressions)} regressed)"
                )
            else:
                job.log.append("no comparable baseline; recorded as a reference point")

            job.state = "done"
        except asyncio.CancelledError:
            job.state = "cancelled"
            job.log.append("cancelled")
            raise
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI verbatim
            job.state = "failed"
            job.error = f"{type(exc).__name__}: {exc}"
            job.log.append(job.error)
            job.log.extend(traceback.format_exc().splitlines()[-4:])
        finally:
            job.finished_at = utcnow()
            if provider is not None:
                try:
                    await provider.aclose()
                except Exception:  # noqa: BLE001 - shutdown must not mask the result
                    pass


def _resolve_prompt(name: str):
    from ..prompts import PROMPTS_DIR

    candidate = (PROMPTS_DIR / name).resolve()
    # The filename arrives from the browser. Confine it to the prompts
    # directory so a crafted name cannot read an arbitrary file off disk.
    if PROMPTS_DIR.resolve() not in candidate.parents:
        raise ValueError(f"prompt must live in {PROMPTS_DIR}")
    if not candidate.exists():
        raise ValueError(f"no prompt file named {name!r}")
    return candidate
