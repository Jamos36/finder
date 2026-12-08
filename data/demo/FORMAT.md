# Ingest formats

`app.ingest.parse_upload(filename, data, source_id)` accepts two formats, chosen by file
extension: `.txt` (one exchange per file) and `.jsonl` / `.ndjson`. Files must be UTF-8
(a BOM is tolerated; undecodable bytes are replaced and reported as an `error` issue).
Files over 25 MB, or with other extensions, are rejected with an issue. A bad line never
aborts the file: it is reported as an `IngestIssue(line, severity, message)` and skipped
(or kept with the unknown parts marked, as described below).

Everything in `data/demo/` is fictional. Secrets in the fixtures are fake.

Validation is done by the Pydantic models in `app/ingest/records.py`: JSONL lines are a
discriminated union on `kind` (`MessageRecord` | `ActionRecord` | `OutageRecord`), and `.txt`
turns are converted to the same record dicts after header/tag parsing, so both formats share
one validation path. Problems that make a record unplaceable (thread_id, kind, action) are
`error` issues and the line is skipped; everything else is a `warning` and the record is kept
with the bad part marked unknown. Issue messages never echo more than a short excerpt of input.

## Rules common to both formats

| Rule | Behaviour |
|---|---|
| Unknown speaker | `speaker = None`, flag `speaker_unknown`. `?`, empty, `unknown`, `null` all mean unknown. |
| Unknown time | `event_time = None`, flag `event_time_unknown` (or `event_time_unparsed` plus a warning). Never invented. |
| Time zones | Aware timestamps are normalised to UTC (`...Z`). Naive ones are kept as written and flagged `event_time_no_tz`; they are not treated as reliable for ordering or gap detection. |
| Event vs ingestion time | `event_time` comes from the source; `ingested_at` is the parse time. |
| Send status | `sent`, `draft` or `unknown`. Default is `unknown`: delivery is never inferred from a line break or from the existence of text. Drafts and sent messages are separate records. Action records always have `unknown`. |
| Authorship | Each record's speaker comes only from that record. A reply, quote or forward never inherits the author of the message it refers to. |
| Redaction | Text and action fields go through `redact_text` before the `Message` is built. Kinds land in `Message.redactions`. See "Redaction" below. |
| `message_id` | Taken from the source when present; otherwise deterministic (see each format). |
| `source_version` | `sv-` + SHA-256 prefix over source id + id + raw record. Same record → same version, across files and re-deliveries. Different content under the same id → new version (the store treats it as a versioned update). |

## `.txt` — one exchange per file

```
# thread: C-003                 optional header; else thread id = "txt-<file name stem>"
# scope: restricted-hr          optional; default "general"
# source: chat-export           optional; stored as flag "source_kind=chat-export"
# send_status: sent             optional default for every turn (application-native sent export)
# capture: key-derived          optional; flags every turn "key_derived"; forces default send_status unknown
# case: CASE-9                  optional; stored as flag "case_id=CASE-9"
# title: free text              optional; ignored
[2026-11-04T09:14:00Z] A: Send the roster to my private inbox.
[2026-11-04T09:15:00Z] B: I won't. Use the approved portal.
B: a turn without a timestamp (event_time = None)
?: a turn whose speaker is unknown (speaker = None)
[missing turn]                  one known missing turn before the next turn
[missing turns: 3]              three known missing turns ("[missing turn x3]" also works)
[draft] [2026-11-23T10:02:00Z] A: unsent draft text     -> send_status "draft"
[sent] A: explicitly sent       -> send_status "sent"
[edited] / [deleted] / [forwarded]   -> flags "edited" / "deleted" / "forwarded"
[seq=17]                        source sequence number
[id=X-42]                       explicit message id
[reply-to=2]                    parent = turn 2 of this file (or [reply-to=<message id>])
[quoted-from=C]                 the turn quotes C
C: For the record, this is what A wrote:
> @A: Send the roster to my private inbox.      quote line; "@A:" on the first quote line sets quoted_from = "A"
> second quoted line                            ("@?:" = quoted author unknown -> quoted_from "?")
  an indented line continues the previous turn
!action type=sharing_permission_granted actor=user-17 object="drive://x.xlsx" destination="external:anyone-with-link"
!outage start=2026-11-26T18:00:00Z end= reason="export job stopped"
```

* Header lines (`# key: value`) are read only before the first turn; any other `#` line is a comment.
* Tags in `[...]` come before the speaker, in any order. A tag starting with a digit is a timestamp.
  Unknown tags are reported and ignored.
* Speaker names: letters, digits, `. _ @ ' -`, up to 64 characters, or `?`.
* Quote lines (`>`) belong to the preceding turn and are kept verbatim in its text, so quote
  boundaries survive. The turn gets flag `contains_quote`. The speaker stays the quoting person.
* A line that is none of the above is kept as a turn with unknown speaker, flag `unparsed_line`, and a warning.
* `!action` lines become `kind="action"` records with empty text, flag `no_text`; `speaker` = `actor`.
* `!outage` lines are not messages; they become a warning issue read by `coverage_for`.
* Missing-turn markers put flags `missing_preceding_turn` and `missing_turns=N` on the next turn
  (or `missing_following_turn` / `missing_following_turns=N` on the last turn if nothing follows).
* Generated message id: `<thread>-t<NN>` where NN is the 1-based turn number in the file
  (markers, comments and quote/continuation lines are not turns). Example: `C-003-t02`.
* `seq` is `None` unless tagged. Within a `.txt` file, file order is the fallback order.

## `.jsonl` — one JSON object per line

| Field | Type | Notes |
|---|---|---|
| `message_id` | string | Optional. Missing → `<thread_id>-h<12 hex>` hashed from source id + the record. |
| `thread_id` | string | **Required**; line skipped with an `error` issue otherwise. |
| `speaker` or `author` | string / null | null or `"?"` = unknown. For action records, falls back to `action.actor`. |
| `text` | string / null | Required for messages (missing → empty text + warning, unless `deleted: true`). Optional for actions. |
| `timestamp` (or `event_time`) | ISO-8601 / null | Event time. |
| `seq` | int / null | Source sequence. Non-integers are ignored with a warning. |
| `parent_id` | string / null | Reply link. |
| `send_status` | `"sent"` / `"draft"` / `"unknown"` | Missing or invalid → `"unknown"`. |
| `kind` | `"message"` / `"action"` / `"outage"` | Default `"message"`. Anything else → line skipped. |
| `action` | object | Required when kind = action: `{type, actor, object, destination, ...extra}`. |
| `access_scope` (or `scope`) | string | Default `"general"`. |
| `quoted_from` | string / null | Message id or speaker quoted/forwarded. Sets flag `contains_quote`. |
| `edited`, `deleted`, `forwarded` | bool | Become flags. |
| `case_id` | string | Becomes flag `case_id=<id>`. |
| `missing_before` | int | Known missing turns before this record (in addition to seq holes). |

Outage record (not a message): `{"kind": "outage", "start": "...Z", "end": null, "reason": "..."}`.
`end: null` means ongoing.

Duplicates: identical records inside one file count toward `IngestResult.duplicates_skipped`.
The same `message_id` with different content inside one file keeps the later record (flag
`revised_in_delivery`, warning). Across files, identical records produce identical
`message_id` and `source_version`, so the store's idempotent write (keyed by `source_version`)
skips them; `assemble_threads` also collapses repeated ids (thread flag
`duplicate_records_collapsed`).

## Threads (`assemble_threads`)

Order: by `seq` if every record in the thread has one; else by event time if every record has
a timezone-aware time; else delivery/file order (thread flag `order_by_seq`,
`order_by_event_time` or `order_by_file`). `missing_turns` = Σ max(explicit marker, seq hole)
per record + trailing markers. Scope: the single scope of all records, or for mixed scopes the
`+`-joined restricted scopes (fail closed; flag `mixed_scope`). Other thread flags:
`has_unknown_speaker`, `has_drafts`, `has_unknown_send_status`, `has_action_records`,
`action_only`, `key_derived`, `missing_turns`, `partial_seq`, `multi_source`.

## Windows (`build_windows`)

One window per record in the thread (messages and actions). Token estimate per record =
ceil(words × 1.3) + 3 (action records count `type actor object destination`). Filled under
`max_tokens` in priority order: target, parent (if earlier), quoted message (if an earlier id),
then preceding turns walking back contiguously until the budget is full. Never includes
later records. `truncated = True` when any earlier turn was left out. `missing_turns` = known
gaps immediately before the records in the window. `cutoff_time` = target's event time (None
if unknown). `window_id` = `w-` + hash(thread, target, (id, source_version) of included records,
max_tokens, redaction version). If the `Thread` did not come from `assemble_threads` in this
process, pass `messages=`.

## Redaction (`redact_text`, version `r1`)

| Kind | Matches |
|---|---|
| `private_key` | `-----BEGIN … PRIVATE KEY-----` blocks (to END or end of text) |
| `password` | value after `password/passwd/passcode/passphrase/pwd/pin` + `:`/`=`; after `is`/`was` only if the value looks machine-like (≥ 6 chars with a digit or symbol); credentials in URLs (`scheme://user:pw@host`) |
| `api_key` | `api_key=…`, `access_key…`, `sk-…`, `AKIA…`/`ASIA…`, `AIza…` |
| `token` | `token: …` (≥ 8 chars), `gh[pousr]_…`, `xox?-…`, JWTs, `Bearer …` |
| `secret` | `secret: …` / `client_secret=…` (≥ 8 chars) |
| `credit_card` | 13–19 digits (spaces/dashes allowed) that pass the Luhn check |
| `ssn` | `ddd-dd-dddd` with valid area/group/serial |

Prose such as "send all staff passwords", "the password is in the vault", order numbers and
phone numbers is left alone. Already-redacted placeholders are not re-matched.

## Coverage register (`data/demo/sources.json`, `coverage_for`)

```json
{"sources": {"<source_id>": {
   "owner": "...", "description": "...", "observed_fields": ["..."],
   "known_omissions": ["..."],
   "expected_cadence_hours": 72,          // null = event-driven, no gap detection
   "expected_messages_per_day": null,     // null = no count reconciliation
   "min_count_ratio": 0.5,                // optional; degraded below ratio × expected
   "last_successful_test": "2026-11-30T08:00:00Z",
   "outages": [{"start": "...", "end": "... or null", "reason": "..."}]}},
 "demo_files": [{"path": "chat/C-001-lunch.txt", "source_id": "demo-chat"}, ...]}
```

The register is modelled by `app.ingest.SourcesManifest` (load it with
`app.ingest.load_manifest(path | dict | None)`; a missing or invalid file gives an empty
register, an invalid source entry falls back to the unregistered default).
`demo_files` lists the fixtures in load order (the re-delivery file comes after the original).
Override the register path with `SOURCES_MANIFEST` or `coverage_for(..., manifest=...)`.
Pass every message observed for the source (all files of the delivery), plus their issues.

* Silence longer than `expected_cadence_hours` between consecutive timed records → gap
  `{type: "observed_gap", recovered: true}` → `degraded`.
* Declared outages (register, or in-data outage records) overlapping the observed interval
  (ongoing ones always count) → `outage` if unrecovered, `degraded` if records arrived after its end.
* Error-severity issues, or observed count below `min_count_ratio × expected`, → `degraded`.
* Unknown source → default entry (owner/cadence unknown, a known omission saying so), never an error.
