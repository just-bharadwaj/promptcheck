"""Read and write operations backing the dashboard.

This layer holds no HTTP concerns and no business logic of its own — it
composes the same functions the CLI calls, so the dashboard can never drift
away from what CI reports. If a verdict shows green here and red in Actions,
that is a bug in this file, not a difference of opinion.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..compare import compare_runs
from ..config import Settings
from ..dataset import describe, latest_dataset, load_dataset, validate
from ..drift import detect_drift
from ..models import Category, Difficulty, EvalRun, GoldenDataset, TestCase, utcnow
from ..prompts import list_prompts, load_prompt
from ..storage import RunStore


class ServiceError(RuntimeError):
    """A request that is well-formed but cannot be satisfied."""


class ConflictError(ServiceError):
    """The caller's view of the data is stale."""


class EvalService:
    def __init__(self, settings: Settings, dataset_path: Path | None = None) -> None:
        self.settings = settings
        self.dataset_path = Path(dataset_path) if dataset_path else Path(latest_dataset())
        self.store = RunStore(settings)

    # -- dataset ----------------------------------------------------------

    def dataset(self) -> GoldenDataset:
        return load_dataset(self.dataset_path)

    def dataset_payload(self) -> dict[str, Any]:
        ds = self.dataset()
        by_category: dict[str, int] = {}
        by_difficulty: dict[str, int] = {}
        for case in ds.cases:
            by_category[case.expected_category.value] = by_category.get(case.expected_category.value, 0) + 1
            by_difficulty[case.expected_difficulty.value] = by_difficulty.get(case.expected_difficulty.value, 0) + 1
        return {
            "version": ds.version,
            "fingerprint": ds.fingerprint(),
            "description": ds.description,
            "path": str(self.dataset_path),
            "total": len(ds.cases),
            "by_category": by_category,
            "by_difficulty": by_difficulty,
            "ambiguous": sum(1 for c in ds.cases if c.acceptable_categories),
            "warnings": validate(ds),
            "summary": describe(ds),
            "cases": [c.model_dump(mode="json") for c in ds.cases],
        }

    def upsert_case(
        self, case: TestCase, *, expected_fingerprint: str | None, replacing: str | None = None
    ) -> dict[str, Any]:
        """Add or replace a case, bumping the dataset version.

        Editing the golden dataset changes its fingerprint, and runs are only
        ever compared within a single fingerprint. That means every stored
        baseline stops applying the moment a case changes — which is correct
        (the eval bar moved) but is not something to discover later. The
        version bump is automatic and the response says plainly what it cost.
        """
        ds = self.dataset()
        self._guard_fingerprint(ds, expected_fingerprint)
        cases = list(ds.cases)

        # `replacing is None` means create. A create that silently overwrites an
        # existing case would let someone redefine a golden label by accident and
        # move the eval bar without anyone reviewing it.
        if replacing is None:
            if any(c.id == case.id for c in cases):
                raise ConflictError(
                    f"case id {case.id!r} already exists; edit it instead of re-adding it"
                )
            cases.append(case)
            action = "created"
        else:
            index = next((i for i, c in enumerate(cases) if c.id == replacing), None)
            if index is None:
                raise ServiceError(f"no case with id {replacing!r}")
            if case.id != replacing and any(c.id == case.id for c in cases):
                raise ConflictError(f"case id {case.id!r} already exists")
            cases[index] = case
            action = "updated"

        return self._write(ds, cases, action=action, case_id=case.id)

    def delete_case(self, case_id: str, *, expected_fingerprint: str | None) -> dict[str, Any]:
        ds = self.dataset()
        self._guard_fingerprint(ds, expected_fingerprint)
        cases = [c for c in ds.cases if c.id != case_id]
        if len(cases) == len(ds.cases):
            raise ServiceError(f"no case with id {case_id!r}")
        if not cases:
            raise ServiceError("refusing to delete the last case in the dataset")
        return self._write(ds, cases, action="deleted", case_id=case_id)

    def _guard_fingerprint(self, ds: GoldenDataset, expected: str | None) -> None:
        if expected and expected != ds.fingerprint():
            raise ConflictError(
                "the dataset changed since this page was loaded "
                f"(expected {expected}, found {ds.fingerprint()}). Reload before saving."
            )

    def _write(
        self, ds: GoldenDataset, cases: list[TestCase], *, action: str, case_id: str
    ) -> dict[str, Any]:
        updated = GoldenDataset(
            version=_bump(ds.version),
            created_at=ds.created_at,
            description=ds.description,
            cases=cases,
        )
        payload = updated.model_dump(mode="json")
        self.dataset_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")

        pinned = self.store.get_baseline(ds.fingerprint(), "simulated") or self.store.get_baseline(
            ds.fingerprint(), "openai"
        )
        return {
            "action": action,
            "case_id": case_id,
            "version": {"from": ds.version, "to": updated.version},
            "fingerprint": {"from": ds.fingerprint(), "to": updated.fingerprint()},
            "baseline_invalidated": bool(pinned),
            "note": (
                "The dataset fingerprint changed, so previously stored runs are no "
                "longer comparable to new ones. Run a fresh evaluation and pin it as "
                "the new baseline before relying on a verdict."
            ),
            "warnings": validate(updated),
        }

    # -- runs -------------------------------------------------------------

    def list_runs(self, **filters: Any) -> list[dict[str, Any]]:
        rows = self.store.list_runs(**{k: v for k, v in filters.items() if v is not None})
        pinned = {
            self.store.get_baseline(m.dataset_fingerprint, m.provider) for m, _ in rows
        }
        return [
            {
                **meta.model_dump(mode="json"),
                "summary": summary.model_dump(mode="json"),
                "is_baseline": meta.run_id in pinned,
            }
            for meta, summary in rows
        ]

    def get_run(self, run_id: str) -> EvalRun:
        try:
            return self.store.load(run_id)
        except FileNotFoundError as exc:
            raise ServiceError(str(exc)) from exc

    def run_payload(self, run_id: str) -> dict[str, Any]:
        run = self.get_run(run_id)
        cases = {c.id: c for c in self.dataset().cases}
        return {
            "metadata": run.metadata.model_dump(mode="json"),
            "summary": run.summary.model_dump(mode="json"),
            "is_baseline": self.store.get_baseline(
                run.metadata.dataset_fingerprint, run.metadata.provider
            ) == run_id,
            "results": [
                {
                    **result.model_dump(mode="json"),
                    "input": cases[result.case_id].input if result.case_id in cases else "",
                    "ideal_summary": (
                        cases[result.case_id].ideal_summary if result.case_id in cases else ""
                    ),
                }
                for result in run.results
            ],
        }

    def comparison_payload(self, run_id: str, baseline_id: str | None = None) -> dict[str, Any]:
        candidate = self.get_run(run_id)
        baseline_id = baseline_id or self.store.find_baseline(candidate)
        if not baseline_id:
            return {"available": False, "reason": "No comparable baseline for this run."}
        report = compare_runs(
            self.get_run(baseline_id), candidate, self.dataset(), self.settings
        )
        return {"available": True, **report.model_dump(mode="json")}

    # -- baseline ---------------------------------------------------------

    def baseline(self, provider: str) -> dict[str, Any] | None:
        run_id = self.store.get_baseline(self.dataset().fingerprint(), provider)
        if not run_id:
            return None
        run = self.get_run(run_id)
        return {
            "run_id": run_id,
            "prompt_version": run.metadata.prompt_version,
            "pass_rate": run.summary.pass_rate,
            "started_at": run.metadata.started_at.isoformat(),
        }

    def pin_baseline(self, run_id: str, note: str | None = None) -> dict[str, Any]:
        try:
            self.store.set_baseline(run_id, note=note)
        except FileNotFoundError as exc:
            raise ServiceError(str(exc)) from exc
        run = self.get_run(run_id)
        return {"run_id": run_id, "provider": run.metadata.provider}

    def clear_baseline(self, provider: str) -> None:
        self.store.clear_baseline(self.dataset().fingerprint(), provider)

    # -- drift, history, prompts -----------------------------------------

    def drift_payload(self, provider: str) -> dict[str, Any]:
        history = self.store.pass_rate_history(
            dataset_fingerprint=self.dataset().fingerprint(),
            provider=provider,
            limit=max(30, self.settings.thresholds.drift_window * 3),
        )
        return detect_drift(history, self.settings).model_dump(mode="json")

    def case_history(self, case_id: str, limit: int = 30) -> list[dict[str, Any]]:
        return [
            {
                "run_id": row["run_id"],
                "started_at": row["started_at"],
                "prompt_version": row["prompt_version"],
                "passed": bool(row["passed"]),
                "predicted_category": row["predicted_category"],
                "summary_relevance": row["summary_relevance"],
                "error": row["error"],
            }
            for row in self.store.case_history(case_id, limit=limit)
        ]

    def prompts_payload(self) -> list[dict[str, Any]]:
        out = []
        for path in list_prompts():
            config = load_prompt(path)
            out.append(
                {
                    "file": path.name,
                    "version": config.version,
                    "fingerprint": config.fingerprint(),
                    "model": config.model,
                    "temperature": config.temperature,
                    "max_output_tokens": config.max_output_tokens,
                    "created_at": config.created_at.isoformat(),
                    "notes": config.notes,
                    "system_prompt": config.system_prompt,
                    "few_shot": [e.model_dump(mode="json") for e in config.few_shot],
                    "system_prompt_chars": len(config.system_prompt),
                }
            )
        return sorted(out, key=lambda p: p["created_at"])

    def overview(self, provider: str = "simulated") -> dict[str, Any]:
        runs = self.list_runs(limit=8, provider=provider)
        ds = self.dataset_payload()
        latest = runs[0] if runs else None
        comparison = (
            self.comparison_payload(latest["run_id"]) if latest else {"available": False}
        )
        return {
            "generated_at": utcnow().isoformat(),
            "dataset": {k: ds[k] for k in ("version", "fingerprint", "total", "warnings")},
            "prompts": len(self.prompts_payload()),
            "total_runs": len(self.store.list_runs(limit=500, provider=provider)),
            "latest_run": latest,
            "latest_comparison": comparison,
            "baseline": self.baseline(provider),
            "drift": self.drift_payload(provider),
            "thresholds": {
                "warn_pass_rate_drop": self.settings.thresholds.warn_pass_rate_drop,
                "critical_pass_rate_drop": self.settings.thresholds.critical_pass_rate_drop,
                "min_summary_relevance": self.settings.thresholds.min_summary_relevance,
                "drift_window": self.settings.thresholds.drift_window,
                "drift_floor_pass_rate": self.settings.thresholds.drift_floor_pass_rate,
            },
            "recent_runs": runs,
        }


def _bump(version: str) -> str:
    """Bump the patch component, tolerating non-semver version strings."""
    parts = version.split(".")
    if len(parts) == 3 and all(p.isdigit() for p in parts):
        return f"{parts[0]}.{parts[1]}.{int(parts[2]) + 1}"
    return f"{version}+1"


def enum_options() -> dict[str, list[str]]:
    return {
        "categories": [c.value for c in Category],
        "difficulties": [d.value for d in Difficulty],
    }
