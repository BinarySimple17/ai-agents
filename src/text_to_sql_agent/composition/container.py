"""Composition root — единственное место сборки зависимостей (AGENTS.md Boundaries).

S11006: исполняемый маршрут один — целевой FSM+ReAct (`build_target_fsm`) в
обёртках `SchemaFreshnessRunner → GraphSyncRunner → TraceFinalizerRunner`.
Старый V5 pipeline (`build_fsm_app`) в runtime не собирается и недоступен ни
по какому флагу/настройке (`AGENT_MODE` не вводится, D-065 R1/R10). Мёртвый
V5-код остаётся в репозитории до S11013; сервисы с живыми не-runtime
потребителями (`plan_joins_service` — демо, `resolve_access_service` — eval)
собираются, остальные старые узлы/сервисы — нет.

Подмена на фейк в тестах — через этот же корень: тесты передают свои
настройки/фейки (`llm`, `executor`, `permission_store`, `schema_snapshot_store`,
`graph_store`, `vector_store`, `budget_guard`, `checkpointer`) в `build_container`.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from text_to_sql_agent.application.ports.auth_provider import AuthProvider
from text_to_sql_agent.application.ports.budget_guard import BudgetGuard
from text_to_sql_agent.application.ports.catalog_revision import CatalogRevision
from text_to_sql_agent.application.ports.eval_metrics import EvalMetricsReader
from text_to_sql_agent.application.ports.llm_provider import LLMProvider
from text_to_sql_agent.application.ports.permission_store import PermissionStore
from text_to_sql_agent.application.ports.query_cost import QueryCostEstimator
from text_to_sql_agent.application.ports.schema_graph_store import SchemaGraphStore
from text_to_sql_agent.application.ports.schema_snapshot import SchemaSnapshotStore
from text_to_sql_agent.application.ports.sql_executor import SQLExecutor
from text_to_sql_agent.application.ports.tracer import Tracer
from text_to_sql_agent.application.ports.vector_store import VectorStore
from text_to_sql_agent.application.services.entity_resolver import EntityResolver
from text_to_sql_agent.application.services.plan_joins_service import PlanJoinsService
from text_to_sql_agent.application.services.resolve_access_service import ResolveAccessService
from text_to_sql_agent.application.use_cases.answer_question import AnswerQuestion
from text_to_sql_agent.composition.graph_sync_runner import GraphSyncRunner
from text_to_sql_agent.composition.react_runtime import TargetFsmRuntime, build_target_fsm
from text_to_sql_agent.composition.schema_freshness_runner import SchemaFreshnessRunner
from text_to_sql_agent.composition.trace_finalizer_runner import (
    RunFinalizer,
    TraceFinalizerRunner,
)
from text_to_sql_agent.config.settings import Settings, load_settings
from text_to_sql_agent.infrastructure.auth.jwt_auth import JwtAuthProvider
from text_to_sql_agent.infrastructure.cache.valkey_checkpointer import ValkeyCheckpointer
from text_to_sql_agent.infrastructure.graph.neo4j_graph_store import Neo4jGraphStore
from text_to_sql_agent.infrastructure.llm.openai_provider import OpenAIProvider
from text_to_sql_agent.infrastructure.memory.pgvector_store import PgVectorStore
from text_to_sql_agent.infrastructure.observability.composite_tracer import TeeTracer
from text_to_sql_agent.infrastructure.observability.console_tracer import ConsoleTracer
from text_to_sql_agent.infrastructure.observability.executor import InstrumentedSQLExecutor
from text_to_sql_agent.infrastructure.observability.jsonl_tracer import JsonlTracer
from text_to_sql_agent.infrastructure.observability.pg_eval_metrics_reader import (
    PgEvalMetricsReader,
)
from text_to_sql_agent.infrastructure.observability.pg_trace_writer import PgTraceWriter
from text_to_sql_agent.infrastructure.persistence.dev_token_auth import DevTokenAuth
from text_to_sql_agent.infrastructure.persistence.edge_proposal_store import PgEdgeProposalStore
from text_to_sql_agent.infrastructure.persistence.pg_catalog_revision import PgCatalogRevision
from text_to_sql_agent.infrastructure.persistence.pg_permission_store import PgPermissionStore
from text_to_sql_agent.infrastructure.persistence.pg_schema_snapshot_store import (
    PgSchemaSnapshotStore,
)
from text_to_sql_agent.infrastructure.persistence.postgres_executor import PostgresExecutor
from text_to_sql_agent.infrastructure.persistence.postgres_query_cost import (
    PostgresQueryCostEstimator,
)
from text_to_sql_agent.infrastructure.token_budget import TokenBudgetGuard
from text_to_sql_agent.orchestration.runner import LangGraphRunner


@dataclass(slots=True)
class Container:
    """Собранные зависимости приложения (целевой runtime S11006)."""

    settings: Settings
    llm: LLMProvider
    tracer: Tracer
    budget_guard: BudgetGuard
    executor: SQLExecutor
    # S11008/D-068 R1: отдельный read-only EXPLAIN-канал (без ANALYZE/строк).
    cost_estimator: QueryCostEstimator
    vector_store: VectorStore
    # Живой не-runtime потребитель — демо plan_joins (ADR-014:140, D-065 R10)
    plan_joins_service: PlanJoinsService
    graph_store: SchemaGraphStore
    edge_proposal_store: PgEdgeProposalStore
    auth_provider: AuthProvider
    # Права как публичный доступ CLI (S31 Task 3): снапшот прав прогона для
    # схемы промпта — ТЕ ЖЕ экземпляр и канал, что у тула и resolve_access
    permission_store: PermissionStore
    # Живой не-runtime потребитель — eval_run (список таблиц пользователя)
    resolve_access_service: ResolveAccessService
    # Снимок схемы в control (S11003): чтение/запись + живая ревизия business
    # под AGENT_RO_DSN; обёртка freshness — перед FSM-прогоном
    schema_snapshot_store: SchemaSnapshotStore
    catalog_revision: CatalogRevision
    # Писатель трейса (S49/feat-026, BL-021): None — DB-канал выключен Settings;
    # присутствие наружу — тесты wiring/интеграционные проверки
    trace_writer: PgTraceWriter | None
    # Сессии interrupt (S08, ruling R2): ValkeyCheckpointer в проде;
    # MemorySaver/фейк в тестах — контракт сейвера задан LangGraph (Any)
    checkpointer: Any
    # Целевой ReAct-контур (S11006): каталог, шлюз и скомпилированный граф
    target_fsm: TargetFsmRuntime
    fsm_runner: LangGraphRunner
    answer_question: AnswerQuestion
    # Читатель метрик eval-отчёта (S55/feat-032): None — DSN agent_analytics не
    # задан; раннер eval-сета требует его наличие (отчёт без трейса неполон).
    eval_metrics_reader: EvalMetricsReader | None = None

    def close(self) -> None:
        """Закрыть долгоживущие ресурсы (S50: lifespan `agent-api`; CLI — руками).

        Neo4j-драйвер и пул сессий Valkey держат соединения; PG-адаптеры
        коннектятся на вызов и закрытия не требуют; LLM-адаптер держит
        httpx-пул клиента шлюза (S50, ревью). Best-effort: закрытие одного
        ресурса не мешает закрыть остальные.
        """
        for resource in (self.graph_store, self.checkpointer, self.llm):
            close = getattr(resource, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    continue


def _build_auth_provider(settings: Settings) -> AuthProvider:
    """Адаптер identity: `dev` (dev-токены) или `jwt` (подпись сервиса auth).

    S53/feat-030, рулинг R3 ARCH-GATE: агент — resource server, проверка до
    запуска графа. `jwt` без публичного ключа — отказ сборки: контур входа не
    должен тихо ослабнуть до dev.
    """
    if settings.auth_provider == "dev":
        return DevTokenAuth(settings.dev_token_map)
    public_key_path = settings.auth_jwt_public_key_path
    if public_key_path is None:
        raise ValueError(
            "AUTH_PROVIDER=jwt без AUTH_JWT_PUBLIC_KEY_PATH — отказ сборки "
            "(ключи создаются `make auth-keys`, R5 ARCH-GATE S53)"
        )
    return JwtAuthProvider.from_public_key_file(
        Path(public_key_path),
        algorithm=settings.auth_jwt_algorithm,
        issuer=settings.auth_jwt_issuer,
        audience=settings.auth_jwt_audience,
    )


def build_container(
    settings: Settings | None = None,
    *,
    console_trace: bool = False,
    knowledge_writer: bool = False,
    rrf_alpha_dense: float | None = None,
    permission_store: PermissionStore | None = None,
    schema_snapshot_store: SchemaSnapshotStore | None = None,
    catalog_revision: CatalogRevision | None = None,
    checkpointer: object | None = None,
    executor: SQLExecutor | None = None,
    cost_estimator: QueryCostEstimator | None = None,
    tracer_sink: Tracer | None = None,
    tracer_sinks: Sequence[Tracer] = (),
    run_finalizers: Sequence[RunFinalizer] = (),
    llm: LLMProvider | None = None,
    vector_store: VectorStore | None = None,
    graph_store: SchemaGraphStore | None = None,
    budget_guard: BudgetGuard | None = None,
) -> Container:
    """Дефолтная сборка; `settings=None` → fail-fast чтение окружения.

    `console_trace=True` — этапы работы агента дублируются в stderr (ConsoleTracer,
    BL-004/D-022); JSONL-персистентность включена всегда. `knowledge_writer=True` —
    только офлайн-индексатор (make index-knowledge) и refresh-job админ-контура
    (S11028, одноразовый контейнер шага index-knowledge): runtime-контур /ask не
    держит сервисный DSN записи в память знаний (ruling W1, ревью S06 Important-2).
    `checkpointer` — сессии interrupt-механики (S08/feat-008, ruling R2 ARCH-GATE):
    None → ValkeyCheckpointer (TTL из Settings); тот же экземпляр получает
    целевой граф (R2 S11006) — `session_owner`/`resume` работают поверх него.
    Инъекции `llm`/`executor`/`permission_store`/`schema_snapshot_store`/
    `graph_store`/`vector_store`/`budget_guard` — юнит-тесты и scripted e2e без
    инфры/LLM (S00 правило 7) — попадают в целевой runtime. В eval-контуре
    `executor` — eval-only `RecordingSQLExecutor` (S11011/D-072 R1):
    `build_eval_process` передаёт его сюда до сборки инструментов; `Container`
    ссылку на рекордер не держит.

    `tracer_sinks` — дополнительные приёмники событий (S18: OTel-спаны и
    JSON-логи) в порядке цепочки; `run_finalizers` — приёмники снимка
    терминального state (S18: закрытие корневого спана) — обёртка раннера
    ставится при наличии любого финализатора (R1 ARCH-GATE S18).
    """
    settings = settings or load_settings()
    base_tracer: Tracer = JsonlTracer(settings.trace_jsonl_path)
    if console_trace:
        base_tracer = TeeTracer(base_tracer, ConsoleTracer())
    # Читатель метрик eval-отчёта (S55/feat-032, миграция 0015): отдельная
    # read-only роль аналитического слоя; пустой DSN — канал выключен (отчёт
    # без трейса собирается, раннер eval-сета явно требует читателя).
    analytics_dsn = settings.agent_analytics_dsn.strip()
    eval_metrics_reader: EvalMetricsReader | None = (
        PgEvalMetricsReader(analytics_dsn) if analytics_dsn else None
    )
    # Писатель query_trace/agent_audit (S49/feat-026): второй sink порта Tracer
    # рядом с JSONL-персистентностью (BL-021). События — через TeeTracer, PII-поля
    # строки — снимком терминального state через composition-обёртку раннера;
    # сбой записи уходит в base_tracer событием trace_write_failed (fail-open).
    trace_writer: PgTraceWriter | None = None
    tracer: Tracer = base_tracer
    if settings.trace_db_enabled:
        trace_writer = PgTraceWriter(
            settings.agent_trace_dsn.get_secret_value(), fallback_tracer=base_tracer
        )
        tracer = TeeTracer(base_tracer, trace_writer)
    # Порядок важен: OTel-sink открывает корневой спан до JSON-лога, иначе первое
    # событие прогона (`agent.start`) осталось бы без trace_id (R3).
    for sink in tracer_sinks:
        tracer = TeeTracer(tracer, sink)
    # HTTP-вход (S50/feat-027, ADR-012): sink-трейсер SSE — последний приёмник
    # цепочки; очередь привязывается на время прогона (SseSinkTracer.bind).
    if tracer_sink is not None:
        tracer = TeeTracer(tracer, tracer_sink)
    llm = llm or OpenAIProvider(settings, tracer=tracer)
    # BudgetGuard (S15/feat-015, ruling R4 ARCH-GATE): read-side снапшот над
    # резидентным аккумулятором адаптера S03 — порт не расширяет LLMProvider;
    # исключение ДО вызова поднимает адаптер, кап-гвард рёбер — llm_guard.
    # S11006: единственный источник ₽ и для solve-узлов (budget_used/cost_rub);
    # фейковый LLM без budget_used_rub получает 0.0 (тесты инъектируют гвард).
    budget_guard = budget_guard or TokenBudgetGuard(
        cap_rub=settings.budget_per_request_rub,
        spent_getter=lambda: float(getattr(llm, "budget_used_rub", 0.0)),
        resetter=llm.reset_request_budget,
    )
    # Канал SQL — строго AGENT_RO_DSN (security §2.1); сервисный POSTGRES_DSN — не здесь.
    # Обёртка S18 эмитит событие `sql.query` (текст SQL в телеметрию не идёт);
    # `ping`/прочие методы делегируются адаптеру (`__getattr__`) — readiness S50.
    executor = executor or PostgresExecutor(settings.agent_ro_dsn.get_secret_value())
    executor = InstrumentedSQLExecutor(executor, tracer=tracer)
    # S11008/D-068 R1: EXPLAIN-оценка — отдельный порт/адаптер на том же
    # AGENT_RO_DSN (общая read-only преамбула second-lock), не SQLExecutor.
    cost_estimator = cost_estimator or PostgresQueryCostEstimator(
        settings.agent_ro_dsn.get_secret_value()
    )
    # Векторная память (S06/S26): поиск — agent_planner (c4-l2 v1.8 «пул agent_planner:
    # retrieval»); write_dsn (сервисный) — только офлайн-индексация
    # make index-knowledge; runtime-роли в память знаний не пишут (ruling W1).
    # expected_model_version (BL-009 M3): смена эмбеддера до пересборки — строки
    # чужого векторного пространства не смешиваются с текущим (Task 5 S26).
    # rrf_alpha_dense — вес dense-ноги RRF: None = канон D-026 доп. 6 (0.5); явное
    # значение — для измерительных контуров (bench: α=1.0 = pure dense, I3 ревью —
    # адаптер собирается ТОЛЬКО здесь, не в apps)
    if vector_store is None:
        vector_store_kwargs = (
            {}
            if rrf_alpha_dense is None
            else {
                "rrf_alpha_dense": rrf_alpha_dense,
            }
        )
        vector_store = PgVectorStore(
            settings.agent_planner_dsn,
            write_dsn=settings.postgres_dsn.get_secret_value() if knowledge_writer else None,
            expected_model_version=settings.embedding_model,
            **vector_store_kwargs,
        )
    # Графовая память (S07): Neo4j — только топология, реестр/семантика — PG.
    # Чтение реестра — agent_planner (BL-003 п.3: GRANT SELECT на вьюху active
    # из миграции 0002; registry_writer без SELECT не трогается, роль синка
    # не вводится — наименьшие привилегии, один read-путь с рантаймом).
    if graph_store is None:
        graph_store = Neo4jGraphStore(
            settings.neo4j_uri,
            settings.neo4j_user,
            settings.neo4j_password.get_secret_value(),
            planner_dsn=settings.agent_planner_dsn,
        )
    # Очередь заявок (S09 Task 4): запись — INSERT-only под agent_planner
    # (миграция 0009, ruling Q1 ARCH-GATE S09); append-only через отсутствие
    # UPDATE/DELETE/SELECT-грантов.
    edge_proposal_store = PgEdgeProposalStore(settings.agent_planner_dsn)
    # Права и identity (S05/feat-005): чтение настроек — agent_planner (гранты
    # SELECT 0002:80-83, ruling R1 ARCH-GATE S05); инъекция фейка — юнит-тесты
    # wiring (прецедент rrf_alpha_dense). Identity — DevTokenAuth из Settings
    # (ruling R4: verify в точке входа, сырой user_id не проходит).
    permission_store = permission_store or PgPermissionStore(settings.agent_planner_dsn)
    # Снимок схемы (S11003): адаптеры соединяются на вызов, не на сборке;
    # запись снимка — только офлайн ingest (composition.schema_ingest) через
    # сервисный POSTGRES_DSN, здесь read/проба для runtime-проверки свежести.
    schema_snapshot_store = schema_snapshot_store or PgSchemaSnapshotStore(
        settings.agent_planner_dsn
    )
    catalog_revision = catalog_revision or PgCatalogRevision(
        settings.agent_ro_dsn.get_secret_value()
    )
    # Демо plan_joins (ADR-014:140) — единственный живой не-runtime потребитель
    # старого сервиса; старые узлы/`node_overrides` не собираются (R10).
    plan_joins_service = PlanJoinsService(
        llm=llm,
        vector_store=vector_store,
        graph_store=graph_store,
        edge_proposals=edge_proposal_store,
        budget_remaining_roubles=budget_guard.remaining_rub,
        entity_resolver=EntityResolver(),
        table_metadata=permission_store.table_metadata,
    )
    resolve_access_service = ResolveAccessService(permission_store)
    # Identity (S05 + S53): адаптер выбирается настройкой AUTH_PROVIDER; jwt без
    # публичного ключа — отказ сборки, тихого отката в dev нет (R3/R5 S53).
    auth_provider = _build_auth_provider(settings)
    # Сессии interrupt (S08, ruling R2 ARCH-GATE): Valkey + TTL из Settings;
    # инъекция фейка/MemorySaver — юнит-тесты без инфры (S00 правило 7).
    # S11006/R2: тот же экземпляр передаётся целевому графу.
    checkpointer = checkpointer or ValkeyCheckpointer(
        settings.valkey_url, ttl_s=settings.clarify_session_ttl_s
    )
    # Единственный исполняемый маршрут (S11006, ADR-014 §4.6, D-065 R1/R10):
    # целевой ReAct-граф; старый V5 pipeline не собирается и не выбирается.
    target_fsm = build_target_fsm(
        settings=settings,
        permission_store=permission_store,
        snapshot_store=schema_snapshot_store,
        vector_store=vector_store,
        graph_store=graph_store,
        executor=executor,
        llm=llm,
        budget_guard=budget_guard,
        tracer=tracer,
        checkpointer=checkpointer,
        resolve_access_service=resolve_access_service,
        cost_estimator=cost_estimator,
    )
    fsm_runner = LangGraphRunner(
        target_fsm.app,
        deadline_s=settings.fsm_deadline_s,
        recursion_limit=settings.fsm_recursion_limit,
        tracer=tracer,
    )
    # Свежесть снимка схемы (S11003) — перед прогоном: живой fingerprint
    # business-схемы vs revision_hash снимка; stale/нет снимка/недоступна →
    # терминальный fail с командой make refresh-schema (fail-closed, S00-8, S11014).
    graph_runner: Any = SchemaFreshnessRunner(
        fsm_runner, schema_snapshot_store, catalog_revision, tracer=tracer
    )
    # Сверка ревизий графа на старте прогона (S35, ADR-006 §4.3): обёртка в
    # composition — слой приложения о графовой памяти не знает; сбой синка —
    # честный fail-исход, не прогон по устаревшему снимку (S00-8).
    graph_runner = GraphSyncRunner(graph_runner, graph_store, tracer=tracer)
    # Финализаторы — снаружи синка: терминал пишется и на fail синка/свежести (до FSM).
    # Список (R1): строка query_trace (S49) + закрытие корневого спана (S18).
    finalizers: list[RunFinalizer] = [*run_finalizers]
    if trace_writer is not None:
        finalizers.insert(0, trace_writer)
    if finalizers:
        # BL-073.4/S63 I-1: retention памяти пауз = 2× TTL чекпоинта — identity
        # нужна позднему resume уже ПОСЛЕ истечения чекпоинта (S49 I2).
        graph_runner = TraceFinalizerRunner(
            graph_runner, *finalizers, checkpoint_ttl_s=float(settings.clarify_session_ttl_s)
        )
    answer_question = AnswerQuestion(runner=graph_runner, llm=llm)
    return Container(
        settings=settings,
        llm=llm,
        tracer=tracer,
        budget_guard=budget_guard,
        executor=executor,
        cost_estimator=cost_estimator,
        vector_store=vector_store,
        plan_joins_service=plan_joins_service,
        graph_store=graph_store,
        edge_proposal_store=edge_proposal_store,
        auth_provider=auth_provider,
        permission_store=permission_store,
        resolve_access_service=resolve_access_service,
        schema_snapshot_store=schema_snapshot_store,
        catalog_revision=catalog_revision,
        checkpointer=checkpointer,
        target_fsm=target_fsm,
        fsm_runner=fsm_runner,
        trace_writer=trace_writer,
        answer_question=answer_question,
        eval_metrics_reader=eval_metrics_reader,
    )
