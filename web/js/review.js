// Review screen: queue pane, case pane, action bar (UX_SPEC section 3).
import { h, icon, clear, srOnly, kbd, debounce } from './dom.js';
import { get, post, qs } from './api.js';
import { state, isMe, displayName, setQueueTab } from './state.js';
import {
  TRIGGER, TRIGGER_ORDER, LLM_BANNER, routingLabel, actLabel, actionStatusLabel, ruleStatusLabel,
  decisionLabel, actionTypeLabel, historyText, fmtDay, fmtDateTime, fmtTime, fmtRelative, fmtPct,
  plural, humanize,
} from './labels.js';
import {
  announce, toast, banner, routingChip, statusTag, spkChip, speakerName, skel, menuButton, emptyNote,
} from './ui.js';
import { normalizeCase, normalizeSummary, normalizeMessage, speakerOrder, lastHistory } from './model.js';
import {
  setDialogHooks, decisionDialog, contextDialog, escalateDialog, reopenDialog, rejectDialog,
  speakerDialog, labelDialog,
} from './dialogs.js';

const OPEN_STATUSES = ['new', 'assigned', 'reopened', 'pending_context', 'pending_adjudication'];
const TABS = [
  { id: 'open', label: 'Open' },
  { id: 'mine', label: 'Mine' },
  { id: 'waiting', label: 'Waiting' },
  { id: 'closed', label: 'Closed' },
  { id: 'all', label: 'All' },
];
const EMPTY_COPY = {
  open: 'No open cases. You are all caught up.',
  mine: 'You are not reviewing any cases. Pick one from Open.',
  waiting: 'Nothing is waiting.',
  closed: 'No closed cases yet.',
  all: 'No cases yet.',
};
const UNKNOWN_FIELDS = {
  communicative_act: 'What each person was doing (asking, refusing and so on)',
  comm_acts: 'What each person was doing (asking, refusing and so on)',
  referenced_action: 'Which action was being talked about',
  action_status: 'Whether anything was actually done',
  target_speaker: 'Whose message to focus on',
  rule: 'Which written rule applies',
  rule_status: 'Which written rule applies',
  policy: 'Which written rule applies',
};

const el = {};
let navigate = () => {};
let queueReq = 0;
let caseReq = 0;
let showThread = false;

// ================================================================ init

export function initReview({ go }) {
  navigate = go;
  el.queue = document.getElementById('queue');
  el.search = document.getElementById('search');
  el.searchClear = document.getElementById('search-clear');
  el.tabs = document.getElementById('queue-tabs');
  el.list = document.getElementById('queue-list');
  el.qstatus = document.getElementById('queue-status');
  el.pane = document.getElementById('case-pane');
  el.workspace = document.getElementById('workspace');

  for (const t of TABS) {
    const b = h('button', {
      type: 'button', class: 'tab', role: 'tab', id: `tab-${t.id}`, 'data-tab': t.id,
      'aria-selected': String(state.queueTab === t.id), 'aria-controls': 'queue-list',
      tabindex: state.queueTab === t.id ? '0' : '-1',
    }, t.label, h('span', { class: 'count' }));
    b.addEventListener('click', () => selectTab(t.id));
    el.tabs.append(b);
  }
  if (!TABS.some((t) => t.id === state.queueTab)) setQueueTab('open');
  el.tabs.addEventListener('keydown', (e) => {
    const tabs = [...el.tabs.querySelectorAll('.tab')];
    const i = tabs.indexOf(document.activeElement);
    if (i < 0) return;
    let j = null;
    if (e.key === 'ArrowRight') j = (i + 1) % tabs.length;
    if (e.key === 'ArrowLeft') j = (i - 1 + tabs.length) % tabs.length;
    if (e.key === 'Home') j = 0;
    if (e.key === 'End') j = tabs.length - 1;
    if (j !== null) { e.preventDefault(); tabs[j].focus(); selectTab(tabs[j].dataset.tab); }
  });

  const runSearch = debounce(() => loadQueue(), 250);
  el.search.addEventListener('input', () => {
    state.query = el.search.value.trim();
    el.searchClear.hidden = !el.search.value;
    runSearch();
  });
  el.search.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { e.preventDefault(); clearSearch(); }
  });
  el.searchClear.addEventListener('click', () => { clearSearch(); el.search.focus(); });

  setDialogHooks({ reloadCase: () => reloadCase(), onCaseUpdated });

  // Compact the sticky case header once the reader scrolls (long headlines would
  // otherwise take a third of the pane). Hysteresis avoids flicker.
  el.pane.addEventListener('scroll', () => {
    const y = el.pane.scrollTop;
    if (y > 160) el.pane.classList.add('case-pane--scrolled');
    else if (y < 8) el.pane.classList.remove('case-pane--scrolled');
  }, { passive: true });
}

function clearSearch() {
  el.search.value = '';
  state.query = '';
  el.searchClear.hidden = true;
  loadQueue();
}

function selectTab(id) {
  setQueueTab(id);
  for (const b of el.tabs.querySelectorAll('.tab')) {
    const on = b.dataset.tab === id;
    b.setAttribute('aria-selected', String(on));
    b.tabIndex = on ? 0 : -1;
  }
  loadQueue();
}

// ================================================================ queue

export async function loadQueue({ quiet = false } = {}) {
  const req = ++queueReq;
  const tab = state.queueTab;
  const q = state.query;
  if (!quiet || !state.queueLoaded) {
    el.list.setAttribute('aria-busy', 'true');
    if (!state.queueLoaded) renderQueueSkeleton();
  }
  try {
    const statsP = get('/stats').catch(() => null);
    const openP = get('/queue' + qs({ status: 'open', q }));
    let listP;
    if (tab === 'closed') listP = get('/queue' + qs({ status: 'resolved', q }));
    else if (tab === 'all') listP = get('/queue' + qs({ status: 'all', q }));
    const [stats, openRaw, listRaw] = await Promise.all([statsP, openP, listP]);
    if (req !== queueReq) return;
    const openList = (openRaw || []).map(normalizeSummary);
    let list;
    if (tab === 'open') list = openList;
    else if (tab === 'mine') list = openList.filter((c) => isMe(c.assignee));
    else if (tab === 'waiting') list = openList.filter((c) => c.status === 'pending_context' || c.status === 'pending_adjudication');
    else list = (listRaw || []).map(normalizeSummary);

    state.stats = stats;
    state.openList = openList;
    state.queue = list;
    state.queueLoaded = true;

    // First run: nothing at all, and no sources.
    let firstRun = false;
    if (!q && openList.length === 0 && list.length === 0) {
      const total = stats ? (stats.cases_total ?? sumValues(stats.by_status)) : null;
      if (total === 0 || total === null) {
        const [all, sources] = await Promise.all([
          total === 0 ? Promise.resolve([]) : get('/queue?status=all').catch(() => null),
          get('/sources').catch(() => null),
        ]);
        if (req !== queueReq) return;
        firstRun = Array.isArray(all) && all.length === 0 && Array.isArray(sources) && sources.length === 0;
      }
    }
    // On first boot the server loads sample data in the background; wait for it
    // rather than offering "Load sample data" for a few seconds.
    if (firstRun) {
      const health = await get('/health').catch(() => null);
      if (req !== queueReq) return;
      if (health && health.loading) {
        el.pane.replaceChildren(h('div', { class: 'first-run' },
          h('h1', { class: 'first-run__title', id: 'case-title', tabindex: '-1' }, 'Getting things ready…'),
          h('p', { class: 'first-run__lead' }, 'Loading the sample conversations. This takes a few seconds.')));
        setTimeout(() => { if (req === queueReq) loadQueue({ quiet: true }); }, 1500);
        return;
      }
    }
    state.firstRun = firstRun;
    renderCounts();
    renderQueue();
    if (firstRun) renderFirstRun();
    else if (!state.caseId) renderPlaceholder();
  } catch (err) {
    if (req !== queueReq) return;
    renderQueueError(err);
  } finally {
    if (req === queueReq) el.list.removeAttribute('aria-busy');
  }
}

function sumValues(obj) {
  if (!obj || typeof obj !== 'object') return null;
  return Object.values(obj).reduce((a, b) => a + (Number(b) || 0), 0);
}

function renderCounts() {
  const s = state.stats;
  const by = (s && s.by_status) || null;
  const counts = {};
  if (by && !state.query) {
    counts.open = OPEN_STATUSES.reduce((a, k) => a + (by[k] || 0), 0);
    counts.waiting = (by.pending_context || 0) + (by.pending_adjudication || 0);
    counts.closed = by.resolved || 0;
  } else {
    counts.open = state.openList.length;
    counts.waiting = state.openList.filter((c) => c.status.startsWith('pending')).length;
  }
  counts.mine = s && typeof s.mine_open === 'number' && !state.query
    ? s.mine_open : state.openList.filter((c) => isMe(c.assignee)).length;
  for (const b of el.tabs.querySelectorAll('.tab')) {
    const c = counts[b.dataset.tab];
    const span = b.querySelector('.count');
    span.textContent = c === undefined ? '' : String(c);
  }
  el.queue.classList.toggle('queue--disabled', state.firstRun);
}

function renderQueueSkeleton() {
  clear(el.list);
  for (let i = 0; i < 6; i += 1) {
    el.list.append(h('li', { class: 'q-skel', 'aria-hidden': 'true' },
      skel('40%', 10), skel('90%', 14, 'mt-2'), skel('60%', 10, 'mt-2')));
  }
}

function renderQueueError(err) {
  clear(el.list);
  const retry = h('button', { type: 'button', class: 'btn btn--small' }, 'Try again');
  retry.addEventListener('click', () => loadQueue());
  el.list.append(h('li', { class: 'queue__msg' }, banner({
    kind: 'danger', role: 'alert',
    body: err.network ? err.userMessage : 'We could not load the queue. Check that the app is running, then try again.',
    actions: [retry],
  })));
}

function renderQueue() {
  clear(el.list);
  if (state.firstRun) return;
  if (!state.queue.length) {
    let node;
    if (state.query) {
      const btn = h('button', { type: 'button', class: 'btn btn--small' }, 'Clear search');
      btn.addEventListener('click', () => { clearSearch(); el.search.focus(); });
      node = emptyNote(`No cases match “${state.query}”.`, btn);
    } else {
      node = emptyNote(EMPTY_COPY[state.queueTab] || EMPTY_COPY.open);
    }
    el.list.append(h('li', { class: 'queue__msg' }, node));
    el.qstatus.textContent = '';
    return;
  }
  for (const c of state.queue) el.list.append(h('li', null, queueItem(c)));
  el.qstatus.textContent = '';
}

function queueItem(c) {
  const selected = c.case_id === state.caseId;
  const unread = !!c.unread && c.status !== 'resolved';
  const triggers = TRIGGER_ORDER.filter((p) => c.trigger_paths.includes(p))
    .concat(c.trigger_paths.filter((p) => !TRIGGER_ORDER.includes(p)));
  const created = c.created_at;
  const statusText = c.status === 'assigned'
    ? `in review by ${c.assignee ? (isMe(c.assignee) ? 'you' : c.assignee) : 'no one'}`
    : (statusTag(c.status, c.assignee).textContent || '').toLowerCase();
  const facts = [];
  if (c.alert_count > 1) facts.push(`${c.alert_count} alerts`);
  if (c.missing_context) facts.push('Missing context');
  if (c.thread_restricted) facts.push('Restricted');
  const ariaLabel = [
    c.case_id,
    unread ? 'new' : null,
    c.routing_target ? routingLabel(c.routing_target).toLowerCase() : null,
    c.reason,
    statusText,
    ...facts.map((f) => f.toLowerCase()),
    fmtRelative(created),
  ].filter(Boolean).join(', ');

  const btn = h('button', {
    type: 'button',
    class: `q-item${unread ? ' q-item--unread' : ''}`,
    'aria-current': selected ? 'true' : null,
    'aria-label': ariaLabel,
    'data-case': c.case_id,
  },
  h('div', { class: 'q-item__top' },
    h('span', { class: 'q-item__id' }, c.case_id),
    routingChip(c.routing_target),
    h('span', { class: 'q-item__age', title: fmtDateTime(created) }, fmtRelative(created))),
  h('div', { class: 'q-item__reason' }, c.reason || 'No reason given'),
  h('div', { class: 'q-item__foot' },
    statusTag(c.status, c.assignee),
    triggers.map((p) => {
      const t = TRIGGER[p] || { short: humanize(p), glyph: 'info' };
      return h('span', { class: 'trigger-mini', title: t.short }, icon(t.glyph), h('span', { class: 'trigger-mini__word' }, t.short));
    }),
    facts.map((f) => (f === 'Restricted'
      ? h('span', { class: 'q-fact' }, icon('lock', 'inline-ico'), ' Restricted')
      : h('span', { class: 'q-fact' }, f)))));
  btn.addEventListener('click', () => navigate(`#/review/${encodeURIComponent(c.case_id)}`));
  return btn;
}

function markSelectedInQueue() {
  for (const b of el.list.querySelectorAll('.q-item')) {
    if (b.dataset.case === state.caseId) b.setAttribute('aria-current', 'true');
    else b.removeAttribute('aria-current');
  }
}

/** J / K */
export function moveSelection(delta) {
  if (!state.queue.length) return;
  const i = state.queue.findIndex((c) => c.case_id === state.caseId);
  let j = i < 0 ? (delta > 0 ? 0 : state.queue.length - 1) : i + delta;
  j = Math.max(0, Math.min(state.queue.length - 1, j));
  if (j === i) return;
  const id = state.queue[j].case_id;
  navigate(`#/review/${encodeURIComponent(id)}`);
  const b = el.list.querySelector(`.q-item[data-case="${CSS.escape(id)}"]`);
  if (b) b.scrollIntoView({ block: 'nearest' });
}

export function focusSearch() {
  el.search.focus();
  el.search.select();
}

// ================================================================ case pane: empty states

function renderPlaceholder() {
  if (state.caseId || state.firstRun) return;
  el.workspace.classList.remove('show-case');
  if (!state.queue.length) {
    el.pane.replaceChildren(h('div', { class: 'case-empty' },
      h('p', { class: 'case-empty__lead' }, 'Nothing selected.'),
      h('p', { class: 'meta' }, 'Pick another filter, or add data on the Data page.')));
    return;
  }
  el.pane.replaceChildren(h('div', { class: 'case-empty' },
    h('p', { class: 'case-empty__lead' }, 'Choose a case from the list to start.'),
    h('p', { class: 'meta' }, 'Tip: press ', h('kbd', null, 'J'), ' and ', h('kbd', null, 'K'), ' to move through cases.')));
}

function renderFirstRun() {
  el.workspace.classList.add('show-case');
  const btn = h('button', { type: 'button', class: 'btn btn--primary btn--large' }, 'Load sample data');
  btn.addEventListener('click', async () => {
    btn.setAttribute('aria-busy', 'true');
    btn.disabled = true;
    btn.textContent = 'Loading sample data…';
    try {
      await post('/demo/load');
      state.firstRun = false;
      setQueueTab('open');
      for (const b of el.tabs.querySelectorAll('.tab')) b.setAttribute('aria-selected', String(b.dataset.tab === 'open'));
      await loadQueue();
      const n = state.openList.length;
      toast(`Sample data loaded. ${plural(n, 'case is', 'cases are')} ready.`);
      if (state.queue[0]) navigate(`#/review/${encodeURIComponent(state.queue[0].case_id)}`);
    } catch (err) {
      btn.removeAttribute('aria-busy');
      btn.disabled = false;
      btn.textContent = 'Load sample data';
      slot.replaceChildren(banner({ kind: 'danger', role: 'alert', title: 'The sample data was not loaded.', body: err.userMessage }));
    }
  });
  const slot = h('div', { class: 'first-run__alert' });
  el.pane.replaceChildren(h('div', { class: 'first-run' },
    h('h1', { class: 'first-run__title', id: 'case-title', tabindex: '-1' }, 'Nothing to review yet'),
    h('p', { class: 'first-run__lead' }, 'Load the sample conversations to see how it works. They are made up, and include every kind of case the app handles.'),
    btn,
    h('p', null, h('a', { href: '#/data' }, 'or add your own files')),
    slot));
}

// ================================================================ case loading

export function clearCase() {
  state.caseId = null;
  state.current = null;
  state.thread = null;
  showThread = false;
  markSelectedInQueue();
  if (state.firstRun) renderFirstRun();
  else renderPlaceholder();
}

export async function openCase(id, { focus = true } = {}) {
  const changed = id !== state.caseId;
  state.caseId = id;
  el.workspace.classList.add('show-case');
  markSelectedInQueue();
  if (changed) {
    showThread = false; state.caseConflict = false; state.caseError = null;
    el.pane.classList.remove('case-pane--scrolled');
  }
  const req = ++caseReq;
  const article = el.pane.querySelector('article.case');
  if (article && state.current) {
    article.classList.add('case--loading');
    article.setAttribute('aria-busy', 'true');
    el.pane.querySelector('.case-progress')?.removeAttribute('hidden');
  } else {
    renderCaseSkeleton();
  }
  try {
    const raw = await get(`/cases/${encodeURIComponent(id)}`);
    if (req !== caseReq) return;
    const d = normalizeCase(raw);
    if (!state.thread || state.thread.caseId !== d.case_id || state.thread.version !== d.version) {
      if (!state.thread || state.thread.caseId !== d.case_id) showThread = false;
      state.thread = null;
    }
    state.current = d;
    renderCase();
    announce(`Loaded case ${d.case_id}.`);
    if (focus) document.getElementById('case-title')?.focus({ preventScroll: false });
    el.pane.scrollTop = changed ? 0 : el.pane.scrollTop;
    if (showThread) loadThread();
  } catch (err) {
    if (req !== caseReq) return;
    state.current = null;
    renderCaseError(err, id);
  }
}

async function reloadCase() {
  const raw = await get(`/cases/${encodeURIComponent(state.caseId)}`);
  const d = normalizeCase(raw);
  state.current = d;
  state.caseConflict = false;
  state.thread = null;
  renderCase();
  if (showThread) loadThread();
  loadQueue({ quiet: true });
  return d;
}

function onCaseUpdated(raw, opts = {}) {
  if (!raw || !raw.case_id) {
    // Endpoint did not return the case: fetch it.
    reloadCase().catch(() => {});
    return;
  }
  const d = normalizeCase(raw);
  state.current = d;
  state.caseConflict = false;
  if (opts.silent) return;
  if (state.thread && state.thread.version !== d.version) state.thread = null;
  renderCase();
  if (showThread) loadThread();
  if (opts.decided) {
    toast(`Decision saved. ${d.case_id} is closed.`);
    loadQueue({ quiet: true }).then(() => {
      // Move focus to the next case in the queue, if there is one.
      const next = state.queue.find((c) => c.case_id !== d.case_id);
      const btn = next && el.list.querySelector(`.q-item[data-case="${CSS.escape(next.case_id)}"]`);
      if (btn && btn.offsetParent !== null) btn.focus();
      else document.getElementById('case-title')?.focus();
    });
    return;
  }
  if (opts.toast) toast(opts.toast);
  loadQueue({ quiet: true });
  document.getElementById('case-title')?.focus();
}

function renderCaseSkeleton() {
  el.pane.replaceChildren(h('article', { class: 'case case--skeleton', 'aria-busy': 'true', 'aria-label': 'Loading case' },
    h('div', { class: 'case-head' }, skel('30%', 12), skel('70%', 26, 'mt-3'), skel('40%', 12, 'mt-2')),
    h('div', { class: 'block' }, skel('20%', 14), h('div', { class: 'ev-grid mt-3' }, skel('100%', 140), skel('100%', 140))),
    h('div', { class: 'block' }, skel('100%', 80))));
}

function backButton() {
  const b = h('button', { type: 'button', class: 'btn btn--quiet back-btn' }, '← Back to queue');
  b.addEventListener('click', () => navigate('#/review'));
  return b;
}

function renderCaseError(err, id) {
  let body;
  const actions = [];
  if (err.status === 404) {
    body = 'This case does not exist or was deleted.';
    const b = h('button', { type: 'button', class: 'btn btn--small' }, 'Back to the queue');
    b.addEventListener('click', () => navigate('#/review'));
    actions.push(b);
  } else {
    body = err.network ? err.userMessage : `We could not load this case. ${err.message}`;
    const b = h('button', { type: 'button', class: 'btn btn--small' }, 'Try again');
    b.addEventListener('click', () => openCase(id));
    actions.push(b);
  }
  el.pane.replaceChildren(h('article', { class: 'case', 'aria-labelledby': 'case-title' },
    backButton(),
    h('h1', { class: 'sr-only', id: 'case-title', tabindex: '-1' }, `Case ${id}`),
    h('div', { class: 'stack' }, banner({ kind: 'danger', role: 'alert', body, actions }))));
}

// ================================================================ case rendering

function canEdit(d) { return isMe(d.assignee) && d.status !== 'resolved' && d.status !== 'new' && d.status !== 'reopened'; }
/** The backend blocks decisions, labels, speaker corrections and rejected readings without thread access. */
function canJudge(d) { return canEdit(d) && !d.thread_restricted; }
function scopeName(d) { return d.access_scope ? `“${d.access_scope}”` : 'this area'; }

function renderCase() {
  const d = state.current;
  if (!d) return;
  const order = speakerOrder(d, state.thread && state.thread.data ? state.thread.data.messages : []);
  const turnOf = new Map(d.excerpt.map((m) => [m.message_id, m.turn]));
  const ctx = { d, order, turnOf };

  const article = h('article', { class: 'case', 'aria-labelledby': 'case-title' },
    caseHeader(d),
    h('div', { class: 'stack', id: 'case-banners' }, caseBanners(d)),
    whySection(ctx),
    whoSection(ctx),
    exchangeSection(ctx),
    passagesSection(ctx),
    questionSection(ctx),
    knowSection(ctx),
    fullSection(ctx),
    historySection(ctx),
    aboutLine(d),
    actionBar(d));
  el.pane.replaceChildren(article);
  markSelectedInQueue();
}

function caseHeader(d) {
  return h('div', { class: 'case-head' },
    backButton(),
    h('div', { class: 'case-head__row' },
      h('span', { class: 'mono meta' }, d.case_id),
      routingChip(d.routing_target),
      statusTag(d.status, d.assignee),
      h('span', { class: 'meta case-head__version' }, `Version ${d.version}`)),
    h('h1', { class: 'case-title', id: 'case-title', tabindex: '-1' }, d.reason || d.card.reason || 'Case'),
    h('p', { class: 'meta case-head__meta' },
      `Opened ${fmtDay(d.created_at)}`,
      d.alert_count > 1 ? ` · ${d.alert_count} alerts grouped` : null,
      d.thread_id ? [' · Conversation ', h('span', { class: 'mono' }, d.thread_id)] : null),
    h('div', { class: 'case-progress', hidden: true, 'aria-hidden': 'true' }));
}

/** Quote user text and end the sentence without doubling its punctuation. */
function quoted(t) {
  const x = String(t).trim();
  return /[.?!]$/.test(x) ? `“${x}”` : `“${x}”.`;
}

function caseBanners(d) {
  const out = [];
  // 1. Conflict (outside a dialog)
  if (state.caseConflict) {
    const b = h('button', { type: 'button', class: 'btn btn--small' }, 'Reload');
    b.addEventListener('click', () => reloadCase().then(() => document.getElementById('case-title')?.focus()).catch((e) => toast(e.userMessage)));
    out.push(banner({ kind: 'danger', role: 'alert', title: 'Someone else updated this case.', body: 'Reload to see the latest version.', actions: [b] }));
  }
  if (state.caseError) {
    out.push(banner({ kind: 'danger', role: 'alert', title: 'Your change was not saved.', body: state.caseError }));
  }
  // 2. Not yours
  if (d.assignee && !isMe(d.assignee) && d.status !== 'resolved' && d.status !== 'new' && d.status !== 'reopened') {
    const b = h('button', { type: 'button', class: 'btn btn--small' }, 'Take over');
    b.addEventListener('click', () => assign(b));
    out.push(banner({ kind: 'info', iconName: 'info', body: `${d.assignee} is reviewing this case. You can read it. To make changes, take it over.`, actions: [b] }));
  }
  // 2b. Restricted conversation: readable excerpt, but no decision without access
  if (d.thread_restricted) {
    out.push(banner({
      kind: 'neutral', iconName: 'lock', title: 'Restricted conversation.',
      body: d.status === 'resolved'
        ? `The full conversation is outside your access (${scopeName(d)}).`
        : `You can read the summary and the excerpt below. Only someone with access to ${scopeName(d)} can open the full conversation or record a decision.`,
    }));
  }
  // 3. Waiting for context
  if (d.status === 'pending_context') {
    const hx = lastHistory(d, 'request_context');
    const who = hx ? displayName(hx.actor) : null;
    const question = hx && hx.payload.question;
    out.push(banner({
      kind: 'warn', iconName: 'clock',
      title: 'Waiting for context.',
      body: [question ? `${who === 'You' || !who ? 'You' : who} asked: ${quoted(question)}` : null,
        hx ? h('span', { class: 'banner__sub' }, `Asked by ${who === 'You' ? 'you' : who} on ${fmtDay(hx.at)}.`) : null],
    }));
  }
  // 4. With senior reviewer
  if (d.status === 'pending_adjudication') {
    const hx = lastHistory(d, 'escalate');
    const note = hx && hx.payload.note;
    out.push(banner({ kind: 'info', title: 'With a senior reviewer.', body: note ? `Note: ${quoted(note)}` : null }));
  }
  // 5. Closed
  if (d.status === 'resolved') {
    const disp = d.disposition || {};
    const hx = lastHistory(d, 'disposition');
    const by = disp.by || (hx && hx.actor);
    const at = disp.at || (hx && hx.at);
    const decision = disp.decision || (hx && hx.payload.decision);
    const rationale = disp.rationale || (hx && hx.payload.rationale);
    out.push(banner({
      kind: 'neutral', iconName: 'check',
      title: `Closed as ${decisionLabel(decision)}${by ? ` by ${displayName(by) === 'You' ? 'you' : displayName(by)}` : ''}${at ? ` on ${fmtDay(at)}` : ''}.`,
      body: rationale ? h('span', { class: 'banner__sub banner__rationale' }, rationale) : null,
    }));
  }
  // 6. Rules-based summary
  const ls = d.card.llm_status;
  if (ls && ls !== 'ok') {
    out.push(banner({
      kind: 'neutral', iconName: 'doc', title: 'Summary written by rules, not AI.',
      body: LLM_BANNER[ls] || LLM_BANNER.disabled,
    }));
  }
  // 7. Missing context
  const w = d.window || {};
  if ((w.missing_turns || 0) > 0 || w.truncated || d.missing_context) {
    const link = h('button', { type: 'button', class: 'linklike' }, 'Show full conversation');
    link.addEventListener('click', () => { toggleThread(true); });
    let text;
    if ((w.missing_turns || 0) > 0) {
      text = `Part of this conversation is missing. ${plural(w.missing_turns, 'earlier message was', 'earlier messages were')} not in the export.`;
    } else if (w.truncated) {
      text = 'This conversation is longer than the model can read at once. Something important may be outside the part it read.';
    } else {
      text = 'Part of this conversation may be missing from the export.';
    }
    out.push(banner({ kind: 'warn', body: [text, ' ', link] }));
  }
  return out;
}

// ---------------------------------------------------------------- Why this surfaced

function whySection({ d, turnOf }) {
  const paths = [...d.trigger_paths];
  const ordered = TRIGGER_ORDER.filter((p) => paths.includes(p)).concat(paths.filter((p) => !TRIGGER_ORDER.includes(p)));
  const rows = [];
  for (const p of ordered) {
    const t = TRIGGER[p] || { long: humanize(p), glyph: 'info' };
    const details = [];
    if (p === 'keyword') {
      const seen = new Set();
      for (const k of d.keyword_hits) {
        const key = `${k.keyword}|${k.message_id}`;
        if (seen.has(key)) continue;
        seen.add(key);
        const turn = turnOf.get(k.message_id);
        details.push(`Matched “${k.keyword}”${turn ? ` in message ${turn}` : ''}`);
      }
      if (!details.length) {
        const a = d.member_alerts.find((x) => x.path === 'keyword');
        details.push(a && a.detail ? `Matched “${typeof a.detail === 'string' ? a.detail : (a.detail.keyword || '')}”` : 'A watched phrase appeared');
      }
    } else if (p === 'model') {
      const sc = d.score;
      const dec = sc && sc.decision ? sc.decision : d.routing_target;
      const conf = sc && sc.scores && dec ? sc.scores[dec] : (typeof d.score === 'number' ? d.score : null);
      details.push(`The model rated this “${routingLabel(dec) || 'Needs a look'}”${conf !== null && conf !== undefined ? ` (${fmtPct(conf)} confident)` : ''}`);
    } else if (p === 'action_record') {
      const acts = d.excerpt.filter((m) => m.kind === 'action');
      if (acts.length) {
        for (const m of acts) details.push(actionSentence(m, true));
      } else {
        const a = d.member_alerts.find((x) => x.path === 'action_record');
        details.push(a && a.detail ? (typeof a.detail === 'string' ? humanize(a.detail) : actionTypeLabel(a.detail.type)) : 'An activity record matched');
      }
    }
    rows.push(h('div', { class: 'path' }, h('span', { class: 'trigger' }, icon(t.glyph), t.long),
      h('span', { class: 'path__detail' }, details.join('. '))));
  }
  if (!rows.length) rows.push(h('p', { class: 'meta' }, 'No trigger was recorded for this case.'));

  let disclosure = null;
  if (d.alert_count > 1 && d.member_alerts.length) {
    disclosure = h('details', { class: 'disclosure' },
      h('summary', null, `${d.alert_count} alerts grouped into this case`),
      h('p', { class: 'meta' }, 'These alerts point at the same conversation, so we show them as one case. Each alert ID is kept.'),
      h('ul', { class: 'meta alert-list' }, d.member_alerts.map((a) => h('li', null,
        h('span', { class: 'mono' }, a.alert_id), ' · ', (TRIGGER[a.path] || { short: humanize(a.path) }).short,
        a.created_at ? ` · ${fmtDateTime(a.created_at)}` : null))));
  }
  return h('section', { class: 'block', 'aria-labelledby': 'h-why' },
    h('h2', { id: 'h-why' }, 'Why this surfaced'), h('div', { class: 'paths' }, rows), disclosure);
}

function actionSentence(m, withTime) {
  const a = m.action || {};
  const parts = [actionTypeLabel(a.type)];
  if (a.object) parts.push(a.object);
  if (a.destination) parts.push(`to ${a.destination}`);
  if (a.actor || m.speaker) parts.push(`by ${a.actor || m.speaker}`);
  let s = parts.join(' · ');
  if (withTime) s += m.event_time ? ` at ${fmtTime(m.event_time)}` : ' · time not known';
  return s;
}

// ---------------------------------------------------------------- Who said what

function whoSection({ d, order }) {
  const acts = d.card.comm_acts;
  let speakers = Object.keys(acts);
  const fromActs = speakers.length > 0;
  if (!fromActs) speakers = [...new Set(d.excerpt.filter((m) => m.kind !== 'action').map((m) => m.speaker || null))];
  const rows = speakers.map((s) => {
    const name = s === 'null' || s === '' ? null : s;
    return h('div', { class: 'speaker-row' },
      spkChip(name, order, true),
      h('span', { class: 'speaker-row__name' }, speakerName(name)),
      h('span', { class: 'speaker-row__act' },
        fromActs ? actLabel(acts[s]) : h('span', { class: 'meta' }, 'Not worked out'),
        name && name === d.card.target_speaker ? h('span', { class: 'focus-tag' }, 'Focus of this review') : null));
  });
  const distinct = new Set(Object.values(acts));
  const helperNeeded = fromActs && speakers.length >= 2 && distinct.size >= 2;
  let helperText = null;
  if (helperNeeded) {
    const target = d.card.target_speaker;
    const other = speakers.find((s) => s !== target && acts[s] !== acts[target]);
    helperText = target && other
      ? `Each person's part is judged separately. ${other} ${actVerb(acts[other])} does not change what ${target} ${actPast(acts[target])}.`
      : "Each person's part is judged separately.";
  }
  return h('section', { class: 'block', 'aria-labelledby': 'h-who' },
    h('h2', { id: 'h-who' }, 'Who said what'),
    rows.length ? h('div', { class: 'speakers' }, rows) : h('p', { class: 'meta' }, 'No speakers in this exchange.'),
    d.card.target_speaker ? null : h('p', { class: 'meta mt-2' }, 'The system could not tell whose message to focus on.'),
    helperText ? h('p', { class: 'helper' }, icon('info'), helperText) : null);
}

function actVerb(act) {
  return { refusal: 'refusing', approval: 'approving', warning: 'warning', quotation: 'quoting', report: 'reporting it', request: 'asking', instruction: 'instructing' }[act] || 'replying';
}
function actPast(act) {
  return { request: 'asked for', instruction: 'instructed', approval: 'approved', refusal: 'refused', report: 'reported', warning: 'warned about', quotation: 'quoted' }[act] || 'said';
}

// ---------------------------------------------------------------- Transcript rendering

function msgDomId(prefix, mid) {
  return `${prefix}-${String(mid).replace(/[^A-Za-z0-9_-]/g, '_')}`;
}

/** Build text with <mark>s by splitting at span offsets. Text stays in text nodes. */
function highlightedText(m, d) {
  const text = m.text || '';
  if (m.withheld) return [h('span', { class: 'withheld' }, icon('lock', 'inline-ico'), ' Text withheld: outside your access.')];
  const ranges = [];
  const rank = { support: 3, contrary: 3, keyword: 1 };
  const addSpan = (s, kind) => {
    if (s.message_id !== m.message_id || s.withheld) return;
    let start = Number(s.start);
    let end = Number(s.end);
    const valid = Number.isInteger(start) && Number.isInteger(end) && start >= 0 && end <= text.length && start < end;
    if (s.text && (!valid || text.slice(start, end) !== s.text)) {
      const i = text.indexOf(s.text);
      if (i >= 0) { start = i; end = i + s.text.length; } else if (!valid) return;
    } else if (!valid) return;
    ranges.push({ start, end, kind });
  };
  for (const s of d.card.evidence) addSpan(s, 'support');
  for (const s of d.card.counterevidence) addSpan(s, 'contrary');
  for (const k of d.keyword_hits) addSpan({ ...k, text: k.keyword && text.slice(k.start, k.end).toLowerCase() === String(k.keyword).toLowerCase() ? text.slice(k.start, k.end) : null }, 'keyword');
  if (!ranges.length) return [text];

  const cuts = new Set([0, text.length]);
  for (const r of ranges) { cuts.add(r.start); cuts.add(r.end); }
  const points = [...cuts].sort((a, b) => a - b);
  const segs = [];
  for (let i = 0; i < points.length - 1; i += 1) {
    const a = points[i];
    const b = points[i + 1];
    let kind = null;
    for (const r of ranges) {
      if (r.start <= a && r.end >= b && (!kind || rank[r.kind] > rank[kind])) kind = r.kind;
    }
    const last = segs[segs.length - 1];
    if (last && last.kind === kind) last.end = b;
    else segs.push({ start: a, end: b, kind });
  }
  const label = { support: 'Supporting passage: ', contrary: 'Contrary passage: ', keyword: 'Keyword match: ' };
  return segs.map((s) => {
    const t = text.slice(s.start, s.end);
    if (!s.kind) return t;
    return h('mark', { class: `hl hl--${s.kind}` }, srOnly(label[s.kind]), t);
  });
}

function turnMarkers(m) {
  const tags = [];
  if (m.send_status === 'draft') tags.push(h('span', { class: 'tag-mini' }, 'Draft · not known to be sent'));
  if (m.flags.includes('edited')) tags.push(h('span', { class: 'tag-mini' }, 'Edited'));
  if (m.flags.includes('deleted')) tags.push(h('span', { class: 'tag-mini' }, 'Deleted'));
  if (m.quoted_from) tags.push(h('span', { class: 'tag-mini' }, `Quoting ${m.quoted_from}`));
  if (m.redactions.length) {
    tags.push(h('span', { class: 'tag-mini', title: `Hidden: ${m.redactions.map(humanize).join(', ')}` }, 'Some details hidden'));
  }
  if (m.original_speaker && m.original_speaker !== m.speaker) {
    tags.push(h('span', { class: 'tag-mini' }, `Speaker corrected from ${m.original_speaker}${m.corrected_by ? ` by ${displayName(m.corrected_by) === 'You' ? 'you' : m.corrected_by}` : ''}`));
  }
  return tags;
}

function gapRow() {
  return h('div', { class: 'turn turn--gap' }, 'Missing message · not in the export');
}

function turnRow(m, ctx, { prefix, outside = false, turnNo }) {
  const { d, order } = ctx;
  const id = msgDomId(prefix, m.message_id);
  if (m.kind === 'action') {
    return h('div', { class: `turn turn--action${outside ? ' turn--outside' : ''}`, id, 'data-mid': m.message_id },
      h('span', { class: 'turn__no' }, turnNo ?? '—'),
      h('span', { class: 'turn__glyph' }, icon('activity')),
      h('div', null,
        h('div', { class: 'turn__head' }, h('span', { class: 'turn__name' }, 'Activity record'), h('span', null, fmtTime(m.event_time))),
        h('p', { class: 'turn__text' }, m.withheld ? 'Details withheld: outside your access.' : actionSentence(m, false))));
  }
  const more = canJudge(d) && !m.withheld
    ? h('div', { class: 'turn__more' }, menuButton({
      contentNode: '⋯', btnClass: 'btn btn--quiet btn--icon', align: 'right',
      ariaLabel: `More actions for message ${turnNo ?? ''}`.trim(),
      items: [{ label: 'Wrong speaker?', onSelect: () => openSpeakerDialog(m) }],
    }))
    : null;
  return h('div', { class: `turn${outside ? ' turn--outside' : ' turn--in-window'}`, id, 'data-mid': m.message_id },
    h('span', { class: 'turn__no' }, turnNo ?? '—'),
    spkChip(m.speaker, order, true),
    h('div', { class: 'turn__body' },
      h('div', { class: 'turn__head' },
        h('span', { class: 'turn__name' }, speakerName(m.speaker)),
        h('span', null, fmtTime(m.event_time)),
        turnMarkers(m)),
      h('p', { class: 'turn__text' }, highlightedText(m, d))),
    more);
}

function openSpeakerDialog(m) {
  const d = state.current;
  const extra = state.thread && state.thread.data ? state.thread.data.messages : [];
  const speakers = speakerOrder(d, extra);
  speakerDialog(m, speakers);
}

// ---------------------------------------------------------------- The exchange

function exchangeSection(ctx) {
  const { d } = ctx;
  const rows = [];
  const w = d.window || {};
  const anyGapFlag = d.excerpt.some((m) => m.flags.includes('missing_preceding_turn'));
  if ((w.missing_turns || 0) > 0 && !anyGapFlag) rows.push(gapRow());
  for (const m of d.excerpt) {
    if (m.flags.includes('missing_preceding_turn')) rows.push(gapRow());
    rows.push(turnRow(m, ctx, { prefix: 'msg', turnNo: m.turn }));
  }
  return h('section', { class: 'block', 'aria-labelledby': 'h-ex' },
    h('h2', { id: 'h-ex' }, 'The exchange'),
    h('p', { class: 'meta block__sub' }, 'The part of the conversation the summary is based on.'),
    rows.length ? h('div', { class: 'transcript', id: 'excerpt' }, rows)
      : h('p', { class: 'meta' }, 'No messages were attached to this case. Open the full conversation to read it.'));
}

// ---------------------------------------------------------------- Passages

function passagesSection(ctx) {
  const { d } = ctx;
  const sup = d.card.evidence;
  const con = d.card.counterevidence;
  return h('section', { class: 'block', 'aria-labelledby': 'h-ev' },
    h('h2', { id: 'h-ev' }, 'Passages'),
    h('div', { class: 'ev-grid' },
      h('div', { class: 'ev-col ev-col--support' },
        h('h3', null, h('span', { class: 'ev__glyph ev__glyph--support', 'aria-hidden': 'true' }, '+'), 'Supports a review'),
        sup.length ? h('div', { class: 'ev-list' }, sup.map((s) => evBlock(s, 'support', ctx)))
          : h('p', { class: 'ev-empty' }, 'No passage was picked as supporting. This case may have come from an activity record or keyword alone.')),
      h('div', { class: 'ev-col ev-col--contrary' },
        h('h3', null, h('span', { class: 'ev__glyph ev__glyph--contrary', 'aria-hidden': 'true' }, '−'), 'Weighs against'),
        con.length ? h('div', { class: 'ev-list' }, con.map((s) => evBlock(s, 'contrary', ctx)))
          : h('p', { class: 'ev-empty' }, 'Nothing in the exchange weighs against a review. Check the full conversation before deciding.'))));
}

function evBlock(span, kind, { d, order, turnOf }) {
  const rej = d.rejected.get(span.evidence_id);
  const turn = turnOf.get(span.message_id);
  const link = h('a', { href: '#', class: 'ev__link' }, turn ? `Message ${turn}` : 'Show message');
  link.addEventListener('click', (e) => { e.preventDefault(); jumpToMessage(span.message_id); });
  const text = span.text || '';
  let quote;
  if (span.withheld) {
    quote = h('p', { class: 'withheld' }, icon('lock', 'inline-ico'), ' Text withheld: outside your access.');
  } else {
    quote = h('blockquote', { class: 'ev__quote', cite: null }, text);
    if (text.length > 400) {
      quote.classList.add('ev__quote--clamped');
      const t = h('button', { type: 'button', class: 'linklike ev__more', 'aria-expanded': 'false' }, 'Show all');
      t.addEventListener('click', () => {
        const on = quote.classList.toggle('ev__quote--clamped');
        t.textContent = on ? 'Show all' : 'Show less';
        t.setAttribute('aria-expanded', String(!on));
      });
      quote = [quote, t];
    }
  }
  const canReject = isMe(d.assignee) && d.status !== 'resolved' && !d.thread_restricted && !rej && !span.withheld;
  const btn = canReject ? h('button', { type: 'button', class: 'btn btn--small' }, 'I read this differently') : null;
  if (btn) btn.addEventListener('click', () => rejectDialog(span));
  return h('div', { class: `ev ev--${kind}${rej ? ' ev--rejected' : ''}` },
    h('div', { class: 'ev__who' }, spkChip(span.speaker, order), `${speakerName(span.speaker)} said`, srOnly(':'), link),
    quote,
    span.note ? h('p', { class: 'ev__reading' }, h('span', { class: 'ev__reading-label' }, 'How the summary reads it:'), ' ', span.note) : null,
    rej ? h('div', { class: 'ev__rejected-note' },
      h('span', { class: 'rej-tag' }, rej.by && !isMe(rej.by) ? `${rej.by} disagreed` : 'You disagreed with this reading'),
      rej.note ? h('p', null, h('span', { class: 'ev__reading-label' }, 'Analyst reading:'), ' ', rej.note) : null) : null,
    rej ? h('p', { class: 'ev__exact' }, icon('check'), 'The quote is exact. Only the reading was challenged.') : null,
    btn ? h('div', { class: 'ev__actions' }, btn) : null);
}

function jumpToMessage(mid) {
  let target = document.getElementById(msgDomId('msg', mid));
  if (!target) target = document.getElementById(msgDomId('full', mid));
  if (!target) {
    toggleThread(true).then(() => {
      const t = document.getElementById(msgDomId('full', mid));
      if (t) flash(t);
    });
    return;
  }
  flash(target);
}

function flash(node) {
  node.scrollIntoView({ block: 'center', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
  node.classList.remove('turn--flash');
  void node.offsetWidth;
  node.classList.add('turn--flash');
  node.setAttribute('tabindex', '-1');
  node.focus({ preventScroll: true });
}

// ---------------------------------------------------------------- Open question

function questionSection({ d }) {
  if (!d.card.open_question) return null;
  const can = (isMe(d.assignee) && (d.status === 'assigned' || d.status === 'pending_adjudication'))
    || (d.thread_restricted && (d.status === 'new' || d.status === 'reopened'));
  const btn = can ? h('button', { type: 'button', class: 'btn' }, 'Ask for context', kbd('C')) : null;
  if (btn) btn.addEventListener('click', () => contextDialog());
  return h('section', { class: 'block', 'aria-labelledby': 'h-q' },
    h('div', { class: 'question' },
      h('div', null,
        h('h2', { id: 'h-q', class: 'section-label' }, 'Open question'),
        h('p', { class: 'question__text' }, d.card.open_question)),
      btn));
}

// ---------------------------------------------------------------- What we know

function knowSection({ d }) {
  const c = d.card;
  const target = c.target_speaker;
  const targetAct = target ? c.comm_acts[target] : null;
  const ra = c.referenced_action;
  const happened = ra && ra.status_text ? ra.status_text
    : targetAct === 'request' && (c.action_status === 'discussed' || c.action_status === 'proposed')
      ? 'Request seen. Not confirmed that anything was sent.'
      : actionStatusLabel(c.action_status);

  let action = 'No specific action identified';
  if (ra && typeof ra === 'object') {
    const parts = [ra.label || ra.type ? humanize(ra.label || ra.type) : null, ra.object || null,
      ra.actor ? `from ${ra.actor}` : null, ra.destination ? `to ${ra.destination}` : null,
      ra.time ? fmtDateTime(ra.time) : null].filter(Boolean);
    if (parts.length) action = parts.join(' · ');
  }

  const rules = [h('p', null, ruleStatusLabel(c.rule_status || (c.policy_refs.length ? 'potentially_applicable' : 'no_policy_supplied')))];
  if (c.policy_refs.length) {
    rules.push(h('ul', { class: 'policy-refs' }, c.policy_refs.map((p) => h('li', null,
      `${p.title || p.policy_id || 'Rule'}`,
      p.clause_id ? [' · clause ', h('span', { class: 'mono' }, p.clause_id)] : null,
      p.version ? ` · version ${p.version}` : null,
      p.text ? h('details', { class: 'disclosure disclosure--inline' }, h('summary', null, 'Show clause'),
        h('p', { class: 'clause-text' }, p.text),
        (p.exceptions && p.exceptions.length) ? h('p', { class: 'meta' }, `Exceptions: ${p.exceptions.join('; ')}`) : null) : null))));
  }
  const unknowns = c.unknowns.length
    ? h('ul', null, c.unknowns.map((u) => h('li', null, UNKNOWN_FIELDS[u] || (/^[a-z_]+$/.test(u) ? humanize(u) : u))))
    : 'Nothing flagged';

  return h('section', { class: 'block', 'aria-labelledby': 'h-know' },
    h('h2', { id: 'h-know' }, 'What we know'),
    h('dl', { class: 'facts' },
      h('dt', null, 'What happened'), h('dd', null, happened),
      h('dt', null, 'The action'), h('dd', null, action),
      h('dt', null, 'Written rules'), h('dd', null, rules),
      h('dt', null, 'Still unknown'), h('dd', null, unknowns)));
}

// ---------------------------------------------------------------- Full conversation

function fullSection({ d }) {
  const restricted = d.thread_restricted;
  const label = showThread ? 'Hide full conversation' : (restricted ? 'Full conversation · restricted' : 'Show full conversation');
  const btn = h('button', {
    type: 'button', class: 'btn full-btn', id: 'full-btn', 'aria-expanded': String(showThread), 'aria-controls': 'full-area',
  },
  h('span', { class: 'full-btn__label' }, restricted ? icon('lock', 'inline-ico') : null, label),
  h('span', null, kbd('T'), ' ', icon('down', showThread ? 'rot180' : '')));
  btn.addEventListener('click', () => toggleThread());
  const area = h('div', { id: 'full-area', class: 'full-area', hidden: !showThread });
  if (showThread) fillThreadArea(area);
  return h('section', { class: 'block', 'aria-labelledby': 'h-full' },
    h('h2', { id: 'h-full', class: 'sr-only' }, 'Full conversation'), btn, area);
}

export async function toggleThread(forceOpen) {
  if (!state.current) return;
  showThread = forceOpen === true ? true : !showThread;
  const area = document.getElementById('full-area');
  const btn = document.getElementById('full-btn');
  if (!area || !btn) return;
  btn.setAttribute('aria-expanded', String(showThread));
  const d = state.current;
  btn.querySelector('.full-btn__label').replaceChildren(
    d.thread_restricted ? icon('lock', 'inline-ico') : '',
    showThread ? 'Hide full conversation' : (d.thread_restricted ? 'Full conversation · restricted' : 'Show full conversation'));
  btn.querySelector(':scope > span:last-child svg')?.classList.toggle('rot180', showThread); // chevron only, not the lock
  area.hidden = !showThread;
  if (showThread) {
    await loadThread();
    area.scrollIntoView({ block: 'nearest' });
  }
}

async function loadThread() {
  const d = state.current;
  const area = document.getElementById('full-area');
  if (!area) return;
  if (d.thread_restricted) {
    state.thread = { caseId: d.case_id, version: d.version, error: { status: 403, scope: d.access_scope } };
    fillThreadArea(area);
    return;
  }
  if (state.thread && state.thread.caseId === d.case_id && state.thread.version === d.version && (state.thread.data || state.thread.error?.status === 403)) {
    fillThreadArea(area);
    return;
  }
  area.setAttribute('aria-busy', 'true');
  area.replaceChildren(h('div', { class: 'transcript' }, [0, 1, 2, 3].map(() => h('div', { class: 'turn' }, skel('24px', 12), skel('32px', 32), h('div', null, skel('30%', 12), skel('90%', 16, 'mt-2'))))));
  try {
    const raw = await get(`/cases/${encodeURIComponent(d.case_id)}/thread`);
    if (state.current !== d) return;
    const msgs = (raw && (raw.messages || raw)) || [];
    state.thread = {
      caseId: d.case_id, version: d.version,
      data: { ...raw, messages: (Array.isArray(msgs) ? msgs : []).map((m) => normalizeMessage(m, d.corrections)) },
    };
  } catch (err) {
    if (state.current !== d) return;
    state.thread = {
      caseId: d.case_id, version: d.version,
      error: { status: err.status, code: err.code, message: err.userMessage, scope: (err.body && err.body.error && err.body.error.scope) || d.access_scope },
    };
  } finally {
    area.removeAttribute('aria-busy');
  }
  fillThreadArea(area);
}

function fillThreadArea(area) {
  const t = state.thread;
  const d = state.current;
  if (!t) { area.replaceChildren(); return; }
  if (t.error && t.error.status === 403) {
    area.replaceChildren(h('div', { class: 'blocked', role: 'region', 'aria-labelledby': 'blk-h' },
      icon('lock'),
      h('div', null,
        h('h3', { id: 'blk-h' }, 'You do not have access to this conversation'),
        h('p', null, `It belongs to a restricted area${t.error.scope ? ` (${t.error.scope})` : ''} that your access does not cover.`),
        h('p', null, 'You can still read the summary and passages above. To get a decision, send the case to a senior reviewer or ask for context.'),
        h('p', null, 'Your attempt to open it has been recorded, as for every access check.'),
        h('p', null, 'Need access? Ask the data owner for this source.'))));
    return;
  }
  if (t.error) {
    const b = h('button', { type: 'button', class: 'btn btn--small' }, 'Try again');
    b.addEventListener('click', () => { state.thread = null; loadThread(); });
    area.replaceChildren(banner({ kind: 'danger', role: 'alert', body: t.error.status === 0 ? t.error.message : 'We could not load the conversation. Try again.', actions: [b] }));
    return;
  }
  const order = speakerOrder(d, t.data.messages);
  const inWindow = new Set((d.window && d.window.message_ids) || d.excerpt.map((m) => m.message_id));
  const turnOf = new Map(d.excerpt.map((m) => [m.message_id, m.turn]));
  const ctx = { d, order, turnOf };
  const rows = [];
  let wasIn = false;
  const msgs = t.data.messages;
  if ((t.data.missing_turns || 0) > 0 && !msgs.some((m) => m.flags.includes('missing_preceding_turn'))) rows.push(gapRow());
  msgs.forEach((m, i) => {
    const isIn = inWindow.has(m.message_id);
    if (isIn && !wasIn) rows.push(h('div', { class: 'window-mark' }, 'Start of the part the summary used'));
    if (!isIn && wasIn) rows.push(h('div', { class: 'window-mark' }, 'End of the part the summary used'));
    if (m.flags.includes('missing_preceding_turn')) rows.push(gapRow());
    rows.push(turnRow(m, ctx, { prefix: 'full', outside: !isIn, turnNo: isIn ? turnOf.get(m.message_id) : null }));
    wasIn = isIn;
    if (i === msgs.length - 1 && isIn) rows.push(h('div', { class: 'window-mark' }, 'End of the part the summary used'));
  });
  const withheld = t.data.withheld_count || 0;
  area.replaceChildren(...[
    withheld ? banner({ kind: 'neutral', iconName: 'lock', body: `${plural(withheld, 'message is', 'messages are')} withheld because they are outside your access.` }) : null,
    rows.length ? h('div', { class: 'transcript' }, rows) : h('p', { class: 'meta' }, 'This conversation has no messages.'),
  ].filter(Boolean));
}

// ---------------------------------------------------------------- History and about

function historySection({ d }) {
  if (!d.history.length) return null;
  const decisionOf = (v) => decisionLabel(v);
  return h('section', { class: 'block', 'aria-labelledby': 'h-hist' },
    h('details', { class: 'disclosure disclosure--flush' },
      h('summary', { id: 'h-hist' }, `History (${plural(d.history.length, 'change', 'changes')})`),
      h('ol', { class: 'history' }, d.history.map((x) => {
        const who = displayName(x.actor);
        return h('li', null,
          h('span', { class: 'meta' }, x.version !== null && x.version !== undefined ? `Version ${x.version}` : ''),
          h('span', { class: 'meta' }, fmtDateTime(x.at)),
          h('span', null, historyText(x, who, decisionOf)));
      }))));
}

function generatorLabel(g) {
  if (!g) return 'the rules-based summariser';
  if (g.startsWith('ollama:')) return `AI (${g.slice(7)})`;
  if (/extractive|fallback|rules/.test(g)) return 'the rules-based summariser';
  return humanize(g);
}

function aboutLine(d) {
  const s = d.score || {};
  return h('p', { class: 'about' },
    `Summary by ${generatorLabel(d.card.generator)}. `,
    s.model_version ? ['Model ', h('span', { class: 'mono' }, s.model_version), ', '] : null,
    s.rubric_version ? ['rubric ', h('span', { class: 'mono' }, s.rubric_version), '. '] : null,
    `Case version ${d.version}.`);
}

// ================================================================ action bar

function actionsFor(d) {
  const me = isMe(d.assignee);
  const s = d.status;
  if (s === 'resolved') {
    const label = decisionLabel(d.disposition && d.disposition.decision);
    return { primary: ['reopen', 'Reopen case', 'R'], secondary: [], more: [], hint: `Closed as ${label}. Reopen if there are new facts.` };
  }
  if (!me && s !== 'new' && s !== 'reopened') {
    return { primary: ['assign', 'Take over', 'A'], secondary: [], more: [], hint: d.assignee ? `${d.assignee} is reviewing this case.` : 'No one is reviewing this case.' };
  }
  if (d.thread_restricted) {
    // Decision, labels and corrections would fail with 403: offer the routes that work.
    const why = 'This conversation is outside your access, so you cannot record a decision.';
    if (s === 'pending_adjudication') {
      return { primary: ['context', 'Ask for context', 'C'], secondary: [], more: [], hint: `It is with a senior reviewer. ${why}` };
    }
    if (s === 'pending_context') {
      return { primary: ['escalate', 'Send to senior reviewer', 'E'], secondary: [], more: [['change-question', 'Change the question']], hint: `${why} Send it to someone who can see it.` };
    }
    return { primary: ['escalate', 'Send to senior reviewer', 'E'], secondary: [['context', 'Ask for context', 'C']], more: [], hint: `${why} Send it to someone who can see it.` };
  }
  if (s === 'new' || s === 'reopened') {
    return { primary: ['assign', 'Start review', 'A'], secondary: [], more: [], hint: 'Start the review to record a decision. This assigns the case to you.' };
  }
  const hint = 'When you are ready, record your decision.';
  if (s === 'assigned') {
    return { primary: ['decide', 'Record decision', 'D'], secondary: [['escalate', 'Send to senior reviewer', 'E'], ['context', 'Ask for context', 'C']], more: [['label', 'Add training label']], hint };
  }
  if (s === 'pending_context') {
    return { primary: ['decide', 'Record decision', 'D'], secondary: [['escalate', 'Send to senior reviewer', 'E']], more: [['change-question', 'Change the question'], ['label', 'Add training label']], hint };
  }
  if (s === 'pending_adjudication') {
    return { primary: ['decide', 'Record decision', 'D'], secondary: [['context', 'Ask for context', 'C']], more: [['label', 'Add training label']], hint };
  }
  return { primary: null, secondary: [], more: [], hint: '' };
}

export function runAction(name, trigger) {
  const d = state.current;
  if (!d || document.querySelector('dialog[open]')) return false;
  const a = actionsFor(d);
  const available = new Set([a.primary && a.primary[0], ...a.secondary.map((x) => x[0]), ...a.more.map((x) => x[0])].filter(Boolean));
  if (!available.has(name)) return false;
  switch (name) {
    case 'assign': assign(trigger); break;
    case 'decide': decisionDialog(); break;
    case 'context': contextDialog(); break;
    case 'change-question': contextDialog({ change: true }); break;
    case 'escalate': escalateDialog(); break;
    case 'reopen': reopenDialog(); break;
    case 'label': labelDialog(); break;
    default: return false;
  }
  return true;
}

function actionBar(d) {
  const a = actionsFor(d);
  const mk = ([name, label, key], cls) => {
    const b = h('button', { type: 'button', class: cls, 'data-action': name }, label, key ? kbd(key) : null);
    b.addEventListener('click', () => runAction(name, b));
    return b;
  };
  const moreItems = [
    ...a.secondary.map(([name, label]) => ({ label, cls: 'menu__item--narrow', onSelect: () => runAction(name) })),
    ...a.more.map(([name, label]) => ({ label, onSelect: () => runAction(name) })),
  ];
  const more = moreItems.length ? menuButton({ label: 'More', items: moreItems, up: true, btnClass: `btn btn--quiet${a.more.length ? '' : ' narrow-only'}` }) : null;
  return h('div', { class: 'action-bar', role: 'region', 'aria-label': 'Case actions' },
    h('span', { class: 'action-bar__hint' }, a.hint),
    more,
    a.secondary.map((x) => mk(x, 'btn ab-secondary')),
    a.primary ? mk(a.primary, 'btn btn--primary') : null);
}

async function assign(btn) {
  const d = state.current;
  if (!d) return;
  const buttons = el.pane.querySelectorAll('.action-bar button, .banner button');
  buttons.forEach((b) => { b.disabled = true; });
  const primary = btn || el.pane.querySelector('.action-bar .btn--primary');
  if (primary) primary.setAttribute('aria-busy', 'true');
  try {
    const res = await post(`/cases/${encodeURIComponent(d.case_id)}/assign`, { version: d.version });
    state.caseError = null;
    onCaseUpdated(res, { toast: `You are now reviewing ${d.case_id}.` });
  } catch (err) {
    if (err.status === 409) {
      state.caseConflict = true;
      announce('Someone else updated this case. Reload to see the latest version.', true);
    } else {
      state.caseError = err.network ? err.userMessage : err.message;
      announce(`Your change was not saved. ${state.caseError}`, true);
    }
    renderCase();
    el.pane.scrollTop = 0;
  }
}

export function currentCaseId() { return state.caseId; }
