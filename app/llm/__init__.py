"""Review-card preparation: optional Pydantic AI agent with an always-available extractive fallback.

`prepare_card` always returns a ReviewCard. With no LLM configured (or a hosted provider without
LLM_ALLOW_HOSTED=true) the extractive card is returned with `llm_status="disabled"`. Otherwise the
agent's typed, validated draft becomes the card; on `unavailable`/`timeout`/`refused`/`malformed`
the extractive card is returned with that status. A refusal never becomes a benign or adverse
outcome: routing/decision fields are not produced by the LLM, and the fallback card is shown
unchanged apart from its status and one plain-English note.
"""
from __future__ import annotations

import logging
import secrets
from typing import Mapping, Optional

from app.llm.agent import PROMPT_VERSION, LlmFailure, run_agent, to_review_card
from app.llm.extractive import GENERATOR as EXTRACTIVE_GENERATOR
from app.llm.extractive import build_extractive_card, detect_acts
from app.llm.models import CardDeps
from app.llm.runtime import health as _health
from app.llm.runtime import resolve_model
from app.schemas import ContextWindow, KeywordHit, Message, PolicyLookup, ReviewCard, ScoreResult

log = logging.getLogger(__name__)

__all__ = ["prepare_card", "llm_health", "build_extractive_card", "detect_acts", "EXTRACTIVE_GENERATOR",
           "PROMPT_VERSION"]

_FALLBACK_TEXT = {
    "unavailable": "The AI summary service could not be reached, so this card was prepared by rules.",
    "timeout": "The AI summary took too long, so this card was prepared by rules.",
    "refused": "The AI summary declined to process this conversation, so this card was prepared by rules. "
               "That says nothing about the conversation itself.",
    "malformed": "The AI summary's output could not be used, so this card was prepared by rules.",
}


def prepare_card(window: ContextWindow, messages_by_id: Mapping[str, Message], score: Optional[ScoreResult],
                 keyword_hits: Optional[list[KeywordHit]], policy_lookup: Optional[PolicyLookup],
                 *, model=None) -> ReviewCard:
    """`model` (keyword-only, tests): a pydantic-ai Model used instead of the configured one."""
    hits = list(keyword_hits or [])
    try:
        fallback = build_extractive_card(window, messages_by_id, score, hits, policy_lookup, llm_status="disabled")
    except Exception as exc:  # last-resort card: never lose the case
        log.exception("extractive card failed for window %s", getattr(window, "window_id", "?"))
        fallback = ReviewCard(
            reason="The card could not be prepared; open the full conversation to review it.", target_speaker=None,
            comm_acts={}, referenced_action=None, action_status="unknown", evidence=[], counterevidence=[],
            open_question="What does the full conversation show?",
            unknowns=["The rule-based summary failed for this conversation."],
            rule_status=policy_lookup.status if policy_lookup else "no_policy_supplied",
            policy_refs=list(policy_lookup.clauses) if policy_lookup else [], llm_status="disabled",
            generator=EXTRACTIVE_GENERATOR)

    if model is not None:
        from app.llm.runtime import ResolvedModel

        resolved = ResolvedModel(status="ok", name=f"test:{getattr(model, 'model_name', 'model')}", model=model,
                                 timeout=_timeout_from_settings())
    else:
        resolved = resolve_model()
    if resolved.status == "disabled":
        return fallback
    try:
        if resolved.status != "ok":
            raise LlmFailure(resolved.status, resolved.detail)
        deps = CardDeps(window=window, messages=dict(messages_by_id), policy_lookup=policy_lookup,
                        nonce=secrets.token_hex(8))
        draft = run_agent(deps, resolved)
        return to_review_card(draft, deps, fallback, resolved.name or "llm")
    except Exception as exc:
        status = exc.status if isinstance(exc, LlmFailure) else "malformed"
        if not isinstance(exc, LlmFailure):
            log.warning("LLM card unexpected error for window %s: %s", window.window_id, type(exc).__name__)
        return fallback.model_copy(update={"llm_status": status,
                                           "unknowns": fallback.unknowns + [_FALLBACK_TEXT[status]]})


def _timeout_from_settings() -> float:
    try:
        from app.config import get_settings

        return float(get_settings().llm_timeout)
    except Exception:
        return 20.0


def llm_health(transport=None) -> dict:
    """For /api/health: {enabled, reachable, model}."""
    return _health(transport)
