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
from dataclasses import dataclass
from hashlib import sha256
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
from text_to_sql_agent.infrastructure.errors import shorten_message
from text_to_sql_agent.infrastructure.persistence.source_introspector import (
    IDENTITY_ALWAYS,
    IDENTITY_BY_DEFAULT,
    SourceColumn,
    SourceConstraint,
)
from text_to_sql_agent.infrastructure.persistence.source_snapshot_reader import (
    SourceSnapshot,
    SourceSnapshotEmptyError,
    SourceSuppression,
)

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

# BL-098: фрагменты DDL-рендера — именованные константы (одно место правки).
# PK/UNIQUE рендерятся из ключевых колонок; CHECK — из сохранённого предиката
# снимка v2; FK (`f`) не рендерится вовсе — имя чужой таблицы вне прав (NFR-4).
_KEY_CONSTRAINT_SQL = {"p": "PRIMARY KEY", "u": "UNIQUE"}
# Вокабула форм identity — из общего словаря интроспектора (S89, ревью M4).
_IDENTITY_CLAUSE_SQL = {
    IDENTITY_ALWAYS: "GENERATED ALWAYS AS IDENTITY",
    IDENTITY_BY_DEFAULT: "GENERATED BY DEFAULT AS IDENTITY",
}
_CONSTRAINT_PREFIX = "CONSTRAINT"


def _quote_ident(name: str) -> str:
    """SQL-идентификатор в двойных кавычках; `"` удваивается.

    Снимок хранит имена lower-case (нормализация интроспектора S78), но рендер
    не доверяет источнику: кавычки/не-ASCII в имени не должны ломать DDL.
    """
    return '"' + name.replace('"', '""') + '"'


def comment_sha256(text: str) -> str:
    """sha256 точного текста source-комментария — пин политики подавления (BL-101)."""
    return sha256(text.encode("utf-8")).hexdigest()


@dataclass(slots=True)
class DdlRenderStats:
    """Аудит рендера DDL: сколько source-комментариев подавлено политикой.

    У индексатора нет Tracer (S90/R7): решение политики аудитируется полями
    строки `agent_source_suppressions` + этим счётчиком в выводе `index-knowledge`.
    """

    suppressed: int = 0


def _comment_lines(text: str | None, label: str) -> list[str]:
    """Многострочный комментарий/описание → `--`-строки; метка — у первой строки."""
    if not text:
        return []
    lines = text.splitlines() or [""]
    first = f"-- {label}: {lines[0]}".rstrip()
    return [first, *(f"-- {line}".rstrip() for line in lines[1:])]


def _comment_lines_with_policy(
    text: str | None,
    label: str,
    *,
    suppression: SourceSuppression | None,
    stats: DdlRenderStats | None,
) -> list[str]:
    """Комментарий источника с учётом политики BL-101 (описания не подавляются).

    Совпадение адреса и `content_sha256` — подавляем ровно этот текст; смена
    комментария источника снимает совпадение и возвращает fail-closed guard.
    """
    if text and suppression is not None and suppression.content_sha256 == comment_sha256(text):
        if stats is not None:
            stats.suppressed += 1
        return []
    return _comment_lines(text, label)


def _column_definition(column: SourceColumn) -> str:
    """`"col" тип [GENERATED …] [NOT NULL] [DEFAULT …]` — точность из снимка.

    S89/BL-100: `type_modifier` (v2) даёт тип с typmod (`numeric(12, 2)`);
    строки v1 без него рендерятся прежним `data_type` (аддитивность D-028).
    Identity-колонка — `GENERATED ALWAYS|BY DEFAULT AS IDENTITY`; DEFAULT у неё
    не рендерится (PostgreSQL его не допускает и в снимке не отдаёт).
    """
    parts = [_quote_ident(column.name), column.type_modifier or column.data_type]
    if column.is_identity:
        clause = _IDENTITY_CLAUSE_SQL.get(column.identity_generation or "")
        if clause is None:
            raise ValueError(
                f"колонка {column.name!r}: identity без формы генерации — дефект снимка"
            )
        parts.append(clause)
    if not column.is_nullable:
        parts.append("NOT NULL")
    if column.column_default and not column.is_identity:
        parts.append(f"DEFAULT {column.column_default}")
    return " ".join(parts)


def _key_constraint_definition(constraint: SourceConstraint) -> str | None:
    """PK/UNIQUE из ограничений снимка; FK/CHECK/прочие — None (не здесь)."""
    prefix = _KEY_CONSTRAINT_SQL.get(constraint.kind)
    if prefix is None or not constraint.columns:
        return None
    rendered = ", ".join(_quote_ident(column) for column in constraint.columns)
    return f"{prefix} ({rendered})"


def _check_constraint_definition(constraint: SourceConstraint) -> str | None:
    """CHECK-предикат снимка v2 (`pg_get_constraintdef`); в v1 его нет — None."""
    if constraint.kind != "c" or not constraint.definition:
        return None
    return f"{_CONSTRAINT_PREFIX} {_quote_ident(constraint.name)} {constraint.definition}"


def snapshot_ddl_documents(
    snapshot: SourceSnapshot,
    *,
    model_version: str,
    business_tables: Sequence[str],
    stats: DdlRenderStats | None = None,
) -> list[KnowledgeDocument]:
    """DDL бизнес-таблиц из текущего снимка каталога источника (S80/BL-067 2.5).

    Состав текста — R1 ARCH-GATE S80 + S89/§4a.13: заголовок, комментарий снимка
    и кураторское описание таблицы, `CREATE TABLE`, колонки по `ordinal_position`
    (`тип с typmod/NOT NULL/DEFAULT/identity` + комментарий/описание), PK/UNIQUE,
    CHECK-предикаты снимка v2. Строки старого снимка v1 (typmod/identity/CHECK
    не сохранены) рендерятся как раньше — аддитивность (D-028); потерянные знания
    для них возвращает сид `agent_source_descriptions` (ctrl_0006).

    FK-фрагменты не рендерятся: имена чужих таблиц в DDL — утечка вне прав (C1);
    семантику джойнов несёт relationship-док и граф связей (S07). Таблица без
    колонок — дефект стыка, а не «пустая таблица» (R6).

    S90/BL-101: source-комментарий, помеченный политикой `agent_source_suppressions`
    (адрес + `content_sha256`), не рендерится — guard `check_declared_references`
    остаётся fail-closed по умолчанию. Кураторские описания и CHECK-предикаты
    политика не покрывает; `stats` учитывает подавления для аудита индексации.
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
        lines += _comment_lines_with_policy(
            table.comment,
            "Комментарий",
            suppression=snapshot.suppression_for(table_name),
            stats=stats,
        )
        lines += _comment_lines(snapshot.description_for(table_name), "Описание")
        lines.append(f"CREATE TABLE {_quote_ident(table.name)} (")
        definitions: list[tuple[str, list[str]]] = []
        for column in sorted(table.columns, key=lambda item: item.ordinal_position):
            comments = _comment_lines_with_policy(
                column.comment,
                "Комментарий",
                suppression=snapshot.suppression_for(table_name, column.name),
                stats=stats,
            ) + _comment_lines(snapshot.description_for(table_name, column.name), "Описание")
            definitions.append((_column_definition(column), comments))
        key_constraints = sorted(table.constraints, key=lambda item: (item.kind, item.columns))
        for constraint in key_constraints:
            definition = _key_constraint_definition(constraint) or _check_constraint_definition(
                constraint
            )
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
                # BL-099(2): схема в адресации не участвует — инвариант «одна
                # схема источника» (ADR-013 §4a.6 R1) до multi-source routing;
                # при вводе `ds_id`/схемы формат `source_ref` получает ревизию
                # (upsert иначе молча перезапишет одноимённую таблицу).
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
        raise VectorStoreError(f"реестр связей недоступен: {shorten_message(str(exc))}") from exc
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
