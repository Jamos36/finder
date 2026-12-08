// Data page (UX_SPEC section 4).
import { h, icon, nextId } from './dom.js';
import { get, post, api } from './api.js';
import { coverageLabel, fmtDateTime, fmtNum, plural, fmtBytes, humanize } from './labels.js';
import { banner, toast, skel, announce } from './ui.js';
import { confirmDialog } from './dialogs.js';
import { state } from './state.js';

let root;
let onDataChanged = () => {};
let files = [];
let lastSourceId = 'upload';

export function initData({ dataChanged }) {
  root = document.getElementById('page-data');
  onDataChanged = dataChanged;
}

export function showData() {
  root.replaceChildren(h('div', { class: 'page' },
    h('h1', { class: 'page__title', id: 'page-title', tabindex: '-1' }, 'Data'),
    h('p', { class: 'page__intro' }, 'Add conversation files, or load the sample data to try things out. Below, you can check that each source is delivering everything it should.'),
    h('div', { class: 'page__grid' }, addCard(), sampleCard()),
    sourcesCard(),
    resetCard()));
  loadSources();
}

// ---------------------------------------------------------------- 4.1 add files

function addCard() {
  const srcId = nextId('f');
  const srcHint = `${srcId}-hint`;
  const srcErr = h('p', { class: 'field__error', id: `${srcId}-err`, hidden: true });
  const source = h('input', { class: 'input', id: srcId, type: 'text', value: lastSourceId, 'aria-describedby': srcHint, autocomplete: 'off' });
  const fileInput = h('input', { type: 'file', multiple: true, accept: '.txt,.jsonl', class: 'sr-only', tabindex: '-1', 'aria-hidden': 'true' });
  const choose = h('button', { type: 'button', class: 'linklike' }, 'choose files');
  const drop = h('div', { class: 'drop' }, icon('upload', 'drop__icon'), h('p', null, 'Drag files here, or ', choose), fileInput);
  const list = h('ul', { class: 'file-list', 'aria-label': 'Selected files' });
  const submit = h('button', { type: 'button', class: 'btn btn--primary' }, 'Add files');
  const result = h('div', { class: 'ingest-result', 'aria-live': 'polite' });

  const renderFiles = () => {
    list.replaceChildren(...files.map((f, i) => {
      const rm = h('button', { type: 'button', class: 'btn btn--quiet btn--icon', 'aria-label': `Remove ${f.name}` }, '×');
      rm.addEventListener('click', () => { files.splice(i, 1); renderFiles(); submit.focus(); });
      return h('li', null, icon('doc', 'inline-ico'), h('span', { class: 'file-list__name' }, f.name), h('span', { class: 'meta' }, fmtBytes(f.size)), rm);
    }));
    list.hidden = !files.length;
    submit.textContent = files.length ? `Add ${plural(files.length, 'file', 'files')}` : 'Add files';
    submit.disabled = !files.length;
  };
  const addFiles = (fl) => {
    for (const f of fl) {
      if (!files.some((x) => x.name === f.name && x.size === f.size)) files.push(f);
    }
    renderFiles();
  };
  choose.addEventListener('click', () => fileInput.click());
  fileInput.addEventListener('change', () => { addFiles(fileInput.files); fileInput.value = ''; });
  drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.classList.add('drop--over'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('drop--over'));
  drop.addEventListener('drop', (e) => {
    e.preventDefault();
    drop.classList.remove('drop--over');
    if (e.dataTransfer && e.dataTransfer.files) addFiles(e.dataTransfer.files);
  });

  submit.addEventListener('click', async () => {
    const sid = source.value.trim();
    if (!/^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/.test(sid)) {
      srcErr.replaceChildren(icon('alert'), document.createTextNode('Use a short name with letters, numbers, dots, dashes or underscores.'));
      srcErr.hidden = false;
      source.setAttribute('aria-invalid', 'true');
      source.setAttribute('aria-describedby', `${srcHint} ${srcId}-err`);
      source.focus();
      return;
    }
    srcErr.hidden = true;
    source.removeAttribute('aria-invalid');
    source.setAttribute('aria-describedby', srcHint);
    lastSourceId = sid;
    const form = new FormData();
    form.append('source_id', sid);
    for (const f of files) form.append('files', f, f.name);
    submit.setAttribute('aria-busy', 'true');
    submit.disabled = true;
    submit.textContent = 'Adding files…';
    try {
      const res = await api('/ingest', { method: 'POST', form });
      files = [];
      renderFiles();
      result.replaceChildren(ingestSummary(res));
      onDataChanged();
      loadSources();
    } catch (err) {
      result.replaceChildren(banner({ kind: 'danger', role: 'alert', body: `We could not add these files. ${err.userMessage}` }));
      renderFiles();
    } finally {
      submit.removeAttribute('aria-busy');
    }
  });
  renderFiles();

  return h('section', { class: 'card pad', 'aria-labelledby': 'h-add' },
    h('h2', { id: 'h-add', class: 'card__title' }, 'Add conversation files'),
    h('div', { class: 'field' },
      h('label', { class: 'field__label', for: srcId }, 'Source name (required)'),
      h('span', { class: 'field__hint', id: srcHint }, 'Where these files came from, for example “chat-export-dec”. Files with the same source name are checked together for gaps.'),
      source, srcErr),
    drop,
    h('p', { class: 'field__hint' }, 'Text files (.txt, one conversation per file) or JSON Lines files (.jsonl). UTF-8 only.'),
    list,
    h('div', { class: 'card__actions' }, submit),
    result);
}

function ingestSummary(res) {
  const r = res || {};
  const added = r.messages_added ?? r.messages_new ?? 0;
  const threads = r.threads ?? r.threads_processed ?? null;
  const cases = r.cases_created ?? null;
  const dups = r.duplicates_skipped ?? 0;
  const issues = Array.isArray(r.issues) ? r.issues : [];
  const lines = [
    `Added ${plural(added, 'message', 'messages')}${threads !== null ? ` in ${plural(threads, 'conversation', 'conversations')}` : ''}`,
  ];
  if (r.messages_new_version) lines.push(`${plural(r.messages_new_version, 'message was', 'messages were')} updated with a newer version`);
  if (cases !== null) lines.push(`${plural(cases, 'new case', 'new cases')} in the queue`);
  if (r.cases_updated) lines.push(`${plural(r.cases_updated, 'existing case', 'existing cases')} updated`);
  if (dups) lines.push(`${plural(dups, 'duplicate', 'duplicates')} skipped (already added before)`);
  announce(`Files added. ${lines.join('. ')}.`);
  return h('div', { class: 'result-panel' },
    h('h3', null, 'Files added'),
    h('ul', null, lines.map((l) => h('li', null, l))),
    issues.length ? h('div', null,
      h('h4', { class: 'section-label mt-3' }, 'Things to check'),
      h('ul', { class: 'issues' }, issues.map((i) => h('li', { class: `issue issue--${i.severity}` },
        h('strong', null, humanize(i.severity || 'info')),
        i.line !== null && i.line !== undefined ? ` · line ${i.line}` : '',
        ` · ${i.message}`)))) : null,
    h('p', { class: 'mt-3' }, h('a', { href: '#/review' }, 'Go to the queue')));
}

// ---------------------------------------------------------------- 4.2 sample data

function sampleCard() {
  const btn = h('button', { type: 'button', class: 'btn' }, 'Load sample data');
  const slot = h('div');
  btn.addEventListener('click', async () => {
    btn.setAttribute('aria-busy', 'true');
    btn.disabled = true;
    btn.textContent = 'Loading sample data…';
    try {
      await post('/demo/load');
      slot.replaceChildren();
      await onDataChanged();
      let n = state.openList.length;
      try { const q = await get('/queue?status=open'); n = q.length; } catch { /* keep */ }
      toast(`Sample data loaded. ${plural(n, 'case is', 'cases are')} ready.`, { href: '#/review', label: 'Review them' });
      loadSources();
    } catch (err) {
      slot.replaceChildren(banner({ kind: 'danger', role: 'alert', title: 'The sample data was not loaded.', body: err.userMessage }));
    } finally {
      btn.removeAttribute('aria-busy');
      btn.disabled = false;
      btn.textContent = 'Load sample data';
    }
  });
  return h('section', { class: 'card pad', 'aria-labelledby': 'h-sample' },
    h('h2', { id: 'h-sample', class: 'card__title' }, 'Sample data'),
    h('p', null, 'Load a set of made-up conversations that show every kind of case: refusals, missing messages, drafts, a blocked conversation and more. Loading it twice does not create duplicates.'),
    h('div', { class: 'card__actions' }, btn), slot);
}

// ---------------------------------------------------------------- 4.3 sources

function sourcesCard() {
  return h('section', { class: 'card pad', 'aria-labelledby': 'h-sources' },
    h('h2', { id: 'h-sources', class: 'card__title' }, 'Sources'),
    h('p', null, 'Each source should deliver data on a regular schedule. Gaps mean some conversations may be missing, so a quiet period is not proof that nothing happened.'),
    h('div', { id: 'sources-body', class: 'mt-3', 'aria-busy': 'true' }, skel('100%', 16), skel('100%', 16, 'mt-2'), skel('80%', 16, 'mt-2')));
}

async function loadSources() {
  const body = document.getElementById('sources-body');
  if (!body) return;
  body.setAttribute('aria-busy', 'true');
  try {
    const list = await get('/sources');
    body.replaceChildren(sourcesTable(Array.isArray(list) ? list : []));
  } catch (err) {
    const b = h('button', { type: 'button', class: 'btn btn--small' }, 'Try again');
    b.addEventListener('click', loadSources);
    body.replaceChildren(banner({ kind: 'danger', role: 'alert', body: err.network ? err.userMessage : `We could not load the sources. ${err.message}`, actions: [b] }));
  } finally {
    body.removeAttribute('aria-busy');
  }
}

function sourcesTable(list) {
  if (!list.length) return h('p', { class: 'empty-note' }, 'No sources yet. Add files or load the sample data above.');
  const rows = list.map((s) => {
    const events = Array.isArray(s.coverage) ? s.coverage : [];
    const latest = events[0] || s;
    const status = s.status || latest.status;
    const cov = coverageLabel(status);
    const observed = s.message_count ?? latest.observed_count ?? 0;
    const expected = latest.expected_count;
    const received = expected ? `${fmtNum(observed)} of ${fmtNum(expected)} expected` : plural(observed, 'message', 'messages');
    const lastGood = s.last_success || latest.last_success;
    const gapSeen = new Set();
    const gaps = [];
    for (const e of events.length ? events : [s]) {
      for (const g of (e.gaps || [])) {
        const key = `${g.start}|${g.end}|${g.reason}`;
        if (gapSeen.has(key)) continue;
        gapSeen.add(key);
        gaps.push(`No data from ${fmtDateTime(g.start)} to ${fmtDateTime(g.end)}${g.reason ? ` · ${g.reason}` : ''}`);
      }
    }
    const omissions = [...new Set((events.length ? events : [s]).flatMap((e) => e.known_omissions || []))];
    const cls = status === 'outage' ? 'row--outage' : status === 'degraded' ? 'row--degraded' : '';
    return h('tr', { class: cls },
      h('th', { scope: 'row' }, h('span', { class: 'mono' }, s.source_id)),
      h('td', null, h('span', { class: `cov cov--${status || 'unknown'}` }, h('span', { 'aria-hidden': 'true', class: 'cov__glyph' }, cov.glyph), ' ', cov.label)),
      h('td', { class: 'num' }, received),
      h('td', null, lastGood ? fmtDateTime(lastGood) : 'Never'),
      h('td', null,
        gaps.length || omissions.length
          ? h('ul', { class: 'gaps' }, gaps.map((g) => h('li', null, g)), omissions.map((o) => h('li', null, o)))
          : 'None'));
  });
  return h('div', { class: 'table-wrap' }, h('table', { class: 'tbl' },
    h('thead', null, h('tr', null, ['Source', 'Status', 'Received', 'Last good delivery', 'Gaps and known omissions'].map((t, i) => h('th', { scope: 'col', class: i === 2 ? 'num' : null }, t)))),
    h('tbody', null, rows)));
}

// ---------------------------------------------------------------- 4.4 start again

function resetCard() {
  const btn = h('button', { type: 'button', class: 'btn btn--danger-outline' }, 'Delete everything');
  btn.addEventListener('click', () => confirmDialog({
    title: 'Delete everything?',
    body: 'All cases, decisions and added files will be removed. Sample data can be loaded again afterwards.',
    confirmLabel: 'Delete everything',
    busyLabel: 'Deleting…',
    danger: true,
    onConfirm: () => post('/reset'),
    onSuccess: async () => {
      toast('Everything was deleted.');
      await onDataChanged({ reset: true });
      loadSources();
    },
  }));
  return h('section', { class: 'card pad card--danger', 'aria-labelledby': 'h-reset' },
    h('h2', { id: 'h-reset', class: 'card__title' }, 'Start again'),
    h('p', null, 'Delete all conversations, cases and decisions from this app. Use this only for demos and testing. This cannot be undone.'),
    h('div', { class: 'card__actions' }, btn));
}
