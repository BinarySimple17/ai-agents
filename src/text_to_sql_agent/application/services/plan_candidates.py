"""Общие детерминированные правила планирования solve (S11007, D-067).

Вынесено из V5 `PlanJoinsService` (rulings R1/R2 canon-check S11007): одни и те
же правила кандидатов/глоссария/ориентации путей используют V5-узел
`plan_joins`, target-инструмент `find_join_paths` и код-сборка SQL-плана solve.
Target не импортирует `plan_joins_service` (V5-сервис удаляется на S11013).

Без IO, без LLM: входы — документы знаний, семантика рёбер, права; выход —
чистые значения/`JoinPlan`. Правила D-054/D-055: глоссарий даёт только якорь
совпавшего термина, его `referenced_tables` — ACL-декларация, не кандидаты;
шум (`NOISE`) кандидатов не добавляет.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence

from text_to_sql_agent.application.ports.schema_graph_store import (
    EdgeSemantics,
    JoinEdge,
    JoinPath,
)
from text_to_sql_agent.application.ports.vector_store import (
    RELATIONSHIP_SOURCE_REF_PREFIX,
    DocKind,
    KnowledgeDocument,
)
from text_to_sql_agent.application.services.join_plan_mapping import (
    columns_for_direction,
    fanout_one_side,
)
from text_to_sql_agent.domain.join_plan import (
    JOIN_LEFT,
    JoinChainStep,
    JoinPlan,
    JoinPlanEdge,
    join_chain_issues,
)
from text_to_sql_agent.domain.text_matching import normalize_matching_text

__all__ = [
    "GLOSSARY_SOURCE_REF_PREFIX",
    "GLOSSARY_TERM_STEM_CHARS",
    "MAX_CANDIDATE_TABLES",
    "MAX_PLAN_CANDIDATES",
    "build_join_plan_from_edges",
    "candidate_tables",
    "glossary_requirements",
    "hit_edge_ids",
    "is_renderable",
    "merge_entity_tables",
    "orient_chain",
    "orient_edges",
    "path_sort_key",
]

# Термин глоссария в `source_ref` (`glossary:<термин>`); совпадение по первому
# слову термина и основе 5 букв — компромисс под русские окончания без
# морфологического словаря (S99041 EXP5; AGENTS.md KISS).
GLOSSARY_SOURCE_REF_PREFIX = "glossary:"
GLOSSARY_TERM_STEM_CHARS = 5
# Кап кандидатов-таблиц: пары ≤ 15, бюджет вызовов графа ограничен (caller-side
# кап до стороннего лимита энумерации путей — BL-011 открыт, не закрывает его).
MAX_CANDIDATE_TABLES = 6
# Кап путей-кандидатов на планирование (V5 `_MAX_RANK_CANDIDATES = 5`; ADR-007 §4).
MAX_PLAN_CANDIDATES = 5


def glossary_requirements(
    documents: Sequence[KnowledgeDocument], question: str, allowed: Collection[str]
) -> tuple[frozenset[str], frozenset[str]]:
    """Якоря упомянутых терминов глоссария (D-054/D-055).

    Возвращает (source_ref совпавших глоссариев, обязательные таблицы-якоря).
    Термин ищется по первому слову (основа 5 букв) в вопросе — так «выручка» в
    «Топ-5 товаров по выручке» требует путь с orders (фильтр статуса).
    Совпавшие source_ref используются `candidate_tables` только как фильтр
    релевантности глоссария: его referenced_tables — ACL-декларация, а не
    кандидаты запроса.
    """
    question_folded = normalize_matching_text(question)
    matched_refs: set[str] = set()
    required: set[str] = set()
    allowed_set = set(allowed)
    for doc in documents:
        if doc.doc_kind is not DocKind.GLOSSARY:
            continue
        if not doc.source_ref.startswith(GLOSSARY_SOURCE_REF_PREFIX):
            continue
        term = normalize_matching_text(doc.source_ref[len(GLOSSARY_SOURCE_REF_PREFIX) :].strip())
        words = term.split()
        if not words:
            continue
        stem = words[0][:GLOSSARY_TERM_STEM_CHARS]
        if len(stem) < GLOSSARY_TERM_STEM_CHARS or stem not in question_folded:
            continue
        matched_refs.add(doc.source_ref)
        if doc.table_name in allowed_set:
            required.add(doc.table_name)
    return frozenset(matched_refs), frozenset(required)


def candidate_tables(
    documents: Sequence[KnowledgeDocument],
    allowed: Collection[str],
    *,
    glossary_refs: frozenset[str] = frozenset(),
) -> list[str]:
    """Кандидаты-таблицы из retrieval-хитов ∩ права (deny-by-default).

    Порядок = релевантность поиска (score убывает); для few-shot/связей/DDL —
    якорь + все referenced_tables, для глоссария — только якорь совпавшего
    термина (D-055); шумовой корпус (`NOISE`, D-026/D-040) кандидатов не даёт.
    """
    tables: list[str] = []
    seen: set[str] = set()
    allowed_set = set(allowed)
    for doc in documents:
        if doc.doc_kind is DocKind.NOISE:
            continue
        if doc.doc_kind is DocKind.GLOSSARY:
            if doc.source_ref not in glossary_refs:
                continue
            refs: Sequence[str] = ()
        else:
            refs = doc.referenced_tables
        for table in (doc.table_name, *refs):
            if table and table in allowed_set and table not in seen:
                seen.add(table)
                tables.append(table)
    return tables[:MAX_CANDIDATE_TABLES]


def merge_entity_tables(
    candidate_tables: Sequence[str],
    entity_tables: Sequence[str],
    *,
    required_tables: frozenset[str] = frozenset(),
    max_tables: int = MAX_CANDIDATE_TABLES,
) -> list[str]:
    """Resolved-таблицы и required всегда в кандидатах (кап `max_tables`).

    При полном капе вытесняется только retrieval-хвост вне required/entity;
    resolved добавляются одним extend — одна не вытесняет другую (R1 S99042).
    """
    merged = list(candidate_tables)
    to_add = [table for table in dict.fromkeys(entity_tables) if table not in merged]
    protected = set(required_tables) | set(entity_tables)
    while len(merged) + len(to_add) > max_tables:
        victim = next(
            (i for i in range(len(merged) - 1, -1, -1) if merged[i] not in protected),
            None,
        )
        if victim is None:
            break
        del merged[victim]
    merged.extend(to_add)
    return merged


def hit_edge_ids(documents: Sequence[KnowledgeDocument]) -> list[str]:
    """Рёбра, чьи RELATIONSHIP-документы retrieval нашёл (source_ref = rel:<edge_id>)."""
    prefix = RELATIONSHIP_SOURCE_REF_PREFIX
    return sorted(
        doc.source_ref[len(prefix) :]
        for doc in documents
        if doc.doc_kind is DocKind.RELATIONSHIP and doc.source_ref.startswith(prefix)
    )


def is_renderable(edges: Sequence[JoinEdge], sem_by_rel: Mapping[str, EdgeSemantics]) -> bool:
    """Ориентация рендерима: left по реестру + nullable-инвариант цепочки.

    Отсутствующая семантика — не рендеримо (fail-closed), без `KeyError`:
    частичный ответ `path_semantics` не должен ронять инструмент/валидатор.
    """
    steps: list[JoinChainStep] = []
    for edge in edges:
        sem = sem_by_rel.get(edge.rel_id)
        if sem is None:
            return False
        if sem.join_type == JOIN_LEFT and (
            edge.from_table != sem.left_table or edge.to_table != sem.right_table
        ):
            return False
        steps.append(
            JoinChainStep(
                rel_id=edge.rel_id,
                from_table=edge.from_table,
                to_table=edge.to_table,
                join_type=sem.join_type,
            )
        )
    return not join_chain_issues(steps)


def orient_edges(
    edges: Sequence[JoinEdge], sem_by_rel: Mapping[str, EdgeSemantics]
) -> tuple[JoinEdge, ...] | None:
    """Нормализовать порядок обхода цепочки под семантику LEFT (BL-049).

    Путь графа — неориентированная последовательность рёбер: для inner
    направление безразлично, для left реестр задаёт сохраняемую сторону, а
    INNER после LEFT по nullable-стороне отсекает строки. Пробуем прямое и
    обратное прохождение (исходное предпочитается). None — цепочка не
    рендерима (звёзды/деревья с ≥2 left — вне шага 1 BL-049).
    """
    edges_list = list(edges)
    if is_renderable(edges_list, sem_by_rel):
        return tuple(edges_list)
    reversed_edges = [
        JoinEdge(
            rel_id=edge.rel_id,
            from_table=edge.to_table,
            to_table=edge.from_table,
            weight=edge.weight,
        )
        for edge in reversed(edges_list)
    ]
    if is_renderable(reversed_edges, sem_by_rel):
        return tuple(reversed_edges)
    return None


def orient_chain(path: JoinPath, sem_by_rel: Mapping[str, EdgeSemantics]) -> JoinPath | None:
    """Ориентировать линейную цепочку пути под семантику LEFT (BL-049, S99046)."""
    oriented = orient_edges(path.edges, sem_by_rel)
    if oriented is None:
        return None
    return JoinPath(edges=list(oriented), total_weight=path.total_weight)


def build_join_plan_from_edges(
    tables: Sequence[str],
    edges: Sequence[JoinEdge],
    *,
    sem_by_rel: Mapping[str, EdgeSemantics],
    graph_version: int,
) -> JoinPlan:
    """Единый ассемблер «таблицы + рёбра пути + семантика → JoinPlan» (R1 S11007).

    Ключи следуют своей таблице (маппинг направления), тип/оператор/fan-out —
    из семантики реестра; `usage_notes` и temporal-замечания идут в
    `assumptions`, `mandatory_predicates` — skeleton-якоря. Не-рендеримая
    цепочка или отсутствие семантики — ValueError (fail-closed, без плана).
    """
    edges_list = list(edges)
    for edge in edges_list:
        if edge.rel_id not in sem_by_rel:
            raise ValueError(f"семантика ребра {edge.rel_id} недоступна — план не собран")
    if edges_list and not is_renderable(edges_list, sem_by_rel):
        raise ValueError(
            "не найден рендеримый порядок цепочки: LEFT-рёбра развёрнуты против "
            "реестра или INNER идёт по nullable-стороне"
        )
    plan_edges: list[JoinPlanEdge] = []
    assumptions: list[str] = []
    mandatory: dict[str, dict[str, object]] = {}
    for edge in edges_list:
        sem = sem_by_rel[edge.rel_id]
        from_columns, to_columns = columns_for_direction(edge, sem)
        plan_edges.append(
            JoinPlanEdge(
                rel_id=edge.rel_id,
                from_table=edge.from_table,
                to_table=edge.to_table,
                from_columns=from_columns,
                to_columns=to_columns,
                join_operator=sem.join_operator,
                join_type=sem.join_type,
                fanout_guard=sem.fanout_guard,
                fanout_one_side=fanout_one_side(sem),
            )
        )
        if sem.usage_notes:
            assumptions.append(sem.usage_notes)
        if sem.temporal:
            assumptions.append(
                f"ребро {edge.rel_id} — временная связь {sem.temporal}: уточните период"
            )
        if sem.mandatory_predicates:
            mandatory[edge.rel_id] = dict(sem.mandatory_predicates)
    return JoinPlan(
        tables=list(tables),
        edges=plan_edges,
        graph_version=graph_version,
        assumptions=assumptions,
        mandatory_predicates=mandatory,
    )


def path_sort_key(path: JoinPath, sem_by_rel: Mapping[str, EdgeSemantics]) -> tuple[object, ...]:
    """Детерминированный ключ порядка кандидатов (V5 pre-rank без intent-ноги).

    Минимальный план → вес реестра → rel_id-тайбрейк; пути с temporal-рёбрами
    идут после (дата-чувствительность — допущение, которого вопрос не просил).
    """
    return (
        any(sem_by_rel[edge.rel_id].temporal for edge in path.edges),
        len(path.edges),
        -path.total_weight,
        tuple(edge.rel_id for edge in path.edges),
    )
