# S67 — Тир B: 4 дешёвых P3 — ритуал и диагностика

Этап: V5 (харнесс-хвост после S66) | Владелец: агент | Зависимости: S66 | Оценка: 1.5 | Статус: [ ] не начата
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

Исполнитель — агент-инженер. Ветка — от `milestone/v5` после merge S66 (make check:
1394 passed / 1 skipped). Закрываются четыре P3-записи «Тир B»: BL-066 (5 Minor
ревью S34), BL-008 (End-фаза гварда: несколько закрытых сессий), BL-034 (правило
«журнал ↔ состояние»), BL-062 (явный список колонок vs каталог).

Сознательно НЕ делается: BL-074 (технический текст `error.message` — нужен выбор
«поле vs канал»), BL-069 (PII-маскирование), BL-087/088/090/091 (продуктовые /
решения владельца), V6-блок (BL-024…033), BL-067/084 (архитектурные волны).

### Правила для исполнителя

1. Один BL = один коммит; закрытие записи (статус + «Закрытие») — в том же коммите.
2. BL-062 — единственная запись, которая может затронуть контракт порта
   `PermissionStore` (`columns_catalog`): ARCH-GATE canon-check обязателен до кода;
   при вердикте «слишком инвазивно» — ruling/отказ записывается в BL-файл, запись
   закрывается решением, а не молчаливым расширением порта.
3. Правки `scripts/**` — только с self-test'ом (`scripts/tests/test-ritual-scripts.sh`,
   `scripts/tests/test-guard-subagents.sh`); поведение при штатном дереве не меняется.
4. BL-034 — только документальная правка ритуала (AGENTS/AGENT-OPERATIONS/
   session-handoff), без кода.

## Предусловия

- [ ] S66 закрыта и влита: `git log --oneline -2` → merge S66 в `milestone/v5`
- [ ] `make check` зелёный (baseline)
- [x] Фичи-зависимости: сессия без фичи, states не меняются
- [ ] Сессия СТАРТУЕТ: статус шапки → «◐ в работе» + ARCH-GATE до кода (canon-check
      architect — из-за BL-062; либо обоснованный N/A, если порт не трогается)

## Задачи

### Task 1: BL-066.5 — формулировка правила перепланирования

`diagnose_error_service.py:330`: «объект в таблицах плана — ошибка генератора
(retry как сейчас)» вызывается при `attempts ≥ MAX_ATTEMPTS` — ретрая уже не
будет. Заменить на «перепланирование не назначается (исход прежний)»; сверить
те же формулировки в `state-agent`-каноне и FIX-020, если они цитируют текст.

**✅ Самопроверка:**

```bash
grep -rn "retry как сейчас" src/ docs/     # пусто
grep -rn "перепланирование не назначается" src/text_to_sql_agent/application/services/
uv run pytest -q src/tests/unit/test_diagnose.py
```

---

### Task 2: BL-066.1 — нормализация `plan_tables` до bare-имён

`diagnose_error_node._plan_tables` (`:82`) трактует план как bare-имена, но не
нормализует: schema-qualified таблица из плана попадёт в «вне плана» → лишний
replan. Применить существующий `_bare_name` в `_plan_tables`; регресс-тест:
план с `public.orders` не даёт ложного «объект вне плана».

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_diagnose.py   # новый кейс зелёный, на до-фиксовом — red
```

---

### Task 3: BL-066.2 — PG-форма «column "x" of relation "y" does not exist»

`diagnose_error_service._PG_COLUMN_MISSING_RE` (`:226`) не распознаёт типовую
форму PG с `of relation`. Добавить альтернативу (не ломая существующую), тест-кейс
в `test_diagnose.py`; правило остаётся fail-closed (нет совпадения — нет replan).

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_diagnose.py
```

---

### Task 4: BL-066.3/4 — дубли шаблона и хелпера rel_id

- `plan_joins_node._PLAN_REPEAT_MESSAGE` (`:68`) vs
  `domain/degradation._PLAN_EXHAUSTED_TEMPLATE`: один шаблон/источник либо
  комментарий-маркер, что node-текст — внутреннее сообщение трейса.
- `plan_joins_node._plan_rel_ids` (`:101`) vs
  `plan_joins_service._failed_rel_ids` (`:216`): один хелпер (на `JoinPlan` или
  рядом) без нарушения слоёв; `lint-imports` зелёный.

**✅ Самопроверка:**

```bash
grep -c "_plan_rel_ids\|_failed_rel_ids" src/text_to_sql_agent/application/services/*.py
uv run pytest -q src/tests/unit/test_plan_joins.py
uv run lint-imports
```

---

### Task 5: BL-008 — End-фаза: несколько закрытых сессий в корне

`scripts/guard-subagents.sh` end-фаза (`CLOSED_LAST`, `:427-455`) при нескольких
✅ в корне молча берёт последнюю по `sort -V`. Добавить WARN (симметрично I3 для
нескольких ◐) и зафиксировать семантику «закрываемая» (ID vs mtime — решение
в запись BL-008); self-test гварда — кейс двух ✅ в корне.

**✅ Самопроверка:**

```bash
bash scripts/tests/test-guard-subagents.sh 2>/dev/null || bash scripts/guard-subagents.sh >/dev/null
bash scripts/tests/test-ritual-scripts.sh
```

---

### Task 6: BL-034 — правило «журнал ↔ состояние» в чеклисте

`docs/AGENT-OPERATIONS.md` (End of Session): добавить пункт «журнальное
утверждение и изменение состояния (файл сессии/реестр) — в одном коммите или
журнал позже факта; для harness-волн — та же сессия/PR»; синхронизировать
формулировку в `AGENTS.md` (End of Session) и `session-handoff.md` при касании.

**✅ Самопроверка:**

```bash
grep -n "журнал" docs/AGENT-OPERATIONS.md AGENTS.md
```

---

### Task 7: BL-062 — явный список колонок сверяется с каталогом

Решение на старте (canon-check): несуществующее имя в явном списке прав сейчас
→ denied («вне прав», degrade без retry), а не hallucination («колонки нет» →
retry с подсказкой). Варианты: (A) сверять явный список с `columns_catalog` и
отдавать hallucination с подсказкой; (B) оставить fail-closed denied (ruling —
закрыть запись отказом с обоснованием). При (A) — правка порта/адаптера
`PermissionStore` + `validate_sql_service` + тесты; ложное «не существует» не
должно зацикливать retry (кап попыток уже есть).

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_validate_sql.py
uv run lint-imports
```

---

### Task 8: ревью, отчёт, закрытие

Закрыть BL-файлы (статус + «Закрытие»), обновить реестр беклога (archive-ссылки
после `make archive`), quality-document, progress.md; `make check` → `code-reviewer`
по диапазону → REVIEW-GATE → `make close-session S=S67 MSG=...`.

**✅ Самопроверка:**

```bash
make check                                  # exit 0
bash scripts/clean-state-check.sh . S67     # OK после закрытия
```

## Критерии приёмки

- [ ] BL-066 (5 пунктов), BL-008, BL-034, BL-062 закрыты с evidence
- [ ] BL-062: ARCH-GATE canon-check до кода; при отказе — ruling записан
- [ ] `make check` зелёный; новые регресс-тесты падают на до-фиксовом коде
- [ ] Реестры: 0 битых ссылок; отчёт и REVIEW-GATE заполнены

## Ловушки

1. BL-062: расширение `PermissionStore` — изменение контракта порта (canon-check);
   не протаскивать каталог в домен и не ломать fail-closed `'*'`-семантику.
2. `_bare_name` в `_plan_tables`: нормализовать только элементы плана, не имена
   объекта из `world` — иначе ложное совпадение.
3. PG-regex: альтернатива не должна матчить `relation "y" does not exist`
   (это другой класс — таблица, не колонка).
4. Дубли шаблонов: не тянуть `domain`-текст в node, если это нарушит смысл
   (node-текст — внутренний трейс); допустим комментарий-маркер.
5. BL-008: WARN не должен становиться FAIL (симметрия I3) и не ломать
   single-closed/archive-fallback.
6. BL-034 — только тексты; не менять механику close-session.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ <verdict: compliant | violations | needs-decision> + <план/файл> | N/A — <причина>]
- REVIEW-GATE: [✅ <Ready to merge? вердикт> + <BASE7>..<HEAD7> | N/A — <причина>]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - [Task: что реально сделано, коммиты, число тестов/ассертов]
- Отклонения от плана:
  - [что сделали не так, как в задаче, и почему; каждое отклонение — осознанное]
- Перенесено в другие сессии:
  - [ID сессии — что перенесено и почему; если в беклог — BL-NN-файл в solution/backlog/]
