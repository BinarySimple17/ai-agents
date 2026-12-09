# Architecture

Полная архитектурная спецификация — архитектурный пакет v1.12: [arch-package.md](arch-package.md)
(порядок чтения, матрица «вопрос → документ», история), живые прикладные требования —
[prd.md](prd.md); историческая полная спецификация — `.docs/hw-01/README.md` (вне гита,
READ ONLY — D-011; `hw-01/README.md` — решение ДЗ-1, ужатый артефакт сдачи). Этот файл —
краткая свёртка, с которой агент стартует сессию; при расхождении источник — пакет.

## Overview

**Построено (as-is, MVP на compose):** CLI-контур (`apps/cli.py --fsm --token`) и HTTP-вход
V5 `agent-api` (`src/apps/agent_api.py`: `POST /ask` SSE, `POST /ask/{thread_id}/resume`,
`/livez`, `/readyz` (PG+Valkey+capability+source_catalog), `/metrics`; feat-027/S50, ADR-012) — оба исполняют один и тот же FSM:
маршрут ведёт код, модель наполняет узлы (ADR-002); тул-контур удалён (BL-048/D-041, коммит
1533749 на `inter/hw05-hw06`); SQL проходит AST-валидатор sqlglot
(`application/services/validate_sql_service.py`) и исполняется под read-only ролью `agent_ro`;
веб-вход (S52–S54) — `frontend` (NiceGUI) и `auth` (JWT) за дверью `Envoy`: наружу
публикуется только `127.0.0.1:${GATEWAY_PORT}`, `/api/ask` (и `/api/ask/*`) защищён cookie-JWT, сервисы не
имеют published-портов (ADR-012 v1.3);
инфраструктура — compose из трёх сервисов данных (PostgreSQL 17 + pgvector, Neo4j, Valkey);
наблюдаемость — JSONL-трейсер и консольные события + писатель `query_trace`/`agent_audit`
под INSERT-only ролью `agent_trace` (feat-026/S49: одна строка на прогон, `node_timings`, fail-open;
аналитический слой — views `v_metrics_*` для роли `agent_analytics`); live-стек OTel — S18
(профиль `observability`, ADR-010 v1.5); контроль качества — eval-сет ДЗ-06 (`apps.eval_run`,
детерминированный верификатор, отчёт метрик из `v_eval_runs`; S55/feat-032).

**Целевое (не построено):** очередь прогонов N1 — arq-воркеры `agent-worker` с очередью в Valkey
(развёртывание — [c4-l2](diagrams/c4-l2-container.md); ADR-012 §3.4 — триггеры перехода;
ретрай/идемпотентность — BL-053); k8s/minikube — целевой N1 по ADR-012 (BL-028 закрыт —
решение принято, реализации нет). Live-наблюдаемость (Jaeger + Prometheus + Grafana +
Loki/Alloy, Alertmanager опц.) **построена** (S18, S68) и в «целевое» не входит.

**Стек (D-017):** Python 3.13, LangGraph (FSM), pydantic, psycopg 3, neo4j, redis-py, sqlglot;
LLM — за OpenAI-совместимым шлюзом (облако routerai.ru или локальный LM Studio по умолчанию —
D-020) с Intent-Based роутингом «узел → навык → модель» (cheap/mid/strong, ADR-007).
Оркестрация — workflow-скелет: FSM на коде с агентным ядром (ADR-002); модель наполняет узлы,
код ведёт маршрут (цикл самокоррекции замкнут внутри машины: `generate → validate → execute
→ diagnose → generate`; S34 — перепланирование `diagnose_error → plan_joins` при объекте
вне плана, fuse ≤ 3 исполнений — ADR-002 v1.8, state-agent v1.9).

## Components

Код-архитектура — по `code-architecture-draft.md` §2 (вне гита; слои и порты — [c4-l2](diagrams/c4-l2-container.md)) с поправкой D-009: весь код — в `src/` (пакет, apps, миграции Alembic, тесты):

| Компонент | Ответственность | Технология |
|---|---|---|
| `src/apps/` (cli, agent_api, auth_service, frontend + frontend_view, generate_auth_keys, index_knowledge, sync_graph, plan_joins_demo, bench_retrieval, eval_run + eval_dataset/eval_verifier/eval_report, db_migrate, ingest_source_catalog, reconcile_source_catalog, edge_ci_gate, activate_edge) | точки входа MVP: CLI-прогон (FSM), HTTP-вход `agent-api` (SSE, `/livez`/`/readyz`/`/metrics`; S50), сервис `auth` (`/auth/login`, `/auth/jwks.json`, `/auth/livez`; S53), страница агента `frontend` (FastAPI + NiceGUI, S52), индексация знаний, синк графа, mini-прогон `plan_joins`, бенч retrieval, раннер eval-сета ДЗ-06 (`eval_run` + датасет/верификатор/отчёт, S55), единая точка миграций (`db_migrate` — stamp/upgrade двух историй, S73), ingest снимка каталога источника (S79/S82) и read-only диагностика reconciliation (`reconcile_source_catalog`, S82), offline-команды CI-гейта рёбер: прогон по `draft`-рёбрам (`edge_ci_gate`, S83) и активация по passing-отчёту (`activate_edge` под `registry_writer`, S84). Streamlit-демо не строится (D-040) | Python, argparse, FastAPI, NiceGUI |
| `src/text_to_sql_agent/orchestration/` | LangGraph state machine: граф и условные переходы — только рёбра | langgraph |
| `.../application/services/` | по одному классу на узел (clarify, plan_joins, generate_sql, …) | чистая логика + порты |
| `.../application/ports/` | Protocol-интерфейсы: LLMProvider (complete с tools/usage, complete_stream — S19, embed), VectorStore, SchemaGraphStore (S35: +ensure_synced — сверка ревизий графа на старте прогона), SQLExecutor, SemanticCache (целевой, S16 — порт не создан), AuthProvider + PermissionStore (S05: identity/права), EdgeProposalStore (S09/D-030: очередь заявок на рёбра), Tracer, BudgetGuard, GraphRunner (S04; run/resume — interrupt-сессии S08), InterruptGate (S08: пауза узла — interrupt + checkpointer), CatalogRevision (S47: ревизия каталога мира — ключ кэша A-lite, R5), ColumnsCatalog (S71: интроспекция колонок мира — data plane, R9), EvalMetricsReader (S55: метрики eval-отчёта из `v_eval_runs`) | typing.Protocol |
| `.../domain/` | сущности (AgentState, JoinPlan), value objects, ошибки — без IO, без LLM, без инфраструктурных зависимостей (pydantic для VO допущен — модель данных) | Python + pydantic |
| `.../infrastructure/` | адаптеры портов: openai_provider, pgvector_store, neo4j_graph_store, postgres_executor, jsonl_tracer (подпакеты llm/memory/graph/persistence/cache/observability). Подпакет `observability/` (S18/feat-018): `OtelTelemetry` (спаны/метрики §2.3, финализатор прогона), `json_logging` (JSON-логи с trace_id), `executor` (обёртка `SQLExecutor` → событие `sql.query`), `privacy` (PII-фильтр телеметрии), `terminal_status` (общий маппинг исходов), `PgEvalMetricsReader` (S55: чтение `v_eval_runs` под `agent_analytics`). Пакет `guardrails/` — guardrails времени выполнения на границе API (S51/feat-028): `InputGuard` (I1 длина по код-поинтам после I2, I2 санитайзер `Cc`/`Cf`) и `UserRateLimiter` (token bucket per user в памяти процесса). Подпакет `auth/` (S53/feat-030): `JwtAuthProvider` — адаптер `AuthProvider` (RS256, `iss`/`aud`, алгоритм из Settings) и `AuthService` — логика входа (argon2id, выдача JWT, JWKS, сид демо); фактическое место AST-валидатора — `application/services/validate_sql_service.py` (чистая логика поверх sqlglot, но с обращением к каталогу мира). **Capability-check источника (S76/BL-067 1.5):** `PgCapabilityProbe` — декларативные пробы рубежа 5 под data-каналом (`agent_ro`: read-only, права записи, timeout, гранты по allowlist, RLS по наблюдению, атрибуты роли, `search_path`); координатор `CapabilityMonitor` в composition — старт/периодика/события `capability.*`/гейт FAIL (503 `/readyz` + отказ прогона S9). **Снимок каталога источника (S77–S82/BL-067 2.x):** `PgSourceIntrospector` (интроспекция под `agent_ro`), `PgSourceSnapshotWriter` + `PgSourceSnapshotReader` (control plane), `SnapshotCatalogCache` (A-lite), `build_reconciliation` (S82) и `SourceFreshnessMonitor` в composition — гейт свежести (возраст + живая ревизия) после capability до слота. **CI-гейт и активация рёбер (S83–S84/BL-067 3.x):** `PgEdgeCiProbe` (пробы ключа под `agent_ci_probe`, `ci_report`), `PgEdgeActivator` (вызов `agent_activate_edge`, канал `registry_writer`); политика вердикта — `domain/edge_ci.py`, сборка/события — `composition/edge_ci.py` | psycopg, openai SDK, neo4j, redis-py, sqlglot, opentelemetry |
| `infra/` (корень репо) | as code: дверь `infra/gateway/` (S54/feat-031: `envoy.yaml` — allow-list маршрутов, `jwt_authn` по cookie, таймауты, JSON access-log; `Dockerfile` образа приложения) и плоскость наблюдаемости (S18/feat-018; S68/feat-035 — Loki/Alloy): `infra/observability/prometheus/` (scrape `agent-api:8000`, алерт-правила §4, up-таргеты плоскости), `grafana/` (provisioning datasource'ов, derived fields trace↔logs и JSON-дашбордов `agent-overview`/`app-logs`), `loki/` (single-binary, retention 14д), `alloy/` (сбор логов контейнеров через Docker API), `alertmanager/`. Один из путей скоупа правок наравне с `src/`, `docs/`, `solution/` (R4); данные телеметрии — в named volumes compose, не в git | Envoy YAML, Prometheus/Grafana/Loki/Alloy YAML+JSON, Dockerfile |
| `.../config/` | pydantic-settings: единственная точка чтения env | pydantic-settings |
| `.../composition/` | единственное место сборки зависимостей (container) | — |
| `src/migrations/` | инициализация и эволюция схемы БД — только миграции Alembic (`make infra-migrate`). С S73/BL-067 1.3 — две независимые истории: control (`alembic.ini`, `alembic_version_control`) и business (`alembic-business.ini`, `alembic_version_business`); legacy 0001–0015 заморожена (`alembic-legacy.ini` — только догон). `single` — обе истории на одном PG (co-located), `split` — на двух (S75) | alembic + sqlalchemy |
| `src/tests/` | unit / integration / e2e (БД-тесты скипаются без инфры) | pytest |

Инфраструктура (построено): PostgreSQL 17 + pgvector (официальный образ), Neo4j (граф связей, ADR-003 v2.0) и Valkey — docker compose (три сервиса базовой инфры). **Split-топология — дефолт с cutover S86 (S75, ADR-013 §4a/§4a.12):** профиль compose `split` — `business-postgres` (vanilla `postgres:17`, `127.0.0.1:5433`, сеть `business` только с `agent-api`); цели `make infra-split-up` / `infra-split-migrate` / `infra-split-gateway-up` / `infra-split-down`; окружение — `.env` (split-карта); co-located профиль якорей — `.env.single` (`scripts/single-env.sh`, `.env.single` через `ENV_FILE`). **Дверь прод-контура (S54/feat-031):** профиль `gateway` — Envoy (`infra/gateway/envoy.yaml`) + контейнеры `frontend`/`auth`/`agent-api`; публикуется только `127.0.0.1:${GATEWAY_PORT}`, сервисы — в `internal`-сети без портов; `make infra-gateway-up` / `infra-gateway-down`. **Live-наблюдаемость построена (S18/feat-018, S68/feat-035, ADR-010 v1.6):** профиль compose `observability` — Jaeger (OTLP/HTTP 4318, Badger), Prometheus (скрейп `/metrics` `agent-api:8000` по сети `telemetry`, up-таргеты Loki/Alloy), Grafana (provisioning datasource'ов, derived field `trace_id` ↔ Jaeger и дашбордов `agent-overview`/`app-logs`), Loki (логи всех контейнеров проекта, retention 14д) и Alloy (log-shipper через Docker API); Alertmanager — опциональный профиль `observability-alerts` (поднимается `make infra-obs-alerts-up`; live-гейт доставки — `OBSERVABILITY_ALERTS=1`); конфигурация — `infra/observability/`; цели `make infra-obs-up` / `infra-obs-down`. Целевое: k8s-развёртывание N1 — ADR-012 (BL-028 закрыт, реализации нет).

## Boundaries & Layer Model

- Allowed dependencies: `apps → composition → orchestration → application/services → domain`; `infrastructure` реализует порты `application/ports` (зависимость направлена внутрь); domain — без IO, без LLM, без инфраструктурных зависимостей (pydantic для VO допущен — модель данных).
- Forbidden: узлы вызывают друг друга напрямую (только через state machine, ADR-002); бизнес-код читает env мимо `config.Settings`; сборка зависимостей вне `composition`; выполнение SQL в обход read-only роли `agent_ro` и валидатора (ADR-005); LLM управляет маршрутом.
- Границы слоёв проверяются механически — `import-linter`, 10 контрактов в `[tool.importlinter]` (pyproject.toml): два layers, independence `orchestration` ↔ `infrastructure`, семь forbidden — среди них `apps → {infrastructure, orchestration, config}` напрямую (ревью I1 S30) и `langgraph` вне orchestration/infrastructure; `lint-imports` внутри `./init.sh` — нарушение роняет `make check` (S30, FIX-018 — выравнивание c4-l2 с контрактами).

## Constraints

Инварианты, которые нельзя нарушать (полный список MUST NOT — [AGENTS.md](../AGENTS.md#constraints); обоснования — ADR-002/004/005/006/009):

1. **Граница прав = граница мира агента** (ADR-005): подграф, retrieval и DDL — только из `agent_permissions`; валидатор deny-by-default по типам узлов AST + deny-list схем + ACL колонок соединения.
2. **Текст от LLM — не доверенный** (ADR-005, ADR-008; валидатор — единственный рубеж на ребре FSM; тул-контур CLI удалён — BL-048/D-041, «ДВА ребра» S31 — история): AST-валидация до выполнения — FSM-ребро `validate_sql → execute_sql` (скелет не изменён — `skeleton_hash`, джойны ⊆ `edge_id`, вложенные тела — ACL + «таблицы ⊆ план», BL-051(a)); права по verified-identity на каждый прогон; структурированные выходы — pydantic-контракты + constrained decoding/тулы; `EXPLAIN` — да, `EXPLAIN ANALYZE` — никогда.
3. **Выполнение** (ADR-005): read-only роль `agent_ro`, `LIMIT 1000`, `statement_timeout` 30s, RLS + `SET LOCAL app.user_id`, раздельные коннекты планировщик/исполнитель; запись трейса — отдельная INSERT-only роль `agent_trace`; аудит (S8) — append-only, вне state. На внешнем источнике (ADR-013) рубеж держится контрактом onboarding-kit + capability-check (S76): FAIL обязательной проверки — `/readyz` 503 и отказ прогона до LLM/SQL.
4. **Лимиты задаёт код** (ADR-002/004/007): политика ретраев M1 — ≤ 3 попыток на узел (попытка 2 — та же модель + текст ошибки, попытка 3 — уровень вверх при достатке бюджета, D-016); `recursion_limit` на граф; глобальные капы ≤ 8 вызовов / ≤ 90 s / ≤ 2 ₽ с резервом 0,6 ₽ (`budget_stop`: «неполное не выдаётся за полное» — incomplete-флаг); T2 — async/matview/approximate/отказ, не декомпозиция.
5. **Связи не выдумываются** (ADR-006 v1.20): джойны только по активным рёбрам реестра (граф — производный снапшот с `graph_version`; хранилище заменяемо за `find_join_paths()` — D-015; reconciliation-тест), тип/направление — из ребра; SQL не пишется без JoinPlan — явные JOIN скелета — рёбра плана (однотабличный вопрос — zero-edge план: одна таблица без рёбер, любой JOIN отвергается, BL-109/S91), во вложенных телах — ACL + «таблицы ⊆ план» (BL-051(a)); оператор ребра — контракт v1, только `join_operator='='` (BL-050(c)).
6. **Кэш не отравляется и не обходит гейт** (ADR-009, S7): ключ `rights_hash + graph_version + assumptions`, кэшируется SQL, не результат; на hit — валидация + ACL + `EXPLAIN`; lookup — после `clarify`, `put` — оркестратор по факту успеха.

## Decision Records

13 принятых ADR (ADR-001…013; ADR-012 — топология входа, принят S50, BL-028 закрыт) — реестр: [docs/adr/README.md](adr/README.md); порядок чтения и трассировка FR → ADR — [prd.md](prd.md) §9. Оперативные решения сессий — [DECISIONS.md](../DECISIONS.md); архитектурно значимые из них переносятся в ADR.

## Related Documents

- [Архитектурный пакет](arch-package.md) — порядок чтения, матрица «вопрос → документ», история
- [ТЗ (prd.md)](prd.md) — FR/NFR и матрица трассировки
- [Модель данных (ER)](diagrams/er-data-model.md) — каноническая схема данных и инварианты
- [Контейнеры и развёртывание (C4 L2)](diagrams/c4-l2-container.md) — топология и сетевые границы
- [Веб-вход (sequence)](diagrams/sequence-web-entry.md) — страница → Envoy → `agent-api` (SSE, cookie-JWT)
- [FSM агента](diagrams/state-agent.md) — терминальные исходы и лимиты
- [Карта документации](README.md) — приоритеты источников при конфликте
