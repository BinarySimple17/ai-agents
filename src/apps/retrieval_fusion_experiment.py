"""Экспериментальный контур слияния retrieval (D-026) — read-only, не дефолт.

Зачем: проверка H0 «FTS-нога при α=0.9 не может спасти документ вне dense
top-50» на живом корпусе и сравнение кандидатов исправления (rescue-квота /
другой α / OR-семантика FTS). Канон адаптера, миграции и FSM здесь НЕ
меняются: варианты живут только в этом скрипте до акцепта отчёта
`docs/retrieval-fusion-investigation.md`.

Ноги повторяют SQL адаптера (права — тот же фрагмент импортом, чтобы ACL был
буквально один), но с параметризованной глубиной: для диагностики рангов
цели нужна глубина 500, для вариантов — канонные 50. RRF пересчитан локально
(k — параметр свипа), корректность сверяется с `_rrf_merge` адаптера.

Запуск (одна команда, шлюз — локальный LM Studio с bge-m3):
    uv run --env-file .env python -m apps.retrieval_fusion_experiment
    uv run --env-file .env python -m apps.retrieval_fusion_experiment --out PATH

Метрики: hit@5 — первая цель в позициях 1–5; MRR@8 — по ПЕРВОЙ релевантной цели
(1/ранг в top-8), не усреднение по целям; nDCG@8 — бинарная релевантность по
всем целям, IDCG по min(|цели|, 8). На core-14 first-target и per-target MRR
совпадают (у единственного двухцелевого вопроса вторая цель вне top-8); на
полном identifier-наборе расходятся — отчёт §4 фиксирует это явно.

Сырые данные прогона (ранги и выдачи по вопросам) пишутся JSON-ом в --out.
"""

import json
import math
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from apps.bench_retrieval import _DATASET, HIT_K
from text_to_sql_agent.application.ports.vector_store import DocKind, KnowledgeDocument
from text_to_sql_agent.composition.container import build_container
from text_to_sql_agent.infrastructure.memory.pgvector_store import (
    _RIGHTS_FILTER_SQL,
    RRF_ALPHA_DENSE,
    RRF_K,
    _rrf_merge,
)
from text_to_sql_agent.infrastructure.memory.text_normalizer import normalize_text

# Пользователь — как в бенче: самые широкие права сида без HR-таблиц (u_logist)
USER_ID = "u_logist"
# Глубина диагностики: ранги цели за пределами канонных 50 (E2, «строгий режим»)
DIAG_DEPTH = 500
# Канонная глубина ноги (MAX_LEG_DEPTH адаптера) — варианты считаются по ней
LEG_DEPTH = 50
# Срез выдачи: совпадает с RETRIEVAL_TOP_K (8) в CLI и plan_joins
TOP_K = 8
# Позиции, которые rescue-квота НЕ трогает: final = RRF[:6] + rescue + добор
QUOTA_ANCHOR = 6
# Свип слияния (Step 3): α — вес dense, k — константа RRF
SWEEP_ALPHA = (0.5, 0.6, 0.643, 0.7, 0.9, 1.0)
SWEEP_K = (5, 20, 60)
# Недоступные u_logist таблицы: ACL-leak проверяется точным матчем по ним
FORBIDDEN_TABLES = frozenset({"employees", "bonuses"})
# Демо-вопрос plan_joins (E4): в контенте связи нет лексики «реклама» — граф
# компенсирует; проверяем, что состав кандидатов не зависит от квоты
DEMO_QUESTION = "клиенты, пришедшие из рекламы"
# Кап кандидатов-таблиц plan_joins (BL-011): сравнение входов узла — с капом
MAX_CANDIDATE_TABLES = 6

# Identifier-heavy вопросы (E2): цели — реальные кураторские source_ref ⊆ прав
# u_logist. Пригодность (adversarial) определяется фактическим рангом, не априори.
ADVERSARIAL_CANDIDATES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Что такое e_customers_orders?", ("rel:e_customers_orders",)),
    ("Чем unit_price отличается от price?", ("ddl:order_items",)),
    ("Какие статусы бывают: paid, shipped, cancelled?", ("ddl:orders",)),
    ("Что означает канал ads?", ("ddl:campaigns",)),
    ("Где хранится started_at?", ("ddl:campaigns",)),
    ("Как считается first-touch?", ("rel:e_campaigns_orders",)),
    ("Что такое таблица products?", ("ddl:products",)),
    ("Как связаны orders и order_items?", ("rel:e_orders_items",)),
    ("Что такое e_products_items?", ("rel:e_products_items",)),
    ("Что означает fanout_guard?", ("rel:e_orders_items", "rel:e_products_items")),
    ("Что такое cardinality n:1?", ("rel:e_campaigns_orders",)),
    ("Почему NULL campaign_id теряется при INNER JOIN?", ("rel:e_campaigns_orders",)),
    ("Где хранится customer_id?", ("ddl:customers",)),
    ("Что означает status = cancelled?", ("ddl:orders", "glossary:справочник статусов заказа")),
    ("Как посчитать выручку по campaigns?", ("few_shot:выручка-по-кампаниям",)),
    ("Что такое total в orders?", ("ddl:orders",)),
)

_DENSE_SQL = """
SELECT source_ref, doc_kind, table_name, referenced_tables
FROM agent_knowledge
WHERE {rights}
  AND model_version = %s
ORDER BY embedding <=> %s::vector, id
LIMIT {depth}
"""

# AND-семантика — как в адаптере (plainto_tsquery); OR — кандидат исправления:
# tsquery собирается из лексем запроса, чтобы хоть один терм давал кандидата
_FTS_SQL = """
WITH q AS (
    SELECT {tsquery} AS tsq
)
SELECT k.source_ref, k.doc_kind, k.table_name, k.referenced_tables,
       ts_rank(k.content_tsv, q.tsq) AS rank
FROM agent_knowledge k, q
WHERE q.tsq IS NOT NULL
  AND k.content_tsv @@ q.tsq
  AND {rights}
  AND k.model_version = %s
ORDER BY rank DESC, k.id
LIMIT {depth}
"""

_TSQUERY_AND = "plainto_tsquery('russian', %s)"
_TSQUERY_OR = (
    "to_tsquery('russian', ("
    "SELECT string_agg(DISTINCT quote_literal(lexeme), ' | ')"
    " FROM unnest(to_tsvector('russian', %s)) AS lexeme))"
)
# Identifier-aware OR (кандидат D): OR только по латинским лексемам запроса —
# русские слова вопроса не превращаются в обязательный AND (plainto) и не
# размывают OR (все слова). Нет латинских токенов — поведение как в коде.
_TSQUERY_LATIN = (
    "COALESCE((SELECT to_tsquery('russian',"
    " string_agg(DISTINCT quote_literal(lexeme), ' | '))"
    " FROM unnest(to_tsvector('russian', %s)) AS lexeme"
    " WHERE lexeme ~ '^[a-z0-9][a-z0-9-]*$'),"
    " plainto_tsquery('russian', %s))"
)
# Signal-aware OR (кандидат E): OR по латинским ЛИБО редким русским лексемам
# (df ≤ DF_MAX). Частые слова корпуса («таблиц» — 269 док.) дают только шум;
# редкие несут признак («выручк» — 3, «канал» — 19). Нет таких — как в коде.
_TSQUERY_SIGNAL = (
    "COALESCE((SELECT to_tsquery('russian',"
    " string_agg(DISTINCT quote_literal(lexeme), ' | '))"
    " FROM unnest(to_tsvector('russian', %s)) AS lexeme"
    " WHERE lexeme ~ '^[a-z0-9][a-z0-9-]*$'"
    "    OR (SELECT count(*) FROM agent_knowledge k2"
    "        WHERE k2.content_tsv @@ to_tsquery('russian', quote_literal(lexeme))) <= %s),"
    " plainto_tsquery('russian', %s))"
)
# Порог частоты «редкой» лексемы: df ≤ 25 отсекает «таблиц» (269) и «заказ» (27),
# оставляя доменные термины и идентификаторы; чувствительность — свип ниже
SIGNAL_DF_MAX = 25
# Identifier-gated OR (кандидат F): документ обязан совпасть хотя бы с одним
# латинским токеном запроса (то, ради чего нога добавлялась), а ранжирование
# идёт по OR всех лексем — русские слова вопроса дают буст релевантным
# кураторским документам, но не притягивают шум на чисто русских вопросах
# (нет идентификатора — прежний plainto-AND). ДОЛЖЕН совпадать с
# _FTS_LEG_SQL_TEMPLATE в pgvector_store.py — иначе замер «gated» перестанет
# воспроизводить production-гейт; при правке SQL там синхронизировать здесь.
_TSQUERY_GATED = (
    "COALESCE((SELECT to_tsquery('russian',"
    " '(' || string_agg(DISTINCT quote_literal(lexeme), ' | ')"
    " FILTER (WHERE lexeme ~ '^[a-z][a-z0-9-]*$')"
    " || ') & (' || string_agg(DISTINCT quote_literal(lexeme), ' | ') || ')')"
    " FROM unnest(to_tsvector('russian', %s)) AS lexeme),"
    " plainto_tsquery('russian', %s))"
)
_SEMANTICS = ("and", "or", "latin", "signal", "gated")


@dataclass(frozen=True, slots=True)
class LegRow:
    source_ref: str
    doc_kind: str
    table_name: str | None
    referenced_tables: tuple[str, ...]


class Probe:
    """Один вопрос: вектор считается один раз, ноги — по параметрам."""

    def __init__(self, question: str, embedding: list[float]) -> None:
        self.question = question
        self.vector = "[" + ",".join(repr(float(x)) for x in embedding) + "]"
        self.dense: list[LegRow] = []
        self.fts: dict[str, list[LegRow]] = {semantics: [] for semantics in _SEMANTICS}

    def refs(self, leg: str, semantics: str = "and") -> list[str]:
        rows = self.dense if leg == "dense" else self.fts[semantics]
        return [row.source_ref for row in rows]

    def kind(self, ref: str) -> str:
        row = self.row(ref)
        return row.doc_kind if row else "?"

    def row(self, ref: str) -> LegRow | None:
        for rows in (self.dense, *self.fts.values()):
            for row in rows:
                if row.source_ref == ref:
                    return row
        return None


def _rights_sql(alias: str = "") -> str:
    prefix = f"{alias}." if alias else ""
    return _RIGHTS_FILTER_SQL.replace("referenced_tables", f"{prefix}referenced_tables")


def _rows(raw: Sequence[dict]) -> list[LegRow]:
    return [
        LegRow(
            source_ref=row["source_ref"],
            doc_kind=row["doc_kind"],
            table_name=row["table_name"],
            referenced_tables=tuple(row["referenced_tables"]),
        )
        for row in raw
    ]


def dense_leg(conn, probe: Probe, model_version: str, *, depth: int = DIAG_DEPTH) -> list[LegRow]:
    sql = _DENSE_SQL.format(rights=_rights_sql(), depth=depth)
    raw = conn.execute(sql, (USER_ID, model_version, probe.vector)).fetchall()
    return _rows(raw)


def fts_leg(
    conn, probe: Probe, model_version: str, *, semantics: str, depth: int = DIAG_DEPTH
) -> list[LegRow]:
    tsquery = {
        "and": _TSQUERY_AND,
        "or": _TSQUERY_OR,
        "latin": _TSQUERY_LATIN,
        "signal": _TSQUERY_SIGNAL,
        "gated": _TSQUERY_GATED,
    }[semantics]
    sql = _FTS_SQL.format(tsquery=tsquery, rights=_rights_sql("k"), depth=depth)
    normalized = normalize_text(probe.question)
    prefix = {
        "and": (normalized,),
        "or": (normalized,),
        "latin": (normalized, normalized),
        "signal": (normalized, SIGNAL_DF_MAX, normalized),
        "gated": (normalized, normalized),
    }[semantics]
    params = (*prefix, USER_ID, model_version)
    raw = conn.execute(sql, params).fetchall()
    return _rows(raw)


def rrf(
    dense_refs: Sequence[str],
    fts_refs: Sequence[str],
    *,
    alpha: float = RRF_ALPHA_DENSE,
    k: int = RRF_K,
) -> list[tuple[str, float]]:
    """Взвешенный RRF (1-based ранги, обе ноги суммируются), tie-break по ref."""
    scores: dict[str, float] = {}
    for rank, ref in enumerate(dense_refs, start=1):
        scores[ref] = scores.get(ref, 0.0) + alpha / (k + rank)
    for rank, ref in enumerate(fts_refs, start=1):
        scores[ref] = scores.get(ref, 0.0) + (1.0 - alpha) / (k + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


def quota_merge(
    rrf_refs: Sequence[str],
    fts_only_refs: Sequence[str],
    *,
    quota: int,
) -> list[str]:
    """Rescue-квота: якорь RRF[:6] + резерв из FTS-only, добор из RRF[6:].

    FTS-only — документы FTS-ноги вне dense-ноги; резерв промотирует их в
    слоты 7–8, не трогая позиции 1–6 (инвариант hit@5 core-14).
    """
    anchor = list(rrf_refs[:QUOTA_ANCHOR])
    rescued = [ref for ref in fts_only_refs if ref not in anchor][:quota]
    tail = [ref for ref in rrf_refs[QUOTA_ANCHOR:] if ref not in rescued]
    return [*anchor, *rescued, *tail][:TOP_K]


def _first_rank(refs: Sequence[str], targets: Sequence[str]) -> int | None:
    for rank, ref in enumerate(refs[:TOP_K], start=1):
        if ref in targets:
            return rank
    return None


def _metrics(refs_by_question: dict[str, list[str]], dataset) -> dict[str, float]:
    """hit@5, MRR@8 и nDCG@8 по набору вопросов.

    MRR@8 — по первой релевантной цели (`_first_rank`), не усреднение по целям:
    у вопроса с двумя целями вторая не влияет на MRR. nDCG@8 — бинарная
    релевантность по всем целям, IDCG — по min(|цели|, 8). Определения зафиксированы
    в §4 отчёта: на core-14 они совпадают, на полном identifier-наборе — нет.
    """
    n = len(dataset)
    hits = sum(1 for q, t in dataset if any(ref in t for ref in refs_by_question[q][:HIT_K]))
    mrr = (
        sum(
            1.0 / rank
            for q, t in dataset
            if (rank := _first_rank(refs_by_question[q], t)) is not None
        )
        / n
    )
    ndcg = 0.0
    for q, t in dataset:
        refs = refs_by_question[q][:TOP_K]
        dcg = sum(1.0 / math.log2(rank + 1) for rank, ref in enumerate(refs, 1) if ref in t)
        ideal = sum(1.0 / math.log2(i + 1) for i in range(1, min(len(t), TOP_K) + 1))
        ndcg += dcg / ideal
    return {"hit@5": float(hits), "n": float(n), "mrr@8": mrr, "ndcg@8": ndcg / n}


def variants_for(
    dataset, probes: dict[str, Probe], semantics: str
) -> dict[str, dict[str, list[str]]]:
    """Все варианты слияния для набора вопросов → {вариант: {вопрос: refs}}."""
    variants: dict[str, dict[str, list[str]]] = {}
    for question, _targets in dataset:
        probe = probes[question]
        dense = probe.refs("dense")[:LEG_DEPTH]
        fts = probe.refs("fts", semantics)[:LEG_DEPTH]
        dense_set = set(dense)
        fts_only = [ref for ref in fts if ref not in dense_set]
        merged = [ref for ref, _ in rrf(dense, fts)]
        # Квота «только кураторские»: шум — измерительная инфраструктура, не
        # знание; резерв из шумовых доков сжигает слоты промпта впустую
        curated_only = [ref for ref in fts_only if probe.kind(ref) != "noise"]
        per_variant = {
            "dense": dense[:TOP_K],
            f"rrf_0.9_60_{semantics}": merged[:TOP_K],
            f"quota_q1_{semantics}": quota_merge(merged, fts_only, quota=1),
            f"quota_q2_{semantics}": quota_merge(merged, fts_only, quota=2),
            f"quota_c_q2_{semantics}": quota_merge(merged, curated_only, quota=2),
        }
        for key, refs in per_variant.items():
            variants.setdefault(key, {})[question] = refs
    return variants


def sweep_for(dataset, probes: dict[str, Probe], *, semantics: str) -> dict[str, dict]:
    table: dict[str, dict] = {}
    for alpha in SWEEP_ALPHA:
        for k in SWEEP_K:
            key = f"α={alpha:<5} k={k:<2} {semantics}"
            table[key] = {
                question: [
                    ref
                    for ref, _ in rrf(
                        probes[question].refs("dense")[:LEG_DEPTH],
                        probes[question].refs("fts", semantics)[:LEG_DEPTH],
                        alpha=alpha,
                        k=k,
                    )
                ]
                for question, _ in dataset
            }
    return table


def _rank_of(refs: Sequence[str], targets: Sequence[str]) -> str:
    for rank, ref in enumerate(refs, start=1):
        if ref in targets:
            return str(rank)
    return "—"


def main() -> int:
    out_path = Path(sys.argv[sys.argv.index("--out") + 1]) if "--out" in sys.argv else None
    container = build_container()
    settings = container.settings
    model_version = settings.embedding_model
    embed = container.llm.embed
    dataset = [*_DATASET, *ADVERSARIAL_CANDIDATES]

    probes: dict[str, Probe] = {}
    try:
        with psycopg.connect(settings.agent_planner_dsn, row_factory=dict_row) as conn:
            print(f"Корпус: {_corpus_stats(conn)}")
            for question, _targets in dataset:
                probe = Probe(question, embed([question])[0])
                probe.dense = dense_leg(conn, probe, model_version)
                for semantics in _SEMANTICS:
                    probe.fts[semantics] = fts_leg(conn, probe, model_version, semantics=semantics)
                probes[question] = probe
            acl = _acl_probe(conn, probes, model_version, embed)
            demo_lines = _demo_check(conn, probes, model_version, embed)
    finally:
        container.graph_store.close()

    _assert_rrf_matches_adapter(probes, dataset[0][0])
    _print_ranks(dataset, probes)

    for semantics, label in (
        ("and", "AND — как в коде"),
        ("or", "OR — все термы"),
        ("latin", "identifier-aware OR — латинские термы"),
        ("signal", "signal OR — латинские + редкие русские (df≤25)"),
        ("gated", "identifier-gated OR — латинский терм обязателен"),
    ):
        _print_metrics(
            f"core-14 — FTS {label}",
            variants_for(_DATASET, probes, semantics),
            _DATASET,
        )

    adversarial = _adversarial_subset(probes)
    print(f"\nAdversarial-subset (цель вне dense top-{TOP_K}): {len(adversarial)}")
    for question, targets in adversarial:
        print(f"  - {question} → {', '.join(targets)}")
    for semantics in _SEMANTICS:
        if adversarial:
            _print_metrics(
                f"adversarial — FTS {semantics}",
                variants_for(adversarial, probes, semantics),
                adversarial,
            )

    _print_sweep("core-14", _DATASET, probes)
    if adversarial:
        _print_sweep("adversarial", adversarial, probes)
    _print_quota_slots(dataset, probes)
    print("\nДемо plan_joins — вход узла под текущим и предлагаемым слиянием")
    for line in demo_lines:
        print(line)
    print(f"\nACL-leak (u_logist, employees/bonuses): {acl['leaks']}")

    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(
                {
                    "user": USER_ID,
                    "model_version": model_version,
                    "leg_depth": LEG_DEPTH,
                    "diag_depth": DIAG_DEPTH,
                    "questions": {
                        q: {
                            "dense": p.refs("dense"),
                            **{
                                f"fts_{semantics}": p.refs("fts", semantics)
                                for semantics in _SEMANTICS
                            },
                        }
                        for q, p in probes.items()
                    },
                    "acl": acl,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"Сырые данные: {out_path}")
    return 0


def _assert_rrf_matches_adapter(probes: dict[str, Probe], question: str) -> None:
    probe = probes[question]
    dense = probe.refs("dense")[:LEG_DEPTH]
    fts = probe.refs("fts", "and")[:LEG_DEPTH]
    local = [ref for ref, _ in rrf(dense, fts)]
    adapter = [
        doc.source_ref
        for doc in _rrf_merge(
            [_doc_from_ref(ref) for ref in dense],
            [_doc_from_ref(ref) for ref in fts],
            alpha_dense=RRF_ALPHA_DENSE,
        )
    ]
    assert local == adapter, "локальный RRF разошёлся с адаптером"


def _doc_from_ref(ref: str) -> KnowledgeDocument:
    return KnowledgeDocument(
        doc_kind=DocKind.NOISE,
        table_name=None,
        referenced_tables=[],
        content="placeholder",
        model_version="placeholder",
        source_ref=ref,
    )


def _corpus_stats(conn) -> str:
    raw = conn.execute(
        "SELECT count(*) AS total, count(*) FILTER (WHERE doc_kind='noise') AS noise "
        "FROM agent_knowledge"
    ).fetchone()
    return f"{raw['total']} док. (noise {raw['noise']})"


def _acl_probe(conn, probes: dict[str, Probe], model_version: str, embed) -> dict:
    """Точный матч по недоступным таблицам: ни одна нога не возвращает документ."""
    leaks: list[dict] = []
    for question in ("employees", "bonuses", "премии сотрудников", "e_employees_bonuses"):
        probe = Probe(question, embed([question])[0])
        probe.dense = dense_leg(conn, probe, model_version)
        for semantics in _SEMANTICS:
            probe.fts[semantics] = fts_leg(conn, probe, model_version, semantics=semantics)
        probes[question] = probe
        for leg, rows in (
            ("dense", probe.dense),
            *((f"fts_{semantics}", probe.fts[semantics]) for semantics in _SEMANTICS),
        ):
            for row in rows:
                if set(row.referenced_tables) & FORBIDDEN_TABLES:
                    leaks.append({"question": question, "leg": leg, "ref": row.source_ref})
    return {"leaks": len(leaks), "detail": leaks}


def _print_ranks(dataset, probes: dict[str, Probe]) -> None:
    print("\nСырые ранги цели (dense глубина 500; FTS три семантики; гибрид α=0.9)")
    print(
        f"{'вопрос':<52} {'dense':>7} {'AND':>6} {'OR':>6} {'LAT':>6} {'SIG':>6} {'GAT':>6} "
        f"{'hAND':>6} {'hOR':>6} {'hLAT':>6} {'hSIG':>6} {'hGAT':>6}"
    )
    for question, targets in dataset:
        probe = probes[question]
        dense = probe.refs("dense")
        fts_and = probe.refs("fts", "and")
        fts_or = probe.refs("fts", "or")
        fts_latin = probe.refs("fts", "latin")
        hybrid_and = [ref for ref, _ in rrf(dense[:LEG_DEPTH], fts_and[:LEG_DEPTH])]
        hybrid_or = [ref for ref, _ in rrf(dense[:LEG_DEPTH], fts_or[:LEG_DEPTH])]
        fts_signal = probe.refs("fts", "signal")
        fts_gated = probe.refs("fts", "gated")
        hybrid_latin = [ref for ref, _ in rrf(dense[:LEG_DEPTH], fts_latin[:LEG_DEPTH])]
        hybrid_signal = [ref for ref, _ in rrf(dense[:LEG_DEPTH], fts_signal[:LEG_DEPTH])]
        hybrid_gated = [ref for ref, _ in rrf(dense[:LEG_DEPTH], fts_gated[:LEG_DEPTH])]
        values = [
            _rank_of(dense, targets),
            _rank_of(fts_and, targets),
            _rank_of(fts_or, targets),
            _rank_of(fts_latin, targets),
            _rank_of(fts_signal, targets),
            _rank_of(fts_gated, targets),
            _rank_of(hybrid_and, targets),
            _rank_of(hybrid_or, targets),
            _rank_of(hybrid_latin, targets),
            _rank_of(hybrid_signal, targets),
            _rank_of(hybrid_gated, targets),
        ]
        print(
            f"{question:<52} "
            + " ".join(
                f"{value:>6}" if i else f"{value:>7}" for i, value in enumerate(values, start=1)
            )
        )


def _print_metrics(title: str, variants: dict[str, dict[str, list[str]]], dataset) -> None:
    print(f"\n{title}")
    print(f"{'вариант':<24} {'hit@5':>8} {'MRR@8':>7} {'nDCG@8':>7}")
    for variant, refs_by_question in variants.items():
        values = _metrics(refs_by_question, dataset)
        print(
            f"{variant:<24} {int(values['hit@5'])}/{int(values['n']):<5} "
            f"{values['mrr@8']:>7.3f} {values['ndcg@8']:>7.3f}"
        )


def _adversarial_subset(probes: dict[str, Probe]) -> list[tuple[str, tuple[str, ...]]]:
    subset = []
    for question, targets in ADVERSARIAL_CANDIDATES:
        rank = _rank_of(probes[question].refs("dense"), targets)
        if rank == "—" or int(rank) > TOP_K:
            subset.append((question, targets))
    return subset


def _print_sweep(title: str, dataset, probes: dict[str, Probe]) -> None:
    print(f"\nСвип α×k ({title}): hit@5 / MRR@8 / nDCG@8")
    print(f"{'α':>5} {'k':>3} {'FTS':>4} {'hit@5':>7} {'MRR@8':>7} {'nDCG@8':>7}")
    for semantics in _SEMANTICS:
        for key, refs_by_question in sweep_for(dataset, probes, semantics=semantics).items():
            values = _metrics(refs_by_question, dataset)
            alpha, k = key.split()[0][2:], key.split()[1][2:]
            print(
                f"{alpha:>5} {k:>3} {semantics:>4} {int(values['hit@5'])}/{int(values['n']):<5} "
                f"{values['mrr@8']:>7.3f} {values['ndcg@8']:>7.3f}"
            )


def _allowed_tables(conn) -> set[str]:
    raw = conn.execute(
        "SELECT DISTINCT p.table_name FROM agent_user_roles ur "
        "JOIN agent_permissions p ON p.role = ur.role WHERE ur.user_id = %s",
        (USER_ID,),
    ).fetchall()
    return {row["table_name"] for row in raw}


def _plan_inputs(
    probe: Probe, refs: Sequence[str], allowed: set[str]
) -> tuple[list[str], list[str]]:
    """Вход узла plan_joins: кандидаты-таблицы ∩ права (шум — не знание) и рёбра."""
    tables: list[str] = []
    edges: list[str] = []
    for ref in refs:
        row = probe.row(ref)
        if row is None or row.doc_kind == "noise":
            continue
        for table in (row.table_name, *row.referenced_tables):
            if table and table in allowed and table not in tables:
                tables.append(table)
        if row.doc_kind == "relationship" and ref.startswith("rel:"):
            edges.append(ref[len("rel:") :])
    return tables[:MAX_CANDIDATE_TABLES], sorted(edges)


def _demo_check(conn, probes: dict[str, Probe], model_version: str, embed) -> list[str]:
    allowed = _allowed_tables(conn)
    probe = Probe(DEMO_QUESTION, embed([DEMO_QUESTION])[0])
    probe.dense = dense_leg(conn, probe, model_version)
    for semantics in _SEMANTICS:
        probe.fts[semantics] = fts_leg(conn, probe, model_version, semantics=semantics)
    probes[DEMO_QUESTION] = probe
    dense = probe.refs("dense")[:LEG_DEPTH]
    merged = [ref for ref, _ in rrf(dense, probe.refs("fts", "or")[:LEG_DEPTH])]
    fts_only = [ref for ref in probe.refs("fts", "or")[:LEG_DEPTH] if ref not in set(dense)]
    curated = [ref for ref in fts_only if probe.kind(ref) != "noise"]
    variants = {
        "текущий (AND)": [ref for ref, _ in rrf(dense, probe.refs("fts", "and")[:LEG_DEPTH])][
            :TOP_K
        ],
        "A′ (OR + квота q2, только кураторские)": quota_merge(merged, curated, quota=2),
    }
    lines = []
    for name, refs in variants.items():
        tables, edges = _plan_inputs(probe, refs, allowed)
        rescued = [ref for ref in refs[QUOTA_ANCHOR:] if ref in set(curated)]
        lines.append(f"  {name}: таблицы={tables} рёбра={edges} rescue-слоты={rescued}")
    return lines


def _print_quota_slots(dataset, probes: dict[str, Probe]) -> None:
    print("\nRescue-квота q=2: состав слотов 7–8 (noise не фильтруется)")
    for semantics in _SEMANTICS:
        noise = slots = empty = anchor_drift = 0
        for question, _targets in dataset:
            probe = probes[question]
            dense = probe.refs("dense")[:LEG_DEPTH]
            fts = probe.refs("fts", semantics)[:LEG_DEPTH]
            fts_only = [ref for ref in fts if ref not in set(dense)]
            merged = [ref for ref, _ in rrf(dense, fts)]
            final = quota_merge(merged, fts_only, quota=2)
            for ref in final[QUOTA_ANCHOR:]:
                slots += 1
                noise += probe.kind(ref) == "noise"
            empty += len(fts_only) == 0
            anchor_drift += final[:QUOTA_ANCHOR] != merged[:QUOTA_ANCHOR]
        print(
            f"  {semantics}: noise в rescue-слотах {noise}/{slots}; "
            f"вопросов без FTS-only кандидатов {empty}/{len(dataset)}; "
            f"сдвиг позиций 1–6: {anchor_drift}"
        )


if __name__ == "__main__":
    sys.exit(main())
