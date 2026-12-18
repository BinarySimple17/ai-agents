# Makefile — все операции репозитория одной командой (см. AGENTS.md).
# Стек: Python 3.13 + uv; инфраструктура — docker compose (PostgreSQL pgvector+AGE, Valkey).

SHELL := /bin/bash
# Цепочка refresh-schema последовательна даже при `make -j`: шаги пишут один снимок/знания/граф.
.NOTPARALLEL:

.PHONY: setup dev check test lint lint-imports e2e infra-up infra-down infra-obs-up infra-obs-alerts-up infra-obs-down infra-migrate infra-gateway-up infra-gateway-down auth-keys ingest-schema refresh-schema index-knowledge sync-graph bench-retrieval mini-eval hw06-demo verify-feature vcr archive new-session close-session session-start session-end clean-check

# Полная установка + верификация с чистого состояния
# (в Makefile — через `bash init.sh`: на Windows make гоняет рецепты через
# cmd.exe, который не исполняет ./init.sh напрямую)
setup:
	bash init.sh

# Полная верификация (единый критерий консистентности репозитория)
check:
	bash init.sh

# Только тесты (тесты с БД скипаются, если инфра не поднята)
test:
	uv run pytest

# Статика: lint + формат (весь код — в src/, включая apps/, миграции и тесты)
lint:
	uv run ruff check src
	uv run ruff format --check src

# Контракты импортов слоёв (S30, import-linter): тот же чек, что в init.sh между
# ruff и pytest — отдельно для быстрой обратной связи при правке импортов
lint-imports:
	uv run lint-imports

# E2E: сквозные проверки (запускаются при изменениях через границы компонентов;
# пустая папка — «no tests collected», не ошибка)
e2e:
	uv run pytest src/tests/e2e -q || [ $$? -eq 5 ]

# Локальный запуск агента (FSM — единственный контур после удаления тул-контура,
# BL-048/D-041): make dev Q="Сколько заказов у клиентов из РФ?"
# Identity (S31): проверенный токен обязателен для любого SQL-контура — берётся
# DEV_TOKEN из .env; TOKEN= переопределяет разово (значения — AGENT_DEV_TOKENS)
dev:
	@test -n "$(Q)" || { echo 'Usage: make dev Q="бизнес-вопрос" [TOKEN=dev-токен]'; exit 2; }
	uv run python -m apps.cli --token "$(TOKEN)" "$(Q)"

# Снимок business-схемы в control-БД (S11003): чтение под AGENT_RO_DSN,
# запись в control через POSTGRES_DSN; идемпотентно по revision_hash
ingest-schema:
	uv run --env-file .env python -m apps.ingest_schema

# Штатная операторская цепочка refresh (S11014, BL-102): снимок → знания → граф.
# Пререквизиты make выполняются последовательно, остановка — на первом упавшем
# шаге (имя цели в выводе make); без $(MAKE) — путь с пробелами ломает sh-обёртку
# на Windows. Реальный эмбеддер — только внутри index-knowledge, не в ingest.
refresh-schema: ingest-schema index-knowledge sync-graph

# Индексация кураторских знаний в pgvector (S06, feat-006): DDL/связи/глоссарий/few-shot;
# идемпотентно по source_ref — повторный запуск обновляет, не дублирует
index-knowledge:
	uv run --env-file .env python -m apps.index_knowledge

# Синк графовой памяти (S07, feat-007): активные строки реестра → Neo4j (только
# топология, ADR-003 v2.1); запускать после правки реестра и перед тестами путей
sync-graph:
	uv run --env-file .env python -m apps.sync_graph

# Бенч retrieval (S26, feat-021): hit@5 dense-only vs гибрид на фиксированных
# русских вопросах; инвариант D-026 «гибрид ≥ dense» — код 1 при обратном
# (ручная Layer-3 операция: реальный эмбеддер шлюза, тестами не вызывается)
bench-retrieval:
	uv run --env-file .env python -m apps.bench_retrieval

# Mini-eval FSM-контура (HW-05): 12 вопросов из hw-05/mini-eval.json, живой
# шлюз; токены ролей — AGENT_DEV_TOKENS из .env.local; отчёты — .harness/eval/mini-eval/
# ARGS="--only q1,q10" — выборочный прогон
mini-eval:
	uv run --env-file .env python -m apps.mini_eval $(ARGS)

# Тестовый прогон HW-06 «с нуля»: инфра + миграции/сид + граф/индекс знаний +
# Envoy/auth/observability + mini-eval + живые сценарии ДЗ и сводка в .harness/hw06-demo/
hw06-demo:
	bash scripts/hw06-demo.sh

# --- Инфраструктура (control postgres + business-postgres, Neo4j, Valkey) ---

infra-up:
	docker compose up -d --build --wait
	docker compose exec -T postgres pg_isready -U $${POSTGRES_USER:-postgres} -d $${POSTGRES_DB:-agent}
	docker compose exec -T business-postgres pg_isready -U $${BUSINESS_POSTGRES_USER:-postgres} -d $${BUSINESS_POSTGRES_DB:-business}

# Оба профиля (D-023/S18 R4): базовая инфра (включая business-postgres) + плоскость
# телеметрии, если поднята. Профиль gateway (S54) гасится тоже — иначе `make infra-down`
# оставлял бы дверь висеть. Данные телеметрии и томов не удаляются (`down` без `-v`).
infra-down:
	docker compose --profile gateway --profile observability --profile observability-alerts down

# Observability Plane (S18/feat-018, ADR-010 §4): jaeger + prometheus + grafana.
# --wait ждёт healthchecks (старт Grafana после healthy Prometheus).
infra-obs-up:
	docker compose --profile observability up -d --wait

# Опциональный профиль алертов: Alertmanager (+ Prometheus delivery).
# Live-гейт доставки включается OBSERVABILITY_ALERTS=1 (иначе тест скипается).
infra-obs-alerts-up:
	docker compose --profile observability --profile observability-alerts up -d --wait

# Только сервисы плоскости: `down` без имён гасит весь проект (postgres/neo4j/
# valkey тоже) — против ожидания от имени цели; данные не теряются (ревью S18 M7).
infra-obs-down:
	docker compose --profile observability --profile observability-alerts rm -sf jaeger prometheus grafana alertmanager

# Инициализация схемы БД — только миграциями Alembic (D-009, S00 правило 5).
# Две независимые истории (S11002): scripts/migrate.sh применяет control к
# POSTGRES_DSN и business к BUSINESS_POSTGRES_DSN (preflight legacy-тома).
infra-migrate:
	bash scripts/migrate.sh

# Пара ключей JWT для сервиса auth (S53): .secrets/ вне git, без перезаписи.
auth-keys:
	uv run python -m apps.generate_auth_keys

# Дверь прод-контура (S54/feat-031): Envoy + контейнеры frontend/auth/agent-api.
# Миграции — до старта (схема auth и сид демо-пользователей обязательны), затем
# `--wait` ждёт healthchecks; наружу публикуется только 127.0.0.1:${GATEWAY_PORT}.
infra-gateway-up: infra-up
	@test -f .secrets/auth-jwt.pem -a -f .secrets/auth-jwt.pub.pem || \
		{ echo "Нет ключей JWT — выполните: make auth-keys (S53)"; exit 2; }
	# Миграции — до старта сервисов (не через $(MAKE): на Windows путь make с
	# пробелами/скобками ломает sh-обёртку рецепта).
	bash scripts/migrate.sh
	docker compose --profile gateway up -d --build --wait
	@echo "Gateway: http://127.0.0.1:$${GATEWAY_PORT:-8088}/"

# Только сервисы двери (как infra-obs-down): базовая инфра остаётся поднятой.
infra-gateway-down:
	docker compose --profile gateway rm -sf envoy frontend auth agent-api

# --- Harness ---

# Верификация одной фичи с записью evidence: make verify-feature F=feat-001
verify-feature:
	bash scripts/verify-feature.sh $(F)

# VCR — доля passing среди активированных фич (WIP=1 → VCR должен быть 1.0)
vcr:
	node -e "const f=require('./feature_list.json').features||[];const a=f.filter(function(x){return x.state==='active'}).length;const p=f.filter(function(x){return x.state==='passing'}).length;const t=a+p;console.log(t===0?'VCR: no activated features yet - OK to activate the first':'VCR = '+p+'/'+t+' = '+(p/t).toFixed(2));"

# Перенос закрытых сессий и беклогов в solution/*/archive/ + анти-раздувание
# «Текущего состояния» в sessions.md (см. scripts/archive.sh)
archive:
	bash scripts/archive.sh

# Механическая часть планирования сессии: копия шаблона + строка реестра;
# нарратив (предусловия/задачи/ловушки) — за агентом (AGENTS.md Startup шаг 4)
new-session:
	bash scripts/new-session.sh S="$(S)" TITLE="$(TITLE)" F="$(F)" ROLE="$(ROLE)" $(FLAGS)

# Механический хвост End of Session: гейты/отчёт/фичи → статус ✅ → реестр →
# «Текущее состояние» → archive → clean-state → commit -F MSG (docs/AGENT-OPERATIONS.md)
close-session:
	bash scripts/close-session.sh S="$(S)" MSG="$(MSG)" SUMMARY="$(SUMMARY)" $(FLAGS)

# Ритуалы начала/конца сессии (см. AGENTS.md: Startup Workflow / End of Session)
session-start:
	@echo "Clock-in: 1) pwd  2) прочитать AGENTS.md  3) создать файл сессии: make new-session S=<ID> TITLE=\"...\" F=<feat-XXX> (механика; нарратив — за агентом) и перевести шапку стартуемой сессии в «◐ в работе» — старт-гейт кусает только её (D-027)  4) прочитать progress.md  5) выбрать ОДНУ фичу из feature_list.json  6) запустить make check"
	bash scripts/guard-subagents.sh --phase start

session-end:
	bash scripts/guard-subagents.sh
	bash scripts/clean-state-check.sh .

# Протокол чистого состояния перед коммитом; многосессионная фича:
#   bash scripts/clean-state-check.sh . feat-0XX  (фича сознательно остаётся active до финальной сессии)
clean-check:
	bash scripts/guard-subagents.sh
	bash scripts/clean-state-check.sh .
