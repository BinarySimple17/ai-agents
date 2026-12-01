# S45 — Read-only в транзакции исполнителя + живой drift-тест (§10.1 п.1)

Этап: inter/hw05-hw06 (хвост research S44 → «сейчас»-список) | Владелец: агент | Зависимости: S44 | Оценка: S | Статус: ✅ 2026-12-02
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

Исполнитель продолжает по команде владельца «давай пункты "сейчас" из 10.1» (2026-12-01, после
мержа replan-edge → inter 66797e5). Пункт 1 списка «сейчас» — `solution/research/db-separation.md`
§10.1 строка 1: `SET LOCAL transaction_read_only = on` в `_execute_sql` + живой интеграционный тест.
Дыра сегодня: опора только на role default (`postgres_executor.py:142-144` — `statement_timeout`
и `set_config` без read-only; `mig/0002`:65-66) — смена DSN/роли или дрейф default снимает
единственный замок. Docker-инфра поднята на старте (`docker info` → 29.9.3).

Границы скоупа: capability-check НЕ делаем (парен с onboarding-kit → S35, R7); роль-дефолт
в миграции не трогаем (D-028); миграций нет вовсе; канон не правится (правка выравнивает код
с уже действующим security §2.1 / ADR-005 §4). Docs-пункты «сейчас» (ADR «Принято», фикс
security §2.1) — отдельная docs-сессия S46, не здесь.

### Правила для исполнителя

1. Drift-сценарий теста — через admin-канал `POSTGRES_DSN` (прецедент test_infra_schema /
   test_resolve_access: правки настроек — admin-канал), НЕ ALTER ROLE от имени agent_ro.
2. `ALTER ROLE … SET` не работает в транзакции — autocommit-соединение; восстановление
   `default_transaction_read_only = on` — в `finally` (тест не имеет права оставить роль
   дрейфованной, канонное значение — миграция 0002:65).
3. Проба блокировки — `SELECT current_setting('transaction_read_only')` через executor
   (ожидание `on` под drift): прямой INSERT через executor невозможен по конструкции —
   обёртка `SELECT * FROM (…) AS q` отвергает DML синтаксически, ложных «красных» не нужно.
4. Не трогать `pg_permission_store.py`, порты, composition — только `postgres_executor.py`
   (строка после `:142` + docstring `:13-17`) и `test_execute_sql.py`.

## Предусловия

- [x] S44 закрыта: `git log --oneline -1` → ea3f083 (после мержа в inter — 66797e5)
- [x] `make check` зелёный (baseline): EXIT=0 на ea3f083 — 878 passed/87 skipped без Docker
- [x] Docker-инфра доступна: `docker info` → 29.9.3; `make infra-up` для БД-тестов
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода

## Задачи

### Task 1: живой drift-тест — красный на до-фиксовом коде (TDD)

`src/tests/integration/test_execute_sql.py`: новый тест
`test_role_default_drift_keeps_read_only_lock` — admin-канал снимает
`ALTER ROLE agent_ro SET default_transaction_read_only = off` (autocommit, `finally`
восстанавливает `on`), затем executor выполняет
`SELECT current_setting('transaction_read_only') AS ro` → строка `{"ro": "on"}`.
На до-фиксовом коде под drift вернётся `off` — тест красный (живое доказательство дыры
и второй замок после фикса).

**✅ Самопроверка:**

```bash
make infra-up && uv run pytest src/tests/integration/test_execute_sql.py::test_role_default_drift_keeps_read_only_lock -q
# до фикса: FAILED (ro == 'off' != 'on') — живое доказательство дыры §10.1
```

---

### Task 2: фикс исполнителя — второй замок

`postgres_executor.py`: строка после `:142` — `SET LOCAL transaction_read_only = on`
(в той же транзакции, где `statement_timeout` и `set_config`); docstring `:13-17` —
дополнить пункт про read-only: роль-дефолт — единственный замок → дрейф/смена роли его
снимает; транзакционный `SET LOCAL` — независимый второй замок (§10.1, R7(б)).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/integration/test_execute_sql.py -q   # все зелёные, drift-тест зелёный
```

---

### Task 3: полный прогон с инфрой

**✅ Самопроверка:**

```bash
make check   # EXIT=0; с Docker: 966 passed (965 + drift-тест), скипов БД-тестов нет
```

---

### Task 4: ревью-контур и закрытие

Коммит код+тест атомарно; диспетчеризация `code-reviewer` по диапазону (BASE = 66797e5);
критические находки — фикс до закрытия; `make close-session S=S45 MSG=…`.

**✅ Самопроверка:**

```bash
make close-session S=S45 MSG=.harness/tmp/S45-close-msg.tmp   # EXIT=0, дерево чистое
```

## Критерии приёмки

- [x] Drift-тест живой: красный на до-фиксовом коде (`'off' != 'on'`, обе формы теста), зелёный после
- [x] `postgres_executor.py` ставит `SET LOCAL transaction_read_only = on` в каждой транзакции запроса
- [x] `make check` EXIT=0 с поднятой инфрой (966 passed), drift-тест в наборе
- [x] Фичи не затронуты: сессия без фичи, states не меняются

## Ловушки

1. `ALTER ROLE … SET` внутри транзакции → `invalid in transaction block` — только autocommit.
2. Тест обязан восстановить роль-дефолт в `finally`, иначе все последующие БД-тесты и живой
   агент теряют read-only замок (канонное значение — mig/0002:65).
3. Прямой INSERT через executor не годится как проба: обёртка-подзапрос отвергает DML
   синтаксически (это давний защита S13 Critical-1), — фиксировался бы ложный «красный».
4. Сессия без фичи: `make verify-feature` не вызывается; clean-check — по allowlist закрытия.
5. Гейты субагентов — механическая проверка, двухфазная (D-023/D-027): start-фаза кусает
   только стартованную (◐) сессию — ARCH-GATE до кода; недостающие строки дозаполняет сама.
   Не удалять раздел и не переименовывать маркеры.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: N/A — границы модулей/зависимости/схема/ER не затрагиваются: одна строка
  `SET LOCAL` внутри существующего адаптера SQLExecutor + docstring + интеграционный тест;
  правка выравнивает код с уже принятым каноном (security §2.1, ADR-005 §4, рубеж 3/5),
  нового дизайн-решения нет (решение зафиксировано владельцем в §10.1 db-separation.md)
- REVIEW-GATE: ✅ Ready to merge? Yes — 66797e5..0c7f97d (ре-ревью-3 0C/0I/1M; цепочка: ревью-1 «With fixes» 0C/2I/6M → fix-волна-1 51c4b75 → ре-ревью-2 «With fixes» 0C/1I/1M → fix-волна-2 0c7f97d; Minor close-time — отклонение в журнале, внесено этим отчётом)

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Task 1-2 (5f0552b): `SET LOCAL transaction_read_only = on` в `_execute_sql` (после
    `statement_timeout`, до `set_config app.*`) + docstring; живой drift-тест — красный
    на до-фиксовом коде (`'off' != 'on'`), роль после прогона в каноне (проверено по
    `pg_roles.rolconfig`). Task 3: `make check` EXIT=0, 966 passed (965 + drift-тест),
    БД-скипов нет (инфра поднята). Ревью-контур: ревью-1 «With fixes» 0C/2I/6M →
    fix-волна-1 51c4b75 (drift переписан на сессионный `options` — Imp 1+2, Minor 4
    растворён) → ре-ревью-2 «With fixes» 0C/1I/1M (Minor 3/5 из волны-1 не вошли в дифф)
    → fix-волна-2 0c7f97d (docstring + предусловие drifted-сессии) → ре-ревью-3
    «Ready to merge? Yes» 0C/0I/1M. Красный перепроверен и на новой форме теста.
- Отклонения от плана:
  - Drift-имитация сменила метод по ревью-1 (Imp 2): `ALTER ROLE` admin-каналом →
    сессионный `options="-c default_transaction_read_only=off"` на DSN исполнителя —
    без глобальной мутации кластера и без риска незакрытого дрейфа; осознанная замена,
    эквивалентность условия подтверждена ревьюером живыми пробами.
  - Правки docstring (Minor 3/5), заявленные в сообщении fix-волны-1 51c4b75, в коммит
    не вошли: при проверке красного `git checkout 66797e5 -- postgres_executor.py`
    перезаписал незакоммиченные правки рабочей копии; сообщение 51c4b75 в этой части
    неверно. Обнаружено ре-ревью-2 независимой сверкой диффа; внесены fix-волной-2
    0c7f97d, root cause — в сообщении коммита и здесь.
- Перенесено в другие сессии:
  - S46 (docs, старт по команде владельца): Minor 6 — канон-дом второго замка: security.md
    v2.3 (грант планёра на 7 бизнес-таблиц mig/0002:76-79 — дрейф §8.1 п.9 + строка
    второго замка, правило «docs в одном коммите с кодом»); вместе с пунктом 2-3 §10.1
    (ADR-012 «Принято» + строка отсрочки + BL-067).
  - S35 (уже в плане R7(в)): capability-check при старте/периодически — парен с
    onboarding-kit; в этой сессии сознательно не делался.
