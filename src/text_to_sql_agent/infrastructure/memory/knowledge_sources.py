"""Сборщики кураторских документов знаний (S06 Task 6) — источники для индексации.

Канон (ADR-003 §4): содержимое — кураторское, автонаполнение «успешным по
трейсу» запрещено. Источники (hw-plan §3, S80/BL-067 2.5):
1. ddl — текущий снимок каталога источника (`agent_source_*`, control plane):
   типы/порядок/NOT NULL/DEFAULT/ключи, комментарии снимка и кураторские
   описания; файл миграции — не источник (на внешнем источнике его нет);
2. relationship — вьюха agent_relationships_active (meaning/usage_notes);
3. glossary — docs/glossary.md (термин → определение);
4. few_shot — docs/few_shot.md («вопрос → SQL»).

Каждый чанк — с префиксом-заголовком («[таблица: orders] …») — сигнал для
эмбеддера и якорь имени таблицы/термина (ACCURACY §6.2).

Права retrieval (NFR-4 ACL-leak = 0, ревью S06 Critical-1) — по всем таблицам
документа: `referenced_tables` заполняется здесь (DDL — сама таблица;
relationship — left+right; markdown — явные метаданные заголовка «таблицы A, B»)
и проверяется guard-ом: содержимое не может упоминать таблицу вне объявленного
списка — кривой заголовок куратора падает на индексации, а не течёт в контекст.
"""

import re
from collections.abc import Sequence
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from text_to_sql_agent.application.ports.sql_executor import CONNECT_TIMEOUT_S, STATEMENT_TIMEOUT_S
from text_to_sql_agent.application.ports.vector_store import (
    RELATIONSHIP_SOURCE_REF_PREFIX,
    DocKind,
    KnowledgeDocument,
    VectorStoreError,
)
from text_to_sql_agent.infrastructure.memory.errors import shorten_error_message
from text_to_sql_agent.infrastructure.persistence.source_introspector import (
    SourceColumn,
    SourceConstraint,
)
from text_to_sql_agent.infrastructure.persistence.source_snapshot_reader import (
    SourceSnapshot,
    SourceSnapshotEmptyError,
)


def business_tables_from_catalog(dsn: str) -> tuple[str, ...]:
    """SoT списка бизнес-таблиц — каталог `agent_data_sources` (ADR-011; BL-009 M1).

    Раньше список дублировался константой (knowledge_sources / test_infra_schema /
    SYSTEM_PROMPT / сиды): новая бизнес-таблица молча не попадала в DDL-доки.
    v1 — все строки каталога (сид 0003: все таблицы демо-схемы, protocol='sql');
    сортировка — детерминизм guard-regex и сообщений об ошибках.
    """
    query = "SELECT table_name FROM agent_data_sources ORDER BY table_name"
    try:
        with psycopg.connect(dsn, row_factory=dict_row, connect_timeout=CONNECT_TIMEOUT_S) as conn:
            conn.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT_S}s'")  # правило 9
            rows = conn.execute(query).fetchall()
    except psycopg.Error as exc:
        raise VectorStoreError(
            f"каталог источников недоступен: {shorten_error_message(str(exc))}"
        ) from exc
    tables = tuple(row["table_name"] for row in rows)
    if not tables:
        raise ValueError(
            "каталог agent_data_sources пуст — индексировать нечего; засейте каталог "
            "миграцией (снимок 0003) или добавьте источники (ADR-011)"
        )
    return tables


# Заголовок раздела glossary/few_shot: `## [термин: X] — таблица Y` (одна) или
# `## [термин: X] — таблицы Y, Z` (кросс-табличный контент — ревью S06 C1)
SECTION_RE = re.compile(
    r"^## \[(?:термин|few-shot): ([^\]]+)\] — таблиц[ыа] (.+?)\s*$", re.MULTILINE
)


def _doc(
    kind: DocKind,
    content: str,
    *,
    table_name: str | None,
    referenced_tables: list[str],
    source_ref: str,
    model_version: str,
) -> KnowledgeDocument:
    return KnowledgeDocument(
        doc_kind=kind,
        table_name=table_name,
        referenced_tables=referenced_tables,
        content=content,
        model_version=model_version,
        source_ref=source_ref,
    )


def _tables_field(field: str, *, business_tables: Sequence[str]) -> list[str]:
    """Позиция заголовка → список таблиц: «orders, customers» → [...]; «null» → []."""
    names = [part.strip() for part in field.split(",")]
    if names == ["null"]:
        return []
    unknown = [name for name in names if name not in business_tables]
    if unknown:
        raise ValueError(f"заголовок объявляет таблицы вне каталога источников: {unknown}")
    return names


def check_declared_references(
    docs: list[KnowledgeDocument], *, business_tables: Sequence[str]
) -> None:
    """Guard инварианта прав: содержимое не упоминает таблицы вне referenced_tables.

    Вторая линия инварианта C1 (первая — фильтр в SQL поиска): кривой заголовок
    куратора (забыл дописать вторую таблицу) падает ЗДЕСЬ, при индексации, а не
    течёт в контекст пользователя с чужими именами таблиц. Универсален и для
    шумового корпуса (ruling N2 S26: дистрактор объявляет таблицы, которые
    упоминает, — NFR-4 без исключений).
    """
    if not business_tables:
        raise ValueError("business_tables пуст — guard не может построить regex таблиц")
    # re.escape: имена таблиц идут в regex как литералы — метасимвол в будущем
    # имени не сделает guard непредсказуемым (m9 ревью S26)
    tables_re = re.compile(r"\b(" + "|".join(re.escape(t) for t in business_tables) + r")\b")
    for doc in docs:
        mentioned = set(tables_re.findall(doc.content))
        undeclared = mentioned - set(doc.referenced_tables)
        if undeclared:
            raise ValueError(
                f"{doc.source_ref}: содержимое упоминает таблицы {sorted(undeclared)}, "
                "не объявленные в referenced_tables — дополните заголовок раздела "
                "(«таблицы A, B»)"
            )


# Заголовок DDL-дока — якорь имени таблицы для эмбеддера и отладки
# (`source_ref` остаётся `ddl:<table>`, bench_retrieval ищет по нему).
_DDL_HEADER = "[таблица: {table}] DDL снимка каталога источника (PostgreSQL):"

# Ключевые ограничения, которые воспроизводятся в DDL: PK и UNIQUE.
# FK (`f`) не рендерится вовсе — имя чужой таблицы вне прав (NFR-4);
# CHECK (`c`) в снимке без предиката (ctrl_0003 хранит только имена колонок).
_KEY_CONSTRAINT_SQL = {"p": "PRIMARY KEY", "u": "UNIQUE"}


def _quote_ident(name: str) -> str:
    """SQL-идентификатор в двойных кавычках; `"` удваивается.

    Снимок хранит имена lower-case (нормализация интроспектора S78), но рендер
    не доверяет источнику: кавычки/не-ASCII в имени не должны ломать DDL.
    """
    return '"' + name.replace('"', '""') + '"'


def _comment_lines(text: str | None, label: str) -> list[str]:
    """Многострочный комментарий/описание → `--`-строки; метка — у первой строки."""
    if not text:
        return []
    lines = text.splitlines() or [""]
    first = f"-- {label}: {lines[0]}".rstrip()
    return [first, *(f"-- {line}".rstrip() for line in lines[1:])]


def _column_definition(column: SourceColumn) -> str:
    """`"col" тип [NOT NULL] [DEFAULT …]` — тип/дефолт ровно из снимка (R1)."""
    parts = [_quote_ident(column.name), column.data_type]
    if not column.is_nullable:
        parts.append("NOT NULL")
    if column.column_default:
        parts.append(f"DEFAULT {column.column_default}")
    return " ".join(parts)


def _key_constraint_definition(constraint: SourceConstraint) -> str | None:
    """PK/UNIQUE из ограничений снимка; FK/CHECK/прочие — None (не рендерятся)."""
    prefix = _KEY_CONSTRAINT_SQL.get(constraint.kind)
    if prefix is None or not constraint.columns:
        return None
    rendered = ", ".join(_quote_ident(column) for column in constraint.columns)
    return f"{prefix} ({rendered})"


def snapshot_ddl_documents(
    snapshot: SourceSnapshot, *, model_version: str, business_tables: Sequence[str]
) -> list[KnowledgeDocument]:
    """DDL бизнес-таблиц из текущего снимка каталога источника (S80/BL-067 2.5).

    Состав текста — R1 ARCH-GATE S80: заголовок, комментарий снимка и кураторское
    описание таблицы, `CREATE TABLE`, колонки по `ordinal_position`
    (`тип/NOT NULL/DEFAULT` + комментарий/описание), PK/UNIQUE. CHECK-предикаты,
    identity, typmod и inline-комментарии файла миграции в снимке отсутствуют —
    потерянные знания перенесены в `agent_source_descriptions` (ctrl_0006).

    FK-фрагменты не рендерятся: имена чужих таблиц в DDL — утечка вне прав (C1);
    семантику джойнов несёт relationship-док и граф связей (S07). Таблица без
    колонок — дефект стыка, а не «пустая таблица» (R6).
    """
    docs = []
    for table_name in sorted(business_tables):
        table = snapshot.table(table_name)
        if table is None or not table.columns:
            raise SourceSnapshotEmptyError(
                f"снимок {snapshot.snapshot_id} не содержит колонок таблицы {table_name!r} — "
                "дефект ingest/стыка (R6)"
            )
        lines = [_DDL_HEADER.format(table=table_name)]
        lines += _comment_lines(table.comment, "Комментарий")
        lines += _comment_lines(snapshot.description_for(table_name), "Описание")
        lines.append(f"CREATE TABLE {_quote_ident(table.name)} (")
        definitions: list[tuple[str, list[str]]] = []
        for column in sorted(table.columns, key=lambda item: item.ordinal_position):
            comments = _comment_lines(column.comment, "Комментарий") + _comment_lines(
                snapshot.description_for(table_name, column.name), "Описание"
            )
            definitions.append((_column_definition(column), comments))
        key_constraints = sorted(table.constraints, key=lambda item: (item.kind, item.columns))
        for constraint in key_constraints:
            definition = _key_constraint_definition(constraint)
            if definition is not None:
                definitions.append((definition, []))
        for index, (definition, comments) in enumerate(definitions):
            suffix = "" if index == len(definitions) - 1 else ","
            lines.append(f"    {definition}{suffix}")
            lines.extend(f"    {comment}" for comment in comments)
        lines.append(");")
        docs.append(
            _doc(
                DocKind.DDL,
                "\n".join(lines),
                table_name=table_name,
                referenced_tables=[table_name],
                source_ref=f"ddl:{table_name}",
                model_version=model_version,
            )
        )
    return docs


def relationship_documents(dsn: str, *, model_version: str) -> list[KnowledgeDocument]:
    """Связи с семантикой — из вьюхи agent_relationships_active (active-рёбра).

    referenced_tables — обе стороны ребра: пользователь без прав на правую
    таблицу ребро не видит (NFR-4 ACL-leak = 0, ревью S06 Critical-1).
    """
    query = (
        "SELECT edge_id, left_table, right_table, join_type, cardinality, meaning, usage_notes "
        "FROM agent_relationships_active ORDER BY edge_id"
    )
    docs = []
    try:
        with psycopg.connect(dsn, row_factory=dict_row, connect_timeout=CONNECT_TIMEOUT_S) as conn:
            conn.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT_S}s'")  # правило 9
            rows = conn.execute(query).fetchall()
    except psycopg.Error as exc:
        # Типизированная ошибка стыка (прецедент адаптера памяти), не сырой psycopg
        raise VectorStoreError(
            f"реестр связей недоступен: {shorten_error_message(str(exc))}"
        ) from exc
    for row in rows:
        lines = [
            f"[связь: {row['left_table']} → {row['right_table']}] "
            f"join_type={row['join_type']}, cardinality={row['cardinality']}",
            f"Смысл: {row['meaning']}",
        ]
        if row["usage_notes"]:
            lines.append(f"Заметки: {row['usage_notes']}")
        docs.append(
            _doc(
                DocKind.RELATIONSHIP,
                "\n".join(lines),
                table_name=row["left_table"],  # якорь-таблица (для отладки/аудита)
                referenced_tables=[row["left_table"], row["right_table"]],
                source_ref=f"{RELATIONSHIP_SOURCE_REF_PREFIX}{row['edge_id']}",
                model_version=model_version,
            )
        )
    return docs


def markdown_documents(
    path: Path, *, doc_kind: DocKind, model_version: str, business_tables: Sequence[str]
) -> list[KnowledgeDocument]:
    """Разделы `## [термин|few-shot: имя] — таблица|таблицы …` кураторского файла.

    Заголовок остаётся в чанке (якорь термина/примера); позиция после тире —
    одна таблица, список через запятую (кросс-табличный контент) или `null`
    (общий документ). doc_kind — явно (опечатка в префиксе не должна молча
    проиндексировать few-shot как глоссарий — ревью S06 Minor-4); сторонний
    DocKind не маппится молча (ревью-2: неверный source_ref-префикс). Таблицы
    заголовков сверяются с каталогом agent_data_sources (BL-009 M1).
    """
    if doc_kind not in (DocKind.GLOSSARY, DocKind.FEW_SHOT):
        raise ValueError(
            f"markdown-разделы индексируются только как glossary/few_shot, получен {doc_kind}"
        )
    text = path.read_text(encoding="utf-8")
    matches = list(SECTION_RE.finditer(text))
    if not matches:
        raise ValueError(
            f"{path.name}: не найдено ни одного раздела '## [термин|few-shot: …] — таблица …'"
        )
    docs = []
    for i, match in enumerate(matches):
        name, field = match.group(1), match.group(2)
        tables = _tables_field(field, business_tables=business_tables)
        body_end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        content = text[match.start() : body_end].strip()
        docs.append(
            _doc(
                doc_kind,
                content,
                table_name=tables[0] if tables else None,
                referenced_tables=tables,
                source_ref=f"{'few_shot' if doc_kind is DocKind.FEW_SHOT else 'glossary'}:{name}",
                model_version=model_version,
            )
        )
    return docs
