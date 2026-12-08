// Fetch wrapper: base /api, X-Analyst header, JSON, error shape, 409 detection.
import { state } from './state.js';

export class ApiError extends Error {
  constructor({ status, code, message, body, network }) {
    super(message || 'Request failed.');
    this.status = status || 0;
    this.code = code || (network ? 'network' : 'error');
    this.body = body || null;
    this.network = !!network;
  }
  get isConflict() { return this.status === 409; }
  get isForbidden() { return this.status === 403; }
  get isNotFound() { return this.status === 404; }
  /** Sentence for "{message}" slots; network errors get the spec's own copy. */
  get userMessage() {
    if (this.network) return 'We cannot reach the app. Check your connection, then try again.';
    return this.message;
  }
}

export async function api(path, { method = 'GET', body, form, signal } = {}) {
  const headers = { 'X-Analyst': state.analyst, Accept: 'application/json' };
  let payload;
  if (form) payload = form;
  else if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    payload = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch('/api' + path, { method, headers, body: payload, signal, cache: 'no-store' });
  } catch (e) {
    if (e && e.name === 'AbortError') throw e;
    throw new ApiError({ network: true });
  }
  let data = null;
  const text = await res.text();
  if (text) {
    try { data = JSON.parse(text); } catch { data = null; }
  }
  if (!res.ok) {
    const err = (data && data.error) || {};
    let message = err.message;
    if (!message && data && typeof data.detail === 'string') message = data.detail;
    if (!message) message = `The server answered with status ${res.status}.`;
    throw new ApiError({ status: res.status, code: err.code, message, body: data });
  }
  return data;
}

export const get = (path, opts) => api(path, opts);
export const post = (path, body, opts) => api(path, { ...opts, method: 'POST', body: body ?? {} });

export function qs(params) {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== '') u.set(k, v);
  const s = u.toString();
  return s ? '?' + s : '';
}
