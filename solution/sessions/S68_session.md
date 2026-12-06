# S68 — Наблюдаемость: Loki + Alloy и дашборд логов всех контейнеров

Этап: V6 (выпускная, ветка `milestone/mvp`) | Владелец: агент | Зависимости: S67 (последняя закрытая); feat-018, feat-029 — passing | Оценка: 1 | Статус: [ ] не начата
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
   `docs/observability.md`, `docs/adr/**`, `docs/ARCHITECTURE.md`/`docs/diagrams/**`
   (если перечисляют контейнеры), `progress.md`, `feature_list.json`, `solution/**`.
3. Loki и Alloy — только в профиле `observability`; порты наружу не публикуются
   (Grafana — как сейчас, `127.0.0.1:3000`). Образы официальные, с точными пинами
   (правило 10 S00); секреты — только `.env`.
4. Метки Loki — только `project`, `service`, `container` (низкая кардинальность);
   `container_id`/`image`/`__meta_*` в stream-метки не попадают. Содержимое логов
   не индексируется — только фильтры.
5. ARCH-GATE обязателен до первого код-коммита: новый контейнер/зависимость —
   canon-check архитектора; решение по ADR (новый ADR-014 «Логи: Loki + Alloy» либо
   ревизия ADR-010) фиксируется в строке гейта и в `docs/adr/README.md`.

## Предусловия

- [ ] S67 закрыта: `grep -c '^| S67 |.*✅ 2026-12-05' solution/sessions.md` → `1`
- [ ] `make check` зелёный (baseline репозитория)
- [ ] Фичи-зависимости `feat-018`, `feat-029` в state=passing:
  `python -c "import json;d=json.load(open('feature_list.json'));print([f['state'] for f in d['features'] if f['id'] in ('feat-018','feat-029')])"` → `['passing', 'passing']`
- [ ] Docker доступен и стенд поднят: `docker ps --format '{{.Names}}' | wc -l` → `≥ 10` (gateway + observability профили)
- [ ] `hw-06/` не изменяется: `git status --short -- hw-06` → пусто
- [ ] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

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
  `loki.source.docker` (`targets` = discovery, `relabel_rules` = discovery.relabel.rules),
  `loki.write` → `http://loki:3100/loki/api/v1/push`.
- `docker-compose.yml` — сервисы `loki` и `alloy`, `profiles: ["observability"]`,
  `networks: [telemetry]`; тома `lokidata:/loki` и `alloydata:/var/lib/alloy/data`;
  Alloy монтирует `/var/run/docker.sock:/var/run/docker.sock:ro`; healthcheck Loki
  (`wget -qO- http://127.0.0.1:3100/ready`); healthcheck Alloy — только если утилита
  есть в образе, иначе без healthcheck (`--wait` считает running достаточным);
  `grafana.depends_on` += `loki: service_healthy`.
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
  multi + All), `level` (custom: `.*|INFO|WARN|ERROR`, All), `search` (textbox);
- панели:
  1. logs «Приложения (JSON)» — `{project=~"$project", service=~"agent-api|auth|frontend"} | json | level=~"$level" |~ "$search"`;
  2. logs «Инфраструктура (raw)» — `{project=~"$project", service=~"$service", service!~"agent-api|auth|frontend"} |~ "$search"`;
  3. timeseries «Объём по сервисам» — `sum by (service) (rate({project=~"$project", service=~"$service"}[$__interval]))`;
  4. timeseries «ERROR/WARN по сервисам» — `sum by (service) (count_over_time({project=~"$project", service=~"$service"} | json | level=~"WARN|ERROR" [$__interval]))`;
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
  `src/tests/integration/test_observability.py`: модуль-фикстура скипает без Loki
  (порт 3100 наружу не публикуется — доступность проверять через `docker compose exec`
  или `docker compose ps`; решение зафиксировать в сессии). Проверки: Loki `/ready`;
  в streams есть метки `project/service/container` для запущенных контейнеров; query_range
  возвращает строки; JSON-строка `agent-api` разбирается в `level/event/trace_id`.
- `docs/observability.md` §2.2 — «Loki сознательно не ставится» → построенное описание
  (Loki+Alloy, метки, retention, дашборд, корреляция); §6 — строка «логи в stdout JSON,
  без Loki» заменяется на честный остаток (single-binary без HA/auth, нет log-based
  алертов, multiline-разбор при необходимости); строка «Трассировка» — ревизия
  v1.15 (S68) со ссылкой на ADR.
- ADR по вердикту ARCH-GATE: новый `docs/adr/ADR-014-*.md` либо ревизия ADR-010 §5
  (триггер «появляется Loki → trace-to-logs» уже записан) + строка в `docs/adr/README.md`.
- C4 L2 / `docs/ARCHITECTURE.md` — если перечисляют контейнеры плоскости, добавить
  Loki/Alloy в том же коммите.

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

- [ ] `make infra-obs-up` поднимает `loki` и `alloy`; Loki `/ready` = ready; порты Loki/Alloy наружу не публикуются
- [ ] `make infra-obs-down` гасит `loki`/`alloy` (и не трогает postgres/neo4j/valkey)
- [ ] В Grafana datasource `loki` отдаёт строки всех запущенных контейнеров проекта (≥ 10) с метками `project/service/container`; в метках нет `container_id`/`image`/`__meta_*`
- [ ] JSON-логи `agent-api`, `auth`, `frontend` разбираются по `level/event/trace_id`; `trace_id` открывает трейс в Jaeger, из спана Jaeger есть переход к логам
- [ ] Дашборд `app-logs` в repo/provisioning: фильтры `project/service/level/search` и панели объёма/ошибок работают
- [ ] Retention Loki 14 дней (compactor включён; удаление старых чанков реально включено)
- [ ] `hw-06/**` не изменён: `git diff --name-only <base>..HEAD -- hw-06` → пусто
- [ ] `docs/observability.md` (§2.2/§6/трассировка) и ADR обновлены в том же коммите, что и код; `docs/adr/README.md` синхронизирован
- [ ] `make check` зелёный; фича закрыта через `make verify-feature F=feat-035` с evidence
- [ ] Фичи закрыты или переданы: сессия-«закрывает» — все свои фичи в state=passing с evidence (`make verify-feature F=<id>` для каждой); сессия-«продолжает» — фича остаётся active с allowlist (`bash scripts/clean-state-check.sh . <id>`), продолжение зафиксировано в `progress.md`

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

- ARCH-GATE: — (сессия не начата; canon-check architect + решение по ADR при старте)
- REVIEW-GATE: — (сессия не начата; code-reviewer после зелёного make check при закрытии)

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - — (сессия не начата)
- Отклонения от плана:
  - — (сессия не начата)
- Перенесено в другие сессии:
  - — (сессия не начата)
