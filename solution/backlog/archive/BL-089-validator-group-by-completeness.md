# BL-089 — Валидатор не проверяет полноту GROUP BY (неагрегированная колонка при агрегате)

- **Статус:** закрыт (S65, 2026-12-05)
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

**Закрыт S65 (2026-12-05).** Правило полноты GROUP BY реализовано: IR
`SqlAudit.projection_columns` (колонки корневой проекции вне поддеревьев
агрегатов/окон) + `group_by_bare_only` + `SqlAggregate.window`; domain
`_check_group_by_completeness` — при не-оконном агрегате каждая неагрегированная
колонка проекции обязана входить в GROUP BY (матчинг lenient по имени и
пересечению кандидатов), исход `hallucination` с подсказкой «добавьте в GROUP BY».

- **Evidence:** 28 новых unit (13 красных на до-фиксовом коде: q09/q16-формы и
  новые IR-поля; 11 валидных форм зелёные; 4 красных на ревью-фиксе I-1 — окна
  при не-оконном агрегате), полный unit 1171 passed, integration 197 passed;
  `make check` EXIT=0 — 1372 passed, 1 skipped. Живой q09 (gpt-oss-20b): SQL
  `products.category`/`order_items.product_id` без GROUP BY отклонялся с 1–3
  замечаниями в трёх попытках, модель группу не добавила → degrade (честный
  исход); с `qwen3-coder-30b` q09 → `done`:
  `SELECT products.category, SUM(order_items.quantity * order_items.unit_price)
  … GROUP BY products.category`; q01/q03/q16 → `done`, ACL-leak = 0.
- **Residual (RISKS R-Q1):** GROUP BY выражениями/позициями — fail-open;
  FD-от-PK — ложный отказ; output-алиас в GROUP BY — pre-existing ложный denied.
- **Вынесено:** расхождение gold q09 (без фильтра статуса) с определением
  «выручки» из глоссария (`paid/shipped`) — BL-090.
