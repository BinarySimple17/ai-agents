# S65 — Валидатор: полнота GROUP BY (BL-089)

Этап: V5 — остаток BL-086 (качество SQL) | Владелец: агент | Зависимости: S62, S64 | Оценка: 0.5 | Статус: ✅ 2026-12-05
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

BL-089: валидатор не проверяет полноту GROUP BY. Живой q09 (S62) сгенерировал
`SELECT products.category, SUM(order_items.quantity * order_items.unit_price) …`
без `GROUP BY`; `validate_sql` вернул `ok`, PostgreSQL отверг запрос на execute
(`column "products.category" must appear in the GROUP BY clause`), три попытки
сожжены → degrade `generator`. После S64 (локальный эмбеддер) live-контур
рабочий — остаток BL-086 упирается только в эту дыру.

**Скоуп:** доменное правило полноты GROUP BY в валидаторе + минимальное
расширение IR (неагрегированные колонки проекции, признак «оконный агрегат»,
признак «GROUP BY только голые колонки»). **Вне скоупа:** промпт генератора
(S62 уже добавил правило GROUP BY), план/скелет (`JoinPlan`/`build_skeleton`),
fan-out guard и его текст, функциональные зависимости от PK (см. ловушку 2),
остальные дыры валидатора. BL-087/088 не трогать.

### Правила для исполнителя

1. Механика AST — в `application/services/validate_sql_service.py`, политика и
   текст — в `domain/sql_validation.py` (ruling R4: domain не импортирует
   sqlglot; прецеденты `has_into`, `aggregates`/`group_columns`).
2. Исход — только `hallucination` с actionable-текстом («добавь колонку в
   group_by или оберни агрегатом»): retry оправдан. Новый исход/ADR не нужен —
   подтвердить canon-check'ом на старте.
3. Никакого «тихого ремонта»: не добавлять GROUP BY за модель, не переписывать
   SQL — только отказ до execute.
4. Существующие проверки не ослаблять: ACL/skeleton/fan-out/adversarial-набор
   остаются зелёными; валидные q01/q03/q08/q16/gold-q09 не получают отказа.

## Предусловия

- [x] S62 и S64 закрыты: `git log --oneline -5` → `720a3cf`, `0ab2e87`; архив сессий
- [x] BL-089 открыт и прочитан (`solution/backlog/BL-089-validator-group-by-completeness.md`)
- [x] `make check` зелёный (baseline до правок): 1344 passed, 1 skipped
- [x] Инфра поднята (`make infra-up`), эмбеддер локальный (S64): `make bench-retrieval` проходит
- [x] Модель из `.env` отвечает — живой q09 на Layer 3
- [x] Сессия СТАРТУЕТ: шапка → «◐ в работе», ARCH-GATE до кода (canon-check architect:
      место и форма IR-полей; что считать «агрегатом, требующим GROUP BY» —
      оконные формы; нужен ли ADR; не ломает ли правило fan-out/ACL)

## Задачи

### Task 1: Красные регрессы (до правки)

- `test_validate_sql.py`: q09-форма (`products.category` + `SUM(order_items.quantity *
  order_items.unit_price)`, GROUP BY нет) → `hallucination` с подсказкой, называющей
  колонку и «group_by»; q16-форма (агрегат + колонка группы без GROUP BY) — то же.
- Валидные формы остаются `ok`: та же проекция с `GROUP BY products.category`;
  `GROUP BY date_trunc('month', orders.order_date)` + та же функция в проекции
  (выражения — правило не применяется, см. ловушку 1); запрос без агрегатов;
  `SELECT COUNT(*)` (нет неагрегированных колонок); оконный агрегат без GROUP BY
  (`SUM(...) OVER (...)` + колонка — ловушка 3).
- `test_validate_sql_node.py` / IR-тесты: новые поля IR заполняются (колонки
  проекции без агрегатов; оконный флаг; признак «GROUP BY только голые колонки»).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_validate_sql.py -q
# ожидаемо: новые кейсы красные, прежние зелёные
```

---

### Task 2: IR — колонки проекции и признаки (services)

- `SqlAudit` (`domain/sql_validation.py`): новые поля
  `projection_columns: tuple[SqlColumn, ...]` (корневой SELECT, элементы без
  агрегатов; колонки рекурсивно сквозь CASE/выражения, звёзды и вложенные скоупы
  исключаются) и `group_by_bare_only: bool` (GROUP BY отсутствует или все элементы —
  голые колонки; выражения/позиционные → False = правило не применяется).
- `SqlAggregate`: поле `window: bool = False` (узел под `exp.Window`) — для проверки
  «агрегат требует GROUP BY» отбираются только не-оконные; fan-out-политика
  продолжает видеть все агрегаты (поведение не меняется).
- Извлечение — `validate_sql_service.py` единой резолюцией `_column_ir` (не дублировать).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_validate_sql.py -q -k "audit or group"
uv run lint-imports   # domain без sqlglot
```

---

### Task 3: Доменное правило полноты GROUP BY

- `_check_group_by_completeness(audit, issues_hallucination)` в `validate_sql`:
  если в корне есть не-оконный агрегат и `group_by_bare_only`, каждая колонка
  `projection_columns` обязана присутствовать в `group_columns` (матчинг по имени
  + резолвнутым кандидатам; unqualified-неоднозначность — консервативный отказ).
- Подсказка: назвать `table.column` и выразимый фикс — «добавь в group_by или
  оберни агрегатом»; текст в domain, без имён вне прав пользователя.
- Порядок проверок: после ACL/skeleton, рядом с fan-out (обе — про валидность
  агрегатов); исход сливается существующим `_merge_outcome`.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_validate_sql.py src/tests/unit/test_validate_sql_node.py -q
uv run lint-imports
# ожидаемо: q09/q16-формы отклоняются до execute; валидные формы ok
```

---

### Task 4: Живой q09, регресс, закрытие BL-089

- q09 → `done`: SQL с `GROUP BY products.category, customers.country`
  (или эквивалент), выручка по категориям сходится с gold: books 40059.00,
  electronics 39056.00, home 42263.00, sports 44328.00.
- Регресс q03/q16/q01 (q16 — теперь должен пройти через retry с GROUP BY либо
  сгенерировать корректно сразу); ACL-leak = 0.
- Доки: `docs/quality-document.md` (строка валидатора), `docs/prd.md` FR-4
  (список проверок валидатора), BL-089 — закрытие с evidence и регресс-тестами;
  residual «FD от PK» + «GROUP BY выражением/позицией (fail-open)» — в
  RISKS/quality (см. ловушки 1–2); output-алиас в GROUP BY — pre-existing residual.
- Отчёт + REVIEW-GATE + `make close-session`; ветка `harness/validator-group-by`
  от `milestone/v5`, мерж в веху по факту.

**✅ Самопроверка:**

```bash
make check
# live: q09 → done; q03/q16/q01 без регресса
```

## Критерии приёмки

- [ ] Агрегат + неагрегированная колонка проекции без GROUP BY → `hallucination`
      до execute, подсказка называет колонку и фикс; q09/q16-формы покрыты тестами
      (красные на до-фиксовом коде).
- [ ] Валидные формы не получают отказа: GROUP BY по колонке, GROUP BY по выражению
      (правило skip), без агрегатов, `COUNT(*)`, оконный агрегат без GROUP BY.
- [ ] `make check` зелёный; BL-089 закрыт с evidence; residual FD-от-PK зафиксирован.
- [ ] Живой q09 → `done` с корректной выручкой; q03/q16/q01 без регресса.
- [ ] Ревью `code-reviewer` по `BASE..HEAD` пройдено, Critical закрыты.

## Ловушки

1. **GROUP BY выражением/позицией** — `date_trunc('month', …)` и `GROUP BY 1`:
   текущий сборщик `group_columns` их не видит; наивная проверка отвергнет
   валидный SQL. Правило применяется только когда GROUP BY — голые колонки
   (`group_by_bare_only`), иначе skip (fail-open осознанно; residual).
2. **Функциональная зависимость от PK** — `GROUP BY orders.order_id` + выбор
   `orders.customer_id` валиден в PostgreSQL (FD), но валидатор schema-blind и
   откажет. Фикс выразим (добавить ключ в GROUP BY — результат тот же), retry
   оправдан; residual «ложный отказ на FD» зафиксировать, PK-знания не заводить.
3. **Оконные агрегаты** — `SUM(x) OVER (...)` не требует GROUP BY: триггер —
   только не-оконные агрегаты; колонки внутри оконного агрегата в
   `projection_columns` не попадают. Иначе ложные отказы валидных оконных запросов.
4. **HAVING без GROUP BY** — `SELECT 1 FROM t HAVING SUM(x) > 0` валиден
   (неявная группа); не отвергать: проекция без колонок → проверять нечего.
5. **Output-алиас в GROUP BY** — PG резолвит input-колонку; не переиспользовать
   ORDER BY-семантику (skip по алиасу) — сравнение только по резолвнутым колонкам.
6. **Не ослабить fan-out** — `_check_fanout` и его текст не трогать; q03/q16
   регресс обязателен (fan-out и полнота GROUP BY — разные инварианты).

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ compliant (canon-check architect 2026-12-05 по плану S65; новый исход/ADR не нужны). Rulings: R1 `projection_columns` — колонки вне поддеревьев агрегатов/окон, рекурсивно (не «элементы без агрегатов»); R2 `group_by_bare_only` fail-open асимметрия с fan-out — документировать (docstring + RISKS); R3 подсказка — только «добавь колонку в GROUP BY» (ветка «оберни агрегатом» отброшена: `MAX(category)` — тихо неверный ответ); R4 doc-sync prd FR-4 (`docs/prd.md:66`) + quality-document; R5 fan-out первым, `_check_fanout` не трогать, `window` там не фильтруется (отказы аддитивны); R6 фильтр по permissions не нужен — ACL уже даёт denied, пользовательский текст фиксирован (тест «вне прав → denied»); R7 FD-от-PK — приемлемый residual без выразимого фикса в скоупе; R8 output-алиас в GROUP BY — pre-existing residual (уже отвергается ACL), пометить в RISKS; R9 матчинг lenient по пересечению кандидатов (прецедент `_group_key_present`).
- REVIEW-GATE: ✅ Ready to merge? Yes — ревью-1 `6616c14..6713aa5` «With fixes» 0C/1I/2M (I-1: окна при не-оконном агрегате) → фикс `23e3bf5` + 4 регресс-теста (красные до фикса) → scoped re-review дельты `6713aa5..23e3bf5` «Yes» 0C/0I, новых Critical/Important нет; Minor (звёздный residual) — RISKS R-Q1; полный диапазон `6616c14..23e3bf5`

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - [Task 1: красные регрессы — 13 failed / 11 passed на до-фиксовом коде: q09/q16-формы
    (`products.category`/`c.region` + SUM/COUNT без GROUP BY) → hallucination; валидные
    формы (GROUP BY колонкой, выражением, позицией, `COUNT(*)`, оконный агрегат, HAVING
    без GROUP BY, lenient-матчинг) — ok; IR-поля `projection_columns`/`group_by_bare_only`/
    `window`; residual FD-от-PK пином.]
  - [Task 2: services — `_collect_projection_columns` (рекурсивно вне поддеревьев
    агрегатов/окон, звёзды/вложенные скоупы исключены), `_group_by_bare_only`,
    `SqlAggregate.window` (`find_ancestor(exp.Window)`); единая резолюция `_column_ir`.]
  - [Task 3: domain — `_check_group_by_completeness` после `_check_fanout`; триггер
    «не-оконный агрегат + group_by_bare_only», ясный отказ с `table.column` и «добавьте
    в GROUP BY»; матчинг lenient (имя + пересечение кандидатов). `_check_fanout` не тронут.]
  - [Task 4: live — q09 → `done` на `qwen/qwen3-coder-30b-a3b-instruct` (env-override
    `MODEL_MID/STRONG`, `.env` не менялся): `SELECT products.category,
    SUM(order_items.quantity * order_items.unit_price) … GROUP BY products.category`,
    маршрут с retry-циклами validate→diagnose; q01/q03/q16 → `done`, ACL-leak = 0.
    Доки: prd FR-4 v1.14, RISKS R-Q1 residual, quality-document (строка валидатора).
    BL-089 и BL-086 закрыты; BL-090 заведён.]
  - [Верификация: `make check` EXIT=0 — 1372 passed, 1 skipped (+28); unit 1171,
    integration 197; ruff/format/lint-imports зелёные. Ревью-волна: I-1 «окна при
    не-оконном агрегате обязаны быть в GROUP BY» закрыт фиксом + 4 регресс-тестами
    (красные до фикса); Minor «`SELECT *, SUM(…)` после разворота может остаться
    невалидным» — residual в RISKS R-Q1.]
- Отклонения от плана:
  - [q09 на дефолтной `gpt-oss-20b` не `done`: валидатор корректно отклонял SQL без
    GROUP BY (1–3 замечания), модель подсказку игнорировала → честный degrade
    `cause=generator`. q09 → done получен на `qwen3-coder-30b` — модель стенда, не код.
    Для живого ДЗ-06 рекомендуется qwen; BL-086 закрыт с этой оговоркой.]
  - [Gold q09 (все статусы: books 40059/electronics 39056/home 42263/sports 44328)
    противоречит определению «выручки» из глоссария (`paid/shipped`: 25811/28044/21972/
    27902). Живой ответ корректен по бизнес-определению; расхождение вынесено в BL-090
    (решение владельца: gold или глоссарий).]
  - [Две существующие фикстуры (`test_order_by_output_alias_allowed`,
    `test_allowed_functions_ok`) содержали невалидный по PostgreSQL SQL (проекция не
    покрыта GROUP BY) — GROUP BY дополнен, намерение тестов сохранено.]
- Перенесено в другие сессии:
  - [BL-090 — gold q09 vs глоссарий «выручка» (eval-сет S55 / решение владельца).]
  - [BL-087 (degrade-текст называет таблицы), BL-088 (clarify-парафраз схемного вопроса)
    остаются открытыми — вне скоупа валидатора.]
