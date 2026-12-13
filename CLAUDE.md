# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Coursework project (DB/IS course, Ukrainian-language report and UI) about Counter-Strike esports. Stages 9–12 implement a working corpus pipeline:

**combined CSV (in `counter-strike-pro-matches.zip`) → prepared JSONL → Ingestion (MongoDB outbox) → RabbitMQ → Content (MongoDB) → FastAPI → React.**

`content_service` and `ingestion_service` have live runtimes on the default stack. The `cs-sharded` stand also runs `search_service` (Elasticsearch indexer and `/api/v1/search`). The optional `cs-replicated` stand runs three MongoDB voting members for primary failover. `competition_service`, `identity_service` and `analytics_service` are design skeletons. See `docs/mongo-runtime.md` for the active MongoDB configuration and `docs/architecture.md` for the original target architecture.

## Commands

Python 3.12+. Source root is `backend/` (pytest sets `pythonpath = ["backend", "."]`; for direct runs install editable or set `PYTHONPATH=backend`).

```sh
python -m pip install -r requirements.lock && python -m pip install -e . --no-deps
python -m ingestion_service.infrastructure.datasets.prepare_corpus   # build data/prepared JSONL
python -m pytest -q                                                   # unit/architecture tests, no DBs needed
python -m pytest tests/test_architecture.py::ArchitectureTests::test_inward_dependencies_and_no_cross_service_imports
npm ci --prefix frontend && npm run build --prefix frontend           # tsc --noEmit + vite build
npm run dev --prefix frontend                                          # Vite proxies Content :8000, Ingestion :8001
```

Full stack: copy `.env.example` → `.env`, set `OPERATOR_TOKEN` (≥24 chars), `docker compose up --build -d`, open http://localhost:8080.

- Opt-in real-stack tests: `RUN_STACK_TESTS=1` + `OPERATOR_TOKEN`, then `python -m pytest -m integration -v` (restarts Compose workers/DBs; slow).
- `TEST_MONGO_URL` enables the live database tests in `test_mongo_runtime.py`, `test_mongo_replay_runtime.py` and `test_pipeline_runtime.py`. Point it at an isolated replica set or `mongos`. Each test creates and drops its own database.
- Destructive resilience checks run only against the isolated `cs-acceptance` Compose project on port 8081 (`deploy/docker-compose.acceptance.yml`, scripts in `tests/acceptance/`). **Never run `docker compose down -v` against the main project**; its volumes hold the demo corpus.
- High-load stand: `python tools/ops/cs_ops.py --help` (up, start, shard kill/start, verify, purge, reset); measurements in `tools/load/`. `purge` deletes only `load-cs`; `reset` empties every store of the stand, so never run it against a stand whose corpus matters.
- Run APIs and workers with `uvicorn content_service.presentation.api.app:app --port 8000`, `uvicorn ingestion_service.presentation.api.app:app --port 8001`, `python -m content_service.worker` and `python -m ingestion_service.worker`. Configure `MONGO_URL`, `BROKER_URL`, `CORPUS_DIR` and `OPERATOR_TOKEN`. `INGESTION_MONGO_DATABASE` defaults to `ingestion`.

## Architecture

Each `backend/<name>_service/` uses clean/hexagonal layering: `domain/` → `application/` (dtos, ports, repositories as abstract interfaces, `services/commands` and `services/queries` — CQRS split) → `infrastructure/` (adapters) and `presentation/` (`api/controllers`, `messaging/consumers`). Shared message schemas live in `backend/contracts/`.

`tests/test_architecture.py` enforces these rules on every module, so violations fail the normal test suite:
- `domain` imports only stdlib and its own service (no application/infrastructure/presentation/contracts).
- `application` imports only stdlib, its own service, and `contracts` — no third-party libs, no adapters.
- No service imports another `*_service` package.
- Every module must import and its type hints must resolve.
- Every service's `bootstrap.build_container(Settings(service_name=...))` must build a dataclass container with no external connections.

`bootstrap.py` builds the connection-free skeleton used by architecture tests. `runtime.py` builds the active adapters used by each worker and API.

Content owns the MongoDB `content` database (`source_documents`, `committed_batches`, `corpus_counters`, `outbox`). The point read uses Beanie to hydrate the document. Ingestion owns a separate MongoDB database (`replay_jobs`, `replay_batches`, `replay_control`). Each replay batch includes its outbox state and a reference to the source records. Completed batch receipts expire through a TTL index. The two services exchange `corpus.store` and `corpus.completed` through RabbitMQ. Persistent store outages can redeliver without consuming the normal message retry budget. The default replica set `rs0` supports MongoDB transactions. Nginx routes `/api/v1/replays` and `/api/v1/snapshots` to Ingestion, `/api/v1/search` to Search and other API paths to Content.

Search (cs-sharded only): with `SEARCH_INDEX_EVENTS=1` Content stages a `search.index` event (projection of the batch documents, `contracts.IndexSourceDocuments`) in the same Mongo transaction as the batch; `search_worker` bulk-upserts into ES alias `cs-documents` with `_id` = document id and `version_type=external_gte` (idempotent). ES outage → event requeued, never quarantined. Full reindex: `python -m content_service.reindex` (Content reads its own Mongo, publishes through the broker); index maintenance: `python -m search_service.manage ensure|recreate|status`.

Prepared corpus IDs are UUIDv5 over source-scoped keys (`match_id:series` or `match_id:map:game_id`). Series already include their map totals. Content rejects an existing ID if the stored snapshot checksum or template version differs. The expected full factual import is 20,675 documents with one rejected CSV row. The separately generated `synthetic-cs` snapshot adds 79,325 documents. `load-cs` and `load-cs-random` generate replay inputs on demand up to `LOAD_DOCUMENTS` in scope `load-cs`. Public factual reads, search and map-reduce exclude this scope.

Operator endpoints need `Authorization: Bearer <OPERATOR_TOKEN>`; starting a replay requires `Idempotency-Key`.

## Docs and conventions

- Update `docs/mongo-runtime.md` and the generated `docs/stages9-12-queries.md` when changing active runtime semantics. The earlier stage reports preserve historical findings.
- Stage deliverables and verification evidence (JSON results) live in `docs/coursework/stages/stageN-summary/`. The report DOCX is at the repo root; `tools/documentation/` holds report/doc generator scripts (maintenance only).
- Runtime log levels: `deploy/config/runtime-logging.yaml`.
- Shell scripts must keep LF line endings (`.gitattributes`). `artifacts/` and `data/prepared/` are ignored local outputs.
