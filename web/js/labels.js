// Copy tables (UX_SPEC section 10). Never render a raw enum value.

export function humanize(value) {
  if (value === null || value === undefined || value === '') return '';
  const s = String(value).replace(/[_-]+/g, ' ').trim();
  return s.charAt(0).toUpperCase() + s.slice(1);
}

function lookup(table, value) {
  return Object.prototype.hasOwnProperty.call(table, value) ? table[value] : humanize(value);
}

// 10.1 Routing target
export const ROUTING = {
  needs_review: { label: 'Needs a look', cls: 'chip--needs-look', glyph: 'full' },
  routine: { label: 'Looks routine', cls: 'chip--routine', glyph: 'hollow' },
  insufficient_context: { label: 'Needs more context', cls: 'chip--needs-context', glyph: 'half' },
};
export const ROUTING_ORDER = ['needs_review', 'routine', 'insufficient_context'];
export function routingLabel(v) {
  return ROUTING[v] ? ROUTING[v].label : humanize(v);
}

// 10.2 Workflow status
export const STATUS = {
  new: { label: 'New', cls: 'status--new' },
  assigned: { label: 'In review', cls: 'status--in-review' },
  pending_context: { label: 'Waiting for context', cls: 'status--waiting' },
  pending_adjudication: { label: 'With senior reviewer', cls: 'status--senior' },
  resolved: { label: 'Closed', cls: 'status--closed' },
  reopened: { label: 'Reopened', cls: 'status--reopened' },
};

// 10.3 Trigger path
export const TRIGGER = {
  keyword: { short: 'Keyword', long: 'Keyword match', glyph: 'search' },
  model: { short: 'Model', long: 'Flagged by model', glyph: 'model' },
  action_record: { short: 'Activity', long: 'Activity record', glyph: 'activity' },
};
export const TRIGGER_ORDER = ['action_record', 'keyword', 'model'];

// 10.4 Communicative act
export const ACT = {
  request: 'Request',
  instruction: 'Instruction',
  approval: 'Approval',
  refusal: 'Refusal',
  quotation: 'Quoting someone else',
  report: 'Reporting something',
  warning: 'Warning',
  hypothetical: 'Hypothetical',
  unclear: 'Unclear',
};
export const actLabel = (v) => lookup(ACT, v);

// 10.5 Action status
export const ACTION_STATUS = {
  discussed: 'Only talked about',
  proposed: 'Suggested, not done',
  claimed_completed: 'Someone says it was done. Not confirmed',
  independently_observed: 'Confirmed by an activity record',
  unknown: 'Not known',
};
export const actionStatusLabel = (v) => lookup(ACTION_STATUS, v || 'unknown');

// 10.6 Rule status
export const RULE_STATUS = {
  no_policy_supplied: 'No written rule loaded. Judge this on the facts.',
  out_of_scope: 'The loaded rules do not cover this.',
  potentially_applicable: 'A written rule may apply. See below.',
  documented_exception: 'A documented exception may cover this.',
  unresolved: 'Not clear which rule applies. Check the open question.',
};
export const ruleStatusLabel = (v) => lookup(RULE_STATUS, v);

// 10.7 Disposition decision (section 5.1)
export const DECISIONS = [
  { value: 'escalate', title: 'Refer for follow-up', desc: 'There is enough here for someone to act on.' },
  { value: 'no_issue', title: 'No issue', desc: 'In context, nothing here needs action.' },
  { value: 'exception_documented', title: 'Allowed by an exception', desc: 'A documented exception covers what happened.' },
  { value: 'insufficient_evidence', title: 'Not enough evidence', desc: 'You cannot decide either way from what is available.' },
];
export function decisionLabel(v) {
  const d = DECISIONS.find((x) => x.value === v);
  return d ? d.title : humanize(v);
}

// 10.8 Coverage status
export const COVERAGE = {
  ok: { glyph: '✓', label: 'Working' },
  degraded: { glyph: '!', label: 'Partly working' },
  outage: { glyph: '×', label: 'Not receiving data' },
};
export function coverageLabel(v) {
  return COVERAGE[v] || { glyph: '?', label: v === 'unknown' || !v ? 'No report yet' : humanize(v) };
}

// 7.6 Rules-based summary banners
export const LLM_BANNER = {
  disabled: 'Passages were picked by simple rules, so check the readings yourself.',
  unavailable: 'The AI service was not responding when this case was prepared.',
  refused: 'The AI declined to summarise this conversation. That says nothing about the case itself.',
  malformed: "The AI's reply could not be read.",
  timeout: 'The AI took too long to reply.',
  unsupported_language: 'The AI does not support the language of this conversation.',
};
export const LLM_FALLBACK_WORDS = {
  disabled: 'AI off',
  unavailable: 'AI not responding',
  refused: 'AI declined',
  timeout: 'AI timed out',
  malformed: 'Unreadable AI reply',
  unsupported_language: 'Unsupported language',
};

// Action record types (activity rows)
const ACTION_TYPES = {
  external_share: 'File shared',
  share_external: 'File shared',
  sharing_permission_external: 'Sharing opened to outside',
  anonymous_link: 'Anyone-with-the-link share created',
  anyone_link: 'Anyone-with-the-link share created',
  external_forward: 'Message forwarded outside',
  bulk_download: 'Bulk download',
  mass_download: 'Bulk download',
  external_upload: 'Uploaded to an outside site',
  file_share: 'File shared',
  share: 'File shared',
  download: 'File downloaded',
  forward: 'Forwarded',
};
export const actionTypeLabel = (v) => lookup(ACTION_TYPES, v || 'activity');

// History actions (section 3.2.10)
export function historyText(entry, who, decisionOf) {
  const p = entry.payload || {};
  const q = (s) => (s ? `: “${s}”` : '');
  switch (entry.action) {
    case 'create':
    case 'created':
    case 'open':
    case 'opened':
      return `${who} opened this case${p.alert_count > 1 ? ` from ${p.alert_count} alerts` : ''}`;
    case 'alert_added':
    case 'add_alert':
    case 'merge':
      return `${who} grouped another alert into this case`;
    case 'card_updated':
    case 'refresh':
    case 'rescored':
      return `${who} updated the summary`;
    case 'assign':
      return entry.from_status === 'assigned' || entry.from_status?.startsWith?.('pending')
        ? `${who} took over the review`
        : `${who} started reviewing`;
    case 'request_context':
      return `${who} asked for context${q(p.question)}`;
    case 'escalate':
      return `${who} sent this to a senior reviewer${q(p.note)}`;
    case 'disposition':
      return `${who} closed this case as ${decisionOf(p.decision)}`;
    case 'reopen':
      return `${who} reopened this case${q(p.reason)}`;
    case 'reject_interpretation':
      return `${who} disagreed with a reading${p.turn ? ` of message ${p.turn}` : ''}`;
    case 'correct_actor':
      return `${who} corrected a speaker${p.corrected_speaker ? ` to ${p.corrected_speaker}` : ''}`;
    case 'label':
      return `${who} added a training label (${routingLabel(p.routing_target)})`;
    default:
      return `${who}: ${humanize(entry.action)}`;
  }
}

// ---------------------------------------------------------------- dates and numbers

const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August',
  'September', 'October', 'November', 'December'];

export function parseDate(v) {
  if (!v) return null;
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function fmtTime(v) {
  const d = v instanceof Date ? v : parseDate(v);
  if (!d) return 'Time not known';
  const hh = d.getHours();
  const mm = d.getMinutes();
  if (mm === 0 && hh === 12) return 'midday';
  if (mm === 0 && hh === 0) return 'midnight';
  const h12 = hh % 12 === 0 ? 12 : hh % 12;
  const suffix = hh < 12 ? 'am' : 'pm';
  return mm === 0 ? `${h12}${suffix}` : `${h12}.${String(mm).padStart(2, '0')}${suffix}`;
}

export function fmtDay(v) {
  const d = v instanceof Date ? v : parseDate(v);
  if (!d) return 'Date not known';
  return `${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}`;
}

export function fmtDateTime(v) {
  const d = parseDate(v);
  if (!d) return 'Time not known';
  return `${fmtDay(d)}, ${fmtTime(d)}`;
}

export function fmtRelative(v) {
  const d = parseDate(v);
  if (!d) return 'Time not known';
  const secs = (Date.now() - d.getTime()) / 1000;
  if (secs < 60) return 'just now';
  const mins = Math.floor(secs / 60);
  if (mins < 60) return mins === 1 ? '1 minute ago' : `${mins} minutes ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return hrs === 1 ? '1 hour ago' : `${hrs} hours ago`;
  const days = Math.floor(hrs / 24);
  if (days < 60) return days === 1 ? '1 day ago' : `${days} days ago`;
  return fmtDay(d);
}

export function fmtNum(n) {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return '0';
  return Number(n).toLocaleString('en-GB');
}

export function fmtPct(x) {
  if (x === null || x === undefined || Number.isNaN(Number(x))) return 'Not known';
  const v = Number(x);
  return `${Math.round(v <= 1 ? v * 100 : v)}%`;
}

export function plural(n, one, many) {
  return `${fmtNum(n)} ${n === 1 ? one : many}`;
}

export function fmtBytes(b) {
  if (b < 1024) return `${b} bytes`;
  if (b < 1024 * 1024) return `${Math.round(b / 1024)} KB`;
  return `${(b / (1024 * 1024)).toFixed(1)} MB`;
}
