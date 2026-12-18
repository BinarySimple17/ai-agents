"""Юнит-тесты типизированных контрактов solve и парсера действия (S11004, Task 1).

Без БД и без реального LLM: проверяются VO `SolveAction`/`ToolObservation`/
`SolveFinal`, безопасная обрезка наблюдения и явные ошибки парсинга ответа
модели (`LLMResponse.tool_calls`).
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from text_to_sql_agent.application.ports.llm_provider import LLMResponse, ToolCall
from text_to_sql_agent.application.services.solve_action_parser import (
    SolveActionParseError,
    SolveActionParseErrorCode,
    parse_solve_action,
)
from text_to_sql_agent.application.services.tool_catalog import (
    VALIDATE_SQL,
    create_base_tool_catalog,
)
from text_to_sql_agent.domain.solve import (
    MAX_OBSERVATION_MESSAGE_CHARS,
    MAX_OBSERVATION_PAYLOAD_CHARS,
    MAX_REASON_CHARS,
    MAX_SOLVE_SQL_CHARS,
    MAX_SOLVE_SUMMARY_CHARS,
    SolveAction,
    SolveFinal,
    ToolObservation,
    bound_json_value,
)

_COMPACT_JSON_LIMIT = MAX_OBSERVATION_PAYLOAD_CHARS


def _response(*calls: tuple[str, str]) -> LLMResponse:
    return LLMResponse(
        model="test-model",
        tool_calls=[
            ToolCall(id=f"call-{index}", name=name, arguments=arguments)
            for index, (name, arguments) in enumerate(calls)
        ],
    )


class TestSolveAction:
    def test_valid_action_is_trimmed_and_frozen(self) -> None:
        action = SolveAction(reason="  проверяю схему  ", tool=" inspect_schema ", arguments={})
        assert action.reason == "проверяю схему"
        assert action.tool == "inspect_schema"
        with pytest.raises(ValidationError):
            action.tool = "other"  # type: ignore[misc]

    @pytest.mark.parametrize("reason", ["", "   ", "\n\t"])
    def test_empty_reason_rejected(self, reason: str) -> None:
        with pytest.raises(ValidationError):
            SolveAction(reason=reason, tool="inspect_schema")

    def test_too_long_reason_rejected(self) -> None:
        with pytest.raises(ValidationError):
            SolveAction(reason="x" * (MAX_REASON_CHARS + 1), tool="inspect_schema")

    @pytest.mark.parametrize("tool", ["", "   "])
    def test_empty_tool_rejected(self, tool: str) -> None:
        with pytest.raises(ValidationError):
            SolveAction(reason="шаг", tool=tool)

    def test_too_long_tool_rejected(self) -> None:
        with pytest.raises(ValidationError):
            SolveAction(reason="шаг", tool="t" * 65)


class TestToolObservation:
    def test_success_and_failure_factories(self) -> None:
        ok = ToolObservation.success("inspect_schema", {"tables": ["orders"]})
        assert ok.ok is True
        assert ok.tool == "inspect_schema"
        assert ok.payload == {"tables": ["orders"]}
        assert ok.retryable is False and ok.policy_denied is False

        fail = ToolObservation.failure(
            "execute_query",
            error_class="invalid_arguments",
            message="аргументы не соответствуют схеме",
            retryable=True,
        )
        assert fail.ok is False
        assert fail.error_class == "invalid_arguments"
        assert fail.retryable is True
        assert fail.policy_denied is False

    def test_message_is_clamped_to_safe_limit(self) -> None:
        observation = ToolObservation.failure(
            "inspect_schema", error_class="tool_error", message="слово " * 200
        )
        assert observation.message is not None
        assert len(observation.message) <= MAX_OBSERVATION_MESSAGE_CHARS
        assert observation.message.endswith("…")
        assert observation.truncated is True

    def test_short_message_is_not_marked_truncated(self) -> None:
        observation = ToolObservation.failure(
            "inspect_schema", error_class="tool_error", message="короткая ошибка"
        )
        assert observation.truncated is False

    def test_payload_is_truncated_without_breaking_structure(self) -> None:
        payload = {
            "columns": ["id", "name"],
            "rows": [{"name": "x" * 500} for _ in range(100)],
        }
        observation = ToolObservation.success("execute_query", payload)
        assert observation.truncated is True
        assert observation.payload is not None
        assert observation.payload["columns"] == ["id", "name"]
        assert isinstance(observation.payload["rows"], list)
        serialized = json.dumps(observation.payload, ensure_ascii=False, separators=(",", ":"))
        assert len(serialized) <= _COMPACT_JSON_LIMIT
        assert json.loads(serialized) == observation.payload

    def test_small_payload_is_not_marked_truncated(self) -> None:
        observation = ToolObservation.success("inspect_schema", {"tables": ["orders"]})
        assert observation.truncated is False

    def test_non_dict_payload_is_wrapped_and_bounded(self) -> None:
        observation = ToolObservation(
            ok=True,
            tool="inspect_schema",
            payload=["a" * 1000] * 20,  # type: ignore[arg-type]
        )
        assert observation.truncated is True
        assert observation.payload is not None
        assert "value" in observation.payload
        serialized = json.dumps(observation.payload, ensure_ascii=False, separators=(",", ":"))
        assert len(serialized) <= _COMPACT_JSON_LIMIT

    @pytest.mark.parametrize("max_chars", [1, 2, 3, 10, 50])
    def test_bound_json_value_respects_tiny_budget(self, max_chars: int) -> None:
        bounded, truncated = bound_json_value("длинная строка значения " * 5, max_chars)
        assert truncated is True
        serialized = json.dumps(bounded, ensure_ascii=False, separators=(",", ":"))
        assert len(serialized) <= max_chars


class TestSolveFinal:
    def test_valid_final_normalizes_sql(self) -> None:
        final = SolveFinal(summary="  готово  ", sql="  SELECT 1  ", row_count=3)
        assert final.summary == "готово"
        assert final.sql == "SELECT 1"
        assert final.row_count == 3
        assert final.truncated is False and final.incomplete is False

    def test_empty_summary_rejected(self) -> None:
        with pytest.raises(ValidationError):
            SolveFinal(summary="   ")

    def test_too_long_summary_rejected(self) -> None:
        with pytest.raises(ValidationError):
            SolveFinal(summary="x" * (MAX_SOLVE_SUMMARY_CHARS + 1))

    def test_blank_sql_becomes_none(self) -> None:
        assert SolveFinal(summary="итог", sql="   ").sql is None

    def test_too_long_sql_rejected(self) -> None:
        with pytest.raises(ValidationError):
            SolveFinal(summary="итог", sql="SELECT " + "x" * MAX_SOLVE_SQL_CHARS)

    def test_negative_row_count_rejected(self) -> None:
        with pytest.raises(ValidationError):
            SolveFinal(summary="итог", row_count=-1)


class TestSolveActionParser:
    def test_success_parses_reason_and_arguments(self) -> None:
        catalog = create_base_tool_catalog()
        response = _response(
            (VALIDATE_SQL, json.dumps({"reason": " проверяю запрос ", "sql": "SELECT 1"}))
        )
        action = parse_solve_action(response, catalog)
        assert action.tool == VALIDATE_SQL
        assert action.reason == "проверяю запрос"
        assert action.arguments == {"sql": "SELECT 1"}

    def test_no_tool_call(self) -> None:
        response = LLMResponse(text="просто текст", model="test-model")
        with pytest.raises(SolveActionParseError) as excinfo:
            parse_solve_action(response, create_base_tool_catalog())
        assert excinfo.value.code is SolveActionParseErrorCode.NO_TOOL_CALL

    def test_multiple_tool_calls_rejected(self) -> None:
        response = _response(
            (VALIDATE_SQL, json.dumps({"reason": "a", "sql": "SELECT 1"})),
            (VALIDATE_SQL, json.dumps({"reason": "b", "sql": "SELECT 2"})),
        )
        with pytest.raises(SolveActionParseError) as excinfo:
            parse_solve_action(response, create_base_tool_catalog())
        assert excinfo.value.code is SolveActionParseErrorCode.MULTIPLE_TOOL_CALLS

    @pytest.mark.parametrize("arguments", ["not json", "", "[]", '"string"', "123"])
    def test_invalid_json_or_non_object(self, arguments: str) -> None:
        response = _response((VALIDATE_SQL, arguments))
        with pytest.raises(SolveActionParseError) as excinfo:
            parse_solve_action(response, create_base_tool_catalog())
        assert excinfo.value.code is SolveActionParseErrorCode.INVALID_JSON

    def test_unknown_tool(self) -> None:
        response = _response(("drop_database", json.dumps({"reason": "шаг"})))
        with pytest.raises(SolveActionParseError) as excinfo:
            parse_solve_action(response, create_base_tool_catalog())
        assert excinfo.value.code is SolveActionParseErrorCode.UNKNOWN_TOOL

    @pytest.mark.parametrize(
        "arguments",
        [
            {},
            {"sql": "SELECT 1"},
            {"reason": "   ", "sql": "SELECT 1"},
            {"reason": 42, "sql": "SELECT 1"},
            {"reason": "x" * (MAX_REASON_CHARS + 1), "sql": "SELECT 1"},
        ],
    )
    def test_reason_required_and_bounded(self, arguments: dict) -> None:
        response = _response((VALIDATE_SQL, json.dumps(arguments)))
        with pytest.raises(SolveActionParseError) as excinfo:
            parse_solve_action(response, create_base_tool_catalog())
        assert excinfo.value.code is SolveActionParseErrorCode.INVALID_FIELDS

    def test_extra_unknown_argument_rejected(self) -> None:
        response = _response(
            (
                VALIDATE_SQL,
                json.dumps({"reason": "шаг", "sql": "SELECT 1", "command": "DROP"}),
            )
        )
        with pytest.raises(SolveActionParseError) as excinfo:
            parse_solve_action(response, create_base_tool_catalog())
        assert excinfo.value.code is SolveActionParseErrorCode.INVALID_FIELDS

    def test_missing_required_argument_rejected(self) -> None:
        response = _response((VALIDATE_SQL, json.dumps({"reason": "шаг"})))
        with pytest.raises(SolveActionParseError) as excinfo:
            parse_solve_action(response, create_base_tool_catalog())
        assert excinfo.value.code is SolveActionParseErrorCode.INVALID_FIELDS

    def test_wrong_argument_type_rejected_without_leaking_value(self) -> None:
        response = _response(
            (
                VALIDATE_SQL,
                json.dumps({"reason": "шаг", "sql": 987654321}),
            )
        )
        with pytest.raises(SolveActionParseError) as excinfo:
            parse_solve_action(response, create_base_tool_catalog())
        assert excinfo.value.code is SolveActionParseErrorCode.INVALID_FIELDS
        assert "987654321" not in str(excinfo.value)
