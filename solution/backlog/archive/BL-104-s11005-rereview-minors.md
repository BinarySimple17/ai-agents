# BL-104 — Minor повторного ревью S11005 (тесты, общий валидатор снимка, embed-лимит)

- **Статус:** закрыт (2026-12-19)
- **Дата:** 2026-12-18
- **Сессия-источник:** S11005 (повторное ревью `code-reviewer` fix-волны, диапазон `fe8756c..aba6d5f`, вердикт «Ready to merge? Yes», 5 Minor)
- **Приоритет:** P3

## Что обнаружено

1. `src/tests/unit/test_react_solve_fsm.py:491-492`: проверка `assert '\\"artifact\\"' not in serialized_history` всегда истинна (в обычном `json.dumps` нет экранированных кавычек у ключей); не подтверждает `exclude=True`. Проверять `'"artifact"' not in serialized_history` или `"artifact" not in item.model_dump()`.
2. `src/text_to_sql_agent/application/services/react_solve_nodes.py:475-505`: ветки `invalid_artifact`/`invalid_final` (успешное наблюдение `ok=True` без типизированного артефакта/финала → `DEGRADE`) не покрыты тестами; будущий обработчик без канала уйдёт в degrade без регрессионного теста.
3. `src/tests/unit/test_react_tools.py:815`: тест переставленной звезды не проверяет отказ пути через уже введённую таблицу — `FakeGraphStore` не возвращает multi-hop путь `customers→orders→order_items`, срабатывает fallback `source=orders`; нужно покрыть условие `any(table in seen for table in tables[1:-1])`.
4. `src/text_to_sql_agent/application/services/react_tool_handlers.py:169` и `src/text_to_sql_agent/infrastructure/persistence/pg_permission_store.py:106`: два независимых разбора формы JSONB снимка (`_snapshot_tables` и `_snapshot_columns`), уже слегка разошедшихся (пустое имя колонки: отказ в handler’е vs игнорирование в permission store) — единый валидатор формы уберёт дрейф.
5. `docs/observability.md:3`: «отдельный лимит — бэклог» по стоимости/счётчику `embed` в `search_knowledge` не имел записи BL; теперь это BL-104 (отдельный лимит/учёт стоимости эмбеддингов — при проектировании бюджета эмбеддингов).

## Почему вне скоупа S11005

Повторное ревью fix-волны пришло после закрытия сессии; находки — Minor (не блокируют merge/приёмку), Critical/Important отсутствуют. Код fix-волны `aba6d5f` заморожен в закрытии `fd87986`.

## Критерий закрытия

Тесты из п.1–3 усилены и зелёные; разбор формы снимка унифицирован (п.4) — либо явное решение о допустимости расхождения; учёт/лимит стоимости embed (п.5) оформлен решением или отдельным лимитом.

## Закрытие

2026-12-19, волна `harness/backlog-minors-100-104-106`:
- п.1 — `test_react_solve_fsm.py`: проверка `exclude=True` через отсутствие ключей `artifact`/`final` в `model_dump()` каждого наблюдения (тавтологичная проверка экранированных кавычек убрана);
- п.2 — регрессионные тесты `test_validate_success_without_typed_artifact_degrades`, `test_finish_success_without_typed_final_degrades` (успешное наблюдение без типизированного канала → `degrade`);
- п.3 — `test_reordered_star_skips_path_through_already_seen_table`: граф отдаёт двухшаговый путь `customers→orders→order_items`, промежуточный `orders` уже в `seen` — путь отбрасывается, план строится от `orders`;
- п.4 — единый валидатор формы JSONB-снимка `parse_snapshot_tables` (`application/ports/schema_snapshot.py`) используется и `react_tool_handlers._snapshot_tables`, и `pg_permission_store._snapshot_columns`; пустое имя колонки теперь fail-closed в обоих; тесты `test_parse_snapshot_tables_validates_shape_fail_closed`, `test_permission_store_snapshot_columns_empty_column_name_fails_closed`;
- п.5 — решение D-066 (`DECISIONS.md`): стоимость/учёт `embed` в `search_knowledge` остаётся на стороне провайдера эмбеддингов (D-025) и не входит в `SolveCounters.llm_calls`/₽-бюджет solve; отдельный лимит embed-вызовов не вводится до появления тарификации/учёта на стороне шлюза (пересмотр — при бюджетировании эмбеддингов); `observability.md` синхронизирован.