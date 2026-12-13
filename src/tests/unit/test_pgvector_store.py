"""Юнит-тесты PgVectorStore на моках курсора (S06 Task 5, S26 Task 3; S00 правило 7 — без БД).

Проверяется форма SQL поиска: фильтр прав — джойн с настройками в самом запросе
ОБЕИХ ног ДО слияния (ADR-005 deny-by-default, NFR-4; Ловушки-2 S26), инвариант
по всем referenced_tables (ревью S06 Critical-1), user_id — bind-параметром
(данные, не литералы SQL); контракты размерности (EMBEDDING_DIM), replace-
семантика upsert (ruling N1 S26: upsert + удаление устаревших неймспейсов одной
транзакцией), нормализация контента при записи (D-026 доп. 1(2)), фильтр
model_version (BL-009 M3), типизированная ошибка хранилища и разделение
DSN-каналов (search → planner, upsert → write; ruling W1). Формула взвешенного
RRF — на чистой функции _rrf_merge (якорь BEIR D-026: dense-ранг-1 бьёт
FTS-only-ранг-1). Поведение фильтра на живых данных — integration
test_vector_memory.py / test_hybrid_memory.py.
"""

import psycopg
import pytest

import text_to_sql_agent.infrastructure.memory.pgvector_store as pgvector_module
from text_to_sql_agent.application.ports.vector_store import (
    EMBEDDING_DIM,
    DocKind,
    KnowledgeDocument,
    VectorStoreError,
)
from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.infrastructure.memory.pgvector_store import (
    DENSE_ONLY_ALPHA,
    MAX_LEG_DEPTH,
    RRF_ALPHA_DENSE,
    RRF_K,
    RRF_QUOTA_ANCHOR,
    PgVectorStore,
    _apply_rescue_quota,
    _rrf_merge,
    _to_pgvector,
)

_DSN = "postgresql://agent_planner:pw@127.0.0.1:5432/agent"
_WRITE_DSN = "postgresql://postgres:pw@127.0.0.1:5432/agent"
_VEC = [0.01] * EMBEDDING_DIM
_QUERY = "выручка по заказам"
_CTX = RunContext(trace_id="t-1", user_id="u_analyst")

# Маркеры SQL ног на двойнике соединения: dense-нога содержит оператор cosine,
# FTS-нога — OR-сборку tsquery из лексем запроса (отчёт retrieval-fusion §3:
# plainto-AND делает все слова вопроса обязательными и на живом корпусе пуст)
_DENSE_MARKER = "embedding <=>"
_FTS_MARKER = "to_tsquery('russian'"


class _FakeCursor:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def fetchall(self) -> list[dict]:
        return list(self._rows)


class _FakeUpsertCursor:
    def __init__(self, conn: "_FakeConn") -> None:
        self._conn = conn

    def __enter__(self) -> "_FakeUpsertCursor":
        return self

    def __exit__(self, *args: object) -> bool:
        return False

    def executemany(self, sql: str, params: list[tuple]) -> None:
        self._conn.executed.append((sql, params))

    def execute(self, sql: str, params: object = None) -> None:
        self._conn.executed.append((sql, params))


class _FakeConn:
    def __init__(
        self,
        rows: list[dict] | None = None,
        rows_by_marker: dict[str, list[dict]] | None = None,
    ) -> None:
        self.rows = rows or []
        self.rows_by_marker = rows_by_marker or {}
        self.executed: list[tuple[str, object]] = []
        self.dsn: str | None = None

    def __enter__(self) -> "_FakeConn":
        return self

    def __exit__(self, *args: object) -> bool:
        return False

    def execute(self, sql: str, params: object = None, prepare: bool = False):  # noqa: ARG002
        self.executed.append((sql, params))
        rows = self.rows
        for marker, marker_rows in self.rows_by_marker.items():
            if marker in sql:
                rows = marker_rows
                break
        return _FakeCursor(rows)

    def cursor(self) -> _FakeUpsertCursor:
        return _FakeUpsertCursor(self)


def _row(
    i: int = 0, table: str | None = "orders", kind: str = "ddl", ref: str | None = None
) -> dict:
    return {
        "id": i,
        "doc_kind": kind,
        "table_name": table,
        "referenced_tables": [table] if table else [],
        "content": f"[таблица: {table}] контент {i}",
        "model_version": "text-embedding-bge-m3",
        "source_ref": ref or f"ddl:{table}:{i}",
        "leg_score": 0.87 - i * 0.1,
    }


def _doc(ref: str, *, table: str | None = "orders", kind: str = "ddl") -> KnowledgeDocument:
    return KnowledgeDocument(
        doc_kind=DocKind(kind),
        table_name=table,
        referenced_tables=[table] if table else [],
        content=f"контент {ref}",
        model_version="text-embedding-bge-m3",
        source_ref=ref,
    )


def _connect_to(fake: _FakeConn):
    """connect-двойник, запоминающий DSN каждого вызова (каналы ruling W1)."""

    def connect(dsn: str, **kwargs: object) -> _FakeConn:
        fake.dsn = dsn
        return fake

    return connect


@pytest.fixture()
def fake_conn(monkeypatch: pytest.MonkeyPatch) -> _FakeConn:
    """Соединение-двойник: psycopg.connect → fake (мок курсора, без БД).

    Обе ноги поиска получают одинаковый список строк — документ, найденный
    обеими ногами на том же ранге, получает score = α/(K+rank) + (1−α)/(K+rank).
    """
    legs_rows = [
        _row(0),
        _row(1, table="customers", kind="glossary"),
        _row(2, table=None, kind="few_shot"),
    ]
    conn = _FakeConn(rows_by_marker={_DENSE_MARKER: legs_rows, _FTS_MARKER: legs_rows})
    monkeypatch.setattr(pgvector_module.psycopg, "connect", _connect_to(conn))
    return conn


def _executed_legs_of(fake_conn: _FakeConn) -> list[tuple[str, object]]:
    return [item for item in fake_conn.executed if "FROM agent_knowledge" in item[0]]


def test_search_filters_by_rights_join_in_sql_of_both_legs(fake_conn: _FakeConn) -> None:
    store = PgVectorStore(_DSN)
    store.search(_QUERY, _VEC, ctx=_CTX, top_k=5)
    legs = _executed_legs_of(fake_conn)
    assert len(legs) == 2, "гибридный поиск — две ноги на одном соединении"
    for sql, params in legs:
        # Фильтр прав — джойн с настройками в самом SQL (deny-by-default), а не
        # пост-фильтрация выдачи (ADR-005/ADR-003 §4; NFR-4: ДО слияния)
        assert "agent_user_roles" in sql and "agent_permissions" in sql
        assert "unnest(" in sql  # инвариант по всем таблицам (ревью C1; FTS — k.квалификация)
        assert "= '{}'" in sql  # общие документы проходят всегда
        assert _CTX.user_id not in sql  # user_id — bind-параметр, не литерал SQL
        # FTS-нога передаёт текст запроса дважды (гейт + fallback) — user сдвинут
        user_index = 2 if _FTS_MARKER in sql else 1
        assert params[user_index] == _CTX.user_id
    assert any(_DENSE_MARKER in sql for sql, _ in legs), "dense-нога: cosine"
    assert any(_FTS_MARKER in sql for sql, _ in legs), "FTS-нога: identity-gated to_tsquery"


def test_search_ranks_by_weighted_rrf(fake_conn: _FakeConn) -> None:
    # Один документ найден обеими ногами на ранге r → score = α/(K+r) + (1−α)/(K+r)
    store = PgVectorStore(_DSN)
    docs = store.search(_QUERY, _VEC, ctx=_CTX, top_k=3)
    assert len(docs) == 3
    expected_top = RRF_ALPHA_DENSE / (RRF_K + 1) + (1 - RRF_ALPHA_DENSE) / (RRF_K + 1)
    assert docs[0].score == pytest.approx(expected_top)
    assert docs[1].score == pytest.approx(
        RRF_ALPHA_DENSE / (RRF_K + 2) + (1 - RRF_ALPHA_DENSE) / (RRF_K + 2)
    )
    assert [d.source_ref for d in docs] == [
        "ddl:orders:0",
        "ddl:customers:1",
        "ddl:None:2",
    ]


def test_search_top_k_slices_after_merge(monkeypatch: pytest.MonkeyPatch) -> None:
    # Ранги RRF считаются по глубине ноги (MAX_LEG_DEPTH), срез top_k — после
    # слияния (ruling N3): короткие ноги сломали бы ранжирование
    conn = _FakeConn(
        rows_by_marker={
            _DENSE_MARKER: [_row(i) for i in range(6)],
            _FTS_MARKER: [_row(i) for i in range(6)],
        }
    )
    monkeypatch.setattr(pgvector_module.psycopg, "connect", _connect_to(conn))
    store = PgVectorStore(_DSN)
    docs = store.search(_QUERY, _VEC, ctx=_CTX, top_k=2)
    assert [d.source_ref for d in docs] == ["ddl:orders:0", "ddl:orders:1"]
    # Кап глубины — на ОБОИХ ногах (m15: регресс замены шаблона одной ноги не поймать)
    for marker in (_DENSE_MARKER, _FTS_MARKER):
        leg_sql = next(sql for sql, _ in conn.executed if marker in sql)
        assert f"LIMIT {MAX_LEG_DEPTH}" in leg_sql


def test_rrf_merge_dense_rank_one_beats_fts_only_rank_one() -> None:
    # Якорь BEIR из D-026 доп. 1(1): при α=0.9 документ dense-ранга-1 бьёт
    # FTS-only-ранг-1 (невзвешенный RRF дал бы им одинаковый 1/61)
    dense = [_doc("dense-a"), _doc("dense-b")]
    fts = [_doc("fts-only")]
    merged = _rrf_merge(dense, fts, alpha_dense=RRF_ALPHA_DENSE)
    assert [d.source_ref for d in merged] == ["dense-a", "dense-b", "fts-only"]
    assert merged[0].score == pytest.approx(RRF_ALPHA_DENSE / (RRF_K + 1))
    assert merged[2].score == pytest.approx((1 - RRF_ALPHA_DENSE) / (RRF_K + 1))


def test_rrf_merge_both_legs_doc_wins_over_dense_rank_one() -> None:
    # Документ, найденный обеими ногами (dense ранг 2 + FTS ранг 1), обгоняет
    # dense-only-ранг-1: сумма вкладов перевешивает одиночный ранг слабой ноги
    merged = _rrf_merge([_doc("dense-a"), _doc("b")], [_doc("b")], alpha_dense=RRF_ALPHA_DENSE)
    scores = {d.source_ref: d.score for d in merged}
    assert scores["b"] == pytest.approx(
        RRF_ALPHA_DENSE / (RRF_K + 2) + (1 - RRF_ALPHA_DENSE) / (RRF_K + 1)
    )
    assert merged[0].source_ref == "b"
    assert merged[1].source_ref == "dense-a"


def test_rrf_merge_tie_break_is_deterministic() -> None:
    # Точная ничья возможна при α=0.5 (симметричный обмен рангами): порядок
    # определяется source_ref, не порядком ног
    first = _rrf_merge([_doc("x"), _doc("y")], [_doc("y"), _doc("x")], alpha_dense=0.5)
    second = _rrf_merge([_doc("y"), _doc("x")], [_doc("x"), _doc("y")], alpha_dense=0.5)
    assert [d.source_ref for d in first] == [d.source_ref for d in second]
    assert first[0].score == pytest.approx(first[1].score)


def test_rrf_alpha_dense_validated() -> None:
    with pytest.raises(ValueError, match="rrf_alpha_dense"):
        PgVectorStore(_DSN, rrf_alpha_dense=1.5)


def test_fts_leg_builds_or_tsquery(fake_conn: _FakeConn) -> None:
    """FTS-нога собирает tsquery как OR по лексемам запроса, не plainto-AND.

    Регресс на возврат к plainto_tsquery: он требует ВСЕ слова вопроса в
    документе («Что такое unit_price?» → 'так' & 'e' & 'custom' & 'order') и на
    живом корпусе даёт 0 строк для 10 из 14 вопросов бенча (отчёт
    docs/retrieval-fusion-investigation.md, §3). Проверяется и форма запроса:
    лексемы через ' | ' из того же to_tsvector, что и content_tsv.
    """
    store = PgVectorStore(_DSN)
    store.search(_QUERY, _VEC, ctx=_CTX, top_k=5)
    fts_sql, fts_params = next(
        (sql, params) for sql, params in fake_conn.executed if _FTS_MARKER in sql
    )
    # Гейт по идентификатору: OR латинских лексем в ОБЯЗАТЕЛЬНОЙ части, OR всех
    # лексем — в ранжирующей; чисто русский вопрос падает в plainto-AND (fallback
    # COALESCE). Удаление гейта (OR для всех) ломает '&' и FILTER-условие; лексема
    # идентификатора начинается с латинской буквы — числовой токен («2024») гейт
    # не включает (иначе «выручка за 2024» уходила бы в OR-ветку).
    assert "FILTER (WHERE lexeme ~ '^[a-z][a-z0-9-]*$')" in fts_sql
    assert "' | '" in fts_sql and ") & (" in fts_sql
    assert "COALESCE(" in fts_sql
    assert "plainto_tsquery('russian', %s))" in fts_sql  # только fallback
    assert fts_params[0] == fts_params[1] == _QUERY


def test_rescue_keeps_anchor_positions() -> None:
    """Квота не трогает позиции 1–6: hit@5 канонного замера не может упасть."""
    merged = [_doc(f"dense:{i}") for i in range(10)]
    fts = [_doc("fts-only-a", table="campaigns"), _doc("fts-only-b", table="campaigns")]
    final = _apply_rescue_quota(merged, dense_docs=merged[:8], fts_docs=fts, top_k=8)
    assert [d.source_ref for d in final[:RRF_QUOTA_ANCHOR]] == [
        f"dense:{i}" for i in range(RRF_QUOTA_ANCHOR)
    ]
    assert len(final) == 8


def test_rescue_skips_dense_docs_and_duplicates() -> None:
    """Резерв — только FTS-only документы; документ из якоря не дублируется."""
    merged = [_doc(f"dense:{i}") for i in range(8)]
    fts = [merged[7], _doc("fts-only", table="customers")]
    final = _apply_rescue_quota(merged, dense_docs=merged, fts_docs=fts, top_k=8)
    refs = [d.source_ref for d in final]
    assert refs.count("fts-only") == 1
    assert len(refs) == len(set(refs)) == 8


def test_rescue_never_takes_noise() -> None:
    """Шум — измерительная инфраструктура: rescue-слот отдаётся только знанию."""
    merged = [_doc(f"dense:{i}") for i in range(8)]
    fts = [
        _doc("noise:0001", table="orders", kind="noise"),
        _doc("ddl:orders", table="orders"),
    ]
    final = _apply_rescue_quota(merged, dense_docs=merged, fts_docs=fts, top_k=8)
    refs = [d.source_ref for d in final]
    assert "noise:0001" not in refs
    assert refs[RRF_QUOTA_ANCHOR] == "ddl:orders"


def test_rescue_keeps_document_fts_ranks_higher() -> None:
    """Квота не вытесняет документ, который FTS-нога ценит выше кандидата.

    Регресс S99103 F25: на «Как связаны orders и order_items?» rescue-документ
    ddl:order_items (FTS rank 2) вставлялся в начало хвоста, а последним
    выталкивался rel:e_orders_items (найдена обеими ногами, FTS rank 1) —
    plan_joins получал одного кандидата-таблицу и отвечал clarify вместо
    плана. На до-фиксовом коде карточки в выдаче нет.
    """
    rel = _doc("rel:e_orders_items", table="orders", kind="relationship")
    noise = _doc("noise:tail", table="orders", kind="noise")
    merged = [_doc(f"dense:{i}") for i in range(6)] + [noise, rel]
    fts = [rel, _doc("ddl:order_items", table="order_items"), noise]
    final = _apply_rescue_quota(merged, dense_docs=[*merged[:6], noise, rel], fts_docs=fts, top_k=8)
    refs = [d.source_ref for d in final]
    assert "rel:e_orders_items" in refs
    assert refs[-1] == "rel:e_orders_items"
    assert refs[RRF_QUOTA_ANCHOR] == "ddl:order_items"  # замена слабого по FTS хвоста


def test_rescue_declined_when_all_tail_is_fts_stronger() -> None:
    """Нет места, где кандидат сильнее по FTS, — квота не срабатывает вовсе."""
    merged = [_doc(f"dense:{i}") for i in range(6)] + [
        _doc("rel:a", table="orders", kind="relationship"),
        _doc("rel:b", table="campaigns", kind="relationship"),
    ]
    fts = [merged[6], merged[7], _doc("ddl:orders", table="orders")]
    final = _apply_rescue_quota(merged, dense_docs=merged, fts_docs=fts, top_k=8)
    assert [d.source_ref for d in final] == [d.source_ref for d in merged]


def test_rescue_protects_fts_only_victim_with_better_rank() -> None:
    """FTS-only жертва защищена так же, как документ обеих ног (ревью Important-1).

    Кандидат — следующий FTS-only документ, его ранг всегда хуже ранга уже
    лежащего в хвосте FTS-документа; без сравнения рангов квота заменила бы
    лучший FTS-документ худшим (сценарий достижим при top_k > MAX_LEG_DEPTH).
    """
    merged = [_doc(f"dense:{i}") for i in range(6)] + [
        _doc("fts:1", table="campaigns"),
        _doc("fts:2", table="campaigns"),
    ]
    fts = [merged[6], merged[7], _doc("fts:3", table="customers")]
    final = _apply_rescue_quota(merged, dense_docs=merged[:6], fts_docs=fts, top_k=8)
    assert [d.source_ref for d in final] == [d.source_ref for d in merged[:8]]


def test_rescue_replaces_noise_found_by_both_legs() -> None:
    """Шум обеих ног с высоким FTS-рангом всё равно уступает слот знанию.

    Иначе слот сгорает впустую: кандидат слабее по FTS, сравнение рангов
    отклоняет замену, хотя вытесняется дистрактор, а не знание.
    """
    noise = _doc("noise:tail", table="orders", kind="noise")
    rel = _doc("rel:a", table="orders", kind="relationship")
    merged = [_doc(f"dense:{i}") for i in range(6)] + [noise, rel]
    fts = [noise, rel, _doc("ddl:orders", table="orders")]
    final = _apply_rescue_quota(merged, dense_docs=[*merged[:6], noise, rel], fts_docs=fts, top_k=8)
    refs = [d.source_ref for d in final]
    assert "noise:tail" not in refs
    assert refs[RRF_QUOTA_ANCHOR] == "ddl:orders"
    assert refs[-1] == "rel:a"


def test_rescue_does_not_extend_short_output() -> None:
    """merged короче top_k — квота не удлиняет выдачу за счёт FTS-ноги."""
    merged = [_doc("dense:0"), _doc("dense:1"), _doc("fts-only", table="campaigns")]
    fts = [merged[2]]
    final = _apply_rescue_quota(merged, dense_docs=merged[:2], fts_docs=fts, top_k=8)
    assert [d.source_ref for d in final] == [d.source_ref for d in merged]


def test_rescue_empty_fts_only_degrades_to_plain_rrf() -> None:
    """Нет FTS-only кандидатов — выдача равна RRF top_k (деградация без квоты)."""
    merged = [_doc(f"dense:{i}") for i in range(10)]
    final = _apply_rescue_quota(merged, dense_docs=merged, fts_docs=[], top_k=8)
    assert [d.source_ref for d in final] == [f"dense:{i}" for i in range(8)]


def test_rescue_anchor_capped_by_top_k() -> None:
    """top_k ≤ якоря — rescue-слотов нет, выдача равна RRF top_k."""
    merged = [_doc(f"dense:{i}") for i in range(10)]
    fts = [_doc("fts-only", table="campaigns")]
    final = _apply_rescue_quota(merged, dense_docs=[], fts_docs=fts, top_k=5)
    assert [d.source_ref for d in final] == [f"dense:{i}" for i in range(5)]


def test_rescue_is_gated_by_identifier_query(monkeypatch: pytest.MonkeyPatch) -> None:
    """Rescue включается только для вопроса с идентификатором.

    На чисто русском вопросе FTS-нога — fallback plainto-AND (прежний контекст
    dense-ведомого контура, ответы CLI ДЗ-04 не меняются); для запроса с
    латинским токеном квота промотирует FTS-only документ в хвост top_k.
    """
    dense_rows = [_row(i, ref=f"ddl:orders:{i}") for i in range(8)]
    fts_rows = [_row(9, table="campaigns", ref="ddl:campaigns:9")]  # FTS-only

    def _search(query: str) -> list[str]:
        conn = _FakeConn(rows_by_marker={_DENSE_MARKER: dense_rows, _FTS_MARKER: fts_rows})
        monkeypatch.setattr(pgvector_module.psycopg, "connect", _connect_to(conn))
        store = PgVectorStore(_DSN)
        return [d.source_ref for d in store.search(query, _VEC, ctx=_CTX, top_k=8)]

    assert "ddl:campaigns:9" not in _search("выручка по заказам")
    assert "ddl:campaigns:9" in _search("unit_price")


def test_rescue_disabled_in_dense_only_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """α=1.0 — измерительный dense-only: квота не подмешивает FTS-only документ.

    Иначе bench_retrieval (α=1.0) получал бы завышенный dense-базлайн за счёт
    rescue: вес слабой ноги 0, а её документ всё равно попадал бы в top-8.
    """
    dense_rows = [_row(i, ref=f"ddl:orders:{i}") for i in range(8)]
    fts_rows = [_row(9, table="campaigns", ref="ddl:campaigns:9")]  # FTS-only
    conn = _FakeConn(rows_by_marker={_DENSE_MARKER: dense_rows, _FTS_MARKER: fts_rows})
    monkeypatch.setattr(pgvector_module.psycopg, "connect", _connect_to(conn))
    store = PgVectorStore(_DSN, rrf_alpha_dense=DENSE_ONLY_ALPHA)
    refs = [d.source_ref for d in store.search("unit_price", _VEC, ctx=_CTX, top_k=8)]
    assert "ddl:campaigns:9" not in refs


def test_rescue_only_from_fts_leg() -> None:
    """Резерв не добирается из хвоста merged — только из FTS-ноги (ACL уже в SQL)."""
    merged = [_doc(f"dense:{i}") for i in range(6)]
    final = _apply_rescue_quota(merged, dense_docs=merged, fts_docs=[], top_k=8)
    assert len(final) == 6


def test_search_uses_search_dsn_channel(fake_conn: _FakeConn) -> None:
    # ruling W1: поиск — под ролью agent_planner (search_dsn), не под сервисной
    store = PgVectorStore(_DSN, write_dsn=_WRITE_DSN)
    store.search(_QUERY, _VEC, ctx=_CTX, top_k=5)
    assert fake_conn.dsn == _DSN


def test_upsert_uses_write_dsn_channel(fake_conn: _FakeConn) -> None:
    # ruling W1: запись — только офлайн-индексация под сервисным DSN
    store = PgVectorStore(_DSN, write_dsn=_WRITE_DSN)
    doc = KnowledgeDocument(
        doc_kind=DocKind.DDL,
        table_name="orders",
        referenced_tables=["orders"],
        content="[таблица: orders] DDL",
        model_version="text-embedding-bge-m3",
        source_ref="ddl:orders",
    )
    store.upsert([doc], [_VEC])
    assert fake_conn.dsn == _WRITE_DSN


def test_search_sets_canonical_statement_timeout(fake_conn: _FakeConn) -> None:
    store = PgVectorStore(_DSN)
    store.search(_QUERY, _VEC, ctx=_CTX, top_k=5)
    assert any("statement_timeout" in sql for sql, _ in fake_conn.executed)


def test_document_anchor_must_be_declared() -> None:
    # Defense-in-depth (ревью-2): якорь без объявления -> '{}' сделал бы документ публичным
    with pytest.raises(ValueError, match="не объявлена в referenced_tables"):
        KnowledgeDocument(
            doc_kind=DocKind.DDL,
            table_name="orders",
            content="x",
            model_version="m",
            source_ref="s",
        )
    common = KnowledgeDocument(
        doc_kind=DocKind.GLOSSARY, content="x", model_version="m", source_ref="s"
    )
    assert common.table_name is None and common.referenced_tables == []  # общий документ валиден


def test_noise_doc_kind_exists() -> None:
    # S26: дистрактор — аддитивное значение enum (D-026; ruling N2 —
    # referenced_tables по упоминаниям, guard универсален)
    noise = KnowledgeDocument(
        doc_kind=DocKind.NOISE,
        referenced_tables=["orders"],
        content="[шум: orders] дистрактор",
        model_version="m",
        source_ref="noise:0001",
    )
    assert noise.table_name is None and noise.referenced_tables == ["orders"]


def test_search_wrong_dim_rejected() -> None:
    store = PgVectorStore(_DSN)
    with pytest.raises(ValueError, match="переиндексация"):
        store.search(_QUERY, [0.1] * 768, ctx=_CTX, top_k=5)  # чужой эмбеддер


def test_search_top_k_must_be_positive() -> None:
    store = PgVectorStore(_DSN)
    with pytest.raises(ValueError, match="top_k"):
        store.search(_QUERY, _VEC, ctx=_CTX, top_k=0)


def test_search_empty_query_rejected() -> None:
    # FTS-ноге нужен текст запроса — пустой запрос нарушает контракт стыка
    store = PgVectorStore(_DSN)
    with pytest.raises(ValueError, match="query пуст"):
        store.search("   ", _VEC, ctx=_CTX, top_k=5)


def test_storage_failure_wraps_into_vector_store_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Порт типизирован (прецедент SQLExecutionError): сырой psycopg.Error не
    # протекает в вызывающий слой (ревью S06 Important-3)
    class FailingConn:
        def __enter__(self):
            return self

        def __exit__(self, *args: object) -> bool:
            return False

        def execute(self, *args: object, **kwargs: object) -> None:
            raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(pgvector_module.psycopg, "connect", lambda dsn, **kw: FailingConn())
    store = PgVectorStore(_DSN)
    with pytest.raises(VectorStoreError, match="векторная память недоступна"):
        store.search(_QUERY, _VEC, ctx=_CTX, top_k=5)


def test_upsert_requires_write_dsn() -> None:
    store = PgVectorStore(_DSN)
    doc = KnowledgeDocument(doc_kind=DocKind.DDL, content="x", model_version="m", source_ref="s")
    with pytest.raises(RuntimeError, match="write_dsn"):
        store.upsert([doc], [_VEC])


def test_upsert_sql_is_idempotent_by_source_ref(fake_conn: _FakeConn) -> None:
    store = PgVectorStore(_DSN, write_dsn=_WRITE_DSN)
    doc = KnowledgeDocument(
        doc_kind=DocKind.FEW_SHOT,
        table_name="orders",
        referenced_tables=["orders", "customers"],  # кросс-табличный пример
        content="[few-shot: orders] вопрос → SQL",
        model_version="text-embedding-bge-m3",
        source_ref="few_shot:orders:1",
    )
    assert store.upsert([doc], [_VEC]) == 1
    sql, params = next(item for item in fake_conn.executed if "ON CONFLICT" in item[0])
    assert "ON CONFLICT (source_ref) DO UPDATE" in sql  # повторная индексация — update
    assert params[0] == (
        "few_shot",
        "orders",
        ["orders", "customers"],
        doc.content,
        _to_pgvector(_VEC),
        "text-embedding-bge-m3",
        "few_shot:orders:1",
    )


def test_upsert_normalizes_content_before_write(fake_conn: _FakeConn) -> None:
    # Нормализация ДО записи (D-026 доп. 1(2)): generated-колонка content_tsv
    # берёт content как есть — акут U+0301/ё→е снимает хелпер, не конфиг SQL
    store = PgVectorStore(_DSN, write_dsn=_WRITE_DSN)
    doc = KnowledgeDocument(
        doc_kind=DocKind.GLOSSARY,
        content="[термин: объём] Кана́рские ёлки",
        model_version="m",
        source_ref="glossary:тест",
    )
    store.upsert([doc], [_VEC])
    _, params = next(item for item in fake_conn.executed if "ON CONFLICT" in item[0])
    assert params[0][3] == "[термин: объем] Канарские елки"


def test_upsert_deletes_stale_refs_of_reindexed_namespaces(fake_conn: _FakeConn) -> None:
    # BL-009 M3 (ruling N1): устаревшие source_ref удаляются ТОЙ ЖЕ транзакцией;
    # скоуп — неймспейсы (префикс до ':') переданной коллекции: живой корпус и
    # сиды тестов в одной таблице не затирают друг друга
    store = PgVectorStore(_DSN, write_dsn=_WRITE_DSN)
    docs = [
        KnowledgeDocument(
            doc_kind=DocKind.DDL,
            content="x",
            model_version="m",
            source_ref="ddl:orders",
        ),
        KnowledgeDocument(
            doc_kind=DocKind.NOISE,
            referenced_tables=["orders"],
            content="y",
            model_version="m",
            source_ref="noise:0001",
        ),
    ]
    store.upsert(docs, [_VEC, _VEC])
    delete_sql, delete_params = fake_conn.executed[-1]
    assert "DELETE FROM agent_knowledge" in delete_sql
    assert "split_part(source_ref, ':', 1)" in delete_sql
    assert delete_params == (["ddl", "noise"], ["ddl:orders", "noise:0001"])


def test_upsert_ref_without_namespace_rejected() -> None:
    # m13/new-m5 ревью S26: source_ref без неймспейса (нет ':' или пустой префикс)
    # сделал бы DELETE-скоуп replace-семантики непредсказуемым — fail-fast до соединения
    store = PgVectorStore(_DSN, write_dsn=_WRITE_DSN)
    bad = KnowledgeDocument(doc_kind=DocKind.DDL, content="x", model_version="m", source_ref=":x")
    with pytest.raises(ValueError, match="неймспейс"):
        store.upsert([bad], [_VEC])


def test_upsert_empty_batch_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    # Replace-семантика: пустой вызов = «стери неймспейсы» — footgun, fail-fast
    connected: list[str] = []
    monkeypatch.setattr(pgvector_module.psycopg, "connect", lambda dsn, **kw: connected.append(dsn))
    store = PgVectorStore(_DSN, write_dsn=_WRITE_DSN)
    with pytest.raises(ValueError, match="replace-семантике"):
        store.upsert([], [])
    assert connected == []  # соединение не открывается


def test_upsert_length_mismatch_rejected() -> None:
    store = PgVectorStore(_DSN, write_dsn=_WRITE_DSN)
    doc = KnowledgeDocument(doc_kind=DocKind.DDL, content="x", model_version="m", source_ref="s")
    with pytest.raises(ValueError, match="параллельные списки"):
        store.upsert([doc], [])


def test_upsert_wrong_dim_rejected() -> None:
    store = PgVectorStore(_DSN, write_dsn=_WRITE_DSN)
    doc = KnowledgeDocument(doc_kind=DocKind.DDL, content="x", model_version="m", source_ref="s")
    with pytest.raises(ValueError, match="переиндексация"):
        store.upsert([doc], [[0.1] * 768])


def test_search_normalizes_query_text_for_fts_leg(monkeypatch: pytest.MonkeyPatch) -> None:
    # I4b ревью S26: normalize_text(query) на FTS-ноге обязателен (D-026 доп. 1(2) —
    # акут U+0301 режет термы to_tsvector пополам); регресс на удаление вызова
    conn = _FakeConn(rows_by_marker={_DENSE_MARKER: [_row(0)], _FTS_MARKER: [_row(0)]})
    monkeypatch.setattr(pgvector_module.psycopg, "connect", _connect_to(conn))
    store = PgVectorStore(_DSN)
    store.search("Объём вы́ручки", _VEC, ctx=_CTX, top_k=5)
    fts_sql, fts_params = next(item for item in conn.executed if _FTS_MARKER in item[0])
    assert "to_tsquery('russian'" in fts_sql
    # акут снят, ё→е; регистр не тронут — на обоих параметрах (гейт + fallback)
    assert fts_params[0] == fts_params[1] == "Объем выручки"


def test_search_filters_by_model_version_when_expected(monkeypatch: pytest.MonkeyPatch) -> None:
    # BL-009 M3: смена эмбеддера — строки чужого векторного пространства не
    # смешиваются с текущим (фильтр model_version в SQL обеих ног)
    conn = _FakeConn(
        rows_by_marker={
            _DENSE_MARKER: [_row(0)],
            _FTS_MARKER: [_row(0)],
        }
    )
    monkeypatch.setattr(pgvector_module.psycopg, "connect", _connect_to(conn))
    store = PgVectorStore(_DSN, expected_model_version="text-embedding-bge-m3")
    store.search(_QUERY, _VEC, ctx=_CTX, top_k=5)
    for sql, params in _executed_legs_of(conn):
        assert "model_version = %s" in sql
        model_index = 3 if _FTS_MARKER in sql else 2
        assert params[model_index] == "text-embedding-bge-m3"


def test_search_without_expected_model_version_has_no_filter(fake_conn: _FakeConn) -> None:
    # Дефолт (None) — фильтра нет: синтетические корпуса тестов видимы
    store = PgVectorStore(_DSN)
    store.search(_QUERY, _VEC, ctx=_CTX, top_k=5)
    for sql, params in _executed_legs_of(fake_conn):
        assert "model_version = %s" not in sql
        user_index = 2 if _FTS_MARKER in sql else 1
        assert params[user_index] == _CTX.user_id


# --- S99104: kind-фильтр в обеих ногах + детерминированный get_by_kind ---
def test_search_kind_filter_applied_to_both_legs_before_merge(fake_conn: _FakeConn) -> None:
    # Ролевые запросы (S99104): вид — в SQL ОБЕИХ ног до RRF; иначе чужие виды
    # получат ранги и сдвинут порядок роли. Значения — .value, bind-параметром.
    store = PgVectorStore(_DSN)
    store.search(
        _QUERY,
        _VEC,
        ctx=_CTX,
        top_k=5,
        doc_kinds=[DocKind.GLOSSARY, DocKind.RELATIONSHIP],
    )
    legs = _executed_legs_of(fake_conn)
    assert len(legs) == 2
    expected_kinds = ["glossary", "relationship"]
    dense_sql, dense_params = next(item for item in legs if _DENSE_MARKER in item[0])
    fts_sql, fts_params = next(item for item in legs if _FTS_MARKER in item[0])
    assert "doc_kind = ANY(%s)" in dense_sql
    assert dense_params == [_to_pgvector(_VEC), _CTX.user_id, expected_kinds, _to_pgvector(_VEC)]
    assert "k.doc_kind = ANY(%s)" in fts_sql
    assert fts_params == [_QUERY, _QUERY, _CTX.user_id, expected_kinds]


def test_search_without_kind_filter_has_no_kind_sql(fake_conn: _FakeConn) -> None:
    # None = текущее поведение (глобальный поиск plan_joins/bench)
    store = PgVectorStore(_DSN)
    store.search(_QUERY, _VEC, ctx=_CTX, top_k=5)
    for sql, _params in _executed_legs_of(fake_conn):
        assert "doc_kind = ANY(%s)" not in sql


def test_search_empty_doc_kinds_rejected(fake_conn: _FakeConn) -> None:
    # Fail-closed (ruling ARCH-GATE): пустой фильтр не должен молча вернуть весь корпус
    store = PgVectorStore(_DSN)
    with pytest.raises(ValueError, match="doc_kinds пуст"):
        store.search(_QUERY, _VEC, ctx=_CTX, top_k=5, doc_kinds=[])
    assert _executed_legs_of(fake_conn) == []  # до БД не дошли


def test_search_rejects_non_doc_kind_filter(fake_conn: _FakeConn) -> None:
    store = PgVectorStore(_DSN)
    with pytest.raises(ValueError, match="DocKind"):
        store.search(_QUERY, _VEC, ctx=_CTX, top_k=5, doc_kinds=["glossary"])


def _kind_row(i: int = 0, table: str = "orders", ref: str = "ddl:orders") -> dict:
    row = _row(i, table=table, kind="ddl", ref=ref)
    row.pop("leg_score")  # kind-fetch не ранжирование — score нет
    return row


def test_get_by_kind_applies_acl_and_model_filter_in_sql(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Kind-fetch DDL (S99104): ACL и model_version — в SQL (общие фрагменты с
    # search), порядок детерминирован; иначе `ddl:<table>` без прав = обход NFR-4
    conn = _FakeConn(rows=[_kind_row()])
    monkeypatch.setattr(pgvector_module.psycopg, "connect", _connect_to(conn))
    store = PgVectorStore(_DSN, expected_model_version="text-embedding-bge-m3")
    docs = store.get_by_kind(DocKind.DDL, ctx=_CTX)
    assert [d.source_ref for d in docs] == ["ddl:orders"]
    assert docs[0].score is None  # не ранжирование
    sql, params = next(item for item in conn.executed if "FROM agent_knowledge" in item[0])
    assert "doc_kind = %s" in sql
    assert "referenced_tables" in sql  # ACL — в SQL, не пост-фильтр
    assert "model_version = %s" in sql
    assert "ORDER BY source_ref" in sql
    assert params == ["ddl", _CTX.user_id, "text-embedding-bge-m3"]
    assert conn.dsn == _DSN  # канал agent_planner


def test_get_by_kind_without_expected_model_version_has_no_model_filter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _FakeConn(rows=[_kind_row()])
    monkeypatch.setattr(pgvector_module.psycopg, "connect", _connect_to(conn))
    store = PgVectorStore(_DSN)  # синтетический корпус тестов
    store.get_by_kind(DocKind.DDL, ctx=_CTX)
    sql, params = next(item for item in conn.executed if "FROM agent_knowledge" in item[0])
    assert "model_version = %s" not in sql
    assert params == ["ddl", _CTX.user_id]


def test_get_by_kind_rejects_non_doc_kind() -> None:
    store = PgVectorStore(_DSN)
    with pytest.raises(ValueError, match="doc_kind должен быть DocKind"):
        store.get_by_kind("ddl", ctx=_CTX)  # type: ignore[arg-type]


def test_get_by_kind_storage_failure_wraps(monkeypatch: pytest.MonkeyPatch) -> None:
    class FailingConn:
        def __enter__(self):
            return self

        def __exit__(self, *args: object) -> bool:
            return False

        def execute(self, *args: object, **kwargs: object) -> None:
            raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(pgvector_module.psycopg, "connect", lambda dsn, **kw: FailingConn())
    store = PgVectorStore(_DSN)
    with pytest.raises(VectorStoreError, match="векторная память недоступна"):
        store.get_by_kind(DocKind.DDL, ctx=_CTX)
