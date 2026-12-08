import json

from app.ingest import coverage_for, parse_upload
from app.schemas import IngestIssue


def _msgs(times, source="s"):
    recs = [{"message_id": f"m{i}", "thread_id": "T", "text": "x", "timestamp": t} for i, t in enumerate(times)]
    return parse_upload("x.jsonl", ("\n".join(json.dumps(r) for r in recs)).encode(), source).messages


MANIFEST = {"sources": {"s": {"owner": "team-x", "expected_cadence_hours": 24,
                              "known_omissions": ["attachments"], "last_successful_test": "2026-11-30T08:00:00Z",
                              "outages": []}}}


def test_ok():
    ev = coverage_for("s", _msgs(["2026-11-01T00:00:00Z", "2026-11-01T20:00:00Z"]), [], manifest=MANIFEST)
    assert ev.status == "ok" and ev.observed_count == 2 and ev.gaps == []
    assert ev.interval_start == "2026-11-01T00:00:00Z" and ev.interval_end == "2026-11-01T20:00:00Z"
    assert ev.known_omissions == ["attachments"] and ev.last_success == "2026-11-30T08:00:00Z"


def test_gap_longer_than_cadence_is_degraded():
    ev = coverage_for("s", _msgs(["2026-11-01T00:00:00Z", "2026-11-03T00:00:00Z"]), [], manifest=MANIFEST)
    assert ev.status == "degraded"
    assert ev.gaps == [{"start": "2026-11-01T00:00:00Z", "end": "2026-11-03T00:00:00Z", "type": "observed_gap",
                        "recovered": True, "reason": "no records for 48h (expected cadence 24h)"}]


def test_reported_ongoing_outage():
    iss = [IngestIssue(line=5, severity="warning", message="source outage declared start=2026-11-02T00:00:00Z end=ongoing reason=gw down")]
    ev = coverage_for("s", _msgs(["2026-11-01T00:00:00Z"]), iss, manifest=MANIFEST)
    assert ev.status == "outage"
    assert ev.gaps[0]["type"] == "reported_outage" and ev.gaps[0]["end"] is None and not ev.gaps[0]["recovered"]


def test_register_outage_recovered_is_degraded_and_outside_interval_ignored():
    man = json.loads(json.dumps(MANIFEST))
    man["sources"]["s"]["outages"] = [
        {"start": "2026-11-01T02:00:00Z", "end": "2026-11-01T05:00:00Z", "reason": "throttled"},
        {"start": "2026-10-01T00:00:00Z", "end": "2026-10-02T00:00:00Z", "reason": "old"},
    ]
    ev = coverage_for("s", _msgs(["2026-11-01T00:00:00Z", "2026-11-01T10:00:00Z"]), [], manifest=man)
    assert ev.status == "degraded"
    assert [g["reason"] for g in ev.gaps] == ["throttled"] and ev.gaps[0]["recovered"]


def test_expected_counts_and_errors():
    man = json.loads(json.dumps(MANIFEST))
    man["sources"]["s"]["expected_messages_per_day"] = 100
    ev = coverage_for("s", _msgs(["2026-11-01T00:00:00Z", "2026-11-01T10:00:00Z"]), [], manifest=man)
    assert ev.expected_count == 100 and ev.status == "degraded"
    ev2 = coverage_for("s", _msgs(["2026-11-01T00:00:00Z"]), [IngestIssue(line=1, severity="error", message="bad")], manifest=MANIFEST)
    assert ev2.status == "degraded"


def test_unknown_source_default_and_filtering():
    msgs = _msgs(["2026-11-01T00:00:00Z"], source="other") + _msgs(["2026-11-01T00:00:00Z"], source="new")
    ev = coverage_for("new", msgs, [], manifest=MANIFEST)
    assert ev.status == "ok" and ev.observed_count == 1 and ev.last_success is None
    assert "not in coverage register" in ev.known_omissions[0]
    assert coverage_for("nothing", [], [], manifest="/nonexistent/sources.json").status == "ok"


def test_undated_records_noted():
    recs = parse_upload("x.txt", b"A: hi\nB: yo\n", "s").messages
    ev = coverage_for("s", recs, [], manifest=MANIFEST)
    assert ev.observed_count == 2 and ev.interval_start is None
    assert any("without a reliable event time" in o for o in ev.known_omissions)
