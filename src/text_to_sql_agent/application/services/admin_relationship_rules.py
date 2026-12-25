"""Чистые правила валидации ребра реестра связей (S11029, ADR-006 §4.1–4.2).

Слой `application/services`: без IO, по прецеденту `admin_safety.py` (R4
canon-check). Проверяет поля ребра по контракту v1 и по снимку схемы/каталогу:
таблицы ∈ `agent_data_sources` и снимок, колонки ∈ снимок своей стороны,
непустая равная арность ключей, совпадение типов ключевых пар, запрет
self-join, `join_operator='='`, `join_type ∈ {inner,left}`, `cardinality`
контракта, `fanout_guard` только для `1:n`/`n:1`, `weight > 0`, непустые
`meaning`/`domain`/`owner`, плоский `mandatory_predicates` со скалярными
значениями, `temporal`-объект, `intent_tags` без пустых/дублей.

Ошибка валидации — `AdminValidationError` (422); отсутствие/повреждение
снимка — `AdminUnavailableError` (503, fail-closed, как в S11027).
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

from text_to_sql_agent.application.ports.admin import (
    ADMIN_EDGE_ID_MAX_CHARS,
    ADMIN_RELATIONSHIP_COLUMN_MAX_CHARS,
    ADMIN_RELATIONSHIP_JSON_MAX_CHARS,
    ADMIN_RELATIONSHIP_KEY_COLUMNS_MAX_COUNT,
    ADMIN_RELATIONSHIP_NOTE_MAX_CHARS,
    ADMIN_RELATIONSHIP_PREDICATE_KEY_MAX_CHARS,
    ADMIN_RELATIONSHIP_PREDICATE_VALUE_MAX_CHARS,
    ADMIN_RELATIONSHIP_PREDICATES_MAX_COUNT,
    ADMIN_RELATIONSHIP_STATUSES,
    ADMIN_RELATIONSHIP_TAG_MAX_CHARS,
    ADMIN_RELATIONSHIP_TAGS_MAX_COUNT,
    ADMIN_RELATIONSHIP_TEMPORAL_KEY_MAX_CHARS,
    ADMIN_RELATIONSHIP_TEXT_MAX_CHARS,
    ADMIN_RELATIONSHIP_WEIGHT_MAX,
    AdminUnavailableError,
    AdminValidationError,
    RelationshipFields,
)
from text_to_sql_agent.application.ports.schema_graph_store import (
    FANOUT_GUARD_CARDINALITIES,
    RELATIONSHIP_CARDINALITIES,
    SUPPORTED_JOIN_OPERATOR,
    SUPPORTED_RELATIONSHIP_JOIN_TYPES,
)
from text_to_sql_agent.application.services.admin_safety import (
    normalize_optional_text,
    validate_table_name,
)

_EDGE_ID_RE = re.compile(r"^[a-z0-9_]+$")
_COLUMN_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_TABLE_COLUMN_KEY_SEP = "."


def validate_edge_id(value: Any) -> str:
    """`edge_id` — `[a-z0-9_]+` ограниченной длины (S11029)."""
    if (
        not isinstance(value, str)
        or not value
        or len(value) > ADMIN_EDGE_ID_MAX_CHARS
        or not _EDGE_ID_RE.fullmatch(value)
    ):
        raise AdminValidationError("некорректный edge_id")
    return value


def validate_status_filter(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value.strip().lower() not in ADMIN_RELATIONSHIP_STATUSES:
        raise AdminValidationError("некорректный фильтр статуса")
    return value.strip().lower()


def validate_table_filter(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        return None
    return validate_table_name(value.strip())


def validate_domain_filter(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise AdminValidationError("некорректный фильтр домена")
    text = value.strip()
    if not text:
        return None
    if len(text) > ADMIN_RELATIONSHIP_TEXT_MAX_CHARS:
        raise AdminValidationError("фильтр домена слишком длинный")
    return text


def validate_replaced_by(value: str | None) -> str | None:
    if value is None:
        return None
    return validate_edge_id(value)


def snapshot_table_columns(entry: Mapping[str, Any]) -> dict[str, str]:
    """`{колонка: тип}` из записи таблицы распарсенного снимка (нижний регистр)."""
    raw_columns = entry.get("columns", [])
    if not isinstance(raw_columns, list):
        raise AdminUnavailableError("снимок схемы повреждён")
    result: dict[str, str] = {}
    for column in raw_columns:
        if not isinstance(column, Mapping):
            raise AdminUnavailableError("снимок схемы повреждён")
        name = str(column.get("name", "")).strip().lower()
        if not name:
            raise AdminUnavailableError("снимок схемы повреждён")
        raw_type = column.get("type")
        type_name = str(raw_type).strip().lower() if raw_type is not None else ""
        result[name] = type_name
    return result


def validate_relationship_fields(
    *,
    fields: RelationshipFields,
    catalog_tables: frozenset[str],
    snapshot_tables: Mapping[str, Mapping[str, str]],
) -> RelationshipFields:
    """Валидировать/нормализовать поля ребра по каталогу и снимку (fail-closed)."""
    left_table = validate_table_name(fields.left_table.strip())
    right_table = validate_table_name(fields.right_table.strip())
    if left_table == right_table:
        raise AdminValidationError("связь таблицы с самой собой не допускается")
    for table in (left_table, right_table):
        if table not in catalog_tables:
            raise AdminValidationError("таблица отсутствует в каталоге agent_data_sources")
        if table not in snapshot_tables:
            raise AdminValidationError("таблица отсутствует в снимке схемы")

    left_types = snapshot_tables[left_table]
    right_types = snapshot_tables[right_table]
    left_columns = _normalize_columns(
        fields.left_columns, table=left_table, table_columns=left_types, side="left"
    )
    right_columns = _normalize_columns(
        fields.right_columns, table=right_table, table_columns=right_types, side="right"
    )
    if len(left_columns) != len(right_columns):
        raise AdminValidationError("число колонок ключа слева и справа должно совпадать")
    for left_column, right_column in zip(left_columns, right_columns, strict=True):
        left_type = left_types.get(left_column, "")
        right_type = right_types.get(right_column, "")
        if not left_type or not right_type:
            raise AdminUnavailableError("снимок схемы повреждён: отсутствует тип колонки")
        if left_type != right_type:
            raise AdminValidationError("типы ключевых колонок не совпадают")

    if fields.join_operator != SUPPORTED_JOIN_OPERATOR:
        raise AdminValidationError("поддержан только join_operator '='")
    if fields.join_type not in SUPPORTED_RELATIONSHIP_JOIN_TYPES:
        raise AdminValidationError("некорректный join_type")
    if fields.cardinality not in RELATIONSHIP_CARDINALITIES:
        raise AdminValidationError("некорректная cardinality")
    if not isinstance(fields.fanout_guard, bool):
        raise AdminValidationError("некорректный флаг fanout_guard")
    if fields.fanout_guard and fields.cardinality not in FANOUT_GUARD_CARDINALITIES:
        raise AdminValidationError("fanout_guard допустим только для cardinality 1:n или n:1")

    meaning = _required_text(fields.meaning, field="meaning")
    domain = _required_text(fields.domain, field="domain")
    owner = _required_text(fields.owner, field="owner")
    weight = _validate_weight(fields.weight)
    usage_notes = normalize_optional_text(
        fields.usage_notes, field="usage_notes", max_chars=ADMIN_RELATIONSHIP_NOTE_MAX_CHARS
    )
    intent_tags = _normalize_tags(fields.intent_tags)
    mandatory_predicates = _validate_mandatory_predicates(
        fields.mandatory_predicates,
        left_table=left_table,
        right_table=right_table,
        left_types=left_types,
        right_types=right_types,
    )
    temporal = _validate_temporal(fields.temporal)

    return RelationshipFields(
        left_table=left_table,
        left_columns=left_columns,
        right_table=right_table,
        right_columns=right_columns,
        join_operator=fields.join_operator,
        join_type=fields.join_type,
        cardinality=fields.cardinality,
        fanout_guard=fields.fanout_guard,
        mandatory_predicates=mandatory_predicates,
        temporal=temporal,
        meaning=meaning,
        intent_tags=intent_tags,
        usage_notes=usage_notes,
        weight=weight,
        domain=domain,
        owner=owner,
    )


def _normalize_columns(
    raw: Any,
    *,
    table: str,
    table_columns: Mapping[str, str],
    side: str,
) -> tuple[str, ...]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise AdminValidationError(f"некорректный список колонок ({side})")
    if not raw or len(raw) > ADMIN_RELATIONSHIP_KEY_COLUMNS_MAX_COUNT:
        raise AdminValidationError(f"некорректное число колонок ключа ({side})")
    result: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise AdminValidationError(f"некорректная колонка ключа ({side})")
        column = item.strip().lower()
        if (
            not column
            or len(column) > ADMIN_RELATIONSHIP_COLUMN_MAX_CHARS
            or not _COLUMN_RE.fullmatch(column)
        ):
            raise AdminValidationError(f"некорректная колонка ключа ({side})")
        if column not in table_columns:
            raise AdminValidationError(f"колонка {column} отсутствует в снимке таблицы {table}")
        if column in result:
            raise AdminValidationError("дубль колонки в ключе ребра")
        result.append(column)
    return tuple(result)


def _required_text(value: Any, *, field: str) -> str:
    text = normalize_optional_text(value, field=field, max_chars=ADMIN_RELATIONSHIP_TEXT_MAX_CHARS)
    if text is None:
        raise AdminValidationError(f"поле {field} не может быть пустым")
    return text


def _validate_weight(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AdminValidationError("некорректный weight")
    weight = float(value)
    if not math.isfinite(weight) or weight <= 0 or weight > ADMIN_RELATIONSHIP_WEIGHT_MAX:
        raise AdminValidationError("weight должен быть положительным числом")
    return weight


def _normalize_tags(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise AdminValidationError("некорректный список intent_tags")
    if len(raw) > ADMIN_RELATIONSHIP_TAGS_MAX_COUNT:
        raise AdminValidationError("слишком много intent_tags")
    result: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise AdminValidationError("некорректный элемент intent_tags")
        tag = item.strip()
        if not tag:
            raise AdminValidationError("пустой intent_tag")
        if len(tag) > ADMIN_RELATIONSHIP_TAG_MAX_CHARS:
            raise AdminValidationError("intent_tag слишком длинный")
        if tag not in result:
            result.append(tag)
    return tuple(result)


def _validate_scalar(value: Any, *, field: str) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise AdminValidationError(f"некорректное значение {field}")
        return value
    if isinstance(value, str):
        if len(value) > ADMIN_RELATIONSHIP_PREDICATE_VALUE_MAX_CHARS:
            raise AdminValidationError(f"значение {field} слишком длинное")
        return value
    raise AdminValidationError(f"значение {field} должно быть скаляром или null")


def _validate_json_size(document: Any, *, field: str) -> None:
    encoded = json.dumps(document, ensure_ascii=False, separators=(",", ":"))
    if len(encoded) > ADMIN_RELATIONSHIP_JSON_MAX_CHARS:
        raise AdminValidationError(f"поле {field} слишком большое")


def _validate_mandatory_predicates(
    raw: Any,
    *,
    left_table: str,
    right_table: str,
    left_types: Mapping[str, str],
    right_types: Mapping[str, str],
) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise AdminValidationError("mandatory_predicates должен быть объектом")
    if len(raw) > ADMIN_RELATIONSHIP_PREDICATES_MAX_COUNT:
        raise AdminValidationError("слишком много mandatory_predicates")
    result: dict[str, Any] = {}
    for raw_key, raw_value in raw.items():
        if not isinstance(raw_key, str):
            raise AdminValidationError("некорректный ключ mandatory_predicates")
        key = raw_key.strip().lower()
        if not key or len(key) > ADMIN_RELATIONSHIP_PREDICATE_KEY_MAX_CHARS:
            raise AdminValidationError("некорректный ключ mandatory_predicates")
        if _TABLE_COLUMN_KEY_SEP in key:
            table, column = key.split(_TABLE_COLUMN_KEY_SEP, 1)
            if table not in (left_table, right_table):
                raise AdminValidationError("предикат ссылается на таблицу вне ребра")
            if not _COLUMN_RE.fullmatch(column):
                raise AdminValidationError("некорректная колонка mandatory_predicates")
            columns = left_types if table == left_table else right_types
            if column not in columns:
                raise AdminValidationError("колонка mandatory_predicates отсутствует в снимке")
        else:
            column = key
            if not _COLUMN_RE.fullmatch(column):
                raise AdminValidationError("некорректная колонка mandatory_predicates")
            if column not in left_types or column not in right_types:
                raise AdminValidationError("колонка mandatory_predicates отсутствует в снимке")
            key = column
        if key in result:
            raise AdminValidationError("дубль ключа mandatory_predicates")
        result[key] = _validate_scalar(raw_value, field="mandatory_predicates")
    _validate_json_size(result, field="mandatory_predicates")
    return result


def _validate_temporal(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise AdminValidationError("temporal должен быть объектом или null")
    if len(raw) > ADMIN_RELATIONSHIP_PREDICATES_MAX_COUNT:
        raise AdminValidationError("слишком много полей temporal")
    result: dict[str, Any] = {}
    for raw_key, raw_value in raw.items():
        if not isinstance(raw_key, str):
            raise AdminValidationError("некорректный ключ temporal")
        key = raw_key.strip()
        if not key or len(key) > ADMIN_RELATIONSHIP_TEMPORAL_KEY_MAX_CHARS:
            raise AdminValidationError("некорректный ключ temporal")
        if key in result:
            raise AdminValidationError("дубль ключа temporal")
        result[key] = _validate_scalar(raw_value, field="temporal")
    if not result:
        return None
    _validate_json_size(result, field="temporal")
    return result


__all__ = [
    "snapshot_table_columns",
    "validate_domain_filter",
    "validate_edge_id",
    "validate_relationship_fields",
    "validate_replaced_by",
    "validate_status_filter",
    "validate_table_filter",
]
