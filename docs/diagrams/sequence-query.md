# Sequence Diagram — целевой запрос (FSM + ReAct solve)

- **Статус:** каноническая схема v2.0 (2026-12-19, S11013): актуальный путь
  исполнения — `answer_question` → обёртки `SchemaFreshnessRunner` /
  `GraphSyncRunner` / `TraceFinalizerRunner` → целевой FSM
  `resolve_access → clarify? → solve(reason ⇄ act) → interpret`. V5-последовательность
  удалена вместе с pipeline; исторические ревизии — в git.
- **Капы:** `FSM_MAX_LLM_CALLS=10`, `FSM_DEADLINE_S=90`,
  `BUDGET_PER_REQUEST_RUB=2` (резерв эскалации 0.6 ₽), `clarify` ≤ 2 раундов.

```mermaid
sequenceDiagram
    autonumber
    participant U as Пользователь (CLI/HTTP)
    participant AQ as AnswerQuestion
    participant OBS as Freshness/Sync/Finalizer
    participant FSM as FSM (resolve_access/clarify/interpret)
    participant SOL as solve: reason ⇄ act
    participant GW as ToolGateway
    participant TOOLS as 8 инструментов
    participant LLM as LLMProvider
    participant PG as PostgreSQL control/business
    participant TR as Tracer (JSONL/OTel/Pg)

    U->>AQ: run(question, user_id)
    AQ->>OBS: reset бюджета; state = initial_state
    OBS->>PG: freshness: снимок схемы vs живая ревизия business
    alt снимок stale/missing/unavailable
        OBS-->>U: fail (schema_*, команда make refresh-schema)
    else fresh
        OBS->>PG: graph sync (ревизии реестра/графа)
        OBS->>FSM: invoke(LangGraphRunner)
        FSM->>PG: resolve_access (права/каталог, fail-closed)
        alt нет identity/прав
            FSM-->>OBS: rejected / fail
        else доступ разрешён
            FSM->>SOL: solve (reason)
            loop ReAct до finish / терминала (≤ 10 LLM-вызовов, ≤ 90 s, ≤ 2 ₽)
                SOL->>LLM: complete(role, messages, tools=8)
                LLM-->>SOL: tool call (reason + tool + args)
                SOL->>TR: solve.step (route/status, без SQL/PII)
                SOL->>GW: invoke(tool, args)
                GW->>GW: whitelist → схема → права/ACL → бюджет/дедлайн
                alt ACL/политический отказ
                    GW-->>TR: solve.tool(status=denied, policy_denied=true)
                    GW-->>SOL: ToolPolicyDeniedError → degrade
                else tool выполнен
                    GW->>TOOLS: handler (inspect/search/find/validate/check_cost/execute/clarify/finish)
                    TOOLS->>PG: чтения/EXPLAIN/исполнение под agent_ro (read-only, LIMIT 1000, timeout 30 s)
                    TOOLS-->>GW: ToolObservation (safe payload/артефакт)
                    GW-->>TR: solve.tool (факты, без SQL/аргументов/строк)
                    GW-->>SOL: observation
                    SOL->>TR: solve.step (route continue/retry/finish/degrade/budget_stop/clarify)
                end
                opt ask_clarification принят
                    SOL->>FSM: clarify (route=clarify)
                    FSM->>TR: clarify.interrupt (thread_id, question)
                    FSM-->>U: пауза (interrupt/checkpointer)
                    U->>AQ: resume(answer, thread_id)
                    AQ->>FSM: resume (без reset бюджета)
                    FSM->>SOL: возврат в тот же solve (Assumption(user_answer))
                end
            end
            alt finish принят и артефакт валиден
                SOL->>FSM: interpret (без LLM)
                FSM-->>OBS: final_answer {text, sql, assumptions, flags, cost}
                OBS-->>TR: финализаторы: query_trace/agent_audit, спаны/метрики
                OBS-->>U: result(done)
            else degrade / budget_stop / clarification / fail
                SOL-->>FSM: терминальный исход (incomplete честно)
                FSM-->>OBS: final_answer безопасный текст + cause
                OBS-->>U: result(исход)
            end
        end
    end
```

## Примечания

- `Sql`-артефакт: `validate_sql` строит/сверяет `QueryPlan` (`JoinPlan` из
  активного графа + `required_tables`), обязательные предикаты и skeleton;
  `execute_query` (probe/final) повторно проверяет валидацию/права и пишет
  компакт (`ResultCompact` ≤ 20 строк/агрегаты) без сырых строк в state.
- `finish` — кодовый гейт: валидированный SQL + план + исполнение + компакт +
  безопасный бизнес-summary; при отклонении — наблюдение для M1/ремонта, не
  ослабление гейта.
- `interpret` детерминирован: санитизированный `finish.summary`/безопасный
  fallback, допущения, `row_count`/`truncated`/`incomplete`, `cost_rub`; LLM не
  вызывается вне `ReactBudget`.
- `clarify` TTL/раунды/пустой ответ → терминал `clarification`; resume
  продолжает тот же прогон и не сбрасывает бюджеты.
- Трасса/SSE: `solve.step` проецируется в whitespace-safe кадр `step` по белому
  списку; SQL/аргументы/строки/PII в события не попадают.
