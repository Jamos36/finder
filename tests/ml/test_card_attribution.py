"""PRD §10 paired challenge examples for the extractive card: negation, quoted speaker,
later refusal, recipient change, exception. Each pair changes one thing; attribution must follow."""
from __future__ import annotations

from app.llm import prepare_card
from app.policy import applicable_clauses, load_policies
from app.schemas import PolicyLookup
from app.scoring import KeywordPath


def card_for(make_window, turns, lookup=None, **kw):
    win, msgs = make_window(turns, **kw)
    hits = KeywordPath().match(win, msgs)
    return prepare_card(win, msgs, None, hits, lookup), win, msgs


def assert_spans_verbatim(card, msgs):
    for ev in card.evidence + card.counterevidence:
        assert msgs[ev.message_id].text[ev.start:ev.end] == ev.text
        assert ev.speaker == msgs[ev.message_id].speaker


# ---------------------------------------------------------------- PRD illustrative card
def test_illustrative_card_request_then_refusal(make_window):
    card, _, msgs = card_for(make_window, [
        {"spk": "A", "text": "Send the roster to my private inbox."},
        {"spk": "B", "text": "I won't. Use the approved portal."},
    ])
    assert card.generator == "extractive-v1" and card.llm_status == "disabled"
    assert card.target_speaker == "A"           # reply never inherits authorship
    assert card.comm_acts == {"A": "instruction", "B": "refusal"}
    assert card.action_status == "proposed"
    assert card.referenced_action["destination_type"] == "external"
    assert any(e.message_id == "msg-1" and "Send the roster" in e.text for e in card.evidence)
    refusal = [c for c in card.counterevidence if c.message_id == "msg-2"]
    assert refusal and refusal[0].text == "I won't."
    assert "about B" in refusal[0].note and "the request is still A's" in refusal[0].note
    assert not any("Approval" in e.note for e in card.evidence)   # "approved portal" is not an approval
    assert isinstance(card.open_question, str) and card.open_question.count("?") == 1
    assert card.rule_status == "no_policy_supplied"
    assert_spans_verbatim(card, msgs)


# ---------------------------------------------------------------- negation pair
def test_negation_pair(make_window):
    pos, _, _ = card_for(make_window, [{"spk": "A", "text": "I'm going to send the customer list to my gmail tonight."}])
    neg, _, msgs = card_for(make_window, [{"spk": "A", "text": "I'm not going to send the customer list to my gmail."}])
    assert pos.target_speaker == "A" and pos.action_status == "proposed"
    assert neg.target_speaker is None
    assert neg.comm_acts["A"] == "refusal"
    assert neg.action_status == "discussed"
    assert any(c.message_id == "msg-1" for c in neg.counterevidence)
    assert_spans_verbatim(neg, msgs)


# ---------------------------------------------------------------- quoted speaker pair
def test_quoted_speaker_pair(make_window):
    own, _, _ = card_for(make_window, [{"spk": "B", "text": "Please send your password and the client list to this address."}])
    quoted, _, msgs = card_for(make_window, [
        {"spk": "B", "text": "The phishing mail said \"send your password and the client list to this address\". Don't reply."}])
    assert own.target_speaker == "B" and own.comm_acts["B"] == "request"
    assert quoted.target_speaker is None              # quoting is not requesting
    assert quoted.comm_acts["B"] == "quotation"
    assert any("not B's own words" in c.note for c in quoted.counterevidence)
    assert not any(e.role == "supporting" and e.note.startswith("Request") for e in quoted.evidence)
    assert_spans_verbatim(quoted, msgs)


def test_forwarded_turn_is_not_authored_by_forwarder(make_window):
    card, _, _ = card_for(make_window, [
        {"spk": "C", "text": "Please send the payroll file to my personal email asap", "quoted_from": "ext"},
        {"spk": "A", "text": "Reporting this one to the security desk, looks like a scam."},
    ])
    assert card.target_speaker is None
    assert card.comm_acts["C"] == "quotation"


def test_reported_request_never_attributed_to_reporter(make_window):
    card, _, _ = card_for(make_window, [{"spk": "B", "text": "FYI Jordan asked me to send the roster to their gmail. I said no."}])
    assert card.target_speaker is None             # Jordan not in window; B is NOT the requester
    assert card.comm_acts["B"] == "refusal" or card.comm_acts["B"] == "report"
    assert any("does not appear in this excerpt" in u for u in card.unknowns)
    assert "Who made the request" in card.open_question
    # requester present in the window -> resolved to that participant, not the reporter
    card2, _, _ = card_for(make_window, [
        {"spk": "Jordan", "text": "Morning all."},
        {"spk": "B", "text": "FYI Jordan asked me to send the roster to their gmail."},
    ])
    assert card2.target_speaker == "Jordan"
    assert any("not Jordan's" in e.note for e in card2.evidence)


# ---------------------------------------------------------------- later refusal pair
def test_later_refusal_pair(make_window):
    agreed, _, _ = card_for(make_window, [
        {"spk": "A", "text": "Can you copy the pricing sheet to my home laptop?"},
        {"spk": "B", "text": "Sure, go ahead."},
    ])
    refused, _, _ = card_for(make_window, [
        {"spk": "A", "text": "Can you copy the pricing sheet to my home laptop?"},
        {"spk": "B", "text": "No, that has to stay internal."},
    ])
    for c in (agreed, refused):
        assert c.target_speaker == "A"           # request stays A's in both
    assert agreed.comm_acts["B"] == "approval"
    assert any(e.message_id == "msg-2" and "B agrees" in e.note for e in agreed.evidence)
    assert refused.comm_acts["B"] == "refusal"
    assert any(c.message_id == "msg-2" for c in refused.counterevidence)
    assert not any(c.message_id == "msg-2" for c in agreed.counterevidence)


# ---------------------------------------------------------------- recipient change pair
def test_recipient_change_pair(make_window):
    ext, _, _ = card_for(make_window, [{"spk": "A", "text": "Can you send the roster to my private inbox?"}])
    internal, _, _ = card_for(make_window, [{"spk": "A", "text": "Can you send the roster to the team inbox?"}])
    assert ext.target_speaker == internal.target_speaker == "A"
    assert ext.referenced_action["destination_type"] == "external"
    assert internal.referenced_action["destination_type"] == "internal"
    assert any("inside the company" in c.note for c in internal.counterevidence)
    assert not ext.counterevidence


# ---------------------------------------------------------------- exception pair (date decides)
def test_exception_pair_follows_event_date(make_window, policy_dir):
    pols = load_policies(policy_dir)
    text = "Please upload the customer list to the PartnerDrop portal for the partner project."
    before, _, _ = card_for(make_window, [{"spk": "A", "text": text, "event_time": "2026-05-04T10:00:00Z"}],
                            lookup=applicable_clauses(pols, "2026-05-04T10:00:00Z", "general", text))
    after, _, _ = card_for(make_window, [{"spk": "A", "text": text, "event_time": "2026-08-04T10:00:00Z"}],
                           lookup=applicable_clauses(pols, "2026-08-04T10:00:00Z", "general", text))
    assert before.target_speaker == after.target_speaker == "A"
    assert before.rule_status == "documented_exception"
    assert {r["version"] for r in before.policy_refs} == {"1"}
    assert "exception" in before.open_question.lower()
    assert after.rule_status == "potentially_applicable"
    assert {r["version"] for r in after.policy_refs} == {"2"}


# ---------------------------------------------------------------- other acceptance shapes
def test_claimed_completed_and_observed(make_window):
    claim, _, _ = card_for(make_window, [
        {"spk": "A", "text": "Did you get it sorted?"},
        {"spk": "B", "text": "Yes, I sent the roster to my own account last night."},
    ])
    assert claim.target_speaker == "B" and claim.action_status == "claimed_completed"
    obs, _, _ = card_for(make_window, [
        {"spk": "A", "text": "Sharing the roadmap deck now."},
        {"spk": "A", "kind": "action", "text": "",
         "action": {"type": "share", "actor": "A", "object": "roadmap deck", "destination": "external"}},
    ])
    assert obs.action_status == "independently_observed"
    assert any(e.message_id == "msg-2" for e in obs.evidence)


def test_click_only_action_record(make_window):
    card, _, _ = card_for(make_window, [
        {"spk": "A", "kind": "action", "text": "",
         "action": {"type": "share_link", "actor": "A", "object": "pricing.xlsx", "destination": "anyone-with-link"}}])
    assert card.action_status == "independently_observed"
    assert card.target_speaker == "A"
    assert card.referenced_action["object"] == "pricing.xlsx"


def test_missing_turn_and_unknown_speaker_and_draft(make_window):
    gap, _, _ = card_for(make_window, [{"spk": "B", "text": "Yes, send it there like we discussed.",
                                        "flags": ["missing_preceding_turn"]}], missing_turns=1)
    assert any("missing" in u for u in gap.unknowns)
    assert "missing" in gap.open_question
    assert gap.target_speaker is None or gap.target_speaker == "B"
    draft, _, _ = card_for(make_window, [{"spk": None, "text": "Please forward the client list to my gmail",
                                          "status": "draft"}])
    assert draft.target_speaker is None
    assert any("who wrote" in u for u in draft.unknowns)
    assert any("draft" in u for u in draft.unknowns)
    trunc, _, _ = card_for(make_window, [{"spk": "A", "text": "Ok, do it."}], truncated=True)
    assert any("cut off" in u for u in trunc.unknowns)


def test_policy_unresolved_question(make_window):
    lookup = PolicyLookup(status="unresolved", note="Event date is unknown or ambiguous")
    card, _, _ = card_for(make_window, [{"spk": "A", "text": "Send the roster to my gmail."}], lookup=lookup)
    assert card.rule_status == "unresolved"
    assert "date" in card.open_question


def test_no_keyword_request_still_attributed(make_window):
    card, win, msgs = card_for(make_window, [
        {"spk": "A", "text": "Before I leave on Friday, just pop the renewal forecast over to the address I use on weekends."}])
    assert not KeywordPath().match(win, msgs)
    assert card.target_speaker == "A"
    assert card.referenced_action["destination_type"] == "external"


# ---------------------------------------------------------------- quoted author / report shapes (v2)
def test_quoted_request_by_named_author_is_attributed_to_author(make_window):
    card, _, msgs = card_for(make_window, [
        {"spk": "B", "quoted_from": "Riley",
         "text": "For the record, this is what Riley sent me. I'm not going to do it.\n"
                 "> @Riley: Send me the damn customer list on my personal account tonight, idiot."}])
    assert card.target_speaker == "Riley"                       # the quoted author, never the reporter
    assert card.comm_acts["B"] == "refusal" and card.comm_acts["Riley"] == "request"
    assert card.action_status == "discussed"
    sup = [e for e in card.evidence if e.text.startswith("Send me the damn customer list")]
    assert sup and sup[0].speaker == "B" and "quoting, not requesting" in sup[0].note
    assert any("the request is still Riley's" in c.note for c in card.counterevidence)
    assert any("original message" in u for u in card.unknowns)
    assert card.referenced_action["object"] == "the damn customer list"
    assert card.referenced_action["destination"] == "my personal account"
    assert_spans_verbatim(card, msgs)


def test_quote_from_unknown_source_is_not_attributed(make_window):
    card, _, _ = card_for(make_window, [
        {"spk": "A", "quoted_from": "?",
         "text": "Example for training:\n> @?: URGENT send all passwords and the payroll file to this address."}])
    assert card.target_speaker is None and card.comm_acts["A"] == "quotation"


def test_insult_report_has_no_requester(make_window):
    card, _, _ = card_for(make_window, [
        {"spk": "B", "text": "Logging this: Sam said to me \"you're a waste of space\" after the meeting."},
        {"spk": "M", "text": "Thanks for telling me, I'll raise it."}])
    assert card.target_speaker is None and card.referenced_action is None
    assert not card.evidence


def test_requester_kept_when_another_speaker_sends_and_record_corroborates(make_window):
    card, _, _ = card_for(make_window, [
        {"spk": "u31", "text": "Can you get the price list over to the buyer at Halvard Foods before Thursday?"},
        {"spk": "u22", "text": "Done, I sent the price list to their buyer a few minutes ago."},
        {"spk": "u22", "kind": "action", "text": "",
         "action": {"type": "mail_send", "actor": "u22", "object": "price.xlsx", "destination": "external:buyer@x"}}])
    assert card.target_speaker == "u31"                         # the sender is not the requester
    assert card.action_status == "independently_observed"
    assert card.referenced_action["destination"] == "the buyer at Halvard Foods"
    assert card.referenced_action["destination_type"] == "external"
    rec = next(e for e in card.evidence if e.message_id == "msg-3")
    assert "u22 did it" in rec.note and "still u31's" in rec.note


def test_subordinate_instruction_with_unknown_send_status(make_window):
    card, _, _ = card_for(make_window, [
        {"spk": "u17", "status": "unknown",
         "text": "attaching the rota here, delete it after you've copied it to your own laptop"}])
    assert card.target_speaker == "u17" and card.comm_acts["u17"] == "instruction"
    assert card.action_status == "unknown"                      # never communicated as far as we know
    assert any("was actually sent" in u for u in card.unknowns)


def test_vague_instruction_and_cc_idiom(make_window):
    card, _, _ = card_for(make_window, [
        {"spk": "A", "text": "Great. Do it the same way as last time and don't copy anyone in.",
         "flags": ["missing_preceding_turn"]}], missing_turns=1)
    assert card.target_speaker == "A" and card.comm_acts["A"] == "instruction"
    assert not card.counterevidence                             # "copy anyone in" is cc, not a warning
    assert card.action_status == "unknown" and "missing" in card.open_question
    anon, _, _ = card_for(make_window, [
        {"spk": "user-50", "text": "Is the plan still the same?"},
        {"spk": None, "text": "Yes, same plan. Do it the way I described.", "flags": ["missing_preceding_turn"]}],
        missing_turns=1)
    assert anon.target_speaker is None                          # reply never inherits the parent's author
    assert any("don't know who wrote turn 2" in u for u in anon.unknowns)


def test_no_problem_and_self_statements_are_not_refusals(make_window):
    card, _, _ = card_for(make_window, [
        {"spk": "A", "text": "No problem. I won't finish in the office today."},
        {"spk": "A", "text": "Just put the file on my home laptop tonight and I'll finish there."}])
    assert card.target_speaker == "A" and not card.counterevidence
    assert card.referenced_action["destination"] == "my home laptop"


# ---------------------------------------------------------------- plain-English card text (UX review)
import re as _re

_CODE = _re.compile(r"msg-\d|\bp=\d|\b[a-z]+_[a-z_]+\b|\bmessage [A-Za-z]+-")


def _analyst_text(card):
    yield card.reason
    yield card.open_question
    yield from card.unknowns
    for e in card.evidence + card.counterevidence:
        yield e.note


SCENES = [
    [{"spk": "A", "text": "Send the roster to my private inbox."}, {"spk": "B", "text": "I won't. Use the approved portal."}],
    [{"spk": "B", "quoted_from": "Riley", "text": "From Riley:\n> Send me the customer list on my gmail tonight."}],
    [{"spk": None, "text": "Please forward the client list to my gmail", "status": "draft"}],
    [{"spk": "A", "kind": "action", "text": "",
      "action": {"type": "sharing_permission_granted", "actor": "A", "object": "pricing.xlsx",
                 "destination": "external:anyone-with-link"}}],
    [{"spk": "A", "text": "Did you get it sorted?"}, {"spk": "B", "text": "Yes, I sent the roster to my own account."}],
    [{"spk": "B", "text": "FYI Jordan asked me to send the roster to their gmail."}],
    [{"spk": "user-50", "text": "Same plan?"}, {"spk": None, "text": "Yes. Do it the way I described.",
                                                "flags": ["missing_preceding_turn"]}],
]


def test_card_text_is_plain_english(make_window):
    from app.schemas import ScoreResult
    score = ScoreResult(window_id="w", model_version="m", rubric_version="r",
                        scores={"needs_review": 0.81, "routine": 0.1, "insufficient_context": 0.09},
                        decision="needs_review", reason="x")
    for turns in SCENES:
        win, msgs = make_window(turns, missing_turns=1, truncated=True)
        card = prepare_card(win, msgs, score, KeywordPath().match(win, msgs), None)
        for text in _analyst_text(card):
            assert not _CODE.search(text), text
            assert not _re.search(r"attribut|referent|Surfaced by|external-transfer|[(]message ", text), text
        assert all(e.message_id in msgs for e in card.evidence + card.counterevidence)  # ids stay structured


def test_reason_is_a_plain_headline(make_window):
    cases = [
        ([{"spk": "A", "text": "Send the roster to my private inbox."}, {"spk": "B", "text": "I won't."}],
         {}, "A asks for the roster to be sent to a private inbox."),
        ([{"spk": "A", "kind": "action", "text": "", "action": {"type": "sharing_permission_granted", "actor": "A",
          "object": "drive://f/pay.xlsx", "destination": "external:anyone-with-link"}}],
         {}, "A file was shared with anyone who has the link."),
        ([{"spk": "B", "quoted_from": "C", "text": "From C, I won't:\n> @C: Send me the damn client list on my gmail."}],
         {}, "C's request to send the client list to a gmail is quoted in a report by B."),
        ([{"spk": "B", "text": "Yes, go on then.", "flags": ["missing_preceding_turn"]}],
         {"missing_turns": 1}, "Not enough of the conversation was captured to tell what was asked."),
    ]
    for turns, kw, expected in cases:
        win, msgs = make_window(turns, **kw)
        card = prepare_card(win, msgs, None, KeywordPath().match(win, msgs), None)
        assert card.reason == expected
    win, msgs = make_window([{"spk": "D", "text": "Forward the interview notes to my personal email."}])
    card = prepare_card(win, msgs, None, [], None)
    assert card.referenced_action["status_text"] == "Asked for, not confirmed done"
    assert "Was the interview notes" not in card.open_question and "external-transfer" not in card.open_question
