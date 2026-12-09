"""Свежесть снимка каталога источника: проба и координатор гейта (S82/BL-067 2.8).

Рулинги ARCH-GATE S82 (ADR-013 §4a.8):

- **R1 — проба содержательная.** Устаревание — не только возраст (`taken_at`),
  но и расхождение живой ревизии мира с ревизией снимка (`revision_mismatch`):
  интроспектор S78 под `agent_ro` пересчитывает `snapshot_revision()` по
  объявленному скоупу; смена физики/GRANT-дрейфа видна без ожидания ingest.
  Возраст — вторая причина; TTL не единственный механизм (research §7/R5).
- **R2 — шов composition, без нового порта/узла.** Гейт — pre-flight: identity →
  capability → source_catalog → guardrails → слот. Чтение заголовка/реестра —
  fail-closed (`unavailable` блокирует), сбой самой живой пробы — fail-open
  (`unknown`, как UNKNOWN capability-check S76/R3).
- **R6 — рантайм-вердикт.** `current` всегда `complete` (CHECK миграции 0003),
  поэтому условие «status != complete на пути ответа» недостижимо; блокируют
  реестр, не вложенный в таблицы снимка, блокирующие классы `reconciliation`
  текущего снимка и `revision_mismatch`.
- **R7 — события.** `source_catalog.stale|incomplete|unavailable` — WARNING при
  смене вердикта (не каждый цикл); `refused` — отказ прогона. Payload — статусы,
  коды причин и счётчики классов, БЕЗ имён таблиц/колонок, DSN и текстов ошибок
  (имена живут только в `reconciliation` jsonb).
"""

import threading
import time
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from text_to_sql_agent.application.ports.permission_store import (
    DEFAULT_DS_ID,
    PermissionStore,
)
from text_to_sql_agent.application.ports.tracer import (
    EVENT_SOURCE_CATALOG_INCOMPLETE,
    EVENT_SOURCE_CATALOG_PROBE_ERROR,
    EVENT_SOURCE_CATALOG_REFUSED,
    EVENT_SOURCE_CATALOG_STALE,
    EVENT_SOURCE_CATALOG_UNAVAILABLE,
    PAYLOAD_AGE_S,
    PAYLOAD_CLASSES,
    PAYLOAD_REASON,
    PAYLOAD_STATUS,
    Tracer,
)
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.persistence.snapshot_columns_catalog import (
    PgSnapshotCatalogReader,
)
from text_to_sql_agent.infrastructure.persistence.source_introspector import (
    PgSourceIntrospector,
    snapshot_revision,
)
from text_to_sql_agent.infrastructure.persistence.source_reconciliation import (
    BLOCKING_CLASSES,
    VERDICT_INCOMPLETE,
)

__all__ = [
    "REASON_AGE",
    "REASON_DECLARED_MISSING",
    "REASON_HEADER_UNAVAILABLE",
    "REASON_INCOMPLETE_ATTEMPT",
    "REASON_NO_CURRENT",
    "REASON_PROBE_ERROR",
    "REASON_RECONCILIATION",
    "REASON_REGISTRY_EMPTY",
    "REASON_REVISION_MISMATCH",
    "SourceFreshnessMonitor",
    "SourceFreshnessProbe",
    "SourceFreshnessReport",
    "SourceFreshnessStatus",
]

# Окно throttle опроса /readyz (BL-104(1)): полная проба — два соединения +
# интроспекция; конкурентные опросы при блокирующем вердикте складывались бы
# в `_refresh_lock` и душили БД. В окне отдаётся последний вердикт без пробы.
PROBE_THROTTLE_S = 10.0

REASON_AGE = "age"
REASON_REVISION_MISMATCH = "revision_mismatch"
REASON_DECLARED_MISSING = "declared_missing"
REASON_NO_CURRENT = "no_current"
REASON_HEADER_UNAVAILABLE = "header_unavailable"
REASON_REGISTRY_UNAVAILABLE = "registry_unavailable"
REASON_REGISTRY_EMPTY = "registry_empty"
REASON_RECONCILIATION = "reconciliation"
REASON_INCOMPLETE_ATTEMPT = "incomplete_attempt"
REASON_PROBE_ERROR = "probe_error"

# stop() ждёт поток не дольше самой медленной пробы: connect_timeout 10 s +
# statement bound (capability_check_timeout_s ≤ 30 s) + запас (прецедент S76).
_SHUTDOWN_JOIN_TIMEOUT_S = 45.0


class SourceFreshnessStatus(StrEnum):
    """Вердикт pre-flight гейта (R3/R6): тело `/readyz` — только статусы."""

    OK = "ok"
    UNKNOWN = "unknown"
    STALE = "stale"
    INCOMPLETE = "incomplete"
    MISSING = "missing"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class SourceFreshnessReport:
    """Последний вердикт пробы: статус, код причины, возраст, счётчики классов."""

    status: SourceFreshnessStatus
    reason: str | None = None
    age_s: float | None = None
    snapshot_id: int | None = None
    probe_failed: bool = False
    classes: dict[str, int] | None = None

    def blocks_run(self) -> bool:
        """Отказ до LLM/SQL: stale/incomplete/missing/unavailable (R3).

        UNKNOWN — сбой самой живой пробы: fail-open, как UNKNOWN capability-check
        (R2/D-053); оператор видит статус и `reason=probe_error`, но прогон идёт.
        """
        return self.status not in (SourceFreshnessStatus.OK, SourceFreshnessStatus.UNKNOWN)

    def payload(self) -> dict[str, object]:
        """Безопасный payload события/readyz: статус и код, без имён и DSN."""
        body: dict[str, object] = {PAYLOAD_STATUS: self.status.value}
        if self.reason is not None:
            body[PAYLOAD_REASON] = self.reason
        if self.age_s is not None:
            body[PAYLOAD_AGE_S] = self.age_s
        if self.classes:
            body[PAYLOAD_CLASSES] = dict(self.classes)
        return body


class SourceFreshnessProbe(Protocol):
    """Шов пробы: один потребитель — монитор в composition (R2)."""

    def probe(self) -> SourceFreshnessReport: ...


class PgSourceFreshnessProbe:
    """Проба свежести: реестр + заголовок снимка + живая ревизия мира (R1).

    Реестр и заголовок — control под planner-DSN (runtime-канал S81/R2);
    живая ревизия — `PgSourceIntrospector.introspect()` под `agent_ro` — тот же
    интроспектор S78, без нового SQL (R8): семантика дрейфа не разъезжается.
    """

    def __init__(
        self,
        *,
        store: PermissionStore,
        reader: PgSnapshotCatalogReader,
        introspector: PgSourceIntrospector,
        world_schema: str,
        max_age_s: int,
        ds_id: str = DEFAULT_DS_ID,
    ) -> None:
        self._store = store
        self._reader = reader
        self._introspector = introspector
        self._world_schema = world_schema
        self._max_age_s = float(max_age_s)
        self._ds_id = ds_id

    def probe(self) -> SourceFreshnessReport:
        declared = self._declared_tables()
        if not declared:
            return SourceFreshnessReport(
                status=SourceFreshnessStatus.INCOMPLETE,
                reason=REASON_REGISTRY_EMPTY,
            )
        try:
            state = self._reader.current_state()
        except Exception:
            # Заголовок/таблицы снимка недоступны — fail-closed (R2): недоступный
            # control не принимаем за «свежо». Текст ошибки наружу не уходит.
            return SourceFreshnessReport(
                status=SourceFreshnessStatus.UNAVAILABLE,
                reason=REASON_HEADER_UNAVAILABLE,
            )
        if state is None:
            return SourceFreshnessReport(
                status=SourceFreshnessStatus.MISSING,
                reason=REASON_NO_CURRENT,
            )
        if state.status != "complete":
            return SourceFreshnessReport(
                status=SourceFreshnessStatus.INCOMPLETE,
                reason=REASON_RECONCILIATION,
                snapshot_id=state.snapshot_id,
            )
        if state.newer_incomplete:
            # R5 S82: последний ingest записал служебную `incomplete`, указатель
            # не сдвинут; жить на старом снимке нельзя — fail-closed до LLM/SQL.
            return SourceFreshnessReport(
                status=SourceFreshnessStatus.INCOMPLETE,
                reason=REASON_INCOMPLETE_ATTEMPT,
                snapshot_id=state.snapshot_id,
            )
        if state.age_s > self._max_age_s:
            return SourceFreshnessReport(
                status=SourceFreshnessStatus.STALE,
                reason=REASON_AGE,
                age_s=state.age_s,
                snapshot_id=state.snapshot_id,
            )
        missing = sorted(declared - state.tables)
        if missing:
            return SourceFreshnessReport(
                status=SourceFreshnessStatus.INCOMPLETE,
                reason=REASON_DECLARED_MISSING,
                snapshot_id=state.snapshot_id,
                classes={REASON_DECLARED_MISSING: len(missing)},
            )
        blocking = _blocking_classes(state.reconciliation)
        if blocking:
            return SourceFreshnessReport(
                status=SourceFreshnessStatus.INCOMPLETE,
                reason=REASON_RECONCILIATION,
                snapshot_id=state.snapshot_id,
                classes=blocking,
            )
        try:
            introspection = self._introspector.introspect(self._world_schema, declared)
        except Exception:
            # Сбой живой пробы — UNKNOWN, гейт не включаем (fail-open R2/R3):
            # возраст/статус/реестр уже проверены выше. Отдельный статус, чтобы
            # оператор отличал «проверено и свежо» от «проверка не выполнялась».
            return SourceFreshnessReport(
                status=SourceFreshnessStatus.UNKNOWN,
                reason=REASON_PROBE_ERROR,
                snapshot_id=state.snapshot_id,
                probe_failed=True,
            )
        if snapshot_revision(introspection) != state.revision:
            return SourceFreshnessReport(
                status=SourceFreshnessStatus.STALE,
                reason=REASON_REVISION_MISMATCH,
                age_s=state.age_s,
                snapshot_id=state.snapshot_id,
            )
        return SourceFreshnessReport(
            status=SourceFreshnessStatus.OK,
            age_s=state.age_s,
            snapshot_id=state.snapshot_id,
        )

    def _declared_tables(self) -> frozenset[str]:
        """Объявленные таблицы схемы мира; сбой чтения реестра — исключение."""
        schema = self._world_schema.strip().lower()
        return frozenset(
            declaration.table_name.strip().lower()
            for declaration in self._store.data_sources(self._ds_id)
            if declaration.schema_name.strip().lower() == schema and declaration.table_name.strip()
        )


class SourceFreshnessMonitor:
    """Последний вердикт + фоновый цикл + события (composition, R1/R7).

    Периодика — тот же ритм, что capability-check S76 (`Settings.capability_
    check_interval_s`): обе пробы читают метаданные/права источника, минутная
    точность не нужна. Выключателя нет (R1): свежесть снимка — обязательный
    инвариант пути ответа, `capability_check_enabled` на неё не распространяется.
    """

    def __init__(
        self,
        probe: SourceFreshnessProbe,
        tracer: Tracer,
        *,
        interval_s: float,
        probe_throttle_s: float = PROBE_THROTTLE_S,
    ) -> None:
        self._probe = probe
        self._tracer = tracer
        self._interval_s = float(interval_s)
        self._probe_throttle_s = float(probe_throttle_s)
        self._latest: SourceFreshnessReport | None = None
        self._last_signature: tuple[object, ...] | None = None
        self._state_lock = threading.Lock()
        self._refresh_lock = threading.Lock()
        self._throttle_lock = threading.Lock()
        self._last_refresh_at: float | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def latest(self) -> SourceFreshnessReport | None:
        with self._state_lock:
            return self._latest

    def blocks_run(self) -> bool:
        """Гейт прогона: последний вердикт не OK (None — проба ещё не была)."""
        report = self.latest
        return report is not None and report.blocks_run()

    def refresh(self) -> SourceFreshnessReport:
        """Выполнить пробу; сбой координатора — UNAVAILABLE (fail-closed)."""
        with self._refresh_lock:
            try:
                report = self._probe.probe()
            except Exception:
                report = SourceFreshnessReport(
                    status=SourceFreshnessStatus.UNAVAILABLE,
                    reason=REASON_REGISTRY_UNAVAILABLE,
                )
            signature = (
                report.status.value,
                report.reason,
                report.probe_failed,
                tuple(sorted((report.classes or {}).items())),
            )
            with self._state_lock:
                previous = self._last_signature
                self._latest = report
                self._last_signature = signature
            if signature != previous:
                self._publish(report)
        return report

    def refresh_once(self) -> SourceFreshnessReport:
        """Один прогон для CLI/eval (без потока, R2)."""
        return self.refresh()

    def refresh_throttled(self) -> SourceFreshnessReport:
        """Опрос `/readyz`/гейта: проба не чаще окна (BL-104(1)/(2)).

        В окне возвращается последний вердикт без соединений; первый вызов
        всегда пробует, поэтому вердикт после вызова всегда есть.
        """
        with self._throttle_lock:
            now = time.monotonic()
            if (
                self._last_refresh_at is not None
                and now - self._last_refresh_at < self._probe_throttle_s
            ):
                latest = self.latest
                if latest is not None:
                    return latest
            self._last_refresh_at = now
        return self.refresh()

    def record_refusal(self) -> None:
        """Событие отказа прогона гейтом (R7): статус/причина, без имён."""
        report = self.latest
        if report is None:
            return
        self._tracer.record(Trace(event=EVENT_SOURCE_CATALOG_REFUSED, payload=report.payload()))

    def start(self) -> None:
        """Синхронный первый прогон + daemon-цикл (AppRuntime.build, R2)."""
        if self._thread is not None:
            return
        self.refresh()
        thread = threading.Thread(target=self._loop, name="source-freshness", daemon=True)
        self._thread = thread
        thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=_SHUTDOWN_JOIN_TIMEOUT_S)

    def _loop(self) -> None:
        while not self._stop.wait(self._interval_s):
            try:
                self.refresh()
            except Exception:  # pragma: no cover - дефект координатора, не пробы
                continue

    def _publish(self, report: SourceFreshnessReport) -> None:
        event = _event_for(report)
        if event is None:
            return
        self._tracer.record(Trace(event=event, payload=report.payload()))


def _event_for(report: SourceFreshnessReport) -> str | None:
    """Событие смены вердикта (R7): OK событий не даёт."""
    if report.status is SourceFreshnessStatus.STALE:
        return EVENT_SOURCE_CATALOG_STALE
    if report.status is SourceFreshnessStatus.INCOMPLETE:
        return EVENT_SOURCE_CATALOG_INCOMPLETE
    if report.status is SourceFreshnessStatus.UNKNOWN:
        # BL-104(3): сбой живой пробы — fail-open и отдельное событие: аварийный
        # алерт «каталог не готов» не должен ловить UNKNOWN при работающих прогонах.
        return EVENT_SOURCE_CATALOG_PROBE_ERROR
    if report.status is SourceFreshnessStatus.UNAVAILABLE:
        return EVENT_SOURCE_CATALOG_UNAVAILABLE
    return None


def _blocking_classes(reconciliation: dict[str, object] | None) -> dict[str, int]:
    """Блокирующие классы отчёта текущего снимка → счётчики (без имён).

    `None` — снимок до S82 (отчёта нет), блокеров нет: ревизия/возраст/реестр
    уже проверены. `verdict=incomplete` без классов (дефект стыка) — блокер
    счётчиком `reconciliation`, иначе гейт молча пропустил бы неполный снимок.
    """
    if not reconciliation:
        return {}
    classes = reconciliation.get("classes")
    counts: dict[str, int] = {}
    if isinstance(classes, dict):
        for name, values in classes.items():
            if name in BLOCKING_CLASSES and isinstance(values, list) and values:
                counts[str(name)] = len(values)
    if not counts and reconciliation.get("verdict") == VERDICT_INCOMPLETE:
        return {REASON_RECONCILIATION: 1}
    return counts
