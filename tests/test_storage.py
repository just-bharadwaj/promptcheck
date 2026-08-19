"""Persistence and — the part that bites — baseline selection."""

from __future__ import annotations

import pytest

from mrd.storage import RunStore
from tests.conftest import make_run


class TestRoundTrip:
    def test_save_and_load_preserves_everything(self, dataset, settings):
        store = RunStore(settings)
        run = make_run(dataset, run_id="run-1", failing={"case-03"})
        store.save(run)

        loaded = store.load("run-1")
        assert loaded.metadata.run_id == run.metadata.run_id
        assert loaded.summary.pass_rate == run.summary.pass_rate
        assert len(loaded.results) == len(run.results)
        assert not loaded.result_by_id()["case-03"].passed

    def test_json_artifact_is_written_alongside_the_index(self, dataset, settings):
        store = RunStore(settings)
        path = store.save(make_run(dataset, run_id="run-1"))
        assert path.exists() and path.suffix == ".json"

    def test_saving_twice_is_idempotent(self, dataset, settings):
        store = RunStore(settings)
        run = make_run(dataset, run_id="run-1")
        store.save(run)
        store.save(run)
        assert len(store.list_runs()) == 1

    def test_loading_an_unknown_run_raises(self, settings):
        with pytest.raises(FileNotFoundError):
            RunStore(settings).load("nope")


class TestListing:
    def test_newest_first(self, dataset, settings):
        store = RunStore(settings)
        store.save(make_run(dataset, run_id="old", started_offset_s=0))
        store.save(make_run(dataset, run_id="new", started_offset_s=60))
        assert [m.run_id for m, _ in store.list_runs()] == ["new", "old"]

    def test_filters_by_prompt_version(self, dataset, settings):
        store = RunStore(settings)
        store.save(make_run(dataset, run_id="a", prompt_version="v1"))
        store.save(make_run(dataset, run_id="b", prompt_version="v2"))
        rows = store.list_runs(prompt_version="v2")
        assert [m.run_id for m, _ in rows] == ["b"]

    def test_pass_rate_history_is_oldest_first(self, dataset, settings):
        store = RunStore(settings)
        store.save(make_run(dataset, run_id="a", started_offset_s=0))
        store.save(make_run(dataset, run_id="b", failing={"case-01"}, started_offset_s=60))
        history = store.pass_rate_history(
            dataset_fingerprint=dataset.fingerprint(), provider="simulated"
        )
        assert [run_id for run_id, _ in history] == ["a", "b"]
        assert history[1][1] < history[0][1]


class TestBaselineSelection:
    def test_pinned_baseline_wins(self, dataset, settings):
        store = RunStore(settings)
        store.save(make_run(dataset, run_id="good", prompt_fingerprint="fp-good", started_offset_s=0))
        store.save(make_run(dataset, run_id="mid", prompt_fingerprint="fp-mid", started_offset_s=30))
        store.set_baseline("good", note="deployed")

        candidate = make_run(
            dataset, run_id="cand", prompt_fingerprint="fp-cand", started_offset_s=60
        )
        store.save(candidate)
        assert store.find_baseline(candidate) == "good"

    def test_rerunning_a_bad_candidate_still_diffs_against_the_good_prompt(
        self, dataset, settings
    ):
        """The blind spot: without this, the second CI run reports green."""
        store = RunStore(settings)
        store.save(make_run(dataset, run_id="good", prompt_fingerprint="fp-good", started_offset_s=0))
        first = make_run(
            dataset,
            run_id="bad-1",
            prompt_fingerprint="fp-bad",
            failing={"case-01", "case-02"},
            started_offset_s=30,
        )
        store.save(first)
        second = make_run(
            dataset,
            run_id="bad-2",
            prompt_fingerprint="fp-bad",
            failing={"case-01", "case-02"},
            started_offset_s=60,
        )
        store.save(second)
        assert store.find_baseline(second) == "good"

    def test_falls_back_to_the_previous_run_when_no_other_prompt_exists(
        self, dataset, settings
    ):
        store = RunStore(settings)
        store.save(make_run(dataset, run_id="a", prompt_fingerprint="fp-x", started_offset_s=0))
        candidate = make_run(
            dataset, run_id="b", prompt_fingerprint="fp-x", started_offset_s=60
        )
        store.save(candidate)
        assert store.find_baseline(candidate) == "a"

    def test_never_compares_across_dataset_versions(self, dataset, settings):
        store = RunStore(settings)
        other = make_run(dataset, run_id="other", started_offset_s=0)
        other.metadata.dataset_fingerprint = "different-dataset"
        store.save(other)

        candidate = make_run(dataset, run_id="cand", started_offset_s=60)
        store.save(candidate)
        assert store.find_baseline(candidate) is None

    def test_never_compares_across_providers(self, dataset, settings):
        store = RunStore(settings)
        store.save(make_run(dataset, run_id="sim", provider="simulated", started_offset_s=0))
        candidate = make_run(dataset, run_id="real", provider="openai", started_offset_s=60)
        store.save(candidate)
        assert store.find_baseline(candidate) is None

    def test_first_run_has_no_baseline(self, dataset, settings):
        store = RunStore(settings)
        candidate = make_run(dataset, run_id="only")
        store.save(candidate)
        assert store.find_baseline(candidate) is None

    def test_baseline_can_be_cleared(self, dataset, settings):
        store = RunStore(settings)
        store.save(make_run(dataset, run_id="good"))
        store.set_baseline("good")
        assert store.get_baseline(dataset.fingerprint(), "simulated") == "good"
        store.clear_baseline(dataset.fingerprint(), "simulated")
        assert store.get_baseline(dataset.fingerprint(), "simulated") is None


class TestCaseHistory:
    def test_tracks_one_case_across_runs(self, dataset, settings):
        store = RunStore(settings)
        store.save(make_run(dataset, run_id="a", started_offset_s=0))
        store.save(make_run(dataset, run_id="b", failing={"case-01"}, started_offset_s=60))
        rows = store.case_history("case-01")
        assert [row["run_id"] for row in rows] == ["b", "a"]
        assert not rows[0]["passed"] and rows[1]["passed"]
