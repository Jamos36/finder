"""Parsing of authorized text exports into `Message` records (PRD §4.1–4.2, §4.6).

Two formats, documented in `data/demo/FORMAT.md`:
  * `.txt`   — UTF-8, one exchange (thread) per file, line oriented.
  * `.jsonl` — one JSON object per line with explicit identifiers.

Both formats are validated through the same Pydantic record models (`records.py`): JSONL
lines directly, `.txt` turns after the hand-written header/tag parser has turned them into
record dicts.

Invariants enforced here:
  * Unknown speaker / timestamp / send status stay None / None / "unknown"; nothing is invented.
  * Delivery is never inferred: plain-text turns default to send_status "unknown" unless the
    file declares an application-native sent export, or a turn is tagged.
  * Each turn's speaker comes only from its own line/record — a reply never inherits the
    author of the message it replies to or quotes.
  * Quote, forward, reply, edit and delete information is kept (flags, quoted_from, parent_id).
  * event_time (from the source) and ingested_at (now) are separate fields.
  * message_id (when the source lacks one) and source_version are content-derived, so
    re-delivering the same file yields identical ids and versions.
  * Text and action fields are redacted before the Message is created.
  * A bad line produces an IngestIssue; it never aborts the file.
"""
from __future__ import annotations

import json
import re
import shlex
from pathlib import PurePath
from typing import Optional

from app.schemas import IngestIssue, IngestResult, Message

from ._util import now_iso, parse_time, stable_hash
from .records import (SAFE_ID, SEND_STATUSES, ActionRecord, MessageRecord, OutageRecord,
                      known_jsonl_fields, norm_speaker, validate_record)
from .redact import redact_text, redact_value

MAX_FILE_BYTES = 25 * 1024 * 1024
KINDS = ("message", "action")

_SAFE_ID = SAFE_ID
_SPEAKER_LINE = re.compile(r"^(\?|[A-Za-z0-9][A-Za-z0-9._@'-]{0,63})\s*:(?:\s(.*)|)$", re.DOTALL)
_HEADER = re.compile(r"^#\s*([A-Za-z][A-Za-z_ -]*?)\s*:\s*(.*?)\s*$")
_MISSING = re.compile(r"^\[\s*missing[ _-]turns?\s*(?:(?:x|:|=)\s*(\d+))?\s*\]$", re.IGNORECASE)
_LEADING_TAG = re.compile(r"^\[([^\]\n]*)\]\s*")
_QUOTE_AUTHOR = re.compile(r"^@([A-Za-z0-9?][A-Za-z0-9._@'-]{0,63})\s*:")
OUTAGE_ISSUE_PREFIX = "source outage declared"

_norm_speaker = norm_speaker


def _issue(line: Optional[int], severity: str, message: str) -> IngestIssue:
    return IngestIssue(line=line, severity=severity, message=message)


def outage_issue(line: Optional[int], start: Optional[str], end: Optional[str], reason: str) -> IngestIssue:
    """Encode an explicit outage record as an IngestIssue (consumed by `coverage_for`)."""
    return _issue(line, "warning", f"{OUTAGE_ISSUE_PREFIX} start={start or 'unknown'} "
                                   f"end={end or 'ongoing'} reason={reason or 'not given'}")


def _version(source_id: str, *parts: object) -> str:
    return "sv-" + stable_hash(source_id, *parts)


def _result(source_id: str, messages: list[Message], issues: list[IngestIssue], dupes: int = 0) -> IngestResult:
    return IngestResult(source_id=source_id, messages=messages, issues=issues, duplicates_skipped=dupes)


def parse_upload(filename: str, data: bytes, source_id: str) -> IngestResult:
    """Parse one uploaded file. Never raises for content problems; returns issues instead."""
    issues: list[IngestIssue] = []
    name = PurePath(filename or "upload").name
    suffix = PurePath(name).suffix.lower()
    if len(data) > MAX_FILE_BYTES:
        issues.append(_issue(None, "error", f"{name}: file larger than {MAX_FILE_BYTES} bytes; not ingested"))
        return _result(source_id, [], issues)
    if suffix not in (".txt", ".jsonl", ".ndjson"):
        issues.append(_issue(None, "error", f"{name}: unsupported file type {suffix or '(none)'}; "
                                            "expected .txt or .jsonl"))
        return _result(source_id, [], issues)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        issues.append(_issue(None, "error", f"{name}: not valid UTF-8 (byte {exc.start}); "
                                            "undecodable bytes replaced with U+FFFD"))
        text = data.decode("utf-8-sig", errors="replace")
    ingested_at = now_iso()
    if suffix == ".txt":
        return _parse_txt(name, text, source_id, ingested_at, issues)
    return _parse_jsonl(name, text, source_id, ingested_at, issues)


# --------------------------------------------------------------------------- .txt

class _Turn:
    __slots__ = ("line", "raw", "speaker", "event_time", "time_problem", "tags", "body",
                 "quote_lines", "quoted_from", "action", "explicit_id", "reply_to", "seq",
                 "unparsed", "missing_before")

    def __init__(self, line: int):
        self.line = line
        self.raw: list[str] = []
        self.speaker: Optional[str] = None
        self.event_time: Optional[str] = None
        self.time_problem = False
        self.tags: set[str] = set()
        self.body: list[str] = []
        self.quote_lines = 0
        self.quoted_from: Optional[str] = None
        self.action: Optional[dict] = None
        self.explicit_id: Optional[str] = None
        self.reply_to: Optional[str] = None
        self.seq: Optional[int] = None
        self.unparsed = False
        self.missing_before = 0


def _slug(stem: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-.")
    return s[:100] or "thread"


def _parse_txt(name: str, text: str, source_id: str, ingested_at: str,
               issues: list[IngestIssue]) -> IngestResult:
    headers: dict[str, str] = {}
    turns: list[_Turn] = []
    pending_missing = 0
    trailing_missing = 0
    outage_seen = False

    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.rstrip()
        if not line.strip():
            continue
        if line.startswith("#"):
            m = _HEADER.match(line)
            if m and not turns:
                key = m.group(1).strip().lower().replace("-", "_").replace(" ", "_")
                headers[key] = m.group(2)
                if key not in ("thread", "scope", "source", "send_status", "capture", "case", "title"):
                    issues.append(_issue(lineno, "info", f"unrecognised header {key!r} ignored"))
            continue  # comment
        mm = _MISSING.match(line.strip())
        if mm:
            n = int(mm.group(1) or 1)
            pending_missing += n
            continue
        if line.startswith(">"):
            if not turns:
                issues.append(_issue(lineno, "warning", "quoted line before any turn skipped"))
                continue
            t = turns[-1]
            q = line[1:].lstrip()
            if t.quote_lines == 0 and t.quoted_from is None:
                qa = _QUOTE_AUTHOR.match(q)
                if qa:
                    t.quoted_from = _norm_speaker(qa.group(1)) or "?"
            t.quote_lines += 1
            t.body.append(line)
            t.raw.append(line)
            continue
        if line[0] in " \t":
            if not turns:
                issues.append(_issue(lineno, "warning", "continuation line before any turn skipped"))
                continue
            turns[-1].body.append(line.strip())
            turns[-1].raw.append(line)
            continue
        if line.lstrip().lower().startswith("!outage"):
            kv = _kv(line.split(None, 1)[1] if len(line.split(None, 1)) > 1 else "", lineno, issues)
            s, _, _ = parse_time(kv.get("start"))
            e, _, _ = parse_time(kv.get("end"))
            issues.append(outage_issue(lineno, s, e, kv.get("reason", "")))
            outage_seen = True
            continue

        t = _Turn(lineno)
        t.raw.append(line)
        rest = line
        while True:
            m = _LEADING_TAG.match(rest)
            if not m:
                break
            tag = m.group(1).strip()
            rest = rest[m.end():]
            _apply_tag(t, tag, lineno, issues)
        rest = rest.strip()
        if rest.lower().startswith("!action"):
            parts = rest.split(None, 1)
            kv = _kv(parts[1] if len(parts) > 1 else "", lineno, issues)
            if not kv.get("type"):
                issues.append(_issue(lineno, "error", "action line without type= skipped"))
                continue
            t.action = {"type": kv.pop("type"), "actor": kv.pop("actor", None),
                        "object": kv.pop("object", None), "destination": kv.pop("destination", None),
                        **kv}
            t.speaker = _norm_speaker(t.action.get("actor"))
        else:
            sm = _SPEAKER_LINE.match(rest)
            if sm:
                t.speaker = _norm_speaker(sm.group(1))
                t.body.append((sm.group(2) or "").strip())
            else:
                t.unparsed = True
                t.body.append(rest)
                issues.append(_issue(lineno, "warning",
                                     "line does not match '[time] SPEAKER: text'; kept as a turn "
                                     "with unknown speaker"))
        t.missing_before = pending_missing
        pending_missing = 0
        turns.append(t)

    trailing_missing = pending_missing
    thread_id = headers.get("thread", "").strip()
    if thread_id and not _SAFE_ID.match(thread_id):
        issues.append(_issue(None, "warning", f"thread header {thread_id[:40]!r} has unsafe characters; "
                                              "derived from file name instead"))
        thread_id = ""
    if not thread_id:
        thread_id = "txt-" + _slug(PurePath(name).stem)
        issues.append(_issue(None, "info", f"no '# thread:' header; thread id {thread_id!r} "
                                           "derived from file name"))
    scope = (headers.get("scope") or "general").strip().lower() or "general"
    default_send = (headers.get("send_status") or "unknown").strip().lower()
    if default_send not in SEND_STATUSES:
        issues.append(_issue(None, "warning", f"send_status header {default_send[:20]!r} invalid; using 'unknown'"))
        default_send = "unknown"
    key_derived = (headers.get("capture") or "").strip().lower() in ("key-derived", "key_derived", "keystroke")
    if key_derived and default_send == "sent":
        issues.append(_issue(None, "warning", "key-derived capture cannot declare send_status: sent; "
                                              "using 'unknown'"))
        default_send = "unknown"
    file_flags: list[str] = []
    if headers.get("source"):
        file_flags.append("source_kind=" + headers["source"].strip())
    if headers.get("case"):
        file_flags.append("case_id=" + headers["case"].strip())
    if key_derived:
        file_flags.append("key_derived")

    if not turns:
        if not outage_seen:
            issues.append(_issue(None, "warning", f"{name}: no turns found"))
        if trailing_missing:
            issues.append(_issue(None, "warning", f"{trailing_missing} missing turn(s) marked "
                                                  "but no turns present"))
        return _result(source_id, [], issues)

    ids = []
    for i, t in enumerate(turns, start=1):
        ids.append(t.explicit_id or f"{thread_id}-t{i:02d}")
    seen_ids: set[str] = set()
    messages: list[Message] = []
    for i, (t, mid) in enumerate(zip(turns, ids), start=1):
        if mid in seen_ids:
            issues.append(_issue(t.line, "error", f"duplicate id {mid!r} in file; turn skipped"))
            continue
        seen_ids.add(mid)

        send = default_send
        if "draft" in t.tags:
            send = "draft"
        elif "sent" in t.tags:
            send = "sent"
        if t.action is not None:
            send = "unknown"
        parent = None
        if t.reply_to:
            if t.reply_to.isdigit():
                n = int(t.reply_to)
                if 1 <= n <= len(ids):
                    parent = ids[n - 1]
                    if n >= i:
                        issues.append(_issue(t.line, "warning", "reply-to points at a later turn"))
                else:
                    issues.append(_issue(t.line, "warning", f"reply-to={n} out of range; ignored"))
            else:
                parent = t.reply_to

        # Shared validation path: the turn becomes a record dict validated by the same
        # models as a JSONL line.
        record = {
            "kind": "action" if t.action is not None else "message",
            "thread_id": thread_id,
            "text": "\n".join(t.body).strip("\n"),
            "speaker": t.speaker,
            "timestamp": t.event_time,
            "seq": t.seq,
            "send_status": send,
            "access_scope": scope,
            "parent_id": parent,
            "quoted_from": t.quoted_from,
            "edited": "edited" in t.tags,
            "deleted": "deleted" in t.tags,
            "forwarded": "forwarded" in t.tags,
            "missing_before": t.missing_before,
            "message_id": mid,
        }
        if t.action is not None:
            record["action"] = t.action
        rec, notes, err = validate_record(record, t.line)
        if err is not None:
            issues.append(err)
            continue
        issues.extend(_issue(t.line, "warning", w) for w in notes.warnings)
        assert isinstance(rec, MessageRecord)

        flags = list(file_flags)
        clean, kinds = redact_text(rec.text or "")
        action = None
        if isinstance(rec, ActionRecord):
            action, akinds = redact_value(rec.action.model_dump())
            kinds += [k for k in akinds if k not in kinds]
            flags.append("no_text")
        if rec.missing_before:
            flags.append("missing_preceding_turn")
            flags.append(f"missing_turns={rec.missing_before}")
        if i == len(turns) and trailing_missing:
            flags.append("missing_following_turn")
            flags.append(f"missing_following_turns={trailing_missing}")
        if t.quote_lines:
            flags.append("contains_quote")
        for tag in ("edited", "deleted", "forwarded"):
            if getattr(rec, tag):
                flags.append(tag)
        if t.unparsed:
            flags.append("unparsed_line")
        if rec.speaker is None:
            flags.append("speaker_unknown")
        if t.time_problem:
            flags.append("event_time_unparsed")
        elif rec.timestamp is None:
            flags.append("event_time_unknown")
        elif not rec.timestamp.endswith("Z"):
            flags.append("event_time_no_tz")
        messages.append(Message(
            message_id=mid,
            thread_id=rec.thread_id,
            source_id=source_id,
            source_version=_version(source_id, "txt", thread_id, mid, t.raw, scope, default_send,
                                    sorted(file_flags), t.missing_before),
            seq=rec.seq,
            event_time=rec.timestamp,
            ingested_at=ingested_at,
            speaker=rec.speaker,
            text=clean if action is None else "",
            kind=rec.kind,
            send_status=rec.send_status,
            parent_id=rec.parent_id,
            quoted_from=rec.quoted_from,
            access_scope=rec.access_scope,
            redactions=kinds,
            action=action,
            flags=flags,
        ))
    return _result(source_id, messages, issues)


def _apply_tag(t: _Turn, tag: str, lineno: int, issues: list[IngestIssue]) -> None:
    low = tag.lower()
    if tag[:1].isdigit():
        iso, _, problem = parse_time(tag)
        if problem:
            t.time_problem = True
            issues.append(_issue(lineno, "warning", f"{problem}; event time left unknown"))
        else:
            t.event_time = iso
        return
    if low in ("draft", "sent", "edited", "deleted", "forwarded"):
        t.tags.add(low)
        return
    key, sep, val = tag.partition("=")
    key = key.strip().lower().replace("_", "-")
    val = val.strip()
    if sep and key == "seq":
        if val.isdigit():
            t.seq = int(val)
        else:
            issues.append(_issue(lineno, "warning", f"seq={val[:20]!r} is not an integer; ignored"))
        return
    if sep and key == "id" and _SAFE_ID.match(val):
        t.explicit_id = val
        return
    if sep and key in ("reply-to", "re", "parent"):
        t.reply_to = val
        return
    if sep and key in ("quoted-from", "quote-from"):
        t.quoted_from = _norm_speaker(val) or "?"
        return
    issues.append(_issue(lineno, "warning", f"unknown tag [{tag[:30]}] ignored"))


def _kv(s: str, lineno: int, issues: list[IngestIssue]) -> dict:
    try:
        tokens = shlex.split(s)
    except ValueError as exc:
        issues.append(_issue(lineno, "warning", f"could not parse key=value list ({exc})"))
        tokens = s.split()
    out: dict = {}
    for tok in tokens:
        k, sep, v = tok.partition("=")
        if not sep:
            issues.append(_issue(lineno, "warning", f"token {tok[:20]!r} is not key=value; ignored"))
            continue
        out[k.strip().lower()] = v
    return out


# --------------------------------------------------------------------------- .jsonl

_JSONL_FIELDS = frozenset(known_jsonl_fields())


def _parse_jsonl(name: str, text: str, source_id: str, ingested_at: str,
                 issues: list[IngestIssue]) -> IngestResult:
    by_id: dict[str, Message] = {}
    order: list[str] = []
    dupes = 0
    unknown_keys: set[str] = set()

    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            issues.append(_issue(lineno, "error", f"invalid JSON ({exc.msg} at column {exc.colno}); line skipped"))
            continue
        if not isinstance(raw, dict):
            issues.append(_issue(lineno, "error", "record is not a JSON object; line skipped"))
            continue
        unknown_keys.update(k for k in raw if k not in _JSONL_FIELDS)
        msg = _record_to_message(raw, lineno, source_id, ingested_at, issues)
        if msg is None:
            continue
        prev = by_id.get(msg.message_id)
        if prev is not None:
            if prev.source_version == msg.source_version:
                dupes += 1
                continue
            issues.append(_issue(lineno, "warning", f"message_id {msg.message_id!r} repeated with different "
                                                    "content; later record kept as a new version"))
            msg.flags.append("revised_in_delivery")
            order.remove(msg.message_id)
        by_id[msg.message_id] = msg
        order.append(msg.message_id)

    if dupes:
        issues.append(_issue(None, "info", f"{dupes} duplicate record(s) in {name} skipped"))
    if unknown_keys:
        issues.append(_issue(None, "info", "unrecognised fields ignored: " + ", ".join(sorted(unknown_keys))[:300]))
    return _result(source_id, [by_id[i] for i in order], issues, dupes)


def _record_to_message(raw: dict, lineno: int, source_id: str, ingested_at: str,
                       issues: list[IngestIssue]) -> Optional[Message]:
    rec, notes, err = validate_record(raw, lineno)
    if err is not None:
        issues.append(err)
        return None
    issues.extend(_issue(lineno, "warning", w) for w in notes.warnings)
    if isinstance(rec, OutageRecord):
        issues.append(outage_issue(lineno, rec.start, rec.end, rec.reason))
        return None
    assert isinstance(rec, MessageRecord)

    flags: list[str] = []
    action = rec.action.model_dump() if isinstance(rec, ActionRecord) else None
    text = rec.text
    if text is None:
        if rec.kind == "message":
            flags.append("no_text")
        text = ""
    if rec.kind == "action" and not text:
        flags.append("no_text")

    speaker = rec.speaker
    if speaker is None and action is not None:
        speaker = _norm_speaker(action.get("actor")) if isinstance(action.get("actor"), str) else None
    if speaker is None:
        flags.append("speaker_unknown")

    if notes.time_unparsed:
        flags.append("event_time_unparsed")
    elif rec.timestamp is None:
        flags.append("event_time_unknown")
    elif not rec.timestamp.endswith("Z"):
        flags.append("event_time_no_tz")

    if rec.quoted_from:
        flags.append("contains_quote")
    for key in ("edited", "deleted", "forwarded"):
        if getattr(rec, key):
            flags.append(key)
    if rec.case_id:
        flags.append("case_id=" + rec.case_id)
    if rec.missing_before:
        flags += ["missing_preceding_turn", f"missing_turns={rec.missing_before}"]

    # Ids and versions hash the raw record (not the validated model) so they stay identical
    # to earlier deliveries and to databases written before the Pydantic migration.
    canonical = {k: v for k, v in raw.items() if k != "message_id"}
    message_id = rec.message_id or f"{rec.thread_id}-h{stable_hash(source_id, canonical, n=12)}"
    source_version = _version(source_id, "jsonl", message_id, canonical)

    clean, kinds = redact_text(text)
    if action is not None:
        action, akinds = redact_value(action)
        kinds += [k for k in akinds if k not in kinds]

    return Message(
        message_id=message_id, thread_id=rec.thread_id, source_id=source_id,
        source_version=source_version, seq=rec.seq, event_time=rec.timestamp, ingested_at=ingested_at,
        speaker=speaker, text=clean, kind=rec.kind, send_status=rec.send_status, parent_id=rec.parent_id,
        quoted_from=rec.quoted_from, access_scope=rec.access_scope, redactions=kinds, action=action, flags=flags,
    )
