# Observability — наблюдаемость Text-to-SQL Agent

- **Статус:** Принято v1.23 (2026-12-09 — S90/BL-105/101: события `fk_candidate.run|verdict` — прогон evidence очереди FK-кандидатов; payload без имён таблиц/значений/DSN; аудит политики подавления комментариев — поля `agent_source_suppressions` + счётчик в выводе `index-knowledge`; ADR-013 §4a.14). v1.22 (2026-12-09 — S87/BL-104: `source_catalog.probe_error` — fail-open проба отдельно от блокирующего `unavailable`; throttle опроса `/readyz`; console-формат печатает payload-поля события). v1.21 (2026-12-08 — S84/BL-067 3.2: события `edge_ci.activated|refused` — активация ребра по passing-отчёту и отказ гейта/свежести; payload без значений ключей/SQL/DSN; ADR-013 §4a.10). v1.20 (2026-12-08 — S83/BL-067 3.1: события `edge_ci.run|check|verdict` — прогон CI-гейта активации рёбер; payload без имён таблиц/значений/DSN; ADR-013 §4a.9). v1.19 (2026-12-07 — S82/BL-067 2.7–2.8: события
  `source_catalog.stale|incomplete|reconciled|unavailable|refused`; счётчик
  `agent_source_catalog_events_total{event, reason}` (включая cache hit/miss S81 и `event="source_catalog.probe_error"` S87);
  панель `Agent overview` и алерт `AgentSourceCatalogNotReady`; `/readyz` — поле
  `source_catalog`, блокирующий вердикт → 503; ADR-013 §4a.8). v1.18 (2026-12-07 — S81/BL-067 2.6: `catalog.revision` —
  ревизия текущего снимка (`SnapshotCatalogCache`, control plane под planner-DSN),
  не живой хэш `information_schema`; новые события `source_catalog.cache_hit|miss`
  A-lite (`reason=new|revision_change|partial`, payload — ревизия и счётчики, без
  DSN; Prometheus-счётчики/дашборды — S82). v1.17 (2026-12-06 — S76/BL-067 1.5: capability-check
  источника — события `capability.check` (старт/смена вердикта), `capability.fail`
  (WARN), `capability.unavailable` (сбой пробы); `/readyz` дополнен статусом
  `capability` (FAIL → 503); payload без DSN/текста исключений; R2 — проба
  периодическая (daemon-цикл), спана вне прогона нет).
  v1.16 (2026-12-06 — S70/BL-067 0.4: событие
  `catalog.revision` — ревизия каталога мира A′: `information_schema.columns`
  в скоупе `agent_data_sources` под ролью планировщика и схемой Settings;
  проба в '*'-сцене `validate_sql`, вердикт не меняет).
  v1.15 (2026-12-06 — S68/feat-035: Loki + Grafana Alloy —
  централизованные логи всех контейнеров, datasource Loki, `trace_id` ↔ Jaeger,
  дашборд `app-logs`, JSON-логи frontend; допуски docker.sock/сырых инфра-логов).
  v1.13 (2026-12-05 — S62/BL-086: `degrade.verdict{cause}` —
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
семплирование 100% и retention по умолчанию (Prometheus ~15д, Jaeger ~14д, Loki 14д).
«Watch the watcher»: self-metrics бэкендов плоскости (Prometheus, Jaeger, Grafana,
Loki, Alloy) и up-таргеты — панель в той же Grafana.

## 2. Сигналы

### 2.1. Trace — два слоя (ADR-010 §4)

- **`query_trace` — system of record** (FR-11, er-data-model): один запрос = одна
  строка, append-only, хранится весь срок проекта. Бизнес-payload: question,
  assumptions, join_plan (`edge_id` рёбер), **`graph_version`** (снапшот реестра, по
  которому считали), sql, retry_count, latency_ms, cost_rub, cache_hit, status,
  incomplete / truncated / approximate, **`ttft_ms`**, **`node_timings` (jsonb)** —
  по-узловые события LLM-вызовов:

```json
[{"node": "generate_sql", "role": "mid", "model": "deepseek-v4.1-flash",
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

JSON-строка на событие (не free-text), docker logs / journald + ротация. **Построено
(S18/feat-018; S68/feat-035 — централизованный стор):** `JsonFormatter` stdlib
`logging` (`infrastructure/observability/json_logging.py`), sink `JsonLogTracer` —
тот же порт `Tracer`, третий приёмник цепочки; формат выбирает composition (R3:
`LOG_FORMAT=auto` → json у долгоживущих `agent-api`/`auth`/`frontend`, console у
CLI); логи uvicorn идут в тот же root-handler (uvicorn запускается с
`log_config=None`, собственные handlers снимаются) — без смешанного stdout;
`trace_id` — OTel trace id текущего прогона (у `llm.*`/`graph.node` его в payload
нет). С S68 строки контейнеров собирает Grafana Alloy → Loki (см. пункт ниже).

```json
{"ts": "2026-11-14T12:00:03.120Z", "level": "WARNING", "event": "llm_timeout",
 "trace_id": "9f2c…", "user_id": "boris", "node": "generate_sql",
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
- **Capability-check источника (S76/BL-067 1.5):** `capability.check` — INFO-снимок
  при старте и смене снимка (имя, статус, причина; не каждый цикл);
  `capability.fail` — WARNING при появлении нового FAIL любой проверки (RLS —
  сигнал дрейфа, гейт прогона — только по `overall` обязательных);
  `capability.unavailable` — сбой самой пробы
  (UNKNOWN, fail-open). Payload: `overall`, `checks` (имя→status), `reasons`
  (имя→код), `details` (числа/имена таблиц схемы мира), `failed` (имена FAIL);
  DSN/пароля и текста исключений нет (security §2.1). Событие живёт вне прогона —
  OTel-спан не создаётся (`run is None`), JSON-лог/JSONL — да.
- **Каталог источника (S81–S82, BL-067 2.6–2.8):** `source_catalog.cache_hit|miss` —
  A-lite кэш каталога (S81); `source_catalog.reconciled` — INFO при ingest, payload
  `verdict`, `classes` (имена классов и счётчики, не таблицы); `source_catalog.stale`
  — WARNING, `reason=age|revision_mismatch`, `age_s`; `source_catalog.incomplete` —
  WARNING, блокирующие классы; `source_catalog.unavailable` — WARNING, сбой чтения
  снимка/заголовка (fail-closed); `source_catalog.probe_error` — WARNING, сбой самой
  живой пробы (UNKNOWN, fail-open — прогоны идут, поэтому в алерт «каталог не готов»
  не входит, S87/BL-104); `source_catalog.refused` — WARNING, прогон отклонён
  гейтом (`reason`). События идут по смене вердикта, не каждый цикл; имён таблиц,
  DSN, SQL и текстов исключений в payload нет; вне прогона — спана нет (ADR-013 §4a.8).
  Повторный опрос `/readyz` при блокирующем вердикте ограничен окном throttle
  (`PROBE_THROTTLE_S`, 10 s): в окне отдаётся последний вердикт без пробы, тот же
  механизм перепроверяет `snapshot_blocked()` после внешнего ingest (BL-104(1)/(2)).
- **CI-гейт активации рёбер (S83/BL-067 3.1):** `edge_ci.run` — итог прогона
  (`counts` по вердиктам, `dry_run`); `edge_ci.check` — факт одной проверки ребра
  (`edge_id`, `check`, `status`, `code`); `edge_ci.verdict` — итог ребра
  (`edge_id`, `verdict`, `counts` по статусам). Payload — без имён таблиц/колонок,
  значений ключей, SQL с литералами и DSN; в `--dry-run` события не пишутся.
  Метрик/дашбордов S83 не вводит.
- **Активация рёбер (S84/BL-067 3.2; ADR-013 §4a.10):** `edge_ci.activated` — переход
  `draft → active` состоялся (`edge_id`, `version`, `reviewed_at`, `actor` — роль
  канала `registry_writer`); `edge_ci.refused` — отказ гейта/свежести (`edge_id`,
  `code`: `report_not_passing|no_report|snapshot_stale|not_draft|...` либо
  `freshness_<status>` пробы S82). События операторской команды, не runtime-пути
  ответа; значений ключей, SQL, DSN в payload нет.
- **Evidence очереди FK-кандидатов (S90/BL-105; ADR-013 §4a.14):** `fk_candidate.run` —
  итог прогона (`candidates`, `counts` по вердиктам, `writes` written/unchanged);
  `fk_candidate.verdict` — вердикт кандидата (`candidate_id`, `verdict`). Payload —
  без имён таблиц, значений ключей и DSN; `--dry-run` в режиме кандидатов не
  поддерживается. **Политика подавления комментариев (S90/BL-101):** у индексатора
  нет Tracer — аудит решения: поля `agent_source_suppressions`
  (`reason/decided_by/decided_at`) + счётчик подавлений в выводе `make
  index-knowledge` (без текста комментариев).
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
- **Централизованный стор (S68/feat-035, ADR-010 v1.6):** Grafana Alloy в профиле
  `observability` собирает stdout всех контейнеров проекта через Docker API и
  отправляет в Loki single-binary (filesystem/tsdb, retention 14 дней, compactor
  включён); ports Loki/Alloy наружу не публикуются, Grafana ходит по `loki:3100`.
  Stream-метки — только `project`/`service`/`container` (+ `job`, служебный
  `service_name` от Alloy); `container_id`/`image`/`__meta_*` и содержимое логов
  не индексируются. Дашборд `app-logs` («Logs — все поды»): JSON-логи приложений с
  фильтром по `project/service/level/search`, raw-логи инфры, объём и ERROR/WARNING
  по сервисам. Корреляция: derived field `trace_id` в datasource Loki открывает
  трейс в Jaeger, `tracesToLogsV2` — обратно из спана в логи.
- **Best-effort:** лог и экспорт телеметрии не блокируют запрос; потеря строки
  допустима (истина — в `query_trace`). Допуск: Alloy держит доступ к
  `/var/run/docker.sock` (root-эквивалент, `:ro` не ограничивает API) — только в
  профиле `observability`, запиненный образ, сокет только у `alloy`; триггер
  пересмотра — docker-socket-proxy (ADR-010 §5, security §5).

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
`rate_limited` (до прогона); `agent_validator_rejects_total` — **только**
`hallucination`/`deny` (серии `join`/`step` заведены в контракте, но не эмитятся —
эмитента нет); `agent_cache_hits_total` — инструмент заведён, эмиссия — с
семантическим кэшем (feat-016); `agent_breaker_open` — **observable-gauge**:
колбэк читает property `breaker_open` адаптера (`openai_provider`), регистрирует
composition (события «breaker закрыт» в потоке нет). Бакеты гистограмм покрывают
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
| `agent_validator_rejects_total` | counter | class: hallucination\|deny\|join\|step | R-S1/R-Q1 индикатор |
| `agent_cache_hits_total` | counter | result: hit\|assumption_miss | R-Q5 индикатор |
| `agent_breaker_open` | gauge | — | R-C4 |
| `agent_rate_limited_total` | counter | — | экономическая атака |
| `agent_source_catalog_events_total` | counter | event, reason | свежесть/целостность каталога источника: stale/incomplete/unavailable/refused + cache hit/miss (S81) |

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
| `resolve.rights_unavailable` | user_id, detail | FSM (S05/feat-005): сбой чтения прав в resolve_access — деталь сбоя (psycopg) оператору в JSONL, не пользователю; отказ в state — фиксированный текст (S9, ревью I1); константа — порт Tracer (EVENT_RESOLVE_RIGHTS_UNAVAILABLE) |
| `clarify.verdict` | user_id, outcome, assumptions | FSM (S08/feat-008): вердикт классификатора однозначности (unambiguous/clarify/fail) + число допущений — сцена «как вопрос был классифицирован»; константа — порт Tracer (EVENT_CLARIFY_VERDICT) |
| `clarify.interrupt` | thread_id, user_id, question | FSM (S08/feat-008): прогон приостановлен уточняющим вопросом (interrupt + checkpointer Valkey TTL 10 мин) — сцена «вопрос ждёт ответа» для разбора интеракций; пишет РАННЕР (факт паузы — один на приостановку; resume-визит узла ре-исполняется); константа — порт Tracer (EVENT_CLARIFY_INTERRUPT) |
| `clarify.unavailable` | user_id, detail | FSM (S08/feat-008): сбой классификации (LLM/retrieval) — деталь оператору в JSONL, не пользователю; отказ в state — фиксированный текст (S9 — прецедент resolve.rights_unavailable); константа — порт Tracer (EVENT_CLARIFY_UNAVAILABLE) |
| `checkpoint.unavailable` | detail | FSM (S08/feat-008, ревью Important-2): сбой хранилища сессий (Valkey — put/get_state на пути interrupt/resume) — деталь оператору в JSONL, не пользователю (фиксированный текст в fail-payload, S9); раннер переводит в валидный fail-исход; константа — порт Tracer (EVENT_CHECKPOINT_UNAVAILABLE) |
| `plan_joins.verdict` | user_id, outcome, graph_version, candidate_tables, hit_edge_ids, coverage_anchors, covered_anchors | FSM (S10/feat-010 — подключение сервиса S09; S60/feat-034 — покрытие якорей вопроса в payload): вердикт планера (plan/no_path/clarify/fail) + пин снапшота и диагностика retrieval-ноги; coverage_anchors — якоря вопроса, covered_anchors — сколько покрыл выбранный план (трейс JSONL, не консоль и не пользователю) — payload факты, БЕЗ текстов планов (D-022-аналог); константа — порт Tracer (EVENT_PLAN_JOINS_VERDICT) |
| `plan_joins.unavailable` | user_id, detail | FSM (S10/feat-010): сбой планера (retrieval/граф/ранжирование, нет пути) — деталь оператору в JSONL, не пользователю; отказ в state — фиксированный текст (S9-прецедент clarify.unavailable); константа — порт Tracer (EVENT_PLAN_JOINS_UNAVAILABLE) |
| `skeleton.unavailable` | detail | FSM (S10/feat-010): дефект каркаса на узле чистого кода build_skeleton (план не дошёл/не валиден) — fail-closed в degrade, деталь оператору в JSONL (S9: пользовательский текст фиксированный); константа — порт Tracer (EVENT_SKELETON_UNAVAILABLE) |
| `skeleton.built` | tables, join_edges | FSM (S58/feat-033): скелет собран — таблицы плана и пары join-рёбер {from,to} из JoinPlan для панелей «Таблицы»/«Связи»; доступ уже отфильтрован plan_joins (ACL), текста SQL/предикатов/ключей нет; константа — порт Tracer (EVENT_SKELETON_BUILT) |
| `generate_sql.verdict` | user_id, outcome, llm_calls, escalated, tables | FSM (S10/feat-010): вердикт генератора (sql/fail) + расход вызовов M1 и факт эскалации mid→strong — payload факты, БЕЗ SQL-текста (D-022-аналог); константа — порт Tracer (EVENT_GENERATE_SQL_VERDICT) |
| `generate_sql.unavailable` | user_id, detail | FSM (S10/feat-010): сбой генератора (M1 исчерпан/шлюз/retrieval) — деталь оператору в JSONL, не пользователю (S9); отказ в state — фиксированный текст, ребро generate_sql → degrade (ruling R2); константа — порт Tracer (EVENT_GENERATE_SQL_UNAVAILABLE) |
| `validate_sql.verdict` | user_id, outcome, issues_count, enforced_limit[, issues] | Единый рубеж безопасности, ребро FSM (S11/feat-011; v1.6, BL-048/D-041: поле `contour` снято — его эмитил только тул-контур, «ОБОИХ контуров» S31 — история): issues_count — СЧЁТ нарушений, тексты — в state.validation для ретрая M1/diagnose, БЕЗ SQL-текста — D-022-аналог; denied → degrade без retry, hallucination → diagnose_error; константа — порт Tracer (EVENT_VALIDATE_SQL_VERDICT) |
| `validate_sql.unavailable` | class, detail | Единый рубеж, ребро FSM (S11/feat-011: fail-closed дефект каркаса/стыка — identity/sql/скелет/план/хэш, каталог недоступен, контракт прав BL-014; v1.7 S33: +дефект стыка «каталог колонок не покрывает '*'-таблицу» (ruling R1 — GRANT-дрейф, ColumnsCatalogMissError домена → дефект columns_catalog_miss, не hallucination-цикл; классы дефектов не смешиваются с permissions_contract BL-014 — ревью S33 M-1); v1.6, BL-048/D-041: contour/tool-классы сняты с контуром); деталь оператору в JSONL, не пользователю/модели (S9); константа — порт Tracer (EVENT_VALIDATE_SQL_UNAVAILABLE) |
| `catalog.revision` | catalog_revision, star_tables_count | FSM validate_sql (S70/BL-067 0.4; с S81 — ревизия текущего снимка, ADR-013 §4a.7): ревизия каталога мира — `revision` текущего снимка `agent_source_snapshots` (control plane под planner-DSN, схема Settings), не живой хэш `information_schema` (A′ удалён); проба — ровно в '*'-сцене, где узел читает каталог колонок, вердикт валидатора не меняет; ключ кэша каталога A-lite и сигнал GRANT-дрейфа (через новый ingest); сбой пробы — дефект `catalog_unavailable` (fail-closed, не глотается); константа — порт Tracer (EVENT_CATALOG_REVISION), ключ payload — PAYLOAD_CATALOG_REVISION |
| `source_catalog.reconciled` | verdict, classes | Ingest снимка (S82/BL-067 2.7, R7): вердикт reconciliation и счётчики классов на каждый скоуп; событие пишет ingest-процесс (JSON-лог), без имён таблиц/DSN; константа — EVENT_SOURCE_CATALOG_RECONCILED |
| `source_catalog.stale` | status, reason, age_s | `SourceFreshnessMonitor` (S82/R1/R7): возраст или живая ревизия — WARNING при смене вердикта; payload без имён таблиц; константа — EVENT_SOURCE_CATALOG_STALE |
| `source_catalog.incomplete` | status, reason, classes | `SourceFreshnessMonitor` (S82/R5/R7): блокирующие классы reconciliation, реестр не вложен или более новый `incomplete` — WARNING; константа — EVENT_SOURCE_CATALOG_INCOMPLETE |
| `source_catalog.unavailable` | status, reason | Ingest/гейт (S82/R7; S87/BL-104): fail-closed сбой чтения снимка/заголовка или интроспекции на ingest — прогон блокируется; без sqlstate/DSN; константа — EVENT_SOURCE_CATALOG_UNAVAILABLE |
| `source_catalog.probe_error` | status, reason | `SourceFreshnessMonitor` (S87/BL-104(3)): сбой самой живой пробы — UNKNOWN, fail-open (прогоны идут); отдельное событие, чтобы алерт `AgentSourceCatalogNotReady` не ловил fail-open; константа — EVENT_SOURCE_CATALOG_PROBE_ERROR |
| `source_catalog.refused` | status, reason, age_s | Гейт composition (S82/R3/R7): прогон отклонён до слота/LLM/SQL — WARNING, `message` пользователю фиксированный (S9); константа — EVENT_SOURCE_CATALOG_REFUSED |
| `source_catalog.cache_hit` | catalog_revision, tables_count, fresh_tables_count | `SnapshotCatalogCache` (S81/BL-067 2.6, R6): все запрошенные таблицы обслужены из A-lite без чтения колонок снимка (ревизия проверена control-запросом); payload без DSN/текстов исключений; константа — EVENT_SOURCE_CATALOG_CACHE_HIT |
| `source_catalog.cache_miss` | catalog_revision, tables_count, fresh_tables_count, reason | `SnapshotCatalogCache` (S81/BL-067 2.6, R6): заполнение из снимка; `reason=new` — кэша не было, `revision_change` — смена ревизии, `partial` — новые таблицы при той же ревизии (негативного кэша нет — отсутствие не запоминается); константа — EVENT_SOURCE_CATALOG_CACHE_MISS |
| `diagnose.verdict` | user_id, error_class, retry_futile, llm_calls | FSM (S14/feat-014; v1.7 S33, аудит A3/A4: ТРИ контура — futile-классы (permissions/connection) и semantics («объекта не существует» — validate_hallucination и SQLFailureClass.SEMANTICS с уровня БД) — подсказку строит КОД из фактов (issues валидатора, сырой текст БД error["detail"], каталог колонок) БЕЗ LLM; LLM остался только timeout/empty/прочий syntax; enum тула report_diagnosis БЕЗ futile-классов — модель не может задать бесполезный класс, retry_futile — только решение кода); подсказка регенерации — в state.diagnosis (retry-контекст generate_sql, D-016), БЕЗ SQL-текста (D-022-аналог); константа — порт Tracer (EVENT_DIAGNOSE_VERDICT) |
| `diagnose.unavailable` | user_id или class, detail | FSM (S14/feat-014): разбор не удался (шлюз недоступен/невалидные выходы M1 исчерпаны) или дефект каркаса (identity/error отсутствуют — fail-closed) — ретрай не назначается, деградация — валидный исход (S00-8); деталь оператору в JSONL, не пользователю (S9); константа — порт Tracer (EVENT_DIAGNOSE_UNAVAILABLE) |
| `execute.probe` | user_id, tables, counts, verdict | FSM (S14/feat-014): факт COUNT-пробы при 0 строк (state-agent v1.7 — probe не узел, код визита execute_sql, канал agent_ro с капами S13); verdict: lost_join → diagnose_error, empty → compact_result (валидный пустой ответ); БЕЗ SQL-текста (D-022-аналог); константа — порт Tracer (EVENT_EXECUTE_PROBE) |
| `execute.unavailable` | user_id или class, detail | FSM (S14/feat-014): fail-closed дефект каркаса (identity/sql/скелет отсутствуют — подмена, маршрут degrade без diagnose — FLAG_EXECUTE_DEFECT, дефект не чинится разбором) либо сбой самой COUNT-пробы (вердикта нет, пустой ответ остаётся валидным — S00-8); деталь оператору в JSONL, не пользователю (S9); константа — порт Tracer (EVENT_EXECUTE_UNAVAILABLE) |
| `interpret.verdict` | outcome, incomplete, llm_calls, row_count, cost_rub, truncated, approximate | FSM (S15/feat-015): вердикт финального объяснения (strong, glm — ADR-007 §4.2); БЕЗ текста ответа и БЕЗ строк данных (JSONL-приватность, R7 ARCH-GATE S15); incomplete=true — finish_reason=length (тихая усечённость шлюза, S19-хвост); константа — порт Tracer (EVENT_INTERPRET_VERDICT) |
| `interpret.unavailable` | reason | FSM (S15/feat-015): объяснение не собрано (M1 исчерпан / шлюз / BudgetExceededError адаптера — «последняя миля не пробивает кап») — узел пишет шаблонный отказ с row_count + state.incomplete (честный частичный ответ, R3); деталь оператору (S9); константа — порт Tracer (EVENT_INTERPRET_UNAVAILABLE) |
| `degrade.verdict` | cause, has_variant, used_llm, llm_calls | FSM (S15/feat-015): отказ сформулирован (mid + тул report_refusal, одна попытка — ADR-007 v1.3); cause — rights/no_path/plan_exhausted/generator/technical (вердикт-причину собирает код — R8 ARCH-GATE S15; S62: generator — исчерпание fuse генератора в цикле validate→diagnose→retry, plan_exhausted — fuse планёра S34; список v1.13 дополнен); текст отказа в JSONL НЕ дублируется (он в state.final_answer пользователю); константа — порт Tracer (EVENT_DEGRADE_VERDICT) |
| `degrade.unavailable` | reason | FSM (S15/feat-015): текст модели отклонён санитайзером S9 (чужая тема/подтверждение существования — runtime-гарантия R1) или шлюз/бюджет недоступны — шаблон-fallback (0–1 вызовов); reason — оператору (S9); константа — порт Tracer (EVENT_DEGRADE_UNAVAILABLE) |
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
| validator_reject / degrade доли | аудит | `agent_validator_rejects_total`, логи | вне ожидаемого окна | разбор, R-S1/R-Q5 |
| breaker / rate-limit | причина | `agent_breaker_open`, `agent_rate_limited_total` | > N за час | дашборд → разбор R-C4 |
| overflow / decomposition rate | причина | `query_trace`, логи | вне окон R-D1 | калибровка T1/T2 |
| ложные cache hit'ы | симптом | `agent_cache_hits_total{result="assumption_miss"}` | > 1% hit'ов (R-Q5) | разбор вопросных допущений clarify (ADR-009 п. 6; близость исключена с v1.2) |
| каталог источника не готов | причина | `agent_source_catalog_events_total{event=~"source_catalog\\.(stale\|incomplete\|unavailable\|refused)"}` | смена вердикта за 35 мин (порог снимка — 24 ч) | уведомление → `make ingest-source-catalog`, затем `make index-knowledge`; устойчивое состояние — `/readyz` (ADR-013 §4a.8) |

## 5. Health checks

- **`/livez`** — процесс жив (без зависимостей): дёшево, для перезапуска.
- **`/readyz`** — PG и Valkey доступны (+ версия сборки в теле): для оркестратора;
  отдаёт тот же HTTP-сервер долгоживущего процесса — `agent-api` (построен S50,
  BL-047/ADR-012). С S76 — ещё `capability` (статусы проверок источника): FAIL
  обязательной проверки → 503, UNKNOWN — готовность не блокирует; причины — в
  трейсе, тело — только статусы. С S82 — ещё `source_catalog` (статус и код
  причины; stale/incomplete/missing/unavailable → 503, unknown — fail-open):
  гейт прогона срабатывает в composition до слота/LLM/SQL, тело — статус и
  `reason` без имён таблиц, подробности — в событии/трейсе. При блокирующем
  вердикте `/readyz` перепроверяет пробу, поэтому починка (`make
  ingest-source-catalog`) снимает 503 без ожидания цикла. С S54 оба endpoint'а — внутренние: дверь Envoy отвечает на них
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
| Loki single-binary без HA/auth (S68) | один узел, ноль настройки | нет HA/мульти-тенанта | второй хост/мульти-тенант или SLA на логи → distributed Loki/object storage |
| сырые инфра-логи в сторе 14 дней (S68) | «логи всех подов» без выборочного исключения | возможный текст упавших SQL от postgres | вынос стенда за localhost / аудит → `log_min_error_statement=panic`, drop-stage (BL-093) |
| Alloy читает Docker API через сокет (S68) | простой сбор без коллектора на хосте | root-эквивалент на хосте (`:ro` не ограничивает API) | вынос стенда за localhost → docker-socket-proxy / discovery.kubernetes (ADR-012) |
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

Ревизии: v1.19 (S82: события/счётчик каталога источника, гейт свежести, `source_catalog` в `/readyz`) · v1.15 (S68: Loki + Alloy — централизованные логи, метки project/service/container, retention 14д, дашборд `app-logs`, trace↔logs) · v1.14 (S63: порт скрейпа `agent-api:8000` — инвариант топологии compose, BL-073.1; серии без эмитентов сверены — эмитентов нет до feat-016/кэша) · v1.13 (S62: `degrade.verdict` cause `generator` при исчерпании fuse; список cause +`plan_exhausted`) · v1.11 (S54: скрейп `agent-api:8000`, дверь не публикует `/metrics`) · v1.10 (S18: live-стек ADR-010 v1.4 — OTLP→Jaeger, метрики §2.3 на `agent-api`, JSON-логи, профиль observability, BL-023) · v1.9 (S36: источник /metrics — целевой agent-api, BL-047) · v1.8 (S35: graph.sync) · v1.7 (S33: diagnose.verdict/unavailable) · v1.6 (BL-048/D-041: agent.*/contour ретирены с тул-контуром) · Связанные ADR: ADR-002, ADR-007, **ADR-010** · Канон: hw-01/README.md §6 ·
Хранилище бизнес-трейса: er-data-model.md (`query_trace`) · Аудит S8: er-data-model.md (`agent_audit`) · Пороги: prd.md (NFR-1/2/6/8)
