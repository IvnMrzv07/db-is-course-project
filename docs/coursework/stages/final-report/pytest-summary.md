# Прогін pytest на `cs-sharded-replicated`, 14 грудня 2026 року

Результат: **289 passed, 0 skipped, 0 failed** за 489,8 с (8 хв 9 с). Повний вивід `pytest -v --durations=0 -rs` — у [pytest-full.txt](pytest-full.txt), протокол Compose-перевірки — у [compose-check.json](compose-check.json).

## Середовище

Windows 11, Docker Desktop 29.9.3 (WSL2, 12 ядер, 11,6 ГБ), Python 3.14 з `.venv` і окремим каталогом пакетів (`beanie`, `redis`) у `PYTHONPATH`. Змінні стенда (повний список — у CLAUDE.md):

```text
TEST_MONGO_URL=mongodb://127.0.0.1:27084/
TEST_SHARD_HOSTS=shard1a:27018=127.0.0.1:27185,…,shard3c:27018=127.0.0.1:27193   (9 членів)
SHARDED_BASE_URL=http://localhost:8084   SHARDED_EXPECTED_SHARDS=3
RUN_SEARCH_STACK_TESTS=1                 SEARCH_STAND_URL=http://localhost:8084
RUN_STACK_TESTS=1                        TEST_BASE_URL=http://localhost:8084
COMPOSE_FILE=deploy/docker-compose.sharded-replicated.yml   COMPOSE_PROJECT_NAME=cs-sharded-replicated
TEST_STACK_DB_SERVICES="mongos shard1a shard2a shard3a"
```

`RUN_STACK_TESTS` перезапускає воркери, `mongos` і PRIMARY трьох шардів. Після прогону стан кластера `ok` на всіх трьох шардах, у корпусі 100 000 документів.

## Тести, яких вимагає методичка

| Вимога | Тест | Час |
|---|---|---:|
| Запис: серіалізація, шард-ключ, потрібний шард, без втрат | `test_mongo_runtime.py::test_hashed_shard_key_routes_one_document_to_one_shard_and_spreads_a_batch` | 4,75 с |
| Пошук, позитивний: документ з унікальним маркером знайдено | `test_search_service.py::test_stand_search_finds_a_freshly_edited_marker_and_highlights_it` | 12,62 с |
| Пошук, негативний: відсутній маркер → порожня відповідь 200 | `test_search_service.py::test_stand_search_for_a_missing_marker_is_an_empty_200` | 2,08 с |
| Реплікація: читання на SECONDARY, точкове читання на PRIMARY | `test_mongo_runtime.py::test_secondary_preferred_reads_reach_shard_secondaries_and_the_point_read_stays_on_primary` | 4,84 с |
| Наскрізний імпорт, дублікати, пауза, перезапуски, збереження | `test_stack_integration.py::test_real_import_search_duplicates_pause_restart_and_persistence` | 208,20 с |

## Розподіл за файлами

| Файл | Тестів |
|---|---:|
| `test_search_service.py` | 47 |
| `test_high_load.py` | 42 |
| `test_distributed_aggregation.py` | 28 |
| `test_corpus_runtime.py` | 28 |
| `test_synthetic_corpus.py` | 26 |
| `test_read_workload.py` | 17 |
| `test_tournaments_and_routing.py` | 12 |
| `test_operations.py` | 12 |
| `test_load_tools.py` | 12 |
| `test_live_tracing.py` | 11 |
| `test_architecture.py` | 10 |
| `test_query_normalization.py` | 8 |
| `test_runtime_refinements.py` | 7 |
| `test_search_cache.py` | 5 |
| `test_pipeline_runtime.py` | 5 |
| `test_mongo_runtime.py` | 5 |
| `test_replay_history_import.py` | 4 |
| `test_defense_features.py` | 4 |
| `test_mongo_replay_runtime.py` | 3 |
| `test_player_profiles.py` | 2 |
| `test_stack_integration.py` | 1 |
| **Разом** | **289** |
