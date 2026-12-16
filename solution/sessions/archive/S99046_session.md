# S99046 — BL-049: ориентация LEFT и nullable-инвариант плана джойнов

Этап: V5 — BL-049 шаг 1 (ветка `harness/hw05-to-v5`, линия V5/HW-06; безопасная ориентация путей, честный отказ) | Владелец: агент | Зависимости: S99045 | Оценка: 1.0 | Статус: ✅ 2026-12-16
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

BL-049: `plan_joins` копирует `join_type` из реестра, а направление обхода пути
берёт из retrieval (`find_join_paths`), поэтому для `left`-ребра
`employees–bonuses` порядок `bonuses,employees` даёт неверный
`FROM bonuses LEFT JOIN employees` (сотрудники без премии исчезают). Отдельно:
в линейной цепочке `LEFT JOIN`, за которым идёт `INNER JOIN` по nullable-стороне,
молча отсекает null-extended строки. Сейчас q5 проходит лишь за счёт удачного
порядка retrieval; инварианта нет.

Скоуп этой сессии — только шаг 1 BL-049 (дефект класса):
1. В `plan_joins` нормализовать ориентацию пути кодом ДО ранжирования: путь
   считается рендеримым, только если каждое `left`-ребро идёт
   `left_table → right_table` реестра и ни одно `inner`-ребро не затрагивает
   таблицу, ставшую nullable после `left` (для линейного пути — inner до left).
   Из двух прохождений линейной цепочки (прямое/обратное) выбирается валидное;
   если валидного нет — путь отбрасывается; если не осталось рендеримых путей —
   честный FAIL «не найден рендеримый порядок цепочки» (не тихая неверная цифра).
   Ограничение шага 1: звёзды/деревья с >=2 `left`-рёбрами (общая сохраняемая
   таблица) и перестановка ветвей не поддерживаются — честный FAIL; residual
   записан в BL-049 шаг 2 / ADR-006 v1.15.
2. В `validate_join_plan` (domain, без семантики реестра) — defense-in-depth
   nullable-инвариант: после `left` его `to_table` становится nullable; любой
   последующий `inner`, затрагивающий nullable-таблицу, — нарушение. Направление
   left проверяется при сборке плана, где семантика реестра уже есть.
3. Тесты: нормализация в обе стороны, отказ при невыразимой цепочке, инвариант
   валидатора, скелет рендерит `FROM employees LEFT JOIN bonuses`.

Сознательно НЕ делается:
- Шаг 2 BL-049 (модель выбирает набор рёбер/дерево, покрытие «звезды» п.4,
  переупорядочивание звёзд/деревьев с несколькими `left`) — отдельная фича,
  ждёт решения владельца; `JoinPlan`/`build_skeleton` звезду уже поддерживают,
  пробел в перечислении кандидатов — не этот дефект.
- Не вводятся `RIGHT JOIN`, новые поля схемы/плана, изменения промпта/тула
  ранжирования и реестра.
- `hw-04/**`, `hw-05/**`, `hw-06/**`, `.docs/` не трогаются; BL-097 не переснимается.

### Правила для исполнителя

1. Изменения в `plan_joins_service.py`, `domain/join_plan.py`, тестах и документах
   затронутых контрактов (ADR-006 v1.15, `DECISIONS.md`, ссылка в `docs/prd.md`);
   comment-only правки допустимы в `application/ports/schema_graph_store.py`
   (докстринг `JoinEdge`), `infrastructure/graph/neo4j_graph_store.py`
   (докстринг `_build_path`), `domain/join_plan.py` (`JoinPlanEdge`).
2. Общее правило, не частный кейс: никаких проверок по именам таблиц
   (`employees`/`bonuses`) — только по `join_type` и `left_table/right_table`
   семантики. Значение `join_type` вне `{inner,left}` — fail-closed (не рендерим).
3. Нормализация — до pre-rank/капа и до `_ranking_payload`, чтобы модель видела
   только корректно ориентированные кандидаты; для `inner`-путей исходная
   ориентация предпочитается (регресс hw-04: `customers←orders→campaigns`).
4. Не менять порядок/состав ретраев M1, S34-исключение и бизнес-clarify;
   `required_tables`/`EntityResolver` не затрагивать. Правило nullable —
   один доменный хелпер + константы `JOIN_INNER`/`JOIN_LEFT` (без дубля логики).
5. Звёзды/деревья с >=2 `left`-рёбрами не поддерживаются в шаге 1 — честный FAIL;
   зафиксировать как residual в ADR-006/BL-049, не костылить именами/кейсами.

## Предусловия

- [x] S99045 закрыта: `test -f solution/sessions/archive/S99045_session.md` → exit 0
- [x] baseline `make check` зелёный (подтверждается ./init.sh)
- [x] Фичи-зависимости отсутствуют (сессия без фичи); активных фич в WIP нет
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅)
- [x] `make check` зелёный после правок (см. задачи)

## Задачи

### Task 1: Нормализация ориентации LEFT-пути в `plan_joins`

В `domain/join_plan.py` — константы `JOIN_INNER`/`JOIN_LEFT`, `JoinChainStep`
(rel_id, from_table, to_table, join_type) и **один** доменный хелпер
`join_chain_issues(steps)` (nullable-инвариант + fail-closed `join_type` вне
контракта). В `plan_joins_service.py` после загрузки `sem_by_rel` (до
`pool`/pre-rank) для каждого пути проверить прямое и обратное прохождение
линейной цепочки (тот же набор `rel_id`/вес): `left`-ребро допустимо только в
направлении `sem.left_table → sem.right_table`, плюс `join_chain_issues` пуст.
Валидное прохождение становится `JoinPath` кандидата (порядок рёбер/таблиц
нормализуется, исходная ориентация предпочитается); невалидное — не попадает в
`pool`. Если пул опустел из-за невыразимых ориентаций — `_fail` с причиной
«не найден рендеримый порядок цепочки» (не «длиннее лимита»). Обновить
докстринги `JoinEdge`/`_build_path`/`JoinPlanEdge` (симметрия — только inner;
left ориентируется до плана). Тесты в `test_plan_joins.py`: оба порядка
кандидатов для `employees–bonuses`, `inner→left` сохраняет ориентацию,
`left→inner`/left против реестра отбрасываются, невыразимая цепочка → FAIL,
регресс «inner-only путь не разворачивается».

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_plan_joins.py -q   # зелёный, новые тесты
```

---

### Task 2: Nullable-инвариант в `validate_join_plan`

`validate_join_plan` вызывает `join_chain_issues` по рёбрам плана (без семантики
реестра): после `left` его `to_table` становится nullable; `inner` (и любой
не-left), затрагивающий nullable-таблицу, — нарушение с человекочитаемым текстом
для M1/отчёта. Тесты в `test_plan_joins.py` (там живут юнит-тесты
`validate_join_plan`): `left→inner` по nullable отклоняется, `inner→left` и
`left→left` проходят, unknown `join_type` отклоняется. На старом коде новые
тесты падают (регресс-доказательство).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_plan_joins.py src/tests/unit/test_validate_sql.py -q
```

---

### Task 3: Документы и полная проверка

В том же коммите, что и код: ADR-006 v1.15 (§4 — направление left/цепочка,
residual звёзд/деревьев в шаг 2 BL-049, строка статуса), `DECISIONS.md`
(короткая запись), ссылка `docs/prd.md` FR-2 «ADR-006 §4 v1.15, S99046»;
синхронизировать `docs/quality-document.md`, feat-009 behavior (без смены
state), `progress.md`, BL-049 (residual). Прогнать `make check`,
`make verify-feature F=feat-009` (и при «already passing» — точную команду
верификации вручную с записью evidence), живой q5 на облачном `.env` (CLI) —
ответ `done` при обоих порядках кандидатов (юнит-прогон обоих порядков обязателен;
живой — штатный). Закрыть сессию, при находках — BL-файл в беклог.

**✅ Самопроверка:**

```bash
make check   # exit 0
uv run --env-file .env python -m apps.cli "..."   # q5 (или эквивалент) — done, 5 сотрудников
```

## Критерии приёмки

- [x] Путь с `left`-ребром всегда собирается в направлении реестра; оба порядка кандидатов дают `employees LEFT JOIN bonuses`
- [x] Inner-only путь сохраняет исходную ориентацию (регресс hw-04 `customers←orders→campaigns`)
- [x] Невыразимая ориентация (`left` против реестра / inner по nullable) не попадает в план; при отсутствии рендеримых путей — честный FAIL «не найден рендеримый порядок цепочки»
- [x] `validate_join_plan` отклоняет inner по nullable-таблице; регресс-тесты падают на старом коде
- [x] `make check` зелёный; `verify-feature F=feat-009` / точная верификация; q5 на `.env` — `done`; документы синхронизированы в коммите с кодом
- [x] Сессия без фичи: states не меняются, ARCH-GATE/REVIEW-GATE заполнены, сессия закрыта

## Ловушки

1. `validate_join_plan` не получает семантику реестра — направление `left` против реестра проверяется в нормализации сервиса, а не в доменном валидаторе; не тащить `EdgeSemantics` в domain (общий доменный хелпер принимает нейтральные `JoinChainStep`).
2. Прямой/обратный путь — это один и тот же путь (`JoinPath.tables` производное от `edges`); при развороте пересобрать `JoinPath`, а не менять только `tables`.
3. `JoinPlanEdge` после разворота должен нести ключи своей таблицы (`_columns_for_direction` уже делает это по направлению); не забыть, что `fanout_one_side`/`join_type` остаются из семантики.
4. Не сломать `required_tables`/S34-фильтр: они работают по множеству таблиц/`rel_id` — нормализация до них не меняет множество; при отбрасывании путей проверить, что S34 не теряет альтернативы.
5. Не менять порядок путей/победителя для inner-сценариев hw-04: нормализация inner-путей не должна разворачивать их без причины (предпочитать исходную ориентацию, если она валидна).
6. `join_type` вне `{inner,left}` (дрейф реестра, напр. `LEFT`) — не рендерим (fail-closed); нормализация возвращает путь, только если helper не выдал нарушений.
7. Шаг 1 — только линейная цепочка (прямой/обратный обход); звёзды/деревья с >=2 `left`-рёбрами (общая сохраняемая таблица) честно FAIL-ят, residual — в BL-049 шаг 2 / ADR-006, не добавлять перестановку ветвей в этот фикс.
8. Ветка `harness/hw05-to-v5` — линия V5/HW-06 после переноса HW-05; merge/PR не выполняются без команды владельца.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ canon-check architect S99046: compliant (2026-12-16) — слои чистые (нормализация в services по портам, `EdgeSemantics` в domain не тащится), nullable-инвариант по `plan.edges` корректен для лево-глубокого скелета, `validate_sql` наследует; findings учтены в плане: scope = линейная цепочка + residual в BL-049 шаг 2/ADR-006 v1.15, докстринги port/adapter в allowlist, unknown `join_type` fail-closed, общий доменный хелпер+константы, тесты в test_plan_joins, `verify-feature F=feat-009`, регресс inner-ориентации.
- REVIEW-GATE: ✅ code-reviewer Ready to merge: Yes (0C/0I/3M; Minor 1–3 → BL-098) + `0767eb5..cd89b7f`

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Определение: `domain/join_plan.py` — `JOIN_INNER`/`JOIN_LEFT`, `JoinChainStep`, единый `join_chain_issues` (nullable-инвариант + fail-closed `join_type`), вызов из `validate_join_plan`; `plan_joins_service.py` — `_orient_chain`/`_is_renderable` до pre-rank/капа/промпта, честный FAIL при отсутствии рендеримых путей; докстринги `JoinEdge`/`_build_path`/`JoinPlanEdge` синхронизированы (BL-049 шаг 1, D-057, ADR-006 v1.15, PRD v1.16, quality-document, BL-049/README).
  - Тесты: +9 кейсов в `test_plan_joins.py` (оба порядка `employees/bonuses` → `FROM employees LEFT JOIN bonuses`, разворот цепочки, `inner→left`, `left→inner` FAIL, inner-only ориентация hw-04, nullable-инвариант, unknown join_type); до кода 5 новых отрицательных кейсов падали; `make check` 1489 passed, 1 skipped, EXIT 0; `uv run pytest src/tests/unit/test_plan_joins.py -q` 87 passed.
  - Верификация feat-009: `make verify-feature F=feat-009` → OK (already passing), evidence обновлена точной командой (87 passed, 2026-12-16T13:08:45+03:00); behavior дополнен ориентацией LEFT/nullable.
  - Layer 3: `make mini-eval ARGS="--only q5"` на облачном `.env` — PASS outcome=done, 0.0662 ₽, SQL `FROM employees LEFT JOIN bonuses … WHERE (bonuses.bonus_id IS NULL)`.
  - Коммиты: `cd89b7f` (код+документы+feature_list+BL-049); `0767eb5` — синк `.env.example`/`docker-compose` (15 ₽) из прошлой задачи до сессии.
- Отклонения от плана:
  - `hw-04/**` и `hw-06/**` не тронуты; residual звёзд/деревьев ≥2 `left` вынесен в BL-049 шаг 2 / ADR-006 v1.15 (по warning canon-check).
  - Minor ревью (текст FAIL/сервисные тесты/ADR-индекс) не правились — по AGENTS.md заведён BL-098.
- Перенесено в другие сессии:
  - BL-098 (Minor S99046) — следующая правка `plan_joins`/ADR-индекса; BL-049 шаг 2 и residual звёзд/деревьев — по решению владельца; BL-097 (пересъём `hw-06/**`) остаётся открытым.
