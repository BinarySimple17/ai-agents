"""Юнит-тесты сборщиков кураторских знаний (S06, S80) — вторая линия инварианта C1.

Проверяются: DDL из текущего снимка каталога источника (S80/BL-067 2.5) —
состав таблиц/колонок против замороженного оракула, деградация строк старого
снимка v1 (typmod/CHECK/identity не сохранены — R1 ARCH-GATE S80) и точность
строк v2 (S89/BL-100: typmod, GENERATED … AS IDENTITY, CHECK-предикаты),
отсутствие FK-фрагментов, комментарии и кураторские описания в контенте,
детерминизм рендера и экранирование кавычек; объявление ровно своей таблицы;
парсинг markdown-заголовков «таблица X» / «таблицы X, Y» / null с отказом на
неизвестной таблице; guard `check_declared_references` — падает на необъявленном
упоминании (до-фиксовое поведение C1 — молчаливая утечка), проходит при полном
объявлении. Поведение на живой БД — integration/test_vector_memory.py и
test_source_catalog.py.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from text_to_sql_agent.application.ports.vector_store import DocKind, KnowledgeDocument
from text_to_sql_agent.infrastructure.memory.knowledge_sources import (
    check_declared_references,
    markdown_documents,
    snapshot_ddl_documents,
)
from text_to_sql_agent.infrastructure.persistence.source_introspector import (
    SourceColumn,
    SourceConstraint,
    SourceTable,
)
from text_to_sql_agent.infrastructure.persistence.source_snapshot_reader import (
    SourceDescription,
    SourceSnapshot,
    SourceSnapshotEmptyError,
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

# Замороженный оракул состава: таблица -> (колонка, ordinal, тип, nullable, default).
# Оракул — строки старого снимка v1: без typmod/identity/CHECK (они добавлены
# в v2, S89); тест деградации ниже фиксирует, что рендер v1 не изменился.
_DEMO_COLUMNS: dict[str, tuple[tuple[str, int, str, bool, str | None], ...]] = {
    "customers": (
        ("customer_id", 1, "integer", False, None),
        ("name", 2, "text", False, None),
        ("country", 3, "text", False, None),
        ("created_at", 4, "timestamp with time zone", False, "now()"),
    ),
    "campaigns": (
        ("campaign_id", 1, "integer", False, None),
        ("name", 2, "text", False, None),
        ("channel", 3, "text", False, None),
        ("started_at", 4, "date", False, None),
    ),
    "products": (
        ("product_id", 1, "integer", False, None),
        ("name", 2, "text", False, None),
        ("category", 3, "text", False, None),
        ("price", 4, "numeric", False, None),
    ),
    "orders": (
        ("order_id", 1, "integer", False, None),
        ("customer_id", 2, "integer", False, None),
        ("campaign_id", 3, "integer", True, None),
        ("order_date", 4, "date", False, None),
        ("status", 5, "text", False, None),
        ("total", 6, "numeric", False, None),
    ),
    "order_items": (
        ("order_item_id", 1, "integer", False, None),
        ("order_id", 2, "integer", False, None),
        ("product_id", 3, "integer", False, None),
        ("quantity", 4, "integer", False, None),
        ("unit_price", 5, "numeric", False, None),
    ),
    "employees": (
        ("employee_id", 1, "integer", False, None),
        ("name", 2, "text", False, None),
        ("department", 3, "text", False, None),
        ("salary", 4, "numeric", False, None),
    ),
    "bonuses": (
        ("bonus_id", 1, "integer", False, None),
        ("employee_id", 2, "integer", False, None),
        ("period", 3, "text", False, None),
        ("amount", 4, "numeric", False, None),
    ),
}

# FK в снимке есть (S79 использует их для очереди кандидатов), но в DDL-док
# не рендерятся: имя чужой таблицы — утечка вне прав (NFR-4).
_DEMO_FKS = {
    "orders": (
        ("orders_customer_id_fkey", "customer_id", "customers", "customer_id"),
        ("orders_campaign_id_fkey", "campaign_id", "campaigns", "campaign_id"),
    ),
    "order_items": (
        ("order_items_order_id_fkey", "order_id", "orders", "order_id"),
        ("order_items_product_id_fkey", "product_id", "products", "product_id"),
    ),
    "bonuses": (("bonuses_employee_id_fkey", "employee_id", "employees", "employee_id"),),
}


def _demo_table(name: str) -> SourceTable:
    columns = tuple(
        SourceColumn(
            name=column,
            ordinal_position=ordinal,
            data_type=data_type,
            is_nullable=nullable,
            column_default=default,
            comment=None,
        )
        for column, ordinal, data_type, nullable, default in _DEMO_COLUMNS[name]
    )
    constraints = [
        SourceConstraint(
            name=f"{name}_pkey",
            kind="p",
            columns=(columns[0].name,),
        )
    ]
    for constraint_name, column, referenced_table, referenced_column in _DEMO_FKS.get(name, ()):
        constraints.append(
            SourceConstraint(
                name=constraint_name,
                kind="f",
                columns=(column,),
                referenced_table=referenced_table,
                referenced_columns=(referenced_column,),
                on_delete="a",
                on_update="a",
            )
        )
    return SourceTable(
        name=name,
        comment=None,
        columns=columns,
        constraints=tuple(constraints),
    )


def _demo_snapshot(
    tables: tuple[str, ...] = _TABLES,
    descriptions: tuple[SourceDescription, ...] = (),
) -> SourceSnapshot:
    return SourceSnapshot(
        ds_id="pg",
        schema_name="public",
        snapshot_id=1,
        revision="v1:test",
        tables=tuple(_demo_table(table) for table in tables),
        descriptions=descriptions,
    )


def _glossary(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "glossary.md"
    path.write_text(text, encoding="utf-8")
    return path


# --- DDL из снимка: состав, явные потери, ACL ---
def test_snapshot_ddl_matches_frozen_structure_and_declares_own_table() -> None:
    docs = snapshot_ddl_documents(_demo_snapshot(), model_version="m", business_tables=_TABLES)
    assert len(docs) == len(_TABLES)
    assert {doc.table_name for doc in docs} == set(_TABLES)
    for doc in docs:
        assert doc.doc_kind is DocKind.DDL
        assert doc.source_ref == f"ddl:{doc.table_name}"
        assert doc.referenced_tables == [doc.table_name]
        assert f'CREATE TABLE "{doc.table_name}" (' in doc.content
        expected = [column for column, *_ in _DEMO_COLUMNS[doc.table_name]]
        positions = [doc.content.index(f'"{column}"') for column in expected]
        assert positions == sorted(positions), "колонки — по ordinal_position"
        assert "PRIMARY KEY (" in doc.content


def test_snapshot_ddl_v1_rows_degrade_to_base_type() -> None:
    """Строки снимка v1 (typmod/CHECK/identity не сохранены) рендерятся как раньше.

    Аддитивность D-028: старые строки nullable-колонок не переписываются, а
    рендер без новых полей остаётся прежним (base-тип, без CHECK/GENERATED).
    """
    docs = snapshot_ddl_documents(_demo_snapshot(), model_version="m", business_tables=_TABLES)
    content = "\n".join(doc.content for doc in docs)
    assert "numeric(12, 2)" not in content  # typmod у v1 не сохранён
    assert '"price" numeric NOT NULL' in content  # тип остаётся без precision
    assert "CHECK" not in content  # предикат CHECK у v1 не сохранён
    assert "GENERATED" not in content  # identity у v1 не снят
    assert "REFERENCES" not in content  # FK не рендерится (ACL)
    # Снимок без комментариев/описаний не содержит `--`-строк: inline-комментарии
    # 0001 сюда не попадают, их возвращает сид agent_source_descriptions (R2).
    assert "--" not in content


def test_snapshot_ddl_v2_renders_typmod_identity_and_check() -> None:
    """S89/BL-100: `numeric(12,2)`, GENERATED … AS IDENTITY и CHECK-предикат."""
    table = SourceTable(
        name="orders",
        comment=None,
        columns=(
            SourceColumn(
                name="order_id",
                ordinal_position=1,
                data_type="bigint",
                is_nullable=False,
                column_default=None,
                comment=None,
                type_modifier="bigint",
                is_identity=True,
                identity_generation="ALWAYS",
            ),
            SourceColumn(
                name="total",
                ordinal_position=2,
                data_type="numeric",
                is_nullable=False,
                column_default=None,
                comment=None,
                type_modifier="numeric(12, 2)",
            ),
            SourceColumn(
                name="status",
                ordinal_position=3,
                data_type="text",
                is_nullable=False,
                column_default=None,
                comment=None,
                type_modifier="text",
            ),
        ),
        constraints=(
            SourceConstraint(name="orders_pkey", kind="p", columns=("order_id",)),
            SourceConstraint(
                name="orders_status_check",
                kind="c",
                columns=("status",),
                definition="CHECK ((status = ANY (ARRAY['paid'::text, 'shipped'::text])))",
            ),
        ),
    )
    snapshot = SourceSnapshot(
        ds_id="pg",
        schema_name="public",
        snapshot_id=4,
        revision="v2:test",
        tables=(table,),
        descriptions=(),
    )
    (doc,) = snapshot_ddl_documents(snapshot, model_version="m", business_tables=("orders",))
    assert '"order_id" bigint GENERATED ALWAYS AS IDENTITY NOT NULL' in doc.content
    assert '"total" numeric(12, 2) NOT NULL' in doc.content
    assert (
        'CONSTRAINT "orders_status_check" '
        "CHECK ((status = ANY (ARRAY['paid'::text, 'shipped'::text])))" in doc.content
    )
    assert "REFERENCES" not in doc.content


def test_snapshot_ddl_identity_without_generation_is_refused() -> None:
    """Дефект снимка (identity без формы) — отказ, не «тихая» потеря атрибута."""
    table = SourceTable(
        name="orders",
        comment=None,
        columns=(
            SourceColumn(
                name="order_id",
                ordinal_position=1,
                data_type="bigint",
                is_nullable=False,
                column_default=None,
                comment=None,
                is_identity=True,
                identity_generation=None,
            ),
        ),
        constraints=(),
    )
    snapshot = SourceSnapshot(
        ds_id="pg",
        schema_name="public",
        snapshot_id=5,
        revision="v2:test",
        tables=(table,),
        descriptions=(),
    )
    with pytest.raises(ValueError, match="identity без формы генерации"):
        snapshot_ddl_documents(snapshot, model_version="m", business_tables=("orders",))


def test_snapshot_ddl_never_renders_foreign_tables() -> None:
    docs = snapshot_ddl_documents(_demo_snapshot(), model_version="m", business_tables=_TABLES)
    orders = next(doc for doc in docs if doc.table_name == "orders")
    # FK-ограничения есть в снимке, но имена referenced-таблиц не проносятся
    assert "REFERENCES" not in orders.content
    assert "customers" not in orders.content and "campaigns" not in orders.content
    # объявлена ровно своя таблица — guard C1 не пропустит чужое имя
    check_declared_references(docs, business_tables=_TABLES)


def test_snapshot_ddl_includes_comments_descriptions_and_defaults() -> None:
    snapshot = _demo_snapshot(
        tables=("orders",),
        descriptions=(
            SourceDescription("orders", None, "Заказы клиентов"),
            SourceDescription("orders", "campaign_id", "NULL = вне кампаний"),
        ),
    )
    table = snapshot.table("orders")
    assert table is not None
    table_with_comment = SourceTable(
        name=table.name,
        comment="Таблица заказов",
        columns=table.columns,
        constraints=table.constraints,
    )
    snapshot = SourceSnapshot(
        ds_id=snapshot.ds_id,
        schema_name=snapshot.schema_name,
        snapshot_id=snapshot.snapshot_id,
        revision=snapshot.revision,
        tables=(table_with_comment,),
        descriptions=snapshot.descriptions,
    )
    (doc,) = snapshot_ddl_documents(snapshot, model_version="m", business_tables=("orders",))
    assert "-- Комментарий: Таблица заказов" in doc.content
    assert "-- Описание: Заказы клиентов" in doc.content
    assert "-- Описание: NULL = вне кампаний" in doc.content
    assert '"created_at"' not in doc.content  # чужая таблица не подмешана
    assert "DEFAULT" not in doc.content  # у orders дефолтов нет
    customers = _demo_snapshot(tables=("customers",))
    (customer_doc,) = snapshot_ddl_documents(
        customers, model_version="m", business_tables=("customers",)
    )
    assert '"created_at" timestamp with time zone NOT NULL DEFAULT now()' in customer_doc.content


def test_snapshot_ddl_render_is_deterministic() -> None:
    forward = snapshot_ddl_documents(_demo_snapshot(), model_version="m", business_tables=_TABLES)
    table = _demo_table("orders")
    shuffled = SourceTable(
        name=table.name,
        comment=table.comment,
        columns=tuple(reversed(table.columns)),
        constraints=tuple(reversed(table.constraints)),
    )
    snapshot = SourceSnapshot(
        ds_id="pg",
        schema_name="public",
        snapshot_id=42,
        revision="v1:other-revision",
        tables=(shuffled,),
        descriptions=(),
    )
    (reversed_doc,) = snapshot_ddl_documents(
        snapshot, model_version="m", business_tables=("orders",)
    )
    forward_doc = next(doc for doc in forward if doc.table_name == "orders")
    assert reversed_doc.content == forward_doc.content
    # R1/trap 4: состояние снимка (id/ревизия) в текст не попадает
    assert "42" not in reversed_doc.content
    assert "v1:other-revision" not in reversed_doc.content
    assert "v1:test" not in reversed_doc.content


def test_snapshot_ddl_quotes_identifiers_and_multiline_comments() -> None:
    table = SourceTable(
        name='weird"table',
        comment="первая строка\nвторая строка",
        columns=(
            SourceColumn(
                name='col"x',
                ordinal_position=1,
                data_type="text",
                is_nullable=True,
                column_default=None,
                comment=None,
            ),
        ),
        constraints=(),
    )
    snapshot = SourceSnapshot(
        ds_id="pg",
        schema_name="public",
        snapshot_id=2,
        revision="v1:test",
        tables=(table,),
        descriptions=(SourceDescription('weird"table', 'col"x', 'описание "в кавычках"'),),
    )
    (doc,) = snapshot_ddl_documents(snapshot, model_version="m", business_tables=('weird"table',))
    assert 'CREATE TABLE "weird""table" (' in doc.content
    assert '"col""x" text' in doc.content
    assert "-- Комментарий: первая строка" in doc.content
    assert "-- вторая строка" in doc.content
    assert '-- Описание: описание "в кавычках"' in doc.content


def test_snapshot_ddl_missing_table_or_columns_rejected() -> None:
    snapshot = _demo_snapshot(tables=("orders",))
    with pytest.raises(SourceSnapshotEmptyError, match="дефект ingest"):
        snapshot_ddl_documents(snapshot, model_version="m", business_tables=("orders", "bonuses"))
    empty = SourceSnapshot(
        ds_id="pg",
        schema_name="public",
        snapshot_id=3,
        revision="v1:test",
        tables=(SourceTable(name="orders", comment=None, columns=(), constraints=()),),
        descriptions=(),
    )
    with pytest.raises(SourceSnapshotEmptyError, match="без колонок|не содержит колонок"):
        snapshot_ddl_documents(empty, model_version="m", business_tables=("orders",))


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
    ok = leak.model_copy(update={"table_name": "bonuses", "source_ref": "ddl:bonuses"})
    scope = SimpleNamespace(schema_name="public", tables=frozenset({"orders", "bonuses"}))
    monkeypatch.setattr(docs_mod, "declared_scopes", lambda *a, **kw: (scope,))
    monkeypatch.setattr(
        docs_mod,
        "PgSourceSnapshotReader",
        lambda *a, **kw: SimpleNamespace(read_current=lambda *a, **kw: None),
    )
    monkeypatch.setattr(
        docs_mod,
        "snapshot_ddl_documents",
        lambda snapshot, **kw: [leak, ok.model_copy(update={"content": "[таблица: bonuses]"})],
    )
    monkeypatch.setattr(docs_mod, "relationship_documents", lambda *a, **kw: [])
    monkeypatch.setattr(docs_mod, "markdown_documents", lambda *a, **kw: [])
    monkeypatch.setattr(docs_mod, "generate_noise_corpus", lambda *a, **kw: [])
    container = SimpleNamespace(
        settings=SimpleNamespace(
            embedding_model="m", postgres_dsn=SecretStr("postgresql://u:p@h/db")
        ),
        permission_store=object(),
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
    docs = snapshot_ddl_documents(_demo_snapshot(), model_version="m", business_tables=_TABLES)
    # DDL из снимка проходит guard: контент ⊆ объявленных таблиц
    check_declared_references(docs, business_tables=_TABLES)
    # Утечка: контент упоминает bonuses, объявлена только orders
    leak = next(d for d in docs if d.table_name == "orders").model_copy(
        update={"content": "[few-shot] выручка и премии: orders.total + bonuses.amount"}
    )
    with pytest.raises(ValueError, match="bonuses"):
        check_declared_references([leak], business_tables=_TABLES)


def test_guard_rejects_comments_mentioning_foreign_table() -> None:
    snapshot = _demo_snapshot(
        tables=("orders",),
        descriptions=(SourceDescription("orders", "total", "сумма как в bonuses.amount"),),
    )
    docs = snapshot_ddl_documents(snapshot, model_version="m", business_tables=("orders",))
    with pytest.raises(ValueError, match="bonuses"):
        check_declared_references(docs, business_tables=_TABLES)


def test_guard_accepts_full_declaration(tmp_path: Path) -> None:
    path = _glossary(
        tmp_path,
        "## [термин: кросс] — таблицы orders, bonuses\nТело: orders.total + bonuses.amount.\n",
    )
    docs = markdown_documents(
        path, doc_kind=DocKind.GLOSSARY, model_version="m", business_tables=_TABLES
    )
    check_declared_references(docs, business_tables=_TABLES)  # не падает
