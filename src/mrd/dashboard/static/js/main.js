// Router, chrome, and the evaluation-run panel.

import { api, ApiError, isStatic } from './api.js';
import { closeDrawer, el, errorState, mount, openDrawer, toast, when } from './ui.js';
import { overviewView } from './views/overview.js';
import { runsView } from './views/runs.js';
import { runDetailView } from './views/run.js';
import { datasetView } from './views/dataset.js';
import { promptsView } from './views/prompts.js';
import { driftView } from './views/drift.js';
import { settingsView } from './views/settings.js';

const main = document.getElementById('main');

const ROUTES = [
  { pattern: /^\/$/, title: 'Overview', view: overviewView },
  { pattern: /^\/runs$/, title: 'Runs', view: runsView },
  { pattern: /^\/runs\/(.+)$/, title: 'Run detail', view: runDetailView },
  { pattern: /^\/dataset$/, title: 'Golden dataset', view: datasetView },
  { pattern: /^\/prompts$/, title: 'Prompts', view: promptsView },
  { pattern: /^\/drift$/, title: 'Drift', view: driftView },
  { pattern: /^\/settings$/, title: 'Settings', view: settingsView },
];

export const state = { provider: 'simulated', options: null };

function currentPath() {
  const hash = window.location.hash.replace(/^#/, '');
  return hash || '/';
}

async function render() {
  const path = currentPath();
  const route = ROUTES.find((r) => r.pattern.test(path));

  document.querySelectorAll('[data-nav]').forEach((a) => {
    const active = a.dataset.nav === path || (a.dataset.nav === '/runs' && path.startsWith('/runs/'));
    if (active) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
  document.getElementById('side').classList.remove('open');
  document.getElementById('menu-toggle').setAttribute('aria-expanded', 'false');

  if (!route) {
    document.getElementById('page-title').textContent = 'Not found';
    mount(main, el('div', { class: 'empty' },
      el('h3', { text: 'No such page' }),
      el('p', { text: `Nothing is routed at ${path}.` }),
      el('a', { class: 'btn btn-sm', href: '#/' }, 'Back to overview')));
    return;
  }

  document.getElementById('page-title').textContent = route.title;
  const params = (route.pattern.exec(path) || []).slice(1).map(decodeURIComponent);
  try {
    await route.view(main, ...params);
  } catch (error) {
    mount(main, errorState(error instanceof ApiError ? error : new ApiError(0, String(error)), render));
  }
  main.focus({ preventScroll: true });
  window.scrollTo(0, 0);
}

// -- chrome -----------------------------------------------------------------

async function refreshChrome() {
  const chip = document.getElementById('health-chip');
  const dot = chip.querySelector('.pulse');
  const text = document.getElementById('health-text');
  try {
    const health = await api.health();
    dot.className = 'pulse on';
    text.textContent = `v${health.version}`;
    chip.title = `dataset: ${health.dataset_path}\nOPENAI_API_KEY: ${health.openai_key_present ? 'set' : 'not set'}`;
  } catch {
    dot.className = 'pulse bad';
    text.textContent = 'offline';
    return;
  }
  try {
    const [dataset, baseline] = await Promise.all([api.dataset(), api.baseline(state.provider)]);
    document.getElementById('side-dataset').textContent = `v${dataset.version} · ${dataset.total} cases`;
    const chipEl = document.getElementById('side-baseline').querySelector('.val');
    chipEl.textContent = baseline.baseline ? baseline.baseline.prompt_version : 'not pinned';
    chipEl.title = baseline.baseline ? `${baseline.baseline.run_id} · ${when(baseline.baseline.started_at)}` : '';
  } catch { /* chrome is decoration; a failure here must not blank the page */ }
}

// -- run panel --------------------------------------------------------------

let pollTimer = null;

async function openRunPanel() {
  let prompts = [];
  let options = { openai_available: false };
  try {
    [{ prompts }, options] = await Promise.all([api.prompts(), api.options()]);
  } catch (error) {
    toast('Could not load prompts', error.message, 'err');
    return;
  }

  const promptSelect = el('select', { id: 'jp' },
    ...prompts.map((p) => el('option', { value: p.file }, `${p.file} — ${p.version}`)));
  promptSelect.value = prompts[prompts.length - 1]?.file || '';

  const providerSelect = el('select', { id: 'jpv' },
    el('option', { value: 'simulated' }, 'simulated — offline, free'),
    el('option', { value: 'openai', disabled: !options.openai_available },
      options.openai_available ? 'openai — real model, costs money' : 'openai — OPENAI_API_KEY not set'));

  const judge = el('input', { type: 'checkbox', checked: true });
  const status = el('div');

  const start = el('button', { class: 'btn btn-primary' }, 'Start evaluation');
  start.addEventListener('click', async () => {
    start.disabled = true;
    try {
      const job = await api.startJob({
        prompt_file: promptSelect.value,
        provider: providerSelect.value,
        use_judge: judge.checked,
      });
      trackJob(job.id, status, start);
    } catch (error) {
      start.disabled = false;
      mount(status, errorState(error));
    }
  });

  openDrawer('Run evaluation',
    el('div', { class: 'field' }, el('label', { for: 'jp' }, 'Prompt version'), promptSelect,
      el('p', { class: 'help', text: 'The newest prompt is selected by default — the same one CI would run.' })),
    el('div', { class: 'field' }, el('label', { for: 'jpv' }, 'Provider'), providerSelect,
      el('p', { class: 'help', text: 'Simulated runs are free and never compared against real-model runs.' })),
    el('div', { class: 'field' },
      el('label', {}, 'Summary judge'),
      el('label', { class: 'check' }, judge, 'Score summary relevance (1–5)'),
      el('p', { class: 'help', text: 'Disabling it scores category match only, and roughly halves the calls.' })),
    status,
    el('div', { class: 'drawer-actions' },
      el('button', { class: 'btn', onclick: closeDrawer }, 'Close'), start));
}

function trackJob(jobId, container, startButton) {
  const bar = el('i', { style: 'transform:scaleX(0)' });
  const label = el('p', { class: 'help', text: 'starting…' });
  const log = el('pre', { class: 'log', text: '' });
  const cancel = el('button', { class: 'btn btn-sm btn-danger' }, 'Cancel');
  cancel.addEventListener('click', async () => {
    await api.cancelJob(jobId);
    toast('Cancelling', 'The run will stop after the current case.');
  });

  mount(container,
    el('div', { style: 'margin-top:6px' },
      el('div', { class: 'progress' }, bar), label, log,
      el('div', { style: 'margin-top:10px' }, cancel)));

  clearInterval(pollTimer);
  pollTimer = setInterval(async () => {
    let job;
    try {
      job = await api.job(jobId);
    } catch (error) {
      clearInterval(pollTimer);
      mount(container, errorState(error));
      return;
    }
    bar.style.transform = `scaleX(${job.percent / 100})`;
    label.textContent = `${job.state} · ${job.completed}/${job.total} cases`;
    log.textContent = job.log.join('\n');
    log.scrollTop = log.scrollHeight;

    if (['done', 'failed', 'cancelled'].includes(job.state)) {
      clearInterval(pollTimer);
      cancel.remove();
      startButton.disabled = false;
      if (job.state === 'done') {
        toast('Evaluation finished', `Run ${job.run_id} stored.`, 'ok');
        container.append(el('a', { class: 'btn btn-sm', href: `#/runs/${job.run_id}`, onclick: closeDrawer, style: 'margin-top:10px' }, 'Open the run'));
        refreshChrome();
        if (currentPath() === '/' || currentPath() === '/runs') render();
      } else if (job.state === 'failed') {
        toast('Evaluation failed', job.error || 'See the log.', 'err');
      }
    }
  }, 600);
}


// -- static demo mode -------------------------------------------------------

function applyStaticMode() {
  if (!isStatic()) return;
  const runButton = document.getElementById('run-eval');
  runButton.replaceWith(el('a', {
    class: 'btn', href: 'https://github.com/just-bharadwaj/promptcheck',
    target: '_blank', rel: 'noopener',
  }, 'View source'));

  document.querySelector('.body').insertBefore(
    el('div', { class: 'static-banner' },
      el('strong', {}, 'Read-only demo. '),
      'A frozen snapshot of a real evaluation run, served as static files — there is no '
      + 'backend here, so running evaluations and editing the dataset are disabled. '
      + 'Clone the repo and run ',
      el('code', {}, 'mrd serve'),
      ' for the working console.'),
    document.getElementById('main'),
  );
}

// -- wiring -----------------------------------------------------------------

applyStaticMode();
if (!isStatic()) document.getElementById('run-eval').addEventListener('click', openRunPanel);
document.getElementById('drawer-close').addEventListener('click', closeDrawer);
document.getElementById('backdrop').addEventListener('click', closeDrawer);
document.getElementById('menu-toggle').addEventListener('click', (event) => {
  const side = document.getElementById('side');
  const open = side.classList.toggle('open');
  event.currentTarget.setAttribute('aria-expanded', String(open));
});
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && !document.getElementById('drawer').hidden) closeDrawer();
});
document.addEventListener('click', (event) => {
  const row = event.target.closest('tr[data-href]');
  if (row && !event.target.closest('button,a')) window.location.hash = row.dataset.href;
});

window.addEventListener('hashchange', render);
render();
refreshChrome();
setInterval(refreshChrome, 20000);
