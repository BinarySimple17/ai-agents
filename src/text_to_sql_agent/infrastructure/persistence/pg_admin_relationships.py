"""Адаптер `AdminRelationships` на PostgreSQL control-плоскости (S11029).

Чтение всех строк `agent_relationships` (не только active-вьюхи) и запись
под `registry_writer` (гранты `ctrl_0003`: SELECT/INSERT/UPDATE, **без DELETE**).
Каждая мутация, записи аудита `agent_admin_audit_log` и постановка refresh
(`enqueue_refresh_in_tx`: новый `running`-job или `rerun_requested=true`)
выполняются в одной транзакции на одном соединении (ADR-015 §4 п.7).

Жизненный цикл (S11029, R2 canon-check): новая версия активного ребра —
`new_edge_id` от клиента, `version+1`, `draft`; старая строка остаётся
`deprecated` с `replaced_by=<new_edge_id>` в той же транзакции (история не
удаляется). `replaced_by` вручную — только на существующее активное ребро.
Дубли `edge_id` (`ON CONFLICT`/UniqueViolation) → `AdminConflictError` (409),
сбой БД — `AdminUnavailableError` с безопасным текстом.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import psycopg

from text_to_sql_agent.application.ports.admin import (
    ADMIN_ACTION_RELATIONSHIP_ACTIVATE,
    ADMIN_ACTION_RELATIONSHIP_CREATE,
    ADMIN_ACTION_RELATIONSHIP_DEPRECATE,
    ADMIN_ACTION_RELATIONSHIP_REPLACE,
    ADMIN_ACTION_RELATIONSHIP_UPDATE,
    ADMIN_OBJECT_TYPE_RELATIONSHIP,
    ADMIN_RELATIONSHIP_STATUS_ACTIVE,
    ADMIN_RELATIONSHIP_STATUS_DEPRECATED,
    ADMIN_RELATIONSHIP_STATUS_DRAFT,
    RELATIONSHIP_CI_REPORT_DEFERRED,
    AdminConflictError,
    AdminNotFoundError,
    AdminUnavailableError,
    AdminValidationError,
    Relationship,
    RelationshipFields,
    RelationshipMutationResult,
)
from text_to_sql_agent.application.ports.sql_executor import CONNECT_TIMEOUT_S
from text_to_sql_agent.infrastructure.memory.errors import shorten_error_message
from text_to_sql_agent.infrastructure.persistence.pg_admin_audit_log import append_audit
from text_to_sql_agent.infrastructure.persistence.pg_refresh_jobs import enqueue_refresh_in_tx

_COLUMNS = (
    "edge_id, version, status, replaced_by, left_table, left_columns, right_table, "
    "right_columns, join_operator, join_type, cardinality, fanout_guard, "
    "mandatory_predicates, temporal, meaning, intent_tags, usage_notes, weight, "
    "domain, owner, reviewed_at, ci_report, created_at"
)
_SELECT_SQL = f"SELECT {_COLUMNS} FROM agent_relationships"
_GET_SQL = f"{_SELECT_SQL} WHERE edge_id = %s"
_GET_FOR_UPDATE_SQL = f"{_GET_SQL} FOR UPDATE"
_LIST_SQL = f"{_SELECT_SQL} WHERE TRUE"
_INSERT_ROW_SQL = (
    "INSERT INTO agent_relationships ("
    "edge_id, version, status, left_table, left_columns, right_table, right_columns, "
    "join_operator, join_type, cardinality, fanout_guard, mandatory_predicates, temporal, "
    "meaning, intent_tags, usage_notes, weight, domain, owner"
    ") VALUES (%s, %s, 'draft', %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, "
    "%s, %s, %s, %s, %s, %s) "
    "ON CONFLICT (edge_id) DO NOTHING "
    f"RETURNING {_COLUMNS}"
)
_UPDATE_DRAFT_SQL = (
    "UPDATE agent_relationships SET "
    "left_table = %s, left_columns = %s, right_table = %s, right_columns = %s, "
    "join_operator = %s, join_type = %s, cardinality = %s, fanout_guard = %s, "
    "mandatory_predicates = %s::jsonb, temporal = %s::jsonb, meaning = %s, "
    "intent_tags = %s, usage_notes = %s, weight = %s, domain = %s, owner = %s "
    "WHERE edge_id = %s AND status = 'draft' "
    f"RETURNING {_COLUMNS}"
)
_DEPRECATE_WITH_REPLACEMENT_SQL = (
    "UPDATE agent_relationships SET status = 'deprecated', replaced_by = %s "
    "WHERE edge_id = %s AND status = 'active' "
    f"RETURNING {_COLUMNS}"
)
_ACTIVATE_SQL = (
    "UPDATE agent_relationships SET status = 'active', reviewed_at = now(), "
    "ci_report = %s::jsonb "
    "WHERE edge_id = %s AND status = 'draft' AND replaced_by IS NULL "
    f"RETURNING {_COLUMNS}"
)
_DEPRECATE_SQL = (
    "UPDATE agent_relationships SET status = 'deprecated', replaced_by = %s "
    "WHERE edge_id = %s AND status IN ('draft', 'active') "
    f"RETURNING {_COLUMNS}"
)
# FOR SHARE сериализует проверку цели с параллельным deprecate: цель не может
# уйти из active между проверкой и UPDATE replaced_by в этой транзакции.
_ACTIVE_TARGET_SQL = (
    "SELECT 1 FROM agent_relationships WHERE edge_id = %s AND status = 'active' LIMIT 1 FOR SHARE"
)


def _json_object_field(value: Any, *, field: str) -> dict[str, Any] | None:
    """JSONB-поле ребра обязано быть объектом/null (иначе безопасный 503)."""
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise AdminUnavailableError(f"реестр связей повреждён: поле {field}") from exc
    if not isinstance(value, dict):
        raise AdminUnavailableError(f"реестр связей повреждён: поле {field}")
    return dict(value)


def _relationship(row: tuple[Any, ...]) -> Relationship:
    (
        edge_id,
        version,
        status,
        replaced_by,
        left_table,
        left_columns,
        right_table,
        right_columns,
        join_operator,
        join_type,
        cardinality,
        fanout_guard,
        mandatory_predicates,
        temporal,
        meaning,
        intent_tags,
        usage_notes,
        weight,
        domain,
        owner,
        reviewed_at,
        ci_report,
        created_at,
    ) = row
    fields = RelationshipFields(
        left_table=str(left_table),
        left_columns=tuple(str(column) for column in (left_columns or ())),
        right_table=str(right_table),
        right_columns=tuple(str(column) for column in (right_columns or ())),
        join_operator=str(join_operator),
        join_type=str(join_type),
        cardinality=str(cardinality),
        fanout_guard=bool(fanout_guard),
        mandatory_predicates=dict(
            _json_object_field(mandatory_predicates, field="mandatory_predicates") or {}
        ),
        temporal=_json_object_field(temporal, field="temporal"),
        meaning=str(meaning),
        intent_tags=tuple(str(tag) for tag in (intent_tags or ())),
        usage_notes=str(usage_notes) if usage_notes is not None else None,
        weight=float(weight),
        domain=str(domain),
        owner=str(owner),
    )
    return Relationship(
        edge_id=str(edge_id),
        version=int(version),
        status=str(status),
        replaced_by=str(replaced_by) if replaced_by is not None else None,
        fields=fields,
        reviewed_at=reviewed_at if isinstance(reviewed_at, datetime) else None,
        ci_report=_json_object_field(ci_report, field="ci_report"),
        created_at=created_at if isinstance(created_at, datetime) else None,
    )


def _safe_relationship(row: tuple[Any, ...]) -> Relationship:
    """Конвертация строки реестра: битые поля — безопасный 503, не 500."""
    try:
        return _relationship(row)
    except AdminUnavailableError:
        raise
    except (TypeError, ValueError) as exc:
        raise AdminUnavailableError("реестр связей повреждён") from exc


def _state(relationship: Relationship) -> dict[str, Any]:
    fields = relationship.fields
    return {
        "edge_id": relationship.edge_id,
        "version": relationship.version,
        "status": relationship.status,
        "replaced_by": relationship.replaced_by,
        "left_table": fields.left_table,
        "left_columns": list(fields.left_columns),
        "right_table": fields.right_table,
        "right_columns": list(fields.right_columns),
        "join_operator": fields.join_operator,
        "join_type": fields.join_type,
        "cardinality": fields.cardinality,
        "fanout_guard": fields.fanout_guard,
        "mandatory_predicates": dict(fields.mandatory_predicates),
        "temporal": fields.temporal,
        "meaning": fields.meaning,
        "intent_tags": list(fields.intent_tags),
        "usage_notes": fields.usage_notes,
        "weight": fields.weight,
        "domain": fields.domain,
        "owner": fields.owner,
        "reviewed_at": (
            relationship.reviewed_at.isoformat() if relationship.reviewed_at is not None else None
        ),
        "ci_report": relationship.ci_report,
    }


def _fields_params(fields: RelationshipFields) -> tuple[Any, ...]:
    return (
        fields.left_table,
        list(fields.left_columns),
        fields.right_table,
        list(fields.right_columns),
        fields.join_operator,
        fields.join_type,
        fields.cardinality,
        fields.fanout_guard,
        json.dumps(fields.mandatory_predicates, ensure_ascii=False, separators=(",", ":")),
        (
            json.dumps(fields.temporal, ensure_ascii=False, separators=(",", ":"))
            if fields.temporal is not None
            else None
        ),
        fields.meaning,
        list(fields.intent_tags),
        fields.usage_notes,
        fields.weight,
        fields.domain,
        fields.owner,
    )


class PgAdminRelationships:
    """Реестр связей `agent_relationships` (control-БД, роль `registry_writer`)."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def list_relationships(
        self,
        *,
        status: str | None = None,
        table: str | None = None,
        domain: str | None = None,
    ) -> list[Relationship]:
        sql = _LIST_SQL
        params: list[Any] = []
        if status is not None:
            sql += " AND status = %s"
            params.append(status)
        if table is not None:
            sql += " AND (left_table = %s OR right_table = %s)"
            params.extend((table, table))
        if domain is not None:
            sql += " AND domain = %s"
            params.append(domain)
        sql += " ORDER BY edge_id"
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                rows = conn.execute(sql, params).fetchall()
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"реестр связей недоступен: {shorten_error_message(str(exc))}"
            ) from exc
        return [_safe_relationship(row) for row in rows]

    def get_relationship(self, edge_id: str) -> Relationship:
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                row = conn.execute(_GET_SQL, (edge_id,)).fetchone()
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"реестр связей недоступен: {shorten_error_message(str(exc))}"
            ) from exc
        if row is None:
            raise AdminNotFoundError("связь не найдена")
        return _safe_relationship(row)

    def create_draft(
        self,
        *,
        actor_user_id: str,
        edge_id: str,
        fields: RelationshipFields,
    ) -> RelationshipMutationResult:
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                with conn.transaction():
                    row = conn.execute(
                        _INSERT_ROW_SQL,
                        (edge_id, 1, *_fields_params(fields)),
                    ).fetchone()
                    if row is None:
                        raise AdminConflictError("связь с таким edge_id уже существует")
                    relationship = _safe_relationship(row)
                    append_audit(
                        conn,
                        actor_user_id=actor_user_id,
                        action=ADMIN_ACTION_RELATIONSHIP_CREATE,
                        object_type=ADMIN_OBJECT_TYPE_RELATIONSHIP,
                        object_id=edge_id,
                        before=None,
                        after=_state(relationship),
                    )
                return RelationshipMutationResult(relationship=relationship)
        except psycopg.errors.UniqueViolation as exc:
            raise AdminConflictError("связь с таким edge_id уже существует") from exc
        except psycopg.errors.CheckViolation as exc:
            raise AdminValidationError("данные ребра нарушают ограничения реестра") from exc
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"реестр связей недоступен: {shorten_error_message(str(exc))}"
            ) from exc

    def update_draft(
        self,
        *,
        actor_user_id: str,
        edge_id: str,
        fields: RelationshipFields,
    ) -> RelationshipMutationResult:
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                with conn.transaction():
                    row = conn.execute(_GET_FOR_UPDATE_SQL, (edge_id,)).fetchone()
                    if row is None:
                        raise AdminNotFoundError("связь не найдена")
                    current = _safe_relationship(row)
                    if current.status != ADMIN_RELATIONSHIP_STATUS_DRAFT:
                        raise AdminConflictError("править можно только черновик")
                    updated_row = conn.execute(
                        _UPDATE_DRAFT_SQL,
                        (*_fields_params(fields), edge_id),
                    ).fetchone()
                    if updated_row is None:
                        raise AdminConflictError("не удалось обновить черновик ребра")
                    updated = _safe_relationship(updated_row)
                    append_audit(
                        conn,
                        actor_user_id=actor_user_id,
                        action=ADMIN_ACTION_RELATIONSHIP_UPDATE,
                        object_type=ADMIN_OBJECT_TYPE_RELATIONSHIP,
                        object_id=edge_id,
                        before=_state(current),
                        after=_state(updated),
                    )
                return RelationshipMutationResult(relationship=updated)
        except psycopg.errors.CheckViolation as exc:
            raise AdminValidationError("данные ребра нарушают ограничения реестра") from exc
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"реестр связей недоступен: {shorten_error_message(str(exc))}"
            ) from exc

    def replace_active(
        self,
        *,
        actor_user_id: str,
        edge_id: str,
        new_edge_id: str,
        fields: RelationshipFields,
    ) -> RelationshipMutationResult:
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                with conn.transaction():
                    row = conn.execute(_GET_FOR_UPDATE_SQL, (edge_id,)).fetchone()
                    if row is None:
                        raise AdminNotFoundError("связь не найдена")
                    current = _safe_relationship(row)
                    if current.status != ADMIN_RELATIONSHIP_STATUS_ACTIVE:
                        raise AdminConflictError("заменить можно только активное ребро")
                    if new_edge_id == edge_id:
                        raise AdminValidationError(
                            "new_edge_id должен отличаться от текущего edge_id"
                        )
                    new_row = conn.execute(
                        _INSERT_ROW_SQL,
                        (new_edge_id, current.version + 1, *_fields_params(fields)),
                    ).fetchone()
                    if new_row is None:
                        raise AdminConflictError("связь с таким edge_id уже существует")
                    new_relationship = _safe_relationship(new_row)
                    old_row = conn.execute(
                        _DEPRECATE_WITH_REPLACEMENT_SQL,
                        (new_edge_id, edge_id),
                    ).fetchone()
                    if old_row is None:
                        raise AdminConflictError("не удалось вывести старое ребро из эксплуатации")
                    old_relationship = _safe_relationship(old_row)
                    append_audit(
                        conn,
                        actor_user_id=actor_user_id,
                        action=ADMIN_ACTION_RELATIONSHIP_REPLACE,
                        object_type=ADMIN_OBJECT_TYPE_RELATIONSHIP,
                        object_id=edge_id,
                        before=_state(current),
                        after=_state(old_relationship),
                    )
                    append_audit(
                        conn,
                        actor_user_id=actor_user_id,
                        action=ADMIN_ACTION_RELATIONSHIP_REPLACE,
                        object_type=ADMIN_OBJECT_TYPE_RELATIONSHIP,
                        object_id=new_edge_id,
                        before=None,
                        after=_state(new_relationship),
                    )
                    refresh_job_id, rerun = enqueue_refresh_in_tx(conn, started_by=actor_user_id)
                return RelationshipMutationResult(
                    relationship=new_relationship,
                    replaced_edge_id=edge_id,
                    refresh_job_id=refresh_job_id,
                    rerun_requested=rerun,
                )
        except psycopg.errors.UniqueViolation as exc:
            raise AdminConflictError("связь с таким edge_id уже существует") from exc
        except psycopg.errors.ForeignKeyViolation as exc:
            raise AdminValidationError("replaced_by указывает на несуществующее ребро") from exc
        except psycopg.errors.CheckViolation as exc:
            raise AdminValidationError("данные ребра нарушают ограничения реестра") from exc
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"реестр связей недоступен: {shorten_error_message(str(exc))}"
            ) from exc

    def activate(self, *, actor_user_id: str, edge_id: str) -> RelationshipMutationResult:
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                with conn.transaction():
                    row = conn.execute(_GET_FOR_UPDATE_SQL, (edge_id,)).fetchone()
                    if row is None:
                        raise AdminNotFoundError("связь не найдена")
                    current = _safe_relationship(row)
                    if current.status != ADMIN_RELATIONSHIP_STATUS_DRAFT:
                        raise AdminConflictError("активировать можно только черновик")
                    if current.replaced_by is not None:
                        raise AdminConflictError("черновик с replaced_by не может быть активирован")
                    activated_row = conn.execute(
                        _ACTIVATE_SQL,
                        (
                            json.dumps(
                                RELATIONSHIP_CI_REPORT_DEFERRED,
                                ensure_ascii=False,
                                separators=(",", ":"),
                            ),
                            edge_id,
                        ),
                    ).fetchone()
                    if activated_row is None:
                        raise AdminConflictError("не удалось активировать черновик ребра")
                    activated = _safe_relationship(activated_row)
                    append_audit(
                        conn,
                        actor_user_id=actor_user_id,
                        action=ADMIN_ACTION_RELATIONSHIP_ACTIVATE,
                        object_type=ADMIN_OBJECT_TYPE_RELATIONSHIP,
                        object_id=edge_id,
                        before=_state(current),
                        after=_state(activated),
                    )
                    refresh_job_id, rerun = enqueue_refresh_in_tx(conn, started_by=actor_user_id)
                return RelationshipMutationResult(
                    relationship=activated,
                    refresh_job_id=refresh_job_id,
                    rerun_requested=rerun,
                )
        except psycopg.errors.CheckViolation as exc:
            raise AdminValidationError("данные ребра нарушают ограничения реестра") from exc
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"реестр связей недоступен: {shorten_error_message(str(exc))}"
            ) from exc

    def deprecate(
        self,
        *,
        actor_user_id: str,
        edge_id: str,
        replaced_by: str | None = None,
    ) -> RelationshipMutationResult:
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                with conn.transaction():
                    row = conn.execute(_GET_FOR_UPDATE_SQL, (edge_id,)).fetchone()
                    if row is None:
                        raise AdminNotFoundError("связь не найдена")
                    current = _safe_relationship(row)
                    if current.status == ADMIN_RELATIONSHIP_STATUS_DEPRECATED:
                        raise AdminConflictError("ребро уже выведено из эксплуатации")
                    if replaced_by is not None:
                        if replaced_by == edge_id:
                            raise AdminValidationError(
                                "replaced_by не может указывать на само ребро"
                            )
                        target = conn.execute(_ACTIVE_TARGET_SQL, (replaced_by,)).fetchone()
                        if target is None:
                            raise AdminValidationError(
                                "replaced_by должен указывать на существующее активное ребро"
                            )
                    updated_row = conn.execute(
                        _DEPRECATE_SQL,
                        (replaced_by, edge_id),
                    ).fetchone()
                    if updated_row is None:
                        raise AdminConflictError("не удалось вывести ребро из эксплуатации")
                    updated = _safe_relationship(updated_row)
                    append_audit(
                        conn,
                        actor_user_id=actor_user_id,
                        action=ADMIN_ACTION_RELATIONSHIP_DEPRECATE,
                        object_type=ADMIN_OBJECT_TYPE_RELATIONSHIP,
                        object_id=edge_id,
                        before=_state(current),
                        after=_state(updated),
                    )
                    was_active = current.status == ADMIN_RELATIONSHIP_STATUS_ACTIVE
                    refresh_job_id: int | None = None
                    rerun = False
                    if was_active:
                        refresh_job_id, rerun = enqueue_refresh_in_tx(
                            conn, started_by=actor_user_id
                        )
                return RelationshipMutationResult(
                    relationship=updated,
                    refresh_job_id=refresh_job_id,
                    rerun_requested=rerun,
                )
        except psycopg.errors.ForeignKeyViolation as exc:
            raise AdminValidationError("replaced_by указывает на несуществующее ребро") from exc
        except psycopg.errors.CheckViolation as exc:
            raise AdminValidationError("данные ребра нарушают ограничения реестра") from exc
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"реестр связей недоступен: {shorten_error_message(str(exc))}"
            ) from exc
