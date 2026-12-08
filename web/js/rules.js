// Rules and model page (UX_SPEC section 6).
import { h, icon } from './dom.js';
import { get, post } from './api.js';
import {
  ROUTING_ORDER, routingLabel, fmtDay, fmtDateTime, fmtNum, fmtPct, plural, humanize, LLM_FALLBACK_WORDS, parseDate,
} from './labels.js';
import { banner, toast, skel } from './ui.js';

let root;
let onHealthChanged = () => {};

export function initRules({ healthChanged }) {
  root = document.getElementById('page-rules');
  onHealthChanged = healthChanged;
}

export function showRules() {
  const pol = h('div', { 'aria-busy': 'true' }, skel('60%', 14), skel('90%', 14, 'mt-2'));
  const mdl = h('div', { 'aria-busy': 'true' }, skel('50%', 14), skel('100%', 80, 'mt-3'));
  const ai = h('div', { 'aria-busy': 'true' }, skel('80%', 14));
  const sts = h('div', { 'aria-busy': 'true' }, skel('100%', 60));
  root.replaceChildren(h('div', { class: 'page' },
    h('h1', { class: 'page__title', id: 'page-title', tabindex: '-1' }, 'Rules and model'),
    h('section', { class: 'card pad', 'aria-labelledby': 'h-rules' }, h('h2', { id: 'h-rules', class: 'card__title' }, 'Written rules'), pol),
    h('section', { class: 'card pad', 'aria-labelledby': 'h-model' }, h('h2', { id: 'h-model', class: 'card__title' }, 'Routing model'), mdl),
    h('section', { class: 'card pad', id: 'ai', 'aria-labelledby': 'h-ai' }, h('h2', { id: 'h-ai', class: 'card__title' }, 'AI summaries'), ai),
    h('section', { class: 'card pad', 'aria-labelledby': 'h-stats' }, h('h2', { id: 'h-stats', class: 'card__title' }, 'Queue at a glance'), sts)));

  load(pol, () => get('/policies'), renderPolicies, 'the written rules');
  load(mdl, () => get('/model'), (m) => renderModel(mdl, m), 'the model details');
  load(ai, () => get('/health'), (x) => { onHealthChanged(x); return renderAi(x); }, 'the AI status');
  load(sts, () => get('/stats'), renderStats, 'the queue figures');
}

async function load(slot, fetcher, render, what) {
  try {
    const data = await fetcher();
    slot.replaceChildren(render(data));
  } catch (err) {
    const b = h('button', { type: 'button', class: 'btn btn--small' }, 'Try again');
    b.addEventListener('click', () => { slot.replaceChildren(skel('60%', 14)); load(slot, fetcher, render, what); });
    slot.replaceChildren(banner({ kind: 'danger', role: 'alert', body: err.network ? err.userMessage : `We could not load ${what}. ${err.message}`, actions: [b] }));
  } finally {
    slot.removeAttribute('aria-busy');
  }
}

// ---------------------------------------------------------------- 6.1 policies

function renderPolicies(list) {
  const policies = Array.isArray(list) ? list : (list && list.policies) || [];
  if (!policies.length) {
    return banner({
      kind: 'neutral', iconName: 'doc',
      body: 'No written rules are loaded. That is fine. Cases can still be reviewed on the facts, and each case will say “No written rule loaded” instead of quoting one. To add rules, a policy owner puts approved rule files in the policies folder and restarts the app.',
    });
  }
  const now = Date.now();
  return h('ul', { class: 'policy-list' }, policies.map((p) => {
    const end = parseDate(p.effective_to);
    const ended = end && end.getTime() < now;
    const statusLabel = { draft: 'Draft · not in use', approved: 'Approved', retired: 'Retired' }[p.status] || humanize(p.status);
    const dates = p.effective_to
      ? `In force ${fmtDay(p.effective_from)} to ${fmtDay(p.effective_to)}`
      : `In force from ${fmtDay(p.effective_from)}`;
    const clauses = Array.isArray(p.clauses) ? p.clauses : [];
    const scope = Array.isArray(p.scope) ? p.scope : (p.scope ? [p.scope] : []);
    return h('li', { class: 'policy' },
      h('div', { class: 'policy__head' },
        h('h3', { class: 'policy__title' }, p.title || p.policy_id),
        h('span', { class: `status ${p.status === 'approved' ? 'status--new' : 'status--closed'}` }, statusLabel),
        ended ? h('span', { class: 'status status--closed' }, 'Ended') : null),
      h('p', { class: 'meta' }, h('span', { class: 'mono' }, p.policy_id), ` · version ${p.version}`),
      h('p', null, dates),
      ended ? h('p', { class: 'meta' }, 'Older cases still cite the version that was in force at the time.') : null,
      h('p', { class: 'meta' }, p.owner ? `Owner: ${p.owner}` : null, p.owner && scope.length ? ' · ' : null, scope.length ? `Applies to: ${scope.join(', ')}` : null),
      clauses.length ? h('details', { class: 'disclosure' },
        h('summary', null, `Show ${plural(clauses.length, 'clause', 'clauses')}`),
        h('ol', { class: 'clauses' }, clauses.map((c) => h('li', null,
          h('span', { class: 'mono clause-id' }, c.clause_id),
          h('p', null, c.text),
          c.definitions && c.definitions.length ? h('div', { class: 'clause-sub' }, h('p', { class: 'section-label' }, 'Definitions'), h('ul', null, c.definitions.map((x) => h('li', null, x)))) : null,
          c.exceptions && c.exceptions.length ? h('div', { class: 'clause-sub' }, h('p', { class: 'section-label' }, 'Exceptions'), h('ul', null, c.exceptions.map((x) => h('li', null, x)))) : null)))) : null);
  }));
}

// ---------------------------------------------------------------- 6.2 model

function kindLabel(m) {
  const k = String(m.kind || '');
  const v = String(m.version || m.model_version || '');
  if (k === 'seed' || /seed/.test(v) || /seed/.test(k)) return 'Built-in starter model';
  if (k === 'trained' || k) return 'Trained on your labels';
  return 'Model';
}

function renderModel(slot, info) {
  const m = info || {};
  const report = m.metrics ? m : (m.last_train_report || {});
  const version = m.version || m.model_version || report.model_version;
  const trainedAt = m.trained_at || report.trained_at;
  const n = m.n_examples ?? report.n_examples;
  const labelCounts = m.label_counts || report.label_counts || {};
  const analystCounts = m.analyst_label_counts || null;
  const metrics = report.metrics || m.metrics || {};
  const baseline = report.baseline_metrics || m.baseline_metrics || {};
  const notes = report.notes || m.notes || [];
  const errorSlot = h('div');

  const summary = [
    version ? ['Version ', h('span', { class: 'mono' }, version)] : 'Version not known',
    trainedAt ? ` · trained ${fmtDay(trainedAt)}` : null,
    n !== undefined && n !== null ? ` on ${plural(n, 'example', 'examples')}` : null,
    ` · ${kindLabel(m)}`,
  ];

  const countList = (obj) => ROUTING_ORDER.filter((k) => k in obj).concat(Object.keys(obj).filter((k) => !ROUTING_ORDER.includes(k)))
    .map((k) => h('li', null, h('span', null, routingLabel(k)), ' ', h('strong', null, fmtNum(obj[k]))));

  const classes = ROUTING_ORDER.filter((k) => metrics[k]).concat(Object.keys(metrics).filter((k) => !ROUTING_ORDER.includes(k) && metrics[k] && typeof metrics[k] === 'object' && 'precision' in metrics[k]));
  let table = null;
  if (classes.length) {
    const cell = (o, key) => h('td', { class: 'num' }, o && o[key] !== undefined ? fmtPct(o[key]) : '—');
    table = h('div', { class: 'table-wrap' }, h('table', { class: 'tbl' },
      h('thead', null, h('tr', null,
        h('th', { scope: 'col' }, 'Routing'),
        h('th', { scope: 'col', class: 'num' }, 'When it says this, how often it is right ', h('span', { class: 'meta' }, '(precision)')),
        h('th', { scope: 'col', class: 'num' }, 'Of the real cases, how many it finds ', h('span', { class: 'meta' }, '(recall)')),
        h('th', { scope: 'col', class: 'num' }, 'Balance of both ', h('span', { class: 'meta' }, '(F1)')))),
      h('tbody', null, classes.flatMap((k) => [
        h('tr', null, h('th', { scope: 'row' }, routingLabel(k)), cell(metrics[k], 'precision'), cell(metrics[k], 'recall'), cell(metrics[k], 'f1')),
        baseline[k] ? h('tr', { class: 'row--baseline' }, h('th', { scope: 'row', class: 'meta' }, 'Keyword-only, same data'),
          cell(baseline[k], 'precision'), cell(baseline[k], 'recall'), cell(baseline[k], 'f1')) : null,
      ]))));
  }

  const btn = h('button', { type: 'button', class: 'btn' }, 'Retrain with latest labels');
  btn.addEventListener('click', async () => {
    btn.setAttribute('aria-busy', 'true');
    btn.disabled = true;
    btn.textContent = 'Retraining…';
    try {
      const rep = await post('/model/train');
      let fresh = rep;
      try { fresh = await get('/model'); } catch { /* use report */ }
      slot.replaceChildren(renderModel(slot, fresh && (fresh.metrics || fresh.last_train_report) ? fresh : rep));
      toast(`Model retrained. Version ${rep.model_version || rep.version || ''} is now in use. Existing cases keep the version they were scored with.`);
    } catch (err) {
      btn.removeAttribute('aria-busy');
      btn.disabled = false;
      btn.textContent = 'Retrain with latest labels';
      errorSlot.replaceChildren(banner({ kind: 'danger', role: 'alert', title: 'The model was not retrained.', body: err.userMessage }));
    }
  });

  return h('div', { class: 'stack-gap' },
    h('p', null, summary),
    Object.keys(labelCounts).length ? h('div', null, h('p', { class: 'section-label' }, 'Training examples'), h('ul', { class: 'inline-counts' }, countList(labelCounts))) : null,
    analystCounts ? h('div', null, h('p', { class: 'section-label' }, 'Labels saved by analysts'),
      Object.keys(analystCounts).length ? h('ul', { class: 'inline-counts' }, countList(analystCounts)) : h('p', { class: 'meta' }, 'None yet.')) : null,
    table || h('p', { class: 'meta' }, 'No accuracy figures yet. They appear after the model is trained.'),
    notes.length ? h('ul', { class: 'notes' }, notes.map((x) => h('li', null, x))) : null,
    h('div', { class: 'retrain' }, btn, h('p', { class: 'meta' }, 'Uses the starter examples plus every label analysts have saved. Takes up to a minute.')),
    errorSlot);
}

// ---------------------------------------------------------------- 6.3 AI

function renderAi(health) {
  const llm = (health && health.llm) || {};
  let text;
  if (llm.enabled && llm.reachable) text = `AI summaries are on, using ${llm.model || 'a local model'}. If the AI cannot help with a case, the app writes the summary with simple rules instead and tells you.`;
  else if (llm.enabled) text = 'The AI service is not responding. New summaries are written with simple rules until it comes back. Nothing is lost.';
  else text = 'AI summaries are off. Every summary is written with simple rules: they pick passages but do not interpret them. You can still review every case.';
  return h('p', { class: 'ai-line' }, h('span', { class: `ai-state__dot ${aiDotClass(llm)}`, 'aria-hidden': 'true' }), text);
}

export function aiDotClass(llm) {
  if (llm.enabled && llm.reachable) return 'ai-state__dot--on';
  if (llm.enabled) return 'ai-state__dot--paused';
  return 'ai-state__dot--off';
}

// ---------------------------------------------------------------- 6.4 stats

function renderStats(s) {
  const by = (s && s.by_status) || {};
  const open = ['new', 'assigned', 'reopened', 'pending_context', 'pending_adjudication'].reduce((a, k) => a + (by[k] || 0), 0);
  const waiting = (by.pending_context || 0) + (by.pending_adjudication || 0);
  const closed = by.resolved || 0;
  const med = s && s.median_minutes_to_disposition;
  const fb = (s && (s.llm_fallback || s.llm_status)) || {};
  const fbEntries = Object.entries(fb).filter(([k, v]) => k !== 'ok' && v);
  const fbTotal = s && typeof s.llm_fallbacks === 'number' ? s.llm_fallbacks : fbEntries.reduce((a, [, v]) => a + v, 0);
  const tile = (n, label, extra) => h('div', { class: 'tile' }, h('p', { class: 'tile__n' }, n), h('p', { class: 'tile__label' }, label), extra || null);
  return h('div', { class: 'tiles' },
    tile(fmtNum(open), 'Open cases'),
    tile(fmtNum(waiting), 'Waiting'),
    tile(fmtNum(closed), 'Closed'),
    tile(med === null || med === undefined ? '—' : plural(Math.round(med), 'minute', 'minutes'), 'Typical time to decide'),
    tile(fmtNum(fbTotal), 'Summaries written by rules',
      fbEntries.length ? h('details', { class: 'disclosure disclosure--inline' }, h('summary', null, 'Why'),
        h('ul', { class: 'meta' }, fbEntries.map(([k, v]) => h('li', null, `${LLM_FALLBACK_WORDS[k] || humanize(k)}: ${fmtNum(v)}`)))) : null));
}

export { fmtDateTime, icon };
