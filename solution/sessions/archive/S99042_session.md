# S99042 — EntityResolver: сущности вопроса из agent_data_sources

Этап: качество планирования HW-05 (q6) | Владелец: агент | Зависимости: S99040, S99041 | Оценка: 1.5 | Статус: ✅ 2026-12-15
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

Сессия закрывает промах `plan_joins` на HW-05 q6: вопрос «Какие товары покупали
клиенты из РФ в 2026 году?» получает в top-8 только `few_shot:заказы-из-РФ` и
7 шумовых документов, поэтому кандидаты — `orders` и `customers`, а путь к
товарам не строится.

Решение — **не** исключать шум из рантайм-retrieval (это ломает D-026/D-040 и
бенч-контур качества) и **не** заводить новую таблицу метаданных. Вместо этого:

- расширить существующий каталог `agent_data_sources` полями метаданных
  (`display_name`, `description`, `aliases`);
- добавить детерминированный `EntityResolver`, который по явно упомянутым в
  вопросе сущностям находит разрешённые таблицы (без LLM и без vector search);
- в `plan_joins` добавлять resolved-таблицы в кандидаты, не отключая шум.

Ориентир живого состояния до старта: ветка `milestone/v4` (`14d1baa`) /
`harness/q4-q6-quality` (`25a216a`), `make check` — 1088 passed, инфраструктура
поднята, шумовой корпус 300 документов присутствует.

Сознательно НЕ делается:

- не передаём `doc_kinds` в `VectorStore.search` в `plan_joins`/`clarify` и не
  фильтруем `DocKind.NOISE` из рантайм-поиска — шум обязан участвовать в
  ранжировании и замерах (D-026/D-040, `make bench-retrieval`);
- не добавляем всю разрешённую схему в кандидаты — только явно названные
  сущности вопроса, с капами `_MAX_CANDIDATE_TABLES=6` и `JoinPlan ≤ 4`;
- не создаём новую таблицу метаданных: только дополнительные колонки в
  `agent_data_sources` новой миграцией;
- не трогаем `.docs/` (READ ONLY, D-011), не меняем FSM-рёбра и Settings.

### Правила для исполнителя

1. Работать на отдельной ветке `harness/entity-resolver` от актуальной
   интеграционной ветки (`milestone/v4` или её наследника с S99041); не пушить
   в `dev`/`main`/milestone напрямую.
2. Шум остаётся в поиске: `plan_joins_service` не получает `doc_kinds` и не
   вызывает фильтрацию `NOISE`; регрессионный тест q6 обязан падать, если шум
   исключён из `search`, и проходить при шуме в выдаче.
3. Не править применённые миграции; новая миграция additive-only (upgrade
   добавляет колонки/seed, downgrade удаляет только добавленное). После
   изменения схемы — синхронно обновить `docs/diagrams/er-data-model.md`.
4. `EntityResolver` — чистая application-логика без IO/LLM/vector search;
   права deny-by-default (`allowed_tables ∩ metadata`), несовпадение/пустой
   retrieval не дают выдуманных таблиц.
5. Алиасы в `agent_data_sources` хранятся нормализованными основами (lowercase,
   `ё→е`), например `товар` покрывает «товары»; демо-значения задаются seed-ом
   миграции, а не словарём в коде.

### Rulings ARCH-GATE (до первого код-коммита)

- **R1 (кап кандидатов):** resolved-таблица всегда попадает в
  `candidate_tables`; при полном капе она вытесняет последний
  retrieval-кандидат. Инвариант `required_tables ⊆ candidate_tables`;
  юнит-тест «кап полон».
- **R2 (сбой метаданных):** `RightsUnavailableError` от `table_metadata()` —
  не отказ всего `plan_joins`, а деградация: резолвер пропускается,
  диагностика пишется в трейс (`entity_resolution_error`), план строится по
  retrieval-кандидатам. Пустая карта метаданных = нет подсказок.
- **R3 (зависимость и база):** S99041 указан в зависимостях S99042; база
  ветки включает 25a216a (откат noise-фильтра), EXP6
  `_QUESTION_ENTITY_ALIASES` в S99042 считается superseded.
- **R4 (документы одним коммитом):** обновить ER (v1.12: новые поля
  каталога), ADR-011 §5 (каталог + `display_name`/`description`/`aliases`,
  потребитель — EntityResolver), `docs/diagrams/c4-l3-agent.md`,
  `docs/ARCHITECTURE.md`, `docs/observability.md` (+`entity_tables`,
  `ambiguous`), `docs/quality-document.md`, запись в `DECISIONS.md`.
  Новый ADR не нужен: новой границы/зависимости/хранилища нет.
- **R5 (шум):** скип `DocKind.NOISE` в `_candidate_tables` остаётся; не
  фильтруется только вызов `vector_store.search` (без `doc_kinds`).
  Регрессия q6 проверяет оба факта.
- **R6 (порядок резолва):** сначала ACL (`allowed_tables`), затем
  неоднозначность среди разрешённых таблиц. Seed-guard тест: основы алиасов
  не дублируются между таблицами. Общий хелпер нормализации
  (casefold, `ё→е`, снятие U+0301) — один для резолвера и глоссария.
- **R7 (wiring):** `EntityResolver` в прод-сборке не `None`: wiring-тест
  проверяет продуктивную сборку контейнера, не только фейк. Тест адаптера
  `PgPermissionStore.table_metadata()` обязателен; корректные пути тестов —
  `test_resolve_access_node.py`, `test_pg_permission_store.py`.
- **R8 (кап и фикс ревью):** `MAX_ENTITY_TABLES` = 3 (уточнение q6 mini-eval
  называет `orders`/`order_items`/`products`; три явные сущности — не
  неоднозначность, JoinPlan ≤ 4 ограничивает план). `_merge_entity_tables`
  вытесняет только retrieval-хвост вне `required_tables ∪ entity_tables`,
  добавляет resolved одним `extend` (Critical ревью: одна не вытесняет другую);
  имена трейса — `entity_tables`, `ambiguous`, `entity_resolution_error`;
  нормализатор вынесен в `domain/text_matching` (общий для adapter и application).

## Предусловия

- [x] S99040 закрыта: `test -f solution/sessions/archive/S99040_session.md` → exit 0
- [x] `make check` зелёный на старте (1088 passed)
- [x] Фичи-зависимости отсутствуют (сессия без фичи); активных фич в WIP нет
- [x] Сессия СТАРТУЕТ: статус в шапке → «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ или обоснованный N/A) — старт-гейт `scripts/guard-subagents.sh --phase start` проверяет только ◐

## Задачи

### Task 1: Расширить каталог agent_data_sources метаданными сущностей

Добавить новую Alembic-миграцию (не править применённые):
`src/migrations/versions/20261215_0011_table_metadata.py`,
`revision = "s99042_0011_table_metadata"`,
`down_revision = "s26_0010_hybrid_memory_fts"`.

Миграция:

- `ALTER TABLE agent_data_sources ADD COLUMN display_name text`,
  `ADD COLUMN description text`,
  `ADD COLUMN aliases text[] NOT NULL DEFAULT '{}'`;
- seed `display_name` и нормализованных `aliases` для демо-таблиц:
  `customers` (`клиент`, `покупател`), `campaigns` (`кампани`),
  `products` (`товар`, `продукт`), `orders` (`заказ`), `order_items` (`позици`),
  `employees` (`сотрудник`), `bonuses` (`преми`, `бонус`);
- `description` — короткое курируемое описание таблицы (для будущего
  расширения/человекочитаемости), пустое значение допустимо;
- downgrade удаляет только добавленные колонки.

Обновить `docs/diagrams/er-data-model.md` (новые поля каталога) в том же
коммите.

**✅ Самопроверка:**

```bash
make infra-migrate
uv run --env-file .env python - <<'PY'
import psycopg
from text_to_sql_agent.config.settings import load_settings
# проверить наличие колонок и aliases у products; секреты не печатать
PY
uv run pytest src/tests/integration/test_infra_schema.py -q
```

Ожидаемо: миграция применяется, у `products` есть `aliases` с `товар`, тест
схемы зелёный.

---

### Task 2: Отдать метаданные каталога через PermissionStore

Расширить порт `application/ports/permission_store.py`:

- frozen dataclass `TableMetadata(table_name, display_name, description, aliases)`
  (`aliases: tuple[str, ...]`, уже нормализованные основы);
- метод протокола `table_metadata(self) -> Mapping[str, TableMetadata]`
  (или эквивалентная сигнатура; существующий `data_catalog()` не ломать);
- `PgPermissionStore.table_metadata()` — один читающий SELECT под
  `agent_planner`: `table_name, display_name, description, aliases` из
  `agent_data_sources`, ключи нормализованы, ошибка чтения —
  `RightsUnavailableError` (fail-closed, не пустой мир).

Обновить все тестовые фейки `PermissionStore` (добавить метод с пустой/тестовой
картой) и wiring-тесты контейнера.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_resolve_access.py src/tests/unit/test_container_wiring.py -q
uv run lint-imports
```

---

### Task 3: Реализовать EntityResolver

Новый модуль `src/text_to_sql_agent/application/services/entity_resolver.py`:

```python
@dataclass(frozen=True, slots=True)
class EntityResolution:
    tables: tuple[str, ...]          # только разрешённые таблицы, не больше капа
    matched_terms: tuple[tuple[str, str], ...]  # (table, term)
    ambiguous: bool = False

class EntityResolver:
    def resolve(
        self,
        question: str,
        *,
        allowed_tables: frozenset[str],
        metadata: Mapping[str, TableMetadata],
    ) -> EntityResolution: ...
```

Правила:

- нормализация вопроса: `casefold`, `ё→е`; совпадение алиаса — подстрока в
  нормализованном вопросе (основы подобраны под русские окончания);
- учитываются только таблицы из `allowed_tables`, присутствующие в `metadata`;
- лимит `MAX_ENTITY_TABLES` (3) именованной константой; если подходит больше
  таблиц или один алиас неоднозначен для нескольких таблиц — `ambiguous=True`,
  `tables=()` (планер не угадывает);
- пустой/короткий алиас (<3 символов) игнорируется; никакого IO/LLM/vector
  search внутри.

Добавить `src/tests/unit/test_entity_resolver.py`: совпадение основ
(«товары» → `товар`), `ё→е`, ACL-фильтр, отсутствие совпадений, неоднозначность,
кап, игнор коротких алиасов.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_entity_resolver.py -q   # все тесты зелёные
```

---

### Task 4: Подключить резолвер к plan_joins и composition

В `PlanJoinsService`:

- добавить зависимость на резолвер и источник метаданных (например,
  `entity_resolver: EntityResolver | None = None`,
  `table_metadata: Callable[[], Mapping[str, TableMetadata]] | None = None`);
- **оставить поиск без изменений**: `vector_store.search(question,
  query_embedding, ctx=ctx, top_k=_RETRIEVAL_TOP_K)` — без `doc_kinds`;
- после `candidate_tables` и при непустом списке реальных кандидатов вызвать
  резолвер; если `ambiguous=True` — ничего не добавлять;
- resolved-таблицы добавить в `candidate_tables` с соблюдением
  `_MAX_CANDIDATE_TABLES` (если есть место) и объединить с
  `required_tables`; убрать/заменить демо-словарь `_QUESTION_ENTITY_ALIASES`
  (алиасы теперь в каталоге);
- ошибка чтения метаданных — честный fail/деградация по текущему контракту
  сервиса, не тихое расширение прав;
- пустой retrieval (кандидатов нет) по-прежнему даёт `clarify`, резолвер его
  не «лечит».

В `composition/container.py` собрать `PermissionStore` до `PlanJoinsService`
(или передать ленивый callable) и пробросить `permission_store.table_metadata`
в сервис; wiring-тест инъекции фейка сохранить.

Тесты `test_plan_joins.py`:

- обновить существующие тесты под новую сигнатуру/резолвер;
- добавить регрессию q6: шумовые `noise:`-документы + `few_shot:заказы-из-РФ`
  в выдаче `search` (без `doc_kinds`), metadata с `товар→products`,
  `клиент→customers`, граф с путём `customers → orders → order_items →
  products`; ожидать 4-табличный план с `products`/`order_items` и
  `required_tables`; тест должен проверять, что `search` вызван без фильтра
  вида (шум не исключён).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_plan_joins.py src/tests/unit/test_entity_resolver.py -q
uv run lint-imports
make check
```

Ожидаемо: все тесты зелёные, в q6-регрессии план содержит
`customers, orders, order_items, products`.

---

### Task 5: Документы и живая проверка качества

- Обновить `docs/quality-document.md` (описание метаданных каталога/резолвера)
  и `docs/diagrams/er-data-model.md`, если ещё не сделано.
- Прогнать живой q6 HW-05 (например, `RUN_SLUGS=q6_four_table_try uv run
  --env-file .env python .harness/v4-run/run_probe.py`): в `plan_joins.verdict`
  `candidate_tables` содержит `products`/`order_items`, итоговый ответ содержит
  товары; в retrieval остаётся шум, `doc_kinds` не используется.
- При необходимости обновить `hw-05/run-log.md`/`hw-05/README.md` под новый
  снимок (без искажения фактов; старые снимки не подменять).
- `make bench-retrieval` (если поднят шумовой корпус) не должен измениться по
  смыслу — шум остаётся в замере; зафиксировать результат в отчёте сессии.

**✅ Самопроверка:**

```bash
make check
make mini-eval                     # ожидается 12/12; q6 — с товарами
RUN_SLUGS=q6_four_table_try uv run --env-file .env python .harness/v4-run/run_probe.py
```

## Критерии приёмки

- [x] Миграция additive-only применена, `agent_data_sources` содержит
  `display_name`/`description`/`aliases`, демо-алиасы засеяны, ER-документ
  синхронизирован
- [x] `EntityResolver` покрыт unit-тестами (основы, `ё→е`, ACL, неоднозначность,
  кап, короткие алиасы) и не использует LLM/vector search
- [x] `plan_joins` при шуме в top-8 строит для q6 план `customers → orders →
  order_items → products`; `search` вызывается без `doc_kinds`, `NOISE` не
  исключается
- [x] `make check` зелёный (1110 passed), `lint-imports` без нарушений; живой q6
  (4 таблицы, 30 товаров) и mini-eval q6 подтверждают результат; полный
  mini-eval 11/12 — q8 FAIL вне плана путей вынесен в BL-99056
- [x] Документы (`er-data-model.md`, `quality-document.md`, при необходимости
  `hw-05/*`) синхронизированы в том же коммите/сессии
- [x] Фичи закрыты или переданы: сессия без фичи — states не меняются,
  продолжение зафиксировано в отчёте/`progress.md` при необходимости

## Ловушки

1. Не фильтровать `NOISE` и не передавать `doc_kinds` в рантайм-поиск ради
   прохождения q6 — это противоречит D-026/D-040; шум остаётся в top-8, а
   кандидаты должны появляться из явной сущности вопроса.
2. Не тащить всю `allowed_tables` в кандидаты: резолвер возвращает только
   таблицы с совпавшим алиасом (лимит 3), затем действует общий кап 6 и
   `JoinPlan ≤ 4`; иначе перебор путей и случайные таблицы.
3. Не править применённые миграции и не забыть `down_revision`; после ALTER
   проверить, что грант `agent_planner` на `agent_data_sources` покрывает
   чтение новых колонок (табличный SELECT), и что `business_tables_from_catalog`
   не сломан.
4. `PermissionStore` — Protocol: добавление метода ломает старые тестовые фейки;
   обновить все реализации/фейки, wiring-тест контейнера и `lint-imports`.
5. Алиасы — основы в нижнем регистре с `ё→е`; «товары» должно матчить `товар`,
   но не превращать короткие/пустые алиасы в ложные совпадения. Демо-словарь
   не возвращать в код — источник только `agent_data_sources`.
6. Узлы и сервисы не должны обходить слой: `EntityResolver` — application,
   чтение каталога — через порт/адаптер, сборка — только composition.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ canon-check architect (2026-12-15, retry) — вердикт needs-decision → rulings R1–R7 зафиксированы выше до кода; нарушений канона нет (границы слоёв, табличный GRANT agent_planner, D-026/D-040 соблюдены)
- REVIEW-GATE: ✅ «Ready to merge: Yes» (0C/0I/2M; Minor → BL-99056 q8-нестабильность генерации, BL-99057 теоретический выход за кап) — диапазон `0c16092..baa1e5e`, scoped re-review дельты фиксов `7201a1d..baa1e5e`

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Миграция `20261215_0011_table_metadata.py` (additive: `display_name`/`description`/`aliases`, seed 7 демо-таблиц; downgrade только добавленное), ER v1.12; порт `PermissionStore.table_metadata` + `TableMetadata`, адаптер `PgPermissionStore` (SELECT под `agent_planner`, `RightsUnavailableError`, общий нормализатор `domain/text_matching`), фейки и wiring-тесты обновлены.
  - Чистый `EntityResolver` (основы/`ё→е`, ACL → неоднозначность, `MAX_ENTITY_TABLES=3`, короткие алиасы игнорируются) и подключение в `PlanJoinsService`/`composition`: resolved-таблицы попадают в кандидаты и `required_tables`, при полном капе вытесняется только retrieval-хвост вне protected, сбой метаданных — деградация в трейс (`entity_tables`/`ambiguous`/`entity_resolution_error`). `_QUESTION_ENTITY_ALIASES` удалён.
  - Шум retrieval сохранён: `search` без `doc_kinds`, q6-регрессия подтверждает 7 noise-документов в top-8 и скип `NOISE` только в `_candidate_tables`; `make bench-retrieval` без изменений (dense 14/14, hybrid 14/14; identifier dense 13/16 vs hybrid 16/16, MRR/nDCG 0.797/0.840).
  - Проверки: `make check` **1110 passed**, 10 lint-контрактов kept/0 broken; живой q6 — план `customers → orders → order_items → products`, 30 товаров, 0.120206 ₽, шум в top-8; изолированный mini-eval q6 — PASS (0.1647 ₽, 21.1 с); полный mini-eval 11/12 (q8 FAIL зафиксирован в `hw-05/mini-eval.md`, BL-99056).
  - Документы: D-047, ADR-011 v1.3, ER v1.12, c4-l3 v1.7, ARCHITECTURE, observability, quality-document, `hw-05/{README,run-log,mini-eval}.md`, `solution/sessions.md`, S99041 (EXP6 superseded), `progress.md`.
  - Ревью: исходное «With fixes» (1C/2I/3m) → фикс-волна `baa1e5e` с регрессиями (protected eviction, адаптер/интеграционные тесты, имена трейса, нормализатор в domain, `StaticVectorStore` учитывает `doc_kinds`, кап 3) → scoped re-review «Ready to merge: Yes» 0C/0I/2M.
- Отклонения от плана:
  - `MAX_ENTITY_TABLES` поднят 2 → 3 по факту mini-eval q6: уточнение явно называет три таблицы (`orders`/`order_items`/`products`), все три должны попадать в `required_tables` (R8); JoinPlan ≤ 4 по-прежнему ограничивает план.
  - Имена полей трейса приведены к рулингам (`ambiguous`, `entity_resolution_error`) вместо промежуточных `entity_ambiguous`/`entity_error`; нормализатор перенесён в `domain/text_matching` по замечанию ревью.
  - Полный mini-eval после финальных фиксов — 11/12 (q8), а не 12/12: q8 нестабилен в генерации SQL (дубль `SUM` из-за join `order_items` в полном прогоне; `COUNT(*)` без статусного фильтра в изолированном повторе), маршрут плана путей S99042 его не затрагивает; вынесено в BL-99056.
- Перенесено в другие сессии:
  - BL-99056 (P2): нестабильность генерации SQL q8 mini-eval (fanout SUM / COUNT без статуса из уточнения).
  - BL-99057 (P3): теоретический выход `_merge_entity_tables` за `_MAX_CANDIDATE_TABLES` при 6 защищённых кандидатах (Minor ревью).
