"""Per-source coverage register (PRD §4.5, §9 "Coverage event").

The register is a JSON manifest (default `data/demo/sources.json`, override with the
`SOURCES_MANIFEST` env var or the `manifest=` argument). See `data/demo/FORMAT.md`.

Status rules for the observed interval:
  * outage   — a declared outage (manifest or in-data record) overlaps the interval and has
               not recovered (no end, or no records observed after its end); or nothing was
               observed while records were expected.
  * degraded — a recovered declared outage, an observed silence longer than the expected
               cadence, error-severity ingest issues, or observed count below
               `min_count_ratio` × expected.
  * ok       — none of the above.
An unknown source is not an error: it gets a default entry whose known omissions say the
cadence, owner and expected counts are unregistered.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional, Union

from app.schemas import CoverageEvent, IngestIssue, Message

from ._util import aware, parse_time
from .parse import OUTAGE_ISSUE_PREFIX
from .records import DEFAULT_MANIFEST, SourceSpec, SourcesManifest, load_manifest

__all__ = ["coverage_for", "load_manifest", "source_entry", "DEFAULT_MANIFEST"]

_OUTAGE_RE = re.compile(re.escape(OUTAGE_ISSUE_PREFIX) + r" start=(\S+) end=(\S+) reason=(.*)$")

ManifestArg = Union[None, str, Path, dict, SourcesManifest]


def source_entry(source_id: str, manifest: ManifestArg = None) -> SourceSpec:
    """Register entry for a source, or the unregistered default (never an error)."""
    return load_manifest(manifest).source(source_id)


def _fmt(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat().replace("+00:00", "Z") if dt else None


def _overlaps(s: Optional[datetime], e: Optional[datetime],
              lo: Optional[datetime], hi: Optional[datetime]) -> bool:
    if lo is None or hi is None:
        return True
    return (s is None or s <= hi) and (e is None or e >= lo)


def coverage_for(source_id: str, messages: list[Message], issues: list[IngestIssue],
                 manifest: ManifestArg = None) -> CoverageEvent:
    """Build a CoverageEvent for `source_id` from the register plus observed records.

    Pass every message observed for the source in the delivery being reconciled (all files),
    so silences spanning file boundaries are visible.
    """
    entry = source_entry(source_id, manifest)
    own: dict[str, Message] = {}
    for m in messages:
        if m.source_id == source_id:
            own[m.message_id] = m
    observed = len(own)
    times = sorted(t for t in (aware(m.event_time) for m in own.values()) if t is not None)
    lo, hi = (times[0], times[-1]) if times else (None, None)

    gaps: list[dict] = []
    degraded = outage = False

    cadence = entry.expected_cadence_hours
    if cadence is not None and len(times) > 1:
        limit = timedelta(hours=cadence)
        for a, b in zip(times, times[1:]):
            if b - a > limit:
                hours = (b - a).total_seconds() / 3600
                gaps.append({"start": _fmt(a), "end": _fmt(b), "type": "observed_gap", "recovered": True,
                             "reason": f"no records for {hours:.0f}h (expected cadence {cadence}h)"})
                degraded = True

    declared: list[tuple[Optional[str], Optional[str], str, str]] = []
    for o in entry.outages:
        declared.append((o.start, o.end, str(o.reason or "declared in register"), "declared_outage"))
    for iss in issues:
        m = _OUTAGE_RE.search(iss.message or "")
        if m:
            s, e, reason = m.groups()
            declared.append((None if s == "unknown" else s, None if e == "ongoing" else e, reason,
                             "reported_outage"))
    seen_decl = set()
    for s, e, reason, kind in declared:
        key = (s, e, reason)
        if key in seen_decl:
            continue
        seen_decl.add(key)
        sdt, edt = aware(s), aware(e)
        if edt is not None and not _overlaps(sdt, edt, lo, hi):
            continue  # closed outage outside the observed interval; ongoing ones always count
        recovered = edt is not None and any(t > edt for t in times)
        gaps.append({"start": _fmt(sdt) or s, "end": _fmt(edt) or e, "type": kind,
                     "recovered": recovered, "reason": reason})
        if recovered:
            degraded = True
        else:
            outage = True

    expected = None
    per_day = entry.expected_messages_per_day
    if per_day is not None and lo and hi:
        days = max(1.0, (hi - lo).total_seconds() / 86400)
        expected = int(round(per_day * days))
        ratio = entry.min_count_ratio or 0.5
        if observed < expected * ratio:
            degraded = True
    if any(i.severity == "error" for i in issues):
        degraded = True
    if observed == 0 and (expected or declared):
        outage = True

    omissions = list(entry.known_omissions)
    undated = observed - len(times)
    if undated:
        omissions.append(f"{undated} record(s) without a reliable event time are excluded from gap detection")

    last = entry.last_successful_test
    last_iso, _, _ = parse_time(last) if isinstance(last, str) else (None, None, None)

    status = "outage" if outage else "degraded" if degraded else "ok"
    gaps.sort(key=lambda g: (g.get("start") or "", g.get("end") or "~"))
    return CoverageEvent(source_id=source_id, interval_start=_fmt(lo), interval_end=_fmt(hi),
                         expected_count=expected, observed_count=observed, gaps=gaps,
                         known_omissions=omissions, last_success=last_iso, status=status)
