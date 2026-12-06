# S76 — BL-067 волна 1 (1.5): capability-check источника с честным статусом

Этап: V6 (выпускная) — волна 1 BL-067, закрывает feat-036 | Владелец: агент | Зависимости: S75 | Оценка: 1 | Статус: [ ] не начата
Фичи: feat-036 — BL-067 волна 0+1: антисцепки, карта DSN, две истории Alembic, реестр источников, split-стенд; их dependencies уже в passing
Роль по фиче: закрывает feat-036 — финальная сессия, через make verify-feature

## ⚠️ Прочитай перед началом

Исполнитель — ИИ-агент. Последний шаг волны 1 и **закрывающая сессия feat-036**. Рубеж 5 на
внешнем источнике держится контрактом onboarding-kit (R7): read-only, timeout, GRANT SELECT,
`search_path`; RLS — опция источника. Честность: способности источника проверяются при старте
и периодически, статус идёт в трейс (и, при решении canon-check, в `/readyz`) — не молчание.

**Сознательно НЕ делается:** повторная реализация `SET LOCAL transaction_read_only` (исполнено
S45); RLS-политики на чужой БД (невозможно — R7); снимок/каталог волны 2; cutover (S86);
настройка прав источника (onboarding-kit — вне кода агента).

### Правила для исполнителя

1. Ветка — `feat-036-capability-check` от `feature/db-separate` (после S75); merge — в `feature/db-separate` (в `milestone/mvp` — только после полного завершения разделения, D-049); `milestone/v5` и `hw-*` не трогать.
2. Проба идёт **под ролью канала исполнения** (data DSN, `agent_ro`); никаких паролей/DSN в
   событии и логах; значения только статусы (PASS/FAIL/UNKNOWN) и имена проверок.
3. RLS на внешнем источнике — не гарантия агента: отсутствие RLS — `UNKNOWN`/`WARN` с честной
   причиной, не молчаливый PASS (R7; риск 4 плана §6).
4. Периодичность/таймаут — `Settings` с именованными константами и комментарием «почему»;
   сбой пробы не валит прогон (fail-open наблюдаемости), но статус честный.
5. ARCH-GATE — до кода: canon-check по ADR-013 §4.4/R7, security §2.1/§5, observability;
   ruling — блокирует ли FAIL readiness и где живёт период (composition/runtime).

## Предусловия

- [ ] S75 закрыта: `grep -c '^| S75 |.*✅' solution/sessions.md` → `1`
- [ ] `make check` зелёный; feat-036 в state=active; `make check-topologies` зелёный (ещё до правок — baseline)
- [ ] Обе топологии поднимаются (`make infra-up` / `make infra-split-up`)
- [ ] Сессия СТАРТУЕТ: статус «◐ в работе» + ARCH-GATE резолвлен ДО кода

## Задачи

### Task 1: Проба способностей источника

Инфраструктурный адаптер проверки (data DSN): `transaction_read_only`/role default;
`statement_timeout` (≤ 30 s или явный статус); видимость/grant на объявленные таблицы
(`has_table_privilege`); RLS на объявленных таблицах (`pg_class.relrowsecurity`) — PASS/UNKNOWN;
`current_schema()`/`search_path`. Результат — типизированный отчёт (список проверок со
статусами и причиной). Порт/шов — по решению canon-check (protocol в application, если нужен
повторно, либо composition-уровень без нового порта).

**✅ Самопроверка:**

```bash
grep -rn "capability" src/text_to_sql_agent --include=*.py | head
uv run pytest src/tests/unit/test_capability_check.py -q
make infra-up && uv run pytest src/tests/integration/test_capability_check.py -q   # PASS на single
```

---

### Task 2: Старт/периодика и трейс

Запуск пробы при сборке `AppRuntime`/container и периодически (фон или ленивая проверка с TTL —
решение canon-check); событие `capability.check` через порт `Tracer` с честными статусами;
опционально — сводка в `/readyz`. Периодичность/таймаут — `Settings`. В split проба идёт на
business-PG (RLS может быть UNKNOWN — это ожидаемо и видно).

**✅ Самопроверка:**

```bash
grep -rn "capability.check" src/text_to_sql_agent --include=*.py
make infra-split-up && make infra-split-migrate
DB_TOPOLOGY=split make hw06-smoke 2>/dev/null || true   # событие в трейсе (L3)
uv run pytest src/tests/integration/test_capability_check.py -q
```

---

### Task 3: Закрытие feat-036

`make check-topologies` зелёный; `make hw06-smoke` — обе топологии (single, затем split);
`make verify-feature F=feat-036` → state=passing с evidence; отчёт сессии с живым evidence
обоих прогонов; `progress.md` (4 секции), REVIEW-GATE; BL-067 — отметить выполненную часть
(волны 0+1) со ссылкой на следующие волны.

**✅ Самопроверка:**

```bash
make check-topologies                                       # exit 0
make hw06-smoke                                             # single — PASS
make verify-feature F=feat-036                              # state=passing, evidence записан
./init.sh                                                   # exit 0
grep -n '"id": "feat-036"' -A 12 feature_list.json | grep state   # passing
```

## Критерии приёмки

- [ ] Capability-check при старте и периодически; статусы PASS/FAIL/UNKNOWN честные (RLS на внешнем — не ложный PASS)
- [ ] Событие `capability.check` в трейсе; секреты/DSN в событие не попадают
- [ ] Проба не валит прогон при сбое наблюдаемости; период/таймаут — Settings с комментариями
- [ ] Single и split проверены живьём; `make check-topologies` и `make hw06-smoke` зелёные
- [ ] feat-036 → `passing` через `make verify-feature`; evidence в `feature_list.json` и отчёте
- [ ] Канон (observability/security/ADR-005 §4) синхронен; `hw-06/**` не изменён; `./init.sh` зелёный
- [ ] Отчёт сессии, REVIEW-GATE, `progress.md` (4 секции) заполнены; репозиторий restartable

## Ловушки

1. **`SET LOCAL transaction_read_only` уже есть (S45)** — не дублировать и не «усиливать» вторым замком; проверка лишь читает статус.
2. **RLS на чужой БД не создаётся** — статус `UNKNOWN` с причиной «источник не гарантирует RLS»; `FAIL` — только там, где обязательство onboarding нарушено.
3. **Проба под сервисным DSN** даст ложный PASS — только data-канал/`agent_ro`.
4. **Секреты в событии:** `Tracer`-payload — только имена проверок/статусы; тест на отсутствие `postgresql://` и пароля.
5. **Периодика без ограничителя** — лишняя нагрузка; TTL/интервал — настройка, не магическое число.
6. **FAIL readiness vs fail-open:** решение canon-check; по умолчанию — не блокировать прогон, но статус честный (R7).
7. **`make verify-feature` требует state=active** — feat-036 уже active с S70; не переводить в passing вручную.
8. **Закрытие сессии** — `make close-session` после зелёного `make check` и заполненного отчёта; `hw-06` не в диапазоне ревью.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ <verdict: compliant | violations | needs-decision> + <план/файл> | N/A — <причина>]
- REVIEW-GATE: [✅ <Ready to merge? вердикт> + <BASE7>..<HEAD7> | N/A — <причина>]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - [Task: что реально сделано, коммиты, число тестов, живые прогоны single/split]
- Отклонения от плана:
  - [что сделали не так, как в задаче, и почему]
- Перенесено в другие сессии:
  - [ID сессии — что перенесено и почему; беклог — BL-NN-файл]
