from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402

import fakes  # noqa: E402


def jsonl(*rows: dict) -> bytes:
    return ("\n".join(json.dumps(r) for r in rows) + "\n").encode()


# A request, a refusal by the second speaker, then an unrelated routine thread,
# a click-only sharing event, and a restricted HR thread.
T1 = [
    {"message_id": "m1", "thread_id": "t1", "seq": 1, "event_time": "2026-11-01T09:00:00Z",
     "speaker": "A", "text": "Send the roster to my private inbox."},
    {"message_id": "m2", "thread_id": "t1", "seq": 2, "event_time": "2026-11-01T09:01:00Z",
     "speaker": "B", "text": "I won't. Use the approved portal."},
]
T2 = [{"message_id": "m3", "thread_id": "t2", "seq": 1, "event_time": "2026-11-01T10:00:00Z",
       "speaker": "C", "text": "Lunch at noon?"}]
T3 = [{"message_id": "a1", "thread_id": "t3", "seq": 1, "event_time": "2026-11-02T08:00:00Z",
       "speaker": "D", "text": "", "kind": "action",
       "action": {"type": "external_share", "actor": "D", "object": "q3.xlsx", "destination": "gmail.com"}}]
T4 = [{"message_id": "h1", "thread_id": "t4", "seq": 1, "event_time": "2026-11-03T08:00:00Z",
       "speaker": "E", "text": "Please export the HR roster", "access_scope": "restricted-hr"}]


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Isolated data dir + fake teammate modules. Returns a callable to build a client."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "var"))
    monkeypatch.setenv("DEMO_DIR", str(tmp_path / "demo"))
    monkeypatch.setenv("POLICY_DIR", str(tmp_path / "policies"))
    monkeypatch.setenv("AUTO_LOAD_DEMO", "0")
    monkeypatch.delenv("OLLAMA_URL", raising=False)
    monkeypatch.delenv("ANALYST_SCOPES", raising=False)
    monkeypatch.setitem(sys.modules, "app.ingest", fakes.make_ingest())
    monkeypatch.setitem(sys.modules, "app.scoring", fakes.make_scoring())
    monkeypatch.setitem(sys.modules, "app.llm", fakes.make_llm())
    monkeypatch.setitem(sys.modules, "app.policy", fakes.make_policy())

    from app import config, pipeline
    config.get_settings.cache_clear()
    pipeline.reset_caches()
    clients = []

    def make(wait: bool = True, **extra_env):
        for k, v in extra_env.items():
            monkeypatch.setenv(k, v)
        config.get_settings.cache_clear()
        from app.main import app
        c = TestClient(app, raise_server_exceptions=False)
        c.__enter__()
        if wait:
            pipeline.wait_until_idle()  # startup data load runs in a background thread
        clients.append(c)
        return c

    yield make
    for c in clients:
        c.__exit__(None, None, None)
    config.get_settings.cache_clear()
    pipeline.reset_caches()


@pytest.fixture
def client(env):
    return env()


def upload(client, rows_or_bytes, source_id="mail", name="batch.jsonl", analyst="analyst1"):
    data = rows_or_bytes if isinstance(rows_or_bytes, bytes) else jsonl(*rows_or_bytes)
    return client.post("/api/ingest", files=[("files", (name, data, "application/octet-stream"))],
                       data={"source_id": source_id}, headers={"X-Analyst": analyst})


def case_for(client, thread_id, analyst="analyst1"):
    q = client.get("/api/queue", params={"status": "all"}, headers={"X-Analyst": analyst}).json()
    matches = [c for c in q if c["thread_id"] == thread_id]
    return matches[0] if matches else None
