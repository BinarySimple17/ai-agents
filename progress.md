# Session Progress Log

<!-- Журнал сессий агента. Обновлять Current State и Notes for Next Session в конце
     каждой сессии. Секции — только уникальные носители (D-043); заголовки не
     переименовывать — их ищут скрипты проверки. -->

## Current State

**Last Updated:** 2026-12-18

**Session ID:** последняя закрытая на линии V5 — S99046 (2026-12-16, BL-049 шаг 1, D-057); полная история — `solution/sessions.md` и `solution/sessions/archive/`. Целевая линия — `milestone/target-arch`, нумерация сессий `S11NNN` (D-058), следующая — `S11001`.

**Active Feature:** нет. На целевой линии фичи заводятся при старте батча (план: feat-101+); estados-машина feature_list.json не менялась.

**Last commit:** ветка `milestone/target-arch` — ADR-014/013, план батчей и нумерация S11NNN (см. `git log -5`). Замороженные baseline: `milestone/v5` (`e41a0fe`, HW-06 завершён) и `milestone/mvp` (`a542cd8`, split-платформа и MVP-обвес). На V5 baseline `make check`: 1489 passed / 1 skipped.

**Где мы:** ДЗ-06 завершено. Принята целевая архитектура FSM + ReAct (ADR-014), split-БД с первого коммита (ADR-013 v2), минимальный достаточный контур split (§4.6.1). Создана ветка `milestone/target-arch` от V5, оформлен план батчей [docs/plans/2026-12-18-target-architecture-plan.md](docs/plans/2026-12-18-target-architecture-plan.md): батч 1 — split-минимум (`S11001`–`S11003`), затем каркас ReAct, инструменты/clarify, eval/A-B.

## Blockers / Risks

- [ ] **Split-минимум ещё не реализован:** первая задача — `S11001`; переносить только достаточный минимум (две БД/DSN, две истории Alembic, `agent_ro`/read-only, один текущий снимок схемы + freshness, простой ingest). Не тащить `single`-топологию, полный `SourceCatalog`, edge CI gate, мультиисточники и лишние роли.
- [ ] **ReAct-ядро ещё не начато:** не возвращать `AGENT_MODE=pipeline|react` и старый pipeline в основной путь; ReAct — единственный solve-путь, переходы/лимиты/терминальность — на коде; ACL-leak = 0.
- [ ] **Ключи LLM/эмбеддера:** только в `.env` (gitignored), в код/логи не попадают; облачный шлюз и модели настроены в `.env` (D-020).
- [ ] **Открытые хвосты замороженной V5 (не чинить в target без решения):** BL-049 шаг 2 (звёзды/деревья ≥2 `left`), BL-062 (сверка колонок с каталогом), BL-096 (fanout guard в валидаторе), BL-097 (`hw-06/**` устарели после S99045).
- [ ] `.docs/` — READ ONLY (D-011); `.docs/arch/` заморожен (D-007). Ветки `milestone/v5` и `milestone/mvp` не изменяются и не мержатся в target.

## Decisions Made

- **ADR-014** (2026-12-18): FSM + ReAct — ReAct solve-ядро и Tool Gateway внутри управляющего FSM; один основной путь; безопасность/лимиты/терминальность на коде.
- **ADR-013 v2** (2026-12-18): целевое ответвление стартует сразу в split-топологии; перенос минимального контура из замороженного MVP до кода ReAct (ADR-014 §4.6.1).
- **D-058** (2026-12-18): сессии целевой линии — `S11NNN` с `S11001`; план батчей — `docs/plans/2026-12-18-target-architecture-plan.md`.
- **D-054…D-057** (2026-12-15/16, V5): EntityResolver, кандидаты глоссария/fanout/clarify, снятие дублей S60/S61, BL-049 шаг 1 (`_orient_chain`/nullable-инвариант).
- Полный сжатый журнал — [DECISIONS.md](DECISIONS.md).

## Notes for Next Session

- **Старт:** следующая сессия — `S11001` (батч 1, split-инфраструктура и DSN), ветка `harness/split-minimum` от `milestone/target-arch`; сначала сверить план с ADR через `architect` (canon-check), затем `make new-session S=S11001 TITLE="..."` и работа.
- **Порядок батча 1:** S11001 (compose: control `postgres` + `business-postgres`, `.env.example`, DSN/settings с fail-fast) → S11002 (две истории Alembic: control/business baselines, роли/гранты/RLS, second-lock, migrate) → S11003 (снимок схемы в control, ingest CLI, freshness fail-closed `stale`).
- **Инварианты:** `make check` зелёный на каждом шаге; интеграция с реальной split-инфрой; реальный LLM-шлюз только в ручных/облачных прогонах, в тестах — моки; ключи не печатать.
- **Окружение:** Windows/Git Bash, команды через `uv run`/`make`; без Docker БД-тесты скипаются; облачный `.env` используется для живых проб и eval.
- План и ADR уже на `milestone/target-arch`; `docs/plans/2026-12-18-v5-to-mvp-port.md` — локальный рабочий инвентарь переноса, не часть целевого плана.
