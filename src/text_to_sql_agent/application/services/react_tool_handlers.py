"""Базовые обработчики инструментов solve (S11005, ADR-014 §4.3–4.4).

Шесть инструментов за существующими портами, без IO-знаний в узлах и без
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
- `execute_query` — единственный путь исполнения: повторная проверка
  валидации/прав ДО вызова `SQLExecutor`, затем read-only канал;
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
from text_to_sql_agent.application.ports.schema_graph_store import (
    JOIN_PATH_CANDIDATES_K,
    JoinPath,
    SchemaGraphError,
    SchemaGraphStore,
)
from text_to_sql_agent.application.ports.schema_snapshot import SchemaSnapshot, SchemaSnapshotStore
from text_to_sql_agent.application.ports.sql_executor import (
    QueryRequest,
    SQLExecutionError,
    SQLExecutor,
    SQLFailureClass,
)
from text_to_sql_agent.application.ports.tool import ToolContext, ToolHandler
from text_to_sql_agent.application.ports.vector_store import (
    KnowledgeDocument,
    VectorStore,
    VectorStoreError,
)
from text_to_sql_agent.application.services.solve_sql_validation import (
    SolveSqlCheck,
    SolveSqlValidationService,
)
from text_to_sql_agent.application.services.tool_catalog import (
    EXECUTE_QUERY,
    FIND_JOIN_PATHS,
    FINISH,
    INSPECT_SCHEMA,
    SEARCH_KNOWLEDGE,
    VALIDATE_SQL,
    ExecuteQueryArgs,
    FindJoinPathsArgs,
    FinishArgs,
    InspectSchemaArgs,
    SearchKnowledgeArgs,
    ValidateSqlArgs,
)
from text_to_sql_agent.application.services.tool_gateway import ERROR_BUDGET_EXHAUSTED
from text_to_sql_agent.domain.solve import SolveArtifact, SolveFinal, ToolObservation
from text_to_sql_agent.domain.sql_validation import ValidationOutcome

# Классы ошибок наблюдений инструментов solve (стабильные имена для модели/трейса)
ERROR_ACL_DENIED = "policy_denied"
ERROR_CATALOG_UNAVAILABLE = "catalog_unavailable"
ERROR_EMBEDDING_UNAVAILABLE = "embedding_unavailable"
ERROR_FINISH_GATE_FAILED = "finish_gate_failed"
ERROR_GRAPH_UNAVAILABLE = "graph_unavailable"
ERROR_KNOWLEDGE_UNAVAILABLE = "knowledge_unavailable"
ERROR_SCHEMA_SNAPSHOT_MISSING = "schema_snapshot_missing"
ERROR_SCHEMA_UNAVAILABLE = "schema_unavailable"
ERROR_SQL_VALIDATION_FAILED = "sql_validation_failed"

__all__ = [
    "build_base_tool_handlers",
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

_MESSAGE_SCHEMA_SNAPSHOT_MISSING = "снимок схемы недоступен — схема не может быть показана"
_MESSAGE_SCHEMA_UNAVAILABLE = "снимок схемы временно недоступен — повторите позже"
_MESSAGE_SCHEMA_CORRUPT = "снимок схемы повреждён — схема не может быть показана"
_MESSAGE_EMBEDDING_BUDGET_EXHAUSTED = "исчерпан бюджет прогона — поисковый вектор недоступен"
_MESSAGE_CATALOG_UNAVAILABLE = "каталог мира недоступен — проверка прав невозможна"
_MESSAGE_KNOWLEDGE_UNAVAILABLE = "хранилище знаний временно недоступно"
_MESSAGE_EMBEDDING_UNAVAILABLE = "поисковый вектор недоступен — повторите позже"
_MESSAGE_GRAPH_UNAVAILABLE = "граф связей временно недоступен — пути не получены"
_MESSAGE_VALIDATION_FAILED = "SQL не прошёл валидацию: исправьте запрос по issues"
_MESSAGE_POLICY_DENIED = "действие отклонено политикой доступа"
_MESSAGE_FINISH_GATE_FAILED = (
    "finish отклонён: нужны актуальные валидированный SQL, план и результат исполнения"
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

    Побитый снимок не превращается в «пустой мир»: None означает отказ
    инструмента (`schema_unavailable`), а не успешный ответ без таблиц.
    """
    if not isinstance(snapshot.columns, Mapping):
        return None
    raw = snapshot.columns.get("tables")
    if not isinstance(raw, list):
        return None
    result: dict[str, dict[str, Any]] = {}
    for entry in raw:
        if not isinstance(entry, Mapping):
            return None
        table_raw = entry.get("table")
        raw_columns = entry.get("columns")
        if not isinstance(table_raw, str) or not table_raw.strip():
            return None
        if not isinstance(raw_columns, list):
            return None
        for column in raw_columns:
            if not isinstance(column, Mapping):
                return None
            name = column.get("name")
            if not isinstance(name, str) or not name.strip():
                return None
        result[table_raw.strip().lower()] = dict(entry)
    return result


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


def make_inspect_schema_handler(snapshot_store: SchemaSnapshotStore) -> ToolHandler:
    """Обработчик inspect_schema: снимок схемы, фильтр прав по таблицам/колонкам."""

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
            table_payload: dict[str, Any] = {
                "table": table,
                "description": entry.get("description"),
                "columns": columns_payload,
            }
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
        try:
            documents = vector_store.search(
                arguments.query,
                list(vectors[0]),
                ctx=run_ctx,
                top_k=arguments.top_k,
            )
        except (VectorStoreError, ValueError):
            return _failure(
                SEARCH_KNOWLEDGE,
                error_class=ERROR_KNOWLEDGE_UNAVAILABLE,
                message=_MESSAGE_KNOWLEDGE_UNAVAILABLE,
                retryable=True,
            )
        visible = [doc for doc in documents if _document_visible(doc, context.allowed_tables)]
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


def make_find_join_paths_handler(graph_store: SchemaGraphStore) -> ToolHandler:
    """Обработчик find_join_paths: пути из активного графа + однотабличный вариант."""

    def handler(arguments: FindJoinPathsArgs, context: ToolContext) -> ToolObservation:
        requested = [str(table).strip().lower() for table in arguments.tables]
        allowed: list[str] = []
        for table in requested:
            if table in context.allowed_tables and table not in allowed:
                allowed.append(table)
        run_ctx = _effective_run_context(context)
        single_table = [{"table": table, "join_needed": False} for table in allowed]
        if len(allowed) < 2:
            return ToolObservation.success(
                FIND_JOIN_PATHS,
                {
                    "tables": allowed,
                    "join_needed": False,
                    "single_table": single_table,
                    "paths": [],
                    "disconnected": [],
                },
            )

        paths_payload: list[dict[str, Any]] = []
        seen_paths: set[tuple[str, ...]] = set()
        disconnected: list[dict[str, str]] = []
        try:
            for index, left in enumerate(allowed):
                for right in allowed[index + 1 :]:
                    found = graph_store.find_join_paths(
                        left,
                        right,
                        ctx=run_ctx,
                        allowed_tables=context.allowed_tables,
                        k=_JOIN_PATH_CANDIDATES_K,
                    )
                    usable = [path for path in found if set(path.tables) <= context.allowed_tables]
                    if not usable:
                        disconnected.append({"from": left, "to": right})
                        continue
                    for path in usable:
                        key = tuple(edge.rel_id for edge in path.edges)
                        if key in seen_paths:
                            continue
                        seen_paths.add(key)
                        paths_payload.append(_path_payload(path))
        except SchemaGraphError:
            return _failure(
                FIND_JOIN_PATHS,
                error_class=ERROR_GRAPH_UNAVAILABLE,
                message=_MESSAGE_GRAPH_UNAVAILABLE,
                retryable=True,
            )
        return ToolObservation.success(
            FIND_JOIN_PATHS,
            {
                "tables": allowed,
                "join_needed": bool(paths_payload),
                "single_table": single_table,
                "paths": paths_payload,
                "disconnected": disconnected,
            },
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
    return {
        "outcome": "ok",
        "issues": [],
        "enforced_limit": check.verdict.enforced_limit,
        "sql": check.sql,
        "plan": check.join_plan.model_dump(mode="json") if check.join_plan else None,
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
        assert check is not None and check.join_plan is not None
        artifact = SolveArtifact().with_validation(check.sql, check.join_plan)
        return ToolObservation.success(VALIDATE_SQL, _validation_payload(check), artifact=artifact)

    return handler


def _execution_failure(exc: SQLExecutionError) -> ToolObservation:
    """SQL-сбой канала → безопасное структурированное наблюдение.

    READ_ONLY — отказ контура прав/транзакции, а не временный сбой: повтор
    того же SQL бессмысленен → неретраибельное наблюдение (немедленный degrade).
    """
    failure_class = exc.error_class
    if failure_class is SQLFailureClass.PERMISSION_DENIED:
        return _failure(
            EXECUTE_QUERY,
            error_class=ERROR_ACL_DENIED,
            message=_MESSAGE_POLICY_DENIED,
            retryable=False,
            policy_denied=True,
        )
    return _failure(
        EXECUTE_QUERY,
        error_class=failure_class.value,
        message=f"SQL не выполнен (класс: {failure_class.value})",
        retryable=failure_class is not SQLFailureClass.READ_ONLY,
    )


def make_execute_query_handler(
    *,
    permission_store: PermissionStore,
    solve_validator: SolveSqlValidationService,
    executor: SQLExecutor,
) -> ToolHandler:
    """Обработчик execute_query: повторная проверка валидации/прав → SQLExecutor."""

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
        payload = {
            "sql": check.sql,
            "plan": check.join_plan.model_dump(mode="json") if check.join_plan else None,
            "columns": list(result.columns),
            "row_count": result.row_count,
            "truncated": result.truncated,
            "rows": _json_safe(result.rows),
        }
        assert check.join_plan is not None
        artifact = SolveArtifact().with_execution(
            check.sql,
            check.join_plan,
            row_count=result.row_count,
            truncated=result.truncated,
        )
        return ToolObservation.success(EXECUTE_QUERY, payload, artifact=artifact)

    return handler


# --- finish -------------------------------------------------------------------


def make_finish_handler() -> ToolHandler:
    """Обработчик finish: гейт артефакта (валидированный SQL + план + результат)."""

    def handler(arguments: FinishArgs, context: ToolContext) -> ToolObservation:
        artifact: SolveArtifact | None = context.artifact
        if artifact is None or artifact.validated_sql is None or artifact.join_plan is None:
            return _failure(
                FINISH,
                error_class=ERROR_FINISH_GATE_FAILED,
                message=_MESSAGE_FINISH_GATE_FAILED,
                retryable=True,
            )
        if artifact.execution is None or artifact.execution.sql != artifact.validated_sql:
            return _failure(
                FINISH,
                error_class=ERROR_FINISH_GATE_FAILED,
                message=_MESSAGE_FINISH_GATE_FAILED,
                retryable=True,
            )
        requested_sql = arguments.sql.strip()
        if requested_sql and requested_sql != artifact.validated_sql:
            return _failure(
                FINISH,
                error_class=ERROR_FINISH_GATE_FAILED,
                message=_MESSAGE_FINISH_GATE_FAILED,
                retryable=True,
            )
        execution = artifact.execution
        final = SolveFinal(
            summary=arguments.summary,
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
) -> dict[str, ToolHandler]:
    """Словарь шести базовых обработчиков для `build_react_runtime(handlers=...)`."""
    solve_validator = SolveSqlValidationService(graph_store=graph_store)
    return {
        INSPECT_SCHEMA: make_inspect_schema_handler(snapshot_store),
        SEARCH_KNOWLEDGE: make_search_knowledge_handler(vector_store=vector_store, llm=llm),
        FIND_JOIN_PATHS: make_find_join_paths_handler(graph_store),
        VALIDATE_SQL: make_validate_sql_handler(
            permission_store=permission_store, solve_validator=solve_validator
        ),
        EXECUTE_QUERY: make_execute_query_handler(
            permission_store=permission_store,
            solve_validator=solve_validator,
            executor=executor,
        ),
        FINISH: make_finish_handler(),
    }
