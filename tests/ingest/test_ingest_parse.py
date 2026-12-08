import json

from app.ingest import parse_upload


def _txt(s: str, name="x.txt", source="src"):
    return parse_upload(name, s.encode("utf-8"), source)


def _jsonl(records, name="x.jsonl", source="src"):
    lines = [r if isinstance(r, str) else json.dumps(r) for r in records]
    return parse_upload(name, ("\n".join(lines) + "\n").encode("utf-8"), source)


# ----------------------------------------------------------------------------- txt

def test_txt_headers_turns_and_ids():
    r = _txt("# thread: T-12\n# scope: Restricted-HR\n# source: chat-export\n# send_status: sent\n"
             "[2026-11-03T09:14:00Z] A: hello\nB: no time\n?: who am I\n")
    assert [m.message_id for m in r.messages] == ["T-12-t01", "T-12-t02", "T-12-t03"]
    a, b, q = r.messages
    assert a.thread_id == "T-12" and a.access_scope == "restricted-hr"
    assert a.event_time == "2026-11-03T09:14:00Z" and a.speaker == "A" and a.text == "hello"
    assert a.send_status == "sent" and "source_kind=chat-export" in a.flags
    assert b.event_time is None and "event_time_unknown" in b.flags
    assert q.speaker is None and "speaker_unknown" in q.flags
    assert a.ingested_at and a.ingested_at != a.event_time
    assert not [i for i in r.issues if i.severity != "info"]


def test_txt_defaults_never_invent():
    r = _txt("A: hi\n", name="My Chat (1).txt")
    m = r.messages[0]
    assert m.thread_id == "txt-My-Chat-1"
    assert m.send_status == "unknown" and m.event_time is None and m.seq is None
    assert m.access_scope == "general"


def test_txt_timezone_normalisation_and_naive():
    r = _txt("[2026-11-03T10:14:00+01:00] A: x\n[2026-11-03T09:15:00] B: y\n[2026-13-40T99] C: z\n")
    a, b, c = r.messages
    assert a.event_time == "2026-11-03T09:14:00Z"
    assert b.event_time == "2026-11-03T09:15:00" and "event_time_no_tz" in b.flags
    assert c.event_time is None and "event_time_unparsed" in c.flags
    assert any(i.severity == "warning" and i.line == 3 for i in r.issues)


def test_txt_draft_sent_edit_delete_forward_tags():
    r = _txt("# send_status: sent\n[draft] A: d\n[edited] A: e\n[deleted] A: x\n[forwarded] [sent] B: f\n")
    d, e, x, f = r.messages
    assert d.send_status == "draft" and e.send_status == "sent"
    assert "edited" in e.flags and "deleted" in x.flags and "forwarded" in f.flags
    assert d.message_id != e.message_id  # distinct records


def test_txt_missing_markers():
    r = _txt("A: one\n[missing turn]\nA: two\n[missing turns: 3]\nA: three\n[missing turn]\n")
    one, two, three = r.messages
    assert "missing_preceding_turn" not in one.flags
    assert "missing_preceding_turn" in two.flags and "missing_turns=1" in two.flags
    assert "missing_turns=3" in three.flags
    assert "missing_following_turn" in three.flags


def test_txt_quotes_keep_boundaries_and_authorship():
    r = _txt("[2026-11-06T13:05:00Z] B: For the record:\n> @C: send it to my account\n> now\n"
             "  continued by B\nM: ok\n")
    b, m = r.messages
    assert b.speaker == "B"  # the quoting person, never C
    assert b.quoted_from == "C" and "contains_quote" in b.flags
    assert b.text == "For the record:\n> @C: send it to my account\n> now\ncontinued by B"
    assert m.quoted_from is None


def test_txt_reply_to_seq_id_tags():
    r = _txt("[seq=4] [id=X-1] A: first\n[seq=5] [reply-to=1] B: reply\n[reply-to=Z-9] C: ext\n[bogus] D: t\n")
    a, b, c, d = r.messages
    assert a.message_id == "X-1" and a.seq == 4
    assert b.parent_id == "X-1" and b.seq == 5 and b.speaker == "B"
    assert c.parent_id == "Z-9"
    assert any("unknown tag" in i.message for i in r.issues)


def test_txt_action_and_outage_lines():
    r = _txt('# thread: A-1\n[2026-11-21T22:40:00Z] !action type=sharing_permission_granted actor=user-17 '
             'object="drive://f/payroll.xlsx" destination="external:anyone-with-link" permission=view\n'
             '!outage start=2026-11-26T18:00:00Z end= reason="job stopped"\n'
             '!action actor=x\n')
    assert len(r.messages) == 1
    a = r.messages[0]
    assert a.kind == "action" and a.text == "" and a.speaker == "user-17"
    assert a.action == {"type": "sharing_permission_granted", "actor": "user-17",
                        "object": "drive://f/payroll.xlsx", "destination": "external:anyone-with-link",
                        "permission": "view"}
    assert "no_text" in a.flags and a.send_status == "unknown"
    assert any(i.message.startswith("source outage declared start=2026-11-26T18:00:00Z end=ongoing")
               for i in r.issues)
    assert any(i.severity == "error" and "type=" in i.message for i in r.issues)


def test_txt_unparsed_line_kept_with_unknown_speaker():
    r = _txt("A: hi\nthis line has no speaker\n")
    assert r.messages[1].speaker is None and "unparsed_line" in r.messages[1].flags
    assert any(i.severity == "warning" and i.line == 2 for i in r.issues)


def test_txt_key_derived_capture():
    r = _txt("# capture: key-derived\n# send_status: sent\nuser-17: typed text\n")
    m = r.messages[0]
    assert m.send_status == "unknown" and "key_derived" in m.flags


def test_txt_redaction_applied():
    r = _txt("A: password: Tr0ub4dor&3\n")
    assert "Tr0ub4dor" not in r.messages[0].text and r.messages[0].redactions == ["password"]


def test_txt_redelivery_identical_ids_and_versions():
    s = "# thread: T-1\n[2026-11-03T09:14:00Z] A: hi\nB: yo\n"
    r1, r2 = _txt(s), _txt(s, name="renamed.txt")
    assert [(m.message_id, m.source_version) for m in r1.messages] == \
           [(m.message_id, m.source_version) for m in r2.messages]
    r3 = _txt(s.replace("yo", "yo!"))
    assert r3.messages[1].message_id == r1.messages[1].message_id
    assert r3.messages[1].source_version != r1.messages[1].source_version
    assert r3.messages[0].source_version == r1.messages[0].source_version


def test_identical_text_turns_get_unique_versions():
    r = _txt("A: ok\nA: ok\n")
    assert r.messages[0].source_version != r.messages[1].source_version


def test_bad_inputs_do_not_raise():
    assert parse_upload("x.pdf", b"%PDF", "s").issues[0].severity == "error"
    r = parse_upload("x.txt", b"A: caf\xe9\n", "s")
    assert r.messages and any(i.severity == "error" for i in r.issues)
    assert parse_upload("x.txt", b"", "s").messages == []
    r = parse_upload("x.txt", "﻿A: bom\n".encode("utf-8"), "s")
    assert r.messages[0].speaker == "A"


# ----------------------------------------------------------------------------- jsonl

BASE = {"message_id": "m1", "thread_id": "T", "author": "A", "text": "hi",
        "timestamp": "2026-11-16T14:02:00Z", "seq": 1, "send_status": "sent"}


def test_jsonl_fields():
    rec = dict(BASE, parent_id="m0", quoted_from="m0", edited=True, deleted=False, forwarded=True,
               access_scope="Restricted-HR", case_id="K-1", missing_before=2)
    m = _jsonl([rec]).messages[0]
    assert (m.message_id, m.thread_id, m.speaker, m.seq, m.send_status) == ("m1", "T", "A", 1, "sent")
    assert m.parent_id == "m0" and m.quoted_from == "m0" and m.access_scope == "restricted-hr"
    for f in ("edited", "forwarded", "contains_quote", "case_id=K-1", "missing_preceding_turn", "missing_turns=2"):
        assert f in m.flags
    assert "deleted" not in m.flags


def test_jsonl_unknowns_explicit():
    rec = {"thread_id": "T", "text": "x", "speaker": None}
    m = _jsonl([rec]).messages[0]
    assert m.speaker is None and m.event_time is None and m.send_status == "unknown" and m.seq is None
    assert m.message_id.startswith("T-h")


def test_jsonl_reply_does_not_inherit_author():
    r = _jsonl([BASE, {"message_id": "m2", "thread_id": "T", "author": None, "parent_id": "m1", "text": "ok"}])
    assert r.messages[1].speaker is None and r.messages[1].parent_id == "m1"


def test_jsonl_bad_lines_reported_not_fatal():
    r = _jsonl([
        "{not json",
        "[1, 2]",
        {"text": "no thread"},
        dict(BASE, message_id="k", kind="weird"),
        {"thread_id": "T", "kind": "action"},
        dict(BASE, message_id="m3", seq="7", send_status="delivered", timestamp="yesterday"),
        BASE,
    ])
    assert [m.message_id for m in r.messages] == ["m3", "m1"]
    m3 = r.messages[0]
    assert m3.seq is None and m3.send_status == "unknown" and m3.event_time is None
    errors = [i for i in r.issues if i.severity == "error"]
    assert [i.line for i in errors] == [1, 2, 3, 4, 5]


def test_jsonl_action_record():
    rec = {"thread_id": "A", "kind": "action", "timestamp": "2026-11-21T22:40:00Z",
           "action": {"type": "sharing_permission_granted", "actor": "user-17", "object": "drive://x",
                      "destination": "external:anyone-with-link", "extra": 1}}
    m = _jsonl([rec]).messages[0]
    assert m.kind == "action" and m.text == "" and m.speaker == "user-17" and "no_text" in m.flags
    assert m.action["destination"] == "external:anyone-with-link" and m.action["extra"] == 1
    assert m.send_status == "unknown"


def test_jsonl_duplicates_and_revisions():
    r = _jsonl([BASE, BASE, dict(BASE, text="hi (edited)"), BASE])
    # BASE, dup(skip), revised (replaces), BASE again (differs from current -> replaces again)
    assert r.duplicates_skipped == 1
    assert len(r.messages) == 1 and r.messages[0].text == "hi"
    assert "revised_in_delivery" in r.messages[0].flags


def test_jsonl_hashed_ids_stable_across_files_and_sources_scoped():
    rec = {"thread_id": "T", "text": "x", "seq": 3}
    a = _jsonl([rec]).messages[0]
    b = _jsonl([rec], name="other.jsonl").messages[0]
    c = _jsonl([rec], source="other-source").messages[0]
    assert (a.message_id, a.source_version) == (b.message_id, b.source_version)
    assert a.source_version != c.source_version


def test_jsonl_redacts_text_and_action():
    rec = {"thread_id": "T", "kind": "action", "text": "token: abcdefgh12345678",
           "action": {"type": "share", "object": "https://u:pa55w0rd@files.example/x"}}
    m = _jsonl([rec]).messages[0]
    assert "abcdefgh12345678" not in m.text and "pa55w0rd" not in json.dumps(m.action)
    assert set(m.redactions) == {"token", "password"}


def test_jsonl_outage_record():
    r = _jsonl([{"kind": "outage", "start": "2026-11-26T18:00:00Z", "end": None, "reason": "gw"}])
    assert r.messages == []
    assert r.issues[0].message == "source outage declared start=2026-11-26T18:00:00Z end=ongoing reason=gw"
