# S49 — Писатель трейса в БД: `query_trace` + `agent_audit` (BL-021)

Этап: V5 (ДЗ-06 «Контроль качества») · окно 03–05.12.2026 | Владелец: агент | Зависимости: S36, S48 | Оценка: 1.5 | Статус: ✅ 2026-12-02
Фичи: feat-026 — Писатель трейса в БД: query_trace + agent_audit; их dependencies уже в passing
Роль по фиче: закрывает feat-026 — финальная сессия, через make verify-feature

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент; куратор: пользователь. Предмет — FR-11 (P0): трейс каждого прогона
попадает в БД. Это первая сессия батча ДЗ-06 (план и решения — S48, D-045): на ней едут
observability (S18: `node_timings` — источник метрик по узлам) и eval-сет (S55: «по логам,
а не по ожиданиям» — рекомендация №7 аудита 2026-11-23).

Что стоит к старту (сверка кода 2026-12-02, S48): FR-11 обеспечивают только JSONL- и
консольный трейсеры — в `src/text_to_sql_agent` и `src/apps` нет ни одного обращения на
запись к `query_trace`/`agent_audit`; `Settings.agent_trace_dsn` (`config/settings.py:179`)
обязателен и нигде не читается; представлений `v_metrics_*` в миграциях нет. Таблица готова:
`query_trace` — миграция `20261118_0001_schema_v15.py:188-201` (`ttft_ms`, `node_timings
jsonb`, append-only триггер `:229-236`), INSERT-only роль `agent_trace` —
`20261118_0002_roles_hardening.py:90-91`; единственный INSERT в репо — тест
`src/tests/integration/test_infra_schema.py:303` (прецедент DSN/роль). Контракты: колонки —
`docs/diagrams/er-data-model.md` (блок QUERY_TRACE, :117-141) и observability §2.1.
Опоры кода: порт `Tracer.record(Trace)` (`application/ports/tracer.py:104`), `Trace = {event,
payload}` (`domain/entities.py:10`), константы событий `tracer.py:16-95`, адаптеры
`infrastructure/observability/{jsonl,console,composite}_tracer.py` (TeeTracer), `cost_rub` в
payload `llm.complete` (`infrastructure/llm/openai_provider.py:443,578`), usage — `LLMResponse`
(`ports/llm_provider.py:54`), `trace_id` — `RunContext` (`domain/entities.py:61`), сборка —
`composition/container.py:120-122`.

Границы скоупа: БЕЗ OTel, спанов, метрик и стека (S18 — здесь только события с числами);
БЕЗ eval-сета и отчётов (S55); БЕЗ изменений маршрута FSM и терминальных исходов
(`state-agent.md` v1.9); БЕЗ веб-входа (S50).

### Правила для исполнителя

1. Ветка `feat-026-trace-writer` от `milestone/v5`; merge — в `milestone/v5` напрямую
   (D-045). Ветка вехи отпочкована от `inter/hw05-hw06` после merge S36 (AGENT-OPERATIONS:13);
   пуш — по команде владельца.
2. Писатель — второй sink порта `Tracer` рядом с `JsonlTracer` (`infrastructure/observability/`),
   включается в TeeTracer только в `composition` (единственное место сборки). `domain` и
   `application/services` не меняются, кроме одной точки: адаптер `LLMProvider` дополняет
   события `llm.*` числами — «единственная точка записи — адаптер LLMProvider» (observability §2.1).
   PII-поля строки (`question`, `sql`, `assumptions`, `join_plan`, `retry_count`) в поток `Tracer` не
   добавлять (observability §2.2: тексты — только в `query_trace`; события несут счётчики —
   `clarify_node.py:131`, `generate_sql_node.py:135-144`) — их даёт второй канал, задача 2.
3. Запись — только под ролью `agent_trace` (INSERT-only), DSN — `Settings.agent_trace_dsn`;
   новое DDL — только миграцией Alembic; права `agent_ro`/`agent_planner` не расширять
   (AGENTS.md Constraints). Пользовательский SQL — по-прежнему только `agent_ro`.
4. Одна строка на прогон, на терминальном исходе; clarify-пауза строку не пишет — пишет
   завершение (resume того же прогона либо `clarification` по TTL, S08).
5. Fail-open: недоступность БД трейса не ломает прогон — событие `trace_write_failed` в
   JSONL/консоль, ответ пользователю не теряется (security.md:136: «потеря трейса допустима,
   потеря ответа пользователю — нет»). До кода подтвердить ruling'ом ARCH-GATE — BL-021 оставлял
   выбор «fail-open или fail-closed» за стартом сессии.

## Предусловия

- [ ] S48 закрыта: `grep -n "| S48 |" solution/sessions.md` → ✅ (✅ + дата; файл — в `sessions/archive/`)
- [ ] Ветка вехи готова: `git branch --list milestone/v5` непусто; `git merge-base --is-ancestor d63f17b milestone/v5` → exit 0 (S36 влита в `inter/hw05-hw06` до отпочкования)
- [ ] `make check` зелёный (baseline репозитория)
- [ ] Фичи-зависимости полей «Фичи» уже в state=passing (сверка `feature_list.json`; незакрытая зависимость = сессия не начинается, а переупорядочивается)
- [ ] Инфра поднята и миграции применены: `make infra-up && make infra-migrate` → OK (БД-тесты писателя без инфры скипируются — для закрытия нужна живая БД)
- [ ] DSN роли трейса задан: `grep -n "^AGENT_TRACE_DSN=" .env` → строка есть (значение — только в `.env`, в git не попадает)
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: События `llm.*` — только отсутствующие числа (точка записи адаптера шлюза)

В `infrastructure/llm/openai_provider.py` в точках событий `llm.complete`/`llm.retry`/`llm.timeout`
(`:434-448`, `:569-581`, `:270-273`, `:381` и соседние) дополнить payload только тем, чего нет:
`timeout` (лимит) у события таймаута (сейчас `role`, `elapsed_ms`) и честный `ttft_ms=None` у
буферизованного вызова (ключа нет — `:569-581`; latency вместо TTFT не подставлять). `role`,
`model`, `latency_ms`, `tokens_in/out`, `cost_rub`, `budget_used_rub`, `ttft_ms` стрима в payload уже
есть (`:434-448`). `node` и `attempt` адаптер не знает (порт — `complete(role, messages…)`,
`ports/llm_provider.py:124`) и не узнает: `application/services` не правится — их восстанавливает
писатель (задача 2) корреляцией по событию `graph.node` (`ports/tracer.py:25`,
`orchestration/graph.py:110`): текущий узел на момент `llm.*`; `attempt` — порядковый номер
`llm.*` внутри узла. Новые ключи payload — именованные константы в `application/ports/tracer.py`
(литерал в двух местах разъедется при правке).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_llm_trace_events.py -q   # passed: у llm.timeout есть timeout; ttft_ms = None у буферизованного вызова
uv run pytest src/tests/unit/test_pg_trace_writer.py -q -k node   # passed: node и attempt восстановлены по graph.node, без правки сервисов
git grep -n "ttft_ms" -- src/text_to_sql_agent | wc -l      # ≥ 2 (константа + точка записи)
```

---

### Task 2: `PgTraceWriter` — sink порта `Tracer` плюс канал PII-полей

`infrastructure/observability/pg_trace_writer.py`. Числа и статус — из событий `Tracer` (`graph.*`,
`llm.*`, стоимость, флаги `truncated`/`approximate`/`incomplete`, `node_timings[]`). PII-поля
строки (`question` NOT NULL, `sql`, `assumptions`, `join_plan` по `edge_id`, `graph_version`,
`retry_count` — миграция 0001:188-203) в потоке событий отсутствуют по дизайну (правило 2), поэтому
писатель — не чистый sink: нужен второй канал — снимок входного и терминального state. Кандидат
(ruling ARCH-GATE до кода): composition-обёртка над `GraphRunner` (прецедент —
`composition/graph_sync_runner.py:31`) передаёт писателю state на выходе `run`/`resume` — ноль
правок `domain`, `application/services` и `orchestration`, тексты не попадают в JSONL/консоль
(observability §2.2). На терминальном исходе — один INSERT под `agent_trace` (соединение на запись,
без пула: CLI короткоживущий). `trace_id` — идентификатор прогона из `RunContext`. Маппинг типов на
границе писателя: `Decimal` → тип колонки, JSON — с явным `default` (BL-059 — прецедент
не-сериализуемого Decimal в `interpret`). Собран в `composition/container.py:120-122` за флагом
Settings. Активировать feat-026 в первый же день (`state: active`).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_pg_trace_writer.py -q   # passed: маппинг state → строка для всех терминальных статусов; недоступная БД → прогон не падает, событие trace_write_failed
```

---

### Task 3: `agent_audit` — события безопасности

Строка в `agent_audit` (поля S8 — er-data-model.md, блок AGENT_AUDIT; «пишется вне state
агента») на прогон с отказом по правам или валидатору: статус `degrade`/`rejected` + класс
причины (deny по ACL, validator deny, инъекция, guardrail), `user_id`, вопрос, SQL, `edge_id`,
`graph_version`, стоимость, уровни моделей. Текст вопроса и SQL живут только в `query_trace`
и аудите (observability §2.2). Пишет та же роль `agent_trace` — грант и append-only
даёт миграция задачи 4. Если маскирования PII в коде нет — в этой сессии не
изобретать: зафиксировать разрыв файлом в `solution/backlog/` (BL-NN) с ссылкой на security §5.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_pg_trace_writer.py -q -k audit   # passed
```

---

### Task 4: Миграция 0013 — права на аудит и аналитические представления

Права записи аудита: у `agent_trace` сегодня грант только на `query_trace`
(`20261118_0002_roles_hardening.py:90-91`); на `agent_audit` грантов нет ни в одной миграции
(security §2.2 — deny-by-default: нет гранта — нет записи). В 0013: `GRANT INSERT ON agent_audit TO
agent_trace` и страховка append-only — триггер по образцу `query_trace`
(`20261118_0001_schema_v15.py:229-236`; ER `er-data-model.md` требует append-only для аудита).
Представления `v_metrics_daily`, `v_metrics_per_node` над `query_trace` (observability §2.3:
«SQL-представления не выброшены — аналитический слой»): success rate, p95 latency, стоимость по
дням и узлам.
Кто читает представления — ruling ARCH-GATE (кандидат: read-only аналитическая роль на хосте;
`agent_ro`/`agent_planner` не читают). Ruling зафиксирован: отдельная роль `agent_analytics`
(LOGIN, пароль из `.env` по образцу 0002) получает `GRANT SELECT` **только на
`v_metrics_daily`/`v_metrics_per_node`**; SELECT на `query_trace` и прочие таблицы не
выдаётся (views — owner-rights, PII базовой таблицы не читаемы). ER-модель — в том же
коммите, что миграция (AGENTS.md Escalation), версия `arch-package.md` — синхронно.
Номер миграции — следующий свободный по факту.

**✅ Самопроверка:**

```bash
uv run --env-file .env alembic current            # head — новая ревизия с представлениями
grep -n "v_metrics" docs/diagrams/er-data-model.md   # ≥ 1
ls -t src/migrations/versions/*.py | head -n 1 | xargs grep -c -i "agent_audit"   # ≥ 2 (грант INSERT + триггер append-only) в новой миграции
```

---

### Task 5: Интеграционные тесты на живой БД

`src/tests/integration/test_query_trace_writer.py` (skip без инфры — конвенция `src/tests/conftest.py`;
прецедент прогонов на заглушках LLM — `test_clarify_resume.py`, `test_retry_cycle.py`):
(а) прогон FSM → ровно одна строка `query_trace`, статус совпадает с контрактом ответа,
`node_timings` — по событию на каждый LLM-вызов; (б) append-only физически: UPDATE/DELETE под
`agent_trace` на `query_trace` и `agent_audit` → ошибка (грант/триггер); (в) `agent_ro` не может
INSERT в `query_trace`;
(г) clarify-пауза → resume → строка одна; (д) fail-open: недоступный DSN трейса → прогон
завершается контрактом.

**✅ Самопроверка:**

```bash
make infra-up && make infra-migrate && uv run pytest src/tests/integration/test_query_trace_writer.py -q   # passed, скипов нет
```

---

### Task 6: Канон — факт в том же коммите

`docs/observability.md` §2.1 (писатель построен), `docs/ARCHITECTURE.md` (as-is: «запись таблицы
`query_trace` — не построено» → построено), `docs/security.md` §2.2 (только факт писателя,
гранта на `query_trace` и `agent_audit`), `docs/RISKS.md` R-P1 (митигация «trace копится с первого дня» — выполняется),
`docs/quality-document.md` (модуль). BL-021 — закрытие: файл + строка реестра
`solution/backlog/README.md`.

**✅ Самопроверка:**

```bash
git grep -n "query_trace" -- docs/ARCHITECTURE.md | grep -c "не построено"   # 0
grep -n "закрыт" solution/backlog/archive/BL-021-trace-writer.md            # ≥ 1
```

## Критерии приёмки

- [x] Любой терминальный исход прогона CLI даёт ровно одну строку `query_trace`; статус строки совпадает со статусом контракта ответа (`test_query_trace_writer.py::TestTerminalRun`; done→ok)
- [x] `node_timings` — по событию на каждый LLM-вызов с латентностью, токенами и стоимостью; `ttft_ms` измерен для стрим-вызова и `NULL` для буферизованного (`test_llm_trace_events.py`, `test_pg_trace_writer.py`)
- [x] Отказ по правам или валидатору даёт строку `agent_audit` (роль `agent_trace`; грант и append-only — миграция 0013; `TestAuditRow`)
- [x] Роль `agent_trace`: только INSERT на `query_trace` и `agent_audit` — подтверждено тестом на живой БД; права агентных ролей не расширены (`TestAppendOnly`)
- [x] Fail-open подтверждён тестом; ruling записан в строке ARCH-GATE (`TestFailOpen`)
- [x] Миграция с представлениями `v_metrics_*` применена; ER-модель и пакет синхронны (`alembic current` = s49_0013, живая проверка грантов)
- [x] `make verify-feature F=feat-026` PASS (state=passing, evidence записан); `make check` EXIT=0 (1012 passed)
- [x] Фичи закрыты или переданы: сессия-«закрывает» — feat-026 в state=passing с evidence (`make verify-feature F=feat-026` PASS, 7 integration)

## Ловушки

1. **`trace_id` в ER — uuid PK, в коде — строка** (`RunContext.trace_id`, `domain/entities.py:61`): приводить на границе писателя, тип в state не менять.
2. **Резидентный ₽-аккумулятор адаптера шлюза** сбрасывается на старте каждого прогона (`openai_provider.py:134,:529`; `answer_question.py:93`): итоговую стоимость брать из терминального state (`budget_used.rub` — `degrade_node.py:115`, `interpret_result_node.py:92`), не из аккумулятора.
3. **`retry_count` — из state** (счётчики M1), не пересчитывать из числа событий `llm.complete`.
4. **Decimal в payload** валит `json.dumps` (BL-059 — прецедент в `interpret_result`): явный маппинг типов + тест.
5. **Append-only триггер** (`0001:229-236`) укусит при попытке дописать строку после resume — писать один раз, на терминальном исходе.
6. **RLS не про `query_trace`** (служебная таблица агента, не бизнес-данные): роль `agent_trace` получает только CONNECT + INSERT; никаких «удобных» грантов агентным ролям.
7. **DSN в `.env` — только 127.0.0.1** (IPv6-ловушка Windows); смена пароля роли — синхронно с DSN.
8. **verify-feature требует state=active**: забытая активация feat-026 → `BLOCKED` на закрытии (состояния не перескакивают).

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ compliant (canon-check architect, 2026-12-02) — fail-open = канон security.md §2.2 («потеря строки трейса допустима, потеря ответа — нет»), не новое решение; PII-канал через composition-обёртку = прецедент `composition/graph_sync_runner.py` + observability §2.1/§2.2 (тексты только в `query_trace`); views читает отдельная role `agent_analytics` с SELECT только на views (warning закрыт в Task 4 — SELECT на `query_trace` не выдаётся); 0013 (грант+триггер) и обогащение `llm.*` — по security §2.2 / observability §2.1. Новый ADR не нужен.
- REVIEW-GATE: ✅ Ready to merge: Yes (scoped re-review architect-агента code-reviewer) — 0C/4I/4M в ревью-1 (`9a881a1..59feba3`) → fix-волна `9a5244b` (fail-open построения строки, TTL-корреляция trace_id, интеграционный audit, BL-069, minors) + `6dc1aea` (терминал без trace_id не пишется) → re-review подтвердил все закрытия и дельту, новых находок нет; диапазон `9a881a1..6dc1aea`

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Task 1: `llm.timeout` несёт `timeout_s` (оба пути: backoff и стрим); буферизованный
    `complete()` — честный `ttft_ms=None`, стрим — измеренный TTFT; ключи payload —
    константы порта (`PAYLOAD_*`). Коммит `8fd6324`.
  - Task 2: `PgTraceWriter` (sink `Tracer` + канал PII-полей снимком state) и
    composition-обёртка `TraceWriterRunner` (внешняя к `GraphSyncRunner` — строка пишется
    и на fail синка); TeeTracer только в `composition`; Settings `trace_db_enabled`;
    fail-open с `trace_write_failed` и `connect_timeout=2s`. Коммит `8fd6324`.
  - Task 3: `agent_audit` на отказ (deny ACL, validator hallucination, identity rejected;
    дедуп событие+state; `edge_ids`/`graph_version`/`row_count`/`cost_rub`/`model_levels`).
    Коммит `8fd6324`.
  - Task 4: миграция `s49_0013_trace_audit_views` — `GRANT INSERT ON agent_audit TO
    agent_trace` + append-only триггер; views `v_metrics_daily`/`v_metrics_per_node`;
    новая роль `agent_analytics` (SELECT только на views). Живая проверка: analytics
    читает views, `query_trace` — permission denied; agent_trace INSERT в audit ок,
    UPDATE/DELETE — запрещены. Коммит `b202c93`.
  - Task 5: `test_query_trace_writer.py` — 6 integration (одна строка + status/node_timings;
    append-only; agent_ro без INSERT; clarify-пауза без строки → resume одна; fail-open
    JSONL; analytics-only views) — passed на живой инфре. Коммит `8fd6324`.
  - Task 6: канон — observability §2.1–2.3 (as-is), ARCHITECTURE, security §2.2, RISKS R-P1,
    quality-document, er-data-model (views/роль), arch-package v1.10; BL-021 закрыт → archive.
    Коммит `59feba3`. `make check` EXIT=0 — 1009 passed.
- Отклонения от плана:
  - Добавлен `connect_timeout=2s` у соединения писателя: libpq на Windows без лимита ждёт
    ~130 с на недоступный хост — fail-open иначе задерживал бы ответ пользователю
    (найдено интеграционным тестом (д): 130 с вместо 2 с).
  - `agent_audit` пишется той же транзакцией, что `query_trace` (одно соединение на прогон,
    как в плане): сбой аудита теряет и строку трейса — взято осознанно ради простоты;
    обе таблицы под одной ролью/одним DSN.
  - Роль `agent_analytics` — новая (LOGIN, пароль из `.env` по прецеденту 0002): это
    конкретизация ruling'а «отдельная read-only аналитическая роль».
  - Интеграционный скриптовый генератор выдаёт SQL без канонизации — строка `sql`
    сверяется по факту исполненного текста (`LIMIT 1000`, регистр), не по исходному.
  - Ревью: `code-reviewer` 0C/4I/4M (`9a881a1..59feba3`) → fix-волна `9a5244b` + `6dc1aea`
    (fail-open построения строки и reset буфера, TTL-корреляция trace_id/user_id с
    «исходный id или нет строки», интеграционный путь `agent_audit` через реальную
    роль/грант, `trace_db_enabled=False` в чужих тестах, BL-069 PII, PAYLOAD_NODE,
    statement_timeout, cleanup по question) → scoped re-review «Ready to merge: Yes»,
    новых находок нет. `make check` 1012 passed; `make verify-feature F=feat-026` PASS.
  - Перенесено в другие сессии:
  - S50 (agent-api): писатель — один экземпляр на активный прогон процесса; для
    многопоточного HTTP нужен экземпляр/контекст на прогон (зафиксировано docstring;
    ADR-012 — S50).
  - S55 (eval-сет): потребитель `query_trace`/`v_metrics_*` разблокирован (BL-021 закрыт);
    читающая роль для отчёта — по условиям файла S55.
