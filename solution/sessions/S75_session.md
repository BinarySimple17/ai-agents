# S75 — BL-067 волна 1 (1.4): второй PG, split-профиль, обе топологии в тестах

Этап: V6 (выпускная) — волна 1 BL-067 | Владелец: агент | Зависимости: S74 | Оценка: 2,5 | Статус: [ ] не начата
Фичи: feat-036 — BL-067 волна 0+1: антисцепки, карта DSN, две истории Alembic, реестр источников, split-стенд; их dependencies уже в passing
Роль по фиче: продолжает feat-036 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Исполнитель — ИИ-агент. Четвёртый шаг волны 1 (порядок 1.1 → 1.3 → 1.2 → **1.4**): стенд и
тесты получают **split**-топологию. `single` остаётся дефолтом и сохраняет имена/семантику
команд; split — новый compose-профиль и новые цели. С этой сессии `make check` с поднятой
инфрой обязан гонять **обе топологии**, иначе single маскирует ослабление (риск 3 плана §6).

**Сознательно НЕ делается:** cutover и смена дефолта на `split` (S86); capability-check (S76);
снимок/каталог волны 2; удаление томов (`down -v` запрещён).

### Правила для исполнителя

1. Ветка — `feat-036-split-topology` от `feature/db-separate` (после S74); merge — в `feature/db-separate` (в `milestone/mvp` — только после полного завершения разделения, D-049); `milestone/v5` и `hw-*` не трогать.
2. `make infra-up`, `infra-migrate`, `infra-gateway-up`, `infra-obs-up` — имена и семантика
   **single** не меняются. Split — только `infra-split-up` / `infra-split-migrate` /
   `infra-split-down` (+ профиль compose).
3. Второй PG — **vanilla** `postgres:17` (без pgvector), порт `127.0.0.1:5433`, наружу не
   публикуется; control-PG остаётся с pgvector. Тома не удаляются.
4. `DB_TOPOLOGY` (S72) — единственный переключатель; различия — карта DSN (`agent_ro` →
   business в split), кодовые пути общие.
   **Перенесённое исключение из S72 (canon-check R5):** `x-app-env` собирает DSN
   подстановкой `${ROLE}_PASSWORD` в `postgresql://…` — с S72 это единственное место
   подстановки, оставленное до этой сессии; при 1.4 каждый DSN топологии — явная
   переменная, подстановка паролей из compose уходит.
5. ARCH-GATE — до кода: canon-check по security §2.1/§5, ADR-005 §4, c4-l2/l3, ADR-013 §4a;
   ruling — override-файл compose vs отдельные сервисы, состав split-джобы CI.

## Предусловия

- [ ] S74 закрыта: `grep -c '^| S74 |.*✅' solution/sessions.md` → `1`
- [ ] `make check` зелёный; feat-036 в state=active; single-стенд работает (`make infra-up`, `make infra-migrate`)
- [ ] Свободен порт `5433`; Docker Desktop имеет ресурсы на второй PG (риск 6 плана §6)
- [ ] Сессия СТАРТУЕТ: статус «◐ в работе» + ARCH-GATE резолвлен ДО кода

## Задачи

### Task 1: Compose split-профиль и цели

Добавить сервис `business-postgres` (vanilla `postgres:17`, `container_name:
hw-text2sql-business-postgres`, `127.0.0.1:5433:5432`, volume, healthcheck) в профиль `split`
(или override-файл `docker-compose.split.yml` — решение canon-check). В split `agent_ro` и
бизнес-каналы указывают на business-PG; control-каналы (planner/trace/analytics/owner) — на
control-PG. Цели `infra-split-up` (base + профиль `split`, `--wait`), `infra-split-migrate`
(control-история на 5432, business — на 5433), `infra-split-down`; `infra-down` гасит и split-профиль.

**✅ Самопроверка:**

```bash
docker compose --profile split config -q                         # валидный compose
grep -n "business-postgres\|5433" docker-compose*.yml
make infra-split-up && make infra-split-migrate                  # обе истории на разных PG
docker ps --format '{{.Names}}' | grep business-postgres
```

---

### Task 2: Тесты обеих топологий

`src/tests/conftest.py`: проба **каждой** БД (5432 и 5433); фикстура топологии из `DB_TOPOLOGY`
(или env теста); split-тесты не скипаются молча — при выбранном split и отсутствии 5433 это
FAIL с понятной причиной. Интеграционный набор (схема, права/каталог, executor, capability —
S76) исполняется в single и split. Добавить `scripts/check-topologies.sh` + цель
`make check-topologies`: single (up/migrate/pytest) → split (up/migrate/pytest), тома не удаляются,
итог fail-closed; цель — критерий feat-036.

**✅ Самопроверка:**

```bash
make check-topologies                                             # exit 0, обе топологии
grep -n "check-topologies" Makefile
uv run pytest src/tests/integration/test_infra_schema.py src/tests/integration/test_execute_sql.py -q
```

---

### Task 3: CI, smoke и канон

CI `.github/workflows/ci.yml` (только `milestone/**`): второй PG-сервис и второй шаг миграций
(business на 5433), split-джоба/шаг — стоимость в минутах учесть (риск 12 плана §6).
`scripts/hw06-smoke.sh`: режим обеих топологий (single по умолчанию; `HW06_SMOKE_TOPOLOGIES=both`
или цикл — решение canon-check) — L3 остаётся вне CI. Канон: security §2.1/§5 (второй PG,
изоляция), c4-l2/l3 (business-postgres, сеть), ADR-005 §4 (DSN-карта), `docs/ARCHITECTURE.md`.
Отчёт, REVIEW-GATE, продолжение.

**✅ Самопроверка:**

```bash
grep -n "5433\|business" .github/workflows/ci.yml
bash -n scripts/hw06-smoke.sh scripts/check-topologies.sh
./init.sh                                                        # exit 0
make hw06-smoke                                                  # single зелёный (L3, реальный LLM)
```

## Критерии приёмки

- [ ] `make infra-split-up`/`infra-split-migrate` поднимают второй PG (5433) и применяют обе истории
- [ ] `single`-цели сохранили имена/семантику; дефолт `DB_TOPOLOGY=single` не изменён
- [ ] `make check-topologies` зелёный: оба набора интеграционных тестов, split не скипается молча
- [ ] CI содержит split-шаг только для `milestone/**`; минуты учтены
- [ ] `make hw06-smoke` работает в обеих топологиях (L3, вне CI)
- [ ] `infra-down` гасит split-профиль; тома не удаляются
- [ ] Канон (security/c4-l2/l3/ADR-005/ARCHITECTURE) синхронен; `hw-06/**` не изменён; `./init.sh` зелёный
- [ ] Фича передана: feat-036 остаётся `active` с allowlist, продолжение в `progress.md`

## Ловушки

1. **Порт/том на Windows:** второй PG на 5433 с отдельным volume; `container_name` уникален, иначе `docker compose` клонирует имена.
2. **Vanilla PG без pgvector:** business-история не должна тащить `EXTENSION vector`; control-история — только на control-PG.
3. **Демо-данные не дублируются:** бизнес-сид — в business-истории; control-сиды — в control; повторный `infra-split-migrate` — no-op.
4. **Молчаливый скип split-тестов** — зелёный `make check` без 5433 скрывает регрессию; выбранный split без БД = FAIL.
5. **`infra-down` без профиля split** оставит второй контейнер висеть — добавить профиль в down-цель.
6. **CI-минуты:** split — только `milestone/**` (D-035); не добавлять в рабочие ветки.
7. **Смена `agent_ro` на business** в split-конфиге: executor тогда видит только бизнес-таблицы; planner/trace/analytics остаются на control — не перепутать карту.
8. **`down -v` запрещён** — при отладке не удалять тома (D-048/план §2.2).

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ <verdict: compliant | violations | needs-decision> + <план/файл> | N/A — <причина>]
- REVIEW-GATE: [✅ <Ready to merge? вердикт> + <BASE7>..<HEAD7> | N/A — <причина>]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - [Task: что реально сделано, коммиты, число тестов, живой split-прогон]
- Отклонения от плана:
  - [что сделали не так, как в задаче, и почему]
- Перенесено в другие сессии:
  - [ID сессии — что перенесено и почему; беклог — BL-NN-файл]
