# BL-110 — Minor-долг ревью S11012: probe payload, wide-rows, LEFT JOIN hint

- **Статус:** открыт
- **Дата:** 2026-12-19
- **Сессия-источник:** S11012
- **Приоритет:** P3

## Что обнаружено

Ревью `a4eed8c..d2b7057` (Important 5 закрыты fix-wave) оставило Minor-пункты:

1. `execute_query(mode=probe)` дублирует план/рёбра в payload: `plan` (сырой `JoinPlan`) и
   `query_plan` (`tables`/`join_edges`/`mandatory_predicates`) — риск обрезки наблюдения по
   `MAX_OBSERVATION_PAYLOAD_CHARS=4000` на широких строках/планах; тест wide-rows на
   `ToolObservation.truncated` не добавлен.
2. `_join_hint` в ошибке скелета покрыт тестом только для `INNER JOIN`; нет кейса `LEFT JOIN`
   и составных/нескольких пар ON (поведение доменно уже есть, тест-пин отсутствует).
3. `test_probe_returns_compact_sample...` пинует `PROBE_SAMPLE_ROWS=MAX_COMPACT_ROWS` (исправлено
   в fix-wave), но нагрузочный кейс на границу 4000 символов остаётся открытым.

## Почему вне скоупа сессии

Minor-находки не блокируют приёмку S11012 и не меняют контракты безопасности; требуют
отдельного решения по формату наблюдения (убрать дубль `plan`/`query_plan` или ограничить) и
дополнительных тестов. Закрыть в S11013/отдельной задаче с синхронным docs.

## Закрытие (заполняется при закрытии)

[убрать/ограничить дубль в probe payload, добавить wide-rows тест и LEFT JOIN hint тест]
