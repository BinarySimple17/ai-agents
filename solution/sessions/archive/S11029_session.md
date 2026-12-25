# S11029 — Админ-контур: реестр связей — API и жизненный цикл

Этап: целевая линия, батч админ-контура S11025–S11031 — интеграционная ветка `feat-105-admin-panel`, рабочая ветка `feat-105-admin-relationships` (от неё) | Владелец: агент | Зависимости: S11028 | Оценка: 1.5 | Статус: ✅ 2026-12-25
Фичи: feat-105 — Админ-контур: пользователи, права, каталог и связи; их dependencies уже в passing
Роль по фиче: продолжает feat-105 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент. План — [docs/plans/2026-12-24-agent-admin-panel.md](../../docs/plans/2026-12-24-agent-admin-panel.md). S11025–S11028 уже дали: ADR-015, control-миграцию (включая CHECK `status <> 'active' OR join_operator = '='` и гранты `registry_writer` без DELETE на реестре/заявках), `/admin` каркас + Envoy, CSRF, пользователей/роли/права, каталог/схему и единую refresh-задачу (с авто-постановкой после мутаций каталога).

Скоуп S11029 — реестр связей (backend/API/жизненный цикл; экран и заявки — S11030):
1. **Сервис/порт `AdminRelationships` (`agent-api`):** чтение всех строк `agent_relationships` (не только active-вьюха); CRUD и жизненный цикл `draft → active → deprecated` + `replaced_by`; запись только через `registry_writer` (без DELETE); аудит всех мутаций в той же транзакции.
2. **API (`/admin`, CSRF на мутациях):** `GET /admin/relationships` (все статусы; фильтры по статусу/таблице/домену), `POST /admin/relationships` (создать `draft`, валидный `edge_id`), `PUT /admin/relationships/{edge_id}` (правка черновика; правка активного — новая версия по правилам), `POST /admin/relationships/{edge_id}/activate`, `POST /admin/relationships/{edge_id}/deprecate`.
3. **Правила/валидация (DOMAIN/application service, unit-тестируемо):** таблицы ∈ `agent_data_sources` и снимке; колонки ∈ снимке; `join_operator='='` (контракт v1 + CHECK); `join_type ∈ {inner,left}`; `cardinality ∈ {1:1,1:n,n:1,n:m}`; `fanout_guard=true` только для `1:n`/`n:1`; `weight > 0`; непустые `meaning`, `domain`, `owner`; `edge_id` формат `[a-z0-9_]+` и уникальность; `mandatory_predicates`/`temporal`/`intent_tags` — по контракту ADR-006.
4. **Жизненный цикл/транзакции:** активация только из `draft` после валидации; `reviewed_at=now()`, `ci_report={"deferred":"BL-026"}`; правка активного = INSERT новой версии (`version+1`, `draft`) + UPDATE старой (`deprecated`, `replaced_by=<new>`) в одной транзакции; deprecate — `status='deprecated'` (+ `replaced_by` при наличии замены); повторные переходы — предсказуемые 400/409; DELETE не используется.
5. **Авто-refresh:** после успешной активации/деактивации/замены — поставить refresh-job в той же транзакции (`enqueue_refresh_in_tx`: новый `running` или `rerun_requested=true` на активном; сервис S11028; вернуть job/статус), HTTP-ответ не ждёт завершения job; `GraphSyncRunner.ensure_synced` остаётся страховкой.
6. **Тесты:** unit (валидации, граничные кейсы, переходы), интеграция (реальная control-БД: lifecycle, транзакционная замена, active-вьюха только active, CHECK, `settings_version('relationships')`, `registry_writer` без DELETE, аудит, авто-refresh, конфликт `edge_id` 409, невалидные данные 422).

Сознательно НЕ делается: UI «Бизнес-связи» и очередь заявок `agent_edge_proposals` (S11030), E2E/закрытие feat-105 (S11031); полный CI-пайплайн рёбер/BL-026 (`ci_report` — только `deferred`); DELETE рёбер; серверный promote заявок; настройки/глоссарий/дашборды; бизнес-БД/миграции.

### Решения по findings canon-check (2026-12-25, до кода)

Verdict архитектора: **violations** (0 blocker, 7 warning; миграции/гранты/новый ADR не нужны).
Findings и rulings внесены в план до кода:

- **W1 — события:** семейство `admin.relationship.*` не вводится. Событие —
  `admin.mutation` с actions `relationship.create`/`relationship.update`/
  `relationship.replace`/`relationship.activate`/`relationship.deprecate`
  (`object_type=relationship`, `object_id=<edge_id>`; для replace — старый id,
  в payload `new_edge_id`), константы — в `application/ports/admin.py`.
  Аудит `agent_admin_audit_log` — те же actions (`relationship.*`), в той же
  транзакции; replace пишет две записи `relationship.replace` (старый и новый id).
  `observability.md` — событие `admin.mutation` + новые actions (тем же коммитом).
- **W2 — коды ошибок:** валидация — **422** (`AdminValidationError`, как в
  S11027/S11028), конфликт статуса/дубль `edge_id` — **409**
  (`AdminConflictError`), нет ребра — **404**, снимок отсутствует/повреждён/
  недоступен — **503** (`AdminUnavailableError`). Код 400 в админ-контуре не
  вводится.
- **W3 — авто-refresh:** в activate/deprecate/replace — `enqueue_refresh_in_tx`
  в той же транзакции мутации (обе ветки: нет running → INSERT нового job;
  есть running → `rerun_requested=true` на активном), затем
  `_launch_refresh_if_created` (обобщить тип на `RelationshipMutationResult`);
  ответ несёт `refresh_job_id`/`rerun_requested`, HTTP не ждёт job.
- **W4 — валидация ключей:** дополнительно — непустые `left_columns`/
  `right_columns` равной арности, равные типы ключевых пар (v1, по снимку),
  колонка принадлежит своей стороне ребра, self-join (`left_table == right_table`)
  запрещён; снимок валидируется при записи черновика/замене и повторно при
  активации по текущему снимку (дрейф схемы → отказ).
- **W5 — `mandatory_predicates`:** плоский словарь `{колонка | таблица.колонка:
  скаляр|null}`; таблица ∈ {left_table, right_table}, колонка ∈ снимку (без
  квалификации — должна существовать в обеих таблицах ребра); значения — только
  `str`/`int`/`float`/`bool`/`None` (без вложенных структур/списков); лимиты
  размера. `temporal` — `null` или JSON-объект со скалярными значениями,
  `intent_tags` — список непустых уникальных строк. `status`/`version`/
  `replaced_by`/`reviewed_at`/`ci_report`/`created_at` — только сервер.
- **W6 — адаптер:** `SELECT … FOR UPDATE` и проверка статуса под локом (как
  `PgAdminCatalog`); `UniqueViolation`/дубль `edge_id` → `AdminConflictError` (409),
  не 503; replace — INSERT новой версии + `UPDATE` старой (`deprecated`,
  `replaced_by`) одной транзакцией; при ошибке — rollback без частичной записи.
- **W7 — доки/контракт:** OpenAPI v1.9.0 — 4 path items (`/admin/relationships`,
  `/admin/relationships/{edge_id}`, `.../activate`, `.../deprecate`) и схемы со
  статусами 401/403/404/409/422/503; `security.md` v2.29; `observability.md` v1.31.
- **R1 — `edge_id` новой версии:** задаёт клиент в теле `PUT` (`new_edge_id`),
  обязателен, когда целевое ребро `active`; те же формат/уникальность/лимит,
  автосуффикса нет; `version` читается под локом (`version+1`). Ответ возвращает
  `edge_id` (новый/текущий) и `replaced_edge_id` (старый при replace, иначе `null`).
- **R2 — матрица переходов:** PUT draft — правка на месте; PUT active — replace
  (старая `deprecated` + `replaced_by=<new>`, новая `draft`, `version+1`, одной
  транзакцией, refresh); PUT deprecated — 409; activate — только из `draft`
  (иначе 409; `reviewed_at=now()`, `ci_report={"deferred":"BL-026"}`); deprecate
  — из `active`, а из `draft` разрешён как единственный «discard» (DELETE нет);
  повторный deprecate deprecated — 409. `replaced_by` вручную: цель существует,
  не self, статус `active`; `active ⇒ replaced_by IS NULL`; deprecated-строки
  неизменяемы. Из replace new — черновик: old active исчезает из мира агента до
  активации новой версии (канон ADR-015 §4 п.8, R3); S11030 UI предупреждает.
- **R4 — слои:** чистые валидаторы — в `application/services` (по прецеденту
  `admin_safety.py`), не в `domain/`; `SUPPORTED_JOIN_OPERATOR = "="` поднимается
  из `infrastructure/graph/neo4j_graph_store.py` в `application/ports/
  schema_graph_store.py`; именованные константы `join_type`/`cardinality` — там
  же; интеграционные тесты — на `scratch_control` (не на общей control-БД).

### Правила для исполнителя

1. Рабочая ветка `feat-105-admin-relationships` от обновлённой `feat-105-admin-panel`; после закрытия — merge обратно в интеграционную ветку локально (без push/PR); `milestone/target-arch`/`dev`/`main` не трогать.
2. `feat-105` остаётся `active`; не закрывать; на закрытии — allowlist `bash scripts/clean-state-check.sh . feat-105`.
3. Границы: запись реестра — только `registry_writer` (без DELETE); `agent_relationships_active` — существующая вьюха, не менять её семантику; планировщик/граф не трогать, кроме переиспользования портов/валидаторов; аудит в той же транзакции.
4. Сделки атомарны: правка активного = новая версия + deprecated старой в одной транзакции; при любой ошибке — rollback без частичной записи; `edge_id`-конфликт — 409 безопасным текстом.
5. Валидация fail-closed: неизвестная таблица/колонка/недопустимый `join_operator`/cardinality — 422 без частичной записи; не сохранять deprecated-строку с `replaced_by` на несуществующую (ручной `replaced_by` — существующий active, не self).
6. Доки/контракт: события `admin.mutation` с actions `relationship.*` в `observability.md` тем же коммитом; затронутые части контракта API (OpenAPI v1.9.0) и `security.md` v2.29 — тем же коммитом; `hw-*`/`.docs/` не трогать.

## Предусловия

- [x] S11028 закрыта: `test -f solution/sessions/archive/S11028_session.md` → exit 0; изменения в `feat-105-admin-panel`
- [x] Рабочая ветка `feat-105-admin-relationships` от кончика `feat-105-admin-panel`; `git branch --show-current` → она
- [x] `feat-105` в `state=active`; `make check` зелёный; инфра поднята, миграции на `ctrl_0003_admin_contour`, снимок/каталог доступны
- [x] Сессия СТАРТУЕТ: шапка → «◐ в работе», ARCH-GATE ✅ до кода (план + ADR-015; ruling по MVP-гейту рёбер)

## Задачи

### Task 1: Доменные правила валидации рёбер

- Выделить чистые правила валидации (domain/application service): поля ребра, `edge_id` формат/уникальность, таблицы/колонки по снимку/каталогу, `join_type`, `join_operator='='`, `cardinality`/`fanout_guard`, `weight>0`, `meaning/domain/owner`, `mandatory_predicates`/`temporal`/`intent_tags`; отдельные ошибки 400 (валидация) / 409 (конфликт/дубль).
- Переходы: активация только из `draft` после валидации (`reviewed_at=now()`, `ci_report={"deferred":"BL-026"}`); правка активного — новая версия `version+1` (`draft`) + `deprecated`/`replaced_by` старой; deprecate; повторные переходы — 400/409; DELETE запрещён.
- Unit-тесты валидаций/переходов (без IO) + граничные кейсы (`1:1`/`n:m` + `fanout_guard=true` → отказ; несуществующая колонка/таблица; `join_operator='<>'`; пустой `meaning`; `replaced_by` на несуществующий edge).

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/ -k "relationship or edge_validation or admin"   # passed
```

### Task 2: Адаптер и API реестра

- Порт `AdminRelationships` + PG-адаптер (`registry_writer`): list (все статусы, фильтры), get, insert, update, транзакционная замена активного (новая версия + deprecated старой + `replaced_by` в одной транзакции); ошибки БД — безопасный текст; нет DELETE; `SELECT … FOR UPDATE`, статус под локом, дубль `edge_id` → 409.
- `agent-api` (`/admin`, CSRF на мутациях): `GET /admin/relationships`, `POST /admin/relationships`, `PUT /admin/relationships/{edge_id}`, `POST /admin/relationships/{edge_id}/activate`, `POST /admin/relationships/{edge_id}/deprecate`; `PUT` активного требует `new_edge_id` (R1) и делает replace; возвраты/статусы — понятные, без утечки деталей инфраструктуры.
- Аудит `relationship.*` в той же транзакции (before/after; replace — две записи) и событие `admin.mutation` с actions `relationship.*`; после успешной активации/деактивации/замены — `enqueue_refresh_in_tx` в той же транзакции (новый job или `rerun_requested=true`), `_launch_refresh_if_created`, ответ несёт `refresh_job_id`/`rerun_requested`, не блокируя HTTP-ответ.
- Интеграционные тесты на реальной control-БД (scratch): lifecycle, транзакционная замена (старая `deprecated` + `replaced_by`, active-вьюха показывает только новую active), триггер `settings_version('relationships')` растёт, `registry_writer` не может DELETE, аудит, авто-refresh (включая `rerun_requested`), конфликт `edge_id` 409, невалидные данные 422, rollback при сбое.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/ -k "admin or relationship"   # passed
uv run pytest -q src/tests/integration/ -k "relationship or admin"   # passed (с инфрой)
```

### Task 3: Ревью, отчёт и закрытие сессии

`progress.md` (4 секции), `docs/quality-document.md` (S11029), отчёт; `code-reviewer` после зелёного `make check`; `make close-session S=S11029 MSG=<файл>`; merge `feat-105-admin-relationships` → `feat-105-admin-panel` локально (без push). `feat-105` остаётся `active`; allowlist `feat-105`.

**✅ Самопроверка:**

```bash
make check   # EXIT=0
bash scripts/clean-state-check.sh . feat-105   # clean
git log --oneline -3; git branch --show-current
```

## Критерии приёмки

- [x] `GET/POST/PUT /admin/relationships`, `activate`/`deprecate` работают; валидация по снимку/каталогу; конфликты 409, невалидные данные 422/503; `DELETE` не используется
- [x] Жизненный цикл: `draft → active → deprecated` + `replaced_by`; правка активного — новая версия + deprecated старой в одной транзакции; `reviewed_at`, `ci_report={"deferred":"BL-026"}`; active-вьюха видит только active; CHECK `join_operator='='`
- [x] `settings_version('relationships')` растёт; после активации/деактивации/замены ставится refresh-job в той же транзакции (новый или `rerun_requested=true`); `registry_writer` без DELETE; аудит в той же транзакции
- [x] Событие `admin.mutation` с actions `relationship.*` и OpenAPI v1.9.0/security v2.29/observability v1.31 в доках тем же коммитом
- [x] `make check` зелёный; `code-reviewer` пройден; отчёт заполнен; `make close-session S=S11029`; merge в `feat-105-admin-panel`; `feat-105` `active`

## Ловушки

1. **DELETE вместо устаревания:** канон запрещает DELETE реестра; правка активного — только новая версия + `deprecated`/`replaced_by` в одной транзакции; тест «DELETE запрещён» остаётся.
2. **Неполная замена:** если INSERT новой версии/UPDATE старой не атомарны, возможны две active-строки или `replaced_by` на черновик — проверить транзакцией и тестом (rollback при сбое); при replace новая версия — черновик, старая уходит из active сразу (R3, канон), `active ⇒ replaced_by IS NULL`.
3. **`fanout_guard`/`cardinality`:** `fanout_guard=true` допустим только для `1:n`/`n:1` (иначе валидатор/планировщик упадут позже); проверять на вводе.
4. **`mandatory_predicates`:** плоский словарь `{колонка | таблица.колонка: скаляр|null}`, не JSON по edge_id и не строка; значения только скаляры/null (иначе `skeleton.py` упадёт на рендере); валидировать структуру/лимиты.
5. **Знания после изменения рёбер:** без `index-knowledge` relationship-доки устареют; авто-постановка full refresh (S11028) — обязательна (не только `ensure_synced` графа).
6. **Регистр/формат `edge_id`:** не ломать существующие ID (`e_customers_orders` и т.п.), проверять уникальность/паттерн; не переиспользовать `edge_id` deprecated-строки.
7. **Многосессионная фича:** не закрывать `feat-105`; allowlist; ветки — из `feat-105-admin-panel`, merge обратно локально.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ violations (0 blocker, 7 warning; findings внесены в план до кода: `admin.mutation` actions `relationship.*` вместо `admin.relationship.*`, 422/409/404/503, `enqueue_refresh_in_tx` обе ветки + `_launch_refresh_if_created`, типы/арность ключей/self-join, плоский `mandatory_predicates`, `FOR UPDATE`/UniqueViolation→409, OpenAPI v1.9.0 + security v2.29; rulings R1–R4 в плане; новых ADR/миграций/грантов не нужно) — architect canon-check 2026-12-25, план `solution/sessions/S11029_session.md`
- REVIEW-GATE: ✅ Ready to merge? Yes (0 Critical / 0 Important / 0 Minor) — 30c3e83..b547b74 (fix-волна 4e6e586..b547b74)

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1 — правила и сервис:** `application/services/admin_relationship_rules.py` (~363 стр.): `validate_edge_id`/фильтры, проверка таблиц по каталогу и снимку, колонок своей стороны, равной арности и типов ключевых пар, запрет self-join, `join_operator='='`, `join_type ∈ {inner,left}`, `cardinality`, `fanout_guard` только для `1:n`/`n:1`, `weight > 0`, тексты, плоский `mandatory_predicates`, `temporal`, `intent_tags`; `application/services/admin_relationships_service.py` (~192 стр.): жизненный цикл, revalidation при активации; константы — `application/ports/admin.py`, join-константы подняты в `application/ports/schema_graph_store.py` (R4). Тесты: `test_admin_relationship_rules.py` (13), `test_admin_relationships_service.py` (10).
  - **Task 2 — порт, адаптер, API, события, авто-refresh:** `AdminRelationships` + `RelationshipFields`/`Relationship`/`RelationshipMutationResult` в `ports/admin.py`; `infrastructure/persistence/pg_admin_relationships.py` (~535 стр.): list/get/create/update/replace_active/activate/deprecate, `SELECT … FOR UPDATE`/`FOR SHARE`, транзакционная замена (`draft` новой версии `version+1` + `deprecated`/`replaced_by` старой + две записи аудита + `enqueue_refresh_in_tx`), строгий разбор JSONB (`_json_object_field`, только dict/null; повреждение → `AdminUnavailableError` 503), `UniqueViolation` → 409, `CheckViolation`/`ForeignKeyViolation` → 422; сборка в `composition/admin_runtime.py` и фасад `composition/runtime.py`; маршруты `/admin/relationships*` и pydantic-модели в `apps/agent_api.py`; `admin.mutation` с actions `relationship.*` и `new_edge_id` при replace (`apps/admin_common.py`); `_launch_refresh_if_created` обобщён на `RelationshipMutationResult`. Тесты: `test_admin_relationships_api_unit.py` (11 функций / 13 кейсов), `test_admin_relationships_db.py` (5 на scratch control DB: lifecycle/аудит/refresh/active-view/settings_version, ошибки/CSRF/гранты/discard/no DELETE/CHECK, rollback триггером, конфликт replace + revalidation после дрейфа снимка, повреждённые JSONB по каждому полю → 503).
  - **Доки/артефакты:** `docs/api/agent-api-v1.openapi.yaml` v1.9.0 (4 path items / 5 операций, схемы, ответы 401/403/404/409/422/503); `docs/security.md` v2.29; `docs/observability.md` v1.31; `DECISIONS.md` D-089; `solution/backlog/BL-122-s11029-replace-switch-on-activation.md` + строка в `README.md`; заметка S11030 о `new_edge_id` и окне замены (R3/BL-122); `docs/quality-document.md` (S11029); `progress.md` (4 секции).
  - **Коммиты:** `30c3e83` (старт S11029), `4e6e586` (реестр связей — API, жизненный цикл и тесты), `cb35cb3` (fix-волна ревью: строгий JSONB, константы, тесты), `b547b74` (изоляция регрессионного теста JSONB по полям).
  - **Ревью:** первичное — 0 Critical / 1 Important / 5 Minor (Important: повреждённый JSONB давал 500 вместо 503 — закрыт в `cb35cb3`); повторное — 1 Important (регрессионный тест не сбрасывал базовую строку между полями — закрыт в `b547b74`); финальное — **Ready to merge? Yes**, 0/0/0, диапазон `30c3e83..b547b74`.
  - **Верификация:** `make check` — EXIT=0, **1773 passed / 16 skipped / 1 warning** (ruff/format, `lint-imports`, guard, rituals; с поднятой инфрой).
- Отклонения от плана:
  - По findings canon-check (W1–W7, R1–R4): события — только `admin.mutation` с actions `relationship.*` (`admin.relationship.*` не вводилось); коды — 422/409/404/503 (400 не вводится); авто-refresh — `enqueue_refresh_in_tx` в обеих ветках в транзакции мутации; `new_edge_id` задаёт клиент (R1); матрица переходов и ручной `replaced_by` по R2; окно исчезновения старого active при replace до активации новой версии — канон ADR-015 §4 п.8, зафиксировано BL-122 и предупреждением в S11030 (R3); валидаторы — в `application/services`, join-константы — в порту (R4). Новых миграций/грантов/ADR не потребовалось.
  - По ревью: поля JSONB читаются строго как объект/null (список/скаляр — 503, не 500); добавлен регрессионный тест, сбрасывающий базовую строку перед каждым повреждённым полем; убран no-op `assert runtime is not None`.
- Перенесено в другие сессии:
  - **S11030** — экран «Бизнес-связи», очередь заявок `agent_edge_proposals`, предупреждение UI об окне замены (R3/BL-122), `new_edge_id` в форме замены.
  - **S11031** — E2E и закрытие/верификация `feat-105`.
  - **Беклог:** BL-122 (вопрос переключения replace на активацию новой версии); BL-026 (полный CI-пайплайн рёбер — пока `ci_report={"deferred":"BL-026"}`).
