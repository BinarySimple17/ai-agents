"""Порт `SchemaSnapshotStore` — текущий снимок business-схемы в control-БД (S11003).

Одна текущая запись на источник (ADR-014 §4.6.1(4)): `source_key` — `ds_id`
каталога `agent_data_sources` (`'pg'`), `schema_name` — `'public'`. История
снимков, reconciliation-классы и мультиисточники сознательно не заводятся
(вне минимального split-контура).

Чтение — под `agent_planner` (SELECT-грант control-миграции `ctrl_0002`),
запись — сервисным `POSTGRES_DSN` (`make ingest-schema`). Ошибка чтения/записи
— `RightsUnavailableError` (тот же тип стыка, что у каталога прав, fail-closed).
Снимок — один текущий на источник (S11003/S11014); форма `columns`:
`{"tables":[{"table", "description", "columns":[...]}]}`, `revision_hash`
покрывает и колоночные, и табличные описания.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

# Значения по умолчанию для единственного бизнес-источника стенда:
# `agent_data_sources.ds_id = 'pg'`, мир агента — публичная схема (control-baseline).
BUSINESS_SOURCE_KEY = "pg"
DEFAULT_SCHEMA_NAME = "public"
# Команда восстановления снимка/знаний/графа (S11014, R9): один литерал для
# freshness-сообщений и columns_catalog, чтобы подсказка не разъехалась.
SCHEMA_REFRESH_COMMAND = "make refresh-schema"

__all__ = [
    "BUSINESS_SOURCE_KEY",
    "DEFAULT_SCHEMA_NAME",
    "SCHEMA_REFRESH_COMMAND",
    "SchemaSnapshot",
    "SchemaSnapshotStore",
]


@dataclass(frozen=True, slots=True)
class SchemaSnapshot:
    """Текущий снимок схемы: ревизия, колонки JSONB, DDL и момент съёма."""

    source_key: str
    schema_name: str
    revision_hash: str
    columns: Mapping[str, Any]
    ddl: str
    taken_at: datetime | None = None


@runtime_checkable
class SchemaSnapshotStore(Protocol):
    """Хранилище текущего снимка схемы (одна строка на `source_key`)."""

    def current(self, source_key: str = BUSINESS_SOURCE_KEY) -> SchemaSnapshot | None:
        """Текущий снимок источника или `None`, если снимка ещё нет."""
        ...

    def upsert(self, snapshot: SchemaSnapshot) -> bool:
        """Атомарно записать снимок; `True` — вставлена/обновлена строка.

        `False` — строка уже имеет тот же `revision_hash` (идемпотентный повтор,
        `taken_at` не меняется).
        """
        ...
