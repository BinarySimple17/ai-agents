# State Diagram — целевой агент Text-to-SQL (FSM + ReAct)

- **Статус:** каноническая схема v2.0 (2026-12-19, S11013): актуальный исполняемый
  контур — только целевой макро-FSM + ReAct solve-подграф (ADR-014). Историческая
  V5-схема (15 узлов pipeline) удалена вместе с кодом в S11013; её ревизии — в
  git-истории. Капы/дедлайны — из `Settings`: `FSM_MAX_LLM_CALLS=10`,
  `FSM_DEADLINE_S=90`, `BUDGET_PER_REQUEST_RUB=2` (резерв эскалации 0.6 ₽),
  раундов `clarify` ≤ 2.
- **Композиция:** `composition.build_target_fsm` (макро-граф) +
  `composition.react_runtime.build_react_runtime` (каталог, `ToolGateway`,
  `ReactBudget`); `composition.container` — единственная точка сборки runtime.

## Макро-FSM и ReAct solve

```mermaid
stateDiagram-v2
    [*] --> resolve_access
    resolve_access --> terminal_rejected: rejected / fail (fail-closed)
    resolve_access --> clarify: passthrough/классификация не нужна (обычный путь)
    resolve_access --> terminal_fail: fail (сбой resolve_access)

    state solve {
        [*] --> reason
        reason --> act: route=act
        reason --> reason: retry (M1 / невалидное действие)
        reason --> degrade: route=degrade
        reason --> budget_stop: route=budget_stop
        act --> reason: route=continue (наблюдение принято / ремонт)
        act --> clarify: route=clarify (ask_clarification принят)
        act --> degrade: ACL/неретраибельный отказ
        act --> interpret: route=finish (finish-гейт принят)
        act --> budget_stop: исчерпан кап/дедлайн/₽
        act --> degrade: route=degrade
    }

    clarify --> solve: resume (ответ пользователя добавлен)
    clarify --> terminal_clarification: TTL / раунды исчерпаны / пустой ответ
    solve --> clarify: уточнение из act
    solve --> terminal_degrade: degrade
    solve --> terminal_budget_stop: budget_stop (incomplete=true)
    solve --> terminal_fail: fail
    interpret --> terminal_done: done
    interpret --> terminal_fail: fail (finish-гейт не пройден)
```

## Содержательные узлы и владелец решений

| Узел | Владелец | Ответственность | Выход/события |
|---|---|---|---|
| `resolve_access` | код | `AuthProvider.verify` уже в точке входа; права/каталог/мир из `PermissionStore` (fail-closed); нет identity → `rejected` | `graph.node/exit`; `rejected`/`fail` |
| `clarify` | код + interrupt gate | пауза `interrupt()` + checkpointer (Valkey TTL 10 мин); на resume — `Assumption(user_answer)`, `clarify_rounds+1`, возврат в `solve`; TTL/лимит раундов → `clarification` | `clarify.interrupt`; `graph.node/exit` (`paused` — не done) |
| `solve` | подграф `reason` | ветка `reason`: модель выбирает **одно** действие (`SolveAction`: `reason` + tool + args) | `solve.step` (route), `solve.tool` (аудит) |
| `solve` | подграф `act` | `ToolGateway`: whitelist → схема аргументов → права/ACL → бюджет/дедлайн → handler; ошибка — типизированное наблюдение; ACL/политика — `policy_denied` → `degrade` без ретрая | `solve.tool`, `solve.step`; `degrade`/`budget_stop` |
| `interpret` | код (без LLM) | гейт валидного `finish`: `final_matches_artifact` + компакт результата; безопасный текст из санитизированного `finish.summary`/fallback, допущения, флаги, `cost_rub` | `final_answer`; `graph.node/exit` |
| терминалы | код | `done`, `degrade`, `budget_stop` (`incomplete=true`), `clarification`, `rejected`, `fail` | `outcome` |

## Инструменты solve (8, deny-by-default)

`inspect_schema` · `search_knowledge` · `find_join_paths` · `validate_sql` ·
`check_cost` (EXPLAIN без ANALYZE) · `execute_query` (probe/final; повторная
валидация и права перед `SQLExecutor`; read-only `agent_ro`, LIMIT 1000,
timeout 30 s, RLS/scope) · `ask_clarification` · `finish` (гейт артефакта +
безопасный бизнес-summary).

## Инварианты и лимиты

- Модель не управляет переходами: маршрут — `react_routing.py` по кодовым полям
  state (`SolveStatus`, `route`, `ROUTE_*`).
- `ReactBudget`: `FSM_MAX_LLM_CALLS=10`, `FSM_DEADLINE_S=90`, стоимость через
  `BudgetGuard`/`Settings.budget_per_request_rub=2`; M1 ≤ 3 попыток
  (`m1_policy`: mid → mid+ошибка → strong при резерве 0.6 ₽); исчерпание →
  `degrade`/`budget_stop`, `incomplete=True` честно.
- Валидация SQL (sqlglot AST, deny-by-default, ACL, skeleton/join plan,
  mandatory predicates, fan-out, GROUP BY) — до `execute_query`; `EXPLAIN
  ANALYZE` запрещён; read-only роль `agent_ro` + `SET LOCAL
  transaction_read_only` — второй замок.
- `interpret` не вызывает LLM и не выдаёт неполное за полное.
- Трейс: `graph.node`/`graph.node.exit`, `clarify.interrupt`, `schema.freshness`,
  `graph.sync`, `llm.*`, `solve.step`, `solve.tool`, `sql.query`; PII-тексты/SQL/
  строки в события не попадают.
- Мёртвый V5 pipeline (`graph.py`/`routing.py`, 15 узлов, V5-сервисы/события)
  удалён в S11013; сохранены общие примитивы (`validate_sql_service`,
  `join_plan_mapping`, `plan_candidates`, `entity_resolver`,
  `plan_joins_service` для демо, `resolve_access_*`, `clarify_contract`,
  `clarify_text_guard`, `safe_text`, `m1_policy`, `initial_state`).
