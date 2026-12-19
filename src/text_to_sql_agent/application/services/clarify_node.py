"""Узел clarify для FSM (feat-008, S08) — glue сервис ↔ state (прецедент формы:
resolve_access_node S05, execute_sql_node S13).

Два визита одного узла (само-ребро clarify → clarify — routing, ruling R1/R2
ARCH-GATE S08):

- **visit 1 (классификация, LLM):** сервис возвращает вердикт — unambiguous →
  допущения в state, дальше plan_joins; ambiguous/insufficient_data →
  ``clarify_question`` в state (-routing по само-ребру возвращается в узел) и
  interrupt; fail → флаг БЕЗ вопроса → терминал clarification (честный отказ,
  S00-8).
- **visit 2 (interrupt-ветка, БЕЗ LLM — ruling R6):** вопрос уже в state →
  ``gate.ask`` (InterruptGate: interrupt + checkpointer, resume тем же thread)
  → ответ пользователя становится допущением ``{source: "user_answer"}`` и
  входит в ``rewritten_question`` для планера (D-051) → вопрос и флаг чистятся
  → план_joins. Пустой/whitespace-ответ — fail-closed отказ (терминал
  clarification), не молчаливое продолжение. Потолок раундов (D-049): гвард
  на входе ветки до ``gate.ask`` — при исчерпании 2 раундов вопрос не задаётся,
  узел возвращает флаг без вопроса → терминал clarification.

Каждый вход в классификацию учитывает фактический расход LLM в
``budget_used.llm_calls`` (гвард капов — routing.llm_guard); ₽-аккумулятор —
резидент адаптера, в state — BudgetGuard (S15, как в каркасе S04). Событие
фактической паузы (``clarify.interrupt``) — зона раннера: resume-визит
ре-исполняет узел с начала (механика interrupt), узел не отличает паузу от
продолжения и не пишет его.
"""

from typing import Any
from uuid import uuid4

from text_to_sql_agent.application.ports.budget_guard import BudgetGuard
from text_to_sql_agent.application.ports.interrupt_gate import InterruptGate
from text_to_sql_agent.application.ports.tracer import (
    EVENT_CLARIFY_UNAVAILABLE,
    EVENT_CLARIFY_VERDICT,
    Tracer,
)
from text_to_sql_agent.application.services.clarify_contract import (
    CLARIFICATION_NEEDED_FLAG,
    CLARIFY_EMPTY_ANSWER_CLASS,
    CLARIFY_EMPTY_QUESTION_CLASS,
    CLARIFY_ROUNDS_EXHAUSTED_CLASS,
    MAX_CLARIFY_ROUNDS,
)
from text_to_sql_agent.application.services.clarify_contract import (
    CLARIFY_EMPTY_ANSWER_MESSAGE as _EMPTY_ANSWER_MESSAGE,
)
from text_to_sql_agent.application.services.clarify_contract import (
    CLARIFY_EMPTY_QUESTION_MESSAGE as _EMPTY_QUESTION_MESSAGE,
)
from text_to_sql_agent.application.services.clarify_contract import (
    CLARIFY_ROUNDS_EXHAUSTED_MESSAGE as _CLARIFY_ROUNDS_EXHAUSTED_MESSAGE,
)
from text_to_sql_agent.application.services.clarify_service import (
    ClarifyOutcome,
    ClarifyService,
)
from text_to_sql_agent.application.services.m1_policy import attempts_within_cap
from text_to_sql_agent.application.services.s9_messages import BUDGET_STOP_MESSAGE
from text_to_sql_agent.domain.entities import Assumption, RunContext, Trace

# application не импортирует orchestration — имя флага дублируется из
# routing.FLAG_CLARIFICATION_NEEDED; совпадение строк гвардит тест
# (прецедент IDENTITY_FAILED_FLAG / FLAG_IDENTITY_FAILED S05).
# S11009: константа вынесена в clarify_contract (единый источник двух контуров).

# BL-082 (ruling R1 S63): ₽-кап сработал внутри узла — флаг ведёт в
# terminal_budget_stop (одна ветка make_guarded_route). Дублирует
# routing.FLAG_BUDGET_EXCEEDED, совпадение строк гвардит тест.
BUDGET_EXCEEDED_FLAG = "budget_exceeded"

# Фиксированные сообщения отказов (S9-политика: пользовательский текст без
# деталей инфраструктуры — host/роль БД/имена моделей; ревью S05 Important-1)
_CLARIFY_UNAVAILABLE_MESSAGE = (
    "не удалось оценить однозначность вопроса — переформулируйте его подробнее"
)
_IDENTITY_MISSING_MESSAGE = "идентификация не пройдена — запрос отклонён (fail-closed)"

# Единый контракт D-049/S11009 — реэкспорт для V5-потребителей и тестов
# (`MAX_CLARIFY_ROUNDS`, `CLARIFY_ROUNDS_EXHAUSTED_CLASS` — из clarify_contract).
__all__ = [
    "BUDGET_EXCEEDED_FLAG",
    "CLARIFICATION_NEEDED_FLAG",
    "CLARIFY_ROUNDS_EXHAUSTED_CLASS",
    "MAX_CLARIFY_ROUNDS",
    "make_clarify_node",
]

State = dict[str, Any]


def make_clarify_node(
    service: ClarifyService,
    gate: InterruptGate,
    *,
    budget_guard: BudgetGuard | None = None,
    tracer: Tracer | None = None,
    llm_cap: int | None = None,
) -> Any:
    """Фабрика узла clarify: сервис + InterruptGate (+ ₽-снапшот, трейс).

    ``budget_guard`` (BL-082/R6 S15) — read-side снапшот расхода ₽: узел пишет
    ``budget_used.rub`` фактом адаптера, чтобы llm_guard следующего узла видел
    кап; бюджетный отказ сервиса → флаг budget_exceeded → terminal_budget_stop.

    ``llm_cap`` — глобальный кап LLM-вызовов прогона (D-053): классификатор
    получает лимит вызовов визита = остаток капа. None — кап не подключён
    (прямые вызовы узла в юнит-тестах) → M1-лимит.
    """

    def node(state: State) -> dict[str, Any]:
        flags = dict(state.get("route_flags") or {})
        user_id = (state.get("user_id") or "").strip()
        pending_question = state.get("clarify_question")

        # --- interrupt-ветка (visit 2/resume): вопрос ждёт ответа — без LLM ---
        # Событие паузы (clarify.interrupt) пишет раннер: resume-визит
        # ре-исполняет узел с начала и не отличает паузу от продолжения
        if pending_question:
            rounds = state.get("clarify_rounds") or 0
            if rounds >= MAX_CLARIFY_ROUNDS:
                # Потолок раундов (D-049): очередной вопрос не задаётся —
                # честный терминал clarification. Гвард до gate.ask и до
                # инкремента: ответ на уже заданный вопрос сюда не попадает.
                return {
                    "clarify_question": None,
                    "route_flags": {**flags, CLARIFICATION_NEEDED_FLAG: True},
                    "error": {
                        "class": CLARIFY_ROUNDS_EXHAUSTED_CLASS,
                        "message": _CLARIFY_ROUNDS_EXHAUSTED_MESSAGE,
                    },
                }
            answer = gate.ask(pending_question).strip()
            if not answer:
                # fail-closed (S00-8): пустой ответ — честный отказ, не продолжение
                return {
                    "clarify_question": None,
                    "route_flags": {**flags, CLARIFICATION_NEEDED_FLAG: True},
                    "error": {
                        "class": CLARIFY_EMPTY_ANSWER_CLASS,
                        "message": _EMPTY_ANSWER_MESSAGE,
                    },
                }
            assumptions = [
                *(state.get("assumptions") or []),
                Assumption(source="user_answer", text=answer),
            ]
            # Ответ пользователя входит в вопрос планера (D-051): накопление по
            # раундам, детерминированно, только внутри этого прогона; исходный
            # question остаётся для generate_sql/interpret_result.
            base = (state.get("rewritten_question") or state.get("question") or "").strip()
            return {
                "assumptions": assumptions,
                "clarify_question": None,
                "clarify_rounds": rounds + 1,
                "rewritten_question": f"{base}; уточнение: {answer}",
                "route_flags": {**flags, CLARIFICATION_NEEDED_FLAG: False},
                "error": None,
            }

        # --- visit 1: классификация (LLM) ---
        if not user_id:
            # Defense-in-depth: до clarify граф проходит resolve_access (reject
            # пустой identity) — пустой user_id здесь означает подмену каркаса;
            # fail-closed, не RunContext-ValueError наружу графа
            return {
                "clarify_question": None,
                "route_flags": {**flags, CLARIFICATION_NEEDED_FLAG: True},
                "error": {"class": "identity_missing", "message": _IDENTITY_MISSING_MESSAGE},
            }
        question = (state.get("question") or "").strip()
        if not question:
            # Ревью S08 Minor-6b: пустой вопрос дошёл бы до VectorStore.search
            # (ValueError "query пуст" наружу графа) — fail-closed до ног
            return {
                "clarify_question": None,
                "route_flags": {**flags, CLARIFICATION_NEEDED_FLAG: True},
                "error": {
                    "class": CLARIFY_EMPTY_QUESTION_CLASS,
                    "message": _EMPTY_QUESTION_MESSAGE,
                },
            }
        ctx = RunContext(
            # trace_id ставит раннер (uuid прогона, корреляция ADR-010); fallback —
            # прямые вызовы узла в юнит-тестах мимо раннера
            trace_id=state.get("trace_id") or uuid4().hex,
            user_id=user_id,
        )
        # D-053: лимит вызовов визита — остаток глобального капа (тот же шов,
        # что у generate/interpret, D-050); гвард на ребре проверяет только вход.
        used_calls = (state.get("budget_used") or {}).get("llm_calls") or 0
        result = service.clarify(
            question,
            ctx=ctx,
            permissions=state.get("permissions") or {},
            max_llm_calls=attempts_within_cap(llm_cap, used_calls),
        )
        if tracer is not None:
            tracer.record(
                Trace(
                    event=EVENT_CLARIFY_VERDICT,
                    payload={
                        "user_id": user_id,
                        "outcome": result.outcome.value,
                        "assumptions": len(result.assumptions),
                    },
                )
            )
        budget = dict(state.get("budget_used") or {})
        budget["llm_calls"] = (budget.get("llm_calls") or 0) + result.llm_calls
        if budget_guard is not None:
            # R6 S15: ₽ — снапшот фактического расхода (не пересчёт матрицей)
            budget["rub"] = budget_guard.spent_rub()

        if result.outcome == ClarifyOutcome.BUDGET_STOP:
            # BL-082: кап сработал внутри узла — честный бюджетный терминал,
            # не «переформулируйте» (fail) и не clarification
            return {
                "clarify_question": None,
                "route_flags": {
                    **flags,
                    CLARIFICATION_NEEDED_FLAG: False,
                    BUDGET_EXCEEDED_FLAG: True,
                },
                "error": {"class": "budget_stop", "message": BUDGET_STOP_MESSAGE},
                "budget_used": budget,
            }

        if result.outcome == ClarifyOutcome.UNAMBIGUOUS:
            return {
                # rewritten_question не сбрасывается: ответ прошлого раунда
                # остаётся базой для планера (D-051); на первом визите поле None
                "assumptions": [*(state.get("assumptions") or []), *result.assumptions],
                "route_flags": {**flags, CLARIFICATION_NEEDED_FLAG: False},
                "error": None,
                "budget_used": budget,
            }
        if result.outcome == ClarifyOutcome.CLARIFY:
            return {
                "assumptions": [*(state.get("assumptions") or []), *result.assumptions],
                "clarify_question": result.question,
                "route_flags": {**flags, CLARIFICATION_NEEDED_FLAG: True},
                "error": None,
                "budget_used": budget,
            }
        # FAIL: деталь сбоя (LLM/retrieval, текст ошибки сервиса) — оператору в
        # трейс; пользователь — фиксированный текст (S9-политика)
        if tracer is not None and result.error:
            tracer.record(
                Trace(
                    event=EVENT_CLARIFY_UNAVAILABLE,
                    payload={"user_id": user_id, "detail": result.error},
                )
            )
        return {
            "clarify_question": None,
            "route_flags": {**flags, CLARIFICATION_NEEDED_FLAG: True},
            "error": {"class": "clarify_unavailable", "message": _CLARIFY_UNAVAILABLE_MESSAGE},
            "budget_used": budget,
        }

    return node
