---
name: edge-playwright
description: UI smoke testing and report screenshots through the already installed system Microsoft Edge (Playwright channel="msedge", no Chromium download). Use when asked to check the React UI on a stand (default http://localhost:8084), look for JS console errors, click through all tabs, or take PNG screenshots of the UI for the report.
---

# UI-перевірка через системний Edge

Playwright на цій машині не може завантажити Chromium (DNS для `cdn.playwright.dev` не працює), тому використовуємо встановлений Edge: `pw.chromium.launch(channel="msedge")`.

## Підготовка

- Edge: `C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe`.
- Пакет `playwright` стоїть у глобальному `python` (3.14). Якщо його немає:
  `$env:PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD='1'; python -m pip install playwright`. Не запускай `playwright install`.
- Стенд має працювати. Перевір `curl -s http://localhost:8084/api/v1/cluster/status` або `docker compose -p cs-sharded-replicated ps`. Стенди й порти перелічено в CLAUDE.md.

## Запуск

```powershell
python -X utf8 tools/ops/ui_smoke_check.py                              # 8084, headless, 1440x900 @2x
python -X utf8 tools/ops/ui_smoke_check.py --url http://localhost:8080  # інший стенд
python -X utf8 tools/ops/ui_smoke_check.py --full-page --out artifacts/ui-screenshots/report
python -X utf8 tools/ops/ui_smoke_check.py --headed                     # видимий браузер для налагодження
```

Що робить утиліта:
1. Відкриває UI, збирає `console.error`, `pageerror`, невдалі запити та відповіді 5xx.
2. Знаходить вкладки в `nav[aria-label="Основна навігація"]` (зараз 6: «Корпус документів», «Повнотекстовий пошук», «Статистика», «Імпорт та моніторинг», «Розподілені запити», «Журнал») і клацає кожну.
3. Чекає `networkidle` (до 3 с: сторінки з опитуванням його не досягають), зникнення тексту «Завантаження…» і ще `--settle-ms`.
4. Прибирає курсор, вимикає анімації й каретку, зберігає `NN-назва-вкладки.png` і `report.json`.

Коди виходу: `0` означає, що всі вкладки пройшли без JS-помилок, `1` означає, що є помилки або не знайдено вкладок, `2` означає, що UI або Edge недоступні.

## Розбір результатів

- Помилки консолі й `pageerror` вважаються дефектами UI: виправ у `frontend/src/*.tsx`, потім `npm run build --prefix frontend` і перебудуй контейнер `web`.
- Невдалі запити (`request:`) не валять перевірку, але їх треба пояснити. Наприклад, `/api/v1/search` на стенді без ES або операторські ендпоінти без токена.
- Вкладка «Імпорт та моніторинг» без токена показує форму входу. Для скріншота з даними відкрий `--headed`, введи `OPERATOR_TOKEN` вручну й зроби знімок. Токен не передавай аргументом і не пиши в лог.

## Скріншоти для звіту

- Панельні знімки для звіту (кластер, спарклайни, картки доступу, пошук синтетичних записів) знімає `python -X utf8 tools/documentation/capture_ui_panels.py [--warmup 180] [--only a.png,b.png]` у `docs/coursework/stages/final-report/ui/`. Скрипт входить через картку «Отримати токен за паролем» і не друкує токен.
- `artifacts/` ігнорується git. Для звіту вставляй PNG у DOCX за правилами скіла `dstu-docx` (ширина ≤ 16 см, підпис `Рисунок N – Назва` по центру під рисунком).
- `--scale 2` дає чіткі знімки. Для «чистих» знімків дочекайся, поки метрики корпусу заповняться (не «—»). Якщо потрібно, збільш `--settle-ms 4000`.
- Не знімай екрани з повідомленнями про помилки, банерами «Зв’язок перервано» чи порожніми таблицями: спочатку виправ стенд.
