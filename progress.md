# Session Progress Log

<!-- Журнал сессий агента. Обновлять Current State и Notes for Next Session в конце
     каждой сессии. Секции — только уникальные носители (D-043); заголовки не
     переименовывать — их ищут скрипты проверки. -->

## Current State

**Last Updated:** 2026-12-18

**Session ID:** S11002 (2026-12-18, две истории Alembic, роли и рубежи), ветка `harness/split-minimum` от `milestone/target-arch`; предыдущая замороженная V5 — S99046; полная история — `solution/sessions.md` и `solution/sessions/archive/`.

**Active Feature:** нет (сессия без фичи; фичи feat-101+ заводятся при старте батча 2).

**Last commit:** `harness/split-minimum` — 03a0926 (две истории Alembic/control+business, роли/RLS, scripts/migrate.sh, docs sync) + ad0f5a9 (замечания ревью S11002) + коммит закрытия S11002. Замороженные baseline: `milestone/v5` (`e41a0fe`, HW-06 завершён) и `milestone/mvp` (`a542cd8`, split-платформа и MVP-обвес). На `harness/split-minimum` после S11002: `make check` с погашенной инфрой — 1394 passed / 143 skipped; с поднятой инфрой — 1503 passed / 19 skipped / 15 xfailed (окно columns_catalog S11003).

**Где мы:** S11002 закрыта: две независимые истории Alembic (`src/migrations/control` → `POSTGRES_DSN`/`alembic_version_control`, `src/migrations/business` → `BUSINESS_POSTGRES_DSN`/`alembic_version_business`), control baseline — V5 final-state control-объектов + `0016` metadata + 5 control-ролей + сиды; business baseline — 7 таблиц + демо + RLS `agent_ro_allowed_tables` + `agent_ro` (read-only/timeout) + `REVOKE set_config`; `scripts/migrate.sh` (`make infra-migrate`, `infra-gateway-up`, `hw06-demo.sh`) с fail-closed preflight legacy-тома; legacy `src/migrations/versions/` удалена; `/readyz` и second-lock `SET LOCAL transaction_read_only = on` подтверждены split-тестами; docs синхронизированы (security/prd/ARCHITECTURE/ER/c4/S00/ADR-003/005/013/AGENT-OPERATIONS). Следующая — S11003 (снимок схемы в control, ingest CLI, freshness fail-closed, перевод `columns_catalog` и DDL-знаний на снимок).

## Blockers / Risks

- [ ] **Split-минимум — S11002 закрыта, дальше S11003:** между S11002 и S11003 `columns_catalog` читает control `information_schema` (бизнес-таблиц там нет) → `*`-права fail-closed, e2e с `*`-правами отклоняется by design; 15 интеграционных тестов помечены `xfail(strict=True, reason="S11003: columns_catalog переезжает на снимок схемы")` — снять после перевода на снимок. `make check` с погашенной инфрой — baseline; не тащить `single`-топологию, legacy stamp, полный `SourceCatalog`, edge CI gate, мультиисточники и лишние роли.
- [ ] **Legacy-том:** `scripts/migrate.sh` fail-closed на `public.alembic_version` без новой таблицы версий (инструкция пересоздать локальный том; автоматический stamp не поддерживается) — правило в `docs/AGENT-OPERATIONS.md`.
- [ ] **ReAct-ядро ещё не начато:** не возвращать `AGENT_MODE=pipeline|react` и старый pipeline в основной путь; ReAct — единственный solve-путь, переходы/лимиты/терминальность — на коде; ACL-leak = 0.
- [ ] **Ключи LLM/эмбеддера:** только в `.env` (gitignored), в код/логи не попадают; облачный шлюз и модели настроены в `.env` (D-020).
- [ ] **Открытые хвосты замороженной V5 (не чинить в target без решения):** BL-049 шаг 2 (звёзды/деревья ≥2 `left`), BL-062 (сверка колонок с каталогом), BL-096 (fanout guard в валидаторе), BL-097 (`hw-06/**` устарели после S99045).
- [ ] `.docs/` — READ ONLY (D-011); `.docs/arch/` заморожен (D-007). Ветки `milestone/v5` и `milestone/mvp` не изменяются и не мержатся в target.

## Decisions Made

- **ADR-014** (2026-12-18): FSM + ReAct — ReAct solve-ядро и Tool Gateway внутри управляющего FSM; один основной путь; безопасность/лимиты/терминальность на коде.
- **ADR-013 v2** (2026-12-18): целевое ответвление стартует сразу в split-топологии; перенос минимального контура из замороженного MVP до кода ReAct (ADR-014 §4.6.1).
- **D-058** (2026-12-18): сессии целевой линии — `S11NNN` с `S11001`; план батчей — `docs/plans/2026-12-18-target-architecture-plan.md`.
- **D-059** (2026-12-18, S11001): split DSN-карта — `business_postgres_dsn` required + в `x-app-env`; fail-fast `Settings` (endpoint внутри плоскости, разные `host:port` между control/business; ошибки без пароля); `AGENT_RO_DSN`/`BUSINESS_POSTGRES_DSN` — business, control-производные (`agent_planner_dsn`/`auth_owner_dsn`/`agent_analytics_dsn`) — control.
- **D-060** (2026-12-18, S11002): две независимые истории Alembic (`control`/`business` + свои `version_table`), `scripts/migrate.sh` с preflight legacy-тома (без stamp/single); control — 5 ролей и control-сиды/каталог 0016, business — 7 таблиц/демо/RLS/`agent_ro`; окно `columns_catalog` до S11003 fail-closed (xfail strict).
- **D-054…D-057** (2026-12-15/16, V5): EntityResolver, кандидаты глоссария/fanout/clarify, снятие дублей S60/S61, BL-049 шаг 1 (`_orient_chain`/nullable-инвариант).
- Полный сжатый журнал — [DECISIONS.md](DECISIONS.md).

## Notes for Next Session

- **Старт:** следующая сессия — `S11003` (батч 1, ингест схемы и контроль актуальности) на той же ветке `harness/split-minimum`; предусловия: `solution/sessions/archive/S11002_session.md` существует, `make check` зелёный (инфра погашена). `architect` canon-check — до кода.
- **Порядок:** S11003 — миграция `agent_schema_snapshot` в control-истории (`src/migrations/control/versions/`), ingest CLI (`make ingest-schema`) под `AGENT_RO_DSN` read-only → upsert в control, freshness fail-closed (`revision_hash`/`stale`), перевод `columns_catalog` и DDL-знаний (`composition/knowledge_docs.py`) на снимок; снять 15 `xfail(strict)`-меток окна.
- **Инварианты:** `make check` зелёный на каждом шаге (с погашенной инфрой baseline; на время живой проверки `make infra-up` → `make infra-migrate` → проверки → `make infra-down`); реальный LLM-шлюз в тестах не вызывается; ключи не печатать. Локальный `.env` содержит `BUSINESS_POSTGRES_*`/`BUSINESS_POSTGRES_DSN`, `AGENT_RO_DSN` на 5433/business (не коммитится).
- **Тесты/ловушки после S11002:** `test_split_migrations_config.py` запрещает голый `alembic upgrade head` вне `scripts/migrate.sh`; `scripts/migrate.sh` на legacy-томе (`alembic_version` без новой `alembic_version_*`) отказывает с инструкцией пересоздать локальный том (`docker compose down -v` — удаляет данные, только по согласованию); `test_split_migrations.py` создаёт scratch-БД; `business_available` в conftest проверяет 5433; 15 `xfail(strict)` — `test_agent_api`, `test_clarify_resume`, `test_query_trace_writer`, `test_resolve_access`, `test_retry_cycle`; `test_plan_joins_db`/`test_query_trace_writer`/`test_execute_sql` проверяют отсутствие control-таблиц в business; `composition/knowledge_docs.py` читает DDL из `src/migrations/business/versions/20261218_0001_business_baseline.py`; тесты legacy 0007/0010 удалены вместе с цепочкой.
- **Окружение:** Windows/Git Bash, команды через `uv run`/`make`; без Docker БД-тесты скипаются; локальный `.env` — облачный шлюз для ручных проб. `docs/plans/2026-12-18-v5-to-mvp-port.md` — локальный рабочий инвентарь переноса (не часть целевого плана), добавлен в `.git/info/exclude`.
