"""Queue, case detail, full-thread view and analyst workflow actions."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable, Optional

from fastapi import APIRouter, Depends

from app import db, repository as repo
from app.api.deps import current_analyst
from app.api.models import (CaseDetail, CaseSummary, CorrectActorBody, DispositionBody,
                            EscalateBody, LabelBody, MessageView, RejectBody, ReopenBody,
                            RequestContextBody, ThreadView, VersionBody)
from app.config import can_access, get_settings
from app.repository import (ActorCorrection, AlertRecord, CaseCore, CaseQueueRow, CaseRecord,
                            Disposition, DomainError, Forbidden, LabelRecord, Rejection)
from app.schemas import Message, Thread

router = APIRouter()

# --------------------------------------------------------------------------- workflow

STATUSES = ("new", "assigned", "pending_context", "pending_adjudication", "resolved", "reopened")
OPEN = frozenset({"new", "assigned", "reopened", "pending_context", "pending_adjudication"})

# action -> (statuses it is allowed from, target status or None = unchanged)
TRANSITIONS: dict[str, tuple[frozenset, Optional[str]]] = {
    "assign": (OPEN, None),                     # new/reopened -> assigned; otherwise status kept
    "request_context": (OPEN, "pending_context"),
    "escalate": (OPEN, "pending_adjudication"),
    "disposition": (OPEN, "resolved"),
    "reopen": (frozenset({"resolved"}), "reopened"),
    "correct_actor": (OPEN, None),
    "reject_interpretation": (OPEN, None),
    "label": (frozenset(STATUSES), None),       # labels are separate from dispositions
}
# Actions that record a judgement about the evidence require access to that evidence.
NEEDS_SCOPE = {"disposition", "correct_actor", "reject_interpretation", "label"}
# Actions that imply ownership: an unassigned case is assigned to the actor.
IMPLIES_OWNER = {"request_context", "escalate", "disposition"}


# --------------------------------------------------------------------------- serialization

def _priority(case: CaseCore, trigger_paths: set[str]) -> tuple[int, str]:
    """Priority tier. Severity (action records / severe events) dominates; a model alert
    (the scorer's own calibrated threshold) is next; keyword-only and routine action
    records follow. Score, completeness and age order cases within a tier (`_sort_key`)."""
    if case.severity == "severe":
        return 1, "P1"
    if case.severity == "elevated" or "model" in trigger_paths:
        return 2, "P2"
    return 3, "P3"


def _sort_key(s: CaseSummary):
    return (s.priority_rank, -(s.score_value or 0.0), -s.completeness, s.created_at)


def _age_minutes(created_at: str) -> Optional[int]:
    try:
        dt = datetime.fromisoformat(created_at)
    except (TypeError, ValueError):
        return None
    return int((datetime.now(timezone.utc) - dt).total_seconds() // 60)


def _summary_fields(case: CaseRecord | CaseQueueRow, alerts: list[AlertRecord], scopes: list[str],
                    viewed: bool = True) -> dict:
    card = case.card_summary
    paths = {a.trigger_path for a in alerts}
    rank, label = _priority(case, paths)
    issues = case.completeness_issues
    return dict(
        case_id=case.case_id, version=case.version, status=case.status,
        assignee=case.assignee, thread_id=case.thread_id, access_scope=case.access_scope,
        # True when the caller cannot open the full thread (UI shows a lock up front).
        thread_restricted=not can_access(case.access_scope, scopes),
        routing_target=case.routing_target,
        # Headline says what happened (card.reason, built from validated card fields);
        # `surfaced_because` says why it surfaced, composed from structured alert data.
        # Raw details live in trigger_paths, score_value and member_alerts.
        reason=card.reason or headline(alerts),
        surfaced_because=headline(alerts), target_speaker=card.target_speaker,
        action_status=card.action_status, open_question=card.open_question,
        trigger_paths=sorted(paths),
        alert_ids=[a.alert_id for a in alerts], alert_count=len(alerts),
        # Three separate priority signals (PRD §6/§8), plus the derived tier.
        # `score` is the numeric max P(needs_review) in the queue; in CaseDetail `score` is the
        # model decision object (UX_SPEC §14), so the number is also always in `score_value`.
        severity=case.severity, score=case.score, score_value=case.score,
        completeness=case.completeness, completeness_issues=issues,
        missing_context=bool(issues) or case.routing_target == "insufficient_context",
        priority=label, priority_rank=rank,
        llm_status=card.llm_status, rule_status=card.rule_status,
        decision=case.decision,
        unread=not viewed,
        first_event_time=case.first_event_time, created_at=case.created_at,
        updated_at=case.updated_at, age_minutes=_age_minutes(case.created_at),
    )


def _action_phrase(action: dict) -> str:
    """One plain-English clause for a documented action record."""
    typ = str(action.get("type") or "").lower()
    dest = str(action.get("destination") or "").lower()
    if any(k in dest for k in ("anyone", "anonymous", "public")):
        where = "with anyone who has the link"
    elif dest.startswith("external"):
        where = "with an external address"
    elif dest.startswith("internal"):
        where = "with a colleague"
    else:
        where = ""
    if "shar" in typ or "permission" in typ:
        what = "a file was shared"
    elif "mail" in typ or "send" in typ or "forward" in typ:
        what = "a message was sent"
        where = where.replace("with ", "to ")
    elif "download" in typ:
        what = "files were downloaded"
        where = ""
    elif "upload" in typ:
        what = "a file was uploaded"
        where = where.replace("with ", "to ")
    else:
        what = "an action was recorded"
    return f"{what} {where}".strip()


def headline(alerts: list[AlertRecord]) -> str:
    """Short, plain-English case headline, e.g. "Mentions 'private inbox', and the model
    flagged it for review" or "A file was shared with anyone who has the link"."""
    parts: list[str] = []
    actions = [a.detail.get("action") or {} for a in alerts if a.trigger_path == "action_record"]
    if actions:
        phrase = _action_phrase(actions[0])
        parts.append(phrase + (f" (and {len(actions) - 1} more action(s))" if len(actions) > 1 else ""))
    words = []
    for a in alerts:
        k = a.detail.get("keyword") if a.trigger_path == "keyword" else None
        if k and k.lower() not in (w.lower() for w in words):
            words.append(k)
    if words:
        extra = f" and {len(words) - 1} other term{'s' if len(words) > 2 else ''}" if len(words) > 1 else ""
        parts.append(f"mentions '{words[0]}'{extra}")
    decisions = {a.detail.get("decision") for a in alerts if a.trigger_path == "model"}
    if "needs_review" in decisions or (decisions and None in decisions):
        parts.append("the model flagged it for review")
    elif "insufficient_context" in decisions:
        parts.append("context is missing, so the model could not rule it routine")
    if not parts:
        return "Surfaced for review."
    text = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + ", and " + parts[-1]
    return text[0].upper() + text[1:] + "."


WITHHELD = "[withheld: outside your access scope]"


def _message_view(m: Message, turn: Optional[int], allowed: bool,
                  corrections: dict[str, ActorCorrection]) -> MessageView:
    """Message as shown to the analyst: turn number, speaker corrections applied on top of
    the immutable source record, and per-message scope withholding."""
    update: dict = {"turn": turn, "withheld": not allowed}
    c = corrections.get(m.message_id)
    if c:
        update.update(speaker=c.corrected_speaker, original_speaker=c.original_speaker,
                      corrected_by=c.actor)
    if not allowed:
        update.update(text=WITHHELD, action=None)
    return MessageView.model_validate({**m.model_dump(), **update})


def _corrections(case: CaseRecord) -> dict[str, ActorCorrection]:
    """Latest correction per message id."""
    return {c.message_id: c for c in case.overlay.actor_corrections}


def _turns(thread: Optional[Thread], msgs: dict) -> dict[str, int]:
    order = thread.message_ids if thread else list(msgs)
    return {mid: i + 1 for i, mid in enumerate(order)}


def _card_view(case: CaseRecord) -> dict:
    """Stored card + the analyst's rejections on each span (persisted in the overlay)."""
    by_id = {r.evidence_id: r for r in case.overlay.rejected_evidence}
    card = case.card.model_dump()
    for key in ("evidence", "counterevidence"):
        card[key] = [dict(sp, rejected=sp.get("evidence_id") in by_id,
                          rejection_note=by_id[sp["evidence_id"]].note if sp.get("evidence_id") in by_id else None)
                     for sp in card.get(key, [])]
    return card


def _history_note(payload: dict) -> Optional[str]:
    for k in ("note", "reason", "question", "rationale"):
        if payload.get(k):
            return payload[k]
    return None


def _member_alert(a: AlertRecord) -> dict:
    det = a.detail
    short = det.get("keyword") or (det.get("action") or {}).get("type") or (
        f"score {det['score']:.2f}" if isinstance(det.get("score"), (int, float)) else None)
    return dict(alert_id=a.alert_id, path=a.trigger_path, detail=short, message_id=a.message_id,
                window_id=a.window_id, data=det, added_in_version=a.added_in_version,
                created_at=a.created_at)


# --------------------------------------------------------------------------- reads

@router.get("/queue", response_model=list[CaseSummary])
def queue(status: str = "open", q: Optional[str] = None, analyst: str = Depends(current_analyst)):
    if status == "open":
        statuses = sorted(OPEN)
    elif status == "all":
        statuses = None
    elif status in STATUSES:
        statuses = [status]
    else:
        raise DomainError(f"Unknown status filter. Use open, all or one of: {', '.join(STATUSES)}.",
                          code="invalid_status")
    q = (q or "").strip()[:200] or None
    scopes = get_settings().scopes_for(analyst)
    with db.connection() as conn:
        cases = repo.list_cases(conn, statuses, q)
        ids = [c.case_id for c in cases]
        viewed = repo.viewed_case_ids(conn, ids)
        alerts_by_case = repo.alerts_for_cases(conn, ids)
    out = [CaseSummary(**_summary_fields(c, alerts_by_case.get(c.case_id, []), scopes,
                                         c.case_id in viewed))
           for c in cases]
    return sorted(out, key=_sort_key)


def case_detail(case_id: str, analyst: str) -> CaseDetail:
    """CaseDetail. The card and the reviewed window (`excerpt`) are the approved review
    context and are shown even when the full thread is restricted for this analyst; the
    full thread (`/thread`) re-checks scope. Messages whose own scope differs from the
    thread's and is not granted are still withheld."""
    scopes = get_settings().scopes_for(analyst)
    with db.connection() as conn:
        case = repo.get_case(conn, case_id)
        alerts = repo.case_alerts(conn, case_id)
        history = repo.case_history(conn, case_id)
        labels = repo.case_labels(conn, case_id)
        thread = repo.get_thread(conn, case.thread_id)
        msgs = {m.message_id: m for m in repo.current_messages(conn, [case.thread_id])}
        window = repo.get_window(conn, case.primary_window_id)
        decision = repo.get_decision(conn, window.window_id) if window else None
        review = repo.get_window(conn, case.review_window_id) or window
        viewed = case_id in repo.viewed_case_ids(conn, [case_id])

    corrections = _corrections(case)
    turns = _turns(thread, msgs)
    # The case's own scope is the approved review context; any other message scope needs access.
    excerpt = [_message_view(msgs[mid], turns.get(mid),
                             msgs[mid].access_scope == case.access_scope
                             or can_access(msgs[mid].access_scope, scopes), corrections)
               for mid in (review.message_ids if review else []) if mid in msgs]
    summary = _summary_fields(case, alerts, scopes, viewed)
    return CaseDetail(
        **{**summary, "score": decision},
        card=_card_view(case),
        model_decision=decision,
        keyword_hits=[{"message_id": a.message_id, **{k: a.detail.get(k) for k in ("keyword", "start", "end")}}
                      for a in alerts if a.trigger_path == "keyword"],
        window=window,                 # scored window (route/score)
        review_window=review,          # card + excerpt context
        excerpt=excerpt,
        member_alerts=[_member_alert(a) for a in alerts],
        history=[{**h.model_dump(), "version": h.to_version, "note": _history_note(h.payload)}
                 for h in history],
        labels=labels,
        rejected_evidence=[{"evidence_id": r.evidence_id, "by": r.actor, "note": r.note, "at": r.at}
                           for r in case.overlay.rejected_evidence],
        actor_corrections=case.overlay.actor_corrections,
        disposition=({**case.disposition.model_dump(), "by": case.disposition.actor}
                     if case.disposition else None),
        access_note=(f"The full thread is restricted to scope '{case.access_scope}'. "
                     "The review excerpt above is the approved context."
                     if summary["thread_restricted"] else None),
    )


@router.get("/cases/{case_id}", response_model=CaseDetail)
def get_case(case_id: str, analyst: str = Depends(current_analyst)):
    detail = case_detail(case_id, analyst)
    with db.transaction() as conn:  # case views are audited (and drive the `unread` flag)
        repo.audit_access(conn, analyst, case_id, detail.thread_id, detail.access_scope,
                          True, "case_view", repo.utcnow())
    detail.unread = False
    return detail


@router.get("/cases/{case_id}/thread", response_model=ThreadView)
def get_thread(case_id: str, analyst: str = Depends(current_analyst)):
    """Full authorized thread. Source-level authorization is re-checked here (PRD §11)
    and every attempt, allowed or denied, is written to the access audit."""
    scopes = get_settings().scopes_for(analyst)
    now = repo.utcnow()
    with db.connection() as conn:
        case = repo.get_case(conn, case_id)
        thread = repo.get_thread(conn, case.thread_id)
        msgs = repo.current_messages(conn, [case.thread_id])
    scope = thread.access_scope if thread else case.access_scope
    allowed = can_access(scope, scopes)
    with db.transaction() as conn:
        repo.audit_access(conn, analyst, case_id, case.thread_id, scope, allowed,
                          "thread_view" if allowed else "thread_view_denied_scope", now)
    if not allowed:
        raise Forbidden(
            f"You are not authorized to open threads in scope '{scope}'. This attempt was recorded. "
            "The case card and review excerpt remain available.",
            code="thread_forbidden", extra={"scope": scope})
    corrections = _corrections(case)
    turns = _turns(thread, {m.message_id: m for m in msgs})
    views = [_message_view(m, turns.get(m.message_id), can_access(m.access_scope, scopes),
                           corrections) for m in msgs]
    return ThreadView(
        case_id=case_id, thread_id=case.thread_id, access_scope=scope,
        missing_turns=thread.missing_turns if thread else 0,
        flags=thread.flags if thread else [],
        messages=views, withheld_count=sum(v.withheld for v in views))


# --------------------------------------------------------------------------- writes

def _mutate(case_id: str, analyst: str, action: str, expected_version: int, payload: dict,
            build: Optional[Callable[..., dict]] = None) -> CaseDetail:
    """Validate version + transition, apply fields, bump version, append history — atomically."""
    now = repo.utcnow()
    scopes = get_settings().scopes_for(analyst)
    if action in NEEDS_SCOPE:
        # Checked (and audited) in its own transaction so the audit row survives the 403.
        with db.connection() as conn:
            case = repo.get_case(conn, case_id)
        if not can_access(case.access_scope, scopes):
            with db.transaction() as conn:
                repo.audit_access(conn, analyst, case_id, case.thread_id, case.access_scope,
                                  False, f"{action}_denied_scope", now)
            raise Forbidden(f"You need scope '{case.access_scope}' to {action.replace('_', ' ')} "
                            "on this case.", code="scope_denied", extra={"scope": case.access_scope})
    with db.transaction() as conn:
        case = repo.get_case(conn, case_id)
        if case.version != expected_version:
            raise repo.version_conflict(conn, case_id, expected_version, case.version)
        allowed_from, target = TRANSITIONS[action]
        if case.status not in allowed_from:
            raise DomainError(f"Cannot {action.replace('_', ' ')} a case whose status is "
                              f"'{case.status}'.", code="invalid_transition")
        fields = build(conn, case, now) if build else {}
        if action == "assign":
            fields["assignee"] = analyst
            to_status = "assigned" if case.status in ("new", "reopened") else case.status
        else:
            to_status = target or case.status
            if action in IMPLIES_OWNER and not case.assignee:
                fields["assignee"] = analyst
        fields.update(status=to_status, updated_at=now)
        v = repo.update_case(conn, case_id, expected_version, fields)
        repo.add_history(conn, case_id, analyst, action, expected_version, v, case.status,
                         to_status, payload, now)
    return case_detail(case_id, analyst)


@router.post("/cases/{case_id}/assign", response_model=CaseDetail)
def assign(case_id: str, body: VersionBody, analyst: str = Depends(current_analyst)):
    return _mutate(case_id, analyst, "assign", body.version, {"assignee": analyst})


@router.post("/cases/{case_id}/disposition", response_model=CaseDetail)
def disposition(case_id: str, body: DispositionBody, analyst: str = Depends(current_analyst)):
    def build(conn, case, now):
        return {"disposition": Disposition(decision=body.decision, rationale=body.rationale,
                                           actor=analyst, at=now, case_version=body.version + 1),
                "resolved_at": now}
    return _mutate(case_id, analyst, "disposition", body.version,
                   {"decision": body.decision, "rationale": body.rationale}, build)


@router.post("/cases/{case_id}/request-context", response_model=CaseDetail)
def request_context(case_id: str, body: RequestContextBody, analyst: str = Depends(current_analyst)):
    return _mutate(case_id, analyst, "request_context", body.version, {"question": body.question})


@router.post("/cases/{case_id}/escalate", response_model=CaseDetail)
def escalate(case_id: str, body: EscalateBody, analyst: str = Depends(current_analyst)):
    return _mutate(case_id, analyst, "escalate", body.version, {"note": body.note})


def _thread_messages(conn, case: CaseRecord) -> dict[str, Message]:
    return {m.message_id: m for m in repo.current_messages(conn, [case.thread_id])}


@router.post("/cases/{case_id}/correct-actor", response_model=CaseDetail)
def correct_actor(case_id: str, body: CorrectActorBody, analyst: str = Depends(current_analyst)):
    """Record an analyst correction of speaker attribution. The source record is never
    rewritten; the correction lives in the case overlay and history."""
    def build(conn, case: CaseRecord, now):
        msgs = _thread_messages(conn, case)
        if body.message_id not in msgs:
            raise DomainError("That message is not part of this case's thread.", code="unknown_message")
        overlay = case.overlay.model_copy(deep=True)
        overlay.actor_corrections.append(ActorCorrection(
            message_id=body.message_id, original_speaker=msgs[body.message_id].speaker,
            corrected_speaker=body.corrected_speaker, note=body.note, actor=analyst, at=now))
        return {"overlay": overlay}
    return _mutate(case_id, analyst, "correct_actor", body.version,
                   {"message_id": body.message_id, "corrected_speaker": body.corrected_speaker,
                    "note": body.note}, build)


@router.post("/cases/{case_id}/reject-interpretation", response_model=CaseDetail)
def reject_interpretation(case_id: str, body: RejectBody, analyst: str = Depends(current_analyst)):
    """A quote can be exact yet support the wrong inference (PRD §8)."""
    def build(conn, case: CaseRecord, now):
        ids = {s.evidence_id for s in [*case.card.evidence, *case.card.counterevidence]}
        if body.evidence_id not in ids:
            raise DomainError("That evidence item is not on this case's card.", code="unknown_evidence")
        overlay = case.overlay.model_copy(deep=True)
        overlay.rejected_evidence.append(
            Rejection(evidence_id=body.evidence_id, note=body.note, actor=analyst, at=now))
        return {"overlay": overlay}
    return _mutate(case_id, analyst, "reject_interpretation", body.version,
                   {"evidence_id": body.evidence_id, "note": body.note}, build)


@router.post("/cases/{case_id}/reopen", response_model=CaseDetail)
def reopen(case_id: str, body: ReopenBody, analyst: str = Depends(current_analyst)):
    def build(conn, case, now):
        # The prior disposition stays in history; the live case no longer carries it.
        return {"disposition": None, "resolved_at": None}
    return _mutate(case_id, analyst, "reopen", body.version, {"reason": body.reason}, build)


@router.post("/cases/{case_id}/label", response_model=CaseDetail)
def label(case_id: str, body: LabelBody, analyst: str = Depends(current_analyst)):
    """Store an analyst label (training signal), separate from the disposition."""
    def build(conn, case: CaseRecord, now):
        msgs = _thread_messages(conn, case)
        unknown = [m for m in body.supporting_message_ids + body.contrary_message_ids if m not in msgs]
        if unknown:
            raise DomainError("Some message ids are not part of this case's thread.", code="unknown_message")
        dec = repo.get_decision(conn, case.primary_window_id)
        # Pin the exact source versions of the labelled window so training later uses the
        # text the analyst actually saw, even if messages are edited afterwards.
        window = repo.get_window(conn, case.primary_window_id)
        versions = {mid: msgs[mid].source_version for mid in (window.message_ids if window else [])
                    if mid in msgs}
        repo.insert_label(conn, LabelRecord(
            case_id=case_id, case_version=case.version, window_id=case.primary_window_id,
            rubric_version=dec.rubric_version if dec else "rubric-v1",
            routing_target=body.routing_target, target_speaker=body.target_speaker,
            supporting_ids=body.supporting_message_ids, contrary_ids=body.contrary_message_ids,
            missing_fact=body.missing_fact, rubric_defect=body.rubric_defect,
            source_versions=versions, actor=analyst, created_at=now))
        return {}
    return _mutate(case_id, analyst, "label", body.version, body.model_dump(exclude={"version"}), build)


__all__ = ["router", "case_detail", "headline"]
