# Документация AuVer

[Запуск и тестирование](../README.md) | [Актуальные скриншоты](../screenshots/README.md)

[Протокол `make test` от 22.12.2026](redesign-test-results.txt) — проверка миграций 0001–0008 и всех сценариев `database/tests/test_*.py` после редизайна.

> Текстовые протоколы этапов и [аудит от 20.12.2026](final-audit.md) с [результатами тестов](final-audit-tests.txt) относятся к базовому релизу до редизайна и автоматического создания Snapshot `v1` при импорте. Номера скриншотов в материалах этапов относятся к прежнему интерфейсу.

Этап 12 — [Сравнение Snapshot, Delta и Hybrid](benchmark.md).
[Повторный запуск](../benchmarks/README.md) · [Протокол измерений](../benchmarks/results/verification.txt).

Этап 11 — [Hybrid, настройка, API, демонстрация и скриншоты №25–26](hybrid-versioning.md).
[Вывод тестов этапа 11](hybrid-versioning-test-results.txt).

Этап 10 — [Delta, воспроизведение цепочки и скриншоты №23–24](delta-versioning.md).
[Вывод тестов этапа 10](delta-versioning-test-results.txt).

Этап 9 — [целостность и воспроизводимость](version-integrity.md).
[Вывод тестов этапа 9](version-integrity-test-results.txt).

Этап 8 — [восстановление, экспорт и скриншоты №19–20](version-restore-export.md).
[Вывод тестов этапа 8](version-restore-export-test-results.txt).

Этап 7 — [сравнение версий и API](version-comparison.md).
[Вывод тестов этапа 7](version-comparison-test-results.txt).

Этап 6 — [история версий, API и скриншот №17](version-history.md).
[Вывод тестов этапа 6](version-history-test-results.txt).

Этап 5 — [сохранение и просмотр Snapshot](snapshot-versioning.md).
[Протокол проверок](snapshot-test-results.txt).

Этап 4 — [редактирование, даты и аудит](dataset-editing.md).
[Вывод тестов этапа 4](dataset-editing-test-results.txt).

Этап 3 — [импорт и просмотр таблиц](dataset-import.md).
[Вывод тестов](dataset-import-test-results.txt).
Описание таблиц и правил целостности — [database.md](database.md),
ER-диаграмма — [SVG](diagrams/database.svg) и [Mermaid](diagrams/database.mmd).
Результаты проверок — [verification.md](verification.md).

Схема запуска:

```text
Браузер → 127.0.0.1:5173 → frontend (Nginx, React)
                              /api/* → backend:8000 → db:5432
Swagger → 127.0.0.1:8001 → backend (FastAPI)          PostgreSQL
                                                     ↓
                                               postgres_data
```

Nginx раздаёт собранный React и проксирует `/api/` в backend. Это техническая
часть frontend, а не отдельный микросервис. Браузер выполняет запросы к API
через тот же origin; CORS для этого не требуется. Никаких внешних API,
CDN, шрифтов или аналитики frontend не использует.

Health endpoint при каждом обращении открывает подключение к PostgreSQL
через psycopg и выполняет `SELECT 1` в режиме только чтения. Общая
проверка ограничена 5 секундами. HTTP 200 означает успешный запрос;
HTTP 503 — что API отвечает, но PostgreSQL недоступен. Сообщения
подключения и секреты в ответ не включаются.

Frontend запрашивает health при открытии, каждые 15 секунд и по кнопке.
Начальное состояние — «Проверяем…». При отказе API состояние БД становится
«Не проверено»; при HTTP 503 сервер остаётся «Подключено», БД — «Недоступно».
Неверный или неожиданный ответ не отображается как успешное подключение.

Контейнеры запускаются в порядке db → backend → frontend после успешных
healthcheck. Backend и Nginx работают без root. Приложение предназначено
для локальной разработки на одном компьютере.
Перед запуском Uvicorn backend выполняет `/database/migrate.py`, используя
read-only mount каталога database. Применённые SQL-файлы проверяются
по SHA-256 и пропускаются; каждый новый файл применяется транзакционно.

Созданы datasets, dataset_rows, versions, version_rows, version_deltas и audit_log, а также
технический реестр schema_migrations. Правки рабочих строк доступны через интерфейс.
Доступны Snapshot, Delta и Hybrid, постраничная история и чтение любой версии.
Из истории можно сравнить любые две версии одного набора. На странице версии доступны проверка целостности, восстановление рабочей таблицы и экспорт в CSV или JSON.
