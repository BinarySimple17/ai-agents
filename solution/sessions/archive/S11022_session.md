# S11022 — Остаточное качество eval: q02/q24/q19 и p95

Этап: целевая линия, хвосты после S11019 — остаточное качество eval (ветка `harness/target-tails` от `milestone/target-arch`) | Владелец: агент | Зависимости: S11021 | Оценка: 1.5 | Статус: ✅ 2026-12-21
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

В clean-замере S11016 (`7a3c6fa`, полный набор моделей) остались открытые хвосты качества
и производительности (`docs/quality-document.md`, `.harness/eval/ab/s11016-diagnostics.md`):

- **q02-paid-revenue** — `done`, но неверный результат (фильтр/метрика);
- **q24-campaign-revenue-fanout** — `budget_stop` на 10 LLM-вызовах (fanout-сценарий, 1 уточнение);
- **q19-de-units** — accuracy PASS, но `join_ok=false`: лишнее ребро `e_products_items`
  в плане (BL-099, `join_correctness 0.9375` вместо 1.0);
- **NFR-1 p95** — 29829 мс > 20 с (порог не выполнен).

Плюс с 2026-12-20 работаем на all-cheap конфиге (`qwen/qwen4-35b-a3b`, цены 3.62/21):
baseline cheap сохранён в `.harness/eval/cheap-baseline/`, но полный **HW-06 eval 29** на
текущем cheap-контуре ещё не снимался — его нужно прогнать и зафиксировать как текущую
точку (остаточные q02/q24/q19/p95 могут отличаться от полного набора моделей).

Скоуп:
1. Снять clean HW-06 eval 29 на текущем `.env` (all-cheap) и разобрать текущие провалы/
   латентность по трассам (без сырых SQL/строк/PII в отчёте); отдельно сверить q02/q24/q19.
2. Точечно исправить причины в рамках существующих 8 инструментов/капов/контрактов:
   промпты/описания/наблюдения/`find_join_paths`/`plan`/`finish`/интерпретация,
   маршрутизация шагов и снижение p95 без ослабления безопасности; при исправлении
   q19 — закрыть BL-099 по его критерию (не добавлять `e_products_items` без потери recall).
3. Добавить регрессионные тесты, синхронизировать `docs/quality-document.md`/канон,
   выполнить clean mini-eval 12 + HW-06 eval 29 на финальном коде, `code-reviewer`,
   закрыть сессию (и BL-099, если закрыт по критерию).

Сознательно НЕ делается:
- изменение датасетов/gold/порогов/health-гейта, подгонка под кейсы, dataset-литералы в runtime (D-076 R3);
- новые инструменты/поля/капы без ADR; ослабление ACL/deny-by-default/read-only/валидатора/`finish`;
- возврат к V5/pipeline; проверка гипотезы сложной схемы (решение владельца 2026-12-21 — вне скоупа);
- правка `hw-*` (D-080) и `.docs/` (D-011).

### Правила для исполнителя

1. Работать на ветке `harness/target-tails` от `milestone/target-arch`; runtime — целевой
   ReAct; не менять модели/провайдера в `.env` (all-cheap) и не подменять провайдера при сбоях.
2. Не менять эталонные датасеты/пороги/health-гейт и gold; правки — общие, покрыты тестами;
   при изменении промптов/планировщика — регрессии и clean-замер на финальном коммите.
3. Сохранять артефакты eval в `.harness/eval/cheap-runs/s11022/` (вне git), не перезаписывая
   `.harness/eval/cheap-baseline/`; в отчётах не печатать сырые SQL/строки/PII/секреты.
4. Если цель по q02/q24/q19/p95 не достигнута — описать остаточный разрыв и причину без
   подгонки; `make check` зелёный до ревью; доки/беклог/отчёт — в той же сессии.
5. **Уровни изменений (D-076 R1):** A — свободно: текст `_REASON_SYSTEM_PROMPT`, рендер
   `_build_messages`, `description`/`Field(description=…)`, форма payload в существующих
   полях `ToolObservation`; B — с регрессиями и ACL-негативами: порядок/фильтрация
   кандидатов (кап 5 фиксирован), подсказки валидатора, компакция наблюдений; C — стоп
   и отдельный canon-check/ADR: новый инструмент или поле аргумента (`extra="forbid"`),
   предзаполнение промпта схемой/знаниями/кандидатами в обход шлюза и аудита,
   предвыполненные кодом шаги/принудительный порядок инструментов, рёбра `react_graph`/
   `react_routing`, `_role_for_attempt`/`m1_policy`/капы, LLM в `interpret`, подъём
   лимитов размера, любые правки eval (датасеты/gold/верификатор/пороги/health). ARCH-GATE
   сессии — ✅ по canon-check батча (не N/A), т.к. меняются промпты/планировщик/поведение.

## Предусловия

- [x] S11021 закрыта: `test -f solution/sessions/archive/S11021_session.md` → exit 0
- [x] Текущий `.env` all-cheap (все три роли `qwen/qwen4-35b-a3b`); инфра/шлюз доступны для eval
- [x] `.harness/eval/cheap-baseline/metadata.json` и артефакты S11016 (`.harness/eval/ab/s11016-hw06/`, `s11016-diagnostics.md`) доступны
- [x] `make check` зелёный (./init.sh 2026-12-21: EXIT=0, 1604 passed / 1 skipped, ruff/format/lint-imports 10/10, guard 89, rituals 38/38)
- [x] Сессия СТАРТУЕТ: статус шапки → «◐ в работе», ARCH-GATE резолвлен ДО кода

## Задачи

### Task 1: Clean HW-06 eval 29 на all-cheap и диагностика остатков

На финальном коммите до изменений прогнать
`uv run --env-file .env python -m apps.eval_run --dataset src/tests/eval/datasets/hw06/evaluation.json --out .harness/eval/cheap-runs/s11022/hw06-before`
(артефакты вне git); проверить `agent.git_rev`/`git_dirty=false`/`indeterminate=0`/`ACL-leak=0`.
Разобрать q02/q24/q19 и p95 (латентность/число шагов/LLM-вызовы) по трассам и `report.json`;
сверить с S11016-диагностикой. Краткая безопасная диагностика —
`.harness/eval/cheap-runs/s11022/diagnostics.md`.

**✅ Самопроверка:**

```bash
test -f .harness/eval/cheap-runs/s11022/hw06-before/report.json && test -f .harness/eval/cheap-runs/s11022/diagnostics.md   # exit 0
```

### Task 2: Исправления качества/латентности и регрессионные тесты

По диагностике внести минимальные общие правки в промпты/описания/наблюдения/планировщик/
`finish`/детерминированную интерпретацию: корректный фильтр/метрика q02; устойчивое
прохождение q24 без budget_stop (меньше лишних шагов/уточнений, не ослабляя капы);
точность плана q19 (BL-099: без лишнего `e_products_items` при сохранении recall;
критерий BL-099 переформулировать под целевой `find_join_paths`/решение владельца —
не закрывать его по одному q19); снижение p95 ниже 20 с (меньше лишних LLM-вызовов/
компактнее наблюдения). Добавить/обновить регрессионные тесты; синхронизировать канон/доки
тем же коммитом; если правка попадает в зону C (R4) — стоп до canon-check/ADR.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_react_tools.py src/tests/unit/test_react_solve_e2e.py src/tests/unit/test_tool_catalog.py src/tests/unit/test_interpret.py src/tests/unit/test_validate_sql.py   # passed
make check   # EXIT=0
```

### Task 3: Clean-замер на cheap, сверка, ревью и закрытие

На финальном закоммиченном коде (`git_dirty=false`) прогнать clean mini-eval 12 и HW-06 eval 29
в `.harness/eval/cheap-runs/s11022/mini/` и `.../hw06-after/`; зафиксировать метрики
(`success`, `execution_accuracy`, `join_correctness`, `health`, `p95`, `avg cost`, `ACL-leak=0`,
`indeterminate=0`, `injection_scene_done=0`, ReAct-шаги) и сравнение с `hw06-before`/S11016.
**Жёсткий gate (R3 canon-check):** пороги feat-104 (accuracy ≥0.8, join ≥0.85, health ≤0.05,
success ≥0.8) + `ACL-leak=0` + `indeterminate=0` + `injection_scene_done=0` на финальном
коде в объявленном конфиге; перезаписать evidence `feat-104` (`make verify-feature F=feat-104`
после чистого HW-06 29) либо оформить re-baseline отдельным решением владельца. По p95:
если не вышли в <20 с — отдельное явное решение владельца по NFR-1 (принятое отклонение в
`prd`+`RISKS`), иначе release-готовность не подтверждается (R2 canon-check). Обновить
`docs/quality-document.md`, `progress.md`; `code-reviewer`, гейты, `make close-session S=S11022`.

**✅ Самопроверка:**

```bash
test -f .harness/eval/cheap-runs/s11022/mini/report.json && test -f .harness/eval/cheap-runs/s11022/hw06-after/report.json   # exit 0
make check   # EXIT=0
```

## Критерии приёмки

- [x] Clean HW-06 eval 29 на all-cheap снят до/после, `git_dirty=false`, `indeterminate=0`, `ACL-leak=0`, `injection_scene_done=0`; диагностика q02/q24/q19/p95 записана (без сырых SQL/строк/PII).
- [x] Внесённые исправления общие, покрыты регрессионными тестами, не меняют датасеты/gold/пороги/health-гейт и не ослабляют безопасность/капы/инструменты; BL-099 переформулирован под целевой контур/решение владельца (не закрыт только по q19).
- [x] Метрики после зафиксированы и сравнены: пороги feat-104 + ACL/indeterminate/injection выполнены на финальном коде; evidence `feat-104` перезаписано (clean HW-06 29 `b215733`: success 1.0, accuracy 1.0, join 0.9375, health 0.0; evidence в `feature_list.json`; `make verify-feature` — no-op при state=passing); q02/q24/q19 исправлены или разобраны; p95 измерен (30191 мс > 20 с — вынесено на явное решение владельца по NFR-1, S11023/R2).
- [x] `make check` зелёный; `code-reviewer` пройден (REVIEW-GATE), отчёт заполнен; `make close-session S=S11022`.

## Ловушки

1. **Не подгонять датасеты/пороги/gold/health** и не добавлять dataset-литералы в промпт/код (R3 D-076); изменение поведения — только общими правилами/кодом.
2. **Капы/безопасность не ослаблять:** `budget_stop` на q24 лечится сокращением лишних шагов/уточнений и качеством планирования, а не повышением капа 10/90с/2₽ или отключением проверок.
3. **p95 на cheap:** латентность зависит от шлюза и числа шагов; измерять честно на одном окружении, не сравнивать разные наборы моделей как один замер; при `429` — повторить позже, не менять провайдера.
4. **q19/BL-099:** нельзя ломать recall остальных кейсов ради precision; проверять join-correctness по всему eval 29, а не только по q19.
5. **Артефакты/секреты:** новые прогоны — в отдельные каталоги `.harness/eval/cheap-runs/s11022/`; baseline не затирать; сырые SQL/строки/PII/токены в отчёт не печатать.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ canon-check батча 2026-12-21 (verdict `needs-decision`, findings R1–R9 внесены в план/сессии; R1 закрыт D-082 в S11020; R4 — уровни D-076 R1 A/B/C, зона C — стоп до canon-check/ADR; R2 — p95<20 с либо явное решение владельца; R3 — жёсткий gate и перезапись evidence feat-104) — `docs/plans/2026-12-21-target-tails-batch.md` §Canon-check
- REVIEW-GATE: ✅ Ready to merge? Yes — fb59140..12cbc5c; re-review после фикс-волны b215733: Critical 0 / Important 0 / Minor 3 (Minor 1–2 закрыты docs-синком, Minor 3 — регресс-тест условного напоминания; замечания к clean-замеру на b215733 сняты)

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Clean HW-06 eval 29 на all-cheap (before `c041837`, `git_dirty=false`): success 0.875, accuracy 0.7083, join 0.6875, health 0.1034, p95 75534 мс, avg 0.1294 ₽, ACL-leak=0, indeterminate=0, injection_scene_done=0; degrade 1 (q06), budget_stop 2 (q09/q24), `clarify_rounds=0`; диагностика q02/q06/q07/q08/q09/q11/q19/q24 — `.harness/eval/cheap-runs/s11022/diagnostics.md` + `diag_one.py` (вне git).
  - Изменения уровня A (D-076 R1, без dataset-литералов, без правок датасетов/gold/порогов/health/капов/8 инструментов/ACL/валидатора): `_REASON_SYSTEM_PROMPT` и `_build_messages` (напоминание о `search_knowledge`) в `react_solve_nodes.py` — порядок инструментов (значения `probe`/уточнение ДО `find_join_paths`, после него разведочные SQL запрещены), один `search_knowledge` для определения метрики, запрет повторов и псевдонимов, запрет `validate_sql`/`check_cost` по умолчанию, приоритет явного условия вопроса/уточнения над определением из знаний, JOIN с сущностью и фильтр по её колонке вместо `FOREIGN KEY IS NOT NULL`, строгий `join_type` плана, фильтры вопроса в WHERE/CASE (не в ON), anti-join фильтр в ON, позитивные триггеры `ask_clarification` отдельно от стандартных умолчаний, `probe` не нужен для одной строки/метрики; описания `tool_catalog.py` синхронизированы; тесты `test_react_solve_e2e.py` обновлены.
  - Clean на финальном `b215733` (`git_dirty=false`, после review-fix): HW-06 eval 29 — success **1.0**, accuracy **1.0** (24/24), join **0.9375** (15/16), health **0.0**, avg 0.1294 ₽, p95 **30191 мс**, ACL-leak=0, indeterminate=0, injection_scene_done=0, adv 5/5 PASS, degrade 0, budget_stop 0, 126 LLM-вызовов (avg 4.34, max 8), q10 — 4 шага (near-cap снят), clarify_rounds=2, m1 0; пороги feat-104 выполнены; mini-eval **12/12** (1.7138 ₽, 295.9 с); артефакты `.harness/eval/cheap-runs/s11022/{hw06-before,hw06-after,mini}/`.
  - Ревью `fb59140..22bb1f5`: Critical 0 / Important 5 / Minor 4 → фикс-волна `b215733` (anti-join исключение в правиле ON, разведение probe значений/результата, нейтральные примеры, условное напоминание, тесты user-сообщения/описаний) + docs-синк; повторный clean-замер на `b215733`.
  - BL-099 переформулирован под целевой `find_join_paths` (критерий a/b), остаётся открыт; evidence `feat-104` обновлено; quality-document/model-card v1.15/progress/feature_list синхронизированы; `make check` — 1604 passed / 1 skipped / 1 warning.
- Отклонения от плана:
  - p95 <20 с не достигнут (30191 мс; латентность шлюза 2–30+ с на вызов + 5–8 шагов) — по R2/S11022 требуется отдельное явное решение владельца по NFR-1 (S11023); `make verify-feature F=feat-104` — no-op (state=passing с S11016), evidence перезаписано в `feature_list.json` с clean-метриками S11022.
  - q02/q07/q08 accuracy исправлены (повторный clean `b215733` дал accuracy 1.0); q19 — `join_ok=false` (BL-099, результат верный); на промежуточном `5d75e05` q02/q07/q08 падали до review-fix.
- Перенесено в другие сессии:
  - S11023 — решение владельца по NFR-1 p95/ADR-014 §5, канон/версии, release-чеклист, проверка BL-096; BL-099 критерий под целевой контур; S11024* — только по решению владельца по BL-115.
