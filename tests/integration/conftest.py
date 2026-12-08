"""Integration fixtures: run the real FastAPI app in-process against a temp DATA_DIR.

Config may be read at import time, so each client gets a fresh import of the `app`
package with the environment set first.
"""
from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

DEFAULT_ANALYST = "analyst1"


def _purge_app_modules() -> None:
    for name in list(sys.modules):
        if name == "app" or name.startswith("app."):
            del sys.modules[name]


class Api:
    """Thin wrapper adding X-Analyst and error-friendly helpers."""

    def __init__(self, client: TestClient, analyst: str = DEFAULT_ANALYST):
        self.client = client
        self.analyst = analyst

    def _h(self, analyst):
        return {"X-Analyst": analyst or self.analyst}

    def get(self, path, analyst=None, **kw):
        return self.client.get(path, headers=self._h(analyst), **kw)

    def post(self, path, json=None, analyst=None, **kw):
        return self.client.post(path, json=json, headers=self._h(analyst), **kw)

    def ok(self, resp, status=200):
        assert resp.status_code == status, f"{resp.request.method} {resp.request.url} -> {resp.status_code}: {resp.text[:800]}"
        return resp.json()

    # convenience
    def queue(self, status="all", q=None):
        params = {"status": status}
        if q:
            params["q"] = q
        return self.ok(self.get("/api/queue", params=params))

    def case(self, case_id, analyst=None):
        return self.ok(self.get(f"/api/cases/{case_id}", analyst=analyst))

    def ingest(self, files: list[tuple[str, bytes]], source_id: str, analyst=None):
        multipart = [("files", (name, data, "application/octet-stream")) for name, data in files]
        return self.client.post("/api/ingest", files=multipart, data={"source_id": source_id},
                                headers=self._h(analyst))


@pytest.fixture
def make_api(tmp_path, monkeypatch):
    """Factory: make_api(policy_dir=None, ollama_url=None, extra_env=None) -> Api (app started)."""
    opened = []
    # Snapshot already-imported app modules so other test packages (tests/ml etc.) get
    # their exact module objects back afterwards (pickling relies on identity).
    saved = {k: v for k, v in sys.modules.items() if k == "app" or k.startswith("app.")}

    def _make(policy_dir: str | None = None, ollama_url: str | None = None, extra_env: dict | None = None,
              auto_demo: bool = False):
        data_dir = tmp_path / f"var{len(opened)}"
        data_dir.mkdir()
        monkeypatch.setenv("DATA_DIR", str(data_dir))
        monkeypatch.setenv("POLICY_DIR", str(policy_dir or (ROOT / "policies")))
        monkeypatch.setenv("AUTO_LOAD_DEMO", "1" if auto_demo else "0")
        monkeypatch.setenv("ANALYST_SCOPES", '{"analyst2": ["general", "restricted-hr"]}')
        for k in ("DEMO_DIR", "WEB_DIR", "OLLAMA_MODEL"):
            monkeypatch.delenv(k, raising=False)
        if ollama_url:
            monkeypatch.setenv("OLLAMA_URL", ollama_url)
        else:
            monkeypatch.delenv("OLLAMA_URL", raising=False)
        for k, v in (extra_env or {}).items():
            monkeypatch.setenv(k, v)
        _purge_app_modules()
        main = importlib.import_module("app.main")
        client = TestClient(main.app, raise_server_exceptions=False)
        client.__enter__()
        opened.append(client)
        return Api(client)

    yield _make
    for c in opened:
        try:
            c.__exit__(None, None, None)
        except Exception:
            pass
    _purge_app_modules()
    sys.modules.update(saved)


@pytest.fixture
def api(make_api):
    """App with bundled policies, LLM disabled, empty DB."""
    return make_api()


@pytest.fixture
def demo_api(make_api):
    """App with demo fixtures loaded."""
    a = make_api()
    a.demo_summary = a.ok(a.post("/api/demo/load"))
    return a


# --------------------------------------------------------------------------- helpers

def case_for_thread(api: "Api", thread_id: str, analyst: str | None = None):
    """Return the CaseDetail for a thread, or None if no case was opened."""
    matches = [c for c in api.queue("all") if c["thread_id"] == thread_id]
    assert len(matches) <= 1, f"thread {thread_id} produced {len(matches)} cases (expected one case per incident)"
    return api.case(matches[0]["case_id"], analyst=analyst) if matches else None


def require_case(api: "Api", thread_id: str, analyst: str | None = None) -> dict:
    c = case_for_thread(api, thread_id, analyst)
    assert c is not None, f"no case opened for thread {thread_id}; queue threads: " \
                          f"{sorted(x['thread_id'] for x in api.queue('all'))}"
    return c


def span_ids(spans) -> set[str]:
    return {s["message_id"] for s in spans or []}


def route_of(case: dict) -> str | None:
    d = case.get("model_decision") or {}
    return d.get("decision") or case.get("routing_target")


def audit_rows(api: "Api", **where) -> list[dict]:
    import sqlite3
    conn = sqlite3.connect(Path(os.environ["DATA_DIR"]) / "triage.db")
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM access_audit ORDER BY rowid")]
    finally:
        conn.close()
    return [r for r in rows if all(r.get(k) == v for k, v in where.items())]
