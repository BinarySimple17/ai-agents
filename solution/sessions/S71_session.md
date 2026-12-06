# S71 — BL-067 волна 0 (0.2 + 0.3): ds_id/scope каталога, отдельный порт columns_catalog

Этап: V6 (выпускная) — волна 0 BL-067 | Владелец: агент | Зависимости: S70 | Оценка: 2 | Статус: [ ] не начата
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

- [ ] S70 закрыта: `grep -c '^| S70 |.*✅' solution/sessions.md` → `1`
- [ ] `make check` зелёный; `make infra-up` поднят для интеграционных тестов
- [ ] feat-036 в state=active (активация — в S70, не перескакивать состояния)
- [ ] Scope схемы из S70 уже проведён (домен принимает allowlist аргументом)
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
uv run pytest src/tests/unit/test_validate_sql.py src/tests/unit/fakes.py -q 2>/dev/null || true
make infra-up && uv run pytest src/tests/integration/test_resolve_access.py -q   # каталог тот же (7 таблиц)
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
uv run pytest src/tests/unit/test_container_wiring.py src/tests/unit/test_validate_sql.py -q
make infra-up && uv run pytest src/tests/integration/test_resolve_access.py -q
```

---

### Task 3: Сборка, канон, передача

`./init.sh` зелёный; комментарии порта/адаптера фиксируют фазу («до split — живой
`information_schema`; волна 2 — снимок»). Отчёт по сессии + REVIEW-GATE; продолжение —
в `progress.md` и «Текущем состоянии» индекса.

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

- ARCH-GATE: [✅ <verdict: compliant | violations | needs-decision> + <план/файл> | N/A — <причина>]
- REVIEW-GATE: [✅ <Ready to merge? вердикт> + <BASE7>..<HEAD7> | N/A — <причина>]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - [Task: что реально сделано, коммиты, число тестов]
- Отклонения от плана:
  - [что сделали не так, как в задаче, и почему]
- Перенесено в другие сессии:
  - [ID сессии — что перенесено и почему; беклог — BL-NN-файл]
