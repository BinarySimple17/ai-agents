"""Юнит-тесты VO ResultCompact и целевого интерпретатора/терминалов solve.

V5-узлы compact_result/interpret_result/degrade удалены в S11013; целевой
`interpret` — детерминированный гейт после валидного `finish` (S11006/S11010),
терминалы несут безопасные тексты/cause и честный `incomplete`.
"""

from __future__ import annotations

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
from tests.unit.react_fakes import (
    ScriptedLLM as ReactScriptedLLM,
)
from text_to_sql_agent.application.services.initial_state import initial_state
from text_to_sql_agent.application.services.react_solve_nodes import (
    BUDGET_STOP_CAUSE,
    BUDGET_STOP_TEXT,
    DEGRADE_CAUSE_RIGHTS,
    DEGRADE_TEXT_RIGHTS,
    DEGRADE_TEXT_TECHNICAL,
    INTERPRET_FALLBACK_TEXT_TEMPLATE,
    INTERPRET_INCOMPLETE_NOTE,
    INTERPRET_WITHOUT_FINISH_CLASS,
    make_interpret_node,
)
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

# --- VO ResultCompact (S15) ---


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


# --- Целевой interpret/терминалы (S11006–S11012) ---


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
        assert answer["text"] == f"Найдено 2 заказа. {INTERPRET_INCOMPLETE_NOTE}"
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
