# Comms Triage — MVP architecture contract

Source of truth for requirements: `Communications_Triage_PRD.md` (repo root). This file is the
**team contract**: module ownership, shared types, and the HTTP API. If you need to change
anything in here, say so in your final report — do not silently diverge.

## Product in one paragraph

A single-container web app (port **8020**) where an analyst loads authorized text exports
(UTF-8 `.txt` one-exchange-per-file, or `.jsonl`), the system assembles threads, builds context
windows, scores them through **independent candidate paths** (keyword, model score, action
records), groups duplicate hits into one **case**, prepares an evidence-backed **review card**
(optional local LLM via Ollama; always an extractive fallback), and the analyst records a
disposition. No employee risk ranking, no automatic personnel action. Everything ships with
fictional demo data so it works on first launch with zero configuration.

## Stack

- Python 3.12, FastAPI + Uvicorn, Pydantic v2 + pydantic-settings, Pydantic AI (optional LLM), SQLite (stdlib `sqlite3`, WAL mode), scikit-learn (TF-IDF + LR).
- Frontend: **no build step**. Static `web/index.html`, `web/styles.css`, `web/js/*.js` (ES modules,
  vanilla JS), served by FastAPI at `/`. No CDN dependencies (offline-safe).
- Optional: Ollama at `OLLAMA_URL` (unset = disabled), optional HF encoder (not in default image).
- Data dir: `DATA_DIR` env (default `./var`), contains `triage.db`, `models/`.
- Policies dir: `POLICY_DIR` env (default `./policies`). Empty dir is a valid, supported state.

## Directory ownership (only edit files you own; ask the orchestrator otherwise)

| Path | Owner |
|---|---|
| `app/schemas.py`, `docs/ARCHITECTURE.md` | Orchestrator (read-only for everyone else) |
| `app/main.py`, `app/config.py`, `app/db.py`, `app/repository.py`, `app/pipeline.py`, `app/api/**` | Backend engineer |
| `app/ingest/**`, `data/demo/**` | Ingestion & data engineer |
| `app/scoring/**`, `app/llm/**`, `app/policy/**`, `policies/**` | ML engineer |
| `docs/UX_SPEC.md`, `docs/design/**` | UX designer |
| `web/**` | Frontend engineer (UX designer may edit during design review) |
| `Dockerfile`, `docker-compose.yml`, `requirements*.txt`, `README.md`, `tests/**`, `.dockerignore` | QA & DevOps engineer |

Each owner writes unit tests for their own modules under `tests/<area>/` (e.g. `tests/ingest/`).
QA owns `tests/integration/` and the acceptance scenarios.

## Shared types

All cross-module data uses the dataclasses in `app/schemas.py`. Read it before writing code.

## Module interfaces (Python)

```python
# app/ingest  (Ingestion engineer)
from app.ingest import parse_upload, assemble_threads, build_windows, redact_text, coverage_for
parse_upload(filename: str, data: bytes, source_id: str) -> IngestResult
assemble_threads(messages: list[Message]) -> list[Thread]
build_windows(thread: Thread, max_tokens: int = 384, stride_turns: int = 2, messages=None) -> list[ContextWindow]
#   pass messages= when the Thread was rebuilt from the DB (else ValueError)
#   coverage_for(..., manifest=None) — needs ALL messages of a source at once to detect gaps
redact_text(text: str) -> tuple[str, list[str]]          # returns (redacted_text, redaction_kinds)
coverage_for(source_id: str, messages: list[Message], issues: list[IngestIssue]) -> CoverageEvent

# app/scoring  (ML engineer)
from app.scoring import KeywordPath, ModelScorer
KeywordPath(keywords: list[str] | None = None).match(window, messages_by_id) -> list[KeywordHit]
ModelScorer.load(models_dir) -> ModelScorer               # falls back to a built-in seed model
ModelScorer.score(window, messages_by_id) -> ScoreResult
ModelScorer.train(examples: list[TrainingExample], models_dir) -> TrainReport

# app/policy  (ML engineer)
from app.policy import load_policies, applicable_clauses
load_policies(policy_dir) -> list[Policy]                  # [] for empty/missing dir, never raises
applicable_clauses(policies, event_time, scope, query_text) -> PolicyLookup

# app/llm  (ML engineer)
from app.llm import prepare_card
prepare_card(window, messages_by_id, score, keyword_hits, policy_lookup) -> ReviewCard
#   Always returns a card. If Ollama disabled/unavailable/refuses/malformed/timeout ->
#   extractive fallback with card.llm_status set accordingly. Never turns refusal into a verdict.

# app/pipeline  (Backend engineer) — glue, persistence, case grouping
run_ingest(files: list[tuple[str, bytes]], source_id: str) -> dict   # summary counts
load_demo() -> dict
```

## Labels and statuses

- Routing target (model classes): `needs_review`, `routine`, `insufficient_context`.
- Case workflow: `new` → `assigned` → `pending_context` | `pending_adjudication` → `resolved`
  (and `resolved` → `reopened` → `assigned`...). Every change bumps `case.version`; writes
  must send the expected `version` and get **409** on mismatch.
- Disposition decisions: `escalate`, `no_issue`, `exception_documented`, `insufficient_evidence`.
- Action status: `discussed`, `proposed`, `claimed_completed`, `independently_observed`, `unknown`.
- Communicative act: `request`, `instruction`, `approval`, `refusal`, `quotation`, `report`,
  `warning`, `hypothetical`, `unclear`.

## HTTP API (Backend implements, Frontend consumes). JSON everywhere. Prefix `/api`.

Identity for MVP: header `X-Analyst: <name>` (UI lets the user pick a name; default `analyst1`).
Access scopes: config maps analyst → allowed scopes (default: everyone gets `general`;
demo fixture includes one thread with scope `restricted-hr` that `analyst1` cannot open →
thread view returns **403** with a friendly message and the case still shows the remaining evidence).

| Method & path | Purpose |
|---|---|
| `GET /api/health` | `{status, llm: {enabled, reachable, model}, model: {version, kind}, policies: n}` |
| `GET /api/me` | `{analyst, scopes}` |
| `GET /api/queue?status=open|all|<status>&q=` | list of `CaseSummary` sorted by priority, completeness, age |
| `GET /api/cases/{id}` | `CaseDetail` (card, member alerts, trigger paths, history, labels, version) |
| `GET /api/cases/{id}/thread` | full thread messages, 403 if scope not allowed (audited) |
| `POST /api/cases/{id}/assign` | `{version}` → assign to caller |
| `POST /api/cases/{id}/disposition` | `{version, decision, rationale}` → resolved |
| `POST /api/cases/{id}/request-context` | `{version, question}` → pending_context |
| `POST /api/cases/{id}/escalate` | `{version, note}` → pending_adjudication |
| `POST /api/cases/{id}/correct-actor` | `{version, message_id, corrected_speaker, note}` |
| `POST /api/cases/{id}/reject-interpretation` | `{version, evidence_id, note}` |
| `POST /api/cases/{id}/reopen` | `{version, reason}` |
| `POST /api/cases/{id}/label` | `{version, routing_target, target_speaker?, supporting_message_ids, contrary_message_ids, missing_fact?, rubric_defect?}` |
| `GET /api/sources` | coverage register (list of `CoverageEvent` + source metadata) |
| `POST /api/ingest` | multipart `files[]` + `source_id` → summary |
| `POST /api/demo/load` | load fictional fixtures (idempotent) |
| `POST /api/reset` | wipe DB (demo convenience) |
| `GET /api/policies` | policies + clauses; `[]` is normal |
| `GET /api/model` | current model card (version, trained_at, metrics, label counts) |
| `POST /api/model/train` | retrain baseline on analyst labels + seed → `TrainReport` |
| `GET /api/stats` | counts by status/route, llm fallback counts, median minutes to disposition |

Errors: `{"error": {"code": "...", "message": "human readable"}}` with proper HTTP status.

## Acceptance scenarios (PRD §12) — demo fixtures must cover each

empty policy repository · message with no keyword · report quoting sensitive language ·
refusal by second speaker · missing incoming turn · draft without send status ·
thread longer than model limit · revoked exception (policy with end date) · unavailable LLM ·
duplicate event delivery · source outage (coverage gap) · click-only event (action record, no text) ·
blocked unauthorized thread view · later correction to a closed case (reopen).

## Pydantic / Pydantic AI conventions (rewrite of 8 Dec 2026)

- **Contract types** in `app/schemas.py` are Pydantic v2 models (`Schema` base: `extra="forbid"`,
  validated defaults). Use `.model_dump()` / `.model_validate()` / `.model_dump_json()` —
  never `dataclasses.*`. Construct with **keyword arguments only** (Pydantic rejects positional args).
- **Module-internal models** live with their module (e.g. `app/api/models.py`,
  `app/ingest/records.py`, `app/policy/models.py`, `app/llm/models.py`, `app/scoring/card.py`).
  Parse external input (uploaded JSONL, manifests, env, DB JSON columns, LLM output) through a
  model or `TypeAdapter`, and turn `ValidationError` into the module's existing error/issue
  reporting — never let a raw traceback reach the user.
- **Wire compatibility**: the JSON the frontend receives must not change shape. Request and
  response bodies get explicit models and `response_model=`; the integration tests and
  `tests/web/e2e_browser.py` are the regression guard.
- **Config** uses `pydantic-settings` (`BaseSettings`), same env var names as before.
- **LLM** uses **Pydantic AI**: an `Agent` with a typed `output_type`, no tools, typed deps,
  an `output_validator` that checks every quoted span verbatim against storage and raises
  `ModelRetry` (bounded retries), usage limits and a timeout. Model selection:
  `LLM_MODEL` (Pydantic AI model string, e.g. `ollama:llama3.1`); legacy `OLLAMA_URL` /
  `OLLAMA_MODEL` keep working. Off by default. Hosted (non-local) providers are refused unless
  `LLM_ALLOW_HOSTED=true` (PRD §11: approved inference endpoints only). Every failure still
  falls back to the extractive card with the right `llm_status`. Tests use `TestModel` /
  `FunctionModel`, never the network.
