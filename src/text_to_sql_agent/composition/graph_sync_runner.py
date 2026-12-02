"""GraphRunner-обёртка: сверка ревизий графа ДО прогона (S35, ADR-006 §4.3).

«Счётчик будит синк»: composition оборачивает FSM-раннер в этот адаптер, чтобы
старт прогона сверял ревизию реестра (`settings_version('relationships')`) с
ревизией снапшота. Слой приложения о графовой памяти не знает (AnswerQuestion
получает GraphRunner через DI — S00); сверка живёт в адаптере
`SchemaGraphStore.ensure_synced`, обёртка только вызывает её и переводит сбой в
честный fail-исход (S00-8): прогон не начинается по устаревшему снимку молча.

Почему обёртка, а не узел FSM: контракт 1 «15 узлов» не трогается (ruling
ARCH-GATE S35 (а)); resume сверку не повторяет — прогон уже стартовал.
"""

from collections.abc import Mapping
from typing import Any

from text_to_sql_agent.application.ports.graph_runner import GraphRunner
from text_to_sql_agent.application.ports.schema_graph_store import (
    SchemaGraphError,
    SchemaGraphStore,
)
from text_to_sql_agent.application.ports.tracer import EVENT_GRAPH_SYNC, Tracer
from text_to_sql_agent.domain.entities import Trace

# Класс/текст честного отказа (S9: пользователю — фиксированный текст, деталь —
# операторскому трейсу). Прогон не начат: снимок может быть устаревшим.
GRAPH_SYNC_UNAVAILABLE_CLASS = "graph_sync_unavailable"
GRAPH_SYNC_UNAVAILABLE_MESSAGE = "граф связей недоступен — прогон не начат (fail-closed)"


class GraphSyncRunner:
    """GraphRunner-обёртка: `ensure_synced` на старте, сбой — fail-исход."""

    def __init__(
        self,
        runner: GraphRunner,
        graph_store: SchemaGraphStore,
        *,
        tracer: Tracer | None = None,
    ) -> None:
        self._runner = runner
        self._graph_store = graph_store
        self._tracer = tracer

    def run(self, state: Mapping[str, Any], *, thread_id: str | None = None) -> dict[str, Any]:
        # Корреляция события с прогоном (M5 ревью S35): user_id/trace_id — как
        # у соседних событий (execute.probe/plan_joins.*); state.start наполнен.
        correlation = {
            "user_id": state.get("user_id"),
            "trace_id": state.get("trace_id"),
        }
        try:
            report = self._graph_store.ensure_synced()
        except SchemaGraphError as exc:
            self._record({**correlation, "action": "unavailable", "detail": str(exc)})
            return {
                **state,
                "outcome": "fail",
                "error": {
                    "class": GRAPH_SYNC_UNAVAILABLE_CLASS,
                    "message": GRAPH_SYNC_UNAVAILABLE_MESSAGE,
                },
            }
        self._record({**correlation, "action": "synced" if report is not None else "fresh"})
        return self._runner.run(state, thread_id=thread_id)

    def resume(self, answer: str, *, thread_id: str, question: str | None = None) -> dict[str, Any]:
        # Сверка не повторяется: прогон уже стартовал (resume — тот же thread).
        return self._runner.resume(answer, thread_id=thread_id, question=question)

    def _record(self, payload: dict[str, Any]) -> None:
        if self._tracer is not None:
            self._tracer.record(Trace(event=EVENT_GRAPH_SYNC, payload=payload))
