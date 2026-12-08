"""Request-scoped helpers: analyst identity and JSON error envelope."""
from __future__ import annotations

import logging
import re

from fastapi import FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.models import ErrorDetail, ErrorResponse
from app.repository import DomainError

log = logging.getLogger(__name__)

# MVP identity: a self-declared header. This is NOT authentication; production must put an
# authenticating proxy / SSO in front and derive the analyst from a verified token.
_ANALYST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@-]{0,63}$")
DEFAULT_ANALYST = "analyst1"


def current_analyst(x_analyst: str | None = Header(default=None)) -> str:
    name = (x_analyst or "").strip() or DEFAULT_ANALYST
    if not _ANALYST_RE.match(name):
        raise DomainError("X-Analyst must be 1-64 characters: letters, digits, '_', '.', '@', '-'.",
                          code="invalid_analyst")
    return name


def error_body(code: str, message: str, extra: dict | None = None) -> dict:
    """`{"error": {code, message, ...}}`; optional fields appear only when they apply."""
    return ErrorResponse(error=ErrorDetail(code=code, message=message, **(extra or {}))) \
        .model_dump(exclude_none=True)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def _domain(_: Request, exc: DomainError):
        return JSONResponse(error_body(exc.code, exc.message, exc.extra), status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError):
        # Report field locations only; never echo submitted values back.
        fields = sorted({".".join(str(p) for p in e.get("loc", ())[1:]) or "body" for e in exc.errors()})
        return JSONResponse(error_body("validation_error", "Invalid or missing fields: " + ", ".join(fields)),
                            status_code=400)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException):
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        msg = exc.detail if isinstance(exc.detail, str) else "Request failed."
        return JSONResponse(error_body(code, msg), status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception):
        log.exception("unhandled error")
        return JSONResponse(error_body("internal_error", "Something went wrong on the server."),
                            status_code=500)
