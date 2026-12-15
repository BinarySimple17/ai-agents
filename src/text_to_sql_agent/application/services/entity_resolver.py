"""EntityResolver — явные сущности вопроса → разрешённые таблицы (S99042).

Чистая application-логика без IO/LLM/vector search: сопоставляет нормализованные
основы алиасов из каталога `agent_data_sources` с текстом вопроса. Нужен, когда
шумовой retrieval занимает top-8 и реальные таблицы-сущности вопроса не попадают
в кандидаты; шум при этом из поиска не исключается (D-026/D-040).

Права — deny-by-default: учитываются только таблицы из `allowed_tables`.
Порядок по ruling R6: сначала ACL, затем неоднозначность среди разрешённых.
При неоднозначности/превышении капа резолвер не угадывает (`tables=()`).
"""

from collections.abc import Mapping
from dataclasses import dataclass

from text_to_sql_agent.application.ports.permission_store import TableMetadata
from text_to_sql_agent.application.services.text_matching import normalize_matching_text

# Кап таблиц-сущностей: план ≤ 4 таблицы; 2 сущности оставляют место промежуточным
# таблицам пути (q6: customers + products → order_items/orders).
MAX_ENTITY_TABLES = 2
# Основы короче 3 символов дают ложные подстроки — игнорируются.
_MIN_ALIAS_CHARS = 3


@dataclass(frozen=True, slots=True)
class EntityResolution:
    """Результат резолва: разрешённые таблицы, сработавшие термины, флаг неоднозначности."""

    tables: tuple[str, ...]
    matched_terms: tuple[tuple[str, str], ...]
    ambiguous: bool = False


class EntityResolver:
    """Детерминированный резолвер явно упомянутых сущностей вопроса."""

    def resolve(
        self,
        question: str,
        *,
        allowed_tables: frozenset[str],
        metadata: Mapping[str, TableMetadata],
    ) -> EntityResolution:
        normalized_question = normalize_matching_text(question)
        if not normalized_question.strip() or not allowed_tables:
            return EntityResolution(tables=(), matched_terms=())

        # Сначала ACL: невидимая таблица не создаёт неоднозначности (R6).
        alias_to_tables: dict[str, set[str]] = {}
        for table in sorted(allowed_tables):
            meta = metadata.get(table)
            if meta is None:
                continue
            for raw_alias in meta.aliases:
                alias = normalize_matching_text(raw_alias).strip()
                if len(alias) < _MIN_ALIAS_CHARS:
                    continue
                alias_to_tables.setdefault(alias, set()).add(table)

        matched_by_table: dict[str, set[str]] = {}
        matched_tables: set[str] = set()
        shared_alias = False
        for alias, tables in alias_to_tables.items():
            if alias not in normalized_question:
                continue
            if len(tables) > 1:
                shared_alias = True
            for table in tables:
                matched_tables.add(table)
                matched_by_table.setdefault(table, set()).add(alias)

        matched_terms = tuple(
            sorted(
                (table, alias) for table, aliases in matched_by_table.items() for alias in aliases
            )
        )
        if not matched_tables:
            return EntityResolution(tables=(), matched_terms=())
        if shared_alias or len(matched_tables) > MAX_ENTITY_TABLES:
            return EntityResolution(tables=(), matched_terms=matched_terms, ambiguous=True)
        return EntityResolution(
            tables=tuple(sorted(matched_tables)),
            matched_terms=matched_terms,
        )
