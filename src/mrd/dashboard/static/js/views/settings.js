import { api } from '../api.js';
import { badge, confirmAction, el, mount, skeleton, toast, when } from '../ui.js';

const EXPLAIN = {
  min_summary_relevance: 'Judge score a summary needs to pass, 1–5.',
  warn_pass_rate_drop: 'Points of pass rate that raise a warning.',
  critical_pass_rate_drop: 'Points that block the merge.',
  min_absolute_pass_rate: 'Hard floor regardless of the delta. 0 disables it.',
  significance_alpha: 'Threshold for the exact McNemar test.',
  require_significance_for_warn: 'Downgrade a warning whose flips are statistically indistinguishable from noise. Critical never downgrades.',
  max_p95_latency_increase_ms: 'p95 latency rise that counts as a regression.',
  max_cost_increase_pct: 'Cost rise that counts as a regression.',
  drift_window: 'Runs in the moving average.',
  drift_window_drop: 'Window-over-window drop that fires slow drift.',
  drift_floor_pass_rate: 'Absolute floor for the moving average.',
};

export async function settingsView(root) {
  mount(root, el('div', { class: 'page' }, skeleton(6)));
  const [health, thresholds, baseline] = await Promise.all([
    api.health(), api.thresholds(), api.baseline('simulated'),
  ]);

  const clear = el('button', { class: 'btn btn-sm btn-danger' }, 'Unpin');
  clear.disabled = !baseline.baseline;
  clear.addEventListener('click', () => confirmAction(
    'Unpin the baseline?',
    'New runs will fall back to comparing against the most recent run using a different prompt. That is a weaker guarantee: re-running a broken candidate can then compare against another broken run.',
    'Unpin baseline',
    async () => {
      try {
        await api.clearBaseline('simulated');
        toast('Baseline unpinned', '', 'ok');
        settingsView(root);
      } catch (error) { toast('Could not unpin', error.message, 'err'); }
    },
  ));

  mount(root, el('div', { class: 'page' },
    el('div', { class: 'card', style: 'margin-bottom:14px' },
      el('div', { class: 'card-h' },
        el('h2', { style: 'font-size:14px' }, 'Baseline'),
        clear),
      baseline.baseline
        ? el('div', { class: 'kv' },
          kv('Run', baseline.baseline.run_id),
          kv('Prompt', baseline.baseline.prompt_version),
          kv('Pass rate', `${baseline.baseline.pass_rate.toFixed(1)}%`),
          kv('Recorded', when(baseline.baseline.started_at)))
        : el('p', { class: 'muted', style: 'font-size:12.5px' },
          'No baseline pinned. Open a run and pin it to make every future comparison measure against it.')),

    el('div', { class: 'card', style: 'margin-bottom:14px' },
      el('div', { class: 'card-h' },
        el('h2', { style: 'font-size:14px' }, 'Thresholds'),
        el('span', { class: 'sub', text: 'read-only — edit config/thresholds.yaml' })),
      el('p', { class: 'muted', style: 'font-size:12.5px;margin-bottom:14px;max-width:72ch' },
        'These live in a version-controlled file on purpose. Changing what blocks a merge should go through code review like any other production config, not through a form.'),
      el('div', { class: 'tbl-wrap' }, el('table', {},
        el('thead', {}, el('tr', {},
          el('th', { text: 'Setting' }), el('th', { class: 'num', text: 'Value' }), el('th', { text: 'Effect' }))),
        el('tbody', {}, ...Object.entries(thresholds).map(([k, v]) => el('tr', {},
          el('td', { class: 'mono', style: 'font-size:11.5px', text: k }),
          el('td', { class: 'num', text: String(v) }),
          el('td', { class: 'muted', style: 'font-size:12px', text: EXPLAIN[k] || '' }))))))),

    el('div', { class: 'card' },
      el('h2', { style: 'font-size:14px;margin-bottom:12px' }, 'Environment'),
      el('div', { class: 'kv' },
        kv('Version', health.version),
        kv('Dataset file', health.dataset_path),
        kv('Run store', health.db_path),
        kvNode('OPENAI_API_KEY', health.openai_key_present
          ? badge('set', 'b-ok') : badge('not set', 'b-neutral')),
        kvNode('SLACK_WEBHOOK_URL', health.slack_webhook_present
          ? badge('set', 'b-ok') : badge('not set', 'b-neutral'))),
      el('p', { class: 'help', style: 'margin-top:14px' },
        health.openai_key_present
          ? 'Real-model runs are available. They cost money — roughly a cent per full run on gpt-4o-mini.'
          : 'Without an API key only the simulated provider is available. Its scores exercise the pipeline but are not evidence about production quality.')),
  ));
}

const kv = (k, v) => el('div', {}, el('dt', { text: k }), el('dd', { text: v }));
const kvNode = (k, node) => el('div', {}, el('dt', { text: k }), el('dd', {}, node));
