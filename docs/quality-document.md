# Quality Document

Оценка модулей по шкале A–D: A — образцово, B — приемлемо, C — техдолг, D — опасно. Обновляется в конце сессии; новая сессия читает таблицу для приоритизации.

> **Сжато 2026-12-18:** оставлены текущие оценки и краткие evidence-ссылки; подробные прогоны, цифры и история ревью — в файлах сессий (`solution/sessions/archive/`) и git-истории.

| Module | Correctness | Arch compliance | Test coverage | Verification evidence | Notes |
|---|---|---|---|---|---|
| `services/llm` (Settings, LLMProvider, OpenAIProvider, Tracer) | A | A | A | A | feat-003 ✅, D-020/D-021, feat-019/feat-020 ✅: streaming, tool-calls, reasoning-фолбэк, бюджет/breaker, real-SDK тесты |
| `infra/split` (compose control/business PostgreSQL, `.env.example`, `Settings` DSN-карта) | A | A | A | A | S11001: два PostgreSQL (5432/5433), `business_postgres_dsn` required, fail-fast split-валидатор (`host:port`), `test_split_settings`/`test_compose_split`, live `infra-up` (оба Healthy) |
| `infra/migrations` (две истории Alembic control/business, `scripts/migrate.sh`, preflight legacy-тома) | A | A | A | A | S11002: control-baseline (control-объекты + 5 ролей + сиды/каталог 0016), business-baseline (7 таблиц + демо + RLS + `agent_ro` read-only + `REVOKE set_config`), `alembic_version_control`/`alembic_version_business`, live `infra-migrate` идемпотентен; интеграционные тесты split/RLS/second-lock; S11003: `ctrl_0002_schema_snapshot` (`agent_schema_snapshot`); S11014: `biz_0002_comments` (`COMMENT ON TABLE/COLUMN`, downgrade `IS NULL`). |
| `infra/schema-snapshot` (fingerprint, `make ingest-schema`, `SchemaFreshnessRunner`, снимок в columns/DDL) | A | A | A | A | S11003: `domain/schema_fingerprint.py`, `PgCatalogRevision`/`PgSchemaSnapshotStore`, freshness fail-closed (`schema_stale`/`schema_snapshot_missing`/`schema_source_unavailable`), ingest идемпотентен, `columns_catalog`/DDL из снимка, 15 `xfail` сняты; live `make ingest-schema` (7 таблиц/31 колонка), `make index-knowledge` (324 документа), `make sync-graph` (7 вершин/5 рёбер), `make check` 1566 passed / 16 skipped (infra up) / 1431 passed / 151 skipped (infra down); ревью-фиксы e8414bb (description в fingerprint, fail-closed JSONB); S11014: `biz_0002_comments` + `table_description` в JSONB/DDL/хэше/`ddl_documents`, `make refresh-schema` (ingest → index-knowledge → sync-graph), recovery-команда `make refresh-schema`, live `make refresh-schema` (324 документа, 7 вершин/5 рёбер, graph_version=34, hash `ed2de14c…6b22`), `make check` 1572 passed / 16 skipped (infra up) / 1437 passed / 151 skipped (infra down); ревью: Important 1–2 закрыты (докстринг/комментарий recovery-команды), Minor 1–5 (порядок D-062, security v2.10, DSN без дубля, строгий тест Makefile); BL-101/102 закрыты. |
| `graph/` (orchestration/{graph,routing,runner}, GraphRunner, `answer_question`) | A | A | A | A | feat-004 ✅, ADR-002: 15 узлов, маршрут кодом, M1 ≤3, recursion_limit 50, caps 10/90 s/2 ₽, 9 терминалов |
| `services/resolve_access` (AuthProvider/PermissionStore, DevTokenAuth, PgPermissionStore) | A | A | A | A | feat-005 ✅: identity только из токена, права под `agent_planner`, кэш с версиями настроек, fail-closed |
| `services/run_sql_tool` (легаси тул-контура) | A | A | A | A | feat-013 ✅, S31; **удалён в S39/D-041** — историческая запись |
| `services/clarify` (ClarifyService, clarify_node, InterruptGate, ValkeyCheckpointer, run/resume) | A | A | A | A | feat-008 ✅, D-049/D-051: тул `record_clarification`, допущения ≤5, interrupt/resume, потолок раундов 2 |
| `domain/` validate/rbac (`sql_validation`, ValidateSqlService, validate_sql_node) | A | A | A | A | feat-011 ✅, ADR-005: AST deny-by-default, три исхода, ACL колонок/алиасов, skeleton_hash, единственный рубеж исполнения |
| `memory/` (VectorStore, PgVectorStore, knowledge_sources, noise_corpus, индексатор) | A | A | A | A | feat-006 ✅, feat-021 ✅, D-026: фильтр прав в SQL, HNSW cosine + FTS/RRF, шумовой корпус, `agent_planner` read / офлайн-запись |
| `infrastructure/rerank` (Reranker, NoopReranker) | A | A | A | A | V3→V4: порт + заглушка, wiring в GenerateSqlService; реальный адаптер — отдельное решение |
| `services/join_graph` (SchemaGraphStore, Neo4jGraphStore, sync_graph) | A | A | A | A | feat-007 ✅, ADR-003/006: Neo4j только топология, семантика из PG, полная перезагрузка, права в графе |
| `services/plan_joins` (domain/join_plan, PlanJoinsService, EdgeProposalStore) | A | A | A | A | feat-009 ✅ + D-054/D-055/D-057: retrieval+граф, pre-rank, `rank_paths`, EntityResolver, single-table, LEFT-ориентация |
| `services/entity_resolver` (EntityResolver, `PermissionStore.table_metadata`) | A | A | A | A | S99042/D-054: явные сущности вопроса по алиасам `agent_data_sources` (миграция 0016), Jaccard-фолбэк |
| `services/generate_sql` (skeleton, generate_sql, build_skeleton, m1_policy) | A | A | A | A | feat-010 ✅: код строит JOIN-скелет, модель заполняет `fill_skeleton`, M1-эскалация; CASE/fan-out фиксы |
| `services/db` (execute/seed) | A | A | A | A | feat-002 ✅, feat-013 ✅: `agent_ro`, LIMIT/таймаут, RLS по scope, `SET LOCAL` + отзыв `set_config` (0011/0012) |
| `services/retry_cycle` (diagnose, execute_sql, probe, retry-контур) | A | A | A | A | feat-014 ✅: futile-классы кодом, `report_diagnosis`, ретрай с подсказкой, перепланирование S34 (fuse ≤3) |
| `services/final_answer` (result_compact, degradation, Interpret/Degrade, BudgetGuard) | A | A | A | A | feat-015 ✅: компакт ≤20 строк, `interpret_result` strong, M1, честный incomplete-фолбэк, budget_stop |
| `services/trace_writer` (PgTraceWriter, TraceFinalizerRunner, 0013) | A | A | A | A | feat-026 ✅: append-only `query_trace`/`agent_audit`, PII-снимок state, fail-open + connect_timeout 2 s |
| `cli/` | A | A | A | A | feat-013/feat-019/feat-020/D-022: FSM-прогон, streaming, console tracer, `--quiet`, чистый stdout |
| `apps/agent_api` (agent_api.py, runtime, answer_contract, SSE) | A | A | A | A | feat-027 ✅, ADR-012: `/ask` SSE, resume, `/livez`/`/readyz`/`/metrics`, один слот, владение resume, OpenAPI v1 |
| `services/guardrails` (InputGuard, UserRateLimiter) | A | A | A | A | feat-028 ✅: лимит длины после санитайзера, zero-width/bidi очистка, token bucket 429/Retry-After |
| `observability/live` (OtelTelemetry, JsonLogTracer, InstrumentedSQLExecutor) | A | A | A | A | feat-018 ✅, ADR-010: OTLP→Jaeger, Prometheus `/metrics`, спаны node/llm/sql, JSON-логи с trace_id, PII-фильтр |
| `apps/auth` (auth_service, auth_runtime, infrastructure/auth) | A | A | A | A | feat-030 ✅: argon2id→RS256-JWT cookie, JWKS, одинаковый отказ, rate-limit, `JwtAuthProvider` (alg=RS256) |
| `infra/gateway` (envoy.yaml, entrypoint, compose gateway) | A | A | A | A | feat-031 ✅: единственный published port, allow-list, `jwt_authn` по cookie, сервисы без портов |
| `apps/frontend` (frontend.py, frontend_view.py, frontend_runtime) | A | A | A | A | feat-029 ✅: FastAPI+NiceGUI, `/login` и `/`, серверная сессия-cookie, SSE-рендер, режим auth |
| `harness/` (scripts/, init.sh, Makefile) | A | A | A | A | S22/S23: двухфазный `guard-subagents.sh`, self-tests; S28: new-session/close-session; S30: import-linter + CI |
| `application/solve` (domain/solve, ports/tool, solve_action_parser, tool_catalog, tool_gateway, react_budget, composition/react_runtime) | A | A | A | A | S11004: типизированные `SolveAction`/`ToolObservation`/`SolveFinal` (safe-bound payload/message/truncated), парсер ровно одного tool call, каталог 6 инструментов (pydantic `extra="forbid"`, bare-таблица, зарезервированный `reason`, OpenAI specs), stateless `ToolGateway` (whitelist/права/бюджет/аудит `solve.tool`, ACL deny → `agent_audit` `acl_denied`), per-run `ReactBudget` + M1 (`tool_block_reason` для act текущей итерации); 127 unit-тестов на фейках + 1 writer-тест; `make check` 1565 passed / 151 skipped; ревью `2a92835..599c51b`+`efb0f88` (3 Important/5 Minor закрыты, BL-103). |
| `integration/` сборка ДЗ-05 (`hw-05/`) | A | A | A | A | S27: 5 живых сцен (happy-path, clarify/resume, retry, deny, degrade), фиксы console/checkpointer |
| `integration/` сборка ДЗ-06 (`hw-06/`) | A | A | A | A | S57: живые ok/budget/guard через Envoy, `metrics.txt`, отчёт eval, `query_trace`/17 спанов; `make check` 1237 passed |
| `docs/` (архитектурный пакет) | A | A | — | A | S36/S56/ADR-014: as-is/целевое, 14 ADR, схемы, prd/security/observability/er/RISKS синхронизированы; индексы сверены |
| `solution/` (реестр, сессии, беклог, `feature_list.json`) | B | A | — | A | S48 и плановые волны: реестр синхронен файлам, граф зависимостей и верификации фич поддерживаются; причина B — ручная синхронизация |
| `tests/eval` + `apps/eval_*` (датасет, верификатор, раннер, отчёт) | A | A | A | A | feat-032 ✅: 29 вопросов, детерминированный верификатор, метрики/diff/health-гейт, миграция 0015 и роль `agent_analytics` |

## How to Update

1. После завершения фичи оцените затронутый модуль по 4 измерениям (A/B/C/D).
2. Оценка C или D в любой колонке — кандидат на отдельную фичу в `feature_list.json`.
3. Итоговая приёмка — по rubric: [templates/evaluator-rubric.md](../templates/evaluator-rubric.md).
