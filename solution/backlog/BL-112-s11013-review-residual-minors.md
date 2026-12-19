# BL-112 — Остаточные docstring/CSS-следы V5 и зарезервированные поля SSE после S11013

- **Статус:** открыт
- **Дата:** 2026-12-19
- **Сессия-источник:** S11013 (повторное ревью fix-волны, Minor)
- **Приоритет:** P3

## Что обнаружено

- `src/text_to_sql_agent/domain/entities.py` — docstring `AgentState` всё ещё
  описывает V5-поля и узлы (`generate_sql`, `diagnose_error`, `interpret_result`,
  `build_skeleton`), хотя актуальный контур — `solve: SolveState` и совместимые
  поля; часть комментариев относится к удалённому pipeline.
- `src/apps/frontend.py` — после удаления мёртвых панелей «Таблицы»/«Связи»
  остались неиспользуемые CSS-блоки `.chips` / `.rel-graph` / `.tbl-*`.
- `docs/api/agent-api-v1.openapi.yaml` — `StepEvent` по-прежнему декларирует
  `tables`/`join_edges`; целевые события их не эмитят (панели удалены), поля
  помечены `deprecated: true` в v1.4.1, а `composition/run_events.py` держит их
  в белом списке для совместимости. Удаление из контракта — отдельное решение
  владельца (breaking для клиентов).

## Почему вне скоупа сессии

Minor-долг: не влияет на runtime, безопасность, канон или приёмку S11013.

## Предлагаемое направление

Отдельная косметическая волна: актуализировать docstring `AgentState`,
вычистить мёртвый CSS; удалить deprecated-поля `tables`/`join_edges` из
`StepEvent`/`run_events` синхронно с openapi/observability по решению владельца.

## Закрытие (заполняется при закрытии)

[отдельная косметическая волна / решение владельца по StepEvent]
