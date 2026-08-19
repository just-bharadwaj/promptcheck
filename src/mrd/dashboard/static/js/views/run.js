import { api } from '../api.js';
import {
  badge, delta, el, emptyState, mount, notice, pct, skeleton, statusBadge, toast, truncate, usd, when,
} from '../ui.js';

export async function runDetailView(root, runId) {
  mount(root, el('div', { class: 'page' }, skeleton(7)));
  const [run, cmp] = await Promise.all([api.run(runId), api.comparison(runId)]);
  const { metadata: meta, summary } = run;

  const tabHost = el('div');
  const tabs = [
    ['diff', `Diff${cmp.available ? ` (${cmp.regressions.length})` : ''}`, () => diffTab(cmp)],
    ['cases', `All cases (${run.results.length})`, () => casesTab(run)],
    ['meta', 'Metadata', () => metaTab(run)],
  ];

  const tabBar = el('div', { class: 'tabs', role: 'tablist' },
    ...tabs.map(([id, label, build], index) => el('button', {
      role: 'tab', 'aria-selected': index === 0 ? 'true' : 'false', dataset: { tab: id },
      onclick: (event) => {
        tabBar.querySelectorAll('button').forEach((b) => b.setAttribute('aria-selected', 'false'));
        event.currentTarget.setAttribute('aria-selected', 'true');
        mount(tabHost, build());
      },
    }, label)));

  const pin = el('button', { class: 'btn btn-sm' }, run.is_baseline ? 'Pinned as baseline' : 'Pin as baseline');
  pin.disabled = run.is_baseline;
  pin.addEventListener('click', async () => {
    pin.disabled = true;
    try {
      await api.pinBaseline(runId, 'pinned from the dashboard');
      toast('Baseline pinned', 'Future runs are compared against this one.', 'ok');
      runDetailView(root, runId);
    } catch (error) {
      pin.disabled = false;
      toast('Could not pin', error.message, 'err');
    }
  });

  mount(root, el('div', { class: 'page' },
    el('p', { class: 'crumb' }, el('a', { href: '#/runs' }, 'Runs'), ' / ',
      el('span', { class: 'mono', text: runId })),

    meta.provider !== 'openai'
      ? notice('Simulated run.', 'Scored with the offline rule-based provider, not a language model. Useful for exercising the pipeline; not evidence about production quality.')
      : null,

    el('div', { class: 'card', style: 'margin:14px 0' },
      el('div', { class: 'card-h' },
        el('div', { style: 'display:flex;gap:10px;align-items:center;flex-wrap:wrap' },
          cmp.available ? statusBadge(cmp.status) : badge('no baseline', 'b-neutral'),
          el('h2', { style: 'font-size:14px', text: `${meta.prompt_version} · ${meta.model}` }),
          run.is_baseline ? badge('baseline', 'b-info') : null),
        pin),
      el('p', { class: 'muted', style: 'font-size:12.5px', text: `${when(meta.started_at)} · dataset v${meta.dataset_version} (${meta.dataset_fingerprint})` }),
      cmp.available && cmp.reasons?.length
        ? el('ul', { class: 'muted', style: 'margin:12px 0 0;padding-left:18px;font-size:12.5px' },
          ...cmp.reasons.map((r) => el('li', { text: r, style: 'margin:3px 0' })))
        : el('p', { class: 'dim', style: 'margin-top:10px;font-size:12.5px', text: cmp.reason || '' })),

    el('div', { class: 'stats', style: 'margin-bottom:16px' },
      stat('Pass rate', pct(summary.pass_rate), cmp.available ? delta(cmp.pass_rate_delta) : `${summary.passed}/${summary.total}`),
      stat('Strict accuracy', pct(summary.category_accuracy), cmp.available ? delta(cmp.category_accuracy_delta) : '—'),
      stat('p95 latency', `${Math.round(summary.p95_latency_ms)}ms`, cmp.available ? delta(cmp.p95_latency_delta_ms, { unit: 'ms', digits: 0, higherIsBetter: false }) : '—'),
      stat('Cost', usd(summary.total_cost_usd), `${Number(summary.total_tokens).toLocaleString()} tokens`)),

    tabBar, tabHost));

  mount(tabHost, diffTab(cmp));
}

function diffTab(cmp) {
  if (!cmp.available) {
    return emptyState('No baseline to compare against',
      cmp.reason || 'This is the first run on this dataset and provider, so there is nothing to diff.');
  }
  const sections = [
    ['Regressions', cmp.regressions, 'Passed in the baseline, failed here. Look at these first.'],
    ['Improvements', cmp.improvements, 'Failed in the baseline, passed here.'],
    ['Churn', cmp.churn, 'Failed in both runs but changed how. Not blocking; a growing pile means the prompt is destabilising.'],
  ];
  return el('div', {},
    el('div', { class: 'card', style: 'margin-bottom:14px' },
      el('div', { class: 'card-h' }, el('h3', { text: 'Per-category delta' }),
        el('span', { class: 'sub', text: `${cmp.shared_cases} shared cases vs ${cmp.baseline_run_id}` })),
      el('div', { class: 'kv' },
        ...Object.entries(cmp.per_category_delta || {}).map(([k, v]) =>
          el('div', {}, el('dt', { text: k }), el('dd', {}, delta(v)))))),
    ...sections.map(([title, items, hint]) => el('div', { style: 'margin-bottom:20px' },
      el('div', { class: 'card-h' },
        el('h3', { text: `${title} (${items.length})` }),
        el('span', { class: 'sub', text: hint })),
      items.length
        ? el('div', {}, ...items.map(diffCard))
        : el('p', { class: 'dim', style: 'font-size:12.5px', text: 'None.' }))));
}

function diffCard(d) {
  return el('div', { class: 'diff' },
    el('div', { class: 'diff-h' },
      el('span', { class: 'mono', style: 'font-size:12px', text: d.case_id }),
      badge(d.difficulty, d.difficulty === 'adversarial' ? 'b-warn' : 'b-neutral'),
      badge(`expected ${d.expected_category}`, 'b-neutral')),
    el('p', { class: 'diff-x', text: d.input_excerpt }),
    el('div', { class: 'sides' },
      side('Baseline', d.baseline, d.expected_category),
      side('This run', d.candidate, d.expected_category)),
    d.ideal_summary
      ? el('p', { class: 'ideal' }, el('b', {}, 'Ideal summary: '), d.ideal_summary)
      : null);
}

function side(title, snap, expected) {
  if (snap.error) {
    return el('div', {}, el('h5', { text: title }),
      el('p', { class: 'mono', style: 'color:var(--fail);font-size:11.5px', text: snap.error }));
  }
  const ok = snap.category === expected;
  return el('div', {},
    el('h5', { text: title }),
    el('p', { class: 'mono', style: 'font-size:11.5px;margin-bottom:6px' },
      el('span', { style: `color:var(--${ok ? 'accent' : 'fail'})`, text: snap.category || '—' }),
      ' · ',
      el('span', { style: `color:var(--${snap.passed ? 'accent' : 'fail'})`, text: snap.passed ? 'pass' : 'fail' }),
      ' · ',
      `relevance ${snap.summary_relevance ?? '—'}`),
    el('p', { text: snap.summary || '(empty)' }));
}

function casesTab(run) {
  const only = el('select', {},
    el('option', { value: 'all' }, 'All cases'),
    el('option', { value: 'fail' }, 'Failing only'),
    el('option', { value: 'error' }, 'Errors only'));
  const host = el('div');

  const draw = () => {
    const rows = run.results.filter((r) =>
      only.value === 'all' || (only.value === 'fail' && !r.passed) || (only.value === 'error' && r.error));
    if (!rows.length) { mount(host, emptyState('Nothing here', 'No cases match this filter.')); return; }
    mount(host, el('div', { class: 'tbl-wrap' }, el('table', {},
      el('thead', {}, el('tr', {},
        el('th', { text: 'Case' }), el('th', { text: 'Difficulty' }), el('th', { text: 'Expected' }),
        el('th', { text: 'Predicted' }), el('th', { class: 'num', text: 'Rel.' }),
        el('th', { text: 'Summary' }), el('th', { text: '' }))),
      el('tbody', {}, ...rows.map((r) => el('tr', {},
        el('td', { class: 'mono', style: 'font-size:11.5px', text: r.case_id }),
        el('td', { class: 'dim', style: 'font-size:11.5px', text: r.difficulty }),
        el('td', { class: 'mono', style: 'font-size:11.5px', text: r.expected_category }),
        el('td', { class: 'mono', style: `font-size:11.5px;color:var(--${r.scores.category_acceptable ? 'accent' : 'fail'})`, text: r.predicted_category || '—' }),
        el('td', { class: 'num', text: r.scores.summary_relevance ?? '—' }),
        el('td', { style: 'font-size:12px', text: truncate(r.error || r.summary, 90) }),
        el('td', {}, badge(r.passed ? 'pass' : 'fail', r.passed ? 'b-ok' : 'b-fail'))))))));
  };
  only.addEventListener('change', draw);

  const wrap = el('div', {},
    el('div', { class: 'filters' }, el('div', { class: 'field' }, el('label', {}, 'Show'), only)),
    host);
  draw();
  return wrap;
}

function metaTab(run) {
  const m = run.metadata;
  return el('div', { class: 'card' },
    el('dl', { class: 'kv' },
      ...Object.entries({
        'Run ID': m.run_id, 'Prompt version': m.prompt_version, 'Prompt fingerprint': m.prompt_fingerprint,
        Model: m.model, 'Judge model': m.judge_model || 'disabled',
        'Dataset version': m.dataset_version, 'Dataset fingerprint': m.dataset_fingerprint,
        Provider: m.provider, 'Git branch': m.git_branch || '—', 'Git sha': m.git_sha || '—',
        Started: when(m.started_at), Finished: when(m.finished_at),
      }).map(([k, v]) => el('div', {}, el('dt', { text: k }), el('dd', { text: String(v) }))),
      ...Object.entries(m.labels || {}).map(([k, v]) =>
        el('div', {}, el('dt', { text: `label: ${k}` }), el('dd', { text: String(v) })))));
}

const stat = (k, v, d) => el('div', { class: 'stat' },
  el('div', { class: 'k', text: k }), el('div', { class: 'v', text: v }), el('div', { class: 'd' }, d));
