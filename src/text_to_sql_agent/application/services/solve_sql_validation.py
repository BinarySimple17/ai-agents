"""Код-валидация SQL solve-фазы: план из графа + скелет + AST-валидатор (S11005).

Ruling R1 canon-check S11005 (Q6 blocker): инструменты `validate_sql` и
`execute_query` не принимают plan-less режим — проходят тот же рубеж ADR-005/
ADR-014, что и FSM: код собирает типизированный `JoinPlan` из активного графа
(однотабличный — zero-edge `build_skeleton`), строит `Skeleton` и вызывает
существующий `ValidateSqlService.validate` (скелет/план/fan-out/ACL/функции).
Таблицы/колонки/права проверяются ДО сборки плана (`domain.validate_sql_access`),
чтобы ACL-отказ (`denied`) не маскировался «нет пути в графе».

Модель план/рёбра не строит: таблицы берутся из её SQL, но рёбра/ключи/типы
джойнов — только из активного графа/реестра (`find_join_paths` +
`path_semantics`); путь, которого нет в графе, — наблюдение-hallucination для
ремонта. Полная фильтрация кандидатов и EntityResolver — S11007.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from text_to_sql_agent.application.ports.schema_graph_store import (
    JOIN_PATH_CANDIDATES_K,
    JoinEdge,
    JoinPath,
    SchemaGraphStore,
)
from text_to_sql_agent.application.ports.sql_executor import ROW_LIMIT
from text_to_sql_agent.application.services.plan_candidates import (
    build_join_plan_from_edges,
)
from text_to_sql_agent.application.services.validate_sql_service import (
    SqlAuditError,
    ValidateSqlService,
    build_sql_audit,
)
from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.domain.join_plan import JoinPlan, validate_join_plan
from text_to_sql_agent.domain.query_plan import QueryPlan, query_plan_matches_join_plan
from text_to_sql_agent.domain.skeleton import Skeleton, build_skeleton
from text_to_sql_agent.domain.sql_validation import (
    SqlAudit,
    ValidationOutcome,
    ValidationVerdict,
    validate_sql_access,
)

# k путей-кандидатов на пару для код-сборки плана solve: общая константа
# порта (ADR-003 §4); из кандидатов берётся первый, целиком добавляющий новую
# таблицу без уже введённых промежуточных. Полная фильтрация — S11007.
_PLAN_PATH_K = JOIN_PATH_CANDIDATES_K


class SolvePlanError(Exception):
    """План solve не собран из активного графа (hallucination-наблюдение)."""

    def __init__(self, issues: Sequence[str]) -> None:
        self.issues = tuple(issues)
        super().__init__("; ".join(self.issues))


@dataclass(frozen=True, slots=True)
class SolveSqlCheck:
    """Результат проверки SQL solve: вердикт + проверенный текст + план."""

    verdict: ValidationVerdict
    sql: str
    join_plan: JoinPlan | None = None
    query_plan: QueryPlan | None = None


def _bare_table(name: str) -> str:
    """bare-имя таблицы (нижний регистр, без схемы) — ключ прав/реестра."""
    return name.rsplit(".", 1)[-1].strip().lower()


def _ordered_tables(audit: SqlAudit) -> list[str]:
    """Таблицы запроса в порядке появления: FROM → JOIN → прочие ссылки."""
    ordered: list[str] = []

    def add(name: str) -> None:
        bare = _bare_table(name)
        if bare and bare not in ordered:
            ordered.append(bare)

    if audit.from_table:
        add(audit.from_table)
    for join in audit.joins:
        add(join.table)
    for table in audit.tables:
        add(table)
    return ordered


def _extension_path(
    current_tables: Sequence[str],
    target: str,
    *,
    seen: set[str],
    graph_store: SchemaGraphStore,
    run_ctx: RunContext,
    allowed_tables: frozenset[str],
) -> JoinPath | None:
    """Путь к новой таблице от ЛЮБОЙ уже введённой (остов, не жадная цепочка).

    Звезда `orders+customers+order_items` валидна: после `orders→customers`
    путь к `order_items` ищется от обеих введённых таблиц, а не только от
    последней (`customers→orders→order_items` замыкался бы на `orders`).
    Кандидат принимается, только если это простой путь с концом `target` и
    промежуточными таблицами вне уже введённых (иначе цикл/дубль в плане).
    """
    for source in current_tables:
        paths = graph_store.find_join_paths(
            source,
            target,
            ctx=run_ctx,
            allowed_tables=allowed_tables,
            k=_PLAN_PATH_K,
        )
        for path in paths:
            tables = path.tables
            if len(tables) < 2 or tables[0] != source or tables[-1] != target:
                continue
            if len(set(tables)) != len(tables):
                continue
            if any(table in seen for table in tables[1:-1]):
                continue
            return path
    return None


def build_solve_join_plan(
    audit: SqlAudit,
    *,
    graph_store: SchemaGraphStore,
    run_ctx: RunContext,
    allowed_tables: frozenset[str],
    permissions: Mapping[str, Sequence[str]],
) -> JoinPlan:
    """Собрать JoinPlan кодом: однотабличный zero-edge или цепочка из графа."""
    ordered = _ordered_tables(audit)
    if not ordered:
        raise SolvePlanError(("запрос не содержит таблиц мира агента",))
    graph_version = graph_store.graph_version()
    if len(ordered) == 1:
        return JoinPlan(tables=[ordered[0]], edges=[], graph_version=graph_version)

    plan_tables: list[str] = [ordered[0]]
    seen: set[str] = {ordered[0]}
    raw_edges: list[JoinEdge] = []
    for target in ordered[1:]:
        if target in seen:
            # Таблица уже введена промежуточным узлом пути ранее — дублировать
            # её в плане нельзя (self-join/цикл); запрос уже покрыт остовом.
            continue
        path = _extension_path(
            plan_tables,
            target,
            seen=seen,
            graph_store=graph_store,
            run_ctx=run_ctx,
            allowed_tables=allowed_tables,
        )
        if path is None:
            raise SolvePlanError(
                (f"нет активного пути в графе к {target} — джойн не выдумывается",)
            )
        for edge in path.edges:
            raw_edges.append(edge)
        for table in path.tables[1:]:
            if table in seen:
                raise SolvePlanError(
                    (f"путь к {target} замыкается на таблицу {table} — цикл не поддерживается",)
                )
            seen.add(table)
            plan_tables.append(table)

    rel_ids = list(dict.fromkeys(edge.rel_id for edge in raw_edges))
    semantics = graph_store.path_semantics(rel_ids, ctx=run_ctx)
    sem_by_rel = {sem.rel_id: sem for sem in semantics}
    try:
        # Единый ассемблер S11007 (тот же, что V5 и find_join_paths): ключи/
        # тип/fan-out из семантики, LEFT-ориентация и temporal-допущения.
        plan = build_join_plan_from_edges(
            plan_tables,
            raw_edges,
            sem_by_rel=sem_by_rel,
            graph_version=graph_version,
        )
    except ValueError as exc:
        raise SolvePlanError((str(exc),)) from exc
    issues = validate_join_plan(plan, permissions=permissions, active_rel_ids=frozenset(rel_ids))
    if issues:
        raise SolvePlanError(issues)
    return plan


def _match_candidate(plan: JoinPlan, candidates: Sequence[QueryPlan]) -> QueryPlan | None:
    """Кандидат `find_join_paths`, совпавший с SQL-планом (таблицы + graph_version).

    Кандидат с непокрытыми `required_tables` недействителен (R1 S11007): SQL-план
    без обязательного якоря не должен становиться артефактом даже при усечённом
    списке кандидатов.
    """
    for candidate in candidates:
        if candidate.covers_required() and query_plan_matches_join_plan(candidate, plan):
            return candidate
    return None


class SolveSqlValidationService:
    """Полный рубеж SQL solve: precheck ACL → план из графа → скелет → валидатор."""

    def __init__(
        self,
        *,
        graph_store: SchemaGraphStore,
        validate_service: ValidateSqlService | None = None,
    ) -> None:
        self._graph_store = graph_store
        self._validate_service = validate_service or ValidateSqlService()

    def check(
        self,
        sql: str,
        *,
        permissions: Mapping[str, Sequence[str]],
        data_catalog: frozenset[str] | set[str],
        columns_catalog: Mapping[str, Sequence[str]] | None,
        allowed_tables: frozenset[str],
        run_ctx: RunContext,
        candidates: Sequence[QueryPlan] = (),
    ) -> SolveSqlCheck:
        """Проверить SQL тем же рубежом, что FSM: вердикт + план + текст.

        ``candidates`` — код-кандидаты `find_join_paths` (R1 S11007): при их
        наличии SQL-план обязан совпасть с одним из них по набору таблиц и
        `graph_version`, иначе ретраибельное наблюдение-невозможность ремонта.
        Без кандидатов — текущее поведение (SQL-план из графа).
        """
        try:
            audit = build_sql_audit(sql)
        except SqlAuditError as exc:
            return SolveSqlCheck(
                verdict=ValidationVerdict(
                    outcome=ValidationOutcome.HALLUCINATION,
                    issues=(f"SQL отвергнут по форме: {exc.reason}",),
                    enforced_limit=ROW_LIMIT,
                ),
                sql=sql,
            )
        precheck = validate_sql_access(
            audit,
            permissions=permissions,
            data_catalog=data_catalog,
            row_limit=ROW_LIMIT,
            columns_catalog=columns_catalog,
        )
        if precheck.outcome is not ValidationOutcome.OK:
            return SolveSqlCheck(verdict=precheck, sql=sql)
        try:
            plan = build_solve_join_plan(
                audit,
                graph_store=self._graph_store,
                run_ctx=run_ctx,
                allowed_tables=allowed_tables,
                permissions=permissions,
            )
            skeleton: Skeleton = build_skeleton(plan)
        except SolvePlanError as exc:
            return SolveSqlCheck(
                verdict=ValidationVerdict(
                    outcome=ValidationOutcome.HALLUCINATION,
                    issues=exc.issues,
                    enforced_limit=ROW_LIMIT,
                ),
                sql=sql,
            )
        except ValueError as exc:
            return SolveSqlCheck(
                verdict=ValidationVerdict(
                    outcome=ValidationOutcome.HALLUCINATION,
                    issues=(f"план джойнов не собран: {exc}",),
                    enforced_limit=ROW_LIMIT,
                ),
                sql=sql,
            )
        result = self._validate_service.validate(
            sql,
            skeleton=skeleton,
            join_plan=plan,
            skeleton_hash=skeleton.skeleton_hash,
            permissions=permissions,
            data_catalog=data_catalog,
            row_limit=ROW_LIMIT,
            columns_catalog=columns_catalog,
        )
        if result.verdict.outcome is not ValidationOutcome.OK:
            return SolveSqlCheck(verdict=result.verdict, sql=result.sql)
        matched = _match_candidate(plan, candidates)
        if candidates and matched is None:
            version_only = any(
                frozenset(candidate.tables) == frozenset(plan.tables)
                and candidate.graph_version != plan.graph_version
                for candidate in candidates
            )
            issue = (
                "кандидаты плана find_join_paths собраны по другой версии графа: "
                "повторите find_join_paths"
                if version_only
                else "SQL не соответствует кандидатам плана find_join_paths: "
                "используйте таблицы одного из предложенных путей"
            )
            return SolveSqlCheck(
                verdict=ValidationVerdict(
                    outcome=ValidationOutcome.HALLUCINATION,
                    issues=(issue,),
                    enforced_limit=ROW_LIMIT,
                ),
                sql=result.sql,
            )
        query_plan = QueryPlan(
            join_plan=plan,
            required_tables=matched.required_tables if matched is not None else (),
        )
        return SolveSqlCheck(
            verdict=result.verdict,
            sql=result.sql,
            join_plan=plan,
            query_plan=query_plan,
        )
