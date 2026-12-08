"""Pydantic models for policy manifests (PRD §7).

`PolicyManifest` validates the structure of `manifest.json` (dates as `date`, status Literal, the
clause file is a plain name in the revision folder, effective window ordered, approved revisions
must carry a checksum). `PolicyRevision` pairs a manifest with its clause text and verifies the
source checksum and clause ids in a model validator. The loader turns any `ValidationError` into a
log line and skips the revision; nothing here is ever raised to callers.
"""
from __future__ import annotations

import hashlib
import re
from datetime import date
from typing import Annotated, Literal, Optional, Union

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator

_ID = r"^[A-Za-z0-9][\w.\-]*$"
_CHECKSUM = r"^sha256:[0-9a-f]{64}$"
_HEADING = re.compile(r"^##\s+(?P<id>[A-Za-z0-9][\w.\-]*)\s*(?:[-:]\s*(?P<title>.*))?$", re.M)

VersionStr = Annotated[str, BeforeValidator(lambda v: str(v) if isinstance(v, (int, float)) else v)]


class _Model(BaseModel):
    # Policy owners may add their own bookkeeping keys; unknown keys are ignored, not fatal.
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class ManifestException(_Model):
    id: str = Field(pattern=_ID)
    text: str = Field(min_length=1)
    clauses: Optional[list[str]] = None          # None = applies to every clause
    valid_from: Optional[date] = None
    valid_to: Optional[date] = None

    @model_validator(mode="after")
    def _ordered(self) -> "ManifestException":
        if self.valid_from and self.valid_to and self.valid_to < self.valid_from:
            raise ValueError(f"exception {self.id}: valid_to is before valid_from")
        return self

    def as_text(self) -> str:
        """The shared `Clause.exceptions` is list[str]; the validity window travels in the text."""
        window = ""
        if self.valid_from or self.valid_to:
            window = " [valid" + (f" from {self.valid_from.isoformat()}" if self.valid_from else "") + \
                     (f" until {self.valid_to.isoformat()}" if self.valid_to else "") + "]"
        return f"{self.id}{window}: {self.text}"


ExceptionEntry = Union[ManifestException, str]


class ManifestClause(_Model):
    clause_id: str = Field(pattern=_ID)
    definitions: Optional[list[str]] = None      # terms from the manifest's definitions; None = all
    exceptions: list[ExceptionEntry] = Field(default_factory=list)


class PolicyManifest(_Model):
    policy_id: str = Field(pattern=_ID)
    version: VersionStr = Field(min_length=1, max_length=40)
    title: Optional[str] = None
    status: Literal["draft", "approved", "retired"]
    effective_from: date
    effective_to: Optional[date] = None
    owner: str = Field(min_length=1)
    scope: list[str] = Field(default_factory=lambda: ["*"])
    clause_file: str = "clauses.md"
    definitions: dict[str, str] = Field(default_factory=dict)
    exceptions: list[ExceptionEntry] = Field(default_factory=list)
    clauses: list[Union[ManifestClause, str]] = Field(min_length=1)
    checksum: Optional[str] = Field(default=None, pattern=_CHECKSUM)
    approved_by: Optional[str] = None
    approved_on: Optional[date] = None
    change_note: Optional[str] = None

    @field_validator("clause_file")
    @classmethod
    def _plain_name(cls, v: str) -> str:
        if not v or "/" in v or "\\" in v or v.startswith("."):
            raise ValueError("clause_file must be a plain file name in the revision folder")
        return v

    @field_validator("clauses", mode="after")
    @classmethod
    def _normalize_clauses(cls, v: list) -> list:
        return [ManifestClause(clause_id=c) if isinstance(c, str) else c for c in v]

    @model_validator(mode="after")
    def _consistent(self) -> "PolicyManifest":
        if self.effective_to and self.effective_to < self.effective_from:
            raise ValueError("effective_to is before effective_from")
        if self.status == "approved" and not self.checksum:
            raise ValueError("an approved revision must carry the checksum of its clause text")
        if not self.scope:
            raise ValueError("scope must not be empty (use ['*'] for every scope)")
        return self


def sha256_text_checksum(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def parse_clause_file(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    matches = list(_HEADING.finditer(text))
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        out[m.group("id")] = text[m.end():end].strip()
    return out


class PolicyRevision(BaseModel):
    """A manifest plus its clause text; the checksum and clause ids are verified here."""

    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=False)

    manifest: PolicyManifest
    clause_bytes: bytes

    @model_validator(mode="after")
    def _verify(self) -> "PolicyRevision":
        actual = sha256_text_checksum(self.clause_bytes)
        if self.manifest.checksum and self.manifest.checksum != actual:
            raise ValueError("checksum mismatch: the clause text differs from the approved source")
        texts = self.clause_texts
        missing = [c.clause_id for c in self.manifest.clauses if c.clause_id not in texts]
        if missing:
            raise ValueError(f"clause(s) {missing} not found in {self.manifest.clause_file}")
        return self

    @property
    def checksum(self) -> str:
        return sha256_text_checksum(self.clause_bytes)

    @property
    def clause_texts(self) -> dict[str, str]:
        return parse_clause_file(self.clause_bytes.decode("utf-8"))
