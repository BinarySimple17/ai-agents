"""Порт `PermissionStore` — чтение карты прав из таблиц настроек (S05; S00 стык 3).

Имя — ruling R2 ARCH-GATE S05: НЕ `AccessPolicy` (ADR-005 резервирует его под
будущий policy-движок рубежа 5 — RLS/region). Читает `agent_user_roles` →
`agent_permissions` + счётчики `settings_version` под ролью `agent_planner`
(SELECT-гранты — миграция 0002:80-83; ruling R1 ARCH-GATE S05 — новых миграций
не нужно).

Формат прав — S00 контракт 3: `{tables: {table: [columns]}}` — единственный
источник для подграфа (S09), retrieval-фильтра (S06) и AST-валидатора (S11);
ключ — имя таблицы (как `agent_permissions.table_name`; публичная схема — мир
агента, deny-by-default). Колонки в БД — CSV-текст: нормализация на границе
адаптера (ruling R5, прецедент I4 S09), `'*'` остаётся литералом `'*'`
(разворот в конкретные колонки — DDL-интроспекция, зона S11/S09).

Ошибки стыка типизированы (прецедент `EdgeProposalError`): `RightsUnavailableError`
— сбой чтения (соединение/БД/повреждённые данные) → отказ, НЕ «пустые права = всё
разрешено» (S00 правило 8, fail-closed); нарушение контракта вызова — ValueError.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

# Ключи счётчиков settings_version, от которых зависят права (ruling R3 ARCH-GATE
# S05): правка строк прав инкрементирует 'permissions', выдача/отзыв роли —
# 'user_roles' (триггеры миграции 0001:173-177). Сверять ОБА: кэш по одному
# счётчику пропустил бы revoke роли ('user_roles') или выданные права
# ('permissions') — ровно ради этого кейса ADR-005 §4 вводил счётчики.
RIGHTS_VERSION_KEYS: tuple[str, ...] = ("permissions", "user_roles")

# Единственный data plane до волны 2 (R9, ADR-013 §4.1): routing по источникам не
# вводится — `ds_id` остаётся параметром с этим значением, не ветвлением в коде.
# Имя совпадает с сидом `agent_data_sources.ds_id` ('pg', миграция 0003:149-153);
# волна 2 (S74/S77) заменит константу реестром источников.
DEFAULT_DS_ID = "pg"


def require_default_ds_id(ds_id: str) -> None:
    """Отказ на чужой источник до волны 2 (R9): молча пустой мир хуже ошибки.

    Ruling R1 ARCH-GATE S71: адаптеры каталогов валидируют вход, а не отдают
    «все таблицы не существуют» (иначе — hallucination-циклы ретраев). Конвенция
    порта: нарушение контракта вызова — ValueError (не RightsUnavailableError:
    это ошибка конфигурации вызывающего, не сбой чтения).
    """
    if ds_id != DEFAULT_DS_ID:
        raise ValueError(
            f"ds_id={ds_id!r} не поддержан: единственный data plane — {DEFAULT_DS_ID!r} (R9)"
        )


class RightsUnavailableError(Exception):
    """Сбой чтения прав (соединение/БД/повреждённые данные): отказ, не «пустые права»."""


@dataclass(frozen=True, slots=True)
class UserRights:
    """Снапшот прав пользователя: роли + карта таблиц + версии настроек (кэш R3).

    `user_known=False` — user_id отсутствует в `agent_user_roles` (unknown →
    rejected-исход, решение принимает узел, ruling R6); «роли есть, прав нет» —
    `user_known=True` при пустой `tables` — легальный deny-по-умолчанию.
    """

    user_id: str
    user_known: bool
    roles: tuple[str, ...]
    # {table: (columns…)}, '*' литералом (R5); в state уходит списком (контракт 3)
    tables: Mapping[str, tuple[str, ...]]
    # {'permissions': n, 'user_roles': n} — сверка кэша на каждый запрос (R3)
    versions: Mapping[str, int]


@runtime_checkable
class PermissionStore(Protocol):
    """Чтение прав из таблиц настроек; соединение на вызов (права — на каждый запрос)."""

    def settings_versions(self) -> dict[str, int]:
        """Текущие счётчики `RIGHTS_VERSION_KEYS` (отсутствующая строка = 0)."""
        ...

    def fetch_rights(self, user_id: str) -> UserRights:
        """Роли + слияние прав по ролям + версии одним снапшотом (user_id непустой)."""
        ...

    def data_catalog(self, ds_id: str = DEFAULT_DS_ID) -> frozenset[str]:
        """Каталог мира агента: bare-имена таблиц `agent_data_sources` (SoT
        существования, BL-009) для источника `ds_id`. Различение исходов
        валидатора S11 (ADR-005 §4, plan правило 4): таблица вне каталога —
        «не существует» (hallucination, retry оправдан); в каталоге, но вне
        прав — «вне прав» (denied, degrade без retry). Грант SELECT
        agent_planner — миграция 0002:81; сбой чтения — `RightsUnavailableError`
        (fail-closed, не «пустой мир»). До волны 2 единственный легальный
        `ds_id` — `DEFAULT_DS_ID`; чужой — ValueError (R9: routing не введён).
        """
        ...
