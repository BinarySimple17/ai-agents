# S53 — auth: пользователи, JWT, адаптер проверки (BL-047, этап 3)

Этап: V5 (ДЗ-06 «Контроль качества») · окно 15–18.12.2026 | Владелец: агент | Зависимости: S50 | Оценка: 1.5 | Статус: ✅ 2026-12-03
Фичи: feat-030 — auth: пользователи, JWT, адаптер проверки; их dependencies уже в passing
Роль по фиче: закрывает feat-030 — финальная сессия, через make verify-feature

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент; куратор: пользователь. Предмет — третий сервис контура входа (BL-047):
свой `auth` (владелец отверг Keycloak и oauth2-proxy, 2026-11-26): пользователи, хэши паролей,
выдача подписанного токена. Идея подписанного токена и проверки его на стороне агента —
владельца; здесь она обретает код.

Что стоит к старту (сверка кода 2026-12-02, S48): порт `AuthProvider`
(`application/ports/auth_provider.py`: `verify(token) → user_id`), адаптер
`infrastructure/persistence/dev_token_auth.py:21`, выбор адаптера —
`composition/container.py:195`; демо-пользователи и роли — миграция 0003 (`u_analyst`,
`u_logist`, `u_hr`, `agent_user_roles`); `agent-api` (S50) проверяет identity по Bearer-токену
ДО запуска графа. Библиотек хэширования и подписи в зависимостях нет (`pyproject.toml:6-16`;
`httpx>=0.28.1` есть). Канон: BL-047 «Что обязательно сделать правильно» п.1–6, ADR-005
(«аутентификация вне агента», :114-116), security §2 (гранты) и §5, er-data-model
(`user_id` — text без FK: «пользователь — не сущность нашей БД»), ADR-013 (БД агента —
control plane).

Границы скоупа: без Envoy (S54 — `jwt_authn` на гейтвее строится там; здесь — JWKS-эндпоинт
как его источник ключей), без админки пользователей (права меняются SQL, ADR-005; BL-054 — вне
V5), без досрочного отзыва токена (BL-047 п.6: права снимаются в таблицах прав — действуют со
следующего запроса), без OIDC/Keycloak (отклонён владельцем). CLI с дев-токенами остаётся без
изменений (BL-047).

### Правила для исполнителя

1. Ветка `feat-030-auth-jwt` от `milestone/v5`; merge — в `milestone/v5` напрямую (D-045); пуш — по команде владельца.
2. Сервис — `src/apps/auth_service.py` (presentation-слой), сборка — `composition`; `agent-api` и `auth` между собой не общаются: связаны только общим публичным ключом (BL-047: «ни гейтвей, ни агент не могут выпускать токены сами»).
3. Агент не прикасается к паролям (ADR-005): таблица паролей — отдельная роль-владелец; у `agent_ro`, `agent_planner`, `agent_trace` — ноль грантов на неё. Подтверждается тестом на живой БД.
4. Секреты — только в `.env` или `.secrets/` вне git (AGENTS.md Constraints: ключи в код не попадают; в коде — только чтение через `Settings`).
5. Проверка токена — по правилу BL-047 п.4: подпись, срок, `iss`, `aud`; алгоритм фиксирован в конфиге и не берётся из токена.
6. Хэш — `argon2-cffi` (argon2id, дефолтные параметры библиотеки); JWT — `PyJWT` (RS256) — рулинг R2 ARCH-GATE. Не самописные, не passlib, не python-jose.
7. Схема БД — только миграцией Alembic; ER-модель — в том же коммите, что миграция (AGENTS.md Escalation).

### Рулинги canon-check (ARCH-GATE 2026-12-03, verdict needs-decision)

- **R1.** Отдельная схема `auth` в БД агента, одна роль `auth_owner` — владелец схемы/таблицы и сервисная учётка; `REVOKE ALL ON SCHEMA auth FROM PUBLIC`; агентным ролям грантов нет; FK нет (замена на Keycloak — только ключ в конфиге).
- **R2.** `pyjwt[crypto]` + `argon2-cffi` (RS256 — единственный `Literal`); JWKS — `RSAAlgorithm.to_jwk(...)`, без новых зависимостей; claim `sub` обязателен, ролей/прав в токене нет.
- **R3.** `agent-api` в S53 не трогаем: вход только `Authorization: Bearer`; cookie → Bearer делает прокси frontend (S52); чтение cookie в `agent-api` — решение S54. Адаптер получает только строку токена.
- **R4.** Новый класс не нужен: два экземпляра `UserRateLimiter` для auth — сначала по IP, затем по логину (иной процесс, общий бакет S51 не делится); адрес — `request.client.host`, `X-Forwarded-For` не доверять до S54.
- **R5.** Файлы ключей обязательны (Settings, fail-fast), без автогенерации при старте; генерация — явная команда в `.secrets/`; `.gitignore` — до любой генерации; `kid` — строка из Settings.
- **R6.** Паттерн 0002 (роль кластерно, пароль из `.env`, fail-fast); DSN auth — по образцу `agent_planner_dsn`; сид демо-паролей при старте auth `ON CONFLICT DO NOTHING`, пустой пароль — не заводится.
- **R7.** Тест грантов — прецедент `test_infra_schema.py` (отказ под ролью, SQLSTATE 42501) + положительный контроль под `auth_owner` + `has_schema_privilege` по `pg_roles`.
- **R8.** Без нового порта/Protocol: `apps/auth_service.py` — только маршруты, `composition/auth_runtime.py` — сборка, логика входа — один класс в `infrastructure/auth/`.

## Предусловия

- [x] S50 закрыта: `grep -n "| S50 |" solution/sessions.md` → ✅ 2026-12-02 (файл — в `sessions/archive/`)
- [x] `make check` зелёный (baseline репозитория) — 2026-12-03, `feat-029-frontend` = tip `milestone/v5`: 1119 passed, 4 skipped, guard-гейты PASS
- [x] Фичи-зависимости полей «Фичи» уже в state=passing: feat-005 ✅, feat-027 ✅ (feat-030 переведена в `active` 2026-12-03)
- [x] Инфра поднята: `make infra-up && make infra-migrate` → OK (2026-12-03: postgres/valkey/neo4j Running, alembic head)
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» (2026-12-03) и ARCH-GATE резолвится ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: Миграция — таблица пользователей аутентификации

Следующий свободный номер (после 0013). Схема `auth` в БД агента (R1): `CREATE SCHEMA auth
AUTHORIZATION auth_owner` + `REVOKE ALL ON SCHEMA auth FROM PUBLIC`; роль `auth_owner` —
кластерно по паттерну 0002, пароль из `.env` fail-fast (`AUTH_OWNER_PASSWORD`). Таблица
`auth.auth_users`: `user_id` text PK (= login таблиц прав), `password_hash` text NOT NULL,
`is_active` bool NOT NULL default true; `OWNER TO auth_owner`; FK из `agent_user_roles` нет.
Грантов агентным ролям (`agent_ro`, `agent_planner`, `agent_trace`, `registry_writer`,
`agent_analytics`) — ноль. Отдельная схема — лишний рубеж: AST-валидатор пропускает только
`public`. Демо-пользователи: пароли в миграцию не кладём (секрет в git) — идемпотентный сид
`ON CONFLICT DO NOTHING` при старте auth из `.env` (`AUTH_DEMO_USERS`, плейсхолдер в
`.env.example`); пустой пароль — аккаунт не заводится, существующий хэш не перезаписывается.
`.env.example` правится тем же коммитом (CI создаёт `.env` из шаблона).

**✅ Самопроверка:**

```bash
uv run --env-file .env alembic upgrade head && uv run --env-file .env alembic current   # head — новая ревизия
grep -n "password_hash\|auth_owner" docs/diagrams/er-data-model.md | wc -l               # ≥ 1 (ER в том же коммите)
```

---

### Task 2: Ключи и настройки

Асимметричная пара RSA: приватный ключ — только у `auth`, публичный — у `agent-api` (и Envoy
в S54). Пути и параметры — `Settings` (fail-fast, без дефолтных путей к секретам): файлы
ключей, `kid`, `auth_jwt_algorithm: Literal["RS256"]`, `iss`, `aud`, срок токена, имя/атрибуты
cookie. Автогенерации при старте нет: пара создаётся одной явной командой (`make auth-keys` →
скрипт на `cryptography`) в `.secrets/`, без перезаписи существующих файлов; `.secrets/`
попадает в `.gitignore` **до** любой генерации. `auth_provider=jwt` без публичного ключа
не стартует (отката в dev нет); CLI с дев-токенами — при `auth_provider=dev`.

**✅ Самопроверка:**

```bash
git check-ignore -q .secrets/auth-jwt.pem && echo ignored    # ignored
```

---

### Task 3: Сервис `auth`

`src/apps/auth_service.py` (только маршруты; логика — один класс в `infrastructure/auth/`,
сборка — `composition/auth_runtime.py`; bind `127.0.0.1`): `POST /auth/login` принимает
form-encoded (`username`, `password`; форма S54 придёт POST-формой) — проверка хэша → JWT →
cookie `auth_token` (HttpOnly, SameSite=Lax, `Secure` — по настройке стенда, `max_age` = сроку
токена); `GET /auth/jwks.json` (публичный JWK с `kid`/`alg`/`use` — для `agent-api` и Envoy);
`GET /auth/livez`. При неверном входе — одинаковый ответ для неизвестного имени и неверного
пароля (BL-047 п.3), тайминг — тот же путь хэширования. Лимит — по R4: два экземпляра
`UserRateLimiter` в `composition` (сначала IP, затем логин; `request.client.host`,
`X-Forwarded-For` не доверяем до S54). Событие аудита `login_failed` — JSON-строка в stdout
(`Tracer` — порт агента, в auth его нет); ни пароль, ни хэш в событие не попадают.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_auth_service.py -q -k "login or cookie"   # passed: верная пара → cookie с нужными атрибутами; неверная — одинаковый отказ; перебор → 429
```

---

### Task 4: `JwtAuthProvider` — адаптер порта `AuthProvider`

`infrastructure/auth/jwt_auth.py`: `verify(token) → user_id`; проверка подписи, срока, `iss`,
`aud`, обязательный `sub`; алгоритм — `Literal["RS256"]` из `Settings` (токен с `alg: none`
или другим алгоритмом отклоняется; `algorithms=[...]` передаётся всегда). Адаптер получает
только строку токена (R3); извлечение Bearer — в `apps/agent_api.py::_verified_user`, cookie —
решение S54 (пока cookie читает прокси frontend). Выбор адаптера — `auth_provider = dev | jwt`
в `composition/container.py` (jwt без публичного ключа — отказ сборки).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_jwt_auth.py -q   # passed: чужой ключ, истёкший срок, чужие iss/aud, alg none → отказ
```

---

### Task 5: Тесты на живой БД и с `agent-api`

`src/tests/integration/test_auth_service.py` (skip без инфры): вход → cookie (затем через
прокси-путь — Bearer) → запрос в `agent-api` проходит; подделанный токен → 401 без единого
LLM-вызова (счётчик мока, инвариант S05). Тест грантов — в `test_infra_schema.py` по R7:
отказ 42501 под `agent_ro`/`agent_planner`, положительный контроль под `auth_owner`,
`has_schema_privilege` по `pg_roles` — `false` для всех, кроме `auth_owner`. Ключи в тестах
эфемерные в `tmp_path`, не `.secrets/`. Плюс один кейс `auth.auth_users` в `TestSchemaDenyList`.

**✅ Самопроверка:**

```bash
make infra-up && make infra-migrate && uv run pytest src/tests/integration/test_auth_service.py -q   # passed, скипов нет
```

---

### Task 6: Канон — факт в том же коммите

ADR-005 (production-вход: свой `auth`-сервис → JWT; проверка на Envoy и в `agent-api`;
«OIDCAuth (production)» обобщить — BL-047 вопрос 7; схема `auth` в deny-list), `docs/security.md`
§2 (таблица паролей вне агентных ролей — факт; схема `auth` в deny-list; таблица секретов —
приватный ключ JWT) и §5 (единственный клиент БД — обновить), `docs/prd.md` §Auth, ER-модель,
`docs/PRODUCT.md` (вход по паролю; убрать «прод — OIDC»), `docs/observability.md` (событие
`login_failed`), `docs/RISKS.md` (перебор/ключи), ADR-013 (схема `auth` в control plane),
`docs/ARCHITECTURE.md` (карта модулей: `infrastructure/auth`, `apps/auth_service.py`),
`docs/diagrams/c4-l2-container.md` (as-is: auth построен), BL-047 — отметка «этап 3 исполнен».
В S54 уходят: Envoy/`c4-l2` с гейтвеем, NetworkPolicy, форма входа во frontend, BL-018.

**✅ Самопроверка:**

```bash
grep -n -i "jwt" docs/adr/ADR-005-rbac-as-data.md docs/security.md | wc -l   # ≥ 2
```

## Критерии приёмки

- [x] Вход с верной парой даёт подписанный токен в cookie с атрибутами HttpOnly/SameSite=Lax; `agent-api` принимает его под identity пользователя (в S53 — Bearer; cookie → Bearer делает прокси frontend, чтение cookie в agent-api — S54) — unit `test_auth_service_routes` (атрибуты), integration `test_login_cookie_grants_access_to_agent_api`
- [x] Неверный логин или пароль — одинаковый отказ; перебор ограничен — `test_wrong_password_and_unknown_user_share_one_refusal`, `test_login_brute_force_is_rate_limited`, `test_ip_bucket_limits_many_names`, `test_auth_service_login`
- [x] Токен с чужой подписью, истёкший, с другим `aud`/`iss` или `alg: none` → 401 в `agent-api` без единого LLM-вызова (тест) — `test_jwt_auth.py` + `test_forged_token_is_401_without_llm_call` (счётчик clarify = 0)
- [x] Агентные роли не имеют доступа к таблице паролей (тест на живой БД); секреты вне git — `test_auth_schema_closed_to_agent_roles` (42501 + `has_schema_privilege`); `git check-ignore .secrets/auth-jwt.pem`, `git grep "BEGIN PRIVATE KEY"` — пусто
- [x] CLI с дев-токенами работает без изменений при `auth_provider=dev`; `auth_provider=dev|jwt` переключается настройкой (jwt без ключа — отказ сборки) — `test_jwt_provider_without_public_key_is_a_build_error`; `make check` — CLI-тесты зелёные
- [x] ER-модель синхронна миграции; ADR-005 и security §2 отражают факт — ER v1.13, ADR-005 v1.8, security v2.5
- [x] `make verify-feature F=feat-030` PASS (state=passing, evidence записан); `make check` EXIT=0 — verify-feature PASS 2026-12-03 (3 integration passed), `make check` 1156 passed
- [x] Фичи закрыты или переданы: feat-030 — state=passing с evidence (verify-feature); сессия-«закрывает», продолжений нет

## Ловушки

1. **`alg` из самого токена** — классическая атака `none`: список алгоритмов задаёт конфиг, не токен (BL-047 п.4).
2. **Ключи в git** — единственный непростительный исход: `.secrets/` в `.gitignore`, проверка `git check-ignore`, в отчёте — `git grep` на BEGIN PRIVATE KEY пуст.
3. **Timing-оракул «пользователь существует»**: для несуществующего имени выполнять тот же путь хэширования, что и для существующего.
4. **DSN и пароль роли** создаются миграцией — синхронно править DSN в `.env` (ловушка S02: миграция идемпотентна, но `.env` меняется руками).
5. **`Secure`-cookie на локальном http-стенде** не отправится браузером: атрибут — настройка, `true` за TLS Envoy.
6. **Пароли в логах и трейсах** — нет: поле пароля не попадает в события `Tracer`.
7. **`uv add` меняет `uv.lock`** — коммитить вместе.
8. **verify-feature требует state=active**: активировать feat-030 в первый же день.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision — рулинги R1–R8 записаны в план (canon-check architect 2026-12-03; MUST NOT не нарушены; 5 warning-находок закрыты правками плана до кода)
- REVIEW-GATE: ✅ Ready to merge: Yes — 0C/0I/1M, диапазон 6bc2535..cf52dc2 (Minor `.env.example` +`AUTH_JWT_ALGORITHM` закрыт в 2c4f196; ревью-1 6I → 804e81d, ревью-2 1I → cf52dc2)

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1** — миграция `20261203_0014_auth_users` (rev `s53_0014_auth_users`): схема `auth` (`AUTHORIZATION auth_owner`, `REVOKE ALL ... FROM PUBLIC`), роль `auth_owner` кластерно по паттерну 0002 (пароль из `AUTH_OWNER_PASSWORD`, fail-fast), таблица `auth.auth_users` (`user_id` PK, `password_hash`, `is_active`), `OWNER TO auth_owner`; агентным ролям грантов нет. Применена на живой БД (`make infra-migrate`), ER-модель v1.13 синхронна.
  - **Task 2** — `Settings`: `AUTH_*` (host/port, provider dev|jwt, algorithm `Literal["RS256"]`, пути ключей, kid/iss/aud, TTL, cookie, лимиты, demo-пароли, пароль роли), `auth_owner_dsn` по образцу `agent_planner_dsn`; общий парсер пар `_parse_secret_pairs` (dev-токены и демо-пароли). `.secrets/` — в `.gitignore` до генерации; `make auth-keys` → `scripts/generate-auth-keys.py` (RSA 2048, без перезаписи); проверено `git check-ignore`.
  - **Task 3** — `src/apps/auth_service.py` (только маршруты) + `composition/auth_runtime.py`: `POST /auth/login` form-encoded → argon2id → RS256-JWT в cookie `auth_token` (HttpOnly, SameSite=Lax, Max-Age=TTL; Secure — настройкой), одинаковый отказ (тот же путь хэширования), `login_failed` JSON в stdout без пароля/хэша, два бакета `UserRateLimiter` (IP → логин, 429+Retry-After), `/auth/jwks.json`, `/auth/livez`, bind только loopback; идемпотентный сид демо (`ON CONFLICT DO NOTHING`).
  - **Task 4** — `infrastructure/auth/jwt_auth.py` (`JwtAuthProvider`: подпись, срок, `iss`/`aud`, обязательный `sub`, алгоритм только из Settings) + `_build_auth_provider` в `composition/container.py` (`AUTH_PROVIDER=dev|jwt`; jwt без публичного ключа — отказ сборки); `FrontendRuntime.build` отвергает `login_mode=auth` + `auth_provider=dev`.
  - **Task 5** — tests: unit `test_jwt_auth.py` (10: валидный, пустой, чужой ключ, срок, iss, aud, обязательные claims, `alg:none`, HS256, нет файла) + `test_auth_service_routes.py` (7: cookie, одинаковый отказ, лимит логина/IP, JWKS, livez, non-loopback); integration `test_auth_service.py` (3: login→agent-api, подделка без LLM, чужой ключ); `test_infra_schema.py` — гранты (42501 под `agent_ro`/`agent_planner`, положительный контроль, `has_schema_privilege`); `TestSchemaDenyList` — кейс `auth.auth_users`.
  - **Task 6** — канон: ADR-005 v1.8, ADR-013 §4 (схема `auth` в control plane), security v2.5 (§2 поток, deny-list, таблица секретов, §5 клиенты БД), prd §8, PRODUCT, ER v1.13, c4-l2 v2.4, observability (`login_failed`), RISKS R-S6, ARCHITECTURE (модули), BL-047 «этап 3 исполнен», S00:88, docstring порта/dev-адаптера.
  - **Ревью-волна** — code-reviewer `6bc2535..10670e2`: 0C/6I/9M → фикс-волна `804e81d`: I-1 C4 L1 синхронизирован (prod — auth/JWT, OIDC не целевое, v1.4); I-2 login — синхронный handler (threadpool) + `connect_timeout=2s`, loop/livez не блокируются; I-3 лимит длины `username`/`password` + `UserRateLimiter.max_buckets` (FIFO, кап 10 000); I-4 тесты веток `AuthService` (неверный пароль/неизвестный с spy на argon2/`is_active`, JWKS→ключ→verify); I-5 тесты fail-fast guard'ов (jwt без ключа; auth-режим + dev); I-6 имя auth-cookie из Settings во frontend. Minor: `generate_auth_keys` → `src/apps` (lint-периметр) + chmod 600, C4 L2 `DevToken/JWT`, `ENV_NAMES`/secret-repr, `_demo_password` через `auth_demo_map`, положительный контроль грантов `has_table_privilege`, тест `Secure`-cookie. Re-review-2: 0C/1I/5M → `cf52dc2`: 422-обработчик без эха `input` (пароль не попадает в тело) + регрессионный тест, нетривиальный FIFO-тест, тест проводки `max_buckets`, `AUTH_JWT_ALGORITHM` в `ENV_NAMES`, C4 L1 скобки, security §5 — внешний IdP отклонён.
  - **Верификация** — `make check` EXIT=0: 1156 passed, 4 skipped, lint-imports 10 kept; Layer 3 (живой стенд): `curl` login → 303 + JWT-cookie с атрибутами, JWKS 200; `AUTH_PROVIDER=jwt` agent-api — 401 без токена и с подделанным (до LLM). `make verify-feature F=feat-030` — PASS, evidence записан.
- Отклонения от плана:
  - `agent-api` не тронут (cookie не читает): рулинг R3 — в S53 вход только Bearer, cookie→Bearer делает прокси frontend; чтение cookie — S54 (зависит от того, что пересылает Envoy).
  - Лимит входа — два экземпляра `UserRateLimiter` вместо «того же бакета S51» (R4: другой процесс; общий бакет исчерпал бы квоту `/ask`).
  - Новых портов/Protocol нет (R8): `apps/auth_service.py` — маршруты, `composition/auth_runtime.py` — сборка, логика — `infrastructure/auth/`.
  - Unit-файл назван `test_auth_service_routes.py` (не `test_auth_service.py`): pytest без `__init__` не допускает одноимённые модули в разных каталогах; имя интеграционного файла сохранено под verification фичи.
- Перенесено в другие сессии:
  - S54 — чтение cookie `auth_token` в `agent-api` (или трансляция Envoy), форма входа во frontend, снятие прокси; Envoy `jwt_authn` + JWKS: подтвердить поддержку RS256/источник ключей (BL-047 «не сверено», вопрос S54); реальный клиент для IP-бакета (`X-Forwarded-For` — только после Envoy).
  - Замечаний ревью, требующих беклога, — нет: все Critical/Important закрыты, последний Minor (`.env.example` +`AUTH_JWT_ALGORITHM`) закрыт в `2c4f196`.
