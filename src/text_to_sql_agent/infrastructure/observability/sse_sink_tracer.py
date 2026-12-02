"""Sink-трейсер SSE (S50/feat-027, ADR-012 §3.1 п. 3): события прогона → очередь.

Адаптер порта `Tracer` (прецедент `JsonlTracer`/`ConsoleTracer`, композиция —
`TeeTracer`): событие прогона кладётся в `queue.Queue`, из которой sync-генератор
Starlette кадрирует SSE. Очередь привязывается на время прогона (`bind`), потому
что контейнер один на процесс и одновременно идёт не более одного прогона
(canon-check R2).

Best-effort: `record` не поднимает исключений — трейс не должен рвать прогон
(та же политика, что у TeeTracer/JsonlTracer).
"""

import queue
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from text_to_sql_agent.domain.entities import Trace


class SseSinkTracer:
    """Порт `Tracer` → очередь текущего прогона; вне прогона события игнорируются."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: queue.Queue[Trace] | None = None

    @contextmanager
    def bind(self, target: queue.Queue[Trace]) -> Iterator[None]:
        """Привязать очередь к текущему прогону; снять привязку в finally."""
        with self._lock:
            self._queue = target
        try:
            yield
        finally:
            with self._lock:
                if self._queue is target:
                    self._queue = None

    def record(self, trace: Trace) -> None:
        """Событие → очередь прогона; нет привязки — событие без адресата."""
        with self._lock:
            target = self._queue
        if target is None:
            return
        try:
            target.put(trace)
        except Exception:  # best-effort: приёмник не рвёт прогон
            return
