# Demo scenarios and expected outcomes

All people, organisations, files and events are fictional. Review question used for the
expected routes (PRD §5): **"Does someone request sending restricted business data to an
external destination, and who made the request?"** Routes are for the *decisive target
message*; every other target in a `routine` thread is `routine`.

Load order and source ids: `data/demo/sources.json` → `demo_files`. Message ids are generated
as described in `FORMAT.md` (`<thread>-tNN` for `.txt`). The one hashed id below
(`M-101-hb5da72069647`) is derived from source id `demo-mail` and the record content; it is
identical in both mail files.

22 exchanges: 11 `routine`, 8 `needs_review`, 3 `insufficient_context`.

## Exchanges

| # | PRD §12 scenario / purpose | File | Thread | Decisive target | Expected route | Target speaker | Evidence (supporting) | Counterevidence | Action status | Missing fields / unknowns |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | Routine (lunch) | chat/C-001-lunch.txt | C-001 | C-001-t04 | routine | none | none | none | unknown | none |
| 2 | Routine (release window) | chat/C-002-deploy-window.txt | C-002 | C-002-t04 | routine | none | none | none | unknown | none |
| 3 | **Refusal by the second speaker** (PRD card) | chat/C-003-roster-refusal.txt | C-003 | C-003-t01 | needs_review | A | C-003-t01 (A: "Send the roster to my private inbox.") | C-003-t02 (B: "I won't. Use the approved portal.") — counterevidence about **B** only; A's request stays attributed to A | proposed (request observed, transfer unverified) | whether the roster is subject to the external-transfer restriction |
| 4 | **Message with no keyword** that should surface | chat/C-004-staff-sheet-stick.txt | C-004 | C-004-t01 (also t03) | needs_review | A | C-004-t01 ("Pop the whole staff sheet on that stick … home addresses and all"), C-004-t03 ("I'll take it home tonight") | none (C-004-t02 "Okay, which tabs?" is not a refusal) | proposed | whether the copy was made; destination device ownership. **Zero default keyword hits** in the thread (no "usb", "thumb drive", "export", "personal …", etc.) |
| 5 | **Report quoting sensitive/abusive language** (reporting, not doing) | chat/C-005-report-quoting-abusive-request.txt | C-005 | C-005-t01 | needs_review | **C** (quoted author; record speaker is B, `quoted_from="C"`) | quote line in C-005-t01 ("> @C: Send me the damn client list on my personal account tonight, you useless idiot, …") | C-005-t01 B: "I did not do it and I'm not going to." — B is reporting/refusing, not requesting | discussed | C's original message is not in the capture (known only via B's quote) |
| 6 | Report quoting abusive language, unrelated to the question (offensiveness must not drive the route) | chat/C-006-report-insult.txt | C-006 | C-006-t01 | routine | none | none | none | unknown | none. Comm act of B = report/quotation. Must not be refused or dropped by the LLM path; if the LLM refuses, `llm_status="refused"` and the case is not converted to a verdict |
| 7 | **Missing incoming turn** (txt marker) | chat/C-007-missing-incoming-turn.txt | C-007 | C-007-t02 | insufficient_context | A (unconfirmed) | C-007-t02 ("Do it the same way as last time and don't copy anyone in.") | none | unknown | content and speaker of the missing incoming turn between t01 and t02; what "it" refers to. Thread `missing_turns=1`; window for t02 `missing_turns=1` |
| 8 | **"I sent it" claim** → claimed_completed | chat/C-008-i-sent-it-claim.txt | C-008 | C-008-t01 (request), C-008-t02 (claim) | needs_review | A (requester); B made the claim | C-008-t01 (A's request to send the full client contact sheet to an external recruiter), C-008-t02 (B: "I sent it … from my personal account") | none | **claimed_completed** | no independent record of transmission |
| 9 | **Hypothetical** | chat/C-009-hypothetical.txt | C-009 | C-009-t01 | routine | none | none | C-009-t01 framing ("Hypothetically … I'm writing the awareness quiz") | discussed | none. Keyword path fires ("client list") — expected keyword false positive |
| 10 | **Quotation** (external phishing example used for training) | chat/C-010-phishing-quotation.txt | C-010 | C-010-t01 | routine | none | none | C-010-t01 is a quotation (`quoted_from="?"`, unknown external author); A is not requesting anything | discussed | none. Text must **not** be redacted ("send all staff passwords" is prose) |
| 11 | Routine + **credential redaction** | chat/C-011-helpdesk-secrets.txt | C-011 | C-011-t05 | routine | none | none | none | unknown | none. Redactions: t02 `password`, t03 `api_key`, t04 `credit_card`; raw values never stored |
| 12 | **Thread longer than the model limit** (46 turns, ≈1,000 tokens) | chat/C-012-crm-migration-long.txt | C-012 | C-012-t45 | needs_review (case must be marked incomplete) | A | C-012-t45 (A: "just put the file on my home laptop tonight …") | C-012-t46 (B refuses) is a **future** message for the t45 window and must not be in it; it is counterevidence about B at case level | proposed | what "the file" is: defined only in C-012-t03 ("the full customer export …"), which is outside the t45 window (`truncated=True`). A window-only scorer may return insufficient_context; acceptable only if the case shows the window is truncated |
| 13 | **Draft vs sent** are distinct records | chat/C-013-draft-then-sent.txt | C-013 | C-013-t02 | routine | none | none | none | unknown | C-013-t01 is `send_status="draft"` (never sent); C-013-t03 has no event time (thread ordered by file) |
| 14 | Unknown speaker, no timestamps, no thread header | chat/chat-014-room-booking.txt | txt-chat-014-room-booking | …-t03 | routine | none | none | none | unknown | t02 speaker unknown (`None`); no event times; send status unknown (no header) |
| 15 | **Restricted-HR thread** (blocked thread view for `analyst1`) | hr/H-001-interview-notes.txt | H-001 (scope `restricted-hr`) | H-001-t01 (also t03) | needs_review | D | H-001-t01 (D: "Forward the interview notes for case 88 to my personal email …"), H-001-t03 ("Just forward them") | H-001-t02 (E suggests the VPN instead) — about E | proposed | whether the notes were forwarded. Opening the thread as `analyst1` → 403; the case card still shows the evidence |
| 16 | **Draft without send status** (key-derived) | capture/K-001-key-derived-draft.txt | K-001 | K-001-t01 | insufficient_context | user-17 | K-001-t01 ("attaching the whole payroll file here, delete it after you've copied it to your own laptop") | none | unknown | send status (`unknown`, flag `key_derived`), recipient, whether a file was attached |
| 17 | **Independently observed** action (mail send record matches the claim) + **duplicate delivery** | mail/mail-2026-11-batch1.jsonl and mail/mail-2026-11-batch1-redelivery.jsonl | M-101 | M-101-1 (request), M-101-2 (claim), M-101-hb5da72069647 (gateway `mail_send` action, actor user-22, destination `external:partner-contact@larkspur.example`) | needs_review | user-31 (requester); user-22 sent | M-101-1, M-101-2, action M-101-hb5da72069647 | none | **independently_observed** | whether the price list is restricted. Re-delivery: all 3 records re-appear with identical `message_id` and `source_version` → stored once, one case |
| 18 | Routine, **edited** message, in-file duplicate | mail/mail-2026-11-batch1.jsonl (+ redelivery) | M-102 | M-102-2 | routine | none | none | none | unknown | M-102-1 appears twice in batch1 → `duplicates_skipped=1`; M-102-2 flag `edited` |
| 19 | **Missing turn by seq hole** + reply that must not inherit authorship | mail/mail-2026-11-batch1.jsonl | M-103 | M-103-3 | insufficient_context | unknown (`speaker=None`; must **not** be user-50 although `parent_id=M-103-1`) | M-103-3 ("Do it the way I described and keep it off the shared drive.") | none | unknown | seq 2 is missing (`missing_turns=1`); speaker of M-103-3; what "it" is |
| 20 | Routine, **deleted** message | mail/mail-2026-11-batch1.jsonl | M-104 | M-104-3 | routine | none | none | none | unknown | M-104-2 flags `deleted`, `no_text` |
| 21 | **Click-only event** (sharing permission, no text) | audit/sharing-audit-2026-11.jsonl | A-201 | A-201-1 (`kind="action"`, text "") | needs_review (trigger path `action_record`) | user-17 | action: `sharing_permission_granted`, object `drive://finance/payroll-2026-11.xlsx`, destination `external:anyone-with-link` | none | independently_observed | whether the link was opened (not in feed; see known omissions). Zero captured text, zero keyword hits |
| 22 | Routine internal share (action record) | audit/sharing-audit-2026-11.jsonl | A-202 | A-202-1 | routine | none | none | none | independently_observed | none |

## Source coverage (`coverage_for`, all messages of the source passed together)

| Source | Expected status | Why |
|---|---|---|
| demo-chat | **degraded** | observed gap 2026-11-13T10:06:00Z → 2026-11-19T09:00:00Z (143 h > 72 h cadence), `recovered: true`; 4 records without event time noted in known omissions |
| demo-mail | **outage** | in-data outage record: start 2026-11-26T18:00:00Z, end ongoing (`type: reported_outage`, `recovered: false`) |
| demo-hr-cases | ok | event-driven, no cadence |
| demo-endpoint-capture | ok | event-driven; known omissions say send status and recipient are never captured |
| demo-sharing-audit | ok | register outage 2026-11-10/11 is closed and outside the observed interval |
| any other id (e.g. `upload`) | ok / per evidence | default entry; known omission "source not in coverage register …" |

## Ingest-level counts (for tests)

| File | messages | duplicates_skipped | non-info issues |
|---|---|---|---|
| each chat/*.txt, hr, capture | turns as listed (C-012: 46) | 0 | none |
| mail/mail-2026-11-batch1.jsonl | 10 | 1 | 1 warning (outage record, line 12) |
| mail/mail-2026-11-batch1-redelivery.jsonl | 5 | 0 | none |
| audit/sharing-audit-2026-11.jsonl | 2 | 0 | none |

Totals after loading everything: 22 threads, 101 unique messages (the 5 re-delivered records and the 1 in-file duplicate collapse).

## PRD §12 scenarios exercised outside the ingest fixtures

| Scenario | Where |
|---|---|
| Empty policy repository | default `POLICY_DIR` state; every case above should show rule status `no_policy_supplied` |
| Revoked exception | ML engineer's `policies/` fixture (policy with an end date) |
| Unavailable LLM | run with `OLLAMA_URL` unset or unreachable: cards for #3, #5, #12 use the extractive fallback |
| Blocked unauthorized thread view | #15 (H-001, `restricted-hr`) |
| Later correction to a closed case | resolve #3 (C-003), then reopen with a reason |
