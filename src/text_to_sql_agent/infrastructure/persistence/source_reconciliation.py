"""Reconciliation «объявлено / физика / гранты» (S82/BL-067 2.7, ADR-013 §4a.8).

Отчёт строится по трём источникам и **не читает строки бизнес-таблиц**:

- «объявлено» — реестр `agent_data_sources` (скоуп ingest, composition);
- «физика» — результат `PgSourceIntrospector.introspect()` под ролью исполнителя
  `agent_ro` (метаданные/привилегии, один read-only `REPEATABLE READ`);
- «гранты» — поля того же интроспектора (`SourceGrantDrift`, S78/R4 + детализация
  S82/R5: `absent`, `no_select`, `extra_visible`).

Дрейф против предыдущего снимка (`column_drift`/`constraint_drift`/`table_drift`) —
**информационный** класс: изменение физики и есть новая ревизия, оно не блокирует
ingest само по себе. Блокируют только «объявлено, но нет в источнике/снимке» и
«объявлено, но нет SELECT» (`BLOCKING_CLASSES`): по ним writer пишет служебную
строку `incomplete` без детей и без движения указателя (R5).

`reconciliation` — версионированный JSONB снимка (`version`, `verdict`,
`compared_with`, `classes`, `counts`); имена таблиц/колонок живут ТОЛЬКО здесь —
в события трейса уходят счётчики классов (R7). PII/строк данных в отчёте нет.
"""

from dataclasses import dataclass
from typing import Any

from text_to_sql_agent.infrastructure.persistence.source_introspector import (
    SourceColumn,
    SourceConstraint,
    SourceIntrospection,
)
from text_to_sql_agent.infrastructure.persistence.source_snapshot_reader import SourceSnapshot

RECONCILIATION_VERSION = 1
VERDICT_COMPLETE = "complete"
VERDICT_INCOMPLETE = "incomplete"

CLASS_DECLARED_MISSING = "declared_missing"
CLASS_DECLARED_WITHOUT_SELECT = "declared_without_select"
CLASS_VISIBLE_OUTSIDE_ALLOWLIST = "visible_outside_allowlist"
CLASS_TABLE_DRIFT = "table_drift"
CLASS_COLUMN_DRIFT = "column_drift"
CLASS_CONSTRAINT_DRIFT = "constraint_drift"

# Порядок классов стабилен: JSONB и тесты не зависят от порядка вставки.
CLASS_ORDER = (
    CLASS_DECLARED_MISSING,
    CLASS_DECLARED_WITHOUT_SELECT,
    CLASS_VISIBLE_OUTSIDE_ALLOWLIST,
    CLASS_TABLE_DRIFT,
    CLASS_COLUMN_DRIFT,
    CLASS_CONSTRAINT_DRIFT,
)
# Блокирующие классы (R5): снимок не становится текущим, writer пишет
# `incomplete`-строку для диагностики. `extra_visible` — предупреждение,
# дрейф — информационный класс.
BLOCKING_CLASSES = frozenset({CLASS_DECLARED_MISSING, CLASS_DECLARED_WITHOUT_SELECT})

# Поля колонки, расхождение которых считается дрейфом типа/формы (R5).
# S89/BL-100: typmod/identity входят в снимок v2 — их смена обязана быть видна
# (precision `numeric(12,2)` → `numeric(10,2)` и смена identity меняют DDL-доки).
_COLUMN_DRIFT_FIELDS = (
    "ordinal_position",
    "data_type",
    "is_nullable",
    "column_default",
    "type_modifier",
    "is_identity",
    "identity_generation",
)
# Поля ограничения, образующие семантическую идентичность (имя не входит:
# переименование ограничения — не дрейф ключа, прецедент дедупа FK S79/R3).
# S89: `definition` — семантика CHECK-предиката; его смена при том же имени/колонках
# иначе осталась бы невидимой (ADR-013 §4a.13).
_CONSTRAINT_DRIFT_FIELDS = (
    "kind",
    "columns",
    "referenced_table",
    "referenced_columns",
    "on_delete",
    "on_update",
    "definition",
)


@dataclass(frozen=True, slots=True)
class ReconciliationReport:
    """Итог reconciliation одного скоупа; JSONB-совместимый (`as_json`)."""

    verdict: str
    classes: dict[str, list[Any]]
    compared_with: dict[str, Any] | None = None

    @property
    def counts(self) -> dict[str, int]:
        """Счётчики классов — payload события трейса (R7: без имён)."""
        return {name: len(self.classes.get(name, ())) for name in CLASS_ORDER}

    def is_blocking(self) -> bool:
        """Есть ли класс, запрещающий делать снимок текущим (R5)."""
        return any(self.counts[name] for name in BLOCKING_CLASSES)

    def as_json(self) -> dict[str, Any]:
        """Версионированный отчёт для `agent_source_snapshots.reconciliation`."""
        return {
            "version": RECONCILIATION_VERSION,
            "verdict": self.verdict,
            "compared_with": self.compared_with,
            "classes": {name: list(self.classes.get(name, ())) for name in CLASS_ORDER},
            "counts": self.counts,
        }


def build_reconciliation(
    *,
    declared: frozenset[str],
    current: SourceIntrospection,
    previous: SourceSnapshot | None,
) -> ReconciliationReport:
    """Собрать отчёт по объявленному скоупу, текущей физике и прошлому снимку.

    `previous` — предыдущий **complete**-снимок (не последняя строка по
    `taken_at`, R5); `None` — первый ingest скоупа, дрейф пуст.

    `declared_missing` — объявленные таблицы, которых нет в видимой физике
    (нет отношения или нет видимых колонок); `declared_without_select` —
    отношения существуют, но SELECT отозван (детализация пробы S82/R5).
    Классы пересекаются: невидимая таблица попадает в оба — это разные факты
    (снимок/физика vs привилегия), и оба блокируют текущий указатель.
    """
    current_names = frozenset(current.table_names)
    declared_missing = sorted(declared - current_names)
    without_select = sorted(set(current.grants.no_select))
    extra_visible = sorted(current.grants.extra_visible)

    table_drift: list[dict[str, Any]] = []
    column_drift: list[dict[str, Any]] = []
    constraint_drift: list[dict[str, Any]] = []
    if previous is not None:
        before = {table.name: table for table in previous.tables}
        after = {table.name: table for table in current.tables}
        for name in sorted(current_names - frozenset(before)):
            table_drift.append({"table": name, "change": "added"})
        for name in sorted(frozenset(before) - current_names):
            table_drift.append({"table": name, "change": "removed"})
        for name in sorted(current_names & frozenset(before)):
            columns = _column_changes(before[name].columns, after[name].columns)
            if columns:
                column_drift.append({"table": name, **columns})
            constraints = _constraint_changes(before[name].constraints, after[name].constraints)
            if constraints:
                constraint_drift.append({"table": name, **constraints})

    classes: dict[str, list[Any]] = {
        CLASS_DECLARED_MISSING: declared_missing,
        CLASS_DECLARED_WITHOUT_SELECT: without_select,
        CLASS_VISIBLE_OUTSIDE_ALLOWLIST: extra_visible,
        CLASS_TABLE_DRIFT: table_drift,
        CLASS_COLUMN_DRIFT: column_drift,
        CLASS_CONSTRAINT_DRIFT: constraint_drift,
    }
    compared_with = (
        None
        if previous is None
        else {"snapshot_id": previous.snapshot_id, "revision": previous.revision}
    )
    verdict = (
        VERDICT_INCOMPLETE if any(classes[name] for name in BLOCKING_CLASSES) else VERDICT_COMPLETE
    )
    return ReconciliationReport(verdict=verdict, classes=classes, compared_with=compared_with)


def _column_changes(
    before: tuple[SourceColumn, ...], after: tuple[SourceColumn, ...]
) -> dict[str, list[Any]]:
    """Дрейф колонок таблицы: добавленные/удалённые/изменённые поля."""
    before_map = {column.name: column for column in before}
    after_map = {column.name: column for column in after}
    added = sorted(set(after_map) - set(before_map))
    removed = sorted(set(before_map) - set(after_map))
    changed: list[dict[str, Any]] = []
    for name in sorted(set(before_map) & set(after_map)):
        for field in _COLUMN_DRIFT_FIELDS:
            old = getattr(before_map[name], field)
            new = getattr(after_map[name], field)
            if old != new:
                changed.append({"column": name, "field": field, "before": old, "after": new})
    if not (added or removed or changed):
        return {}
    return {"added": added, "removed": removed, "changed": changed}


def _constraint_changes(
    before: tuple[SourceConstraint, ...], after: tuple[SourceConstraint, ...]
) -> dict[str, list[Any]]:
    """Дрейф ограничений: добавленные/удалённые семантические ключи (без имени)."""
    before_keys = {_constraint_key(item): item for item in before}
    after_keys = {_constraint_key(item): item for item in after}
    added_keys = sorted(set(after_keys) - set(before_keys))
    removed_keys = sorted(set(before_keys) - set(after_keys))
    added = [_constraint_payload(after_keys[key]) for key in added_keys]
    removed = [_constraint_payload(before_keys[key]) for key in removed_keys]
    if not (added or removed):
        return {}
    return {"added": added, "removed": removed}


def _constraint_key(constraint: SourceConstraint) -> tuple[Any, ...]:
    """Ключ семантической идентичности — синхронно с `_CONSTRAINT_DRIFT_FIELDS`."""
    referenced = constraint.referenced_columns
    return (
        constraint.kind,
        constraint.columns,
        constraint.referenced_table,
        () if referenced is None else referenced,
        constraint.on_delete,
        constraint.on_update,
        # S89: смена CHECK-предиката при том же имени/колонках — дрейф семантики.
        constraint.definition,
    )


def _constraint_payload(constraint: SourceConstraint) -> dict[str, Any]:
    return {field: getattr(constraint, field) for field in _CONSTRAINT_DRIFT_FIELDS}


__all__ = [
    "BLOCKING_CLASSES",
    "CLASS_COLUMN_DRIFT",
    "CLASS_CONSTRAINT_DRIFT",
    "CLASS_DECLARED_MISSING",
    "CLASS_DECLARED_WITHOUT_SELECT",
    "CLASS_ORDER",
    "CLASS_TABLE_DRIFT",
    "CLASS_VISIBLE_OUTSIDE_ALLOWLIST",
    "RECONCILIATION_VERSION",
    "VERDICT_COMPLETE",
    "VERDICT_INCOMPLETE",
    "ReconciliationReport",
    "build_reconciliation",
]
