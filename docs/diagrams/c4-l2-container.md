# C4 Level 2 — Container

- **Статус:** каноническая схема v2.13 (2026-12-25 — S11025–S11031/feat-105, ADR-015: админ-контур — `/admin` во `frontend`, `/admin/*` в `agent-api`, `/auth/admin/users*` в `auth`, маршруты Envoy `/admin` · `/api/admin*` · `/auth/admin*` (`requires: auth_service`); control-таблицы `agent_admins`, `agent_admin_audit_log`, `agent_refresh_jobs`; расширенная `registry_writer` (без DELETE на реестре/заявках/аудите, `agent_edge_proposals` без INSERT), `auth_owner` — USAGE public + SELECT `agent_admins` + INSERT аудита + DELETE `agent_admins` (ctrl_0004)). v2.12 (2026-12-18 — S11014: `biz_0002_comments` — комментарии business-схемы в снимке/DDL/хэше; `make refresh-schema` — цепочка снимок → знания → граф; freshness-команда `make refresh-schema`). v2.10 (2026-12-18 — S11003: снимок business-схемы `agent_schema_snapshot` в control + `make ingest-schema` под `AGENT_RO_DSN`, freshness-проверка перед прогоном; `columns_catalog`/DDL-знания читают снимок). v2.9 (2026-12-18 — S11002: две независимые истории Alembic control/business, роли/гранты/RLS по плоскостям; business baseline создаёт `agent_ro`/7 таблиц/RLS, control — 5 control-ролей). v2.8 (2026-12-18 — S11001: split-единственная топология — control PostgreSQL 17+pgvector 5432 и business PostgreSQL 17 5433; DSN-карта Settings fail-fast). v2.7 (2026-12-04 — S58/feat-033: SSE-поток V5 несёт `status`/`step`/`clarify`/`result`; событие `step` — телеметрия узлов по белому списку). v2.6 (2026-12-04 — S56: as-is приведён к факту — писатель `query_trace`/`agent_audit` построен (S49), кэш вопросов (S16) не построен и не рисуется; целевой N1 — `/metrics` источник `agent-api` (BL-047 закрыт), NetworkPolicy дополнена ingress только от Envoy, «вход и `/metrics` — BL-047» снято как устаревшее. v2.5 (2026-12-03 — S54/feat-031: в блоке V5 дверь `Envoy` — единственный published port `127.0.0.1:${GATEWAY_PORT}`, allow-list маршрутов, `jwt_authn` по cookie `auth_token` на `/api/ask` (и `/api/ask/*`), `/metrics`·`/livez`·`/readyz`·JWKS — 404; серверный прокси `/api/*` во `frontend` снят; `auth`/`agent-api` в `internal`-сети, Prometheus скрейбит `agent-api:8000`. v2.4 (2026-12-03 — S53/feat-030: в блоке V5 сервис `auth` — `/auth/login`, `/auth/jwks.json`, JWT RS256; `agent-api` проверяет подпись `JwtAuthProvider`; пароли — схема `auth` в БД агента. v2.3 (2026-12-02 — S52/feat-029: в блоке V5 появился сервис `frontend` (FastAPI + NiceGUI, один worker) — страницы `/login` и `/`, серверная cookie-сессия, временный прокси `/api/*` до S54; v2.2 — 2026-12-02 — S18/feat-018: Observability Plane built в блоке V5 (Jaeger/Prometheus/Grafana, профиль compose, OTLP/HTTP, конфигурация `infra/observability/`); v2.1 — 2026-12-02 — S50: блок «V5 (построено): синхронный `agent-api`» между as-is MVP и целевым N1 (ADR-012, BL-028); v2.0 — 2026-12-02 — S36: два блока «as-is: MVP на compose» / «целевой контур N1 (не построен)», факт-синхронизация: валидатор в `application/services`, очередь arq — не Streams (BL-053), дедлайн прогона — FSM-гвард `deadline_at`, Streamlit-демо не строится (D-040); v1.9 — 2026-11-21, S09: пул agent_planner +INSERT заявок `agent_edge_proposals`, миграция 0009, D-030; v1.8 — 2026-11-18: развёртывание N1 — `agent-api` FastAPI/uvicorn + `agent-worker` arq, k8s, NetworkPolicy, OTel; v1.7 — Neo4j вместо AGE; v1.6 — решения владельца FIX-005; v1.5 — ревизия 02 + SAP)
- **Требования prd.md:** FR-1…FR-14 (контур целиком), NFR-1 (p95/TTFT), NFR-7 (смена провайдера конфигом)
- **Связанные:** ADR-002 (state machine), ADR-003 (хранилища: PG + Neo4j), ADR-005 (RBAC, AuthProvider, рубеж БД), ADR-006 (реестр-SoT, синк снапшота графа), ADR-007 (роутер моделей), ADR-008 (принудительные форматы), ADR-009 (кэш), ADR-010 (Observability Plane), ADR-013 (разделение control/data plane — после ДЗ-06); code-architecture-draft.md (слои и порты); observability.md (сигналы); security.md §5 (сеть)

## As-is: MVP на compose (построено)

```mermaid
graph TB
    U["Пользователь<br/>(identity: проверенный токен)"]
    ADMIN["Администратор<br/>(platform_admin: agent_admins + cookie-JWT; /admin)"]
    OWNER["Владелец данных<br/>(data_owner — следующий уровень, ADR-015;<br/>в MVP — platform_admin через /admin)"]

    subgraph APP ["Приложение — один процесс (Python 3.13)"]
        CLI["CLI (apps/cli --fsm --token)<br/>единственный контур исполнения<br/>+ утилиты: index_knowledge · sync_graph · plan_joins_demo · bench_retrieval"]
        FSM["Целевой FSM + ReAct на коде (orchestration + application)<br/>resolve_access → clarify? → solve(reason ⇄ act) → interpret; маршрут — только код (ADR-002/014)<br/>AST-валидатор sqlglot — инструмент validate_sql / validate_sql_service.py<br/>бюджет: per-node M1 + recursion_limit + кап 2 ₽"]
    end

    subgraph DATA ["Data Plane (docker compose, localhost)"]
        PG[("PostgreSQL 17 + pgvector — control plane (5432)<br/>agent_permissions · agent_user_roles ·<br/>agent_relationships (реестр-SoT) · agent_edge_proposals · agent_data_sources ·<br/>agent_knowledge · agent_schema_snapshot (S11003) · settings_version · query_trace · agent_audit · schema auth<br/>S11025–S11031: agent_admins · agent_admin_audit_log · agent_refresh_jobs<br/>роли: agent_planner · agent_trace · registry_writer (расширена, без DELETE на реестре/заявках/аудите) · agent_analytics · auth_owner (+USAGE public/SELECT agent_admins/INSERT аудита)<br/>миграции — Alembic (D-009, control head ctrl_0004; business head biz_0002)")]
        PGB[("PostgreSQL 17 — business plane (5433, split S11001)<br/>S11002: 7 бизнес-таблиц · демо-данные · RLS · роль agent_ro (read-only)<br/>история business — Alembic (S11002)")]
        NEO[("Neo4j — граф связей (ADR-003)<br/>производный снапшот active-рёбер;<br/>ensure_synced по ревизии реестра (S35); graph_version — пин на прогон")]
        VK[("Valkey — чекпоинтер сессий clarify<br/>TTL 10 мин (кэш вопросов и очередь — целевое,<br/>не построены)")]
    end

    LLM["LLM-шлюз (OpenAI-совместимый)<br/>локальный LM Studio — дефолт (127.0.0.1:1234, D-020)<br/>или облако routerai.ru · роли cheap/mid/strong (ADR-007)"]
    TRACE["Трейс: JSONL-файл + консольные события<br/>(TeeTracer: ConsoleTracer + JsonlTracer);<br/>писатель query_trace/agent_audit — S49 (построен)"]

    U -->|"вопрос + токен"| CLI
    CLI --> FSM
    FSM -->|"права, retrieval, EXPLAIN, INSERT заявок (agent_planner)"| PG
    FSM -->|"исполнение SQL (agent_ro, read-only, RLS + SET LOCAL)"| PGB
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
    ADM["Администратор platform_admin<br/>(cookie auth_token + agent_admins; CSRF/Origin)"]
    CLI["CLI (apps/cli --fsm --token)<br/>локальный контур ДЗ"]

    subgraph V5 ["контур входа V5 — дверь + три процесса (Python 3.13, FastAPI/uvicorn)"]
        GW["Envoy (infra/gateway/envoy.yaml, S54; S11025 админ-маршруты)<br/>127.0.0.1:${GATEWAY_PORT} — единственный published port<br/>jwt_authn: cookie auth_token на /api/ask* · /api/admin* · /auth/admin* (default-deny)<br/>allow-list; identity-заголовки клиента стираются<br/>/metrics · /livez · /readyz · JWKS → 404"]
        FE["frontend (src/apps/frontend.py: сборка; страницы — frontend_login/frontend_agent/frontend_admin)<br/>FastAPI + NiceGUI, один worker<br/>/login · / — страница агента · /admin — админка (S11025–S11033)<br/>auth-режим — identity в cookie auth_token (HttpOnly);<br/>frontend_session — только dev-вход S52<br/>прокси /api/* снят: маршрут держит Envoy"]
        AUTH["auth (src/apps/auth_service.py)<br/>POST /auth/login — пароль → RS256-JWT в cookie auth_token<br/>GET /auth/jwks.json · GET /auth/livez<br/>S11026: /auth/admin/users* (JWT+agent_admins, CSRF, аудит; last_admin)<br/>схема auth (auth_owner): пароли вне агентных ролей"]
        API["agent-api (src/apps/agent_api.py)<br/>POST /ask — SSE · POST /ask/{thread_id}/resume — SSE<br/>GET /livez · GET /readyz (PG+Valkey) · GET /metrics<br/>S11025–S11030: /admin/* (whoami, audit, roles, permissions, catalog,<br/>schema/status, refresh/jobs, relationships, proposals) — CSRF+аудит<br/>verify identity (cookie/Bearer) → прогон; один контейнер; один прогон (503)"]
        FSM["FSM на коде (orchestration + application)<br/>тот же GraphRunner.run/resume (синхронный)<br/>SSE-sink трейсера → события status/step/clarify/result"]
    end

    subgraph DATA ["Data Plane (docker compose, localhost)"]
        PG[("PostgreSQL 17 + pgvector — control plane (5432)<br/>то же, что в as-is")]
        PGB[("PostgreSQL 17 — business plane (5433)<br/>7 бизнес-таблиц · agent_ro")]
        NEO[("Neo4j — граф связей")]
        VK[("Valkey — чекпоинтер clarify (TTL 600 s)")]
        TRACE[("query_trace / agent_audit<br/>(писатель S49)")]
    end

    LLM["LLM-шлюз (OpenAI-совместимый)<br/>локальный LM Studio — дефолт (D-020)"]

    subgraph OBSV5 ["Observability Plane (S18/feat-018, ADR-010 v1.5, профиль observability)"]
        PROM["Prometheus — скрейп /metrics"]
        JAE["Jaeger all-in-one — OTLP/HTTP (4318)"]
        GRAF["Grafana — дашборд + datasource'ы"]
    end

    U -->|"HTTP/WS (cookie auth_token)"| GW
    ADM -->|"HTTP (cookie auth_token + X-Admin-CSRF)"| GW
    GW -->|"/login · / · /admin · /auth/logout · /auth/dev · /_nicegui*"| FE
    GW -->|"/api/ask* · /api/admin* (после jwt_authn)"| API
    GW -.->|"/auth/login · /auth/admin* (jwt_authn на /auth/admin*)"| AUTH
    AUTH -->|"пароли (схема auth); SELECT agent_admins; аудит"| PG
    API -->|"админ-запись (registry_writer) + аудит (agent_admin_audit_log)"| PG
    CLI --> FSM
    API --> FSM
    API -->|"readyz: ping"| PGB
    API -->|"readyz: ping"| VK
    FSM -->|"права/знания/трейс (control)"| PG
    FSM -->|"исполнение SQL (agent_ro)"| PGB
    FSM --> NEO
    FSM --> VK
    FSM --> LLM
    FSM -.->|"события/спаны"| TRACE
    API -.->|"спаны OTLP/HTTP"| JAE
    PROM -.->|"/metrics"| API
    GRAF --> PROM
    GRAF --> JAE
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
> **Админ-контур (S11025–S11031, ADR-015):** `/admin` — страница `frontend` (доступ
> проверяет `GET /api/admin/whoami`); `/api/admin/*` → `agent-api /admin/*` и
> `/auth/admin/*` → `auth` требуют cookie-JWT (`jwt_authn`) и членства в `agent_admins`;
> мутации — same-origin `Origin` + `X-Admin-CSRF: 1`, аудит в `agent_admin_audit_log`
> той же транзакцией; запись — `registry_writer` (без DELETE на реестре/заявках/аудите,
> `agent_edge_proposals` без INSERT), `auth_owner` — только `USAGE public` + `SELECT
> agent_admins` + `INSERT` аудита (+ `DELETE agent_admins` с S11026); refresh-job
> `agent_refresh_jobs` — один `running`, `POST /api/admin/refresh` аудируется в
> транзакции создания. Дверь не публикует `/metrics`/`/livez`/`/readyz`/JWKS.
> Падение процесса теряет незавершённый прогон; ретрай и HA — триггеры ADR-012 §3.4.
> Плоскость телеметрии (S18) — отдельные контейнеры профиля `observability`
> в собственной compose-сети, порты только `127.0.0.1`; Alertmanager — опциональный
> профиль `observability-alerts`; Prometheus скрейбит `agent-api:8000` по сети `telemetry`.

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
> control/data plane — ADR-013 v2 (split реализован S11001–S11003).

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
- **Админ-контур (S11025–S11031, ADR-015):** `platform_admin` — запись в
  `agent_admins` (seed `u_admin`), не бизнес-роль; `agent-api` (`/admin/*`) и `auth`
  (`/auth/admin/users*`) проверяют JWT + членство в `agent_admins` на каждый запрос,
  cookie-JWT обязателен (`jwt_authn` в Envoy, `requires: auth_service`), мутации —
  same-origin `Origin`/`Referer` + `X-Admin-CSRF: 1`; каждая мутация пишет
  append-only `agent_admin_audit_log` в той же транзакции. Каталог/связи/заявки —
  под `registry_writer` (без DELETE реестра/заявок, заявки только INSERT через
  `agent_planner`), пароли — `auth_owner` (`USAGE public` + `SELECT agent_admins`
  + `INSERT` аудита; `DELETE agent_admins` с S11026). `agent_refresh_jobs` — один
  `running`-job (`ingest → index-knowledge → sync-graph`), `rerun_requested` в
  транзакции мутации, рестарт → `failed (interrupted)`, `/readyz` не зависит;
  `agent_edge_proposals` — `SELECT/UPDATE` (`dismiss` ставит `rejected`, без DELETE,
  `accepted` в MVP не пишется). Дверь не публикует `/metrics`/`/livez`/`/readyz`/JWKS.
- **Очередь в целевом контуре — arq поверх Valkey:** arq хранит задачи в zset и
  строковых ключах, **Streams не используются** (BL-053, решение 2026-11-26).
  Ретраи джобов на уровне очереди не проектировались: ретраи — политика M1 в FSM.
- **PostgreSQL — две плоскости (split с S11001, ADR-013 v2):** control (pgvector + настройки +
  трейс + аудит, порт 5432) и business (7 демо-таблиц, порт 5433). Раздельные psycopg-пулы по ролям:
  планировщик (`agent_planner` — retrieval, настройки, `EXPLAIN`, INSERT заявок S09), исполнитель
  (`agent_ro` — read-only на business, RLS + `SET LOCAL app.user_id`, без служебных схем), трейс
  (`agent_trace`, INSERT-only), владелец реестра (`registry_writer`; с S11025 — расширенная запись
  админ-контура: CRUD прав/ролей/каталога, реестр связей без DELETE, заявки SELECT/UPDATE без
  INSERT/DELETE, refresh-job SELECT/INSERT/UPDATE без DELETE, аудит SELECT/INSERT без UPDATE/DELETE;
  `auth_owner` — `USAGE public` + `SELECT agent_admins` + `INSERT` аудита + `DELETE agent_admins`
  (ctrl_0004)). Снимок схемы (S11003):
  `make ingest-schema` читает business под `agent_ro` и пишет `agent_schema_snapshot` в control
  сервисным DSN; перед прогоном `SchemaFreshnessRunner` сверяет живой fingerprint с ревизией снимка
  (stale/нет снимка/недоступность — fail-closed `make refresh-schema`; штатная цепочка
  `make refresh-schema` = ingest → index-knowledge → sync-graph). Pooler — только transaction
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
  `application` (сервисы узлов + порты `LLMProvider`, `VectorStore`, `Reranker`, `SchemaGraphStore`,
  `SQLExecutor`, `SemanticCache` (целевой, S16 — порт не создан), `AuthProvider`, `PermissionStore`, `EdgeProposalStore`,
  `Tracer`, `BudgetGuard`, `GraphRunner`, `InterruptGate`, `CatalogRevision`)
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
- **Наблюдаемость (построено S18/feat-018):** live-слой — OTel-спаны OTLP/HTTP →
  Jaeger, метрики `/metrics` `agent-api` → Prometheus, JSON-логи с `trace_id`,
  дашборд и алерты §4 → Grafana (Alertmanager — опциональный профиль); таблица
  `query_trace` — system of record (писатель S49). Профиль compose
  `observability`, конфигурация — `infra/observability/`; CLI-прогоны дают спаны,
  но не скрейбятся (ADR-010 v1.4).
- **Точки роста за портами** (не меняя схему): `VectorStore` → отдельная векторная БД;
  `SchemaGraphStore` → альтернативное хранилище снапшота (BFS по adjacency — D-015);
  `AuthProvider` → корпоративный SSO; `SQLExecutor` → внешний источник SAP (QuerySpec по
  HTTPS, ADR-011); `CatalogRevision` → ревизия каталога для A-lite (S47).

---

## Трассировка

Ревизии: v2.13 (S11025–S11031: админ-контур, ADR-015) · v2.12 (S11014: комментарии business-схемы, refresh-цепочка) · v2.5 (S54: дверь Envoy, прокси снят) · v2.4 (S53: auth/JWT) · v2.0 (as-is / целевое, BL-053, S36) · v1.9 (пул agent_planner, заявки) · v1.8 (N1: agent-api/agent-worker, k8s, OTel) · Связанные ADR: ADR-002…011, ADR-013, ADR-015 · Канон: hw-01/README.md §3.2

## Ревизия S11013 (2026-12-19)

- Runtime-контур единственный — целевой FSM+ReAct; V5 pipeline/узлы/сервисы удалены, живые общие примитивы сохранены (`plan_joins_service` — демо, `resolve_access_service` — eval/контейнер, `validate_sql_service`, `clarify_contract`/`clarify_text_guard`, `entity_resolver`, `safe_text`, `m1_policy`, `initial_state`).
- `frontend` показывает карту этапов target (`resolve_access`, `clarify`, `reason`, `act`, `interpret`); `PgTraceWriter` пишет `query_trace`/`agent_audit` из целевого state (`solve.artifact`, `budget_used`) и события `solve.tool(policy_denied)`; V5-события и метрика `agent_validator_rejects_total` удалены.
