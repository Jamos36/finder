"""Cross-cutting workflow checks: concurrency, duplicates, idempotency, health."""
from __future__ import annotations

from .conftest import require_case


def test_health_and_me(api):
    h = api.ok(api.get("/api/health"))
    assert h["status"] == "ok"
    assert set(h) >= {"llm", "model", "policies"}
    assert h["model"]["version"], "seed model should load"
    me = api.ok(api.get("/api/me"))
    assert me == {"analyst": "analyst1", "scopes": ["general"]}
    assert api.ok(api.get("/api/me", analyst="analyst2"))["scopes"] == ["general", "restricted-hr"]


def test_demo_load_is_idempotent(demo_api):
    first = demo_api.demo_summary
    assert first["cases_created"] > 0
    q1 = demo_api.queue("all")
    again = demo_api.ok(demo_api.post("/api/demo/load"))
    assert again["messages_new"] == 0 and again["cases_created"] == 0 and again["cases_updated"] == 0, again
    q2 = demo_api.queue("all")
    assert [(c["case_id"], c["version"]) for c in q1] == [(c["case_id"], c["version"]) for c in q2]


def test_demo_counts_match_fixture_spec(demo_api):
    s = demo_api.demo_summary
    assert s["messages_new"] == 101, s["messages_new"]
    assert s["duplicates_skipped"] >= 6, s["duplicates_skipped"]


def test_stale_version_conflict_409(demo_api):
    c = require_case(demo_api, "C-008")
    v = c["version"]
    demo_api.ok(demo_api.post(f"/api/cases/{c['case_id']}/assign", {"version": v}))
    r = demo_api.post(f"/api/cases/{c['case_id']}/disposition",
                      {"version": v, "decision": "escalate", "rationale": "stale"}, analyst="analyst2")
    assert r.status_code == 409, r.text
    assert r.json()["error"]["message"]
    cur = demo_api.case(c["case_id"])
    assert cur["version"] == v + 1 and cur["status"] == "assigned"
    assert [h["action"] for h in cur["history"]] == ["created", "assign"]


def test_duplicate_upload_reproduces_same_case(api):
    txt = (b"# thread: QA-DUP-1\n# send_status: sent\n"
           b"[2026-11-20T10:00:00Z] A: Send the client list to my personal email tonight.\n"
           b"[2026-11-20T10:01:00Z] B: Ok.\n")
    s1 = api.ok(api.ingest([("dup.txt", txt)], "qa-upload"))
    assert s1["messages_new"] == 2
    c1 = require_case(api, "QA-DUP-1")
    s2 = api.ok(api.ingest([("dup-again.txt", txt)], "qa-upload"))
    assert s2["messages_new"] == 0 and s2["duplicates_skipped"] == 2, s2
    c2 = require_case(api, "QA-DUP-1")
    assert (c2["case_id"], c2["version"], c2["alert_ids"]) == (c1["case_id"], c1["version"], c1["alert_ids"])
    assert len([c for c in api.queue("all") if c["thread_id"] == "QA-DUP-1"]) == 1


def test_late_evidence_on_resolved_case_reopens(api):
    t1 = (b"# thread: QA-LATE-1\n# send_status: sent\n"
          b"[2026-11-20T10:00:00Z] A: Send the client list to my personal email tonight.\n")
    api.ok(api.ingest([("late1.txt", t1)], "qa-upload"))
    c = require_case(api, "QA-LATE-1")
    c = api.ok(api.post(f"/api/cases/{c['case_id']}/disposition",
                        {"version": c["version"], "decision": "no_issue", "rationale": "nothing sent"}))
    assert c["status"] == "resolved"
    t2 = t1 + b"[2026-11-21T08:00:00Z] B: Done, I sent the client list to your personal email.\n"
    api.ok(api.ingest([("late1.txt", t2)], "qa-upload"))
    c2 = require_case(api, "QA-LATE-1")
    assert c2["case_id"] == c["case_id"]
    assert c2["status"] == "reopened", c2["status"]
    assert c2["history"][-1]["action"] == "late_evidence"
    assert c2["history"][-1]["payload"]["previous_disposition"]["decision"] == "no_issue"


def test_invalid_transition_and_errors(demo_api):
    c = require_case(demo_api, "C-008")
    r = demo_api.post(f"/api/cases/{c['case_id']}/reopen", {"version": c["version"], "reason": "x"})
    assert r.status_code in (400, 409) and r.json()["error"]["code"]
    r = demo_api.get("/api/cases/does-not-exist")
    assert r.status_code == 404 and "error" in r.json()
    r = demo_api.post(f"/api/cases/{c['case_id']}/disposition", {"version": c["version"], "decision": "guilty",
                                                                 "rationale": "x"})
    assert r.status_code == 400


def test_label_and_correct_actor_recorded(demo_api):
    c = require_case(demo_api, "C-003")
    c = demo_api.ok(demo_api.post(f"/api/cases/{c['case_id']}/correct-actor", {
        "version": c["version"], "message_id": "C-003-t01", "corrected_speaker": "A2", "note": "alias"}))
    corr = c["actor_corrections"][0]
    assert corr["original_speaker"] == "A" and corr["corrected_speaker"] == "A2"
    c = demo_api.ok(demo_api.post(f"/api/cases/{c['case_id']}/label", {
        "version": c["version"], "routing_target": "needs_review", "target_speaker": "A",
        "supporting_message_ids": ["C-003-t01"], "contrary_message_ids": ["C-003-t02"],
        "missing_fact": "is the roster restricted?"}))
    assert c["labels"] and c["labels"][-1]["routing_target"] == "needs_review"
    # Source record is never rewritten: the correction is an overlay with the original kept.
    th = demo_api.ok(demo_api.get(f"/api/cases/{c['case_id']}/thread"))
    t01 = next(m for m in th["messages"] if m["message_id"] == "C-003-t01")
    assert t01["original_speaker"] == "A" and t01["speaker"] == "A2"
    assert [h["action"] for h in c["history"]][-2:] == ["correct_actor", "label"]


def test_static_ui_served(api):
    r = api.client.get("/")
    assert r.status_code == 200 and "<html" in r.text.lower()
