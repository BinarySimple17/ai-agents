"""Eval-only декоратор `SQLExecutor` — захват фактических строк в памяти (S11011).

Порт — `application/ports/eval_rows.py`; сборка — только
`composition/runtime.py::build_eval_process` (D-072 R1/R2). Декоратор стоит
внутри `container.executor` (под `InstrumentedSQLExecutor`) и записывает
результат исполнения ТОЛЬКО пока вооружён контекст `capture(...)` вокруг
`run/resume` прогона: gold SQL верификатора исполняется позже, вне окна
захвата, и в буфер не попадает. Ключ записи — `(trace_id, sql)`; `take()`
одноразовый (забирает последний результат того же SQL и очищает записи
этого прогона), `clear()` освобождает всё. Строки живут только в памяти
процесса и не логируются/не сериализуются (`CapturedRows.rows` без repr).
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Any

from text_to_sql_agent.application.ports.eval_rows import CapturedRows
from text_to_sql_agent.application.ports.sql_executor import (
    QueryRequest,
    QueryResult,
    SQLExecutor,
)
from text_to_sql_agent.domain.entities import RunContext


class RecordingSQLExecutor:
    """`SQLExecutor`-декоратор: in-memory захват результатов вооружённых прогонов."""

    def __init__(self, executor: SQLExecutor) -> None:
        self._executor = executor
        self._lock = threading.Lock()
        # Стек фильтров захвата: None — любой trace_id, str — только этот прогон.
        self._armed: list[str | None] = []
        self._captures: dict[str, list[tuple[str, CapturedRows]]] = {}

    def __getattr__(self, name: str) -> Any:
        """Делегировать прочие методы адаптера (e.g. `ping` readiness)."""
        return getattr(self._executor, name)

    def capture(self, trace_id: str | None = None) -> AbstractContextManager[None]:
        """Контекст-менеджер: захват активен только внутри блока (один прогон)."""

        @contextmanager
        def _scope() -> Iterator[None]:
            with self._lock:
                self._armed.append(trace_id)
            try:
                yield
            finally:
                with self._lock:
                    if self._armed:
                        self._armed.pop()

        return _scope()

    def _records(self, trace_id: str) -> bool:
        """Активен ли захват для этого прогона (вызывается под lock)."""
        return any(armed is None or armed == trace_id for armed in self._armed)

    def execute(self, request: QueryRequest, *, ctx: RunContext) -> QueryResult:
        result = self._executor.execute(request, ctx=ctx)
        rows_are_dicts = all(isinstance(row, dict) for row in result.rows)
        with self._lock:
            if self._armed and self._records(ctx.trace_id) and rows_are_dicts:
                captured = CapturedRows(
                    rows=tuple(dict(row) for row in result.rows),
                    row_count=result.row_count,
                    truncated=result.truncated,
                )
                self._captures.setdefault(ctx.trace_id, []).append((request.sql, captured))
        return result

    def take(self, trace_id: str | None, sql: str) -> CapturedRows | None:
        """Одноразово забрать последний результат того же SQL для прогона."""
        if not trace_id:
            return None
        with self._lock:
            # Записи прогона освобождаются целиком: прошлые SQL (ремонт/clarify)
            # не могут попасть в проверку повторно.
            entries = self._captures.pop(trace_id, [])
        for stored_sql, captured in reversed(entries):
            if stored_sql == sql:
                return captured
        return None

    def clear(self) -> None:
        """Освободить все захваты и снять незакрытые вооружения (finally раннера)."""
        with self._lock:
            self._captures.clear()
            self._armed.clear()
