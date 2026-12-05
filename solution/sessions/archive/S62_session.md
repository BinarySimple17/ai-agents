# S62 — Генератор SQL: диалект, псевдонимы, честный cause (BL-086)

Этап: V5 — качество ответов (BL-086) | Владелец: агент | Зависимости: S60, S14 | Оценка: 1.5 | Статус: ✅ 2026-12-05
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

Сессия закрывает **BL-086**: после S60 план и скелет q09 корректны (4 таблицы), но ответ
не доходит до `done`. На одном и том же прогоне генератор: писал псевдонимы (`c.name`),
считал `SUM(products.price)` поверх fan-out ребра `e_products_items`, использовал
`YEAR(orders.order_date)` (функции нет в PostgreSQL). `validate_sql` пропустил `YEAR`,
`execute_sql` упал, `diagnose_error` классифицировал `syntax`, прогон ушёл в `degrade`;
cause исчерпания генератора — `technical` («техническая неполадка»), хотя сбой
детерминированный.

**Скоуп сессии:** диалект-строгая проверка функций, предсказуемость генератора (полные
имена таблиц, метрика по стороне «n»), cause отказа генератора. **Вне скоупа:**
`JoinPlan`/`build_skeleton`/`validate_join_plan`, план покрытия S60, fan-out guard v1
(feat-023) и его расширения (BL-060), дерево/звезда (BL-084), декомпозиция feat-017.

### Правила для исполнителя

1. Целевой диалект продукта — PostgreSQL: проверка функций и `EXTRACT` — в валидаторе,
   не «на удаче модели»; `EXPLAIN ANALYZE` запрещён, только `EXPLAIN` (AGENTS.md).
2. Deny-by-default не ослаблять: диалект-фильтр — дополнительный отказ, а не замена
   whitelist/ACL/формы; unknown-функция — отказ с понятным сообщением, не тихий allow.
3. Метрика поверх fan-out: правильный ход — агрегат стороны «n» или подзапрос; CTE-
   предагрегация модели недоступна (`sql_validation.py`), тесты — под выразимые фиксы.
4. Cause исчерпания генератора — детерминированный `generator`/`plan_exhausted` с честным
   текстом «переформулируйте», не `technical`; не менять контракт `budget_stop`.
5. `.env`, `hw-06/eval-report.md`, `.docs/` не править; живой прогон — на модели из `.env`.

## Предусловия

- [ ] S60 закрыта, feat-034 `passing` (план q09 — 4 таблицы): `git log --oneline -5` + `feature_list.json`
- [ ] `make check` зелёный
- [ ] Инфра поднята (`make infra-up`), для живого прогона — `make infra-gateway-up`
- [ ] Модель из `.env` отвечает (cloud/routerai или LM Studio); ключ — только в `.env`
- [x] Сессия СТАРТУЕТ: шапка → «◐ в работе», ARCH-GATE до кода (canon-check architect:
      где живёт диалект-проверка — domain/sql_validation vs services; новый cause в
      routing/state-agent; не ломает ли `postgres`-диалект sqlglot существующие AST-правила)

## Задачи

### Task 1: Красные регрессы (до правки)

- `test_validate_sql.py` / `test_validate_sql_node.py`: `YEAR(...)` → отказ диалекта до
  execute; alias-форма (`c.name` при скелете `customers.name`) → отказ с actionable
  сообщением; `SUM(products.price)` на fan-out → отказ с подсказкой стороны «n».
- `test_generate_sql.py`: промпт/поведение — полное имя таблицы в select/where/group/order;
  метрика позиций — агрегат стороны «n» (фейк-LLM, без живого шлюза).
- `test_graph.py` / `test_diagnose.py`: исчерпание генератора → cause `generator`,
  не `technical`; текст пользователю — «переформулируйте», без схемы.
- Ред-тесты по факту отказа уже зелёные на HEAD (`YEAR` отсекается формой, alias/fan-out —
  отказ есть): новый тест обязан ассертить НОВЫЙ actionable-текст сообщения (ruling R1
  canon-check), а не только факт отказа.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_validate_sql.py src/tests/unit/test_generate_sql.py -q
# ожидаемо: новые красные, прежние зелёные
```

---

### Task 2: Диалект-строгая проверка функций (уточнено canon-check S62)

- Предпосылка «validate_sql пропустил YEAR» на HEAD не воспроизводится (ruling R1):
  `YEAR/MONTH/DATE(...)` уже отсекаются форм-отказом (`exp.Year` вне whitelist) →
  `hallucination` ДО execute. Задача не «включить диалект» (`read="postgres"` уже
  стоит), а **actionable-сообщение** (`EXTRACT(YEAR FROM …)`, `CAST(x AS date)`) и
  красный тест на этом тексте.
- Слои (ruling R1): детекция узлов `exp.Year/Month/Day/Hour/Minute/Second/Week/Quarter/Date`
  — в сервисе (обход AST до whitelist-отказа); политика и текст — в
  `domain.sql_validation._check_functions`/`ALLOWED_FUNCTIONS` через поле IR (прецедент
  `has_into`). **Не** добавлять эти узлы в `_NODE_WHITELIST` (ADR-005 §4).
- Исход — только `hallucination` (исхода `syntax` в валидаторе нет — ruling R1);
  новый исход не вводится (ревизия ADR-005 не нужна).
- Запрещён «тихий ремонт»: не переписывать `YEAR` → `EXTRACT` через `tree.sql()` —
  отказ, не автокоррекция (правило 2 плана).
- Полный adversarial/ACL/fan-out набор остаётся зелёным; валидные запросы — без регресса.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_validate_sql.py src/tests/unit/test_validate_sql_node.py -q
uv run lint-imports
# ожидаемо: YEAR отсекается до execute; старые deny/ACL/fan-out зелёные
```

---

### Task 3: Генератор: полные имена и метрика стороны «n» (уточнено canon-check S62)

- Инструкция «без алиасов, полные имена» в промпте уже есть (`generate_sql_service.py:123`) —
  усилить её в спеке тула (`select_list`/`group_by`) и добавить компактный **абстрактный**
  пример пары «родитель–позиция» (роли, не демо-таблицы): метрика = агрегат колонок side «n»
  (`SUM(child.qty * child.price)`), полное имя `child.qty`, псевдоним `c.qty` запрещён.
- Few-shot-данные — кураторские (ADR-003 §4: только после подтверждения владельцем) и
  живут в `docs/few_shot.md` (ruling R4): в этой сессии данные не добавляем, промпт —
  правило + пример-инструкция.
- Проверить, что промпт не конфликтует с обязательными предикатами скелета.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_generate_sql.py src/tests/unit/test_validate_sql.py -q
# ожидаемо: фейк-LLM-генерация с полными именами и агрегатом стороны «n» проходит валидатор
```

---

### Task 4: Cause исчерпания генератора (уточнено canon-check S62)

- Cause — `generator` (ruling R2), не `plan_exhausted`: последний закреплён за fuse
  планёра S34 (`state-agent.md:153`) — повторное использование смешало бы два fuse в
  `degrade.verdict{cause}`.
- Механика: ветка в `degrade_node._compose_case` по `retry_generate_sql` **с условием
  исчерпания** (флаг решенческий, не гасится биндером — ruling R2); `incomplete` НЕ
  ставить на чистом отказе без строк (ruling R2, уточнение к плану), `budget_stop` не
  трогать (BL-082 — S63).
- Текст пользователю — «переформулируйте вопрос» (шаблон `_GENERATOR_TEMPLATE` уже есть),
  без «техническая неполадка» и без схемных имён.
- Доки: `docs/diagrams/state-agent.md` (аннотация ребра), `docs/observability.md` (список
  cause уже устарел — добавить `plan_exhausted` тем же коммитом). ADR не нужен.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_graph.py src/tests/unit/test_diagnose.py -q
# ожидаемо: cause детерминированный; budget_stop-контур не тронут
```

---

### Task 5: Живой q09, регресс, доки, закрытие BL-086

- q09 «Покажи выручку по категориям товаров и странам клиентов для заказов из рекламных
  кампаний» → `done` с корректной выручкой на цепочке `customers, orders, order_items,
  products` (метрика — `quantity * unit_price`).
- Регресс q03/q16/q01; ACL-leak = 0; q19 — не цель S62 (BL-085/S61).
- Доки: ADR-007/state-agent (cause), observability (события), quality-document; BL-086
  закрыт с evidence (остаток — если q09 не дошёл до `done`, BL остаётся открытым).
- Отчёт + REVIEW-GATE + `make close-session`.

**✅ Самопроверка:**

```bash
make check
# живой прогон q09/q03/q16 через консоль/Envoy
```

## Критерии приёмки

- [x] `YEAR()` и аналогичные не-Postgres функции отклоняются `validate_sql` до execute;
      валидные запросы и прежние deny/ACL/fan-out — без регресса. (Исход `hallucination`
      был и на HEAD — форм-отказ; добавлен actionable-текст `EXTRACT/CAST`, тесты ассертят
      текст — ruling R1 canon-check.)
- [x] Генератор на фейк-LLM пишет полные имена таблиц и агрегат стороны «n» для метрик
      позиций; тесты красные на до-фиксовом коде. (Промпт+спека тула+абстрактный пример;
      фейк-LLM-генерация проходит валидатор на fan-out-плане — гарантия тестом.)
- [x] Исчерпание генератора даёт детерминированный cause `generator` (не `technical`);
      текст — бизнес-языком. (Live q09 подтвердил `cause=generator`; `plan_exhausted`
      оставлен за fuse планёра S34.)
- [ ] q09 живой прогон — `done` с корректной выручкой; q03/q16/q01 без регресса.
      **НЕ достигнуто:** routerai.ru отдавал `503 /embeddings` (большинство прогонов
      упало на clarify/retrieval). В окне доступности gpt-oss-20b выдал корректную
      метрику и диалект (`SUM(order_items.quantity * order_items.unit_price)` +
      `EXTRACT(YEAR FROM …)`), но без `GROUP BY` для `products.category`;
      `validate_sql` вернул `ok` (пробел → BL-089), execute упал ×3 → degrade
      `cause=generator`. Live-регресс q03/q16/q01 заблокирован тем же шлюзом
      (покрыты unit-набором). Gold выручки — в BL-086; остаток — там же.
- [x] `make check` зелёный; BL-086 закрыт с evidence или остаток зафиксирован.
      (1344 passed, 1 skipped; BL-086 — промежуточный итог + остаток в файле BL.)
- [x] Ревью `code-reviewer` по `BASE..HEAD` пройдено, Critical закрыты.
      (Итог: Ready to merge? Yes — d3bb551..6db72b7; I-1 закрыт в bf97cf2,
      Minor M-1..M-4 + симметрия `_unavailable` — в 53a6e51/6db72b7.)

## Ловушки

1. **Диалект уже postgres** — `_parse_tree` стоит на `read="postgres"`, AST не меняется;
   ловушка плана снята canon-check: прогнать полный adversarial/ACL/fan-out набор и не
   расширять `_NODE_WHITELIST` ради сообщения.
2. **Alias-запрет ≠ запрет квалификации** — `customers.name` обязан проходить; не
   запретить точку вместе с псевдонимом.
3. **Fan-out guard v1 не ослаблять** — подсказка «агрегируй сторону n» не должна разрешать
   `SUM(products.price)`; guard остаётся жёстким, меняется только текст/пример.
4. **CTE-предагрегация недоступна** — тесты и промпт не обещают модель фикс через CTE.
5. **Cause ≠ budget_stop** — не переиспользовать ₽-терминал (BL-082 отдельно); иначе
   смешаются два разных исхода.
6. **Живой q09 недетерминирован** — гарантия держится фейк-LLM-тестами; живой прогон —
   подтверждение, не единственное доказательство.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision resolved (canon-check S62, architect): R1 — «YEAR пропущен» не воспроизводится на HEAD (форм-отказ уже есть) → Task 2 = actionable-текст + красный тест на тексте; детекция в сервисе, политика/текст в domain через IR-поле (прецедент `has_into`), whitelist не расширять, исход только `hallucination`; R2 — cause `generator` (не `plan_exhausted`, занят fuse S34), ветка в `degrade_node._compose_case` с условием исчерпания, `incomplete` не ставить; R3 — ADR/ревизии не нужны (диалект postgres уже включён), доки state-agent/observability тем же коммитом; R4 — few-shot канонически в `docs/few_shot.md` (ADR-003 §4), промпт — только правило/пример. Находки закрыты до кода (план S62 обновлён).
- REVIEW-GATE: ✅ Ready to merge? Yes — d3bb551..6db72b7 (ревью-1 d3bb551..ce18021: 0C/1I/4M; фиксы bf97cf2/53a6e51 → re-review ce18021..53a6e51: 0C/0I/1M; симметрия 6db72b7 → re-review 53a6e51..6db72b7: 0C/0I/0M). I-1 и Minor закрыты регресс-тестами (красные на до-фиксовом коде).

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1 (red):** 8 красных кейсов до кода (7 failed + ImportError нового флага):
    `YEAR/MONTH/DATE` hint-текст, alias-hint, fan-out «сторона n», промпт-пример,
    roundtrip generate→validate, cause на degrade-узле, флаг исчерпания diagnose.
    Вывод: `7 failed, 343 passed` (остальные — зелёные).
  - **Task 2 (диалект):** `_DIALECT_REJECT_NODES` в `validate_sql_service` (carve-out,
    не whitelist-расширение) + `DIALECT_FUNCTION_HINTS` в `domain/sql_validation`;
    `YEAR/MONTH/DATE(...)` → `hallucination` с `EXTRACT/CAST`-подсказкой; alias-подсказка
    полных имён; fan-out-подсказка называет агрегат стороны «n». Коммит `a5c51ad`.
  - **Task 3 (генератор):** промпт/спека тула — постгрес-диалект, полные имена, метрика
    стороны «n», пересчёт метрики родителя на уровень позиций при 1:n, полнота GROUP BY;
    абстрактный пример «родитель–позиция». Коммиты `0812db9`, `c60878c`.
  - **Task 4 (cause):** `generate_sql_failed` при исчерпании fuse в `diagnose_error`;
    `degrade_node._compose_case` → `generator` по флагу+счётчику (`plan_exhausted` —
    только S34; futile-классы не помечаются). Коммит `146e756`. Live подтверждение
    `cause=generator` (окно доступности шлюза).
  - **Task 5 (Layer 3):** live q09 — **не `done`**: большинство прогонов упали на
    `clarify_unavailable` (routerai `/embeddings` 503). В окне доступности модель
    выдала корректные метрику и диалект (сторона «n» + `EXTRACT(YEAR …)`), но без
    `GROUP BY`; `validate_sql=ok` (пробел → BL-089), execute — syntax ×3 →
    degrade `cause=generator`. Gold: books 40059.00, electronics 39056.00,
    home 42263.00, sports 44328.00 (agent_ro+RLS, u_logist).
    Доки: observability v1.13, state-agent v1.10, quality-document (`3ab19d4`).
    Беклог: BL-087/088/089 (`ebaa7a0`, `5ee2a1d`); BL-086 — промежуточный итог
    (`b0031db`, остаётся открытым).
  - **Ревью-фиксы (`bf97cf2`, `53a6e51`):** I-1 — свежий вердикт «ретрая нет»
    (futile/исчерпание/unavailable) гасит стейл `retry_generate_sql`: futile-класс
    не ретраится при attempts<MAX и не получает ложный cause `generator`; страховка
    в `_generator_fuse_exhausted` по `diagnosis.retry_futile`. 3 регресс-теста
    (проверено красными на до-фиксовом коде). Minor: alias-hint ведёт «не входит в
    источники FROM/JOIN» (M-1), security.md v2.7 — carve-out как отказ-канал (M-2),
    инвариант carve-out 9 форм + parity `_DIALECT_REJECT_NODES` ↔
    `DIALECT_FUNCTION_HINTS` (M-3), дубль правила стороны «n» в промпте сведён (M-4);
    симметрия `_unavailable` — fail-closed гасит стейл-флаг (`6db72b7`, Minor
    повторного ревью). `make check` — 1329 → 1344 passed, 1 skipped.
- Отклонения от плана:
  - Предпосылка Task 2 «validate_sql пропустил YEAR» не воспроизвелась — форм-отказ был
    на HEAD; по ruling R1 canon-check задача сужена до actionable-текста и теста на тексте.
  - Live q09 → `done` не достигнут (внешний шлюз 503 + поведение gpt-oss-20b); вместо
    «done» зафиксирован честный остаток в BL-086 и сопутствующие находки — по правилу
    Task 5 («остаток — BL остаётся открытым»).
  - Live-регресс q03/q16/q01 не прогонялся (тот же 503); регресс покрыт unit-набором.
- Перенесено в другие сессии:
  - BL-086 — остаток: q09 → `done` на стабильном шлюзе или ruling владельца о
    достаточности фиксов (тесты + actionable-отказы + cause).
  - BL-087 — degrade-текст называет таблицы (продуктовый выбор владельца).
  - BL-088 — clarify-парафраз схемного вопроса (мини-волна clarify).
  - BL-089 — валидатор не проверяет полноту GROUP BY (сессия валидатора).
  - S63 — мини-волна (BL-080/082/083) без изменений в плане.
