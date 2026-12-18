"""Юнит-тесты сборщиков кураторских знаний (S06, ревью-2 Important-1 — вторая линия
инварианта C1).

Проверяются: DDL-док без REFERENCES-фрагментов (санитизация FK — имена чужих
таблиц не проносятся в контент), объявление ровно своей таблицы; парсинг
markdown-заголовков «таблица X» / «таблицы X, Y» / null с отказом на неизвестной
таблице; guard `check_declared_references` — падает на необъявленном упоминании
(до-фиксовое поведение C1 — молчаливая утечка), проходит при полном объявлении.
Поведение на живой БД — integration/test_vector_memory.py.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from text_to_sql_agent.application.ports.schema_snapshot import SchemaSnapshot
from text_to_sql_agent.application.ports.vector_store import DocKind, KnowledgeDocument
from text_to_sql_agent.infrastructure.memory.knowledge_sources import (
    _relationship_doc,
    check_declared_references,
    ddl_documents,
    markdown_documents,
)

_BASELINE = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "migrations"
    / "business"
    / "versions"
    / "20261218_0001_business_baseline.py"
)


def _snapshot(ddl: str | None = None) -> SchemaSnapshot:
    # S11003: источник DDL — снимок схемы в control-БД (не файл миграции);
    # для проверки парсера/санитайзера берём DDL из business-baseline как текст.
    return SchemaSnapshot(
        source_key="pg",
        schema_name="public",
        revision_hash="unit",
        columns={"tables": []},
        ddl=_BASELINE.read_text(encoding="utf-8") if ddl is None else ddl,
    )


# Таблицы демо-схемы (сид каталога agent_data_sources, миграция 0003) —
# BL-009 M1: сборщики параметризованы SoT-каталогом, константы больше нет
_TABLES = (
    "customers",
    "campaigns",
    "products",
    "orders",
    "order_items",
    "employees",
    "bonuses",
)


def _glossary(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "glossary.md"
    path.write_text(text, encoding="utf-8")
    return path


# --- DDL: санитизация FK + объявление ровно своей таблицы ---
def test_ddl_docs_sanitize_fk_and_declare_own_table() -> None:
    docs = ddl_documents(_snapshot(), model_version="m", business_tables=_TABLES)
    assert len(docs) == 7
    orders = next(d for d in docs if d.table_name == "orders")
    # FK-ссылки вырезаны: имена customers/campaigns не проносятся в DDL-контент (C1)
    assert "REFERENCES" not in orders.content
    assert "customers" not in orders.content and "campaigns" not in orders.content
    # структура и колонки сохранены
    assert "customer_id" in orders.content and "CREATE TABLE orders" in orders.content
    assert orders.referenced_tables == ["orders"]


def test_ddl_docs_preserve_snapshot_descriptions() -> None:
    snapshot = _snapshot(
        "CREATE TABLE orders (\n"
        "    order_id integer NOT NULL,\n"
        "    total numeric(12,2) NOT NULL -- сумма заказа\n"
        ");"
    )
    docs = ddl_documents(snapshot, model_version="m", business_tables=("orders",))
    assert len(docs) == 1
    assert "-- сумма заказа" in docs[0].content


def test_ddl_docs_use_table_description_from_snapshot_columns() -> None:
    snapshot = SchemaSnapshot(
        source_key="pg",
        schema_name="public",
        revision_hash="unit",
        columns={
            "tables": [
                {
                    "table": "orders",
                    "description": "Заказы клиентов (шапка заказа)",
                    "columns": [],
                }
            ]
        },
        ddl="CREATE TABLE orders (\n    order_id integer NOT NULL\n);",
    )
    docs = ddl_documents(snapshot, model_version="m", business_tables=("orders",))
    assert docs[0].content.startswith(
        "[таблица: orders] Заказы клиентов (шапка заказа)\nDDL демо-схемы"
    )


def test_ddl_docs_table_description_with_foreign_table_rejected_by_guard() -> None:
    snapshot = SchemaSnapshot(
        source_key="pg",
        schema_name="public",
        revision_hash="unit",
        columns={
            "tables": [
                {
                    "table": "orders",
                    "description": "Заказы и customers",
                    "columns": [],
                }
            ]
        },
        ddl="CREATE TABLE orders (\n    order_id integer NOT NULL\n);",
    )
    docs = ddl_documents(snapshot, model_version="m", business_tables=("orders",))
    with pytest.raises(ValueError, match="customers"):
        check_declared_references(docs, business_tables=_TABLES)


def test_ddl_docs_missing_table_rejected() -> None:
    snapshot = _snapshot("CREATE TABLE orders (\n    id integer PRIMARY KEY\n);")
    with pytest.raises(ValueError, match="не найдены CREATE TABLE"):
        ddl_documents(snapshot, model_version="m", business_tables=_TABLES)


# --- markdown: форматы заголовков и отказ на неизвестной таблице ---
def test_markdown_parses_singular_plural_and_null(tmp_path: Path) -> None:
    path = _glossary(
        tmp_path,
        "# Заголовок\n"
        "## [термин: один] — таблица orders\n"  # ← одна (сингулярная форма)
        "Тело одного.\n"
        "## [термин: кросс] — таблицы orders, campaigns\n"  # ← кросс-табличный
        "Тело кросса.\n"
        "## [термин: общий] — таблица null\n"  # ← общий документ
        "Тело общего.\n",
    )
    docs = markdown_documents(
        path, doc_kind=DocKind.GLOSSARY, model_version="m", business_tables=_TABLES
    )
    assert [d.referenced_tables for d in docs] == [["orders"], ["orders", "campaigns"], []]
    assert [d.table_name for d in docs] == ["orders", "orders", None]
    assert docs[0].content.startswith("## [термин: один] — таблица orders")
    assert docs[2].source_ref == "glossary:общий"


def test_markdown_rejects_foreign_doc_kind(tmp_path: Path) -> None:
    path = _glossary(tmp_path, "## [термин: x] — таблица orders\nТело.\n")
    with pytest.raises(ValueError, match="только как glossary/few_shot"):
        markdown_documents(path, doc_kind=DocKind.DDL, model_version="m", business_tables=_TABLES)


def test_build_documents_runs_the_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    # Удаление вызова guard'а в build_documents не должно проходить незамеченным:
    # кривой документ из любого сборщика -> ValueError на индексации.
    # build_documents живёт в composition (S30 Task 2, canon-check F5) — патчим
    # имена фабрики, не apps-модуль
    import text_to_sql_agent.composition.knowledge_docs as docs_mod

    leak = KnowledgeDocument(
        doc_kind=DocKind.DDL,
        table_name="orders",
        referenced_tables=["orders"],
        content="[таблица: orders] … и bonuses.amount",
        model_version="m",
        source_ref="ddl:orders",
    )
    monkeypatch.setattr(docs_mod, "business_tables_from_catalog", lambda *a, **kw: _TABLES)
    monkeypatch.setattr(docs_mod, "ddl_documents", lambda *a, **kw: [leak])
    monkeypatch.setattr(docs_mod, "relationship_documents", lambda *a, **kw: [])
    monkeypatch.setattr(docs_mod, "markdown_documents", lambda *a, **kw: [])
    monkeypatch.setattr(docs_mod, "generate_noise_corpus", lambda *a, **kw: [])
    container = SimpleNamespace(
        settings=SimpleNamespace(
            embedding_model="m", postgres_dsn=SecretStr("postgresql://u:p@h/db")
        ),
        schema_snapshot_store=SimpleNamespace(current=lambda *a, **kw: _snapshot()),
    )
    with pytest.raises(ValueError, match="bonuses"):
        docs_mod.build_documents(container)


def test_markdown_unknown_table_in_header_rejected(tmp_path: Path) -> None:
    path = _glossary(tmp_path, "## [термин: x] — таблица secret_table\nТело.\n")
    with pytest.raises(ValueError, match="вне каталога источников"):
        markdown_documents(
            path, doc_kind=DocKind.GLOSSARY, model_version="m", business_tables=_TABLES
        )


def test_markdown_without_sections_rejected(tmp_path: Path) -> None:
    path = _glossary(tmp_path, "# Просто текст без разделов\n")
    with pytest.raises(ValueError, match="не найдено ни одного раздела"):
        markdown_documents(
            path, doc_kind=DocKind.GLOSSARY, model_version="m", business_tables=_TABLES
        )


# --- guard: вторая линия инварианта C1 ---
def test_guard_rejects_undeclared_table_mention() -> None:
    docs = ddl_documents(_snapshot(), model_version="m", business_tables=_TABLES)
    # Санитизированный DDL проходит guard: контент ⊆ объявленных таблиц
    check_declared_references(docs, business_tables=_TABLES)
    # До-фиксовая утечка: контент упоминает bonuses, объявлена только orders
    leak = next(d for d in docs if d.table_name == "orders").model_copy(
        update={"content": "[few-shot] выручка и премии: orders.total + bonuses.amount"}
    )
    with pytest.raises(ValueError, match="bonuses"):
        check_declared_references([leak], business_tables=_TABLES)


def test_guard_accepts_full_declaration(tmp_path: Path) -> None:
    path = _glossary(
        tmp_path,
        "## [термин: кросс] — таблицы orders, bonuses\nТело: orders.total + bonuses.amount.\n",
    )
    docs = markdown_documents(
        path, doc_kind=DocKind.GLOSSARY, model_version="m", business_tables=_TABLES
    )
    check_declared_references(docs, business_tables=_TABLES)  # не падает


# --- V6 (D-026 доп. 6): карточка ребра несёт теги и колонки джойна ---
_EDGE_ROW = {
    "edge_id": "e_customers_orders",
    "left_table": "customers",
    "right_table": "orders",
    "join_type": "inner",
    "cardinality": "1:N",
    "meaning": "клиент и его заказы",
    "usage_notes": "first-touch по created_at",
    "intent_tags": ["buyer", "client"],
    "left_columns": ["customer_id"],
    "right_columns": ["customer_id"],
}


def test_relationship_doc_enriches_with_tags_and_join_columns() -> None:
    # V6: поля реестра intent_tags/left_columns/right_columns раньше не
    # индексировались — dense видел только meaning и проигрывал шуму на
    # вопросах про атрибуцию («клиенты, пришедшие из рекламы»)
    doc = _relationship_doc(_EDGE_ROW, model_version="m")
    assert doc.doc_kind is DocKind.RELATIONSHIP
    assert doc.source_ref == "rel:e_customers_orders"
    assert doc.referenced_tables == ["customers", "orders"]
    assert "Смысл: клиент и его заказы" in doc.content
    assert "Теги: buyer, client" in doc.content
    assert "Джойн: customers(customer_id) = orders(customer_id)" in doc.content
    assert "Заметки: first-touch по created_at" in doc.content
    # Строка «Джойн: A(col) = B(col)» не выводит имена таблиц за объявленные
    check_declared_references([doc], business_tables=_TABLES)


def test_relationship_doc_omits_empty_tags_and_join_columns() -> None:
    # Пустые поля строку не добавляют: карточка без тегов/колонок и заметок —
    # только шапка и смысл, шумовые «Теги:»/«Джойн:» в эмбеддинг не идут
    row = {
        **_EDGE_ROW,
        "usage_notes": None,
        "intent_tags": [],
        "left_columns": [],
        "right_columns": [],
    }
    doc = _relationship_doc(row, model_version="m")
    assert "Теги:" not in doc.content
    assert "Джойн:" not in doc.content
    assert "Заметки:" not in doc.content


@pytest.mark.parametrize(
    "left_columns,right_columns",
    [([], ["customer_id"]), (["customer_id"], [])],
)
def test_relationship_doc_join_line_requires_both_sides(
    left_columns: list[str], right_columns: list[str]
) -> None:
    # Односторонний список колонок неполон: «Джойн: customers() = …» — мусор
    row = {**_EDGE_ROW, "left_columns": left_columns, "right_columns": right_columns}
    assert "Джойн:" not in _relationship_doc(row, model_version="m").content
