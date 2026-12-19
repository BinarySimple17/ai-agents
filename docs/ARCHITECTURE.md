# Architecture

Полная архитектурная спецификация — архитектурный пакет v1.12: [arch-package.md](arch-package.md)
(порядок чтения, матрица «вопрос → документ», история), живые прикладные требования —
[prd.md](prd.md); историческая полная спецификация — `.docs/hw-01/README.md` (вне гита,
READ ONLY — D-011; `hw-01/README.md` — решение ДЗ-1, ужатый артефакт сдачи). Этот файл —
краткая свёртка, с которой агент стартует сессию; при расхождении источник — пакет.

## Overview

**Построено (as-is, MVP на compose):** CLI-контур (`apps/cli.py --fsm --token`) и HTTP-вход
`agent-api` (`src/apps/agent_api.py`: `POST /ask` SSE, `POST /ask/{thread_id}/resume`,
`/livez`, `/readyz`, `/metrics`; feat-027/S50, ADR-012) — оба исполняют один и тот же
целевой FSM (`resolve_access → clarify? → solve → interpret`, S11006):
маршрут ведёт код, модель наполняет узлы (ADR-002); тул-контур удалён (BL-048/D-041, коммит
1533749 на `inter/hw05-hw06`); SQL проходит AST-валидатор sqlglot
(`application/services/validate_sql_service.py`) и исполняется под read-only ролью `agent_ro`;
веб-вход (S52–S54) — `frontend` (NiceGUI) и `auth` (JWT) за дверью `Envoy`: наружу
публикуется только `127.0.0.1:${GATEWAY_PORT}`, `/api/ask` (и `/api/ask/*`) защищён cookie-JWT, сервисы не
имеют published-портов (ADR-012 v1.3);
инфраструктура — compose из четырёх сервисов данных: control PostgreSQL 17 + pgvector (5432),
business PostgreSQL 17 (5433, split — единственная топология с S11001, ADR-013 v2), Neo4j, Valkey;
наблюдаемость — JSONL-трейсер и консольные события + писатель `query_trace`/`agent_audit`
под INSERT-only ролью `agent_trace` (feat-026/S49: одна строка на прогон, `node_timings`, fail-open;
аналитический слой — views `v_metrics_*` для роли `agent_analytics`); live-стек OTel — S18
(профиль `observability`, ADR-010 v1.5); контроль качества — eval-сет ДЗ-06 (`apps.eval_run`,
детерминированный верификатор, отчёт метрик из `v_eval_runs`; S55/feat-032).

**Целевое (не построено):** очередь прогонов N1 — arq-воркеры `agent-worker` с очередью в Valkey
(развёртывание — [c4-l2](diagrams/c4-l2-container.md); ADR-012 §3.4 — триггеры перехода;
ретрай/идемпотентность — BL-053); k8s/minikube — целевой N1 по ADR-012 (BL-028 закрыт —
решение принято, реализации нет). Live-наблюдаемость (Jaeger + Prometheus + Grafana,
Alertmanager опц.) **построена** S18 и в «целевое» не входит.

**Стек (D-017):** Python 3.13, LangGraph (FSM), pydantic, psycopg 3, neo4j, redis-py, sqlglot;
LLM — за OpenAI-совместимым шлюзом (облако routerai.ru или локальный LM Studio по умолчанию —
D-020) с Intent-Based роутингом «узел → навык → модель» (cheap/mid/strong, ADR-007).
Оркестрация — workflow-скелет: FSM на коде с агентным ядром (ADR-002); модель наполняет узлы,
код ведёт маршрут (цикл самокоррекции замкнут внутри машины: `generate → validate → execute
→ diagnose → generate`; S34 — перепланирование `diagnose_error → plan_joins` при объекте
вне плана, fuse ≤ 3 исполнений — ADR-002 v1.8, state-agent v1.9). **Целевая оркестрация —
ADR-014**: FSM + ReAct, где ReAct solve-ядро ведёт содержательную работу через Tool Gateway,
а безопасность, лимиты и терминальность остаются на коде; реализация — в новом ответвлении
от V5, as-is описание выше сохраняется для замороженной линии MVP/V5. **Факт S11005:** целевой макро-FSM + ReAct solve-подграф (`resolve_access → clarify? → solve → interpret`, терминалы на `TerminalOutcome`) и шесть базовых инструментов (`inspect_schema`, `search_knowledge`, `find_join_paths`, `validate_sql`, `execute_query`, `finish`) собраны через `composition.build_target_fsm`; `validate_sql`/`execute_query` проходят полный рубеж `ValidateSqlService.validate` с код-собранным `JoinPlan`+`Skeleton`, `execute_query` перепроверяет валидацию/права перед `SQLExecutor`, `finish` — кодовый гейт артефакта; трасса `solve.step`/`solve.tool`. **Факт S11006:** целевой маршрут — единственный исполняемый в runtime: `composition.container` собирает `build_target_fsm` (тот же checkpointer), оборачивает `LangGraphRunner(target.app)` в `SchemaFreshnessRunner → GraphSyncRunner → TraceFinalizerRunner`; CLI/API/frontend/eval идут через `answer_question` только в `solve`; старый V5 pipeline/`node_overrides` не собираются и не выбираются флагом (`AGENT_MODE` нет), мёртвый код V5 удаляется в S11013. `interpret` — детерминированный гейт после валидного `finish` (санитизированный `finish.summary`/компактный результат, без LLM вне `ReactBudget`); `degrade`/`budget_stop` получают безопасные тексты/`cause` от application-кода (`budget_stop` — `incomplete=True`); `budget_used`/`cost_rub` пишутся из `BudgetGuard`; единая фабрика стартового state (`initial_state`); `clarify`/interrupt/resume — S11009 (passthrough до неё, R7 D-065); ReAct-панели SSE — BL-105; integration-тесты V5-механик явно отделены в `tests/integration/_legacy_v5.py`.  **Факт S11007:** контекстные инструменты solve доведены до полного вида — `inspect_schema` (метаданные каталога `display_name`/алиасы с деградацией при сбое), `search_knowledge` (`doc_kinds` и post-filter `NOISE` без подмены замера), `find_join_paths` (`EntityResolver` + якоря глоссария `get_by_kind(GLOSSARY)`, фильтрация кандидатов по обязательным таблицам/однотабличный путь, кап 5, типизированные `QueryPlan`-кандидаты); `QueryPlan` (`domain/query_plan.py` = `JoinPlan` + `required_tables`) — единый план артефакта solve и внутренних кандидатов (`SolveState.plan_candidates`); `validate_sql`/`execute_query`/`finish` сверяют SQL-план с код-кандидатами (совпадение таблиц и `graph_version`); единый ассемблер «путь+семантика→JoinPlan» с LEFT-ориентацией/temporal в общем хелпере `plan_candidates.py` (V5 делегирует, D-067). Факт S11004: контракты solve, каталог, `ToolGateway` и бюджеты.

## Components

Код-архитектура — по `code-architecture-draft.md` §2 (вне гита; слои и порты — [c4-l2](diagrams/c4-l2-container.md)) с поправкой D-009: весь код — в `src/` (пакет, apps, миграции Alembic, тесты):

| Компонент | Ответственность | Технология |
|---|---|---|
| `src/apps/` (cli, agent_api, auth_service, frontend + frontend_view, generate_auth_keys, ingest_schema, index_knowledge, sync_graph, plan_joins_demo, bench_retrieval, eval_run + eval_dataset/eval_verifier/eval_report) | точки входа MVP: CLI-прогон (FSM), HTTP-вход `agent-api` (SSE, `/livez`/`/readyz`/`/metrics`; S50), сервис `auth` (`/auth/login`, `/auth/jwks.json`, `/auth/livez`; S53), страница агента `frontend` (FastAPI + NiceGUI, S52), ingest снимка схемы (`make ingest-schema`; S11003), индексация знаний, синк графа, mini-прогон `plan_joins`, бенч retrieval, раннер eval-сета ДЗ-06 (`eval_run` + датасет/верификатор/отчёт, S55). Streamlit-демо не строится (D-040) | Python, argparse, FastAPI, NiceGUI |
| `src/text_to_sql_agent/orchestration/` | LangGraph state machine: граф и условные переходы — только рёбра; целевой контур (S11005): `react_graph.py` — макро-FSM `resolve_access → clarify? → solve → interpret` + ReAct-подграф `reason ⇄ act` и терминалы, `react_routing.py` — кодовые переходы, `lifecycle.py` — общий биндер/терминалы | langgraph |
| `.../application/services/` | по одному классу на узел (clarify, plan_joins, generate_sql, …) + чистая `EntityResolver` (явные сущности вопроса → таблицы по метаданным каталога, S99042); ReAct solve (S11004): `solve_action_parser` (разбор действия модели из tool call), `tool_catalog` (whitelist и pydantic-схемы шести базовых инструментов), `tool_gateway` (единая точка вызова: whitelist/права/бюджет/аудит), `react_budget` (per-run счётчики, капы, M1; S11005: `restore`/`counters`), `solve_sql_validation` (код-сборка `JoinPlan`+`Skeleton` и полный рубеж SQL solve), `react_tool_handlers` (шесть базовых инструментов за портами, deny-by-default, safe-наблюдения), `react_solve_nodes` (`reason`/`act` + целевой детерминированный `interpret` с гейтом `finish`, счётчики/`budget_used` в state, безопасные тексты терминалов `degrade`/`budget_stop`); S11007: `plan_candidates` (общие правила кандидатов/глоссария/ассемблер JoinPlan), `react_tool_handlers` (метаданные/NOISE+`doc_kinds`/`QueryPlan`-кандидаты) | чистая логика + порты |
| `.../application/ports/` | Protocol-интерфейсы: LLMProvider (complete с tools/usage, complete_stream — S19, embed), VectorStore, Reranker (ролевой retrieval, заглушка), SchemaGraphStore (S35: +ensure_synced — сверка ревизий графа на старте прогона), SQLExecutor, SemanticCache (целевой, S16 — порт не создан), AuthProvider + PermissionStore (S05: identity/права; S99042: `table_metadata` / `TableMetadata` каталога; S11003: `columns_catalog` из снимка схемы), EdgeProposalStore (S09/D-030: очередь заявок на рёбра), Tracer, BudgetGuard, GraphRunner (S04; run/resume — interrupt-сессии S08), InterruptGate (S08: пауза узла — interrupt + checkpointer), CatalogRevision (S47: ревизия/живой fingerprint каталога мира, R5; S11003 — `PgCatalogRevision` под `AGENT_RO_DSN`), SchemaSnapshotStore (S11003: текущий снимок business-схемы в control — read/upsert), EvalMetricsReader (S55: метрики eval-отчёта из `v_eval_runs`), Tool (S11004: `ToolDefinition`/`ToolHandler`/`ToolContext` — инструменты solve; S11005: `ToolContext` несёт нормализованные права по колонкам (`permissions_table_map`, плоская и обёрнутая формы) и `artifact` для гейта `finish`; S11007: `ToolContext.question`/`plan_candidates`, `ToolObservation.query_plans` — внутренний канал планов); Tracer (S11005: `EVENT_SOLVE_STEP`/`ROUTE_*` — шаг ReAct-петли) | typing.Protocol |
| `.../domain/` | сущности (AgentState, JoinPlan), value objects, ошибки — без IO, без LLM, без инфраструктурных зависимостей (pydantic для VO допущен — модель данных); `solve.py` (S11004: `SolveAction`/`ToolObservation`/`SolveFinal`, `ToolError`/`ToolPolicyDeniedError`, безопасная обрезка наблюдения; S11005: `SolveState`/`SolveCounters`/`SolveArtifact`/`SolveExecution`/`SolveStatus` — типизированное состояние solve в `AgentState.solve`; S11007: `query_plan.py` — `QueryPlan` (`JoinPlan` + `required_tables`) в артефакте и кандидатах) | Python + pydantic |
| `.../infrastructure/` | адаптеры портов: openai_provider, pgvector_store, neo4j_graph_store, postgres_executor, jsonl_tracer (подпакеты llm/memory/graph/persistence/cache/observability; rerank — `NoopReranker`). Подпакет `observability/` (S18/feat-018): `OtelTelemetry` (спаны/метрики §2.3, финализатор прогона), `json_logging` (JSON-логи с trace_id), `executor` (обёртка `SQLExecutor` → событие `sql.query`), `privacy` (PII-фильтр телеметрии), `terminal_status` (общий маппинг исходов), `PgEvalMetricsReader` (S55: чтение `v_eval_runs` под `agent_analytics`). Пакет `guardrails/` — guardrails времени выполнения на границе API (S51/feat-028): `InputGuard` (I1 длина по код-поинтам после I2, I2 санитайзер `Cc`/`Cf`) и `UserRateLimiter` (token bucket per user в памяти процесса). Подпакет `auth/` (S53/feat-030): `JwtAuthProvider` — адаптер `AuthProvider` (RS256, `iss`/`aud`, алгоритм из Settings) и `AuthService` — логика входа (argon2id, выдача JWT, JWKS, сид демо); фактическое место AST-валидатора — `application/services/validate_sql_service.py` (чистая логика поверх sqlglot, но с обращением к каталогу мира) | psycopg, openai SDK, neo4j, redis-py, sqlglot, opentelemetry |
| `infra/` (корень репо) | as code: дверь `infra/gateway/` (S54/feat-031: `envoy.yaml` — allow-list маршрутов, `jwt_authn` по cookie, таймауты, JSON access-log; `Dockerfile` образа приложения) и плоскость наблюдаемости (S18/feat-018): `infra/observability/prometheus/` (scrape `agent-api:8000`, алерт-правила §4), `grafana/` (provisioning datasource'ов и JSON-дашбордов), `alertmanager/`. Один из путей скоупа правок наравне с `src/`, `docs/`, `solution/` (R4); данные телеметрии — в named volumes compose, не в git | Envoy YAML, Prometheus/Grafana YAML+JSON, Dockerfile |
| `.../config/` | pydantic-settings: единственная точка чтения env | pydantic-settings |
| `.../composition/` | единственное место сборки зависимостей (container; S11004 — `react_runtime.build_react_runtime`: каталог/шлюз и фабрика per-run `ReactBudget` с капами `fsm_max_llm_calls`/`fsm_deadline_s` из `Settings`; S11005 — `build_target_fsm`: сборка целевого графа с шестью инструментами и `restore_budget`; S11006 — `container.build_container` собирает только целевой runtime + `LangGraphRunner(target.app)`, старые V5-сервисы/`node_overrides` не инстанцируются кроме живых потребителей демо/eval) | — |
| `src/migrations/` | инициализация и эволюция схемы БД — две независимые истории Alembic (S11002): `control/` (`alembic.ini`, `alembic_version_control`, `POSTGRES_DSN`; S11003 — `ctrl_0002_schema_snapshot` — `agent_schema_snapshot`) и `business/` (`alembic-business.ini`, `alembic_version_business`, `BUSINESS_POSTGRES_DSN`); прогон `scripts/migrate.sh` / `make infra-migrate`; снимок схемы наполняет `make ingest-schema` | alembic + sqlalchemy |
| `src/tests/` | unit / integration / e2e (БД-тесты скипаются без инфры) | pytest |

Инфраструктура (построено): control PostgreSQL 17 + pgvector (`postgres`, 5432) и business PostgreSQL 17 (`business-postgres`, 5433) — split с S11001 (ADR-013 v2), Neo4j (граф связей, ADR-003 v2.0) и Valkey — docker compose (четыре сервиса базовой инфры). **Дверь прод-контура (S54/feat-031):** профиль `gateway` — Envoy (`infra/gateway/envoy.yaml`) + контейнеры `frontend`/`auth`/`agent-api`; публикуется только `127.0.0.1:${GATEWAY_PORT}`, сервисы — в `internal`-сети без портов; `make infra-gateway-up` / `infra-gateway-down`. **Live-наблюдаемость построена (S18/feat-018, ADR-010 v1.5):** профиль compose `observability` — Jaeger (OTLP/HTTP 4318, Badger), Prometheus (скрейп `/metrics` `agent-api:8000` по сети `telemetry`), Grafana (provisioning datasource'ов и дашборда); Alertmanager — опциональный профиль `observability-alerts` (поднимается `make infra-obs-alerts-up`; live-гейт доставки — `OBSERVABILITY_ALERTS=1`); конфигурация — `infra/observability/`; цели `make infra-obs-up` / `infra-obs-down`. Целевое: k8s-развёртывание N1 — ADR-012 (BL-028 закрыт, реализации нет).

## Boundaries & Layer Model

- Allowed dependencies: `apps → composition → orchestration → application/services → domain`; `infrastructure` реализует порты `application/ports` (зависимость направлена внутрь); domain — без IO, без LLM, без инфраструктурных зависимостей (pydantic для VO допущен — модель данных).
- Forbidden: узлы вызывают друг друга напрямую (только через state machine, ADR-002); бизнес-код читает env мимо `config.Settings`; сборка зависимостей вне `composition`; выполнение SQL в обход read-only роли `agent_ro` и валидатора (ADR-005); LLM управляет маршрутом.
- Границы слоёв проверяются механически — `import-linter`, 10 контрактов в `[tool.importlinter]` (pyproject.toml): два layers, independence `orchestration` ↔ `infrastructure`, семь forbidden — среди них `apps → {infrastructure, orchestration, config}` напрямую (ревью I1 S30) и `langgraph` вне orchestration/infrastructure; `lint-imports` внутри `./init.sh` — нарушение роняет `make check` (S30, FIX-018 — выравнивание c4-l2 с контрактами).

## Constraints

Инварианты, которые нельзя нарушать (полный список MUST NOT — [AGENTS.md](../AGENTS.md#constraints); обоснования — ADR-002/004/005/006/009):

1. **Граница прав = граница мира агента** (ADR-005): подграф, retrieval и DDL — только из `agent_permissions`; валидатор deny-by-default по типам узлов AST + deny-list схем + ACL колонок соединения.
2. **Текст от LLM — не доверенный** (ADR-005, ADR-008; валидатор — единственный рубеж на ребре FSM; тул-контур CLI удалён — BL-048/D-041, «ДВА ребра» S31 — история): AST-валидация до выполнения — FSM-ребро `validate_sql → execute_sql` (скелет не изменён — `skeleton_hash`, джойны ⊆ `edge_id`, вложенные тела — ACL + «таблицы ⊆ план», BL-051(a)); права по verified-identity на каждый прогон; структурированные выходы — pydantic-контракты + constrained decoding/тулы; `EXPLAIN` — да, `EXPLAIN ANALYZE` — никогда.
3. **Выполнение** (ADR-005): read-only роль `agent_ro`, `LIMIT 1000`, `statement_timeout` 30s, RLS + `SET LOCAL app.user_id`, раздельные коннекты планировщик/исполнитель; запись трейса — отдельная INSERT-only роль `agent_trace`; аудит (S8) — append-only, вне state.
4. **Лимиты задаёт код** (ADR-002/004/007): политика ретраев M1 — ≤ 3 попыток на узел (попытка 2 — та же модель + текст ошибки, попытка 3 — уровень вверх при достатке бюджета, D-016); `recursion_limit` на граф; глобальные капы ≤ 10 вызовов / ≤ 90 s / ≤ 2 ₽ с резервом 0,6 ₽ (D-050/D-053: все пять LLM-узлов с внутренним M1-циклом ограничены остатком капа — у `generate_sql`/`interpret_result` несколько вызовов на успешном пути, у `clarify`/`plan_joins`/`diagnose_error` — в M1-ретраях; факт ≤ кап), `budget_stop`: «неполное не выдаётся за полное» — incomplete-флаг; T2 — async/matview/approximate/отказ, не декомпозиция.
5. **Связи не выдумываются** (ADR-006 v1.9): джойны только по активным рёбрам реестра (граф — производный снапшот с `graph_version`; хранилище заменяемо за `find_join_paths()` — D-015; reconciliation-тест), тип/направление — из ребра; SQL не пишется без JoinPlan — явные JOIN скелета — рёбра плана, во вложенных телах — ACL + «таблицы ⊆ план» (BL-051(a)); оператор ребра — контракт v1, только `join_operator='='` (BL-050(c)).
6. **Кэш не отравляется и не обходит гейт** (ADR-009, S7): ключ `rights_hash + graph_version + assumptions`, кэшируется SQL, не результат; на hit — валидация + ACL + `EXPLAIN`; lookup — после `clarify`, `put` — оркестратор по факту успеха.

## Decision Records

14 принятых ADR (ADR-001…014; ADR-012 — топология входа, принят S50, BL-028 закрыт; ADR-014 — целевая оркестрация FSM + ReAct) — реестр: [docs/adr/README.md](adr/README.md); порядок чтения и трассировка FR → ADR — [prd.md](prd.md) §9. Оперативные решения сессий — [DECISIONS.md](../DECISIONS.md); архитектурно значимые из них переносятся в ADR.

## Related Documents

- [Архитектурный пакет](arch-package.md) — порядок чтения, матрица «вопрос → документ», история
- [ТЗ (prd.md)](prd.md) — FR/NFR и матрица трассировки
- [Модель данных (ER)](diagrams/er-data-model.md) — каноническая схема данных и инварианты
- [Контейнеры и развёртывание (C4 L2)](diagrams/c4-l2-container.md) — топология и сетевые границы
- [Веб-вход (sequence)](diagrams/sequence-web-entry.md) — страница → Envoy → `agent-api` (SSE, cookie-JWT)
- [FSM агента](diagrams/state-agent.md) — терминальные исходы и лимиты
- [Карта документации](README.md) — приоритеты источников при конфликте