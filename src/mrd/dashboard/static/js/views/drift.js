import { api } from '../api.js';
import { badge, el, lineChart, mount, pct, skeleton } from '../ui.js';

export async function driftView(root) {
  mount(root, el('div', { class: 'page' }, skeleton(5)));
  const drift = await api.drift('simulated');

  const signals = [
    ['Absolute floor', `${pct(drift.current_average)} vs ${pct(drift.floor)} floor`,
      drift.current_average < drift.floor],
    ['Window shift', drift.previous_average === null
      ? 'needs two full windows'
      : `${pct(drift.previous_average)} → ${pct(drift.current_average)} (${drift.window_delta >= 0 ? '+' : ''}${drift.window_delta} pp)`,
      drift.previous_average !== null && drift.window_delta <= -2],
    ['Internal slope', `${drift.slope_per_run >= 0 ? '+' : ''}${drift.slope_per_run} pp per run`,
      drift.slope_per_run * drift.window <= -2],
  ];

  mount(root, el('div', { class: 'page' },
    el('div', { class: 'card', style: 'margin-bottom:14px' },
      el('div', { class: 'card-h' },
        el('div', { style: 'display:flex;gap:10px;align-items:center' },
          drift.triggered ? badge('slow drift', 'b-warn') : badge('stable', 'b-ok'),
          el('h2', { style: 'font-size:14px', text: `${drift.window}-run moving average` })),
        el('span', { class: 'sub', text: `${drift.runs_considered} run(s) on record` })),
      el('p', { class: 'muted', style: 'font-size:12.5px;max-width:74ch' },
        'Per-run diffing cannot see gradual decay: ten runs that each lose half a point never trip a three-point threshold. This evaluates a window instead of a pair, on three independent signals.'),
      el('ul', { class: 'muted', style: 'margin:12px 0 0;padding-left:18px;font-size:12.5px' },
        ...drift.reasons.map((r) => el('li', { text: r, style: 'margin:4px 0' })))),

    el('div', { class: 'g3', style: 'display:grid;gap:14px;margin-bottom:14px' },
      ...signals.map(([name, detail, fired]) => el('div', { class: 'card' },
        el('div', { style: 'display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px' },
          el('h3', { style: 'font-size:13px', text: name }),
          fired ? badge('fired', 'b-warn') : badge('clear', 'b-neutral')),
        el('p', { class: 'mono dim', style: 'font-size:12px', text: detail })))),

    el('div', { class: 'card' },
      el('div', { class: 'card-h' },
        el('h3', { text: 'Pass rate over time' }),
        el('span', { class: 'sub', text: 'hover a point for its run ID' })),
      drift.series?.length > 1
        ? lineChart(drift.series, { floor: drift.floor, danger: drift.triggered, height: 230 })
        : el('p', { class: 'dim', style: 'font-size:12.5px', text: `Only ${drift.runs_considered} run(s) recorded. Drift needs at least ${drift.window} to say anything meaningful.` })),
  ));
}
