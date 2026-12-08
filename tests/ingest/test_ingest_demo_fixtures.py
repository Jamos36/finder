"""Checks that the demo fixtures match data/demo/SCENARIOS.md at the ingest level."""
import pytest

from app.ingest import assemble_threads, build_windows, coverage_for

from .conftest import DEMO


@pytest.fixture(scope="module")
def world(demo_loaded):
    results, msgs, issues = demo_loaded
    all_msgs = [m for ms in msgs.values() for m in ms]
    threads = {t.thread_id: t for t in assemble_threads(all_msgs)}
    by_id = {m.message_id: m for m in all_msgs}
    return results, msgs, issues, threads, by_id


def test_every_demo_file_listed_and_parses_cleanly(world, demo_manifest):
    results = world[0]
    on_disk = {str(p.relative_to(DEMO)) for p in DEMO.rglob("*") if p.suffix in (".txt", ".jsonl")}
    assert on_disk == {f["path"] for f in demo_manifest["demo_files"]}
    for path, r in results.items():
        bad = [i for i in r.issues if i.severity == "error"]
        assert not bad, (path, bad)
        warnings = [i for i in r.issues if i.severity == "warning"]
        if path == "mail/mail-2026-11-batch1.jsonl":
            assert len(warnings) == 1 and warnings[0].line == 12
            assert r.duplicates_skipped == 1 and len(r.messages) == 10
        else:
            assert not warnings, (path, warnings)
            assert r.duplicates_skipped == 0
    assert len(results["mail/mail-2026-11-batch1-redelivery.jsonl"].messages) == 5
    assert len(results["chat/C-012-crm-migration-long.txt"].messages) == 46


def test_totals(world):
    _, _, _, threads, by_id = world
    assert len(threads) == 22 and len(by_id) == 101
    assert 15 <= len(threads) <= 25


def test_redelivery_identical(world):
    results = world[0]
    a = {(m.message_id, m.source_version) for m in results["mail/mail-2026-11-batch1.jsonl"].messages}
    b = {(m.message_id, m.source_version) for m in results["mail/mail-2026-11-batch1-redelivery.jsonl"].messages}
    assert b <= a and len(b) == 5
    assert "M-101-hb5da72069647" in {mid for mid, _ in b}
    assert "duplicate_records_collapsed" in world[3]["M-101"].flags


def test_refusal_card_fixture(world):
    by_id = world[4]
    assert by_id["C-003-t01"].speaker == "A" and "private inbox" in by_id["C-003-t01"].text
    assert by_id["C-003-t02"].speaker == "B" and by_id["C-003-t02"].text.startswith("I won't")


def test_no_keyword_fixture(world):
    kw = pytest.importorskip("app.scoring.keywords")
    path = kw.KeywordPath()
    for mid in ("C-004-t01", "C-004-t02", "C-004-t03", "A-201-1"):
        assert path.match_text(world[4][mid].text, mid) == [], mid


def test_report_quote_attribution(world):
    m = world[4]["C-005-t01"]
    assert m.speaker == "B" and m.quoted_from == "C" and "> @C: Send me the damn client list" in m.text


def test_missing_turns(world):
    threads = world[3]
    assert threads["C-007"].missing_turns == 1 and threads["M-103"].missing_turns == 1
    m = world[4]["M-103-3"]
    assert m.speaker is None and m.parent_id == "M-103-1"
    ws = build_windows(threads["C-007"])
    assert ws[-1].target_message_id == "C-007-t02" and ws[-1].missing_turns == 1


def test_drafts_and_unknown_send_status(world):
    by_id = world[4]
    assert by_id["C-013-t01"].send_status == "draft" and by_id["C-013-t02"].send_status == "sent"
    k = by_id["K-001-t01"]
    assert k.send_status == "unknown" and "key_derived" in k.flags and k.speaker == "user-17"
    assert by_id["txt-chat-014-room-booking-t02"].speaker is None


def test_long_thread_window(world):
    t = world[3]["C-012"]
    ws = {w.target_message_id: w for w in build_windows(t)}
    w45 = ws["C-012-t45"]
    assert w45.truncated and "C-012-t46" not in w45.message_ids and "C-012-t03" not in w45.message_ids
    assert w45.token_estimate <= 384 and w45.message_ids[-1] == "C-012-t45"
    assert len(ws) == 46


def test_restricted_scope(world):
    assert world[3]["H-001"].access_scope == "restricted-hr"
    assert all(t.access_scope == "general" for tid, t in world[3].items() if tid != "H-001")


def test_actions(world):
    by_id = world[4]
    a = by_id["A-201-1"]
    assert a.kind == "action" and a.text == "" and a.action["destination"] == "external:anyone-with-link"
    g = by_id["M-101-hb5da72069647"]
    assert g.kind == "action" and g.action["actor"] == "user-22" and g.parent_id == "M-101-2"
    assert "action_only" in world[3]["A-201"].flags


def test_redactions(world):
    by_id = world[4]
    assert by_id["C-011-t02"].redactions == ["password"] and "Wint3r" not in by_id["C-011-t02"].text
    assert by_id["C-011-t03"].redactions == ["api_key"]
    assert by_id["C-011-t04"].redactions == ["credit_card"]
    assert by_id["C-010-t01"].redactions == [] and "passwords" in by_id["C-010-t01"].text
    others = [m for m in by_id.values() if m.redactions and m.thread_id != "C-011"]
    assert others == []


def test_coverage_statuses(world):
    _, msgs, issues, _, _ = world
    got = {sid: coverage_for(sid, msgs[sid], issues[sid]) for sid in msgs}
    assert {k: v.status for k, v in got.items()} == {
        "demo-chat": "degraded", "demo-hr-cases": "ok", "demo-endpoint-capture": "ok",
        "demo-mail": "outage", "demo-sharing-audit": "ok"}
    chat = got["demo-chat"]
    assert [(g["start"], g["end"]) for g in chat.gaps] == [("2026-11-13T10:06:00Z", "2026-11-19T09:00:00Z")]
    mail = got["demo-mail"]
    assert mail.gaps[0]["type"] == "reported_outage" and mail.gaps[0]["end"] is None
    assert mail.observed_count == 10
