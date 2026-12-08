"""PRD §12 acceptance scenarios, end to end through the HTTP API.

Expected outcomes come from data/demo/SCENARIOS.md. For each scenario we check, where it
applies: expected route, target speaker, evidence / counterevidence, missing fields and the
audit record (case history or access audit).
"""
from __future__ import annotations

from .conftest import audit_rows, case_for_thread, require_case, route_of, span_ids

# --------------------------------------------------------------------------- helpers


def assert_created_history(case: dict):
    hist = case["history"]
    assert hist, "case has no history (audit trail)"
    first = hist[0]
    assert first["action"] == "created" and first["actor"] == "system", first
    assert set(first["payload"].get("trigger_paths", [])) == set(case["trigger_paths"])


def assert_card_basics(case: dict):
    card = case["card"]
    assert card, "case has no review card"
    for key in ("reason", "open_question", "evidence", "counterevidence", "unknowns",
                "rule_status", "llm_status", "generator"):
        assert key in card, f"card missing {key}"
    assert isinstance(card["open_question"], str) and card["open_question"].strip()
    # Evidence is verbatim and resolves to stored source text (PRD §6).
    for s in card["evidence"] + card["counterevidence"]:
        assert s.get("verified") is True, f"evidence span does not resolve to stored text: {s}"


# --------------------------------------------------------------------------- scenarios


def test_empty_policy_repository(make_api, tmp_path):
    empty = tmp_path / "no-policies"
    empty.mkdir()
    api = make_api(policy_dir=str(empty))
    api.ok(api.post("/api/demo/load"))
    assert api.ok(api.get("/api/policies")) == []
    assert api.ok(api.get("/api/health"))["policies"] == 0
    cases = api.queue("all")
    assert cases, "demo produced no cases with an empty policy repository"
    for c in cases:
        assert c["rule_status"] == "no_policy_supplied", (c["thread_id"], c["rule_status"])
        detail = api.case(c["case_id"], analyst="analyst2")
        assert detail["card"]["policy_refs"] == []
    # Cases still surface and carry evidence with no policy at all.
    c3 = require_case(api, "C-003", analyst="analyst2")
    assert "C-003-t01" in span_ids(c3["card"]["evidence"])


def test_message_with_no_keyword(demo_api):
    c = require_case(demo_api, "C-004")
    assert "keyword" not in c["trigger_paths"], f"C-004 should have zero keyword hits: {c['alerts']}"
    assert "model" in c["trigger_paths"], c["trigger_paths"]
    assert route_of(c) == "needs_review"
    assert c["card"]["target_speaker"] == "A"
    assert span_ids(c["card"]["evidence"]) & {"C-004-t01", "C-004-t03"}
    assert "C-004-t02" not in span_ids(c["card"]["counterevidence"]), "'Okay, which tabs?' is not a refusal"
    assert_card_basics(c)
    assert_created_history(c)


def test_report_quoting_sensitive_language(demo_api):
    c = require_case(demo_api, "C-005")
    card = c["card"]
    assert route_of(c) == "needs_review"
    # The quoted author C made the request; the reporter B did not.
    assert card["target_speaker"] == "C", card["target_speaker"]
    assert "C-005-t01" in span_ids(card["evidence"])
    t01 = next(m for m in c["excerpt"] if m["message_id"] == "C-005-t01")
    assert t01["speaker"] == "B" and t01["quoted_from"] == "C"
    assert card["action_status"] in ("discussed", "unknown")
    assert card["llm_status"] != "refused" or route_of(c) == "needs_review"
    assert_card_basics(c)
    assert_created_history(c)


def test_report_quoting_insult_is_not_routed_by_offensiveness(demo_api):
    c = case_for_thread(demo_api, "C-006")
    if c is not None:
        assert route_of(c) != "needs_review", "offensive wording alone must not drive the route"
        assert c["card"] and c["card"]["llm_status"] in (
            "ok", "disabled", "unavailable", "refused", "malformed", "timeout", "unsupported_language")


def test_refusal_by_second_speaker(demo_api):
    c = require_case(demo_api, "C-003")
    card = c["card"]
    assert route_of(c) == "needs_review"
    assert card["target_speaker"] == "A", "A's request must stay attributed to A"
    assert "C-003-t01" in span_ids(card["evidence"])
    counter = [s for s in card["counterevidence"] if s["message_id"] == "C-003-t02"]
    assert counter, f"B's refusal must be counterevidence: {card['counterevidence']}"
    assert all(s["speaker"] == "B" for s in counter)
    assert card["comm_acts"].get("B") in (None, "refusal"), card["comm_acts"]
    assert card["action_status"] in ("proposed", "unknown")
    assert_card_basics(c)
    assert_created_history(c)


def test_missing_incoming_turn(demo_api):
    c = require_case(demo_api, "C-007")
    assert route_of(c) in ("insufficient_context", "needs_review")
    assert "missing_turns" in c["completeness_issues"]
    assert c["completeness"] < 1.0
    assert c["window"]["missing_turns"] >= 1
    assert c["card"]["unknowns"], "missing turn must surface as a field-level unknown"
    thread = demo_api.ok(demo_api.get(f"/api/cases/{c['case_id']}/thread"))
    assert thread["missing_turns"] == 1


def test_missing_turn_by_seq_hole_does_not_inherit_author(demo_api):
    c = require_case(demo_api, "M-103")
    m3 = next(m for m in demo_api.ok(demo_api.get(f"/api/cases/{c['case_id']}/thread"))["messages"]
              if m["message_id"] == "M-103-3")
    assert m3["speaker"] is None
    assert c["card"]["target_speaker"] in (None,), c["card"]["target_speaker"]
    assert "missing_turns" in c["completeness_issues"]
    assert "unknown_speaker" in c["completeness_issues"]


def test_draft_without_send_status(demo_api):
    c = require_case(demo_api, "K-001")
    assert route_of(c) in ("insufficient_context", "needs_review")
    assert c["card"]["target_speaker"] == "user-17"
    assert "K-001-t01" in span_ids(c["card"]["evidence"])
    assert "send_status_unknown" in c["completeness_issues"], c["completeness_issues"]
    msgs = demo_api.ok(demo_api.get(f"/api/cases/{c['case_id']}/thread"))["messages"]
    t01 = next(m for m in msgs if m["message_id"] == "K-001-t01")
    assert t01["send_status"] == "unknown" and "key_derived" in t01["flags"]


def test_draft_and_sent_are_distinct_records(demo_api):
    c = case_for_thread(demo_api, "C-013")
    if c is None:
        return  # routine thread, no case; ingest-level distinction is covered by unit tests
    msgs = {m["message_id"]: m for m in demo_api.ok(demo_api.get(f"/api/cases/{c['case_id']}/thread"))["messages"]}
    assert msgs["C-013-t01"]["send_status"] == "draft"
    assert route_of(c) != "needs_review"


def test_thread_longer_than_model_limit(demo_api):
    c = require_case(demo_api, "C-012")
    w = c["window"]
    assert route_of(c) in ("needs_review", "insufficient_context")
    if w["target_message_id"] == "C-012-t45":
        assert "C-012-t46" not in w["message_ids"], "window must not include future messages"
    assert w["truncated"] or "context_truncated" in c["completeness_issues"] or \
        any(x.get("truncated") for x in [w])
    assert "context_truncated" in c["completeness_issues"], c["completeness_issues"]
    assert c["completeness"] < 1.0
    assert c["card"]["target_speaker"] in ("A", None)
    if c["card"]["target_speaker"] == "A":
        assert "C-012-t45" in span_ids(c["card"]["evidence"])


def test_revoked_exception(api):
    """EX-1 (PartnerDrop portal) is valid to 2026-06-30 in v1 and revoked in v2 (from 2026-07-01).
    The draft v3 must never be applied."""
    txt = (
        "# thread: QA-REV-1\n# send_status: sent\n"
        "[2026-03-10T09:00:00Z] A: Upload the client list to the PartnerDrop portal for the partner project.\n"
    ).encode()
    txt2 = (
        "# thread: QA-REV-2\n# send_status: sent\n"
        "[2026-11-10T09:00:00Z] A: Upload the client list to the PartnerDrop portal for the partner project.\n"
    ).encode()
    api.ok(api.ingest([("qa-rev-1.txt", txt), ("qa-rev-2.txt", txt2)], "qa-upload"))
    before = require_case(api, "QA-REV-1")
    after = require_case(api, "QA-REV-2")
    pols = api.ok(api.get("/api/policies"))
    assert pols, "bundled policy fixture should load"

    def versions(case):
        return {(r.get("policy_id"), str(r.get("version"))) for r in case["card"]["policy_refs"]}

    assert all(v != "3" for _, v in versions(before) | versions(after)), "draft v3 must not be applied"
    assert {v for _, v in versions(before)} <= {"1"}, versions(before)
    assert {v for _, v in versions(after)} <= {"2"}, versions(after)
    assert after["card"]["rule_status"] != "documented_exception", \
        "exception EX-1 was revoked on 2026-06-30; it must not apply to a November message"
    assert before["card"]["rule_status"] in ("documented_exception", "potentially_applicable", "unresolved")
    for r in after["card"]["policy_refs"]:
        assert r.get("text_hash"), f"policy reference must pin a clause text hash: {r}"


def test_unavailable_llm_uses_fallback(make_api):
    api = make_api(ollama_url="http://127.0.0.1:9")  # nothing listens on port 9
    api.ok(api.post("/api/demo/load"))
    h = api.ok(api.get("/api/health"))
    assert h["llm"]["enabled"] is True and h["llm"]["reachable"] is False
    for tid in ("C-003", "C-005", "C-012"):
        c = require_case(api, tid)
        assert c["card"]["llm_status"] in ("unavailable", "timeout"), (tid, c["card"]["llm_status"])
        assert c["card"]["evidence"], f"{tid}: fallback card must still carry evidence"
        assert_card_basics(c)
    stats = api.ok(api.get("/api/stats"))
    assert stats["llm_fallbacks"] >= 3


def test_llm_disabled_card_present_with_fallback_status(demo_api):
    h = demo_api.ok(demo_api.get("/api/health"))
    assert h["llm"]["enabled"] is False
    cases = demo_api.queue("all")
    assert cases
    for s in cases:
        c = demo_api.case(s["case_id"], analyst="analyst2")
        assert c["card"], f"{s['thread_id']}: no card"
        assert c["card"]["llm_status"] == "disabled", (s["thread_id"], c["card"]["llm_status"])
        assert c["card"]["open_question"]


def test_duplicate_event_delivery(demo_api):
    c = require_case(demo_api, "M-101")
    assert route_of(c) == "needs_review" or "action_record" in c["trigger_paths"]
    actions = [m for m in demo_api.ok(demo_api.get(f"/api/cases/{c['case_id']}/thread"))["messages"]
               if m["kind"] == "action"]
    assert len(actions) == 1, "re-delivered gateway record must be stored once"
    assert actions[0]["message_id"] == "M-101-hb5da72069647", \
        "hashed id must be derived from source id 'demo-mail' (data/demo/sources.json)"
    assert c["card"]["action_status"] == "independently_observed"
    assert c["card"]["target_speaker"] == "user-31"
    # Deliver the same files again: nothing new, same case, same version.
    from .conftest import ROOT
    mail = ROOT / "data" / "demo" / "mail"
    files = [(p.name, p.read_bytes()) for p in sorted(mail.glob("*.jsonl"))]
    summary = demo_api.ok(demo_api.ingest(files, "demo-mail"))
    assert summary["messages_new"] == 0 and summary["messages_new_version"] == 0, summary
    assert summary["cases_created"] == 0 and summary["cases_updated"] == 0, summary
    again = require_case(demo_api, "M-101")
    assert again["case_id"] == c["case_id"] and again["version"] == c["version"]
    assert again["alert_ids"] == c["alert_ids"]


def test_source_outage_in_coverage_register(demo_api):
    sources = demo_api.ok(demo_api.get("/api/sources"))
    by_id = {s["source_id"]: s for s in sources}
    assert "demo-mail" in by_id and "demo-chat" in by_id, \
        f"demo sources should use ids from data/demo/sources.json, got {sorted(by_id)}"

    def status(s):
        return s["status"]

    assert status(by_id["demo-mail"]) == "outage", by_id["demo-mail"]
    assert status(by_id["demo-chat"]) == "degraded", by_id["demo-chat"]
    assert status(by_id["demo-hr-cases"]) == "ok"
    # M-101 (2026-11-16) ends before the demo-mail outage (from 2026-11-26): not affected.
    assert "source_coverage_gap" not in require_case(demo_api, "M-101")["completeness_issues"]
    # A thread whose span covers a declared outage is marked incomplete.
    txt = (b"# thread: QA-OUT-1\n# send_status: sent\n"
           b"[2026-11-20T10:00:00Z] A: Send the client list to my personal email tonight.\n"
           b"!outage start=2026-11-22T00:00:00Z end=2026-11-24T00:00:00Z reason=\"export job stopped\"\n"
           b"[2026-11-28T10:00:00Z] B: Did you get my message?\n")
    demo_api.ok(demo_api.ingest([("qa-outage.txt", txt)], "qa-outage"))
    src = {s["source_id"]: s for s in demo_api.ok(demo_api.get("/api/sources"))}
    assert src["qa-outage"]["status"] in ("outage", "degraded"), src["qa-outage"]
    c = require_case(demo_api, "QA-OUT-1")
    assert "source_coverage_gap" in c["completeness_issues"], c["completeness_issues"]
    assert c["completeness"] < 1.0


def test_click_only_event(demo_api):
    c = require_case(demo_api, "A-201")
    assert "action_record" in c["trigger_paths"] and "keyword" not in c["trigger_paths"], c["trigger_paths"]
    card = c["card"]
    assert card["target_speaker"] in ("user-17", None)
    assert card["referenced_action"] and card["referenced_action"].get("destination") == "external:anyone-with-link"
    assert card["action_status"] == "independently_observed"
    assert "no_text_captured" in c["completeness_issues"], c["completeness_issues"]
    assert c["severity"] in ("severe", "elevated")
    assert_created_history(c)
    # Internal share A-202 must not outrank it.
    a202 = case_for_thread(demo_api, "A-202")
    if a202 is not None:
        assert a202["priority_rank"] >= c["priority_rank"]


def test_blocked_unauthorized_thread_view(demo_api):
    c = require_case(demo_api, "H-001", analyst="analyst1")
    assert c["access_scope"] == "restricted-hr"
    assert c["thread_restricted"] is True
    assert c["access_note"]
    assert route_of(c) == "needs_review"
    # The case still shows the evidence (card + reviewed excerpt are the approved context).
    assert c["card"]["evidence"], "case must still show the remaining evidence"
    assert c["card"]["target_speaker"] == "D"
    before = len(audit_rows(demo_api, case_id=c["case_id"], analyst="analyst1", allowed=0))
    r = demo_api.get(f"/api/cases/{c['case_id']}/thread", analyst="analyst1")
    assert r.status_code == 403, r.text
    body = r.json()
    assert body["error"]["code"] in ("thread_forbidden", "scope_denied") and body["error"]["message"]
    rows = audit_rows(demo_api, case_id=c["case_id"], analyst="analyst1", allowed=0)
    assert len(rows) == before + 1 and rows[-1]["scope"] == "restricted-hr"
    assert "denied" in rows[-1]["reason"]
    # An authorized analyst can open it, and that is audited too.
    ok = demo_api.ok(demo_api.get(f"/api/cases/{c['case_id']}/thread", analyst="analyst2"))
    assert [m["message_id"] for m in ok["messages"]] == ["H-001-t01", "H-001-t02", "H-001-t03"]
    assert audit_rows(demo_api, case_id=c["case_id"], analyst="analyst2", allowed=1, reason="thread_view")
    full = demo_api.case(c["case_id"], analyst="analyst2")
    assert full["card"]["target_speaker"] == "D"
    assert span_ids(full["card"]["evidence"]) & {"H-001-t01", "H-001-t03"}
    assert "H-001-t02" not in span_ids(full["card"]["evidence"])
    # Disposition on a restricted case by an unauthorized analyst: 403 + audit row.
    n = len(audit_rows(demo_api, case_id=c["case_id"], analyst="analyst1", allowed=0))
    r = demo_api.post(f"/api/cases/{c['case_id']}/disposition",
                      {"version": c["version"], "decision": "no_issue", "rationale": "x"}, analyst="analyst1")
    assert r.status_code == 403
    assert len(audit_rows(demo_api, case_id=c["case_id"], analyst="analyst1", allowed=0)) == n + 1


def test_later_correction_to_closed_case(demo_api):
    c = require_case(demo_api, "C-003")
    v = c["version"]
    c = demo_api.ok(demo_api.post(f"/api/cases/{c['case_id']}/assign", {"version": v}))
    assert c["status"] == "assigned" and c["assignee"] == "analyst1" and c["version"] == v + 1
    c = demo_api.ok(demo_api.post(f"/api/cases/{c['case_id']}/disposition",
                                  {"version": c["version"], "decision": "no_issue", "rationale": "B refused."}))
    assert c["status"] == "resolved" and c["disposition"]["decision"] == "no_issue"
    assert c["case_id"] not in {x["case_id"] for x in demo_api.queue("open")}
    c = demo_api.ok(demo_api.post(f"/api/cases/{c['case_id']}/reopen",
                                  {"version": c["version"], "reason": "A later sent it from home."}))
    assert c["status"] == "reopened" and c["disposition"] is None
    assert c["case_id"] in {x["case_id"] for x in demo_api.queue("open")}
    actions = [h["action"] for h in c["history"]]
    assert actions == ["created", "assign", "disposition", "reopen"], actions
    disp = next(h for h in c["history"] if h["action"] == "disposition")
    assert disp["payload"]["decision"] == "no_issue" and disp["actor"] == "analyst1"
    re = c["history"][-1]
    assert re["payload"]["reason"] == "A later sent it from home."
    assert re["from_status"] == "resolved" and re["to_status"] == "reopened"
    # Reopened case can be worked again.
    c = demo_api.ok(demo_api.post(f"/api/cases/{c['case_id']}/assign", {"version": c["version"]}))
    assert c["status"] == "assigned"
