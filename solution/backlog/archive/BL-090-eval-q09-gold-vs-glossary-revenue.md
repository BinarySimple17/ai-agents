# BL-090 — Gold q09 в eval-сете противоречит определению «выручки» из глоссария

- **Статус:** закрыт (2026-12-09, S88: gold приведён к определению глоссария)
- **Дата:** 2026-12-05
- **Сессия-источник:** S65 (живой q09 на Layer 3)
- **Приоритет:** P2 (метрика accuracy занижается корректным бизнес-ответом;
  решение о каноне данных — владельцу)
- **Назначение:** eval-сет ДЗ-06 (`src/tests/eval/datasets/hw06/evaluation.json`)
  — решение владельца: править gold или глоссарий

## Что обнаружено

`gold_sql` q09 (`q09-ru-revenue-by-category`) считает выручку по всем статусам
заказов:

```sql
SELECT p.category, sum(oi.quantity * oi.unit_price)
FROM customers c JOIN orders o … JOIN order_items oi … JOIN products p …
WHERE c.country = 'RU'
GROUP BY p.category
```

Значения: books 40059.00, electronics 39056.00, home 42263.00, sports 44328.00.

Глоссарий (`agent_knowledge`, `glossary:выручка`) — определение владельца
2026-11-21: выручка = заказы `status IN ('paid','shipped')`, «брутто» по всем
статусам неверен. Живой ответ агента по глоссарию: books 25811.00,
electronics 28044.00, home 21972.00, sports 27902.00 (сумма 103 729.00);
`SUM(order_items.quantity * order_items.unit_price)` и
`GROUP BY products.category` корректны.

## Почему вне скоупа S65

BL-089 закрывает валидатор (SQL валиден и исполняется); расхождение — качество
gold-разметки eval-сета и канон бизнес-определения, не валидатор.

## Closure options (владельцу)

1. Привести gold q09 к определению глоссария (`AND o.status IN ('paid','shipped')`)
   и обновить эталонные значения.
2. Признать gold «брутто» эталоном и изменить глоссарий (противоречит решению
   владельца 2026-11-21).
3. Разделить вопросы: «выручка» (глоссарий) и «сумма позиций по всем статусам»
   (gold) — два кейса.

## Закрытие (S88, 2026-12-09, ветка `harness/s88-eval-baseline`, коммит `35e6b8f`)

Выбран вариант 1 (gold → глоссарий): определение «выручки» — канон владельца
2026-11-21, глоссарий `docs/glossary.md` не менялся. В `gold_sql` q09 добавлено
`AND o.status IN ('paid', 'shipped')`; версия датасета — 2. `dataset_sha256` —
канонический git-blob `9a28d70b…` (`git show HEAD:src/tests/eval/datasets/hw06/evaluation.json
| sha256sum`); хеш рабочего дерева с CRLF (`core.autocrlf=true`) — `80a24233…`,
в манифесте отдельное поле `dataset_sha256_worktree`.

Эталон execution accuracy подтверждён исполнением gold под `agent_ro`/`u_logist`:
books 25811.00, electronics 28044.00, home 21972.00, sports 27902.00 — совпадает
с живым ответом по глоссарию (S65). Live q09 после правки — `degrade` (среда/
планировщик LM Studio, дрейф BL-109), gold от этого не зависит: эталон исполним
и корректен.
