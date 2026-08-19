// DOM helpers and the shared visual vocabulary.
// `el` builds nodes without innerHTML so nothing from the dataset or a model
// response is ever parsed as markup — golden-dataset text is untrusted input.

export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key === 'html') node.innerHTML = value; // only ever called with our own SVG
    else if (key.startsWith('on') && typeof value === 'function') node.addEventListener(key.slice(2), value);
    else if (key === 'dataset') Object.assign(node.dataset, value);
    else node.setAttribute(key, value === true ? '' : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child.nodeType ? child : document.createTextNode(String(child)));
  }
  return node;
}

export const frag = (...children) => {
  const f = document.createDocumentFragment();
  children.flat().filter(Boolean).forEach((c) => f.append(c));
  return f;
};

export const clear = (node) => { while (node.firstChild) node.removeChild(node.firstChild); };

export function mount(node, ...children) {
  clear(node);
  node.append(frag(...children));
  return node;
}

// -- formatting -------------------------------------------------------------

export const pct = (v, digits = 1) => `${Number(v ?? 0).toFixed(digits)}%`;
export const num = (v) => Number(v ?? 0).toLocaleString();
export const usd = (v) => `$${Number(v ?? 0).toFixed(4)}`;

export function when(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleString(undefined, {
    year: 'numeric', month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit',
  });
}

export function ago(iso) {
  if (!iso) return '';
  const seconds = (Date.now() - new Date(iso).getTime()) / 1000;
  if (Number.isNaN(seconds)) return '';
  const steps = [[60, 's'], [3600, 'm'], [86400, 'h'], [2592000, 'd']];
  if (seconds < 60) return 'just now';
  for (let i = 1; i < steps.length; i += 1) {
    if (seconds < steps[i][0]) return `${Math.floor(seconds / steps[i - 1][0])}${steps[i - 1][1]} ago`;
  }
  return `${Math.floor(seconds / 86400)}d ago`;
}

export const truncate = (text, n = 120) => {
  const flat = String(text ?? '').replace(/\s+/g, ' ').trim();
  return flat.length <= n ? flat : `${flat.slice(0, n - 1)}…`;
};

// -- visual vocabulary ------------------------------------------------------

const STATUS_CLASS = { pass: 'b-ok', warn: 'b-warn', fail: 'b-fail' };

export const badge = (text, variant = 'b-neutral') => el('span', { class: `badge ${variant}`, text });
export const statusBadge = (status) => badge(status || 'unknown', STATUS_CLASS[status] || 'b-neutral');

export function delta(value, { unit = 'pp', digits = 1, higherIsBetter = true } = {}) {
  const v = Number(value ?? 0);
  if (Math.abs(v) < 1e-9) return el('span', { class: 'delta-flat', text: '—' });
  const good = higherIsBetter ? v > 0 : v < 0;
  const text = `${v > 0 ? '+' : ''}${v.toFixed(digits)}${unit ? ` ${unit}` : ''}`;
  return el('span', { class: good ? 'delta-up' : 'delta-down', text });
}

export const icon = (path, size = 16) => el('span', {
  class: 'ico',
  style: `width:${size}px;height:${size}px`,
  html: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"
          stroke-linecap="round" stroke-linejoin="round">${path}</svg>`,
});

export const ICONS = {
  inbox: '<path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.4 5.5L2 12v6a2 2 0 002 2h16a2 2 0 002-2v-6l-3.4-6.5A2 2 0 0016.8 4H7.2a2 2 0 00-1.8 1.5z"/>',
  alert: '<circle cx="12" cy="12" r="9"/><path d="M12 8v5M12 16h.01"/>',
  check: '<path d="M20 6L9 17l-5-5"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  pin: '<path d="M12 17v5M9 3h6l-1 7 3 3H7l3-3-1-7z"/>',
};

// -- states -----------------------------------------------------------------

export function skeleton(rows = 5) {
  return el('div', {}, ...Array.from({ length: rows }, () => el('div', { class: 'skel skel-row' })));
}

export function emptyState(title, message, action) {
  return el('div', { class: 'empty' },
    icon(ICONS.inbox, 26),
    el('h3', { text: title }),
    el('p', { text: message }),
    action || null);
}

export function errorState(error, retry) {
  return el('div', { class: 'error-box' },
    el('h3', { text: error.status ? `Request failed (${error.status})` : 'Cannot reach the server' }),
    el('p', { text: error.message }),
    retry ? el('button', { class: 'btn btn-sm', style: 'margin-top:12px', onclick: retry }, 'Try again') : null);
}

export function notice(strongText, message) {
  return el('div', { class: 'notice' },
    icon(ICONS.alert, 16),
    el('div', {}, el('strong', { text: `${strongText} ` }), message));
}

// -- toasts, drawer ---------------------------------------------------------

export function toast(title, message = '', variant = '') {
  const node = el('div', { class: `toast ${variant}`, role: 'status' },
    el('strong', { text: title }), message ? el('span', { text: message }) : null);
  document.getElementById('toasts').append(node);
  setTimeout(() => {
    node.style.transition = 'opacity .3s, transform .3s';
    node.style.opacity = '0';
    node.style.transform = 'translateY(6px)';
    setTimeout(() => node.remove(), 320);
  }, variant === 'err' ? 7000 : 4200);
}

const drawer = () => document.getElementById('drawer');
const backdrop = () => document.getElementById('backdrop');
let lastFocused = null;

export function openDrawer(title, ...content) {
  lastFocused = document.activeElement;
  document.getElementById('drawer-title').textContent = title;
  mount(document.getElementById('drawer-body'), ...content);
  drawer().hidden = false;
  backdrop().hidden = false;
  const focusable = drawer().querySelector('input,select,textarea,button:not(#drawer-close)');
  (focusable || document.getElementById('drawer-close')).focus();
}

export function closeDrawer() {
  drawer().hidden = true;
  backdrop().hidden = true;
  clear(document.getElementById('drawer-body'));
  if (lastFocused && lastFocused.isConnected) lastFocused.focus();
}

export function confirmAction(title, message, confirmLabel, onConfirm) {
  openDrawer(title,
    el('p', { class: 'muted', text: message }),
    el('div', { class: 'drawer-actions' },
      el('button', { class: 'btn', onclick: closeDrawer }, 'Cancel'),
      el('button', {
        class: 'btn btn-danger',
        onclick: async () => { closeDrawer(); await onConfirm(); },
      }, confirmLabel)));
}

// -- charts -----------------------------------------------------------------

export function lineChart(series, { floor = null, danger = false, height = 190 } = {}) {
  const values = series.map((s) => (Array.isArray(s) ? s[1] : s));
  if (values.length < 2) {
    return el('p', { class: 'dim', style: 'font-size:12.5px', text: 'Needs at least two runs to plot a trend.' });
  }
  const W = 720;
  const pad = { l: 34, r: 12, t: 14, b: 22 };
  const bounds = [Math.min(...values, floor ?? Infinity) - 4, Math.max(...values, floor ?? -Infinity) + 4];
  const lo = Math.max(0, bounds[0]);
  const hi = Math.min(100, bounds[1]);
  const span = hi - lo || 1;
  const x = (i) => pad.l + ((W - pad.l - pad.r) * i) / (values.length - 1);
  const y = (v) => pad.t + (height - pad.t - pad.b) * (1 - (v - lo) / span);

  const ticks = [lo, lo + span / 2, hi]
    .map((v) => `<line class="gl" x1="${pad.l}" y1="${y(v)}" x2="${W - pad.r}" y2="${y(v)}"/>
                 <text x="0" y="${y(v) + 3.5}">${v.toFixed(0)}%</text>`).join('');
  const floorLine = floor !== null && floor >= lo && floor <= hi
    ? `<line class="fl" x1="${pad.l}" y1="${y(floor)}" x2="${W - pad.r}" y2="${y(floor)}"/>
       <text x="${W - pad.r}" y="${y(floor) - 5}" text-anchor="end" fill="var(--warn)">floor ${floor}%</text>` : '';
  const points = values.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ');
  const dots = values.map((v, i) => {
    const label = Array.isArray(series[i]) ? series[i][0] : `run ${i + 1}`;
    return `<circle cx="${x(i).toFixed(1)}" cy="${y(v).toFixed(1)}" r="${i === values.length - 1 ? 3.6 : 2.4}"
             fill="${danger ? 'var(--fail)' : 'var(--accent)'}"><title>${label}: ${v.toFixed(1)}%</title></circle>`;
  }).join('');

  return el('div', {
    html: `<svg class="chart" viewBox="0 0 ${W} ${height}" role="img"
            aria-label="Pass rate across the last ${values.length} runs, from ${values[0].toFixed(1)}% to ${values[values.length - 1].toFixed(1)}%">
            ${ticks}${floorLine}
            <polyline class="ln${danger ? ' bad' : ''}" points="${points}"/>${dots}
           </svg>`,
  });
}
