"""HTTP request/response models for `/api` (shown in OpenAPI at /api/docs).

These describe the exact JSON the frontend receives (UX_SPEC §14). Open-ended parts are
modelled with `extra="allow"` (scorer model card, LLM health) or `dict[str, Any]` (alert
detail, history payload, coverage gaps) so no key the UI uses is ever dropped.
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.repository import ActorCorrection, DecisionRecord, LabelRecord, StoredCard
from app.schemas import ContextWindow, Message, TrainReport

Decision = Literal["escalate", "no_issue", "exception_documented", "insufficient_evidence"]
RoutingTarget = Literal["needs_review", "routine", "insufficient_context"]


# =========================================================================== errors

class ErrorDetail(BaseModel):
    code: str = Field(description="Stable machine-readable code, e.g. version_conflict, thread_forbidden.")
    message: str = Field(description="Human-readable explanation, safe to show to the analyst.")
    # Present only for the errors they apply to (omitted otherwise):
    scope: Optional[str] = Field(default=None, description="403: the access scope required.")
    current_version: Optional[int] = Field(default=None, description="409: the case's current version.")
    updated_by: Optional[str] = Field(default=None, description="409: who made the last change, if known.")


class ErrorResponse(BaseModel):
    error: ErrorDetail


ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorResponse, "description": "Invalid request, validation error or illegal transition"},
    403: {"model": ErrorResponse, "description": "Outside the caller's access scope (audited)"},
    404: {"model": ErrorResponse, "description": "Not found"},
    409: {"model": ErrorResponse, "description": "Version conflict (optimistic concurrency)"},
    413: {"model": ErrorResponse, "description": "Upload too large"},
    500: {"model": ErrorResponse, "description": "Internal error (details are logged, not returned)"},
}


# =========================================================================== requests

class VersionBody(BaseModel):
    version: int = Field(description="The case version the caller last saw; 409 if it changed.")


class DispositionBody(VersionBody):
    decision: Decision
    rationale: str = Field(min_length=1, max_length=4000)


class RequestContextBody(VersionBody):
    question: str = Field(min_length=1, max_length=2000)


class EscalateBody(VersionBody):
    note: str = Field(default="", max_length=4000)


class CorrectActorBody(VersionBody):
    message_id: str = Field(min_length=1, max_length=200)
    corrected_speaker: str = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=4000)


class RejectBody(VersionBody):
    evidence_id: str = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=4000)


class ReopenBody(VersionBody):
    reason: str = Field(min_length=1, max_length=4000)


class LabelBody(VersionBody):
    routing_target: RoutingTarget
    target_speaker: Optional[str] = Field(default=None, max_length=200)
    supporting_message_ids: list[str] = Field(default_factory=list, max_length=200)
    contrary_message_ids: list[str] = Field(default_factory=list, max_length=200)
    missing_fact: Optional[str] = Field(default=None, max_length=2000)
    rubric_defect: Optional[str] = Field(default=None, max_length=2000)


# =========================================================================== cases

class CaseSummary(BaseModel):
    """Queue item."""
    case_id: str
    version: int
    status: str
    assignee: Optional[str]
    thread_id: str
    access_scope: str
    thread_restricted: bool = Field(description="True when the caller cannot open the full thread.")
    routing_target: Optional[str]
    reason: Optional[str] = Field(description="Headline: card reason, else `surfaced_because`.")
    surfaced_because: str = Field(description="Plain-English summary of the trigger paths.")
    target_speaker: Optional[str]
    action_status: Optional[str]
    open_question: Optional[str]
    trigger_paths: list[str]
    alert_ids: list[str]
    alert_count: int
    severity: str = Field(description="none | elevated | severe (action records / severe events)")
    score: Optional[float] = Field(description="Queue: max P(needs_review). In CaseDetail this "
                                               "field is the model decision object instead.")
    score_value: Optional[float]
    completeness: float
    completeness_issues: list[str]
    missing_context: bool
    priority: str
    priority_rank: int
    llm_status: Optional[str]
    rule_status: Optional[str]
    decision: Optional[str] = Field(description="Disposition decision, if resolved.")
    unread: bool
    first_event_time: Optional[str]
    created_at: str
    updated_at: str
    age_minutes: Optional[int]


class EvidenceView(BaseModel):
    """Evidence span as shown: stored span + verification + analyst rejection."""
    model_config = ConfigDict(extra="allow")
    evidence_id: str
    message_id: str
    start: int
    end: int
    text: str
    role: str
    speaker: Optional[str]
    note: str = ""
    verified: Optional[bool] = None
    source_version: Optional[str] = None
    rejected: bool = False
    rejection_note: Optional[str] = None


class CardView(StoredCard):
    """Review card as shown (spans carry the analyst's rejection flag)."""
    evidence: list[EvidenceView]
    counterevidence: list[EvidenceView]


class MessageView(Message):
    """A message as shown: turn number, speaker corrections, scope withholding."""
    turn: Optional[int]
    original_speaker: Optional[str] = None
    corrected_by: Optional[str] = None
    withheld: bool = False


class KeywordHitView(BaseModel):
    message_id: Optional[str]
    keyword: Optional[str]
    start: Optional[int]
    end: Optional[int]


class MemberAlert(BaseModel):
    alert_id: str
    path: str
    detail: Optional[str] = Field(description="Short display text (keyword, action type or score).")
    message_id: Optional[str]
    window_id: Optional[str]
    data: dict[str, Any] = Field(description="Raw alert detail.")
    added_in_version: Optional[int]
    created_at: Optional[str]


class HistoryEntry(BaseModel):
    id: int
    case_id: str
    actor: str
    action: str
    from_version: Optional[int]
    to_version: int
    from_status: Optional[str]
    to_status: str
    payload: dict[str, Any]
    at: str
    version: int
    note: Optional[str]


class RejectedEvidence(BaseModel):
    evidence_id: str
    by: str
    note: str
    at: str


class DispositionView(BaseModel):
    decision: str
    rationale: str
    actor: str
    at: str
    case_version: Optional[int] = None
    by: str


class CaseDetail(CaseSummary):
    card: CardView
    score: Optional[DecisionRecord] = Field(description="Model decision for the scored window.")  # type: ignore[assignment]
    model_decision: Optional[DecisionRecord]
    keyword_hits: list[KeywordHitView]
    window: Optional[ContextWindow] = Field(description="Scored window (route/score).")
    review_window: Optional[ContextWindow] = Field(description="Card + excerpt context.")
    excerpt: list[MessageView]
    member_alerts: list[MemberAlert]
    history: list[HistoryEntry]
    labels: list[LabelRecord]
    rejected_evidence: list[RejectedEvidence]
    actor_corrections: list[ActorCorrection]
    disposition: Optional[DispositionView]
    access_note: Optional[str]


class ThreadView(BaseModel):
    case_id: str
    thread_id: str
    access_scope: str
    missing_turns: int
    flags: list[str]
    messages: list[MessageView]
    withheld_count: int


# =========================================================================== system

class LlmHealth(BaseModel):
    model_config = ConfigDict(extra="allow")
    enabled: bool
    reachable: bool
    model: Optional[str]


class ModelBrief(BaseModel):
    version: Optional[str]
    kind: Optional[str]


class HealthResponse(BaseModel):
    status: str
    version: str = Field(description="App release version, shown in the UI header.")
    loading: bool = Field(description="Demo load / replay still running in the background.")
    llm: LlmHealth
    model: ModelBrief
    policies: int


class MeResponse(BaseModel):
    analyst: str
    scopes: list[str]


class AnalystEntry(MeResponse):
    pass


class ModelInfo(BaseModel):
    """Current scorer's model card (open-ended, from the ML module) plus training info."""
    model_config = ConfigDict(extra="allow")
    version: Optional[str] = None
    kind: Optional[str] = None
    last_train_report: Optional[TrainReport] = None
    analyst_label_counts: dict[str, int] = Field(default_factory=dict)


class StatsResponse(BaseModel):
    cases_total: int
    by_status: dict[str, int]
    by_route: dict[str, int]
    alerts_by_path: dict[str, int]
    llm_status: dict[str, int]
    llm_fallback: dict[str, int]
    llm_fallbacks: int
    mine_open: int
    labels: int
    median_minutes_to_disposition: Optional[float]


class ResetResponse(BaseModel):
    status: Literal["reset"]


__all__ = [
    "Decision",
    "RoutingTarget",
    "ERROR_RESPONSES",
    "ErrorDetail",
    "ErrorResponse",
    "VersionBody",
    "DispositionBody",
    "RequestContextBody",
    "EscalateBody",
    "CorrectActorBody",
    "RejectBody",
    "ReopenBody",
    "LabelBody",
    "CaseSummary",
    "EvidenceView",
    "CardView",
    "MessageView",
    "KeywordHitView",
    "MemberAlert",
    "HistoryEntry",
    "RejectedEvidence",
    "DispositionView",
    "CaseDetail",
    "ThreadView",
    "LlmHealth",
    "ModelBrief",
    "HealthResponse",
    "MeResponse",
    "AnalystEntry",
    "ModelInfo",
    "StatsResponse",
    "ResetResponse",
]
