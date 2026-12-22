# PostgreSQL и миграции

PostgreSQL 18 использует существующий именованный том `auver_postgres_data`
с монтированием в `/var/lib/postgresql`. PGDATA — `/var/lib/postgresql/18/docker`.
Порт БД на хосте не опубликован. Backend подключается к `db:5432` через
переменные libpq из Compose; пароль остаётся в локальном `.env`.

Схема включает шесть прикладных таблиц `datasets`, `dataset_rows`, `versions`,
`version_rows`, `version_deltas`, `audit_log` и технический реестр `schema_migrations`.
Описание полей, связей и ограничений — [docs/database.md](../docs/database.md).

## Миграция 0002_dataset_editing.sql

Миграция добавляет триггеры серверного времени и аудита, функцию импорта
и ограниченную роль auver_app. Таблицы и связи остаются прежними.
Зарезервируйте имя auver_app для приложения в локальном кластере.
Первичную установку выполняет владелец из официального образа PostgreSQL
с правами создания ролей. Пользователь из POSTGRES_USER должен отличаться от auver_app.

После миграций start.py через libpq устанавливает пароль auver_app,
вычисленный из секрета локального окружения посредством HMAC-SHA-256.
Затем он заменяет процесс на Uvicorn с PGUSER=auver_app и новым PGPASSWORD.
Второй пароль в файл не записывается. Запуск через Compose обязателен для
этой схемы разделения прав. Команды docker compose exec для администрирования
сохраняют исходное окружение владельца. Защита рассчитана на SQL рабочей роли,
владельцу Docker доступно административное подключение.

## Миграция 0003_snapshot_versioning.sql

Миграция добавляет три функции в public. Владелец — роль, запускающая
миграции (локально auver). Функции auver_canonical_json и auver_snapshot_digest
используются для сериализации и вычисления SHA-256. Встроенных возможностей
PostgreSQL 18 достаточно. Дополнительных расширений нет.

Роль auver_app получает SELECT на versions и version_rows, а также EXECUTE
на auver_create_snapshot(uuid,text). У PUBLIC нет EXECUTE на три новые
функции. Создание снимка выполняется с правами владельца при фиксированном
search_path = pg_catalog, pg_temp. Все таблицы приложения указаны со схемой
public. Миграция не создаёт версий и не меняет существующие данные.
Схема таблиц и связи сохранены. [Подробности и повторный расчёт](../docs/snapshot-versioning.md).

## Миграция 0004_restore_snapshot.sql

Функция `public.auver_restore_snapshot(uuid, uuid, text)` принимает UUID набора,
UUID снимка и необязательный идентификатор состояния рабочей таблицы.
Роль auver_app получает только EXECUTE на эту функцию. Прямых прав
на управление UUID, позициями строк, историей и аудитом миграция не добавляет.
Функция использует ту же транзакционную блокировку, что редактор и Snapshot.
[Подробности восстановления и экспорта](../docs/version-restore-export.md).

## Миграции 0005 и 0006

0005 добавляет проверку SHA-256 и количества строк. 0006 вводит таблицу изменений
`version_deltas` и функцию `auver_version_rows` для получения полного состояния.
Старые версии и исходные миграции сохраняются. [Описание Delta](../docs/delta-versioning.md).

## Миграция 0007_hybrid_versioning.sql

Миграция разделяет выбранный метод и фактическое хранение. У существующих версий
`is_hybrid = false`. Прежние ссылки на родителей, снимки, изменения и SHA-256 сохраняются.
Представление `auver_version_metadata` вычисляет число последовательных Delta.
Backend под блокировкой набора выбирает физический метод и вызывает общую
`auver_create_version` в той же транзакции. Трёхпараметрический вызов сохранён.
[Алгоритм, конфигурация и инструкции по проверке](../docs/hybrid-versioning.md).

## Миграция 0008_fix_empty_row_guard.sql

Восьмая миграция исправляет проверку ключей в `auver_row_matches_columns`.
У пустого объекта `{}` нет ключей, поэтому `array_agg` возвращает SQL `NULL`.
Теперь сравнение массивов с `IS TRUE` даёт `false` для `{}`, и триггер
отклоняет такую строку с кодом `23514`. Явный JSON `null` в ячейке допустим.

## Применение миграций

Запускайте команды из корня проекта в PowerShell:

```powershell
docker compose up -d --wait --wait-timeout 180
```

Backend перед стартом Uvicorn выполняет `/database/migrate.py`. Скрипт
и SQL-файлы доступны через read-only bind mount; образ PostgreSQL и
`docker-entrypoint-initdb.d` для применения миграций не используются.
Поэтому механизм работает и с уже существующим томом.

Явное повторное применение и проверка:

```powershell
docker compose exec -T backend python /database/migrate.py
docker compose exec -T backend python /database/migrate.py --check
```

`--check` ничего не применяет: код выхода 0 означает актуальную схему,
1 — ожидающие миграции или ошибку. Уже применённые файлы выводятся как SKIP.
Если backend не запустился из-за ошибки миграции, исправьте причину и
используйте одноразовый контейнер с тем же окружением:

```powershell
docker compose run --rm -T --no-deps --entrypoint python backend /database/migrate.py
docker compose up -d --wait --wait-timeout 180
```

PostgreSQL при этом должен быть запущен. При несовпадении контрольных сумм
верните исходный применённый файл; исправления схемы добавляйте новой миграцией.

Правила для новых файлов:

1. Имя `0001_initial_schema.sql`, затем `0002_dataset_editing.sql`: имя после номера
   состоит из строчных латинских букв, цифр и `_`, начиная с буквы.
2. Нумерация начинается с 0001, последовательная, без повторов и пропусков.
3. Применённые файлы не переименовывают, не удаляют и не изменяют.
4. Внутри — транзакционный SQL, без своих BEGIN/COMMIT/ROLLBACK и команд,
   которые нельзя выполнять в транзакции. Эти правила обязательны для автора
   миграции; скрипт не является анализатором произвольного SQL.

Одновременные запуски сериализуются advisory lock. Таймаут ожидания
блокировки — 10 секунд, отдельного SQL-запроса — 60 секунд. Каждый файл
и его запись в реестр применяются одной транзакцией. Ранее успешно
применённые файлы при сбое следующего остаются на месте.

## Проверки

```powershell
# SQL-проверки в рабочей БД; все тестовые записи откатываются:
docker compose exec -T backend python /database/tests/check_schema.py

# Повторное применение, повреждение файлов, конкурентный запуск и сбои:
# тест сам создаёт и удаляет отдельную PostgreSQL-базу с уникальным именем.
docker compose exec -T backend python /database/tests/test_migrations.py

# Импорт и редактирование через HTTP в отдельных временных базах:
docker compose exec -T backend python /database/tests/test_import.py
docker compose exec -T backend python /database/tests/test_editing.py
docker compose exec -T backend python /database/tests/test_snapshot.py
docker compose exec -T backend python /database/tests/test_version_history.py
docker compose exec -T backend python /database/tests/test_version_comparison.py
docker compose exec -T backend python /database/tests/test_version_restore_export.py
docker compose exec -T backend python /database/tests/test_version_integrity.py
docker compose exec -T backend python /database/tests/test_delta_versioning.py
docker compose exec -T backend python /database/tests/test_hybrid_versioning.py

# Интерактивный просмотр структуры и реестра:
docker compose exec db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

В psql:

```sql
\dt public.*
\d+ public.datasets
\d+ public.dataset_rows
\d+ public.versions
\d+ public.version_rows
\d+ public.audit_log
SELECT version, name, checksum_sha256, applied_at FROM public.schema_migrations;
```

Для запуска изолированных тестов используется уже существующий локальный
пользователь PostgreSQL, созданный образом Docker на этапе 1. Тестам требуется
право CREATEDB. Запустите их по очереди после штатного запуска Compose.
Тестовый HTTP-сервер использует auver_app. Проверки SQL-ограничений
выполняются от имени владельца. Скрипт schema.sql откатывает записи,
но номера событий, автоматически выделенные последовательностью, расходуются.
Для полной изоляции запускайте test_import.py или test_editing.py,
которые включают проверку schema.sql в отдельной базе.

## Сохранность данных

`docker compose restart`, `docker compose stop` и `docker compose down`
сохраняют том. `down --volumes` удаляет данные и не используется
для обычной остановки. Значения POSTGRES_* применяются при первом
создании пустого тома: изменение пароля в `.env` не меняет пароль
существующей роли PostgreSQL.

Перед этапом 2 сохранён локальный schema-only дамп
`database/backups/before-stage2-schema.sql`. В исходной прикладной схеме
не было таблиц. Каталог backups исключён из Git; дамп не является
заменой резервной копии данных для последующих этапов.
