"""Unit-тесты узла plan_joins (feat-009, S09 Task 1–3) — на фейках, LLM не вызывается.

Task 1 — валидатор domain/join_plan.py: выдуманный джойн (rel_id вне снапшота)
отсекается — тест-инвариант hw-01 §2.1 «LLM не управляет валидацией» (критерий
приёмки); права deny-by-default; ACL колонок соединения; ≤ 4 таблиц; связность.
Task 2 — гибрид на фейках портов: retrieval-нога, графовая, pre-rank по
retrieval-хитам (intent-фильтр кодом), ранжирование тула (ADR-008).
Task 3 — ретраи M1 (D-016): попытка 2 — та же роль + текст ошибки, попытка 3 —
роль вверх при остатке бюджета с резервом 0.6 ₽ (ruling Q7), иначе честный
отказ; исходы вердиктов (нет пути / уточнение / fail) — без выдуманных планов.
Q2 — маппинг left/right реестра ↔ направление обхода (ruling ARCH-GATE S09).
"""

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import pytest

from text_to_sql_agent.application.ports.edge_proposal_store import EdgeProposalError
from text_to_sql_agent.application.ports.llm_provider import (
    BudgetExceededError,
    LLMRequestError,
    LLMResponse,
    Role,
    ToolCall,
    Usage,
)
from text_to_sql_agent.application.ports.permission_store import (
    RightsUnavailableError,
    TableMetadata,
)
from text_to_sql_agent.application.ports.schema_graph_store import (
    EdgeSemantics,
    JoinEdge,
    JoinPath,
    SchemaGraphError,
)
from text_to_sql_agent.application.ports.vector_store import (
    DocKind,
    KnowledgeDocument,
    VectorStoreError,
)
from text_to_sql_agent.application.services.entity_resolver import EntityResolver
from text_to_sql_agent.application.services.join_plan_mapping import (
    columns_for_direction as _columns_for_direction,
)
from text_to_sql_agent.application.services.join_plan_mapping import (
    fanout_one_side as _fanout_one_side,
)
from text_to_sql_agent.application.services.plan_joins_node import make_plan_joins_node
from text_to_sql_agent.application.services.plan_joins_service import (
    PathRanking,
    PlanJoinsResult,
    PlanJoinsService,
    PlanOutcome,
    _parse_ranking,
)
from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.domain.join_plan import (
    MAX_JOIN_PLAN_TABLES,
    JoinPlan,
    JoinPlanEdge,
    plan_rel_ids,
    validate_join_plan,
)
from text_to_sql_agent.domain.skeleton import build_skeleton

CTX = RunContext(trace_id="unit-plan-joins", user_id="u_logist")
PERMISSIONS_ALL = {
    "customers": ["*"],
    "orders": ["*"],
    "campaigns": ["*"],
    "order_items": ["*"],
    "products": ["*"],
}
_QUESTION = "сводные показатели по рекламе"

# S99042: метаданные каталога agent_data_sources (seed миграции 0016)
_DEMO_METADATA: dict[str, TableMetadata] = {
    "customers": TableMetadata("customers", aliases=("клиент", "покупател")),
    "campaigns": TableMetadata("campaigns", aliases=("кампани",)),
    "products": TableMetadata("products", aliases=("товар", "продукт")),
    "orders": TableMetadata("orders", aliases=("заказ",)),
    "order_items": TableMetadata("order_items", aliases=("позици",)),
    "employees": TableMetadata("employees", aliases=("сотрудник",)),
    "bonuses": TableMetadata("bonuses", aliases=("преми", "бонус")),
}

_FIRST_TOUCH_NOTE = (
    "«пришли из рекламы» = first-touch: первый заказ клиента из ads-кампании; "
    "any-touch завышает цифру; campaign_id надёжен с 2026-03"
)

# Семантика демо-рёбер (миграции 0003/0008, ADR-006 §4.1) — extended-поля Q2.
_REGISTRY_SEM: dict[str, EdgeSemantics] = {
    "e_customers_orders": EdgeSemantics(
        rel_id="e_customers_orders",
        join_type="inner",
        meaning="клиент разместил заказ",
        usage_notes="customers.created_at — критерий «новый клиент» (по created_at)",
        intent_tags=["buyer", "client"],
        left_table="customers",
        left_columns=("customer_id",),
        right_table="orders",
        right_columns=("customer_id",),
        cardinality="1:n",
    ),
    "e_campaigns_orders": EdgeSemantics(
        rel_id="e_campaigns_orders",
        join_type="inner",
        meaning="заказ атрибутирован кампании",
        usage_notes=_FIRST_TOUCH_NOTE,
        intent_tags=["attribution", "ads"],
        left_table="campaigns",
        left_columns=("campaign_id",),
        right_table="orders",
        right_columns=("campaign_id",),
        cardinality="n:1",
    ),
    "e_orders_items": EdgeSemantics(
        rel_id="e_orders_items",
        join_type="inner",
        meaning="заказ раскрывается в позиции",
        usage_notes="агрегация поверх ребра только с предагрегацией в CTE (fanout_guard, ADR-004)",
        intent_tags=["items", "basket"],
        left_table="orders",
        left_columns=("order_id",),
        right_table="order_items",
        right_columns=("order_id",),
        cardinality="1:n",
        fanout_guard=True,
    ),
    "e_products_items": EdgeSemantics(
        rel_id="e_products_items",
        join_type="inner",
        meaning="товар продаётся в позициях заказов",
        usage_notes="агрегация поверх ребра — предагрегация (fanout_guard)",
        intent_tags=["sku", "product"],
        left_table="products",
        left_columns=("product_id",),
        right_table="order_items",
        right_columns=("product_id",),
        cardinality="1:n",
        fanout_guard=True,
    ),
    "e_employees_bonuses": EdgeSemantics(
        rel_id="e_employees_bonuses",
        join_type="left",
        meaning="сотрудник получил премию (или нет)",
        usage_notes="LEFT JOIN … IS NULL — «не был премирован»; bonuses не у всех сотрудников",
        intent_tags=["bonus", "hr"],
        left_table="employees",
        left_columns=("employee_id",),
        right_table="bonuses",
        right_columns=("employee_id",),
        cardinality="1:n",
    ),
}


def _path(*edges: tuple[str, str, str, float], total: float) -> JoinPath:
    """JoinPath из кортежей (rel_id, from, to, weight)."""
    return JoinPath(
        edges=[JoinEdge(rel_id=r, from_table=f, to_table=t, weight=w) for r, f, t, w in edges],
        total_weight=total,
    )


_DEMO_PATH = _path(
    ("e_customers_orders", "customers", "orders", 1.0),
    ("e_campaigns_orders", "orders", "campaigns", 1.2),
    total=2.2,
)


class ScriptedLLM:
    """Fake LLMProvider: embed возвращает константу, complete — сценарий ответов."""

    def __init__(
        self,
        *,
        embedding: list[float] | None = None,
        results: list[LLMResponse | Exception] | None = None,
    ) -> None:
        self.embed_calls: list[Sequence[str]] = []
        self.complete_calls: list[tuple[Role, list[dict[str, str]], Any]] = []
        self._embedding = embedding or [0.1, 0.2, 0.3, 0.4]
        self._results = list(results or [])

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.embed_calls.append(texts)
        return [list(self._embedding) for _ in texts]

    def complete(self, role: Role, messages: Any, *, tools: Any = None) -> LLMResponse:
        self.complete_calls.append((role, list(messages), tools))
        if not self._results:
            raise AssertionError("complete вызван чаще, чем сценарий")
        item = self._results.pop(0)
        if isinstance(item, Exception):  # BL-082: отказ адаптера в середине узла
            raise item
        return item


class StaticVectorStore:
    """Fake VectorStore: фиксированные документы (или сбой)."""

    def __init__(self, documents: list[KnowledgeDocument] | Exception) -> None:
        self._documents = documents
        self.search_kwargs: list[dict[str, Any]] = []
        self.last_returned: list[KnowledgeDocument] = []

    def search(
        self,
        query: str,
        query_embedding: list[float],
        *,
        ctx: RunContext,
        top_k: int,
        **kwargs: Any,
    ) -> list[KnowledgeDocument]:
        # Сигнатура гибрида S26: текст запроса (FTS-нога) + вектор (dense)
        self.search_kwargs.append({"top_k": top_k, **kwargs})
        if isinstance(self._documents, Exception):
            raise self._documents
        documents = list(self._documents)
        # Как реальный порт: если передан doc_kinds, выдача фильтруется (шум/кураторы)
        doc_kinds = kwargs.get("doc_kinds")
        if doc_kinds is not None:
            documents = [doc for doc in documents if doc.doc_kind in doc_kinds]
        self.last_returned = documents[:top_k]
        return self.last_returned


class ScriptedGraphStore:
    """Fake SchemaGraphStore: пути по парам + семантика по rel_id (или сбои).

    version — ревизия снапшота; sequence версий (список) имитирует конкурентный
    sync-graph между запросами (регресс ревью I6).
    """

    def __init__(
        self,
        paths: dict[tuple[str, str], list[JoinPath]],
        *,
        version: int | list[int] = 13,
        sem: dict[str, EdgeSemantics] | None = None,
        paths_error: str | None = None,
        semantics_error: str | None = None,
        version_error: str | None = None,
    ) -> None:
        self.calls: list[tuple[str, str, frozenset[str], int]] = []
        self._paths = paths
        self._version: int = version if isinstance(version, int) else 0
        self._version_sequence = version if isinstance(version, list) else None
        self._sem = sem or _REGISTRY_SEM
        self._paths_error = paths_error
        self._semantics_error = semantics_error
        self._version_error = version_error

    def graph_version(self) -> int:
        if self._version_error:
            raise SchemaGraphError(self._version_error)
        if self._version_sequence:
            self._version = self._version_sequence.pop(0)
        return self._version

    def find_join_paths(
        self,
        from_table: str,
        to_table: str,
        *,
        ctx: RunContext,
        allowed_tables: frozenset[str],
        k: int,
    ) -> list[JoinPath]:
        self.calls.append((from_table, to_table, allowed_tables, k))
        if self._paths_error:
            raise SchemaGraphError(self._paths_error)
        return self._paths.get((from_table, to_table), [])[:k]

    def path_semantics(self, edge_ids: list[str], *, ctx: RunContext) -> list[EdgeSemantics]:
        if self._semantics_error:
            raise SchemaGraphError(self._semantics_error)
        missing = [rel for rel in edge_ids if rel not in self._sem]
        if missing:
            raise SchemaGraphError(f"рёбра отсутствуют в active-реестре: {missing}")
        return [self._sem[rel] for rel in edge_ids]


class RecordingProposals:
    """Fake EdgeProposalStore: запись вызовов (или сбой)."""

    def __init__(self, error: str | None = None) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self._error = error

    def record_missing_edge(
        self, *, left_table: str, right_table: str, question_sample: str, ctx: RunContext
    ) -> None:
        self.calls.append((left_table, right_table, question_sample))
        if self._error:
            raise EdgeProposalError(self._error)


def _service(
    llm: ScriptedLLM,
    vector_store: StaticVectorStore,
    graph_store: ScriptedGraphStore,
    proposals: RecordingProposals,
    budget: Callable[[], float] | None = None,
    table_metadata: Callable[[], Mapping[str, TableMetadata]] | None = None,
) -> PlanJoinsService:
    return PlanJoinsService(
        llm=llm,
        vector_store=vector_store,
        graph_store=graph_store,
        edge_proposals=proposals,
        budget_remaining_roubles=budget,
        entity_resolver=EntityResolver(),
        table_metadata=table_metadata or (lambda: _DEMO_METADATA),
    )


def _tool_response(args: dict[str, Any] | str) -> LLMResponse:
    arguments = json.dumps(args, ensure_ascii=False) if isinstance(args, dict) else args
    return LLMResponse(
        tool_calls=[ToolCall(id="c1", name="rank_paths", arguments=arguments)],
        usage=Usage(tokens_in=10, tokens_out=5),
        model="fake",
    )


def _text_response(text: str) -> LLMResponse:
    return LLMResponse(text=text, usage=Usage(), model="fake")


def _rel_doc() -> KnowledgeDocument:
    return KnowledgeDocument(
        doc_kind=DocKind.RELATIONSHIP,
        table_name="orders",
        referenced_tables=["orders", "campaigns"],
        content="заказ атрибутирован кампании (first-touch)",
        model_version="bge-m3",
        source_ref="rel:e_campaigns_orders",
        score=0.9,
    )


def _ddl_doc(table: str) -> KnowledgeDocument:
    return KnowledgeDocument(
        doc_kind=DocKind.DDL,
        table_name=table,
        referenced_tables=[table],
        content=f"DDL {table}",
        model_version="bge-m3",
        source_ref=f"ddl:{table}",
        score=0.5,
    )


def _demo_docs() -> list[KnowledgeDocument]:
    return [_rel_doc(), _ddl_doc("customers"), _ddl_doc("orders")]


# --- Task 1: валидатор (domain/join_plan.py) ---


def _demo_plan(**overrides: Any) -> JoinPlan:
    edges = [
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
    ]
    fields: dict[str, Any] = {
        "tables": ["customers", "orders", "campaigns"],
        "edges": edges,
        "graph_version": 13,
    }
    fields.update(overrides)
    return JoinPlan(**fields)


def test_plan_rel_ids_single_source_for_state_and_retry_context() -> None:
    """BL-066.4: один хелпер rel_id-набора — dict-state (node) и retry-контекст (сервис)."""
    plan = _demo_plan()
    dumped = plan.model_dump()
    assert plan_rel_ids(dumped) == frozenset(edge.rel_id for edge in plan.edges)
    # Битые входы — пустое множество: анти-повтор не срабатывает (fail-open),
    # полный ограничитель цикла — fuse ≤ 3 (S34)
    assert plan_rel_ids(None) == frozenset()
    assert plan_rel_ids({"edges": "мусор"}) == frozenset()
    assert plan_rel_ids({"edges": [{"rel_id": ""}, "мусор"]}) == frozenset()


def test_validator_accepts_consistent_plan() -> None:
    assert (
        validate_join_plan(
            _demo_plan(),
            permissions=PERMISSIONS_ALL,
            active_rel_ids=frozenset({"e_customers_orders", "e_campaigns_orders"}),
        )
        == []
    )


def test_validator_cuts_invented_join() -> None:
    """Критерий приёмки: подсунутый выдуманный джойн отсекается (hw-01 §2.1)."""
    hallucinated = JoinPlanEdge(
        rel_id="e_customers_campaigns",
        from_table="customers",
        to_table="campaigns",
        from_columns=("customer_id",),
        to_columns=("campaign_id",),
        join_type="inner",
    )
    issues = validate_join_plan(
        _demo_plan(edges=[hallucinated], tables=["customers", "campaigns"]),
        permissions=PERMISSIONS_ALL,
        active_rel_ids=frozenset({"e_customers_orders", "e_campaigns_orders"}),
    )
    assert any("выдуманный джойн" in issue and "e_customers_campaigns" in issue for issue in issues)


def test_validator_denies_table_outside_rights() -> None:
    issues = validate_join_plan(
        _demo_plan(),
        permissions={"customers": ["*"], "orders": ["*"]},  # campaigns нет в правах
        active_rel_ids=frozenset({"e_customers_orders", "e_campaigns_orders"}),
    )
    assert any("campaigns" in issue and "вне прав" in issue for issue in issues)


def test_validator_join_key_acl_blocks_edge() -> None:
    """ACL колонок соединения: ребро без доступа к ключам недоступно целиком."""
    issues = validate_join_plan(
        _demo_plan(),
        permissions={
            "customers": ["customer_id", "name"],
            "orders": ["customer_id", "campaign_id", "total"],
            "campaigns": ["campaign_id"],
        },
        active_rel_ids=frozenset({"e_customers_orders", "e_campaigns_orders"}),
    )
    assert issues == []  # все ключи джойна покрываются перечисленными колонками

    issues = validate_join_plan(
        _demo_plan(),
        permissions={
            "customers": ["name"],
            "orders": ["customer_id"],
            "campaigns": ["campaign_id"],
        },
        active_rel_ids=frozenset({"e_customers_orders", "e_campaigns_orders"}),
    )
    assert any("customer_id" in issue and "недоступно целиком" in issue for issue in issues)


def test_join_plan_model_caps_four_tables() -> None:
    """Структурная граница — в самой модели (pydantic max_length): 5-я таблица не строится."""
    from pydantic import ValidationError

    tables = ["customers", "orders", "campaigns", "order_items", "products"]
    with pytest.raises(ValidationError):
        _demo_plan(tables=tables)
    assert MAX_JOIN_PLAN_TABLES == 4  # инвариант hw-01 (JoinPlan ≤ 4 таблиц)


def test_validator_connectivity_and_dangling() -> None:
    # связность: ребро соединяет customers→orders, campaigns вне цепочки
    partial = JoinPlanEdge(
        rel_id="e_customers_orders",
        from_table="customers",
        to_table="orders",
        from_columns=("customer_id",),
        to_columns=("customer_id",),
        join_type="inner",
    )
    issues = validate_join_plan(
        _demo_plan(tables=["customers", "orders", "campaigns"], edges=[partial]),
        permissions=PERMISSIONS_ALL,
        active_rel_ids=frozenset({"e_customers_orders"}),
    )
    assert any("не связный" in issue for issue in issues)
    assert any("campaigns" in issue and "не задействованы" in issue for issue in issues)

    # фантом: ребро ссылается на таблицу вне списка плана
    issues = validate_join_plan(
        _demo_plan(tables=["customers", "orders"]),
        permissions=PERMISSIONS_ALL,
        active_rel_ids=frozenset({"e_customers_orders", "e_campaigns_orders"}),
    )
    assert any("вне списка плана" in issue and "campaigns" in issue for issue in issues)


# --- Q2: маппинг left/right реестра ↔ направление обхода ---


def test_columns_follow_natural_direction() -> None:
    edge = JoinEdge(rel_id="r1", from_table="customers", to_table="orders", weight=1.0)
    from_columns, to_columns = _columns_for_direction(edge, _REGISTRY_SEM["e_customers_orders"])
    assert from_columns == ("customer_id",) and to_columns == ("customer_id",)

    sem = EdgeSemantics(
        rel_id="r2",
        join_type="inner",
        meaning="m",
        left_table="a",
        left_columns=("a_key",),
        right_table="b",
        right_columns=("b_key",),
    )
    natural = JoinEdge(rel_id="r2", from_table="a", to_table="b", weight=1.0)
    assert _columns_for_direction(natural, sem) == (("a_key",), ("b_key",))


def test_columns_follow_reversed_direction() -> None:
    """Обход против реестра: ключи разворачиваются (JoinEdge развёрнут, джойн симметричен)."""
    sem = EdgeSemantics(
        rel_id="r3",
        join_type="inner",
        meaning="m",
        left_table="campaigns",
        left_columns=("camp_key",),
        right_table="orders",
        right_columns=("ord_key",),
    )
    reversed_edge = JoinEdge(rel_id="r3", from_table="orders", to_table="campaigns", weight=1.0)
    assert _columns_for_direction(reversed_edge, sem) == (("ord_key",), ("camp_key",))


def test_columns_fail_closed_on_registry_drift() -> None:
    sem = EdgeSemantics(
        rel_id="r4", join_type="inner", meaning="m", left_table="x", left_columns=("k",)
    )
    edge = JoinEdge(rel_id="r4", from_table="a", to_table="b", weight=1.0)
    with pytest.raises(ValueError, match="не совпадает с реестром"):
        _columns_for_direction(edge, sem)


# --- Task 2: гибридный сценарий на фейках ---


def test_demo_question_builds_plan_with_single_table_options() -> None:
    """Демо ДЗ-04: путь и одно-табличные варианты ранжируются моделью; выбран путь."""
    llm = ScriptedLLM(results=[_tool_response({"ranking": [0]})])
    # Пара (campaigns, customers) — единственная со связным путём; порядок
    # кандидатов задают retrieval-доки ([orders, campaigns, customers]).
    graph = ScriptedGraphStore({("campaigns", "customers"): [_DEMO_PATH]})
    proposals = RecordingProposals()
    result = _service(llm, StaticVectorStore(_demo_docs()), graph, proposals).plan(
        _QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL
    )
    assert result.outcome is PlanOutcome.PLAN
    assert result.graph_version == 13
    assert result.plan is not None
    assert result.plan.tables == ["customers", "orders", "campaigns"]
    assert [edge.rel_id for edge in result.plan.edges] == [
        "e_customers_orders",
        "e_campaigns_orders",
    ]
    assert result.plan.assumptions == [
        "customers.created_at — критерий «новый клиент» (по created_at)",
        _FIRST_TOUCH_NOTE,
    ]
    assert result.hit_edge_ids == ["e_campaigns_orders"]
    # Права переданы в граф deny-by-default (S00 контракт 3)
    assert graph.calls and graph.calls[0][2] == frozenset(PERMISSIONS_ALL)
    assert len(llm.complete_calls) == 1  # путь + одно-табличные варианты — есть выбор


def test_llm_can_choose_single_table_over_join() -> None:
    """S99041: модель выбирает одно-табличный вариант вместо лишнего JOIN."""
    path = _path(("e_orders_items", "orders", "order_items", 0.9), total=0.9)
    graph = ScriptedGraphStore({("orders", "order_items"): [path]})
    docs = [_ddl_doc("orders"), _ddl_doc("order_items")]
    llm = ScriptedLLM(results=[_tool_response({"ranking": [1]})])
    result = _service(llm, StaticVectorStore(docs), graph, RecordingProposals()).plan(
        _QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL
    )
    assert result.outcome is PlanOutcome.PLAN
    assert result.plan is not None
    assert result.plan.tables == ["orders"]
    assert result.plan.edges == []


def test_llm_ranking_selects_winner() -> None:
    path_a = _path(("e_campaigns_orders", "orders", "campaigns", 1.2), total=1.2)
    path_b = _path(("e_customers_orders", "orders", "customers", 1.0), total=1.0)
    path_c = _path(
        ("e_customers_orders", "customers", "orders", 1.0),
        ("e_campaigns_orders", "orders", "campaigns", 1.2),
        total=2.2,
    )
    graph = ScriptedGraphStore(
        {
            ("orders", "campaigns"): [path_a],
            ("orders", "customers"): [path_b],
            ("campaigns", "customers"): [path_c],
        }
    )
    llm = ScriptedLLM(results=[_tool_response({"ranking": [1, 0, 2]})])
    result = _service(llm, StaticVectorStore(_demo_docs()), graph, RecordingProposals()).plan(
        _QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL
    )
    assert result.outcome is PlanOutcome.PLAN
    assert result.plan is not None and result.plan.tables == path_c.tables
    assert [call[0] for call in llm.complete_calls] == ["cheap"]  # попытка 1 — матрица ADR-007
    _, messages, tools = llm.complete_calls[0]
    assert tools is not None and tools[0]["function"]["name"] == "rank_paths"  # ADR-008: тул
    payload = json.loads(messages[1]["content"].split("Кандидаты путей (JSON):\n", 1)[1])
    assert payload[0]["index"] == 0 and payload[0]["tables"] == path_a.tables
    assert payload[1]["tables"] == path_c.tables
    # pre-rank: пути с retrieval-подтверждённым ребром, затем короткие


def test_ranking_payload_includes_fanout_guard() -> None:
    """S99043 Task 2: payload ранжировщика несёт fanout_guard из EdgeSemantics."""
    path = _path(
        ("e_customers_orders", "customers", "orders", 1.0),
        ("e_orders_items", "orders", "order_items", 0.9),
        total=1.9,
    )
    graph = ScriptedGraphStore({("customers", "order_items"): [path]})
    llm = ScriptedLLM(results=[_tool_response({"ranking": [0]})])
    result = _service(
        llm,
        StaticVectorStore([_ddl_doc("customers"), _ddl_doc("order_items")]),
        graph,
        RecordingProposals(),
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.PLAN
    _, messages, _ = llm.complete_calls[0]
    payload = json.loads(messages[1]["content"].split("Кандидаты путей (JSON):\n", 1)[1])
    edges = payload[0]["edges"]
    assert [edge["fanout_guard"] for edge in edges] == [False, True]


def test_hit_edge_prefilter_ranks_lighter_path_first() -> None:
    """Intent-фильтр кодом (Task 2): путь с retrieval-подтверждённым ребром — вперёд по весу."""
    light_hit = _path(("e_customers_orders", "orders", "customers", 1.0), total=1.0)
    heavy_no_hit = _path(("e_orders_items", "orders", "order_items", 2.0), total=2.0)
    graph = ScriptedGraphStore(
        {
            ("orders", "customers"): [light_hit],
            ("orders", "order_items"): [heavy_no_hit],
        }
    )
    docs = [
        KnowledgeDocument(
            doc_kind=DocKind.RELATIONSHIP,
            table_name="orders",
            referenced_tables=["orders", "customers"],
            content="клиент разместил заказ",
            model_version="bge-m3",
            source_ref="rel:e_customers_orders",
        ),
        _ddl_doc("order_items"),
    ]
    llm = ScriptedLLM(results=[_tool_response({"ranking": [0]})])
    result = _service(llm, StaticVectorStore(docs), graph, RecordingProposals()).plan(
        _QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL
    )
    assert result.outcome is PlanOutcome.PLAN
    _, messages, _ = llm.complete_calls[0]
    payload = json.loads(messages[1]["content"].split("Кандидаты путей (JSON):\n", 1)[1])
    assert payload[0]["tables"] == ["orders", "customers"]  # hit-путь легче, но впереди


def test_weight_tie_clarifies_not_escalates() -> None:
    """Равные кандидаты → исход «уточнение» (ADR-007: не эскалация; interrupt — V4/S08)."""
    path_a = _path(("e_campaigns_orders", "orders", "campaigns", 1.2), total=1.2)
    path_b = _path(("e_customers_orders", "orders", "customers", 1.2), total=1.2)
    graph = ScriptedGraphStore(
        {("orders", "campaigns"): [path_a], ("orders", "customers"): [path_b]}
    )
    llm = ScriptedLLM(results=[_tool_response({"ranking": [0]})])
    result = _service(llm, StaticVectorStore(_demo_docs()), graph, RecordingProposals()).plan(
        _QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL
    )
    assert result.outcome is PlanOutcome.CLARIFY
    assert result.plan is None
    # Q4 S60: уточнение — бизнес-смыслом связи (meaning), не именами таблиц
    assert "заказ атрибутирован кампании" in (result.clarifying_question or "")


def test_llm_ambiguous_uses_its_clarifying_question() -> None:
    path_a = _path(("e_campaigns_orders", "orders", "campaigns", 1.2), total=1.2)
    path_b = _path(("e_customers_orders", "orders", "customers", 1.0), total=1.0)
    graph = ScriptedGraphStore(
        {("orders", "campaigns"): [path_a], ("orders", "customers"): [path_b]}
    )
    llm = ScriptedLLM(
        results=[
            _tool_response(
                {"ranking": [0], "ambiguous": True, "clarifying_question": "Какая атрибуция?"}
            )
        ]
    )
    result = _service(llm, StaticVectorStore(_demo_docs()), graph, RecordingProposals()).plan(
        _QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL
    )
    assert result.outcome is PlanOutcome.CLARIFY
    assert result.clarifying_question == "Какая атрибуция?"


def test_single_candidate_table_builds_single_table_plan() -> None:
    """S99041: одна таблица в мире кандидатов → одно-табличный план без JOIN и LLM."""
    result = _service(
        ScriptedLLM(),
        StaticVectorStore([_ddl_doc("customers")]),
        ScriptedGraphStore({}),
        RecordingProposals(),
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.PLAN
    assert result.plan is not None
    assert result.plan.tables == ["customers"]
    assert result.plan.edges == []


def test_no_candidates_clarifies() -> None:
    """Пустой retrieval → честное уточнение, не одно-табличный план."""
    result = _service(
        ScriptedLLM(),
        StaticVectorStore([]),
        ScriptedGraphStore({}),
        RecordingProposals(),
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.CLARIFY
    assert result.clarifying_question and "Уточните" in result.clarifying_question


# --- Task 3: ретраи M1 (D-016) ---


def _multi_path_graph() -> ScriptedGraphStore:
    path_a = _path(("e_campaigns_orders", "orders", "campaigns", 1.2), total=1.2)
    path_b = _path(("e_customers_orders", "orders", "customers", 1.0), total=1.0)
    return ScriptedGraphStore(
        {("orders", "campaigns"): [path_a], ("orders", "customers"): [path_b]}
    )


def test_retry_m1_same_role_then_escalation() -> None:
    """Попытка 2 — та же роль + текст ошибки; попытка 3 — роль вверх (D-016)."""
    llm = ScriptedLLM(
        results=[
            _text_response("не то"),  # попытка 1: нет тула
            _tool_response('{"ranking": [7]}'),  # попытка 2: выдуманный индекс
            _tool_response({"ranking": [0]}),  # попытка 3 (mid): валидно
        ]
    )
    result = _service(
        llm, StaticVectorStore(_demo_docs()), _multi_path_graph(), RecordingProposals()
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.PLAN
    assert [call[0] for call in llm.complete_calls] == ["cheap", "cheap", "mid"]
    # M1-контекст ретрая: последний выход + текст ошибки, не цепочка попыток
    attempt2 = llm.complete_calls[1][1]
    assert any("Ошибка предыдущей попытки" in m["content"] for m in attempt2)
    assert any("не содержит вызова тула" in m["content"] for m in attempt2)
    assert not any("существующие индексы" in m["content"] for m in attempt2)
    attempt3 = llm.complete_calls[2][1]
    assert any("существующие индексы" in m["content"] for m in attempt3)


def test_escalation_blocked_by_budget_reserve() -> None:
    """Ловушка-4: остаток не покрывает резерв 0.6 ₽ → честный отказ, не эскалация."""
    llm = ScriptedLLM(results=[_text_response("нет"), _text_response("снова нет")])
    result = _service(
        llm,
        StaticVectorStore(_demo_docs()),
        _multi_path_graph(),
        RecordingProposals(),
        budget=lambda: 0.5,
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.FAIL
    assert "0.6" in (result.error or "")
    assert len(llm.complete_calls) == 2  # третья попытка не выполнялась
    assert result.clarifying_question  # fail несёт уточняющий вопрос


def test_escalation_allowed_with_enough_budget() -> None:
    llm = ScriptedLLM(
        results=[
            _text_response("нет"),
            _text_response("снова нет"),
            _tool_response({"ranking": [0]}),
        ]
    )
    result = _service(
        llm,
        StaticVectorStore(_demo_docs()),
        _multi_path_graph(),
        RecordingProposals(),
        budget=lambda: 5.0,
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.PLAN
    assert [call[0] for call in llm.complete_calls] == ["cheap", "cheap", "mid"]


def test_call_limit_cuts_ranking_retries_and_names_cap() -> None:
    """D-053: лимит визита из остатка капа — один вызов ранжирования, причина в тексте."""
    llm = ScriptedLLM(results=[_text_response("x")])
    result = _service(
        llm, StaticVectorStore(_demo_docs()), _multi_path_graph(), RecordingProposals()
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL, max_llm_calls=1)
    assert result.outcome is PlanOutcome.FAIL
    assert len(llm.complete_calls) == 1
    assert "1 из 3" in (result.error or "")
    assert "остаток глобального капа" in (result.error or "")


def test_retries_exhausted_honest_fail() -> None:
    """Исчерпание ретраев → fail с уточняющим вопросом, НЕ выдуманный план."""
    llm = ScriptedLLM(results=[_text_response("x"), _text_response("y"), _text_response("z")])
    result = _service(
        llm, StaticVectorStore(_demo_docs()), _multi_path_graph(), RecordingProposals()
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.FAIL
    assert result.plan is None
    assert result.clarifying_question and "уточните" in result.clarifying_question
    assert len(llm.complete_calls) == 3


def test_provider_failure_fails_without_retries() -> None:
    """Политика провайдера исчерпана (backoff/breaker) — ретрай M1 поверх неё не делается."""

    class FailingOnce(ScriptedLLM):
        def complete(self, role: Role, messages: Any, *, tools: Any = None) -> LLMResponse:
            self.complete_calls.append((role, list(messages), tools))
            raise LLMRequestError("шлюз не ответил")

    llm2 = FailingOnce()
    result = _service(
        llm2, StaticVectorStore(_demo_docs()), _multi_path_graph(), RecordingProposals()
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.FAIL
    assert "шлюз не ответил" in (result.error or "")
    assert len(llm2.complete_calls) == 1


# --- Task 4: заявки при «нет активного пути» ---


def test_no_path_records_proposals_and_degrades() -> None:
    proposals = RecordingProposals()
    result = _service(
        ScriptedLLM(), StaticVectorStore(_demo_docs()), ScriptedGraphStore({}), proposals
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.NO_PATH
    assert result.plan is None
    assert {("orders", "campaigns"), ("orders", "customers"), ("campaigns", "customers")} == {
        (left, right) for left, right, _ in proposals.calls
    }
    assert all(sample == _QUESTION for _, _, sample in proposals.calls)
    assert "заявки записаны" in (result.error or "")
    assert result.clarifying_question


def test_no_path_survives_proposal_write_failure() -> None:
    proposals = RecordingProposals(error="заявку записать не удалось: permission denied")
    result = _service(
        ScriptedLLM(), StaticVectorStore(_demo_docs()), ScriptedGraphStore({}), proposals
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.NO_PATH
    assert "заявку записать не удалось" in (result.error or "")


def test_retrieval_failure_fails_without_proposal() -> None:
    """S00 правило 8: retrieval недоступен — fail БЕЗ заявки (пары не известны)."""
    proposals = RecordingProposals()
    result = _service(
        ScriptedLLM(),
        StaticVectorStore(VectorStoreError("pg недоступен")),
        ScriptedGraphStore({}),
        proposals,
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.FAIL
    assert "retrieval недоступен" in (result.error or "")
    assert proposals.calls == []


def test_graph_failure_fails_without_proposal() -> None:
    """Сбой снапшота — не факт отсутствия пути: заявки нет (Ловушка-3)."""
    proposals = RecordingProposals()
    result = _service(
        ScriptedLLM(),
        StaticVectorStore(_demo_docs()),
        ScriptedGraphStore({}, paths_error="Neo4j недоступен"),
        proposals,
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.FAIL
    assert proposals.calls == []


def test_semantics_drift_fails_closed() -> None:
    path = _path(("e_ghost_edge", "orders", "campaigns", 1.0), total=1.0)
    graph = ScriptedGraphStore(
        {("orders", "campaigns"): [path]}, semantics_error="дрейф граф↔реестр"
    )
    result = _service(
        ScriptedLLM(), StaticVectorStore(_demo_docs()), graph, RecordingProposals()
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.FAIL
    assert "дрейф" in (result.error or "")


# --- Разбор выхода тула rank_paths (ADR-008) ---


def test_parse_ranking_contracts() -> None:
    with pytest.raises(ValueError, match="не содержит вызова тула"):
        _parse_ranking(_text_response("json в тексте"), 3)
    double = LLMResponse(
        tool_calls=[
            ToolCall(id="a", name="rank_paths", arguments='{"ranking":[0]}'),
            ToolCall(id="b", name="rank_paths", arguments='{"ranking":[1]}'),
        ],
        model="fake",
    )
    with pytest.raises(ValueError, match="один вызов тула"):
        _parse_ranking(double, 3)
    with pytest.raises(ValueError, match="не JSON"):
        _parse_ranking(_tool_response("{битый"), 3)
    with pytest.raises(ValueError, match="не соответствует схеме"):
        _parse_ranking(_tool_response('{"ranking": "ноль"}'), 3)
    with pytest.raises(ValueError, match="выдуманных путей не существует"):
        _parse_ranking(_tool_response('{"ranking": [9]}'), 3)
    with pytest.raises(ValueError, match="дубликаты индексов"):
        _parse_ranking(_tool_response('{"ranking": [0, 0]}'), 3)
    parsed = _parse_ranking(_tool_response({"ranking": [1, 0], "ambiguous": True}), 3)
    assert parsed == PathRanking(ranking=[1, 0], ambiguous=True)


# --- Fix-волна ревью (регрессионные тесты) ---


def test_snapshot_unloaded_fails_without_proposals() -> None:
    """I1: graph_version=0 — снапшот не загружен; это НЕ «чистое нет пути»: без заявок."""
    proposals = RecordingProposals()
    result = _service(
        ScriptedLLM(),
        StaticVectorStore(_demo_docs()),
        ScriptedGraphStore({}, version=0),
        proposals,
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.FAIL
    assert "sync-graph" in (result.error or "")
    assert proposals.calls == []


def test_snapshot_version_change_fails_closed() -> None:
    """I6: конкурентный sync-graph между запросами пар — пин снапшота ловит, плана нет."""
    graph = ScriptedGraphStore({}, version=[13, 14])
    result = _service(
        ScriptedLLM(), StaticVectorStore(_demo_docs()), graph, RecordingProposals()
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.FAIL
    assert "изменился во время планирования" in (result.error or "")


def test_no_path_without_proposal_write_honest_question() -> None:
    """I2: отказ записи заявки — вопрос не утверждает «заявка отправлена»."""
    proposals = RecordingProposals(error="permission denied")
    result = _service(
        ScriptedLLM(), StaticVectorStore(_demo_docs()), ScriptedGraphStore({}), proposals
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.NO_PATH
    assert "заявка отправлена" not in (result.clarifying_question or "")
    assert "не удалось" in (result.clarifying_question or "")

    ok = _service(
        ScriptedLLM(),
        StaticVectorStore(_demo_docs()),
        ScriptedGraphStore({}),
        RecordingProposals(),
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert "заявка отправлена" in (ok.clarifying_question or "")


def test_overlong_path_is_filtered_not_raised() -> None:
    """I3: путь длиннее лимита JoinPlan отфильтровывается кодом; все длинные → честный FAIL."""
    five = JoinPath(
        edges=[
            JoinEdge(rel_id=f"r{i}", from_table=f"t{i}", to_table=f"t{i + 1}", weight=1.0)
            for i in range(4)
        ],
        total_weight=4.0,
    )
    # 5 таблиц в пути — без фильтра сборка упала бы ValidationError-ом JoinPlan
    heavy = ScriptedGraphStore(
        {("campaigns", "customers"): [five]},
        sem={f"r{i}": _REGISTRY_SEM["e_customers_orders"] for i in range(4)},
    )
    result = _service(
        ScriptedLLM(), StaticVectorStore(_demo_docs()), heavy, RecordingProposals()
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.FAIL
    assert "длиннее лимита" in (result.error or "")


def test_direction_drift_fails_typed_not_raised() -> None:
    """I3: дрейф направления пути против реестра на уровне сервиса → FAIL, не ValueError."""
    drifted = _path(("e_customers_orders", "orders", "widget", 1.0), total=1.0)
    graph = ScriptedGraphStore({("orders", "customers"): [drifted]})
    result = _service(
        ScriptedLLM(results=[_tool_response({"ranking": [0]})]),
        StaticVectorStore(_demo_docs()),
        graph,
        RecordingProposals(),
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.FAIL
    assert "сборка плана не удалась" in (result.error or "")


# --- BL-049 (S99046): ориентация LEFT и nullable-инвариант цепочки ---


def _chain_sem(rel_id: str, left: str, right: str, join_type: str) -> EdgeSemantics:
    return EdgeSemantics(
        rel_id=rel_id,
        join_type=join_type,
        meaning=f"связь {rel_id}",
        left_table=left,
        left_columns=("k",),
        right_table=right,
        right_columns=("k",),
        cardinality="1:n",
    )


def _validator_edge(
    rel_id: str, from_table: str, to_table: str, join_type: str = "inner"
) -> JoinPlanEdge:
    return JoinPlanEdge(
        rel_id=rel_id,
        from_table=from_table,
        to_table=to_table,
        from_columns=("k",),
        to_columns=("k",),
        join_type=join_type,
    )


@pytest.mark.parametrize(
    ("docs", "pair", "path"),
    [
        (
            [_ddl_doc("employees"), _ddl_doc("bonuses")],
            ("employees", "bonuses"),
            _path(("e_employees_bonuses", "employees", "bonuses", 1.0), total=1.0),
        ),
        (
            [_ddl_doc("bonuses"), _ddl_doc("employees")],
            ("bonuses", "employees"),
            _path(("e_employees_bonuses", "bonuses", "employees", 1.0), total=1.0),
        ),
    ],
)
def test_left_edge_always_oriented_from_registry_left(
    docs: list[KnowledgeDocument], pair: tuple[str, str], path: JoinPath
) -> None:
    """BL-049: порядок кандидатов не меняет направление LEFT — всегда из реестра."""
    permissions = {**PERMISSIONS_ALL, "employees": ["*"], "bonuses": ["*"]}
    graph = ScriptedGraphStore({pair: [path]})
    llm = ScriptedLLM(results=[_tool_response({"ranking": [0]})])
    result = _service(llm, StaticVectorStore(docs), graph, RecordingProposals()).plan(
        _QUESTION, ctx=CTX, permissions=permissions
    )
    assert result.outcome is PlanOutcome.PLAN
    plan = result.plan
    assert plan is not None
    assert plan.tables == ["employees", "bonuses"]
    assert [edge.rel_id for edge in plan.edges] == ["e_employees_bonuses"]
    edge = plan.edges[0]
    assert (edge.from_table, edge.to_table) == ("employees", "bonuses")
    assert (edge.from_columns, edge.to_columns) == (("employee_id",), ("employee_id",))
    assert edge.join_type == "left"
    skeleton = build_skeleton(plan)
    assert skeleton.from_table == "employees"
    assert skeleton.join_sections == (
        "LEFT JOIN bonuses ON employees.employee_id = bonuses.employee_id",
    )
    _, messages, _ = llm.complete_calls[0]
    payload = json.loads(messages[1]["content"].split("Кандидаты путей (JSON):\n", 1)[1])
    payload_path = next(item for item in payload if not item["single_table"])
    assert payload_path["tables"] == ["employees", "bonuses"]
    assert payload_path["edges"][0]["from_table"] == "employees"


def test_reversed_left_path_reoriented_to_registry_direction() -> None:
    """BL-049: путь, пришедший против LEFT, разворачивается целиком (inner→left)."""
    sem = {
        "r1": _chain_sem("r1", "a", "b", "inner"),
        "r2": _chain_sem("r2", "b", "c", "left"),
    }
    reversed_path = _path(("r2", "c", "b", 1.0), ("r1", "b", "a", 1.0), total=2.0)
    graph = ScriptedGraphStore({("a", "b"): [reversed_path]}, sem=sem)
    llm = ScriptedLLM(results=[_tool_response({"ranking": [0]})])
    result = _service(
        llm,
        StaticVectorStore([_ddl_doc("a"), _ddl_doc("b")]),
        graph,
        RecordingProposals(),
    ).plan(_QUESTION, ctx=CTX, permissions={"a": ["*"], "b": ["*"], "c": ["*"]})
    assert result.outcome is PlanOutcome.PLAN
    assert result.plan is not None
    assert result.plan.tables == ["a", "b", "c"]
    assert [edge.rel_id for edge in result.plan.edges] == ["r1", "r2"]
    assert [edge.join_type for edge in result.plan.edges] == ["inner", "left"]
    assert (result.plan.edges[1].from_table, result.plan.edges[1].to_table) == ("b", "c")


def test_inner_then_left_chain_is_renderable() -> None:
    sem = {
        "r1": _chain_sem("r1", "a", "b", "inner"),
        "r2": _chain_sem("r2", "b", "c", "left"),
    }
    chain = _path(("r1", "a", "b", 1.0), ("r2", "b", "c", 1.0), total=2.0)
    graph = ScriptedGraphStore({("a", "b"): [chain]}, sem=sem)
    llm = ScriptedLLM(results=[_tool_response({"ranking": [0]})])
    result = _service(
        llm,
        StaticVectorStore([_ddl_doc("a"), _ddl_doc("b")]),
        graph,
        RecordingProposals(),
    ).plan(_QUESTION, ctx=CTX, permissions={"a": ["*"], "b": ["*"], "c": ["*"]})
    assert result.outcome is PlanOutcome.PLAN
    assert result.plan is not None
    assert result.plan.tables == ["a", "b", "c"]
    assert [edge.join_type for edge in result.plan.edges] == ["inner", "left"]


def test_left_then_inner_chain_honest_fail() -> None:
    """BL-049: INNER после LEFT по nullable-стороне — не рендерим, честный FAIL."""
    sem = {
        "r1": _chain_sem("r1", "a", "b", "left"),
        "r2": _chain_sem("r2", "b", "c", "inner"),
    }
    bad_path = _path(("r1", "a", "b", 1.0), ("r2", "b", "c", 1.0), total=2.0)
    graph = ScriptedGraphStore({("a", "b"): [bad_path]}, sem=sem)
    result = _service(
        ScriptedLLM(),
        StaticVectorStore([_ddl_doc("a"), _ddl_doc("b")]),
        graph,
        RecordingProposals(),
    ).plan(_QUESTION, ctx=CTX, permissions={"a": ["*"], "b": ["*"], "c": ["*"]})
    assert result.outcome is PlanOutcome.FAIL
    assert "не найден рендеримый порядок цепочки" in (result.error or "")


def test_inner_only_path_keeps_original_orientation() -> None:
    """Регресс hw-04 (D-037): inner-путь customers←orders→campaigns не разворачивается."""
    graph = ScriptedGraphStore({("campaigns", "customers"): [_DEMO_PATH]})
    llm = ScriptedLLM(results=[_tool_response({"ranking": [0]})])
    result = _service(llm, StaticVectorStore(_demo_docs()), graph, RecordingProposals()).plan(
        _QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL
    )
    assert result.outcome is PlanOutcome.PLAN
    assert result.plan is not None
    assert result.plan.tables == ["customers", "orders", "campaigns"]
    assert [edge.rel_id for edge in result.plan.edges] == [
        "e_customers_orders",
        "e_campaigns_orders",
    ]


def test_validator_rejects_inner_after_left_on_nullable_side() -> None:
    plan = JoinPlan(
        tables=["a", "b", "c"],
        edges=[
            _validator_edge("r1", "a", "b", "left"),
            _validator_edge("r2", "b", "c", "inner"),
        ],
        graph_version=1,
    )
    issues = validate_join_plan(
        plan,
        permissions={"a": ["*"], "b": ["*"], "c": ["*"]},
        active_rel_ids=frozenset({"r1", "r2"}),
    )
    assert any("nullable" in issue and "r2" in issue for issue in issues)


def test_validator_allows_left_chains_and_inner_on_preserved_side() -> None:
    permissions = {"a": ["*"], "b": ["*"], "c": ["*"]}
    active = frozenset({"r1", "r2"})
    inner_then_left = JoinPlan(
        tables=["a", "b", "c"],
        edges=[
            _validator_edge("r1", "a", "b", "inner"),
            _validator_edge("r2", "b", "c", "left"),
        ],
        graph_version=1,
    )
    assert validate_join_plan(inner_then_left, permissions=permissions, active_rel_ids=active) == []
    left_chain = JoinPlan(
        tables=["a", "b", "c"],
        edges=[
            _validator_edge("r1", "a", "b", "left"),
            _validator_edge("r2", "b", "c", "left"),
        ],
        graph_version=1,
    )
    assert validate_join_plan(left_chain, permissions=permissions, active_rel_ids=active) == []
    inner_on_preserved_side = JoinPlan(
        tables=["a", "b", "c"],
        edges=[
            _validator_edge("r1", "a", "b", "left"),
            _validator_edge("r2", "a", "c", "inner"),
        ],
        graph_version=1,
    )
    assert (
        validate_join_plan(inner_on_preserved_side, permissions=permissions, active_rel_ids=active)
        == []
    )


def test_validator_rejects_unknown_join_type() -> None:
    plan = JoinPlan(
        tables=["a", "b"],
        edges=[_validator_edge("r1", "a", "b", "LEFT")],
        graph_version=1,
    )
    issues = validate_join_plan(
        plan,
        permissions={"a": ["*"], "b": ["*"]},
        active_rel_ids=frozenset({"r1"}),
    )
    assert any("вне контракта" in issue for issue in issues)


def test_validator_rejects_string_permissions() -> None:
    """I4: строковые колонки — нарушение контракта прав (подстрочный обход ACL)."""
    with pytest.raises(ValueError, match="контракт прав нарушен"):
        validate_join_plan(
            _demo_plan(),
            permissions={"customers": "customer_id,name", "orders": ["*"], "campaigns": ["*"]},
            active_rel_ids=frozenset({"e_customers_orders", "e_campaigns_orders"}),
        )


def test_service_normalizes_csv_permissions() -> None:
    """I4: CSV-строка колонок нормализуется на границе сервиса (agent_permissions.columns)."""
    csv_permissions = {
        "customers": "customer_id,name",
        "orders": "customer_id,order_id,campaign_id,total",
        "campaigns": "campaign_id",
    }
    graph = ScriptedGraphStore({("campaigns", "customers"): [_DEMO_PATH]})
    result = _service(
        ScriptedLLM(results=[_tool_response({"ranking": [0]})]),
        StaticVectorStore(_demo_docs()),
        graph,
        RecordingProposals(),
    ).plan(_QUESTION, ctx=CTX, permissions=csv_permissions)
    assert result.outcome is PlanOutcome.PLAN
    assert result.plan is not None


def test_temporal_path_ranks_after_plain() -> None:
    """I5: код-фильтр temporal — путь без временных рёбер впереди равного."""
    temporal_sem = EdgeSemantics(
        rel_id="e_customers_orders",
        join_type="inner",
        meaning="клиент разместил заказ",
        left_table="customers",
        left_columns=("customer_id",),
        right_table="orders",
        right_columns=("customer_id",),
        temporal={"mode": "на дату заказа"},
    )
    sem = {**_REGISTRY_SEM, "e_customers_orders": temporal_sem}
    # Веса противопоставлены фильтру (temporal тяжелее) — tie не срабатывает,
    # а порядок pre-fix (по весу) противоречит код-фильтру: тест кусает
    temporal_path = _path(("e_customers_orders", "orders", "customers", 1.2), total=1.2)
    plain_path = _path(("e_orders_items", "orders", "order_items", 1.0), total=1.0)
    graph = ScriptedGraphStore(
        {("orders", "customers"): [temporal_path], ("orders", "order_items"): [plain_path]},
        sem=sem,
    )
    docs = [
        KnowledgeDocument(
            doc_kind=DocKind.RELATIONSHIP,
            table_name="orders",
            referenced_tables=["orders", "customers"],
            content="клиент разместил заказ",
            model_version="bge-m3",
            source_ref="rel:e_customers_orders",
        ),
        KnowledgeDocument(
            doc_kind=DocKind.RELATIONSHIP,
            table_name="orders",
            referenced_tables=["orders", "order_items"],
            content="заказ раскрывается в позиции",
            model_version="bge-m3",
            source_ref="rel:e_orders_items",
        ),
    ]
    llm = ScriptedLLM(results=[_tool_response({"ranking": [0]})])
    result = _service(llm, StaticVectorStore(docs), graph, RecordingProposals()).plan(
        _QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL
    )
    assert result.outcome is PlanOutcome.PLAN
    _, messages, _ = llm.complete_calls[0]
    payload = json.loads(messages[1]["content"].split("Кандидаты путей (JSON):\n", 1)[1])
    assert payload[0]["tables"] == ["orders", "order_items"]  # без temporal — вперёд
    assert result.plan is not None
    assert result.plan.tables == ["orders", "order_items"]


def test_candidate_cap_survives_single_document() -> None:
    """M4: один документ с длинным referenced_tables не уводит кандидатов за кап."""
    fat_doc = KnowledgeDocument(
        doc_kind=DocKind.DDL,
        table_name="customers",
        referenced_tables=[
            "customers",
            "orders",
            "campaigns",
            "order_items",
            "products",
            "employees",
            "bonuses",
        ],
        content="fat",
        model_version="bge-m3",
        source_ref="ddl:customers",
    )
    tables = PlanJoinsService._candidate_tables(
        [fat_doc], set(PERMISSIONS_ALL) | {"employees", "bonuses"}
    )
    assert len(tables) <= 6  # _MAX_CANDIDATE_TABLES — кап соблюлся


def test_noise_docs_never_become_candidates() -> None:
    """S26 (D-026, ruling N2): шумовой корпус — дистрактор замера, не знание:
    retrieval-хит noise-документа не подмешивает свои таблицы в кандидаты
    плана джойнов (измерительная инфраструктура не влияет на план)."""
    real_doc = KnowledgeDocument(
        doc_kind=DocKind.DDL,
        table_name="orders",
        referenced_tables=["orders"],
        content="[таблица: orders] DDL",
        model_version="bge-m3",
        source_ref="ddl:orders",
    )
    noise_doc = KnowledgeDocument(
        doc_kind=DocKind.NOISE,
        table_name=None,
        referenced_tables=["bonuses", "employees"],
        content="[шум: bonuses, employees] дистрактор",
        model_version="bge-m3",
        source_ref="noise:0001",
    )
    tables = PlanJoinsService._candidate_tables(
        [real_doc, noise_doc], {"orders", "bonuses", "employees"}
    )
    assert tables == ["orders"]  # noise-таблицы не кандидаты, real — кандидат


def test_glossary_referenced_tables_do_not_pollute_candidates() -> None:
    """S99043/D-055: совпавший глоссарий даёт только якорь, не referenced_tables;
    few-shot/связи по-прежнему отдают всю свою цепочку."""
    glossary = KnowledgeDocument(
        doc_kind=DocKind.GLOSSARY,
        table_name="orders",
        referenced_tables=["orders", "order_items", "products"],
        content="выручка",
        model_version="bge-m3",
        source_ref="glossary:выручка",
    )
    few_shot = KnowledgeDocument(
        doc_kind=DocKind.FEW_SHOT,
        table_name="orders",
        referenced_tables=["campaigns", "orders"],
        content="выручка по кампаниям",
        model_version="bge-m3",
        source_ref="few_shot:выручка-по-кампаниям",
    )
    tables = PlanJoinsService._candidate_tables(
        [glossary, few_shot],
        set(PERMISSIONS_ALL),
        glossary_refs=frozenset({"glossary:выручка"}),
    )
    assert tables == ["orders", "campaigns"]


def test_unmatched_glossary_does_not_contribute_candidates() -> None:
    """S99043/D-055: несовпавший термин глоссария не даёт даже якорь-таблицу."""
    unmatched = KnowledgeDocument(
        doc_kind=DocKind.GLOSSARY,
        table_name="order_items",
        referenced_tables=["order_items", "products"],
        content="позиция заказа",
        model_version="bge-m3",
        source_ref="glossary:позиция заказа",
    )
    ddl = _ddl_doc("orders")
    tables = PlanJoinsService._candidate_tables([unmatched, ddl], set(PERMISSIONS_ALL))
    assert tables == ["orders"]


def test_short_path_missing_glossary_anchor_is_filtered() -> None:
    """S99041 EXP5 / S99043 R3: вопрос про выручку требует таблицу-якорь orders
    (фильтр orders.status из глоссария); короткий путь order_items↔products без
    orders не попадает в ранжирование, даже если он короче. Кандидаты
    order_items/products приходят из DDL, а не из referenced_tables глоссария."""
    glossary = KnowledgeDocument(
        doc_kind=DocKind.GLOSSARY,
        table_name="orders",
        referenced_tables=["orders", "order_items", "products"],
        content="Выручка — сумма orders.total по статусам paid/shipped",
        model_version="bge-m3",
        source_ref="glossary:выручка",
    )
    short = _path(("e_products_items", "products", "order_items", 1.0), total=1.0)
    two = _path(("e_orders_items", "orders", "order_items", 1.0), total=1.0)
    long = _path(
        ("e_orders_items", "orders", "order_items", 1.0),
        ("e_products_items", "order_items", "products", 1.0),
        total=2.0,
    )
    graph = ScriptedGraphStore(
        {
            ("orders", "order_items"): [two],
            ("orders", "products"): [long],
            ("order_items", "products"): [short],
        }
    )
    docs = [glossary, _ddl_doc("order_items"), _ddl_doc("products")]
    llm = ScriptedLLM(results=[_tool_response({"ranking": [1, 0]})])
    result = _service(llm, StaticVectorStore(docs), graph, RecordingProposals()).plan(
        "Показать выручку по периодам", ctx=CTX, permissions=PERMISSIONS_ALL
    )
    assert result.outcome is PlanOutcome.PLAN
    assert result.plan is not None
    assert result.plan.tables == ["orders", "order_items", "products"]
    assert result.candidate_tables == ["orders", "order_items", "products"]
    _, messages, _ = llm.complete_calls[0]
    payload = json.loads(messages[1]["content"].split("Кандидаты путей (JSON):\n", 1)[1])
    offered = [tuple(option["tables"]) for option in payload]
    assert ("products", "order_items") not in offered  # короткий путь без orders отсечён
    assert ("order_items",) not in offered  # одно-табличный без orders тоже
    assert all("orders" in tables for tables in offered)


def test_question_entity_table_is_required_in_path() -> None:
    """S99042 (заменяет EXP6): сущность вопроса «товаров» из каталога требует
    products в пути (q6), а глоссарий «выручка» — orders; короткий путь без
    обеих таблиц отсекается."""
    glossary = KnowledgeDocument(
        doc_kind=DocKind.GLOSSARY,
        table_name="orders",
        referenced_tables=["orders", "order_items", "products"],
        content="Выручка — сумма orders.total по статусам paid/shipped",
        model_version="bge-m3",
        source_ref="glossary:выручка",
    )
    two = _path(("e_orders_items", "orders", "order_items", 1.0), total=1.0)
    short = _path(("e_products_items", "products", "order_items", 1.0), total=1.0)
    long = _path(
        ("e_orders_items", "orders", "order_items", 1.0),
        ("e_products_items", "order_items", "products", 1.0),
        total=2.0,
    )
    graph = ScriptedGraphStore(
        {
            ("orders", "order_items"): [two],
            ("orders", "products"): [long],
            ("order_items", "products"): [short],
        }
    )
    llm = ScriptedLLM()
    result = _service(llm, StaticVectorStore([glossary]), graph, RecordingProposals()).plan(
        "Топ-5 товаров по выручке", ctx=CTX, permissions=PERMISSIONS_ALL
    )
    assert result.outcome is PlanOutcome.PLAN
    assert result.plan is not None
    assert result.plan.tables == ["orders", "order_items", "products"]
    assert llm.complete_calls == []  # единственный покрывающий путь — без выбора моделью


def test_q8_glossary_candidates_build_single_table_plan_without_llm() -> None:
    """S99043/BL-094 T1: retrieval q8 (глоссарий «выручка» + несовпавший
    «позиция заказа» + few-shot + шум) не раздувает кандидатов: остаётся только
    orders → однотабличный план без LLM и без fanout-JOIN order_items."""
    glossary_revenue = KnowledgeDocument(
        doc_kind=DocKind.GLOSSARY,
        table_name="orders",
        referenced_tables=["order_items", "orders", "products"],
        content="Выручка — сумма orders.total по статусам paid/shipped",
        model_version="bge-m3",
        source_ref="glossary:выручка",
        score=0.99,
    )
    glossary_unmatched = KnowledgeDocument(
        doc_kind=DocKind.GLOSSARY,
        table_name="order_items",
        referenced_tables=["order_items", "products"],
        content="Заказ состоит из позиций",
        model_version="bge-m3",
        source_ref="glossary:позиция заказа",
        score=0.9,
    )
    few_shot = KnowledgeDocument(
        doc_kind=DocKind.FEW_SHOT,
        table_name="orders",
        referenced_tables=["orders"],
        content="Сколько всего заказов в базе? SELECT COUNT(*) FROM orders",
        model_version="bge-m3",
        source_ref="few_shot:всего-заказов",
        score=0.8,
    )
    noise_docs = [
        KnowledgeDocument(
            doc_kind=DocKind.NOISE,
            table_name=None,
            referenced_tables=["order_items", "products"],
            content=f"[шум: order_items, products] заметка {i}",
            model_version="bge-m3",
            source_ref=f"noise:{i:04d}",
            score=0.7,
        )
        for i in range(5)
    ]
    store = StaticVectorStore([glossary_revenue, glossary_unmatched, few_shot, *noise_docs])
    llm = ScriptedLLM()
    result = _service(llm, store, ScriptedGraphStore({}), RecordingProposals()).plan(
        "Выручка и число заказов по месяцам 2026 года",
        ctx=CTX,
        permissions=PERMISSIONS_ALL,
    )
    assert result.outcome is PlanOutcome.PLAN
    assert result.plan is not None
    assert result.plan.tables == ["orders"]
    assert result.plan.edges == []
    assert result.candidate_tables == ["orders"]
    assert result.entity_tables == ["orders"]
    assert llm.complete_calls == []
    assert store.search_kwargs == [{"top_k": 8}]
    assert len(store.last_returned) == 8
    assert sum(doc.doc_kind is DocKind.NOISE for doc in store.last_returned) == 5


def test_q6_noise_in_top8_still_builds_four_table_plan() -> None:
    """S99042 регрессия q6: шум в top-8 не исключается из search, а явные
    сущности вопроса («товары», «клиенты») из каталога добавляют products в
    кандидаты → граф строит customers → orders → order_items → products."""
    few_shot = KnowledgeDocument(
        doc_kind=DocKind.FEW_SHOT,
        table_name="orders",
        referenced_tables=["orders", "customers"],
        content="заказы клиентов из РФ",
        model_version="bge-m3",
        source_ref="few_shot:заказы-из-РФ",
        score=0.99,
    )
    noise_docs = [
        KnowledgeDocument(
            doc_kind=DocKind.NOISE,
            table_name=None,
            referenced_tables=["products", "order_items", "customers"],
            content=f"[шум: заказы клиентов товар] дистрактор {i}",
            model_version="bge-m3",
            source_ref=f"noise:{i:04d}",
            score=0.9,
        )
        for i in range(7)
    ]
    store = StaticVectorStore([few_shot, *noise_docs])
    orders_customers = _path(("e_customers_orders", "orders", "customers", 1.0), total=1.0)
    orders_products = _path(
        ("e_orders_items", "orders", "order_items", 1.0),
        ("e_products_items", "order_items", "products", 1.0),
        total=2.0,
    )
    customers_products = _path(
        ("e_customers_orders", "customers", "orders", 1.0),
        ("e_orders_items", "orders", "order_items", 1.0),
        ("e_products_items", "order_items", "products", 1.0),
        total=3.0,
    )
    graph = ScriptedGraphStore(
        {
            ("orders", "customers"): [orders_customers],
            ("orders", "products"): [orders_products],
            ("customers", "products"): [customers_products],
        }
    )
    result = _service(ScriptedLLM(), store, graph, RecordingProposals()).plan(
        "Какие товары покупали клиенты из РФ в 2026 году?",
        ctx=CTX,
        permissions=PERMISSIONS_ALL,
    )
    assert result.outcome is PlanOutcome.PLAN
    assert result.plan is not None
    assert result.plan.tables == ["customers", "orders", "order_items", "products"]
    assert result.entity_tables == ["customers", "products"]
    assert "products" in result.candidate_tables and "order_items" not in result.candidate_tables
    # Шум остался в выдаче search и не отфильтрован через doc_kinds (D-026/D-040)
    assert store.search_kwargs == [{"top_k": 8}]
    assert "doc_kinds" not in store.search_kwargs[0]
    assert len(store.last_returned) == 8
    assert sum(doc.doc_kind is DocKind.NOISE for doc in store.last_returned) == 7


def test_resolved_table_displaces_tail_when_candidate_cap_full() -> None:
    """R1: resolved-таблица обязательна в кандидатах даже при полном капе (6)."""
    tables = ["campaigns", "customers", "orders", "order_items", "products", "employees"]
    permissions = {table: ["*"] for table in (*tables, "bonuses")}
    docs = [_ddl_doc(table) for table in tables]
    result = _service(
        ScriptedLLM(),
        StaticVectorStore(docs),
        ScriptedGraphStore({}),
        RecordingProposals(),
    ).plan("Какие премии получили?", ctx=CTX, permissions=permissions)
    assert result.candidate_tables == [
        "campaigns",
        "customers",
        "orders",
        "order_items",
        "products",
        "bonuses",
    ]
    assert result.entity_tables == ["bonuses"]
    assert "employees" not in result.candidate_tables


def test_two_resolved_tables_both_survive_at_full_cap() -> None:
    """Critical ревью: при 5 retrieval-кандидатах и 2 resolved вторая не
    вытесняет первую; хвост retrieval вытесняется, обе сущности в кандидатах."""
    tables = ["campaigns", "orders", "order_items", "products", "employees"]
    permissions = {table: ["*"] for table in (*tables, "customers", "bonuses")}
    docs = [_ddl_doc(table) for table in tables]
    result = _service(
        ScriptedLLM(),
        StaticVectorStore(docs),
        ScriptedGraphStore({}),
        RecordingProposals(),
    ).plan("Покупки клиентов и премии", ctx=CTX, permissions=permissions)
    assert result.entity_tables == ["bonuses", "customers"]
    assert len(result.candidate_tables) == 6
    assert {"bonuses", "customers"} <= set(result.candidate_tables)
    assert result.candidate_tables[-2:] == ["bonuses", "customers"]


def test_merge_entity_tables_never_evicts_required_anchor() -> None:
    merged = PlanJoinsService._merge_entity_tables(
        ["a", "b", "c", "d", "e"],
        ["x", "y"],
        required_tables=frozenset({"e"}),
    )
    assert merged == ["a", "b", "c", "e", "x", "y"]
    assert {"e", "x", "y"} <= set(merged)
    assert "d" not in merged


def test_ambiguous_entity_resolution_does_not_inject_tables() -> None:
    metadata = {
        "products": TableMetadata("products", aliases=("товар",)),
        "bonuses": TableMetadata("bonuses", aliases=("товар",)),
    }
    permissions = {
        "orders": ["*"],
        "campaigns": ["*"],
        "customers": ["*"],
        "products": ["*"],
        "bonuses": ["*"],
    }
    result = _service(
        ScriptedLLM(),
        StaticVectorStore(_demo_docs()),
        ScriptedGraphStore({}),
        RecordingProposals(),
        table_metadata=lambda: metadata,
    ).plan("Какие товары?", ctx=CTX, permissions=permissions)
    assert result.ambiguous is True
    assert result.entity_tables == []
    assert "bonuses" not in result.candidate_tables
    assert "products" not in result.candidate_tables


def test_metadata_error_degrades_to_retrieval_plan() -> None:
    """R2: сбой table_metadata — деградация подсказки, план по retrieval-кандидатам."""

    def broken() -> Mapping[str, TableMetadata]:
        raise RightsUnavailableError("каталог недоступен")

    llm = ScriptedLLM(results=[_tool_response({"ranking": [0]})])
    graph = ScriptedGraphStore({("campaigns", "customers"): [_DEMO_PATH]})
    result = _service(
        llm,
        StaticVectorStore(_demo_docs()),
        graph,
        RecordingProposals(),
        table_metadata=broken,
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.PLAN
    assert result.plan is not None
    assert result.entity_tables == []
    assert result.entity_resolution_error is not None
    assert "table_metadata" in result.entity_resolution_error


def test_proposals_capped_per_run() -> None:
    """M12: 4+ кандидата без путей — заявок не больше капа прогона."""
    many = ["orders", "customers", "campaigns", "order_items", "products", "employees"]
    permissions = {t: ["*"] for t in many}
    docs = [_ddl_doc(t) for t in many]
    proposals = RecordingProposals()
    result = _service(
        ScriptedLLM(), StaticVectorStore(docs), ScriptedGraphStore({}), proposals
    ).plan(_QUESTION, ctx=CTX, permissions=permissions)
    assert result.outcome is PlanOutcome.NO_PATH
    assert len(proposals.calls) == 3  # _MAX_PROPOSALS_PER_RUN


def test_hit_edge_ids_deterministic_order() -> None:
    """M5: диагностика retrieval-ноги — детерминированный порядок рёбер."""
    docs = [
        KnowledgeDocument(
            doc_kind=DocKind.RELATIONSHIP,
            table_name="orders",
            referenced_tables=["orders", "campaigns"],
            content="x",
            model_version="bge-m3",
            source_ref="rel:e_campaigns_orders",
        ),
        KnowledgeDocument(
            doc_kind=DocKind.RELATIONSHIP,
            table_name="orders",
            referenced_tables=["orders", "customers"],
            content="y",
            model_version="bge-m3",
            source_ref="rel:e_customers_orders",
        ),
    ]
    assert PlanJoinsService._hit_edge_ids(docs) == ["e_campaigns_orders", "e_customers_orders"]


def test_graph_version_failure_fails_typed() -> None:
    """Re-review C1: graph_version() штатно бросает SchemaGraphError (Neo4j недоступен)
    — typed FAIL, не сырой вылет из plan()."""
    proposals = RecordingProposals()
    result = _service(
        ScriptedLLM(),
        StaticVectorStore(_demo_docs()),
        ScriptedGraphStore({}, version_error="Neo4j недоступен"),
        proposals,
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.FAIL
    assert "Neo4j недоступен" in (result.error or "")
    assert proposals.calls == []


def test_csv_superstring_key_denied_after_normalization() -> None:
    """Re-review m1: нормализация CSV защищает от подстрочного прохода — ключ
    customer_id НЕ покрыт правами «customer_id_legacy,name» (до-фиксовая
    подстрочная проверка дала бы PLAN)."""
    csv_permissions = {
        "customers": "customer_id_legacy,name",
        "orders": "customer_id,order_id,campaign_id,total",
        "campaigns": "campaign_id",
    }
    graph = ScriptedGraphStore({("campaigns", "customers"): [_DEMO_PATH]})
    result = _service(
        ScriptedLLM(results=[_tool_response({"ranking": [0]})]),
        StaticVectorStore(_demo_docs()),
        graph,
        RecordingProposals(),
    ).plan(_QUESTION, ctx=CTX, permissions=csv_permissions)
    assert result.outcome is PlanOutcome.FAIL
    assert "недоступно целиком" in (result.error or "")


def test_overlong_path_fail_is_not_side_effect() -> None:
    """Re-review m2: семантика согласована с путём — FAIL «длиннее лимита»
    из фильтра, а не KeyError/ValidationError сборки."""
    five = JoinPath(
        edges=[
            JoinEdge(rel_id=f"r{i}", from_table=f"t{i}", to_table=f"t{i + 1}", weight=1.0)
            for i in range(4)
        ],
        total_weight=4.0,
    )
    sem = {
        f"r{i}": EdgeSemantics(
            rel_id=f"r{i}",
            join_type="inner",
            meaning=f"связь {i}",
            left_table=f"t{i}",
            left_columns=(f"k{i}",),
            right_table=f"t{i + 1}",
            right_columns=(f"k{i}",),
        )
        for i in range(4)
    }
    heavy = ScriptedGraphStore({("campaigns", "customers"): [five]}, sem=sem)
    result = _service(
        ScriptedLLM(), StaticVectorStore(_demo_docs()), heavy, RecordingProposals()
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.FAIL
    assert "длиннее лимита" in (result.error or "")


def test_version_change_during_semantics_fails() -> None:
    """Re-review m4: третий контроль пина — sync между путями и семантикой ловится."""
    graph = ScriptedGraphStore({("campaigns", "customers"): [_DEMO_PATH]}, version=[13, 13, 14])
    result = _service(
        ScriptedLLM(), StaticVectorStore(_demo_docs()), graph, RecordingProposals()
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.FAIL
    assert "изменился при чтении семантики" in (result.error or "")


# --- feat-023 (S32): fan-out guard — вывод стороны «1», проводка в план/payload ---


class TestFanoutOneSide:
    """Вывод one_side из cardinality (ruling R3 ARCH-GATE S32): «1:n» — левая,
    «n:1» — правая; guard на «n:m»/пустой cardinality — дрейф реестра,
    fail-closed ValueError (прецедент BL-050(c))."""

    def test_one_to_n_left_is_one_side(self) -> None:
        sem = _REGISTRY_SEM["e_orders_items"]  # 1:n, left=orders
        assert _fanout_one_side(sem) == "orders"

    def test_n_to_one_right_is_one_side(self) -> None:
        sem = EdgeSemantics(
            rel_id="e_x",
            join_type="inner",
            meaning="m",
            left_table="items",
            left_columns=("order_id",),
            right_table="orders",
            right_columns=("order_id",),
            cardinality="n:1",
            fanout_guard=True,
        )
        assert _fanout_one_side(sem) == "orders"

    def test_no_guard_no_side(self) -> None:
        assert _fanout_one_side(_REGISTRY_SEM["e_customers_orders"]) == ""

    @pytest.mark.parametrize("cardinality", ["n:m", "1:1", ""])
    def test_guard_without_direction_is_value_error(self, cardinality: str) -> None:
        sem = EdgeSemantics(
            rel_id="e_x",
            join_type="inner",
            meaning="m",
            left_table="orders",
            left_columns=("order_id",),
            right_table="order_items",
            right_columns=("order_id",),
            cardinality=cardinality,
            fanout_guard=True,
        )
        with pytest.raises(ValueError, match="сторона «1» не определена"):
            _fanout_one_side(sem)


class TestBuildPlanFanout:
    """Guard-ребро попадает в JoinPlanEdge с выводом one_side; направление
    обхода против left/right реестра не меняет сторону «1» (ruling R3)."""

    @staticmethod
    def _build(edges: list[JoinEdge]) -> JoinPlan:
        return PlanJoinsService._build_plan(
            JoinPath(edges=edges, total_weight=1.0),
            _REGISTRY_SEM,
            graph_version=1,
        )

    def test_guarded_edge_carries_one_side(self) -> None:
        path_edge = JoinEdge(
            rel_id="e_orders_items", from_table="orders", to_table="order_items", weight=0.9
        )
        plan = self._build([path_edge])
        assert plan.edges[0].fanout_guard is True
        assert plan.edges[0].fanout_one_side == "orders"  # левая «1:n»

    def test_reversed_traversal_keeps_registry_one_side(self) -> None:
        # путь развёрнут против реестра (order_items→orders): сторона «1» —
        # по-прежнему orders (левая «1:n»), не from_table ребра пути
        path_edge = JoinEdge(
            rel_id="e_orders_items", from_table="order_items", to_table="orders", weight=0.9
        )
        plan = self._build([path_edge])
        assert plan.edges[0].from_table == "order_items"
        assert plan.edges[0].fanout_one_side == "orders"
        assert plan.edges[0].fanout_one_side in (plan.edges[0].from_table, plan.edges[0].to_table)

    def test_unguarded_edge_has_empty_side(self) -> None:
        path_edge = JoinEdge(
            rel_id="e_customers_orders", from_table="customers", to_table="orders", weight=1.0
        )
        plan = self._build([path_edge])
        assert plan.edges[0].fanout_guard is False
        assert plan.edges[0].fanout_one_side == ""


class TestValidatorFanoutInvariant:
    """Инвариант guard→one_side ∈ {from,to} (ruling R3, defense-in-depth):
    validate_join_plan ловит дефект сборки плана до ретраев."""

    def test_broken_one_side_is_issue(self) -> None:
        edge = JoinPlanEdge(
            rel_id="e_orders_items",
            from_table="orders",
            to_table="order_items",
            from_columns=("order_id",),
            to_columns=("order_id",),
            join_type="inner",
            fanout_guard=True,
            fanout_one_side="",  # guard без стороны «1»
        )
        issues = validate_join_plan(
            JoinPlan(tables=["orders", "order_items"], edges=[edge], graph_version=1),
            permissions=PERMISSIONS_ALL,
            active_rel_ids=frozenset({"e_orders_items"}),
        )
        assert any("fanout_one_side" in issue and "e_orders_items" in issue for issue in issues)

    def test_one_side_outside_edge_is_issue(self) -> None:
        edge = JoinPlanEdge(
            rel_id="e_orders_items",
            from_table="orders",
            to_table="order_items",
            from_columns=("order_id",),
            to_columns=("order_id",),
            join_type="inner",
            fanout_guard=True,
            fanout_one_side="customers",  # не таблица ребра
        )
        issues = validate_join_plan(
            JoinPlan(tables=["orders", "order_items"], edges=[edge], graph_version=1),
            permissions=PERMISSIONS_ALL,
            active_rel_ids=frozenset({"e_orders_items"}),
        )
        assert any("не указывает на таблицу ребра" in issue for issue in issues)

    def test_correct_one_side_passes(self) -> None:
        edge = JoinPlanEdge(
            rel_id="e_orders_items",
            from_table="orders",
            to_table="order_items",
            from_columns=("order_id",),
            to_columns=("order_id",),
            join_type="inner",
            fanout_guard=True,
            fanout_one_side="orders",
        )
        assert (
            validate_join_plan(
                JoinPlan(tables=["orders", "order_items"], edges=[edge], graph_version=1),
                permissions=PERMISSIONS_ALL,
                active_rel_ids=frozenset({"e_orders_items"}),
            )
            == []
        )


class TestRankingPayloadFanout:
    """Rule 6 плана S32: fanout_guard в payload ранжирования рядом с cardinality
    (планёр видит цену агрегации поверх пути; код-предранжирование не растёт)."""

    def test_payload_carries_fanout_guard(self) -> None:
        path = JoinPath(
            edges=[
                JoinEdge(
                    rel_id="e_orders_items", from_table="orders", to_table="order_items", weight=0.9
                )
            ],
            total_weight=0.9,
        )
        payload = PlanJoinsService._ranking_payload([path], _REGISTRY_SEM)
        edge_payload = payload[0]["edges"][0]
        assert edge_payload["fanout_guard"] is True
        assert edge_payload["cardinality"] == "1:n"


# --- S34: перепланирование и срез кандидатов ---


def _ddl_docs(*tables: str) -> list[KnowledgeDocument]:
    return [_ddl_doc(table) for table in tables]


def _star_graph(*, drop: frozenset[str] = frozenset()) -> ScriptedGraphStore:
    """Граф-«звезда»: короткие пути + длинная цепочка customers→…→products."""
    c_o = _path(("e_customers_orders", "customers", "orders", 1.0), total=1.0)
    o_i = _path(("e_orders_items", "orders", "order_items", 0.9), total=0.9)
    i_p = _path(("e_products_items", "order_items", "products", 0.8), total=0.8)
    c_i = _path(
        ("e_customers_orders", "customers", "orders", 1.0),
        ("e_orders_items", "orders", "order_items", 0.9),
        total=1.9,
    )
    o_p = _path(
        ("e_orders_items", "orders", "order_items", 0.9),
        ("e_products_items", "order_items", "products", 0.8),
        total=1.7,
    )
    c_p = _path(
        ("e_customers_orders", "customers", "orders", 1.0),
        ("e_orders_items", "orders", "order_items", 0.9),
        ("e_products_items", "order_items", "products", 0.8),
        total=2.7,
    )
    paths = {
        ("customers", "orders"): [c_o],
        ("customers", "order_items"): [c_i],
        ("customers", "products"): [c_p],
        ("orders", "order_items"): [o_i],
        ("orders", "products"): [o_p],
        ("order_items", "products"): [i_p],
    }
    for pair in [pair for pair in paths if pair[0] in drop or pair[1] in drop]:
        paths.pop(pair)
    return ScriptedGraphStore(paths)


def test_s34_exclusion_happens_before_candidate_cap() -> None:
    """Перепланирование: исключение провалившегося плана — до среза топ-5."""
    failed = {
        "edges": [{"rel_id": "e_customers_orders"}],
        "tables": ["customers", "orders"],
    }
    llm = ScriptedLLM(results=[_tool_response({"ranking": [4, 0, 1, 2, 3]})])
    result = _service(
        llm,
        StaticVectorStore(_ddl_docs("customers", "orders", "order_items", "products")),
        _star_graph(),
        RecordingProposals(),
    ).plan(
        _QUESTION,
        ctx=CTX,
        permissions=PERMISSIONS_ALL,
        retry_context={"failed_plan": failed, "hint": "нет пути к товарам"},
    )
    assert result.outcome is PlanOutcome.PLAN
    assert result.plan is not None
    # Длинная цепочка вернулась в кандидаты после исключения (до среза, не после)
    assert result.plan.tables == ["customers", "orders", "order_items", "products"]


def test_model_tie_question_with_schema_falls_back_to_business_template() -> None:
    """Свободный текст модели со схемными идентификаторами — не пользователю (Q4 S60)."""
    path_a = _path(("e_campaigns_orders", "orders", "campaigns", 1.2), total=1.2)
    path_b = _path(("e_customers_orders", "orders", "customers", 1.2), total=1.2)
    graph = ScriptedGraphStore(
        {("orders", "campaigns"): [path_a], ("orders", "customers"): [path_b]}
    )
    llm = ScriptedLLM(
        results=[
            _tool_response(
                {
                    "ranking": [0],
                    "ambiguous": True,
                    "clarifying_question": "Какие колонки из orders и campaigns нужны?",
                }
            )
        ]
    )
    result = _service(llm, StaticVectorStore(_demo_docs()), graph, RecordingProposals()).plan(
        _QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL
    )
    assert result.outcome is PlanOutcome.CLARIFY
    question = result.clarifying_question or ""
    assert "orders" not in question and "campaigns" not in question
    assert "смысл связи" in question


def test_model_tie_question_with_allowed_non_candidate_table_falls_back() -> None:
    """Гвард второго канала — идентификаторы мира, а не урезанные кандидаты (Q4)."""
    path_a = _path(("e_campaigns_orders", "orders", "campaigns", 1.2), total=1.2)
    path_b = _path(("e_customers_orders", "orders", "customers", 1.2), total=1.2)
    graph = ScriptedGraphStore(
        {("orders", "campaigns"): [path_a], ("orders", "customers"): [path_b]}
    )
    llm = ScriptedLLM(
        results=[
            _tool_response(
                {
                    "ranking": [0],
                    "ambiguous": True,
                    "clarifying_question": "Нужны ли данные из payments?",
                }
            )
        ]
    )
    permissions = {**PERMISSIONS_ALL, "payments": ["*"]}
    result = _service(llm, StaticVectorStore(_demo_docs()), graph, RecordingProposals()).plan(
        _QUESTION, ctx=CTX, permissions=permissions
    )
    assert result.outcome is PlanOutcome.CLARIFY
    question = result.clarifying_question or ""
    assert "payments" not in question
    assert "смысл связи" in question


# --- BL-082: ₽-кап внутри узла — budget_stop, не fail (ARCH-GATE R1 S63) ---


def _multi_candidate_graph() -> ScriptedGraphStore:
    """Три кандидата — ранжирование зовёт LLM (сценарий M1-попыток)."""
    path_a = _path(("e_campaigns_orders", "orders", "campaigns", 1.2), total=1.2)
    path_b = _path(("e_customers_orders", "orders", "customers", 1.0), total=1.0)
    path_c = _path(
        ("e_customers_orders", "customers", "orders", 1.0),
        ("e_campaigns_orders", "orders", "campaigns", 1.2),
        total=2.2,
    )
    return ScriptedGraphStore(
        {
            ("orders", "campaigns"): [path_a],
            ("orders", "customers"): [path_b],
            ("campaigns", "customers"): [path_c],
        }
    )


def test_cap_between_m1_attempts_is_budget_stop() -> None:
    """Кап сработал перед второй попыткой M1 — типизированный budget_stop.

    До фикса LLMProviderError-ветка ловила подкласс BudgetExceededError и узел
    уходил в terminal_fail («переформулируйте») вместо budget_stop (BL-082).
    """
    llm = ScriptedLLM(
        results=[
            _text_response("не JSON-ранжирование"),
            BudgetExceededError("кап бюджета запроса исчерпан"),
        ]
    )
    result = _service(
        llm, StaticVectorStore(_demo_docs()), _multi_candidate_graph(), RecordingProposals()
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome.value == "budget_stop"
    assert result.llm_calls == 1  # первый вызов состоялся, второй — отказ до шлюза


def test_m1_exhaustion_without_cap_stays_fail() -> None:
    """Негатив BL-082: исчерпание M1 без капа — по-прежнему fail, не budget_stop."""
    llm = ScriptedLLM(results=[_text_response("не JSON-ранжирование") for _ in range(3)])
    result = _service(
        llm, StaticVectorStore(_demo_docs()), _multi_candidate_graph(), RecordingProposals()
    ).plan(_QUESTION, ctx=CTX, permissions=PERMISSIONS_ALL)
    assert result.outcome is PlanOutcome.FAIL
    assert result.outcome.value == "fail"


class _RecordingPlanService:
    """Фейк узла plan_joins: записывает вопрос, вернуть план не требуется."""

    def __init__(self) -> None:
        self.seen: list[str] = []

    def plan(self, question: str, *, ctx: Any, permissions: Any, **_kwargs: Any) -> PlanJoinsResult:
        self.seen.append(question)
        return PlanJoinsResult(outcome=PlanOutcome.CLARIFY, clarifying_question="Уточните")


def _plan_joins_node_state(**overrides: Any) -> dict[str, Any]:
    state: dict[str, Any] = {
        "question": "Сколько товаров продано клиентам из РФ?",
        "user_id": "u_logist",
        "permissions": PERMISSIONS_ALL,
        "budget_used": {"llm_calls": 0, "rub": 0.0},
    }
    state.update(overrides)
    return state


def test_node_uses_rewritten_question_for_retrieval_and_ranking() -> None:
    # D-051: ответ на уточнение входит в вопрос планера
    service = _RecordingPlanService()
    node = make_plan_joins_node(service)
    node(
        _plan_joins_node_state(
            rewritten_question="Сколько товаров продано клиентам из РФ?; уточнение: за 2026 год"
        )
    )
    assert service.seen == ["Сколько товаров продано клиентам из РФ?; уточнение: за 2026 год"]


def test_node_falls_back_to_original_question() -> None:
    # Без ответа на уточнение (rewritten_question=None) планер работает от вопроса
    service = _RecordingPlanService()
    node = make_plan_joins_node(service)
    node(_plan_joins_node_state(rewritten_question=None))
    assert service.seen == ["Сколько товаров продано клиентам из РФ?"]
