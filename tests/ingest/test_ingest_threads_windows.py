import json

import pytest

from app.ingest import assemble_threads, build_windows, parse_upload


def _jsonl(records, source="src"):
    data = ("\n".join(json.dumps(r) for r in records) + "\n").encode()
    return parse_upload("x.jsonl", data, source).messages


def _txt(s, source="src"):
    return parse_upload("x.txt", s.encode(), source).messages


def test_order_by_seq_then_time_then_file():
    msgs = _jsonl([
        {"message_id": "b", "thread_id": "S", "seq": 2, "text": "2", "timestamp": "2026-11-01T00:00:00Z"},
        {"message_id": "a", "thread_id": "S", "seq": 1, "text": "1", "timestamp": "2026-11-02T00:00:00Z"},
        {"message_id": "y", "thread_id": "E", "text": "late", "timestamp": "2026-11-02T00:00:00Z"},
        {"message_id": "x", "thread_id": "E", "text": "early", "timestamp": "2026-11-01T00:00:00+01:00"},
        {"message_id": "q", "thread_id": "F", "text": "first", "timestamp": "2026-11-02T00:00:00Z"},
        {"message_id": "p", "thread_id": "F", "text": "second"},
    ])
    t = {th.thread_id: th for th in assemble_threads(msgs)}
    assert t["S"].message_ids == ["a", "b"] and "order_by_seq" in t["S"].flags
    assert t["E"].message_ids == ["x", "y"] and "order_by_event_time" in t["E"].flags
    assert t["F"].message_ids == ["q", "p"] and "order_by_file" in t["F"].flags
    assert [th.thread_id for th in assemble_threads(msgs)] == ["S", "E", "F"]


def test_missing_turns_seq_holes_and_markers_not_double_counted():
    msgs = _jsonl([
        {"message_id": "1", "thread_id": "T", "seq": 1, "text": "a"},
        {"message_id": "4", "thread_id": "T", "seq": 4, "text": "b", "missing_before": 1},  # hole of 2 wins
        {"message_id": "5", "thread_id": "T", "seq": 5, "text": "c", "missing_before": 3},  # marker of 3
    ])
    (t,) = assemble_threads(msgs)
    assert t.missing_turns == 5 and "missing_turns" in t.flags
    txt = _txt("# thread: Q\nA: x\n[missing turn]\nB: y\n[missing turns: 2]\n")
    (q,) = assemble_threads(txt)
    assert q.missing_turns == 3


def test_scope_and_flags():
    msgs = _jsonl([
        {"message_id": "1", "thread_id": "T", "text": "a", "access_scope": "general"},
        {"message_id": "2", "thread_id": "T", "text": "b", "access_scope": "restricted-hr", "send_status": "draft"},
        {"message_id": "3", "thread_id": "T", "kind": "action", "action": {"type": "share"}},
    ])
    (t,) = assemble_threads(msgs)
    assert t.access_scope == "restricted-hr" and "mixed_scope" in t.flags
    for f in ("has_drafts", "has_unknown_speaker", "has_action_records", "has_unknown_send_status"):
        assert f in t.flags
    msgs2 = _jsonl([{"message_id": "1", "thread_id": "U", "text": "a", "access_scope": "restricted-hr"},
                    {"message_id": "2", "thread_id": "U", "text": "b", "access_scope": "restricted-legal"}])
    assert assemble_threads(msgs2)[0].access_scope == "restricted-hr+restricted-legal"


def test_duplicates_collapse_across_deliveries():
    rec = {"message_id": "1", "thread_id": "T", "text": "a"}
    msgs = _jsonl([rec]) + _jsonl([rec, {"message_id": "2", "thread_id": "T", "text": "b"}])
    (t,) = assemble_threads(msgs)
    assert t.message_ids == ["1", "2"] and "duplicate_records_collapsed" in t.flags
    assert "_ingest_messages" not in t.model_dump()


def _long_thread(n=50, words=12):
    body = "\n".join(f"[2026-11-20T08:{i:02d}:00Z] {'AB'[i % 2]}: " + " ".join(["word"] * words) + f" turn{i+1}"
                     for i in range(n))
    return _txt("# thread: L\n" + body)


def test_one_window_per_turn_including_actions():
    msgs = _jsonl([
        {"message_id": "1", "thread_id": "T", "seq": 1, "text": "hello"},
        {"message_id": "2", "thread_id": "T", "seq": 2, "kind": "action", "action": {"type": "share"}},
    ])
    (t,) = assemble_threads(msgs)
    ws = build_windows(t)
    assert [w.target_message_id for w in ws] == ["1", "2"]
    assert ws[1].message_ids == ["1", "2"] and not ws[1].truncated


def test_long_thread_windows_never_include_future_and_overlap():
    msgs = _long_thread()
    (t,) = assemble_threads(msgs)
    ws = build_windows(t, max_tokens=100)
    assert len(ws) == 50
    order = {mid: i for i, mid in enumerate(t.message_ids)}
    for w in ws:
        ti = order[w.target_message_id]
        assert w.message_ids[-1] == w.target_message_id
        assert all(order[m] <= ti for m in w.message_ids)
        assert w.token_estimate <= 100
        assert w.truncated == (len(w.message_ids) < ti + 1)
        assert w.cutoff_time == msgs[ti].event_time
    assert not ws[0].truncated and ws[-1].truncated
    assert set(ws[-1].message_ids) & set(ws[-2].message_ids)  # overlapping


def test_parent_and_quoted_prioritised_and_target_always_kept():
    recs = [{"message_id": "p", "thread_id": "T", "seq": 1, "text": "the parent"}]
    recs += [{"message_id": f"f{i}", "thread_id": "T", "seq": i + 2, "text": " ".join(["filler"] * 20)}
             for i in range(10)]
    recs.append({"message_id": "t", "thread_id": "T", "seq": 12, "text": "reply", "parent_id": "p"})
    recs.append({"message_id": "big", "thread_id": "T", "seq": 13, "text": " ".join(["w"] * 500)})
    (t,) = assemble_threads(_jsonl(recs))
    ws = {w.target_message_id: w for w in build_windows(t, max_tokens=80)}
    w = ws["t"]
    assert w.message_ids[0] == "p" and w.message_ids[-1] == "t" and w.truncated
    big = ws["big"]
    assert big.message_ids == ["big"] and big.truncated and big.token_estimate > 80


def test_window_missing_turns_and_ids_deterministic():
    msgs = _txt("# thread: Q\nA: x\n[missing turn]\nB: y\nA: z\n")
    (t,) = assemble_threads(msgs)
    ws = build_windows(t)
    assert [w.missing_turns for w in ws] == [0, 1, 1]
    (t2,) = assemble_threads(_txt("# thread: Q\nA: x\n[missing turn]\nB: y\nA: z\n"))
    assert [w.window_id for w in build_windows(t2)] == [w.window_id for w in ws]
    (t3,) = assemble_threads(_txt("# thread: Q\nA: x\n[missing turn]\nB: y (edited)\nA: z\n"))
    ids3 = [w.window_id for w in build_windows(t3)]
    assert ids3[0] == ws[0].window_id and ids3[1] != ws[1].window_id


def test_build_windows_with_explicit_messages_and_errors():
    from app.schemas import Thread
    msgs = _txt("# thread: Q\nA: x\nB: y\n")
    t = Thread(thread_id="Q", source_id="src", message_ids=[m.message_id for m in msgs])
    with pytest.raises(ValueError):
        build_windows(t)
    assert len(build_windows(t, messages=msgs)) == 2
    assert len(build_windows(t, messages={m.message_id: m for m in msgs})) == 2
    with pytest.raises(ValueError):
        build_windows(t, max_tokens=0, messages=msgs)
