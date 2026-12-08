"""Shared helpers for ingest unit tests."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEMO = ROOT / "data" / "demo"


@pytest.fixture(scope="session")
def demo_manifest() -> dict:
    return json.loads((DEMO / "sources.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def demo_loaded(demo_manifest):
    """Parse every demo file in load order. Returns (results_by_path, messages_by_source, issues_by_source)."""
    from app.ingest import parse_upload

    results, msgs, issues = {}, {}, {}
    for f in demo_manifest["demo_files"]:
        path = DEMO / f["path"]
        r = parse_upload(path.name, path.read_bytes(), f["source_id"])
        results[f["path"]] = r
        msgs.setdefault(f["source_id"], []).extend(r.messages)
        issues.setdefault(f["source_id"], []).extend(r.issues)
    return results, msgs, issues
