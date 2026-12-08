"""Thread assembly and context windows (PRD §4.2–4.3, §9 context-window contract)."""
from __future__ import annotations

from collections import OrderedDict
from typing import Iterable, Mapping, Optional, Union

from app.schemas import ContextWindow, Message, Thread

from ._util import aware, estimate_tokens, stable_hash
from .redact import REDACTION_VERSION



def _flag_int(flags: Iterable[str], prefix: str) -> int:
    for f in flags:
        if f.startswith(prefix):
            try:
                return int(f[len(prefix):])
            except ValueError:
                return 1
    return 0


def explicit_missing_before(m: Message) -> int:
    n = _flag_int(m.flags, "missing_turns=")
    if not n and "missing_preceding_turn" in m.flags:
        n = 1
    return n


def explicit_missing_after(m: Message) -> int:
    n = _flag_int(m.flags, "missing_following_turns=")
    if not n and "missing_following_turn" in m.flags:
        n = 1
    return n


def missing_before_map(ordered: list[Message]) -> dict[str, int]:
    """Known missing turns immediately before each message: max(explicit marker, seq hole)."""
    out: dict[str, int] = {}
    prev_seq: Optional[int] = None
    for m in ordered:
        hole = 0
        if m.seq is not None and prev_seq is not None and m.seq > prev_seq + 1:
            hole = m.seq - prev_seq - 1
        out[m.message_id] = max(hole, explicit_missing_before(m))
        if m.seq is not None:
            prev_seq = m.seq
    return out


def _order(msgs: list[Message]) -> tuple[list[Message], str]:
    """Order by source seq if every record has one, else by reliable (tz-aware) event time
    if every record has one, else keep file/delivery order. Sorts are stable."""
    if all(m.seq is not None for m in msgs):
        return sorted(msgs, key=lambda m: m.seq), "order_by_seq"
    times = [aware(m.event_time) for m in msgs]
    if all(t is not None for t in times):
        idx = {id(m): t for m, t in zip(msgs, times)}
        return sorted(msgs, key=lambda m: idx[id(m)]), "order_by_event_time"
    return list(msgs), "order_by_file"


def _thread_scope(scopes: set[str]) -> tuple[str, bool]:
    if len(scopes) <= 1:
        return (next(iter(scopes)) if scopes else "general"), False
    restricted = sorted(s for s in scopes if s != "general")
    # Fail closed: a mixed thread needs every restricted scope it contains.
    return "+".join(restricted), True


def assemble_threads(messages: list[Message]) -> list[Thread]:
    """Group messages into ordered threads. Threads are returned in first-seen order."""
    groups: "OrderedDict[str, list[Message]]" = OrderedDict()
    seen: dict[str, Message] = {}
    collapsed: set[str] = set()
    for m in messages:
        if m.message_id in seen:
            # Same record delivered twice (or a later version): keep the latest delivery.
            collapsed.add(m.thread_id)
            old = seen[m.message_id]
            lst = groups[old.thread_id]
            lst[lst.index(old)] = m
            seen[m.message_id] = m
            continue
        seen[m.message_id] = m
        groups.setdefault(m.thread_id, []).append(m)

    threads: list[Thread] = []
    for thread_id, msgs in groups.items():
        ordered, how = _order(msgs)
        gaps = missing_before_map(ordered)
        missing = sum(gaps.values()) + sum(explicit_missing_after(m) for m in ordered)
        scope, mixed = _thread_scope({m.access_scope for m in ordered})
        flags = [how]
        if how == "order_by_file" and any(m.seq is not None for m in ordered):
            flags.append("partial_seq")
        if missing:
            flags.append("missing_turns")
        if mixed:
            flags.append("mixed_scope")
        if thread_id in collapsed:
            flags.append("duplicate_records_collapsed")
        if len({m.source_id for m in ordered}) > 1:
            flags.append("multi_source")
        if any(m.speaker is None for m in ordered):
            flags.append("has_unknown_speaker")
        if any(m.send_status == "draft" for m in ordered):
            flags.append("has_drafts")
        if any(m.kind == "message" and m.send_status == "unknown" for m in ordered):
            flags.append("has_unknown_send_status")
        if any(m.kind == "action" for m in ordered):
            flags.append("has_action_records")
            if all(m.kind == "action" for m in ordered):
                flags.append("action_only")
        if any("key_derived" in m.flags for m in ordered):
            flags.append("key_derived")
        t = Thread(thread_id=thread_id, source_id=ordered[0].source_id,
                   message_ids=[m.message_id for m in ordered], access_scope=scope,
                   missing_turns=missing, flags=flags)
        # Pydantic PrivateAttr (never serialized by model_dump): lets `build_windows(thread)`
        # work with the contract signature in the same process.
        t._ingest_messages = {m.message_id: m for m in ordered}
        threads.append(t)
    return threads


def render_for_tokens(m: Message) -> str:
    if m.kind == "action" and m.action:
        a = m.action
        return " ".join(str(a.get(k) or "") for k in ("type", "actor", "object", "destination"))
    return m.text


def build_windows(thread: Thread, max_tokens: int = 384, stride_turns: int = 2,
                  messages: Optional[Union[Mapping[str, Message], Iterable[Message]]] = None
                  ) -> list[ContextWindow]:
    """One window per target turn (messages and action records), in thread order.

    Context priority under the budget: target > parent (if earlier) > quoted message (if
    an earlier message id) > nearest preceding turns, walking back contiguously. Messages
    after the target are never included. `truncated` is True when any earlier turn of the
    thread is not in the window. Consecutive windows on long threads overlap because each
    is anchored on its own target and filled backwards.

    `stride_turns` is accepted for contract compatibility; every turn is a target (PRD §4.3
    scores each new target turn), so it does not skip targets. `messages` is optional when
    the thread came from `assemble_threads` in this process; otherwise pass the messages.
    """
    if max_tokens < 1:
        raise ValueError("max_tokens must be positive")
    if stride_turns < 1:
        raise ValueError("stride_turns must be >= 1")
    if messages is None:
        by_id = thread._ingest_messages
        if by_id is None:
            raise ValueError("build_windows needs messages for a Thread not produced by assemble_threads")
    elif isinstance(messages, Mapping):
        by_id = dict(messages)
    else:
        by_id = {m.message_id: m for m in messages}
    missing_ids = [i for i in thread.message_ids if i not in by_id]
    if missing_ids:
        raise ValueError(f"messages missing for ids: {missing_ids[:5]}")

    ordered = [by_id[i] for i in thread.message_ids]
    pos = {m.message_id: i for i, m in enumerate(ordered)}
    tokens = [estimate_tokens(render_for_tokens(m)) for m in ordered]
    gaps = missing_before_map(ordered)

    windows: list[ContextWindow] = []
    for ti, target in enumerate(ordered):
        chosen = {ti}
        budget = tokens[ti]

        def try_add(i: int) -> bool:
            nonlocal budget
            if i in chosen:
                return True
            if budget + tokens[i] > max_tokens:
                return False
            chosen.add(i)
            budget += tokens[i]
            return True

        for ref in (target.parent_id, target.quoted_from):
            if ref and ref in pos and pos[ref] < ti:
                try_add(pos[ref])
        for i in range(ti - 1, -1, -1):
            if not try_add(i):
                break

        idxs = sorted(chosen)
        ids = [ordered[i].message_id for i in idxs]
        truncated = len(idxs) < ti + 1
        missing = sum(gaps[ordered[i].message_id] for i in idxs)
        versions = [(ordered[i].message_id, ordered[i].source_version) for i in idxs]
        wid = "w-" + stable_hash(thread.thread_id, target.message_id, versions, max_tokens,
                                 REDACTION_VERSION)
        windows.append(ContextWindow(
            window_id=wid, thread_id=thread.thread_id, target_message_id=target.message_id,
            message_ids=ids, cutoff_time=target.event_time, missing_turns=missing,
            token_estimate=budget, truncated=truncated, redaction_version=REDACTION_VERSION,
        ))
    return windows
