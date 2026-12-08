"""Typed contract between the review-card agent and the rest of the app.

`DraftCard` is the agent's `output_type`. Every field is bounded and its description is sent to
the model as part of the JSON schema, so the descriptions double as instructions. Nothing in a
draft is trusted: the output validator in `app.llm.agent` checks speakers, statuses and every
quote against storage, and the final `ReviewCard` headline and rule status are computed from
validated fields and the policy lookup, never from model prose.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.schemas import ContextWindow, Message, PolicyLookup

CommActLiteral = Literal["request", "instruction", "approval", "refusal", "quotation", "report", "warning",
                         "hypothetical", "unclear"]
ActionStatusLiteral = Literal["discussed", "proposed", "claimed_completed", "independently_observed", "unknown"]

Short = Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)]
Sentence = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


class _Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DraftEvidence(_Draft):
    message_id: Annotated[str, StringConstraints(min_length=1, max_length=80)] = Field(
        description="The message_id of the turn this passage comes from, exactly as given in the thread data.")
    quote: Annotated[str, StringConstraints(min_length=1, max_length=600)] = Field(
        description="A passage copied EXACTLY, character for character, from that message's text. "
                    "Never paraphrase, translate, fix spelling or join text from two messages.")
    role: Literal["supporting", "contrary"] = Field(
        description="'supporting' if the passage shows the request or transfer; 'contrary' if it weakens that "
                    "reading (a refusal, warning, quotation of someone else, hypothetical or correction).")
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] = Field(
        default="", description="One short plain-English sentence on why this passage matters. Refer to turns "
                                "as 'turn N', never by message_id. Describe what was said, not the person.")


class DraftAction(_Draft):
    label: Optional[Short] = Field(default=None, description="Short label, e.g. 'external transfer'.")
    actor: Optional[Short] = Field(default=None, description="Speaker id who asked for or did it, or null.")
    object: Optional[Short] = Field(default=None, description="What was to be sent, in the thread's words.")
    destination: Optional[Short] = Field(default=None, description="Where it was to go, in the thread's words.")
    time: Optional[Annotated[str, StringConstraints(max_length=40)]] = Field(default=None,
                                                                            description="Event time if stated.")


class DraftCard(_Draft):
    """A review card draft for a human analyst. It describes what was said; it decides nothing."""

    target_speaker: Optional[Annotated[str, StringConstraints(max_length=80)]] = Field(
        description="Speaker id whose OWN words make the request, or null. A reply never inherits another "
                    "speaker's authorship; someone who reports or quotes a request is not the requester "
                    "(use the quoted author if they are named).")
    comm_acts: dict[Annotated[str, StringConstraints(max_length=80)], CommActLiteral] = Field(
        max_length=20, description="For each speaker id, the communicative act of their own words.")
    referenced_action: Optional[DraftAction] = Field(
        default=None, description="The transfer being discussed, or null if there is none.")
    action_status: ActionStatusLiteral = Field(
        description="'proposed' for a request, 'claimed_completed' for 'I sent it', 'independently_observed' "
                    "ONLY if the thread data contains an action_record, 'discussed' for talk about it, "
                    "else 'unknown'.")
    evidence: list[DraftEvidence] = Field(
        max_length=8, description="Supporting and contrary passages. Include refusals, warnings, quotations "
                                  "and hypotheticals as 'contrary'. Every quote must be verbatim.")
    unknowns: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]] = Field(
        default_factory=list, max_length=8,
        description="Plain-English sentences naming facts we don't know (e.g. \"We don't know whether turn 1 "
                    "was sent.\"). Refer to turns as 'turn N'.")
    open_question: Sentence = Field(
        description="Exactly ONE plain-English question that would most help the analyst.")


class Refusal(_Draft):
    """Use this only if you cannot or will not prepare the card."""

    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = Field(
        default="", description="A short reason.")


@dataclass
class CardDeps:
    """Typed dependencies for one card run: the window and the stored messages it may cite."""

    window: ContextWindow
    messages: dict[str, Message]
    policy_lookup: Optional[PolicyLookup]
    nonce: str
    speakers: frozenset[str] = field(init=False)          # authors of messages in the window
    quoted_authors: frozenset[str] = field(init=False)    # identified authors of quoted text
    has_action_record: bool = field(init=False)

    def __post_init__(self) -> None:
        from app.llm.extractive import quote_author  # pure helper; no import cycle

        in_window = [self.messages[m] for m in self.window.message_ids if m in self.messages]
        self.speakers = frozenset(m.speaker for m in in_window if m.speaker)
        authors = set()
        for m in in_window:
            if m.quoted_from:
                authors.add(quote_author(m, self.messages))
            for line in (m.text or "").splitlines():
                if line.lstrip().startswith(">"):
                    authors.add(quote_author(m, self.messages, line))
        self.quoted_authors = frozenset(a for a in authors if a)
        self.has_action_record = any(m.kind == "action" for m in in_window)

    @property
    def allowed_people(self) -> frozenset[str]:
        return self.speakers | self.quoted_authors

    def turn(self, message_id: str) -> str:
        ids = self.window.message_ids
        return f"turn {ids.index(message_id) + 1}" if message_id in ids else "a message outside this excerpt"
