# S81 — BL-067 2.6: каталог из снимка, кэш A-lite, отзыв грантов

Этап: V6 (выпускная) — волна 2 BL-067, продолжает feat-037 | Владелец: агент | Зависимости: S80 | Оценка: 2.0 | Статус: [ ] не начата
Фичи: feat-037 — BL-067 волна 2: SourceCatalog — снимок схемы, ingest, FK-кандидаты, DDL-доки и каталог из снимка; их dependencies уже в passing
Роль по фиче: продолжает feat-037 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Снимок и ingest готовы (S77–S79), DDL-доки читаются из снимка (S80). Теперь runtime-каталог
переводится на снимок: `ColumnsCatalog` и `CatalogRevision` больше не ходят в живой
`information_schema` на каждом вызове; перед ними встаёт кэш A-lite с ключом «ревизия снимка».
Здесь же — отзыв унаследованных грантов `agent_planner` на бизнес-таблицы (2.6; до этого грант
был нужен live-каталогу).

**Сознательно НЕ делается:** reconciliation-отчёт и порог устаревания (S82), cutover (S86),
вопрос-кэш feat-016. Контракт портов `ColumnsCatalog`/`CatalogRevision` для потребителей не
меняется (вариативность — за портом); меняются адаптеры и wiring.

### Правила для исполнителя

1. Ветка — `feat-037-snapshot-catalog` от `feature/db-separate`; merge — в неё; `milestone/*`, `hw-*` не трогать.
2. Fail-closed: нет текущего снимка / снимок пуст / ревизия недоступна → `RightsUnavailableError`,
   не «пустой каталог» и не тихий live-fallback в split (S33 R1).
3. Кэш A-lite — по ключу **ревизии снимка**; смена ревизии инвалидирует; отсутствие таблицы не
   кэшируется как «навсегда отсутствует» (тест `test_absent_table_not_cached_as_absent`).
4. Отзыв грантов — только новой **business**-ревизией (`biz_0002_*`, `down_revision = biz_0001_baseline`);
   применённые миграции не правятся (D-028). После отзыва runtime не должен зависеть от
   `agent_planner` на бизнес-таблицах.
5. ARCH-GATE до кода (blocker): canon-check по ADR-013 §4a.2/§4.3/§5, ADR-005 §4, ADR-011,
   security §2.1, research §7 (двухфазная семантика `CatalogRevision`). Закрыть: переходный режим
   `snapshot|live|auto`, судьба `AGENT_CATALOG_DSN`/роли `agent_planner` на business, роль ingest
   после отзыва (рабочий вариант — `agent_ro` с SELECT по allowlist), поведение в single и split.

## Предусловия

- [ ] S80 закрыта: `grep -c '^| S80 |.*✅' solution/sessions.md` → `1`
- [ ] `make check` зелёный; feat-037 `active`; текущий снимок строится (`make ingest-source-catalog`)
- [ ] `make check-topologies` зелёный до правок (baseline)
- [ ] Сессия СТАРТУЕТ: шапка «◐ в работе», ARCH-GATE резолвлен ДО кода

## Задачи

### Task 1: Адаптеры каталога и ревизии из снимка

- `infrastructure/persistence/snapshot_columns_catalog.py`: `ColumnsCatalog` поверх текущего
  снимка (control DSN); `columns_catalog(tables, *, ds_id=DEFAULT_DS_ID)` возвращает
  `dict[table, frozenset[column]]`; отсутствующая в снимке таблица — отсутствует (семантика S33);
  нет снимка/сбой чтения — `RightsUnavailableError`; чужой `ds_id` — `ValueError` (R9).
- `infrastructure/persistence/snapshot_catalog_revision.py`: `CatalogRevision.revision()` —
  ревизия текущего снимка (control); сбой/отсутствие — `RightsUnavailableError`. Live-проба
  `PgCatalogRevision` остаётся для переходного single-режима, но не является источником ключа
  после S81.
- Composition: режим `SOURCE_CATALOG_MODE` (`snapshot|live|auto`; точные имена — рулинг):
  `auto` — снимок, если он есть, иначе live **только в single**; в split live-fallback запрещён
  (fail-closed). Смена режима — событие/лог без секретов. Runtime-путь `/ask` не должен ходить в
  business-PG за метаданными.
- `scripts/check-topologies.sh`: добавить новые интеграционные тесты в `SUBSET` и выполнить
  `make ingest-source-catalog` после миграций в обеих топологиях (иначе snapshot-режим не
  протестирован; скрипт — harness, согласовать с куратором).

**✅ Самопроверка:**

```bash
make infra-up && make infra-migrate && make ingest-source-catalog
uv run pytest src/tests/integration/test_source_catalog.py -q -k snapshot_catalog
grep -rn "SnapshotCatalog\|SOURCE_CATALOG_MODE" src/text_to_sql_agent | head
```

---

### Task 2: Кэш A-lite

`SnapshotColumnsCatalog` (или отдельный декоратор) — in-process кэш `{revision: {table: cols}}`:
на каждый вызов читается текущая ревизия (дешёвый control-запрос), при совпадении — из кэша,
при смене — сброс; ошибка чтения ревизии — fail-closed, старый кэш не отдаётся. Негативный
результат не кэшировать вне ревизии. Метрики/события `source_catalog.cache_hit|miss` — по
рулингу observability (S82).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_source_snapshot.py -q -k cache
uv run pytest src/tests/unit/test_source_snapshot.py -q -k absent
make check
```

---

### Task 3: Отзыв грантов планёра (business-история)

Новая ревизия `src/migrations/business/versions/20261208_0002_revoke_planner_grants.py`
(`revision = "biz_0002_revoke_planner_grants"`, `down_revision = "biz_0001_baseline"`):
`REVOKE SELECT` на 7 бизнес-таблицах у `agent_planner` (и column-гранты, если есть); `agent_ro`
не трогать. Ingest/интроспекция после отзыва — под ролью с SELECT по allowlist (рулинг; рабочий
вариант — `AGENT_RO_DSN`), `AGENT_CATALOG_DSN` вывести из split-карты или переопределить.
**Открытый рулинг S78 (R3 tenure):** пин роли интроспекции на канал каталога действует до 2.5 —
здесь роль интроспекции и смысл `SourceGrantDrift` (R4 S78) переподтверждаются: после отзыва
грантов планёра `missing_select` иначе станет всем миром; решение фиксируется до миграции 2.6.
Проверить: planner больше не видит бизнес-таблицы; snapshot-каталог работает; capability-check
(под `agent_ro`) не деградировал; обе топологии зелёные.

**✅ Самопроверка:**

```bash
make infra-migrate && make infra-split-migrate
uv run --env-file .env python -c "import os, psycopg; c=psycopg.connect(os.environ['AGENT_PLANNER_DSN']); c.execute('select 1 from orders limit 1')"   # ожидается InsufficientPrivilege
make check-topologies                      # single + split, новые тесты в SUBSET
grep -rn "AGENT_CATALOG_DSN" src scripts .env.example docs | head
```

## Критерии приёмки

- [ ] Runtime читает колонки/ревизию из снимка; live-интроспекция не участвует в пути ответа (split — строго)
- [ ] Кэш A-lite инвалидируется сменой ревизии; отсутствие таблицы не залипает между ревизиями
- [ ] `agent_planner` лишён SELECT на бизнес-таблицах; ingest/пробы работают под разрешённой ролью
- [ ] `SOURCE_CATALOG_MODE` задокументирован; split без снимка — fail-closed, не live
- [ ] `make check-topologies` зелёный (обе топологии, с ingest); `hw-06/**` не изменён
- [ ] feat-037 остаётся `active`; продолжение в `progress.md`; отчёт/REVIEW-GATE/allowlist заполнены

## Ловушки

1. **Тихий live-fallback в split** маскирует отзыв грантов и создаёт вторую истину; в split — только снимок, ошибка явная.
2. **Кэш без ревизии** — это stale навсегда; читайте текущую ревизию перед отдачей кэша и не отдавайте старый при сбое.
3. **Негативный кэш.** «Таблицы нет» при ревизии R1 не означает «нет при R2»; либо не кэшируйте отсутствие, либо ключ обязан включать ревизию.
4. **Отзыв в single ломает live-адаптер.** После S81 любой оставшийся вызов `PgColumnsCatalog`/`PgCatalogRevision` в single упадёт; уберите его из runtime или оставьте только явный `live`-режим для отладки без отзыва.
5. **Роль ingest после отзыва.** Если ingest остался на `agent_planner`, следующий запуск упадёт; переключите на `agent_ro`/выделенную роль до применения миграции.
6. **`AGENT_CATALOG_DSN` — не мёртвая переменная.** Валидатор S72/S75 требует согласованности карты DSN; при выводе из split обновите `Settings`, `.env.example`, compose и split-env.
7. **RLS на `agent_ro`.** Интроспекция метаданных RLS не блокирует, но `SELECT` строк — блокирует; не пытайтесь «читать данные для проверки».
8. **`check-topologies` без ingest** пройдёт по live-пути и не заметит snapshot-режим — ingest в скрипте обязателен.
9. **Кэш и многопроцессность.** In-process кэш у каждого воркера свой; это допустимо для A-lite, но не обещайте «единый кэш» — Valkey не вводить.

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
