# S35 — Рубеж 5 в БД: RLS по списку таблиц и автосинк графа

Этап: Веха V4 (ДЗ-05) · долг аудита, окно 14–20.12.2026 | Владелец: агент | Зависимости: S31 | Оценка: 1 | Статус: ✅ 2026-12-02
Фичи: — (сессия без фичи, states не меняются; затронут behavior feat-002 и feat-013 — их verification-команды прогоняются, результат в отчёт, прецедент S24)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент; куратор: пользователь. Предмет — аудит 2026-11-23, E2 и E3b:

- **E2.** «Пять рубежей» (ADR-005): рубежи 2–4 лежат в одном валидаторе; независимый рубеж 5 (БД)
  проверяет только read-only и непустой `app.user_id` — миграция 0004 ставит политику
  `USING (current_setting('app.user_id', true) IS NOT NULL)` на `employees` и `bonuses`. Обход
  валидатора означает чтение чужих таблиц. Рекомендация аудита №2: RLS на всех бизнес-таблицах по
  списку разрешённых таблиц, который выставляет исполнитель, — тогда при обходе валидатора чужие
  таблицы вернут 0 строк (колонки остаются за валидатором).
- **E3b.** Синк графа только ручной (`make sync-graph`, `apps/sync_graph.py`); ADR-006 §4.3 говорит
  «счётчик будит синк», в коде никто не будит — прогон может идти по устаревшему снимку рёбер.

Обе правки добавляющие: FSM продолжает работать, граница только сужается.

**Тул-контур удалён (S39, 2026-11-27 — BL-048, D-041): контур исполнения один — FSM.**
Пометка прежней редакции «проводка scope в `RunSqlTool` (Task 3) — условие работы» снята
(S40 гигиена, п.1(б) плана ветки `inter/hw05-hw06`): предмета больше нет, Task 3 остаётся
только для FSM-wiring (execute_sql_node + проба COUNT). Отдельное ARCH-GATE-подтверждение
из прежней редакции не требуется — правки сугубо добавляющие для единственного контура.

Границы скоупа: БЕЗ policy-движка рубежа 5 (резерв ADR-005, `AccessPolicy`), БЕЗ колоночного PII в
БД (за валидатором), БЕЗ автоматического синка по расписанию (только сверка на старте прогона),
БЕЗ правки применённой миграции 0004 (только новый файл — D-028).

**Рамка onboarding-kit + capability-check** (внесено S47 2026-12-02 — §10.1
`solution/research/db-separation.md`, R7; ADR-013 §4.4/Compliance; рамку, не сроки — окно
сессии не меняется): к скоупу добавляются два артефакта переносимого рубежа 5. До их
появления внешние БД не подключаются (ADR-013 §5 Compliance).

1. **DDL стенда — re-homing-совместимо** (R8): миграция 0011 пишется так, чтобы при split
   политики RLS переезжали в бизнес-историю Alembic (BL-067 волна 1) без обнуления — не
   «снести и создать».
2. **Спецификация onboarding-kit чужой БД + capability-check с честным статусом** (R7(а),
   R7(в)): контракт подключения внешнего источника — роль `agent_ro` источника: read-only,
   timeout, `GRANT SELECT` по allowlist; проба заявленных свойств на старте (read-only/
   timeout/RLS на заявленных таблицах) отдаёт честный статус, не маскирует отказ. Код-проба
   — волна 1 п. 1.5 отчёта; здесь — рамка/спецификация, не реализация волны.

### Правила для исполнителя

1. Ветка `harness/rls-scope-graph-sync` от `inter/hw05-hw06`; merge — в `inter/hw05-hw06` (трек пред ДЗ-06; `milestone/v4` — неприкосновенная точка сдачи ДЗ-05; поправка S41/п.1(в), D-042 — было «от `milestone/v4`, merge — в `milestone/v4` (D-031)»).
2. **Миграция — новый файл 0011.** `ENABLE ROW LEVEL SECURITY` на 7 бизнес-таблицах; одна политика
   на таблицу: `FOR SELECT TO agent_ro USING ('<таблица>' = ANY(string_to_array(current_setting('app.allowed_tables', true), ',')))`.
   Политика 0004 снимается и заменяется: PERMISSIVE-политики складываются через ИЛИ, вторая
   политика рядом с 0004 расширила бы, а не сузила доступ. Условие «user_id выставлен» сохраняется
   внутри новой политики. `ENABLE` без `FORCE` — прецедент 0004 (владелец-мигратор не режется).
3. **Список таблиц — `RunContext.scope`** (зарезервирован с S13: «scope — карта прав»).
   Заполняет код узла из проверенных прав: `scope={"tables": sorted(permissions)}`.
   Исполнитель выставляет `app.allowed_tables` тем же bind-механизмом, что `app.user_id`.
   Scope отсутствует или пуст — RLS даёт 0 строк (fail-closed), не «всё».
   Вопрос ARCH-GATE: список = все разрешённые таблицы пользователя или только таблицы
   проверенного SQL. Рекомендация v1 — права: граница RLS совпадает с границей прав и не зависит
   от формата вердикта валидатора.
4. **Проба COUNT** (`execute_sql_node._run_probe`) идёт тем же каналом и тем же `ctx` — тоже под RLS.
5. **Автосинк графа:** порт `SchemaGraphStore.ensure_synced()` — сверяет ревизию реестра
   (`settings_version('relationships')`, чтение под `agent_planner`) с ревизией снимка; расходятся —
   синк. Вызов на старте прогона (точку входа определить на ARCH-GATE: обёртка в `composition`
   до `answer_question.run`, чтобы слой приложения не знал о графовой памяти). Синк упал — прогон
   не начинается по устаревшему снимку молча: честный отказ (S00-8). Ручной `make sync-graph` остаётся.
6. Документы в том же коммите: `er-data-model.md` (строка RLS), `security.md` §2.1, ADR-005 §4
  (рубеж 5), ADR-006 §4.3 (кто будит синк), S00 контракт 4, `docs/quality-document.md`.

## Предусловия

- [ ] S31 закрыта: валидатор и права — единый рубеж FSM-контура (`grep -n "| S31 |" solution/sessions.md` → ✅)
- [ ] `make check` зелёный (baseline репозитория)
- [ ] feat-002, feat-005, feat-007, feat-011, feat-013 в state=passing (сверка `feature_list.json`)
- [ ] Инфра поднята: `make infra-up`; миграции применены: `make infra-migrate`
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: Миграция 0011 — RLS по списку таблиц

Новый файл `src/migrations/versions/<дата>_0011_rls_allowed_tables.py`; `downgrade` возвращает
политику 0004. Тесты `src/tests/integration/test_infra_schema.py`: все 7 бизнес-таблиц под RLS,
ровно одна политика `agent_ro` на таблицу, политики `agent_ro_requires_user_id` больше нет.

**✅ Самопроверка:**

```bash
make infra-migrate && make infra-migrate                       # идемпотентно
uv run pytest src/tests/integration/test_infra_schema.py -q    # новые проверки + прежние 13
```

Чистая комната (в отчёт): свежая БД → `alembic upgrade head` → те же проверки зелёные. Команды с
удалением томов — только по согласованию с куратором.

### Task 2: Исполнитель и `RunContext.scope`

`postgres_executor.py`: `set_config('app.allowed_tables', …, true)` из `ctx.scope`; пустой или
отсутствующий scope — пустая строка (0 строк, fail-closed). **Формат сериализации пинится
здесь же** (canon-check note): `",".join(sorted(name.strip() for name in tables if name.strip()))`
— без пробелов; `'customers, orders'` дал бы `' orders'` ≠ `'orders'` → тихие 0 строк.
Unit-тесты `test_postgres_executor.py` (значение подстановки, в т.ч. с пробелами/пустыми),
integration `test_execute_sql.py`: без scope — 0 строк; scope `{'orders'}` — `orders` читается,
`customers` — 0 строк; `employees` без прав — 0 строк.

> **План-снимок, superseded C1 (ревью):** `set_config` заменён на utility-`SET LOCAL`
> с `psycopg.sql.Literal` + отзыв `set_config` у PUBLIC/`agent_ro` (миграция 0012) —
> иначе GUC рубежа переписывался сырым SQL. Детали — fix-волна в отчёте.

**Обязательная регрессия** (падает на до-фиксовом коде): сырой SQL `SELECT * FROM bonuses` под
`agent_ro` с выставленным `app.user_id`, но без прав — до фикса строки возвращались, после — 0 строк.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_postgres_executor.py src/tests/unit/test_domain_entities.py src/tests/integration/test_execute_sql.py -q
```

### Task 3: Проводка scope (FSM)

`execute_sql_node.py` (scope из `state.permissions`), проба COUNT (`_run_probe`) — тот же `ctx`.
Контур исполнения один — FSM (тул-контур удалён, S39/D-041; прежняя редакция задачи с
`RunSqlTool`/`test_run_sql_tool.py` снята S40 — файлы не существуют).
Тесты wiring: `test_execute_sql_node.py`, `test_container_wiring.py`.

**✅ Самопроверка:** `uv run pytest src/tests/unit/test_execute_sql_node.py src/tests/unit/test_container_wiring.py -q`.

### Task 4: Автосинк графа

Порт + адаптер `Neo4jGraphStore.ensure_synced()` + вызов на старте прогона. Integration
`src/tests/integration/test_join_graph.py`: ревизия реестра выросла (правка `agent_relationships` в
тесте) → следующий прогон синкает сам, `graph_version` вырос; ревизии равны — синка нет (шпион на
число записей). Синк недоступен → честный отказ, не устаревший снимок.

**✅ Самопроверка:**

```bash
make infra-up && uv run pytest src/tests/integration/test_join_graph.py src/tests/integration/test_plan_joins_db.py -q
```

### Task 5: Документы (тот же коммит, что и код)

`er-data-model.md` → следующая версия (RLS-строка), `security.md` §2.1 (в т.ч. факт
«agent_planner на 7 бизнес-таблицах → 0 строк: default-deny RLS, не поломка»), ADR-005 §4,
ADR-006 §4.3 (`ensure_synced` — кто будит синк), ADR-013 §4.4/§5 (находка canon-check:
рамка рубежа 5 синхронизируется с решением ADR), S00 контракт 4 (порт: +`ensure_synced`),
`ARCHITECTURE.md`, `docs/quality-document.md`, docstring `RunContext.scope` (`entities.py`:
формат `{"tables": [...]}`, ключ RLS `app.allowed_tables`), `behavior` feat-002/013 в
`feature_list.json`.

**✅ Самопроверка:** `git grep -n "allowed_tables" -- docs solution/sessions/S00_session.md | wc -l` > 0 — политика описана в каноне.

### Task 7: Спецификация onboarding-kit + capability-check (рамка §10.1, R7)

Новый `docs/onboarding-kit.md` — контракт подключения внешней БД (рубеж 5 переносимого
контура): роль `agent_ro` источника (read-only, timeout, `GRANT SELECT` по allowlist);
capability-check на старте с **честным статусом** четырёх заявленных свойств
(read-only / timeout / RLS на заявленных таблицах / allowlist-гранты) — отказ не
маскируется, это статус, а не «всё ок». DDL стенда re-homing-совместим (R8): миграция
0011 — отдельный файл, политики переезжают в бизнес-историю при split без обнуления.
Код-проба и реализация волны — BL-067 волна 1 (после заморозки ДЗ-06), здесь — рамка.

**✅ Самопроверка:** `test -s docs/onboarding-kit.md` и `git grep -c "capability" docs/onboarding-kit.md` > 0.

### Task 6: Слой 3 — живые прогоны

Happy-path hw-05 («Сколько заказов у клиентов из РФ?», u_logist) — ответ не изменился.
Отрицательная сцена: прямое подключение под `agent_ro` с `app.user_id`, но без `app.allowed_tables` →
0 строк по бизнес-таблицам.

**✅ Самопроверка:**

```bash
uv run --env-file .env python -m apps.cli "Сколько заказов у клиентов из РФ?" --fsm --token dev-logist-token 2>/dev/null | grep -c "100 заказов"   # 1
```

## Критерии приёмки

- [x] Обход валидатора (сырой SQL под `agent_ro` с чужой таблицей) возвращает 0 строк — integration-тест, падающий на до-фиксовом коде
- [x] Без scope — 0 строк на всех бизнес-таблицах; со scope — только разрешённые
- [x] FSM без регрессий (контур исполнения один — тул-контур удалён, S39/D-041): verification feat-002/005/011/013 прогнаны; happy-path hw-05 даёт прежний ответ
- [x] Синк графа происходит сам при устаревшем снимке; при равных ревизиях вызова нет; недоступный синк — честный отказ
- [x] Миграция — новый файл, идемпотентна, чистая комната зелёная; er/security/ADR-005/ADR-006/ADR-013/S00 синхронны
- [x] `agent_planner` на 7 бизнес-таблицах → 0 строк (default-deny RLS, явный ассерт), `columns_catalog` жив
- [x] `docs/onboarding-kit.md` — контракт роли источника + capability-check с честным статусом (рамка §10.1/R7)
- [x] `make check` EXIT=0, CI зелёный (S30); вердикт ARCH-GATE записан до кода

## Ловушки

1. **PERMISSIVE-политики складываются через ИЛИ:** вторая политика рядом с 0004 открыла бы
   доступ шире прежнего. Одна политика на таблицу.
2. **Кого ещё режет RLS:** политика `TO agent_ro`; сервисный DSN (владелец) не режется
   (`ENABLE` без `FORCE`). **`agent_planner` SELECT-грант на 7 бизнес-таблиц уже имеет
   с 0002 (`20261118_0002_roles_hardening.py:75-79`)** — не «если появится»: после 0011
   (ENABLE + политика только `TO agent_ro`) default-deny даст планёру 0 строк на всех
   7 бизнес-таблицах **сразу**. Функциональной поломки нет (планировщик читает реестр,
   права-таблицы и `information_schema`; RLS на `information_schema.columns`/`has_table_privilege`
   не влияет — `columns_catalog` S33 жив), но это надо **покрыть тестом явно**
   (test_infra_schema: планёр на бизнес-таблице → 0 строк; columns_catalog непуст) и
   зафиксировать в `security.md` §2.1.
3. **Миграции и сид идут под владельцем** — RLS их не режет (`ENABLE` без `FORCE`); случайно
   поставленный `FORCE` сломает `test_infra_schema` и демо-данные.
4. **Синк на старте — обращение к Neo4j при каждом прогоне:** сверка ревизий — один дешёвый запрос;
   полная загрузка — только при расхождении.
5. **DSN — `127.0.0.1`, не `localhost`** (Windows/IPv6-ловушка S02).

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ compliant — canon-check архитектора 2026-12-02 до кода: (а) порт `ensure_synced` — каноничное место стыка S00 контракт 4, сверка ревизий ВНУТРИ адаптера, composition только делегирует (узел FSM не добавлен — контракт 1 «15 узлов» не тронут); (б) миграция 0011 — предписанный D-028 механизм, снятие 0004 + новая политика с downgrade легально (PERMISSIVE-политики складываются через OR); (в) scope = права (не таблицы SQL) — ADR-005 §4 «RLS поверх scope», подтверждено v1; (г) нарушений слоёв/схемы/ER нет. Findings закрыты ДО кода: warning 1 (ловушка 2 — грант agent_planner с 0002 уже есть; 0 строк после 0011 — default-deny, не поломка) → формулировка исправлена + явные ассерты в test_infra_schema и security §2.1; warning 2 (рамка onboarding-kit без задачи) → добавлены Task 7 + критерий приёмки + синк ADR-013 §4.4/§5 в Task 5; note (сериализация scope с пробелами → тихие 0 строк) → формат `",".join(strip)` запинен в Task 2, docstring `RunContext.scope` — в Task 5.
- REVIEW-GATE: ✅ Ready to merge: Yes — ревью-1 «No» (1C/2I/6M, 7468215..80dced2) → fix-волна 4f321a5 → re-review «Yes» 0C/0I/0M (80dced2..4f321a5; полный рубеж 7468215..4f321a5). Minor re-review (опциональный `has_function_privilege('agent_ro', set_config)=false` ассерт) — не добавлен: поведенческая bite-регрессия `test_forged_guc_via_set_config_denied` уже ловит; канон-документы и код синхронны.

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1** — миграция `src/migrations/versions/20261202_0011_rls_allowed_tables.py`:
    все 7 бизнес-таблиц `ENABLE RLS` (без FORCE), одна политика на таблицу
    `agent_ro_allowed_tables` (`app.user_id IS NOT NULL AND '<table>' = ANY(
    string_to_array(current_setting('app.allowed_tables', true), ','))`), политика
    0004 снята; `downgrade` возвращает 0004. `make infra-migrate` дважды — no-op.
    Чистая комната (temp-БД → `alembic upgrade head`): head=`s35_0011_rls_allowed_tables`,
    RLS 7/7, ровно одна политика, демо-данные 400 заказов — PASS (БД удалена).
  - **Task 2** — `PostgresExecutor` выставляет `app.allowed_tables` из `ctx.scope`
    (`_allowed_tables_value`: имена через запятую без пробелов, `sorted`+`strip`;
    пустой/битый scope → `""`). Unit — 6 кейсов сериализации; integration —
    без scope 0 строк по всем таблицам, scope `{orders}` — только orders,
    **регрессия «сырой `SELECT * FROM bonuses` без прав → 0 строк»**, контроль
    «с bonuses → 7 строк». Bite подтверждён независимо: temp-БД на ревизии
    0010 → probe под `agent_ro` (user_id, без scope) = **7 строк**, после
    upgrade head = **0 строк** (7 → 0).
  - **Task 3** — `make_execute_sql_node` кладёт проверенные права в
    `ctx.scope={"tables": sorted(permissions)}` (не таблицы SQL); проба COUNT —
    тот же `ctx` (ассерт в unit); нет карты прав → пустой скоуп (fail-closed).
    `RunContext.scope` docstring — формат/ключ `app.allowed_tables`.
  - **Task 4** — порт `SchemaGraphStore.ensure_synced() -> SyncReport | None`;
    `Neo4jGraphStore._read_registry_version` + `ensure_synced` (ревизии равны —
    `None`; расходятся — `sync()`); composition-обёртка `GraphSyncRunner`
    (composition) до `answer_question.run`, событие `graph.sync`
    (synced|fresh|unavailable), сбой → fail-исход `graph_sync_unavailable`
    (S00-8), `resume` не сверяет. Integration: no-op при равных ревизиях, синк
    при росте (вес demo-ребра, восстановление в finally); unit обёртки — 4.
  - **Task 5** — docs в коммите: ADR-005 v1.6 (§4), ADR-006 v1.11 (§4.3),
    ADR-013 §4.4/§5, security v2.4 §2.1 (в т.ч. planner default-deny, columns_catalog
    жив), er-data-model v1.12 (RLS-строка), S00 контракт 4 (+`ensure_synced`,
    ctx.scope) + строка «Правки», ARCHITECTURE (+`ensure_synced`), quality-document
    (db/join_graph/retry_cycle), `feature_list.json` behavior feat-002/013.
  - **Task 6** — layer 3: happy-path hw-05 — маршрут FSM до `done`, ответ прежний
    «У клиентов из РФ оформлено 100 заказов»; live-отрицательная сцена под
    `agent_ro`: `user_id` без `allowed_tables` → 0 строк, `scope=employees` → 12,
    `bonuses` вне scope → 0.
  - **Task 7** — `docs/onboarding-kit.md`: контракт роли `agent_ro` источника
    (read-only, timeout, `GRANT SELECT` по allowlist) + capability-check с
    честными статусами PASS/FAIL/UNKNOWN; DDL re-homing (R8); код-проба — волна 1.
  - Верификация: `make check` EXIT=0 — **987 passed** (было 968: +19 тестов),
    import-linter 10/10, self-tests ritual scripts 29/0; verification-команды
    feat-002/005/007/011/013 — EXIT=0 каждый (17/16/14/148/22 passed).
    Коммит волны — `80dced2`.
  - **Fix-волна-1 по ревью-1** (`7468215..80dced2`, вердикт «No», 1C/2I/6M):
    - **C1 (Critical)** — GUC рубежа был forgeable: custom GUC пишется любой ролью,
      `set_config` доступен PUBLIC, и CTE-инструкция переписывала
      `app.allowed_tables` (воспроизведено: 12 строк `employees` при scope
      `{orders}`). Фикс: миграция 0012 — `REVOKE EXECUTE ON FUNCTION
      pg_catalog.set_config(text,text,boolean) FROM PUBLIC, agent_ro`; исполнитель
      выставляет GUC через utility-`SET LOCAL ... = psycopg.sql.Literal` (нельзя
      вложить в SELECT, multi-command режет `prepare=True`). Bite-регрессия
      `test_forged_guc_via_set_config_denied`: до фикса 12 строк, после —
      `permission_denied`; на стенде после 0012 форжа отклонена, обычный запрос
      работает. Чистая комната на новом head (`s35_0012_revoke_set_config`) — PASS;
      bite 7→0 — PASS (probe переведён на `SET LOCAL`); downgrade 0012+0011 →
      состояние 0004 (политики `agent_ro_requires_user_id`, RLS только на
      employees/bonuses, EXECUTE set_config возвращён) → upgrade head — PASS.
    - **I1** — событие `graph.sync` внесено в реестр `docs/observability.md` v1.8
      (payload: user_id/trace_id/action[, detail]).
    - **I2** — прозаическая часть ADR-005 §4 (и вариант D) синхронизирована:
      `app.allowed_tables` + отзыв `set_config`; утверждение «агент не ослабит
      рубеж» теперь истинно.
    - Minor: M1 — no-scope тест перебирает все 7 таблиц; M2 — шпион на `sync`
      в no-op тесте `ensure_synced`; M3 — `_counter_value` (DRY счётчика);
      M4 — имя с запятой отбрасывается (fail-closed); M5 — корреляция
      user_id/trace_id в `graph.sync`; M6 — `Mapping` вместо `dict` для
      state.permissions в узле.
  - Верификация после fix-волны: `make check` EXIT=0 — **990 passed** (987 + 3),
    import-linter 10/10, self-tests 29/0; чистая комната на head 0012 — PASS;
    bite E2 7→0 — PASS.
- Отклонения от плана:
  - Окно сессии — 14–20.12.2026, старт по команде владельца 2026-12-02 (раньше
    окна; рамка §10.1 S47 «окно не менялось» — старт не сдвигает план-график).
  - Task 7 добавлен на ARCH-GATE (canon-check warning 2: рамка onboarding-kit была
    в скоупе без задачи-артефакта) — спецификация, не реализация волны.
  - `_allowed_tables_value` вынесен в чистую функцию исполнителя (unit без БД) —
    плановая «проверка значения подстановки» без интеграционной БД.
- Перенесено в другие сессии:
  - Код-проба capability-check и подключение внешних БД — BL-067 волна 1 (R6:
    после заморозки ДЗ-06); здесь — только спецификация (Task 7).
