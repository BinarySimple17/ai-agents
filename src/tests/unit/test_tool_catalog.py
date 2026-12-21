"""Юнит-тесты каталога инструментов solve и whitelist (S11004, Task 2).

Без БД и без LLM: каталог как единственный реестр имён/схем, отклонение
неизвестных/дубликатов/лишних полей, генерация OpenAI-tool-specs строго из
каталога и неизменяемость набора «на лету».
"""

from __future__ import annotations

import copy
import json

import pytest
from pydantic import BaseModel, ConfigDict, Field

from text_to_sql_agent.application.ports.tool import ToolDefinition
from text_to_sql_agent.application.services.tool_catalog import (
    ASK_CLARIFICATION,
    BASE_SOLVE_TOOLS,
    CHECK_COST,
    EXECUTE_QUERY,
    FIND_JOIN_PATHS,
    FINISH,
    INSPECT_SCHEMA,
    SEARCH_KNOWLEDGE,
    VALIDATE_SQL,
    CheckCostArgs,
    ExecuteQueryArgs,
    FinishArgs,
    SearchKnowledgeArgs,
    ToolArgumentsError,
    ToolCatalog,
    ToolCatalogError,
    UnknownToolError,
    base_tool_definitions,
    create_base_tool_catalog,
)


class _CheckCostArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sql: str = Field(min_length=1)


class _ReservedReasonArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str


def test_base_whitelist_is_exact() -> None:
    assert BASE_SOLVE_TOOLS == (
        "inspect_schema",
        "search_knowledge",
        "find_join_paths",
        "validate_sql",
        "check_cost",
        "execute_query",
        "ask_clarification",
        "finish",
    )
    catalog = create_base_tool_catalog()
    assert catalog.names() == BASE_SOLVE_TOOLS


class TestWhitelist:
    def test_unknown_tool_rejected_and_catalog_unchanged(self) -> None:
        catalog = create_base_tool_catalog()
        definition = ToolDefinition(
            name="drop_table", description="не из whitelist", args_model=_CheckCostArgs
        )
        with pytest.raises(ToolCatalogError):
            catalog.add_tool(definition)
        assert catalog.names() == BASE_SOLVE_TOOLS
        assert catalog.get("drop_table") is None

    def test_duplicate_tool_rejected(self) -> None:
        catalog = create_base_tool_catalog()
        duplicate = base_tool_definitions()[0]
        with pytest.raises(ToolCatalogError):
            catalog.add_tool(duplicate)
        assert catalog.names() == BASE_SOLVE_TOOLS

    def test_empty_whitelist_rejected(self) -> None:
        with pytest.raises(ToolCatalogError):
            ToolCatalog(allowed_tools=())

    def test_constructor_rejects_duplicate_definitions(self) -> None:
        definitions = base_tool_definitions()
        with pytest.raises(ToolCatalogError):
            ToolCatalog(definitions=(definitions[0], definitions[0]))

    def test_definition_with_reserved_reason_field_rejected(self) -> None:
        catalog = ToolCatalog(
            allowed_tools=(*BASE_SOLVE_TOOLS, "reserved_tool"),
            definitions=base_tool_definitions(),
        )
        with pytest.raises(ToolCatalogError):
            catalog.add_tool(
                ToolDefinition(
                    name="reserved_tool",
                    description="не должен пройти",
                    args_model=_ReservedReasonArgs,
                )
            )
        assert "reserved_tool" not in catalog.names()

    def test_extension_via_explicit_whitelist_only(self) -> None:
        # Будущий инструмент батча 3 подключается явным whitelist'ом, не «на лету».
        catalog = ToolCatalog(
            allowed_tools=(*BASE_SOLVE_TOOLS, "custom_tool"),
            definitions=(
                *base_tool_definitions(),
                ToolDefinition(
                    name="custom_tool",
                    description="Пользовательский инструмент расширения",
                    args_model=_CheckCostArgs,
                ),
            ),
        )
        assert catalog.names() == (*BASE_SOLVE_TOOLS, "custom_tool")

    def test_bind_handler_unknown_and_duplicate(self) -> None:
        catalog = create_base_tool_catalog()

        def handler(args: BaseModel, context: object) -> object:  # pragma: no cover
            raise AssertionError("не должен вызываться")

        with pytest.raises(UnknownToolError):
            catalog.bind_handler("missing_tool", handler)  # type: ignore[arg-type]
        catalog.bind_handler(INSPECT_SCHEMA, handler)  # type: ignore[arg-type]
        assert catalog.handler(INSPECT_SCHEMA) is handler
        with pytest.raises(ToolCatalogError):
            catalog.bind_handler(INSPECT_SCHEMA, handler)  # type: ignore[arg-type]


class TestArgumentSchemas:
    @pytest.mark.parametrize(
        ("tool", "arguments"),
        [
            (INSPECT_SCHEMA, {}),
            (INSPECT_SCHEMA, {"tables": ["orders", "customers"]}),
            (SEARCH_KNOWLEDGE, {"query": "выручка"}),
            (SEARCH_KNOWLEDGE, {"query": "выручка", "top_k": 3}),
            (FIND_JOIN_PATHS, {"tables": ["orders", "customers"]}),
            (VALIDATE_SQL, {"sql": "SELECT 1"}),
            (CHECK_COST, {"sql": "SELECT 1"}),
            (EXECUTE_QUERY, {"sql": "SELECT 1"}),
            (EXECUTE_QUERY, {"sql": "SELECT 1", "mode": "probe"}),
            (EXECUTE_QUERY, {"sql": "SELECT 1", "mode": "final"}),
            (ASK_CLARIFICATION, {"question": "За какой период нужны заказы?"}),
            (
                ASK_CLARIFICATION,
                {
                    "question": "За какой период нужны заказы?",
                    "assumptions": ["период — календарный год"],
                },
            ),
            (FINISH, {"summary": "готово"}),
            (FINISH, {"summary": "готово", "sql": "SELECT 1"}),
        ],
    )
    def test_valid_arguments(self, tool: str, arguments: dict) -> None:
        parsed = create_base_tool_catalog().validate_arguments(tool, arguments)
        assert isinstance(parsed, BaseModel)

    @pytest.mark.parametrize(
        ("tool", "arguments"),
        [
            (INSPECT_SCHEMA, {"tables": "orders"}),
            (INSPECT_SCHEMA, {"tables": ["orders"], "schema": "public"}),
            (INSPECT_SCHEMA, {"tables": ["public.orders"]}),
            (INSPECT_SCHEMA, {"tables": ["orders; DROP TABLE orders"]}),
            (INSPECT_SCHEMA, {"tables": ["a b"]}),
            (INSPECT_SCHEMA, {"unknown": 1}),
            (SEARCH_KNOWLEDGE, {}),
            (SEARCH_KNOWLEDGE, {"query": ""}),
            (SEARCH_KNOWLEDGE, {"query": "выручка", "top_k": 0}),
            (SEARCH_KNOWLEDGE, {"query": "выручка", "top_k": 11}),
            (SEARCH_KNOWLEDGE, {"query": "выручка", "extra": 1}),
            (FIND_JOIN_PATHS, {}),
            (FIND_JOIN_PATHS, {"tables": []}),
            (FIND_JOIN_PATHS, {"tables": [""]}),
            (FIND_JOIN_PATHS, {"tables": ["public.orders", "customers"]}),
            (FIND_JOIN_PATHS, {"tables": ["orders; DROP"]}),
            (VALIDATE_SQL, {}),
            (VALIDATE_SQL, {"sql": ""}),
            (VALIDATE_SQL, {"sql": "SELECT 1", "mode": "execute"}),
            (CHECK_COST, {}),
            (CHECK_COST, {"sql": ""}),
            (CHECK_COST, {"sql": "SELECT 1", "analyze": True}),
            (EXECUTE_QUERY, {"sql": "SELECT 1", "limit": 9000}),
            (EXECUTE_QUERY, {"sql": "SELECT 1", "mode": "explain"}),
            (ASK_CLARIFICATION, {}),
            (ASK_CLARIFICATION, {"question": ""}),
            (ASK_CLARIFICATION, {"question": "вопрос", "assumptions": ["a"] * 6}),
            (ASK_CLARIFICATION, {"question": "вопрос", "assumptions": [""]}),
            (ASK_CLARIFICATION, {"question": "вопрос", "tables": ["orders"]}),
            (FINISH, {}),
            (FINISH, {"summary": ""}),
            (FINISH, {"summary": "готово", "answer": "текст"}),
        ],
    )
    def test_invalid_arguments_rejected(self, tool: str, arguments: dict) -> None:
        with pytest.raises(ToolArgumentsError):
            create_base_tool_catalog().validate_arguments(tool, arguments)

    def test_unknown_tool_rejected(self) -> None:
        with pytest.raises(UnknownToolError):
            create_base_tool_catalog().validate_arguments("drop_table", {})

    def test_non_object_arguments_rejected(self) -> None:
        with pytest.raises(ToolArgumentsError):
            create_base_tool_catalog().validate_arguments(VALIDATE_SQL, ["SELECT 1"])  # type: ignore[arg-type]

    def test_error_message_has_no_raw_values(self) -> None:
        with pytest.raises(ToolArgumentsError) as excinfo:
            create_base_tool_catalog().validate_arguments(VALIDATE_SQL, {"sql": 1122334455})
        message = str(excinfo.value)
        assert "sql" in message
        assert "1122334455" not in message

    def test_optional_defaults_materialize(self) -> None:
        catalog = create_base_tool_catalog()
        search = catalog.validate_arguments(SEARCH_KNOWLEDGE, {"query": "выручка"})
        assert isinstance(search, SearchKnowledgeArgs)
        assert search.top_k == 8
        execute = catalog.validate_arguments(EXECUTE_QUERY, {"sql": "SELECT 1"})
        assert isinstance(execute, ExecuteQueryArgs)
        assert execute.mode == "final"
        check = catalog.validate_arguments(CHECK_COST, {"sql": "SELECT 1"})
        assert isinstance(check, CheckCostArgs)
        finish = catalog.validate_arguments(FINISH, {"summary": "готово"})
        assert isinstance(finish, FinishArgs)
        assert finish.sql == ""


class TestToolSpecs:
    def test_specs_generated_from_catalog_with_reason(self) -> None:
        catalog = create_base_tool_catalog()
        specs = catalog.openai_tool_specs()
        assert [spec["function"]["name"] for spec in specs] == list(BASE_SOLVE_TOOLS)
        for spec in specs:
            function = spec["function"]
            assert function["description"]
            parameters = function["parameters"]
            assert parameters["type"] == "object"
            assert parameters["additionalProperties"] is False
            assert "reason" in parameters["properties"]
            assert parameters["required"][0] == "reason"

    def test_finish_and_validate_specs_expose_argument_fields(self) -> None:
        specs = {
            spec["function"]["name"]: spec["function"]["parameters"]
            for spec in create_base_tool_catalog().openai_tool_specs()
        }
        assert set(specs[VALIDATE_SQL]["required"]) == {"reason", "sql"}
        assert {"reason", "summary", "sql"} <= set(specs[FINISH]["properties"])
        assert specs[FINISH]["required"] == ["reason", "summary"]
        assert "tables" in specs[INSPECT_SCHEMA]["properties"]
        assert specs[INSPECT_SCHEMA]["required"] == ["reason"]

    def test_specs_guide_economical_react_and_business_finish_summary(self) -> None:
        # S11012: описания инструментов/аргументов направляют модель к
        # экономному ReAct (без лишних validate/check_cost/повторов поиска)
        # и к бизнес-summary в finish без схемных имён.
        catalog = create_base_tool_catalog()
        functions = {
            spec["function"]["name"]: spec["function"] for spec in catalog.openai_tool_specs()
        }
        summary = functions[FINISH]["parameters"]["properties"]["summary"]
        assert "бизнеса" in summary["description"].lower()
        assert "конкретными числами" in summary["description"].lower()
        assert "необязател" in functions[VALIDATE_SQL]["description"].lower()
        assert "необязател" in functions[CHECK_COST]["description"].lower()
        execute = functions[EXECUTE_QUERY]
        assert "probe" in execute["description"] and "final" in execute["description"]
        assert "probe" in execute["parameters"]["properties"]["mode"]["description"]
        assert "повтор" in functions[SEARCH_KNOWLEDGE]["description"].lower()
        # S11020: probe обязателен до final для названий/категорий/построчных значений
        assert "обязателен до final" in execute["description"]
        assert "обязателен до final" in execute["parameters"]["properties"]["mode"]["description"]
        assert "перечисли все строки из наблюдения probe" in functions[FINISH]["description"]
        assert "перечисли все строки из наблюдения probe" in summary["description"]
        assert "не заменяя их минимумом/максимумом/средним" in summary["description"]

    def test_mutating_returned_spec_does_not_change_catalog(self) -> None:
        catalog = create_base_tool_catalog()
        specs = catalog.openai_tool_specs()
        specs[0]["function"]["name"] = "hijacked"
        specs[0]["function"]["parameters"]["properties"]["injected"] = {"type": "string"}
        fresh = catalog.openai_tool_specs()
        assert fresh[0]["function"]["name"] == BASE_SOLVE_TOOLS[0]
        assert "injected" not in fresh[0]["function"]["parameters"]["properties"]

    def test_extension_tool_spec_is_derived_from_catalog_definition(self) -> None:
        catalog = ToolCatalog(
            allowed_tools=(*BASE_SOLVE_TOOLS, "custom_tool"),
            definitions=(
                *base_tool_definitions(),
                ToolDefinition(
                    name="custom_tool",
                    description="Пользовательский инструмент расширения",
                    args_model=_CheckCostArgs,
                ),
            ),
        )
        specs = catalog.openai_tool_specs()
        custom = specs[-1]["function"]
        assert custom["name"] == "custom_tool"
        assert custom["parameters"]["required"] == ["reason", "sql"]
        assert "sql" in custom["parameters"]["properties"]
        # JSON-сериализуемость specs (контракт ToolSpec порта LLMProvider)
        json.dumps(specs, ensure_ascii=False)

    def test_spec_structure_is_plain_data(self) -> None:
        spec = copy.deepcopy(create_base_tool_catalog().openai_tool_specs()[0])
        assert set(spec) == {"type", "function"}
        assert set(spec["function"]) == {"name", "description", "parameters"}
