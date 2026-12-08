"""SQLite storage (WAL, foreign keys). Schema follows PRD §9.

Connections are short-lived (one per unit of work) which is the simplest safe pattern with
FastAPI's threadpool. Writes go through `transaction()` which takes an IMMEDIATE lock so
read-modify-write sequences (optimistic concurrency, case grouping) are serialized.

Immutable tables (model_decisions, case_history, access_audit) are protected with triggers:
rows can be inserted but never updated or deleted. `reset_db()` drops and recreates.
"""
from __future__ import annotations

import logging
import shutil
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from app.config import get_settings

log = logging.getLogger(__name__)

# Bump whenever SCHEMA changes. Stored in meta('schema_version'); see init_db().
SCHEMA_VERSION = 4

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sources (
    source_id       TEXT PRIMARY KEY,
    owner           TEXT,
    allowed_purpose TEXT,
    expected_cadence TEXT,
    created_at      TEXT NOT NULL,
    last_ingest_at  TEXT,
    last_success    TEXT,
    message_count   INTEGER NOT NULL DEFAULT 0
);

-- One row per source version. An edited message keeps its message_id and gets a new
-- source_version; the older row is marked superseded (never deleted).
CREATE TABLE IF NOT EXISTS messages (
    source_version TEXT PRIMARY KEY,
    message_id     TEXT NOT NULL,
    thread_id      TEXT NOT NULL,
    source_id      TEXT NOT NULL REFERENCES sources(source_id),
    seq            INTEGER,
    event_time     TEXT,
    ingested_at    TEXT NOT NULL,
    speaker        TEXT,
    text           TEXT NOT NULL,
    kind           TEXT NOT NULL,
    send_status    TEXT NOT NULL,
    parent_id      TEXT,
    quoted_from    TEXT,
    access_scope   TEXT NOT NULL,
    redactions     TEXT NOT NULL DEFAULT '[]',
    action         TEXT,
    flags          TEXT NOT NULL DEFAULT '[]',
    superseded_by  TEXT
);
CREATE INDEX IF NOT EXISTS ix_messages_thread ON messages(thread_id);
CREATE INDEX IF NOT EXISTS ix_messages_identity ON messages(source_id, thread_id, message_id);

CREATE TABLE IF NOT EXISTS threads (
    thread_id     TEXT PRIMARY KEY,
    source_id     TEXT NOT NULL,
    message_ids   TEXT NOT NULL,
    access_scope  TEXT NOT NULL,
    missing_turns INTEGER NOT NULL DEFAULT 0,
    flags         TEXT NOT NULL DEFAULT '[]',
    updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS windows (
    window_id         TEXT PRIMARY KEY,
    thread_id         TEXT NOT NULL,
    target_message_id TEXT NOT NULL,
    message_ids       TEXT NOT NULL,
    cutoff_time       TEXT,
    missing_turns     INTEGER NOT NULL,
    token_estimate    INTEGER NOT NULL,
    truncated         INTEGER NOT NULL,
    redaction_version TEXT NOT NULL,
    created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_windows_thread ON windows(thread_id);

-- Immutable, idempotent on (window, model, rubric).
CREATE TABLE IF NOT EXISTS model_decisions (
    window_id         TEXT NOT NULL,
    model_version     TEXT NOT NULL,
    rubric_version    TEXT NOT NULL,
    threshold_version TEXT NOT NULL,
    scores            TEXT NOT NULL,
    decision          TEXT NOT NULL,
    reason            TEXT NOT NULL,
    status            TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    PRIMARY KEY (window_id, model_version, rubric_version)
);

-- Stable alert ids: hash of trigger path + the identifiers that caused it.
CREATE TABLE IF NOT EXISTS alerts (
    alert_id     TEXT PRIMARY KEY,
    trigger_path TEXT NOT NULL,
    thread_id    TEXT NOT NULL,
    window_id    TEXT,
    message_id   TEXT,
    detail       TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_alerts_thread ON alerts(thread_id);

CREATE TABLE IF NOT EXISTS cases (
    case_id           TEXT PRIMARY KEY,
    version           INTEGER NOT NULL,
    status            TEXT NOT NULL,
    assignee          TEXT,
    thread_id         TEXT NOT NULL,
    incident_key      TEXT NOT NULL UNIQUE,
    access_scope      TEXT NOT NULL,
    primary_window_id TEXT,                 -- scored window of the anchor alert (route/score)
    review_window_id  TEXT,                 -- anchor window + following replies (card/excerpt)
    severity          TEXT NOT NULL,          -- none | elevated | severe (action records)
    score             REAL,                   -- max model P(needs_review) over case windows
    routing_target    TEXT,                   -- model decision for the reviewed window
    completeness      REAL NOT NULL,
    completeness_issues TEXT NOT NULL DEFAULT '[]',
    card              TEXT NOT NULL,
    overlay           TEXT NOT NULL DEFAULT '{}',
    disposition       TEXT,
    first_event_time  TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    resolved_at       TEXT,
    thread_fingerprint TEXT                   -- source versions the card was built from
);
CREATE INDEX IF NOT EXISTS ix_cases_status ON cases(status);

CREATE TABLE IF NOT EXISTS case_alerts (
    case_id          TEXT NOT NULL REFERENCES cases(case_id),
    alert_id         TEXT NOT NULL REFERENCES alerts(alert_id),
    added_in_version INTEGER NOT NULL,
    PRIMARY KEY (case_id, alert_id)
);

CREATE TABLE IF NOT EXISTS case_history (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id      TEXT NOT NULL REFERENCES cases(case_id),
    actor        TEXT NOT NULL,
    action       TEXT NOT NULL,
    from_version INTEGER,
    to_version   INTEGER NOT NULL,
    from_status  TEXT,
    to_status    TEXT NOT NULL,
    payload      TEXT NOT NULL DEFAULT '{}',
    at           TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_history_case ON case_history(case_id);

-- Analyst labels are stored separately from dispositions (PRD §3/§5).
CREATE TABLE IF NOT EXISTS labels (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id             TEXT NOT NULL REFERENCES cases(case_id),
    case_version        INTEGER NOT NULL,
    window_id           TEXT,
    rubric_version      TEXT NOT NULL,
    routing_target      TEXT NOT NULL,
    target_speaker      TEXT,
    supporting_ids      TEXT NOT NULL DEFAULT '[]',
    contrary_ids        TEXT NOT NULL DEFAULT '[]',
    missing_fact        TEXT,
    rubric_defect       TEXT,
    source_versions     TEXT,                  -- {message_id: source_version} the analyst labelled
    actor               TEXT NOT NULL,
    reviewer            TEXT,
    adjudication_status TEXT NOT NULL DEFAULT 'unadjudicated',
    created_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS coverage_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id       TEXT NOT NULL,
    interval_start  TEXT,
    interval_end    TEXT,
    expected_count  INTEGER,
    observed_count  INTEGER NOT NULL,
    gaps            TEXT NOT NULL DEFAULT '[]',
    known_omissions TEXT NOT NULL DEFAULT '[]',
    last_success    TEXT,
    status          TEXT NOT NULL,
    recorded_at     TEXT NOT NULL
);

-- Durable work queue: threads with new evidence not yet turned into cases.
CREATE TABLE IF NOT EXISTS pending_threads (
    thread_id TEXT PRIMARY KEY,
    queued_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS access_audit (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    analyst    TEXT NOT NULL,
    case_id    TEXT,
    thread_id  TEXT,
    scope      TEXT,
    allowed    INTEGER NOT NULL,
    reason     TEXT NOT NULL,
    at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_audit_case ON access_audit(case_id, reason);
"""

IMMUTABLE_TABLES = ("model_decisions", "case_history", "access_audit")


def _immutability_triggers() -> str:
    out = []
    for t in IMMUTABLE_TABLES:
        for op in ("UPDATE", "DELETE"):
            out.append(
                f"CREATE TRIGGER IF NOT EXISTS trg_{t}_no_{op.lower()} BEFORE {op} ON {t} "
                f"BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END;"
            )
    return "\n".join(out)


def db_path() -> Path:
    return get_settings().db_path


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # isolation_level=None: we manage transactions explicitly.
    conn = sqlite3.connect(str(path), timeout=15, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


@contextmanager
def connection() -> Iterator[sqlite3.Connection]:
    """Read-only-ish unit of work (autocommit)."""
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    """Write unit of work: BEGIN IMMEDIATE ... COMMIT, rollback on any exception."""
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")
    finally:
        conn.close()


def _create(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA + _immutability_triggers())
    conn.execute("INSERT INTO meta(key, value) VALUES('schema_version', ?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(SCHEMA_VERSION),))


def _stored_version(conn: sqlite3.Connection) -> int | None:
    """None = empty database; 0 = tables exist but predate schema versioning."""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not tables - {"sqlite_sequence"}:
        return None
    if "meta" not in tables:
        return 0
    row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    try:
        return int(row[0]) if row else 0
    except ValueError:
        return 0


def _migrate_additively(conn: sqlite3.Connection) -> list[str]:
    """Bring an older database up to SCHEMA without losing data: create missing tables and
    indexes, and ADD COLUMN for columns that are missing. Raises if a column cannot be added
    (e.g. NOT NULL without default) so the caller can rebuild instead."""
    ref = sqlite3.connect(":memory:")
    try:
        ref.executescript(SCHEMA)
        changes = []
        for (table,) in ref.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                    "AND name NOT LIKE 'sqlite_%'"):
            have = {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
            if not have:
                continue  # whole table missing: created by executescript below
            for cid, name, ctype, notnull, default, pk in ref.execute(f'PRAGMA table_info("{table}")'):
                if name in have:
                    continue
                if pk or (notnull and default is None):
                    raise RuntimeError(f"cannot add required column {table}.{name}")
                ddl = f'ALTER TABLE "{table}" ADD COLUMN "{name}" {ctype}'
                if notnull:
                    ddl += f" NOT NULL DEFAULT {default}"
                elif default is not None:
                    ddl += f" DEFAULT {default}"
                conn.execute(ddl)
                changes.append(f"{table}.{name}")
        return changes
    finally:
        ref.close()


def init_db() -> None:
    """Create the schema, or upgrade an older one.

    Older databases are migrated in place (additive changes only, data kept). If that is not
    possible, the old file is moved aside to `triage.db.bak-<timestamp>` and a fresh database
    is created; startup then reloads the demo if AUTO_LOAD_DEMO is on.
    """
    conn = connect()
    try:
        version = _stored_version(conn)
        if version is None or version == SCHEMA_VERSION:
            _create(conn)  # idempotent (IF NOT EXISTS)
            return
        if version > SCHEMA_VERSION:
            log.warning("database schema v%s is newer than this app (v%s); using it as-is",
                        version, SCHEMA_VERSION)
            return
        try:
            conn.execute("BEGIN IMMEDIATE")
            changes = _migrate_additively(conn)
            conn.execute("COMMIT")
            _create(conn)
            log.warning("database schema upgraded v%s -> v%s in place (added: %s); existing data kept",
                        version, SCHEMA_VERSION, ", ".join(changes) or "nothing")
            return
        except Exception as e:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            reason = str(e)
    finally:
        conn.close()
    # Migration impossible: keep the old file for inspection, start fresh.
    path = db_path()
    backup = path.with_name(f"{path.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
    for suffix in ("", "-wal", "-shm"):
        src = Path(str(path) + suffix)
        if src.exists():
            shutil.move(str(src), str(backup) + suffix)
    log.warning("database schema v%s could not be migrated (%s); old database moved to %s and "
                "a new one created (demo reloads at startup if AUTO_LOAD_DEMO is on)",
                version, reason, backup.name)
    conn = connect()
    try:
        _create(conn)
    finally:
        conn.close()


def reset_db() -> None:
    """Drop everything and recreate (demo convenience). Triggers go with their tables."""
    conn = connect()
    try:
        tables = [r["name"] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        conn.execute("PRAGMA foreign_keys=OFF")
        for t in tables:
            conn.execute(f'DROP TABLE IF EXISTS "{t}"')
        conn.execute("PRAGMA foreign_keys=ON")
        _create(conn)
    finally:
        conn.close()
