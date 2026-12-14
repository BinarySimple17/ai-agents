# S99039 — ДЗ-05 по ревью: терминал уточнений, кап вызовов, ответ в план

Этап: веха V4 (сдача ДЗ-05) — доводки по внешнему ревью артефактов | Владелец: агент (решения — куратор) | Зависимости: S04, S08, S14, S15 (узлы FSM), S27 (сборка артефактов hw-05) | Оценка: 1.5 | Статус: [ ] не начата
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

Предмет — шесть замечаний внешнего ревью к сданным артефактам ДЗ-05 (`hw-05/README.md`,
`hw-05/run-log.md`) на HEAD `6e703f2` ветки `harness/v3-port-v4`, плюс отдельный разбор
капа LLM-вызовов. Сессия закрывает три содержательных дефекта FSM и три дефекта
артефактов. Код FSM уже собран: 11 узлов реализованы, 4 — заглушки (`plan_query`,
`generate_step_sql`, `merge_results`, `check_cost`); живые прогоны шести вопросов лежат
в `.harness/v4-run/` (вне git) и служат эталоном «до».

| Замечание ревью | Задача | Суть |
|---|---|---|
| 3.1 переусложнение, нет «ядра 5 шагов» | Task 1 | в шапке README — «11 + 4», отдельный блок «минимальный сценарий ДЗ» |
| 3.4 непроверяемость цифр | Task 2 | run-log: чем остановлен q4, вызовы по узлам, вывод `make check` |
| 3.2 q4 не завершается (`outcome=None`) | Task 3 | `clarify_rounds` + терминал `clarification` после 2 уточнений |
| 3.3 кап 8 при легитимном потолке 9 | Task 4 | кап 10 + адаптивный лимит внутри узлов, инвариант «факт ≤ кап» |
| 3.3 ответ уточнения не доходит до плана (S08) | Task 5 | `rewritten_question` → `plan_joins` |
| 3.1–3.4 устаревшие артефакты после фиксов | Task 6 | пересборка README/run-log по новым прогонам, ревью |

Что **не** делается: декомпозиция T1 (`plan_query`/`generate_step_sql`/`merge_results`)
и пороги T2 (`check_cost`) — это feat-012/feat-017 (V6), рёбра остаются заглушками;
исторические ДЗ-01…ДЗ-04 и `.docs/` не трогаются; новый eval-сет не заводится.

### Правила для исполнителя

1. Ветка `harness/hw05-review` от `harness/v3-port-v4` (порт ещё не в `milestone/v4`; после
   его мержа — перебазировать на `milestone/v4`). Мерж — в `milestone/v4` по команде владельца.
2. Поведение FSM меняется — **ARCH-GATE до кода обязателен** (canon-check, не N/A): меняются
   `docs/prd.md` FR-8 и `docs/diagrams/state-agent.md` (v1.9), плюс запись в `DECISIONS.md`
   на каждый из двух лимитов (раунды уточнений, кап вызовов).
3. Любая цифра в `hw-05/run-log.md` — только из трейса (`llm.complete`, `visited_nodes`,
   `budget_used`) или из `make check`. Ручных цифр «на глаз» не бывает.
4. Живые прогоны — только пробой `.harness/v4-run/run_probe.py` (наружу — `RUN_SLUGS=q4_acl_degrade`);
   сырые логи остаются вне git, в артефакт идут выдержки.
5. `.docs/` — READ ONLY (D-011): расхождение с hw-01 §6 («≤ 8 вызовов») фиксируется решением
   в `DECISIONS.md`, исторический текст не правится.

## Предусловия

- [ ] Порт V3→V4 в ветке: `git merge-base --is-ancestor 6e703f2 HEAD && echo ok` → `ok`
- [ ] `make check` зелёный (baseline репозитория)
- [ ] Эталон «до» сохранён: `ls .harness/v4-run/q*.log | wc -l` → `6`
- [ ] Инфра поднята: `docker compose up -d --wait valkey` и PostgreSQL/Neo4j проекта; LM Studio отвечает
- [ ] Решение куратора по капу записано (Task 4): по умолчанию **10** (наблюдаемый потолок 9 + 1 запас); альтернатива 12 — если хотим покрыть M1-потолок генератора (5 вызовов)
- [ ] Сессия СТАРТУЕТ: статус шапки → «◐ в работе», ARCH-GATE резолвлен ДО кода (canon-check ✅)

## Задачи

### Task 1: README — честная шапка и «минимальный сценарий 5 шагов» (замечание 3.1)

`hw-05/README.md`:

- первый абзац — «15 узлов канона: **11 реализованных** (`resolve_access`, `clarify`,
  `plan_joins`, `build_skeleton`, `generate_sql`, `validate_sql`, `execute_sql`,
  `compact_result`, `interpret_result`, `diagnose_error`, `degrade`) **+ 4 заглушки**
  (`plan_query`, `generate_step_sql`, `merge_results`, `check_cost`)»;
- новый раздел сразу после шапки — **«Минимальный сценарий ДЗ — 5 шагов»**: mermaid на пять
  узлов (`resolve_access → clarify → plan_joins → generate_sql → interpret_result`) и один
  абзац, привязывающий эти шаги к фактическому маршруту q1 (строка из run-log), с пометкой
  «проверки между шагами (`validate_sql`, `execute_sql`) — обязательные, не опциональные»;
- таблица 15 узлов остаётся, но помечается как «расширение до канона» (`<details>`).

**✅ Самопроверка:**

```bash
grep -n "11 реализованных" hw-05/README.md          # ≥1 строка в первом абзаце
grep -n "Минимальный сценарий ДЗ" hw-05/README.md    # раздел есть
python - <<'PY'                                      # все относительные ссылки и якоря живые
import re, pathlib
p = pathlib.Path("hw-05/README.md"); t = p.read_text(encoding="utf-8")
bad = []
for m in re.finditer(r"\]\(([^)\s]+)\)", t):
    lnk = m.group(1)
    if lnk.startswith(("http", "#")): continue
    path, _, frag = lnk.partition("#"); f = (p.parent / path).resolve()
    if not f.exists(): bad.append(lnk)
print("OK" if not bad else bad)
PY
```

---

### Task 2: run-log — «до»-факты, остановка q4, оплата вызовов по узлам (замечания 3.4)

`hw-05/run-log.md`, без пересъёма прогонов (артефакт описывает состояние «до»):

- §7: явно — q4 остановлен **пробой** (`while result.paused and rounds < 4`), не TTL
  (сессия живая), не `recursion_limit` (10 узлов из 50), не дедлайн; вывод — «терминала
  для повторяющихся уточнений в FSM нет, поэтому q4 и стал предметом Task 3»;
- §10: новая таблица «вызовы по узлам» из трейса (clarify / plan_joins / generate_sql /
  diagnose_error / interpret_result / degrade по каждому прогону) + строка сверки
  `count(llm.complete) == budget_used.llm_calls` (сходится во всех шести: 5/8/6/5/8/9);
  отдельно — что `plan_joins` зовёт LLM не на каждом визите (детерминированный путь при
  единственной цепочке), поэтому «1 на визит» считать нельзя;
- §11: фактический хвост `make check` (команда + последние строки вывода), а не перечень команд.

**✅ Самопроверка:**

```bash
grep -n "остановлен" hw-05/run-log.md                # причина остановки q4 названа
python - <<'PY'                                       # сверка метрики с трейсом по 6 прогонам
import re, pathlib
for f in sorted(pathlib.Path(".harness/v4-run").glob("q*.log")):
    t = f.read_text(encoding="utf-8")
    n = t.count("llm.complete:"); b = int(re.search(r"budget=(\{.*?\})", t).group(1).split(":")[1].split(",")[0])
    assert n == b, (f.name, n, b)
print("budget == trace: 6/6")
PY
```

---

### Task 3: терминал повторяющихся уточнений (замечание 3.2)

- `src/text_to_sql_agent/domain/entities.py`: поле `clarify_rounds: int` (владелец — `clarify`,
  в шапке-карте владения рядом с `clarify_question`);
- `src/text_to_sql_agent/application/services/clarify_node.py`: в ветке `ClarifyOutcome.CLARIFY`
  — `"clarify_rounds": (state.get("clarify_rounds") or 0) + 1`; на resume-визите **не** растёт;
  в начале visit-1 — предохранитель: `clarify_rounds >= MAX_CLARIFY_ROUNDS` → вопрос не
  задаётся, `clarification_needed=True`, `error={"class": "clarify_rounds_exhausted", ...}`;
- `MAX_CLARIFY_ROUNDS = 2` — именованная константа в `clarify_node.py` с обоснованием
  («два уточнения — предел терпения; третье превращается в допрос»); `routing.py` **не
  меняется** — «флаг без вопроса» уже ведёт в `terminal_clarification`;
- текст пользователю: `src/apps/cli.py` — ветка по `error.class == clarify_rounds_exhausted`
  («уточнение не удалось за 2 раунда, переформулируйте вопрос»), иначе остаётся общий текст про TTL;
- канон: `docs/diagrams/state-agent.md` → v1.9 (у ребра `clarify → clarification` второй повод),
  `DECISIONS.md` — решение «потолок уточнений = 2» с альтернативами (1/3, TTL-only).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_clarify.py src/tests/unit/test_graph.py -q   # зелёные, включая новый тест
uv run python -m apps.cli "Сколько премий получили сотрудники в 2026 году?" --fsm \
    --token "$TOKEN_U_LOGIST" 2>&1 | tail -20    # clarification + clarify_rounds_exhausted
```

---

### Task 4: пересчёт капа и адаптивный лимит внутри узлов (замечание 3.3)

- `src/text_to_sql_agent/config/settings.py`: `fsm_max_llm_calls` 8 → **10**, комментарий
  переписан арифметикой: наблюдаемый потолок нормального ретрай-прогона =
  `clarify 1 + plan_joins 1 + generate 3 + diagnose 2 + interpret 2 = 9`, запас 1 — на лишний
  визит планера или `degrade`; M1-потолок генератора (5 вызовов) остаётся за капом и
  завершается `budget_stop` — это работа предохранителя, не дефект;
- адаптивный лимит: `make_generate_sql_node(..., llm_cap=...)` и
  `make_interpret_result_node(..., llm_cap=...)` получают `settings.fsm_max_llm_calls`
  (`int`, не `FSMGuardCaps` — слой application не тянет orchestration); в узлах
  `allowed = max(1, llm_cap - budget_used.llm_calls)`, сервисы принимают
  `max_attempts=min(MAX_ATTEMPTS, allowed)`; `llm_guard` остаётся как есть (`used >= cap` —
  вход запрещён);
- синхронизация упоминаний «≤ 8»: `routing.py`, `m1_policy.py`, `stub_nodes.py`,
  `clarify/diagnose_error/plan_joins/generate_sql` сервисы (докстринги), `entities.py`,
  `container.py`, `docs/ARCHITECTURE.md`, `docs/prd.md` (FR-8), `docs/diagrams/state-agent.md`;
- `DECISIONS.md`: «кап 10 — пересчёт после того, как интерпретатор стал двухвызовным, а
  генератор — до пяти попыток; прежние 8 верны для политики «одна попытка на визит»».

**✅ Самопроверка:**

```bash
grep -rn "≤ 8 LLM\|8 вызовов" src docs | grep -v "\.harness"   # пусто (все упоминания пересчитаны)
uv run pytest src/tests/unit/test_graph.py src/tests/unit/test_settings.py \
  src/tests/unit/test_container_wiring.py src/tests/unit/test_interpret.py -q
uv run pytest src/tests/unit/test_budget_invariant.py -q   # новый: факт <= cap при жадном моке
```

---

### Task 5: ответ уточнения доходит до планера (замечание 3.3, S08)

- `clarify_node.py`, resume-ветка: `"rewritten_question": f"{question}; уточнение: {answer}"`
  (детерминированно, без LLM; поле в `AgentState` уже есть);
- `plan_joins_node.py`: `question = state.get("rewritten_question") or state.get("question")`
  — для retrieval и для ранжирования; `generate_sql`/`interpret_result` продолжают читать
  исходный вопрос (ответ обязан отвечать на заданный);
- `DECISIONS.md` + `state-agent.md`: снятие пометки «переписывание вопроса — вне скоупа S08»;
- живой пересъём q2 и q6 после фикса — зафиксировать факт, не ожидание (если план остался
  `orders × customers`, это данные, а не повод откатывать строку).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_plan_joins.py src/tests/unit/test_clarify.py -q
RUN_SLUGS=q2_four_table,q6_four_table_try PYTHONUTF8=1 uv run python .harness/v4-run/run_probe.py | tail -40
```

---

### Task 6: пересборка артефактов и верификация

- `hw-05/run-log.md`: §1 (маршруты и исходы «после»), §5/§7 (q4 → `clarification`), §10
  (вызовы ≤ 10, инвариант), §11 (`make check`);
- `hw-05/README.md`: §Ограничения — убрать закрытые пункты (цикл уточнений, кап 9 при 8),
  оставить честные (LM Studio — одна модель, планёр недетерминирован, `probe` — не узел);
- `make check`; ревью диапазона `code-reviewer`; `progress.md` + отчёт сессии.

**✅ Самопроверка:**

```bash
make check                                            # exit 0
git diff --stat HEAD~$(git rev-list --count HEAD --not milestone/v4 2>/dev/null || echo 1)
```

## Критерии приёмки

- [ ] q4 завершается `clarification` с `error.class = clarify_rounds_exhausted` после не более двух заданных вопросов (живой лог)
- [ ] Ни один прогон не превышает `fsm_max_llm_calls`: инвариант `budget_used.llm_calls <= cap` проверен тестом и живым q6
- [ ] `count(llm.complete)` из трейса совпадает с `budget_used.llm_calls` во всех прогонах run-log
- [ ] README: «11 реализованных + 4 заглушки» в первом абзаце, раздел «Минимальный сценарий ДЗ — 5 шагов», все ссылки и якоря живые
- [ ] run-log: остановка q4 названа, вызовы по узлам сведены, хвост `make check` приложен
- [ ] `plan_joins` использует `rewritten_question` — юнит-тест + живой прогон q2/q6
- [ ] `DECISIONS.md`: два новых решения (раунды уточнений, кап 10); `state-agent.md` v1.9; `prd.md` FR-8 и `ARCHITECTURE.md` синхронизированы
- [ ] `make check` зелёный; REVIEW-GATE ✅; фичи не меняются (сессия без фичи)
- [ ] Ни одного упоминания «≤ 8 LLM-вызовов» в `src/` и `docs/` не осталось

## Ловушки

1. **«8» живёт в 15 местах** — `settings.py:133`, `routing.py:95`, `m1_policy.py:18`, `stub_nodes.py:68,183`, докстринги четырёх сервисов, `entities.py:81`, `container.py:253`, `ARCHITECTURE.md:53`, `prd.md` FR-8, `state-agent.md:127,137`, три теста. Менять одним коммитом с D-записью, иначе доки разъедутся.
2. **`interpret_result` на локальной модели делает два вызова всегда** (первый `finish_reason: stop` без tool call, второй — `tool_calls`): во всех четырёх прогонах с интерпретацией. Ограничение «один вызов» превращает нормальные прогоны в `incomplete` — не выбирать как «дешёвый фикс капа».
3. **`plan_joins` зовёт LLM не на каждом визите** (детерминированный путь при единственной цепочке): q2/q3/q5/q6 — ноль, q1 — один, q4 — по одному на четыре визита. Метрику считать из трейса, а не по «1 вызов на визит».
4. **`clarify_rounds` инкрементить только при формулировке вопроса**, не на resume — иначе ответ пользователя сам себя выталкивает в терминал.
5. **Терминал `clarification` должен различать причину**: без ветки по `error.class` CLI скажет «ответ на уточняющий вопрос не получен», хотя ответы были — это ложь пользователю.
6. **Тесты-константы капа падают законно** (`test_settings.py:293`, `test_graph.py:47,219,539`): обновлять вместе с решением, не «подкручивать» отдельно от канона.
7. **Порт не в `milestone/v4`**: ветка сессии ведётся от `harness/v3-port-v4`; мерж сессии — после мержа порта, иначе конфликт в `generate_sql_service`.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ <verdict: compliant | violations | needs-decision> + <план/файл> | N/A — <причина>]
- REVIEW-GATE: [✅ <Ready to merge? вердикт> + <BASE7>..<HEAD7> | N/A — <причина>]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - [Task: что реально сделано, коммиты, число тестов, live-прогон]
- Отклонения от плана:
  - [что сделали не так, как в задаче, и почему]
- Перенесено в другие сессии:
  - [ID сессии — что перенесено; вне скоупа — BL-NN в solution/backlog/]
