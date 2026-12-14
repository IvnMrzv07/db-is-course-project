# Стенд для захисту в Azure і локально

Розгортання в Azure очікує активної підписки. Сторінка реєстрації Microsoft показала `Account creation has been blocked` до активації Azure for Students. Нижче описано процедуру запуску після отримання доступу. Виміри та демонстрацію в Azure потрібно виконати на створеній VM.

## Варіанти хостингу за відсутності підписки Azure

Орієнтири на 12 грудня 2026 року за 48 годин роботи, до податків і за умови доступності потрібного тарифу. Зображення, журнали, oplog і артефакти пишуться на той самий диск, тому для основного прогону закладено щонайменше 16 ГБ RAM і 150 ГБ локального сховища.

| Варіант | Ресурси | Ціна за 48 годин |
|---|---|---:|
| Hetzner Cloud CX43 та один IPv4 | 8 спільних vCPU, 16 ГБ RAM, 160 ГБ NVMe | ≈ €1,27 |
| Hetzner Cloud CX53 та один IPv4 | 16 спільних vCPU, 32 ГБ RAM, 320 ГБ NVMe | ≈ €2,31 |
| UpCloud Starter і додатковий 150 ГБ SSD | 4 vCPU, 16 ГБ RAM, сумарно 200 ГБ | ≈ €3,23, мінімальне початкове поповнення €10 |
| DigitalOcean Basic | 8 спільних vCPU, 16 ГіБ RAM, 320 ГіБ SSD | ≈ $6,86 |

Для однієї VM доцільний CX53, якщо є в наявності. Запас пам’яті й диска дає змогу виконати 30-хвилинний MAX-прогін, порівняти 1 і 3 шарди та показати зупинку контейнера після перевірки фактичного приросту. Тарифи зі спільними CPU можуть давати різні результати в різні години. Щоб зупинити нарахування за VM, після збереження результатів локально видаліть VM та перевірте окремі диски, знімки й адреси. [Hetzner Cloud](https://www.hetzner.com/cloud/cost-optimized/) · [Тарифи Hetzner](https://docs.hetzner.com/general/infrastructure-and-availability/price-adjustment/) · [IPv4 і нарахування](https://docs.hetzner.com/cloud/servers/primary-ips/overview/) · [UpCloud](https://upcloud.com/pricing/) · [Поповнення UpCloud](https://upcloud.com/docs/getting-started/faq/) · [DigitalOcean](https://www.digitalocean.com/pricing/droplets)

Для бонусу за окремі машини можна взяти CX43 і дві CX33 в одній приватній мережі та `spread` placement group, орієнтовно €2,57 за 48 годин з одним IPv4 до податків. У такому тесті окремість фізичних хостів забезпечує placement group. Для виборів primary після втрати хоста в шардованому кластері знадобляться три члени кожного shard replica set і config replica set, по одному члену кожної групи на кожному хості. Однохостовий `cs-replicated` нижче дозволяє окремо перевірити вибори primary при зупинці процесу. [Hetzner Placement Groups](https://docs.hetzner.com/cloud/placement-groups/faq/) · [Приватні мережі](https://docs.hetzner.com/networking/networks/faq/) · [Компоненти шардованого MongoDB](https://www.mongodb.com/docs/manual/core/sharded-cluster-components/)

## Три VM в Azure for Students (шарди з реплікацією)

Цей варіант переносить стенд `cs-sharded-replicated` на три окремі машини. Кожна VM (A, B, C) тримає по одному члену `cfg-rs`, `shard1-rs`, `shard2-rs`, `shard3-rs` і власний `mongos`. Профіль і порядок ініціалізації описано в [deploy/three-host/README.md](../../deploy/three-host/README.md#шардинг-із-реплікацією-профіль-sharded-replicated). Вимкнення будь-якої однієї VM залишає в кожному replica set два з трьох членів, тобто більшість.

### Ресурси

| VM | Розмір | Приватна IP | DNS-ім'я | Що працює |
|---|---|---|---|---|
| A | `Standard_B2ms` (2 vCPU, 8 ГіБ) | 10.0.0.10 | `mongo-a.cs.internal` | 5 процесів MongoDB, застосунок (API, воркери, RabbitMQ, Elasticsearch, Redis, UI на 8084) |
| B | `Standard_B2s` (2 vCPU, 4 ГіБ) | 10.0.0.11 | `mongo-b.cs.internal` | 5 процесів MongoDB |
| C | `Standard_B2s` (2 vCPU, 4 ГіБ) | 10.0.0.12 | `mongo-c.cs.internal` | 5 процесів MongoDB |

Разом потрібно 6 vCPU. Перед створенням перевірте квоту підписки в регіоні: `az vm list-usage -l <регіон> -o table` (рядки `Total Regional vCPUs` і `Standard BS Family vCPUs`). Якщо квота менша, використайте менші розміри серії B або інший регіон. На B і C задайте `SHARD_CACHE_GB=0.25`, на A — `0.5`. Локальний стенд із кешем 0,25 ГБ показав 0,5–0,9 ГБ резидентної пам'яті на кожен член шарда.

### Мережа і NSG

Одна VNet `10.0.0.0/16` і підмережа `mongo` `10.0.0.0/24` з NSG на рівні підмережі. Порти MongoDB відкриті лише всередині підмережі, SSH і UI — лише з вашої IP-адреси:

| Пріоритет | Правило | Порти | Джерело | Призначення |
|---|---|---|---|---|
| 100 | `ssh` | TCP 22 | ваша IP/32 | підмережа |
| 110 | `mongo-intra` | TCP 27017–27021 | `10.0.0.0/24` | `10.0.0.0/24` |
| 120 | `web-ui` | TCP 8084 | ваша IP/32 | `10.0.0.10` |
| 65500 | `DenyAllInBound` (типове) | усі | Інтернет | — |

Діапазон 27017–27019 (`mongos`, `shard1-rs`, `cfg-rs`) розширено до 27021. Причина: на кожній VM працюють три члени шардів, і `shard2-rs` та `shard3-rs` слухають власні порти 27020 і 27021. Замість правила 120 можна користуватися SSH-тунелем (`ssh -N -L 8084:127.0.0.1:8084 …`) і не відкривати 8084 зовсім.

Імена `mongo-*.cs.internal` надає приватна зона Azure DNS, прив'язана до VNet. Контейнери використовують DNS хоста, тому ці імена однаково резолвляться з усіх `mongod`, `mongos` і з застосунку.

```bash
RG=cs-defense; LOC=westeurope; MYIP=$(curl -s https://api.ipify.org)
az group create -n $RG -l $LOC
az network vnet create -g $RG -n cs-vnet --address-prefix 10.0.0.0/16 --subnet-name mongo --subnet-prefix 10.0.0.0/24
az network nsg create -g $RG -n cs-nsg
az network nsg rule create -g $RG --nsg-name cs-nsg -n ssh --priority 100 --protocol Tcp \
  --destination-port-ranges 22 --source-address-prefixes $MYIP/32 --access Allow
az network nsg rule create -g $RG --nsg-name cs-nsg -n mongo-intra --priority 110 --protocol Tcp \
  --destination-port-ranges 27017-27021 --source-address-prefixes 10.0.0.0/24 --destination-address-prefixes 10.0.0.0/24 --access Allow
az network nsg rule create -g $RG --nsg-name cs-nsg -n web-ui --priority 120 --protocol Tcp \
  --destination-port-ranges 8084 --source-address-prefixes $MYIP/32 --destination-address-prefixes 10.0.0.10 --access Allow
az network vnet subnet update -g $RG --vnet-name cs-vnet -n mongo --network-security-group cs-nsg
az network private-dns zone create -g $RG -n cs.internal
az network private-dns link vnet create -g $RG -z cs.internal -n cs-link -v cs-vnet -e false
for spec in a:10:Standard_B2ms b:11:Standard_B2s c:12:Standard_B2s; do
  IFS=: read -r name ip size <<<"$spec"
  az vm create -g $RG -n cs-$name --image Ubuntu2204 --size $size --admin-username azureuser --generate-ssh-keys \
    --vnet-name cs-vnet --subnet mongo --private-ip-address 10.0.0.$ip --nsg "" --public-ip-sku Standard \
    --os-disk-size-gb 64
  az network private-dns record-set a add-record -g $RG -z cs.internal -n mongo-$name -a 10.0.0.$ip
done
```

`--nsg ""` вимикає окремі NSG на мережевих картах, тому діють лише правила підмережі. Якщо регіон і квота дозволяють, додайте `--zone 1`, `--zone 2` і `--zone 3`. Тоді VM опиняться в різних зонах доступності.

### Розгортання

1. На кожній VM встановіть Docker Engine із Compose і скопіюйте ревізію проєкту. Перевірте з VM B: `getent hosts mongo-a.cs.internal` і `nc -zv mongo-a.cs.internal 27019`. Друга команда має спрацювати вже після кроку 3.
2. У `deploy/three-host/nodes.env` задайте `MONGO_HOST_1=mongo-a.cs.internal`, `MONGO_HOST_2=mongo-b.cs.internal`, `MONGO_HOST_3=mongo-c.cs.internal`, власну `PRIVATE_IP` і `SHARD_CACHE_GB`.
3. На кожній VM: `docker compose --env-file nodes.env -f nodes.yml --profile sharded-replicated up -d`.
4. На VM A з `DEMO_MODE=sharded-replicated`: `docker compose --env-file nodes.env -f nodes.yml run --rm init`. Наприкінці скрипт друкує три шарди з трьома адресами кожен і розподіл чанків.
5. На VM A в корені проєкту в `.env` задайте `OPERATOR_TOKEN`, `RABBITMQ_PASSWORD` і змінну, яку читає override:

```bash
EXTERNAL_MONGO_URL=mongodb://mongo-a.cs.internal:27017,mongo-b.cs.internal:27017,mongo-c.cs.internal:27017/
WEB_BIND_IP=0.0.0.0   # лише разом із правилом NSG 120; для SSH-тунелю залиште 127.0.0.1
```

```bash
docker compose --env-file .env -p cs-external \
  -f deploy/docker-compose.sharded-replicated.yml -f deploy/three-host/app-overrides.sharded-replicated.yml up --build -d
curl --fail -s http://127.0.0.1:8084/api/v1/cluster/status
```

`EXTERNAL_MONGO_URL` містить три `mongos`, тому після втрати однієї VM драйвер продовжує працювати через два інші роутери. Live-тести з VM A запускаються з `TEST_MONGO_URL=mongodb://mongo-a.cs.internal:27017/`. Для них не потрібен `TEST_SHARD_HOSTS`, бо імена членів резолвляться напряму.

### Демонстрація відмови VM

Запустіть `load-cs` із темпом 500 док/с і збережіть `id`. Зупиніть VM C (`az vm stop -g $RG -n cs-c`) і зафіксуйте час. У «Стан кластера» `shard3-rs` має стати `degraded`, і за 10–15 с PRIMARY перейде на A або B. Після короткої паузи лічильник підтверджених записів знову зростає. Запустіть VM C (`az vm start`) і дочекайтеся, поки член C стане SECONDARY, а потім PRIMARY (priority 2). Після цього виконайте `python3 tools/ops/cs_ops.py --url http://127.0.0.1:8084 verify --job <id>`. VM A не вимикайте: на ній працюють застосунок і черга.

Після показу видаліть ресурсну групу (`az group delete -n $RG`) або деалокуйте всі три VM. Нарахування за диски й публічні IP-адреси триває, поки ресурси існують.

## Де зберігається стан імпорту

Ingestion використовує окрему логічну базу `ingestion` у тому самому розгортанні MongoDB, що й база `content` із документами. У `ingestion` зберігаються завдання, батчі та транзакційний outbox із посиланнями на джерело для повторного відтворення батчів. У трьохшардовому стенді ці колекції залишаються на основному шарді бази `ingestion`. Попередні прогони та файл `backup-restore-check.json` описують історичний стенд з PostgreSQL. Чинні Compose-файли PostgreSQL не запускають: MongoDB є єдиною базою даних ([рішення D-mongo-only](../project-decisions.md#d-mongo-only)). [Правила транзакцій](../mongo-runtime.md#ingestion-transactions-and-retries) · [Історичний протокол відновлення](stages/stage12-summary/backup-restore-check.json)

## Запуск на одній Azure VM

1. У підписці для стенду створіть Ubuntu LTS VM із ключем SSH. Обмежте вхідний TCP 22 своєю IP-адресою в NSG. Залиште Compose-порти баз, RabbitMQ, Elasticsearch і HTTP недоступними з Інтернету. Початкова конфігурація для замірів одного хоста — 16 ГіБ RAM. Розмір диска визначайте за фактичним приростом після короткого прогону. Якщо цільовий обсяг БД близько 100 ГБ, закладіть місце понад цю ціль для oplog, образів, індексів, черг та артефактів. [Створення Azure VM](https://learn.microsoft.com/en-us/azure/virtual-machines/linux/quick-create-portal) · [План використання ресурсів](high-load-plan.md#4-ресурси)
2. Приєднайте керований диск, змонтуйте через UUID і розмістіть на ньому томи Docker до першого запуску. На новій VM можна налаштувати `data-root` у `/etc/docker/daemon.json`. Якщо Engine використовує сховище образів containerd, перевірте окремо місце під образи та знімки контейнерів. Переконайтеся через `docker info`, `findmnt` і `df -h`, що томи лежать на стійкому диску. [Керований диск Azure](https://learn.microsoft.com/en-us/azure/virtual-machines/linux/attach-disk-portal) · [Сховища Docker Engine](https://docs.docker.com/engine/daemon/#daemon-data-directory)
3. Встановіть Docker Engine із Compose, Git і Python 3.12 або новіший. Перенесіть ревізію, яку будете демонструвати, і зафіксуйте `git rev-parse HEAD`. У корені застосунку скопіюйте `.env.example` в `.env` з правами `600`. Задайте випадкові `OPERATOR_TOKEN` (від 24 символів) і `RABBITMQ_PASSWORD` перед створенням томів. Для кожного поля згенеруйте окреме значення через `openssl rand -hex 32`. [Docker Engine для Ubuntu](https://docs.docker.com/engine/install/ubuntu/)
4. З кореня проєкту перевірте конфігурацію і підніміть трьохшардовий стенд. Після ініціалізації всі три шарди мають відповідати, а `prepare_corpus` та `mongo_sharding_init` — завершитися з кодом 0. Якщо Elasticsearch повідомить про `vm.max_map_count`, перевірте параметр за документацією застосованої версії. [Elasticsearch 8.15 у Docker](https://www.elastic.co/guide/en/elasticsearch/reference/8.15/docker.html#_set_vm_max_map_count_to_at_least_262144)

```bash
docker compose -f deploy/docker-compose.sharded.yml --env-file .env config --quiet
python3 tools/ops/cs_ops.py up
docker compose -f deploy/docker-compose.sharded.yml --env-file .env ps -a
curl --fail --silent --show-error http://127.0.0.1:8082/api/v1/cluster/status
```

Інтерфейс відкривається через SSH-тунель з комп’ютера, на якому проходитиме показ. Підставте свій обліковий запис Linux і IP-адресу VM в команду нижче. Поки тунель працює, у браузері відкрийте `http://127.0.0.1:8082`. [Підключення до Linux VM](https://learn.microsoft.com/en-us/azure/virtual-machines/linux-vm-connect)

```bash
ssh -N -L 8082:127.0.0.1:8082 azureuser@203.0.113.10
```

Для демонстрації інтерфейсу імпортуйте `kaggle-cs` й дочекайтеся завершення. Початковий `load-cs` із цільовим темпом 500 док/с дає коротку перевірку конвеєра. Для порівняльних вимірів використовуйте окремий стенд зі свіжими томами. Повне очищення `reset --yes` також видаляє фактичний корпус, історію імпорту та пошуковий індекс. [Операції стенду](../stages9-12-runtime.md#high-load-writing)

## 30 хвилин на максимальній швидкості

Запустіть один короткий замір і звірте вільний простір саме на носії томів Docker. Перевірте, що `LOAD_DOCUMENTS` вистачить на весь сценарій. Наприклад, при 10 000 док/с за 45 хвилин потрібно 27 млн документів, більше за поточний ліміт 20 млн на одне завдання. Збільшіть ліміт до запуску контейнерів за потреби та після перевірки місткості. Значення `0` обирає режим MAX. Прогін `E1-ordered` триває 45 хвилин і дає дані за перші 30 хвилин, якщо завдання не вичерпало джерело. [Сценарії й поріг уповільнення](../../tools/load/README.md)

```bash
docker compose -f deploy/docker-compose.sharded.yml --env-file .env run --rm loadtest \
  python tools/load/run.py tools/load/scenarios/E1-ordered.yaml --out /out/azure-e1-ordered
```

Збережіть `summary.json`, `samples.csv`, `shards.csv`, `probe.csv`, конфігурацію без секретів, тип VM і сховище. Повторіть серію `E2` для паузи, рестарту й очищення та `E3` для одного і трьох шардів. На одному хості обидві топології ділять ресурси машини, тому фіксуйте сумарний кеш і завантаження CPU та диска поряд із темпом запису. Порівнюйте підтверджені MongoDB записи за секунду, час уповільнення, швидкість після відновлення й p95 читання. [Інструменти вимірювання](../../tools/load/README.md)

## Зупинка шарда під активним записом

Окремо від безперервного заміру запустіть демонстраційний `load-cs` і збережіть його `id`. Після появи підтверджених записів збережіть час і стан шардів, черги та job. У другому терміналі зупиніть `shard2`. Приблизно дві хвилини спостерігайте за `cluster/status`, `degraded` у списку документів, приростом підтверджених записів і backlog. Відновіть шард і повторіть заміри, включно з часом першого нового підтвердженого запису та часом спорожнення черги після паузи. [Очікувана поведінка конвеєра](../stages9-12-runtime.md#high-load-writing)

```bash
python3 tools/ops/cs_ops.py start --rate 500
read -r -p 'UUID завдання: ' JOB
python3 tools/ops/cs_ops.py status
python3 tools/ops/cs_ops.py shard stop 2
curl --silent --show-error http://127.0.0.1:8082/api/v1/cluster/status
curl --silent --show-error 'http://127.0.0.1:8082/api/v1/documents?page_size=5'
# Після спостереження
python3 tools/ops/cs_ops.py shard start 2
python3 tools/ops/cs_ops.py status
python3 tools/ops/cs_ops.py pause --job "$JOB"
# Перевірте backlog у status. Після дренування черги
python3 tools/ops/cs_ops.py verify --job "$JOB"
python3 tools/ops/cs_ops.py cancel --job "$JOB"
```

Підтвердження цілісності для `load-cs` — `ok: true`, `missing: 0` і `unexpected: 0` у `verify`. Зафіксуйте також `backlog`, стан job та помилки HTTP. Повторіть окремо для основних шардів баз `content` та `ingestion`, які можна визначити через `sh.status()` у `mongos`. За їхньої недоступності може зникнути статистика або історія імпорту, тому знімайте `/api/v1/cluster/status` окремо від `cs_ops.py status`. Для демонстрації повного перезапуску скористайтеся `cs_ops.py stop` та `cs_ops.py up` зі збереженням томів і повторіть звіряння. [Primary shard у MongoDB](https://www.mongodb.com/docs/v7.0/core/sharded-cluster-shards/#primary-shard)

Однохостовий `cs-sharded` показує втрату процесу шарда, часткове читання та відновлення конвеєра після повернення того ж тому. На цьому стенді в кожній шардовій групі один член. Для бонусу розмістіть шарди або їхні репліки на різних комп’ютерах чи VM у приватній мережі та зафіксуйте розміщення. [Тричленні replica sets MongoDB](https://www.mongodb.com/docs/v7.0/core/replica-set-architecture-three-members/)

Після збереження результатів зупиніть контейнери й деалокуйте VM через Azure. Деалокація припиняє нарахування за обчислення VM, а керовані диски залишаються в підписці. [Стани VM і нарахування](https://learn.microsoft.com/en-us/cloud-computing/finops/best-practices/compute#understand-virtual-machine-states)

## Вибори primary під час імпорту

`cs-replicated` запускає стандартний застосунок із трьома голосуючими членами MongoDB `rs0`, кожен зберігає дані у власному томі. Ініціалізація чекає на `PRIMARY` і дві `SECONDARY`. З’єднання служб має адреси всіх трьох членів. Потрібен Docker Compose v2.24.4 або новіший. Стенд використовує окремі мережу й томи, а інтерфейс доступний на `http://127.0.0.1:8083`. Цей сценарій перевіряє вибори після відмови одного процесу на одному хості. [Об’єднання Compose-файлів](https://docs.docker.com/reference/compose-file/merge/) · [Вибори MongoDB](https://www.mongodb.com/docs/v7.0/core/replica-set-architecture-three-members/)

```bash
replicated() {
  docker compose -p cs-replicated --env-file .env -f docker-compose.yml -f deploy/docker-compose.replicated.yml "$@"
}
replicated up --build -d
replicated logs mongo_init
```

У браузері почніть імпорт і запишіть ID завдання та кількість підтверджених документів. Коли лічильник зростає, зупиніть обраний primary. Збережіть час зупинки та час появи нового primary. Спостерігайте за тим самим завданням до відновлення запису. Поверніть вимкнений вузол, дочекайтесь синхронізації, звірте `checkpoint`, кількість нових і повторних документів та стан черги. Очікувані перехідні помилки й тривалість перерви потрібно записати з живого прогону. [Перевірка primary в MongoDB](https://www.mongodb.com/docs/v7.0/troubleshooting/replica-set-no-primary/)

```bash
address=$(replicated exec -T mongo mongosh --quiet --eval 'print(db.hello().primary)')
primary_member=${address%:27017}
observer=mongo2
if [ "$primary_member" = "$observer" ]; then observer=mongo3; fi
case "$primary_member" in
  mongo|mongo2|mongo3) replicated stop "$primary_member" ;;
  *) printf 'Primary is unavailable\n' >&2 ;;
esac
replicated exec -T "$observer" mongosh --quiet --eval 'printjson(rs.status().members.map(({name,stateStr})=>({name,stateStr})))'
# Після виборів та перевірки відновлення запису
replicated start "$primary_member"
replicated exec -T "$observer" mongosh --quiet --eval 'printjson(rs.status().members.map(({name,stateStr})=>({name,stateStr})))'
```
