"""Ingestion: parsing, redaction, thread assembly, context windows, coverage.

Public contract (docs/ARCHITECTURE.md, "app/ingest"):

    parse_upload(filename, data, source_id) -> IngestResult
    assemble_threads(messages) -> list[Thread]
    build_windows(thread, max_tokens=384, stride_turns=2, messages=None) -> list[ContextWindow]
    redact_text(text) -> (redacted_text, redaction_kinds)
    coverage_for(source_id, messages, issues, manifest=None) -> CoverageEvent

Also exported for the backend: `SourcesManifest` (Pydantic model of data/demo/sources.json:
coverage register + demo_files) and `load_manifest(path | dict | None) -> SourcesManifest`
(missing/invalid file -> empty register, never raises).

File formats: data/demo/FORMAT.md. Input records are validated with the Pydantic models in
`app/ingest/records.py`.
"""
from .coverage import coverage_for
from .parse import parse_upload
from .records import SourcesManifest, load_manifest
from .redact import redact_text
from .threads import assemble_threads, build_windows

__all__ = ["parse_upload", "assemble_threads", "build_windows", "redact_text", "coverage_for",
           "SourcesManifest", "load_manifest"]
