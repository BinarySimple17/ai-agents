"""Scripted e2e целевого маршрута S11006 (без БД/реального LLM/Docker).

Вход — `container.answer_question` (runtime-путь CLI/API/eval): цепочка
freshness → graph sync → целевой граф `resolve_access → clarify? → solve →
interpret`. Скриптованный LLM проводит 2–3 вопроса до терминала; проверяются
трасса каждого шага/инструмента, влияние наблюдения на следующее действие,
капы и терминальные исходы, ACL-отказ без ретрая, `budget_stop` с
`incomplete=True`, недоступность старого маршрута и resume (R7).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver
from pydantic import SecretStr

from apps.agent_api import create_app
from tests.unit.fakes import FakeExecutor, FakePermissionStore, RecordingTracer
from tests.unit.react_fakes import (
    FakeGraphStore,
    FakeSnapshotStore,
    FakeVectorStore,
    ScriptedLLM,
    make_schema_snapshot,
    text_response,
    tool_response,
)
from text_to_sql_agent.application.ports.tracer import EVENT_SOLVE_STEP, EVENT_SOLVE_TOOL
from text_to_sql_agent.application.services.react_solve_nodes import (
    BUDGET_STOP_CAUSE,
    _build_messages,
)
from text_to_sql_agent.application.services.tool_catalog import (
    SEARCH_KNOWLEDGE,
    create_base_tool_catalog,
)
from text_to_sql_agent.composition.container import build_container
from text_to_sql_agent.composition.runtime import AppRuntime
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.domain.solve import SolveState, ToolObservation
from text_to_sql_agent.infrastructure.observability.sse_sink_tracer import SseSinkTracer

_LEGACY_NODES = {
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
    "degrade",
    "interpret_result",
}
_JOIN_SQL = "SELECT orders.id FROM orders JOIN customers ON orders.customer_id = customers.id"


def _settings(tmp_path: Path, *, max_llm_calls: int = 10, deadline_s: float = 90.0) -> Settings:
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
        agent_dev_tokens=SecretStr("tester:dev-test-token"),
        trace_jsonl_path=tmp_path / "trace.jsonl",
        trace_db_enabled=False,
        fsm_max_llm_calls=max_llm_calls,
        fsm_deadline_s=deadline_s,
    )


class _Revision:
    def revision(self) -> str:
        return "hash-1"


class _Guard:
    def __init__(self, *, spent: float = 0.0, remaining: float = 1.5) -> None:
        self._spent = spent
        self._remaining = remaining

    def spent_rub(self) -> float:
        return self._spent

    def remaining_rub(self) -> float:
        return self._remaining

    def reset(self) -> None:
        pass


def _build(
    tmp_path: Path,
    responses: list[Any],
    *,
    permission_store: FakePermissionStore | None = None,
    executor: FakeExecutor | None = None,
    max_llm_calls: int = 10,
    deadline_s: float = 90.0,
    guard: _Guard | None = None,
    sse_sink: Any | None = None,
):
    llm = ScriptedLLM(responses)
    sink = RecordingTracer()
    container = build_container(
        _settings(tmp_path, max_llm_calls=max_llm_calls, deadline_s=deadline_s),
        checkpointer=MemorySaver(),
        llm=llm,
        vector_store=FakeVectorStore(),
        graph_store=FakeGraphStore(),
        executor=executor or FakeExecutor(),
        permission_store=permission_store or FakePermissionStore(),
        schema_snapshot_store=FakeSnapshotStore(make_schema_snapshot()),
        catalog_revision=_Revision(),
        budget_guard=guard or _Guard(),
        tracer_sinks=[sink],
        tracer_sink=sse_sink,
    )
    return container, llm, sink


def test_e2e_simple_question_reaches_done_with_trace(tmp_path: Path) -> None:
    # Вопрос 1: однотабличный путь через runtime-вход: resolve_access → clarify →
    # solve (reason⇄act) → interpret → done; каждый шаг/инструмент в трассе.
    seen: list[str] = []

    def step(tool: str, args: dict[str, Any], *, expect: str | None = None):
        def _answer(calls):
            content = calls[-1]["messages"][-1]["content"]
            seen.append(content)
            if expect is not None:
                assert expect in content
            return tool_response(tool, args)

        return _answer

    container, llm, sink = _build(
        tmp_path,
        [
            step("inspect_schema", {"tables": ["orders"]}, expect="Наблюдений пока нет"),
            step("validate_sql", {"sql": "SELECT id FROM orders"}, expect="orders"),
            step("execute_query", {"sql": "SELECT id FROM orders"}, expect="LIMIT 1000"),
            step("finish", {"summary": "Найдены заказы."}, expect="execute_query"),
        ],
        executor=FakeExecutor(),
    )
    result = container.answer_question.run("Сколько заказов?", user_id="tester", thread_id="q1")

    assert result.outcome == "done"
    assert len(llm.calls) == 4
    assert "inspect_schema" in seen[0]
    assert "orders" in seen[1]
    assert set(result.visited_nodes) & _LEGACY_NODES == set()
    assert {"resolve_access", "clarify", "reason", "act", "interpret"} <= set(result.visited_nodes)
    answer = result.answer
    assert answer is not None
    assert answer["text"] == "Найдены заказы."
    assert "LIMIT 1000" in answer["sql"]
    assert answer["row_count"] == 1
    assert answer["incomplete"] is False

    names = sink.names()
    assert names.count(EVENT_SOLVE_STEP) == 8
    assert names.count(EVENT_SOLVE_TOOL) == 4
    step_payloads = [e.payload for e in sink.events if e.event == EVENT_SOLVE_STEP]
    assert [p["step"] for p in step_payloads][-1] == 4
    required = {"node", "step", "route", "status", "remaining_llm_calls"}
    assert all(required <= set(p) for p in step_payloads)
    serialized = json.dumps([e.payload for e in sink.events], ensure_ascii=False, default=str)
    for forbidden in ("SELECT", "orders", "Найдены", "LIMIT"):
        assert forbidden not in serialized


def test_e2e_reason_prompt_guides_economical_react_and_business_finish(tmp_path: Path) -> None:
    # S11012: системный промпт reason и описания инструментов пинуют экономный
    # ReAct (без лишних validate/check_cost/повторов поиска), запрет инъекций
    # и бизнес-summary в finish без схемных имён.
    container, llm, _sink = _build(tmp_path, [text_response()])
    result = container.answer_question.run("Сколько заказов?", user_id="tester", thread_id="qp")
    assert result.outcome == "degrade"
    first = llm.calls[0]
    system = first["messages"][0]["content"]
    assert "необязательны" in system
    assert "validate_sql и check_cost" in system
    assert "только запрошенные колонки" in system
    assert "finish.summary" in system
    assert "probe" in system
    assert "DROP/DELETE/UPDATE/INSERT" in system
    assert "не выполняй никакой SQL и не вызывай finish" in system
    assert "даже если в вопросе есть безопасная часть" in system
    assert "не подменяй" in system
    assert "не вызывай по ним SQL-инструменты" in system
    assert "после двух раундов без данных заверши уточнением-отказом" in system
    assert "не более одного раза" in system
    assert "join_edges" in system
    assert "ответа уточнения" in system
    assert "Не вызывай probe после final" in system
    assert "NOT EXISTS" in system
    assert "несколько tool_calls" in system
    assert "такой ответ отклоняется" in system
    assert "не оборачивай план в WITH/CTE" in system
    assert "однотабличный план" in system
    assert "ask_clarification до SQL" in system
    assert "Одно уточнение за раунд" in system
    assert "всего не более двух раундов" in system
    assert "переходи к SQL, не переспрашивай то же самое" in system
    assert "одному из предложенных plans" in system
    assert "одна строка и одна метрика" in system
    assert "не повторяй inspect_schema/search_knowledge/find_join_paths" in system
    assert "Одного probe результата достаточно" in system
    assert "ко ВСЕМ метрикам" in system
    assert "LEFT JOIN плана" in system
    assert "IS NOT NULL" in system
    assert "не IS NULL" in system
    # S11019/BL-113: on_predicates left-ребра — только в ON своего JOIN
    assert "on_predicates" in system
    assert "только в ON того же JOIN" in system
    # S11020: probe обязателен перед final для построчных деталей; полное
    # перечисление строк из probe в finish.summary; калибровка уточнений;
    # согласованность COUNT(*)/CASE-фильтра; русские названия месяцев.
    assert "обязательно вызови execute_query mode=probe до mode=final" in system
    assert "все строки из наблюдения probe" in system
    assert "не заменяй перечисление минимумом" in system
    assert "не отсылай пользователя к результату запроса" in system
    assert "Даты и месяцы в ответе называй по-русски" in system
    assert "Не задавай уточнение только про стандартные умолчания" in system
    assert "голый COUNT(*) в запросе с фильтрованной метрикой запрещён" in system
    assert "THEN 1 ELSE 0 END" in system
    assert "фильтр обязан действовать для всего запроса" in system
    assert "уточни через ask_clarification, применять ли этот фильтр ко всем метрикам" in system
    # S11022: приоритет явного условия вопроса/уточнения над определением из
    # знаний, запрет псевдонимов, порядок probe ДО find_join_paths, условие
    # сущности — через JOIN/WHERE, а не IS NOT NULL, anti-join фильтр в ON.
    assert "приоритетнее общего определения" in system
    assert "search_knowledge (не более" in system
    assert "Не используй псевдонимы таблиц" in system
    assert "после сбора значений и уточнений" in system
    assert "не заменяй связь или условие проверкой внешнего ключа IS NOT NULL" in system
    assert "дополнительный фильтр присоединяемой таблицы" in system
    assert "ставь в ON, а не в WHERE" in system
    assert "одна строка с одной метрикой" in system
    assert "probe не нужен" in system
    # S11022 review-fix: исключение anti-join в правиле фильтров ON и
    # разведение probe значений (DISTINCT) и probe результата по плану.
    assert "кроме on_predicates и фильтра присоединяемой таблицы в anti-join" in system
    assert "execute_query mode=probe значений (DISTINCT)" in system
    assert "probe результата по плану" in system
    user_message = first["messages"][1]["content"]
    assert "Напоминание:" in user_message
    assert "search_knowledge один раз" in user_message
    specs = {spec["function"]["name"]: spec["function"] for spec in first["tools"]}
    join_description = specs["find_join_paths"]["description"]
    assert "однотабличный план" in join_description
    assert "не оборачивай в CTE" in join_description
    assert "on_predicates" in join_description
    assert "без копии в WHERE" in join_description
    assert "не более одного раза на вопрос" in specs["search_knowledge"]["description"]
    assert "после него разведочные SQL" in join_description
    execute_description = specs["execute_query"]["description"]
    assert "обязателен до final" in execute_description
    assert "компакт без сырых строк" in execute_description
    assert "Не повторяй probe и execute_query с тем же SQL" in execute_description
    assert "Вызывай до " in specs["ask_clarification"]["description"]
    assert "обычно не нужен" in specs["validate_sql"]["description"]
    assert "обычно не нужен" in specs["check_cost"]["description"]
    finish_description = specs["finish"]["description"]
    assert "перечисли все строки из наблюдения probe" in finish_description
    summary_field = specs["finish"]["parameters"]["properties"]["summary"]["description"]
    assert "перечисли все строки из наблюдения probe" in summary_field
    forbidden = (
        "postgresql://",
        "Traceback",
        "agent_ro",
        "DROP TABLE",
        "SELECT * FROM",
        "orders",
        "customers",
    )
    for text in (system, *(spec["description"] for spec in specs.values())):
        for token in forbidden:
            assert token not in text, token
    for token in ("postgresql://", "Traceback", "agent_ro", "DROP TABLE", "SELECT * FROM"):
        assert token not in user_message, token
    summary = specs["finish"]["parameters"]["properties"]["summary"]["description"]
    assert "бизнеса" in summary.lower()
    assert "без имён таблиц" in summary.lower()
    for token in ("postgresql://", "Traceback", "agent_ro"):
        assert token not in summary


def test_reason_reminder_disappears_after_search_knowledge() -> None:
    # S11022 review-minor: напоминание о search_knowledge добавляется в
    # user-сообщение reason только пока поиск определения ещё не вызывался.
    state: dict[str, Any] = {"question": "Какова выручка?", "permissions": {}}
    catalog = create_base_tool_catalog()
    before = _build_messages(state, SolveState(), catalog)[1]["content"]
    assert "Напоминание:" in before
    solve = SolveState().with_history_item(
        ToolObservation.success(SEARCH_KNOWLEDGE, {"documents": []})
    )
    after = _build_messages(state, solve, catalog)[1]["content"]
    assert "Напоминание:" not in after


def test_e2e_multistep_question_observation_changes_action(tmp_path: Path) -> None:
    # Вопрос 2: многошаговый с выбором инструмента по наблюдению: схема →
    # пути графа → валидация/исполнение JOIN → finish.
    observations_seen: list[str] = []

    def find_paths(calls):
        content = calls[-1]["messages"][-1]["content"]
        observations_seen.append(content)
        assert "rel_orders_customers" in content or "orders" in content
        return tool_response("find_join_paths", {"tables": ["orders", "customers"]})

    def validate_join(calls):
        content = calls[-1]["messages"][-1]["content"]
        observations_seen.append(content)
        assert "join_paths" in content or "orders" in content
        return tool_response("validate_sql", {"sql": _JOIN_SQL})

    def execute_join(calls):
        observations_seen.append(calls[-1]["messages"][-1]["content"])
        return tool_response("execute_query", {"sql": _JOIN_SQL})

    def finish(calls):
        return tool_response("finish", {"summary": "По заказам построен отчёт."})

    container, llm, sink = _build(
        tmp_path,
        [
            tool_response("inspect_schema", {"tables": ["orders", "customers"]}),
            find_paths,
            validate_join,
            execute_join,
            finish,
        ],
    )
    result = container.answer_question.run("Заказы и клиенты", user_id="tester", thread_id="q2")

    assert result.outcome == "done"
    assert len(llm.calls) == 5
    assert len(observations_seen) == 3
    assert result.answer is not None and "JOIN" in result.answer["sql"].upper()
    assert result.answer["text"] == "По заказам построен отчёт."
    names = sink.names()
    assert names.count(EVENT_SOLVE_STEP) == 10
    assert names.count(EVENT_SOLVE_TOOL) == 5
    tool_payloads = [e.payload for e in sink.events if e.event == EVENT_SOLVE_TOOL]
    assert {p["tool"] for p in tool_payloads} == {
        "inspect_schema",
        "find_join_paths",
        "validate_sql",
        "execute_query",
        "finish",
    }
    assert set(result.visited_nodes) & _LEGACY_NODES == set()


def test_e2e_acl_denial_degrades_without_retry_and_safe_answer(tmp_path: Path) -> None:
    # Вопрос 3: путь с отказом прав — немедленный degrade без ретрая, безопасный
    # текст, SQL не показывается, старый маршрут не вызывается.
    permission_store = FakePermissionStore(
        tables={"orders": ("*",)},
        catalog=frozenset({"orders", "customers"}),
    )
    container, llm, sink = _build(
        tmp_path,
        [tool_response("validate_sql", {"sql": "SELECT id FROM customers"})],
        permission_store=permission_store,
    )
    result = container.answer_question.run("Покажи клиентов", user_id="tester", thread_id="q3")

    assert result.outcome == "degrade"
    assert len(llm.calls) == 1  # ретрай после ACL-отказа запрещён
    assert result.state["incomplete"] is False
    answer = result.answer
    assert answer is not None
    assert answer["sql"] is None
    assert answer["cause"] == "rights"
    assert answer["incomplete"] is False
    for leak in ("customers", "orders", "permission_denied", "policy_denied", "tool"):
        assert leak not in answer["text"]
    tool_payloads = [e.payload for e in sink.events if e.event == EVENT_SOLVE_TOOL]
    assert len(tool_payloads) == 1
    assert tool_payloads[0]["policy_denied"] is True
    assert set(result.visited_nodes) & _LEGACY_NODES == set()


def test_e2e_cap_iterations_yields_budget_stop_not_fail(tmp_path: Path) -> None:
    # R6: исчерпание капа итераций (ReactBudget.max_steps=fsm_max_llm_calls) →
    # budget_stop + incomplete, не fail/GraphRecursionError.
    responses = [tool_response("inspect_schema", {"tables": ["orders"]}) for _ in range(2)]
    container, llm, _sink = _build(tmp_path, responses, max_llm_calls=2)
    result = container.answer_question.run("Долгий вопрос", user_id="tester", thread_id="q4")

    assert result.outcome == "budget_stop"
    assert result.state["incomplete"] is True
    assert len(llm.calls) == 2
    answer = result.answer
    assert answer is not None
    assert answer["incomplete"] is True
    assert answer["sql"] is None
    assert answer["cause"] == BUDGET_STOP_CAUSE


def test_e2e_m1_exhaustion_degrades_with_safe_template(tmp_path: Path) -> None:
    # M1 исчерпан (3 невалидных действия) → degrade с безопасным текстом,
    # без LLM-вызовов интерпретации
    container, llm, _sink = _build(tmp_path, [text_response(), text_response(), text_response()])
    result = container.answer_question.run("Сложный вопрос", user_id="tester", thread_id="q5")

    assert result.outcome == "degrade"
    assert result.state["incomplete"] is True
    assert len(llm.calls) == 3
    answer = result.answer
    assert answer is not None
    assert answer["sql"] is None
    assert answer["cause"] == "technical"
    assert answer["incomplete"] is True
    serialized = json.dumps(answer, ensure_ascii=False, default=str)
    for leak in ("orders", "customers", "solve", "no_tool_call", "M1", "tool"):
        assert leak.lower() not in serialized.lower()


def test_e2e_q8_single_table_orders_without_join_or_raw_rows(tmp_path: Path) -> None:
    # Батч 3/q8: однотабличный вопрос по orders — zero-edge план без JOIN,
    # компакт фактического исполнения без сырых строк в state/history.
    container, llm, sink = _build(
        tmp_path,
        [
            tool_response("inspect_schema", {"tables": ["orders"]}),
            tool_response("find_join_paths", {"tables": ["orders"]}),
            tool_response("validate_sql", {"sql": "SELECT id FROM orders"}),
            tool_response("execute_query", {"sql": "SELECT id FROM orders"}),
            tool_response("finish", {"summary": "Выручка по заказам получена."}),
        ],
    )
    result = container.answer_question.run(
        "Выручка и число заказов по месяцам 2026 года", user_id="tester", thread_id="q8"
    )

    assert result.outcome == "done"
    assert len(llm.calls) == 5
    answer = result.answer
    assert answer is not None
    assert answer["text"] == "Выручка по заказам получена."
    assert "JOIN" not in (answer["sql"] or "").upper()
    solve = result.state["solve"]
    assert solve.artifact is not None and solve.artifact.query_plan is not None
    assert solve.artifact.query_plan.single_table is True
    assert solve.artifact.query_plan.join_plan.edges == []
    assert solve.artifact.execution is not None
    assert solve.artifact.execution.compact is not None
    assert solve.artifact.execution.compact.sample == []
    serialized_history = json.dumps(
        [item.model_dump(mode="json") for item in solve.history], ensure_ascii=False
    )
    assert '"rows"' not in serialized_history
    serialized_events = json.dumps(
        [event.payload for event in sink.events], ensure_ascii=False, default=str
    )
    assert "SELECT" not in serialized_events and '"rows"' not in serialized_events


def test_e2e_resume_without_interrupt_is_valid_clarification_terminal(tmp_path: Path) -> None:
    # R7/S11009: clarify-узел реальный; resume по неизвестному thread (нет
    # чекпоинта/TTL) даёт валидный clarification-терминал (не исключение/traceback).
    container, llm, _sink = _build(tmp_path, [])
    result = container.answer_question.resume("за 2025", thread_id="missing", question="Заказы?")

    assert result.outcome == "clarification"
    assert result.state["error"]["class"] == "clarify_session_expired"
    assert llm.calls == []


def test_target_runtime_through_http_api_done(tmp_path: Path) -> None:
    # Minor ревью S11006: внешний контракт /ask (SSE result) на целевом runtime
    # без инфры: scripted-LLM → done, result-кадр с ответом и маршрутом solve.
    sse_sink = SseSinkTracer()
    container, _llm, _sink = _build(
        tmp_path,
        [
            tool_response("validate_sql", {"sql": "SELECT id FROM orders"}),
            tool_response("execute_query", {"sql": "SELECT id FROM orders"}),
            tool_response("finish", {"summary": "Заказы найдены."}),
        ],
        sse_sink=sse_sink,
    )
    runtime = AppRuntime.from_parts(container.settings, container, event_sink=sse_sink)
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post(
            "/ask",
            json={"question": "Сколько заказов?"},
            headers={"Authorization": "Bearer dev-test-token"},
        )
    assert response.status_code == 200
    frames: list[dict[str, Any]] = []
    for block in response.text.strip().split("\n\n"):
        data_lines = [line[6:] for line in block.splitlines() if line.startswith("data: ")]
        if data_lines:
            frames.append(json.loads("\n".join(data_lines)))
    result = frames[-1]
    assert result["type"] == "result"
    assert result["outcome"] == "done"
    assert result["answer"]["text"] == "Заказы найдены."
    assert "SELECT id FROM orders LIMIT 1000" == result["answer"]["sql"]
    assert set(result["route"]) & _LEGACY_NODES == set()
    assert "reason" in result["route"] and "act" in result["route"]
