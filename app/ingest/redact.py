"""Upstream redaction of credentials and secrets (PRD §4.6).

Runs inside `parse_upload`, so no model, log line or database row ever receives the raw
secret. Each match is replaced by `[REDACTED:<kind>]`. Kinds:

    private_key, password, api_key, token, secret, credit_card, ssn

Design choices that keep normal prose intact:
  * "password" alone is not a secret. Only a *value* in `password: xyz` / `password=xyz`
    form is replaced, or `password is <value>` when the value looks machine-like
    (contains a digit or symbol and is >= 6 chars). "the password is in the vault" survives.
  * Card-like numbers must pass the Luhn checksum (order numbers and phone numbers do not).
  * SSN-like numbers must use the dashed `ddd-dd-dddd` form with valid area/group/serial.
  * Already-redacted placeholders are never re-matched, so redaction is idempotent.

The raw text is never logged or returned; only the kinds are reported.
"""
from __future__ import annotations

import re

REDACTION_VERSION = "r1"

_NOT_REDACTED = r"(?!\[REDACTED:)"

# (kind, compiled pattern, group index of the secret value or 0 for the whole match)
_PRIVATE_KEY = re.compile(
    r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----|\Z)",
    re.DOTALL,
)

_URL_CREDENTIALS = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^\s:/@]+:)" + _NOT_REDACTED + r"([^\s@/]+)(@)")

_KEY_VALUE = re.compile(
    r"(?ix)\b("
    r"(?P<pw>pass(?:word|wd|code|phrase)?|pwd|pin)"
    r"|(?P<api>api[ _-]?key|access[ _-]?key(?:[ _-]?id)?|secret[ _-]?access[ _-]?key)"
    r"|(?P<tok>(?:auth|access|refresh|bearer|session|api)?[ _-]?token)"
    r"|(?P<sec>client[ _-]?secret|secret)"
    r")(\s*[:=]\s*|\s+is\s+|\s+was\s+)"
    + _NOT_REDACTED +
    r"(?P<val>\"[^\"\n]+\"|'[^'\n]+'|[^\s,;]+)"
)

_KNOWN_TOKENS: list[tuple[str, re.Pattern[str]]] = [
    ("api_key", re.compile(r"\bsk-(?:live-|test-|proj-)?[A-Za-z0-9_-]{16,}\b")),
    ("api_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b")),
    ("token", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")),
    ("token", re.compile(r"(?i)(?<=\bbearer )" + _NOT_REDACTED + r"[A-Za-z0-9._~+/-]{16,}=*")),
]

_CARD = re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])")
_SSN = re.compile(r"(?<![\d-])(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\d-])")


def _looks_machine_like(value: str) -> bool:
    v = value.strip("\"'.")
    if len(v) < 6:
        return False
    return any(c.isdigit() for c in v) or any(not c.isalnum() for c in v)


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def redact_text(text: str) -> tuple[str, list[str]]:
    """Return (redacted_text, redaction_kinds). Kinds are de-duplicated, in first-seen order."""
    if not text:
        return text, []
    kinds: list[str] = []

    def note(kind: str) -> str:
        if kind not in kinds:
            kinds.append(kind)
        return f"[REDACTED:{kind}]"

    out = _PRIVATE_KEY.sub(lambda m: note("private_key"), text)
    out = _URL_CREDENTIALS.sub(lambda m: m.group(1) + note("password") + m.group(3), out)

    def kv(m: re.Match[str]) -> str:
        label, sep, val = m.group(1), m.group(6), m.group("val")
        if sep.strip() in ("is", "was") and not _looks_machine_like(val):
            return m.group(0)
        if m.group("pw"):
            kind = "password"
        elif m.group("api"):
            kind = "api_key"
        elif m.group("tok"):
            kind = "token"
        else:
            kind = "secret"
        if kind != "password" and sep.strip() not in (":", "=") and not _looks_machine_like(val):
            return m.group(0)
        if kind in ("token", "secret", "api_key") and len(val.strip("\"'")) < 8:
            return m.group(0)
        # Trailing punctuation is redacted with the value on purpose: it may be part of
        # the secret, and leaking one character is worse than losing a full stop.
        return f"{label}{sep}{note(kind)}"

    out = _KEY_VALUE.sub(kv, out)

    for kind, pat in _KNOWN_TOKENS:
        out = pat.sub(lambda m, k=kind: note(k), out)

    def card(m: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and _luhn_ok(digits) and len(set(digits)) > 1:
            return note("credit_card")
        return m.group(0)

    out = _CARD.sub(card, out)
    out = _SSN.sub(lambda m: note("ssn"), out)
    return out, kinds


def redact_value(value):
    """Redact strings nested in a JSON-like value (used for action records)."""
    kinds: list[str] = []
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            nv, nk = redact_value(v)
            out[k] = nv
            kinds += [x for x in nk if x not in kinds]
        return out, kinds
    if isinstance(value, list):
        out_l = []
        for v in value:
            nv, nk = redact_value(v)
            out_l.append(nv)
            kinds += [x for x in nk if x not in kinds]
        return out_l, kinds
    return value, kinds
