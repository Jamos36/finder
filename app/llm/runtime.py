"""Model resolution for the review-card agent (PRD §11: approved inference endpoints only).

Configuration comes from `app.config.Settings` (pydantic-settings; env names LLM_MODEL,
LLM_ALLOW_HOSTED, LLM_TIMEOUT/OLLAMA_TIMEOUT, legacy OLLAMA_URL/OLLAMA_MODEL) via the app's cached
`get_settings()` (tests call `get_settings.cache_clear()`). The resolved model (and its provider /
HTTP client) is cached per configuration, so cards and health polls reuse it and config warnings are
logged once per configuration, not per card.

* `LLM_MODEL=ollama:<name>` -> `OllamaModel` against OLLAMA_URL/v1, else OLLAMA_BASE_URL, else
  http://localhost:11434/v1 (pydantic-ai's own `ollama:` string has no default base URL).
* `LLM_MODEL=<provider>:<name>` for any other provider is treated as hosted unless that
  provider's `<PROVIDER>_BASE_URL` points at a local address.
* Legacy: `OLLAMA_URL` (+ `OLLAMA_MODEL`) -> `OllamaModel` with base_url `OLLAMA_URL/v1`.
* Nothing set -> disabled. Hosted without `LLM_ALLOW_HOSTED=true` -> disabled (logged).

"Local" = loopback, private/link-local IPs, single-label hosts (e.g. a docker-compose service
name `ollama`) and `.local`/`.internal`/`.lan` names. Ollama Cloud (`*.ollama.com`, or a model
name ending in `-cloud`, which a local daemon forwards upstream) is hosted.
"""
from __future__ import annotations

import ipaddress
import logging
import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Literal, Optional
from urllib.parse import urlparse

log = logging.getLogger(__name__)

DEFAULT_OLLAMA_BASE = "http://localhost:11434"


@dataclass(frozen=True)
class ResolvedModel:
    status: Literal["ok", "disabled", "unavailable"]
    name: Optional[str] = None          # e.g. "ollama:llama3.1" (also the card's generator)
    model: Any = None                   # a pydantic_ai Model when status == "ok"
    base_url: Optional[str] = None
    timeout: float = 20.0
    detail: str = ""


def _settings():
    from app.config import get_settings  # owned by the backend; cached app-wide

    return get_settings()


def is_local_url(url: Optional[str]) -> bool:
    host = (urlparse(url or "").hostname or "").lower()
    if not host:
        return False
    if host == "localhost" or host.endswith((".local", ".internal", ".lan", ".localhost")):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_private or ip.is_link_local
    except ValueError:
        return "." not in host  # single-label name, e.g. docker-compose service "ollama"


def _valid_http(url: str) -> bool:
    p = urlparse(url)
    return p.scheme in ("http", "https") and bool(p.netloc)


def _ollama(name: str, root: str, timeout: float, allow_hosted: bool) -> ResolvedModel:
    root = root.rstrip("/")
    if root.endswith("/v1"):
        root = root[:-3]
    label = f"ollama:{name}"
    if not _valid_http(root):
        log.warning("LLM disabled for this run: Ollama URL is not an http(s) URL")
        return ResolvedModel(status="unavailable", name=label, detail="Ollama URL is not an http(s) URL")
    hosted = not is_local_url(root) or name.endswith("-cloud") or (urlparse(root).hostname or "").endswith("ollama.com")
    if hosted and not allow_hosted:
        log.warning("LLM disabled: %s at %s is a hosted endpoint and LLM_ALLOW_HOSTED is not true", label,
                    urlparse(root).hostname)
        return ResolvedModel(status="disabled", name=label, detail="hosted provider refused")
    from pydantic_ai.models.ollama import OllamaModel
    from pydantic_ai.providers.ollama import OllamaProvider

    model = OllamaModel(name, provider=OllamaProvider(base_url=root + "/v1"))
    return ResolvedModel(status="ok", name=label, model=model, base_url=root, timeout=timeout)


def resolve_model() -> ResolvedModel:
    """Never raises; a configuration problem is reported as `unavailable`/`disabled`."""
    try:
        s = _settings()
    except Exception as exc:  # malformed env must not break card preparation
        log.warning("LLM settings could not be read (%s); LLM disabled", type(exc).__name__)
        return ResolvedModel(status="disabled", detail="settings error")
    provider = (s.llm_model or "").partition(":")[0]
    provider_base = os.environ.get(f"{provider.upper().replace('-', '_')}_BASE_URL") if provider else None
    return _resolve_cached(s.llm_model, s.ollama_url, s.ollama_model, bool(s.llm_allow_hosted),
                           float(s.llm_timeout), os.environ.get("OLLAMA_BASE_URL"), provider_base)


@lru_cache(maxsize=8)
def _resolve_cached(llm_model: Optional[str], ollama_url: Optional[str], ollama_model: str, allow_hosted: bool,
                    timeout: float, ollama_base_env: Optional[str], provider_base: Optional[str]) -> ResolvedModel:
    """Build the model once per configuration (key = every input that affects the result)."""
    if llm_model:
        spec = llm_model
        provider, _, name = spec.partition(":")
        if not name:
            provider, name = "", spec
        if provider == "ollama":
            root = ollama_url or ollama_base_env or DEFAULT_OLLAMA_BASE
            return _ollama(name, root, timeout, allow_hosted)
        base = provider_base
        if not is_local_url(base) and not allow_hosted:
            log.warning("LLM disabled: %r is a hosted provider and LLM_ALLOW_HOSTED is not true", spec)
            return ResolvedModel(status="disabled", name=spec, detail="hosted provider refused")
        try:
            from pydantic_ai.models import infer_model

            return ResolvedModel(status="ok", name=spec, model=infer_model(spec), base_url=base, timeout=timeout)
        except Exception as exc:  # unknown provider, missing SDK or credentials
            log.warning("LLM model %r could not be created: %s", spec, type(exc).__name__)
            return ResolvedModel(status="unavailable", name=spec, detail=type(exc).__name__)
    if ollama_url:
        return _ollama(ollama_model, ollama_url, timeout, allow_hosted)
    return ResolvedModel(status="disabled")


def health(transport=None) -> dict:
    """{enabled, reachable, model} for /api/health. Probes only local Ollama (GET /api/tags)."""
    r = resolve_model()
    if r.status == "disabled":
        return {"enabled": False, "reachable": False, "model": None}
    reachable = False
    if r.status == "ok" and r.name and r.name.startswith("ollama:") and r.base_url:
        try:
            import httpx

            with httpx.Client(timeout=min(r.timeout, 3.0), follow_redirects=False, transport=transport) as c:
                reachable = c.get(r.base_url + "/api/tags").status_code == 200
        except Exception:
            reachable = False
    elif r.status == "ok":
        reachable = True  # hosted provider explicitly allowed; not probed (no credentials in a health check)
    return {"enabled": True, "reachable": reachable, "model": r.name}
