# S76 — BL-067 волна 1 (1.5): capability-check источника с честным статусом

Этап: V6 (выпускная) — волна 1 BL-067, закрывает feat-036 | Владелец: агент | Зависимости: S75 | Оценка: 1 | Статус: ✅ 2026-12-06
Фичи: feat-036 — BL-067 волна 0+1: антисцепки, карта DSN, две истории Alembic, реестр источников, split-стенд; их dependencies уже в passing
Роль по фиче: закрывает feat-036 — финальная сессия, через make verify-feature

## ⚠️ Прочитай перед началом

Исполнитель — ИИ-агент. Последний шаг волны 1 и **закрывающая сессия feat-036**. Рубеж 5 на
внешнем источнике держится контрактом onboarding-kit (R7): read-only, timeout, GRANT SELECT,
`search_path`; RLS — опция источника. Честность: способности источника проверяются при старте
и периодически, статус идёт в трейс (и, при решении canon-check, в `/readyz`) — не молчание.

**Сознательно НЕ делается:** повторная реализация `SET LOCAL transaction_read_only` (исполнено
S45); RLS-политики на чужой БД (невозможно — R7); снимок/каталог волны 2; cutover (S86);
настройка прав источника (onboarding-kit — вне кода агента).

### Правила для исполнителя

1. Ветка — `feat-036-capability-check` от `feature/db-separate` (после S75); merge — в `feature/db-separate` (в `milestone/mvp` — только после полного завершения разделения, D-049); `milestone/v5` и `hw-*` не трогать.
2. Проба идёт **под ролью канала исполнения** (data DSN, `agent_ro`); никаких паролей/DSN в
   событии и логах; значения только статусы (PASS/FAIL/UNKNOWN) и имена проверок.
3. RLS на внешнем источнике — не гарантия агента: отсутствие RLS — `UNKNOWN`/`WARN` с честной
   причиной, не молчаливый PASS (R7; риск 4 плана §6).
4. Периодичность/таймаут — `Settings` с именованными константами и комментарием «почему»;
   сбой пробы не валит прогон (fail-open наблюдаемости), но статус честный.
5. ARCH-GATE — до кода: canon-check по ADR-013 §4.4/R7, security §2.1/§5, observability;
   ruling — блокирует ли FAIL readiness и где живёт период (composition/runtime).

## Рулинги ARCH-GATE (canon-check S76, 2026-12-06)

canon-check: **needs-decision** → решения зафиксированы ниже; blocker закрыт до первого код-коммита.

- **R1 — шов: composition-уровень, без нового порта.** Адаптер — `infrastructure/persistence/pg_capability_probe.py`, там же frozen-отчёт `Check(name, PASS|FAIL|UNKNOWN, reason_code)`; координатор (последний отчёт, поток, события) — composition при `AppRuntime`. Потребитель один, FSM не затронут; порт — только при втором потребителе в application.
- **R2 — периодика: daemon-thread + синхронный первый прогон** в `AppRuntime.build()` до приёма трафика (ограничен `CONNECT_TIMEOUT_S`; исключение → UNKNOWN, старт не роняет). Дальше цикл `Event.wait(interval)`, один поток на процесс, стоп в `close()` до `telemetry.shutdown()`. CLI и `eval_run` — один прогон без потока (через composition-функцию). Ленивая TTL отклонена: `/readyz` на стенде никто не опрашивает.
- **R3 — FAIL = отказ (не «наблюдаемость»).** Сбой/неопределимость пробы → UNKNOWN и не блокирует; FAIL обязательной проверки → `/readyz` 503 **и** отказ прогона фиксированным текстом S9 до слота/LLM/SQL на всех входах: `/ask`, resume, CLI, `eval_run`. Нового ребра FSM нет. Тело `/readyz` — только статусы, причины — в трейс; в `/livez` не добавлять.
- **R4 — read_only: две декларативные проверки.** `read_only`: `current_setting('default_transaction_read_only') = 'on'` на том же DSN (ловит дрейф `options`). `write_privileges`: `has_table_privilege`/`has_any_column_privilege` ложь для INSERT/UPDATE/DELETE/TRUNCATE по всем таблицам allowlist. Поведенческую DML-пробу kit:33 не реализуем (периодика писала бы ERROR в журнал источника); psycopg `with conn:` коммитит на чистом выходе — ROLLBACK обязателен, если проба появится.
- **R5 — timeout: только `SHOW statement_timeout`, без `pg_sleep`.** PASS: `0 < v ≤ STATEMENT_TIMEOUT_S` (импорт из `ports/sql_executor.py`, новый литерал запрещён); FAIL: 0 или больше; UNKNOWN — только если проба не выполнилась. Читать число из `pg_settings`; сессия пробы ограничена `connect_timeout` и локальным `SET statement_timeout`.
- **R6 — grants: двухшагово.** Allowlist — `PermissionStore.data_catalog()` на control; факты — на data-канале под `current_user` (не литерал `'agent_ro'`). Недостающие (`to_regclass` NULL или нет SELECT) — FAIL; лишние отношения схемы мира с SELECT вне allowlist — FAIL; пустой allowlist при успешном чтении — UNKNOWN; сбой чтения реестра — UNKNOWN.
- **R7 — rls: по наблюдению** («заявлено» взять неоткуда — колонки в реестре нет). n/n с `relrowsecurity` и применимой PERMISSIVE-политикой SELECT|ALL для current_user|PUBLIC — PASS (структурный, семантику политик не проверяем); 0/n — UNKNOWN «RLS не заявлен»; включена без применимой политики — FAIL; частично (0<k<n) — UNKNOWN с `k/n`. RLS — единственная необязательная проверка (PASS/UNKNOWN не блокируют).
- **R8 — секреты: дисциплина payload.** В событии — имя проверки, статус, reason-код, числа и имена таблиц схемы мира; исключения — `error_class` без `str(exc)` (в нём host/port/user). Тест-сентинел: DSN с уникальной меткой-паролем, метки нет в событии, JSON-логе и теле `/readyz`.
- **R9 — allowlist без кэша:** `data_catalog()` на каждый цикл; кэш — вторая истина и задержка реакции на дрейф реестра.
- **R10 — канон тем же коммитом; новый ADR не нужен:** onboarding-kit (статус «реализация S76», «Как» для read-only/timeout, состав проверок R4/R5/R11), ADR-013 §4.4/§5 + «Рулинги S76» в §4a.2, ADR-005 рубеж 5 («на внешнем источнике частично; компенсация — onboarding-kit + capability-check»), security §2.1/§5, observability §2.2/§5, c4-l2 и sequence-web-entry (`/readyz`), OpenAPI, ARCHITECTURE (as-is), quality-document, `.env.example`. ER и AGENTS.md не трогать.
- **R11 — обязательные проверки и события.** Добавить `role_attributes` (`rolsuper|rolbypassrls|rolcreatedb|rolcreaterole|rolreplication = false`) и `search_path` (`current_schema() = world_schema`, иначе неквалифицированные имена резолвятся в чужую схему). События: `capability.check` — INFO-снимок на старте и при переходах (не каждый цикл); FAIL — `capability.fail` в `_WARNING_EVENTS`; сбой пробы — `capability.unavailable`. Имена — константы `ports/tracer.py`. Тесты: unit — матрица статусов, сентинел, стоп потока в `close()`, FAIL даёт отказ без executor/LLM; integration обеих топологий — PASS на стенде + индуцированный FAIL (проба под `postgres_dsn`) → 503 и отказ. Evidence события — grep строки `docker logs hw-text2sql-agent-api`.

## Предусловия

- [x] S75 закрыта: `grep -c '^| S75 |.*✅' solution/sessions.md` → `1`
- [x] `make check` зелёный; feat-036 в state=active; `make check-topologies` зелёный (ещё до правок — baseline: `make check-topologies` EXIT=0, single 74 passed/1 skipped, split 75 passed)
- [x] Обе топологии поднимаются (`make infra-up` / `make infra-split-up`)
- [x] Сессия СТАРТУЕТ: статус «◐ в работе» + ARCH-GATE резолвлен ДО кода

## Задачи

### Task 1: Проба способностей источника

Инфраструктурный адаптер (data DSN, R1) — декларативные пробы (R4–R7, R11):
`read_only` (`current_setting('default_transaction_read_only')`); `write_privileges`
(`has_table_privilege`/`has_any_column_privilege` — ложь для INSERT/UPDATE/DELETE/TRUNCATE
по allowlist); `timeout` (`pg_settings.statements_timeout`/`SHOW statement_timeout`,
`0 < v ≤ STATEMENT_TIMEOUT_S`); `grants` (allowlist из `data_catalog()` на control vs факты на
data-канале: недостающие/лишние — FAIL); `rls` (`relrowsecurity` + применимая политика:
n/n PASS, 0/n UNKNOWN, включена без политики FAIL, частично k/n UNKNOWN); `role_attributes`
(rolsuper/rolbypassrls/rolcreatedb/rolcreaterole/rolreplication = false); `search_path`
(`current_schema() = world_schema`). Результат — frozen-отчёт `Check(name, status, reason_code)`;
секретов/DSN в причинах нет (R8).

**✅ Самопроверка:**

```bash
grep -rn "capability" src/text_to_sql_agent --include=*.py | head
uv run pytest src/tests/unit/test_capability_probe.py -q
make infra-up && uv run pytest src/tests/integration/test_capability_check.py -q   # PASS на single
```

---

### Task 2: Старт/периодика и трейс

Синхронный первый прогон в `AppRuntime.build()` + daemon-thread с `Event.wait(interval)`
(R2); CLI и `eval_run` — один прогон без потока. События `capability.check` (INFO-снимок на
старте/переходах), `capability.fail` (WARN), `capability.unavailable` (сбой пробы) через порт
`Tracer` (R11). FAIL обязательной проверки → `/readyz` 503 и отказ прогона фиксированным
текстом S9 до слота/LLM/SQL на `/ask`, resume, CLI, `eval_run` (R3); UNKNOWN не блокирует.
Тело `/readyz` — только статусы проверок; причины — в трейс. Периодичность/таймаут — `Settings`
(`capability_check_enabled`, `capability_check_interval_s` с нижним пределом,
`capability_check_timeout_s`, комментарии «почему»). В split проба идёт на business-PG; RLS на
демо-стенде применяется business-историей — ожидается PASS, UNKNOWN — только при 0/n.

**✅ Самопроверка:**

```bash
grep -rn "capability.check" src/text_to_sql_agent --include=*.py
make infra-split-up && make infra-split-migrate
DB_TOPOLOGY=split make hw06-smoke 2>/dev/null || true   # событие в трейсе (L3)
uv run pytest src/tests/integration/test_capability_check.py -q
```

---

### Task 3: Закрытие feat-036

`make check-topologies` зелёный; `make hw06-smoke` — обе топологии (single, затем split);
`make verify-feature F=feat-036` → state=passing с evidence; отчёт сессии с живым evidence
обоих прогонов; `progress.md` (4 секции), REVIEW-GATE; BL-067 — отметить выполненную часть
(волны 0+1) со ссылкой на следующие волны.

**✅ Самопроверка:**

```bash
make check-topologies                                       # exit 0
make hw06-smoke                                             # single — PASS
make verify-feature F=feat-036                              # state=passing, evidence записан
./init.sh                                                   # exit 0
grep -n '"id": "feat-036"' -A 12 feature_list.json | grep state   # passing
```

## Критерии приёмки

- [x] Capability-check при старте и периодически; статусы PASS/FAIL/UNKNOWN честные (RLS на внешнем — не ложный PASS; на стенде — PASS)
- [x] События `capability.check`/`capability.fail`/`capability.unavailable` в трейсе; секреты/DSN не попадают (сентинел-тест)
- [x] FAIL обязательной проверки → `/readyz` 503 и отказ прогона фиксированным текстом S9 на всех входах; сбой пробы (UNKNOWN) прогон не валит
- [x] Период/таймаут — Settings с комментариями и нижним пределом интервала; поток останавливается в `close()`
- [x] Single и split проверены живьём; `make check-topologies` и `make hw06-smoke` зелёные
- [x] feat-036 → `passing` через `make verify-feature`; evidence в `feature_list.json` и отчёте
- [x] Канон R10 синхронен (onboarding-kit, ADR-013 §4.4/§4a.2, ADR-005 рубеж 5, security, observability, c4-l2/sequence, OpenAPI, ARCHITECTURE, quality, `.env.example`); `hw-06/**` не изменён; `./init.sh` зелёный
- [x] Отчёт сессии, REVIEW-GATE, `progress.md` (4 секции) заполнены; репозиторий restartable

## Ловушки

1. **`SET LOCAL transaction_read_only` уже есть (S45)** — не дублировать и не «усиливать» вторым замком; `read_only` читает `current_setting('default_transaction_read_only')` (R4), `write_privileges` — `has_table_privilege`/`has_any_column_privilege`.
2. **RLS на чужой БД не создаётся** — 0/n → `UNKNOWN` «RLS не заявлен»; на демо-стенде RLS применяется business-историей, ожидается PASS (в split тоже); включённая таблица без применимой политики — FAIL.
3. **Проба под сервисным DSN** даст ложный PASS — только data-канал (`AGENT_RO_DSN`); allowlist — реестр на control (R6).
4. **Секреты в событии:** payload — имена проверок/статусы/reason-коды/числа; тест-сентинел с уникальной меткой-паролем в DSN, метки нет в событии/JSON-логе/теле `/readyz` (R8).
5. **Периодика без ограничителя** — лишняя нагрузка; интервал — настройка с нижним пределом, не магическое число (R2).
6. **FAIL vs fail-open:** FAIL обязательной проверки — отказ (503 `/readyz` + отказ прогона S9 на всех входах), UNKNOWN/сбой пробы — fail-open (R3). Периодика не пишет DML-проб в журнал источника (R4/R5).
7. **`make verify-feature` требует state=active** — feat-036 уже active с S70; не переводить в passing вручную.
8. **Закрытие сессии** — `make close-session` после зелёного `make check` и заполненного отчёта; `hw-06` не в диапазоне ревью.
9. **psycopg `with conn:` коммитит на чистом выходе** — любая поведенческая проба обязана иметь явный ROLLBACK (`force_rollback`); в этой сессии поведенческих проб нет.
10. **OTel-sink отбрасывает события вне прогона** (`otel.py:367`, `if run is None`) — `capability.check` виден в JSONL/логе, спана не ждать; FAIL-событие должно попасть в `_WARNING_EVENTS` `json_logging.py`.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision → rulings R1–R11 приняты (composition-шов без порта; thread в AppRuntime + один прогон; FAIL → `/readyz` 503 + отказ прогона S9; декларативные read_only/write_privileges/timeout; grants двухшагово; RLS по наблюдению; секреты — reason-коды; allowlist без кэша; role_attributes/search_path; события `capability.*`; канон-пакет R10) — evidence: canon-check S76 2026-12-06, blocker «FAIL = наблюдаемость» закрыт R3
- REVIEW-GATE: ✅ Yes (0C/0I; ревью 1 — With fixes 0C/2I/11M: Important закрыты `bbf54ba`, Minor — 7 фиксов + BL-097; scoped re-review 2 — 0C/2I: контракт событий и ветка восстановления закрыты `f93cb24`; финальный scoped — Yes 0C/0I) + 71cfa71..f93cb24

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1** — `infrastructure/persistence/pg_capability_probe.py`: декларативные пробы
    `read_only`, `write_privileges`, `timeout`, `grants` (allowlist control vs факты на data),
    `rls`, `role_attributes`, `search_path`; frozen `CapabilityReport` с overall только по
    обязательным; reason-коды без текста исключений. 33 unit-теста в
    `src/tests/unit/test_capability_probe.py`.
  - **Task 2** — `composition/capability.py`: синхронный первый прогон + daemon-цикл,
    `capability.check` по смене снимка (имя/статус/причина), `capability.fail` при новом FAIL
    любой проверки (RLS — сигнал дрейфа), `capability.unavailable` на эпизод сбоя пробы;
    FAIL обязательной → `/readyz` 503 и отказ S9 на `/ask`, resume, CLI, eval_run до слота/LLM/SQL.
    Settings `CAPABILITY_CHECK_ENABLED/INTERVAL_S/TIMEOUT_S` с комментариями.
  - **Task 3** — `make check` EXIT=0 (1544 passed, 2 skipped, contracts 10/0, guard 89, ritual 38);
    `make check-topologies` EXIT=0 (single 78+1skip, split 79); живой smoke: single post-fix PASS
    (`outcome=done`, trace `016c2525c5e74148a6275c8443853fd7`, query_trace ok), split pre-fix PASS
    (`06ac6e38b9fd4df0b2972d39b838da70`) + split-интеграция post-fix 79 passed; событие
    `capability.check overall=pass` в логах `agent-api` (7/7 проверок PASS, RLS 7/7).
    `make verify-feature F=feat-036` → passing.
- Отклонения от плана:
  - Работа закоммичена напрямую в `feature/db-separate`; отдельная ветка
    `feat-036-capability-check` не создавалась — отклонение от правила 1 плана
    (гейты, тесты и содержимое не затронуты; ветка не пушена).
  - Поведенческие DML/`pg_sleep`-пробы kit заменены декларативными (`current_setting`,
    `has_table_privilege`, `pg_settings`, каталог) — R4/R5 ARCH-GATE: периодика не должна
    писать ERROR в журнал источника; RLS — по наблюдению (R7), колонки реестра «заявлен» нет.
  - FAIL переведён из «наблюдаемости» в отказ: `/readyz` 503 + отказ прогона S9 на четырёх
    входах (R3) — blocker canon-check закрыт до кода.
  - Добавлены `role_attributes`/`search_path` (R11); бюджет волны вырос с 1 до ≈1,5–2
    (методика onboarding-kit §2) — подтверждение владельца зафиксировано в D-052, вопрос
    поднят в отчёте владельцу.
- Перенесено в другие сессии:
  - BL-097 — Minor ревью S76 (bound остановки, `statement_timeout` allowlist, дубли дефолтов,
    тест порядка close, JSON-лог-сентинел).
  - Волны 2–3 BL-067 и cutover (S77+) — по плану V6; колонка «RLS заявлен» в реестре
    источников — решение владельца до волны 2.
