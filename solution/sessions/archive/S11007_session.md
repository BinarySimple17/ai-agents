# S11007 — Инструменты контекста и плана

Этап: целевая линия, батч 3 — инструменты, ремонт, уточнение (ветка батча `feat-102-react-tools` от `milestone/target-arch`) | Владелец: агент | Зависимости: S11006 | Оценка: 2.0 | Статус: ✅ 2026-12-19
Фичи: feat-102 — Инструменты ReAct: контекст и план, SQL-ремонт и уточнение; их dependencies уже в passing
Роль по фиче: продолжает feat-102 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

После S11006 целевой ReAct-маршрут — единственный runtime: `composition/container.py` собирает `build_target_fsm` + `LangGraphRunner` в цепочке `SchemaFreshnessRunner → GraphSyncRunner → TraceFinalizerRunner`; `test_react_solve_e2e.py` и `test_container_wiring.py` фиксируют этот контракт. В каталоге сейчас шесть базовых инструментов (`inspect_schema`, `search_knowledge`, `find_join_paths`, `validate_sql`, `execute_query`, `finish`), но контекст и планирование — ещё упрощённые: `find_join_paths` только перечисляет пути/однотабличный вариант, `inspect_schema` не использует метаданные каталога алиасов, `search_knowledge` не фильтрует виды документов, а `EntityResolver`/правила глоссария пока живут только в V5 `PlanJoinsService`.

Скоуп S11007 — довести контекст и план solve до полноценного вида, не возвращая V5 pipeline:

1. **Типизированный `QueryPlan` + переиспользование `JoinPlan`:** в домене ввести `QueryPlan` (выбранные таблицы, `JoinPlan`/zero-edge однотабличный вариант, `single_table`, обязательные таблицы-сущности/якоря глоссария, версия графа/допущения — состав полей уточнить на canon-check) как единый код-артефакт планирования solve. `JoinPlan` и его валидатор (`domain/join_plan.py`) переиспользовать, не дублировать. Протащить `QueryPlan` в артефакт solve так, чтобы `validate_sql`/`execute_query`/`finish` сверяли SQL именно с код-собранным планом, а не с «планом из текста модели».
2. **`EntityResolver`, глоссарий и DDL из снимка:** подключить существующий `EntityResolver` (`application/services/entity_resolver.py`) к планированию solve через `table_metadata` из `PermissionStore`; явные сущности вопроса добавляются в обязательные таблицы (ACL — до неоднозначности, без угадывания при ambiguous). Правила глоссария сохранить по D-054/D-055: совпавший термин даёт только таблицу-якорь (`glossary:<термин>`), `referenced_tables` глоссария — ACL-декларация, а не кандидаты запроса; несовпавший глоссарий кандидатов не добавляет. DDL/описания брать из текущего снимка `agent_schema_snapshot`; шумовой корпус (`NOISE`) не становится знанием/кандидатом плана (D-026/D-040), но retrieval-замер не подменять.
3. **Полные инструменты контекста:**
   - `inspect_schema` — таблицы/колонки/типы/описания/DDL из снимка + (если доступно) `display_name`/алиасы из метаданных каталога; только разрешённые таблицы/колонки; при частичных правах на колонки DDL таблицы не раскрывается; отсутствие/повреждение снимка — fail-closed наблюдение, не пустой мир.
   - `search_knowledge` — управляемый фильтр видов документов (опционально, с безопасным дефолтом), проверка `top_k`/длины запроса, гибридный поиск с правами и провенансом; шум не выдаётся модели как знание; сбой эмбеддинга/хранилища — безопасное наблюдение.
   - `find_join_paths` — кандидаты путей из активного графа с фильтром `allowed_tables`, **фильтрацией кандидатов** по обязательным таблицам (сущности + якоря глоссария) и честным однотабличным вариантом; возвращает типизированные кандидаты/`QueryPlan`, а не только сырые пути; связи не выдумываются, недоступные таблицы не существуют в мире агента, разрыв графа/отсутствие пути — честное наблюдение.
4. **Сценарные q6/q8 на целевом ядре:** воспроизвести проверенные правила V5 без старого LLM-ранжирования:
   - q6 (товары/выручка): «Топ-5 товаров по выручке» / «Какие товары покупали клиенты из РФ...» — обязательные таблицы `products` (сущность вопроса) и `orders` (якорь глоссария «выручка»/фильтр `orders.status`); короткий путь `order_items↔products` без `orders` не предлагается; план включает `orders → order_items → products` (и `customers` для вопроса о клиентах).
   - q8 (выручка/число заказов по месяцам): однотабличный `orders` с `edges=[]` (`single_table=true`), без fanout-JOIN `order_items`; несовпавший глоссарий, few-shot и шум не раздувают кандидатов.
5. **Тесты на фейках и scripted-LLM:** unit-тесты планирования/инструментов (q6, q8, ACL, неоднозначность, деградация метаданных, снимок, однотабличный путь, запрет выдуманных рёбер) + scripted-сценарий ReAct, где наблюдения `search_knowledge`/`inspect_schema`/`find_join_paths` ведут к выбору корректного плана/таблиц и SQL; старые тесты `test_plan_joins.py` и целевые `test_react_tools.py`/`test_react_solve_e2e.py` остаются зелёными (общие детерминированные правила не должны разъехаться между V5 и target).

Сознательно НЕ делается:
- возврат `PlanJoinsService`/LLM-ранжирования как обязательного шага target или старых узлов FSM в runtime;
- `check_cost`, ремонт SQL, `ask_clarification` (S11008–S11009);
- финальная доводка `finish`/`interpret`/SSE-панелей (S11010);
- новые БД-миграции/изменение снимка схемы и MVP-обвес; удаление V5-кода (S11013).

### Правила для исполнителя

1. Работать только на ветке `feat-102-react-tools`; `milestone/v5`/`milestone/mvp` не изменять. Runtime-путь остаётся единым: `build_target_fsm`/`container.answer_question`; не добавлять селектор графа/`AGENT_MODE`/`node_overrides`/старые сервисы в runtime.
2. Границы слоёв: типы/валидация плана — domain без IO/LLM; планирование, инструменты, правила кандидатов — application через существующие порты (`PermissionStore`, `SchemaSnapshotStore`, `SchemaGraphStore`, `VectorStore`); сборка — composition; `uv run lint-imports` обязателен.
3. Модель выбирает действие и таблицы по наблюдениям, но рёбра/ключи/типы джойнов и валидный план строит код из активного графа; выдуманная связь отклоняется. Права deny-by-default во всех инструментах и при фильтрации путей/кандидатов.
4. Общие правила с V5 (EntityResolver, якоря глоссария, фильтрация кандидатов) выносить в один application-хелпер/сервис, а не копировать второй раз; V5 `PlanJoinsService` может использовать тот же хелпер, но target не зависит от его LLM-ранжирования.
5. Наблюдения — недоверенные данные: ограничивать размер, не логировать SQL/строки/PII/секреты; ошибки инструментов — безопасные структурированные наблюдения без деталей инфраструктуры.
6. Числа/лимиты — именованные константы с комментарием; тесты без реального LLM и без обязательного Docker; при изменении публичных контрактов/событий — синхронные docs; `make check` зелёный.

## Предусловия

- [x] S11006 закрыта: `test -f solution/sessions/archive/S11006_session.md` → exit 0; батч 2 смержен в `milestone/target-arch`
- [x] `git branch --show-current` → `feat-102-react-tools`; HEAD содержит `milestone/target-arch` с целевым runtime и feat-101 `passing`
- [x] `feat-102` в `feature_list.json` есть; при старте сессии перевести `not_started` → `active` (фича остаётся `active` до S11010; WIP=1 — других активных фич нет)
- [x] `make check` зелёный (baseline; при наличии Docker — с поднятой инфрой или явно зафиксировать skip)
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: Типизированный `QueryPlan` и единый план solve

Ввести доменный `QueryPlan` (таблицы, `JoinPlan`/zero-edge, `single_table`, обязательные таблицы/якоря, `graph_version`, допущения — минимально необходимое, без дублирования полей `JoinPlan`), добавить валидацию/совместимость с существующим `SolveArtifact`. Протащить `QueryPlan` через `validate_sql`/`execute_query`/`finish` так, чтобы артефакт solve содержал код-собранный план, согласованный с SQL; старые поля/тесты сохранить или синхронно обновить. Однотабличный план — валидный zero-edge `JoinPlan`, а не отсутствие плана.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_react_contract.py src/tests/unit/test_react_tools.py   # passed
uv run lint-imports   # exit 0
```

### Task 2: Полные инструменты контекста и планирования

Доработать `inspect_schema`, `search_knowledge`, `find_join_paths` в `application/services/react_tool_handlers.py` (и каталог/схемы при необходимости):
- `inspect_schema`: метаданные каталога (алиасы/display_name) + снимок, описания/DDL, строгий ACL по таблицам/колонкам, fail-closed при отсутствии/повреждении снимка; не раскрывать DDL таблицы при частичных правах на колонки.
- `search_knowledge`: опциональный фильтр видов документов, лимиты query/top_k, гибридный поиск с правами/провенансом; шум не становится знанием; безопасные ошибки эмбеддинга/хранилища.
- `find_join_paths`: подключить `EntityResolver` + `table_metadata` и правила глоссария D-054/D-055; фильтровать пути по обязательным таблицам, поддерживать однотабличный вариант, возвращать типизированные кандидаты/`QueryPlan`; разрыв/отсутствие пути — честное наблюдение; ACL deny-by-default.
Вынести общие детерминированные правила кандидатов/якорей в один application-хелпер (использовать и в target, и в V5 `PlanJoinsService`, чтобы тесты q6/q8 не разъехались); LLM-ранжирование V5 в target не переносить.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_react_tools.py src/tests/unit/test_plan_joins.py   # passed
uv run pytest -q src/tests/unit/test_entity_resolver.py   # passed
```

### Task 3: Сценарные тесты q6/q8 и scripted ReAct

Добавить/расширить unit-тесты (`src/tests/unit/test_react_planning.py` или согласованный файл):
- q6: «Топ-5 товаров по выручке» и «Какие товары покупали клиенты из РФ в 2026 году?» — обязательные `orders` (якорь глоссария/фильтр) и `products` (сущность), короткий путь без `orders` отфильтрован, итоговый план 3/4 таблицы; шум в top-8 не ломает кандидатов (D-026/D-040).
- q8: «Выручка и число заказов по месяцам 2026 года» — однотабличный `orders`, `single_table=true`, без fanout-JOIN; несовпавший глоссарий/few-shot/шум не дают кандидатов.
- Права/неоднозначность: ACL-фильтр до резолва, ambiguous не угадывает, недоступная таблица не появляется в путях/кандидатах, ошибка метаданных не расширяет права.
- Scripted-LLM ReAct-сценарий: наблюдения `search_knowledge`/`inspect_schema`/`find_join_paths` меняют следующее действие (выбор таблиц/пути/SQL); `validate_sql`/`execute_query`/`finish` проходят с выбранным планом; старый V5 pipeline не вызывается.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_react_planning.py src/tests/unit/test_react_tools.py src/tests/unit/test_react_solve_e2e.py   # passed
make check   # EXIT=0
```

## Критерии приёмки

- [x] `QueryPlan` типизирован и согласован с `JoinPlan`/`SolveArtifact`; SQL валидируется/исполняется/завершается против код-собранного плана, выдуманные рёбра невозможны.
- [x] `inspect_schema`/`search_knowledge`/`find_join_paths` — полные, с ACL deny-by-default, снимком/DDL и метаданными каталога; шум не выдаётся за знание/кандидата.
- [x] q6 и q8 сценарии воспроизведены на целевом ядре: q6 сохраняет обязательный якорь `orders` и таблицу товаров, q8 даёт однотабличный `orders` без fanout-JOIN; старые регрессии `test_plan_joins.py` зелёные.
- [x] Scripted ReAct-сценарий показывает влияние наблюдений на выбор плана/действия; старый V5 pipeline в runtime не участвует.
- [x] `make check` зелёный; `feat-102` остаётся `active`; продолжение зафиксировано в `progress.md` и отчёте.

## Ловушки

1. **Второй планировщик:** не оставлять LLM-ранжирование `PlanJoinsService` обязательным для target и не строить план из SQL-текста модели без проверки графа; типы/рёбра — код из активного графа.
2. **Глоссарий как список таблиц:** `referenced_tables` глоссария — ACL-декларация, не кандидаты запроса (D-055). Иначе q8 снова получит `order_items` и fanout-JOIN; совпавший термин даёт только якорь.
3. **Шум и few-shot:** шумовой корпус не должен становиться кандидатом/знанием для модели, но поиск не подменять фильтром, ломающим замер; few-shot/DDL/связи дают свои таблицы по правилам.
4. **EntityResolver:** сначала ACL, затем неоднозначность; при shared alias/переполнении капа не угадывать (`tables=()`), а не выбирать «наугад первую».
5. **Однотабличный путь:** пустой `edges` — валидный план (`single_table=true`), а не ошибка; `validate_sql`/`execute_query` должны принимать его без требования JOIN.
6. **Снимок и ACL:** DDL-блок таблицы не показывать при частичных правах на колонки; отсутствие/повреждение снимка — fail-closed наблюдение; данные каталога метаданных не должны расширять права.
7. **Дрейф правил V5/target:** не копировать логику кандидатов/глоссария в третий раз; вынести общий helper и убедиться, что старые q6/q8-тесты V5 и новые целевые тесты проверяют одни правила.
8. **Состояние фичи:** активировать `feat-102` на старте; не закрывать её в S11007; на закрытии — `bash scripts/clean-state-check.sh . feat-102`.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ canon-check architect (needs-decision → rulings R1–R3 приняты, новый ADR не нужен): R1 — `QueryPlan` (`domain/query_plan.py`) = `join_plan: JoinPlan` + `required_tables` (tables/single_table — properties; zero-edge single-table уже валиден), кандидаты — внутренний exclude-канал `ToolObservation` → `SolveState.plan_candidates`, SQL-план по-прежнему строится кодом из графа и при наличии кандидатов обязан совпасть с одним из них по набору таблиц и `graph_version`, иначе ретраибельное `sql_validation_failed`; без кандидатов — текущее поведение, `candidate_id` в аргументы не добавлять; `QueryPlan` в `SolveArtifact` (совместимость `join_plan`) и в allowlist checkpointer с roundtrip; единый ассемблер «путь+семантика→JoinPlan» с LEFT-ориентацией и temporal для V5, target и `find_join_paths` (правка поведения `validate_sql` осознанно в S11007, регресс-тесты); R2 — глоссарий target через `VectorStore.get_by_kind(GLOSSARY)` без эмбеддинга (поведенческое отличие от V5 — D-067), общий application-хелпер `plan_candidates.py` (V5 делегирует; без импорта `plan_joins_service`; `EntityResolver` не двигать); R3 — аддитивный `ToolContext.question` из act (`rewritten_question or question`, не в трассе) + `plan_candidates`; `search_knowledge` — `doc_kinds` (NOISE запрещён) + post-filter NOISE (замер не меняется); `inspect_schema` — метаданные каталога (display_name/aliases) с деградацией без расширения прав; `find_join_paths` — кап кандидатов 5, детерминированный порядок; docs security v2.13 + ARCHITECTURE факт S11007; метрики ADR-014 §4.7 — S11010; D-067]
- REVIEW-GATE: [✅ Ready to merge (Yes) + 640bc8c..4db2a62; первичное ревью 640bc8c..de8478e — With fixes (2 Important / 5 Minor) → fix-волна 4db2a62 → re-review de8478e..4db2a62 — Yes, 0 Important/Critical]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Task 1: `domain/query_plan.py` — `QueryPlan` (`join_plan: JoinPlan` + `required_tables`, свойства `tables`/`single_table`/`graph_version`/`assumptions`, `covers_required`, `query_plan_matches_join_plan`); `domain/solve.py` — `SolveArtifact.query_plan` (совместимые `join_plan=` before-validator и свойство `join_plan`, `with_validation`/`with_execution` принимают `query_plan`/`required_tables`), `SolveState.plan_candidates`, `ToolObservation.query_plans` (`exclude=True`, внутренний канал); `ports/tool.py` — `ToolContext.question`/`plan_candidates` (additive); `application/services/plan_candidates.py` — общий детерминированный хелпер (глоссарий D-054/D-055, кандидаты/слияние сущностей, `orient_chain`/`is_renderable`, единый `build_join_plan_from_edges` с LEFT-ориентацией/temporal/usage_notes/mandatory_predicates, `path_sort_key`); `solve_sql_validation.py` — сборка через общий ассемблер, `SolveSqlCheck.query_plan`, сверка SQL-плана с кандидатами `find_join_paths` по набору таблиц + `graph_version` (иначе ретраибельный `sql_validation_failed`), без кандидатов — прежнее поведение; `plan_joins_service.py` делегирует `_candidate_tables`/`_merge_entity_tables`/`_glossary_requirements`/`_hit_edge_ids`/`_build_plan`/`_orient_chain` общему хелперу; `valkey_checkpointer.py` — `QueryPlan` в `_CHECKPOINT_MSGPACK_TYPES`. `test_react_planning.py` (`TestQueryPlan`, `TestPlanCandidatesHelper`), `test_valkey_checkpointer.py` (+QueryPlan/plan_candidates roundtrip).
  - Task 2: `react_tool_handlers.py` — `inspect_schema` (`permission_store.table_metadata`: `display_name`/`aliases`/описание только по разрешённым таблицам, деградация при `RightsUnavailableError`); `search_knowledge` (опциональный `doc_kinds` в схеме каталога — `noise` отклоняется, пустой список отклоняется; post-filter `NOISE` из наблюдения модели при неизменном `search` (`doc_kinds=None`, `top_k=8`)); `find_join_paths` — `EntityResolver` (`table_metadata` в пределах прав, ambiguous не угадывается), якоря глоссария `VectorStore.get_by_kind(GLOSSARY)` (ACL-фильтр `_document_visible`, D-055: `referenced_tables` глоссария не кандидаты), слияние обязательных таблиц в кандидаты, фильтрация путей по обязательным таблицам (короткий путь без якоря отсечён), однотабличный вариант, кап 5, детерминированный порядок, типизированные `QueryPlan` в `ToolObservation.query_plans` + компактный `plans` в payload, безопасные наблюдения сбоев графа/метаданных/хранилища; `build_base_tool_handlers` передаёт `permission_store`/`vector_store`/`EntityResolver`; `tool_catalog.py` — `SearchKnowledgeArgs.doc_kinds`, обновлённые описания инструментов; `react_solve_nodes.py` — act передаёт `question` (`rewritten_question or question`) и `plan_candidates`, переносит `observation.query_plans` в `SolveState.plan_candidates`, чистит историю. `test_react_planning.py` (`TestInspectSchemaMetadata`, `TestSearchKnowledgeTarget`, `TestFindJoinPathsTarget`, `TestSqlValidationMatchesCandidates`), `test_react_tools.py` обновлён под payload планов.
  - Task 3: `test_react_planning.py` — q6 («Топ-5 товаров по выручке»: `orders`+`products` обязательны, короткий `order_items↔products` отсечён, план 3 таблицы; «Какие товары покупали клиенты из РФ…»: 4-табличный план), q8 (однотабличный `orders`, `edges=[]`, `single_table=true`, `order_items` отсутствует даже при несовпавшем глоссарии/шуме), ACL/ambiguous/деградации метаданных и хранилища/ошибка графа/кап 5 и детерминированный порядок, scripted ReAct (`build_container`: `search_knowledge → find_join_paths → validate_sql → execute_query → finish`, наблюдения меняют следующее действие, `solve.plan_candidates`/`artifact.query_plan`, `plan_joins` не вызывается, шум не доходит до модели). `TestPlanCandidatesHelper` — D-055/D-026, LEFT-ориентация, INNER после LEFT отклонён, temporal-допущения. Всего в `test_react_planning.py` 36 passed после fix-волны; `test_react_tools.py` 39 passed, `test_plan_joins.py` зелёный.
  - Review fix-волна (`4db2a62`): Important #1 — `find_join_paths` жёстко фильтрует пути/однотабличные планы по `required_tables` (нет покрывающего пути → `plans=[]`, `query_plans=()`), `_match_candidate` требует `covers_required()`; Important #2 — `finish` проверяет `covers_required()`, совпадение `artifact.query_plan.join_plan` с текущими `plan_candidates` и таблицы SQL (аудит) с планом; Minor #1 — `is_renderable` без `KeyError`/типизированный `ValueError` при неполной семантике; Minor #2 — слот под single-table сохранён в капе 5; Minor #3 — пин `graph_version` до/после чтения путей и семантики + различение version-only/table mismatch в issues; Minor #4 — удалены мёртвые алиасы/реэкспорты в `plan_joins_service.py`; Minor #5 — сервисные тесты `SolveSqlValidationService.check` на LEFT/temporal/развёрнутый путь/INNER после LEFT; добавлены регресс-тесты (9 новых, всего 36 в `test_react_planning.py`).
  - Docs (тем же коммитом `de8478e`): `docs/security.md` v2.13 (строка контекстных инструментов S11007); `docs/ARCHITECTURE.md` (факт S11007 + строки services/ports/domain); `docs/quality-document.md` (строка `services/plan_candidates`); `DECISIONS.md` D-067 (в стартовом коммите `1d29d2f`).
  - Коммиты: `1d29d2f` (старт S11007, активация feat-102, ARCH-GATE/rulings D-067), `de8478e` (реализация, тесты, docs), `4db2a62` (fix-волна ревью + регресс-тесты); рабочее дерево чистое, `make check` зелёный.
  - Самопроверки: `uv run pytest -q src/tests/unit/test_react_contract.py src/tests/unit/test_react_tools.py src/tests/unit/test_plan_joins.py src/tests/unit/test_entity_resolver.py` → 177 passed (baseline); `uv run pytest -q src/tests/unit/test_react_planning.py` → 36 passed (после fix-волны); `uv run ruff check src` / `ruff format --check src` / `uv run lint-imports` → чисто, 10 kept/0 broken; финальный `make check` на `4db2a62` → EXIT=0 (1822 passed / 16 skipped / 1 warning — Docker-инфра поднята во время review-волны, DB/integration-тесты прошли), self-tests OK.
  - Живой smoke с реальным LLM/шлюзом не выполнялся (правило: реальный шлюз в тестах не вызывается); DB-интеграция и unit/fakes/MemorySaver пройдены в `make check`.
- Отклонения от плана:
  - R1: `QueryPlan` живёт в `SolveArtifact.query_plan` (legacy `join_plan=`/`.join_plan` совместимы), кандидаты — внутренний exclude-канал `ToolObservation.query_plans` → `SolveState.plan_candidates`; SQL-план по-прежнему строится кодом из графа и при наличии кандидатов сверяется по набору таблиц + `graph_version` (без кандидатов — текущее поведение); `candidate_id` в аргументы не добавлялся; `validate_sql` переведён на общий ассемблер с LEFT-ориентацией/temporal (поведенческая правка осознанно в S11007, D-067, регресс-тесты).
  - R2: глоссарий target читается через `VectorStore.get_by_kind(GLOSSARY)` без эмбеддинга (поведенческое отличие от V5 retrieval top-8 — записано в D-067); общий хелпер `plan_candidates.py`, V5 `PlanJoinsService` делегирует (без импорта V5 в target), `EntityResolver` не переносился.
  - R3: `ToolContext.question`/`plan_candidates` (additive, вопрос не трассируется; act передаёт `rewritten_question or question`); `ToolContext` расширен также `plan_candidates` (нужно для сверки SQL с кандидатами, R1).
  - `search_knowledge`: дефолтный `doc_kinds=None` + post-filter NOISE (замер не меняется); `doc_kinds` от модели валидируется схемой (NOISE/пустой список отклоняются).
  - Метрики ADR-014 §4.7 (доля вопросов, где наблюдение изменило действие) в S11007 не заводились — подтверждено, что это зона S11010 (события/метрики ReAct), отдельный BL не нужен.
  - Живой smoke с реальным LLM не выполнялся (реальный шлюз не вызывается в тестах); DB-интеграция прошла в `make check` (инфра поднята).
- Перенесено в другие сессии:
  - S11008 — SQL-контур: `check_cost` (EXPLAIN без ANALYZE), протокол пробы/финала `execute_query`, ремонт SQL по наблюдениям, M1/капы; регресс-тесты fan-out/CASE/second-lock.
  - S11009 — `ask_clarification`, interrupt/checkpoint/resume, лимит раундов 2, терминал `clarification`.
  - S11010 — `finish`/`interpret`/терминалы, события и метрики ReAct §4.7, closure `feat-102` (`make verify-feature F=feat-102`), BL-105/SSE-панели.
  - S11012 — учёт в A/B поведенческого отличия глоссария `get_by_kind` (D-067); S11013 — удаление V5/legacy (`plan_joins_service` делегирует общему хелперу до cleanup).
