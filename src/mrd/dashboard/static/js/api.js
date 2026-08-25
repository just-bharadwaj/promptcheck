// Thin typed-ish wrapper over the REST API.
// Every failure surfaces the server's own `detail` string — the backend already
// writes those for humans, so re-wording them here would only lose information.

export class ApiError extends Error {
  constructor(status, detail, body) {
    super(detail);
    this.status = status;
    this.body = body;
  }
}

// When published to GitHub Pages there is no backend, so the console reads
// pre-generated JSON snapshots instead. Same UI, same rendering code, frozen
// data — and every write is refused rather than silently doing nothing.
const STATIC = document.documentElement.dataset.mode === 'static';

const READ_ONLY = 'Read-only demo. This copy is a static snapshot on GitHub Pages '
  + 'with no backend attached. Clone the repo and run `mrd serve` for the full console.';

function staticPath(path) {
  const p = path.split('?')[0].replace(/^\/api\/?/, '');
  const comparison = p.match(/^runs\/(.+)\/comparison$/);
  if (comparison) return `api/runs/${comparison[1]}.comparison.json`;
  const history = p.match(/^cases\/(.+)\/history$/);
  if (history) return `api/cases/${history[1]}.json`;
  const run = p.match(/^runs\/(.+)$/);
  if (run) return `api/runs/${run[1]}.json`;
  return `api/${p}.json`;
}

export const isStatic = () => STATIC;

async function request(path, options = {}) {
  let response;
  if (STATIC) {
    if ((options.method || 'GET').toUpperCase() !== 'GET') throw new ApiError(405, READ_ONLY);
    path = staticPath(path);
    options = {};
  }
  try {
    response = await fetch(path, {
      headers: { 'content-type': 'application/json' },
      ...options,
      body: options.body ? JSON.stringify(options.body) : undefined,
    });
  } catch (cause) {
    throw new ApiError(0, 'Cannot reach the server. Is `mrd serve` still running?', cause);
  }

  const text = await response.text();
  const data = text ? JSON.parse(text) : null;

  if (!response.ok) {
    throw new ApiError(response.status, detailOf(data, response.status), data);
  }
  return data;
}

function detailOf(data, status) {
  if (!data) return `Request failed (${status})`;
  if (typeof data.detail === 'string') return data.detail;
  if (Array.isArray(data.detail)) {
    // FastAPI validation errors: name the field rather than dumping the shape.
    return data.detail
      .map((e) => `${(e.loc || []).filter((p) => p !== 'body').join('.')}: ${e.msg}`)
      .join('; ');
  }
  return `Request failed (${status})`;
}

const qs = (params) => {
  const clean = Object.entries(params || {}).filter(([, v]) => v !== undefined && v !== null && v !== '');
  return clean.length ? `?${new URLSearchParams(clean)}` : '';
};

export const api = {
  health: () => request('/api/health'),
  options: () => request('/api/options'),
  overview: (provider) => request(`/api/overview${qs({ provider })}`),
  thresholds: () => request('/api/thresholds'),

  runs: (params) => request(`/api/runs${qs(params)}`),
  run: (id) => request(`/api/runs/${encodeURIComponent(id)}`),
  comparison: (id, baseline) => request(`/api/runs/${encodeURIComponent(id)}/comparison${qs({ baseline })}`),

  jobs: () => request('/api/jobs'),
  job: (id) => request(`/api/jobs/${encodeURIComponent(id)}`),
  startJob: (body) => request('/api/jobs', { method: 'POST', body }),
  cancelJob: (id) => request(`/api/jobs/${encodeURIComponent(id)}/cancel`, { method: 'POST' }),

  baseline: (provider) => request(`/api/baseline${qs({ provider })}`),
  pinBaseline: (run_id, note) => request('/api/baseline', { method: 'PUT', body: { run_id, note } }),
  clearBaseline: (provider) => request(`/api/baseline${qs({ provider })}`, { method: 'DELETE' }),

  dataset: () => request('/api/dataset'),
  createCase: (body) => request('/api/dataset/cases', { method: 'POST', body }),
  updateCase: (id, body) => request(`/api/dataset/cases/${encodeURIComponent(id)}`, { method: 'PUT', body }),
  deleteCase: (id, fingerprint) =>
    request(`/api/dataset/cases/${encodeURIComponent(id)}${qs({ expected_fingerprint: fingerprint })}`, { method: 'DELETE' }),
  caseHistory: (id) => request(`/api/cases/${encodeURIComponent(id)}/history`),

  prompts: () => request('/api/prompts'),
  drift: (provider) => request(`/api/drift${qs({ provider })}`),
};
