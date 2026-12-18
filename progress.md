# Session Progress Log

<!-- Журнал сессий агента. Обновлять Current State и Notes for Next Session в конце
     каждой сессии. Секции — только уникальные носители (D-043); заголовки не
     переименовывать — их ищут скрипты проверки. -->

## Current State

**Last Updated:** 2026-12-18

**Session ID:** S11003 (2026-12-18, снимок схемы, ingest и freshness), ветка `harness/split-minimum` от `milestone/target-arch`; предыдущая замороженная V5 — S99046; полная история — `solution/sessions.md` и `solution/sessions/archive/`.

**Active Feature:** нет (сессия без фичи; фичи feat-101+ заводятся при старте батча 2).

**Last commit:** `harness/split-minimum` — 964e0cf (снимок схемы `agent_schema_snapshot`, `make ingest-schema`, `SchemaFreshnessRunner`, перевод `columns_catalog`/DDL-знаний на снимок, снятие 15 `xfail`, docs sync, BL-101/102) + e8414bb (замечания ревью S11003) + коммит закрытия S11003. Замороженные baseline: `milestone/v5` (`e41a0fe`, HW-06 завершён) и `milestone/mvp` (`a542cd8`, split-платформа и MVP-обвес). На `harness/split-minimum` после S11003: `make check` с поднятой инфрой — 1566 passed / 16 skipped; с погашенной инфрой — 1431 passed / 151 skipped (EXIT=0).

**Где мы:** S11003 закрыта: control-миграция `ctrl_0002_schema_snapshot` (`agent_schema_snapshot`: `revision_hash`/`columns jsonb`/`ddl`/`taken_at`, `agent_planner` только SELECT); `domain/schema_fingerprint.py` (sha256 канонизированного среза `(table, position, column, type, nullable)`); `PgCatalogRevision` (живой срез business `information_schema.columns` под `AGENT_RO_DSN`) + `PgSchemaSnapshotStore`; `make ingest-schema` (`apps/ingest_schema.py` → composition) идемпотентен; `SchemaFreshnessRunner` в цепочке `answer_question` (`FSM → SchemaFreshnessRunner → GraphSyncRunner → TraceFinalizerRunner`) fail-closed `schema_stale`/`schema_snapshot_missing`/`schema_source_unavailable` с `make ingest-schema`; `PgPermissionStore.columns_catalog` и DDL-документы знаний читают снимок; 15 `xfail(strict)` сняты; живой `make index-knowledge` (324 документа) и `make sync-graph` (7 вершин/5 рёбер) на split-инфре; docs синхронизированы (ER v1.17, S00, security v2.9, ARCHITECTURE, observability v1.14, c4-l2 v2.10, c4-l3 v1.12, RISKS, ADR-005/013/014, AGENT-OPERATIONS, DECISIONS D-061).

## Blockers / Risks

- [ ] **Split-минимум — S11003 закрыта (батч 1 S11001–S11003 завершён):** следующий шаг по плану — gate батча и решение владельца о merge `harness/split-minimum` → `milestone/target-arch`, затем батч 2 (S11004–S11006, ReAct-каркас). Snapshot freshness fail-closed: перед прогоном нужен актуальный снимок (`make ingest-schema`), иначе `fail` с командой восстановления; `test_schema_ingest_db.py` временно меняет business-схему/гранты и восстанавливает снимок в `finally`; session-fixture `schema_snapshot_seeded` гоняет in-process ingest. Остаточные риски: BL-101 (потеря DDL-комментариев в снимке), BL-102 (ingest не переиндексирует знания/граф). Не тащить `single`-топологию, legacy stamp, полный `SourceCatalog`, edge CI gate, мультиисточники и лишние роли.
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
- **D-061** (2026-12-18, S11003): `agent_schema_snapshot` (`ctrl_0002_schema_snapshot`), `make ingest-schema` (чтение business под `AGENT_RO_DSN`, запись control сервисным `POSTGRES_DSN`), sha256 fingerprint и DDL из снимка; `SchemaFreshnessRunner` до прогона fail-closed (`make ingest-schema`); `columns_catalog`/DDL-знания из снимка; 15 `xfail` сняты; осознанные отклонения — потеря DDL-комментариев (BL-101) и ручная цепочка ingest→index-knowledge/sync-graph (BL-102).
- **D-054…D-057** (2026-12-15/16, V5): EntityResolver, кандидаты глоссария/fanout/clarify, снятие дублей S60/S61, BL-049 шаг 1 (`_orient_chain`/nullable-инвариант).
- Полный сжатый журнал — [DECISIONS.md](DECISIONS.md).

## Notes for Next Session

- **Старт:** следующая волна — gate батча 1 и батч 2 (`S11004`, ReAct-контракт/Tool Gateway/бюджеты) по `docs/plans/2026-12-18-target-architecture-plan.md`; предусловия: `solution/sessions/archive/S11003_session.md` существует, `make check` зелёный (инфра погашена); решение о merge `harness/split-minimum` → `milestone/target-arch` и ветке `feat-101-react-core` — по плану/владельцу; `architect` canon-check — до кода.
- **Порядок:** S11004 — контракт solve/наблюдение/финал, каталог инструментов, ToolGateway (схема/права/бюджет/аудит), счётчики шагов/итераций и политика M1; `agent_schema_snapshot` — источник `inspect_schema`/EntityResolver-схемы (S11007).
- **Инварианты:** `make check` зелёный на каждом шаге; с поднятой инфрой перед live-проверкой `make infra-up && make infra-migrate && make ingest-schema`; тесты seed-ят снимок через `schema_snapshot_seeded` (session fixture, in-process ingest); после изменения business-схемы — `make ingest-schema`, затем `make index-knowledge`/`make sync-graph`; ключи не печатать, реальный LLM-шлюз в тестах не вызывается.
- **Тесты/ловушки после S11003:** `agent_schema_snapshot` (`pg/public`) обязателен для `answer_question` (иначе fail `schema_snapshot_missing`); `schema_snapshot_seeded` в `src/tests/conftest.py` наполняет снимок; `test_schema_ingest_db.py` меняет business-схему/гранты и восстанавливает снимок в `finally`; `test_split_migrations.py` создаёт scratch-БД; `test_query_trace_writer.py`/`test_resolve_access.py`/`test_retry_cycle.py`/`test_clarify_resume.py`/`test_agent_api.py` используют снимок; `test_container_wiring.py` проверяет наличие `SchemaFreshnessRunner` в цепочке; `composition/knowledge_docs.py` больше не читает business-baseline (DDL из `snapshot.ddl`); BL-101/102 открыты. `make ingest-schema` идемпотентен по `revision_hash` (`taken_at` не меняется при повторе).
- **Окружение:** Windows/Git Bash, команды через `uv run`/`make`; без Docker БД-тесты скипаются; локальный `.env` — облачный шлюз для ручных проб. `docs/plans/2026-12-18-v5-to-mvp-port.md` — локальный рабочий инвентарь переноса (не часть целевого плана), добавлен в `.git/info/exclude`.
