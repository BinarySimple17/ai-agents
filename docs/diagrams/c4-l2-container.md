# C4 Level 2 — Container

- **Статус:** каноническая схема v2.12 (2026-12-09 — S86/cutover BL-067: split — дефолт, control-PG/business-PG размечены по плоскостям, co-located профиль якорей `.env.single`; ADR-013 §4a.12). v2.11 (2026-12-09 — S85/BL-067 3.4: offline-тулзы `edge-ci-gate` — прогон CI-гейта `draft`-рёбер (`ci_report`, пробы под `agent_ci_probe`) и `activate-edge` — активация `draft → active` под `registry_writer` (SECURITY DEFINER), в runtime-путь не входят; тест-матрица обеих топологий; cutover — S86). v2.10 (2026-12-07 — S82/BL-067 2.7–2.8: `agent-api` — гейт свежести каталога источника после capability (`/ask`, `/resume`: stale/incomplete → 503 `source_catalog_unavailable`; `/readyz` + `source_catalog`; `/livez` без изменений); `ingest-source-catalog` пишет `reconciliation` и `incomplete`-строки; `reconcile-source-catalog` — read-only диагностика). v2.9 (2026-12-06 — S76/BL-067 1.5: `agent-api` — capability-check источника (`/readyz` + гейт FAIL до прогона), проба под `agent_ro`). v2.8 (2026-12-06 — S68/feat-035: Observability Plane + Loki и Alloy — централизованные логи контейнеров, datasource Loki, `trace_id` ↔ Jaeger, дашборд `app-logs`; ADR-010 v1.6). v2.7 (2026-12-04 — S58/feat-033: SSE-поток V5 несёт `status`/`step`/`clarify`/`result`; событие `step` — телеметрия узлов по белому списку). v2.6 (2026-12-04 — S56: as-is приведён к факту — писатель `query_trace`/`agent_audit` построен (S49), кэш вопросов (S16) не построен и не рисуется; целевой N1 — `/metrics` источник `agent-api` (BL-047 закрыт), NetworkPolicy дополнена ingress только от Envoy, «вход и `/metrics` — BL-047» снято как устаревшее. v2.5 (2026-12-03 — S54/feat-031: в блоке V5 дверь `Envoy` — единственный published port `127.0.0.1:${GATEWAY_PORT}`, allow-list маршрутов, `jwt_authn` по cookie `auth_token` на `/api/ask` (и `/api/ask/*`), `/metrics`·`/livez`·`/readyz`·JWKS — 404; серверный прокси `/api/*` во `frontend` снят; `auth`/`agent-api` в `internal`-сети, Prometheus скрейбит `agent-api:8000`. v2.4 (2026-12-03 — S53/feat-030: в блоке V5 сервис `auth` — `/auth/login`, `/auth/jwks.json`, JWT RS256; `agent-api` проверяет подпись `JwtAuthProvider`; пароли — схема `auth` в БД агента. v2.3 (2026-12-02 — S52/feat-029: в блоке V5 появился сервис `frontend` (FastAPI + NiceGUI, один worker) — страницы `/login` и `/`, серверная cookie-сессия, временный прокси `/api/*` до S54; v2.2 — 2026-12-02 — S18/feat-018: Observability Plane built в блоке V5 (Jaeger/Prometheus/Grafana, профиль compose, OTLP/HTTP, конфигурация `infra/observability/`); v2.1 — 2026-12-02 — S50: блок «V5 (построено): синхронный `agent-api`» между as-is MVP и целевым N1 (ADR-012, BL-028); v2.0 — 2026-12-02 — S36: два блока «as-is: MVP на compose» / «целевой контур N1 (не построен)», факт-синхронизация: валидатор в `application/services`, очередь arq — не Streams (BL-053), дедлайн прогона — FSM-гвард `deadline_at`, Streamlit-демо не строится (D-040); v1.9 — 2026-11-21, S09: пул agent_planner +INSERT заявок `agent_edge_proposals`, миграция 0009, D-030; v1.8 — 2026-11-18: развёртывание N1 — `agent-api` FastAPI/uvicorn + `agent-worker` arq, k8s, NetworkPolicy, OTel; v1.7 — Neo4j вместо AGE; v1.6 — решения владельца FIX-005; v1.5 — ревизия 02 + SAP)
- **Требования prd.md:** FR-1…FR-14 (контур целиком), NFR-1 (p95/TTFT), NFR-7 (смена провайдера конфигом)
- **Связанные:** ADR-002 (state machine), ADR-003 (хранилища: PG + Neo4j), ADR-005 (RBAC, AuthProvider, рубеж БД), ADR-006 (реестр-SoT, синк снапшота графа), ADR-007 (роутер моделей), ADR-008 (принудительные форматы), ADR-009 (кэш), ADR-010 (Observability Plane), ADR-013 (разделение control/data plane — после ДЗ-06); code-architecture-draft.md (слои и порты); observability.md (сигналы); security.md §5 (сеть)

## As-is: MVP на compose (построено)

```mermaid
graph TB
    U["Пользователь<br/>(identity: проверенный токен)"]
    ADMIN["Администратор<br/>(владелец проекта)"]
    OWNER["Владелец данных<br/>(ревью реестра связей — SQL-настройки)"]

    subgraph APP ["Приложение — один процесс (Python 3.13)"]
        CLI["CLI (apps/cli --fsm --token)<br/>единственный контур исполнения<br/>+ утилиты: index_knowledge · sync_graph · plan_joins_demo · bench_retrieval ·<br/>edge_ci_gate · activate_edge (offline CI-гейт рёбер)"]
        FSM["FSM на коде (orchestration + application)<br/>15 узлов; маршрут — только код (ADR-002)<br/>AST-валидатор sqlglot — application/services/validate_sql_service.py<br/>бюджет: per-node M1 + recursion_limit + кап 2 ₽"]
    end

    subgraph DATA ["Data Plane (docker compose, localhost)"]
        PG[("control-PG — PostgreSQL 17 + pgvector<br/>объекты агента: agent_permissions · agent_user_roles ·<br/>agent_relationships (реестр-SoT) · agent_edge_proposals · agent_data_sources ·<br/>settings_version · query_trace · agent_audit · снимки каталога<br/>роли: agent_planner · agent_trace · registry_writer · agent_analytics<br/>миграции — control-история Alembic (D-009); co-located профиль — и бизнес-таблицы")]
        BPG[("business-PG — дефолт после cutover S86 (S75, ADR-013 §4a/§4a.12)<br/>vanilla PostgreSQL 17 · 127.0.0.1:5433 · 7 бизнес-таблиц<br/>профиль compose split (дефолт) · сеть business (только agent-api)<br/>роли: agent_ro (read-only, RLS) · agent_ci_probe<br/>co-located профиль якорей — .env.single (бизнес-таблицы на control-PG)")]
        NEO[("Neo4j — граф связей (ADR-003)<br/>производный снапшот active-рёбер;<br/>ensure_synced по ревизии реестра (S35); graph_version — пин на прогон")]
        VK[("Valkey — чекпоинтер сессий clarify<br/>TTL 10 мин (кэш вопросов и очередь — целевое,<br/>не построены)")]
    end

    LLM["LLM-шлюз (OpenAI-совместимый)<br/>локальный LM Studio — дефолт (127.0.0.1:1234, D-020)<br/>или облако routerai.ru · роли cheap/mid/strong (ADR-007)"]
    TRACE["Трейс: JSONL-файл + консольные события<br/>(TeeTracer: ConsoleTracer + JsonlTracer);<br/>писатель query_trace/agent_audit — S49 (построен)"]

    U -->|"вопрос + токен"| CLI
    CLI --> FSM
    FSM -->|"права, retrieval, EXPLAIN, INSERT заявок (agent_planner)"| PG
    FSM -->|"исполнение SQL (agent_ro, read-only, RLS + SET LOCAL)"| PG
    FSM -->|"find_join_paths / sync"| NEO
    FSM -->|"чекпоинтер clarify (S08); кэш вопросов S16 — не построен"| VK
    FSM -->|"LLM-вызовы по ролям узлов"| LLM
    FSM -.->|"события/спаны"| TRACE
    OWNER -.->|"ревью рёбер (registry_writer) · заявки"| PG
    ADMIN -.->|"JSONL-трейсы, query_trace, аудит"| TRACE
```

## V5 (построено): синхронный `agent-api` + frontend — этап к целевому N1 (ADR-012)

```mermaid
graph TB
    U["Пользователь<br/>(браузер: cookie auth_token; вход через форму двери)"]
    CLI["CLI (apps/cli --fsm --token)<br/>локальный контур ДЗ"]

    subgraph V5 ["контур входа V5 — дверь + три процесса (Python 3.13, FastAPI/uvicorn)"]
        GW["Envoy (infra/gateway/envoy.yaml, S54)<br/>127.0.0.1:${GATEWAY_PORT} — единственный published port<br/>jwt_authn: cookie auth_token на /api/ask* (default-deny)<br/>allow-list; identity-заголовки клиента стираются<br/>/metrics · /livez · /readyz · JWKS → 404"]
        FE["frontend (src/apps/frontend.py)<br/>FastAPI + NiceGUI, один worker<br/>/login · / — страница агента<br/>auth-режим — identity в cookie auth_token (HttpOnly);<br/>frontend_session — только dev-вход S52<br/>прокси /api/* снят: маршрут держит Envoy"]
        AUTH["auth (src/apps/auth_service.py)<br/>POST /auth/login — пароль → RS256-JWT в cookie auth_token<br/>GET /auth/jwks.json · GET /auth/livez<br/>схема auth (auth_owner): пароли вне агентных ролей"]
        API["agent-api (src/apps/agent_api.py)<br/>POST /ask — SSE · POST /ask/{thread_id}/resume — SSE<br/>GET /livez · GET /readyz (PG+Valkey+capability+source_catalog) · GET /metrics<br/>verify identity → capability FAIL (503) → source catalog stale/incomplete (503) → прогон; один контейнер; один прогон (503)"]
        FSM["FSM на коде (orchestration + application)<br/>тот же GraphRunner.run/resume (синхронный)<br/>SSE-sink трейсера → события status/step/clarify/result"]
    end

    subgraph DATA ["Data Plane (docker compose, localhost)"]
        PG[("PostgreSQL 17 + pgvector<br/>то же, что в as-is")]
        NEO[("Neo4j — граф связей")]
        VK[("Valkey — чекпоинтер clarify (TTL 600 s)")]
        TRACE[("query_trace / agent_audit<br/>(писатель S49)")]
    end

    LLM["LLM-шлюз (OpenAI-совместимый)<br/>локальный LM Studio — дефолт (D-020)"]

    subgraph OBSV5 ["Observability Plane (S18/S68, ADR-010 v1.6, профиль observability)"]
        PROM["Prometheus — скрейп /metrics"]
        JAE["Jaeger all-in-one — OTLP/HTTP (4318)"]
        GRAF["Grafana — дашборды + datasource'ы"]
        LOKI["Loki — логи контейнеров (14д)"]
        ALLOY["Alloy — log-shipper (Docker API)"]
    end

    U -->|"HTTP/WS (cookie auth_token)"| GW
    GW -->|"/login · / · /auth/logout · /auth/dev · /_nicegui*"| FE
    GW -->|"/api/ask* (после jwt_authn)"| API
    GW -.->|"POST /auth/login"| AUTH
    AUTH -->|"пароли (схема auth)"| PG
    CLI --> FSM
    API --> FSM
    API -->|"readyz: ping"| PG
    API -->|"readyz: ping"| VK
    API -.->|"capability: read-only/grants/timeout + свежесть каталога (agent_ro, S76/S82)"| PG
    FSM --> PG
    FSM --> NEO
    FSM --> VK
    FSM --> LLM
    FSM -.->|"события/спаны"| TRACE
    API -.->|"спаны OTLP/HTTP"| JAE
    PROM -.->|"/metrics"| API
    GRAF --> PROM
    GRAF --> JAE
    GRAF --> LOKI
    ALLOY -.->|"docker logs"| API
    ALLOY -->|"push"| LOKI
```

> Блок V5 — **построенный этап** (S50, feat-027; ADR-012): синхронный вход,
> очередь и воркеры **не строятся** — это целевой N1 ниже. Наружу публикуется
> только `Envoy` (`127.0.0.1:${GATEWAY_PORT}`); `frontend`/`auth`/`agent-api`
> портов не публикуют и живут в `internal`-сети (bind `0.0.0.0` только внутри
> сети; у `auth` — явным флагом `SERVICE_BIND_PRIVATE_NET`, у `agent-api`
> bind-guard — BL-078). `frontend` (S52) — страницы входа и
> агента; в auth-режиме identity — cookie `auth_token` (HttpOnly, JS токен не читает),
> `frontend_session` — только dev-вход S52; `/api/ask` маршрутизирует Envoy, прокси во
> фронтенде снят (S54). SSE-контракт —
> [docs/api/agent-api-v1.openapi.yaml](../api/agent-api-v1.openapi.yaml).
> Падение процесса теряет незавершённый прогон; ретрай и HA — триггеры ADR-012 §3.4.
> Плоскость телеметрии (S18; S68 — логи) — отдельные контейнеры профиля
> `observability` в собственной compose-сети, порты только `127.0.0.1` (Loki/Alloy
> не публикуются вовсе); Alertmanager — опциональный профиль `observability-alerts`;
> Prometheus скрейбит `agent-api:8000` по сети `telemetry`; Alloy собирает stdout
> контейнеров проекта через Docker API (сокет только у него — допуск ADR-010 §5).

## Целевой контур N1 (не построен)

```mermaid
graph TB
    U["Пользователь<br/>(identity: проверенный токен)"]
    IDP["IdP / портал (внешний)<br/>аутентификация до агента"]
    LLM["LLM-шлюз routerai.ru (внешний)<br/>cheap/mid/strong; тул-based enforcement (ADR-008)"]

    subgraph K8S ["k8s (minikube — целевой dev) — D-017/N1"]
        API["agent-api — FastAPI + uvicorn (async)<br/>POST /ask → 202 + job_id; GET /ask/{id}/stream — SSE<br/>stateless Deployment + HPA"]
        WORKER["agent-worker — arq (Deployment)<br/>очередь в Valkey (zset/строковые ключи; НЕ Streams — BL-053)<br/>прогон FSM-графа; ретраи джобов на уровне очереди — не реализовано"]
        NP["NetworkPolicy:<br/>ingress к agent-api — только от Envoy (дверь V5 сохраняется)<br/>egress — только LLM-шлюз + Data Plane/OBS"]
    end

    subgraph DATA ["Data Plane"]
        PG[("PostgreSQL StatefulSet + PVC<br/>миграции — Alembic Job")]
        NEO[("Neo4j")]
        VK[("Valkey — кэш, checkpointer, очередь")]
    end

    subgraph OBS ["Observability Plane (ADR-010)"]
        JAE["Jaeger all-in-one — трейсы (OTLP)"]
        PROM["Prometheus — метрики, алерт-правила"]
        GRAF["Grafana — дашборды"]
        AM["Alertmanager — webhook (опц.)"]
    end

    U -->|"POST /ask; SSE"| API
    IDP -.->|"проверенная identity"| API
    API -->|"enqueue"| VK
    VK -->|"dequeue"| WORKER
    WORKER --> PG
    WORKER --> NEO
    WORKER --> VK
    WORKER --> LLM
    WORKER -.->|"OTLP-спаны"| JAE
    API -.->|"OTLP"| JAE
    PROM -.->|"скрейп /metrics (источник — agent-api)"| API
    PROM --> GRAF
    JAE --> GRAF
    PROM -.->|"алерты"| AM
```

> Блок «целевой контур» — проектное состояние N1 (ревью-03/D-017), **не построен**:
> ни arq, ни k8s в коде и `pyproject.toml` нет; FastAPI/uvicorn/OTel появились в V5
> (синхронный `agent-api`, блок выше). Вход и `/metrics` **построены** в V5 (BL-047
> закрыт S54; источник `/metrics` — `agent-api`); Streamlit-демо не строится и на схемах
> не показывается. Очередь/воркеры и k8s — остаются целью.
> Топология развёртывания и local-first — ADR-012 (принят S50); разделение
> control/data plane — ADR-013 (реализация волнами после ДЗ-06).

## Чтение схемы

- **As-is — один процесс и compose из трёх сервисов.** CLI исполняет FSM целиком;
  разделение планировщик/исполнитель — по ролям БД, а не по процессам. Дедлайн прогона
  ставит **FSM-гвард** (`deadline_at` в state, проверка перед LLM-узлами), не таймаут
  HTTP-границы; `asyncio.timeout` на границе API — возможная деталь целевого контура,
  не дедлайн прогона (BL-053).
- **V5 — синхронный `agent-api` (ADR-012):** второй процесс рядом с CLI, тот же
  FSM и те же рубежи; SSE-ответ держится весь прогон; контейнер один на процесс,
  одновременно — один прогон (второй получает `503`+`Retry-After`; local-first
  всё равно сериализует генерацию). Очередь, воркеры и ретраи — только целевой N1.
- **Очередь в целевом контуре — arq поверх Valkey:** arq хранит задачи в zset и
  строковых ключах, **Streams не используются** (BL-053, решение 2026-11-26).
  Ретраи джобов на уровне очереди не проектировались: ретраи — политика M1 в FSM.
- **PostgreSQL — единственное хранилище истины** (данные + pgvector + настройки +
  трейс + аудит). Раздельные psycopg-пулы по ролям: планировщик (`agent_planner` —
  retrieval, настройки, `EXPLAIN`, INSERT заявок S09), исполнитель (`agent_ro` —
  read-only, RLS + `SET LOCAL app.user_id`, без служебных схем), трейс (`agent_trace`,
  INSERT-only), владелец реестра (`registry_writer`). Pooler — только transaction
  pooling с `SET LOCAL` (security §2.1).
- **Neo4j и Valkey — производные:** потеря Valkey — деградация скорости; потеря Neo4j —
  деградация планирования («путь не найден»), данные и семантика — в PG (снапшот
  перестраивается из реестра; `ensure_synced` на старте прогона — S35, ADR-006 §4.3).
- **Guardrails и порты — библиотеки, не сервисы:** компоненты того же кода, что и FSM
  (порты приложения); guardrails времени выполнения — `infrastructure/guardrails`
  (`InputGuard` — I1/I2, `UserRateLimiter` — token bucket per user, S51);
  AST-валидатор живёт в `application/services/validate_sql_service.py`.
- **Слои и порты** (code-architecture-draft, AGENTS «Architecture Boundaries»):
  `composition` (DI-сборка) над двумя НЕЗАВИСИМЫМИ ногами — `orchestration` (только рёбра
  графа LangGraph) и `infrastructure` (адаптеры: провайдер LLM, pgvector, neo4j, sqlglot,
  Valkey, DevToken/JWT; единственный вместе с composition читает `config`) — обе внутрь:
  `application` (сервисы узлов + порты `LLMProvider`, `VectorStore`, `SchemaGraphStore`,
  `SQLExecutor`, `SemanticCache` (целевой, S16 — порт не создан), `AuthProvider`, `PermissionStore`, `EdgeProposalStore`,
  `Tracer`, `BudgetGuard`, `GraphRunner`, `InterruptGate`, `CatalogRevision`, `ColumnsCatalog`)
  → `domain` (AgentState, JoinPlan, JoinEdge, QueryPlan, QueryStep, ResultCompact).
  Точки входа `apps` — над `composition`; `apps → {infrastructure, orchestration, config}`
  запрещены напрямую. `orchestration` ↔ `infrastructure` независимы. Правила проверяются
  `import-linter` (10 контрактов, S30).
- **Роутер моделей — свойство провайдера:** `LLMProvider.complete(role, ...)`, три роли
  `cheap / mid / strong`; узлы не знают конкретных моделей (ADR-007). Смена провайдера
  (routerai ↔ LM Studio) — переменная окружения; локальный шлюз — дефолт (D-020).
- **Потоки данных:** вопрос и права — внутрь FSM; наружу — только LLM-промпты (вопрос +
  DDL разрешённых таблиц) и запись трейса/аудита. Результаты SQL уходят к LLM только
  через `compact_result` (`row_count`, агрегаты, ≤ 20 строк, флаги); сырые строки —
  никогда. Аудит (S8) — append-only, отдельно от трейсов.
- **Наблюдаемость (построено S18/feat-018; логи — S68/feat-035):** live-слой — OTel-спаны
  OTLP/HTTP → Jaeger, метрики `/metrics` `agent-api` → Prometheus, JSON-логи с `trace_id`
  → Alloy → Loki (все контейнеры проекта, retention 14д, `trace_id` ↔ Jaeger),
  дашборды `agent-overview`/`app-logs` и алерты §4 → Grafana (Alertmanager —
  опциональный профиль); таблица `query_trace` — system of record (писатель S49).
  Профиль compose `observability`, конфигурация — `infra/observability/`; CLI-прогоны
  дают спаны, но не скрейбятся (ADR-010 v1.4; логи — v1.6).
- **Точки роста за портами** (не меняя схему): `VectorStore` → отдельная векторная БД;
  `SchemaGraphStore` → альтернативное хранилище снапшота (BFS по adjacency — D-015);
  `AuthProvider` → корпоративный SSO; `SQLExecutor` → внешний источник SAP (QuerySpec по
  HTTPS, ADR-011); `CatalogRevision`/`ColumnsCatalog` → снимок каталога control plane
  (`SnapshotCatalogCache`, A-lite по ревизии; S81, ADR-013 §4a.7).

---

## Трассировка

Ревизии: v2.6 (S81: каталог из снимка, A-lite, интроспекция под agent_ro) · v2.5 (S54: дверь Envoy, прокси снят) · v2.4 (S53: auth/JWT) · v2.0 (as-is / целевое, BL-053, S36) · v1.9 (пул agent_planner, заявки) · v1.8 (N1: agent-api/agent-worker, k8s, OTel) · Связанные ADR: ADR-002…011, ADR-013 · Канон: hw-01/README.md §3.2
