# BL-086 — Генератор SQL: диалект, псевдонимы и честный исход при исчерпании валидатора

- **Статус:** закрыт (S65, 2026-12-05)
- **Дата:** 2026-12-04
- **Сессия-источник:** S60/feat-034 (живой прогон Layer 3, q09)
- **Приоритет:** P2 (блокирует 4-табличные вопросы даже при верном плане)
- **Назначение:** S62 (план 2026-12-05) — генератор/валидатор SQL; не менять план/скелет

## Что обнаружено (q09, 4 таблицы, план верный)

После S60 план и скелет содержат `customers, orders, order_items, products` — покрытие
исправлено. Генератор на том же прогоне:

1. Писал псевдонимы (`c.name`, `cu.country`), хотя скелет их не объявляет и промпт
   запрещает → `validate_sql: hallucination`.
2. Считал `SUM(products.price)` — агрегат над стороной «1» fan-out ребра
   `e_products_items`; правильный ход — агрегировать сторону «n»
   (`SUM(order_items.quantity * order_items.unit_price)`) или подзапрос. В S60
   хинт валидатора пробовали дополнить этим вариантом, но откатили как
   вне-скоупную правку — направление остаётся здесь (ревью S60): текст сообщения
   не должен быть единственным носителем правила, нужен тест/пример.
3. Использовал `YEAR(orders.order_date)` — не функция PostgreSQL: validate_sql
   пропустил (AST-функции не диалект-строгие), `execute_sql` упал, diagnose —
   класс `syntax`, прогон ушёл в degrade.

## Наблюдение по исходу

При исчерпании трёх попыток генератора `route_diagnose_error` уводит в `degrade`
без флага `generate_sql_failed`; `degrade.verdict.cause` = `technical`
(«техническая неполадка»), хотя сбой детерминированный (S34: исчерпание fuse —
честное «переформулируйте», не «техническая неполадка»).

## Направление решения (кандидат в сессию)

1. Диалект-строгая проверка функций в `validate_sql` (Postgres whitelist/EXTRACT),
   чтобы `YEAR()` отсекался до исполнения.
2. Few-shot/positive-example в промпте генератора: полные имена таблиц, агрегат по
   стороне «n» для метрик позиций; не хардкодить демо-таблицы.
3. Cause исхода: исчерпание генератора → `generator`/`plan_exhausted` (не `technical`).
4. Layer 3: q09 — `done` с корректной выручкой; q03/q16 без регресса.

## Промежуточный итог S62 (2026-12-05) — пункты 1–3 закрыты, пункт 4 не подтверждён

Закрыто кодом + тестами (коммиты ветки `harness/sql-generator-fixes`):

1. **Диалект.** `YEAR/MONTH/DATE(...)` — actionable-отказ до execute (подсказки
   `EXTRACT(...)`/`CAST(... AS date)`); исход — `hallucination`, как и прежде.
   Тесты ассертят новый текст.
2. **Псевдонимы/метрика стороны «n».** Подсказка валидатора при fan-out называет
   выразимый фикс (агрегат стороны «n»); неизвестный квалификатор — подсказка
   «полные имена table.column»; промпт генератора — постгрес-диалект, правило
   стороны «n», пересчёт метрики родителя на уровень позиций при 1:n и
   полнота GROUP BY; фейк-LLM-тест: сгенерированный SQL проходит валидатор.
3. **Cause.** Исчерпание fuse генератора в цикле validate→diagnose→retry →
   `generate_sql_failed` → degrade `cause=generator` (не `technical`); живой q09
   подтвердил `cause=generator`. `plan_exhausted` остаётся за fuse планёра S34.

Не подтверждено живым прогоном:

- **q09 → `done`**: шлюз routerai.ru отдавал `503` на `/embeddings`
  (retrieval/clarify падали — `clarify_unavailable`). В окне доступности
  gpt-oss-20b с новым промптом выдал **корректную метрику и диалект**:
  `SUM(order_items.quantity * order_items.unit_price)` +
  `EXTRACT(YEAR FROM orders.order_date) = 2025`; единственный дефект —
  отсутствующий `GROUP BY` для `products.category`. `validate_sql` вернул `ok`
  (пробел — BL-089), `execute_sql` упал по syntax 3 раза → degrade
  `cause=generator`. Gold-выручка: books 40059.00, electronics 39056.00,
  home 42263.00, sports 44328.00 (agent_ro+RLS, u_logist).
- Сопутствующие находки вынесены: BL-089 (валидатор не проверяет полноту
  GROUP BY — q16/q09), BL-088 (clarify-парафраз схемного вопроса), BL-087
  (degrade-текст называет таблицы).

**BL остаётся открытым** до q09 → `done` на стабильном шлюзе или решения
владельца о достаточности фиксов (тесты + cause + actionable-отказы).

## S64 (2026-12-05) — причина 503 устранена: эмбеддер переключён на LM Studio

`503 /embeddings` был не дефектом кода и не сбоем routerai «на удачу»: `.env`
явно вёл эмбеддер в облако (`EMBEDDING_BASE_URL=https://routerai.ru`,
`EMBEDDING_MODEL=cohere/embed-multilingual-v3.0`), тогда как локальный LM Studio
отдавал `text-embedding-bge-m3` (1024 измерения — совпадает с `vector(1024)`).

Сделано (S64, конфигурация вне git + данные индекса):
`EMBEDDING_BASE_URL=http://127.0.0.1:1234/v1`, `EMBEDDING_MODEL=text-embedding-bge-m3`;
`make index-knowledge` — 325 документов (ddl 7, relationship 5, glossary 8,
few_shot 5, noise 300); `make bench-retrieval` — hit@5 dense 14/14, гибрид 14/14
(инвариант D-026 выполнен); живой q01 → `done` (retrieval/clarify-нога без 503).

**Остаток BL-086 сужается до BL-089:** q09 после переключения доходит до
execute, но валидатор по-прежнему не проверяет полноту GROUP BY — это
единственный известный блокер q09 → `done`.

## Закрытие (S65, 2026-12-05)

Условие закрытия («q09 → done на стабильном шлюзе») выполнено после BL-089:

- локальный эмбеддер S64 + валидатор полноты GROUP BY S65;
- живой q09 (CLI, u_logist, `qwen/qwen3-coder-30b-a3b-instruct` через
  `MODEL_MID/STRONG` env-override, `.env` не менялся) → `done`:
  `SELECT products.category, SUM(order_items.quantity * order_items.unit_price)
  AS revenue … GROUP BY products.category`; маршрут с двумя циклами
  validate→diagnose (модель добавляет GROUP BY по подсказке);
- q01/q03/q16 → `done`, ACL-leak = 0.
- На дефолтной `gpt-oss-20b` q09 по-прежнему не добавляет GROUP BY даже с
  подсказкой → честный degrade `cause=generator` (поведение модели, не
  валидатора/генератора кода); рекомендуемая модель для стенда — qwen3-coder.
- Цифры q09 расходятся с gold датасета (глоссарий: paid/shipped) — BL-090.
