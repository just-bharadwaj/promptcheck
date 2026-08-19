"""Loading and validating versioned prompt files.

`prompts/*.yaml` is the artifact CI runs against. Treating it as typed,
validated input — not as a string someone pasted — is what makes "which prompt
version caused this?" answerable.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

from .models import PromptConfig

PROMPTS_DIR = Path(__file__).resolve().parent.parent.parent / "prompts"


class PromptLoadError(RuntimeError):
    pass


def load_prompt(path: Path | str) -> PromptConfig:
    path = Path(path)
    if not path.exists():
        raise PromptLoadError(f"prompt file not found: {path}")
    try:
        raw = yaml.safe_load(path.read_text())
    except yaml.YAMLError as exc:
        raise PromptLoadError(f"{path}: invalid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise PromptLoadError(f"{path}: expected a mapping at the top level")
    try:
        return PromptConfig.model_validate(raw)
    except ValidationError as exc:
        raise PromptLoadError(f"{path}: {exc}") from exc


def list_prompts(directory: Path | str = PROMPTS_DIR) -> list[Path]:
    directory = Path(directory)
    if not directory.exists():
        return []
    return sorted(p for p in directory.glob("*.yaml") if not p.name.startswith("_"))


def latest_prompt(directory: Path | str = PROMPTS_DIR) -> PromptConfig:
    """Newest classifier prompt by `created_at` — what CI runs by default."""
    configs = [
        load_prompt(p) for p in list_prompts(directory) if "judge" not in p.name
    ]
    if not configs:
        raise PromptLoadError(f"no classifier prompts found in {directory}")
    return max(configs, key=lambda c: c.created_at)
