# Load measurements

Questions answered by the scenarios in `scenarios/`:

| Scenario | Question |
|---|---|
| `E1-ordered`, `E1-random` | Does the write speed fall with time, when, and how do ordered IDs, indexes (`reset --lean-indexes`) and cache size change it? |
| `E2-pause`, `E2-restart`, `E2-purge` | After a slowdown: does a pause, a cold restart or deleting half of the data bring the speed back? |
| `E3-nodes` | One node against three (`--shards 1` with `WT_CACHE_GB=3` and `1`, `--shards 3` with `WT_CACHE_GB=1`) |
| `E2-30min-pause` | One continuous 30-minute MAX phase, then a drained pause and a 75-second restart on the same data. |
| `E2-local-pause`, `E3-local-single` | Short checks with matching 75-second first phases for the three- and one-shard stands. |

```sh
python tools/ops/cs_ops.py up
python tools/ops/cs_ops.py reset --yes                  # every run starts empty
python tools/load/host_probe.py artifacts/load/E1-host.csv &   # macOS: thermal state, load, free disk
docker compose -f deploy/docker-compose.sharded.yml --env-file .env run --rm loadtest \
    python tools/load/run.py tools/load/scenarios/E1-ordered.yaml --out /out/E1-ordered
python -m venv .venv-load && .venv-load/bin/pip install -r requirements-load.txt   # charts only
.venv-load/bin/python tools/load/report.py artifacts/load/E1-ordered artifacts/load/E1-random --out artifacts/load/report
```

For the one-shard stand use `python tools/ops/cs_ops.py --shards 1 up` and run the measurement with
`SHARDS=shard1 docker compose -p cs-single -f deploy/docker-compose.sharded.yml --env-file .env run --rm loadtest ...`.

- The speed is the change of the committed counters in MongoDB per second, not the broker rate.
- The runner waits for Ingestion health before starting the replay, so application startup time stays outside the write phase.
- A missing counter sample is marked with `counter_error`. The next available sample measures the average change across the gap.
- `progress.jsonl` preserves samples during the run. Use the Compose mount at `/out` to keep it on the host even if the Docker session ends before `summary.json` is written.
- A slowdown means: the 60-second median stays below 80 % of the median of minutes 2–5 for at least two minutes.
- The job is cancelled at the end; runs without deletion finish with `verify` (exit code 1 on any loss).
- A temporary connection failure while polling job state is recorded as `status_retry`. Persistent failures and failed verification remain visible in `summary.json`.
- `restart_shards` uses the `shutdown` command and relies on `restart: unless-stopped`.
- One laptop shares its disk and CPU between all shards, and a fanless one throttles: read the results together with the host probe.

## Full-text search and concurrent edits

Load the factual and prepared synthetic corpora on the isolated sharded stand. Measure the same query mix through the web port with warm Redis and with the cache bypassed. Run the same commands while `load-cs` is writing in MAX for the under-load comparison.

```sh
python tools/load/search_latency.py --rps 12 --seconds 45 --out artifacts/load/search-cache.json
python tools/load/search_latency.py --rps 12 --seconds 45 --engine-only --out artifacts/load/search-engine.json
python tools/load/search_latency.py --url http://127.0.0.1:8084 --ramp --rps 10 --step 10 --step-seconds 20 --threshold-ms 100 --engine-only --out artifacts/load/search-ramp.json
```

The query stream draws from more than 100 base phrases (teams, players, tournaments, maps) and about 2 000 combinations of them; at most 20 % of requests repeat a phrase already sent in the run (`repeat_share` in the result). Latency is measured from the scheduled send time, so client-side queueing is counted. `--ramp` raises the rate by `--step` every `--step-seconds` and stops at the first step whose p95 exceeds `--threshold-ms` (or that has errors); `max_rps_under_threshold` is the last rate that stayed under it.

For the modification comparison start with an empty `load-cs` corpus on the test stand. Both runs use the regular import path. The edit run calls the same versioned document endpoint as the UI, using prepared synthetic documents.

```sh
python tools/load/edit_workload.py --seconds 75 --out artifacts/load/edits-baseline.json
python tools/ops/cs_ops.py purge --dry-run
python tools/ops/cs_ops.py purge --percent 100 --yes
python tools/load/edit_workload.py --seconds 75 --edits-rps 12 --out artifacts/load/edits-concurrent.json
```

On the sharded stand, `reset` recreates the Elasticsearch index, invalidates stored search responses, and clears recent queries in Redis. `purge` acts on generated load documents.

## Профіль вузьких місць (`bottlenecks.py`, стенд `cs-sharded-replicated`)

Кожен шар вимірюється всередині мережі Docker (`docker exec -i <контейнер> python -`), тому переадресація портів Windows → WSL не потрапляє в результат. Результати пишуться в `docs/coursework/stages/bottlenecks-summary/`.

```sh
python tools/load/bottlenecks.py redis        # redis-benchmark (loopback і мережа Docker) + redis-py GET реальних ключів кешу
python tools/load/bottlenecks.py generator    # генератор load-cs і JSON-серіалізація батчів на одному ядрі
python tools/load/bottlenecks.py rabbitmq     # persistent publish із confirms (1 і 4 видавці) та consume з ack
python tools/load/bottlenecks.py shard-write --shards 1 --cache-mb 768 --seconds 360
python tools/load/bottlenecks.py shard-write --shards 3 --cache-mb 256 --seconds 360
python tools/load/bottlenecks.py pipeline --idle-seconds 60 --seconds 240 --reader-rate 200
```

`shard-write` пише в тимчасову базу `bench_write_<n>s` (видаляється наприкінці) транзакціями по 500 документів із `w:majority`, як Content, і копіює індекси `content.source_documents`. Порівняння 1 і 3 шардів іде з однаковим сумарним кешем на шляху запису: 3 члени × 768 МБ проти 9 членів × 256 МБ. Кеш змінюється під час роботи через `wiredTigerEngineRuntimeConfig`, після прогону повертається 256 МБ. `pipeline` вмикає `content_reader`, знімає затримки читання без запису і під MAX-імпортом `load-cs`, а потім скасовує задачу й повертає темп читання на 0. Згенеровані документи після прогону видаляє `cs_ops.py --file deploy/docker-compose.sharded-replicated.yml --url http://127.0.0.1:8084 purge --percent 100 --yes`.
