# S71 — BL-067 волна 0 (0.2 + 0.3): ds_id/scope каталога, отдельный порт columns_catalog

Этап: V6 (выпускная) — волна 0 BL-067 | Владелец: агент | Зависимости: S70 | Оценка: 2 | Статус: ✅ 2026-12-06
Фичи: feat-036 — BL-067 волна 0+1: антисцепки, карта DSN, две истории Alembic, реестр источников, split-стенд; их dependencies уже в passing
Роль по фиче: продолжает feat-036 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Исполнитель — ИИ-агент. Сессия закрывает остаток волны 0 (план §4, research §9 п. 0.2–0.3).
Антисцепка: каталог перестаёт быть «неявно public и единственный»; интроспекция колонок
выходит из порта прав в собственный порт — волна 2 (`SourceCatalog`, снимок) заменит
адаптер, не контракт потребителей.

**Сознательно НЕ делается:** multi-source/routing по `ds_id` (R9: один data plane);
кэш каталога; снимок схемы/ingest (волна 2); явная карта DSN (S72); две истории Alembic (S73).

### Правила для исполнителя

1. Ветка — `feat-036-catalog-ports` от `feature/db-separate` (после S70); merge — в `feature/db-separate` (в `milestone/mvp` — только после полного завершения разделения, D-049); `milestone/v5` и `hw-*` не трогать.
2. `ds_id` — параметр с дефолтом единственного источника (`'pg'`, как сид `mig/0003:149-153`);
   значения — константа с комментарием, не литерал в SQL/тестах. R9: routing не вводится.
3. `PermissionStore` остаётся портом **прав**; `columns_catalog` уходит в новый порт
   (`application/ports/`), адаптер — infrastructure (тот же planner-DSN), фейк — `ut/fakes.py`.
4. Сигнатуры потребителей (`diagnose_error_service`, `validate_sql_node`, composition) меняются
   вместе с портом; `svc/validate_sql_service.py` не трогается (его входы — из S32).
5. ARCH-GATE — до кода: canon-check по ADR-005 §4 (граница «права ≠ интроспекция»), ADR-011 (шов
   `ds_id`), плану 0.2/0.3; ruling о имени/сигнатуре порта — до первого коммита.

## Предусловия

- [x] S70 закрыта: `grep -c '^| S70 |.*✅' solution/sessions.md` → `1`
- [ ] `make check` зелёный; `make infra-up` поднят для интеграционных тестов
- [x] feat-036 в state=active (активация — в S70, не перескакивать состояния)
- [x] Scope схемы из S70 уже проведён (домен принимает allowlist аргументом)
- [ ] Сессия СТАРТУЕТ: статус «◐ в работе» + ARCH-GATE резолвлен ДО кода

## Задачи

### Task 1: 0.2 — `ds_id`/scope в сигнатуре каталога

`PermissionStore.data_catalog(ds_id: str = DEFAULT_DS_ID)` — SQL `WHERE ds_id = %s` (параметр,
не f-string); `DEFAULT_DS_ID = "pg"` — именованная константа модуля порта с комментарием
«единственный data plane до волны 2 (R9)». Провести `ds_id` через узел `validate_sql`
(фабрика получает источник из composition; `QueryRequest` не расширяется — R9). Поведение на
стенде не меняется: сид `agent_data_sources` — все 7 таблиц `ds_id='pg'`.

**✅ Самопроверка:**

```bash
grep -n "DEFAULT_DS_ID\|def data_catalog" src/text_to_sql_agent/application/ports/permission_store.py
grep -n "ds_id" src/text_to_sql_agent/infrastructure/persistence/pg_permission_store.py
uv run pytest src/tests/unit/test_validate_sql.py src/tests/unit/test_validate_sql_node.py src/tests/unit/test_pg_permission_store.py -q
make infra-up && uv run pytest src/tests/integration/test_resolve_access.py -q   # каталог 7 таблиц + строка чужого ds_id вне каталога
```

---

### Task 2: 0.3 — отдельный порт `columns_catalog`

Новый порт (например, `application/ports/columns_catalog.py`): Protocol с методом
`columns_catalog(tables, ds_id)` и той же семантикой, что у метода `PermissionStore`
(нижний регистр, отсутствие записи = GRANT-дрейф, `RightsUnavailableError`). Адаптер —
`infrastructure/persistence/pg_columns_catalog.py` (planner-DSN + scope схемы из Settings).
Удалить метод из `PermissionStore` и его адаптера; обновить инъекции в
`composition/container.py`, фабрики `diagnose_error_service`/`validate_sql_node`, фейки и
тесты wiring. Дефект `ColumnsCatalogMissError` остаётся доменным — не переезжает.

**✅ Самопроверка:**

```bash
grep -rn "class ColumnsCatalog\|def columns_catalog" src/text_to_sql_agent/application/ports/columns_catalog.py
grep -c "def columns_catalog" src/text_to_sql_agent/application/ports/permission_store.py   # 0
grep -n "PgColumnsCatalog" src/text_to_sql_agent/composition/container.py                   # 1+
uv run pytest src/tests/unit/test_container_wiring.py src/tests/unit/test_validate_sql.py src/tests/unit/test_pg_columns_catalog.py -q
make infra-up && uv run pytest src/tests/integration/test_resolve_access.py -q
```

---

### Task 3: Сборка, канон, передача

`./init.sh` зелёный; комментарии порта/адаптера фиксируют фазу («до split — живой
`information_schema`; волна 2 — снимок»). Доки — в коммите с кодом (canon-check S71):
ADR-005 — строка ревизии v1.10 (метод ушёл из `PermissionStore`), security §2.1,
`docs/ARCHITECTURE.md` (реестр портов — `ColumnsCatalog`), `docs/diagrams/c4-l2-container.md`
(прецедент `CatalogRevision`), висячая ссылка ADR-013:108 на `pg_permission_store.py:38-39`.
Отчёт по сессии + REVIEW-GATE; продолжение — в `progress.md` и «Текущем состоянии» индекса.

**✅ Самопроверка:**

```bash
./init.sh                                   # exit 0
bash scripts/clean-state-check.sh . feat-036  # PASS (allowlist активной фичи)
```

## Критерии приёмки

- [ ] `data_catalog` принимает `ds_id` (константа `'pg'` с комментарием R9), SQL — параметризован
- [ ] Интроспекция колонок — отдельный порт/адаптер; `PermissionStore` больше не содержит `columns_catalog`
- [ ] Все потребители и фейки обновлены; wiring-тест пинит инъекцию нового порта
- [ ] Поведение на стенде не изменилось: 7 таблиц каталога, валидация/диагностика зелёные
- [ ] Multi-source/routing и кэш каталога не введены (R9; A-lite — волна 2)
- [ ] `hw-06/**` не изменён; `./init.sh` зелёный; отчёт и гейты заполнены
- [ ] Фича передана: feat-036 остаётся `active` с allowlist, продолжение в `progress.md`

## Ловушки

1. **Соблазн «сразу routing»:** R9 запрещает; `ds_id` — дефолтный параметр, не ветвление по источникам.
2. **`columns_catalog` нужен `PermissionStore`-адаптеру для тестов:** общий planner-DSN не повод
   оставить метод в порту прав — дублирование нарушит границу (ревью S67: контракт проверять до объёма).
3. **Сигнатура порта меняется вместе с фейками:** забытый фейк в `ut/fakes.py` даст `AttributeError`
   далеко от места правки; `test_container_wiring.py` — быстрый детектор.
4. **`'pg'` в двух местах** (SQL/тест) — константа; литерал разъедется при смене сида.
5. **Интеграционные тесты без инфры скипаются** — «зелёный make check» без `infra-up` не доказывает каталог.
6. **Не править применённые миграции** (D-028), даже ради комментария `schema_name`.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision — план соответствует ADR-013 §4.1/§4a.2, плану §4:91, R9 (основание разделения — ADR-013 §4.1 + research db-separation H-1: интроспекция data plane живёт в порту control plane). Rulings до первого коммита: R1 — оба адаптера отвергают `ds_id != DEFAULT_DS_ID` (`ValueError`, fail-fast); R2 — порт `ColumnsCatalog`, метод `columns_catalog(tables, *, ds_id=DEFAULT_DS_ID)`; R3 — `DEFAULT_DS_ID` в `ports/permission_store.py`, новый порт импортирует её и `RightsUnavailableError`, адаптер `PgColumnsCatalog(planner_dsn, *, world_schema)`, фейк `FakeColumnsCatalog`. Findings закрываются этим же коммитом: `PgCatalogRevision` фильтрует `agent_data_sources.ds_id` (пин R5/D-050(4)), три адаптера в wiring-пине; доки (ADR-005 v1.10, security, ARCHITECTURE, c4-l2, висячая ссылка ADR-013) — в коммите с кодом; self-check команд исправлен. Отложено: `knowledge_sources.py` (волна 2), `protocol='sql'`, дубль `_CONNECT_TIMEOUT_S`/`_shorten` → backlog.
- REVIEW-GATE: ✅ Ready to merge (With fixes) — Critical 0, Important 1 (висячая ссылка `pg_permission_store.py:38-39` в план-доке) + 3 Minor (Protocol вместо `Callable[...,]`, правило keyword-only для `ds_id`, fail-closed unit-тест адаптера) закрыты коммитом `ad7869a`; диапазон `2b5466e..ad7869a`; ruff/lint-imports clean, 1453 passed/1 skipped.

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1 (0.2):** `PermissionStore.data_catalog(ds_id=DEFAULT_DS_ID)` — константа `'pg'` в `ports/permission_store.py` (R9), `require_default_ds_id` → `ValueError`; SQL `WHERE ds_id = %s`; `ds_id` проведён из composition в узел `validate_sql` (keyword-only, дефолт порта); `PgCatalogRevision` получил `ds_id` в конструктор и фильтр `agent_data_sources.ds_id` в SQL (canon-check finding, пин R5/D-050(4)). Коммит `fb4a256`.
  - **Task 2 (0.3):** новый порт `application/ports/columns_catalog.py` (`ColumnsCatalog.columns_catalog(tables, *, ds_id=DEFAULT_DS_ID)`, ре-экспорт `RightsUnavailableError`/`DEFAULT_DS_ID`) + адаптер `PgColumnsCatalog(planner_dsn, *, world_schema)`; метод `columns_catalog` и `_COLUMNS_SQL` удалены из `PermissionStore`/`PgPermissionStore`; инъекции `container.py` (поле `Container.columns_catalog`, параметр `build_container`), `DiagnoseService`, `validate_sql_node`; фейки `FakeColumnsCatalog`/`FakePermissionStore.data_catalog(ds_id)`, wiring-пин трёх адаптеров на один DSN/схему. Тесты: `test_pg_columns_catalog.py` (новый), `test_pg_permission_store.py` (ds_id-пины), `test_validate_sql_node.py` (ds_id-проводка), `test_resolve_access.py` (7 таблиц, чужой `ds_id='sap'` вне мира, `data_catalog('sap')` → ValueError).
  - **Task 3:** доки в коммите с кодом — ADR-005 v1.10, `security.md` §2.1, `ARCHITECTURE.md` (реестр портов), `c4-l2-container.md`, висячая ссылка ADR-013; беклог BL-094 (`baa9f9c`). Ревью: `ad7869a` — висячая ссылка в план-доке, `ColumnsCatalogProvider` (Protocol), keyword-only-правило, fail-closed тест. Верификация: `./init.sh` exit 0; `uv run pytest src/tests` — **1453 passed, 1 skipped** (инфра поднята); `bash scripts/clean-state-check.sh . feat-036` — 7 passed, 0 failed.
- Отклонения от плана:
  - `PgCatalogRevision` расширен `ds_id`-фильтром — находка canon-check: без неё ревизия и `data_catalog(ds_id)` читали SoT разными фильтрами (пин R5/D-050(4)).
  - `DiagnoseService` оставлен с вызовом callable в один аргумент (дефолт `ds_id` порта) — по примечанию canon-check: вторую идиому (объект порта) в тот же шов не вводим; `ds_id` явно проводится только в узле `validate_sql`, где узел — владелец мира.
  - Добавлены регресс-тесты сверх плана: `ds_id`-параметр `data_catalog`, 7 таблиц сида, чужой источник `sap`, `PgCatalogRevision.ds_id`.
- Перенесено в другие сессии:
  - **S72** — 1.1 явная карта DSN в Settings/`.env.example` (не входит в 0.2/0.3).
  - **Волна 2 (S77+)** — `knowledge_sources.py` (третий читатель `agent_data_sources` без `ds_id`, документированное v1-упрощение индексатора), `protocol='sql'`, снимок `SourceCatalog`.
  - **BL-094** — дубль `_CONNECT_TIMEOUT_S`/`_shorten` в трёх persistence-адаптерах (вне скоупа S71).
