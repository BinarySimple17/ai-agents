# S77 — BL-067 2.1: DDL снимка каталога источника и ER

Этап: V6 (выпускная) — волна 2 BL-067, продолжает feat-037 | Владелец: агент | Зависимости: S76 | Оценка: 1.5 | Статус: [ ] не начата
Фичи: feat-037 — BL-067 волна 2: SourceCatalog — снимок схемы, ingest, FK-кандидаты, DDL-доки и каталог из снимка; их dependencies уже в passing
Роль по фиче: продолжает feat-037 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Исполнитель — ИИ-агент. Волны 0+1 закрыты (S70–S76, `feat-036` passing): в control plane есть
две истории Alembic, реестр подключений (`agent_data_sources.conn_ref`/`schema_name`),
split-стенд и capability-check. Начинается волна 2 — `SourceCatalog`: снимок метаданных
источника в control plane вместо live-интроспекции на каждом запросе.

Эта сессия — **только DDL снимка в control plane и ER**. Код интроспекции, ingest, DDL-доков,
каталога, кэша и reconciliation — S78–S82; здесь их не писать.

**Сознательно НЕ делается:** команда ingest (S79), SQL интроспекции (S78), замена
`knowledge_docs` (S80), `columns_catalog`/A-lite/отзыв грантов (S81), reconciliation и
канон-суммирование (S82). Бизнес-данные и PII в снимок не попадают — только метаданные.

### Правила для исполнителя

1. Ветка — `feat-037-source-snapshot` от `feature/db-separate` (после S76); merge — в
   `feature/db-separate`; `milestone/v5`, `milestone/mvp` и `hw-*` не трогать (D-037/D-049).
2. Только **новая** control-ревизия (`ctrl_0003_*`, `down_revision = ctrl_0002_registry_connections`):
   применённые миграции не правятся (D-028); business-история не меняется.
3. Снимок — метаданные control plane (`agent_`-префикс, вне мира валидатора), не бизнес-данные:
   ни строк бизнес-таблиц, ни значений колонок, ни PII. Запись — сервисная роль; planner получает
   только SELECT.
4. ARCH-GATE до кода: canon-check по ADR-013 §4a.2/§5, ADR-011:79-84, ER, security §2.1.
   Решения, которые он обязан закрыть: плоскость и имена объектов, текущий указатель/retention,
   слой кураторских описаний (переживает ingest), гранты ролей. Rulings — в ADR-013 §4a.3 и ER
   тем же коммитом, что DDL (R10).
5. `feat-037` переводится `not_started → active` до первого код-коммита (состояния не перескакивают).

## Предусловия

- [ ] S76 закрыта: `grep -c '^| S76 |.*✅' solution/sessions.md` → `1`
- [ ] `make check` зелёный (baseline репозитория)
- [ ] Зависимости feat-037 в `passing`: `feat-036`, `feat-005`, `feat-006`, `feat-009`, `feat-032` (сверка `feature_list.json`)
- [ ] `make infra-up && make infra-migrate` — стенд на обеих histories; `alembic_version_control = ctrl_0002_registry_connections`
- [ ] Сессия СТАРТУЕТ: статус шапки → «◐ в работе», ARCH-GATE резолвлен ДО кода

## Задачи

### Task 1: Control-миграция `ctrl_0003` — снимок каталога источника

Новая ревизия `src/migrations/control/versions/20261207_0003_source_catalog_snapshot.py`
(`down_revision = "ctrl_0002_registry_connections"`). Состав (имена — предмет рулинга ARCH-GATE,
ниже — рабочий минимум):

- `agent_source_snapshots` — одна строка на ingest: `snapshot_id`, `ds_id`, `schema_name`,
  `revision` (fingerprint, непустой), `taken_at`, `status` (`complete|incomplete|error`),
  `reconciliation jsonb` (заполняется в S82, колонка резервируется сейчас), `UNIQUE (ds_id, schema_name, revision)`.
- `agent_source_tables` — `snapshot_id` FK, `table_name`, `comment`; PK `(snapshot_id, table_name)`.
- `agent_source_columns` — `snapshot_id` FK, `table_name`, `column_name`, `ordinal_position`,
  `data_type`, `is_nullable`, `column_default`, `comment`; PK `(snapshot_id, table_name, column_name)`.
- `agent_source_constraints` — `snapshot_id` FK, `table_name`, `constraint_name`, `constraint_type`
  (`p|u|f|c`), `columns text[]`, `referenced_table`, `referenced_columns text[]`, `on_delete`,
  `on_update`; PK `(snapshot_id, table_name, constraint_name)`. FK-строки — источник очереди 2.4.
- `agent_source_descriptions` — кураторский слой, **без** `snapshot_id` (переживает ingest):
  `ds_id`, `schema_name`, `table_name`, `column_name` (NULL — описание таблицы), `description`.
  Уникальность — два частичных индекса: `(ds_id, schema_name, table_name) WHERE column_name IS NULL`
  и `(ds_id, schema_name, table_name, column_name) WHERE column_name IS NOT NULL` (NULL в PK
  PostgreSQL не уникален — обычный PK здесь неверен). Куратор — единственный писатель; ingest не затирает.
- Текущий указатель: `agent_source_snapshot_current` (PK `(ds_id, schema_name)`, FK на
  `agent_source_snapshots`) либо эквивалент с частичным уникальным индексом — по рулингу ARCH-GATE.
  Читатели S80–S82 должны получать «текущий снимок» одним запросом.
- Индексы под чтение: `(snapshot_id, table_name)`, `(ds_id, schema_name, taken_at DESC)`.
- Гранты: `agent_planner` — только `SELECT` на снимок/описания/указатель; запись — сервисной
  роли (`POSTGRES_DSN`/аналог), как у офлайн-индексатора (ruling W1 S06).
- `COMMENT ON TABLE/COLUMN` — почему снимок, а не live-каталог; обратимая `downgrade`.

**✅ Самопроверка:**

```bash
make infra-migrate && make infra-migrate                       # no-op exit 0 на втором прогоне
uv run --env-file .env python -c "import os, psycopg; c=psycopg.connect(os.environ['POSTGRES_DSN']); print(sorted(r[0] for r in c.execute(\"select tablename from pg_tables where schemaname='public' and tablename like 'agent_source_%'\").fetchall()))"
uv run pytest src/tests/integration/test_infra_schema.py -q
make check
```

---

### Task 2: ER и канон-минимум

`docs/diagrams/er-data-model.md` — новая ревизия (v1.17): объекты снимка и кураторских описаний
с пометкой плоскости (`control`), связи `snapshot → tables → columns`, `snapshot → constraints`,
`agent_data_sources` → снимок (декларация → физика). ADR-013 §4a.3 — короткая запись принятых
рулингов S77 (имена, текущий указатель, retention, писатель описаний); без заявлений о
реализации ingest/каталога — это S79/S81. `hw-06/**` не трогать.

**✅ Самопроверка:**

```bash
grep -n "agent_source_snapshot\|v1.17" docs/diagrams/er-data-model.md
grep -n "4a.3" docs/adr/ADR-013-db-separation.md
make check
```

## Критерии приёмки

- [ ] Новая control-ревизия применяется на fresh- и существующем томе (`stamp`-путь S73 не сломан); повторный `make infra-migrate` — no-op
- [ ] Снимок/описания/указатель созданы; `agent_planner` имеет только SELECT, запись — сервисная роль
- [ ] Кураторские описания не привязаны к `snapshot_id` и не затираются будущим ingest
- [ ] ER v1.17 и ADR-013 §4a.3 синхронны DDL; `hw-06/**` и `milestone/v5` не изменены
- [ ] `make check` зелёный; feat-037 остаётся `active`, продолжение записано в `progress.md`
- [ ] Отчёт сессии, REVIEW-GATE, clean-state allowlist (`bash scripts/clean-state-check.sh . feat-037`) заполнены

## Ловушки

1. **Снимок ≠ мир агента.** `agent_`-префикс и отсутствие в `agent_data_sources` обязательны: иначе валидатор/ACL увидят метаданные как бизнес-таблицу.
2. **Не путать плоскости.** Снимок — control plane; в split он живёт на `5432`, а не на business-PG (5433). Проверка — `make infra-split-migrate`.
3. **Кураторские описания не в снимке.** Если положить их в `agent_source_*` с `snapshot_id`, ingest S79 либо потеряет их, либо начнёт перезаписывать кураторский текст.
4. **Текущий указатель — один на `(ds_id, schema_name)`.** Без частичного уникального индекса два «текущих» снимка дадут недетерминированное чтение в S80–S82.
5. **Retention.** Не удалять старые снимки в этой сессии; решение «хранить N или все» — рулинг ARCH-GATE, иначе S82 не сможет сравнить дрейф с предыдущим снимком.
6. **Комментарии колонок — не данные.** Даже `COMMENT ON` источника может содержать PII/имена чужих таблиц; это S78 (фильтр allowlist) и S80 (guard), но схема не должна поощрять хранение произвольного текста вне описаний.
7. **Применённую миграцию не править** (D-028): любая правка — новой ревизией.
8. **`make infra-migrate` на legacy-томе** идёт через `stamp`; новая ревизия должна примениться поверх baseline, а не требовать ручного `alembic upgrade`.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ <verdict: compliant | violations | needs-decision> + <план/файл> | N/A — <причина>]
- REVIEW-GATE: [✅ <Ready to merge? вердикт> + <BASE7>..<HEAD7> | N/A — <причина>]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - [Task: что реально сделано, коммиты, число тестов/ассертов, live-прогон]
- Отклонения от плана:
  - [что сделали не так, как в задаче, и почему; каждое отклонение — осознанное]
- Перенесено в другие сессии:
  - [ID сессии — что перенесено и почему; если в беклог — BL-NN-файл в solution/backlog/]
