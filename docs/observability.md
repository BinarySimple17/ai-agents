# Observability — наблюдаемость Text-to-SQL Agent

- **Статус:** Принято v1.32 (2026-12-25 — S11030/ADR-006 §4.4, ADR-015 §4 п.8: очередь заявок — `admin.mutation` с action `proposal.dismiss` (`object_type=proposal`, `object_id=<proposal_id>`), отдельное семейство `admin.proposal.*` не вводится; аудит `agent_admin_audit_log` — тот же action в транзакции dismiss, before/after только `status` без `question_sample`; отказ 404/409/422 — без аудита/события). v1.31 (2026-12-25 — S11029/ADR-015 §4 п.8: мутации реестра связей — `admin.mutation` с actions `relationship.create`/`relationship.update`/`relationship.replace`/`relationship.activate`/`relationship.deprecate` (`object_type=relationship`, `object_id=<edge_id>`; для `replace` — старый id и `new_edge_id` в payload); отдельное семейство `admin.relationship.*` не вводится; аудит `agent_admin_audit_log` — те же actions в транзакции мутации (replace — две записи: старый и новый id), before/after без секретов/DSN; авто-refresh — из той же транзакции через `enqueue_refresh_in_tx`, события `refresh.job.*` — как в S11028). v1.30 (2026-12-24 — S11028/ADR-015 §4 п.7: реализованы `refresh.job.started`/`refresh.job.finished`/`refresh.job.failed` (payload `job_id`, `status`, `duration_ms`, `steps` (имя+статус, без detail/данных), `failed_step`, `error` при сбое старта/стора; `started` — `started_by`; эмитятся через `AppRuntime.record_event` резидентного tracer) и мутации каталога/ручного запуска — `admin.mutation` с actions `catalog.update`/`catalog.add`/`catalog.delete` (`object_type=catalog`, `object_id=<table>`, `table_name`) и `refresh.start` (`object_type=refresh_job`, `object_id=<job_id>`); отдельное семейство `admin.catalog.*` не вводится; аудит мутаций — `agent_admin_audit_log` в транзакции мутации вместе с постановкой refresh; ошибки шагов — безопасным текстом без DSN/секретов). v1.29 (2026-12-24 — S11027/ADR-015 v1.1 + D-087: матрица прав `agent_permissions` — событие `admin.mutation` с action `permission.upsert`/`permission.delete`, `object_type=permission`, `object_id=<role>:<table_name>`, полями `role`/`table_name` (без колонок); снимок схемы недоступен/отсутствует/повреждён при валидации — 503 `admin.unavailable`; SoT аудита — append-only `agent_admin_audit_log`, before/after без секретов/DSN). v1.28 (2026-12-24 — S11026/ADR-015 v1.1: реализованы `admin.mutation` (`actor_user_id`, `action`, `object_type`, `object_id`) и `admin.access_denied` (403 CSRF/Origin, `reason=csrf_failed`, `user_id`, `path`); `identity_rejected` (`reason=admin_required`) и `admin.unavailable` также в сервисе `auth`; зарезервированы `refresh.job.*`). v1.27 (2026-12-24 — S11025/ADR-015: события админ-контура — `identity_rejected` расширен 403 не-админу на `/admin/*` (`reason=admin_required`), `admin.unavailable` (503 недоступность control-БД), зарезервированы `admin.mutation`/`admin.access_denied`/`refresh.job.{started,finished,failed}` (S11026–S11029); аудит мутаций — append-only `agent_admin_audit_log`). v1.26 (2026-12-19 — S11013: V5-события вердиктов узлов (`clarify.verdict`, `plan_joins.*`, `skeleton.*`, `generate_sql.*`, `validate_sql.*`, `diagnose.*`, `execute.*`, `interpret.*`, `degrade.*`) удалены из порта/рендеров/OTel/PgWriter; актуальный поток — `graph.node`/`graph.node.exit`, `clarify.interrupt`, `schema.freshness`, `graph.sync`, `llm.*`, `solve.step`, `solve.tool`, `sql.query`, guardrail/API события; декоративная метрика `agent_validator_rejects_total` удалена (validator — ReAct-инструмент, отказы видны в `agent_react_tool_calls_total{status}`); `PgTraceWriter` читает целевой `solve.artifact` и `budget_used`, аудит `acl_denied` — из `solve.tool(policy_denied)`. v1.25 — 2026-12-19 — S11011/D-072: eval-блок ReAct в отчёте (`cases[i].react`/`summary.react`: steps/llm_calls/tool_calls/m1_failures/sql_failures/clarify_rounds/row_count/truncated/incomplete + cost из `v_eval_runs`), без SQL/строк/PII; eval-only захват строк — только память раннера, не телеметрия; существующие ключи/гейты/события/SSE не менялись). v1.24 (2026-12-19 — S11015/D-071: SQL-контур solve — `CONNECTION`/`READ_ONLY` non-retryable (`solve.tool.retryable=false`, `policy_denied=false`, `solve.step route=degrade`, без роста `sql_failures`), `UNKNOWN`/`TIMEOUT`/`SYNTAX`/`SEMANTICS` остаются ретраибельными; контракт событий/SSE не менялся). v1.23 (2026-12-19 — S11010: `solve.step` проецируется в SSE-кадр `step` по белому списку (openapi 1.4.0: `tool`/`step`/`error_class`/`remaining_llm_calls`/`remaining_rub`, без phase; `solve.tool` остаётся трассой/метриками); метрики ReAct в `OtelTelemetry` (`agent_react_steps_total`, `agent_react_tool_calls_total`, `agent_react_errors_total`, `agent_acl_denied_total`, `agent_clarify_total`, гистограмма `agent_react_remaining_rub`); `interpret` — детерминированный из компакта/санитизированного summary, дисклеймер неполного; `finish`-гейт с компактом и M1). v1.22 (2026-12-19 — S11009: `ask_clarification`/целевой clarify — `solve.step` получил код-маршрут `clarify` (`ROUTE_CLARIFY`) при успешном `ask_clarification`; целевая пауза `interrupt/resume` пишет существующее событие `clarify.interrupt` из раннера (thread_id/user_id/question, без сырого ответа и без новых событий); `clarify.verdict` остаётся только у V5-классификатора; ответ пользователя и внутренний `ClarifyRequest` в события/JSONL не попадают; терминалы `clarify_rounds_exhausted`/`clarify_empty_answer`/`clarify_session_expired`/`resume_without_interrupt` — безопасные кодовые тексты). v1.21 (2026-12-19 — S11008: SQL-контур solve — `check_cost` через EXPLAIN без ANALYZE, `execute_query` probe/final, SQL-ремонт с отдельным `sql_failures`/M1/капами; событие `solve.step` несёт `sql_failures`, новых событий нет). v1.20 (2026-12-19 — волна backlog-minors: BL-104/106: единый парсер формы JSONB-снимка `parse_snapshot_tables`, санитизация `finish.summary` снимает CSI+OSC, `finish` проверяется по word-boundary; решение по embed — D-066; BL-100: loopback-нормализация DSN и env контейнера в `infra-up`). v1.19 (2026-12-18 — S11006: целевой ReAct-маршрут — единственный исполняемый в runtime (CLI/API/frontend/eval через `answer_question`); события `solve.step`/`solve.tool` и `graph.node` пишутся на каждом прогоне; `interpret` — детерминированный гейт после валидного `finish` (без LLM-события); `degrade`/`budget_stop` — безопасные кодовые тексты, `budget_used`/`cost_rub` — из `BudgetGuard`; SSE-проекция `run_events` пока знает только V5-вердикты — ReAct-панели в BL-105 (контракт `step` не ломался). v1.18 (2026-12-18 — S11005 fix: `solve.step`/`SolveCounters.llm_calls` считает только `LLMProvider.complete`; вызов `embed` в `search_knowledge` в счётчик LLM-вызовов solve не входит — стоимость эмбеддингов на стороне шлюза/провайдера (D-025), отдельный лимит — D-066 (2026-12-19): не вводится до тарификации/учёта на стороне шлюза (BL-104 закрыт); внутренний типизированный артефакт/финал наблюдения исключён из payload/трассы — в события попадают только факты). v1.17 (2026-12-18 — S11005: событие `solve.step` — шаг петли `reason`/`act`: node, step, route, status, latency_ms, m1_failures, remaining_llm_calls, remaining_rub[, tool, role, truncated, error_class], без SQL/аргументов/данных/PII; константы — порт Tracer; `solve.tool` (S11004) — факты вызова инструмента). v1.16 (2026-12-18 — S11004: событие `solve.tool` — аудит каждого вызова `ToolGateway`: tool/step/status/latency_ms/retryable/policy_denied/truncated/remaining_llm_calls/remaining_rub/error_class, без аргументов/SQL/данных/PII; `policy_denied=true` → строка `agent_audit` класса `acl_denied`; константы — порт Tracer). v1.15 (2026-12-18 — S11014: `schema.freshness` — команда восстановления `make refresh-schema`; `make refresh-schema` — штатная цепочка снимок → знания → граф). v1.14 (2026-12-18 — S11003: событие `schema.freshness` —
  сверка живой ревизии business-схемы со снимком перед прогоном; action
  fresh|stale|missing|unavailable, хэши/деталь ошибки только в событии). v1.13 (2026-12-05 — S62/BL-086: `degrade.verdict{cause}` —
  `generator` при исчерпании fuse генератора в цикле validate→diagnose→retry
  (ранее такой исход маркировался `technical`); список cause дополнен
  `plan_exhausted` (S34) — реестр событий синхронизирован с кодом).
  v1.12 (2026-12-04 — S56: S55/feat-032 — представление
  `v_eval_runs` (миграция 0015) как не-PII подмножество `query_trace` для eval-отчёта;
  читает `agent_analytics`; вопрос/SQL/допущения остаются в базовой таблице).
  v1.11 (2026-12-03 — S54/feat-031: Prometheus скрейбит
  `agent-api:8000` по сети `telemetry`; через Envoy `/metrics`, `/livez`,
  `/readyz` отдаются 404; у контейнеров профиля `gateway` свои healthchecks —
  `docker compose --wait`). История v1.10 (2026-12-02 — S18/feat-018: live-стек построен —
  OTel-спаны OTLP/HTTP → Jaeger, метрики §2.3 на `/metrics` `agent-api`, JSON-логи,
  compose-профиль `observability` + дашборд/алерты по §4; механизм спанов — sink
  событий + обёртки, авто-инструментация psycopg/httpx/fastapi выключена; R2:
  validator только hallucination/deny, cache заведён без эмиссии, breaker —
  observable-gauge; trace_id = OTel id корневого спана). **История ревизий:**
  v1.10 (2026-12-02 — S18: live-стек ADR-010 v1.4 — OTLP→Jaeger, метрики §2.3 на `agent-api`, JSON-логи, профиль observability, BL-023). v1.9 (2026-12-02 — S36: источник `/metrics` — целевой `agent-api` (BL-047, веха V5); Streamlit-демо не строится (D-040); до BL-047 в силе запись ADR-010 v1.2. v1.8 — S35, E3b: +`graph.sync` — сверка ревизий графа на старте прогона (action: synced|fresh|unavailable, user_id/trace_id; composition-обёртка GraphSyncRunner, ADR-006 §4.3 v1.11); реестр событий дополнен. v1.7 (2026-11-28 — S33, аудит A3/A4/A7: `diagnose.verdict` — три контура разбора (futile/semantics — код без LLM, enum тула без futile-классов, retry_futile — решение только кода); `validate_sql.unavailable` — +дефект стыка «каталог колонок не покрывает '*'-таблицу» (R1); stdout-политика A7 — сырой текст БД уходит в внутренний канал `error["detail"]` → diagnose, CLI печатает фиксированный `message` и только при отсутствии текста ответа). v1.6 (2026-11-22 — S15/feat-015: события финального контура `interpret.*`/`degrade.*` (R7 ARCH-GATE S15) + константы `EVENT_LLM_*` в порту Tracer (BL-005). v1.5 — 2026-11-19: консольные этапы CLI: события `agent.*` через порт Tracer, ConsoleTracer/TeeTracer, stderr/stdout-политика — S21/BL-004, D-022. v1.4 — 2026-11-18: синхронизация с ревью-03: OTel-instrumentation fastapi/psycopg/httpx (развёртывание N1 — c4-l2 v1.8); аудит S8 — отдельная append-only таблица `agent_audit`, отдельно от трейсов; PII-редакция. v1.3 — источник `/metrics`: Streamlit-демо; v1.2 — live-стек (ADR-010): Jaeger вместо Tempo, без коллектора)
- **Назначение:** операционный уровень поверх prd FR-11 и NFR-1/2/6/8: что собираем,
  где хранится, что считаем, на какие пороги смотрим. Состав стека и его альтернативы —
  ADR-010; здесь — контракты сигналов и реакции. PII-политика телеметрии согласована
  с security.md §2–3.
- **Связанные документы:** prd.md (FR-11; NFR-1/2/6/8 — пороги), ADR-010 (стек),
  er-data-model.md (`query_trace` — system of record), security.md (аудит-события,
  PII), ADR-007 (рантайм-конверт, пересчёт экономики §7), RISKS.md (ранние индикаторы),
  c4-l2-container.md (Observability Plane)

---

## 1. Принцип: NFR — это SLO

Пользовательский симптом один: **«вопрос не получил хороший ответ»** — медленно
(NFR-1), дорого (NFR-2), некорректно (NFR-6), упало (NFR-8). Эти NFR и есть SLO
системы; пороги зафиксированы в prd §5 и продублированы в таблице §4.

Контур двухслойный (ADR-010): **live-слой** — спаны OTLP в Jaeger (из любого
процесса, включая CLI) и метрики на `/metrics` долгоживущего процесса — `agent-api`
(построен S50/feat-027, BL-047) под скрейпом Prometheus (стек построен S18),
дашборды и поиск трейсов в Grafana,
уведомления Alertmanager (webhook: email/Telegram — уведомление, не пейджинг:
дежурства нет); **аналитический слой** — `query_trace` (навсегда): eval-сет,
отчёты, экономика по горизонту.

Объёмы: сотни–тысячи прогонов/мес × ~2 КБ на трейс = десятки МБ/мес — это обосновывает
семплирование 100% и retention по умолчанию (Prometheus ~15д, Jaeger ~14д).
«Watch the watcher»: self-metrics коллектора и up-таргеты всех бэкендов — панель
в той же Grafana.

## 2. Сигналы

### 2.1. Trace — два слоя (ADR-010 §4)

- **`query_trace` — system of record** (FR-11, er-data-model): один запрос = одна
  строка, append-only, хранится весь срок проекта. Бизнес-payload: question,
  assumptions, join_plan (`edge_id` рёбер), **`graph_version`** (снапшот реестра, по
  которому считали), sql, retry_count, latency_ms, cost_rub, cache_hit, status,
  incomplete / truncated / approximate, **`ttft_ms`**, **`node_timings` (jsonb)** —
  по-узловые события LLM-вызовов:

```json
[{"node": "reason", "role": "mid", "model": "deepseek-v4.1-flash",
  "attempt": 2, "ttft_ms": 1400, "latency_ms": 5200,
  "tokens_in": 3100, "tokens_out": 210, "cost_rub": 0.18,
  "cache_hit": false, "timeout": false}]
```

  Единственная точка записи — адаптер `LLMProvider` (порт, c4-l2). На нём стоят
  eval-сет (R-P1), калибровка T1/T2 и пересчёт экономики §7 ADR-007 — поэтому
  `node_timings` живёт в БД независимо от retention телеметрии.
  **Построено (S49/feat-026):** писатель `PgTraceWriter` — второй sink порта `Tracer`
  рядом с `JsonlTracer` (роль `agent_trace`, миграция 0013); PII-поля строки передаёт
  composition-обёртка раннера снимком терминального state. `node`/`attempt` событий
  `llm.*` восстанавливает писатель по `graph.node`; `ttft_ms` — из стрима, `NULL` у
  буферизованного вызова. Fail-open: недоступная БД трейса не ломает прогон —
  событие `trace_write_failed`, ответ пользователю не теряется.
- **OTel-спаны — операционный слой (построено S18/feat-018):** корневой спан
  прогона (`agent.run`, trace_id = OTel trace id), по спану на узел FSM
  (`node.<имя>`), LLM-вызов (node, role, model, tokens, cost_rub, ttft_ms,
  latency — числа) и выполнение SQL (datasource, row_count, truncated). Механизм —
  **sink события порта `Tracer`**: обёртки адаптеров только эмитят события
  (`sql.query` — обёртка `SQLExecutor` в composition), спаны строит один
  `OtelTelemetry`; авто-инструментация psycopg/httpx/fastapi **не включается** —
  `db.statement` и HTTP-payload понесли бы текст вопроса/SQL (PII §2.2). В порту
  нет терминального события: корневой спан открывается на `agent.start`,
  закрывается финализатором composition снимком терминального state (ruling R1
  ARCH-GATE S18). Clarify-пауза: `pause_run` закрывает спан узла и оставляет
  корень открытым до resume; брошенный прогон снимается TTL-sweep (TTL от
  момента паузы = `CLARIFY_SESSION_TTL_S`) с исходом `clarification`. Профиль
  алертов поднимается `make infra-obs-alerts-up`; live-гейт доставки —
  `OBSERVABILITY_ALERTS=1` (иначе тест скипается). Живой waterfall в Grafana
  (data source Jaeger) — ответ «где зависло / где деньги» без ручного разбора
  (R-C2/R-C4).
  Retention Jaeger (Badger, локальный volume) ~14д — поэтому бизнес-истина в
  `query_trace`, не в спанах.
- **Аудит (S8) — отдельно от трейсов:** `agent_audit` — append-only таблица
  (er-data-model): пользователь, вопрос, SQL, `edge_id`, `graph_version`, число
  строк, отказы по правам, стоимость, уровни моделей; пишется вне state прогона.
  Это не телеметрия, а security-артефакт (security §2): retention — политика
  заказчика, PII-редакция применяется до записи.

### 2.2. Логи — структурные события в stdout

JSON-строка на событие (не free-text), docker logs / journald + ротация. Loki
сознательно не ставится (§6) — логи не идут в стор. **Построено (S18/feat-018):**
`JsonFormatter` stdlib `logging` (`infrastructure/observability/json_logging.py`),
sink `JsonLogTracer` — тот же порт `Tracer`, третий приёмник цепочки; формат
выбирает composition (R3: `LOG_FORMAT=auto` → json у `agent-api`, console у CLI);
логи uvicorn идут в тот же root-handler (uvicorn запускается с `log_config=None`,
собственные handlers снимаются) — без смешанного stdout; `trace_id` —
OTel trace id текущего прогона (у `llm.*`/`graph.node` его в payload нет):

```json
{"ts": "2026-11-14T12:00:03.120Z", "level": "WARN", "event": "llm_timeout",
 "trace_id": "9f2c…", "user_id": "boris", "node": "reason",
 "role": "mid", "latency_ms": 15000, "err": "timeout after 15s"}
```

- **События:** старт/терминал FSM (статусы — er-data-model), аудит-события
  security §2 (`identity_rejected`, `login_failed` — S53/feat-030: JSON-строка
  сервиса auth в stdout с именем пользователя, без пароля и хэша; `degrade`, `validator_reject`,
  `guardrail_block`, `budget_stop`, `overflow`, `short_circuit`,
  `retry_exhausted`, `rate_limited`), `llm_call` / `llm_timeout` / `breaker_open`,
  запись трейса — все с `trace_id`; `trace_write_failed` (S49) — сбой записи строки
  `query_trace`/`agent_audit` (fail-open, деталь оператору). Событие `sql.query`
  (S18) — факт исполнения SQL от обёртки `SQLExecutor`: `datasource`, `outcome`,
  `latency_ms`, `row_count`, `truncated` [, `error_class`]; текста SQL нет.
  Отказы (`llm.timeout`/`llm.reject`/`*.unavailable`/`guardrail_block`) пишутся
  уровнем `WARNING`; поле `detail` (сырой текст БД/SQL из `error`) в JSON-лог
  stdout **не выводится** — только класс дефекта (security §3/A7); оператору
  он доступен в JSONL-трейсе и `query_trace`.
- **Guardrails (S51/feat-028):** имя события — `guardrail_block` без суффикса
  (S18 маппит «событие Tracer → инструмент» по имени); запись
  `guardrail_block(injection)` в security §3 — это **категория** payload'а, не имя.
  Payload: `category` (`length` | `injection` | `injection_indirect`), `user_id`,
  `length`, `limit`; у `rate_limited` — `user_id`, `retry_after_s`; у resume-отказа —
  ещё `thread_id`. Текста вопроса, его префикса и хэша в событиях нет (политика
  содержания ниже): длина и порог — счётчики, не payload вопроса.
- **Политика содержания:** текст вопроса, SQL-результаты, содержимое payload —
  **только в `query_trace`**, не в логах и не в span-атрибутах; в телеметрии —
  идентификаторы, счётчики, латентности, категории ошибок. PII-маскирование
  (security §3) применяется до записи. High-cardinality значения (`user_id`) — в
  теле события/лога, не в лейблах метрик (кардинальность — правило §2.3).
  Исключение — dev-sink `.harness/traces/` (S21/BL-004, D-022): локальный JSONL
  вне git (`.gitignore`), демо-синтетика; `agent.observation` несёт `rows_preview`
  (≤5 строк) для разбора прогонов. Триггер пересмотра — реальные данные или
  прод-контур: маскирование до записи (security §3) и/или перенос превью только
  в консоль.
- **Best-effort:** лог и экспорт телеметрии не блокируют запрос; потеря строки
  допустима (истина — в `query_trace`).

### 2.3. Метрики — live в Prometheus (скрейп `/metrics`; источник — `agent-api`; история S50/S54)

Долгоживущий процесс — `agent-api` (построен S50/feat-027, ADR-012) — держит
`/metrics` (prometheus-экспортёр OTel
SDK — тот же крошечный HTTP-сервер, что `/livez`/`/readyz`); Prometheus скрейбит
напрямую, без коллектора (**S54:** из compose — `agent-api:8000` по сети `telemetry`;
через Envoy `/metrics` не публикуется — 404). Порт 8000 внутри контейнера —
**инвариант топологии** compose (S63/BL-073.1: `agent-api.API_PORT` закреплён
вместе с healthcheck), а не копия настройки: `API_PORT` из `.env` действует
только при локальном запуске вне compose. CLI-прогон живёт
секунды и не скрейбится: его телеметрия — OTLP-спаны (async-batch) и `query_trace`;
вклад CLI-прогонов в счётчики — аналитическим слоем (`v_metrics_*`), не live-сериями
(ADR-010 v1.2).
**Построено (S18/feat-018):** инструменты таблицы ниже заводятся одним
`OtelTelemetry` (MeterProvider + собственный `CollectorRegistry`), маппинг —
«событие `Tracer` → инструмент» (rulings R1/R2):
`agent_runs_total{status}` — на терминале из снимка state;
`agent_llm_*` — из `llm.complete`; `agent_rate_limited_total` — из события
`rate_limited` (до прогона); `agent_cache_hits_total` — инструмент заведён, эмиссия — с
семантическим кэшем (feat-016); `agent_breaker_open` — **observable-gauge**:
колбэк читает property `breaker_open` адаптера (`openai_provider`), регистрирует
composition (события «breaker закрыт» в потоке нет). **S11010/R6:** ReAct-метрики
из событий `solve.step`/`solve.tool`/`clarify.interrupt`:
`agent_react_steps_total{node,route}`, `agent_react_errors_total{class}`,
`agent_react_tool_calls_total{tool,status}`, `agent_acl_denied_total{tool}`
(цель 0), `agent_clarify_total{outcome}` (pause), `agent_react_remaining_rub`
(гистограмма остатка на `finish`, unit rub); лейблы только низкой
кардинальности, без `user_id`/SQL/аргументов/строк/PII. Бакеты гистограмм покрывают
пороги §4 (латентность до 60 s при пороге 20 s, TTFT до 10 s при пороге 3 s).
Лейблы — только низкой кардинальности (`node`, `role`, `status`, `class`):
`model` — атрибут спана, не лейбл; никакого `user_id`/вопроса в лейблах — иначе
взрыв серий.

| Метрика | Тип | Лейблы | Для чего |
|---|---|---|---|
| `agent_runs_total` | counter | status (терминалы FSM) | success rate, доли исходов |
| `agent_llm_calls_total` | counter | node, role | объём по узлам |
| `agent_llm_latency_seconds` | histogram | node, role | p95 по узлам (NFR-1) |
| `agent_llm_ttft_seconds` | histogram | role | TTFT p95 (NFR-1, R-C2) |
| `agent_llm_cost_rub_total` | counter | node, role | экономика живым счётчиком (NFR-2) |
| ~~`agent_validator_rejects_total`~~ | — | — | удалена S11013; отказы `validate_sql` — `agent_react_tool_calls_total`/`agent_react_errors_total` |
| `agent_cache_hits_total` | counter | result: hit\|assumption_miss | R-Q5 индикатор |
| `agent_breaker_open` | gauge | — | R-C4 |
| `agent_rate_limited_total` | counter | — | экономическая атака |
| `agent_react_steps_total` | counter | node, route | ReAct-шаги solve (ADR-014 §4.7, S11010) |
| `agent_react_tool_calls_total` | counter | tool, status | вызовы инструментов solve |
| `agent_react_errors_total` | counter | class | ошибки/отказы шагов solve |
| `agent_acl_denied_total` | counter | tool | ACL-отказы (цель 0) |
| `agent_clarify_total` | counter | outcome | паузы уточнения |
| `agent_react_remaining_rub` | histogram | — | остаток бюджета на `finish` |

SQL-представления над `query_trace` (`v_metrics_daily`, `v_metrics_per_node`)
**не выброшены** — это аналитический слой: отчёты по горизонту, eval-сет, сверка
live-метрик с бизнес-истиной. Operational сигнал — Prometheus; отчёт — SQL.
**Построено (S49, миграция 0013):** `v_metrics_daily` (runs/success_rate/p95/cost по
дням) и `v_metrics_per_node` (calls/p95 latency и TTFT/tokens/cost/timeouts по узлам);
читает отдельная роль `agent_analytics` — SELECT только на views, базовая таблица
`query_trace` не читается.
**S55/feat-032 (миграция 0015):** `v_eval_runs` (`trace_id`, `status`, `latency_ms`,
`ttft_ms`, `cost_rub`, `truncated`) — не-PII подмножество для eval-отчёта; вопрос/SQL/
допущения остаются в базовой таблице (PII закрыт). Читает тот же `agent_analytics`.
**S11011/D-072 (eval-контур):** отчёт JSON/Markdown дополнен аддитивным блоком
`cases[i].react`/`summary.react` (шаги `reason/act`, LLM-вызовы, вызовы инструментов,
`m1_failures`, `sql_failures`, `clarify_rounds`, `degrade`/`budget_stop`,
`incomplete`/`truncated`; стоимость/латентность/TTFT — из `v_eval_runs`) без SQL,
строк данных, вопросов и PII; `history`/payload инструментов не сериализуются.
Сырые строки фактического исполнения агента для верификатора — только в памяти
процесса раннера (eval-only `EvalRowRecorder`; вооружён вокруг run/resume, одноразовый
`take`, `clear` после прогона) и не попадают в телеметрию/логи/трассу/SSE/отчёт.

### 2.4. Консольные этапы CLI — события `agent.*` (порт Tracer; S21/BL-004, D-022)

Канонический шов — порт `Tracer` (`record(Trace(event, payload))`): провайдер
эмитит `llm.*`, цикл агента CLI — `agent.*`. Адаптеры: `JsonlTracer`
(`.harness/traces/trace.jsonl` — локальная персистентность, всегда),
`ConsoleTracer` (человекочитаемый рендер в **stderr** — stdout остаётся чистым
для ответа, пайпинг не ломается; `--quiet` глушит консоль), `TeeTracer` (fan-out,
best-effort — сбой приёмника не рвёт запрос). Сборка —
`build_container(console_trace=...)`; compose-решение — в composition root.

| Событие | Payload | Этап |
|---|---|---|
| `agent.*` — РЕТИРЕНЫ | — | BL-048/D-041 (S39): события тул-контура CLI (`start`/`retrieve`/`round`/`tool_call`/`observation`/`empty_retry`/`cap_exhausted`/`degrade`/`answer`, mode agent/tool_loop) удалены вместе с контуром; константы EVENT_AGENT_* — история порта Tracer, эмиттеров нет. FSM-сцена — `graph.node` + узловые вердикты ниже |
| `graph.node` | node | FSM (S04/feat-004): содержательный узел вошёл — трейс-спан узла (ADR-002 §2), порядок сцены читается из trace 1:1; константа — порт Tracer (EVENT_GRAPH_NODE) |
| `graph.node.exit` | node, latency_ms, retry_count, exit_kind | FSM (S58/feat-033, ruling Q2): содержательный узел вышел — тайминг и исход для живой консоли; exit_kind: ok/error/paused (paused — GraphInterrupt clarify, узел не завершён); семантика `graph.node` не менялась (OTel-спаны/status-кадр); константа — порт Tracer (EVENT_GRAPH_NODE_EXIT) |
| `graph.sync` | user_id, trace_id, action[, detail] | FSM-старт (S35/E3b, ADR-006 §4.3 v1.11): сверка ревизий реестра и снапшота до прогона (composition-обёртка GraphSyncRunner); action: fresh (ревизии равны, синка нет) / synced (снапшот перезагружен) / unavailable (сбой синка — честный fail-исход прогона, detail оператору; S00-8); константа — порт Tracer (EVENT_GRAPH_SYNC) |
| `schema.freshness` | user_id, trace_id, action[, revision_hash, snapshot_hash, current_hash, detail] | FSM-старт (S11003, S11014): свежесть снимка схемы до прогона (composition-обёртка `SchemaFreshnessRunner`); action: fresh (хэши равны) / stale (снимок устарел — fail с `make refresh-schema`) / missing (снимка нет — fail с `make refresh-schema`) / unavailable (сбой control-снимка или business-пробы, fail с `make refresh-schema`, detail оператору); хэши/сырая ошибка — только в событии (S9); константа — порт Tracer (EVENT_SCHEMA_FRESHNESS) |
| `resolve.rights_unavailable` | user_id, detail | FSM (S05/feat-005): сбой чтения прав в resolve_access — деталь сбоя (psycopg) оператору в JSONL, не пользователю; отказ в state — фиксированный текст (S9, ревью I1); константа — порт Tracer (EVENT_RESOLVE_RIGHTS_UNAVAILABLE) |
| ~~`clarify.verdict`~~ (удалено S11013) | user_id, outcome, assumptions | FSM (S08/feat-008; только V5-классификатор — целевой solve S11009 это событие не эмитит, вопрос выбирает модель инструментом `ask_clarification`): вердикт классификатора однозначности (unambiguous/clarify/fail) + число допущений — сцена «как вопрос был классифицирован»; константа — порт Tracer (EVENT_CLARIFY_VERDICT) |
| `clarify.interrupt` | thread_id, user_id, question | FSM (S08/feat-008; S11009 — целевой clarify): прогон приостановлен уточняющим вопросом (interrupt + checkpointer Valkey TTL 10 мин) — сцена «вопрос ждёт ответа» для разбора интеракций; пишет РАННЕР (факт паузы — один на приостановку; resume-визит узла ре-исполняется); `question` — бизнес-вопрос (без имён схемы/DSN), ответ пользователя в событие не пишется; константа — порт Tracer (EVENT_CLARIFY_INTERRUPT) |
| ~~`clarify.unavailable`~~ (удалено S11013) | user_id, detail | FSM (S08/feat-008; V5-классификатор удалён — целевой clarify-узел вопрос не классифицирует и событие не эмитит): сбой классификации (LLM/retrieval) — деталь оператору в JSONL, не пользователю; константа EVENT_CLARIFY_UNAVAILABLE удалена вместе с классификатором |
| `checkpoint.unavailable` | detail | FSM (S08/feat-008, ревью Important-2): сбой хранилища сессий (Valkey — put/get_state на пути interrupt/resume) — деталь оператору в JSONL, не пользователю (фиксированный текст в fail-payload, S9); раннер переводит в валидный fail-исход; константа — порт Tracer (EVENT_CHECKPOINT_UNAVAILABLE) |
| ~~`plan_joins.verdict`~~ (удалено S11013) | user_id, outcome, graph_version, candidate_tables, hit_edge_ids, entity_tables, ambiguous, entity_resolution_error | FSM (S10/feat-010; S99042 — EntityResolver; S99045/D-056 — поля coverage сняты): вердикт планера (plan/no_path/clarify/fail) + пин снапшота, диагностика retrieval-ноги и резолва сущностей (`entity_tables` — добавленные таблицы, `ambiguous` — неоднозначность без инъекции, `entity_resolution_error` — деградация при сбое метаданных) — payload факты, БЕЗ текстов планов (D-022-аналог); константа — порт Tracer (EVENT_PLAN_JOINS_VERDICT) |
| ~~`plan_joins.unavailable`~~ (удалено S11013) | user_id, detail | FSM (S10/feat-010): сбой планера (retrieval/граф/ранжирование, нет пути) — деталь оператору в JSONL, не пользователю; отказ в state — фиксированный текст (S9-прецедент clarify.unavailable); константа — порт Tracer (EVENT_PLAN_JOINS_UNAVAILABLE) |
| ~~`skeleton.unavailable`~~ (удалено S11013) | detail | FSM (S10/feat-010): дефект каркаса на узле чистого кода build_skeleton (план не дошёл/не валиден) — fail-closed в degrade, деталь оператору в JSONL (S9: пользовательский текст фиксированный); константа — порт Tracer (EVENT_SKELETON_UNAVAILABLE) |
| ~~`skeleton.built`~~ (удалено S11013) | tables, join_edges | FSM (S58/feat-033; панели «Таблицы»/«Связи» удалены из frontend в S11013 — целевые события их не несут): скелет собран — таблицы плана и пары join-рёбер {from,to} из JoinPlan; доступ уже отфильтрован plan_joins (ACL), текста SQL/предикатов/ключей нет; константа — порт Tracer (EVENT_SKELETON_BUILT) |
| ~~`generate_sql.verdict`~~ (удалено S11013) | user_id, outcome, llm_calls, escalated, degradations, tables | FSM (S10/feat-010, V4): вердикт генератора (sql/fail) + расход вызовов M1, факт эскалации mid→strong и число retrieval-деградаций (причины — событиями agent.degrade) — payload факты, БЕЗ SQL-текста (D-022-аналог); константа — порт Tracer (EVENT_GENERATE_SQL_VERDICT) |
| ~~`generate_sql.unavailable`~~ (удалено S11013) | user_id, detail | FSM (S10/feat-010): сбой генератора (M1 исчерпан/шлюз/retrieval) — деталь оператору в JSONL, не пользователю (S9); отказ в state — фиксированный текст, ребро generate_sql → degrade (ruling R2); константа — порт Tracer (EVENT_GENERATE_SQL_UNAVAILABLE) |
| ~~`validate_sql.verdict`~~ (удалено S11013) | user_id, outcome, issues_count, enforced_limit[, issues] | Единый рубеж безопасности, ребро FSM (S11/feat-011; v1.6, BL-048/D-041: поле `contour` снято — его эмитил только тул-контур, «ОБОИХ контуров» S31 — история): issues_count — СЧЁТ нарушений, тексты — в state.validation для ретрая M1/diagnose, БЕЗ SQL-текста — D-022-аналог; denied → degrade без retry, hallucination → diagnose_error; константа — порт Tracer (EVENT_VALIDATE_SQL_VERDICT) |
| ~~`validate_sql.unavailable`~~ (удалено S11013) | class, detail | Единый рубеж, ребро FSM (S11/feat-011: fail-closed дефект каркаса/стыка — identity/sql/скелет/план/хэш, каталог недоступен, контракт прав BL-014; v1.7 S33: +дефект стыка «каталог колонок не покрывает '*'-таблицу» (ruling R1 — GRANT-дрейф, ColumnsCatalogMissError домена → дефект columns_catalog_miss, не hallucination-цикл; классы дефектов не смешиваются с permissions_contract BL-014 — ревью S33 M-1); v1.6, BL-048/D-041: contour/tool-классы сняты с контуром); деталь оператору в JSONL, не пользователю/модели (S9); константа — порт Tracer (EVENT_VALIDATE_SQL_UNAVAILABLE) |
| ~~`diagnose.verdict`~~ (удалено S11013) | user_id, error_class, retry_futile, llm_calls | FSM (S14/feat-014; v1.7 S33, аудит A3/A4: ТРИ контура — futile-классы (permissions/connection) и semantics («объекта не существует» — validate_hallucination и SQLFailureClass.SEMANTICS с уровня БД) — подсказку строит КОД из фактов (issues валидатора, сырой текст БД error["detail"], каталог колонок) БЕЗ LLM; LLM остался только timeout/empty/прочий syntax; enum тула report_diagnosis БЕЗ futile-классов — модель не может задать бесполезный класс, retry_futile — только решение кода); подсказка регенерации — в state.diagnosis (retry-контекст generate_sql, D-016), БЕЗ SQL-текста (D-022-аналог); константа — порт Tracer (EVENT_DIAGNOSE_VERDICT) |
| ~~`diagnose.unavailable`~~ (удалено S11013) | user_id или class, detail | FSM (S14/feat-014): разбор не удался (шлюз недоступен/невалидные выходы M1 исчерпаны) или дефект каркаса (identity/error отсутствуют — fail-closed) — ретрай не назначается, деградация — валидный исход (S00-8); деталь оператору в JSONL, не пользователю (S9); константа — порт Tracer (EVENT_DIAGNOSE_UNAVAILABLE) |
| ~~`execute.probe`~~ (удалено S11013) | user_id, tables, counts, verdict | FSM (S14/feat-014): факт COUNT-пробы при 0 строк (state-agent v1.7 — probe не узел, код визита execute_sql, канал agent_ro с капами S13); verdict: lost_join → diagnose_error, empty → compact_result (валидный пустой ответ); БЕЗ SQL-текста (D-022-аналог); константа — порт Tracer (EVENT_EXECUTE_PROBE) |
| ~~`execute.unavailable`~~ (удалено S11013) | user_id или class, detail | FSM (S14/feat-014): fail-closed дефект каркаса (identity/sql/скелет отсутствуют — подмена, маршрут degrade без diagnose — FLAG_EXECUTE_DEFECT, дефект не чинится разбором) либо сбой самой COUNT-пробы (вердикта нет, пустой ответ остаётся валидным — S00-8); деталь оператору в JSONL, не пользователю (S9); константа — порт Tracer (EVENT_EXECUTE_UNAVAILABLE) |
| ~~`interpret.verdict`~~ (удалено S11013) | outcome, incomplete, llm_calls, row_count, cost_rub, truncated, approximate | FSM (S15/feat-015): вердикт финального объяснения (strong, glm — ADR-007 §4.2); БЕЗ текста ответа и БЕЗ строк данных (JSONL-приватность, R7 ARCH-GATE S15); incomplete=true — finish_reason=length (тихая усечённость шлюза, S19-хвост); константа — порт Tracer (EVENT_INTERPRET_VERDICT) |
| ~~`interpret.unavailable`~~ (удалено S11013) | reason | FSM (S15/feat-015): объяснение не собрано (M1 исчерпан / шлюз / BudgetExceededError адаптера — «последняя миля не пробивает кап») — узел пишет шаблонный отказ с row_count + state.incomplete (честный частичный ответ, R3); деталь оператору (S9); константа — порт Tracer (EVENT_INTERPRET_UNAVAILABLE) |
| ~~`degrade.verdict`~~ (удалено S11013) | cause, has_variant, used_llm, llm_calls | FSM (S15/feat-015): отказ сформулирован (mid + тул report_refusal, одна попытка — ADR-007 v1.3); cause — rights/no_path/plan_exhausted/generator/technical (вердикт-причину собирает код — R8 ARCH-GATE S15; S62: generator — исчерпание fuse генератора в цикле validate→diagnose→retry, plan_exhausted — fuse планёра S34; список v1.13 дополнен); текст отказа в JSONL НЕ дублируется (он в state.final_answer пользователю); константа — порт Tracer (EVENT_DEGRADE_VERDICT) |
| ~~`degrade.unavailable`~~ (удалено S11013) | reason | FSM (S15/feat-015): текст модели отклонён санитайзером S9 (чужая тема/подтверждение существования — runtime-гарантия R1) или шлюз/бюджет недоступны — шаблон-fallback (0–1 вызовов); reason — оператору (S9); константа — порт Tracer (EVENT_DEGRADE_UNAVAILABLE) |
| `solve.tool` | tool, step, status, latency_ms, retryable, policy_denied, truncated, remaining_llm_calls, remaining_rub[, error_class] | ReAct solve, ToolGateway (S11004, ADR-014 §4.4): аудит каждого вызова инструмента; status: ok/denied/rejected/error; policy_denied=true — ACL/политический отказ (неретраибельный сигнал degrade, также основание строки `agent_audit` класса `acl_denied`); БЕЗ аргументов/SQL/строк данных/секретов/PII; константы — порт Tracer (`EVENT_SOLVE_TOOL`, `TOOL_STATUS_*`); S11010: в SSE не проецируется (только трасса/метрики); S11015/D-071: `retryable=false` для `CONNECTION`/`READ_ONLY`, `UNKNOWN`/`TIMEOUT`/`SYNTAX`/`SEMANTICS` — `true`; `CONNECTION` не `policy_denied` |
| `solve.step` | node, step, route, status, latency_ms, m1_failures, sql_failures, remaining_llm_calls, remaining_rub[, tool, role, truncated, error_class] | ReAct solve, узлы `reason`/`act` (S11005, ADR-014 §4.7; S11008/D-068 R4: добавлен `sql_failures` — счётчик последовательных SQL-неудач ремонта, отдельно от `m1_failures`; S11009: route `clarify` — успешный `ask_clarification` переводит solve в clarify-паузу; S11010: `finish_gate_failed` идёт в M1, `interpret` из компакта/дисклеймер неполного; S11015/D-071: `CONNECTION`/`READ_ONLY` ведут в `degrade` без роста `sql_failures`, `UNKNOWN` остаётся ретраибельным): шаг петли — кодовый маршрут (act/continue/finish/retry/degrade/budget_stop/clarify), номер шага, инструмент, латентность, M1-счётчики, остаток бюджета; СЫРОГО SQL, аргументов, строк данных, текста reason/PII/секретов и ответа пользователя нет; факты инструмента — `solve.tool`; `counters.llm_calls` — только `complete` (`search_knowledge.embed` не входит — D-025); константы — порт Tracer (`EVENT_SOLVE_STEP`, `PAYLOAD_*`, `ROUTE_*`); S11010/BL-105: проецируется в SSE-кадр `step` без phase (node, duration_ms, verdict←route, tool, step, error_class, remaining_llm_calls, remaining_rub); S11013: +`attempt` (max(M1,SQL)-повторы на событиях retry/degrade/budget_stop/ошибки; openapi 1.4.1) для бейджа «повтор N» и счётчика цикла ReAct |
| `session.owner_rejected` | user_id, thread_id | HTTP-граница agent-api (S50/feat-027, ADR-012 R3): попытка resume чужого `thread_id` — клиенту `404` (существование не раскрывается, security §3), оператору — факт отказа; константа — порт Tracer (EVENT_SESSION_OWNER_REJECTED) |
| `api.boundary_fail` | error_class, thread_id | HTTP-граница agent-api (S50/feat-027, BL-047): непойманное исключение вне FSM на границе API — catch-all отдаёт `result{fail}` с фиксированным текстом, оператору — класс ошибки и `thread_id` (без message/PII); константа — порт Tracer (EVENT_API_BOUNDARY_FAIL) |

v1.6 (BL-048/D-041): события `agent.*` и поле `contour` события `validate_sql.*`
ретирены вместе с тул-контуром CLI (mode agent/tool_loop, `--plain` — контур
удалён, имена не переиспользуются — строка-памятка в таблице). FSM-сцена
читается из `graph.node` + узловых вердиктов (S25 «объединённый контур» —
история feat-020; буферные значения retrieval / retrieval_stream упразднены
ранее вместе с флагом `--retrieve` — D-021-аналог).

`llm.complete / retry / timeout / reject / breaker_open / budget_stop` — события
провайдера (включая `text_from_reasoning` и `finish_reason` — D-021; стрим S19
несёт в `llm.complete` поля `stream=true` и `ttft_ms` — NFR-1, время до первого
чанка; usage-паритет: шлюзы без usage в стриме → `usage_missing=true`,
стоимость 0 не маскируется). Имена — константы порта Tracer
(`EVENT_LLM_*`, BL-005 закрыт S15: единый источник эмиттера и рендерера).
Эскалации M1 (S09/S10/S14) лягут в тот же поток без
изменения рендера — события generic, неизвестное имя — generic-строка.
`rows_preview` — данные БД на экране оператора и в dev-sink `.harness/traces/`
(исключение к §2.2 оформлено там: локально, вне git, синтетика; триггер
пересмотра — реальные данные). Имена событий и лимит превью — константы порта
`tracer` (единый источник эмиттера и рендерера); текст стрим-ответа в трейс не
попадает — рендер `agent.answer` несёт факт (source), не содержимое (D-022).

## 3. Корреляция: один запрос — один trace_id

`trace_id` прогона = **OTel trace_id** корневого спана — единый ключ всех слоёв.
**Построено (S18/feat-018):** направление — приложение → OTel: раннер генерирует
hex-id прогона (32 символа, `RunContext.trace_id`), sink открывает корневой спан
с этим id; не-hex id (демо-план/внешний источник) → новый OTel id, исходный —
атрибутом `agent.trace_id` (связь трейсов, R1 — прецедент `pg_trace_writer._as_uuid`).
Логи берут `trace_id` из OTel-контекста прогона (провайдер composition), у
`llm.*`/`graph.node` в payload его нет.

| Место | Как |
|---|---|
| `query_trace` | PK `trace_id` (= OTel trace_id; не-hex — исходный id прогона) |
| OTel | корневой спан + дочерние (узлы, LLM-вызовы, SQL) — Jaeger находит waterfall |
| лог-события | поле `trace_id` (провайдер из текущего прогона/спана) |
| лог PostgreSQL | `SET LOCAL app.trace_id` (видно в `pg_stat_activity`) + комментарий `/* trace_id:… */` в SQL — в логах и `pg_stat_statements` |

Сценарий разбора жалобы: `trace_id` → Jaeger (waterfall: где висело) → Grafana
(контекст: что ещё деградировало в этот момент) → `query_trace` (что случилось:
статус, SQL, стоимость) → логи (почему: категория ошибки) → лог PG (какой SQL
физически выполнялся под `agent_ro`).

## 4. Пороги и реакции (симптом ≠ причина)

Симптомные — алерт-правила Prometheus → Alertmanager → webhook-уведомление;
cause-сигналы — дашборд/тикет, разбор на вехе. Пейджинга нет (дежурства нет);
при переносе в корпоративный контур таблица — готовая спецификация алертов.

| Сигнал | Класс | Источник | Порог | Реакция |
|---|---|---|---|---|
| success rate | симптом | `agent_runs_total` | < 80% (NFR-6) | уведомление → калибровка, eval (R-P1, R-Q1) |
| p95 latency | симптом | `agent_llm_latency_seconds` | > 20s (NFR-1) | уведомление → waterfall в Jaeger (R-C2/R-C4) |
| TTFT p95 | симптом | `agent_llm_ttft_seconds` | > 3s (R-C2) | уведомление → роутинг узлов (ADR-007) |
| средняя стоимость | симптом | `agent_llm_cost_rub_total` | > 0,7 ₽ (NFR-2) | уведомление → пересчёт §7 ADR-007, R-C1 |
| отказы инструментов / degrade доли | аудит | `agent_react_tool_calls_total{status=~"denied|error"}`, `agent_react_errors_total`, логи | вне ожидаемого окна | разбор, R-S1/R-Q5 |
| breaker / rate-limit | причина | `agent_breaker_open`, `agent_rate_limited_total` | > N за час | дашборд → разбор R-C4 |
| overflow / decomposition rate | причина | `query_trace`, логи | вне окон R-D1 | калибровка T1/T2 |
| ложные cache hit'ы | симптом | `agent_cache_hits_total{result="assumption_miss"}` | > 1% hit'ов (R-Q5) | разбор вопросных допущений clarify (ADR-009 п. 6; близость исключена с v1.2) |

## 5. Health checks

- **`/livez`** — процесс жив (без зависимостей): дёшево, для перезапуска.
- **`/readyz`** — PG и Valkey доступны (+ версия сборки в теле): для оркестратора;
  отдаёт тот же HTTP-сервер долгоживущего процесса — `agent-api` (построен S50,
  BL-047/ADR-012). С S54 оба endpoint'а — внутренние: дверь Envoy отвечает на них
  404, ими пользуются healthcheck контейнера/оркестратора, не браузер. Свои
  healthchecks — у всех контейнеров профиля `gateway` (`frontend` — `/login`,
  `auth` — `/auth/livez`, `agent-api` — `/livez`, `envoy` — `envoy --mode validate`).
- **db** — `pg_isready` в compose-healthcheck; контейнеры плоскости телеметрии —
  свои healthchecks, their up-таргеты — панель «watch the watcher» в Grafana.

Зависимости — только в readiness, не в liveness: перезапуск не лечит
недоступный PG, а только гоняет процесс.

## 6. Чего сознательно нет — и триггеры появления

Стек live-слоя (OTel SDK, Jaeger, Prometheus, Grafana, Alertmanager) —
решение ADR-010; ниже — то, что не входит даже в него:

| Решение | Что решает | Чем платим | Триггер появления |
|---|---|---|---|
| без OTel Collector — приложение экспортирует само | на контейнер меньше, меньше сопровождения | нет единой точки фильтрации/мульти-sink телеметрии | второй эмиттер, фильтрация на пути, multi-sink → вернуть коллектор (endpoint — env) |
| логи в stdout JSON, без Loki | нулевой сопровождение логов | нет центрального поиска, trace-to-logs | > 1 процесса/хоста или нужен корреляционный поиск по логам в UI |
| семплирование не включено (100%) | полнота eval-сета и спанов | объём растёт с нагрузкой | объёмы §1 перестают быть «десятками МБ» |
| уведомления, не пейджинг | дежурство не нужно | реакция минутами-часами, не мгновенно | корпоративный контур / SLA |
| retention по умолчанию (~15д/14д) | ноль настройки | нет долгой истории в live-слое | тренды за квартал → Mimir/долгий стор (или SQL-слой) |
| статические пороги алертов (не burn-rate) | просто и предсказуемо | возможен шум на границе | шум алертов → SLO burn-rate (ADR-010 revisit) |
| метрики без `user_id`-лейблов | кардинальность под контролем | нет per-user дашбордов | per-user разборы → логи/query_trace, не метрики |

Пересмотр — тем же правилом, что и для остальных обвязочных документов:
изменение порога/сигнала = правка здесь + затронутых строк RISKS/security
в одном заходе.

---

## Трассировка

Ревизии: v1.14 (S63: порт скрейпа `agent-api:8000` — инвариант топологии compose, BL-073.1; серии без эмитентов сверены — эмитентов нет до feat-016/кэша) · v1.13 (S62: `degrade.verdict` cause `generator` при исчерпании fuse; список cause +`plan_exhausted`) · v1.11 (S54: скрейп `agent-api:8000`, дверь не публикует `/metrics`) · v1.10 (S18: live-стек ADR-010 v1.4 — OTLP→Jaeger, метрики §2.3 на `agent-api`, JSON-логи, профиль observability, BL-023) · v1.9 (S36: источник /metrics — целевой agent-api, BL-047) · v1.8 (S35: graph.sync) · v1.7 (S33: diagnose.verdict/unavailable) · v1.6 (BL-048/D-041: agent.*/contour ретирены с тул-контуром) · Связанные ADR: ADR-002, ADR-007, **ADR-010** · Канон: hw-01/README.md §6 ·
Хранилище бизнес-трейса: er-data-model.md (`query_trace`) · Аудит S8: er-data-model.md (`agent_audit`) · Пороги: prd.md (NFR-1/2/6/8)
## S11013 — актуальный реестр событий и метрик

- **События runtime:** `agent.start` (провайдер), `graph.node`/`graph.node.exit`, `clarify.interrupt`, `schema.freshness`, `graph.sync`, `resolve.rights_unavailable`, `checkpoint.unavailable`, `llm.complete/retry/timeout/reject/breaker_open/budget_stop`, `solve.step`, `solve.tool`, `sql.query`, `rate_limited`, `guardrail_block`, `session.owner_rejected`, `api.boundary_fail`, `trace_write_failed`; `agent.*` (tool-loop) и V5 node-события — исторические/удалены.
- **Метрики:** `agent_runs_total`, `agent_llm_calls_total`, `agent_llm_latency_seconds`, `agent_llm_ttft_seconds`, `agent_llm_cost_rub_total`, `agent_cache_hits_total` (ждёт S16), `agent_breaker_open`, `agent_rate_limited_total`, `agent_react_steps_total`, `agent_react_tool_calls_total`, `agent_react_errors_total`, `agent_acl_denied_total`, `agent_clarify_total`, `agent_react_remaining_rub`, `agent_api_info`. `agent_validator_rejects_total` удалена; дашборд Grafana переведён на ReAct-метрики отказов.
- **Трасса:** `PgTraceWriter` пишет план/`graph_version` из `solve.artifact.query_plan`, `sql`/`row_count`/`truncated`/`incomplete` — из финального state, стоимость — `budget_used.rub`; `node_timings` — из `llm.*` с корреляцией по `graph.node`; `acl_denied` — `solve.tool(policy_denied=true)`. `interpret` LLM-событий не эмитит (детерминированный код).

## S11025–S11031 — админ-контур (ADR-015)

- **События S11025 (реализованы):** `identity_rejected` — расширение: 403 не-админу на админ-маршрутах (`payload: {reason: "admin_required", user_id, path}`, без деталей объекта и без раскрытия прав; событие `Tracer`, JSON-лог/трасса); `admin.unavailable` — 503 при недоступности control-БД для проверки членства/чтения аудита (`{user_id, path, error_class}`, без DSN/сырого текста БД).
- **События S11026 (журнальная запись):** `admin.mutation` (`payload: {actor_user_id, action, object_type, object_id, role?}`; `role` — для операций с одной ролью; SoT — append-only `agent_admin_audit_log`, в событие секреты/пароли/хэши/DSN не попадают); `admin.access_denied` (отказ CSRF/Origin → 403, `{reason: "csrf_failed", user_id, path}`); `identity_rejected` (`reason=admin_required`) и `admin.unavailable` — также в `auth` (журнал `agent.events`). В S11027 событие дополнено `role`/`table_name` для действий с правами.
- **События S11027 (реализованы):** `admin.mutation` — действия `permission.upsert` и `permission.delete` (`object_type=permission`, `object_id=<role>:<table_name>`, `payload: {actor_user_id, action, object_type, object_id, role, table_name}`; колонки в событие не входят, только в before/after аудита `agent_admin_audit_log`); `admin.unavailable` — также при недоступном/отсутствующем/повреждённом снимке схемы на валидации права (503, без DSN/сырого текста). Значения action — константы в `application/ports/admin.py`; отдельные события `admin.permission.*` не вводятся.
- **События S11028 (реализованы):** `refresh.job.started` (`{job_id, status: "running", started_by}`), `refresh.job.finished` (`{job_id, status: "done", duration_ms, steps: [{name, status}]}`), `refresh.job.failed` (`{job_id, status: "failed", duration_ms, steps, failed_step[, error]}`; `error` — фиксированный безопасный текст при провале старта потока/сбое store, `steps: []`, `failed_step: null`); без содержимого каталога/строк данных/DSN. `admin.mutation` — действия `catalog.update`/`catalog.add`/`catalog.delete` (`object_type=catalog`, `object_id=<table>`, `payload + table_name`) и `refresh.start` (`object_type=refresh_job`, `object_id=<job_id>`). Отдельные события `admin.catalog.*` не вводятся; мутация каталога и постановка refresh (новый `running` или `rerun_requested=true`) — в одной транзакции с аудитом `agent_admin_audit_log` (ADR-015 §4 п.7).
- **События S11029 (реализованы):** `admin.mutation` — actions `relationship.create`/`relationship.update`/`relationship.replace`/`relationship.activate`/`relationship.deprecate` (`object_type=relationship`, `object_id=<edge_id>`, `payload: {actor_user_id, action, object_type, object_id}`; для `replace` — `object_id=<old_edge_id>` + `new_edge_id=<new_edge_id>`). Отдельные события `admin.relationship.*` не вводятся; аудит `agent_admin_audit_log` — те же actions в той же транзакции (replace — две записи: старая `deprecated` и новая `draft`), before/after — поля ребра без секретов/DSN. Активация/деактивация активного/замена ставят refresh через `enqueue_refresh_in_tx` в той же транзакции; `refresh.job.*` — payload S11028.
- **События S11030 (реализованы):** `admin.mutation` — action `proposal.dismiss` (`object_type=proposal`, `object_id=<proposal_id>`, `payload: {actor_user_id, action, object_type, object_id}`); отдельные события `admin.proposal.*` не вводятся. Аудит `agent_admin_audit_log` — тот же action в той же транзакции, before/after только `{status}` (`open → rejected`), без `question_sample` (чужие вопросы); при 404/409/422 аудит и событие не пишутся.
- **Метрики:** новых метрик админ-контура в MVP нет — события идут через `Tracer`/JSON-логи; аудит действий — `agent_admin_audit_log` (не метрики). Пороги/алерты по админ-контуру — не вводятся в MVP.
