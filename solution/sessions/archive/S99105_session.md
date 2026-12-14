# S99105 — Граф в контуре ответа: JoinPlan в промпт

Этап: V3 — ДЗ-04 «Память агента», минимальная проводка графа | Владелец: агент (решение — куратор) | Зависимости: S09, S26, S99104 | Оценка: 1.0 (≈1.5–2 ч, включая живой прогон и артефакт) | Статус: ✅ 2026-12-13
Фичи: — (сессия без фичи; states feat-009/feat-020/feat-021 не меняются)
Роль по фиче: — (минимальная проводка существующего `PlanJoinsService`; новых фич не заводится)
Ветка: `s99105-joinplan-prompt` от `milestone/v3`; мерж в `milestone/v3` — только по явной команде владельца (D-029)

## ⚠️ Прочитай перед началом

Запрос владельца (2026-12-13): «Граф не участвует в ответе — это надо исправить».
В CLI-контуре модель получает только карточки рёбер из pgvector (`rel:*`), а
`PlanJoinsService` (Neo4j `find_join_paths`) вызывается лишь в `plan_joins_demo`.
Ответ и план живут в разных контурах: если погасить Neo4j, CLI-ответ не изменится.
Минимальный фикс — передать `JoinPlan` в системный промпт CLI и показать в trace,
что он пришёл из графа. Жёсткая проверка SQL плану (`build_skeleton`/`validate_sql`,
allow-list, тип джойна) — V4/S10/S11, не эта сессия (D-032, BL-99017).

### Правила для исполнителя

1. Никаких новых портов/адаптеров и второго SQL-валидатора: используем существующий
   `PlanJoinsService` и маленький общий хелпер прав.
2. Промпт-блок — только таблицы/рёбра/ключи из `JoinPlan`; `usage_notes` не подаются
   как инструкции; `graph_version` — в trace, не в промпт.
3. Изменение поведения — с тестом (план в промпте, fallback без плана).
4. `hw-04/README.md`/`run-log.md` синхронизировать: убрать «plan_joins — отдельный
   контур», показать `agent.plan` и SQL, который следует плану.
5. `--plain` не трогать; `make check` зелёный до коммита.

## Предусловия

- [x] S09 закрыта: `solution/sessions/archive/S09_session.md` существует
- [x] S26 закрыта: `solution/sessions/archive/S26_session.md` существует
- [x] S99104 закрыта: `solution/sessions/archive/S99104_session.md` существует
- [x] `make check` зелёный на старте: EXIT=0, 427 passed
- [x] Инфра и шлюз: `docker ps` → postgres/neo4j; `curl 127.0.0.1:1234/v1/models` → qwen3.8-9b + text-embedding-bge-m3
- [x] БД на head `s26_0010_hybrid_memory_fts` — проверено: `('s26_0010_hybrid_memory_fts',)`
- [x] Сессия СТАРТУЕТ: статус ◐, ARCH-GATE резолвлен (canon-check + ruling владельца)

## Задачи

### Task 1: Старт и baseline

- Статус ◐ (сделано), `make check` EXIT=0 (427 passed).
- Снять baseline: `plan_joins_demo` на демо-вопросе → PLAN; CLI на том же вопросе →
  SQL без плана (текущее поведение), чтобы было «до/после».

**✅ Самопроверка:**

```bash
uv run python -m apps.plan_joins_demo "Какая выручка у клиентов из Казахстана в рекламных кампаниях?"
uv run python -m apps.cli "Какая выручка у клиентов из Казахстана в рекламных кампаниях?" --user u_logist
```

---

### Task 2: Общий хелпер прав

Вынести `_permissions` из `src/apps/plan_joins_demo.py` в `src/apps/_permissions.py`
(`read_permissions(planner_dsn, user_id) -> dict[str, list[str]]`, deny-by-default);
демо и CLI используют один код. Без нового порта.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_plan_joins.py -q
uv run python -m apps.plan_joins_demo "Какая выручка у клиентов из Казахстана в рекламных кампаниях?"
```

---

### Task 3: Plan → промпт → trace

В `src/apps/cli.py`:
- `run_agent_flow` получает `plan_joins_service` и `permissions`;
- до `collect_role_context` — `PlanJoinsService.plan(...)`;
- при `PLAN` — компактный блок в системный промпт:
  `JOIN PLAN: таблицы, рёбра, ключи, тип (подсказка)` + инструкция использовать
  эти соединения; `assumptions` не подаются;
- событие `agent.plan` (outcome, graph_version, tables, edges, candidate_tables,
  hit_edge_ids); при `CLARIFY`/`NO_PATH`/`FAIL`/сбое — `agent.degrade`, fallback;
- `main` читает права через `read_permissions`; `--plain` не меняется.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_agent_flow.py -q -k "plan"
grep -n "agent.plan" src/text_to_sql_agent/application/ports/tracer.py docs/observability.md
```

---

### Task 4: Тесты

- `test_agent_flow.py`: план в промпте (`JOIN PLAN`, таблицы, рёбра); событие
  `agent.plan`; fallback при CLARIFY и при исключении сервиса.
- Регресс: без `plan_joins_service` поведение прежнее.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_agent_flow.py -q
```

---

### Task 5: Живой прогон и артефакт

- CLI на демо-вопросе: в stderr `agent.plan`, в ответе/SQL — те же три таблицы и
  два ребра; 5 вопросов ручной проверки — числа не изменились.
- `hw-04/run-log.md`: новый раздел «CLI получает JoinPlan из графа» (вывод
  `plan_joins_demo` + `agent.plan` + SQL).
- `hw-04/README.md`: заменить «plan_joins — отдельный контур» на «CLI получает
  JoinPlan в промпт»; показать фрагмент блока и SQL; оговорка: проверка SQL плану —
  V4/S10, в V3 план — мягкое ограничение.
- `docs/observability.md` — строка `agent.plan`.

**✅ Самопроверка:**

```bash
uv run python -m apps.cli "Какая выручка у клиентов из Казахстана в рекламных кампаниях?" --user u_logist
grep -n "agent.plan\|JOIN PLAN\|отдельный контур" hw-04/README.md hw-04/run-log.md
```

---

### Task 6: Проверка и закрытие

```bash
make check
bash scripts/guard-subagents.sh
bash scripts/clean-state-check.sh .
```

Диспетчеризовать `code-reviewer` по диапазону, закрыть Critical/Important,
minors — в бэклог. Заполнить REVIEW-GATE, отчёт, `progress.md`.

**✅ Самопроверка:**

```bash
make check   # EXIT=0
```

## Критерии приёмки

- [x] CLI вызывает `PlanJoinsService.plan` до генерации SQL; при `PLAN` в системном
      промпте есть `JOIN PLAN` с таблицами/рёбрами/ключами
- [x] `agent.plan` в trace (outcome, graph_version, tables, edges); `agent.degrade`
      при `NO_PATH`/`FAIL`/сбое, прогон продолжается прежним путём
- [x] Живой демо-ответ: SQL использует таблицы/рёбра из плана; 6 эталонных прогонов
      (5 вопросов + «вне кампаний») дали те же числа
- [x] `hw-04/README.md`/`run-log.md` синхронизированы; «отдельный контур» заменён
      доказанным поведением; ограничение prompt-only зафиксировано
- [x] `make check` зелёный (436 passed); code-reviewer: Critical/Important закрыты;
      REVIEW-GATE заполнен
- [x] Новых портов/фич нет; states feat-009/020/021 не менялись

## Ловушки

1. **Prompt-only — мягкое участие.** Модель может проигнорировать план; для ДЗ-04
   доказательство — живой прогон и SQL, совпадающий с планом. Гарантия — V4/S10 (BL-99017).
2. **`cli-dev` без прав** → план не строится; демо только с `--user u_logist`.
3. **Neo4j недоступен** → `plan()` вернёт FAIL/исключение; CLI должен продолжить
   retrieval-путём, а не упасть.
4. **Двойной embed/ранжирование:** `plan_joins` сам делает embed, затем
   `collect_role_context`; при нескольких путях — вызов ранжирования. Не
   оптимизировать преждевременно, замерить.
5. **usage_notes как инструкции** — не подавать; блок плана — только структурные
   данные (таблицы/рёбра/ключи).

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ canon-check architect 2026-12-13 (вариант с жёстким гейтом: changes — allow-list, тип джойна, отдельный error_class); ruling владельца: для ДЗ-04 достаточно prompt-only, жёсткая конформность — V4/S10/S11 (D-032, BL-99017). Границы слоёв/схема/порты не меняются; новых портов нет
- REVIEW-GATE: ✅ code-reviewer 2026-12-13 по `237202b..рабочее дерево` — «With fixes», 0 Critical / 3 Important / 9 Minor. I1 (CLARIFY — штатный исход, не деградация: `cli.py`, тесты, D-032), I2 (пересъёмка примера и шести эталонов с `agent.plan`, `graph_version` с оговоркой, транскрипты §1 помечены «до S99105»), I3 (тест проводки `main`: права и сервис доходят до `run_agent_flow`, `--plain` не читает права, сбой прав — пустые права + degrade) закрыты; Minor → BL-99018. `make check` EXIT=0, 436 passed

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - `PlanJoinsService.plan` вызывается в `run_agent_flow` до retrieval; при `PLAN`
    в системный промпт добавляется блок `JOIN PLAN` (таблицы, рёбра, ключи), при
    `NO_PATH`/`FAIL`/сбое — `agent.degrade` и прежний путь; `CLARIFY` — только
    `agent.plan` (штатный «джойн не нужен»).
  - Права вынесены в `src/apps/_permissions.py` (общий код CLI и демо, без порта).
  - Событие `agent.plan` (outcome, graph_version, таблицы, рёбра, кандидаты,
    hit-рёбра) + консольная строка `· план: …`; `--plain` не тронут.
  - Живой демо-прогон: план `customers ↔ orders ↔ campaigns`, SQL по тем же
    таблицам/рёбрам, ответ 13 940,00; 6 эталонов — числа не изменились.
  - Тесты: план в промпте (assumptions не утекают), CLARIFY без деградации,
    NO_PATH/сбой с деградацией, проводка `main` (права/сервис/`--plain`/сбой прав).
- Отклонения от плана:
  - Первый заход (жёсткий conformance-гейт, feat-022, новый порт) отменён
    владельцем как оверхед до начала кода — D-032 переписан на prompt-only.
  - Ревью потребовало пересъёмки артефакта: старые транскрипты помечены «до
    S99105», добавлен контрольный прогон §7.1; заодно исправлен устаревший
    пример rescue-квоты в run-log §5 (до F25 там значилось вытеснение
    `rel:e_orders_items`, сейчас квота вытесняет шум).
- Перенесено в другие сессии:
  - Жёсткая проверка SQL плану (skeleton/validate, allow-list, тип джойна) —
    V4/S10/S11 (BL-99017).
  - Мелкие хвосты ревью (диагностика `agent.plan`, сужение `except`, замер
    TTFT, заявки `NO_PATH` из CLI) — BL-99018.
