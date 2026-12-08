from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.schemas import ContextWindow, Message  # noqa: E402


def build(turns: list[dict], missing_turns: int = 0, truncated: bool = False, target: int | None = None):
    """turns: [{spk, text, status?, quoted_from?, kind?, action?, event_time?, flags?}] -> (window, messages_by_id)"""
    msgs: dict[str, Message] = {}
    ids = []
    for i, t in enumerate(turns):
        mid = t.get("id", f"msg-{i + 1}")
        msgs[mid] = Message(
            message_id=mid, thread_id="th-1", source_id="test", source_version=f"v{i}", seq=i,
            event_time=t.get("event_time", "2026-08-03T09:00:00Z"), ingested_at="2026-08-04T00:00:00Z",
            speaker=t.get("spk"), text=t.get("text", ""), kind=t.get("kind", "message"),
            send_status=t.get("status", "sent"), quoted_from=t.get("quoted_from"), action=t.get("action"),
            flags=t.get("flags", []),
        )
        ids.append(mid)
    tgt = ids[target] if target is not None else ids[-1]
    win = ContextWindow(window_id="w-1", thread_id="th-1", target_message_id=tgt, message_ids=ids,
                        cutoff_time=None, missing_turns=missing_turns, token_estimate=50, truncated=truncated)
    return win, msgs


@pytest.fixture(autouse=True)
def _no_ollama(monkeypatch):
    from app.config import get_settings

    for k in ("OLLAMA_URL", "OLLAMA_TIMEOUT", "OLLAMA_MODEL", "LLM_MODEL", "LLM_TIMEOUT", "LLM_ALLOW_HOSTED"):
        monkeypatch.delenv(k, raising=False)
    get_settings.cache_clear()          # settings are cached app-wide; env changed above
    yield
    get_settings.cache_clear()


@pytest.fixture
def make_window():
    return build


@pytest.fixture(scope="session")
def policy_dir():
    return ROOT / "policies"
