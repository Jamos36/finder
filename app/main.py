"""FastAPI entry point: `uvicorn app.main:app --port 8020`."""
from __future__ import annotations

import logging
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from app import __version__, db, pipeline, repository as repo
from app.api import router as api_router
from app.api.deps import install_error_handlers
from app.config import get_settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")

PLACEHOLDER = """<!doctype html><html><head><meta charset="utf-8"><title>Comms Triage</title></head>
<body style="font-family:system-ui;max-width:40rem;margin:3rem auto">
<h1>Comms Triage API is running</h1>
<p>The web UI is not installed. The JSON API is at <code>/api</code>
(try <a href="/api/health">/api/health</a> or <a href="/api/queue">/api/queue</a>).</p>
</body></html>"""


def load_initial_data() -> None:
    """Replay interrupted work and auto-load the demo. Runs in a background thread so a slow
    LLM endpoint never keeps the API (and /api/health) from answering."""
    s = get_settings()
    try:
        # Replay threads left queued by an interrupted run (durable cursor).
        pipeline.process_pending()
        with db.connection() as conn:
            empty = repo.count_messages(conn) == 0
        if empty and s.auto_load_demo and s.demo_dir.is_dir():
            summary = pipeline.load_demo()
            log.info("demo loaded: %s messages, %s cases", summary.messages_new,
                     summary.cases_created)
    except Exception:
        # Never take the API down on demo/pipeline problems.
        log.exception("startup data load failed")


def startup() -> threading.Thread:
    pipeline.init()  # schema create/upgrade is fast and must finish before serving
    return pipeline.run_in_background(load_initial_data, name="initial-load")


@asynccontextmanager
async def lifespan(_: FastAPI):
    startup()
    yield


app = FastAPI(title="Comms Triage", version=__version__, lifespan=lifespan,
              docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None)
install_error_handlers(app)


def _openapi() -> dict:
    """OpenAPI without FastAPI's default 422: request validation errors are returned as 400
    in the shared `{"error": {...}}` envelope (ErrorResponse), which every route documents."""
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(title=app.title, version=app.version, routes=app.routes,
                         description="Communications triage MVP API. Identity: `X-Analyst` header.")
    for ops in schema.get("paths", {}).values():
        for op in ops.values():
            op.get("responses", {}).pop("422", None)
    comps = schema.get("components", {}).get("schemas", {})
    for name in ("HTTPValidationError", "ValidationError"):
        comps.pop(name, None)
    app.openapi_schema = schema
    return schema


app.openapi = _openapi
app.include_router(api_router)


@app.middleware("http")
async def security_headers(request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    if request.url.path.startswith("/api/"):
        resp.headers.setdefault("Cache-Control", "no-store")  # case data is sensitive
    return resp


_web = get_settings().web_dir
if (_web / "index.html").is_file():
    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(_web / "index.html")

    # html=False: only real files are served; unknown paths 404 rather than leaking listings.
    app.mount("/", StaticFiles(directory=str(_web)), name="web")
else:
    @app.get("/", include_in_schema=False, response_class=HTMLResponse)
    def index_placeholder():
        return PLACEHOLDER
