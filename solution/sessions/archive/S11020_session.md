# S11020 — Cheap-качество: mini-eval и live ok

Этап: целевая линия, хвосты после S11019 — cheap-качество (ветка `harness/target-tails` от `milestone/target-arch`) | Владелец: агент | Зависимости: S11019 | Оценка: 1.5 | Статус: ✅ 2026-12-21
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

Владелец принял решение дальше работать на cheap-модели: во временном `.env` все три роли
(`MODEL_CHEAP`/`MODEL_MID`/`MODEL_STRONG`) выставлены в `qwen/qwen4-35b-a3b` с ценами
`3.62 / 21` ₽ за 1M токенов. На этом конфиге 2026-12-20 снят baseline (вне git):
`.harness/eval/cheap-baseline/` (`README.md`, `metadata.json`, отчёты и raw):

- standalone mini-eval: **9/12 (75%)**, 1.4313 ₽, 166.77 с; провалы `q2`, `q6`, `q8`;
- HW-06 demo: mini-eval **10/12 (83%)**, 1.5916 ₽, 160.7 с (провалы `q2`, `q8`);
- live `ok` через Envoy: `clarification` вместо `done` (переспросил, исключать ли
  отменённые/незавершённые заказы);
- `guard-acl` PASS; три `guard-inject-*` — известное расхождение ожиданий demo (S11021);
  лимиты `budget_stop` и runtime-валидатор — PASS.

Наблюдаемая просадка cheap-модели:
- `q2` — `done`, но в финальном ответе потеряны названия статусов (`shipped`/`paid`/`cancelled`);
- `q6` — `done`, ответ без названий товаров (только суммы);
- `q8` — `done`, нет помесячной разбивки/чисел 117/105/45; в части прогонов SQL считает
  `COUNT(*)` по всем статусам вместо фильтра метрики;
- live `ok` — лишнее уточнение на стандартном вопросе.

Скоуп:
1. Диагностировать причины по сохранённому baseline/трассам (без сырых SQL/PII в отчёте).
2. Точечно улучшить поведение на cheap в рамках существующих 8 инструментов, капов
   10/90 с/2 ₽, M1≤3 и контрактов: промпты/описания инструментов, компактные наблюдения,
   детерминированная интерпретация/finish-валидация/формулировки; при необходимости —
   безопасная проверка полноты финального ответа без подгонки под датасет.
3. Прогнать clean mini-eval 12 и HW-06 demo/live на cheap на финальном закоммиченном коде,
   сравнить с `.harness/eval/cheap-baseline/`, сохранить новые артефакты и обновить
   `docs/quality-document.md`/`docs/model-card.md` (если менялись промпты/поведение).

Сознательно НЕ делается:
- изменение `.env`-моделей/ролей (остаёмся на all-cheap `qwen/qwen4-35b-a3b`), подмена
  провайдера/шлюза, ослабление ACL/deny-by-default/read-only/лимитов/`finish`-гейта;
- изменение датасетов `hw-05/mini-eval.json`/`eval(hw06)`/gold/порогов/health-гейта;
- добавление dataset-литералов (статусов/названий/чисел gold) в runtime-код/промпт
  (D-076 R3), новые инструменты/поля контракта без ADR;
- правка `hw-*` (D-080) и `.docs/` (READ ONLY, D-011).

### Правила для исполнителя

1. Работать на ветке `harness/target-tails` от `milestone/target-arch`; `milestone/v5`/
   `milestone/mvp` не изменять; runtime-путь — целевой ReAct.
2. Не менять датасеты, gold и пороги; улучшать только поведение агента/промпты/код,
   сохраняя инварианты безопасности и капы. Не «чинить» ответы под конкретные кейсы
   dataset-литералами — изменения должны быть общими и покрыты тестами.
3. Live-прогон — только на текущем `.env` (all-cheap); тесты без реального LLM; секреты/
   DSN/токены/сырые строки не печатать; при `429` внешнего лимита — зафиксировать и
   повторить позже, не менять провайдера.
4. Новые замеры сохранять в `.harness/eval/cheap-runs/s11020/` (вне git), НЕ перезаписывая
   baseline `.harness/eval/cheap-baseline/`; отчёт с `git_dirty=false` на финальном коммите.
5. **Уровни изменений (D-076 R1):** A — свободно: текст `_REASON_SYSTEM_PROMPT`, рендер
   `_build_messages`, `description`/`Field(description=…)`, форма payload в существующих
   полях `ToolObservation`; B — с регрессиями и ACL-негативами: порядок/фильтрация
   кандидатов (кап 5 фиксирован), подсказки валидатора, компакция наблюдений; C — стоп
   и отдельный canon-check/ADR: новый инструмент или поле аргумента (`extra="forbid"`),
   предзаполнение промпта схемой/знаниями/кандидатами в обход шлюза и аудита,
   предвыполненные кодом шаги/принудительный порядок инструментов, рёбра `react_graph`/
   `react_routing`, `_role_for_attempt`/`m1_policy`/капы, LLM в `interpret`, подъём
   лимитов размера, любые правки eval (датасеты/gold/верификатор/пороги/health). ARCH-GATE
   сессии — ✅ по canon-check батча (не N/A), т.к. меняются промпты/поведение.

## Предусловия

- [x] S11019 закрыта: `test -f solution/sessions/archive/S11019_session.md` → exit 0
- [x] **Решение владельца по статусу all-cheap (release-эталон или dev-конфиг) зафиксировано до первого кода** (D-082 + ревизия ADR-007 v1.7 + строка model-card; R1 canon-check); решение владельца 2026-12-21: all-cheap = **dev-конфиг** (release-эталон остаётся ролевой матрицей ADR-007 §4)
- [x] All-cheap конфиг активен: `uv run --env-file .env python -c "from text_to_sql_agent.config.settings import load_settings as l; s=l(); print(s.model_cheap, s.model_mid, s.model_strong)"` → `qwen/qwen4-35b-a3b qwen/qwen4-35b-a3b qwen/qwen4-35b-a3b`
- [x] Baseline сохранён: `test -f .harness/eval/cheap-baseline/README.md && test -f .harness/eval/cheap-baseline/metadata.json` → exit 0
- [x] `make check` зелёный (baseline репозитория: 1578 passed / 16 skipped / 1 warning до правок; после правок — 1582 passed / 16 skipped / 1 warning)
- [x] Сессия СТАРТУЕТ: статус шапки → «◐ в работе», ARCH-GATE резолвлен ДО кода (canon-check architect ✅)

## Задачи

### Task 1: Диагностика cheap-провалов и актуализация progress

Первым docs-коммитом актуализировать `progress.md` Current State/Notes: merge `28c59b7`
в `milestone/target-arch`, переход на all-cheap, сохранённый baseline (R6 canon-check).
Разобрать `.harness/eval/cheap-baseline/` (отчёты, raw, summary, логи) и трассы/артефакты
прогона: причины `q2`/`q6`/`q8` (потеря деталей в `finish`/интерпретации, несогласованный
фильтр метрики в SQL) и лишнего уточнения в live `ok`; отделить дефекты промпта/описания/
наблюдения от ограничений самой cheap-модели. Краткая безопасная диагностика (без сырых
SQL/строк/PII) — в `.harness/eval/cheap-runs/s11020/diagnostics.md`.

**✅ Самопроверка:**

```bash
mkdir -p .harness/eval/cheap-runs/s11020
test -f .harness/eval/cheap-baseline/metadata.json && test -f .harness/eval/cheap-runs/s11020/diagnostics.md   # exit 0
grep -n "28c59b7" progress.md   # merge отражён в Current State/Notes
```

### Task 2: Точечные улучшения cheap-контура и регрессионные тесты

Внести минимальные общие изменения в промпты/описания инструментов/наблюдения/
детерминированную интерпретацию или `finish`-валидацию по итогам диагностики: полный
и согласованный финальный ответ (статусы/имена/разбивка по месяцам, единый фильтр метрик),
отсутствие лишнего уточнения на стандартном вопросе `ok`, без ослабления безопасности,
капов и контрактов. Обновить/добавить unit/e2e-тесты; при изменении промптов —
синхронизировать `docs/model-card.md`/`docs/quality-document.md` (без dataset-литералов
в runtime и без правки датасетов/порогов).

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_tool_catalog.py src/tests/unit/test_react_solve_e2e.py src/tests/unit/test_mini_eval.py src/tests/unit/test_interpret.py src/tests/unit/test_safe_text.py   # passed
make check   # EXIT=0
```

### Task 3: Clean-замер на cheap, ревью и закрытие сессии

На финальном закоммиченном коде (`git_dirty=false`) прогнать clean mini-eval 12 и
live-сценарий `ok` на текущем all-cheap `.env`. Для `ok` использовать
`HW06_DEMO_ONLY=ok HW06_DEMO_DIR=.harness/hw06-demo-s11020 make hw06-demo` (полный
`make hw06-demo` — в S11021 после синхронизации ожиданий injection-сценариев, чтобы
не тащить гарантированные 3 FAIL до S11021); сохранить mini-eval в
`.harness/eval/cheap-runs/s11020/mini/`; сравнить с `.harness/eval/cheap-baseline/metadata.json`.
Зафиксировать результаты в отчёте/`progress.md`/`quality-document`; `code-reviewer` по
диапазону, гейты, `make close-session S=S11020`.

**✅ Самопроверка:**

```bash
test -f .harness/eval/cheap-runs/s11020/mini/report.json && test -f .harness/hw06-demo-s11020/summary.json   # exit 0
make check   # EXIT=0
```

## Критерии приёмки

- [x] Причины `q2`/`q6`/`q8` и live `ok` классифицированы по baseline/трассам; диагностика сохранена вне git (`.harness/eval/cheap-runs/s11020/diagnostics.md`).
- [x] Изменения общие (не dataset-литералы/подгонка; grep по runtime-диффу — пусто), не меняют датасеты/gold/пороги/health-гейт и не ослабляют ACL/deny-list/read-only/лимиты/`finish`; регрессионные тесты зелёные.
- [x] Clean mini-eval 12 и live `ok` на all-cheap прогнаны на финальном коммите `a94e459` (`git_dirty=false`), артефакты сохранены в `.harness/eval/cheap-runs/s11020/` и `.harness/hw06-demo-s11020/`, сверены с baseline; результат: demo embedded mini **12/12**, live `ok` **done**, standalone mini 11/12 (q11 `budget_stop` из-за латентности шлюза 47.9/81.3 с > дедлайн 90 с; на `e3d0628` standalone был 12/12) — честный остаток; guard-acl не перепроверялся (`HW06_DEMO_ONLY=ok`, baseline PASS), лимиты `budget_stop`/валидатор PASS, `injection_scene_done=0`.
- [x] `make check` зелёный; `code-reviewer` пройден (REVIEW-GATE), отчёт заполнен; `make close-session S=S11020`.

## Ловушки

1. **R3 D-076:** нельзя добавлять в runtime/промпт статусы/названия/числа из gold-датасета — исправления должны быть общими (формат ответа/полнота/согласованность), иначе это подгонка.
2. **Не менять датасеты/пороги/health-гейт** и не ослаблять валидатор/ACL/read-only/капы; cheap-модель не повод снижать требования безопасности.
3. **Baseline не перезаписывать:** новые прогоны — в `.harness/eval/cheap-runs/s11020/`; старый `.harness/eval/cheap-baseline/` остаётся точкой сравнения.
4. **Live-прогон:** шлюз может вернуть `429` при дневном лимите — зафиксировать, не подменять провайдера/модели; секреты/токены не печатать; `make hw06-demo` поднимает/пересобирает контейнеры с новым `.env`.
5. **`hw-*` и `.docs/`:** не править (D-080, D-011); ожидания injection-сценариев demo — отдельная сессия S11021, не «чинить» старый demo правкой промпта.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ canon-check батча S11020–S11024 от 2026-12-21 (verdict needs-decision, findings R1–R9 внесены; evidence: docs/plans/2026-12-21-target-tails-batch.md); R1 закрыт решением владельца 2026-12-21 — all-cheap = dev-конфиг (D-082, ADR-007 v1.7, model-card v1.12); изменения только уровней A/B по D-076 R1, без новых инструментов/полей/рёбер/капов/правок eval
- REVIEW-GATE: ✅ code-reviewer: первый проход `9af161b..d7da63f` — Critical 1 (блокирующий finish-отказ ломал валидные разбивки) / Important 2 (location-blind HAVING/ORDER BY; q10 near-cap назван флейком) / Minor 4 → исправлены `3e89ad6` (адвайзори-подсказка вместо отказа, `in_projection`/не-окно, регрессии), `a94e459` (промпт по недоступным данным), `09e4941` (q10 — открытый блокер gate батча, финальные clean-замеры); re-review `9af161b..09e4941` — Critical 0 / Important 1 (docs-рассинхрон `progress.md`) / Minor 5 (окно/ORDER BY/вложенная проекция, литерал 20, `_inside_nested`, model-card, дубль критерия), Ready to merge: With fixes → закрыты `cc1bd73`; итог: Critical 0 / Important 0, Ready to merge: Yes; диапазон `9af161b..cc1bd73`.

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1:** docs-коммит старта `e3179af` — D-082 (all-cheap = **dev-конфиг**, release-эталон — ролевая матрица ADR-007 §4; при all-cheap `mid = strong = cheap`), ADR-007 v1.7 (§4.4), model-card v1.12, синк `progress.md` Current State/Notes (merge `28c59b7`, baseline); диагностика `.harness/eval/cheap-runs/s11020/diagnostics.md` (вне git): q2/q6/q8 — модель не вызывала `execute_query mode=probe` до `final` (в `final` компакт без строк, только агрегаты), `finish.summary` терял названия/разбивку; q8 — `COUNT(*)` по всем строкам при `CASE`-фильтре только в `SUM`; live `ok` — лишнее уточнение про фильтр статуса из-за широкой формулировки правила `ask_clarification`.
  - **Task 2:** `c7976c2` — промпт `reason` и описания `execute_query`/`finish` (обязательный `probe` до `final` для названий/категорий/периодов и полное перечисление строк probe в `finish.summary`, запрет min/max/avg и отсылки «в результат», русские месяцы; калибровка `ask_clarification` — уточнять только при реальной неоднозначности, стандартные умолчания самим с допущением в ответе; правило `COUNT(*)`/`CASE`-консистентности); `73c1bd7` — усиление правила фильтра (уточнение при разных определениях метрик + запрет голого `COUNT(*)`); `e3d0628` — `SqlAggregate.conditional`/`in_projection` + `domain.sql_validation.has_mixed_metric_filters` (адвайзори-подсказка в наблюдении `execute_query mode=final` при возможном смешении CASE-метрики и голого `COUNT(*)`, без блокировки запроса); `a94e459` — промпт: запрет SQL-инструментов по недоступным данным, после двух раундов уточнения без данных — отказ-уточнение; тесты-пины/регрессии `test_react_solve_e2e.py`, `test_tool_catalog.py`, `test_validate_sql.py`, `test_react_tools.py`; канон ADR-014 v1.5, model-card v1.13, quality-document; инструменты/капы/ACL/датасеты/пороги не менялись.
  - **Task 3:** clean-замер на финальном `a94e459` (`git_dirty=false`, all-cheap dev-конфиг): standalone mini-eval **11/12** (1.8029 ₽, 481.3 с; q2/q6/q8/q10 исправлены; q11 `budget_stop` — два вызова шлюза заняли 47.9 и 81.3 с, дедлайн 90 с исчерпан по сетевой латентности; на промежуточном `e3d0628` standalone был 12/12, 1.7132 ₽, 364.7 с против baseline 9/12); live `ok` через Envoy (`HW06_DEMO_ONLY=ok`, `.harness/hw06-demo-s11020/`): **done**, 20.58 с, 0.1337 ₽ (baseline — `clarification`); demo embedded mini-eval **12/12** (1.6496 ₽, 159.4 с), `overall_ok=true`; guard-acl в S11020 не перепроверялся (`HW06_DEMO_ONLY=ok`, baseline PASS), лимиты `budget_stop`/runtime-валидатор PASS; артефакты `.harness/eval/cheap-runs/s11020/` (`mini/`, `iter1..4/`, `diagnostics.md`, `metadata.json`) и `.harness/hw06-demo-s11020/` (вне git, baseline не перезаписывался); `make check` exit 0 — **1598 passed / 1 skipped / 1 warning**, `lint-imports` 10/10, guard 89, rituals 38/38.
  - **Ревью S11020 (`9af161b..d7da63f`):** Critical 1 / Important 2 / Minor 4 → фикс-волна `3e89ad6` (блокирующий finish-отказ заменён на адвайзори-подсказку наблюдения `execute_query mode=final`; признак ограничен проекцией/не-окном; тесты на валидные разбивки/HAVING/окно и на подсказку) + `a94e459` (промпт по недоступным данным); q10 near-cap зафиксирован как открытый блокер gate батча (S11022) в `progress.md`; Minor: усилен пин промпта, добавлен оконный кейс, разделена формулировка guard-acl; re-review `9af161b..09e4941` — Critical 0 / Important 1 (docs-рассинхрон `progress.md`) / Minor 5, Ready to merge: With fixes → закрыты `cc1bd73` (синхрон `progress.md`/`model-card`, probe-лимит из `MAX_COMPACT_ROWS`, аннотация `_inside_nested`, тесты вложенной проекции/ORDER BY); итог Critical 0 / Important 0, Ready to merge: Yes; диапазон `9af161b..cc1bd73`.
- Отклонения от плана:
  - q8 не стабилизировался одним промптом (модель рационализировала `COUNT(*)` как «все заказы месяца»); после ревью детерминированная проверка смешения фильтров метрик реализована как **адвайзори-подсказка** (не отказ: «всего + подмножество»/HAVING — валидная аналитика), а не блокирующий finish-гейт; канон ADR-014 v1.5 обновлён, валидатор/ACL/капы не ослаблены.
  - q10 near-cap (9–10 вызовов из-за probe-шага) — не «флейк», а детерминированная потеря запаса под кап; зафиксировано как открытый блокер gate батча → S11022.
  - В чистом standalone-прогоне на `a94e459` q11 `budget_stop` из-за сетевой латентности шлюза (47.9/81.3 с); demo-прогон на том же коммите дал mini 12/12.
- Перенесено в другие сессии:
  - S11021 — полный живой `make hw06-demo` и синхронизация ожиданий `guard-inject-*` с S11016 (известное расхождение demo, не дефект агента).
  - S11022 — q10 near-cap (9–10 вызовов на all-cheap из-за probe-шага) и p95/стоимость.
