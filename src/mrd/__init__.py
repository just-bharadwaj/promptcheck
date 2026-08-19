"""Regression detection for LLM-powered features.

CI/CD for model behaviour: run a versioned prompt against a hand-labelled
golden dataset, diff the results against the previous run, and block the merge
when quality drops.
"""

__version__ = "1.0.0"

from .models import (
    Category,
    Classification,
    ComparisonReport,
    DriftReport,
    EvalRun,
    GoldenDataset,
    PromptConfig,
    Status,
    TestCase,
)

__all__ = [
    "Category",
    "Classification",
    "ComparisonReport",
    "DriftReport",
    "EvalRun",
    "GoldenDataset",
    "PromptConfig",
    "Status",
    "TestCase",
    "__version__",
]
