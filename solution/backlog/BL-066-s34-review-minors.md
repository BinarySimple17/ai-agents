# BL-066 — Minor-находки ревью S34 (5 шт., ревью-1 2026-11-28)

- **Статус:** закрыт (S67)
- **Дата:** 2026-11-28
- **Сессия-источник:** S34 (ревью-1)
- **Приоритет:** P3
- **Назначение:** ближайшая сессия diagnose/plan_joins (все 5 пунктов подтверждены живыми в триаже 2026-12-05)

Ревью-1 S34 (диапазон 781af17..db2b6ea): 0 Critical, Important 1–3 закрыты fix-волной
(тест ветки repeat, тест TRANSITION_FLAGS, выравнивание анти-повтора с каноном); Minor'ы —
в беклог по AGENTS.md End of Session.

1. **Нормализация plan_tables до bare-имён** (diagnose_error_node `_plan_tables` ~:77):
   классификатор трактует `plan_tables` как bare, но не нормализует (`_bare_name`);
   при schema-qualified скелете «таблица из плана» станет «вне плана» → лишний replan.
   Сейчас недостижимо (план несёт bare-имена); чинить: `_bare_name` в `_plan_tables`.
2. **Regex PG «column "x" of relation "y" does not exist»** (diagnose_error_service ~:226):
   типовая форма PG не распознаётся (fail-closed — просто нет replan, фактура теряется);
   чинить: дополнительная альтернатива в `_PG_COLUMN_MISSING_RE` + тест-кейс.
3. **Дубль шаблона отказа** (plan_joins_node `_PLAN_REPEAT_MESSAGE` ~:61 vs
   domain/degradation `_PLAN_EXHAUSTED_TEMPLATE`): на degrade-пути пользователь видит
   шаблон домена — node-текст по сути внутреннее сообщение трейса; чинить: один шаблон
   в domain или комментарий-маркер.
4. **Дубль хелпера rel_id-набора** (plan_joins_node `_plan_rel_ids` ~:93 vs
   plan_joins_service `_failed_rel_ids` ~:204): одна логика в двух модулях одного слоя;
   чинить: один хелпер (на JoinPlan или рядом).
5. **Формулировка «объект в таблицах плана — ошибка генератора (retry как раньше)»**
   (diagnose_error_service ~:328 + state-agent :148 + FIX-020): правило вызывается только
   при `attempts ≥ MAX_ATTEMPTS` — ретрая уже не будет, исход «degrade как раньше»;
   чинить: «перепланирование не назначается (исход прежний)».

## Закрытие (заполняется при закрытии)

Закрыто в S67, все 5 пунктов:

1. **Bare-нормализация `plan_tables`:** `_bare_name` стал публичным `bare_name`
   (один источник с сервисом), `_plan_tables` нормализует элементы плана;
   schema-qualified скелет больше не даёт ложное перепланирование. Тест
   `test_node_schema_qualified_plan_table_is_not_outside_plan` — bite доказан
   (на до-фиксовом коде red: `retry_plan_joins` выставлялся).
2. **PG-форма с `of relation`:** `_PG_COLUMN_MISSING_RE` принимает
   `column "x" of relation "y" does not exist`; в `extract_missing_object`
   колонка проверяется раньше relation — иначе relation-фраза перехватывала
   и объект терялся. Кейсы в `test_extract_missing_object_from_pg_detail` —
   bite доказан (на до-фиксовом red).
3. **Дубль шаблона отказа:** `_PLAN_REPEAT_MESSAGE` остаётся текстом
   error-канала (достигает `result.error.message` — сводить «поле vs канал» —
   BL-074, отложен); комментарий-маркер фиксирует канонический user-facing
   шаблон `domain.degradation._PLAN_EXHAUSTED_TEMPLATE` (дубль осознан —
   BL допускает маркер вместо слияния; формулировка уточнена ревью S67).
4. **Дубль rel_id-хелпера:** один `domain.join_plan.plan_rel_ids`; узел
   plan_joins и сервис (`_failed_rel_ids` → делегирование) используют его;
   тест `test_plan_rel_ids_single_source_for_state_and_retry_context` (битые
   входы — пустое множество). `lint-imports` зелёный (границы слоёв целы).
5. **Формулировка:** «объект в таблицах плана — перепланирование не
   назначается (исход прежний)» — reason в `_classify_missing_object`,
   docstring, комментарий узла; синхронизированы `docs/diagrams/state-agent.md`
   и уточнение в FIX-020 («попытки исчерпаны»). `grep "retry как сейчас"` пуст.

`make check` зелёный; lint-imports 10/0; ritual self-test 38.
