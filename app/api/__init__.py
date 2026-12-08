"""HTTP API (`/api`). See docs/ARCHITECTURE.md for the route table."""
from fastapi import APIRouter

from app.api import cases, system
from app.api.models import ERROR_RESPONSES

# Every route documents the shared {"error": {...}} envelope (ErrorResponse) in OpenAPI.
router = APIRouter(prefix="/api", responses=ERROR_RESPONSES)
router.include_router(system.router)
router.include_router(cases.router)
