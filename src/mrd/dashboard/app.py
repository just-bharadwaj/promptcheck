"""FastAPI application serving the dashboard and its API.

Binds to 127.0.0.1 by default. This exposes endpoints that mutate the golden
dataset and can spend money on model calls, so it is a local operator tool,
not something to put on a public interface without an auth layer in front.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .. import __version__
from ..config import Settings, load_settings
from ..models import Category, Difficulty, TestCase
from .jobs import JobManager
from .service import ConflictError, EvalService, ServiceError, enum_options

STATIC_DIR = Path(__file__).parent / "static"


class CasePayload(BaseModel):
    """A golden-dataset case as submitted from the browser.

    `expected_fingerprint` rides along in the same flat body rather than as a
    separate embedded field — mixing a body model with `Body(embed=True)`
    silently nests the whole request under a wrapper key.
    """

    id: str = Field(min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9\-_]*$")
    input: str = Field(min_length=1, max_length=8000)
    expected_category: Category
    ideal_summary: str = Field(min_length=1, max_length=1000)
    expected_difficulty: Difficulty
    notes: str = Field(min_length=1, max_length=2000)
    acceptable_categories: list[Category] = Field(default_factory=list)
    expected_fingerprint: str | None = None

    def to_case(self) -> TestCase:
        return TestCase(**self.model_dump(exclude={"expected_fingerprint"}))


class RunRequest(BaseModel):
    prompt_file: str
    provider: Literal["simulated", "openai"] = "simulated"
    use_judge: bool = True


class BaselineRequest(BaseModel):
    run_id: str
    note: str | None = None


def create_app(settings: Settings | None = None, dataset_path: Path | None = None) -> FastAPI:
    settings = settings or load_settings()
    service = EvalService(settings, dataset_path)
    jobs = JobManager(settings, service)

    app = FastAPI(
        title="Model Regression Dashboard",
        version=__version__,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )

    @app.exception_handler(ServiceError)
    async def _service_error(_request, exc: ServiceError):
        status = 409 if isinstance(exc, ConflictError) else 404
        return JSONResponse({"detail": str(exc)}, status_code=status)

    # -- meta -------------------------------------------------------------

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "dataset_path": str(service.dataset_path),
            "db_path": str(settings.db_path),
            "openai_key_present": bool(settings.openai_api_key),
            "slack_webhook_present": bool(settings.slack_webhook_url),
        }

    @app.get("/api/options")
    def options() -> dict[str, Any]:
        return {
            **enum_options(),
            "providers": ["simulated", "openai"],
            "openai_available": bool(settings.openai_api_key),
        }

    @app.get("/api/overview")
    def overview(provider: str = "simulated") -> dict[str, Any]:
        return service.overview(provider)

    @app.get("/api/thresholds")
    def thresholds() -> dict[str, Any]:
        t = settings.thresholds
        return {
            k: getattr(t, k)
            for k in (
                "min_summary_relevance", "warn_pass_rate_drop", "critical_pass_rate_drop",
                "min_absolute_pass_rate", "significance_alpha",
                "require_significance_for_warn", "max_p95_latency_increase_ms",
                "max_cost_increase_pct", "drift_window", "drift_window_drop",
                "drift_floor_pass_rate",
            )
        }

    # -- runs -------------------------------------------------------------

    @app.get("/api/runs")
    def list_runs(
        limit: int = Query(50, ge=1, le=500),
        provider: str | None = None,
        prompt_version: str | None = None,
    ) -> dict[str, Any]:
        return {
            "runs": service.list_runs(
                limit=limit, provider=provider, prompt_version=prompt_version
            )
        }

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> dict[str, Any]:
        return service.run_payload(run_id)

    @app.get("/api/runs/{run_id}/comparison")
    def get_comparison(run_id: str, baseline: str | None = None) -> dict[str, Any]:
        return service.comparison_payload(run_id, baseline)

    # -- evaluation jobs --------------------------------------------------

    @app.post("/api/jobs", status_code=202)
    async def start_job(request: RunRequest) -> dict[str, Any]:
        if request.provider == "openai" and not settings.openai_api_key:
            raise HTTPException(
                400, "OPENAI_API_KEY is not set; use the simulated provider or export a key"
            )
        try:
            job = await jobs.submit(
                prompt_file=request.prompt_file,
                provider=request.provider,
                use_judge=request.use_judge,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        return job.payload()

    @app.get("/api/jobs")
    def list_jobs() -> dict[str, Any]:
        return {"busy": jobs.busy, "jobs": jobs.recent()}

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str) -> dict[str, Any]:
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(404, f"no job {job_id}")
        return job.payload()

    @app.post("/api/jobs/{job_id}/cancel")
    async def cancel_job(job_id: str) -> dict[str, Any]:
        return {"cancelled": await jobs.cancel(job_id)}

    # -- baseline ---------------------------------------------------------

    @app.get("/api/baseline")
    def get_baseline(provider: str = "simulated") -> dict[str, Any]:
        return {"provider": provider, "baseline": service.baseline(provider)}

    @app.put("/api/baseline")
    def put_baseline(request: BaselineRequest) -> dict[str, Any]:
        return service.pin_baseline(request.run_id, request.note)

    @app.delete("/api/baseline")
    def delete_baseline(provider: str = "simulated") -> dict[str, Any]:
        service.clear_baseline(provider)
        return {"cleared": True, "provider": provider}

    # -- dataset ----------------------------------------------------------

    @app.get("/api/dataset")
    def get_dataset() -> dict[str, Any]:
        return service.dataset_payload()

    @app.post("/api/dataset/cases", status_code=201)
    def create_case(payload: CasePayload) -> dict[str, Any]:
        return service.upsert_case(
            payload.to_case(), expected_fingerprint=payload.expected_fingerprint
        )

    @app.put("/api/dataset/cases/{case_id}")
    def update_case(case_id: str, payload: CasePayload) -> dict[str, Any]:
        return service.upsert_case(
            payload.to_case(),
            expected_fingerprint=payload.expected_fingerprint,
            replacing=case_id,
        )

    @app.delete("/api/dataset/cases/{case_id}")
    def delete_case(case_id: str, expected_fingerprint: str | None = None) -> dict[str, Any]:
        return service.delete_case(case_id, expected_fingerprint=expected_fingerprint)

    @app.get("/api/cases/{case_id}/history")
    def case_history(case_id: str, limit: int = Query(30, ge=1, le=200)) -> dict[str, Any]:
        return {"case_id": case_id, "history": service.case_history(case_id, limit)}

    # -- prompts, drift ---------------------------------------------------

    @app.get("/api/prompts")
    def prompts() -> dict[str, Any]:
        return {"prompts": service.prompts_payload()}

    @app.get("/api/drift")
    def drift(provider: str = "simulated") -> dict[str, Any]:
        return service.drift_payload(provider)

    # -- static -----------------------------------------------------------

    if STATIC_DIR.exists():
        app.mount("/assets", StaticFiles(directory=STATIC_DIR), name="assets")

        @app.get("/", include_in_schema=False)
        def index() -> FileResponse:
            return FileResponse(STATIC_DIR / "index.html")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            # Client-side routing: anything that is not an API call renders the
            # shell and lets the front end resolve the route.
            if path.startswith("api/"):
                raise HTTPException(404, "unknown endpoint")
            return FileResponse(STATIC_DIR / "index.html")

    app.state.service = service
    app.state.jobs = jobs
    return app
