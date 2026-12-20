# BL-110 — Minor-долг ревью S11012: probe payload, wide-rows, LEFT JOIN hint

- **Статус:** закрыт 2026-12-20 (S11017)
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
4. `safe_text._GLUED_TEXT_RE` после fix-wave разделяет только «цифра+заглавное русское слово»
   (`45Итого`), поэтому английские склеенные токены вида `45Total`/`117Orders` остаются слитыми;
   можно расширить lookahead до `(?:[А-ЯЁ][а-яё]{2,}|[A-Z][a-z]{2,})` с сохранением `B2B`/`KPI2024`
   и тестом `45Total → 45 Total` (Minor ре-ревью S11012).

## Почему вне скоупа сессии

Minor-находки не блокируют приёмку S11012 и не меняют контракты безопасности; требуют
отдельного решения по формату наблюдения (убрать дубль `plan`/`query_plan` или ограничить) и
дополнительных тестов. Закрыть в S11013/отдельной задаче с синхронным docs.

## Закрытие (заполняется при закрытии)

Закрыт S11017: из payload `validate_sql` и `execute_query` (probe/final) убран дублирующий сырой `plan`, единственный источник плана — компактный `query_plan` (`tables`/`join_edges`/`mandatory_predicates`); wide-rows тест `test_probe_wide_rows_marks_observation_truncated_within_limit` пинует `ToolObservation.truncated` и лимит `MAX_OBSERVATION_PAYLOAD_CHARS`; добавлены тесты `_join_hint` для LEFT JOIN и составных/нескольких ON-пар; `safe_text._GLUED_TEXT_RE` разделяет `45Total`/`117Orders`, сохраняя `B2B`/`KPI2024`/`events2024` (`test_safe_text`).
