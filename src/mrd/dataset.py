"""Golden dataset loading and validation.

The dataset is the eval's ceiling: no scoring sophistication rescues a
mislabelled case. `validate` runs in CI on every change to `data/golden/` so a
bad label is caught in review rather than three weeks later when someone asks
why the pass rate moved.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from pydantic import ValidationError

from .models import Category, Difficulty, GoldenDataset

DATASETS_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "golden"


class DatasetError(RuntimeError):
    pass


def load_dataset(path: Path | str) -> GoldenDataset:
    path = Path(path)
    if not path.exists():
        raise DatasetError(f"dataset not found: {path}")
    try:
        raw = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise DatasetError(f"{path}: invalid JSON: {exc}") from exc
    try:
        return GoldenDataset.model_validate(raw)
    except ValidationError as exc:
        raise DatasetError(f"{path}: {exc}") from exc


def latest_dataset(directory: Path | str = DATASETS_DIR) -> Path:
    directory = Path(directory)
    candidates = sorted(directory.glob("*.json"))
    if not candidates:
        raise DatasetError(f"no datasets found in {directory}")
    return candidates[-1]


def validate(dataset: GoldenDataset) -> list[str]:
    """Return human-readable warnings. Empty list means the dataset is healthy.

    These are lint rules, not correctness checks — a dataset can be valid and
    still be a bad measuring instrument.
    """
    warnings: list[str] = []

    by_category = Counter(c.expected_category for c in dataset.cases)
    for category in Category:
        count = by_category.get(category, 0)
        if count == 0:
            warnings.append(f"category '{category.value}' has no cases at all")
        elif count < 5:
            warnings.append(
                f"category '{category.value}' has only {count} cases; a single "
                f"flip moves its accuracy by {100 / count:.0f} points"
            )

    by_difficulty = Counter(c.expected_difficulty for c in dataset.cases)
    hard = by_difficulty.get(Difficulty.HARD, 0) + by_difficulty.get(
        Difficulty.ADVERSARIAL, 0
    )
    if dataset.cases and hard / len(dataset.cases) < 0.15:
        warnings.append(
            f"only {hard}/{len(dataset.cases)} cases are hard or adversarial; "
            "an eval made of easy cases stays green through real regressions"
        )

    for case in dataset.cases:
        if not case.notes.strip():
            warnings.append(f"{case.id}: empty notes — why is this case in the set?")
        if len(case.ideal_summary.split()) < 5:
            warnings.append(
                f"{case.id}: ideal_summary is {len(case.ideal_summary.split())} "
                "words; too terse to judge a candidate against"
            )
        if case.expected_category in case.acceptable_categories:
            warnings.append(
                f"{case.id}: expected_category is repeated in acceptable_categories"
            )
        if len(case.input.strip()) < 2:
            warnings.append(f"{case.id}: input is effectively empty")

    duplicates = [
        text
        for text, count in Counter(c.input.strip().lower() for c in dataset.cases).items()
        if count > 1
    ]
    for text in duplicates:
        warnings.append(f"duplicate input text: {text[:60]!r}")

    return warnings


def describe(dataset: GoldenDataset) -> str:
    by_category = Counter(c.expected_category.value for c in dataset.cases)
    by_difficulty = Counter(c.expected_difficulty.value for c in dataset.cases)
    ambiguous = sum(1 for c in dataset.cases if c.acceptable_categories)
    lines = [
        f"dataset v{dataset.version} ({dataset.fingerprint()}) — {len(dataset.cases)} cases",
        "  by category:   "
        + ", ".join(f"{k}={v}" for k, v in sorted(by_category.items())),
        "  by difficulty: "
        + ", ".join(f"{k}={v}" for k, v in sorted(by_difficulty.items())),
        f"  cases with an accepted second label: {ambiguous}",
    ]
    return "\n".join(lines)
