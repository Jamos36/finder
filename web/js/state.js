// Shared client state: analyst identity, selected case, queue cache.

const LS_ANALYST = 'cr.analyst';
const LS_ANALYSTS = 'cr.analysts';
const LS_TAB = 'cr.queueTab';

function read(key, fallback) {
  try {
    const v = localStorage.getItem(key);
    return v === null ? fallback : v;
  } catch {
    return fallback;
  }
}
function write(key, value) {
  try { localStorage.setItem(key, value); } catch { /* private mode: ignore */ }
}

export const NAME_RE = /^[A-Za-z0-9._-]{1,40}$/;
export const DEFAULT_ANALYSTS = ['analyst1', 'analyst2', 'senior1'];

export const state = {
  analyst: NAME_RE.test(read(LS_ANALYST, '')) ? read(LS_ANALYST, '') : 'analyst1',
  scopes: [],
  queueTab: read(LS_TAB, 'open'),
  query: '',
  queue: [],            // currently visible list
  openList: [],         // last status=open list (for Mine count)
  stats: null,
  queueLoaded: false,
  firstRun: false,
  caseId: null,         // selected case id
  current: null,        // normalized CaseDetail of selected case
  thread: null,         // { version, data | error }
  health: null,
};

export function isMe(name) {
  return !!name && String(name).toLowerCase() === String(state.analyst).toLowerCase();
}

export function displayName(name) {
  if (!name) return 'Someone';
  if (isMe(name)) return 'You';
  if (String(name).toLowerCase() === 'system') return 'System';
  return String(name);
}

export function setAnalyst(name) {
  state.analyst = name;
  write(LS_ANALYST, name);
  const known = knownAnalysts();
  if (!known.includes(name)) {
    const extra = getExtraAnalysts().filter((n) => n !== name);
    extra.push(name);
    write(LS_ANALYSTS, JSON.stringify(extra.slice(-10)));
  }
}

function getExtraAnalysts() {
  try {
    const v = JSON.parse(read(LS_ANALYSTS, '[]'));
    return Array.isArray(v) ? v.filter((n) => typeof n === 'string' && NAME_RE.test(n)) : [];
  } catch {
    return [];
  }
}

export function knownAnalysts(fromServer = []) {
  const all = [...DEFAULT_ANALYSTS, ...fromServer, ...getExtraAnalysts()];
  return [...new Set(all)];
}

export function setQueueTab(tab) {
  state.queueTab = tab;
  write(LS_TAB, tab);
}
