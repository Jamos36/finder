"""Environment-driven settings (pydantic-settings).

Env names are unchanged from the pre-Pydantic version (DATA_DIR, POLICY_DIR, DEMO_DIR,
WEB_DIR, SOURCES_MANIFEST, OLLAMA_URL, OLLAMA_MODEL, AUTO_LOAD_DEMO, ALLOW_RESET,
ANALYST_SCOPES, SEVERE_ACTION_TYPES, PORT) plus the LLM settings read by `app.llm`
(LLM_MODEL, LLM_ALLOW_HOSTED, LLM_TIMEOUT / OLLAMA_TIMEOUT).

Settings are read once and cached; tests call `get_settings.cache_clear()` after changing the
environment. Relative *default* paths resolve against the project root; paths given in the
environment resolve against the working directory. Empty variables count as unset.
"""
from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, ClassVar, Optional

from pydantic import AliasChoices, Field, TypeAdapter, ValidationError, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

log = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Action-record types treated as "severe predefined events" (PRD §6 Thresholds). They carry
# priority independently of the model score. Override with SEVERE_ACTION_TYPES (comma list).
DEFAULT_SEVERE_ACTION_TYPES = (
    "external_share", "share_external", "sharing_permission_external", "anonymous_link",
    "anyone_link", "external_forward", "bulk_download", "mass_download", "external_upload",
)

_TRUTHY = ("1", "true", "yes", "on")
_ScopeMap = dict[str, list[str]]
_SCOPES: TypeAdapter[_ScopeMap] = TypeAdapter(_ScopeMap)


def can_access(scope: str | None, analyst_scopes) -> bool:
    """Source-level authorization. A combined scope such as 'restricted-hr+restricted-legal'
    (a thread mixing several restricted sources) requires EVERY part. Fails closed on an
    empty scope string."""
    parts = [p.strip() for p in ("general" if scope is None else scope).split("+")]
    if not parts or any(not p for p in parts):
        return False
    allowed = set(analyst_scopes)
    return all(p in allowed for p in parts)


def _root_path(rel: str):
    return lambda: (PROJECT_ROOT / rel).resolve()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_ignore_empty=True, case_sensitive=False, frozen=True,
                                      extra="ignore")

    data_dir: Path = Field(default_factory=_root_path("var"))
    policy_dir: Path = Field(default_factory=_root_path("policies"))
    demo_dir: Path = Field(default_factory=_root_path("data/demo"))
    web_dir: Path = Field(default_factory=_root_path("web"))
    sources_manifest: Optional[Path] = None      # coverage register; default DEMO_DIR/sources.json

    # LLM (read by app.llm). LLM_MODEL is a Pydantic AI model string, e.g. "ollama:llama3.1";
    # legacy OLLAMA_URL / OLLAMA_MODEL keep working. Hosted providers need LLM_ALLOW_HOSTED.
    ollama_url: Optional[str] = None
    ollama_model: str = "llama3.1"
    llm_model: Optional[str] = None
    llm_allow_hosted: bool = False
    llm_timeout: float = Field(default=20.0, gt=0,
                               validation_alias=AliasChoices("LLM_TIMEOUT", "OLLAMA_TIMEOUT"))

    auto_load_demo: bool = True
    allow_reset: bool = True
    # NoDecode: parsed by the validators below (lenient), not by the settings source, so a
    # malformed value is logged and ignored instead of crashing startup.
    analyst_scopes: Annotated[_ScopeMap, NoDecode] = Field(default_factory=dict)
    severe_action_types: Annotated[tuple[str, ...], NoDecode] = DEFAULT_SEVERE_ACTION_TYPES
    port: int = 8020
    max_upload_bytes: int = 10 * 1024 * 1024     # per file
    max_upload_files: int = 50

    default_scopes: ClassVar[tuple[str, ...]] = ("general",)

    # ------------------------------------------------------------------ validators
    @field_validator("data_dir", "policy_dir", "demo_dir", "web_dir", "sources_manifest", mode="after")
    @classmethod
    def _resolve(cls, v: Optional[Path]) -> Optional[Path]:
        return v.expanduser().resolve() if v is not None else None

    @field_validator("ollama_url", "llm_model", mode="before")
    @classmethod
    def _blank_is_none(cls, v: Any) -> Any:
        return (v.strip() or None) if isinstance(v, str) else v

    @field_validator("auto_load_demo", "allow_reset", "llm_allow_hosted", mode="before")
    @classmethod
    def _flag(cls, v: Any) -> Any:
        # Same rule as before the rewrite: anything not truthy is False (never a crash).
        return v.strip().lower() in _TRUTHY if isinstance(v, str) else v

    @field_validator("analyst_scopes", mode="before")
    @classmethod
    def _scopes(cls, v: Any) -> Any:
        """e.g. '{"analyst2": ["general", "restricted-hr"]}'. Malformed config never widens
        access: on error, fall back to the default (everyone gets only `general`) and log a
        warning without echoing the value."""
        if not isinstance(v, str):
            return v
        try:
            data = json.loads(v)
            if not isinstance(data, dict):
                raise ValueError("not an object")
            # Same leniency as before: entries whose value is not a list are dropped.
            return _SCOPES.validate_python({str(k): [str(s) for s in val]
                                            for k, val in data.items() if isinstance(val, list)})
        except (ValueError, TypeError, ValidationError):
            log.warning("ANALYST_SCOPES is not a valid JSON object of lists; using default scopes")
            return {}

    @field_validator("severe_action_types", mode="before")
    @classmethod
    def _csv(cls, v: Any) -> Any:
        if isinstance(v, str):
            items = tuple(s.strip() for s in v.split(",") if s.strip())
            return items or DEFAULT_SEVERE_ACTION_TYPES
        return v

    # ------------------------------------------------------------------ derived
    @property
    def db_path(self) -> Path:
        return self.data_dir / "triage.db"

    @property
    def models_dir(self) -> Path:
        return self.data_dir / "models"

    @property
    def manifest_path(self) -> Path:
        """Coverage register used by both the demo loader and coverage_for."""
        return self.sources_manifest or (self.demo_dir / "sources.json")

    def scopes_for(self, analyst: str) -> list[str]:
        return list(self.analyst_scopes.get(analyst, self.default_scopes))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
