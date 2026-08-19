#!/usr/bin/env python3
"""Seed a synthetic run history so slow-drift detection can be demonstrated.

Drift only means anything across a dozen-plus runs, and a fresh clone has one.
This fabricates that history: it takes a real eval run as a template and walks
its pass rate down by roughly 0.8 points per run.

The point of the shape is that **no single run crosses the 3-point per-run
warning threshold**, so the pairwise diff stays green the whole way down while
the 7-run average loses five points. That is the failure mode drift detection
exists for, and it cannot be shown with two runs.

Every seeded run is stamped `labels={"synthetic": "drift-demo"}` and is
identifiable in `mrd runs`. This is demo scaffolding, not measurement — never
seed into a store whose numbers anyone is reading.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from mrd.config import load_settings  # noqa: E402
from mrd.dataset import latest_dataset, load_dataset  # noqa: E402
from mrd.models import EvalRun, RunMetadata  # noqa: E402
from mrd.prompts import load_prompt  # noqa: E402
from mrd.providers import build_provider  # noqa: E402
from mrd.runner import run_eval  # noqa: E402
from mrd.scoring import summarise  # noqa: E402
from mrd.storage import RunStore  # noqa: E402

PROMPTS = Path(__file__).resolve().parent.parent / "prompts"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=14, help="how many runs to seed")
    parser.add_argument("--decay-every", type=int, default=2,
                        help="fail one more case every N runs (~0.8 pp/run at N=2)")
    parser.add_argument("--prompt", default=str(PROMPTS / "classifier.v1.1.yaml"))
    parser.add_argument("--reset", action="store_true",
                        help="delete every stored run first")
    args = parser.parse_args()

    settings = load_settings()
    store = RunStore(settings)

    if args.reset:
        for path in Path(settings.runs_dir).glob("*.json"):
            path.unlink()
        Path(settings.db_path).unlink(missing_ok=True)
        store = RunStore(settings)
        print("cleared existing runs")

    dataset = load_dataset(latest_dataset())
    prompt = load_prompt(args.prompt)
    provider = build_provider("simulated", settings)

    template = asyncio.run(
        run_eval(
            dataset=dataset,
            prompt=prompt,
            provider=provider,
            settings=settings,
            labels={"synthetic": "drift-demo"},
        )
    )

    passing = [r.case_id for r in template.results if r.passed]
    base_time = template.metadata.started_at - timedelta(days=args.runs)

    for index in range(args.runs):
        degrade = index // args.decay_every
        run = _degraded_copy(
            template,
            dataset,
            fail_case_ids=set(passing[:degrade]),
            run_id=f"seed-{index:02d}-{template.metadata.prompt_fingerprint[:6]}",
            started_at=base_time + timedelta(days=index),
        )
        store.save(run)
        print(
            f"  seeded {run.metadata.run_id}  pass rate {run.summary.pass_rate:5.1f}%  "
            f"({run.metadata.started_at:%Y-%m-%d})"
        )

    print(
        f"\n{args.runs} synthetic runs seeded. Inspect with:\n"
        "  mrd drift --provider simulated\n"
        "  mrd runs --limit 20"
    )
    return 0


def _degraded_copy(
    template: EvalRun,
    dataset,
    *,
    fail_case_ids: set[str],
    run_id: str,
    started_at,
) -> EvalRun:
    """Copy a run with the named cases forced to fail."""
    results = []
    for result in template.results:
        copy = result.model_copy(deep=True)
        if copy.case_id in fail_case_ids:
            copy.passed = False
            copy.scores.summary_relevance = 2
            copy.scores.category_exact = False
        results.append(copy)

    metadata = RunMetadata(
        **{
            **template.metadata.model_dump(),
            "run_id": run_id,
            "started_at": started_at,
            "finished_at": started_at + timedelta(seconds=9),
            "labels": {"synthetic": "drift-demo"},
        }
    )
    return EvalRun(metadata=metadata, summary=summarise(results, dataset), results=results)


if __name__ == "__main__":
    raise SystemExit(main())
