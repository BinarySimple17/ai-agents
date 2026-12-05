# BL-089 — Валидатор не проверяет полноту GROUP BY (неагрегированная колонка при агрегате)

- **Статус:** открыт
- **Дата:** 2026-12-05
- **Сессия-источник:** S62 (живой q09, Layer 3); впервые замечено в S61 (q16)
- **Приоритет:** P2 (SQL невалиден для PostgreSQL — доходит до execute и падает там)
- **Назначение:** S65 (`solution/sessions/S65_session.md`, план 2026-12-05) — правило
  полноты GROUP BY в валидаторе (IR + domain), затем live q09 → `done`

## Что обнаружено

Живой q09 (2026-12-05) — генератор выдал SQL:

```sql
SELECT products.category, SUM(orders.total)
FROM products
JOIN order_items ON …
JOIN orders ON …
JOIN customers ON …
WHERE …
```

`products.category` не входит в GROUP BY (его вообще нет) — PostgreSQL отвергнет
запрос (`column must appear in the GROUP BY clause`). `validate_sql` пропустил:
единственное замечание — fan-out guard. То есть невалидный SQL дошёл до execute
(после исправления fan-out-агрегата он упал бы по синтаксису → diagnose → retry,
тратя попытки).

## Почему это дыра, а не «на удачу»

- `_check_functions`/`_check_fanout` проверяют конкретные классы, но полнота
  GROUP BY — базовый инвариант PostgreSQL, а не эвристика;
- модель недетерминирована; отказ на execute маскируется под `syntax`, а не
  actionable-сообщение «добавь колонку в GROUP BY»;
- S61 зафиксировал тот же класс (q16: «нет GROUP BY при агрегате + колонке группы»).

## Направление решения (кандидат)

- IR уже несёт `aggregates` и `group_columns` (services): добавить доменное
  правило «в корневом скоупе при непустых aggregates каждая неагрегированная
  колонка проекции присутствует в GROUP BY (или обёрнута агрегатом)»;
- исход — `hallucination` с actionable-текстом (retry оправдан);
- осторожно с output-алиасами (ORDER BY-семантика уже учтена), позиционными
  GROUP BY и выражениями — только выразимые формы, fail-closed по аналогу
  `_group_key_present`;
- регресс: валидные q01/q03/q16/q09 (gold) остаются OK.

## Evidence

- S62 (live q09, окно доступности шлюза): SQL
  `SELECT products.category, SUM(order_items.quantity * order_items.unit_price)
  … WHERE … EXTRACT(YEAR FROM orders.order_date) = 2025` — `validation.outcome=ok`,
  `issues=[]`; затем `execute_sql` → PG error `column "products.category" must
  appear in the GROUP BY clause`; diagnose `syntax` ×3 → degrade `generator`.
- S62 (первый q09 live): та же дыра при `SUM(orders.total)` — validator отметил
  только fan-out, GROUP BY-дефект нет.

## Закрытие (заполняется при закрытии)

[Evidence + регресс-тесты.]
