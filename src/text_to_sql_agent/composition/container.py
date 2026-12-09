"""Composition root — единственное место сборки зависимостей (AGENTS.md Boundaries).

Подмена на фейк в тестах — через этот же корень: тесты строят свои `Settings`
и передают их в `build_container`, либо собирают компоненты напрямую
(юнит-тесты адаптера инжектируют мок-клиент в `OpenAIProvider`).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from text_to_sql_agent.application.ports.auth_provider import AuthProvider
from text_to_sql_agent.application.ports.budget_guard import BudgetGuard
from text_to_sql_agent.application.ports.catalog_revision import CatalogRevision
from text_to_sql_agent.application.ports.columns_catalog import ColumnsCatalog
from text_to_sql_agent.application.ports.eval_metrics import EvalMetricsReader
from text_to_sql_agent.application.ports.llm_provider import LLMProvider
from text_to_sql_agent.application.ports.permission_store import DEFAULT_DS_ID, PermissionStore
from text_to_sql_agent.application.ports.sql_executor import SQLExecutor
from text_to_sql_agent.application.ports.tracer import Tracer
from text_to_sql_agent.application.services.build_skeleton_node import make_build_skeleton_node
from text_to_sql_agent.application.services.clarify_node import make_clarify_node
from text_to_sql_agent.application.services.clarify_service import ClarifyService
from text_to_sql_agent.application.services.compact_result_node import make_compact_result_node
from text_to_sql_agent.application.services.degrade_node import make_degrade_node
from text_to_sql_agent.application.services.degrade_service import DegradeService
from text_to_sql_agent.application.services.diagnose_error_node import make_diagnose_error_node
from text_to_sql_agent.application.services.diagnose_error_service import DiagnoseService
from text_to_sql_agent.application.services.execute_sql_node import make_execute_sql_node
from text_to_sql_agent.application.services.generate_sql_node import make_generate_sql_node
from text_to_sql_agent.application.services.generate_sql_service import GenerateSqlService
from text_to_sql_agent.application.services.interpret_result_node import make_interpret_result_node
from text_to_sql_agent.application.services.interpret_result_service import InterpretService
from text_to_sql_agent.application.services.plan_joins_node import make_plan_joins_node
from text_to_sql_agent.application.services.plan_joins_service import PlanJoinsService
from text_to_sql_agent.application.services.resolve_access_node import make_resolve_access_node
from text_to_sql_agent.application.services.resolve_access_service import ResolveAccessService
from text_to_sql_agent.application.services.validate_sql_node import make_validate_sql_node
from text_to_sql_agent.application.services.validate_sql_service import ValidateSqlService
from text_to_sql_agent.application.use_cases.answer_question import AnswerQuestion
from text_to_sql_agent.composition.capability import (
    CapabilityMonitor,
    CapabilityProbe,
    shutdown_join_bound_s,
)
from text_to_sql_agent.composition.graph_sync_runner import GraphSyncRunner
from text_to_sql_agent.composition.source_freshness import (
    PgSourceFreshnessProbe,
    SourceFreshnessMonitor,
)
from text_to_sql_agent.composition.trace_finalizer_runner import (
    RunFinalizer,
    TraceFinalizerRunner,
)
from text_to_sql_agent.config.settings import Settings, load_settings
from text_to_sql_agent.domain.sql_validation import PUBLIC_SCHEMA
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
from text_to_sql_agent.infrastructure.persistence.pg_capability_probe import PgCapabilityProbe
from text_to_sql_agent.infrastructure.persistence.pg_permission_store import PgPermissionStore
from text_to_sql_agent.infrastructure.persistence.postgres_executor import PostgresExecutor
from text_to_sql_agent.infrastructure.persistence.snapshot_columns_catalog import (
    PgSnapshotCatalogReader,
    SnapshotCatalogCache,
)
from text_to_sql_agent.infrastructure.persistence.source_introspector import PgSourceIntrospector
from text_to_sql_agent.infrastructure.token_budget import TokenBudgetGuard
from text_to_sql_agent.orchestration.interrupt_gate import LangGraphInterruptGate
from text_to_sql_agent.orchestration.routing import FSMGuardCaps
from text_to_sql_agent.orchestration.runner import LangGraphRunner, build_fsm_runner


@dataclass(slots=True)
class Container:
    """Собранные зависимости приложения (наполняется по мере сессий)."""

    settings: Settings
    llm: LLMProvider
    tracer: Tracer
    budget_guard: BudgetGuard
    executor: SQLExecutor
    vector_store: PgVectorStore
    graph_store: Neo4jGraphStore
    edge_proposal_store: PgEdgeProposalStore
    plan_joins_service: PlanJoinsService
    generate_sql_service: GenerateSqlService
    validate_sql_service: ValidateSqlService
    clarify_service: ClarifyService
    diagnose_service: DiagnoseService
    interpret_service: InterpretService
    degrade_service: DegradeService
    auth_provider: AuthProvider
    # Права как публичный доступ CLI (S31 Task 3): снапшот прав прогона для
    # схемы промпта — ТЕ ЖЕ экземпляр и канал, что у тула и resolve_access
    permission_store: PermissionStore
    # Ревизия каталога мира (S81/BL-067 2.6, R1): ревизия текущего снимка
    # control plane (ключ A-lite); те же данные — из снимка, не live-интроспекция
    catalog_revision: CatalogRevision
    # Интроспекция колонок (S81/BL-067 2.6, R1/R5): тот же снимковый адаптер с
    # A-lite кэшем — каталог и ревизия читают один срез (ключ — ревизия снимка)
    columns_catalog: ColumnsCatalog
    # Capability-check источника (S76/BL-067 1.5, R1): проба — инфраструктурный
    # адаптер (data-канал), координатор — composition (поток/события/гейт)
    capability_probe: CapabilityProbe
    capability_monitor: CapabilityMonitor
    # S82/BL-067 2.8: свежесть снимка каталога — тот же шов composition, гейт
    # прогона/readyz до LLM/SQL (R2/R3); старт/остановка — AppRuntime.
    source_freshness_monitor: SourceFreshnessMonitor
    resolve_access_service: ResolveAccessService
    # Писатель трейса (S49/feat-026, BL-021): None — DB-канал выключен Settings;
    # присутствие наружу — тесты wiring/интеграционные проверки
    trace_writer: PgTraceWriter | None
    # Сессии interrupt (S08, ruling R2): ValkeyCheckpointer в проде;
    # MemorySaver/фейк в тестах — контракт сейвера задан LangGraph (Any)
    checkpointer: Any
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
    catalog_revision: CatalogRevision | None = None,
    columns_catalog: ColumnsCatalog | None = None,
    capability_probe: CapabilityProbe | None = None,
    checkpointer: object | None = None,
    clarify_service: ClarifyService | None = None,
    diagnose_service: DiagnoseService | None = None,
    interpret_service: InterpretService | None = None,
    degrade_service: DegradeService | None = None,
    plan_joins_service: PlanJoinsService | None = None,
    generate_sql_service: GenerateSqlService | None = None,
    validate_sql_service: ValidateSqlService | None = None,
    executor: SQLExecutor | None = None,
    tracer_sink: Tracer | None = None,
    tracer_sinks: Sequence[Tracer] = (),
    run_finalizers: Sequence[RunFinalizer] = (),
) -> Container:
    """Дефолтная сборка; `settings=None` → fail-fast чтение окружения.

    `console_trace=True` — этапы работы агента дублируются в stderr (ConsoleTracer,
    BL-004/D-022); JSONL-персистентность включена всегда. `knowledge_writer=True` —
    только офлайн-индексатор (make index-knowledge): runtime-контур не держит
    сервисный DSN записи в память знаний (ruling W1, ревью S06 Important-2).
    `checkpointer` — сессии interrupt-механики (S08/feat-008, ruling R2 ARCH-GATE):
    None → ValkeyCheckpointer (TTL из Settings); инъекция фейка — юнит-тесты без
    инфры (S00 правило 7, прецедент permission_store). `clarify_service` /
    `plan_joins_service` / `generate_sql_service` / `validate_sql_service` —
    инъекции скриптовых сервисов юнит-тестов wiring и integration-прогонов без
    LLM (S00 правило 7 — LLM в тестах только моки; реальный контур собирает
    сервисы со швом бюджета Q7). `executor` — инъекция SQLExecutor (S14: узел
    execute_sql в FSM — юнит-тесты без БД; None → PostgresExecutor agent_ro).
    `catalog_revision` — инъекция фейка ревизии каталога (S81/BL-067 2.6; None →
    `SnapshotCatalogCache`: ревизия текущего снимка control plane под planner-DSN).
    `columns_catalog` — инъекция фейка интроспекции колонок (S81/BL-067 2.6;
    None → тот же `SnapshotCatalogCache` с A-lite кэшем по ревизии снимка).
    `capability_probe` — инъекция фейка пробы способностей источника (S76/BL-067
    1.5; None → PgCapabilityProbe: data-канал agent_ro, allowlist — planner/control).

    `tracer_sinks` — дополнительные приёмники событий (S18: OTel-спаны и
    JSON-логи) в порядке цепочки; `run_finalizers` — приёмники снимка
    терминального state (S18: закрытие корневого спана) — обёртка раннера
    ставится при наличии любого финализатора (R1 ARCH-GATE S18).
    """
    settings = settings or load_settings()
    # Схема мира — скаляр из Settings (canon-check S70): валидатор и права прочтут
    # X.t, а исполнитель (agent_ro, search_path=public, таблицы без квалификации) —
    # public.t. До волны, квалифицирующей исполнителя, непубличное значение — отказ
    # сборки (прецедент auth: тихого отката нет).
    if settings.world_schema != PUBLIC_SCHEMA:
        raise ValueError(
            f"WORLD_SCHEMA={settings.world_schema!r}: исполнитель SQL пока не квалифицирует "
            "таблицы и не выставляет search_path — непубличная схема требует волны, "
            "меняющей исполнителя (canon-check S70)"
        )
    base_tracer: Tracer = JsonlTracer(settings.trace_jsonl_path)
    if console_trace:
        base_tracer = TeeTracer(base_tracer, ConsoleTracer())
    # Читатель метрик eval-отчёта (S55/feat-032, миграция 0015): отдельная
    # read-only роль аналитического слоя; пустой DSN — канал выключен (отчёт
    # без трейса собирается, раннер eval-сета явно требует читателя).
    analytics_dsn = settings.agent_analytics_dsn.get_secret_value().strip()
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
    llm = OpenAIProvider(settings, tracer=tracer)
    # BudgetGuard (S15/feat-015, ruling R4 ARCH-GATE): read-side снапшот над
    # резидентным аккумулятором адаптера S03 — порт не расширяет LLMProvider;
    # исключение ДО вызова поднимает адаптер, кап-гвард рёбер — llm_guard
    budget_guard = TokenBudgetGuard(
        cap_rub=settings.budget_per_request_rub,
        spent_getter=lambda: llm.budget_used_rub,
        resetter=llm.reset_request_budget,
    )
    # Канал SQL — строго AGENT_RO_DSN (security §2.1); сервисный POSTGRES_DSN — не здесь.
    # Обёртка S18 эмитит событие `sql.query` (текст SQL в телеметрию не идёт);
    # `ping`/прочие методы делегируются адаптеру (`__getattr__`) — readiness S50.
    executor = executor or PostgresExecutor(settings.agent_ro_dsn.get_secret_value())
    executor = InstrumentedSQLExecutor(executor, tracer=tracer)
    # Векторная память (S06/S26): поиск — agent_planner (c4-l2 v1.8 «пул agent_planner:
    # retrieval»); write_dsn (сервисный) — только офлайн-индексация
    # make index-knowledge; runtime-роли в память знаний не пишут (ruling W1).
    # expected_model_version (BL-009 M3): смена эмбеддера до пересборки — строки
    # чужого векторного пространства не смешиваются с текущим (Task 5 S26).
    # rrf_alpha_dense — вес dense-ноги RRF: None = канон D-026 (0.9); явное
    # значение — для измерительных контуров (bench: α=1.0 = pure dense, I3 ревью —
    # адаптер собирается ТОЛЬКО здесь, не в apps)
    vector_store_kwargs = (
        {}
        if rrf_alpha_dense is None
        else {
            "rrf_alpha_dense": rrf_alpha_dense,
        }
    )
    vector_store = PgVectorStore(
        settings.agent_planner_dsn.get_secret_value(),
        write_dsn=settings.postgres_dsn.get_secret_value() if knowledge_writer else None,
        expected_model_version=settings.embedding_model,
        **vector_store_kwargs,
    )
    # Графовая память (S07): Neo4j — только топология, реестр/семантика — PG.
    # Чтение реестра — agent_planner (BL-003 п.3: GRANT SELECT на вьюху active
    # из миграции 0002; registry_writer без SELECT не трогается, роль синка
    # не вводится — наименьшие привилегии, один read-путь с рантаймом).
    graph_store = Neo4jGraphStore(
        settings.neo4j_uri,
        settings.neo4j_user,
        settings.neo4j_password.get_secret_value(),
        planner_dsn=settings.agent_planner_dsn.get_secret_value(),
    )
    # Очередь заявок (S09 Task 4): запись — INSERT-only под agent_planner
    # (миграция 0009, ruling Q1 ARCH-GATE S09); append-only через отсутствие
    # UPDATE/DELETE/SELECT-грантов.
    edge_proposal_store = PgEdgeProposalStore(settings.agent_planner_dsn.get_secret_value())
    # Узел plan_joins (S09 сервис, подключение к FSM — S10/feat-010): retrieval +
    # граф + ранжирование. Шов бюджета (ruling Q7 S09) переведён на порт
    # BudgetGuard (S15/BL-015): тот же Callable, источник — снапшот прогона.
    if plan_joins_service is None:
        plan_joins_service = PlanJoinsService(
            llm=llm,
            vector_store=vector_store,
            graph_store=graph_store,
            edge_proposals=edge_proposal_store,
            budget_remaining_roubles=budget_guard.remaining_rub,
        )
    # Узел generate_sql (S10/feat-010): наполнение скелета deepseek/mid; ретраи
    # M1 с эскалацией mid→strong при остатке с резервом (ruling R7 ARCH-GATE —
    # тот же шов бюджета, что у plan_joins/clarify)
    if generate_sql_service is None:
        generate_sql_service = GenerateSqlService(
            llm=llm,
            vector_store=vector_store,
            budget_remaining_roubles=budget_guard.remaining_rub,
        )
    # Права и identity (S05/feat-005): чтение настроек — agent_planner (гранты
    # SELECT 0002:80-83, ruling R1 ARCH-GATE S05); инъекция фейка — юнит-тесты
    # wiring (прецедент rrf_alpha_dense). Identity — DevTokenAuth из Settings
    # (ruling R4: verify в точке входа, сырой user_id не проходит).
    permission_store = permission_store or PgPermissionStore(
        settings.agent_planner_dsn.get_secret_value(), world_schema=settings.world_schema
    )
    # Каталог и ревизия мира (S81/BL-067 2.6, R1/R2/R5): единственный источник —
    # текущий снимок control plane под planner-DSN (SELECT на agent_source_* уже
    # грантован); A-lite кэш по ревизии снимка — один экземпляр на оба порта.
    snapshot_reader = PgSnapshotCatalogReader(
        settings.agent_planner_dsn.get_secret_value(),
        world_schema=settings.world_schema,
        ds_id=DEFAULT_DS_ID,
    )
    snapshot_catalog = SnapshotCatalogCache(snapshot_reader, tracer=tracer)
    catalog_revision = catalog_revision or snapshot_catalog
    columns_catalog = columns_catalog or snapshot_catalog
    # Свежесть снимка каталога (S82/BL-067 2.8, R1/R2/R6): тот же planner-канал
    # для заголовка/реестра и интроспектор S78 под agent_ro для живой ревизии;
    # порог — Settings, ритм — тот же, что capability-check (метаданные/права).
    source_freshness_monitor = SourceFreshnessMonitor(
        PgSourceFreshnessProbe(
            store=permission_store,
            reader=snapshot_reader,
            introspector=PgSourceIntrospector(
                settings.agent_ro_dsn.get_secret_value(),
                statement_timeout_s=settings.capability_check_timeout_s,
            ),
            world_schema=settings.world_schema,
            max_age_s=settings.source_snapshot_max_age_s,
            ds_id=DEFAULT_DS_ID,
        ),
        tracer,
        interval_s=settings.capability_check_interval_s,
    )
    # Capability-check (S76/BL-067 1.5, R1/R6): data-канал — agent_ro, allowlist —
    # реестр на control (planner); проба «как видит исполнитель», не сервисный DSN.
    capability_probe = capability_probe or PgCapabilityProbe(
        settings.agent_ro_dsn.get_secret_value(),
        allowlist_provider=permission_store.data_catalog,
        world_schema=settings.world_schema,
        statement_timeout_s=settings.capability_check_timeout_s,
    )
    capability_monitor = CapabilityMonitor(
        capability_probe,
        tracer,
        enabled=settings.capability_check_enabled,
        interval_s=settings.capability_check_interval_s,
        # BL-097(1): предел ожидания stop() выводится из bound'а пробы Settings.
        shutdown_join_timeout_s=shutdown_join_bound_s(settings.capability_check_timeout_s),
    )
    resolve_access_service = ResolveAccessService(permission_store)
    # Identity (S05 + S53): адаптер выбирается настройкой AUTH_PROVIDER; jwt без
    # публичного ключа — отказ сборки, тихого отката в dev нет (R3/R5 S53).
    auth_provider = _build_auth_provider(settings)
    # Рубеж безопасности (S11/feat-011): валидация детерминированная (БЕЗ LLM);
    # каталог мира — тот же PermissionStore (data_catalog, SoT agent_data_sources
    # — BL-009) на каждый запрос, инъекция фейка — юнит-тесты wiring
    if validate_sql_service is None:
        validate_sql_service = ValidateSqlService()
    # Узел clarify (S08/feat-008): классификация однозначности + interrupt-
    # механика. Шов бюджета — ruling Q7 (переведён на порт BudgetGuard, S15).
    if clarify_service is None:
        clarify_service = ClarifyService(
            llm=llm,
            vector_store=vector_store,
            budget_remaining_roubles=budget_guard.remaining_rub,
        )
    # Разбор ошибок (S14/feat-014): qwen/cheap + futile-классы без LLM (ADR-005);
    # шов бюджета — ruling Q7 (тот же, что plan_joins/clarify/generate_sql);
    # S33: шов каталога колонок (semantics-подсказка из фактических колонок мира)
    if diagnose_service is None:
        diagnose_service = DiagnoseService(
            llm=llm,
            budget_remaining_roubles=budget_guard.remaining_rub,
            columns_catalog=columns_catalog.columns_catalog,
        )
    # Финальный контур (S15/feat-015): compact_result — код; interpret_result —
    # strong по компакту (final_answer + ₽-снапшот guard'а R6); degrade — отказ
    # бизнес-понятиями (mid + санитайзер R1). Инъекции — юнит-тесты wiring
    if interpret_service is None:
        interpret_service = InterpretService(llm=llm)
    if degrade_service is None:
        degrade_service = DegradeService(llm=llm)
    # Сессии interrupt (S08, ruling R2 ARCH-GATE): Valkey + TTL из Settings;
    # инъекция фейка/MemorySaver — юнит-тесты без инфры (S00 правило 7)
    checkpointer = checkpointer or ValkeyCheckpointer(
        settings.valkey_url, ttl_s=settings.clarify_session_ttl_s
    )
    # FSM-каркас (S04/feat-004): граф на заглушках-транзитах; содержательные
    # сервисы подменяются в последующих сессиях вехи V4 (S05/S08/S10/S11/S14/S15)
    # — сборка остаётся здесь (composition — единственное место сборки). Гвард
    # глобальных капов — из Settings (≤ 8 вызовов / ≤ 2 ₽), дедлайн и
    # recursion_limit раннер берёт из Settings (комментарии «почему» — там же).
    fsm_runner = build_fsm_runner(
        tracer=tracer,
        caps=FSMGuardCaps(
            max_llm_calls=settings.fsm_max_llm_calls,
            budget_rub=settings.budget_per_request_rub,
        ),
        checkpointer=checkpointer,
        deadline_s=settings.fsm_deadline_s,
        recursion_limit=settings.fsm_recursion_limit,
        # S05/feat-005: resolve_access — содержательный узел (права из настроек);
        # S08/feat-008: clarify — классификация + interrupt (шлюз-адаптер —
        # orchestration, ruling R2); S10/feat-010: plan_joins (сервис S09) →
        # build_skeleton (код) → generate_sql (наполнение mid); S11/feat-011:
        # validate_sql — рубеж безопасности (детерминированный, без LLM);
        # заглушки остаются для юнит-тестов каркаса (test_graph строит граф сам)
        node_overrides={
            "resolve_access": make_resolve_access_node(resolve_access_service, tracer=tracer),
            # BL-082 (R6 S15): ₽-снапшот — во всех LLM-узлах: llm_guard ребра
            # видит кап, сработавший внутри узла, и даёт terminal_budget_stop
            "clarify": make_clarify_node(
                clarify_service, LangGraphInterruptGate(), budget_guard=budget_guard, tracer=tracer
            ),
            "plan_joins": make_plan_joins_node(
                plan_joins_service, budget_guard=budget_guard, tracer=tracer
            ),
            "build_skeleton": make_build_skeleton_node(tracer=tracer),
            "generate_sql": make_generate_sql_node(
                generate_sql_service, budget_guard=budget_guard, tracer=tracer
            ),
            # S14/feat-014: execute_sql — исполнение S13 + probe COUNT при 0 строк
            # (маршрут — routing.route_execute_sql: дефект → degrade, ошибка →
            # diagnose_error, потерянный джойн → diagnose_error, пусто → compact_result)
            "execute_sql": make_execute_sql_node(executor, tracer=tracer),
            # S14/feat-014: diagnose_error — разбор + назначение ретрая генератору
            # (диагноз qwen/cheap; futile-классы — код без LLM; замыкает цикл
            # самокоррекции ADR-002 §4: generate → validate → execute → diagnose → generate)
            "diagnose_error": make_diagnose_error_node(
                diagnose_service, budget_guard=budget_guard, tracer=tracer
            ),
            # S15/feat-015: компакт (код) → объяснение (strong) → done; отказ
            # правами — degrade (формулировка mid + шаблон-fallback) → degrade-
            # терминал; ₽-снапшот budget_guard (R6) в обоих узлах
            "compact_result": make_compact_result_node(tracer=tracer),
            "interpret_result": make_interpret_result_node(
                interpret_service, budget_guard=budget_guard, tracer=tracer
            ),
            "degrade": make_degrade_node(degrade_service, budget_guard=budget_guard, tracer=tracer),
            "validate_sql": make_validate_sql_node(
                validate_sql_service,
                catalog_provider=permission_store.data_catalog,
                # Мир валидатора — ровно одно значение Settings (canon-check S70):
                # ACL ключуется голыми именами таблиц; список схем слил бы миры.
                allowed_schemas=(settings.world_schema,),
                # S33 R2: фактические колонки мира (information_schema под
                # agent_planner) — чтение на каждый визит только при '*'-правах;
                # S71: отдельный порт ColumnsCatalog, тот же DSN/схема, что ревизия
                columns_catalog_provider=columns_catalog.columns_catalog,
                # S70/0.4: ревизия — в том же '*'-сценарии и режиме видимости
                # (planner + схема мира); событие трейса, вердикт не меняет
                revision_provider=catalog_revision.revision,
                # R9 (S71): источник мира — явно из composition, не из запроса
                ds_id=DEFAULT_DS_ID,
                tracer=tracer,
            ),
        },
    )
    # Сверка ревизий графа на старте прогона (S35, ADR-006 §4.3): обёртка в
    # composition — слой приложения о графовой памяти не знает; сбой синка —
    # честный fail-исход, не прогон по устаревшему снимку (S00-8).
    graph_runner: Any = GraphSyncRunner(fsm_runner, graph_store, tracer=tracer)
    # Финализаторы — снаружи синка: терминал пишется и на fail синка (до FSM).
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
        vector_store=vector_store,
        graph_store=graph_store,
        edge_proposal_store=edge_proposal_store,
        plan_joins_service=plan_joins_service,
        generate_sql_service=generate_sql_service,
        validate_sql_service=validate_sql_service,
        clarify_service=clarify_service,
        diagnose_service=diagnose_service,
        interpret_service=interpret_service,
        degrade_service=degrade_service,
        auth_provider=auth_provider,
        permission_store=permission_store,
        catalog_revision=catalog_revision,
        columns_catalog=columns_catalog,
        capability_probe=capability_probe,
        capability_monitor=capability_monitor,
        source_freshness_monitor=source_freshness_monitor,
        resolve_access_service=resolve_access_service,
        checkpointer=checkpointer,
        fsm_runner=fsm_runner,
        trace_writer=trace_writer,
        answer_question=answer_question,
        eval_metrics_reader=eval_metrics_reader,
    )
