"""Сборка и прогон CI-гейта рёбер (S83/BL-067 3.1; ADR-006 §4.2, ADR-013 §4a.9).

Шов composition (R1): нового порта нет — потребитель один, CLI `apps.edge_ci_gate`.
Здесь сходятся три источника: реестр `agent_relationships` (control, сервисный
DSN), текущий снимок каталога источника (S77–S82) и пробы на data plane под
отдельной ролью `agent_ci_probe` (R3). Политика вердикта — в domain
(`edge_ci.py`), SQL — в infrastructure (`pg_edge_ci_probe.py`).

Последовательность по ребру (R4/R7): свежесть снимка → allowlist и одна схема
источника → статика (оператор, колонки, типы, объявленный ключ) → пробы
(уникальность, сироты, fan-out, value-overlap, join-probe) → вердикт → запись
`ci_report` (кроме dry-run) и события `edge_ci.*`. Статус ребра не меняется —
активация `draft → active` и DB-защита — S84.
"""

from datetime import UTC, datetime
from urllib.parse import urlsplit

from text_to_sql_agent.application.ports.permission_store import (
    DEFAULT_DS_ID,
    PermissionStore,
    RightsUnavailableError,
    SourceDeclaration,
)
from text_to_sql_agent.application.ports.tracer import (
    EVENT_EDGE_CI_CHECK,
    EVENT_EDGE_CI_RUN,
    EVENT_EDGE_CI_VERDICT,
    PAYLOAD_CHECK,
    PAYLOAD_CODE,
    PAYLOAD_COUNTS,
    PAYLOAD_DRY_RUN,
    PAYLOAD_EDGE_ID,
    PAYLOAD_STATUS,
    PAYLOAD_VERDICT,
    Tracer,
)
from text_to_sql_agent.composition.source_freshness import (
    PgSourceFreshnessProbe,
    SourceFreshnessProbe,
    SourceFreshnessStatus,
)
from text_to_sql_agent.config.settings import Settings, load_settings
from text_to_sql_agent.domain.edge_ci import (
    CHECK_ALLOWLIST,
    CHECK_COLUMNS,
    CHECK_FANOUT,
    CHECK_JOIN_PROBE,
    CHECK_KEY_DECLARED,
    CHECK_OPERATOR,
    CHECK_ORDER,
    CHECK_ORPHANS,
    CHECK_SNAPSHOT_FRESHNESS,
    CHECK_TYPES,
    CHECK_UNIQUENESS,
    CHECK_VALUE_OVERLAP,
    CODE_DRY_RUN,
    CODE_EDGE_MULTI_SOURCE,
    CODE_NOT_APPLICABLE,
    CODE_OK,
    CODE_PROBE_FAILED,
    CODE_SNAPSHOT_INCOMPLETE,
    CODE_SNAPSHOT_MISSING,
    CODE_SNAPSHOT_STALE,
    CODE_SNAPSHOT_UNAVAILABLE,
    CODE_SNAPSHOT_UNKNOWN,
    CODE_TABLE_NOT_ALLOWLISTED,
    CODE_TYPES_CAST_REQUIRED,
    CODE_UNIQUE_DECLARED,
    CODE_UNIQUE_NOT_DECLARED,
    CheckResult,
    CheckStatus,
    CiReport,
    EdgeDefinition,
    TableFacts,
    Verdict,
    check,
    columns_check,
    decide_verdict,
    fanout_check,
    join_probe_check,
    operator_check,
    orphans_check,
    types_check,
    unique_sides,
    uniqueness_check,
    value_overlap_check,
)
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.observability.json_logging import (
    LOG_FORMAT_CONSOLE,
    configure_logging,
    resolve_log_format,
)
from text_to_sql_agent.infrastructure.observability.jsonl_tracer import JsonlTracer
from text_to_sql_agent.infrastructure.persistence.pg_edge_ci_probe import (
    EdgeCiProbeError,
    EdgeCiRegistryError,
    EdgeCiWriteConflictError,
    PgEdgeCiProbe,
)
from text_to_sql_agent.infrastructure.persistence.pg_permission_store import PgPermissionStore
from text_to_sql_agent.infrastructure.persistence.snapshot_columns_catalog import (
    PgSnapshotCatalogReader,
)
from text_to_sql_agent.infrastructure.persistence.source_introspector import (
    PgSourceIntrospector,
)
from text_to_sql_agent.infrastructure.persistence.source_snapshot_reader import (
    PgSourceSnapshotReader,
    SourceSnapshot,
    SourceSnapshotReadError,
)

# Канал проб: реестр `conn_ref` разрешается в data plane агента, проба — собственной
# ролью того же endpoint'а (R3). До multi-source (одна схема — ADR-013 §4.1) канал один.
_PROBE_CONN_REFS = frozenset({"AGENT_RO_DSN"})

# Проверки, выполняемые пробами на источнике (при dry-run/отказе — `error`).
_PROBE_CHECKS: tuple[str, ...] = (
    CHECK_UNIQUENESS,
    CHECK_ORPHANS,
    CHECK_FANOUT,
    CHECK_VALUE_OVERLAP,
    CHECK_JOIN_PROBE,
)

# Проверки, зависящие от снимка (нет снимка — проверить нельзя, R7).
_SNAPSHOT_CHECKS: tuple[str, ...] = (
    CHECK_COLUMNS,
    CHECK_TYPES,
    CHECK_KEY_DECLARED,
    *_PROBE_CHECKS,
)

_FRESHNESS_CODES = {
    SourceFreshnessStatus.STALE: CODE_SNAPSHOT_STALE,
    SourceFreshnessStatus.INCOMPLETE: CODE_SNAPSHOT_INCOMPLETE,
    SourceFreshnessStatus.MISSING: CODE_SNAPSHOT_MISSING,
    SourceFreshnessStatus.UNAVAILABLE: CODE_SNAPSHOT_UNAVAILABLE,
    SourceFreshnessStatus.UNKNOWN: CODE_SNAPSHOT_UNKNOWN,
}


# Ре-экспорт ошибок стыка: CLI (apps) не должен импортировать infrastructure —
# граница слоёв F1 (`lint-imports`); прецедент apps.reconcile_source_catalog.
__all__ = [
    "EdgeCiGateError",
    "EdgeCiGateRunner",
    "EdgeCiProbeError",
    "EdgeCiRegistryError",
    "EdgeCiWriteConflictError",
    "build_edge_ci_gate",
    "build_edge_ci_gate_from_env",
]


class EdgeCiGateError(RuntimeError):
    """Сбой сборки/конфигурации гейта (нет канала проб и т.п.), безопасный текст."""


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _facts(snapshot: SourceSnapshot) -> dict[str, TableFacts]:
    """Таблица снимка → факты для чистых проверок (типы, объявленные ключи)."""
    facts: dict[str, TableFacts] = {}
    for table in snapshot.tables:
        unique_keys = tuple(
            constraint.columns
            for constraint in table.constraints
            if constraint.kind in {"p", "u"} and constraint.columns
        )
        facts[table.name] = TableFacts(
            table=table.name,
            columns={column.name: column.data_type for column in table.columns},
            unique_keys=unique_keys,
        )
    return facts


def _errors(names: tuple[str, ...], code: str) -> dict[str, CheckResult]:
    return {name: check(name, CheckStatus.ERROR, code) for name in names}


def _skipped(names: tuple[str, ...], code: str) -> dict[str, CheckResult]:
    return {name: check(name, CheckStatus.SKIPPED, code) for name in names}


class EdgeCiGateRunner:
    """Прогон CI-гейта по draft-рёбрам реестра (без изменения статуса ребра)."""

    def __init__(
        self,
        *,
        registry: PgEdgeCiProbe,
        snapshot_reader: PgSourceSnapshotReader,
        freshness: SourceFreshnessProbe,
        permissions: PermissionStore,
        tracer: Tracer,
        dry_run: bool = False,
        ds_id: str = DEFAULT_DS_ID,
    ) -> None:
        self._registry = registry
        self._snapshot_reader = snapshot_reader
        self._freshness = freshness
        self._permissions = permissions
        self._tracer = tracer
        self._dry_run = dry_run
        self._ds_id = ds_id

    def run(self, edge_id: str | None = None) -> tuple[CiReport, ...]:
        # Дорогие общие шаги — один раз на прогон: живая проба свежести (соединение
        # к источнику) и чтение allowlist не зависят от ребра.
        freshness = self._freshness_check()
        declarations = self._declarations()
        edges = self._registry.read_draft(edge_id)
        reports = tuple(
            self._run_edge(edge, freshness=freshness, declarations=declarations) for edge in edges
        )
        if not self._dry_run:
            counts = {verdict.value: 0 for verdict in Verdict}
            for report in reports:
                counts[report.verdict.value] += 1
            self._emit(
                EVENT_EDGE_CI_RUN,
                {PAYLOAD_COUNTS: counts, PAYLOAD_DRY_RUN: False},
            )
        return reports

    # --- Одно ребро ---

    def _run_edge(
        self,
        edge: EdgeDefinition,
        *,
        freshness: CheckResult,
        declarations: dict[str, SourceDeclaration],
    ) -> CiReport:
        checks: dict[str, CheckResult] = {}
        errors: list[dict[str, str]] = []
        cost: dict[str, int] = {}
        snapshot_revision: str | None = None
        probe_role = ""
        left = declarations.get(edge.left_table)
        right = declarations.get(edge.right_table)
        schema_name, conn_ref = self._source(left, right)
        checks[CHECK_SNAPSHOT_FRESHNESS] = freshness
        if checks[CHECK_SNAPSHOT_FRESHNESS].status is CheckStatus.PASSING:
            allowlist = self._allowlist_check(edge, left, right)
            checks[CHECK_ALLOWLIST] = allowlist
            checks[CHECK_OPERATOR] = operator_check(edge)
            snapshot = self._read_snapshot(schema_name, edge)
            if snapshot is None:
                checks[CHECK_SNAPSHOT_FRESHNESS] = check(
                    CHECK_SNAPSHOT_FRESHNESS, CheckStatus.ERROR, CODE_SNAPSHOT_MISSING
                )
                checks.update(_errors(_SNAPSHOT_CHECKS, CODE_SNAPSHOT_MISSING))
            else:
                snapshot_revision = snapshot.revision
                facts = _facts(snapshot)
                checks[CHECK_COLUMNS] = columns_check(edge, facts)
                declared: dict[str, bool] = {}
                cast_required = False
                if checks[CHECK_COLUMNS].status is CheckStatus.PASSING:
                    checks[CHECK_TYPES] = types_check(edge, facts)
                    cast_required = checks[CHECK_TYPES].code == CODE_TYPES_CAST_REQUIRED
                    declared_check, declared = self._declared_keys(edge, facts)
                    checks[CHECK_KEY_DECLARED] = declared_check
                else:
                    checks.update(_skipped((CHECK_TYPES, CHECK_KEY_DECLARED), CODE_NOT_APPLICABLE))
                if not self._dry_run and self._can_probe(checks, allowlist):
                    try:
                        bundle = self._registry.measure(
                            edge,
                            left_columns=edge.left_columns,
                            right_columns=edge.right_columns,
                            cast_required=cast_required,
                        )
                    except EdgeCiProbeError:
                        # Текст исключения не сохраняем: он может нести host/DSN.
                        bundle = None
                        errors.append(
                            {
                                "check": "probes",
                                "code": CODE_PROBE_FAILED,
                                "sqlstate": "unavailable",
                            }
                        )
                    if bundle is None:
                        checks.update(_errors(_PROBE_CHECKS, CODE_PROBE_FAILED))
                    else:
                        errors.extend(bundle.errors)
                        cost.update(bundle.cost)
                        probe_role = bundle.role
                        checks[CHECK_UNIQUENESS] = uniqueness_check(
                            edge.cardinality, bundle.sides, declared
                        )
                        checks[CHECK_ORPHANS] = orphans_check(
                            edge.cardinality, bundle.orphans, declared
                        )
                        checks[CHECK_FANOUT] = fanout_check(edge.cardinality, bundle.sides)
                        checks[CHECK_VALUE_OVERLAP] = value_overlap_check(bundle.overlap)
                        checks[CHECK_JOIN_PROBE] = join_probe_check(bundle.join_probe)
                elif self._dry_run and allowlist.status is CheckStatus.PASSING:
                    # Превью контракта: пробы не идут по определению режима, но
                    # это не «проверить нельзя» — вердикт error, выход CLI 0.
                    checks.update(_errors(_PROBE_CHECKS, CODE_DRY_RUN))
                else:
                    # Статика уже опровергла заявку — измерение не применимо;
                    # вердикт даёт failing, а не error (R7, прецедент operator).
                    checks.update(_skipped(_PROBE_CHECKS, CODE_NOT_APPLICABLE))
        else:
            checks[CHECK_ALLOWLIST] = check(
                CHECK_ALLOWLIST, CheckStatus.ERROR, CODE_SNAPSHOT_INCOMPLETE
            )
            checks.update(_errors(CHECK_ORDER[2:], CODE_SNAPSHOT_INCOMPLETE))

        ordered = tuple(checks[name] for name in CHECK_ORDER if name in checks)
        report = CiReport(
            edge_id=edge.edge_id,
            edge_version=edge.version,
            verdict=decide_verdict(ordered),
            checks=ordered,
            snapshot_revision=snapshot_revision,
            ds_id=self._ds_id,
            schema_name=schema_name,
            conn_ref=conn_ref,
            probe_role=probe_role,
            cost=cost,
            errors=tuple(errors),
            probed_at=_now_iso(),
        )
        if not self._dry_run:
            self._emit_edge(report)
            self._registry.write_report(edge.edge_id, edge.version, report.as_json())
        return report

    # --- Шаги ---

    def _declarations(self) -> dict[str, SourceDeclaration]:
        """Реестр источников: таблица → объявленный источник (allowlist, S78/R2)."""
        try:
            return {
                declaration.table_name.strip().lower(): declaration
                for declaration in self._permissions.data_sources(self._ds_id)
            }
        except RightsUnavailableError:
            # Реестр недоступен — как «обе таблицы не в allowlist»: пробы не идут.
            return {}

    @staticmethod
    def _source(left: SourceDeclaration | None, right: SourceDeclaration | None) -> tuple[str, str]:
        """Схема/канал ребра из реестра; обе таблицы объявлены — иначе пусто (отказ)."""
        if left is None or right is None:
            return "", ""
        return left.schema_name, left.conn_ref

    def _freshness_check(self) -> CheckResult:
        try:
            report = self._freshness.probe()
        except Exception:
            return check(CHECK_SNAPSHOT_FRESHNESS, CheckStatus.ERROR, CODE_SNAPSHOT_UNAVAILABLE)
        if report.status is SourceFreshnessStatus.OK:
            return check(CHECK_SNAPSHOT_FRESHNESS, CheckStatus.PASSING, CODE_OK)
        code = _FRESHNESS_CODES.get(report.status, CODE_SNAPSHOT_UNKNOWN)
        return check(
            CHECK_SNAPSHOT_FRESHNESS,
            CheckStatus.ERROR,
            code,
            evidence={"reason": report.reason or ""},
        )

    def _allowlist_check(
        self,
        edge: EdgeDefinition,
        left: SourceDeclaration | None,
        right: SourceDeclaration | None,
    ) -> CheckResult:
        missing = [
            table
            for table, declaration in ((edge.left_table, left), (edge.right_table, right))
            if declaration is None
        ]
        if missing:
            return check(
                CHECK_ALLOWLIST,
                CheckStatus.FAILING,
                CODE_TABLE_NOT_ALLOWLISTED,
                evidence={"missing": missing},
            )
        if (left.schema_name, left.conn_ref) != (right.schema_name, right.conn_ref):
            return check(
                CHECK_ALLOWLIST,
                CheckStatus.ERROR,
                CODE_EDGE_MULTI_SOURCE,
                evidence={"left": left.conn_ref, "right": right.conn_ref},
            )
        if left.conn_ref not in _PROBE_CONN_REFS or not left.schema_name:
            return check(
                CHECK_ALLOWLIST,
                CheckStatus.ERROR,
                CODE_EDGE_MULTI_SOURCE,
                evidence={"conn_ref": left.conn_ref},
            )
        return check(CHECK_ALLOWLIST, CheckStatus.PASSING, CODE_OK)

    def _read_snapshot(self, schema_name: str, edge: EdgeDefinition) -> SourceSnapshot | None:
        if not schema_name:
            return None
        try:
            return self._snapshot_reader.read_current(
                self._ds_id, schema_name, (edge.left_table, edge.right_table)
            )
        except SourceSnapshotReadError:
            # «Нет/пуст/устарел» — проверить нельзя (R7), а не «доверимся».
            return None

    def _declared_keys(
        self, edge: EdgeDefinition, facts: dict[str, TableFacts]
    ) -> tuple[CheckResult, dict[str, bool]]:
        """PK/UNIQUE снимка по ключу стороны «1»; возврат — (проверка, карта сторон)."""
        sides = unique_sides(edge.cardinality)
        if not sides:
            return check(CHECK_KEY_DECLARED, CheckStatus.PASSING, CODE_OK), {}
        declared: dict[str, bool] = {}
        for side in sides:
            table, columns = (
                (edge.left_table, edge.left_columns)
                if side == "left"
                else (edge.right_table, edge.right_columns)
            )
            declared[side] = facts[table].unique_key_exact(columns)
        declared_sides = [side for side, value in declared.items() if value]
        code = (
            CODE_UNIQUE_DECLARED if len(declared_sides) == len(sides) else CODE_UNIQUE_NOT_DECLARED
        )
        return (
            check(
                CHECK_KEY_DECLARED,
                CheckStatus.PASSING,
                code,
                evidence={"declared": declared_sides},
                declared={"cardinality": edge.cardinality, "unique_sides": list(sides)},
            ),
            declared,
        )

    @staticmethod
    def _can_probe(checks: dict[str, CheckResult], allowlist: CheckResult) -> bool:
        """Пробы — только после зелёной статики и при разрешённом канале (R4)."""
        return (
            allowlist.status is CheckStatus.PASSING
            and checks[CHECK_OPERATOR].status is CheckStatus.PASSING
            and checks[CHECK_COLUMNS].status is CheckStatus.PASSING
        )

    # --- События ---

    def _emit_edge(self, report: CiReport) -> None:
        for result in report.checks:
            self._emit(
                EVENT_EDGE_CI_CHECK,
                {
                    PAYLOAD_EDGE_ID: report.edge_id,
                    PAYLOAD_CHECK: result.name,
                    PAYLOAD_STATUS: result.status.value,
                    PAYLOAD_CODE: result.code,
                },
            )
        counts = {status.value: 0 for status in CheckStatus}
        for result in report.checks:
            counts[result.status.value] += 1
        self._emit(
            EVENT_EDGE_CI_VERDICT,
            {
                PAYLOAD_EDGE_ID: report.edge_id,
                PAYLOAD_VERDICT: report.verdict.value,
                PAYLOAD_COUNTS: counts,
            },
        )

    def _emit(self, event: str, payload: dict[str, object]) -> None:
        self._tracer.record(Trace(event=event, payload=payload))


def _endpoint(dsn: str) -> tuple[str, int, str]:
    """Endpoint DSN без пароля/учётки: (host, port|5432, db) — сверка плоскости проб."""
    parts = urlsplit(dsn)
    return (parts.hostname or "").lower(), parts.port or 5432, parts.path.lstrip("/")


def _assert_probe_on_data_plane(settings: Settings, probe_dsn: str) -> None:
    """Канал проб обязан быть тем же data plane, что исполнитель (ADR-013 §4a.9/R3).

    `Settings` сверяет плоскость по каналу исполнителя; опциональный канал проб
    проверяется здесь (единственный потребитель). Сообщение без DSN.
    """
    executor = settings.agent_ro_dsn.get_secret_value().strip()
    if executor and _endpoint(executor) != _endpoint(probe_dsn):
        raise EdgeCiGateError(
            "AGENT_CI_DSN не на data plane исполнителя (AGENT_RO_DSN): пробы обязаны "
            "читать тот же источник, что и пользовательский SQL (ADR-013 §4a.9, R3)"
        )


def build_edge_ci_gate(
    settings: Settings,
    *,
    registry: PgEdgeCiProbe | None = None,
    snapshot_reader: PgSourceSnapshotReader | None = None,
    freshness: SourceFreshnessProbe | None = None,
    permissions: PermissionStore | None = None,
    tracer: Tracer | None = None,
    dry_run: bool = False,
) -> EdgeCiGateRunner:
    """Собрать гейт (DSN/лимиты — composition; роль проб — R3)."""
    data_dsn = settings.agent_ci_dsn.get_secret_value().strip()
    if not data_dsn:
        raise EdgeCiGateError(
            "AGENT_CI_DSN не задан: CI-пробы идут отдельной ролью agent_ci_probe "
            "(ADR-013 §4a.9, R3) — задайте канал в .env (см. .env.example)"
        )
    _assert_probe_on_data_plane(settings, data_dsn)
    control_dsn = settings.postgres_dsn.get_secret_value()
    permission_store = permissions or PgPermissionStore(
        settings.agent_planner_dsn.get_secret_value(), world_schema=settings.world_schema
    )
    configured = registry or PgEdgeCiProbe(
        control_dsn,
        data_dsn,
        schema_name=settings.world_schema,
        max_scan_rows=settings.edge_ci_max_scan_rows,
        overlap_rows=settings.edge_ci_overlap_rows,
        timeout_s=settings.edge_ci_probe_timeout_s,
    )
    freshness_probe = freshness or _build_freshness_probe(settings, permission_store)
    if tracer is None:
        configure_logging(resolve_log_format(settings.log_format, default=LOG_FORMAT_CONSOLE))
        tracer = JsonlTracer(settings.trace_jsonl_path)
    return EdgeCiGateRunner(
        registry=configured,
        snapshot_reader=snapshot_reader
        or PgSourceSnapshotReader(settings.postgres_dsn.get_secret_value()),
        freshness=freshness_probe,
        permissions=permission_store,
        tracer=tracer,
        dry_run=dry_run,
    )


def _build_freshness_probe(settings: Settings, store: PermissionStore) -> SourceFreshnessProbe:
    """Проба свежести S82 как есть: живая ревизия — интроспектор под agent_ro."""
    return PgSourceFreshnessProbe(
        store=store,
        reader=PgSnapshotCatalogReader(
            settings.agent_planner_dsn.get_secret_value(),
            world_schema=settings.world_schema,
            ds_id=DEFAULT_DS_ID,
        ),
        introspector=PgSourceIntrospector(
            settings.agent_ro_dsn.get_secret_value(),
            statement_timeout_s=settings.capability_check_timeout_s,
        ),
        world_schema=settings.world_schema,
        max_age_s=settings.source_snapshot_max_age_s,
        ds_id=DEFAULT_DS_ID,
    )


def build_edge_ci_gate_from_env(
    *,
    dry_run: bool = False,
    tracer: Tracer | None = None,
) -> EdgeCiGateRunner:
    """Гейт из окружения (точка запуска `apps`): Settings читает composition."""
    return build_edge_ci_gate(load_settings(), dry_run=dry_run, tracer=tracer)
