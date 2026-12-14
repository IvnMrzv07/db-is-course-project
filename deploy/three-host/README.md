# Три стенди на трьох окремих машинах

Профілі: `replica` (один replica set), `shard` (три шарди по одному члену) і `sharded-replicated` (три шарди, кожен — replica set з трьох членів на трьох хостах). Для всіх демонстрацій використовуються ті самі три Docker-хости й окремі набори томів. Приклади адрес позначають внутрішню мережу. Вхідні порти 27017–27019 доступні лише між трьома вузлами та з мережі застосунку.

На кожному хості скопіюйте `nodes.env.example` у `nodes.env`. Заповніть три приватні DNS-імена, власну приватну IP-адресу та номер хоста. Оголошені DNS-імена мають однаково резолвитися з усіх контейнерів. Команди з цього каталогу використовують `--env-file nodes.env -f nodes.yml`.

## Реплікація

1. На кожному хості виконайте `docker compose --env-file nodes.env -f nodes.yml --profile replica up -d replica`.
2. На першому хості з `DEMO_MODE=replica` виконайте `docker compose --env-file nodes.env -f nodes.yml run --rm init`.
3. Для застосунку задайте `EXTERNAL_MONGO_URL=mongodb://mongo-a.internal:27017,mongo-b.internal:27017,mongo-c.internal:27017/?replicaSet=demoRS`, замінивши імена своїми.
4. Після запуску застосунку увімкніть імпорт і зафіксуйте primary та checkpoint. Вимкніть хост із primary, заміряйте вибори й дочекайтеся продовження запису. Після повернення хоста звірте контрольну точку та стан усіх реплік.

## Шардинг

1. Перед зміною стенду зупиніть `replica` на всіх трьох хостах командою `docker compose --env-file nodes.env -f nodes.yml --profile replica stop replica`.
2. На хостах запустіть `docker compose --env-file nodes.env -f nodes.yml --profile shard up -d shard`. На першому хості додатково запустіть `docker compose --env-file nodes.env -f nodes.yml --profile router up -d`.
3. На першому хості з `DEMO_MODE=shard` виконайте `docker compose --env-file nodes.env -f nodes.yml run --rm init`.
4. Задайте `EXTERNAL_MONGO_URL=mongodb://mongo-a.internal:27017/` для застосунку. Після імпорту покажіть `listShards`, розподіл даних, цільовий та розподілений плани. Для сценарію окремої відмови вимкніть один із хостів без роутера. Зафіксуйте деградацію, поверніть хост і звірте підтверджені документи.

## Шардинг із реплікацією (профіль `sharded-replicated`)

Кожен із трьох хостів (A, B, C) тримає по одному члену config-сервера `cfg-rs` і кожного шарда `shard1-rs`, `shard2-rs`, `shard3-rs`, а також власний `mongos`. Якщо вимкнути будь-який один хост, у кожному replica set лишаються два з трьох членів, тобто більшість. Вони обирають новий PRIMARY, а застосунок продовжує писати через два інші `mongos`.

| Порт | Процес | Хост A | Хост B | Хост C |
|---|---|---|---|---|
| 27017 | `mongos` | роутер | роутер | роутер |
| 27018 | `shard1-rs` | PRIMARY (priority 2) | SECONDARY | SECONDARY |
| 27019 | `cfg-rs` | PRIMARY (priority 2) | SECONDARY | SECONDARY |
| 27020 | `shard2-rs` | SECONDARY | PRIMARY (priority 2) | SECONDARY |
| 27021 | `shard3-rs` | SECONDARY | SECONDARY | PRIMARY (priority 2) |

Пріоритети розносять PRIMARY шардів по різних машинах, тож запис ділиться між трьома дисками. Після відмови хоста роль PRIMARY перейде до іншого члена. Коли хост повернеться, член із priority 2 знову стане PRIMARY.

1. Зупиніть інші профілі на всіх хостах (`--profile replica stop replica`, `--profile shard --profile router stop`). Профіль використовує власні томи `srs_*`.
2. У `nodes.env` задайте `MONGO_HOST_1..3`, власну `PRIVATE_IP` і `SHARD_CACHE_GB`. На кожному хості працюють три члени шардів, тому `3 × SHARD_CACHE_GB + 0,25` має бути не більше половини пам'яті VM: 0,25 для VM з 4 ГБ, 0,5 для VM з 8 ГБ, на якій працює ще й застосунок. `NODE_NUMBER` у цьому профілі не потрібен.
3. На кожному хості: `docker compose --env-file nodes.env -f nodes.yml --profile sharded-replicated up -d`.
4. На хості A з `DEMO_MODE=sharded-replicated`: `docker compose --env-file nodes.env -f nodes.yml run --rm init`. Скрипт ініціалізує чотири replica set з пріоритетами з таблиці. Далі він додає три шарди через `addShard` і шардує `content.source_documents` за `{_id: 'hashed'}` (12 початкових чанків). Наприкінці скрипт перевіряє, що чанки є на кожному шарді. Повторний запуск нічого не змінює, а набір з іншими адресами зупиняє скрипт з помилкою.
5. Застосунок (порт 8084) запускається з кореня проєкту на хості, який не вимикатимуть під час демонстрації (у прикладах це A):

```sh
EXTERNAL_MONGO_URL=mongodb://mongo-a.internal:27017,mongo-b.internal:27017,mongo-c.internal:27017/ \
docker compose --env-file .env -p cs-external \
  -f deploy/docker-compose.sharded-replicated.yml -f deploy/three-host/app-overrides.sharded-replicated.yml up --build -d
```

Override вимикає вбудовані `cfg*`, `shard*`, `mongos` і `mongo_cluster_init`. `WEB_BIND_IP` (типово `127.0.0.1`) вказує, на якій адресі публікується UI. Значення `0.0.0.0` задавайте лише тоді, коли NSG пропускає 8084 тільки з вашої IP-адреси.

Репетиція на одній машині: [simulate-one-machine.yml](simulate-one-machine.yml) моделює три хости окремими мережевими просторами імен з DNS-іменами `mongo-a/b/c.sim.internal`. 14 грудня 2026 року на ній `init.js` зібрав кластер (по 4 чанки на шард, PRIMARY на A, B і C відповідно), а повторний запуск нічого не змінив. Після зупинки всіх процесів хоста C `shard3-rs` за кілька секунд обрав PRIMARY на A, і за 25 с через `mongos` A записано 1 887 документів із `w:majority`. Після повернення C знову став PRIMARY `shard3-rs`. [Протокол](../../docs/coursework/stages/bottlenecks-summary/three-host-simulation.json)

Перевірка відмови: імпортуйте корпус і запустіть `load-cs`. Потім вимкніть хост C (`sudo poweroff` або зупинка VM). У `/api/v1/cluster/status` `shard3-rs` має перейти в `degraded`, а за 10–15 с з'явиться новий PRIMARY на A або B. Лічильник підтверджених записів після короткої паузи знову зростає. Після повернення C звірте `checkpoint` і запустіть `python tools/ops/cs_ops.py verify --job <id>`.

## Запуск застосунку

З кореня проєкту підготуйте `.env` із `OPERATOR_TOKEN` та `EXTERNAL_MONGO_URL` для показаної топології. У репетиції з вимкненням хоста застосунок має працювати на машині, яка не вимикається.

```sh
docker compose --env-file .env -p cs-external \
  -f deploy/docker-compose.sharded.yml -f deploy/three-host/app-overrides.yml up --build -d
```

Обидва режими використовують окремі бази. При перемиканні `EXTERNAL_MONGO_URL` оновіть індекс пошуку з нового корпусу або використовуйте різні імена проєкту застосунку для кожного режиму. Compose-конфігурації можна перевірити командою `config --quiet` перед запуском у приватній мережі.
