# MongoDB runtime and recovery

Content and Ingestion use the same configured MongoDB deployment and separate databases. Content owns `content.source_documents` and its transaction receipts, counters and outbox. Ingestion owns `ingestion.replay_jobs`, `ingestion.replay_batches` and `ingestion.replay_control`. RabbitMQ carries `corpus.store` and `corpus.completed`. The sharded stand also routes indexable snapshots to Elasticsearch.

## Start and verify

Copy `.env.example` to `.env`, set `OPERATOR_TOKEN`, and run `docker compose up --build -d` from the repository root. Verify `docker compose ps -a`, open `http://127.0.0.1:8080`, and start `kaggle-cs` from the import page. The initializer configures the replica set before the APIs or workers start. `prepare_corpus` must exit with code 0. [Docker instructions](../README.md#start-with-docker-compose)

For primary failover, run the separate replicated project with three voting data-bearing members. Its volume names are project-scoped and its UI uses port 8083. The sharded variant uses port 8082. It places the document collection on three shards. [Replica failover procedure](coursework/azure-defense-runbook.md#вибори-primary-під-час-імпорту)

## Ingestion transactions and retries

- A unique index on `idempotency_key` protects replay creation. A replay with the same key and identical source and rate returns the same ID. Different parameters cause a conflict.
- One majority transaction creates a batch and its outbox state and advances the producer offset. The batch stores the immutable source reference and stable batch ID. This keeps DB growth proportional to the number of batches as `load-cs` grows.
- A dispatcher claims a batch with a lease and publishes after the storage operation finishes. A broker confirm precedes the published marker. If the worker exits after publishing, the lease can expire and the same stable batch ID can be sent again. A completion receipt makes the retry idempotent.
- MongoDB transactions apply completion counts only once and advance the checkpoint over the contiguous completed prefix. A transient failure of MongoDB requeues the completion message. Invalid payloads use the finite retry and quarantine path.
- A replay enforces `REPLAY_MAX_OUTSTANDING` (20,000 documents by default). Completed batches receive an expiry date after confirmed completion (`REPLAY_RETENTION_DAYS`, default 7 days). Unfinished batches remain available for recovery. Job history remains until an operator clears it.
- A single-member shard outage can interrupt writes and either database's job or metadata access. Record `/api/v1/cluster/status` independently. The replicated stand keeps a majority after one voting member stops, which permits a new primary and recovery of majority writes.

## Beanie ODM

The Content API's `GET /api/v1/documents/{id}` uses the `CorpusDocument` Beanie model for published document lookup by string `_id`. The model retains source fields already present in the corpus and binds to the same `content.source_documents` collection. Beanie leaves index management to the corpus repository. PyMongo continues to execute bulk ingestion transactions and MongoDB aggregation commands. [Model](../backend/content_service/infrastructure/database/models/corpus_document.py) · [Beanie initialization](https://beanie-odm.dev/tutorial/initialization/)

## Moving replay history from the previous release

Keep the original database volume and an export until you verify the new environment. Existing MongoDB content and RabbitMQ volumes can be reused by starting the same Compose project. Change the project name only for an isolated rehearsal.

1. On the previous release, prevent new imports and pause running jobs. Wait until the paused jobs show zero backlog and their checkpoint equals the produced offset. Drain Ingestion, Content and completion queues before stopping the old API and workers. Resolve any pending or poisoned batches before cutover.
2. Export the old job history from the old database. Use an account with read access and resolve its connection separately. `psql` and the legacy database are used only on the export side.

   ```sh
   psql "$LEGACY_INGESTION_URL" -X -At -v ON_ERROR_STOP=1 \
     -c 'SELECT row_to_json(j) FROM replay_jobs j ORDER BY created_at, id' > replay-history.jsonl
   ```

3. Build and start the new stack. In the target project, validate the export and copy the history before resuming imports. Run these commands from the directory containing the new Compose file.

   During a same-project upgrade, `docker compose up --build -d --remove-orphans` removes obsolete containers from the previous configuration and retains their named volumes. Use it after obtaining the export and stopping the previous Ingestion services.

   ```sh
   docker compose cp replay-history.jsonl ingestion_api:/tmp/replay-history.jsonl
   docker compose exec -T ingestion_api python -m tools.ops.import_replay_history /tmp/replay-history.jsonl
   docker compose exec -T ingestion_api python -m tools.ops.import_replay_history /tmp/replay-history.jsonl --apply
   docker compose exec -T ingestion_api python -m ingestion_service.manage jobs
   ```

The importer retains IDs, idempotency keys and progress for terminal and drained paused jobs. It reports identical previously imported jobs and refuses to overwrite a conflicting record. Resume paused jobs after verifying their original snapshots are still present. The import copies job history and drained checkpoints. Pending batch and broker state must be handled on the source side before the move.

The protocol and evidence in [the older runtime document](stages9-12-runtime.md) refer to the previous storage layout. Keep historical benchmark results associated with that version when comparing them to new results.

## Backup and restore

For a consistent application backup, stop admitting replays and edits. Pause active replays, wait for zero backlog, and let the `corpus.store`, `corpus.completed`, and `search.index` queues drain. Stop the source API and write workers while leaving MongoDB and RabbitMQ available. The backup tool checks for stopped writers and pending database work. It records collection counts and SHA-256 for both archives.

```sh
python tools/ops/corpus_backup.py --project cs-demo-source --file deploy/docker-compose.sharded.yml --mongo-service mongos backup artifacts/backup-demo
python tools/ops/corpus_backup.py --project cs-demo-target --file deploy/docker-compose.sharded.yml --mongo-service mongos restore artifacts/backup-demo
```

Initialize the target MongoDB topology before restore and start the target application afterward. Restore checks that its target databases are empty. RabbitMQ starts with empty queues once the quiescent snapshot has been restored. Rebuild the search index with `docker compose exec -T content_worker python -m content_service.reindex` in the target project and verify the indexed counts, a known document and a fresh import. Redis search results and live logs are operational data. The restored application generates them as it runs.
