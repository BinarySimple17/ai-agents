# S87 — Беклог-гигиена волн разделения БД

Этап: V6 — пост-cutover беклог (harness) | Владелец: агент | Зависимости: S86 | Оценка: 1.25–1.5 | Статус: ✅ 2026-12-09
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

Сессия закрывает девять Minor-хвостов, накопленных ревью волн разделения БД
(S71–S86). Почти все пункты — гигиена: дубли, изоляция тестов, формулировки.
**Исключение — BL-104**: throttle `/readyz` и алерт UNKNOWN меняют поведение
наблюдаемости (канон и алерты — тем же коммитом). BL-098 (константы DDL)
перенесён в S89: без новой control-ревизии он невозможен (canon-check S87). Каждый BL —
отдельный атомарный коммит с закрытием записи (`solution/backlog/BL-…` →
статус «закрыт», `make archive` переносит в `backlog/archive/`).

**Сознательно НЕ делается:** BL-098 (S89 — статически связан с новой
control-ревизией), BL-100/101/105 (S89–S90), BL-102/107/090 (S88), новые
фичи, рефакторинг «заодно». Если правка требует контракта/ADR —
не делать: закрыть BL отказом с обоснованием.

### Правила для исполнителя

1. Ветка — `harness/s87-backlog-hygiene` от `feature/db-separate` (D-058); merge — в неё. `milestone/*` — только по команде владельца.
2. Один BL = один коммит: код/тесты + закрытие записи беклога. BL-094 закрыть
   отказом, если общего кода меньше трёх использований (абстракция не заводится).
3. Поведение fail-closed (BL-097, BL-106) не ослаблять: сужение `except`/
   границ пробы — только до точно доказанного класса ошибок.
4. Для BL-099/103/104 (`/readyz`, freshness, пробы) — `make check-topologies`
   обязателен: обе плоскости; BL-104 — `docs/observability.md`, алерты
   `infra/observability/prometheus/alerts.yml`, onboarding-kit §5, именованная
   константа окна throttle.

## Предусловия

- [x] S86 закрыта и влита: `git log --oneline -1` содержит `Merge harness/s86-cutover`
- [x] `make check` зелёный (baseline репозитория)
- [x] Сессия СТАРТУЕТ: шапка → «◐ в работе», ARCH-GATE до кода

## Задачи

### Task 1: BL-108 — unit-гейт CI-топологии

Тест по `.github/workflows/ci.yml`: шаг `bash init.sh` обязан иметь
`env.DB_TOPOLOGY: split`. Bite: удалить строку → тест красный.

**✅ Самопроверка:** `uv run pytest -q src/tests/unit/test_compose_split.py` — новый тест падает на до-фиксовом yml и проходит после.

### Task 2: BL-094 — дубли инфра-хелперов persistence

Свести дубли только при ≥3 использованиях; иначе закрыть отказом с обоснованием.

**✅ Самопроверка:** `uv run pytest -q src/tests/unit` + `uv run lint-imports`.

### Task 3: BL-095 — parity-снимок S73 и хвосты тестов двух историй

**✅ Самопроверка:** `uv run pytest -q src/tests/unit/test_db_migrate.py src/tests/integration/test_infra_schema.py`.

### Task 4: BL-096, BL-097 — Minor S75/S76

Отступы `run_checks`, минимизация env двери; границы пробы и дубли дефолтов.
По одному коммиту на BL. После Task 4 — чекпойнт (D-043): если бюджет волны
исчерпан, зафиксировать продолжение в progress.md, не гнать остаток «на зубах».

**✅ Самопроверка:** targeted pytest + `uv run ruff check`; для BL-097 — пробы capability на обеих топологиях.

### Task 5: BL-099 — второй reader реестра и инвариант `source_ref`

**✅ Самопроверка:** `make check-topologies` (обе ноги).

### Task 6: BL-103, BL-104 — Minor S82

Изоляция freshness-тестов, мёртвый заголовок снимка; throttle `/readyz`,
алерт UNKNOWN, payload ingest-логов. BL-104 — поведенческий: порог окна — именованная
константа, канон observability + алерт тем же коммитом, регресс на «не душит БД».

**✅ Самопроверка:** targeted integration + `make check-topologies`; `/readyz` под нагрузкой не душит БД.

### Task 7: BL-106 — Minor S84

Overload-устойчивость проверки `proconfig`, сужение `except` пробы свежести.

**✅ Самопроверка:** targeted integration; fail-closed сохранён (тест на неизвестный класс).

## Критерии приёмки

- [x] Девять BL закрыты или обоснованно отклонены (запись с решением)
- [x] `make check` и `make check-topologies` зелёные
- [x] Поведение не изменено, кроме BL-104 (канон/алерт + регресс)
- [ ] Журнал (progress/session) обновлён, репо restartable

## Ловушки

1. **Абстракция ради абстракции** (BL-094) — дубль двух строк дешевле неверного общего хелпера.
2. **Ослабление fail-closed** (BL-097/106): сужение `except` до неверного класса = тихий пропуск дрейфа.
3. **Алерт UNKNOWN** (BL-104) — не должен шуметь на каждом промахе пробы (fail-open шум).
4. **Пакетная сессия** — десять BL не повод на один коммит: закрытие каждого отдельно, иначе откат одного тянет все.

## Гейты субагентов (заполняется по факту)

- ARCH-GATE: ✅ canon-check батча S87–S90 (architect, 2026-12-09) — «needs-decision» с закрытыми блокерами: D-058 (база `feature/db-separate`), BL-098 → S89 (нужна control-ревизия), BL-104 — поведение + канон observability + алерт одним коммитом; собственных архитектурных решений S87 не требует (границы слоёв/схема/ER не меняются).
- REVIEW-GATE: ✅ Ready to merge — Yes, 0C/0I/0M после фикс-волны и scoped ре-ревью (6855fdc..fd6eed9; первое ревью — With fixes 0C/2I/4M → фиксы 876dc21/b777dd5/f9c9e39, затем три Minor ре-ревью закрыты финальным коммитом).

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **BL-108** (`d6d92a9`): `test_ci_init_step_requests_split_topology_explicitly` —
    шаг `bash init.sh` обязан иметь `env.DB_TOPOLOGY=split`; bite проверен дважды
    (без строки — red). Побочно: `ci.yml` был **невалидным YAML** (двоеточие в
    `name` шага) — имя закавычено, файл парсится.
  - **BL-094** (`f1d6527`): `infrastructure/errors.py` — единый `shorten_message`
    (+3 unit-теста); четыре копии `_shorten`/`shorten_error_message` и
    `memory/errors.py` удалены; `CONNECT_TIMEOUT_S` — из порта `sql_executor`.
  - **BL-095** (`5f1bd24`): parity-снимок + `schema_grants`/`auth_columns`/
    `set_config_execute`; пин `_DSN_ENV_VARS`; идемпотентность — один `migrate()`
    и версии из `resolve_dsn()`; hint пустого `alembic_version` честный; докстринг
    `_legacy_upgrade` фиксирует cluster-wide `ALTER ROLE`.
  - **BL-096** (`ab4ebc1`): `run_checks` — `ask`/`result_field` вынесены на
    верхний уровень, тело переиндентировано (heredoc не тронут); п.2 (env-дверь
    `auth`/`frontend`) — отказ: `Settings` требует полный DSN-набор, нужен
    отдельный контракт настроек.
  - **BL-097** (`41936db`, `8c6dc03`): `shutdown_join_bound_s` из
    `capability_check_timeout_s`; `SET LOCAL statement_timeout` на всех
    planner-чтениях; `CAPABILITY_TIMEOUT_MAX_S`; пины дефолтов; регресс порядка
    `AppRuntime.close()`; сентинел через реальный `JsonLogTracer`.
  - **BL-099** (`df3c155`): `business_tables_from_catalog` удалён, тест читает
    через `PgPermissionStore.data_catalog`; комментарий инварианта `source_ref`;
    п.3 передан в BL-101.
  - **BL-103** (`f9f59b3`): fixture `default_snapshot_preserved` на четырёх
    freshness-тестах; удалены `SourceSnapshotHeader`, `read_current_header`,
    `_CURRENT_HEADER_SQL`, `_json_object`, `reconciliation_payload`.
  - **BL-104** (`62b63d4`): `PROBE_THROTTLE_S=10s` + `refresh_throttled()` для
    `/readyz` и `snapshot_blocked()`; событие `source_catalog.probe_error` для
    fail-open UNKNOWN (алерт его не ловит); `ConsoleFormatter` печатает payload;
    observability v1.22, onboarding §5, alerts.yml.
  - **BL-106** (`b934c62`): proconfig по сигнатуре функции; `_FRESHNESS_PROBE_ERRORS`
    в `EdgeActivator`/`_freshness_check`; регресс «AttributeError не маскируется».
  - Ветки по D-058 восстановлены: работа в `harness/s87-backlog-hygiene`,
    merge-коммит `53dc0d7` в `feature/db-separate`.
  - Ревью `code-reviewer`: With fixes 0C/2I/4M → фикс-волна `876dc21`/`b777dd5`/`f9c9e39`
    (I1 — bound `stop()` учитывает чтение allowlist и считает проверки из `ALL_CHECKS`;
    I2 — регресс recovery гейта `/ask` и истечения окна throttle; Minor — политика
    усечения сэмпла отдельной ручкой, `probe_error` в строке счётчика, дубль заголовка
    BL-106), merge `19ba0c7`; scoped ре-ревью — Yes 0C/0I/3M (дискриминирующий тест окна
    throttle, guard `max_chars`, бюджет statement'ов по границе адаптера) — закрыты
    финальным коммитом, merge `fd6eed9`.
  - **Evidence:** `./init.sh` EXIT=0 — 1771 passed, 1 skipped, 1 warning;
    `uv run lint-imports` — 10 contracts kept; `make check-topologies` — split
    142 passed / single 140 passed + 2 skipped, обе ноги OK.
- Отклонения от плана:
  - Работа сначала коммитилась прямо в `feature/db-separate`; топология D-058
    восстановлена переносом коммитов на `harness/s87-backlog-hygiene` и
    merge-коммитом (деревья идентичны).
  - BL-098 не кодился (перенесён в S89 по канон-check батча — нужна control-ревизия).
  - BL-096(2), BL-103(3) закрыты отказом/условием с обоснованием (см. Отчёт BL).
- Перенесено в другие сессии:
  - BL-101 (Task 3 S90) — политика подавления комментариев + guard по `\b`-именам
    (перенос из BL-099(3)); BL-102/107/090 — S88; BL-100/098 — S89; BL-105 — S90.
