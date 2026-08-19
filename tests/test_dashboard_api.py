"""The dashboard API.

Every test runs against a scratch copy of the dataset and an empty run store,
so the suite can exercise the write endpoints without touching the real golden
dataset.
"""

from __future__ import annotations

import shutil
import time

import pytest

pytest.importorskip("fastapi", reason="dashboard extras not installed")

from fastapi.testclient import TestClient  # noqa: E402

from mrd.config import Settings, Thresholds  # noqa: E402
from mrd.dashboard import create_app  # noqa: E402
from mrd.dataset import latest_dataset  # noqa: E402

VALID_CASE = {
    "id": "tec-900",
    "input": "The bulk import silently drops rows whose date column is empty.",
    "expected_category": "technical",
    "ideal_summary": "Customer reports bulk import silently drops rows with an empty date column.",
    "expected_difficulty": "medium",
    "notes": "Covers silent data loss, which no other case in the set exercises.",
}


@pytest.fixture
def client(tmp_path):
    dataset_path = tmp_path / "golden.json"
    shutil.copy(latest_dataset(), dataset_path)
    settings = Settings(
        thresholds=Thresholds(),
        db_path=tmp_path / "runs.db",
        runs_dir=tmp_path / "runs",
        reports_dir=tmp_path / "out",
    )
    with TestClient(create_app(settings, dataset_path)) as test_client:
        yield test_client


def fingerprint(client) -> str:
    return client.get("/api/dataset").json()["fingerprint"]


class TestReadEndpoints:
    @pytest.mark.parametrize(
        "path",
        ["/api/health", "/api/options", "/api/overview", "/api/thresholds", "/api/runs",
         "/api/prompts", "/api/drift", "/api/dataset", "/api/baseline", "/api/jobs"],
    )
    def test_returns_json(self, client, path):
        assert client.get(path).status_code == 200

    def test_dataset_reports_composition_and_lint(self, client):
        body = client.get("/api/dataset").json()
        assert body["total"] == 64
        assert set(body["by_category"]) == {"billing", "technical", "account", "general"}
        assert body["warnings"] == []
        assert len(body["cases"]) == 64

    def test_overview_with_no_runs(self, client):
        body = client.get("/api/overview").json()
        assert body["total_runs"] == 0
        assert body["latest_run"] is None
        assert body["baseline"] is None

    def test_unknown_run_is_404(self, client):
        assert client.get("/api/runs/nope").status_code == 404

    def test_unknown_job_is_404(self, client):
        assert client.get("/api/jobs/nope").status_code == 404

    def test_spa_route_serves_the_shell(self, client):
        assert client.get("/runs").status_code == 200
        assert client.get("/api/does-not-exist").status_code == 404


class TestDatasetWrites:
    def test_create_bumps_the_version_and_fingerprint(self, client):
        before = client.get("/api/dataset").json()
        response = client.post(
            "/api/dataset/cases", json={**VALID_CASE, "expected_fingerprint": before["fingerprint"]}
        )
        assert response.status_code == 201
        body = response.json()
        assert body["action"] == "created"
        assert body["version"] == {"from": "1.0.0", "to": "1.0.1"}
        assert body["fingerprint"]["from"] != body["fingerprint"]["to"]
        assert client.get("/api/dataset").json()["total"] == before["total"] + 1

    def test_duplicate_id_is_rejected(self, client):
        """A create that silently overwrote a case would move the eval bar unreviewed."""
        client.post("/api/dataset/cases", json={**VALID_CASE, "expected_fingerprint": fingerprint(client)})
        response = client.post(
            "/api/dataset/cases", json={**VALID_CASE, "expected_fingerprint": fingerprint(client)}
        )
        assert response.status_code == 409
        assert "already exists" in response.json()["detail"]

    def test_stale_fingerprint_is_rejected(self, client):
        stale = fingerprint(client)
        client.post("/api/dataset/cases", json={**VALID_CASE, "expected_fingerprint": stale})
        response = client.post(
            "/api/dataset/cases", json={**VALID_CASE, "id": "tec-901", "expected_fingerprint": stale}
        )
        assert response.status_code == 409
        assert "Reload" in response.json()["detail"]

    def test_write_without_a_fingerprint_is_allowed(self, client):
        """Scripted callers that have not read the dataset can still append."""
        assert client.post("/api/dataset/cases", json=VALID_CASE).status_code == 201

    def test_update_existing(self, client):
        client.post("/api/dataset/cases", json={**VALID_CASE, "expected_fingerprint": fingerprint(client)})
        response = client.put(
            "/api/dataset/cases/tec-900",
            json={**VALID_CASE, "notes": "Rewritten note that is comfortably long enough.",
                  "expected_fingerprint": fingerprint(client)},
        )
        assert response.status_code == 200
        assert response.json()["action"] == "updated"
        case = next(c for c in client.get("/api/dataset").json()["cases"] if c["id"] == "tec-900")
        assert case["notes"].startswith("Rewritten")

    def test_update_missing_is_404(self, client):
        assert client.put("/api/dataset/cases/nope-1", json={**VALID_CASE, "id": "nope-1"}).status_code == 404

    def test_delete(self, client):
        client.post("/api/dataset/cases", json={**VALID_CASE, "expected_fingerprint": fingerprint(client)})
        response = client.delete(f"/api/dataset/cases/tec-900?expected_fingerprint={fingerprint(client)}")
        assert response.status_code == 200
        assert client.get("/api/dataset").json()["total"] == 64

    def test_delete_missing_is_404(self, client):
        assert client.delete("/api/dataset/cases/nope-1").status_code == 404

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("id", "BAD ID"),          # uppercase and a space
            ("id", "x"),               # too short
            ("expected_category", "refunds"),
            ("expected_difficulty", "impossible"),
            ("notes", ""),
            ("input", ""),
            ("ideal_summary", ""),
        ],
    )
    def test_invalid_payloads_are_rejected(self, client, field, value):
        assert client.post("/api/dataset/cases", json={**VALID_CASE, field: value}).status_code == 422

    def test_lint_warnings_surface_after_a_bad_edit(self, client):
        response = client.post(
            "/api/dataset/cases",
            json={**VALID_CASE, "id": "tec-902", "ideal_summary": "Too short here."},
        )
        assert response.status_code == 201
        assert any("too terse" in w for w in response.json()["warnings"])


class TestJobs:
    def test_full_lifecycle(self, client):
        response = client.post(
            "/api/jobs", json={"prompt_file": "classifier.v1.1.yaml", "provider": "simulated"}
        )
        assert response.status_code == 202
        job_id = response.json()["id"]

        for _ in range(120):
            job = client.get(f"/api/jobs/{job_id}").json()
            if job["state"] in ("done", "failed", "cancelled"):
                break
            time.sleep(0.1)

        assert job["state"] == "done", job["log"]
        assert job["completed"] == job["total"] == 64
        assert client.get(f"/api/runs/{job['run_id']}").status_code == 200

    def test_rejects_a_prompt_outside_the_prompts_directory(self, client):
        response = client.post(
            "/api/jobs", json={"prompt_file": "../../../etc/passwd", "provider": "simulated"}
        )
        assert response.status_code == 400

    def test_rejects_an_unknown_prompt(self, client):
        assert client.post(
            "/api/jobs", json={"prompt_file": "nope.yaml", "provider": "simulated"}
        ).status_code == 400

    def test_openai_without_a_key_is_rejected(self, client, monkeypatch):
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        response = client.post(
            "/api/jobs", json={"prompt_file": "classifier.v1.1.yaml", "provider": "openai"}
        )
        assert response.status_code == 400
        assert "OPENAI_API_KEY" in response.json()["detail"]

    def test_unknown_provider_is_rejected(self, client):
        assert client.post(
            "/api/jobs", json={"prompt_file": "classifier.v1.1.yaml", "provider": "hypnotoad"}
        ).status_code == 422


class TestBaseline:
    def _run(self, client, prompt="classifier.v1.1.yaml"):
        job_id = client.post(
            "/api/jobs", json={"prompt_file": prompt, "provider": "simulated"}
        ).json()["id"]
        for _ in range(120):
            job = client.get(f"/api/jobs/{job_id}").json()
            if job["state"] in ("done", "failed"):
                return job
            time.sleep(0.1)
        raise AssertionError("job never finished")

    def test_pin_and_clear(self, client):
        run_id = self._run(client)["run_id"]
        assert client.put("/api/baseline", json={"run_id": run_id}).status_code == 200
        assert client.get("/api/baseline").json()["baseline"]["run_id"] == run_id
        assert client.delete("/api/baseline").status_code == 200
        assert client.get("/api/baseline").json()["baseline"] is None

    def test_pinning_an_unknown_run_is_404(self, client):
        assert client.put("/api/baseline", json={"run_id": "nope"}).status_code == 404

    def test_comparison_uses_the_pinned_baseline(self, client):
        good = self._run(client, "classifier.v1.1.yaml")["run_id"]
        client.put("/api/baseline", json={"run_id": good})
        bad = self._run(client, "classifier.v2.yaml")["run_id"]

        comparison = client.get(f"/api/runs/{bad}/comparison").json()
        assert comparison["available"] is True
        assert comparison["baseline_run_id"] == good
        assert comparison["status"] == "fail"
        assert len(comparison["regressions"]) > 10

    def test_rerunning_the_bad_prompt_still_fails(self, client):
        """The blind spot: without a pinned baseline the second run reports green."""
        good = self._run(client, "classifier.v1.1.yaml")["run_id"]
        client.put("/api/baseline", json={"run_id": good})
        self._run(client, "classifier.v2.yaml")
        second = self._run(client, "classifier.v2.yaml")["run_id"]
        assert client.get(f"/api/runs/{second}/comparison").json()["status"] == "fail"
