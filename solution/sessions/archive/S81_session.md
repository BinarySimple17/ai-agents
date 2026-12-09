# S81 — BL-067 2.6: каталог из снимка, кэш A-lite, отзыв грантов

Этап: V6 (выпускная) — волна 2 BL-067, продолжает feat-037 | Владелец: агент | Зависимости: S80 | Оценка: 2.0 | Статус: ✅ 2026-12-07
Фичи: feat-037 — BL-067 волна 2: SourceCatalog — снимок схемы, ingest, FK-кандидаты, DDL-доки и каталог из снимка; их dependencies уже в passing
Роль по фиче: продолжает feat-037 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Снимок и ingest готовы (S77–S79), DDL-доки читаются из снимка (S80). Теперь runtime-каталог
переводится на снимок: `ColumnsCatalog` и `CatalogRevision` больше не ходят в живой
`information_schema`; перед ними встаёт кэш A-lite с ключом «ревизия снимка». Здесь же —
отзыв унаследованных грантов `agent_planner` на бизнес-таблицы (2.6; до этого грант был
нужен live-каталогу) и переход интроспекции ingest на роль исполнителя `agent_ro`.

**Сознательно НЕ делается:** reconciliation-отчёт и порог устаревания (S82), cutover (S86),
вопрос-кэш feat-016, Prometheus-счётчики и дашборды каталога (S82). Контракт портов
`ColumnsCatalog`/`CatalogRevision` для потребителей не меняется (вариативность — за портом);
меняются адаптеры и wiring.

### Правила для исполнителя

1. Ветка — `feat-037-snapshot-catalog` от `feature/db-separate`; merge — в неё; `milestone/*`, `hw-*` не трогать.
2. Fail-closed: нет текущего снимка / снимок пуст / ревизия недоступна → `RightsUnavailableError`
   с подсказкой `make ingest-source-catalog`, не «пустой каталог» и не live-fallback
   (обе топологии; S80 R6).
3. Кэш A-lite — по ключу **ревизии снимка**; смена ревизии инвалидирует; негативного кэша нет
   (отсутствие таблицы не запоминается — каждый вызов перепроверяет по снимку; тест
   `test_absent_table_not_cached_as_absent`).
4. Отзыв грантов — только новой **business**-ревизией (`biz_0002_*`, `down_revision = biz_0001_baseline`);
   применённые миграции не правятся (D-028); downgrade возвращает прежние GRANT. Интроспекция
   ingest после отзыва — под `AGENT_RO_DSN`; `AGENT_CATALOG_DSN` удаляется.
5. ARCH-GATE до кода (blocker): canon-check по ADR-013 §4a.1/§4.3/§5, ADR-005 §4, ADR-011,
   security §2.1, research §7 (двухфазная семантика `CatalogRevision`). Рулинги R1–R6 приняты
   (см. ниже) и внесены в задачи.

### Рулинги ARCH-GATE S81 (canon-check 2026-12-07, verdict violations)

- **R1 — режимов нет.** `SOURCE_CATALOG_MODE` не вводим: после 2.6 снимок — единственный
  runtime-источник в обеих топологиях; нет снимка/пустой/сбой → `RightsUnavailableError`.
  Ветвление по топологии нарушало бы ADR-013 §4a.1 «различия — только в карте DSN», а live
  в single мёртв: отзыв — business-история и применяется в single, канал каталога в single —
  planner → 0 строк. Если топология понадобится — только `settings.db_topology`.
- **R2 — A′ удаляется в S81.** `PgCatalogRevision`/`PgColumnsCatalog`, их wiring и
  `integration/test_catalog_revision.py` удалить: после отзыва у live-адаптеров нет
  потребителя. Снимковые адаптеры — под `AGENT_PLANNER_DSN` (SELECT на `agent_source_snapshots/
  tables/columns` уже есть; constraints не читаем — не грантованы; сервисный DSN в runtime
  не расширяем). Ключ снимка — `(DEFAULT_DS_ID, Settings.world_schema)`; расхождение с
  реестром — fail-closed, сигнал reconciliation в S82.
- **R3 — интроспекция под `agent_ro`; `AGENT_CATALOG_DSN` удалить.** Пин S78 R3 снимается
  (срок «до 2.5» истёк): контракт источника даёт только роль исполнителя (ADR-013 §4.4).
  `INTROSPECTION_CONN_REFS={AGENT_RO_DSN}`, `resolve_introspection_dsn` → agent_ro-DSN;
  `catalog_channel_dsn` и поле Settings `agent_catalog_dsn` удалить, синхронно —
  `.env.example`, `docker-compose.yml`, `scripts/split-env.sh`, тесты, канон. Новых ролей/
  грантов нет; `agent_planner` на business сохраняет `USAGE ON SCHEMA public` (роль не дропать).
- **R4 — drift.** Поля `SourceGrantDrift` сохраняются, референсная роль — исполнитель:
  `missing_select` = объявленная таблица, которую `agent_ro` не читает (совпадает с FAIL
  capability-check); `extra_visible` = видимое исполнителю сверх allowlist; считается под
  `current_user`, SQL общий с capability. Сигналы: GRANT-дрейф → ingest → новая ревизия →
  новый ключ кэша; отдельного сигнала устаревания снимка в S81 нет (S82).
- **R5 — кэш A-lite.** Декоратор в `infrastructure/persistence/`, реализует оба порта;
  сборка только в composition, один экземпляр — в `columns_catalog_provider` и
  `revision_provider`; новый порт не заводить, Valkey нет, ADR-009 не затронут (он про
  кэш вопросов). Ключ `{revision: {table: cols}}`; `ds_id` проверяется до поиска (иначе
  hit обошёл бы R9). Fill: ревизия и колонки — из одной `READ ONLY REPEATABLE READ`
  транзакции, запись под ревизией этой же транзакции. Негативного кэша нет. NFR-4: выдача
  только по запрошенным ключам, без перечисления.
- **R6 — observability в S81.** События `source_catalog.cache_hit|miss` (`reason=new|
  revision_change`) — константами в `application/ports/tracer.py`; payload — ревизия и
  счётчики, без DSN/текстов исключений. Prometheus-счётчики и дашборды — S82 (FR-11).

## Предусловия

- [x] S80 закрыта: `grep -c '^| S80 |.*✅' solution/sessions.md` → `1`
- [ ] `make check` зелёный; feat-037 `active`; текущий снимок строится (`make ingest-source-catalog`)
- [x] `make check-topologies` зелёный до правок (baseline) — single 102+2skip, split 104
- [x] Сессия СТАРТУЕТ: шапка «◐ в работе», ARCH-GATE резолвлен ДО кода

## Задачи

### Task 1: Адаптеры каталога и ревизии из снимка (единственный источник)

- `infrastructure/persistence/snapshot_columns_catalog.py`: `SnapshotCatalogCache` реализует
  оба порта (`ColumnsCatalog`/`CatalogRevision`) поверх текущего снимка control plane под
  `AGENT_PLANNER_DSN` (SELECT на `agent_source_snapshots/tables/columns` уже есть; constraints
  не читаем — не грантованы; сервисный `POSTGRES_DSN` в runtime не расширяем).
  `columns_catalog(tables, *, ds_id=DEFAULT_DS_ID)` — только запрошенные ключи (NFR-4);
  отсутствующая в снимке таблица — отсутствует (семантика S33), не ошибка; нет снимка /
  пустой / сбой чтения — `RightsUnavailableError` с подсказкой `make ingest-source-catalog`
  (S80 R6); чужой `ds_id` — `ValueError` (R9).
- `revision()` — ревизия текущего снимка (`is_current`) того же ключа
  `(DEFAULT_DS_ID, Settings.world_schema)`; сбой/отсутствие — `RightsUnavailableError`.
- Удалить live-адаптеры `PgCatalogRevision`/`PgColumnsCatalog`, их wiring и
  `integration/test_catalog_revision.py` (R2): после отзыва грантов планёра потребителя нет;
  режимов `snapshot|live|auto` нет — снимок единственный источник в обеих топологиях (R1).
- Composition: `AGENT_CATALOG_DSN` и `catalog_channel_dsn` удалить (R3); Settings/
  `.env.example`/compose/`split-env.sh` синхронно. `settings.db_topology` для режимов
  не используется.
- `scripts/check-topologies.sh`: `make ingest-source-catalog` после миграций в обеих
  топологиях + новые интеграционные тесты в `SUBSET`; `.github/workflows/ci.yml` — тот же
  ingest до `bash init.sh` (иначе snapshot-путь не тестируется).

**✅ Самопроверка:**

```bash
make infra-up && make infra-migrate && make ingest-source-catalog
uv run pytest src/tests/integration/test_source_catalog.py -q -k snapshot
grep -rn "PgCatalogRevision\|PgColumnsCatalog\|AGENT_CATALOG_DSN" src/text_to_sql_agent
```

---

### Task 2: Кэш A-lite (в том же адаптере)

`SnapshotCatalogCache` — in-process кэш `{revision: {table: cols}}` (R5): на каждый вызов
читается текущая ревизия (дешёвый control-запрос); при совпадении — присутствующие таблицы
из кэша; смена ревизии — сброс; ошибка чтения ревизии — fail-closed, старый кэш не отдаётся.
Негативного кэша нет: отсутствующие таблицы не запоминаются — каждый вызов перепроверяет
их по снимку (`test_absent_table_not_cached_as_absent`). Заполнение: ревизия и колонки —
из одной `READ ONLY REPEATABLE READ` транзакции, запись под ревизией этой же транзакции
(гонка переключателя указателя, S79 R2). Один экземпляр — в `columns_catalog_provider` и
`revision_provider` (composition); Valkey не вводим.

События (R6): `source_catalog.cache_hit|miss` (`reason=new|revision_change`) — константами
`application/ports/tracer.py`, payload — ревизия и счётчики, без DSN/текстов исключений.
Prometheus-счётчики и дашборды — S82 (FR-11).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_source_snapshot.py -q -k cache
uv run pytest src/tests/unit/test_source_snapshot.py -q -k absent
make check
```

---

### Task 3: Отзыв грантов планёра (business-история) и роль ingest

Новая ревизия `src/migrations/business/versions/20261208_0002_revoke_planner_grants.py`
(`revision = "biz_0002_revoke_planner_grants"`, `down_revision = "biz_0001_baseline"`):
`REVOKE SELECT` на 7 бизнес-таблицах у `agent_planner`; `USAGE ON SCHEMA public` у роли
остаётся (в single это planner того же кластера — роль не дропать); `downgrade` возвращает
прежние `GRANT SELECT` (прецедент S74 R4). Применённые миграции не правятся (D-028).

Интроспекция/ingest после отзыва — под `AGENT_RO_DSN`; `INTROSPECTION_CONN_REFS={AGENT_RO_DSN}`,
`resolve_introspection_dsn` всегда возвращает agent_ro-DSN (R3; контракт внешнего источника —
только роль исполнителя, ADR-013 §4.4). `SourceGrantDrift` (R4): поля не меняются, референс —
исполнитель: `missing_select` = таблица, которую agent_ro не читает, `extra_visible` = видимое
сверх allowlist; по `current_user`, общий SQL с capability-check.

Порядок коммитов: адаптеры/кэш/переключение ingest — раньше миграции; каждый коммит
оставляет дерево консистентным (AGENTS.md). Канон — тем же коммитом, что код: ADR-013 §4a.7,
security §2.1, ADR-005, c4-l2, `application/ports/tracer.py`, ER не меняется (DCL).

Проверить: planner не видит бизнес-таблицы; snapshot-каталог работает; capability-check
(под agent_ro) не деградировал; обе топологии зелёные; `agent_source_*` для planner —
по-прежнему SELECT.

**✅ Самопроверка:**

```bash
make infra-migrate && make infra-split-migrate
uv run --env-file .env python -c "import os, psycopg; c=psycopg.connect(os.environ['AGENT_PLANNER_DSN']); c.execute('select 1 from orders limit 1')"   # ожидается InsufficientPrivilege
make check-topologies                      # single + split, ingest + новые тесты в SUBSET
grep -rn "AGENT_CATALOG_DSN" src scripts .env.example docs | head
```

## Критерии приёмки

- [x] Runtime читает колонки/ревизию только из снимка (обе топологии); live-адаптеров нет
- [x] Кэш A-lite инвалидируется сменой ревизии; отсутствие таблицы не залипает между ревизиями
- [x] `agent_planner` лишён SELECT на бизнес-таблицах; ingest/пробы работают под `agent_ro`
- [x] Нет снимка/пустой/сбой — fail-closed `RightsUnavailableError` с подсказкой ingest
- [x] `AGENT_CATALOG_DSN` удалён из Settings/env/compose/split-env; канон синхронен
- [x] `make check-topologies` зелёный (обе топологии, с ingest); `hw-06/**` не изменён
- [x] feat-037 остаётся `active`; продолжение в `progress.md`; отчёт/REVIEW-GATE/allowlist заполнены

## Ловушки

1. **Ветвление по топологии** (live в single, снимок в split) нарушает ADR-013 §4a.1: отзыв грантов — business-история и применяется в single, live там мёртв (0 строк → отказ). Путь один — снимок.
2. **Кэш без ревизии** — это stale навсегда; читайте текущую ревизию перед отдачей кэша и не отдавайте старый при сбое.
3. **Негативный кэш.** «Таблицы нет» при ревизии R1 не означает «нет при R2»; отсутствие не кэшируем вовсе — перепроверяем по снимку.
4. **После отзыва live-адаптеры мертвы.** Не оставляйте `PgColumnsCatalog`/`PgCatalogRevision` в runtime-пути: их удаление — часть Task 1 (R2).
5. **Роль ingest после отзыва.** Если ingest остался на `agent_planner`, следующий запуск упадёт; переключите `resolve_introspection_dsn` на `AGENT_RO_DSN` до применения миграции.
6. **`AGENT_CATALOG_DSN` — не мёртвая переменная.** Валидатор S72/S75 требует согласованности карты DSN; при удалении обновите `Settings`, `.env.example`, compose, `split-env.sh` и тесты.
7. **RLS на `agent_ro`.** Интроспекция метаданных RLS не блокирует, но `SELECT` строк — блокирует; не пытайтесь «читать данные для проверки».
8. **`check-topologies` и CI без ingest** пройдут по пустому снимку и упадут fail-closed (не «тихо зелено»), но snapshot-путь не протестируют — ingest в скрипте и CI обязателен.
9. **Кэш и многопроцессность.** In-process кэш у каждого воркера свой; это допустимо для A-lite, но не обещайте «единый кэш» — Valkey не вводить.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ violations → рулинги R1–R6 приняты и внесены в план: R1 снимок — единственный источник, режимов нет; R2 live-адаптеры удалить, снимковые — под planner-DSN; R3 интроспекция под agent_ro, `AGENT_CATALOG_DSN` удалить; R4 drift по исполнителю; R5 кэш-декоратор в infrastructure, fill в одной транзакции, негативного кэша нет; R6 события `source_catalog.cache_*` в S81. (architect canon-check 2026-12-07; ADR-013 §4a.1/§4.3/§5)
- REVIEW-GATE: ✅ Ready to merge (с фиксами) — ревью `6a507bf..d69ceea` (0C/1I/4M), Important I1 (полнота каталога при флипе ревизии) закрыт фикс-волной `4b17009` с bite-регрессом, Minor закрыты; `make check` 1580 passed, `check-topologies` single 99 / split 101.

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1 (каталог из снимка):** новый
    `infrastructure/persistence/snapshot_columns_catalog.py` — `SnapshotCatalogCache`
    (оба порта: `columns_catalog`/`revision`) + `PgSnapshotCatalogReader` (control
    plane под `AGENT_PLANNER_DSN`, одна `READ ONLY REPEATABLE READ` на fill);
    отсутствующая таблица — отсутствует (S33), нет снимка/пусто/сбой —
    `RightsUnavailableError` с подсказкой ingest. Live-адаптеры
    `PgCatalogRevision`/`PgColumnsCatalog` и их тесты удалены (R2); container
    собирает один экземпляр на оба порта; `AGENT_CATALOG_DSN` удалён из
    Settings/`.env.example`/compose/`split-env.sh`; `resolve_introspection_dsn` →
    `agent_ro` (R3); `SourceGrantDrift` — по исполнителю (R4).
  - **Task 2 (A-lite):** кэш `{revision: {table: cols}}`, ревизия на каждый
    вызов, смена — сброс, fill под ревизией транзакции; негативного кэша нет;
    события `source_catalog.cache_hit|miss` (`reason=new|revision_change|partial`,
    payload — ревизия и счётчики). 7 unit кэша + 3 integration (сверка с живой
    видимостью `agent_ro`, absent-таблица, fail-closed без current).
  - **Task 3 (гранты):** `biz_0002_revoke_planner_grants` — `REVOKE SELECT` на 7
    бизнес-таблицах у `agent_planner`, обратимый `downgrade` (re-GRANT);
    `test_planner_business_grants_revoked` (права + `information_schema` под
    `agent_ro`); parity-тест baseline возвращает обе истории к base.
  - **Инфраструктура:** `check-topologies.sh` и CI строят снимок до тестов
    (split — через `.env.split`); `test_catalog_revision.py` убран из SUBSET.
  - **Канон:** ADR-013 v1.8 §4a.7 (R1–R6), ADR-005 v1.13, security v2.11,
    c4-l2 v2.6, observability v1.18 (события), quality-document.
  - **Evidence:** `make check` EXIT=0 — 1580 passed/24 skipped (contracts 10/0);
    `make check-topologies` EXIT=0 — single 99+2skip, split 101 (с ingest);
    живой planner `select 1 from orders` → `InsufficientPrivilege` 42501; ingest
    под `agent_ro` — snapshot 385 no-op (`v1:07a97df0…`).
  - **Ревью S81 (fix-волна):** Important I1 — при флипе ревизии между пробой и
    заполнением кэш терял уже закэшированные запрошенные таблицы; фикс — повторное
    чтение ВСЕГО набора под ревизией заполнения + регрессионный тест
    `test_revision_flip_during_fill_returns_full_requested_set`. Minor: докстринги
    портов приведены к S81, аннотация ADR-013 §4a.5 R4 (`agent_ro`), тест пустого
    снимка (`_HAS_TABLES_SQL`) и пин `USAGE` у `agent_planner`.
  - **Коммит:** `d69ceea` (код+тесты+канон+миграция), далее фикс-волна ревью.
- Отклонения от плана:
  - `test_baseline_parity_with_legacy_chain` теперь откатывает обе истории до
    своих baseline (не только control): `biz_0002` — намеренное post-baseline
    расхождение с legacy-цепочкой, parity по контракту — только baseline.
  - `check-topologies` в split вызывает ingest с `.env.split` напрямую: make-цель
    `ingest-source-catalog` читает `.env` (single) и дала бы снимок чужого
    инстанса.
  - `test_catalog_revision.py` удалён из `SUBSET` вместе с адаптером (R2).
- Перенесено в другие сессии:
  - S82 — reconciliation «объявлено/физика/гранты», порог устаревания снимка,
    Prometheus-счётчики `source_catalog.cache_*` и дашборды (R6), закрытие
    feat-037 через `make verify-feature`.
