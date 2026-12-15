# Матриця трасування вимог

Джерело вимог — [`coursework-requirements.pdf`](../../coursework-requirements.pdf): розділи 1–4, таблиця оцінювання і бонуси. Кожен рядок веде від вимоги до коду, тесту й доказу. Розділи звіту вказано за структурою `Звіт з курсової роботи Кіберспортивні турніри та гравці.docx` (за ДСТУ 3008:2015: вступ, розділи 1–7, висновки, перелік джерел посилання і додаток А). Звірку виконано 14 грудня 2026 року на стенді `cs-sharded-replicated` (порт 8084, три шарди по три члени, 100 000 документів).

Позначки стану: **так** — реалізовано й перевірено на стенді; **частково** — реалізовано з названим обмеженням.

## Розділ 1. Архітектура та технологічні варіанти

| № | Вимога | Код | Тест | Доказ | Звіт | Стан |
|---|---|---|---|---|---|---|
| 1.0 | Модульний застосунок, гексагональна архітектура, CQRS, сучасний фреймворк, asyncio | `backend/*_service/{domain,application,infrastructure,presentation}`, `application/services/commands` і `queries`, FastAPI, `pymongo.AsyncMongoClient`, Beanie, `aio-pika` | [`test_architecture.py`](../../tests/test_architecture.py): `test_inward_dependencies_and_no_cross_service_imports`, `test_cqrs_is_present_in_every_service`, `test_every_composition_root_builds_without_external_services` | [діаграма класів](../diagrams/images/stage5-class-architecture.png), [service-structure.md](../service-structure.md) | 3.1 | так |
| 1.1 | Генератор або файл, темп від 10 до 500–5 000 док/с, даних на 30 хв під MAX | Шлях А: [`prepare_corpus.py`](../../backend/ingestion_service/infrastructure/datasets/prepare_corpus.py) (Kaggle + SDV); шлях В: [`load_generator.py`](../../backend/ingestion_service/infrastructure/datasets/load_generator.py) (`load-cs`, до `LOAD_DOCUMENTS` = 20 млн); темп 10–100 000 або MAX: [`rate_controller_adapter.py`](../../backend/ingestion_service/infrastructure/pacing/rate_controller_adapter.py) | `test_high_load.py::test_rates_and_batch_sizes`, `::test_generated_documents_are_reproducible_unique_and_consistent`, `test_corpus_runtime.py::test_operator_auth_and_rate_bounds` | [30-хв MAX, 1 733 500 док.](stages/mongo-only-summary/results.md), [генератор 1 584 док/с](stages/bottlenecks-summary/generator.json) | 4.2, 6.4 | так |
| 1.2а | Основне NoSQL-сховище, шардинг щонайменше на 3 ноди | `content.source_documents`, `{_id: 'hashed'}`, [`mongo-sharded-replicated-init.js`](../../deploy/mongo-sharded-replicated-init.js) | `test_mongo_runtime.py::test_hashed_shard_key_routes_one_document_to_one_shard_and_spreads_a_batch` | розподіл 33 457 / 33 123 / 33 420, [sharding-summary](stages/sharding-summary/results.md) | 3.3 | так |
| 1.2б | Репліки проти втрати даних | `shard1-rs`…`shard3-rs` і `cfg-rs` по 3 члени, [`docker-compose.sharded-replicated.yml`](../../deploy/docker-compose.sharded-replicated.yml) | `test_operations.py::test_sharded_replicated_stand_has_three_member_replica_sets_and_healthchecks`, `test_mongo_runtime.py::test_secondary_preferred_reads_reach_shard_secondaries_and_the_point_read_stays_on_primary` | [вибори PRIMARY 7,62 с](stages/mongo-only-summary/results.md#вибори-primary-на-трьох-репліках), [три хости](stages/bottlenecks-summary/three-host-simulation.json) | 3.3, 5.5 | так |
| 1.2в | Пошуковий рушій з інвертованим індексом | [`elasticsearch_documents.py`](../../backend/search_service/infrastructure/search/elasticsearch_documents.py), індекс `cs-documents-v2` | `test_search_service.py::test_search_body_filters_highlight_and_facets`, `::test_index_v2_stems_text_but_not_names` | [search-summary](stages/search-summary/results.md) | 4.6 | так |
| 1.2г | Кеш Redis, нормалізація: нижній регістр, сортування слів; бонус — стемінг | [`redis_search_state.py`](../../backend/search_service/infrastructure/cache/redis_search_state.py), [`query_normalization_policy.py`](../../backend/search_service/domain/services/query_normalization_policy.py), [`light_stemmer.py`](../../backend/search_service/domain/services/light_stemmer.py) | [`test_query_normalization.py`](../../tests/test_query_normalization.py) (кирилиця, NFKC, стемінг), [`test_search_cache.py`](../../tests/test_search_cache.py) | [API з теплим кешем 110 RPS](stages/bottlenecks-summary/search-ramp-warm-cache.json) | 4.6 | так; стемінг лише англійський (корпус англомовний) |
| 1.3а | UI: слайдер або поле темпу запису | [`main.tsx`](../../frontend/src/main.tsx) `RateField` (логарифмічний `range` 10–100 000 + поле), `PATCH /api/v1/replays/{id}/rate` | `test_corpus_runtime.py::test_operator_auth_and_rate_bounds` | [знімок моніторингу](stages/final-report/ui/monitoring-top.png) | 4.2 | так |
| 1.3б | Повзунок темпу фонового читання, ≤ 20 % повторів | [`ShadowRead.tsx`](../../frontend/src/ShadowRead.tsx), [`read_load.py`](../../backend/content_service/read_load.py), [`read_workload.py`](../../backend/content_service/domain/services/read_workload.py) | `test_read_workload.py::test_repeat_share_never_exceeds_20_percent_on_10000_requests`, `::test_read_load_api_validation_and_operator_token` | [знімок](stages/final-report/ui/shadow-read.png): 145,7 чит/с, 18 %, 0 помилок | 4.3 | так |
| 1.3в | Статистика збору в реальному часі: переглянуті ресурси, збережені документи; швидкість через звернення до БД | лічильники `attempted`, `inserted` у `replay_jobs`; `durable_documents_per_second` з `content.corpus_counters` і `committed_batches`; [`Sparkline.tsx`](../../frontend/src/Sparkline.tsx) | `test_corpus_runtime.py`, `test_mongo_replay_runtime.py::test_replay_controls_out_of_order_completion_and_restart` | [спарклайни](stages/final-report/ui/sparklines.png) | 4.2 | так |
| 1.3г | Останні пошукові запити та статус «Знайдено» / «Пусто» | `cs:search:recent` у Redis, `GET /api/v1/search/recent`, [`Operations.tsx`](../../frontend/src/Operations.tsx) | `test_defense_features.py::test_found_empty_cache_and_request_history_are_independent_of_transport` | [знімок](stages/final-report/ui/recent-searches.png) | 4.6 | так |
| 1.3д | Опції предметної області (варіант 28) | [`Competitions.tsx`](../../frontend/src/Competitions.tsx), [`PlayerProfiles.tsx`](../../frontend/src/PlayerProfiles.tsx), [`tournament_statistics.py`](../../backend/content_service/infrastructure/database/tournament_statistics.py) | [`test_tournaments_and_routing.py`](../../tests/test_tournaments_and_routing.py), `test_player_profiles.py` | [турнір](stages/final-report/ui/tournament.png), [команда](stages/final-report/ui/team.png) | 2.4, 4.4 | частково: ролі гравців і призові відсутні в джерелі |
| 1.4 | Логування ERROR/WARNING/INFO/DEBUG через конфігурацію; DEBUG — трасування БД і час кожної ноди | [`runtime-logging.yaml`](../../deploy/config/runtime-logging.yaml), [`live_logs.py`](../../backend/contracts/live_logs.py), [`db_tracing.py`](../../backend/contracts/db_tracing.py) | `test_live_tracing.py::test_mongo_tracer_logs_command_collection_duration_and_node_at_debug`, `test_runtime_refinements.py::test_level_filter_selects_level_and_above` | [приклади логів](stages/final-report/log-examples.md) | 4.8, 5.2 | так |
| 1.5а | Тест запису: серіалізація, шард-ключ, потрібний шард, без втрат | — | `test_mongo_runtime.py::test_hashed_shard_key_routes_one_document_to_one_shard_and_spreads_a_batch` | [прогін pytest](stages/final-report/pytest-summary.md) | 5.1 | так |
| 1.5б | Позитивний тест пошуку за унікальним маркером | — | `test_search_service.py::test_stand_search_finds_a_freshly_edited_marker_and_highlights_it` | те саме | 5.1 | так |
| 1.5в | Негативний тест: відсутній маркер → порожня відповідь, не 500 | — | `test_search_service.py::test_stand_search_for_a_missing_marker_is_an_empty_200` | те саме, [знімок UI](stages/final-report/ui/search-empty.png) | 5.1 | так |

## Розділ 2. Продуктивність і вузькі місця

| № | Вимога | Інструмент | Доказ | Звіт | Стан |
|---|---|---|---|---|---|
| 2.А | Для кожного компонента визначити тип обмеження (I/O, CPU, мережа) | [`tools/load/bottlenecks.py`](../../tools/load/bottlenecks.py) | [профіль шарів](stages/bottlenecks-summary/results.md#профіль-шарів) | 6.1 | так |
| 2.Б | Діаграма пропускної здатності від найвужчого до найширшого місця | [`layer_funnel.py`](../../tools/load/layer_funnel.py) | [layer-throughput.png](stages/final-defense/layer-throughput.png) | 6.1 | так |
| 2.В | Стратегії розширення кожного вузького місця | — | [results.md](stages/bottlenecks-summary/results.md), звіт 7.6 | 6.6 | так |
| 2.Г | Графіки RPS і затримки від 10 RPS: запис і читання під записом, пошук | [`write_read_ramp.py`](../../tools/load/write_read_ramp.py) (10 → 800 док/с і MAX, читач 100 чит/с), [`search_latency.py`](../../tools/load/search_latency.py), [`report_charts.py`](../../tools/load/report_charts.py) | [write-read-ramp.png](stages/final-report/write-read-ramp.png) і [JSON](stages/final-report/write-read-ramp.json): p95 читання 38–51 мс під записом проти 12,8 мс без нього; [search-latency-rps.png](stages/final-report/search-latency-rps.png) | 5.4 | так; записаний темп відстає від цілі з 200 док/с (6.1) |

## Розділ 3. Таблиця оцінювання

| Пункт | Вимога | Чим закрито | Звіт | Стан |
|---|---|---|---|---|
| 1.1 (30) | Обґрунтована комбінація БД під запити | MongoDB (картка за `_id`, фільтри, агрегації), Elasticsearch (повний текст), Redis (кеш і історія), RabbitMQ (доставка); PostgreSQL і Neo4j відхилено з аргументами | 3, 4.1, 7 | так |
| 1.2 (5) | Кеш Redis з нормалізацією (відмінки, переставлені слова) | `QueryNormalizationPolicy` v2: NFKC, casefold, сортування унікальних слів будь-якої абетки, `LightEnglishStemmer` | 4.6 | так |
| 1.3 (5) | Шардинг основної БД на ≥ 3 ноди за ключем | `{_id: 'hashed'}`, 3 шарди, рівні діапазони через `moveRange` | 3.3 | так |
| 2 (15) | Підсвічування, сніпети; latency < 100 мс під ≥ 10 RPS | `highlight` 160 символів, `no_match_size: 240`; ES без кешу 30 RPS за p95 96 мс; змішаний потік 30 RPS за p95 92,9 мс; кеш 110 RPS за p95 32,7 мс | 4.6, 5.4, 6.2 | так; під MAX-записом p95 пошуку вищий (5.4) |
| 3 (15) | Реактивний UI зі статистикою й керуванням темпом | опитування 1–2,5 с, SSE для логів, слайдери запису й читання | 4.2, 4.3, 4.8 | так |
| 4 (30) | Чиста архітектура, тести запису й пошуку, гнучке логування | архітектурні тести, 289 тестів, YAML-рівні й зміна рівня без перезапуску | 3.1, 5.1, 5.2 | так |

## Додаткові вимоги (бонуси)

| № | Вимога | Чим закрито | Доказ | Звіт | Стан |
|---|---|---|---|---|---|
| Б1 | Реплікація: кількість нод, поділ читання/запису, тип реплікації, падіння ноди | 3 члени на набір (більшість 2 з 3), запис на PRIMARY з `w:majority`, читання `secondaryPreferred` з `maxStalenessSeconds=90`, асинхронний oplog | `test_secondary_preferred_reads_…`, [opcounters у «Стані кластера»](stages/final-report/ui/cluster-status.png), [вибори](stages/mongo-only-summary/results.md) | 3.3, 5.5 | так |
| Б2 | Брокер повідомлень між генератором і БД | RabbitMQ: `corpus.store`, `corpus.completed`, `search.index`; outbox в обох сервісах | `test_mongo_replay_runtime.py::test_max_backpressure_and_recovery_after_publish_failure` | [RabbitMQ 136 513 док/с](stages/bottlenecks-summary/rabbitmq.json) | 4.4, 5.7 | так |
| Б3 | Стрімінг логів у реальному часі | `GET /api/v1/logs/stream` (SSE), `LogFollower` 250 мс, nginx `proxy_buffering off` | `test_live_tracing.py::test_stream_endpoint_sends_backlog_then_new_records` | [знімок «Наживо (SSE)»](stages/final-report/ui/live-logs.png) | 5.8 | так |
| Б4 | Модифікація даних під час активного запису | `PATCH /api/v1/documents/{id}` з `version` (Beanie), 409 на застарілу версію | `test_stack_integration.py`, [1 256 правок під MAX](stages/final-defense/edits-concurrent.json) | 4.7, 5.4 | так |
| Б5 | Робота на кількох комп'ютерах | [`deploy/three-host`](../../deploy/three-host/README.md), профіль `sharded-replicated` | [репетиція з трьома мережевими просторами](stages/bottlenecks-summary/three-host-simulation.json) | 3.3, 5.5 | частково: на справжніх VM Azure не запускалося |
| Б6 | Advanced: > 3 БД, UI з графіками, асинхронний стек | MongoDB + Elasticsearch + Redis (+ RabbitMQ); спарклайни; FastAPI + asyncio + `AsyncMongoClient` + `aio-pika` | [знімки UI](stages/final-report/ui/) | 4.1, 4.2 | так; краулера немає (обрано шляхи А і В) |

## Розділ 4. Структура звіту

| № | Обов'язковий розділ | Розділ звіту |
|---|---|---|
| 1 | Титульний лист, зміст, мапінг завдань семестру | титул, зміст, розділ 1 (таблиця 1.1) |
| 2 | Вступ: актуальність, мета, задача, предмет, варіант | ВСТУП (без номера за ДСТУ 3008:2015) |
| 3 | Предметна область, основні й супутні елементи | 2 |
| 4 | Схема модулів UI → Backend → Cache → DBs; топологія нод, шардів, маршрути читання/запису | 3.2, 3.3 (рисунки 3.2–3.4) |
| 5 | Стек, генератор і темп з UI, оптимізація пошуку і Redis | 4.1–4.6 |
| 6 | Тести (знімки), логи INFO/DEBUG/ERROR, ризики, навантаження від 10 RPS для запису й читання під записом, відключення шарда | 5.1–5.5 |
| 7 | Лійка, теоретична і практична швидкість пошуку, 1 проти 3 шардів, спад з часом, пауза, стратегії, відключення шарда | 6.1–6.6 |
| 8 | Відхилені рішення | 7 |
| 9 | Висновки | ВИСНОВКИ (без номера), далі ПЕРЕЛІК ДЖЕРЕЛ ПОСИЛАННЯ |
