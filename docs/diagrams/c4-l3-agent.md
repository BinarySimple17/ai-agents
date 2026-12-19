# C4 Level 3 — целевой агент (компоненты)

- **Статус:** каноническая схема v2.0 (2026-12-19, S11013): описывает
  установленный целевой runtime (ADR-014). V5 pipeline/15 узлов и V5-события
  удалены в S11013; их историческая схема — в git-истории.
- **Границы:** `apps → composition → orchestration → application/services →
  domain`; `infrastructure` реализует порты `application/ports`; LLM-вызовы
  только из application/infrastructure за `LLMProvider`; сборка — только
  `composition`.

```mermaid
flowchart LR
    subgraph Entry["Точки входа (src/apps)"]
        CLI["CLI / agent-api / eval_run"]
    end
    subgraph Comp["composition"]
        CONTAINER["build_container<br/>build_target_fsm</br>build_react_runtime"]
        WRAPPERS["SchemaFreshnessRunner<br/>GraphSyncRunner<br/>TraceFinalizerRunner"]
    end
    subgraph FSM["orchestration + application/services (целевой FSM)"]
        RA["resolve_access"]
        CL["clarify + InterruptGate"]
        subgraph SOLVE["solve"]
            RE["reason (LLM)"]
            AC["act (ToolGateway)"]
        end
        IN["interpret (код, finish-гейт)"]
        TERM["терминалы: done/degrade/budget_stop/clarification/rejected/fail"]
    end
    subgraph Tools["8 инструментов solve (ToolGateway)"]
        T1["inspect_schema"]
        T2["search_knowledge"]
        T3["find_join_paths"]
        T4["validate_sql"]
        T5["check_cost"]
        T6["execute_query"]
        T7["ask_clarification"]
        T8["finish"]
    end
    subgraph Ports["Порты application/ports"]
        P1["AuthProvider / PermissionStore"]
        P2["LLMProvider / BudgetGuard"]
        P3["SchemaSnapshotStore / CatalogRevision"]
        P4["VectorStore / SchemaGraphStore"]
        P5["QueryCostEstimator / SQLExecutor"]
        P6["Tracer / Checkpointer / InterruptGate"]
    end
    subgraph Infra["infrastructure"]
        I1["OpenAIProvider"]
        I2["PgPermissionStore / PgSchemaSnapshotStore / PgCatalogRevision"]
        I3["PgVectorStore / Neo4jGraphStore"]
        I4["PostgresQueryCostEstimator / PostgresExecutor (agent_ro)"]
        I5["ValkeyCheckpointer / PgTraceWriter / Otel/Jsonl/Console"]
        I6["JwtAuthProvider / DevTokenAuth"]
    end

    CLI --> WRAPPERS --> FSM
    CONTAINER -.собирает.-> FSM
    CONTAINER -.собирает.-> Tools
    RE <--> AC
    RA --> CL
    CL --> RE
    AC --> IN
    AC --> TERM
    RE --> TERM
    IN --> TERM
    AC --> Tools
    Tools --> Ports
    FSM --> Ports
    Ports --> Infra
```

## Компоненты целевого контура

| Компонент | Ответственность |
|---|---|
| `composition/container.py` | единственная сборка runtime: `build_target_fsm`, те же `permission_store`/снимок/`ValkeyCheckpointer`; без `AGENT_MODE`/V5 pipeline; обёртки freshness→sync→finalizer; `PgTraceWriter` — финализатор |
| `composition/react_runtime.py` | `ReactRuntime`: каталог инструментов (8), `ToolGateway`, `ReactBudget` из `Settings` (`FSM_MAX_LLM_CALLS=10`, `FSM_DEADLINE_S=90`, `BUDGET_PER_REQUEST_RUB=2`) |
| `orchestration/react_graph.py` | макро-FSM `resolve_access → clarify? → solve → interpret` + ReAct-подграф `reason ⇄ act`; только рёбра/биндеры, логика — в services |
| `orchestration/react_routing.py` | кодовые маршруты (`ROUTE_*`, `SolveStatus`, `FLAG_*`) — модель не выбирает переходы |
| `application/services/react_solve_nodes.py` | `reason`: один tool call/`SolveAction`; `act`: приём наблюдения/ремонт/`ask_clarification`/`finish`/терминалы; `interpret`: детерминированный безопасный ответ после `finish` |
| `application/services/react_tool_handlers.py` | 8 обработчиков за портами: schema/knowledge/graph/validate/check_cost/execute/clarification/finish; deny-by-default, безопасные наблюдения, `PROBE_SAMPLE_ROWS=20` |
| `application/services/solve_sql_validation.py`, `domain/sql_validation.py`, `validate_sql_service.py` | AST sqlglot deny-by-default, ACL/колонки/каталог, `QueryPlan`/`JoinPlan`/skeleton/mandatory predicates, fan-out/GROUP BY, `EXPLAIN`-оценка без ANALYZE |
| `application/services/react_budget.py`, `m1_policy.py` | per-run счётчики/дедлайн/₽/капы, M1 ≤ 3 (mid → mid+ошибка → strong при резерве 0.6 ₽), `budget_stop`/`degrade` |
| `application/services/react_clarify_node.py`, `clarify_contract.py` | interrupt/resume, `Assumption(user_answer)`, `clarify_rounds` ≤ 2, TTL/пустой ответ → `clarification`; бизнес-валидация текста (`clarify_text_guard`, `safe_text`) |
| `application/services/tool_catalog.py`, `tool_gateway.py`, `solve_action_parser.py` | pydantic-схемы инструментов, whitelist/права/бюджет/аудит, разбор ровно одного действия модели |
| `orchestration/lifecycle.py`, `runner.py` | биндер `graph.node`/`graph.node.exit`, терминалы, `deadline_at`/`trace_id`, `clarify.interrupt`; `GraphRunner` |
| общие примитивы (сохранены) | `validate_sql_service`, `join_plan_mapping`, `plan_candidates`, `entity_resolver`, `plan_joins_service` (демо `plan_joins_demo`), `resolve_access_node/service`, `clarify_text_guard`, `safe_text`, `m1_policy`, `initial_state` |
| удалено S11013 | V5 pipeline (`orchestration/graph.py`, `routing.py`), V5 node/service-модули (`plan_joins_node`, `generate_sql_*`, `interpret_result_*`, `degrade_*`, `diagnose_error_*`, `validate_sql_node`, `build_skeleton_node`, `stub_nodes`, `role_context`, `s9_messages`, `domain/degradation.py`), legacy-тесты; V5-события порта Tracer и декоративные метрики |

## Безопасность и наблюдаемость

- Identity проверяется до графа (`JwtAuthProvider`/`DevTokenAuth`), права — на
  каждый прогон; ACL/политический отказ инструмента → `degrade` без retry и
  запись `agent_audit` (`acl_denied`) по `solve.tool.policy_denied=true`.
- SQL исполняется только через `InstrumentedSQLExecutor` → `PostgresExecutor`
  под `agent_ro` (read-only, timeout 30 s, LIMIT 1000, RLS/scope, второй замок
  `SET LOCAL transaction_read_only`).
- События: `graph.node`/`graph.node.exit`, `clarify.interrupt`, `schema.freshness`,
  `graph.sync`, `llm.*`, `solve.step`, `solve.tool`, `sql.query`; тексты SQL/
  вопросов/строк/PII в них и в метриках отсутствуют.
