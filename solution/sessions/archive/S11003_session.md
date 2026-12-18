# S11003 — Ингест схемы и контроль актуальности

Этап: целевая линия, батч 1 — split-минимум (ветка батча `harness/split-minimum` от `milestone/target-arch`) | Владелец: агент | Зависимости: S11002 | Оценка: 1.5 | Статус: ✅ 2026-12-18
Фичи: — (батч 1 целевой линии; фича feat-101+ заводится при старте батча)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

После S11002 control-БД больше не содержит бизнес-таблиц. V5-код сейчас читает фактические колонки через `PgPermissionStore.columns_catalog` (`information_schema` по control DSN), а DDL/знания индексируются из V5-источников. Для минимального split-контура нужен **один текущий снимок бизнес-схемы в control-БД** и **fail-closed проверка актуальности** при запуске.

Скоуп:
1. **Снимок схемы в control-БД:** миграция control-истории (`src/migrations/control/versions/..._schema_snapshot.py`) создаёт таблицу `agent_schema_snapshot` (одна текущая запись на источник; `source_key` PK, `schema_name`, `revision_hash`, `columns jsonb`, `ddl text`, `taken_at timestamptz`). Никакой истории снимков, reconciliation-классов, suppressions, FK-кандидатов, мультиисточников, event-matrix — только текущий снимок.
2. **Ингест:** CLI `src/apps/ingest_schema.py` (цель `make ingest-schema`) подключается к business через `AGENT_RO_DSN` (read-only), читает `information_schema.columns` по `public` (таблицы/колонки/типы/nullable/порядок), считает детерминированный `revision_hash` (sha256 канонизированного среза), формирует `ddl`/`columns` JSONB и делает upsert текущей записи в control-БД через `POSTGRES_DSN`; печатает краткую сводку без DSN/паролей. Ошибка бизнес-БД — ненулевой exit с понятным сообщением.
3. **Актуализация схемы:** реализовать адаптер ревизии бизнес-схемы (порт `CatalogRevision` / отдельный минимальный adapter — переиспользовать существующий порт, если он подходит) и проверку перед запуском прогона (`composition`/`runtime`/CLI/`agent-api`): текущий fingerprint business-схемы сравнивается с `revision_hash` снимка. Совпал — fresh; не совпал или снимка нет — fail-closed терминальный отказ с понятным сообщением и командой `make ingest-schema`; business недоступна — отказ. Автопереиндексации/фонового демона и сложного state machine нет — восстановление повторным ingest.
4. **Адаптация потребителей схемы:** перевести `PgPermissionStore.columns_catalog` (и/или отдельный `ColumnsCatalog`-порт — минимальный шов, без `SourceCatalog`) на снимок вместо чтения бизнес-таблиц через control `information_schema`; перевести сборку DDL-документов/знаний (`composition/knowledge_docs.py`, `knowledge_sources.py`, `index_knowledge`) на снимок/DDL из control-БД так, чтобы `make index-knowledge` и `make sync-graph` работали в split-контуре. Граф остаётся производным; новые поля/таблицы под MVP-обвес не вводить.
5. **Тесты:** unit — fingerprint детерминирован, upsert идемпотентен, stale/fresh/unavailable пути, формат DDL/columns; integration (живая split-инфра) — миграции → ingest → снимок в control; `columns_catalog` отдаёт колонки из снимка; изменение business-схемы → `stale` fail-closed → повторный ingest → fresh; прежний запрос/валидация с колонками работают.

Сознательно НЕ делается:
- полный `SourceCatalog`/reconciliation/история/снимок-DDL-fidelity/edge CI/мультиисточники (ADR-014 §4.6.1);
- фоновый демон/автообновление по таймеру, PII-маскирование сверх текущих правил, изменение ReAct/FSM;
- `single`-топология и legacy stamp-логика.

### Правила для исполнителя

1. Ветка батча `harness/split-minimum`; `milestone/v5` и `milestone/mvp` не изменять. Из MVP можно смотреть только идею one-current-snapshot; не копировать `SourceCatalog`/`source_reconciliation`/`snapshot_columns_catalog` целиком.
2. Вся работа с бизнес-схемой — только через `AGENT_RO_DSN` (или явную read-only роль); запись снимка — только в control-БД через `POSTGRES_DSN` (сервисный DSN), DSN/пароли не логировать.
3. `revision_hash` — детерминированный: сортировка таблиц/колонок, нормализация имён; не включать `taken_at`/порядок запроса; одинаковый срез → одинаковый хеш.
4. Fail-closed: отсутствие снимка/бизнес-БД/расхождение — отказ с понятным сообщением и командой восстановления; нельзя молча продолжать на устаревшей схеме.
5. Не ломать существующие публичные контракты `PermissionStore`/`VectorStore`/`SchemaGraphStore` без необходимости; если порт расширяется — правка порта и тестов в одном коммите.
6. Секреты и тестовые фикстуры — по правилам S00; integration-тесты без инфры скипаются с понятной причиной.

## Rulings ARCH-GATE (2026-12-18, canon-check architect: needs-decision)

1. **Форма снимка (R1).** Новая миграция control-истории `src/migrations/control/versions/20261218_0002_schema_snapshot.py` (`ctrl_0002_schema_snapshot`, down `ctrl_0001_baseline`), baseline не правится. Таблица `agent_schema_snapshot` (`source_key text PK`, `schema_name`, `revision_hash`, `columns jsonb NOT NULL`, `ddl text NOT NULL`, `taken_at timestamptz NOT NULL DEFAULT now()`). `source_key` = `agent_data_sources.ds_id` (`'pg'`), `schema_name='public'`. `columns` = `{"tables":[{"table","columns":[{"name","type","nullable","position","description"}]}]}` с сортировкой `(table, position)`. `ddl` — детерминированный рендер из `columns` без FK/`REFERENCES`. Upsert: `ON CONFLICT (source_key) DO UPDATE … WHERE revision_hash IS DISTINCT FROM EXCLUDED.revision_hash`. Ingest падает, если таблица `agent_data_sources` отсутствует в срезе. Гранты: только `GRANT SELECT ON agent_schema_snapshot TO agent_planner`; запись — сервисный `POSTGRES_DSN`; прочим ролям ничего.
2. **Ревизия/порт (R2).** Переиспользовать `CatalogRevision`; новый адаптер `PgCatalogRevision(agent_ro_dsn)` в `infrastructure/persistence/pg_catalog_revision.py`. Живой срез — `information_schema.columns WHERE table_schema='public'` под `AGENT_RO_DSN` (тот же срез в ingest и пробе; отзыв GRANT у `agent_ro` меняет срез → stale). Хэш: чистая функция в `domain/schema_fingerprint.py` (infrastructure не импортирует application.services): кортежи `(table, position, column, type, nullable)`, сортировка `(table, position)`, имена `strip().lower()`, `type` — `format_type(atttypid, atttypmod)`, `json.dumps(..., separators=(",",":"), ensure_ascii=True)` → sha256 hex; `taken_at`/комментарии/FK/PK не входят. 0 строк/недоступная БД → `RightsUnavailableError`; нет строки снимка — `schema_snapshot_missing`. Новый порт `application/ports/schema_snapshot.py`: `current() -> SchemaSnapshot | None`, `upsert(...)`; адаптер `PgSchemaSnapshotStore` (чтение — planner DSN, запись — сервисный).
3. **Точка проверки (R3).** Обёртка `composition/schema_freshness_runner.py`: цепочка `FSM → SchemaFreshnessRunner → GraphSyncRunner → TraceFinalizerRunner` (финализатор снаружи). Fresh → `runner.run`; иначе терминал `outcome="fail"`, `error.class` = `schema_stale` | `schema_snapshot_missing` | `schema_source_unavailable`, `error.message` содержит `make ingest-schema`; хэши и сырая ошибка — только в событии `schema.freshness` (константа в `application/ports/tracer.py`, строка в `docs/observability.md`). `resume()` проверку не повторяет; кэша нет — проба на каждый `run`. Контракт 1 (15 узлов/9 исходов) и `/readyz` не меняются; CLI/API/frontend/eval_run покрыты через `answer_question`; `container.fsm_runner` остаётся сырым (прецедент GraphSyncRunner). `apps/ingest_schema.py` зовёт только composition-функцию `composition/schema_ingest.py`; адаптеры соединяются на вызов; инъекции `build_container(schema_snapshot_store=..., catalog_revision=...)`.
4. **Потребители (R4).** `PgPermissionStore.columns_catalog` остаётся в том же порту/planner DSN; SQL читает `columns` снимка вместо `information_schema`; фильтр/`lower` и отсутствие таблицы в снимке (=нет в результате) сохраняются. `ddl_documents(snapshot, *, model_version, business_tables)` — чистая функция снимка; контракты `knowledge_sources.py` (док на таблицу каталога, `referenced_tables=[table]`, `source_ref=ddl:<table>`, без `REFERENCES`, отсутствующая таблица → `ValueError`) сохраняются; `_BUSINESS_BASELINE` из `knowledge_docs.py` удаляется. Остальные сборщики/`business_tables_from_catalog` без изменений.
5. **sync-graph (R5).** Связка с freshness не нужна (читает реестр control под planner DSN, пишет Neo4j; business-DSN не касается); только факт-прогон на split-инфре.
6. **Провижининг тестов (R6).** Session-scoped fixture в `src/tests/conftest.py` с in-process ingest через composition-функцию (не сабпроцесс); 15 `xfail(strict)`-меток снимаются тем же коммитом, что перевод потребителей; CI менять не нужно.
7. **Осознанные отклонения (R7).** (а) DDL-fidelity: `COMMENT ON`/описания колонок в снимок не переносятся (вне скоупа — «снимок-DDL-fidelity»), потеря комментариев DDL-доков принимается осознанно + регрессионный тест сборки DDL из снимка + BL о возврате описаний; (b) ingest обновляет только снимок, не знания/граф — цепочка `make ingest-schema` → `make index-knowledge`/`make sync-graph` остаётся ручной; факт-строка в ADR-014 §4.6.1(6), остаточный риск — в BL. Docs-синк тем же коммитом: ER v1.17, S00 контракт 4 + строка «Правки», security §2.1/2.2, ARCHITECTURE (порт-лист), observability (событие), c4-l2/c4-l3, RISKS, ADR-013 §4.3(3) факт, ADR-014 §4.6.1(6), `DECISIONS.md`. Вне скоупа: FK/PK в снимке/хэше, счётчик `settings_version` для снимка, `has_*_privilege`, TTL-кэш, freshness в `/readyz`, SourceCatalog/история/мультиисточник; отдельный `ColumnsCatalog`-порт не заводить.
8. **Уточнение R8 (ревью S11003, Important-3).** `description` из `col_description` (`COMMENT ON`) переносится в `columns`/`ddl` и входит в `revision_hash` (иначе comment-only дрейф не обновлял бы снимок из-за `WHERE revision_hash IS DISTINCT FROM`); не переносятся только inline-комментарии `--` миграционного файла, которых нет в БД (BL-101).

## Предусловия

- [x] S11002 закрыта: `test -f solution/sessions/archive/S11002_session.md` → exit 0
- [x] `make check` зелёный; рабочая ветка содержит S11001–S11002 (две истории Alembic, роли/рунды)
- [x] `docker compose ps` → control и business PostgreSQL healthy (для integration-самопроверки)
- [x] Сессия СТАРТУЕТ: статус в шапке → «◐ в работе», ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A)

## Задачи

### Task 1: Control-миграция снимка и модель снимка

Добавить миграцию control-истории `agent_schema_snapshot` (PK `source_key`, `schema_name`, `revision_hash`, `columns jsonb`, `ddl text`, `taken_at`), минимальный порт/адаптер хранилища снимка (чтение текущего, upsert); права — только сервис/владелец control, `agent_ro`/`agent_planner` на запись не нужны. Unit-тесты на upsert/чтение/пустой снимок.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_schema_snapshot.py   # passed
make infra-up && make infra-migrate   # control-миграция применена
```

### Task 2: CLI ingest и команда `make ingest-schema`

Реализовать `src/apps/ingest_schema.py`: интроспекция business `information_schema.columns` под `AGENT_RO_DSN`, детерминированный `revision_hash`, генерация `ddl`/`columns` JSONB, upsert в control-БД; добавить цель `ingest-schema` в `Makefile`; вывод — что обновлено и хеш, без секретов. Ошибки подключения/пустой схемы — fail-fast.

**✅ Самопроверка:**

```bash
make ingest-schema   # exit 0, печатает revision_hash и число таблиц/колонок
uv run pytest -q src/tests/unit/test_schema_ingest.py src/tests/integration/test_schema_ingest_db.py   # passed (integration — при инфре)
```

### Task 3: Freshness-проверка и перевод потребителей на снимок

Реализовать минимальный адаптер текущей ревизии business-схемы (порт `CatalogRevision`/совместимый) и проверку перед запуском: fresh → работаем; stale/нет снимка/бизнес недоступна → fail-closed отказ с сообщением и подсказкой `make ingest-schema`. Перевести `PgPermissionStore.columns_catalog` и сборку DDL/знаний на снимок (control-БД), сохранив текущие контракты и поведение валидатора; проверить `make index-knowledge`/`make sync-graph` на split-инфре. Интеграционный сценарий: изменить business-схему → stale → отказ → `make ingest-schema` → fresh.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_schema_freshness.py src/tests/integration/test_schema_ingest_db.py   # passed (или skipped без инфры)
make check   # EXIT=0
```

## Критерии приёмки

- [x] В control-БД есть один текущий снимок business-схемы (`revision_hash`, `columns`, `ddl`, `taken_at`); `make ingest-schema` идемпотентен и детерминирован по хешу.
- [x] Проверка актуальности fail-closed: совпадение — fresh; расхождение/нет снимка/недоступность — понятный терминальный отказ с командой восстановления; автопереиндексации и фоновых демонов нет.
- [x] `columns_catalog` и DDL/знания работают от снимка в control-БД; `make index-knowledge` и `make sync-graph` работают в split-контуре.
- [x] Unit + split-integration тесты проходят; `make check` зелёный; в отчёте — evidence и явные skip (если Docker недоступен).

## Ловушки

1. **Интроспекция под agent_ro:** `information_schema.columns` показывает только таблицы, на которые у роли есть привилегия; гранты `agent_ro` из S11002 должны покрывать 7 таблиц. Если колонки пусты — проверить GRANT, а не расширять роль до владельца.
2. **Детерминизм хеша:** не включать `taken_at`/порядок строк/локализованные типы; сортировать `(table, ordinal_position, column)`; нормализовать `lower()`.
3. **Запись снимка — только control:** не пытаться писать в business под `agent_ro` (read-only/второй замок); ingest использует два соединения: read — business, write — control.
4. **`columns_catalog` больше не может читать control `information_schema`:** не возвращать бизнес-таблицы в control-БД ради тестов; источник — снимок.
5. **Stale-проверка на каждом прогоне:** не кешировать «навсегда» в процессе без ревизии; проверка должна быть дешёвой (один запрос fingerprint) и fail-closed, но не блокировать запуск при недоступной бизнес-БД молчаливым продолжением.
6. **Не тащить MVP-обвес:** `reconcile-source-catalog`, `source_freshness` event-matrix, `edge_ci_gate`, `source_suppressions`, `fk_candidates` — вне минимального контура.
7. **DDL/знания:** не хардкодить 7 таблиц в новом коде; источник — снимок/`agent_data_sources`, иначе новая таблица не появится без правки кода.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision → rulings 1–7 зафиксированы в «Rulings ARCH-GATE» (снимок/гранты, CatalogRevision+доменный fingerprint, SchemaFreshnessRunner перед GraphSyncRunner, перевод columns_catalog/DDL, sync-graph без связки, conftest-провижининг + снятие 15 xfail, docs-синк/осознанные отклонения/BL); canon-check architect 2026-12-18
- REVIEW-GATE: ✅ With fixes — code-reviewer по диапазону df25c0d..964e0cf: Critical нет; Important I-1..I-4 и Minor закрыты коммитом e8414bb (регрессионные тесты fingerprint на замену полей `type`/`nullable`/`name`/`description`, реальная проверка нормализации вместо тавтологии, `description` из `col_description` включён в `revision_hash` и comment-only дрейф покрыт integration-тестом, D-061 закоммичен в e8414bb; общий `shorten_error_message`, переименован тест снимка, повреждённый JSONB снимка → `RightsUnavailableError`); после фиксов `make check` зелёный (infra up: 1566 passed / 16 skipped; infra down: 1431 passed / 151 skipped)

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Task 1–3, коммит `964e0cf`: control-миграция `ctrl_0002_schema_snapshot` (`agent_schema_snapshot`, `GRANT SELECT` только `agent_planner`); `domain/schema_fingerprint.py` (канонический срез, sha256, `columns_document`, `render_ddl`); порт `SchemaSnapshotStore` + `PgSchemaSnapshotStore` (чтение planner DSN, запись сервисный DSN) и `PgCatalogRevision` (живой срез business `information_schema.columns` под `AGENT_RO_DSN`); `composition/schema_ingest.py` + `apps/ingest_schema.py` + `make ingest-schema`; `SchemaFreshnessRunner` в цепочке `answer_question` (`FSM → SchemaFreshnessRunner → GraphSyncRunner → TraceFinalizerRunner`), fail-closed `schema_stale`/`schema_snapshot_missing`/`schema_source_unavailable` с сообщением про `make ingest-schema`, событие `schema.freshness`; `PgPermissionStore.columns_catalog` и `ddl_documents`/`composition/knowledge_docs.py` переведены на снимок; сняты 15 `xfail(strict)`-меток, добавлен session-fixture `schema_snapshot_seeded`; новые unit/integration тесты (`test_schema_snapshot.py`, `test_schema_ingest.py`, `test_schema_freshness.py`, `test_schema_ingest_db.py`) + проверка цепочки в `test_container_wiring.py`; docs sync (ER v1.17, S00, security v2.9, ARCHITECTURE, observability v1.14, c4-l2 v2.10, c4-l3 v1.12, RISKS, ADR-005/013/014, AGENT-OPERATIONS, DECISIONS D-061) + BL-101/102.
  - Live (split-инфра): `make infra-up && make infra-migrate` → `ctrl_0002_schema_snapshot`; `make ingest-schema` → 7 таблиц / 31 колонка, `revision_hash=18a14e494b5d520febaa8f4b93872f1557e48a3bf0ff8783ac578dfab8e412c8`, повторный ingest — без изменений (`taken_at` сохранён); `make index-knowledge` → 324 документа (ddl 7, relationship 5, glossary 7, few_shot 5, noise 300); `make sync-graph` → 7 вершин / 5 рёбер, graph_version=26; интеграционный сценарий stale→ingest→fresh для `ADD COLUMN`, `COMMENT ON COLUMN` и `REVOKE SELECT` (с восстановлением в `finally`).
  - Verification: `make check` с поднятой инфрой → `1566 passed, 16 skipped, 1 warning` (EXIT=0); `make infra-down && make check` → `1431 passed, 151 skipped, 1 warning` (EXIT=0), guard-subagents self-test OK (89 assertions), ritual scripts self-test 38 passed.
  - Ревью S11003 (e8414bb): Important-1 — тесты дрейфа заменяют строку и ловят изменение каждого поля payload; Important-2 — тавтология заменена тестом нормализации имён/типов/описаний; Important-3 — `description` (`col_description`/`COMMENT ON`) включён в `revision_hash`, добавлен integration-тест comment-only дрейфа, R8 + ER/BL-101/D-061 синхронизированы; Important-4 — D-061 в e8414bb; Minor — общий `shorten_error_message` в 3 модулях, переименован `test_columns_catalog_table_missing_from_snapshot`, битый JSONB снимка в `columns_catalog` → `RightsUnavailableError` с unit-тестами.
- Отклонения от плана:
  - Осознанные отклонения R7: inline-комментарии `--` миграционного файла в БД не хранятся и в снимок не переносятся (BL-101; `COMMENT ON`/`col_description` после ревью R8 переносятся в `columns`/`ddl` и входят в хэш), `make ingest-schema` обновляет только снимок (знания/граф — вручную, BL-102); вне скоупа: FK/PK в снимке/хэше, `settings_version` для снимка, `has_*_privilege`, TTL-кэш, freshness в `/readyz`, отдельный `ColumnsCatalog`-порт, SourceCatalog/история/мультиисточник.
- Перенесено в другие сессии:
  - S11004+ (по плану target-архитектуры, батч 2): ReAct-контракт/Tool Gateway/бюджеты; `agent_schema_snapshot` — источник для `inspect_schema`/EntityResolver.
  - `solution/backlog/BL-101-schema-snapshot-ddl-comments.md` (возврат описаний колонок в снимок/DDL); `solution/backlog/BL-102-ingest-snapshot-knowledge-chain.md` (связать ingest с переиндексацией знаний/графа).
