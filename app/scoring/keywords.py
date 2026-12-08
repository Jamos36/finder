"""Keyword candidate path: the stand-in for "existing keyword alerts" (PRD §4.4, §6 baseline).

Case-insensitive, word-boundary matching. Multi-word keywords tolerate any run of
whitespace between words. Returns verbatim character spans into the stored message text.
The default list is fictional and deliberately generic; the organization supplies its own.
"""
from __future__ import annotations

import re
from typing import Iterable, Mapping, Optional

from app.schemas import ContextWindow, KeywordHit, Message

DEFAULT_KEYWORDS: tuple[str, ...] = (
    "private inbox",
    "personal inbox",
    "personal email",
    "personal account",
    "external drive",
    "usb",
    "thumb drive",
    "export",
    "exported",
    "confidential",
    "password",
    "customer list",
    "client list",
    "payroll",
    "gmail",
    "dropbox",
    "restricted",
    "download everything",
)


def _compile(keyword: str) -> re.Pattern[str]:
    words = [re.escape(w) for w in keyword.strip().split()]
    body = r"\s+".join(words)
    # \b only works next to word characters; use look-arounds so keywords that start or
    # end with punctuation still match on a boundary.
    return re.compile(rf"(?<!\w){body}(?!\w)", re.IGNORECASE)


class KeywordPath:
    """Independent keyword candidate path."""

    def __init__(self, keywords: Optional[Iterable[str]] = None):
        kws = [k for k in (keywords if keywords is not None else DEFAULT_KEYWORDS) if k and k.strip()]
        # de-duplicate case-insensitively, keep order
        seen: set[str] = set()
        self.keywords: list[str] = []
        for k in kws:
            key = k.strip().lower()
            if key not in seen:
                seen.add(key)
                self.keywords.append(key)
        self._patterns = [(k, _compile(k)) for k in self.keywords]

    def match_text(self, text: str, message_id: str = "") -> list[KeywordHit]:
        hits: list[KeywordHit] = []
        if not text:
            return hits
        for kw, pat in self._patterns:
            for m in pat.finditer(text):
                hits.append(KeywordHit(message_id=message_id, keyword=kw, start=m.start(), end=m.end()))
        # drop hits fully contained in a longer hit at the same place ("export" inside "exported")
        hits.sort(key=lambda h: (h.start, -(h.end - h.start)))
        kept: list[KeywordHit] = []
        for h in hits:
            if any(k.start <= h.start and h.end <= k.end for k in kept):
                continue
            kept.append(h)
        return kept

    def match(self, window: ContextWindow, messages_by_id: Mapping[str, Message]) -> list[KeywordHit]:
        """Keyword hits over every text message in the window (target and context turns)."""
        out: list[KeywordHit] = []
        for mid in window.message_ids:
            msg = messages_by_id.get(mid)
            if msg is None or msg.kind != "message":
                continue
            out.extend(self.match_text(msg.text or "", mid))
        return out
