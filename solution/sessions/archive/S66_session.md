# S66 — Беклог-гигиена: Тир A + скрипты и отказы

Этап: V5 (харнесс-хвост после S65) | Владелец: агент | Зависимости: S65 | Оценка: 1 | Статус: ✅ 2026-12-05
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

Исполнитель — агент-инженер. Ветка `harness/s66-backlog-hygiene` от `milestone/v5`
после merge S63/S65 (make check: 1394 passed / 1 skipped). Все восемь записей
подтверждены живыми в коде на 2026-12-05 (триаж этой сессии), фактические строки —
в самих BL-файлах обновлены при закрытии.

Скоуп: закрыть дёшево и без изменения продуктового поведения —
BL-081 (2 комментария), BL-037 + BL-064 (формулировки доков), BL-092 (дубль
константы и лишний round), BL-075 (мёртвая ветка allowlist), BL-068 (ретаргет
href реестра), BL-017 (EOL в archive.sh), BL-019 (единый источник имён
step-флагов), BL-039 (short-circuit clean-state), плюс закрыть отказом/переносом
BL-061, BL-036, BL-012.

Сознательно НЕ делается: BL-074 (технический текст в `error.message` — нужен
выбор «поле vs канал»), BL-070 (сидинг аккумулятора на resume), BL-065/067/084
(облачный шлюз, разделение БД, масштаб схемы), BL-054/056/058/060 (решения
владельца/архитектора), BL-076–079/087/088/090/091 (продуктовые фичи).

### Правила для исполнителя

1. Один BL = один коммит (백лог-запись закрывается в том же коммите, что и правка);
   закрытые файлы переносит `make archive` при закрытии сессии — вручную не двигать.
2. Скрипты `scripts/**` — правки с self-test'ом (`scripts/tests/test-ritual-scripts.sh`),
   без смены CLI-контрактов и без изменения поведения при зелёном дереве.
3. Комментарии/докстроки в `src/` — без изменения логики; поведение подтверждается
   существующими тестами.
4. `BL-019`: имена step-флагов остаются строковыми константами application-слоя;
   импорт из `orchestration` запрещён (граница слоёв), parity-тест сохраняется.

## Предусловия

- [x] S65 закрыта и влита: `git log --oneline -3` содержит `merge S65` → да (`b749d0f`)
- [x] `make check` зелёный (baseline репозитория) → EXIT=0, 1394 passed / 1 skipped
- [x] Фичи-зависимости: сессия без фичи, states не меняются
- [x] Сессия СТАРТУЕТ: статус шапки «◐ в работе», ARCH-GATE резолвлен до кода (N/A — причина ниже); старт-гейт проверяет только ◐-сессии

## Задачи

### Task 1: BL-081 — устаревшие комментарии «CLI/Streamlit»

`interpret_result_node.py:5` и `domain/entities.py:155`: читатель `final_answer` —
«CLI / HTTP-контур (agent-api, frontend)», Streamlit не строится (D-040).

**✅ Самопроверка:**

```bash
grep -rn "Streamlit" src/text_to_sql_agent/ | grep -v test   # пусто
uv run ruff check src && uv run pytest -q src/tests/unit/test_interpret_result_node.py
```

---

### Task 2: BL-037 + BL-064 — формулировки канона

- `AGENTS.md:147`, `docs/ARCHITECTURE.md:51,63`: «без внешних зависимостей» →
  «без IO, без LLM, без инфраструктурных зависимостей (pydantic для VO — решение S04)».
- `docs/AGENT-OPERATIONS.md:26` (End of Session шаг 1): перечислить все 4 секции
  progress.md (Current State, Blockers / Risks, Decisions Made, Notes for Next Session);
  синхронно `AGENTS.md:180` и `session-handoff.md:54` — согласованы с фактическим чтением.

**✅ Самопроверка:**

```bash
grep -n "pydantic для VO" AGENTS.md docs/ARCHITECTURE.md
grep -n "Blockers / Risks, Decisions Made" docs/AGENT-OPERATIONS.md
```

---

### Task 3: BL-092 — один текст budget-stop и один round

- Общий владелец `_BUDGET_STOP_MESSAGE`: вынести в application-модуль (рядом с
  прочими общими сообщениями узлов), импортировать в `clarify_node`/`plan_joins_node`.
- Снять внешний `round(..., 6)` у `spent_rub()` — округление уже в
  `TokenBudgetGuard.spent_rub` (`token_budget.py:30`): `clarify:156`, `plan_joins:177`,
  `generate_sql:152`, `diagnose_error:167`, `interpret_result:72,91`, `degrade:141`.
  Проверить, что тесты на точность снапшота не рассчитывают на двойное округление.

**✅ Самопроверка:**

```bash
grep -rn "_BUDGET_STOP_MESSAGE" src/text_to_sql_agent/ | wc -l        # 3 (определение + 2 импорта/использования)
grep -rn "round(budget_guard.spent_rub" src/text_to_sql_agent/        # пусто
uv run pytest -q src/tests/unit/test_clarify_node.py src/tests/unit/test_plan_joins_node.py src/tests/unit/test_interpret_result_node.py
```

---

### Task 4: BL-075 — мёртвая ветка allowlist во фронтенде

`frontend_view.py:194` `USER_SAFE_ERROR_CLASSES` недостижим: все продюсеры
`build_fail_contract` передают класс явно (`agent_api.py:445,451,468`), `fail` с
`api_boundary_error` не эмитится. Убрать константу и ветку показа `error.message`,
обновить docstring; синтетический M9 (`test_frontend.py:479`) заменить реальным
кейсом `fail` с техническим message → показывается общий фолбэк (утечки нет).

**✅ Самопроверка:**

```bash
grep -rn "USER_SAFE_ERROR_CLASSES" src/     # пусто
uv run pytest -q src/tests/integration/test_frontend.py
```

---

### Task 5: BL-068 — ретаргет href реестра при архивации (P2)

`scripts/close-session.sh`/`archive.sh`: после переноса `SNN_session.md` в
`sessions/archive/` переписать href/label строки реестра на
`sessions/archive/SNN_session.md` с fail-closed проверкой существования цели.
Добавить в `scripts/tests/test-ritual-scripts.sh` ассершн «каждая ✅-строка реестра
ссылается на существующий файл». Прогнать по историческим строкам: 0 битых ссылок.

**✅ Самопроверка:**

```bash
bash scripts/tests/test-ritual-scripts.sh   # новый ассершн проходит
node -e '...'                               # 0 битых href по solution/sessions.md
```

---

### Task 6: BL-017 — EOL-preserving пересборка «Текущего состояния»

В node-блоке `scripts/archive.sh:59-72` детектить EOL файла и пересобирать секцию
с ним (образец `readLines`/`writeLines` — `scripts/close-session.sh:229-264`);
self-test на CRLF-фикстуре: после прогона в файле один тип EOL.

**✅ Самопроверка:**

```bash
bash scripts/tests/test-ritual-scripts.sh
```

---

### Task 7: BL-019 — единый источник имён step-флагов

Имена объявить в application (например, кортёж рядом с `_STEP_LOOP_FLAGS`),
`_STEP_LOOP_FLAGS = frozenset(_STEP_FLAG_NAMES)`, тест импортирует из модуля и
сверяет с `routing.FLAG_STEP_*` (импорт orchestration в application запрещён).

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_execute_sql_node.py
uv run lint-imports
```

---

### Task 8: BL-039 — short-circuit clean-state

`scripts/clean-state-check.sh:78`: при `FAIL > 0` после проверок 1–5 вывести сводку
и выйти 1 без `./init.sh`; старое поведение — `CLEAN_STATE_FULL=1`. Регрессия в
`test-ritual-scripts.sh`: I1-кейс не показывает следов запуска init.sh.

**✅ Самопроверка:**

```bash
bash scripts/tests/test-ritual-scripts.sh
```

---

### Task 9: закрыть отказом/переносом BL-061, BL-036, BL-012

- BL-061 — отказ: R2 ARCH-GATE S33 признал «одно соединение на визит» допустимым,
  данных о деградации нет.
- BL-036 — отказ: `plan_joins_demo` — демо-скрипт, не runtime; исключение
  зафиксировать в записи.
- BL-012 — перенос к будущему реранкеру (D-026: только по факту замера); закрыть
  с явной ссылкой на решение.

**✅ Самопроверка:**

```bash
grep -l "закрыт" solution/backlog/BL-061*.md solution/backlog/BL-036*.md solution/backlog/BL-012*.md
```

---

### Task 10: ревью, отчёт, закрытие

`make check` зелёный → `code-reviewer` по диапазону BASE..HEAD → закрыть BL-файлы
(статус + «Закрытие»), реестр (archive-ссылки после `make archive`), quality-document,
progress.md → `make close-session S=S66 MSG=...`.

**✅ Самопроверка:**

```bash
make check                                  # exit 0
bash scripts/clean-state-check.sh . S66     # OK после закрытия
```

## Критерии приёмки

- [x] Все 9 кодово-документных записей закрыты и подтверждены самопроверками: BL-081/037/064/092/075/017/068/019/039
- [x] BL-061/036/012 закрыты отказом/переносом с причиной
- [x] `make check` зелёный (EXIT=0, 1394 passed/1 skipped); новые self-test-ассершны падают на до-фиксовом коде (BL-039 — 32/1, BL-068 — S99C href)
- [x] Реестр sessions.md: 0 битых href; реестр беклога: 0 битых ссылок; отчёт и REVIEW-GATE заполнены

## Ловушки

1. `archive.sh`/`close-session.sh` — CRLF-файлы на Windows: любые новые
   строковые вставки делать EOL-aware (BL-017 — тот же класс дефекта; в S65
   уже был инцидент с молча пропущенной вставкой из-за `\r`).
2. `USER_SAFE_ERROR_CLASSES` — не удалить вместе с ней импорт `API_FAIL_CLASS`,
   если он ещё используется в docstring/логике; проверить `grep` по файлу.
3. `round(spent_rub(), 6)` — снапшот пишется в state; тесты S63 могут сравнивать
   точное значение; снимать внешний round только там, где источник — `spent_rub()`.
4. Гейты субагентов двухфазные (D-023/D-027): ARCH-GATE до кода, REVIEW-GATE —
   диапазон BASE7..HEAD7 после зелёного `make check`.
5. `make archive` переносит закрытые файлы и переписывает ссылки реестра —
   ручной перенос/правка href до `make archive` создаст конфликт; порядок:
   закрыть статусы → `make archive` (внутри close-session).

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: N/A — правки не затрагивают границы слоёв, зависимости, схему/ER и дизайн-решения: комментарии/формулировки доков, внутренние константы application (BL-019 без импорта orchestration), ритуальные скрипты и удаление мёртвой ветки фронтенда.
- REVIEW-GATE: ✅ «With fixes» 0C/4I/10M (b749d0f..31596f2) → fix-1 `1af5598` → scoped re-review: I-2/I-3/I-4 закрыты, I-1 (stale-инвариант внутри статус-фильтра) → fix-2 `26475c6`, bite доказан ⬜-фикстурой (S99 stale) + b749d0f..26475c6

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **BL-081** (`602bdf2`): читатель `final_answer` — «CLI / HTTP-контур (agent-api, frontend)» в `interpret_result_node.py` и `domain/entities.py`.
  - **BL-037** (`e1cad8d`): `AGENTS.md` + `docs/ARCHITECTURE.md` — «без IO, без LLM, без инфраструктурных зависимостей (pydantic для VO — S04)».
  - **BL-064** (`1084163`): все 4 секции progress.md в `AGENT-OPERATIONS.md`, `AGENTS.md`, `session-handoff.md`.
  - **BL-092** (`8300279`): `BUDGET_STOP_MESSAGE` — в `s9_messages.py`; внешний `round(spent_rub)` снят в clarify/plan_joins/generate_sql/diagnose/interpret(2)/degrade; тесты узлов 313 passed.
  - **BL-075** (`ca90182`, `31596f2`): мёртвая ветка `USER_SAFE_ERROR_CLASSES` удалена, `outcome_text` — `answer.text` или фолбэк; M9 заменён реальным fail-путём; frontend-тесты 60 passed.
  - **BL-017** (`cbc51a6`): EOL-preserving пересборка «Текущего состояния» в `archive.sh`; self-test копирует текущий скрипт и ассертит отсутствие смешанных EOL.
  - **BL-068** (`d01fcf2`): шаг 2b — ретаргет ✅-строк реестра на `sessions/archive/` (fail-closed), self-test «каждая ✅-строка → существующий файл»; S01 (файл не создавался) — пометка вместо ссылки; 22 исторические битые строки исправлены.
  - **BL-019** (`c36b555`): `STEP_FLAG_NAMES` — единый кортёж, `_STEP_LOOP_FLAGS` выводится; тест импортирует источник; lint-imports 10/0.
  - **BL-039** (`bb4a690`): `clean-state-check.sh` — `[SKIP] ./init.sh` при `FAIL>0`; `CLEAN_STATE_FULL=1` — полный прогон; регрессия кусает (32/1 → 33 passed).
  - **Отказы/перенос (`680ef1d`)**: BL-061 (нет данных о деградации), BL-036 (демо вне runtime), BL-012 (нет триггера, D-026).
  - **Архив/реестры (`47669f3`)**: 12 записей в `backlog/archive/`; sessions.md — 22 href ретаргетнуты, 0 битых; backlog README — 6 старых ссылок BL-072/073/080/082/083/085 добиты до archive/, 0 битых.
  - **Ревью fix-1 (`1af5598`)**: закрыты 4 Important — S63-строка реестра (⬜ → ✅ 2026-12-05, href/label в archive; шаг 2b ретаргетит любую строку с «root missing + archive exists» и выравнивает label; self-test — stale-инвариант + fail-closed- и bare-path-кейсы), bite-регрессия BL-075 (`api_boundary_error` → фолбэк), формулировка про `init.sh` в `AGENT-OPERATIONS.md`, покрытие fail-closed archive.sh. Попутно Minor: `cd "$ROOT"` до мутаций, node-check в начале archive.sh, dead concat, EOL-тест «до/после», docstring domain/ADR-011/`spent_rub`, атрибуция S04 убрана, usage `CLEAN_STATE_FULL`.
  - **Ревью fix-2 (`26475c6`)**: scoped re-review подтвердил закрытие I-2/I-3/I-4; единственный хвост I-1 — stale-инвариант стоял внутри ✅-фильтра и не ловил ⬜-дрейф. Инвариант вынесен до статус-фильтра, bite доказан фикстурой `⬜`-строки с архивным файлом (`["S99 stale"]`, exit 1); шапка `archive.sh` и докстроки domain/BL-037 выровнены.
  - `make check` EXIT=0 — **1394 passed / 1 skipped**, ritual self-test 38 passed, guard self-test 85 assertions.
- Отклонения от плана:
  - BL-017 выполнена раньше BL-068 (порядок задач 6→5): ретаргет реестра пишет sessions.md, и EOL-фикс должен быть на месте до первого прогона archive, чтобы не внести смешанные концы строк.
  - BL-068 закрыл 23 битых href вместо заявленных 9: дефект копился с S48, регрессия сделана общим инвариантом.
  - Добавлен fixup-коммит `31596f2` — ruff I001 после удаления импорта во `frontend_view.py`.
  - Ревью нашло живой дефект вне первоначального списка: S63 в реестре остался `⬜` с корневым href при закрытом файле в archive (дефект копился с S48) — исправлено в fix-1 вместе с общим инвариантом; ревью дало «With fixes» 0C/4I/10M, все Important закрыты.
- Перенесено в другие сессии:
  - BL-074 (технический `error.message` — выбор «поле vs канал»), BL-087/088/090/091 — остаются открытыми; V6-блок (BL-024…033) и решения владельца не трогались.
