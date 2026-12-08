from __future__ import annotations

import sqlite3
import sys

import pytest

import fakes
from conftest import T1, T2, T3, T4, case_for, jsonl, upload

H = {"X-Analyst": "analyst1"}


def post(client, path, body, analyst="analyst1"):
    return client.post(path, json=body, headers={"X-Analyst": analyst})


# --------------------------------------------------------------------------- pipeline

def test_ingest_creates_grouped_cases_with_three_paths(client):
    r = upload(client, T1 + T2 + T3)
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["messages_new"] == 4 and s["cases_created"] == 2

    q = client.get("/api/queue", headers=H).json()
    assert [c["thread_id"] for c in q] == ["t3", "t1"]  # severe action record ranks first
    action_case, text_case = q
    # Click-only event: opens a case with zero text, severity independent of score.
    assert action_case["trigger_paths"] == ["action_record"]
    assert action_case["severity"] == "severe" and action_case["priority"] == "P1"
    assert "no_text_captured" in action_case["completeness_issues"]
    # Duplicate keyword hits across overlapping windows + model alerts -> ONE case.
    assert set(text_case["trigger_paths"]) == {"keyword", "model"}
    assert text_case["alert_count"] >= 2
    assert len(set(text_case["alert_ids"])) == text_case["alert_count"]
    assert text_case["score"] == 0.9 and text_case["severity"] == "none"
    assert case_for(client, "t2") is None  # routine thread with no hits opens nothing


def test_duplicate_delivery_reproduces_same_case(client):
    upload(client, T1)
    first = case_for(client, "t1")
    r = upload(client, T1).json()
    assert r["duplicates_skipped"] == 2 and r["messages_new"] == 0 and r["cases_created"] == 0
    again = case_for(client, "t1")
    assert again["case_id"] == first["case_id"]
    assert again["version"] == first["version"]
    assert again["alert_ids"] == first["alert_ids"]


def test_case_ids_are_deterministic_across_reset(client):
    upload(client, T1)
    cid = case_for(client, "t1")["case_id"]
    assert post(client, "/api/reset", {}).status_code == 200
    assert client.get("/api/queue", headers=H).json() == []
    upload(client, T1)
    assert case_for(client, "t1")["case_id"] == cid


def test_late_evidence_versions_and_reopens_resolved_case(client):
    upload(client, T1)
    c = case_for(client, "t1")
    d = post(client, f"/api/cases/{c['case_id']}/disposition",
             {"version": c["version"], "decision": "no_issue", "rationale": "refused"}).json()
    assert d["status"] == "resolved"

    late = {"message_id": "m9", "thread_id": "t1", "seq": 3, "event_time": "2026-11-01T09:05:00Z",
            "speaker": "A", "text": "Fine, export it yourself then."}
    upload(client, [late])
    c2 = client.get(f"/api/cases/{c['case_id']}", headers=H).json()
    assert c2["version"] == d["version"] + 1
    assert c2["status"] == "reopened"
    last = c2["history"][-1]
    assert last["action"] == "late_evidence" and last["actor"] == "system"
    assert last["payload"]["auto_reopened"] is True
    assert last["payload"]["previous_disposition"]["decision"] == "no_issue"
    assert last["payload"]["new_alert_ids"]  # new keyword hit on 'export'
    # Member alerts record the version they joined in.
    assert {a["added_in_version"] for a in c2["member_alerts"]} == {1, c2["version"]}


def test_llm_failure_never_drops_case(env, monkeypatch):
    monkeypatch.setitem(sys.modules, "app.llm", fakes.make_llm(fail=True))
    client = env()
    upload(client, T1)
    c = client.get(f"/api/cases/{case_for(client, 't1')['case_id']}", headers=H).json()
    assert c["card"]["llm_status"] == "unavailable"
    assert c["card"]["generator"] == "backend-fallback-v1"
    assert c["card"]["evidence"] and all(e["verified"] for e in c["card"]["evidence"])


def test_model_failure_does_not_block_other_paths(client):
    fakes.ModelScorer.fail = True
    r = upload(client, T1 + T3).json()
    assert r["cases_created"] == 2
    assert set(case_for(client, "t1")["trigger_paths"]) == {"keyword"}


def test_evidence_spans_resolve_to_source_version(client):
    upload(client, T1)
    c = client.get(f"/api/cases/{case_for(client, 't1')['case_id']}", headers=H).json()
    ev = c["card"]["evidence"][0]
    assert ev["verified"] is True and ev["source_version"]


# --------------------------------------------------------------------------- workflow

def test_workflow_happy_path_and_history(client):
    upload(client, T1)
    cid = case_for(client, "t1")["case_id"]
    v = 1
    for path, body, status in [
        ("assign", {}, "assigned"),
        ("request-context", {"question": "Was the roster restricted?"}, "pending_context"),
        ("escalate", {"note": "need senior"}, "pending_adjudication"),
        ("disposition", {"decision": "escalate", "rationale": "clear request"}, "resolved"),
        ("reopen", {"reason": "new facts"}, "reopened"),
        ("assign", {}, "assigned"),
    ]:
        r = post(client, f"/api/cases/{cid}/{path}", {"version": v, **body})
        assert r.status_code == 200, (path, r.text)
        assert r.json()["status"] == status
        assert r.json()["version"] == v + 1
        v += 1
    d = client.get(f"/api/cases/{cid}", headers=H).json()
    assert [h["action"] for h in d["history"]] == [
        "created", "assign", "request_context", "escalate", "disposition", "reopen", "assign"]
    assert all(h["to_version"] == (h["from_version"] or 0) + 1 for h in d["history"])
    assert d["disposition"] is None  # cleared on reopen, kept in history
    assert d["assignee"] == "analyst1"


def test_version_conflict_returns_409(client):
    upload(client, T1)
    cid = case_for(client, "t1")["case_id"]
    assert post(client, f"/api/cases/{cid}/assign", {"version": 1}).status_code == 200
    r = post(client, f"/api/cases/{cid}/assign", {"version": 1}, analyst="analyst2")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "version_conflict"


def test_illegal_transitions_and_validation(client):
    upload(client, T1)
    cid = case_for(client, "t1")["case_id"]
    r = post(client, f"/api/cases/{cid}/reopen", {"version": 1, "reason": "x"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_transition"
    r = post(client, f"/api/cases/{cid}/disposition", {"version": 1, "decision": "guilty", "rationale": "x"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "validation_error"
    assert "guilty" not in r.text  # input not echoed
    r = post(client, f"/api/cases/{cid}/disposition", {"version": 1, "decision": "no_issue", "rationale": "ok"})
    assert r.json()["status"] == "resolved" and r.json()["assignee"] == "analyst1"
    r = post(client, f"/api/cases/{cid}/disposition", {"version": 2, "decision": "no_issue", "rationale": "ok"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_transition"
    assert client.get("/api/cases/C-nope", headers=H).status_code == 404


def test_correct_actor_and_reject_interpretation(client):
    upload(client, T1)
    c = client.get(f"/api/cases/{case_for(client, 't1')['case_id']}", headers=H).json()
    cid = c["case_id"]
    r = post(client, f"/api/cases/{cid}/correct-actor",
             {"version": 1, "message_id": "m1", "corrected_speaker": "Z", "note": "shared account"})
    assert r.status_code == 200
    m1 = next(m for m in r.json()["excerpt"] if m["message_id"] == "m1")
    assert (m1["speaker"], m1["original_speaker"], m1["corrected_by"], m1["turn"]) == ("Z", "A", "analyst1", 1)
    thread = client.get(f"/api/cases/{cid}/thread", headers=H).json()
    assert thread["messages"][0]["original_speaker"] == "A"
    # The stored source record is untouched.
    from app import db, repository as repo
    with db.connection() as conn:
        assert repo.current_messages(conn, ["t1"])[0].speaker == "A"
    ev_id = c["card"]["evidence"][0]["evidence_id"]
    r = post(client, f"/api/cases/{cid}/reject-interpretation",
             {"version": 2, "evidence_id": ev_id, "note": "quote exact, inference wrong"})
    assert r.status_code == 200
    d = client.get(f"/api/cases/{cid}", headers=H).json()  # persists across reloads
    assert d["rejected_evidence"][0] == {**d["rejected_evidence"][0], "evidence_id": ev_id, "by": "analyst1"}
    span = d["card"]["evidence"][0]
    assert span["rejected"] is True and span["rejection_note"] == "quote exact, inference wrong"
    r = post(client, f"/api/cases/{cid}/correct-actor",
             {"version": 3, "message_id": "elsewhere", "corrected_speaker": "Z"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "unknown_message"


def test_label_separate_from_disposition_and_train(client):
    upload(client, T1)
    cid = case_for(client, "t1")["case_id"]
    r = post(client, f"/api/cases/{cid}/label", {
        "version": 1, "routing_target": "needs_review", "target_speaker": "A",
        "supporting_message_ids": ["m1"], "contrary_message_ids": ["m2"], "missing_fact": "restricted?"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["disposition"] is None and d["status"] == "new" and d["version"] == 2
    assert d["labels"][0]["routing_target"] == "needs_review"
    assert d["labels"][0]["contrary_ids"] == ["m2"] and d["labels"][0]["case_version"] == 1
    bad = post(client, f"/api/cases/{cid}/label",
               {"version": 2, "routing_target": "routine", "supporting_message_ids": ["x"]})
    assert bad.status_code == 400

    rep = post(client, "/api/model/train", {})
    assert rep.status_code == 200 and rep.json()["model_version"] == "fake-2"
    assert len(fakes.ModelScorer.trained) == 1
    ex = fakes.ModelScorer.trained[0]
    assert ex.label == "needs_review" and ex.source == "analyst" and "roster" in ex.text
    assert client.get("/api/model", headers=H).json()["last_train_report"]["model_version"] == "fake-2"


# --------------------------------------------------------------------------- access

def test_restricted_thread_blocked_and_audited(env):
    client = env(ANALYST_SCOPES='{"senior": ["general", "restricted-hr"]}')
    upload(client, T4)
    c = case_for(client, "t4")
    assert c["access_scope"] == "restricted-hr" and c["thread_restricted"] is True
    assert case_for(client, "t4", analyst="senior")["thread_restricted"] is False
    r = client.get(f"/api/cases/{c['case_id']}/thread", headers=H)
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "thread_forbidden" and r.json()["error"]["scope"] == "restricted-hr"
    # The reviewed window remains available as the approved review context.
    d = client.get(f"/api/cases/{c['case_id']}", headers=H).json()
    assert d["excerpt"][0]["text"] == "Please export the HR roster" and d["access_note"]
    # Judgement actions need scope; escalation does not.
    r = post(client, f"/api/cases/{c['case_id']}/disposition",
             {"version": 1, "decision": "no_issue", "rationale": "x"})
    assert r.status_code == 403 and r.json()["error"]["scope"] == "restricted-hr"
    assert post(client, f"/api/cases/{c['case_id']}/escalate", {"version": 1}).status_code == 200

    ok = client.get(f"/api/cases/{c['case_id']}/thread", headers={"X-Analyst": "senior"})
    assert ok.status_code == 200 and ok.json()["messages"][0]["text"] == "Please export the HR roster"
    assert client.get("/api/me", headers={"X-Analyst": "senior"}).json()["scopes"] == ["general", "restricted-hr"]
    names = {a["analyst"] for a in client.get("/api/analysts", headers=H).json()}
    assert {"analyst1", "senior"} <= names

    from app import db
    with db.connection() as conn:
        rows = [dict(r) for r in conn.execute("SELECT analyst, allowed, reason FROM access_audit ORDER BY id")]
    assert {"analyst": "analyst1", "allowed": 0, "reason": "thread_view_denied_scope"} in rows
    assert {"analyst": "analyst1", "allowed": 0, "reason": "disposition_denied_scope"} in rows
    assert {"analyst": "senior", "allowed": 1, "reason": "thread_view"} in rows


def test_conflict_body_and_pending_transitions(client):
    upload(client, T1)
    cid = case_for(client, "t1")["case_id"]
    assert case_for(client, "t1")["unread"] is True
    d = post(client, f"/api/cases/{cid}/escalate", {"version": 1, "note": "n"}).json()
    r = post(client, f"/api/cases/{cid}/assign", {"version": 1}, analyst="analyst2")
    err = r.json()["error"]
    assert r.status_code == 409 and err["current_version"] == 2 and err["updated_by"] == "analyst1"
    # From pending_adjudication: request-context, escalate again, assign (take over), disposition.
    d = post(client, f"/api/cases/{cid}/request-context", {"version": 2, "question": "q"}).json()
    assert d["status"] == "pending_context"
    d = post(client, f"/api/cases/{cid}/request-context", {"version": 3, "question": "q2"}).json()
    assert d["status"] == "pending_context"
    d = post(client, f"/api/cases/{cid}/escalate", {"version": 4}).json()
    d = post(client, f"/api/cases/{cid}/assign", {"version": 5}, analyst="analyst2").json()
    assert d["assignee"] == "analyst2" and d["status"] == "pending_adjudication"
    d = post(client, f"/api/cases/{cid}/disposition",
             {"version": 6, "decision": "insufficient_evidence", "rationale": "r"}, analyst="analyst2").json()
    assert d["status"] == "resolved" and d["disposition"]["by"] == "analyst2" and d["version"] == 7
    assert d["history"][-1]["note"] == "r" and d["history"][-1]["version"] == 7
    assert case_for(client, "t1")["unread"] is False  # acted on


def test_unread_cleared_by_view(client):
    upload(client, T1)
    c = case_for(client, "t1")
    assert c["unread"] is True
    assert client.get(f"/api/cases/{c['case_id']}", headers=H).json()["unread"] is False
    assert case_for(client, "t1")["unread"] is False


def test_invalid_analyst_header(client):
    r = client.get("/api/me", headers={"X-Analyst": "<script>"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_analyst"
    assert client.get("/api/me").json() == {"analyst": "analyst1", "scopes": ["general"]}


def test_history_and_decisions_are_append_only(client):
    upload(client, T1)
    from app import db
    with db.connection() as conn:
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute("UPDATE case_history SET actor='x'")
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute("DELETE FROM model_decisions")


# --------------------------------------------------------------------------- misc endpoints

def test_ingest_validation(client):
    assert upload(client, T1, source_id="../etc").json()["error"]["code"] == "invalid_source_id"
    r = upload(client, T1, name="evil.exe")
    assert r.status_code == 400 and r.json()["error"]["code"] == "unsupported_file"
    r = client.post("/api/ingest", data={"source_id": "mail"}, headers=H)
    assert r.json()["error"]["code"] == "no_files"
    # `files[]` field name is accepted too.
    r = client.post("/api/ingest", files=[("files[]", ("a.jsonl", jsonl(*T2), "text/plain"))],
                    data={"source_id": "mail"}, headers=H)
    assert r.status_code == 200 and r.json()["messages_new"] == 1


def test_bad_lines_mark_source_degraded(client):
    upload(client, jsonl(*T1) + b"{not json\n")
    src = client.get("/api/sources", headers=H).json()[0]
    assert src["source_id"] == "mail" and src["status"] == "degraded" and src["message_count"] == 2
    assert "source_coverage_gap" in case_for(client, "t1")["completeness_issues"]


def test_info_endpoints(client):
    upload(client, T1 + T3)
    h = client.get("/api/health").json()
    assert h["status"] == "ok" and h["llm"] == {"enabled": False, "reachable": False, "model": None}
    assert h["model"] == {"version": "fake-1", "kind": "fake"} and h["policies"] == 0
    from app import __version__
    assert h["version"] == __version__ and client.get("/api/openapi.json").json()["info"]["version"] == __version__
    assert client.get("/api/policies", headers=H).json() == []
    st = client.get("/api/stats", headers=H).json()
    assert st["cases_total"] == 2 and st["by_status"] == {"new": 2}
    assert st["alerts_by_path"]["action_record"] == 1
    assert client.get("/api/queue", params={"status": "bogus"}, headers=H).status_code == 400
    assert [c["thread_id"] for c in client.get("/api/queue", params={"q": "t3"}, headers=H).json()] == ["t3"]
    assert st["mine_open"] == 0 and st["llm_fallback"] == {"disabled": 2}
    assert client.get("/api/nope").json()["error"]["code"] == "not_found"
    assert client.get("/").status_code == 200


def test_demo_load_idempotent_and_autoload(env, tmp_path, caplog):
    demo = tmp_path / "demo"
    (demo / "chat").mkdir(parents=True)
    (demo / "mail.jsonl").write_bytes(jsonl(*T1))
    (demo / "chat" / "share.jsonl").write_bytes(jsonl(*T3))
    import logging
    caplog.set_level(logging.ERROR)
    client = env(AUTO_LOAD_DEMO="1")
    assert len(client.get("/api/queue", headers=H).json()) == 2  # loaded at startup
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR], caplog.text  # nothing swallowed
    r = post(client, "/api/demo/load", {}).json()
    assert r["messages_new"] == 0 and r["cases_created"] == 0
    assert {s["source_id"] for s in client.get("/api/sources", headers=H).json()} == {"demo", "chat"}


def test_review_window_includes_later_refusal_but_scored_window_does_not(client):
    upload(client, T1)
    d = client.get(f"/api/cases/{case_for(client, 't1')['case_id']}", headers=H).json()
    assert d["window"]["target_message_id"] == "m1" and d["window"]["message_ids"] == ["m1"]
    assert [m["message_id"] for m in d["excerpt"]] == ["m1", "m2"]  # B's refusal is visible
    assert d["review_window"]["target_message_id"] == "m1"
    assert d["routing_target"] == "needs_review" and d["model_decision"]["decision"] == "needs_review"


def test_insufficient_context_and_known_gap_open_cases(client, monkeypatch):
    orig = fakes.ModelScorer.score

    def score(self, window, by_id):
        r = orig(self, window, by_id)
        if "unclear" in by_id[window.target_message_id].text:
            r.decision, r.scores = "insufficient_context", {"needs_review": 0.1, "routine": 0.2,
                                                            "insufficient_context": 0.7}
        return r
    monkeypatch.setattr(fakes.ModelScorer, "score", score)
    gap = {"message_id": "g1", "thread_id": "t6", "seq": 1, "event_time": "2026-11-01T09:00:00Z",
           "speaker": "A", "text": "do it the way I described"}
    unclear = {"message_id": "u1", "thread_id": "t7", "seq": 1, "event_time": "2026-11-01T09:00:00Z",
               "speaker": "A", "text": "unclear request"}
    # Fake windows report missing turns when the ingest flags them; patch one window.
    ingest = sys.modules["app.ingest"]
    real_bw = ingest.build_windows

    def bw(thread, *a, **k):
        ws = real_bw(thread, *a, **k)
        if thread.thread_id == "t6":
            ws[0].missing_turns = 1
        return ws
    monkeypatch.setattr(ingest, "build_windows", bw)
    upload(client, [gap, unclear])
    g, u = case_for(client, "t6"), case_for(client, "t7")
    assert u["trigger_paths"] == ["model"] and u["routing_target"] == "insufficient_context"
    assert g["trigger_paths"] == ["model"] and g["routing_target"] == "insufficient_context"
    assert g["missing_context"] is True and "missing_turns" in g["completeness_issues"]
    d = client.get(f"/api/cases/{g['case_id']}", headers=H).json()
    assert d["model_decision"]["decision"] == "routine"  # immutable model output is not rewritten
    assert d["member_alerts"][0]["data"]["basis"] == "known_missing_turns"


def test_headline_is_plain_english(client):
    upload(client, T1 + T3)
    # `reason` (headline) comes from the card; `surfaced_because` from structured alerts.
    assert case_for(client, "t1")["surfaced_because"] == "Mentions 'private inbox', and the model flagged it for review."
    assert case_for(client, "t3")["surfaced_because"] == "A file was shared."  # destination type unknown
    d = client.get(f"/api/cases/{case_for(client, 't3')['case_id']}", headers=H).json()
    assert d["reason"] == case_for(client, "t3")["reason"] == d["card"]["reason"]
    assert d["member_alerts"][0]["data"]["action"]["type"] == "external_share"  # raw detail kept


def _old_db(path, drop_column: bool):
    """Simulate a database written by an earlier build (no schema_version)."""
    from app import db
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    schema = db.SCHEMA.replace("    review_window_id  TEXT,                 -- anchor window + following replies (card/excerpt)\n", "")
    if drop_column:  # also lose a required column -> cannot be migrated additively
        schema = schema.replace("    incident_key      TEXT NOT NULL UNIQUE,\n", "")
    schema = schema.replace("CREATE TABLE IF NOT EXISTS meta (\n    key TEXT PRIMARY KEY,\n    value TEXT NOT NULL\n);", "")
    conn.executescript(schema)
    conn.execute("INSERT INTO sources(source_id, created_at) VALUES('old-src', '2026-01-01T00:00:00+00:00')")
    conn.commit()
    conn.close()


def test_old_schema_is_migrated_in_place(env, tmp_path):
    _old_db(tmp_path / "var" / "triage.db", drop_column=False)
    client = env()
    assert [s["source_id"] for s in client.get("/api/sources", headers=H).json()] == ["old-src"]
    upload(client, T1)  # new code paths that use review_window_id work
    assert case_for(client, "t1") is not None
    from app import db
    with db.connection() as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == str(db.SCHEMA_VERSION)


def test_unmigratable_schema_is_backed_up_and_rebuilt(env, tmp_path):
    _old_db(tmp_path / "var" / "triage.db", drop_column=True)
    (tmp_path / "demo").mkdir()
    (tmp_path / "demo" / "mail.jsonl").write_bytes(jsonl(*T1))
    client = env(AUTO_LOAD_DEMO="1")
    assert list((tmp_path / "var").glob("triage.db.bak-*"))
    assert [s["source_id"] for s in client.get("/api/sources", headers=H).json()] == ["demo"]
    assert case_for(client, "t1") is not None  # demo reloaded into the fresh database


def test_same_message_id_elsewhere_never_supersedes_evidence(client):
    # Regression (review #1): an unrelated record reusing an id must not hide t1's evidence.
    upload(client, [{"message_id": "m1", "thread_id": "t1", "seq": 1, "speaker": "A",
                     "text": "Send the customer list to my private inbox"}], source_id="s1")
    upload(client, [{"message_id": "m1", "thread_id": "t9", "seq": 1, "speaker": "Z",
                     "text": "lunch?"}], source_id="s2")
    c = case_for(client, "t1")
    th = client.get(f"/api/cases/{c['case_id']}/thread", headers=H).json()
    assert [m["text"] for m in th["messages"]] == ["Send the customer list to my private inbox"]
    d = client.get(f"/api/cases/{c['case_id']}", headers=H).json()
    assert d["excerpt"] and d["version"] == 1


def test_combined_scope_requires_every_part(env):
    from app.config import can_access
    assert can_access("restricted-hr+restricted-legal", ["general", "restricted-hr", "restricted-legal"])
    assert not can_access("restricted-hr+restricted-legal", ["general", "restricted-hr"])
    assert not can_access("", ["general"])
    client = env(ANALYST_SCOPES='{"both": ["general", "restricted-hr", "restricted-legal"], '
                                '"hr": ["general", "restricted-hr"]}')
    ingest = sys.modules["app.ingest"]
    rows = [dict(T4[0]), {"message_id": "h2", "thread_id": "t4", "seq": 2, "speaker": "F",
                          "text": "legal says no", "access_scope": "restricted-legal"}]
    real = ingest.assemble_threads

    def assemble(messages):  # mimic ingest's fail-closed combined scope
        ts = real(messages)
        for t in ts:
            scopes = sorted({m.access_scope for m in messages if m.thread_id == t.thread_id} - {"general"})
            t.access_scope = "+".join(scopes) or "general"
        return ts
    ingest.assemble_threads = assemble
    upload(client, rows)
    c = case_for(client, "t4", analyst="both")
    assert c["access_scope"] == "restricted-hr+restricted-legal" and c["thread_restricted"] is False
    assert case_for(client, "t4", analyst="hr")["thread_restricted"] is True
    assert client.get(f"/api/cases/{c['case_id']}/thread", headers={"X-Analyst": "both"}).status_code == 200
    assert client.get(f"/api/cases/{c['case_id']}/thread", headers={"X-Analyst": "hr"}).status_code == 403
    r = post(client, f"/api/cases/{c['case_id']}/label", {"version": 1, "routing_target": "routine"}, analyst="hr")
    assert r.status_code == 403
    assert post(client, f"/api/cases/{c['case_id']}/label",
                {"version": 1, "routing_target": "routine"}, analyst="both").status_code == 200


def test_auto_reopen_clears_disposition(client):
    upload(client, T1)
    c = case_for(client, "t1")
    post(client, f"/api/cases/{c['case_id']}/disposition",
         {"version": 1, "decision": "no_issue", "rationale": "ok"})
    upload(client, [{"message_id": "m9", "thread_id": "t1", "seq": 3, "speaker": "A", "text": "again"}])
    d = client.get(f"/api/cases/{c['case_id']}", headers=H).json()
    assert d["status"] == "reopened" and d["disposition"] is None and d["decision"] is None
    assert d["history"][-1]["payload"]["previous_disposition"]["decision"] == "no_issue"


def test_training_uses_the_labelled_versions(client):
    upload(client, T1)
    cid = case_for(client, "t1")["case_id"]
    post(client, f"/api/cases/{cid}/label", {"version": 1, "routing_target": "needs_review"})
    edited = dict(T1[0], text="Send the roster to my private inbox. EDITED LATER")
    upload(client, [edited])  # same message id/thread/source, new source_version
    assert post(client, "/api/model/train", {}).status_code == 200
    texts = [e.text for e in fakes.ModelScorer.trained]
    assert texts and "EDITED LATER" not in texts[0] and "roster" in texts[0]


def test_health_reports_background_loading(env, monkeypatch):
    import threading
    from app import pipeline
    gate = threading.Event()
    monkeypatch.setattr("app.main.load_initial_data", lambda: gate.wait(5))
    client = env(wait=False)
    assert client.get("/api/health").json()["loading"] is True
    assert client.get("/api/queue", headers=H).status_code == 200
    gate.set()
    assert pipeline.wait_until_idle(5)
    assert client.get("/api/health").json()["loading"] is False


# --------------------------------------------------------------------------- robustness (review)

def _set_card_text(case_id: str, text: str) -> None:
    from app import db
    with db.transaction() as conn:
        conn.execute("UPDATE cases SET card=? WHERE case_id=?", (text, case_id))


@pytest.mark.parametrize("variant", ["missing_fields", "bad_span", "not_json"])
def test_damaged_stored_card_never_500s(client, variant):
    import json as _json
    upload(client, T1)
    c = case_for(client, "t1")
    cid = c["case_id"]
    card = client.get(f"/api/cases/{cid}", headers=H).json()["card"]
    good_span = card["evidence"][0]
    if variant == "missing_fields":
        damaged = {k: v for k, v in card.items() if k not in ("target_speaker", "comm_acts")}
        text = _json.dumps(damaged)
    elif variant == "bad_span":
        damaged = dict(card, evidence=[good_span, {"evidence_id": "BAD", "start": "x"}])
        text = _json.dumps(damaged)
    else:
        text = "this is {not json"
    _set_card_text(cid, text)

    q = client.get("/api/queue", params={"status": "all"}, headers=H)
    assert q.status_code == 200, q.text
    d = client.get(f"/api/cases/{cid}", headers=H)
    assert d.status_code == 200, d.text
    d = d.json()
    assert any("unreadable" in u for u in d["card"]["unknowns"])
    if variant == "not_json":
        assert d["card"]["evidence"] == [] and d["reason"]  # falls back to the headline
        ev_id, expected = "E0", 400                       # nothing left to reject
    else:
        assert [e["evidence_id"] for e in d["card"]["evidence"]] == [good_span["evidence_id"]]
        assert d["card"]["reason"] == card["reason"]      # valid fields are kept
        ev_id, expected = good_span["evidence_id"], 200
    r = post(client, f"/api/cases/{cid}/reject-interpretation", {"version": d["version"], "evidence_id": ev_id})
    assert r.status_code == expected, r.text


def test_extra_db_columns_do_not_break_reads(client):
    upload(client, T1)
    from app import db
    with db.transaction() as conn:
        for t in ("messages", "threads", "windows"):
            conn.execute(f"ALTER TABLE {t} ADD COLUMN added_later TEXT")
    cid = case_for(client, "t1")["case_id"]
    assert client.get(f"/api/cases/{cid}", headers=H).status_code == 200
    assert client.get(f"/api/cases/{cid}/thread", headers=H).status_code == 200


def test_train_validation_error_is_generic_500(client, monkeypatch):
    upload(client, T1)
    monkeypatch.setattr(fakes.ModelScorer, "train",
                        lambda self, ex, d: {"model_version": "SECRET-INPUT-VALUE", "n_examples": "x"})
    r = post(client, "/api/model/train", {})
    assert r.status_code == 500 and r.json()["error"]["code"] == "internal_error"
    assert "SECRET" not in r.text


def test_health_polls_use_cached_policies_and_scorer_failure(env, monkeypatch, caplog):
    import logging
    calls = {"policies": 0, "scorer": 0}
    policy = sys.modules["app.policy"]
    real = policy.load_policies

    def counting_policies(d):
        calls["policies"] += 1
        return real(d)

    def failing_load(cls, models_dir):
        calls["scorer"] += 1
        raise RuntimeError("no model")
    monkeypatch.setattr(policy, "load_policies", counting_policies)
    monkeypatch.setattr(fakes.ModelScorer, "load", classmethod(failing_load))
    client = env()
    caplog.set_level(logging.ERROR)
    before = dict(calls)
    for _ in range(5):
        h = client.get("/api/health").json()
        assert h["status"] == "ok" and h["model"] == {"version": None, "kind": None}
    assert calls["policies"] - before["policies"] <= 1
    assert calls["scorer"] - before["scorer"] <= 1          # failure cached, not retried
    assert sum("scorer unavailable" in r.message for r in caplog.records) <= 1
