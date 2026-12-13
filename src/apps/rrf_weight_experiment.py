"""Эксперимент: можно ли отказаться от rescue-квоты, изменив вес dense-ноги RRF.

Гипотеза: при α=0.9 документ, найденный только FTS-ногой, не может попасть в
top-8 ни при каком k (0.1/(k+1) < 0.9/(k+8)); порог входа — α < (k+8)/(2k+9),
для k=60 это ≈0.527. Значит, при α ≤ 0.5 FTS-нога влияет сама, без «заплатки».

Меряем на живом корпусе (324 док., пользователь u_logist):
  core-14 — вопросы бенча без идентификаторов;
  identifier-16 — вопросы с латинскими идентификаторами.
Для каждого α — только RRF, без квоты. Базовая точка — боевой адаптер
(α=0.9 + rescue-квота). Метрики — hit@5, MRR@8, nDCG@8; дополнительно:
сколько кураторских FTS-only документов входит в top-8 и сколько шума.

Запуск из корня репозитория:
  uv run --env-file .env python -m apps.rrf_weight_experiment
"""

from __future__ import annotations

import psycopg
from psycopg.rows import dict_row

from apps import retrieval_fusion_experiment as exp
from text_to_sql_agent.composition.container import build_container
from text_to_sql_agent.infrastructure.memory.pgvector_store import RRF_ALPHA_DENSE

CORE = exp._DATASET
IDENTIFIER = exp.ADVERSARIAL_CANDIDATES
ALPHAS = (0.4, 0.45, 0.5, 0.55, 0.6, 0.65, 0.7, 0.8, 0.9, 1.0)
TOP_K = exp.TOP_K
LEG_DEPTH = exp.LEG_DEPTH
TARGET_QUESTION = "Как связаны orders и order_items?"
TARGET_REF = "rel:e_orders_items"
COMPETING_REF = "ddl:order_items"


def _refs(probe: exp.Probe, alpha: float) -> list[str]:
    dense = probe.refs("dense")[:LEG_DEPTH]
    fts = probe.refs("fts", "gated")[:LEG_DEPTH]
    return [ref for ref, _ in exp.rrf(dense, fts, alpha=alpha, k=exp.RRF_K)]


def _stats(dataset, refs_by_question: dict[str, list[str]], probes: dict[str, exp.Probe]) -> dict:
    merged = {q: refs_by_question[q] for q, _ in dataset}
    metrics = exp._metrics(merged, dataset)
    curated = 0
    noise = 0
    fts_only = 0
    for question, _targets in dataset:
        top = merged[question][:TOP_K]
        curated += sum(1 for ref in top if probes[question].kind(ref) != "noise")
        noise += sum(1 for ref in top if probes[question].kind(ref) == "noise")
        dense_refs = set(probes[question].refs("dense"))
        fts_only += sum(
            1 for ref in top if ref not in dense_refs and probes[question].kind(ref) != "noise"
        )
    n = len(dataset)
    return {
        **metrics,
        "curated@8": curated / n,
        "noise@8": noise / n,
        "fts_only@8": fts_only / n,
    }


def main() -> int:
    container = build_container()
    settings = container.settings
    model_version = settings.embedding_model

    dataset = [*CORE, *IDENTIFIER]
    probes: dict[str, exp.Probe] = {}
    try:
        with psycopg.connect(settings.agent_planner_dsn, row_factory=dict_row) as conn:
            for question, _targets in dataset:
                probe = exp.Probe(question, container.llm.embed([question])[0])
                probe.dense = exp.dense_leg(conn, probe, model_version, depth=LEG_DEPTH)
                probe.fts["gated"] = exp.fts_leg(
                    conn, probe, model_version, semantics="gated", depth=LEG_DEPTH
                )
                probes[question] = probe
    finally:
        container.graph_store.close()

    exp._assert_rrf_matches_adapter(probes, dataset[0][0])

    print(
        f"Корпус: {len(dataset)} вопросов (core {len(CORE)} + identifier {len(IDENTIFIER)}), "
        f"глубина ноги {LEG_DEPTH}, top-{TOP_K}, FTS — gated"
    )
    print(f"Канон адаптера: α={RRF_ALPHA_DENSE}, rescue-квоты нет\n")

    header = (
        f"{'вариант':<28} {'core hit@5':>10} {'MRR':>6} {'nDCG':>6} "
        f"{'id hit@5':>9} {'MRR':>6} {'nDCG':>6} {'FTS-only@8':>10} {'noise@8':>8}"
    )
    print(header)
    print("-" * len(header))

    for alpha in ALPHAS:
        refs = {q: _refs(probes[q], alpha) for q, _ in dataset}
        core = _stats(CORE, refs, probes)
        ident = _stats(IDENTIFIER, refs, probes)
        print(
            f"{f'α={alpha} без квоты':<28} "
            f"{core['hit@5']:>7.0f}/{core['n']:<2.0f} {core['mrr@8']:>6.3f} "
            f"{core['ndcg@8']:>6.3f} {ident['hit@5']:>6.0f}/{ident['n']:<2.0f} "
            f"{ident['mrr@8']:>6.3f} {ident['ndcg@8']:>6.3f} "
            f"{ident['fts_only@8']:>10.2f} {ident['noise@8']:>8.2f}"
        )

    print(f"\nВопрос «{TARGET_QUESTION}»: место цели {TARGET_REF} и конкурента {COMPETING_REF}")
    probe = probes[TARGET_QUESTION]
    print(f"{'вариант':<28} {'rel rank':>8} {'ddl rank':>8} {'top-8'}")
    for alpha in ALPHAS:
        refs = _refs(probe, alpha)
        top = ", ".join(refs[:TOP_K])
        print(
            f"{f'α={alpha} без квоты':<28} "
            f"{_rank(refs, TARGET_REF):>8} {_rank(refs, COMPETING_REF):>8} {top}"
        )
    return 0


def _rank(refs: list[str], target: str) -> str:
    return str(refs.index(target) + 1) if target in refs else "—"


if __name__ == "__main__":
    raise SystemExit(main())
