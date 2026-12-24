"""Порт `Tracer` — журнал событий узлов/адаптеров (FR-11 node_timings; S00 таблица портов).

Реализация S03 — `infrastructure/observability/jsonl_tracer.py` (JSONL вне git,
путь из `Settings.trace_jsonl_path`); стек OTel — ADR-010, вне скоупа S03.
События `agent.*` — этапы цикла CLI (S21/BL-004, D-022): имена и лимит превью —
константы ниже, единый источник для эмиттера (apps.cli) и рендерера
(ConsoleTracer) — ревью S21 Important-1/2.
"""

from typing import Protocol, runtime_checkable

from text_to_sql_agent.domain.entities import Trace

# RETIRED (S39, BL-048/D-041): события тул-контура CLI — эмиттеров нет после удаления
# контура; константы оставлены как история (observability §2.4 — блок «РЕТИРЕНЫ»).
EVENT_AGENT_START = "agent.start"  # вопрос принят (question, trace_id, mode)
EVENT_AGENT_ROUND = "agent.round"  # вызов модели (call — порядковый номер)
EVENT_AGENT_TOOL_CALL = "agent.tool_call"  # модель позвала тул (name, sql)
EVENT_AGENT_OBSERVATION = "agent.observation"  # результат тулa / отказ (см. observability §2.4)
EVENT_AGENT_EMPTY_RETRY = "agent.empty_retry"  # пустой/битый ответ — повтор (left)
EVENT_AGENT_CAP_EXHAUSTED = "agent.cap_exhausted"  # кап ходов — финальный вызов без тулов
EVENT_AGENT_DEGRADE = "agent.degrade"  # деградация-исход (reason)
EVENT_AGENT_ANSWER = "agent.answer"  # финальный ответ (source)
EVENT_AGENT_RETRIEVE = "agent.retrieve"  # retrieval контура ДЗ-03 (docs, source_refs)
EVENT_GRAPH_NODE = "graph.node"  # FSM: содержательный узел вошёл (node; S04, ADR-002 §2)
# FSM (S58/feat-033): содержательный узел ВЫШЕЛ — отдельный факт, не поле
# graph.node (ruling Q2: семантика «вошёл» держит OTel-спаны/console/pg-sink/
# status-кадр). payload: node, latency_ms, retry_count, exit_kind (ok|error|
# paused). paused — GraphInterrupt (clarify): узел не завершён и будет
# переисполнен на resume, такой этап НЕ «done».
EVENT_GRAPH_NODE_EXIT = "graph.node.exit"
PAYLOAD_EXIT_KIND = "exit_kind"
PAYLOAD_RETRY_COUNT = "retry_count"
EXIT_KIND_OK = "ok"
EXIT_KIND_ERROR = "error"
EXIT_KIND_PAUSED = "paused"
# Сверка ревизий графа на старте прогона (S35): action = synced|fresh|unavailable
EVENT_GRAPH_SYNC = "graph.sync"
# Проверка свежести снимка схемы перед прогоном (S11003): action =
# fresh|stale|missing|unavailable; хэши/деталь ошибки — только в событии (S9)
EVENT_SCHEMA_FRESHNESS = "schema.freshness"
# FSM resolve_access: сбой чтения прав — деталь сбоя оператору (JSONL), не
# пользователю (S9/ревью S05 Important-1: отказ в state — фиксированный текст)
EVENT_RESOLVE_RIGHTS_UNAVAILABLE = "resolve.rights_unavailable"
# FSM clarify (S08): приостановка на уточняющем вопросе (interrupt +
# checkpointer; оператору — сцена «вопрос ждёт ответа»). Событие
# clarify.interrupt пишет РАННЕР (факт паузы; resume-визит узла ре-исполняется —
# узел не отличает паузу от продолжения). Единственный interrupt-узел канона —
# clarify (state-agent v1.6); появление других interrupt-узлов — переименование
# в graph.interrupt (ревью S08 Minor-10).
EVENT_CLARIFY_INTERRUPT = "clarify.interrupt"
# HTTP-вход agent-api (S50/feat-027, ADR-012 R3): попытка resume чужого thread_id —
# оператору (security §3: клиенту 404, существование не раскрывается).
# payload: user_id (caller), thread_id
EVENT_SESSION_OWNER_REJECTED = "session.owner_rejected"
# HTTP-вход agent-api (S50): непойманное исключение на границе API (catch-all,
# BL-047). Пользователю — фиксированный `fail`-контракт; оператору — класс
# ошибки и thread_id (без message/PII). payload: error_class, thread_id
EVENT_API_BOUNDARY_FAIL = "api.boundary_fail"
# Guardrails времени выполнения (S51/feat-028; security §3): отказ до запуска
# графа. Имя — без суффикса категории (S18 маппит события в метрики по имени):
# `guardrail_block` несёт payload category ("length"|"injection"|"injection_indirect"),
# user_id, length, limit[, thread_id]; `rate_limited` — user_id, retry_after_s
# [, thread_id]. Текста вопроса в событиях нет (observability §2.2).
EVENT_GUARDRAIL_BLOCK = "guardrail_block"
EVENT_RATE_LIMITED = "rate_limited"
# FSM (S08, ревью Important-2): сбой хранилища сессий (Valkey) — деталь оператору,
# не пользователю; раннер переводит в валидный fail-исход
EVENT_CHECKPOINT_UNAVAILABLE = "checkpoint.unavailable"
# V5 node events (S10–S15: plan_joins/skeleton/generate_sql/validate_sql/
# diagnose/execute/interpret/degrade) удалены в S11013 вместе с мёртвыми
# узлами; целевой контур пишет graph.node/exit, llm.*, solve.step и solve.tool.
EVENT_LLM_COMPLETE = "llm.complete"
EVENT_LLM_RETRY = "llm.retry"
EVENT_LLM_TIMEOUT = "llm.timeout"
EVENT_LLM_REJECT = "llm.reject"
EVENT_LLM_BREAKER_OPEN = "llm.breaker_open"
EVENT_LLM_BUDGET_STOP = "llm.budget_stop"

# --- Ключи payload llm.* и служебных событий писателя (S49/feat-026) ---
# Единый источник для эмиттера (адаптер LLMProvider) и писателя query_trace:
# node_timings собирается из событий llm.* — литерал ключа в двух местах
# разъедется при правке (AGENTS.md Working Rules).
PAYLOAD_NODE = "node"  # текущий узел FSM (из graph.node) — восстанавливает писатель
PAYLOAD_ATTEMPT = "attempt"  # порядковый llm.*-вызов внутри узла
PAYLOAD_ROLE = "role"  # роль модели (cheap/mid/strong) у llm.*
PAYLOAD_TTFT_MS = "ttft_ms"  # TTFT стрима; None — честно у буферизованного вызова
PAYLOAD_TIMEOUT_S = "timeout_s"  # лимит таймаута шлюза у llm.timeout
PAYLOAD_TIMEOUT = "timeout"  # признак таймаута в node_timings
PAYLOAD_CACHE_HIT = "cache_hit"  # семантического кэша нет (S16) — false
PAYLOAD_OUTCOME = "outcome"  # исход события (sql.query)
PAYLOAD_COST_RUB = "cost_rub"  # стоимость llm.*-вызова
PAYLOAD_LATENCY_MS = "latency_ms"  # длительность операции, мс
# --- Канал SQL (S18/feat-018): обёртка `SQLExecutor` эмитит факт исполнения ---
# Текста SQL в событии НЕТ (observability §2.2): только идентификаторы/счётчики.
# payload: datasource, outcome (ok|error), latency_ms, row_count, truncated
# [, error_class]. Спан `sql.execute` строит sink OTel — авто-инструментация
# psycopg запрещена: `db.statement` понёс бы текст SQL.
EVENT_SQL_QUERY = "sql.query"
PAYLOAD_DATASOURCE = "datasource"
PAYLOAD_ROW_COUNT = "row_count"
PAYLOAD_TRUNCATED = "truncated"
PAYLOAD_ERROR_CLASS = "error_class"
# Fail-open писателя трейса (security §2.2): недоступная БД трейса не ломает
# прогон — событие в JSONL/консоль, ответ пользователю не теряется.
EVENT_TRACE_WRITE_FAILED = "trace_write_failed"

# Refresh-job админ-контура (S11028, ADR-015 §4 п.7, observability.md v1.30):
# фоновая цепочка ingest → index-knowledge → sync-graph. payload: job_id,
# status; у started — started_by, у finished/failed — duration_ms, steps
# (имя+статус шагов, без каталога/данных/секретов), у failed — failed_step.
# События эмитятся через AppRuntime.record_event (резидентный tracer).
EVENT_REFRESH_JOB_STARTED = "refresh.job.started"
EVENT_REFRESH_JOB_FINISHED = "refresh.job.finished"
EVENT_REFRESH_JOB_FAILED = "refresh.job.failed"

# ReAct solve (S11004, ADR-014 §4.2/§4.7): шаг инструмента через ToolGateway —
# аудит каждого вызова. payload: tool, step, status, latency_ms, retryable,
# policy_denied, truncated, remaining_llm_calls, remaining_rub[, error_class];
# аргументов/SQL/данных/PII/секретов в событии нет (только имя инструмента и
# факты). policy_denied=true — основание для строки agent_audit (класс
# acl_denied собирает PgTraceWriter из target solve.tool).
EVENT_SOLVE_TOOL = "solve.tool"
PAYLOAD_TOOL = "tool"
PAYLOAD_STEP = "step"
PAYLOAD_STATUS = "status"
PAYLOAD_RETRYABLE = "retryable"
PAYLOAD_POLICY_DENIED = "policy_denied"
PAYLOAD_REMAINING_LLM_CALLS = "remaining_llm_calls"
PAYLOAD_REMAINING_RUB = "remaining_rub"
# Статусы вызова инструмента в событии solve.tool
TOOL_STATUS_OK = "ok"
TOOL_STATUS_DENIED = "denied"  # ACL/политический отказ
TOOL_STATUS_REJECTED = "rejected"  # неизвестный инструмент/аргументы/кап
TOOL_STATUS_ERROR = "error"  # ошибка обработчика (ретраибельное наблюдение)

# ReAct solve (S11005, ADR-014 §4.7): шаг петли reason/act — решение кода по
# типизированному состоянию. payload: node (reason|act), step, route, status,
# latency_ms[, tool, role, truncated, error_class], m1_failures, sql_failures,
# remaining_llm_calls, remaining_rub. Сырого SQL, аргументов, строк данных,
# текста reason/PII/секретов в событии нет; факты инструмента — в solve.tool.
EVENT_SOLVE_STEP = "solve.step"
PAYLOAD_ROUTE = "route"
PAYLOAD_M1_FAILURES = "m1_failures"
# S11008/R4: последовательные неудачные SQL-попытки (ремонт SQL) в solve.step.
PAYLOAD_SQL_FAILURES = "sql_failures"
# Кодовые маршруты шага петли (значения payload.route)
ROUTE_ACT = "act"  # reason: действие разобрано → act
ROUTE_CONTINUE = "continue"  # act: наблюдение принято → следующий reason
ROUTE_FINISH = "finish"  # act: гейт finish принят → interpret
ROUTE_CLARIFY = "clarify"  # act: ask_clarification принят → clarify (S11009)
ROUTE_RETRY = "retry"  # reason: невалидное действие → M1-повтор reason
ROUTE_DEGRADE = "degrade"  # неретраибельный отказ/ACL/исчерпан M1
ROUTE_BUDGET_STOP = "budget_stop"  # исчерпан кап/дедлайн/₽

# BL-004 (требование владельца): результат тулa показывается строками данных,
# хоть обрезанными; единый контракт эмиссии (apps.cli) и рендера (ConsoleTracer)
OBSERVATION_PREVIEW_ROWS = 5


@runtime_checkable
class Tracer(Protocol):
    def record(self, trace: Trace) -> None:
        """Записать одно событие наблюдаемости (fmt-нейтрально для адаптера OTel)."""
        ...
