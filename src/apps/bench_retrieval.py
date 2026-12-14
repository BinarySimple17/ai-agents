"""Бенч retrieval: hit@5 dense-only vs гибрид — baseline для апгрейдов (S26 Task 6).

Канон D-026 (+доп. 2): смоук-метрика на 10–20 русских вопросах с известными
целевыми документами; фиксируется в отчёте сессии и model-card §1, с ней
сравниваются будущие апгрейды (реранкер — кандидат при недостаточном baseline).
Инвариант D-026 доп. 6(в): **гибрид ≥ dense** (на корпусах-якорях взвешенный
RRF не теряет хиты dense) — если ниже, бенч завершается кодом 1 с разбором промахов
(стоп-сигнал: тюнинг α_dense по канону, реранкер — только решение владельца).

Методика: режим dense-only — тот же адаптер с α_dense=1.0 (вклад FTS-ноги
нулевой, порядок = чистому dense-ранжированию, hit@5 эквивалентен; контейнер
собирается build_container(rrf_alpha_dense=DENSE_ONLY_ALPHA) — сборка зависимостей
только в composition, I3 ревью S26); гибрид — канонное α_dense=0.5. top_k =
RETRIEVAL_TOP_K (8, S24): бенч меряет hit@5 по 8 выданным — целевые документы
в top-8, выдача не «удлиняется» ради метрики (Ловушки-7). Пользователь —
u_logist (самые широкие права сида: customers/campaigns/orders/order_items/
products): шумовой корпус объявляет таблицы по упоминаниям (ruling N2), цели
датасета лежат в этих таблицах; HR-цели (bonuses/employees) в датасет не
входят — они вне мира u_logist. Реальный шлюз (эмбеддер bge-m3) — ручная
Layer-3 операция, в тестах не вызывается (S00 правило 7).
"""

import math
import sys
from collections.abc import Sequence

from apps.cli import RETRIEVAL_TOP_K  # S24: 8 документов в выдаче — единый источник
from text_to_sql_agent.composition.container import build_container
from text_to_sql_agent.domain.entities import RunContext

BENCH_USER_ID = "u_logist"  # самые широкие права сида 0003 (см. докстринг)
HIT_K = 5  # метрика hit@5: цель в первых HIT_K позициях выдачи (канон D-026)
# Режим dense-only: α_dense=1.0 — вклад FTS-ноги нулевой, порядок = чистому dense
# (вес передаётся контейнеру параметром сборки; apps не импортирует адаптер — S30)
DENSE_ONLY_ALPHA = 1.0

# Датасет: (вопрос, целевые source_ref) — цели видны BENCH_USER_ID; вопрос
# словами пользователя, не дословно заголовком документа (иначе dense всегда
# попадает — тривиальный замер, D-026)
_DATASET: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Что такое выручка и как её правильно считать?", ("glossary:выручка",)),
    ("Теряются ли заказы, не попавшие ни в одну кампанию?", ("glossary:заказ вне кампании",)),
    ("Как правильно фильтровать клиентов из России?", ("glossary:клиент из РФ",)),
    ("Какие значения страны встречаются в данных клиентов?", ("glossary:справочник стран",)),
    ("Какие бывают статусы у заказов?", ("glossary:справочник статусов заказа",)),
    ("Из чего состоит позиция заказа?", ("glossary:позиция заказа",)),
    ("Сколько всего заказов в базе?", ("few_shot:всего-заказов",)),
    ("Сколько заказов у клиентов из РФ?", ("few_shot:заказы-из-РФ",)),
    ("Покажи выручку по рекламным кампаниям", ("few_shot:выручка-по-кампаниям",)),
    ("Кто самые активные клиенты по числу заказов?", ("few_shot:топ-клиентов",)),
    ("Как устроена таблица заказов на уровне БД?", ("ddl:orders",)),
    ("Какая структура у таблицы клиентов?", ("ddl:customers",)),
    ("Как связаны заказы и клиенты?", ("rel:e_customers_orders",)),
    ("Как товары попадают в заказы?", ("rel:e_orders_items", "rel:e_products_items")),
)

# Identifier-heavy вопросы (E2): цели — реальные кураторские source_ref ⊆ прав
# u_logist. Пригодность (adversarial) определяется фактическим рангом, не априори.
# Набор отдельный от core-14: здесь цель — не средний вопрос, а точный
# идентификатор или термин из карточки, где FTS-нога обязана внести вклад.
IDENTIFIER_DATASET: tuple[tuple[str, tuple[str, ...]], ...] = (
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


def _first_rank(refs: Sequence[str], targets: Sequence[str]) -> int | None:
    """Позиция (1-based) первой цели в top-RETRIEVAL_TOP_K; None — цели нет."""
    for rank, ref in enumerate(refs[:RETRIEVAL_TOP_K], start=1):
        if ref in targets:
            return rank
    return None


def _metrics(refs_by_question: dict[str, list[str]], dataset) -> dict[str, float]:
    """hit@5, MRR@8 и nDCG@8 по набору вопросов.

    MRR@8 — по первой релевантной цели (`_first_rank`), не усреднение по целям:
    у вопроса с двумя целями вторая не влияет на MRR. nDCG@8 — бинарная
    релевантность по всем целям, IDCG — по min(|цели|, 8). На core-14
    first-target и per-target MRR совпадают; на identifier-16 расходятся
    (у вопроса `fanout_guard` две цели) — методика зафиксирована в §4 отчёта
    `docs/retrieval-fusion-investigation.md`.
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
        refs = refs_by_question[q][:RETRIEVAL_TOP_K]
        dcg = sum(1.0 / math.log2(rank + 1) for rank, ref in enumerate(refs, 1) if ref in t)
        ideal = sum(1.0 / math.log2(i + 1) for i in range(1, min(len(t), RETRIEVAL_TOP_K) + 1))
        ndcg += dcg / ideal
    return {"hit@5": float(hits), "n": float(n), "mrr@8": mrr, "ndcg@8": ndcg / n}


def _run_bench(
    container,  # гибридный контур (канонное α_dense=0.5, D-026 доп. 6)
    container_dense,  # dense-only контур (α_dense=1.0 — вклад FTS-ноги нулевой)
    ctx: RunContext,
    dataset: tuple[tuple[str, tuple[str, ...]], ...],
    label: str = "",
) -> dict[str, dict[str, list[str]]]:
    subject = f"на {len(dataset)} вопросах"
    if label:
        subject += f" — {label}"
    print(
        f"Бенч retrieval: hit@5 {subject} (top_k={RETRIEVAL_TOP_K}, "
        f"пользователь {BENCH_USER_ID}, корпус = кураторский + шумовой)"
    )
    print(f"{'вопрос':<52} {'dense':>6} {'гибрид':>7}")
    refs: dict[str, dict[str, list[str]]] = {"dense": {}, "hybrid": {}}
    for question, targets in dataset:
        [vector] = container.llm.embed([question])
        for mode, store in (
            ("dense", container_dense.vector_store),
            ("hybrid", container.vector_store),
        ):
            docs = store.search(question, vector, ctx=ctx, top_k=RETRIEVAL_TOP_K)
            refs[mode][question] = [doc.source_ref for doc in docs]
        dense_rank = _first_rank(refs["dense"][question], targets)
        hybrid_rank = _first_rank(refs["hybrid"][question], targets)
        print(
            f"{question:<52} {('—' if dense_rank is None else dense_rank):>6} "
            f"{('—' if hybrid_rank is None else hybrid_rank):>7}"
        )
    return refs


def _print_totals(
    label: str,
    dataset: tuple[tuple[str, tuple[str, ...]], ...],
    refs: dict[str, dict[str, list[str]]],
) -> tuple[dict[str, float], dict[str, float]]:
    suffix = f" ({label})" if label else ""
    metrics = {mode: _metrics(refs[mode], dataset) for mode in ("dense", "hybrid")}
    total = int(metrics["dense"]["n"])
    print(
        f"\nИтог hit@{HIT_K}{suffix}: dense {int(metrics['dense']['hit@5'])}/{total}, "
        f"гибрид {int(metrics['hybrid']['hit@5'])}/{total}"
    )
    print(
        f"MRR@8 / nDCG@8{suffix}: dense {metrics['dense']['mrr@8']:.3f} / "
        f"{metrics['dense']['ndcg@8']:.3f}, гибрид {metrics['hybrid']['mrr@8']:.3f} / "
        f"{metrics['hybrid']['ndcg@8']:.3f}"
    )
    return metrics["dense"], metrics["hybrid"]


def main() -> int:
    container = build_container()  # гибрид: канонное α_dense=0.5 (D-026 доп. 6)
    ctx = RunContext(trace_id="bench-retrieval", user_id=BENCH_USER_ID)
    # dense-only: тот же контур с α=1.0 — сборка ТОЛЬКО через composition (I3 ревью)
    container_dense = build_container(rrf_alpha_dense=DENSE_ONLY_ALPHA)
    try:
        for dataset, label in (
            (_DATASET, ""),
            (IDENTIFIER_DATASET, "вопросы с идентификаторами"),
        ):
            refs = _run_bench(container, container_dense, ctx, dataset, label)
            dense, hybrid = _print_totals(label, dataset, refs)
            if hybrid["hit@5"] < dense["hit@5"]:
                print(
                    f"\nСТОП: hit@{HIT_K}(гибрид) < hit@{HIT_K}(dense) — инвариант D-026 нарушен."
                )
                print("Разбор промахов гибрида:")
                for question, targets in dataset:
                    if _first_rank(refs["hybrid"][question], targets) is None:
                        print(f"  - {question}")
                print("Тюнинг α_dense по канону D-026; реранкер — только решение владельца.")
                return 1
            for question, targets in dataset:
                if _first_rank(refs["hybrid"][question], targets) is None:
                    print(f"промах (оба режима): {question}")
    finally:
        # Второй контейнер — свой Neo4j-драйвер: не закрывать — незакрытый ресурс
        # (new-m2 ревью S26; бенч — one-shot, но гигиена одна для всех точек входа)
        container_dense.graph_store.close()
    print("Инвариант D-026 выполняется: гибрид ≥ dense — baseline записан в model-card §1.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
