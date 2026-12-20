# Session Progress Log

<!-- Журнал сессий агента. Обновлять Current State и Notes for Next Session в конце
     каждой сессии. Секции — только уникальные носители (D-043); заголовки не
     переименовывать — их ищут скрипты проверки. -->

## Current State

**Last Updated:** 2026-12-20

**Session ID:** S11018 (2026-12-20, BL-111: синхронизация `AGENTS.md`, `hw-*` оставлены как есть по решению владельца), ветка `harness/bl-111-hw-sync` (от `feat-104-quality`, база `c6177e7`); предыдущая — S11016; полная история — `solution/sessions.md` и `solution/sessions/archive/`.

**Active Feature:** `feat-104` — `passing` (закрыта S11016 через `make verify-feature F=feat-104`; S11018 без фичи, states не меняются; WIP=1, следующая фича не выбрана).

**Last commit:** `AGENTS.md` синхронизирован (v1.17 / 14 ADR, слои/`src/apps`/тесты под целевой ReAct-контур) + беклог/журналы; закрытие S11018 — коммит `make close-session`. `make check` EXIT=0 (evidence — в отчёте/`REVIEW-GATE` S11018).

**Где мы:** S11018 закрыла BL-111 (P2) doc-сессией без runtime-кода. `AGENTS.md` приведён к канону и фактическому составу целевого контура: пакет v1.17 / 14 ADR (ADR-001…014), актуальное описание `domain`/`ports`/`services`/`infrastructure`/`orchestration`, `src/apps/` (включая `ingest_schema.py`, `mini_eval.py`, `hw06_demo.py`), тестов `unit/integration/e2e/eval` и раздельных control/business миграций; правила harness не менялись. **Решение владельца (D-080):** `hw-*` не трогаем — остаются как есть (исторические артефакты сдачи); правки `hw-*` не выполнялись, `.docs/` не изменялся (D-011). BL-111 закрыт с этим ruling.

## Blockers / Risks

- [ ] **Решение владельца по revisit ADR-014 §5:** target после S11016 достиг всех порогов NFR-6 (success 0.9583, accuracy 0.9167, join 0.875, health 0.0345, ACL=0), но V5 по-прежнему лучше по accuracy (1.0), стоимости (~4×) и p95 (13.4 с vs 29.8 с); нужен выбор — выпуск/PR `milestone/target-arch` → `dev`/`main` или дальнейшее развитие. Выпуск/PR — отдельное решение владельца; прямых пушей/мержей не было.
- [ ] **NFR-1 p95 latency:** 29829 мс > 20 с (улучшение против 32160 мс S11013, но порог не выполнен); headline-гейт не скрывает (health ≤5%). Остаточные quality-разрывы: q02 (done, неверный результат), q24 (budget_stop на 10 вызовах), q19 (join_ok=false при верном результате).
- [ ] **BL-113:** residual mandatory predicates × LEFT anti-join — сознательно оставлено WHERE-only; отдельный canon-check при необходимости (S11019).
- [ ] **BL-112 / BL-114 (в этом checkout ещё открыты; ведутся S11017 на ветке `harness/backlog-minors`, не смержена):** S11017 закрывает BL-109/110/112/114 на своей ветке; в этом checkout строки беклога и `S11017` в реестре остаются открытыми/⬜ до merge.
- [ ] **Внешний лимит шлюза:** 2026-12-19 дневной лимит ключа (100 ₽) остановил промежуточные прогоны; финальный clean-замер S11016 выполнен 2026-12-20 после сброса. При повторных прогонах следить за `429` и не подменять провайдера.

## Decisions Made

- **D-076** (2026-12-19, S11016 canon-check): rulings R1–R5 — уровни изменений A/B/C, R2 безопасные сообщения/события, R3 запрет dataset-литералов, R4 условия закрытия feat-104, R5 синхрон канона; пороги качества.
- **D-077** (2026-12-19, S11016/R-ON): безопасные дополнительные ON-фильтры только по квалифицированным колонкам `to_table` при точных ключевых парах/типе/порядке JOIN; ACL/`skeleton_hash`/`mandatory_predicates` без изменений; residual → BL-113.
- **D-078** (2026-12-20, S11016): финальный clean-замер на `7a3c6fa` (`git_dirty=false`) — mini 12/12; HW-06 success 0.9583/accuracy 0.9167/join 0.875/health 0.0345/avg 0.419912 ₽/p95 29829 мс/ACL-leak=0, adv 5/5 PASS; пороги feat-104 достигнуты; остаточные q02/q24/q19/p95 и revisit ADR-014 §5 — за владельцем; `feat-104` → `passing` через `make verify-feature`, ревью Critical 0/Important 3→0/Minor 3→0 (2 → BL-114).
- **D-080** (2026-12-20, S11018): `hw-*` не трогаем — остаются как есть (решение владельца); `AGENTS.md` синхронизирован с целевым контуром/каноном (v1.17, 14 ADR); BL-111 закрыт.
- Полный сжатый журнал — [DECISIONS.md](DECISIONS.md).

## Notes for Next Session

- **Следующее:** по команде владельца: `S11019` (BL-113: mandatory predicates × LEFT anti-join, ветка `harness/bl-113-mandatory-predicates`), merge рабочих веток (`harness/bl-111-hw-sync`, `harness/backlog-minors`) → `feat-104-quality`/`milestone/target-arch` и/или выпуск/PR `milestone/target-arch` → `dev`. Новая фича в `feature_list.json` не начата; WIP=1 свободен.
- **Запланированы follow-up-сессии (файлы и реестр готовы, статус ⬜, старт по команде владельца; в этом checkout до merge):** `S11017` — быстрый батч миноров BL-109/110/112/114 (`harness/backlog-minors`, закрыта на своей ветке); `S11019` — BL-113 (`harness/bl-113-mandatory-predicates`); ветки — от `feat-104-quality` (после merge — от `milestone/target-arch`).
- **Куда подключать/что не сломать:** целевой ReAct-контур — единственный runtime: `composition/container.py` → `build_target_fsm`/`build_container`; `domain/sql_validation.py` + `application/services/validate_sql_service.py` — safe ON filters D-077; `application/services/react_solve_nodes.py` (`_REASON_SYSTEM_PROMPT`) и `tool_catalog.py` — промпт-правила S11016; `ValkeyCheckpointer` allowlist включает `SqlOnFilter`; `PgTraceWriter` читает `solve.artifact`/`solve.execution`/`solve.final`.
- **Инварианты:** ACL-leak=0, AST-валидация/deny-by-default, read-only `agent_ro` (LIMIT 1000/timeout 30s), капы 10/90с/2₽, M1≤3, честный `incomplete`/`degrade`, `finish`-гейт не ослаблять; 8 инструментов без ADR не менять; eval-контур: gold вне окна, одноразовый `take`, строки не в state/трассе/отчёте; не подменять эталонные датасеты/пороги/health-гейт.
- **Тесты/ловушки:** полный `make check` — evidence S11018 в отчёте/`REVIEW-GATE`; при недоступной инфре DB-тесты скипаются. Артефакты финального замера S11016 — `.harness/eval/ab/s11016-mini/` и `s11016-hw06/` (вне git).
- **Окружение:** Windows/Git Bash, `uv run`/`make`; target-инфра (postgres/business-postgres/neo4j/valkey) поднята; `.env`/`.env.local` на месте (значения не печатать/не коммитить); ветка `harness/bl-111-hw-sync` clean и restartable через `./init.sh`.
