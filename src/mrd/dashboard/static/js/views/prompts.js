import { api } from '../api.js';
import { badge, el, mount, openDrawer, skeleton, when } from '../ui.js';

export async function promptsView(root) {
  mount(root, el('div', { class: 'page' }, skeleton(5)));
  const { prompts } = await api.prompts();
  const newest = prompts[prompts.length - 1];

  mount(root, el('div', { class: 'page' },
    el('p', { class: 'muted', style: 'font-size:12.5px;margin-bottom:14px;max-width:70ch' },
      'These files are the artifact CI runs against. The fingerprint covers only the fields that change model behaviour, so editing a comment or bumping a version string does not read as a behaviour change.'),

    el('div', { class: 'tbl-wrap' }, el('table', {},
      el('thead', {}, el('tr', {},
        el('th', { text: 'File' }), el('th', { text: 'Version' }), el('th', { text: 'Fingerprint' }),
        el('th', { text: 'Model' }), el('th', { class: 'num', text: 'Prompt size' }),
        el('th', { class: 'num', text: 'Few-shot' }), el('th', { class: 'num', text: 'Max out' }), el('th', { text: '' }))),
      el('tbody', {}, ...prompts.map((p) => el('tr', {},
        el('td', {},
          el('span', { class: 'mono', style: 'font-size:11.5px', text: p.file }),
          el('span', { class: 'cell-2', text: when(p.created_at) })),
        el('td', {}, el('span', { class: 'mono', style: 'font-size:11.5px', text: p.version }),
          p.file === newest?.file ? el('span', { class: 'cell-2' }, badge('newest', 'b-ok')) : null),
        el('td', { class: 'mono dim', style: 'font-size:11px', text: p.fingerprint }),
        el('td', { class: 'mono', style: 'font-size:11.5px', text: p.model }),
        el('td', { class: 'num', text: `${p.system_prompt_chars} ch` }),
        el('td', { class: 'num', text: String(p.few_shot.length) }),
        el('td', { class: 'num', text: String(p.max_output_tokens) }),
        el('td', {}, el('button', { class: 'btn btn-sm', onclick: () => openPrompt(p) }, 'View'))))))),
  ));
}

function openPrompt(p) {
  openDrawer(`${p.file} — ${p.version}`,
    el('div', { class: 'kv', style: 'margin-bottom:16px' },
      ...Object.entries({
        Version: p.version, Fingerprint: p.fingerprint, Model: p.model,
        Temperature: String(p.temperature), 'Max output tokens': String(p.max_output_tokens),
        Created: when(p.created_at),
      }).map(([k, v]) => el('div', {}, el('dt', { text: k }), el('dd', { text: v })))),

    p.notes ? el('div', { class: 'field' }, el('label', {}, 'Notes'),
      el('p', { class: 'muted', style: 'font-size:12.5px', text: p.notes })) : null,

    el('div', { class: 'field' }, el('label', {}, 'System prompt'),
      el('pre', { class: 'block', text: p.system_prompt })),

    el('div', { class: 'field' },
      el('label', {}, `Few-shot examples (${p.few_shot.length})`),
      p.few_shot.length
        ? el('div', {}, ...p.few_shot.map((e, i) => el('div', { class: 'diff', style: 'margin-bottom:9px' },
          el('div', { class: 'diff-h' },
            el('span', { class: 'mono', style: 'font-size:11px', text: `example ${i + 1}` }),
            badge(e.category, 'b-neutral')),
          el('pre', { class: 'block', style: 'margin-bottom:8px', text: e.email.trim() }),
          el('p', { style: 'font-size:12.5px' }, el('b', { class: 'dim' }, 'summary: '), e.summary))))
        : el('p', { class: 'dim', style: 'font-size:12.5px', text: 'None — this prompt relies on instructions alone.' })));
}
