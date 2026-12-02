# S51 — Guardrails времени выполнения: длина, санитайзер, rate limit (BL-001)

Этап: V5 (ДЗ-06 «Контроль качества») · окно 08–09.12.2026 | Владелец: агент | Зависимости: S50 | Оценка: 0.5 | Статус: ✅ 2026-12-02
Фичи: feat-028 — Guardrails времени выполнения (I1/I2/rate-limit); их dependencies уже в passing
Роль по фиче: закрывает feat-028 — финальная сессия, через make verify-feature

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент; куратор: пользователь. Предмет — первый долгоживущий процесс закрыт
guardrails на границе API: с S50 агент доступен по HTTP, а пороги, обещанные каноном, в коде
отсутствуют (BL-001: «док обещает — код не имеет», R-P2).

Что стоит к старту (сверка кода 2026-12-02, S48; уточнено canon-check S51): `docs/security.md`
§3 (таблица :151-169) задаёт I1 — `GUARD_MAX_INPUT_CHARS` (8000), I2 — санитайзер
control/zero-width, rate limit per user — `RATE_LIMIT_USER` (например 10/мин) с 429 и
`Retry-After` (:169). Пометки «v1 — CLI» в security §3 нет — писать as-is, «снимается» нечего.
Пакет `src/text_to_sql_agent/infrastructure/guardrails/` — пустая заготовка (`__init__.py`),
порта `Guardrail*` в `application/ports/` нет. Хозяин guardrails — хендлеры
`src/apps/agent_api.py` (S50); события аудита — порт `Tracer` (константы
`application/ports/tracer.py`).

Границы скоупа: только граница API. CLI не меняется (v1 — один локальный пользователь, BL-001);
I3 (инъекции в вопросе — Rules + AST-whitelist) уже закрыт валидатором (feat-011/023) и здесь не
дублируется; метрики `agent_rate_limited_total` и панель — S18 (здесь только события);
общее хранилище бакета (Valkey) — не строится, ограничение фиксируется.

### Правила для исполнителя

1. Ветка `feat-028-guardrails` от `milestone/v5`; merge — в `milestone/v5` напрямую (D-045); пуш — по команде владельца.
2. Чистая логика без IO — в `infrastructure/guardrails/` (`input_guard.py`: I1/I2; `rate_limiter.py`: token bucket). Новый порт не заводится (граничная техника без доменной логики; порт — при смене хранилища бакета).
3. Пороги — только `Settings` с комментарием «почему такое значение»; в хендлерах — ни одного числа.
4. Порядок в хендлерах (ruling R1 canon-check S51): `/ask`: verify identity → санитайзер → [пусто после очистки → 422] → длина → бакет → слот → запуск; `resume`: verify identity → санитайзер → [пусто → 422] → длина → бакет → владелец (404) → слот. Бакет — по проверенному `user_id`: анонимный флуд получает 401, не тратя бакет; бакет ограничивает и Valkey-чтение `session_owner`.
5. Ответы — фиксированные тексты без деталей инфраструктуры (дисциплина S9, security §3: «отказ без деталей»); события аудита через порт `Tracer` — `guardrail_block` с payload `category="length"`, `user_id`, `length`, `limit` и `rate_limited` с `user_id`, `retry_after_s` (R4: не литерал «guardrail_block(length)» — S18 маппит события по имени; текст вопроса в события не идёт).
6. Длина отказа по I1 — 422 под существующим `ValidationError` с отдельным `code: input_too_long` (R1/R5: 413 не вводится — транспортный код, в контракте его нет; `maxLength: 8000` в yaml остаётся границей).

## Предусловия

- [ ] S50 закрыта: `grep -n "| S50 |" solution/sessions.md` → ✅ (✅ + дата; файл — в `sessions/archive/`)
- [ ] `make check` зелёный (baseline репозитория)
- [ ] Фичи-зависимости полей «Фичи» уже в state=passing (сверка `feature_list.json`; незакрытая зависимость = сессия не начинается, а переупорядочивается)
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: Пороги в Settings

`config/settings.py`: `guard_max_input_chars` (8000) и `rate_limit_user` (10) — одна ручка
rate-limit (правка плана 3 canon-check: восполнение = 1 токен в `60/лимит` с, ёмкость бакета =
минутный лимит; отдельные поля разъедутся с каноном `RATE_LIMIT_USER` и между собой) — каждое с
комментарием «почему»; `.env.example` — ключи `GUARD_MAX_INPUT_CHARS`, `RATE_LIMIT_USER`.

**✅ Самопроверка:**

```bash
git grep -n -E "GUARD_MAX_INPUT_CHARS|RATE_LIMIT_USER" -- src docs/security.md   # src: имена Settings; security.md: таблица §3 называет те же ключи
```

---

### Task 2: `input_guard.py` — I1 длина и I2 санитайзер

Длина — по кодовым точкам после санитайзинга (не по байтам). Санитайзер — категории Unicode
`Cc` кроме `\t` `\n` `\r` и `Cf` (R3 canon-check: категории вместо ручных диапазонов — план
пропускал DEL U+007F, C1 U+0080–009F, LRM/RLM U+200E–F, U+061C, tag-символы U+E0020–E007F —
известный вектор скрытых инструкций); без NFC/NFKC. Буквенные кириллические комбинирующие не
трогать: U+0301 (ударение, категория `Mn`) нормализует S26 в retrieval-контуре — не сломать
hit@5-бенч. Пусто после очистки → 422 без запуска графа.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_guardrails.py -q   # passed: 8000 → пропуск, 8001 → отказ; zero-width вычищен; «е́» (U+0301) не искажён
```

---

### Task 3: `rate_limiter.py` — token bucket per user

Бакет в памяти процесса на `user_id`, живёт в `AppRuntime` (R2 canon-check: process-level
состояние того же рода, что `_run_slot`; Container общий с CLI, guardrails — только граница
API); `Retry-After` — секунды до доступного токена (именованный расчёт, ceil, ≥ 1). Ограничение
«одна реплика = один бакет» — записать в docstring модуля и security §3.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_guardrails.py -q -k rate   # passed: burst, восполнение, Retry-After, другой пользователь не задет
```

---

### Task 4: Проводка в `agent-api`

Хендлеры `/ask` и `/ask/{thread_id}/resume` (S50): порядок правила 4; отказ по длине — 422
`input_too_long` с фиксированным текстом, событие `guardrail_block` (`category="length"`);
превышение бакета — 429 с `Retry-After` ДО открытия SSE-потока, событие `rate_limited`; ни один
отказ не запускает граф. `AskRequest`/`ResumeRequest` — без `max_length` (R1 canon-check: иначе
8001 символ даёт 422 до identity и без события, а «длина после санитайзера» нереализуема;
`min_length=1` остаётся). Проводка — только через `composition`: `AppRuntime` строит санитайзер и
бакет из `Settings` и даёт хендлерам facade-методы (прецедент `verify`/`try_acquire_run`);
хендлеры (`src/apps/agent_api.py`) не импортируют `infrastructure` (контракт import-linter «Точка
входа apps…» — иначе красный `lint-imports`).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/integration/test_agent_api.py -q -k "guard or rate"   # passed: 4xx/429 без единого LLM-вызова (счётчик мока)
```

---

### Task 5: Канон — факт в том же коммите

`docs/security.md` §3 — as-is: имена Settings и фактические пороги (пометки «v1 — CLI» нет —
ничего не снимается); `docs/observability.md` §2.2 — события `guardrail_block` (payload
`category`) и `rate_limited` теперь эмитет код; `docs/api/agent-api-v1.openapi.yaml` — ревизия
1.1.0 (R5): `429` + `Retry-After` в `/ask` и `/resume`, строка порядка с гвардами, `ValidationError`
упоминает `input_too_long`, описания тел — «лимит по тексту после санитайзера»;
`docs/quality-document.md`. BL-001 — закрытие (файл + строка реестра).

**✅ Самопроверка:**

```bash
grep -n "закрыт" solution/backlog/BL-001-guardrails-runtime.md   # ≥ 1
```

## Критерии приёмки

- [ ] Вопрос длиннее порога → 4xx с фиксированным текстом, без LLM-вызова, событие `guardrail_block(length)`
- [ ] Zero-width/control/bidi-символы вычищаются до передачи агенту; кириллические комбинирующие не искажаются
- [ ] Превышение `RATE_LIMIT_USER` → 429 с `Retry-After` до открытия потока; другой пользователь не задет
- [ ] Ни одно правило не запускает граф при отказе; в хендлерах нет числовых литералов порогов
- [ ] Ограничение «бакет в памяти одной реплики» записано в коде и в security §3
- [ ] `make verify-feature F=feat-028` PASS (state=passing, evidence записан); `make check` EXIT=0
- [ ] Фичи закрыты или переданы: сессия-«закрывает» — все свои фичи в state=passing с evidence (`make verify-feature F=<id>` для каждой); сессия-«продолжает» — фича остаётся active с allowlist (`bash scripts/clean-state-check.sh . <id>`), продолжение зафиксировано в `progress.md`

## Ловушки

1. **Санитайзер против нормализации S26**: ударение U+0301 — рабочий инструмент retrieval-контура; вычистить «все комбинирующие» = тихо сломать поиск. Тест на «е́» обязателен.
2. **Длина по байтам** накажет кириллицу (2 байта на символ): считать кодовые точки и после санитайзинга.
3. **Бакет до verify identity** превратит чужой флуд в отказ легитимному пользователю: сначала identity, потом бакет.
4. **429 посреди открытого SSE** клиент не прочитает как статус: все отказы — до открытия потока.
5. **Много реплик = N-кратный лимит**: это не баг, а граница этапа — записать, не чинить в этой сессии.
6. **verify-feature требует state=active**: активировать feat-028 в первый же день.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision → rulings R1–R5 и 4 правки плана внесены ДО кода (architect canon-check 2026-12-02, `solution/sessions/S51_session.md`): R1 pydantic `max_length` снят, длина в хендлере после identity+санитайзера, 422 `input_too_long`; R2 бакет в `AppRuntime` (process-level, прецедент `_run_slot`), facade-методы, apps без `infrastructure`, константы событий — ре-экспорт через composition; R3 категории `Cc\{tab,nl,cr}`+`Cf`, U+0301 не трогать, без NFC/NFKC; R4 константы в порт `Tracer` + observability §2.2, payload без текста; R5 OpenAPI 1.1.0 (429, порядок, ValidationError), ADR не нужен.
- REVIEW-GATE: ✅ Ready to merge: Yes — `code-reviewer` re-review fix-волны 2026-12-02, 0C/0I; I2 закрыт тестами resume-порядка (422/429 до `session_owner`, санитайз answer), I1 — синк `docs/ARCHITECTURE.md`, M3–M5 закрыты; диапазон `442204b..5dc8897`; остаток `AGENTS.md:150` — владельцу (harness-правило: агент не правит AGENTS.md по запросу сабагента; записано в отчёте).

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Task 1: `Settings.guard_max_input_chars=8000` и `Settings.rate_limit_user=10` (одна ручка: восполнение 1 токен в `60/лимит` с, ёмкость = минутный лимит — правка плана canon-check); `.env.example` — `GUARD_MAX_INPUT_CHARS`, `RATE_LIMIT_USER`.
  - Task 2: `infrastructure/guardrails/input_guard.py` — I2 санитайзер категорий `Cc` (кроме `\t` `\n` `\r`) и `Cf` (U+0301 `Mn` не трогается), I1 `InputGuard.within_limit` по кодовым точкам ПОСЛЕ очистки; пусто после очистки → 422 без графа.
  - Task 3: `rate_limiter.py` — token bucket per user, `Lock`, непрерывное восполнение, `Retry-After` = `ceil` ≥ 1 с; ограничение «одна реплика = один бакет» — docstring и security §3.
  - Task 4: проводка — `AppRuntime` строит guard/limiter из `Settings` и даёт facade-методы (`sanitize_input`, `input_within_limit`, `rate_limit_retry_after`); порядок identity → санитайзер → [пусто] → длина → бакет → слот (resume: → владелец 404 → слот); `AskRequest`/`ResumeRequest` без `max_length` (R1); события `guardrail_block` (`category=length`, `length`, `limit`, `user_id`) и `rate_limited` (`retry_after_s`) через порт `Tracer`; OpenAPI 1.1.0 (429+Retry-After в оба метода, порядок, ValidationError, описания тел).
  - Task 5: security §3 as-is (I1/I2/rate-limit, без «v1 — CLI»), observability §2.2 (имя события + payload), quality-document (строка `services/guardrails`), BL-001 закрыт (файл → archive, строка реестра).
  - Тесты: 10 unit `test_guardrails.py`; 8 новых unit API (5 на `/ask` + 3 на resume-порядок: 422/429 до `session_owner`, санитайз answer); 2 integration (`-k "guard or rate"`, без LLM-вызова, события в JSONL). Полный набор — 1054 passed; `make check` EXIT=0 (дважды: до и после fix-волны).
  - Layer-3 live (`RATE_LIMIT_USER=1`, `LLM_REQUEST_TIMEOUT_S=1`, живой `agent-api`): вопрос 8001 → 422 `input_too_long`; analyst #1 → 200 (SSE), #2 → 429 `Retry-After: 59`; logist → 200 (бакет per user). OpenAPI валидирован `openapi-spec-validator` 3.1 → 1.1.0.
- Отклонения от плана:
  - Task 1: `rate_limit_user_per_min` + отдельные ёмкость/восполнение → одна ручка `rate_limit_user` (canon-check, правка плана 3): канон `RATE_LIMIT_USER` — один ключ; отдельные поля разъехались бы.
  - Task 4: «санитайзер и бакет из контейнера» → в `AppRuntime` (process-level, прецедент `_run_slot`; `Container` общий с CLI) — ruling R2 canon-check; apps получает facade-методы, `infrastructure` не импортирует.
  - Отказ по длине — 422 `input_too_long` под существующим `ValidationError` (R1/R5: 413 не вводится — транспортный код, `maxLength` остаётся границей схемы).
  - Layer-3 в `feature_list.json` переформулирован на burst (`RATE_LIMIT_USER=1`, два запроса подряд): при прогонах > 6 с бакет успевает восполниться, «11 curl» не воспроизводим.
  - Minor ревью `maxLength`: оставлен по ruling R1, описание помечено «декларативная граница для клиента; сервер считает лимит после санитайзера».
  - `AGENTS.md:150` («guardrails — пустая заготовка») устарела: **не правил** — harness-правило запрещает агенту менять AGENTS.md по запросу сабагента; вынесено владельцу. `docs/ARCHITECTURE.md` синхронизирован.
- Перенесено в другие сессии:
  - S18 — метрика `agent_rate_limited_total` и панель (по плану; события уже эмитятся кодом).
