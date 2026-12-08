"""Shared data contract for every module. Owned by the orchestrator.

All cross-module types are Pydantic v2 models, so they validate on construction and
serialize with `.model_dump()` / `.model_dump_json()`. Separate fields are kept for
communicative act, referenced action, action status, applicable rule, routing target and
final disposition (PRD §3) so that a change in one never silently rewrites another.
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

RoutingTarget = Literal["needs_review", "routine", "insufficient_context"]
SendStatus = Literal["sent", "draft", "unknown"]
RecordKind = Literal["message", "action"]  # action = documented event with no text (e.g. sharing permission)
ActionStatus = Literal["discussed", "proposed", "claimed_completed", "independently_observed", "unknown"]
CommAct = Literal["request", "instruction", "approval", "refusal", "quotation", "report",
                  "warning", "hypothetical", "unclear"]
RuleStatus = Literal["no_policy_supplied", "out_of_scope", "potentially_applicable",
                     "documented_exception", "unresolved"]
LlmStatus = Literal["ok", "disabled", "unavailable", "refused", "malformed", "timeout",
                    "unsupported_language"]
TriggerPath = Literal["keyword", "model", "action_record"]

ROUTING_TARGETS: tuple[str, ...] = ("needs_review", "routine", "insufficient_context")


class Schema(BaseModel):
    """Base for contract models: unknown fields are rejected, defaults are validated."""

    model_config = ConfigDict(extra="forbid", validate_default=True)


class Message(Schema):
    message_id: str                 # stable id; generated deterministically if source lacks one
    thread_id: str
    source_id: str
    source_version: str             # hash of the raw record; same content -> same version
    seq: Optional[int]              # source sequence if known
    event_time: Optional[str]       # ISO-8601 if known, else None (never invented)
    ingested_at: str                # ISO-8601
    speaker: Optional[str]          # pseudonymous; None = unknown speaker
    text: str                       # already redacted
    kind: RecordKind = "message"
    send_status: SendStatus = "unknown"
    parent_id: Optional[str] = None
    quoted_from: Optional[str] = None       # message_id or speaker the text quotes/forwards
    access_scope: str = "general"
    redactions: list[str] = Field(default_factory=list)
    action: Optional[dict[str, Any]] = None  # for kind == "action": {type, actor, object, destination}
    flags: list[str] = Field(default_factory=list)  # e.g. "missing_preceding_turn", "edited", "deleted"


class IngestIssue(Schema):
    line: Optional[int]
    severity: Literal["info", "warning", "error"]
    message: str


class IngestResult(Schema):
    source_id: str
    messages: list[Message]
    issues: list[IngestIssue]
    duplicates_skipped: int = 0


class Thread(Schema):
    thread_id: str
    source_id: str
    message_ids: list[str]          # ordered
    access_scope: str = "general"
    missing_turns: int = 0          # known gaps (explicit markers or seq holes)
    flags: list[str] = Field(default_factory=list)
    # Messages carried along from assemble_threads in the same process; never serialized.
    _ingest_messages: Optional[dict[str, Message]] = PrivateAttr(default=None)


class ContextWindow(Schema):
    window_id: str                  # deterministic: hash(thread_id, target id, source versions)
    thread_id: str
    target_message_id: str
    message_ids: list[str]          # ordered, includes target, never future messages
    cutoff_time: Optional[str]
    missing_turns: int
    token_estimate: int
    truncated: bool                 # decisive text may lie outside window
    redaction_version: str = "r1"


class KeywordHit(Schema):
    message_id: str
    keyword: str
    start: int
    end: int


class ScoreResult(Schema):
    window_id: str
    model_version: str
    rubric_version: str
    scores: dict[str, float]        # probability per routing target
    decision: str                   # one of ROUTING_TARGETS
    reason: str                     # short human-readable reason
    threshold_version: str = "t1"
    status: Literal["ok", "error"] = "ok"


class EvidenceSpan(Schema):
    evidence_id: str
    message_id: str
    start: int
    end: int
    text: str                       # verbatim, re-read from storage by ids/spans
    role: Literal["supporting", "contrary"]
    speaker: Optional[str]
    note: str = ""


class Clause(Schema):
    clause_id: str
    text: str
    definitions: list[str] = Field(default_factory=list)
    exceptions: list[str] = Field(default_factory=list)


class Policy(Schema):
    policy_id: str
    version: str
    title: str
    status: Literal["draft", "approved", "retired"]
    effective_from: str
    effective_to: Optional[str]
    owner: str
    scope: list[str]
    clauses: list[Clause]
    checksum: str


class PolicyLookup(Schema):
    status: RuleStatus
    clauses: list[dict[str, Any]] = Field(default_factory=list)  # {policy_id, version, clause_id, text, text_hash, ...}
    note: str = ""


class ReviewCard(Schema):
    reason: str
    target_speaker: Optional[str]
    comm_acts: dict[str, str]                # speaker -> CommAct
    referenced_action: Optional[dict[str, Any]]  # {label, actor, object, destination, time, status_text}
    action_status: str                       # ActionStatus
    evidence: list[EvidenceSpan]
    counterevidence: list[EvidenceSpan]
    open_question: str                       # exactly one
    unknowns: list[str]                      # field-level unknowns
    rule_status: str                         # RuleStatus
    policy_refs: list[dict[str, Any]]
    llm_status: str                          # LlmStatus
    generator: str                           # e.g. "ollama:llama3.1" or "extractive-v1"


class TrainingExample(Schema):
    text: str
    label: str                               # routing target
    source: Literal["seed", "analyst"] = "seed"


class TrainReport(Schema):
    model_version: str
    trained_at: str
    n_examples: int
    label_counts: dict[str, int]
    metrics: dict[str, Any]                  # per-class precision/recall/f1 on held-out split
    baseline_metrics: dict[str, Any] = Field(default_factory=dict)  # keyword-only baseline on same split
    notes: list[str] = Field(default_factory=list)


class CoverageEvent(Schema):
    source_id: str
    interval_start: Optional[str]
    interval_end: Optional[str]
    expected_count: Optional[int]
    observed_count: int
    gaps: list[dict[str, Any]]               # {start, end, reason}
    known_omissions: list[str]
    last_success: Optional[str]
    status: Literal["ok", "degraded", "outage"]
