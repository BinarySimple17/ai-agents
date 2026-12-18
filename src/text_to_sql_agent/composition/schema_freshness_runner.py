"""GraphRunner-обёртка: проверка свежести снимка схемы ДО прогона (S11003).

Прецедент `GraphSyncRunner` (S35): слой приложения о снимке схемы не знает,
composition оборачивает раннер и переводит устаревание/отсутствие/недоступность
в честный терминальный `fail` (S00-8). Проверка идёт на КАЖДЫЙ `run` (кэша нет
— ловушка 5 S11003); `resume` проверку не повторяет (прогон уже стартовал).

Пользовательское сообщение — фиксированный текст с командой восстановления
`make ingest-schema` (S9); хэши и сыровая ошибка пробы пишутся только в событие
`schema.freshness` (операторский JSONL/OTel).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from text_to_sql_agent.application.ports.catalog_revision import (
    CatalogRevision,
    RightsUnavailableError,
)
from text_to_sql_agent.application.ports.graph_runner import GraphRunner
from text_to_sql_agent.application.ports.schema_snapshot import (
    BUSINESS_SOURCE_KEY,
    SchemaSnapshotStore,
)
from text_to_sql_agent.application.ports.tracer import EVENT_SCHEMA_FRESHNESS, Tracer
from text_to_sql_agent.domain.entities import Trace

_RECOVERY_COMMAND = "make ingest-schema"
_DETAIL_MAX_CHARS = 300

SCHEMA_STALE_CLASS = "schema_stale"
SCHEMA_SNAPSHOT_MISSING_CLASS = "schema_snapshot_missing"
SCHEMA_SOURCE_UNAVAILABLE_CLASS = "schema_source_unavailable"

SCHEMA_STALE_MESSAGE = (
    f"схема данных изменилась — обновите снимок схемы: выполните {_RECOVERY_COMMAND}"
)
SCHEMA_SNAPSHOT_MISSING_MESSAGE = f"снимок схемы данных отсутствует — выполните {_RECOVERY_COMMAND}"
SCHEMA_SOURCE_UNAVAILABLE_MESSAGE = (
    f"схема данных недоступна для проверки актуальности — выполните {_RECOVERY_COMMAND}"
)


def _shorten(message: str) -> str:
    normalized = " ".join(message.split())
    if len(normalized) <= _DETAIL_MAX_CHARS:
        return normalized
    return normalized[: _DETAIL_MAX_CHARS - 1] + "…"


class SchemaFreshnessRunner:
    """GraphRunner-обёртка: fresh → прогон; stale/нет снимка/недоступна → fail."""

    def __init__(
        self,
        runner: GraphRunner,
        snapshot_store: SchemaSnapshotStore,
        catalog_revision: CatalogRevision,
        *,
        tracer: Tracer | None = None,
        source_key: str = BUSINESS_SOURCE_KEY,
    ) -> None:
        self._runner = runner
        self._snapshot_store = snapshot_store
        self._catalog_revision = catalog_revision
        self._tracer = tracer
        self._source_key = source_key

    def run(self, state: Mapping[str, Any], *, thread_id: str | None = None) -> dict[str, Any]:
        correlation = {
            "user_id": state.get("user_id"),
            "trace_id": state.get("trace_id"),
        }
        try:
            snapshot = self._snapshot_store.current(self._source_key)
        except RightsUnavailableError as exc:
            self._record({**correlation, "action": "unavailable", "detail": _shorten(str(exc))})
            return self._fail(
                state, SCHEMA_SOURCE_UNAVAILABLE_CLASS, SCHEMA_SOURCE_UNAVAILABLE_MESSAGE
            )
        if snapshot is None:
            self._record({**correlation, "action": "missing"})
            return self._fail(state, SCHEMA_SNAPSHOT_MISSING_CLASS, SCHEMA_SNAPSHOT_MISSING_MESSAGE)
        try:
            current_hash = self._catalog_revision.revision()
        except RightsUnavailableError as exc:
            self._record({**correlation, "action": "unavailable", "detail": _shorten(str(exc))})
            return self._fail(
                state, SCHEMA_SOURCE_UNAVAILABLE_CLASS, SCHEMA_SOURCE_UNAVAILABLE_MESSAGE
            )
        if snapshot.revision_hash != current_hash:
            self._record(
                {
                    **correlation,
                    "action": "stale",
                    "snapshot_hash": snapshot.revision_hash,
                    "current_hash": current_hash,
                }
            )
            return self._fail(state, SCHEMA_STALE_CLASS, SCHEMA_STALE_MESSAGE)
        self._record({**correlation, "action": "fresh", "revision_hash": current_hash})
        return self._runner.run(state, thread_id=thread_id)

    def resume(self, answer: str, *, thread_id: str, question: str | None = None) -> dict[str, Any]:
        # Сверка не повторяется: прогон уже стартовал (прецедент GraphSyncRunner).
        return self._runner.resume(answer, thread_id=thread_id, question=question)

    @staticmethod
    def _fail(state: Mapping[str, Any], error_class: str, message: str) -> dict[str, Any]:
        return {
            **state,
            "outcome": "fail",
            "error": {"class": error_class, "message": message},
        }

    def _record(self, payload: dict[str, Any]) -> None:
        if self._tracer is not None:
            self._tracer.record(Trace(event=EVENT_SCHEMA_FRESHNESS, payload=payload))
