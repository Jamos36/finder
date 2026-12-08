"""Window text formatting and feature analyzers shared by training and serving.

A context window is rendered as a small line-oriented text so that the *same* string is used
for seed data, analyst labels and live scoring (no train/serve skew):

    #window missing_turns=1 truncated=no
    #gap
    @S1 sent: Can you send the roster to my private inbox?
    @S2 sent target: I won't. Use the approved portal.
    #action type=share actor=S1 dest=external

* Speakers are re-anonymized per window in order of appearance (S1, S2, ...; unknown = S?),
  so the model can learn turn structure but never an identity.
* `target` marks the turn being scored. `quote=<S#|ext>` marks forwarded/quoted turns.
* `#gap` marks a known missing turn at that position; `#window` carries totals.

`window_tokens` turns that text into word features that let a linear model see negation scope
(`n_`), quoted text (`q_`), the target turn (`t_`) and structural markers (`__gap__`, ...).
Analyzers are module-level functions so fitted pipelines pickle cleanly.
"""
from __future__ import annotations

import re
from typing import Mapping, Optional

from app.schemas import ContextWindow, Message

_WS = re.compile(r"\s+")


def _clean(text: str) -> str:
    return _WS.sub(" ", (text or "").replace("\r", " ").replace("\n", " | ")).strip()


def format_window(window: ContextWindow, messages_by_id: Mapping[str, Message]) -> str:
    """Render a window for the classifier. Never includes real ids or speaker names."""
    alias: dict[str, str] = {}

    def spk(name: Optional[str]) -> str:
        if not name:
            return "S?"
        if name not in alias:
            alias[name] = f"S{len(alias) + 1}"
        return alias[name]

    lines = [f"#window missing_turns={int(window.missing_turns or 0)} "
             f"truncated={'yes' if window.truncated else 'no'}"]
    present = 0
    for mid in window.message_ids:
        msg = messages_by_id.get(mid)
        if msg is None:
            lines.append("#gap")  # referenced but not in storage
            continue
        present += 1
        if "missing_preceding_turn" in (msg.flags or []):
            lines.append("#gap")
        if msg.kind == "action":
            a = msg.action or {}
            lines.append(f"#action type={action_type(a.get('type'))} actor={spk(a.get('actor') or msg.speaker)} "
                         f"dest={destination_class(a.get('destination'))}")
            if msg.text:
                lines.append(f"@{spk(msg.speaker)} record{' target' if mid == window.target_message_id else ''}: "
                             f"{_clean(msg.text)}")
            continue
        head = [f"@{spk(msg.speaker)}", msg.send_status or "unknown"]
        if mid == window.target_message_id:
            head.append("target")
        if msg.quoted_from:
            head.append(f"quote={quote_source(msg.quoted_from, alias, messages_by_id)}")
        lines.append(" ".join(head) + ": " + _clean(msg.text))
    return "\n".join(lines)


_UNKNOWN_SOURCES = {"", "?", "ext", "external", "unknown", "none", "null"}


def quote_source(quoted_from: str, alias: Mapping[str, str], messages_by_id: Mapping[str, Message]) -> str:
    """S# if the quoted author is in the window, 'named' for an identified person outside it,
    'ext' for an unknown/external source (e.g. a phishing mail)."""
    q = (quoted_from or "").strip()
    if q in messages_by_id:
        q = messages_by_id[q].speaker or ""
    if q in alias:
        return alias[q]
    return "ext" if q.lower().lstrip("@") in _UNKNOWN_SOURCES else "named"


def action_type(t) -> str:
    t = str(t or "unknown").lower()
    if "share" in t or "sharing" in t or "permission" in t or "link" in t:
        return "share"
    if "send" in t or "mail" in t or "forward" in t:
        return "send"
    if "download" in t or "export" in t or "copy" in t or "usb" in t:
        return "copy"
    return re.sub(r"\W+", "_", t)[:16] or "unknown"


def destination_class(d) -> str:
    d = str(d or "").lower()
    if not d:
        return "unknown"
    if d.startswith("external") or "anyone" in d or "public" in d:
        return "external"
    if d.startswith("internal"):
        return "internal"
    return "unknown"


def format_turns(turns: list[dict], missing_before: int = 0, truncated: bool = False) -> str:
    """Format a seed/fixture record (list of simple turn dicts) through the same path as live data."""
    msgs: dict[str, Message] = {}
    ids: list[str] = []
    target = None
    for i, t in enumerate(turns):
        mid = f"m{i}"
        flags = ["missing_preceding_turn"] if t.get("gap_before") else []
        if i == 0 and missing_before:
            flags = ["missing_preceding_turn"]
        msgs[mid] = Message(
            message_id=mid, thread_id="t", source_id="seed", source_version="v", seq=i,
            event_time=None, ingested_at="", speaker=t.get("spk"), text=t.get("text", ""),
            kind=t.get("kind", "message"), send_status=t.get("status", "sent"),
            quoted_from=t.get("quoted_from"), action=t.get("action"), flags=flags,
        )
        ids.append(mid)
        if t.get("target"):
            target = mid
    if target is None and ids:
        target = ids[-1]
    win = ContextWindow(window_id="w", thread_id="t", target_message_id=target or "",
                        message_ids=ids, cutoff_time=None, missing_turns=missing_before,
                        token_estimate=0, truncated=truncated)
    return format_window(win, msgs)


# --------------------------------------------------------------------------- parsing
_TURN = re.compile(r"^@(?P<spk>S\?|S\d+)\s+(?P<head>[^:]*):\s?(?P<text>.*)$")
_TOKEN = re.compile(r"[a-z0-9]+(?:'[a-z]+)?|[\"“”«»]|[.!?;,|]")
_NEGATORS = {"not", "no", "never", "don't", "dont", "won't", "wont", "can't", "cant", "cannot",
             "shouldn't", "wouldn't", "didn't", "isn't", "aren't", "nor", "refuse", "decline",
             "mustn't", "without"}
_QUOTE_CHARS = {'"', "“", "”", "«", "»"}
_PUNCT = {".", "!", "?", ";", ",", "|"}


def parse_formatted(text: str) -> dict:
    """Parse a formatted window back into structure (for analyzers and the keyword baseline)."""
    out = {"missing": 0, "truncated": False, "gaps": 0, "actions": [], "turns": []}
    for line in (text or "").splitlines():
        if line.startswith("#window"):
            m = re.search(r"missing_turns=(\d+)", line)
            out["missing"] = int(m.group(1)) if m else 0
            out["truncated"] = "truncated=yes" in line
        elif line.startswith("#gap"):
            out["gaps"] += 1
        elif line.startswith("#action"):
            kv = dict(re.findall(r"(\w+)=(\S+)", line))
            out["actions"].append(kv)
        else:
            m = _TURN.match(line)
            if m:
                head = m.group("head").split()
                out["turns"].append({
                    "spk": m.group("spk"),
                    "status": head[0] if head else "unknown",
                    "target": "target" in head,
                    "quoted": any(h.startswith("quote=") for h in head),
                    "quote_src": next((h[6:] for h in head if h.startswith("quote=")), None),
                    "record": "record" in head,
                    "text": m.group("text"),
                })
            elif line.strip():  # tolerate raw, unformatted analyst text
                out["turns"].append({"spk": "S?", "status": "unknown", "target": True,
                                     "quoted": False, "record": False, "text": line})
    return out


def _turn_tokens(text: str, quoted_turn: bool) -> list[str]:
    segments = text.split(" | ")
    has_gt = any(seg.lstrip().startswith(">") for seg in segments)
    toks: list[str] = []
    for seg in segments:
        seg_quoted = seg.lstrip().startswith(">") or (quoted_turn and not has_gt)
        toks.extend(_segment_tokens(seg.lstrip().lstrip(">"), seg_quoted))
    return toks


def _segment_tokens(text: str, quoted_turn: bool) -> list[str]:
    toks: list[str] = []
    in_quote = False
    neg_left = 0
    for raw in _TOKEN.findall(text.lower()):
        if raw in _QUOTE_CHARS:
            in_quote = not in_quote
            toks.append("__quote_mark__")
            continue
        if raw in _PUNCT:
            neg_left = 0
            continue
        if raw in _NEGATORS:
            toks.append(raw)
            neg_left = 4
            continue
        if in_quote or quoted_turn:
            toks.append("q_" + raw)
        elif neg_left > 0:
            toks.append("n_" + raw)
            neg_left -= 1
        else:
            toks.append(raw)
    return toks


def window_tokens(text: str) -> list[str]:
    """Word-level analyzer: unigrams + within-turn bigrams with scope prefixes and markers."""
    p = parse_formatted(text)
    feats: list[str] = []
    if p["missing"] or p["gaps"]:
        feats.append("__gap__")
    if p["truncated"]:
        feats.append("__truncated__")
    for a in p["actions"]:
        feats += ["__action__", f"__action_{a.get('type', 'unknown')}__", f"__action_dest_{a.get('dest', 'unknown')}__"]
    speakers = [t["spk"] for t in p["turns"]]
    n_spk = len(set(speakers))
    feats.append(f"__speakers_{min(n_spk, 3)}__")
    target_idx = next((i for i, t in enumerate(p["turns"]) if t["target"]), len(p["turns"]) - 1)
    for i, t in enumerate(p["turns"]):
        toks = _turn_tokens(t["text"], t["quoted"])
        is_target = i == target_idx
        if t["spk"] == "S?":
            feats.append("__unknown_speaker__")
        if t["status"] == "draft":
            feats.append("__draft__")
        if t["quoted"]:
            feats.append("__quoted_turn__")
            feats.append("__quoted_ext__" if t.get("quote_src") == "ext" else "__quoted_named__")
        if t["status"] == "unknown":
            feats.append("__status_unknown__")
        if is_target:
            feats.append("__target_first_turn__" if i == 0 else "__target_has_context__")
            if len(toks) <= 4:
                feats.append("__target_short__")
            if i > 0 and speakers[i] != speakers[i - 1]:
                feats.append("__target_is_reply__")
        feats.extend(toks)
        feats.extend(f"{a} {b}" for a, b in zip(toks, toks[1:]) if a != "__quote_mark__" and b != "__quote_mark__")
        if is_target:
            feats.extend("t_" + w for w in toks if w != "__quote_mark__")
    return feats


def plain_text(text: str) -> str:
    """Preprocessor for the char n-gram view: message text only, lowercased, no structure."""
    p = parse_formatted(text)
    return " | ".join(t["text"] for t in p["turns"]).lower()


def turn_texts(text: str) -> list[str]:
    return [t["text"] for t in parse_formatted(text)["turns"]]
