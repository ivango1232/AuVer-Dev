.DEFAULT_GOAL := help
.PHONY: help init up start stop down logs status test clean

help:
	@echo "Доступные команды:"
	@echo "  make help    - показать эту справку"
	@echo "  make init    - создать .env при отсутствии и заполнить пустой POSTGRES_PASSWORD"
	@echo "  make up      - выполнить init, собрать и запустить контейнеры"
	@echo "  make start   - запустить ранее остановленные контейнеры"
	@echo "  make stop    - остановить контейнеры (данные БД сохраняются)"
	@echo "  make down    - удалить контейнеры (данные БД сохраняются)"
	@echo "  make logs    - вывести логи сервисов"
	@echo "  make status  - показать состояние контейнеров"
	@echo "  make test    - проверить миграции и прогнать тесты БД"
	@echo "  make clean   - ВНИМАНИЕ! Удаляет том БД и все данные, контейнеры и локальные образы"

init:
	@set -eu; \
	umask 077; \
	if [ -f .env ]; then \
		src=.env; \
		pattern='^POSTGRES_PASSWORD=\([[:space:]]*\)$$'; \
	else \
		src=.env.example; \
		pattern='^POSTGRES_PASSWORD=[^[:cntrl:]]*\([[:space:]]*\)$$'; \
	fi; \
	if ! grep -q '^POSTGRES_PASSWORD=' "$$src"; then \
		echo "В $$src отсутствует строка POSTGRES_PASSWORD=" >&2; exit 1; \
	fi; \
	if ! grep -q "$$pattern" "$$src"; then exit 0; fi; \
	password=$$(openssl rand -hex 32); \
	tmp=$$(mktemp .env.XXXXXX); \
	trap 'rm -f "$$tmp"' EXIT; \
	sed "s|$$pattern|POSTGRES_PASSWORD=$$password\1|" "$$src" > "$$tmp"; \
	mv "$$tmp" .env; \
	echo "В .env записан случайный POSTGRES_PASSWORD"

up: init
	docker compose up -d --build --wait
	@echo "UI:  http://$$(docker compose port frontend 8080)"
	@echo "API: http://$$(docker compose port backend 8000)/docs"

start:
	docker compose start

stop:
	docker compose stop

down:
	docker compose down

logs:
	docker compose logs -f

status:
	docker compose ps

test:
	docker compose exec -T backend python /database/migrate.py --check
	@for f in database/tests/test_*.py; do \
	  echo "=== $$f ==="; \
	  docker compose exec -T backend python "/$$f" || exit 1; \
	done

clean:
	docker compose down -v --rmi local
