# S11027 — Админ-контур: роли и матрица прав

Этап: целевая линия, батч админ-контура S11025–S11031 — интеграционная ветка `feat-105-admin-panel`, рабочая ветка `feat-105-admin-permissions` (от неё) | Владелец: агент | Зависимости: S11026 | Оценка: 1.0 | Статус: ✅ 2026-12-24
Фичи: feat-105 — Админ-контур: пользователи, права, каталог и связи; их dependencies уже в passing
Роль по фиче: продолжает feat-105 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент. План — [docs/plans/2026-12-24-agent-admin-panel.md](../../docs/plans/2026-12-24-agent-admin-panel.md). S11025–S11026 уже дали: ADR-015, control-миграцию (`agent_permissions`/`agent_user_roles` с `granted_by/at`, аудит, расширенные гранты `registry_writer`), `/admin` каркас + Envoy, CSRF-чек, админ-методы `auth`, управление пользователями и привязкой ролей, read-only `GET /admin/roles`.

Скоуп S11027 — матрица прав `agent_permissions`:
1. **Сервис/порт `AdminPermissions` (`agent-api`):** чтение/запись `agent_permissions` (роль → таблица → колонки) под `registry_writer`; админ-сервис валидации — в `application/services` (два порта: `AdminPermissions` под `registry_writer` и `SchemaSnapshotStore` под `agent_planner`; сборка в `composition/admin_runtime.py`); `agent_data_sources` читает сам адаптер `AdminPermissions`. Аудит в той же транзакции; `updated_by` = actor, `updated_at = now()`; `schema_name='public'` фиксирован.
2. **API (`/admin`, CSRF для мутаций):** `GET /admin/permissions` (все или фильтр `role`), `PUT /admin/permissions` (`role`, `table_name`, `columns`), `DELETE /admin/permissions/{role}/{table_name}`. Коды: 422 `validation_error`, 404 `not_found`, 503 `admin_unavailable`, 403; 409 для прав не возникает. `columns` — CSV-строка (`*` или список), нормализуется общим кодеком; `table_name`/колонки канонизируются в lowercase до валидации и записи; `role`/`table_name` — bare-идентификаторы без `/`, пробелов и `:` (ограниченная длина).
3. **Валидация и кодек:** `table_name` ∈ `agent_data_sources` и снимок; `columns` — `*` или список существующих колонок снимка; `*` допустим; нормализация/сериализация CSV — только существующий кодек `_normalize_columns`, вынесенный без изменения семантики в `infrastructure/persistence/permission_columns.py` (реэкспорт `_normalize_columns` в `pg_permission_store.py`, одна сериализация `("*",) → "*"` / `",".join(cols)`, round-trip-тест); ошибка кодека на admin-пути → 422 без записи. Снимок отсутствует/битый/недоступен → 503 `admin_unavailable` + событие `admin.unavailable`, не 422. DELETE не валидируется по каталогу/снимку.
4. **UI `/admin`:** раздел «Роли и права» — список ролей (`GET /api/admin/roles`), матрица роль×таблица×колонки (добавить/изменить/удалить право), текстовые поля table/columns с подсказкой (`*` или список), роли — из списка; отображение ошибок валидации безопасным текстом; только текстовые NiceGUI-компоненты (без `ui.html`/`innerHTML`). Выбор таблицы из каталога/снимка отложен до S11028 (`GET /api/admin/catalog`).
5. **Тесты:** unit/интеграция (валидация, CSV/round-trip, lowercase/смешанный регистр, `updated_by`, аудит, `settings_version('permissions')` растёт, изменение прав видно следующему запросу агента — NFR-5, DELETE права поднимает счётчик, снимок отсутствует/битый → 503), UI-тесты.

Сознательно НЕ делается: каталог/схема/refresh-job (S11028), связи/заявки (S11029–S11030), E2E/закрытие feat-105 (S11031); управление пользователями/ролями пользователя — уже в S11026; превью эффективных прав — вне MVP; настройки/глоссарий/дашборды; DDL/SQL над business-БД; новая роль/схема/парсер CSV.

### Правила для исполнителя

1. Рабочая ветка `feat-105-admin-permissions` от обновлённой `feat-105-admin-panel`; после закрытия — merge обратно в интеграционную ветку локально (без push/PR); `milestone/target-arch`/`dev`/`main` не трогать.
2. `feat-105` остаётся `active`; не закрывать; на закрытии — allowlist `bash scripts/clean-state-check.sh . feat-105`.
3. Границы: запись `agent_permissions` — только `registry_writer`; `apps` не импортирует infrastructure/config; аудит и изменение — в одной транзакции; права по-прежнему читаются агентом через существующие адаптеры/триггеры, не менять семантику.
4. Валидация fail-closed: неизвестная таблица/колонка → безопасная ошибка 4xx без записи; роль/имя таблицы — ограниченная длина/формат; не допускать `table_name` вне каталога/снимка.
5. Доки/контракт: новых событий нет — одно `admin.mutation` с `action` `permission.upsert`/`permission.delete`, `object_type="permission"`, `object_id="<role>:<table_name>"`, payload `role`/`table_name` (колонки — в before/after аудита); литералы action — константы в `application/ports/admin.py`. `observability.md` v1.29 тем же коммитом; OpenAPI 1.7.0; `security.md` (админ-маршруты + `/admin/permissions*`); `DECISIONS.md` D-087; `hw-*`/`.docs/` не трогать.

## Предусловия

- [x] S11026 закрыта: `test -f solution/sessions/archive/S11026_session.md` → exit 0; изменения в `feat-105-admin-panel`
- [x] Рабочая ветка `feat-105-admin-permissions` от кончика `feat-105-admin-panel`; `git branch --show-current` → она
- [x] `feat-105` в `state=active`; `make check` зелёный; инфра поднята, миграции на `ctrl_0004_admin_user_grant`, снимок схемы доступен
- [x] Сессия СТАРТУЕТ: шапка → «◐ в работе», ARCH-GATE ✅ до кода (план + ADR-015; delta при отступлении)

## Задачи

### Task 1: Сервис и API матрицы прав

- Порт `AdminPermissions` + PG-адаптер (`registry_writer`): list (all/role), `catalog_tables()` (SELECT `agent_data_sources`), upsert (`role`, `table_name`, `columns`, `updated_by`, `updated_at`), delete (`role`, `table_name`); ошибки БД — безопасный текст. Сервис `AdminPermissionsService` (`application/services`) — валидация по каталогу и `SchemaSnapshotStore` (`agent_planner`), нормализация/сериализация колонок, маппинг snapshot-ошибок в `AdminUnavailableError` (503).
- Валидация: таблица ∈ `agent_data_sources` и снимок; `columns='*'` допустим; именованные колонки ∈ колонки снимка (lowercase); `table_name`/колонки — lowercase; role/table_name — bare-идентификаторы без `/`, пробелов, `:` и ограниченной длины; 422 `validation_error` (неизвестная таблица/колонка, формат, пустой CSV), 404 `not_found` (DELETE отсутствующей строки), 503 `admin_unavailable` (снимок отсутствует/бит/недоступен или сбой control-БД); 409 не используется; `schema_name='public'` фиксирован; DELETE не валидируется по каталогу/снимку.
- Аудит: `permission.upsert`/`permission.delete` (before/after) в той же транзакции через `append_audit(conn, ...)`; порядок upsert `SELECT … FOR UPDATE` → `INSERT … ON CONFLICT (role, schema_name, table_name) DO UPDATE SET columns, updated_by, updated_at=now() RETURNING` → `append_audit`; объект `permission`, `object_id="<role>:<table_name>"`; событие `admin.mutation` с `action`/`object_type`/`object_id`/`role`/`table_name` (без колонок).
- `agent-api` (`/admin`, CSRF): `GET /admin/permissions` (фильтр `role`, ответ `{permissions:[...]}`), `PUT /admin/permissions` (`{role, table_name, columns}` → запись), `DELETE /admin/permissions/{role}/{table_name}` (`{role, table_name, deleted: true}`); `GET /admin/roles` (из S11026) не расширяется.
- Кодек: вынести `_normalize_columns` без изменения тела/семантики в `infrastructure/persistence/permission_columns.py`, реэкспорт в `pg_permission_store.py`; каноническая сериализация `("*",) → "*"`, иначе `",".join(cols)`; round-trip-тест `parse(serialize(parse(x))) == parse(x)`; `_normalize_columns` в `application/ports/tool.py` не трогать.
- Тесты: unit/интеграция (валидация таблиц/колонок, `*`/список, CSV через существующий кодек/round-trip, lowercase/смешанный регистр, `updated_by` = actor, аудит, `settings_version('permissions')` растёт и при DELETE, изменение прав видно следующему запросу — существующие тесты NFR-5 не сломаны, снимок отсутствует/битый → 503 без записи, CSRF, 404/422).

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/ -k "permission or admin"   # passed
uv run pytest -q src/tests/integration/ -k "permission or admin"   # passed (с инфрой)
```

### Task 2: UI «Роли и права»

- NiceGUI-раздел `/admin`: список ролей, таблица/матрица «роль → таблица → колонки» (добавить/изменить/удалить право), роль — из списка ролей, table/columns — текстовые поля с подсказкой формата (`*` или список), отображение ошибок валидации безопасным текстом; только текстовые NiceGUI-компоненты (без `ui.html`/`innerHTML`). Выбор таблицы из каталога/снимка — после появления `GET /api/admin/catalog` в S11028.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/integration/test_frontend.py src/tests/unit/test_frontend_unit.py   # passed/нет регрессий
```

### Task 3: Ревью, отчёт и закрытие сессии

`progress.md` (4 секции), `docs/quality-document.md` (S11027), отчёт; `code-reviewer` после зелёного `make check`; `make close-session S=S11027 MSG=<файл>`; merge `feat-105-admin-permissions` → `feat-105-admin-panel` локально (без push). `feat-105` остаётся `active`; allowlist `feat-105`.

**✅ Самопроверка:**

```bash
make check   # EXIT=0
bash scripts/clean-state-check.sh . feat-105   # clean
git log --oneline -3; git branch --show-current
```

## Критерии приёмки

- [x] `GET/PUT/DELETE /admin/permissions` работают; валидация таблиц/колонок по каталогу/снимку (422/404/503, `schema_name='public'`, lowercase); CSV через существующий кодек `_normalize_columns` (round-trip); `updated_by`/`updated_at`; аудит в той же транзакции; fail-closed без частичной записи
- [x] `settings_version('permissions')` растёт при PUT и DELETE; изменение прав действует со следующего запроса агента; существующие тесты прав/NFR-5 зелёные
- [x] UI раздела «Роли и права» (матрица, редактирование/удаление, ошибки); XSS-тесты зелёные
- [x] События: `admin.mutation` с action `permission.upsert`/`permission.delete` (константы в ports/admin), `observability.md` v1.29, OpenAPI 1.7.0, `security.md` — тем же коммитом
- [x] `make check` зелёный; `code-reviewer` пройден; отчёт заполнен; `make close-session S=S11027`; merge в `feat-105-admin-panel`; `feat-105` `active`

## Ловушки

1. **Второй CSV-парсер:** только существующий кодек `_normalize_columns`; не вводить новую семантику разбора (BL-014/BL-029).
2. **Валидация по снимку, а не по business-БД:** колонки брать из `agent_schema_snapshot` (через существующий store), таблицу — из `agent_data_sources`; не ходить в business-БД напрямую.
3. **DELETE и счётчик:** удаление строки прав обязано поднимать `settings_version('permissions')` (триггер уже есть) — проверить тестом.
4. **Частичная запись:** при ошибке валидации/БД не оставлять изменение без аудита; транзакция на изменение+аудит.
5. **UI:** не использовать `ui.html`/Markdown/HTML из данных; только текстовые поля NiceGUI.
6. **Многосессионная фича:** не закрывать `feat-105`; allowlist; ветки — из `feat-105-admin-panel`, merge обратно локально.
7. **Снимок и коды:** отсутствие/битый/недоступный снимок схемы — 503 `admin_unavailable` + `admin.unavailable`, не 422; неизвестная таблица/колонка/формат — 422; DELETE не проверять по каталогу/снимку; `schema_name='public'`; в API нет 400/409 для прав.
8. **Регистр:** `table_name` и колонки — lowercase до валидации/записи (PK `(role, schema_name, table_name)` регистрозависим — `Orders` и `orders` не должны стать двумя строками прав); тест mixed-case.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ canon-check 2026-12-24 по `solution/sessions/S11027_session.md` + плану `docs/plans/2026-12-24-agent-admin-panel.md` (ADR-015 §4 п.3/4/6/10, ADR-005, security §2, ER, `PgPermissionStore`/снимок, фикстуры тестов): verdict needs-decision — 0 blocker, 5 warning/rulings закрыты до кода: (1) событий `admin.permission.*` нет — одно `admin.mutation` с action `permission.upsert`/`permission.delete`, `object_type="permission"`, `object_id="<role>:<table_name>"`, payload `role`/`table_name`; литералы action — константы в `application/ports/admin.py` (заодно убрать дубли в `pg_admin_user_roles`/`agent_api`); (2) валидация — `application/services` `AdminPermissionsService` с двумя портами (`AdminPermissions` под `registry_writer`, `SchemaSnapshotStore` под `agent_planner`) через `PgSchemaSnapshotStore(agent_planner_dsn)`, каталог `agent_data_sources` читает адаптер; адаптер с двумя DSN отклонён; снимок отсутствует/бит/недоступен → 503 `admin_unavailable` + `admin.unavailable`; (3) `_normalize_columns` вынести без изменения тела/семантики в `infrastructure/persistence/permission_columns.py` с реэкспортом в `pg_permission_store.py`, одна сериализация (`"*"` / `",".join`), round-trip-тест, `tool.py` не трогать; (4) `table_name`/колонки lowercase до валидации/записи, `schema_name='public'`, role/table_name — bare-идентификаторы без `/`/пробелов/`:`; коды 422/404/503/403, 400/409 нет; DELETE не валидируется по каталогу/снимку (висящие ссылки `agent_user_roles` безопасны); (5) новая миграция не нужна (гранты `ctrl_0003`, снимок — `agent_planner` `ctrl_0002`, триггер `permissions` покрывает DELETE); (6) UI — текстовые поля table/columns + список ролей, выбор таблицы из каталога отложен до S11028; (7) доки: OpenAPI 1.7.0, observability v1.29, security.md (`/admin/permissions*`), DECISIONS D-087; ADR-015 v1.2/ER не требуются (схема не меняется).
- REVIEW-GATE: ✅ code-reviewer 2026-12-24 — Ready to merge? **Yes** (0 Critical / 0 Important / 2 Minor → BL-120); диапазон `07aa28f..95324cb` (исходное ревью `07aa28f..ea17b03`: 0C/1I/6M → fix-волна `95324cb`; re-review `ea17b03..95324cb`: 0C/0I/2M)

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1 (порт/адаптер/сервис + API):** `application/ports/admin.py` — `AdminPermissions`, `PermissionEntry`, константы `ADMIN_ACTION_PERMISSION_UPSERT/DELETE`, `ADMIN_OBJECT_TYPE_PERMISSION`, `ADMIN_TABLE_NAME_MAX_CHARS=128`, `ADMIN_PERMISSION_COLUMNS_MAX_CHARS=4096`; `infrastructure/persistence/pg_admin_permissions.py` (`PgAdminPermissions`, `registry_writer`, list all/role, `catalog_tables()`, upsert `SELECT … FOR UPDATE` → `INSERT … ON CONFLICT DO UPDATE … RETURNING` → `append_audit` в той же транзакции, delete с 404 и before/after); `infrastructure/persistence/permission_columns.py` (вынесен `_normalize_columns` без изменения тела/семантики + `serialize_columns`, реэкспорт в `pg_permission_store.py`); `application/services/admin_permissions_service.py` (валидация bare-идентификаторов, lowercase table/колонок, каталог `agent_data_sources` + снимок через `SchemaSnapshotStore`, 422/404/503, DELETE без каталога/снимка); `composition/admin_runtime.py`/`runtime.py` — сборка с инъекцией кодека; `agent_api.py` — `GET/PUT/DELETE /admin/permissions*` с CSRF/`require_admin`/событиями `admin.mutation` (`permission.upsert`/`permission.delete`, без колонок) и `admin.unavailable`; `admin_common.record_admin_mutation` — поля `role`/`table_name`; `pg_admin_user_roles.py` переведён на константы действий.
  - **Task 2 (UI):** `frontend.py` — раздел «Роли и права»: `ui.select` роли из списка ролей, текстовые поля table/columns с подсказкой, карточки прав (роль → таблица, колонки, updated_by/at), редактирование/удаление, safe text-only NiceGUI (XSS-тест), JS `adminLoadPermissions`/`adminSavePermission`/`adminDeletePermission` с CSRF; после save/delete — `adminLoadRoles(); adminLoadPermissions()`; `ui.select` получает опции через `_update_permissions_roles_label`.
  - **Доки/тесты:** OpenAPI v1.7.0 (`/admin/permissions*`, схемы), `observability.md` v1.29, `security.md` v2.27, `DECISIONS.md` D-087; новые `test_permission_columns.py`, `test_admin_permissions_service.py`, `test_admin_permissions_api_unit.py`, `test_admin_permissions_db.py` (3: NFR-5 через `ResolveAccessService`, аудит/событие, `settings_version('permissions')`, missing/corrupt snapshot 503, public-only/формат), расширены `test_frontend.py` (UI прав/XSS/обработчики).
  - **Ревью/Verification:** `07aa28f..ea17b03` — 0C/1I/6M → fix-волна `95324cb`; re-review `ea17b03..95324cb` — Ready to merge? **Yes** (0C/0I/2M → BL-120, BL-119); `make check` EXIT=0 — **1690 passed / 4 skipped / 1 warning** (ruff check/format, `lint-imports` 10/10, guard self-test 89 assertions, ritual self-test 38/38; инфра поднята — DB-тесты исполнялись); миграции на `ctrl_0004_admin_user_grant`, новая миграция не потребовалась.
- Отклонения от плана:
  - Кодек инъектируется в `AdminPermissionsService` из `composition/admin_runtime.py` (`normalize_columns`/`serialize_columns`), а не импортируется сервисом из `infrastructure` — граница слоёв `import-linter` (application не импортирует infrastructure); зафиксировано в D-087/коде.
  - Роль в форме права — `ui.select` из списка ролей (требование Task 2), список перезагружается после save/delete; выбор таблицы из каталога не добавлялся — по плану S11028.
  - Живой E2E через Envoy не выполнялся: проверка HTTP-маршрутов — TestClient + scratch control-БД, UI — NiceGUI-клиент; целевой E2E — S11031 (по плану батча).
- Перенесено в другие сессии:
  - S11028 — выбор таблицы из каталога для формы права (`GET /api/admin/catalog`), каталог/refresh-job.
  - BL-119 (дубль `_validate_role` в сервисе прав и PG-адаптере ролей), BL-120 (ассерта options `permission_role`; `_rebuild_users()` при reload ролей сбрасывает выбор в селектах пользователей) — Minor ревью S11027.
  - BL-118 (Minor S11026) и BL-117 (ADR-013 §4.2/D-085) остаются открыты; повторная активация деактивированного администратора не восстанавливает `agent_admins` — вне скоупа S11027.
