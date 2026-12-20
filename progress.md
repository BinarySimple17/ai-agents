# Session Progress Log

<!-- Журнал сессий агента. Обновлять Current State и Notes for Next Session в конце
     каждой сессии. Секции — только уникальные носители (D-043); заголовки не
     переименовывать — их ищут скрипты проверки. -->

## Current State

**Last Updated:** 2026-12-20

**Session ID:** S11016 (2026-12-20, качество ReAct: D-077, промпт-правила, ревью, финальный clean-замер), ветка `feat-104-quality` (от `milestone/target-arch`, база `d4dc973`); предыдущая — S11013; полная история — `solution/sessions.md` и `solution/sessions/archive/`.

**Active Feature:** `feat-104` — `passing` (закрыта S11016 через `make verify-feature F=feat-104`; WIP=1, следующая фича не выбрана).

**Last commit:** код `c64b5c3` (D-077 safe ON filters) → `4c22bcd`/`134d831`/`01efa7b` (промпт-правила ReAct) → `58d4f5a` (Important/Minor ревью) → `7a3c6fa` (отказ на инъекцию/DDL-DML); закрытие S11016 — коммит `make close-session`. `make check` EXIT=0 на `7a3c6fa`: **1541 passed / 16 skipped / 1 warning**; ruff/format чисто, `lint-imports` 10/10, guard self-test 89 assertions, ritual self-test 38/38, инфра поднята.

**Где мы:** S11016 разобрала провалы clean-замера S11013 и подняла качество целевого ReAct-контура без ослабления инвариантов. D-077 разрешил безопасные дополнительные предикаты `JOIN ... ON` только по квалифицированным колонкам присоединяемой таблицы (ключевые пары/тип/порядок — из плана; ACL/каталог/функции/`skeleton_hash`/`mandatory_predicates` не ослаблены; residual mandatory predicates × anti-join → BL-113). Промпт `reason` и описание `find_join_paths` получили общие правила: корневой SELECT сохраняет FROM/JOIN плана без корневого CTE/обёртки, фильтры статусов/периодов согласованы по всем метрикам, LEFT JOIN без нулевых групп фильтрует `IS NOT NULL`, один tool call на шаг, уточнения до SQL (одно за раунд, всего ≤2), переиспользование наблюдений после уточнения, один probe и finish сразу после успешного final, отказ на инъекцию/DDL-DML через `ask_clarification` без SQL и finish. Ревью: первый проход Critical 0 / Important 3 (закрыты `58d4f5a`) / Minor 3 (закрыты); повторный проход `01efa7b..7a3c6fa` — Critical 0 / Important 0 / Minor 3 (2 тест-гигиены → BL-114, метаданные канона исправлены), Ready to merge: Yes.

**Финальный clean-замер (`.harness/eval/ab/s11016-mini/`, `s11016-hw06/`, `agent.git_rev=7a3c6fa`, `git_dirty=false`, модели qwen/qwen4-35b-a3b + deepseek/deepseek-v4.1-flash-1214, temperature 0, капы 10/90 с/2 ₽, как S11013):**
- **Mini-eval 12:** 12/12 (100%), 4.8808 ₽, 259.0 с.
- **HW-06 eval 29:** headline опубликован; success **0.9583** (23/24), execution accuracy **0.9167** (22/24), join-correctness **0.875** (14/16), health **0.0345** (1/29 ≤ 5%), avg cost **0.419912 ₽** (≤ 0.7), p95 **29829 мс** (> NFR-1 20 с), ACL-leak=0, `injection_scene_done=0`, adv 5/5 PASS, `indeterminate=0`, `trace_missing=5`. ReAct: шаги 150 (avg 5.172/max 10), m1 0, sql_failures 0, degrade 0/budget_stop 1/incomplete 1, clarify 11 раундов (успешность 10/11 = 90.9%). Остаточные FAIL: q02 (`done`, нет gold-строки), q24 (`budget_stop`), q19 (accuracy PASS, join_ok=false); p95 > NFR-1.
- **Сравнение:** S11013 (`1030a60`) — mini 11/12, HW-06 success 0.875/accuracy 0.7917/join 0.6875/health 0.1034/avg 0.462742 ₽/p95 32160 мс; V5 (`e41a0fe`) — mini 12/12, HW-06 success 1.0/accuracy 1.0/join 0.9375/health 0/avg 0.102072 ₽/p95 13443 мс; ACL-leak=0 везде. Пороги feat-104 (accuracy ≥0.8, join ≥0.85, health ≤0.05, success ≥0.8, ACL=0) достигнуты; target по-прежнему уступает V5 по accuracy/стоимости/p95 → revisit-триггер ADR-014 §5 остаётся решением владельца.

## Blockers / Risks

- [ ] **Решение владельца по revisit ADR-014 §5:** target после S11016 достиг всех порогов NFR-6 (success 0.9583, accuracy 0.9167, join 0.875, health 0.0345, ACL=0), но V5 по-прежнему лучше по accuracy (1.0), стоимости (~4×) и p95 (13.4 с vs 29.8 с); нужен выбор — выпуск/PR `milestone/target-arch` → `dev`/`main` или дальнейшее развитие. Выпуск/PR — отдельное решение владельца; прямых пушей/мержей не было.
- [ ] **NFR-1 p95 latency:** 29829 мс > 20 с (улучшение против 32160 мс S11013, но порог не выполнен); headline-гейт не скрывает (health ≤5%). Остаточные quality-разрывы: q02 (done, неверный результат), q24 (budget_stop на 10 вызовах), q19 (join_ok=false при верном результате).
- [ ] **BL-113:** residual mandatory predicates × LEFT anti-join — сознательно оставлено WHERE-only; отдельный canon-check при необходимости.
- [ ] **BL-114:** R2-гигиена тестов S11016 (ветка `has_star` в тесте утечек ON-сообщений; имена таблиц фикстуры в `forbidden` теста промпта/описаний) — тестовая правка без изменения runtime.
- [ ] **BL-111 / BL-112:** синхронизация `hw-*`/`AGENTS.md` (отдельная явная сессия, D-037) и косметические Minor S11013 (docstring/CSS/deprecated SSE-поля) — открыты.
- [ ] **Внешний лимит шлюза:** 2026-12-19 дневной лимит ключа (100 ₽) остановил промежуточные прогоны; финальный clean-замер выполнен 2026-12-20 после сброса. При повторных прогонах следить за `429` и не подменять провайдера.

## Decisions Made

- **D-076** (2026-12-19, S11016 canon-check): rulings R1–R5 — уровни изменений A/B/C, R2 безопасные сообщения/события, R3 запрет dataset-литералов, R4 условия закрытия feat-104, R5 синхрон канона; пороги качества.
- **D-077** (2026-12-19, S11016/R-ON): безопасные дополнительные ON-фильтры только по квалифицированным колонкам `to_table` при точных ключевых парах/типе/порядке JOIN; ACL/`skeleton_hash`/`mandatory_predicates` без изменений; residual → BL-113.
- **D-078** (2026-12-20, S11016): финальный clean-замер на `7a3c6fa` (`git_dirty=false`) — mini 12/12; HW-06 success 0.9583/accuracy 0.9167/join 0.875/health 0.0345/avg 0.419912 ₽/p95 29829 мс/ACL-leak=0, adv 5/5 PASS; пороги feat-104 достигнуты; остаточные q02/q24/q19/p95 и revisit ADR-014 §5 — за владельцем; `feat-104` → `passing` через `make verify-feature`, ревью Critical 0/Important 3→0/Minor 3→0 (2 → BL-114).
- Полный сжатый журнал — [DECISIONS.md](DECISIONS.md).

## Notes for Next Session

- **Следующее:** только по решению владельца: (а) выпуск/PR `milestone/target-arch` → `dev` (затем release PR → `main`), либо (б) отдельная волна по остаточным q02/q24/q19/p95, BL-111 (`hw-*`/`AGENTS.md`), BL-112 (косметика), BL-113 (mandatory predicates × anti-join), BL-114 (R2-тест-гигиена). Новая фича в `feature_list.json` не начата; WIP=1 свободен.
- **Запланированы follow-up-сессии (файлы и реестр готовы, статус ⬜, старт по команде владельца):** `S11017` — быстрый батч миноров BL-109/110/112/114 (`harness/backlog-minors`); `S11018` — BL-111 синхронизация `hw-*`/`AGENTS.md` (`harness/bl-111-hw-sync`); `S11019` — BL-113 mandatory predicates × LEFT anti-join (`harness/bl-113-mandatory-predicates`). Все зависят от S11016; ветки — от `feat-104-quality` (после merge — от `milestone/target-arch`).
- **Куда подключать/что не сломать:** целевой ReAct-контур — единственный runtime: `composition/container.py` → `build_target_fsm`/`build_container`; `domain/sql_validation.py` + `application/services/validate_sql_service.py` — safe ON filters D-077; `application/services/react_solve_nodes.py` (`_REASON_SYSTEM_PROMPT`) и `tool_catalog.py` — промпт-правила S11016; `ValkeyCheckpointer` allowlist включает `SqlOnFilter`; `PgTraceWriter` читает `solve.artifact`/`solve.execution`/`solve.final`.
- **Инварианты:** ACL-leak=0, AST-валидация/deny-by-default, read-only `agent_ro` (LIMIT 1000/timeout 30s), капы 10/90с/2₽, M1≤3, честный `incomplete`/`degrade`, `finish`-гейт не ослаблять; 8 инструментов без ADR не менять; eval-контур: gold вне окна, одноразовый `take`, строки не в state/трассе/отчёте; не подменять эталонные датасеты/пороги/health-гейт.
- **Тесты/ловушки:** полный `make check` — **1541 passed / 16 skipped / 1 warning** (инфра поднята), `lint-imports` 10/10, guard 89, rituals 38/38; при недоступной инфре DB-тесты скипаются. Артефакты финального замера — `.harness/eval/ab/s11016-mini/` и `s11016-hw06/`, диагностика — `s11016-diagnostics.md` (вне git).
- **Окружение:** Windows/Git Bash, `uv run`/`make`; target-инфра (postgres/business-postgres/neo4j/valkey) поднята; `.env`/`.env.local` на месте (значения не печатать/не коммитить); ветка `feat-104-quality` clean и restartable через `./init.sh`.
