# S18 — Observability Plane live: Jaeger + Prometheus + Grafana (feat-018)

Этап: V5 (ДЗ-06 «Контроль качества») · окно 09–12.12.2026 | Владелец: агент | Зависимости: S15, S49, S50, S51 | Оценка: 1.5 | Статус: [ ] не начата
Фичи: feat-018 — Observability Plane live (ADR-010); их dependencies уже в passing
Роль по фиче: закрывает feat-018 — финальная сессия, через make verify-feature

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент; куратор: пользователь. Предмет — live-наблюдаемость: OTel SDK в
приложении, спаны в Jaeger, метрики в Prometheus, дашборды и алерты в Grafana — «живые
дашборды — демонстрация ДЗ-06» (ADR-010 §5). Сессия идёт в реестре с самого первого плана;
файл оформлен в S48 (батч ДЗ-06, D-045).

Что стоит к старту (сверка кода 2026-12-02, S48): события `Tracer` несут латентность, токены и
стоимость (S49), `agent-api` держит `/metrics` (каркас OTel: MeterProvider + Prometheus reader),
`/livez`, `/readyz` (S50), события `guardrail_block` и `rate_limited` (S51), `query_trace` —
system of record (S49). Чего нет: ни одного вхождения prometheus/opentelemetry/jaeger/grafana в
`src/`, `docker-compose.yml` (три сервиса: postgres, neo4j, valkey — `:7-55`) и
`pyproject.toml`; каталога `infra/` нет; структурных JSON-логов нет (ConsoleTracer — человек,
stderr; JSONL — файл `.harness/traces/`); цели `infra-obs-up` в Makefile нет — verification
feat-018 упала бы до тестов (BL-023). Канон: ADR-010 §4 (C1: self-hosted OTel без коллектора),
observability §2.1–2.3 (метрики: имена, типы, лейблы — `:108-118`), §3 (один запрос — один
`trace_id`), §4 (пороги и реакции — таблица алертов), §5 (health), §6 (чего сознательно нет).

Границы скоупа: без коллектора (OTel Collector — по триггерам ADR-010), без Loki и
trace-to-logs, без семплирования (100 %), без метрик CLI push'ем в Prometheus (вклад CLI —
аналитическим слоем `query_trace`); дашборд как артефакт ДЗ-06 (скриншот) — S57.

### Правила для исполнителя

1. Ветка `feat-018-observability-live` от `milestone/v5`; merge — в `milestone/v5` напрямую (D-045); пуш — по команде владельца.
2. Инструментирование — на границе портов, в `infrastructure/observability/` (обёртки `LLMProvider`/`SQLExecutor`, sink-трейсер из событий порта `Tracer` → спаны и метрики); собирает `composition`. `application/services` и `domain` не трогать (контракты `pyproject.toml` `[tool.importlinter]`).
3. Политика PII: в спанах, метриках и логах — только идентификаторы, счётчики, латентности, классы ошибок. Текст вопроса, SQL, payload — только в `query_trace` (observability §2.2). Лейблы — только низкой кардинальности (`node`, `role`, `model`, `status`, `class`): никакого `user_id`.
4. Телеметрия best-effort: async-batch, не блокирует запрос; потеря некритична (истина — в `query_trace`).
5. `/metrics` — тот же HTTP-сервер `agent-api`, что `/livez` и `/readyz`; Prometheus скрейбит напрямую, без коллектора (ADR-010 §4).
6. Всё локально: образы с фиксированными тегами, порты только на 127.0.0.1, данные телеметрии не покидают контур (R-S4).

## Предусловия

- [ ] S15 закрыта: `grep -n "| S15 |" solution/sessions.md` → ✅ (✅ + дата; файл — в `sessions/archive/`)
- [ ] S49 закрыта: `grep -n "| S49 |" solution/sessions.md` → ✅ (✅ + дата; файл — в `sessions/archive/`)
- [ ] S50 закрыта: `grep -n "| S50 |" solution/sessions.md` → ✅ (✅ + дата; файл — в `sessions/archive/`)
- [ ] S51 закрыта: `grep -n "| S51 |" solution/sessions.md` → ✅ (✅ + дата; файл — в `sessions/archive/`)
- [ ] `make check` зелёный (baseline репозитория)
- [ ] Фичи-зависимости полей «Фичи» уже в state=passing (сверка `feature_list.json`; незакрытая зависимость = сессия не начинается, а переупорядочивается)
- [ ] Docker Desktop запущен: `docker info` → OK (профиль observability — контейнеры; без Docker тесты стека скипируются, но закрыть фичу без них нельзя)
- [ ] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: Зависимости OTel

`opentelemetry-api`, `opentelemetry-sdk`, экспортёр OTLP и `opentelemetry-exporter-prometheus`;
`uv.lock` — в коммите. Экспортёр: предпочесть `opentelemetry-exporter-otlp-proto-http` (без
grpc-колеса на Windows/Python 3.13); grpc-вариант — только если колесо ставится чисто
(проверить на ARCH-GATE и записать выбор).

**✅ Самопроверка:**

```bash
uv sync --frozen && uv run python -c "import opentelemetry.sdk, opentelemetry.exporter.prometheus; print('ok')"   # ok
```

---

### Task 2: Спаны — прогон, узел FSM, LLM-вызов, SQL

`infrastructure/observability/otel.py` и sink `OtelTracer`: корневой спан на прогон, по спану на
узел FSM, LLM-вызов (атрибуты `role`, `model`, `tokens`, `cost_rub`, `timeout` — из payload
`llm.*`, числа, не payload; `node` и `attempt` — корреляцией по `graph.node`, как в писателе
S49), SQL (`datasource`, `row_count`) — ADR-010 §4. `trace_id` прогона
= OTel trace id (observability §3). CLI: `force_flush` до выхода — BatchSpanProcessor иначе
теряет хвост.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_otel_tracer.py -q   # passed: событие Tracer → спан с атрибутами-числами; вопрос и SQL в атрибутах отсутствуют
```

---

### Task 3: Метрики §2.3

Инструменты с именами, типами и лейблами таблицы observability.md:108-118 (`agent_runs_total`,
`agent_llm_calls_total`, `agent_llm_latency_seconds`, `agent_llm_ttft_seconds`,
`agent_llm_cost_rub_total`, `agent_validator_rejects_total`, `agent_cache_hits_total`,
`agent_breaker_open`, `agent_rate_limited_total`), маппинг «событие Tracer → инструмент».
Бакеты гистограмм — именованные кортежи, покрывающие пороги (латентность до ≥ 30 s при пороге
20 s; TTFT до ≥ 5 s при пороге 3 s). `agent_cache_hits_total` — инструмент заведён, не
эмитется до feat-016.

**✅ Самопроверка:**

```bash
curl -s http://127.0.0.1:<API_PORT>/metrics | grep -c "^agent_"   # ≥ 6 после одного прогона
```

---

### Task 4: Структурные JSON-логи с `trace_id`

Форматтер stdlib `logging` → JSON-строка в stdout (observability §2.2: `ts`, `level`, `event`,
`trace_id`, `user_id`, служебные поля; без structlog). События — по списку §2.2 из уже
существующих событий `Tracer` (перечень — константы `ports/tracer.py`). `Settings`:
`log_format = console | json` — json для `agent-api`, console для CLI по умолчанию.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_json_logging.py -q   # passed: каждая строка парсится как JSON, несёт trace_id, без текста вопроса
```

---

### Task 5: Compose-профиль observability и цели Makefile

`docker-compose.yml`, профиль `observability`: jaeger (all-in-one, OTLP 4317/4318, Badger на
named volume), prometheus (scrape `agent-api` — v1 процесс на хосте: `host.docker.internal:<API_PORT>`;
`rule_files`), grafana (provisioning: datasources Prometheus и Jaeger, дашборды JSON из
`infra/observability/grafana/dashboards/`); alertmanager — отдельный профиль
`observability-alerts` (опционально, ADR-010 §5: «−1 контейнер — конфигурационное решение»).
Healthchecks у всех трёх; порты только 127.0.0.1. Makefile: `infra-obs-up`, `infra-obs-down`
(закрывает «несуществующую цель» BL-023).

**✅ Самопроверка:**

```bash
make infra-obs-up && docker compose ps --format "{{.Service}} {{.Status}}" | grep -E "jaeger|prometheus|grafana"   # три строки healthy (или starting → healthy)
```

---

### Task 6: Дашборды и алерты — по таблице §4

Каждая панель и каждое алерт-правило отвечают строке таблицы observability §4: success rate
< 80 %, p95 latency > 20 s, TTFT p95 > 3 s, средняя стоимость > 0,7 ₽, доли reject/degrade,
breaker и rate-limit, «watch the watcher» (`up`-таргеты, включая `/metrics` приложения).
Дашборды — JSON в репо (as code), алерты — файл правил Prometheus.

**✅ Самопроверка:**

```bash
ls infra/observability/grafana/dashboards/ | wc -l      # ≥ 1
grep -c "expr:" infra/observability/prometheus/*.yml     # ≥ 4 (по строкам §4)
```

---

### Task 7: Тесты стека на живых контейнерах

`src/tests/integration/test_observability.py` (skip без профиля): спан прогона находится в
Jaeger по `trace_id` (`/api/traces/{trace_id}`); `/metrics` содержит `agent_runs_total`; target
Prometheus в `/api/v1/targets` — up; datasource Grafana здоров.

**✅ Самопроверка:**

```bash
make infra-up && make infra-obs-up && uv run pytest src/tests/integration/test_observability.py -q   # passed, скипов нет
```

---

### Task 8: Канон — факт в том же коммите

`docs/observability.md` (as-is: live-стек построен, JSON-логи; хвосты «до него — Streamlit»
снять), `docs/diagrams/c4-l2-container.md` (as-is: Observability Plane построен),
`docs/ARCHITECTURE.md` (as-is/целевое), `docs/security.md` §5 (сегментация плоскости телеметрии
на compose-сетях), ADR-010 → ревизия с фактами (тип экспортёра, профили compose, Alertmanager
опционально), `docs/RISKS.md` (R-C2/R-C4 — живой сигнал), `docs/README.md`. BL-023 — закрытие
(файл + строка реестра).

**✅ Самопроверка:**

```bash
git grep -n -i "streamlit" -- docs/observability.md | grep -v -i "истор" | wc -l   # 0 живых упоминаний
grep -n "закрыт" solution/backlog/BL-023-observability-metrics-source.md            # ≥ 1
```

## Критерии приёмки

- [ ] Прогон через `agent-api` даёт трейс в Jaeger с waterfall по узлам; `trace_id` прогона = OTel trace id
- [ ] Prometheus скрейбит `/metrics` `agent-api`; на дашборде есть success rate, p95 latency, TTFT, стоимость ₽, доли reject и rate-limit
- [ ] В атрибутах спанов, лейблах метрик и JSON-логах нет текста вопроса, SQL и `user_id` в лейблах (проверено тестом)
- [ ] JSON-логи несут `trace_id`; формат переключается настройкой
- [ ] `make infra-obs-up` поднимает стек; тесты стека зелёные на живых контейнерах
- [ ] `make verify-feature F=feat-018` PASS (state=passing, evidence записан); `make check` EXIT=0 (без Docker — со скипами стека)
- [ ] Фичи закрыты или переданы: сессия-«закрывает» — все свои фичи в state=passing с evidence (`make verify-feature F=<id>` для каждой); сессия-«продолжает» — фича остаётся active с allowlist (`bash scripts/clean-state-check.sh . <id>`), продолжение зафиксировано в `progress.md`

## Ловушки

1. **grpc-экспортёр на Windows/Python 3.13**: колесо `grpcio` может не поставиться — http-экспортёр предпочтительнее; выбор записать.
2. **CLI теряет спаны при выходе**: BatchSpanProcessor асинхронен — `force_flush`/`shutdown` до выхода, тест на «спан дошёл».
3. **`dev`-JSONL несёт `rows_preview`** (observability §2.2): превью строк — не в спаны и не в логи.
4. **Кардиональность**: `edge_id`, `trace_id`, `user_id` в лейблах взорвут серии — только идентификаторы в атрибутах спанов, в лейблах — пять низких.
5. **Порог вне бакетов**: гистограмма с последним баком 10 s не увидит порог 20 s.
6. **Скрейп из контейнера**: v1 — процесс на хосте, Prometheus ходит на `host.docker.internal`; бинд `agent-api` только на 127.0.0.1 делает его недостижимым из контейнера — проверить доступность адреса (решение — на ARCH-GATE, не расширять наружу без нужды).
7. **Порты UI** (Jaeger 16686, Prometheus 9090, Grafana 3000): сверить с занятыми на хосте, публиковать только на 127.0.0.1.
8. **Badger на bind mount Windows** медленный — named volume.
9. **`uv add` меняет `uv.lock`** — коммитить вместе.
10. **verify-feature требует state=active**: активировать feat-018 в первый же день; цель `infra-obs-up` должна существовать до запуска verification.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ <verdict: compliant | violations | needs-decision> + <план/файл> | N/A — <причина>]
- REVIEW-GATE: [✅ <Ready to merge? вердикт> + <BASE7>..<HEAD7> | N/A — <причина>]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - [Task: что реально сделано, коммиты, число тестов/ассертов, live-прогон]
- Отклонения от плана:
  - [что сделали не так, как в задаче, и почему; каждое отклонение — осознанное]
- Перенесено в другие сессии:
  - [ID сессии — что перенесено и почему; если в беклог — BL-NN-файл в solution/backlog/ (см. backlog/README.md)]
