"""Pydantic models for ingest input: JSONL records and the coverage register.

JSONL records are a discriminated union on `kind` ("message" | "action" | "outage"; missing
`kind` means "message"). Both `.jsonl` lines and `.txt` turns are validated through these
models, so the two formats share one validation path.

Two classes of problem:
  * **Hard** (thread_id, kind, action): the record cannot be placed. Validation raises and
    `issues_from_validation_error` turns it into one friendly `error` IngestIssue; the line
    is skipped.
  * **Soft** (text, speaker, timestamp, seq, send_status, scope, parent/quote/case ids,
    edit/delete/forward flags, missing_before, message_id): the record is kept with the
    unusable part marked unknown, and a `warning` is recorded. Soft validators never raise;
    they write to the `RecordNotes` passed as validation context.

Messages never echo long input values: at most a 20–40 character excerpt.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Annotated, Any, Literal, Optional, Union

from pydantic import (AliasChoices, BaseModel, ConfigDict, Discriminator, Field, Tag, TypeAdapter,
                      ValidationError, ValidationInfo, field_validator)

from app.schemas import IngestIssue

from ._util import parse_time

SEND_STATUSES = ("sent", "draft", "unknown")
UNKNOWN_SPEAKERS = {"", "?", "unknown", "none", "null"}
DEFAULT_MANIFEST = Path(__file__).resolve().parents[2] / "data" / "demo" / "sources.json"
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/+-]{0,127}$")


def norm_speaker(value: object) -> Optional[str]:
    if value is None:
        return None
    s = str(value).strip()
    return None if s.lower() in UNKNOWN_SPEAKERS else s


class RecordNotes:
    """Validation context: soft-problem warnings and facts the Message builder needs."""

    def __init__(self, raw: Optional[dict] = None):
        self.raw = raw or {}
        self.warnings: list[str] = []
        self.time_unparsed = False
        self.text_missing = False
        self.unsafe_message_id = False

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)


def _notes(info: ValidationInfo) -> RecordNotes:
    ctx = info.context
    return ctx if isinstance(ctx, RecordNotes) else RecordNotes()


def _is_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


# --------------------------------------------------------------------------- action sub-model

class ActionSpec(BaseModel):
    """`{type, actor, object, destination, ...extra}`; extra keys are kept in order."""

    model_config = ConfigDict(extra="allow")

    type: Union[str, int, float]
    actor: Any = None
    object: Any = None
    destination: Any = None

    @field_validator("type", mode="before")
    @classmethod
    def _type_present(cls, v: Any) -> Any:
        if not v or isinstance(v, (bool, dict, list)):
            raise ValueError("action type is required")
        return v


# --------------------------------------------------------------------------- records

class _BaseRecord(BaseModel):
    # validate_default: soft validators must also see absent fields (e.g. missing text).
    model_config = ConfigDict(extra="ignore", populate_by_name=True, validate_default=True)

    @field_validator("thread_id", mode="before", check_fields=False)
    @classmethod
    def _thread_id(cls, v: Any) -> str:
        if _is_int(v):
            v = str(v)
        if not isinstance(v, str) or not SAFE_ID.match(v.strip()):
            raise ValueError("missing or invalid thread_id")
        return v.strip()


class MessageRecord(_BaseRecord):
    """A message line. Field order = order in which soft warnings are reported."""

    kind: Literal["message"] = "message"
    thread_id: str
    text: Optional[str] = None
    speaker: Optional[str] = Field(default=None, validation_alias=AliasChoices("speaker", "author"))
    timestamp: Optional[str] = Field(default=None, validation_alias=AliasChoices("timestamp", "event_time"))
    seq: Optional[int] = None
    send_status: Literal["sent", "draft", "unknown"] = "unknown"
    access_scope: str = Field(default="general", validation_alias=AliasChoices("access_scope", "scope"))
    parent_id: Optional[str] = None
    quoted_from: Optional[str] = None
    edited: bool = False
    deleted: bool = False
    forwarded: bool = False
    case_id: Optional[str] = None
    missing_before: int = 0
    message_id: Optional[str] = None

    @field_validator("text", mode="before")
    @classmethod
    def _text(cls, v: Any, info: ValidationInfo) -> Optional[str]:
        notes = _notes(info)
        if v is None:
            notes.text_missing = True
            if notes.raw.get("kind", "message") == "message" and notes.raw.get("deleted") is not True:
                notes.warn("message has no text; stored with empty text")
            return None
        if not isinstance(v, str):
            notes.warn("text is not a string; converted")
            return json.dumps(v, ensure_ascii=False)
        return v

    @field_validator("speaker", mode="before")
    @classmethod
    def _speaker(cls, v: Any, info: ValidationInfo) -> Optional[str]:
        if isinstance(v, (str, int)):  # ints (and, historically, bools) are stringified
            return norm_speaker(v)
        if v is not None:
            _notes(info).warn("speaker is not a string; treated as unknown")
        return None

    @field_validator("timestamp", mode="before")
    @classmethod
    def _timestamp(cls, v: Any, info: ValidationInfo) -> Optional[str]:
        iso, _, problem = parse_time(v)
        if problem:
            notes = _notes(info)
            notes.warn(f"{problem}; event time left unknown")
            notes.time_unparsed = True
        return iso

    @field_validator("seq", mode="before")
    @classmethod
    def _seq(cls, v: Any, info: ValidationInfo) -> Optional[int]:
        if v is None:
            return None
        if not _is_int(v) or v < 0:
            _notes(info).warn("seq is not a non-negative integer; ignored")
            return None
        return v

    @field_validator("send_status", mode="before")
    @classmethod
    def _send_status(cls, v: Any, info: ValidationInfo) -> str:
        if v is None:
            return "unknown"
        if not isinstance(v, str) or v not in SEND_STATUSES:
            _notes(info).warn(f"send_status {str(v)[:20]!r} invalid; using 'unknown'")
            return "unknown"
        return v

    @field_validator("access_scope", mode="before")
    @classmethod
    def _scope(cls, v: Any, info: ValidationInfo) -> str:
        if not v:
            return "general"
        if not isinstance(v, str):
            _notes(info).warn("access_scope is not a string; using 'restricted-unknown'")
            return "restricted-unknown"
        return v.strip().lower()

    @field_validator("parent_id", "quoted_from", "case_id", "message_id", mode="before")
    @classmethod
    def _opt_str(cls, v: Any, info: ValidationInfo) -> Optional[str]:
        if v is None or v == "":
            return None
        if isinstance(v, (str, int)) and not isinstance(v, bool):
            v = str(v)
            if info.field_name == "message_id" and not SAFE_ID.match(v):
                notes = _notes(info)
                notes.warn("message_id has unsafe characters; replaced by a content hash")
                notes.unsafe_message_id = True
                return None
            return v
        _notes(info).warn(f"{info.field_name} is not a string; ignored")
        return None

    @field_validator("edited", "deleted", "forwarded", mode="before")
    @classmethod
    def _flag(cls, v: Any, info: ValidationInfo) -> bool:
        if v is True:
            return True
        if v in (None, False):  # 0 compares equal to False and is accepted silently
            return False
        _notes(info).warn(f"{info.field_name} should be true/false; ignored")
        return False

    @field_validator("missing_before", mode="before")
    @classmethod
    def _missing_before(cls, v: Any, info: ValidationInfo) -> int:
        if _is_int(v) and v > 0:
            return v
        if v not in (None, 0):
            _notes(info).warn("missing_before should be a positive integer; ignored")
        return 0


class ActionRecord(MessageRecord):
    """A documented event with no (or optional) text, e.g. a sharing-permission change."""

    kind: Literal["action"] = "action"  # type: ignore[assignment]
    action: ActionSpec


class OutageRecord(BaseModel):
    """Explicit outage declaration in a feed: not a message, read by `coverage_for`."""

    model_config = ConfigDict(extra="ignore", validate_default=True)

    kind: Literal["outage"] = "outage"
    start: Optional[str] = None
    end: Optional[str] = None
    reason: str = ""

    @field_validator("start", "end", mode="before")
    @classmethod
    def _time(cls, v: Any, info: ValidationInfo) -> Optional[str]:
        iso, _, problem = parse_time(v)
        if problem:
            notes = _notes(info)
            if "outage record has an unparseable start/end" not in notes.warnings:
                notes.warn("outage record has an unparseable start/end")
        return iso

    @field_validator("reason", mode="before")
    @classmethod
    def _reason(cls, v: Any) -> str:
        return str(v or "")[:200]


def _kind_of(v: Any) -> Optional[str]:
    if isinstance(v, dict):
        k = v.get("kind", "message")
        return k if isinstance(k, str) else None
    return getattr(v, "kind", None)


JsonlRecord = Annotated[
    Union[Annotated[MessageRecord, Tag("message")], Annotated[ActionRecord, Tag("action")],
          Annotated[OutageRecord, Tag("outage")]],
    Discriminator(_kind_of, custom_error_type="invalid_kind",
                  custom_error_message="kind not one of message|action|outage"),
]
JSONL_RECORD = TypeAdapter(JsonlRecord)
AnyRecord = Union[MessageRecord, ActionRecord, OutageRecord]


def known_jsonl_fields() -> set[str]:
    """Every top-level key the JSONL format understands (field names and aliases)."""
    out: set[str] = set()
    for model in (MessageRecord, ActionRecord, OutageRecord):
        for name, f in model.model_fields.items():
            out.add(name)
            alias = f.validation_alias
            if isinstance(alias, AliasChoices):
                out.update(c for c in alias.choices if isinstance(c, str))
    return out


def issue_from_validation_error(exc: ValidationError, raw: dict, line: Optional[int]) -> IngestIssue:
    """One friendly `error` issue for a record that cannot be placed. Never echoes long input."""
    errors = exc.errors(include_input=False, include_url=False)
    fields = set()
    for e in errors:
        if e["type"] in ("invalid_kind", "union_tag_invalid", "union_tag_not_found"):
            kind = raw.get("kind")
            return IngestIssue(line=line, severity="error",
                               message=f"kind {str(kind)[:20]!r} not one of message|action|outage; line skipped")
        loc = [p for p in e["loc"] if isinstance(p, str) and p not in ("message", "action", "outage")]
        if e["loc"][:2] == ("action", "action") or (len(e["loc"]) > 1 and e["loc"][1] == "action"):
            fields.add("action")
        elif loc:
            fields.add(loc[0])
    if "thread_id" in fields:
        msg = "missing or invalid thread_id; line skipped"
    elif "action" in fields:
        msg = "action record needs an 'action' object with a type; line skipped"
    else:
        names = ", ".join(sorted(fields))[:60] or "record"
        msg = f"invalid {names}; line skipped"
    return IngestIssue(line=line, severity="error", message=msg)


def validate_record(raw: dict, line: Optional[int]) -> tuple[Optional[AnyRecord], RecordNotes, Optional[IngestIssue]]:
    """Validate one decoded record. Returns (record | None, notes, error issue | None)."""
    notes = RecordNotes(raw)
    try:
        rec = JSONL_RECORD.validate_python(raw, context=notes)
    except ValidationError as exc:
        return None, notes, issue_from_validation_error(exc, raw, line)
    return rec, notes, None


# --------------------------------------------------------------------------- coverage register

class OutageSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    start: Optional[str] = None
    end: Optional[str] = None
    reason: Optional[str] = None


class SourceSpec(BaseModel):
    """One entry of the coverage register (PRD §4.5)."""

    model_config = ConfigDict(extra="allow")

    description: Optional[str] = None
    owner: Optional[str] = None
    observed_fields: list[str] = Field(default_factory=list)
    known_omissions: list[str] = Field(default_factory=list)
    expected_cadence_hours: Optional[Union[int, float]] = None
    expected_messages_per_day: Optional[Union[int, float]] = None
    min_count_ratio: Optional[float] = 0.5
    last_successful_test: Optional[str] = None
    outages: list[OutageSpec] = Field(default_factory=list)
    registered: bool = True

    @field_validator("expected_cadence_hours", "expected_messages_per_day", mode="before")
    @classmethod
    def _positive_or_none(cls, v: Any) -> Optional[Union[int, float]]:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
            return None
        return v

    @field_validator("outages", mode="before")
    @classmethod
    def _only_dict_outages(cls, v: Any) -> list:
        return [o for o in v if isinstance(o, dict)] if isinstance(v, list) else []


UNREGISTERED_OMISSION = ("source not in coverage register: owner, cadence and expected counts unknown; "
                         "absence of records cannot be read as absence of activity")


def unregistered_source() -> SourceSpec:
    return SourceSpec(known_omissions=[UNREGISTERED_OMISSION], registered=False)


class DemoFile(BaseModel):
    model_config = ConfigDict(extra="ignore")

    path: str
    source_id: str


class SourcesManifest(BaseModel):
    """`data/demo/sources.json`: the coverage register plus the demo load order."""

    model_config = ConfigDict(extra="allow")

    version: int = 1
    note: Optional[str] = None
    sources: dict[str, SourceSpec] = Field(default_factory=dict)
    demo_files: list[DemoFile] = Field(default_factory=list)

    @field_validator("sources", mode="before")
    @classmethod
    def _drop_invalid_sources(cls, v: Any) -> dict:
        """An invalid entry falls back to the unregistered default instead of failing the file."""
        if not isinstance(v, dict):
            return {}
        out = {}
        for sid, entry in v.items():
            if not isinstance(entry, dict):
                continue
            try:
                out[sid] = SourceSpec.model_validate(entry)
            except ValidationError:
                continue
        return out

    def source(self, source_id: str) -> SourceSpec:
        """Register entry, or the unregistered default (never an error)."""
        return self.sources.get(source_id) or unregistered_source()


def load_manifest(manifest: Union[None, str, Path, dict, SourcesManifest] = None) -> SourcesManifest:
    """Load the register. A missing, unreadable or invalid file yields an empty register."""
    if isinstance(manifest, SourcesManifest):
        return manifest
    if isinstance(manifest, dict):
        data: Any = manifest
    else:
        path = Path(manifest or os.environ.get("SOURCES_MANIFEST") or DEFAULT_MANIFEST)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return SourcesManifest()
    if not isinstance(data, dict):
        return SourcesManifest()
    try:
        return SourcesManifest.model_validate(data)
    except ValidationError:
        return SourcesManifest()
