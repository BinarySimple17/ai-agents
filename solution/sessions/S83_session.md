# S83 — BL-067 3.1: gate runner и пробы данных через источник

Этап: V6 (выпускная) — волна 3 BL-067, продолжает feat-038 | Владелец: агент | Зависимости: S82 | Оценка: 2.0 | Статус: [ ] не начата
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

- [ ] S82 закрыта: `grep -c '^| S82 |.*✅' solution/sessions.md` → `1`
- [ ] `make check` зелёный; `make check-topologies` зелёный (обе топологии)
- [ ] feat-037 `passing`; feat-038 переведена в `state: active` на старте (не перед закрытием)
- [ ] Снимок строится: `make ingest-source-catalog` → exit 0; статус снимка `complete`
- [ ] `make reconcile-source-catalog` не показывает блокирующих классов (или они явно объяснены)
- [ ] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода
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
uv run pytest src/tests/unit/test_edge_ci_gate.py -q      # exit 0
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

- [ ] Gate runner собирает отчёт по `draft`-рёбрам: статические факты — из снимка, данные — с источника
- [ ] Проверки покрывают: существование колонок/типы, уникальность/сироты, fan-out против `cardinality`, `join_operator='='`, value-overlap + join-probe
- [ ] Пробы read-only, только allowlist, только ключевые колонки ребра; PII-значения не читаются и не попадают в отчёт/события
- [ ] Недоступный источник/сбой/устаревший снимок → `verdict=error`, fail-closed; exit-код ненулевой
- [ ] Статус ребра в сессии не меняется; `ci_report` записан; повторный прогон идемпотентен
- [ ] Юнит+интеграционные тесты зелёные; `make check-topologies` не сломан
- [ ] feat-038 остаётся `active` с allowlist (`bash scripts/clean-state-check.sh . feat-038`); продолжение зафиксировано в `progress.md`
- [ ] `hw-06/**` и `milestone/v5` не изменены; репозиторий restartable (`./init.sh`)

## Ловушки

1. **`draft`-рёбер в сидах нет** — не мутируйте production-сиды; создавайте `draft` в фикстуре/транзакции теста (INSERT + откат) либо отдельной тестовой вставкой под сервисным DSN.
2. **`COUNT(DISTINCT)` на большой таблице** — это полный скан; cost-guard (оценка `reltuples` до запроса) обязателен уже в S83, иначе гейт сам станет DoS источника.
3. **Случайная выборка ломает детерминизм вердикта** — фиксируйте порядок/границы выборки, иначе повторный прогон даёт другой отчёт и «мигающий» гейт.
4. **PII в отчёте** — не сохраняйте примеры значений/sample-строки и не логируйте SQL с литералами; только доли, счётчики, имена колонок.
5. **Split-топология** — на источнике нужен data-DSN (`AGENT_RO_DSN`), не control; проба через control-PG в split «сработает» на демо и соврёт на внешней БД.
6. **Забытая активация фичи** — feat-038 в первый же день `active`, иначе `make verify-feature` в S85 упрётся в состояния.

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
