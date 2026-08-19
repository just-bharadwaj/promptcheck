import { api } from '../api.js';
import { ago, badge, el, emptyState, mount, pct, skeleton, usd, when } from '../ui.js';

export async function runsView(root) {
  mount(root, el('div', { class: 'page' }, skeleton(8)));
  const [{ runs }, { prompts }] = await Promise.all([api.runs({ limit: 200 }), api.prompts()]);

  const filters = { provider: '', prompt_version: '', q: '' };
  const tableHost = el('div');

  const providerSelect = el('select', {},
    el('option', { value: '' }, 'All providers'),
    el('option', { value: 'simulated' }, 'simulated'),
    el('option', { value: 'openai' }, 'openai'));
  const promptSelect = el('select', {},
    el('option', { value: '' }, 'All prompts'),
    ...[...new Set(prompts.map((p) => p.version))].map((v) => el('option', { value: v }, v)));
  const search = el('input', { type: 'search', placeholder: 'Search run ID or git sha' });

  const apply = () => {
    filters.provider = providerSelect.value;
    filters.prompt_version = promptSelect.value;
    filters.q = search.value.trim().toLowerCase();
    draw();
  };
  [providerSelect, promptSelect].forEach((s) => s.addEventListener('change', apply));
  search.addEventListener('input', apply);

  function draw() {
    const rows = runs.filter((r) =>
      (!filters.provider || r.provider === filters.provider)
      && (!filters.prompt_version || r.prompt_version === filters.prompt_version)
      && (!filters.q || r.run_id.toLowerCase().includes(filters.q) || (r.git_sha || '').toLowerCase().includes(filters.q)));

    if (!rows.length) {
      mount(tableHost, emptyState('No runs match', 'Loosen the filters, or run a new evaluation.'));
      return;
    }

    mount(tableHost,
      el('p', { class: 'count', style: 'margin-bottom:10px', text: `${rows.length} of ${runs.length} runs` }),
      el('div', { class: 'tbl-wrap' },
        el('table', {},
          el('thead', {}, el('tr', {},
            el('th', { text: 'Run' }), el('th', { text: 'Prompt' }), el('th', { text: 'Provider' }),
            el('th', { class: 'num', text: 'Pass' }), el('th', { class: 'num', text: 'Strict' }),
            el('th', { class: 'num', text: 'Rel.' }), el('th', { class: 'num', text: 'Errors' }),
            el('th', { class: 'num', text: 'Cost' }), el('th', { text: '' }))),
          el('tbody', {}, ...rows.map((run) => el('tr', { dataset: { href: `#/runs/${run.run_id}` } },
            el('td', {},
              el('span', { class: 'mono', style: 'font-size:11.5px', text: run.run_id }),
              el('span', { class: 'cell-2', text: `${when(run.started_at)} · ${ago(run.started_at)}` })),
            el('td', {},
              el('span', { class: 'mono', style: 'font-size:11.5px', text: run.prompt_version }),
              el('span', { class: 'cell-2', text: run.model })),
            el('td', {}, badge(run.provider, run.provider === 'openai' ? 'b-info' : 'b-neutral')),
            el('td', { class: 'num', text: pct(run.summary.pass_rate) }),
            el('td', { class: 'num', text: pct(run.summary.category_accuracy) }),
            el('td', { class: 'num', text: Number(run.summary.mean_summary_relevance).toFixed(2) }),
            el('td', { class: 'num', style: run.summary.errors ? 'color:var(--fail)' : '', text: String(run.summary.errors) }),
            el('td', { class: 'num', text: usd(run.summary.total_cost_usd) }),
            el('td', {}, run.is_baseline ? badge('baseline', 'b-info') : null)))))));
  }

  mount(root, el('div', { class: 'page' },
    el('div', { class: 'filters' },
      el('div', { class: 'field grow' }, el('label', {}, 'Search'), search),
      el('div', { class: 'field' }, el('label', {}, 'Provider'), providerSelect),
      el('div', { class: 'field' }, el('label', {}, 'Prompt'), promptSelect)),
    tableHost));

  draw();
}
