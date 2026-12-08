"""Pydantic models for the scorer's persisted artifacts and seed data.

* `Thresholds` - per-class operating thresholds (validated probabilities).
* `ModelCard` - the JSON model card written next to each artifact and exposed as `ModelScorer.card`.
* `ModelPointer` - `models_dir/current.json`; the artifact name can never escape `models_dir`.
* `SeedRow` / `SeedTurn` - one line of `seed_data.jsonl`, validated on load.
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

from app.schemas import RoutingTarget, SendStatus

Probability = float


class Thresholds(BaseModel):
    model_config = ConfigDict(extra="forbid")

    needs_review: float = Field(default=0.40, ge=0.0, le=1.0)
    insufficient_context: float = Field(default=0.45, ge=0.0, le=1.0)
    # completeness rule: with missing/truncated context, "routine" must clear this bar
    routine_min_if_incomplete: float = Field(default=0.75, ge=0.0, le=1.0)


class ModelCard(BaseModel):
    """Open-ended model card; unknown keys from older cards are kept, not rejected."""

    model_config = ConfigDict(extra="allow")

    model_version: str
    kind: str = "tfidf-logreg"
    trained_at: Optional[str] = None
    training: Optional[str] = None
    n_examples: int = Field(ge=0)
    label_counts: dict[str, int] = Field(default_factory=dict)
    metrics: dict[str, Any] = Field(default_factory=dict)
    baseline_metrics: dict[str, Any] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
    thresholds: Thresholds = Field(default_factory=Thresholds)
    rubric_version: str
    calibrated: Optional[bool] = None
    n_seed: Optional[int] = None
    n_analyst: Optional[int] = None
    held_out_size: Optional[int] = None
    random_state: Optional[int] = None


class ModelPointer(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model_version: str
    artifact: str
    card: Optional[str] = None

    @field_validator("artifact", "card")
    @classmethod
    def _basename_only(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and (not v or "/" in v or "\\" in v or v in (".", "..") or v.startswith(".")):
            raise ValueError("artifact must be a plain file name inside models_dir")
        return v


class SeedTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spk: Optional[str]
    text: str = ""
    target: bool = False
    status: SendStatus = "sent"
    quoted_from: Optional[str] = None
    kind: Literal["message", "action"] = "message"
    action: Optional[dict[str, Any]] = None
    gap_before: bool = False


class SeedRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    group: str = Field(min_length=1)
    label: RoutingTarget
    tags: list[str] = Field(default_factory=list)
    turns: list[SeedTurn] = Field(min_length=1)
    missing_before: int = Field(default=0, ge=0)
    truncated: bool = False


SEED_ROW = TypeAdapter(SeedRow)
