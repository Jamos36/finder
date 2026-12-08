"""Ingestion → threads → windows → candidate paths → alerts → cases → review cards.

Design notes
------------
* Teammate modules (`app.ingest`, `app.scoring`, `app.llm`, `app.policy`) are resolved lazily via
  `importlib` so the API can import even before they exist, and tests can substitute fakes in
  `sys.modules`.
* Messages are idempotent on `source_version`: a duplicate delivery inserts nothing, queues
  nothing and therefore reproduces exactly the same case (same deterministic ids).
* New messages put their thread on a durable `pending_threads` queue in the same transaction
  that stores them. Threads are then processed outside the write lock (the LLM may be slow) and
  dequeued only after their case is persisted, so a crash mid-run is replayed next time.
* Three candidate paths run independently on every window (keyword, model score) and on every
  action record. A failure in one path is recorded and never blocks the others.
* Case grouping: one case per incident; the MVP incident key is the thread. All alerts from the
  thread (duplicate keyword hits, overlapping model windows, action records) are linked to that
  case, each keeping its own stable alert id.
* Late evidence on an existing case bumps the case version and writes a history entry. A
  resolved case that receives new facts is reopened by `system` (prior disposition stays in
  history).
* Priority keeps three separate signals: `severity` (action records / severe predefined events),
  `score` (model probability of needs_review) and `completeness` (evidence gaps).
"""
from __future__ import annotations

import hashlib
import importlib
import json
import logging
import threading
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_serializer

from app import db, repository as repo
from app.config import get_settings
from app.repository import AlertRecord, CaseRecord, CoverageRecord, StoredCard, StoredSpan
from app.schemas import (ContextWindow, EvidenceSpan, IngestIssue, KeywordHit, Message,
                         PolicyLookup, ReviewCard, ScoreResult, Thread, TrainingExample,
                         TrainReport)

log = logging.getLogger(__name__)

_lock = threading.RLock()          # one pipeline run at a time
_scorer: Any = None
_scorer_error: Optional[str] = None     # set once when loading fails; not retried until reload
_policies: Optional[list] = None        # cached; refreshed by pipeline runs, /api/policies, reset

ALLOWED_UPLOAD_SUFFIXES = (".txt", ".jsonl")


_loading = threading.Event()   # set while background loading/replay is running


def is_loading() -> bool:
    return _loading.is_set()


def run_in_background(fn, name: str = "pipeline") -> threading.Thread:
    """Run `fn` in a daemon thread and expose progress via `is_loading()`."""
    _loading.set()

    def runner():
        try:
            fn()
        finally:
            _loading.clear()
    t = threading.Thread(target=runner, name=name, daemon=True)
    t.start()
    return t


def wait_until_idle(timeout: float = 60.0) -> bool:
    """For tests and scripts: wait for background loading to finish."""
    import time
    end = time.monotonic() + timeout
    while _loading.is_set() and time.monotonic() < end:
        time.sleep(0.02)
    return not _loading.is_set()


def _mod(name: str):
    return importlib.import_module(f"app.{name}")


def _hid(*parts: Any) -> str:
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode()).hexdigest()[:12]


def case_id_for(incident_key: str) -> str:
    return "C-" + _hid("case", incident_key)


def incident_key_for(thread_id: str) -> str:
    return f"thread:{thread_id}"


# --------------------------------------------------------------------------- summaries

class PathError(BaseModel):
    """A candidate path (or a whole thread) that failed; the other paths still ran."""
    thread_id: str
    error: str
    path: Optional[str] = None
    window_id: Optional[str] = None


class ProcessSummary(BaseModel):
    threads_processed: int = 0
    alerts_new: int = 0
    cases_created: int = 0
    cases_updated: int = 0
    case_ids: list[str] = Field(default_factory=list)
    path_errors: list[PathError] = Field(default_factory=list)

    @field_serializer("path_errors")
    def _compact(self, v: list[PathError]) -> list[dict]:
        return [e.model_dump(exclude_none=True) for e in v]   # only the keys that apply


class IngestSummary(ProcessSummary):
    """Result of POST /api/ingest (UX_SPEC §15.9 keys plus detailed counters)."""
    source_id: str
    files: int
    messages_parsed: int = 0
    messages_new: int = 0
    messages_new_version: int = 0
    messages_added: int = 0          # new + new versions
    threads: int = 0                 # threads (re)processed
    duplicates_skipped: int = 0
    issues: list[IngestIssue] = Field(default_factory=list)


class DemoLoadSummary(BaseModel):
    sources: list[IngestSummary]
    messages_parsed: int
    messages_new: int
    messages_added: int
    threads: int
    duplicates_skipped: int
    cases_created: int
    cases_updated: int
    alerts_new: int
    issues: list[IngestIssue]


class _ThreadOutcome(BaseModel):
    alerts_new: int = 0
    case: Optional[Literal["created", "updated"]] = None
    case_id: Optional[str] = None
    path_errors: list[PathError] = Field(default_factory=list)


# --------------------------------------------------------------------------- shared state

def init() -> None:
    db.init_db()


def reset_caches() -> None:
    """Forget the cached scorer (and its failure) and policies. Used by reset and tests."""
    global _scorer, _scorer_error, _policies
    _scorer, _scorer_error, _policies = None, None, None


def reset() -> None:
    with _lock:
        db.reset_db()
        init()
        reset_caches()


def get_scorer(reload: bool = False):
    """Load the model scorer once; None (with `_scorer_error`) if it cannot be loaded.
    A failure is logged once and not retried on every call (e.g. each /api/health poll);
    `reload=True` (training, reset) tries again."""
    global _scorer, _scorer_error
    if reload or (_scorer is None and _scorer_error is None):
        try:
            _scorer = _mod("scoring").ModelScorer.load(get_settings().models_dir)
            _scorer_error = None
        except Exception as e:  # model path unavailable: other paths still run
            log.exception("model scorer unavailable")
            _scorer, _scorer_error = None, type(e).__name__
    return _scorer


def scorer_error() -> Optional[str]:
    return _scorer_error


def load_policies(refresh: bool = False) -> list:
    """Policies from POLICY_DIR, cached. Re-read on every pipeline run (ingest, demo load)
    and on `refresh=True`; cheap cached reads otherwise (e.g. /api/health)."""
    global _policies
    if _policies is None or refresh:
        try:
            _policies = list(_mod("policy").load_policies(get_settings().policy_dir))
        except Exception:
            log.exception("policy load failed")
            _policies = []
    return _policies


# --------------------------------------------------------------------------- ingest

def run_ingest(files: list[tuple[str, bytes]], source_id: str) -> IngestSummary:
    """Parse and store uploaded files for one source, then process affected threads."""
    with _lock:
        ingest = _mod("ingest")
        parsed: list[Message] = []
        issues: list[IngestIssue] = []
        summary = IngestSummary(source_id=source_id, files=len(files))
        for name, data in files:
            try:
                res = ingest.parse_upload(name, data, source_id)
            except Exception as e:
                log.exception("parse failed for upload")
                issues.append(IngestIssue(line=None, severity="error",
                                          message=f"{Path(name).name}: could not be parsed ({type(e).__name__})"))
                continue
            parsed.extend(res.messages)
            issues.extend(res.issues)
            summary.duplicates_skipped += res.duplicates_skipped

        now = repo.utcnow()
        with db.transaction() as conn:
            repo.touch_source(conn, source_id, now)
            for m in parsed:
                status = repo.insert_message(conn, m)
                if status == "duplicate":
                    summary.duplicates_skipped += 1
                    continue
                if status == "new":
                    summary.messages_new += 1
                else:
                    summary.messages_new_version += 1
                conn.execute("INSERT OR IGNORE INTO pending_threads(thread_id, queued_at) VALUES(?,?)",
                             (m.thread_id, now))
            try:
                cov = ingest.coverage_for(source_id, parsed, issues, manifest=read_manifest())
                repo.insert_coverage(conn, cov, now)
            except Exception:
                log.exception("coverage computation failed")
                issues.append(IngestIssue(line=None, severity="warning",
                                          message="coverage register could not be updated"))
            has_error = any(i.severity == "error" for i in issues)
            repo.refresh_source_counts(conn, source_id, None if has_error else now)

        processed = process_pending()
        return summary.model_copy(update={
            **{k: getattr(processed, k) for k in ProcessSummary.model_fields},
            "messages_parsed": len(parsed), "issues": issues,
            "messages_added": summary.messages_new + summary.messages_new_version,
            "threads": processed.threads_processed,
        })


def _demo_groups(demo_dir: Path) -> list[tuple[str, list[tuple[str, bytes]]]]:
    """Fixture files grouped per source, in load order.

    If `sources.json` lists `demo_files` (path + source_id), that order is used (a re-delivery
    file comes after the original). Otherwise: files directly in DEMO_DIR belong to source
    `demo` and each sub-directory is a source named after the directory.
    """
    root = demo_dir.resolve()
    entries: list[tuple[str, Path]] = []
    for e in read_manifest().demo_files:
        p = (demo_dir / e.path).resolve()
        if root in p.parents and p.is_file() and p.suffix.lower() in ALLOWED_UPLOAD_SUFFIXES:
            entries.append((e.source_id or "demo", p))
    if not entries:
        for p in sorted(demo_dir.rglob("*")):
            if p.is_file() and p.suffix.lower() in ALLOWED_UPLOAD_SUFFIXES:
                rel = p.relative_to(demo_dir)
                entries.append((rel.parts[0] if len(rel.parts) > 1 else "demo", p))
    groups: dict[str, list[tuple[str, bytes]]] = {}
    for sid, p in entries:  # dict keeps first-appearance order of sources
        groups.setdefault(sid, []).append((p.name, p.read_bytes()))
    return list(groups.items())


def read_manifest():
    """Coverage register + demo load order (SOURCES_MANIFEST, else DEMO_DIR/sources.json),
    parsed by the ingest module's own model. Passed explicitly to coverage_for so the demo
    loader and coverage always use the same file. Missing/invalid file -> empty register."""
    return _mod("ingest").load_manifest(get_settings().manifest_path)


def load_demo() -> DemoLoadSummary:
    """Ingest the fictional fixtures in DEMO_DIR. Idempotent (duplicates are skipped)."""
    demo_dir = get_settings().demo_dir
    if not demo_dir.is_dir():
        raise repo.NotFound("No demo fixtures are installed.", code="demo_missing")
    results = [run_ingest(files, sid) for sid, files in _demo_groups(demo_dir)]
    # Copy register metadata (owner, cadence, purpose) onto the sources table.
    with db.transaction() as conn:
        for sid, entry in read_manifest().sources.items():
            cadence = entry.expected_cadence_hours
            conn.execute("UPDATE sources SET owner=?, allowed_purpose=?, expected_cadence=? "
                         "WHERE source_id=?",
                         (entry.owner, entry.description,
                          f"{cadence:g}h" if cadence else "event-driven", sid))
    totals = {k: sum(getattr(r, k) for r in results)
              for k in ("messages_parsed", "messages_new", "messages_added", "threads",
                        "duplicates_skipped", "cases_created", "cases_updated", "alerts_new")}
    return DemoLoadSummary(sources=results, issues=[i for r in results for i in r.issues], **totals)


# --------------------------------------------------------------------------- processing

def process_pending() -> ProcessSummary:
    """Process every queued thread. Safe to call repeatedly (e.g. at startup)."""
    out = ProcessSummary()
    with _lock:
        with db.connection() as conn:
            pending = [r[0] for r in conn.execute("SELECT thread_id FROM pending_threads ORDER BY thread_id")]
        if not pending:
            return out
        ctx = _RunContext()
        for tid in pending:
            try:
                res = _process_thread(tid, ctx)
            except Exception:
                # Leave the thread queued so it is replayed; never lose the evidence.
                log.exception("thread processing failed; left queued for replay")
                out.path_errors.append(PathError(thread_id=tid, error="processing_failed"))
                continue
            out.threads_processed += 1
            out.alerts_new += res.alerts_new
            out.path_errors.extend(res.path_errors)
            if res.case == "created":
                out.cases_created += 1
            elif res.case == "updated":
                out.cases_updated += 1
            if res.case_id:
                out.case_ids.append(res.case_id)
    return out


class _RunContext:
    """Dependencies resolved once per processing run."""

    def __init__(self):
        self.ingest = _mod("ingest")
        self.scorer = get_scorer()
        try:
            self.keywords = _mod("scoring").KeywordPath()
        except Exception:
            log.exception("keyword path unavailable")
            self.keywords = None
        self.policies = load_policies(refresh=True)
        try:
            self.policy_mod = _mod("policy")
        except Exception:
            self.policy_mod = None
        try:
            self.llm = _mod("llm")
        except Exception:
            log.exception("llm module unavailable; using backend fallback cards")
            self.llm = None
        self.severe_types = {t.lower() for t in get_settings().severe_action_types}


def _fingerprint(msgs: list[Message]) -> str:
    return _hid(*sorted(m.source_version for m in msgs))


def _process_thread(tid: str, ctx: _RunContext) -> _ThreadOutcome:
    res = _ThreadOutcome()
    with db.connection() as conn:
        msgs = repo.current_messages(conn, [tid])
        coverage = {sid: repo.latest_coverage(conn, sid) for sid in {m.source_id for m in msgs}}
    if not msgs:
        with db.transaction() as conn:
            conn.execute("DELETE FROM pending_threads WHERE thread_id=?", (tid,))
        return res
    by_id = {m.message_id: m for m in msgs}

    threads = ctx.ingest.assemble_threads(msgs)
    thread = next((t for t in threads if t.thread_id == tid), None) or Thread(
        thread_id=tid, source_id=msgs[0].source_id, message_ids=[m.message_id for m in msgs],
        access_scope=_combined_scope(msgs))
    try:  # the ingest module accepts messages= (extension of the contract signature)
        windows = list(ctx.ingest.build_windows(thread, messages=by_id))
    except TypeError:
        windows = list(ctx.ingest.build_windows(thread))

    # ---- candidate paths, each independent ------------------------------------------
    alerts: dict[str, AlertRecord] = {}
    hits_by_window: dict[str, list[KeywordHit]] = {}
    scores: dict[str, ScoreResult] = {}
    for w in windows:
        if ctx.keywords is not None:
            try:
                hits = list(ctx.keywords.match(w, by_id))
            except Exception as e:
                hits = []
                res.path_errors.append(PathError(thread_id=tid, path="keyword", error=type(e).__name__))
            hits_by_window[w.window_id] = hits
            for h in hits:
                aid = "A-" + _hid("keyword", tid, h.message_id, h.keyword.lower(), h.start)
                alerts.setdefault(aid, AlertRecord(
                    alert_id=aid, trigger_path="keyword", thread_id=tid,
                    window_id=w.window_id, message_id=h.message_id,
                    detail={"keyword": h.keyword, "start": h.start, "end": h.end}))
        score = _score(ctx, w, by_id)
        if ctx.scorer is not None and (score is None or score.status != "ok"):
            # Recorded once. Not persisted: decisions are immutable, and a transient failure
            # must stay replayable.
            res.path_errors.append(PathError(
                thread_id=tid, path="model", window_id=w.window_id,
                error="score_failed" if score is None else "score_status_error"))
            score = None
        if score is not None:
            scores[w.window_id] = score
            # needs_review opens a case; insufficient_context does too, because missing
            # context is itself a reason for an analyst to look (PRD §4.3, §6 thresholds).
            if score.status == "ok" and score.decision in ("needs_review", "insufficient_context"):
                aid = "A-" + _hid("model", w.window_id, score.model_version, score.rubric_version)
                alerts.setdefault(aid, AlertRecord(
                    alert_id=aid, trigger_path="model", thread_id=tid,
                    window_id=w.window_id, message_id=w.target_message_id,
                    detail={"model_version": score.model_version, "decision": score.decision,
                            "score": score.scores.get(score.decision), "reason": score.reason}))
            elif score.status == "ok" and w.missing_turns > 0:
                # A "routine" decision cannot be certified over a known gap: the decisive
                # turn may be the missing one (PRD §4.3). Route to review as insufficient
                # context; the stored model decision itself is left untouched.
                aid = "A-" + _hid("model-gap", w.window_id, score.model_version, score.rubric_version)
                alerts.setdefault(aid, AlertRecord(
                    alert_id=aid, trigger_path="model", thread_id=tid,
                    window_id=w.window_id, message_id=w.target_message_id,
                    detail={"model_version": score.model_version, "decision": "insufficient_context",
                            "model_decision": score.decision, "basis": "known_missing_turns",
                            "score": score.scores.get("insufficient_context"),
                            "reason": f"{w.missing_turns} known missing turn(s) before this turn; "
                                      f"model said {score.decision}, which cannot be confirmed."}))

    # Action records open a case on their own, even with zero text.
    action_windows: dict[str, ContextWindow] = {}
    for m in msgs:
        if m.kind != "action":
            continue
        w = next((w for w in windows if w.target_message_id == m.message_id), None) \
            or next((w for w in windows if m.message_id in w.message_ids), None) \
            or _single_message_window(m)
        action_windows[m.message_id] = w
        aid = "A-" + _hid("action_record", tid, m.message_id)
        alerts.setdefault(aid, AlertRecord(
            alert_id=aid, trigger_path="action_record", thread_id=tid,
            window_id=w.window_id, message_id=m.message_id,
            detail={"action": m.action or {}, "severity": _action_severity(m, ctx.severe_types)}))

    # ---- choose the window the card is built from ---------------------------------------
    primary = _choose_primary(windows, alerts, scores, action_windows)
    now = repo.utcnow()
    incident = incident_key_for(tid)
    fingerprint = _fingerprint(msgs)

    with db.connection() as conn:
        existing = repo.find_case_by_incident(conn, incident)

    card: Optional[StoredCard] = None
    severity = score_val = routing = review = None
    completeness, issues = 1.0, []
    if primary is not None and (alerts or existing):
        review = _review_window(primary, windows)
        p_score = scores.get(primary.window_id)
        p_hits = [h for hs in hits_by_window.values() for h in hs if h.message_id in review.message_ids]
        p_hits = list({(h.message_id, h.keyword, h.start): h for h in p_hits}.values())
        lookup = _policy_lookup(ctx, primary, by_id, thread)
        card = _build_card(ctx, review, by_id, p_score, p_hits, lookup)
        severity = _case_severity(msgs, ctx.severe_types)
        nr = [s.scores.get("needs_review") for s in scores.values()
              if s.status == "ok" and s.scores.get("needs_review") is not None]
        score_val = round(max(nr), 4) if nr else None
        routing = p_score.decision if p_score is not None and p_score.status == "ok" else None
        if routing == "routine" and primary.missing_turns > 0:
            routing = "insufficient_context"   # see the known-gap rule above
        completeness, issues = _completeness(primary, thread, by_id, msgs, coverage)

    # ---- persist (one write transaction) -------------------------------------------------
    with db.transaction() as conn:
        repo.upsert_thread(conn, thread, now)
        extra_windows = [w for w in action_windows.values() if w not in windows]
        if review is not None and review not in windows:
            extra_windows.append(review)
        for w in list(windows) + extra_windows:
            repo.insert_window(conn, w, now)
        for sc in scores.values():
            repo.insert_decision(conn, sc, now)
        for a in alerts.values():
            if repo.insert_alert(conn, a, now):
                res.alerts_new += 1

        case = repo.find_case_by_incident(conn, incident)
        fields = {
            "primary_window_id": primary.window_id if primary else None,
            "review_window_id": review.window_id if review else None,
            "severity": severity or "none", "score": score_val, "routing_target": routing,
            "completeness": completeness,
            "completeness_issues": issues, "card": card, "access_scope": thread.access_scope,
            "first_event_time": _first_event_time(msgs), "thread_fingerprint": fingerprint,
            "updated_at": now,
        }
        if card is None:  # nothing to rebuild from: keep the existing card/priority fields
            fields = {k: fields[k] for k in ("access_scope", "first_event_time",
                                             "thread_fingerprint", "updated_at")}
        if case is None and alerts:
            cid = case_id_for(incident)
            repo.insert_case(conn, CaseRecord(
                case_id=cid, version=1, status="new", assignee=None, thread_id=tid,
                incident_key=incident, created_at=now, **fields))
            for aid in alerts:
                repo.link_alert(conn, cid, aid, 1)
            repo.add_history(conn, cid, "system", "created", None, 1, None, "new",
                             {"alert_ids": sorted(alerts),
                              "trigger_paths": sorted({a.trigger_path for a in alerts.values()})}, now)
            res.case, res.case_id = "created", cid
        elif case is not None:
            cid = case.case_id
            new_alerts = sorted(set(alerts) - repo.case_alert_ids(conn, cid))
            if new_alerts or case.thread_fingerprint != fingerprint:
                reopen = case.status == "resolved"
                to_status = "reopened" if reopen else case.status
                if reopen:
                    # Same as a manual reopen; the old disposition stays in the history entry.
                    fields["resolved_at"] = None
                    fields["disposition"] = None
                v = repo.update_case(conn, cid, case.version, {**fields, "status": to_status})
                for aid in new_alerts:
                    repo.link_alert(conn, cid, aid, v)
                repo.add_history(conn, cid, "system", "late_evidence", case.version, v,
                                 case.status, to_status,
                                 {"new_alert_ids": new_alerts, "auto_reopened": reopen,
                                  "previous_card": case.card,
                                  "previous_disposition": case.disposition}, now)
                res.case, res.case_id = "updated", cid
            else:
                res.case_id = cid
        conn.execute("DELETE FROM pending_threads WHERE thread_id=?", (tid,))
    return res


def _score(ctx: _RunContext, w: ContextWindow, by_id: dict) -> Optional[ScoreResult]:
    if ctx.scorer is None:
        return None
    try:
        return ctx.scorer.score(w, by_id)
    except Exception:
        log.exception("model scoring failed for a window")
        return None


def _combined_scope(msgs: list[Message]) -> str:
    """Thread scope by the ingest module's rule (a mixed thread needs every restricted scope,
    '+'-joined). Only used if assemble_threads did not return the thread."""
    return _mod("ingest.threads")._thread_scope({m.access_scope for m in msgs})[0]


def _single_message_window(m: Message) -> ContextWindow:
    return ContextWindow(
        window_id="W-" + _hid("action-window", m.thread_id, m.message_id, m.source_version),
        thread_id=m.thread_id, target_message_id=m.message_id, message_ids=[m.message_id],
        cutoff_time=m.event_time, missing_turns=0, token_estimate=0, truncated=False)


def _choose_primary(windows, alerts, scores, action_windows) -> Optional[ContextWindow]:
    """The scored window the case is anchored on (route, score, target turn).

    Anchor = target of the strongest model alert (needs_review before insufficient_context,
    then by probability), else the earliest keyword-hit message, else an action record.
    The anchor's own window (target == anchor) is used, so the route and target speaker
    shown are exactly what the model scored for that turn.
    """
    model_alerts = [a for a in alerts.values() if a.trigger_path == "model"]
    order = {w.target_message_id: i for i, w in enumerate(windows)}
    anchor = None
    if model_alerts:
        best = max(model_alerts, key=lambda a: (a.detail.get("decision") == "needs_review",
                                                a.detail.get("score") or 0.0,
                                                -order.get(a.message_id, 0)))
        anchor = best.message_id
    else:
        kw = [a for a in alerts.values() if a.trigger_path == "keyword"]
        if kw:
            anchor = min(kw, key=lambda a: order.get(a.message_id, 1 << 30)).message_id
    if anchor is None:
        if action_windows:
            return next(iter(action_windows.values()))
        return windows[-1] if windows else None
    own = next((w for w in windows if w.target_message_id == anchor), None)
    return own or next((w for w in windows if anchor in w.message_ids), None) \
        or action_windows.get(anchor) or (windows[-1] if windows else None)


def _review_window(primary: ContextWindow, windows: list[ContextWindow]) -> ContextWindow:
    """Review context for the card and excerpt: the scored window plus the turns that
    followed the target, as far as the latest window that still contains the target.

    Scoring windows never include later turns (replay correctness). Review preparation is
    different: a refusal by the second speaker *after* the request is counterevidence the
    analyst must see (PRD §8), so the card is built over this wider, still bounded, window.
    """
    anchor = primary.target_message_id
    containing = [w for w in windows if anchor in w.message_ids]
    if not containing:
        return primary
    latest = containing[-1]
    extra = [m for m in latest.message_ids[latest.message_ids.index(anchor) + 1:]
             if m not in primary.message_ids]
    if not extra:
        return primary
    return ContextWindow(
        window_id="R-" + _hid("review", primary.window_id, latest.window_id),
        thread_id=primary.thread_id, target_message_id=anchor,
        message_ids=list(primary.message_ids) + extra, cutoff_time=latest.cutoff_time,
        missing_turns=max(primary.missing_turns, latest.missing_turns),
        token_estimate=primary.token_estimate + latest.token_estimate,
        truncated=primary.truncated, redaction_version=primary.redaction_version)


def _action_severity(m: Message, severe_types: set[str]) -> str:
    """severe: a predefined severe event (configured type, public/anonymous link, or the
    source marks it severe); elevated: data leaving to an external destination; none: other
    documented actions (they still open a case through the action-record path)."""
    a = m.action or {}
    dest = str(a.get("destination") or "").lower()
    if (str(a.get("type", "")).lower() in severe_types
            or str(a.get("severity", "")).lower() in ("severe", "high")
            or any(k in dest for k in ("anyone", "anonymous", "public"))):
        return "severe"
    if dest.startswith("external") or "external" in str(a.get("type", "")).lower():
        return "elevated"
    return "none"


def _case_severity(msgs: list[Message], severe_types: set[str]) -> str:
    levels = {_action_severity(m, severe_types) for m in msgs if m.kind == "action"}
    return next((lv for lv in ("severe", "elevated") if lv in levels), "none")


def _first_event_time(msgs: list[Message]) -> Optional[str]:
    times = [m.event_time for m in msgs if m.event_time]
    return min(times) if times else None


def _completeness(w: ContextWindow, thread: Thread, by_id: dict, msgs: list[Message],
                  coverage: dict) -> tuple[float, list[str]]:
    """Evidence completeness in [0, 1] plus the explicit reasons it is not 1."""
    issues: list[str] = []
    win_msgs = [by_id[i] for i in w.message_ids if i in by_id]
    if w.missing_turns or thread.missing_turns:
        issues.append("missing_turns")
    if w.truncated:
        issues.append("context_truncated")
    if any(m.speaker is None for m in win_msgs):
        issues.append("unknown_speaker")
    if any(m.event_time is None for m in win_msgs):
        issues.append("unknown_timestamp")
    target = by_id.get(w.target_message_id)
    if target is not None and target.kind == "message" and target.send_status != "sent":
        issues.append("draft_not_sent" if target.send_status == "draft" else "send_status_unknown")
    if target is not None and target.kind == "action" and not any(
            m.kind == "message" and m.text.strip() for m in win_msgs):
        issues.append("no_text_captured")
    start, end = _first_event_time(msgs), max((m.event_time for m in msgs if m.event_time), default=None)
    for cov in coverage.values():
        if cov and cov.status != "ok" and _gap_overlaps(cov, start, end):
            issues.append("source_coverage_gap")
            break
    return round(max(0.0, 1.0 - 0.2 * len(issues)), 2), issues


def _gap_overlaps(cov: CoverageRecord, start: Optional[str], end: Optional[str]) -> bool:
    """Does any coverage gap fall strictly inside/over the thread's event-time span?
    A gap that merely starts or ends at one of the thread's own records does not hide
    evidence of this thread. Unknown thread times cannot rule a gap out."""
    gaps = cov.gaps
    if not gaps:
        return True  # degraded without a located gap: cannot rule it out
    if not start or not end:
        return True
    for g in gaps:
        gs, ge = g.get("start") or "", g.get("end") or "\uffff"   # open-ended = ongoing
        if gs < end and ge > start:
            return True
    return False


def _policy_lookup(ctx: _RunContext, w: ContextWindow, by_id: dict, thread: Thread) -> PolicyLookup:
    if ctx.policy_mod is None:
        return PolicyLookup(status="unresolved", note="Policy module unavailable; no rule applied.")
    target = by_id.get(w.target_message_id)
    text = "\n".join(by_id[i].text for i in w.message_ids if i in by_id)
    try:
        # Business scope is unknown in the MVP. The *access* scope must never be compared
        # against a policy's business scope, so pass None.
        return ctx.policy_mod.applicable_clauses(ctx.policies, target.event_time if target else None,
                                                 None, text)
    except Exception:
        log.exception("policy lookup failed")
        # A failed lookup must never silently substitute the current policy (PRD §7).
        return PolicyLookup(status="unresolved", note="Policy lookup failed; applicability unresolved.")


def _build_card(ctx, w, by_id, score, hits, lookup) -> StoredCard:
    """Prepare the review card; never drop the case if the LLM layer fails."""
    card: Optional[ReviewCard] = None
    if ctx.llm is not None:
        try:
            card = ctx.llm.prepare_card(w, by_id, score, hits, lookup)
        except Exception:
            log.exception("prepare_card failed; using backend fallback")
    if card is None:
        card = _fallback_card(w, by_id, hits, lookup)

    def verify(span: EvidenceSpan) -> StoredSpan:
        # Verbatim evidence must resolve to the stored source version (PRD §6).
        m = by_id.get(span.message_id)
        return StoredSpan.model_validate({
            **span.model_dump(), "source_version": m.source_version if m else None,
            "verified": bool(m and m.text[span.start:span.end] == span.text)})
    return StoredCard.model_validate({**card.model_dump(),
                                      "evidence": [verify(s) for s in card.evidence],
                                      "counterevidence": [verify(s) for s in card.counterevidence]})


def _fallback_card(w: ContextWindow, by_id: dict, hits: list[KeywordHit], lookup: PolicyLookup) -> ReviewCard:
    target = by_id.get(w.target_message_id)
    evidence = []
    for i, h in enumerate(hits[:3]):
        m = by_id.get(h.message_id)
        if m:
            evidence.append(EvidenceSpan(
                evidence_id=f"E{i + 1}", message_id=m.message_id, start=h.start, end=h.end,
                text=m.text[h.start:h.end], role="supporting", speaker=m.speaker,
                note=f"keyword: {h.keyword}"))
    reason = "Documented action record" if target and target.kind == "action" else "Exchange surfaced for review"
    return ReviewCard(
        reason=reason, target_speaker=target.speaker if target else None, comm_acts={},
        referenced_action=(target.action if target and target.kind == "action" else None),
        action_status="independently_observed" if target and target.kind == "action" else "unknown",
        evidence=evidence, counterevidence=[], open_question="What happened in this exchange, and who requested it?",
        unknowns=["communicative_act", "referenced_action"], rule_status=lookup.status,
        policy_refs=list(lookup.clauses), llm_status="unavailable", generator="backend-fallback-v1")


# --------------------------------------------------------------------------- training

def window_text(w: ContextWindow, by_id: dict) -> str:
    lines = []
    for mid in w.message_ids:
        m = by_id.get(mid)
        if m is None:
            continue
        who = m.speaker or "[unknown]"
        lines.append(f"{who}: [action] {m.action}" if m.kind == "action" else f"{who}: {m.text}")
    return "\n".join(lines)


def build_training_examples() -> list[TrainingExample]:
    """Latest analyst label per (case, analyst), rendered with its labeled window."""
    fmt = getattr(_mod("scoring"), "format_window", None) or window_text
    with db.connection() as conn:
        latest: dict[tuple, repo.LabelRecord] = {}
        for lab in repo.all_labels(conn):
            latest[(lab.case_id, lab.actor)] = lab
        examples = []
        for lab in latest.values():
            w = repo.get_window(conn, lab.window_id)
            if w is None:
                continue
            if lab.source_versions:
                msgs = repo.messages_by_versions(conn, lab.source_versions.values())
            else:  # labels written before versions were pinned
                msgs = repo.current_messages(conn, [w.thread_id])
            by_id = {m.message_id: m for m in msgs}
            if any(mid not in by_id for mid in w.message_ids):
                continue  # labelled text no longer resolvable; never train on substitutes
            text = fmt(w, by_id)
            if text.strip():
                examples.append(TrainingExample(text=text, label=lab.routing_target, source="analyst"))
    return examples


def train_model() -> TrainReport:
    with _lock:
        examples = build_training_examples()
        scoring = _mod("scoring")
        scorer = get_scorer() or scoring.ModelScorer
        # `train` may be a classmethod, staticmethod or instance method; all work via instance.
        raw = scorer.train(examples, get_settings().models_dir)
        report = TrainReport.model_validate(raw.model_dump() if isinstance(raw, BaseModel) else raw)
        with db.transaction() as conn:
            repo.set_meta(conn, "last_train_report", report)
        get_scorer(reload=True)
        return report
