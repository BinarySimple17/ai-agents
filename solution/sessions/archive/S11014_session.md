# S11014 — BL-101/102: комментарии DDL и цепочка ingest

Этап: целевая линия, follow-up батча 1 — закрытие BL-101/BL-102 (ветка `harness/split-minimum`) | Владелец: агент | Зависимости: S11003 | Оценка: 1.0 | Статус: ✅ 2026-12-18
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

S11003 закрыла минимальный split-контур: снимок схемы, `make ingest-schema` и freshness-проверку. По итогам оставлены два беклога:

- **BL-101 (P2):** inline-комментарии `-- …` из `src/migrations/business/versions/20261218_0001_business_baseline.py` не сохраняются PostgreSQL как метаданные; снимок `agent_schema_snapshot` строится из `information_schema`, поэтому DDL-доки теряют пояснения (`orders.campaign_id — вне кампаний`, `employees.salary — PII` и т.п.). `ingest` уже читает `col_description` и включает описания в `columns`/`ddl`/`revision_hash`; значит достаточно перенести комментарии в `COMMENT ON` новой business-ревизией.
- **BL-102 (P3):** `make ingest-schema` обновляет только снимок; знания/граф обновляются отдельными `make index-knowledge` (реальный эмбеддер) и `make sync-graph`. ADR-014 §4.6.1(6) обещает «одной командой»; втягивать эмбеддер в ingest/тесты нельзя.

Скоуп сессии — закрыть оба беклога по рекомендациям:
1. **BL-101 — комментарии как данные:** добавить аддитивную business-ревизию (`src/migrations/business/versions/20261218_0002_business_comments.py`, `down_revision = biz_0001_baseline`) с `COMMENT ON TABLE`/`COMMENT ON COLUMN` для 7 демо-таблиц и содержательных пояснений (колонки — из baseline `orders.campaign_id` и `employees.salary`; таблицы — из `docs/diagrams/er-data-model.md`, без идентификаторов чужих таблиц и внутренних dev-ссылок). Применённый baseline не редактировать (D-028). Ingest переносит и колоночные, и табличные комментарии (`obj_description`/`col_description`) в `columns`/`ddl`/`revision_hash`, а `ddl_documents` — в заголовок DDL-дока. Регрессия: изменение комментария (таблицы/колонки) меняет `revision_hash`; после `make ingest-schema` DDL в снимке/знаниях содержит пояснения.
2. **BL-102 — безопасная цепочка обновления:** не запускать реальный эмбеддер внутри `ingest-schema`. Добавить тонкую операторскую цель `make refresh-schema` (или эквивалент): последовательно `ingest-schema` → `index-knowledge` → `sync-graph` с явным статусом/понятной ошибкой шага; `make ingest-schema` при прямом вызове печатает подсказку о следующих командах. Цепочка не должна требоваться для unit/CI-тестов без эмбеддера; `make check` остаётся зелёным без реального шлюза.
3. **Канон/доки:** обновить формулировку ADR-014 §4.6.1(6) (и, если нужно, план/`scripts/README.md`/`README.md`): снимок обновляет `ingest-schema`, знания/граф — штатная цепочка `refresh-schema` (или явные команды); убрать противоречие «одной командой» vs фактический минимальный контур. Отметить закрытие BL-101 и BL-102 по правилам `solution/backlog/README.md` (статус/реестр/архив при закрытии сессии).

Сознательно НЕ делается:
- полная DDL-fidelity (парсинг исходников миграций, сохранение всех `--`-комментариев, FK/CHECK-рендер) и `SourceCatalog`-обвес;
- автоматический фоновый refresh/эмбеддер в ingest, зависимости unit-тестов от реального LLM/embedding-шлюза;
- изменение ReAct/FSM, схемы контрольных таблиц сверх необходимого, `single`-топология; `milestone/v5`/`milestone/mvp` не трогать;
- контроль свежести знаний/графа: freshness сверяет только снимок; штамп `revision_hash` на DDL-доках и сверка знаний — остаточный риск, revisit отдельно.

### Правила для исполнителя

1. Работать на ветке батча `harness/split-minimum` (продолжение после S11003); ветки `milestone/v5`/`milestone/mvp` не изменять.
2. Применённые миграции не редактировать: комментарии — новой business-ревизией; revision id/down_revision согласовать с текущей head business-истории.
3. `COMMENT ON` — идемпотентные SQL-операторы; миграция должна работать на чистой БД и на уже применённом baseline; downgrade — явный `COMMENT ON … IS NULL` на каждый оператор (не no-op).
4. Реальный эмбеддер/LLM не вызывать из `ingest-schema` и unit-тестов; `refresh-schema` — операторская цель, её шаги должны быть явно разделены и диагностируемы.
5. Секреты/DSN не печатать; `make check` и `guard-subagents.sh` зелёные; доки обновить в том же коммите/сессии, что и код.

## Rulings ARCH-GATE (2026-12-18, canon-check architect: needs-decision, R1–R12)

1. **Миграция и тексты (R1).** Файл `src/migrations/business/versions/20261218_0002_business_comments.py` (`biz_0002_comments`, down `biz_0001_baseline`), один файл в `versions/`. Колонки: `orders.campaign_id` («NULL — заказ вне кампаний») и `employees.salary` («PII-колонка: вне прав обычных ролей, кроме hr_viewer») из baseline `:58`/`:77`; таблицы — краткие описания из `docs/diagrams/er-data-model.md` (добавить формулировки в ER тем же коммитом). В текстах нет идентификаторов других таблиц (иначе ACL-guard роняет индексацию) и внутренних dev-ссылок (`ADR-006`, `er-data-model`).
2. **Downgrade и тесты (R2).** Явный `COMMENT ON … IS NULL` на каждый оператор; upgrade/downgrade обходят один маппинг `{(table, column|None): text}`, литералы — через `sql_string_literal`. В `test_split_migrations.py`: цикл `upgrade head → downgrade -1 → upgrade head`; после downgrade описания NULL и fingerprint равен докомментному (без комментариев).
3. **Срез и fingerprint (R3).** `obj_description(cls.oid, 'pg_class')` в тот же `_SLICE_SQL`; `SchemaColumn.table_description: str | None = None` (денормализация на строку); payload — 7-й элемент `(table, position, column, type, nullable, description, table_description)`. Смена hash у старых снимков → разовый `stale` до `make refresh-schema`; записать в отчёт как операторский шаг.
4. **Форма JSONB/DDL (R4).** `{"tables":[{"table": T, "description": str|null, "columns":[…]}]}`; DDL — строка `-- <описание>` перед `CREATE TABLE T (`, формат блока не менять.
5. **Знания (R5).** `ddl_documents` берёт табличное описание из `snapshot.columns` и ставит в заголовок `[таблица: T] <описание>`; regex, `referenced_tables=[table]`, `source_ref` не менять; guard ACL покрывает описание. Тесты `test_knowledge_sources.py`: описание в доке; описание с чужой таблицей → ValueError.
6. **Влияние на S11003 (R6).** Уточнить докстринги `schema_fingerprint.py`, порта `schema_snapshot.py`; синк ER, S00 (`:129` + «Правки»): R1 — table description; R2 — 7-й элемент; R8 — распространяется на таблицы.
7. **`refresh-schema` (R7).** `.NOTPARALLEL:`; `refresh-schema: ingest-schema index-knowledge sync-graph`; цель в `.PHONY`; без `$(MAKE)`, `&&`, `|| true`; make останавливается на первом упавшем пререквизите и печатает его имя. `make -n` показывает три шага; порядок обязателен ingest → index-knowledge, sync-graph третьим.
8. **Подсказка (R8).** В `src/apps/ingest_schema.py` после отчёта именованной константой (не в composition `IngestReport`); unit-тест `main()` с monkeypatch и capsys, без эмбеддера.
9. **Recovery command (R9).** `_RECOVERY_COMMAND` → `make refresh-schema`; единая константа для сообщений (composition и `columns_catalog`), обновить ассерты `test_schema_ingest_db.py` (stale/missing/columns_catalog), `test_schema_freshness.py`, `test_pg_permission_store.py`. `grep "make ingest-schema" src` вне тестов — только описания шага, не recovery-сообщения.
10. **ADR-014 (R10).** Править `:152` на месте как ревизию ADR с версией/датой в шапке: «одной командой» = `make refresh-schema`; ingest один — только когда знания/граф не затронуты; остаточный риск — freshness сверяет только снимок; `:151` согласовать с R9.
11. **Доки тем же коммитом (R11).** `docs/AGENT-OPERATIONS.md` (`:33`, `:38`), `docs/security.md` (`:172–175`), `docs/diagrams/c4-l2-container.md` (`:3`, `:179`, `:181`), `docs/RISKS.md` (`:313`), `docs/observability.md` (`:222`), `docs/adr/ADR-013-db-separation.md` (`:81`), `docs/quality-document.md` (`:12`), план, `scripts/README.md`, ER.
12. **Бэклог (R12).** BL-101/BL-102 закрыть статусом с датой/сессией `S11014`, реестр `solution/backlog/README.md`; архив — только `make archive` в close-session. Вне скоупа: парсинг Python-комментариев, FK/CHECK в DDL, эмбеддер в ingest, ReAct/FSM, `scripts/hw06-demo.sh` (ручной ingest — вне сессии).

## Предусловия

- [x] S11003 закрыта: `test -f solution/sessions/archive/S11003_session.md` → exit 0
- [x] `make check` зелёный; рабочая ветка содержит S11001–S11003 (split-минимум)
- [x] `docker compose ps` → control и business PostgreSQL healthy (для проверки миграции/ingest)
- [x] Сессия СТАРТУЕТ: статус в шапке → «◐ в работе», ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A)

## Задачи

### Task 1: Комментарии business-схемы (BL-101)

Добавить business-ревизию с `COMMENT ON TABLE/COLUMN` для 7 таблиц и ключевых колонок по мотивам baseline-комментариев. Проверить/при необходимости дополнить ingest чтением `obj_description` (таблицы) и `col_description` (колонки) с включением в `columns`/`ddl`/`revision_hash`. Обновить/добавить unit-тесты снимка (комментарии в DDL, изменение комментария меняет hash) и integration-проверку миграции на чистой БД.

**✅ Самопроверка:**

```bash
make infra-up && make infra-migrate   # business-ревизия комментариев применена
make ingest-schema                    # DDL/columns содержат комментарии; hash изменился
uv run pytest -q src/tests/unit/test_schema_ingest.py src/tests/integration/test_schema_ingest_db.py   # passed (integration — при инфре)
```

### Task 2: `refresh-schema` и подсказка оператору (BL-102)

Добавить цель `make refresh-schema`: последовательно `ingest-schema` → `index-knowledge` → `sync-graph` с понятным выводом/остановкой на ошибке; `make ingest-schema` печатает подсказку о следующих шагах. Убедиться, что `make check`/unit-тесты не требуют реального эмбеддера; проверить цель на стенде (или зафиксировать документированный skip, если шлюз эмбеддера недоступен).

**✅ Самопроверка:**

```bash
make -n refresh-schema   # видны три шага ingest → index-knowledge → sync-graph
make refresh-schema      # успешно на стенде с доступным эмбеддером (или явный отчёт о недоступности)
make check               # EXIT=0
```

### Task 3: Канон и закрытие беклогов

Обновить ADR-014 §4.6.1(6) и при необходимости план/README: ingest обновляет снимок, знания/граф — `refresh-schema`/явные команды; зафиксировать факт закрытия BL-101/BL-102 в `solution/backlog/` (статус + реестр; архивирование по правилам при закрытии). Убедиться, что ссылки/формулировки не противоречат ADR-014 §4.6.1 и плану батчей.

**✅ Самопроверка:**

```bash
grep -n "BL-101\|BL-102" solution/backlog/README.md solution/backlog/BL-10*.md   # статусы закрыты/перенесены по правилам
grep -n "refresh-schema\|ingest-schema" docs/adr/ADR-014-fsm-react-solve-loop.md docs/plans/2026-12-18-target-architecture-plan.md   # согласованная формулировка
git diff --check   # чисто
```

## Критерии приёмки

- [x] BL-101: новая business-ревизия добавляет `COMMENT ON TABLE/COLUMN`; `make ingest-schema` переносит комментарии в `columns`/`ddl`/`revision_hash`; регрессионные тесты подтверждают, что изменение комментария меняет hash; applied baseline не редактировался.
- [x] BL-102: `make refresh-schema` выполняет ingest → index-knowledge → sync-graph с явной диагностикой; `ingest-schema` печатает подсказку; реальный эмбеддер не втянут в ingest/CI; `make check` зелёный.
- [x] ADR-014/план/README согласованы с фактической цепочкой; BL-101/BL-102 закрыты в бэклоге по правилам.
- [x] В отчёте зафиксированы evidence (команды/вывод, тесты, live-проверка/скипы).

## Ловушки

1. **SQL-комментарии vs `COMMENT ON`:** `--` в миграционном файле не попадает в БД; переносить смысл в `COMMENT ON`, а не учить ingest парсить Python-файл.
2. **Табличные комментарии:** проверить `obj_description` в дополнение к `col_description`; иначе таблицы без описаний, хотя BL-101 требует DDL-контекст.
3. **`revision_hash`:** включить комментарии в канонический срез (как уже сделано для `col_description`); иначе изменение комментариев не инвалидирует снимок и тест дрейфа не сработает.
4. **Порядок цепочки:** `ingest-schema` пишет снимок в control-БД, `index-knowledge` требует реальный эмбеддер и пишет в control-БД, `sync-graph` синкает Neo4j; не смешивать DSN/роли и не запускать `index-knowledge` в unit-тестах.
5. **Makefile на Windows:** рецепты через `bash`/`uv run`; не полагаться на Unix-only shell-конструкции; остановка цепочки на первом fail.
6. **Бэклог-статусы:** формат закрытия — по `solution/backlog/README.md` (статус «закрыт», дата, сессия; реестр; архив — при закрытии сессии); не удалять файлы вручную до архивации.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision → rulings R1–R12 зафиксированы в «Rulings ARCH-GATE» (business-ревизия комментариев, table_description в снимке/JSONB/DDL/хэше, ddl_documents заголовок, .NOTPARALLEL refresh-schema, recovery-команда refresh-schema, синхронизация доков/BL); canon-check architect 2026-12-18
- REVIEW-GATE: ✅ With fixes — code-reviewer по диапазону 2935012..88a92d0: Critical нет; Important 1–2 (докстринг `schema_ingest.py` и комментарий `container.py` о recovery-команде) и Minor 1–5 (порядок D-062, security v2.10, без дубля DSN в `test_split_migrations`, строгий тест Makefile, `catalog_revision.py`) закрыты коммитом d09cdd8; после фиксов `make check` зелёный (infra up: 1572 passed / 16 skipped; infra down: 1437 passed / 151 skipped)

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Task 1 (BL-101), коммит `88a92d0`: business-ревизия `src/migrations/business/versions/20261218_0002_business_comments.py` (`biz_0002_comments`, down `biz_0001_baseline`, один маппинг `_BUSINESS_COMMENTS`, `sql_string_literal`, downgrade `IS NULL`) — `COMMENT ON TABLE` для 7 таблиц и `COMMENT ON COLUMN` для `orders.campaign_id`/`employees.salary` (тексты из baseline/ER, без имён чужих таблиц и dev-ссылок); `PgCatalogRevision` читает `obj_description` + `col_description`; `SchemaColumn.table_description`, JSONB `tables[].description`, fingerprint 7-й элемент, `render_ddl` — `-- <описание>` перед `CREATE TABLE`; `ddl_documents` берёт табличное описание из `snapshot.columns` в заголовок `[таблица: T] <описание>` (ACL-guard покрывает описание); обновлены/добавлены unit и integration тесты (`test_schema_ingest.py`, `test_schema_ingest_db.py`, `test_knowledge_sources.py`, `test_split_migrations.py` — upgrade → downgrade -1 → upgrade + comment-only дрейф, `test_split_migrations_config.py`).
  - Task 2 (BL-102): `Makefile` — `.NOTPARALLEL`, `.PHONY` + `refresh-schema: ingest-schema index-knowledge sync-graph` (без `$(MAKE)`/`&&`, остановка make на первом упавшем шаге); `apps/ingest_schema.py` печатает `_NEXT_STEP_HINT` (`make refresh-schema`); `SCHEMA_REFRESH_COMMAND` — единая recovery-команда freshness/`columns_catalog`/`knowledge_docs`, обновлены ассерты; `test_refresh_schema.py` проверяет Makefile и подсказку `main()` без эмбеддера.
  - Task 3: docs sync — ADR-014 v1.1 (`§4.6.1(5–6)`, комментарии схемы), ER v1.18 (формы JSONB/DDL, описания таблиц, BL-101), security v3.0, c4-l2 v2.11, observability v1.15, AGENT-OPERATIONS, ADR-013, `docs/adr/README.md`, S00 (контракт 4 + «Правки»), план (факт S11014), `scripts/README.md`, `DECISIONS.md` D-062; BL-101/102 — статус «закрыт 2026-12-18 (S11014)» в файлах и реестре.
  - Live (split-инфра): `make infra-up && make infra-migrate` → `Running upgrade biz_0001_baseline -> biz_0002_comments`; `make ingest-schema` → 7 таблиц / 31 колонка, `revision_hash=ed2de14c07114b42ee12d89bf115d13416ce9094c461178ad856f787f1956b22`, подсказка `make refresh-schema`; `make -n refresh-schema` → три шага `apps.ingest_schema` → `apps.index_knowledge` → `apps.sync_graph`; живой `make refresh-schema` → 324 документа (ddl 7, relationship 5, glossary 7, few_shot 5, noise 300), 7 вершин / 5 рёбер, graph_version=34; SQL-проверка `agent_knowledge` подтвердила DDL-док с табличным («Заказы клиентов (шапка заказа)») и колоночным («вне кампаний») описаниями.
  - Verification: `make check` с поднятой инфрой → `1572 passed, 16 skipped, 1 warning` (EXIT=0); `make infra-down && make check` → `1437 passed, 151 skipped, 1 warning` (EXIT=0); guard-subagents self-test OK (89 assertions), ritual scripts self-test 38 passed.
  - Ревью S11014 (`d09cdd8`, диапазон `2935012..88a92d0`): Critical нет; Important 1–2 — обновлены докстринг `composition/schema_ingest.py` и комментарий `container.py` на recovery-команду `make refresh-schema`; Minor 1–5 — D-062 после D-061, security v2.10, `test_split_migrations` без дубля DSN, строгий тест Makefile (`.NOTPARALLEL:` отдельной строкой, правило без `$(MAKE)`/`&&`), `catalog_revision.py` согласован с `make refresh-schema`.
- Отклонения от плана:
  - Табличные описания взяты из `docs/diagrams/er-data-model.md` и добавлены туда же (в baseline были только две колоночные inline-пометки) — ARCH-GATE R1; тексты без идентификаторов чужих таблиц и внутренних dev-ссылок, чтобы проходить ACL-guard.
  - Изменение формы fingerprint (7-й элемент `table_description`) означает разовый `stale` существующих снимков после обновления — операторский шаг `make refresh-schema` (R3).
  - Остаточный риск: freshness сверяет только снимок, не свежесть DDL-знаний/графа (зафиксировано в ADR-014/RISKS; revisit отдельно).
- Перенесено в другие сессии:
  - S11004+ (батч 2, ReAct-каркас) по плану target-архитектуры; `agent_schema_snapshot` — источник `inspect_schema`/EntityResolver.
  - BL-101/102 закрыты; архив — `make archive` при закрытии; `scripts/hw06-demo.sh` (ручной ingest) вне скоупа.
