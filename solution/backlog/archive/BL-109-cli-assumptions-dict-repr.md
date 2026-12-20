# BL-109 — CLI печатает `Допущение: {'source': ..., 'text': ...}` как dict-repr

- **Статус:** закрыт 2026-12-20 (S11017)
- **Дата:** 2026-12-19
- **Сессия-источник:** S11011
- **Приоритет:** P3

## Что обнаружено

На живом мини-прогоне целевого runtime (S11011, `.harness/eval/batch4/target-mini-eval-raw/q11.out`) CLI печатает строку:

```
Допущение: {'source': 'user_answer', 'text': 'Считать все заказы за ноябрь 2026 года независимо от статуса.'}
```

`interpret` кладёт в `final_answer["assumptions"]` типизированные dict-элементы (`application/services/react_solve_nodes.py::_assumptions_payload` → `{"source", "text"}`), а `composition/answer_contract.py::render_answer_lines` печатает каждый элемент через `str(note)`. В итоге пользователь видит Python-repr структуры вместо текста допущения (при этом JSON-контракт/`answer_contract` `_answer_payload` передаёт список без изменений — вероятно, для API формат объектов и задуман). mini_eval-парсер это переваривает (строка «Допущение:» — терминатор поля), но пользовательский CLI-вывод выглядит как отладочный.

## Почему вне скоупа сессии

Найдено при проверке mini_eval на фактическом stdout целевого runtime (Task 2 S11011); не влияет на eval-метрики, приёмку адаптера и baseline; строки/PII/секреты не утекают. Правка меняет пользовательский рендер/возможно контракт `answer_contract` и требует синхронных тестов CLI/API — отдельная задача.

## Закрытие (заполняется при закрытии)

Закрыт S11017: общий хелпер `composition/answer_contract.note_text` печатает `text` для dict-элемента `{"source", "text"}` и оставляет строки как есть; использован в CLI (`render_answer_lines`) и `frontend_view._texts`; JSON-контракт `final_answer["assumptions"]` не изменён. Тесты: `test_cli_renders_dict_assumption_text_and_json_contract_unchanged`, `test_answer_blocks_render_dict_assumptions_as_text`; `test_mini_eval` не затронут.
