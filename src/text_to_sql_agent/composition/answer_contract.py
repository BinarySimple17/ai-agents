"""Единый контракт ответа FSM — общий для CLI и HTTP-входа (S50/feat-027).

BL-063: сериализация контракта живёт в одном месте — копия в `apps/cli.py`
разъехалась бы с API. CLI печатает человеческие строки по этому объекту,
`agent-api` отдаёт его как JSON события `result`
(`docs/api/agent-api-v1.openapi.yaml`, схема `ResultEvent`).

Формирует только разрешённые контрактом поля: внутренние ключи state
(`error["detail"]`, `error["probe"]`, `compact` и т.п.) наружу не идут —
двухканальность S9.
"""

from typing import Any

from text_to_sql_agent.application.ports.tracer import (
    EVENT_API_BOUNDARY_FAIL,
    EVENT_GRAPH_NODE,
    EVENT_GUARDRAIL_BLOCK,
    EVENT_RATE_LIMITED,
    EVENT_SESSION_OWNER_REJECTED,
)
from text_to_sql_agent.application.use_cases.answer_question import FSMResult

# Ре-экспорт имён событий для apps (граница apps → composition; сами константы
# живут в порту Tracer — единый источник эмиттера/рендерера/SSE).
GRAPH_NODE_EVENT = EVENT_GRAPH_NODE
SESSION_OWNER_REJECTED_EVENT = EVENT_SESSION_OWNER_REJECTED
API_BOUNDARY_FAIL_EVENT = EVENT_API_BOUNDARY_FAIL
GUARDRAIL_BLOCK_EVENT = EVENT_GUARDRAIL_BLOCK
RATE_LIMITED_EVENT = EVENT_RATE_LIMITED

# Фиксированный пользовательский текст catch-all (S9: без сырых исключений и
# деталей инфраструктуры; технический класс — отдельным полем error.class)
API_FAIL_MESSAGE = "прогон прерван на границе API — повторите запрос позже"
API_FAIL_CLASS = "api_boundary_error"
# Служебный error-кадр SSE, когда контракт result собрать нельзя (BL-072.5):
# единый источник с примером `ErrorEvent` в openapi (code/message).
API_BOUNDARY_ERROR_CODE = "internal_error"
API_BOUNDARY_ERROR_MESSAGE = "прогон прерван на границе API"


def build_answer_contract(result: FSMResult) -> dict[str, Any]:
    """Терминальный FSMResult → объект контракта `result` (без поля `type`)."""
    answer = result.answer
    return {
        "outcome": str(result.outcome) if result.outcome is not None else None,
        "thread_id": result.thread_id,
        "trace_id": result.state.get("trace_id"),
        "route": result.visited_nodes,
        "answer": _answer_payload(answer) if answer is not None else None,
        "error": _error_payload(result.state.get("error")),
    }


def build_fail_contract(
    *,
    thread_id: str,
    trace_id: str | None = None,
    error_class: str = API_FAIL_CLASS,
    message: str = API_FAIL_MESSAGE,
) -> dict[str, Any]:
    """Catch-all границы API: контракт честного `fail` (BL-047)."""
    return {
        "outcome": "fail",
        "thread_id": thread_id,
        "trace_id": trace_id,
        "route": [],
        "answer": None,
        "error": {"class": error_class, "message": message},
    }


def note_text(note: Any) -> str:
    """Человекочитаемый текст допущения/пояснения для рендера (BL-109).

    Целевой ``final_answer["assumptions"]`` — типизированные объекты
    ``{"source", "text"}``; JSON-контракт хранит их без изменений, а
    человекочитаемые слои (CLI, frontend) печатают ``text``. Обычные строки
    (``usage_notes``, legacy-элементы) проходят как есть; dict без строкового
    ``text`` не выводится как dict-repr (пустая строка — вызывающий слой
    отфильтрует).
    """
    if isinstance(note, dict):
        text = note.get("text")
        return text if isinstance(text, str) else ""
    return str(note)


def render_answer_lines(answer: dict[str, Any] | None) -> list[str]:
    """Человекочитаемые строки ответа для CLI — тот же контракт, без копирования.

    Порядок и формат сохранены как у прежнего `_print_final_answer` (stdout-пин
    CLI, BL-063): текст → SQL → допущения → флаги → стоимость.
    """
    if not answer:
        return []
    lines: list[str] = []
    text = answer.get("text")
    if text:
        lines.append("Ответ: " + str(text))
    sql = answer.get("sql")
    if sql:
        lines.append("SQL: " + str(sql))
    notes = [*(answer.get("assumptions") or []), *(answer.get("usage_notes") or [])]
    for note in notes:
        note_value = note_text(note)
        if note_value.strip():
            lines.append("Допущение: " + note_value)
    flags = [
        label
        for label, value in (
            ("усечение", answer.get("truncated")),
            ("approximate", answer.get("approximate")),
            ("неполный", answer.get("incomplete")),
        )
        if value
    ]
    if flags:
        lines.append("Флаги: " + ", ".join(flags))
    cost = answer.get("cost_rub")
    if cost is not None:
        lines.append("Стоимость: " + format(float(cost), ".4f") + " руб.")
    return lines


def _answer_payload(answer: dict[str, Any]) -> dict[str, Any]:
    cost = answer.get("cost_rub")
    return {
        "text": answer.get("text"),
        "sql": answer.get("sql"),
        "assumptions": list(answer.get("assumptions") or []),
        "usage_notes": list(answer.get("usage_notes") or []),
        "row_count": int(answer.get("row_count") or 0),
        "truncated": bool(answer.get("truncated")),
        "approximate": bool(answer.get("approximate")),
        "incomplete": bool(answer.get("incomplete")),
        "cost_rub": float(cost) if cost is not None else None,
        "cause": answer.get("cause"),
        "has_variant": answer.get("has_variant"),
    }


def _error_payload(error: Any) -> dict[str, Any] | None:
    if not isinstance(error, dict):
        return None
    message = error.get("message")
    if message is None:
        return None
    return {
        "class": str(error.get("class") or "unknown"),
        "message": str(message),
    }
