import { api } from '../api.js';
import {
  badge, closeDrawer, confirmAction, el, emptyState, mount, notice, openDrawer,
  skeleton, toast, truncate, when,
} from '../ui.js';

const DIFFICULTY_STYLE = { easy: 'b-neutral', medium: 'b-neutral', hard: 'b-info', adversarial: 'b-warn' };

export async function datasetView(root) {
  mount(root, el('div', { class: 'page' }, skeleton(8)));
  const [dataset, options] = await Promise.all([api.dataset(), api.options()]);

  const filters = { q: '', category: '', difficulty: '', ambiguous: false };
  const host = el('div');

  const search = el('input', { type: 'search', placeholder: 'Search id, email text, notes' });
  const category = el('select', {}, el('option', { value: '' }, 'All categories'),
    ...options.categories.map((c) => el('option', { value: c }, c)));
  const difficulty = el('select', {}, el('option', { value: '' }, 'All difficulties'),
    ...options.difficulties.map((d) => el('option', { value: d }, d)));
  const ambiguous = el('input', { type: 'checkbox' });

  const apply = () => {
    filters.q = search.value.trim().toLowerCase();
    filters.category = category.value;
    filters.difficulty = difficulty.value;
    filters.ambiguous = ambiguous.checked;
    draw();
  };
  search.addEventListener('input', apply);
  [category, difficulty, ambiguous].forEach((c) => c.addEventListener('change', apply));

  function draw() {
    const rows = dataset.cases.filter((c) =>
      (!filters.category || c.expected_category === filters.category)
      && (!filters.difficulty || c.expected_difficulty === filters.difficulty)
      && (!filters.ambiguous || c.acceptable_categories.length > 0)
      && (!filters.q
        || c.id.toLowerCase().includes(filters.q)
        || c.input.toLowerCase().includes(filters.q)
        || c.notes.toLowerCase().includes(filters.q)));

    if (!rows.length) {
      mount(host, emptyState('No cases match', 'Loosen the filters, or add a case that covers this gap.',
        el('button', { class: 'btn btn-primary btn-sm', onclick: () => openCaseForm(dataset, options, null, root) }, 'Add case')));
      return;
    }

    mount(host,
      el('p', { class: 'count', style: 'margin-bottom:10px', text: `${rows.length} of ${dataset.total} cases` }),
      el('div', { class: 'tbl-wrap' }, el('table', {},
        el('thead', {}, el('tr', {},
          el('th', { text: 'Case' }), el('th', { text: 'Email' }), el('th', { text: 'Expected' }),
          el('th', { text: 'Difficulty' }), el('th', { text: '' }))),
        el('tbody', {}, ...rows.map((c) => el('tr', {},
          el('td', {},
            el('span', { class: 'mono', style: 'font-size:11.5px', text: c.id }),
            c.acceptable_categories.length
              ? el('span', { class: 'cell-2', text: `also accepts ${c.acceptable_categories.join(', ')}` })
              : null),
          el('td', { style: 'max-width:380px' },
            el('span', { style: 'font-size:12.5px', text: truncate(c.input, 96) }),
            el('span', { class: 'cell-2', text: truncate(c.notes, 78) })),
          el('td', { class: 'mono', style: 'font-size:11.5px', text: c.expected_category }),
          el('td', {}, badge(c.expected_difficulty, DIFFICULTY_STYLE[c.expected_difficulty] || 'b-neutral')),
          el('td', { style: 'white-space:nowrap' },
            el('button', { class: 'btn btn-sm', onclick: () => openCaseDetail(c, dataset, options, root) }, 'Open'))))))));
  }

  mount(root, el('div', { class: 'page' },
    el('div', { class: 'toolbar' },
      el('div', {},
        el('h2', { style: 'font-size:15px' }, `Golden dataset v${dataset.version}`),
        el('p', { class: 'dim', style: 'font-size:12px', text: `${dataset.total} cases · fingerprint ${dataset.fingerprint}` })),
      el('button', { class: 'btn btn-primary btn-sm', onclick: () => openCaseForm(dataset, options, null, root) }, 'Add case')),

    notice('Editing changes the eval bar.',
      'Any change to a case bumps the dataset version and its fingerprint. Runs are only ever compared within one fingerprint, so every stored baseline stops applying — re-run and re-pin before trusting a verdict.'),

    dataset.warnings?.length
      ? el('div', { class: 'card', style: 'margin-top:14px' },
        el('h3', { style: 'font-size:13px;color:var(--warn);margin-bottom:8px', text: `${dataset.warnings.length} lint warning(s)` }),
        el('ul', { class: 'muted', style: 'margin:0;padding-left:18px;font-size:12.5px' },
          ...dataset.warnings.map((w) => el('li', { text: w, style: 'margin:3px 0' }))))
      : null,

    el('div', { class: 'stats', style: 'margin:14px 0' },
      ...Object.entries(dataset.by_category).map(([k, v]) =>
        el('div', { class: 'stat' }, el('div', { class: 'k', text: k }), el('div', { class: 'v', text: String(v) })))),

    el('div', { class: 'filters' },
      el('div', { class: 'field grow' }, el('label', {}, 'Search'), search),
      el('div', { class: 'field' }, el('label', {}, 'Category'), category),
      el('div', { class: 'field' }, el('label', {}, 'Difficulty'), difficulty),
      el('div', { class: 'field' }, el('label', {}, 'Ambiguous'),
        el('label', { class: 'check' }, ambiguous, 'Has a second label'))),
    host));

  draw();
}

async function openCaseDetail(c, dataset, options, root) {
  openDrawer(c.id, el('div', {}, skeleton(3)));
  let history = [];
  try { ({ history } = await api.caseHistory(c.id)); } catch { /* history is optional context */ }

  mount(document.getElementById('drawer-body'),
    el('div', { class: 'field' }, el('label', {}, 'Email'),
      el('pre', { class: 'block', text: c.input })),
    el('div', { class: 'kv', style: 'margin-bottom:16px' },
      kv('Expected', c.expected_category),
      kv('Also accepts', c.acceptable_categories.join(', ') || 'none'),
      kv('Difficulty', c.expected_difficulty)),
    el('div', { class: 'field' }, el('label', {}, 'Ideal summary'), el('p', { style: 'font-size:12.5px', text: c.ideal_summary })),
    el('div', { class: 'field' }, el('label', {}, 'Why this case exists'), el('p', { class: 'muted', style: 'font-size:12.5px', text: c.notes })),

    el('div', { class: 'field' },
      el('label', {}, `Verdict history (${history.length})`),
      history.length
        ? el('div', { class: 'tbl-wrap' }, el('table', { style: 'min-width:0' },
          el('tbody', {}, ...history.slice(0, 12).map((h) => el('tr', {},
            el('td', { class: 'mono', style: 'font-size:11px', text: h.prompt_version }),
            el('td', { class: 'dim', style: 'font-size:11px', text: when(h.started_at) }),
            el('td', { class: 'mono', style: 'font-size:11px', text: h.predicted_category || '—' }),
            el('td', {}, badge(h.passed ? 'pass' : 'fail', h.passed ? 'b-ok' : 'b-fail')))))))
        : el('p', { class: 'dim', style: 'font-size:12px', text: 'This case has not been scored in any stored run yet.' })),

    el('div', { class: 'drawer-actions' },
      el('button', { class: 'btn btn-danger', onclick: () => confirmDelete(c, dataset, root) }, 'Delete'),
      el('button', { class: 'btn', onclick: closeDrawer }, 'Close'),
      el('button', { class: 'btn btn-primary', onclick: () => openCaseForm(dataset, options, c, root) }, 'Edit')));
}

function openCaseForm(dataset, options, existing, root) {
  const f = {
    id: el('input', { value: existing?.id || '', placeholder: 'bil-017', required: true }),
    input: el('textarea', { placeholder: 'Paste the customer email exactly as it arrived. Do not clean it up.' }),
    ideal_summary: el('textarea', { style: 'min-height:64px', placeholder: 'One sentence naming what the customer wants.' }),
    notes: el('textarea', { style: 'min-height:64px', placeholder: 'Why is this case in the set? What does it protect against?' }),
    expected_category: el('select', {}, ...options.categories.map((c) => el('option', { value: c }, c))),
    expected_difficulty: el('select', {}, ...options.difficulties.map((d) => el('option', { value: d }, d))),
  };
  f.input.value = existing?.input || '';
  f.ideal_summary.value = existing?.ideal_summary || '';
  f.notes.value = existing?.notes || '';
  if (existing) {
    f.expected_category.value = existing.expected_category;
    f.expected_difficulty.value = existing.expected_difficulty;
  }

  const accepts = options.categories.map((c) => {
    const box = el('input', { type: 'checkbox', value: c });
    box.checked = existing?.acceptable_categories?.includes(c) || false;
    return el('label', { class: 'check' }, box, c);
  });

  const errorHost = el('div');
  const save = el('button', { class: 'btn btn-primary' }, existing ? 'Save changes' : 'Add case');

  save.addEventListener('click', async () => {
    const acceptable = accepts.map((l) => l.querySelector('input')).filter((b) => b.checked).map((b) => b.value)
      .filter((c) => c !== f.expected_category.value);

    const payload = {
      id: f.id.value.trim(),
      input: f.input.value.trim(),
      expected_category: f.expected_category.value,
      ideal_summary: f.ideal_summary.value.trim(),
      expected_difficulty: f.expected_difficulty.value,
      notes: f.notes.value.trim(),
      acceptable_categories: acceptable,
      expected_fingerprint: dataset.fingerprint,
    };

    const problems = validate(payload);
    Object.entries(f).forEach(([key, node]) => node.setAttribute('aria-invalid', problems[key] ? 'true' : 'false'));
    mount(errorHost, ...Object.values(problems).map((m) => el('p', { class: 'err', text: m })));
    if (Object.keys(problems).length) return;

    save.disabled = true;
    try {
      const result = existing
        ? await api.updateCase(existing.id, payload)
        : await api.createCase(payload);
      closeDrawer();
      toast(`Case ${result.action}`,
        `Dataset v${result.version.from} → v${result.version.to}. ${result.baseline_invalidated ? 'The pinned baseline no longer applies.' : ''}`,
        'ok');
      datasetView(root);
    } catch (error) {
      save.disabled = false;
      mount(errorHost, el('p', { class: 'err', text: error.message }));
    }
  });

  openDrawer(existing ? `Edit ${existing.id}` : 'Add a case',
    el('div', { class: 'field' }, el('label', {}, 'Case ID'), f.id,
      el('p', { class: 'help', text: 'Lowercase, stable, prefixed by category — bil-, tec-, acc-, gen-.' })),
    el('div', { class: 'field' }, el('label', {}, 'Customer email'), f.input),
    el('div', { class: 'field' }, el('label', {}, 'Expected category'), f.expected_category),
    el('div', { class: 'field' }, el('label', {}, 'Also acceptable'), el('div', { class: 'checks' }, ...accepts),
      el('p', { class: 'help', text: 'Only for genuine ambiguity — where two support leads would disagree. Not an escape hatch for a case the model keeps failing.' })),
    el('div', { class: 'field' }, el('label', {}, 'Ideal summary'), f.ideal_summary,
      el('p', { class: 'help', text: 'The judge scores candidates against this, so it must name the specific request.' })),
    el('div', { class: 'field' }, el('label', {}, 'Difficulty'), f.expected_difficulty),
    el('div', { class: 'field' }, el('label', {}, 'Notes'), f.notes,
      el('p', { class: 'help', text: 'Mandatory. A case nobody can justify is a case nobody will maintain.' })),
    errorHost,
    el('div', { class: 'drawer-actions' },
      el('button', { class: 'btn', onclick: closeDrawer }, 'Cancel'), save));
}

function validate(p) {
  const problems = {};
  if (!/^[a-z0-9][a-z0-9\-_]{1,63}$/.test(p.id)) problems.id = 'Lowercase letters, digits, hyphens and underscores only; at least 2 characters.';
  if (p.input.length < 1) problems.input = 'The email text is required.';
  if (p.ideal_summary.split(/\s+/).filter(Boolean).length < 5) problems.ideal_summary = 'Write at least five words — a terse reference cannot be judged against.';
  if (p.notes.split(/\s+/).filter(Boolean).length < 5) problems.notes = 'Say why this case exists, in at least five words.';
  return problems;
}

function confirmDelete(c, dataset, root) {
  confirmAction('Delete this case?',
    `${c.id} will be removed and the dataset version bumped. Every stored baseline stops applying, because the fingerprint changes.`,
    'Delete case',
    async () => {
      try {
        const result = await api.deleteCase(c.id, dataset.fingerprint);
        toast('Case deleted', `Dataset v${result.version.from} → v${result.version.to}.`, 'ok');
        datasetView(root);
      } catch (error) {
        toast('Could not delete', error.message, 'err');
      }
    });
}

const kv = (k, v) => el('div', {}, el('dt', { text: k }), el('dd', { text: v }));
