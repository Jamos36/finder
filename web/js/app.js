// Entry point: header, identity picker, hash router.
import { h, icon, nextId } from './dom.js';
import { get } from './api.js';
import { state, setAnalyst, knownAnalysts, NAME_RE } from './state.js';
import { initReview, loadQueue, openCase, clearCase } from './review.js';
import { initData, showData } from './data.js';
import { initRules, showRules, aiDotClass } from './rules.js';
import { initKeys } from './keys.js';
import { toast, announce } from './ui.js';
import { shortcutsDialog } from './dialogs.js';

let page = null;
let serverAnalysts = [];

// ================================================================ routing

function parseHash() {
  const raw = (location.hash || '').replace(/^#/, '');
  const parts = raw.split('/').filter(Boolean);
  if (parts[0] === 'review') return { page: 'review', caseId: parts[1] ? decodeURIComponent(parts[1]) : null };
  if (parts[0] === 'data' && parts.length === 1) return { page: 'data' };
  if (parts[0] === 'rules' && parts.length === 1) return { page: 'rules' };
  return null;
}

export function go(hash) {
  if (location.hash === hash) route();
  else location.hash = hash;
}

function route() {
  const r = parseHash();
  if (!r) { location.replace('#/review'); return; }
  const changedPage = r.page !== page;
  page = r.page;
  document.body.dataset.page = page;
  for (const a of document.querySelectorAll('[data-nav]')) {
    if (a.dataset.nav === page) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  }
  document.getElementById('workspace').hidden = page !== 'review';
  document.getElementById('page-data').hidden = page !== 'data';
  document.getElementById('page-rules').hidden = page !== 'rules';
  document.getElementById('skip-link').setAttribute('href', page === 'review' ? '#case-title' : '#page-title');
  closeNavMenu();

  if (page === 'review') {
    document.title = r.caseId ? `${r.caseId} · Conversation review` : 'Review · Conversation review';
    if (changedPage) loadQueue({ quiet: state.queueLoaded });
    if (r.caseId) openCase(r.caseId, { focus: !changedPage || true });
    else clearCase();
  } else if (page === 'data') {
    document.title = 'Data · Conversation review';
    showData();
    if (changedPage) document.getElementById('page-title')?.focus();
  } else {
    document.title = 'Rules and model · Conversation review';
    showRules();
    if (changedPage) document.getElementById('page-title')?.focus();
  }
}

// Skip link: focus the target instead of changing the hash route.
function initSkipLink() {
  const a = document.getElementById('skip-link');
  a.addEventListener('click', (e) => {
    e.preventDefault();
    const id = a.getAttribute('href').slice(1);
    const t = document.getElementById(id) || document.querySelector('main');
    if (t) { if (!t.hasAttribute('tabindex')) t.setAttribute('tabindex', '-1'); t.focus(); }
  });
}

// ================================================================ header

async function refreshHealth(data) {
  const el = document.getElementById('ai-state');
  try {
    const hx = data || await get('/health');
    state.health = hx;
    const ver = document.getElementById('app-version');
    if (hx.version) {
      ver.textContent = `v${hx.version}`;
      ver.title = `Version ${hx.version}`;
      ver.hidden = false;
    }
    const llm = hx.llm || {};
    let long; let short;
    if (llm.enabled && llm.reachable) { long = 'AI summaries on'; short = 'AI on'; }
    else if (llm.enabled) { long = 'AI summaries paused'; short = 'AI paused'; }
    else { long = 'AI summaries off'; short = 'AI off'; }
    el.replaceChildren(
      h('span', { class: `ai-state__dot ${aiDotClass(llm)}`, 'aria-hidden': 'true' }),
      h('span', { class: 'ai-state__label-long' }, long),
      h('span', { class: 'ai-state__label-short', 'aria-hidden': 'true' }, short));
    el.setAttribute('aria-label', `${long}. Details on the Rules and model page.`);
    el.hidden = false;
  } catch {
    el.hidden = true;
  }
}

function renderWho() {
  const btn = document.getElementById('who-btn');
  btn.replaceChildren(h('span', { class: 'who__label' }, 'Reviewing as '), h('strong', null, state.analyst), icon('down'));
}

async function loadMe() {
  try {
    const me = await get('/me');
    state.scopes = Array.isArray(me.scopes) ? me.scopes : [];
  } catch {
    state.scopes = [];
  }
}

function initWho() {
  const btn = document.getElementById('who-btn');
  const pop = document.getElementById('who-pop');
  renderWho();

  const close = (focus) => {
    pop.hidden = true;
    btn.setAttribute('aria-expanded', 'false');
    if (focus) btn.focus();
  };
  const open = async () => {
    pop.hidden = false;
    btn.setAttribute('aria-expanded', 'true');
    renderPop();
    pop.querySelector('input:checked, input')?.focus();
    if (!serverAnalysts.length) {
      try {
        const res = await get('/analysts');
        const list = Array.isArray(res) ? res : (res && res.analysts) || [];
        serverAnalysts = list.map((x) => (typeof x === 'string' ? x : x && (x.name || x.analyst))).filter((n) => n && NAME_RE.test(n));
        if (!pop.hidden && serverAnalysts.length) { renderPop(); pop.querySelector('input:checked')?.focus(); }
      } catch { /* optional endpoint */ }
    }
  };
  btn.addEventListener('click', (e) => { e.stopPropagation(); if (pop.hidden) open(); else close(false); });
  document.addEventListener('click', (e) => { if (!pop.hidden && !e.target.closest('#who-pop, #who-btn')) close(false); });
  pop.addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(true); } });

  function renderPop() {
    const titleId = 'who-title';
    const names = knownAnalysts(serverAnalysts);
    if (!names.includes(state.analyst)) names.push(state.analyst);
    const inputId = nextId('f');
    const errId = `${inputId}-err`;
    const other = h('input', { class: 'input', id: inputId, type: 'text', autocomplete: 'off', maxlength: '40' });
    const err = h('p', { class: 'field__error', id: errId, hidden: true });
    const use = h('button', { type: 'button', class: 'btn btn--small' }, 'Use this name');
    const submitOther = () => {
      const v = other.value.trim();
      if (!NAME_RE.test(v)) {
        err.replaceChildren(icon('alert'), document.createTextNode('Use letters, numbers, dots, dashes or underscores.'));
        err.hidden = false;
        other.setAttribute('aria-invalid', 'true');
        other.setAttribute('aria-describedby', errId);
        other.focus();
        return;
      }
      choose(v);
    };
    use.addEventListener('click', submitOther);
    other.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); submitOther(); } });
    const fs = h('fieldset', { class: 'who-list' }, h('legend', { class: 'sr-only' }, 'Known names'),
      names.map((n) => {
        const r = h('input', { type: 'radio', name: 'who', value: n, checked: n === state.analyst });
        r.addEventListener('change', () => choose(n));
        return h('label', { class: 'who-option' }, r, h('span', null, n));
      }));
    pop.replaceChildren(
      h('h2', { id: titleId, class: 'who-pop__title' }, 'Who is reviewing?'),
      fs,
      h('div', { class: 'field' }, h('label', { class: 'field__label', for: inputId }, 'Another name'),
        h('div', { class: 'who-other' }, other, use), err),
      state.scopes.length ? h('p', { class: 'meta' }, `Your access: ${state.scopes.join(', ')}`) : null,
      h('p', { class: 'meta' }, 'This is a demo sign-in. Your name is attached to every decision you make.'));
    pop.setAttribute('aria-labelledby', titleId);
  }

  async function choose(name) {
    if (name === state.analyst) { close(true); return; }
    setAnalyst(name);
    renderWho();
    close(true);
    await loadMe();
    toast(`You are now reviewing as ${name}.`);
    if (page === 'review') {
      await loadQueue({ quiet: true });
      if (state.caseId) openCase(state.caseId, { focus: false });
    } else route();
  }
}

// Mobile nav menu
function closeNavMenu() {
  const b = document.getElementById('nav-menu-btn');
  const nav = document.getElementById('main-nav');
  if (!b) return;
  b.setAttribute('aria-expanded', 'false');
  nav.classList.remove('nav--open');
}
function initNavMenu() {
  const b = document.getElementById('nav-menu-btn');
  const nav = document.getElementById('main-nav');
  b.addEventListener('click', (e) => {
    e.stopPropagation();
    const on = b.getAttribute('aria-expanded') !== 'true';
    b.setAttribute('aria-expanded', String(on));
    nav.classList.toggle('nav--open', on);
    if (on) nav.querySelector('a')?.focus();
  });
  nav.addEventListener('keydown', (e) => { if (e.key === 'Escape' && nav.classList.contains('nav--open')) { closeNavMenu(); b.focus(); } });
  document.addEventListener('click', (e) => { if (!e.target.closest('#main-nav, #nav-menu-btn')) closeNavMenu(); });
}

// ================================================================ boot

async function dataChanged(opts = {}) {
  if (opts.reset) {
    state.caseId = null;
    state.current = null;
  }
  state.queueLoaded = false;
  await loadQueue({ quiet: true });
}

function boot() {
  initSkipLink();
  initReview({ go });
  initData({ dataChanged });
  initRules({ healthChanged: (x) => refreshHealth(x) });
  initKeys({ go, currentPage: () => page });
  initWho();
  initNavMenu();
  document.getElementById('help-btn').addEventListener('click', () => shortcutsDialog());
  window.addEventListener('hashchange', route);
  refreshHealth();
  setInterval(() => refreshHealth(), 60000);
  loadMe();
  route();
  announce('Conversation review is ready.');
}

boot();
