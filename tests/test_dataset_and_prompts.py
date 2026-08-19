"""The real golden dataset and the real prompt files.

These run against the checked-in artifacts, not fixtures. A mislabelled case
or a broken prompt file is caught in review here, which is the only place it
is cheap to catch.
"""

from __future__ import annotations

import pytest

from mrd.config import load_settings
from mrd.dataset import DatasetError, describe, latest_dataset, load_dataset, validate
from mrd.models import Category, Difficulty, GoldenDataset, PromptConfig, utcnow
from mrd.prompts import PromptLoadError, latest_prompt, list_prompts, load_prompt
from mrd.providers.simulated import PromptBehaviour


@pytest.fixture(scope="module")
def golden() -> GoldenDataset:
    return load_dataset(latest_dataset())


class TestGoldenDataset:
    def test_is_big_enough_to_measure_anything(self, golden):
        assert 50 <= len(golden.cases) <= 200

    def test_passes_its_own_lint(self, golden):
        assert validate(golden) == []

    def test_every_category_is_represented(self, golden):
        covered = {c.expected_category for c in golden.cases}
        assert covered == set(Category)

    def test_a_meaningful_share_is_hard(self, golden):
        """An eval made of easy cases stays green through real regressions."""
        hard = [
            c for c in golden.cases
            if c.expected_difficulty in (Difficulty.HARD, Difficulty.ADVERSARIAL)
        ]
        assert len(hard) / len(golden.cases) >= 0.25

    def test_includes_the_edge_cases_the_spec_calls_for(self, golden):
        text = " ".join(c.input.lower() for c in golden.cases)
        adversarial = [c for c in golden.cases if c.expected_difficulty is Difficulty.ADVERSARIAL]
        assert len(adversarial) >= 5
        assert any(len(c.input.split()) <= 3 for c in golden.cases), "terse message"
        assert "bonjour" in text or "hola" in text, "non-English message"
        assert any("typo" in c.notes.lower() for c in adversarial)
        assert any("sarcas" in c.notes.lower() for c in golden.cases)

    def test_ambiguous_cases_declare_their_second_label(self, golden):
        ambiguous = [c for c in golden.cases if c.acceptable_categories]
        assert len(ambiguous) >= 5
        for case in ambiguous:
            assert case.expected_category not in case.acceptable_categories

    def test_every_case_justifies_its_existence(self, golden):
        for case in golden.cases:
            assert len(case.notes.split()) >= 5, f"{case.id} has no real rationale"

    def test_fingerprint_is_stable_and_content_sensitive(self, golden):
        before = golden.fingerprint()
        assert before == load_dataset(latest_dataset()).fingerprint()
        golden.cases[0].ideal_summary += " Changed."
        assert golden.fingerprint() != before

    def test_rejects_duplicate_ids(self):
        with pytest.raises(ValueError, match="duplicate"):
            GoldenDataset(
                version="x", created_at=utcnow(), description="d",
                cases=[_case("dup"), _case("dup")],
            )

    def test_rejects_an_empty_dataset(self):
        with pytest.raises(ValueError):
            GoldenDataset(version="x", created_at=utcnow(), description="d", cases=[])

    def test_missing_file(self, tmp_path):
        with pytest.raises(DatasetError):
            load_dataset(tmp_path / "nope.json")

    def test_malformed_json(self, tmp_path):
        path = tmp_path / "bad.json"
        path.write_text("{not json")
        with pytest.raises(DatasetError):
            load_dataset(path)

    def test_describe_is_human_readable(self, golden):
        text = describe(golden)
        assert "by category" in text and "by difficulty" in text


class TestDatasetLint:
    def test_flags_a_thin_category(self, golden):
        trimmed = GoldenDataset(
            version=golden.version, created_at=golden.created_at,
            description=golden.description,
            cases=[c for c in golden.cases if c.expected_category is not Category.ACCOUNT][:30]
            + [c for c in golden.cases if c.expected_category is Category.ACCOUNT][:2],
        )
        assert any("only 2 cases" in w for w in validate(trimmed))

    def test_flags_an_all_easy_dataset(self):
        cases = [_case(f"c{i}", difficulty=Difficulty.EASY) for i in range(10)]
        dataset = GoldenDataset(version="x", created_at=utcnow(), description="d", cases=cases)
        assert any("easy" in w for w in validate(dataset))

    def test_flags_a_terse_reference_summary(self):
        case = _case("c1")
        case.ideal_summary = "Too short."
        dataset = GoldenDataset(version="x", created_at=utcnow(), description="d", cases=[case])
        assert any("too terse" in w for w in validate(dataset))


class TestPromptFiles:
    def test_all_checked_in_prompts_load(self):
        paths = list_prompts()
        assert len(paths) >= 3
        for path in paths:
            assert load_prompt(path).version

    def test_latest_is_the_newest_by_created_at(self):
        assert latest_prompt().version == "v2.0.0"

    def test_fingerprints_are_distinct_across_versions(self):
        fingerprints = {load_prompt(p).fingerprint() for p in list_prompts()}
        assert len(fingerprints) == len(list_prompts())

    def test_fingerprint_ignores_cosmetic_metadata(self):
        original = load_prompt(list_prompts()[0])
        renamed = original.model_copy(update={"notes": "totally different note"})
        assert renamed.fingerprint() == original.fingerprint()

    def test_fingerprint_tracks_the_system_prompt(self):
        original = load_prompt(list_prompts()[0])
        edited = original.model_copy(
            update={"system_prompt": original.system_prompt + "\nExtra rule."}
        )
        assert edited.fingerprint() != original.fingerprint()

    def test_rejects_an_empty_system_prompt(self):
        with pytest.raises(ValueError):
            PromptConfig(version="v", created_at=utcnow(), system_prompt="   ")

    def test_missing_file(self, tmp_path):
        with pytest.raises(PromptLoadError):
            load_prompt(tmp_path / "nope.yaml")

    def test_invalid_yaml(self, tmp_path):
        path = tmp_path / "bad.yaml"
        path.write_text("version: [unclosed")
        with pytest.raises(PromptLoadError):
            load_prompt(path)


class TestPromptVersionsDifferAsIntended:
    """The three prompt files encode a deliberate progression."""

    def _behaviour(self, name: str) -> PromptBehaviour:
        path = next(p for p in list_prompts() if p.name == name)
        return PromptBehaviour.read(load_prompt(path).system_prompt)

    def test_v1_1_hardens_the_edge_cases_v1_missed(self):
        v1 = self._behaviour("classifier.v1.yaml")
        v11 = self._behaviour("classifier.v1.1.yaml")
        assert not v1.handles_sarcasm and v11.handles_sarcasm
        assert not v1.handles_terse and v11.handles_terse
        assert not v1.handles_multilingual and v11.handles_multilingual

    def test_v2_drops_guidance_and_caps_summaries(self):
        v11 = self._behaviour("classifier.v1.1.yaml")
        v2 = self._behaviour("classifier.v2.yaml")
        assert v11.word_cap is None and v2.word_cap == 8
        assert v11.handles_ambiguity and not v2.handles_ambiguity


class TestConfigLoading:
    def test_checked_in_config_loads(self):
        settings = load_settings()
        assert settings.thresholds.critical_pass_rate_drop == 8.0
        assert settings.thresholds.warn_pass_rate_drop == 3.0
        assert "gpt-4o-mini" in settings.pricing

    def test_missing_file_falls_back_to_defaults(self, tmp_path):
        settings = load_settings(tmp_path / "absent.yaml")
        assert settings.thresholds.min_summary_relevance == 3

    def test_a_typo_in_a_threshold_key_is_an_error_not_a_silent_default(self, tmp_path):
        path = tmp_path / "t.yaml"
        path.write_text("thresholds:\n  critical_pass_rate_dropp: 8.0\n")
        with pytest.raises(ValueError, match="unknown threshold keys"):
            load_settings(path)

    def test_secrets_come_only_from_the_environment(self, monkeypatch, tmp_path):
        path = tmp_path / "t.yaml"
        path.write_text("thresholds:\n  warn_pass_rate_drop: 1.0\n")
        monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
        assert load_settings(path).slack_webhook_url is None
        monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://hooks.example/x")
        assert load_settings(path).slack_webhook_url == "https://hooks.example/x"


def _case(case_id: str, difficulty: Difficulty = Difficulty.MEDIUM):
    from mrd.models import TestCase

    return TestCase(
        id=case_id,
        input="A customer email that says something specific about an invoice.",
        expected_category=Category.BILLING,
        ideal_summary="Customer asks about a specific invoice problem they hit.",
        expected_difficulty=difficulty,
        notes="Fixture case written for this unit test only.",
    )
