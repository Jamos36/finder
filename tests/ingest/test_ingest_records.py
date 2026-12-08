"""Pydantic record models: validation messages, shared txt/jsonl path, coverage register model."""
import json

import pytest
from pydantic import BaseModel

from app.ingest import SourcesManifest, coverage_for, load_manifest, parse_upload
from app.ingest.records import (ActionRecord, MessageRecord, OutageRecord, known_jsonl_fields,
                                validate_record)

from .conftest import DEMO

BASE = {"message_id": "m1", "thread_id": "T", "author": "A", "text": "hi",
        "timestamp": "2026-11-16T14:02:00Z", "seq": 1, "send_status": "sent"}


def _jsonl(records):
    lines = [r if isinstance(r, str) else json.dumps(r) for r in records]
    return parse_upload("x.jsonl", ("\n".join(lines) + "\n").encode(), "src")


def _issues(r, severity):
    return [(i.line, i.message) for i in r.issues if i.severity == severity]


def test_discriminated_union_on_kind():
    rec, notes, err = validate_record(dict(BASE), 1)
    assert isinstance(rec, MessageRecord) and not isinstance(rec, ActionRecord) and err is None
    rec, _, _ = validate_record({"thread_id": "T", "kind": "action", "action": {"type": "share"}}, 1)
    assert isinstance(rec, ActionRecord) and rec.action.type == "share"
    rec, _, _ = validate_record({"kind": "outage", "start": "2026-11-26T18:00:00Z"}, 1)
    assert isinstance(rec, OutageRecord) and rec.end is None
    rec, _, _ = validate_record({"thread_id": "T", "text": "x"}, 1)  # kind defaults to message
    assert isinstance(rec, MessageRecord) and rec.kind == "message"


def test_aliases():
    rec, _, _ = validate_record({"thread_id": "T", "speaker": "S", "author": "A", "event_time": "2026-11-16T14:02:00Z",
                                 "scope": "Restricted-HR"}, 1)
    assert rec.speaker == "S" and rec.timestamp == "2026-11-16T14:02:00Z" and rec.access_scope == "restricted-hr"
    rec, _, _ = validate_record({"thread_id": "T", "author": "A"}, 1)
    assert rec.speaker == "A"


def test_hard_errors_have_friendly_messages():
    r = _jsonl([
        "{not json",
        "[1, 2]",
        {"text": "no thread"},
        {"thread_id": "bad id!", "text": "x"},
        dict(BASE, kind="weird"),
        dict(BASE, kind=None),
        {"thread_id": "T", "kind": "action"},
        {"thread_id": "T", "kind": "action", "action": "share"},
        {"thread_id": "T", "kind": "action", "action": {"type": ""}},
        {"kind": "action", "action": {"type": "x"}},       # thread_id reported before action
    ])
    assert _issues(r, "error") == [
        (1, "invalid JSON (Expecting property name enclosed in double quotes at column 2); line skipped"),
        (2, "record is not a JSON object; line skipped"),
        (3, "missing or invalid thread_id; line skipped"),
        (4, "missing or invalid thread_id; line skipped"),
        (5, "kind 'weird' not one of message|action|outage; line skipped"),
        (6, "kind 'None' not one of message|action|outage; line skipped"),
        (7, "action record needs an 'action' object with a type; line skipped"),
        (8, "action record needs an 'action' object with a type; line skipped"),
        (9, "action record needs an 'action' object with a type; line skipped"),
        (10, "missing or invalid thread_id; line skipped"),
    ]
    assert r.messages == []
    assert _issues(r, "warning") == []  # soft warnings of skipped lines are discarded


def test_soft_warnings_keep_the_record():
    r = _jsonl([
        dict(BASE, message_id="a", text={"k": 1}, author=["x"], timestamp="yesterday", seq="7",
             send_status="delivered", access_scope=5, parent_id=["p"], edited="yes", case_id=True,
             missing_before=-1),
        dict(BASE, message_id="bad id!"),
        dict(BASE, message_id="c", text=None),
        dict(BASE, message_id="d", text=None, deleted=True),
    ])
    assert len(r.messages) == 4
    assert _issues(r, "warning") == [
        (1, "text is not a string; converted"),
        (1, "speaker is not a string; treated as unknown"),
        (1, "unparseable timestamp 'yesterday'; event time left unknown"),
        (1, "seq is not a non-negative integer; ignored"),
        (1, "send_status 'delivered' invalid; using 'unknown'"),
        (1, "access_scope is not a string; using 'restricted-unknown'"),
        (1, "parent_id is not a string; ignored"),
        (1, "edited should be true/false; ignored"),
        (1, "case_id is not a string; ignored"),
        (1, "missing_before should be a positive integer; ignored"),
        (2, "message_id has unsafe characters; replaced by a content hash"),
        (3, "message has no text; stored with empty text"),
    ]
    a = r.messages[0]
    assert a.text == '{"k": 1}' and a.speaker is None and a.event_time is None and a.seq is None
    assert a.send_status == "unknown" and a.access_scope == "restricted-unknown" and a.parent_id is None
    assert "event_time_unparsed" in a.flags and "edited" not in a.flags
    assert r.messages[1].message_id.startswith("T-h")
    assert "no_text" in r.messages[2].flags and "deleted" in r.messages[3].flags


def test_outage_record_messages():
    r = _jsonl([{"kind": "outage", "start": "nope", "end": 5, "reason": "x" * 500}])
    w = _issues(r, "warning")
    assert w[0] == (1, "outage record has an unparseable start/end")
    assert w[1][1].startswith("source outage declared start=unknown end=ongoing reason=xxx")
    assert len(w[1][1]) < 300


@pytest.mark.parametrize("field", ["kind", "timestamp", "send_status", "seq", "thread_id", "message_id"])
def test_messages_never_echo_long_input(field):
    secret = "Z" * 50 + "LONGVALUE" + "Z" * 5000
    r = _jsonl([dict(BASE, **{field: secret})])
    for i in r.issues:
        assert "LONGVALUE" not in i.message and len(i.message) < 200, i.message


def test_known_fields_unchanged():
    assert known_jsonl_fields() == {
        "message_id", "thread_id", "speaker", "author", "text", "timestamp", "event_time", "seq",
        "parent_id", "send_status", "kind", "action", "access_scope", "scope", "quoted_from",
        "edited", "deleted", "forwarded", "case_id", "missing_before", "start", "end", "reason"}
    r = _jsonl([dict(BASE, zzz=1)])
    assert _issues(r, "info") == [(None, "unrecognised fields ignored: zzz")]


def test_txt_and_jsonl_share_validation():
    txt = parse_upload("t.txt", b"# thread: T\n# scope: Restricted-HR\n[seq=1] [2026-11-16T15:02:00+01:00] [edited] A: hi\n",
                       "src").messages[0]
    js = _jsonl([{"message_id": "T-t01", "thread_id": "T", "seq": 1, "timestamp": "2026-11-16T15:02:00+01:00",
                  "author": "A", "text": "hi", "edited": True, "access_scope": "Restricted-HR"}]).messages[0]
    for f in ("message_id", "thread_id", "seq", "event_time", "speaker", "text", "access_scope", "kind"):
        assert getattr(txt, f) == getattr(js, f), f


def test_no_positional_schema_construction(monkeypatch, demo_manifest):
    """The transitional positional bridge in app.schemas will be removed; ingest must not need it."""
    from app import schemas
    from app.ingest import assemble_threads, build_windows

    def strict_init(self, *args, **kwargs):
        assert not args, f"positional construction of {type(self).__name__}"
        BaseModel.__init__(self, **kwargs)

    monkeypatch.setattr(schemas.Schema, "__init__", strict_init)
    msgs, issues = {}, {}
    for f in demo_manifest["demo_files"]:
        p = DEMO / f["path"]
        r = parse_upload(p.name, p.read_bytes(), f["source_id"])
        msgs.setdefault(f["source_id"], []).extend(r.messages)
        issues.setdefault(f["source_id"], []).extend(r.issues)
    _jsonl(["{bad", {"kind": "outage"}, dict(BASE, seq="x")])
    parse_upload("x.pdf", b"", "s")
    for sid, ms in msgs.items():
        for t in assemble_threads(ms):
            build_windows(t)
        coverage_for(sid, ms, issues[sid])


# --------------------------------------------------------------------------- coverage register model

def test_demo_manifest_loads_through_model():
    man = load_manifest(DEMO / "sources.json")
    assert isinstance(man, SourcesManifest)
    assert man.sources["demo-chat"].expected_cadence_hours == 72
    assert isinstance(man.sources["demo-chat"].expected_cadence_hours, int)
    assert man.demo_files[0].path == "chat/C-001-lunch.txt" and man.demo_files[0].source_id == "demo-chat"
    assert man.sources["demo-sharing-audit"].outages[0].reason.startswith("audit API throttled")
    assert load_manifest() == man  # default path


def test_manifest_lenient():
    man = SourcesManifest.model_validate({"sources": {
        "ok": {"owner": "o", "expected_cadence_hours": 0, "outages": ["junk", {"start": "2026-11-01T00:00:00Z"}]},
        "bad": {"known_omissions": "not a list"},
        "notdict": 5}})
    assert man.sources["ok"].expected_cadence_hours is None and len(man.sources["ok"].outages) == 1
    assert "bad" not in man.sources and "notdict" not in man.sources
    unknown = man.source("bad")
    assert not unknown.registered and "not in coverage register" in unknown.known_omissions[0]
    assert load_manifest("/nonexistent.json").sources == {}
    assert load_manifest({"sources": []}).sources == {}
    ev = coverage_for("x", [], [], manifest=man)
    assert ev.status == "ok"
