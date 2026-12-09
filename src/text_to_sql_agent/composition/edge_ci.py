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

import psycopg

from text_to_sql_agent.application.ports.permission_store import (
    DEFAULT_DS_ID,
    PermissionStore,
    RightsUnavailableError,
    SourceDeclaration,
)
from text_to_sql_agent.application.ports.tracer import (
    EVENT_EDGE_CI_ACTIVATED,
    EVENT_EDGE_CI_CHECK,
    EVENT_EDGE_CI_REFUSED,
    EVENT_EDGE_CI_RUN,
    EVENT_EDGE_CI_VERDICT,
    EVENT_FK_CANDIDATE_RUN,
    EVENT_FK_CANDIDATE_VERDICT,
    PAYLOAD_ACTOR,
    PAYLOAD_CANDIDATE_ID,
    PAYLOAD_CHECK,
    PAYLOAD_CODE,
    PAYLOAD_COUNTS,
    PAYLOAD_DRY_RUN,
    PAYLOAD_EDGE_ID,
    PAYLOAD_REVIEWED_AT,
    PAYLOAD_STATUS,
    PAYLOAD_VERDICT,
    PAYLOAD_VERSION,
    PAYLOAD_WRITES,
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
    CODE_FRESHNESS_PREFIX,
    CODE_NOT_APPLICABLE,
    CODE_OK,
    CODE_PROBE_FAILED,
    CODE_RIGHTS_UNAVAILABLE,
    CODE_SCHEMA_MISMATCH,
    CODE_SNAPSHOT_INCOMPLETE,
    CODE_SNAPSHOT_MISSING,
    CODE_SNAPSHOT_STALE,
    CODE_SNAPSHOT_UNAVAILABLE,
    CODE_SNAPSHOT_UNKNOWN,
    CODE_TABLE_NOT_ALLOWLISTED,
    CODE_TYPES_CAST_REQUIRED,
    REGISTRY_WRITER_ROLE,
    CheckResult,
    CheckStatus,
    CiReport,
    EdgeDefinition,
    TableFacts,
    Verdict,
    check,
    columns_check,
    decide_verdict,
    declared_keys_check,
    fanout_check,
    join_probe_check,
    operator_check,
    orphans_check,
    types_check,
    uniqueness_check,
    value_overlap_check,
)
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.domain.fk_candidates import (
    FkCandidateRow,
    FkCandidateRunReport,
    build_candidate_evidence,
    candidate_types_check,
    rank_candidates,
)
from text_to_sql_agent.infrastructure.observability.json_logging import (
    LOG_FORMAT_CONSOLE,
    configure_logging,
    resolve_log_format,
)
from text_to_sql_agent.infrastructure.observability.jsonl_tracer import JsonlTracer
from text_to_sql_agent.infrastructure.persistence.pg_edge_activator import (
    EdgeActivationError,
    EdgeActivationRefused,
    PgEdgeActivator,
)
from text_to_sql_agent.infrastructure.persistence.pg_edge_ci_probe import (
    EdgeCiProbeError,
    EdgeCiRegistryError,
    EdgeCiWriteConflictError,
    PgEdgeCiProbe,
)
from text_to_sql_agent.infrastructure.persistence.pg_fk_candidate_evidence import (
    FkCandidateStoreError,
    PgFkCandidateStore,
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
    SourceSnapshotEmptyError,
    SourceSnapshotMissingError,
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

# Ожидаемые сбои пробы свежести: сеть, права, чтение снимка. Прочие исключения —
# дефект кода (например, AttributeError после правки порта) и должны падать
# громко, а не превращаться в `freshness_unavailable` (BL-106(2)).
_FRESHNESS_PROBE_ERRORS = (
    psycopg.Error,
    OSError,
    RightsUnavailableError,
    SourceSnapshotReadError,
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
    "EdgeActivationError",
    "EdgeActivationRefused",
    "EdgeActivator",
    "EdgeCiCandidateRunner",
    "EdgeCiGateError",
    "EdgeCiGateRunner",
    "EdgeCiProbeError",
    "EdgeCiRegistryError",
    "EdgeCiWriteConflictError",
    "build_edge_activator",
    "build_edge_activator_from_env",
    "build_edge_ci_gate",
    "build_edge_ci_gate_from_env",
    "build_fk_candidate_runner",
    "build_fk_candidate_runner_from_env",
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


class _SourceGateBase:
    """Общая часть гейта рёбер и режима кандидатов: источник, свежесть, allowlist.

    S90/BL-105: очередь FK-кандидатов проверяется теми же шагами (свежесть
    снимка S82, реестр источников, снимок каталога, канал проб), поэтому общие
    методы вынесены без изменения семантики; вердикты/проверки остаются в
    domain, специфика ребра/кандидата — в наследниках.
    """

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
        world_schema: str,
    ) -> None:
        self._registry = registry
        self._snapshot_reader = snapshot_reader
        self._freshness = freshness
        self._permissions = permissions
        self._tracer = tracer
        self._dry_run = dry_run
        self._ds_id = ds_id
        self._world_schema = world_schema.strip().lower()

    def _declarations(self) -> dict[str, SourceDeclaration] | None:
        """Реестр источников: таблица → объявленный источник (allowlist, S78/R2).

        `None` — реестр недоступен: это error инфраструктуры, а не «таблицы нет
        в allowlist» (I5 ревью S83).
        """
        try:
            return {
                declaration.table_name.strip().lower(): declaration
                for declaration in self._permissions.data_sources(self._ds_id)
            }
        except RightsUnavailableError:
            return None

    @staticmethod
    def _source(left: SourceDeclaration | None, right: SourceDeclaration | None) -> tuple[str, str]:
        """Схема/канал ребра из реестра; обе таблицы объявлены — иначе пусто (отказ)."""
        if left is None or right is None:
            return "", ""
        return left.schema_name, left.conn_ref

    def _freshness_check(self) -> CheckResult:
        try:
            report = self._freshness.probe()
        except _FRESHNESS_PROBE_ERRORS:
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

    def _read_snapshot(
        self, schema_name: str, tables: tuple[str, ...]
    ) -> tuple[SourceSnapshot | None, str]:
        """Снимок скоупа или причина отказа отдельным кодом контракта (I4)."""
        if not schema_name:
            # После зелёного allowlist недостижимо; страховка не должна врать
            # про «несколько источников» — это отсутствие канала чтения.
            return None, CODE_SNAPSHOT_UNAVAILABLE
        try:
            return (
                self._snapshot_reader.read_current(self._ds_id, schema_name, tables),
                CODE_OK,
            )
        except SourceSnapshotMissingError:
            return None, CODE_SNAPSHOT_MISSING
        except SourceSnapshotEmptyError:
            return None, CODE_SNAPSHOT_INCOMPLETE
        except SourceSnapshotReadError:
            return None, CODE_SNAPSHOT_UNAVAILABLE

    def _emit(self, event: str, payload: dict[str, object]) -> None:
        self._tracer.record(Trace(event=event, payload=payload))


class EdgeCiGateRunner(_SourceGateBase):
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
        world_schema: str,
        max_edges_per_run: int,
    ) -> None:
        super().__init__(
            registry=registry,
            snapshot_reader=snapshot_reader,
            freshness=freshness,
            permissions=permissions,
            tracer=tracer,
            dry_run=dry_run,
            ds_id=ds_id,
            world_schema=world_schema,
        )
        self._max_edges_per_run = max_edges_per_run

    def run(self, edge_id: str | None = None) -> tuple[CiReport, ...]:
        # Предел рёбер на прогон (S84/R4, cost-guard) — до дорогих общих шагов:
        # каждое ребро даёт ~11 проб на источнике, «всё сразу» — операторская
        # ошибка, а не повод для полного скана реестра.
        edges = self._registry.read_draft(edge_id)
        if edge_id is None and len(edges) > self._max_edges_per_run:
            raise EdgeCiGateError(
                f"draft-рёбер {len(edges)} больше предела {self._max_edges_per_run} "
                "на прогон (EDGE_CI_MAX_EDGES_PER_RUN) — прогоняйте частями "
                "с EDGE=<edge_id>"
            )
        # Дорогие общие шаги — один раз на прогон: живая проба свежести (соединение
        # к источнику) и чтение allowlist не зависят от ребра.
        freshness = self._freshness_check()
        declarations = self._declarations()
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
        declarations: dict[str, SourceDeclaration] | None,
    ) -> CiReport:
        checks: dict[str, CheckResult] = {}
        errors: list[dict[str, str]] = []
        cost: dict[str, int] = {}
        snapshot_revision: str | None = None
        probe_role = ""
        left = declarations.get(edge.left_table) if declarations is not None else None
        right = declarations.get(edge.right_table) if declarations is not None else None
        schema_name, conn_ref = self._source(left, right)
        checks[CHECK_SNAPSHOT_FRESHNESS] = freshness
        if freshness.status is not CheckStatus.PASSING:
            # Свежесть общая для источника: без неё нельзя проверить ни снимок,
            # ни данные (R7) — все проверки получают причину свежести.
            code = freshness.code or CODE_SNAPSHOT_UNKNOWN
            checks[CHECK_ALLOWLIST] = check(CHECK_ALLOWLIST, CheckStatus.ERROR, code)
            checks.update(_errors(CHECK_ORDER[2:], code))
        elif declarations is None:
            # Реестр прав недоступен: таблица не «не в allowlist», а неизвестна.
            # Это error (инфраструктура), а не приговор заявке (I5 ревью S83).
            checks[CHECK_ALLOWLIST] = check(
                CHECK_ALLOWLIST, CheckStatus.ERROR, CODE_RIGHTS_UNAVAILABLE
            )
            checks[CHECK_OPERATOR] = operator_check(edge)
            checks.update(_errors(CHECK_ORDER[3:], CODE_RIGHTS_UNAVAILABLE))
        else:
            allowlist = self._allowlist_check(edge, left, right)
            checks[CHECK_ALLOWLIST] = allowlist
            checks[CHECK_OPERATOR] = operator_check(edge)
            if allowlist.status is CheckStatus.FAILING:
                # Заявка опровергнута статикой — измерения не применимы;
                # вердикт failing, а не error (R7, I3 ревью S83).
                checks.update(_skipped(CHECK_ORDER[3:], CODE_NOT_APPLICABLE))
            elif allowlist.status is CheckStatus.ERROR:
                checks.update(_errors(CHECK_ORDER[3:], allowlist.code))
            else:
                snapshot, snapshot_code = self._read_snapshot(
                    schema_name, (edge.left_table, edge.right_table)
                )
                if snapshot is None:
                    # Причина чтения снимка — отдельный код (I4): freshness не
                    # перетирается, зависимые проверки — error с этой причиной.
                    checks.update(_errors(CHECK_ORDER[3:], snapshot_code))
                else:
                    snapshot_revision = snapshot.revision
                    facts = _facts(snapshot)
                    checks[CHECK_COLUMNS] = columns_check(edge, facts)
                    declared: dict[str, bool] = {}
                    cast_required = False
                    if checks[CHECK_COLUMNS].status is CheckStatus.PASSING:
                        checks[CHECK_TYPES] = types_check(edge, facts)
                        cast_required = checks[CHECK_TYPES].code == CODE_TYPES_CAST_REQUIRED
                        declared_check, declared = declared_keys_check(edge, facts)
                        checks[CHECK_KEY_DECLARED] = declared_check
                    else:
                        checks.update(
                            _skipped((CHECK_TYPES, CHECK_KEY_DECLARED), CODE_NOT_APPLICABLE)
                        )
                    if not self._dry_run and self._can_probe(checks, allowlist):
                        probe_code = CODE_PROBE_FAILED
                        try:
                            bundle = self._registry.measure(
                                edge,
                                left_columns=edge.left_columns,
                                right_columns=edge.right_columns,
                                cast_required=cast_required,
                            )
                        except EdgeCiProbeError as exc:
                            # Текст исключения не сохраняем: он может нести host/DSN.
                            bundle = None
                            probe_code = getattr(exc, "code", CODE_PROBE_FAILED)
                            errors.append(
                                {
                                    "check": "probes",
                                    "code": probe_code,
                                    "sqlstate": "unavailable",
                                }
                            )
                        if bundle is None:
                            checks.update(_errors(_PROBE_CHECKS, probe_code))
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
        if self._world_schema and left.schema_name.strip().lower() != self._world_schema:
            # Снимок/пробы читаются по схеме источника; канал проб сконфигурирован
            # на world_schema. Иная схема = измерялись бы не те таблицы (I6).
            return check(
                CHECK_ALLOWLIST,
                CheckStatus.ERROR,
                CODE_SCHEMA_MISMATCH,
                evidence={"declared": left.schema_name, "expected": self._world_schema},
            )
        return check(CHECK_ALLOWLIST, CheckStatus.PASSING, CODE_OK)

    @staticmethod
    def _can_probe(checks: dict[str, CheckResult], allowlist: CheckResult) -> bool:
        """Пробы — только после зелёной статики и при разрешённом канале (R4).

        Несовместимые типы ключа — отказ статики: проба SQL `int = date` упала бы
        и превратила бы `failing` в `error`, хотя заявка уже опровергнута снимком
        (типы не доказуемы данными — ADR-006 §4.2).
        """
        return (
            allowlist.status is CheckStatus.PASSING
            and checks[CHECK_OPERATOR].status is CheckStatus.PASSING
            and checks[CHECK_COLUMNS].status is CheckStatus.PASSING
            and checks[CHECK_TYPES].status is CheckStatus.PASSING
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


class EdgeCiCandidateRunner(_SourceGateBase):
    """Evidence по open-кандидатам очереди FK (S90/BL-105, R4/R5).

    Шаги: свежесть снимка → реестр источников (allowlist) → снимок каталога →
    статика типов → value-overlap/join-probe тем же каналом `agent_ci_probe` →
    запись append-only evidence. Статус кандидата/ребра не меняется; решение
    остаётся за владельцем (`agent_fk_candidates`).
    """

    def __init__(
        self,
        *,
        registry: PgEdgeCiProbe,
        snapshot_reader: PgSourceSnapshotReader,
        freshness: SourceFreshnessProbe,
        permissions: PermissionStore,
        tracer: Tracer,
        store: PgFkCandidateStore,
        dry_run: bool = False,
        ds_id: str = DEFAULT_DS_ID,
        world_schema: str,
        max_candidates_per_run: int,
    ) -> None:
        super().__init__(
            registry=registry,
            snapshot_reader=snapshot_reader,
            freshness=freshness,
            permissions=permissions,
            tracer=tracer,
            dry_run=dry_run,
            ds_id=ds_id,
            world_schema=world_schema,
        )
        self._store = store
        self._max_candidates_per_run = max_candidates_per_run

    def run(self) -> FkCandidateRunReport:
        try:
            candidates = self._store.read_open(self._ds_id, self._world_schema)
        except FkCandidateStoreError as exc:
            raise EdgeCiGateError(str(exc)) from exc
        if len(candidates) > self._max_candidates_per_run:
            raise EdgeCiGateError(
                f"open-кандидатов {len(candidates)} больше предела "
                f"{self._max_candidates_per_run} на прогон "
                "(EDGE_CI_MAX_CANDIDATES_PER_RUN) — закройте решения владельца "
                "или поднимите предел"
            )
        if not candidates:
            # Пустая очередь — легитимное состояние (FK-кандидатов нет), не error.
            return FkCandidateRunReport(
                snapshot_revision=None,
                verdict=Verdict.PASSING,
                evidence=(),
                ranking=(),
                writes={"written": 0, "unchanged": 0},
            )
        freshness = self._freshness_check()
        if freshness.status is not CheckStatus.PASSING:
            return self._error_report(
                freshness.code,
                {"check": CHECK_SNAPSHOT_FRESHNESS, "code": freshness.code, "sqlstate": "unknown"},
            )
        declarations = self._declarations()
        if declarations is None:
            return self._error_report(
                CODE_RIGHTS_UNAVAILABLE,
                {
                    "check": CHECK_ALLOWLIST,
                    "code": CODE_RIGHTS_UNAVAILABLE,
                    "sqlstate": "unknown",
                },
            )
        eligible, errors = self._eligible(candidates, declarations)
        if not eligible:
            return self._error_report(CODE_TABLE_NOT_ALLOWLISTED, *errors)
        tables = tuple(
            sorted({table for row in eligible for table in (row.left_table, row.right_table)})
        )
        snapshot, snapshot_code = self._read_snapshot(self._world_schema, tables)
        if snapshot is None:
            return self._error_report(
                snapshot_code,
                {"check": "snapshot", "code": snapshot_code, "sqlstate": "unknown"},
            )
        facts = _facts(snapshot)
        evidence = []
        cost: dict[str, int] = {}
        writes = {"written": 0, "unchanged": 0}
        for row in eligible:
            left_facts = facts.get(row.left_table)
            right_facts = facts.get(row.right_table)
            types = candidate_types_check(
                row.left_columns,
                row.right_columns,
                left_facts.columns if left_facts else {},
                right_facts.columns if right_facts else {},
            )
            bundle = None
            probe_error = CODE_PROBE_FAILED
            if types.status is CheckStatus.PASSING and not self._dry_run:
                cast_required = types.code == CODE_TYPES_CAST_REQUIRED
                try:
                    bundle = self._registry.measure_candidate(
                        left_table=row.left_table,
                        left_columns=row.left_columns,
                        right_table=row.right_table,
                        right_columns=row.right_columns,
                        cast_required=cast_required,
                    )
                except EdgeCiProbeError as exc:
                    # Текст исключения не сохраняем: он может нести host/DSN.
                    probe_error = getattr(exc, "code", CODE_PROBE_FAILED)
            item = build_candidate_evidence(
                row,
                snapshot.revision,
                types_check=types,
                bundle=bundle,
                probe_error=probe_error,
            )
            evidence.append(item)
            for key, value in item.cost.items():
                if key != "elapsed_ms":
                    cost[key] = cost.get(key, 0) + value
            self._emit(
                EVENT_FK_CANDIDATE_VERDICT,
                {PAYLOAD_CANDIDATE_ID: row.candidate_id, PAYLOAD_VERDICT: item.verdict.value},
            )
            if self._dry_run:
                continue
            try:
                result = self._store.write_evidence(item)
            except FkCandidateStoreError as exc:
                raise EdgeCiGateError(str(exc)) from exc
            writes[result] += 1
        ranking = rank_candidates(
            {item.candidate.candidate_id: item for item in evidence},
            tuple(row.candidate_id for row in eligible),
        )
        verdict_counts = {verdict.value: 0 for verdict in Verdict}
        for item in evidence:
            verdict_counts[item.verdict.value] += 1
        overall = (
            Verdict.ERROR
            if errors or any(item.verdict is Verdict.ERROR for item in evidence)
            else Verdict.FAILING
            if any(item.verdict is Verdict.FAILING for item in evidence)
            else Verdict.PASSING
        )
        report = FkCandidateRunReport(
            snapshot_revision=snapshot.revision,
            verdict=overall,
            evidence=tuple(evidence),
            ranking=ranking,
            cost=cost,
            errors=tuple(errors),
            writes=writes,
        )
        if not self._dry_run:
            self._emit(
                EVENT_FK_CANDIDATE_RUN,
                {
                    PAYLOAD_COUNTS: verdict_counts,
                    PAYLOAD_WRITES: dict(writes),
                    "candidates": len(eligible),
                },
            )
        return report

    def _eligible(
        self,
        candidates: tuple[FkCandidateRow, ...],
        declarations: dict[str, SourceDeclaration],
    ) -> tuple[list[FkCandidateRow], list[dict[str, str]]]:
        """Кандидаты в allowlist одного канала; прочие — безопасная ошибка без проб."""
        eligible: list[FkCandidateRow] = []
        errors: list[dict[str, str]] = []
        for row in candidates:
            left = declarations.get(row.left_table)
            right = declarations.get(row.right_table)
            if left is None or right is None:
                errors.append(self._error(row, CHECK_ALLOWLIST, CODE_TABLE_NOT_ALLOWLISTED))
                continue
            if (left.schema_name, left.conn_ref) != (right.schema_name, right.conn_ref) or (
                left.conn_ref not in _PROBE_CONN_REFS or not left.schema_name
            ):
                errors.append(self._error(row, CHECK_ALLOWLIST, CODE_EDGE_MULTI_SOURCE))
                continue
            if self._world_schema and left.schema_name.strip().lower() != self._world_schema:
                errors.append(self._error(row, CHECK_ALLOWLIST, CODE_SCHEMA_MISMATCH))
                continue
            eligible.append(row)
        return eligible, errors

    @staticmethod
    def _error(row: FkCandidateRow, check_name: str, code: str) -> dict[str, str]:
        return {
            "candidate_id": str(row.candidate_id),
            "check": check_name,
            "code": code,
            "sqlstate": "unknown",
        }

    def _error_report(self, code: str, *errors: dict[str, str]) -> FkCandidateRunReport:
        return FkCandidateRunReport(
            snapshot_revision=None,
            verdict=Verdict.ERROR,
            evidence=(),
            ranking=(),
            errors=tuple(errors)
            or ({"check": "fk_candidates", "code": code, "sqlstate": "unknown"},),
        )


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


def _build_source_gate_deps(
    settings: Settings,
    *,
    registry: PgEdgeCiProbe | None = None,
    snapshot_reader: PgSourceSnapshotReader | None = None,
    freshness: SourceFreshnessProbe | None = None,
    permissions: PermissionStore | None = None,
    tracer: Tracer | None = None,
) -> dict[str, object]:
    """Общие зависимости гейта рёбер и режима кандидатов (DSN/каналы/пробы)."""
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
    return {
        "registry": configured,
        "snapshot_reader": snapshot_reader or PgSourceSnapshotReader(control_dsn),
        "freshness": freshness_probe,
        "permissions": permission_store,
        "tracer": tracer,
    }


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
    return EdgeCiGateRunner(
        **_build_source_gate_deps(
            settings,
            registry=registry,
            snapshot_reader=snapshot_reader,
            freshness=freshness,
            permissions=permissions,
            tracer=tracer,
        ),
        dry_run=dry_run,
        world_schema=settings.world_schema,
        max_edges_per_run=settings.edge_ci_max_edges_per_run,
    )


def build_fk_candidate_runner(
    settings: Settings,
    *,
    registry: PgEdgeCiProbe | None = None,
    snapshot_reader: PgSourceSnapshotReader | None = None,
    freshness: SourceFreshnessProbe | None = None,
    permissions: PermissionStore | None = None,
    tracer: Tracer | None = None,
    store: PgFkCandidateStore | None = None,
    dry_run: bool = False,
) -> EdgeCiCandidateRunner:
    """Собрать режим evidence очереди FK-кандидатов (S90/BL-105)."""
    return EdgeCiCandidateRunner(
        **_build_source_gate_deps(
            settings,
            registry=registry,
            snapshot_reader=snapshot_reader,
            freshness=freshness,
            permissions=permissions,
            tracer=tracer,
        ),
        store=store or PgFkCandidateStore(settings.postgres_dsn.get_secret_value()),
        dry_run=dry_run,
        world_schema=settings.world_schema,
        max_candidates_per_run=settings.edge_ci_max_candidates_per_run,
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


def build_fk_candidate_runner_from_env(*, tracer: Tracer | None = None) -> EdgeCiCandidateRunner:
    """Режим кандидатов из окружения (точка запуска `apps`)."""
    return build_fk_candidate_runner(load_settings(), tracer=tracer)


# --- Активация ребра (S84/BL-067 3.2–3.3; ADR-013 §4a.10, R1/R3/R5) ---


class EdgeActivator:
    """Активация `draft → active` по passing-отчёту: свежесть → DB-функция.

    Операторская команда, не runtime-путь ответа (R5). Свежесть источника S82 —
    до соединения канала записи; активация требует `ok` (fail-closed: `unknown`
    означает, что проверить нечего, — в отличие от рантайма, где он fail-open).
    Условие активации (отчёт v1/passing/edge_version/текущий снимок/оператор)
    проверяет SECURITY DEFINER функция `ctrl_0007` — единый источник истины;
    здесь только причина отказа по свежести и события.
    """

    def __init__(
        self,
        *,
        activator: PgEdgeActivator,
        freshness: SourceFreshnessProbe,
        tracer: Tracer,
    ) -> None:
        self._activator = activator
        self._freshness = freshness
        self._tracer = tracer

    def activate(self, edge_id: str) -> dict[str, object]:
        """Активировать ребро; `EdgeActivationRefused` — отказ без изменений."""
        try:
            freshness = self._freshness.probe()
        except _FRESHNESS_PROBE_ERRORS:
            # Сбой самой пробы (права/сеть) — тот же fail-closed, что у гейта
            # (`_freshness_check` → unavailable): оператор видит код, а не
            # трассировку psycopg с host/port, и событие refused фиксируется.
            code = f"{CODE_FRESHNESS_PREFIX}{SourceFreshnessStatus.UNAVAILABLE.value}"
            self._refused(edge_id, code)
            raise EdgeActivationRefused(code) from None
        if freshness.status is not SourceFreshnessStatus.OK:
            code = f"{CODE_FRESHNESS_PREFIX}{freshness.status.value}"
            self._refused(edge_id, code)
            raise EdgeActivationRefused(code)
        try:
            record = self._activator.activate(edge_id)
        except EdgeActivationRefused as exc:
            self._refused(edge_id, exc.code)
            raise
        self._emit(
            EVENT_EDGE_CI_ACTIVATED,
            {
                PAYLOAD_EDGE_ID: edge_id,
                PAYLOAD_VERSION: record.get("version"),
                PAYLOAD_REVIEWED_AT: record.get("reviewed_at"),
                # Ответственный — роль канала записи; identity пользователя в
                # операторской команде нет (реестр ведёт владелец через ревью).
                PAYLOAD_ACTOR: REGISTRY_WRITER_ROLE,
            },
        )
        return record

    def _refused(self, edge_id: str, code: str) -> None:
        self._emit(EVENT_EDGE_CI_REFUSED, {PAYLOAD_EDGE_ID: edge_id, PAYLOAD_CODE: code})

    def _emit(self, event: str, payload: dict[str, object]) -> None:
        self._tracer.record(Trace(event=event, payload=payload))


def _assert_writer_channel(dsn: str) -> None:
    """Канал записи — роль `registry_writer` (R3), fail-fast до соединения.

    Проверка — по учётке DSN, не по имени хоста: endpoint control plane уже
    сверен валидатором `Settings` (карта DSN). Ошибка без DSN в тексте.
    """
    account = urlsplit(dsn).username or ""
    if account != REGISTRY_WRITER_ROLE:
        raise EdgeCiGateError(
            "REGISTRY_WRITER_DSN указывает не на роль registry_writer — канал "
            "активации принадлежит владельцу реестра (ADR-013 §4a.10, R3)"
        )


def build_edge_activator(
    settings: Settings,
    *,
    activator: PgEdgeActivator | None = None,
    freshness: SourceFreshnessProbe | None = None,
    tracer: Tracer | None = None,
) -> EdgeActivator:
    """Собрать активатор (канал записи — control, R3; свежесть — S82 как есть)."""
    dsn = settings.registry_writer_dsn.get_secret_value().strip()
    if not dsn:
        raise EdgeCiGateError(
            "REGISTRY_WRITER_DSN не задан: активация идёт каналом владельца "
            "реестра — задайте его в .env (см. .env.example; ADR-013 §4a.10, R3)"
        )
    _assert_writer_channel(dsn)
    permission_store = PgPermissionStore(
        settings.agent_planner_dsn.get_secret_value(), world_schema=settings.world_schema
    )
    freshness_probe = freshness or _build_freshness_probe(settings, permission_store)
    if tracer is None:
        configure_logging(resolve_log_format(settings.log_format, default=LOG_FORMAT_CONSOLE))
        tracer = JsonlTracer(settings.trace_jsonl_path)
    return EdgeActivator(
        activator=activator or PgEdgeActivator(dsn),
        freshness=freshness_probe,
        tracer=tracer,
    )


def build_edge_activator_from_env(*, tracer: Tracer | None = None) -> EdgeActivator:
    """Активатор из окружения (точка запуска `apps.activate_edge`)."""
    return build_edge_activator(load_settings(), tracer=tracer)
