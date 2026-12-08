# S83 — BL-067 3.1: gate runner и пробы данных через источник

Этап: V6 (выпускная) — волна 3 BL-067, продолжает feat-038 | Владелец: агент | Зависимости: S82 | Оценка: 2.0 | Статус: ✅ 2026-12-08
Фичи: feat-038 — BL-067 волна 3: CI-гейт активации рёбер — пробы через источник, ci_report, draft→active; их dependencies уже в passing
Роль по фиче: продолжает feat-038 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Первая сессия волны 3 (CI-гейт активации рёбер, BL-026, ADR-006 §4.2). К старту готовы:
снимок каталога источника и ingest/reconciliation (S77–S82, feat-037 passing), split-стенд
и карта DSN (S75), capability-check (S76), реестр `agent_relationships` в control plane
с колонкой `ci_report jsonb` (не используется) и вьюхой `agent_relationships_active`.

Задача сессии — **gate runner**: для ребра в статусе `draft` собрать протокол проверок
«по факту»: статические факты из снимка (колонки/типы/ключи/оператор), затем агрегаты на
источнике (уникальность, доля сирот, измеренный fan-out) и доказательство связности
данными (value-overlap + join-probe, карточка I-1). Итог — детерминированный JSON-отчёт
`ci_report`; статус ребра в этой сессии **не меняется**.

**Сознательно НЕ делается:** перевод `draft → active`, канал `registry_writer`, DB-защита
активации и финальные пороги cost-guard — S84; тесты-матрица, канон-закрытие и
`make verify-feature` — S85; cutover `DB_TOPOLOGY=split` — S86; вопрос-кэш feat-016;
правки `hw-06/**` и `milestone/v5` (D-037).

### Правила для исполнителя

1. Ветка — `feat-038-edge-ci-gate` от `feature/db-separate`; merge — в неё; `milestone/*` и `hw-*` не трогать.
2. Гейт — детерминированный код, не LLM; `EXPLAIN ANALYZE` запрещён; пробы на источнике — read-only,
   только таблицы/колонки из allowlist `agent_data_sources`, под ролью с явными грантами
   (`AGENT_RO_DSN` — прецедент capability-check). `SELECT ... INTO`, DDL/DML в пробах запрещены.
3. Разделение слоёв: политика вердикта (правила «что считается passing») — domain/application,
   SQL-пробы и чтение снимка — infrastructure, сборка — composition, CLI — apps. Порты — в
   `application/ports/`, импорты по AGENTS.md.
4. Снимок может быть устаревшим: статические проверки используют ревизию снимка, а устаревший/
   неполный снимок даёт `error`/`failing`, а не «доверимся». Источник недоступен — то же.
5. Канон R10 — тем же коммитом: ADR-006 §4.2/§4.4 (перечень проверок, протокол), трассировка
   BL-026/BL-050(c). PII: в отчёт и события — только агрегаты/счётчики, без значений и SQL с литералами.

## Предусловия

- [x] S82 закрыта: `grep -c '^| S82 |.*✅' solution/sessions.md` → `1`
- [x] `make check` зелёный; `make check-topologies` зелёный (обе топологии)
- [x] feat-037 `passing`; feat-038 переведена в `state: active` на старте (не перед закрытием)
- [x] Снимок строится: `make ingest-source-catalog` → exit 0; статус снимка `complete`
- [x] `make reconcile-source-catalog` не показывает блокирующих классов (или они явно объяснены)
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода
      (canon-check architect ✅ либо обоснованный N/A) — старт-гейт D-027

## Задачи

### Task 1: Контракт отчёта и скелет gate runner

- Порт/контракт в `application/ports/` (имя — по рулингу ARCH-GATE): вход — `edge_id`/строка
  реестра `draft`; выход — отчёт: `verdict` (`passing|failing|error`), `checks[]`
  (`name/status/evidence/measured/declared`), `probed_at`, `snapshot_revision`, `source_ref`,
  `probe_role`, `cost` (счётчики/время), `errors[]`. Порядок проверок детерминирован.
- Правила вердикта — чистая функция (domain/application): любая обязательная проверка
  `failing|error` → итог не `passing`; неполнота/непроверяемость — `error`, не «ок».
- CLI `apps/edge_ci_gate.py` + цель `make edge-ci-gate EDGE=<edge_id>` (без `EDGE` — все `draft`):
  читает реестр сервисным DSN (прецедент S79/R4 — писатель control-объектов), печатает отчёт
  в stdout; **без изменения статуса**. Запись `ci_report` — Task 5.
- Слои и проводка — по AGENTS.md; никаких LLM-вызовов.

**✅ Самопроверка:**

```bash
uv run ruff check src && uv run ruff format --check src && uv run lint-imports
uv run pytest src/tests/unit/test_edge_ci_policy.py -q      # exit 0
uv run --env-file .env python -m apps.edge_ci_gate --dry-run   # детерминированный JSON, без DSN/секретов
```

---

### Task 2: Статические проверки из снимка

- Колонки `left_columns`/`right_columns` существуют в снимке (`agent_source_columns`),
  типы совместимы (в т.ч. uuid↔text, numeric↔int — правило совместимости фиксируется в домене),
  ключи/уникальность — из `agent_source_constraints`; оператор `join_operator = '='`
  поддержан исполнителем (BL-050(c)) — иной оператор `failing` с фиксированной причиной.
- Ревизия и возраст снимка берутся из `agent_source_snapshots`; устаревший/неполный снимок
  (гейт свежести S82) → `error`/`failing` с явным кодом причины.
- Никаких чтений бизнес-строк на этом шаге — только метаданные control plane.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/integration/test_edge_ci_gate.py -q -k "static or snapshot"
# ожидаемо: missing column → failing; type mismatch → failing; join_operator '!=' → failing
```

---

### Task 3: Пробы данных на источнике — уникальность, сироты, fan-out

- Адаптер infrastructure: `COUNT`/`COUNT(DISTINCT)` ключа (или выборка с `LIMIT` — по
  cost-guard), доля сирот (anti-join `LIMIT 1` + счётчик), измеренный fan-out
  (`GROUP BY` ключ, `ORDER BY count DESC LIMIT 1`) — на источнике, под пробной ролью,
  с `statement_timeout`.
- Сверка измеренного fan-out с заявленной `cardinality` ребра **в обе стороны**: расхождение
  (`1:n` объявлено, измерено `n:1`/`1:1` и т.п.) → `failing`; заодно ловится дрейф схемы.
- Проба возвращает `cost` (оценка `pg_class.reltuples` до запроса, фактические строки/время);
  структура готова к cost-guard S84 — полный скан без предела не запускается.
- `EXPLAIN ANALYZE` не использовать; `EXPLAIN` без ANALYZE допустим только для оценки.

**✅ Самопроверка:**

```bash
make infra-up && make infra-migrate && make ingest-source-catalog
uv run pytest src/tests/integration/test_edge_ci_gate.py -q -k "probe or fanout"
# ожидаемо: сид-ребро orders/customers — passing по fan-out; подменённая cardinality — failing
```

---

### Task 4: Value-overlap и join-probe (I-1)

- Value-overlap: доля значений левой ключевой колонки, покрытых правой (приближение по выборке
  с `LIMIT`, детерминированный порядок — не «случайный sample», чтобы вердикт был воспроизводим).
- Join-probe: `SELECT 1 FROM ... JOIN ... ON ... LIMIT 1`; при несовпадении типов — retry
  с cast обеих сторон в `text`; связь подтверждена, только если join вернул строку.
- Ограничения: пробы только по ключевым колонкам ребра и только по allowlist; свободный текст/
  PII-колонки не сэмплируются; в отчёт — только доля/булево/счётчики, значения не сохраняются.
- Режим для очереди FK-кандидатов (I-1): тот же адаптер, `--fk-candidates` — evidence в stdout/
  `.harness/` для владельца; статус кандидата не меняется (решение владельца остаётся у владельца).
  Если объём растёт — парковать в беклог, а не расширять сессию.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/integration/test_edge_ci_gate.py -q -k "overlap or join_probe or cast"
# ожидаемо: нулевое пересечение → failing; int↔text пара → passing после cast-retry;
# не-allowlist таблица → отказ без запроса к источнику
```

---

### Task 5: Запись протокола и события

- Запись `ci_report` для каждого проверенного `draft`-ребра сервисным DSN (прецедент S79/R4);
  статус не меняется, `version` не растёт. Повторный прогон на той же ревизии снимка
  идемпотентен (тот же отчёт).
- События трейса/метрики `edge_ci.*` (run/check/verdict, длительности, счётчики классов) без PII
  и без текста SQL с литералами; через порт Tracer, не прямым логом.
- При недоступном источнике/снимке — `ci_report` с `verdict=error`, событие с причиной, exit != 0.

**✅ Самопроверка:**

```bash
make edge-ci-gate EDGE=<draft-edge-id>     # exit 0, отчёт записан
uv run --env-file .env python -c "import os, psycopg, json; c=psycopg.connect(os.environ['POSTGRES_DSN']); print(json.dumps(c.execute(\"select status, ci_report->>'verdict' from agent_relationships where edge_id='<draft-edge-id>'\").fetchone(), ensure_ascii=False))"
# ожидаемо: status=draft, verdict=passing|failing|error — статус НЕ active
```

## Критерии приёмки

- [x] Gate runner собирает отчёт по `draft`-рёбрам: статические факты — из снимка, данные — с источника
- [x] Проверки покрывают: существование колонок/типы, уникальность/сироты, fan-out против `cardinality`, `join_operator='='`, value-overlap + join-probe
- [x] Пробы read-only, только allowlist, только ключевые колонки ребра; PII-значения не читаются и не попадают в отчёт/события
- [x] Недоступный источник/сбой/устаревший снимок → `verdict=error`, fail-closed; exit-код ненулевой
- [x] Статус ребра в сессии не меняется; `ci_report` записан; повторный прогон идемпотентен
- [x] Юнит+интеграционные тесты зелёные; `make check-topologies` не сломан
- [x] feat-038 остаётся `active` с allowlist (`bash scripts/clean-state-check.sh . feat-038`); продолжение зафиксировано в `progress.md`
- [x] `hw-06/**` и `milestone/v5` не изменены; репозиторий restartable (`./init.sh`)

## Ловушки

1. **`draft`-рёбер в сидах нет** — не мутируйте production-сиды; создавайте `draft` в фикстуре/транзакции теста (INSERT + откат) либо отдельной тестовой вставкой под сервисным DSN.
2. **`COUNT(DISTINCT)` на большой таблице** — это полный скан; cost-guard (оценка `reltuples` до запроса) обязателен уже в S83, иначе гейт сам станет DoS источника.
3. **Случайная выборка ломает детерминизм вердикта** — фиксируйте порядок/границы выборки, иначе повторный прогон даёт другой отчёт и «мигающий» гейт.
4. **PII в отчёте** — не сохраняйте примеры значений/sample-строки и не логируйте SQL с литералами; только доли, счётчики, имена колонок.
5. **Split-топология** — на источнике нужен data-DSN (`AGENT_RO_DSN`), не control; проба через control-PG в split «сработает» на демо и соврёт на внешней БД.
6. **Забытая активация фичи** — feat-038 в первый же день `active`, иначе `make verify-feature` в S85 упрётся в состояния.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision → рулинги приняты до кода (architect canon-check по плану S83; R1–R10). Блокеры: B1 роль CI-проб (канон — отдельная сервисная роль, не `agent_ro`) → **решение владельца 2026-12-08: вариант A** (отдельная read-only роль в business-истории `biz_0003`, свой GRANT/RLS/DSN-канал); B2 RLS `agent_ro` требует `app.user_id` (0 строк) — снят вариантом A. Rulings: R1 — новый порт не заводим, шов composition (прецедент D-052); R2 — `domain/edge_ci.py` (VO/порядок/коды/чистая политика), `infrastructure/persistence/pg_edge_ci_probe.py` (read_draft/measure/write_report), `composition/edge_ci.py`, `apps/edge_ci_gate.py`; R3 — роль `agent_ci_probe` + канал данных в Settings/.env/compose/split-env/CI; R4 — одно соединение/одна REPEATABLE READ READ ONLY транзакция на ребро, `SET LOCAL statement_timeout`, идентификаторы из снимка, allowlist до соединения; R5 — версионированный контракт `ci_report` (`version`, `edge_id`, `edge_version`, `checks[]` фикс. порядка, `snapshot_revision`, `ds_id/schema_name/conn_ref`, `probe_role`, целые `cost`, `errors[]` без текста исключений; `probed_at`/времена вне детерминированной части); R6 — идемпотентность по fingerprint, `UPDATE … WHERE status='draft' AND version=<прочитанная>`; R7 — `failing` =опровергнуто, `error` = проверить нельзя (stale/incomplete/unavailable/cost-guard/no_rows), exit 0/1/2; R8 — уникальность passing только по PK/UNIQUE снимка или полному COUNT, выборка → error; fan-out в обе стороны; пороги — Settings; R9 — PII-агрегаты, наружу только числа/булевы + residual risk в RISKS; R10 — перечень канона (ADR-013 §4a.9, ADR-006 §4.2, security §2.1/§3, observability, RISKS, ER v1.21, onboarding-kit). W8: `--fk-candidates` паркуется в беклог (план сессии допускает).
- REVIEW-GATE: ✅ **Ready to merge: Yes** — ревью-1 «No» (1 Critical: форма ключа давала `passing` по префиксу пар; 9 Important: идемпотентность/allowlist/коды снимка/права/схема/роль/DRY/тесты/команда фичи) → fix-волна `a710f70` + minor-полировка `3423222` → re-review «Yes» (0 Critical/0 Important; дельта `a710f70..3423222` без блокеров) + `1a5aedf..c02dfae`

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1 (контракт и скелет):** `domain/edge_ci.py` — версионированный контракт
    `ci_report` v1 (`version`, `edge_id`, `edge_version`, `verdict`, `checks[]`
    фиксированного порядка из 11 имён, `snapshot_revision`, `ds_id`/`schema_name`/
    `conn_ref`, `probe_role`, целые `cost`, `errors[]` без текста исключений,
    `probed_at`, `fingerprint` без времени/`elapsed_ms`/`reltuples`); чистая политика:
    `decide_verdict` (error > failing; `skipped` не двигает; пустое — error),
    `types_compatible` (семейства; text↔скаляр → cast_required; uuid↔int — incompatible),
    `fanout_matches` (обе стороны), `unique_sides`/`orphans_required`; CLI
    `apps/edge_ci_gate.py` + `make edge-ci-gate [EDGE=]`, `--dry-run` (без проб и записи).
  - **Task 2 (статика):** `columns_check` (наличие в снимке), `types_check`
    (совместимость/cast_required/incompatible), `key_declared` (PK/UNIQUE ровно по
    ключу), `operator_check` (`=`; иной — `failing`); свежесть снимка — проба S82 как
    есть (`stale|incomplete|missing|unavailable|unknown` → `error`).
  - **Task 3 (пробы):** `PgEdgeCiProbe.measure` — одна `REPEATABLE READ, READ ONLY`
    транзакция на ребро, savepoint на пробу, `SET LOCAL statement_timeout`;
    bounded-count (`LIMIT cap+1`) + `GROUP BY` max-per-key → уникальность (сторона «1»)
    и fan-out в обе стороны; anti-join сирот стороны «n»; `cost` — целые счётчики,
    `reltuples` — информативная оценка; выше предела — `cost_guard_refused` (error).
  - **Task 4 (I-1):** value-overlap по детерминированной выборке (`ORDER BY` + `LIMIT`,
    пара `sampled/matched`), join-probe `LIMIT 1` с cast-retry (`::text`) по SQLSTATE
    42883/42846/42725/42583 — для join и overlap; наружу только агрегаты/булевы.
  - **Task 5 (запись/события):** `write_report` — `UPDATE … SET ci_report` только при
    `status='draft' AND version=<прочитанная>` и только при смене fingerprint
    (идемпотентность, триггер `relationships` не двигается зря); события
    `edge_ci.run|check|verdict` через порт `Tracer` (без имён/значений/SQL/DSN);
    источник недоступен → `verdict=error`, exit 2, статус ребра не меняется.
  - **Инфраструктура роли (R3):** миграция `biz_0003_ci_probe_role` — роль
    `agent_ci_probe` (LOGIN/NOSUPERUSER/NOINHERIT, `default_transaction_read_only=on`,
    `statement_timeout='30s'`, `GRANT SELECT` по allowlist, RLS-политика
    `agent_ci_allowed_tables USING (true)`); канал `AGENT_CI_DSN` + контейнерный,
    `AGENT_CI_PASSWORD`; Settings-лимиты `EDGE_CI_MAX_SCAN_ROWS` 200 000 /
    `EDGE_CI_OVERLAP_ROWS` 1000 / `EDGE_CI_PROBE_TIMEOUT_S` 5 s; `split-env.sh`
    переводит канал на business-PG; гейт-тест — в SUBSET `check-topologies`.
  - **Evidence:** `make check` EXIT=0 — **1707 passed, 3 skipped** (ARCH-GATE OK,
    contracts 10/0); `make check-topologies` EXIT=0 — single **118 passed + 2 skipped**,
    split **120 passed**; live single: draft `customers(1)→orders(n)` →
    `verdict=passing` (11/11 проверок), `ci_report` записан, `status=draft`,
    `version=1`, `probe_role=agent_ci_probe`, `snapshot_revision=v1:07a97df0…`;
    повторный прогон — `probed_at` не изменился (идемпотентная запись); `--dry-run` —
    exit 0, пробы `dry_run`, `ci_report` не тронут; `cardinality=n:1` → `failing`
    (fanout+uniqueness), `join_operator='!='` → `failing` (пробы `skipped`),
    отсутствующая колонка → `failing`, `settings_version` → allowlist `failing`.
  - **Коммит:** `17e5b4b` (код+тесты+миграция+env+канон+RISKS/ER/observability+
    DECISIONS D-055+BL-105); `13ecb0b` — знаменатель доли сирот считается от всех
    строк (NULL-ключ — сирота по семантике join) + регресс-тест
    `test_orphan_denominator_counts_null_keys`; `a710f70` — fix-волна ревью
    (C1/I2–I10); `3423222` — minor-полировка (lock_timeout записи, обязательный
    `world_schema`, тест `snapshot_unavailable`); `c02dfae` — счётчик тестов
    в quality-document.
- Fix-волна ревью S83 (вердикт «No» — 1 Critical, 9 Important; закрыты в этой же
  сессии, каждое — с регресс-тестом):
  - **C1 — длина ключа не проверялась:** `columns_check`/`types_check` отвергают
    пустой/разной длины ключ (`column_count_mismatch`, `failing`), `zip` в domain и
    пробах — strict; интеграционный тест `left 1 / right 2` на до-фиксовом коде
    давал `passing`.
  - **I2 — no-op-UPDATE двигал `settings_version`:** `write_report` читает
    `status/version/fingerprint` через `SELECT … FOR UPDATE` и не выполняет UPDATE
    при равенстве; тест идемпотентности сверяет ревизию реестра до/после.
  - **I3 — опровергнутый allowlist давал `error`:** снимок не читается, зависимые
    проверки `skipped`, вердикт `failing`, freshness не перетирается.
  - **I4 — коды причин снимка схлопывались:** `snapshot_missing|snapshot_incomplete|
    snapshot_unavailable` из типа исключения; freshness остаётся `passing`.
  - **I5 — недоступный реестр прав:** `error/rights_unavailable`, не
    `table_not_allowlisted`.
  - **I6 — схема проб ≠ объявленная:** `error/schema_mismatch` до соединения
    (`world_schema` канала против `agent_data_sources.schema_name`).
  - **I7 — роль канала не проверялась:** `measure` сверяет `current_user` с
    `agent_ci_probe` до измерений (`error/probe_role_mismatch`).
  - **I8 — дубль политики `key_declared`:** агрегация сторон — в domain
    (`declared_keys_check`), composition только вызывает.
  - **I9 — пробелы тестов fail-closed:** новый герметичный
    `test_edge_ci_composition.py` (9 тестов: stale/incomplete/missing,
    права/схема/роль, exit-коды) + интеграционные C1/роль/идемпотентность.
  - **I10 — команда верификации feat-038:** путь unit-теста исправлен
    (`test_edge_ci_policy.py`) — в коммите закрытия.
  - **Minor:** коды причин импортируются из domain (не литералы), недостижимый
    `raise` и дубль `estimated_*` удалены, семантика `sqlstate`/`probed_at` —
    в ADR-013 R5/R6, `AGENT_CI_PASSWORD` — явно обязателен для профилей
    инфраструктуры (комментарий compose), строгость `n:m`-сирот — ADR-013 R8.
  - **Канон:** ADR-006 v1.16, ADR-013 v1.11, arch-package v1.21, quality-document.
- Отклонения от плана:
  - **`skipped`-статус проверки** (сверх `passing|failing|error`): статическое
    опровержение (оператор/колонки/allowlist) делает пробы неприменимыми — иначе
    вердикт `operator != '='` был бы `error`, а Task 2 self-check требует `failing`.
    `skipped` не двигает вердикт; зафиксировано в ADR-013 §4a.9/R7.
  - **`reltuples` — оценка, не условие запуска:** R8 canon-check предполагал
    `error` при неизвестной статистике; реализация решает размер bounded-count'
    (`LIMIT cap+1`, точный COUNT для таблиц ≤ предела), поэтому свежая БД без
    `ANALYZE` не блокирует гейт, а «непроверенное не бывает passing» сохранено.
  - **`agent_ci_dsn` вне строгого валидатора плоскости Settings:** плоскость канала
    проб сверяет `composition/edge_ci` при сборке гейта — иначе `.env` разработчика
    протекал в герметичные Settings-тесты (канал нужен одному потребителю).
  - **`--fk-candidates` не реализован** (W8 canon-check): вынесен в BL-105 — объём
    сессии 2,0 номинала, приёмка S83 от режима не зависит.
  - **Имя unit-теста** `test_edge_ci_policy.py` (план: `test_edge_ci_gate.py`) —
    коллизия basename с integration-файлом при сборе pytest; `feature_list` обновлён.
  - **`make edge-ci-gate` при `failing` возвращает 2 (семантика make), не 1:**
    CLI-контракт 0/1/2 проверяется запуском `python -m apps.edge_ci_gate`.
- Перенесено в другие сессии:
  - **S84** — 3.2–3.3: активация `draft → active` только по passing-отчёту под
    `registry_writer` (у роли нет `SELECT` — механизм решает ARCH-GATE: SECURITY
    DEFINER vs узкий грант), DB-защита активации `ctrl_0007`, финальные пороги
    cost-guard и замеры нагрузки проб.
  - **S85** — 3.4: тесты-матрица, канон-закрытие (ADR-006 «гейт реализован», ADR-005 §4,
    c4/as-is, onboarding §2/§5, runbook, алерты), закрытие BL-026/BL-050(c) и feat-038
    через `make verify-feature`.
  - **BL-105** — `--fk-candidates` (evidence/ранжирование очереди FK-кандидатов)
    в `solution/backlog/BL-105-fk-candidates-evidence.md`.
