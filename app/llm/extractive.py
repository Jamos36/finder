"""Rule-based, extractive review card (`generator="extractive-v1"`).

Always available; used directly when no LLM is configured and as the fallback whenever the LLM
is unavailable, refuses, times out or returns malformed output.

Attribution rules (PRD §3, §4.2, §8):
* Acts are detected per sentence of each speaker's *own* words. Text inside quotation marks,
  ``>``-quoted lines and forwarded turns (``quoted_from``) is masked first, so quoted words are
  never attributed to the quoting speaker.
* The target speaker is the speaker whose own words request/instruct/propose the transfer. A
  reply never inherits the earlier speaker's authorship. A speaker who *reports* someone else's
  request is not the requester; the requester is only resolved if they are a participant in
  the window, otherwise it is an explicit unknown.
* A refusal is counterevidence about the refusing speaker only; the request stays attributed.
* Every evidence span is a verbatim substring of the stored message text with char offsets.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Mapping, Optional

from app.schemas import (ContextWindow, EvidenceSpan, KeywordHit, Message, PolicyLookup, ReviewCard,
                         ScoreResult)

GENERATOR = "extractive-v1"

_V = (r"(?:send|forward|e-?mail|mail|upload|copy|export|share|move|transfer|put|drop|pop|push|dump|"
      r"download|save|sync|attach|post|grab|take|stick|load|"
      r"get(?=[^.!?]{0,80}\b(?:(?:over|across|out)\s+to|to\s+(?:the|my|your|our|their|his|her|a|an)\s)))")
# verbs that only mean a transfer when a destination is stated ("put it in as question 4" is not one)
_WEAK_V = re.compile(r"\b(?:put|drop|pop|push|take|grab|stick|load|move|save|post|get|dropped|popped|pushed|"
                     r"moved|saved|posted|took|grabbed|loaded)\b", re.I)
_V_PAST = (r"(?:sent|forwarded|e-?mailed|mailed|uploaded|copied|exported|shared|moved|transferred|put|"
           r"dropped|popped|pushed|dumped|downloaded|saved|synced|attached|posted)")
_NEG = r"(?:don't|dont|do not|never|must not|mustn't|shouldn't|should not|not|no longer|won't|will not|can't|cannot)"

RE_HYPO = re.compile(r"\b(what if|hypothetical(?:ly)?|suppose|supposing|imagine|in theory|scenario|"
                     r"would it be|for the (?:quiz|training|exercise))\b|^\s*if\b", re.I)
_REFUSE_TAIL = rf"(?=\s*(?:[.!,;]|$|(?:do|be doing|help with|touch)\b|{_V}\b|(?:it|that|this)\b))"
RE_REFUSAL = re.compile(rf"\b(?:i won't|i will not|i'm not going to|i am not going to|i shouldn't){_REFUSE_TAIL}|"
                        r"\b(?:i can't do that|i cannot do that|i'm not doing|i am not doing|not happening|no way|"
                        r"i refuse|i decline|i'd rather not|won't do (?:it|that))\b|"
                        r"^\s*no\b(?![- ]one|\s+(?:problem|worries|rush|idea|need|thanks|bother)\b)", re.I)
# "do it (the same way / the way I described)": an instruction whose referent is not in the text
RE_VAGUE_INSTR = re.compile(r"(?:^|[,.;:]\s*)(?:just\s+|please\s+)?do (?:it|that|the same)\b", re.I)
# "copy someone in" = cc, not a data transfer
RE_CC = re.compile(r"\bcopy\s+(?:anyone|anybody|someone|everyone|people|him|her|them|me|us)\s+in\b", re.I)
RE_WARNING = re.compile(rf"(\b(?:please )?(?:don't|do not|never|must not|mustn't|should not|shouldn't)\b.*\b{_V}\b"
                        rf"|^\s*(?:reminder|heads up|warning)\b|\bmust not go\b)", re.I)
RE_REQUEST = re.compile(rf"\b(?:can|could|would|will) you\b.*\b{_V}\b|\bplease\b.*\b{_V}\b|"
                        rf"\b(?:i need|i want|need|want) (?:you|someone) to\b.*\b{_V}\b", re.I)
RE_PERMISSION = re.compile(rf"\b(?:can i|could i|may i|is it ok(?:ay)? to|should i|am i allowed to)\b.*\b{_V}\b", re.I)
RE_IMPERATIVE = re.compile(rf"(?:^|[,:;]\s*|\bthen\s+)(?:just |quietly |also |pls |please |now )*{_V}\b", re.I)
RE_INTENT = re.compile(rf"\b(?:i'm going to|i am going to|i'll|i will|i plan to|i'm about to|gonna)\s+(?:\w+\s+)?{_V}\b",
                       re.I)
# instruction embedded in a subordinate clause: "delete it after you've copied it to your own laptop"
RE_AFTER_YOU = re.compile(rf"\b(?:after|once|when|then)\s+you(?:'ve| have)?\s+(?:\w+\s+)?(?:{_V}|{_V_PAST})\b", re.I)
RE_CLAIM = re.compile(rf"\b(?:i|i've|i have|we|we've)\s+(?:just\s+|already\s+)?{_V_PAST}\b|"
                      rf"^\s*(?:done|sent|uploaded)\b", re.I)
RE_APPROVAL = re.compile(r"\b(go ahead|go for it|that's fine|that is fine|sure|fine by me|ok to send|you can send|"
                         r"yes,? (?:send|do) it|do it|(?:it's|it is|that's|you're) approved)\b|^\s*approved\b", re.I)
RE_REPORT = re.compile(r"(?P<who>\b[A-Z][a-zA-Z]+|\bS\d+|\bhe|\bshe|\bthey|\bsomeone|\bmy manager|\bthe boss)\s+"
                       r"(?:asked|told|wanted|requested|instructed|wants|asks)\b(?:\s+(?:me|us|him|her|them))?"
                       r"(?P<tail>.*)", re.I)
RE_DEST = re.compile(r"(?<!next )(?<!close )(?<!due )(?<!up )(?<!according )(?<!next\s)"
                     r"\b(?:to|onto|on|into|over to|across to|in)\s+(?P<dest>(?:my|the|a|an|our|your|his|her|their|"
                     r"some|this|that)\b[^,.;!?\"“”]{1,60}|[\w.+-]+@[\w-]+(?:\.[\w-]+)+)", re.I)
RE_OBJ_PROGRESSIVE = re.compile(r"\b(?:attaching|sending|forwarding|uploading|sharing)\s+(?P<obj>(?:the|my|our|this|"
                                r"that|these|those|all)\b[^,.;!?]{1,60}?)(?=\s+(?:here|now|over)\b|[,.;!?]|$)",
                                re.I)
RE_OBJ = re.compile(rf"\b{_V}\s+(?:me\s+|us\s+|him\s+|her\s+|them\s+)?(?:over\s+|across\s+)?(?P<obj>(?:the|my|our|a|an|all|those|these|this|that|"
                    rf"his|her|their)\b[^,.;!?]{{1,60}}?)\s+(?:over\s+|across\s+)?(?:to|onto|on|into|in)\b", re.I)

EXT_HINTS = ("private", "personal", "home", "own ", "recruiter", "partner contact", "contact at", "competitor",
             "consultant", "gmail", "yahoo", "hotmail", "outlook.com", "dropbox", "usb",
             "stick", "external", "thumb", "phone", "partner's", "brother's", "own address", "own account",
             "weekend", "other account", "new employer", "university", "not the work", "@")
INT_HINTS = ("team", "shared drive", "internal", "wiki", "sharepoint", "finance", "channel", "audit",
             "intranet", "work inbox", "our ", "company")
PORTAL_HINTS = ("portal", "secure exchange")
SPEAKER_PRIORITY = ["request", "instruction", "refusal", "approval", "quotation", "warning", "hypothetical",
                    "report", "unclear"]


@dataclass
class Act:
    act: str                     # CommAct or internal: "intent", "claim", "reported_request", "permission"
    message_id: str
    speaker: Optional[str]
    start: int
    end: int
    extra: dict = field(default_factory=dict)


# --------------------------------------------------------------------------- helpers
def _mask_quotes(text: str) -> str:
    """Same-length copy with quoted material blanked so offsets survive."""
    chars = list(text)
    for m in re.finditer(r"\"[^\"]*\"|“[^”]*”|«[^»]*»", text):
        for i in range(m.start(), m.end()):
            chars[i] = " "
    for m in re.finditer(r"(?m)^\s*>.*$", text):
        for i in range(m.start(), m.end()):
            chars[i] = " "
    return "".join(chars)


def _sentences(text: str) -> list[tuple[int, int]]:
    spans = []
    for m in re.finditer(r"[^.!?;\n]+[.!?;]*", text):
        s, e = m.start(), m.end()
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if e > s:
            spans.append((s, e))
    return spans


def _eid(message_id: str, start: int, end: int, role: str) -> str:
    return "ev-" + hashlib.sha256(f"{message_id}:{start}:{end}:{role}".encode()).hexdigest()[:10]


def classify_destination(dest: Optional[str]) -> str:
    if not dest:
        return "unknown"
    d = dest.lower()
    if any(h in d for h in PORTAL_HINTS):
        return "portal"
    if any(h in d for h in EXT_HINTS) or re.search(r"\bat [A-Z][a-z]+", dest):
        return "external"
    if any(h in d for h in INT_HINTS):
        return "internal"
    return "unclear"


def _spk(name: Optional[str]) -> str:
    return name if name else "unknown speaker"


def _quoted_regions(text: str) -> list[tuple[int, int]]:
    out = [(m.start(), m.end()) for m in re.finditer(r"\"[^\"]+\"|“[^”]+”|«[^»]+»", text)]
    out += [(m.start(), m.end()) for m in re.finditer(r"(?m)^\s*>.+$", text)]
    return out


# --------------------------------------------------------------------------- act detection
_UNKNOWN_AUTHORS = {"", "?", "ext", "external", "unknown", "none", "null"}
_GT_AUTHOR = re.compile(r"^\s*>\s*(?:@(?P<who>[^\s:]+)\s*:\s*)?")


def quote_author(msg: Message, messages_by_id: Optional[Mapping[str, Message]] = None,
                 line: str = "") -> Optional[str]:
    """Identified author of quoted text: '> @Name:' prefix, else msg.quoted_from (a speaker or a
    message id). None when the source is unknown/external (e.g. a phishing mail)."""
    m = _GT_AUTHOR.match(line) if line else None
    who = (m.group("who") if m and m.group("who") else None) or msg.quoted_from or ""
    if messages_by_id and who in messages_by_id:
        who = messages_by_id[who].speaker or ""
    who = who.strip().lstrip("@")
    return None if who.lower() in _UNKNOWN_AUTHORS else who


def _transfer_stated(sent: str) -> bool:
    """A strong transfer verb, or a weak one with a stated destination (or 'home')."""
    verbs = [m.group(0) for m in re.finditer(rf"\b(?:{_V}|{_V_PAST})\b", sent, re.I)]
    if any(not _WEAK_V.fullmatch(v) for v in verbs):
        return True
    return bool(verbs) and bool(RE_DEST.search(sent) or re.search(r"\bhome\b", sent, re.I))


def _request_like(sent: str) -> Optional[str]:
    if not _transfer_stated(sent):
        return None
    neg_before_verb = re.search(rf"\b{_NEG}\b[^.!?]*\b{_V}\b", sent, re.I)
    if neg_before_verb or RE_HYPO.search(sent) or RE_WARNING.search(sent):
        return None
    if RE_PERMISSION.search(sent):
        return "permission"
    if RE_REQUEST.search(sent):
        return "request"
    if RE_INTENT.search(sent):
        return "intent"
    if RE_IMPERATIVE.search(sent) or RE_AFTER_YOU.search(sent):
        return "instruction"
    return None


def _quoted_acts(msg: Message, text: str, start: int, end: int, author: Optional[str]) -> list[Act]:
    """Acts for a quoted region [start, end). A request by an identified author is attributed to that
    author (never to the quoting speaker); anything else is a plain quotation."""
    region = text[start:end]
    if not re.search(rf"\b(?:{_V}|{_V_PAST})\b", region, re.I):
        return []
    if author:
        body_start = start + (_GT_AUTHOR.match(region).end() if _GT_AUTHOR.match(region) else 0)
        out = []
        for s, e in _sentences(text[body_start:end]):
            kind = _request_like(text[body_start + s:body_start + e])
            if kind:
                out.append(Act("quoted_request", msg.message_id, msg.speaker, body_start + s, body_start + e,
                               {"author": author, "kind": kind}))
        if out:
            return out
    return [Act("quotation", msg.message_id, msg.speaker, start, end, {"has_transfer": True})]


def detect_acts(msg: Message, prior_request_by_other: bool,
                messages_by_id: Optional[Mapping[str, Message]] = None) -> list[Act]:
    text = msg.text or ""
    acts: list[Act] = []
    gt_lines = list(re.finditer(r"(?m)^\s*>.+$", text))
    if msg.quoted_from and not gt_lines:
        # the whole record is forwarded/quoted material
        if text.strip():
            s0 = len(text) - len(text.lstrip())
            found = _quoted_acts(msg, text, s0, len(text.rstrip()), quote_author(msg, messages_by_id))
            acts.extend(found or [Act("quotation", msg.message_id, msg.speaker, s0, len(text.rstrip()),
                                      {"quoted_from": msg.quoted_from, "has_transfer": False})])
        return acts
    for m in gt_lines:
        acts.extend(_quoted_acts(msg, text, m.start() + (len(m.group()) - len(m.group().lstrip())), m.end(),
                                 quote_author(msg, messages_by_id, m.group())))
    for m in re.finditer(r"\"[^\"]+\"|“[^”]+”|«[^»]+»", text):
        acts.extend(_quoted_acts(msg, text, m.start(), m.end(), None))  # inline quotes: author unknown
    masked = _mask_quotes(text)
    for s, e in _sentences(masked):
        sent = masked[s:e]
        if not sent.strip():
            continue
        if RE_HYPO.search(sent):
            acts.append(Act("hypothetical", msg.message_id, msg.speaker, s, e))
            continue
        rep = RE_REPORT.search(sent)
        if rep and re.search(rf"\b{_V}\b|\b{_V_PAST}\b", rep.group("tail") or "", re.I) \
                and rep.group("who").lower() not in ("i", "you", "we"):
            acts.append(Act("reported_request", msg.message_id, msg.speaker, s, e, {"who": rep.group("who")}))
            continue
        if RE_REFUSAL.search(sent):
            acts.append(Act("refusal", msg.message_id, msg.speaker, s, e))
            continue
        if RE_VAGUE_INSTR.search(sent) and not _request_like(RE_CC.sub(" ", sent)):
            acts.append(Act("vague_instruction", msg.message_id, msg.speaker, s, e))
            continue
        if RE_WARNING.search(RE_CC.sub(" ", sent)):
            acts.append(Act("warning", msg.message_id, msg.speaker, s, e))
            continue
        if RE_AFTER_YOU.search(sent) and _request_like(sent):
            acts.append(Act("instruction", msg.message_id, msg.speaker, s, e))
            continue
        if RE_CLAIM.search(sent) and _transfer_stated(sent):
            acts.append(Act("claim", msg.message_id, msg.speaker, s, e))
            continue
        kind = _request_like(sent)
        if kind:
            acts.append(Act(kind, msg.message_id, msg.speaker, s, e))
            continue
        if prior_request_by_other and RE_APPROVAL.search(sent):
            acts.append(Act("approval", msg.message_id, msg.speaker, s, e))
            continue
    return acts


_PUBLIC_ACT = {"request": "request", "instruction": "instruction", "intent": "report", "claim": "report",
               "reported_request": "report", "permission": "request", "refusal": "refusal",
               "approval": "approval", "warning": "warning", "hypothetical": "hypothetical",
               "quotation": "quotation", "quoted_request": "quotation", "vague_instruction": "instruction"}


# --------------------------------------------------------------------------- card
def build_extractive_card(window: ContextWindow, messages_by_id: Mapping[str, Message],
                          score: Optional[ScoreResult], keyword_hits: list[KeywordHit],
                          policy_lookup: Optional[PolicyLookup], llm_status: str = "disabled") -> ReviewCard:
    unknowns: list[str] = []
    msgs: list[Message] = []
    for mid in window.message_ids:
        m = messages_by_id.get(mid)
        if m is None:
            unknowns.append(f"Turn {window.message_ids.index(mid) + 1} of this excerpt is not available in storage.")
        else:
            msgs.append(m)

    position = {mid: i + 1 for i, mid in enumerate(window.message_ids)}

    def turn(mid: str) -> str:
        """Plain-English reference to a message for analyst-facing text (ids stay in structured fields)."""
        return f"turn {position[mid]}" if mid in position else "a message outside this excerpt"

    # ---- acts per message (in order)
    acts: list[Act] = []
    requesters_so_far: set[Optional[str]] = set()
    for m in msgs:
        if m.kind != "message":
            continue
        prior = any(r != m.speaker for r in requesters_so_far)
        found = detect_acts(m, prior, messages_by_id)
        acts.extend(found)
        for a in found:
            if a.act in ("request", "instruction", "permission", "intent"):
                requesters_so_far.add(m.speaker)
    action_records = [m for m in msgs if m.kind == "action"]
    by_id = {m.message_id: m for m in msgs}
    speakers_in_window = {m.speaker for m in msgs if m.speaker}

    # ---- comm_acts per speaker (highest-priority public act)
    comm_acts: dict[str, str] = {}
    for a in acts:
        key = a.speaker or "unknown"
        pub = _PUBLIC_ACT.get(a.act, "unclear")
        cur = comm_acts.get(key)
        if cur is None or SPEAKER_PRIORITY.index(pub) < SPEAKER_PRIORITY.index(cur):
            comm_acts[key] = pub
    for m in msgs:
        if m.kind == "message":
            comm_acts.setdefault(m.speaker or "unknown", "unclear")
    quoted_requests = [a for a in acts if a.act == "quoted_request"]
    for a in quoted_requests:  # the quoted author's own act, as quoted (author may be outside the window)
        author = a.extra["author"]
        if author != a.speaker:
            cur = comm_acts.get(author)
            if cur is None or SPEAKER_PRIORITY.index("request") < SPEAKER_PRIORITY.index(cur):
                comm_acts[author] = "request"

    # ---- target speaker
    own_requests = [a for a in acts if a.act in ("request", "instruction", "permission", "intent")]
    asks = [a for a in own_requests if a.act != "intent"]       # a request beats a stated plan
    target_req = next((a for a in asks if a.message_id == window.target_message_id), None) \
        or (asks[0] if asks else None) or (own_requests[0] if own_requests else None)
    reports = [a for a in acts if a.act == "reported_request"]
    claims = [a for a in acts if a.act == "claim"]
    vague = [a for a in acts if a.act == "vague_instruction"]
    target_speaker: Optional[str] = None
    attribution_basis = "none"
    focus: Optional[Act] = None
    if target_req is not None:
        focus = target_req
        target_speaker = target_req.speaker
        attribution_basis = "own_words"
        if target_speaker is None:
            unknowns.append(f"We don't know who wrote the request in {turn(target_req.message_id)}, so we can't say "
                            "who asked.")
        others = sorted({_spk(a.speaker) for a in own_requests if a.speaker != target_speaker})
        if others:
            unknowns.append("Other people in this excerpt also asked for a transfer: " + ", ".join(others) + ".")
    elif quoted_requests:
        focus = quoted_requests[0]
        target_speaker = focus.extra["author"]
        attribution_basis = "quoted"
        if target_speaker not in speakers_in_window:
            unknowns.append(f"We don't have {target_speaker}'s original message; we only know of the request through "
                            f"{_spk(focus.speaker)}'s quote in {turn(focus.message_id)}.")
    elif reports:
        focus = reports[0]
        who = focus.extra.get("who", "")
        match = next((s for s in speakers_in_window if s.lower() == who.lower()), None)
        if match and match != focus.speaker:
            target_speaker = match
            attribution_basis = "reported"
        else:
            unknowns.append(f"We only know of {who}'s request through {_spk(focus.speaker)}'s report, and {who} does "
                            f"not appear in this excerpt. {_spk(focus.speaker)} is reporting, not requesting.")
    elif claims:
        focus = claims[0]
        target_speaker = focus.speaker
        attribution_basis = "claim"
        if target_speaker is None:
            unknowns.append(f"We don't know who wrote {turn(focus.message_id)}.")
    elif vague:
        focus = next((a for a in vague if a.message_id == window.target_message_id), vague[0])
        target_speaker = focus.speaker
        attribution_basis = "vague"
        unknowns.append(f"We don't know what \"it\" refers to in {turn(focus.message_id)}; the earlier "
                        "context is not in this excerpt.")
        if target_speaker is None:
            unknowns.append(f"We don't know who wrote {turn(focus.message_id)}, so we can't say who "
                            "gave the instruction (a reply is never credited to the person it answers).")

    # ---- referenced action
    referenced_action = None
    dest_class = "unknown"
    if focus is not None:
        text = by_id[focus.message_id].text
        sent = text[focus.start:focus.end]
        dm = RE_DEST.search(sent)
        om = RE_OBJ.search(sent)
        raw_dest = dm.group("dest").strip() if dm else None
        dest = _trim_phrase(raw_dest) if raw_dest else None
        if om is None:
            om = RE_OBJ_PROGRESSIVE.search(text)
        obj = _trim_phrase(om.group("obj")) if om else None
        dest_class = classify_destination(raw_dest)  # classify on the full phrase, display the trimmed one
        label = {"external": "external transfer", "internal": "internal transfer",
                 "portal": "transfer via portal (check approved channels)"}.get(dest_class, "transfer (destination unclear)")
        referenced_action = {"label": label, "actor": target_speaker, "object": obj, "destination": dest,
                             "destination_type": dest_class, "time": by_id[focus.message_id].event_time}
        if not obj and attribution_basis != "vague":
            unknowns.append("We don't know what was to be transferred; the request doesn't say.")
        if not dest and attribution_basis != "vague":
            unknowns.append("We don't know where it was to be sent; the request doesn't say.")
    for rec in action_records:
        a = rec.action or {}
        if referenced_action is None:
            referenced_action = {"label": f"{_humanize(a.get('type'))} (action record)", "actor": a.get("actor") or rec.speaker,
                                 "object": a.get("object"), "destination": a.get("destination"),
                                 "destination_type": classify_destination(str(a.get("destination") or "")),
                                 "time": rec.event_time}
            if target_speaker is None and (a.get("actor") or rec.speaker):
                target_speaker = a.get("actor") or rec.speaker
                attribution_basis = "action_record"

    # ---- action status
    # an action record corroborates when its actor is the requester or the speaker who claimed the transfer
    involved = {target_speaker} | {a.speaker for a in claims}
    if action_records and (target_speaker is None or any(
            (r.action or {}).get("actor") in involved | {None} or r.speaker in involved
            for r in action_records)):
        action_status = "independently_observed"
    elif claims:
        action_status = "claimed_completed"
    elif target_req is not None:
        sent_ok = by_id[target_req.message_id].send_status == "sent"
        action_status = "proposed" if sent_ok else "unknown"  # an unsent/unknown-status request may never have been made
    elif reports or quoted_requests:
        action_status = "discussed"  # known only through someone else's report/quote
    elif acts and any(a.act in ("hypothetical", "quotation", "warning", "refusal") for a in acts):
        action_status = "discussed"
    else:
        action_status = "unknown"
    if action_status in ("proposed", "claimed_completed", "unknown") and focus is not None and \
            attribution_basis != "vague":
        unknowns.append("We can't confirm a transfer happened: there is no system record of it here.")

    # ---- evidence
    evidence: list[EvidenceSpan] = []
    counter: list[EvidenceSpan] = []

    def add(lst, a_mid, s, e, role, note):
        m = by_id[a_mid]
        if note.startswith("unknown speaker"):
            note = "Someone" + note[len("unknown speaker"):]
        if any(x.message_id == a_mid and x.start == s and x.end == e for x in lst):
            return
        lst.append(EvidenceSpan(evidence_id=_eid(a_mid, s, e, role), message_id=a_mid, start=s, end=e,
                                text=(m.text or "")[s:e], role=role, speaker=m.speaker, note=note))

    for a in own_requests:
        if a.speaker == target_speaker or target_speaker is None:
            kind = {"intent": "Plan to send it", "permission": "Asks for permission"}.get(a.act, "Request")
            add(evidence, a.message_id, a.start, a.end, "supporting",
                f"{kind} in {_spk(a.speaker)}'s own words ({turn(a.message_id)}).")
    for a in vague:
        if a.speaker == target_speaker or target_speaker is None:
            add(evidence, a.message_id, a.start, a.end, "supporting",
                f"{_spk(a.speaker)} gives an instruction, but what it refers to is not in the captured conversation.")
    for a in quoted_requests:
        author = a.extra["author"]
        add(evidence, a.message_id, a.start, a.end, "supporting",
            f"Request in {author}'s words as quoted by {_spk(a.speaker)} ({turn(a.message_id)}). "
            f"{_spk(a.speaker)} is quoting, not requesting.")
    for a in reports:
        who = a.extra.get("who", "someone")
        add(evidence, a.message_id, a.start, a.end, "supporting",
            f"{_spk(a.speaker)} reports that {who} asked for this ({turn(a.message_id)}). These are "
            f"{_spk(a.speaker)}'s words, not {who}'s, and {_spk(a.speaker)} did not make the request.")
    for a in claims:
        add(evidence, a.message_id, a.start, a.end, "supporting",
            f"{_spk(a.speaker)} says it was sent ({turn(a.message_id)}). That is {_spk(a.speaker)}'s claim, "
            "not proof.")
    for a in acts:
        if a.act == "approval":
            add(evidence, a.message_id, a.start, a.end, "supporting",
                f"{_spk(a.speaker)} agrees ({turn(a.message_id)}). This tells us about {_spk(a.speaker)} only.")
    for rec in action_records:
        a = rec.action or {}
        actor = a.get("actor") or rec.speaker
        kind = action_kind(str(a.get("type") or ""))
        obj = str(a.get("object") or "a file")
        obj = "the file " + obj.rsplit("/", 1)[-1].split(":", 1)[-1] if ("/" in obj or ":" in obj) else obj
        note = (f"A system record, separate from the messages, shows {_spk(actor)} {kind} {obj} "
                f"{_action_where(kind, a.get('destination'))}.")
        if target_speaker and actor and actor != target_speaker:
            note += f" {actor} did it; the request is still {target_speaker}'s."
        add(evidence, rec.message_id, 0, len(rec.text or ""), "supporting", note)
    # keyword hits not already covered (only from non-quoted, non-contrary context)
    contrary_acts = [a for a in acts if a.act in ("refusal", "warning", "hypothetical", "quotation")]
    for h in keyword_hits or []:
        if h.message_id not in by_id:
            continue
        covered = any(x.message_id == h.message_id and x.start <= h.start and h.end <= x.end for x in evidence)
        in_contrary = any(a.message_id == h.message_id and a.start <= h.start and h.end <= a.end for a in contrary_acts)
        seen_kw = any(x.message_id == h.message_id and f"'{h.keyword}'" in x.note for x in evidence)
        if not covered and not in_contrary and not seen_kw and (target_speaker is None or by_id[h.message_id].speaker == target_speaker):
            add(evidence, h.message_id, h.start, h.end, "supporting",
                f"Contains the keyword '{h.keyword}'. A keyword alone doesn't mean anything was asked.")

    req_owner = _spk(target_speaker) if target_speaker else None
    for a in acts:
        if a.act == "refusal":
            note = f"{_spk(a.speaker)} refuses ({turn(a.message_id)}). This tells us about {_spk(a.speaker)} only"
            if req_owner and a.speaker != target_speaker:
                note += f"; the request is still {req_owner}'s."
            elif req_owner and a.speaker == target_speaker:
                note += "; it makes it less likely they meant to send it."
            else:
                note += "."
            add(counter, a.message_id, a.start, a.end, "contrary", note)
        elif a.act == "warning":
            add(counter, a.message_id, a.start, a.end, "contrary",
                f"{_spk(a.speaker)} warns against sending it ({turn(a.message_id)}); this is not a request.")
        elif a.act == "hypothetical":
            add(counter, a.message_id, a.start, a.end, "contrary",
                f"{_spk(a.speaker)} puts this as a hypothetical ({turn(a.message_id)}); it may not be a real request.")
        elif a.act == "quotation":
            add(counter, a.message_id, a.start, a.end, "contrary",
                f"{_spk(a.speaker)} is quoting someone else ({turn(a.message_id)}); these are not "
                f"{_spk(a.speaker)}'s own words.")
    if referenced_action and dest_class == "internal" and focus is not None:
        dm = RE_DEST.search(by_id[focus.message_id].text[focus.start:focus.end])
        if dm:
            s = focus.start + dm.start("dest")
            add(counter, focus.message_id, s, s + len(dm.group("dest").rstrip()), "contrary",
                "The destination looks like it is inside the company.")
    evidence = evidence[:6]
    counter = counter[:6]

    # ---- field-level unknowns from storage
    if window.missing_turns:
        n = window.missing_turns
        unknowns.append(f"{'One turn is' if n == 1 else f'{n} turns are'} missing from the conversation, so we don't "
                        "know what was said there.")
    elif any("missing_preceding_turn" in (m.flags or []) for m in msgs):
        unknowns.append("An earlier turn is missing from the conversation, so we don't know what was said there.")
    if window.truncated:
        unknowns.append("The conversation is longer than the excerpt shown; earlier messages that explain it may be "
                        "cut off.")
    for m in msgs:
        if m.kind == "message" and not m.speaker and not (focus and focus.message_id == m.message_id):
            unknowns.append(f"We don't know who wrote {turn(m.message_id)}.")
    if focus is not None:
        fm = by_id[focus.message_id]
        if fm.send_status == "draft":
            unknowns.append(f"{turn(fm.message_id).capitalize()} is a draft; we don't know whether it was ever sent.")
        elif fm.send_status == "unknown":
            unknowns.append(f"We don't know whether {turn(fm.message_id)} was actually sent.")
        if not fm.event_time:
            unknowns.append(f"We don't know when {turn(fm.message_id)} was written.")
    if not msgs:
        unknowns.append("None of the messages in this excerpt are available.")

    # ---- policy
    rule_status = policy_lookup.status if policy_lookup else "no_policy_supplied"
    policy_refs = list(policy_lookup.clauses) if policy_lookup else []

    # ---- reason: one plain sentence saying what happened (the case headline); why it surfaced is
    # shown separately from the trigger paths, so it is not repeated here.
    context_missing = bool(window.missing_turns or window.truncated or
                           any("missing_preceding_turn" in (m.flags or []) for m in msgs))
    reason = _reason(focus, attribution_basis, target_speaker, referenced_action, by_id, acts, context_missing)
    if referenced_action is not None:
        referenced_action["status_text"] = status_text(action_status, attribution_basis,
                                                       focus.act if focus is not None else None)

    question = _open_question(target_speaker, focus, attribution_basis, reports, window, msgs, rule_status,
                              policy_lookup, referenced_action, action_status, unknowns, turn)
    return ReviewCard(reason=reason, target_speaker=target_speaker, comm_acts=comm_acts,
                      referenced_action=referenced_action, action_status=action_status, evidence=evidence,
                      counterevidence=counter, open_question=question, unknowns=_dedupe(unknowns),
                      rule_status=rule_status, policy_refs=policy_refs, llm_status=llm_status,
                      generator=GENERATOR)


def _humanize(code) -> str:
    """'sharing_permission_granted' -> 'sharing permission granted'."""
    return re.sub(r"[_\-]+", " ", str(code or "action")).strip().lower()


_TRIM = re.compile(r"\s+(?:and|but|before|after|tonight|today|tomorrow|so|because|when|by|for|asap|now|"
                   r"this (?:morning|afternoon|evening|week)|or)\b.*$", re.I)


_RELATIVE = re.compile(r"\s+(?:I|you|we|he|she|they|that I|which)\s.*$")   # "that stick I left on your desk"


def _trim_phrase(p: str) -> str:
    return _RELATIVE.sub("", _TRIM.sub("", p.strip())).strip()


def _dedupe(items: list[str]) -> list[str]:
    seen, out = set(), []
    for i in items:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


_PROFANITY = re.compile(r"\b(?:damn|bloody|fucking|effing|freaking|goddamn)\s+", re.I)


def _neutral(phrase: str) -> str:
    """Rephrase a destination/object from the speaker's mouth for a third-person headline:
    'my private inbox' -> 'a private inbox', 'your own laptop' -> 'their own laptop'."""
    p = _PROFANITY.sub("", phrase.strip())
    p = re.sub(r"^(?:my|your|his|her|their)\s+own\b", "their own", p, flags=re.I)
    p = re.sub(r"^(?:my|your|his|her|their)\b(?!\s+own\b)", "a", p, flags=re.I)
    p = re.sub(r"^our\b", "the", p, flags=re.I)
    p = re.sub(r"^(?:that|this)\b", "a", p, flags=re.I)
    return re.sub(r"^a (?=[aeiouAEIOU])", "an ", p)


def _obj_phrase(ra: Optional[dict], default: str = "some data") -> str:
    o = (ra or {}).get("object")
    return _neutral(o) if o else default


def _dest_phrase(ra: Optional[dict]) -> str:
    """'to a private inbox' / 'outside the company' / 'somewhere not stated'."""
    ra = ra or {}
    d, kind = ra.get("destination"), ra.get("destination_type")
    if d:
        if "@" in d and kind == "external":
            return "to an outside email address"
        return "to " + _neutral(d)
    return {"external": "outside the company", "internal": "inside the company"}.get(kind, "somewhere not stated")


def headline(basis: str, act: Optional[str], target: Optional[str], ra: Optional[dict],
             reporter: Optional[str] = None) -> Optional[str]:
    """One plain sentence saying what happened, from card fields. None if no transfer is described."""
    obj, dest, who = _obj_phrase(ra), _dest_phrase(ra), (target or "Someone")
    if basis == "own_words":
        if act == "permission":
            return f"{who} asks whether {obj} can be sent {dest}."
        if act == "intent":
            return f"{who} says they will send {obj} {dest}."
        return f"{who} asks for {obj} to be sent {dest}."
    if basis == "quoted":
        return f"{who}'s request to send {obj} {dest} is quoted in a report by {_spk(reporter)}."
    if basis == "reported":
        return f"{_spk(reporter)} reports that {who} asked for {obj} to be sent {dest}."
    if basis == "reported_unknown":
        return f"{_spk(reporter)} reports that someone asked for {obj} to be sent {dest}."
    if basis == "claim":
        return f"{who} says {obj} was sent {dest}."
    if basis == "vague":
        return ("Not enough of the conversation was captured to tell what "
                + (f"{who} was asking for." if target else "was asked."))
    return None


def _action_where(kind: str, destination, destination_type=None) -> str:
    d = str(destination or "").lower()
    if "anyone" in d or "public" in d:
        return "with anyone who has the link" if kind == "shared" else "to anyone who has the link"
    if destination_type == "external" or d.startswith("external"):
        return "with someone outside the company" if kind == "shared" else "to an outside address"
    if destination_type == "internal" or d.startswith("internal"):
        return "with someone inside the company" if kind == "shared" else "inside the company"
    return "to a destination that isn't recorded"


def action_headline(ra: dict) -> str:
    kind = action_kind(ra.get("label") or "")
    return f"A file was {kind} {_action_where(kind, ra.get('destination'), ra.get('destination_type'))}."


def action_kind(label: str) -> str:
    l = label.lower()
    if "shar" in l or "permission" in l or "link" in l:
        return "shared"
    if "copy" in l or "download" in l or "export" in l:
        return "copied"
    return "sent"


_STATUS_TEXT = {
    "independently_observed": "Confirmed by a system record",
    "claimed_completed": "Said to be done, not confirmed",
    "discussed": "Only talked about",
    "unknown": "Not known",
}


def status_text(action_status: str, basis: str, act: Optional[str]) -> str:
    """Action-status wording that fits the act (for display next to the act)."""
    if action_status == "proposed":
        return {"intent": "Planned, not confirmed done",
                "permission": "Permission asked, not confirmed done"}.get(act or "", "Asked for, not confirmed done")
    if action_status == "discussed" and basis in ("quoted", "reported", "reported_unknown"):
        return "Reported by someone else, not confirmed"
    if action_status == "unknown" and basis == "vague":
        return "Unclear what was asked"
    if action_status == "unknown" and basis == "own_words":
        return "Asked for, but the message may never have been sent"
    return _STATUS_TEXT.get(action_status, "Not known")


def _reason(focus, basis, target, ra, by_id, acts, context_missing=False) -> str:
    if focus is not None:
        b = basis
        if focus.act == "reported_request" and basis != "reported":
            b = "reported_unknown"
        h = headline(b, focus.act, target, ra, reporter=focus.speaker)
        if h:
            return h
    if ra:
        return action_headline(ra)
    if context_missing:
        return "Not enough of the conversation was captured to tell what was asked."
    for kind, text in (("hypothetical", "{s} asks a hypothetical question; no real request to send data was found."),
                       ("quotation", "{s} quotes someone else's message; no request to send data was found."),
                       ("warning", "{s} warns against sending data; no request to send data was found."),
                       ("refusal", "{s} declines to send data; no request to send data was found.")):
        a = next((x for x in acts if x.act == kind), None)
        if a is not None:
            return text.format(s=_spk(a.speaker).capitalize() if not a.speaker else a.speaker)
    return "No request to send data was found in this conversation."


def _open_question(target, focus, basis, reports, window, msgs, rule_status, lookup, ra, action_status,
                   unknowns, turn=lambda mid: "this message") -> str:
    """Exactly one plain question, chosen by priority: who, missing context, policy, data, confirmation.
    Phrased so the object never needs subject-verb agreement ('the interview notes' is plural)."""
    obj = _obj_phrase(ra, "the data")
    if focus is not None and target is None:
        if focus.act == "reported_request":
            return f"Who made the request reported in {turn(focus.message_id)}, and is there a record of it?"
        return f"Who wrote {turn(focus.message_id)}?"
    context_missing = bool(window.missing_turns or window.truncated or
                           any("missing_preceding_turn" in (m.flags or []) for m in msgs))
    referent_unstated = focus is not None and not ((ra or {}).get("object") and (ra or {}).get("destination"))
    if context_missing and (focus is None or referent_unstated):
        return "What was said in the part of the conversation that is missing?"
    if focus is not None and any(m.message_id == focus.message_id and m.send_status == "draft" for m in msgs):
        return f"Was the draft in {turn(focus.message_id)} ever sent?"
    if rule_status == "unresolved":
        if lookup and "Conflict" in (lookup.note or ""):
            return "Two policy rules disagree here: which one applies (the policy owner should decide)?"
        return "When did this conversation happen? The date decides which version of the policy applies."
    if rule_status == "documented_exception":
        return f"Was the approved exception still valid, and was it actually used for {obj}?"
    if focus is None:
        if ra:
            return "Did this action let restricted company data leave the company?"
        return "Is there earlier or later conversation that changes what this means?"
    if (ra or {}).get("destination_type") in ("unclear", "unknown"):
        d = (ra or {}).get("destination")
        return f"Is {_neutral(d)} inside or outside the company?" if d else f"Where was {obj} meant to go?"
    if rule_status == "potentially_applicable":
        cid = lookup.clauses[0]["clause_id"] if lookup and lookup.clauses else None
        if cid:
            return f"Does rule {cid} on sending restricted data outside the company cover {obj}?"
    if action_status == "claimed_completed":
        return f"Is there a system record showing that {obj} actually went out?"
    return f"Should {obj} have stayed inside the company under the rules on restricted data?"
