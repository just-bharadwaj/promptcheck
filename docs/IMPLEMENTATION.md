# Implementation notes

A module-by-module account of what was built and how it works. The
[README](../README.md) explains how to *use* the system; this document explains
how it is *constructed* — the algorithms, the data structures, the control
flow, and the reasoning behind each choice.

**Status:** all six phases of the specification implemented. 3,902 lines of
source across 22 modules, 193 tests, verified end to end.

---

## 1. Specification coverage

| Phase | Requirement | Where it lives | Status |
| --- | --- | --- | --- |
| 1.1 | LLM feature: email → category + summary | [`feature.py`](../src/mrd/feature.py) | Done |
| 1.2 | Versioned prompts as YAML with ID, timestamp, system prompt, few-shot | [`prompts/*.yaml`](../prompts), [`prompts.py`](../src/mrd/prompts.py) | Done — 3 versions |
| 1.3 | `PromptConfig` dataclass, Pydantic-typed I/O contract | [`models.py`](../src/mrd/models.py) | Done |
| 2.1 | 50–100 hand-curated cases | [`support_emails.v1.json`](../data/golden/support_emails.v1.json) | Done — 64 cases |
| 2.2 | Deliberate edge cases with `expected_difficulty` | same | Done — 9 adversarial, 13 hard |
| 2.3 | Versioned JSON: stable ID, input, expected output, difficulty, notes | same | Done |
| 3.1 | Async batched test runner | [`runner.py`](../src/mrd/runner.py) | Done |
| 3.2 | Multi-dimensional scoring incl. LLM-as-judge 1–5, latency, tokens | [`scoring.py`](../src/mrd/scoring.py), [`judge.py`](../src/mrd/judge.py) | Done |
| 3.3 | Comparison: pass-rate delta, per-category delta, regressions, improvements | [`compare.py`](../src/mrd/compare.py) | Done |
| 3.4 | Statistical significance; 3% warn / 8% critical, configurable | [`stats.py`](../src/mrd/stats.py), [`thresholds.yaml`](../config/thresholds.yaml) | Done — exact McNemar |
| 4.1 | HTML report: metadata, scorecard, side-by-side diffs, trend chart | [`report.py`](../src/mrd/report.py) | Done |
| 4.2 | Slack webhook with status, headline numbers, report link | [`alerts.py`](../src/mrd/alerts.py) | Done |
| 4.3 | Drift detection on a 7-run moving average | [`drift.py`](../src/mrd/drift.py) | Done — 3 signals |
| 5.1 | GitHub Action on PRs touching `/prompts`, PR comment, merge block | [`eval.yml`](../.github/workflows/eval.yml) | Done |
| 5.2 | Dockerfile taking env vars for API key, webhook, thresholds | [`Dockerfile`](../Dockerfile) | Done |
| 5.3 | README written as internal onboarding docs | [`README.md`](../README.md) | Done |
| 6.1 | 3-minute Loom walkthrough | — | **Not done** — needs you; `make demo` is the script |
| 6.2 | Write-up of one design decision worth defending | [README §"The part I would defend hardest"](../README.md) | Done |

Beyond the spec: a pinned-baseline mechanism, an offline provider that makes
the whole pipeline runnable with no API spend, a churn category, a dataset
linter, cost/latency regression gates, and a `mrd history` command.

---

## 2. Layout

```
src/mrd/
├── models.py            370   every typed contract that crosses a boundary
├── config.py            148   thresholds, pricing, paths, secrets
├── feature.py            98   THE FEATURE UNDER TEST
├── prompts.py            54   loading and validating prompt YAML
├── dataset.py           115   loading and linting the golden dataset
├── providers/
│   ├── base.py           57   the Protocol the pipeline depends on
│   ├── openai_provider.py 100 real calls, retries, jitter
│   ├── simulated.py     355   offline rule-based stand-in
│   └── __init__.py       30   registry
├── judge.py             111   reference-based LLM-as-judge
├── runner.py            171   concurrent execution over the dataset
├── scoring.py           148   four-dimensional per-case scoring
├── stats.py              86   McNemar, least-squares slope, percentiles
├── storage.py           344   SQLite index + JSON artifacts + baselines
├── compare.py           294   run-over-run diffing and the verdict
├── drift.py             102   rolling-window decay detection
├── report.py            483   self-contained HTML
├── alerts.py            180   Slack payloads
├── summary.py           172   console and PR-comment renderings
└── cli.py               447   the `mrd` command
```

Dependency direction is strictly one-way: `models` and `config` depend on
nothing; `feature`, `scoring`, `compare`, `drift` depend on those; `cli`
depends on everything. No module imports a vendor SDK except
`providers/openai_provider.py`, and it does so lazily.

---

## 3. End-to-end flow

A single `mrd run` invocation:

```
1. load_settings(config/thresholds.yaml)      → Settings
2. load_prompt(prompts/classifier.v2.yaml)    → PromptConfig  (+ fingerprint)
3. load_dataset(data/golden/*.json)           → GoldenDataset (+ fingerprint)
4. build_provider("openai" | "simulated")     → LLMProvider

5. run_eval(...)                              → EvalRun
     for each of 64 cases, 8 at a time:
       classify_email(case.input, prompt, provider)   → Classification
       score_summary(email, ideal, candidate, judge)  → (1-5, rationale)
       score_case(...)                                → CaseResult
     summarise(results, dataset)                      → RunSummary

6. store.save(run)                     → data/runs/<id>.json + SQLite rows
7. store.find_baseline(run)            → pinned → different-prompt → previous
8. compare_runs(baseline, run, ...)    → ComparisonReport (status + reasons)
9. detect_drift(pass_rate_history)     → DriftReport
10. render_report(...)                 → out/report-<id>.html
11. markdown_summary(...)              → PR comment / $GITHUB_STEP_SUMMARY
12. send_slack(build_payload(...))     → webhook, if WARN/FAIL/drift
13. exit(0 | 1 | 2)                    → the CI gate
```

Steps 5–9 are pure functions over data structures. Only steps 4, 6, 10, 12 and
13 touch the outside world, which is why the majority of the system is
unit-testable without mocks.

---

## 4. Typed contracts (`models.py`)

Every boundary crossing is a Pydantic model with `extra="forbid"`. A malformed
prompt file, a truncated model response, or a corrupted stored run fails at the
edge with a specific message rather than propagating a wrong number.

**Feature contracts**

- `Category` — `billing | technical | account | general` (str enum, so it
  serialises to JSON directly)
- `Classification` — the feature's output: `category` + `summary`
- `PromptConfig` — version, `created_at`, model, temperature,
  `max_output_tokens`, `system_prompt`, `few_shot[]`, notes
- `FewShotExample` — email, category, summary

**Dataset contracts**

- `TestCase` — id, input, `expected_category`, `ideal_summary`,
  `expected_difficulty`, notes, `acceptable_categories[]`
  - `.accepted` property returns `{expected} ∪ acceptable`
  - carries `__test__ = False` so pytest does not try to collect the domain
    model as a test class
- `GoldenDataset` — version, `created_at`, description, `cases[]`, with a
  validator rejecting duplicate IDs and empty datasets

**Run contracts**

- `CaseScores` — `category_exact`, `category_acceptable`, `summary_relevance`,
  `judge_rationale`, `latency_ms`, `prompt_tokens`, `completion_tokens`,
  `cost_usd`
- `CaseResult` — case id, difficulty, expected/predicted category, summary,
  error, scores, passed
- `RunMetadata` — run id, timestamps, prompt version + fingerprint, model,
  judge model, dataset version + fingerprint, provider, git sha + branch,
  labels; `.is_simulated` property
- `RunSummary` — totals, pass rate, strict accuracy, mean relevance,
  `per_category`, `per_difficulty`, p50/p95 latency, tokens, cost
- `EvalRun` — metadata + summary + results, with `.result_by_id()`

**Comparison contracts**

- `CaseSnapshot` — one side of a side-by-side diff
- `CaseDiff` — case id, input excerpt, difficulty, both snapshots, `kind`
- `Significance` — regressed/improved counts, p-value, alpha, verdict, prose
- `ComparisonReport` — all deltas, three diff lists, significance, status, reasons
- `DriftReport` — window, averages, slope, floor, triggered, reasons, series

### Fingerprinting

Two hashes decide what is comparable.

```python
# PromptConfig.fingerprint() — sha256 over behaviour-affecting fields only
payload = {
    "model": self.model,
    "temperature": self.temperature,
    "max_output_tokens": self.max_output_tokens,
    "system_prompt": self.system_prompt.strip(),
    "few_shot": [e.model_dump(mode="json") for e in self.few_shot],
}
return sha256(json.dumps(payload, sort_keys=True)).hexdigest()[:16]
```

`version` and `notes` are excluded deliberately. Editing a comment must not
look like a behaviour change, and bumping a version string without touching the
prompt must not either. `GoldenDataset.fingerprint()` hashes all cases the same
way, and is what stops runs on different dataset versions being compared.

Actual values in this repo:

| File | Version | Fingerprint | Few-shot | System prompt | `max_output_tokens` |
| --- | --- | --- | --- | --- | --- |
| `classifier.v1.yaml` | v1.0.0 | `482d24f382f7d7c6` | 3 | 1,278 chars | 300 |
| `classifier.v1.1.yaml` | v1.1.0 | `8046968490890fbd` | 4 | 1,933 chars | 300 |
| `classifier.v2.yaml` | v2.0.0 | `dfad4e942560920a` | 2 | 465 chars | 120 |

---

## 5. Phase 1 — the feature under test

### `feature.py`

The entire feature is one function. Production would import exactly this, which
is the only way the eval scores mean anything — if the eval called a
reimplementation, it would be measuring a thing nobody ships.

```python
async def classify_email(email, config, provider) -> tuple[Classification, LLMResponse]
```

`build_messages()` assembles the chat payload: system prompt, then each
few-shot example replayed as a real user/assistant turn pair, then the email.
Few-shot examples are turns rather than text pasted into the system prompt, so
the model treats them as demonstrated behaviour rather than instructions to
reason about.

`parse_classification()` handles the two harmless shape variations models
actually produce — a fenced ```json block, and a capitalised category label —
and rejects everything else:

```
```json fence   → stripped by regex
"Billing"       → lowercased
extra keys      → filtered to {category, summary}
not JSON        → FeatureError
not an object   → FeatureError
missing field   → FeatureError (via Pydantic)
"refunds"       → FeatureError (not in the label space)
```

The policy embedded here matters: an unparseable response is an **error**,
never a default. Coercing garbage into `general` would keep the eval green
while the feature was broken in production. Seventeen tests in
[`test_feature.py`](../tests/test_feature.py) pin this behaviour.

### Prompt files

Three versions encode a realistic progression, and the differences are load-bearing:

- **v1.0.0** — what shipped first. Has a "primary intent" tie-break rule for
  multi-category emails. No guidance for sarcasm, terse messages, or
  non-English mail.
- **v1.1.0** — a hardening pass written after a misroute review. Adds three
  paragraphs, one per failure cluster: refuse to guess when a message is *too
  short or too vague*; read for *intent, not tone*; classify on meaning
  regardless of *language*. Current production default.
- **v2.0.0** — the "token diet". 60% smaller, caps summaries at 8 words, drops
  every edge-case paragraph and the tie-break rule. This is the change the
  whole system exists to catch: it looks like a harmless cleanup in review and
  is cheaper and faster on every metric a latency dashboard tracks.

### Provider abstraction

`providers/base.py` defines a `Protocol`, not a base class, so a new provider
needs no inheritance:

```python
async def complete(*, model, messages, temperature, max_output_tokens,
                   json_mode, purpose) -> LLMResponse
async def aclose() -> None
```

`purpose` is `"classify" | "judge"`. Real providers ignore it; the simulator
uses it to know which job it is doing. `LLMResponse` carries text, model,
prompt/completion tokens and measured latency.

**`OpenAIProvider`** imports the SDK lazily inside `__init__`, so validation,
tests and offline runs work on a machine with neither the package nor a key.
Retries use **full jitter** — `sleep(uniform(0, 2**attempt))` — because eight
concurrent workers retrying in lockstep just reproduce the rate limit that
caused the retry. Retryable conditions are HTTP `{408, 409, 429, 500, 502, 503,
504}` plus the SDK's named exception types.

---

## 6. Phase 2 — the golden dataset

64 cases, written by hand. Composition:

| Category | Cases | | Difficulty | Cases |
| --- | --- | --- | --- | --- |
| general | 17 | | medium | 24 |
| billing | 16 | | easy | 18 |
| technical | 16 | | hard | 13 |
| account | 15 | | adversarial | 9 |

Emails average 26.8 words (range 1–43); ideal summaries average 14.0 words
(range 7–19). Thirteen cases carry `acceptable_categories`.

Every case has a `notes` field justifying its existence. The adversarial nine
target specific failure modes:

| Case | What it probes |
| --- | --- |
| `bil-009`, `acc-011` | Sarcasm — literal sentiment is praise, intent is a complaint |
| `bil-014`, `gen-011` | Non-English (Spanish complaint, French question) — paired so language handling cannot be faked by routing all non-English one way |
| `tec-009`, `acc-014` | Heavy typos, no punctuation |
| `tec-014` | Two words: `"doesnt work"` — correct behaviour is to refuse to guess |
| `gen-007` | One word: `"hi"` |
| `gen-015` | An out-of-office auto-reply, which mentions "access" and "urgent" and will be confidently classified by anything matching on keywords |

`gen-003` is genuine praise, included as the control for the sarcasm cases — a
prompt that treats all praise as sarcasm fails here.

### The two-tier category design

`expected_category` is the single correct label. `acceptable_categories` lists
labels a second support lead would also accept — used only for genuine
ambiguity, such as `bil-006` (a broken billing page *and* a disputed charge in
one email).

Scoring uses both, differently:

- **strict accuracy** = match against `expected_category` alone
- **pass/fail** = match against `expected ∪ acceptable`

Scoring ambiguous cases strictly makes them flip on temperature alone, and a
channel that cries wolf on ambiguity gets muted. Tracking strict accuracy
separately means real drift on those cases stays visible.

### Dataset linting (`dataset.py`)

`validate()` returns human-readable warnings, run in CI via `mrd validate
--strict`:

- a category with zero cases, or fewer than five (reported with the sensitivity
  it implies: "a single flip moves its accuracy by 20 points")
- fewer than 15% hard-or-adversarial cases — "an eval made of easy cases stays
  green through real regressions"
- an empty `notes` field
- an `ideal_summary` under five words, too terse to judge against
- `expected_category` repeated inside `acceptable_categories`
- duplicate input text

---

## 7. Phase 3 — the evaluation engine

### `runner.py`

```python
semaphore = asyncio.Semaphore(settings.concurrency)   # default 8

async def run_one(case):
    async with semaphore:
        return await _evaluate_case(...)

results = await asyncio.gather(*(run_one(c) for c in dataset.cases))
ordered = sorted(results, key=lambda r: r.case_id)
```

Results are re-sorted explicitly after `gather`. `gather` preserves input order
already, but sorting makes a stored run byte-identical regardless of completion
order, which matters for diffing the JSON artifacts.

**Failure isolation.** `_evaluate_case` catches `FeatureError` and
`ProviderError`, and separately catches bare `Exception` (re-raising
`CancelledError` first). A failing case is recorded with its error and counted
as a failure. One bad case never kills a run, because "the model returned
garbage for 5 cases" is itself the regression we are looking for.

A judge failure is handled at a different level: the classification still
counts, but the case cannot pass, and the rationale field records `judge
unavailable: ...`.

Provenance captured per run: prompt version and fingerprint, dataset version
and fingerprint, model, judge model, provider, git sha and branch (via
`subprocess` with a 5s timeout, `None` on failure), and arbitrary `--label`
key-value pairs.

### `judge.py`

Summary quality is scored by an LLM against the hand-written reference summary.
Two constraints are deliberate:

1. The judge model is pinned, runs at temperature 0, and is **recorded in run
   metadata**. Changing it raises a warning in the comparison, because
   relevance scores across judge models are not comparable.
2. The judge never sees the expected *category* — only the email, the reference
   summary and the candidate — so it cannot leak the classification answer into
   the relevance score.

The rubric is explicit about what "good" means for this use case: 5 = "equal to
or better than the reference"; 3 = "broadly correct but vague"; 1 = "wrong,
empty, or unrelated". It ends with "Do not reward padding."

`_parse_verdict` rejects non-JSON, a missing score, and any score outside 1–5.

### `scoring.py`

```python
passed = category_acceptable AND (judge_disabled OR relevance >= min_summary_relevance)
```

Four dimensions per case:

| Dimension | How | Why |
| --- | --- | --- |
| `category_exact` | `predicted == expected` | strict accuracy, tracked but not gating |
| `category_acceptable` | `predicted in expected ∪ acceptable` | the gating dimension |
| `summary_relevance` | LLM judge, 1–5 | catches correct routing with a useless summary |
| latency / tokens / cost | from `LLMResponse` + price table | a 3× slower or 2× costlier prompt has regressed |

Three decisions worth naming:

- **A missing judge score fails closed.** If the judge errors, the case fails.
  A silently-erroring judge must not turn the eval green.
- **Errors stay in the denominator.** A case with an unparseable response is a
  failed case, not a dropped one. Excluding errors is how a pipeline reports
  98% while a fifth of calls return garbage.
- **Unknown model → cost 0.00.** The price table is explicit; an unpriced model
  reports zero rather than a guess. A wrong number is worse than an obviously
  absent one.

`summarise()` aggregates into `RunSummary`, slicing by category *and*
difficulty — a drop concentrated in `adversarial` is a different bug from one
spread evenly.

### `stats.py`

**Exact McNemar test.** Two runs over the same golden set are *paired*: every
case appears in both. That rules out the two-sample tests people reach for by
default. Only cases that changed verdict carry information — if `b` went
pass→fail and `c` went fail→pass, then under the null hypothesis each flip is a
coin toss, so the count is `Binomial(b + c, 0.5)`.

```python
n = regressed + improved
if n == 0: return 1.0
k = min(regressed, improved)
tail = sum(comb(n, i) for i in range(k + 1)) / (2 ** n)
return min(1.0, 2 * tail)          # two-sided
```

Reference values, all pinned by tests:

| regressed | improved | p | Reading |
| --- | --- | --- | --- |
| 2 | 0 | 0.500 | noise |
| 3 | 0 | 0.250 | noise |
| 5 | 0 | 0.063 | still not significant at α=0.05 |
| 6 | 0 | 0.031 | signal |
| 9 | 0 | 0.004 | strong signal |
| 3 | 3 | 1.000 | symmetric churn, no directional evidence |

This is why 2 regressions in 80 cases — a 2.5-point drop that looks alarming on
a dashboard — does not fire an alert, and 9 does.

**`linear_slope`** is a least-squares fit against index, used for drift.
**`percentile`** does linear interpolation, used for p50/p95 latency.

### `storage.py`

Two stores, on purpose:

- **JSON per run** (`data/runs/<id>.json`) is the source of truth — complete,
  diffable, survives the database being deleted.
- **SQLite** is a derived index making "last 20 runs" and "history of case
  bil-006" fast without loading every run into memory.

Three tables: `runs` (24 columns of metadata + summary), `case_results` (per
case, keyed `(run_id, case_id)`), and `baselines`.

**Baseline resolution** — this was a bug before it was a feature. Comparing
against "whatever ran last" means re-running a broken candidate makes it its
own baseline: the diff comes back empty and CI reports green on a regression it
had already caught once. Resolution order is now:

1. the **pinned** baseline for this `(dataset_fingerprint, provider)`, set by
   `mrd baseline set` and promoted by CI when main goes green;
2. otherwise the most recent run with a **different prompt fingerprint** — "what
   were we shipping before this change";
3. otherwise the most recent prior run at all (first-ever comparison).

Every candidate is filtered to the same dataset fingerprint **and** provider. A
delta across dataset versions mixes a prompt regression with an eval-bar change
and is uninterpretable; a delta across providers compares a simulated fixture
to a real model.

### `compare.py`

Changes are classified per case:

```python
before.passed and not after.passed   → "regression"
not before.passed and after.passed   → "improvement"
both failed, different prediction    → "churn"
both failed, same prediction         → not a change
```

Churn is tracked and displayed but does not move the score or block a merge. A
growing pile of it is an early sign the prompt is becoming unstable.

All deltas are computed over the **shared** case set. If the dataset grew
between runs, comparing a 64-case pass rate to a 71-case one silently mixes
"the prompt got worse" with "we added harder cases".

**The verdict** is produced by `_decide()`, which escalates through
PASS → WARN → FAIL and accumulates a human-readable reason for each escalation:

| Condition | Result |
| --- | --- |
| pass rate drop ≥ `critical_pass_rate_drop` (8pp) | **FAIL** |
| pass rate drop ≥ `warn_pass_rate_drop` (3pp) | **WARN**, unless statistically insignificant |
| candidate below `min_absolute_pass_rate` | **FAIL** |
| more unusable responses than baseline | **WARN** — "the output contract may be breaking" |
| p95 latency up > 2000ms | **WARN** |
| cost up > 50% | **WARN** |
| dataset fingerprint changed | **WARN** — delta is uninterpretable |
| judge model changed | **WARN** — relevance not comparable |

The noise gate is asymmetric on purpose: a WARN whose flips are
indistinguishable from chance is downgraded to PASS and annotated with the
p-value, but **CRITICAL never downgrades**. At an 8-point drop, being wrong
about a real regression costs far more than an unnecessary investigation.

---

## 8. Phase 4 — reporting, alerting, drift

### `drift.py`

Per-run diffing is blind to gradual decay. Ten runs that each lose half a point
never trip a 3-point threshold, and five points of quality quietly disappear.
So drift is evaluated over a window, on three independent signals:

```python
current  = mean(series[-window:])            # default window = 7
previous = mean(series[-2*window:-window])
slope    = linear_slope(series[-window:])

triggered if:
    current < drift_floor_pass_rate                       # absolute floor
    or (current - previous) <= -drift_window_drop         # window over window
    or slope * window <= -drift_window_drop               # trend within window
```

The slope test earns its place independently: a window that starts high and
ends low can average out to something unremarkable while every recent run is
worse than the last.

With fewer than `window` runs the report says so explicitly rather than
computing a meaningless average.

### `report.py`

A single self-contained HTML file — no CDN, no external stylesheet, no remote
font. Verified by a test asserting the string `http` appears nowhere in the
output. It opens from a laptop, an S3 bucket, or a GitHub Actions artifact,
which is the only way a report actually gets read.

Section order follows what a reviewer needs, not what is easy to render:

1. **Simulated-provider banner**, if applicable
2. **Status pill** — PASS / WARN / FAIL
3. **Run metadata** — 12 fields including both fingerprints and the git sha
4. **Scorecard** — this run vs baseline, with deltas coloured by whether higher
   is better (latency and cost invert)
5. **Verdict** — the escalation reasons plus the McNemar interpretation
6. **Drift panel** and **trend chart**
7. **Regressions** — expanded by default, each showing the input excerpt,
   baseline output and current output side by side, plus the ideal summary
8. **Improvements** and **churn** — collapsed
9. **Breakdown** by category and difficulty
10. **All failing cases** — collapsed

The trend chart is hand-generated inline SVG: a `viewBox` scaled to the data
range, gridlines with percentage labels, a dashed drift-floor line, a polyline,
and a `<circle>` per point with a `<title>` tooltip carrying the run ID. The
last point is drawn larger and in the foreground colour.

Theming uses CSS custom properties with a `prefers-color-scheme: dark` block,
so the report is legible in either theme.

**Everything user-supplied is escaped** with `html.escape` — golden-dataset
text and model output are untrusted input to the renderer. A test injects
`<script>alert('xss')</script>` into a case and asserts it renders inert.

### `alerts.py`

`build_payload()` is pure and unit-tested; only `send_slack()` touches the
network. Rules the payload follows, learned from channels people mute:

- verdict and the two numbers in the first line, so the phone preview is
  already useful: *"🚨 3 regression(s), 0 improvement(s) — pass rate down from
  92.2% to 57.8%"*
- **named cases**, truncated at eight with "and N more"
- a button linking to the full report when `REPORT_BASE_URL` is set
- drift appears even when the pairwise diff is clean
- **PASS is silent by default** — a bot that posts "all good" forty times a day
  trains everyone to ignore the one message that matters

`send_slack()` **never raises**. HTTP errors, unreachable hosts and timeouts all
return an `AlertResult(sent=False, reason=...)`. A failed alert must not fail
the build. The webhook URL is never logged or echoed, including in error
messages — it is a bearer credential.

### `summary.py`

Two text renderings of the same facts. `console_summary()` is the terminal and
CI-log view. `markdown_summary()` is the PR comment: verdict heading, a metrics
table with deltas, a regressed-cases table, the reasons, the drift block, a
report link, and a metadata footer.

---

## 9. Phase 5 — CLI, CI, container

### `cli.py`

Eight subcommands: `run`, `compare`, `report`, `runs`, `drift`, `validate`,
`baseline`, `history`.

Exit codes are the contract with GitHub Actions:

| Code | Meaning |
| --- | --- |
| 0 | pass, or the verdict was below `--fail-on` |
| 1 | warn, with `--fail-on warn` |
| 2 | fail — critical regression, block the merge |
| 3 | usage or configuration error |

`mrd run` takes `--prompt`, `--dataset`, `--provider`, `--model`,
`--judge-model`, `--no-judge`, `--baseline`, `--no-baseline`, `--report`,
`--markdown`, `--json`, `--slack`, `--alert-on-pass`, `--fail-on`,
`--concurrency`, `--limit`, `--label`.

`--limit` prints a warning to stderr, because subsetting changes the dataset
fingerprint and the run will not be diffable against full-dataset baselines.

When `GITHUB_STEP_SUMMARY` is set, the markdown summary is appended to it so
the verdict renders on the Actions run page.

### `.github/workflows/eval.yml`

Triggers: PRs touching `prompts/`, `data/golden/`, `config/thresholds.yaml` or
`src/`; pushes to main; **nightly at 06:00**; and manual dispatch with a
provider choice.

The nightly trigger is not decoration. Drift often has nothing to do with our
prompts — the model changes underneath a prompt nobody has edited. A
PR-triggered check can never see that, because there is no PR.

Three jobs:

1. **lint** — `mrd validate --strict` and the unit suite. Catches a malformed
   prompt before spending anything on model calls.
2. **eval** — restores run history from cache and artifacts (history *is* the
   baseline; without it every PR is "first run"), runs the eval with
   `continue-on-error`, uploads the report, posts or **updates** a single PR
   comment via a marker comment, then fails explicitly. The report uploads
   *before* the gate fails — a gate that blocks without showing you why gets
   disabled within a month.
3. **promote-baseline** — on a green main, pins that run as the reference every
   future PR is measured against.

Provider selection degrades gracefully: `inputs.provider || (secrets.OPENAI_API_KEY && 'openai') || 'simulated'`, so a fork with no key still gets a working pipeline.

### `Dockerfile`

`python:3.11-slim`. Dependencies are copied and installed before prompts and
dataset, so editing a prompt rebuilds one thin layer. Runs as a non-root user
(uid 10001). Volumes for `/app/data/runs` and `/app/out`. All configuration
arrives at run time via environment variables.

`RUN mrd validate` executes at **build** time: an image that cannot validate
its own packaged dataset and prompts never reaches a registry.

---

## 10. The offline provider

`providers/simulated.py` is the piece that makes everything above runnable and
testable at zero cost. It is **not a model** — it is a rule-based stand-in — and
runs made with it are stamped `provider=simulated`, banner-flagged in the
report, and never compared against `openai` runs.

It earns its place because it reads the **actual content of the prompt file**.
`PromptBehaviour.read()` regex-matches the system prompt for capabilities a
real prompt engineer would write:

| Flag | Detected by | Effect when absent |
| --- | --- | --- |
| `word_cap` | `at most / no more than / under N words` | summaries run full length |
| `handles_ambiguity` | `primary intent`, `most specific` | near-ties resolve to the runner-up |
| `handles_sarcasm` | `sarcas`, `tone` | sarcastic complaints file as `general` |
| `handles_terse` | `too short`, `vague`, `insufficient` | guesses a category from one keyword |
| `handles_multilingual` | `language`, `non-english` | non-English mail falls to `general` |
| `wants_specifics` | `specific`, `third person` | summaries use one sentence, not two |

Classification counts per-category keyword hits, applies the behaviour flags,
and breaks exact ties by category precedence. Summarisation picks the most
information-dense sentence(s) and applies the word cap. The judge scores
content-word overlap against the reference summary, bucketed to 1–5.

The consequence: deleting the tie-break guidance from a prompt genuinely
degrades the scores. That is what makes the regression machinery observable
offline, and it is why the three prompt versions produce three different, real
results.

It is also deliberately **not perfect** on the golden dataset — the best prompt
scores 92.2%, not 100%. A stand-in that scored perfectly would make every
threshold in the pipeline untestable.

---

## 11. Testing

193 tests, 2.8 seconds, no network and no mocking framework.

| File | Tests | Covers |
| --- | --- | --- |
| `test_dataset_and_prompts.py` | 30 | the real checked-in dataset and prompt files |
| `test_report_and_alerts.py` | 25 | HTML structure, escaping, Slack payloads, markdown |
| `test_cli.py` | 23 | every subcommand and every exit code |
| `test_stats.py` | 22 | McNemar reference values, slope, percentiles |
| `test_compare.py` | 21 | change classification, all threshold paths |
| `test_feature.py` | 17 | the output contract, including 7 malformed-input cases |
| `test_runner.py` | 16 | concurrency, failure isolation, judge degradation |
| `test_storage.py` | 15 | round-trip, baseline resolution order |
| `test_scoring.py` | 13 | pass rules, cost, errors-in-denominator |
| `test_drift.py` | 11 | insufficient history, all three triggers, stability |

Three choices shaped the suite:

- **The real artifacts are tested, not just fixtures.**
  `test_dataset_and_prompts.py` asserts the checked-in dataset has ≥25%
  hard-or-adversarial cases, that every case has a real rationale, that the
  adversarial set actually contains a terse case and a non-English one, and
  that the three prompt versions differ in the intended ways.
- **The bugs found during the build have regression tests.**
  `test_rerunning_a_bad_candidate_still_diffs_against_the_good_prompt` exists
  because that was a live bug.
- **Concurrency is asserted, not assumed.** `test_runs_concurrently` injects a
  20ms delay per call and asserts the 20-case run finishes in under 500ms —
  serial execution would take ~800ms.

---

## 12. Verified behaviour

`make demo`, run against the checked-in artifacts with the offline provider:

| Prompt | Pass rate | Strict acc. | Relevance | Tokens | Cost | p95 |
| --- | --- | --- | --- | --- | --- | --- |
| v1.0.0 | 87.5% (56/64) | 89.1% | 4.39 | 37,435 | $0.0070 | 453ms |
| v1.1.0 | 92.2% (59/64) | 93.8% | 4.39 | 50,747 | $0.0090 | 526ms |
| v2.0.0 | 57.8% (37/64) | 85.9% | 2.91 | 17,919 | $0.0033 | 307ms |

**v1.0.0 → v1.1.0:** +4.7pp, 3 improvements, 0 regressions, p = 0.250. Reported
as an improvement; the p-value honestly notes that three one-way flips are not
yet statistically conclusive.

**v1.1.0 → v2.0.0:** −34.4pp, 22 regressions, 0 improvements, p < 0.001.
**Exit code 2.** And the shape of the damage is the interesting part:

```
adversarial   4/9  regressed
hard          5/13 regressed
medium        9/24 regressed
easy          4/18 regressed

cause: 4 miscategorised, 18 summary-quality only
```

The token diet cost 63% of the spend and 42% of the latency — and strict
category accuracy only fell 7.8pp. Anything measuring category accuracy alone
would have called this a clear win. The damage is overwhelmingly in **summary
quality**, which only the LLM judge dimension can see, concentrated in the
**edge cases**, which only a deliberately adversarial dataset contains.

**Drift**, via `make drift` (14 seeded runs declining 0.8pp each):

```
[SLOW DRIFT] 7-run average 84.8% (trend -0.78 pp/run over 14 runs)
  · 7-run average pass rate is 84.8%, below the 85.0% floor.
  · 7-run average fell 5.4 points versus the previous 7 runs (90.2% -> 84.8%).
  · Downward trend within the window: -0.78 points per run. No single run
    crossed the per-run threshold.
```

Every consecutive delta is 0 or 1.56pp — under the 3pp warn threshold — so the
pairwise check stays green the entire way down while 5.4 points disappear.

The HTML report was rendered in a browser and visually confirmed: scorecard,
trend chart with the drift-floor line, and the side-by-side case diffs.

---

## 13. Configuration reference

All in [`config/thresholds.yaml`](../config/thresholds.yaml). Unknown keys are a
hard error, not a silent default — a typo in a threshold name must not silently
disable a gate.

| Key | Default | Effect |
| --- | --- | --- |
| `min_summary_relevance` | 3 | judge score a summary needs to pass |
| `warn_pass_rate_drop` | 3.0 | points of pass rate that warn |
| `critical_pass_rate_drop` | 8.0 | points that block the merge |
| `min_absolute_pass_rate` | 0.0 | hard floor regardless of delta (0 disables) |
| `significance_alpha` | 0.05 | McNemar threshold |
| `require_significance_for_warn` | true | downgrade insignificant warnings |
| `max_p95_latency_increase_ms` | 2000 | latency regression gate |
| `max_cost_increase_pct` | 50 | cost regression gate |
| `drift_window` | 7 | runs in the moving average |
| `drift_window_drop` | 2.0 | window-over-window drop that fires drift |
| `drift_floor_pass_rate` | 85.0 | absolute floor for the moving average |

Secrets come **only** from the environment: `OPENAI_API_KEY`,
`SLACK_WEBHOOK_URL`, `REPORT_BASE_URL`. None are ever written to disk or into a
report.

---

## 14. Known limitations

- **The judge is one model at temperature 0**, not a panel. Stable run to run,
  but it inherits the biases of the model doing the scoring. Judge scores are
  comparable across runs, not authoritative in absolute terms.
- **64 cases is small.** One case is 1.6 points of pass rate, which is exactly
  why the significance gate matters. Growing the set is the highest-value
  improvement available, and it should come from production misroutes rather
  than imagination.
- **CI run history depends on the artifact cache.** If evicted, the next run has
  no baseline and reports "first run on this dataset" rather than failing. That
  is the safe direction, but a green check after a cache eviction proves less
  than it looks.
- **The simulated provider is a fixture.** It exists to test the pipeline. Its
  numbers are not a quality signal and must never be quoted as one.
- **No live-API run has been performed.** Every figure in §12 comes from the
  offline provider. The `openai` path is implemented and typed but has not been
  exercised against the real API.
