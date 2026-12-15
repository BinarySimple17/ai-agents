"""Узел plan_joins для FSM (feat-009 сервис → подключение S10) — glue сервис ↔ state
(прецедент формы: clarify_node S08, build_skeleton_node S10).

S09 построила PlanJoinsService (retrieval + граф + ранжирование + валидация), но
к FSM не подключала — подключение вехи V4 (S10, Task 4). Исходы сервиса → кодовые
флаги/поля state (маршрут читает routing — модель имя узла не возвращает):

- PLAN → ``join_plan`` (model_dump — dict-state) + чистые флаги зоны → build_skeleton;
- PLAN, повторяющий rel_id-набор НЕПОСРЕДСТВЕННО провалившегося плана (S34) →
  FLAG_PLAN_JOINS_REPEAT → degrade (тот же план не станет лучше — честный отказ;
  история наборов не хранится, полный ограничитель цикла — fuse ≤ 3 + кап LLM);
- CLARIFY → ``clarify_question`` + FLAG_PLAN_JOINS_CLARIFY (одноразовый переход →
  само-ребро clarify → interrupt; правило S08-карты владения: планер обязан писать
  вопрос ВМЕСТЕ с флагом, иначе clarify выполнит повторную классификацию);
- NO_PATH → FLAG_PLAN_JOINS_NO_PATH → узел degrade (behavior feat-009: «нет
  активного пути» + заявка; отказ формулирует S15; ruling R2 ARCH-GATE S10);
- FAIL → FLAG_PLAN_JOINS_EXHAUSTED → terminal_fail (honest refusal; reuse
  флага исчерпания — routing.py: «флаг exhausted — решение узла»; error в state
  фиксирует сбой — карта владения «узлы, поймавшие сбой»).

Каждый вход учитывает фактический расход LLM в budget_used.llm_calls (прецедент
clarify_node); событие вердикта — узел, деталь сбоя — оператору в трейс (S9),
пользователю — фиксированный текст.
"""

from typing import Any
from uuid import uuid4

from text_to_sql_agent.application.ports.budget_guard import BudgetGuard
from text_to_sql_agent.application.ports.tracer import (
    EVENT_PLAN_JOINS_UNAVAILABLE,
    EVENT_PLAN_JOINS_VERDICT,
    PAYLOAD_CANDIDATE_TABLES,
    Tracer,
)
from text_to_sql_agent.application.services.m1_policy import attempts_within_cap
from text_to_sql_agent.application.services.plan_joins_service import (
    PlanJoinsService,
    PlanOutcome,
)
from text_to_sql_agent.application.services.s9_messages import BUDGET_STOP_MESSAGE
from text_to_sql_agent.domain.entities import RunContext, Trace
from text_to_sql_agent.domain.join_plan import plan_rel_ids

# application не импортирует orchestration — имена флагов дублируются из
# routing.FLAG_*; совпадение строк гвардят тесты (прецедент S05/S08)
PLAN_JOINS_INVALID_FLAG = "plan_joins_invalid"
PLAN_JOINS_EXHAUSTED_FLAG = "plan_joins_exhausted"
PLAN_JOINS_NO_PATH_FLAG = "plan_joins_no_path"
PLAN_JOINS_CLARIFY_FLAG = "plan_joins_clarify"
PLAN_JOINS_REPEAT_FLAG = "plan_joins_repeat"  # S34: повтор провалившегося плана
# BL-082 (ruling R1 S63): ₽-кап сработал внутри узла — флаг ведёт в
# terminal_budget_stop (одна ветка make_guarded_route); дублирует
# routing.FLAG_BUDGET_EXCEEDED, совпадение строк гвардит тест.
BUDGET_EXCEEDED_FLAG = "budget_exceeded"
T1_DECOMPOSE_FLAG = "t1_decompose"
# Гейт ребра перепланирования (S34) пишет цель в route_flags (S00 стык 2);
# TRANSITION-флаг retry_plan_joins на ре-входе узла погашен биндером
RETRY_TARGET_FLAG = "retry_target"
RETRY_TARGET_PLAN_JOINS = "plan_joins"

# Фиксированные сообщения отказов (S9-политика: без деталей инфраструктуры —
# host/роль БД/имена моделей; деталь сбоя сервиса — в трейс)
_PLAN_UNAVAILABLE_MESSAGE = (
    "не удалось определить связанные данные для вопроса — попробуйте переформулировать его"
)
_IDENTITY_MISSING_MESSAGE = "идентификация не пройдена — запрос отклонён (fail-closed)"
_EMPTY_QUESTION_MESSAGE = "вопрос пуст — сформулируйте его подробнее"
# Повтор провалившегося плана (S34): пользовательский текст — шаблон деградации
# («план исчерпан»), деталь — оператору в трейс (S9). Текст идёт в error-канал
# state и достигает result.error.message (answer_contract); канонический
# user-facing шаблон — domain.degradation._PLAN_EXHAUSTED_TEMPLATE; свести канал
# и поле — BL-074 (осознанно отложен). BL-066.3 — дубль зафиксирован маркером.
_PLAN_REPEAT_MESSAGE = "не удалось построить корректный запрос к данным — переформулируйте вопрос"

State = dict[str, Any]

# Флаги зоны plan_joins: вердикт узла — ровно один из них (t1 — порог кода feat-017)
_ZONE_FLAGS: dict[str, bool] = {
    PLAN_JOINS_INVALID_FLAG: False,
    PLAN_JOINS_EXHAUSTED_FLAG: False,
    PLAN_JOINS_NO_PATH_FLAG: False,
    PLAN_JOINS_CLARIFY_FLAG: False,
    PLAN_JOINS_REPEAT_FLAG: False,
    T1_DECOMPOSE_FLAG: False,
}


def _retry_context(state: State) -> dict[str, Any] | None:
    """Контекст перепланирования (S34 Task 3): провалившийся план + подсказка.

    Повторный вход планёра распознаётся по цели гейта ребра перепланирования
    (retry_target = plan_joins); join_plan в state ещё старый (узел его
    перезапишет только с новым PLAN-вердиктом) — он и есть провалившийся.
    """
    if (state.get("route_flags") or {}).get(RETRY_TARGET_FLAG) != RETRY_TARGET_PLAN_JOINS:
        return None
    raw_plan = state.get("join_plan")
    if not isinstance(raw_plan, dict):
        return None
    diagnosis = state.get("diagnosis")
    hint = diagnosis.get("hint") if isinstance(diagnosis, dict) else None
    return {"failed_plan": raw_plan, "hint": str(hint) if hint else None}


def make_plan_joins_node(
    service: PlanJoinsService,
    *,
    budget_guard: BudgetGuard | None = None,
    tracer: Tracer | None = None,
    llm_cap: int | None = None,
) -> Any:
    """Фабрика узла plan_joins: сервис S09 + ₽-снапшот (BL-082) + трейс.

    ``budget_guard`` (R6 S15) — read-side снапшот: узел пишет
    ``budget_used.rub`` фактом адаптера; бюджетный отказ сервиса →
    флаг budget_exceeded → terminal_budget_stop (ruling R1 S63).

    ``llm_cap`` — глобальный кап LLM-вызовов прогона (D-053): ранжирование
    получает лимит вызовов визита = остаток капа. None — кап не подключён
    (прямые вызовы узла в юнит-тестах) → M1-лимит.
    """

    def node(state: State) -> dict[str, Any]:
        flags = dict(state.get("route_flags") or {})
        user_id = (state.get("user_id") or "").strip()

        if not user_id:
            # Defense-in-depth: до plan_joins граф проходит resolve_access (reject
            # пустой identity) — пустой user_id здесь означает подмену каркаса;
            # честный fail-closed отказ (флаг исчерпания — терминал fail)
            return _fail_verdict(flags, "identity_missing", _IDENTITY_MISSING_MESSAGE)
        # D-051: ответ на уточнение входит в вопрос планера (накопленный
        # rewritten_question); generate_sql/interpret_result остаются на исходном
        # question. Права на retrieval не меняются — их фильтрует сам сервис.
        question = (state.get("rewritten_question") or state.get("question") or "").strip()
        if not question:
            # Пустой вопрос дошёл бы до VectorStore.search (ValueError наружу
            # графа) — fail-closed до ног (прецедент clarify M-r6b)
            return _fail_verdict(flags, "plan_empty_question", _EMPTY_QUESTION_MESSAGE)

        ctx = RunContext(
            # trace_id ставит раннер (uuid прогона, корреляция ADR-010); fallback —
            # прямые вызовы узла в юнит-тестах мимо раннера
            trace_id=state.get("trace_id") or uuid4().hex,
            user_id=user_id,
        )
        # D-053: лимит вызовов визита — остаток глобального капа (шов D-050);
        # гвард на ребре проверяет только вход.
        used_calls = (state.get("budget_used") or {}).get("llm_calls") or 0
        result = service.plan(
            question,
            ctx=ctx,
            permissions=state.get("permissions") or {},
            retry_context=_retry_context(state),
            max_llm_calls=attempts_within_cap(llm_cap, used_calls),
        )
        if tracer is not None:
            tracer.record(
                Trace(
                    event=EVENT_PLAN_JOINS_VERDICT,
                    payload={
                        "user_id": user_id,
                        "outcome": result.outcome.value,
                        "graph_version": result.graph_version,
                        PAYLOAD_CANDIDATE_TABLES: result.candidate_tables,
                        "hit_edge_ids": result.hit_edge_ids,
                        # S60/Q3: покрытие якорей вопроса — диагностика выбора
                        # плана (консоль/трейс), не данные пользователю
                        "coverage_anchors": result.coverage_anchors,
                        "covered_anchors": result.covered_anchors,
                        "entity_tables": result.entity_tables,
                        "ambiguous": result.ambiguous,
                        "entity_resolution_error": result.entity_resolution_error,
                    },
                )
            )
        budget = dict(state.get("budget_used") or {})
        budget["llm_calls"] = (budget.get("llm_calls") or 0) + result.llm_calls
        if budget_guard is not None:
            # R6 S15: ₽ — снапшот фактического расхода (не пересчёт матрицей)
            budget["rub"] = budget_guard.spent_rub()

        if result.outcome == PlanOutcome.BUDGET_STOP:
            # BL-082: кап сработал внутри узла — terminal_budget_stop, не
            # terminal_fail с «переформулируйте» (исчерпан не вопрос, а ₽)
            return {
                "route_flags": {**flags, **_ZONE_FLAGS, BUDGET_EXCEEDED_FLAG: True},
                "error": {"class": "budget_stop", "message": BUDGET_STOP_MESSAGE},
                "budget_used": budget,
            }

        if result.outcome == PlanOutcome.PLAN:
            # Анти-повтор (S34 Task 3, ревью I3): тот же rel_id-набор, что у
            # НЕПОСРЕДСТВЕННО провалившегося плана, — деградация, а не повторный
            # круг; сравнение по множеству
            # rel_id, не по тексту (планёр недетерминирован)
            old_rel_ids = plan_rel_ids(state.get("join_plan"))
            new_rel_ids = (
                frozenset(edge.rel_id for edge in result.plan.edges)
                if result.plan is not None
                else frozenset()
            )
            if old_rel_ids and new_rel_ids == old_rel_ids:
                if tracer is not None:
                    tracer.record(
                        Trace(
                            event=EVENT_PLAN_JOINS_UNAVAILABLE,
                            payload={
                                "user_id": user_id,
                                "detail": (
                                    "план повторил провалившийся rel_id-набор: "
                                    f"{sorted(new_rel_ids)}"
                                ),
                            },
                        )
                    )
                return {
                    "route_flags": {**flags, **_ZONE_FLAGS, PLAN_JOINS_REPEAT_FLAG: True},
                    "error": {"class": "plan_repeat", "message": _PLAN_REPEAT_MESSAGE},
                    "budget_used": budget,
                }
            return {
                "join_plan": result.plan.model_dump() if result.plan else None,
                # ADR-006 §4.3: ревизия снапшота пинится в state прогона (аудит/
                # кэш); resolve_access писал 0-заглушку — реальный пин здесь
                "graph_version": result.graph_version,
                "route_flags": {**flags, **_ZONE_FLAGS},
                "error": None,
                "budget_used": budget,
            }
        if result.outcome == PlanOutcome.CLARIFY:
            # Правило карты владения S08: вопрос ВМЕСТЕ с флагом — иначе clarify
            # выполнит повторную классификацию (флаг — одноразовый переход)
            return {
                "clarify_question": result.clarifying_question,
                "route_flags": {**flags, **_ZONE_FLAGS, PLAN_JOINS_CLARIFY_FLAG: True},
                "error": None,
                "budget_used": budget,
            }
        if result.outcome == PlanOutcome.NO_PATH:
            # Behavior feat-009: «нет активного пути» → degrade + заявка (заявку
            # записал сервис); отказ формулирует S15, деталь — оператору (S9);
            # пользовательский текст — шаблон сервиса (код-текст о заявке, не инфраструктура)
            if tracer is not None and result.error:
                tracer.record(
                    Trace(
                        event=EVENT_PLAN_JOINS_UNAVAILABLE,
                        payload={"user_id": user_id, "detail": result.error},
                    )
                )
            message = result.clarifying_question or _PLAN_UNAVAILABLE_MESSAGE
            return {
                "route_flags": {**flags, **_ZONE_FLAGS, PLAN_JOINS_NO_PATH_FLAG: True},
                "error": {"class": "plan_no_path", "message": message},
                "budget_used": budget,
            }
        # FAIL: исчерпание ретраев / сбой инфраструктуры — честный отказ
        # (terminal_fail); деталь — оператору в трейс, не пользователю (S9);
        # пользовательский текст — шаблон отказа сервиса (FR-10 «отказ с
        # уточняющим вопросом» — код-текст, не инфраструктура)
        if tracer is not None and result.error:
            tracer.record(
                Trace(
                    event=EVENT_PLAN_JOINS_UNAVAILABLE,
                    payload={"user_id": user_id, "detail": result.error},
                )
            )
        message = result.clarifying_question or _PLAN_UNAVAILABLE_MESSAGE
        return _fail_verdict(flags, "plan_failed", message, budget)

    return node


def _fail_verdict(
    flags: dict[str, Any],
    error_class: str,
    message: str,
    budget: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Честный отказ узла: флаг исчерпания → terminal_fail (routing)."""
    update: dict[str, Any] = {
        "route_flags": {**flags, **_ZONE_FLAGS, PLAN_JOINS_EXHAUSTED_FLAG: True},
        "error": {"class": error_class, "message": message},
    }
    if budget is not None:
        update["budget_used"] = budget
    return update
