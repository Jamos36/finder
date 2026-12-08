# Team

| Role | Owns | Skills they work from |
|---|---|---|
| Orchestrator (Claude) | `docs/ARCHITECTURE.md`, `app/schemas.py`, sequencing, integration, final code review | code-review |
| UX/UI designer | `docs/UX_SPEC.md`, `docs/design/**`, design review of `web/**` | frontend-design, plain-english-content |
| Frontend engineer | `web/**` | frontend-design |
| Backend engineer | `app/main.py`, `app/config.py`, `app/db.py`, `app/repository.py`, `app/pipeline.py`, `app/api/**` | security |
| Ingestion & data engineer | `app/ingest/**`, `data/demo/**` | security (redaction) |
| ML engineer | `app/scoring/**`, `app/llm/**`, `app/policy/**`, `policies/**` | security (untrusted thread text in prompts) |
| QA & DevOps engineer | `Dockerfile`, `docker-compose.yml`, `requirements*.txt`, `README.md`, `tests/integration/**` | docker, qa-changes |

Sequence: designer + backend + ingestion + ML + DevOps in parallel → frontend builds from the
UX spec → designer reviews the running UI → QA runs PRD §12 acceptance scenarios in Docker →
orchestrator code review.
