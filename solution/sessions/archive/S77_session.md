# S77 — BL-067 2.1: DDL снимка каталога источника и ER

Этап: V6 (выпускная) — волна 2 BL-067, продолжает feat-037 | Владелец: агент | Зависимости: S76 | Оценка: 1.5 | Статус: ✅ 2026-12-07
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

- [x] S76 закрыта: `grep -c '^| S76 |.*✅' solution/sessions.md` → `1`
- [x] `make check` зелёный (baseline репозитория) — 2026-12-07: 1544 passed / 2 skipped, contracts 10/0, guard 89, ritual 38
- [x] Зависимости feat-037 в `passing`: `feat-036`, `feat-005`, `feat-006`, `feat-009`, `feat-032` (сверка `feature_list.json`)
- [x] `make infra-up && make infra-migrate` — стенд на обеих histories; `alembic_version_control = ctrl_0002_registry_connections` (проверено 2026-12-07: control `ctrl_0002_registry_connections`, business `biz_0001_baseline`, повторный migrate — no-op)
- [x] Сессия СТАРТУЕТ: статус шапки → «◐ в работе», ARCH-GATE резолвлен ДО кода

## Задачи

### Task 1: Control-миграция `ctrl_0003` — снимок каталога источника

Новая ревизия `src/migrations/control/versions/20261207_0003_source_catalog_snapshot.py`
(`down_revision = "ctrl_0002_registry_connections"`). Состав (с учётом рулингов ARCH-GATE S77 —
раздел «Рулинги ARCH-GATE S77»; в частности, R2 заменяет отдельную таблицу указателя на
`is_current`, V1 — partial unique вместо UNIQUE по `revision`, V2 — composite FK с CASCADE):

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

- [x] Новая control-ревизия применяется на fresh- и существующем томе (`stamp`-путь S73 не сломан); повторный `make infra-migrate` — no-op
- [x] Снимок/описания/указатель созданы; `agent_planner` имеет только SELECT, запись — сервисная роль
- [x] Кураторские описания не привязаны к `snapshot_id` и не затираются будущим ingest
- [x] ER v1.17 и ADR-013 §4a.3 синхронны DDL; `hw-06/**` и `milestone/v5` не изменены
- [x] `make check` зелёный; feat-037 остаётся `active`, продолжение записано в `progress.md`
- [x] Отчёт сессии, REVIEW-GATE, clean-state allowlist (`bash scripts/clean-state-check.sh . feat-037`) заполнены — clean-state исполняется в `make close-session`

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

- ARCH-GATE: ✅ needs-decision → рулинги R1–R6 и поправки V1–V4 приняты и записаны (canon-check S77 по плану сессии; вердикт получен ролью canon-check на general-purpose — штатный architect-провайдер GLM-5.4/zai недоступен; см. «Рулинги ARCH-GATE S77»)
- REVIEW-GATE: ✅ Yes (scoped после фикс-волны: 0C/1I/4M → Important закрыт, Minor — 3 закрыты, остаток BL-098) + ee1e6f8..8068f2d

### Рулинги ARCH-GATE S77 (canon-check, до кода)

- **R1 (плоскость/имена):** control-история `ctrl_0003`, объекты `agent_source_*`; в
  `agent_data_sources` не вносить, `agent_ro` не грантовать; связь с `agent_data_sources` —
  логическая (скоуп ingest = его строки `ds_id+schema_name`), не FK (ADR-013 §4a.1; research §9 2.1).
- **R2 (текущий/retention):** без отдельной таблицы — `is_current bool` + partial unique
  `(ds_id, schema_name) WHERE is_current` + CHECK `is_current → status='complete'`; хранить все
  снимки (append-only; S82 сравнивает дрейф с предыдущим), прунинг — не в V6.
- **R3 (описания):** два partial unique — корректно (NULL в PG не уникален; PK/UNIQUE для
  «описание таблицы» дал бы дубли); писатель — только куратор/сервисный DSN, ingest не пишет/не удаляет.
- **R4 (гранты):** planner — только SELECT на snapshots/tables/columns/descriptions; `constraints`
  planner не грантовать (нужны офлайн-докам/ревью S80/S82); запись — `POSTGRES_DSN` (прецедент W1 S06);
  downgrade — REVOKE (security §2.1/§2.2).
- **R5 (DDL):** типы приемлемы; обязательны CHECK на `status`, `p|u|f|c`, referential actions;
  `text[]` сохраняют порядок ключа (задокументировать, валидировать membership в ingest);
  `revision` — fingerprint `CatalogRevision` с пином режима видимости (ADR-013 §4.3).
- **R6 (синхронно, R10):** ER v1.17 (объекты, plane=control, логическая связь с `agent_data_sources`,
  строка ревизий), ADR-013 §4a.3 (R1–R5), **security §2.1** (перечень каналов чтения planner
  меняется грантами уже сейчас).
- **V1 (fix):** `UNIQUE (ds_id,schema_name,revision)` при retention-all блокирует перезапуск после
  `incomplete|error` → partial unique `WHERE status='complete'`; failed-строки сохраняются для диагностики.
- **V2 (fix):** объявить composite FK `(snapshot_id[,table_name])` ON DELETE CASCADE от
  snapshot→tables→columns/constraints, иначе ER v1.17 ≠ DDL (orphan-строки).
- **V3 (fix):** «`agent_data_sources` → снимок» как FK невозможен (у реестра нет ключа
  `(ds_id,schema_name)`) → в ER — логическая связь; новую source-таблицу в S77 не вводить.
- **V4 (fix):** гарантия «снимок вне мира агента» формулируется как «нет гранта + нет в
  `agent_permissions`», а не «`agent_`-префикс» (валидатор держит allowlist схем + permissions).
- **Имена S78–S82 заморожены:** `agent_source_fk_candidates`, `agent_source_descriptions`;
  S77 FK-очередь не создаёт.

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1** — control-ревизия `ctrl_0003_source_snapshot`
    (`src/migrations/control/versions/20261207_0003_source_catalog_snapshot.py`):
    `agent_source_snapshots` (`revision`, `status`, `reconciliation jsonb`, `is_current`
    + partial unique + CHECK «текущий только complete», partial unique ревизии для
    `complete` — V1), `agent_source_tables`/`_columns`/`_constraints` (composite FK
    `(snapshot_id[, table_name])` ON DELETE CASCADE — V2; CHECK типов `p|u|f|c` и
    referential actions; `text[]` ключей с сохранением порядка), кураторские
    `agent_source_descriptions` (без `snapshot_id`, два partial unique — R3), индексы
    чтения, гранты planner (SELECT кроме `constraints` — R4), COMMENT ON, обратимый
    downgrade. Live: control `ctrl_0002 → ctrl_0003`, повторный `make infra-migrate` —
    no-op; `downgrade -1` → таблиц нет → `upgrade head` — применено.
  - **Task 2** — ER v1.17 (объекты снимка, plane=control, логические связи с
    `agent_data_sources`, строка ревизий), ADR-013 §4a.3 (рулинги R1–R5/V1–V2),
    security v2.9 §2.1 (канал чтения planner).
  - Тесты: +6 integration в `test_infra_schema.py` (состав/гранты, резервные колонки,
    уникальность текущего и ревизии, контракт CHECK, каскад удаления, частичные
    unique описаний); `AGENT_TABLES` расширен до 14 control-таблиц.
  - Ревью `code-reviewer` (BASE `ee1e6f8`, HEAD `189bc26`; фиксы — `8068f2d`): **With fixes 0C/1I/4M**.
    Important — `ck_..._fk_refs` допускал FK без `referenced_columns` (вход
    очереди 2.4/S79) и actions у не-FK не запрещались; нет негативных CHECK-проб R5.
    Fix — новая ревизия `ctrl_0004_source_fk_check` (применённая `ctrl_0003` не
    правится, D-028): одна `ck_agent_source_constraints_fk_shape` (FK — все FK-поля
    NOT NULL, не-FK — NULL) + 7 негативных CHECK-проб (status/revision/схема/ordinal/
    тип/FK-поля/actions) и проба состава (`reconciliation` jsonb, `taken_at` DEFAULT).
    Minor: гранты проверяются по 5 таблицам × 4 привилегиям, `agent_ro` — через
    `information_schema.role_table_grants` (работает в split без роли); индексы
    версий (`docs/adr/README.md` v1.4, `docs/arch-package.md` v1.16). Остаток
    (именованные константы в иммутабельной `ctrl_0003`) → BL-098.
  - Evidence: `make check` EXIT=0 — 1550 passed / 2 skipped, contracts 10/0,
    guard 89, ritual 38; `make check-topologies` EXIT=0 — single 84 passed + 1 skipped,
    split 85 passed; `pytest src/tests/integration/test_infra_schema.py -q` —
    24 passed / 1 skipped; `ctrl_0004` downgrade/upgrade проверен.
- Отклонения от плана:
  - `revision` сокращён до `ctrl_0003_source_snapshot`: `alembic_version.version_num`
    — varchar(32), первый прогон упал `StringDataRightTruncation`; имя файла — по плану.
  - Важная находка ревью закрыта **новой** ревизией `ctrl_0004_source_fk_check`, а не
    правкой применённой `ctrl_0003` (D-028 — любая правка новой ревизией).
  - текущий указатель — `is_current` + partial unique (рулинг R2; план допускал
    эквивалент с частичным индексом); уникальность ревизии — partial по статусу (V1).
  - `agent_source_constraints` не грантована planner (R4) — уточнение к тексту задачи.
  - в split-тесте грантов `agent_ro` проверяется через `role_table_grants` — на
    control-кластере роли нет, прямой `has_table_privilege` бросил бы ошибку.
- Перенесено в другие сессии:
  - нет; S78 (2.2: интроспекция со скоупом и GRANT-дрейф) — следующая, имена
    `agent_source_fk_candidates` (S79) и `agent_source_descriptions` заморожены.
