# Session Progress Log

<!-- Журнал сессий агента. Обновлять Current State и Notes for Next Session в конце
     каждой сессии. Секции — только уникальные носители (D-043); заголовки не
     переименовывать — их ищут скрипты проверки. -->

## Current State

**Last Updated:** 2026-12-18

**Session ID:** S11001 (2026-12-18, split-инфраструктура и DSN), ветка `harness/split-minimum` от `milestone/target-arch`; предыдущая замороженная V5 — S99046; полная история — `solution/sessions.md` и `solution/sessions/archive/`.

**Active Feature:** нет (сессия без фичи; фичи feat-101+ заводятся при старте батча 2).

**Last commit:** `harness/split-minimum` — db7a37a (split compose/DSN/Settings/tests/docs) + 7528013 (замечания ревью) + коммит закрытия S11001. Замороженные baseline: `milestone/v5` (`e41a0fe`, HW-06 завершён) и `milestone/mvp` (`a542cd8`, split-платформа и MVP-обвес). На V5 baseline `make check`: 1489 passed / 1 skipped; на `harness/split-minimum` после S11001: 1387 passed / 142 skipped (инфра погашена).

**Где мы:** S11001 закрыта: в compose control `postgres` (pgvector, 5432) и `business-postgres` (`postgres:17`, 5433), `.env.example`/`Makefile` синхронизированы; `Settings.business_postgres_dsn` (SecretStr, required) + fail-fast split-валидатор DSN (endpoint внутри плоскости, разные `host:port` между control/business); тесты `test_split_settings.py`/`test_compose_split.py` и обновлённые фикстуры; синхронизированы ARCHITECTURE/security/S00/ADR-003-указатель/c4-l2/l3. Следующая — S11002 (две истории Alembic, роли/гранты/RLS, `scripts/migrate.sh`/`make infra-migrate`, second-lock).

## Blockers / Risks

- [ ] **Split-минимум — S11001 закрыта, дальше S11002:** две истории Alembic, роли/гранты/RLS, `scripts/migrate.sh`, second-lock. Между S11001 и S11002 стенд не исполняет бизнес-SQL/`/readyz` by design (роль `agent_ro` и бизнес-схема — миграция S11002); `make check` с поднятой инфрой до S11002 закономерно красный — baseline держать с погашенной инфрой (`make infra-down`). Не тащить `single`-топологию, полный `SourceCatalog`, edge CI gate, мультиисточники и лишние роли.
- [ ] **ReAct-ядро ещё не начато:** не возвращать `AGENT_MODE=pipeline|react` и старый pipeline в основной путь; ReAct — единственный solve-путь, переходы/лимиты/терминальность — на коде; ACL-leak = 0.
- [ ] **Ключи LLM/эмбеддера:** только в `.env` (gitignored), в код/логи не попадают; облачный шлюз и модели настроены в `.env` (D-020).
- [ ] **Открытые хвосты замороженной V5 (не чинить в target без решения):** BL-049 шаг 2 (звёзды/деревья ≥2 `left`), BL-062 (сверка колонок с каталогом), BL-096 (fanout guard в валидаторе), BL-097 (`hw-06/**` устарели после S99045).
- [ ] `.docs/` — READ ONLY (D-011); `.docs/arch/` заморожен (D-007). Ветки `milestone/v5` и `milestone/mvp` не изменяются и не мержатся в target.

## Decisions Made

- **ADR-014** (2026-12-18): FSM + ReAct — ReAct solve-ядро и Tool Gateway внутри управляющего FSM; один основной путь; безопасность/лимиты/терминальность на коде.
- **ADR-013 v2** (2026-12-18): целевое ответвление стартует сразу в split-топологии; перенос минимального контура из замороженного MVP до кода ReAct (ADR-014 §4.6.1).
- **D-058** (2026-12-18): сессии целевой линии — `S11NNN` с `S11001`; план батчей — `docs/plans/2026-12-18-target-architecture-plan.md`.
- **D-059** (2026-12-18, S11001): split DSN-карта — `business_postgres_dsn` required + в `x-app-env`; fail-fast `Settings` (endpoint внутри плоскости, разные `host:port` между control/business; ошибки без пароля); `AGENT_RO_DSN`/`BUSINESS_POSTGRES_DSN` — business, control-производные (`agent_planner_dsn`/`auth_owner_dsn`/`agent_analytics_dsn`) — control.
- **D-054…D-057** (2026-12-15/16, V5): EntityResolver, кандидаты глоссария/fanout/clarify, снятие дублей S60/S61, BL-049 шаг 1 (`_orient_chain`/nullable-инвариант).
- Полный сжатый журнал — [DECISIONS.md](DECISIONS.md).

## Notes for Next Session

- **Старт:** следующая сессия — `S11002` (батч 1, две истории Alembic, роли и рубежи) на той же ветке `harness/split-minimum`; предусловия: `solution/sessions/archive/S11001_session.md` существует, `make check` зелёный (инфра погашена). `architect` canon-check — до кода.
- **Порядок:** S11002 (`src/migrations/control` + `src/migrations/business` baselines из final-state V5 + `0016`, `scripts/migrate.sh`/`make infra-migrate`, роли/гранты/RLS/демо, second-lock, обновить legacy integration-тесты под две БД) → S11003 (снимок схемы в control, ingest CLI, freshness fail-closed `stale`).
- **Инварианты:** `make check` зелёный на каждом шаге (с инфрой — после S11002, на время живой проверки `make infra-up` → проверки → `make infra-down`); реальный LLM-шлюз в тестах не вызывается; ключи не печатать. Локальный `.env` уже содержит `BUSINESS_POSTGRES_*`/`BUSINESS_POSTGRES_DSN` и `AGENT_RO_DSN` на 5433/business (не коммитится).
- **Тесты/ловушки после S11001:** `test_settings.py::test_agent_planner_dsn_swaps_credentials` переопределяет и `AGENT_TRACE_DSN` (split-валидатор); `test_query_trace_writer.py` fail-open моделирует неверным паролем на control-endpoint (подмена порта нарушает split-карту); integration-тесты V5 всё ещё ожидают одну БД/бизнес-таблицы в control — адаптация в S11002.
- **Окружение:** Windows/Git Bash, команды через `uv run`/`make`; без Docker БД-тесты скипаются; локальный `.env` — облачный шлюз для ручных проб. `docs/plans/2026-12-18-v5-to-mvp-port.md` — локальный рабочий инвентарь переноса (не часть целевого плана), добавлен в `.git/info/exclude`.
