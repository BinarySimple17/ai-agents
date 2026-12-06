# S70 — BL-067 волна 0 (0.1 + проводка 0.4): scope схемы из конфига, CatalogRevision к каталогу

Этап: V6 (выпускная) — волна 0 BL-067 | Владелец: агент | Зависимости: S69 (P), S68 | Оценка: 1,5 | Статус: ✅ 2026-12-06
Фичи: feat-036 — BL-067 волна 0+1: антисцепки, карта DSN, две истории Alembic, реестр источников, split-стенд; их dependencies уже в passing
Роль по фиче: продолжает feat-036 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Исполнитель — ИИ-агент. Сессия — **первая сессия батча S70–S76** (план
[docs/plans/v6-db-separation-and-hw-safety.md](../../docs/plans/v6-db-separation-and-hw-safety.md) §4,
ADR-013 §4/§4a, D-048). Волна 0 — дешёвые антисцепки перед картой DSN и двумя историями Alembic.

**Сознательно НЕ делается:** кэш каталога (A-lite — волна 2, п. 2.6); `SourceCatalog`/ingest/
reconciliation (волна 2); две истории Alembic и DSN-карта (S72–S73); правки `hw-01…hw-06`
(D-037) и `milestone/v5`; отзыв грантов планёра (2.6).

### Правила для исполнителя

1. Ветка — `feat-036-scope-catalog` от `feature/db-separate` (после S69); merge — в `feature/db-separate` (в `milestone/mvp` — только после полного завершения разделения, D-049); `milestone/v5` и `hw-*` не трогать.
2. Домен схемы не читает env: `Settings` — единственная точка чтения конфига, домен получает
   allowlist схемы **аргументом** (ADR-005 §4, S00-7); не расширять сигнатуру `validate_sql`
   без проведения аргумента через сервис/узел/фабрику.
3. `CatalogRevision` — только проводка готового порта S47: адаптер A′ (`information_schema.columns`
   под ролью каталога), без кэша и без `pg_catalog`-пробы (R5; пин режима видимости).
4. Миграции не создаются; `agent_permissions.schema_name='public'` не расширяется до multi-schema
   (это волна 2/3) — меняется только источник значения (конфиг → SQL-параметр).
5. ARCH-GATE — до первого код-коммита: canon-check архитектора по ADR-005 §4, ADR-013 и плану S70.

## Предусловия

- [x] S69 закрыта (P, теги/ADR-013 §4a/baseline): `grep -c '^| S69 |.*✅' solution/sessions.md` → `1`
- [ ] `make check` зелёный (baseline репозитория)
- [x] Фичи-зависимости feat-036 (`feat-002`, `feat-005`, `feat-011`, `feat-013`) в state=passing
- [x] `feat-036` активирована в первый день: `state: active` в `feature_list.json` (иначе verify-feature на S76 даст BLOCKED)
- [x] Инфра для живой проверки: `make infra-up` → контейнеры healthy (тесты без инфры скипаются)
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода

## Задачи

### Task 1: 0.1 — scope схемы мира из конфига

Добавить в `config/settings.py` настройку схемы мира (имя с комментарием «почему»; дефолт
`public`). `Public`-константа домена остаётся дефолтом/контрактом, но проверка схемы в
`domain/sql_validation.py` (`_check_tables` / `PUBLIC_SCHEMA`) получает **allowlist схем
аргументом**; `PgPermissionStore` SQL-фильтры `schema_name='public'`/`table_schema='public'`
параметризуются значением из Settings (SQL-параметр, не f-string). Провести значение через
`ValidateSqlService`/`make_validate_sql_node`/composition; домен env не читает.

**✅ Самопроверка:**

```bash
grep -n "schema" src/text_to_sql_agent/config/settings.py | head       # настройка есть
grep -n "allowed_schemas\|schema_scope" src/text_to_sql_agent/domain/sql_validation.py  # параметр, не env
uv run pytest src/tests/unit/test_validate_sql.py -q                   # зелёный
make infra-up && uv run pytest src/tests/integration/test_resolve_access.py -q  # зелёный
```

---

### Task 2: 0.4 — проводка `CatalogRevision` к каталогу

Реализовать адаптер A′ порта S47 (`application/ports/catalog_revision.py`): хэш
`information_schema.columns` в скоупе `data_catalog()` под **той же ролью и схемой**, что
`columns_catalog` (планировщик); 0 строк — `RightsUnavailableError`, не `md5('')`; без TTL
и без кэша. Инъекция — в `composition/container.py` (единственное место сборки), фейк — в
`src/tests/unit/fakes.py`. Подключить к пути чтения каталога: при чтении каталога колонок в
`validate_sql` (звёздные права) ревизия попадает в событие трейса (`catalog.revision`) —
это и есть «подключён к каталогу»; поведение валидации не меняется. Добавить тест
«GRANT отозван → ревизия изменилась» (integration, живая БД и роль планировщика).

**✅ Самопроверка:**

```bash
grep -rn "information_schema.columns" src/text_to_sql_agent/infrastructure/persistence/*.py | head
grep -n "class PgCatalogRevision" src/text_to_sql_agent/infrastructure/persistence/*.py   # адаптер
uv run pytest src/tests/unit/test_pg_catalog_revision.py -q
make infra-up && uv run pytest src/tests/integration/test_catalog_revision.py -q          # GRANT-дрейф кусает
```

---

### Task 3: Сборка и канон

`./init.sh` зелёный; правки только в том же коммите: `docs/ARCHITECTURE.md` (если затронут
контракт стыка), `docs/diagrams/er-data-model.md` — не требуется, если схема не меняется;
комментарии Settings/порта — синхронно. Отчёт по сессии + REVIEW-GATE.

**✅ Самопроверка:**

```bash
./init.sh          # exit 0
git status --short -- hw-01 hw-02 hw-03 hw-04 hw-05 hw-06   # пусто
```

## Критерии приёмки

- [x] Scope схемы — из Settings, домен получает allowlist аргументом; `public` остаётся дефолтом
- [x] `PgPermissionStore` SQL-фильтры схемы параметризованы; непубличная схема — deny, не подстановка
- [x] Адаптер `CatalogRevision` (A′) собран в composition, ревизия видна в трейсе при чтении каталога
- [x] Тест «GRANT отозван → хэш изменился» красный на до-фиксовом адаптере и зелёный после
- [x] Кэш каталога не строится (A-lite — волна 2); `pg_catalog`-проба отсутствует
- [x] `hw-06/**` не изменён; `./init.sh` зелёный; отчёт и гейты заполнены
- [x] Фича передана: feat-036 остаётся `active` с allowlist (`bash scripts/clean-state-check.sh . feat-036`), продолжение в `progress.md`

## Ловушки

1. **Домен не читает env:** добавление `os.environ`/`Settings` в `domain/` — нарушение границы
   слоёв (lint-imports упадёт); значение приходит аргументом через сервис.
2. **`information_schema` фильтруется привилегиями, `pg_catalog` — нет:** ревизия обязана
   считаться под ролью каталога и в том же скоупе, иначе тихий stale (R5).
3. **0 строк в скоупе** — `RightsUnavailableError`, а не `md5('')`: «пустой каталог = дефект стыка» (S00-8).
4. **Не строить кэш «заодно»:** A-lite — волна 2; ключ кэша без reconciliation даст ложные галлюцинации.
5. **Фейки:** каждый новый порт получает фейк в `ut/fakes.py`; тесты wiring (`test_container_wiring.py`) пинят инъекцию.
6. **`make infra-up` на занятом стенде** идемпотентен; `docker compose down -v` запрещён (D-048/план §2.2).

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ canon-check 2026-12-06 (needs-decision → rulings закрыты до кода): blocker — непубличная `WORLD_SCHEMA` → отказ сборки composition (исполнитель не квалифицирует таблицы/search_path) + тест; warnings — доменный deny-list системных схем (`pg_*`, `information_schema`, `auth`) главнее allowlist + adversarial-тест; Settings-скаляр, узел/сервис получают ровно одно значение обязательным аргументом; сбой пробы `CatalogRevision` → дефект `catalog_unavailable` (не глотается), проба только в '*'-сцене; событие `catalog.revision` с константами `EVENT_CATALOG_REVISION`/`PAYLOAD_CATALOG_REVISION` + строка реестра observability v1.16; wiring-пин: `PgPermissionStore` и `PgCatalogRevision` — один planner-DSN и одна схема Settings. Evidence: `docs/adr/ADR-013-db-separation.md` §4.3 (R5/A′), `docs/adr/ADR-005-rbac-as-data.md` §4, `docs/observability.md` (реестр v1.16), `src/tests/unit/test_container_wiring.py` (пины сборки).
- REVIEW-GATE: ✅ code-reviewer 2026-12-06 «With fixes» 0C/1I/4M по `2b37886..9a0e7a1` → fix-волна `265307f` (I-1: unit-тесты `PgPermissionStore` с fake-соединением пинят schema-параметр; minors — `star_tables_count`, `WORLD_SCHEMA` в `x-app-env`, quality-формулировка, путь самопроверки) → scoped re-review «Ready to merge: Yes» 0C/0I по `9a0e7a1..265307f` (итог `2b37886..265307f`).

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1 (0.1):** `Settings.world_schema` (скаляр, дефолт `public`, нормализация lower/trim, пустое — fail-fast) + `.env.example`; домен `validate_sql(..., allowed_schemas=...)` (дефолт домена `{PUBLIC_SCHEMA}`), доменный deny-list `DENIED_SCHEMAS` (`pg_catalog`, `information_schema`, `auth`) и префикс `pg_*` главнее allowlist; `ValidateSqlService.validate`/`make_validate_sql_node` получают **обязательный** аргумент; `PgPermissionStore` — `schema_name`/`table_schema` через SQL-параметр (не f-string); composition передаёт ровно одно значение Settings; непубличная `WORLD_SCHEMA` — отказ сборки (canon-check blocker) + тест.
  - **Task 2 (0.4):** `PgCatalogRevision` (A′): `md5(string_agg(...))` по `information_schema.columns` в скоупе `agent_data_sources` под planner-DSN и схемой Settings; `pg_catalog` не используется; 0 строк/сбой → `RightsUnavailableError`; без кэша/TTL. Проводка в composition: инъекция `catalog_revision`, общий DSN/схема с `PgPermissionStore`, проба ровно в '*'-сцене `validate_sql` → событие `catalog.revision` (`PAYLOAD_CATALOG_REVISION`), вердикт не меняет; сбой пробы → дефект `catalog_unavailable`. Фейк `FakeCatalogRevision` + wiring-пины; docs: observability v1.16, quality, D-050.
  - **Тесты/верификация:** `./init.sh` EXIT=0 — **1443 passed, 1 skipped** (contracts 10/0, guard self-test OK); +25 unit (1236 суммарно) и +3 integration. Bite-тест `test_grant_revoke_changes_revision` (живой PG: REVOKE `campaigns` → хэш изменился, GRANT восстановлен) — на `pg_catalog`-пробе не кусался бы. Bite-тест параметризации схемы — `TestWorldSchemaParameterization` (fake-соединение: `params[0]` — схема, не литерал `'public'`). Замер стоимости пробы: 13,5–17,7 ms (медиана ≈15,5 ms) на '*'-визит — против NFR-1 SQL-канала 30 s шум, но это лишнее соединение планировщика (A-lite/волна 2 может сократить).
  - **Ревью:** code-reviewer «With fixes» 0C/1I/4M (`2b37886..9a0e7a1`) → fix-волна `265307f` (I-1 регресс-тест параметризации схемы; minors: `star_tables_count`, `WORLD_SCHEMA` в compose `x-app-env`, quality-формулировка, путь самопроверки) → scoped re-review «Ready to merge: Yes» 0C/0I (`9a0e7a1..265307f`).
- Отклонения от плана:
  - Unit-тест адаптера назван `test_pg_catalog_revision.py` вместо `test_catalog_revision.py`: pytest падал на коллизии одинаковых basenames unit/integration без `__init__.py`; интеграционный файл сохранил ожидаемое имя.
  - `allowed_schemas` на узле/сервисе сделан обязательным (ruling canon-check): дефолт `{PUBLIC_SCHEMA}` остался только в домене.
  - Событие `catalog.revision` пишется только при наличии tracer (prod-контур всегда); сбой пробы не глотается — дефект, как предписал canon-check.
- Перенесено в другие сессии:
  - S71 — остаток волны 0 (`ds_id`/scope каталога, отдельный порт `columns_catalog`); feat-036 остаётся `active`.
  - Снятие fail-fast непубличной схемы — волна, которая квалифицирует исполнителя (`search_path`/квалификация таблиц); до неё `WORLD_SCHEMA=public` — контракт.
  - A-lite/кэш каталога и снимок — волна 2 (план §4); ревизия уже пишется в трейс как будущий ключ.
