"""Run persistence: SQLite for queries, JSON for the record.

Two stores on purpose. The JSON file under `data/runs/` is the source of
truth — it is complete, diffable, and survives the database being deleted.
SQLite is a derived index that makes "last 20 runs" and "history of case
bil-006" fast without loading every run into memory.

Zero infrastructure by design: this has to run identically on a laptop and in
a GitHub Actions container with no services to provision.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .config import Settings
from .models import EvalRun, RunMetadata, RunSummary

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id                TEXT PRIMARY KEY,
    started_at            TEXT NOT NULL,
    finished_at           TEXT,
    prompt_version        TEXT NOT NULL,
    prompt_fingerprint    TEXT NOT NULL,
    model                 TEXT NOT NULL,
    judge_model           TEXT,
    dataset_version       TEXT NOT NULL,
    dataset_fingerprint   TEXT NOT NULL,
    provider              TEXT NOT NULL,
    git_sha               TEXT,
    git_branch            TEXT,
    labels                TEXT NOT NULL DEFAULT '{}',
    total                 INTEGER NOT NULL,
    passed                INTEGER NOT NULL,
    failed                INTEGER NOT NULL,
    errors                INTEGER NOT NULL,
    pass_rate             REAL NOT NULL,
    category_accuracy     REAL NOT NULL,
    mean_summary_relevance REAL NOT NULL,
    p50_latency_ms        REAL NOT NULL,
    p95_latency_ms        REAL NOT NULL,
    total_tokens          INTEGER NOT NULL,
    total_cost_usd        REAL NOT NULL,
    json_path             TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS case_results (
    run_id              TEXT NOT NULL,
    case_id             TEXT NOT NULL,
    difficulty          TEXT NOT NULL,
    expected_category   TEXT NOT NULL,
    predicted_category  TEXT,
    passed              INTEGER NOT NULL,
    category_exact      INTEGER NOT NULL,
    summary_relevance   INTEGER,
    latency_ms          REAL NOT NULL,
    total_tokens        INTEGER NOT NULL,
    error               TEXT,
    PRIMARY KEY (run_id, case_id),
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

-- The pinned "known good" reference per dataset+provider. Without this, a
-- candidate re-run compares against the previous *candidate* run and a real
-- regression reports green the second time CI runs. See find_baseline().
CREATE TABLE IF NOT EXISTS baselines (
    dataset_fingerprint TEXT NOT NULL,
    provider            TEXT NOT NULL,
    run_id              TEXT NOT NULL,
    pinned_at           TEXT NOT NULL,
    note                TEXT,
    PRIMARY KEY (dataset_fingerprint, provider),
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_runs_started    ON runs(started_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_dataset    ON runs(dataset_fingerprint);
CREATE INDEX IF NOT EXISTS idx_case_history    ON case_results(case_id, run_id);
"""


class RunStore:
    def __init__(self, settings: Settings) -> None:
        self.db_path = Path(settings.db_path)
        self.runs_dir = Path(settings.runs_dir)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            conn.executescript(SCHEMA)
            conn.commit()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    # -- writing ----------------------------------------------------------

    def save(self, run: EvalRun) -> Path:
        json_path = self.runs_dir / f"{run.metadata.run_id}.json"
        json_path.write_text(run.model_dump_json(indent=2))

        meta, summary = run.metadata, run.summary
        with closing(self._connect()) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO runs VALUES
                (:run_id, :started_at, :finished_at, :prompt_version,
                 :prompt_fingerprint, :model, :judge_model, :dataset_version,
                 :dataset_fingerprint, :provider, :git_sha, :git_branch, :labels,
                 :total, :passed, :failed, :errors, :pass_rate, :category_accuracy,
                 :mean_summary_relevance, :p50_latency_ms, :p95_latency_ms,
                 :total_tokens, :total_cost_usd, :json_path)
                """,
                {
                    "run_id": meta.run_id,
                    "started_at": meta.started_at.isoformat(),
                    "finished_at": meta.finished_at.isoformat() if meta.finished_at else None,
                    "prompt_version": meta.prompt_version,
                    "prompt_fingerprint": meta.prompt_fingerprint,
                    "model": meta.model,
                    "judge_model": meta.judge_model,
                    "dataset_version": meta.dataset_version,
                    "dataset_fingerprint": meta.dataset_fingerprint,
                    "provider": meta.provider,
                    "git_sha": meta.git_sha,
                    "git_branch": meta.git_branch,
                    "labels": json.dumps(meta.labels),
                    "total": summary.total,
                    "passed": summary.passed,
                    "failed": summary.failed,
                    "errors": summary.errors,
                    "pass_rate": summary.pass_rate,
                    "category_accuracy": summary.category_accuracy,
                    "mean_summary_relevance": summary.mean_summary_relevance,
                    "p50_latency_ms": summary.p50_latency_ms,
                    "p95_latency_ms": summary.p95_latency_ms,
                    "total_tokens": summary.total_tokens,
                    "total_cost_usd": summary.total_cost_usd,
                    "json_path": str(json_path),
                },
            )
            conn.executemany(
                """
                INSERT OR REPLACE INTO case_results VALUES
                (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        meta.run_id,
                        r.case_id,
                        r.difficulty.value,
                        r.expected_category.value,
                        r.predicted_category.value if r.predicted_category else None,
                        int(r.passed),
                        int(r.scores.category_exact),
                        r.scores.summary_relevance,
                        r.scores.latency_ms,
                        r.scores.total_tokens,
                        r.error,
                    )
                    for r in run.results
                ],
            )
            conn.commit()
        return json_path

    # -- reading ----------------------------------------------------------

    def load(self, run_id: str) -> EvalRun:
        path = self.runs_dir / f"{run_id}.json"
        if not path.exists():
            raise FileNotFoundError(f"no stored run {run_id!r} at {path}")
        return EvalRun.model_validate_json(path.read_text())

    def list_runs(
        self,
        *,
        limit: int = 20,
        dataset_fingerprint: str | None = None,
        prompt_version: str | None = None,
        provider: str | None = None,
    ) -> list[tuple[RunMetadata, RunSummary]]:
        clauses, params = [], []
        if dataset_fingerprint:
            clauses.append("dataset_fingerprint = ?")
            params.append(dataset_fingerprint)
        if prompt_version:
            clauses.append("prompt_version = ?")
            params.append(prompt_version)
        if provider:
            clauses.append("provider = ?")
            params.append(provider)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT * FROM runs {where} ORDER BY started_at DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        return [(_metadata(r), _summary(r)) for r in rows]

    def set_baseline(self, run_id: str, note: str | None = None) -> None:
        """Pin a run as the known-good reference for its dataset and provider."""
        run = self.load(run_id)
        with closing(self._connect()) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO baselines VALUES (?, ?, ?, ?, ?)",
                (
                    run.metadata.dataset_fingerprint,
                    run.metadata.provider,
                    run_id,
                    run.metadata.started_at.isoformat(),
                    note,
                ),
            )
            conn.commit()

    def get_baseline(self, dataset_fingerprint: str, provider: str) -> str | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT run_id FROM baselines WHERE dataset_fingerprint = ? AND provider = ?",
                (dataset_fingerprint, provider),
            ).fetchone()
        return row["run_id"] if row else None

    def clear_baseline(self, dataset_fingerprint: str, provider: str) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                "DELETE FROM baselines WHERE dataset_fingerprint = ? AND provider = ?",
                (dataset_fingerprint, provider),
            )
            conn.commit()

    def find_baseline(self, candidate: EvalRun) -> str | None:
        """The run this candidate should be diffed against.

        Resolution order:
          1. the pinned baseline, if one is set — this is the deployed prompt,
             and it is what a PR gate should be measured against;
          2. otherwise the most recent run using a *different* prompt
             fingerprint. Falling back to "the previous run" alone is a trap:
             re-run a broken candidate and it becomes its own baseline, the
             diff comes back empty, and CI reports green on a regression it
             already caught once;
          3. otherwise the most recent prior run at all (first-ever comparison).

        Every candidate is filtered to the same dataset fingerprint and
        provider. A delta across dataset versions is real and completely
        uninterpretable — it mixes a prompt regression with an eval-bar change.
        """
        meta = candidate.metadata
        pinned = self.get_baseline(meta.dataset_fingerprint, meta.provider)
        if pinned and pinned != meta.run_id:
            return pinned

        with closing(self._connect()) as conn:
            base_query = """
                SELECT run_id FROM runs
                WHERE dataset_fingerprint = ? AND provider = ?
                  AND run_id != ? AND started_at <= ?
                {extra}
                ORDER BY started_at DESC LIMIT 1
            """
            params = (
                meta.dataset_fingerprint,
                meta.provider,
                meta.run_id,
                meta.started_at.isoformat(),
            )
            row = conn.execute(
                base_query.format(extra="AND prompt_fingerprint != ?"),
                (*params, meta.prompt_fingerprint),
            ).fetchone()
            if row is None:
                row = conn.execute(base_query.format(extra=""), params).fetchone()
        return row["run_id"] if row else None

    def pass_rate_history(
        self, *, dataset_fingerprint: str, provider: str, limit: int = 30
    ) -> list[tuple[str, float]]:
        """(run_id, pass_rate) oldest to newest — the input to drift detection."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT run_id, pass_rate FROM runs
                WHERE dataset_fingerprint = ? AND provider = ?
                ORDER BY started_at DESC LIMIT ?
                """,
                (dataset_fingerprint, provider, limit),
            ).fetchall()
        return [(r["run_id"], r["pass_rate"]) for r in reversed(rows)]

    def case_history(self, case_id: str, limit: int = 20) -> list[sqlite3.Row]:
        """Every verdict for one case, newest first. Answers 'has this always been flaky?'"""
        with closing(self._connect()) as conn:
            return conn.execute(
                """
                SELECT c.*, r.started_at, r.prompt_version
                FROM case_results c JOIN runs r ON r.run_id = c.run_id
                WHERE c.case_id = ?
                ORDER BY r.started_at DESC LIMIT ?
                """,
                (case_id, limit),
            ).fetchall()


def _metadata(row: sqlite3.Row) -> RunMetadata:
    return RunMetadata(
        run_id=row["run_id"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        prompt_version=row["prompt_version"],
        prompt_fingerprint=row["prompt_fingerprint"],
        model=row["model"],
        judge_model=row["judge_model"],
        dataset_version=row["dataset_version"],
        dataset_fingerprint=row["dataset_fingerprint"],
        provider=row["provider"],
        git_sha=row["git_sha"],
        git_branch=row["git_branch"],
        labels=json.loads(row["labels"]),
    )


def _summary(row: sqlite3.Row) -> RunSummary:
    return RunSummary(
        total=row["total"],
        passed=row["passed"],
        failed=row["failed"],
        errors=row["errors"],
        pass_rate=row["pass_rate"],
        category_accuracy=row["category_accuracy"],
        mean_summary_relevance=row["mean_summary_relevance"],
        p50_latency_ms=row["p50_latency_ms"],
        p95_latency_ms=row["p95_latency_ms"],
        total_tokens=row["total_tokens"],
        total_cost_usd=row["total_cost_usd"],
    )
