# S99040 — BL-99055: лимит LLM-вызовов во всех узлах

Этап: доводка бюджета после ДЗ-05 (BL-99055) | Владелец: агент | Зависимости: S99039 | Оценка: 1.0 | Статус: ✅ 2026-12-14
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

BL-99055 (остаток F3 canon-check S99039): `generate_sql` и `interpret_result` уже
ограничивают M1-попытки остатком глобального капа (D-043), а `clarify`,
`plan_joins`, `diagnose_error` по-прежнему крутят внутренний цикл до `MAX_ATTEMPTS`
и проверяются только входным `llm_guard`. Узел, вошедший при `used = cap − 1`,
может превысить кап на 2 вызова.

Скоуп сессии — ровно закрытие BL-99055, без новых FSM-рёбер и второго смыслового
капа: тот же `fsm_max_llm_calls` из Settings, тот же остаток визита, что у
generate/interpret, распространённый на три оставшихся узла.

Сознательно НЕ делается: перенос эскалации/резерва в один общий «движок ретраев»
(оверинжиниринг), изменение канона M1 (≤ 3 попыток на узел), правки
`.docs/` (READ ONLY, D-011).

### Правила для исполнителя

1. Единственный источник «сколько вызовов разрешено визиту» — `m1_policy.attempts_within_cap`;
   никаких локальных повторов `max(1, cap - used)` в узлах.
2. `max_llm_calls` сервиса — лимит ВЫЗОВОВ визита (не номер попытки и не «попытки»:
   interpret делает два вызова без M1-попыток) — имя и clamp `max(1, min(MAX_ATTEMPTS,
   max_llm_calls))` те же, что у generate/interpret (D-043).
3. Тексты исчерпания M1 в сервисах не обещают `MAX_ATTEMPTS`, когда лимит срезан —
   число берётся из фактического лимита визита.
4. Трогать только `src/` (services, composition, tests, container) и документы
   бюджета (`docs/diagrams/state-agent.md`, `docs/observability.md`) + журнальные
   пути сессии. FSM-рёбра и Settings-дефолт 10 не меняются.

## Предусловия

- [x] S99039 закрыта: `git log --oneline -1` → `10f9a87 S99039 закрыта: …`; `solution/sessions/archive/S99039_session.md` присутствует
- [x] `make check` зелёный на старте (baseline 1058 passed)
- [x] Фичи-зависимости отсутствуют (сессия без фичи)
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии

## Задачи

### Task 1: `attempts_within_cap` в `m1_policy`

Добавить в `application/services/m1_policy.py`:

```python
def attempts_within_cap(llm_cap: int | None, used_calls: int) -> int:
    """Лимит LLM-вызовов визита: остаток глобального капа (D-043), None — M1-лимит."""
    return MAX_ATTEMPTS if llm_cap is None else max(1, llm_cap - used_calls)
```

Обновить докстринг модуля: фраза «внутренние циклы `clarify`/`plan_joins`/
`diagnose_error` ограничены только входным гвардом (BL-99055)» заменяется на
фактическое поведение (все LLM-узлы ограничены остатком капа).

**✅ Самопроверка:**

```bash
uv run python -c "from text_to_sql_agent.application.services.m1_policy import attempts_within_cap as f; assert f(None, 7) == 3; assert f(10, 9) == 1; assert f(10, 10) == 1"
```

---

### Task 2: узлы — общий расчёт остатка и `llm_cap` у трёх узлов

- `generate_sql_node` / `interpret_result_node`: заменить локальное
  `MAX_ATTEMPTS if llm_cap is None else max(1, llm_cap - used_calls)` на
  `attempts_within_cap(llm_cap, used_calls)` (поведение не меняется).
- `clarify_node`, `plan_joins_node`, `diagnose_error_node`: принять
  `llm_cap: int | None = None`, посчитать остаток из `state.budget_used.llm_calls`
  и передать сервису `max_llm_calls=` (то же имя, что у generate/interpret).
- Композиция (`composition/container.py`): передать
  `llm_cap=settings.fsm_max_llm_calls` в три фабрики — тот же источник, что у
  generate/interpret.

**✅ Самопроверка:**

```bash
grep -n "attempts_within_cap" src/text_to_sql_agent/application/services/*_node.py
grep -n "llm_cap=settings.fsm_max_llm_calls" src/text_to_sql_agent/composition/container.py
```

---

### Task 3: сервисы — лимит попыток визита

`ClarifyService.clarify`, `PlanJoinsService.plan` (ветка `_rank_by_llm`),
`DiagnoseService.diagnose`: параметр `max_llm_calls: int = MAX_ATTEMPTS`;
`call_limit = max(1, min(MAX_ATTEMPTS, max_llm_calls))`; цикл
`for attempt in range(1, call_limit + 1)`. Сообщение об исчерпании M1 —
с фактическим `call_limit`; при `call_limit < MAX_ATTEMPTS` текст называет
причину среза («лимит визита срезан остатком глобального капа») — иначе
«(M1) за 2» в трейсе ложно.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_clarify.py src/tests/unit/test_plan_joins.py src/tests/unit/test_diagnose.py -q
```

---

### Task 4: тест-инвариант по всем пяти LLM-узлам

`src/tests/unit/test_budget_invariant.py`: параметризовать узловые проверки пятью
узлами (жадный мок тратит ровно лимит; `budget_used.llm_calls` после узла = CAP).
Сервисные проверки `max_llm_calls=1` — в тестах своих сервисов (`test_clarify`,
`test_plan_joins`, `test_diagnose`), фейки там уже есть. `test_container_wiring`:
`test_fsm_llm_cap_wired_into_multi_call_nodes` расширить до пяти фабрик
(generate/interpret/clarify/plan_joins/diagnose_error) — иначе потеря проводки
`llm_cap` в composition пройдёт молча.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_budget_invariant.py -q
```

---

### Task 5: документы и закрытие беклога

Все живые утверждения «остальные узлы — только входной гвард» станут ложными — синхрон
в том же коммите:

- `docs/diagrams/state-agent.md`: раздел бюджета (`:128-134`) — все узлы с несколькими
  вызовами на визит (5) ограничены остатком капа; убрать «guard до каждого LLM-вызова»
  (`:114-115`) без оговорки о внутренних попытках; шапка → **v1.10** с D-046;
  ссылка D-046 (`:145`).
- `docs/diagrams/c4-l3-agent.md:137` — та же оговорка.
- `docs/ARCHITECTURE.md:53`, `docs/prd.md:70` — инвариант «факт ≤ кап» для пяти узлов.
- `src/text_to_sql_agent/config/settings.py:138` — комментарий: все многопопыточные
  узлы ограничены остатком капа.
- `hw-05/README.md:167-169` и `:266` — снять «эти два узла»/остаток BL-99055.
- `docs/arch-package.md` → «История»: строка S99040/D-046 по образцу строки S99039.
- `docs/adr/ADR-007-model-cascade.md` → Статус **v1.5** (D-046); `docs/adr/README.md`
  строка ADR-007: «Принято v1.2» → фактическая версия.
- `DECISIONS.md`: D-046 — остаток капа на все пять многопопыточных узлов
  (закрывает остаток D-043/BL-99055; исторические записи D-043 не переписываются).
- `solution/backlog/BL-99055-...md` → статус «закрыт», `make archive`.
- `progress.md` — Current State / What's Done / Evidence.

**✅ Самопроверка:**

```bash
grep -rn "BL-99055" docs/ hw-05/README.md src/text_to_sql_agent/ | grep -v "закрыт"
grep -n "D-046\|v1.10" docs/diagrams/state-agent.md DECISIONS.md
bash scripts/archive.sh          # BL-99055 → solution/backlog/archive/
```

---

### Task 6: верификация и ревью

```bash
make check                                            # зелёный, число тестов выросло
# code-reviewer по диапазону BASE7..HEAD7 после зелёного make check
make close-session S=S99040 MSG=<файл>
```

## Критерии приёмки

- [x] `attempts_within_cap` — единственный источник лимита визита (в узлах нет локальной арифметики остатка)
- [x] Все пять LLM-узлов получают `llm_cap` из композиции; тест-инвариант «факт ≤ кап» и wiring-тест зелёные по всем пяти
- [x] `make check` зелёный; отчёт сессии и REVIEW-GATE заполнены; BL-99055 закрыт и заархивирован
- [x] Фичи закрыты или переданы: сессия без фичи — states не меняются

## Ловушки

1. `clarify` на resume-визите ре-исполняет узел, но уходит в interrupt-ветку (без LLM) — остаток капа считается заново, но не тратится.
2. `max(1, cap - used)` остаётся намеренно: входной `llm_guard` не пропускает `used >= cap`, но прямой вызов узла в тестах мимо ребра должен сохранить одну попытку (контракт вызывающего, не штатный ноль).
3. Текст исчерпания не должен обещать `MAX_ATTEMPTS`, когда лимит срезан: «(M1, 2 из 3 — остаток глобального капа)» — факт, «за 3 попытки» — ложь в трейсе.
4. `diagnose_error` для futile-классов (права/connection) LLM не зовёт — лимит там не расходуется; не добавляйте искусственную проверку.
5. Гейты субагентов — механическая проверка, двухфазная (D-023/D-027): start-фаза кусает только ◐-сессию; end-фаза требует обе строки при закрытии. Не переименовывайте маркеры.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ canon-check (architect, S99040): compliant по дизайну (один кап, сборка в composition, сервисы без state), violations плана закрыты rulings до кода — имя `max_llm_calls` (вызовы, не попытки; D-043), Task 5 расширен до всех живых утверждений (state-agent v1.10 + c4-l3 + ARCHITECTURE + PRD + settings + hw-05 + arch-package + ADR-007 v1.5), wiring-тест на пять фабрик, причина среза в тексте исчерпания; «все LLM-узлы» → «все узлы с несколькими вызовами на визит (5)»
- REVIEW-GATE: ✅ Ready to merge — Yes + `21e3a99..5979213` (полный `21e3a99..6869a15`: 0C/2I/2M → фикс-волна `d824af0`; scoped `6869a15..d824af0`: новый Important → `27cd8d2`; `27cd8d2..022df5e`: Yes; `fbe9ab0`/`5979213` — две косметики из финального ревью, логика не менялась)

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1–2 (коммит 6869a15):** `m1_policy.attempts_within_cap(llm_cap, used_calls)` — единый источник лимита визита; `generate_sql`/`interpret_result` переведены на него без изменения поведения; `clarify`/`plan_joins`/`diagnose_error` принимают `llm_cap` и передают сервисам `max_llm_calls`; `container.py` — пять проводок `settings.fsm_max_llm_calls`.
  - **Task 3–4 (6869a15):** сервисы клампят лимит и обрывают M1-цикл; `test_budget_invariant` параметризован по пяти узлам (жадный мок: факт = кап), `test_container_wiring` спайит пять фабрик, по тесту `max_llm_calls=1` в тестах clarify/plan_joins/diagnose.
  - **Task 5 (6869a15):** D-046, state-agent v1.10, c4-l3, ARCHITECTURE, prd FR-8, settings, ADR-007 v1.5 + реестр ADR, hw-05/README, arch-package; BL-99055 закрыт и заархивирован.
  - **Task 6:** ревью `21e3a99..6869a15` — 0 Critical / 2 Important / 2 Minor; фикс-волна d824af0: тексты исчерпания всех пяти сервисов называют «N из 3 — остаток глобального капа, D-046», инвариант-кейсы clarify/diagnose переведены на остаток 1 (тест кусает потерю проводки), кламп и текст среза вынесены в `clamp_visit_limit`/`visit_limit_note`, битые ссылки BL-99055 → `archive/`. Scoped re-review нашёл новый Important: на FSM-ретрай-визите `generate_sql` текст сообщал «3 из 3» при одном фактическом вызове → число берётся из `calls`, причина «визит FSM-ретрая: одна попытка», регресс в `test_fsm_retry_visit_is_exactly_one_attempt`; плюс границы helpers и ссылка в архиве S99039. `make check` — **1065 passed** (+7 к baseline 1058), lint-imports 10/0.
  - **Доки по внешнему замечанию 3.1–3.3:** run-log — D-046 в шапке и отдельной строкой «после снятия лога, расход не меняет»; формулировка «пять LLM-узлов, из них два с несколькими вызовами на успешном пути, три — в M1-ретраях» во всех живых доках; «чистый прогон» из шапки hw-05/README снят — в логе его нет, q1/q2/q3 идут с двумя ретраями, q5 — с одним.
- Отклонения от плана:
  - Первая редакция текстов исчерпания называла только число попыток без причины среза у generate/interpret — ревью Important-1; закрыто фикс-волной, а не сужением D-046.
  - Изначальный инвариант-кейс clarify/diagnose использовал остаток 3 (= `MAX_ATTEMPTS`) — тест был вакуумным (ревью Important-2); заменён на остаток 1.
  - Дублирование клампа/текста (Minor-1) закрыто сразу, а не отложено в беклог: три копии текста разъехались бы при правке; вынесены два помощника в `m1_policy`.
- Перенесено в другие сессии:
  - Нет. Открытые хвосты ревью: 0; `docs/observability.md` не правился — причина среза уже попадает в существующие payload `detail`/`reason` (ревьюер, set aside).
