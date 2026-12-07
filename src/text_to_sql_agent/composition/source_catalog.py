"""Скоуп снимка каталога источника (S78/BL-067 2.2): реестр → группы, канал → DSN.

Рулинги R2/R3 ARCH-GATE S78 (+ правка S81/R3):

- скоуп — реестр `agent_data_sources` (таблица, схема, канал), группировка по
  `(conn_ref, schema_name)`; схема — декларация источника, `Settings.world_schema`
  её не подменяет (расхождение проверяет reconciliation S82, ADR-013 §4a.8);
- `conn_ref` резолвится только здесь, по явному allowlist полей Settings;
  `POSTGRES_DSN` (сервисный DSN не интроспектирует) и `AGENT_PLANNER_DSN`
  (control plane в split — не цель источника) в allowlist не входят; неизвестное
  имя — `UnknownConnectionRefError`, не «попробуем DSN по умолчанию»;
- роль интроспекции с S81 (2.6) — `agent_ro`: гранты `agent_planner` на
  бизнес-таблицы отозваны, контракт внешнего источника даёт только роль
  исполнителя (ADR-013 §4.4), видимость интроспекции = видимость исполнителя
  (drift R4). Эквивалентность endpoint'ов держит model_validator `Settings`
  (S72/ADR-013 §4a.1) — здесь не дублируется.
"""

from dataclasses import dataclass

from text_to_sql_agent.application.ports.permission_store import (
    DEFAULT_DS_ID,
    EmptySourceScopeError,
    PermissionStore,
    RightsUnavailableError,
)
from text_to_sql_agent.application.ports.tracer import (
    EVENT_SOURCE_CATALOG_RECONCILED,
    EVENT_SOURCE_CATALOG_UNAVAILABLE,
    PAYLOAD_CLASSES,
    PAYLOAD_REASON,
    PAYLOAD_VERDICT,
    Tracer,
)
from text_to_sql_agent.config.settings import Settings, load_settings
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.observability.json_logging import (
    LOG_FORMAT_CONSOLE,
    JsonLogTracer,
    configure_logging,
    resolve_log_format,
)
from text_to_sql_agent.infrastructure.persistence.pg_permission_store import PgPermissionStore
from text_to_sql_agent.infrastructure.persistence.source_introspector import PgSourceIntrospector
from text_to_sql_agent.infrastructure.persistence.source_reconciliation import (
    build_reconciliation,
)
from text_to_sql_agent.infrastructure.persistence.source_snapshot_reader import (
    PgSourceSnapshotReader,
    SourceSnapshotReadError,
)
from text_to_sql_agent.infrastructure.persistence.source_snapshot_writer import (
    ACTION_CREATED,
    ACTION_INCOMPLETE,
    ACTION_NOOP,
    ACTION_REACTIVATED,
    PgSourceSnapshotWriter,
    SnapshotCandidate,
    SnapshotWriteResult,
    SourceIngestAlreadyRunningError,
    SourceSnapshotIncompleteError,
    SourceSnapshotWriteError,
)

# Каналы, которыми разрешено объявлять источник (R3): до появления внешних
# источников (ADR-011 §4.5) физика одна — data plane; имя канала — декларация.
# S81/R3: контракт внешнего источника даёт только роль исполнителя (`agent_ro`);
# канал каталога удалён — объявление с ним — явный отказ, не тихая подстановка.
INTROSPECTION_CONN_REFS = frozenset({"AGENT_RO_DSN"})


class UnknownConnectionRefError(ValueError):
    """`conn_ref` вне allowlist — отказ, не подстановка «похожего» DSN (R3)."""


@dataclass(frozen=True, slots=True)
class SourceScope:
    """Скоуп интроспекции: канал, схема-декларация, таблицы объявленного мира."""

    conn_ref: str
    schema_name: str
    tables: frozenset[str]


def resolve_introspection_dsn(conn_ref: str, settings: Settings) -> str:
    """`conn_ref` → DSN интроспекции (R3): allowlist-членство + роль исполнителя.

    Имя канала из реестра — декларация источника, а не выбор роли: строка реестра
    не перенаправляет DSN (allowlist — проверка членства, не резолв имени в
    произвольную переменную). С S81 (2.6) гранты `agent_planner` на бизнес-таблицы
    отозваны: контракт внешнего источника даёт только роль `agent_ro` (ADR-013
    §4.4), интроспекция идёт под ней же — видимость интроспекции совпадает с
    видимостью исполнителя (drift R4). DSN — секрет: в тексты ошибок и события
    не попадает.
    """
    if conn_ref not in INTROSPECTION_CONN_REFS:
        raise UnknownConnectionRefError(
            f"conn_ref={conn_ref!r} вне allowlist {sorted(INTROSPECTION_CONN_REFS)} (S81/R3)"
        )
    return settings.agent_ro_dsn.get_secret_value()


def declared_scopes(
    store: PermissionStore, settings: Settings, *, ds_id: str = DEFAULT_DS_ID
) -> tuple[SourceScope, ...]:
    """Сгруппировать реестр по `(conn_ref, schema_name)` и проверить каналы (R2/R3).

    Пустой реестр — `EmptySourceScopeError`: пустой allowlist не «пустой мир».
    Неизвестный `conn_ref` — отказ до соединения с источником (fail-closed).
    Порядок групп стабилен (`conn_ref`, затем схема) — снимок и тесты не зависят
    от порядка строк реестра.
    """
    groups: dict[tuple[str, str], set[str]] = {}
    for declaration in store.data_sources(ds_id):
        table = declaration.table_name.strip().lower()
        schema = declaration.schema_name.strip().lower()
        ref = declaration.conn_ref.strip()
        if not table:
            continue
        groups.setdefault((ref, schema), set()).add(table)
    if not groups:
        raise EmptySourceScopeError("реестр agent_data_sources пуст — снимок не строится (R2)")
    for ref in {ref for ref, _ in groups}:
        resolve_introspection_dsn(ref, settings)
    return tuple(
        SourceScope(conn_ref=ref, schema_name=schema, tables=frozenset(tables))
        for (ref, schema), tables in sorted(groups.items())
    )


@dataclass(frozen=True, slots=True)
class SourceIngestOutcome:
    """Итог ingest: по одному исходу на скоуп (схему источника), R2/R5."""

    results: tuple[SnapshotWriteResult, ...]


class SourceIngestRunner:
    """Интроспекция скоупов реестра → одна транзакция записи снимка (S79/R5).

    Слой ведёт только оркестровку: DSN/скруг — composition, чтение физики —
    `PgSourceIntrospector`, запись/идемпотентность/очередь — писатель. Все
    интроспекции завершаются до открытия транзакции записи: источник не держит
    транзакцию control, а снимок — один атомарный набор скоупов (R4).
    """

    def __init__(
        self,
        *,
        writer: PgSourceSnapshotWriter,
        introspectors: dict[str, PgSourceIntrospector],
        scopes: tuple[SourceScope, ...],
        previous_reader: PgSourceSnapshotReader,
        ds_id: str = DEFAULT_DS_ID,
        tracer: Tracer | None = None,
    ) -> None:
        self._writer = writer
        self._introspectors = introspectors
        self._scopes = scopes
        self._previous_reader = previous_reader
        self._ds_id = ds_id
        self._tracer = tracer

    def run(self) -> SourceIngestOutcome:
        """Интроспекция → reconciliation против предыдущего complete-снимка → запись.

        Сбой интроспекции — событие `source_catalog.unavailable` (reason — класс
        ошибки, без sqlstate/DSN) и проброс: строка `error` не пишется (R5:
        `revision NOT NULL`, ревизии при сбое нет), CLI вернёт код ≠ 0.
        """
        candidates: list[SnapshotCandidate] = []
        for scope in self._scopes:
            try:
                introspection = self._introspectors[scope.conn_ref].introspect(
                    scope.schema_name, scope.tables
                )
            except RightsUnavailableError as exc:
                self._emit(
                    EVENT_SOURCE_CATALOG_UNAVAILABLE,
                    {PAYLOAD_REASON: type(exc).__name__},
                )
                raise
            try:
                previous = self._previous_reader.read_current_any(self._ds_id, scope.schema_name)
            except SourceSnapshotReadError as exc:
                # Диагностический дрейф не должен маскироваться под запись:
                # предыдущий снимок — тоже control-чтение того же писателя.
                raise SourceSnapshotWriteError(
                    f"предыдущий снимок скоупа {scope.schema_name!r} недоступен"
                ) from exc
            report = build_reconciliation(
                declared=scope.tables,
                current=introspection,
                previous=previous,
            )
            self._emit(
                EVENT_SOURCE_CATALOG_RECONCILED,
                {PAYLOAD_VERDICT: report.verdict, PAYLOAD_CLASSES: report.counts},
            )
            candidates.append(SnapshotCandidate(introspection=introspection, reconciliation=report))
        return SourceIngestOutcome(results=self._writer.write(self._ds_id, candidates))

    def _emit(self, event: str, payload: dict[str, object]) -> None:
        if self._tracer is not None:
            self._tracer.record(Trace(event=event, payload=payload))


def build_source_ingest(
    settings: Settings,
    *,
    store: PermissionStore | None = None,
    writer: PgSourceSnapshotWriter | None = None,
    tracer: Tracer | None = None,
) -> SourceIngestRunner:
    """Собрать ingest (S79/R5, S82/R5): allowlist — planner-control, физика —
    канал исполнителя, запись — сервисный DSN, предыдущий снимок — control под
    сервисным DSN. `store`/`writer` — швы тестов wiring."""
    permission_store = store or PgPermissionStore(settings.agent_planner_dsn.get_secret_value())
    scopes = declared_scopes(permission_store, settings)
    introspectors = {
        scope.conn_ref: PgSourceIntrospector(resolve_introspection_dsn(scope.conn_ref, settings))
        for scope in scopes
    }
    return SourceIngestRunner(
        writer=writer or PgSourceSnapshotWriter(settings.postgres_dsn.get_secret_value()),
        introspectors=introspectors,
        scopes=scopes,
        previous_reader=PgSourceSnapshotReader(settings.postgres_dsn.get_secret_value()),
        tracer=tracer,
    )


def build_source_ingest_from_env(
    *,
    store: PermissionStore | None = None,
    writer: PgSourceSnapshotWriter | None = None,
    tracer: Tracer | None = None,
) -> SourceIngestRunner:
    """Ingest из окружения (точка запуска `apps`): Settings читает composition.

    F1 S30: `apps` не импортирует `config`/`infrastructure` напрямую — точка
    входа зовёт эту функцию и ловит ошибки, ре-экспортированные ниже.

    S82/R7 (ревью I2): ingest — отдельный процесс, но события
    `source_catalog.reconciled|unavailable` обязаны попадать оператору. Формат
    логов — как у CLI (console по умолчанию), чтобы stdout остался под отчёт
    ingest; `LOG_FORMAT` в Settings по-прежнему главнее.
    """
    settings = load_settings()
    if tracer is None:
        configure_logging(resolve_log_format(settings.log_format, default=LOG_FORMAT_CONSOLE))
        tracer = JsonLogTracer()
    return build_source_ingest(settings, store=store, writer=writer, tracer=tracer)


@dataclass(frozen=True, slots=True)
class ReconciliationOutcome:
    """Итог диагностического reconciliation одного скоупа (без записи)."""

    schema_name: str
    verdict: str
    blocking: bool
    counts: dict[str, int]
    compared_with: dict[str, object] | None


class SourceReconciliationRunner:
    """Диагностика «объявлено/физика/гранты» без записи снимка (S82/R8).

    Read-only: интроспектор S78 (agent_ro) + предыдущий complete-снимок
    (control) → отчёт. Строки не обновляются и не создаются; для обновления
    снимка — `make ingest-source-catalog`.
    """

    def __init__(
        self,
        *,
        introspectors: dict[str, PgSourceIntrospector],
        scopes: tuple[SourceScope, ...],
        previous_reader: PgSourceSnapshotReader,
        ds_id: str = DEFAULT_DS_ID,
    ) -> None:
        self._introspectors = introspectors
        self._scopes = scopes
        self._previous_reader = previous_reader
        self._ds_id = ds_id

    def run(self) -> tuple[ReconciliationOutcome, ...]:
        outcomes: list[ReconciliationOutcome] = []
        for scope in self._scopes:
            introspection = self._introspectors[scope.conn_ref].introspect(
                scope.schema_name, scope.tables
            )
            previous = self._previous_reader.read_current_any(self._ds_id, scope.schema_name)
            report = build_reconciliation(
                declared=scope.tables, current=introspection, previous=previous
            )
            outcomes.append(
                ReconciliationOutcome(
                    schema_name=scope.schema_name,
                    verdict=report.verdict,
                    blocking=report.is_blocking(),
                    counts=report.counts,
                    compared_with=report.as_json()["compared_with"],
                )
            )
        return tuple(outcomes)


def build_source_reconciliation(
    settings: Settings,
    *,
    store: PermissionStore | None = None,
    previous_reader: PgSourceSnapshotReader | None = None,
) -> SourceReconciliationRunner:
    """Собрать диагностику reconciliation (пороги/DSN — composition, R8)."""
    permission_store = store or PgPermissionStore(settings.agent_planner_dsn.get_secret_value())
    scopes = declared_scopes(permission_store, settings)
    introspectors = {
        scope.conn_ref: PgSourceIntrospector(resolve_introspection_dsn(scope.conn_ref, settings))
        for scope in scopes
    }
    return SourceReconciliationRunner(
        introspectors=introspectors,
        scopes=scopes,
        previous_reader=previous_reader
        or PgSourceSnapshotReader(settings.postgres_dsn.get_secret_value()),
    )


def build_source_reconciliation_from_env(
    *,
    store: PermissionStore | None = None,
    previous_reader: PgSourceSnapshotReader | None = None,
) -> SourceReconciliationRunner:
    """Диагностика из окружения (точка запуска `apps`); Settings читает composition."""
    return build_source_reconciliation(
        load_settings(), store=store, previous_reader=previous_reader
    )


# Ре-экспорт для точки входа (F1 S30): apps ловит ошибки и печатает исход,
# не импортируя infrastructure напрямую.
__all__ = [
    "ACTION_CREATED",
    "ACTION_INCOMPLETE",
    "ACTION_NOOP",
    "ACTION_REACTIVATED",
    "INTROSPECTION_CONN_REFS",
    "SourceIngestAlreadyRunningError",
    "SourceIngestOutcome",
    "SourceIngestRunner",
    "SourceReconciliationRunner",
    "SourceScope",
    "SourceSnapshotIncompleteError",
    "SourceSnapshotReadError",
    "SourceSnapshotWriteError",
    "UnknownConnectionRefError",
    "build_source_ingest",
    "build_source_ingest_from_env",
    "build_source_reconciliation",
    "build_source_reconciliation_from_env",
    "declared_scopes",
    "resolve_introspection_dsn",
]
