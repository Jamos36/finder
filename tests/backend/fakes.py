"""Small stand-ins for app.ingest / app.scoring / app.llm / app.policy that follow the
contract in docs/ARCHITECTURE.md, so backend tests don't depend on teammates' code."""
from __future__ import annotations

import hashlib
import json
import types
from pathlib import Path

from app.schemas import (ContextWindow, CoverageEvent, EvidenceSpan, IngestIssue, IngestResult,
                         KeywordHit, Message, PolicyLookup, ReviewCard, ScoreResult, Thread,
                         TrainReport)


def _h(*parts) -> str:
    return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:12]


# --------------------------------------------------------------------------- ingest

def make_ingest():
    store: dict[str, Message] = {}   # build_windows has no messages arg in the contract

    def parse_upload(filename: str, data: bytes, source_id: str) -> IngestResult:
        msgs, issues = [], []
        if filename.endswith(".jsonl"):
            for i, line in enumerate(data.decode("utf-8").splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    issues.append(IngestIssue(line=i, severity="error", message="bad json"))
                    continue
                msgs.append(Message(
                    message_id=r["message_id"], thread_id=r["thread_id"], source_id=source_id,
                    source_version=_h(line), seq=r.get("seq"), event_time=r.get("event_time"),
                    ingested_at="2026-12-08T00:00:00+00:00", speaker=r.get("speaker"),
                    text=r.get("text", ""), kind=r.get("kind", "message"),
                    send_status=r.get("send_status", "sent"), access_scope=r.get("access_scope", "general"),
                    action=r.get("action")))
        else:
            tid = Path(filename).stem
            for i, line in enumerate(data.decode("utf-8").splitlines(), 1):
                spk, _, text = line.partition(": ")
                msgs.append(Message(
                    message_id=f"{tid}-{i}", thread_id=tid, source_id=source_id,
                    source_version=_h(tid, i, line), seq=i, event_time=None,
                    ingested_at="2026-12-08T00:00:00+00:00", speaker=spk or None, text=text))
        return IngestResult(source_id=source_id, messages=msgs, issues=issues)

    def assemble_threads(messages):
        out: dict[str, Thread] = {}
        for m in messages:
            store[m.message_id] = m
            t = out.setdefault(m.thread_id, Thread(thread_id=m.thread_id, source_id=m.source_id, message_ids=[]))
            t.message_ids.append(m.message_id)
            if m.access_scope != "general":
                t.access_scope = m.access_scope
        return list(out.values())

    def build_windows(thread, max_tokens=384, stride_turns=2, messages=None):
        ws = []
        ids = thread.message_ids
        for i, mid in enumerate(ids):
            part = ids[max(0, i - 2): i + 1]
            ws.append(ContextWindow(
                window_id="W-" + _h(thread.thread_id, mid, *[store[x].source_version for x in part]),
                thread_id=thread.thread_id, target_message_id=mid, message_ids=part,
                cutoff_time=store[mid].event_time, missing_turns=0, token_estimate=10, truncated=False))
        return ws

    def coverage_for(source_id, messages, issues, manifest=None):
        bad = any(i.severity == "error" for i in issues)
        return CoverageEvent(
            source_id=source_id, interval_start=None, interval_end=None, expected_count=None,
            observed_count=len(messages),
            gaps=[{"start": None, "end": None, "reason": "parse errors"}] if bad else [],
            known_omissions=[], last_success=None, status="degraded" if bad else "ok")

    def load_manifest(path=None):
        """Minimal stand-in for app.ingest.load_manifest: empty register if absent/invalid."""
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8")) if path else {}
        except (OSError, ValueError):
            data = {}
        ns = types.SimpleNamespace
        return ns(demo_files=[ns(path=f["path"], source_id=f["source_id"]) for f in data.get("demo_files", [])],
                  sources={k: ns(owner=v.get("owner"), description=v.get("description"),
                                 expected_cadence_hours=v.get("expected_cadence_hours"))
                           for k, v in data.get("sources", {}).items()})

    return types.SimpleNamespace(parse_upload=parse_upload, assemble_threads=assemble_threads,
                                 build_windows=build_windows, coverage_for=coverage_for,
                                 redact_text=lambda t: (t, []), load_manifest=load_manifest)


# --------------------------------------------------------------------------- scoring

class KeywordPath:
    def __init__(self, keywords=None):
        self.keywords = keywords or ["private inbox", "export"]

    def match(self, window, messages_by_id):
        hits = []
        for mid in window.message_ids:
            text = messages_by_id[mid].text.lower()
            for k in self.keywords:
                i = text.find(k)
                if i >= 0:
                    hits.append(KeywordHit(message_id=mid, keyword=k, start=i, end=i + len(k)))
        return hits


class ModelScorer:
    version = "fake-1"
    kind = "fake"
    trained: list = []
    fail = False

    @classmethod
    def load(cls, models_dir):
        return cls()

    def score(self, window, messages_by_id):
        if ModelScorer.fail:
            raise RuntimeError("model down")
        text = messages_by_id[window.target_message_id].text.lower()
        p = 0.9 if "roster" in text else 0.1
        return ScoreResult(
            window_id=window.window_id, model_version=self.version, rubric_version="rubric-v1",
            scores={"needs_review": p, "routine": 1 - p, "insufficient_context": 0.0},
            decision="needs_review" if p > 0.5 else "routine", reason="fake")

    def train(self, examples, models_dir):
        ModelScorer.trained = list(examples)
        return TrainReport(model_version="fake-2", trained_at="2026-12-08T00:00:00+00:00",
                           n_examples=len(examples), label_counts={"needs_review": len(examples)},
                           metrics={})


def make_scoring():
    ModelScorer.trained, ModelScorer.fail = [], False
    return types.SimpleNamespace(KeywordPath=KeywordPath, ModelScorer=ModelScorer)


# --------------------------------------------------------------------------- llm / policy

def make_llm(fail: bool = False):
    def prepare_card(window, messages_by_id, score, keyword_hits, policy_lookup):
        if fail:
            raise RuntimeError("llm exploded")
        ev = [EvidenceSpan(evidence_id=f"E{i}", message_id=h.message_id, start=h.start, end=h.end,
                           text=messages_by_id[h.message_id].text[h.start:h.end], role="supporting",
                           speaker=messages_by_id[h.message_id].speaker)
              for i, h in enumerate(keyword_hits)]
        tgt = messages_by_id[window.target_message_id]
        return ReviewCard(
            reason="A requests external delivery", target_speaker=tgt.speaker, comm_acts={},
            referenced_action=None, action_status="unknown", evidence=ev, counterevidence=[],
            open_question="Was the roster restricted?", unknowns=[], rule_status=policy_lookup.status,
            policy_refs=policy_lookup.clauses, llm_status="disabled", generator="extractive-v1")
    return types.SimpleNamespace(prepare_card=prepare_card)


def make_policy():
    return types.SimpleNamespace(
        load_policies=lambda policy_dir: [],
        applicable_clauses=lambda policies, event_time, scope, query_text: PolicyLookup(status="no_policy_supplied"))
