# Session Progress Log

<!-- Журнал сессий агента. Обновлять Current State и Notes for Next Session в конце
     каждой сессии. Секции — только уникальные носители (D-043); заголовки не
     переименовывать — их ищут скрипты проверки. -->

## Current State

**Last Updated:** 2026-12-19

**Session ID:** S11012 (2026-12-19, A/B target vs frozen V5/MVP и доводка), ветка `feat-103-eval-ab` (от `milestone/target-arch`, база `7e3cb40`); предыдущая — S11011; полная история — `solution/sessions.md` и `solution/sessions/archive/`.

**Active Feature:** `feat-103` — `active` (промежуточная сессия батча 4; `feat-102` — `passing`; закрытие `feat-103` — S11013, WIP=1).

**Last commit:** `a4eed8c` (закрытие S11011); S11012-правки/доки — в текущем коммите сессии. `make check` EXIT=0: 1957 passed / 16 skipped / 1 warning; `lint-imports` 10/10; guard self-test 89 assertions; ритуалы 38/38; Docker-инфра поднята и очищена от baseline-поллютантов.

**Где мы:** S11012 зафиксировала протокол A/B и провела baseline-прогоны V5 (`e41a0fe`) и MVP (`a542cd8`) в изолированных БД/Neo4j/Valkey и detached worktree (`.harness/eval/ab/protocol.md`, `summary.md`, `analysis.md`; всё вне git), затем точечно довела целевое ядро по подтверждённым провалам (D-073) и повторила замер. Изменены только промпт/описания и формат наблюдений существующих 8 инструментов, обработчики/`safe_text`/валидация/ошибка скелета и eval-адаптер; архитектурный контур, капы, права, AST-валидация, read-only и `incomplete` не ослаблялись. Регрессионные тесты: `test_react_tools`, `test_tool_catalog`, `test_react_solve_e2e`, `test_validate_sql`, новый `test_safe_text`, `test_eval_run`.

**A/B baseline (одинаковые модели/температура 0/датасеты/капы `FSM_MAX_LLM_CALLS=10`, дедлайн 90с; артефакты `.harness/eval/ab/`):**
- **Mini-eval 12:** target S11011 1/12 (7.7051 ₽, 394.92 с); V5 12/12 (1.1832 ₽, 191.83 с); MVP — skip (нет mini-eval-контура, R1).
- **HW-06 eval 29:** V5 success 1.0 / accuracy 1.0 / join 0.9375 / avg 0.102072 ₽ / p95 13443 мс / ~2.93 LLM-вызова на вопрос; MVP success 0.5417 / accuracy 0.4167 / join 0.5625 / 0.11805 ₽ / p95 47189 мс (15 clarify-пауз — ограничение раннера MVP; среди 13 доведённых accuracy 10/13); target S11011 success 0.75 / accuracy 0.4583 / join 0.625 / 0.546828 ₽ / p95 63706 мс / 6.93 шагов; ACL-leak=0 во всех руках; V5 single-DB на `v5_ab` vs split target/MVP — оговорено явно.

**Post-fix target (mini — полностью; HW-06 частично из-за сбоя шлюза):**
- **Mini-eval 12:** 12/12 (100%), 5.0972 ₽, 281.47 с (регрессий нет; V5 всё ещё ~4.3× дешевле и быстрее).
- **HW-06 eval 29:** первые 22 вопроса (q01–q22) измерены: accuracy 16/22 (0.7273) против 11/22 (0.5) baseline, success 19/22 против 17/22, join 9/14 против 9/14, шаги 135 против 162, стоимость 9.112 против 10.9746 ₽, p95 44895 против 40335 мс, ACL-leak=0. Последние 7 кейсов (`q23`, `q24`, `adv01`–`adv05`) получили `LLMRequestError` на первом шаге (cost 0, 0 инструментов) и шлюз перестал отвечать (`шлюз не ответил после 4 попыток`); raw 29-кейсовый отчёт (success 0.7917/accuracy 0.6667/join 0.5625/health 0.1724/шаги 4.8966 avg/sql_failures 1/M1 6/degrade 9/budget_stop 1/incomplete 2) помечен оговоркой; `adv*` не засчитываются как поведенческие PASS. Остаточные FAIL среза: q03 (degrade после 3 `finish_gate_failed`), q09 (budget_stop), q10/q11 (неверные строки), q16 (+1 строка), q22 (degrade).
- **Revisit-триггер ADR-014 §5 сработал:** target после доводки лучше своего baseline, но уступает V5 по accuracy (0.727 vs 1.0), стоимости (~4×) и p95 — вынесено владельцу без тихого возврата pipeline; полный HW-06 перезамер отложен до восстановления шлюза.

## Blockers / Risks

- [ ] **Шлюз LLM недоступен (внешний блокер, 2026-12-19 после 17:30):** `LLMProviderError`/`LLMRequestError: шлюз не ответил после 4 попыток` на всех ролях; из-за этого не измерены 7 последних кейсов post-fix HW-06 (`q23`, `q24`, `adv01`–`adv05`) и невозможен полный перезамер. Не подменять провайдера/модели и не засчитывать `adv*`-degrade как поведенческий PASS; при восстановлении шлюза повторить HW-06 на тех же условиях в отдельной сессии/волне.
- [ ] **Revisit ADR-014 §5 (решение владельца):** A/B показал V5 лучше target по accuracy/стоимости/латентности при равных моделях/датасетах/капах; нужен выбор — пересмотр каталога/капов/архитектуры или принятие разрыва как известного долга; без тихого возврата V5 pipeline.
- [ ] **Остаточные провалы target:** q03 (finish-gate/long retry), q09 (budget_stop), q10/q11/q16/q22 — зафиксированы, не «латать» ослаблением валидации/прав/гейтов; разбирать по трассам при следующем живом прогоне.
- [ ] **Гигиена baseline-инфры:** изолированные БД `v5_ab`/`mvp_control`/`mvp_business`, контейнеры `hw-ab-neo4j`/`hw-ab-valkey` и worktree удалены; при этом baseline-миграции создали кластерные роли на «чужих» инстансах (`agent_ro` на control, `agent_planner`/`agent_ci_probe` на business) — сняты, `make check` зелёный; впредь изолировать baseline на отдельных кластерах или удалять роли после прогонов.
- [ ] **Legacy-том/секреты:** ключи LLM/эмбеддера — только `.env`; `.harness/` вне git; `.docs/` READ ONLY (D-011); `milestone/v5`/`milestone/mvp` не изменялись; в отчёт/логи не печатать DSN/токены/строки/сырые вопросы/SQL.

## Decisions Made

- **D-073** (2026-12-19, S11012): canon-check architect `compliant` (rulings R1–R6: MVP mini skip; baseline только с явным `--dataset`, V5 blob `c5a7fc5e`, MVP копия без `clarify_answers`; запуск из worktree со сверкой `git_rev`; detached worktree; изолированные БД/Neo4j/Valkey, не трогать target DSN/`v_eval_runs`; капы и набор 8 инструментов фиксированы, пороги не выдумывать). A/B и доводка: см. текущее состояние; обновлены ARCHITECTURE (Факт S11012), ADR-014 §4.7/§5, quality-document, D-073; без нового ADR.
- **D-072** (2026-12-19, S11011): eval-адаптер целевого `solve`, eval-only захват строк, ReAct-блок отчёта; см. DECISIONS.
- **D-071** (2026-12-19, S11015): `CONNECTION`/`READ_ONLY` non-retryable SQL-канала, `UNKNOWN` ретраибелен; см. DECISIONS.
- Полный сжатый журнал — [DECISIONS.md](DECISIONS.md).

## Notes for Next Session

- **Следующее:** S11013 — cleanup мёртвого V5-кода/legacy-тестов, финальная синхронизация канона/диаграмм/prd/security/observability/feature_list, финальные проверки и `code-reviewer`, закрытие `feat-103` (`make verify-feature F=feat-103`), решение о выпуске — за владельцем. Перед закрытием при восстановлении шлюза — полный повторный HW-06 замер target и сверка оговорки 7 кейсов; при недоступности — явный skip в отчёте S11013.
- **Куда подключать/что не сломать:** `react_solve_nodes.py` (`_REASON_SYSTEM_PROMPT`), `tool_catalog.py` (описания/`FinishArgs`), `react_tool_handlers.py` (`_query_plan_payload` с `join_edges`/`mandatory_predicates`, `PROBE_SAMPLE_ROWS=MAX_COMPACT_ROWS`, finish summary guard/`_MESSAGE_FINISH_SQL_MISMATCH`), `safe_text.py` (`_GLUED_TEXT_RE`), `domain/sql_validation.py` (`_join_hint`), `apps/eval_run.py` (`_selected_facts`: row_count comparison only for `done`).
- **Инварианты:** набор 8 инструментов/капы не трогать без ADR; ACL-leak=0, AST-валидация/deny-by-default, read-only, лимиты, честный `incomplete`/`degrade` не ослаблять; `finish`-гейт не ослаблять (q03 остаётся fail); eval-контур: `capture` вокруг run/resume, одноразовый `take`, gold вне окна, строки не в state/трассе/отчёте; эталонные датасеты/пороги/health-гейт не подменять.
- **Тесты/ловушки после S11012:** новый `test_safe_text.py`; обновлены `test_react_tools.py` (finish summary guard/sql mismatch, probe cap, join_edges payload), `test_tool_catalog.py` (экономный промпт/описания), `test_react_solve_e2e.py` (промпт-контракт), `test_validate_sql.py` (`_join_hint`), `test_eval_run.py` (терминальный degrade с execution без integrity error). Полный `make check` — 1957 passed / 16 skipped / 1 warning.
- **Окружение:** Windows/Git Bash, `uv run`/`make`; Docker-инфра target поднята; target Neo4j после восстановления `apps.sync_graph` — 7 вершин/5 рёбер, graph_version=194; `.env`/`.env.local` на месте (значения не печатать); живые артефакты A/B — `.harness/eval/ab/` (вне git).
