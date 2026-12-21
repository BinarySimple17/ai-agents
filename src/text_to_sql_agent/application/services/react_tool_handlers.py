"""Базовые обработчики инструментов solve (S11005/S11008/S11009, ADR-014 §4.3–4.4).

Восемь инструментов за существующими портами, без IO-знаний в узлах и без
второго контура исполнения SQL:
- `inspect_schema` — снимок `agent_schema_snapshot` (`SchemaSnapshotStore`),
  только таблицы/колонки из прав (`ToolContext.permissions`, deny-by-default);
  снимок отсутствует/недоступен — fail-closed наблюдение, не «пустая схема»;
- `search_knowledge` — гибридный поиск `VectorStore` + `LLMProvider.embed`,
  права через `RunContext` + защитная фильтрация `referenced_tables`;
- `find_join_paths` — кандидаты путей из активного графа (`SchemaGraphStore`),
  фильтр `allowed_tables`, честный однотабличный вариант;
- `validate_sql` — полный рубеж через `SolveSqlValidationService` (код-план
  JoinPlan + Skeleton + AST-валидатор), без исполнения; ACL-отказ —
  политическое наблюдение (немедленный degrade без ретрая);
- `check_cost` — та же валидация/ACL + компактная оценка через
  `QueryCostEstimator` (только EXPLAIN без ANALYZE, без исполнения);
- `execute_query` — единственный путь исполнения: повторная проверка
  валидации/прав ДО вызова `SQLExecutor`, затем read-only канал; `probe` —
  сэмпл для пробы (validation-only артефакт), `final` — результат для finish;
- `ask_clarification` — бизнес-вопрос + допущения с лимитами, без SQL/LLM;
  бизнес-валидация текста (`clarify_text_guard` + `safe_text`), невалидный
  текст — ретраибельное наблюдение (не `policy_denied`); успех возвращает
  типизированный `ClarifyRequest` внутренним exclude-каналом;
- `finish` — кодовый гейт артефакта (валидированный SQL + JoinPlan + результат
  исполнения, SQL/результат актуальны и совпадают).

Ошибки хранилищ/провайдеров — безопасные структурированные наблюдения
(фиксированные сообщения, без DSN/стека/сырых деталей исключений).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from text_to_sql_agent.application.ports.llm_provider import (
    BudgetExceededError,
    LLMProvider,
    LLMProviderError,
)
from text_to_sql_agent.application.ports.permission_store import (
    PermissionStore,
    RightsUnavailableError,
)
from text_to_sql_agent.application.ports.query_cost import QueryCostEstimator
from text_to_sql_agent.application.ports.schema_graph_store import (
    JOIN_PATH_CANDIDATES_K,
    JoinPath,
    SchemaGraphError,
    SchemaGraphStore,
)
from text_to_sql_agent.application.ports.schema_snapshot import (
    SchemaSnapshot,
    SchemaSnapshotStore,
    SnapshotDocumentError,
    parse_snapshot_tables,
)
from text_to_sql_agent.application.ports.sql_executor import (
    QueryRequest,
    SQLExecutionError,
    SQLExecutor,
    SQLFailureClass,
)
from text_to_sql_agent.application.ports.tool import ToolContext, ToolHandler
from text_to_sql_agent.application.ports.vector_store import (
    DocKind,
    KnowledgeDocument,
    VectorStore,
    VectorStoreError,
)
from text_to_sql_agent.application.services.clarify_text_guard import (
    find_schema_mentions,
    world_identifiers,
)
from text_to_sql_agent.application.services.entity_resolver import EntityResolver
from text_to_sql_agent.application.services.plan_candidates import (
    MAX_PLAN_CANDIDATES,
    build_join_plan_from_edges,
    glossary_requirements,
    merge_entity_tables,
    orient_chain,
    path_sort_key,
)
from text_to_sql_agent.application.services.safe_text import (
    contains_internal_marker,
    normalize_visible_text,
    sanitize_visible_text,
)
from text_to_sql_agent.application.services.solve_sql_validation import (
    SolveSqlCheck,
    SolveSqlValidationService,
)
from text_to_sql_agent.application.services.tool_catalog import (
    ASK_CLARIFICATION,
    CHECK_COST,
    EXECUTE_QUERY,
    FIND_JOIN_PATHS,
    FINISH,
    INSPECT_SCHEMA,
    SEARCH_KNOWLEDGE,
    VALIDATE_SQL,
    CheckCostArgs,
    ClarifyArgs,
    ExecuteQueryArgs,
    FindJoinPathsArgs,
    FinishArgs,
    InspectSchemaArgs,
    SearchKnowledgeArgs,
    ValidateSqlArgs,
)
from text_to_sql_agent.application.services.tool_gateway import ERROR_BUDGET_EXHAUSTED
from text_to_sql_agent.application.services.validate_sql_service import (
    SqlAuditError,
    build_sql_audit,
)
from text_to_sql_agent.domain.join_plan import MAX_JOIN_PLAN_TABLES, JoinPlan
from text_to_sql_agent.domain.query_plan import QueryPlan, query_plan_matches_join_plan
from text_to_sql_agent.domain.result_compact import MAX_COMPACT_ROWS, compact_rows
from text_to_sql_agent.domain.skeleton import (
    render_plan_mandatory_predicates,
    render_plan_on_predicates,
)
from text_to_sql_agent.domain.solve import (
    ClarifyRequest,
    SolveArtifact,
    SolveFinal,
    ToolObservation,
)
from text_to_sql_agent.domain.sql_validation import (
    ValidationOutcome,
    has_mixed_metric_filters,
)

# Классы ошибок наблюдений инструментов solve (стабильные имена для модели/трейса)
ERROR_ACL_DENIED = "policy_denied"
ERROR_CATALOG_UNAVAILABLE = "catalog_unavailable"
ERROR_CLARIFICATION_REJECTED = "clarification_rejected"
ERROR_EMBEDDING_UNAVAILABLE = "embedding_unavailable"
ERROR_FINISH_GATE_FAILED = "finish_gate_failed"
ERROR_GRAPH_UNAVAILABLE = "graph_unavailable"
ERROR_KNOWLEDGE_UNAVAILABLE = "knowledge_unavailable"
ERROR_SCHEMA_SNAPSHOT_MISSING = "schema_snapshot_missing"
ERROR_SCHEMA_UNAVAILABLE = "schema_unavailable"
ERROR_SQL_VALIDATION_FAILED = "sql_validation_failed"

# Неисправимые моделью классы SQL-канала (S11015/D-071 R1): READ_ONLY — отказ
# прав/транзакции, CONNECTION — недоступность БД; повтор того же SQL бессмыслен
# (семантика `_FUTILE_CLASSES` V5) → немедленный degrade без SQL-попытки.
_NON_REPAIRABLE_SQL_FAILURE_CLASSES = frozenset(
    {SQLFailureClass.READ_ONLY, SQLFailureClass.CONNECTION}
)

__all__ = [
    "PROBE_SAMPLE_ROWS",
    "build_base_tool_handlers",
    "make_ask_clarification_handler",
    "make_check_cost_handler",
    "make_execute_query_handler",
    "make_finish_handler",
    "make_find_join_paths_handler",
    "make_inspect_schema_handler",
    "make_search_knowledge_handler",
    "make_validate_sql_handler",
]

# k кандидатов путей на пару — общая константа порта (ADR-003 §4: k путей
# на пару, plan_joins и find_join_paths не расходятся); полная фильтрация
# кандидатов — S11007.
_JOIN_PATH_CANDIDATES_K = JOIN_PATH_CANDIDATES_K
# Подстановка '*' в карту прав: таблица разрешена целиком.
_STAR = "*"
# Сэмпл строк пробы execute_query.mode=probe (S11012): равен канонному бюджету
# компакта `MAX_COMPACT_ROWS` (20) — сэмпл должен видеть все строки малого
# результата (напр. 6 кампаний q4), иначе модель не может назвать их в ответе:
# финальный компакт намеренно без сырых строк (D-070).
PROBE_SAMPLE_ROWS = MAX_COMPACT_ROWS

_MESSAGE_SCHEMA_SNAPSHOT_MISSING = "снимок схемы недоступен — схема не может быть показана"
_MESSAGE_SCHEMA_UNAVAILABLE = "снимок схемы временно недоступен — повторите позже"
_MESSAGE_SCHEMA_CORRUPT = "снимок схемы повреждён — схема не может быть показана"
_MESSAGE_EMBEDDING_BUDGET_EXHAUSTED = "исчерпан бюджет прогона — поисковый вектор недоступен"
_MESSAGE_CATALOG_UNAVAILABLE = "каталог мира недоступен — проверка прав невозможна"
_MESSAGE_KNOWLEDGE_UNAVAILABLE = "хранилище знаний временно недоступно"
_MESSAGE_EMBEDDING_UNAVAILABLE = "поисковый вектор недоступен — повторите позже"
_MESSAGE_GRAPH_UNAVAILABLE = "граф связей временно недоступен — пути не получены"
_MESSAGE_GRAPH_CHANGED = "граф связей изменился во время планирования — повторите вызов"
_MESSAGE_VALIDATION_FAILED = "SQL не прошёл валидацию: исправьте запрос по issues"
_MESSAGE_POLICY_DENIED = "действие отклонено политикой доступа"
_MESSAGE_FINISH_GATE_FAILED = (
    "finish отклонён: нужны актуальные валидированный SQL, план и результат исполнения"
)
_MESSAGE_FINISH_SUMMARY_REJECTED = (
    "finish отклонён: summary должен быть ответом пользователю на языке бизнеса — "
    "без имён таблиц, колонок и служебных маркеров"
)
# S11020: детерминированная проверка согласованности фильтров метрик —
# модель может обойти инструкцию промпта; отказ retryable с подсказкой, что
# исправить (фильтр строк на все метрики или уточнение у пользователя).
_MESSAGE_FINISH_METRIC_FILTER_MISMATCH = (
    "finish отклонён: в запросе метрика с фильтром строк (CASE) смешана с "
    "нефильтрованным числом строк COUNT(*): примени тот же фильтр ко всем "
    "метрикам (WHERE или условие в COUNT) либо уточни через ask_clarification, "
    "считать ли метрики по разным фильтрам, затем повтори execute_query и finish"
)
_MESSAGE_FINISH_SQL_MISMATCH = (
    "finish отклонён: аргумент sql не совпадает с исполненным SQL — "
    "оставь sql пустым (он берётся из артефакта)"
)
_MESSAGE_CLARIFY_REJECTED = (
    "уточняющий вопрос должен быть бизнес-вопросом без имён таблиц, колонок и служебных маркеров"
)


def _failure(
    tool: str,
    *,
    error_class: str,
    message: str,
    retryable: bool = False,
    policy_denied: bool = False,
    payload: dict[str, Any] | None = None,
) -> ToolObservation:
    return ToolObservation(
        ok=False,
        tool=tool,
        payload=payload,
        error_class=error_class,
        message=message,
        retryable=retryable,
        policy_denied=policy_denied,
    )


def _effective_run_context(context: ToolContext):
    """RunContext прогона с табличным scope из проверенных прав (RLS/граф)."""
    return context.run.model_copy(update={"scope": {"tables": sorted(context.allowed_tables)}})


def _json_safe(value: Any) -> Any:
    """Привести значения строк результата к JSON-безопасным (для state/наблюдения)."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="replace")
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_safe(item) for item in value]
    return str(value)


# --- inspect_schema -----------------------------------------------------------


def _snapshot_tables(snapshot: SchemaSnapshot) -> dict[str, dict[str, Any]] | None:
    """JSONB-документ снимка → {table: entry}; битая форма — None (fail-closed).

    Единый валидатор формы — `parse_snapshot_tables` (BL-104/п.4): тот же, что
    у `PgPermissionStore.columns_catalog`, поэтому дрейф разбора исключён.
    Побитый снимок не превращается в «пустой мир»: None означает отказ
    инструмента (`schema_unavailable`), а не успешный ответ без таблиц.
    """
    try:
        return parse_snapshot_tables(snapshot.columns)
    except SnapshotDocumentError:
        return None


def _ddl_blocks(ddl: str) -> dict[str, str]:
    """Разрезать DDL снимка на блоки по таблицам ( ``CREATE TABLE <name> (`` )."""
    blocks: dict[str, str] = {}
    for block in ddl.split("\n\n"):
        marker = "CREATE TABLE "
        index = block.find(marker)
        if index < 0:
            continue
        rest = block[index + len(marker) :].lstrip()
        name = rest.split("(", 1)[0].strip().strip('"').lower()
        if name:
            blocks[name] = block.strip()
    return blocks


def make_inspect_schema_handler(
    snapshot_store: SchemaSnapshotStore, *, permission_store: PermissionStore | None = None
) -> ToolHandler:
    """Обработчик inspect_schema: снимок схемы + метаданные каталога, фильтр прав.

    `display_name`/алиасы/описание таблицы — из `PermissionStore.table_metadata`
    только для выбранных разрешённых таблиц; сбой метаданных — деградация
    подсказок (наблюдение без них), не расширение прав и не падение тула.
    """

    def handler(arguments: InspectSchemaArgs, context: ToolContext) -> ToolObservation:
        try:
            snapshot = snapshot_store.current()
        except RightsUnavailableError:
            return _failure(
                INSPECT_SCHEMA,
                error_class=ERROR_SCHEMA_UNAVAILABLE,
                message=_MESSAGE_SCHEMA_UNAVAILABLE,
                retryable=False,
            )
        if snapshot is None:
            return _failure(
                INSPECT_SCHEMA,
                error_class=ERROR_SCHEMA_SNAPSHOT_MISSING,
                message=_MESSAGE_SCHEMA_SNAPSHOT_MISSING,
                retryable=False,
            )
        entries = _snapshot_tables(snapshot)
        if entries is None:
            return _failure(
                INSPECT_SCHEMA,
                error_class=ERROR_SCHEMA_UNAVAILABLE,
                message=_MESSAGE_SCHEMA_CORRUPT,
                retryable=False,
            )
        ddl_blocks = _ddl_blocks(snapshot.ddl or "")
        metadata: Mapping[str, Any] = {}
        if permission_store is not None:
            try:
                metadata = permission_store.table_metadata()
            except RightsUnavailableError:
                metadata = {}

        requested = [str(table).strip().lower() for table in arguments.tables]
        if requested:
            selected: list[str] = []
            not_found: list[str] = []
            for table in requested:
                if table in context.allowed_tables and table in entries:
                    if table not in selected:
                        selected.append(table)
                elif table not in not_found:
                    not_found.append(table)
        else:
            selected = sorted(t for t in context.allowed_tables if t in entries)
            not_found = []

        tables_payload: list[dict[str, Any]] = []
        for table in selected:
            entry = entries[table]
            allowed_columns = tuple(context.permissions.get(table, ()))
            show_all = _STAR in allowed_columns
            columns_payload: list[dict[str, Any]] = []
            raw_columns = entry.get("columns")
            if isinstance(raw_columns, list):
                for column in raw_columns:
                    if not isinstance(column, Mapping):
                        continue
                    name = str(column.get("name") or "").strip()
                    if not show_all and name.lower() not in allowed_columns:
                        continue
                    columns_payload.append(
                        {
                            "name": name,
                            "type": column.get("type"),
                            "nullable": column.get("nullable"),
                            "description": column.get("description"),
                        }
                    )
            table_meta = metadata.get(table)
            description = entry.get("description")
            if not description and table_meta is not None:
                description = getattr(table_meta, "description", None)
            table_payload: dict[str, Any] = {
                "table": table,
                "description": description,
                "columns": columns_payload,
            }
            if table_meta is not None:
                display_name = getattr(table_meta, "display_name", None)
                if display_name:
                    table_payload["display_name"] = display_name
                aliases = list(getattr(table_meta, "aliases", ()) or ())
                if aliases:
                    table_payload["aliases"] = aliases
            # DDL снимка несёт все колонки таблицы: при частичных правах на
            # колонки не отдаём блок (иначе ACL-утечка через текст DDL).
            if show_all and table in ddl_blocks:
                table_payload["ddl"] = ddl_blocks[table]
            tables_payload.append(table_payload)
        return ToolObservation.success(
            INSPECT_SCHEMA, {"tables": tables_payload, "not_found": not_found}
        )

    return handler


# --- search_knowledge ---------------------------------------------------------


def _document_payload(document: KnowledgeDocument) -> dict[str, Any]:
    return {
        "source_ref": document.source_ref,
        "doc_kind": document.doc_kind.value,
        "table_name": document.table_name,
        "referenced_tables": list(document.referenced_tables),
        "content": document.content,
        "score": document.score,
    }


def _document_visible(document: KnowledgeDocument, allowed_tables: frozenset[str]) -> bool:
    """Защитная post-фильтрация по `allowed_tables` (ACL — в SQL хранилища)."""
    if document.table_name is not None and document.table_name not in allowed_tables:
        return False
    return all(table in allowed_tables for table in document.referenced_tables)


def make_search_knowledge_handler(*, vector_store: VectorStore, llm: LLMProvider) -> ToolHandler:
    """Обработчик search_knowledge: embed → гибридный поиск с правами → провенанс."""

    def handler(arguments: SearchKnowledgeArgs, context: ToolContext) -> ToolObservation:
        run_ctx = _effective_run_context(context)
        try:
            vectors = llm.embed([arguments.query])
        except BudgetExceededError:
            return _failure(
                SEARCH_KNOWLEDGE,
                error_class=ERROR_BUDGET_EXHAUSTED,
                message=_MESSAGE_EMBEDDING_BUDGET_EXHAUSTED,
                retryable=False,
            )
        except LLMProviderError:
            return _failure(
                SEARCH_KNOWLEDGE,
                error_class=ERROR_EMBEDDING_UNAVAILABLE,
                message=_MESSAGE_EMBEDDING_UNAVAILABLE,
                retryable=True,
            )
        if not isinstance(vectors, Sequence) or len(vectors) != 1:
            return _failure(
                SEARCH_KNOWLEDGE,
                error_class=ERROR_EMBEDDING_UNAVAILABLE,
                message=_MESSAGE_EMBEDDING_UNAVAILABLE,
                retryable=True,
            )
        requested_kinds = (
            [DocKind(kind) for kind in arguments.doc_kinds]
            if arguments.doc_kinds is not None
            else None
        )
        try:
            documents = vector_store.search(
                arguments.query,
                list(vectors[0]),
                ctx=run_ctx,
                top_k=arguments.top_k,
                doc_kinds=requested_kinds,
            )
        except (VectorStoreError, ValueError):
            return _failure(
                SEARCH_KNOWLEDGE,
                error_class=ERROR_KNOWLEDGE_UNAVAILABLE,
                message=_MESSAGE_KNOWLEDGE_UNAVAILABLE,
                retryable=True,
            )
        # Шум (D-026/D-040) — дистрактор замера, не знание: из наблюдения модели
        # исключается ПОСЛЕ поиска (дефолтный замер top-8 с шумом не меняется).
        visible = [
            doc
            for doc in documents
            if doc.doc_kind is not DocKind.NOISE and _document_visible(doc, context.allowed_tables)
        ]
        return ToolObservation.success(
            SEARCH_KNOWLEDGE,
            {"documents": [_document_payload(doc) for doc in visible[: arguments.top_k]]},
        )

    return handler


# --- find_join_paths ----------------------------------------------------------


def _path_payload(path: JoinPath) -> dict[str, Any]:
    return {
        "tables": path.tables,
        "total_weight": path.total_weight,
        "edges": [
            {
                "rel_id": edge.rel_id,
                "from_table": edge.from_table,
                "to_table": edge.to_table,
                "weight": edge.weight,
            }
            for edge in path.edges
        ],
    }


def _query_plan_payload(query_plan: QueryPlan) -> dict[str, Any]:
    """Компактная сводка QueryPlan для payload наблюдения (рёбра — в `join_edges`).

    S11012: рёбра плана (join_type/порядок/пары ON) и обязательные предикаты
    отдаются модели явно — валидатор требует точного соответствия скелету
    плана, и без этих фактов модель не может написать допустимый JOIN
    (пустые списки не добавляются, чтобы zero-edge payload не раздувался).
    """
    payload: dict[str, Any] = {
        "tables": list(query_plan.tables),
        "single_table": query_plan.single_table,
        "graph_version": query_plan.graph_version,
        "required_tables": list(query_plan.required_tables),
        "assumptions": list(query_plan.assumptions),
    }
    join_plan = query_plan.join_plan
    if join_plan.edges:
        # S11019/BL-113 (R4): on_predicates — аддитивный ключ ребра только когда
        # якоря nullable-стороны (left) непусты; payload mandatory_predicates
        # не меняется.
        on_predicates = render_plan_on_predicates(join_plan)
        join_edges: list[dict[str, Any]] = []
        for edge in join_plan.edges:
            entry: dict[str, Any] = {
                "rel_id": edge.rel_id,
                "from_table": edge.from_table,
                "to_table": edge.to_table,
                "from_columns": list(edge.from_columns),
                "to_columns": list(edge.to_columns),
                "join_type": edge.join_type,
                "join_operator": edge.join_operator,
            }
            if edge.rel_id in on_predicates:
                entry["on_predicates"] = on_predicates[edge.rel_id]
            join_edges.append(entry)
        payload["join_edges"] = join_edges
    if join_plan.mandatory_predicates:
        payload["mandatory_predicates"] = render_plan_mandatory_predicates(join_plan)
    return payload


def make_find_join_paths_handler(
    graph_store: SchemaGraphStore,
    *,
    permission_store: PermissionStore | None = None,
    vector_store: VectorStore | None = None,
    entity_resolver: EntityResolver | None = None,
) -> ToolHandler:
    """Обработчик find_join_paths: код-кандидаты пана из активного графа.

    R1–R3 S11007: обязательные таблицы — явные сущности вопроса
    (`EntityResolver` по `table_metadata` в пределах прав, без угадывания при
    неоднозначности) + якоря глоссария (`VectorStore.get_by_kind(GLOSSARY)`,
    D-054/D-055: referenced_tables глоссария — ACL-декларация, не кандидаты).
    Кандидаты путей ориентируются под семантику LEFT и собираются в
    типизированные `QueryPlan` (внутренний канал `ToolObservation.query_plans`);
    в payload — компактные факты и сводки планов. Недоступные таблицы не
    существуют в мире агента; разрыв/отсутствие пути — честное наблюдение.
    """
    resolver = entity_resolver or EntityResolver()

    def handler(arguments: FindJoinPathsArgs, context: ToolContext) -> ToolObservation:
        requested: list[str] = []
        for raw_table in arguments.tables:
            table = str(raw_table).strip().lower()
            if table in context.allowed_tables and table not in requested:
                requested.append(table)
        run_ctx = _effective_run_context(context)
        question = context.question.strip()
        metadata: Mapping[str, Any] = {}
        metadata_degraded = False
        if permission_store is not None and question:
            try:
                metadata = permission_store.table_metadata()
            except RightsUnavailableError:
                metadata = {}
                metadata_degraded = True
        entity_tables: list[str] = []
        ambiguous = False
        if question and metadata:
            resolution = resolver.resolve(
                question,
                allowed_tables=context.allowed_tables,
                metadata=metadata,
            )
            entity_tables = list(resolution.tables)
            ambiguous = resolution.ambiguous
        glossary_anchors: frozenset[str] = frozenset()
        if vector_store is not None and question:
            try:
                glossary_docs = vector_store.get_by_kind(DocKind.GLOSSARY, ctx=run_ctx)
            except (VectorStoreError, ValueError):
                glossary_docs = []
                metadata_degraded = True
            visible_glossary = [
                doc for doc in glossary_docs if _document_visible(doc, context.allowed_tables)
            ]
            _, glossary_anchors = glossary_requirements(
                visible_glossary, question, context.allowed_tables
            )
        required_tables = frozenset(entity_tables) | glossary_anchors
        candidate_tables = merge_entity_tables(
            requested,
            [*entity_tables, *sorted(glossary_anchors)],
            required_tables=required_tables,
        )
        try:
            graph_version = graph_store.graph_version()
        except SchemaGraphError:
            return _failure(
                FIND_JOIN_PATHS,
                error_class=ERROR_GRAPH_UNAVAILABLE,
                message=_MESSAGE_GRAPH_UNAVAILABLE,
                retryable=True,
            )
        required_tuple = tuple(sorted(required_tables))
        single_table_plans = [
            QueryPlan(
                join_plan=JoinPlan(tables=[table], edges=[], graph_version=graph_version),
                required_tables=required_tuple,
            )
            for table in candidate_tables
        ]
        path_entries: list[tuple[JoinPath, QueryPlan, dict[str, Any]]] = []
        disconnected: list[dict[str, str]] = []
        if len(candidate_tables) >= 2:
            found_paths: list[JoinPath] = []
            seen_keys: set[tuple[str, ...]] = set()
            try:
                for index, left in enumerate(candidate_tables):
                    for right in candidate_tables[index + 1 :]:
                        found = graph_store.find_join_paths(
                            left,
                            right,
                            ctx=run_ctx,
                            allowed_tables=context.allowed_tables,
                            k=_JOIN_PATH_CANDIDATES_K,
                        )
                        usable = [
                            path for path in found if set(path.tables) <= context.allowed_tables
                        ]
                        if not usable:
                            disconnected.append({"from": left, "to": right})
                            continue
                        for path in usable:
                            key = tuple(edge.rel_id for edge in path.edges)
                            if key in seen_keys:
                                continue
                            seen_keys.add(key)
                            found_paths.append(path)
            except SchemaGraphError:
                return _failure(
                    FIND_JOIN_PATHS,
                    error_class=ERROR_GRAPH_UNAVAILABLE,
                    message=_MESSAGE_GRAPH_UNAVAILABLE,
                    retryable=True,
                )
            if found_paths:
                unique_rel_ids = list(
                    dict.fromkeys(edge.rel_id for path in found_paths for edge in path.edges)
                )
                try:
                    semantics = graph_store.path_semantics(unique_rel_ids, ctx=run_ctx)
                except SchemaGraphError:
                    return _failure(
                        FIND_JOIN_PATHS,
                        error_class=ERROR_GRAPH_UNAVAILABLE,
                        message=_MESSAGE_GRAPH_UNAVAILABLE,
                        retryable=True,
                    )
                sem_by_rel = {sem.rel_id: sem for sem in semantics}
                oriented: list[JoinPath] = []
                for path in found_paths:
                    if len(path.tables) > MAX_JOIN_PLAN_TABLES:
                        continue
                    # Жёсткий фильтр R1 S11007: кандидат обязан покрывать все
                    # обязательные таблицы; без покрывающего пути кандидатов нет
                    # (короткий путь без якоря модели не предлагается).
                    if required_tables and not required_tables.issubset(path.tables):
                        continue
                    oriented_path = orient_chain(path, sem_by_rel)
                    if oriented_path is not None:
                        oriented.append(oriented_path)
                pool = oriented
                pool.sort(key=lambda path: path_sort_key(path, sem_by_rel))
                for path in pool:
                    try:
                        join_plan = build_join_plan_from_edges(
                            path.tables,
                            path.edges,
                            sem_by_rel=sem_by_rel,
                            graph_version=graph_version,
                        )
                    except ValueError:
                        continue
                    query_plan = QueryPlan(join_plan=join_plan, required_tables=required_tuple)
                    path_entries.append((path, query_plan, _path_payload(path)))

        # Пин версии графа после чтения путей и семантики (как V5): конкурентный
        # sync-graph не должен смешать пути vN с семантикой/планом vN+1 — иначе
        # QueryPlan-кандидаты разойдутся с SQL-планом validate_sql по версии.
        try:
            pinned_version = graph_store.graph_version()
        except SchemaGraphError:
            return _failure(
                FIND_JOIN_PATHS,
                error_class=ERROR_GRAPH_UNAVAILABLE,
                message=_MESSAGE_GRAPH_UNAVAILABLE,
                retryable=True,
            )
        if pinned_version != graph_version:
            return _failure(
                FIND_JOIN_PATHS,
                error_class=ERROR_GRAPH_UNAVAILABLE,
                message=_MESSAGE_GRAPH_CHANGED,
                retryable=True,
            )
        if required_tables:
            single_table_plans = [
                plan for plan in single_table_plans if required_tables.issubset(plan.tables)
            ]
        path_plans = [entry[1] for entry in path_entries]
        if path_plans and single_table_plans:
            # Общий кап 5, но однотабличный вариант не вытесняется целиком:
            # резервируем слот под честный fallback (ADR-014 §4.3).
            selected_paths = path_plans[: MAX_PLAN_CANDIDATES - 1]
            selected_singles = single_table_plans[: MAX_PLAN_CANDIDATES - len(selected_paths)]
            combined_plans = selected_paths + selected_singles
        else:
            combined_plans = (path_plans + single_table_plans)[:MAX_PLAN_CANDIDATES]
        kept_ids = {id(plan) for plan in combined_plans}
        path_entries = [entry for entry in path_entries if id(entry[1]) in kept_ids]
        single_table_plans = [plan for plan in single_table_plans if id(plan) in kept_ids]
        paths_payload = [entry[2] for entry in path_entries]
        return ToolObservation.success(
            FIND_JOIN_PATHS,
            {
                "tables": candidate_tables,
                "join_needed": bool(paths_payload),
                "single_table": [
                    {"table": plan.tables[0], "join_needed": False} for plan in single_table_plans
                ],
                "paths": paths_payload,
                "disconnected": disconnected,
                "required_tables": list(required_tuple),
                "entity_tables": entity_tables,
                "glossary_anchors": sorted(glossary_anchors),
                "ambiguous": ambiguous,
                "metadata_degraded": metadata_degraded,
                "plans": [_query_plan_payload(plan) for plan in combined_plans],
            },
            query_plans=tuple(combined_plans),
        )

    return handler


# --- validate_sql / execute_query ---------------------------------------------


def _read_catalogs(
    permission_store: PermissionStore, permissions: Mapping[str, tuple[str, ...]]
) -> tuple[frozenset[str], Mapping[str, Sequence[str]] | None]:
    """Каталог мира и колонки '*'-таблиц из PermissionStore (fail-closed caller)."""
    data_catalog = permission_store.data_catalog()
    star_tables = frozenset(table for table, columns in permissions.items() if _STAR in columns)
    columns_catalog = permission_store.columns_catalog(star_tables) if star_tables else None
    return data_catalog, columns_catalog


def _check_sql(
    sql: str,
    *,
    tool: str,
    context: ToolContext,
    permission_store: PermissionStore,
    solve_validator: SolveSqlValidationService,
) -> tuple[SolveSqlCheck | None, ToolObservation | None]:
    permissions: Mapping[str, tuple[str, ...]] = context.permissions
    try:
        data_catalog, columns_catalog = _read_catalogs(permission_store, permissions)
    except RightsUnavailableError:
        return None, _failure(
            tool,
            error_class=ERROR_CATALOG_UNAVAILABLE,
            message=_MESSAGE_CATALOG_UNAVAILABLE,
            retryable=False,
        )
    run_ctx = _effective_run_context(context)
    try:
        check = solve_validator.check(
            sql,
            permissions=permissions,
            data_catalog=data_catalog,
            columns_catalog=columns_catalog,
            allowed_tables=context.allowed_tables,
            run_ctx=run_ctx,
            candidates=context.plan_candidates,
        )
    except RightsUnavailableError:
        return None, _failure(
            tool,
            error_class=ERROR_CATALOG_UNAVAILABLE,
            message=_MESSAGE_CATALOG_UNAVAILABLE,
            retryable=False,
        )
    except SchemaGraphError:
        return None, _failure(
            tool,
            error_class=ERROR_GRAPH_UNAVAILABLE,
            message=_MESSAGE_GRAPH_UNAVAILABLE,
            retryable=True,
        )
    except ValueError:
        return None, _failure(
            tool,
            error_class=ERROR_CATALOG_UNAVAILABLE,
            message=_MESSAGE_CATALOG_UNAVAILABLE,
            retryable=False,
        )
    if check.verdict.outcome is ValidationOutcome.DENIED:
        return None, _failure(
            tool,
            error_class=ERROR_ACL_DENIED,
            message=_MESSAGE_POLICY_DENIED,
            retryable=False,
            policy_denied=True,
            payload={
                "outcome": "denied",
                "issues": list(check.verdict.issues),
                "enforced_limit": check.verdict.enforced_limit,
            },
        )
    if check.verdict.outcome is ValidationOutcome.HALLUCINATION:
        return None, _failure(
            tool,
            error_class=ERROR_SQL_VALIDATION_FAILED,
            message=_MESSAGE_VALIDATION_FAILED,
            retryable=True,
            payload={
                "outcome": "hallucination",
                "issues": list(check.verdict.issues),
                "enforced_limit": check.verdict.enforced_limit,
            },
        )
    return check, None


def _validation_payload(check: SolveSqlCheck) -> dict[str, Any]:
    effective_plan = check.query_plan
    if effective_plan is None and check.join_plan is not None:
        effective_plan = QueryPlan(join_plan=check.join_plan)
    # BL-110: единственный источник плана в payload — компактный query_plan
    # (tables/join_edges/mandatory_predicates), без дублирующего сырого plan.
    return {
        "outcome": "ok",
        "issues": [],
        "enforced_limit": check.verdict.enforced_limit,
        "sql": check.sql,
        "query_plan": _query_plan_payload(effective_plan) if effective_plan else None,
    }


def make_validate_sql_handler(
    *, permission_store: PermissionStore, solve_validator: SolveSqlValidationService
) -> ToolHandler:
    """Обработчик validate_sql: AST-валидация/план/ACL без исполнения."""

    def handler(arguments: ValidateSqlArgs, context: ToolContext) -> ToolObservation:
        check, failure = _check_sql(
            arguments.sql,
            tool=VALIDATE_SQL,
            context=context,
            permission_store=permission_store,
            solve_validator=solve_validator,
        )
        if failure is not None:
            return failure
        assert check is not None and check.query_plan is not None
        artifact = SolveArtifact().with_validation(check.sql, query_plan=check.query_plan)
        return ToolObservation.success(VALIDATE_SQL, _validation_payload(check), artifact=artifact)

    return handler


def _sql_channel_failure(tool: str, exc: SQLExecutionError, *, action: str) -> ToolObservation:
    """SQL/EXPLAIN-сбой канала → безопасное структурированное наблюдение.

    READ_ONLY/CONNECTION — не исправимый моделью сбой канала (отказ контура
    прав/транзакции или недоступность БД): повтор того же SQL бессмыслен, та же
    семантика, что у `_FUTILE_CLASSES` V5 → неретраибельное наблюдение
    (немедленный degrade). UNKNOWN остаётся ретраибельным: класс смешанный
    (например, DataError может зависеть от SQL) — решение S11015/D-071 R2.
    """
    failure_class = exc.error_class
    if failure_class is SQLFailureClass.PERMISSION_DENIED:
        return _failure(
            tool,
            error_class=ERROR_ACL_DENIED,
            message=_MESSAGE_POLICY_DENIED,
            retryable=False,
            policy_denied=True,
        )
    return _failure(
        tool,
        error_class=failure_class.value,
        message=f"{action} (класс: {failure_class.value})",
        retryable=failure_class not in _NON_REPAIRABLE_SQL_FAILURE_CLASSES,
    )


def _execution_failure(exc: SQLExecutionError) -> ToolObservation:
    return _sql_channel_failure(EXECUTE_QUERY, exc, action="SQL не выполнен")


def make_check_cost_handler(
    *,
    permission_store: PermissionStore,
    solve_validator: SolveSqlValidationService,
    cost_estimator: QueryCostEstimator,
) -> ToolHandler:
    """Обработчик check_cost: валидация/ACL → EXPLAIN-оценка (без ANALYZE/строк)."""

    def handler(arguments: CheckCostArgs, context: ToolContext) -> ToolObservation:
        check, failure = _check_sql(
            arguments.sql,
            tool=CHECK_COST,
            context=context,
            permission_store=permission_store,
            solve_validator=solve_validator,
        )
        if failure is not None:
            return failure
        assert check is not None and check.query_plan is not None
        run_ctx = _effective_run_context(context)
        try:
            estimate = cost_estimator.estimate(check.sql, ctx=run_ctx)
        except SQLExecutionError as exc:
            return _sql_channel_failure(CHECK_COST, exc, action="оценка стоимости не выполнена")
        payload = {
            "sql": check.sql,
            "query_plan": _query_plan_payload(check.query_plan),
            "estimate": estimate.model_dump(mode="json"),
        }
        artifact = SolveArtifact().with_validation(check.sql, query_plan=check.query_plan)
        return ToolObservation.success(CHECK_COST, payload, artifact=artifact)

    return handler


def make_execute_query_handler(
    *,
    permission_store: PermissionStore,
    solve_validator: SolveSqlValidationService,
    executor: SQLExecutor,
) -> ToolHandler:
    """Обработчик execute_query: повторная проверка валидации/прав → SQLExecutor.

    ``mode="probe"`` — компактный сэмпл строк и validation-only артефакт (не
    finishable); ``mode="final"`` (дефолт) — полный результат и execution-
    артефакт для ``finish`` (D-068 R2).
    """

    def handler(arguments: ExecuteQueryArgs, context: ToolContext) -> ToolObservation:
        check, failure = _check_sql(
            arguments.sql,
            tool=EXECUTE_QUERY,
            context=context,
            permission_store=permission_store,
            solve_validator=solve_validator,
        )
        if failure is not None:
            return failure
        assert check is not None
        run_ctx = _effective_run_context(context)
        try:
            result = executor.execute(QueryRequest(kind="sql", sql=check.sql), ctx=run_ctx)
        except SQLExecutionError as exc:
            return _execution_failure(exc)
        assert check.join_plan is not None and check.query_plan is not None
        mode = arguments.mode
        rows = result.rows[:PROBE_SAMPLE_ROWS] if mode == "probe" else result.rows
        safe_rows = _json_safe(rows)
        if mode == "probe":
            payload = {
                "mode": mode,
                "sql": check.sql,
                "query_plan": _query_plan_payload(check.query_plan),
                "columns": list(result.columns),
                "row_count": result.row_count,
                "truncated": result.truncated,
                "rows": safe_rows,
            }
            artifact = SolveArtifact().with_validation(check.sql, query_plan=check.query_plan)
        else:
            # Финал: типизированный компакт без sample — сырые строки не идут
            # в state/чекпоинт/промпт; счётчик/флаги/агрегаты согласованы с исполнением.
            compact = compact_rows(
                safe_rows, truncated=result.truncated, approximate=False
            ).model_copy(update={"sample": [], "row_count": result.row_count})
            payload = {
                "mode": mode,
                "sql": check.sql,
                "query_plan": _query_plan_payload(check.query_plan),
                "columns": list(result.columns),
                "row_count": result.row_count,
                "truncated": result.truncated,
                "compact": compact.model_dump(mode="json"),
            }
            artifact = SolveArtifact().with_execution(
                check.sql,
                row_count=result.row_count,
                truncated=result.truncated,
                query_plan=check.query_plan,
                compact=compact,
            )
        return ToolObservation.success(EXECUTE_QUERY, payload, artifact=artifact)

    return handler


# --- ask_clarification --------------------------------------------------------


def _clarify_text_issue(text: str, identifiers: frozenset[str]) -> str | None:
    """Бизнес-валидация строки уточнения: без схемы/внутренних маркеров."""
    if not text:
        return "empty"
    if contains_internal_marker(text):
        return "internal_marker"
    if find_schema_mentions(text, identifiers):
        return "schema_mention"
    return None


def make_ask_clarification_handler() -> ToolHandler:
    """Обработчик ask_clarification: бизнес-валидация → типизированный запрос.

    Не исполняет SQL/LLM; успех возвращает внутренний `ClarifyRequest`, который
    `act` переносит в `AgentState.clarify_question` и маршрут `solve → clarify`.
    Бизнес-невалидный вызов — ретраибельное наблюдение (не `policy_denied`, R7).
    """

    def handler(arguments: ClarifyArgs, context: ToolContext) -> ToolObservation:
        identifiers = world_identifiers(context.permissions)
        question = normalize_visible_text(arguments.question)
        issue = _clarify_text_issue(question, identifiers)
        if issue is not None:
            return _failure(
                ASK_CLARIFICATION,
                error_class=ERROR_CLARIFICATION_REJECTED,
                message=_MESSAGE_CLARIFY_REJECTED,
                retryable=True,
                payload={"issues": [f"question:{issue}"]},
            )
        question = sanitize_visible_text(question)
        assumptions: list[str] = []
        for index, raw in enumerate(arguments.assumptions):
            cleaned = normalize_visible_text(raw)
            assumption_issue = _clarify_text_issue(cleaned, identifiers)
            if assumption_issue is not None:
                return _failure(
                    ASK_CLARIFICATION,
                    error_class=ERROR_CLARIFICATION_REJECTED,
                    message=_MESSAGE_CLARIFY_REJECTED,
                    retryable=True,
                    payload={"issues": [f"assumptions:{index}:{assumption_issue}"]},
                )
            assumptions.append(sanitize_visible_text(cleaned))
        request = ClarifyRequest(question=question, assumptions=tuple(assumptions))
        return ToolObservation.success(
            ASK_CLARIFICATION,
            {"question": question, "assumptions": list(assumptions)},
            clarify_request=request,
        )

    return handler


# --- finish -------------------------------------------------------------------


def make_finish_handler() -> ToolHandler:
    """Обработчик finish: гейт артефакта (валидированный SQL + план + результат)."""

    def handler(arguments: FinishArgs, context: ToolContext) -> ToolObservation:
        artifact: SolveArtifact | None = context.artifact
        if artifact is None or artifact.validated_sql is None or artifact.query_plan is None:
            return _failure(
                FINISH,
                error_class=ERROR_FINISH_GATE_FAILED,
                message=_MESSAGE_FINISH_GATE_FAILED,
                retryable=True,
            )
        if (
            artifact.execution is None
            or artifact.execution.sql != artifact.validated_sql
            or artifact.execution.compact is None
        ):
            return _failure(
                FINISH,
                error_class=ERROR_FINISH_GATE_FAILED,
                message=_MESSAGE_FINISH_GATE_FAILED,
                retryable=True,
            )
        query_plan = artifact.query_plan
        # R1 S11007: артефактный QueryPlan обязан покрывать обязательные таблицы
        # и совпадать с текущими кандидатами find_join_paths (модель могла
        # перезапросить пути с другим набором таблиц после execute_query).
        if not query_plan.covers_required() or (
            context.plan_candidates
            and not any(
                candidate.covers_required()
                and query_plan_matches_join_plan(candidate, query_plan.join_plan)
                for candidate in context.plan_candidates
            )
        ):
            return _failure(
                FINISH,
                error_class=ERROR_FINISH_GATE_FAILED,
                message=_MESSAGE_FINISH_GATE_FAILED,
                retryable=True,
            )
        # План артефакта согласован с таблицами исполненного SQL (legacy-конструктор
        # или ручная сборка не должны проходить гейт с чужим планом).
        try:
            audit = build_sql_audit(artifact.validated_sql)
        except SqlAuditError:
            return _failure(
                FINISH,
                error_class=ERROR_FINISH_GATE_FAILED,
                message=_MESSAGE_FINISH_GATE_FAILED,
                retryable=True,
            )
        sql_tables = {qualified.split(".", 1)[-1].lower() for qualified in audit.tables}
        plan_tables = {table.split(".", 1)[-1].lower() for table in query_plan.tables}
        if sql_tables != plan_tables:
            return _failure(
                FINISH,
                error_class=ERROR_FINISH_GATE_FAILED,
                message=_MESSAGE_FINISH_GATE_FAILED,
                retryable=True,
            )
        # S11020: смешение фильтрованной CASE-метрики и нефильтрованного
        # COUNT(*) в одном запросе — класс ошибки «разные базы строк в
        # метриках одного ответа»; отказ ретраибельный, с подсказкой починки.
        if has_mixed_metric_filters(audit):
            return _failure(
                FINISH,
                error_class=ERROR_FINISH_GATE_FAILED,
                message=_MESSAGE_FINISH_METRIC_FILTER_MISMATCH,
                retryable=True,
                payload={"issues": ["sql:metric_filter_mismatch"]},
            )
        requested_sql = arguments.sql.strip()
        if requested_sql and requested_sql != artifact.validated_sql:
            return _failure(
                FINISH,
                error_class=ERROR_FINISH_GATE_FAILED,
                message=_MESSAGE_FINISH_SQL_MISMATCH,
                retryable=True,
                payload={"issues": ["sql:mismatch"]},
            )
        # S11012: summary — готовый бизнес-ответ для interpret; схемные имена
        # и внутренние маркеры отклоняем на finish (ретраибельно), чтобы модель
        # переформулировала ответ, а не получила безопасный fallback без значения.
        identifiers = world_identifiers(context.permissions)
        normalized_summary = normalize_visible_text(arguments.summary)
        summary_issue = _clarify_text_issue(normalized_summary, identifiers)
        if summary_issue is not None:
            return _failure(
                FINISH,
                error_class=ERROR_FINISH_GATE_FAILED,
                message=_MESSAGE_FINISH_SUMMARY_REJECTED,
                retryable=True,
                payload={"issues": [f"summary:{summary_issue}"]},
            )
        cleaned_summary = sanitize_visible_text(normalized_summary)
        execution = artifact.execution
        final = SolveFinal(
            summary=cleaned_summary,
            sql=artifact.validated_sql,
            row_count=execution.row_count,
            truncated=execution.truncated,
            incomplete=execution.truncated,
        )
        return ToolObservation.success(
            FINISH, {"final": final.model_dump(mode="json")}, final=final
        )

    return handler


# --- Сборка словаря обработчиков ---------------------------------------------


def build_base_tool_handlers(
    *,
    snapshot_store: SchemaSnapshotStore,
    permission_store: PermissionStore,
    vector_store: VectorStore,
    graph_store: SchemaGraphStore,
    executor: SQLExecutor,
    llm: LLMProvider,
    cost_estimator: QueryCostEstimator | None = None,
) -> dict[str, ToolHandler]:
    """Словарь базовых обработчиков (check_cost — только при наличии estimator)."""
    solve_validator = SolveSqlValidationService(graph_store=graph_store)
    handlers: dict[str, ToolHandler] = {
        INSPECT_SCHEMA: make_inspect_schema_handler(
            snapshot_store, permission_store=permission_store
        ),
        SEARCH_KNOWLEDGE: make_search_knowledge_handler(vector_store=vector_store, llm=llm),
        FIND_JOIN_PATHS: make_find_join_paths_handler(
            graph_store,
            permission_store=permission_store,
            vector_store=vector_store,
            entity_resolver=EntityResolver(),
        ),
        VALIDATE_SQL: make_validate_sql_handler(
            permission_store=permission_store, solve_validator=solve_validator
        ),
        EXECUTE_QUERY: make_execute_query_handler(
            permission_store=permission_store,
            solve_validator=solve_validator,
            executor=executor,
        ),
        ASK_CLARIFICATION: make_ask_clarification_handler(),
        FINISH: make_finish_handler(),
    }
    if cost_estimator is not None:
        handlers[CHECK_COST] = make_check_cost_handler(
            permission_store=permission_store,
            solve_validator=solve_validator,
            cost_estimator=cost_estimator,
        )
    return handlers
