// The dialogs (UX_SPEC section 5). Native <dialog> + showModal().
import { h, icon, nextId, kbd } from './dom.js';
import { post } from './api.js';
import { state } from './state.js';
import { DECISIONS, ROUTING, ROUTING_ORDER, routingLabel } from './labels.js';
import { banner, announce, spkChip, speakerName } from './ui.js';
import { speakerOrder } from './model.js';

const IS_MAC = /Mac|iPhone|iPad/.test(navigator.platform || '');

// Hooks supplied by review.js so dialogs can reload and re-render the case.
const hooks = { reloadCase: async () => null, onCaseUpdated: () => {} };
export function setDialogHooks(h2) { Object.assign(hooks, h2); }

export function dialogOpen() {
  return !!document.querySelector('dialog[open]');
}

// ---------------------------------------------------------------- field helpers

export function textField({ label, required, hint, value = '', multiline = false, name, placeholder, inputClass }) {
  const id = nextId('f');
  const hintId = hint ? `${id}-hint` : null;
  const errId = `${id}-err`;
  const input = multiline
    ? h('textarea', { class: 'textarea', id, name: name || null, placeholder: placeholder || null })
    : h('input', { class: inputClass || 'input', id, type: 'text', name: name || null, placeholder: placeholder || null });
  input.value = value || '';
  const err = h('p', { class: 'field__error', id: errId, hidden: true });
  input.setAttribute('aria-describedby', [hintId].filter(Boolean).join(' ') || errId);
  const wrap = h('div', { class: 'field' },
    h('label', { class: 'field__label', for: id }, label + (required ? ' (required)' : '')),
    hint ? h('span', { class: 'field__hint', id: hintId }, hint) : null,
    input, err);
  return {
    wrap, input,
    setError(msg) {
      if (msg) {
        err.replaceChildren(icon('alert'), document.createTextNode(msg));
        err.hidden = false;
        input.setAttribute('aria-invalid', 'true');
        input.setAttribute('aria-describedby', [hintId, errId].filter(Boolean).join(' '));
      } else {
        err.hidden = true;
        input.removeAttribute('aria-invalid');
        input.setAttribute('aria-describedby', [hintId].filter(Boolean).join(' ') || errId);
      }
    },
  };
}

function radioCards({ legend, name, options, value, required, withKeys }) {
  const id = nextId('rg');
  const errId = `${id}-err`;
  const err = h('p', { class: 'field__error', id: errId, hidden: true });
  const fs = h('fieldset', { class: 'decision-list', 'aria-describedby': errId },
    h('legend', null, legend + (required ? ' (required)' : '')));
  options.forEach((o, i) => {
    const input = h('input', { type: 'radio', name, value: o.value });
    if (value === o.value) input.checked = true;
    fs.append(h('label', { class: 'choice' }, input,
      h('span', null,
        h('span', { class: 'choice__title' }, o.title),
        withKeys ? h('kbd', { class: 'choice__key kbd-hint', 'aria-hidden': 'true' }, String(i + 1)) : null,
        o.desc ? h('span', { class: 'choice__desc' }, o.desc) : null)));
  });
  fs.append(err);
  return {
    wrap: fs,
    get value() { const c = fs.querySelector('input:checked'); return c ? c.value : null; },
    select(i) {
      const inputs = fs.querySelectorAll('input[type=radio]');
      if (inputs[i]) { inputs[i].checked = true; inputs[i].focus(); }
    },
    focus() { (fs.querySelector('input:checked') || fs.querySelector('input'))?.focus(); },
    setError(msg) {
      err.hidden = !msg;
      if (msg) err.replaceChildren(icon('alert'), document.createTextNode(msg));
    },
  };
}

// ---------------------------------------------------------------- generic dialog

/**
 * Opens a dialog with a form. `submit()` performs the write and returns the new
 * case detail (or anything). Handles busy state, 409, other errors, Ctrl+Enter.
 */
export function formDialog({
  title, subtitle, intro, body = [], submitLabel, busyLabel = 'Saving…', submitClass = 'btn btn--primary',
  validate = () => null, submit, onSuccess, writesCase = true, cancelLabel = 'Cancel', initialFocus, onKey,
  wide = false,
}) {
  const trigger = document.activeElement;
  const titleId = nextId('dlg-title');
  const alertSlot = h('div', { class: 'dlg__alerts' });
  const submitBtn = h('button', { type: 'submit', class: submitClass }, submitLabel);
  const cancelBtn = h('button', { type: 'button', class: 'btn' }, cancelLabel);
  const form = h('form', { novalidate: true },
    h('div', { class: 'dlg__head' },
      h('h2', { class: 'dlg__title', id: titleId }, title),
      subtitle ? h('p', { class: 'meta dlg__sub' }, subtitle) : null),
    h('div', { class: 'dlg__body' }, alertSlot, intro ? h('p', { class: 'dlg__intro' }, intro) : null, body),
    h('div', { class: 'dlg__foot' }, cancelBtn, submitBtn));
  const dlg = h('dialog', { class: wide ? 'dlg dlg--wide' : 'dlg', 'aria-labelledby': titleId }, form);
  document.body.append(dlg);

  let conflicted = false;
  let busy = false;

  const close = () => { if (dlg.open) dlg.close(); };
  dlg.addEventListener('close', () => {
    dlg.remove();
    if (trigger && document.contains(trigger)) trigger.focus();
  });
  cancelBtn.addEventListener('click', close);
  dlg.addEventListener('cancel', (e) => { if (busy) e.preventDefault(); });

  function showConflict() {
    conflicted = true;
    submitBtn.disabled = true;
    const reloadBtn = h('button', { type: 'button', class: 'btn btn--small' }, 'Reload case');
    reloadBtn.addEventListener('click', async () => {
      reloadBtn.setAttribute('aria-busy', 'true');
      reloadBtn.disabled = true;
      try {
        await hooks.reloadCase();
        conflicted = false;
        submitBtn.disabled = false;
        alertSlot.replaceChildren(banner({
          kind: 'info', title: 'Case reloaded.',
          body: `It is now at version ${state.current ? state.current.version : '?'}. Check your text, then save again if it still applies.`,
        }));
        announce('Case reloaded. You can save again.');
        submitBtn.focus();
      } catch (e) {
        reloadBtn.removeAttribute('aria-busy');
        reloadBtn.disabled = false;
        alertSlot.replaceChildren(banner({ kind: 'danger', role: 'alert', title: 'We could not reload the case.', body: e.userMessage || e.message }));
      }
    });
    alertSlot.replaceChildren(banner({
      kind: 'danger', role: 'alert',
      title: 'Someone else updated this case while you were working.',
      body: 'Reload to see their changes. Your text is kept here so you can copy it.',
      actions: [reloadBtn],
    }));
    announce('Someone else updated this case while you were working. Reload to see their changes.', true);
    reloadBtn.focus();
  }

  function showError(err) {
    const msg = err.network ? err.userMessage : err.message;
    alertSlot.replaceChildren(banner({
      kind: 'danger', role: 'alert', title: 'Your change was not saved.', body: msg,
    }));
    announce(`Your change was not saved. ${msg}`, true);
  }

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (busy || conflicted) return;
    const invalid = validate();
    if (invalid) {
      if (invalid.focus) invalid.focus();
      return;
    }
    busy = true;
    const label = submitBtn.textContent;
    submitBtn.setAttribute('aria-busy', 'true');
    submitBtn.textContent = busyLabel;
    cancelBtn.disabled = true;
    try {
      const result = await submit();
      busy = false;
      close();
      if (onSuccess) onSuccess(result);
    } catch (err) {
      busy = false;
      submitBtn.removeAttribute('aria-busy');
      submitBtn.textContent = label;
      cancelBtn.disabled = false;
      if (writesCase && err.status === 409) showConflict();
      else showError(err);
    }
  });

  dlg.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      form.requestSubmit(submitBtn);
      return;
    }
    if (onKey) onKey(e);
  });

  dlg.showModal();
  const focusTarget = initialFocus ? initialFocus() : form.querySelector('.dlg__body input, .dlg__body textarea, .dlg__body select');
  if (focusTarget) focusTarget.focus();
  return { dlg, close, submitBtn };
}

function caseSubtitle(d) {
  return [h('span', { class: 'mono' }, d.case_id), ' · ', d.reason || d.card.reason];
}

function required(field, message) {
  const v = field.input.value.trim();
  if (!v) { field.setError(message); return false; }
  field.setError(null);
  return true;
}

/** POST a case write with the *current* version; update app state on success. */
async function write(action, body) {
  const d = state.current;
  const res = await post(`/cases/${encodeURIComponent(d.case_id)}/${action}`, { version: d.version, ...body });
  return res;
}

// ---------------------------------------------------------------- 5.1 Record decision

export function decisionDialog() {
  const d = state.current;
  const decision = radioCards({ legend: 'Decision', name: 'decision', options: DECISIONS, required: true, withKeys: true });
  const why = textField({
    label: 'Why?', required: true, multiline: true,
    hint: 'Say what you based this on, so someone else can follow your reasoning. Mention message numbers if it helps.',
  });
  const route = radioCards({
    legend: 'How should conversations like this be routed?', name: 'route',
    options: ROUTING_ORDER.map((v) => ({ value: v, title: ROUTING[v].label })),
  });
  const train = h('details', { class: 'disclosure' }, h('summary', null, 'Also help train the model (optional)'), route.wrap);

  let labelled = false; // label already saved (retry after a disposition failure must not re-label)

  return formDialog({
    title: 'Record your decision',
    subtitle: caseSubtitle(d),
    body: [decision.wrap, why.wrap, train],
    submitLabel: 'Save decision',
    validate() {
      let first = null;
      if (!decision.value) { decision.setError('Choose a decision.'); first = first || { focus: () => decision.focus() }; } else decision.setError(null);
      const text = why.input.value.trim();
      if (text.length < 10) { why.setError('Add a short reason. Others will rely on it.'); first = first || why.input; } else why.setError(null);
      return first;
    },
    async submit() {
      const cur = state.current;
      if (route.value && !labelled) {
        const rejected = cur.rejected;
        const ids = (spans) => [...new Set(spans.filter((s) => !rejected.has(s.evidence_id) && s.message_id).map((s) => s.message_id))];
        const afterLabel = await write('label', {
          routing_target: route.value,
          target_speaker: cur.card.target_speaker || null,
          supporting_message_ids: ids(cur.card.evidence),
          contrary_message_ids: ids(cur.card.counterevidence),
        });
        labelled = true;
        hooks.onCaseUpdated(afterLabel, { silent: true });
      }
      return write('disposition', { decision: decision.value, rationale: why.input.value.trim() });
    },
    onSuccess(res) {
      hooks.onCaseUpdated(res, { decided: true });
    },
    onKey(e) {
      const t = e.target;
      if (t.closest('textarea, input[type=text]')) return;
      if (/^[1-4]$/.test(e.key)) { e.preventDefault(); decision.select(Number(e.key) - 1); }
    },
    initialFocus: () => decision.wrap.querySelector('input'),
  });
}

// ---------------------------------------------------------------- 5.2 Ask for context

export function contextDialog({ change = false } = {}) {
  const d = state.current;
  const q = textField({ label: 'What do you need to know?', required: true, multiline: true, value: d.card.open_question || '' });
  return formDialog({
    title: change ? 'Change the question' : 'Ask for context',
    subtitle: caseSubtitle(d),
    intro: 'The case will wait until you have the answer. You can still record a decision at any time.',
    body: [q.wrap],
    submitLabel: 'Ask',
    busyLabel: 'Asking…',
    validate: () => (required(q, 'Write the question you need answered.') ? null : q.input),
    submit: () => write('request-context', { question: q.input.value.trim() }),
    onSuccess: (res) => hooks.onCaseUpdated(res, { toast: 'Case is waiting for context.' }),
  });
}

// ---------------------------------------------------------------- 5.3 Senior reviewer

export function escalateDialog() {
  const d = state.current;
  const note = textField({ label: 'What should they look at?', required: true, multiline: true });
  return formDialog({
    title: 'Send to a senior reviewer',
    subtitle: caseSubtitle(d),
    intro: 'Use this when you are unsure, disagree with a colleague, or think the wrong person has been linked to a message.',
    body: [note.wrap],
    submitLabel: 'Send',
    busyLabel: 'Sending…',
    validate: () => (required(note, 'Say what the senior reviewer should look at.') ? null : note.input),
    submit: () => write('escalate', { note: note.input.value.trim() }),
    onSuccess: (res) => hooks.onCaseUpdated(res, { toast: 'Case sent to a senior reviewer.' }),
  });
}

// ---------------------------------------------------------------- 5.4 Reopen

export function reopenDialog() {
  const d = state.current;
  const reason = textField({ label: 'What is new?', required: true, multiline: true });
  return formDialog({
    title: 'Reopen this case',
    subtitle: caseSubtitle(d),
    intro: 'Reopen when there are new facts. The earlier decision stays in the history.',
    body: [reason.wrap],
    submitLabel: 'Reopen',
    busyLabel: 'Reopening…',
    validate: () => (required(reason, 'Say what is new.') ? null : reason.input),
    submit: () => write('reopen', { reason: reason.input.value.trim() }),
    onSuccess: (res) => hooks.onCaseUpdated(res, { toast: `${d.case_id} is open again.` }),
  });
}

// ---------------------------------------------------------------- 5.5 Disagree with reading

export function rejectDialog(span) {
  const d = state.current;
  const order = speakerOrder(d);
  const note = textField({
    label: 'How do you read it?', required: true, multiline: true,
    hint: 'For example: “B is quoting A, not making the request.”',
  });
  const quote = h('div', { class: 'dlg-quote' },
    h('div', { class: 'ev__who' }, spkChip(span.speaker, order), `${speakerName(span.speaker)} said`),
    h('blockquote', { class: 'ev__quote' }, span.text),
    span.note ? h('p', { class: 'ev__reading' }, h('span', { class: 'ev__reading-label' }, 'How the summary reads it: '), span.note) : null);
  return formDialog({
    title: 'Disagree with this reading',
    subtitle: caseSubtitle(d),
    body: [quote, h('p', { class: 'dlg__intro' }, 'The quote stays on record exactly as written. You are only disagreeing with what it was taken to mean.'), note.wrap],
    submitLabel: 'Save my reading',
    validate: () => (required(note, 'Say how you read it.') ? null : note.input),
    submit: () => write('reject-interpretation', { evidence_id: span.evidence_id, note: note.input.value.trim() }),
    onSuccess: (res) => hooks.onCaseUpdated(res, { toast: 'Your reading is saved. The quote is unchanged.' }),
  });
}

// ---------------------------------------------------------------- 5.6 Wrong speaker

export function speakerDialog(message, speakers) {
  const d = state.current;
  const selId = nextId('f');
  const OTHER = '__other__';
  const select = h('select', { class: 'select', id: selId });
  for (const s of speakers) select.append(h('option', { value: s }, s));
  select.append(h('option', { value: OTHER }, 'Someone else…'));
  const current = message.speaker;
  const firstOther = speakers.find((s) => s !== current);
  select.value = firstOther || OTHER;
  const selErr = h('p', { class: 'field__error', hidden: true });
  const other = textField({ label: 'Name or pseudonym', required: true });
  other.wrap.hidden = select.value !== OTHER;
  select.addEventListener('change', () => {
    other.wrap.hidden = select.value !== OTHER;
    if (!other.wrap.hidden) other.input.focus();
  });
  const note = textField({ label: 'Note (optional)', multiline: true, hint: 'How you know, for example “Signed by C at the end.”' });
  const preview = h('div', { class: 'dlg-quote' },
    h('p', { class: 'meta' }, `Message ${message.turn ?? ''} · currently shown as ${speakerName(current)}`),
    h('blockquote', { class: 'ev__quote' }, message.text));
  return formDialog({
    title: 'Who wrote this message?',
    subtitle: caseSubtitle(d),
    body: [preview,
      h('div', { class: 'field' }, h('label', { class: 'field__label', for: selId }, 'Correct speaker (required)'), select, selErr),
      other.wrap, note.wrap],
    submitLabel: 'Save correction',
    validate() {
      if (select.value === OTHER) return required(other, 'Enter a name or pseudonym.') ? null : other.input;
      return null;
    },
    submit: () => write('correct-actor', {
      message_id: message.message_id,
      corrected_speaker: select.value === OTHER ? other.input.value.trim() : select.value,
      note: note.input.value.trim(),
    }),
    onSuccess: (res) => hooks.onCaseUpdated(res, { toast: 'Speaker corrected. The original stays in the history.' }),
  });
}

// ---------------------------------------------------------------- 5.7 Training label

export function labelDialog() {
  const d = state.current;
  const route = radioCards({
    legend: 'How should this conversation be routed?', name: 'lroute', required: true,
    options: ROUTING_ORDER.map((v) => ({ value: v, title: ROUTING[v].label })),
    value: d.routing_target,
  });
  const speakers = speakerOrder(d);
  const spkId = nextId('f');
  const spkSel = h('select', { class: 'select', id: spkId },
    speakers.map((s) => h('option', { value: s }, s)),
    h('option', { value: '' }, 'No one in particular'));
  spkSel.value = d.card.target_speaker || '';

  const rejected = d.rejected;
  const supIds = new Set(d.card.evidence.filter((s) => !rejected.has(s.evidence_id)).map((s) => s.message_id));
  const conIds = new Set(d.card.counterevidence.filter((s) => !rejected.has(s.evidence_id)).map((s) => s.message_id));
  const turns = d.excerpt.filter((m) => m.kind !== 'action' || m.text);
  const checklist = (legend, preset) => {
    const fs = h('fieldset', { class: 'checklist' }, h('legend', null, legend));
    if (!turns.length) fs.append(h('p', { class: 'meta' }, 'No messages in the exchange.'));
    for (const m of turns) {
      const text = (m.withheld ? 'Text withheld' : (m.text || '')).slice(0, 48);
      fs.append(h('label', { class: 'check' },
        h('input', { type: 'checkbox', value: m.message_id, checked: preset.has(m.message_id) }),
        h('span', null, `${m.turn ?? '—'} · ${speakerName(m.speaker)} · ${text}${(m.text || '').length > 48 ? '…' : ''}`)));
    }
    return fs;
  };
  const sup = checklist('Supporting messages', supIds);
  const con = checklist('Contrary messages', conIds);
  const missing = textField({ label: 'Missing fact (optional)', hint: 'What would you need to know to be sure?' });
  const defect = h('input', { type: 'checkbox', id: nextId('f') });
  const checked = (fs) => [...fs.querySelectorAll('input:checked')].map((i) => i.value);

  return formDialog({
    title: 'Add a training label',
    subtitle: caseSubtitle(d),
    intro: "Labels teach the model which conversations need a look. They do not change this case's decision.",
    body: [route.wrap,
      h('div', { class: 'field' }, h('label', { class: 'field__label', for: spkId }, 'Whose message is the focus?'), spkSel),
      sup, con, missing.wrap,
      h('label', { class: 'check' }, defect, h('span', null, 'The review question does not fit this case'))],
    submitLabel: 'Save label',
    validate() {
      if (!route.value) { route.setError('Choose how it should be routed.'); return { focus: () => route.focus() }; }
      route.setError(null);
      return null;
    },
    submit: () => write('label', {
      routing_target: route.value,
      target_speaker: spkSel.value || null,
      supporting_message_ids: checked(sup),
      contrary_message_ids: checked(con),
      missing_fact: missing.input.value.trim() || null,
      // Backend models rubric_defect as an optional string; send the reason text when ticked.
      rubric_defect: defect.checked ? 'The review question does not fit this case' : null,
    }),
    onSuccess: (res) => hooks.onCaseUpdated(res, { toast: 'Label saved. It will be used next time the model is retrained.' }),
    initialFocus: () => route.wrap.querySelector('input:checked') || route.wrap.querySelector('input'),
  });
}

// ---------------------------------------------------------------- confirm

export function confirmDialog({ title, body, confirmLabel, busyLabel, danger, onConfirm, onSuccess }) {
  const res = formDialog({
    title, intro: body, submitLabel: confirmLabel, busyLabel: busyLabel || 'Working…',
    submitClass: danger ? 'btn btn--danger' : 'btn btn--primary',
    writesCase: false,
    submit: onConfirm,
    onSuccess,
    initialFocus: () => null,
  });
  // "Cancel" has default focus.
  res.dlg.querySelector('.dlg__foot .btn').focus();
  return res;
}

// ---------------------------------------------------------------- 5.8 Shortcuts

export const SHORTCUTS = [
  [['J', 'K'], 'Next or previous case in the queue'],
  [['/'], 'Search cases'],
  [['A'], 'Start review or take over'],
  [['D'], 'Record decision'],
  [['C'], 'Ask for context'],
  [['E'], 'Send to senior reviewer'],
  [['R'], 'Reopen a closed case'],
  [['T'], 'Show or hide the full conversation'],
  [['G', 'Q'], 'Go to Review'],
  [['G', 'D'], 'Go to Data'],
  [['G', 'R'], 'Go to Rules and model'],
  [['?'], 'Show keyboard shortcuts'],
  [['Esc'], 'Close a dialog or menu; clear search when search is focused'],
  [['1', '4'], 'In the decision dialog: choose a decision'],
  [[IS_MAC ? '⌘' : 'Ctrl', 'Enter'], 'In any dialog: save'],
];

export function shortcutsDialog() {
  const trigger = document.activeElement;
  const titleId = nextId('dlg-title');
  const joiner = (keys, label) => {
    if (label.startsWith('Next')) return [h('kbd', null, 'J'), ' / ', h('kbd', null, 'K')];
    if (keys[0] === 'G') return [h('kbd', null, 'G'), ' then ', h('kbd', null, keys[1])];
    if (keys[0] === '1') return [h('kbd', null, '1'), ' to ', h('kbd', null, '4')];
    if (keys.length === 2) return [h('kbd', null, keys[0]), ' + ', h('kbd', null, keys[1])];
    return [h('kbd', null, keys[0])];
  };
  const closeBtn = h('button', { type: 'button', class: 'btn btn--primary' }, 'Close');
  const dlg = h('dialog', { class: 'dlg', 'aria-labelledby': titleId },
    h('div', { class: 'dlg__head' }, h('h2', { class: 'dlg__title', id: titleId }, 'Keyboard shortcuts')),
    h('div', { class: 'dlg__body' },
      h('table', { class: 'tbl shortcuts' },
        h('thead', null, h('tr', null, h('th', { scope: 'col' }, 'Key'), h('th', { scope: 'col' }, 'What it does'))),
        h('tbody', null, SHORTCUTS.map(([keys, label]) => h('tr', null, h('td', null, joiner(keys, label)), h('td', null, label))))),
      h('p', { class: 'meta' }, 'Single-key shortcuts do nothing while you are typing in a field.')),
    h('div', { class: 'dlg__foot' }, closeBtn));
  document.body.append(dlg);
  closeBtn.addEventListener('click', () => dlg.close());
  dlg.addEventListener('close', () => { dlg.remove(); if (trigger && document.contains(trigger)) trigger.focus(); });
  dlg.showModal();
  closeBtn.focus();
}

export { kbd };
