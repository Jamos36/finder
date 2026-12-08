# Comms Triage (MVP)

A small web app that helps an analyst review flagged workplace messages. You load authorized
text exports. The app groups the messages into threads, flags exchanges through three
separate paths (keyword, a small text model, and action records such as file-sharing events),
and merges repeat alerts for the same thread into one **case**. Each case gets a review card
with quoted evidence, counterevidence, missing facts and one open question. The analyst makes
the decision and records it.

Stack: Python 3.12, FastAPI, Pydantic v2 and pydantic-settings, Pydantic AI (optional LLM),
SQLite and scikit-learn. The web UI is plain HTML and JavaScript, with no build step and no CDN.

The question the demo asks: *"Does someone ask to send restricted business data outside the
company, and who asked?"*

**What it is not**

- It does not rank or score employees. It ranks cases (exchanges), not people.
- It does not take personnel action or make a final decision. An analyst decides every case.
- It is not a production surveillance system. It is a single-container pilot.
- All demo people, messages, files, events and policies are **fictional**.
- No performance claims. The bundled model is a small baseline trained on seed examples.

## Quick start

You need Docker with Compose.

```bash
docker compose up -d --build
```

Open <http://localhost:8020>. On first start, with an empty database, the app loads the
fictional demo data, so the queue is populated right away.

- Health check: <http://localhost:8020/api/health>
- API docs (typed request and response schemas): <http://localhost:8020/api/docs>
- Stop: `docker compose down` (data is kept in the `comms-triage-data` volume).
- Start again from scratch: `docker compose down -v`.

The UI lets you switch analyst. `analyst1` has the `general` scope only, so it cannot open the
restricted HR demo thread (you get a 403 and the attempt is logged). `analyst2` also has
`restricted-hr`.

## Configuration

Set these in `docker-compose.yml` under `environment:`.

| Variable | Default | Meaning |
|---|---|---|
| `DATA_DIR` | `/app/var` | SQLite database and trained models. Mounted as a volume. |
| `POLICY_DIR` | `/app/policies` | Policy folder. An empty or missing folder is fine. |
| `ANALYST_SCOPES` | (none) | JSON object of analyst → scopes, e.g. `{"analyst2": ["general", "restricted-hr"]}`. Analysts not listed get `general`. |
| `AUTO_LOAD_DEMO` | `1` | Load the demo data on first start when the database is empty. |
| `ALLOW_RESET` | `1` | Allow `POST /api/reset` (wipes the database). Turn off outside demos. |
| `LLM_MODEL` | unset | Optional LLM, as a Pydantic AI model string such as `ollama:llama3.1`. Unset means off. |
| `LLM_TIMEOUT` | `20` | Seconds before an LLM call counts as timed out. |
| `LLM_ALLOW_HOSTED` | `false` | Allow hosted (non-local) providers. Off by default; see below. |
| `OLLAMA_URL` | unset | Ollama address. Older setting, still supported. |
| `OLLAMA_MODEL` | `llama3.1` | Model name to use with Ollama. |

### Optional LLM (Pydantic AI)

Without an LLM, review cards are built by an extractive fallback. With one, the app asks the
model for a typed review card through Pydantic AI. Every quote in the answer is checked word for
word against the stored messages; if a quote does not match, the model is asked again a limited
number of times. The card shows which path was used (`llm_status`).

To use Ollama running on your machine:

1. `ollama pull llama3.1`
2. In `docker-compose.yml`, uncomment `LLM_MODEL: ollama:llama3.1`, `OLLAMA_URL` and the
   `extra_hosts` block.
3. `docker compose up -d`

Setting only `OLLAMA_URL` and `OLLAMA_MODEL` also still works.

**Hosted providers.** A hosted model (for example `openai:...`) sends conversation text off
your machine. The app refuses hosted providers unless you set `LLM_ALLOW_HOSTED=true`. Only do
that for an inference endpoint your organisation has approved for this data.

If the LLM is down, slow, refuses, or returns a malformed answer, you still get a case and a
card. The card records the failure (`unavailable`, `timeout`, `refused`, `malformed`). A refusal
never becomes a verdict.

### Policies and empty-policy mode

Policies live in `POLICY_DIR/<policy_id>/<revision>/manifest.json` plus a clause file. See
`policies/ext-transfer-restricted/` for a fictional example with three revisions: an exception
that ends on 2026-06-30, the revision that removes it, and a draft that is never applied. Each
card cites the revision that was in force on the date of the message.

To run with **no policies**, point `POLICY_DIR` at an empty folder, for example:

```yaml
    volumes:
      - ./empty-policies:/app/policies:ro
```

Cases still open and keep their evidence. The rule status shows `no_policy_supplied`.

## Data formats

Upload UTF-8 `.txt` files (one exchange per file) or `.jsonl` files (one record per line) in
the UI, or with `POST /api/ingest`. The full format is in
[`data/demo/FORMAT.md`](data/demo/FORMAT.md). The demo files, and what each one should
produce, are listed in [`data/demo/SCENARIOS.md`](data/demo/SCENARIOS.md).

Uploading the same records twice does not create anything new. Re-delivered records are
skipped, and the existing case is reused.

## Running the tests

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

- `tests/integration/` runs the whole app in-process (FastAPI `TestClient`, temp `DATA_DIR`)
  through the HTTP API. It has one test per PRD §12 acceptance scenario, plus tests for the
  409 version conflict, duplicate delivery, reopening a resolved case and LLM fallback.
- `tests/ingest/`, `tests/ml/` and `tests/backend/` are unit tests for each module.

To run the app locally without Docker: `uvicorn app.main:app --port 8022`.

## What is implemented, and what production would need

**Implemented in this MVP**

- Import of `.txt` and `.jsonl` exports. Missing speakers, times and turns stay unknown and are
  never invented. Drafts and sent messages are separate. Credentials are redacted on import.
- Thread assembly, and context windows that never include later messages.
- Three independent ways to open a case: keyword, model score, action record. A click-only
  event (no text) opens a case on its own.
- One case per thread. Repeat alerts are merged, and duplicate deliveries are ignored.
- Review cards with verbatim evidence and counterevidence, the speaker each quote belongs to,
  action status, field-level unknowns, one open question, and a policy citation for the date.
- Case workflow (assign, request context, escalate, disposition, reopen, correct speaker,
  reject an interpretation). Every change has a version number, and a stale write gets 409.
- Scope check when a full thread is opened. Allowed and denied views are both logged.
- A coverage register per source, showing gaps and outages.
- Analyst labels and baseline retraining (`POST /api/model/train`) with held-out metrics.

**Production work not done here**

- Real authentication and SSO. The MVP trusts the `X-Analyst` header.
- Encryption at rest, retention and deletion schedules, and a separate pseudonym service.
- Source connectors, a bounded inference queue, retries and replay at scale.
- A model registry, a release process for retraining, calibration, and a pretrained encoder.
- Evaluation against PRD §10 release gates on real, approved data, and random audits of
  low-score traffic.
- Monitoring, alerting and on-call paging for feed and inference failures.
