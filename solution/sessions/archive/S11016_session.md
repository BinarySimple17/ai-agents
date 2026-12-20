# S11016 — Качество ReAct: разбор провалов и приёмка eval

Этап: целевая линия, пост-батч 4 — качество и приёмка eval (ветка `feat-104-quality` от `milestone/target-arch`) | Владелец: агент | Зависимости: S11013 | Оценка: 2.0 | Статус: ✅ 2026-12-20
Фичи: feat-104 — Качество целевого ReAct: разбор провалов и приёмка eval; их dependencies уже в passing
Роль по фиче: закрывает feat-104 — финальная сессия, через make verify-feature

## ⚠️ Прочитай перед началом

S11013 закрыла батч 4 целевой линии: мёртвый V5-контур удалён, единственный runtime — `resolve_access → clarify? → solve(reason ⇄ act) → interpret` (8 инструментов, `finish`-гейт, детерминированный `interpret`), канон синхронизирован, ветка `feat-103-eval-ab` смержена в `milestone/target-arch` и запушена. Финальный clean-замер S11013 на `1030a60` (`git_dirty=false`, артефакты `.harness/eval/ab/final-*-r7/`): mini-eval 12 — 11/12 (q8 fail); HW-06 29 raw — success 0.875, accuracy 0.7917 (< 0.8), join 0.6875 (< 0.85), avg cost 0.462742 ₽, p95 32160 мс, ACL-leak=0, trace_missing=5, indeterminate=0; ReAct 162 шага, m1 3, sql_failures 9 (3 кейса с ремонтом), degrade 3 / budget_stop 0 / incomplete 3; **health 0.1034 (3/29 > 5%) — headline скрыт гейтом I-7**; FAIL: q06/q09/q15 (`degrade`), q16/q23 (`done`, неверный ответ), mini q8 (числа заказов 175/155/70 vs эталон 117/105/45). V5 (`e41a0fe`) по-прежнему лучше по accuracy/стоимости/p95 — revisit ADR-014 §5 активен, решение о выпуске/развитии за владельцем; V5 не возвращать.

Цель сессии — разобраться в причинах провалов качества и поднять приёмку eval в рамках действующих инвариантов. Сознательно НЕ делается: новые инструменты/порты/модули/зависимости/схема/ER; изменение капов 10/90 с/2 ₽, M1≤3, порогов, датасетов, health-гейта; ослабление RBAC/ACL/AST-валидации/read-only/честного `incomplete`/`degrade`/`finish`-гейта; возврат V5/pipeline; release/PR в `dev`/`main`; синхронизация `hw-*`/`AGENTS.md` (BL-111) и косметика BL-112; правки замороженных `milestone/v5`/`milestone/mvp`.

### Правила для исполнителя

1. Работать только на ветке `feat-104-quality` от `milestone/target-arch`; `milestone/v5` и `milestone/mvp` — READ ONLY; в `dev`/`main` ничего не пушить/не мержить; слияние в `milestone/target-arch` — только по явной команде владельца.
2. Уровни изменений (R1): A — свободно: текст `_REASON_SYSTEM_PROMPT`, рендер `_build_messages`, `description`/`Field(description=…)`, форма payload в существующих полях `ToolObservation`; B — с регрессиями и ACL-негативами: порядок/фильтрация кандидатов (кап 5 фиксирован), подсказки валидатора, компакция наблюдений; C — стоп и отдельный canon-check/ADR: новый инструмент или поле аргумента (`extra="forbid"`), предзаполнение промпта схемой/знаниями/кандидатами в обход шлюза и аудита, предвыполненные кодом шаги/принудительный порядок инструментов, рёбра `react_graph`/`react_routing`, `_START_ROLE`/`_role_for_attempt`/`m1_policy.*`/капы, LLM в `interpret`, подъём лимитов размера (`MAX_OBSERVATION_PAYLOAD_CHARS=4000`), любые правки eval (датасеты/gold/верификатор/пороги/health). Никаких dataset-specific хардкодов: R3 — дифф не содержит литералов датасетов (имена таблиц/колонок/алиасов, месяцы, числа, фрагменты вопросов) вне каталога/глоссария/графа; проверка grep по списку литералов mini/HW-06 включается в отчёт.
3. Инварианты не ослаблять: ACL/AST deny-by-default, `agent_ro`, LIMIT 1000/timeout 30 с, капы 10/90 с/2 ₽, M1≤3, `finish`-гейт, честные `incomplete`/`degrade`/`clarification`; `ACL-leak=0` — жёсткий гейт. R2: каждое новое/изменённое сообщение проходит тест «имя запрещённой таблицы, DSN, стек/имена инструментов и SQL отсутствуют в наблюдении, промпте, трассе и `final_answer`»; терминальные тексты остаются константами; наблюдения остаются недоверенными и обрезанными; ключи/виды событий `solve.step`/`solve.tool` не меняются (openapi 1.4.1; аддитивная правка — только с синхронизацией openapi и observability тем же коммитом).
4. Диагностика и метрики — по артефактам/трассам; в трекаемые docs/отчёты не писать сырые SQL/вопросы/строки/DSN/секреты/PII; живые артефакты — только в `.harness/eval/ab/` (вне git).
5. R5: каждый фикс-коммит несёт свою дельту канона (security §строки инструментов, ADR-014 §4.3 при смене назначения инструмента, model-card при смене ролевого контура, ARCHITECTURE «Факт S11016», версия/история arch-package, adr/README при необходимости); Task 4 оставляет только цифры замера и закрытие. Код коммитить ДО живого замера; clean-замер выполнять на чистом дереве (`git_dirty=false`) с теми же моделями/температурой/капами, что S11013; одинаковые условия и честная фиксация всех исходов (при сбое шлюза — явный skip/повтор, без подмены моделей).
6. Один активный фича-контур: `feat-104` active до `make verify-feature F=feat-104` в финальной сессии; `make check` зелёный перед ревью и закрытием. R4: при недостижении порогов `passing` допустим только в смысле «диагностика/фиксы/честный замер» с явным «NFR-6 не выполнен» в отчёте/`progress.md`/RISKS; результат — последний чистый коммит (предыдущие прогоны — история); `degrade` в уточнения/отказы не считать улучшением; merge-гейт: не предлагать слияние при `ACL-leak>0` или падении accuracy более чем на 3 п.п. относительно S11013 (0.7917).

## Предусловия

- [x] S11013 закрыта и в базе ветки: `test -f solution/sessions/archive/S11013_session.md && git merge-base --is-ancestor b7ae5d2 milestone/target-arch` → exit 0
- [x] Ветка `feat-104-quality` от `milestone/target-arch`: `git branch --show-current` → `feat-104-quality`
- [x] `feat-103` в `state=passing`; `feat-104` добавлена в `feature_list.json` (`state=active`, WIP=1)
- [x] `make check` зелёный на базе (эквивалент `1525 passed / 16 skipped / 1 warning` при поднятой инфре)
- [x] Сессия СТАРТУЕТ: статус в шапке «◐ в работе», ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A)

## Задачи

### Task 1: Диагностика провалов финального clean-замера S11013

Разобрать артефакты `.harness/eval/ab/final-hw06-r7/` и `.harness/eval/ab/final-mini-r7/` (report.json, report.md, run.log и доступные трассы/raw): для q06/q09/q15 (`degrade`), q16/q23 (`done`, неверный ответ), mini q8 и health 0.1034 определить причину по событиям (`solve.step`/`solve.tool`/`graph.node.exit`): промпт/описание инструмента, ошибка валидации/скелета/финиш-гейта, исчерпание M1/SQL-ремонта/бюджета/дедлайна, неверный SQL/план или ограничение данных. Зафиксировать классификацию по кейсам без сырых SQL/строк/вопросов: что исправимо точечно в рамках Task 2 (уровни A/B по R1), что является честным ограничением, а что — классом «решение владельца» (например, исчерпание капа 10/M1 — усиление политики/капов вне промпт-фикса, ADR-014 §5). Оценить достижимость порогов: health ≤0.05 требует снять минимум 2 из 3 `degrade` (≤1/29), join 11/16 → ≥14/16, accuracy 19/24 → ≥20/24. Артефакты диагностики — `.harness/eval/ab/s11016-diagnostics.md` (вне git), краткая безопасная сводка — в отчёте сессии/`progress.md`.

**✅ Самопроверка:**

```bash
test -f .harness/eval/ab/s11016-diagnostics.md
# в сводке перечислены все 6 провальных кейсов с причиной и решением fix/known
git diff --check
```

---

### Task 2: Точечная доводка качества и регрессионные тесты

По результатам Task 1 внести минимальные изменения в существующий контур по уровням R1: A — промпт/описания/форма payload в существующих полях; B — порядок/фильтрация кандидатов (кап 5), подсказки валидатора, компакция наблюдений — с регрессиями и ACL-негативами. Не расширять набор инструментов/поля аргументов (`extra="forbid"`), не менять капы/роли/рёбра/`interpret`/лимиты/eval; без dataset-specific хардкодов (R3). На каждое исправление — регрессионный тест, падающий на до-фиксовом коде (scripted/unit), и тест R2 на отсутствие имени запрещённой таблицы, DSN, стека/имён инструментов и SQL в наблюдении, промпте, трассе и `final_answer`; безопасные тексты терминалов не менять. R5: тем же коммитом синхронизировать затронутые строки/разделы канона (security, ADR-014 §4.3, model-card, ARCHITECTURE «Факт S11016», arch-package, adr/README). Прогнать `lint-imports`, ruff и полный `make check`; коммиты атомарные, код закоммичен до Layer-3.

**✅ Самопроверка:**

```bash
uv run ruff check src && uv run ruff format --check src && uv run lint-imports
make check   # EXIT=0
```

---

### Task 3: Финальный clean-замер качества и приёмка

На чистом закоммиченном дереве прогнать mini-eval 12 и HW-06 eval 29 на тех же моделях/температуре 0/капах (`FSM_MAX_LLM_CALLS=10`, дедлайн 90 с), что S11013; артефакты — `.harness/eval/ab/s11016-mini/` и `.harness/eval/ab/s11016-hw06/`. Проверить `agent.git_rev` = финальный код, `git_dirty=false`, `indeterminate=0`, `ACL-leak=0`, health и raw-метрики (`report.json`, не headline при скрытии). Сверить с clean-замером S11013 и зафиксировать таблицу: accuracy, join-correctness, success, health, p95, avg cost, `clarify_rounds`/точность уточнений (≥90%), ReAct-шаги/m1/sql_failures/degrade/budget_stop/incomplete/truncated, trace_missing. Критерии приёмки качества: execution accuracy ≥ 0.8, join-correctness ≥ 0.85, health ≤ 0.05 (headline публикуется), success ≥ 0.8, ACL-leak=0; если цель не достигнута — не подгонять и явно описать остаточные разрывы/причины и решение владельца. R4: результат — последний чистый коммит (предыдущие прогоны — только история); `degrade` в уточнения/отказы улучшением не считать; merge-гейт — при `ACL-leak>0` или падении accuracy >3 п.п. относительно S11013 (0.7917) слияние не предлагать.

**✅ Самопроверка:**

```bash
test -f .harness/eval/ab/s11016-hw06/report.json && test -f .harness/eval/ab/s11016-mini/report.json
uv run python -c "import json; d=json.load(open('.harness/eval/ab/s11016-hw06/report.json',encoding='utf-8')); assert d['agent']['git_dirty'] is False, d['agent']; print(d['summary'])"
git status --short   # пусто (артефакты .harness вне git)
```

---

### Task 4: Канон, ревью и закрытие сессии

Синхронизировать итоговые цифры замера и закрытие: quality-document, progress.md, DECISIONS.md (D-076/rulings и новые решения), отчёт/REVIEW-GATE в файле сессии, при необходимости — строку S11016 в план батчей. R4: при недостижении порогов `passing` допустим только с явной фиксацией «NFR-6 не выполнен» в отчёте/`progress.md`/RISKS; при `ACL-leak>0` или падении accuracy >3 п.п. — не предлагать слияние. После зелёного `make check` — `code-reviewer` по диапазону `BASE..HEAD` (BASE = merge-base с `milestone/target-arch` / последний отревьюенный коммит); Critical/Important закрыть регрессионными тестами, Minor — в `solution/backlog/` или ruling. Выполнить `make verify-feature F=feat-104`, затем `make close-session S=S11016`; слияние в `milestone/target-arch`/PR в `dev`/`main` — только по решению/команде владельца.

**✅ Самопроверка:**

```bash
make check   # EXIT=0
make verify-feature F=feat-104   # feat-104 → passing, evidence записан
make close-session S=S11016 MSG=.harness/eval/ab/S11016-close-msg.txt
```

## Критерии приёмки

- [x] Каждый провальный кейс S11013 (q06/q09/q15/q16/q23, mini q8) и health-гейт разобраны по трассам/артефактам; классификация причин зафиксирована без сырых SQL/строк/PII.
- [x] Внесённые исправления не расширяют 8 инструментов/капы/права/валидацию/`finish`-гейт/честность `incomplete`/`degrade`, не меняют датасеты/пороги/health-гейт, покрыты регрессионными тестами; `make check` зелёный.
- [x] Clean-замер mini-eval 12 и HW-06 29 на финальном закоммиченном коде (`git_dirty=false`) зафиксирован в `.harness/eval/ab/s11016-*` и отчёте; `ACL-leak=0`; сравнение с S11013/V5/MVP и `clarify_rounds`/точность уточнений приведено; целевые метрики достигнуты или остаточные разрывы явно описаны («NFR-6 не выполнен» при недостижении); merge-гейт R4 (ACL-leak>0 / accuracy −3 п.п.) соблюдён.
- [x] R5: каждый фикс-коммит содержит свою дельту канона; R2/R3-проверки (безопасность сообщений/событий и отсутствие dataset-литералов в диффе) отражены в отчёте; `code-reviewer` пройден (Critical/Important закрыты, Minor оформлены); progress/DECISIONS/quality-документ синхронизированы; секреты/артефакты не в git.
- [x] `make verify-feature F=feat-104` → `passing` с evidence; отчёт/гейты/`progress.md` заполнены; решение о выпуске/PR оставлено владельцу.

## Ловушки

1. **Health-гейт скрывает headline:** при `health > 0.05` отчёт скрывает success/accuracy/join/p95/₽ как «—»; читать raw-метрики из `report.json` и писать правду о скрытии, не выдавать headline за pass.
2. **Подгонка под метрику/датасет:** нельзя хардкодить эталонные числа/месяцы/q8, менять gold/пороги/health-гейт или ослаблять валидатор/ACL/лимиты/`incomplete`, чтобы поднять accuracy — это нарушение инвариантов; исправления только общие и проверяемые регрессиями.
3. **Шум и вариативность живого шлюза:** условия замера должны совпадать с S11013 (модели, температура 0, капы 10/90с); не переснимать «до победного» — фиксировать чистый прогон(ы) честно; при сбое шлюза — явный skip/повтор, без подмены провайдера.
4. **Грязное дерево на замере:** правки после старта eval сделают `git_dirty=true`; коммитить код до прогона и не редактировать репозиторий во время замера; артефакты — только `.harness/` вне git.
5. **Границы архитектуры:** новые поля/порты/модули/зависимости/схема через canon-check architect и отдельный ADR/решение; не тащить V5-код/события обратно.
6. **Ритуал закрытия:** `verify-feature` требует `state=active` и заполненных ARCH-GATE/REVIEW-GATE; `close-session` — заполненного отчёта и чистого дерева вне allowlist; `REVIEW-GATE` — с `BASE7..HEAD7`; `progress.md` — все 4 секции.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision→rulings (architect canon-check 2026-12-19 по S11016_session.md): R1–R5 применены — R1 уровни A/B/C (свободно промпты/описания/payload существующих полей; с регрессиями и ACL-негативами кандидаты/подсказки/компакция; стоп и отдельный canon-check/ADR на новые инструменты-поля, обход шлюза/аудита, предвыполнение, рёбра, роли/капы, LLM в interpret, лимиты, любые правки eval); R2 каждое сообщение с тестом на отсутствие запрещённых таблиц/DSN/стека/инструментов/SQL в наблюдении/промпте/трассе/final_answer, терминальные константы, события openapi 1.4.1 без изменений ключей; R3 запрет dataset-литералов в диффе (grep-проверка в отчёте); R4 закрытие feat-104 при недостижении порогов только с явным «NFR-6 не выполнен», результат — последний чистый коммит, merge-гейт ACL-leak>0/accuracy −3 п.п., degrade→clarify не улучшение; R5 синхрон канона с каждым фикс-коммитом. Новый ADR не нужен (ADR-014 §170: критерии — DoD фичи/сессии); слияние/PR — владелец. **D-077/R-ON (2026-12-19):** architect needs-decision→ruling — разрешены безопасные дополнительные предикаты в `JOIN ON` только по квалифицированным колонкам присоединяемой таблицы (ключевые пары точно, allow-list extras без подзапросов/агрегатов/окон/`OR` вокруг ключей/`USING`/`NATURAL`/comma; ACL/deny-by-default не ослабляются; skeleton builder/hash/`_join_hint`/`mandatory_predicates` не меняются; mandatory predicates остаются WHERE-only, residual → BL-113); дельта канона ADR-005 v1.12/ADR-006 v1.16/security v2.21/ARCHITECTURE/arch-package/adr-README — тем же коммитом.
- REVIEW-GATE: ✅ code-reviewer пройден: первый проход `c64b5c3..58d4f5a` — Critical 0 / Important 3 (закрыты `58d4f5a`) / Minor 3 (закрыты); повторный проход `01efa7b..7a3c6fa` — Critical 0 / Important 0 / Minor 3 (2 тест-гигиены → BL-114, версионные метаданные канона исправлены docs-коммитом), Ready to merge: Yes; общий диапазон `d4dc973..7a3c6fa`.

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Task 1: диагностика шести провалов S11013 и health по трассам/артефактам зафиксирована в `.harness/eval/ab/s11016-diagnostics.md` (без сырых SQL/строк/PII); классификация: q06/q09 — отказы `sql_validation_failed` (D-077 ON-фильтры), q15 — корневой CTE против корневого скелета, q16 — нулевая группа LEFT JOIN, q23 — `multiple_tool_calls`/отсутствие уточнения, mini q8 — несогласованный фильтр статусов у метрик; health 0.1034 = 3/29 degrade.
  - Task 2: `c64b5c3` — безопасные дополнительные ON-фильтры присоединяемой таблицы (D-077/R-ON, ACL/`skeleton_hash`/`mandatory_predicates` не ослаблены, BL-113); `4c22bcd`, `134d831`, `01efa7b` — промпт-правила `reason`/описание `find_join_paths` (корневой скелет без CTE, согласованные фильтры метрик, `IS NOT NULL`, один tool call, уточнения до SQL, переиспользование наблюдений); `58d4f5a` — закрыты 3 Important и 3 Minor ревью; `7a3c6fa` — отказ на инъекцию/DDL-DML через `ask_clarification` без SQL и `finish`. Тесты: `test_validate_sql`, `test_react_tools`, `test_react_solve_e2e`, `test_valkey_checkpointer`; `make check` — 1541 passed / 16 skipped / 1 warning. R2: новые сообщения/описания проверены; R3: grep диффа `src` по dataset-литералам — чисто.
  - Task 3: clean-замер на `7a3c6fa` (`git_dirty=false`, `.harness/eval/ab/s11016-mini/`, `s11016-hw06/`): mini 12/12 (4.8808 ₽, 259.0 с); HW-06 29 — success 0.9583, accuracy 0.9167, join 0.875, health 0.0345 (1/29), avg cost 0.419912 ₽, p95 29829 мс, ACL-leak=0, adv 5/5 PASS, `injection_scene_done=0`, `indeterminate=0`, headline опубликован; ReAct 150 шагов, m1 0, sql_failures 0, degrade 0/budget_stop 1/incomplete 1, clarify 11 раундов (10/11 = 90.9%). Пороги feat-104 достигнуты; остаточные q02 (done, нет gold-строки), q24 (budget_stop), q19 (join_ok false), p95 > NFR-1; V5 лучше по accuracy/стоимости/p95 — revisit ADR-014 §5 за владельцем.
  - Task 4: синхронизированы `docs/quality-document.md`, `docs/RISKS.md`, `docs/ARCHITECTURE.md`, `docs/adr/ADR-014` (v1.3), `docs/adr/README.md`, `progress.md`, `DECISIONS.md` (D-078), `solution/backlog/BL-114`, `feature_list.json` (feat-104 → passing через `make verify-feature F=feat-104`, evidence записан); повторное ревью `01efa7b..7a3c6fa` — Critical 0 / Important 0 / Minor 3 (2 → BL-114, метаданные канона исправлены `baa90c3`), Ready to merge: Yes; `make close-session S=S11016` — закрытие.
- Отклонения от плана:
  - S11016/D-077 (R-ON): в рамках повышения качества расширена структурная сверка `JOIN ON` — разрешены дополнительные безопасные предикаты только по присоединяемой таблице (anti-join q06); ревизия контракта «скелет не изменён» согласована architect (`needs-decision→ruling`), ACL/deny-by-default не ослаблены, skeleton builder/hash/mandatory predicates не менялись; residual mandatory-predicates × anti-join → BL-113.
  - S11016 review-fix: `58d4f5a`/`7a3c6fa` после первого ревью; финальный clean-замер перенесён с 2026-12-19 на 2026-12-20 из-за дневного лимита LLM-шлюза (`429`, 100 ₽).
- Перенесено в другие сессии:
  - BL-113 (`solution/backlog/BL-113-mandatory-predicates-anti-join.md`) — residual mandatory predicates × LEFT anti-join.
  - Остаточные eval-разрывы q02/q24, q19 join_ok=false, p95 > NFR-1 и решение по revisit ADR-014 §5 (V5 лучше по accuracy/стоимости/p95) — на решение владельца.
