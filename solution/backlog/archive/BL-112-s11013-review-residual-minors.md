# BL-112 — Остаточные docstring/CSS-следы V5 и зарезервированные поля SSE после S11013

- **Статус:** закрыт 2026-12-20 (S11017)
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
  в белом списке `STEP_KEYS` (сейчас это мёртвые ключи: проекция их не читает;
  обратную совместимость обеспечивает схема OpenAPI). Удаление из контракта и
  `STEP_KEYS` — отдельное решение владельца (breaking для клиентов).
- `composition/run_events.py` — формула `max(m1_failures, sql_failures)`
  продублирована с `application/services/react_solve_nodes.py` (`max(...) + 1`);
  при изменении политики ролей может разъехаться — вынести общий хелпер/константу
  в `m1_policy.py` (отдельная кодовая правка с тестами).
- Примеры `StatusEvent`/`StepEvent`/`ResultEvent.route` в OpenAPI актуализированы
  в S11013 (`solve`/`reason`/target-маршрут); при следующем изменении контракта
  проверять, что в примерах нет удалённых V5-узлов.

## Почему вне скоупа сессии

Minor-долг: не влияет на runtime, безопасность, канон или приёмку S11013.

## Предлагаемое направление

Отдельная косметическая волна: актуализировать docstring `AgentState`,
вычистить мёртвый CSS; удалить deprecated-поля `tables`/`join_edges` из
`StepEvent`/`run_events` синхронно с openapi/observability по решению владельца.

## Закрытие (заполняется при закрытии)

Закрыт S11017 в согласованном объёме: docstring `AgentState` актуализирован (целевой `solve: SolveState`, V5-поля помечены историческими); мёртвые CSS-блоки `.chips`/`.tbl*`/`.rel-graph` удалены из `apps/frontend.py`; формула `max(m1_failures, sql_failures)` вынесена в `application/services/m1_policy.failed_attempts` и используется в `react_solve_nodes` и `composition/run_events` (параметризованный тест). Deprecated-поля `StepEvent.tables`/`join_edges` не удалялись (breaking для клиентов, нужно решение владельца) — вынесено в отдельную запись `solution/backlog/BL-115-step-event-deprecated-fields.md`.
