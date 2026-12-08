"""Data access. Every function takes an open sqlite3 connection so callers control the
transaction boundary (see `app.db.transaction`). No business rules live here except the
optimistic-concurrency check in `update_case`.

Rows are returned as typed records (Pydantic models). JSON columns are decoded by the
`FromJson` validator, so the same models validate both DB rows and in-memory construction,
and are re-encoded by `_encode` on write.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timezone
from typing import Annotated, Any, Iterable, Optional

from pydantic import (BaseModel, BeforeValidator, ConfigDict, Field, ValidationError,
                      ValidatorFunctionWrapHandler, field_validator)
from pydantic_core import to_jsonable_python

from app.schemas import (ContextWindow, CoverageEvent, EvidenceSpan, Message, ReviewCard,
                         ScoreResult, Thread, TriggerPath)

log = logging.getLogger(__name__)


# --------------------------------------------------------------------------- errors

class DomainError(Exception):
    """Error that maps to an HTTP status + stable error code."""
    status = 400
    code = "bad_request"

    def __init__(self, message: str, *, code: str | None = None, status: int | None = None,
                 extra: dict | None = None):
        super().__init__(message)
        self.message = message
        self.extra = extra or {}  # additional fields merged into the error body
        if code:
            self.code = code
        if status:
            self.status = status


class NotFound(DomainError):
    status = 404
    code = "not_found"


class VersionConflict(DomainError):
    status = 409
    code = "version_conflict"


class Forbidden(DomainError):
    status = 403
    code = "forbidden"


# --------------------------------------------------------------------------- JSON columns

def _maybe_json(v: Any) -> Any:
    return json.loads(v) if isinstance(v, (str, bytes)) else v


FromJson = BeforeValidator(_maybe_json)


def _encode(v: Any) -> Any:
    """Python value -> column value (JSON text for containers/models, scalars as-is)."""
    if isinstance(v, BaseModel):
        return v.model_dump_json()
    if isinstance(v, (dict, list, tuple)):
        return json.dumps(to_jsonable_python(v), sort_keys=True)
    return v


class Record(BaseModel):
    """DB row model. Unknown columns are ignored (rows may carry internal columns)."""
    model_config = ConfigDict(extra="ignore")

    @classmethod
    def from_row(cls, r: sqlite3.Row | dict):
        return cls.model_validate(dict(r))


# --------------------------------------------------------------------------- record models

class CoverageRecord(Record):
    source_id: str
    interval_start: Optional[str]
    interval_end: Optional[str]
    expected_count: Optional[int]
    observed_count: int
    gaps: Annotated[list[dict[str, Any]], FromJson] = Field(default_factory=list)
    known_omissions: Annotated[list[str], FromJson] = Field(default_factory=list)
    last_success: Optional[str]
    status: str
    recorded_at: str


class SourceRecord(Record):
    source_id: str
    owner: Optional[str]
    allowed_purpose: Optional[str]
    expected_cadence: Optional[str]
    created_at: str
    last_ingest_at: Optional[str]
    last_success: Optional[str]
    message_count: int
    status: str = "unknown"           # latest coverage status
    coverage: list[CoverageRecord] = Field(default_factory=list)


class DecisionRecord(Record):
    window_id: str
    model_version: str
    rubric_version: str
    threshold_version: str
    scores: Annotated[dict[str, float], FromJson]
    decision: str
    reason: str
    status: str
    created_at: str


class AlertRecord(Record):
    """A candidate-path hit. Stable id = hash of trigger path + causing identifiers."""
    alert_id: str
    trigger_path: TriggerPath
    thread_id: str
    window_id: Optional[str] = None
    message_id: Optional[str] = None
    # Open-ended per path: keyword/start/end, model_version/decision/score/reason/basis,
    # action/severity. Kept as a dict so the stored detail round-trips unchanged.
    detail: Annotated[dict[str, Any], FromJson] = Field(default_factory=dict)
    created_at: Optional[str] = None
    added_in_version: Optional[int] = None


class StoredSpan(EvidenceSpan):
    """Evidence span as persisted on a case: plus the storage verification result."""
    model_config = ConfigDict(extra="allow")
    verified: Optional[bool] = None
    source_version: Optional[str] = None


class StoredCard(ReviewCard):
    """Review card as persisted on a case (spans carry verification fields)."""
    model_config = ConfigDict(extra="allow")
    evidence: list[StoredSpan]
    counterevidence: list[StoredSpan]


class ActorCorrection(BaseModel):
    message_id: str
    original_speaker: Optional[str]
    corrected_speaker: str
    note: str = ""
    actor: str
    at: str


class Rejection(BaseModel):
    evidence_id: str
    note: str = ""
    actor: str
    at: str


class CaseOverlay(BaseModel):
    """Analyst corrections layered over the (immutable) model card and source records."""
    actor_corrections: list[ActorCorrection] = Field(default_factory=list)
    rejected_evidence: list[Rejection] = Field(default_factory=list)


class Disposition(BaseModel):
    decision: str
    rationale: str
    actor: str
    at: str
    case_version: Optional[int] = None


# Safe values for every card field, used only when a stored card cannot be read as-is.
_CARD_DEFAULTS: dict[str, Any] = {
    "reason": "", "target_speaker": None, "comm_acts": {}, "referenced_action": None,
    "action_status": "unknown", "evidence": [], "counterevidence": [], "open_question": "",
    "unknowns": [], "rule_status": "unresolved", "policy_refs": [], "llm_status": "malformed",
    "generator": "unknown",
}
CARD_UNREADABLE = "stored review card was partly unreadable; showing what could be recovered"


def recover_card(raw: Any) -> StoredCard:
    """Best-effort card from damaged/older stored data, never raising.

    Non-JSON or non-object text gives an empty card. Each span is validated on its own and
    bad ones are dropped (logged); every other field keeps its stored value if that value is
    valid for the field, else falls back to a safe default. The card says it was degraded."""
    try:
        data = _maybe_json(raw)
    except (ValueError, TypeError):
        data = None
    if not isinstance(data, dict):
        log.warning("stored review card is not a JSON object; showing an empty card")
        data = {}
    clean = dict(_CARD_DEFAULTS)
    for key in ("evidence", "counterevidence"):
        spans = []
        for i, sp in enumerate(data.get(key) or [] if isinstance(data.get(key), list) else []):
            try:
                spans.append(StoredSpan.model_validate(sp))
            except ValidationError:
                log.warning("dropped unreadable %s span #%d from a stored card", key, i)
        clean[key] = spans
    for key, value in data.items():
        if key in ("evidence", "counterevidence"):
            continue
        try:  # keep the stored value only if it is valid for this field
            StoredCard.model_validate({**clean, key: value})
            clean[key] = value
        except ValidationError:
            log.warning("ignored unreadable card field %r", key)
    clean["unknowns"] = [*clean["unknowns"], CARD_UNREADABLE]
    return StoredCard.model_validate(clean)


class CardSummary(BaseModel):
    """The few card fields the queue shows (read without parsing the whole card)."""
    reason: Optional[str] = None
    target_speaker: Optional[str] = None
    action_status: Optional[str] = None
    open_question: Optional[str] = None
    llm_status: Optional[str] = None
    rule_status: Optional[str] = None


class CaseCore(Record):
    """Case columns shared by the full record and the light queue row."""
    case_id: str
    version: int
    status: str
    assignee: Optional[str]
    thread_id: str
    incident_key: str
    access_scope: str
    primary_window_id: Optional[str]          # scored window of the anchor alert
    review_window_id: Optional[str] = None    # anchor window + following replies
    severity: str                             # none | elevated | severe
    score: Optional[float]                    # max P(needs_review) over case windows
    routing_target: Optional[str] = None
    completeness: float
    completeness_issues: Annotated[list[str], FromJson] = Field(default_factory=list)
    first_event_time: Optional[str]
    created_at: str
    updated_at: str
    resolved_at: Optional[str] = None
    thread_fingerprint: Optional[str] = None


class CaseRecord(CaseCore):
    card: StoredCard
    overlay: Annotated[CaseOverlay, FromJson] = Field(default_factory=CaseOverlay)
    disposition: Annotated[Optional[Disposition], FromJson] = None

    @field_validator("card", mode="wrap")
    @classmethod
    def _card(cls, v: Any, handler: ValidatorFunctionWrapHandler) -> Any:
        # A card written by an older build (or damaged) must never make the case unreadable.
        try:
            return handler(_maybe_json(v))
        except (ValidationError, ValueError, TypeError):
            log.warning("stored review card does not match the current schema; recovering")
            return recover_card(v)

    @property
    def card_summary(self) -> CardSummary:
        return CardSummary(**{k: getattr(self.card, k, None) for k in CardSummary.model_fields})

    @property
    def decision(self) -> Optional[str]:
        return self.disposition.decision if self.disposition else None


class CaseQueueRow(CaseCore):
    """Light row for the queue: summary card fields via json_extract, no full card."""
    card_summary: CardSummary
    decision: Optional[str] = None


class HistoryRecord(Record):
    id: int
    case_id: str
    actor: str
    action: str
    from_version: Optional[int]
    to_version: int
    from_status: Optional[str]
    to_status: str
    # Per-action payload (note / reason / question / decision / alert ids / previous card …).
    payload: Annotated[dict[str, Any], FromJson] = Field(default_factory=dict)
    at: str


class LabelRecord(Record):
    """Analyst label (training signal), stored separately from the disposition."""
    id: Optional[int] = None
    case_id: str
    case_version: int
    window_id: Optional[str]
    rubric_version: str
    routing_target: str
    target_speaker: Optional[str] = None
    supporting_ids: Annotated[list[str], FromJson] = Field(default_factory=list)
    contrary_ids: Annotated[list[str], FromJson] = Field(default_factory=list)
    missing_fact: Optional[str] = None
    rubric_defect: Optional[str] = None
    source_versions: Annotated[Optional[dict[str, str]], FromJson] = None  # what was labelled
    actor: str
    reviewer: Optional[str] = None
    adjudication_status: str = "unadjudicated"
    created_at: str


# --------------------------------------------------------------------------- helpers

def utcnow() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# --------------------------------------------------------------------------- meta

def get_meta(conn: sqlite3.Connection, key: str) -> Any:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(row["value"]) if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, json.dumps(to_jsonable_python(value), sort_keys=True)))


# --------------------------------------------------------------------------- sources & coverage

def touch_source(conn: sqlite3.Connection, source_id: str, now: str) -> None:
    conn.execute(
        "INSERT INTO sources(source_id, created_at, last_ingest_at) VALUES(?, ?, ?) "
        "ON CONFLICT(source_id) DO UPDATE SET last_ingest_at=excluded.last_ingest_at",
        (source_id, now, now))


def refresh_source_counts(conn: sqlite3.Connection, source_id: str, last_success: Optional[str]) -> None:
    conn.execute(
        "UPDATE sources SET message_count=(SELECT COUNT(*) FROM messages WHERE source_id=? "
        "AND superseded_by IS NULL), last_success=COALESCE(?, last_success) WHERE source_id=?",
        (source_id, last_success, source_id))


def insert_coverage(conn: sqlite3.Connection, ev: CoverageEvent, now: str) -> None:
    conn.execute(
        "INSERT INTO coverage_events(source_id, interval_start, interval_end, expected_count, "
        "observed_count, gaps, known_omissions, last_success, status, recorded_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (ev.source_id, ev.interval_start, ev.interval_end, ev.expected_count, ev.observed_count,
         _encode(ev.gaps), _encode(ev.known_omissions), ev.last_success, ev.status, now))


def latest_coverage(conn: sqlite3.Connection, source_id: str) -> Optional[CoverageRecord]:
    r = conn.execute("SELECT * FROM coverage_events WHERE source_id=? ORDER BY id DESC LIMIT 1",
                     (source_id,)).fetchone()
    return CoverageRecord.from_row(r) if r else None


def list_sources(conn: sqlite3.Connection) -> list[SourceRecord]:
    out = []
    for s in conn.execute("SELECT * FROM sources ORDER BY source_id").fetchall():
        events = [CoverageRecord.from_row(r) for r in conn.execute(
            "SELECT * FROM coverage_events WHERE source_id=? ORDER BY id DESC LIMIT 20",
            (s["source_id"],))]
        out.append(SourceRecord.model_validate(
            {**dict(s), "status": events[0].status if events else "unknown", "coverage": events}))
    return out


# --------------------------------------------------------------------------- messages

# Contract models forbid unknown fields, so rows are read with explicit column lists (an
# added column can never break a read).
_MESSAGE_COLS = ",".join(Message.model_fields)
_THREAD_COLS = ",".join(Thread.model_fields)
_WINDOW_COLS = ",".join(ContextWindow.model_fields)


def _msg_from_row(r: sqlite3.Row) -> Message:
    d = dict(r)
    for k in ("redactions", "action", "flags"):
        d[k] = _maybe_json(d[k])
    d["redactions"] = d["redactions"] or []
    d["flags"] = d["flags"] or []
    return Message.model_validate(d)


def insert_message(conn: sqlite3.Connection, m: Message) -> str:
    """Idempotent on source_version. Returns 'duplicate', 'new' or 'new_version'.

    A record only supersedes an earlier version of the *same* message: identity is
    (source_id, thread_id, message_id), so an unrelated record that reuses a message id in
    another source or thread can never hide another thread's evidence."""
    if conn.execute("SELECT 1 FROM messages WHERE source_version=?", (m.source_version,)).fetchone():
        return "duplicate"
    prev = conn.execute("SELECT source_version FROM messages WHERE source_id=? AND thread_id=? "
                        "AND message_id=? AND superseded_by IS NULL",
                        (m.source_id, m.thread_id, m.message_id)).fetchone()
    conn.execute(
        "INSERT INTO messages(source_version, message_id, thread_id, source_id, seq, event_time, "
        "ingested_at, speaker, text, kind, send_status, parent_id, quoted_from, access_scope, "
        "redactions, action, flags) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (m.source_version, m.message_id, m.thread_id, m.source_id, m.seq, m.event_time,
         m.ingested_at, m.speaker, m.text, m.kind, m.send_status, m.parent_id, m.quoted_from,
         m.access_scope, _encode(m.redactions), _encode(m.action) if m.action is not None else None,
         _encode(m.flags)))
    if prev:
        conn.execute("UPDATE messages SET superseded_by=? WHERE source_version=?",
                     (m.source_version, prev["source_version"]))
        return "new_version"
    return "new"


def current_messages(conn: sqlite3.Connection, thread_ids: Iterable[str]) -> list[Message]:
    ids = list(thread_ids)
    if not ids:
        return []
    q = ",".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT {_MESSAGE_COLS} FROM messages WHERE thread_id IN ({q}) AND superseded_by IS NULL "
        f"ORDER BY thread_id, COALESCE(seq, 1e18), event_time, rowid", ids).fetchall()
    return [_msg_from_row(r) for r in rows]


def messages_by_versions(conn: sqlite3.Connection, versions: Iterable[str]) -> list[Message]:
    """Exact stored versions (superseded or not), e.g. what an analyst labelled."""
    vs = list(versions)
    if not vs:
        return []
    q = ",".join("?" * len(vs))
    return [_msg_from_row(r) for r in conn.execute(
        f"SELECT {_MESSAGE_COLS} FROM messages WHERE source_version IN ({q})", vs)]


def count_messages(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]


# --------------------------------------------------------------------------- threads & windows

def upsert_thread(conn: sqlite3.Connection, t: Thread, now: str) -> None:
    conn.execute(
        "INSERT INTO threads(thread_id, source_id, message_ids, access_scope, missing_turns, flags, "
        "updated_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(thread_id) DO UPDATE SET "
        "message_ids=excluded.message_ids, access_scope=excluded.access_scope, "
        "missing_turns=excluded.missing_turns, flags=excluded.flags, updated_at=excluded.updated_at",
        (t.thread_id, t.source_id, _encode(t.message_ids), t.access_scope, t.missing_turns,
         _encode(t.flags), now))


def get_thread(conn: sqlite3.Connection, thread_id: str) -> Optional[Thread]:
    r = conn.execute(f"SELECT {_THREAD_COLS} FROM threads WHERE thread_id=?", (thread_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["message_ids"], d["flags"] = _maybe_json(d["message_ids"]), _maybe_json(d["flags"])
    return Thread.model_validate(d)


def insert_window(conn: sqlite3.Connection, w: ContextWindow, now: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO windows(window_id, thread_id, target_message_id, message_ids, "
        "cutoff_time, missing_turns, token_estimate, truncated, redaction_version, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (w.window_id, w.thread_id, w.target_message_id, _encode(w.message_ids), w.cutoff_time,
         w.missing_turns, w.token_estimate, int(bool(w.truncated)), w.redaction_version, now))


def get_window(conn: sqlite3.Connection, window_id: Optional[str]) -> Optional[ContextWindow]:
    if not window_id:
        return None
    r = conn.execute(f"SELECT {_WINDOW_COLS} FROM windows WHERE window_id=?", (window_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["message_ids"] = _maybe_json(d["message_ids"])
    d["truncated"] = bool(d["truncated"])
    return ContextWindow.model_validate(d)


# --------------------------------------------------------------------------- model decisions

def insert_decision(conn: sqlite3.Connection, s: ScoreResult, now: str) -> None:
    """Immutable + idempotent: a second write for the same key is ignored."""
    conn.execute(
        "INSERT OR IGNORE INTO model_decisions(window_id, model_version, rubric_version, "
        "threshold_version, scores, decision, reason, status, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (s.window_id, s.model_version, s.rubric_version, s.threshold_version, _encode(s.scores),
         s.decision, s.reason, s.status, now))


def get_decision(conn: sqlite3.Connection, window_id: Optional[str]) -> Optional[DecisionRecord]:
    if not window_id:
        return None
    r = conn.execute("SELECT * FROM model_decisions WHERE window_id=? ORDER BY created_at DESC LIMIT 1",
                     (window_id,)).fetchone()
    return DecisionRecord.from_row(r) if r else None


def decision_counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {r[0]: r[1] for r in conn.execute(
        "SELECT decision, COUNT(*) FROM model_decisions GROUP BY decision")}


# --------------------------------------------------------------------------- alerts

def insert_alert(conn: sqlite3.Connection, alert: AlertRecord, now: str) -> bool:
    cur = conn.execute(
        "INSERT OR IGNORE INTO alerts(alert_id, trigger_path, thread_id, window_id, message_id, "
        "detail, created_at) VALUES(?,?,?,?,?,?,?)",
        (alert.alert_id, alert.trigger_path, alert.thread_id, alert.window_id, alert.message_id,
         _encode(alert.detail), now))
    return cur.rowcount == 1


def case_alerts(conn: sqlite3.Connection, case_id: str) -> list[AlertRecord]:
    rows = conn.execute(
        "SELECT a.*, ca.added_in_version FROM case_alerts ca JOIN alerts a ON a.alert_id=ca.alert_id "
        "WHERE ca.case_id=? ORDER BY a.created_at, a.alert_id", (case_id,)).fetchall()
    return [AlertRecord.from_row(r) for r in rows]


def alerts_for_cases(conn: sqlite3.Connection, case_ids: list[str]) -> dict[str, list[AlertRecord]]:
    """Member alerts of the given cases only (queue)."""
    out: dict[str, list[AlertRecord]] = {}
    if not case_ids:
        return out
    q = ",".join("?" * len(case_ids))
    for r in conn.execute(
            "SELECT ca.case_id, a.*, ca.added_in_version FROM case_alerts ca "
            f"JOIN alerts a ON a.alert_id = ca.alert_id WHERE ca.case_id IN ({q}) ORDER BY a.alert_id",
            case_ids):
        out.setdefault(r["case_id"], []).append(AlertRecord.from_row(r))
    return out


def case_alert_ids(conn: sqlite3.Connection, case_id: str) -> set[str]:
    return {r[0] for r in conn.execute("SELECT alert_id FROM case_alerts WHERE case_id=?", (case_id,))}


def link_alert(conn: sqlite3.Connection, case_id: str, alert_id: str, version: int) -> None:
    conn.execute("INSERT OR IGNORE INTO case_alerts(case_id, alert_id, added_in_version) VALUES(?,?,?)",
                 (case_id, alert_id, version))


# --------------------------------------------------------------------------- cases

def get_case(conn: sqlite3.Connection, case_id: str) -> CaseRecord:
    r = conn.execute("SELECT * FROM cases WHERE case_id=?", (case_id,)).fetchone()
    if not r:
        raise NotFound(f"Case {case_id} was not found.")
    return CaseRecord.from_row(r)


def find_case_by_incident(conn: sqlite3.Connection, incident_key: str) -> Optional[CaseRecord]:
    r = conn.execute("SELECT * FROM cases WHERE incident_key=?", (incident_key,)).fetchone()
    return CaseRecord.from_row(r) if r else None


def insert_case(conn: sqlite3.Connection, case: CaseRecord) -> None:
    data = {k: getattr(case, k) for k in CaseRecord.model_fields}
    cols = list(data)
    conn.execute(f"INSERT INTO cases({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                 [_encode(data[c]) for c in cols])


def update_case(conn: sqlite3.Connection, case_id: str, expected_version: int, fields: dict) -> int:
    """Compare-and-swap update. Bumps version; raises VersionConflict on mismatch.
    `fields` maps column -> value (models/containers are stored as JSON)."""
    unknown = set(fields) - set(CaseRecord.model_fields)
    if unknown:
        raise ValueError(f"unknown case columns: {sorted(unknown)}")
    new_version = expected_version + 1
    fields = dict(fields, version=new_version)
    sets = ", ".join(f"{k}=?" for k in fields)
    cur = conn.execute(f"UPDATE cases SET {sets} WHERE case_id=? AND version=?",
                       (*[_encode(v) for v in fields.values()], case_id, expected_version))
    if cur.rowcount != 1:
        current = conn.execute("SELECT version FROM cases WHERE case_id=?", (case_id,)).fetchone()
        if not current:
            raise NotFound(f"Case {case_id} was not found.")
        raise version_conflict(conn, case_id, expected_version, current["version"])
    return new_version


def version_conflict(conn: sqlite3.Connection, case_id: str, sent: int, current: int) -> VersionConflict:
    last = conn.execute("SELECT actor FROM case_history WHERE case_id=? ORDER BY id DESC LIMIT 1",
                        (case_id,)).fetchone()
    by = last["actor"] if last else None
    return VersionConflict(
        f"Case {case_id} changed since you loaded it"
        + (f" ({by} updated it)" if by else "")
        + f". You sent version {sent}, current is {current}. Reload and try again.",
        extra={"current_version": current, "updated_by": by})


def _card_field(name: str) -> str:
    # json_valid guard: a damaged card must not make the whole queue query fail.
    return f"CASE WHEN json_valid(card) THEN json_extract(card, '$.{name}') END AS card_{name}"


_QUEUE_COLS = ", ".join([*CaseCore.model_fields,
                         *(_card_field(f) for f in CardSummary.model_fields),
                         "CASE WHEN json_valid(disposition) THEN json_extract(disposition, '$.decision') "
                         "END AS decision"])


def list_cases(conn: sqlite3.Connection, statuses: Optional[list[str]],
               q: Optional[str]) -> list[CaseQueueRow]:
    """Queue rows: core columns + the card's summary fields (the full card is not parsed)."""
    sql = f"SELECT {_QUEUE_COLS} FROM cases"
    where, args = [], []
    if statuses:
        where.append(f"status IN ({','.join('?' * len(statuses))})")
        args.extend(statuses)
    if q:
        # Search card text, thread id, case id. LIKE wildcards in user input are escaped.
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("(case_id LIKE ? ESCAPE '\\' OR thread_id LIKE ? ESCAPE '\\' "
                     "OR card LIKE ? ESCAPE '\\')")
        args.extend([like, like, like])
    if where:
        sql += " WHERE " + " AND ".join(where)
    rows = []
    for r in conn.execute(sql, args):
        d = dict(r)
        d["card_summary"] = {f: d.pop(f"card_{f}") for f in CardSummary.model_fields}
        rows.append(CaseQueueRow.model_validate(d))
    return rows


def status_counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {r[0]: r[1] for r in conn.execute("SELECT status, COUNT(*) FROM cases GROUP BY status")}


def viewed_case_ids(conn: sqlite3.Connection, case_ids: list[str]) -> set[str]:
    """Which of `case_ids` someone has opened or acted on (drives `unread`)."""
    if not case_ids:
        return set()
    q = ",".join("?" * len(case_ids))
    return {r[0] for r in conn.execute(
        f"SELECT case_id FROM access_audit WHERE reason='case_view' AND case_id IN ({q}) "
        f"UNION SELECT case_id FROM case_history WHERE actor != 'system' AND case_id IN ({q})",
        [*case_ids, *case_ids])}


# --------------------------------------------------------------------------- history

def add_history(conn: sqlite3.Connection, case_id: str, actor: str, action: str,
                from_version: Optional[int], to_version: int, from_status: Optional[str],
                to_status: str, payload: dict, now: str) -> None:
    conn.execute(
        "INSERT INTO case_history(case_id, actor, action, from_version, to_version, from_status, "
        "to_status, payload, at) VALUES(?,?,?,?,?,?,?,?,?)",
        (case_id, actor, action, from_version, to_version, from_status, to_status,
         _encode(payload), now))


def case_history(conn: sqlite3.Connection, case_id: str) -> list[HistoryRecord]:
    return [HistoryRecord.from_row(r) for r in
            conn.execute("SELECT * FROM case_history WHERE case_id=? ORDER BY id", (case_id,))]


def all_resolution_times(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """(created_at, first resolved at) per resolved case, for median time-to-disposition."""
    return [(r[0], r[1]) for r in conn.execute(
        "SELECT c.created_at, MIN(h.at) FROM cases c JOIN case_history h ON h.case_id=c.case_id "
        "WHERE h.to_status='resolved' GROUP BY c.case_id")]


# --------------------------------------------------------------------------- labels

_LABEL_COLS = ("case_id", "case_version", "window_id", "rubric_version", "routing_target",
               "target_speaker", "supporting_ids", "contrary_ids", "missing_fact", "rubric_defect",
               "source_versions", "actor", "reviewer", "adjudication_status", "created_at")


def insert_label(conn: sqlite3.Connection, label: LabelRecord) -> int:
    vals = [_encode(getattr(label, c)) for c in _LABEL_COLS]
    cur = conn.execute(f"INSERT INTO labels({','.join(_LABEL_COLS)}) "
                       f"VALUES({','.join('?' * len(_LABEL_COLS))})", vals)
    return cur.lastrowid


def case_labels(conn: sqlite3.Connection, case_id: str) -> list[LabelRecord]:
    return [LabelRecord.from_row(r) for r in
            conn.execute("SELECT * FROM labels WHERE case_id=? ORDER BY id", (case_id,))]


def all_labels(conn: sqlite3.Connection) -> list[LabelRecord]:
    return [LabelRecord.from_row(r) for r in conn.execute("SELECT * FROM labels ORDER BY id")]


def label_counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {r[0]: r[1] for r in conn.execute(
        "SELECT routing_target, COUNT(*) FROM labels GROUP BY routing_target")}


# --------------------------------------------------------------------------- access audit

def audit_access(conn: sqlite3.Connection, analyst: str, case_id: Optional[str],
                 thread_id: Optional[str], scope: Optional[str], allowed: bool, reason: str,
                 now: str) -> None:
    conn.execute(
        "INSERT INTO access_audit(analyst, case_id, thread_id, scope, allowed, reason, at) "
        "VALUES(?,?,?,?,?,?,?)", (analyst, case_id, thread_id, scope, int(allowed), reason, now))


def card_llm_status_counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {r[0] or "unknown": r[1] for r in conn.execute(
        "SELECT CASE WHEN json_valid(card) THEN json_extract(card, '$.llm_status') END, COUNT(*) "
        "FROM cases GROUP BY 1")}
