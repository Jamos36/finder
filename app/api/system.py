"""Health, identity, sources/ingest, demo, policies, model and stats routes."""
from __future__ import annotations

import logging
import re
import statistics
import time
from datetime import datetime
from pathlib import PurePath
from typing import Any

from pydantic import BaseModel, ValidationError

from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from app import __version__, db, pipeline, repository as repo
from app.api.deps import current_analyst
from app.api.models import (AnalystEntry, HealthResponse, LlmHealth, MeResponse, ModelInfo,
                            ResetResponse, StatsResponse)
from app.config import get_settings
from app.pipeline import DemoLoadSummary, IngestSummary
from app.repository import DomainError, SourceRecord
from app.schemas import Policy, TrainReport

log = logging.getLogger(__name__)
router = APIRouter()

_SOURCE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_LLM_HEALTH_TTL = 15.0          # seconds; llm_health() makes a network probe
_llm_cache: dict[str, Any] = {}


def _llm_health() -> LlmHealth:
    """The LLM module's own health check (it owns the config and the probe), cached briefly.
    If the module itself is unavailable, report what the settings say, unreachable."""
    now = time.monotonic()
    if "health" in _llm_cache and now - _llm_cache["at"] < _LLM_HEALTH_TTL:
        return _llm_cache["health"]
    try:
        raw = pipeline._mod("llm").llm_health()
        h = LlmHealth.model_validate(raw.model_dump() if isinstance(raw, BaseModel) else raw)
    except Exception:
        log.warning("LLM health check unavailable", exc_info=True)
        s = get_settings()
        enabled = bool(s.llm_model or s.ollama_url)
        h = LlmHealth(enabled=enabled, reachable=False,
                      model=(s.llm_model or s.ollama_model) if enabled else None)
    _llm_cache.update(at=now, health=h)
    return h


def _model_info() -> ModelInfo:
    """The scorer's own model card (open-ended; `ModelScorer.card`) plus training info."""
    scorer = pipeline.get_scorer()
    info: dict[str, Any] = {}
    if scorer is not None:
        card = getattr(scorer, "card", None)
        card = card() if callable(card) else card
        if isinstance(card, BaseModel):
            card = card.model_dump()
        if isinstance(card, dict):
            info = dict(card)
        info.setdefault("version", getattr(scorer, "version", None) or getattr(scorer, "model_version", None))
        info.setdefault("kind", getattr(scorer, "kind", None))
    else:
        info = {"version": None, "kind": None, "error": pipeline.scorer_error() or "unavailable"}
    with db.connection() as conn:
        raw = repo.get_meta(conn, "last_train_report")
        info["analyst_label_counts"] = repo.label_counts(conn)
    try:
        info["last_train_report"] = TrainReport.model_validate(raw) if raw else None
    except ValidationError:
        log.warning("stored training report does not match the current schema; not shown")
        info["last_train_report"] = None
    return ModelInfo.model_validate(info)


@router.get("/health", response_model=HealthResponse)
def health():
    m = _model_info()
    return HealthResponse(
        status="ok",
        version=__version__,
        loading=pipeline.is_loading(),   # demo load / replay still running in background
        llm=_llm_health(),
        model={"version": m.version, "kind": m.kind},
        policies=len(pipeline.load_policies()),   # cached; refreshed by ingest/demo/reset
    )


@router.get("/me", response_model=MeResponse)
def me(analyst: str = Depends(current_analyst)):
    return MeResponse(analyst=analyst, scopes=get_settings().scopes_for(analyst))


@router.get("/analysts", response_model=list[AnalystEntry])
def analysts(analyst: str = Depends(current_analyst)):
    """Known analyst names for the identity picker: configured ones plus anyone who has
    acted on a case. (MVP identity is self-declared; see deps.current_analyst.)"""
    s = get_settings()
    names = {"analyst1", *s.analyst_scopes}
    with db.connection() as conn:
        names |= {r[0] for r in conn.execute(
            "SELECT DISTINCT actor FROM case_history WHERE actor != 'system'")}
        names |= {r[0] for r in conn.execute("SELECT DISTINCT assignee FROM cases WHERE assignee IS NOT NULL")}
    return [AnalystEntry(analyst=n, scopes=s.scopes_for(n)) for n in sorted(names)]


@router.get("/sources", response_model=list[SourceRecord])
def sources(analyst: str = Depends(current_analyst)):
    with db.connection() as conn:
        return repo.list_sources(conn)


@router.post("/ingest", response_model=IngestSummary)
async def ingest(request: Request, analyst: str = Depends(current_analyst)):
    s = get_settings()
    form = await request.form(max_files=s.max_upload_files, max_fields=20)
    source_id = str(form.get("source_id") or "").strip()
    if not _SOURCE_RE.match(source_id):
        raise DomainError("source_id is required (letters, digits, '_', '.', '-'; max 64).",
                          code="invalid_source_id")
    uploads = [u for u in form.getlist("files") + form.getlist("files[]") if isinstance(u, UploadFile)]
    if not uploads:
        raise DomainError("Attach at least one .txt or .jsonl file as 'files'.", code="no_files")
    files: list[tuple[str, bytes]] = []
    for up in uploads:
        name = PurePath(up.filename or "upload.txt").name  # never trust client paths
        if PurePath(name).suffix.lower() not in pipeline.ALLOWED_UPLOAD_SUFFIXES:
            raise DomainError(f"Unsupported file type for '{name}'. Use .txt or .jsonl.",
                              code="unsupported_file")
        data = await up.read(s.max_upload_bytes + 1)
        if len(data) > s.max_upload_bytes:
            raise DomainError(f"'{name}' exceeds the {s.max_upload_bytes // (1024 * 1024)} MB limit.",
                              code="file_too_large", status=413)
        files.append((name, data))
    log.info("ingest by %s: %d file(s) for source %s", analyst, len(files), source_id)
    return await run_in_threadpool(pipeline.run_ingest, files, source_id)


@router.post("/demo/load", response_model=DemoLoadSummary)
def demo_load(analyst: str = Depends(current_analyst)):
    return pipeline.load_demo()


@router.post("/reset", response_model=ResetResponse)
def reset(analyst: str = Depends(current_analyst)):
    if not get_settings().allow_reset:
        raise DomainError("Reset is disabled on this deployment.", code="reset_disabled", status=403)
    log.warning("database reset by %s", analyst)
    pipeline.reset()
    return ResetResponse(status="reset")


@router.get("/policies", response_model=list[Policy])
def policies(analyst: str = Depends(current_analyst)):
    return pipeline.load_policies(refresh=True)   # explicit view: re-read the directory


@router.get("/model", response_model=ModelInfo)
def model(analyst: str = Depends(current_analyst)):
    return _model_info()


@router.post("/model/train", response_model=TrainReport)
def model_train(analyst: str = Depends(current_analyst)):
    log.info("model retrain requested by %s", analyst)
    try:
        return pipeline.train_model()
    except DomainError:
        raise
    except ValidationError:
        # An internal schema bug, not a user error: never echo validation details (they can
        # contain input values) to the client.
        log.exception("model training produced an invalid result")
        raise DomainError("Training failed because of an internal error.", code="internal_error",
                          status=500)
    except ValueError as e:
        # e.g. too few labels; the ML module's message is meant for the user.
        raise DomainError(str(e)[:300] or "Training failed.", code="train_failed")


@router.get("/stats", response_model=StatsResponse)
def stats(analyst: str = Depends(current_analyst)):
    with db.connection() as conn:
        by_status = repo.status_counts(conn)
        by_route = repo.decision_counts(conn)
        llm = repo.card_llm_status_counts(conn)
        times = repo.all_resolution_times(conn)
        by_path = {r[0]: r[1] for r in conn.execute(
            "SELECT trigger_path, COUNT(*) FROM alerts GROUP BY trigger_path")}
        label_count = conn.execute("SELECT COUNT(*) FROM labels").fetchone()[0]
        mine_open = conn.execute(
            "SELECT COUNT(*) FROM cases WHERE assignee=? AND status != 'resolved'", (analyst,)).fetchone()[0]
    minutes = []
    for created, resolved in times:
        try:
            minutes.append((datetime.fromisoformat(resolved) - datetime.fromisoformat(created)).total_seconds() / 60)
        except (TypeError, ValueError):
            pass
    return StatsResponse(
        cases_total=sum(by_status.values()),
        by_status=by_status,
        by_route=by_route,
        alerts_by_path=by_path,
        llm_status=llm,
        llm_fallback={k: v for k, v in llm.items() if k != "ok"},
        llm_fallbacks=sum(v for k, v in llm.items() if k != "ok"),
        mine_open=mine_open,
        labels=label_count,
        median_minutes_to_disposition=round(statistics.median(minutes), 1) if minutes else None,
    )
