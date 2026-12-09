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
# FSM resolve_access: сбой чтения прав — деталь сбоя оператору (JSONL), не
# пользователю (S9/ревью S05 Important-1: отказ в state — фиксированный текст)
EVENT_RESOLVE_RIGHTS_UNAVAILABLE = "resolve.rights_unavailable"
# FSM clarify (S08): вердикт классификатора + приостановка на уточняющем вопросе
# (interrupt + checkpointer; оператору — сцена «вопрос ждёт ответа»). Событие
# clarify.interrupt пишет РАННЕР (факт паузы; resume-визит узла ре-исполняется —
# узел не отличает паузу от продолжения). Единственный interrupt-узел канона —
# clarify (state-agent v1.6); появление других interrupt-узлов — переименование
# в graph.interrupt (ревью S08 Minor-10)
EVENT_CLARIFY_VERDICT = "clarify.verdict"
EVENT_CLARIFY_INTERRUPT = "clarify.interrupt"
# FSM clarify (S08): сбой классификации (LLM/retrieval) — деталь сбоя оператору
# (JSONL), не пользователю (S9-политика — прецедент resolve.rights_unavailable)
EVENT_CLARIFY_UNAVAILABLE = "clarify.unavailable"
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
# FSM plan_joins (S10): вердикт планера (исходы PlanJoinsResult) + сбой ноги
# (retrieval/граф/ранжирование) — деталь оператору в JSONL, не пользователю (S9);
# payload — факты (outcome/graph_version/candidate_tables), без текстов плана
EVENT_PLAN_JOINS_VERDICT = "plan_joins.verdict"
EVENT_PLAN_JOINS_UNAVAILABLE = "plan_joins.unavailable"
# FSM build_skeleton (S10): дефект каркаса на узле чистого кода (план не дошёл/
# не валиден) — fail-closed в degrade, деталь дефекта оператору (S9-прецедент)
EVENT_SKELETON_UNAVAILABLE = "skeleton.unavailable"
# FSM build_skeleton (S58/feat-033): скелет собран — таблицы плана и пары
# join-рёбер из JoinPlan (доступ уже отфильтрован plan_joins, ruling Q4);
# текст SQL/предикатов и значения ключей не идут. payload: tables, join_edges.
EVENT_SKELETON_BUILT = "skeleton.built"
PAYLOAD_TABLES = "tables"
PAYLOAD_JOIN_EDGES = "join_edges"
PAYLOAD_JOIN_FROM = "from"
PAYLOAD_JOIN_TO = "to"
PAYLOAD_COST_RUB = "cost_rub"
# Ключи payload вердиктов (проекция `step` в composition.run_events):
# plan_joins.verdict — кандидаты после ACL; execute.probe — вердикт и счётчики.
PAYLOAD_CANDIDATE_TABLES = "candidate_tables"
PAYLOAD_VERDICT = "verdict"
PAYLOAD_COUNTS = "counts"
# FSM generate_sql (S10): вердикт генератора (sql/fail, эскалация M1) + сбой —
# payload факты (outcome/llm_calls/escalated/tables), БЕЗ SQL-текста (D-022-аналог)
EVENT_GENERATE_SQL_VERDICT = "generate_sql.verdict"
EVENT_GENERATE_SQL_UNAVAILABLE = "generate_sql.unavailable"
# FSM validate_sql (S11): вердикт рубежа безопасности (ok/hallucination/denied —
# ADR-005 §4) + сбой (дефект каркаса/недоступный каталог — fail-closed в degrade,
# деталь оператору); payload факты (outcome/issue-счёт/enforced_limit), БЕЗ
# SQL-текста (D-022-аналог)
EVENT_VALIDATE_SQL_VERDICT = "validate_sql.verdict"
EVENT_VALIDATE_SQL_UNAVAILABLE = "validate_sql.unavailable"
# FSM validate_sql (S70/BL-067 0.4): ревизия каталога мира (fingerprint A′,
# information_schema.columns под ролью планировщика в схеме мира) — проба в
# '*'-сцене, где узел читает каталог колонок; результат — ключ кэша каталога
# A-lite (волна 2) и сигнал GRANT-дрейфа. Вердикт валидатора не меняет.
# payload: catalog_revision, tables_count; константа ключа — PAYLOAD_CATALOG_REVISION.
EVENT_CATALOG_REVISION = "catalog.revision"
PAYLOAD_CATALOG_REVISION = "catalog_revision"
# SourceCatalog A-lite (S81/BL-067 2.6, R6): кэш колонок по ревизии снимка.
# hit — все запрошенные таблицы из кэша; miss — заполнение из снимка (`reason`:
# new — кэша не было, revision_change — смена ревизии, partial — новые таблицы
# при той же ревизии). payload: catalog_revision, tables_count,
# fresh_tables_count, reason (у miss); без DSN и текстов исключений.
EVENT_SOURCE_CATALOG_CACHE_HIT = "source_catalog.cache_hit"
EVENT_SOURCE_CATALOG_CACHE_MISS = "source_catalog.cache_miss"
# SourceCatalog reconciliation/свежесть (S82/BL-067 2.7–2.8, R7):
# `reconciled` — INFO на ingest (verdict + счётчики классов); `stale` —
# WARNING при устаревании (reason: age|revision_mismatch, age_s);
# `incomplete` — WARNING при блокерах восстановления реестра/снимка
# (classes: класс→счётчик); `unavailable` — WARNING сбоя заголовка/пробы;
# `refused` — отказ прогона гейтом (status/reason). Имена таблиц/колонок в
# payload НЕ уходят — только счётчики (они в reconciliation jsonb); DSN,
# текстов исключений и комментариев нет.
EVENT_SOURCE_CATALOG_STALE = "source_catalog.stale"
EVENT_SOURCE_CATALOG_INCOMPLETE = "source_catalog.incomplete"
EVENT_SOURCE_CATALOG_RECONCILED = "source_catalog.reconciled"
EVENT_SOURCE_CATALOG_UNAVAILABLE = "source_catalog.unavailable"
# BL-104(3): fail-open сбой живой пробы — отдельно от блокирующего unavailable.
EVENT_SOURCE_CATALOG_PROBE_ERROR = "source_catalog.probe_error"
EVENT_SOURCE_CATALOG_REFUSED = "source_catalog.refused"
PAYLOAD_REASON = "reason"
PAYLOAD_STATUS = "status"
PAYLOAD_AGE_S = "age_s"
PAYLOAD_CLASSES = "classes"
PAYLOAD_TABLES_COUNT = "tables_count"
PAYLOAD_FRESH_TABLES_COUNT = "fresh_tables_count"
# Capability-check источника (S76/BL-067 1.5, R11): честный статус рубежа 5 на
# внешнем источнике. `capability.check` — INFO-снимок на старте и при смене
# снимка (имя, статус, причина; не каждый цикл); `capability.fail` — WARNING при
# новом FAIL любой проверки (RLS — сигнал дрейфа, гейт — по overall обязательных);
# `capability.unavailable` — сбой самой пробы. payload: overall,
# checks (имя→статус), reasons (имя→код), details (безопасные числа/имена),
# failed (имена FAIL). Текста DSN/пароля в payload нет (observability §2.2).
# CI-гейт активации рёбер (S83/BL-067 3.1; ADR-006 §4.2, ADR-013 §4a.9): гейт —
# детерминированный код, пробы — отдельной ролью. `edge_ci.run` — итог прогона
# (edges, verdict counts, dry_run); `edge_ci.check` — факт одной проверки ребра;
# `edge_ci.verdict` — итог ребра. payload: edge_id, check, status/code, verdict,
# counts — БЕЗ имён таблиц/колонок, значений ключей, SQL с литералами и DSN.
EVENT_EDGE_CI_RUN = "edge_ci.run"
EVENT_EDGE_CI_CHECK = "edge_ci.check"
EVENT_EDGE_CI_VERDICT = "edge_ci.verdict"
# Активация ребра (S84/BL-067 3.2; ADR-013 §4a.10): `activated` — переход
# draft→active состоялся (edge_id, version, reviewed_at, actor — роль канала, не
# identity пользователя); `refused` — отказ гейта/свежести (edge_id, code).
# Значений ключей, SQL, DSN в payload нет.
EVENT_EDGE_CI_ACTIVATED = "edge_ci.activated"
EVENT_EDGE_CI_REFUSED = "edge_ci.refused"
# Очередь FK-кандидатов (S90/BL-105; ADR-006 §4.4): evidence проб обогащает
# очередь, но решение владельца не меняет. `fk_candidate.run` — итог прогона
# (candidates, verdict counts, writes written/unchanged); `fk_candidate.verdict` —
# вердикт кандидата. payload: candidate_id, verdict, counts — без имён таблиц,
# значений ключей и DSN.
EVENT_FK_CANDIDATE_RUN = "fk_candidate.run"
EVENT_FK_CANDIDATE_VERDICT = "fk_candidate.verdict"
PAYLOAD_CANDIDATE_ID = "candidate_id"
PAYLOAD_WRITES = "writes"
PAYLOAD_EDGE_ID = "edge_id"
PAYLOAD_CHECK = "check"
PAYLOAD_CODE = "code"
PAYLOAD_COUNTS = "counts"
PAYLOAD_DRY_RUN = "dry_run"
PAYLOAD_VERSION = "version"
PAYLOAD_REVIEWED_AT = "reviewed_at"
PAYLOAD_ACTOR = "actor"
EVENT_CAPABILITY_CHECK = "capability.check"
EVENT_CAPABILITY_FAIL = "capability.fail"
EVENT_CAPABILITY_UNAVAILABLE = "capability.unavailable"
PAYLOAD_OVERALL = "overall"
PAYLOAD_CHECKS = "checks"
PAYLOAD_REASONS = "reasons"
PAYLOAD_DETAILS = "details"
PAYLOAD_FAILED = "failed"
# FSM diagnose_error (S14): вердикт разбора (класс/подсказка в state.diagnosis,
# futile → degrade без ретрая — ADR-005) + сбой разбора (шлюз/M1 — ретрай не
# назначается, деталь оператору); payload факты (error_class/retry_futile/
# llm_calls), БЕЗ SQL-текста (D-022-аналог)
EVENT_DIAGNOSE_VERDICT = "diagnose.verdict"
EVENT_DIAGNOSE_UNAVAILABLE = "diagnose.unavailable"
# FSM execute_sql (S14): факт COUNT-пробы при 0 строк (state-agent v1.7 — probe
# не узел, код визита execute_sql); payload факты (tables/counts/verdict), БЕЗ
# SQL-текста (D-022-аналог)
EVENT_EXECUTE_PROBE = "execute.probe"
# FSM execute_sql (S14): fail-closed дефект каркаса (identity/sql/скелет — подмена)
# или сбой самой COUNT-пробы — деталь оператору, не пользователю (S9-прецедент
# skeleton.unavailable); маршрут — degrade без diagnose (FLAG_EXECUTE_DEFECT)
EVENT_EXECUTE_UNAVAILABLE = "execute.unavailable"
# FSM interpret_result (S15): вердикт финального объяснения (strong) + сбой;
# payload факты (outcome/flags/cost_rub/row_count), БЕЗ текста ответа и БЕЗ
# строк данных (R7 ARCH-GATE S15)
EVENT_INTERPRET_VERDICT = "interpret.verdict"
EVENT_INTERPRET_UNAVAILABLE = "interpret.unavailable"
# FSM degrade (S15): отказ по правам бизнес-понятиями (mid + санитайзер R1);
# payload факты (cause/has_variant), текст отказа не дублируется; reason —
# llm/budget у сбоя (R5 ARCH-GATE S15)
EVENT_DEGRADE_VERDICT = "degrade.verdict"
EVENT_DEGRADE_UNAVAILABLE = "degrade.unavailable"

# --- Семья llm.* (BL-005, S15 Task 4): единый источник имён для эмиттера
# (openai_provider) и рендерера (console_tracer) — прецедент EVENT_AGENT_*/graph.* ---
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
PAYLOAD_OUTCOME = "outcome"  # исход события (вердикты узлов, sql.query)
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

# BL-004 (требование владельца): результат тулa показывается строками данных,
# хоть обрезанными; единый контракт эмиссии (apps.cli) и рендера (ConsoleTracer)
OBSERVATION_PREVIEW_ROWS = 5


@runtime_checkable
class Tracer(Protocol):
    def record(self, trace: Trace) -> None:
        """Записать одно событие наблюдаемости (fmt-нейтрально для адаптера OTel)."""
        ...
