# Sequence — веб-вход V5 (страница → Envoy → agent-api)

- **Статус:** каноническая схема v1.2 (2026-12-25 — S11025–S11031/feat-105, ADR-015: добавлен админ-флоу `/admin` → `/api/admin/*` / `/auth/admin/*` — cookie-JWT + `agent_admins`, CSRF/Origin, аудит и refresh; non-admin 403). v1.1 (2026-12-04 — S58/feat-033: в SSE-поток добавлено событие `step` — вход/выход узлов и факты панелей по белому списку; кадр `status` не изменился). v1.0 (2026-12-04 — S56: сквозной сценарий построенного контура V5 — вход через дверь `Envoy`, страница `frontend`, `auth`-вход, SSE-ответ `agent-api`; источники факта — S52/S53/S54, ADR-012 v1.3)
- **Требования prd.md:** FR-1 (вопрос → ответ), FR-6 (identity до агента), FR-11 (трейс/наблюдаемость), NFR-1 (TTFT/латентность), NFR-3 (рубежи)
- **Связанные:** ADR-012 (топология входа), ADR-005 (identity/AuthProvider), ADR-015 (админ-контур), c4-l2 (блок V5), [sequence-query.md](sequence-query.md) (внутренний путь тяжёлого запроса), [api/agent-api-v1.openapi.yaml](../api/agent-api-v1.openapi.yaml)

```mermaid
sequenceDiagram
    autonumber
    actor U as Браузер (пользователь)
    actor ADM as Администратор (platform_admin)
    participant GW as Envoy (дверь, 127.0.0.1:GATEWAY_PORT)
    participant FE as frontend (FastAPI + NiceGUI)
    participant AUTH as auth (FastAPI)
    participant API as agent-api (FastAPI)
    participant FSM as FSM (GraphRunner, один прогон)
    participant PG as PostgreSQL / Valkey

    Note over U,GW: 1. Вход
    U->>GW: GET /login
    GW->>FE: прокси (allow-list)
    FE-->>U: страница входа (нативная форма)
    U->>GW: POST /auth/login (form: имя, пароль)
    GW->>AUTH: прокси
    AUTH->>PG: argon2id-сверка (схема auth, auth_owner)
    AUTH-->>U: 303 + Set-Cookie: auth_token (HttpOnly, SameSite=Lax)

    Note over U,GW: 2. Страница агента
    U->>GW: GET / (cookie auth_token)
    GW->>FE: прокси
    FE-->>U: страница вопроса (auth-режим — identity в cookie auth_token, frontend_session — только dev-вход S52)

    Note over ADM,API: 3. Админ-контур (/admin)
    ADM->>GW: GET /admin (cookie auth_token)
    GW->>FE: прокси (allow-list)
    FE-->>ADM: страница админки (доступ проверяет /api/admin/whoami)
    ADM->>GW: GET /api/admin/whoami (cookie auth_token)
    GW->>API: jwt_authn → /admin/whoami (prefix_rewrite)
    API->>PG: agent_admins: членство (fail-closed)
    alt не администратор
        API-->>ADM: 403 forbidden (identity_rejected, reason=admin_required)
    else администратор
        API-->>ADM: 200 {user_id, is_admin: true}
    end
    ADM->>GW: POST /api/admin/... (cookie, Origin, X-Admin-CSRF: 1)
    GW->>API: jwt_authn → /admin/... (prefix_rewrite)
    API->>API: require_admin → CSRF/Origin → валидация → объект
    API->>PG: мутация + agent_admin_audit_log одной транзакцией (+ refresh при каталоге/ребре)
    API-->>ADM: 200/202 (событие admin.mutation)
    ADM->>GW: POST /auth/admin/users* (cookie, Origin, X-Admin-CSRF: 1)
    GW->>AUTH: jwt_authn → /auth/admin/users*
    AUTH->>PG: auth_owner: пользователи/auth + аудит (agent_admins check)
    AUTH-->>ADM: 201/200 (пароли и хэши не возвращаются)

    Note over U,API: 4. Вопрос (SSE)
    U->>GW: POST /api/ask (cookie auth_token)
    alt нет/невалидный/просроченный токен
        GW-->>U: 401 (до сервиса, default-deny)
    else токен валиден
        GW->>API: POST /ask (cookie сохранён, identity-заголовки клиента стёрты)
        API->>API: verify identity повторно (JwtAuthProvider, cookie приоритетнее Bearer)
        API->>FSM: запуск прогона (один контейнер = один прогон, второй — 503 + Retry-After)
        loop события прогона
            FSM-->>API: graph.node / graph.node.exit (+ solve.step / solve.tool, clarify.interrupt)
            API-->>U: SSE event: status (вход узла)
            API-->>U: SSE event: step (белый список: фазы, тайминги, таблицы/связи/стоимость)
        end
        alt нужен уточняющий вопрос
            FSM-->>API: clarify (thread_id, вопрос)
            API-->>U: SSE event: clarify
            U->>GW: POST /api/ask/{thread_id}/resume
            GW->>API: POST /ask/{thread_id}/resume
            API->>API: владелец resume = user_id чекпоинта (чужой — 404)
            FSM-->>API: продолжение того же прогона
        else терминальный исход
            FSM-->>API: result (answer, SQL, assumptions, cost, flags)
            API-->>U: SSE event: result
        end
        FSM->>PG: trace writer (query_trace / agent_audit, fail-open)
    end

    Note over GW,API: 5. Служебные пути
    U--xGW: /metrics · /livez · /readyz · JWKS → 404 (не публикуются)
    PG-->>API: /readyz — ping PG + Valkey (по сети данных default)
    Note over GW,API: Prometheus скрейбит agent-api:8000 по сети telemetry, спаны — OTLP/HTTP → Jaeger
```

## Чтение схемы

- **Единственная дверь.** Наружу опубликован только `Envoy` (`127.0.0.1:${GATEWAY_PORT}`);
  `frontend`, `auth` и `agent-api` портов не публикуют и живут в `internal`-сети (S54).
  Все пути — allow-list; `/api/ask` (и `/api/ask/*`) требует cookie `auth_token`
  (`jwt_authn`, default-deny), невалидный токен отсекается на двери до сервиса.
- **Две линии проверки identity.** Envoy — ранний отсев, `agent-api` проверяет тот
  же cookie сам (`JwtAuthProvider`); конвертации cookie→Bearer в Envoy нет,
  identity-заголовки клиента стираются. Голый `user_id` — не identity (ADR-005).
- **Пароли вне агента.** `auth` — единственный сервис, читающий схему `auth`
  (`auth_owner`); у агентных ролей грантов нет, схема в deny-list валидатора (S53).
- **Один прогон на процесс.** Синхронный `agent-api` держит SSE весь прогон;
  второй запрос получает `503` + `Retry-After`. Очередь и воркеры — целевой N1
  (ADR-012 §3.4), на этой схеме их нет.
- **Продолжение — только владельцу.** `resume` проверяет `user_id` чекпоинта:
  чужой `thread_id` → 404. В auth-режиме identity — cookie `auth_token` (HttpOnly:
  JS токен не читает); `frontend_session` — только dev-вход S52, в auth-режиме не
  используется.
- **Админ-флоу (S11025–S11031, ADR-015).** `/admin` — страница `frontend` (без
  cookie — 303 на `/login`; доступ проверяет `GET /api/admin/whoami`). Envoy
  пропускает `/api/admin*` и `/auth/admin*` только с валидной cookie-JWT
  (`jwt_authn`, `requires: auth_service`), `agent-api`/`auth` повторно проверяют
  identity и членство в `agent_admins` (fail-closed → 403 `forbidden`,
  `identity_rejected` с `reason=admin_required`). Мутации требуют same-origin
  `Origin`/`Referer` и `X-Admin-CSRF: 1` (иначе 403 `admin.access_denied`), пишут
  `agent_admin_audit_log` в той же транзакции и событие `admin.mutation`; каталог
  и рёбра ставят refresh-job (`ingest → index-knowledge → sync-graph`) в той же
  транзакции. Пароли/хэши не выходят из `auth`; деактивация пользователя —
  двухшагово «снять роли → `is_active=false`».
- **Служебные пути не публикуются.** `/metrics`, `/livez`, `/readyz`, JWKS через
  дверь — 404; Prometheus скрейбит `agent-api:8000` по сети `telemetry` (ADR-010 v1.5).
- **Внутренний путь запроса** (узлы FSM, валидатор, ретраи, executor) — в
  [sequence-query.md](sequence-query.md); эта схема заканчивается на входе в FSM.

---

## Трассировка

Ревизии: v1.2 (S11025–S11031: админ-флоу `/admin`/`/api/admin*`/`/auth/admin*`, ADR-015) · v1.1 (S58: SSE `step`) · v1.0 (S56: построенный веб-вход V5) · Связанные ADR: ADR-005, ADR-010, ADR-012, ADR-015 · Канон: S52/S53/S54, `docs/api/agent-api-v1.openapi.yaml`
