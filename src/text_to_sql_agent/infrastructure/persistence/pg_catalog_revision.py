"""Адаптер A′ порта `CatalogRevision` — fingerprint каталога мира (BL-067 0.4, S70).

Порт заведён S47 (`application/ports/catalog_revision.py`); здесь — исполнение
контракта A′ (ADR-013 §4.3, R5): `md5(string_agg(...))` по `information_schema.columns`
в скоупе `data_catalog(ds_id)` — тех же таблицах `agent_data_sources`, что читают
`PgPermissionStore.data_catalog()`, а колонки — `PgColumnsCatalog.columns_catalog()`
(с S71 — отдельные порты; источник и схема — общие параметры).

Пин режима видимости (R5) — инвариант адаптера, не выбор вызывающего:
- соединение идёт под ролью каталога (`agent_planner`, тот же DSN, что у
  `PgPermissionStore` в composition);
- фильтр схемы — SQL-параметр `world_schema` из Settings (то же значение, что
  у прав/каталога колонок);
- `pg_catalog` НЕ используется: он не фильтруется привилегиями, и GRANT-дрейф
  менял бы кэш, но не хэш → тихий stale (R5; ADR-013 §5).

Хэш — надмножество содержимого кэша намеренно: `ordinal_position`/`data_type`
сверх имён колонок (лишняя инвалидация безопасна — read-through). Кэша и TTL
в адаптере нет: A-lite/снимок — волна 2 (план §4); вызов — проба на '*'-визит
валидатора, как и чтение каталога колонок.

Ошибки стыка: сбой пробы и 0 строк в скоупе — `RightsUnavailableError` (тот же
тип, что у чтения каталога; fail-closed S00-8: «пустая ревизия = каталог пуст»
не бывает — это дефект стыка, не состояние мира), не `md5('')`.
"""

import psycopg

from text_to_sql_agent.application.ports.catalog_revision import RightsUnavailableError
from text_to_sql_agent.application.ports.permission_store import (
    DEFAULT_DS_ID,
    require_default_ds_id,
)
from text_to_sql_agent.domain.sql_validation import PUBLIC_SCHEMA

_CONNECT_TIMEOUT_S = 10  # slow-фейл пробы лучше висячего соединения (S00 правило 9)

# Скоуп — data_catalog(ds_id): таблицы agent_data_sources выбранного источника;
# схема и источник — SQL-параметры (Settings/конструктор). Порядок агрегата
# детерминирован (таблица, ordinal_position) — иначе хэш «дрожал» бы от плана
# запроса. IN-подзапрос (не JOIN) сохраняет семантику «скоуп каталога»: таблица
# без записи в agent_data_sources — вне мира и в ревизию не входит. Фильтр ds_id
# (canon-check S71) держит пин R5/D-050(4): хэш и каталог — из ОДНОГО скоупа.
_REVISION_SQL = (
    "SELECT md5(string_agg("
    "c.table_name || '|' || c.column_name || '|' || "
    "c.ordinal_position::text || '|' || c.data_type, "
    "E'\\n' ORDER BY c.table_name, c.ordinal_position)) "
    "FROM information_schema.columns c "
    "WHERE c.table_schema = %s "
    "AND c.table_name IN ("
    "SELECT s.table_name FROM agent_data_sources s WHERE s.ds_id = %s)"
)


def _shorten(message: object) -> str:
    return " ".join(str(message).split())


class PgCatalogRevision:
    """Ревизия каталога мира из `information_schema.columns` под ролью каталога."""

    def __init__(
        self,
        planner_dsn: str,
        *,
        world_schema: str = PUBLIC_SCHEMA,
        ds_id: str = DEFAULT_DS_ID,
    ) -> None:
        # Чужой источник — отказ сборки (R1 ARCH-GATE S71/R9), не пустая ревизия:
        # до волны 2 единственный data plane, повторяем валидацию data_catalog.
        require_default_ds_id(ds_id)
        self._planner_dsn = planner_dsn
        self._world_schema = world_schema
        self._ds_id = ds_id

    def revision(self) -> str:
        """Хэш видимого планировщику среза колонок; пустой срез — отказ (S00-8)."""
        try:
            with psycopg.connect(self._planner_dsn, connect_timeout=_CONNECT_TIMEOUT_S) as conn:
                row = conn.execute(_REVISION_SQL, (self._world_schema, self._ds_id)).fetchone()
        except psycopg.Error as exc:
            raise RightsUnavailableError(f"ревизия каталога недоступна: {_shorten(exc)}") from exc
        digest = row[0] if row is not None else None
        if digest is None or not str(digest).strip():
            raise RightsUnavailableError(
                "information_schema.columns не отдал ни одной колонки в скоупе каталога — "
                "дефект стыка (S00-8), не пустой мир"
            )
        return str(digest)
