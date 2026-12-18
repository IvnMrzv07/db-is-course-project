# MongoDB runtime and recovery

The single-replica and replicated profiles store Content and Ingestion in separate databases on one deployment. On the local sharded profiles, Ingestion stores replay jobs, batches and control state on an independent single-member replica set named `replay-rs`. Content keeps `content.source_documents` behind mongos. Each destination has a colocated database for receipts, counters and events. See the [upgrade, limits and recovery procedure](coursework/stages/resilience-summary/results.md).

## Start and verify

Copy `.env.example` to `.env`, set `OPERATOR_TOKEN`, and run `docker compose up --build -d` from the repository root. Verify `docker compose ps -a`, open `http://127.0.0.1:8080`, and start `kaggle-cs` from the import page. The initializer configures the replica set before the APIs or workers start. `prepare_corpus` must exit with code 0. [Docker instructions](../README.md#start-with-docker-compose)

For primary failover, run the separate replicated project with three voting data-bearing members. Its volume names are project-scoped and its UI uses port 8083. The sharded variant uses port 8082. It places the document collection on three shards. [Replica failover procedure](coursework/azure-defense-runbook.md#вибори-primary-під-час-імпорту)

The sharded and replicated variant (`deploy/docker-compose.sharded-replicated.yml`, project `cs-sharded-replicated`, port 8084) combines both. The config server is the three-member replica set `cfg-rs`. The three shards, `shard1-rs`, `shard2-rs` and `shard3-rs`, each have three data-bearing members on separate volumes (WiredTiger cache 0.25 GB per member; the whole stand uses about 7.6 GB of a 12 GB Docker VM with 100,000 documents). `deploy/mongo-sharded-replicated-init.js` is idempotent. It initiates each set, waits for one `PRIMARY` and two `SECONDARY` members, adds the shards and pre-splits `content.source_documents` on a hashed `_id`. A shard added to an existing stand (`shard3-rs` on a stand created with two shards) receives no data from the MongoDB 7 balancer, which balances by data size and only above three chunk sizes. So when a shard owns no chunk, the script cuts the hashed key space into equal ranges, one per shard, and moves them with `moveRange`, choosing the assignment that moves the least data. On the live stand this moved one third of the key space (33,457 documents) to `shard3-rs`. The donors' copies are orphans until the range deleter removes them after 15 minutes; reads through `mongos` never see them. Stopping one member of a shard triggers an election and keeps the shard writable. `GET /api/v1/distributed/routing-comparison?samples=50` reads the same random documents twice, by `_id` (one shard, `explain`: `SINGLE_SHARD`) and by `metadata.played_at` + `source_id` without the shard key (every shard, `SHARD_MERGE`), and returns p50/p95 for both with the plans; the «Розподілені запити» page shows it as «1 шард проти N шардів». The router is published on `127.0.0.1:27084` (`SHARDED_REPLICATED_MONGO_PORT`), so the live database tests can run against it with `TEST_MONGO_URL=mongodb://127.0.0.1:27084/`. Every test creates and drops its own `test_*` database. [Verification on this stand](coursework/stages/sharded-replicated-summary/results.md)

The APIs expose GET /health. On the two local sharded profiles the web proxy starts independently, so one unavailable API does not block access to other routes. Background workers serve no HTTP.

`GET /api/v1/cluster/status` reports the topology seen by the Content connection, and the UI polls it every 2.5 s on the «Журнал» page. On a replica set the endpoint calls `replSetGetStatus` with `primaryPreferred`. It returns each member's role (`PRIMARY`, `SECONDARY`, `ARBITER`, `DOWN` or a transitional state), health and replication lag in seconds behind the primary. Through `mongos` it uses `listShards` and the router's replica-set monitor (`connPoolStats`). It returns every shard and the config server set with their hosts and member roles. The router does not report lag, so lag is `null` there. Every group and the cluster as a whole get `status: ok|degraded`. A group is `degraded` when it has no primary or any member is down. `available: false` means at least one group has no primary.

## Ingestion transactions and retries

- A unique index on `idempotency_key` protects replay creation. A replay with the same key and identical source and rate returns the same ID. Different parameters cause a conflict.
- One majority transaction creates a batch and its outbox state and advances the producer offset. The batch stores the immutable source reference and stable batch ID. This keeps DB growth proportional to the number of batches as `load-cs` grows.
- The producer opens that transaction only when a light read outside a transaction (`has_due_job`, served by the partial `due_jobs` index) finds a due running job; the transaction repeats the check. An idle worker therefore issues one indexed read per poll instead of a majority transaction, and its idle poll interval backs off from 10 ms to 250 ms (reset by the first staged batch).
- A dispatcher claims a batch with a lease and publishes after the storage operation finishes. A broker confirm precedes the published marker. If the worker exits after publishing, the lease can expire and the same stable batch ID can be sent again. A completion receipt makes the retry idempotent.
- MongoDB transactions apply completion counts only once and advance the checkpoint over the contiguous completed prefix. A transient failure of MongoDB requeues the completion message. Invalid payloads use the finite retry and quarantine path.
- A replay enforces `REPLAY_MAX_OUTSTANDING` (20,000 documents by default). Completed batches receive an expiry date after confirmed completion (`REPLAY_RETENTION_DAYS`, default 7 days). Unfinished batches remain available for recovery. Job history remains until an operator clears it.
- After initialization, a complete shard outage leaves the other destinations writable until a configured budget fills. The missing destination retains its pending parts. The UI distinguishes partial reads, unavailable ledgers, and search over previously indexed data. Loss of the only replay node blocks job control. Loss of the only router blocks MongoDB access through that router. Losing one of three voting members still permits majority writes after any necessary election.

## Beanie ODM

Beanie covers the single-document paths; PyMongo keeps bulk batch transactions, the outbox claim and aggregations, where one round trip per batch matters more than model mapping.

- Content `GET /api/v1/documents/{id}` reads a published document through `CorpusDocument` (string `_id`, `content.source_documents`). [Model](../backend/content_service/infrastructure/database/models/corpus_document.py)
- Content `PATCH /api/v1/documents/{id}` edits a published `synthetic-cs` document through `CorpusDocument.find_one(...).update(..., response_type=NEW_DOCUMENT)` inside the same majority transaction that stages its `search.index` event. The `version` field is the revision: the update filter requires the version the editor opened and `$inc`s it, so a stale save matches nothing and returns HTTP 409.
- Ingestion `GET /api/v1/replays` and `GET /api/v1/replays/{id}` read job history through `ReplayJobDocument` (`ingestion.replay_jobs`, sorted by the `job_history` index). Clearing the history (`python -m ingestion_service.manage`, `purge_jobs`) counts active jobs and deletes jobs through the same model inside the fencing transaction. [Model](../backend/ingestion_service/infrastructure/database/models/replay_job_document.py)

Each repository binds its own subclass of the model with `init_beanie(..., skip_indexes=True)`; indexes stay managed by the repositories. [Beanie initialization](https://beanie-odm.dev/tutorial/initialization/)

## Template migrations

Content rejects a batch whose documents are already stored with another `snapshot_sha256` or `template_version`; the error names the migration command. After `prepare_corpus` produces a snapshot with a new template:

```sh
python tools/ops/schema_migrate.py status                       # documents per scope/template_version + migration log
python tools/ops/schema_migrate.py plan  --snapshot kaggle-cs   # dry run
python tools/ops/schema_migrate.py apply --snapshot kaggle-cs
python -m content_service.reindex                               # cs-sharded: refresh the search index
```

The migration verifies the prepared JSONL against its manifest, then rebases stored documents in chunks of 500 with unordered `bulk_write`. Each update matches the document's old snapshot fields, replaces `metadata` (and `title`/`text` unless the document has `edited_at`), records `migrated_from`/`migrated_at` and increments `version`. Runs are logged in `content.schema_migrations` under `template:<snapshot>:<template_version>:<sha prefix>`; an applied migration is not repeated and an interrupted one resumes. Documents absent from the store are left to the next replay.

<a id="transactions-and-concurrency"></a>

## Транзакційність і конкурентний запис (пункт 18)

Розділ відповідає на чотири питання викладача щодо транзакцій. Усі транзакції запису виконуються через `ClientSession.with_transaction` з `ReadConcern('snapshot')` і `WriteConcern('majority')`. Для Content це `MongoCorpusRepository._write_transaction` ([corpus_repository.py](../backend/content_service/infrastructure/database/corpus_repository.py)), для Ingestion — `MongoReplayStore._transaction` ([replay_store.py](../backend/ingestion_service/infrastructure/database/replay_store.py)). Обидві обгортки мають клієнтський ліміт `COMMIT_TIMEOUT_SECONDS = 20`. Одна транзакція Content охоплює рівно один батч (до `MAX_BATCH_DOCUMENTS = 1000` документів): документи, квитанцію, лічильник і подію outbox.

### 1. Повторний запис даних із тим самим ID

Ідемпотентність працює на двох рівнях: на рівні батча й на рівні документа.

| Що повторюється | Де перевіряється | Результат |
|---|---|---|
| Той самий `batch_id` (повторна доставка RabbitMQ, повтор після таймауту коміту) | `MongoCorpusRepository.persist_batch`: першим кроком транзакції читає `committed_batches` за `_id = batch_id` | Повертається збережений `result` без жодного запису. Лічильники й outbox не змінюються. |
| Документ із наявним `_id`, той самий snapshot і `template_version` | `persist_batch`: один `find({'_id': {'$in': ids}})` на батч, далі `require_same_snapshot` | Документ не вставляється й рахується в `duplicates`. `insert_many` отримує лише нові документи. |
| Той самий `_id` двічі в одному батчі | `persist_batch`: словник `unique` і `require_same_snapshot` для другої копії | Друга копія — дублікат, як і для вже збереженого документа. |
| Документ із наявним `_id`, але інший `snapshot_sha256` або `template_version` | `require_same_snapshot` (поля `SNAPSHOT_FIELDS`) | `ValueError` із командою `tools/ops/schema_migrate.py apply --snapshot <id>`. Уся транзакція батча відкочується, разом із новими документами з того самого батча. Брокер робить до `MAX_ATTEMPTS = 5` спроб, далі переносить повідомлення в `corpus.store.failed`, а Ingestion позначає батч і завдання як `failed`. Розбіжність усуває версійна міграція `SchemaMigrator` ([Template migrations](#template-migrations)). |
| Той самий `Idempotency-Key` запуску імпорту | `MongoReplayStore.create_job`: унікальний індекс `idempotency_key` і `request_hash` | Ідентичні параметри повертають той самий job. Інші параметри дають `Conflict` → HTTP 409. |
| Той самий батч від Ingestion | Стабільний `batch_id = uuid5(job_id, start_offset)` у `MongoReplayStore.produce` | Повторна публікація після втраченого lease несе той самий ID, тож Content поверне квитанцію. |

Повтор не порушує ні документи, ні лічильники: `counter_id(scope, batch_id)` детерміновано обирає один і той самий слот, а квитанція й інкремент комітяться в одній транзакції. Тест: `test_real_mongo_transactions_queries_idempotency_and_rollback` ([test_mongo_runtime.py](../tests/test_mongo_runtime.py)) перевіряє повтор батча, дублікат під новим `batch_id` і відкат батча з конфліктом snapshot.

### 2. Одночасний запис елементів з однаковим ID

**Імпорт (два батчі з одним `_id` одночасно).** Обидві транзакції читають snapshot, у якому документа ще немає, і обидві намагаються його вставити. WiredTiger дозволяє лише одному записувачу змінити ключ. Друга транзакція отримує `WriteConflict` (код 112) з міткою `TransientTransactionError`, і сервер її скасовує. `with_transaction` автоматично виконує колбек `persist_batch` заново з новим snapshot. Тепер документ видно, тож він потрапляє в `duplicates`. Те саме стосується двох доставок одного `batch_id`: програла вставка в `committed_batches`, а повтор знаходить квитанцію. Код 112 також входить до `TRANSIENT_CODES` у [availability.py](../backend/content_service/infrastructure/database/availability.py). Якщо повтори не вкладаються в 20 с, `StoreUnavailable` повертає повідомлення в чергу без витрати ліміту спроб. Тест `test_concurrent_batches_lose_and_duplicate_nothing` надсилає 24 батчі паралельно (кожен документ двічі, кожен третій батч ще раз): 3 000 документів, 3 000 дублікатів, точний лічильник і по одній квитанції на батч.

**Редагування (оптимістичне блокування).** `PATCH /api/v1/documents/{id}` викликає `CorpusCommandService.edit` → `MongoCorpusRepository.edit`. Через Beanie-модель `CorpusDocument` ([corpus_document.py](../backend/content_service/infrastructure/database/models/corpus_document.py)) виконується `find_one({'_id', 'version': <відкрита версія>, ...}).update({'$set': ..., '$inc': {'version': 1}})`. Із двох редакторів, що відкрили версію `n`, перший змінює її на `n+1`. Фільтр другого вже нічого не знаходить, тому `EditConflict` → HTTP 409 «Document version changed. Reopen the document before saving.». Якщо обидва оновлення фізично перетнулися, програла транзакція отримує `WriteConflict`, а її повтор теж бачить нову версію й завершується 409. Тихого перезапису немає. Подія `search.index` має `_id = index:edit:<id>:<version>` і пишеться в ту саму транзакцію. Elasticsearch зберігає `version` як зовнішню версію (`version_type=external_gte`), тож старіша подія не перекриє новішу: `DocumentIndexingService` рахує її як `stale`. Тест: `test_beanie_edit_versions_and_template_migration`.

**Міграція шаблону проти редагування.** `SchemaMigrator.apply` ([schema_migrations.py](../backend/content_service/infrastructure/database/schema_migrations.py)) оновлює документ лише тоді, коли збігаються його старі поля snapshot. Документам з `edited_at` залишаються `title`/`text`. Конкурентна правка чи повторний імпорт не будуть перезаписані застарілим значенням.

### 3. Одночасний запис елементів із різними ID

Документи з різними `_id` не конфліктують: WiredTiger блокує на рівні документа, а на шардованих стендах `content.source_documents` розподілено за хешованим `_id`. Паралельність задають:

- `CONTENT_CONCURRENCY` (за замовчуванням 4): стільки батч-транзакцій одночасно виконує один процес `content_worker` (`Broker.consume`, `prefetch_count` дорівнює цьому числу). Ролі задає `CONTENT_ROLES`: `consume` можна масштабувати, а `dispatch` має бути один.
- `REPLAY_MAX_OUTSTANDING` (20 000 документів): обмежує незавершені батчі одного завдання, тому backlog не росте необмежено.

Конфлікт можливий лише на спільних «гарячих» документах. Їх усунено так:

| Спільний ресурс | Рішення |
|---|---|
| Лічильник документів корпусу | `COUNTER_SLOTS = 64`: кожен батч інкрементує `corpus_counters` з `_id = scope#NN` (`counter_id`), а читач підсумовує слоти (`counters_by_scope`). З одним документом-лічильником 4 записувачі працювали повільніше за одного через `WriteConflict`. |
| Квитанції й outbox | Ключ — унікальний `batch_id`, тож різні батчі не перетинаються. |
| Відправка outbox Ingestion | `MongoReplayStore.dispatch` захоплює батч через `find_one_and_update` з `lease_until <= now` і ставить `lease_token` та `CLAIM_DURATION = 30 s`. Два диспетчери не візьмуть один батч, а батч упалого диспетчера повернеться після закінчення lease. |
| Checkpoint завдання | `MongoReplayStore.complete` рахує checkpoint як `start_offset` першого незавершеного батча (індекс `incomplete_checkpoint`). Батчі можуть завершуватися в будь-якому порядку, а checkpoint росте лише неперервним префіксом. |

На локальних шардованих стендах одиницею транзакції є частина пакета, адресована одному власнику діапазону. База з квитанціями, лічильниками та outbox закріплена за цим шардом. Якщо діапазон змінив власника після зчитування карти, mongos може виконати розподілену транзакцію. Для вимірювання ізоляції не переносіть чанки під час досліду.

### 4. Дедлоки та їх попередження

У класичних СУБД дедлок виникає, коли транзакції чекають блокування рядків одна одної по колу. У цій системі такий цикл неможливий:

1. **Оптимістична конкурентність WiredTiger замість песимістичних блокувань рядків.** Транзакція MongoDB не чекає на документ, змінений іншою незакоміченою транзакцією. Вона одразу отримує `WriteConflict` (112) і скасовується. Немає очікування — немає й графа очікувань. Блокування рівня колекції чи бази транзакція чекає щонайбільше `maxTransactionLockRequestTimeoutMillis` (5 мс за замовчуванням) і теж скасовується з транзієнтною міткою.
2. **Автоматичний повтор замість зависання.** `with_transaction` повторює транзієнтні помилки. Можливий livelock (багато повторів) обмежено: 64 слоти лічильника, одна транзакція на батч, обмежена кількість одночасних транзакцій (`CONTENT_CONCURRENCY`).
3. **Обмеження часу.** Клієнтський `asyncio.timeout(COMMIT_TIMEOUT_SECONDS = 20)` у `_write_transaction` і `_transaction` перериває транзакцію. Сам `with_transaction` повторює до 120 с, а без шарда займав би слот споживача стільки ж. Сервер додатково скасовує транзакції старші за `transactionLifetimeLimitSeconds` (60 с). Після таймауту Content піднімає `StoreUnavailable` і повертає повідомлення в чергу. Якщо коміт насправді відбувся, повтор знайде квитанцію.
4. **Серіалізація конфліктних адміністративних дій.** `create_job` і `purge_jobs` спершу інкрементують один документ `replay_control {_id: 'jobs'}` (`_lock_job_creation`). Конкурентні запуск імпорту й очищення історії конфліктують на цьому документі одразу на першому записі, і один із них повторюється. Тому не буде ні нового завдання, видаленого посеред створення, ні часткового очищення.
5. **Без транзакцій там, де вони не потрібні.** `produce()` відкриває транзакцію лише після того, як `has_due_job()` знайде роботу. Порожні опитування не тримають snapshot і не конкурують із записами.

### Затримки видимості даних

| Сховище | Коли зміну видно | Механізм |
|---|---|---|
| MongoDB, читання з primary (картка `GET /api/v1/documents/{id}`, транзакції, outbox, весь Ingestion) | Одразу після коміту | Коміт з `w: majority`. Документи, квитанція й слоти лічильника стають видимими атомарно. |
| MongoDB, читання з secondary (`READ_PREFERENCE=secondaryPreferred`: список документів, статистика й лічильники, профілі гравців, map-reduce, фоновий читач) | Через час реплікаційного лагу, не більше `maxStalenessSeconds=90` | Драйвер (або mongos на шардованих стендах) не обирає secondary, що відстав більше ніж на 90 с; без придатного secondary відповідає primary. Лаг кожного члена показує `GET /api/v1/cluster/status` (`lag_seconds`, лише на replica set). |
| Elasticsearch, імпорт | Через інтервал dispatcher (0,1 с) + обробку `search_worker` + `refresh_interval: 1s` | Подію `search.index` записано в транзакції батча, а dispatcher публікує її після коміту. Між MongoDB і пошуком діє eventual consistency. |
| Elasticsearch, правка документа | Одразу після індексації події | Події з `origin='edit'` пишуться з `refresh=true` (`upsert(..., visible=True)`). |
| Redis, кеш пошуку | До 1 с після індексації; до 10 хв (`CACHE_SECONDS = 600`) лише якщо інвалідація не вдалася | Після успішної індексації `RedisSearchState.invalidate` інкрементує `cs:search:generation`, і всі старі ключі стають недосяжними. Під потоком правок інкременти об'єднуються: не частіше одного на секунду (`SET NX PX 1000` на `cs:search:generation:window`), а пропущений інкремент виконується один раз після закриття вікна. TTL 10 хв — верхня межа застарілості при збої Redis. |

## Read routing and shadow reads

`READ_PREFERENCE` (default `secondaryPreferred`) and `READ_MAX_STALENESS_SECONDS` (default 90, the MongoDB minimum; `-1` disables it) are parsed by `content_service/infrastructure/database/read_preference.py`. Read-only Content adapters get `collection.with_options(read_preference=...)`: `MongoCorpusRepository.read_documents`/`read_counters`/`read_batches` (document list and its total, `/corpus/statistics`), `MongoPlayerProfiles`, `MongoDistributedAggregation` and `MongoShadowReader`. Database commands (`find` of the list, inline `mapReduce`, `explain`) pass the same `read_preference` explicitly, because `db.command` defaults to primary. Primary stays for batch and edit transactions, the outbox dispatcher, the point read of a document (it must show an edit at once) and the whole Ingestion service. On the single-member `rs0` the preference falls back to the primary.

Shadow reads: `python -m content_service.read_load` (Compose service `content_reader`) reads its target rate (0–2000 reads/s) from `content.read_workload_control`, which `PATCH /api/v1/read-load` (operator token) sets. A token bucket paces at most `READ_LOAD_CONCURRENCY` (64) concurrent reads. `ReadRequestGenerator` (domain) mixes point reads by `_id` (50 %), filtered lists (30 %), player statistics (10 %) and team statistics (10 %) over keys sampled from the corpus. A request is a repeat when its key is still among the last 1000 keys. A repeat is issued only if the repeat share of the last 1000 requests stays ≤ 20 %, and every other request takes a key outside that window, so the measured share cannot exceed 20 %. Every second the worker writes `reads_per_sec`, `repeat_ratio`, `errors`, `p50_ms` and `p95_ms` to `content.read_workload_stats` (TTL 1 h); `GET /api/v1/read-load` returns the target, the latest sample and the last 30 samples.

`GET /api/v1/cluster/status` adds `opcounters` (`query`, `insert`, `update`, `delete`, `getmore`, `command` from `serverStatus`) to every reachable replica member, through one cached direct connection per member. The «Стан кластера» panel turns two samples into operations per second: with the shadow reader running, `query` grows on SECONDARY members, while import inserts grow only on the PRIMARY (replicated writes are counted in `opcountersRepl`, not `opcounters`). Aggregations (player/team statistics) are counted under `command`, not `query`.

## Full-text search ranking and normalization

Elasticsearch index `cs-documents-v2` (alias `cs-documents`) stems title and text with `light_english` in the `cs_text` analyzer. Team, player, tournament and map names use `cs_name`, which only lowercases and folds accents. After this mapping change, run `python -m search_service.manage recreate` (it drops every index behind the alias, v1 included) and refill the index with `python -m content_service.reindex`. Results are sorted by `_score desc`. `/api/v1/search` returns hits in that order and does not return `score` or `max_score`.

`QueryNormalizationPolicy` v2 (`search_service/domain/services/query_normalization_policy.py`) builds the canonical query. It applies NFKC and `casefold()` to every script and strips punctuation only at word edges, so nicknames such as `s1mple` keep their inner characters. In the `all` and `any` modes it removes duplicate words and sorts the rest, so «Мираж Віталіті» and «Віталіті Мираж» send the same query and share one cache entry. The `phrase` and `fuzzy` modes keep word order. Redis keys `cs:search:v2:<generation>:<sha256>` hash these words, light-stemmed in the `all` and `any` modes (`LightEnglishStemmer`). Elasticsearch receives the words unstemmed, because the name fields are not stemmed.

## Live log levels

`GET /api/v1/logs?level=WARNING` returns `WARNING` and every more severe level (`ERROR`, `CRITICAL`); `exact=true` restores the exact match. The ingestion worker logs through the named `ingestion_service.worker` logger, so its records follow the runtime level of `ingestion_worker`.

`GET /api/v1/logs/stream` takes the same filters and the operator token and answers with Server-Sent Events. It first sends the last 50 matching records and then each new record within about 250 ms. When the stream is idle it sends a `: ping` comment every 15 s. Nginx serves this path without proxy buffering. The «Журнал» page reads the stream with `fetch`, because `EventSource` cannot send the `Authorization` header. If the stream breaks, the page polls `GET /api/v1/logs` every 2 s and reconnects the stream after 10 s.

At `DEBUG`, `contracts.db_tracing.MongoCommandTracer` (a `pymongo.monitoring.CommandListener`) writes one line per MongoDB command. The line has the form `Mongo find db=content collection=source_documents duration_ms=1.54 node=mongos:27017 status=ok`. Calls routed through `mongos` show the router as the node. The direct member connections used for cluster status show the shard member itself. The logger is `<service>_service.mongo`, so the level that is set for a service also applies to its tracing. At `INFO` and higher levels the listener only checks the level and stores nothing. At `DEBUG`, Search also logs each Elasticsearch call, for example `ES POST /cs-documents/_search status=200 took_ms=4 shards=1/1 failed=0 response_ms=7.2`.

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

## Лічильники колекції після SIGKILL

`$collStats.storageStats.count` і `count()` без фільтра читають метадані WiredTiger, а не самі документи. Після `shard kill` член відновлює колекцію з останньої контрольної точки, і ці метадані можуть відставати від даних. 15 грудня 2026 після репетиції захисту shard2a показував 22 703 документи замість 33 420, а map-reduce `document_types` через це давав 98 353 замість 100 000. Звичайні запити (`countDocuments`, читання за `_id`) повертали правильні дані.

Тому `cs_ops.py shard start` після старту чекає, поки член стане PRIMARY або SECONDARY, і запускає на ньому `validate` для `content.source_documents`. Команда перераховує записи й переписує метадані. Пропустити крок можна прапорцем `--no-validate`, а вручну його виконують так:

```sh
docker compose -f deploy/docker-compose.sharded-replicated.yml --env-file .env exec -T shard2a \
  mongosh --quiet --port 27018 --eval "db.getSiblingDB('content').runCommand({validate: 'source_documents'})"
```

## Фінальна звірка (14 грудня 2026)

Стенд `cs-sharded-replicated` (порт 8084) зі 100 000 документів пройшов повний `pytest` з усіма змінними стенда: 289 passed, 0 skipped за 489,8 с ([зведення](coursework/stages/final-report/pytest-summary.md)). Після прогону кожен шард має PRIMARY і два SECONDARY.

Ступінчастий запис `tools/load/write_read_ramp.py` (10, 50, 100, 200, 400, 800 док/с і MAX по 45 с) при сталому фоновому читанні 100 чит/с дав такі результати ([JSON](coursework/stages/final-report/write-read-ramp.json), [графік](coursework/stages/final-report/write-read-ramp.png)):

| Ціль, док/с | Записано, док/с | Коміт батча p50 / p95, мс | Читання p50 / p95, мс | Backlog |
|---|---:|---|---|---:|
| без запису | — | — | 3,6 / 12,8 | — |
| 10 | 10,0 | 141 / 306 | 11,3 / 50,7 | 197 |
| 100 | 88,0 | 296 / 485 | 8,0 / 42,8 | 6 585 |
| 400 | 237,3 | 300 / 440 | 6,1 / 37,8 | 20 020 |
| MAX | 541,0 | 414 / 560 | 5,6 / 28,7 | 20 000 |

У замірі до поділу пакетів за напрямами з 200 док/с записаний темп відстає від цілі. Розмір батча дорівнює `target_rate // 10`, тож батчі малі, а розподілена транзакція одного батча займає близько 300 мс при `CONTENT_CONCURRENCY = 4`. Backlog досягає `REPLAY_MAX_OUTSTANDING` на кроці 400. Помилок читання не було, повторів не більше 18,2 %. `cs_ops.py verify` знайшов усі 66 558 підтверджених документів, після чого `purge` видалив `load-cs`.

Вузькі місця за шарами, пошук (33,7 зап/с за формулою проти 30 на практиці) і порівняння 1 проти 3 шардів наведено в [bottlenecks-summary/results.md](coursework/stages/bottlenecks-summary/results.md). Відповідність кожній вимозі методичних вказівок — у [матриці трасування](coursework/requirements-traceability.md).

## Laptop

For a fresh, isolated 3×3 demonstration, use the same `.env` as above. Stop any stand already using the loopback ports. Set the following values in a separate test env file if reproducing the short overflow experiment. Keep the application token private.

```dotenv
REPLAY_BATCH_SIZE=90
REPLAY_WINDOW=450
REPLAY_LANE_LIMIT=1500
REPLAY_GLOBAL_LIMIT=4500
REPLAY_MAX_OUTSTANDING=3000
QUEUE_LIMIT=128
LOAD_DOCUMENTS=50000
```

```powershell
$stack = @('compose', '-p', 'cs-laptop', '--env-file', '.env', '-f', 'deploy/docker-compose.sharded-replicated.yml', '-f', 'deploy/docker-compose.laptop.yml')
docker @stack --parallel 2 up --build -d
docker @stack ps -a
# Check /api/v1/cluster/status for all three primaries, six secondaries and cfg-rs.
# Open http://127.0.0.1:8084 and import kaggle-cs, then synthetic-cs.
# After the demonstration, preserve the data with docker @stack stop -t 40.
```

The overlay keeps the topology, limits each data member and replay-rs to a 32 MiB WiredTiger cache and each config member to 64 MiB, and requests 128 MiB oplogs for fresh replica sets. These cache sizes exclude connections, JavaScript, filesystem cache and other overhead. The laptop override caps source batches at 90 documents, schedules one batch per second at paced rates up to that cap, and limits the reader to eight concurrent requests. Elasticsearch uses a 192 MiB heap. A trial with swap disabled for that container coincided with severe memory pressure after the host resumed from sleep. The override now leaves swapping available. Direct batch calls and the consumer both use `CONTENT_CONCURRENCY` independently per destination. See the [live 3×3 rehearsal](coursework/stages/resilience-summary/live/results.md) for the isolated file fixture and the mixed load test. RabbitMQ uses two Erlang schedulers. Each write queue has one consumer slot. The application processes retry failed starts up to three times. The infrastructure services do not restart automatically. Run `docker @stack up -d` to resume. The broker uses a fixed hostname for its node identity. Use fresh volumes for the profile. Drain and back up an existing broker before changing its node name.

MongoDB member and router probes check TCP. The cluster initializer checks MongoDB commands and elections. Replay checks writability during startup before switching to TCP for the lifetime of that container. The laptop broker probe checks its AMQP listener. Check actual delivery, the cluster panel and the queue counters before declaring the system ready.

On a 3.3 GiB WSL guest, avoid overlapping corpus preparation, imports, database tests and full-corpus JavaScript aggregation. Wait for zero backlog and 100,000 indexed documents first. If memory remains tight, pause new imports and stop idle `ingestion_api ingestion_worker content_worker` for the read-only aggregation exercise. Start them again before continuing. The profile does not guarantee enough headroom for a video call. See the [measured limits and recovery tests](coursework/stages/resilience-summary/replicated/results.md).
