"""Писатель снимка каталога источника и очереди FK-кандидатов (S79/BL-067 2.3–2.4).

Рулинги ARCH-GATE S79 (ADR-013 §4a.5):

- **R2 — идемпотентность.** Одна транзакция control на запуск: advisory-lock,
  затем SELECT по `(ds_id, schema_name, revision)` среди `complete`. Три исхода:
  строка текущая — no-op (ноль записей, код 0); строка историческая —
  ре-активация только указателя (содержимое не перезаписывается, S77);
  строки нет — новая строка, дочерние, очередь. Параллельный запуск —
  `pg_try_advisory_xact_lock` с именованным ключом: занят — отказ без ожидания.
- **R3 — очередь FK.** Идентичность — содержимое без `constraint_name`;
  массивы ключа — в исходном порядке; дедуп в памяти до INSERT (два
  ограничения с одинаковым содержимым в одном операторе дают «cannot affect
  row a second time»), затем `ON CONFLICT ON CONSTRAINT ... DO NOTHING`.
  `status` меняет только владелец; `last_seen_at` нет — запись ingest остаётся
  буквальным INSERT-only.
- **R4 — писатель/исходы.** Пишет только сервисный `POSTGRES_DSN` (владелец
  control-объектов); отдельной ingest-роли нет — INSERT-only очереди держит
  код с тестом, а не гранты. `missing_select` непуст — отказ до записи,
  указатель не двигается (текущим не станет снимок без объявленной таблицы).
  Сбой — откат всей транзакции; в текст ошибки уходит только sqlstate.
- **R5 — слои.** SQL-константы и скобка транзакции — здесь; DSN/скоупы — в
  composition; вывод и коды выхода — в `apps/ingest_source_catalog.py`.
"""

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal

import psycopg

from text_to_sql_agent.application.ports.sql_executor import CONNECT_TIMEOUT_S
from text_to_sql_agent.infrastructure.persistence.source_introspector import (
    SourceConstraint,
    SourceIntrospection,
    SourceTable,
    snapshot_revision,
)
from text_to_sql_agent.infrastructure.persistence.source_reconciliation import (
    BLOCKING_CLASSES,
    CLASS_DECLARED_MISSING,
    CLASS_DECLARED_WITHOUT_SELECT,
    CLASS_VISIBLE_OUTSIDE_ALLOWLIST,
    VERDICT_COMPLETE,
    VERDICT_INCOMPLETE,
    ReconciliationReport,
)

ACTION_CREATED = "created"
ACTION_REACTIVATED = "reactivated"
ACTION_NOOP = "noop"
ACTION_INCOMPLETE = "incomplete"

_SNAPSHOT_STATUS_COMPLETE = "complete"
_SNAPSHOT_STATUS_INCOMPLETE = "incomplete"

# Ключ advisory-блокировки ingest: b"SRCINGST" как bigint — стабилен между
# процессами/запусками (поэлементная случайность здесь не нужна: блокируется
# один офлайн-процесс ingest на control plane). Транзакционная форма блокировки
# снимается коммитом/откатом автоматически.
_INGEST_LOCK_KEY = int.from_bytes(b"SRCINGST", "big")

_FIND_REVISION_SQL = (
    "SELECT snapshot_id, is_current FROM agent_source_snapshots "
    "WHERE ds_id = %s AND schema_name = %s AND revision = %s AND status = %s"
)

_CLEAR_CURRENT_SQL = (
    "UPDATE agent_source_snapshots SET is_current = false "
    "WHERE ds_id = %s AND schema_name = %s AND is_current"
)

_INSERT_SNAPSHOT_SQL = (
    "INSERT INTO agent_source_snapshots "
    "(ds_id, schema_name, revision, status, reconciliation, is_current) "
    "VALUES (%s, %s, %s, %s, %s::jsonb, false) RETURNING snapshot_id"
)

_SET_CURRENT_SQL = "UPDATE agent_source_snapshots SET is_current = true WHERE snapshot_id = %s"

# Служебные строки (incomplete/error) разрешаются успешным complete-ingest: иначе
# после восстановления гранта/реестра гейт свежести навсегда видит «более новый
# incomplete» и блокирует прогоны (ревью S82 C1). Удаляем в той же транзакции.
_CLEAR_SERVICE_ROWS_SQL = (
    "DELETE FROM agent_source_snapshots "
    "WHERE ds_id = %s AND schema_name = %s AND status <> 'complete'"
)

_INSERT_TABLE_SQL = (
    "INSERT INTO agent_source_tables (snapshot_id, table_name, comment) VALUES (%s, %s, %s)"
)

_INSERT_COLUMN_SQL = (
    "INSERT INTO agent_source_columns (snapshot_id, table_name, column_name, "
    "ordinal_position, data_type, is_nullable, column_default, comment) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
)

_INSERT_CONSTRAINT_SQL = (
    "INSERT INTO agent_source_constraints (snapshot_id, table_name, constraint_name, "
    "constraint_type, columns, referenced_table, referenced_columns, on_delete, on_update) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
)

_INSERT_FK_CANDIDATE_SQL = (
    "INSERT INTO agent_fk_candidates "
    "(ds_id, schema_name, left_table, left_columns, right_table, right_columns) "
    "VALUES (%s, %s, %s, %s, %s, %s) "
    "ON CONFLICT ON CONSTRAINT uq_agent_fk_candidates_identity DO NOTHING"
)


class SourceSnapshotWriteError(RuntimeError):
    """Запись снимка не выполнена; текст безопасен (без DSN/host/user)."""


class SourceSnapshotIncompleteError(SourceSnapshotWriteError):
    """Снимок неполон (missing_select): запись запрещена, указатель не двигается."""


class SourceIngestAlreadyRunningError(SourceSnapshotWriteError):
    """Параллельный ingest держит advisory-lock: отказ без ожидания (R2)."""


@dataclass(frozen=True, slots=True)
class FkCandidate:
    """FK-кандидат: ссылающаяся таблица → referenced, колонки в порядке ключа."""

    left_table: str
    left_columns: tuple[str, ...]
    right_table: str
    right_columns: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SnapshotCandidate:
    """Вход writer'а: физика скоупа + отчёт reconciliation (S82/R5).

    `reconciliation=None` — прямой вызов без отчёта (тесты/служебные пути):
    writer выводит блокеры из `SourceGrantDrift` (missing_select/no_select), а
    остальные классы считает пустыми. Composition всегда передаёт отчёт.
    """

    introspection: SourceIntrospection
    reconciliation: ReconciliationReport | None = None


@dataclass(frozen=True, slots=True)
class SnapshotWriteResult:
    """Исход ingest одного скоупа (схемы источника)."""

    ds_id: str
    schema_name: str
    snapshot_id: int
    revision: str
    action: Literal["created", "reactivated", "noop", "incomplete"]
    table_count: int
    column_count: int
    constraint_count: int
    # Кандидатов, отправленных в очередь: при no-op/ре-активации/incomplete — 0 (R2/R5).
    fk_candidate_count: int
    extra_visible: tuple[str, ...] = ()
    # S82/R5: статус строки и счётчики классов отчёта (payload события, без имён).
    status: Literal["complete", "incomplete"] = "complete"
    class_counts: dict[str, int] = field(default_factory=dict)

    def reconciliation_payload(self) -> dict[str, object]:
        """Payload события `source_catalog.reconciled`: вердикт и счётчики."""
        return {
            "verdict": self.status,
            "classes": dict(self.class_counts),
        }


def fk_candidates_from(introspection: SourceIntrospection) -> tuple[FkCandidate, ...]:
    """FK-строки снимка → дедуплицированные кандидаты (R3).

    Ключ дедупа — содержимое без `constraint_name`: переименование ограничения
    или дублирующий FK не сбрасывают решение владельца. Направление фиксировано
    (`left` — таблица-владелец ограничения, `right` — referenced-сторона).
    """
    unique: dict[tuple[str, tuple[str, ...], str, tuple[str, ...]], FkCandidate] = {}
    for table in introspection.tables:
        for constraint in table.constraints:
            candidate = _fk_candidate(table, constraint)
            if candidate is None:
                continue
            key = (
                candidate.left_table,
                candidate.left_columns,
                candidate.right_table,
                candidate.right_columns,
            )
            unique.setdefault(key, candidate)
    return tuple(unique.values())


def _fk_candidate(table: SourceTable, constraint: SourceConstraint) -> FkCandidate | None:
    if constraint.kind != "f":
        return None
    if not constraint.referenced_table or not constraint.referenced_columns:
        # DDL ctrl_0004 не пропускает такие строки в снимок; сюда они попасть
        # могут только через дефект интроспектора — отказ, не тихая очередь.
        raise SourceSnapshotIncompleteError(
            f"FK {constraint.name!r} таблицы {table.name!r} без referenced-стороны — "
            "снимок несогласован (R3)"
        )
    return FkCandidate(
        left_table=table.name,
        left_columns=constraint.columns,
        right_table=constraint.referenced_table,
        right_columns=constraint.referenced_columns,
    )


def _error_reason(exc: psycopg.Error) -> str:
    """Безопасный текст сбоя: sqlstate/класс, без host/user из str(exc)."""
    sqlstate = getattr(exc, "sqlstate", None) or "unknown"
    return f"sqlstate={sqlstate}, {type(exc).__name__}"


def _fallback_report(introspection: SourceIntrospection) -> ReconciliationReport:
    """Отчёт для прямого вызова writer'а без composition (R5, обратная совместимость).

    Объявленный скоуп здесь неизвестен; блокеры выводим из пробы прав: таблица
    без SELECT/видимых колонок не попадёт в снимок — это тот же блокер, что
    даёт reconciliation. Полный отчёт с дрейфом строит composition.
    """
    classes = {
        CLASS_DECLARED_MISSING: list(introspection.grants.absent),
        CLASS_DECLARED_WITHOUT_SELECT: list(introspection.grants.no_select),
        CLASS_VISIBLE_OUTSIDE_ALLOWLIST: list(introspection.grants.extra_visible),
    }
    verdict = (
        VERDICT_INCOMPLETE if any(classes[name] for name in BLOCKING_CLASSES) else VERDICT_COMPLETE
    )
    return ReconciliationReport(verdict=verdict, classes=classes)


class PgSourceSnapshotWriter:
    """Пишет снимок всех скоупов одной транзакцией control (R2/R4)."""

    def __init__(self, dsn: str, *, connect_timeout_s: float = CONNECT_TIMEOUT_S) -> None:
        self._dsn = dsn
        self._connect_timeout_s = connect_timeout_s

    def write(
        self,
        ds_id: str,
        candidates: Iterable[SnapshotCandidate | SourceIntrospection],
    ) -> tuple[SnapshotWriteResult, ...]:
        """Записать снимок/очередь, no-op или служебную `incomplete`-строку (R5).

        `SourceIntrospection` в наборе — шов обратной совместимости (прямые
        вызовы тестов/служебных путей): отчёт выводится из `SourceGrantDrift`.
        Любой сбой — откат всего запуска.
        """
        batch = tuple(
            item if isinstance(item, SnapshotCandidate) else SnapshotCandidate(item)
            for item in candidates
        )
        if not batch:
            raise SourceSnapshotWriteError("пустой набор скоупов — ingest не выполняется (R4)")
        try:
            with psycopg.connect(self._dsn, connect_timeout=self._connect_timeout_s) as conn:
                with conn.transaction():
                    locked = conn.execute(
                        "SELECT pg_try_advisory_xact_lock(%s)", (_INGEST_LOCK_KEY,)
                    ).fetchone()
                    if not locked or not locked[0]:
                        raise SourceIngestAlreadyRunningError(
                            "другой ingest уже выполняется (advisory-lock занят) — "
                            "отказ без ожидания (R2)"
                        )
                    return tuple(self._write_scope(conn, ds_id, item) for item in batch)
        except psycopg.Error as exc:
            raise SourceSnapshotWriteError(
                f"запись снимка не выполнена ({_error_reason(exc)})"
            ) from exc

    def _write_scope(
        self, conn: psycopg.Connection, ds_id: str, candidate: SnapshotCandidate
    ) -> SnapshotWriteResult:
        introspection = candidate.introspection
        schema = introspection.schema_name
        revision = snapshot_revision(introspection)
        report = candidate.reconciliation or _fallback_report(introspection)
        reconciliation_json = json.dumps(report.as_json(), ensure_ascii=False, sort_keys=True)
        if report.is_blocking():
            # R5: указатель не двигается, детей и FK-очереди нет — строка только
            # для диагностики (предыдущий текущий снимок остаётся; гейт S82/R2
            # увидит incomplete по последней строке и откажет до LLM/SQL).
            row = conn.execute(
                _INSERT_SNAPSHOT_SQL,
                (
                    ds_id,
                    schema,
                    revision,
                    _SNAPSHOT_STATUS_INCOMPLETE,
                    reconciliation_json,
                ),
            ).fetchone()
            return SnapshotWriteResult(
                ds_id=ds_id,
                schema_name=schema,
                snapshot_id=int(row[0]),
                revision=revision,
                action=ACTION_INCOMPLETE,
                table_count=0,
                column_count=0,
                constraint_count=0,
                fk_candidate_count=0,
                extra_visible=introspection.grants.extra_visible,
                status="incomplete",
                class_counts=report.counts,
            )
        counts = _content_counts(introspection)
        existing = conn.execute(
            _FIND_REVISION_SQL,
            (ds_id, schema, revision, _SNAPSHOT_STATUS_COMPLETE),
        ).fetchone()
        if existing is not None:
            snapshot_id, is_current = int(existing[0]), bool(existing[1])
            if is_current:
                # R2: та же ревизия уже текущая — ноль записей снимка, включая
                # очередь; служебные строки прошлых инцидентов разрешаем (C1).
                conn.execute(_CLEAR_SERVICE_ROWS_SQL, (ds_id, schema))
                return SnapshotWriteResult(
                    ds_id=ds_id,
                    schema_name=schema,
                    snapshot_id=snapshot_id,
                    revision=revision,
                    action=ACTION_NOOP,
                    fk_candidate_count=0,
                    extra_visible=introspection.grants.extra_visible,
                    class_counts=report.counts,
                    **counts,
                )
            conn.execute(_CLEAR_CURRENT_SQL, (ds_id, schema))
            conn.execute(_SET_CURRENT_SQL, (snapshot_id,))
            conn.execute(_CLEAR_SERVICE_ROWS_SQL, (ds_id, schema))
            return SnapshotWriteResult(
                ds_id=ds_id,
                schema_name=schema,
                snapshot_id=snapshot_id,
                revision=revision,
                action=ACTION_REACTIVATED,
                fk_candidate_count=0,
                extra_visible=introspection.grants.extra_visible,
                class_counts=report.counts,
                **counts,
            )
        # R2: уникальность текущего указателя — сначала снять старый, затем
        # вставить новый (is_current=false) и переключить после дочерних строк.
        conn.execute(_CLEAR_CURRENT_SQL, (ds_id, schema))
        snapshot_row = conn.execute(
            _INSERT_SNAPSHOT_SQL,
            (
                ds_id,
                schema,
                revision,
                _SNAPSHOT_STATUS_COMPLETE,
                reconciliation_json,
            ),
        ).fetchone()
        snapshot_id = int(snapshot_row[0])
        self._insert_content(conn, snapshot_id, introspection)
        candidates = fk_candidates_from(introspection)
        _executemany(
            conn,
            _INSERT_FK_CANDIDATE_SQL,
            [
                (
                    ds_id,
                    schema,
                    candidate.left_table,
                    list(candidate.left_columns),
                    candidate.right_table,
                    list(candidate.right_columns),
                )
                for candidate in candidates
            ],
        )
        conn.execute(_SET_CURRENT_SQL, (snapshot_id,))
        conn.execute(_CLEAR_SERVICE_ROWS_SQL, (ds_id, schema))
        return SnapshotWriteResult(
            ds_id=ds_id,
            schema_name=schema,
            snapshot_id=snapshot_id,
            revision=revision,
            action=ACTION_CREATED,
            fk_candidate_count=len(candidates),
            extra_visible=introspection.grants.extra_visible,
            class_counts=report.counts,
            **counts,
        )

    @staticmethod
    def _insert_content(
        conn: psycopg.Connection, snapshot_id: int, introspection: SourceIntrospection
    ) -> None:
        tables = [(snapshot_id, table.name, table.comment) for table in introspection.tables]
        _executemany(conn, _INSERT_TABLE_SQL, tables)
        columns = [
            (
                snapshot_id,
                table.name,
                column.name,
                column.ordinal_position,
                column.data_type,
                column.is_nullable,
                column.column_default,
                column.comment,
            )
            for table in introspection.tables
            for column in table.columns
        ]
        _executemany(conn, _INSERT_COLUMN_SQL, columns)
        constraints = [
            (
                snapshot_id,
                table.name,
                constraint.name,
                constraint.kind,
                list(constraint.columns),
                constraint.referenced_table,
                (
                    None
                    if constraint.referenced_columns is None
                    else list(constraint.referenced_columns)
                ),
                constraint.on_delete,
                constraint.on_update,
            )
            for table in introspection.tables
            for constraint in table.constraints
        ]
        _executemany(conn, _INSERT_CONSTRAINT_SQL, constraints)


def _executemany(conn: psycopg.Connection, query: str, rows: list[tuple[object, ...]]) -> None:
    """Пакетная вставка через курсор (у psycopg3 нет `Connection.executemany`)."""
    if not rows:
        return
    with conn.cursor() as cursor:
        cursor.executemany(query, rows)


def _content_counts(introspection: SourceIntrospection) -> dict[str, int]:
    return {
        "table_count": len(introspection.tables),
        "column_count": sum(len(table.columns) for table in introspection.tables),
        "constraint_count": sum(len(table.constraints) for table in introspection.tables),
    }


__all__ = [
    "ACTION_CREATED",
    "ACTION_NOOP",
    "ACTION_REACTIVATED",
    "FkCandidate",
    "PgSourceSnapshotWriter",
    "SnapshotWriteResult",
    "SourceIngestAlreadyRunningError",
    "SourceSnapshotIncompleteError",
    "SourceSnapshotWriteError",
    "fk_candidates_from",
]
