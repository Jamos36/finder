"""Optional, version-aware policy repository (PRD §7).

Layout: ``<policy_dir>/<policy-id>/<revision>/manifest.json`` plus the clause text file named in
the manifest (default ``clauses.md``). Clause text uses ``## <clause-id>`` headings.

Rules enforced here:
* An empty or missing directory is a normal state -> ``[]`` / ``no_policy_supplied``.
* Bad manifests, missing clause files and checksum mismatches are logged and skipped; loading
  never raises.
* Only ``approved`` revisions whose effective window contains the *event date* are used. Drafts
  and retired revisions are ignored. An unknown/unparseable event date yields ``unresolved`` --
  the current policy is never silently substituted for a historical date.
* Exceptions may carry their own validity window (``valid_from``/``valid_to``) and are only
  offered when valid on the event date.
* Two conflicting clauses are both returned with a note referring the conflict to the owner.
"""
from __future__ import annotations

import hashlib
import logging
import re
from datetime import date, datetime
from pathlib import Path
from typing import Iterable, Optional, Union

from pydantic import ValidationError

from app.policy.models import PolicyManifest, PolicyRevision, sha256_text_checksum
from app.schemas import Clause, Policy, PolicyLookup

log = logging.getLogger(__name__)

__all__ = ["load_policies", "applicable_clauses", "parse_event_date", "file_checksum"]

_EXC_WINDOW = re.compile(r"\[valid (?:from (?P<f>\d{4}-\d{2}-\d{2}))?\s*(?:until (?P<t>\d{4}-\d{2}-\d{2}))?\]")
_STOP = {"the", "a", "an", "to", "of", "and", "or", "in", "on", "for", "is", "are", "be", "it", "this",
         "that", "with", "by", "as", "at", "from", "any", "must", "may", "not", "no", "can", "you", "your",
         "my", "me", "i", "we", "our", "will", "shall", "should", "please", "if", "all", "its", "their"}
_PROHIBIT = re.compile(r"\b(must not|may not|shall not|prohibited|not permitted|forbidden)\b", re.I)
_PERMIT = re.compile(r"\b(may|is permitted|are permitted|is allowed|are allowed)\b(?!\s+not)", re.I)
MIN_RETRIEVAL_SCORE = 2  # distinct overlapping content terms
# words too generic to show that an exception's specific circumstances are present
_GENERIC_EXC = {"restricted", "business", "data", "permitted", "approved", "until", "employee", "project"}


def file_checksum(path: Path) -> str:
    return sha256_text_checksum(path.read_bytes())


def _text_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_event_date(value) -> Optional[date]:
    """ISO-8601 date or datetime -> date. None/empty/unparseable -> None (never guessed)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    s = str(value).strip()
    if not s:
        return None
    try:
        if len(s) == 10:
            return date.fromisoformat(s)
        return datetime.fromisoformat(s.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _describe(exc: Exception) -> str:
    """One readable line for the log; never a traceback."""
    if isinstance(exc, ValidationError):
        e = exc.errors()[0]
        loc = ".".join(str(x) for x in e.get("loc", ()) if x not in ("manifest",)) or "manifest"
        more = f" (+{exc.error_count() - 1} more)" if exc.error_count() > 1 else ""
        return f"{loc}: {e.get('msg')}{more}"
    return str(exc) or type(exc).__name__


def _load_one(manifest_path: Path) -> Optional[Policy]:
    try:
        manifest = PolicyManifest.model_validate_json(manifest_path.read_bytes())
        clause_path = manifest_path.parent / manifest.clause_file
        if not clause_path.is_file():
            raise ValueError(f"clause file {manifest.clause_file} not found")
        rev = PolicyRevision(manifest=manifest, clause_bytes=clause_path.read_bytes())
        texts = rev.clause_texts
        defs = manifest.definitions
        clauses: list[Clause] = []
        for c in manifest.clauses:
            terms = c.definitions if c.definitions is not None else list(defs)
            exceptions = [e if isinstance(e, str) else e.as_text() for e in c.exceptions]
            exceptions += [e if isinstance(e, str) else e.as_text() for e in manifest.exceptions
                           if isinstance(e, str) or e.clauses is None or c.clause_id in e.clauses]
            clauses.append(Clause(clause_id=c.clause_id, text=texts[c.clause_id],
                                  definitions=[f"{t}: {defs[t]}" for t in terms if t in defs],
                                  exceptions=exceptions))
        return Policy(policy_id=manifest.policy_id, version=manifest.version,
                      title=manifest.title or manifest.policy_id, status=manifest.status,
                      effective_from=manifest.effective_from.isoformat(),
                      effective_to=manifest.effective_to.isoformat() if manifest.effective_to else None,
                      owner=manifest.owner, scope=list(manifest.scope), clauses=clauses, checksum=rev.checksum)
    except Exception as exc:  # ValidationError, OSError, UnicodeDecodeError, ...: log and skip
        log.warning("skipping policy manifest %s: %s", manifest_path, _describe(exc))
        return None


def load_policies(policy_dir) -> list[Policy]:
    """Load every revision (any status) found under policy_dir. Never raises."""
    try:
        if not policy_dir:
            return []
        root = Path(policy_dir)
        if not root.is_dir():
            return []
        out: list[Policy] = []
        for manifest in sorted(root.glob("*/*/manifest.json")):
            p = _load_one(manifest)
            if p is not None:
                out.append(p)
        return out
    except Exception as exc:
        log.warning("policy directory %s could not be read: %s", policy_dir, exc)
        return []


# --------------------------------------------------------------------------- lookup
def _terms(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    out = set()
    for w in words:
        if w in _STOP or len(w) < 3:
            continue
        out.add(w[:-1] if w.endswith("s") and len(w) > 4 else w)  # crude plural folding
    return out


def _in_force(p: Policy, d: date) -> bool:
    start = parse_event_date(p.effective_from)
    end = parse_event_date(p.effective_to) if p.effective_to else None
    return start is not None and start <= d and (end is None or d <= end)


def _exception_valid(exc: str, d: date) -> bool:
    m = _EXC_WINDOW.search(exc)
    if not m:
        return True
    f = parse_event_date(m.group("f")) if m.group("f") else None
    t = parse_event_date(m.group("t")) if m.group("t") else None
    return (f is None or f <= d) and (t is None or d <= t)


def _scope_ok(p: Policy, scopes: Optional[set[str]]) -> bool:
    if "*" in p.scope or scopes is None:
        return True
    return bool(scopes & set(p.scope))


def _clause_ref(p: Policy, c: Clause, score: int, exceptions: list[str]) -> dict:
    return {"policy_id": p.policy_id, "version": p.version, "title": p.title, "clause_id": c.clause_id,
            "text": c.text, "text_hash": _text_hash(c.text), "definitions": list(c.definitions),
            "exceptions": exceptions, "owner": p.owner, "effective_from": p.effective_from,
            "effective_to": p.effective_to, "source_checksum": p.checksum, "retrieval_score": score}


def applicable_clauses(policies: Iterable[Policy], event_time, scope: Union[str, Iterable[str], None],
                       query_text: str) -> PolicyLookup:
    try:
        return _applicable(list(policies or []), event_time, scope, query_text or "")
    except Exception as exc:  # a failed lookup must be visible, never a silent substitution
        log.exception("policy lookup failed")
        return PolicyLookup(status="unresolved", note=f"Policy lookup failed ({type(exc).__name__}); "
                                                      "no policy has been applied.")


def _applicable(policies: list[Policy], event_time, scope, query_text: str) -> PolicyLookup:
    approved = [p for p in policies if p.status == "approved"]
    if not approved:
        note = "No approved policy is loaded."
        if policies:
            note += f" {len(policies)} draft/retired revision(s) were ignored."
        return PolicyLookup(status="no_policy_supplied", note=note)

    d = parse_event_date(event_time)
    if d is None:
        return PolicyLookup(status="unresolved",
                            note="Event date is unknown or ambiguous, so the policy version in force cannot be "
                                 "determined. The current policy has not been substituted.")

    in_force = [p for p in approved if _in_force(p, d)]
    if not in_force:
        return PolicyLookup(status="no_policy_supplied",
                            note=f"No approved policy revision was in force on {d.isoformat()}.")

    scopes = None if scope is None else ({scope} if isinstance(scope, str) else set(scope))
    in_scope = [p for p in in_force if _scope_ok(p, scopes)]
    if not in_scope:
        return PolicyLookup(status="out_of_scope",
                            note=f"Policies in force on {d.isoformat()} do not cover scope "
                                 f"{sorted(scopes or [])}.")

    notes: list[str] = []
    if scopes is None:
        notes.append("No business scope supplied; scope filter not applied.")

    # overlapping approved revisions of the same policy on one date = conflicting sources
    by_id: dict[str, list[Policy]] = {}
    for p in in_scope:
        by_id.setdefault(p.policy_id, []).append(p)
    overlap = {pid: ps for pid, ps in by_id.items() if len(ps) > 1}

    q = _terms(query_text)
    scored: list[tuple[int, Policy, Clause, list[str]]] = []
    for p in in_scope:
        for c in p.clauses:
            body = _terms(c.text + " " + " ".join(c.definitions))
            score = len(q & body)
            if score < MIN_RETRIEVAL_SCORE:
                continue
            exc_valid = [e for e in c.exceptions if _exception_valid(e, d)]
            scored.append((score, p, c, exc_valid))
    scored.sort(key=lambda t: (-t[0], t[1].policy_id, t[2].clause_id))
    if not scored:
        return PolicyLookup(status="out_of_scope",
                            note=" ".join(notes + [f"No clause of the {len(in_scope)} polic(ies) in force on "
                                                   f"{d.isoformat()} matched the exchange text (lexical "
                                                   "retrieval). The analyst can still select a clause manually."]))
    top = scored[:4]
    refs = [_clause_ref(p, c, s, ex) for s, p, c, ex in top]

    # conflict detection
    conflict = False
    if overlap:
        conflict = True
        for pid, ps in overlap.items():
            notes.append(f"Conflict: {len(ps)} approved revisions of {pid} "
                         f"({', '.join(x.version for x in ps)}) are in force on {d.isoformat()}. "
                         "Both are shown; refer to the policy owner.")
    else:
        prohib = [r for r in refs if _PROHIBIT.search(r["text"])]
        permit = [r for r in refs if not _PROHIBIT.search(r["text"]) and _PERMIT.search(r["text"])]
        if prohib and permit and {r["policy_id"] for r in prohib} != {r["policy_id"] for r in permit}:
            conflict = True
            notes.append("Conflict: a prohibiting clause (" + ", ".join(f"{r['policy_id']} {r['clause_id']}" for r in prohib)
                         + ") and a permitting clause (" + ", ".join(f"{r['policy_id']} {r['clause_id']}" for r in permit)
                         + ") both match. Both are shown; refer to the policy owner.")
    if conflict:
        return PolicyLookup(status="unresolved", clauses=refs, note=" ".join(notes))

    # documented exception: a valid exception whose wording overlaps the exchange
    for r in refs:
        generic = _terms(" ".join(r["definitions"])) | _GENERIC_EXC
        for e in r["exceptions"]:
            body = e.split(":", 1)[1] if ":" in e else e
            if len(q & (_terms(body) - generic)) >= MIN_RETRIEVAL_SCORE:
                notes.append(f"Exception in {r['policy_id']} v{r['version']} {r['clause_id']} may apply: "
                             f"{e}. Verify that the exception was used.")
                return PolicyLookup(status="documented_exception", clauses=refs, note=" ".join(notes))
    revoked = [e for _, p, c, _ in top for e in c.exceptions if not _exception_valid(e, d)]
    if revoked:
        notes.append("Exception(s) not valid on the event date were excluded: " + "; ".join(revoked))
    notes.append(f"Clauses from the revision(s) in force on {d.isoformat()}; applicability needs analyst review.")
    return PolicyLookup(status="potentially_applicable", clauses=refs, note=" ".join(notes))
