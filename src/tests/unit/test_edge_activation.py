"""Герметичные тесты активации ребра (S84/BL-067 3.2; ADR-013 §4a.10).

Проверяем шов composition `EdgeActivator` и разбор кодов отказа DB-гейта:
свежесть S82 fail-closed, события `edge_ci.activated|refused`, отказ канала
`registry_writer` до соединения. Живая БД не нужна — это условие `make check`
без Docker; DB-защита (`ctrl_0007`) проверяется в
`src/tests/integration/test_edge_ci_gate.py`.
"""

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from text_to_sql_agent.application.ports.tracer import (
    EVENT_EDGE_CI_ACTIVATED,
    EVENT_EDGE_CI_REFUSED,
    PAYLOAD_ACTOR,
    PAYLOAD_CODE,
    PAYLOAD_REVIEWED_AT,
    PAYLOAD_VERSION,
)
from text_to_sql_agent.composition.edge_ci import (
    EdgeActivationRefused,
    EdgeActivator,
    EdgeCiGateError,
    build_edge_activator,
)
from text_to_sql_agent.composition.source_freshness import (
    SourceFreshnessReport,
    SourceFreshnessStatus,
)
from text_to_sql_agent.domain.edge_ci import REGISTRY_WRITER_ROLE
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.persistence.pg_edge_activator import (
    EdgeActivationError,
    _refusal_code,
)
from text_to_sql_agent.infrastructure.persistence.source_snapshot_reader import (
    SourceSnapshotReadError,
)

_WRITER_DSN = "postgresql://registry_writer:pw@127.0.0.1:5432/agent"


class FakeTracer:
    def __init__(self) -> None:
        self.events: list[Trace] = []

    def record(self, trace: Trace) -> None:
        self.events.append(trace)


@dataclass
class FakeFreshness:
    status: SourceFreshnessStatus = SourceFreshnessStatus.OK

    def probe(self) -> SourceFreshnessReport:
        return SourceFreshnessReport(status=self.status)


class FakeActivator:
    def __init__(self, result: dict[str, object] | None = None) -> None:
        self.calls: list[str] = []
        self.result = result or {
            "edge_id": "e_demo",
            "status": "active",
            "version": 1,
            "reviewed_at": "2026-12-08T00:00:00+00:00",
        }

    def activate(self, edge_id: str) -> dict[str, object]:
        self.calls.append(edge_id)
        return self.result


class RefusingActivator(FakeActivator):
    def activate(self, edge_id: str) -> dict[str, object]:
        self.calls.append(edge_id)
        raise EdgeActivationRefused("report_not_passing")


def _activator(freshness: FakeFreshness, impl: FakeActivator) -> tuple[EdgeActivator, FakeTracer]:
    tracer = FakeTracer()
    return (
        EdgeActivator(activator=impl, freshness=freshness, tracer=tracer),  # type: ignore[arg-type]
        tracer,
    )


def test_activation_emits_event_and_keeps_version() -> None:
    impl = FakeActivator()
    activator, tracer = _activator(FakeFreshness(), impl)
    record = activator.activate("e_demo")

    assert impl.calls == ["e_demo"]
    assert record["version"] == 1  # активация версию не инкрементирует (W1)
    event = tracer.events[-1]
    assert event.event == EVENT_EDGE_CI_ACTIVATED
    assert event.payload[PAYLOAD_VERSION] == 1
    assert event.payload[PAYLOAD_ACTOR] == REGISTRY_WRITER_ROLE
    assert event.payload[PAYLOAD_REVIEWED_AT] == record["reviewed_at"]


@pytest.mark.parametrize(
    "status",
    [
        SourceFreshnessStatus.STALE,
        SourceFreshnessStatus.UNKNOWN,
        SourceFreshnessStatus.UNAVAILABLE,
    ],
)
def test_activation_requires_ok_freshness(status: SourceFreshnessStatus) -> None:
    """Fail-closed: любая не-ok свежесть — отказ до канала записи (R1)."""
    impl = FakeActivator()
    activator, tracer = _activator(FakeFreshness(status), impl)

    with pytest.raises(EdgeActivationRefused) as exc:
        activator.activate("e_demo")

    assert exc.value.code == f"freshness_{status.value}"
    assert impl.calls == []  # до функции активации не дошли
    assert tracer.events[-1].event == EVENT_EDGE_CI_REFUSED
    assert tracer.events[-1].payload[PAYLOAD_CODE] == f"freshness_{status.value}"


class ExplodingFreshness:
    """Проба падает ожидаемо (сеть/чтение снимка): CLI не печатает трассировку psycopg."""

    def probe(self) -> SourceFreshnessReport:
        raise SourceSnapshotReadError("probe boom")


class DefectiveFreshness:
    """Дефект кода после правки порта: AttributeError не превращается в отказ (BL-106)."""

    def probe(self) -> SourceFreshnessReport:
        raise AttributeError("port renamed")


def test_probe_failure_is_refused_not_traceback() -> None:
    impl = FakeActivator()
    tracer = FakeTracer()
    activator = EdgeActivator(
        activator=impl,
        freshness=ExplodingFreshness(),
        tracer=tracer,  # type: ignore[arg-type]
    )
    with pytest.raises(EdgeActivationRefused) as exc:
        activator.activate("e_demo")
    assert exc.value.code == "freshness_unavailable"
    assert impl.calls == []
    assert tracer.events[-1].event == EVENT_EDGE_CI_REFUSED


def test_programming_error_in_probe_propagates() -> None:
    """BL-106(2): не-сетевой дефект пробы падает громко, а не как `unavailable`.

    Суженный `except` не маскирует AttributeError (например, после переименования
    метода порта) под отказ гейта: событие refused не пишется, оператор видит дефект.
    """
    impl = FakeActivator()
    tracer = FakeTracer()
    activator = EdgeActivator(
        activator=impl,
        freshness=DefectiveFreshness(),
        tracer=tracer,  # type: ignore[arg-type]
    )
    with pytest.raises(AttributeError):
        activator.activate("e_demo")
    assert impl.calls == []
    assert tracer.events == []


def test_activation_refusal_is_reported_and_propagated() -> None:
    activator, tracer = _activator(FakeFreshness(), RefusingActivator())
    with pytest.raises(EdgeActivationRefused) as exc:
        activator.activate("e_demo")
    assert exc.value.code == "report_not_passing"
    assert tracer.events[-1].event == EVENT_EDGE_CI_REFUSED


def _settings(dsn: str) -> SimpleNamespace:
    return SimpleNamespace(
        registry_writer_dsn=SecretStr(dsn),
        agent_planner_dsn=SecretStr("postgresql://agent_planner:pw@127.0.0.1:5432/agent"),
        world_schema="public",
        log_format="console",
        trace_jsonl_path=".harness/traces/trace.jsonl",
    )


def test_builder_requires_channel_and_owner_role() -> None:
    with pytest.raises(EdgeCiGateError, match="REGISTRY_WRITER_DSN"):
        build_edge_activator(_settings(""))  # type: ignore[arg-type]
    with pytest.raises(EdgeCiGateError, match="registry_writer"):
        build_edge_activator(_settings("postgresql://postgres:pw@127.0.0.1:5432/agent"))  # type: ignore[arg-type]


def test_builder_accepts_writer_channel_with_injected_parts() -> None:
    impl = FakeActivator()
    activator = build_edge_activator(
        _settings(_WRITER_DSN),  # type: ignore[arg-type]
        activator=impl,  # type: ignore[arg-type]
        freshness=FakeFreshness(),
        tracer=FakeTracer(),
    )
    assert activator.activate("e_demo")["status"] == "active"


def test_refusal_code_parsing() -> None:
    assert _refusal_code("edge_activation_refused: snapshot_stale") == "snapshot_stale"
    assert _refusal_code("edge_guard_refused: правка колонок") == "guard_refused"
    assert _refusal_code("какая-то ошибка БД") == "guard_refused"
    # psycopg дописывает CONTEXT с телом функции — разбор смотрит только RAISE.
    context_message = "edge_activation_refused: no_report\nCONTEXT: PL/pgSQL function"
    assert _refusal_code(context_message) == "no_report"


def test_role_error_is_tool_error_not_refusal() -> None:
    """Сбой роли — exit 2 (EdgeActivationError), не «ребро отклонено»."""
    assert not issubclass(EdgeActivationError, EdgeActivationRefused)


def test_ci_gate_and_activation_are_not_in_answer_path() -> None:
    """S84/Task 4: гейт и активация — операторские команды, не шаг ответа (R5).

    Регресс латентности: импорт гейта в FSM/рантайм вернул бы пробы на источник в
    путь /ask. Проверка — статическая по модулям пути ответа, без запуска графа.
    """
    src = Path(__file__).resolve().parents[2]
    targets: list[Path] = [src / "apps" / "agent_api.py", src / "apps" / "cli.py"]
    targets += list((src / "text_to_sql_agent" / "orchestration").glob("*.py"))
    targets.append(src / "text_to_sql_agent" / "composition" / "runtime.py")
    for path in targets:
        assert path.exists(), path
        text = path.read_text(encoding="utf-8")
        assert "edge_ci" not in text and "edge_activation" not in text, path
