"""Проверка wiring контейнера (S06/S11006): единый целевой runtime-маршрут.

build_container строит реальные компоненты, но ни один не открывает соединений
на сборке (ленивые клиенты/DSN-строки) — тест без сети и БД. S11006/R1/R2/R10:
`fsm_runner` — `LangGraphRunner` над целевым ReAct-графом (`build_target_fsm`)
с тем же checkpointer; старые V5-узлы/сервисы в runtime не собираются;
цепочка freshness→sync→finalizer сохранена; `budget_guard`/инъекции доходят
до целевого контура.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import MemorySaver
from pydantic import SecretStr

from tests.unit.fakes import FakeExecutor, FakePermissionStore, RecordingTracer
from tests.unit.react_fakes import (
    FakeGraphStore,
    FakeSnapshotStore,
    FakeVectorStore,
    ScriptedLLM,
    make_schema_snapshot,
    tool_response,
)
from text_to_sql_agent.application.ports.auth_provider import AuthenticationError
from text_to_sql_agent.application.ports.budget_guard import BudgetGuard
from text_to_sql_agent.application.ports.tracer import EVENT_SOLVE_STEP, EVENT_SOLVE_TOOL
from text_to_sql_agent.application.ports.vector_store import DocKind, KnowledgeDocument
from text_to_sql_agent.composition.container import build_container
from text_to_sql_agent.config.settings import Settings

_DOC = KnowledgeDocument(doc_kind=DocKind.DDL, content="x", model_version="m", source_ref="s")
_VEC = [0.01] * 1024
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


def _mem_ckpt() -> MemorySaver:
    # Юнит-контур без инфры (S00 правило 7): сессии interrupt — MemorySaver;
    # живой Valkey — integration
    return MemorySaver()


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
        trace_jsonl_path=tmp_path / "trace.jsonl",
        trace_db_enabled=False,  # S49: писатель не предмет теста — без строк в append-only
        fsm_max_llm_calls=max_llm_calls,
        fsm_deadline_s=deadline_s,
    )


class _Revision:
    def __init__(self, revision: str = "hash-1") -> None:
        self._revision = revision

    def revision(self) -> str:
        return self._revision


class _SpentBudgetGuard:
    """BudgetGuard с ненулевым расходом — проверка R4 (budget_used/cost_rub)."""

    def __init__(self, *, spent: float = 0.25, cap: float = 2.0) -> None:
        self._spent = spent
        self._cap = cap

    def spent_rub(self) -> float:
        return self._spent

    def remaining_rub(self) -> float:
        return max(0.0, self._cap - self._spent)

    def reset(self) -> None:
        self._spent = 0.0


def _runtime_doubles(
    tmp_path: Path,
    *,
    llm_responses: list[object] | None = None,
    permission_store: FakePermissionStore | None = None,
    budget_guard: object | None = None,
    max_llm_calls: int = 10,
    deadline_s: float = 90.0,
    tracer_sink: RecordingTracer | None = None,
    executor: FakeExecutor | None = None,
):
    settings = _settings(tmp_path, max_llm_calls=max_llm_calls, deadline_s=deadline_s)
    llm = ScriptedLLM(llm_responses or [])
    sink = tracer_sink or RecordingTracer()
    container = build_container(
        settings,
        checkpointer=_mem_ckpt(),
        llm=llm,
        vector_store=FakeVectorStore(),
        graph_store=FakeGraphStore(),
        executor=executor or FakeExecutor(),
        permission_store=permission_store or FakePermissionStore(),
        schema_snapshot_store=FakeSnapshotStore(make_schema_snapshot()),
        catalog_revision=_Revision("hash-1"),
        budget_guard=budget_guard,  # type: ignore[arg-type]
        tracer_sinks=[sink],
    )
    return container, llm, sink


def test_default_container_cannot_write_knowledge(tmp_path) -> None:
    # Runtime-контур (CLI/FSM) не держит сервисный DSN записи в память знаний
    container = build_container(_settings(tmp_path), checkpointer=_mem_ckpt())
    with pytest.raises(RuntimeError, match="write_dsn"):
        container.vector_store.upsert([_DOC], [_VEC])


def test_knowledge_writer_container_has_write_dsn(tmp_path) -> None:
    # Офлайн-индексатор собирает контейнер с write-каналом (make index-knowledge)
    settings = _settings(tmp_path)
    container = build_container(settings, knowledge_writer=True, checkpointer=_mem_ckpt())
    assert (
        container.vector_store._write_dsn  # noqa: SLF001 — инвариант ruling W1
        == settings.postgres_dsn.get_secret_value()
    )


def test_plan_joins_budget_shlew_wired_to_adapter(tmp_path) -> None:
    # Шов бюджета живого демо-потребителя plan_joins (ADR-014:140, D-065 R10)
    container = build_container(_settings(tmp_path), checkpointer=_mem_ckpt())
    assert type(container.plan_joins_service).__name__ == "PlanJoinsService"
    assert container.plan_joins_service._budget_remaining_roubles is not None  # noqa: SLF001
    assert container.plan_joins_service._budget_remaining_roubles() == pytest.approx(2.0)  # noqa: SLF001
    from text_to_sql_agent.application.services.entity_resolver import EntityResolver

    assert isinstance(container.plan_joins_service._entity_resolver, EntityResolver)  # noqa: SLF001
    assert container.plan_joins_service._table_metadata is not None  # noqa: SLF001
    assert container.edge_proposal_store is not None  # очередь заявок собрана (миграция 0009)


def test_budget_guard_wired_as_port_and_into_target_runtime(tmp_path) -> None:
    # S15 ruling R4 + S11006 R4: BudgetGuard — порт (одна точка источника ₽)
    # и он же доходит до целевого ReAct-контура
    container = build_container(_settings(tmp_path), checkpointer=_mem_ckpt())
    assert isinstance(container.budget_guard, BudgetGuard)
    assert container.budget_guard.remaining_rub() == pytest.approx(
        container.settings.budget_per_request_rub
    )
    assert container.budget_guard.spent_rub() == pytest.approx(0.0)  # сборка — без вызовов
    assert (
        container.plan_joins_service._budget_remaining_roubles
        == container.budget_guard.remaining_rub
    )  # noqa: SLF001
    assert container.target_fsm.react.budget_guard is container.budget_guard


def test_build_container_respects_rrf_alpha_dense(tmp_path) -> None:
    # I3 ревью S26: измерительный контур (bench dense-only α=1.0) собирается
    # ТОЛЬКО через build_container — сборка адаптера вне composition запрещена
    container = build_container(_settings(tmp_path), rrf_alpha_dense=1.0)
    assert container.vector_store._rrf_alpha_dense == 1.0  # noqa: SLF001 — инвариант сборки


def test_fsm_runner_wired_from_settings_and_target_graph(tmp_path) -> None:
    # S11006/R1: fsm_runner — LangGraphRunner над целевым графом; старые V5-узлы
    # отсутствуют в графе, старые сервисы не инстанцируются (R10)
    from text_to_sql_agent.application.ports.graph_runner import GraphRunner

    settings = _settings(tmp_path)
    container = build_container(settings, checkpointer=_mem_ckpt())
    assert isinstance(container.fsm_runner, GraphRunner)
    assert container.fsm_runner._deadline_s == settings.fsm_deadline_s  # noqa: SLF001
    assert container.fsm_runner._recursion_limit == settings.fsm_recursion_limit  # noqa: SLF001
    assert container.fsm_runner._app is container.target_fsm.app  # noqa: SLF001
    nodes = set(container.target_fsm.app.get_graph().nodes)
    assert {"resolve_access", "clarify", "solve", "interpret", "terminal_done"} <= nodes
    assert nodes.isdisjoint(_LEGACY_NODES)
    for dead in (
        "clarify_service",
        "diagnose_service",
        "interpret_service",
        "degrade_service",
        "generate_sql_service",
        "validate_sql_service",
    ):
        assert not hasattr(container, dead)
    # Живые не-runtime потребители остаются (демо/eval)
    assert hasattr(container, "plan_joins_service")
    assert hasattr(container, "resolve_access_service")


def test_fsm_llm_cap_and_deadline_wired_into_target_runtime(tmp_path) -> None:
    # D-050/D-053 → S11006: капы целевого ReAct-контура берутся из Settings
    container, _llm, _sink = _runtime_doubles(tmp_path, max_llm_calls=7, deadline_s=12.5)
    react = container.target_fsm.react
    assert react.max_llm_calls == 7
    assert react.deadline_s == 12.5


def test_container_target_happy_path_honors_observation_and_cost(tmp_path) -> None:
    # S11006 Task 1/3: scripted-LLM через container.answer_question (вся цепочка
    # freshness→sync→целевой граф); наблюдение влияет на следующий вызов;
    # cost_rub из BudgetGuard (R4), трасса solve.step/solve.tool, без старых узлов.
    seen: list[str] = []

    def inspect_step(calls):
        seen.append(calls[-1]["messages"][-1]["content"])
        return tool_response("inspect_schema", {"tables": ["orders"]})

    def validate_step(calls):
        seen.append(calls[-1]["messages"][-1]["content"])
        return tool_response("validate_sql", {"sql": "SELECT id FROM orders"})

    def execute_step(calls):
        seen.append(calls[-1]["messages"][-1]["content"])
        return tool_response("execute_query", {"sql": "SELECT id FROM orders"})

    def finish_step(calls):
        seen.append(calls[-1]["messages"][-1]["content"])
        return tool_response("finish", {"summary": "Заказы найдены."})

    guard = _SpentBudgetGuard(spent=0.25)
    container, llm, sink = _runtime_doubles(
        tmp_path,
        llm_responses=[inspect_step, validate_step, execute_step, finish_step],
        budget_guard=guard,
    )
    result = container.answer_question.run("Сколько заказов?", user_id="tester", thread_id="t-1")

    assert result.outcome == "done"
    assert len(llm.calls) == 4
    assert "inspect_schema" in seen[0]
    assert "orders" in seen[1]  # наблюдение inspect_schema попало в следующий reason
    assert "LIMIT 1000" in seen[2]
    assert set(result.visited_nodes) & _LEGACY_NODES == set()
    assert {"resolve_access", "clarify", "reason", "act", "interpret"} <= set(result.visited_nodes)
    answer = result.answer
    assert answer is not None
    assert answer["text"] == "Заказы найдены."
    assert answer["sql"] == "SELECT id FROM orders LIMIT 1000"
    assert answer["cost_rub"] == pytest.approx(0.25)
    assert result.state["budget_used"] == {"llm_calls": 4, "rub": pytest.approx(0.25)}
    names = sink.names()
    assert names.count(EVENT_SOLVE_STEP) == 8  # 4 reason + 4 act
    assert names.count(EVENT_SOLVE_TOOL) == 4
    serialized = json.dumps([e.payload for e in sink.events], ensure_ascii=False, default=str)
    for forbidden in ("SELECT", "orders", "Заказы"):
        assert forbidden not in serialized


def test_fsm_rejects_unknown_user_without_llm_calls(tmp_path) -> None:
    # Fail-closed (ruling R6 ARCH-GATE S05): unknown user_id → rejected до LLM
    container, llm, _sink = _runtime_doubles(
        tmp_path, permission_store=FakePermissionStore(known=False)
    )
    result = container.answer_question.run("Сколько заказов?", user_id="ghost")
    assert result.outcome == "rejected"
    assert llm.calls == []
    assert result.state["budget_used"]["llm_calls"] == 0
    assert result.state["error"]["class"] == "unknown_user"


def test_container_acl_denied_ends_in_degrade_with_safe_answer(tmp_path) -> None:
    # ACL-отказ: немедленный degrade без ретрая; текст безопасный, SQL не показан (S9)
    permission_store = FakePermissionStore(
        tables={"orders": ("*",)},
        catalog=frozenset({"orders", "customers"}),
    )
    container, llm, _sink = _runtime_doubles(
        tmp_path,
        llm_responses=[tool_response("validate_sql", {"sql": "SELECT id FROM customers"})],
        permission_store=permission_store,
    )
    result = container.answer_question.run("Покажи клиентов", user_id="tester")

    assert result.outcome == "degrade"
    assert len(llm.calls) == 1  # ретрая нет
    assert result.state["error"] is not None or result.answer is not None
    answer = result.answer
    assert answer is not None
    assert answer["sql"] is None
    assert answer["cause"] == "rights"
    assert answer["incomplete"] is False
    for leak in ("customers", "orders", "permission_denied", "policy_denied"):
        assert leak not in answer["text"]


def test_budget_stop_guard_sets_incomplete_and_safe_answer(tmp_path) -> None:
    # Кап LLM-вызовов: budget_stop с incomplete=True и безопасным текстом (R5)
    container, _llm, _sink = _runtime_doubles(
        tmp_path,
        llm_responses=[tool_response("inspect_schema", {"tables": ["orders"]})],
        max_llm_calls=1,
    )
    result = container.answer_question.run("Сколько заказов?", user_id="tester")

    assert result.outcome == "budget_stop"
    assert result.state["incomplete"] is True
    answer = result.answer
    assert answer is not None
    assert answer["incomplete"] is True
    assert answer["sql"] is None
    assert "бюджет" in answer["text"].lower()


def test_auth_provider_fail_closed_without_tokens(tmp_path) -> None:
    # AGENT_DEV_TOKENS пуст → DevTokenAuth отклоняет любой токен (ruling R4)
    container = build_container(_settings(tmp_path), checkpointer=_mem_ckpt())
    with pytest.raises(AuthenticationError):
        container.auth_provider.verify("anything")


def test_jwt_provider_without_public_key_is_a_build_error(tmp_path) -> None:
    """I-5 ревью S53: jwt без публичного ключа — отказ, без тихого отката в dev."""
    from text_to_sql_agent.composition.container import _build_auth_provider

    settings = _settings(tmp_path).model_copy(
        update={"auth_provider": "jwt", "auth_jwt_public_key_path": None}
    )
    with pytest.raises(ValueError, match="AUTH_JWT_PUBLIC_KEY_PATH"):
        _build_auth_provider(settings)


def test_container_wires_schema_freshness_into_answer_chain(tmp_path) -> None:
    """S11003/S11006: цепочка answer_question содержит SchemaFreshnessRunner перед FSM.

    R3 ARCH-GATE: FSM → SchemaFreshnessRunner → GraphSyncRunner → TraceFinalizerRunner;
    инъекции снимка/ревизии доходят до обёртки, freshness ведёт к целевому раннеру.
    """
    from text_to_sql_agent.composition.graph_sync_runner import GraphSyncRunner
    from text_to_sql_agent.composition.schema_freshness_runner import SchemaFreshnessRunner

    class _MissingStore:
        def current(self, source_key: str = "pg"):
            return None

        def upsert(self, snapshot) -> bool:
            return False

    store = _MissingStore()
    revision = _Revision("hash")
    container = build_container(
        _settings(tmp_path),
        checkpointer=_mem_ckpt(),
        schema_snapshot_store=store,
        catalog_revision=revision,
    )
    outer = container.answer_question._runner  # noqa: SLF001 — проверка wiring
    assert isinstance(outer, GraphSyncRunner)
    freshness = outer._runner  # noqa: SLF001
    assert isinstance(freshness, SchemaFreshnessRunner)
    assert freshness._runner is container.fsm_runner  # noqa: SLF001
    assert freshness._runner._app is container.target_fsm.app  # noqa: SLF001
    assert freshness._snapshot_store is store  # noqa: SLF001
    assert freshness._catalog_revision is revision  # noqa: SLF001


def test_freshness_fail_stops_before_target_graph(tmp_path) -> None:
    # Fail-closed freshness: stale снимок → терминальный fail, LLM не вызывается
    class _StaleStore:
        def current(self, source_key: str = "pg"):
            return make_schema_snapshot()

        def upsert(self, snapshot) -> bool:
            return False

    container, llm, _sink = _runtime_doubles(tmp_path)
    container = build_container(
        container.settings,
        checkpointer=_mem_ckpt(),
        llm=llm,
        vector_store=FakeVectorStore(),
        graph_store=FakeGraphStore(),
        executor=FakeExecutor(),
        permission_store=FakePermissionStore(),
        schema_snapshot_store=_StaleStore(),
        catalog_revision=_Revision("other-hash"),
        tracer_sinks=[],
    )
    result = container.answer_question.run("Сколько заказов?", user_id="tester")
    assert result.outcome == "fail"
    assert result.state["error"]["class"] == "schema_stale"
    assert llm.calls == []
