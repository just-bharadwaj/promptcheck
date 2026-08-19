"""The output contract at the model boundary.

These tests encode a policy decision: a malformed response is an error, never
a default. Coercing unparseable output into `general` would make the eval
green while the feature is broken in production.
"""

from __future__ import annotations

import pytest

from mrd.feature import FeatureError, build_messages, classify_email, parse_classification
from mrd.models import Category, FewShotExample
from mrd.providers.simulated import SimulatedProvider


class TestParseClassification:
    def test_plain_json(self):
        result = parse_classification('{"category": "billing", "summary": "Charged twice."}')
        assert result.category is Category.BILLING
        assert result.summary == "Charged twice."

    def test_tolerates_a_fenced_code_block(self):
        raw = '```json\n{"category": "technical", "summary": "Export fails."}\n```'
        assert parse_classification(raw).category is Category.TECHNICAL

    def test_tolerates_capitalised_labels(self):
        assert parse_classification('{"category": "Billing", "summary": "x y"}').category is Category.BILLING

    def test_ignores_extra_keys_models_like_to_add(self):
        raw = '{"category": "account", "summary": "Locked out.", "confidence": 0.9}'
        assert parse_classification(raw).category is Category.ACCOUNT

    def test_strips_whitespace_from_summary(self):
        assert parse_classification('{"category":"general","summary":"  hi  "}').summary == "hi"

    @pytest.mark.parametrize(
        "raw",
        [
            "not json at all",
            "",
            '{"category": "billing"}',                 # missing summary
            '{"summary": "no category given"}',
            '{"category": "refunds", "summary": "x"}',  # not in the label space
            '["billing", "summary"]',                   # wrong shape
            '{"category": null, "summary": "x"}',
        ],
    )
    def test_malformed_output_is_an_error_not_a_default(self, raw):
        with pytest.raises(FeatureError):
            parse_classification(raw)


class TestBuildMessages:
    def test_system_prompt_comes_first(self, prompt):
        messages = build_messages("hello", prompt)
        assert messages[0]["role"] == "system"
        assert messages[0]["content"] == prompt.system_prompt

    def test_email_is_the_final_user_turn(self, prompt):
        messages = build_messages("my invoice is wrong", prompt)
        assert messages[-1] == {"role": "user", "content": "my invoice is wrong"}

    def test_few_shot_examples_become_real_turns(self, prompt):
        configured = prompt.model_copy(
            update={
                "few_shot": [
                    FewShotExample(
                        email="charged twice", category=Category.BILLING, summary="Duplicate charge."
                    )
                ]
            }
        )
        messages = build_messages("new email", configured)
        assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
        assert '"category": "billing"' in messages[2]["content"]


class TestClassifyEmail:
    async def test_returns_classification_and_telemetry(self, prompt):
        classification, response = await classify_email(
            "Our invoice was charged twice this month, please refund one.",
            prompt,
            SimulatedProvider(),
        )
        assert classification.category is Category.BILLING
        assert response.prompt_tokens > 0
        assert response.latency_ms > 0

    async def test_empty_email_is_rejected_before_a_call_is_made(self, prompt):
        with pytest.raises(FeatureError):
            await classify_email("   ", prompt, SimulatedProvider())
