"""Юнит-тесты финального контура FSM (feat-015, S15): compact_result /
interpret_result / degrade + BudgetGuard.

LLM в тестах — только моки (S00 правило 7): скриптованный двойник шлюза
(тул-выходы/сбои) + RecordingTracer — прецедент test_diagnose (S14).
Бюджетный шов и снапшот ₽ — инъекции (rulings R4/R6 ARCH-GATE S15).
"""

import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import SecretStr

from tests.unit.fakes import FakeExecutor, FakePermissionStore, RecordingTracer
from tests.unit.react_fakes import (
    FakeGraphStore,
    FakeSnapshotStore,
    FakeVectorStore,
    make_schema_snapshot,
    text_response,
    tool_response,
)
from tests.unit.react_fakes import ScriptedLLM as ReactScriptedLLM
from text_to_sql_agent.application.ports.llm_provider import (
    BudgetExceededError,
    LLMProviderError,
    LLMResponse,
    ToolCall,
    Usage,
)
from text_to_sql_agent.application.ports.tracer import (
    EVENT_INTERPRET_UNAVAILABLE,
    EVENT_INTERPRET_VERDICT,
)
from text_to_sql_agent.application.services.compact_result_node import (
    make_compact_result_node,
)
from text_to_sql_agent.application.services.interpret_result_node import (
    FINAL_ANSWER_KEY,
    make_interpret_result_node,
)
from text_to_sql_agent.application.services.interpret_result_service import (
    InterpretOutcome,
    InterpretResult,
    InterpretService,
)
from text_to_sql_agent.application.services.react_solve_nodes import (
    BUDGET_STOP_CAUSE,
    BUDGET_STOP_TEXT,
    DEGRADE_CAUSE_RIGHTS,
    DEGRADE_TEXT_RIGHTS,
    DEGRADE_TEXT_TECHNICAL,
    INTERPRET_FALLBACK_TEXT_TEMPLATE,
    INTERPRET_INCOMPLETE_NOTE_TEMPLATE,
    INTERPRET_WITHOUT_FINISH_CLASS,
    make_interpret_node,
)
from text_to_sql_agent.application.services.stub_nodes import initial_state
from text_to_sql_agent.composition.react_runtime import build_target_fsm
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.domain.join_plan import JoinPlan
from text_to_sql_agent.domain.result_compact import (
    MAX_COMPACT_ROWS,
    ResultCompact,
    compact_rows,
)
from text_to_sql_agent.domain.solve import (
    SolveArtifact,
    SolveExecution,
    SolveFinal,
    SolveState,
)
from text_to_sql_agent.orchestration.react_routing import route_target_interpret

# --- Task 1: compact_result — код (VO ResultCompact + узел) ---


def _rows(count: int, value: int = 1) -> list[dict]:
    """count строк одной числовой колонки (детерминированные значения)."""
    return [{"amount": i * value, "region": f"r{i % 3}"} for i in range(count)]


class TestResultCompactVO:
    """VO ResultCompact — поля по ER (ruling R2 ARCH-GATE S15)."""

    def test_sample_truncated_to_max_rows(self) -> None:
        compact = compact_rows(_rows(100), truncated=False, approximate=False)
        assert compact.row_count == 100
        assert len(compact.sample) == MAX_COMPACT_ROWS == 20
        assert compact.sample[0] == {"amount": 0, "region": "r0"}

    def test_small_result_keeps_all_rows(self) -> None:
        rows = _rows(5)
        compact = compact_rows(rows, truncated=False, approximate=False)
        assert compact.row_count == 5
        assert compact.sample == rows

    def test_aggregates_numeric_column(self) -> None:
        rows = [{"amount": 10}, {"amount": 20}, {"amount": 30}]
        compact = compact_rows(rows, truncated=False, approximate=False)
        agg = compact.aggregates["amount"]
        assert agg.sum == 60
        assert agg.avg == 20
        assert agg.min == 10
        assert agg.max == 30

    def test_aggregates_skip_non_numeric_columns(self) -> None:
        rows = [{"amount": 1, "region": "r"}, {"amount": 2, "region": "r"}]
        compact = compact_rows(rows, truncated=False, approximate=False)
        assert "amount" in compact.aggregates
        assert "region" not in compact.aggregates

    def test_bool_is_not_numeric(self) -> None:
        # bool — подкласс int в Python: без явного исключения «активные» считались бы
        rows = [{"active": True}, {"active": False}]
        compact = compact_rows(rows, truncated=False, approximate=False)
        assert "active" not in compact.aggregates

    def test_aggregates_skip_none_values(self) -> None:
        rows = [{"amount": None}, {"amount": 4}, {"amount": 6}]
        compact = compact_rows(rows, truncated=False, approximate=False)
        assert compact.aggregates["amount"].sum == 10

    def test_all_none_column_has_no_aggregate(self) -> None:
        rows = [{"amount": None}, {"amount": None}]
        compact = compact_rows(rows, truncated=False, approximate=False)
        assert "amount" not in compact.aggregates

    def test_mixed_type_column_has_no_aggregate(self) -> None:
        # «сумма» по смешанным типам — ложь в payload: колонка пропускается
        rows = [{"amount": 1}, {"amount": "2"}]
        compact = compact_rows(rows, truncated=False, approximate=False)
        assert "amount" not in compact.aggregates

    def test_empty_rows(self) -> None:
        compact = compact_rows([], truncated=False, approximate=False)
        assert compact.row_count == 0
        assert compact.sample == []
        assert compact.aggregates == {}

    def test_flags_are_explicit_fields(self) -> None:
        # truncated — зеркало state.truncated (исполнитель LIMIT), approximate —
        # T2-флаг (False до выпускной) — ruling R2 ARCH-GATE S15
        compact = compact_rows([], truncated=True, approximate=True)
        assert compact.truncated is True
        assert compact.approximate is True

    def test_sample_cannot_exceed_limit(self) -> None:
        # fail-closed VO: сэмпл больше бюджета промпта интерпретатора невозможен
        with pytest.raises(ValueError, match="бюджета промпта"):
            ResultCompact(row_count=3, sample=_rows(MAX_COMPACT_ROWS + 1))

    def test_aggregate_deterministic_column_order(self) -> None:
        rows = [{"b": 1, "a": 2}]
        compact = compact_rows(rows, truncated=False, approximate=False)
        assert list(compact.aggregates) == sorted(["a", "b"])


class TestCompactResultNode:
    """Узел compact_result: state.rows → state.compact (владение — карта AgentState)."""

    def test_writes_compact_from_rows(self) -> None:
        node = make_compact_result_node()
        updated = node({"rows": _rows(100), "row_count": 100, "truncated": False})
        compact = updated["compact"]
        assert compact["row_count"] == 100
        assert len(compact["sample"]) == MAX_COMPACT_ROWS

    def test_mirrors_truncation_flags(self) -> None:
        node = make_compact_result_node()
        updated = node({"rows": [], "truncated": True, "approximate": True})
        assert updated["compact"]["truncated"] is True
        assert updated["compact"]["approximate"] is True

    def test_none_rows_is_empty_compact(self) -> None:
        # T2-approximate путь доходит до compact без исполнения (S12, D-19):
        # честный пустой компакт с approximate-флагом, не дефект
        node = make_compact_result_node()
        updated = node({"rows": None, "approximate": True})
        assert updated["compact"]["row_count"] == 0

    def test_no_llm_calls_charged(self) -> None:
        # компакт — код-узел (hw-01 §3.4): бюджет прогона не платит
        node = make_compact_result_node()
        updated = node({"rows": _rows(1)})
        assert "budget_used" not in updated


# --- Task 2: interpret_result — финальный текст (strong, ADR-008) ---

_ANSWER_TOOL = "report_answer"


class ScriptedLLM:
    """Двойник LLMProvider: очередь ответов/сбоев + запись вызовов (роль/сообщения)."""

    def __init__(self, script: list[LLMResponse | Exception]) -> None:
        self.script = list(script)
        self.calls: list[tuple[str, object, object]] = []

    def complete(self, role, messages, *, tools=None):
        self.calls.append((role, messages, tools))
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def embed(self, texts):
        return [[0.0]] * len(texts)

    def reset_request_budget(self) -> None:
        return None


def _tool_answer(text: str, *, finish_reason: str | None = "stop") -> LLMResponse:
    return LLMResponse(
        tool_calls=[ToolCall(id="1", name=_ANSWER_TOOL, arguments=json.dumps({"text": text}))],
        usage=Usage(tokens_in=100, tokens_out=50),
        model="glm-5.3-prime",
        finish_reason=finish_reason,
    )


def _tool_refusal(text: str) -> LLMResponse:
    return LLMResponse(
        tool_calls=[ToolCall(id="1", name=_REFUSAL_TOOL, arguments=json.dumps({"text": text}))],
        usage=Usage(tokens_in=80, tokens_out=40),
        model="deepseek-v4.1-flash",
        finish_reason="stop",
    )


def _compact_dict() -> dict:
    return compact_rows(
        [{"amount": 10}, {"amount": 20}], truncated=False, approximate=False
    ).model_dump()


class TestInterpretService:
    """interpret_result: strong, тул report_answer, M1 ≤ 3 без эскалации (вершина)."""

    def _service(
        self, script: list[LLMResponse | Exception]
    ) -> tuple[InterpretService, ScriptedLLM]:
        llm = ScriptedLLM(script)
        return InterpretService(llm=llm), llm

    def _interpret(self, service: InterpretService):
        return service.interpret(
            question="Сколько заказов?",
            sql="SELECT count(*) FROM orders LIMIT 1000",
            compact=_compact_dict(),
            assumptions=["считаем все заказы"],
            usage_notes=["заказы соединяются с клиентами по customer_id"],
            cost_rub=0.42,
            truncated=False,
            approximate=False,
            incomplete=False,
        )

    def test_decimal_compact_is_json_serializable(self) -> None:
        # BL-059: Decimal из SUM/AVG ронял json.dumps компакта — done блокировался
        # на каждом агрегате (находка живого eval-прогона S55)
        service, _ = self._service([])
        messages = service._messages(
            question="Сколько заказов?",
            sql="SELECT sum(total) FROM orders",
            compact={"total": [{"value": Decimal("112786.00")}]},
            assumptions=[],
            usage_notes=[],
            cost_rub=0.0,
            truncated=False,
            approximate=False,
            incomplete=False,
            error_text=None,
        )
        assert "112786.0" in messages[1]["content"]

    def test_answer_via_tool(self) -> None:
        service, _ = self._service([_tool_answer("Всего 2 заказа.")])
        result = self._interpret(service)
        assert result.outcome is InterpretOutcome.ANSWER
        assert result.text == "Всего 2 заказа."
        assert result.llm_calls == 1
        assert result.incomplete is False

    def test_decimal_and_date_compact_serialized(self) -> None:
        # Находка живого прогона V4: SUM/AVG дают Decimal, даты — date/datetime;
        # json.dumps без default падал TypeError и блокировал done
        from datetime import date
        from decimal import Decimal

        compact = compact_rows(
            [{"revenue": Decimal("123.45"), "day": date(2026, 1, 1)}],
            truncated=False,
            approximate=False,
        ).model_dump()
        service, llm = self._service([_tool_answer("Выручка 123.45.")])
        result = service.interpret(
            question="Какая выручка?",
            sql="SELECT sum(total) AS revenue FROM orders LIMIT 1000",
            compact=compact,
            assumptions=[],
            usage_notes=[],
            cost_rub=0.0,
            truncated=False,
            approximate=False,
            incomplete=False,
        )
        assert result.outcome is InterpretOutcome.ANSWER
        prompt = llm.calls[0][1][1]["content"]  # type: ignore[index]
        assert "123.45" in prompt
        assert "2026-01-01" in prompt

    def test_role_is_strong_on_every_attempt(self) -> None:
        # interpret — вершина каскада: ретраи M1 остаются strong, эскалации нет
        service, llm = self._service(
            [LLMResponse(text="голый текст без тула", model="m"), _tool_answer("ок")]
        )
        result = self._interpret(service)
        assert result.outcome is InterpretOutcome.ANSWER
        assert result.llm_calls == 2
        assert [role for role, _, _ in llm.calls] == ["strong", "strong"]

    def test_retry_context_carries_parse_error(self) -> None:
        service, llm = self._service(
            [LLMResponse(text="голый текст без тула", model="m"), _tool_answer("ок")]
        )
        self._interpret(service)
        retry_messages = llm.calls[1][1]
        joined = json.dumps(retry_messages, ensure_ascii=False)
        assert "Ошибка предыдущей попытки" in joined

    def test_m1_exhaustion_is_incomplete(self) -> None:
        bare = LLMResponse(text="не тул", model="m")
        service, _ = self._service([bare, bare, bare])
        result = self._interpret(service)
        assert result.outcome is InterpretOutcome.INCOMPLETE
        assert result.llm_calls == 3
        assert result.text is None  # шаблон честного отказа собирает узел

    def test_empty_answer_text_rejected(self) -> None:
        # пустой текст в туле — бессодержательный ответ: ретрай M1 (валидатор VO)
        empty = LLMResponse(
            tool_calls=[ToolCall(id="1", name=_ANSWER_TOOL, arguments=json.dumps({"text": "   "}))],
            model="m",
        )
        service, _ = self._service([empty, empty, empty])
        result = self._interpret(service)
        assert result.outcome is InterpretOutcome.INCOMPLETE
        assert result.llm_calls == 3

    def test_llm_unavailable_is_incomplete(self) -> None:
        service, _ = self._service([LLMProviderError("шлюз не ответил")])
        result = self._interpret(service)
        assert result.outcome is InterpretOutcome.INCOMPLETE
        assert result.llm_calls == 0

    def test_budget_exceeded_is_incomplete(self) -> None:
        # последняя миля (strong) не пробивает кап: исключение адаптера ДО вызова
        service, _ = self._service([BudgetExceededError("кап 2 ₽ исчерпан")])
        result = self._interpret(service)
        assert result.outcome is InterpretOutcome.INCOMPLETE
        assert result.llm_calls == 0

    def test_finish_reason_length_marks_incomplete(self) -> None:
        # S19-хвост: «length» с текстом — тихая усечённость шлюза → incomplete
        service, _ = self._service([_tool_answer("частичный ответ", finish_reason="length")])
        result = self._interpret(service)
        assert result.outcome is InterpretOutcome.ANSWER
        assert result.incomplete is True

    def test_prompt_contains_compact_not_raw_rows(self) -> None:
        service, llm = self._service([_tool_answer("ок")])
        rows = [{"amount": i} for i in range(100)]
        compact = compact_rows(rows, truncated=False, approximate=False).model_dump()
        service.interpret(
            question="вопрос",
            sql="SELECT ...",
            compact=compact,
            assumptions=["допущение про период"],
            usage_notes=["замечание связи"],
            cost_rub=0.5,
            truncated=True,
            approximate=False,
            incomplete=False,
        )
        prompt = json.dumps(llm.calls[0][1], ensure_ascii=False)
        assert "row_count" in prompt and "допущение про период" in prompt
        assert "замечание связи" in prompt
        assert "Стоимость" in prompt
        # сырье за пределами компакта в промпт не попадает (behavior feat-015)
        assert '{"amount": 99}' not in prompt


# --- Узел interpret_result: glue сервис ↔ state (final_answer, R6 ₽-снапшот) ---


class _StaticGuard:
    """Фейк BudgetGuard: фиксированный снапшот расхода прогона."""

    def spent_rub(self) -> float:
        return 0.42

    def remaining_rub(self) -> float:
        return 1.58

    def reset(self) -> None:
        return None


class _ScriptedInterpretService:
    """Двойник сервиса: заготовленный InterpretResult + запись kwargs узла."""

    def __init__(self, result: "InterpretResult") -> None:
        self.result = result
        self.kwargs: dict | None = None

    def interpret(self, **kwargs):
        self.kwargs = kwargs
        return self.result


def _answer_result(text: str = "Всего 2 заказа.", **fields) -> "InterpretResult":
    return InterpretResult(outcome=InterpretOutcome.ANSWER, text=text, llm_calls=1, **fields)


class TestInterpretNode:
    def _state(self) -> dict:
        return {
            "question": "Сколько заказов?",
            "sql": "SELECT count(*) FROM orders LIMIT 1000",
            "compact": _compact_dict(),
            "assumptions": [{"source": "classifier", "text": "считаем все заказы"}],
            "join_plan": {"tables": ["orders"], "assumptions": ["замечание связи"]},
            "truncated": False,
            "approximate": False,
            "incomplete": False,
            "budget_used": {"llm_calls": 2, "rub": 0.1},
            "user_id": "u1",
        }

    def test_success_writes_final_answer_contract(self) -> None:
        service = _ScriptedInterpretService(_answer_result())
        node = make_interpret_result_node(service, budget_guard=_StaticGuard())
        updated = node(self._state())
        answer = updated[FINAL_ANSWER_KEY]
        assert answer["text"] == "Всего 2 заказа."
        assert answer["sql"] == "SELECT count(*) FROM orders LIMIT 1000"
        assert answer["assumptions"] == ["считаем все заказы"]
        assert answer["usage_notes"] == ["замечание связи"]
        assert answer["row_count"] == 2
        assert answer["truncated"] is False
        assert answer["approximate"] is False
        assert answer["incomplete"] is False
        assert answer["cost_rub"] == 0.42
        # компакт и остальные поля не тронуты (карта владения)
        assert "compact" not in updated

    def test_budget_accounting_r6(self) -> None:
        service = _ScriptedInterpretService(_answer_result())
        node = make_interpret_result_node(service, budget_guard=_StaticGuard())
        updated = node(self._state())
        budget = updated["budget_used"]
        assert budget["llm_calls"] == 3  # 2 + 1 вызов интерпретатора
        assert budget["rub"] == 0.42  # снапшот факта прогона (R6)

    def test_no_guard_cost_is_none_honest(self) -> None:
        # без guard'а снапшот недоступен: cost_rub=None честно (0 ₽ не маскируется),
        # rub в budget_used не появляется (узлы до S15 его не писали)
        state = self._state()
        state["budget_used"] = {"llm_calls": 2}
        service = _ScriptedInterpretService(_answer_result())
        node = make_interpret_result_node(service)
        updated = node(state)
        assert updated[FINAL_ANSWER_KEY]["cost_rub"] is None
        assert "rub" not in updated["budget_used"]

    def test_incomplete_outcome_sets_flag_and_template(self) -> None:
        service = _ScriptedInterpretService(
            InterpretResult(outcome=InterpretOutcome.INCOMPLETE, error="шлюз недоступен")
        )
        tracer = RecordingTracer()
        node = make_interpret_result_node(service, budget_guard=_StaticGuard(), tracer=tracer)
        updated = node(self._state())
        assert updated["incomplete"] is True
        answer = updated[FINAL_ANSWER_KEY]
        assert answer["incomplete"] is True
        assert "2" in answer["text"]  # честно: данные получены (row_count в тексте)
        assert "шлюз" not in answer["text"]  # S9: детали инфраструктуры — не пользователю
        assert EVENT_INTERPRET_UNAVAILABLE in tracer.names()

    def test_finish_reason_length_marks_state(self) -> None:
        service = _ScriptedInterpretService(_answer_result(text="частичный", incomplete=True))
        node = make_interpret_result_node(service, budget_guard=_StaticGuard())
        updated = node(self._state())
        assert updated["incomplete"] is True
        assert updated[FINAL_ANSWER_KEY]["incomplete"] is True

    def test_verdict_event_hides_answer_text(self) -> None:
        # R7: payload вердикта — факты, текст ответа в JSONL не дублируется
        service = _ScriptedInterpretService(_answer_result(text="СЕКРЕТНЫЙ-ТЕКСТ"))
        tracer = RecordingTracer()
        node = make_interpret_result_node(service, budget_guard=_StaticGuard(), tracer=tracer)
        node(self._state())
        verdict = next(t for t in tracer.events if t.event == EVENT_INTERPRET_VERDICT)
        assert "СЕКРЕТНЫЙ-ТЕКСТ" not in json.dumps(verdict.payload, ensure_ascii=False)
        assert verdict.payload["row_count"] == 2
        assert verdict.payload["cost_rub"] == 0.42  # _StaticGuard: снапшот после вызова

    def test_cost_snapshot_after_llm_call(self) -> None:
        # I1 fix-волны (регрессия: падала на до-фиксовом коде): payload и трейс —
        # снапшот ПОСЛЕ вызова strong-модели (стоимость самого дорогого вызова
        # входит в пользовательский контракт), промпт — снапшот ДО (стоимость
        # на момент объяснения); guard растёт между вызовом сервиса и снапшотом
        class _GrowingGuard:
            def __init__(self) -> None:
                self.spent = 0.1

            def spent_rub(self) -> float:
                return self.spent

            def remaining_rub(self) -> float:
                return 2.0 - self.spent

            def reset(self) -> None:
                return None

        guard = _GrowingGuard()

        class _ChargingService:
            def __init__(self) -> None:
                self.prompt_cost: float | None = None

            def interpret(self, **kwargs):
                from text_to_sql_agent.application.services.interpret_result_service import (
                    InterpretOutcome,
                    InterpretResult,
                )

                self.prompt_cost = kwargs["cost_rub"]
                guard.spent = 0.7  # strong-вызов «стоил» и учтён аккумулятором
                return InterpretResult(outcome=InterpretOutcome.ANSWER, text="ок", llm_calls=1)

        service = _ChargingService()
        node = make_interpret_result_node(service, budget_guard=guard)
        updated = node(self._state())
        assert service.prompt_cost == pytest.approx(0.1)  # промпт — до вызова
        answer = updated[FINAL_ANSWER_KEY]
        assert answer["cost_rub"] == pytest.approx(0.7)  # payload — факт после вызова
        assert updated["budget_used"]["rub"] == pytest.approx(0.7)  # единый снапшот


# --- Task 3: degrade — отказ бизнес-понятиями (mid, санитайзер R1, вердикт R8) ---

from text_to_sql_agent.application.ports.tracer import (  # noqa: E402
    EVENT_DEGRADE_UNAVAILABLE,
    EVENT_DEGRADE_VERDICT,
)
from text_to_sql_agent.application.services.degrade_node import (  # noqa: E402
    make_degrade_node,
)
from text_to_sql_agent.application.services.degrade_service import (  # noqa: E402
    DegradeService,
)
from text_to_sql_agent.domain.degradation import (  # noqa: E402
    DegradationCase,
    DegradationCause,
    fallback_text,
)

_REFUSAL_TOOL = "report_refusal"


def _rights_case() -> DegradationCase:
    return DegradationCase(
        cause=DegradationCause.RIGHTS,
        situation="вопрос затрагивает данные, недоступные вашей роли",
        available_topics=("orders", "customers"),
        forbidden_topics=("bonuses", "salaries"),
    )


class TestDegradationCase:
    """Домен отказа: типизированный вердикт-причина (R8) + код-шаблоны (R1)."""

    def test_fallback_rights_lists_available_only(self) -> None:
        text = fallback_text(_rights_case())
        assert "orders" in text and "customers" in text
        assert "bonuses" not in text and "salaries" not in text

    def test_fallback_no_existence_markers(self) -> None:
        # S9: шаблон не подтверждает существование недоступных данных — гвард
        # теми же стемами, что санитайзер (M2 re-review: будущая правка шаблона
        # со словом «наличие/содержит» не пройдёт молча)
        text = fallback_text(_rights_case()).lower()
        for marker in (
            "существ",
            "присутству",
            "содерж",
            "имеютс",
            "имее",
            "наличи",
            "обнаруж",
            "встреча",
            "найден",
            "есть строки",
            "есть данные",
        ):
            assert marker not in text

    def test_fallback_no_path_mentions_reformulation(self) -> None:
        case = DegradationCase(
            cause=DegradationCause.NO_PATH,
            situation="данные вопроса не связаны в базе",
            available_topics=("orders",),
            forbidden_topics=(),
        )
        assert "order" in fallback_text(case)

    def test_fallback_technical_without_details(self) -> None:
        # S9: детали инфраструктуры — не пользователю (Ловушка 4)
        case = DegradationCase(
            cause=DegradationCause.TECHNICAL,
            situation="запрос не подготовлен",
            available_topics=(),
            forbidden_topics=(),
        )
        text = fallback_text(case)
        assert "технич" in text  # честная категория, без деталей (S9)
        assert "база данных" not in text.lower()


class TestDegradeSanitizer:
    """Санитайзер — runtime-гарантия S9 (ruling R1): LLM-текст не доверенный."""

    def _sanitize(self, text: str, case: DegradationCase | None = None):
        from text_to_sql_agent.application.services.degrade_service import sanitize_refusal

        return sanitize_refusal(text, case or _rights_case())

    def test_forbidden_table_name_rejected(self) -> None:
        violation = self._sanitize("Таблица bonuses вам недоступна.")
        assert violation is not None and "bonuses" in violation

    def test_forbidden_name_case_insensitive(self) -> None:
        assert self._sanitize("Данные BONUSES скрыты.") is not None

    def test_existence_confirmation_rejected(self) -> None:
        for text in (
            "В bonuses существуют записи, но они скрыты.",
            "В базе есть строки с премиями.",
            "Таблица содержит данные, недоступные вам.",
            "Премии присутствуют в системе.",
            "В системе содержатся данные о премиях.",  # M1 fix-волны: стем «содерж»
            "У нас имеются записи о бонусах.",  # M1 fix-волны: стем «имеютс»
            "Имеется запись о бонусах по вашему запросу.",  # BL-020: ед.ч. («имее»)
            "Обнаружены премии по указанной теме.",  # BL-020: стем «обнаруж»
            "Встречаются клиенты с такими данными.",  # BL-020: стем «встреча»
            "Найдены записи о бонусах.",  # BL-020: стем «найден»
        ):
            assert self._sanitize(text) is not None, text

    def test_clean_refusal_passes(self) -> None:
        assert (
            self._sanitize("Часть данных по этому вопросу недоступна. Могу показать заказы.")
            is None
        )

    def test_own_topics_allowed(self) -> None:
        # «своё упоминать можно» (ADR-005:78): доступные темы — не нарушение
        assert self._sanitize("Доступны заказы (orders) и клиенты (customers).") is None


class TestDegradeService:
    """Формулировка отказа: mid, одна попытка без эскалации/ретрая (R1)."""

    def _service(self, script: list[LLMResponse | Exception]) -> tuple[DegradeService, ScriptedLLM]:
        llm = ScriptedLLM(script)
        return DegradeService(llm=llm), llm

    def _formulate(self, service: DegradeService):
        return service.formulate(case=_rights_case())

    def test_refusal_via_tool(self) -> None:
        service, _ = self._service([_tool_refusal("Часть данных недоступна.")])
        result = self._formulate(service)
        assert result.text == "Часть данных недоступна."
        assert result.used_llm is True
        assert result.llm_calls == 1
        assert result.error is None

    def test_role_is_mid_single_attempt(self) -> None:
        service, llm = self._service([LLMResponse(text="не тул", model="m")])
        result = self._formulate(service)
        assert result.used_llm is True
        assert [role for role, _, _ in llm.calls] == ["mid"]  # одна попытка, без ретрая

    def test_parse_failure_falls_back_to_template(self) -> None:
        service, _ = self._service([LLMResponse(text="не тул", model="m")])
        result = self._formulate(service)
        assert result.text == fallback_text(_rights_case())
        assert result.error is not None

    def test_sanitizer_violation_falls_back_to_template(self) -> None:
        # модель назвала чужую таблицу — шаблон, не текст модели (runtime-гарантия)
        service, _ = self._service([_tool_refusal("Таблица bonuses скрыта от вас.")])
        result = self._formulate(service)
        assert result.text == fallback_text(_rights_case())
        assert "bonuses" in (result.error or "")

    def test_llm_unavailable_falls_back_to_template(self) -> None:
        # NFR-8: недоступность шлюза — деградация шаблоном (0 вызовов)
        service, _ = self._service([LLMProviderError("breaker открыт")])
        result = self._formulate(service)
        assert result.text == fallback_text(_rights_case())
        assert result.used_llm is False
        assert result.llm_calls == 0

    def test_budget_exceeded_falls_back_to_template(self) -> None:
        service, _ = self._service([BudgetExceededError("кап")])
        result = self._formulate(service)
        assert result.text == fallback_text(_rights_case())

    def test_prompt_has_no_forbidden_topics(self) -> None:
        # R8: сырые «чужие» имена в промпт не идут — модель не может их «спросить»
        service, llm = self._service([_tool_refusal("ок")])  # тул сервиса — report_refusal (M3)
        self._formulate(service)
        prompt = json.dumps(llm.calls[0][1], ensure_ascii=False)
        assert "bonuses" not in prompt and "salaries" not in prompt
        assert "orders" in prompt  # доступные темы — можно


class TestDegradeNode:
    """Узел degrade: вердикт-причина из кодовых каналов state (R8) + final_answer."""

    def _state(self, **extra) -> dict:
        state = {
            "question": "Покажи премии Анны",
            "permissions": {"orders": ["*"], "customers": ["*"]},
            "join_plan": {"tables": ["orders", "bonuses"], "assumptions": []},
            "validation": {"outcome": "ok", "issues": []},
            "route_flags": {},
            "budget_used": {"llm_calls": 3, "rub": 0.5},
            "truncated": False,
            "approximate": False,
            "incomplete": False,
            "user_id": "anna",
        }
        state.update(extra)
        return state

    def _service(self, text: str = "Часть данных недоступна."):
        return _ScriptedDegradeService(text)

    def test_rights_cause_from_validation_denied(self) -> None:
        service = self._service()
        node = make_degrade_node(service, budget_guard=_StaticGuard())
        updated = node(self._state(validation={"outcome": "denied", "issues": []}))
        case = service.kwargs["case"]
        assert case.cause is DegradationCause.RIGHTS
        assert set(case.available_topics) == {"orders", "customers"}
        assert case.forbidden_topics == ("bonuses",)  # план − права
        answer = updated[FINAL_ANSWER_KEY]
        assert answer["cause"] == "rights"
        assert answer["sql"] is None  # SQL недоступной выборки не показывается (S9)

    def test_no_path_cause_priority_over_generator_flag(self) -> None:
        # порядок причин: дефект → права → нет пути → генератор → техника
        service = self._service()
        node = make_degrade_node(service)
        node(self._state(route_flags={"plan_joins_no_path": True, "generate_sql_failed": True}))
        assert service.kwargs["case"].cause is DegradationCause.NO_PATH

    def test_execute_defect_is_top_priority(self) -> None:
        service = self._service()
        node = make_degrade_node(service)
        node(self._state(route_flags={"execute_defect": True, "plan_joins_no_path": True}))
        assert service.kwargs["case"].cause is DegradationCause.TECHNICAL

    def test_generator_cause_from_flag(self) -> None:
        service = self._service()
        node = make_degrade_node(service)
        node(self._state(route_flags={"generate_sql_failed": True}))
        assert service.kwargs["case"].cause is DegradationCause.GENERATOR

    def test_generator_cause_from_exhausted_retry_flag(self) -> None:
        # S62 (BL-086): исчерпание fuse генератора после цикла
        # validate→diagnose→retry не ставит generate_sql_failed — cause обязан
        # быть generator по флагу ретрая + исчерпанному счётчику (ruling R2)
        service = self._service()
        node = make_degrade_node(service)
        node(
            self._state(
                retry_count=2,
                route_flags={"retry_generate_sql": True, "retry_target": "generate_sql"},
            )
        )
        assert service.kwargs["case"].cause is DegradationCause.GENERATOR

    def test_retry_flag_without_exhaustion_stays_technical(self) -> None:
        # решенческий retry-флаг не гасится биндером: без исчерпания счётчика
        # (attempts < 3) неудачный degrade не приписывается генератору (R2)
        service = self._service()
        node = make_degrade_node(service)
        node(
            self._state(
                retry_count=0,
                route_flags={"retry_generate_sql": True, "retry_target": "generate_sql"},
            )
        )
        assert service.kwargs["case"].cause is DegradationCause.TECHNICAL

    def test_futile_diagnosis_with_stale_retry_flag_stays_technical(self) -> None:
        # S62 I-1: страховка degrade — стейл retry-флаг при futile-диагнозе не
        # делает инфраструктурный сбой «отказом генератора» (даже если узел
        # диагноза флаг не погасил — источник ложного cause)
        service = self._service()
        node = make_degrade_node(service)
        node(
            self._state(
                retry_count=2,
                diagnosis={"retry_futile": True, "error_class": "connection"},
                route_flags={"retry_generate_sql": True, "retry_target": "generate_sql"},
            )
        )
        assert service.kwargs["case"].cause is DegradationCause.TECHNICAL

    def test_default_cause_is_technical(self) -> None:
        service = self._service()
        node = make_degrade_node(service)
        node(self._state())  # futile-разбор diagnose без флагов — техника
        assert service.kwargs["case"].cause is DegradationCause.TECHNICAL

    def test_writes_final_answer_and_budget(self) -> None:
        service = self._service()
        node = make_degrade_node(service, budget_guard=_StaticGuard())
        updated = node(self._state(validation={"outcome": "denied", "issues": []}))
        answer = updated[FINAL_ANSWER_KEY]
        assert answer["text"] == "Часть данных недоступна."
        assert answer["cause"] == "rights"
        assert answer["cost_rub"] == 0.42
        assert updated["budget_used"]["llm_calls"] == 4  # 3 + 1 вызов формулировки
        assert updated["budget_used"]["rub"] == 0.42

    def test_events(self) -> None:
        tracer = RecordingTracer()
        node = make_degrade_node(self._service(), tracer=tracer)
        node(self._state(validation={"outcome": "denied", "issues": []}))
        verdict = next(t for t in tracer.events if t.event == EVENT_DEGRADE_VERDICT)
        assert verdict.payload["cause"] == "rights"
        assert verdict.payload["has_variant"] is True

    def test_flag_literals_parity_with_routing(self) -> None:
        # I2 fix-волны (прецедент test_generate_sql): degrade_node дублирует имена
        # флагов routing литералами (application не импортирует orchestration) —
        # совпадение строк гвардит тест, переименование в routing не пройдёт
        # молча (иначе причина отказа классифицируется неверно: NO_PATH → TECHNICAL)
        from text_to_sql_agent.application.services.degrade_node import (
            _DENIED_OUTCOME,
            _EXECUTE_DEFECT_FLAG,
            _GENERATOR_FAILED_FLAG,
            _NO_PATH_FLAG,
            _RETRY_GENERATOR_FLAG,
            _RETRY_TARGET_FLAG,
            _RETRY_TARGET_GENERATE_SQL,
        )
        from text_to_sql_agent.domain.sql_validation import ValidationOutcome
        from text_to_sql_agent.orchestration.routing import (
            FLAG_EXECUTE_DEFECT,
            FLAG_GENERATE_SQL_FAILED,
            FLAG_PLAN_JOINS_NO_PATH,
            FLAG_RETRY_GENERATE_SQL,
            FLAG_RETRY_TARGET,
        )

        assert _EXECUTE_DEFECT_FLAG == FLAG_EXECUTE_DEFECT
        assert _NO_PATH_FLAG == FLAG_PLAN_JOINS_NO_PATH
        assert _GENERATOR_FAILED_FLAG == FLAG_GENERATE_SQL_FAILED
        assert _DENIED_OUTCOME == ValidationOutcome.DENIED.value
        # S62: исчерпание генератора определяется по паре флаг ретрая + цель
        assert _RETRY_GENERATOR_FLAG == FLAG_RETRY_GENERATE_SQL
        assert _RETRY_TARGET_FLAG == FLAG_RETRY_TARGET
        assert _RETRY_TARGET_GENERATE_SQL == "generate_sql"

    def test_llm_unavailable_still_answers_by_template(self) -> None:
        # NFR-8: degrade не падает — шаблон без LLM, событие unavailable
        class _BrokenService:
            def formulate(self, *, case):
                from text_to_sql_agent.application.services.degrade_service import DegradeResult

                return DegradeResult(
                    text=fallback_text(case), used_llm=False, llm_calls=0, error="breaker"
                )

        tracer = RecordingTracer()
        node = make_degrade_node(_BrokenService(), tracer=tracer)
        updated = node(self._state(validation={"outcome": "denied", "issues": []}))
        assert FINAL_ANSWER_KEY in updated
        assert EVENT_DEGRADE_UNAVAILABLE in tracer.names()


class _ScriptedDegradeService:
    """Двойник DegradeService: фиксированный текст + запись kwargs узла."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.kwargs: dict | None = None

    def formulate(self, *, case):
        from text_to_sql_agent.application.services.degrade_service import DegradeResult

        self.kwargs = {"case": case}
        return DegradeResult(text=self.text, used_llm=True, llm_calls=1, error=None)


# --- R3: incomplete при budget_stop (терминальная карта + exception-fallback) ---


class TestBudgetStopIncomplete:
    def test_terminal_budget_stop_carries_incomplete(self) -> None:
        from text_to_sql_agent.orchestration.graph import make_terminal

        updated = make_terminal("budget_stop")({"compact": {"row_count": 5}})
        assert updated["outcome"] == "budget_stop"
        assert updated["incomplete"] is True  # частичное не выдаётся за полное

    def test_other_terminals_do_not_set_incomplete(self) -> None:
        from text_to_sql_agent.orchestration.graph import make_terminal

        updated = make_terminal("done")({})
        assert "incomplete" not in updated

    def test_answer_question_budget_fallback_sets_incomplete(self) -> None:
        # exception-fallback (BudgetExceededError мимо графа) — тот же флаг (R3)
        from text_to_sql_agent.application.use_cases.answer_question import AnswerQuestion

        class _Runner:
            def run(self, state, *, thread_id=None):
                raise BudgetExceededError("кап исчерпан")

        class _LLM:
            def reset_request_budget(self):
                return None

        result = AnswerQuestion(runner=_Runner(), llm=_LLM()).run("вопрос", user_id="u1")
        assert result.outcome == "budget_stop"
        assert result.state["incomplete"] is True


# --- Task 4: BudgetGuard — реализация над аккумулятором S03 (R4) ---


class TestTokenBudgetGuard:
    def _guard(self, spent: float = 0.0):
        from text_to_sql_agent.infrastructure.token_budget import TokenBudgetGuard

        holder = {"spent": spent, "resets": 0}
        guard = TokenBudgetGuard(
            cap_rub=2.0,
            spent_getter=lambda: holder["spent"],
            resetter=lambda: holder.__setitem__("resets", holder["resets"] + 1),
        )
        return guard, holder

    def test_satisfies_port(self) -> None:
        from text_to_sql_agent.application.ports.budget_guard import BudgetGuard

        guard, _ = self._guard()
        assert isinstance(guard, BudgetGuard)  # runtime_checkable Protocol

    def test_spent_mirrors_accumulator(self) -> None:
        guard, holder = self._guard(spent=0.42)
        assert guard.spent_rub() == pytest.approx(0.42)

    def test_remaining_is_cap_minus_spent(self) -> None:
        guard, holder = self._guard(spent=0.5)
        assert guard.remaining_rub() == pytest.approx(1.5)

    def test_remaining_floored_at_zero(self) -> None:
        # перерасход (округления usage) не даёт отрицательный остаток эскалациям
        guard, _ = self._guard(spent=2.5)
        assert guard.remaining_rub() == 0.0

    def test_reset_delegates_to_entry_point(self) -> None:
        guard, holder = self._guard()
        guard.reset()
        assert holder["resets"] == 1

    def test_seam_callable_compatibility(self) -> None:
        # шов ruling Q7: сервисы принимают Callable[[], float] — bound method
        # порта подставляется без изменения сигнатур (BL-015)
        guard, holder = self._guard(spent=0.25)
        seam: Callable[[], float] = guard.remaining_rub
        assert seam() == pytest.approx(1.75)


class TestDegradePlanExhaustedS34:
    """S34: отказ после исчерпания перепланирований честен (не «техническая неполадка»).

    Сбой детерминирован (объект вне планов/прав пользователя) — «повторите позже»
    было бы ложью; шаблон причины plan_exhausted — «переформулируйте вопрос».
    """

    def _state(self, **extra) -> dict:
        state = {
            "question": "Какие клиенты участвовали в рекламных кампаниях?",
            "permissions": {"orders": ["*"], "customers": ["*"]},
            "validation": {"outcome": "ok", "issues": []},
            "route_flags": {},
            "budget_used": {"llm_calls": 3, "rub": 0.5},
            "user_id": "anna",
        }
        state.update(extra)
        return state

    def test_repeat_flag_yields_plan_exhausted_cause(self) -> None:
        from text_to_sql_agent.domain.degradation import DegradationCause

        service = _ScriptedDegradeService("отказ")
        node = make_degrade_node(service)
        node(self._state(route_flags={"plan_joins_repeat": True}))
        assert service.kwargs["case"].cause is DegradationCause.PLAN_EXHAUSTED

    def test_replan_flag_on_degrade_branch_yields_plan_exhausted_cause(self) -> None:
        # FLAG_RETRY_PLAN_JOINS доходит до degrade только с fuse-ветки
        # route_diagnose_error (на повторном входе планёра его гасит биндер)
        from text_to_sql_agent.domain.degradation import DegradationCause

        service = _ScriptedDegradeService("отказ")
        node = make_degrade_node(service)
        node(self._state(route_flags={"retry_plan_joins": True}))
        assert service.kwargs["case"].cause is DegradationCause.PLAN_EXHAUSTED

    def test_plan_exhausted_priority_over_generator(self) -> None:
        from text_to_sql_agent.domain.degradation import DegradationCause

        service = _ScriptedDegradeService("отказ")
        node = make_degrade_node(service)
        node(self._state(route_flags={"retry_plan_joins": True, "generate_sql_failed": True}))
        assert service.kwargs["case"].cause is DegradationCause.PLAN_EXHAUSTED

    def test_plan_exhausted_template_is_honest(self) -> None:
        """Шаблон без «технической неполадки» и «попробуйте позже» (Task 4)."""
        from text_to_sql_agent.domain.degradation import DegradationCase, DegradationCause

        text = fallback_text(
            DegradationCase(cause=DegradationCause.PLAN_EXHAUSTED, situation="план исчерпан")
        )
        lowered = text.lower()
        assert "технической" not in lowered
        assert "техническая" not in lowered
        assert "попробуйте позже" not in lowered
        assert "повторите" not in lowered
        assert "переформулируйте" in lowered

    def test_plan_exhausted_answer_cause_and_no_sql(self) -> None:
        service = _ScriptedDegradeService("отказ")
        node = make_degrade_node(service)
        updated = node(self._state(route_flags={"plan_joins_repeat": True}))
        answer = updated[FINAL_ANSWER_KEY]
        assert answer["cause"] == "plan_exhausted"
        assert answer["sql"] is None  # S9: SQL несостоявшейся выборки не показывается

    def test_flag_literals_parity_with_routing_s34(self) -> None:
        # Прецедент TestDegradeNode.test_flag_literals_parity_with_routing:
        # литералы degrade_node совпадают с routing (переименование молча не пройдёт)
        from text_to_sql_agent.application.services.degrade_node import (
            _PLAN_REPEAT_FLAG,
            _REPLAN_FLAG,
        )
        from text_to_sql_agent.orchestration.routing import (
            FLAG_PLAN_JOINS_REPEAT,
            FLAG_RETRY_PLAN_JOINS,
        )

        assert _PLAN_REPEAT_FLAG == FLAG_PLAN_JOINS_REPEAT
        assert _REPLAN_FLAG == FLAG_RETRY_PLAN_JOINS


# --- S11006: целевой interpret / degrade / budget_stop (D-065 R3–R5) ---


State = dict

_TARGET_SQL = "SELECT id FROM orders"


def _target_settings(tmp_path: Path, *, max_llm_calls: int = 10) -> Settings:
    return Settings(
        _env_file=None,
        llm_api_key=SecretStr("sk-test"),
        model_cheap="cheap",
        model_mid="mid",
        model_strong="strong",
        budget_per_request_rub=2.0,
        model_cheap_price_in=0,
        model_cheap_price_out=0,
        model_mid_price_in=0,
        model_mid_price_out=0,
        model_strong_price_in=0,
        model_strong_price_out=0,
        embedding_model="embed-1",
        postgres_dsn=SecretStr("postgresql://postgres:pw@127.0.0.1:5432/agent"),
        business_postgres_dsn=SecretStr("postgresql://postgres:pw@127.0.0.1:5433/business"),
        agent_ro_dsn=SecretStr("postgresql://agent_ro:pw@127.0.0.1:5433/business"),
        agent_trace_dsn=SecretStr("postgresql://agent_trace:pw@127.0.0.1:5432/agent"),
        valkey_url="redis://127.0.0.1:6379/0",
        neo4j_uri="bolt://127.0.0.1:7687",
        neo4j_user="neo4j",
        neo4j_password=SecretStr("pw"),
        agent_ro_password=SecretStr("agent_ro"),
        agent_planner_password=SecretStr("agent_planner"),
        agent_trace_password=SecretStr("agent_trace"),
        registry_writer_password=SecretStr("registry_writer"),
        trace_jsonl_path=tmp_path / "trace-target.jsonl",
        trace_db_enabled=False,
        fsm_max_llm_calls=max_llm_calls,
    )


class _SpentGuard:
    def __init__(self, spent: float = 0.6, remaining: float = 1.4) -> None:
        self._spent = spent
        self._remaining = remaining

    def spent_rub(self) -> float:
        return self._spent

    def remaining_rub(self) -> float:
        return self._remaining

    def reset(self) -> None:
        pass


def _target_compact(row_count: int = 1, *, truncated: bool = False) -> ResultCompact:
    return ResultCompact(row_count=row_count, sample=[], truncated=truncated)


def _target_artifact(
    sql: str = _TARGET_SQL, *, row_count: int = 1, truncated: bool = False
) -> SolveArtifact:
    return SolveArtifact(
        validated_sql=sql,
        join_plan=JoinPlan(tables=["orders"], edges=[], graph_version=1),
        execution=SolveExecution(
            sql=sql,
            row_count=row_count,
            truncated=truncated,
            compact=_target_compact(row_count, truncated=truncated),
        ),
    )


def _target_runtime(
    tmp_path: Path,
    llm: ReactScriptedLLM,
    *,
    guard: _SpentGuard | None = None,
    cap: int = 10,
    permission_store: FakePermissionStore | None = None,
):
    from langgraph.checkpoint.memory import MemorySaver

    tracer = RecordingTracer()
    runtime = build_target_fsm(
        settings=_target_settings(tmp_path, max_llm_calls=cap),
        permission_store=permission_store or FakePermissionStore(),
        snapshot_store=FakeSnapshotStore(make_schema_snapshot()),
        vector_store=FakeVectorStore(),
        graph_store=FakeGraphStore(),
        executor=FakeExecutor(),
        llm=llm,
        budget_guard=guard or _SpentGuard(),
        tracer=tracer,
        checkpointer=MemorySaver(),
    )
    return runtime, tracer


def _invoke_target(runtime, **extra):
    state = initial_state("Сколько заказов?", "analyst", trace_id="t-1")
    state.update(extra)
    return runtime.app.invoke(
        state,
        config={"configurable": {"thread_id": "thread-target"}, "recursion_limit": 60},
    )


class TestTargetInterpret:
    """S11006/R3: гейт finish и детерминированный payload интерпретации."""

    def test_interpret_rejects_missing_finish_and_routes_to_fail(self) -> None:
        node = make_interpret_node()
        state = {"solve": SolveState(), "budget_used": {"rub": 0.0}}
        updates = node(state)
        assert updates["final_answer"] is None
        assert updates["error"]["class"] == INTERPRET_WITHOUT_FINISH_CLASS
        assert route_target_interpret({**state, **updates}) == "terminal_fail"

    def test_interpret_rejects_finish_without_artifact(self) -> None:
        node = make_interpret_node()
        final = SolveFinal(summary="итог", sql=_TARGET_SQL, row_count=1)
        state = {"solve": SolveState(final=final, artifact=None), "budget_used": {"rub": 0.0}}
        updates = node(state)
        assert updates["final_answer"] is None
        assert route_target_interpret({**state, **updates}) == "terminal_fail"

    def test_interpret_rejects_stale_finish_sql(self) -> None:
        node = make_interpret_node()
        final = SolveFinal(summary="итог", sql="SELECT total FROM orders", row_count=1)
        state = {
            "solve": SolveState(final=final, artifact=_target_artifact()),
            "budget_used": {"rub": 0.0},
        }
        updates = node(state)
        assert updates["final_answer"] is None
        assert route_target_interpret({**state, **updates}) == "terminal_fail"

    def test_interpret_sanitizes_control_and_format_chars(self) -> None:
        node = make_interpret_node()
        final = SolveFinal(
            summary="\x1b[31mНайдено\x1b[0m\u202e \x00 два заказа.",
            sql=_TARGET_SQL,
            row_count=2,
        )
        state = {
            "solve": SolveState(final=final, artifact=_target_artifact(row_count=2)),
            "budget_used": {"rub": 0.1},
        }
        updates = node(state)
        answer = updates["final_answer"]
        assert answer is not None
        assert answer["text"] == "Найдено два заказа."
        for forbidden in ("\x1b", "\u202e", "\x00"):
            assert forbidden not in answer["text"]
        assert route_target_interpret({**state, **updates}) == "terminal_done"

    def test_interpret_internal_marker_summary_falls_back_to_safe_text(self) -> None:
        node = make_interpret_node()
        final = SolveFinal(
            summary="Через execute_query получено 2 строки.", sql=_TARGET_SQL, row_count=2
        )
        state = {
            "solve": SolveState(final=final, artifact=_target_artifact(row_count=2)),
            "budget_used": {"rub": 0.1},
        }
        updates = node(state)
        answer = updates["final_answer"]
        assert answer is not None
        assert answer["text"] == INTERPRET_FALLBACK_TEXT_TEMPLATE.format(row_count=2)
        assert "execute_query" not in answer["text"]
        assert route_target_interpret({**state, **updates}) == "terminal_done"

    def test_interpret_rejects_mismatched_execution_facts(self) -> None:
        node = make_interpret_node()
        final = SolveFinal(summary="итог", sql=_TARGET_SQL, row_count=5)
        state = {
            "solve": SolveState(final=final, artifact=_target_artifact(row_count=1)),
            "budget_used": {"rub": 0.0},
        }
        updates = node(state)
        assert updates["final_answer"] is None
        assert route_target_interpret({**state, **updates}) == "terminal_fail"

    def test_interpret_builds_payload_from_finish_and_cost(self) -> None:
        node = make_interpret_node()
        final = SolveFinal(summary="  Найдено   два заказа.\n", sql=_TARGET_SQL, row_count=2)
        state = {
            "solve": SolveState(final=final, artifact=_target_artifact(row_count=2)),
            "budget_used": {"rub": 0.4},
            "assumptions": [{"text": "период — 2025 год"}],
        }
        updates = node(state)
        answer = updates["final_answer"]
        assert answer is not None
        assert answer["text"] == "Найдено два заказа."
        assert answer["sql"] == _TARGET_SQL
        assert answer["row_count"] == 2
        assert answer["incomplete"] is False
        assert answer["cost_rub"] == 0.4
        assert answer["assumptions"] == [{"text": "период — 2025 год"}]
        assert route_target_interpret({**state, **updates}) == "terminal_done"


class TestTargetTerminals:
    """S11006/R4–R5: cost writer, безопасные тексты degrade/budget_stop."""

    def test_cost_writer_reads_budget_guard_spent(self, tmp_path) -> None:
        llm = ReactScriptedLLM(
            [
                tool_response("validate_sql", {"sql": _TARGET_SQL}),
                tool_response("execute_query", {"sql": _TARGET_SQL}),
                tool_response("finish", {"summary": "итог"}),
            ]
        )
        runtime, _tracer = _target_runtime(tmp_path, llm, guard=_SpentGuard(spent=0.6))
        result = _invoke_target(runtime)
        assert result["outcome"] == "done"
        assert result["budget_used"] == {"llm_calls": 3, "rub": 0.6}
        assert result["final_answer"]["cost_rub"] == 0.6

    def test_acl_degrade_uses_safe_rights_text(self, tmp_path) -> None:
        llm = ReactScriptedLLM([tool_response("validate_sql", {"sql": "SELECT id FROM customers"})])
        store = FakePermissionStore(
            tables={"orders": ("*",)}, catalog=frozenset({"orders", "customers"})
        )
        runtime, _tracer = _target_runtime(tmp_path, llm, permission_store=store)
        result = _invoke_target(runtime)
        assert result["outcome"] == "degrade"
        answer = result["final_answer"]
        assert answer["text"] == DEGRADE_TEXT_RIGHTS
        assert answer["cause"] == DEGRADE_CAUSE_RIGHTS
        assert answer["sql"] is None
        for leak in ("customers", "orders"):
            assert leak not in answer["text"]

    def test_m1_exhaustion_degrade_uses_safe_technical_text(self, tmp_path) -> None:
        llm = ReactScriptedLLM([text_response(), text_response(), text_response()])
        runtime, _tracer = _target_runtime(tmp_path, llm)
        result = _invoke_target(runtime)
        assert result["outcome"] == "degrade"
        answer = result["final_answer"]
        assert answer["text"] == DEGRADE_TEXT_TECHNICAL
        assert answer["cause"] == "technical"
        assert answer["sql"] is None

    def test_budget_stop_sets_incomplete_and_safe_text(self, tmp_path) -> None:
        llm = ReactScriptedLLM([tool_response("inspect_schema", {"tables": ["orders"]})])
        runtime, _tracer = _target_runtime(tmp_path, llm, cap=1)
        result = _invoke_target(runtime)
        assert result["outcome"] == "budget_stop"
        assert result["incomplete"] is True
        answer = result["final_answer"]
        assert answer["text"] == BUDGET_STOP_TEXT
        assert answer["incomplete"] is True
        assert answer["cause"] == BUDGET_STOP_CAUSE
        assert answer["sql"] is None


class TestTargetInterpretEdgeCases:
    """BL-106: граничные ветки санитизации/гейта interpret."""

    def test_english_finished_is_not_internal_finish_marker(self) -> None:
        node = make_interpret_node()
        final = SolveFinal(summary="The query finished: 1 row.", sql=_TARGET_SQL, row_count=1)
        state = {
            "solve": SolveState(final=final, artifact=_target_artifact(row_count=1)),
            "budget_used": {"rub": 0.0},
        }
        updates = node(state)
        assert updates["final_answer"]["text"] == "The query finished: 1 row."
        assert route_target_interpret({**state, **updates}) == "terminal_done"

    def test_osc_escape_sequence_removed_cleanly(self) -> None:
        node = make_interpret_node()
        final = SolveFinal(summary="\x1b]0;title\x07Найдено", sql=_TARGET_SQL, row_count=1)
        state = {
            "solve": SolveState(final=final, artifact=_target_artifact(row_count=1)),
            "budget_used": {"rub": 0.0},
        }
        updates = node(state)
        assert updates["final_answer"]["text"] == "Найдено"
        assert "title" not in updates["final_answer"]["text"]

    def test_empty_after_sanitization_falls_back(self) -> None:
        node = make_interpret_node()
        final = SolveFinal(summary="\x00\u202e", sql=_TARGET_SQL, row_count=1)
        state = {
            "solve": SolveState(final=final, artifact=_target_artifact(row_count=1)),
            "budget_used": {"rub": 0.0},
        }
        updates = node(state)
        assert updates["final_answer"]["text"] == INTERPRET_FALLBACK_TEXT_TEMPLATE.format(
            row_count=1
        )
        assert route_target_interpret({**state, **updates}) == "terminal_done"

    def test_interpret_rejects_mismatched_truncated_flag(self) -> None:
        node = make_interpret_node()
        final = SolveFinal(
            summary="обрезано", sql=_TARGET_SQL, row_count=1, truncated=True, incomplete=True
        )
        state = {
            "solve": SolveState(final=final, artifact=_target_artifact(row_count=1)),
            "budget_used": {"rub": 0.0},
        }
        updates = node(state)
        assert updates["final_answer"] is None
        assert route_target_interpret({**state, **updates}) == "terminal_fail"

    def test_interpret_rejects_mismatched_incomplete_flag(self) -> None:
        node = make_interpret_node()
        final = SolveFinal(summary="неполно", sql=_TARGET_SQL, row_count=1, incomplete=True)
        state = {
            "solve": SolveState(final=final, artifact=_target_artifact(row_count=1)),
            "budget_used": {"rub": 0.0},
        }
        updates = node(state)
        assert updates["final_answer"] is None
        assert route_target_interpret({**state, **updates}) == "terminal_fail"


class TestTargetInterpretS11010:
    """S11010/R1–R2: compact-дисклеймер, guard схемы/DSN, санитизация допущений."""

    def test_truncated_result_adds_disclaimer_and_flags(self) -> None:
        node = make_interpret_node()
        final = SolveFinal(
            summary="Найдено 2 заказа.",
            sql=_TARGET_SQL,
            row_count=2,
            truncated=True,
            incomplete=True,
        )
        state = {
            "solve": SolveState(
                final=final, artifact=_target_artifact(row_count=2, truncated=True)
            ),
            "budget_used": {"rub": 0.0},
        }
        updates = node(state)
        answer = updates["final_answer"]
        assert answer is not None
        note = INTERPRET_INCOMPLETE_NOTE_TEMPLATE.format(row_count=2)
        assert answer["text"] == f"Найдено 2 заказа. {note}"
        assert answer["row_count"] == 2
        assert answer["truncated"] is True
        assert answer["incomplete"] is True
        assert updates["incomplete"] is True
        assert route_target_interpret({**state, **updates}) == "terminal_done"

    def test_schema_mention_in_summary_falls_back_to_safe_text(self) -> None:
        node = make_interpret_node()
        final = SolveFinal(summary="По таблице orders найдено 2.", sql=_TARGET_SQL, row_count=2)
        state = {
            "solve": SolveState(final=final, artifact=_target_artifact(row_count=2)),
            "budget_used": {"rub": 0.0},
            "permissions": {"orders": ["*"]},
        }
        updates = node(state)
        answer = updates["final_answer"]
        assert answer is not None
        assert answer["text"] == INTERPRET_FALLBACK_TEXT_TEMPLATE.format(row_count=2)
        assert "orders" not in answer["text"]

    def test_dsn_in_summary_falls_back_to_safe_text(self) -> None:
        node = make_interpret_node()
        final = SolveFinal(
            summary="Подключение postgresql://agent:pw@db:5432/business выполнено.",
            sql=_TARGET_SQL,
            row_count=1,
        )
        state = {
            "solve": SolveState(final=final, artifact=_target_artifact(row_count=1)),
            "budget_used": {"rub": 0.0},
        }
        updates = node(state)
        answer = updates["final_answer"]
        assert answer is not None
        assert answer["text"] == INTERPRET_FALLBACK_TEXT_TEMPLATE.format(row_count=1)
        assert "postgresql" not in answer["text"]

    def test_assumptions_are_sanitized_in_answer(self) -> None:
        node = make_interpret_node()
        final = SolveFinal(summary="Итог.", sql=_TARGET_SQL, row_count=1)
        state = {
            "solve": SolveState(final=final, artifact=_target_artifact(row_count=1)),
            "budget_used": {"rub": 0.0},
            "assumptions": [
                {"source": "user_answer", "text": "\x1b[31m2025\x1b[0m год"},
            ],
        }
        updates = node(state)
        answer = updates["final_answer"]
        assert answer is not None
        assert answer["assumptions"] == [{"source": "user_answer", "text": "2025 год"}]

    def test_interpret_rejects_execution_without_compact(self) -> None:
        node = make_interpret_node()
        artifact = SolveArtifact(
            validated_sql=_TARGET_SQL,
            join_plan=JoinPlan(tables=["orders"], edges=[], graph_version=1),
            execution=SolveExecution(sql=_TARGET_SQL, row_count=1),
        )
        final = SolveFinal(summary="итог", sql=_TARGET_SQL, row_count=1)
        state = {
            "solve": SolveState(final=final, artifact=artifact),
            "budget_used": {"rub": 0.0},
        }
        updates = node(state)
        assert updates["final_answer"] is None
        assert updates["error"]["class"] == INTERPRET_WITHOUT_FINISH_CLASS
        assert route_target_interpret({**state, **updates}) == "terminal_fail"

    def test_history_payload_final_is_not_trusted(self) -> None:
        from text_to_sql_agent.domain.solve import ToolObservation

        node = make_interpret_node()
        history = [
            ToolObservation.success(
                "finish", {"final": {"summary": "из истории", "row_count": 999}}
            )
        ]
        state = {
            "solve": SolveState(history=history),
            "budget_used": {"rub": 0.0},
        }
        updates = node(state)
        assert updates["final_answer"] is None
        assert route_target_interpret({**state, **updates}) == "terminal_fail"
