# S18 — Observability Plane live: Jaeger + Prometheus + Grafana (feat-018)

Этап: V5 (ДЗ-06 «Контроль качества») · окно 09–12.12.2026 | Владелец: агент | Зависимости: S15, S49, S50, S51 | Оценка: 1.5 | Статус: ✅ 2026-12-02
Фичи: feat-018 — Observability Plane live (ADR-010); их dependencies уже в passing
Роль по фиче: закрывает feat-018 — финальная сессия, через make verify-feature

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент; куратор: пользователь. Предмет — live-наблюдаемость: OTel SDK в
приложении, спаны в Jaeger, метрики в Prometheus, дашборды и алерты в Grafana — «живые
дашборды — демонстрация ДЗ-06» (ADR-010 §5). Сессия идёт в реестре с самого первого плана;
файл оформлен в S48 (батч ДЗ-06, D-045).

Что стоит к старту (сверка кода 2026-12-02, S48; уточнено canon-check S18): события `Tracer`
несут латентность, токены и стоимость (S49), `agent-api` держит `/metrics` (S50: каркас OTel —
`infrastructure/observability/otel.py`, `ProcessMetrics` = MeterProvider + Prometheus reader,
gauge `agent_api_info`), `/livez`, `/readyz` (S50), события `guardrail_block` и `rate_limited`
(S51), `query_trace` — system of record (S49); `opentelemetry-sdk` и
`opentelemetry-exporter-prometheus` уже в `pyproject.toml:19-20`. Чего нет: OTLP-экспортёра и
спанов; инструментов `agent_*` (кроме `agent_api_info`); контейнеров jaeger/prometheus/grafana
(`docker-compose.yml` — три сервиса: postgres, neo4j, valkey); каталога `infra/`; структурных
JSON-логов (ConsoleTracer — человек, stderr; JSONL — файл `.harness/traces/`); цели
`infra-obs-up` в Makefile (BL-023). Канон: ADR-010 §4 (C1: self-hosted OTel без коллектора),
observability §2.1–2.3 (метрики: имена, типы, лейблы — `:108-118`), §3 (один запрос — один
`trace_id`), §4 (пороги и реакции — таблица алертов), §5 (health), §6 (чего сознательно нет).

Границы скоупа: без коллектора (OTel Collector — по триггерам ADR-010), без Loki и
trace-to-logs, без семплирования (100 %), без метрик CLI push'ем в Prometheus (вклад CLI —
аналитическим слоем `query_trace`); корневой `infra/` — новый путь скоупа (R4: зафиксировать
в `ARCHITECTURE.md`); ADR не нужен — ревизия ADR-010 до v1.4; дашборд как артефакт ДЗ-06
(скриншот) — S57.

### Правила для исполнителя

1. Ветка `feat-018-observability-live` от `milestone/v5`; merge — в `milestone/v5` напрямую (D-045); пуш — по команде владельца.
2. Инструментирование — на границе портов, в `infrastructure/observability/` (обёртки `LLMProvider`/`SQLExecutor`, sink-трейсер из событий порта `Tracer` → спаны и метрики); собирает `composition`. Единственный механизм спанов — sink из событий; обёртки адаптеров только эмитят события. Авто-инструментация psycopg MUST NOT: `db.statement` несёт текст SQL — PII (observability §2.2). Один TracerProvider и один MeterProvider на процесс, владелец — `AppRuntime` (flush/shutdown в `close`). `application/services` и `domain` не трогать (контракты `pyproject.toml` `[tool.importlinter]`).
3. Политика PII: в спанах, метриках и логах — только идентификаторы, счётчики, латентности, классы ошибок. Текст вопроса, SQL, payload — только в `query_trace` (observability §2.2). Лейблы — только низкой кардинальности (`node`, `role`, `model`, `status`, `class`): никакого `user_id`.
4. Телеметрия best-effort: async-batch, не блокирует запрос; потеря некритична (истина — в `query_trace`).
5. `/metrics` — тот же HTTP-сервер `agent-api`, что `/livez` и `/readyz`; Prometheus скрейбит напрямую, без коллектора (ADR-010 §4).
6. Всё локально: образы с фиксированными тегами, порты только на 127.0.0.1, данные телеметрии не покидают контур (ADR-010 C1; R-S4 — отдельный допуск по данным, уходящим к LLM-провайдеру, к телеметрии не относится).
7. **Ruling R1 (blocker):** терминального события в порту `Tracer` нет — корневой спан открывается sink'ом на `agent.start` (trace_id из payload), закрывается статусом из снимка терминального state. Обёртку `TraceWriterRunner` в composition обобщить до списка финализаторов (`PgTraceWriter`, `OtelTracer`) и ставить при наличии любого. Направление id — приложение → OTel; не-hex trace_id (демо-план) → новый OTel id (прецедент `pg_trace_writer._as_uuid`), связь — в атрибут.
8. **Ruling R2 (метрики):** `agent_runs_total{status}` и `agent_llm_*` — из событий/терминала; `agent_validator_rejects_total` эмитит только `hallucination`/`deny` (`join`/`step` заведены, не эмитятся — сноска observability §2.3); `agent_breaker_open` — observable-gauge с колбэком `provider.breaker_open()` из composition (события «закрыт» в потоке нет); `agent_cache_hits_total` заведён, не эмитится до feat-016.
9. **Ruling R3 (JSON-логи):** `log_format: console | json | auto = auto`; резолвит composition (`AppRuntime.build` → json, CLI → console); форматтер/sink — `infrastructure/observability/json_logging.py`, значения — аргументами из Settings; логи uvicorn — тот же dictConfig; `trace_id` — из текущего спана (у `llm.*`/`graph.node` его в payload нет).
10. **Ruling R4 (compose/security §5):** публикация только `127.0.0.1` остаётся (формулировку §5 уточняет Task 8); отдельная compose-сеть плоскости телеметрии; пароль администратора Grafana — `.env`, анонимный доступ выключен; секреты webhook Alertmanager — только `.env`; `infra-obs-down` — оба профиля без `-v`; `infra-down` обязан гасить профили; корневой `infra/` — новый путь скоупа (зафиксировать в `ARCHITECTURE.md`).

## Предусловия

- [x] S15 закрыта: `grep -n "| S15 |" solution/sessions.md` → ✅ 2026-11-22 (файл — в `sessions/archive/`)
- [x] S49 закрыта: `grep -n "| S49 |" solution/sessions.md` → ✅ 2026-12-02 (файл — в `sessions/archive/`)
- [x] S50 закрыта: `grep -n "| S50 |" solution/sessions.md` → ✅ 2026-12-02 (файл — в `sessions/archive/`)
- [x] S51 закрыта: `grep -n "| S51 |" solution/sessions.md` → ✅ 2026-12-02 (файл — в `sessions/archive/`); код влит в `milestone/v5` (4045905) перед стартом
- [x] `make check` зелёный (baseline): `./init.sh` EXIT=0, 1054 passed (2026-12-02, ветка feat-018 после fast-forward S51)
- [x] Фичи-зависимости полей «Фичи» уже в state=passing: feat-015, feat-026, feat-027, feat-028 — passing (сверка `feature_list.json` 2026-12-02)
- [x] Docker Desktop запущен: `docker info` → 29.9.3 (2026-12-02)
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе», feat-018 → active; ARCH-GATE — резолвится сейчас, ДО кода (canon-check architect ✅ либо обоснованный N/A)

## Задачи

### Task 1: Зависимости OTel

`opentelemetry-sdk` и `opentelemetry-exporter-prometheus` уже в `pyproject.toml:19-20` (S50);
добавляются явный `opentelemetry-api` и OTLP/HTTP-экспортёр
`opentelemetry-exporter-otlp-proto-http` 1.45.3 (версия в ногу с SDK) — ruling canon-check:
grpc-колесо для cp313-win теперь существует, но HTTP выбран осознанно (нет нативного grpcio,
Jaeger принимает 4318, эндпоинт проверяется curl). `uv.lock` — в коммите. OTLP-эндпоинт — env:
для HTTP это полный URL `/v1/traces`, не `host:4318`.

**✅ Самопроверка:**

```bash
uv sync --frozen && uv run python -c "import opentelemetry.sdk, opentelemetry.exporter.prometheus; print('ok')"   # ok
```

---

### Task 2: Спаны — прогон, узел FSM, LLM-вызов, SQL

`infrastructure/observability/otel.py` — расширить каркас S50 (`ProcessMetrics`): один
TracerProvider (BatchSpanProcessor + OTLP/HTTP) и один MeterProvider на процесс, владелец —
`AppRuntime` (flush/shutdown в `close`). Sink `OtelTracer` (новый файл рядом): корневой спан
открывается на `agent.start` с trace_id прогона и закрывается финализатором composition (R1)
статусом терминала; спаны `graph.node`, LLM-вызов (атрибуты `role`, `model`, tokens, `cost_rub`,
`timeout` — из payload `llm.*`, числа; `node`/`attempt` — корреляцией по `graph.node`, как в
писателе S49) и SQL (`datasource`, `row_count` — обёртка SQLExecutor эмитит событие/спан;
авто-инструментация psycopg запрещена). `trace_id` прогона = OTel trace id (observability §3);
не-hex id → новый OTel id (R1). Атрибуты/логи — allow-list по событию: `question` из
`agent.start` в спаны и логи не попадает. CLI: `force_flush` до выхода — BatchSpanProcessor
иначе теряет хвост.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_otel_tracer.py -q   # passed (без сети: InMemorySpanExporter): событие Tracer → спан с атрибутами-числами; agent.start → корневой спан, терминал закрывает; вопрос и SQL в атрибутах отсутствуют
```

---

### Task 3: Метрики §2.3

Инструменты с именами, типами и лейблами таблицы observability.md:108-118 (`agent_runs_total`,
`agent_llm_calls_total`, `agent_llm_latency_seconds`, `agent_llm_ttft_seconds`,
`agent_llm_cost_rub_total`, `agent_validator_rejects_total`, `agent_cache_hits_total`,
`agent_breaker_open`, `agent_rate_limited_total`), маппинг «событие Tracer → инструмент».
Лейблы — только низкой кардинальности (`node`, `role`, `model`, `status`, `class`, `result`);
никаких `user_id`/`trace_id` в лейблах. `agent_runs_total{status}` — на терминале из снимка
state (R1); `agent_rate_limited_total` — из события `rate_limited` (S51; `guardrail_block` идёт
в логи, отдельной метрики нет). `agent_validator_rejects_total` — только `hallucination`/`deny`
(R2: `join`/`step` заведены, не эмитятся — сноска §2.3). `agent_breaker_open` —
observable-gauge с колбэком `LLMProvider.breaker_open()` (R2). Бакеты гистограмм — именованные
кортежи, покрывающие пороги (латентность до ≥ 30 s при пороге 20 s; TTFT до ≥ 5 s при пороге
3 s). `agent_cache_hits_total` — инструмент заведён, не эмитется до feat-016.

**✅ Самопроверка:**

```bash
curl -s http://127.0.0.1:<API_PORT>/metrics | grep -c "^agent_"   # ≥ 6 после одного прогона
```

---

### Task 4: Структурные JSON-логи с `trace_id`

Форматтер stdlib `logging` → JSON-строка в stdout (observability §2.2: `ts`, `level`, `event`,
`trace_id`, `user_id`, служебные поля; без structlog) — `infrastructure/observability/json_logging.py`
(R3). События — по списку §2.2 из существующих событий `Tracer` (перечень — константы
`ports/tracer.py`); `trace_id` берётся из текущего спана (у `llm.*`/`graph.node` его в payload
нет). `Settings.log_format: console | json | auto = auto`; резолв — composition
(`AppRuntime.build` → json, CLI → console), apps не читает config напрямую. uvicorn и приложение
— один dictConfig, иначе stdout смешанный.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_json_logging.py -q   # passed: каждая строка парсится как JSON, несёт trace_id, без текста вопроса
```

---

### Task 5: Compose-профиль observability и цели Makefile

`docker-compose.yml`, профиль `observability`: jaeger (all-in-one, OTLP 4317/4318, Badger на
named volume), prometheus (scrape `agent-api` — v1 процесс на хосте:
`host.docker.internal:<API_PORT>`; `rule_files`), grafana (provisioning: datasources Prometheus
и Jaeger, дашборды JSON из `infra/observability/grafana/dashboards/`; admin-пароль из `.env`,
анонимный доступ выключен); отдельная compose-сеть плоскости телеметрии; alertmanager —
отдельный профиль `observability-alerts` (опционально, ADR-010 §5: «−1 контейнер —
конфигурационное решение»; webhook-секреты только `.env`). Healthchecks у всех трёх; порты
только 127.0.0.1 (R4). Makefile: `infra-obs-up`, `infra-obs-down` (оба профиля, без `-v`;
`infra-down` обязан гасить профили) — закрывает «несуществующую цель» BL-023.

**✅ Самопроверка:**

```bash
make infra-obs-up && docker compose ps --format "{{.Service}} {{.Status}}" | grep -E "jaeger|prometheus|grafana"   # три строки healthy (или starting → healthy)
```

---

### Task 6: Дашборды и алерты — по таблице §4

Каждая панель и каждое алерт-правило отвечают строке таблицы observability §4: success rate
< 80 %, p95 latency > 20 s, TTFT p95 > 3 s, средняя стоимость > 0,7 ₽, доли reject/degrade,
breaker и rate-limit, «watch the watcher» (`up`-таргеты, включая `/metrics` приложения).
Дашборды — JSON в репо (as code), алерты — файл правил Prometheus. Панели — только в терминах
существующих метрик/лейблов (R2: `class` = hallucination/deny; серии `join`/`step` не рисуются,
per-user панелей нет).

**✅ Самопроверка:**

```bash
ls infra/observability/grafana/dashboards/ | wc -l      # ≥ 1
grep -c "expr:" infra/observability/prometheus/*.yml     # ≥ 4 (по строкам §4)
```

---

### Task 7: Тесты стека на живых контейнерах

`src/tests/integration/test_observability.py` (skip без профиля/портов — как infra-скипы
conftest): спан прогона находится в Jaeger по `trace_id` (`/api/traces/{trace_id}`); `/metrics`
содержит `agent_runs_total`; target Prometheus в `/api/v1/targets` — up (поллить до первого
скрейпа: свежий Prometheus отдаёт `unknown`/`down`); datasource Grafana здоров.

**✅ Самопроверка:**

```bash
make infra-up && make infra-obs-up && uv run pytest src/tests/integration/test_observability.py -q   # passed, скипов нет
```

---

### Task 8: Канон — факт в том же коммите

`docs/observability.md` (as-is: live-стек построен, JSON-логи; хвосты «до него — Streamlit»
снять; **§2.1** — механизм спанов назвать: sink из событий + обёртки, авто-инструментация
psycopg MUST NOT; **§2.3** — R2: `class` только hallucination/deny, `join`/`step` заведены без
эмиссии, breaker — gauge по колбэку, cache — до feat-016; **§3** — trace_id = OTel id корневого
спана, не-hex fallback), `docs/diagrams/c4-l2-container.md` (as-is: Observability Plane
построен), `docs/ARCHITECTURE.md` (as-is/целевое; корневой `infra/` — путь скоупа, R4),
`docs/security.md` §5 (формулировка: публикация только 127.0.0.1 — не «наружу»; отдельная сеть
телеметрии; Grafana admin из `.env`, anonymous off), ADR-010 → v1.4 (OTLP/HTTP; эндпоинт — env,
протоколоспецифичен: `/v1/traces` vs `host:4317`; профили compose; Alertmanager опционален) +
строка `docs/adr/README.md` «Принято v1.4», `docs/RISKS.md` (R-C2/R-C4 — живой сигнал; ссылка
на R-S4 только про LLM-данные), `docs/README.md`. BL-023 — закрытие (файл + строка реестра).

**✅ Самопроверка:**

```bash
git grep -n -i "streamlit" -- docs/observability.md | grep -v -i "истор" | wc -l   # 0 живых упоминаний
grep -n "закрыт" solution/backlog/BL-023-observability-metrics-source.md            # ≥ 1
```

## Критерии приёмки

- [x] Прогон через `agent-api` даёт трейс в Jaeger с waterfall по узлам; `trace_id` прогона = OTel trace id (live: 17 спанов, `086159689c9041d0a3cf3ce3a8fdd350`)
- [x] Prometheus скрейбит `/metrics` `agent-api`; на дашборде есть success rate, p95 latency, TTFT, стоимость ₽, доли reject и rate-limit (target `agent-api` up; дашборд `agent-overview` провижинится)
- [x] В атрибутах спанов, лейблах метрик и JSON-логах нет текста вопроса, SQL и `user_id` в лейблах (проверено тестом)
- [x] JSON-логи несут `trace_id`; формат переключается настройкой (22 строки с `trace_id` в live-прогоне)
- [x] `make infra-obs-up` поднимает стек; тесты стека зелёные на живых контейнерах (3 passed)
- [x] `make verify-feature F=feat-018` PASS (state=passing, evidence записан); `make check` EXIT=0 (без Docker — со скипами стека)
- [x] Фичи закрыты или переданы: сессия-«закрывает» — все свои фичи в state=passing с evidence (`make verify-feature F=<id>` для каждой); сессия-«продолжает» — фича остаётся active с allowlist (`bash scripts/clean-state-check.sh . <id>`), продолжение зафиксировано в `progress.md`

## Ловушки

1. **Экспортёр**: HTTP выбран осознанно (canon-check: grpcio cp313-win существует, но HTTP без нативного колеса и с curl-отладкой); эндпоинт протоколоспецифичен — для HTTP полный URL `/v1/traces`.
2. **CLI теряет спаны при выходе**: BatchSpanProcessor асинхронен — `force_flush`/`shutdown` до выхода, тест на «спан дошёл».
3. **`dev`-JSONL несёт `rows_preview`** (observability §2.2): превью строк — не в спаны и не в логи.
4. **Кардиональность**: `edge_id`, `trace_id`, `user_id` в лейблах взорвут серии — только идентификаторы в атрибутах спанов, в лейблах — пять низких.
5. **Порог вне бакетов**: гистограмма с последним баком 10 s не увидит порог 20 s.
6. **Скрейп из контейнера**: v1 — процесс на хосте, Prometheus ходит на `host.docker.internal`; проверено canon-check на Docker Desktop 29.9.3 — loopback-биндинг из контейнера достижим, бинд не расширяем. Linux Engine — ограничение (нужен host-gateway и, возможно, не-loopback бинд) — записать в ловушки, в задачи не входит.
7. **Порты UI** (Jaeger 16686, Prometheus 9090, Grafana 3000): сверить с занятыми на хосте, публиковать только на 127.0.0.1.
8. **Badger на bind mount Windows** медленный — named volume.
9. **`uv add` меняет `uv.lock`** — коммитить вместе.
10. **verify-feature требует state=active**: активировать feat-018 в первый же день; цель `infra-obs-up` должна существовать до запуска verification.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision → rulings R1–R4 и правки плана внесены ДО кода (architect canon-check 2026-12-02, `solution/sessions/S18_session.md`): R1 (blocker) корневой спан на `agent.start` + финализатор composition по снимку терминального state — терминального события в порту `Tracer` нет; R2 метрики — `runs_total{status}` из терминала, validator только hallucination/deny, breaker — observable-gauge по колбэку, cache заведён без эмиссии; R3 JSON-логи `auto` (резолвит composition), `json_logging.py`, uvicorn тем же dictConfig; R4 compose/security — 127.0.0.1-публикация, сеть телеметрии, Grafana admin из `.env`, профили в `infra-obs-down`/`infra-down`. Экспортёр — OTLP/HTTP 1.45.3; ADR не нужен (ревизия ADR-010 до v1.4 + observability §2.1/§2.3/§3 + security §5 — Task 8).
- REVIEW-GATE: ✅ With fixes → закрыто. Ревью-1 (286efc9..b68dc17): 3 Critical + 3 Important + 6 Minor; fix-волна `b0cfae7`..`c5c5c22` — C1 нс-длительности, C2 `detail` в stdout-логе, C3 breaker-property, I4 fail-open финализаторов, I5 усиленный live-гейт, I6 pause→resume waterfall. Ре-ревью (286efc9..3dfdc71, независимая проверка bite: 9 failed на до-фиксовом коде): 0 Critical, 2 Important — утечка брошенных clarify-прогонов (TTL-sweep + закрытие узла паузы) и Prometheus без доставки в Alertmanager (alerting.alertmanagers + рендер секрета; попутно снят несуществующий флаг `--config.expand-env`, ронявший контейнер) — исправлены `f2fadb9` с регрессионными тестами (unit sweep, live alertmanager-гейт). Minor 9/9 закрыты (WARNING `resolve.rights_unavailable`, stale-докстринги/опечатки, SDK запинен, футер v1.10, REVIEW-GATE); BL-073 — политика скрейп-порта. Финальное ревью (286efc9..7d236a1): 0C/2I/7M — TTL sweep считается от паузы (`paused_monotonic`, а не от старта), live-гейт Alertmanager больше не скипается молча (`make infra-obs-alerts-up` + `OBSERVABILITY_ALERTS=1` → fail вместо skip); исправлено `d5bee05` с регресс-тестом «долгий прогон + свежая пауза»; Minor 5/7 закрыты (экранирование `\` в sed, `STATUS_BY_OUTCOME`/ERROR-статус sweep, тесты метрики и WARNING `resolve.rights_unavailable`, доки lifecycle/дубль ревизий), `_paused_runs` TTL и процесс-нота → BL-073. Ревью fix-волны (7d236a1..4d882dc): **Ready to merge: Yes**, 0C/0I/3M — I1/I2 подтверждены (TTL от паузы, bite регресса доказан; enforced alerts-гейт различает «выключено/сломанo»); sed-экранирование проверено на `& | \ $`; Minor (skip базовой плоскости при enforced-флаге, `paused_monotonic` Optional в тесте, `started_monotonic` как тест-сим) → BL-073. Итоговый диапазон: 286efc9..4d882dc.

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Task 1: `opentelemetry-api==1.45.3` и `opentelemetry-exporter-otlp-proto-http==1.45.3` в `pyproject.toml`/`uv.lock` (коммит 93b5686).
  - Task 2: спаны — `OtelTelemetry` (один TracerProvider/MeterProvider, OTLP/HTTP → Jaeger, BatchSpanProcessor, короткий таймаут экспортёра), корневой спан на `agent.start` с trace_id прогона, финализатор `write_run` закрывает корень статусом терминала; спаны `node.<имя>`, `llm.complete`, `llm.timeout`, `llm.reject`, `sql.execute`; не-hex trace_id → новый OTel id + атрибут `agent.trace_id` (R1). `TraceWriterRunner` обобщён до `TraceFinalizerRunner` (список финализаторов). Коммит 93b5686.
  - Task 3: метрики §2.3 — `agent_runs_total{status}`, `agent_llm_calls_total{node,role}`, `agent_llm_latency_seconds`, `agent_llm_ttft_seconds`, `agent_llm_cost_rub_total`, `agent_validator_rejects_total{class}`, `agent_cache_hits_total` (заведён без эмиссии), `agent_breaker_open` (observable-gauge по колбэку), `agent_rate_limited_total`; бакеты покрывают пороги §4 (R2). Коммит 93b5686.
  - Task 4: JSON-логи — `JsonFormatter`/`JsonLogTracer`, `trace_id` из OTel-прогона, `LOG_FORMAT=auto` → json у agent-api / console у CLI, uvicorn тем же dictConfig; PII-фильтр `privacy.public_payload` (R3). Коммит 93b5686.
  - Task 5: compose-профиль `observability` (jaeger/prometheus/grafana, healthchecks, отдельная сеть, 127.0.0.1), `observability-alerts` (Alertmanager, webhook из `.env`), `make infra-obs-up`/`infra-obs-down`, `infra-down` гасит оба профиля (R4, BL-023). Коммит 170c275.
  - Task 6: дашборд `infra/observability/grafana/dashboards/agent-overview.json` (success rate, средняя стоимость, breaker, rate-limit, исходы, p95 latency, TTFT p95, rejects, up-таргеты) + 7 правил Prometheus по §4. Коммит 170c275.
  - Task 7: `src/tests/integration/test_observability.py` — спан в Jaeger по trace_id, `/metrics` с `agent_runs_total`, up-таргеты Prometheus, health datasource Grafana; 3 passed на живых контейнерах. Коммит 21dd61e.
  - Task 8: канон — observability v1.10, ADR-010 v1.4 + реестр, c4-l2 v2.2, ARCHITECTURE (`infra/` — путь скоупа), security §5, RISKS R-C2/R-C4, docs/README, `.env.example`; BL-023 закрыт. Коммит b68dc17.
  - Тесты: 21 новый unit (спаны/метрики/PII, JSON-логи, SQL-обёртка, регрессы C1/C2/C3/I4/I6 + sweep пауз) + 4 integration (live-стек: Jaeger/Prometheus/Grafana + Alertmanager при профиле alerts); `make check` EXIT=0, 1077 passed/4 skipped (obs-стек остановлен), live-интеграция — 4 passed.
  - Layer 3 (живой): `agent-api` + `/ask` («Сколько всего заказов в базе?») → result `done`, trace_id `086159689c9041d0a3cf3ce3a8fdd350`; Jaeger `/api/traces/...` — 17 спанов (agent.run, 10 узлов, llm.complete, sql.execute); `/metrics` — `agent_runs_total{status="ok"} 1`, llm-серии по node/role; target Prometheus `agent-api` — up; Grafana дашборд «Agent overview» в provisioning; JSON-логи — 22 строки с `trace_id`, без текста вопроса.
  - Ревью-волна (c5c5c22): C1 — единица нс (`_NS_PER_MS`) в `llm.complete`/`sql.execute`/синтетическом корне, waterfall больше не раздут ×1000; C2 — `log_payload` скрывает `detail` (сырой текст БД/SQL) из stdout, отказы — WARNING; C3 — `watch_breaker` читает property `breaker_open` (gauge и алерт `AgentBreakerOpen` живые); I4 — fail-open цикл финализаторов; I5 — live-гейт проверяет длительность спана, отсутствие вопроса в Jaeger и gauge breaker; I6 — хуки `pause_run`/`resume_run` в `TraceFinalizerRunner`/`OtelTelemetry` — waterfall resume-сегмента не теряется, корень паузы не вытесняется новым вопросом; Minor → BL-073.
  - Ре-ревью-волна (f2fadb9): I1 ре-ревью — `_sweep_paused` снимает clarify-прогоны по TTL (`Settings.clarify_session_ttl_s`), `pause_run` закрывает узел (waterfall не «40 минут»), тест `test_abandoned_paused_run_swept_after_ttl`; I2 ре-ревью — `alerting.alertmanagers` в prometheus.yml (правила доходят до Alertmanager), Alertmanager рендерит шаблон webhook-URL из `.env` на старте (флаг expand-env не существует), live-гейт `/api/v1/alertmanagers` (4 passed с профилем alerts); Minor — WARNING для `resolve.rights_unavailable`, stale-докстринги/опечатки/футер v1.10, `opentelemetry-sdk==1.45.3`.
  - Финальное ревью-волна (d5bee05): I1 — `paused_monotonic` (TTL паузы не зависит от длительности прогона; регресс «долгий сегмент + свежая пауза»), sweep ставит `STATUS_BY_OUTCOME` и ERROR-статус как терминал; I2 — `make infra-obs-alerts-up` + `OBSERVABILITY_ALERTS=1`: недоступный Alertmanager = fail, а не skip; Minor — экранирование `\` в рендере URL, тесты «метрика не считает брошенный» и WARNING `resolve.rights_unavailable`, lifecycle/дубль ревизий в observability, `_paused_runs` TTL → BL-073. Живой enforced-гейт — 4 passed; make check 1083 passed.
  - Ревью fix-волны (7d236a1..4d882dc): «Ready to merge: Yes» 0C/0I/3M — регресс I1 доказанно кусается (старый предикат снимает run), гонок/дедлоков нет (все мутации под lock), sed round-trip `& | \ $` без потерь, числа сходятся (1079/4 skip без Docker = 1083 с стеком). Minor → BL-073.
- Отклонения от плана:
  - Тест стека не поднимает `agent-api` как процесс: `/metrics` проверяется через `TestClient` того же рантайма (маршрут и `OtelTelemetry` реальные), target `agent-api` в Prometheus проверен вручную на Layer 3. Причина — тест не должен зависеть от живого LLM/занятого порта; сквозной прогон выполнен отдельно.
  - `api_port` в `prometheus.yml` зафиксирован 8000 (Prometheus не раскрывает env в конфиге); при смене `API_PORT` правится конфиг — отмечено комментарием.
  - `integration`-тест Grafana берёт пароль из `Settings.grafana_admin_password` (`.env`) с fallback из compose-дефолта (локальный стенд); auth обязателен — анонимный доступ выключен (R4).
- Перенесено в другие сессии:
  - S57 — скриншот живого дашборда как артефакт ДЗ-06 (по плану сессии).
  - BL-023 закрыт в этой сессии; Minor-остаток ревью — BL-073 (порт скрейпа Prometheus, fallback пароля Grafana, серии без эмитентов).

