# Демонстрація курсової в Docker

Сценарій для захисту на одному комп’ютері. Спочатку змінюємо синтетичний документ через UI й знаходимо новий текст в Elasticsearch. Потім під час запису зупиняємо один шард MongoDB, повертаємо його й перевіряємо підтверджені записи.

## 1. Підготувати стенд

Відкрийте PowerShell у корені репозиторію. Запустіть Docker Desktop у режимі Linux-контейнерів. Якщо рушій на паузі, натисніть **Resume**. Виконуйте всі блоки команд у тому самому вікні PowerShell.

```powershell
docker compose version

if (-not (Test-Path -LiteralPath '.env.defense')) {
    "OPERATOR_TOKEN=$([guid]::NewGuid().ToString('N'))" |
        Set-Content -LiteralPath '.env.defense' -Encoding ascii
}

$tokenLine = Get-Content -LiteralPath '.env.defense' |
    Where-Object { $_ -match '^OPERATOR_TOKEN=' } | Select-Object -First 1
if (-not $tokenLine -or $tokenLine.Substring('OPERATOR_TOKEN='.Length).Length -lt 24) {
    throw 'Задайте OPERATOR_TOKEN довжиною від 24 символів у .env.defense'
}
$env:OPERATOR_TOKEN = $tokenLine.Substring('OPERATOR_TOKEN='.Length)
$env:SHARDS = 'shard1 shard2 shard3'
$env:WT_CACHE_GB = '0.25'
$env:SHARDED_HTTP_PORT = '8084'
$compose = @('-p', 'cs-defense', '--env-file', '.env.defense', '-f', 'deploy/docker-compose.sharded.yml')
$base = 'http://127.0.0.1:8084'
$auth = @{ Authorization = "Bearer $env:OPERATOR_TOKEN" }

docker compose @compose config --quiet
docker compose @compose up --build -d
docker compose @compose ps -a
Invoke-RestMethod "$base/api/v1/search/status" | Select-Object status, documents
(Invoke-RestMethod "$base/api/v1/cluster/status").shards |
    Format-Table id, available, database_primary
```

Проєкт `cs-defense` має окремі томи. Перед показом дочекайтеся, щоб `prepare_corpus` і `mongo_sharding_init` завершилися з кодом 0, пошук повернув `status: ok`, а всі три шарди мали `available: true`. Якщо порт 8084 зайнятий, задайте вільний порт у `SHARDED_HTTP_PORT` та `$base` і відкрийте відповідну адресу в браузері.

Відкрийте [UI стенду](http://127.0.0.1:8084). На вкладці **Імпорт та моніторинг** введіть токен із `.env.defense` до початку показу екрана. Оберіть підготовлений набір `synthetic-cs`, задайте **500 док/с** і натисніть **Почати імпорт**. Дочекайтеся появи синтетичних результатів на вкладці **Повнотекстовий пошук**. Для показу достатньо кількох проіндексованих записів. Можна призупинити імпорт і дочекатися, поки показник **У черзі / обробці** стане нульовим. Для повного корпусу імпортуйте обидва набори, `synthetic-cs` і `kaggle-cs`.

## 2. Показати редагування й оновлення Elasticsearch

1. У **Повнотекстовому пошуку** виберіть корпус **Синтетичний (SDV)** і натисніть **Шукати** з порожнім полем запиту. Відкрийте один результат. У блоці **Технічні дані** скопіюйте **ID документа**.
2. Виконайте блок **Перед збереженням**. Він створить унікальне слово для показу й перевірить, що в Elasticsearch його ще немає.
3. У картці натисніть **Редагувати документ**. Додайте до заголовка «(демо захисту)», а в поле **Текст** допишіть слово з термінала. Натисніть **Зберегти зміни**. Повідомлення про збереження означає, що MongoDB прийняла нову версію, а подія оновлення індексу стала в чергу.
4. Закрийте картку, введіть те саме слово в пошук і натисніть **Шукати**. Якщо результат ще порожній, зачекайте кілька секунд і повторіть пошук. Покажіть той самий документ зі зміненим заголовком і підсвіченим словом. Блок **Після збереження** підтверджує збіг за ID через Elasticsearch з обходом Redis.

**Перед збереженням**

```powershell
$docId = Read-Host 'ID документа з блоку Технічні дані'
$marker = 'defensebody' + [guid]::NewGuid().ToString('N').Substring(0, 8)
$query = "$base/api/v1/search?q=$marker&corpus_scope=synthetic-cs&cache=false"
$versionBefore = (Invoke-RestMethod "$base/api/v1/documents/$docId").version
$marker
Invoke-RestMethod $query | Select-Object status, total, cache_hit
```

**Після збереження**

```powershell
$result = Invoke-RestMethod $query
$result | Select-Object status, total, cache_hit
$result.hits | Where-Object id -eq $docId | Select-Object id, title
$versionAfter = (Invoke-RestMethod "$base/api/v1/documents/$docId").version
"MongoDB: версія $versionBefore -> $versionAfter"
```

Очікуваний результат — `empty` перед збереженням і `found` після, із тим самим ID, зміненим заголовком і `cache_hit: false`. Версія в MongoDB має зрости. Якщо запис довго не з’являється, перевірте `docker compose @compose logs --tail=40 content_dispatcher search_worker`.

## 3. Показати відмову й повернення шарда

Відкрийте **Імпорт та моніторинг**. Завершіть або призупиніть імпорт підготовлених наборів і дочекайтеся нульового показника **У черзі / обробці**. Запустіть із термінала окреме завдання `load-cs` із темпом **500 док/с**, щоб одразу отримати повний ID. Команди обирають шард, який не є основним для баз `content` та `ingestion`. Це дає змогу спостерігати за імпортом під час зупинки.

```powershell
$cluster = Invoke-RestMethod "$base/api/v1/cluster/status"
if (-not $cluster.available -or $cluster.shards.Count -ne 3) {
    throw 'Дочекайтеся доступності трьох шардів'
}
$primaryQuery = @'
print(JSON.stringify(db.getSiblingDB('config').databases.find(
    {_id: {$in: ['content', 'ingestion']}}, {_id: 1, primary: 1}
).toArray()))
'@
$mongoLayout = docker compose @compose exec -T mongos mongosh --quiet --eval $primaryQuery
if ($LASTEXITCODE -ne 0) { throw 'Не вдалося отримати основні шарди баз' }
$databases = $mongoLayout | ConvertFrom-Json
if ($databases.Count -ne 2) { throw 'Спочатку імпортуйте synthetic-cs' }
$target = $cluster.shards |
    Where-Object { $_.id -notin $databases.primary } | Select-Object -First 1
if (-not $target) { throw 'Не знайдено шард для зупинки' }
$shard = $target.id -replace 'RS$', ''

$startHeaders = $auth.Clone()
$startHeaders['Idempotency-Key'] = [guid]::NewGuid().ToString()
$startBody = @{ snapshot_id = 'load-cs'; target_rate = 500 } | ConvertTo-Json
$job = Invoke-RestMethod "$base/api/v1/replays" -Method Post -Headers $startHeaders -ContentType 'application/json' -Body $startBody
$jobUrl = "$base/api/v1/replays/$($job.id)"
"Завдання: $($job.id)  Шард для показу: $shard"
```

**До зупинки.** Повторіть читання двічі з інтервалом у кілька секунд. Зупиняйте шард, коли `checkpoint` уже більший за нуль і зростає.

```powershell
Invoke-RestMethod $jobUrl -Headers $auth | Select-Object status, inserted, checkpoint, backlog
```

**Під час відмови.** Зупиніть тільки обраний сервіс. Якщо MongoDB іще показує його доступним, повторіть перевірку за кілька секунд. У UI покажіть **Нові записи** й **У черзі / обробці**. Уже збережені батчі можуть іще підтверджуватися, тому спад темпу іноді видно із затримкою.

```powershell
docker compose @compose stop $shard
(Invoke-RestMethod "$base/api/v1/cluster/status" -TimeoutSec 10).shards |
    Format-Table id, available
Invoke-RestMethod "$base/api/v1/documents?page_size=5" -TimeoutSec 15 |
    Select-Object total, degraded
Invoke-RestMethod $jobUrl -Headers $auth -TimeoutSec 15 |
    Select-Object status, inserted, checkpoint, backlog
```

Покажіть `available: false` на обраному шарді. Список документів може повернути частковий результат із `degraded: true`. Якщо читання тимчасово не відповідає, покажіть стан шарда та поведінку активного імпорту.

**Після повернення.** Запустіть шард. Повторюйте перевірки, доки всі три доступні й `checkpoint` того самого завдання знову зростає.

```powershell
docker compose @compose start $shard
(Invoke-RestMethod "$base/api/v1/cluster/status" -TimeoutSec 10).shards |
    Format-Table id, available
Invoke-RestMethod $jobUrl -Headers $auth | Select-Object status, inserted, checkpoint, backlog
```

**Звірка.** Призупиніть завдання першою командою нижче або кнопкою **Призупинити** в UI. Дочекайтеся, доки `backlog` стане 0, і виконайте перевірку в контейнері. Успішний результат має `ok: true`, `missing: 0` та `unexpected: 0`.

```powershell
Invoke-RestMethod "$jobUrl/pause" -Method Post -Headers $auth |
    Select-Object status, checkpoint, backlog
```

```powershell
$finished = Invoke-RestMethod $jobUrl -Headers $auth
if ($finished.backlog -ne 0) { throw 'Черга ще обробляється. Повторіть перевірку пізніше' }
$createdAt = ([DateTimeOffset]$finished.created_at).ToUniversalTime().ToString('o')
$verify = @('--job', $finished.id, '--created-at', $createdAt, '--strategy', 'ordered',
    '--confirmed', $finished.checkpoint, '--produced', $finished.attempted)
docker compose @compose exec -T content_api python -m content_service.manage verify @verify
```

На цьому стенді кожен шард має один член. Зупинка тимчасово забирає доступ до його частини корпусу. Після повернення контейнера з тим самим томом конвеєр продовжує обробку. Звірка за ID перевіряє наявність кожного підтвердженого запису.

## Після показу

Скасуйте тестове завдання й зупиніть Compose. Дані залишаться в іменованих томах, тому наступний запуск почнеться з підготовленого корпусу. Для повторної демонстрації редагування згенеруйте нове слово.

```powershell
Invoke-RestMethod "$jobUrl/cancel" -Method Post -Headers $auth |
    Select-Object status, checkpoint, backlog
docker compose @compose stop
```

[Скріншот збереження](stages/final-defense/synthetic-edit.png) · [Змінений документ у пошуку](stages/final-defense/synthetic-search-result.png) · [Протокол відмови шарда](stages/mongo-only-summary/results.md#зупинка-окремого-шарда-під-навантаженням)
