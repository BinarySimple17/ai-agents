# S11003 — Ингест схемы и контроль актуальности

Этап: целевая линия, батч 1 — split-минимум (ветка батча `harness/split-minimum` от `milestone/target-arch`) | Владелец: агент | Зависимости: S11002 | Оценка: 1.5 | Статус: [ ] не начата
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

## Предусловия

- [ ] S11002 закрыта: `test -f solution/sessions/archive/S11002_session.md` → exit 0
- [ ] `make check` зелёный; рабочая ветка содержит S11001–S11002 (две истории Alembic, роли/рунды)
- [ ] `docker compose ps` → control и business PostgreSQL healthy (для integration-самопроверки)
- [ ] Сессия СТАРТУЕТ: статус в шапке → «◐ в работе», ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A)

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

- [ ] В control-БД есть один текущий снимок business-схемы (`revision_hash`, `columns`, `ddl`, `taken_at`); `make ingest-schema` идемпотентен и детерминирован по хешу.
- [ ] Проверка актуальности fail-closed: совпадение — fresh; расхождение/нет снимка/недоступность — понятный терминальный отказ с командой восстановления; автопереиндексации и фоновых демонов нет.
- [ ] `columns_catalog` и DDL/знания работают от снимка в control-БД; `make index-knowledge` и `make sync-graph` работают в split-контуре.
- [ ] Unit + split-integration тесты проходят; `make check` зелёный; в отчёте — evidence и явные skip (если Docker недоступен).

## Ловушки

1. **Интроспекция под agent_ro:** `information_schema.columns` показывает только таблицы, на которые у роли есть привилегия; гранты `agent_ro` из S11002 должны покрывать 7 таблиц. Если колонки пусты — проверить GRANT, а не расширять роль до владельца.
2. **Детерминизм хеша:** не включать `taken_at`/порядок строк/локализованные типы; сортировать `(table, ordinal_position, column)`; нормализовать `lower()`.
3. **Запись снимка — только control:** не пытаться писать в business под `agent_ro` (read-only/второй замок); ingest использует два соединения: read — business, write — control.
4. **`columns_catalog` больше не может читать control `information_schema`:** не возвращать бизнес-таблицы в control-БД ради тестов; источник — снимок.
5. **Stale-проверка на каждом прогоне:** не кешировать «навсегда» в процессе без ревизии; проверка должна быть дешёвой (один запрос fingerprint) и fail-closed, но не блокировать запуск при недоступной бизнес-БД молчаливым продолжением.
6. **Не тащить MVP-обвес:** `reconcile-source-catalog`, `source_freshness` event-matrix, `edge_ci_gate`, `source_suppressions`, `fk_candidates` — вне минимального контура.
7. **DDL/знания:** не хардкодить 7 таблиц в новом коде; источник — снимок/`agent_data_sources`, иначе новая таблица не появится без правки кода.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ <verdict: compliant | violations | needs-decision> + <план/файл> | N/A — <причина>]
- REVIEW-GATE: [✅ <Ready to merge? вердикт> + <BASE7>..<HEAD7> | N/A — <причина>]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - [Task: что реально сделано, коммиты, число тестов/ассертов, live-прогон]
- Отклонения от плана:
  - [что сделали не так, как в задаче, и почему; каждое отклонение — осознанное]
- Перенесено в другие сессии:
  - [ID сессии — что перенесено и почему; если в беклог — BL-99NNN-файл в solution/backlog/]
