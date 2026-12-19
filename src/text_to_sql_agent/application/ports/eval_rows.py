"""Eval-only порт захвата строк фактического исполнения агента (S11011, D-072 R1–R3).

Сырые строки результата намеренно не хранятся в state/чекпоинте/трассе/SSE
(D-070: `SolveExecution.compact` без `sample`), а детерминированному
верификатору eval-сета нужны фактические строки исполнения агента для
сравнения с gold SQL. Порт описывает только eval-контур: декоратор
`SQLExecutor` копит результаты в памяти процесса, вооружённый лишь вокруг
`run/resume` конкретного прогона (`capture`), отдаёт одноразово запись по
ключу `(trace_id, sql)` (`take`) и очищается после прогона (`clear`).

Строки не попадают в `repr` DTO (`field(repr=False)`) и не сериализуются —
наружу отчёта/логов они не выходят. Gold SQL исполняется верификатором вне
окна `capture`, поэтому в захват не попадает; SQL агента не переисполняется.

Адаптер — `infrastructure/observability/recording_executor.py`; сборка —
`composition/runtime.py::build_eval_process`; ссылку держит `EvalEnvironment`.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class CapturedRows:
    """Фактические строки исполнения агента (eval-only, только в памяти)."""

    rows: tuple[dict[str, Any], ...] = field(repr=False)
    row_count: int = 0
    truncated: bool = False


@runtime_checkable
class EvalRowRecorder(Protocol):
    """Одноразовый eval-only захват результатов `SQLExecutor` по прогону."""

    def capture(self, trace_id: str | None = None) -> AbstractContextManager[None]:
        """Вооружить захват на время прогона; `trace_id=None` — любой прогон."""
        ...

    def take(self, trace_id: str | None, sql: str) -> CapturedRows | None:
        """Забрать последний захват по ключу `(trace_id, sql)`; запись одноразовая."""
        ...

    def clear(self) -> None:
        """Освободить все захваченные строки (после прогона/ошибки)."""
        ...
