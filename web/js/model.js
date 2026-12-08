// Normalizes API payloads into the shapes the UI is designed on (UX_SPEC section 14).
// Accepts both the spec field names and the earlier backend names, and tolerates
// missing optional fields.

const arr = (v) => (Array.isArray(v) ? v : []);

export function normalizeSummary(s) {
  const card = s.card || {};
  const issues = arr(s.completeness_issues);
  return {
    ...s,
    case_id: s.case_id,
    version: s.version,
    status: s.status || 'new',
    assignee: s.assignee || null,
    routing_target: s.routing_target || (s.score && typeof s.score === 'object' ? s.score.decision : null)
      || (s.model_decision && s.model_decision.decision) || null,
    reason: s.reason || card.reason || '',
    trigger_paths: arr(s.trigger_paths),
    alert_count: s.alert_count ?? arr(s.alert_ids).length ?? 1,
    created_at: s.created_at || s.first_event_time || null,
    missing_context: s.missing_context ?? (issues.length > 0),
    thread_restricted: s.thread_restricted ?? (s.thread_access === 'denied'),
    unread: s.unread ?? (s.status === 'new'),
  };
}

export function normalizeCase(d) {
  const base = normalizeSummary(d);
  const card = { ...(d.card || {}) };
  card.evidence = arr(card.evidence);
  card.counterevidence = arr(card.counterevidence);
  card.comm_acts = card.comm_acts && typeof card.comm_acts === 'object' ? card.comm_acts : {};
  card.unknowns = arr(card.unknowns);
  card.policy_refs = arr(card.policy_refs);
  if (!card.reason) card.reason = base.reason;
  if (card.target_speaker === undefined) card.target_speaker = d.target_speaker ?? null;
  if (!card.open_question) card.open_question = d.open_question || '';
  if (!card.llm_status) card.llm_status = d.llm_status || 'ok';
  if (!card.rule_status) card.rule_status = d.rule_status || null;
  if (!card.action_status) card.action_status = d.action_status || 'unknown';

  const overlay = d.overlay || {};
  const scoreObj = (d.score && typeof d.score === 'object') ? d.score : (d.model_decision || null);

  // Rejected readings: top-level list, overlay list, or per-span flags.
  const rejected = new Map();
  for (const r of [...arr(overlay.rejected_evidence), ...arr(d.rejected_evidence)]) {
    if (r && r.evidence_id) rejected.set(r.evidence_id, { by: r.by || r.actor, note: r.note, at: r.at });
  }
  for (const span of [...card.evidence, ...card.counterevidence]) {
    if (span.rejected && !rejected.has(span.evidence_id)) {
      rejected.set(span.evidence_id, { by: span.rejected_by || null, note: span.rejection_note || '', at: null });
    }
  }

  // Corrected speakers.
  const corrections = new Map();
  for (const c of [...arr(overlay.actor_corrections), ...arr(d.actor_corrections)]) {
    if (c && c.message_id) corrections.set(c.message_id, c);
  }

  const excerpt = arr(d.excerpt ?? d.exchange).map((m, i) => normalizeMessage(m, corrections, i + 1));

  const disposition = d.disposition ? {
    ...d.disposition,
    by: d.disposition.by || d.disposition.actor || null,
  } : null;

  const history = arr(d.history).map((h) => ({
    ...h,
    version: h.version ?? h.to_version ?? null,
    actor: h.actor || h.by || 'system',
    payload: h.payload || {},
  }));

  const memberAlerts = arr(d.member_alerts ?? d.alerts).map((a) => ({
    ...a,
    path: a.path || a.trigger_path,
  }));

  let keywordHits = arr(d.keyword_hits);
  if (!keywordHits.length) {
    keywordHits = memberAlerts
      .filter((a) => a.path === 'keyword' && a.message_id && a.data && a.data.keyword)
      .map((a) => ({ message_id: a.message_id, keyword: a.data.keyword, start: a.data.start, end: a.data.end }));
  }

  const window = d.window || { message_ids: excerpt.map((m) => m.message_id), missing_turns: 0, truncated: false };

  return {
    ...base,
    thread_id: d.thread_id || window.thread_id || null,
    access_scope: d.access_scope || null,
    card,
    score: scoreObj,
    keyword_hits: keywordHits,
    window,
    excerpt,
    member_alerts: memberAlerts,
    history,
    labels: arr(d.labels),
    rejected,
    corrections,
    disposition,
    pending: d.pending || null,
  };
}

export function normalizeMessage(m, corrections, fallbackTurn) {
  const c = corrections && corrections.get(m.message_id);
  const out = { ...m, flags: arr(m.flags), redactions: arr(m.redactions) };
  if (out.turn === undefined || out.turn === null) out.turn = fallbackTurn ?? null;
  if (c && !out.original_speaker) {
    out.original_speaker = c.original_speaker ?? m.speaker;
    out.speaker = c.corrected_speaker;
    out.corrected_by = c.actor || c.by || null;
  }
  return out;
}

/** Speakers in order of first appearance (for chip tints data-i 1..4). */
export function speakerOrder(detail, extraMessages = []) {
  const order = [];
  const add = (s) => { if (s && !order.includes(s)) order.push(s); };
  for (const m of detail.excerpt) { add(m.speaker); if (m.original_speaker) add(m.original_speaker); }
  for (const m of extraMessages) add(m.speaker);
  for (const s of Object.keys(detail.card.comm_acts)) add(s);
  add(detail.card.target_speaker);
  return order;
}

/** Latest open request for context / escalation note from history. */
export function lastHistory(detail, action) {
  for (let i = detail.history.length - 1; i >= 0; i -= 1) {
    if (detail.history[i].action === action) return detail.history[i];
  }
  return null;
}
