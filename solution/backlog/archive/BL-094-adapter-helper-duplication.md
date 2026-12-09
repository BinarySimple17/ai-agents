# BL-094 — Дублирование инфра-хелперов адаптеров persistence

- **Статус:** закрыт (2026-12-09, S87: `infrastructure/errors.py` — единый `shorten_message`; таймаут — из порта `sql_executor`)
- **Дата:** 2026-12-06
- **Сессия-источник:** S71 (canon-check архитектора, «Отложено»)
- **Приоритет:** P3
- **Назначение:** при появлении третьего-четвёртого адаптера одного стыка или выносе persistence-хелперов в общий модуль

## Что обнаружено

В `infrastructure/persistence/` уже три адаптера держат копию `_CONNECT_TIMEOUT_S = 10`
и `_shorten()`: `pg_permission_store.py`, `pg_catalog_revision.py` и новый
`pg_columns_catalog.py` (S71). Комментарий «slow-фейл лучше висячего соединения»
и форматирование ошибок продублированы.

## Предлагаемое направление

Вынести таймаут и `_shorten` в общий модуль persistence (например,
`infrastructure/persistence/_pg_common.py`) либо в константу рядом с `RightsUnavailableError`
порта. Не блокирует волны BL-067: поведение копий идентично, риск — расхождение
при будущей правке одной из копий.

## Почему вне скоупа S71

S71 меняет контракты портов каталога (0.2/0.3); рефакторинг общих хелперов расширил бы
диффузный радиус без изменения поведения. Прецедент: S70 сознательно оставил дубль
DRY-кандидатом, чтобы не смешивать антисцепку со стилевой чисткой.

## Закрытие

S87. К моменту закрытия копий стало не три, а четыре: `_shorten` в
`edge_proposal_store`, `postgres_executor`, `neo4j_graph_store` + `shorten_error_message`
в `memory/errors.py` (везде 300 символов, одинаковое тело). Новый общий модуль
`infrastructure/errors.py`: `MESSAGE_MAX_CHARS` + `shorten_message`; четыре копии и
`memory/errors.py` удалены, импорты переведены (pgvector_store, knowledge_sources).
Тест `test_infra_errors.py` (пробелы, граница, усечение с многоточием).

`_CONNECT_TIMEOUT_S = 10` в `edge_proposal_store`/`pg_permission_store` новой
абстракции не требовал: он дублировал существующий `CONNECT_TIMEOUT_S = 10` порта
`application/ports/sql_executor` — адаптеры импортируют его оттуда (единый источник).

Проверки: `ruff check` + `lint-imports` (10 contracts kept) + targeted unit 70 passed.
