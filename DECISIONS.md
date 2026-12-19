# Decision Log (DECISIONS.md)

Журнал значимых решений (архитектура, зависимости, процессы). Архитектурно значимые решения оформляются полноценным ADR (`docs/adr/`), здесь — оперативный журнал.

> **Сжато 2026-12-18:** оставлены ID, дата и суть решения. Полные context / alternatives / consequences исторических записей — в git-истории `DECISIONS.md` и в файлах сессий; новые решения добавляются строкой в таблицу (или блоком, если нужен контекст).

| ID | Дата | Решение |
|---|---|---|
| D-001 | 2026-11-15 | Python-зависимости — только `uv` (`pyproject.toml` + `uv.lock`); pip/poetry/conda не используются. |
| D-002 | 2026-11-15 | Harness — в корне; исходный код — в `src/` (src-layout), тесты — в `tests/` (позже D-009 перенёс все кодовые артефакты в `src/`). |
| D-003 | 2026-11-15 | `scripts/audit-harness.sh` патчен: `uv.lock` добавлен в проверку lockfile. |
| D-004 | 2026-11-15 | State узлов — typed dict LangGraph; поля закреплены в S00, переходы — код. |
| D-005 | 2026-11-15 | HTTP API на том этапе не ведётся, интерфейс — CLI; `docs/api/` из шаблона убран (позже появился `agent-api`, S50/ADR-012). |
| D-006 | 2026-11-15 | Инфра — docker compose с запиненными образами; `init.sh` БД не поднимает, БД-тесты скипаются без инфры. |
| D-007 | 2026-11-15 | Архитектурный пакет перенесён из `.docs/arch/` в tracked `docs/` (ADR, схемы, обвязка, индекс). |
| D-008 | 2026-11-15 | Код-архитектура — по `code-architecture-draft` §2: `text_to_sql_agent` (domain/application/infrastructure/orchestration/config/composition), `apps/`, порты Protocol. |
| D-009 | 2026-11-15 | Весь код — в `src/` (пакет, apps, миграции Alembic, тесты); схема БД — только миграциями. |
| D-010 | 2026-11-15 | `hw-NN/` — решения ДЗ NN; полные исторические спецификации — `.docs/hw-NN/` (READ ONLY). |
| D-011 | 2026-11-15 | `.docs/` — исторические документы READ ONLY; вся работа — в трекаемом `docs/`. |
| D-012 | 2026-11-15 | Вехи проекта = ДЗ-02…06 по `hw-plan`; план-сессии выровнены под них. |
| D-013 | 2026-11-15 | Граф связей — Neo4j вместо Apache AGE (ADR-003 v2.0): PG — истина, Neo4j — топология; официальные образы. |
| D-014 | 2026-11-16 | Эскалация модели — единое правило генерирующих узлов (ADR-007 v1.1); **заменено D-016**. |
| D-015 | 2026-11-18 | Ревью-03 ДЗ-1: `hw-01/README.md` остаётся на AGE с мостом заменяемости (граф — производный), артефакт снова ревизуется. |
| D-016 | 2026-11-18 | Политика ретраев M1: попытка 2 — та же модель + текст ошибки; попытка 3 — уровень вверх при достатке бюджета; ≤3 попытки на узел, caps прогона (тогда 8 вызовов/90 s/2 ₽). Заменяет D-014. |
| D-017 | 2026-11-18 | Ревью-03: чистый Python-стек (Q5 снят), дефолты Q1–Q4/Q6–Q7, тарифы зафиксированы датированным снимком. |
| D-018 | 2026-11-18 | ДЗ-1 принят: «мысль вслух» → «краткий план следующего действия»; трейс-минимум (решение/инструмент/результат); висячие ссылки сняты. |
| D-019 | 2026-11-18 | Отзыв, пакет 2: ретрай шага декомпозиции явен; T2 approximate/matview через `interpret_result`; TODO(confirm) → «допущение» в hw-01. |
| D-020 | 2026-11-18 | LLM-шлюз — локальный LM Studio по умолчанию (`LLM_BASE_URL` пуст → `127.0.0.1:1234/v1`, qwen3.8-9b); облако routerai.ru — опция. |
| D-021 | 2026-11-19 | Фолбэк `reasoning_content`: при пустом `content` без `tool_calls` и `finish_reason` вне {length, content_filter} ответ берётся из reasoning; provenance в трейсе. |
| D-022 | 2026-11-19 | Консольные этапы агента — события `agent.*` через порт Tracer, `ConsoleTracer` в stderr (BL-004/S21). |
| D-023 | 2026-11-19 | Гейты сессии неизбежны: двухфазный `guard-subagents.sh`, start-фаза в `make check`/`init.sh`. |
| D-024 | 2026-11-20 | Ветка вехи V2 — `milestone/v2` от `dev`; рабочие ветки от неё, слияния — по явной команде владельца. |
| D-025 | 2026-11-20 | Эмбеддер — отдельный endpoint `EMBEDDING_BASE_URL` (пусто → локальный LM Studio); модель bge-m3; авторизация общим ключом. |
| D-026 | 2026-11-20 | Retrieval V2 — гибрид dense + PostgreSQL FTS (RRF) + шумовой корпус-дистрактор для честного замера качества. |
| D-027 | 2026-11-20 | Старт-гейт кусает только стартуемую сессию (статус «◐ в работе»); запланированные скипаются. |
| D-028 | 2026-11-20 | Comment-only правка применённой миграции допустима; изменения применённых миграций — только новыми файлами. |
| D-029 | 2026-11-21 | Ветка вехи V3 — `milestone/v3` от `milestone/v2`; рабочие ветки почкуются от неё. |
| D-030 | 2026-11-21 | Заявки «нет активного пути» пишет код `plan_joins` под `agent_planner` (INSERT-only), отдельная роль не вводится. |
| D-031 | 2026-11-21 | Ветка вехи V4 — `milestone/v4` от `milestone/v3`. |
| D-032 | 2026-11-22 | UI-стратегия: Streamlit до конца учебных вех, продакшен SPA + FastAPI — после ДЗ-06; **частично заменено D-040**. |
| D-033 | 2026-11-24/25 | Триаж аудита 2026-11-23: вехи привязаны к датам/скоупу ДЗ, долг — в беклог; валидатор и права внутри `RunSqlTool` (вариант A). |
| D-034 | 2026-11-25 | Серверная защита веток на GitHub не включается (платный тариф); контур «прямые пуши запрещены» = локальные хуки + CI. |
| D-035 | 2026-11-25 | CI живёт только на `milestone/**`; рабочие ветки, `dev` и `main` прогонов не запускают. |
| D-036 | 2026-11-25 | Пуш milestone-ветки с журнально-доковым merge придерживается до содержательной волны. |
| D-037 | 2026-11-25 | Изменения — только в текущем ДЗ/вехе; правки артефактов прошлых ДЗ — отдельными явными сессиями. |
| D-038 | 2026-11-25 | REVIEW-GATE S31 закрыт с открытой Important; волна 7 не исполняется, ruling архитектора → BL-046. |
| D-039 | 2026-11-26 | Тул-контур не трогается до сдачи ДЗ-03; после — отключить/deprecated; ограничения рубежа S31 в нём приняты. |
| D-040 | 2026-11-26 | Одноразовый учебный функционал не строится: Streamlit снят, вход и `/metrics` — сразу целевой контур BL-047 в V5; шумовой корпус остаётся; хвосты тул-контура сняты. Заменяет D-032 в части Streamlit. |
| D-041 | 2026-11-27 | Тул-контур (легаси ДЗ-03) удалён одним коммитом на `inter/hw05-hw06`; FSM — единственный контур исполнения; якоря ДЗ-03→`milestone/v2`, ДЗ-04→`milestone/v3`. |
| D-042 | 2026-11-27 | Хвосты V4 (S32–S36) и BL-055 — на промежуточной ветке `inter/hw05-hw06`; `milestone/v4` кодом не обрастает. |
| D-043 | 2026-11-28 | Гигиена контекста: один чат = одна волна; продолжение ◐-сессии без полного ритуала; целевые чтения, батчи; `progress.md` сжат до 4 секций. |
| D-044 | 2026-12-02 | Номер ADR разделения control/data plane — ADR-013; резерв ADR-012 за BL-028 сохранён. |
| D-045 | 2026-12-02 | Батч ДЗ-06 (V5): полный контур BL-047 поэтапно, UI — NiceGUI, синхронный `agent-api` как этап к очереди (ADR-012), ветка `milestone/v5`, фичи с feat-026. |
| D-046 | 2026-12-04 | Покрытие якорей вопроса в `plan_joins` и бизнес-уровень `clarify` (S60/feat-034); **снято D-056**. |
| D-047 | 2026-12-05 | Лексическая нога retrieval по термину/синонимам глоссария (S61/BL-085); **снято D-056**. |
| D-048 | 2026-12-14 | Нумерация новых сессий линии V4/V5 — `S99NNN` с `S99039` (не пересекается со старшими ветками); исторические S00–S38 не перенумеровываются. |
| D-049 | 2026-12-14 | Потолок раундов уточнения = 2; после — терминал `clarification` (`clarify_rounds_exhausted`). |
| D-050 | 2026-12-14 | Глобальный кап LLM-вызовов FSM = 10; попытки внутри узлов ограничиваются остатком капа. |
| D-051 | 2026-12-14 | Ответ на уточнение входит в `rewritten_question` планера внутри прогона, детерминированно. |
| D-052 | 2026-12-14 | Нумерация новых беклогов линии V4/V5 — `BL-99NNN` с `BL-99055`; исторические BL-001…054 не перенумеровываются. |
| D-053 | 2026-12-14 | Остаток глобального капа — лимит вызовов каждого LLM-узла с M1-циклом (все пять узлов). |
| D-054 | 2026-12-15 | EntityResolver: явные сущности вопроса из метаданных `agent_data_sources`; шум retrieval не исключается. |
| D-055 | 2026-12-15 | Кандидаты плана из глоссария — только якорь совпавшего термина; `fanout_guard` в ранжировщике; clarify спрашивает о трактовках метрик. |
| D-056 | 2026-12-16 | Снятие дублей V5 после мержа HW-05: S61 и S60 coverage удалены (взамен D-047/D-046), дубль S62 сведён; EntityResolver/required_tables сохранены; `hw-06/**` — BL-097. |
| D-057 | 2026-12-16 | BL-049 шаг 1: `plan_joins` ориентирует линейную цепочку (`_orient_chain`), nullable-инвариант `join_chain_issues` в домене/валидаторе, unknown `join_type` fail-closed; звёзды/деревья ≥2 `left` — шаг 2. |
| D-058 | 2026-12-18 | Сессии целевой линии — `S11NNN` с `S11001` (ветка `milestone/target-arch`); S99 — историческая; план батчей — `docs/plans/2026-12-18-target-architecture-plan.md`. |
| D-059 | 2026-12-18 | S11001 split-DSN: `business_postgres_dsn` required (SecretStr, в `x-app-env`); `Settings` fail-fast — endpoint внутри плоскости, разные `host:port` между control/business, ошибки без пароля; `AGENT_RO_DSN`/`BUSINESS_POSTGRES_DSN` → business (5433), control-производные → control (5432). |
| D-060 | 2026-12-18 | S11002 split-миграции: две независимые истории Alembic (`src/migrations/control` → `POSTGRES_DSN`/`alembic_version_control`, `src/migrations/business` → `BUSINESS_POSTGRES_DSN`/`alembic_version_business`), `scripts/migrate.sh` с fail-closed preflight legacy-тома (без stamp/single); control — 5 control-ролей и control-сиды/каталог 0016, business — 7 таблиц/демо/RLS/`agent_ro`; `columns_catalog` в окне S11002→S11003 fail-closed (xfail strict, перевод на снимок — S11003). |
| D-061 | 2026-12-18 | S11003 снимок схемы: control-миграция `ctrl_0002_schema_snapshot` — `agent_schema_snapshot` (одна запись на источник `ds_id`; `revision_hash` sha256 канонизированного среза `information_schema.columns`, `columns jsonb`, `ddl`, `taken_at`; `agent_planner` только SELECT, запись сервисным `POSTGRES_DSN`); `make ingest-schema` читает business под `AGENT_RO_DSN` и идемпотентно upsert-ит снимок; `PgCatalogRevision` + `SchemaFreshnessRunner` перед прогоном fail-closed (`schema_stale`/`schema_snapshot_missing`/`schema_source_unavailable`, команда `make ingest-schema`); `columns_catalog` и DDL-знания читают снимок; `description` из `col_description` (`COMMENT ON`) входит в `columns`/`ddl`/`revision_hash` (уточнение R8 ревью), inline-комментарии миграционного файла в БД не хранятся (BL-101), ingest не обновляет знания/граф одной командой (BL-102); 15 `xfail(strict)` сняты. |
| D-062 | 2026-12-18 | S11014 BL-101/102: business-ревизия `biz_0002_comments` (`COMMENT ON TABLE` 7 таблиц + `orders.campaign_id`/`employees.salary`, downgrade `IS NULL`); `description`/`table_description` из `col_description`/`obj_description` входят в `columns` JSONB/DDL/`revision_hash` (7-й элемент), `ddl_documents` выводит табличное описание в заголовок; `make refresh-schema` = `ingest-schema` → `index-knowledge` → `sync-graph` (`.NOTPARALLEL`, без эмбеддера в ingest/unit-тестах), `make ingest-schema` печатает подсказку; recovery-команда freshness и `columns_catalog` — `make refresh-schema`; freshness сверяет только снимок (остаточный риск). |
| D-063 | 2026-12-18 | S11004 ReAct-контракт: `domain/solve.py` (`SolveAction`/`ToolObservation`/`SolveFinal`, `ToolError`/`ToolPolicyDeniedError`, safe-bound payload/message с `truncated`); каталог 6 базовых инструментов — pydantic `extra="forbid"` + `model_json_schema()` (без `jsonschema`), bare-имя таблицы, зарезервированный `reason`, OpenAI tool specs; `ToolGateway` stateless (whitelist → `RunContext`+`AgentState.permissions` → бюджет/дедлайн → схема → обработчик; ACL/политика неретраибельны, ошибка инструмента — наблюдение), аудит `solve.tool` через порт `Tracer` без сырых данных, `policy_denied` → `agent_audit` (`acl_denied`); per-run `ReactBudget` (капы из Settings/`BudgetGuard`, M1 `m1_policy.MAX_ATTEMPTS`), `exhausted_reason` (`>=` — новая итерация) vs `tool_block_reason` (`>` — act текущей); `composition/react_runtime.py`; BL-103 (флаги `SolveFinal`) → S11005. |
| D-064 | 2026-12-18 | S11005 целевой FSM solve + ReAct + инструменты: `AgentState.solve` (`SolveState`/`SolveCounters`/`SolveArtifact`/`SolveExecution`/`SolveStatus`), `orchestration/{react_graph,react_routing,lifecycle}.py` (макро-FSM `resolve_access → clarify? → solve → interpret` + терминалы `TerminalOutcome`, clarify passthrough с checkpointer; полный interrupt/resume — S11009), `application/services/{react_solve_nodes,react_tool_handlers,solve_sql_validation,join_plan_mapping}.py`; `reason ⇄ act` через `ToolGateway`, счётчики в state + `ReactBudget.restore`, M1 mid/mid/strong (резерв 0.6 ₽), капы/дедлайн/₽ → `budget_stop` (incomplete), ACL/неретраибельное → `degrade`; `validate_sql`/`execute_query` — код-план `JoinPlan`+`Skeleton` через `ValidateSqlService.validate` (остов по `k=3`: звёзды/деревья/переставленный порядок; повторная проверка перед `SQLExecutor`), `finish` — кодовый гейт `SolveArtifact`; `SolveFinal`-инварианты (`truncated/incomplete` требуют `sql`+`row_count`; BL-103 закрыт); `ToolObservation.artifact/final` — внутренний типизированный канал `exclude=True` для длинного SQL (>4000 payload), история санитизируется; `inspect_schema`/`PgSchemaSnapshotStore` fail-closed на битый/отсутствующий снимок; `search_knowledge` budget/embed-ошибки неретраибельны; права нормализуются lower-case + resolved пустой мир (`tool_context_from_resolved_permissions`), обе формы `permissions`; `JOIN_PATH_CANDIDATES_K=3` в порте графа; allowlist solve-VO в `ValkeyCheckpointer`; событие `solve.step`; docs observability v1.18 (embed/D-025); ревью `02875d6..fe8756c` → fix-волна `aba6d5f` (Critical #1, Important #2–#4, Minor #5–#12); проводка runtime/e2e — S11006. |
| D-065 | 2026-12-18 | S11006 canon-check (needs-decision → rulings R1–R11): runtime-проводка — `composition/container.py` собирает `build_target_fsm` (+ тот же checkpointer) и оборачивает `LangGraphRunner(target.app)` в цепочку freshness→sync→finalizer, без селектора графа/`AGENT_MODE`; один писатель `budget_used` (`llm_calls`+`BudgetGuard.spent_rub`); детерминированный `interpret` из санитизированного `finish.summary`/компакта (без LLM вне `ReactBudget`); безопасные тексты/`cause` `degrade`/`budget_stop` пишет application-код (терминалы не трогаем); одна фабрика стартового state; container инстанцирует только сервисы с живыми потребителями (`plan_joins_demo`, `eval_run`); clarify/interrupt — S11009; ReAct SSE-панели — BL-105; ARCHITECTURE/state-agent/security синхронизируются в S11006. |
| D-066 | 2026-12-19 | BL-104/п.5 (волна backlog-minors): стоимость/учёт `embed` в `search_knowledge` остаётся на стороне провайдера эмбеддингов (D-025) и не входит в `SolveCounters.llm_calls`/₽-бюджет solve; отдельный лимит embed-вызовов не вводится до появления тарификации/учёта на стороне шлюза (пересмотр — при бюджетировании эмбеддингов); BL-100/104/106 закрыты. |
