# Counter-Strike corpus explorer

The coursework implements a corpus browser and a background import pipeline.

**CSV → prepared corpus → Ingestion outbox in MongoDB → RabbitMQ → Content in MongoDB → FastAPI → React.**

The default stack runs MongoDB as a single-member replica set for transactions. The optional `cs-replicated` stand has three voting MongoDB members for primary elections. The `cs-sharded` stand adds three shards, distributed aggregation, Elasticsearch full-text search, and Redis for search caching and recent query history. The full corpus is 100,000 documents (`kaggle-cs` 20,675 + `synthetic-cs` 79,325). Competition, Identity and Analytics retain their design skeletons.

## Start with Docker Compose

1. Install Docker Engine with Compose v2 (Docker Desktop with Linux containers on Windows).
2. Copy `.env.example` to `.env`. Set a random `OPERATOR_TOKEN` of at least 24 characters.
3. Run `docker compose up --build -d` from this directory.
4. Open http://localhost:8080. On **Імпорт та моніторинг**, enter the token, select `kaggle-cs`, and start a replay.
5. Browse documents on **Корпус документів**. The prepared snapshot contains **20,675 accepted records** and **one rejected source row** (CSV line 20100, missing `team1`).
6. Optional load test: select `synthetic-cs · синтетичні (навантажувальні)` to import 79,325 SDV-generated, pseudonymized documents (20,675 + 79,325 = 100,000). They are stored under `corpus_scope=synthetic-cs` and never shown as real matches.

The preparation container creates the JSONL volume automatically. Database initialization is repeatable and preserves existing data. Only the web port is published, bound to localhost. Use `docker compose stop` for a restart test that retains the volumes. For a previous checkout with SQL replay history, see [migration and cutover](docs/mongo-runtime.md#moving-replay-history-from-the-previous-release).

Useful commands:

```sh
docker compose ps
docker compose logs --tail=100 ingestion_worker content_worker
docker compose restart ingestion_worker content_worker
docker compose exec mongo mongosh content --eval 'db.source_documents.countDocuments({})'
```

## Local checks

Python 3.12+:

```sh
python -m venv .venv
# Activate .venv, then:
python -m pip install -r requirements.lock
python -m pip install -e . --no-deps
python -m ingestion_service.infrastructure.datasets.prepare_corpus
python -m pytest -q
npm ci --prefix frontend
npm run build --prefix frontend
```

The synthetic snapshot `data/synthetic/synthetic-cs.csv.gz` is committed input; `prepare_corpus` converts it automatically. To regenerate it (offline, CPU, about 13 minutes):

```sh
python -m venv .venv-synth
.venv-synth/Scripts/python -m pip install torch==2.15.0 --index-url https://download.pytorch.org/whl/cpu
.venv-synth/Scripts/python -m pip install -r requirements-synthetic.txt
PYTHONPATH=backend .venv-synth/Scripts/python -m ingestion_service.infrastructure.datasets.synthesize_corpus
```

See `docs/stages9-12-runtime.md` (section *Synthetic load corpus*) for constraints and `data/synthetic/synthetic-cs.quality.json` for SDMetrics results.

The ordinary tests do not start databases. Real-stack acceptance is opt-in: set `RUN_STACK_TESTS=1` and `OPERATOR_TOKEN`, then run `python -m pytest -m integration -v` from the repository root. It creates replay jobs and restarts the local Compose workers/databases. Allow up to ten minutes per import. It never removes volumes.

On Windows, open a new terminal after installing Docker Desktop so its credential helper is on PATH. Shell scripts must keep LF line endings (enforced by `.gitattributes`).

The evidence from the original stages records complete ingestion, repeat imports, pause/rate changes and worker/database recovery. [Stage 12 evidence](docs/coursework/stages/stage12-summary/results.md)

Real MongoDB tests use `TEST_MONGO_URL` (replica set required) and uniquely named temporary databases. These tests are skipped if the variable is unset.

Frontend development uses `npm run dev --prefix frontend`. Vite proxies Content to port 8000 and Ingestion to port 8001. Start the two APIs with `uvicorn content_service.presentation.api.app:app --port 8000` and `uvicorn ingestion_service.presentation.api.app:app --port 8001` after configuring `MONGO_URL`, `BROKER_URL`, `CORPUS_DIR`, and `OPERATOR_TOKEN`. Workers run as `python -m content_service.worker` and `python -m ingestion_service.worker`. Ingestion uses the `ingestion` database by default (`INGESTION_MONGO_DATABASE`).

## Architecture and evidence

- [Current runtime, migration and recovery](docs/mongo-runtime.md)
- [Exact query catalogue](docs/stages9-12-queries.md)
- [Stage 9 decisions](docs/coursework/stages/stage9-summary/decisions.md)
- [Stages 10–11 data and checks](docs/coursework/stages/stage10-11-summary/results.md)
- [Stage 12 UI and demonstration](docs/coursework/stages/stage12-summary/results.md)
- [Sharded MongoDB cluster evidence](docs/coursework/stages/sharding-summary/results.md)
- [Historical outbox partitioning evidence](docs/coursework/stages/partitioning-summary/results.md)
- [Target architecture](docs/architecture.md) and [decision register](docs/project-decisions.md)

The existing `bootstrap.py` graphs remain importable without connections for skeleton inspection. The new `runtime.py` composition roots explicitly construct the implemented corpus/replay slices with live infrastructure. Application ports remain standard-library-only; controllers delegate through services to repositories.

## Sharded MongoDB variant (optional)

`deploy/docker-compose.sharded.yml` runs the whole stack as a separate Compose project, `cs-sharded`, with its own volumes. MongoDB runs as a config server replica set, three shard replica sets and a `mongos` router. `content.source_documents` is sharded by `{_id: "hashed"}`. Stop the main stack first with `docker compose stop` (never `down -v`):

```sh
docker compose -f deploy/docker-compose.sharded.yml --env-file .env up --build -d   # UI: http://localhost:8082
```

Importing both snapshots yields 100,000 documents spread about 33 % per shard. Evidence (`getShardDistribution`, targeted vs. scatter-gather `explain`) is in [docs/coursework/stages/sharding-summary/](docs/coursework/stages/sharding-summary/results.md).

### Three-member replica set (optional)

The replicated stand uses three voting data-bearing members in one replica set and serves the base pipeline at `http://localhost:8083`. Start it under its own project name to isolate volumes.

```sh
docker compose -p cs-replicated -f docker-compose.yml -f deploy/docker-compose.replicated.yml --env-file .env up --build -d
```

The three containers can demonstrate a primary election and majority-write recovery on one host. [Failover procedure](docs/coursework/azure-defense-runbook.md#вибори-primary-під-час-імпорту)

### Full-text search (Elasticsearch)

The sharded stand also runs Elasticsearch 8, `search_worker` and `search_api`. Content stages a `search.index` event for indexable documents in the same transaction as their batch. The worker upserts documents idempotently by document ID and external version. The search page shows relevance-ordered results and highlights. The [Statistics page](http://localhost:8082/#statistics) aggregates players, teams and maps. The player directory lists real players by name, ID or country code printed in the source. Profiles show first and last recorded appearances for each team and compare map-level K/D, ADR and KAST with similar players. To index an already loaded corpus:

```sh
docker compose -f deploy/docker-compose.sharded.yml --env-file .env run --rm --no-deps -T content_worker python -m content_service.reindex
docker compose -f deploy/docker-compose.sharded.yml --env-file .env run --rm --no-deps -T search_api python -m search_service.manage status --wait-count 100000
```

Evidence (100,000 indexed documents, event path, examples, timings, degraded state): [docs/coursework/stages/search-summary/](docs/coursework/stages/search-summary/results.md).

### Operator editing, logs and recovery

Open an indexed document from the prepared `synthetic-cs` corpus, select **Редагувати документ**, and sign in with the operator token. Saving creates a new MongoDB revision and an indexing event in the same transaction. Under **Журнал**, operators can filter live logs, change a service level without a restart, and inspect recent search outcomes. Redis caches equivalent plain keyword queries for a short interval, and index changes invalidate the generation.

Use the load tool to [compare search latency and concurrent edits](tools/load/README.md#full-text-search-and-concurrent-edits). The [recovery procedure](docs/mongo-runtime.md#backup-and-restore) archives the two MongoDB databases and rebuilds Elasticsearch from Content. Separate [three-host configurations](deploy/three-host/README.md) are provided for the replica and shard demonstrations.

## High-load runs

The stand can write generated documents (`load-cs`) at full speed for as long as the disk lasts, survive the loss of a shard, and be emptied partly or completely:

```sh
python tools/ops/cs_ops.py up                      # three shards, http://localhost:8082 (--shards 1: one shard)
python tools/ops/cs_ops.py start --rate 0          # 0 = MAX; prints the job ID
python tools/ops/cs_ops.py shard kill 2            # and later: shard start 2
python tools/ops/cs_ops.py verify --job <ID>       # recomputes every expected document ID
python tools/ops/cs_ops.py purge --percent 50 --yes
python tools/ops/cs_ops.py reset --yes             # empties every store of the stand
```

`WT_CACHE_GB`, `OPLOG_MB` and `LOAD_DOCUMENTS` in `.env` size the stand. [Runtime rules](docs/mongo-runtime.md) · [Load measurements](tools/load/README.md) · [Current Docker results](docs/coursework/stages/mongo-only-summary/results.md) · [Defense plan](docs/coursework/high-load-plan.md)

## Replay history and outbox retention

Ingestion keeps one MongoDB document per job in `replay_jobs` and one per batch in `replay_batches`. Each batch stores the outbox state and input references. Completed batches expire after `REPLAY_RETENTION_DAYS` (default 7). Pending batches remain available for retries. Use the Ingestion console to list and cancel jobs or reset isolated test history.

```sh
docker compose exec -T ingestion_api python -m ingestion_service.manage jobs
```

See [runtime rules](docs/mongo-runtime.md) for publisher confirms, lease recovery, idempotency and cutoff behavior.

## Additional acceptance and UI review

The 18 November checks cover forced worker termination, RabbitMQ outage, concurrent operations, malformed-message quarantine, completion redrive, real UI database-outage recovery, backup restoration and Chrome/Edge accessibility checks. Evidence is in `docs/coursework/stages/stage12-summary/results.md` and the accompanying JSON files. The DOCX contains the updated results.

Destructive fault checks use **only** project `cs-acceptance`, port 8081 and explicitly isolated volumes. Its prepared fixture contains the first 1,000 validated records; it is not the full-corpus demonstration. Build the main images first, set `HTTP_PORT=8081`, then run:

```sh
docker compose -p cs-acceptance -f docker-compose.yml -f deploy/docker-compose.acceptance.yml up --no-build -d
python tests/acceptance/verify_stack_resilience.py
node tests/acceptance/verify_ui_outages.cjs
docker compose -p cs-acceptance -f docker-compose.yml -f deploy/docker-compose.acceptance.yml stop
```

Supply `OPERATOR_TOKEN` from your local `.env` and Docker's bin directory on PATH. Browser scripts also use `PLAYWRIGHT_MODULE` and `CHROME_PATH`. `verify_stack_resilience.py` expects fresh acceptance data and exits on a nonempty corpus; resetting its volumes is a deliberate test-only operation, never run `down -v` against the main demo. `verify_ui_outages.cjs` adds 21 paused jobs solely to test history pagination.

## Repository layout

- `backend/`: Python packages. Content, Ingestion and Search implement the current runtime. Competition, Identity and Analytics retain design skeletons.
- `frontend/`: React application and its Nginx configuration.
- `deploy/`: Compose overrides, database initialization and runtime logging configuration.
- `docs/`: architecture, runtime instructions and query catalog; `docs/diagrams/` contains editable diagrams and images.
- `docs/coursework/stages/`: stage deliverables and committed verification evidence.
- `docs/coursework/requirements/`: original assignment document.
- `tests/`: automated Python suite; `tests/acceptance/` contains explicit browser and Docker validation scripts. Run scripts from the repository root.
- `tools/documentation/`: documentation generators and historical report migration scripts. These are maintenance tools, not application startup steps.
- `artifacts/`: ignored local previews, backup dumps and transient test output.
- `data/prepared/`: ignored generated corpus; the source archive remains at the root for reproducible Docker builds.

The report DOCX currently remains at the root because it was open in Word during the reorganization. No duplicate report is maintained. Existing virtual environments and tool caches are ignored local dependencies.

For direct Python commands, install the project editable as above, or set `PYTHONPATH=backend`. Docker sets `/app/backend` automatically; pytest configures the same source root. The Compose project name and persistent volume names are unchanged.
