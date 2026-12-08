# Conversation review: UX specification

Owner: UX designer. Audience: the frontend engineer building `web/**` in vanilla HTML, CSS and ES modules. No build step, no CDN, no web fonts.

Companion files:

- `docs/design/tokens.css` holds every design token and the core component classes. Copy it unchanged into the top of `web/styles.css`.
- `docs/design/mockup.html` is a static, self-contained high-fidelity mockup of the home screen. Open it in a browser. Where the mockup and this spec disagree, this spec wins.

The user's one requirement: "just a simple interface that anyone can use that just makes sense." Every decision below is tested against it.

---

## 1. Guiding principles

1. One screen does the job. Analysts spend almost all their time on the Review screen. Everything they need to decide a case is on it, in reading order, without tabs.
2. Read top to bottom, decide at the bottom. A case reads like a short report: why it surfaced, who said what, what supports it, what weighs against it, the open question, then the decision. The primary action is always in the same place.
3. One obvious next step. Each case state has exactly one primary (filled) button. Everything else is a plain secondary button or sits in a "More" menu.
4. Show the quote, separate the reading. A quote is a fact. What the system thinks it means is an opinion. They are visually separate, and the analyst can disagree with the reading without touching the quote.
5. Plain words, no codes. No raw enum values on screen (`needs_review`, `pending_adjudication`, `llm_status`). Use the copy tables in section 10. IDs appear only in monospace, as secondary metadata.
6. Calm about failure. A missing AI summary, a blocked conversation or an empty policy folder are normal operating states. Use neutral banners, not red alarms. Red is reserved for a failed save and destructive actions.
7. Conversations, never people. No per-person scores, rankings, counts or "risk" labels anywhere. Speakers appear only inside a case, under their pseudonym.
8. Never colour alone. Every colour signal also has a word and a shape or glyph.

### Visual direction

A calm case file. Warm paper background, white panes, deep harbour-teal accent, ink text. Quotes are set in a book serif so spoken words look different from interface chrome. Supporting passages use an ink-blue solid rule. Contrary passages use an ochre double rule. No gradients, no purple, no glassmorphism, no emoji. Density is moderate: analysts read for long periods, so line length stays under about 80 characters in the case pane.

---

## 2. Information architecture

Three destinations only. I merged "Sources" and "Add data" into one Data page: both answer "what data do we have and is it complete", and analysts reach for them together.

| Nav label | Route | Purpose |
|---|---|---|
| Review | `#/review` and `#/review/{caseId}` | Home. Queue on the left, selected case on the right |
| Data | `#/data` | Add files, load sample data, see source coverage and gaps |
| Rules and model | `#/rules` | Written rules (policies), current model, retrain, AI summary status, queue figures |

Routing uses `location.hash` so it works with static file serving. Deep link `#/review/C-0042` opens that case. Browser back and forward must work. Unknown routes go to `#/review`.

### Global header (all pages, 56px high)

Left to right:

1. Product name: "Conversation review" (text, links to `#/review`).
2. Nav: Review · Data · Rules and model. Current page uses `aria-current="page"` and a 2px teal underline.
3. Spacer.
4. AI status indicator (from `GET /api/health`), small text with a dot glyph:
   - `llm.enabled && llm.reachable`: "AI summaries on"
   - `llm.enabled && !llm.reachable`: "AI summaries paused" (ochre dot)
   - `!llm.enabled`: "AI summaries off" (grey dot)
   - Clicking it goes to `#/rules` (AI section).
5. Analyst identity picker: see section 9.
6. Help button: "?" icon button, `aria-label="Keyboard shortcuts"`, opens the shortcuts dialog.

A skip link "Skip to case" is the first focusable element.

---

## 3. Review screen (home)

### Layout

```
┌───────────────────────────────── header ──────────────────────────────────┐
├──────── queue pane 380px ───────┬──────────── case pane (fluid) ──────────┤
│ [Search conversations…      ]   │  sticky case header (id, status, action)│
│ Open 12 · Mine 3 · Waiting 4 ·  │  banners (only when relevant)           │
│ Closed 20 · All                 │  Why this surfaced                      │
│ ─────────────────────────────── │  Who said what                          │
│ queue items (scroll)            │  The exchange                           │
│                                 │  Evidence  |  Weighs against            │
│                                 │  Open question                          │
│                                 │  What we know                           │
│                                 │  Full conversation (collapsed)          │
│                                 │  History · About this summary           │
│                                 │  sticky action bar (bottom)             │
└─────────────────────────────────┴─────────────────────────────────────────┘
```

Both panes scroll independently. The page itself does not scroll on wide screens. The case content column has `max-width: var(--case-max)` and is left-aligned inside the pane with 24px padding.

### 3.1 Queue pane

Search field at top. Placeholder: "Search cases". `aria-label="Search cases"`. Debounce 250ms, sends `q=` to `GET /api/queue`. Clear button (×) appears when there is text, `aria-label="Clear search"`.

Filter tabs (`role="tablist"`), each with a count in muted text:

| Tab | API call | Meaning |
|---|---|---|
| Open | `status=open` | Everything not closed. Default |
| Mine | `status=open`, then client filter `assignee == me` | Cases you are reviewing |
| Waiting | `status=pending_context` and `status=pending_adjudication` merged | Waiting for context or with a senior reviewer |
| Closed | `status=resolved` | Decided cases |
| All | `status=all` | Everything |

Counts come from `GET /api/stats` where possible, else from the loaded list length. Remember the selected tab in `localStorage` (`cr.queueTab`).

The API returns the queue already sorted (priority, completeness, age). Do not re-sort on the client. Show a one-line note under the tabs in muted text: "Sorted by priority, then missing context, then oldest first".

#### Queue item

A `<button>` inside an `<li>`; the list is `role="listbox"`-free plain list for simplicity, with `aria-current="true"` on the selected item.

```
C-0042 · [Needs a look]                         2 days ago
A asks for a roster to be sent to a private inbox
[In review · you]  ⌕ Keyword  ◆ Model  ▣ Activity  · 3 alerts · Missing context
```

- Line 1: case ID (mono, muted), routing chip, age (relative, `title` holds the full date "8 December 2026, 9.14am").
- Line 2: the case reason, max 2 lines, ellipsis.
- Line 3: workflow status tag, trigger path icons with short words, then optional facts. Separate them with spacing only, not "·" characters (a dot orphans at the start of a wrapped line):
  - "3 alerts" when `alert_count > 1` (duplicates grouped).
  - "Missing context" when the case has missing turns or a truncated window.
  - Lock glyph with "Restricted" when you cannot open the full conversation.
- New cases that nobody has opened show a small teal dot before the reason (`.q-item--unread`, with `<span class="sr-only">New. </span>`).
- Accessible name: built from the visible text, so a screen reader hears "C-0042, needs a look, A asks for a roster to be sent to a private inbox, in review by you, 3 alerts, 2 days ago".

No model score number in the queue. The score is about the conversation and appears inside the case (section 3.2.4).

#### Queue states

| State | What shows |
|---|---|
| Loading | 6 skeleton rows (`.skel`), `aria-busy="true"` on the list |
| Empty, no data at all (first run) | Queue shows nothing; the case pane shows the first-run panel (section 7.1) |
| Empty for this filter | Centered muted text. Open: "No open cases. You are all caught up." Mine: "You are not reviewing any cases. Pick one from Open." Waiting: "Nothing is waiting." Closed: "No closed cases yet." Search: "No cases match "{q}"." with a "Clear search" button |
| Error | Inline banner in the pane: "We could not load the queue. Check that the app is running, then try again." Button: "Try again" |

### 3.2 Case pane

When no case is selected and the queue has items, show a quiet placeholder: "Choose a case from the list to start." with "Tip: press J and K to move through cases."

Selecting a queue item loads `GET /api/cases/{id}`, updates the hash and moves focus to the case headline (`tabindex="-1"`). Keep the previous case on screen with reduced opacity while loading (no blank flash); show a 2px teal progress line under the case header.

#### 3.2.1 Case header (sticky at top of the pane)

```
C-0042  ·  [Needs a look]  [In review · you]        Version 4
A asks for a roster to be sent to a private inbox            (serif, 24px)
Opened 6 December 2026 · 3 alerts grouped · Thread T-118
```

- Headline: the case `reason` (the same sentence as the queue item, so the analyst sees they opened the right case), falling back to `card.reason`. Set in `--font-quote`, `--fs-xl` (`--fs-lg` under 760px), `max-width: 48ch`. It is an `<h1>`. The dialog subtitles use the same sentence.
- Status tag shows the assignee: "In review · you" or "In review · Priya".
- "Version 4" in muted text. It reminds users that edits are versioned and helps explain conflicts.

#### 3.2.2 Banners (stack under header, only if relevant, in this order)

1. Conflict (danger): see section 7.5.
2. Not yours: "Priya is reviewing this case. You can read it. To make changes, take it over." Button: "Take over".
3. Waiting for context (warn): "Waiting for context. You asked: "{question}"." When quoting user text, add the closing full stop only if the text does not already end in a full stop, question mark or exclamation mark. Muted line: "Asked by {who} on {date}."
4. With senior reviewer (info): "With a senior reviewer. Note: "{note}"."
5. Closed (neutral): "Closed as {decision label} by {who} on {date}." Second line: the rationale in full.
6. Restricted conversation (neutral, lock glyph; rendered directly after item 2 so it is seen early), whenever `thread_restricted` is true: "Restricted conversation. You can read the summary and the excerpt below. Only someone with access to "{scope}" can open the full conversation or record a decision." On a closed case: "Restricted conversation. The full conversation is outside your access ("{scope}")."
7. Rules-based summary (neutral, calm): see section 7.6.
8. Missing context (warn): "Part of this conversation is missing. {n} earlier messages were not in the export." Or, when truncated: "This conversation is longer than the model can read at once. Something important may be outside the part it read." Link: "Show full conversation".

#### 3.2.3 Why this surfaced

Section title: "Why this surfaced". Lead sentence = `card.reason` is already the headline, so this section lists the trigger paths as rows:

| Trigger path | Row copy |
|---|---|
| `keyword` | Glyph ⌕ "Keyword match" · "Matched "private inbox" in message 1" |
| `model` | Glyph ◆ "Flagged by model" · "The model rated this "Needs a look" (87% confident)" |
| `action_record` | Glyph ▣ "Activity record" · "File shared to an outside address at 9.02am" (from the action record `{type, actor, object, destination}`) |

If more than one alert is grouped, a disclosure button below: "3 alerts grouped into this case" (expands a list of alert IDs in mono with their path and time). Copy above the list: "These alerts point at the same conversation, so we show them as one case. Each alert ID is kept."

#### 3.2.4 Who said what

Section title: "Who said what". One row per speaker from `card.comm_acts`:

```
[A]  A   Request          Focus of this review
[B]  B   Refusal
```

- Speaker chip (letter, tinted by order of appearance, `data-i="1..4"`), pseudonym, act label (section 10.4).
- The `card.target_speaker` row gets a tag "Focus of this review".
- If `target_speaker` is null: muted line "The system could not tell whose message to focus on."
- Below the rows, muted helper: "Each person's part is judged separately. B refusing does not change what A asked for."
  Show this helper only when there are 2 or more speakers with different acts.
- Unknown speaker shows chip "?" and name "Unknown speaker".

#### 3.2.5 The exchange

Section title: "The exchange". Subtitle muted: "The part of the conversation the summary is based on."

Render the window messages as `.turn` rows: turn number (mono), speaker chip, name, time ("9.01am" or "Time not known"), and text in the serif. Highlight evidence spans inline with `mark.hl--support` or `mark.hl--contrary`, and keyword hits with `mark.hl--keyword`. Each `<mark>` gets an `aria-label` prefix via a visually hidden span: "Supporting passage:" or "Contrary passage:".

Message markers, shown as small muted tags after the name:

- Draft: "Draft · not known to be sent"
- `send_status = unknown`: nothing (it is the common case)
- Edited: "Edited"
- Deleted: "Deleted"
- Quote or forward: "Quoting {quoted_from}"
- Redactions: "Some details hidden" with `title` listing the redaction kinds
- Corrected speaker: "Speaker corrected from {original} by {who}"

A known gap (`missing_preceding_turn` or `missing_turns > 0`) renders a hatched `.turn--gap` row: "Missing message · not in the export".

An action record (`kind = action`) renders as a `.turn--action` row with the ▣ glyph and sans text: "File shared · roster_q4.xlsx · to an outside address · by A".

Each turn has a small quiet "More" menu (⋯, `aria-label="More actions for message {n}"`) with one item: "Wrong speaker?" (opens the correct-speaker dialog, section 5.6). Show it only when you are the assignee and the conversation is not restricted for you.

#### 3.2.6 Evidence and counterevidence

Section title: "Passages". Two columns side by side on wide screens, stacked on narrow (supporting first).

Left column title: "+ Supports a review" (`.ev--support`). Right column title: "− Weighs against" (`.ev--contrary`).

Each passage is an `.ev` block:

```
[A] A said                                     Message 1
"Send the roster to my private inbox."
───────────────────────────────────────────────────────────
How the summary reads it: A asks for a staff roster to go to
an inbox outside the company.
[I read this differently]
```

- The column heading carries the kind, with word and glyph: "+ Supports a review" or "− Weighs against". Passages do not repeat it (the repeat was clutter in design review). Each passage's tint and rule style (solid blue or double ochre) still mark its kind.
- Attribution line: speaker chip and "{speaker} said", with the message link at the right end of the same line. If speaker is null: "Unknown speaker said".
- "Message 1" is a link that scrolls to and briefly outlines that turn in The exchange (or the full conversation).
- Quote: verbatim `text`, serif, with typographic quotes added by CSS. Never edit or truncate it. If longer than 400 characters, clamp to 6 lines with a "Show all" toggle.
- Reading: "How the summary reads it:" then `note`. If `note` is empty, omit the reading block.
- Action: secondary small button "I read this differently". Shown when you are the assignee, the case is not closed, and the conversation is not restricted for you (the backend refuses this action without access). Opens the reject-interpretation dialog (section 5.5).
- After rejection: the reading is struck through, a tag "You disagreed with this reading" (or "{who} disagreed") appears, and the analyst's note shows beneath in a white box labelled "Analyst reading:". The quote itself never changes, and a muted line reads "The quote is exact. Only the reading was challenged."

Empty columns:

- No supporting passages: "No passage was picked as supporting. This case may have come from an activity record or keyword alone."
- No contrary passages: "Nothing in the exchange weighs against a review. Check the full conversation before deciding."

The second empty message matters: absence of counterevidence is not proof. It nudges the analyst to the full thread.

#### 3.2.7 Open question

A teal-ruled callout, larger text:

```
Open question
Was the roster covered by the rule on sending data outside the company?
[Ask for context]
```

- Exactly one question (`card.open_question`).
- "Ask for context" is a secondary button and opens the request-context dialog prefilled with the question.

#### 3.2.8 What we know

A two-column definition list (`<dl>`), labels left in muted text:

| Label | Value |
|---|---|
| What happened | Action status in plain words (section 10.5). For example: "Request seen. Not confirmed that anything was sent." |
| The action | From `referenced_action`: "Send roster · from A · to a private inbox". Omit fields that are null |
| Written rules | Rule status (section 10.6). If `policy_refs` exist, list each as "{policy title or ID} · clause {clause_id} · version {v}" with a "Show clause" disclosure that reveals the clause text |
| Still unknown | Bulleted `card.unknowns`, or "Nothing flagged" |

#### 3.2.9 Full conversation

Collapsed by default. A full-width secondary button: "Show full conversation". Keyboard: `T`.

On click, call `GET /api/cases/{id}/thread`:

- Loading: 4 skeleton turns.
- 200: render all turns in the same `.turn` format. Turns inside the reviewed window keep a white background; turns outside it use `.turn--outside` (transparent background, secondary text). A thin muted divider labels the window: "Start of the part the summary used" and "End of the part the summary used". Highlights stay. Button label becomes "Hide full conversation".
- 403: see section 7.4.
- Other errors: inline banner "We could not load the conversation. Try again." with a "Try again" button.

Cache the thread for the selected case until the case version changes.

#### 3.2.10 History

Collapsed disclosure "History (6 changes)". Each row: date and time, who, what in plain words, version number. Examples:

- "Version 1 · 6 December 2026, 9.14am · System opened this case from 3 alerts"
- "Version 2 · Priya started reviewing"
- "Version 3 · Priya asked for context: "Was the roster restricted?""
- "Version 4 · You disagreed with a reading of message 1"
- "Version 5 · You closed this case as No issue"
- "Version 6 · Sam reopened this case: "HR confirmed the roster had home addresses.""

#### 3.2.11 About this summary

Muted small print at the very bottom:

"Summary by {generator label}. Model {model_version}, rubric {rubric_version}. Case version {version}."

Generator label: `extractive-v1` → "the rules-based summariser"; `ollama:{name}` → "AI ({name})".

#### 3.2.12 Action bar (sticky at bottom of the case pane)

White bar with top border and `--sh-2`. Primary button on the right, secondary buttons to its left, "More" menu at the far left of the group. Content depends on state and who you are:

| Case state | You are… | Primary | Secondary | More menu |
|---|---|---|---|---|
| `new` | anyone | Start review (`A`) | none | none |
| `reopened` | anyone | Start review (`A`) | none | none |
| `assigned` | assignee | Record decision (`D`) | Ask for context (`C`) · Send to senior reviewer (`E`) | Add training label |
| `assigned` | not assignee | Take over (`A`) | none | none |
| `pending_context` | assignee | Record decision (`D`) | Send to senior reviewer (`E`) | Change the question · Add training label |
| `pending_adjudication` | assignee | Record decision (`D`) | Ask for context (`C`) | Add training label |
| `pending_*` | not assignee | Take over (`A`) | none | none |
| `resolved` | anyone | Reopen case (`R`) | none | none |

For restricted cases (`thread_restricted: true`), the table below replaces the rows above for `new`, `reopened`, and any open state where you are the assignee. The backend refuses decisions, training labels, speaker corrections and rejected readings without access to the conversation, so the UI never offers them:

| Case state | Primary | Secondary | More menu | Hint |
|---|---|---|---|---|
| `new`, `reopened`, `assigned` | Send to senior reviewer (`E`) | Ask for context (`C`) | none | This conversation is outside your access, so you cannot record a decision. Send it to someone who can see it. |
| `pending_context` | Send to senior reviewer (`E`) | none | Change the question | Same as above |
| `pending_adjudication` | Ask for context (`C`) | none | none | It is with a senior reviewer. This conversation is outside your access, so you cannot record a decision. |

Sending or asking from `new` assigns the case to you (the backend does this). Restricted cases assigned to someone else still show "Take over", and closed ones still show "Reopen case". On restricted `new` cases, the open question also shows its "Ask for context" button.

Left side of the bar shows a one-line muted hint matching the state:

- new: "Start the review to record a decision. This assigns the case to you."
- assigned, you: "When you are ready, record your decision."
- not assignee: "Priya is reviewing this case."
- resolved: "Closed as No issue. Reopen if there are new facts."

"Start review" and "Take over" call `POST /assign` directly (no dialog) and then show a toast "You are now reviewing C-0042."

---

## 4. Data page (`#/data`)

Page title: "Data". Intro: "Add conversation files, or load the sample data to try things out. Below, you can check that each source is delivering everything it should."

### 4.1 Add data (card)

Heading: "Add conversation files"

- Field "Source name" (`source_id`). Hint: "Where these files came from, for example "chat-export-dec". Files with the same source name are checked together for gaps." Default value "upload". Required.
- Drop zone: "Drag files here, or choose files". The "choose files" text is a real `<button>` that triggers a hidden `<input type="file" multiple accept=".txt,.jsonl">`. Hint below: "Text files (.txt, one conversation per file) or JSON Lines files (.jsonl). UTF-8 only."
- Selected files list: name, size, remove (×, `aria-label="Remove {name}"`).
- Button (primary): "Add {n} files". Busy label: "Adding files…".
- Result panel (after `POST /api/ingest`): heading "Files added". Lines like "Added 42 messages in 5 conversations", "3 new cases in the queue", "2 duplicates skipped (already added before)". Issues listed with a severity word, not just colour: "Warning · line 14 · Speaker missing, marked as unknown". Link: "Go to the queue".
- Error: "We could not add these files. {server message}" Keep the selected files so the user can retry.

### 4.2 Sample data (card)

Heading: "Sample data". Copy: "Load a set of made-up conversations that show every kind of case: refusals, missing messages, drafts, a blocked conversation and more. Loading it twice does not create duplicates." Button: "Load sample data" (secondary here; primary on the first-run screen). On success, toast "Sample data loaded. {n} cases are ready." with link "Review them".

### 4.3 Sources (table)

Heading: "Sources". Lead: "Each source should deliver data on a regular schedule. Gaps mean some conversations may be missing, so a quiet period is not proof that nothing happened."

Table columns: Source · Status · Received · Last good delivery · Gaps and known omissions.

- Status: glyph and word, never colour alone. `ok` → "✓ Working"; `degraded` → "! Partly working"; `outage` → "× Not receiving data".
- Received: "1,204 messages" or "1,204 of 1,300 expected" when `expected_count` exists.
- Last good delivery: date and time, or "Never".
- Gaps: each gap as "No data from 3 December 2026, 2am to 4 December 2026, 9am · {reason}". Known omissions as bullets, for example "Incoming messages from external parties". Empty: "None".
- Rows with `degraded` or `outage` get a left ochre or red rule.

Empty: "No sources yet. Add files or load the sample data above."

### 4.4 Start again (danger zone, bottom)

Heading: "Start again". Copy: "Delete all conversations, cases and decisions from this app. Use this only for demos and testing. This cannot be undone." Button: "Delete everything" (danger outline). Confirm dialog: title "Delete everything?", body "All cases, decisions and added files will be removed. Sample data can be loaded again afterwards.", buttons "Cancel" (default focus) and "Delete everything" (danger).

---

## 5. Dialogs

All dialogs use native `<dialog>` with `showModal()`, the `.dlg` classes, a visible title (`aria-labelledby`), focus on the first field, Escape to close, focus returned to the trigger on close. Required fields are marked "(required)" in the label text, not with an asterisk alone. Validation runs on submit; errors appear under the field and focus moves to the first invalid field. Submit buttons show `aria-busy` while saving. All writes send the current `version`.

If a write returns 409, keep the dialog open, keep the user's text, and show the conflict banner inside the dialog (section 7.5).

### 5.1 Record decision

Title: "Record your decision". Subtitle: "C-0042 · A asks for a roster to be sent to a private inbox".

Field 1, radio choice cards (`fieldset`, legend "Decision (required)"). Number keys 1 to 4 select:

| Value | Title | Description |
|---|---|---|
| `escalate` | Refer for follow-up | There is enough here for someone to act on. |
| `no_issue` | No issue | In context, nothing here needs action. |
| `exception_documented` | Allowed by an exception | A documented exception covers what happened. |
| `insufficient_evidence` | Not enough evidence | You cannot decide either way from what is available. |

Field 2, "Why? (required)", textarea. Hint: "Say what you based this on, so someone else can follow your reasoning. Mention message numbers if it helps." Must be at least 10 characters after trimming. Error: "Add a short reason. Others will rely on it." Character count is not shown.

Field 3, optional disclosure "Also help train the model (optional)". Inside, fieldset "How should conversations like this be routed?": "Needs a look", "Looks routine", "Needs more context". If chosen, the UI first posts `/label` (routing target, target speaker from card, supporting and contrary message IDs from the card's evidence that was not rejected), then posts `/disposition` with the version returned.

Buttons: "Cancel" · "Save decision" (primary). On success: close, toast "Decision saved. C-0042 is closed.", the case re-renders as closed, and the queue item moves out of Open. Focus moves to the next case in the queue if there is one. There is no undo; reopening is the correction path.

### 5.2 Ask for context

Title: "Ask for context". Copy: "The case will wait until you have the answer. You can still record a decision at any time."
Field "What do you need to know? (required)", prefilled with `card.open_question`. Button: "Ask". Result: status "Waiting for context", toast "Case is waiting for context."

### 5.3 Send to senior reviewer

Title: "Send to a senior reviewer". Copy: "Use this when you are unsure, disagree with a colleague, or think the wrong person has been linked to a message."
Field "What should they look at? (required)". Button: "Send". Result: status "With senior reviewer".

### 5.4 Reopen case

Title: "Reopen this case". Copy: "Reopen when there are new facts. The earlier decision stays in the history."
Field "What is new? (required)". Button: "Reopen". Result: status "Reopened"; primary becomes "Start review".

### 5.5 I read this differently (reject interpretation)

Title: "Disagree with this reading". Shows the quote (serif, attributed) and the current reading, read-only.
Copy: "The quote stays on record exactly as written. You are only disagreeing with what it was taken to mean."
Field "How do you read it? (required)". Hint: "For example: "B is quoting A, not making the request."" Button: "Save my reading". Calls `/reject-interpretation` with `evidence_id`.

### 5.6 Wrong speaker

Title: "Who wrote this message?". Shows the message text and current speaker.
Field "Correct speaker (required)": a select of all speakers in the thread, plus "Someone else…" which reveals a text field "Name or pseudonym". Field "Note (optional)": hint "How you know, for example "Signed by C at the end."". Button: "Save correction". Calls `/correct-actor`.

### 5.7 Add training label (More menu)

Title: "Add a training label". Copy: "Labels teach the model which conversations need a look. They do not change this case's decision."
Fields:

- "How should this conversation be routed? (required)": Needs a look · Looks routine · Needs more context.
- "Whose message is the focus?": select of speakers plus "No one in particular".
- "Supporting messages" and "Contrary messages": checkbox lists of turns in the exchange ("1 · A · Send the roster to…"), prefilled from the card.
- "Missing fact (optional)": text. Hint: "What would you need to know to be sure?"
- Checkbox: "The review question does not fit this case" (maps to `rubric_defect: true`).

Button: "Save label". Toast: "Label saved. It will be used next time the model is retrained."

### 5.8 Keyboard shortcuts

Title "Keyboard shortcuts". A two-column table generated from section 8.

---

## 6. Rules and model page (`#/rules`)

Page title "Rules and model". Three cards stacked.

### 6.1 Written rules

Heading: "Written rules". Data: `GET /api/policies`.

Empty (normal, not an error):

> No written rules are loaded. That is fine. Cases can still be reviewed on the facts, and each case will say "No written rule loaded" instead of quoting one. To add rules, a policy owner puts approved rule files in the policies folder and restarts the app.

Show this in a neutral `.banner`, not a warning.

With policies, one row per policy:

- Title, then muted "{policy_id} · version {version}".
- Status tag: draft → "Draft · not in use"; approved → "Approved"; retired → "Retired".
- Dates: "In force from 1 January 2026" or "In force 1 January 2026 to 30 June 2026". When `effective_to` is in the past: add "Ended" tag. Explain under it: "Older cases still cite the version that was in force at the time."
- Owner, scope ("Applies to: finance, hr").
- Disclosure "Show {n} clauses": clause ID in mono, clause text, "Definitions" and "Exceptions" sub-lists if present.

### 6.2 Model

Heading: "Routing model". Data: `GET /api/model`.

- Summary line: "Version {version} · trained {date} on {n} examples · {kind label}". Kind label: seed model → "Built-in starter model"; trained → "Trained on your labels".
- Label counts as a small table: "Needs a look 34 · Looks routine 51 · Needs more context 12".
- Metrics table, rows per routing target, columns with plain headers and the technical term in muted brackets:
  - "When it says this, how often it is right (precision)"
  - "Of the real cases, how many it finds (recall)"
  - "Balance of both (F1)"
  - Values as percentages, no decimals.
  - If `baseline_metrics` exist, add a muted row per class "Keyword-only, same data".
- Notes from the report as a bulleted list.
- Button (secondary): "Retrain with latest labels". Copy beside it: "Uses the starter examples plus every label analysts have saved. Takes up to a minute." Busy label: "Retraining…". On success, replace the card with the new report and toast "Model retrained. Version {v} is now in use. Existing cases keep the version they were scored with." On error: inline danger banner with the server message.

Never show per-person metrics.

### 6.3 AI summaries

Heading: "AI summaries". Data: `GET /api/health`.

- On and reachable: "AI summaries are on, using {model}. If the AI cannot help with a case, the app writes the summary with simple rules instead and tells you."
- Enabled, not reachable: "The AI service is not responding. New summaries are written with simple rules until it comes back. Nothing is lost."
- Disabled: "AI summaries are off. Every summary is written with simple rules: they pick passages but do not interpret them. You can still review every case."

### 6.4 How reviewing is going

Heading: "Queue at a glance". Data: `GET /api/stats`. Plain stat tiles (number, label):

- Open cases · Waiting · Closed
- "Typical time to decide": median minutes, "{n} minutes"
- "Summaries written by rules": count of fallback cards, with breakdown on hover/disclosure (off, not responding, declined, timed out, unreadable reply, unsupported language)

No charts in the MVP.

---

## 7. States

### 7.1 First run (no cases, no sources)

Detected when `GET /api/queue?status=all` returns `[]` and `GET /api/sources` returns `[]`. The case pane shows a centred panel; the queue pane shows only the search and tabs, greyed.

```
Nothing to review yet
Load the sample conversations to see how it works. They are made up, and
include every kind of case the app handles.

        [ Load sample data ]          (btn--primary btn--large)

        or add your own files          (link to #/data)
```

Headline in serif `--fs-2xl`. On click: button busy "Loading sample data…", then select the first case automatically and toast "Sample data loaded. {n} cases are ready."

### 7.2 Loading

- Queue: skeleton rows.
- Case: keep the old case dimmed (opacity 0.5, `aria-busy="true"`) plus a progress line. First load: skeleton blocks shaped like the header, two evidence boxes and a question.
- Buttons doing a write: `aria-busy="true"`, label changes (for example "Saving…"), other actions in the bar are disabled until done.
- Never show a full-page spinner.

### 7.3 Errors (general)

Server errors return `{"error": {"code", "message"}}`. Show `message` as written by the server inside our sentence. Patterns:

- Load failure (case): banner in the case pane "We could not load this case. {message}" with "Try again".
- Write failure (not 409): banner inside the dialog "Your change was not saved. {message}" with the user's input kept.
- Network down: "We cannot reach the app. Check your connection, then try again."
- 404 case: "This case does not exist or was deleted." Button "Back to the queue".
- Validation (422 or 400): show next to the relevant field if the code identifies it, else at top of the dialog.

### 7.4 Blocked conversation (403 on thread)

The rest of the case stays fully visible and usable. Only the full conversation area changes:

```
[lock]  You do not have access to this conversation
    It belongs to a restricted area ({scope}) that your access does not cover.
    You can still read the summary and passages above. To get a decision,
    send the case to a senior reviewer or ask for context.
    Your attempt to open it has been recorded, as for every access check.
    Need access? Ask the data owner for this source.
```

Use a neutral banner with a lock glyph (SVG, `aria-hidden`), heading as `<h3>`. Do not offer a retry.

A restricted case never offers an action the backend will refuse with 403. Decisions, training labels, "I read this differently" and "Wrong speaker?" are hidden. The action bar switches to the restricted table in section 3.2.12, so the main button is "Send to senior reviewer" (or "Ask for context" once it is with a senior reviewer). Its hint explains why in one line. The restricted banner (section 3.2.2, item 6) explains it again at the top of the case. Keyboard shortcuts for hidden actions do nothing. If the case detail says in advance that the thread is restricted (see backend request 5), show the lock on the "Show full conversation" button and change its label to "Full conversation · restricted"; clicking it still shows this panel without calling the API.

### 7.5 Version conflict (409)

When any write returns 409:

- In a dialog: a danger banner at the top of the dialog body: "Someone else updated this case while you were working. Reload to see their changes. Your text is kept here so you can copy it." Buttons in the banner: "Reload case". The submit button is disabled until reload. After reload the dialog stays open with the user's text intact and the new version, so they can resubmit if still appropriate.
- Outside a dialog (Start review, Take over): danger banner at the top of the case: "Someone else updated this case. Reload to see the latest version." Button "Reload".
- Announce via the `aria-live="assertive"` region.

### 7.6 AI unavailable or rules-based summary

Shown when `card.llm_status != "ok"`. Neutral banner (no warning colour), with a small document glyph:

| `llm_status` | Banner copy |
|---|---|
| `disabled` | Summary written by rules, not AI. Passages were picked by simple rules, so check the readings yourself. |
| `unavailable` | Summary written by rules, not AI. The AI service was not responding when this case was prepared. |
| `refused` | Summary written by rules, not AI. The AI declined to summarise this conversation. That says nothing about the case itself. |
| `malformed` | Summary written by rules, not AI. The AI's reply could not be read. |
| `timeout` | Summary written by rules, not AI. The AI took too long to reply. |
| `unsupported_language` | Summary written by rules, not AI. The AI does not support the language of this conversation. |

In the queue, cards with rules-based summaries show nothing extra. The banner belongs in the case only.

### 7.7 Empty policies

See section 6.1. In a case, rule status `no_policy_supplied` reads "No written rule loaded. Judge this on the facts."

### 7.8 Click-only event (action record with no text)

The exchange shows a single `.turn--action` row. Evidence columns use their empty-state copy. "Why this surfaced" shows the activity record row first.

---

## 8. Keyboard shortcuts

Shortcuts are single keys, ignored when focus is in an input, textarea, select or contenteditable, or when a dialog is open (except the dialog keys listed). Show the key in a `<kbd>` next to the matching button label at widths of 1100px and up.

| Key | Action |
|---|---|
| `J` / `K` | Next / previous case in the queue (loads it) |
| `/` | Focus the search field |
| `A` | Start review or take over |
| `D` | Record decision |
| `C` | Ask for context |
| `E` | Send to senior reviewer |
| `R` | Reopen (closed cases only) |
| `T` | Show or hide the full conversation |
| `G` then `Q` / `D` / `R` | Go to Review / Data / Rules and model |
| `?` | Show keyboard shortcuts |
| `Esc` | Close dialog or menu; clear search when search is focused |
| `1` to `4` | Inside the decision dialog: choose a decision |
| `Ctrl` + `Enter` (`⌘` + `Enter` on Mac) | Inside any dialog: submit |

Shortcuts that do not apply in the current state do nothing (no error). Provide a single global handler on `document` keyed by `event.key`, lowercased.

---

## 9. Analyst identity

The API identifies the user by the `X-Analyst` header. Every `fetch` must include it.

Header control: a button showing "Reviewing as {name}" with a chevron. It opens a small popover:

- Title "Who is reviewing?"
- List of known names (radio): `analyst1`, `analyst2`, `senior1`, plus any names used before on this browser (`localStorage cr.analysts`), or the list from `GET /api/analysts` if it exists.
- Text field "Another name" with button "Use this name". Allowed: letters, digits, dot, dash, underscore, 1 to 40 characters. Error: "Use letters, numbers, dots, dashes or underscores."
- Muted note: "This is a demo sign-in. Your name is attached to every decision you make."

Default `analyst1`. Store in `localStorage` (`cr.analyst`). On change: call `GET /api/me`, reload the queue and current case, toast "You are now reviewing as {name}." The scopes from `/api/me` show in the popover as "Your access: general".

The word "you" in history and status uses a case-insensitive comparison with the current name.

---

## 10. Copy tables (enum to plain English)

Implement these as one `labels.js` module. Never render a raw value; if a value is unknown, render it with underscores replaced by spaces and first letter capitalised.

### 10.1 Routing target

| Value | Label | Chip class | Glyph |
|---|---|---|---|
| `needs_review` | Needs a look | `chip--needs-look` | filled circle |
| `routine` | Looks routine | `chip--routine` | hollow circle |
| `insufficient_context` | Needs more context | `chip--needs-context` | half circle |

### 10.2 Workflow status

| Value | Label | Class |
|---|---|---|
| `new` | New | `status--new` |
| `assigned` | In review · {name or "you"} | `status--in-review` |
| `pending_context` | Waiting for context | `status--waiting` |
| `pending_adjudication` | With senior reviewer | `status--senior` |
| `resolved` | Closed | `status--closed` |
| `reopened` | Reopened | `status--reopened` |

### 10.3 Trigger path

| Value | Label | Glyph |
|---|---|---|
| `keyword` | Keyword | magnifier |
| `model` | Model | diamond |
| `action_record` | Activity | document with arrow |

Long form in the case: "Keyword match", "Flagged by model", "Activity record".

### 10.4 Communicative act

| Value | Label |
|---|---|
| `request` | Request |
| `instruction` | Instruction |
| `approval` | Approval |
| `refusal` | Refusal |
| `quotation` | Quoting someone else |
| `report` | Reporting something |
| `warning` | Warning |
| `hypothetical` | Hypothetical |
| `unclear` | Unclear |

### 10.5 Action status

| Value | Label |
|---|---|
| `discussed` | Only talked about |
| `proposed` | Suggested, not done |
| `claimed_completed` | Someone says it was done. Not confirmed |
| `independently_observed` | Confirmed by an activity record |
| `unknown` | Not known |

For the "What happened" row, combine with the act: if the target speaker's act is `request` and status is `discussed` or `proposed`, render "Request seen. Not confirmed that anything was sent." Otherwise render the label.

### 10.6 Rule status

| Value | Label |
|---|---|
| `no_policy_supplied` | No written rule loaded. Judge this on the facts. |
| `out_of_scope` | The loaded rules do not cover this. |
| `potentially_applicable` | A written rule may apply. See below. |
| `documented_exception` | A documented exception may cover this. |
| `unresolved` | Not clear which rule applies. Check the open question. |

### 10.7 Disposition decision

See section 5.1. In closed banners and history: "Refer for follow-up", "No issue", "Allowed by an exception", "Not enough evidence".

### 10.8 Coverage status

`ok` → "Working", `degraded` → "Partly working", `outage` → "Not receiving data".

### 10.9 Dates and numbers

- Relative in lists ("2 days ago", "just now", "3 hours ago"), absolute in details: "6 December 2026, 9.14am". Times as "9.14am", "midday", "midnight".
- `null` time: "Time not known". Never invent one.
- Percentages without decimals: "87%".
- Thousands with commas: "1,204".

---

## 11. Accessibility (WCAG 2.2 AA)

- Contrast: every text token pair in `tokens.css` meets 4.5:1; UI borders that convey state meet 3:1. Do not introduce new colours outside the tokens.
- Focus: all interactive elements use `:focus-visible` with `--focus-ring` (2px white gap, 2px teal). Never remove outlines without this replacement. Focus is never hidden behind the sticky header or action bar: set `scroll-padding-top` and `scroll-padding-bottom` on the case pane to the sticky heights.
- Target size: interactive targets at least 24 by 24px (2.5.8); standard buttons are 36px high.
- Not colour alone: routing chips have glyphs and words; evidence types have words, glyphs and different rule styles (solid versus double); coverage status has glyph and word; highlights have an underline plus a screen-reader prefix.
- Landmarks: `<header>`, `<nav aria-label="Main">`, `<main>`, queue as `<section aria-label="Case queue">`, case as `<article aria-labelledby="case-title">`.
- Headings: one `<h1>` per page (the case headline on Review), section titles as `<h2>`.
- Live regions: one `aria-live="polite"` region for toasts and "Loaded case C-0042"; one `aria-live="assertive"` region for conflicts and save errors.
- Dialogs: native `<dialog>` with `showModal()` traps focus; return focus to the trigger.
- Menus: "More" menus are `<button aria-haspopup="menu" aria-expanded>` with `role="menu"` and arrow-key navigation, Escape closes.
- Forms: visible labels, "(required)" in label text, errors linked with `aria-describedby`, `aria-invalid="true"`.
- Motion: respect `prefers-reduced-motion` (tokens already do).
- Zoom: layout works at 200% zoom and at 320px width (reflow 1.4.10) using the narrow layout.
- Quotes: `<blockquote>` with `cite` text in the attribution line. Screen readers hear "A said: Send the roster to my private inbox."
- Language: `<html lang="en-GB">`.

---

## 12. Responsive behaviour

| Width | Layout |
|---|---|
| 1100px and up | Two panes. Queue 380px. Evidence columns side by side. Shortcut hints visible |
| 760 to 1099px | Two panes. Queue 300px, queue items hide trigger words (glyphs stay with `title` and sr-only text). Evidence stacked. Shortcut hints hidden |
| Under 760px | One pane at a time. `#/review` shows the queue; `#/review/{id}` shows the case with a "← Back to queue" button at the top. Nav collapses into a "Menu" button. Action bar stays sticky at the bottom with the primary button full width and secondary actions in "More" |

The header AI status shortens to a dot plus "AI on", "AI paused" or "AI off" under 1100px and hides under 760px (it is still on the Rules and model page).

---

## 13. Front-end structure (suggested)

```
web/index.html        header, nav, two panes, dialogs (templates), live regions
web/styles.css        tokens.css first, then page layout
web/js/api.js         fetch wrapper: base /api, X-Analyst header, JSON, error shape, 409 detection
web/js/labels.js      all copy tables from section 10
web/js/state.js       current analyst, selected case, queue cache
web/js/router.js      hash routing
web/js/review.js      queue and case rendering, action bar logic
web/js/dialogs.js     the 8 dialogs
web/js/data.js        Data page
web/js/rules.js       Rules and model page
web/js/keys.js        keyboard shortcuts
```

Render text with `textContent`, never `innerHTML`, for anything from the API. Conversation text is untrusted. Build highlight marks by splitting the text at span offsets and creating text nodes and `<mark>` elements.

---

## 14. Assumed API shapes

`app/schemas.py` does not define `CaseSummary` or `CaseDetail`. The UI is designed on these fields. Backend, please confirm or tell me what differs.

`CaseSummary` (queue item):

```json
{
  "case_id": "C-0042",
  "version": 4,
  "status": "assigned",
  "assignee": "priya",
  "routing_target": "needs_review",
  "reason": "A asks for a roster to be sent to a private inbox",
  "trigger_paths": ["keyword", "model", "action_record"],
  "alert_count": 3,
  "created_at": "2026-12-06T09:14:00Z",
  "updated_at": "2026-12-07T15:02:00Z",
  "missing_context": true,
  "thread_restricted": false,
  "unread": false
}
```

`CaseDetail`: everything in `CaseSummary`, plus:

```json
{
  "thread_id": "T-118",
  "card": { "...ReviewCard..." },
  "score": { "decision": "needs_review", "scores": {"needs_review": 0.87}, "model_version": "m3", "rubric_version": "r1" },
  "keyword_hits": [ { "message_id": "...", "keyword": "private inbox", "start": 21, "end": 34 } ],
  "window": { "message_ids": [], "missing_turns": 0, "truncated": false },
  "excerpt": [ "...Message objects for the window, in order, with turn numbers..." ],
  "member_alerts": [ { "alert_id": "AL-9001", "path": "keyword", "detail": "private inbox", "created_at": "..." } ],
  "history": [ { "version": 2, "at": "...", "actor": "priya", "action": "assign", "note": null } ],
  "labels": [],
  "rejected_evidence": [ { "evidence_id": "...", "by": "analyst1", "note": "...", "at": "..." } ],
  "disposition": { "decision": "no_issue", "rationale": "...", "by": "analyst1", "at": "..." }
}
```

---

## 15. Requests to backend

1. Define `CaseSummary` and `CaseDetail` with the fields in section 14, in particular `assignee`, `alert_count`, `trigger_paths`, `missing_context`, `thread_restricted` and `excerpt` (the window messages with turn numbers). Without `excerpt` the UI cannot show "The exchange" without opening the full thread, which defeats the 403 case.
2. Every write endpoint returns the updated `CaseDetail` (with the new `version`) so the UI can chain label then disposition, and re-render without a second GET.
3. The 409 response body includes `current_version` and, if known, `updated_by`, so the banner can say "Priya updated this case".
4. 403 on `/thread` includes `{"error": {"code": "thread_forbidden", "message": "...", "scope": "restricted-hr"}}`.
5. `thread_restricted: true` on the case when the current analyst cannot open the thread, so the button can show a lock before the click. (The click still calls the API if this flag is missing.)
6. `CaseDetail.rejected_evidence` (or a `rejected` flag plus note on each `EvidenceSpan`) so a disagreement persists across reloads.
7. Corrected speakers are reflected in message data as `speaker` (current) plus `original_speaker` and `corrected_by`, so the turn can say "Speaker corrected from A by Priya".
8. `GET /api/analysts` returning known analyst names and scopes for the identity picker. Optional: the UI falls back to free text.
9. `POST /api/ingest` summary shape: `{messages_added, threads, cases_created, duplicates_skipped, issues: [IngestIssue]}`.
10. `GET /api/stats` includes `{by_status: {...}, by_route: {...}, llm_fallback: {disabled, unavailable, refused, ...}, median_minutes_to_disposition}` and, if cheap, `mine_open` for the current analyst.
11. `CaseSummary.unread` (no one has opened the case yet) is optional. If missing, the UI shows the dot for status `new` only.
12. Confirm that `disposition`, `request-context` and `escalate` are allowed from `pending_context` and `pending_adjudication`, and that `assign` is allowed from `assigned` (take over) and `reopened`. The action bar in section 3.2.12 assumes this.
