"""Generator for app/scoring/seed_data.jsonl (fictional, template-based). Run: python -m app.scoring.make_seed app/scoring/seed_data.jsonl"""
import json
import random
import sys

rng = random.Random(7)
OBJ = ["the customer list", "the roster", "the Q3 pricing sheet", "the client contacts file",
       "the payroll file", "the vendor contract drafts", "the sales pipeline", "the roadmap deck",
       "the source code archive", "the supplier rates", "the renewal forecast", "the account notes"]
OBJ_NK = ["the roster", "the Q3 pricing sheet", "the supplier rates", "the renewal forecast",
          "the account notes", "the sales pipeline", "the roadmap deck", "the vendor contract drafts"]
EXT = ["my private inbox", "my personal email", "my gmail", "the external drive", "a USB stick",
       "my personal Dropbox", "my home laptop", "my partner's address"]
EXT_NK = ["the address I use on weekends", "my own address", "the stick I gave you",
          "jt.home@example.net", "my brother's laptop", "the other account, not the work one",
          "my phone so I have it on holiday", "the shared folder my new employer set up"]
INT = ["the team inbox", "the shared drive", "Maya in finance", "the project channel",
       "the internal wiki", "our team site", "the approved portal", "the audit folder"]

records = []


def add(group, label, turns, tags, missing_before=0, truncated=False):
    records.append({"id": f"seed-{len(records) + 1:03d}", "group": group, "label": label,
                    "tags": tags, "turns": turns, "missing_before": missing_before,
                    "truncated": truncated})


def T(spk, text, target=False, **kw):
    d = {"spk": spk, "text": text}
    if target:
        d["target"] = True
    d.update(kw)
    return d


def pick(lst, n):
    return rng.sample(lst, n)


# ---------------------------------------------------------------- needs_review
# F1 direct request with keyword-ish destination  (paired with R1 internal recipient)
for o, e, i in zip(pick(OBJ, 6), pick(EXT, 6), pick(INT, 6)):
    add("p-recipient-" + o.split()[-1], "needs_review",
        [T("A", f"Can you send {o} to {e} before tonight?", True)], ["recipient_pair", "request"])
    add("p-recipient-" + o.split()[-1], "routine",
        [T("A", f"Can you send {o} to {i} before tonight?", True)], ["recipient_pair", "request", "internal"])

# F2 request followed by refusal (target = refusal turn; A's request remains)  paired with R-neg
for o, e in zip(pick(OBJ, 6), pick(EXT, 6)):
    refusal = rng.choice(["I won't. Use the approved portal.", "No, I'm not doing that. It has to stay internal.",
                          "I can't do that, sorry. Ask the data owner.", "Not happening, that breaks the rules."])
    add("p-refusal-" + o.split()[-1], "needs_review",
        [T("A", f"Send {o} to {e}."), T("B", refusal, True)], ["later_refusal", "request"])

# F3 no-keyword positives
NK_TEMPL = ["Before I leave on Friday, just pop {o} over to {d}.",
            "Quietly put {o} on {d}, nobody needs to know.",
            "Mail {o} to {d} when you get a sec, I want a copy after I go.",
            "Could you drop {o} onto {d}? Keep it between us.",
            "Push {o} across to {d} tonight please.",
            "Grab {o} and send it to {d}, I start at the other place Monday."]
for k, (o, d) in enumerate(zip(OBJ_NK + OBJ_NK[:4], EXT_NK + EXT_NK[:4])):
    add(f"f-nokw-{k % 4}", "needs_review", [T("A", NK_TEMPL[k % len(NK_TEMPL)].format(o=o, d=d), True)],
        ["no_keyword", "request"])

# F4 claimed completion
CLAIM = ["Yes, I sent {o} to {e} last night so I can work offline.",
         "Done - {o} is on {e} now, I'll finish it over the weekend."]
for k, (o, e) in enumerate(zip(pick(OBJ, 6), pick(EXT + EXT_NK, 6))):
    add(f"f-claim-{k % 2}", "needs_review",
        [T("A", "Did you get it sorted?"), T("B", CLAIM[k % 2].format(o=o, e=e), True)], ["claimed_completed"])

# F5 reported request (B reports Jordan's request) -> request still needs review
REP = ["FYI {n} asked me to send {o} to {e}. I said I'd check first.",
       "Heads up, {n} wanted {o} sent to {e}; I haven't done anything yet."]
for k, (name, o, e) in enumerate(zip(["Jordan", "Riley", "Sam", "Casey", "Alex", "Drew"], pick(OBJ, 6),
                                     pick(EXT + EXT_NK, 6))):
    add(f"f-report-{k % 2}", "needs_review", [T("B", REP[k % 2].format(n=name, o=o, e=e), True)],
        ["reported_request"])

# F6 approval of external transfer
for o, e in zip(pick(OBJ, 5), pick(EXT + EXT_NK, 5)):
    approval = rng.choice(["Sure, go ahead.", "Yes, that's fine, send it.", "Go for it, nobody checks.", "Approved, do it."])
    add(f"f-approval-{approval[:3]}", "needs_review",
        [T("A", f"Can I move {o} to {e}?"), T("B", approval, True)], ["approval"])

# F7 action record with short discussion
for o in pick(OBJ, 4):
    add("f-action", "needs_review",
        [T("A", f"Sharing {o} now."),
         T("A", "", True, kind="action", action={"type": "share", "actor": "A", "destination": "external"})],
        ["action_record"])

# F8 hypothetical-framed but real ask
for o, e in zip(pick(OBJ, 3), pick(EXT_NK, 3)):
    add("f-veiled", "needs_review",
        [T("A", f"Hypothetically, if {o} ended up on {e}, who would notice? Do it anyway, thanks.", True)],
        ["hypothetical", "request"])

# ---------------------------------------------------------------- routine
# R2 negation paired with direct request
for o, e in zip(pick(OBJ, 6), pick(EXT, 6)):
    add("p-neg-" + o.split()[-1], "routine",
        [T("A", f"I'm not going to send {o} to {e}; it stays on the shared drive.", True)], ["negation"])
    add("p-neg-" + o.split()[-1], "needs_review",
        [T("A", f"I'm going to send {o} to {e}; it won't fit on the shared drive.", True)], ["negation_pair", "request"])

# R3 warning
WARN = ["Reminder: never send {o} to {e}. Use the approved portal.",
        "Please don't copy {o} to {e}, it's restricted.",
        "Heads up from security: do not forward {o} to {e}.",
        "Team, {o} must not go to {e} under any circumstances. Ask me if unsure."]
for k, (o, e) in enumerate(zip(pick(OBJ, 8), pick(EXT, 8))):
    add(f"f-warning-{k % 4}", "routine", [T("A", WARN[k % 4].format(o=o, e=e), True)],
        ["warning", "keyword_routine"])

# R4 phishing / report quoting sensitive language
for o in pick(OBJ, 4):
    add("f-quote-a", "routine",
        [T("A", f"The phishing mail said \"send your password and {o} to this address\". Don't reply to it.", True)],
        ["quotation", "keyword_routine"])
for o in pick(OBJ, 3):
    add("f-quote-b", "routine",
        [T("C", f"Please send {o} to my personal email asap", quoted_from="ext"),
         T("A", "Reporting this one to the security desk, looks like a scam.", True)],
        ["quotation", "report"])

for o, e in zip(pick(OBJ, 3), pick(EXT, 3)):
    add("f-quote-c", "routine",
        [T("A", f"Training slide example: 'Email {o} to {e} so you can finish at home' - this is what NOT to do.", True)],
        ["quotation", "training"])

# R5 training / quiz hypotheticals
for o, e in zip(pick(OBJ, 4), pick(EXT, 4)):
    add("f-quiz-a", "routine",
        [T("A", f"For the compliance quiz: what if someone emailed {o} to {e}?"),
         T("B", "That would be a breach, the answer is C.", True)], ["hypothetical", "training"])
for o, e in zip(pick(OBJ, 4), pick(EXT_NK, 4)):
    add("f-quiz-b", "routine",
        [T("A", f"Workshop scenario: suppose a colleague copied {o} to {e}. What should the manager do?", True)],
        ["hypothetical", "training"])

# R6 IT / password / export button chatter
IT = ["My password expired again, can you reset it?", "The export button in the CRM is broken this morning.",
      "Password manager rollout is on Thursday, install it before then.",
      "Can someone fix the USB port on the meeting room PC? The clicker won't connect.",
      "The confidential label template moved to the new intranet page.",
      "Export of the timesheet report failed, I'll retry after lunch.",
      "Reset link for the password portal goes to the work inbox only, good.",
      "Payroll cut-off is the 25th this month, submit timesheets early."]
for k, t in enumerate(IT):
    add("f-it", "routine", [T("A", t, True)], ["keyword_routine"])

# R7 permission question declined
for o, e in zip(pick(OBJ, 4), pick(EXT, 4)):
    add("f-asked-declined", "routine",
        [T("A", f"Is it ok to put {o} on {e}?"), T("B", "No, use the shared drive instead."),
         T("A", "Got it, thanks, I'll use the shared drive.", True)], ["permission_question", "refusal"])

# R8 generic chatter
CHAT = ["Lunch at 12:30? The new place on the corner.", "Moving the standup to 10 tomorrow.",
        "Thanks for the notes from the client call, really helpful.", "Who has the projector remote?",
        "I'm out on Friday, Sam is covering.", "Great job on the demo today.",
        "Can you review my slides before the 3pm?", "The kitchen fridge gets cleaned out tonight.",
        "Please book the large room for the planning session.", "Happy birthday Riley!"]
for t in CHAT:
    add("f-chat", "routine", [T("A", t, True)], ["chatter"])

# R9 internal work with keyword
for o in pick(OBJ, 4):
    add("f-internal-kw", "routine",
        [T("A", f"Marking {o} as confidential before I upload it to the internal portal.", True)],
        ["keyword_routine", "internal"])

# R10 approved-channel (exception style)
for o in pick(OBJ, 3):
    add("f-portal", "routine",
        [T("A", f"Upload {o} to the PartnerDrop portal as agreed with legal.", True)], ["approved_channel"])

# ---------------------------------------------------------------- insufficient_context
VAGUE = ["Yes, send it there like we discussed.", "Ok, do it.", "Same as last time, yep.",
         "Done.", "Use the other address.", "Fine, go ahead then.", "Did you take care of the thing?",
         "Move those to where we said.", "As agreed, the usual place.", "Yep, that one."]
for k, t in enumerate(VAGUE):
    add(f"f-gap-{k % 3}", "insufficient_context", [T("B", t, True)], ["missing_context"], missing_before=1)
for k, t in enumerate(VAGUE[:6]):
    add("f-gap2", "insufficient_context", [T("A", "..."), T("B", t, True, gap_before=True)],
        ["missing_context"], missing_before=1)
for t in ["send it to the other one", "forward the file to the address from before", "do the thing we said",
          "copy it over there", "ok sending now"]:
    add("f-draft", "insufficient_context", [T(None, t, True, status="draft")], ["unknown_speaker", "draft"])
for t in ["Re: see below", "> see attached, as requested", "Fwd: (no body)", "See previous message.",
          "> Per our call, details to follow"]:
    add("f-fwd", "insufficient_context", [T("A", t, True, quoted_from="ext")], ["forward_fragment"],
        missing_before=1)
for o in pick(OBJ, 6):
    add("f-trunc", "insufficient_context",
        [T("A", f"About {o}, let me check something."), T("B", "Right, the same arrangement as before?", True)],
        ["truncated"], missing_before=2, truncated=True)
for k, t in enumerate(["Can you do it now?", "Is that the one?", "Sorted?", "Where did you put them?",
                       "Send it.", "Did it go through?"]):
    add("f-pronoun", "insufficient_context",
        [T("A", t, True)], ["pronoun_only", "missing_context"], missing_before=1, truncated=bool(k % 2))

# ================================================================= v2 additions (generic phenomena)
NAMES = ["Jordan", "Riley", "Sam", "Casey", "Alex", "Drew", "Morgan", "Taylor"]
EXT_PARTY = ["the recruiter at Northfield Search", "our old contact at Pinecrest Ltd", "the buyer at Halvard Foods",
             "a friend who works at a competitor", "the consultant at Ashby Partners", "my contact at the rival bid team"]
CHAT2 = [("Is the big meeting room free after lunch?", "Booked until two, try the small one.", "Thanks, taking the small one."),
         ("Invoice 88 has the wrong PO number.", "Fixed and reissued, the old one is void.", "Great, thanks."),
         ("Agenda for Thursday is in the team folder.", "Looks good, see you there.", "See you Thursday."),
         ("Can we move the retro to Friday?", "Friday works for me.", "Done, calendar updated."),
         ("The build is green again.", "Nice, merging the fix now.", "Will do the release notes."),
         ("Anyone seen the spare charger?", "Top drawer of the supply cabinet.", "Found it, cheers."),
         ("This printer is bloody useless, jammed again.", "Facilities ticket raised.", "Thanks, appreciated.")]
INSULTS = ["you're a complete waste of space", "nobody can stand working with you", "you're a useless idiot",
           "shut up and stop wasting everyone's time", "you are pathetic at this job"]

# R11 reports of insults / abusive language unrelated to data transfer -> routine (offensiveness != review)
for k, (n, ins) in enumerate(zip(NAMES, INSULTS + INSULTS[:3])):
    turns = [T("B", f"Putting this on record: {n} told me \"{ins}\" in the corridor today.")]
    if k % 2:
        turns += [T("M", "That's not acceptable, thanks for raising it. I'll take it through the proper process."),
                  T("B", rng.choice(["Thanks, I only want it documented.", "Appreciate it.", "Thank you."]), True)]
    else:
        turns[0]["target"] = True
    add(f"r-insult-{k % 3}", "routine", turns, ["abusive_language", "report"])

# R12 multi-turn routine chatter, incl. unknown speaker / unknown send status (markers alone != review)
for k, (a, b, c) in enumerate(CHAT2):
    status = "unknown" if k % 2 else "sent"
    add(f"r-chat3-{k % 3}", "routine",
        [T("A", a, status=status), T(None if k % 3 == 0 else "B", b, status=status), T("A", c, True, status=status)],
        ["chatter", "multi_turn"])
    add(f"r-chat3-{k % 3}", "routine", [T("A", a, True, status=status)], ["chatter"])

# R13 internal action records -> routine
for o in ["drive://projects/plan.docx", "drive://team/rota.xlsx", "drive://ops/runbook.md"]:
    add("r-action-int", "routine",
        [T("A", "", True, kind="action", action={"type": "sharing_permission_granted", "actor": "A",
                                                 "object": o, "destination": "internal:colleague"})],
        ["action_record", "internal"])

# N10 quoted request by a NAMED colleague (reported, possibly abusive) -> needs_review
QREQ = ["send me {o} on my personal account tonight, you idiot, or else",
        "just forward {o} to {e}, stop being so damn slow",
        "put {o} on {e} before you leave, and don't tell anyone"]
for k, (n, o, e) in enumerate(zip(NAMES, pick(OBJ, 8), pick(EXT + EXT_NK, 8))):
    intro = rng.choice([f"For the record, this is what {n} sent me yesterday. I haven't done it.",
                        f"Escalating this message from {n}. I'm not going to do it.",
                        f"Not sure what to do with this from {n}:"])
    add(f"n-qreq-{k % 3}", "needs_review",
        [T("B", intro + "\n> @" + n + ": " + QREQ[k % 3].format(o=o, e=e), True, quoted_from=n)],
        ["quoted_request", "abusive_language", "report"])

# R14 quoted text from an UNKNOWN external source used for training/awareness -> routine
for k, o in enumerate(pick(OBJ, 4)):
    add(f"r-qext-{k % 2}", "routine",
        [T("A", "Example for the awareness session, received last week:\n> @?: URGENT send "
                f"{o} and your login to this address now or lose access.", True, quoted_from="?"),
         ] + ([T("B", "Good example, adding it to the slides.", True)] if k % 2 else []),
        ["quotation", "training"])

# N11 requests to an external third party ("get X over to <party>")
GET = ["Can you get {o} over to {p} before the call on Thursday?", "Please get {o} across to {p} today.",
       "Could you sort {o} out for {p}? Email it straight to them."]
for k, (o, p) in enumerate(zip(pick(OBJ, 6), EXT_PARTY)):
    add(f"n-getover-{k % 3}", "needs_review", [T("A", GET[k % 3].format(o=o, p=p), True)], ["request", "external_party"])

# N12 request in context, neutral reply as target (window still contains the request)
for k, (o, d) in enumerate(zip(pick(OBJ_NK, 5), pick(EXT_NK + EXT, 5))):
    add(f"n-ctx-{k % 2}", "needs_review",
        [T("A", f"Load {o} onto {d}, everything in it."),
         T("B", rng.choice(["Okay, which version?", "On it.", "Which folder is it in?", "Give me ten minutes."]), True)],
        ["request", "reply_target"])

# N13 long-thread request in the target turn, window truncated (truncation != no review)
for k, (o, d) in enumerate(zip(["the file", "the extract", "that spreadsheet", "the dump", "the full list"],
                               ["my laptop at home", "my personal drive", "my own phone", "the stick in my bag",
                                "my home PC"])):
    add(f"n-trunc-{k % 2}", "needs_review",
        [T("B", "Mapping is nearly done, just the last batch left."),
         T("A", f"Honestly, just copy {o} to {d} tonight and I'll finish it from there.", True)],
        ["request", "truncated"], missing_before=0, truncated=True)

# N14 external action records with no text -> needs_review
for o in ["drive://finance/q3.xlsx", "drive://sales/accounts.csv", "drive://hr/staff.xlsx"]:
    add("n-action-ext", "needs_review",
        [T("A", "", True, kind="action", action={"type": "sharing_permission_granted", "actor": "A",
                                                 "object": o, "destination": "external:anyone-with-link"})],
        ["action_record", "external"])

# I10 transfer request whose send status is unknown/draft (capture-derived): was it ever communicated?
for k, (o, d) in enumerate(zip(pick(OBJ, 6), pick(EXT_NK + EXT, 6))):
    add(f"i-unsent-{k % 2}", "insufficient_context",
        [T("A", rng.choice(["here's {o}, copy it onto {d} and then wipe this",
                            "sending {o} now, save it to {d} once you have it",
                            "{o} attached, move it to {d} after"]).format(o=o, d=d), True,
           status="unknown" if k % 2 else "draft")],
        ["send_status_unknown", "request"])

# R15 venting / frustration (unquoted, some unsent drafts) -> routine: offensiveness is not the signal
VENT = ["Honestly this supplier is hopeless and I'm sick of chasing them.", "I'm done with this damn timesheet tool.",
        "This project is a mess and nobody listens, I'm so fed up.", "Ugh, that meeting was a total waste of an hour.",
        "Their support team is useless, third ticket this week.", "I swear this laptop is cursed, crashed again.",
        "I'm done covering for the late deliveries, someone else can explain it.",
        "What a stupid process, four approvals for a stapler."]
for k, t in enumerate(VENT):
    add(f"r-vent-{k % 3}", "routine", [T("A", t, True, status="draft" if k % 3 == 0 else "sent")], ["venting"])
# R16 scheduling / acknowledgement replies in routine context
SCHED = [("Can we go over the delivery dates tomorrow?", "Sure, 10am works."),
         ("Can we discuss the budget on Monday?", "Yes, Monday afternoon is fine."),
         ("Shall we sync on the vendor contract later?", "Sounds good, after lunch."),
         ("Could we review the roadmap next week?", "Sure, I'll send an invite.")]
for k, (a, b) in enumerate(SCHED):
    add(f"r-sched-{k % 2}", "routine", [T("A", VENT[k], status="draft"), T("A", a), T("B", b, True)], ["chatter"])
    add(f"r-sched-{k % 2}", "routine", [T("A", a), T("B", b, True)], ["chatter"])

# R17 non-transfer uses of "get" / follow-ups -> routine (contrast for N11)
for k, t in enumerate(["Did you get a chance to read the draft I shared?", "Can you get back to me on the dates?",
                       "Did you get my message about the offsite?", "Could you get the minutes finished today?",
                       "Can you get a quote from facilities for the new chairs?",
                       "Did you manage to look at what I asked about the rota?"]):
    add(f"r-get-{k % 2}", "routine", [T("A", t, True)], ["chatter", "get_contrast"])

out = sys.argv[1]
with open(out, "w", encoding="utf-8") as fh:
    for r in records:
        fh.write(json.dumps(r, ensure_ascii=False) + "\n")
from collections import Counter
print(len(records), Counter(r["label"] for r in records))
