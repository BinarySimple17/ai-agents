"""Юнит-тесты PgVectorStore на моках курсора (S06 Task 5, S26 Task 3; S00 правило 7 — без БД).

Проверяется форма SQL поиска: фильтр прав — джойн с настройками в самом запросе
ВСЕХ ног (dense, FTS, лексика по глоссарию — S61) ДО слияния (ADR-005
deny-by-default, NFR-4; Ловушки-2 S26), инвариант по всем referenced_tables
(ревью S06 Critical-1), user_id — bind-параметром (данные, не литералы SQL);
контракты размерности (EMBEDDING_DIM), replace-
семантика upsert (ruling N1 S26: upsert + удаление устаревших неймспейсов одной
транзакцией), нормализация контента при записи (D-026 доп. 1(2)), фильтр
model_version (BL-009 M3), типизированная ошибка хранилища и разделение
DSN-каналов (search → planner, upsert → write; ruling W1). Формула взвешенного
RRF — на чистой функции _rrf_merge (α=0.5: обе ноги влияют на порядок,
FTS-ранг-1 входит в top-8 без rescue-квоты). Поведение фильтра на живых
данных — integration test_vector_memory.py / test_hybrid_memory.py.
"""

import psycopg
import pytest

import text_to_sql_agent.infrastructure.memory.pgvector_store as pgvector_module
from text_to_sql_agent.application.ports.vector_store import (
    DENSE_ONLY_ALPHA,
    EMBEDDING_DIM,
    DocKind,
    KnowledgeDocument,
    VectorStoreError,
)
from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.infrastructure.memory.pgvector_store import (
    MAX_LEG_DEPTH,
    RRF_ALPHA_DENSE,
    RRF_K,
    PgVectorStore,
    _rrf_merge,
    _to_pgvector,
)

_DSN = "postgresql://agent_planner:pw@127.0.0.1:5432/agent"
_WRITE_DSN = "postgresql://postgres:pw@127.0.0.1:5432/agent"
_VEC = [0.01] * EMBEDDING_DIM
_QUERY = "выручка по заказам"
_CTX = RunContext(trace_id="t-1", user_id="u_analyst")

# Маркеры SQL ног на двойнике соединения: dense-нога содержит оператор cosine,
# FTS-нога — OR-сборку tsquery из лексем запроса с plainto-fallback (отчёт
# retrieval-fusion §3), лексическая — фильтр doc_kind глоссария (S61)
_DENSE_MARKER = "embedding <=>"
_FTS_MARKER = "to_tsquery('russian'"
_LEXICAL_MARKER = "doc_kind = %s"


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


def test_search_filters_by_rights_join_in_sql_of_all_legs(fake_conn: _FakeConn) -> None:
    store = PgVectorStore(_DSN)
    store.search(_QUERY, _VEC, ctx=_CTX, top_k=5)
    legs = _executed_legs_of(fake_conn)
    assert len(legs) == 3, "поиск — три ноги (dense+FTS+лексика) на одном соединении"
    for sql, params in legs:
        # Фильтр прав — джойн с настройками в самом SQL (deny-by-default), а не
        # пост-фильтрация выдачи (ADR-005/ADR-003 §4; NFR-4: ДО слияния)
        assert "agent_user_roles" in sql and "agent_permissions" in sql
        assert "unnest(" in sql  # инвариант по всем таблицам (ревью C1; FTS — k.квалификация)
        assert "= '{}'" in sql  # общие документы проходят всегда
        assert _CTX.user_id not in sql  # user_id — bind-параметр, не литерал SQL
        # FTS-нога передаёт текст запроса дважды (гейт + fallback), лексическая —
        # константу-score и doc_kind — user сдвинут в обеих
        user_index = 2 if (_FTS_MARKER in sql or _LEXICAL_MARKER in sql) else 1
        assert params[user_index] == _CTX.user_id
    assert any(_DENSE_MARKER in sql for sql, _ in legs), "dense-нога: cosine"
    assert any(_FTS_MARKER in sql for sql, _ in legs), "FTS-нога: identity-gated to_tsquery"
    assert any(_LEXICAL_MARKER in sql for sql, _ in legs), "лексика: только глоссарий"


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


def test_rrf_merge_weight_shifts_with_alpha() -> None:
    # Вес решает, кто выше: при α=0.9 dense-ранг-1 бьёт FTS-only-ранг-1, при
    # α=0.5 у них равный score (ничья разрешается source_ref). Канонное 0.5
    # выбрано замером — FTS-нога должна влиять, но не диктовать порядок.
    dense = [_doc("dense-a"), _doc("dense-b")]
    fts = [_doc("fts-only")]
    dense_heavy = _rrf_merge(dense, fts, alpha_dense=0.9)
    assert [d.source_ref for d in dense_heavy] == ["dense-a", "dense-b", "fts-only"]
    balanced = _rrf_merge(dense, fts, alpha_dense=0.5)
    scores = {d.source_ref: d.score for d in balanced}
    assert scores["dense-a"] == pytest.approx(scores["fts-only"])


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


def test_fts_only_top_rank_enters_top_k_without_quota() -> None:
    """При канонном α=0.5 сильный FTS-only документ входит в top-8 сам.

    Это замена rescue-квоты: при α=0.9 FTS-only-ранг-1 не мог обойти dense-ранг-8
    (0.1/61 < 0.9/68) ни при каком k; при α=0.5 веса ног равны, и документ,
    который FTS-нога поставила первой, обходит хвост dense.
    """
    dense = [_doc(f"dense:{i}") for i in range(1, 9)]
    fts = [_doc("ddl:orders")]
    merged = _rrf_merge(dense, fts, alpha_dense=RRF_ALPHA_DENSE)
    assert "ddl:orders" in [doc.source_ref for doc in merged[:8]]


def test_both_legs_document_gets_boost() -> None:
    """Документ обеих ног получает вес обеих: dense-ранг-8 + FTS-ранг-1 бьёт dense-ранг-1."""
    dense = [_doc(f"dense:{i}") for i in range(1, 9)]
    boost = _doc("rel:e_orders_items", table="orders", kind="relationship")
    fts = [boost, _doc("noise:0001", table="orders", kind="noise")]
    merged = _rrf_merge([*dense, boost], fts, alpha_dense=RRF_ALPHA_DENSE)
    assert merged[0].source_ref == "rel:e_orders_items"


def test_dense_only_alpha_ignores_fts_leg() -> None:
    """α=1.0 — измерительный dense-only режим: FTS-нога в выдачу не попадает."""
    dense = [_doc(f"dense:{i}") for i in range(1, 9)]
    fts = [_doc("ddl:orders")]
    merged = _rrf_merge(dense, fts, alpha_dense=DENSE_ONLY_ALPHA)
    assert "ddl:orders" not in [doc.source_ref for doc in merged[:8]]


def test_weak_fts_rank_stays_out_of_top_k() -> None:
    """Вес работает по рангу: сильный FTS-док входит, слабый — нет."""
    dense = [_doc(f"dense:{i}") for i in range(1, 9)]
    fts = [_doc(f"fts:{i}") for i in range(1, 21)]
    merged = _rrf_merge(dense, fts, alpha_dense=RRF_ALPHA_DENSE)
    top = [doc.source_ref for doc in merged[:8]]
    assert "fts:1" in top  # ранг 1: 0.5/61 > dense-ранг-8 0.5/68
    assert "fts:20" not in top  # ранг 20: 0.5/80 < dense-ранг-8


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
        model_index = 3 if (_FTS_MARKER in sql or _LEXICAL_MARKER in sql) else 2
        assert params[model_index] == "text-embedding-bge-m3"


def test_search_without_expected_model_version_has_no_filter(fake_conn: _FakeConn) -> None:
    # Дефолт (None) — фильтра нет: синтетические корпуса тестов видимы
    store = PgVectorStore(_DSN)
    store.search(_QUERY, _VEC, ctx=_CTX, top_k=5)
    for sql, params in _executed_legs_of(fake_conn):
        assert "model_version = %s" not in sql
        user_index = 2 if (_FTS_MARKER in sql or _LEXICAL_MARKER in sql) else 1
        assert params[user_index] == _CTX.user_id  # параметры — только вектор/запрос/пользователь


def _glossary_row(i: int, term: str) -> dict:
    """Строка glossary-документа: заголовок + блок синонимов (S61)."""
    row = _row(i, table="orders", kind="glossary", ref=f"glossary:{i}")
    row["content"] = f"## [термин: {term}] — таблица orders\n\nСинонимы: {term}.\n"
    row["leg_score"] = 1.0  # SQL ноги отдаёт константу _LEXICAL_LEG_SCORE
    return row


def test_lexical_leg_reads_whole_glossary_not_leg_depth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Регресс S61 Important-3: LIMIT по id терял бы синонимы при росте глоссария.

    Совпадающий документ с максимальным id обязан попасть в выдачу — глоссарий
    куратора читается целиком (права/модель уже отфильтрованы SQL).
    """
    match_id = MAX_LEG_DEPTH + 5
    rows = [_glossary_row(i, f"тема{i}") for i in range(match_id)]
    rows.append(_glossary_row(match_id, "единицы товаров"))
    conn = _FakeConn(rows_by_marker={_LEXICAL_MARKER: rows})
    monkeypatch.setattr(pgvector_module.psycopg, "connect", _connect_to(conn))
    docs = PgVectorStore(_DSN).search("Сколько единиц товаров купили?", _VEC, ctx=_CTX, top_k=3)
    assert docs[0].source_ref == f"glossary:{match_id}"
    lexical_sql = next(sql for sql, _ in _executed_legs_of(conn) if _LEXICAL_MARKER in sql)
    assert "LIMIT" not in lexical_sql


def test_lexical_leg_returns_all_matching_documents(monkeypatch: pytest.MonkeyPatch) -> None:
    # Несколько совпавших разделов — все в выдаче (порядок SQL — ORDER BY id)
    rows = [_glossary_row(7, "единицы товаров"), _glossary_row(3, "единиц товаров")]
    conn = _FakeConn(rows_by_marker={_LEXICAL_MARKER: rows})
    monkeypatch.setattr(pgvector_module.psycopg, "connect", _connect_to(conn))
    docs = PgVectorStore(_DSN).search("Сколько единиц товаров купили?", _VEC, ctx=_CTX, top_k=5)
    assert {d.source_ref for d in docs} == {"glossary:7", "glossary:3"}
    assert all(d.score == 1.0 for d in docs)


# --- D-026 доп. 6: kind-фильтр в обеих ногах + детерминированный get_by_kind ---
def test_search_kind_filter_applied_to_both_legs_before_merge(fake_conn: _FakeConn) -> None:
    # Ролевые запросы (D-026 доп. 6): вид — в SQL ОБЕИХ ног до RRF; иначе чужие виды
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
    assert len(legs) == 3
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
    # Kind-fetch DDL (D-026 доп. 6): ACL и model_version — в SQL (общие фрагменты с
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
