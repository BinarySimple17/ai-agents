"""Общий CSV-кодек колонок прав (S11027, ADR-015 v1.1 §4 п.9).

Тело `_normalize_columns` перенесено без изменения семантики из
`pg_permission_store.py` (единственный парсер CSV-текста `agent_permissions.columns`,
BL-014/BL-029). `pg_permission_store.py` оставляет реэкспорт `_normalize_columns`;
админ-путь использует ту же нормализацию и одну каноническую сериализацию
(`("*",) → "*"`, иначе `",".join(cols)`).

Слой: `infrastructure` (граница БД); `application` получает функции через
composition-инъекцию и не импортирует infrastructure напрямую.
"""

from __future__ import annotations

from text_to_sql_agent.application.ports.permission_store import RightsUnavailableError


def _normalize_columns(raw: str, table_name: str) -> tuple[str, ...]:
    """CSV-текст БД → кортеж колонок; '*' литералом (ruling R5, прецедент I4 S09)."""
    stripped = raw.strip()
    if not stripped:
        raise RightsUnavailableError(
            f"agent_permissions.columns пуст для '{table_name}' — отказ, не угадывание"
        )
    columns: list[str] = []
    for entry in stripped.split(","):
        name = entry.strip()
        if not name:
            raise RightsUnavailableError(
                f"agent_permissions.columns повреждён для '{table_name}' — отказ, не сужение"
            )
        columns.append(name)
    if "*" in columns:  # '*' = вся таблица — сильнее любого списка колонок
        return ("*",)
    return tuple(dict.fromkeys(columns))  # дедупликация с сохранением порядка


def serialize_columns(columns: tuple[str, ...]) -> str:
    """Канонический CSV-текст для записи `agent_permissions.columns`."""
    if columns == ("*",):
        return "*"
    return ",".join(columns)


__all__ = ["_normalize_columns", "serialize_columns"]
