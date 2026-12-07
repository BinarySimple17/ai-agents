# Sequence — веб-вход V5 (страница → Envoy → agent-api)

- **Статус:** каноническая схема v1.3 (2026-12-07 — S82/BL-067 2.7–2.8: после capability — гейт свежести каталога источника (`/ask`, `/resume`: stale/incomplete → 503 `source_catalog_unavailable`); `/readyz` включает `source_catalog`). v1.2 (2026-12-06 — S76/BL-067 1.5: `/readyz` включает `capability` источника; FAIL обязательной проверки — 503 до прогона). v1.1 (2026-12-04 — S58/feat-033: в SSE-поток добавлено событие `step` — вход/выход узлов и факты панелей по белому списку; кадр `status` не изменился). v1.0 (2026-12-04 — S56: сквозной сценарий построенного контура V5 — вход через дверь `Envoy`, страница `frontend`, `auth`-вход, SSE-ответ `agent-api`; источники факта — S52/S53/S54, ADR-012 v1.3)
- **Требования prd.md:** FR-1 (вопрос → ответ), FR-6 (identity до агента), FR-11 (трейс/наблюдаемость), NFR-1 (TTFT/латентность), NFR-3 (рубежи)
- **Связанные:** ADR-012 (топология входа), ADR-005 (identity/AuthProvider), c4-l2 (блок V5), [sequence-query.md](sequence-query.md) (внутренний путь тяжёлого запроса), [api/agent-api-v1.openapi.yaml](../api/agent-api-v1.openapi.yaml)

```mermaid
sequenceDiagram
    autonumber
    actor U as Браузер (пользователь)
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

    Note over U,API: 3. Вопрос (SSE)
    U->>GW: POST /api/ask (cookie auth_token)
    alt нет/невалидный/просроченный токен
        GW-->>U: 401 (до сервиса, default-deny)
    else токен валиден
        GW->>API: POST /ask (cookie сохранён, identity-заголовки клиента стёрты)
        API->>API: verify identity повторно (JwtAuthProvider, cookie приоритетнее Bearer)
        API->>FSM: запуск прогона (один контейнер = один прогон, второй — 503 + Retry-After)
        loop события прогона
            FSM-->>API: graph.node / graph.node.exit (+ вердикты, skeleton.built)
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

    Note over GW,API: 4. Служебные пути
    U--xGW: /metrics · /livez · /readyz · JWKS → 404 (не публикуются)
    PG-->>API: /readyz — ping PG + Valkey + capability + source_catalog (FAIL/stale → 503)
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
- **Служебные пути не публикуются.** `/metrics`, `/livez`, `/readyz`, JWKS через
  дверь — 404; Prometheus скрейбит `agent-api:8000` по сети `telemetry` (ADR-010 v1.5).
- **Внутренний путь запроса** (узлы FSM, валидатор, ретраи, executor) — в
  [sequence-query.md](sequence-query.md); эта схема заканчивается на входе в FSM.

---

## Трассировка

Ревизии: v1.0 (S56: построенный веб-вход V5) · Связанные ADR: ADR-005, ADR-010, ADR-012 · Канон: S52/S53/S54, `docs/api/agent-api-v1.openapi.yaml`
