"""Чистые функции рендера контракта ответа для страницы агента (S52/feat-029).

Почему отдельно от `frontend.py`: DOM NiceGUI через `TestClient` не проверить
(canon-check S52, note). Всё, что решает «какой текст показать», живёт здесь
чистыми функциями и тестируется напрямую; NiceGUI-слой только раскладывает
результат по элементам. JS — только транспорт SSE (`fetch` + ReadStream), в нём
нет рендера данных контракта.

XSS: функции возвращают ПЛОСКИЙ ТЕКСТ. Выводить его можно только текстовыми
свойствами NiceGUI (`ui.label`, `ui.expansion`), не HTML/Markdown — тест
`test_frontend.py` статически запрещает `ui.html`/`ui.markdown`/`innerHTML`
для полей контракта.

Формулировки (S9/security §3, canon-check R4): тексты исходов — из контракта
(`answer.text`, его формирует interpret_result), фолбэки — фиксированные
бизнес-фразы без имён таблиц и без подтверждения существования чужих данных.
Новых формулировок страница не сочиняет.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from text_to_sql_agent.composition.answer_contract import API_FAIL_CLASS

# Узлы FSM (state-agent.md, «Содержательные узлы») → бизнес-этап для строки
# прогресса. Неизвестный узел показываем как есть: выдумывать текст нельзя.
STAGE_LABELS: dict[str, str] = {
    "resolve_access": "Проверка прав",
    "clarify": "Уточнение вопроса",
    "plan_joins": "Планирование связей",
    "build_skeleton": "Сборка каркаса запроса",
    "plan_query": "Планирование запроса",
    "generate_sql": "Генерация SQL",
    "generate_step_sql": "Генерация SQL шага",
    "validate_sql": "Проверка SQL",
    "check_cost": "Оценка стоимости",
    "execute_sql": "Выполнение запроса",
    "merge_results": "Объединение результатов",
    "compact_result": "Сжатие результата",
    "diagnose_error": "Диагностика ошибки",
    "interpret_result": "Формулировка ответа",
    "degrade": "Подготовка отказа",
}

# Порядок содержательных узлов FSM (state-agent.md v1.9, 15 узлов) — ось дерева
# этапов: статическая карта механизма, а не пройденный маршрут. Ветки стоят рядом
# с точкой появления: clarify — эскалация после проверки прав (plan_joins →
# clarify), generate_step_sql — шаговый цикл после одиночной генерации,
# diagnose_error — петля ретрая, degrade — запасной выход.
STAGE_ORDER: tuple[str, ...] = (
    "resolve_access",
    "clarify",
    "plan_joins",
    "build_skeleton",
    "plan_query",
    "generate_sql",
    "generate_step_sql",
    "validate_sql",
    "check_cost",
    "execute_sql",
    "merge_results",
    "compact_result",
    "diagnose_error",
    "interpret_result",
    "degrade",
)

# Состояния строки дерева → CSS-класс `state-<значение>` (frontend.py).
STAGE_IDLE = "idle"
STAGE_ACTIVE = "active"
STAGE_DONE = "done"
STAGE_FAIL = "fail"
STAGE_RETRY = "retry"
STAGE_ESCALATED = "escalated"

# Выделенные маршруты канона (state-agent.md v1.9): дуга ретрая «диагностика →
# повторная генерация» и эскалация уточнения. Подписи — фиксированные, не данные.
RETRY_SOURCE = "diagnose_error"
RETRY_TARGET = "generate_sql"
RETRY_ARC_LABEL = "повтор после ошибки"
ESCALATION_NODE = "clarify"
ESCALATION_LABEL = "уточнение у пользователя"

# Терминальные исходы, которые считаются провалом прогона (строка узла — `fail`).
# degrade/short_circuit/overflow и т.п. — легальные бизнес-исходы, не провал.
FAILED_OUTCOMES: frozenset[str] = frozenset({"fail", "rejected", "budget_stop", "clarification"})

# Фолбэки терминальных исходов (state-agent.md v1.9): показываются, только если
# в контракте нет `answer.text`. Бизнес-язык, без имён таблиц (S9).
OUTCOME_FALLBACKS: dict[str, str] = {
    "done": "ответ не сформирован — повторите запрос",
    "degrade": "доступ к запрошенным данным ограничен — уточните формулировку",
    "short_circuit": "данных по запросу нет",
    "overflow": "запрос слишком тяжёлый — уточните период или фильтры",
    "degraded_out": "запрос слишком тяжёлый — сузьте формулировку",
    "fail": "прогон прерван — повторите запрос позже",
    "rejected": "доступ к данным недоступен",
    "budget_stop": "прогон остановлен по лимиту стоимости — результат неполный",
    "clarification": "сессия уточнения истекла — задайте вопрос заново",
}

# Флаги контракта (AnswerPayload) → подпись на странице.
FLAG_LABELS: tuple[tuple[str, str], ...] = (
    ("truncated", "результат усечён"),
    ("approximate", "приближённые данные"),
    ("incomplete", "результат неполный"),
)

_BLOCK_SQL = "sql"
_BLOCK_ASSUMPTIONS = "assumptions"
_BLOCK_USAGE_NOTES = "usage_notes"


@dataclass(frozen=True, slots=True)
class Block:
    """Разворачиваемый блок результата: только текст, без разметки."""

    kind: str
    title: str
    text: str


def stage_text(node: str) -> str:
    """Событие `status` → бизнес-этап; неизвестный узел — как есть."""
    return STAGE_LABELS.get(node, node)


@dataclass(frozen=True, slots=True)
class StageRow:
    """Строка дерева этапов: узел, подпись и состояние (без DOM)."""

    node: str
    label: str
    state: str


def stage_rows(
    visits: Sequence[str],
    *,
    active: str | None = None,
    failed: str | None = None,
    escalated: str | None = None,
) -> list[StageRow]:
    """Собрать строки дерева по статической карте FSM и истории визитов.

    `visits` — содержательные узлы в порядке входа (`graph.node`); `active` —
    текущий узел; `failed` — узел с подтверждённым отказом; `escalated` — узел,
    остановленный паузой (`exit_kind=paused`, clarify). Clarify исполняется
    классификатором в каждом прогоне, поэтому «эскалация» — только факт паузы,
    а не любой визит; его повторный визит после резюма — механика interrupt,
    а не retry. Повторный визит прочих узлов — `retry`; неизвестный узел
    показывается как есть и встаёт после карты — место и подпись не выдумываются.
    """
    counts = Counter(visits)
    known = set(STAGE_ORDER)
    order = list(STAGE_ORDER)
    order.extend(node for node in dict.fromkeys(visits) if node not in known)
    rows: list[StageRow] = []
    for node in order:
        count = counts.get(node, 0)
        retryable = node != ESCALATION_NODE
        if node == failed:
            state = STAGE_FAIL
        elif node == escalated:
            state = STAGE_ESCALATED
        elif node == active:
            state = STAGE_RETRY if retryable and count > 1 else STAGE_ACTIVE
        elif retryable and count > 1:
            state = STAGE_RETRY
        elif count:
            state = STAGE_DONE
        else:
            state = STAGE_IDLE
        rows.append(StageRow(node=node, label=stage_text(node), state=state))
    return rows


def duration_text(seconds: float | None) -> str:
    """Тайминг строки дерева: None — узел не исполнялся или ещё идёт."""
    if seconds is None:
        return "—"
    return f"{seconds:.1f} с"


# Классы ошибок контракта, чьё `message` — фиксированный пользовательский текст
# (`build_fail_contract` границы API). Сообщения прочих классов — технические
# (напр. «шлюз LLM недоступен: SDK-ошибка...»), в браузер не идут (I-new ревью);
# корень — продюсеры `error.message` (BL-074). Литерал класса не дублируем:
# источник — `composition.answer_contract.API_FAIL_CLASS`.
USER_SAFE_ERROR_CLASSES = frozenset({API_FAIL_CLASS})


def outcome_text(
    outcome: str | None,
    answer: dict[str, Any] | None,
    error: dict[str, Any] | None = None,
) -> str | None:
    """Текст исхода: `answer.text` → безопасный `error.message` → фолбэк.

    `answer.text` — бизнес-текст от `interpret_result`/degrade. `error.message`
    берётся только для исхода `fail` и класса из `USER_SAFE_ERROR_CLASSES`:
    остальные сообщения — техническая диагностика для оператора (openapi:
    «без деталей инфраструктуры»), пользователю — фиксированный фолбэк.
    """
    text = (answer or {}).get("text")
    if isinstance(text, str) and text.strip():
        return text
    if outcome == "fail" and (error or {}).get("class") in USER_SAFE_ERROR_CLASSES:
        message = error.get("message")  # type: ignore[union-attr]
        if isinstance(message, str) and message.strip():
            return message
    if outcome is None:
        return OUTCOME_FALLBACKS["fail"]
    return OUTCOME_FALLBACKS.get(outcome, OUTCOME_FALLBACKS["fail"])


def answer_blocks(answer: dict[str, Any] | None) -> list[Block]:
    """Разворачиваемые блоки: SQL, допущения, пояснения рёбер — непустые."""
    if not answer:
        return []
    blocks: list[Block] = []
    sql = answer.get("sql")
    if isinstance(sql, str) and sql.strip():
        blocks.append(Block(kind=_BLOCK_SQL, title="SQL", text=sql))
    assumptions = _texts(answer.get("assumptions"))
    if assumptions:
        blocks.append(
            Block(kind=_BLOCK_ASSUMPTIONS, title="Допущения", text="\n".join(assumptions))
        )
    usage_notes = _texts(answer.get("usage_notes"))
    if usage_notes:
        blocks.append(
            Block(kind=_BLOCK_USAGE_NOTES, title="Смысл связей", text="\n".join(usage_notes))
        )
    return blocks


def flags_text(answer: dict[str, Any] | None) -> str | None:
    """Подписи флагов неполноты/приближённости — одной строкой."""
    if not answer:
        return None
    labels = [label for key, label in FLAG_LABELS if answer.get(key)]
    return ", ".join(labels) if labels else None


def cost_text(answer: dict[str, Any] | None) -> str | None:
    """Стоимость прогона в рублях (контракт `cost_rub`, может быть None)."""
    if not answer:
        return None
    cost = answer.get("cost_rub")
    if cost is None:
        return None
    return f"Стоимость: {float(cost):.4f} ₽"


def _texts(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    return [str(value) for value in values if str(value).strip()]
