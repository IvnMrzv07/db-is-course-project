# Приклади логів INFO, DEBUG, WARNING і ERROR

Записи взято 14 грудня 2026 року зі стенда `cs-sharded-replicated` через `GET /api/v1/logs?level=…&exact=true` і з файлів `/runtime-logs/<service>.<host>.1.jsonl`. Ідентифікатори не змінено. Повний вивід API лежить в `artifacts/log-examples.json` (локально, git його ігнорує).

## Налаштування

Базовий рівень задає [`deploy/config/runtime-logging.yaml`](../../../../deploy/config/runtime-logging.yaml) (`root: INFO`, `httpx: WARNING`). Рівень сервісу змінюється на ходу: `PATCH /api/v1/logs/{service}/level` пише файл `<service>.level` у спільний том, і процес перечитує його без перезапуску. Для прикладів DEBUG ми ввімкнули `DEBUG` для `content_api` і `search_api`, виконали два пошуки й один список документів, а потім повернули `INFO`.

## INFO: корисна статистика

```
2026-12-14T19:26:18.845Z content_worker INFO corpus_command_service
  Committed batch=7bc00f97-40e3-5f37-8997-10bff5752144 job=2a377cda-5b5e-453a-92f2-c09654ebac5d documents=30 inserted=30 duplicates=0 elapsed_ms=472.8
2026-12-14T19:26:18.858Z ingestion_worker INFO replay_store
  Completed batch=a1b2e931-90b3-5016-952f-5f06c5d54e44 job=2a377cda-5b5e-453a-92f2-c09654ebac5d checkpoint=19590 status=running
2026-12-14T13:36:35.159Z search_api INFO full_text_search_service
  Search q='FURIA Esports Inferno' mode=all status=found results=79 cache_hit=False elapsed_ms=65.2
2026-12-14T13:36:35.087Z search_api INFO full_text_search_service
  Search q='BetBoom Team StarLadder Budapest Major 2025' mode=all status=empty results=0 cache_hit=False elapsed_ms=24.6
2026-12-14T12:57:29.970Z ingestion_api INFO replay_operations
  Replay job=500961ef-6272-4956-9fca-dcc8084c740c write rate changed to 500 documents/s
```

## DEBUG: трасування БД і час кожної ноди

`MongoCommandTracer` ([`contracts/db_tracing.py`](../../../../backend/contracts/db_tracing.py)) пише кожну команду MongoDB з колекцією, тривалістю й вузлом, `elasticsearch_trace()` — кожен запит до ES з `took`, кількістю шардів і повним часом відповіді.

```
2026-12-14T19:26:10.915Z content_api DEBUG content_service.mongo
  Mongo find db=content collection=source_documents duration_ms=22.21 node=mongos:27017 status=ok
2026-12-14T19:26:10.956Z content_api DEBUG content_service.mongo
  Mongo aggregate db=content collection=source_documents duration_ms=60.93 node=mongos:27017 status=ok
2026-12-14T19:26:10.975Z content_api DEBUG content_service.mongo
  Mongo aggregate db=content collection=committed_batches duration_ms=9.40 node=mongos:27017 status=ok
search_api DEBUG search_service.elasticsearch
  ES POST /cs-documents/_search status=200 took_ms=101 shards=1/1 failed=0 response_ms=109.0
search_api DEBUG search_service.elasticsearch
  ES GET /_cluster/health status=200 took_ms=- response_ms=46.1
```

## WARNING: те, що має насторожити

Під час перезапуску PRIMARY шардів тестом `RUN_STACK_TESTS` воркер Ingestion не встиг закомітити підтвердження за 20 с (`COMMIT_TIMEOUT_SECONDS`) і повернув його в чергу. Лічильник спроб повідомлення при цьому не зменшується.

```
2026-12-14T19:32:26.673Z ingestion_worker WARNING ingestion_service.infrastructure.messaging.runtime_broker
  Replay store unavailable, completion requeued queue=corpus.completed id=e77fd85c-ad92-5044-a6e2-2b7f90e4eaa6: No replay commit within 20 s
```

## ERROR: критичні збої

Під час виборів нового PRIMARY диспетчер outbox і фоновий читач втратили з'єднання. Обидва процеси не впали: диспетчер лишив подію в outbox для повтору, читач повторив раунд. Логер обрізає повідомлення до 2 200 символів, тому кінця трасування в записі немає.

```
2026-12-14T19:12:36.358Z content_dispatcher ERROR __main__
  Content outbox dispatch failed; retained for retry
  Traceback (most recent call last):
    File "/app/backend/content_service/worker.py", line 51, in dispatch
      sent = await dispatch_once(repository, broker.publish)
  …
2026-12-14T19:12:37.715Z content_reader ERROR __main__
  Shadow read control/metrics round failed; retrying
  Traceback (most recent call last):
    File "/app/backend/content_service/read_load.py", line 78, in report
      rate = (await self.control.target_rate())['target_rate']
  …
```
