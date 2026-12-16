# S99045 — Снять дубли V5 после мержа HW-05: S61, coverage S60, промпт S62

Этап: V5 — очистка дублей после мержа HW-05 | Владелец: агент | Зависимости: S99044 | Оценка: 1.5 | Статус: ✅ 2026-12-16
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

После мержа `milestone/v4` (HW-05) в `harness/hw05-to-v5` (HW-06/ДЗ-06, ревизия
`7e559c8` + пересъём `8881757`) мини-эвал на облачном контуре из `.env` дал
10/12: q4 нестабилен (после перезапуска 3/3 PASS), q5 падает стабильно.
Причина q5: V5 S61 изменил порядок retrieval-кандидатов (`bonuses,employees`
вместо `employees,bonuses`), а известный BL-049 в `plan_joins` разворачивает
`LEFT JOIN` по порядку обхода (`FROM bonuses LEFT JOIN employees`), хотя реестр
задаёт `employees LEFT JOIN bonuses`.

При этом обновление HW-05 (V4) уже дало:
- `EntityResolver` + алиасы сущностей в `agent_data_sources` (миграция 0016) и
  `_glossary_requirements`/`required_tables` — детерминированный подъём сущностей
  вопроса в план (закрывает задачу S61);
- контекст генератора (DDL-приоритет, few-shot 600, `having`, правило нулевых
  групп) и инструкцию про полные имена — часть промпт-правок S62 дублирует её.

Скоуп сессии — снять дубли V5, не нужные после HW-05, и вернуть мини-эвал:
1. Убрать S61: `lexical_entities.py`, лексическую ногу C из `pgvector_store.py`,
   S61-добавления в `docs/glossary.md` и связанные тесты (юнит + integration).
2. Убрать coverage-слой S60 (`coverage_anchors`, `covered_anchors`, pre-rank по
   покрытию, `_coverage_anchors`/`_coverage`/`_ranked_winner`, предупреждение
   «Не все сущности вопроса вошли в план расчёта») — при сохранении бизнес-гарда
   уточнений S60 (`clarify_text_guard`, бизнес-тексты вопросов, запрет схемных
   имён в вопросе модели).
3. Убрать дублирующую часть промпт-правки S62 (полные имена/алиасы — правило
   один раз); сохранить диагностику диалекта, агрегат стороны «n», GROUP BY,
   `cause=generator`.

Сознательно НЕ делается:
- BL-049 не чинится (известный открытый вопрос направления LEFT, решение
  владельца отдельно); мы убираем лишь триггер — дублирующий S61-порядок;
- S63 `budget_stop`, S65 GROUP BY-валидатор, S34 перепланирование сохраняются;
- `hw-05/**`, `hw-06/**` артефакты не переснимаются (кроме отдельной проверки
  живым прогоном без перезаписи артефактов), `.docs/` READ ONLY (D-011).

### Rulings ARCH-GATE (canon-check architect, needs-decision → закрыто)

- **R1 (blocker 1).** Снятие coverage-слоя S60 — решение владельца в диалоге
  («вооот. давай делать» после разбора дублей V5 после мержа HW-05). Это
  осознанная ревизия канона, не откат к V4: ADR-006 §4 v1.14, ADR-003 §4
  v2.3, новый D-056 взамен D-046 (coverage) и D-047 (лексическая нога).
  Инвариант «непокрытый якорь → допущение» снимается вместе с покрытием;
  `required_tables` из V4-механизмов (`EntityResolver`/`_glossary_requirements`)
  остаётся. `clarify` бизнес-уровня и `clarify_text_guard` сохраняются.
- **R2 (blocker 2).** feat-034 `passing` переписывается под новое поведение
  (остаётся только бизнес-уровень clarify + регрессы q01/q03/q04/q12/q16 и
  ACL); после зелёного `make check` — `make verify-feature F=feat-034` в этой
  сессии (обратного перехода стейта нет, evidence обновляется).
- **R3 (warning).** Приёмка расширяется до eval-сета 29 q
  (`uv run --env-file .env python -m apps.eval_run --dataset src/tests/eval/datasets/hw06/evaluation.json --out .harness/eval/s99045`)
  — не хуже базы 0/29 потерь целевой таблицы, и `make bench-retrieval` —
  hybrid ≥ dense. Живой mini-eval 12 q остаётся обязательным.
- **R4 (note).** Артефакты `hw-06/**` собраны на ревизии `7e559c8` (с S61 и
  coverage); в этой сессии не переснимаются — follow-up-запись беклога
  `BL-097` и фиксация в отчёте сессии/`progress.md`.

### Правила для исполнителя

1. Работать в ветке `harness/hw05-to-v5`; изменения только в `src/` и документах,
   описывающих затронутые контракты (`docs/prd.md`, `docs/observability.md`,
   ADR-ссылки — точечно).
2. S61-файлы (`pgvector_store.py`, `knowledge_sources.py`, `docs/glossary.md`,
   тесты) откатываются к состоянию `milestone/v4` (`33f77ae`) только в части
   S61; V4-правки (α=0.5, kind-фильтры, глоссарий «выручка») сохраняются.
3. Coverage-слой вырезается хирургически; бизнес-тексты clarify и
   `clarify_text_guard` не трогать.
4. После правок — `make index-knowledge` (переиндексация без S61-синонимов),
   q5 и полный мини-эвал; q5 обязан дать `done` и 5 сотрудников.
5. В конце — зелёный `make check`, ревью `code-reviewer`, отчёт и закрытие.

## Предусловия

- [x] S99044 закрыта: `test -f solution/sessions/archive/S99044_session.md` → exit 0
- [x] baseline `make check` зелёный (проверяется на старте ./init.sh)
- [x] Фичи-зависимости отсутствуют (сессия без фичи); активных фич в WIP нет
- [x] Сессия СТАРТУЕТ: статус «◐ в работе» и ARCH-GATE резолвлен ДО кода
- [ ] `make check` зелёный после правок (см. задачи)

## Задачи

### Task 1: Снять S61 — лексическую ногу retrieval и дублирующие данные

Удалить `src/text_to_sql_agent/infrastructure/memory/lexical_entities.py`,
`src/tests/unit/test_lexical_entities.py`; в `pgvector_store.py` убрать
`_LEXICAL_LEG_*`, `_lexical_leg_sql`, ногу C и связанные комментарии; вернуть
`knowledge_sources.py` имя `_SECTION_RE` (если иных V5-правок нет); в
`docs/glossary.md` убрать блок про `Синонимы:` и S61-добавления (термин
«сотрудники», синонимы, добавленную фразу про единицы), сохранив V4-правку
«выручка»; удалить S61-тесты из `test_pgvector_store.py` и
`test_vector_memory.py` (оставить V4-инварианты).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_pgvector_store.py src/tests/unit/test_plan_joins.py -q
grep -rn "lexical_entities\|_LEXICAL_LEG" src/ || true   # пусто
```

---

### Task 2: Снять coverage-слой S60 (оставить бизнес-guard уточнений)

В `plan_joins_service.py` убрать поля `coverage_anchors`/`covered_anchors`,
`_coverage_anchors`/`_coverage`/`_ranked_winner`, coverage-ключ сортировки,
coverage-условие tie, блок uncovered-допущения и возврат полей в результатах;
вернуть `winner = rank_options[ranking.ranking[0]]`. В `plan_joins_node.py`
убрать поля из payload `plan_joins.verdict`. Сохранить бизнес-тексты
`_FAIL_CLARIFY_QUESTION`/`_CLARIFY_TIE_QUESTION`, `_chain_meaning`,
`find_schema_mentions`-fallback и `clarify_text_guard.py`. Обновить/удалить
coverage-тесты в `test_plan_joins.py` и фикстуру в `test_graph.py`. Синхронно
обновить канон (R1/R2): ADR-003 v2.3, ADR-006 v1.14, ADR-007 §4, `docs/prd.md`
(FR-2, статус/ревизии), `docs/observability.md`, `docs/model-card.md` (v1.8,
перемер), `docs/quality-document.md`, диаграммы `state-agent.md`,
`sequence-query.md`, `c4-l3-agent.md`, `DECISIONS.md` D-056,
`feature_list.json` feat-034 (behavior/description) + перезапуск
`make verify-feature F=feat-034`.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_plan_joins.py src/tests/unit/test_graph.py src/tests/unit/test_clarify.py -q
grep -rn "coverage_anchors\|covered_anchors" src/ || true   # пусто
```

---

### Task 3: Убрать дубль промпт-правки S62

В `generate_sql_service.py` оставить правило «полные имена table.column, без
псевдонимов» один раз (не дублировать одинаковые формулировки в промпте и
spec), сохранив правило про PostgreSQL-диалект, агрегат стороны «n», полноту
GROUP BY и пример. Обновить тесты промпта при необходимости.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_generate_sql.py src/tests/integration/test_generate_sql.py -q
```

---

### Task 4: Переиндексация и живая проверка

Выполнить `uv run --env-file .env python -m apps.index_knowledge` (325 док. без
S61-синонимов), затем `uv run --env-file .env python -m apps.mini_eval --only q5`
(ожидается PASS, 5 сотрудников, SQL `employees LEFT JOIN bonuses`), затем
полный `make mini-eval` (ожидается 12/12 либо фиксация отличий в отчёте).
Проверить сценарий HW-06 на облачном контуре из `.env`. По R3 прогнать eval-сет
29 q и `make bench-retrieval` (ожидается не хуже базы: 0/29 потерь целевой
таблицы; hybrid ≥ dense).

**✅ Самопроверка:**

```bash
uv run --env-file .env python -m apps.mini_eval --only q5
make mini-eval
uv run --env-file .env python -m apps.eval_run --dataset src/tests/eval/datasets/hw06/evaluation.json --out .harness/eval/s99045
make bench-retrieval
```

---

### Task 5: Документы, ревью и закрытие сессии

Обновить `progress.md`, `docs/quality-document.md` (при необходимости), завести
`BL-097` (пересъём артефактов `hw-06/**` на ревизии после S99045), заполнить
отчёт и REVIEW-GATE; прогнать `make check`, `make verify-feature F=feat-034`,
диспетчеризовать `code-reviewer`, закрыть
`make close-session S=S99045 MSG=<msg-файл>`.

**✅ Самопроверка:**

```bash
make check
make verify-feature F=feat-034
make close-session S=S99045 MSG=.harness/msg-s99045.txt
```

## Критерии приёмки

- [x] S61 (лексическая нога, `lexical_entities.py`, S61-синонимы в глоссарии) удалён; тесты обновлены
- [x] Coverage-слой S60 удалён; бизнес-guard уточнений и `clarify_text_guard` сохранены
- [x] Дублирующая часть промпта S62 снята; диалект/агрегат n-стороны/`cause=generator` сохранены
- [x] Канон синхронизирован: ADR-003/006/007, PRD, observability, model-card, quality, диаграммы, D-056, feat-034 перепроверен
- [x] `make index-knowledge` выполнен (324 док., 7 glossary); q5 — PASS, полный мини-эвал — 12/12 (1.2040 ₽)
- [x] Eval-сет 29 q — success 0.4167 = база `7e559c8`, accuracy 0.2083→0.375, ACL-leak 0; `make bench-retrieval` — hybrid ≥ dense (core-14 14/14, identifier-16 16/16)
- [x] Сценарий HW-06 на облачном `.env`-контуре — `done` с ответом 400
- [x] `make check` зелёный (1480 passed/1 skipped); ревью `code-reviewer` пройдено; отчёт заполнен
- [x] Фичи: feat-034 behavior обновлён и подтверждён `make verify-feature`; BL-097 заведён

## Ловушки

1. `coverage_anchors` / `covered_anchors` зашиты в `PlanJoinsResult` и
   `test_graph.py` — удалять синхронно, иначе pydantic/тесты упадут.
2. В `docs/glossary.md` S61-правки лежат рядом с V4-правкой «выручка» —
   откатывать файл целиком из V4 нельзя (потеряется V4-определение).
3. После удаления S61 тесты `test_vector_memory.py::…lexical…` и
   `test_pgvector_store.py` про лексическую ногу нужно убрать, а не
   «поправить под новый код».
4. Переиндексация обязательна: без неё в БД останутся S61-документы с
   синонимами и старыми векторами.
5. `q4` mini-eval нестабилен (модель); оценивать q5 отдельно и повторять при
   необходимости.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision → rulings R1–R4 (architect canon-check 2026-12-16): R1 снятие S60/S61 — ревизия ADR-003 v2.3 / ADR-006 v1.14 / D-056 (взамен D-046/D-047), бизнес-guard clarify сохранён; R2 feat-034 behavior обновляется + `make verify-feature F=feat-034`; R3 приёмка + eval 29 q и bench-retrieval; R4 артефакты hw-06/** не переснимаются, BL-097. Замена S61 на V4 EntityResolver/aliases канон-совместима (NFR-4); дубль промпта S62 канон не нарушает.
- REVIEW-GATE: ✅ Ready to merge: Yes (code-reviewer 2026-12-16; диапазон 8881757..6511c2d: ревью 8881757..2428abf — With fixes 0C/1I/3M, Important закрыт тестом единственного правила промпта + 3 Minor сняты коммитом 6511c2d; scoped re-review 2428abf..6511c2d — Yes, 0 находок; make check 1480 passed/1 skipped)

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - S61 снята: удалены `lexical_entities.py` и `test_lexical_entities.py`, третья нога `PgVectorStore.search`, S61-синонимы/термин в `docs/glossary.md`, S61-тесты; `pgvector_store.py`/`knowledge_sources.py`/`port` возвращены к V4 (dense+FTS α=0.5, identifier-gated FTS, V6-карточки), S59-изоляция в `test_vector_memory.py` сохранена; переиндексация — 324 док. (7 glossary).
  - S60 coverage-слой снят из `plan_joins_service.py`/`plan_joins_node.py` и payload: поля `coverage_anchors`/`covered_anchors`, сортировка/tie/победитель по покрытию, uncovered-допущение, helper-методы; сохранены `clarify_text_guard`/`find_schema_mentions`/бизнес-тексты и S34-исключение до среза топ-5; удалены 5 coverage-тестов, S34-тест адаптирован, фикстура `test_graph.py` обновлена.
  - S62: правило `table.column`/запрета псевдонимов оставлено один раз в системном промпте; описания полей `fill_skeleton` возвращены к кратким (V4), диалект PostgreSQL/агрегат стороны «n»/GROUP BY/пример сохранены; тест усилен (`system.count("table.column")==1`, дубль в tools запрещён, `EXTRACT`/`date_trunc`), fake хранит tools; сняты stale-комментарии/заголовок S60/S61/S62 после ревью.
  - Канон обновлён в том же коммите: ADR-003 v2.3, ADR-006 v1.14, ADR-007 §4, prd v1.15 (FR-2/ревизии), observability, model-card v1.8 (перемер), quality-document, диаграммы state/sequence/c4-l3, D-056 (взамен снятых частей D-046/D-047), BL-097 + реестр, feat-034 переписан (бизнес-уровень clarify + EntityResolver/required_tables) и подтверждён `make verify-feature` (already passing) и прямым прогоном 205 passed.
  - Проверки: q5 изолированно PASS (5 сотрудников), полный mini-eval 12/12 (1.2040 ₽, 187.8 с); eval 29 q — success 0.4167 = база `7e559c8`, accuracy 0.2083→0.375, join-correctness 0.375→0.25, ACL-leak 0 (доля clarification та же); bench-retrieval — core-14 hit@5 14/14 (dense=гибрид), MRR/nDCG 0.815/0.848, identifier-16 гибрид 16/16 (dense 13/16), MRR 0.559→0.797, nDCG 0.599→0.840; живой `.env` сценарий — `done`, ответ 400 заказов, маршрут канонический; `make check` — 1480 passed, 1 skipped (EXIT 0), contracts 10/0, self-test 38/0.
  - Коммиты: `2428abf` (код+тесты+канон), `6511c2d` (ревью-фикс теста/комментариев).
- Отклонения от плана:
  - После canon-check architect (needs-decision → rulings R1–R4) снятие S60/S61 проведено как ревизия канона (ADR-003 v2.3, ADR-006 v1.14, D-056) с переписыванием feat-034 и перепроверкой; артефакты `hw-06/**` не переснимались (BL-097).
  - Формулировку правила полных имён в промпте вернул к сильной S62-версии (V4-формулировка дала q6 `degrade` 3 hallucination), но дубль из `fill_skeleton` убран — правило одно.
  - Eval-сет 29 q на бизнес-clarify не даёт 0/29-метрики из отчёта (он показывает success/accuracy/join); зафиксировано сравнение с базой `7e559c8`: success равен, accuracy вырос, join-correctness снизился — честно отражено в model-card/progress/BL.
- Перенесено в другие сессии:
  - BL-097 — пересъём артефактов `hw-06/**` на ревизии после S99045 (ruling R4).
  - BL-049 — направление LEFT в `plan_joins` остаётся открытым (вне скоупа; S61-триггер q5 снят).
