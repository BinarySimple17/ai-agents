# S11002 — Две истории Alembic, роли и рубежи

Этап: целевая линия, батч 1 — split-минимум (ветка батча `harness/split-minimum` от `milestone/target-arch`) | Владелец: агент | Зависимости: S11001 | Оценка: 1.5 | Статус: ✅ 2026-12-18
Фичи: — (батч 1 целевой линии; фича feat-101+ заводится при старте батча)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

После S11001 есть два PostgreSQL-сервиса и валидируемая карта DSN, но схема по-прежнему создаётся одной legacy-историей `0001…0016` в control-БД, где лежат и бизнес-таблицы, и таблицы агента. Нужны **две независимые истории Alembic** и корректные роли/гранты, иначе split-контур нельзя безопасно запускать.

Скоуп:
1. **Control-история** `src/migrations/control/`: baseline-ревизия final-state V5-миграций control-объектов: `agent_*`, `settings_version`, права/роли/реестр/заявки/каталог, `agent_knowledge` (+pgvector/HNSW/FTS), `query_trace`/`agent_audit` (+append-only/views/`agent_analytics`), схема `auth`, eval-views, а также аддитивная V5-миграция `0016` (`display_name`/`description`/`aliases`/`entity_terms`/`is_noise` в `agent_data_sources`). Контрольные роли (`agent_planner`, `agent_trace`, `agent_analytics`, `auth_owner`, `registry_writer` при необходимости) создаются здесь create-if-absent, пароли — из `.env` (fail-fast, без дефолтов).
2. **Business-история** `src/migrations/business/`: baseline 7 бизнес-таблиц (`customers`, `campaigns`, `products`, `orders`, `order_items`, `employees`, `bonuses`), детерминированные демо-данные, RLS-политики V5 (по `app.allowed_tables` из identity скоупа; `REVOKE set_config` у PUBLIC/`agent_ro`), роль `agent_ro` create-if-absent с паролем `AGENT_RO_PASSWORD` и `GRANT SELECT` по allowlist на 7 таблиц. Дополнительные сервисные роли (`agent_ci_probe` и т.п.) не вводить.
3. **Миграционный runner:** `scripts/migrate.sh` применяет control-историю к `POSTGRES_DSN` и business-историю к `BUSINESS_POSTGRES_DSN` (два независимых `alembic upgrade head`); `make infra-migrate` вызывает его. Legacy-цепочку `src/migrations/versions/` убрать из активного рабочего дерева (она остаётся в git-истории и на замороженных ветках); правки применённых миграций не делаются — новые baseline-ревизии.
4. **Рубежи:** проверить/подтвердить второй замок `SET LOCAL transaction_read_only = on` в `PostgresExecutor` на business-БД (он уже есть в V5 — не дублировать, покрыть split-интеграционным тестом), read-only `agent_ro`, отсутствие DDL/DML-грантов, RLS by scope.
5. **Тесты:** unit на конфиг/истории (две независимые головы, control не создаёт бизнес-таблиц, business не создаёт `agent_*`); integration на живой инфре (fresh DB → оба `upgrade head` → схема/роли/гранты/RLS проверены, повторный запуск no-op); обновить существующие integration-тесты, ожидающие одну БД.

Зависимость от S11003: в split control-БД больше не содержит бизнес-таблиц, поэтому `PgPermissionStore.columns_catalog` (сейчас читает `information_schema` через control DSN) будет переведён на снимок схемы в S11003. В этой сессии не пытаться читать бизнес-таблицы из control-БД и не тащить полный `SourceCatalog`.

Сознательно НЕ делается:
- снимок схемы/ingest/freshness и адаптация `columns_catalog` (S11003);
- `single`-топология, legacy-stamp логика, `check-topologies`, `SourceCatalog`, edge CI gate;
- изменение FSM/валидатора/LLM-промптов; smoke-прогон агента на пустой бизнес-схеме не входит в приёмку этой сессии.

### Правила для исполнителя

1. Ветка батча `harness/split-minimum`; `milestone/v5` и `milestone/mvp` не трогать. Для образца baseline можно читать `milestone/mvp:src/migrations/control/...` и `milestone/mvp:src/migrations/business/...`, но переносить адресно, под final-state V5 (включая `0016`), без копирования лишних ролей/таблиц.
2. Пароли ролей — только `SecretStr`/`.env`/переменные окружения миграции; никаких дефолтных паролей в SQL/Python. `CREATE ROLE` — идемпотентно (`create-if-absent`) + `ALTER ROLE ... PASSWORD` из env.
3. Не редактировать применённые миграции; новая ветка начинает две новые истории. Не смешивать control/business DDL в одной ревизии.
4. Демо-данные и RLS — из V5-миграций (0003/0004/0011/0012) как источник фактов; не менять бизнес-схему/имена таблиц.
5. Тесты слоёв/import-linter не ломать; integration-тесты без инфры скипаются с понятной причиной, но при поднятой инфре обязаны пройти.

## Rulings ARCH-GATE (2026-12-18, canon-check architect: needs-decision)

1. **Точки входа Alembic:** `alembic.ini` (control) и `alembic-business.ini` (business) — по одному на историю; корневые legacy `src/migrations/env.py`, `src/migrations/versions/` и `src/migrations/script.py.mako` удаляются. `make infra-gateway-up` (Makefile) и `scripts/hw06-demo.sh` переводятся на `scripts/migrate.sh`; unit-тест запрещает голый `alembic upgrade head` вне `scripts/migrate.sh`.
2. **Legacy-том:** `scripts/migrate.sh` fail-closed: при наличии `public.alembic_version` без новой таблицы версий — отказ с инструкцией пересоздать том; автоматический `stamp` не делается (trap 4, без MVP-логики). Строка — в `docs/AGENT-OPERATIONS.md`.
3. **Окно S11002→S11003:** e2e с `*`-правами fail-closed by design (`columns_catalog` читает control-БД, бизнес-таблиц там нет); тесты, прямо проверяющие `columns_catalog`/доходящие до `validate_sql` с `*`-правами и падающие из-за окна, помечаются `xfail(strict=True, reason="S11003")` (не `skip`), остальные integration-тесты адаптируются под две БД.
4. **Роли:** control — ровно 5 (`agent_planner`, `agent_trace`, `registry_writer`, `agent_analytics`, `auth_owner`), business — 1 (`agent_ro`: `default_transaction_read_only=on`, `statement_timeout='30s'`, create-if-absent + `ALTER ROLE ... PASSWORD` из env, fail-fast). `REVOKE set_config`: control — FROM PUBLIC, business — FROM PUBLIC, agent_ro.
5. **Сиды по плоскостям:** control — демо-роли/права/реестр (final-state first-touch), `agent_data_sources` с `display_name`/`description`/`aliases` (0016), `u_boris`; business — 7 таблиц + детерминированные демо-данные + RLS (роль `agent_ro` создаётся до политик). Сиды control — в control baseline.
6. **Docs sync (same commit, Task 4):** обновить `docs/security.md` §2.1–2.2 (split-роли/истории, убрать «agent_planner на бизнес-таблицах»), `docs/prd.md` (не-цель №1 при реализации), `docs/ARCHITECTURE.md`, `docs/diagrams/er-data-model.md` (разбивка по плоскостям), `docs/diagrams/c4-l2`/`c4-l3`, `solution/sessions/S00_session.md`, ADR-003/ADR-005/ADR-013 — новой редакцией/статус-заметкой без переписывания истории.
7. **`/readyz` и `make check` с поднятой инфрой** — критерии приёмки S11002 (перенос из S11001); second-lock `SET LOCAL transaction_read_only = on` уже есть (`postgres_executor.py:197`) — не дублировать, покрыть split-интеграцией.

## Предусловия

- [x] S11001 закрыта: `test -f solution/sessions/archive/S11001_session.md` → exit 0
- [x] `make check` зелёный; рабочая ветка содержит S11001 (split compose/DSN/settings)
- [x] `docker compose ps` → control и business PostgreSQL healthy (для integration-самопроверки)
- [x] Сессия СТАРТУЕТ: статус в шапке → «◐ в работе», ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A)

## Задачи

### Task 1: Control и business baseline-ревизии

Создать `src/migrations/control/` и `src/migrations/business/` (`env.py`, `script.py.mako`, `versions/..._baseline.py`), `alembic.ini` (control, `alembic_version_control`) и `alembic-business.ini` (business, `alembic_version_business`); удалить корневые legacy `env.py`/`versions/`/`script.py.mako`. Control baseline — final-state V5 control-объектов + control-сиды (права/роли/реестр first-touch, `agent_data_sources` с metadata 0016, `u_boris`, 5 control-ролей); business baseline — 7 таблиц, демо-данные, RLS, роль `agent_ro` (создаётся до политик; read-only/timeout), гранты, `REVOKE set_config` в обеих историях. Роли — create-if-absent + `ALTER ROLE ... PASSWORD` из env (fail-fast). Убедиться, что control-история не содержит `CREATE TABLE customers/orders/...`, а business — `agent_*`/`query_trace`.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_split_migrations_config.py   # passed
uv run python -c "from pathlib import Path; print(sorted(p.name for p in Path('src/migrations/control/versions').glob('*.py')))"  # baseline-ревизия присутствует
```

### Task 2: Runner миграций и Makefile

Добавить `scripts/migrate.sh` (control → `POSTGRES_DSN`, business → `BUSINESS_POSTGRES_DSN`, печать целей без паролей; fail-closed на legacy-томе: `public.alembic_version` без новой таблицы версий → отказ с инструкцией), переключить `make infra-migrate`, `make infra-gateway-up` и `scripts/hw06-demo.sh` на него; убрать legacy `src/migrations/versions/` из активного дерева; обновить/добавить unit-тесты конфигурации Alembic (две головы, запрет голого `alembic upgrade head` вне `scripts/migrate.sh`, обновить `test_knowledge_sources.py`) и integration `test_split_migrations.py` (fresh DB: обе истории, повторный прогон no-op; проверка разделения объектов).

**✅ Самопроверка:**

```bash
make infra-up && make infra-migrate   # обе истории applied; повторный запуск no-op
uv run pytest -q src/tests/unit/test_split_migrations_config.py src/tests/integration/test_split_migrations.py   # passed (или skipped без инфры)
```

### Task 3: Роли, гранты, RLS и second-lock на split

Проверить миграционные гранты: `agent_ro` читает только 7 бизнес-таблиц (SELECT), не имеет DDL/DML/`set_config`; RLS применяет `app.allowed_tables` из `RunContext.scope`; запрос под `agent_ro` к business проходит, запись/DDL отклоняется (в т.ч. вторым замком `SET LOCAL transaction_read_only = on`). Второй замок в `PostgresExecutor` уже есть (`postgres_executor.py:197`) — не дублировать, покрыть split-интеграцией. Проверить, что control-роли не имеют грантов на business-объекты, и `/readyz` с поднятой инфрой. Адаптировать integration-тесты под две БД; тесты окна `columns_catalog` с `*`-правами — `xfail(strict=True, reason="S11003")`.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/integration/test_execute_sql.py -k "read_only or rls or agent_ro"   # passed при поднятой инфре
make check   # EXIT=0
```

### Task 4: Docs sync (ADR-013 §4.6, ruling 6)

Обновить `docs/security.md` §2.1–2.2, `docs/prd.md`, `docs/ARCHITECTURE.md`, `docs/diagrams/er-data-model.md`, `docs/diagrams/c4-l2*.md`, `docs/diagrams/c4-l3*.md`, `solution/sessions/S00_session.md`, ADR-003/ADR-005/ADR-013 (новая редакция/статус-заметка, история не переписывается), `docs/AGENT-OPERATIONS.md` (legacy-том fail-closed).

**✅ Самопроверка:**

```bash
grep -rn "src/migrations/versions\|agent_planner.*бизнес" docs solution/sessions/S00_session.md  # только исторические/ADR-контекст, нет ложных утверждений
```

## Критерии приёмки

- [x] Две независимые истории Alembic: control-baseline (V5 final-state + 0016) и business-baseline (7 таблиц + demo + RLS + `agent_ro`); legacy-цепочка не используется.
- [x] `make infra-migrate` применяет обе истории по своим DSN и идемпотентен; `make check` зелёный.
- [x] `agent_ro` read-only на business по allowlist, `SET LOCAL transaction_read_only = on` подтверждён split-тестом, RLS by scope работает; control-роли не имеют доступа к business.
- [x] В отчёте зафиксированы evidence миграций/ролей и явные skip, если Docker недоступен.

## Ловушки

1. **V5 `0016` — control-объект**: не потерять `display_name`/`description`/`aliases`/`entity_terms`/`is_noise` в control baseline; EntityResolver/глоссарий должны работать после split.
2. **Роли — кластерные объекты**: в split два разных кластера; `agent_ro` создаётся в business-истории, control-роли — в control; не рассчитывать на общий кластер и не вставлять `agent_ro` в control без нужды.
3. **RLS-политики V5** (`app.allowed_tables`/`app.user_id`) использовать как есть; не заменять на GRANT-based доступ. `REVOKE set_config` — в обеих историях по необходимости (в business точно).
4. **Legacy Alembic version table**: на существующих томах/стендах может остаться старая `alembic_version`, но чистая машина — критерий; не делать сложную stamp-логику из MVP.
5. **Integration-тесты V5** ожидают одну БД и `columns_catalog` из control: не «чинить» их чтением business-таблиц из control; пометить адаптацию к снимку для S11003.
6. **Пароли**: не хардкодить `agent_ro`/`postgres`; в тестах использовать env/фикстуры, DSN не печатать.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision → rulings 1–7 зафиксированы в «Rulings ARCH-GATE» (docs sync Task 4, все точки входа Alembic, legacy-том fail-closed, xfail(strict) окна columns_catalog, роли/сиды по плоскостям, /readyz+make check с инфрой); canon-check architect 2026-12-18
- REVIEW-GATE: ✅ With fixes — code-reviewer по диапазону e1510f2..03a0926: Important I-1..I-3 и Minor закрыты коммитом ad0f5a9 (dollar-quote для паролей с `$$` в `migrations/sql_safety.py`, `business_available`-гейты split-тестов, актуализация ссылок S00/ER, preflight `connect_timeout=5`, `raises=` у xfail, проверка actual `transaction_read_only`); после фиксов `make check` зелёный (infra up: 1503 passed / 19 skipped / 15 xfailed; infra down: 1394 passed / 143 skipped)

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Task 1: control baseline `src/migrations/control/versions/20261218_0001_control_baseline.py` (`ctrl_0001_baseline`: control-объекты final-state V5, `0016` metadata в `agent_data_sources`, `agent_knowledge`/FTS/HNSW, `query_trace`/`agent_audit` append-only, views, `auth`, control-сиды + `u_boris`, 5 control-ролей create-if-absent + `ALTER ROLE PASSWORD`, `REVOKE set_config` FROM PUBLIC); business baseline `src/migrations/business/versions/20261218_0001_business_baseline.py` (`biz_0001_baseline`: 7 таблиц + демо + RLS `agent_ro_allowed_tables` + `agent_ro` read-only/timeout + `REVOKE set_config` FROM PUBLIC, agent_ro); `alembic.ini`/`alembic-business.ini` + общий `migrations/alembic_env.py`, безопасный вывод цели `host:port/db` без пароля. Коммит 03a0926.
  - Task 2: `scripts/migrate.sh` (preflight `migrations.preflight` legacy-тома fail-closed → два `upgrade head` по своим DSN), переведены `Makefile infra-migrate`/`infra-gateway-up` и `scripts/hw06-demo.sh` (seed-check в business-postgres), legacy `src/migrations/versions/` удалена; unit `test_split_migrations_config.py` (6 тестов: две головы/версии, разделение DDL, роли/env fail-fast, describe_dsn, запрет голого alembic, legacy удалена), integration `test_split_migrations.py` (2 теста: fresh scratch-БД + роли/гранты/RLS/second-lock/идемпотентность; preflight legacy-тома).
  - Task 3: адаптированы integration-тесты под две БД (`test_infra_schema.py` переписан на control/business, `test_execute_sql`/`test_plan_joins_db`/`test_query_trace_writer` — control-объекты вне business; `test_vector_memory` удалён legacy-тест 0007); окно `columns_catalog` с `*`-правами — 15 тестов `xfail(strict=True, reason="S11003: columns_catalog переезжает на снимок схемы")`; `business_available` в conftest (BL-100 п.1 закрыт). Second-lock `PostgresExecutor` уже был (`postgres_executor.py:197`) — покрыт split-тестом (`test_role_default_drift_keeps_executor_read_only_lock` зелен).
  - Live: `make infra-up` → оба PostgreSQL Healthy; `make infra-migrate` → `[alembic:control] target 127.0.0.1:5432/agent`, `[alembic:business] target 127.0.0.1:5433/business`, обе истории `ctrl_0001_baseline`/`biz_0001_baseline`; повторный `make infra-migrate` — no-op; `make check` с поднятой инфрой — EXIT=0, 1503 passed / 19 skipped / 15 xfailed; `test_health_and_metrics_on_live_infra` (`/readyz` → postgres/valkey ok) — passed; second-lock/RLS/forged-GUC/read-only `test_execute_sql` — 4 passed; после `make infra-down` `make check` — EXIT=0, 1394 passed / 143 skipped.
  - Task 4 docs sync: `docs/security.md` v2.8, `docs/prd.md` §3, `docs/ARCHITECTURE.md`, `docs/diagrams/er-data-model.md` v1.16, `c4-l2` v2.9, `c4-l3` v1.11, `solution/sessions/S00_session.md`, `ADR-003` v2.4, `ADR-005` v1.10, `ADR-013` факт S11001–S11002, `docs/AGENT-OPERATIONS.md` (legacy-том fail-closed), `docs/quality-document.md`, `DECISIONS.md` D-060.
  - Ревью S11002 (ad0f5a9): `src/migrations/sql_safety.py` (`dollar_quote`/`sql_string_literal`) — пароли с `$$`/кавычкой не ломают DO-блок (unit-тест по всем ролям с паролем `pa$$word'; $q$`); `business_available` добавлен в split-гейты DSN-тестов (`test_execute_sql`, `test_plan_joins_db`, `test_eval_set`, `test_agent_api`, `test_auth_service`, `test_retry_cycle`, `test_query_trace_writer`); preflight с `connect_timeout=5`; `xfail` получили `raises=`; `test_split_migrations` проверяет фактический `current_setting('transaction_read_only') = 'on'` под `PostgresExecutor`; ссылки на legacy-гранты в S00/ER обновлены на control-baseline S11002.
- Отклонения от плана:
  - В V5 миграции `0016` у `agent_data_sources` реально только `display_name`/`description`/`aliases` (в тексте плана trap 1 упомянуты ещё `entity_terms`/`is_noise`) — перенесён фактический final-state V5, схема не расширялась (правило 4).
  - Legacy-специфичные integration-тесты (`test_vector_memory::test_migration_backfill_restores_list_from_content`, `test_infra_schema::test_migration_0010_downgrade_survives_noise_rows`) удалены вместе с удалённой legacy-цепочкой; их тесты-цели относятся к удалённым ревизиям 0007/0010.
  - `test_plan_joins_db`/`test_query_trace_writer`/`test_execute_sql` проверки «agent_ro не пишет в control-таблицы» переформулированы под split: control-таблиц в business-БД нет, а запись в business под `agent_ro` запрещена read-only (вместо ожидания privilege-ошибки на несуществующей таблице).
- Перенесено в другие сессии:
  - S11003: снимок схемы в control (`agent_schema_snapshot`), ingest CLI/freshness fail-closed, перевод `columns_catalog` и DDL/знаний на снимок; снять 15 `xfail(strict)`-меток окна.
  - BL-100 (п.1 закрыт в S11002; п.2–3 открыты: нормализация loopback-алиасов DSN, значения `pg_isready` из `.env` в Makefile).
