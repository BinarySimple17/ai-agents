# S68 — Наблюдаемость: Loki + Alloy и дашборд логов всех контейнеров

Этап: V6 (выпускная, ветка `milestone/mvp`) | Владелец: агент | Зависимости: S67 (последняя закрытая); feat-018, feat-029 — passing | Оценка: 1 | Статус: ✅ 2026-12-06
Фичи: feat-035 — Централизованные логи: Loki + Alloy и дашборд логов всех контейнеров; их dependencies уже в passing
Роль по фиче: закрывает feat-035 — финальная сессия, через make verify-feature

## ⚠️ Прочитай перед началом

Исполнитель — ИИ-агент. Стенд — локальный Docker Compose (10 контейнеров: postgres,
neo4j, valkey, jaeger, prometheus, grafana, frontend, auth, agent-api, envoy).
Наблюдаемость v1 (feat-018) уже стоит: OTel-спаны → Jaeger, метрики → Prometheus,
Grafana с provisioning (`infra/observability/grafana/`), структурные JSON-логи
`agent-api` и `auth`, дашборд `agent-overview`.

Задача сессии — **вариант A**: централизованные логи Loki + Grafana Alloy, datasource
Loki в Grafana, корреляция `trace_id` ↔ Jaeger, дашборд «логи всех контейнеров».
Причина: `docs/observability.md` §6 сознательно откладывал Loki с триггером
«нужен корреляционный поиск по логам в UI» — триггер наступил; FR-11 (`docs/prd.md`)
требует структурных логов с `trace_id`, а искать их сейчас можно только `docker logs`
по одному контейнеру.

**Сознательно НЕ делается в этой сессии:**
- `hw-06/**` и ветка `harness/hw-06-artifacts` не трогаются (замороженный артефакт, D-037);
- никаких изменений в `src/text_to_sql_agent/domain/` и `application/` (кроме правки
  логирования frontend в composition);
- нет k8s-манифестов (стенд — compose; «поды» = контейнеры), нет Grafana Cloud/managed;
- нет изменений алерт-правил и Alertmanager; нет log-based алертов (вне скоупа);
- OTel Collector не вводится — Alloy собирает только логи контейнеров через Docker API.

### Правила для исполнителя

1. Рабочая ветка — `feat-035-grafana-logs` от `milestone/mvp`; `milestone/v5` и
   `harness/hw-06-artifacts` — не трогать (hw-06 заморожен).
2. Правки — только: `docker-compose.yml`, `infra/observability/**`, `Makefile`,
   `src/text_to_sql_agent/composition/frontend_runtime.py`, `src/tests/**`,
   `docs/observability.md`, `docs/security.md`, `docs/adr/**`, `docs/arch-package.md`,
   `docs/ARCHITECTURE.md`, `docs/diagrams/**`, `progress.md`, `feature_list.json`,
   `solution/**` (canon-check S68: security §5 и arch-package перечисляют плоскость
   телеметрии — синк обязателен в том же коммите).
3. Loki и Alloy — только в профиле `observability`; порты наружу не публикуются
   (Grafana — как сейчас, `127.0.0.1:3000`). Образы официальные, с точными пинами
   (правило 10 S00); секреты — только `.env`.
4. Метки Loki — только `project`, `service`, `container` (низкая кардинальность);
   `container_id`/`image`/`__meta_*` в stream-метки не попадают. Содержимое логов
   не индексируется — только фильтры.
5. ARCH-GATE обязателен до первого код-коммита: новый контейнер/зависимость —
   canon-check архитектора; решение по ADR (новый ADR-014 «Логи: Loki + Alloy» либо
   ревизия ADR-010) фиксируется в строке гейта и в `docs/adr/README.md`.
   **Рулинг S68: ревизия ADR-010 → v1.6** (не ADR-014: §5 уже относит Loki-триггер
   к ADR-010, «один ADR = одно решение», прецедент Jaeger/Tempo — ревизия).
   Допуски, зафиксированные владельцем (2026-12-06): (а) docker.sock только у `alloy`
   при профильном запуске, официальном запиненном образе, без published-портов и в
   сети `telemetry`; триггер пересмотра — docker-socket-proxy при выносе стенда за
   пределы localhost; Alloy переносим в k8s (`discovery.kubernetes`); (б) сырые логи
   инфры (в т.ч. возможный текст SQL от postgres) — осознанный допуск, тот же текст
   уже в `docker logs`; `log_min_error_statement=panic` — BL-093.

## Предусловия

- [x] S67 закрыта: `grep -c '^| S67 |.*✅ 2026-12-05' solution/sessions.md` → `1`
- [x] `make check` зелёный (baseline репозитория) — `./init.sh` exit 0 (2026-12-06)
- [x] Фичи-зависимости `feat-018`, `feat-029` в state=passing:
  `python -c "import json;d=json.load(open('feature_list.json'));print([f['state'] for f in d['features'] if f['id'] in ('feat-018','feat-029')])"` → `['passing', 'passing']`
- [x] Docker доступен и стенд поднят: `docker ps --format '{{.Names}}' | wc -l` → `≥ 10` (gateway + observability профили) — 10
- [x] `hw-06/` не изменяется: `git status --short -- hw-06` → пусто
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: Loki + Alloy в compose

Файлы:
- `infra/observability/loki/loki-config.yml` — single-binary: `auth_enabled: false`
  (сеть telemetry, порт не публикуется), filesystem storage, schema tsdb/v13,
  `limits_config.retention_period: 336h` (14 дней, как Jaeger/Prometheus), compactor
  `retention_enabled: true`, `delete_request_store: filesystem`, отключить analytics/usage stats.
- `infra/observability/alloy/config.alloy` — `discovery.docker` (`unix:///var/run/docker.sock`),
  `discovery.relabel` → `container` (из `__meta_docker_container_name`, срезать `/`),
  `service` (`com_docker_compose_service`), `project` (`com_docker_compose_project`);
  **`keep` по `__meta_docker_container_name =~ "/hw-text2sql-.*"`** (иначе в Loki уйдут
  логи чужих контейнеров хоста);
  `loki.source.docker` (`targets` = discovery, `relabel_rules` = discovery.relabel.rules),
  `loki.write` → `http://loki:3100/loki/api/v1/push`.
- `infra/observability/prometheus/prometheus.yml` — джобы `loki:3100` и `alloy:12345`
  («watch the watcher», observability §5; алерт `up == 0` уже покрывает).
- `docker-compose.yml` — сервисы `loki` и `alloy`, `profiles: ["observability"]`,
  `networks: [telemetry]`; тома `lokidata:/loki` и `alloydata:/var/lib/alloy/data`;
  Alloy монтирует `/var/run/docker.sock:/var/run/docker.sock:ro`; healthcheck Loki
  (`wget -q -O - http://127.0.0.1:3100/ready`); healthcheck Alloy — `bash -c 'exec 3<>/dev/tcp/127.0.0.1/12345'`
  (в образе v1.5.1 нет wget/curl, но есть bash); `grafana.depends_on` += `loki: service_healthy`.
- `Makefile` — `infra-obs-down`: добавить `loki alloy` в список `rm -sf` (иначе
  `make infra-obs-down` их не погасит, как в ревью S18 M7).

**✅ Самопроверка:**

```bash
docker compose --profile observability config -q   # exit 0
make infra-obs-up                                  # exit 0, стек поднят
docker ps --format '{{.Names}} {{.Status}}' | grep -E 'loki|alloy'   # оба running; loki (healthy)
docker compose exec -T loki wget -qO- http://127.0.0.1:3100/ready    # «ready»
make infra-obs-down && docker ps --format '{{.Names}}' | grep -E 'loki|alloy' | wc -l   # 0
```

---

### Task 2: Datasource Loki и корреляция trace_id ↔ Jaeger

Файл `infra/observability/grafana/provisioning/datasources/datasources.yml`:
- datasource `Loki`, `uid: loki`, `type: loki`, `url: http://loki:3100`, `access: proxy`,
  `editable: false`, `jsonData.maxLines` (напр. 1000);
- `derivedFields`: `trace_id`, `matcherRegex` на JSON-логи (`"trace_id"\s*:\s*"([a-f0-9]{32})"`),
  `datasourceUid: jaeger`, `url: '$${__value.raw}'`, `urlDisplayLabel: «Трейс в Jaeger»`;
- в datasource `Jaeger` — `jsonData.tracesToLogsV2`: `datasourceUid: loki`,
  `filterByTraceID: true`, `spanStartTimeShift: -5m`, `spanEndTimeShift: 5m` (обратный переход
  «спан → логи»).

**✅ Самопроверка:**

```bash
make infra-obs-up
GRAFANA_ADMIN_PASSWORD=$(grep '^GRAFANA_ADMIN_PASSWORD=' .env | cut -d= -f2-)
curl -fsS -u "admin:${GRAFANA_ADMIN_PASSWORD}" http://127.0.0.1:3000/api/datasources \
  | python -c "import json,sys; print([(d['name'],d['uid']) for d in json.load(sys.stdin)])"   # есть ('Loki','loki') и Jaeger
docker compose logs grafana | grep -i 'provisioning error' | wc -l                          # 0
```

---

### Task 3: Дашборд «Logs — все поды» (`app-logs`)

Файл `infra/observability/grafana/dashboards/app-logs.json` (uid `app-logs`, folder — provisioning):
- переменные: `project` (`label_values(project)`), `service` (`label_values({project=~"$project"}, service)`,
  multi + All), `level` (custom: `.*|INFO|WARNING|ERROR`, All), `search` (textbox);
- панели:
  1. logs «Приложения (JSON)» — `{project=~"$project", service=~"agent-api|auth|frontend"} | json | level=~"$level" |~ "$search"`;
  2. logs «Инфраструктура (raw)» — `{project=~"$project", service=~"$service", service!~"agent-api|auth|frontend"} |~ "$search"`;
  3. timeseries «Объём по сервисам» — `sum by (service) (rate({project=~"$project", service=~"$service"}[$__interval]))`;
  4. timeseries «ERROR/WARN по сервисам» — `sum by (service) (count_over_time({project=~"$project", service=~"$service"} | json | level=~"WARNING|ERROR" [$__interval]))`;
  5. stat «ERROR за 1 час» — `sum(count_over_time({project=~"$project", service=~"$service"} | json | level="ERROR" [1h]))`.

**✅ Самопроверка:**

```bash
make infra-obs-up
GRAFANA_ADMIN_PASSWORD=$(grep '^GRAFANA_ADMIN_PASSWORD=' .env | cut -d= -f2-)
curl -fsS -u "admin:${GRAFANA_ADMIN_PASSWORD}" http://127.0.0.1:3000/api/dashboards/uid/app-logs \
  | python -c "import json,sys; d=json.load(sys.stdin); print(d['dashboard']['title'], len(d['dashboard']['panels']))"   # «Logs — все поды», ≥5 панелей
```

---

### Task 4: Структурные JSON-логи frontend

Сейчас `FrontendRuntime.build()` (`src/text_to_sql_agent/composition/frontend_runtime.py`)
не вызывает `configure_logging` (в отличие от `auth_runtime.py:79`), а `uvicorn.run(...,
log_config=None)` собственных handlers не ставит — структурированных логов у frontend нет.
Вызвать `configure_logging(LOG_FORMAT_JSON)` в `FrontendRuntime.build()` (константы —
`infrastructure/observability/json_logging.py`); формат `auto` для долгоживущего процесса
уже резолвится в json (R3), менять контракт не нужно.

**✅ Самопроверка:**

```bash
make infra-gateway-up   # или docker compose --profile gateway up -d --build frontend
docker compose logs --tail 30 frontend | python -c "
import json,sys
for line in sys.stdin:
    line=line.strip()
    if line: json.loads(line)
print('json ok')"   # «json ok» — каждая строка валидный JSON
docker compose logs --tail 30 frontend | grep -c '\"level\"'   # ≥ 1
```

---

### Task 5: Интеграционный тест, документация, ADR

- `src/tests/integration/test_logs_observability.py` — по образцу
  `src/tests/integration/test_observability.py`: модуль-фикстура скипает без
  Grafana (`127.0.0.1:3000`); порт Loki наружу не публикуется — запросы к Loki идут
  **через Grafana-proxy** (`/api/datasources/proxy/uid/loki/loki/api/v1/…`, basic-auth
  admin из `.env`/дефолт), без subprocess docker. Проверки: health datasource Loki;
  `/labels` содержит `project/service/container` и только allowlist-метки
  (`__name__`, `filename` — допустимы, id/image/`__meta_*` — нет); query_range по
  `{project="hw"}` возвращает строки; JSON-строка `agent-api` разбирается в
  `level/event/trace_id`; retention 336h читается из Loki `/config`. В CI профиль не
  поднимается — тест там skipped (норма, как у test_observability).
- `src/tests/unit/test_observability_compose.py` — инварианты границы по образцу
  `test_gateway_config.py`: у `loki`/`alloy` нет `ports`, `profiles == [observability]`,
  `networks == [telemetry]`, сокет смонтирован только у `alloy`, образы с точными
  пинами, `infra-obs-down` перечисляет `loki alloy`.
- `docs/observability.md` §2.2 — «Loki сознательно не ставится» → построенное описание
  (Loki+Alloy, метки, retention, дашборд, корреляция); уровень в примере — `WARNING`
  (форматтер пишет `record.levelname`, не `WARN`); §6 — строка «логи в stdout JSON,
  без Loki» заменяется на честный остаток (single-binary без HA/auth, нет log-based
  алертов, multiline-разбор при необходимости, допуск docker.sock); строка
  «Трассировка» — ревизия v1.15 (S68) со ссылкой на ADR.
- `docs/security.md` §5 и `docs/adr/ADR-010…` §5 — допуски: docker.sock только у
  `alloy` (триггер — docker-socket-proxy) и сырые инфра-логи в сторе 14 дней
  (бэклог BL-093 на `log_min_error_statement=panic`).
- **Ревизия ADR-010 → v1.6** (рулинг canon-check S68; не ADR-014): состав плоскости
  + Loki/Alloy, Alloy — только log-shipper (не OTel Collector; при триггере коллектора
  он кандидат), обновить README ADR/arch-package «принято v1.6» и историю.
- C4 L2 / `docs/ARCHITECTURE.md` / `docs/arch-package.md` — добавить Loki/Alloy в
  перечень плоскости тем же коммитом (безусловно, не «если перечисляют»).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/integration/test_logs_observability.py -q   # passed (с инфрой) / skipped без инфры
grep -rn "без Loki" docs/observability.md | wc -l                   # 0
grep -n "ADR-014\|ревизия ADR-010" docs/adr/README.md docs/observability.md | wc -l   # ≥ 1
make check                                                          # exit 0
```

---

### Task 6: Живое подтверждение и закрытие фичи

1. Прогнать вопрос через дверь (см. `hw-06/README.md` «Как воспроизвести» — только
   читать, не менять артефакт) или `uv run python -m apps.cli`.
2. В Grafana Explore найти JSON-событие с `trace_id`, перейти по derived field в Jaeger
   и обратно из спана в логи.
3. Зафиксировать evidence и закрыть фичу: `make verify-feature F=feat-035`
   (перед этим `state: active` с первого дня работы — состояния не перескакивают).
4. `progress.md` — 4 секции; отчёт в этом файле; REVIEW-GATE по диапазону
   `BASE7..HEAD7` после зелёного `make check`.

**✅ Самопроверка:**

```bash
python -c "import json;d=json.load(open('feature_list.json'));f=[x for x in d['features'] if x['id']=='feat-035'][0];print(f['state'], bool(f['evidence']))"   # passing True
git log --oneline -1                                                # коммит закрытия
```

## Критерии приёмки

- [x] `make infra-obs-up` поднимает `loki` и `alloy`; Loki `/ready` = ready; порты Loki/Alloy наружу не публикуются
- [x] `make infra-obs-down` гасит `loki`/`alloy` (и не трогает postgres/neo4j/valkey)
- [x] В Grafana datasource `loki` отдаёт строки всех запущенных контейнеров проекта (≥ 10) с метками `project/service/container`; в метках нет `container_id`/`image`/`__meta_*`, набор меток — allowlist (`__name__`, `filename` — допустимы)
- [x] JSON-логи `agent-api`, `auth`, `frontend` разбираются по `level/event/trace_id`; `trace_id` открывает трейс в Jaeger, из спана Jaeger есть переход к логам
- [x] Дашборд `app-logs` в repo/provisioning: фильтры `project/service/level/search` и панели объёма/ошибок работают
- [x] Retention Loki 14 дней (compactor включён; удаление старых чанков реально включено)
- [x] `hw-06/**` не изменён: `git diff --name-only <base>..HEAD -- hw-06` → пусто
- [x] `docs/observability.md` (§2.2/§6/трассировка) и ADR обновлены в том же коммите, что и код; `docs/adr/README.md` синхронизирован
- [x] `make check` зелёный; фича закрыта через `make verify-feature F=feat-035` с evidence
- [x] Фичи закрыты или переданы: сессия-«закрывает» — все свои фичи в state=passing с evidence (`make verify-feature F=<id>` для каждой); сессия-«продолжает» — фича остаётся active с allowlist (`bash scripts/clean-state-check.sh . <id>`), продолжение зафиксировано в `progress.md`

## Ловушки

1. **Docker socket**: `/var/run/docker.sock:/var/run/docker.sock:ro` — Docker Desktop понимает; на Linux Engine Alloy должен иметь доступ к сокету (образ запускается root). Нет сокета/прав — Alloy падает на старте, а не «молча пусто» в Grafana.
2. **`| json` на не-JSON строках**: логи postgres/neo4j/valkey/envoy — plain text; не навешивать `| json` на общую панель. JSON-панель — только `agent-api|auth|frontend`, инфра — raw.
3. **Кардинальность меток**: `container_id`, `image`, `__meta_*` в stream-метки — взрыв индекса Loki. Только `project/service/container`; relabel через `relabel_rules`, а не «все метки discovery».
4. **Retention Loki 3.x**: без `limits_config.retention_period` + `compactor.retention_enabled: true` + `delete_request_store: filesystem` retention молча не работает (диск растёт).
5. **Derived fields/YAML**: в provisioning `url: '$${__value.raw}'` (двойной `$` — экранирование Grafana); `datasourceUid: jaeger` должен совпадать с uid Jaeger; Jaeger `tracesToLogsV2` — Grafana ≥ 10.3 (у нас 11.3 — ок).
6. **`infra-obs-down`**: цель перечисляет сервисы явно — без `loki alloy` в списке они останутся висеть (ревью S18 M7).
7. **Frontend-логи**: `configure_logging` снимает все root-handlers; вызывать до создания uvicorn-приложения, не после; `uvicorn.run(log_config=None)` уже стоит — не добавлять второй handler, иначе двойные строки.
8. **`make infra-obs-up --wait`**: сервис без healthcheck считается поднятым по running; для Loki healthcheck обязателен, иначе `--wait` вернётся раньше готовности. Тег Alloy без `wget` — healthcheck не делать.
9. **Пины образов**: только официальные теги с фиксированной версией (`grafana/loki`, `grafana/alloy`); `:latest` запрещён (правило 10 S00).
10. **verify-feature требует `state: active`**: активировать feat-035 в первый день сессии, а не перед закрытием (иначе `BLOCKED`); состояния не перескакивают.
11. **`hw-06` заморожен**: любые «попутные» правки README/логов артефакта запрещены (D-037); изменения только в `docs/` и `infra/`.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ 2026-12-06 — canon-check architect (violations, блокеров нет): контейнеры только в профиле observability/сети telemetry, Python-зависимости не добавляются, слои не затронуты; рулинг — ADR-010 → v1.6 (не ADR-014); правка `frontend_runtime.build()` после fail-closed проверок допустима (прецедент auth_runtime:79). Находки закрыты в плане до кода: scope + security.md/arch-package.md; допуски docker.sock и сырых инфра-логов зафиксированы владельцем 2026-12-06; джобы Prometheus loki/alloy; `WARNING` вместо `WARN`; allowlist меток; `keep` по `hw-text2sql-*`; тест через Grafana-proxy + unit-инварианты compose.
- REVIEW-GATE: ✅ 2026-12-06 — code-reviewer «With fixes» 0C/2I/3M на `42c0f7a..edf99a9` → fix-волна `ed627ad` (I1: skip-гейт полного стенда + синтетическая строка вместо прошлого прогона; I2: Loki без публикуемых портов в security §5; M1–M3) → scoped re-review «Yes» 0C/0I/3M на `edf99a9..ed627ad`; minors `e617489` (static-ассерты M3, точность меток observability, `OBSERVABILITY_LOGS` enforced-флаг).

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1.** Loki 3.3.2 (single-binary, tsdb/v13, retention 336h с compactor и
    `delete_request_store: filesystem`, analytics off) + Alloy 1.5.1 (discovery.docker,
    `keep` по `hw-text2sql-*`, метки `project/service/container`, `job=docker`,
    `forward_to` → `loki.write`) в профиле `observability`, сеть `telemetry`;
    порты наружу не публикуются; healthchecks Loki (`/ready`) и Alloy (bash
    `/dev/tcp`); `grafana.depends_on` += loki; джобы Prometheus `loki`/`alloy`;
    `make infra-obs-down` гасит `loki alloy`.
  - **Task 2.** Datasource `Loki` (`uid: loki`) + derived field `trace_id` →
    Jaeger; в Jaeger — `tracesToLogsV2` → Loki (`filterByTraceID`, ±5m).
  - **Task 3.** Дашборд `app-logs` («Logs — все поды», uid `app-logs`, 5 панелей:
    JSON-логи приложений, raw-логи инфры, объём, ERROR/WARNING, stat за час;
    переменные `project/service/level/search`).
  - **Task 4.** JSON-логи frontend: `configure_logging(resolve_log_format(...))` в
    `FrontendRuntime.build()` после fail-closed проверок (явный `console` уважается).
  - **Task 5.** Тесты: `test_logs_observability.py` (6, через Grafana-proxy: health,
    retention, allowlist меток, ≥10 сервисов, строки, разбор `level/event/trace_id`);
    `test_observability_compose.py` (9, инварианты границы и панелей);
    `test_frontend_logging.py` (2, JSON root-handler). Канон: ADR-010 **v1.6**,
    observability v1.15, security §5, arch-package v1.13, c4-l2 v2.8, ARCHITECTURE;
    BL-093 (PG-log-statement).
  - **Task 6.** Живой прогон через дверь: `outcome=done`, `trace_id=7e7f30f7…`;
    лог-строка с этим `trace_id` найдена в Loki, трейс — в Jaeger, `derivedFields`
    провижинится; панельные LogQL-запросы возвращают данные; `make infra-obs-down/up`
    проверены. `make check`: 1414 passed, 1 skipped; `make verify-feature F=feat-035` —
    после REVIEW-GATE (end-гейт блокирует закрытие фичи до ревью).
- Отклонения от плана:
  - Новый ADR-014 не заводился — рулинг canon-check: ревизия ADR-010 → v1.6
    (§5 уже относил Loki-триггер к ADR-010, «один ADR = одно решение»).
  - Healthcheck Alloy — не `wget`/`curl` (их нет в образе), а `bash /dev/tcp`;
    `loki.source.docker` потребовал обязательный `forward_to`.
  - Доступ к Loki в тестах — через Grafana-proxy (порт 3100 наружу не публикуется).
- Перенесено в другие сессии:
  - **BL-093** — `log_min_error_statement=panic`/drop-stage для postgres (допуск
    сырых инфра-логов зафиксирован, триггер — вынос стенда за localhost).
  - docker-socket-proxy — триггер пересмотра ADR-010 §5 (не задача).
  - Строка AGENTS.md «Observability: Jaeger/Prometheus/Grafana» устарела —
    правка AGENTS.md за владельцем.
