#!/usr/bin/env python3
"""Build the static GitHub Pages site.

GitHub Pages serves files, not processes, so the dashboard cannot run there.
Instead this produces a faithful read-only copy: the real UI, the real
rendering code, and JSON snapshots dumped from the real API through the real
FastAPI app. Nothing is hand-written or mocked — if an endpoint changes shape,
this build changes with it.

Everything is generated from a scratch store, so the published demo never
depends on whatever happens to be in a developer's local database.

    python scripts/build_pages.py [--out build]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from mrd.compare import compare_runs                      # noqa: E402
from mrd.config import load_settings                      # noqa: E402
from mrd.dashboard import create_app                      # noqa: E402
from mrd.dataset import latest_dataset, load_dataset      # noqa: E402
from mrd.drift import detect_drift                        # noqa: E402
from mrd.models import EvalRun, RunMetadata               # noqa: E402
from mrd.prompts import load_prompt                       # noqa: E402
from mrd.providers import build_provider                  # noqa: E402
from mrd.report import render_report, write_report        # noqa: E402
from mrd.runner import run_eval                           # noqa: E402
from mrd.scoring import summarise                         # noqa: E402
from mrd.storage import RunStore                          # noqa: E402

DASHBOARD_STATIC = ROOT / "src" / "mrd" / "dashboard" / "static"
REPO_URL = "https://github.com/just-bharadwaj/promptcheck"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="build")
    args = parser.parse_args()

    out = (ROOT / args.out).resolve()
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    work = out / ".work"
    settings = load_settings()
    settings.db_path = work / "runs.db"
    settings.runs_dir = work / "runs"
    settings.reports_dir = work / "out"

    dataset = load_dataset(latest_dataset())
    store = RunStore(settings)

    print("1/6  seeding history so drift detection has something to detect")
    seed_history(store, settings, dataset)

    print("2/6  running the three evaluations and reporting each in turn")
    # Each report is rendered immediately after its run, against whatever the
    # baseline was at that moment. Rendering them all at the end instead would
    # diff the first run against a prompt that had not been written yet.
    reports_dir = out / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for name in ("classifier.v1.yaml", "classifier.v1.1.yaml", "classifier.v2.yaml"):
        run = evaluate(ROOT / "prompts" / name, dataset, settings)
        store.save(run)
        rows.append(build_report(run, store, dataset, settings, reports_dir))
        print(f"       {run.metadata.prompt_version:9} {run.summary.pass_rate:5.1f}%")
        if run.metadata.prompt_version == "v1.1.0":
            store.set_baseline(run.metadata.run_id, note="v1.1.0 promoted to production")

    print("3/6  writing the report index")
    (reports_dir / "index.html").write_text(reports_index(rows))

    print("4/6  snapshotting the API")
    dump_api(settings, out / "dashboard" / "api")

    print("5/6  copying the console")
    copy_dashboard(out / "dashboard")

    print("6/6  assembling the landing page")
    assemble(out)

    shutil.rmtree(work, ignore_errors=True)
    files = sum(1 for _ in out.rglob("*") if _.is_file())
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file()) / 1_048_576
    print(f"\nbuilt {files} files ({size:.1f} MB) into {out}")
    return 0


def evaluate(prompt_path: Path, dataset, settings) -> EvalRun:
    prompt = load_prompt(prompt_path)
    provider = build_provider("simulated", settings)

    async def go():
        try:
            return await run_eval(
                dataset=dataset, prompt=prompt, provider=provider,
                settings=settings, labels={"source": "pages-build"},
            )
        finally:
            await provider.aclose()

    return asyncio.run(go())


def seed_history(store: RunStore, settings, dataset) -> None:
    """Fourteen runs declining under the per-run threshold the whole way down."""
    template = evaluate(ROOT / "prompts" / "classifier.v1.1.yaml", dataset, settings)
    passing = [r.case_id for r in template.results if r.passed]
    base = template.metadata.started_at - timedelta(days=20)

    for index in range(14):
        results = []
        for result in template.results:
            copy = result.model_copy(deep=True)
            if copy.case_id in set(passing[: index // 2]):
                copy.passed = False
                copy.scores.summary_relevance = 2
                copy.scores.category_exact = False
            results.append(copy)
        started = base + timedelta(days=index)
        metadata = RunMetadata(**{
            **template.metadata.model_dump(),
            "run_id": f"seed-{index:02d}",
            "started_at": started,
            "finished_at": started + timedelta(seconds=9),
            "labels": {"synthetic": "drift-demo"},
        })
        store.save(EvalRun(metadata=metadata, summary=summarise(results, dataset), results=results))


def build_report(run, store, dataset, settings, reports_dir: Path):
    baseline_id = store.find_baseline(run)
    comparison = (
        compare_runs(store.load(baseline_id), run, dataset, settings) if baseline_id else None
    )
    drift = detect_drift(
        store.pass_rate_history(
            dataset_fingerprint=run.metadata.dataset_fingerprint, provider="simulated"
        ),
        settings,
    )
    name = f"{run.metadata.prompt_version}.html"
    write_report(
        reports_dir / name,
        render_report(run=run, comparison=comparison, drift=drift, dataset=dataset),
    )
    return run, comparison, name


async def asgi_get(app, url: str) -> tuple[int, bytes]:
    """Call the app over raw ASGI.

    Deliberately not starlette's TestClient: that pulls an HTTP client library
    in as a build dependency for a script that never touches a socket. Going
    through ASGI directly still exercises the real routing, validation and
    serialisation, so the snapshots stay byte-identical to what the server
    would return.
    """
    path, _, query = url.partition("?")
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.1"},
        "http_version": "1.1", "method": "GET", "scheme": "http",
        "path": path, "raw_path": url.encode(), "query_string": query.encode(),
        "root_path": "", "headers": [(b"host", b"build")],
        "client": ("127.0.0.1", 0), "server": ("build", 80),
    }
    body, status = bytearray(), 500

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]
        elif message["type"] == "http.response.body":
            body.extend(message.get("body", b""))

    await app(scope, receive, send)
    return status, bytes(body)


def dump_api(settings, api_dir: Path) -> None:
    app = create_app(settings, Path(latest_dataset()))
    api_dir.mkdir(parents=True, exist_ok=True)
    (api_dir / "runs").mkdir(exist_ok=True)
    (api_dir / "cases").mkdir(exist_ok=True)

    async def run() -> None:
        async def grab(url: str, path: Path) -> dict:
            status, raw = await asgi_get(app, url)
            if status != 200:
                raise RuntimeError(f"{url} returned {status}: {raw[:200]!r}")
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.loads(raw)
            path.write_text(json.dumps(payload, indent=1))
            return payload

        for url, name in [
            ("/api/health", "health"), ("/api/options", "options"),
            ("/api/overview", "overview"), ("/api/thresholds", "thresholds"),
            ("/api/prompts", "prompts"), ("/api/drift", "drift"),
            ("/api/baseline", "baseline"), ("/api/jobs", "jobs"),
        ]:
            await grab(url, api_dir / f"{name}.json")

        runs = (await grab("/api/runs?limit=200", api_dir / "runs.json"))["runs"]
        for row in runs:
            run_id = row["run_id"]
            await grab(f"/api/runs/{run_id}", api_dir / "runs" / f"{run_id}.json")
            await grab(f"/api/runs/{run_id}/comparison",
                       api_dir / "runs" / f"{run_id}.comparison.json")

        dataset = await grab("/api/dataset", api_dir / "dataset.json")
        for case in dataset["cases"]:
            await grab(f"/api/cases/{case['id']}/history",
                       api_dir / "cases" / f"{case['id']}.json")

    asyncio.run(run())
    (api_dir.parent.parent / "openapi.json").write_text(json.dumps(app.openapi(), indent=1))


def copy_dashboard(dashboard_dir: Path) -> None:
    assets = dashboard_dir / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    shutil.copy(DASHBOARD_STATIC / "app.css", assets / "app.css")
    shutil.copytree(DASHBOARD_STATIC / "js", assets / "js", dirs_exist_ok=True)

    # The served app uses absolute /assets paths; under a project Pages site the
    # root is /promptcheck/, so they have to become relative.
    html = (DASHBOARD_STATIC / "index.html").read_text()
    html = html.replace('<html lang="en">', '<html lang="en" data-mode="static">')
    html = html.replace('href="/assets/', 'href="assets/').replace('src="/assets/', 'src="assets/')
    html = html.replace("<title>Regression Console</title>",
                        "<title>Regression Console — read-only demo</title>")
    (dashboard_dir / "index.html").write_text(html)


def assemble(out: Path) -> None:
    shutil.copy(ROOT / "site" / "index.html", out / "index.html")
    (out / "api").mkdir(exist_ok=True)
    (out / "api" / "index.html").write_text(SWAGGER)
    shutil.move(str(out / "openapi.json"), str(out / "api" / "openapi.json"))
    (out / ".nojekyll").touch()


def reports_index(rows) -> str:
    import html as h
    items = []
    for run, comparison, name in rows:
        status = comparison.status.value if comparison else "pass"
        label = {"pass": "PASS", "warn": "WARN", "fail": "FAIL"}[status]
        detail = (
            f"{comparison.pass_rate_delta:+.1f} pp · {len(comparison.regressions)} regressed"
            if comparison else "first run on this dataset"
        )
        items.append(
            f'<li><a href="{h.escape(name)}"><span class="pill {status}">{label}</span>'
            f'<b>{h.escape(run.metadata.prompt_version)}</b>'
            f'<span class="m">{run.summary.pass_rate:.1f}% · {h.escape(detail)}</span></a></li>'
        )
    return REPORT_INDEX.replace("{{ITEMS}}", "\n".join(items))


REPORT_INDEX = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Evaluation reports</title>
<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500&family=IBM+Plex+Sans:wght@400;500;600&display=swap" rel="stylesheet">
<style>
:root{--bg:#0a0c10;--surface:#101319;--line:#1f242e;--ink:#e9ebef;--ink2:#a2a9b6;--ink3:#7c8593;
--ok:#4ba37c;--warn:#c99a4f;--fail:#cb655c}
*{box-sizing:border-box}
body{margin:0;padding:56px 20px;background:var(--bg);color:var(--ink);
font-family:"IBM Plex Sans",system-ui,sans-serif;font-size:15px;line-height:1.55}
.w{max-width:760px;margin:0 auto}
h1{font-size:24px;margin:0 0 8px;letter-spacing:-.02em}
p.s{color:var(--ink2);font-size:14px;margin:0 0 32px;max-width:62ch}
a.back{color:var(--ink3);font-size:13px;text-decoration:none;display:inline-block;margin-bottom:24px}
a.back:hover{color:var(--ink)}
ul{list-style:none;padding:0;margin:0;display:grid;gap:10px}
a{color:inherit;text-decoration:none}
li a{display:flex;align-items:center;gap:14px;padding:15px 17px;background:var(--surface);
border:1px solid var(--line);border-radius:10px;transition:border-color .2s,transform .2s}
li a:hover{border-color:#2b323e;transform:translateY(-1px)}
li b{font-family:"IBM Plex Mono",monospace;font-size:13.5px;font-weight:500}
.m{margin-left:auto;color:var(--ink3);font-family:"IBM Plex Mono",monospace;font-size:12px;text-align:right}
.pill{font-family:"IBM Plex Mono",monospace;font-size:10px;letter-spacing:.08em;padding:3px 9px;
border-radius:99px;border:1px solid}
.pill.pass{color:var(--ok);border-color:#2d5f49;background:rgba(75,163,124,.1)}
.pill.warn{color:var(--warn);border-color:#5c4523;background:rgba(201,154,79,.1)}
.pill.fail{color:var(--fail);border-color:#4a2724;background:rgba(203,101,92,.1)}
footer{margin-top:36px;color:var(--ink3);font-size:12.5px}
</style></head><body><div class="w">
<a class="back" href="../">← Back</a>
<h1>Evaluation reports</h1>
<p class="s">One report per prompt version, generated by this build from the golden dataset.
Each shows the verdict, the scorecard against the pinned baseline, every case that changed
with old output beside new, and the drift window.</p>
<ul>{{ITEMS}}</ul>
<footer>Scored with the offline simulated provider — not evidence about production quality.</footer>
</div></body></html>
"""

SWAGGER = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>promptcheck — API reference</title>
<link rel="stylesheet" href="https://unpkg.com/swagger-ui-dist@5.17.14/swagger-ui.css">
<style>body{margin:0;background:#fff}.topbar{display:none}
#note{font:14px/1.5 system-ui,sans-serif;padding:14px 20px;background:#fdf3e3;
border-bottom:1px solid #e6d3ad;color:#6b5220}
#note a{color:#6b5220}</style></head>
<body>
<div id="note"><b>Reference only.</b> This renders the OpenAPI schema of the local
<code>mrd serve</code> API. There is no backend behind this page, so "Try it out" will not
reach anything — run the console locally to exercise the endpoints.
<a href="../">Back to the overview</a></div>
<div id="swagger"></div>
<script src="https://unpkg.com/swagger-ui-dist@5.17.14/swagger-ui-bundle.js"></script>
<script>
SwaggerUIBundle({url:'openapi.json',dom_id:'#swagger',deepLinking:true,supportedSubmitMethods:[]});
</script>
</body></html>
"""


if __name__ == "__main__":
    raise SystemExit(main())
