# S85 — BL-067 3.4: тесты, канон, закрытие feat-038

Этап: V6 (выпускная) — волна 3 BL-067, закрывает feat-038 | Владелец: агент | Зависимости: S84 | Оценка: 1.0 | Статус: [ ] не начата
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
- [ ] Сессия СТАРТУЕТ: шапка «◐ в работе», ARCH-GATE до кода

## Задачи

### Task 1: Тест-матрица CI-гейта (~12 сценариев)

- Минимум: missing column; type mismatch; `join_operator != '='`; нулевое value-overlap;
  пустой join-probe; cast-retry (int↔text); fan-out mismatch в обе стороны; уникальность/
  сироты; источник недоступен; таймаут/cost-guard; активация по failing/error-отчёту
  отклоняется; агентская роль не может писать; повторный прогон идемпотентен; DB-guard
  отклоняет прямой `UPDATE` в `active`.
- Юнит — детерминированные правила вердикта и сравнение `cardinality`; интеграция — реальные
  пробы на демо-стенде (тесты без инфры скипаются с причиной).
- Добавить `src/tests/integration/test_edge_ci_gate.py` в `SUBSET` `check-topologies.sh`
  (single и split исполняют один и тот же набор; split не скипается молча).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_edge_ci_gate.py -q
make infra-up && make infra-migrate && make ingest-source-catalog
uv run pytest src/tests/integration/test_edge_ci_gate.py -q     # ~12 сценариев
grep -n "test_edge_ci_gate" scripts/check-topologies.sh
```

---

### Task 2: Канон

- ADR-006 v1.15 §4.2: гейт активации реализован — перечень проверок (колонки/типы/уникальность/
  сироты/fan-out/оператор `=`/value-overlap/join-probe), `ci_report` как протокол, активация
  владельцем под `registry_writer`, DB-защита; BL-050(c) наследуется гейтом; §4.4 — evidence
  FK-кандидатов тем же адаптером (ранжирование — после волны 3, если не в сессии).
- ADR-013: дополнение §4a (волна 3 — пробы под сервисной ролью, allowlist, PII вне проб,
  cost-guard, fail-closed) и статус «волна 3 закрыта».
- ADR-005 §4 / D-051: канал `registry_writer` (только активация, не runtime).
- observability: события/метрики `edge_ci.*`, алерты по error/failing-доле (если применимо).
- RISKS: риск «стоимость/PII проб на источнике» + митигация (allowlist, только ключевые колонки,
  агрегаты, cost-guard); ARchitecture/as-is — gate runner и активатор в карте компонентов.
- onboarding-kit §2/§5: пробная роль и allowlist для CI-проб, PII-правило, cost-guard; runbook
  эксплуатации: `reconcile → ingest → edge-ci-gate → activate → sync-graph`.
- ER: control-объекты/функция активации (схема не меняется, кроме control-миграции S84).

**✅ Самопроверка:**

```bash
grep -n "CI-гейт\|ci_report\|draft.*active" docs/adr/ADR-006-relationship-semantics.md | head
grep -n "edge_ci\|cost-guard" docs/observability.md docs/RISKS.md docs/onboarding-kit.md | head
grep -n "registry_writer" docs/adr/ADR-005* docs/adr/ADR-013-db-separation.md | head
```

---

### Task 3: Закрытие BL-026 / BL-050(c) и feat-038

- BL-026: статус «закрыт (S85/feat-038)» + чем закрыт (gate runner, `ci_report`, активация,
  DB-guard, cost-guard, тесты); строка реестра `solution/backlog/README.md` обновлена.
- BL-050(c): пометить исполненным в составе гейта (пункт «оператор `=`»); хвост CHECK-уровня —
  по факту миграции S84, иначе явная строка в BL-047/BL-056.
- `make verify-feature F=feat-038` → state=passing, evidence записан; BL-067 — волна 3 закрыта,
  остаётся cutover S86; `progress.md` — 4 секции.
- `hw-06/**`, `milestone/v5` — не изменены.

**✅ Самопроверка:**

```bash
make check-topologies                                  # exit 0, обе топологии
make verify-feature F=feat-038                         # state=passing + evidence
grep -n '"id": "feat-038"' -A 14 feature_list.json | grep -E "state|evidence"
grep -n "Статус" solution/backlog/BL-026-edge-ci-gate.md
git diff --name-only | grep '^hw-06/' || echo "hw-06 untouched"
```

## Критерии приёмки

- [ ] Тест-матрица покрывает статические проверки, пробы данных, fail-closed, cost-guard, активацию и DB-защиту; интеграционный файл в `SUBSET` обеих топологий
- [ ] `make check-topologies` зелёный; split-нога исполняет матрицу, а не скипает
- [ ] Канон синхронен коду (ADR-006/013/005, observability, RISKS, ARCHITECTURE, onboarding-kit, runbook, ER)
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

- ARCH-GATE: [✅ <verdict: compliant | violations | needs-decision> + <план/файл> | N/A — <причина>]
- REVIEW-GATE: [✅ <Ready to merge? вердикт> + <BASE7>..<HEAD7> | N/A — <причина>]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - [Task: что реально сделано, коммиты, число тестов/ассертов, live-прогон]
- Отклонения от плана:
  - [что сделали не так, как в задаче, и почему; каждое отклонение — осознанное]
- Перенесено в другие сессии:
  - [ID сессии — что перенесено и почему; если в беклог — BL-NN-файл в solution/backlog/ (см. backlog/README.md)]
