# S78 — BL-067 2.2: интроспекция со скоупом и GRANT-дрейф

Этап: V6 (выпускная) — волна 2 BL-067, продолжает feat-037 | Владелец: агент | Зависимости: S77 | Оценка: 1.5 | Статус: ✅ 2026-12-07
Фичи: feat-037 — BL-067 волна 2: SourceCatalog — снимок схемы, ingest, FK-кандидаты, DDL-доки и каталог из снимка; их dependencies уже в passing
Роль по фиче: продолжает feat-037 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Снимок объявлен в control plane (S77: `agent_source_snapshots` и связанные таблицы). Эта сессия
даёт **чтение** физики источника: SQL интроспекции со строгим скоупом и явный отчёт
GRANT-дрейфа. Запись снимка и очередь FK — S79; здесь адаптер только возвращает данные.

**Сознательно НЕ делается:** ingest и запись снимка (S79), DDL-доки (S80), `columns_catalog`
из снимка/кэш/отзыв грантов (S81), reconciliation-отчёт и порог устаревания (S82). Ни одного
`SELECT` строк бизнес-таблиц: только метаданные и пробы привилегий.

### Правила для исполнителя

1. Ветка — `feat-037-source-introspection` от `feature/db-separate`; merge — в неё; `milestone/*`, `hw-*` не трогать.
2. **Базовое множество — `information_schema.columns` под ролью каталога** (видимость фильтруется
   привилегиями). `pg_catalog`/`col_description()` не фильтруются привилегиями: каждый такой
   запрос обязан быть ограничен тем же allowlist из `agent_data_sources` (NFR-4, ACL-leak = 0).
3. Роль интроспекции — канал каталога (S75: `AGENT_CATALOG_DSN` в split, planner в single), не
   сервисный DSN и не `agent_ro` пользовательского SQL. Разрешение `conn_ref` — только через
   allowlist полей `Settings` (fail-closed; ADR-013 S74 R3), без динамического `os.environ[name]`.
4. SQL — bind-параметры; идентификаторы — `quote_ident`/`to_regclass`, не f-string. Соединение
   на вызов с `connect_timeout`/`statement_timeout`; ошибки — без DSN/пароля/`str(exc)` в событии.
5. ARCH-GATE до кода: canon-check по ADR-013 §4a.2/§5, ADR-011:79-84, security §2.1, research §7
   (A′: пин режима видимости). Закрыть: форма DTO, место resolving `conn_ref` (composition),
   состав отчёта дрейфа, что считается «лишним» отношением.

## Предусловия

- [x] S77 закрыта: `grep -c '^| S77 |.*✅' solution/sessions.md` → `1`
- [ ] `make check` зелёный; feat-037 `active`
- [ ] `make infra-up && make infra-migrate`; в control есть `agent_source_*` (S77)
- [ ] Сессия СТАРТУЕТ: шапка «◐ в работе», ARCH-GATE резолвлен ДО кода

## Задачи

### Task 1: Скоуп и разрешение подключения

Прочитать объявленный мир из control: `agent_data_sources(table_name, schema_name, conn_ref)`,
сгруппировать по `(conn_ref, schema_name)`. В composition — резолвер `conn_ref` в DSN по
**явному** allowlist (`AGENT_RO_DSN`, `AGENT_CATALOG_DSN`, `POSTGRES_DSN` — точный состав
определяет ARCH-GATE); неизвестное имя — ошибка, не пустой каталог. Скоуп схемы — `schema_name`
строки реестра, а не `Settings.world_schema` (runtime-истина до 2.6 — Settings, но снимок обязан
уважать реестр; расхождение — сигнал reconciliation в S82).

**✅ Самопроверка:**

```bash
grep -rn "conn_ref" src/text_to_sql_agent/composition src/text_to_sql_agent/infrastructure | head
uv run pytest src/tests/unit/test_source_introspection.py -q -k scope
```

---

### Task 2: Адаптер интроспекции и отчёт GRANT-дрейфа

`src/text_to_sql_agent/infrastructure/persistence/source_introspector.py` (имя — по рулингу):
frozen-DTO `SourceTable/ SourceColumn/ SourceConstraint`; SQL:

- колонки: `information_schema.columns` — `column_name`, `ordinal_position`, `data_type`,
  `is_nullable`, `column_default`;
- комментарии: `col_description`/`obj_description` — **только** для таблиц/колонок из allowlist;
- ограничения: `pg_constraint`/`pg_index` (PK/unique/FK: `columns`, `referenced_table`,
  `referenced_columns`, `on_delete`, `on_update`) — join к allowlist;
- проба привилегий: `has_table_privilege`/`has_column_privilege` для SELECT (и отсутствия
  записи) по allowlist — отчёт `GrantDrift(missing_select, extra_visible)`.

Отчёт дрейфа — явный, не молчаливый: объявленная таблица без видимых колонок/без SELECT и
отношения схемы мира с SELECT вне allowlist. PII-значения не читаются. SQL-строки — константы
модуля с комментарием «почему скоуп».

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_source_introspection.py -q
make check-topologies                      # single + split; test_source_catalog в SUBSET
# индуцированный дрейф: REVOKE SELECT у роли каталога → отчёт missing_select непуст
grep -n "pg_catalog\|col_description\|has_.*privilege" src/text_to_sql_agent/infrastructure/persistence/source_introspector.py
```

## Критерии приёмки

- [x] Интроспекция возвращает таблицы/колонки/типы/комментарии/ограничения только в скоупе allowlist
- [x] `pg_catalog`/`col_description` не отдают объекты вне allowlist (тест с «чужой» таблицей/комментарием)
- [x] GRANT-дрейф явный: missing SELECT и extra visible различимы; пустой allowlist — не «пустой мир»
- [x] Разрешение `conn_ref` fail-closed; DSN/секреты не попадают в результат и логи
- [x] Нет чтения строк бизнес-таблиц; `make check` зелёный; feat-037 остаётся `active`
- [x] `make check-topologies` зелёный (single + split; `test_source_catalog.py` в SUBSET)
- [x] Канон в коммите: ADR-013 §4a.4 (рулинги R1–R6), security §2.1; ER без изменений (DDL нет)
- [x] Отчёт сессии, REVIEW-GATE, clean-state allowlist заполнены

## Ловушки

1. **`pg_catalog` без фильтра — канал утечки.** `col_description` вернёт комментарий колонки чужой таблицы, если передать OID; join к allowlist обязателен.
2. **`information_schema` уже фильтруется привилегиями** — не добавляйте к нему «отчёт о лишних»; лишние отношения ищутся по `pg_class`/`pg_tables` в схеме мира и сверяются с allowlist.
3. **Роль каталога ≠ `agent_ro`.** Проба под `agent_ro` покажет видимость исполнителя, а не каталога; смешение даст ложный дрейф. Пин действует до 2.5: в S81 (2.6) гранты планёра отзываются — роль интроспекции и смысл дрейфа R4 там переподтверждаются (открытый рулинг S81).
4. **`conn_ref` — имя переменной, не DSN.** Не подставляйте его в `os.environ[...]` без allowlist; неизвестное имя — отказ, не «попробуем POSTGRES_DSN».
5. **Схема — из реестра, не из `Settings`.** Иначе интроспекция тихо читает `public` у источника с другой схемой.
6. **Таймауты.** Сетевой источник может висеть; `connect_timeout` + `statement_timeout` обязательны, иначе ingest S79 повиснет.
7. **Комментарии — не PII, но и не безопасны.** Не логируйте их целиком; в события — счётчики/имена объектов, не текст.
8. **Не реализуйте кэш здесь.** A-lite — S81; локальный кэш в адаптере зафиксирует неверный ключ.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ canon-check `architect` (повтор после смены модели) — verdict violations, 0 blockers; findings закрыты до коммита: R3 tenure (пин канала каталога до 2.5, в S81 роль/дрейф переподтверждаются; ловушка 3 и S81 уточнены), FK на отношение вне allowlist не отдаётся (+регресс-тест `test_fk_outside_allowlist_is_not_reported`), `make check-topologies` в критериях и `test_source_catalog.py` в SUBSET, канон в коммите (ADR-013 §4a.4, security §2.1), R3 allowlist = проверка членства (не резолв имени). Подтверждено: R2 (без нового порта, S76 R1), R4 (семантика S76 R6), R5. Рулинги R1–R6: R1 — frozen-DTO `SourceColumn/SourceConstraint/SourceTable/SourceGrantDrift/SourceIntrospection` в `infrastructure/persistence/source_introspector.py`, состав полей 1:1 колонкам `ctrl_0003/ctrl_0004` (имена pythonic `name`/`kind`, маппинг — ingest S79), DSN/секретов нет (прецедент `CapabilityReport`, S76 R1); R2 — `SourceDeclaration(table_name, schema_name, conn_ref)` + `PermissionStore.data_sources(ds_id)` (та же SoT-таблица `agent_data_sources`, тот же planner-канал; новый порт не заводится), группировка `(conn_ref, schema_name)` в composition, схема — из реестра (декларация), `Settings.world_schema` не подменяет; расхождение — сигнал reconciliation S82; пустой скоуп — `EmptySourceScopeError`, не «пустой мир»; R3 — `conn_ref` резолвится только composition, allowlist `{AGENT_RO_DSN, AGENT_CATALOG_DSN}`; `POSTGRES_DSN` исключён (сервисный DSN не интроспектирует), `AGENT_PLANNER_DSN` исключён (control-plane в split — не цель источника); неизвестное имя — `UnknownConnectionRefError`; роль интроспекции — пин канала каталога, не `agent_ro` (план, правило 3); эквивалентность endpoint'ов держит model_validator Settings (S72), не дублируется; R4 — `SourceGrantDrift(missing_select, extra_visible)`: missing — объявленная таблица без `has_table_privilege(SELECT)`/без видимых колонок (отсутствующее отношение — тоже missing), extra — отношения схемы мира с SELECT/any-column вне allowlist (`relkind r/p/v/m/f`, семантика S76 R6); FK объявленной таблицы на отношение вне allowlist не отдаётся (`referenced_*` не утекают); пустой allowlist — ошибка, не PASS; R5 — адаптер только читает метаданные (без записи снимка/кэша/ingest — S79/S81), PII-строк не читает, комментарии в события не уходят, SQL — константы модуля с комментарием «почему скоуп», bind + `quote_ident`/`to_regclass`; R6 — соединение на вызов, `CONNECT_TIMEOUT_S` + один read-only REPEATABLE READ снимок с `SET LOCAL statement_timeout` (security §2.1; прецедент S76 R5).
- REVIEW-GATE: ✅ Ready to merge: Yes — `code-reviewer` (диапазон e743320..92f95c7): Critical 0, Important 2 закрыты fix-волной `f1ac96f` (bite-инвариант скоупа, общий extra-предикат), Minor 7 закрыты там же, follow-up `92f95c7` закрыл 3 Minor scoped re-review (`4dbb989..f1ac96f` — Yes).

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Task 1: `SourceDeclaration(table_name, schema_name, conn_ref)` + `PermissionStore.data_sources(ds_id)` (порт/адаптер: SQL-параметр `ds_id`, стабильный порядок, чужой источник — ValueError); `composition/source_catalog.py` — `SourceScope`, `catalog_channel_dsn` (переиспользован в `container.py`), `resolve_introspection_dsn` (allowlist-членство, пин канала каталога, срок — до 2.5), `declared_scopes` (группировка `(conn_ref, schema_name)`, fail-closed пустого реестра). Общий `SELECT_PRIVILEGE_SQL` вынесен в `_source_scope_sql.py`, capability-check использует его же.
  - Task 2: `infrastructure/persistence/source_introspector.py` — frozen-DTO (`SourceColumn/SourceConstraint/SourceTable/SourceGrantDrift/SourceIntrospection`), `PgSourceIntrospector.introspect(schema, tables)`: `information_schema.columns` под ролью канала каталога; комментарии/ограничения `pg_catalog` только по allowlist; FK на отношение вне allowlist не отдаётся; один read-only REPEATABLE READ снимок с `SET LOCAL statement_timeout`; `evaluate_grant_drift` (missing/extra, отсутствующее — missing, контроль-объекты исключены из extra); пустой скоуп — `EmptySourceScopeError`.
  - Тесты: +16 unit (`test_source_introspection.py`) и +2 unit адаптера реестра (`test_pg_permission_store.py`), +6 integration (`test_source_catalog.py`: физика 7 таблиц, REVOKE SELECT под временной ролью каталога, extra + чужой комментарий, FK вне allowlist, ghost-таблица, сбой канала без DSN). `test_source_catalog.py` — в SUBSET `make check-topologies`.
  - Коммиты: `f83b576` (код + канон ADR-013 v1.5 §4a.4, security §2.1), `4dbb989` (тесты + обе топологии в гейте), `f1ac96f` (fix-волна ревью: инвариант скоупа, общий extra-предикат, безопасный текст сбоя), `92f95c7` (follow-up: bite-тесты guard'а/генератора, порт из DSN).
  - Evidence: `./init.sh` EXIT=0 — 1577 passed/2 skipped (contracts 10/0, guard 89, ritual 38); `make check-topologies` EXIT=0 — single 90+1skip, split 91.
  - Ревью: `code-reviewer` «With fixes» 0C/2I/7M → Important+7 Minor закрыты `f1ac96f` → scoped re-review «Yes» 0C/0I + 3 Minor → закрыты `92f95c7`.
- Отклонения от плана:
  - `pg_index` не читается: unique-индексы без `CONSTRAINT` в снимок не попадают, `ctrl_0003` их не моделирует; план упоминал `pg_index` — осознанно ограничились `pg_constraint` (p/u/f/c), зафиксировано здесь.
  - Общий `SELECT_PRIVILEGE_SQL` вынесен в `_source_scope_sql.py` с правкой модуля закрытой S76 (`pg_capability_probe.py`, текст запроса идентичен) — в плане не заявлено; одна семантика «объявлено ↔ видимо» на оба рубежа, `test_capability_check.py` остаётся в SUBSET и зелёный в обеих топологиях.
  - Тесты индуцированного дрейфа используют временную роль каталога (SELECT по allowlist) вместо отзыва гранта у реального `agent_planner`: падение процесса между REVOKE и GRANT иначе ломало бы baseline live-каталога.
  - ARCH-GATE: первый прогон `architect` упал provider-not-found (до смены модели), проверка была сделана inline; после смены модели перезапущен, вердикт `violations` (0 blockers), находки закрыты до коммита — строка ARCH-GATE содержит фактический вердикт.
- Перенесено в другие сессии:
  - S81 — открытый рулинг R3 tenure: после отзыва грантов планёра (2.6) роль интроспекции и смысл `SourceGrantDrift` переподтверждаются (записано в Task 3 S81).
  - S79 — ingest использует `declared_scopes`/DTO интроспектора; запись снимка и fingerprint — там же.
