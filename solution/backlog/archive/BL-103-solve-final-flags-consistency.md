# BL-103 — S11004 review minor: согласованность флагов `SolveFinal`

- **Статус:** **закрыт 2026-12-18 (S11005)**
- **Дата:** 2026-12-18
- **Сессия-источник:** S11004 (ревью `code-reviewer`, диапазон `2a92835..599c51b`, Minor-4)
- **Сессия-закрытие:** S11005
- **Приоритет:** P3

## Что обнаружено

`SolveFinal` (`domain/solve.py`) не проверяет согласованность `incomplete`/
`truncated` с `row_count`/`sql` (например, `incomplete=True` при отсутствии
SQL/результата или `truncated=True` при `row_count is None`). Ограничение длины
`sql` (`MAX_SOLVE_SQL_CHARS`) закрыто в S11004; инварианты флагов требуют
уточнения вместе с кодовым гейтом `finish` (S11005), где определяется, какие
артефакты обязательны при `incomplete`/`truncated`.

## Почему вне скоупа S11004

Контракт VO в S11004 вводится до обработчиков/гейта `finish` (S11005); жёсткие
инварианты без семантики гейта рискуют заблокировать легальные сценарии.
Minor не влияет на безопасность/исполнение — `SolveFinal` пока не подключён к
рантайму.

## Критерий закрытия

В S11005 (гейт `finish`) зафиксированы инварианты флагов `SolveFinal` и
добавлены валидаторы/тесты, либо явно решено, что согласованность проверяет
гейт `finish`, и VO остаётся свободным набором фактов.

## Закрытие (заполняется при закрытии)

Решено в S11005: `SolveFinal` получил `model_validator` `_flags_consistent` —
`truncated=True`/`incomplete=True` требуют `sql` и `row_count` (флаги неполноты
— факты исполненного запроса). Кодовый гейт `finish` строит `SolveFinal` из
`SolveExecution` (`incomplete=execution.truncated`, `sql=validated_sql`,
`row_count` результата), поэтому согласованность обеспечивается и на уровне VO,
и в гейте. Регрессионные тесты: `test_react_tools.py::TestReviewRegressions::test_finish_flags_consistency_validator`,
`TestFinishGate`, `test_react_solve_fsm.py::test_truncated_execution_result_propagates_flags_to_final`.
