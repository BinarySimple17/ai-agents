"""Юнит-тесты function-calling цикла CLI (ДЗ-02): кап ходов, Observation, деградация.

LLM и executor — моки (S00 правило 7); скриптованный шлюз «громкий»: исчерпанный
сценарий — AssertionError, а не молчаливый повтор.
"""

import json
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from pydantic import SecretStr

from apps.cli import (
    DATA_MARKING,
    DEGRADED_ANSWER,
    EMPTY_RESPONSE_RETRIES,
    MAX_TOOL_CALLS,
    OBSERVATION_MAX_ROWS,
    OBSERVATION_PREVIEW_ROWS,
    SYSTEM_PROMPT,
    UNCONFIRMED_ANSWER_NOTE,
    _render_system_prompt,
    main,
    run_tool_loop,
)
from tests.unit.fakes import (
    UNIT_CTX,
    FakeExecutor,
    FakePermissionStore,
    FakeSchemaGraphStore,
    RecordingTracer,
)
from text_to_sql_agent.application.ports.llm_provider import CircuitOpenError, LLMResponse, ToolCall
from text_to_sql_agent.application.ports.permission_store import RightsUnavailableError
from text_to_sql_agent.application.ports.schema_graph_store import SchemaGraphError
from text_to_sql_agent.application.ports.sql_executor import (
    QueryResult,
    SQLExecutionError,
    SQLFailureClass,
)
from text_to_sql_agent.application.services.run_sql_tool import RunSqlTool
from text_to_sql_agent.application.services.validate_sql_service import ValidateSqlService
from text_to_sql_agent.infrastructure.observability.jsonl_tracer import JsonlTracer
from text_to_sql_agent.infrastructure.persistence.dev_token_auth import DevTokenAuth


class FakeLLM:
    """Скриптованный шлюз: ответы по очереди; параметры вызовов записываются."""

    def __init__(self, script: list[LLMResponse]) -> None:
        self.script = list(script)
        self.calls: list[dict] = []

    def complete(self, role, messages, *, tools=None):  # сигнатура порта LLMProvider
        self.calls.append({"role": role, "messages": messages, "tools": tools})
        assert self.script, "мок-шлюз вызван, но сценарий исчерпан"
        return self.script.pop(0)


class CircuitOpenLLM:
    """Шлюз с открытым breaker: каждый вызов бросает CircuitOpenError."""

    def complete(self, role, messages, *, tools=None):
        raise CircuitOpenError("circuit breaker открыт после серии сбоев шлюза")


def _text(text: str) -> LLMResponse:
    return LLMResponse(text=text, model="fake-1")


def _tool_call(sql: str = "SELECT 1", call_id: str = "call-1") -> LLMResponse:
    arguments = json.dumps({"sql": sql})
    return LLMResponse(
        text=None,
        tool_calls=[ToolCall(id=call_id, name="run_sql", arguments=arguments)],
        model="fake-1",
    )


def _gated_tool(executor: FakeExecutor | None = None) -> RunSqlTool:
    """Тул за рубежом с двойниками мира по умолчанию (S31)."""
    return RunSqlTool(
        executor or FakeExecutor(),
        ValidateSqlService(),
        FakePermissionStore(),
        FakeSchemaGraphStore(),
    )


def _loop(
    llm: FakeLLM,
    executor: FakeExecutor | None = None,
    tracer: object | None = None,
    *,
    permission_store: FakePermissionStore | None = None,
    graph_store: FakeSchemaGraphStore | None = None,
) -> str:
    # S31: тул собирается за рубежом (валидатор/права/рёбра — двойники мира)
    tool = RunSqlTool(
        executor or FakeExecutor(),
        ValidateSqlService(),
        permission_store or FakePermissionStore(),
        graph_store or FakeSchemaGraphStore(),
    )
    return run_tool_loop("вопрос", llm=llm, tool=tool, ctx=UNIT_CTX, tracer=tracer)  # type: ignore[arg-type]


def test_immediate_answer_without_tool() -> None:
    llm = FakeLLM([_text("Готово")])
    assert _loop(llm) == "Готово"
    assert llm.calls[0]["tools"] is not None  # тул предлагается сразу


def test_tool_call_then_final_answer() -> None:
    llm = FakeLLM([_tool_call("SELECT 40 + 2"), _text("Ответ: 42")])
    assert _loop(llm) == "Ответ: 42"
    assert len(llm.calls) == 2
    tool_message = llm.calls[1]["messages"][-1]
    assert tool_message["role"] == "tool"
    assert tool_message["tool_call_id"] == "call-1"
    assert DATA_MARKING in tool_message["content"]


def test_execution_error_returns_to_model_as_observation() -> None:
    # Текст после отказа БД без успешного запроса — не ответ (S99103 F14):
    # виден, но с пометкой «не подтверждён данными» (буферный контур, ДЗ-02)
    executor = FakeExecutor(
        error=SQLExecutionError("БД отклонила запрос (timeout)", SQLFailureClass.TIMEOUT)
    )
    llm = FakeLLM([_tool_call(), _text("Упало по таймауту, упростил")])
    assert _loop(llm, executor) == "Упало по таймауту, упростил\n" + UNCONFIRMED_ANSWER_NOTE
    tool_message = llm.calls[1]["messages"][-1]
    assert "ОШИБКА" in tool_message["content"]
    assert "timeout" in tool_message["content"]


def test_invalid_json_arguments_reported_not_raised() -> None:
    bad_call = LLMResponse(
        text=None,
        tool_calls=[ToolCall(id="call-1", name="run_sql", arguments="не-json")],
        model="fake-1",
    )
    llm = FakeLLM([bad_call, _text("Исправился")])
    assert _loop(llm) == "Исправился"
    assert "ОШИБКА" in llm.calls[1]["messages"][-1]["content"]


def test_unknown_tool_argument_reported_not_raised() -> None:
    bad_call = LLMResponse(
        text=None,
        tool_calls=[
            ToolCall(id="call-1", name="run_sql", arguments=json.dumps({"query": "SELECT 1"}))
        ],
        model="fake-1",
    )
    llm = FakeLLM([bad_call, _text("Исправился")])
    assert _loop(llm) == "Исправился"
    assert "неизвестные аргументы" in llm.calls[1]["messages"][-1]["content"]


def test_cap_exhausted_final_call_without_tools() -> None:
    script = [_tool_call(call_id=f"call-{n}") for n in range(MAX_TOOL_CALLS)]
    script.append(_text("Финал"))
    llm = FakeLLM(script)
    assert _loop(llm) == "Финал"
    assert len(llm.calls) == MAX_TOOL_CALLS + 1
    assert llm.calls[-1]["tools"] is None  # исчерпание → финальный вызов без tools (Q5)


def test_cap_exhausted_final_call_with_tags_degrades() -> None:
    # Наблюдение S13: пост-кап финальный вызов тоже может вернуть теги (тулов нет,
    # а модель ещё хочет запрос) — деградация, не сырые теги пользователю
    script = [_tool_call(call_id=f"call-{n}") for n in range(MAX_TOOL_CALLS)]
    script.append(LLMResponse(text="...</think>\n<tool_call>...</tool_call>", model="fake-1"))
    llm = FakeLLM(script)
    assert _loop(llm) == DEGRADED_ANSWER


def test_empty_response_retried_then_degraded() -> None:
    # EMPTY_RESPONSE_RETRIES = 2: три пустых хода подряд → деградация
    empty = LLMResponse(text=None, model="fake-1")
    llm = FakeLLM([empty, empty, empty])
    assert _loop(llm) == DEGRADED_ANSWER
    assert len(llm.calls) == 1 + 2  # 1 ход + 2 ретрая (в пределах одного хода)


def test_empty_retries_do_not_consume_tool_cap() -> None:
    empty = LLMResponse(text=None, model="fake-1")
    llm = FakeLLM([empty, empty, _tool_call(), _text("Готово")])
    assert _loop(llm) == "Готово"
    assert llm.calls[0]["tools"] is not None
    assert len(llm.calls) == 4


def test_malformed_tool_call_text_retried_not_printed() -> None:
    # Наблюдение S13 (layer-3): reasoning-модель иногда печатает Hermes-теги текстом
    malformed = LLMResponse(
        text="<tool_call>\n<function=run_sql>...</function>\n</tool_call>", model="fake-1"
    )
    llm = FakeLLM([malformed, _text("Готово")])
    assert _loop(llm) == "Готово"  # битый формат не отдаётся пользователю как ответ


def test_malformed_tool_call_thrice_degraded() -> None:
    malformed = LLMResponse(text="<tool_call>\n<function=run_sql>...</tool_call>", model="fake-1")
    llm = FakeLLM([malformed, malformed, malformed])
    assert _loop(llm) == DEGRADED_ANSWER


def test_think_tail_before_tags_still_retried() -> None:
    # Ловушка 6: reasoning приходит в content с `</think>`-хвостом ПЕРЕД тегами
    malformed = LLMResponse(
        text="...порассуждал...</think>\n\n<tool_call>\n<function=run_sql>...</tool_call>",
        model="fake-1",
    )
    llm = FakeLLM([malformed, _text("Готово")])
    assert _loop(llm) == "Готово"


def test_empty_response_then_answer() -> None:
    llm = FakeLLM([LLMResponse(text=None, model="fake-1"), _text("Ок")])
    assert _loop(llm) == "Ок"


def test_observation_rows_capped() -> None:
    many_rows = QueryResult(columns=["n"], rows=[{"n": n} for n in range(1, 26)], row_count=25)
    executor = FakeExecutor(result=many_rows)
    llm = FakeLLM([_tool_call(), _text("Готово")])
    _loop(llm, executor)
    content = llm.calls[1]["messages"][-1]["content"]
    assert f'"shown_rows": {OBSERVATION_MAX_ROWS}' in content
    assert '"row_count": 25' in content


def test_non_json_types_stringified_in_observation() -> None:
    # Регрессия на ревью S13 Critical-2: psycopg отдаёт numeric → Decimal и даты →
    # date — json.dumps без default ронял Observation и весь CLI на обычных колонках
    typed_rows = QueryResult(
        columns=["total", "day"],
        rows=[{"total": Decimal("12.50"), "day": date(2026, 1, 15)}],
        row_count=1,
    )
    executor = FakeExecutor(result=typed_rows)
    llm = FakeLLM([_tool_call(), _text("Готово")])
    _loop(llm, executor)
    content = llm.calls[1]["messages"][-1]["content"]
    assert '"total": "12.50"' in content
    assert '"day": "2026-01-15"' in content


def test_unknown_tool_name_not_dispatched() -> None:
    # Ревью S13 Minor-2: галлюцинированное имя тулa не исполняется молча
    hostile = LLMResponse(
        text=None,
        tool_calls=[ToolCall(id="call-1", name="delete_all", arguments="{}")],
        model="fake-1",
    )
    executor = FakeExecutor()
    llm = FakeLLM([hostile, _text("Готово")])
    assert _loop(llm, executor) == "Готово"
    assert executor.requests == []  # чужой тул не дошёл до канала SQL
    assert "неизвестный тул" in llm.calls[1]["messages"][-1]["content"]


def test_llm_provider_error_degrades_not_traceback() -> None:
    # Регрессия на ревью S13 Important-2: breaker/бюджет/ретраи шлюза — валидный
    # деградация-исход (S00 правило 8), не исключение из CLI
    llm = CircuitOpenLLM()
    tool = _gated_tool()
    answer = run_tool_loop("вопрос", llm=llm, tool=tool, ctx=UNIT_CTX)
    assert "шлюз LLM недоступен" in answer
    assert "circuit breaker" in answer


# --- Рубеж тула (S31 Task 2, аудит A1/E1): denied/инфра — стоп; hallucination — ретрай ---


def test_denied_gate_stops_loop_without_retry() -> None:
    # РЕГРЕССИЯ Critical аудита A1/E1: SQL по чужой таблице не доходит до БД
    # (до S31 тул исполнял любой SQL — дыра второго контура исполнения);
    # R2: контур формулирует отказ сразу — повторов тула нет даже если модель
    # слала бы его снова, финальный вызов БЕЗ тулов
    store = FakePermissionStore(
        {"orders": ("*",), "customers": ("*",)},
        catalog=frozenset({"orders", "customers", "employees"}),
    )
    executor = FakeExecutor()
    tracer = RecordingTracer()
    # Ход 1: denied-вызов; СЦЕНАРИЙ с повторным denied-вызовом оставлен
    # намеренно НЕДОРАБОТАННЫМ — цикл после стопа делает финальный вызов без
    # тулов, и вторым элементом сценария consumes финал (ретрай-путь отсутствует)
    llm = FakeLLM(
        [
            _tool_call("SELECT salary FROM employees"),
            _text("Часть данных вам недоступна"),
        ]
    )
    assert _loop(llm, executor, tracer, permission_store=store) == "Часть данных вам недоступна"
    assert executor.requests == []  # исполнитель (шпион) не вызывался
    assert llm.calls[1]["tools"] is None  # финальный вызов без тулов
    stop_content = llm.calls[1]["messages"][-1]["content"]
    assert "Повторные вызовы run_sql" in stop_content  # STOP-observation в истории
    assert "employees" not in stop_content  # S9: имя чужой таблицы не раскрывается
    degrade = [e for e in tracer.events if e.event == "agent.degrade"]
    assert any("acl_denied" in e.payload["reason"] for e in degrade)


def test_rights_unavailable_stops_loop() -> None:
    # fail-closed: права недоступны — отказ, не «пустой мир молча» (S00-8)
    store = FakePermissionStore(error=RightsUnavailableError("db down"))
    llm = FakeLLM([_tool_call(), _text("Повторите позже")])
    assert _loop(llm, permission_store=store) == "Повторите позже"
    stop_content = llm.calls[1]["messages"][-1]["content"]
    assert "повторить позже" in stop_content


def test_hallucination_issues_reach_model_for_retry() -> None:
    # validate_hallucination — ретрай оправдан: issues в Observation модели
    # (несуществующие имена секретов не раскрывают), контур продолжает цикл;
    # данные не добыты — текст идёт с пометкой F14
    llm = FakeLLM([_tool_call("SELECT pg_sleep(1)"), _text("Исправился")])
    assert _loop(llm) == "Исправился\n" + UNCONFIRMED_ANSWER_NOTE
    content = llm.calls[1]["messages"][-1]["content"]
    assert "pg_sleep" in content
    assert "Исправь SQL" in content


def test_graph_unavailable_stops_loop() -> None:
    # R1: рёбра реестра недоступны — fail-closed graph_unavailable (инвариант
    # «не придумывать связи» не выключается при сбое графа)
    graph = FakeSchemaGraphStore(error=SchemaGraphError("neo4j down"))
    executor = FakeExecutor()
    llm = FakeLLM([_tool_call(), _text("Повторите позже")])
    assert _loop(llm, executor, graph_store=graph) == "Повторите позже"
    assert executor.requests == []  # без сверки реестра SQL не исполняется


# --- события agent.* через порт Tracer (S21 Task 4, BL-004/D-022) ---
def test_events_sequence_tool_call_flow() -> None:
    tracer = RecordingTracer()
    llm = FakeLLM([_tool_call("SELECT 40 + 2"), _text("Ответ: 42")])
    assert _loop(llm, tracer=tracer) == "Ответ: 42"
    assert tracer.names() == [
        "agent.start",
        "agent.round",
        "agent.tool_call",
        "agent.observation",
        "agent.round",
        "agent.answer",
    ]
    start = tracer.events[0].payload
    assert start["question"] == "вопрос"
    assert start["trace_id"] == UNIT_CTX.trace_id  # корреляция §3 observability
    tool_event = tracer.events[2].payload
    assert tool_event["name"] == "run_sql"
    assert tool_event["sql"] == "SELECT 40 + 2"
    obs = tracer.events[3].payload
    assert obs["ok"] is True
    assert obs["columns"] == ["id"]
    assert obs["rows_preview"] == [{"id": 1}]
    assert obs["row_count"] == 1
    assert obs["truncated"] is False
    assert tracer.events[-1].payload["source"] == "text"


def test_observation_event_preview_capped_at_five() -> None:
    # BL-004 (требование владельца): результат строками, но превью ≤5;
    # контекст модели не меняется (OBSERVATION_MAX_ROWS=20 остаётся)
    rows = [{"n": n} for n in range(1, 11)]
    executor = FakeExecutor(result=QueryResult(columns=["n"], rows=rows, row_count=10))
    tracer = RecordingTracer()
    llm = FakeLLM([_tool_call(), _text("Готово")])
    _loop(llm, executor, tracer)
    obs = tracer.events[3].payload
    assert len(obs["rows_preview"]) == OBSERVATION_PREVIEW_ROWS
    assert obs["row_count"] == 10


def test_observation_error_event_carries_class() -> None:
    executor = FakeExecutor(
        error=SQLExecutionError("БД отклонила запрос (timeout)", SQLFailureClass.TIMEOUT)
    )
    tracer = RecordingTracer()
    llm = FakeLLM([_tool_call(), _text("Готово")])
    _loop(llm, executor, tracer)
    obs = tracer.events[3].payload
    assert obs["ok"] is False
    assert obs["error_class"] == "timeout"
    assert "timeout" in obs["error"]


def test_events_empty_retry_and_degrade() -> None:
    empty = LLMResponse(text=None, model="fake-1")
    tracer = RecordingTracer()
    llm = FakeLLM([empty, empty, empty])
    assert _loop(llm, tracer=tracer) == DEGRADED_ANSWER
    assert tracer.names().count("agent.empty_retry") == EMPTY_RESPONSE_RETRIES
    assert tracer.names()[-1] == "agent.degrade"


def test_events_cap_exhausted_and_final_no_tools() -> None:
    tracer = RecordingTracer()
    script = [_tool_call(call_id=f"call-{n}") for n in range(MAX_TOOL_CALLS)]
    script.append(_text("Финал"))
    llm = FakeLLM(script)
    assert _loop(llm, tracer=tracer) == "Финал"
    names = tracer.names()
    assert names.count("agent.tool_call") == MAX_TOOL_CALLS
    assert "agent.cap_exhausted" in names
    assert tracer.events[-1].payload["source"] == "final_no_tools"


def test_events_gateway_degradation() -> None:
    tracer = RecordingTracer()
    answer = run_tool_loop(
        "вопрос",
        llm=CircuitOpenLLM(),
        tool=_gated_tool(),
        ctx=UNIT_CTX,
        tracer=tracer,  # type: ignore[arg-type] — тестовый двойник порта
    )
    assert "шлюз LLM недоступен" in answer
    assert tracer.names()[-1] == "agent.degrade"
    assert "circuit breaker" in tracer.events[-1].payload["reason"]


def test_observation_event_with_native_types_survives_jsonl_tracer(tmp_path) -> None:  # type: ignore[no-untyped-def]
    # Регрессия S21 Critical-1 (ревью): psycopg отдаёт Decimal/date — payload
    # события нёс сырые rows_preview, JsonlTracer без default=str падал TypeError
    # (--quiet ронял CLI), с TeeTracer событие observation молча терялось из JSONL
    typed_rows = QueryResult(
        columns=["total", "day"],
        rows=[{"total": Decimal("12.50"), "day": date(2026, 1, 15)}],
        row_count=1,
    )
    executor = FakeExecutor(result=typed_rows)
    llm = FakeLLM([_tool_call(), _text("Готово")])
    trace_path = tmp_path / "trace.jsonl"
    run_tool_loop(
        "вопрос", llm=llm, tool=_gated_tool(executor), ctx=UNIT_CTX, tracer=JsonlTracer(trace_path)
    )
    records = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    observations = [record for record in records if record["event"] == "agent.observation"]
    assert len(observations) == 1  # событие дошло до файла, а не потерялось с warning'ом
    assert observations[0]["payload"]["rows_preview"] == [{"total": "12.50", "day": "2026-01-15"}]


def test_task6_rows_last_and_prompt_semantics() -> None:
    # Guard ревью S21 (Minor): откат фикса «row_count: 1» должен падать тестом —
    # значения в конце payload (recency для малой модели) + пояснение в SYSTEM_PROMPT
    executor = FakeExecutor(result=QueryResult(columns=["n"], rows=[{"n": 7}], row_count=1))
    llm = FakeLLM([_tool_call(), _text("Готово")])
    _loop(llm, executor)
    content = llm.calls[1]["messages"][-1]["content"]
    payload = json.loads(content.splitlines()[1])
    assert list(payload)[-1] == "rows"
    assert "row_count/shown_rows" in SYSTEM_PROMPT


def test_system_prompt_carries_dictionary_codes() -> None:
    # S24 находка #2: модель тул-контура угадывала литерал страны ('Russia')
    # при сиде 'RU' (миграция 0003) — уверенный «0 клиентов из РФ» при реальных 5.
    # Тул-контур без retrieval (V4), схема и справочники — в промпте; регресс
    # на караул от отката: коды обоих справочников + негативный литерал +
    # самопроверка нулей перед ответом
    assert "country = 'RU'/'KZ'/'DE'/'BY'" in SYSTEM_PROMPT
    assert "status = 'paid'/'shipped'/'cancelled'" in SYSTEM_PROMPT
    assert "«Россия»/«Russia»" in SYSTEM_PROMPT  # негативные примеры в промпте
    assert "SELECT DISTINCT" in SYSTEM_PROMPT


def test_system_prompt_carries_counting_guardrail() -> None:
    # Re-review S25 m4 (layer-3): без thinking модель считала строки JOIN
    # (COUNT(*) → «100 клиентов» вместо 5) и теряла фильтры вопроса —
    # guardrail счёта сущностей пинен: удаление строки иначе пройдёт молча
    assert "COUNT(DISTINCT" in SYSTEM_PROMPT
    assert "в WHERE" in SYSTEM_PROMPT


def test_main_quiet_flag_disables_console_trace(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # Ревью S21 (Minor): проводка --quiet → build_container(console_trace=False)
    # держалась только живым прогоном; переворот флага при рефакторинге — тест
    captured: dict[str, bool] = {}
    closed: list[str] = []

    def fake_build_container(settings=None, *, console_trace=False):  # type: ignore[no-untyped-def]
        captured["console_trace"] = console_trace
        return SimpleNamespace(
            llm=CircuitOpenLLM(),
            run_sql_tool=_gated_tool(),
            tracer=RecordingTracer(),
            # S31: main верифицирует токен ДО флоу и берёт права для схемы промпта
            auth_provider=DevTokenAuth({"u_logist": "dev-logist-token"}),
            settings=SimpleNamespace(dev_token=SecretStr("dev-logist-token")),
            permission_store=FakePermissionStore(),
            # S07: CLI закрывает графовый драйвер в finally (контракт жизненного цикла)
            graph_store=SimpleNamespace(close=lambda: closed.append("driver")),
        )

    monkeypatch.setattr("apps.cli.build_container", fake_build_container)
    # Проводка через --plain (тул-контур ДЗ-02): дефолтная ветка CLI теперь
    # объединённый контур (feat-020, нужен vector_store в контейнере); --quiet —
    # общий флаг обеих веток, проводка console_trace проверяется на своей
    assert main(["--plain", "--quiet", "вопрос"]) == 0
    assert captured["console_trace"] is False
    assert main(["--plain", "вопрос"]) == 0
    assert captured["console_trace"] is True
    assert closed == ["driver", "driver"]  # finally сработал на обоих прогонах


# --- Identity main (S31 Task 3, R4 ARCH-GATE): токен обязателен ДО LLM-вызова ---


def _main_container(
    llm: FakeLLM,
    *,
    dev_token: str = "dev-logist-token",
    permission_store: FakePermissionStore | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        llm=llm,
        run_sql_tool=_gated_tool(),
        tracer=RecordingTracer(),
        auth_provider=DevTokenAuth({"u_logist": "dev-logist-token"}),
        settings=SimpleNamespace(dev_token=SecretStr(dev_token)),
        permission_store=permission_store
        or FakePermissionStore({"orders": ("*",), "customers": ("*",)}),
        graph_store=SimpleNamespace(close=lambda: None),
    )


def test_main_without_token_rejects_before_llm(monkeypatch, capsys) -> None:  # type: ignore[no-untyped-def]
    # S31 критерий приёмки: без токена — отказ ДО первого LLM-вызова, exit 1
    llm = FakeLLM([])  # «громкий» пустой сценарий: любой вызов модели = провал
    monkeypatch.setattr("apps.cli.build_container", lambda **kw: _main_container(llm, dev_token=""))
    assert main(["--plain", "вопрос"]) == 1
    assert "rejected" in capsys.readouterr().out
    assert llm.calls == []


def test_main_wrong_token_rejects_before_llm(monkeypatch, capsys) -> None:  # type: ignore[no-untyped-def]
    llm = FakeLLM([])
    monkeypatch.setattr("apps.cli.build_container", lambda **kw: _main_container(llm))
    assert main(["--plain", "--token", "wrong-token", "вопрос"]) == 1
    assert llm.calls == []


def test_main_token_falls_back_to_settings_dev_token(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # make dev без TOKEN: --token пуст → DEV_TOKEN из .env (Settings, S31 Task 3)
    llm = FakeLLM([_text("Ответ 5")])
    monkeypatch.setattr("apps.cli.build_container", lambda **kw: _main_container(llm))
    assert main(["--plain", "--quiet", "вопрос"]) == 0
    assert llm.calls[0]["messages"][1]["content"] == "вопрос"


def test_main_prompt_schema_built_from_rights(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # S31 критерий приёмки: схема промпта содержит только таблицы, разрешённые
    # identity (employees/bonuses — чужие для этого мира — в промпт не попадают)
    store = FakePermissionStore({"orders": ("*",), "customers": ("*",)})
    llm = FakeLLM([_text("Ответ 5")])
    monkeypatch.setattr(
        "apps.cli.build_container", lambda **kw: _main_container(llm, permission_store=store)
    )
    assert main(["--plain", "--quiet", "вопрос"]) == 0
    prompt = llm.calls[0]["messages"][0]["content"]
    assert "orders(" in prompt and "customers(" in prompt
    assert "employees" not in prompt
    assert "bonuses" not in prompt


# --- Рендер схемы промпта по правам (S31 ARCH-GATE warning 6) ---


def test_prompt_schema_shows_only_granted_columns() -> None:
    # явный список колонок — пересечение с картой; '*' — полный список;
    # блок схемы — одна строка (части через "; ")
    prompt = _render_system_prompt(
        {"customers": ("customer_id", "name"), "orders": ("*",)}, agent=False
    )
    schema_line = next(line for line in prompt.splitlines() if line.startswith("customers("))
    assert "customer_id" in schema_line and "name" in schema_line
    assert "country" not in schema_line and "created_at" not in schema_line
    assert "orders(order_id" in schema_line
    assert "status" in schema_line and "total" in schema_line


def test_prompt_schema_without_permissions_is_empty_not_full_world() -> None:
    # fail-closed дефолт: права не переданы — мир НЕ раскрывается; формулировка
    # без ложной подсказки об инфраструктуре (ревью S31 Minor)
    prompt = _render_system_prompt(None, agent=False)
    assert "нет таблиц, разрешённых твоим правам" in prompt
    assert "employees(" not in prompt


def test_full_world_prompt_constant_lists_all_tables() -> None:
    # константа SYSTEM_PROMPT (полный мир) — совместимость тестов канона;
    # живой промпт CLI рендерится по правам (_render_system_prompt)
    assert "employees(employee_id" in SYSTEM_PROMPT
    assert "COUNT(DISTINCT" in SYSTEM_PROMPT


def test_stop_answers_every_tool_call_id_in_round() -> None:
    # Ревью S31 I2 (регрессия): denied в ПЕРВОМ из двух tool_calls одного хода —
    # второй вызов исполняется, ВСЕ id получают tool-ответ (неотвеченный id = 400
    # шлюза на финальном вызове без тулов ломал штатный путь «denied -> отказ»)
    store = FakePermissionStore(
        {"orders": ("*",), "customers": ("*",)},
        catalog=frozenset({"orders", "customers", "employees"}),
    )
    executor = FakeExecutor()
    two_calls = LLMResponse(
        text=None,
        tool_calls=[
            ToolCall(
                id="call-1",
                name="run_sql",
                arguments=json.dumps({"sql": "SELECT salary FROM employees"}),
            ),
            ToolCall(id="call-2", name="run_sql", arguments=json.dumps({"sql": "SELECT 1"})),
        ],
        model="fake-1",
    )
    llm = FakeLLM([two_calls, _text("Часть данных вам недоступна")])
    assert _loop(llm, executor, permission_store=store) == "Часть данных вам недоступна"
    assert len(executor.requests) == 1  # валидный второй вызов исполнен
    final_msgs = llm.calls[1]["messages"]
    assistant = next(m for m in final_msgs if m["role"] == "assistant")
    assert [tc["id"] for tc in assistant["tool_calls"]] == ["call-1", "call-2"]
    tool_msgs = [m for m in final_msgs if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["call-1", "call-2"]  # I2-инвариант
    assert "Повторные вызовы run_sql" in tool_msgs[0]["content"]
    assert '"columns"' in tool_msgs[1]["content"]  # наблюдение данных второго вызова


def test_main_unknown_user_rejects_before_llm(monkeypatch, capsys) -> None:  # type: ignore[no-untyped-def]
    # Ревью S31 Minor: verified-токен вне agent_user_roles — отказ в main ДО LLM
    # (симметрично тулу), не «пустая схема» в промпте
    store = FakePermissionStore(known=False)
    llm = FakeLLM([])
    monkeypatch.setattr(
        "apps.cli.build_container", lambda **kw: _main_container(llm, permission_store=store)
    )
    assert main(["--plain", "вопрос"]) == 1
    assert llm.calls == []
    assert "rejected" in capsys.readouterr().out
