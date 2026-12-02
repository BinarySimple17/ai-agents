# S50 — `agent-api` v1: синхронный HTTP-вход (SSE) + ADR-012 (BL-047, этап 1)

Этап: V5 (ДЗ-06 «Контроль качества») · окно 05–08.12.2026 | Владелец: агент | Зависимости: S49 | Оценка: 2 | Статус: ✅ 2026-12-02
Фичи: feat-027 — agent-api v1: синхронный HTTP-вход (SSE); их dependencies уже в passing
Роль по фиче: закрывает feat-027 — финальная сессия, через make verify-feature

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент; куратор: пользователь. Предмет — первый долгоживущий процесс контура:
FastAPI `agent-api`, через который агент впервые доступен по HTTP и который станет хозяином
`/metrics` (D-040: источник метрик — целевой контур, не Streamlit-демо).

Решение топологии (владелец, 2026-12-02; D-045): V5 строит **синхронный** `agent-api` как
этап, а **очередь с воркерами (целевой контур N1, c4-l2) остаётся целевым решением**. Эта
сессия принимает **ADR-012** (резерв BL-028 «Топология развёртывания», сработавший триггер —
старт веб-контура): этап, швы миграции, триггеры перехода. Контракт ретрая после падения
воркера (BL-047 вопрос 8, BL-053) откладывается до этапа очереди — записать в ADR явно.

Что стоит к старту (сверка кода 2026-12-02, S48): `GraphRunner.run/resume` — **синхронные**
(`application/ports/graph_runner.py:28,40`); clarify-цикл CLI — `apps/cli.py:180-194`
(`container.answer_question.run(question, user_id=…, thread_id=…)`, `resume(answer, thread_id=…,
question=…)`); сборка — `composition/container.py:87` (`build_container`), выбор identity —
`container.py:195` (`DevTokenAuth(settings.dev_token_map)`, класс —
`infrastructure/persistence/dev_token_auth.py:21`); капы — `Settings` (`fsm_deadline_s=90`
`:141`, `fsm_max_llm_calls=8` `:137`, `fsm_recursion_limit=50` `:153`), TTL чекпоинта 600 s.
FastAPI/uvicorn в зависимостях нет (`pyproject.toml:6-16`), `[project.scripts]` нет. Контракты
слоёв — `pyproject.toml` `[tool.importlinter]`: `apps → composition`, apps не импортирует
`infrastructure`/`orchestration`/`config` напрямую. Канон: ADR-010 §4 (HTTP-сервер
долгоживущего процесса держит `/metrics`, `/livez`, `/readyz`), observability §2.3 и §5,
security §3, BL-047 (схема и пункты «Что обязательно сделать правильно»).

Границы скоупа: БЕЗ guardrails (S51); БЕЗ стека observability, спанов, дашбордов (S18 — здесь
только каркас OTel: MeterProvider + Prometheus-экспортёр на `/metrics`); БЕЗ страницы (S52);
БЕЗ auth-сервиса и JWT (S53 — identity через дев-токен); БЕЗ Envoy (S54 — порт API слушает
127.0.0.1); БЕЗ очереди и воркеров (этап B — за триггерами ADR-012).

### Правила для исполнителя

1. Ветка `feat-027-agent-api` от `milestone/v5`; merge — в `milestone/v5` напрямую (D-045); пуш — по команде владельца.
2. Слои: приложение и хендлеры — `src/apps/agent_api.py` (или пакет `src/apps/agent_api/`), импортируют только `composition` и сторонние библиотеки; вся сборка — `composition` (тот же контейнер + sink-трейсер, выдающий события в очередь SSE); бизнес-код env не читает — только `Settings`.
3. Топология этапа: `POST /ask` держит HTTP-ответ и стримит SSE; FSM выполняется в потоке запроса (`GraphRunner.run` синхронен — sync-генератор `StreamingResponse`, event loop не блокируется). **Один контейнер на процесс, один прогон одновременно** (canon-check R2): конкурентный запрос — `503` + `Retry-After` до заголовков; очередь и воркеры не строятся; настройку «число одновременных прогонов» не вводить.
4. Порядок в хендлере: verify identity ДО запуска графа (S05: rejected fail-closed без единого LLM-вызова) → слот прогона → прогон. Исходы FSM не мапятся в HTTP-ошибки: degrade/rejected — валидные исходы (200 + контракт); 401 — только identity; 503 — только занятость слота; непойманное исключение на границе API → контракт с исходом `fail` (catch-all, BL-047).
5. Контракт ответа — тот же билдер, что печатает CLI `--fsm` (BL-063, stdout-пин CLI): общий модуль `composition/answer_contract.py`, не копировать. «Байт-в-байт» не требуется (CLI печатает человеческие строки): один объект контракта + зелёный пин.
6. ADR-012 «Топология входа: V5 — синхронный `agent-api`; очередь — целевое решение по триггерам роста»: вариант этапа, швы миграции (GraphRunner/AnswerQuestion, AuthProvider, Tracer-синки — меняется только транспорт), триггеры (> 10 одновременных, HA-ретрай прогонов, изоляция ingress от прогонов), design-требования BL-047/BL-053 — приложением. Целевой контур N1 в c4-l2 **не снимается** — добавляется блок «V5 (построено)» между as-is и целью. ADR-002 не трогать (FSM-on-code топологически-агностичен). Отдельный раздел «local-first (D-020)» — вторая половина BL-028 («Что делать»: запись о local-first с пометкой неактуальных предпосылок ADR-007 — R-C1, R-S4): экономика облака (кап 2 ₽, резерв 0,6 ₽) локально инертна; решения владельца уже приняты (D-020, D-045).

## Предусловия

- [x] S49 закрыта: `grep -n "| S49 |" solution/sessions.md` → ✅ 2026-12-02 (файл — в `sessions/archive/`)
- [ ] `make check` зелёный (baseline репозитория)
- [ ] Фичи-зависимости полей «Фичи» уже в state=passing (сверка `feature_list.json`; незакрытая зависимость = сессия не начинается, а переупорядочивается)
- [ ] Инфра поднята: `make infra-up` → OK (интеграционные тесты API идут на живых PG/Valkey с моками LLM)
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: ADR-012 и указатели канона (до кода)

`docs/adr/ADR-012-…` по шаблону `docs/adr/ADR-TEMPLATE.md` (по правилу 6); реестр
`docs/adr/README.md` (резерв BL-028 → принят); `docs/arch-package.md` (состав и версия пакета);
`docs/diagrams/c4-l2-container.md` — блок «V5 (построено): синхронный agent-api» между as-is
MVP и целевым N1; `docs/ARCHITECTURE.md` (as-is/целевое: HTTP-контур V5 — этап, очередь — цель). Пометка в
`docs/adr/ADR-007-model-cascade.md` и `docs/RISKS.md` (R-C1, R-S4): предпосылки цен облака
неактуальны при local-first (D-020) — со ссылкой на ADR-012; решение каскада не меняется (bump —
только если изменится смысл, S36 E7).
BL-028 — закрытие (файл + строка реестра).

**✅ Самопроверка:**

```bash
grep -c "ADR-012" docs/adr/README.md docs/arch-package.md          # ≥ 1 в каждом
grep -c -i "local-first" docs/adr/ADR-012*.md                              # ≥ 1 (раздел local-first — вторая половина BL-028)
grep -c "local-first" docs/adr/ADR-007-model-cascade.md                    # ≥ 1 (пометка о неактуальных предпосылках)
grep -n "^## .*V5" docs/diagrams/c4-l2-container.md                # ≥ 1 (блок V5)
grep -n "закрыт" solution/backlog/BL-028-adr-topology-local-first.md   # ≥ 1
```

---

### Task 2: Зависимости и точка входа

`uv add fastapi uvicorn` (`uv.lock` обновляется — коммитить вместе: `uv sync --frozen` в
`init.sh` падает на рассинхроне). Точка входа — `python -m apps.agent_api`. Настройки
(`config/settings.py`, с комментарием «почему»): хост (127.0.0.1), порт, число одновременных
прогонов. `.env.example` — новые ключи. Каркас OTel: `infrastructure/observability/otel.py`
(MeterProvider + Prometheus MetricReader); инструменты агента заводит S18, здесь — минимум
процесса.

**✅ Самопроверка:**

```bash
uv sync --frozen                                   # OK
uv run --env-file .env python -m apps.agent_api & sleep 3; curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:<API_PORT>/livez   # 200
```

---

### Task 3: Каркас приложения и служебные маршруты

`create_app(…)` в `src/apps/agent_api.py`: `GET /livez` (процесс жив, без зависимостей),
`GET /readyz` (PG и Valkey доступны + версия сборки; observability §5: зависимости — только в
readiness, не в liveness), `GET /metrics` (тот же HTTP-сервер; текст exposition Prometheus).

**✅ Самопроверка:**

```bash
uv run ruff check src && uv run lint-imports       # чисто: apps → composition
curl -s http://127.0.0.1:<API_PORT>/metrics | head -n 3   # строки exposition Prometheus
```

---

### Task 4: `POST /ask` — SSE-прогон

Тело — pydantic-модель `{question}` (`maxLength` 8000 = `GUARD_MAX_INPUT_CHARS`; аудит/enforcement — S51).
`Authorization: Bearer <token>` → `AuthProvider.verify` → `user_id` → слот прогона → запуск.
Sync-генератор: `container.answer_question.run(…)` в отдельном потоке (очередь `queue.Queue`),
события sink-трейсера выдаются как SSE с фиксированным словарём (именованные константы):
`status` (прогресс узлов — `graph.node`), `clarify` (вопрос уточнения + `thread_id` + `trace_id`),
`result` (контракт ответа — общий билдер `composition/answer_contract.py`), `error`.
**`token` в v1 нет** (canon-check R1: потокового объяснения в FSM нет; добавление — совместимое
расширение). Прогон ограничен FSM-гвардом (`fsm_deadline_s`); заголовки SSE против буферизации
(`Cache-Control: no-cache`, `X-Accel-Buffering: no`) и heartbeat-комментарий с интервалом
`API_SSE_HEARTBEAT_S` из Settings.

**✅ Самопроверка:**

```bash
curl -N -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"question":"<вопрос>"}' http://127.0.0.1:<API_PORT>/ask   # SSE заканчивается событием result с контрактом ответа
```

---

### Task 5: clarify-пауза и resume

`POST /ask/{thread_id}/resume {answer}` → `container.answer_question.resume(answer, thread_id=…,
question=…)` (контракт `ports/graph_runner.py:40`). TTL чекпоинта 600 s: истёкший/неизвестный —
контракт со статусом `clarification` (синтез раннера, S08), не 404. Принадлежность (canon-check R3):
`user_id` из состояния чекпоинта (`LangGraphRunner.session_owner`), второго реестра нет; чужой
`thread_id` → `404` ДО открытия потока (не раскрывает существование, security §3); чужой заход —
trace-событие `session.owner_rejected` для оператора; сбой чтения на peek — идти в `resume`
(он мапит в `fail`), не 5xx.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/integration/test_agent_api.py -q -k "clarify or resume"   # passed: clarify → resume → result; resume чужим токеном → отказ без запуска графа
```

---

### Task 6: Тесты

`src/tests/unit/test_agent_api_unit.py`: 401 без единого LLM-вызова (счётчик мока), маппинг исходов,
catch-all → `fail`. `src/tests/integration/test_agent_api.py` (живые PG/Valkey, LLM — моки;
skip без инфры): happy, clarify → resume, deny, TTL. Живой шлюз — только в e2e/артефакте (S57).

**✅ Самопроверка:**

```bash
make infra-up && make infra-migrate && uv run pytest src/tests/unit/test_agent_api_unit.py src/tests/integration/test_agent_api.py -q   # passed
```

---

### Task 7: Канон — факт в том же коммите

ADR-010 → новая ревизия (источник `/metrics` — `agent-api`, D-040/D-045; v1.2 упоминала
Streamlit-демо), ADR-005 (production-вход: проверка подписи токена в `agent-api` через порт
`AuthProvider`; свой `auth`-сервис — S53), observability §2.3/§5 (факт), c4-l2 as-is,
`docs/PRODUCT.md` (вход), AGENTS.md — перечень `src/apps/` (harness-файл: точечно, по
согласованию с куратором). BL-047 — отметка «этап 1 исполнен».

**✅ Самопроверка:**

```bash
git grep -n -i "streamlit" -- docs/adr/ADR-010-observability-stack.md   # только историческая строка ревизий
grep -n "agent_api" AGENTS.md                                            # ≥ 1
```

## Критерии приёмки

- [ ] `POST /ask` с верным токеном возвращает SSE-поток, завершающийся контрактом ответа; контракт — один объект из общего модуля (`composition/answer_contract.py`), пин CLI (BL-063) зелёный
- [ ] Неавторизованный или поддельный токен → 401 без единого LLM-вызова (подтверждено тестом)
- [ ] Clarify-пауза закрывает поток событием `clarify`; resume тем же identity продолжает тот же прогон; истёкший/неизвестный TTL → `clarification`; чужой thread → 404 до запуска графа
- [ ] Второй одновременный прогон → 503 + Retry-After до заголовков потока
- [ ] Непойманное исключение на границе API даёт контракт `fail`, а не зависший поток
- [ ] `/livez`, `/readyz`, `/metrics` отвечают по observability §5; event loop не блокируется прогоном (`/livez` отвечает во время чужого прогона)
- [ ] ADR-012 принят; BL-028 закрыт; c4-l2 различает этап V5 и целевой N1
- [ ] `uv sync --frozen` проходит (lock закоммичен); `uv run lint-imports` чист
- [ ] `make verify-feature F=feat-027` PASS (state=passing, evidence записан); `make check` EXIT=0
- [ ] Фичи закрыты или переданы: сессия-«закрывает» — все свои фичи в state=passing с evidence (`make verify-feature F=<id>` для каждой); сессия-«продолжает» — фича остаётся active с allowlist (`bash scripts/clean-state-check.sh . <id>`), продолжение зафиксировано в `progress.md`

## Ловушки

1. **`GraphRunner.run` синхронен**: вызов прямо из `async def`-хендлера заблокирует event loop (`/livez` перестанет отвечать). Sync-генератор Starlette выполняется в threadpool — использовать его.
2. **Мост поток → SSE**: события трейсера приходят из потока прогона; очередь — `queue.Queue`, терминатор кладёт `finally` ПОТОКА прогона (не генератора), иначе поток клиента зависает при исключении, а слот утекает при disconnect до первого чанка (C1 ревью).
3. **Резидентный ₽-аккумулятор адаптера шлюза** один на провайдера (`openai_provider.py:134,:529`): в долгоживущем процессе нельзя делить один контейнер между параллельными прогонами — бюджеты смешаются. Решение canon-check R2: **один общий контейнер + один прогон одновременно** (второй — 503+Retry-After); `Container.close()` — в lifespan.
4. **Буферизация SSE** (uvicorn, позже Envoy): без `no-cache`/heartbeat длинный прогон рвётся по idle-таймауту.
5. **`uv add` меняет `uv.lock`**: незакоммиченный lock роняет `./init.sh` (`uv sync --frozen`).
6. **Контракт ответа**: копия сериализации из CLI разъедется с BL-063 — общий модуль + зелёный stdout-пин CLI.
7. **Заголовок identity от гейтвея — не identity** (BL-047: «голый `user_id` — не identity»): до Envoy — Bearer-токен; после S54 тот же JWT проверяет сам `agent-api`.
8. **Windows: `localhost` → IPv6-ловушка**: бинд `127.0.0.1`, в curl — `127.0.0.1`.
9. **verify-feature требует state=active**: активировать feat-027 в первый же день.
10. **Владение resume — по чекпоинту** (canon-check R3): не заводить in-process реестр; `session_owner` — read-only шов оркестрации, порт `GraphRunner` не меняется.
11. **Бюджет на resume** (canon-check R2): в долгоживущем процессе ₽-снапшот сбрасывается на новом прогоне — кап персистентности на resume вынесен в беклог; не маскировать.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision → R1–R6 приняты и внесены ДО кода (architect canon-check 2026-12-02): R1 `token` убран из v1; R2 один контейнер + один прогон (503/Retry-After), `Container.close()`; R3 владение resume по `user_id` чекпоинта (`session_owner`), чужой → 404; R4 швы apps/infrastructure/composition + `answer_contract.py`; R5 ADR-012 v1.1 + §3.5; R6 правки OpenAPI. Контракт: `docs/api/agent-api-v1.openapi.yaml` (валидирован openapi-spec-validator 3.1).
- REVIEW-GATE: ✅ Ready to merge: Yes — `code-reviewer` re-review fix-волны 2026-12-02, 0C/0I/10M, диапазон `ba0a30b..cf237d3`; C1/I1/I2 закрыты, регрессионные тесты на месте; Minor → BL-072 (P3, S51/S56); доковые формулировки о sync-генераторе исправлены отдельным док-коммитом `5fab4bd` (поведение не менялось).

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1** — ADR-012 v1.1 (топология входа + local-first; R1–R6 внесены), реестр ADR/arch-package v1.11, c4-l2 v2.1 (блок V5), ARCHITECTURE as-is/целевое, ADR-005 v1.7/ADR-007 §4.3/ADR-010 v1.3, RISKS R-C1/R-S4, PRODUCT, BL-028 закрыт, BL-047 этап 1 отмечен.
  - **Task 2** — `uv add fastapi uvicorn opentelemetry-sdk opentelemetry-exporter-prometheus` (lock закоммичен); Settings: `API_HOST/API_PORT/API_SSE_HEARTBEAT_S/API_RUN_RETRY_AFTER_S`; OTel-каркас `infrastructure/observability/otel.py`.
  - **Task 3** — `create_app`: `/livez` (без зависимостей), `/readyz` (PG+Valkey ping), `/metrics` (тот же сервер, exposition).
  - **Task 4** — `POST /ask`: verify → слот → SSE (status по `graph.node`, clarify, result; catch-all → result fail); sync-генератор + поток прогона, heartbeat, `Cache-Control`/`X-Accel-Buffering`; контракт `docs/api/agent-api-v1.openapi.yaml` (OpenAPI 3.1, валидирован).
  - **Task 5** — `POST /ask/{thread_id}/resume`: владение по `user_id` чекпоинта (`LangGraphRunner.session_owner`), чужой → 404 до потока, истёкший/неизвестный → `clarification`.
  - **Task 6** — 17 unit (`test_agent_api_unit.py`: 401 без LLM, контракт, busy 503, catch-all, readyz, 422 без эха, CLI-пин BL-063, C1-слот без чтения SSE, heartbeat, error-кадр) + 5 integration (`test_agent_api.py`: живые PG/Valkey, clarify→resume→done, чужой 404, TTL, health/metrics).
  - **Task 7** — канон синхронизирован (ADR-005/007/010, observability §2.3/§2.4/§5, c4-l2, ARCHITECTURE, PRODUCT, AGENTS `src/apps/`).
  - **Fix-волна ревью (`cf237d3`)** — C1: слот прогона принадлежит потоку, стартующему в хендлере (release в `finally` — не зависит от чтения SSE), регрессионный тест без чтения тела; I1: терминальный кадр не собрался → контрактный `error`; I2: `api.boundary_fail` (класс ошибки + thread_id, без message/PII) в tracer + лог; миноры: `OpenAIProvider.close()` только своих клиентов + `Container.close()`, heartbeat-тест, OpenAPI (404 — только чужой thread, `Retry-After` убран с 200 resume, 500 `InternalError`, nullable `trace_id` в `clarify`), двойной close в integration, строки observability §2.4. Re-review: **Yes 0C/0I/10M** (`ba0a30b..cf237d3`); Minor → BL-072.
  - **Layer 3** — живой процесс на 127.0.0.1:8000: `/livez` 200, `/readyz` 200 (PG+Valkey ok), `/metrics` `agent_api_info`, 401 без токена; `POST /ask` с реальным LM Studio: 10 `status` → `result outcome=done` (SQL + «В базе всего 1000 заказов.», cost 0).
  - **Метрики**: `./init.sh` EXIT=0 — 1035 passed; `uv run lint-imports` 10/10; OpenAPI-валидатор 3.1 OK; unit+integration agent-api 22 passed.
- Отклонения от плана:
  - `token`-событие убрано из контракта v1 (canon-check R1): потокового объяснения в FSM нет; BL-071.
  - Вместо «контейнер на запрос + семафор N» — один общий контейнер + один прогон одновременно, 503+Retry-After (R2); добавлен `Container.close()` в lifespan; BL-070 (₽-кап на resume).
  - Владение resume — по чекпоинту, in-process реестра нет (R3); чужой → 404 (не 403), чтобы не раскрывать существование.
  - Unit-тест переименован в `test_agent_api_unit.py` (уникальный basename: pytest-коллизия с integration-файлом).
- Перенесено в другие сессии:
  - BL-070 — персистентность ₽-капа на resume (этап B/agent-api v2).
  - BL-071 — потоковое объяснение `token` (переделка ADR-008 слой 2; S52/S18/выпускная).
