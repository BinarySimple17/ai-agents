"""Юнит-тесты объединённого контура ДЗ-03 (feat-020, run_agent_flow) — шлюз/
хранилище/тул ТОЛЬКО моки (S00 правило 7).

Матрица (план S25 Task 3): happy path (стрим преамбулы → tool_calls → observation →
стрим ответа с числом), ход text+tool_calls (ruling 3 — преамбула остаётся,
agent.answer не эмитится), кап ходов → финал без tools (ruling S13 Q5, S25
правило 2), пустой ответ ДО первой дельты (empty-retry), сбой mid-stream
(деградация поверх напечатанного — W3), Hermes-тег (I2 — возврат зеркалит экран,
S25 правило 4), недоступность retrieval (деградация КОНТЕКСТА, не прогона),
finish_reason-гвард (D-021), семантика S19 (_stream_outcome — переехала из
test_streaming вместе с контуром), wiring main (--plain / дефолт, чистота
stdout — D-022). Наблюдаемость llm.* адаптера — test_streaming.py.
"""

import json
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest
from pydantic import SecretStr

from apps import cli as cli_module
from apps.cli import (
    DEGRADED_ANSWER,
    EMPTY_RESPONSE_RETRIES,
    GLOSSARY_TOP_K,
    LLM_DEGRADED_TEMPLATE,
    MAX_TOOL_CALLS,
    RETRIEVAL_CONTEXT_MAX_CHARS,
    RETRIEVAL_NO_DDL_NOTE,
    RETRIEVAL_UNAVAILABLE_NOTE,
    UNCONFIRMED_ANSWER_NOTE,
    run_agent_flow,
)
from tests.unit.fakes import UNIT_CTX, FakePermissionStore, RecordingTracer
from tests.unit.test_llm_client import _embed_client, _settings
from tests.unit.test_retrieval_flow import _doc
from tests.unit.test_streaming import _BreakingTransport
from text_to_sql_agent.application.ports.llm_provider import (
    LLMProviderError,
    LLMRequestError,
    StreamChunk,
    StreamFinal,
    ToolCall,
)
from text_to_sql_agent.application.ports.sql_executor import (
    QueryResult,
    SQLExecutionError,
    SQLFailureClass,
)
from text_to_sql_agent.application.ports.tracer import EVENT_AGENT_DEGRADE, EVENT_AGENT_PLAN
from text_to_sql_agent.application.ports.vector_store import (
    DocKind,
    KnowledgeDocument,
    VectorStoreError,
)
from text_to_sql_agent.application.services.plan_joins_service import (
    PlanJoinsResult,
    PlanOutcome,
)
from text_to_sql_agent.application.services.run_sql_tool import TOOL_NAME, ToolGateError
from text_to_sql_agent.domain.join_plan import JoinPlan, JoinPlanEdge
from text_to_sql_agent.infrastructure.llm.openai_provider import OpenAIProvider
from text_to_sql_agent.infrastructure.observability.console_tracer import ConsoleTracer
from text_to_sql_agent.infrastructure.persistence.dev_token_auth import DevTokenAuth
from text_to_sql_agent.infrastructure.rerank.noop import NoopReranker

_QUERY_VECTOR = [0.1] * 1024


class FakeAgentLLM:
    """Двойник LLMProvider со скриптованными ходами стрима (S00 правило 7).

    scripts[i] — сценарий i-го хода: StreamChunk/StreamFinal или Exception
    (бросается при итерации, как в _ScriptedStream адаптера). Сценарий последнего
    хода не расходуется — повторный вызов (empty-retry) даёт его же; вызовы
    запоминаются с messages/tools для проверок истории.
    """

    def __init__(self, scripts: list[list[Any]], *, embed_error: Exception | None = None) -> None:
        self._scripts = scripts
        self._embed_error = embed_error
        self.calls: list[dict[str, Any]] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        if self._embed_error is not None:
            raise self._embed_error
        return [_QUERY_VECTOR for _ in texts]

    def complete_stream(self, role: str, messages: list[dict], tools: Any = None):
        # Копия истории на момент вызова (I2 ревью S25): без копии call-0 разделяет
        # список с флоу и «видит» позднейшие ходы — per-call ассерты врут
        self.calls.append({"messages": [dict(m) for m in messages], "tools": tools})
        index = min(len(self.calls) - 1, len(self._scripts) - 1)
        for item in self._scripts[index]:
            if isinstance(item, Exception):
                raise item
            yield item


class FakeStore:
    """Двойник VectorStore: роли по видам, kind-fetch DDL, ошибки, учёт вызовов.

    Ролевая сборка (S99104) ходит тремя `search(doc_kinds=...)` и одним
    `get_by_kind(DDL)`. DDL по умолчанию есть (реальный пользователь с правами
    видит схему) — сценарий «схемы нет» передаёт `ddl_docs=[]`.
    """

    def __init__(
        self,
        docs: list[Any] | None = None,
        error: Exception | None = None,
        *,
        ddl_docs: list[Any] | None = None,
        ddl_error: Exception | None = None,
    ) -> None:
        self._docs = docs or []
        self._error = error
        self._ddl_error = ddl_error
        if ddl_docs is not None:
            self._ddl_docs = ddl_docs
        else:
            found_ddl = [doc for doc in self._docs if doc.doc_kind is DocKind.DDL]
            self._ddl_docs = found_ddl or [_doc("[таблица: orders] DDL", "ddl:orders")]
        self.calls: list[dict[str, Any]] = []
        self.kind_fetch_calls: list[DocKind] = []

    def search(
        self,
        query: str,
        query_embedding: list[float],
        *,
        ctx: Any,
        top_k: int,
        doc_kinds: Any = None,
    ) -> list[Any]:
        # Сигнатура гибрида S26 + kind-фильтр ролей S99104
        self.calls.append(
            {
                "ctx": ctx,
                "top_k": top_k,
                "vector": query_embedding,
                "query": query,
                "doc_kinds": doc_kinds,
            }
        )
        if self._error is not None:
            raise self._error
        docs = self._docs
        if doc_kinds is not None:
            docs = [doc for doc in docs if doc.doc_kind in set(doc_kinds)]
        return docs[:top_k]

    def get_by_kind(self, doc_kind: DocKind, *, ctx: Any) -> list[Any]:
        self.kind_fetch_calls.append(doc_kind)
        if self._ddl_error is not None:
            raise self._ddl_error
        return [doc for doc in self._ddl_docs if doc.doc_kind is doc_kind]


class FakeTool:
    """Двойник RunSqlTool: тот же tool_spec-контур; run отдаёт результат или ошибку."""

    tool_spec = {
        "type": "function",
        "function": {
            "name": TOOL_NAME,
            "parameters": {"type": "object", "properties": {"sql": {"type": "string"}}},
        },
    }

    def __init__(
        self, *, result: QueryResult | None = None, error: Exception | None = None
    ) -> None:
        # Дефолт — тематический результат «5 клиентов из РФ» (сид, миграция 0003)
        self._result = result or QueryResult(columns=["count"], rows=[{"count": 5}], row_count=1)
        self._error = error
        self.calls: list[dict[str, Any]] = []

    def run(self, arguments: dict[str, Any], *, ctx: Any) -> QueryResult:
        self.calls.append({"arguments": arguments, "ctx": ctx})
        if self._error is not None:
            raise self._error
        return self._result


def _tool_turn(sql: str = "SELECT count(*) FROM customers WHERE country = 'RU'") -> list[Any]:
    """Ход с тул-вызовом: tool_calls в финале, без текстовых дельт."""
    return [
        StreamFinal(
            model="fake",
            finish_reason="tool_calls",
            tool_calls=[ToolCall(id="call-1", name=TOOL_NAME, arguments=json.dumps({"sql": sql}))],
        )
    ]


def _text_turn(text: str = "5 клиентов") -> list[Any]:
    """Текстовый ход: дельты + терминальный финал со stop."""
    return [StreamChunk(text_delta=text), StreamFinal(model="fake", finish_reason="stop")]


def _join_plan() -> JoinPlan:
    """План демо-вопроса: customers ↔ orders ↔ campaigns (S99105)."""
    return JoinPlan(
        tables=["customers", "orders", "campaigns"],
        edges=[
            JoinPlanEdge(
                rel_id="e_customers_orders",
                from_table="customers",
                to_table="orders",
                from_columns=("customer_id",),
                to_columns=("customer_id",),
                join_type="inner",
            ),
            JoinPlanEdge(
                rel_id="e_campaigns_orders",
                from_table="orders",
                to_table="campaigns",
                from_columns=("campaign_id",),
                to_columns=("campaign_id",),
                join_type="inner",
            ),
        ],
        graph_version=91,
        assumptions=["LEFT JOIN по e_campaigns_orders сохраняет заказы без кампании"],
    )


def _context_doc(
    kind: DocKind,
    content: str,
    ref: str,
    *,
    table: str | None = None,
    referenced: list[str] | None = None,
) -> KnowledgeDocument:
    """Документ контекста нужного вида (DDL/связь/глоссарий/шум) для сборки блока."""
    return KnowledgeDocument(
        doc_kind=kind,
        table_name=table,
        # Якорь обязан быть объявлен в referenced_tables (иначе документ «публичный»)
        referenced_tables=referenced or ([table] if table else []),
        content=content,
        model_version="test-embedder",
        source_ref=ref,
    )


class FakePlanService:
    """Двойник PlanJoinsService: план/вердикт/ошибка, вызовы с правами."""

    def __init__(
        self,
        result: PlanJoinsResult | None = None,
        error: Exception | None = None,
    ) -> None:
        self._result = result
        self._error = error
        self.calls: list[dict[str, Any]] = []

    def plan(
        self, question: str, *, ctx: Any, permissions: dict[str, list[str]]
    ) -> PlanJoinsResult:
        self.calls.append({"question": question, "ctx": ctx, "permissions": permissions})
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return self._result


class FlakyTool(FakeTool):
    """Двойник RunSqlTool: первый вызов успешен, последующие — ошибка SQL (F14)."""

    def run(self, arguments: dict[str, Any], *, ctx: Any) -> QueryResult:
        self.calls.append({"arguments": arguments, "ctx": ctx})
        if len(self.calls) == 1:
            return self._result
        raise SQLExecutionError("column ca.type does not exist", SQLFailureClass.SYNTAX)


def test_agent_flow_happy_path_streams_answer_with_real_number() -> None:
    docs = [_doc("[таблица: orders] DDL", "ddl:orders")]
    llm = FakeAgentLLM([_tool_turn(), _text_turn("Ответ: 5 клиентов")])
    store, tool, printed, tracer = FakeStore(docs), FakeTool(), [], RecordingTracer()
    answer = run_agent_flow(
        "Сколько клиентов из РФ пришло из рекламных кампаний всего?",
        llm=llm,
        tool=tool,
        vector_store=store,
        ctx=UNIT_CTX,
        tracer=tracer,
        printer=printed.append,
    )
    assert answer == "Ответ: 5 клиентов"
    assert printed == ["Ответ: 5 клиентов", "\n"]  # дельты по мере генерации + \n
    # Retrieval (S99104): три ролевых kind-поиска + один kind-fetch DDL; первый
    # поиск — глоссарий, вектор и ctx прогона, фильтр вида в порту
    assert store.calls[0]["ctx"] == UNIT_CTX
    assert store.calls[0]["top_k"] == GLOSSARY_TOP_K
    assert store.calls[0]["doc_kinds"] == [DocKind.GLOSSARY]
    assert store.calls[0]["vector"] == _QUERY_VECTOR
    assert {call["doc_kinds"][0] for call in store.calls} == {
        DocKind.GLOSSARY,
        DocKind.RELATIONSHIP,
        DocKind.FEW_SHOT,
    }
    assert store.kind_fetch_calls == [DocKind.DDL]
    # Тул исполнен с ctx прогона; история второго хода — ТОЧНАЯ OpenAI-
    # последовательность (I2 ревью S25: any()-ассерты пропускали бы перепутанный
    # порядок сообщений, битый tool_call_id и потерю observation)
    assert tool.calls[0]["ctx"] == UNIT_CTX
    assert tool.calls[0]["arguments"]["sql"].startswith("SELECT count(*)")
    second = llm.calls[1]["messages"]
    assert [m["role"] for m in second] == ["system", "user", "assistant", "tool"]
    assistant_msg = second[2]
    assert assistant_msg["content"] is None  # тул-ход был без преамбулы
    assert len(assistant_msg["tool_calls"]) == 1
    assert assistant_msg["tool_calls"][0]["id"] == "call-1"
    assert assistant_msg["tool_calls"][0]["function"]["name"] == TOOL_NAME
    assert json.loads(assistant_msg["tool_calls"][0]["function"]["arguments"]) == {
        "sql": "SELECT count(*) FROM customers WHERE country = 'RU'"
    }
    tool_msg = second[3]
    assert tool_msg["tool_call_id"] == "call-1"  # соответствие id — контракт шлюза
    assert '"rows": [{"count": 5}]' in tool_msg["content"]  # observation-данные в истории
    # Системный промпт: база тул-контура (S13) + retrieval-блок; tools переданы ходом
    assert llm.calls[0]["tools"] == [tool.tool_spec]
    assert "[таблица: orders] DDL" in llm.calls[0]["messages"][0]["content"]
    assert "run_sql" in llm.calls[0]["messages"][0]["content"]
    # Этапы: start(mode=agent) → retrieve → tool_call/observation → answer(agent_stream)
    start = next(e for e in tracer.events if e.event == "agent.start")
    assert start.payload["mode"] == "agent"
    assert next(e for e in tracer.events if e.event == "agent.retrieve").payload["docs"] == 1
    assert (
        next(e for e in tracer.events if e.event == "agent.tool_call").payload["name"] == TOOL_NAME
    )
    obs = next(e for e in tracer.events if e.event == "agent.observation")
    assert obs.payload["ok"] is True and obs.payload["row_count"] == 1
    answer_event = next(e for e in tracer.events if e.event == "agent.answer")
    assert answer_event.payload["source"] == "agent_stream"
    # Текст ответа в консоль-трейс не попадает (Ловушка-4: рендер факта, не текста)
    assert "5 клиентов" not in answer_event.model_dump_json()


def test_agent_flow_text_and_tool_calls_in_one_turn_keeps_preamble() -> None:
    # Ruling 3 S25: текст-дельты + tool_calls в одном финале — легальный поток
    # OpenAI. Напечатанная преамбула остаётся, ход исполняется, agent.answer
    # не эмитится до реального текстового финала, ретрай не нужен
    llm = FakeAgentLLM(
        [
            [
                StreamChunk(text_delta="Считаю клиентов… "),
                StreamFinal(
                    model="fake",
                    finish_reason="tool_calls",
                    tool_calls=[
                        ToolCall(
                            id="call-1",
                            name=TOOL_NAME,
                            arguments=json.dumps({"sql": "SELECT count(*) FROM customers"}),
                        )
                    ],
                ),
            ],
            _text_turn("5 клиентов"),
        ]
    )
    printed: list[str] = []
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "вопрос",
        llm=llm,
        tool=FakeTool(),
        vector_store=FakeStore(),
        ctx=UNIT_CTX,
        tracer=tracer,
        printer=printed.append,
    )
    assert answer == "5 клиентов"
    assert printed[0] == "Считаю клиентов… "  # преамбула напечатана и осталась
    assert printed[-2] == "5 клиентов"
    assert "\n" in printed  # преамбула отделена от следующего хода (M2 ревью S25)
    assert sum(e.event == "agent.answer" for e in tracer.events) == 1  # только финальный
    assert len(llm.calls) == 2  # ретрая не было — ход исполнен


def test_agent_flow_cap_exhausted_final_streams_without_tools() -> None:
    # S25 правило 2: кап ходов — зеркало MAX_TOOL_CALLS тул-контура (константа
    # переиспользуется); исчерпание → финальный СТРИМ-вызов БЕЗ tools
    llm = FakeAgentLLM([_tool_turn(), _text_turn("Из Observation: 5 клиентов")])
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "вопрос",
        llm=llm,
        tool=FakeTool(),
        vector_store=FakeStore(),
        ctx=UNIT_CTX,
        max_tool_calls=1,
        tracer=tracer,
        printer=[].append,
    )
    assert answer == "Из Observation: 5 клиентов"
    cap_event = next(e for e in tracer.events if e.event == "agent.cap_exhausted")
    assert cap_event.payload["rounds"] == 1
    assert llm.calls[1]["tools"] is None  # финальный вызов без тулов
    assert (
        next(e for e in tracer.events if e.event == "agent.answer").payload["source"]
        == "final_no_tools"
    )


def test_agent_flow_cap_constant_mirrors_tool_loop() -> None:
    # Вторая константа капа не заводится (S25 правило 2) — значение то же,
    # что у тул-контура ДЗ-02 (ruling S13 Q5: per-node ≤3)
    assert MAX_TOOL_CALLS == 3


def test_agent_flow_empty_turn_retries_only_before_printing() -> None:
    # Пустой ход (ни дельт, ни тулов): empty-retry не расходует напечатанное;
    # исчерпание — деградация. calls = 1 + EMPTY_RESPONSE_RETRIES
    llm = FakeAgentLLM([[StreamFinal(model="fake", finish_reason="stop")]])
    printed: list[str] = []
    answer = run_agent_flow(
        "вопрос",
        llm=llm,
        tool=FakeTool(),
        vector_store=FakeStore(),
        ctx=UNIT_CTX,
        tracer=RecordingTracer(),
        printer=printed.append,
    )
    assert answer == DEGRADED_ANSWER
    assert printed == [DEGRADED_ANSWER, "\n"]
    assert len(llm.calls) == 1 + EMPTY_RESPONSE_RETRIES


def test_agent_flow_empty_then_valid_turn_retries() -> None:
    # Первый ход пуст (stop, без дельт/тулов) — ретрай; второй валиден
    llm = FakeAgentLLM(
        [[StreamFinal(model="fake", finish_reason="stop")], _text_turn("5 клиентов")]
    )
    answer = run_agent_flow(
        "вопрос", llm=llm, tool=FakeTool(), vector_store=FakeStore(), ctx=UNIT_CTX
    )
    assert answer == "5 клиентов"
    assert len(llm.calls) == 2


def test_agent_flow_mid_stream_failure_degrades_over_printed_chunks() -> None:
    # W3: mid-stream сбой — ретрай задублирует напечатанное; деградация поверх
    llm = FakeAgentLLM(
        [[StreamChunk(text_delta="частичный "), LLMRequestError("стрим оборван шлюзом")]]
    )
    printed: list[str] = []
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "вопрос",
        llm=llm,
        tool=FakeTool(),
        vector_store=FakeStore(),
        ctx=UNIT_CTX,
        tracer=tracer,
        printer=printed.append,
    )
    message = LLM_DEGRADED_TEMPLATE.format(error="стрим оборван шлюзом")
    assert answer == "частичный \n" + message
    assert printed == ["частичный ", "\n", message, "\n"]  # без дубля дельт
    degrade = next(e for e in tracer.events if e.event == "agent.degrade")
    assert "оборвал" in degrade.payload["reason"]
    assert len(llm.calls) == 1  # ретрая нет


def test_agent_flow_failure_before_first_chunk_degrades() -> None:
    llm = FakeAgentLLM([[LLMRequestError("шлюз не ответил после 4 попыток")]])
    printed: list[str] = []
    answer = run_agent_flow(
        "вопрос",
        llm=llm,
        tool=FakeTool(),
        vector_store=FakeStore(),
        ctx=UNIT_CTX,
        tracer=RecordingTracer(),
        printer=printed.append,
    )
    message = LLM_DEGRADED_TEMPLATE.format(error="шлюз не ответил после 4 попыток")
    assert answer == message  # валидный исход, не traceback (S00 правило 8)
    assert printed == [message, "\n"]


def test_agent_flow_finish_reason_length_degrades_without_retry() -> None:
    # Guard по finish_reason (D-021): обрыв по лимиту — ретраить бессмысленно
    llm = FakeAgentLLM([[StreamFinal(model="fake", finish_reason="length")]])
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "вопрос", llm=llm, tool=FakeTool(), vector_store=FakeStore(), ctx=UNIT_CTX, tracer=tracer
    )
    assert answer == DEGRADED_ANSWER
    assert len(llm.calls) == 1  # без ретрая (в отличие от пустого ответа со stop)
    degrade = next(e for e in tracer.events if e.event == "agent.degrade")
    assert "finish_reason=length" in degrade.payload["reason"]


def test_agent_flow_malformed_tag_not_returned_as_answer_without_printer() -> None:
    # Hermes-тег в контенте — битый формат (S13): printer=None — мусор не «ответ»
    llm = FakeAgentLLM([[StreamChunk(text_delta="<tool_call>{...}</tool_call>")]])
    answer = run_agent_flow(
        "вопрос", llm=llm, tool=FakeTool(), vector_store=FakeStore(), ctx=UNIT_CTX
    )
    assert answer == DEGRADED_ANSWER


def test_agent_flow_malformed_tag_with_printer_degrades_over_printed_garbage() -> None:
    # I2 (S25 правило 4 — риск с тула́ми выше, чем был в retrieval): тег мог
    # напечататься до распознания — стрим не отзывает напечатанное, возврат
    # зеркалит экран (S19-семантика)
    llm = FakeAgentLLM([[StreamChunk(text_delta="<tool_call>{...}")]])
    printed: list[str] = []
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "вопрос",
        llm=llm,
        tool=FakeTool(),
        vector_store=FakeStore(),
        ctx=UNIT_CTX,
        tracer=tracer,
        printer=printed.append,
    )
    assert answer == "<tool_call>{...}\n" + DEGRADED_ANSWER  # мусор не «ответ» в исходе
    assert printed == ["<tool_call>{...}", "\n", DEGRADED_ANSWER, "\n"]  # но экран уже видел
    degrade = next(e for e in tracer.events if e.event == "agent.degrade")
    assert "Hermes-тег" in degrade.payload["reason"]


def test_agent_flow_reasoning_fallback_chunk_printed_as_answer() -> None:
    # Фолбэк-чанк адаптера (W4 S19) печатается как обычная дельта — пользователь
    # видит ответ; исход валидный
    llm = FakeAgentLLM(
        [
            [
                StreamChunk(text_delta="Ответ из reasoning"),
                StreamFinal(model="fake", finish_reason="stop", text_from_reasoning=True),
            ]
        ]
    )
    printed: list[str] = []
    answer = run_agent_flow(
        "вопрос",
        llm=llm,
        tool=FakeTool(),
        vector_store=FakeStore(),
        ctx=UNIT_CTX,
        tracer=RecordingTracer(),
        printer=printed.append,
    )
    assert answer == "Ответ из reasoning"
    assert printed == ["Ответ из reasoning", "\n"]


def test_agent_flow_embed_failure_degrades_context_not_run() -> None:
    # Недоступность retrieval — деградация КОНТЕКСТА, не прогона (S25: тул-база
    # в промпте S13 позволяет ответить и без контекста; факт — agent.degrade)
    llm = FakeAgentLLM(
        [_tool_turn(), _text_turn("5 клиентов")], embed_error=LLMProviderError("шлюз недоступен")
    )
    store, tracer = FakeStore(), RecordingTracer()
    answer = run_agent_flow(
        "вопрос", llm=llm, tool=FakeTool(), vector_store=store, ctx=UNIT_CTX, tracer=tracer
    )
    assert answer == "5 клиентов"  # контур продолжил: тул исполнен
    assert store.calls == []  # поиск не вызывался
    degrade = next(e for e in tracer.events if e.event == "agent.degrade")
    assert "retrieval недоступен" in degrade.payload["reason"]
    # Блока контекста нет; базовый промпт обещает «выданный ниже» — честная
    # заметка о недоступности вместо нарушенного обещания (M10 ревью S25);
    # S31: база рендерится по правам прогона (None — «права не загружены»)
    system = llm.calls[0]["messages"][0]["content"]
    assert system.startswith(cli_module._render_system_prompt(None, agent=True))
    assert RETRIEVAL_UNAVAILABLE_NOTE in system
    assert not any(e.event == "agent.retrieve" for e in tracer.events)


def test_agent_flow_store_failure_degrades_context_not_run() -> None:
    store = FakeStore(error=VectorStoreError("векторная память недоступна"))
    llm = FakeAgentLLM([_tool_turn(), _text_turn("5 клиентов")])
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "вопрос", llm=llm, tool=FakeTool(), vector_store=store, ctx=UNIT_CTX, tracer=tracer
    )
    assert answer == "5 клиентов"
    degrade = next(e for e in tracer.events if e.event == "agent.degrade")
    assert "retrieval недоступен" in degrade.payload["reason"]


def test_agent_flow_gateway_down_at_first_turn_degrades_valid_outcome() -> None:
    # Контекст добыт, но шлюз упал на первом ходе — деградация-ответ по правилу 8
    llm = FakeAgentLLM([[LLMProviderError("breaker открыт")]])
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "вопрос",
        llm=llm,
        tool=FakeTool(),
        vector_store=FakeStore([_doc("[таблица: orders] DDL", "ddl:orders")]),
        ctx=UNIT_CTX,
        tracer=tracer,
    )
    assert answer == LLM_DEGRADED_TEMPLATE.format(error="breaker открыт")
    assert len(llm.calls) == 1  # retrieval прошёл, цикл деградировал на первом ходе
    assert len([e for e in tracer.events if e.event == "agent.degrade"]) == 1


def test_agent_flow_observation_error_is_data_not_crash() -> None:
    # Ошибка исполнения SQL — Observation-ошибка в истории (паритет S13), не
    # traceback: цикл продолжается, модель отвечает после ошибки. Но успешных
    # запросов нет — текст не ответ из данных (S99103 F14): buffered-исход —
    # предупреждение вместо текста, agent.answer не эмитится
    tool = FakeTool(
        error=SQLExecutionError("БД отклонила запрос (timeout)", SQLFailureClass.TIMEOUT)
    )
    llm = FakeAgentLLM([_tool_turn(), _text_turn("Не удалось получить данные")])
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "вопрос", llm=llm, tool=tool, vector_store=FakeStore(), ctx=UNIT_CTX, tracer=tracer
    )
    assert answer == UNCONFIRMED_ANSWER_NOTE
    obs = next(e for e in tracer.events if e.event == "agent.observation")
    assert obs.payload["ok"] is False
    assert obs.payload["error_class"] == "timeout"
    assert not any(e.event == "agent.answer" for e in tracer.events)
    degrade = next(e for e in tracer.events if e.event == "agent.degrade")
    assert "не подтверждён данными" in degrade.payload["reason"]
    second = llm.calls[1]["messages"]
    tool_message = next(m for m in second if m["role"] == "tool")
    assert "ОШИБКА" in tool_message["content"]  # модель видит ошибку как данные


def test_agent_flow_fabricated_answer_after_failed_sql_not_accepted() -> None:
    # Регресс S99103 F14 (флагманский вопрос ДЗ-03): модель написала
    # несуществующую колонку (ca.type), получила ошибку БД и выдала выдуманные
    # числа. До правки этот текст уходил как agent.answer («✓ ответ») — теперь
    # стрим не отзывает напечатанное, но исход помечается деградацией, а числа
    # сопровождаются предупреждением «не подтверждён данными»
    tool = FakeTool(
        error=SQLExecutionError("column ca.type does not exist", SQLFailureClass.SYNTAX)
    )
    llm = FakeAgentLLM([_tool_turn(), _text_turn("Итого 12 345 клиентов из 2886 компаний")])
    printed: list[str] = []
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "Клиенты из Германии, пришедшие из рекламных кампаний",
        llm=llm,
        tool=tool,
        vector_store=FakeStore(),
        ctx=UNIT_CTX,
        tracer=tracer,
        printer=printed.append,
    )
    assert answer == "Итого 12 345 клиентов из 2886 компаний\n" + UNCONFIRMED_ANSWER_NOTE
    # Экран: текст уже напечатан дельтами, предупреждение — следом (стрим не отзывает)
    assert printed == [
        "Итого 12 345 клиентов из 2886 компаний",
        "\n",
        UNCONFIRMED_ANSWER_NOTE,
        "\n",
    ]
    assert not any(e.event == "agent.answer" for e in tracer.events)  # не ответ
    degrade = next(e for e in tracer.events if e.event == "agent.degrade")
    assert "не подтверждён данными" in degrade.payload["reason"]


def test_agent_flow_answer_after_successful_query_accepted_despite_later_error() -> None:
    # Данные в прогоне есть: первый запрос успешен, уточняющий упал — текст
    # опирается на Observation, это ответ (гвард бьёт только при нуле успешных)
    llm = FakeAgentLLM(
        [_tool_turn(), _tool_turn("SELECT channel FROM campaigns"), _text_turn("Ответ: 5 клиентов")]
    )
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "вопрос",
        llm=llm,
        tool=FlakyTool(),
        vector_store=FakeStore(),
        ctx=UNIT_CTX,
        tracer=tracer,
    )
    assert answer == "Ответ: 5 клиентов"
    assert any(e.event == "agent.answer" for e in tracer.events)
    assert not any(e.event == "agent.degrade" for e in tracer.events)


def test_agent_flow_cap_exhausted_final_after_failed_sql_not_accepted() -> None:
    # Финал после капа получает тот же гвард: текст без данных — деградация
    tool = FakeTool(
        error=SQLExecutionError("column ca.type does not exist", SQLFailureClass.SYNTAX)
    )
    llm = FakeAgentLLM([_tool_turn(), _text_turn("Выручка: 259 898")])
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "вопрос",
        llm=llm,
        tool=tool,
        vector_store=FakeStore(),
        ctx=UNIT_CTX,
        max_tool_calls=1,
        tracer=tracer,
    )
    assert answer == UNCONFIRMED_ANSWER_NOTE  # buffered: выдуманный текст не «ответ»
    assert not any(e.event == "agent.answer" for e in tracer.events)


def test_agent_flow_role_context_includes_all_ddl_without_extra_lookup() -> None:
    # F14 заменён kind-fetch (S99104): DDL — детерминированная выборка по правам,
    # а не точный поиск по имени таблицы. Ребро и DDL сосуществуют в контексте,
    # лишних round-trip'ов на «[таблица: …] DDL» больше нет.
    rel = _context_doc(
        DocKind.RELATIONSHIP,
        "[связь: campaigns → orders] join_type=inner",
        "rel:e_campaigns_orders",
        referenced=["campaigns", "orders"],
    )
    ddl_orders = _context_doc(
        DocKind.DDL, "[таблица: orders] DDL: ... status, total", "ddl:orders", table="orders"
    )
    ddl_campaigns = _context_doc(
        DocKind.DDL,
        "[таблица: campaigns] DDL: ... channel, started_at",
        "ddl:campaigns",
        table="campaigns",
    )
    store = FakeStore([rel, ddl_orders, ddl_campaigns])
    llm = FakeAgentLLM([_tool_turn(), _text_turn("8 клиентов")])
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "Клиенты из Германии, пришедшие из рекламных кампаний",
        llm=llm,
        tool=FakeTool(),
        vector_store=store,
        ctx=UNIT_CTX,
        tracer=tracer,
    )
    assert answer == "8 клиентов"
    system = llm.calls[0]["messages"][0]["content"]
    assert "[таблица: campaigns] DDL" in system  # схема полна по правам
    assert system.count("[таблица: orders] DDL") == 1  # дедуп: один раз
    # Три ролевых поиска + один kind-fetch DDL; точных запросов нет
    assert len(store.calls) == 3
    assert all(not call["query"].startswith("[таблица:") for call in store.calls)
    assert store.kind_fetch_calls == [DocKind.DDL]
    retrieve = next(e for e in tracer.events if e.event == "agent.retrieve")
    assert retrieve.payload["ddl"] == ["ddl:orders", "ddl:campaigns"]
    assert retrieve.payload["docs"] == 3  # связь + 2 DDL
    # Схема — после знаний вопроса, до примеров (порядок ролей)
    assert system.index("[связь: campaigns") < system.index("[таблица: campaigns] DDL")


def test_agent_flow_noise_never_participates_in_role_context() -> None:
    # Шум объявляет таблицы, которые упоминает (ruling N2 S26), но ролевые
    # kind-поиски его не видят: в контекст попадают только роли + DDL по правам
    noise = _context_doc(
        DocKind.NOISE, "[шум: отчёт] bonuses, salary", "noise:0001", referenced=["bonuses"]
    )
    store = FakeStore([noise])
    llm = FakeAgentLLM([_text_turn("Ответ")])
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "вопрос",
        llm=llm,
        tool=FakeTool(),
        vector_store=store,
        ctx=UNIT_CTX,
        tracer=tracer,
    )
    assert answer == "Ответ"
    assert "шум: отчёт" not in llm.calls[0]["messages"][0]["content"]
    assert len(store.calls) == 3  # только ролевые поиски, шум отфильтрован
    retrieve = next(e for e in tracer.events if e.event == "agent.retrieve")
    assert retrieve.payload["source_refs"] == ["ddl:orders"]  # дефолтная схема фейка
    assert retrieve.payload["ddl"] == ["ddl:orders"]


def test_agent_flow_ddl_fetch_failure_degrades_but_keeps_knowledge() -> None:
    # Сбой kind-fetch DDL — деградация контекста, не прогона: знания вопроса
    # остаются, но модели честно сказано, что схемы нет (сценарий F14 не повторяется)
    rel = _context_doc(
        DocKind.RELATIONSHIP,
        "[связь: campaigns → orders] join_type=inner",
        "rel:e_campaigns_orders",
        referenced=["campaigns"],
    )
    store = FakeStore([rel], ddl_error=VectorStoreError("память недоступна"))
    llm = FakeAgentLLM([_text_turn("Ответ")])
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "вопрос",
        llm=llm,
        tool=FakeTool(),
        vector_store=store,
        ctx=UNIT_CTX,
        tracer=tracer,
    )
    assert answer == "Ответ"
    system = llm.calls[0]["messages"][0]["content"]
    assert "[связь: campaigns" in system  # знания не потеряны
    assert RETRIEVAL_NO_DDL_NOTE in system
    degrade = next(e for e in tracer.events if e.event == "agent.degrade")
    assert "kind-fetch недоступен" in degrade.payload["reason"]
    assert next(e for e in tracer.events if e.event == "agent.retrieve").payload["ddl"] == []


def test_agent_flow_empty_ddl_degrades_without_ddl_note() -> None:
    # Пустая выборка DDL (нет прав/индекса) — тот же исход: деградация + заметка,
    # контур отвечает (deny-by-default не превращается в выдуманную схему)
    store = FakeStore([], ddl_docs=[])
    llm = FakeAgentLLM([_text_turn("Ответ")])
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "вопрос",
        llm=llm,
        tool=FakeTool(),
        vector_store=store,
        ctx=UNIT_CTX,
        tracer=tracer,
    )
    assert answer == "Ответ"
    assert RETRIEVAL_NO_DDL_NOTE in llm.calls[0]["messages"][0]["content"]
    degrade = next(e for e in tracer.events if e.event == "agent.degrade")
    assert "доступных DDL-документов нет" in degrade.payload["reason"]


def test_agent_flow_role_search_failure_degrades_whole_context() -> None:
    # Сбой ролевого поиска — весь контекст недоступен (прежняя семантика M10):
    # честная заметка, прогон продолжается, agent.retrieve не эмитится
    store = FakeStore(error=VectorStoreError("память недоступна"))
    llm = FakeAgentLLM([_text_turn("Ответ")])
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "вопрос",
        llm=llm,
        tool=FakeTool(),
        vector_store=store,
        ctx=UNIT_CTX,
        tracer=tracer,
    )
    assert answer == "Ответ"
    assert RETRIEVAL_UNAVAILABLE_NOTE in llm.calls[0]["messages"][0]["content"]
    degrade = next(e for e in tracer.events if e.event == "agent.degrade")
    assert "retrieval недоступен" in degrade.payload["reason"]
    assert not any(e.event == "agent.retrieve" for e in tracer.events)


def test_agent_flow_ddl_budget_cut_degrades_schema() -> None:
    # Схема либо полна, либо помечена: DDL, выброшенный капом, — деградация,
    # а не молчаливая неполнота (canon-check S99104)
    glossary = _context_doc(
        DocKind.GLOSSARY, "[термин: выручка] короткое определение", "glossary:vyruchka"
    )
    huge_ddl = _context_doc(
        DocKind.DDL,
        "[таблица: orders] DDL: " + "D" * RETRIEVAL_CONTEXT_MAX_CHARS,
        "ddl:orders",
        table="orders",
    )
    store = FakeStore([glossary, huge_ddl], ddl_docs=[huge_ddl])
    llm = FakeAgentLLM([_text_turn("Ответ")])
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "вопрос",
        llm=llm,
        tool=FakeTool(),
        vector_store=store,
        ctx=UNIT_CTX,
        tracer=tracer,
    )
    assert answer == "Ответ"
    assert "[таблица: orders] DDL" not in llm.calls[0]["messages"][0]["content"]
    assert any(
        e.event == "agent.degrade" and "DDL не влез" in e.payload["reason"] for e in tracer.events
    )


def test_agent_flow_unknown_tool_name_not_dispatched_silently() -> None:
    # Галлюцинированное имя тулa не диспетчерируется молча (ревью S13 Minor-2)
    llm = FakeAgentLLM(
        [
            [
                StreamFinal(
                    model="fake",
                    finish_reason="tool_calls",
                    tool_calls=[
                        ToolCall(id="call-x", name="run_query", arguments='{"sql": "SELECT 1"}')
                    ],
                )
            ],
            _text_turn("Доступен только run_sql"),
        ]
    )
    tool, tracer = FakeTool(), RecordingTracer()
    answer = run_agent_flow(
        "вопрос", llm=llm, tool=tool, vector_store=FakeStore(), ctx=UNIT_CTX, tracer=tracer
    )
    assert answer == "Доступен только run_sql"
    assert tool.calls == []  # неизвестный тул не исполнялся
    obs = next(e for e in tracer.events if e.event == "agent.observation")
    assert obs.payload["ok"] is False and obs.payload["error_class"] == "unknown_tool"


def test_agent_flow_tag_in_preamble_with_real_tool_calls_still_executes() -> None:
    # Ruling 3 × 4 (M3 ревью S25): реальный tool_calls-блок главнее мусорного
    # Hermes-тега в преамбуле — ход исполняется, agent.answer на этом ходу
    # не эмитится; ретрай не нужен
    llm = FakeAgentLLM(
        [
            [
                StreamChunk(text_delta="<tool_call>{...} "),
                StreamFinal(
                    model="fake",
                    finish_reason="tool_calls",
                    tool_calls=[
                        ToolCall(id="call-1", name=TOOL_NAME, arguments='{"sql": "SELECT 1"}')
                    ],
                ),
            ],
            _text_turn("5 клиентов"),
        ]
    )
    tool, tracer = FakeTool(), RecordingTracer()
    answer = run_agent_flow(
        "вопрос", llm=llm, tool=tool, vector_store=FakeStore(), ctx=UNIT_CTX, tracer=tracer
    )
    assert answer == "5 клиентов"
    assert len(tool.calls) == 1  # реальный тул исполнен, несмотря на тег в преамбуле
    assert sum(e.event == "agent.answer" for e in tracer.events) == 1
    assert len(llm.calls) == 2


def test_agent_flow_default_cap_is_max_tool_calls_without_override() -> None:
    # Дефолтный кап = MAX_TOOL_CALLS без переопределения (M4 ревью S25 — пин
    # константы тавтологичен, поведение не проверялось): 4-й ход с тулом
    # невозможен — после 3 тул-ходов финальный вызов без tools
    scripts = [_tool_turn() for _ in range(3)] + [_text_turn("Ответ из Observation")]
    llm = FakeAgentLLM(scripts)
    answer = run_agent_flow(
        "вопрос", llm=llm, tool=FakeTool(), vector_store=FakeStore(), ctx=UNIT_CTX
    )
    assert answer == "Ответ из Observation"
    assert len(llm.calls) == 4
    assert sum(1 for c in llm.calls if c["tools"] is not None) == 3
    assert llm.calls[-1]["tools"] is None  # 4-й вызов — финал без тулов


def test_agent_flow_stream_closed_without_final_returns_text() -> None:
    # Стрим закрылся без StreamFinal — «тихая усечённость» (S19 M6, политика
    # incomplete — V4/feat-015): накопленный текст валиден — это ответ,
    # не деградация (M5 ревью S25 — поведение заморожено тестом)
    llm = FakeAgentLLM([[StreamChunk(text_delta="Ответ без финала")]])
    answer = run_agent_flow(
        "вопрос", llm=llm, tool=FakeTool(), vector_store=FakeStore(), ctx=UNIT_CTX
    )
    assert answer == "Ответ без финала"


def test_agent_flow_http_break_degrades_valid_outcome() -> None:
    # C1 (S19) — flow-половина регресса на новом контуре (M12 ревью S25): обрыв
    # ИТЕРАЦИИ стрима через НАСТОЯЩИЙ SDK-клиент → валидный исход (частичный
    # текст + деградация поверх напечатанного), не traceback. Адаптерная половина
    # — test_streaming.py::test_stream_iteration_read_error_maps_to_request_error
    client = openai.OpenAI(
        base_url="https://gateway.test/api/v1",
        api_key="sk-test",
        max_retries=0,
        http_client=httpx.Client(transport=_BreakingTransport(httpx.ReadError("reset"))),
    )
    provider = OpenAIProvider(
        _settings(), client=client, embedding_client=_embed_client([_QUERY_VECTOR])
    )
    printed: list[str] = []
    answer = run_agent_flow(
        "вопрос",
        llm=provider,
        tool=FakeTool(),
        vector_store=FakeStore(),
        ctx=UNIT_CTX,
        printer=printed.append,
    )
    assert answer.startswith("часть \n")  # частичный ответ напечатан до обрыва
    assert "стрим оборван" in answer  # деградация поверх напечатанного (Ловушки-1)
    assert printed[0] == "часть " and printed[-1] == "\n"


def test_agent_flow_injects_join_plan_into_prompt() -> None:
    """S99105: JoinPlan из графа попадает в системный промпт и trace."""
    plan_service = FakePlanService(
        PlanJoinsResult(
            outcome=PlanOutcome.PLAN,
            plan=_join_plan(),
            graph_version=91,
            candidate_tables=["customers", "orders", "campaigns"],
            hit_edge_ids=["e_campaigns_orders"],
        )
    )
    llm = FakeAgentLLM([_tool_turn("SELECT count(*) FROM customers"), _text_turn("Ответ: 5")])
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "Какая выручка у клиентов из Казахстана в рекламных кампаниях?",
        llm=llm,
        tool=FakeTool(),
        vector_store=FakeStore(),
        ctx=UNIT_CTX,
        tracer=tracer,
        plan_joins_service=plan_service,
        permissions={"customers": ["*"], "orders": ["*"], "campaigns": ["*"]},
    )
    assert answer == "Ответ: 5"
    system_prompt = llm.calls[0]["messages"][0]["content"]
    assert "JOIN PLAN" in system_prompt
    assert "customers(customer_id) = orders(customer_id)" in system_prompt
    assert "orders(campaign_id) = campaigns(campaign_id)" in system_prompt
    assert "e_campaigns_orders" in system_prompt
    # usage_notes/assumptions в промпт не подаются как инструкции (правило сессии)
    assert "сохраняет заказы без кампании" not in system_prompt
    assert plan_service.calls[0]["permissions"] == {
        "customers": ["*"],
        "orders": ["*"],
        "campaigns": ["*"],
    }
    assert EVENT_AGENT_PLAN in tracer.names()
    plan_event = next(trace for trace in tracer.events if trace.event == EVENT_AGENT_PLAN)
    assert plan_event.payload["outcome"] == "plan"
    assert plan_event.payload["graph_version"] == 91
    assert plan_event.payload["tables"] == ["customers", "orders", "campaigns"]
    assert [edge["rel_id"] for edge in plan_event.payload["edges"]] == [
        "e_customers_orders",
        "e_campaigns_orders",
    ]


def test_agent_flow_plan_clarify_is_not_degradation() -> None:
    """CLARIFY — штатный «джойн не нужен»: виден в agent.plan, деградации нет."""
    plan_service = FakePlanService(
        PlanJoinsResult(outcome=PlanOutcome.CLARIFY, clarifying_question="уточните")
    )
    llm = FakeAgentLLM([_text_turn("Ответ 42")])
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "Сколько заказов?",
        llm=llm,
        tool=FakeTool(),
        vector_store=FakeStore(),
        ctx=UNIT_CTX,
        tracer=tracer,
        plan_joins_service=plan_service,
        permissions={"orders": ["*"]},
    )
    assert answer == "Ответ 42"
    assert "JOIN PLAN" not in llm.calls[0]["messages"][0]["content"]
    assert EVENT_AGENT_PLAN in tracer.names()
    plan_event = next(trace for trace in tracer.events if trace.event == EVENT_AGENT_PLAN)
    assert plan_event.payload["outcome"] == "clarify"
    assert EVENT_AGENT_DEGRADE not in tracer.names()


def test_agent_flow_plan_no_path_falls_back_with_degrade() -> None:
    """NO_PATH/FAIL: план не в промпте, прогон продолжается retrieval-путём."""
    plan_service = FakePlanService(PlanJoinsResult(outcome=PlanOutcome.NO_PATH))
    llm = FakeAgentLLM([_text_turn("Ответ 42")])
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "Сколько заказов?",
        llm=llm,
        tool=FakeTool(),
        vector_store=FakeStore(),
        ctx=UNIT_CTX,
        tracer=tracer,
        plan_joins_service=plan_service,
        permissions={"orders": ["*"]},
    )
    assert answer == "Ответ 42"
    assert "JOIN PLAN" not in llm.calls[0]["messages"][0]["content"]
    assert EVENT_AGENT_PLAN in tracer.names()
    assert "agent.degrade" in tracer.names()


def test_agent_flow_plan_service_error_falls_back() -> None:
    """Сбой Neo4j/плана — деградация, а не падение ответа."""
    plan_service = FakePlanService(error=RuntimeError("neo4j down"))
    llm = FakeAgentLLM([_text_turn("Ответ 42")])
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "Сколько заказов?",
        llm=llm,
        tool=FakeTool(),
        vector_store=FakeStore(),
        ctx=UNIT_CTX,
        tracer=tracer,
        plan_joins_service=plan_service,
        permissions={"orders": ["*"]},
    )
    assert answer == "Ответ 42"
    assert "agent.degrade" in tracer.names()
    assert EVENT_AGENT_PLAN not in tracer.names()


# --- wiring main → флоу: --plain и дефолт, чистота stdout (D-022) ---
def _agent_container(
    tracer: Any,
    scripts: list[list[Any]] | None = None,
    *,
    plan_joins_service: Any = None,
    planner_dsn: str = "postgresql://planner",
) -> SimpleNamespace:
    llm = FakeAgentLLM(scripts or [_text_turn("Ответ 42")])
    return SimpleNamespace(
        llm=llm,
        run_sql_tool=FakeTool(),
        vector_store=FakeStore(),
        reranker=NoopReranker(),  # S99104: контейнер всегда несёт реранкер
        tracer=tracer,
        # S31: main верифицирует токен ДО флоу и берёт права для схемы промпта
        auth_provider=DevTokenAuth({"u_logist": "dev-logist-token"}),
        permission_store=FakePermissionStore({"orders": ("*",), "customers": ("*",)}),
        # S99105: по умолчанию тестовый контейнер без plan_joins
        plan_joins_service=plan_joins_service,
        settings=SimpleNamespace(
            dev_token=SecretStr("dev-logist-token"),
            agent_planner_dsn=planner_dsn,
        ),
        # S07: графовый драйвер в контейнере — CLI закрывает его в finally
        graph_store=SimpleNamespace(close=lambda: None),
    )


def test_main_default_streams_answer_no_double_print(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    # Дефолт: стрим-флоу печатает дельты сам (включая финальный \n) — повторный
    # print в main задублировал бы ответ; здесь флоу замокан, stdout пуст
    container = _agent_container(RecordingTracer())
    agent_calls: list[dict] = []
    monkeypatch.setattr(
        cli_module, "run_agent_flow", lambda *args, **kw: agent_calls.append(kw) or "Ответ 42"
    )
    monkeypatch.setattr(cli_module, "build_container", lambda **kw: container)
    assert cli_module.main(["--quiet", "Сколько заказов?"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""  # без дубля print и этапов
    assert agent_calls[0]["printer"] is cli_module._print_stdout  # стрим в stdout
    assert agent_calls[0]["tool"] is container.run_sql_tool
    assert agent_calls[0]["vector_store"] is container.vector_store


def test_main_default_stages_go_to_stderr_not_stdout(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    # Живой флоу (мок-LLM): ответ — РОВНО на stdout; этапы — в stderr (ConsoleTracer)
    container = _agent_container(ConsoleTracer())
    monkeypatch.setattr(cli_module, "build_container", lambda **kw: container)
    assert cli_module.main(["Сколько заказов?"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "Ответ 42\n"
    assert "▶ Вопрос" in captured.err  # этапы — в stderr
    assert "Ответ 42" not in captured.err  # текст ответа не в трейсе (Ловушка-4)


def test_main_plain_runs_tool_loop_buffered(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    # --plain — артефакт ДЗ-02: прежний run_tool_loop (буферный complete(),
    # без retrieval/стрима), ответ печатается одним print'ом
    container = _agent_container(RecordingTracer())
    plain_calls: list[dict] = []
    monkeypatch.setattr(
        cli_module, "run_tool_loop", lambda *args, **kw: plain_calls.append(kw) or "Ответ 5"
    )
    agent_calls: list[dict] = []
    monkeypatch.setattr(
        cli_module, "run_agent_flow", lambda *args, **kw: agent_calls.append(kw) or "НЕ ДОЛЖНО"
    )
    monkeypatch.setattr(cli_module, "build_container", lambda **kw: container)
    assert cli_module.main(["--plain", "--quiet", "Сколько всего заказов?"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "Ответ 5\n"  # буферный путь: print(answer)
    assert len(plain_calls) == 1 and agent_calls == []  # дефолтный флоу не вызывался
    assert plain_calls[0]["tool"] is container.run_sql_tool


# --- FSM interrupt-цикл (S08): EOF на stdin — валидный отказ, не traceback ---
def test_fsm_eof_on_stdin_is_valid_refusal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Ревью S08 Minor-6a: закрытый stdin (pipe без ответа) при ожидании ответа —
    # clarification-исход презентационного слоя, не EOFError-traceback
    from text_to_sql_agent.application.use_cases.answer_question import FSMResult

    fsm = SimpleNamespace(
        run=lambda q, *, user_id="", thread_id=None: FSMResult(
            outcome=None,
            state={"clarify_question": "Уточните период", "interrupted": True},
            thread_id=thread_id or "t-fsm",
        ),
        resume=lambda a, *, thread_id, question=None: FSMResult(outcome="done", state={}),
    )
    container = SimpleNamespace(
        auth_provider=SimpleNamespace(verify=lambda token: "u_analyst"),
        answer_question=fsm,
        graph_store=SimpleNamespace(close=lambda: None),
        checkpointer=None,
    )
    monkeypatch.setattr(cli_module, "_run_fsm", cli_module._run_fsm)  # живая функция
    monkeypatch.setattr("builtins.input", lambda *a: (_ for _ in ()).throw(EOFError()))
    exit_code = cli_module._run_fsm(container, "Заказы", token="tok")
    captured = capsys.readouterr()
    assert exit_code == 0  # clarification — содержательный исход с ответом-вопросом
    assert "Исход: clarification" in captured.out
    assert "не получен" in captured.out


def test_agent_flow_gate_denied_stops_after_printed_preamble() -> None:
    # S31 (R2 ARCH-GATE, Ловушка 5): отказ рубежа (acl_denied) после напечатанной
    # преамбулы — штатный исход: напечатанное сохранено, финальный стрим без
    # тулов поверх преамбулы (_stream_outcome), повторов тула нет
    preamble_turn = [
        StreamChunk(text_delta="Считаю клиентов..."),
        StreamFinal(
            model="fake",
            finish_reason="tool_calls",
            tool_calls=[
                ToolCall(
                    id="call-1",
                    name=TOOL_NAME,
                    arguments=json.dumps({"sql": "SELECT salary FROM employees"}),
                )
            ],
        ),
    ]
    llm = FakeAgentLLM([preamble_turn, _text_turn("Часть данных вам недоступна")])
    tool = FakeTool(
        error=ToolGateError("acl_denied", "часть данных по этому вопросу вам недоступна")
    )
    printed: list[str] = []
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "вопрос",
        llm=llm,
        tool=tool,
        vector_store=FakeStore(),
        ctx=UNIT_CTX,
        tracer=tracer,
        printer=printed.append,
    )
    assert printed[0] == "Считаю клиентов..."  # преамбула осталась на экране
    assert "\n" in printed  # M2-разделитель перед финальным ходом
    assert answer == "Часть данных вам недоступна"
    # Финальный ход — БЕЗ тулов (модель формулирует отказ, не ретрай)
    assert llm.calls[1]["tools"] is None
    assert "Повторные вызовы run_sql" in llm.calls[1]["messages"][-1]["content"]
    degrade = [e for e in tracer.events if e.event == "agent.degrade"]
    assert any("acl_denied" in e.payload["reason"] for e in degrade)


def test_agent_flow_stop_answers_every_tool_call_id_in_round() -> None:
    # Re-review S31 I6 (зеркало test_tool_loop.py::test_stop_answers_every_tool_call_id):
    # denied в ПЕРВОМ из двух tool_calls одного хода стрим-контура — второй
    # исполняется, ВСЕ id получают tool-ответ (возврат «break по ходу» дал бы
    # неотвеченный call-2 = 400 шлюза на финальном вызове; дефолтный путь CLI —
    # именно стриминговый, поэтому защита отдельным тестом)
    two_calls_turn = [
        StreamChunk(text_delta="Считаю..."),
        StreamFinal(
            model="fake",
            finish_reason="tool_calls",
            tool_calls=[
                ToolCall(
                    id="call-1",
                    name=TOOL_NAME,
                    arguments=json.dumps({"sql": "SELECT salary FROM employees"}),
                ),
                ToolCall(id="call-2", name=TOOL_NAME, arguments=json.dumps({"sql": "SELECT 1"})),
            ],
        ),
    ]
    llm = FakeAgentLLM([two_calls_turn, _text_turn("Часть данных вам недоступна")])
    tool = FakeTool(
        error=ToolGateError("acl_denied", "часть данных по этому вопросу вам недоступна")
    )
    printed: list[str] = []
    tracer = RecordingTracer()
    answer = run_agent_flow(
        "вопрос",
        llm=llm,
        tool=tool,
        vector_store=FakeStore(),
        ctx=UNIT_CTX,
        tracer=tracer,
        printer=printed.append,
    )
    assert answer == "Часть данных вам недоступна"
    final_msgs = llm.calls[1]["messages"]
    assistant = next(m for m in final_msgs if m["role"] == "assistant")
    assert [tc["id"] for tc in assistant["tool_calls"]] == ["call-1", "call-2"]
    tool_msgs = [m for m in final_msgs if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["call-1", "call-2"]  # I2-инвариант
    assert llm.calls[1]["tools"] is None  # финал без тулов: отказ, не ретрай


def test_main_passes_plan_service_and_permissions(monkeypatch: pytest.MonkeyPatch) -> None:
    # S99105 + S31: main верифицирует токен, берёт права из permission_store и
    # доносит сервис плана + права до run_agent_flow
    plan_service = FakePlanService(
        PlanJoinsResult(outcome=PlanOutcome.PLAN, plan=_join_plan(), graph_version=91)
    )
    container = _agent_container(RecordingTracer(), plan_joins_service=plan_service)
    agent_calls: list[dict] = []
    monkeypatch.setattr(
        cli_module, "run_agent_flow", lambda *args, **kw: agent_calls.append(kw) or "Ответ 42"
    )
    monkeypatch.setattr(cli_module, "build_container", lambda **kw: container)
    assert cli_module.main(["--quiet", "--token", "dev-logist-token", "Сколько заказов?"]) == 0
    assert agent_calls[0]["plan_joins_service"] is plan_service
    assert agent_calls[0]["permissions"] == {"orders": ("*",), "customers": ("*",)}


def test_main_plain_skips_plan_but_passes_permissions(monkeypatch: pytest.MonkeyPatch) -> None:
    # --plain — прежний контур ДЗ-02: план и ролевой retrieval не собираются,
    # но права identity для схемы промпта доходят до run_tool_loop
    container = _agent_container(RecordingTracer(), plan_joins_service=FakePlanService())
    plain_calls: list[dict] = []
    monkeypatch.setattr(
        cli_module, "run_tool_loop", lambda *args, **kw: plain_calls.append(kw) or "Ответ 5"
    )
    monkeypatch.setattr(cli_module, "build_container", lambda **kw: container)
    assert cli_module.main(["--plain", "--quiet", "Сколько заказов?"]) == 0
    assert len(plain_calls) == 1
    assert plain_calls[0]["permissions"] == {"orders": ("*",), "customers": ("*",)}
