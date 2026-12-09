# S85 — BL-067 3.4: тесты, канон, закрытие feat-038

Этап: V6 (выпускная) — волна 3 BL-067, закрывает feat-038 | Владелец: агент | Зависимости: S84 | Оценка: 1.0 | Статус: ◐ в работе
Фичи: feat-038 — BL-067 волна 3: CI-гейт активации рёбер — пробы через источник, ci_report, draft→active; их dependencies уже в passing
Роль по фиче: закрывает feat-038 — финальная сессия, через make verify-feature

## ⚠️ Прочитай перед началом

Последняя сессия волны 3. Gate runner собирает `ci_report`, активация `draft → active`
работает только по passing-отчёту под `registry_writer`, DB-защита в control-миграции,
fail-closed и cost-guard — на месте. Осталось: тест-матрица (включая обе топологии),
канон-синхронизация, закрытие BL-026/BL-050(c), `make verify-feature F=feat-038`.

**Сознательно НЕ делается:** cutover `DB_TOPOLOGY=split` — S86; вопрос-кэш feat-016;
правки `hw-06/**` и `milestone/v5` (D-037); пересмотр `check_cost`/feat-012.

### Правила для исполнителя

1. Ветка — `feat-038-edge-ci-gate`; merge — в `feature/db-separate`; `milestone/*` и `hw-*` не трогать.
2. Интеграционный тест добавляется в `SUBSET` `scripts/check-topologies.sh` — гейт обеих
   топологий обязан исполнять матрицу CI-гейта, а не только `make check` по env.
3. Канон — тем же коммитом, что код (R10): не описывайте будущее как сделанное; cutover —
   отдельной строкой S86.
4. Закрытие — только `make verify-feature F=feat-038` (не вручную); evidence — в
   `feature_list.json` и отчёте сессии.
5. BL-026/BL-050(c) закрываются фактом: строка статуса в файле беклога + реестр;
   архивный перенос — `make archive` (не вручную).

## Предусловия

- [ ] S84 закрыта: `grep -c '^| S84 |.*✅' solution/sessions.md` → `1`
- [ ] `make check` зелёный; `make check-topologies` зелёный
- [ ] `make edge-ci-gate` и `make activate-edge` работают на сид-рёбрах; DB-guard в control-миграции
- [ ] feat-038 `active`; feat-037/036 `passing`
- [x] Сессия СТАРТУЕТ: шапка «◐ в работе», ARCH-GATE до кода

## Задачи

### Task 1: Аудит и добивание тест-матрицы CI-гейта (поправка canon-check W3/W4)

- Файл `src/tests/integration/test_edge_ci_gate.py` уже в `SUBSET` `check-topologies.sh`
  (S83) и содержит 22 интеграционных теста; юнит-правила — в `test_edge_ci_policy.py`,
  `test_edge_ci_composition.py`, `test_edge_activation.py` (файла `test_edge_ci_gate.py`
  в unit НЕТ — не создавать дубликат).
- Аудит «сценарий → существующий тест»: missing column, `join_operator != '='`, cast-retry,
  сироты/NULL, fan-out mismatch, идемпотентность, активация по passing/failing, DB-guard,
  temp-shadow — покрыты S83–S84.
- Добить реальные пробелы матрицы: несовместимые типы (интеграция), нулевой value-overlap,
  пустой join-probe, fan-out в обратную сторону, измеренная неуникальность, источник
  недоступен (fail-closed `error` без трассировки; кандидат W4), таймаут/cost-guard,
  отказ активации по `error`-отчёту, запись агентской роли в реестр.
- Самопроверка дискриминирующая (W6): числа passed по `test_edge_ci_gate.py` в обеих
  ногах `check-topologies` совпадают (exit 0 не доказывает, что split не скипнул).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_edge_ci_policy.py src/tests/unit/test_edge_ci_composition.py src/tests/unit/test_edge_activation.py -q
make infra-up && make infra-migrate && make ingest-source-catalog
uv run pytest src/tests/integration/test_edge_ci_gate.py -q
grep -n "test_edge_ci_gate" scripts/check-topologies.sh
```

---

### Task 2: Канон (дельта, без пересказа — canon-check W1/W2/W5)

- ADR-006: фактическая версия — v1.17, не v1.15. Дельта **v1.18** только про S85
  (закрытие BL-026/BL-050(c) фактом S83–S84); зачистить устаревшее §4.2 (~:125-126)
  «CHECK-ограничение … в ближайшей миграции … гейта активации в репо пока нет» →
  `ctrl_0007`/`agent_activate_edge` (реализовано S84). §4.4 — НЕ описывать evidence
  FK как факт: только указатель «режим `--fk-candidates` — BL-105, не реализовано».
- ADR-013: статус v1.13 + §4a.11 «S85 — волна 3 закрыта» (миграций нет; указатели на
  §4a.9/§4a.10, без пересказа). **ADR-005 не править** (ruling W3 S84: канал
  `registry_writer` уже в D-051/D-056, не в ADR-005).
- observability: новых алертов по error/failing-доле НЕ добавлять — кода/правил нет,
  описать как факт = дрейф; только существующие события `edge_ci.*`.
- RISKS R-S7: дельта — тест-матрица закрывает проверяемость митигаций; новых порогов нет.
- ARCHITECTURE §Components + c4-l2: `edge-ci-gate` и `activate-edge` в карту компонентов
  (рядом с тулзами волны 2); docs/adr/README — версии ADR-006/013; план v6 — статус волны 3.
- onboarding-kit §2/§5: роль `agent_ci_probe`, allowlist, PII-правило, cost-guard; runbook
  `reconcile → ingest → edge-ci-gate → activate → sync-graph`.
- ER: без изменений (S84 v1.22 уже содержит DB-защиту) — достаточно указателя.

**✅ Самопроверка:**

```bash
grep -n "v1.18\|BL-026\|BL-050" docs/adr/ADR-006-relationship-semantics.md | head
grep -n "4a.11\|волна 3 закрыта" docs/adr/ADR-013-db-separation.md | head
grep -n "edge-ci-gate\|activate-edge" docs/ARCHITECTURE.md docs/diagrams/c4-l2-container.md | head
grep -n "agent_ci_probe\|edge-ci-gate" docs/onboarding-kit.md | head
grep -n "BL-105" docs/adr/ADR-006-relationship-semantics.md
```

---

### Task 3: Закрытие BL-026 / BL-050(c) и feat-038

- BL-026: статус «закрыт (S85/feat-038)» + чем закрыт (gate runner, `ci_report`, активация,
  DB-guard, cost-guard, тесты); строка реестра `solution/backlog/README.md` обновлена.
- BL-050(c): закрыть полностью — CHECK `status <> 'active' OR join_operator = '='` уже в
  `ctrl_0007` (S84), гейт и активатор реализованы; «BL-047» — не использовать (закрыт,
  web-gateway); BL-056 (радиус CHECK-уровня) — решение владельца, S85 НЕ закрывает.
- `make verify-feature F=feat-038` → state=passing, evidence записан; BL-067 — волна 3 закрыта,
  остаётся cutover S86; `progress.md` — 4 секции.
- `hw-06/**`, `milestone/v5` — не изменены.

**✅ Самопроверка:**

```bash
make check-topologies                                  # exit 0, обе топологии + passed-count
make verify-feature F=feat-038                         # state=passing + evidence
grep -n '"id": "feat-038"' -A 14 feature_list.json | grep -E "state|evidence"
grep -n "закрыт (S85" solution/backlog/BL-026-edge-ci-gate.md
git diff --name-only "$(git merge-base HEAD feature/db-separate)"..HEAD | grep -E '^(hw-06/|\.docs/)' || echo "hw-06/.docs untouched"
```

## Критерии приёмки

- [ ] Тест-матрица покрывает статические проверки, пробы данных, fail-closed, cost-guard, активацию и DB-защиту; пробелы (типы, overlap, join-probe, обратный fan-out, уникальность, источник недоступен, error-отчёт, агентская запись) закрыты
- [ ] `make check-topologies` зелёный; passed-count `test_edge_ci_gate.py` в single и split совпадает (split не скипает)
- [ ] Канон синхронен коду (ADR-006 v1.18 без «v1.15»/стале-строк, ADR-013 v1.13, observability/RISKS/ARCHITECTURE/c4-l2/onboarding/ER; ADR-005 не тронут; FK-evidence — BL-105; новых алертов нет)
- [ ] BL-026 и BL-050(c) закрыты с evidence; реестр беклога обновлён
- [ ] `make verify-feature F=feat-038` → passing; evidence в `feature_list.json` и отчёте
- [ ] BL-067: волны 0–3 закрыты, открыт только cutover S86; `progress.md` обновлён
- [ ] `hw-06/**` и `milestone/v5` не изменены; репозиторий restartable (`./init.sh`)

## Ловушки

1. **`check-topologies` долгий** — матрица добавляет время к обеим ногам; не «оптимизируйте» через скип split-ноги, fail-closed важнее минуты.
2. **Тест на PII** — не тащите в фикстуры реальные ФИО/salary; только синтетические данные демо-стенда.
3. **Канон-дрейф** — не пишите «split уже дефолт»: это S86; и не объявляйте закрытыми BL, пока evidence не прогнан.
4. **DB-guard ломает фикстуры** — прямые `INSERT/UPDATE ... active` в тестах должны идти через функцию/разрешённый путь; иначе тесты «красные не по делу».
5. **verify-feature и гейты** — end-фаза требует заполненные ARCH-GATE и REVIEW-GATE; не запускайте `verify-feature` до code review и зелёного `make check`.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ violations — canon-check S85 (2026-12-09, architect): блокеров нет, MUST NOT не затронуты (тесты + docs; слои/зависимости/схема/DDL ER не меняются; D-011/D-037/D-054 соблюдены, cutover — S86); находки W1–W6 + N1–N3 закрыты правкой плана до первого коммита: ADR-006 — дельта v1.18 + зачистка ~:125-126 (не «v1.15»); ADR-005 не правится (W3 S84, канал в D-051/D-056); Task 1 — аудит существующих тестов, реальные unit-пути; «BL-047» → BL-056 (не закрывать); алерты/FK-evidence §4.4 — только по факту кода, иначе BL-105; ADR-013/ER/RISKS — дельта; + adr/README, план v6, c4-l2; self-checks дискриминирующие (passed-count обеих ног, BASE..HEAD)
- REVIEW-GATE: [✅ <Ready to merge? вердикт> + <BASE7>..<HEAD7> | N/A — <причина>]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - [Task: что реально сделано, коммиты, число тестов/ассертов, live-прогон]
- Отклонения от плана:
  - [что сделали не так, как в задаче, и почему; каждое отклонение — осознанное]
- Перенесено в другие сессии:
  - [ID сессии — что перенесено и почему; если в беклог — BL-NN-файл в solution/backlog/ (см. backlog/README.md)]
