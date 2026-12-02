# S52 — Страница агента: frontend на FastAPI + NiceGUI (BL-047, этап 2)

Этап: V5 (ДЗ-06 «Контроль качества») · окно 12–15.12.2026 | Владелец: агент | Зависимости: S50 | Оценка: 1 | Статус: ✅ 2026-12-03
Фичи: feat-029 — Страница агента (frontend: FastAPI + NiceGUI); их dependencies уже в passing
Роль по фиче: закрывает feat-029 — финальная сессия, через make verify-feature

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент; куратор: пользователь. Предмет — второй сервис контура входа (BL-047):
«фронтенд — свой сервер на Python». UI-библиотека — **NiceGUI** (решение владельца 2026-12-02,
D-045; BL-047 вопрос 1 закрыт). Принцип владельца (BL-047, «Что обнаружено», п.3): «правильная
и не слишком сложная — не раздувать скоуп проекта»: две страницы, ничего больше.

Что стоит к старту (сверка кода 2026-12-02, S48): `agent-api` (S50) с SSE-событиями
`status | clarify | result | error` (события `token` в контракте v1 НЕТ — ADR-012 v1.1, BL-071:
потоковый ответ — слой 2 ADR-008, вне S52), resume по `thread_id`, identity по Bearer-токену
(`DevTokenAuth`), guardrails (S51). Сервиса auth ещё нет (S53) — страница входа выбирает
dev-пользователя; после S53 — имя и пароль (здесь закладывается переключатель режима входа).
NiceGUI и FastAPI-приложения страниц в репо нет (S50 добавляет FastAPI как зависимость).
Канон: BL-047 (схема; «Что обязательно сделать правильно» п.7 — результат только создавшему
запрос), prd §Auth, PRODUCT.md, ADR-005 («аутентификация вне агента»), S9 — отказы
бизнес-понятиями; BL-018 (продакшен-фронтенд React/Vue SPA — после ДЗ-06) требует приведения
в соответствие (BL-047 вопрос 5).

Границы скоупа: без сервиса auth и JWT (S53), без Envoy (S54 — страница доступна напрямую по
порту frontend на 127.0.0.1), без админки прав (BL-054 — вне V5 по решению владельца), без
новой бизнес-логики — страница рендерит готовый контракт ответа.

### Правила для исполнителя

1. Ветка `feat-029-frontend` от `milestone/v5`; merge — в `milestone/v5` напрямую (D-045); пуш — по команде владельца.
2. Сервис — `src/apps/frontend.py` (или пакет): presentation-слой, тонкое приложение; обращение к `agent-api` — только через порт (Protocol в `application/ports/`), HTTP-транспорт клиента — адаптер в `infrastructure/`, сборка — `composition`; приложение импортирует только `composition` и сторонние библиотеки (контракт import-linter «Точка входа apps…»: apps → infrastructure напрямую запрещён); бизнес-логика в страницах не дублируется.
3. Токен в браузере не хранится: страница работает через серверный прокси `/api/*` → `agent-api` (cookie идёт автоматически, SSE — пасс-тру). Это же решает ограничение `EventSource` (не умеет заголовки).
4. Текст ответа и SQL рендерятся как текст с экранированием; Markdown — только через санитайзер. Отказы — бизнес-формулировкой из контракта, без имён чужих таблиц (S9).
5. Монтирование NiceGUI в FastAPI, страницы, потоковый показ и доступ к identity на сервере — сверить по документации зафиксированной версии до кода (BL-047 вопрос 4: «детали NiceGUI агент не проверял»); результат сверки — в строке ARCH-GATE.

## Предусловия

- [x] S50 закрыта: `grep -n "| S50 |" solution/sessions.md` → ✅ 2026-12-02
- [x] `make check` зелёный (baseline репозитория)
- [x] Фичи-зависимости полей «Фичи» уже в state=passing (feat-008, feat-015, feat-019, feat-027 — passing)
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» (2026-12-02) и ARCH-GATE резолвится ДО кода (canon-check architect) — старт-гейт (`guard-subagents.sh --phase start`, D-027)

## Задачи

### Task 1: Зависимость и каркас сервиса

`uv add nicegui` (версия — в `pyproject.toml`, `uv.lock` в коммите). `src/apps/frontend.py`:
FastAPI + NiceGUI (монтирование по документации), cookie сессии сервера (HttpOnly), настройки
в `Settings` (порт frontend, адрес `agent-api`, режим входа), точка входа `python -m apps.frontend`.

**✅ Самопроверка:**

```bash
uv sync --frozen && uv run --env-file .env python -m apps.frontend & sleep 3; curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:<FRONTEND_PORT>/login   # 200
```

---

### Task 2: Страница входа

Режим `dev` (до S53): выбор dev-пользователя из списка (`settings.dev_token_map`), токен остаётся
на сервере; режим `auth` (после S53) — имя и пароль → сервис auth (в этой сессии — только
место и переключатель). Страница агента без входа → редирект на `/login`.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/integration/test_frontend.py -q -k login   # passed: без входа — редирект; вход — cookie сессии
```

---

### Task 3: Страница агента

Ввод вопроса → серверный прокси `POST /api/ask` → SSE-события `agent-api` рендерятся по мере
прихода: `status` (этапы прогона), `clarify` (форма уточнения → `POST
/api/ask/{thread_id}/resume`), `result` (ответ целиком + разворачиваемые блоки: SQL, допущения,
флаги `truncated`/`approximate`/`incomplete`, стоимость), `error`. Потоковая выдача текста
ответа (`token`) — вне v1 (BL-071): `fetch` + ReadStream показывает этапы прогона, терминальный
ответ приходит одним событием. Словарь «статус → бизнес-текст» — по контракту ответа
(терминальные исходы `state-agent.md`), без новотворчества в формулировках.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/integration/test_frontend.py -q -k "proxy or clarify or outcome"   # passed: SSE пасс-тру на мок-агенте; clarify → resume; deny/degrade — без имён таблиц
```

---

### Task 4: Тесты

`src/tests/integration/test_frontend.py` (TestClient, `agent-api` — мок): страница входа, прокси
SSE, форма уточнения, рендер исходов, XSS-экранирование ответа и SQL.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/integration/test_frontend.py -q   # passed
```

---

### Task 5: Канон — факт в том же коммите

`docs/PRODUCT.md` (интерфейс: страница входа и страница агента), `docs/prd.md` §Auth (вход
через страницу), `docs/diagrams/c4-l2-container.md` (as-is: frontend построен), BL-018 —
редакция под факт «сервер на Python + NiceGUI; React/Vue SPA — отдельным решением после ДЗ-06»
(BL-047 вопрос 5), BL-047 — отметка «этап 2 исполнен».

**✅ Самопроверка:**

```bash
grep -n -i "nicegui" docs/PRODUCT.md solution/backlog/BL-018-production-frontend-spa.md | wc -l   # ≥ 2
```

## Критерии приёмки

- [x] Вход → вопрос → этапы прогона (`status`) видны по мере исполнения; терминальный `result` рендерит ответ, SQL, допущения, флаги и стоимость (потоковый `token` — вне v1, BL-071)
- [x] Неоднозначный вопрос → форма уточнения → продолжение того же прогона
- [x] Отказы по правам и деградация — бизнес-формулировкой, без имён чужих таблиц и без подтверждения их существования
- [x] Токен в браузере не хранится; все обращения к `agent-api` — через серверный прокси
- [x] Ответ и SQL экранированы (тест на инъекцию разметки)
- [x] Монтирование NiceGUI, потоковый показ и identity на сервере сверены с документацией зафиксированной версии; итог — в ARCH-GATE
- [x] `make verify-feature F=feat-029` PASS (state=passing, evidence записан); `make check` EXIT=0
- [x] Фичи закрыты или переданы: сессия-«закрывает» — все свои фичи в state=passing с evidence (`make verify-feature F=<id>` для каждой); сессия-«продолжает» — фича остаётся active с allowlist (`bash scripts/clean-state-check.sh . <id>`), продолжение зафиксировано в `progress.md`

## Ловушки

1. **`EventSource` не шлёт заголовки**: токен через заголовок из браузера — не вариант; серверный прокси с cookie.
2. **NiceGUI живёт на собственном WebSocket** (`/ws` и статические маршруты библиотеки): через Envoy (S54) понадобятся маршруты upgrade; до S54 страница доступна напрямую.
3. **Блокирующий вызов в UI-потоке NiceGUI** заморозит страницу: SSE-клиент — async (`httpx.AsyncClient`).
4. **XSS через текст ответа**: модель и SQL рендерятся как данные, не как разметка; Markdown — санитайзер.
5. **Формулировки отказов «от себя»** разойдутся с S9 (раскрытие схемы): тексты — только из контракта.
6. **Один процесс**: страницы и сессии — в памяти сервера; несколько воркеров uvicorn сломают WebSocket-сессии (записать ограничение).
7. **`uv add` меняет `uv.lock`** — коммитить вместе.
8. **verify-feature требует state=active**: активировать feat-029 в первый же день.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ canon-check architect 2026-12-02: verdict **violations** (blocker: событие `token` отсутствует в контракте S50/ADR-012 v1.1) — план/критерии/feat-029 поправлены до кода (ответ — терминальным `result`; поток — BL-071); рулинги R1–R6 приняты: R1 клиент — адаптер `infrastructure/`, Protocol — в `composition`, новых портов/сервисов нет; R2 nicegui 4.1.0, ADR-012 v1.2, workers=1/127.0.0.1; R3 cookie — непрозрачный id + серверное хранилище с TTL (HttpOnly, SameSite=Lax, Secure вне loopback), dev fail-closed (не-loopback/пустой dev_token_map), auth — заглушка; R4 байт-в-байт (коды/тела/Retry-After/SSE), таймаут read-idle > heartbeat (httpx считает read на чанк; общий срок держит FSM-дедлайн), без ретраев и реконнекта; I2 — обрыв потока без терминального кадра = событие error; R5 один воркер — ADR-012/c4-l2/PRODUCT/main(); R6 docs в том же коммите; предупреждения плана (прокси «до S54», SameSite, fail-closed) закрыты
- REVIEW-GATE: ✅ code-reviewer 2026-12-03, волна 4 (финальная): **Ready to merge: Yes** 0C/0I/2M + `d470f77..969fa92`; цепочка: ревью-1 «With fixes» 1C/5I/9M → `e574e99` → re-review C-new/I-new → `1f69896` → ре-ревью-3 Important-1 (`API_FAIL_CLASS` DRY)/Important-2 (BL-074 как ruling) → `969fa92` → Yes; M: строка BL-074 в реестре беклога — добавлена, мёртвая ветка `USER_SAFE_ERROR_CLASSES` → BL-075

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1** — `nicegui>=4.1.0` в `pyproject.toml`/`uv.lock` (стоп-условия R2 не сработали: fastapi 0.165.0, otel 1.45.3, Python 3.13 без сдвига); `src/apps/frontend.py` (FastAPI + `ui.run_with`, один worker, bind 127.0.0.1), `composition/frontend_runtime.py` (сборка, `SessionStore` TTL 8 ч, Protocol стыка, dev-сессии, fail-closed не-loopback), `infrastructure/agent_api/client.py` (httpx-стрим без буферизации), настройки `FRONTEND_*`/`AGENT_API_BASE_URL` в `Settings` и `.env.example`.
  - **Task 2** — `/login` (dev-список из `AGENT_DEV_TOKENS`, пустой список → «вход недоступен», пользователя по умолчанию нет), `/auth/dev` (серверная сессия, cookie `frontend_session`: HttpOnly, SameSite=Lax, Secure вне loopback, токен в браузер не попадает), `/auth/logout` (обе cookie), редирект `/` без входа; режим `auth` — заглушка без отката в dev.
  - **Task 3** — страница агента: вопрос → `fetch`+ReadStream через прокси `/api/ask` → `emitEvent` → Python-рендер (`status` этапы, `clarify` форма → `/api/ask/{thread_id}/resume`, `result` — ответ + SQL/допущения/флаги/стоимость, `error`); прокси байт-в-байт (код/тело/Retry-After/SSE-заголовки), disconnect закрывает upstream (shielded anyio), ретраев/реконнекта нет; тексты — `answer.text` контракта → `error.message` → фиксированные фолбэки без имён таблиц.
  - **Task 4** — `src/tests/integration/test_frontend.py`: 40 тестов (вход/cookie/редирект, 401, SSE-пасс-тру по байтам, 429+Retry-After, resume, 422/502/битый UTF-8, TTL, Secure, XSS-запрет, C1-диспетчеризация реального NiceGUI-клиента, I3-закрытие upstream, JS-валидность через `node --check` [C-new], `on_delete` vs `on_disconnect` [I1], фильтр технических `error.message` [I-new]; регрессии C1/I3/C-new/I1/I-new кусают до фикса — проверено временными патчами).
  - **Task 5** — канон синхронно: ADR-012 v1.2 (§3.6), c4-l2 v2.3, PRODUCT, prd (§Auth + допущения), ARCHITECTURE, docs/README, AGENTS, BL-047 «этап 2 исполнен», BL-018 редакция, quality-document.
  - **Layer 3 (живой)** — `agent-api` `/readyz` ready (PG+Valkey, LM Studio), login → `/api/ask` через прокси → `status`×10 → `result done` (SQL, ответ, usage_notes, cost 0.0); браузерный DOM-путь (JS SSE → `ui.on`) в CI не гоняется — покрыт C1-регрессией на серверной стороне диспетчеризации.
  - Коммиты: `d470f77` (сервис+тесты+канон), `e574e99` (фикс-волна-1), `1f69896` (фикс-волна-2: C-new/I-new/M), `969fa92` (фикс-волна-3: DRY `API_FAIL_CLASS`, BL-074, M4/M5-уточнения); `make check` — 1119 passed, 4 skipped, EXIT=0.
- Отклонения от плана:
  - **Событие `token` из плана убрано** (blocker canon-check): контракт `agent-api` v1 его не содержит (ADR-012 v1.1); критерий «ответ стримится по мере генерации» заменён на «этапы прогона видны по мере исполнения, ответ — терминальным `result`»; потоковый ответ — BL-071. Поправлены план, критерии и `feat-029` до кода.
  - **Вход dev — GET `/auth/dev?user=…`**, не POST-форма: dev-only на loopback, детерминированно тестируется без JS/Quasar-внутренностей; POST-вход с паролем — S53 (записано в ADR/каноне).
  - **Прокси — временный шов «до S54»** (рулюнг ревью/архитектора): после маршрутизации `/api/*` Envoy'ем снимается, а не остаётся второй дверью.
  - **JSON-логи/метрики фронтенда не строятся** (M4 ревью): хозяин наблюдаемости — `agent-api`; записано в ADR-012 §3.6 как вне S52.
- Перенесено в другие сессии:
  - S53 — POST-вход с паролем и cookie `auth_token` (шов уже есть: режим `auth`, pass-through identity, logout снимает обе cookie).
  - S54 — Envoy: маршруты `/`, `/api/*`, upgrade для `/_nicegui_ws/socket.io/`; снятие фронтенд-прокси.
  - BL-071 — потоковый `token` (ADR-008 слой 2); BL-054 — админка прав (вне V5); BL-074 — `result.error.message`: контракт обещает фиксированный текст, продюсеры кладут технику (pre-existing S50/S04; фронтенд закрыт allowlist-фильтром, правка продюсеров — отдельной сессией); BL-075 — allowlist `api_boundary_error` недостижим в интеграционном пути (Minor ревью-4; решение — вместе с BL-074).
