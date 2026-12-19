# BL-107 — Не-ремонтные классы SQL-канала (`UNKNOWN`/`CONNECTION`) остаются ретраибельными

- **Статус:** закрыт 2026-12-19 (S11015/D-071)
- **Дата:** 2026-12-19
- **Сессия-источник:** S11008 (code-reviewer Minor-1)
- **Приоритет:** P3

## Что обнаружено

`application/services/react_tool_handlers.py` (`_sql_channel_failure`): классы
`SQLFailureClass.UNKNOWN` (например, неожиданный формат ответа `EXPLAIN` в
`parse_explain_estimate`) и `CONNECTION` (недоступность БД) возвращаются с
`retryable=True` и в `act` считаются SQL-попыткой ремонта. Модель такой сбой
исправить не может, а контракт S11008/D-068 формулирует «любая ошибка исполнения —
наблюдение для ремонта, кроме ACL/`PERMISSION_DENIED`/`READ_ONLY`», поэтому
поведение осознанно сохранено как есть.

## Почему вне скоупа S11008

S11008 следует действующему контракту `_execution_failure` (S11005): менять
семантику классов ошибок исполнения — отдельное решение с ревизией контракта
наблюдений/ретраев, а не побочная правка ревью-волны.

## Критерий закрытия

Явно решить (ADR-005/ADR-014 §4.5): считать ли `UNKNOWN`/`CONNECTION` (и для
`check_cost`, и для `execute_query`) non-retryable/не-SQL-попыткой либо оставить
ретраибельными; синхронные unit/scripted-тесты и docs (security/observability).

## Закрытие

Решено S11015/D-071 (canon-check architect, R1–R7): `CONNECTION` неретраибелен и не
считается SQL-попыткой для обоих инструментов (немедленный `degrade(technical)`,
`incomplete=False`, без `policy_denied`/ACL-событий); `UNKNOWN` остаётся
`retryable=True` как смешанный класс (`DataError` может зависеть от SQL);
`PERMISSION_DENIED`/`READ_ONLY` без изменений. Реализация: именованный
`_NON_REPAIRABLE_SQL_FAILURE_CLASSES` в `react_tool_handlers._sql_channel_failure`;
тесты handler/scripted обоих инструментов + фиксация ретраибельных классов; docs
синхронизированы (ADR-014 §4.5, security v2.17, observability v1.24, ARCHITECTURE,
DECISIONS D-071).
