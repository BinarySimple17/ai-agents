# S63 — Сопроводительная мини-волна: BL-082/083/080/072/073

Этап: V5 — сопроводительная волна (полировка) | Владелец: агент | Зависимости: S57, S58, S55, S50, S18 | Оценка: 1.5 | Статус: ✅ 2026-12-05
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

Сессия-«уборка» после S50/S55/S57/S58: закрывает мелкие, но зафиксированные ревью
находки, не меняя продуктовое поведение (исключение — BL-082: честный терминал ₽-капа).
Это не волна «на глаз»: каждый пункт уже имеет файл BL с фактами и предложенным
направлением. Коммиты — атомарно по BL (один BL = один логический коммит или пара
«код + тесты/доки»).

**Скоуп:** BL-082, BL-083, BL-080, BL-072, BL-073. **Вне скоупа:** новые фичи,
изменение контрактов API/SSE (кроме честного текста), переработка консоли, правка
`hw-06/**` и `.docs/` (D-037/D-011), S60-механика плана/покрытия.

### Правила для исполнителя

1. Никаких изменений поведения, кроме BL-082; все прочие пункты — чистота, тесты,
   формулировки. Если пункт требует продуктового выбора — принять минимальный вариант,
   записать ruling в отчёт, крупное — в BL.
2. Тест-инвариант важнее косметики: пункты «добавить тест» закрываются только красным
   на до-фиксовом коде (или явным доказательством, почему тест белый).
3. Не трогать `hw-06/eval-report.md`, `.docs/`, README артефактов ДЗ (D-037).
4. Литералы — в константы/порт (AGENTS.md): BL-083.4 и BL-072.5 — ровно про это.
5. Живые зависимости (Docker/OTel) — только по профилям `make infra-*`; тесты без инфры
   скипаются с причиной, `make check` остаётся зелёным.

## Предусловия

- [ ] S57/S58/S55/S50/S18 закрыты (S60 тоже): `git log --oneline -5`; feat-027/032/033/018/026 — `passing`
- [ ] `make check` зелёный
- [ ] Для BL-073.5 (alerts) — `make infra-obs-alerts-up` по желанию; для BL-082 —
      `.env`/env-override, не правя `.env`
- [x] Сессия СТАРТУЕТ: шапка → «◐ в работе», ARCH-GATE до кода (canon-check: BL-082 —
      единый источник ₽-учёта в state; остальные — N/A с причиной)

## Задачи

### Task 1: BL-082 — ₽-кап внутри узла → `budget_stop`, не `fail`

- Выбрать на старте вариант (файл BL-082): A — LLM-узлы пишут снапшот `budget_used.rub`
  (прецедент R6 S15); B — `BudgetExceededError` маршрутизируется в `terminal_budget_stop`.
- Регресс: цена 1M = 100 ₽, кап 0.000001 ₽, clarify → `budget_stop` + `incomplete=true`
  (не `fail` и не «переформулируйте»).
- Проверить, что `FSM_MAX_LLM_CALLS`-контур остаётся корректным.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_llm_call_budget.py src/tests/unit/test_graph.py -q
# ожидаемо: новый кейс budget_stop+incomplete; прежние budget-тесты зелёные
```

---

### Task 2: BL-083 — Minor консоли S58

- «Поля» = дубль «Смысла связей»: минимальный вариант — переименовать панель в «Смысл
  связей» (реальный поток полей с ACL — отдельный BL, не здесь).
- Stale `attempt` при смене шага декомпозиции: сбрасывать/передавать epoch шага; openapi
  `StepEvent.attempt` — уточнить формулировку.
- Тест: result с `usage_notes` → `start_run()` → панель «Поля» пуста.
- Литерал `"candidate_tables"` в `console_tracer.py` → константа порта `PAYLOAD_CANDIDATE_TABLES`.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_console_tracer.py src/tests/unit/test_run_events.py -q
# ожидаемо: reset/attempt/литерал закрыты; поведение консоли не изменилось
```

---

### Task 3: BL-080 — Minor eval-модулей

- `eval_verifier._sort_token`: не терять точность на больших `Decimal`/`>2^53`
  (нормализация без float-конверсии), тест на крайние значения.
- `eval_report.aggregate`: `summary["nfr_ok"]` → `thresholds_ok`/`criteria_ok`
  (N4 — не NFR); потребителей, кроме отчёта, нет — проверить grep.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_eval_verifier.py src/tests/unit/test_eval_report.py -q
```

---

### Task 4: BL-072 — Minor `agent-api` v1

- Убрать/переписать недостижимую `outcome is None` в `_terminal_frame`.
- Endpoint-level C1-тест (без итерации тела; слот свободен, `answer_question.calls`).
- Payload `error`-кадра: `{error_class, thread_id}`, без `boom`/message.
- Тесты ownership `openai_provider.close` (инъецированный/свой/повторный).
- Литерал `internal_error` — к `API_FAIL_MESSAGE`/примеру yaml.
- `_record_boundary_fail` в ветке сбоя `thread.start()`; `_LOGGER.exception` в воркере
  (сообщение/PII — не в событие).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_agent_api_unit.py src/tests/unit/test_openai_provider.py -q
# ожидаемо: новые регрессы кусают до фикса; API-контракт не изменён
```

---

### Task 5: BL-073 — Minor наблюдаемости

- Prometheus scrape: порт API из конфига (генерация/документированный шаг), не хардкод.
- Grafana fallback-пароль: оставить dev-значение или `${…:?}` — зафиксировать ruling
  (внешнего доступа сейчас нет).
- Таблица метрик §2.3: серии без эмитентов — пометить/сверить (кэш — feat-016).
- `_paused_runs` TTL (рост в долгоживущем `agent-api`).
- Integration alerts-гейт: при `OBSERVABILITY_ALERTS=1` — `fail`, не `skip`.
- `test_otel_tracer.py`: `assert ... is not None`; `_RunState.started_monotonic` — комментарий/удаление.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_otel_tracer.py -q
make check
# при наличии инфры: OBSERVABILITY_ALERTS=1 uv run pytest src/tests/integration/test_observability.py -q
```

---

### Task 6: Закрытие BL и отчёт

- Каждый BL: все пункты выполнены или явно перенесены в новый BL (реестр + строка
  «Закрытие»); статус в файле/реестре обновить.
- `make check` зелёный; отчёт сессии + REVIEW-GATE + `make close-session`.

**✅ Самопроверка:**

```bash
make check
git status --short
```

## Критерии приёмки

- [x] BL-082: ₽-кап в узле даёт `budget_stop`+`incomplete`, не `fail`; регресс кусает.
- [x] BL-083: 4 пункта закрыты (продуктовый — ruling + BL-091), тесты консоли зелёные.
- [x] BL-080: сортировка без float-потерь, `criteria_ok` вместо `nfr_ok`, тесты зелёные.
- [x] BL-072: 7 пунктов закрыты; API-контракт не изменён.
- [x] BL-073: пункты закрыты/сверены, rulings по Grafana-паролю и порту скрейпа записаны.
- [x] `make check` зелёный; BL-файлы/реестр синхронны; ревью `code-reviewer` пройдено.

## Ловушки

1. **BL-082 — не менять `budget_stop`-контур** `FSM_MAX_LLM_CALLS`; новый кейс — только
   ₽-кап внутри узла; иначе смешаются два терминала.
2. **BL-083.1 — продуктовый выбор**: переименование панели ≠ новый поток данных; не
   тащить columns-поток в мини-волну.
3. **Тест-театр**: тест, который проходит и до фикса, не закрывает пункт — доказывать
   red/green (или объяснять, почему белый безопасен).
4. **BL-073.5** — `pytest.skip` при enforced-флаге маскирует красный гейт; при флаге
   только `fail`.
5. **API/SSE-контракт** — правки error-кадра не должны менять форму кадра; только
   источник текста/литерала.
6. **`.env`** не править; для BL-082 — env-override команды (pydantic-settings: env
   процесса выше dotenv).

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ needs-decision → закрыт райлингом R1 S63 (architect canon-check, S63_session.md): BL-082 = A по R6 S15 (₽-снапшот во всех LLM-узлах через budget_guard) + типизированный BudgetExceededError → код-флаг → terminal_budget_stop из make_guarded_route (plan_joins, clarify); B-исключение отклонён (ADR-002:88, fallback_state теряет частичный state); incomplete — только терминальный маркер; контур FSM_MAX_LLM_CALLS не меняется; BL-083.2 — эпоха/step_index в graph.node.exit, retry_count не трогать; BL-080/072/073 не архитектурные: границы модулей, зависимости, схема/ER не затрагиваются]
- REVIEW-GATE: [✅ «Ready to merge: Yes» 0C/0I/2M (ревью 2629639..1dc73a0: «With fixes» 0C/2I/4M → I-1 `2b561e8`, I-2 `6dc3822`, M-1/M-2 `3bfb12e`, M-3/M-4 → BL-092; scoped re-review 1dc73a0..3bfb12e: Yes 0C/0I/2M → fix-4 `c9e07cd`) + 2629639..c9e07cd]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **BL-082** (коммит `1774dfd`): вариант A по R6 S15 — снапшот
    `budget_used.rub` во всех LLM-узлах (`clarify`, `plan_joins`,
    `generate_sql`, `diagnose_error`; `budget_guard` в фабриках, сборка —
    `composition/container.py`); `BudgetExceededError` различается
    clarify/plan_joins → типизированный `BUDGET_STOP` → флаг `budget_exceeded`
    → `terminal_budget_stop` одной веткой `make_guarded_route`. `incomplete`
    ставит терминальный маркер (не менялся), `FSM_MAX_LLM_CALLS` не тронут.
    Регрессы: clarify (кап до вызова — `llm_calls=0`, между M1-попытками —
    `llm_calls=1`), plan_joins (между M1-попытками), негатив «M1 исчерпан без
    капа → fail», graph-level clarify/plan_joins → `budget_stop`+`incomplete`.
    Red-доказательство: до фикса graph-кейсы давали `clarification`/`fail`,
    сервисный — `fail`; после — `budget_stop`.
  - **BL-083** (`baeab30`): (1) панель «Поля» → «Смысл связей» (ключ `fields`
    сохранён — серверные настройки не ломаются); продуктовый вариант «реальный
    поток колонок с ACL» — BL-091; (2) stale `attempt`: гейт пишет
    `route_flags.retry_marker` (индекс визита), биндер выводит `attempt=0`
    при несовпадении — `retry_count` не тронут (warning canon-check учтён);
    openapi `StepEvent.attempt` уточнён; (3) регресс сброса панели на
    `start_run`; (4) литерал `"candidate_tables"` → `PAYLOAD_CANDIDATE_TABLES`.
  - **BL-080** (`f2ccaaf`): `_sort_token` — точный числовой токен через
    `Decimal` (int точно, float через `repr`, Decimal как есть; normalize,
    канонизация нуля; inf/NaN — стабильной строкой); тесты `>2^53` и
    `Decimal('1E+400')` (до фикса совпадали/коллапсировали в inf).
    `summary['nfr_ok']` → `criteria_ok` (grep: потребителей нет).
  - **BL-072** (`47f12fb`): endpoint-level C1-тест (`stream` без чтения тела —
    `answer_question.calls`/слот); payload `api.boundary_fail` закреплён
    `{error_class, thread_id}`; тесты `close` (инъецированный не закрыт, свой
    закрыт, повторный/сбой одного безопасны); литерал error-кадра →
    `API_BOUNDARY_ERROR_*`; `api.boundary_fail` в ветке сбоя `thread.start()`;
    `_LOGGER.exception` в воркере без вопроса/строк.
  - **BL-073** (`1dc73a0`): порт 8000 — инвариант топологии compose
    (`agent-api.API_PORT` закреплён с healthcheck; `API_PORT` из `.env` —
    только вне compose), docs observability v1.14; ruling: fallback пароля
    Grafana сохранён (loopback-only); таблица §2.3 сверена (серии без
    эмитентов уже помечены S18); `_paused_runs` retention
    2×`clarify_session_ttl_s` (+тесты позднего resume/снятия); alerts-гейт
    при enforce — `fail`, не `skip`; `assert ... is not
    None`; `started_monotonic` помечен тест-полем.
  - `make check` — 1366 passed/1 skipped (после fix-волны), self-test OK;
    BL-файлы/реестр синхронны (BL-072/073/080/082/083 закрыты, BL-091/092
    заведены).
  - **Ревью** (`code-reviewer`, 2629639..1dc73a0): «With fixes» 0C/2I/4M.
    I-1 закрыт `2b561e8` — retention памяти пауз 2×TTL чекпойнта (равный TTL
    снимал identity ровно в окне позднего resume, S49 I2) + регрессы на
    управляемых часах (поздний resume пишет исходные trace_id/user_id; снятие
    после retention); I-2 закрыт `6dc3822` — `_numeric_token` в
    `MAX_PREC`-контексте, тест 30-значных (до фикса `10^30+1`/`10^30+2` давали
    один токен `1E+30`); M-1/M-2 (формулировка `attempt`, «Поля» в openapi/
    docstrings) — `3bfb12e`; M-3/M-4 — BL-092 (P3). Scoped re-review фиксов
    `1dc73a0..3bfb12e` — «Yes» 0C/0I/2M; M-1/M-2 сняты `c9e07cd`.
- Отклонения от плана:
  - Самопроверка плана ссылалась на `src/tests/unit/test_openai_provider.py`
    — файла нет; тесты провайдера живут в `test_llm_client.py` (туда и
    добавлены close-тесты).
  - BL-072.2: endpoint-level тест не может быть красным на до-фиксовом коде —
    проводка «старт в хендлере» уже корректна (S50 C1); тест — защита от
    отката (BL так и формулирует «белый тест»). BL-072.4 — тесты-пины
    существующего ownership-кода (логика уже была, не было регрессий).
  - BL-083.2: вместо несуществующего `step_index` (шаговый цикл — заглушка)
    выбран маркер визита гейта — архитектор-approved альтернатива «эпоха/
    step_index», `retry_count` остаётся единственным писателем гейта.
  - BL-073.1: вместо генерации prometheus.yml выбран «закрепить порт как
    инвариант топологии compose + документировать» — минимальный вариант,
    закрывающий молчаливый дрейф.
  - BL-073.2: fallback Grafana оставлен (ruling; architect-мнение `:?` учтено
    как условие при внешнем доступе).
  - Точная арифметика «цена 1M = 100 ₽ / кап 0.000001 ₽» не дублировалась
    новым тестом: её держит `test_llm_client::test_budget_exceeded_raises_-
    before_call`; новые регрессы доказывают маппинг отказ→терминал на
    уровне сервиса и графа (инъекция `BudgetExceededError`).
- Перенесено в другие сессии:
  - BL-091 — реальный поток полей (колонки с ACL) в панели консоли
    (продуктовый вариант BL-083.1).
  - BL-092 — Minor ревью: дубль `_BUDGET_STOP_MESSAGE` между узлами и
    двойной `round(spent_rub)` (P3).
  - Отложено по canon-check: сброс fuse `generate_step_sql` на шаг
    декомпозиции — продуктовая семантика «попытки узла» (R6 S14), отдельный
    BL при необходимости; снапшот ₽ биндером `graph.py` вместо узлов —
    opinion, отдельная волна.
