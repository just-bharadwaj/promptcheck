import { api } from '../api.js';
import {
  ago, badge, delta, el, emptyState, lineChart, mount, pct, skeleton, statusBadge, usd, when,
} from '../ui.js';

export async function overviewView(root) {
  mount(root, el('div', { class: 'page' }, skeleton(6)));
  const data = await api.overview('simulated');

  const latest = data.latest_run;
  const cmp = data.latest_comparison || {};
  const drift = data.drift || {};

  if (!latest) {
    mount(root, el('div', { class: 'page' },
      emptyState(
        'No evaluations recorded yet',
        'Run one against the golden dataset to establish a reference point. The simulated provider is free and takes about a second.',
        el('button', { class: 'btn btn-primary', onclick: () => document.getElementById('run-eval').click() }, 'Run evaluation'),
      )));
    return;
  }

  const verdict = cmp.available ? cmp.status : 'pass';
  const summary = latest.summary;

  mount(root, el('div', { class: 'page' },
    // headline verdict
    el('div', { class: 'card', style: 'margin-bottom:14px' },
      el('div', { class: 'card-h' },
        el('div', { style: 'display:flex;align-items:center;gap:10px;flex-wrap:wrap' },
          statusBadge(verdict),
          el('h2', { text: cmp.available ? headline(cmp) : 'First run on this dataset' }),
        ),
        el('a', { class: 'btn btn-sm', href: `#/runs/${latest.run_id}` }, 'Open run')),
      el('p', { class: 'muted', style: 'font-size:12.5px' },
        `prompt ${latest.prompt_version} · ${latest.model} · ${latest.provider}${latest.provider !== 'openai' ? ' (simulated — not a production signal)' : ''} · ${ago(latest.started_at)}`),
      cmp.available && cmp.reasons?.length
        ? el('ul', { class: 'muted', style: 'margin:12px 0 0;padding-left:18px;font-size:12.5px' },
          ...cmp.reasons.slice(0, 3).map((r) => el('li', { text: r, style: 'margin:3px 0' })))
        : null,
      cmp.available && cmp.significance
        ? el('p', { class: 'dim', style: 'margin-top:10px;font-size:11.5px', text: cmp.significance.interpretation })
        : null),

    // stats
    el('div', { class: 'stats', style: 'margin-bottom:14px' },
      stat('Pass rate', pct(summary.pass_rate), cmp.available ? delta(cmp.pass_rate_delta) : `${summary.passed}/${summary.total}`),
      stat('Strict accuracy', pct(summary.category_accuracy), cmp.available ? delta(cmp.category_accuracy_delta) : 'exact label match'),
      stat('Mean relevance', `${Number(summary.mean_summary_relevance).toFixed(2)}`, cmp.available ? delta(cmp.mean_relevance_delta, { unit: '', digits: 2 }) : 'of 5'),
      stat('Cost per run', usd(summary.total_cost_usd), `${Number(summary.total_tokens).toLocaleString()} tokens`)),

    el('div', { class: 'split-7-3' },
      // recent runs
      el('div', { class: 'card' },
        el('div', { class: 'card-h' },
          el('h3', { text: 'Recent runs' }),
          el('a', { class: 'sub', href: '#/runs' }, 'View all →')),
        el('div', { class: 'tbl-wrap', style: 'border:0' },
          el('table', {},
            el('thead', {}, el('tr', {},
              el('th', { text: 'Run' }), el('th', { text: 'Prompt' }),
              el('th', { class: 'num', text: 'Pass' }), el('th', { class: 'num', text: 'Relevance' }),
              el('th', { text: '' }))),
            el('tbody', {}, ...data.recent_runs.map((run) => el('tr', { dataset: { href: `#/runs/${run.run_id}` } },
              el('td', {},
                el('span', { class: 'mono', style: 'font-size:11.5px', text: run.run_id.slice(0, 17) }),
                el('span', { class: 'cell-2', text: ago(run.started_at) })),
              el('td', { class: 'mono', style: 'font-size:11.5px', text: run.prompt_version }),
              el('td', { class: 'num', text: pct(run.summary.pass_rate) }),
              el('td', { class: 'num', text: Number(run.summary.mean_summary_relevance).toFixed(2) }),
              el('td', {}, run.is_baseline ? badge('baseline', 'b-info') : null)))))),
      ),

      // side column
      el('div', { class: 'grid' },
        el('div', { class: 'card' },
          el('div', { class: 'card-h' },
            el('h3', { text: 'Drift' }),
            el('a', { class: 'sub', href: '#/drift' }, 'Detail →')),
          el('div', { style: 'display:flex;align-items:center;gap:9px;margin-bottom:10px' },
            drift.triggered ? badge('slow drift', 'b-warn') : badge('stable', 'b-ok'),
            el('span', { class: 'dim', style: 'font-size:11.5px', text: `${drift.window}-run avg ${pct(drift.current_average)}` })),
          drift.series?.length > 1
            ? lineChart(drift.series, { floor: drift.floor, danger: drift.triggered, height: 130 })
            : el('p', { class: 'dim', style: 'font-size:12px', text: `${drift.runs_considered || 0} run(s) recorded; drift needs ${drift.window}.` })),

        el('div', { class: 'card' },
          el('h3', { style: 'font-size:13.5px;margin-bottom:12px', text: 'Configuration' }),
          el('dl', { class: 'kv' },
            kv('Dataset', `v${data.dataset.version}`),
            kv('Fingerprint', data.dataset.fingerprint),
            kv('Cases', String(data.dataset.total)),
            kv('Prompts', String(data.prompts)),
            kv('Total runs', String(data.total_runs)),
            kv('Baseline', data.baseline ? data.baseline.prompt_version : 'not pinned')),
          data.dataset.warnings?.length
            ? el('p', { class: 'help', style: 'color:var(--warn);margin-top:12px', text: `${data.dataset.warnings.length} dataset lint warning(s) — see the dataset page.` })
            : null,
          el('p', { class: 'help', style: 'margin-top:12px' },
            `Warn at ${data.thresholds.warn_pass_rate_drop}pp, block at ${data.thresholds.critical_pass_rate_drop}pp.`)))),
  ));
}

function headline(cmp) {
  const n = cmp.regressions?.length ?? 0;
  const i = cmp.improvements?.length ?? 0;
  if (cmp.status === 'fail') return `${n} regression${n === 1 ? '' : 's'} — merge would be blocked`;
  if (cmp.status === 'warn') return `${n} regression${n === 1 ? '' : 's'} — review before merging`;
  if (i > 0 && n === 0) return `${i} improvement${i === 1 ? '' : 's'}, no regressions`;
  return 'No regression above threshold';
}

const stat = (k, v, d) => el('div', { class: 'stat' },
  el('div', { class: 'k', text: k }),
  el('div', { class: 'v', text: v }),
  el('div', { class: 'd' }, d));

const kv = (k, v) => el('div', {}, el('dt', { text: k }), el('dd', { text: v }));

export { when };
