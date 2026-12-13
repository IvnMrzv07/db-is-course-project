# Два стенди на трьох окремих машинах

Для обох демонстрацій використовуються ті самі три Docker-хости й окремі набори томів. Приклади адрес позначають внутрішню мережу. Вхідні порти 27017–27019 доступні лише між трьома вузлами та з мережі застосунку.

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

## Запуск застосунку

З кореня проєкту підготуйте `.env` із `OPERATOR_TOKEN` та `EXTERNAL_MONGO_URL` для показаної топології. У репетиції з вимкненням хоста застосунок має працювати на машині, яка не вимикається.

```sh
docker compose --env-file .env -p cs-external \
  -f deploy/docker-compose.sharded.yml -f deploy/three-host/app-overrides.yml up --build -d
```

Обидва режими використовують окремі бази. При перемиканні `EXTERNAL_MONGO_URL` оновіть індекс пошуку з нового корпусу або використовуйте різні імена проєкту застосунку для кожного режиму. Compose-конфігурації можна перевірити командою `config --quiet` перед запуском у приватній мережі.
