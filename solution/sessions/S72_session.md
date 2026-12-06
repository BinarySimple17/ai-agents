# S72 — BL-067 волна 1 (1.1): явная карта DSN в Settings и .env.example

Этап: V6 (выпускная) — волна 1 BL-067 | Владелец: агент | Зависимости: S71 | Оценка: 2 | Статус: [ ] не начата
Фичи: feat-036 — BL-067 волна 0+1: антисцепки, карта DSN, две истории Alembic, реестр источников, split-стенд; их dependencies уже в passing
Роль по фиче: продолжает feat-036 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Исполнитель — ИИ-агент. Первый шаг волны 1 (порядок 1.1 → 1.3 → 1.2 → 1.4, план §2.2):
топология становится **картой DSN в конфиге**, а не подстановкой логина/пароля в один
`POSTGRES_DSN`. После split тот же код читает ту же карту, где `agent_ro` указывает на
business-PG, а planner/trace/analytics — на control-PG; различий в кодовых путях нет.

**Сознательно НЕ делается:** второй PG и compose-профиль `split` (S75); две истории Alembic
и `stamp` (S73); реестр подключений (S74); capability-check (S76); смена дефолта топологии
(cutover — S86).

### Правила для исполнителя

1. Ветка — `feat-036-dsn-map` от `feature/db-separate` (после S71); merge — в `feature/db-separate` (в `milestone/mvp` — только после полного завершения разделения, D-049); `milestone/v5` и `hw-*` не трогать.
2. Каждый DSN — **явное поле** `Settings` (`SecretStr`), без сборки из другого DSN и без
   подстановки пароля. Валидация топологии — только проверки (`urlsplit` для сравнения
   host/db), не конструирование DSN.
3. Секреты — только `.env`; `.env.example` — плейсхолдеры, без реальных значений (S00 правило 4).
4. «single» — дефолт: все каналы указывают на один PG; `split` — `agent_ro` на business,
   control-каналы на control. Несовместимая комбинация — отказ конфигурации (fail-fast).
5. ARCH-GATE — до кода: canon-check по ADR-013 §4/§4a, ADR-005 §4, research §2 (DSN-карта);
   ruling — какие поля обязательны и что делать с производными (`auth_owner`).

## Предусловия

- [ ] S71 закрыта: `grep -c '^| S71 |.*✅' solution/sessions.md` → `1`
- [ ] `make check` зелёный; feat-036 в state=active
- [ ] `.env` содержит пароли ролей и рабочий `POSTGRES_DSN` (иначе интеграционные тесты не соберут DSN)
- [ ] Сессия СТАРТУЕТ: статус «◐ в работе» + ARCH-GATE резолвлен ДО кода

## Задачи

### Task 1: Явные DSN-поля и валидация топологии

В `config/settings.py`: `db_topology: Literal["single", "split"] = "single"` с комментарием
«дефолт до cutover, S86»; явные `agent_planner_dsn`, `agent_analytics_dsn` (сейчас — производные
свойства), `auth_owner_dsn` (решить canon-check: поле либо документированное исключение).
Удалить свойства-подстановки (`agent_planner_dsn`, `agent_analytics_dsn`, `auth_owner_dsn`);
`urlsplit` остаётся только в валидаторе. Валидатор модели: `single` — control/data-каналы
указывают на один host+db; `split` — `agent_ro` отличается от control-каналов; пустой
обязательный DSN — ошибка старта (не дефолт с секретом).

**✅ Самопроверка:**

```bash
grep -n "db_topology\|agent_planner_dsn\|agent_analytics_dsn" src/text_to_sql_agent/config/settings.py
grep -c "def agent_planner_dsn\|def agent_analytics_dsn" src/text_to_sql_agent/config/settings.py   # 0
uv run pytest src/tests/unit/test_settings.py -q        # валидатор топологии и секретов
```

---

### Task 2: `.env.example` и потребители

Обновить `.env.example`: полные DSN всех каналов (`AGENT_RO_DSN`, `AGENT_PLANNER_DSN`,
`AGENT_TRACE_DSN`, `AGENT_ANALYTICS_DSN`, `AUTH_OWNER_DSN` при решении Task 1), `DB_TOPOLOGY=single`.
Обновить интеграционные фикстуры, собиравшие DSN подстановкой роли
(`src/tests/integration/test_infra_schema.py`, `test_resolve_access.py`): читать явные
поля/`.env`. `compose`-переменные не менять (это S75) — кроме добавления DSN-переменных,
если контейнер читает их уже сейчас (минимально).

**✅ Самопроверка:**

```bash
grep -c "AGENT_PLANNER_DSN\|AGENT_ANALYTICS_DSN\|DB_TOPOLOGY" .env.example   # ≥ 3
grep -rn "urlsplit(self.postgres_dsn" src/text_to_sql_agent | wc -l          # 0 (кроме валидатора)
make infra-up && uv run pytest src/tests/integration/test_infra_schema.py src/tests/integration/test_resolve_access.py -q
./init.sh                                                                     # exit 0
```

---

### Task 3: Канон и передача

Синхронно: `docs/ARCHITECTURE.md`/c4-l2 — «карта DSN» (если канон упоминает подстановку),
комментарии Settings. Отчёт, REVIEW-GATE, продолжение в `progress.md`.

**✅ Самопроверка:**

```bash
./init.sh && bash scripts/clean-state-check.sh . feat-036
```

## Критерии приёмки

- [ ] Все DSN — явные поля конфига; свойств-подстановок нет; сборка DSN из другого DSN отсутствует
- [ ] `DB_TOPOLOGY=single|split` валидируется; несовместимая комбинация — fail-fast на старте
- [ ] `.env.example` содержит полную карту; реальные секреты не попали в git
- [ ] Тесты настроек пинят: явное значение используется как есть; пустое — отказ; split-инвариант
- [ ] Интеграционные фикстуры не собирают DSN подстановкой; существующий стенд работает (single)
- [ ] `hw-06/**` не изменён; `./init.sh` зелёный; отчёт и гейты заполнены
- [ ] Фича передана: feat-036 остаётся `active` с allowlist, продолжение в `progress.md`

## Ловушки

1. **`SecretStr` и repr:** DSN-строки не логировать; тест `test_secret_never_leaks_into_repr` должен остаться зелёным.
2. **Валидатор не должен «догадываться»:** в `single` допустим один и тот же DSN у разных ролей, но не разные хосты; в `split` — наоборот.
3. **`urlsplit` на DSN с спецсимволами пароля** — только чтение; пароль уже URL-экранирован в `.env`.
4. **Compose** в S72 не переключается: контейнеры получают переменные, но профиль `split` — S75; не ломать `make infra-up`.
5. **Интеграционные тесты без явных DSN** молча скипнутся — проверить, что они реально исполнены (не skipped).
6. **`auth_owner_dsn`** — решение canon-check; если оставить свойство, это документированное исключение с комментарием, а не забытая подстановка.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ <verdict: compliant | violations | needs-decision> + <план/файл> | N/A — <причина>]
- REVIEW-GATE: [✅ <Ready to merge? вердикт> + <BASE7>..<HEAD7> | N/A — <причина>]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - [Task: что реально сделано, коммиты, число тестов]
- Отклонения от плана:
  - [что сделали не так, как в задаче, и почему]
- Перенесено в другие сессии:
  - [ID сессии — что перенесено и почему; беклог — BL-NN-файл]
