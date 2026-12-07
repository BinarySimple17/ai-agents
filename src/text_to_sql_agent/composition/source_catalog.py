"""Скоуп снимка каталога источника (S78/BL-067 2.2): реестр → группы, канал → DSN.

Рулинги R2/R3 ARCH-GATE S78:

- скоуп — реестр `agent_data_sources` (таблица, схема, канал), группировка по
  `(conn_ref, schema_name)`; схема — декларация источника, `Settings.world_schema`
  её не подменяет (расхождение — сигнал reconciliation S82);
- `conn_ref` резолвится только здесь, по явному allowlist полей Settings;
  `POSTGRES_DSN` (сервисный DSN не интроспектирует) и `AGENT_PLANNER_DSN`
  (control plane в split — не цель источника) в allowlist не входят; неизвестное
  имя — `UnknownConnectionRefError`, не «попробуем DSN по умолчанию»;
- роль интроспекции — канал каталога (S75/R1), не `agent_ro` пользовательского
  SQL: объявленный data-plane канал подтверждает источник, credentials чтения
  каталога — каталог. Эквивалентность endpoint'ов держит model_validator
  `Settings` (S72/ADR-013 §4a.1) — здесь не дублируется.
"""

from dataclasses import dataclass

from text_to_sql_agent.application.ports.permission_store import (
    DEFAULT_DS_ID,
    EmptySourceScopeError,
    PermissionStore,
)
from text_to_sql_agent.config.settings import Settings

# Каналы, которыми разрешено объявлять источник (R3): до появления внешних
# источников (ADR-011 §4.5) физика одна — data plane; имя канала — декларация.
INTROSPECTION_CONN_REFS = frozenset({"AGENT_RO_DSN", "AGENT_CATALOG_DSN"})


class UnknownConnectionRefError(ValueError):
    """`conn_ref` вне allowlist — отказ, не подстановка «похожего» DSN (R3)."""


@dataclass(frozen=True, slots=True)
class SourceScope:
    """Скоуп интроспекции: канал, схема-декларация, таблицы объявленного мира."""

    conn_ref: str
    schema_name: str
    tables: frozenset[str]


def catalog_channel_dsn(settings: Settings) -> str:
    """DSN канала каталога: split — `AGENT_CATALOG_DSN`, single — planner (S75/R1)."""
    return (
        settings.agent_catalog_dsn.get_secret_value().strip()
        or settings.agent_planner_dsn.get_secret_value()
    )


def resolve_introspection_dsn(conn_ref: str, settings: Settings) -> str:
    """`conn_ref` → DSN интроспекции (R3): allowlist-членство + пин роли каталога.

    Имя канала из реестра — декларация источника, а не выбор роли: строка реестра
    не перенаправляет DSN (allowlist — проверка членства, не резолв имени в
    произвольную переменную). В split `agent_ro` и planner@business смотрят в
    один инстанс, но интроспекция выполняется под ролью каталога — ADR-013 §4a.1
    (один data plane, R9). Срок действия пина — до 2.5; в S81 (отзыв грантов
    планёра, 2.6) роль интроспекции и смысл дрейфа R4 переподтверждаются.
    DSN — секрет: в тексты ошибок и события не попадает.
    """
    if conn_ref not in INTROSPECTION_CONN_REFS:
        raise UnknownConnectionRefError(
            f"conn_ref={conn_ref!r} вне allowlist {sorted(INTROSPECTION_CONN_REFS)} (S78/R3)"
        )
    return catalog_channel_dsn(settings)


def declared_scopes(
    store: PermissionStore, settings: Settings, *, ds_id: str = DEFAULT_DS_ID
) -> tuple[SourceScope, ...]:
    """Сгруппировать реестр по `(conn_ref, schema_name)` и проверить каналы (R2/R3).

    Пустой реестр — `EmptySourceScopeError`: пустой allowlist не «пустой мир».
    Неизвестный `conn_ref` — отказ до соединения с источником (fail-closed).
    Порядок групп стабилен (`conn_ref`, затем схема) — снимок и тесты не зависят
    от порядка строк реестра.
    """
    groups: dict[tuple[str, str], set[str]] = {}
    for declaration in store.data_sources(ds_id):
        table = declaration.table_name.strip().lower()
        schema = declaration.schema_name.strip().lower()
        ref = declaration.conn_ref.strip()
        if not table:
            continue
        groups.setdefault((ref, schema), set()).add(table)
    if not groups:
        raise EmptySourceScopeError("реестр agent_data_sources пуст — снимок не строится (R2)")
    for ref in {ref for ref, _ in groups}:
        resolve_introspection_dsn(ref, settings)
    return tuple(
        SourceScope(conn_ref=ref, schema_name=schema, tables=frozenset(tables))
        for (ref, schema), tables in sorted(groups.items())
    )
