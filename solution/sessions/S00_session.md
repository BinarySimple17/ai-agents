# S00 — Канон проекта: единый стек, порты, контракты стыка, запреты, процесс

Этап: Канон | Владелец: общий | Зависимости: — | Оценка: 0.5 | Статус: [x] канон заполнен (harness-сессия, 2026-11-15); ревизия 2026-11-18 — синхронизация с ревью-03 (S20): 15 узлов FSM, политика M1, recursion_limit, interrupt()/checkpointer, graph_version, FastAPI/arq (N1 — целевой контур); ревизия 2026-11-18 (D-020) — LLM-шлюз: локальный LM Studio по умолчанию (пустой LLM_BASE_URL), облако routerai.ru — опция; ревизия 2026-12-02 (S36, факт-синхронизация): порт `EdgeProposalStore` в таблице портов, правило 6 согласовано с контрактами слоёв, место валидатора (`application/services/validate_sql_service.py`, `infrastructure/guardrails` — `InputGuard`/`UserRateLimiter`, S51), «ДЗ-06 (S17+)» → S18; ревизия 2026-12-02 (S51 follow-up): `infrastructure/guardrails` — не заготовка (I1/I2 + rate limit)

> **Этот файл — источник истины при любом конфликте.** Приоритет источников:
> 1. S00 (этот файл) → 2. `docs/adr/` → 3. рабочие сессии `solution/sessions/` → 4. свёртки `docs/`.
> Живые прикладные требования — [docs/prd.md](../../docs/prd.md); историческая полная
> спецификация — `.docs/hw-01/README.md` (вне гита, READ ONLY — D-011); `hw-01/README.md` —
> решение ДЗ-1 (ужатый артефакт сдачи). Конвенция: папки `hw-NN/` — решения ДЗ NN.
> Изменение любого пункта канона = правка этого файла + согласование владельцев в том же PR; суть изменения — в отчёте сессии.
> Противоречие канона с документом или кодом — через журнал `solution/FIXES.md`, не тихая правка.

## ⚠️ Прочитай перед началом

- **Исполнитель:** ИИ-агент; **куратор:** пользователь (приёмка, секреты, решения об escalation).
- **Контекст проекта:** ДЗ-1 OTUS «AI Agents», кейс 2 «агент аналитики данных» — Text-to-SQL агент. Прикладная логика узлов, роутинг моделей и экономика — в живом виде в [docs/prd.md](../../docs/prd.md), полные исторические подразделы — `.docs/hw-01/README.md` (READ ONLY) — читай разделы по фиче перед стартом; `hw-01/README.md` — решение ДЗ (ужатая версия, разделы совпадают).
- **Критичные допущения:** аутентификация вне скоупа (identity приходит проверенной); демо-схема 7 таблиц; только `SELECT`; одиночный «вопрос → ответ».
- **Где брать задачи:** `feature_list.json` (ЧТО) + индекс сессий ниже (КАК). Одна фича за раз (WIP=1).

## Правила для исполнителя (все сессии)

1. **Прогресс:** пункт без `[x]` — не сделан. Каждый Task закрывается только после ✅ Самопроверки; чекбоксы Предусловий/Задач/Критериев отмечаются `[x]` по факту. Статус в шапке сессии и в индексе `solution/sessions.md` обновляется; при закрытии сессии — «Текущее состояние» индекса, `progress.md`, `feature_list.json` (End of Session — `AGENTS.md`).
2. **Верификация — гейт каждого шага:** нельзя заявлять выполнение без прогона верификации (`make check` / `./init.sh` / тесты); evidence (команда + вывод) — в отчёт сессии. Фича из `feature_list.json` закрывается только через `make verify-feature F=<id>`, не правкой state руками. Фича может занимать несколько сессий: ровно одна (финальная) закрывает её через `make verify-feature`; промежуточные сессии оставляют её `active` с allowlist в clean-check (`bash scripts/clean-state-check.sh . <id>`), фиксируя продолжение в `progress.md` и «Текущем состоянии» индекса.
3. **Контрактная дисциплина:** HTTP-поверхности нет (интерфейс CLI, решение D-005). «Контракт» поведения фичи — поле `behavior` в `feature_list.json`: изменение поведения = правка feature_list + тесты в том же PR. Изменение state-схемы узлов — через «Контракты стыка» ниже.
4. **Секреты:** все параметры через `.env` (не коммитится); `.env.example` коммитится; дефолтов секретов в коде нет; обязательные переменные валидируются на старте (fail-fast, `Settings`).
5. **Схема БД — только через миграции Alembic** (D-009): с S73/BL-067 1.3 — две независимые истории: control (`src/migrations/control/versions/`, `alembic.ini`) и business (`src/migrations/business/versions/`, `alembic-business.ini`); прогон — `make infra-migrate` (`stamp` legacy-тома или `upgrade head` обеих, идемпотентно). Legacy-цепочка `src/migrations/versions/` 0001–0015 заморожена (`alembic-legacy.ini` — только догон, R5). Ни один модуль не создаёт таблицы `CREATE TABLE`-кодом или ручным SQL. Новая миграция = новый файл в `versions/` своей истории; правка уже применённой миграции — запрещена; демо-данные — data-migration.
6. **Слои кода:** `apps → composition → orchestration → application/services → domain`; `infrastructure` реализует порты `application/ports` (зависимость внутрь); сборка зависимостей — только в `composition`; `domain` — без IO и без LLM. Env — только через `Settings` (никаких `os.environ` в бизнес-коде). Контракты слоёв проверяются `lint-imports` (10 контрактов, S30); исключение — `infrastructure` и `orchestration` независимы, `apps` не импортирует `infrastructure`/`orchestration`/`config` напрямую.
7. **Тесты — модульно.** Один файл = один компонент; тесты с PostgreSQL/Valkey скипаются с понятной причиной, если инфра не поднята (fixture в `tests/conftest.py`), — `make check` остаётся зелёным без Docker. LLM в тестах — только моки. Композиция через подмену в composition root.
8. **Деградация вместо падения:** недоступность шлюза/БД/кэша — валидный исход агента (отказ/уточняющий вопрос с incomplete-флагом), не traceback; security-стыки — fail-closed (зависимость недоступна → отказ, не «пропустить»).
9. **TTL и лог:** потенциально зависающие команды (тесты с сетью, LLM-вызовы) — только с таймаутом; логи — вне git.
10. **Версионность:** сторонние образы пинятся на конкретную версию — без floating-тегов (см. docker-compose.yml); изменение пина — правка канона + compose в одном PR.
11. **Беклог:** всё обнаруженное вне скоупа сессии — отдельным файлом в `solution/backlog/` (`BL-NN-*.md`, шаблон и реестр — `solution/backlog/README.md`); то, что влияет на приёмку сессии, остаётся в сессии. Закрытые записи переносятся в `backlog/archive/` скриптом `make archive`.

## Единый стек (при конфликте смотри сюда)

| Компонент | Технология | Комментарий |
|---|---|---|
| Язык/рантайм | Python 3.13 | `python` в PATH, `python3` нет (Windows) |
| Зависимости | uv (`pyproject.toml` + `uv.lock`) | `uv sync --frozen`; решение D-001 |
| Оркестрация | LangGraph (граф на коде) | state machine, маршрут — только код (hw-01 §2.1) |
| PostgreSQL-драйвер | psycopg 3 (`psycopg[binary]`) | сервисное подключение + read-only `agent_ro` |
| Векторная память | pgvector | в одном инстансе с данными (hw-01 §3.1) |
| Граф связей | Neo4j (Cypher) | контейнер neo4j:5.26.0-community; топология — производный снапшот реестра `agent_relationships` (только active-рёбра), `graph_version` пинится на прогон; хранилище заменяемо за `find_join_paths()` (ADR-006 §4.3; ADR-003 v2.1; D-015) |
| Neo4j-драйвер | neo4j (официальный Python) | bolt://…; образ запинен |
| Валидация SQL | sqlglot | AST-whitelist, deny-by-default (hw-01 §3.2) |
| Миграции БД | Alembic (`src/migrations`) | схема + демо-данные — только миграциями (D-009, правило 5) |
| Кэш-клиент | redis-py | протокол Redis, совместим с Valkey |
| LLM-шлюз | OpenAI SDK → routerai.ru (облако) или локальный LM Studio (D-020: `LLM_BASE_URL` пуст → `http://127.0.0.1:1234/v1`) | роли cheap/mid/strong; облако: qwen/deepseek/glm (hw-01 §4.2), локально — одна модель на все роли |
| Конфиг | pydantic-settings | fail-fast обязательных переменных |
| Тесты | pytest (+ fixtures скипами) | LLM — моки; БД-тесты скипаются без инфры |
| Статика | ruff (lint + format) | гейт layer-1 в `./init.sh` |
| Инфра | docker compose | образы запинены, см. ниже |
| Точки входа | MVP: CLI (`apps/cli.py` — FSM-контур `--fsm --token` — контур исполнения один, тул-контур и флаг `--plain` удалены (BL-048/S39, D-041), retrieval-утилиты CLI сохранены, артефакт hw-05/; S31: identity из проверенного токена обязательна для ЛЮБОГО контура, исполняющего SQL — `--user` упразднён (W2 S06 superseded), `--token` > `DEV_TOKEN` из .env; схема промпта — по правам identity) + индексация знаний (`apps/index_knowledge.py`, S06) + синк графа (`apps/sync_graph.py`, S07) + прогон узла plan_joins (`apps/plan_joins_demo.py`, S09 — mini-прогон через Container, не FSM) + бенч retrieval (`apps/bench_retrieval.py`, S26 — hit@5 dense vs гибрид, layer-3; `make bench-retrieval`); целевой контур N1 (c4-l2 v2.0): `agent-api` — FastAPI + uvicorn (async, `POST /ask → 202 + job_id`, `GET /ask/{id}/stream` SSE) + `agent-worker` — arq (очередь — zset/строковые ключи Valkey; Streams не используются — BL-053) | D-005 в MVP не снимается: HTTP-контур — после базового (N1 ревью-03); Streamlit-демо не строится (D-040: вход и `/metrics` — целевой контур BL-047, веха V5) |
| Наблюдаемость (live) | OTel SDK → Jaeger + Prometheus → Grafana (ADR-010) | ДЗ-06 (S18), не в базовом скоупе |
| Внешний источник | SAP через AuthProvider + QuerySpec (ADR-011) | после ДЗ-06, точка роста |

**В MVP отсутствуют (запрещены):** HTTP API с контрактом (интерфейс — CLI; веб-вход — целевой контур BL-047, D-040: Streamlit-демо не строится; целевой контур N1 — c4-l2 v2.0, после базового); история диалога; DDL/DML в исполняемом SQL; `EXPLAIN ANALYZE`; вероятностный роутер моделей; per-user гранты в PostgreSQL; poetry/pip/conda (только uv); реальные LLM-вызовы из тестов.

## Архитектура кода (канон)

Раскладка — по [code-architecture-draft §2](`.drafts/code-architecture-draft.md`, вне гита; слои и порты — [c4-l2](../../docs/diagrams/c4-l2-container.md)) с поправкой D-009: **весь код — в `src/`** (пакет, apps, миграции, тесты); `sql/` упразднён — схема через Alembic:

```
src/
├── text_to_sql_agent/
│   ├── domain/                # сущности (AgentState, JoinPlan), value objects, ошибки — без внешних зависимостей
│   ├── application/
│   │   ├── ports/             # Protocol-интерфейсы стыков (таблица ниже)
│   │   ├── services/          # по одному классу на узел (clarify, plan_joins, ...)
│   │   └── use_cases/         # answer_question — точка входа оркестратора
│   ├── infrastructure/        # адаптеры портов: llm/ memory/ persistence/ graph/ cache/ observability/ guardrails/ (guardrails — InputGuard/UserRateLimiter, S51; AST-валидатор фактически application/services/validate_sql_service.py)
│   ├── orchestration/         # LangGraph: graph.py (StateGraph) + routing.py (условные переходы) — только рёбра
│   ├── config/                # settings.py (pydantic-settings) — единственная точка чтения env
│   └── composition/           # container.py — единственное место сборки зависимостей
├── apps/                      # презентационный слой: cli.py, index_knowledge.py, sync_graph.py, plan_joins_demo.py, bench_retrieval.py
├── migrations/                # Alembic: env.py, versions/ — единственный способ создать схему (правило 5)
└── tests/                     # unit / integration / e2e + conftest.py (скипы БД-тестов без инфры)
alembic.ini                    # конфиг Alembic (script_location = src/migrations)
```

| Порт (application/ports) | Реализации (infrastructure) | Вводит сессия |
|---|---|---|
| `LLMProvider.complete(role, messages, *, tools=None) -> LLMResponse(text, tool_calls, usage, model)` · `complete_stream(role, messages, *, tools=None) -> Iterator[StreamChunk(text_delta) | StreamFinal(usage, finish_reason, model, text_from_reasoning, tool_calls)]` (стрим ДЗ-03, S19; tool_calls в финале — S25) · `embed(texts) -> list[vector]` (эмбеддер — model-card) | `openai_provider.py` (routerai.ru / локальный LM Studio — D-020), фейк в тестах | S03 (embed — S06, стрим — S19) |
| `VectorStore.upsert(documents, embeddings) -> int` (replace-семантика полной коллекции — ruling N1 S26: upsert всех + транзакционное удаление устаревших source_ref её неймспейсов, BL-009 M3; контент нормализуется при записи — U+0301/ё→е, D-026) · `search(query, query_embedding, *, ctx, top_k) -> docs` — гибрид dense+FTS, взвешенный RRF (D-026, S26/feat-021; фильтр прав — джойн в SQL ОБЕИХ ног ДО слияния, NFR-4/ADR-005; прецедент расширения сигнатуры — N1/S06) | `pgvector_store.py` (до S26 — dense-only, D-026 доп. 2), фейк в тестах | S06 (гибрид — S26) |
| `SchemaGraphStore.sync() -> SyncReport(nodes, edges, graph_version)` (идемпотентный ETL «активные строки реестра → рёбра графа», ADR-006 §4.3) · `ensure_synced() -> SyncReport \| None` (S35: сверка ревизии реестра `settings_version('relationships')` с ревизией снапшота на старте прогона — расходятся → `sync()`, иначе `None`; сбой — `SchemaGraphError`, прогон не начинается по устаревшему снимку) · `graph_version() -> int` (0 = снапшот не загружен) · `find_join_paths(from_table, to_table, *, ctx, allowed_tables, k) -> list[JoinPath]` (k взвешенных путей по активным рёбрам; `allowed_tables` — из state.permissions, deny-by-default: путь через недоступную таблицу не существует; S00 контракт 3) · `path_semantics(edge_ids, *, ctx) -> list[EdgeSemantics]` (семантика из PG по rel_id — в граф не дублируется, ADR-003 v2.1/ADR-006 v1.3) | `neo4j_graph_store.py` (infrastructure/graph/), фейк в тестах | S07 (ensure_synced — S35) |
| `SQLExecutor.execute(QueryRequest, *, ctx: RunContext) -> QueryResult(columns, rows, row_count, truncated)` — read-only; дискриминатор `sql\|spec` (ADR-011 v1.2: ctx — trace_id/user_id/token_ref; с S35 `ctx.scope={"tables": [...]}` → `app.allowed_tables` — RLS отдаёт строки только таблицам прав, 0011) | `postgres_executor.py` (роль `agent_ro`) | S13 |
| `SemanticCache.get(key) / put(key, value)` — **целевой (S16): ни порт, ни адаптер не построены** (`application/ports/` файла нет; `infrastructure/cache/` — только чекпоинтер) | — | S16 |
| `AuthProvider.verify(token) -> identity` (ADR-005; MVP — DevTokenAuth, production — `JwtAuthProvider` (S53: RS256, `iss`/`aud`, алгоритм из Settings); ruling R4 S05: verify в точке входа, identity — только из проверенного токена) | `dev_token_auth.py` (токены — `AGENT_DEV_TOKENS` в .env) / `infrastructure/auth/jwt_auth.py` | S05 |
| `PermissionStore.settings_versions() -> {name: version}` · `fetch_rights(user_id) -> UserRights(user_known, roles, tables, versions)` — чтение прав из таблиц настроек (S00 контракт 3; имя — ruling R2 S05: НЕ AccessPolicy — резерв ADR-005 под policy-движок рубежа 5) | `pg_permission_store.py` (роль `agent_planner`, гранты SELECT 0002) | S05 |
| `EdgeProposalStore.record_missing_edge(*, left_table, right_table, question_sample, ctx) -> None` — заявка владельцу «нет активного пути» (append-only `agent_edge_proposals`: без RETURNING/UPDATE, `hits` — COUNT(*) владельцем; ADR-006 §4.4, D-030) | `edge_proposal_store.py` (`PgEdgeProposalStore`, роль `agent_planner`, грант INSERT — миграция 0009) | S09 |
| `InterruptGate.ask(question) -> answer` — пауза содержательного узла до ответа пользователя (interrupt + checkpointer Valkey, TTL 10 мин; resume тем же thread — ТОТ ЖЕ прогон; rulings R2/R3 ARCH-GATE S08) | `orchestration/interrupt_gate.py` (LangGraphInterruptGate — движковый glue по ADR-002 §5, прецедент GraphRunner), фейк в тестах | S08 |
| `Tracer` / `BudgetGuard` | `jsonl_tracer.py` / `token_budget.py` | S03 / S15 |

Правила зависимостей: `apps → composition → orchestration → application/services → domain`; `infrastructure` реализует порты (зависимость внутрь); сборка — только в `composition`.

## Фиксированные порты (менять синхронно везде)

| Сервис | Порт | Зона |
|---|---|---|
| PostgreSQL (данные + pgvector) | 5432 | internal (только localhost) |
| Neo4j (граф связей) | 7687 (bolt) / 7474 (http) | internal (только localhost) |
| Valkey | 6379 | internal (только localhost) |
| LLM-шлюз routerai.ru (облако) | 443 (внешний, HTTPS) | DMZ — единственный наружный вызов |
| LLM-шлюз локальный (LM Studio, D-020) | 1234 (127.0.0.1) | dev-дефолт при пустом `LLM_BASE_URL`; наружу не публикуется |

Наружу ничего не публикуется: интерфейс — локальный CLI.

## Контракты стыка треков

### 1. State между узлами (владелец: S04, решение D-004; решение — ADR-002, FSM — [state-agent.md](../../docs/diagrams/state-agent.md))
- Формат: typed dict LangGraph (`domain/entities.py: AgentState`) — `question`, `user_id` (verified identity: `AuthProvider.verify` в точке входа ДО прогона, ruling R4 S05 — сырой user_id verify не обходит; resolve_access fail-closed на пустом), `rewritten_question`, `assumptions` (list[Assumption] — VO `{source: classifier|user_answer, text}` с провенансом, ruling R5 S08 — их сверяет кэш S16 и раскрывает interpret S15), `clarify_question` (вопрос пользователю, ожидающий ответа — interrupt-механика; пишут clarify — вердикт классификатора и plan_joins — равные кандидаты, S10; ruling R1/R2 S08), `permissions{}`, `graph_version` (пин снапшота реестра на прогон), `join_plan`, `skeleton` + `skeleton_hash`, `sql`, `validation`, `rows`/`compact` (ResultCompact), `error` (S33/аудит A7 — двухканальность S9: `message` — фиксированный пользовательский текст узла по классу сбоя, печатает CLI только при отсутствии текста ответа; `detail` — внутренний сырой текст БД/факты (str), канал diagnose → подсказка регенерации (модель видит фактические имена); `probe` — факты COUNT-пробы, S14; пишут validate_sql/execute_sql/дефектные узлы), `diagnosis` ({error_class, hint, retry_futile} — разбор ошибки S14, hint уходит в retry-контекст generate_sql, D-016; S33: retry_futile — только решение кода, enum тула report_diagnosis без futile-классов), `retry_count`, `budget_used`, `route_flags`, флаги `truncated`/`approximate`/`incomplete`. Состав узлов FSM — 15, идентичен hw-01 §2.1: `resolve_access`, `clarify`, `plan_joins`, `build_skeleton`, `plan_query`, `generate_sql`, `generate_step_sql`, `validate_sql`, `check_cost`, `execute_sql`, `merge_results`, `compact_result`, `diagnose_error`, `interpret_result`, `degrade`.
- Обвязочные поля orchestration (S04, ruling R3/R4 ARCH-GATE): `visited_nodes` (порядок обхода содержательных узлов — трейс/печать CLI, гейты и терминалы не пишут), `outcome` (различимый payload терминала — TerminalOutcome), `deadline_at` (monotonic-дедлайн прогона, ставит раннер; при resume перевзводится — ruling R6 S08), `trace_id` (uuid прогона — корреляция RunContext/трейса, ADR-010; ставит раннер), `interrupted` (маркер приостановки GraphInterrupt: прогон не завершён — ждёт resume; ставит раннер, ruling R3 S08). Имена флагов `route_flags` — константы `FLAG_*` в orchestration/routing.py (единственный источник).
- Инварианты: узел читает только свои поля и пишет только свои; переходы между узлами определяет граф (код), модель не возвращает имя следующего узла; ретраи — политика M1 (D-016, ADR-007 §4.1): попытка 2 — та же модель + текст ошибки, попытка 3 — уровень вверх при достатке бюджета, назначает код (`retry_count` + `route_flags`; инкремент — кодом ребра ретрая, гейт в orchestration; счётчик ретрауется целевого узла — на diagnose_error→generate_sql ретраится генератор, не диагностика); перепланирование (S34, ADR-002 v1.8): ребро `diagnose_error → retry_plan_joins → plan_joins` — флаг ставит КОД по правилу v1 (генератор исчерпал fuse, объект семантики есть в мире пользователя, но вне таблиц плана — план не может дать нужное; LLM-вердикт не перепланирует), fuse перепланирований — ≤ 3 исполнений планёра по `visited_nodes` (счётчик `retry_count` переплетением циклов генератора обнуляется), повтор непосредственно провалившегося rel_id-набора — `plan_joins_repeat` → degrade, исчерпание — degrade `plan_exhausted` (честный отказ, не «техническая неполадка»); retry-контекст планёра — провалившийся план + подсказка `diagnosis.hint` (replan-вариант: «в плане нет таблицы с X»); **два уровня предохранителей** — per-node счётчики (≤ 3) + **`recursion_limit`** на весь граф (ADR-002 v1.2), плюс глобальные капы прогона ≤ 8 LLM-вызовов / ≤ 90 s / ≤ 2 ₽ — гвард на рёбрах перед узлами с LLM (Settings: `fsm_max_llm_calls`/`fsm_deadline_s`/`fsm_recursion_limit`); терминальные исходы — 9 различимых payload (state-agent v1.5: `done`/`degrade`/`short_circuit`/`overflow`/`fail`/`rejected`/`degraded_out`/`budget_stop`/`clarification`; источники overflow/short_circuit — шаговый цикл execute_sql по hw-01 §3.5.4, FIX-008); `budget_stop` — частичный ответ только с `incomplete`-флагом (S15); T2 → async/matview/approximate/отказ — не декомпозиция. Уточняющий вопрос — **`interrupt()` + checkpointer** (S08/feat-008, state-agent v1.6): неоднозначный вердикт или равные кандидаты планера (ребро `plan_joins → clarify`, FIX-009) → РОВНО ОДИН вопрос в `clarify_question` → само-ребро `clarify → clarify` → interrupt (сессия в Valkey, TTL 10 мин — `Settings.clarify_session_ttl_s`), ответ пользователя резюмирует ТОТ ЖЕ прогон (тот же thread_id; капы персистятся, дедлайн обработки перевзводится раннером — rulings R2/R3/R6 S08) и становится допущением; TTL истёк — clarification-исход синтезирует раннер (валидный, не исключение); порт `GraphRunner` — `run(state, thread_id)` / `resume(answer, thread_id)` (R3: «outcome заполнен либо прогон приостановлен» — маркер `interrupted`). Эксплуатационные ошибки шлюза (LLMProviderError) — валидные терминальные исходы, не traceback (S00-8, ADR-007 M6); GraphRecursionError перехватывает orchestration (раннер, ruling R2) → fail-исход.

### 2. LLMProvider ↔ узлы (владелец: S03; решение — ADR-007, карточка — [model-card.md](../../docs/model-card.md))
- Формат: вызов по роли (`cheap|mid|strong`) — роль попытки определяет узел из state по политике ретраев M1 (D-016, ADR-007 §4.1): попытка 1 — стартовая роль узла, попытка 2 — та же роль + текст ошибки, попытка 3 — роль выше при достатке бюджета; в контекст при retry — только последний SQL/план + текст ошибки, не цепочка попыток; имя модели берётся из `Settings` (`.env`), не хардкодится в узлах; структурированные выходы — pydantic `JoinPlan`/`QueryPlan`/`ResultCompact` (ADR-008, temperature 0).
- Инварианты: backoff 1→2→4с **с jitter** (ADR-007 §4.3) и circuit breaker (5 сбоев → пауза 60с) — внутри провайдера; тесты — только моки; учёт бюджета ведёт `BudgetGuard`, при превышении — исключение до вызова.
- Ответ и трейс (FIX-005): `complete` возвращает `usage` (tokens_in/out) и фактическое имя модели (`model`) — из usage `BudgetGuard` считает ₽ (цены `MODEL_*_PRICE_IN/OUT` в `Settings`) и провайдер пишет `node_timings` (FR-11); тулы (ADR-008) передаются параметром `tools`, `tool_calls` возвращаются оркестратору; `embed` — отдельный метод для адаптеров VectorStore/кэша (эмбеддер — model-card).
- Стрим (S19, ruling W1–W4 ARCH-GATE S19): `complete_stream` — тот же стык по роли/guard'ам бюджета и breaker (стрим расходует бюджет как обычный вызов); генератор `StreamChunk(text_delta)` с терминальным `StreamFinal(usage, finish_reason, model, text_from_reasoning, tool_calls)`; backoff — только ДО первого чанка (частично напечатанный ответ ретраем дублируется — дальше деградация, LLMRequestError); reasoning-дельты не выходят из провайдера — фолбэк одним чанком по guard'у `NO_TEXT_FALLBACK_REASONS` (константа в порту, D-021-аналог); события — существующий словарь llm.* (llm.complete с полями `stream=true`, `ttft_ms` — NFR-1), не новые имена. Тул-дельты стрима адаптер склеивает в полные `ToolCall` (по index) и отдаёт списком в `StreamFinal.tool_calls` — зеркало `LLMResponse.tool_calls` буферного пути (S25 feat-020); conditioning «нормальный тул-ход vs несогласованный шлюз» — консумер-сайв (tools переданы И final.tool_calls непусты), guard-константа не меняется. Буферный `complete()` — путь узлов FSM (контур исполнения один — FSM; тул-контур удалён — BL-048/S39, D-041).

### 3. Права ↔ мир агента (владелец: S05; решение — ADR-005)
- Формат: `state.permissions` = `{tables: {table: [columns]}}` (scope) — единственный источник для подграфа, retrieval-фильтра и AST-валидатора; кэш прав per-user проверяет версию настроек (`settings_version` — триггерные счётчики) на каждый запрос. Каталог мира (S11, различение исходов ADR-005 §4): `PermissionStore.data_catalog()` — bare-имена `agent_data_sources` (SoT существования, BL-009) на каждый запрос; таблица вне каталога — «не существует» (hallucination → retry), в каталоге вне прав — «вне прав» (denied → degrade без retry).
- Инварианты: недоступная таблица не существует в мире агента; валидатор deny-by-default; права читаются из таблиц настроек на каждый запрос; identity — только из проверенного токена (fail-closed); `validate_sql` перезаписывает `state.sql` исполненным текстом (внешний LIMIT добавляет/клампит — ruling R1, литеральные звёзды разворачивает в разрешённые колонки — ruling R2), исходный текст модели к исполнителю не идёт.

### 4. Миграции ↔ схема (владелец: S02; решения — ADR-003, ADR-005 §4, ADR-006 v1.3 §4, D-009)
- Формат: миграции Alembic двумя историями (S73/BL-067 1.3; прогон `make infra-migrate`): control (`src/migrations/control/`) — `agent_permissions`, `agent_user_roles`, `agent_relationships` (контракт ребра R1 — ADR-006 §4.1), `agent_edge_proposals`, `agent_data_sources` + `settings_version` + `query_trace` (роль записи `agent_trace`, INSERT-only) + `agent_audit` (поля S8, append-only) + `agent_knowledge`/`auth` + роли `agent_planner`, `agent_trace`, `registry_writer`, `agent_analytics`, `auth_owner`; business (`src/migrations/business/`) — 7 бизнес-таблиц, роли `agent_ro` (read-only, RLS-политики — S13: механизм `SET LOCAL` появляется там; FIX-007) и `agent_planner` (до 2.6), гранты и демо-данные — data-migration.
- Инварианты: `upgrade head` обеих историй идемпотентен и создаёт схему с нуля; legacy-том 0001–0015 конвертируется `stamp` обоих baseline без DDL (fail-closed при отставшей версии — S73 R4); правка применённой миграции запрещена (новый файл); DDL/данные демо-схемы соответствуют [er-data-model.md](../../docs/diagrams/er-data-model.md); пароли ролей — из `.env`, не из кода; снапшот графа (Neo4j, только active-рёбра) ↔ активные строки реестра — reconciliation-тест; `graph_version` — производная ревизии реестра, пин на прогон (ADR-006 §4.3).

### 5. SemanticCache ↔ прогон (владелец: S16; решение — ADR-009; контракт целевой — порт и адаптер не построены)
- Формат: ключ = (нормализованный вопрос, `rights_hash`, **`graph_version`**, допущения clarify); значение = SQL (кэшируется SQL, не результат; + `query_plan`/`sql_steps` для реплея декомпозиции); lookup — после `clarify`, до `plan_joins`; `put` — оркестратор по факту успеха.
- Инварианты: на хите допущения сверяются с текущим вопросом — не совпали → miss; **кэш не обходит гейт (S7):** SQL из кэша проходит ту же валидацию + ACL + `EXPLAIN`, что и сгенерированный; переопределение ребра инвалидирует кэш через `graph_version`.

## Запрещено

- DDL/DML в исполняемом SQL и выполнение вне `agent_ro` с `LIMIT 1000`/timeout 30s. Самопроверка: `grep -rn "EXPLAIN ANALYZE\|DELETE FROM\|INSERT INTO\|UPDATE .* SET" src/text_to_sql_agent/orchestration src/text_to_sql_agent/application` — пусто (кроме миграций и тестов).
- `EXPLAIN ANALYZE` где-либо. Самопроверка: `grep -rn "EXPLAIN ANALYZE" src` — пусто.
- Чтение env мимо `Settings`. Самопроверка: `grep -rn "os.environ\|os.getenv" src/text_to_sql_agent --include="*.py"` — только `settings.py`.
- LLM-вызовы из `domain/` или из тестов (кроме моков). Самопроверка: `grep -rn "LLMProvider\|\.complete(" src/text_to_sql_agent/domain` — пусто.
- Секреты в git (ключ шлюза, пароли). Самопроверка: `git status` не показывает `.env`; `grep -rn "LLM_API_KEY" src` — только `settings.py`.
- Прямой вызов узла узлом (мимо state machine). Самопроверка: ревью — узлы не импортируют друг друга.

## Предусловия

- [x] Канон заполнен и подтверждён владельцем (куратор — при первом ревью PR)
- [x] Порты, стек и контракты стыка зафиксированы в этом файле
- [ ] `.env` создан из `.env.example` (секреты задаёт куратор)
- [ ] Docker запущен для фич с БД (feat-002, feat-006, feat-007, feat-012, feat-013, feat-016, feat-017)

## ✅ Самопроверка S00

```bash
grep -n "запрещены\|Запрещено" solution/sessions/S00_session.md   # запреты на месте
grep -c "^### " solution/sessions/S00_session.md                  # стыки описаны (5 + самопроверка)
```

## Критерии приёмки

- [x] Все пункты «запрещённого» стека перечислены явно (выше)
- [x] Индекс `solution/sessions.md` согласован: сессии, владельцы, зависимости, вехи
- [ ] Куратор подтвердил канон при ревью первого коммита harness

## Отчёт по сессии (заполняется по факту)

- Сделано: канон заполнен harness-сессией (стек, порты, 5 стыков, запреты с самопроверками); индекс сессий S01–S17 согласован с feature_list.json.
- Отклонения от плана: docs/api/ из шаблона не ведётся (D-005); scripts/audit-harness.sh патчен под uv.lock (D-003).
- Правки 2026-11-15 (после переноса архпакета v1.7 в docs/, D-007/D-008, FIX-001): раскладка кода приведена к code-architecture-draft §2 (`text_to_sql_agent`: domain/application/infrastructure/orchestration/config/composition + apps/ + sql/ + tests unit/integration/e2e); порты стыков переименованы в порты draft (LLMProvider, VectorStore, SchemaGraphStore, SQLExecutor с `ctx` по ADR-011, SemanticCache, Tracer, BudgetGuard); стыки привязаны к ADR; в стек добавлены точки входа (CLI + Streamlit-демо), наблюдаемость (ADR-010, ДЗ-06) и SAP (ADR-011, после ДЗ-06).
- Перенесено в другие сессии: Streamlit-демо и live-наблюдаемость — вне базового скоупа S01–S17 (в feature_list не заводились, решение за куратором).
- Правки 2026-11-18 (S02, FIX-007): контракт 4 — RLS-политики переносятся в S13 (механизм `SET LOCAL app.user_id` появляется в канале исполнения); в миграциях S02 — роли + whitelist-гранты (deny-by-default) + hardening; `agent_planner` читает реестр только через вьюху active (ADR-006 §4.2).
- Правки 2026-11-18 (S20, синхронизация с ревью-03; hw-01 — норматив): контракт 1 — состав 15 узлов FSM (= hw-01 §2.1, `build_skeleton`/`compact_result`/`generate_step_sql`), `graph_version` в state, `skeleton_hash`, флаги усечения/`approximate`; два уровня предохранителей (per-node M1 + `recursion_limit`); `interrupt()` + checkpointer (TTL 10 мин) для clarify; контракт 2 — политика ретраев M1 (D-016); контракт 4 — +`agent_edge_proposals`, +`agent_audit` (S8), роль `registry_writer`, `graph_version` = производная ревизии реестра; контракт 5 — ключ кэша `rights_hash + graph_version + assumptions`, кэшируется SQL, hit не обходит гейт (S7); стек — точки входа дополнены целевым контуром N1 (FastAPI agent-api + arq agent-worker, Valkey Streams — c4-l2 v1.8), D-005 (нет HTTP в MVP) не менялся.
- Правки 2026-11-18 (D-020, решение владельца): LLM-шлюз — локальный LM Studio по умолчанию (пустой `LLM_BASE_URL` → `http://127.0.0.1:1234/v1` — OpenAI-совместимый API LM Studio; его `/api/v1` — собственный REST, chat/completions там 404; 127.0.0.1, не localhost — IPv6-ловушка, как в DSN), облако routerai.ru — опция; все роли локально → `qwen3.8-9b`, цены 0; `LLM_API_KEY` — обязательный непустой ASCII без control-символов, `hide_input_in_errors` прячет значение из ValidationError. Провода: security.md v1.7 §4/§5, model-card v1.2, arch-package (история), .env.example, AGENTS/README/ARCHITECTURE, settings.py (+9 тестов). REVIEW-GATE D-020: With fixes (0C/4I/11M) → fix-волна (секрет в тексте ValidationError, 127.0.0.1-дефолт, стале-арх-реестр) → scoped re-review.
- Правки 2026-11-20 (S19, стриминг ДЗ-03): порт LLMProvider + `complete_stream` (генератор StreamChunk/StreamFinal, guard'ы бюджета/breaker общие с `complete()`, backoff только до первого чанка, reasoning-фолбэк по `NO_TEXT_FALLBACK_REASONS` из порта); события — существующий словарь llm.* с полями `stream`/`ttft_ms` (NFR-1), рендер ConsoleTracer — факт («первый чанк»), не текст ответа. Провода: observability.md §2.4 (agent.answer source=retrieval_stream), test_streaming.py (23 теста, S00 правило 7), cli.py (retrieval-контур печатает дельты; D-022 stdout — только ответ).
- Правки 2026-11-21 (S25, feat-020 — объединённый контур ДЗ-03): контракт 2/стрим — `StreamFinal` + `tool_calls` (зеркало `LLMResponse.tool_calls` буферного пути: тул-дельты склеиваются адаптером по index — id/name на первой дельте, arguments конкатенацией; отдельный чанк-тип StreamToolCallDelta отвергнут canon-check — дельты консумеру не нужны); conditioning «нормальный тул-ход» — консумер-сайв (tools переданы И final.tool_calls непусты), guard `NO_TEXT_FALLBACK_REASONS` не меняется. Основание — директива владельца (вариант B: стрим-тул-луп с retrieval-контекстом, тул-луп ДЗ-2 за флагом --plain); ruling W1 S19 «стрим только в retrieval-контуре» суперседирован.
- Правки 2026-11-22 (S08, feat-008 clarify): контракт 1 — `assumptions` → list[Assumption] (VO `{source, text}`, ruling R5), новое поле `clarify_question` (interrupt-механика; пишут clarify/plan_joins), обвязка `trace_id`/`interrupted` (раннер), interrupt-механика уточнения (само-ребро clarify, TTL-истёк — синтез раннера, `GraphRunner.run/resume` — rulings R1–R3/R6); таблица портов — +`InterruptGate` (реализация — orchestration glue, прецедент GraphRunner). Диаграмма state-agent → v1.6 (FIX-009: ребро plan_joins → clarify).
- Правки 2026-11-27 (S41, BL-057/FIX-019): синк факта удаления тул-контура (BL-048/S39, removal `1533749`, D-041 — волна канона S39 S00 не трогала): :53 «Точки входа» — CLI описывает единственный FSM-контур (`--fsm --token`), `--plain`/тул-контур ретирены, Streamlit-демо снят по D-040 (файл не существовал, вход целевого контура — BL-047, V5); :75 дерево `apps/` — фактический состав (без streamlit_app.py); :85 порт SchemaGraphStore без `join_edges` (метод снят с порта; сверка джойнов — `validate_sql` FSM, BL-050c); :118 стрим-контракт — буферный `complete()` как путь узлов FSM. Исторические строки журнала «Правки» не переписывались. FIX-019 закрыт, BL-057 закрыт.
- Правки 2026-11-28 (S33, долг аудита 2026-11-23 A3/A4/A7): контракт 1 — `error` двухканальность S9 (`message` — фиксированный пользовательский текст по классу сбоя; `detail` — внутренний сырой текст БД, канал diagnose → подсказка регенерации; A7: сырой текст БД в stdout не попадает), `diagnosis.retry_futile` — только решение кода (A3: enum тула report_diagnosis без futile-классов — модель не влияет на маршрут; semantics — контур код-подсказки без LLM, факты из `error["detail"]`/issues/каталога колонок). Контракт 3 дополнен фактом: `'*'`-право сверяет именованную колонку с `columns_catalog` (information_schema под agent_planner, ruling R2 S33; отсутствующая запись — дефект стыка R1).
- Правки 2026-11-28 (S34, долг аудита 2026-11-23 A6): контракт 1 — новые рёбра `diagnose_error → retry_plan_joins → plan_joins` (флаг `retry_plan_joins` — в `TRANSITION_FLAGS`, ставит только код по правилу v1) и `plan_joins_repeat` (анти-повтор непосредственно провалившегося rel_id-набора → degrade); fuse перепланирований ≤ 3 — по `visited_nodes` (исполнения планёра: счётчик `retry_count` цели «plan_joins» переплетение циклов генератора обнуляет — маршрут считает executions, ruling R3 ARCH-GATE S34); retry-контекст планёра — провалившийся план + подсказка (diagnosis.hint, replan-вариант от diagnose-узла); degrade-причина `plan_exhausted` — честный отказ «переформулируйте» без «технической неполадки» (state-agent v1.9, ADR-002 v1.8, c4-l3 v1.8).
- Правки 2026-12-02 (S35, аудит E2/E3b): контракт 4 — порт `SchemaGraphStore` +`ensure_synced()` (сверка ревизии реестра и снапшота на старте прогона, вызов — composition-обёртка `GraphSyncRunner` до `answer_question.run`; ADR-006 §4.3 v1.11); `SQLExecutor` — `ctx.scope={"tables": [...]}` сериализуется в `app.allowed_tables`, RLS 0011 отдаёт строки только таблицам прав (ADR-005 §4 v1.6). Контракт 1 не менялся (узел не добавлен — «15 узлов»); контракт 3 — скоуп RLS = state.permissions (не таблицы SQL).
