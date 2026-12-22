# S11023 — Канон, решения владельца и release-готовность

Этап: целевая линия, хвосты после S11019 — канон и release-готовность (ветка `harness/target-tails` от `milestone/target-arch`) | Владелец: агент | Зависимости: S11022 | Оценка: 1.0 | Статус: ✅ 2026-12-22
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

Решения/факты после S11019, которые нужно синхронизировать с каноном и журналами:

- **Владелец 2026-12-21:** остаёмся на ветке `milestone/target-arch` и работаем с ReAct-циклом —
  это требование итогового проекта; проверку гипотезы «сложная схема/сложные вопросы»
  не делаем (вне скоупа). По R2 canon-check: ADR-014 §5 (v1.5, S11020) писал не «триггер закрыт»,
  а «триггер признан, ruling: остаёмся на ReAct» (V5 не возвращаем, гипотеза вне скоупа);
  триггер латентности остаётся сработавшим — если S11022 не вышел в p95 <20 с, нужно
  отдельное явное решение владельца по NFR-1 (принятое отклонение в `prd`+`RISKS`), иначе
  release-готовность не подтверждается.
- **All-cheap / ADR-007 (R1 canon-check):** статус all-cheap (release-эталон или dev-конфиг)
  фиксируется D-082 + ADR-007 v1.7 + model-card до кода S11020; сессия проверяет, что
  запись есть и согласована (M1-эскалация при mid=strong=cheap не меняет модель).
- **`progress.md`:** merge `28c59b7` в `milestone/target-arch`, all-cheap и baseline уже
  актуализируются в S11020 первым docs-коммитом (R6 canon-check); S11023 финально сверяет
  Current State/Notes после S11020–S11022.
- **`docs/plans/2026-12-18-target-architecture-plan.md`** не фиксирует завершение
  батчей/перехода и новый хвостовой батч; нужен статус/gate и ссылка на
  `docs/plans/2026-12-21-target-tails-batch.md`.
- **Версионные метаданные (R7 canon-check):** `docs/arch-package.md` v1.18 vs `AGENTS.md`
  «v1.17»; `docs/adr/README.md` и `docs/ARCHITECTURE.md` держат ADR-014 v1.4 — одним коммитом
  выровнять пакет v1.19, AGENTS.md, ARCHITECTURE.md, индекс ADR (ADR-014 v1.6 (v1.5 — S11020), ADR-007 v1.7).
- **BL-096 (R8 canon-check):** запись может быть устаревшей — `_check_fanout` вызывается,
  `JoinPlanEdge.fanout_guard` есть; проверить код/тесты и закрыть/переформулировать
  (остаток по подзапросам — BL-060), не тащить в release-чеклист как открытое отклонение
  ADR-006 §4.6 без проверки.
- **BL-115** (deprecated `StepEvent.tables`/`join_edges`) — отдельное решение владельца,
  вынесено в условную S11024; здесь только отразить статус/ссылку, не принимать решение молча.
- **Release/PR:** `milestone/target-arch` не слит в `dev`/`main`; PR/merge — только по
  явной команде владельца. Сессия готовит канон/чеклист готовности, но PR не создаёт.

Скоуп:
1. Зафиксировать решение владельца (D-082) и ревизии ADR-014 v1.6 (v1.5 — S11020) / ADR-007 v1.7 (если
  ещё не записано S11020), пакет v1.19 / AGENTS.md / ARCHITECTURE.md / adr/README;
  отразить cheap-режим, итоги S11020–S11022, NFR-1/p95 и правило «триггер признан, ruling:
  остаёмся на ReAct» в `docs/prd.md`/`docs/model-card.md`/`docs/quality-document.md`.
2. Актуализировать `progress.md` (Current State/Blockers/Decisions/Notes), план-документ
  (статус батчей 1–4, gate батча 4, хвостовой батч S11020–S11024), `solution/sessions.md`
  (текущее состояние/хвосты) и `docs/quality-document.md` — без дублирования и без
  переписывания исторических `hw-*`/`.docs/`; проверить и закрыть/переформулировать BL-096.
3. Проверить готовность к release: `make check`, `./init.sh`, чистый git, отсутствие
  stale-ссылок/противоречий, жёсткий gate (пороги feat-104 + ACL-leak=0 + indeterminate=0 +
  injection_scene_done=0 на финальном коде в объявленном конфиге; p95 <20 с либо решение
  владельца по NFR-1), зафиксировать чеклист PR `milestone/target-arch` → `dev`
  (release PR → `main`) как ожидающий команды владельца; закрыть сессию.

Сознательно НЕ делается:
- создание PR/merge/push в `dev`/`main` без команды владельца; правка `milestone/v5`/`milestone/mvp`;
- возврат V5/pipeline; проверка гипотезы сложной схемы/новые миграции бизнес-схемы;
- удаление/изменение `StepEvent.tables`/`join_edges` (S11024, решение владельца);
- правка `hw-*` (D-080) и `.docs/` (D-011); изменение runtime-кода/датасетов/порогов.

### Правила для исполнителя

1. Работать на ветке `harness/target-tails` от `milestone/target-arch`; документальные
   правки — тем же коммитом/сессией; `milestone/v5`/`milestone/mvp` не изменять.
2. Решение владельца фиксировать буквально (D-082 + ADR-014 v1.6 (v1.5 — S11020)), не додумывать новые
   требования и не расширять скоуп на сложную схему/гипотезу.
3. `progress.md` обновлять по 4 секциям (D-043), без дублирования файлов сессий/реестра;
   `solution/sessions.md` «Текущее состояние» обновит `make close-session`.
4. Секреты/DSN/токены не печатать; не менять runtime-код без необходимости; если код не
   менялся — REVIEW-GATE `N/A` с внятной причиной; `make check` зелёный до закрытия.

## Предусловия

- [x] S11022 закрыта: `test -f solution/sessions/archive/S11022_session.md` → exit 0
- [x] `make check` зелёный; рабочее дерево чистое (кроме запланированных правок этой сессии)
- [x] Запланированные хвостовые сессии S11020–S11024 оформлены в `solution/sessions/` и `docs/plans/2026-12-21-target-tails-batch.md`
- [x] Сессия СТАРТУЕТ: статус шапки → «◐ в работе», ARCH-GATE резолвлен ДО кода

## Задачи

### Task 1: Зафиксировать решение владельца и синхронизировать канон

Записать/сверить D-082 в `DECISIONS.md`: остаёмся на `milestone/target-arch`/ReAct
(требование итогового проекта); по ADR-014 §5 — «триггер признан, ruling: остаёмся на
ReAct», V5 не возвращаем, гипотеза сложной схемы/вопросов вне скоупа; статус all-cheap
(release-эталон/dev-конфиг) и ADR-007 v1.7/model-card (R1); при p95 ≥20 с — решение
владельца по NFR-1 в `prd`+`RISKS` (или явно зафиксировать, что release не подтверждён).
Обновить ADR-014 v1.6 (v1.5 — S11020), ADR-007 v1.7 (если не в S11020), пакет v1.19, `AGENTS.md`,
`docs/ARCHITECTURE.md`, `docs/adr/README.md`, `docs/prd.md`, `docs/model-card.md`,
`docs/quality-document.md` — только по факту (cheap-режим/итоги S11020–S11022, без
выдуманных метрик).

**✅ Самопроверка:**

```bash
grep -n "D-082" DECISIONS.md   # запись найдена
grep -n "триггер признан\|ruling\|D-082" docs/adr/ADR-014-fsm-react-solve-loop.md   # ревизия §5 отражена
grep -n "v1.19\|v1.17" docs/arch-package.md AGENTS.md   # версии пакета согласованы
make check   # EXIT=0
```

### Task 2: Актуализировать progress, план, sessions-индекс и BL-096

Сверить/обновить `progress.md` (Current State, Blockers / Risks, Decisions Made, Notes
for Next Session): merge S11016–S11019 (`28c59b7`) и all-cheap/baseline уже внесены S11020;
добавить итоги S11020–S11022, открытые хвосты (S11024/BL-115, release PR), актуальные
артефакты. Обновить `docs/plans/2026-12-18-target-architecture-plan.md` (статус плана/
батчей 1–4, gate батча 4, ссылка на хвостовой батч) и
`docs/plans/2026-12-21-target-tails-batch.md` (статус/gate по факту); проверить
`solution/sessions.md` на консистентность строк S11020–S11024 и «Текущего состояния»
(его обновит close-session). Проверить BL-096 по коду/тестам (`_check_fanout` вызывается,
`JoinPlanEdge.fanout_guard` есть): закрыть/переформулировать запись с evidence, не
оставлять устаревшее «отклонение ADR-006 §4.6» в release-чеклисте. Убрать явные
противоречия/устаревшие строки в затронутых доках.

**✅ Самопроверка:**

```bash
test -f docs/plans/2026-12-21-target-tails-batch.md
grep -n "28c59b7" progress.md   # merge отражён
grep -n "S11020\|S11021\|S11022\|S11023\|S11024" solution/sessions.md   # строки батча на месте
grep -n "BL-096" solution/backlog/README.md   # статус закрыт/переформулирован с evidence
make check   # EXIT=0
```

### Task 3: Release-готовность, проверки и закрытие

Проверить готовность к release (без создания PR): `./init.sh` / `make check` зелёный,
`git status` чистый после коммитов, `lint-imports` 10/10, guard/rituals self-test;
подтвердить жёсткий gate батча (пороги feat-104 + ACL-leak=0 + indeterminate=0 +
injection_scene_done=0 на финальном коде в объявленном конфиге; p95 <20 с либо явное
решение владельца по NFR-1; evidence feat-104 актуально); сформировать в отчёте чеклист
release-пакета (`milestone/target-arch` → `dev`, затем `main`, тег версии) как ожидающий
команды владельца; проверить отсутствие незакоммиченных артефактов/секретов. Заполнить
отчёт/REVIEW-GATE (`N/A` если только доки), `progress.md`, закрыть сессию
`make close-session S=S11023`.

**✅ Самопроверка:**

```bash
make check   # EXIT=0
git status --short   # чисто/allowlist после коммита
```

## Критерии приёмки

- [x] D-082 и ревизия ADR-014 v1.6 (v1.5 — S11020) фиксируют: триггер §5 признан, ruling — остаёмся на ReAct/`milestone/target-arch`, V5 не возвращаем, гипотеза сложной схемы вне скоупа; статус all-cheap/ADR-007 v1.7/model-card и (при p95 ≥20 с) решение владельца по NFR-1 отражены.
- [x] Версионные метаданные синхронизированы: пакет v1.19, `AGENTS.md`, `ARCHITECTURE.md`, `adr/README`, ADR-014 v1.6 (v1.5 — S11020), ADR-007 v1.7.
- [x] `progress.md`, план-документы и `docs/quality-document.md` синхронизированы с фактами (merge `28c59b7`, cheap-baseline, итоги S11020–S11022, хвосты); противоречий нет; BL-096 проверен и закрыт/переформулирован.
- [x] Release-чеклист подготовлен и описан в отчёте; жёсткий gate подтверждён; PR/merge в `dev`/`main` не выполнялись без команды владельца.
- [x] `make check` зелёный; отчёт и гейты заполнены; `make close-session S=S11023`.

## Ловушки

1. **Не переписать канон молча:** решение владельца фиксируется один раз (D-082 + ADR-014), остальные доки ссылаются на него; история/закрытые сессии не переписываются.
2. **Не создавать PR/не пушить в `dev`/`main`:** release — отдельное действие по команде владельца; локальные хуки защищают, но и инициативы не проявлять.
3. **Не додумывать гипотезу сложной схемы:** владелец явно сказал её не делать; в доках — только факт «вне скоупа», без обещаний.
4. **`progress.md` — 4 секции D-043:** не дублировать файлы сессий/реестры; не менять исторические `hw-*` (D-080) и `.docs/` (D-011).
5. **BL-115:** не принимать решение за владельца; только статус/ссылка на S11024.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ canon-check батча 2026-12-21 (verdict `needs-decision`, findings R1/R2/R7; R1 закрыт D-082 в S11020; R2 — триггер §5 признан, ruling «остаёмся на ReAct»; правок runtime/границ/схемы нет — только доки-канон) — `docs/plans/2026-12-21-target-tails-batch.md` §Canon-check
- REVIEW-GATE: N/A — docs-only (правки только docs/, DECISIONS.md, AGENTS.md, solution/backlog, progress.md и файл сессии; runtime-код/тесты/OpenAPI/миграции не менялись, `make check` зелёный)

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **D-083** (решение владельца 2026-12-21): остаёмся на `milestone/target-arch`/ReAct (revisit-триггер ADR-014 §5 признан сработавшим; V5/pipeline не возвращаем, проверка гипотезы «сложная схема/сложные вопросы» вне скоупа); принятое владельцем отклонение **NFR-1** — p95 30191 мс > 20 с на all-cheap dev-конфиге (D-082) при порогах feat-104 (success 1.0, accuracy 1.0, join 0.9375, health 0.0, ACL-leak=0, indeterminate=0, injection_scene_done=0); статус all-cheap — dev-конфиг, release-эталон — ролевая матрица ADR-007 §4. Записано в `DECISIONS.md` (D-083), `docs/prd.md` (v1.21, §5 NFR-1/§6, финальный clean-замер S11022), `docs/RISKS.md` (v1.4, ревизия + R-C2), `docs/adr/ADR-014` (v1.6, §5 + трассировка).
  - **Канон/версии выровнены:** пакет v1.19 (`docs/arch-package.md`, состав/история), `AGENTS.md`, `docs/ARCHITECTURE.md` (факт S11020–S11023), `docs/adr/README.md` (ADR-007 v1.7, ADR-014 v1.6, блок S11023), `docs/model-card.md` v1.16, `docs/prd.md` v1.21, `docs/RISKS.md` v1.4; `docs/quality-document.md` — S11023 + строка модуля `docs/`.
  - **Планы и журналы:** `docs/plans/2026-12-18-target-architecture-plan.md` (статус батчей 1–4, gate батча 4, ссылка на хвостовой батч, Gate решения S11023), `docs/plans/2026-12-21-target-tails-batch.md` (исполнение S11020–S11023, gate, NFR-1 D-083, S11024 условная), `progress.md` (4 секции: Current State/Blockers/Decisions/Notes), `solution/sessions.md`/файл сессии.
  - **BL-096:** проверен по коду и закрыт как устаревшая запись — `domain/sql_validation.py::_check_fanout` вызывается из `validate` (`_check_fanout(audit, join_plan, issues_hallucination)`), `JoinPlanEdge.fanout_guard`/`fanout_one_side` есть в `domain/join_plan.py`; `uv run pytest -q src/tests/unit/test_fanout_guard.py` — 36 passed; файл перенесён в `solution/backlog/archive/`, реестр обновлён. BL-099 (q19, критерий S11022) остаётся открыт; BL-115 — решение владельца (S11024).
  - **Release-готовность / чеклист (не выполнялся, ожидает команды владельца):** (1) merge `harness/target-tails` → `milestone/target-arch` (gate пройден); (2) PR `milestone/target-arch` → `dev` (`gh pr create --base dev`), CI на milestone-ветке; (3) release PR `dev` → `main` + тег версии; (4) `./init.sh`/`make check` на итоговой ветке; S11024* — отдельно по решению по BL-115. Жёсткий gate подтверждён на `b215733` (`git_dirty=false`, all-cheap dev-конфиг): HW-06 29 — успех/точность/join/health = 1.0/1.0/0.9375/0.0, avg 0.1294 ₽, p95 30191 мс (принятое отклонение D-083), ACL-leak=0, indeterminate=0, injection_scene_done=0, adv 5/5 PASS, degrade 0, budget_stop 0; mini-eval 12/12; `make hw06-demo` зелёный (S11021); evidence feat-104 актуально (states не менялись).
  - **Verification:** `./init.sh` exit 0 — **1602 passed / 4 skipped / 1 warning** (core-инфра + gateway подняты; ruff check/format чисто, `lint-imports` 10/10, guard self-test 89 assertions, ritual self-test 38/38); `git status` чист после docs- и close-коммитов; `hw-*` (D-080) и `.docs/` (D-011) не менялись; секреты/DSN не печатались.
- Отклонения от плана:
  - ADR-014 — ревизия **v1.6**, а не v1.5: v1.5 уже занята S11020 (промпт probe/фильтры/кальки); ruling §5 и принятое отклонение NFR-1 оформлены v1.6. Ссылки в плане/сессии уточнены.
  - Точный счёт `make check` — 1602 passed / 4 skipped / 1 warning (в S11022 было 1604/1 при поднятом дополнительном профиле); exit 0, все обязательные проверки пройдены.
  - p95 < 20 с не достигнут (30191 мс): по явному решению владельца оформлено принятое отклонение NFR-1 (D-083), release-готовность по качеству/безопасности подтверждена; PR/merge не выполнялись.
- Перенесено в другие сессии:
  - **S11024 (условная)** — BL-115 (`StepEvent.tables`/`join_edges` deprecated): только после явного решения владельца, отдельная ветка `harness/bl-115-contract` от обновлённого `milestone/target-arch` после merge хвостового батча.
  - **BL-099** — q19 `join_ok=false` (лишнее ребро `e_products_items`) остаётся открыт с критерием S11022 (отдельное решение/изменение планировщика или принятие остатка владельцем).
  - **Release/merge/PR** `milestone/target-arch` → `dev`/`main` — по отдельной команде владельца (чеклист выше).
