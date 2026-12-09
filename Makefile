# Makefile — все операции репозитория одной командой (см. AGENTS.md).
# Стек: Python 3.13 + uv; инфраструктура — docker compose (PostgreSQL pgvector+AGE, Valkey).

SHELL := /bin/bash

# Профиль окружения (cutover S86, R2): `.env` — split (дефолт); co-located профиль
# якорей/однотопологического прогона — `.env.single` (scripts/single-env.sh):
# `ENV_FILE=.env.single make infra-up infra-migrate ...`.
ENV_FILE ?= .env

.PHONY: setup dev check check-topologies check-topologies-split check-topologies-single test lint lint-imports e2e infra-up infra-down infra-split-up infra-split-down infra-split-migrate infra-split-gateway-up infra-obs-up infra-obs-alerts-up infra-obs-down infra-migrate infra-migrate-control infra-migrate-business infra-migrate-legacy infra-gateway-up infra-gateway-down hw06-smoke auth-keys index-knowledge ingest-source-catalog reconcile-source-catalog edge-ci-gate activate-edge sync-graph bench-retrieval verify-feature vcr archive new-session close-session session-start session-end clean-check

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

# Гейт обеих топологий (S75/R6): single → split, общий интеграционный subset;
# fail-closed, тома не удаляются. Verification-команда feat-036 (волна 1).
check-topologies:
	bash scripts/check-topologies.sh both

# Только split-проход — шаг CI (split — дефолт после cutover S86).
check-topologies-split:
	bash scripts/check-topologies.sh split

# Только single-проход (co-located профиль `.env.single`) — шаг CI/локальной отладки.
check-topologies-single:
	bash scripts/check-topologies.sh single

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

# Индексация кураторских знаний в pgvector (S06, feat-006): DDL/связи/глоссарий/few-shot;
# DDL-доки — из текущего снимка (S80/BL-067 2.5): сначала make ingest-source-catalog;
# идемпотентно по source_ref — повторный запуск обновляет, не дублирует
index-knowledge:
	uv run --env-file $(ENV_FILE) python -m apps.index_knowledge

# Снимок каталога источника (S79, BL-067 2.3–2.4): офлайн ingest allowlist'а
# agent_data_sources — одна транзакция control, идемпотентно (та же ревизия — no-op),
# FK → очередь agent_fk_candidates. LLM/шлюз не нужен; секретов в выводе нет.
ingest-source-catalog:
	uv run --env-file $(ENV_FILE) python -m apps.ingest_source_catalog

# Диагностика reconciliation «объявлено/физика/гранты» (S82, BL-067 2.7):
# read-only, без записи снимка; код 1 — есть блокирующие классы или сбой чтения.
# Порядок эксплуатации: make reconcile-source-catalog → ingest → index → smoke.
reconcile-source-catalog:
	uv run --env-file $(ENV_FILE) python -m apps.reconcile_source_catalog

# CI-гейт активации рёбер (S83/BL-067 3.1; ADR-006 §4.2): протокол проверок среди
# draft-рёбер — статика из снимка каталога + пробы на источнике под отдельной
# ролью agent_ci_probe (AGENT_CI_DSN). Статус ребра не меняется (активация — S84);
# пишется только ci_report. EDGE=<id> — одно ребро, без него — все draft.
# FK_CANDIDATES=1 (S90/BL-105) — режим очереди: пробы и append-only evidence,
# статус кандидата/ребра не меняется. Passthrough `--flag` через make не работает
# (R5 canon-check S90): режим передаётся переменной.
edge-ci-gate:
	@uv run --env-file $(ENV_FILE) python -m apps.edge_ci_gate $(if $(EDGE),--edge $(EDGE),) $(if $(FK_CANDIDATES),--fk-candidates,)

# Активация draft-ребра по passing-отчёту CI-гейта (S84/BL-067 3.2–3.3;
# ADR-013 §4a.10): канал владельца реестра REGISTRY_WRITER_DSN, DB-гейт
# ctrl_0007 (отчёт v1/passing, edge_version, текущий снимок, оператор '=').
# Без passing-отчёта — отказ (exit 1), ребро не меняется.
activate-edge:
	@test -n "$(EDGE)" || { echo "Usage: make activate-edge EDGE=<edge_id>"; exit 2; }
	@uv run --env-file $(ENV_FILE) python -m apps.activate_edge --edge $(EDGE)

# Синк графовой памяти (S07, feat-007): активные строки реестра → Neo4j (только
# топология, ADR-003 v2.1); запускать после правки реестра и перед тестами путей
sync-graph:
	uv run --env-file $(ENV_FILE) python -m apps.sync_graph

# Бенч retrieval (S26, feat-021): hit@5 dense-only vs гибрид на фиксированных
# русских вопросах; инвариант D-026 «гибрид ≥ dense» — код 1 при обратном
# (ручная Layer-3 операция: реальный эмбеддер шлюза, тестами не вызывается)
bench-retrieval:
	uv run --env-file $(ENV_FILE) python -m apps.bench_retrieval

# --- Инфраструктура (PostgreSQL pgvector+AGE, Valkey) ---

infra-up:
	docker compose --env-file $(ENV_FILE) up -d --build --wait
	docker compose --env-file $(ENV_FILE) exec -T postgres pg_isready -U postgres -d agent

# Оба профиля (D-023/S18 R4): базовая инфра + плоскость телеметрии, если поднята.
# Профиль gateway (S54) гасится тоже — иначе `make infra-down` оставлял бы дверь
# висеть. Данные телеметрии и томов не удаляются (`down` без `-v`).
infra-down:
	docker compose --profile gateway --profile observability --profile observability-alerts --profile split down

# --- Split-топология — дефолт после cutover S86 (S75/BL-067 1.4; ADR-013 §4a) ---
# Окружение — `.env` (split-карта, дефолт): host-DSN data plane → 5433,
# container-DSN → business-postgres. Профиль split не меняет имена/семантику
# single-целей выше (single-профиль — `.env.single`, ENV_FILE). Тома не удаляются.
infra-split-up:
	docker compose --profile split --env-file .env up -d --build --wait
	docker compose --profile split --env-file .env exec -T business-postgres \
		sh -c 'pg_isready -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'

infra-split-down:
	docker compose --profile split --env-file .env rm -sf business-postgres

# control-история → control-PG, business → business-PG (нет stamp: свежие инстансы).
infra-split-migrate:
	bash scripts/migrate-split.sh .env

# Дверь split-топологии: обе плоскости + gateway; single-цель infra-gateway-up
# остаётся одноплоскостной и при DB_TOPOLOGY=split отказывает с подсказкой (R5).
infra-split-gateway-up: infra-split-up
	@test -f .secrets/auth-jwt.pem -a -f .secrets/auth-jwt.pub.pem || \
		{ echo "Нет ключей JWT — выполните: make auth-keys (S53)"; exit 2; }
	bash scripts/migrate-split.sh .env
	docker compose --profile split --profile gateway --env-file .env up -d --build --wait
	@echo "Gateway (split): http://127.0.0.1:$${GATEWAY_PORT:-8088}/"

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
	docker compose --profile observability --profile observability-alerts rm -sf jaeger prometheus grafana alertmanager loki alloy

# Инициализация схемы БД — только миграциями Alembic (D-009, S00 правило 5).
# S73/BL-067 1.3: две истории (control + business); legacy-том конвертируется
# stamp'ом без DDL, свежий — upgrade head обеих (логика — apps/db_migrate.py).
# .env подхватывает uv (--env-file): DSN из окружения, секреты — вне кода.
infra-migrate:
	bash scripts/migrate.sh $(ENV_FILE)

# Отдельная история — для split-стенда S75 (свежий инстанс, DSN через ALEMBIC_DSN).
# На legacy-томе не использовать: stamp/детекцию режима делает infra-migrate.
infra-migrate-control:
	uv run --env-file $(ENV_FILE) alembic -c alembic.ini upgrade head

infra-migrate-business:
	uv run --env-file $(ENV_FILE) alembic -c alembic-business.ini upgrade head

# Догон отставшего legacy-тома до terminal-ревизии 0001–0015 (R5): после него
# infra-migrate штатно сделает stamp. Замороженная цепочка не правится (D-028).
infra-migrate-legacy:
	uv run --env-file $(ENV_FILE) alembic -c alembic-legacy.ini upgrade head

# Пара ключей JWT для сервиса auth (S53): .secrets/ вне git, без перезаписи.
auth-keys:
	uv run python -m apps.generate_auth_keys

# Дверь прод-контура (S54/feat-031): Envoy + контейнеры frontend/auth/agent-api.
# Миграции — до старта (схема auth и сид демо-пользователей обязательны), затем
# `--wait` ждёт healthchecks; наружу публикуется только 127.0.0.1:${GATEWAY_PORT}.
infra-gateway-up: infra-up
	@TOPOLOGY="$${DB_TOPOLOGY:-$$(grep -E '^DB_TOPOLOGY=' $(ENV_FILE) 2>/dev/null | cut -d= -f2-)}"; \
	if [ "$${TOPOLOGY:-split}" = "split" ]; then \
		echo "DB_TOPOLOGY=split: используйте make infra-split-gateway-up (R5 S75)"; exit 2; fi
	@test -f .secrets/auth-jwt.pem -a -f .secrets/auth-jwt.pub.pem || \
		{ echo "Нет ключей JWT — выполните: make auth-keys (S53)"; exit 2; }
	# Миграции — до старта сервисов (не через $(MAKE): на Windows путь make с
	# пробелами/скобками ломает sh-обёртку рецепта). Тот же единый вход, что
	# infra-migrate (S73: две истории, stamp/upgrade).
	bash scripts/migrate.sh $(ENV_FILE)
	docker compose --profile gateway --env-file $(ENV_FILE) up -d --build --wait
	@echo "Gateway: http://127.0.0.1:$${GATEWAY_PORT:-8088}/"

# Только сервисы двери (как infra-obs-down): базовая инфра остаётся поднятой.
infra-gateway-down:
	docker compose --profile gateway rm -sf envoy frontend auth agent-api

# L3 smoke прогонов ДЗ-06 (S69/V6 P): стенд + Envoy + реальный LLM + guard-нога.
# Топология — HW06_SMOKE_TOPOLOGY=single|split|both (дефолт split после S86);
# single идёт по co-located профилю `.env.single`.
# НЕ входит в make check/CI: нужен живой шлюз (D-020). Секреты — только из .env.
hw06-smoke:
	bash scripts/hw06-smoke.sh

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
