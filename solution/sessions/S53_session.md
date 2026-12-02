# S53 — auth: пользователи, JWT, адаптер проверки (BL-047, этап 3)

Этап: V5 (ДЗ-06 «Контроль качества») · окно 15–18.12.2026 | Владелец: агент | Зависимости: S50 | Оценка: 1.5 | Статус: [ ] не начата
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
6. Хэш — готовая библиотека (argon2 через `pwdlib[argon2]` или `argon2-cffi`; выбор — на ARCH-GATE), не самописный и не заброшенный passlib.
7. Схема БД — только миграцией Alembic; ER-модель — в том же коммите, что миграция (AGENTS.md Escalation).

## Предусловия

- [ ] S50 закрыта: `grep -n "| S50 |" solution/sessions.md` → ✅ (✅ + дата; файл — в `sessions/archive/`)
- [ ] `make check` зелёный (baseline репозитория)
- [ ] Фичи-зависимости полей «Фичи» уже в state=passing (сверка `feature_list.json`; незакрытая зависимость = сессия не начинается, а переупорядочивается)
- [ ] Инфра поднята: `make infra-up && make infra-migrate` → OK (тесты грантов — на живой БД)
- [ ] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: Миграция — таблица пользователей аутентификации

Следующий свободный номер (после миграций S49). Таблица: `user_id` (= login таблиц прав),
`password_hash`, `is_active`; роль-владелец (`auth_owner`), гранты — только ей. Размещение —
ruling ARCH-GATE (кандидат: отдельная схема в БД агента с владельцем `auth_owner`; ADR-013 —
БД агента как control plane). Демо-пользователи: сиды с паролями из `.env` нельзя класть в
миграцию (секрет в git) — заводить идемпотентной командой сервиса при первом старте, пароли —
из `.env` (плейсхолдеры в `.env.example`).

**✅ Самопроверка:**

```bash
uv run --env-file .env alembic upgrade head && uv run --env-file .env alembic current   # head — новая ревизия
grep -n "password_hash\|auth_owner" docs/diagrams/er-data-model.md | wc -l               # ≥ 1 (ER в том же коммите)
```

---

### Task 2: Ключи и настройки

Асимметричная пара: приватный ключ — только у `auth`, публичный — у `agent-api` (и Envoy в S54).
Пути и параметры — `Settings`: файлы ключей, `kid`, алгоритм (фиксированный), `iss`, `aud`, срок
токена, атрибуты cookie. Генерация пары при первом старте в `.secrets/` (каталог в `.gitignore`)
либо файлы, заданные в `.env`.

**✅ Самопроверка:**

```bash
git check-ignore -q .secrets/auth-jwt.pem && echo ignored    # ignored
```

---

### Task 3: Сервис `auth`

`src/apps/auth_service.py`: `POST /auth/login` (проверка хэша → JWT → cookie `auth_token`:
HttpOnly, SameSite=Lax, `Secure` — по настройке стенда, `max_age` = сроку токена); `GET
/auth/jwks.json` (публичный ключ с `kid` — для `agent-api` и Envoy); `GET /auth/livez`. При
неверном входе — одинаковый ответ «неверный логин или пароль» (BL-047 п.3), лимит попыток на
имя и адрес — тот же бакет, что в S51 (`infrastructure/guardrails/rate_limiter.py`), но в
`auth_service` он приходит собранным из `composition` — прямой импорт `infrastructure` из
`src/apps/` запрещён контрактом import-linter; событие аудита `login_failed`.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_auth_service.py -q -k "login or cookie"   # passed: верная пара → cookie с нужными атрибутами; неверная — одинаковый отказ; перебор → 429
```

---

### Task 4: `JwtAuthProvider` — адаптер порта `AuthProvider`

`infrastructure/auth/jwt_auth.py`: `verify(token) → user_id`; проверка подписи, срока, `iss`,
`aud`; алгоритм — из `Settings` (токен с `alg: none` или другим алгоритмом отклоняется). Токен
читается из `Authorization: Bearer` и из cookie (до Envoy — cookie напрямую). Выбор адаптера —
настройка `auth_provider = dev | jwt` в `composition/container.py:195`.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_jwt_auth.py -q   # passed: чужой ключ, истёкший срок, чужие iss/aud, alg none → отказ
```

---

### Task 5: Тесты на живой БД и с `agent-api`

`src/tests/integration/test_auth_service.py` (skip без инфры): вход → cookie → запрос в
`agent-api` проходит; подделанный cookie → 401 без единого LLM-вызова (счётчик мока, инвариант
S05); агентные роли не читают таблицу паролей (`permission denied`).

**✅ Самопроверка:**

```bash
make infra-up && make infra-migrate && uv run pytest src/tests/integration/test_auth_service.py -q   # passed, скипов нет
```

---

### Task 6: Канон — факт в том же коммите

ADR-005 (production-вход: свой `auth`-сервис → JWT; проверка на Envoy и в `agent-api`;
«OIDCAuth (production)» обобщить — BL-047 вопрос 7), `docs/security.md` §2 (таблица паролей вне
агентных ролей — факт), `docs/prd.md` §Auth, ER-модель, `docs/PRODUCT.md` (вход по паролю),
`docs/diagrams/c4-l2-container.md` (as-is: auth построен), BL-047 — отметка «этап 3 исполнен».

**✅ Самопроверка:**

```bash
grep -n -i "jwt" docs/adr/ADR-005-rbac-as-data.md docs/security.md | wc -l   # ≥ 2
```

## Критерии приёмки

- [ ] Вход с верной парой даёт подписанный токен в cookie с атрибутами HttpOnly/SameSite=Lax; `agent-api` принимает его под identity пользователя
- [ ] Неверный логин или пароль — одинаковый отказ; перебор ограничен
- [ ] Токен с чужой подписью, истёкший, с другим `aud`/`iss` или `alg: none` → 401 в `agent-api` без единого LLM-вызова (тест)
- [ ] Агентные роли не имеют доступа к таблице паролей (тест на живой БД); секреты вне git
- [ ] CLI с дев-токенами работает без изменений; `auth_provider=dev|jwt` переключается настройкой
- [ ] ER-модель синхронна миграции; ADR-005 и security §2 отражают факт
- [ ] `make verify-feature F=feat-030` PASS (state=passing, evidence записан); `make check` EXIT=0
- [ ] Фичи закрыты или переданы: сессия-«закрывает» — все свои фичи в state=passing с evidence (`make verify-feature F=<id>` для каждой); сессия-«продолжает» — фича остаётся active с allowlist (`bash scripts/clean-state-check.sh . <id>`), продолжение зафиксировано в `progress.md`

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

- ARCH-GATE: [✅ <verdict: compliant | violations | needs-decision> + <план/файл> | N/A — <причина>]
- REVIEW-GATE: [✅ <Ready to merge? вердикт> + <BASE7>..<HEAD7> | N/A — <причина>]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - [Task: что реально сделано, коммиты, число тестов/ассертов, live-прогон]
- Отклонения от плана:
  - [что сделали не так, как в задаче, и почему; каждое отклонение — осознанное]
- Перенесено в другие сессии:
  - [ID сессии — что перенесено и почему; если в беклог — BL-NN-файл в solution/backlog/ (см. backlog/README.md)]
