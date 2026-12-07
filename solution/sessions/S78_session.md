# S78 — BL-067 2.2: интроспекция со скоупом и GRANT-дрейф

Этап: V6 (выпускная) — волна 2 BL-067, продолжает feat-037 | Владелец: агент | Зависимости: S77 | Оценка: 1.5 | Статус: [ ] не начата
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

- [ ] S77 закрыта: `grep -c '^| S77 |.*✅' solution/sessions.md` → `1`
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
make infra-up && uv run pytest src/tests/integration/test_source_catalog.py -q -k introspect
# индуцированный дрейф: REVOKE SELECT у роли каталога → отчёт missing_select непуст
grep -n "pg_catalog\|col_description\|has_.*privilege" src/text_to_sql_agent/infrastructure/persistence/source_introspector.py
```

## Критерии приёмки

- [ ] Интроспекция возвращает таблицы/колонки/типы/комментарии/ограничения только в скоупе allowlist
- [ ] `pg_catalog`/`col_description` не отдают объекты вне allowlist (тест с «чужой» таблицей/комментарием)
- [ ] GRANT-дрейф явный: missing SELECT и extra visible различимы; пустой allowlist — не «пустой мир»
- [ ] Разрешение `conn_ref` fail-closed; DSN/секреты не попадают в результат и логи
- [ ] Нет чтения строк бизнес-таблиц; `make check` зелёный; feat-037 остаётся `active`
- [ ] Отчёт сессии, REVIEW-GATE, clean-state allowlist заполнены

## Ловушки

1. **`pg_catalog` без фильтра — канал утечки.** `col_description` вернёт комментарий колонки чужой таблицы, если передать OID; join к allowlist обязателен.
2. **`information_schema` уже фильтруется привилегиями** — не добавляйте к нему «отчёт о лишних»; лишние отношения ищутся по `pg_class`/`pg_tables` в схеме мира и сверяются с allowlist.
3. **Роль каталога ≠ `agent_ro`.** Проба под `agent_ro` покажет видимость исполнителя, а не каталога; смешение даст ложный дрейф.
4. **`conn_ref` — имя переменной, не DSN.** Не подставляйте его в `os.environ[...]` без allowlist; неизвестное имя — отказ, не «попробуем POSTGRES_DSN».
5. **Схема — из реестра, не из `Settings`.** Иначе интроспекция тихо читает `public` у источника с другой схемой.
6. **Таймауты.** Сетевой источник может висеть; `connect_timeout` + `statement_timeout` обязательны, иначе ingest S79 повиснет.
7. **Комментарии — не PII, но и не безопасны.** Не логируйте их целиком; в события — счётчики/имена объектов, не текст.
8. **Не реализуйте кэш здесь.** A-lite — S81; локальный кэш в адаптере зафиксирует неверный ключ.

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
