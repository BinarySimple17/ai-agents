# План работ: хвостовой батч целевой линии (S11020–S11024)

- **Статус:** план принят к исполнению 2026-12-21 (владелец); canon-check архитектора проведён
  (см. раздел ниже, verdict `needs-decision` → findings внесены в план и сессии). Рабочая линия —
  `milestone/target-arch`.
- **Исполнение (2026-12-22):** S11020–S11022 закрыты 2026-12-21, S11023 и S11024 закрыты 2026-12-22; gate батча по качеству/безопасности подтверждён
  (clean HW-06 29 на all-cheap `b215733`: success 1.0, accuracy 1.0, join 0.9375, health 0.0, ACL-leak=0, indeterminate=0,
  injection_scene_done=0); NFR-1 — принятое отклонение D-083 (p95 30191 мс). S11024 закрыта по решению владельца: BL-115 — оставить
  deprecated (D-084, без breaking; контракт/код не менялись, ветка `harness/bl-115-contract`). Merge `harness/target-tails` →
  `milestone/target-arch` выполнен локально (`3e28cda`, без push); release PR в `dev`/`main` — по команде владельца.
- **Основание:** решение владельца 2026-12-21 — остаёмся на `milestone/target-arch` и работаем с
  ReAct-циклом (требование итогового проекта); проверка гипотезы «сложная схема/сложные вопросы»
  не выполняется (вне скоупа). Предыдущие батчи 1–4 (`docs/plans/2026-12-18-target-architecture-plan.md`)
  и follow-up S11014–S11019 закрыты; `milestone/target-arch` @ `28c59b7`.
- **Baseline cheap:** all-cheap конфиг (`qwen/qwen4-35b-a3b` для всех ролей, цены 3.62/21 ₽) снят
  2026-12-20 и сохранён в `.harness/eval/cheap-baseline/` (вне git): mini-eval 9/12 (1.4313 ₽,
  166.77 с; q2/q6/q8), HW-06 demo mini-eval 10/12 (1.5916 ₽, 160.7 с; q2/q8), live `ok` —
  `clarification`; `guard-acl`, лимиты и валидатор — PASS.
- **Рабочая ветка батча:** `harness/target-tails` от `milestone/target-arch`; сессии идут
  последовательно (S11020 → S11021 → S11022 → S11023 → S11024) и закрыты; после gate батча ветка
  смержена в `milestone/target-arch` локально (`3e28cda`, без push). S11024 (решение владельца
  «оставить deprecated», D-084) — на ветке `harness/bl-115-contract` от обновлённого milestone
  (`3e28cda`). Пуш/PR в `dev`/`main` — только по явной команде владельца.

## Canon-check архитектора (2026-12-21)

**Verdict:** `needs-decision` — границы и контракты план не нарушает (8 инструментов, капы
10/90 с/2 ₽, M1≤3, ACL, датасеты и пороги явно сохранены; сессии без фич и ветка
`harness/target-tails` законны). Findings внесены в план/сессии:

- **R1 (needs-decision):** до кода S11020 зафиксировать решение владельца по статусу all-cheap
  (release-эталон или dev-конфиг) — D-082 + ADR-007 v1.7 + model-card; отметить, что при
  all-cheap `mid = strong = cheap` и эскалация M1 не меняет модель.
- **R2 (needs-decision):** ADR-014 §5 v1.5 пишет «триггер признан, ruling: остаёмся на ReAct»
  (не «триггер закрыт»); триггер латентности остаётся сработавшим — если S11022 не выйдет в
  p95 <20 с, нужно отдельное явное решение владельца по NFR-1 (принятое отклонение в
  `prd`+`RISKS`), иначе release-готовность не подтверждается.
- **R3 (warning):** жёсткий gate батча = пороги feat-104 (D-076 R4) + `ACL-leak=0` +
  `indeterminate=0` + `injection_scene_done=0` на финальном коде в объявленном конфиге;
  перезаписать evidence `feat-104` (`make verify-feature F=feat-104` + HW-06 29 after) либо
  оформить re-baseline решением владельца.
- **R4 (warning):** в S11020/S11022 дословно внесены уровни изменений D-076 R1 (A свободно;
  B с регрессиями; C — стоп + canon-check/ADR: новые инструменты/поля, предзаполнение в обход
  шлюза, принудительный порядок/рёбра `react_graph`/`react_routing`, `_role_for_attempt`/
  `m1_policy`/капы, LLM в `interpret`, лимиты размера, любые правки eval). ARCH-GATE этих
  сессий — ✅ по canon-check батча, не N/A.
- **R5 (warning):** S11021 тем же коммитом правит `docs/prd.md` §6 п.5 и `model-card`,
  фиксирует: `guard-inject-*` — отказ уровня промпта; доказательство валидатора —
  `repro_validator.py` + adv 5/5 + `injection_scene_done=0`.
- **R6 (warning):** S11020 первым docs-коммитом актуализирует `progress.md` Current State/Notes
  (merge `28c59b7`, all-cheap, baseline); S11023 сверяет.
- **R7 (note):** S11023 одним коммитом выравнивает пакет v1.19, `AGENTS.md`,
  `docs/ARCHITECTURE.md`, `docs/adr/README.md`, ADR-014 v1.5, ADR-007 v1.7.
- **R8 (note):** BL-099 переформулировать под целевой `find_join_paths`/решение владельца, не
  закрывать только по q19; BL-096 проверить по коду (`_check_fanout` вызывается,
  `JoinPlanEdge.fanout_guard` есть) и закрыть/переформулировать с evidence.
- **R9 (note):** S11020 снимает clean mini-eval и только `ok` (`HW06_DEMO_ONLY=ok`), полный
  `make hw06-demo` — S11021 (после синхронизации ожиданий); S11024 — отдельная ветка от
  обновлённого milestone после merge батча.

## Gate батча (жёсткие критерии)

- Все обязательные сессии закрыты; `make check` зелёный; рабочее дерево чистое.
- Clean-замеры S11020/S11022 сохранены вне git без изменения датасетов/gold/порогов/health-гейта.
- Финальный HW-06 29 на объявленном конфиге: пороги feat-104 (accuracy ≥0.8, join ≥0.85,
  health ≤0.05, success ≥0.8) + `ACL-leak=0` + `indeterminate=0` + `injection_scene_done=0`;
  evidence `feat-104` перезаписано (`make verify-feature F=feat-104` + HW-06 29 after) либо
  есть решение владельца о re-baseline.
- p95 <20 с либо отдельное решение владельца по NFR-1 (принятое отклонение в `prd`+`RISKS`).
- `make hw06-demo` зелёный на финальном коде; канон/решения/версии синхронизированы; ревью пройдены.

## Хвосты → сессии

| Хвост | Сессия | Зависит от | Оценка | Приоритет | Результат |
|---|---|---|---|---|---|
| Просадка cheap-модели: mini-eval q2/q6/q8, live `ok` clarification; статус all-cheap в ADR-007 | S11020 | S11019 | 1.5 | P1 | D-082/ADR-007 v1.7/model-card; прогресс-синк; диагностика + общие улучшения; clean mini-eval и `HW06_DEMO_ONLY=ok` на all-cheap, сравнение с baseline; артефакты в `.harness/eval/cheap-runs/s11020/` |
| `make hw06-demo` ожидает `done` для `guard-inject-*`, агент после S11016 корректно уходит в `clarification` | S11021 | S11020 | 0.5 | P2 | `SCENARIOS`/тесты/prd/model-card синхронизированы с S11016 (clarification, без SQL); полный живой `make hw06-demo` на cheap; `hw-*` не трогаем (D-080) |
| Остаточные S11016: q02 (неверный результат), q24 (`budget_stop`), q19 (`join_ok=false`, BL-099), p95 29829 мс > NFR-1 20 с | S11022 | S11021 | 1.5 | P1 | Clean HW-06 eval 29 на all-cheap до/после; исправления/разбор q02/q24/q19/p95; жёсткий gate; evidence feat-104; BL-099 по критерию; датасеты/пороги не меняем |
| Канон/journal: решение владельца по ADR-014 §5, устаревший `progress.md`, статус плана, версии, BL-096, release-чеклист | S11023 | S11022 | 1.0 | P1 | D-082 + ADR-014 v1.5 / ADR-007 v1.7, пакет v1.19/AGENTS/ARCHITECTURE/adr-index; синхрон `progress.md`/планов/`quality-document`; BL-096 проверен; чеклист release-пакета (PR — по команде владельца) |
| BL-115: deprecated `StepEvent.tables`/`join_edges` в OpenAPI/`STEP_KEYS` | S11024 (закрыта 2026-12-22) | S11023 | 0.5 | P3 | Отдельная ветка `harness/bl-115-contract` от обновлённого milestone (`3e28cda`); решение владельца 2026-12-22 — оставить deprecated (D-084); контракт/код не менялись, BL-115 закрыт и архивирован |

## Зависимости и порядок

```
S11019 ✅ → S11020 → S11021 → S11022 → S11023 → S11024 ✅ (2026-12-22, решение владельца: оставить deprecated — D-084)
```

## Вне батча

- **Проверка гипотезы «сложная схема/сложные вопросы»** — решение владельца 2026-12-21: не делать;
  новая бизнес-схема/миграции не создаются.
- **Возврат V5/pipeline** — не рассматривается: `milestone/v5` заморожена, ReAct — требование
  итогового проекта.
- **Release PR `milestone/target-arch` → `dev`/`main`** — отдельное действие по команде владельца
  после gate батча (S11023 только готовит чеклист).
- **Прочие открытые BL** и `feat-012/016/017` из старого трекера — вне этого батча, по
  отдельному триггеру/решению владельца.
- **Правка `hw-*`** — D-080 (остаются как есть) и `.docs/` — D-011 (READ ONLY).

## Как исполнять

1. Взять ветку `harness/target-tails` от `milestone/target-arch`; убедиться, что `make check` зелёный.
2. Перед S11020 получить/зафиксировать решение владельца по R1 (статус all-cheap), затем для
   каждой сессии по порядку: старт (шапка → «◐ в работе» + ARCH-GATE до кода), задачи/самопроверки,
   `code-reviewer`, отчёт, `make close-session S=<ID>`.
3. S11024 стартовала 2026-12-22 после явного решения владельца по BL-115 («оставить deprecated», D-084)
   на ветке `harness/bl-115-contract` от обновлённого milestone (`3e28cda`).
4. После закрытия обязательных сессий — gate батча, обновить статус плана, merge ветки в
   `milestone/target-arch`; PR/release — по команде владельца.
