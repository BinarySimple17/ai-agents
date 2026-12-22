# S11024 — BL-115: StepEvent.tables/join_edges по решению

Этап: целевая линия, хвосты после S11019 — BL-115 (ветка `harness/bl-115-contract` от обновлённого `milestone/target-arch` после merge хвостового батча) | Владелец: агент | Зависимости: S11023 | Оценка: 0.5 | Статус: ✅ 2026-12-22
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

**Условная сессия:** стартует только после явного решения владельца по breaking-контракту
`StepEvent.tables`/`join_edges` (BL-115), на отдельной ветке `harness/bl-115-contract` от
обновлённого `milestone/target-arch` **после merge хвостового батча** (прецедент
`harness/bl-113-mandatory-predicates`). В `docs/api/agent-api-v1.openapi.yaml` поля
помечены `deprecated: true` (v1.4.1), `composition/run_events.py` держит их в `STEP_KEYS`,
проекция целевых событий их не эмитит. Удаление из OpenAPI — breaking для клиентов;
решение «оставить deprecated» тоже нужно зафиксировать и закрыть BL-115. По мнению
canon-check, безопаснее оставить `deprecated: true` и дописать «не эмитится целевым
контуром» (без breaking), удалять — только со следующей версией контракта.

Если решения владельца нет — сессия не начинается (не принимать решение молча).

**Решение владельца (2026-12-22):** вариант **«оставить deprecated»** — без breaking:
поля `StepEvent.tables`/`join_edges` остаются в OpenAPI v1.4.1 (`deprecated: true`) и
`STEP_KEYS`, целевые события их не эмитят (уже отражено в описании схемы и
`docs/observability.md`); удаление — только в следующей major-версии контракта по отдельному
решению. В S11024 контракт/код/тесты не меняются; фиксируются D-084, закрытие BL-115 и
синхронизация журналов/доков/планов. Ветка `harness/bl-115-contract` создана от
обновлённого `milestone/target-arch` (merge хвостового батча `3e28cda`).

Скоуп (по решению владельца):
- **Вариант «удалить»:** синхронно убрать поля из OpenAPI (поднять версию/описать
  совместимость), `STEP_KEYS`, `docs/observability.md`, тестов `test_run_events`,
  frontend/связанных доков (без `hw-*` — D-080); убедиться, что SSE/контракт и
  потребители согласованы; добавить/обновить тесты; закрыть BL-115.
- **Вариант «оставить deprecated»:** зафиксировать решение (D-XXX) и причину, обновить
  статус/реестр BL-115 (закрыть как «оставлено deprecated») без изменения контракта.

Сознательно НЕ делается:
- изменение контракта без явного решения владельца; правка `hw-*` (D-080) и `.docs/`
  (D-011); возврат V5/pipeline; изменение runtime ReAct/датасетов/порогов.

### Правила для исполнителя

1. Работать на отдельной ветке `harness/bl-115-contract` от обновлённого
   `milestone/target-arch` после merge хвостового батча; `milestone/v5`/`milestone/mvp`
   не изменять.
2. До кода/правок прочитать решение владельца и зафиксировать его в ARCH-GATE (✅, не N/A —
   меняется внешний контракт)/журнале; при варианте «удалить» — версионировать
   OpenAPI-контракт и проверить всех потребителей `STEP_KEYS`/SSE-доков; при варианте
   «оставить» — не менять контракт.
3. Секреты/DSN/токены не печатать; тесты без реального LLM; `make check` зелёный до ревью;
   доки/беклог/отчёт — в той же сессии.

## Предусловия

- [x] S11023 закрыта и хвостовой батч смержен в `milestone/target-arch`: `test -f solution/sessions/archive/S11023_session.md` → exit 0; merge `3e28cda`
- [x] **Явное решение владельца по BL-115 получено и записано** (2026-12-22): «оставить deprecated» — без breaking; контракт/код не меняются
- [x] Ветка `harness/bl-115-contract` создана от обновлённого `milestone/target-arch` (`3e28cda`)
- [x] BL-115 открыт в `solution/backlog/README.md` и `BL-115-step-event-deprecated-fields.md`
- [x] `make check` зелёный
- [x] Сессия СТАРТУЕТ: статус шапки → «◐ в работе», ARCH-GATE ✅ до кода (контракт)

## Задачи

### Task 1: Реализовать/зафиксировать решение владельца по BL-115

По решению: либо удалить `tables`/`join_edges` из `docs/api/agent-api-v1.openapi.yaml`
(версия/совместимость), `composition/run_events.py::STEP_KEYS`, `docs/observability.md`,
тестов `test_run_events` и связанных упоминаний; либо зафиксировать решение «оставить
deprecated» в журнале/доках. Обновить BL-115 и реестр беклога.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_run_events.py src/tests/unit/test_agent_api_unit.py   # passed
make check   # EXIT=0
```

### Task 2: Синхронизация, ревью и закрытие

Обновить затронутые доки/`progress.md`/`docs/quality-document.md` (если нужно),
проверить отсутствие stale-упоминаний `tables`/`join_edges` в контракте/наблюдаемости;
`code-reviewer` (если менялся код/OpenAPI), гейты, `make close-session S=S11024`.
Если изменён внешний контракт — явно отметить breaking и версию в отчёте.

**✅ Самопроверка:**

```bash
git status --short   # чисто/allowlist
make check   # EXIT=0
```

## Критерии приёмки

- [x] Решение владельца по BL-115 зафиксировано (D-084, без ADR) и реализовано как «оставить deprecated».
- [x] При сохранении — контракт не изменён (OpenAPI v1.4.1, `STEP_KEYS` без изменений); `hw-*`/`.docs/` не затронуты.
- [x] BL-115 закрыт по правилам беклога и архивирован; ARCH-GATE ✅ (compliant), `make check` зелёный; `code-reviewer` — N/A (docs-only), отчёт заполнен; `make close-session S=S11024`.

## Ловушки

1. **Breaking-контракт:** не удалять поля без явного решения владельца и без учёта версии OpenAPI/клиентов; при сомнении — остановиться и вернуть вопрос владельцу.
2. **`STEP_KEYS`/наблюдаемость:** удаление поля из OpenAPI без синхронизации `run_events`/тестов/доков оставит stale-контракт; проверять grep по всему репо (кроме `.docs/` и `hw-*`).
3. **`hw-*` (D-080):** не переписывать исторические артефакты/README даже при breaking-контракте — только трекаемые `docs/`/код.
4. **Если решения нет:** сессия не стартует; не подменять решение предположением.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ compliant — canon-check S11024 2026-12-22 (решение владельца «оставить deprecated», D-084): вариант не нарушает канон — OpenAPI v1.4.1 поля `tables`/`join_edges` `deprecated: true` (docs/api/agent-api-v1.openapi.yaml:472,489), `STEP_KEYS` без изменений (composition/run_events.py:58-59), проекция их не эмитит (run_events.py:84-114), test_run_events.py:236; границы/схема/прав/runtime не затрагиваются, ADR/версия пакета не меняются; findings: синхронизировать docs/plans/2026-12-18-target-architecture-plan.md:3,120 и solution/sessions.md:200, progress.md:17/33/53-55/57
- REVIEW-GATE: N/A — docs-only (решение/беклог/журналы/доки; runtime-код/тесты/OpenAPI/миграции не менялись, `make check` зелёный)

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1:** решение владельца 2026-12-22 по BL-115 — **«оставить deprecated»** без breaking; `DECISIONS.md` D-084 (ограничено полями `StepEvent.tables`/`join_edges`; `fields` зарезервирован, не deprecated; триггер удаления — следующая major-версия контракта `info.version` 2.x / `/api/v2` по отдельному решению владельца); `solution/backlog/BL-115-step-event-deprecated-fields.md` — статус «закрыт 2026-12-22 (S11024)» + раздел закрытия; файл перенесён `git mv` в `solution/backlog/archive/`; реестр `solution/backlog/README.md` обновлён (архивная ссылка, статус, результат).
  - **Task 2:** синхронизированы `progress.md` (4 секции D-043; Current State/Blockers/Decisions/Notes), `docs/quality-document.md` (раздел S11024), `docs/ARCHITECTURE.md` (факт S11020–S11023 — `BL-115 закрыт S11024: поля оставлены deprecated (D-084)`), `docs/plans/2026-12-18-target-architecture-plan.md` (статус/строка gate), `docs/plans/2026-12-21-target-tails-batch.md` (исполнение, таблица S11024, зависимости, ветки), `solution/sessions.md` (строка S11024 и нарратив батча; «Текущее состояние» обновит close-session). OpenAPI/`STEP_KEYS`/runtime-код/тесты не менялись; `hw-*` (D-080) и `.docs/` (D-011) не затронуты; исторические записи (DECISIONS D-079/083, quality S11017/S11023, архивные сессии) не переписывались — D-084 их суперседирует.
  - **Ветки/инфра:** локальный merge `harness/target-tails` → `milestone/target-arch` (`3e28cda`, без push, по ответу владельца); ветка `harness/bl-115-contract` создана от обновлённого milestone; `milestone/v5`/`milestone/mvp` не менялись.
  - **Verification:** `uv run pytest -q src/tests/unit/test_run_events.py src/tests/unit/test_agent_api_unit.py` — 49 passed; `./init.sh` (то же, что `make check`) EXIT=0 — **1602 passed / 4 skipped / 1 warning** (ruff/format чисто, `lint-imports` 10/10, guard self-test 89 assertions, ritual self-test 38/38; инфра + gateway подняты); `git status` чист после docs- и close-коммитов.
  - **Гейты:** ARCH-GATE — canon-check `compliant` (S11024, 2026-12-22; findings warning закрыты: планы 2026-12-18:3,120, `solution/sessions.md:200`, `progress.md:17/33/53-55/57`); REVIEW-GATE — N/A (docs-only, код/OpenAPI/тесты не менялись).
- Отклонения от плана:
  - Вариант «оставить deprecated»: OpenAPI (v1.4.1), `STEP_KEYS`, `docs/observability.md` и тесты не менялись — существующих `deprecated: true` и описаний «целевые события поле не эмитят» достаточно (canon-check подтвердил, что правка OpenAPI сломала бы критерий «контракт не изменён»).
  - Версии пакета/ADR не поднимались: решение — оперативный журнал (D-084), архитектурного изменения нет (canon-check: ADR/версия пакета v1.19 не меняются); отдельный «Факт S11024» в `ARCHITECTURE.md` избыточен — уточнена клауза факта S11020–S11023.
  - Merge `harness/target-tails` → `milestone/target-arch` выполнен локально до старта S11024 (обязательное предусловие сессии; по явному ответу владельца), без push/PR.
- Перенесено в другие сессии:
  - **Release/merge/PR** `milestone/target-arch` → `dev`/`main` — только по отдельной команде владельца (PR-чеклист — в отчёте S11023; без push/PR).
  - **BL-099** — q19 `join_ok=false` (лишнее ребро `e_products_items`, критерий S11022) остаётся открыт — отдельное решение/изменение планировщика или принятие остатка владельцем.
  - Новая фича в `feature_list.json` не начата; WIP=1 свободен.
