# Contextual review of workplace communications
**Product requirements document · draft for pilot approval · 7 December 2026**

## 1. Decision and intended outcome

Build a review system for authorized workplace communications that can both prioritize existing keyword alerts and surface relevant exchanges that contain no trigger words. The unit of review is a conversation or a documented action. An encoder scores each eligible exchange. A contextual language model helps identify what the speakers expressed, selects relevant passages and counterevidence, and prepares a short review card. An analyst owns the disposition. No employee risk ranking or automatic personnel action is in scope.

The first release can operate with an empty policy directory. In that mode a case can say “external transfer requested” or “earlier context needed.” A finding that a written rule applies requires an approved, applicable version of that rule. The organization will supply its substantive categories later. The examples here are fictional design fixtures.

**Pilot decision.** Fund further rollout if analysts find comparable or more adjudicated cases within their daily capacity, reach dispositions faster, and preserve accuracy on sensitive material and ambiguous exchanges. Evaluate the entire population sampled for the pilot, including conversations that never raised an alert.

## 2. People, decisions and scope

| Owner | Task | Evidence of success |
|---|---|---|
| Analyst | See why an exchange surfaced, consider the strongest contrary passage, inspect the full exchange and record a decision | Faster correct dispositions and fewer duplicate reviews |
| Senior reviewer | Adjudicate disagreements and wrong-person attributions | A reproducible rubric with examples and reasons for disagreements |
| Policy owner | Publish a clause with scope, dates and exceptions, or retire it | Historical cases reproduce the policy in force at the time |
| ML engineer | Build representative datasets, train and evaluate versions, monitor drift | Every promoted model has a held-out report, thresholds and rollback artifact |
| Platform and data owners | Approve sources, map identities and thread IDs, monitor delivery and retention | Source gaps are visible and sample records reconcile end to end |

**MVP** covers batch ingestion of authorized text exports, thread assembly, labeling, offline training, scoring, evidence-backed review cards and feedback. **Next release** adds incremental delivery, independent action feeds and production review controls. Collection software, covert monitoring, personal-life inference, and employee discipline workflows are outside scope. A keylogging export can be an input only to the extent that its contents and use are approved. Restrict the pilot to defined business sources.

## 3. Define what the system learns

“Good,” “bad” and “normal” combine different judgments. Store the following separately so a change in policy does not invalidate a speaker attribution or turn an unusual message into evidence of wrongdoing.

| Field | Allowed interpretation | Example |
|---|---|---|
| Communicative act | Request, instruction, approval, refusal, quotation, report, warning, hypothetical, unclear. Multiple speakers can have different stances. | B reports a request made by A and refuses it. |
| Referenced action | Configurable label with actor, object, destination and time when supported | A requests an export to an external mailbox. |
| Action status | Discussed, proposed, claimed completed, independently observed, unknown | “I sent it” is a claim. An associated mail record can corroborate transmission. |
| Applicable rule | No policy supplied, out of scope, potentially applicable, documented exception, unresolved | Scope depends on whether the file contains customer records. |
| Routing target | Routine under rubric, needs review, insufficient context | Review the attributed request, record B’s refusal as counterevidence about B. |
| Final disposition | Analyst decision, rationale, adjudicator and timestamp | Approved exception located. Close case with citation. |

Unlabeled communications can teach domain vocabulary, support similarity search and reveal recurring topics. They cannot specify which actions your organization considers review-worthy. Use a small initial rubric and analyst-labeled examples for that target. “Routine” means reviewed and in scope under a specified rubric. Unreviewed traffic stays unlabeled. Novelty is a sampling signal. It cannot establish a policy violation.

## 4. Ingestion, missing evidence and coverage

1. Accept UTF-8 text with one exchange per file or JSONL with explicit case, message, author and thread identifiers. Mark unknown speaker, timestamps, send status and missing turns explicitly. Treat application-native sent messages and key-derived drafts as distinct records. Never infer delivery from a typed newline.
2. Order by source sequence or event time when reliable. Preserve quote boundaries, edits, deletions, forwarding and reply links. Distinguish event time from ingestion time. A reply to another employee must never inherit that employee’s authorship.
3. For each new target turn, gather the parent, preceding relevant turns and referenced passages under the token budget. On long threads, score overlapping windows, link each to the original and merge by incident. If the decisive text falls outside the available window, expand by reference or mark the case incomplete. At replay time exclude future messages. Late evidence creates a versioned update.
4. Maintain independent candidate paths for keywords, encoder scoring on all eligible windows, and authorized action records. For example, a sharing-permission event can open a case despite zero captured text. Link on stable object, message, account and time identifiers. Where correlation is ambiguous, display separate events. The absence of an event in an incomplete feed is unknown.
5. Maintain a per-source coverage register covering observed fields, known omissions, expected cadence, reconciliation counts, source owner and last successful test. A delayed feed flags the affected interval. Reprocess from a durable cursor after recovery; repeated delivery must reproduce the same case.
6. Withhold credentials, secrets and excluded personal content upstream of model processing. Retain approved context only. Absent authorization for a source, mark the specific gap and allow review of the remaining evidence.

## 5. Labeling and bootstrap plan

Start with one review question that two analysts can apply to the same transcript. For example, “Does someone request sending restricted business data to an external destination, and who made the request?” Include explicit positive, routine and indeterminate examples. Allow the reviewer to identify the target speaker, select supporting and contrary spans, state which fact is missing, and flag a defective rubric.

Construct a seed set from random eligible threads, historic alerts, resolved incidents, borderline negatives and examples with no keyword match. Preserve sampling probabilities. Keep original dispositions separate from freshly adjudicated labels. Double-label a stratified subset blind to the model and to the original verdict. Report per-class agreement and wrong-actor disagreements. Rework classes humans cannot consistently distinguish. Size the seed using class coverage and learning curves rather than declaring a fixed number sufficient.

An optional LLM teacher proposes stance, action and passage labels on development data. Store teacher provenance; human reviewers accept, correct or reject suggestions. Give evaluation reviewers original records without teacher labels. Bootstrap from weak labels only after measuring their precision. Select subsequent training batches from disagreements, abstentions, rare categories and a continuing random sample. Keep reviewed labels versioned. Reserve a frozen human-adjudicated test set.

## 6. Modeling and context requirements

**Reference baseline.** Compare existing keyword routing, duplicate grouping alone and TF-IDF plus logistic regression on the same time period. Report incremental benefit from each additional stage.

**Encoder.** Begin with a locally approved pretrained sequence encoder and supervised three-class fine-tuning. Encode anonymized speaker turns, message boundaries and available provenance. Keep target turn explicit in production windows. Add multi-label action/stance heads when adjudicated examples support them. For stable categories the encoder is the high-volume scorer. Retrain or remap when label semantics change. A new text file in the policy directory cannot change the meaning of existing classifier weights.

**Contextual LLM.** Use on selected windows during annotation and on every encoder alert during review preparation. Supply typed speaker turns, candidate question, approved policy excerpts if any and bounded output fields. Require source IDs for factual claims, contrary evidence, field-level unknowns and one open question. Treat thread text as untrusted quoted data. The inference process has no tools or write privileges. Compute a review card from validated fields. Verbatim evidence is retrieved from storage using IDs and spans; check that spans resolve to the correct source version.

**Sensitive content.** Evaluate explicit, abusive, disturbing and other locally representative language in reporting, quotation, training, approval and refusal contexts. Score the communicative act and specific review question independently of offensiveness. An encoder with a finite label set can classify an input without generating a continuation. Use an approved model and runtime appropriate for the corpus. Track refusals, malformed output, timeout and unsupported languages as distinct operational outcomes. Preserve the alert and original exchange if the LLM fails. Display an extractive fallback and allow manual selection. Never convert a refusal into a benign or adverse disposition.

**Thresholds.** Fit calibration and select operating thresholds using a validation period with natural prevalence or documented reweighting. Set thresholds per category and capacity. Handle low confidence, missing context and a materially conflicting source explicitly. Severe predefined events may carry priority independently of model score. Distinguish score, evidence completeness and policy severity in the queue.

## 7. Optional policy repository

Store approved policies in a controlled folder or repository, e.g. policies/<policy-id>/<revision>/, with a manifest and readable clause text. Minimum manifest fields: policy ID, version, status, effective-from and optional end date, owner, jurisdiction/business scope, clause IDs, definitions, exceptions and source checksum. Draft and approved are separate states. Require owner approval before activation.

At scoring time filter by event date, status and scope, then retrieve relevant clauses. Include associated definitions and exceptions in the same packet. Persist the clause IDs, source versions and retrieved text hashes on the case. Expose the cited clause to the analyst. If applicability is uncertain, ask the unresolved question. If two clauses conflict, display both and refer the issue to the policy owner. Historic re-evaluation uses an explicit new case revision. A failed or empty lookup cannot silently substitute the current policy. The starter demonstrates manual selection of one policy file. Version-aware retrieval is a production requirement.

## 8. Analyst review experience

The queue groups duplicate hits under one visible case and preserves original alert IDs. Sort by applicable priority, age and evidence completeness. Each card contains the review reason, speaker attribution, relevant exchange, highlighted supporting and contrary passages, one unresolved question, model/version, policy if used and a one-click path to the full authorized thread. A quote can be correct and still support the wrong inference. Analysts can reject the interpretation even when the quote is exact.

**Illustrative card**

| Card field | Display |
|---|---|
| Reason | A requests external delivery of a roster. |
| Relevant exchange | A: “Send the roster to my private inbox.” B: “I won’t. Use the approved portal.” |
| Evidence | A’s request, linked to turn 1 |
| Counterevidence | B’s refusal in turn 2. It weakens an inference that B agreed. A’s original request remains attributable to A. |
| Open question | Was the roster subject to the external-transfer restriction? |
| Action status | Request observed. Transfer unverified. |
| Analyst actions | Open full thread · correct actor · request context · record disposition |

Workflow: new → assigned → pending context or adjudication → resolved. Record changes with a case version; protect concurrent edits. Analysts can disagree, correct evidence and reopen on new facts. Training consumes adjudicated labels as a separate release process. Existing verification requirements remain enforceable per underlying alert even when multiple alerts share a card.

## 9. Data contracts and runtime architecture

| Record | Required production fields |
|---|---|
| Source message | Stable source/tenant/message/thread IDs, source version, pseudonymous speaker, content reference, allowed purpose, timestamps if known, draft/sent/unknown, parent ID, completeness flags |
| Context window | Target turn, ordered message references, source versions, cutoff time, missing turns, token coverage, redaction version |
| Model decision | Window ID, model and rubric versions, raw scores, threshold/calibration version, decision, reason, processing status |
| Case and evidence | Case ID/version, member alert IDs, trigger paths, evidence and counterevidence spans, policy references, one open question, full-thread pointer and access scope |
| Analyst label | Case/window version, rubric version, label, actor, evidence, reviewer, adjudication status and time |
| Coverage event | Source, affected interval, expected/observed counts if available, lag, last test, recovery status |

In production, separate the source store, bounded inference queue, model registry, immutable decision history and reviewer-facing case store. Keep pseudonym resolution in a restricted service. Use idempotent writes keyed by source version, window, model and rubric. Retry transient failures with finite backoff and preserve failed records for replay. Pin model, tokenizer, prompt, schema, preprocessing and policy versions. An inference outage routes cases to the existing workflow. Backfill creates traceable decisions without duplicating analyst assignments.

Size compute using measured peak windows per hour, tokens/window, fraction routed to the LLM, LLM tokens per case, and time budget. Benchmark on the intended CPU/GPU with representative long threads. Compute required reviewers from unique daily cases × median minutes per case and check the tail of the queue. Agree on throughput, freshness, retention and backlog targets with owners before enabling live routing.

## 10. Evaluation and release gates

Split data in chronological order. Group overlapping windows, quoted copies and incident families before splitting, with a time gap or exclusions near boundaries. Where feasible run a separate generalization check on unseen teams or authors. Tune only on validation. Keep synthetic challenge examples separate from natural-prevalence estimates. Estimate uncertainty at the incident/thread level. Record limitations when rare categories have too few positives for a useful bound.

| Question | Measure | Pilot gate |
|---|---|---|
| Are consequential cases found? | Per-category recall, precision–recall curve, precision at actual daily capacity, independently sampled missed cases | Security and review owners agree the recall floor and maximum acceptable loss before inspecting test results |
| Does review improve? | Blinded, counterbalanced analyst study with matched cases, median and p90 active minutes, disposition accuracy against adjudication | Faster review with accuracy inside a pre-agreed noninferiority margin |
| Does context survive? | Paired examples changing only negation, quoted speaker, later refusal, recipient or exception | Investigate every wrong-actor or reversed-meaning failure on the release challenge set |
| Are summaries grounded? | Correct attribution, supporting-span validity, decisive counterevidence retained, policy citation validity | All rendered references resolve. Manually audit semantic support and compare fallback performance |
| Do sensitive inputs receive service? | Refusal, fallback, loss of evidence, recall and error rates by content type and language | Every failure retains a reviewable case. No silent drops |
| Is coverage measurable? | Independent audit events, random non-alert review, feed lag, recovery tests | Known benign end-to-end fixtures reconcile, including a click-only action when its connector ships |
| Can release be reversed? | Shadow replay, version recovery, queue duplication and access tests | Prior model can resume without losing pending work or reviewer decisions |

Audit a probability sample of low-score and zero-keyword cases. For sampled stratum h with population N_h and audited count n_h, estimate the missed count by summing N_h × (audited misses / n_h) over strata. Use matching units for numerator and denominator and report uncertainty. This estimates misses within the observable population. Use independent action sources and reconciliation to investigate coverage beyond that population.

## 11. Access, retention and operations

The data owner defines approved purpose, applications, users, retention schedule, jurisdiction and exceptional access before live onboarding. Enforce source-level authorization again when opening a thread. Use encryption, role-based least privilege, access auditing, approved inference endpoints and redacted operational logs. Treat model artifacts, labels, review HTML, exports and embeddings as sensitive derived data. Validate retention, deletion propagation and recovery procedures. Assess whether retraining is needed when source removal affects a training release. Retain only the audit metadata authorized by the organization.

Monitor input mix, missing context, per-source rate, alert volume, queue age, refusal/fallback, reviewer disagreement and per-category drift. Page the source owner on feed failure and the ML owner on inference/schema failure. Measure negative results using random audits to detect a silent degradation in recall. On material regression, roll back model and prompt together, keep pending cases accessible, and replay affected input versions.

## 12. Delivery plan and acceptance examples

| Milestone | Deliverable | Exit condition |
|---|---|---|
| A · Offline feasibility | Source contract, first rubric, paired challenges, baseline, trusted local runtime | Analyst can label a sample, replay a decision and identify missing fields |
| B · Shadow deployment | Versioned encoder, LLM cards, fallback, independent test report | Case flow handles duplicates, model refusals and corrections; reviewers approve context quality |
| C · Controlled review pilot | Access-controlled queue, feedback, policy lookup, operational dashboards | Workload, accuracy and coverage gates pass at agreed analyst capacity |
| D · Extension | Action connector, additional categories/languages, periodic active learning | Each addition passes its own shadow evaluation and has a named owner |

Acceptance scenarios include an empty policy repository, a message with no keyword, a report quoting sensitive language, a refusal by the second speaker, a missing incoming turn, a draft without send status, a thread longer than the model limit, a revoked exception, an unavailable LLM, duplicate event delivery, a source outage, a click-only event, a blocked unauthorized thread view and a later correction to a closed case. Test expected route, speaker, evidence, missing fields and audit record for each.

**Decisions needed from the pilot sponsor.** Name the first review question and owner, eligible sources and languages, deployment boundary, analyst capacity, acceptable miss rate by severity, retention period and what external event can independently confirm the first use case. These inputs determine release gates. None is required to run the included synthetic walkthrough.

## 13. Starter handoff and references

The companion Python project implements a flat-file pilot: transcript import, labeled training, baseline and optional pretrained encoder fine-tuning, held-out class metrics, batch scoring, optional local LLM evidence selection with one optional policy, and static review cards. The README identifies implemented paths, test coverage and production work. All demo records and the example policy are fictional. No production performance estimate is implied.

Implementation references: [Hugging Face sequence classification](https://huggingface.co/docs/transformers/tasks/sequence_classification) · [Ollama chat API](https://docs.ollama.com/api/chat) · [NIST Generative AI Profile](https://www.nist.gov/publications/artificial-intelligence-risk-management-framework-generative-artificial-intelligence) · [Microsoft sharing audit events](https://learn.microsoft.com/en-us/purview/audit-log-sharing).
