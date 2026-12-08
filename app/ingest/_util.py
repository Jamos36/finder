"""Small shared helpers: hashing, time parsing, token estimates."""
from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timezone
from typing import Optional


def stable_hash(*parts: object, n: int = 16) -> str:
    """Deterministic short hex digest over JSON-canonicalised parts."""
    payload = json.dumps(parts, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:n]


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_time(value: object) -> tuple[Optional[str], Optional[datetime], Optional[str]]:
    """Parse an ISO-8601 timestamp.

    Returns (normalised_iso, datetime, problem). Timezone-aware values are normalised to UTC
    with a trailing Z. Naive values are kept as written (we do not invent a zone) and the
    returned datetime is naive. On failure returns (None, None, reason).
    """
    if value is None:
        return None, None, None
    if not isinstance(value, str) or not value.strip():
        return None, None, "timestamp is not a non-empty string"
    raw = value.strip()
    s = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None, None, f"unparseable timestamp {raw[:40]!r}"
    if dt.tzinfo is None:
        return dt.isoformat(), dt, None
    dt = dt.astimezone(timezone.utc)
    return dt.isoformat().replace("+00:00", "Z"), dt, None


def aware(iso: Optional[str]) -> Optional[datetime]:
    """Parse a stored event_time; only timezone-aware values count as reliable."""
    if not iso:
        return None
    _, dt, _ = parse_time(iso)
    if dt is None or dt.tzinfo is None:
        return None
    return dt


def estimate_tokens(text: str) -> int:
    """≈ words × 1.3, plus 3 tokens for the speaker tag / turn boundary."""
    return math.ceil(len(text.split()) * 1.3) + 3
