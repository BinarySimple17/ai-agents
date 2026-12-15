"""Сервис узла plan_joins — гибридный поиск: retrieval + граф → JoinPlan (feat-009).

Гибрид (hw-plan §4, флагман ДЗ-04): semantic retrieval находит релевантные
таблицы и рёбра (usage_notes — допущения), граф даёт путь джойнов по снапшоту
активных рёбер, модель ранжирует готовых кандидатов (ADR-007 §4: «код строит
k взвешенных путей; qwen ранжирует топ-5»). Результат — JoinPlan ≤ 4 таблиц
по rel_id или честный вердикт: нет пути (+заявка владельцу, ADR-006 §4.4) /
уточнение / исчерпание ретраев.

Инвариант hw-01 §2.1: LLM наполняет, код решает. Маршрут (кандидаты путей),
валидация, сборка плана, исходы узла — код; модель только ранжирует индексы
существующих кандидатов через тул (ADR-008 слой 2: tool-based enforcement) —
выдуманный джойн невозможен по построению, и всё равно отсекается валидатором
(domain/join_plan.py, defense-in-depth; тест-инвариант).

Ретраи M1 (D-016, ADR-007 §4.1): попытка 1 — cheap (матрица plan_joins);
попытка 2 — та же роль + текст ошибки (в контекст — только последний выход и
ошибка, не цепочка попыток); попытка 3 — роль вверх при остатке бюджета с
резервом (ruling Q7 ARCH-GATE: инъекция budget_remaining_roubles(), подключена
к резидентному аккумулятору адаптера; ESCALATION_RESERVE_ROUBLES = 0.6 ₽).

Retrieval-нога — через порт VectorStore (Ловушка-5): dense или гибрид (S26)
подменяются реализацией под портом, сервис не меняется. FSM-подключение,
state.permissions/graph_version в state, interrupt() — V4/S04, S08.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from text_to_sql_agent.application.ports.edge_proposal_store import (
    EdgeProposalError,
    EdgeProposalStore,
)
from text_to_sql_agent.application.ports.llm_provider import (
    BudgetExceededError,
    LLMProvider,
    LLMProviderError,
    LLMResponse,
    Role,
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
    SchemaGraphStore,
)
from text_to_sql_agent.application.ports.vector_store import (
    RELATIONSHIP_SOURCE_REF_PREFIX,
    DocKind,
    KnowledgeDocument,
    VectorStore,
    VectorStoreError,
)
from text_to_sql_agent.application.services.clarify_text_guard import find_schema_mentions
from text_to_sql_agent.application.services.entity_resolver import (
    EntityResolution,
    EntityResolver,
)
from text_to_sql_agent.application.services.m1_policy import (
    ESCALATION_ATTEMPT,
    ESCALATION_RESERVE_ROUBLES,
    MAX_ATTEMPTS,
    ROLE_UP,
    clamp_visit_limit,
    visit_limit_note,
)
from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.domain.join_plan import (
    MAX_JOIN_PLAN_TABLES,
    JoinPlan,
    JoinPlanEdge,
    plan_rel_ids,
    validate_join_plan,
)
from text_to_sql_agent.domain.text_matching import normalize_matching_text

# --- Константы (AGENTS.md: магические числа — именованные, с «почему») ---

# top_k retrieval: баланс полноты/шума (решение S24 #1а — top_k 8 поверх шумного корпуса)
_RETRIEVAL_TOP_K = 8
# Кап кандидатов-таблиц: пары ≤ 15, бюджет вызовов графа ограничен (caller-side
# кап до стороннего лимита энумерации путей — BL-011 открыт, P3, не закрывает его)
_MAX_CANDIDATE_TABLES = 6
# k взвешенных путей НА ПАРУ (ADR-003 §4: k путей, multigraph)
_K_PATHS_PER_PAIR = 3
# Топ-5 кандидатов на ранжирование моделью (ADR-007 §4 матрица plan_joins)
_MAX_RANK_CANDIDATES = 5
# Ретраи M1 / резерв эскалации / роль попытки 3 — общие константы политики
# (application/services/m1_policy.py; унификация при третьем потребителе — S10,
# предсказано комментарием констант clarify S08)
# Равенство весов кандидатов: NUMERIC реестра → float, сравнение с допуском
_WEIGHT_TIE_EPSILON = 1e-9
# Кап заявок за прогон: очередь владельцу не спамим (частота = COUNT(*) строк)
_MAX_PROPOSALS_PER_RUN = 3
# Точность веса в payload промпта: NUMERIC реестра несёт лишние знаки,
# 4 достаточно для сопоставимости кандидатов (ревью M6 — именованная константа)
_PAYLOAD_WEIGHT_PRECISION = 4
# S99041 EXP5: термин глоссария, встречающийся в вопросе, задаёт таблицу-якорь,
# без которой путь не покроет фильтр из определения (q6: «выручка» → orders.status).
# Совпадение по первому слову термина и основе 5 букв — компромисс под русские
# окончания без морфологического словаря (AGENTS.md: KISS).
_GLOSSARY_SOURCE_REF_PREFIX = "glossary:"
_GLOSSARY_TERM_STEM_CHARS = 5
# Роль попытки 1 — матрица ADR-007 §4: план_joins = дешёвая модель (ранжирование
# готовых кандидатов — классификационная задача, ошибка дёшево исправима ретраем)
_RANKING_ROLE_START: Role = "cheap"

# ADR-008 слой 2: structured output — через тул (tool-based enforcement), не
# свободный JSON-текст (отвергнутый вариант B ADR-008); pydantic ниже —
# валидация СУЩНОСТИ выхода, формат гарантирует механизм тула.
_RANK_TOOL_NAME = "rank_paths"
_RANK_TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": _RANK_TOOL_NAME,
        "description": (
            "Ранжирование кандидатов плана по релевантности вопросу: пути джойна "
            "и одно-табличные варианты без JOIN (single_table=true). Кандидаты "
            "построены кодом — джойны выдумывать нельзя, ранжируйте только "
            "существующие индексы."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "ranking": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "minItems": 1,
                    "description": "Индексы кандидатов в порядке убывания релевантности",
                },
                "ambiguous": {
                    "type": "boolean",
                    "description": "true, если кандидаты равнозначны и нужен уточняющий вопрос",
                },
                "clarifying_question": {
                    "type": "string",
                    "description": "Один уточняющий вопрос пользователю (при ambiguous=true)",
                },
            },
            "required": ["ranking"],
        },
    },
}

_RANKING_SYSTEM_PROMPT = (
    "Ты — планировщик SQL-запроса в аналитическом агенте. Тебе дают вопрос пользователя "
    "и кандидатов: пути джойнов по активным рёбрам реестра с бизнес-семантикой "
    "(meaning — что связь значит, usage_notes — ловушки, intent_tags — intent ребра) и "
    "одно-табличные варианты без JOIN (edges пусто, single_table=true). Вызови тул "
    "rank_paths ровно один раз: ranking — индексы кандидатов в порядке убывания "
    "релевантности вопросу (учитывай meaning/intent_tags/usage_notes, сущности вопроса и "
    "то, какие колонки нужны для ответа). Если вопрос закрывается одной таблицей — "
    "выбирай single_table-кандидата; JOIN добавляй только когда без второй таблицы не "
    "получить нужные данные. Не выбирай путь с fanout_guard=true (агрегация поверх "
    "ребра 1:n размножает строки), если вопрос закрывается однотабличным вариантом; "
    "fanout-путь допустим, только когда нужные метрика или измерение действительно "
    "находятся на стороне «многие». Если кандидаты равнозначны для вопроса — поставь "
    "ambiguous=true и предложи один уточняющий вопрос. Не выдумывай пути и джойны."
)

# Честный отказ/уточнение — шаблоны кода, не выдумка модели (Task 3: исчерпание →
# fail с уточняющим вопросом, НЕ выдуманный план). Тексты — бизнес-уровня:
# пользователь не знает схему, имена таблиц/колонок в вопросе не называются
# (canon-check S60 Q4/F3).
_FAIL_CLARIFY_QUESTION = (
    "Не удалось подобрать связи для этого вопроса — уточните, какие показатели, "
    "за какой период и с какими фильтрами вам нужны?"
)
_CLARIFY_TIE_QUESTION = (
    "Для вопроса есть несколько равнозначных вариантов связи ({chains}) — уточните, "
    "какой смысл связи вам нужен."
)


class PlanOutcome(StrEnum):
    """Исход узла plan_joins (Task 2: план или вердикт). FSM-маршрутизация — V4."""

    PLAN = "plan"
    NO_PATH = "no_path"  # чистое «нет активного пути» → degrade + заявка (Task 4)
    CLARIFY = "clarify"  # уточнение контентом узла (interrupt — V4/S08)
    FAIL = "fail"  # исчерпание ретраев / сбой инфраструктуры — честный отказ
    # Бюджетный отказ адаптера (₽-кап) — типизированный исход: узел ставит
    # флаг budget_exceeded → terminal_budget_stop (BL-082, ruling R1 S63),
    # не terminal_fail с «переформулируйте» при исчерпанном ₽.
    BUDGET_STOP = "budget_stop"


class PlanJoinsResult(BaseModel):
    """Результат узла plan_joins: план или вердикт + пин снапшота (Ловушка-3).

    graph_version — ревизия снапшота на момент графовой ноги (пин в plan и
    результат — ADR-006 §4.3); plan.graph_version — тот же пин (сверка версий
    find_join_paths и JoinPlan). candidate_tables/hit_edge_ids — диагностика
    retrieval-ноги (layer-3 прогон, трейсинг — V4).
    """

    model_config = ConfigDict(frozen=True)

    outcome: PlanOutcome
    plan: JoinPlan | None = None
    graph_version: int = Field(ge=0, default=0)
    clarifying_question: str | None = None
    error: str | None = None
    candidate_tables: list[str] = Field(default_factory=list)
    hit_edge_ids: list[str] = Field(default_factory=list)
    # Покрытие якорей вопроса (S60/Q3): диагностика выбора плана в трейсе
    # (observability: plan_joins.verdict) — якоря вопроса и сколько из них покрыто.
    coverage_anchors: list[str] = Field(default_factory=list)
    covered_anchors: int = Field(ge=0, default=0)
    # S99042: диагностика EntityResolver — что добавили, была ли неоднозначность/сбой
    entity_tables: list[str] = Field(default_factory=list)
    ambiguous: bool = False
    entity_resolution_error: str | None = None
    # Учёт прогона для state.budget_used (гвард капов ≤ 10 — routing.llm_guard;
    # S10/ruling R6 ARCH-GATE: честный расход при подключении узла к FSM —
    # прецедент ClarifyResult.llm_calls)
    llm_calls: int = Field(ge=0, default=0)


class PathRanking(BaseModel):
    """Structured output ранжирования (ADR-008): валидация СУЩНОСТИ выхода тула.

    ranking — индексы кандидатов в порядке предпочтения (первый = победитель);
    ambiguous/clarifying_question — сигнал «равные кандидаты → уточнение»
    (ADR-007: неоднозначность ранжирования → clarify, не эскалация).
    """

    model_config = ConfigDict(frozen=True)

    ranking: list[int] = Field(min_length=1)
    ambiguous: bool = False
    clarifying_question: str | None = None


def _failed_rel_ids(retry_context: Mapping[str, Any] | None) -> frozenset[str]:
    """Множество rel_id провалившегося плана из retry-контекста (S34; пусто — нет).

    Извлечение плана — зона сервиса; набор rel_id — общий ``plan_rel_ids``
    (BL-066.4: один хелпер с узлом plan_joins).
    """
    if not retry_context:
        return frozenset()
    return plan_rel_ids(retry_context.get("failed_plan"))


def _replan_hint(retry_context: Mapping[str, Any] | None) -> str | None:
    """Подсказка диагностики из retry-контекста (S34) — код-текст, имена из мира."""
    if not retry_context:
        return None
    hint = retry_context.get("hint")
    return str(hint) if hint else None


@dataclass(frozen=True)
class _RankOption:
    """Кандидат ранжирования: путь джойнов или одно-табличный план без JOIN."""

    tables: tuple[str, ...]
    edges: tuple[JoinEdge, ...]
    total_weight: float

    @property
    def is_single_table(self) -> bool:
        return not self.edges


class PlanJoinsService:
    """Узел plan_joins: retrieval-нога + графовая + ранжирование + валидация."""

    def __init__(
        self,
        *,
        llm: LLMProvider,
        vector_store: VectorStore,
        graph_store: SchemaGraphStore,
        edge_proposals: EdgeProposalStore,
        budget_remaining_roubles: Callable[[], float] | None = None,
        entity_resolver: EntityResolver | None = None,
        table_metadata: Callable[[], Mapping[str, TableMetadata]] | None = None,
    ) -> None:
        # budget_remaining_roubles — шов бюджета (ruling Q7 ARCH-GATE S09):
        # composition подключает к резидентному аккумулятору адаптера
        # (cap − budget_used_rub); None = бюджетный контур ещё не подключён —
        # документированный fallback до FSM (V4/S15 BudgetGuard).
        self._llm = llm
        self._vector_store = vector_store
        self._graph_store = graph_store
        self._edge_proposals = edge_proposals
        self._budget_remaining_roubles = budget_remaining_roubles
        self._entity_resolver = entity_resolver
        self._table_metadata = table_metadata

    def plan(
        self,
        question: str,
        *,
        ctx: RunContext,
        permissions: Mapping[str, Sequence[str]],
        retry_context: Mapping[str, Any] | None = None,
        max_llm_calls: int = MAX_ATTEMPTS,
    ) -> PlanJoinsResult:
        """План джойнов для вопроса под правами пользователя (S00 контракт 3).

        permissions — {table: [columns|'*']} (строка-CSV «a,b» нормализуется на
        границе — agent_permissions.columns хранит текст), единственный источник
        мира агента (resolve_access передаёт из state — V4); deny-by-default.
        ``retry_context`` (S34) — контекст перепланирования {"failed_plan": dict,
        "hint": str | None}: провалившийся rel_id-набор исключается из кандидатов,
        пока есть альтернативы; подсказка диагностики идёт в промпт ранжирования.

        ``max_llm_calls`` — потолок LLM-вызовов этого визита (остаток глобального
        капа, D-053): M1-цикл ранжирования обрывается, не исчерпав кап прогона.
        """
        permissions = _normalize_permissions(permissions)
        allowed = set(permissions)

        # --- Нога 1: retrieval (VectorStore-порт; сбой → fail БЕЗ заявки: пары
        # таблиц не известны — заявлять нечего, S00 правило 8) ---
        try:
            [query_embedding] = self._llm.embed([question])
            # Сигнатура гибрида S26: текст вопроса — FTS-ноге, вектор — dense-ноге
            documents = self._vector_store.search(
                question, query_embedding, ctx=ctx, top_k=_RETRIEVAL_TOP_K
            )
        except BudgetExceededError as exc:
            # Кап сработал ДО вызова — бюджетный терминал, не «retrieval сбой»
            return self._fail(f"бюджет прогона исчерпан: {exc}", outcome=PlanOutcome.BUDGET_STOP)
        except (LLMProviderError, VectorStoreError) as exc:
            return self._fail(f"retrieval недоступен: {exc}")

        matched_glossary_refs, required_tables = self._glossary_requirements(
            documents, question, allowed
        )
        candidate_tables = self._candidate_tables(
            documents, allowed, glossary_refs=matched_glossary_refs
        )
        # S99042: сущности вопроса из каталога agent_data_sources. Резолвер
        # вызывается только при непустом retrieval (пустой контекст остаётся
        # честным уточнением); шум из поиска не исключается (D-026/D-040).
        resolution, entity_resolution_error = self._resolve_entities(
            question, allowed=allowed, candidate_tables=candidate_tables
        )
        entity_tables = list(resolution.tables)
        ambiguous = resolution.ambiguous
        if entity_tables:
            required_tables = required_tables | frozenset(entity_tables)
            candidate_tables = self._merge_entity_tables(
                candidate_tables,
                entity_tables,
                required_tables=required_tables,
            )
        hit_edge_ids = self._hit_edge_ids(documents)
        if len(candidate_tables) < 2:
            # Одиночная таблица — валидный одно-табличный план без JOIN (S99041);
            # пустой retrieval — честное уточнение (уточнение контентом узла)
            if len(candidate_tables) == 1:
                try:
                    graph_version = self._graph_store.graph_version()
                except SchemaGraphError as exc:
                    return self._fail(str(exc))
                if graph_version == 0:
                    return self._fail(
                        "снапшот графа не загружен (graph_version=0) — выполните make sync-graph"
                    )
                plan = JoinPlan(tables=[candidate_tables[0]], edges=[], graph_version=graph_version)
                issues = validate_join_plan(
                    plan, permissions=permissions, active_rel_ids=frozenset()
                )
                if issues:
                    return self._fail("план не прошёл валидацию: " + "; ".join(issues))
                return PlanJoinsResult(
                    outcome=PlanOutcome.PLAN,
                    plan=plan,
                    graph_version=graph_version,
                    candidate_tables=candidate_tables,
                    hit_edge_ids=hit_edge_ids,
                    entity_tables=entity_tables,
                    ambiguous=ambiguous,
                    entity_resolution_error=entity_resolution_error,
                )
            return PlanJoinsResult(
                outcome=PlanOutcome.CLARIFY,
                clarifying_question=(
                    "Уточните, о каких сущностях речь: в базе знаний не нашлось "
                    f"релевантных таблиц для вопроса «{question}»"
                ),
                candidate_tables=candidate_tables,
                hit_edge_ids=hit_edge_ids,
                entity_tables=entity_tables,
                ambiguous=ambiguous,
                entity_resolution_error=entity_resolution_error,
            )

        # --- Нога 2: граф (кандидаты путей строит код; сбой снапшота → fail
        # БЕЗ заявки: это инфраструктурный сбой, не факт отсутствия пути,
        # Ловушка-3). Пин снапшота: версия ДО и ПОСЛЕ ноги И ПОСЛЕ чтения
        # семантики — конкурентный sync-graph между запросами пар перемешал бы
        # пути/семантику vN/vN+1 (ревью I6 + re-review m4; оба чтения версии
        # под тем же try — re-review C1: graph_version() штатно бросает
        # SchemaGraphError при недоступном Neo4j)
        try:
            version_before = self._graph_store.graph_version()
            paths_by_rel_ids, disconnected_pairs = self._graph_leg(
                candidate_tables, ctx=ctx, allowed=frozenset(allowed)
            )
            graph_version = self._graph_store.graph_version()
        except SchemaGraphError as exc:
            return self._fail(str(exc))
        if graph_version != version_before:
            return self._fail(
                f"снапшот графа изменился во время планирования "
                f"(graph_version {version_before} → {graph_version}) — повторите прогон"
            )
        if graph_version == 0:
            # 0 = снапшот ещё не загружен (порт SchemaGraphStore) — это НЕ «чистое
            # нет пути»: заявка по несуществующему снапшоту — ложный сигнал
            # владельцу (ревью I1, Q6/Ловушка-3)
            return self._fail(
                "снапшот графа не загружен (graph_version=0) — выполните make sync-graph"
            )

        if not paths_by_rel_ids:
            return self._no_path_result(
                question,
                candidate_tables,
                disconnected_pairs,
                ctx=ctx,
                graph_version=graph_version,
                entity_tables=entity_tables,
                ambiguous=ambiguous,
                entity_resolution_error=entity_resolution_error,
            )

        # --- Семантика рёбер: fail-closed на дрейф граф↔реестр (S07) ---
        unique_rel_ids: list[str] = []
        for path in paths_by_rel_ids.values():
            for edge in path.edges:
                if edge.rel_id not in unique_rel_ids:
                    unique_rel_ids.append(edge.rel_id)
        try:
            semantics = self._graph_store.path_semantics(unique_rel_ids, ctx=ctx)
            # Третий контроль пина: семантика прочитана из PG позже путей —
            # sync в этом окне склеил бы топологию vN с семантикой vN+1
            # (re-review m4; остаточное окно после этой проверки — только
            # сборка/валидация в памяти, без IO)
            if self._graph_store.graph_version() != graph_version:
                raise SchemaGraphError(
                    "снапшот графа изменился при чтении семантики "
                    f"(graph_version {graph_version}) — повторите прогон"
                )
        except SchemaGraphError as exc:
            return self._fail(str(exc))
        sem_by_rel = {s.rel_id: s for s in semantics}
        # Якоря покрытия (Q2 canon-check S60): не-noise table_name хитов + концы
        # подтверждённых retrieval-ом рёбер. referenced_tables — мосты связности,
        # в покрытие не входят (иначе план требует лишние таблицы).
        anchors = self._coverage_anchors(documents, paths_by_rel_ids, hit_edge_ids, allowed)

        # --- Кандидаты на ранжирование: код pre-rank, кап топ-5 ---
        # Фильтры/ключи — КОДОМ (Task 2 п.4, Q3 S60): (0) ПОКРЫТИЕ якорей вопроса —
        # первым ключом: путь, покрывающий упомянутые сущности, не вытесняется
        # коротким (ADR-006:66 — «кратчайший путь не годится как решающее
        # правило»); (1) intent — рёбра с retrieval-подтверждением идут вперёд;
        # (2) temporal — пути БЕЗ временных рёбер вперёд: date-чувствительность =
        # допущение, которое вопрос не просил; (3) МИНИМАЛЬНЫЙ план среди
        # одинаково покрывающих — лишние таблицы раздувают скелет и бюджет;
        # затем вес реестра (ранжирует параллельные рёбра ОДНОЙ пары, ADR-003 §4)
        # и rel_id-тайбрейк. Ключ тотальный — порядок детерминирован.
        pool = [p for p in paths_by_rel_ids.values() if len(p.tables) <= MAX_JOIN_PLAN_TABLES]
        if required_tables:
            # S99041 EXP5: короткий путь без таблицы-якоря из определения
            # глоссария не должен побеждать (q6: order_items↔products без
            # orders.status считал cancelled выручкой).
            covering = [p for p in pool if required_tables.issubset(p.tables)]
            if covering:
                pool = covering
        # Перепланирование (S34): провалившийся rel_id-набор исключается, пока
        # есть альтернативы. Исключение — ДО среза топ-5 (Q3 S60): иначе
        # альтернатива теряется после капа и перепланирование вырождается.
        failed_rel_ids = _failed_rel_ids(retry_context)
        if failed_rel_ids:
            alternatives = [
                p for p in pool if frozenset(e.rel_id for e in p.edges) != failed_rel_ids
            ]
            if alternatives:
                pool = alternatives
        if not pool:
            # Все найденные пути длиннее лимита JoinPlan (ревью I3: порт не
            # ограничивает хопы — константа хопа живёт в реализации Neo4j,
            # замена хранилища по D-015 может вернуть больше)
            return self._fail(
                f"связные пути длиннее лимита {MAX_JOIN_PLAN_TABLES} таблиц — "
                "такой вопрос подлежит декомпозиции, а не джойн-плану"
            )
        ranked_paths = sorted(
            pool,
            key=lambda p: (
                -self._coverage(p, anchors),
                not any(e.rel_id in hit_edge_ids for e in p.edges),
                any(sem_by_rel[e.rel_id].temporal for e in p.edges),
                len(p.edges),
                -p.total_weight,
                tuple(e.rel_id for e in p.edges),
            ),
        )[:_MAX_RANK_CANDIDATES]

        # S99041: к путям добавляются одно-табличные кандидаты (без JOIN).
        # Индексы путей сохраняются первыми — модель ранжирует и выбирает
        # «джойн не нужен», когда вопрос закрывается одной таблицей.
        rank_options = [
            _RankOption(
                tables=tuple(path.tables), edges=tuple(path.edges), total_weight=path.total_weight
            )
            for path in ranked_paths
        ] + [_RankOption(tables=(table,), edges=(), total_weight=0.0) for table in candidate_tables]
        if required_tables:
            required_options = [
                option for option in rank_options if required_tables.issubset(option.tables)
            ]
            if required_options:
                rank_options = required_options

        winner = rank_options[0]
        llm_calls = 0
        if len(rank_options) > 1:
            verdict, ranking, llm_calls = self._rank_by_llm(
                question,
                rank_options,
                sem_by_rel,
                replan_hint=_replan_hint(retry_context),
                max_llm_calls=max_llm_calls,
            )
            if verdict is not None:  # FAIL — честный исход без плана (llm_calls внутри)
                return verdict
            # Тай-брейк — только среди одинаково покрывающих: разные покрытия
            # не равнозначны, это решает код, а не вес рёбер (Q3 S60).
            tie = (
                bool(rank_options[0].edges)
                and bool(rank_options[1].edges)
                and self._coverage(rank_options[0], anchors)
                == self._coverage(rank_options[1], anchors)
                and abs(rank_options[0].total_weight - rank_options[1].total_weight)
                <= _WEIGHT_TIE_EPSILON
            )
            if ranking.ambiguous or tie:
                chains = " / ".join(
                    self._chain_meaning(rank_options[i], sem_by_rel) for i in ranking.ranking[:2]
                )
                model_question = ranking.clarifying_question
                if find_schema_mentions(model_question, allowed):
                    # Свободный текст модели со схемными идентификаторами не идёт
                    # пользователю (Q4 S60) — fallback на шаблон бизнес-уровня
                    model_question = None
                return PlanJoinsResult(
                    outcome=PlanOutcome.CLARIFY,
                    graph_version=graph_version,
                    clarifying_question=model_question
                    or _CLARIFY_TIE_QUESTION.format(chains=chains),
                    candidate_tables=candidate_tables,
                    hit_edge_ids=hit_edge_ids,
                    coverage_anchors=sorted(anchors),
                    llm_calls=llm_calls,
                    entity_tables=entity_tables,
                    ambiguous=ambiguous,
                    entity_resolution_error=entity_resolution_error,
                )
            # Победитель — лучший по покрытию среди ранжированных моделью:
            # модель выбирает смысл связи, покрытие сущностей держит код.
            winner = self._ranked_winner(rank_options, ranking, anchors)

        try:
            if winner.edges:
                plan = self._build_plan(winner, sem_by_rel, graph_version)
            else:
                plan = JoinPlan(tables=[winner.tables[0]], edges=[], graph_version=graph_version)
        except ValueError as exc:
            # Дрейф граф↔реестр (направление ≠ left/right) или брак сборки —
            # типизированный честный FAIL, не сырой вылет (ревью I3)
            return self._fail(f"сборка плана не удалась: {exc}")
        # Непокрытые якоря (F2 S60): молчаливая потеря сущности дала бы неверную
        # цифру (ADR-003:95) — раскрываем допущением в ответе (usage_notes).
        uncovered = sorted(anchors.difference(winner.tables))
        if uncovered:
            extra = ["Не все сущности вопроса вошли в план расчёта — результат может быть неполным"]
            plan = plan.model_copy(
                update={"assumptions": [*dict.fromkeys([*plan.assumptions, *extra])]}
            )
        # Defense-in-depth: план собран кодом из активного снапшота, но инвариант
        # «план проверяет код» — валидатор отсекает любой брак до ретраев/SQL
        issues = validate_join_plan(
            plan, permissions=permissions, active_rel_ids=frozenset(unique_rel_ids)
        )
        if issues:
            return self._fail("план не прошёл валидацию: " + "; ".join(issues))
        return PlanJoinsResult(
            outcome=PlanOutcome.PLAN,
            plan=plan,
            graph_version=graph_version,
            candidate_tables=candidate_tables,
            hit_edge_ids=hit_edge_ids,
            coverage_anchors=sorted(anchors),
            covered_anchors=self._coverage(winner, anchors),
            llm_calls=llm_calls,
            entity_tables=entity_tables,
            ambiguous=ambiguous,
            entity_resolution_error=entity_resolution_error,
        )

    # --- Ноги узла ---

    def _resolve_entities(
        self,
        question: str,
        *,
        allowed: set[str],
        candidate_tables: Sequence[str],
    ) -> tuple[EntityResolution, str | None]:
        """S99042: резолв сущностей с деградацией при сбое метаданных (R2)."""
        empty = EntityResolution(tables=(), matched_terms=())
        if not candidate_tables or self._entity_resolver is None or self._table_metadata is None:
            return empty, None
        try:
            metadata = self._table_metadata()
        except RightsUnavailableError as exc:
            return empty, f"table_metadata недоступны: {exc}"
        return (
            self._entity_resolver.resolve(
                question,
                allowed_tables=frozenset(allowed),
                metadata=metadata,
            ),
            None,
        )

    @staticmethod
    def _merge_entity_tables(
        candidate_tables: Sequence[str],
        entity_tables: Sequence[str],
        *,
        required_tables: frozenset[str] = frozenset(),
    ) -> list[str]:
        """R1: resolved-таблицы и required всегда в кандидатах (кап 6).

        При полном капе вытесняется только retrieval-хвост вне
        required/entity; resolved добавляются одним extend — одна не вытесняет
        другую (Critical ревью S99042).
        """
        merged = list(candidate_tables)
        to_add = [table for table in dict.fromkeys(entity_tables) if table not in merged]
        protected = set(required_tables) | set(entity_tables)
        while len(merged) + len(to_add) > _MAX_CANDIDATE_TABLES:
            victim = next(
                (i for i in range(len(merged) - 1, -1, -1) if merged[i] not in protected),
                None,
            )
            if victim is None:
                break
            del merged[victim]
        merged.extend(to_add)
        return merged

    @staticmethod
    def _glossary_requirements(
        documents: Sequence[KnowledgeDocument], question: str, allowed: set[str]
    ) -> tuple[frozenset[str], frozenset[str]]:
        """S99041 EXP5 (уточнено S99043/D-055): якоря упомянутых терминов.

        Возвращает (source_ref совпавших глоссариев, обязательные таблицы-якоря).
        Термин ищется по первому слову (основы 5 букв) в вопросе — так «выручка»
        в «Топ-5 товаров по выручке» требует путь с orders (фильтр статуса).
        Совпавшие source_ref используются `_candidate_tables` только как фильтр
        релевантности глоссария: его referenced_tables — ACL-декларация, а не
        кандидаты запроса.
        """
        question_folded = normalize_matching_text(question)
        matched_refs: set[str] = set()
        required: set[str] = set()
        for doc in documents:
            if doc.doc_kind is not DocKind.GLOSSARY:
                continue
            if not doc.source_ref.startswith(_GLOSSARY_SOURCE_REF_PREFIX):
                continue
            term = normalize_matching_text(
                doc.source_ref[len(_GLOSSARY_SOURCE_REF_PREFIX) :].strip()
            )
            words = term.split()
            if not words:
                continue
            stem = words[0][:_GLOSSARY_TERM_STEM_CHARS]
            if len(stem) < _GLOSSARY_TERM_STEM_CHARS or stem not in question_folded:
                continue
            matched_refs.add(doc.source_ref)
            if doc.table_name in allowed:
                required.add(doc.table_name)
        return frozenset(matched_refs), frozenset(required)

    @staticmethod
    def _candidate_tables(
        documents: Sequence[KnowledgeDocument],
        allowed: set[str],
        *,
        glossary_refs: frozenset[str] = frozenset(),
    ) -> list[str]:
        """Кандидаты-таблицы из retrieval-хитов ∩ права (deny-by-default).

        Порядок = релевантность поиска (score убывает); для few-shot/связей/DDL —
        якорь + все referenced_tables, для глоссария — только якорь совпавшего
        термина (S99043/D-055); кап константой (BL-011 caller-side).
        Шумовой корпус (doc_kind='noise', S26/D-026) — дистрактор замера,
        не знание: таблицы шумового документа не становятся кандидатами
        (measurement-инфраструктура не должна подмешиваться в план джойнов).
        """
        tables: list[str] = []
        seen: set[str] = set()
        for doc in documents:
            if doc.doc_kind is DocKind.NOISE:
                continue
            # S99043/D-055: у глоссария referenced_tables — ACL-декларация таблиц,
            # упомянутых в теле, а не запросные кандидаты. Совпавший термин даёт
            # только якорь doc.table_name (required-таблица); несовпавший термин
            # не даёт ничего — иначе «позиция заказа» из top-8 подмешивала
            # order_items в вопрос только про выручку (q8) и плодила лишние
            # fanout-пути. Явные сущности вопроса поставляет EntityResolver
            # (S99042), промежуточные таблицы пути — граф. Few-shot/связи/DDL
            # по-прежнему дают всю цепочку своих таблиц.
            if doc.doc_kind is DocKind.GLOSSARY:
                if doc.source_ref not in glossary_refs:
                    continue
                refs: Sequence[str] = ()
            else:
                refs = doc.referenced_tables
            for table in (doc.table_name, *refs):
                if table and table in allowed and table not in seen:
                    seen.add(table)
                    tables.append(table)
        # Слайс ПОСЛЕ сбора: break по документу мог утащить якоря из последнего
        # документа и превысить кап (ревью M4)
        return tables[:_MAX_CANDIDATE_TABLES]

    @staticmethod
    def _hit_edge_ids(documents: Sequence[KnowledgeDocument]) -> list[str]:
        """Рёбра, чьи RELATIONSHIP-документы retrieval нашёл (source_ref = rel:edge_id).

        Подтверждение релевантности ребра вопросу — код-фильтр intent (Task 2):
        пути с «подтверждёнными» рёбрами идут вперёд при pre-rank. Сортировка —
        диагностика узла детерминированна (ревью M5).
        """
        prefix = RELATIONSHIP_SOURCE_REF_PREFIX
        return sorted(
            doc.source_ref[len(prefix) :]
            for doc in documents
            if doc.doc_kind is DocKind.RELATIONSHIP and doc.source_ref.startswith(prefix)
        )

    @staticmethod
    def _coverage_anchors(
        documents: Sequence[KnowledgeDocument],
        paths_by_rel_ids: Mapping[tuple[str, ...], JoinPath],
        hit_edge_ids: Sequence[str],
        allowed: set[str],
    ) -> frozenset[str]:
        """Якоря покрытия (Q2 canon-check S60): якорь-таблица хитов + концы hit-рёбер.

        referenced_tables документа — мосты связности, не якоря: иначе план
        требовал бы таблицы, о которых вопрос не говорил, и «минимальный план»
        перестал бы работать. Шумовой корпус — дистрактор, не знание.
        """
        anchors = {
            doc.table_name
            for doc in documents
            if doc.doc_kind is not DocKind.NOISE
            and doc.table_name is not None
            and doc.table_name in allowed
        }
        hit = set(hit_edge_ids)
        for path in paths_by_rel_ids.values():
            for edge in path.edges:
                if edge.rel_id in hit:
                    for table in (edge.from_table, edge.to_table):
                        if table in allowed:
                            anchors.add(table)
        return frozenset(anchors)

    @staticmethod
    def _coverage(option: "JoinPath | _RankOption", anchors: frozenset[str]) -> int:
        """Сколько якорей вопроса покрывает путь/опция — первый ключ пре-ранка (Q3 S60)."""
        return len(anchors.intersection(option.tables))

    @classmethod
    def _ranked_winner(
        cls,
        candidates: Sequence[_RankOption],
        ranking: "PathRanking",
        anchors: frozenset[str],
    ) -> _RankOption:
        """Победитель — лучший по покрытию среди ранжированных моделью (Q3 S60).

        Модель выбирает смысл связи, покрытие сущностей держит код: среди
        кандидатов максимального покрытия берётся первый по рангу модели.
        """
        # Одно-табличный выбор модели (S99041) уважается: вопрос может
        # закрываться одной таблицей, и покрытие якорей не вправе навязать лишний
        # JOIN (модель — выбор смысла; покрытие держит только выбор пути).
        top = candidates[ranking.ranking[0]]
        if not top.edges:
            return top
        best = max(cls._coverage(option, anchors) for option in candidates if option.edges)
        for index in ranking.ranking:
            option = candidates[index]
            if option.edges and cls._coverage(option, anchors) == best:
                return option
        return next(
            option
            for option in candidates
            if option.edges and cls._coverage(option, anchors) == best
        )

    def _graph_leg(
        self,
        candidate_tables: list[str],
        *,
        ctx: RunContext,
        allowed: frozenset[str],
    ) -> tuple[dict[tuple[str, ...], JoinPath], list[tuple[str, str]]]:
        """Все пары кандидатов → find_join_paths(k); дедуп по rel_id-последовательности.

        Возвращает (пути по rel_id-ключу, пары без пути). Демо-путь
        customers←orders→campaigns длиннее пары rel-дока — пары только из
        RELATIONSHIP-доков недостаточно (ruling Q3).
        """
        paths: dict[tuple[str, ...], JoinPath] = {}
        disconnected: list[tuple[str, str]] = []
        for i, left in enumerate(candidate_tables):
            for right in candidate_tables[i + 1 :]:
                found = self._graph_store.find_join_paths(
                    left, right, ctx=ctx, allowed_tables=allowed, k=_K_PATHS_PER_PAIR
                )
                for path in found:
                    paths.setdefault(tuple(edge.rel_id for edge in path.edges), path)
                if not found:
                    disconnected.append((left, right))
        return paths, disconnected

    def _rank_by_llm(
        self,
        question: str,
        candidates: Sequence[_RankOption],
        sem_by_rel: dict[str, EdgeSemantics],
        *,
        replan_hint: str | None = None,
        max_llm_calls: int = MAX_ATTEMPTS,
    ) -> tuple[PlanJoinsResult | None, PathRanking | None, int]:
        """Ранжирование моделью с ретраями M1 (Task 3).

        Возвращает (FAIL-вердикт, None, вызовы) или (None, ranking, вызовы) —
        исходы «уточнение» (tie/ambiguous) решает вызывающий по ranking.
        Попытка 1 — cheap; попытка 2 — cheap + текст ошибки; попытка 3 — роль
        вверх при остатке бюджета с резервом (ruling Q7), иначе честный отказ.
        Число вызовов complete() — для учёта гварда капов (ruling R6 ARCH-GATE
        S10: PlanJoinsResult.llm_calls).
        """
        payload = self._ranking_payload(candidates, sem_by_rel)
        error_text: str | None = None
        last_output: str | None = None
        role: Role = _RANKING_ROLE_START
        calls = 0
        call_limit = clamp_visit_limit(max_llm_calls)
        for attempt in range(1, call_limit + 1):
            if attempt == ESCALATION_ATTEMPT:
                if (
                    self._budget_remaining_roubles is not None
                    and self._budget_remaining_roubles() <= ESCALATION_RESERVE_ROUBLES
                ):
                    return (
                        self._fail(
                            f"эскалация попытки {ESCALATION_ATTEMPT} отклонена: остаток "
                            f"бюджета не покрывает резерв {ESCALATION_RESERVE_ROUBLES} ₽ "
                            "(ADR-007 §4.3) — ретраи исчерпаны",
                            llm_calls=calls,
                        ),
                        None,
                        calls,
                    )
                role = ROLE_UP[role]
            messages = self._ranking_messages(
                question, payload, error_text, last_output, replan_hint=replan_hint
            )
            try:
                response = self._llm.complete(role, messages, tools=[_RANK_TOOL_SPEC])
            except BudgetExceededError as exc:
                # ₽-кап сработал ДО вызова (S03-адаптер): вызов не засчитывается
                # (note canon-check S63), отказ — типизированный budget_stop
                # (BL-082); M1-ретрай поверх исчерпанного бюджета бессмыслен
                return (
                    self._fail(
                        f"бюджет прогона исчерпан: {exc}",
                        llm_calls=calls,
                        outcome=PlanOutcome.BUDGET_STOP,
                    ),
                    None,
                    calls,
                )
            except LLMProviderError as exc:
                # Политика провайдера исчерпана (backoff/breaker) — ретрай
                # M1 поверх неё бессмыслен: честный отказ (S00 правило 8)
                return self._fail(f"шлюз недоступен: {exc}", llm_calls=calls + 1), None, calls + 1
            calls += 1
            try:
                ranking = _parse_ranking(response, len(candidates))
            except ValueError as exc:
                error_text = str(exc)
                last_output = _last_output_text(response)
                continue
            return None, ranking, calls
        # Срез остатком капа называем явно (D-053): «N из 3» — факт лимита визита,
        # а не «модель не справилась»
        return (
            self._fail(
                f"ранжирование не удалось: исчерпан лимит вызовов визита "
                f"(M1, {call_limit} из {MAX_ATTEMPTS}{visit_limit_note(call_limit)}): "
                f"последняя ошибка: {error_text}",
                llm_calls=calls,
            ),
            None,
            calls,
        )

    @staticmethod
    def _ranking_payload(
        candidates: Sequence[_RankOption], sem_by_rel: dict[str, EdgeSemantics]
    ) -> list[dict[str, Any]]:
        """Кандидаты для промпта: таблицы/вес/рёбра с семантикой (KISS-JSON)."""
        payload: list[dict[str, Any]] = []
        for index, path in enumerate(candidates):
            edges: list[dict[str, Any]] = []
            for edge in path.edges:
                sem = sem_by_rel[edge.rel_id]
                edges.append(
                    {
                        "rel_id": edge.rel_id,
                        "from_table": edge.from_table,
                        "to_table": edge.to_table,
                        "join_type": sem.join_type,
                        "join_operator": sem.join_operator,
                        "meaning": sem.meaning,
                        "usage_notes": sem.usage_notes,
                        "intent_tags": sem.intent_tags,
                        "cardinality": sem.cardinality,
                        "fanout_guard": sem.fanout_guard,
                        "temporal": sem.temporal,
                    }
                )
            payload.append(
                {
                    "index": index,
                    "tables": list(path.tables),
                    "total_weight": round(path.total_weight, _PAYLOAD_WEIGHT_PRECISION),
                    "edges": edges,
                    "single_table": not path.edges,
                }
            )
        return payload

    @staticmethod
    def _ranking_messages(
        question: str,
        payload: list[dict[str, Any]],
        error_text: str | None,
        last_output: str | None,
        *,
        replan_hint: str | None = None,
    ) -> list[dict[str, str]]:
        """M1-контекст ретрая: последний выход + текст ошибки, не цепочка попыток (D-016)."""
        content = f"Вопрос: {question}\n\n"
        if replan_hint:
            # Перепланирование (S34): планёр получает факты провала — подсказка
            # диагностики (имена из мира пользователя — S9-инвариант diagnose)
            content += (
                "Контекст перепланирования: предыдущий план соединения не дал "
                f"нужных данных. {replan_hint}\n\n"
            )
        content += f"Кандидаты путей (JSON):\n{json.dumps(payload, ensure_ascii=False, indent=2)}"
        messages = [
            {"role": "system", "content": _RANKING_SYSTEM_PROMPT},
            {"role": "user", "content": content},
        ]
        if error_text is not None:
            # Пустой assistant-ход часть шлюзов отвергает (ревью S10 minor) —
            # добавляем только непустой последний выход
            if last_output:
                messages.append({"role": "assistant", "content": last_output})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"Ошибка предыдущей попытки: {error_text} Повтори вызов тула "
                        f"{_RANK_TOOL_NAME} с корректным ранжированием."
                    ),
                }
            )
        return messages

    def _no_path_result(
        self,
        question: str,
        candidate_tables: list[str],
        disconnected_pairs: list[tuple[str, str]],
        *,
        ctx: RunContext,
        graph_version: int,
        entity_tables: list[str] | None = None,
        ambiguous: bool = False,
        entity_resolution_error: str | None = None,
    ) -> PlanJoinsResult:
        """Чистое «нет активного пути» → degrade + заявка владельцу (Task 4, BL-003 п.2).

        Заявка — только от ФАКТА отсутствия пути по живому снапшоту (не от
        исключения синка — Ловушка-3); пар без пути может быть много — кап
        константой, очередь владельцу не спамим (ruling Q1).
        """
        notes: list[str] = []
        recorded: list[str] = []
        for left, right in disconnected_pairs[:_MAX_PROPOSALS_PER_RUN]:
            try:
                self._edge_proposals.record_missing_edge(
                    left_table=left,
                    right_table=right,
                    question_sample=question,
                    ctx=ctx,
                )
                recorded.append(f"{left}↔{right}")
            except (EdgeProposalError, ValueError) as exc:
                # ValueError адаптера — нарушение контракта вызова (пустой
                # question_sample): заявка не записана, вердикт честный (ревью M7)
                notes.append(str(exc))
        detail = (
            f"активных рёбер нет для пар: {', '.join(f'{a}↔{b}' for a, b in disconnected_pairs)}"
        )
        if recorded:
            detail += f"; заявки записаны ({len(recorded)}): {', '.join(recorded)}"
        if notes:
            # Заявка не записана — вердикт остаётся честным: сбой записи виден
            detail += "; " + "; ".join(notes)
        if recorded:
            question_text = (
                "Путь между этими сущностями пока не заведён владельцем данных — "
                "заявка отправлена; попробуйте переформулировать вопрос"
            )
        else:
            # Ложь «заявка отправлена» при упавших записях — нарушение честных
            # исходов (ревью I2)
            question_text = (
                "Путь между этими сущностями не заведён, и записать заявку владельцу "
                "не удалось — попробуйте переформулировать вопрос"
            )
        return PlanJoinsResult(
            outcome=PlanOutcome.NO_PATH,
            graph_version=graph_version,
            error=detail,
            clarifying_question=question_text,
            candidate_tables=candidate_tables,
            entity_tables=list(entity_tables or []),
            ambiguous=ambiguous,
            entity_resolution_error=entity_resolution_error,
        )

    @staticmethod
    def _build_plan(
        winner: _RankOption, sem_by_rel: dict[str, EdgeSemantics], graph_version: int
    ) -> JoinPlan:
        """Сборка JoinPlan кодом из победившего пути (модель план не строит).

        Ключи следуют своей таблице: обход против left/right реестра — разворот
        (ruling Q2, юнит-тест маппинга). assumptions — usage_notes рёбер +
        temporal-замечания; mandatory_predicates — skeleton-якоря S10.
        """
        edges: list[JoinPlanEdge] = []
        assumptions: list[str] = []
        mandatory: dict[str, dict[str, Any]] = {}
        for edge in winner.edges:
            sem = sem_by_rel[edge.rel_id]
            from_columns, to_columns = _columns_for_direction(edge, sem)
            edges.append(
                JoinPlanEdge(
                    rel_id=edge.rel_id,
                    from_table=edge.from_table,
                    to_table=edge.to_table,
                    from_columns=from_columns,
                    to_columns=to_columns,
                    join_operator=sem.join_operator,
                    join_type=sem.join_type,
                    fanout_guard=sem.fanout_guard,
                    fanout_one_side=_fanout_one_side(sem),
                )
            )
            if sem.usage_notes:
                assumptions.append(sem.usage_notes)
            if sem.temporal:
                assumptions.append(
                    f"ребро {edge.rel_id} — временная связь {sem.temporal}: уточните период"
                )
            if sem.mandatory_predicates:
                mandatory[edge.rel_id] = sem.mandatory_predicates
        return JoinPlan(
            tables=list(winner.tables),
            edges=edges,
            graph_version=graph_version,
            assumptions=assumptions,
            mandatory_predicates=mandatory,
        )

    # --- Вспомогательное ---

    @staticmethod
    def _fail(
        error: str, *, llm_calls: int = 0, outcome: PlanOutcome = PlanOutcome.FAIL
    ) -> PlanJoinsResult:
        """Честный отказ: fail с уточняющим вопросом, НЕ выдуманный план (Task 3).

        ``outcome`` — FAIL или типизированный BUDGET_STOP (BL-082, ruling R1 S63):
        бюджетный отказ узел проводит в terminal_budget_stop, не в fail.
        """
        return PlanJoinsResult(
            outcome=outcome,
            error=error,
            clarifying_question=_FAIL_CLARIFY_QUESTION,
            llm_calls=llm_calls,
        )

    @staticmethod
    def _chain_meaning(path: _RankOption, sem_by_rel: Mapping[str, EdgeSemantics]) -> str:
        """Бизнес-смысл пути для уточнения: meaning рёбер, не имена таблиц (Q4 S60)."""
        meanings = [
            sem_by_rel[edge.rel_id].meaning
            for edge in path.edges
            if sem_by_rel[edge.rel_id].meaning
        ]
        return " → ".join(meanings) if meanings else "вариант расчёта"


def _normalize_permissions(
    permissions: Mapping[str, Sequence[str]],
) -> dict[str, list[str]]:
    """Нормализация карты прав на границе узла (S00 контракт 3).

    agent_permissions.columns — CSV-текст («id,name», миграция 0001): строка
    разворачивается в список колонок ОДИН раз на границе (ревью I4); валидатор
    домена строку отвергает — fail-closed против подстрочного прохода ключа.
    """
    normalized: dict[str, list[str]] = {}
    for table, columns in permissions.items():
        if isinstance(columns, str):
            normalized[table] = [c.strip() for c in columns.split(",") if c.strip()]
        else:
            normalized[table] = list(columns)
    return normalized


def _fanout_one_side(sem: EdgeSemantics) -> str:
    """Сторона «1» fan-out ребра из cardinality (feat-023, ruling R3 ARCH-GATE
    S32): «1:n» — левая таблица, «n:1» — правая; guard=False — "" (проверка
    fan-out не применяется). Guard на «n:m»/«1:1»/пустой cardinality — дрейф
    реестра: сторона «1» не определена, политика validate_sql была бы
    невычислимой — fail-closed ValueError (прецедент BL-050(c)), честный FAIL
    плана, не «не проверили → пропустили».
    """
    if not sem.fanout_guard:
        return ""
    if sem.cardinality == "1:n":
        return sem.left_table
    if sem.cardinality == "n:1":
        return sem.right_table
    raise ValueError(
        f"ребро {sem.rel_id}: fanout_guard=true при cardinality {sem.cardinality!r} — "
        "сторона «1» не определена; guard-ребро реестра обязано нести cardinality 1:n/n:1"
    )


def _columns_for_direction(
    edge: JoinEdge, sem: EdgeSemantics
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Ключи джойна по направлению обхода: from_columns принадлежат from_table.

    Направление пути может быть развёрнуто против left/right реестра (джойн
    физически симметричен); расхождение таблиц пути и семантики — дрейф,
    fail-closed ValueError (семантика только что прочитана из реестра).
    """
    if edge.from_table == sem.left_table and edge.to_table == sem.right_table:
        return sem.left_columns, sem.right_columns
    if edge.from_table == sem.right_table and edge.to_table == sem.left_table:
        return sem.right_columns, sem.left_columns
    raise ValueError(
        f"ребро {edge.rel_id}: направление пути {edge.from_table}→{edge.to_table} "
        f"не совпадает с реестром {sem.left_table}/{sem.right_table}"
    )


def _parse_ranking(response: LLMResponse, candidate_count: int) -> PathRanking:
    """Разбор выхода тула rank_paths → PathRanking; любой брак — ValueError (текст для M1)."""
    calls = [c for c in response.tool_calls if c.name == _RANK_TOOL_NAME]
    if not calls:
        raise ValueError(f"ответ не содержит вызова тула {_RANK_TOOL_NAME}")
    if len(calls) > 1:
        raise ValueError(f"ожидался один вызов тула {_RANK_TOOL_NAME}, получено {len(calls)}")
    try:
        arguments = json.loads(calls[0].arguments)
    except json.JSONDecodeError as exc:
        raise ValueError(f"аргументы тула — не JSON: {exc}") from exc
    try:
        ranking = PathRanking.model_validate(arguments)
    except ValidationError as exc:
        raise ValueError(f"выход тула не соответствует схеме ранжирования: {exc}") from exc
    indices = ranking.ranking
    if any(not isinstance(i, int) or not 0 <= i < candidate_count for i in indices):
        raise ValueError(
            f"ranking ссылается на несуществующие индексы {indices} "
            f"(кандидатов: {candidate_count}) — выдуманных путей не существует"
        )
    if len(set(indices)) != len(indices):
        raise ValueError(f"дубликаты индексов в ranking: {indices}")
    return ranking


def _last_output_text(response: LLMResponse) -> str:
    """Последний выход модели для M1-контекста ретрая (D-016: без цепочки попыток)."""
    if response.tool_calls:
        return response.tool_calls[0].arguments
    return response.text or ""
