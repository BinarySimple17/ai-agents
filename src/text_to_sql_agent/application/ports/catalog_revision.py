"""Порт `CatalogRevision` — ревизия (fingerprint) каталога мира агента (0.4, S47; R5/A′).

Ключ кэша каталога: A-lite фиксирует кэш колонок (`feat-025`) на ревизии из этого порта;
после split — ключ кэша вопросов по ревизии снапшота (ADR-013 §4.3, FR-13). Порт заведён
ДО A-lite (R6: «до A-lite — только пункт 0.4»), чтобы A-lite не зафиксировал неверный ключ
(alembic-вариант в плане — `docs/something.md` — не отражает GRANT-дрейфт).

Имя — без слова «schema_revision» (db-separation.md §7): alembic-семантика источника —
отвергнутый вариант B (alembic head требует GRANT на `alembic_version` и не видит
GRANT-дрейфт); имя `CatalogRevision` source-агностично и переживает смену семантики
в волне 2.

Контракт A′ до split (R5, поправка владельца 2026-12-01; §7 отчёта):
`md5(string_agg(table_name, column_name, ordinal_position, data_type ORDER BY table_name,
ordinal_position))` по `information_schema.columns` в скоупе мира (те же таблицы, что у
`data_catalog()`/`columns_catalog()` `PermissionStore`), выполняется ПОД РОЛЬЮ, которой
читается каталог (`agent_planner`), без дополнительных GRANT. Хэш — надмножество
содержимого кэша намеренно (`data_type`/`ordinal_position` сверх `table_name`/`column_name`:
тип и порядок колонки — тоже дрейф схемы; лишняя инвалидация безопасна — read-through).

Пин режима видимости (R5): хэш и каталог берутся из ОДНОГО режима видимости. Проба по
`pg_catalog` ЗАПРЕЩЕНА: `pg_catalog` не фильтруется привилегиями — GRANT-дрейфт меняет
кэш, но не хэш → тихий stale (поправка владельца к R5; ADR-013 §5 — «потеря сигнала
GRANT-дрейфа»). Пин — инвариант адаптера и configuration, не выбор вызывающего: параметра
режима в сигнатуре нет намеренно (canon-check S47, (в)); enforce — тест адаптера
«GRANT отозван → хэш изменился» (тест-лист A-lite).

Ошибки стыка: сбой пробы и 0 строк в скоупе — `RightsUnavailableError` (тот же тип, что у
чтения каталога — `permission_store.py`, не клон; fail-closed S00-8: «пустая ревизия =
каталог пуст» не бывает — это дефект стыка, не состояние мира); иных ошибок нет —
аргументов у `revision()` нет, `ValueError` не предусмотрен.

TTL — только ограничитель частоты пробы (вариант E, §7: не чаще раза в N секунд на
процесс), не механизм свежести: устаревание не принимается молча (fail-closed, R1 S33).

Двухфазная семантика (R5: «записать, не обнаруживать в волне 2»):
- до split (эта фаза): смена ревизии = инвалидация; перечитывание — ЖИВОГО каталога
  (свежо);
- после split (волна 2, BL-067): перечитывание — чтение СНИМКА, устаревшего по
  определению до следующего ingest; смена ревизии источника перечитыванием не лечится —
  волна 2 добавляет отдельный сигнал устаревания снимка (reconciliation) и расширяет
  контракт (ревизия снимка как ключ кэша + проба источника с компонентом привилегий
  `has_*_privilege`); метод `revision()` сохраняется — фейки и потребители не
  переписываются.

**Факт S11003 (целевая линия, split-минимум):** оба пути читают один и тот же срез
`information_schema.columns` по `public` под `AGENT_RO_DSN` (бизнес-кластер);
fingerprint — чистая функция `domain.schema_fingerprint` (sha256 канонизированных
кортежей, GRANT-дрейфт меняет видимый срез). Runtime не инвалидирует кэш, а сравнивает
живой fingerprint с `revision_hash` текущего снимка (`make refresh-schema`) и при
расхождении отказывает fail-closed (`SchemaFreshnessRunner`). `has_*_privilege`-проба
и reconciliation-классы MVP в минимальный контур не входят.
"""

from typing import Protocol, runtime_checkable

# Ошибка стыка — тот же тип, что у чтения прав/каталога: один класс на стык, S00-8;
# ре-экспорт, чтобы потребителю порта не требовался второй импорт.
from text_to_sql_agent.application.ports.permission_store import RightsUnavailableError

__all__ = ["CatalogRevision", "RightsUnavailableError"]


@runtime_checkable
class CatalogRevision(Protocol):
    """Ревизия каталога мира — ключ кэша каталога колонок (A-lite) и ревизии снимка (волна 2)."""

    def revision(self) -> str:
        """Обезличенный хэш-ключ содержимого каталога мира (скоуп `data_catalog()`).

        До split — A′: хэш `information_schema.columns` в скоупе под ролью каталога
        (тот же режим видимости, что у `columns_catalog`; GRANT-дрейфт меняет хэш).
        Сбой пробы — `RightsUnavailableError` (fail-closed). Для непустого мира ревизия —
        непустая строка; 0 строк в скоупе — `RightsUnavailableError`, НЕ `md5('')`:
        «пустая ревизия = каталог пуст» — дефект стыка (S00-8).
        """
        ...
