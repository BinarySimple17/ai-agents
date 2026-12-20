# S11019 — BL-113: mandatory predicates и LEFT anti-join

Этап: целевая линия, follow-up S11016 — закрытие BL-113 (ветка `harness/bl-113-mandatory-predicates` от `feat-104-quality` с D-077/S11016; после merge — от `milestone/target-arch`) | Владелец: агент | Зависимости: S11016 | Оценка: 1.5 | Статус: ✅ 2026-12-20
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

D-077/R-ON (S11016) разрешил безопасные дополнительные предикаты `JOIN ... ON`
только по квалифицированным колонкам присоединяемой таблицы, но
`mandatory_predicates` рёбер плана сознательно оставил WHERE-only (см.
`solution/backlog/BL-113-mandatory-predicates-anti-join.md`). Для запроса
`LEFT JOIN right ON key WHERE right.key IS NULL` (anti-join) предикаты правой
стороны (например, `period`) в WHERE отсекают NULL-строки и превращают внешнее
соединение во внутреннее; результат не соответствует замыслу. Это остаточный
архитектурный вопрос, а не косметика: изменение контракта скелета/`skeleton_hash`
требует отдельного canon-check/ADR до первого кода.

Скоуп:
1. **ARCH-GATE / canon-check architect (обязательно до кода):** рассмотреть
   варианты (оставить mandatory predicates WHERE-only с явным отказом/подсказкой
   для anti-join; переносить предикаты правой стороны LEFT JOIN в ON; версионировать
   контракт скелета/плана; иной безопасный вариант), оценить влияние на
   `JoinPlan`/`skeleton_hash`/валидатор/ACL/денли-лист/кэш/чекпойнты/существующие
   тесты и совместимость; зафиксировать ruling и при значимом изменении — новый
   ADR или ревизию ADR-005/006/014 с датой/версией.
2. Реализовать выбранный ruling минимальным изменением: domain-политика в
   `domain/sql_validation.py`/`domain/skeleton.py`, при необходимости извлечение
   нейтральных фактов в `application/services/validate_sql_service.py`; не ослаблять
   deny-by-default, ACL, read-only, лимиты и запрет DDL/DML; обновить/добавить
   регрессионные тесты (anti-join с фильтром правой таблицы, LEFT JOIN без фильтра,
   INNER JOIN, цепочки/несколько рёбер, `skeleton_hash`, ACL-негативы, q06-паттерн).
3. Синхронизировать канон/доки (ADR/ARCHITECTURE/security/quality-document/
   model-card — по ruling), закрыть BL-113 по правилам беклога, прогнать
   `make check`, при изменении runtime-поведения — clean mini-eval 12 на финальном
   закоммиченном коде без изменения датасетов/порогов; ревью `code-reviewer`,
   закрытие сессии.

Сознательно НЕ делается:
- ослабление AST-валидатора/ACL/read-only/лимитов/`finish`-гейта; правки
  датасетов/порогов/health-гейта; новые инструменты/поля без canon-check;
- изменение `mandatory_predicates` «молча» без версии контракта и без учёта
  `skeleton_hash`/совместимости;
- BL-109/110/111/112/114 (другие сессии), переписывание `.docs/` (READ ONLY, D-011).

### Правила для исполнителя

1. Работать на ветке `harness/bl-113-mandatory-predicates` (от `feat-104-quality`
   с D-077/S11016; после merge — от `milestone/target-arch`); `milestone/v5`/
   `milestone/mvp` не изменять.
2. До первого кода — диспетчеризовать `architect` (canon-check/consult) по плану
   сессии, BL-113, ADR-005/006/014, `domain/sql_validation.py`, `domain/skeleton.py`,
   `validate_sql_service.py` и тестам; записать ruling/ARCH-GATE; без ruling код не
   писать.
3. Любое изменение контракта `mandatory_predicates`/`skeleton_hash` — только в
   рамках ruling, с версией/датой в ADR и регрессиями; `mandatory_predicates` не
   должны обходить ACL/каталог/функции и не превращать LEFT JOIN в INNER JOIN.
4. Секреты/DSN/сырые SQL/строки не печатать; тесты без реального LLM; `make check`
   зелёный до ревью; доки/беклог/отчёт — в тех же коммитах/сессии, что и код.

## Предусловия

- [x] S11016 закрыта: `test -f solution/sessions/archive/S11016_session.md` → exit 0
- [x] Рабочая ветка содержит D-077/S11016: `git branch --show-current` → `harness/bl-113-mandatory-predicates` (от `feat-104-quality` @ `c6177e7`, S11016 в истории)
- [x] BL-113 открыт в `solution/backlog/README.md` и файле; D-077/R-ON и residual прочитаны
- [x] `make check` зелёный (baseline `c6177e7`: EXIT=0 — 1541 passed / 16 skipped / 1 warning, guard 89, rituals 38/38)
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ с ruling/ADR)

## Задачи

### Task 1: canon-check architect и ruling по BL-113

Диспетчеризовать `architect` (canon-check/consult) по `solution/sessions/S11019_session.md`,
`solution/backlog/BL-113-mandatory-predicates-anti-join.md`, ADR-005/006/014,
D-077/R-ON, `domain/sql_validation.py`, `domain/skeleton.py`,
`application/services/validate_sql_service.py` и регрессионным тестам. Получить
явный ruling: какой вариант выбираем для `mandatory_predicates` правой стороны
LEFT JOIN/anti-join, как меняются `JoinPlan`/скелет/`skeleton_hash`/валидатор/
подсказки/доки, нужен ли новый ADR или ревизия существующего; зафиксировать
ruling в ARCH-GATE/ADR до кода.

**✅ Самопроверка:**

```bash
grep -n "ARCH-GATE" solution/sessions/S11019_session.md   # заполнен ✅ с verdict/ruling и ссылкой на ADR/решение
git status --short   # код ещё не изменён до ruling (кроме плана/доков ruling)
```

### Task 2: Реализация ruling и регрессионные тесты

Реализовать выбранный ruling в domain/application-слоях минимальным изменением:
обновить `_check_skeleton`/`_check_on_filter`/`_expected_joins` и/или
`skeleton.py`/`validate_sql_service.py` по ruling; сохранить ACL/deny-by-default/
read-only/лимиты; обновить `JoinPlan`/скелет/хэш только если это явно в ruling
(с версией контракта/совместимостью). Добавить/обновить тесты:
anti-join `LEFT JOIN ... WHERE right.key IS NULL` с фильтром правой таблицы,
LEFT JOIN без фильтра (нулевые группы), INNER JOIN, цепочки/несколько рёбер,
`USING`/`NATURAL`/OR/подзапросы/агрегаты/окна/`*`/неквалифицированные колонки,
ACL-негативы, `skeleton_hash`, q06-паттерн. Обновить канон/доки по ruling
(ADR-005/006/014, ARCHITECTURE, security, quality-document, model-card — по
необходимости).

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_validate_sql.py src/tests/unit/test_skeleton.py src/tests/unit/test_react_tools.py   # passed
make check   # EXIT=0
```

### Task 3: Проверка на живом контуре, закрытие BL-113 и сессии

Если ruling меняет runtime-поведение SQL-валидации/скелета — прогнать clean
mini-eval 12 на финальном закоммиченном коде (`git_dirty=false`) без изменения
датасетов/порогов/health-гейта и зафиксировать результат в отчёте; при отсутствии
изменения поведения — явно отметить N/A с причиной. Закрыть BL-113 в
`solution/backlog/` (статус/реестр; архивирование — `make archive` при закрытии),
обновить `progress.md`/`DECISIONS.md`/`docs/quality-document.md`; `code-reviewer`
по диапазону, гейты/отчёт, `make close-session S=S11019`.

**✅ Самопроверка:**

```bash
make check   # EXIT=0
grep -n "BL-113" solution/backlog/README.md   # статус закрыт/архив по правилам
git status --short   # чисто/allowlist; артефакты eval — вне git
```

## Критерии приёмки

- [x] ARCH-GATE: canon-check architect проведён до кода, ruling по `mandatory_predicates` × LEFT anti-join зафиксирован (ADR/решение, влияние на скелет/`skeleton_hash`/валидатор/совместимость).
- [x] Код и тесты соответствуют ruling; ACL/deny-by-default/read-only/лимиты не ослаблены; anti-join и LEFT JOIN без фильтра работают по выбранной семантике; регрессии на негативы и `skeleton_hash` зелёные.
- [x] Канон/доки синхронизированы с ruling; clean mini-eval 12 на финальном коммите `94a7d0e` (`git_dirty=false`) — 12/12 (100%), 5.0131 ₽, 279.5 с.
- [x] BL-113 закрыт и архивирован по правилам беклога; журналы/отчёт синхронизированы.
- [x] `make check` зелёный; `code-reviewer` пройден (REVIEW-GATE), отчёт заполнен; `make close-session S=S11019` — закрывающий коммит; merge — по команде владельца.

## Ловушки

1. **Семантика anti-join:** `WHERE right.key IS NULL` с предикатом правой таблицы в WHERE превращает LEFT JOIN в INNER JOIN; перенос предикатов в ON меняет результат и `skeleton_hash` — не делать это без ruling/версии контракта.
2. **D-077:** безопасные дополнительные ON-фильтры уже разрешены только по `to_table` и ключевым парам; не расширять allow-list молча и не пропускать `OR` вокруг ключей/`USING`/`NATURAL`/подзапросы/агрегаты/окна/`*`/неквалифицированные колонки.
3. **Совместимость:** `skeleton_hash` — поле `Skeleton` (VO в артефакте/чекпойнте, allowlist `ValkeyCheckpointer`) и сверка state↔VO; в этом срезе хэш считается на месте (`solve_sql_validation`) и в планах/кэше не хранится; R2 сохраняет хэш неизменным, контракт `Skeleton.on_predicates` аддитивен (дефолт пустой) и совместим со старыми чекпойнтами.
4. **Eval:** не подгонять датасеты/пороги/health-гейт и не менять gold; при изменении поведения — только честный clean-замер на финальном коммите; при сбое шлюза — явный skip/повтор без подмены провайдера.
5. **Гейты:** ARCH-GATE обязателен до кода (canon-check architect); сессия без фичи — `clean-state` не требует allowlist; BL-113 архивируется `make archive` в close-session; `code-reviewer` — после зелёного `make check`.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ architect canon-check (consult): needs-decision → rulings R1–R7; вариант (b) без изменения `skeleton_hash`: якоря таблицы, введённой ребром `left`, размещает код в ON своего ребра (в WHERE не требуются), остальные якоря — в WHERE как раньше; неквалифицированный ключ расщепляется по таблицам; добавляется `Skeleton.on_predicates` (пары rel_id+предикат), `JoinPlan`/ER не меняются; валидатор проверяет ON-якоря по `SqlOnFilter.text` и отклоняет копию ON-якоря в WHERE при anti-join-маркере `T.<to_key> IS NULL`; `find_join_paths` — аддитивный `on_predicates` на ребре + предложение в описании/промпте; ревизии ADR-006 v1.17 / ADR-005 v1.13 / ADR-014 v1.4 (новый ADR не нужен), ACL/deny-list/read-only/лимиты не ослабляются; промпт меняется → clean mini-eval 12 на финальном коммите; минимальные тесты включают новый `test_skeleton.py`.
- REVIEW-GATE: ✅ code-reviewer: первый проход `c6177e7..d6a65cd` — Critical 0 / Important 3 (порядок `tables` в `assemble_sql`, двусмысленность промпта/описания, невыполненный R7) / Minor 4 → исправлены `94a7d0e`; re-review `d6a65cd..94a7d0e` — Critical 0 / Important 1 (только R7) / Minor 0, кодовых находок нет; R7 закрыт clean mini-eval 12 на `94a7d0e` (12/12, 5.0131 ₽, 279.5 с); финальный вердикт по `c6177e7..94a7d0e` — Critical 0 / Important 0 / Minor 0, Ready to merge: Yes.

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Task 1: canon-check architect (consult) до кода — verdict needs-decision → ruling R1–R7 (D-079): выбран вариант (b) без изменения `skeleton_hash`; якоря nullable-стороны left-ребра — в ON своего JOIN (`Skeleton.on_predicates`), остальные — в WHERE; `SqlOnFilter.text`/проверка ON-якорей и anti-join-дубля в WHERE; `find_join_paths` — аддитивный `on_predicates`; ревизии ADR-006 v1.17, ADR-005 v1.13, ADR-014 v1.4; новый `test_skeleton.py` и исправленная команда самопроверки; ARCH-GATE заполнен до первого кода.
  - Task 2: реализовано в `domain/skeleton.py` (`Skeleton.on_predicates`, `_split_mandatory_predicates`, `render_plan_on_predicates`, `assemble_sql`, fail-closed порядок `plan.tables` — ревью), `domain/sql_validation.py` (`SqlOnFilter.text`, `_check_on_anchors`, `_check_skeleton`), `application/services/validate_sql_service.py` (`_on_filter` → нормализованный `text`), `react_tool_handlers.py` (`on_predicates` на ребре left), `tool_catalog.py`/`react_solve_nodes.py` (однозначная инструкция: `mandatory_predicates` в WHERE, кроме перечисленных в `on_predicates` — только в ON без копии в WHERE); `JoinPlan`/ER и `skeleton_hash` не изменены, ACL/deny-list/read-only не ослаблены. Тесты: `test_skeleton.py` (золотые `skeleton_hash` zero/inner/left/no-anchor, раскладка WHERE/ON, unqualified split, цепочка LEFT→LEFT, `assemble_sql`, fail-closed порядок `tables`), `TestSafeOnFilters` (ON-якорь OK, отсутствие в ON, копия в WHERE при anti-join, копия вне anti-join, NULL-якорь, сохранённая сторона, unqualified split, цепочка, `IS NOT NULL`-негативы, inner-якорь в ON, NATURAL JOIN, `*` в ON, утечки инфра), `test_react_tools.py` (`on_predicates` на left-ребре, payload `mandatory_predicates` не изменён), `test_react_solve_e2e.py` (промпт/описание).
  - Task 3: канон/доки синхронизированы тем же коммитом (ADR-005 v1.13, ADR-006 v1.17, ADR-014 v1.4, `docs/adr/README.md`, security v2.24, prd v1.20, model-card v1.11, ARCHITECTURE «Факт S11019», arch-package v1.18, quality-document, D-079, progress); BL-113 закрыт (файл + строка реестра, архив — `make close-session`/`make archive`). R7: clean mini-eval 12 на финальном коммите `94a7d0e` (`git_dirty=false`, датасеты/пороги не менялись) — 12/12 (100%), 5.0131 ₽, 279.5 с (q1–q10/q12 `done`, q11 `clarification`; артефакты `.harness/eval/ab/s11019-mini/`, вне git); HW-06 N/A по R7.
  - Task 4: ревью `code-reviewer`: первый проход `c6177e7..d6a65cd` — Critical 0 / Important 3 (порядок `tables` в `assemble_sql`, двусмысленность промпта/описания, невыполненный R7) / Minor 4 → исправлены `94a7d0e`; re-review `d6a65cd..94a7d0e` — Critical 0 / Important 1 (только R7) / Minor 0, кодовых замечаний нет; R7 закрыт mini-eval на `94a7d0e`; `make check` EXIT=0 — 1566 passed / 16 skipped / 1 warning, `lint-imports` 10/10, guard 89 assertions, rituals 38/38; `make close-session S=S11019` — закрывающий коммит.
- Отклонения от плана:
  - `assemble_sql` (production-вызовов нет) приведён в соответствие с R2 — ON-якоря в JOIN-секции, WHERE-якоря в WHERE; по ревью добавлена fail-closed проверка порядка `plan.tables` = порядок ввода рёбер цепочки и тест переставленных `tables`.
  - Формулировка промпта/описания уточнена явным исключением для `on_predicates` (R4): `mandatory_predicates` — в WHERE, кроме перечисленных в `on_predicates` left-ребра (только в ON, без копии в WHERE).
- Перенесено в другие сессии:
  - Нет; merge `harness/bl-113-mandatory-predicates` → `feat-104-quality`/`milestone/target-arch`, merge других рабочих веток и выпуск — по команде владельца. Семантически эквивалентные копии ON-якоря в WHERE (`'X' = c.period`, `IN`, CAST) вне R3 (нормализованный текст) — при необходимости отдельный BL.
