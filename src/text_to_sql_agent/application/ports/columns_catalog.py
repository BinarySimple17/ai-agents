"""Порт `ColumnsCatalog` — интроспекция фактических колонок мира (BL-067 0.3, S71).

Выделен из `PermissionStore` (ADR-013 §4.1, research `db-separation.md` H-1):
интроспекция живёт на data plane, права — на control plane; общий DSN до split
не повод держать метод в порту прав (граница «права ≠ интроспекция», ревью S67:
контракт проверять до объёма). Семантика метода перенесена без изменений — тот
же стык S33 R2, тот же `RightsUnavailableError`.

Фаза (S81/R3, волна 2.6): адаптер — `SnapshotCatalogCache` над снимком каталога
control plane (`agent_source_*`, S79); ключ кэша — ревизия снимка, контракт
потребителей не изменился (вариативность — за портом). Живой
`information_schema.columns` на data plane больше не читается: гранты планёра на
бизнес-таблицы отозваны (миграция business 2.6), интроспекция — под `agent_ro`.

`ds_id` — шов маршрутизации источников (ADR-011 §4.5): до волны 2 единственный
data plane (`DEFAULT_DS_ID`, R9) — адаптеры отвергают чужой источник ValueError,
а не отдают пустой каталог (`hallucination`-циклы). У метода два аргумента —
таблицы и источник, поэтому `ds_id` keyword-only: случайная перестановка была бы
ошибкой стыка. `data_catalog(ds_id)` — единственный аргумент, остаётся
позиционным (сестринский шов не «второй мир»).
"""

from typing import Protocol, runtime_checkable

# Ошибка стыка — тот же тип, что у чтения прав/каталога: один класс на стык, S00-8;
# ре-экспорт, чтобы потребителю порта не требовался второй импорт (прецедент
# catalog_revision.py). Константа источника — та же, что у `data_catalog` (R9).
from text_to_sql_agent.application.ports.permission_store import (
    DEFAULT_DS_ID,
    RightsUnavailableError,
)

__all__ = ["ColumnsCatalog", "ColumnsCatalogProvider", "DEFAULT_DS_ID", "RightsUnavailableError"]


@runtime_checkable
class ColumnsCatalog(Protocol):
    """Фактические колонки таблиц мира под ролью каталога (data plane)."""

    def columns_catalog(
        self, tables: frozenset[str], *, ds_id: str = DEFAULT_DS_ID
    ) -> dict[str, frozenset[str]]:
        """Фактические колонки запрошенных таблиц источника `ds_id`.

        Ключ — bare-имя таблицы, значения — нижний регистр (как в IR валидатора).
        Таблица без видимых планировщику колонок (GRANT-дрейф: есть в
        `agent_data_sources`/правах, но без GRANT SELECT) — ОТСУТСТВУЕТ в
        результате: вызывающий трактует отсутствие записи для '*'-таблицы как
        дефект стыка (fail-closed, ruling R1 S33 — не «пустая таблица», не
        «пустые права»). Пустой `tables` — пустой результат без соединения
        (нет '*'-прав — интроспекция не нужна). Сбой чтения —
        `RightsUnavailableError` (fail-closed). Чужой `ds_id` — ValueError
        (R9: routing не введён).
        """
        ...


@runtime_checkable
class ColumnsCatalogProvider(Protocol):
    """Форма шва узла validate_sql: bound-метод порта (или лямбда теста).

    Отдельный Protocol, а не `Callable[..., ...]`: дрейф формы вызова
    (позиционный `ds_id` вместо keyword) ловится статически — узел вызывает
    ровно так, как объявляет порт.
    """

    def __call__(
        self, tables: frozenset[str], *, ds_id: str = DEFAULT_DS_ID
    ) -> dict[str, frozenset[str]]: ...
