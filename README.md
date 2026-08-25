# promptcheck

**Catch LLM prompt regressions before they ship.**

This repo runs our support-email classifier against a hand-labelled golden
dataset on every change to a prompt, diffs the result against the last known
good run, and blocks the merge if quality dropped. It also watches for slow
decay across runs, because the failure we actually hit is not one bad deploy —
it is fifteen small prompt edits that each looked fine.

You will interact with it in three ways: reading a PR comment when your prompt
change is evaluated, adding cases to the golden dataset when you find a
misroute in production, and occasionally arguing about a threshold.

## Live

| | |
| --- | --- |
| **Overview site** | https://just-bharadwaj.github.io/promptcheck/ |
| **Regression console** (read-only) | https://just-bharadwaj.github.io/promptcheck/dashboard/ |
| **Evaluation reports** | https://just-bharadwaj.github.io/promptcheck/reports/ |
| **API reference** | https://just-bharadwaj.github.io/promptcheck/api/ |

The published site is generated, never committed: every push to `main` reruns
the three evaluations against the golden dataset and rebuilds the reports, the
API snapshot and the console from the result. It cannot drift away from the
code that produced it.

GitHub Pages serves files, not processes, so the hosted console is **read-only**
— it reads JSON snapshots dumped from the real API, and every write is refused
with a 405 rather than silently doing nothing. Run `mrd serve` locally for the
working version.

### Screenshots

The console, showing a blocked run with the case-by-case diff:

![Run detail with regressions](docs/screenshots/dashboard-run-diff.png)

Overview — verdict, scorecard against the pinned baseline, recent runs, drift:

![Console overview](docs/screenshots/dashboard-overview.png)

The golden dataset manager, with the warning that editing moves the eval bar:

![Golden dataset](docs/screenshots/dashboard-dataset.png)

Drift over a rolling window, where no single run crossed the per-run threshold:

![Drift](docs/screenshots/dashboard-drift.png)

The generated HTML report for the run CI blocks:

![Evaluation report](docs/screenshots/report-fail.png)

---

## Why this exists

We changed a prompt in February to cut token cost. Every dashboard we had said
it was a win: 60% smaller prompt, latency down, spend down. Nothing told us
that sarcastic complaints had started landing in the general queue, because
nothing was checking. We found out from a customer.

The gap is that prompts are code that ships with no tests. A Python refactor
that broke four functions would never reach main. A prompt refactor that
breaks four categories of email does, because "did this get worse?" was
nobody's job and no tool answered it.

This is that tool. It is deliberately unexciting: a test suite, a diff, and an
alert.

---

## How it works

```
prompts/*.yaml ──┐
                 ├──► runner ──► scoring ──► storage ──┬──► compare ──► verdict ──┬──► HTML report
data/golden/*.json ┘   (async)   (4 dims)   (SQLite +  │    (vs pinned baseline)  ├──► PR comment
                                             JSON)     │                          ├──► Slack alert
                                                       └──► drift (7-run window) ─┘    └──► exit code
```

**The feature under test** is one function, [`classify_email`](src/mrd/feature.py).
Production imports the same function the eval calls — if they diverged, the
scores would be measuring something nobody ships.

**Prompts are versioned artifacts** in [`prompts/`](prompts/), each with a
version, timestamp, model, system prompt and few-shot examples. Every config
has a fingerprint over the fields that change behaviour, so a comment edit and
a rule deletion are distinguishable when attributing a regression.

**The golden dataset** is 64 hand-written cases in
[`data/golden/support_emails.v1.json`](data/golden/support_emails.v1.json). Each
has an expected category, an ideal summary, a difficulty tag, and a `notes`
field explaining why the case exists. About a quarter are edge cases:
ambiguous, two-word, typo-ridden, sarcastic, non-English.

**Scoring is four-dimensional** — category match, summary relevance from an
LLM judge (1–5), latency, and tokens. Category accuracy alone hides the
failure that matters most in support tooling: correct routing with a useless
summary.

**Comparison** is per-case and named. The report tells you `bil-006` flipped
and shows the old output next to the new one, because "pass rate fell 4
points" starts a debate and "here are the three cases that broke" starts a fix.

---

## Setup

```bash
make install
```

Then, to see the whole thing work with no API key and no spend:

```bash
make demo
```

That runs three real evaluations offline using a rule-based stand-in provider,
shows an improvement, pins a baseline, and then blocks a regression with exit
code 2. Open the HTML file it writes to `out/` for the case-by-case diff.

For live runs, copy `.env.example` to `.env` and set `OPENAI_API_KEY`. A full
64-case run against `gpt-4o-mini` costs a fraction of a cent.

```bash
mrd run --provider openai --slack
```

### The simulated provider

`--provider simulated` (the default) is a keyword-and-rules stand-in, not a
model. It exists so the pipeline is testable and demoable without spend, and
it reads the actual prompt file — delete the tie-break guidance from a prompt
and it starts misrouting ambiguous emails, which is what makes the regression
machinery observable offline.

Runs made with it are stamped `provider=simulated`, banner-flagged in the
report, and never compared against `openai` runs. **A simulated score is not
evidence about production quality.** Treat it as a fixture.

---

## Common tasks

### Adding a case to the golden dataset

This is the highest-value contribution to this repo. Evaluation quality is
bounded by data quality, and every case we added came from a real misroute.

1. Open `data/golden/support_emails.v1.json`.
2. Add a case with a stable ID (`bil-017`, `tec-018`, …):

```json
{
  "id": "tec-018",
  "input": "The exact email text, as the customer wrote it. Do not clean it up.",
  "expected_category": "technical",
  "ideal_summary": "Customer reports the specific thing they want, in one sentence.",
  "expected_difficulty": "medium",
  "notes": "Why this case is in the set — what it protects against.",
  "acceptable_categories": ["billing"]
}
```

3. `mrd validate --strict` — it lints for thin categories, terse reference
   summaries, missing rationale, and duplicates.

Rules we hold each other to:

- **Write the email by hand.** Do not generate cases with an LLM. A dataset
  generated by the model under test measures self-consistency, not
  correctness, and it will confidently agree with its own mistakes.
- **`notes` is mandatory and must say something.** A case nobody can justify
  is a case nobody will maintain, and in a year it will be the reason someone
  is afraid to touch a prompt.
- **Use `acceptable_categories` only for genuine ambiguity.** It is not an
  escape hatch for a case the model keeps failing. If two support leads would
  route it differently, it belongs there. If they would agree and the model is
  simply wrong, leave it strict and let it fail.
- **Bump the dataset version when the eval bar changes.** The fingerprint is
  part of every run's metadata and runs across dataset versions are never
  compared — a delta that mixes prompt regressions with eval-bar changes is
  uninterpretable.

### Adjusting thresholds

Everything lives in [`config/thresholds.yaml`](config/thresholds.yaml) so that
tightening the bar is a reviewable diff, not a code change.

| Setting | Default | What it does |
| --- | --- | --- |
| `min_summary_relevance` | 3 | Judge score a summary needs to pass |
| `warn_pass_rate_drop` | 3.0 | Points of pass rate that trigger a warning |
| `critical_pass_rate_drop` | 8.0 | Points that block the merge |
| `require_significance_for_warn` | true | Downgrade statistically-insignificant warnings |
| `min_absolute_pass_rate` | 0.0 | Hard floor regardless of the delta |
| `drift_window` | 7 | Runs in the moving average |
| `drift_window_drop` | 2.0 | Window-over-window drop that fires slow drift |

The 3-point and 8-point numbers are a starting point, not physics. On our
64-case set, 3 points is two cases. If your dataset is 300 cases, tighten
them — the same absolute number of flips is much stronger evidence at that
size.

### Investigating a failure

```bash
mrd runs                        # what has run recently
mrd history bil-006             # every verdict this case has ever had
mrd compare <baseline> <candidate>
mrd report <run_id> --output out/investigation.html
```

### The dashboard

```bash
pip install -e ".[dashboard]"
mrd serve
```

A local console at `http://127.0.0.1:8000` over the same store the CLI uses —
browse and diff runs, manage the golden dataset, trigger an evaluation and
watch it progress, pin a baseline, and inspect drift. `/api/docs` has the
generated OpenAPI reference.

It **binds to localhost by default and has no authentication.** It exposes
endpoints that rewrite the golden dataset and can spend money on model calls,
so put an auth layer in front of it before making it reachable from anywhere
else. Passing `--host 0.0.0.0` prints a warning for the same reason.

Two behaviours worth knowing:

- **Editing a case bumps the dataset version.** The fingerprint changes, and
  runs are only ever compared within one fingerprint, so every pinned baseline
  stops applying. The UI says so before you save and again after. Re-run and
  re-pin before trusting the next verdict.
- **Writes are optimistically locked.** The browser sends the fingerprint it
  loaded with; if the file changed underneath it, the save is rejected with a
  409 rather than silently clobbering someone else's edit.

`mrd history` is the one to reach for first. A case that has flipped five
times in twenty runs is not a regression, it is a flaky case, and it should
either be fixed, given an `acceptable_categories` entry, or removed.

---

## Architecture decisions

**Why SQLite and JSON files rather than a service.** This has to run
identically on a laptop and in a CI container with nothing to provision. The
JSON file per run is the source of truth — complete, diffable, and it survives
the database being deleted. SQLite is a derived index that makes "last 20
runs" fast. If we outgrow it, the JSON files are the migration.

**Why the baseline is pinned rather than "the previous run".** This was a bug
first. Comparing against whatever ran last means that re-running a broken
candidate makes it its own baseline — the diff comes back empty and CI reports
green on a regression it had already caught once. The baseline is now an
explicit pinned run (`mrd baseline set`), promoted by CI when main goes green,
with a fallback to the most recent run using a *different* prompt.

**Why an LLM judge instead of string similarity.** We tried ROUGE. It rated
"Customer has a billing issue" highly against "Customer was charged twice for
the October invoice and wants one refunded", because the words overlap and the
information does not. The judge is reference-based — it sees our hand-written
ideal summary — which makes it far more stable than asking a model to rate
quality in the abstract. Its model is pinned and recorded in run metadata, and
changing it raises a warning, because relevance scores across judge models are
not comparable.

**Why ambiguous cases have two acceptable labels.** Scoring genuinely
ambiguous emails strictly makes them flip on temperature alone, and a channel
that cries wolf on ambiguity gets muted. Pass/fail uses the accepted set;
strict exact-match accuracy is still tracked separately, so real drift on
ambiguous cases stays visible.

**Why errors count as failures.** An unparseable response is scored as a
failed case, never dropped from the denominator. Excluding errors is how a
pipeline reports 98% while a fifth of the calls are returning garbage.

**Why cost and latency are regressions.** A prompt change that holds quality
and triples spend is a change someone needs to approve deliberately. Both are
in the scorecard and both can escalate the verdict.

---

## The part I would defend hardest: drift is separate from diffing

Every regression system compares this run to the last one. That check has a
blind spot big enough to drive our February incident through.

Per-run diffing asks "is today worse than yesterday?" and needs a threshold to
answer. Set it at 3 points and a change that costs 0.5 points is invisible.
Make ten changes like that over six weeks — each one green, each one shipped —
and five points of quality are gone with no alert ever having fired. Nothing
in the pairwise check can see it, because at no point was today meaningfully
worse than yesterday.

So drift is evaluated over a window instead of a pair, on three signals: the
7-run average against an absolute floor, the current window against the
previous window, and the least-squares slope *within* the window. The slope
matters on its own — a window that starts high and ends low can average out to
something unremarkable while every recent run is worse than the last.

You can watch it work:

```bash
make drift
```

That seeds 14 synthetic runs declining 0.8 points each. Every single
run-over-run delta is under the 3-point threshold, so the pairwise check stays
green the entire way down, and the window analysis reports this:

```
[SLOW DRIFT] 7-run average 84.8% (trend -0.78 pp/run over 14 runs)
  · 7-run average pass rate is 84.8%, below the 85.0% floor.
  · 7-run average fell 5.4 points versus the previous 7 runs (90.2% -> 84.8%).
  · Downward trend within the window: -0.78 points per run. No single run
    crossed the per-run threshold.
```

The nightly scheduled run is what makes this useful, and it is the reason the
workflow has a `schedule:` trigger and not only `pull_request:`. Drift often
has nothing to do with our prompts — the model changes underneath a prompt
nobody has edited. A PR-triggered check can never see that, because there is
no PR.

### The related decision: not every drop is a signal

Two runs over the same dataset are *paired* — every case appears in both — so
the right statistic is McNemar's test, which looks only at cases that changed
verdict. If `b` went pass→fail and `c` went fail→pass, then under the null
hypothesis each flip is a coin toss and the count is Binomial(b + c, 0.5).

This is not decoration. On an 80-case set, 2 regressions is a 2.5-point drop
that looks alarming on a dashboard and is entirely consistent with noise
(p = 0.50). Nine is not (p = 0.004). Without the test, a team either chases
every flip or learns to ignore the channel — and the second one happens faster
than you would like.

So a warning whose flips are statistically indistinguishable from noise is
downgraded to a pass and annotated with why. Critical is never downgraded: an
8-point drop gets acted on whether or not the maths agrees, because at that
size being wrong about a real regression costs far more than an unnecessary
investigation.

---

## CI

[`.github/workflows/eval.yml`](.github/workflows/eval.yml) runs on PRs
touching `prompts/`, `data/golden/`, thresholds, or `src/`, on pushes to main,
and nightly.

1. **lint** — `mrd validate --strict` plus the unit suite. Catches a malformed
   prompt before spending anything on model calls.
2. **eval** — runs the golden dataset, writes the HTML report, posts or
   updates a single PR comment, sends Slack on warn/fail/drift, and exits 2 on
   a critical regression.
3. **promote-baseline** — on a green main, pins that run as the reference
   every future PR is measured against.

The report artifact uploads *before* the gate fails. A gate that blocks
without showing you why gets disabled within a month.

Secrets: `OPENAI_API_KEY` and `SLACK_WEBHOOK_URL` as repository secrets,
`REPORT_BASE_URL` as a variable if you publish reports somewhere linkable.
Without an API key the workflow falls back to the simulated provider, so a
fork still gets a working pipeline.

### Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Pass, or the verdict was below `--fail-on` |
| 1 | Warning, with `--fail-on warn` |
| 2 | Critical regression — block the merge |
| 3 | Usage or configuration error |

---

## Docker

```bash
make docker
docker run --rm \
  -e OPENAI_API_KEY -e SLACK_WEBHOOK_URL \
  -v "$PWD/out:/app/out" -v "$PWD/data/runs:/app/data/runs" \
  model-regression-detector:latest \
  run --provider openai --slack
```

The image validates its own dataset and prompts at build time, so an image
with a broken prompt file never reaches a registry.

---

## Layout

```
prompts/                 versioned prompt files — the artifact CI runs against
data/golden/             the hand-labelled dataset
config/thresholds.yaml   what warns, what blocks
src/mrd/
  feature.py             the LLM feature under test
  models.py              typed contracts for every boundary
  runner.py              async batched execution
  scoring.py             four-dimensional per-case scoring
  judge.py               reference-based LLM-as-judge
  compare.py             run-over-run diffing and the verdict
  drift.py               rolling-window decay detection
  stats.py               McNemar, slope, percentiles
  storage.py             SQLite index + JSON run artifacts
  report.py              self-contained HTML report
  alerts.py              Slack payloads
  summary.py             console and PR-comment renderings
  cli.py                 the `mrd` command
  dashboard/             local web console (FastAPI + vanilla ES modules)
    app.py               routes and request models
    service.py           read/write operations over the same store the CLI uses
    jobs.py              background evaluation runner
    static/              the UI — no build step
tests/                   233 tests
scripts/                 demo history seeding
```

---

## Known limitations

- **The judge is a single model at temperature 0.** It is stable run to run,
  but it is not a panel and it inherits the biases of the model scoring it.
  Judge scores are comparable across runs, not authoritative in absolute terms.
- **64 cases is small.** One case is 1.6 points of pass rate, which is why the
  significance gate matters. Growing the set is the single best improvement
  available, and it should come from production misroutes rather than
  imagination.
- **Run history in CI depends on the artifact cache.** If it is evicted, the
  next run has no baseline and reports "first run on this dataset" rather than
  failing. That is the safe direction, but it means a green check after a cache
  eviction proves less than it looks.
- **The simulated provider is a fixture, not a model.** It exists to test the
  pipeline. Never quote a simulated number as a quality result.
