"""Узел generate_sql для FSM (feat-010, S10) — glue сервис ↔ state (прецедент формы:
clarify_node S08, plan_joins_node S10).

Сервис наполняет скелет (тул fill_skeleton — 5 полей, включая having; финальный SQL собирает код,
ruling R1 ARCH-GATE) — узел кладёт его в state.sql (карта владения: sql —
generate_sql/generate_step_sql) и гасит флаг отказа; FAIL после внутреннего M1 →
FLAG_GENERATE_SQL_FAILED → узел degrade (ruling R2: носитель отказа генератора
при исчерпании/бюджете — канон degrade; терминал fail на диаграмме исходит только
из plan_joins). FSM-ретраи через diagnose_error — S14: контекст последней ошибки
придёт из state (сервис принимает last_sql/last_error параметром — ruling R7).

Каждый вход учитывает фактический расход LLM в budget_used.llm_calls (гвард
капов — routing.llm_guard); событие вердикта — узел, деталь сбоя — оператору в
трейс (S9), пользователю — фиксированный текст.
"""

from typing import Any
from uuid import uuid4

from pydantic import ValidationError

from text_to_sql_agent.application.ports.budget_guard import BudgetGuard
from text_to_sql_agent.application.ports.tracer import (
    EVENT_AGENT_DEGRADE,
    EVENT_GENERATE_SQL_UNAVAILABLE,
    EVENT_GENERATE_SQL_VERDICT,
    Tracer,
)
from text_to_sql_agent.application.services.generate_sql_service import (
    GenerateFailKind,
    GenerateSqlOutcome,
    GenerateSqlService,
)
from text_to_sql_agent.application.services.m1_policy import attempts_within_cap
from text_to_sql_agent.domain.entities import RunContext, Trace
from text_to_sql_agent.domain.skeleton import Skeleton

# application не импортирует orchestration — имя флага дублируется из
# routing.FLAG_*; совпадение строк гвардит тест (прецедент S05/S08)
GENERATE_SQL_FAILED_FLAG = "generate_sql_failed"
# BL-016 (ruling R3 ARCH-GATE S14): generation-fail на FSM-ретрай-визите —
# ретрай оправдан, узел ведёт ребро generate_sql → retry_generate_sql (гейт) →
# визит 3 (эскалация strong с бюджет-проверкой в сервисе). Только на
# ретрай-визите: первый визит уже потратил внутренние попытки 1→2→3 (M1)
GENERATE_SQL_RETRYABLE_FLAG = "generate_sql_retryable"
# Гейт ретрая пишет имя ретрауемого узла в route_flags (S00 стык 2 — контракт
# стыка, не orchestration-константа): чтение из state, дублирование имени —
# гвардится parity-тестом
RETRY_TARGET_FLAG = "retry_target"

# Фиксированные сообщения отказов (S9-политика: без деталей инфраструктуры)
_GENERATE_UNAVAILABLE_MESSAGE = (
    "не удалось подготовить запрос — попробуйте переформулировать вопрос или повторите позже"
)
_IDENTITY_MISSING_MESSAGE = "идентификация не пройдена — запрос отклонён (fail-closed)"
_EMPTY_QUESTION_MESSAGE = "вопрос пуст — сформулируйте его подробнее"
_EMPTY_SKELETON_MESSAGE = "структура запроса не подготовлена — повторите вопрос позже"

State = dict[str, Any]


def make_generate_sql_node(
    service: GenerateSqlService,
    *,
    budget_guard: BudgetGuard | None = None,
    tracer: Tracer | None = None,
    llm_cap: int | None = None,
) -> Any:
    """Фабрика узла generate_sql: сервис наполнения + ₽-снапшот (BL-082) + трейс.

    ``llm_cap`` — глобальный кап LLM-вызовов прогона (D-050): узел передаёт
    сервису лимит вызовов этого визита = остаток капа. None — кап не подключён
    (прямые вызовы узла в юнит-тестах) → M1-лимит.
    """

    def node(state: State) -> dict[str, Any]:
        flags = dict(state.get("route_flags") or {})
        user_id = (state.get("user_id") or "").strip()

        if not user_id:
            # Defense-in-depth: identity проверена в resolve_access — пустой
            # user_id здесь означает подмену каркаса; fail-closed (S00-8)
            return _fail(flags, "identity_missing", _IDENTITY_MISSING_MESSAGE)
        question = (state.get("question") or "").strip()
        if not question:
            # Пустой вопрос дошёл бы до VectorStore.search (ValueError наружу
            # графа) — fail-closed до ног (прецедент clarify M-r6b)
            return _fail(flags, "generate_empty_question", _EMPTY_QUESTION_MESSAGE)
        raw_skeleton = state.get("skeleton")
        if not isinstance(raw_skeleton, dict):
            # Defense-in-depth: до generate_sql граф проходит build_skeleton
            # (дефект ловит его гвард) — отсутствие скелета означает подмену
            return _fail(flags, "skeleton_missing", _EMPTY_SKELETON_MESSAGE)
        try:
            skeleton = Skeleton.model_validate(raw_skeleton)
        except ValidationError:
            # Деталь ValidationError — в трейс не идёт (defect-ветка, класс ошибки
            # достаточен для триажа); контракт state.error — {class, message}
            return _fail(flags, "skeleton_invalid", _EMPTY_SKELETON_MESSAGE)

        ctx = RunContext(
            # trace_id ставит раннер (uuid прогона, корреляция ADR-010); fallback —
            # прямые вызовы узла в юнит-тестах мимо раннера
            trace_id=state.get("trace_id") or uuid4().hex,
            user_id=user_id,
        )
        # FSM-ретрай (ревью S10 I3): контекст последней попытки — из state
        # (S00 стык 2: счётчик/цель ретрая пишет код-гейт retry_generate_sql —
        # S14 активирует рёбра diagnose_error → generate_sql; попытка 1 —
        # состояние «вне ретрая»). Сервис нумерует попытки непрерывно:
        # визит FSM-ретрая стартует с попытки 2 (та же роль + ошибка) или 3
        # (эскалация) — суммарно ≤ 3 на узел, не 3×3.
        retry_target = flags.get(RETRY_TARGET_FLAG)
        retry_count = state.get("retry_count") or 0
        on_fsm_retry = retry_target == "generate_sql"
        start_attempt = retry_count + 1 if on_fsm_retry else 1
        # Контекст ретрая — только на FSM-ретрае (ревью minor): затерявшийся
        # error другого узла не должен превращаться в «Ошибка предыдущей попытки»
        # S14 (D-016): разбор ошибки — последний SQL + внутренний факт ошибки +
        # подсказка диагностики (state.diagnosis пишет diagnose_error — S9: hint
        # внутренний). S33: факт — error["detail"] (сырой текст БД — модель
        # видит фактические имена, ловушка 2), фиксированный message —
        # пользовательский текст, модели его больше не отдаём
        last_error = None
        if on_fsm_retry:
            raw = state.get("error") or {}
            # S99041: внутренний detail (битый выход генератора) не заменяем
            # пользовательской заглушкой — иначе следующий визит не знает, что
            # именно не так с прошлой попыткой (q10 EXP6a: потерян текст
            # sqlglot-ошибки поля where).
            base_error = raw.get("detail") or raw.get("message")
            parts: list[str] = []
            if base_error:
                parts.append(str(base_error))
            validation = state.get("validation")
            if (
                raw.get("class") == "validate_hallucination"
                and isinstance(validation, dict)
                and validation.get("outcome") == "hallucination"
            ):
                issues = validation.get("issues") or []
                if issues:
                    parts.append("Нарушения валидатора: " + "; ".join(str(i) for i in issues))
            hint = (state.get("diagnosis") or {}).get("hint")
            if hint:
                parts.append(f"Подсказка регенерации: {hint}")
            last_error = "\n".join(parts) or None
        # D-050: лимит вызовов этого визита — остаток глобального капа. Гвард на
        # ребре проверяет только вход в узел, поэтому многопопыточный узел
        # ограничивает себя сам: факт прогона не превышает кап.
        # Контракт входа: llm_guard не пропускает узел при used >= cap, поэтому
        # остаток здесь >= 1; max(1, ...) сохраняет одну попытку при прямом
        # вызове мимо ребра — это нарушение контракта вызывающего, не штатный ноль.
        used_calls = (state.get("budget_used") or {}).get("llm_calls") or 0
        max_llm_calls = attempts_within_cap(llm_cap, used_calls)
        result = service.generate(
            skeleton=skeleton,
            question=question,
            ctx=ctx,
            assumptions=state.get("assumptions") or [],
            permissions=state.get("permissions") or {},
            last_sql=state.get("sql") if on_fsm_retry else None,
            last_error=last_error,
            start_attempt=start_attempt,
            max_llm_calls=max_llm_calls,
        )
        if tracer is not None:
            # Retrieval-деградации (реранк/DDL/бюджет) — до вердикта: fail-open
            # без события был бы «тихим no-op» (canon-check (D-026 доп. 6), ревью V4 I-2)
            for reason in result.degradations:
                tracer.record(
                    Trace(
                        event=EVENT_AGENT_DEGRADE,
                        payload={"user_id": user_id, "reason": reason},
                    )
                )
            tracer.record(
                Trace(
                    event=EVENT_GENERATE_SQL_VERDICT,
                    payload={
                        "user_id": user_id,
                        "outcome": result.outcome.value,
                        "llm_calls": result.llm_calls,
                        "escalated": result.escalated,
                        "degradations": len(result.degradations),
                        "tables": len(skeleton.tables),
                    },
                )
            )
        budget = dict(state.get("budget_used") or {})
        budget["llm_calls"] = (budget.get("llm_calls") or 0) + result.llm_calls
        if budget_guard is not None:
            # R6 S15/BL-082: ₽ — снапшот факта; fail генератора ведёт в degrade
            # (LLM-узел) — гвард ребра увидит кап и даст budget_stop
            budget["rub"] = budget_guard.spent_rub()

        if result.outcome == GenerateSqlOutcome.SQL:
            # Симметричная очистка (ревью S14 Minor-2): RETRYABLE не остаётся
            # stale после успеха ретрай-визита — корректность не держится
            # на неочевидном fuse-инварианте
            return {
                "sql": result.sql,
                "route_flags": {
                    **flags,
                    GENERATE_SQL_FAILED_FLAG: False,
                    GENERATE_SQL_RETRYABLE_FLAG: False,
                },
                "error": None,
                "budget_used": budget,
            }
        # FAIL: исчерпание M1 / шлюз / retrieval — отказ генератора; носитель —
        # degrade (ruling R2), КРОМЕ generation-fail на FSM-ретрай-визите:
        # битый выход модели — ретрай оправдан, узел ведёт ребро эскалации
        # (ruling R3/BL-016: визит 3 — strong при достатке бюджета)
        if tracer is not None and result.error:
            tracer.record(
                Trace(
                    event=EVENT_GENERATE_SQL_UNAVAILABLE,
                    payload={"user_id": user_id, "detail": result.error},
                )
            )
        message = result.clarifying_question or _GENERATE_UNAVAILABLE_MESSAGE
        retryable = (
            on_fsm_retry
            and result.outcome == GenerateSqlOutcome.FAIL
            and result.fail_kind == GenerateFailKind.GENERATION
        )
        return _fail(
            flags,
            "generate_sql_unavailable",
            message,
            budget,
            retryable=retryable,
            detail=result.error,
        )

    return node


def _fail(
    flags: dict[str, Any],
    error_class: str,
    message: str,
    budget: dict[str, Any] | None = None,
    *,
    retryable: bool = False,
    detail: str | None = None,
) -> dict[str, Any]:
    """Отказ генератора: FLAG_GENERATE_SQL_FAILED → degrade (ruling R2 ARCH-GATE).

    ``retryable`` (ruling R3/BL-016) — generation-fail на FSM-ретрай-визите:
    дополнительно ставит FLAG_GENERATE_SQL_RETRYABLE — ребро
    route_generate_sql ведёт в гейт ретрая (fuse проверяет routing); при
    исчерпании fuse флаг бесполезен — degrade как раньше.
    """
    out_flags = {**flags, GENERATE_SQL_FAILED_FLAG: True}
    if retryable:
        out_flags[GENERATE_SQL_RETRYABLE_FLAG] = True
    error: dict[str, Any] = {"class": error_class, "message": message}
    if detail:
        error["detail"] = detail  # внутренний ключ для ретрая/трейса (S9: CLI печатает message)
    update: dict[str, Any] = {
        "sql": None,
        "route_flags": out_flags,
        "error": error,
    }
    if budget is not None:
        update["budget_used"] = budget
    return update
