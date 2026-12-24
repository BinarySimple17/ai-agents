# S11026 — Админ-контур: пользователи через auth и привязка ролей

Этап: целевая линия, батч админ-контура S11025–S11031 — интеграционная ветка `feat-105-admin-panel`, рабочая ветка `feat-105-admin-users` (от неё) | Владелец: агент | Зависимости: S11025 | Оценка: 1.5 | Статус: ✅ 2026-12-24
Фичи: feat-105 — Админ-контур: пользователи, права, каталог и связи; их dependencies уже в passing
Роль по фиче: продолжает feat-105 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент. План — [docs/plans/2026-12-24-agent-admin-panel.md](../../docs/plans/2026-12-24-agent-admin-panel.md) (решения владельца, canon-check, «Проверка на оверхед»). S11025 уже дала: ADR-015, control-миграцию (`agent_admins`, `agent_admin_audit_log`, `agent_refresh_jobs`, `granted_by/at`, CHECK `join_operator`, расширенные гранты `registry_writer`/`auth_owner`), `Settings.registry_writer_dsn`, `AdminDirectory`/`AdminAuditLog`, `/admin/whoami`/`/admin/audit`, каркас `/admin` и маршруты Envoy `/admin`, `/api/admin`, `/auth/admin`.

Скоуп S11026 — пользователи и привязка ролей (матрица прав — S11027):
1. **Админ-методы `auth`** (`/auth/admin/users*`) — список, создание, смена пароля, деактивация/активация; argon2id только в `auth`, хэши не возвращаются; проверка JWT (`JwtAuthProvider`, публичный ключ Settings) + членство в `agent_admins` (`auth_owner` читает `agent_admins`); аудит в `agent_admin_audit_log` той же транзакцией (`auth_owner` INSERT без `RETURNING` — SELECT на аудит не выдан). **Деактивация администратора** удаляет его строку `agent_admins` в той же операции (транзакция + аудит) — иначе стателесс-JWT сохраняет админ-доступ до `auth_token_ttl_s`; для этого новая control-миграция S11026 выдаёт `auth_owner` точечный `DELETE` на `agent_admins` (остальные гранты не расширяются; allow-list грант-теста обновить; downgrade отзывает). **Защита от блокировки админки (ruling canon-check S11026):** деактивация, которая оставила бы `agent_admins` без строк, отклоняется 409 `last_admin`; проверка и удаление — в одной транзакции под `pg_advisory_xact_lock`, самодеактивация допустима, только если остаётся другой администратор. В процессе `auth` — `PgAdminDirectory` под `auth_owner_dsn`; `JwtAuthProvider` требует `auth_jwt_public_key_path` (fail-fast сборки без публичного ключа); `registry_writer` в процесс `auth` не тянется.
2. **Общий CSRF/Origin-чек** для cookie-мутаций `/api/admin/*` и `/auth/admin/*`: same-origin `Origin == {x-forwarded-proto}://{Host}` (Envoy не переписывает `Host`; `Origin: null` → 403), при отсутствии `Origin` — `Referer`, нормализованный до `scheme://host`; нет обоих или обязательного заголовка `X-Admin-CSRF: 1` → 403 (GET/HEAD не требуют). Отказ CSRF пишет событие `admin.access_denied` (403); каждая успешная мутация — `admin.mutation` (`action`, `object_type`, `object_id`); 403 не-админу — `identity_rejected` (`reason=admin_required`) и в `auth`, и в `agent-api`. Общий модуль — `src/apps/admin_common.py` (чистый CSRF-чек, общий админ-гард/ошибки); правило — в `docs/security.md` §2 и `observability.md` тем же коммитом.
3. **Привязка бизнес-ролей (`agent-api`):** `GET /admin/roles` (роли из `agent_permissions` ∪ `agent_user_roles`, read-only список для UI), `GET /admin/users/{user_id}/roles`, `POST /admin/users/{user_id}/roles` (`role`), `DELETE /admin/users/{user_id}/roles/{role}` и `DELETE /admin/users/{user_id}/roles` (снять все роли одной транзакцией + аудит); при назначении `granted_by` = actor, `granted_at = now()`; аудит `user_role.assign` / `user_role.unassign` (before/after) в той же транзакции; запись под `registry_writer`. Новые порт `AdminUserRoles` и адаптер `PgAdminUserRoles` (`registry_writer_dsn`). Валидация: роль обязана существовать в `agent_permissions` (иначе 4xx без частичной записи; `agent_user_roles` без FK); существование `user_id` в `auth` `agent-api` не проверяет (не читает схему `auth` — осознанно).
4. **UI `/admin`:** раздел «Пользователи» — список из `/auth/admin/users`, форма создания, сброс пароля, деактивация (сначала снять все роли через `DELETE /api/admin/users/{id}/roles`, затем `POST /auth/admin/users/{id}/active` `{active: false}`; при сбое — показать ошибку и дать повторить) / активация, назначение/снятие ролей пользователю (из `/api/admin/roles`). Мутации — только браузерным `fetch` (same-origin, `credentials: 'same-origin'`, `X-Admin-CSRF: 1`, JSON), а не серверным HTTP-клиентом.
5. Тесты: auth admin API authz/CSRF (точный Origin/Referer/`null`/без заголовка), хэши не возвращаются, аудит в той же транзакции, `last_admin` 409, деактивация админа удаляет `agent_admins` и старый JWT → 403, грант `DELETE`/downgrade; user-role bindings (`granted_by/at`, `settings_version('user_roles')`, аудит, валидация роли по `agent_permissions`, collection DELETE), интеграция с реальными split-БД, UI-route.

Сознательно НЕ делается: матрица прав `agent_permissions` и UI «Роли и права» (S11027), каталог/схема/refresh-job (S11028), связи/заявки (S11029–S11030), E2E/закрытие feat-105 (S11031); превью эффективных прав — вне MVP; настройки/глоссарий/дашборды; DDL/SQL над business-БД; новая роль/схема/парсер CSV; бизнес-миграции.

### Правила для исполнителя

1. Работать на рабочей ветке `feat-105-admin-users` от обновлённой интеграционной `feat-105-admin-panel`; после закрытия сессии смержить рабочую ветку в `feat-105-admin-panel` локально (без push/PR); в `milestone/target-arch`/`dev`/`main` не мержить и не пушить.
2. `feat-105` уже `active` (WIP=1); не закрывать фичу; на закрытии — allowlist `bash scripts/clean-state-check.sh . feat-105`.
3. Границы: `auth` — единственный владелец паролей/хэшей; админ-контур не читает `auth.auth_users`; `agent-api` пишет control-таблицы только под `registry_writer`; `apps` не импортирует infrastructure/config напрямую; атомарность «изменение + аудит» в одной транзакции на одном соединении.
4. Секреты: пароль/токен `u_admin` только в локальном/тестовом env, не в `.env.example` и git; не логировать пароли/хэши/DSN; CSRF-чек покрыть тестами «чужой Origin → 403» и «нет заголовка → 403».
5. Валидация fail-closed: user_id/роль — непустые, ограниченной длины; конфликт/отсутствие — безопасные 4xx; без частичной записи.
6. Доки/контракт: правило CSRF — в `docs/security.md` тем же коммитом; события `admin.*` и затронутые части контракта API обновить в том же коммите; `hw-*`/`.docs/` не трогать.

## Предусловия

- [x] S11025 закрыта: `test -f solution/sessions/archive/S11025_session.md` → exit 0; её изменения в `feat-105-admin-panel`
- [x] Рабочая ветка `feat-105-admin-users` создана от кончика `feat-105-admin-panel`; `git branch --show-current` → она
- [x] `feat-105` в `feature_list.json` в `state=active`; `make check` зелёный
- [x] Инфра поднята (`make infra-up && make infra-migrate`), миграции на `ctrl_0003_admin_contour`
- [x] Сессия СТАРТУЕТ: шапка → «◐ в работе», ARCH-GATE ✅ до кода (план + ADR-015; delta при отступлении)

## Задачи

### Task 1: Админ-методы `auth` и CSRF

- `infrastructure/auth/service.py` (или отдельный модуль рядом, без утечки хэшей): `list_users()` (user_id, is_active), `create_user(user_id, password)`, `set_password(user_id, password)`, `set_active(user_id, bool)`; argon2id существующий; лимиты длины полей — именованные константы; конфликт существующего пользователя/отсутствие — безопасные 4xx; хэши/пароли не возвращаются и не логируются.
- **Деактивация администратора (Important ревью S11025):** та же транзакция с аудитом удаляет строку `agent_admins` для деактивируемого `user_id` (снятие админ-прав — тоже удаление строки); новая control-миграция `ctrl_0004` (или следующий номер) выдаёт `auth_owner` ровно `DELETE ON agent_admins` (остальные гранты без изменений; обновить грант-тесты/allow-list `test_admin_contour_schema.py`); регрессионный тест: деактивированный админ со старым валидным JWT получает 403 (`identity_rejected`, `reason=admin_required`).
- **Защита последнего администратора:** перед удалением строки `agent_admins` — `pg_advisory_xact_lock` (именованная константа ключа), затем удалить и проверить, что в `agent_admins` осталась хотя бы одна строка; иначе rollback и 409 `{"code": "last_admin", "message": ...}` без записи аудита/частичных изменений; тест: деактивация единственного админа → 409, строка и `is_active` не изменены; при двух админах деактивация одного/себя проходит, пока остаётся другой.
- **Аудит в той же транзакции:** общий helper `append_audit(conn, ...)` (INSERT без `RETURNING` — у `auth_owner` нет SELECT на аудит) используется атомарными методами адаптеров; `record()`/`record_audit` вне транзакции для мутаций не применяются (пометить в docstring как standalone/read-only сценарии).
- **Сборка `auth`:** `JwtAuthProvider.from_public_key_file` с fail-fast при отсутствии `auth_jwt_public_key_path`; `PgAdminDirectory` под `auth_owner_dsn`; `registry_writer` в процесс `auth` не подключается.
- `composition/auth_runtime.py`: проверка admin-JWT (`verify(token)`) + членство в `agent_admins` (`is_admin(user_id)`), передача actor в методы аудита; события `identity_rejected` (`reason=admin_required`), `admin.unavailable`, `admin.access_denied`, `admin.mutation`.
- `apps/auth_service.py`: `GET /auth/admin/users`, `POST /auth/admin/users`, `POST /auth/admin/users/{user_id}/password`, `POST /auth/admin/users/{user_id}/active`; 401/403/404/409 безопасными JSON (включая `last_admin`); аудит в `agent_admin_audit_log` (action/object/before/after) в **той же транзакции**, что изменение пользователя (INSERT через `auth_owner`); хэши/пароли не возвращаются; лимиты длины полей — именованные константы (user_id, пароль); создание дубля — 409; несуществующий пользователь — 404; пароль не логируется/не аудируется.
- Общий CSRF/Origin-чек: `src/apps/admin_common.py` — чистый `csrf_ok(...)` + извлечение `{x-forwarded-proto}://{Host}` / `Referer`; `Origin: null`/чужой/нет обоих/нет `X-Admin-CSRF: 1` → 403 `forbidden` + событие `admin.access_denied`; GET/HEAD не требуют; используется `auth_service.py` и мутациями `agent-api`. Точное правило — в `docs/security.md` §2, события — в `observability.md`.
- Тесты: unit с фейками + интеграция на реальной control-БД (создать/сбросить/деактивировать, повтор/ошибки, хэш не в ответе/аудите, аудит записан, CSRF: чужой Origin/`Origin: null`/без заголовка/Referer fallback → 403, не-админ → 403; деактивация админа удаляет `agent_admins`, `last_admin` 409, старый JWT → 403).

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_auth_service_routes.py src/tests/unit/test_auth_provider.py   # passed
uv run pytest -q src/tests/integration/ -k "auth"   # passed (с инфрой)
```

### Task 2: Привязка ролей и список ролей (`agent-api`)

- Порты/сервисы (в рамках слоёв S11025): новый порт `AdminUserRoles` + `PgAdminUserRoles` (`registry_writer_dsn`): чтение/запись `agent_user_roles` и `agent_permissions`, аудит в той же транзакции через `append_audit(conn, ...)`; запись под `registry_writer`.
- `agent-api` (роутер `/admin`, CSRF для мутаций):
  - `GET /admin/roles` — отсортированный список ролей из `agent_permissions` ∪ `agent_user_roles` (read-only для UI; без тяжёлых запросов);
  - `GET /admin/users/{user_id}/roles` — роли пользователя;
  - `POST /admin/users/{user_id}/roles` (`role`) — назначить роль; роль обязана существовать в `agent_permissions` (иначе 4xx без частичной записи; `agent_user_roles` без FK); `granted_by` = actor, `granted_at = now()`; дубль — идемпотентный 2xx/409 без частичной записи;
  - `DELETE /admin/users/{user_id}/roles/{role}` — снять одну роль; `DELETE /admin/users/{user_id}/roles` — снять все роли пользователя одной транзакцией + аудит (для шага деактивации из UI); существование `user_id` в `auth` не проверяется (осознанно — `agent-api` не читает схему `auth`);
  - валидация: non-empty роль/user_id ограниченной длины; 401/403/404/409; CSRF-чек мутаций и события `admin.access_denied`/`admin.mutation`; аудит `user_role.assign`/`user_role.unassign` (включая `unassign_all` с before=все роли, after=[]).
- Тесты: unit/интеграция (реальная control-БД): назначение/снятие роли (одной и всех), валидация роли по `agent_permissions`, `granted_by/at`, `settings_version('user_roles')` растёт, изменение ролей видно следующему запросу (существующие тесты NFR-5 не сломаны), аудит в той же транзакции, CSRF.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/ -k "admin or role or settings"   # passed
uv run pytest -q src/tests/integration/ -k "user_role or admin"   # passed (с инфрой)
```

### Task 3: UI «Пользователи» в `/admin`

- NiceGUI-страница `/admin` (общая с S11025): раздел «Пользователи» — таблица из `/auth/admin/users`; формы создать, сбросить пароль, назначить/снять бизнес-роли (из `/api/admin/roles`), деактивировать (сначала снять все роли через `DELETE /api/admin/users/{id}/roles`, затем `POST /auth/admin/users/{id}/active` с `active=false`; при сбое — показать ошибку и дать повторить) и активировать. JS-транспорт (`fetch` same-origin с cookie и `X-Admin-CSRF: 1` для мутаций, JSON-ответы) отправляет результат в Python событиями; DOM/данные — только текстом NiceGUI.
- Только текстовые NiceGUI-компоненты (без `ui.html`/`innerHTML`); ошибки API показываются безопасным текстом; пароль/токен не в data-полях браузера и не в логах; CSRF-заголовок обязателен во всех мутациях.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/integration/test_frontend.py src/tests/unit/test_frontend_unit.py   # passed/нет регрессий XSS
```

### Task 4: Ревью, отчёт и закрытие сессии

`progress.md` (4 секции), `docs/quality-document.md` (S11026), отчёт; `code-reviewer` после зелёного `make check`; `make close-session S=S11026 MSG=<файл>`; merge `feat-105-admin-users` → `feat-105-admin-panel` локально (без push). `feat-105` остаётся `active`; allowlist `feat-105`.

**✅ Самопроверка:**

```bash
make check   # EXIT=0
bash scripts/clean-state-check.sh . feat-105   # clean
git log --oneline -3; git branch --show-current
```

## Критерии приёмки

- [x] `/auth/admin/users*` работают: создать/деактивировать/сбросить пароль/список; admin JWT + `agent_admins`; деактивация администратора удаляет строку `agent_admins` (новый точечный `DELETE`-грант `auth_owner`, старый JWT → 403); защита последнего админа (`last_admin` 409); хэши/пароли не возвращаются; аудит в `agent_admin_audit_log` в той же транзакции; не-админ → 403, чужой Origin/`Origin: null`/без CSRF-заголовка → 403, событие `admin.access_denied`; события `admin.mutation`/`identity_rejected`
- [x] `GET /admin/roles`, `GET/POST/DELETE /admin/users/{id}/roles` (+ collection DELETE) работают; роль валидируется по `agent_permissions`; `granted_by/at`; `settings_version('user_roles')` и следующий запрос; аудит в той же транзакции
- [x] UI раздела «Пользователи» (список, создать, сброс пароля, роли, деактивация со снятием ролей, активация); браузерные fetch с CSRF; безопасный рендер; XSS-тесты зелёные
- [x] Канон синхронизирован тем же коммитом: `auth_owner` `DELETE` в ER/security/ADR-015 (v1.1), `last_admin` и точное правило CSRF в `security.md` §2/ADR-015 §4 п.6, события `admin.*` в `observability.md`, контракт `agent-api` OpenAPI (новые `/admin/*`) и `docs/api` при необходимости
- [x] `make check` зелёный; `code-reviewer` пройден; отчёт заполнен; `make close-session S=S11026`; merge в `feat-105-admin-panel`; `feat-105` остаётся `active`

## Ловушки

1. **Хэши/пароли в ответах/логах/аудите:** не логировать payload форм; аудит — только метаданные (action/объект/before/after без пароля/хэша); тест на отсутствие `password_hash` в ответах.
2. **Прямой доступ к `auth.auth_users`:** `agent-api`/`registry_writer` не читают схему `auth`; всё пользовательское — через `/auth/admin/users*`; не выдавать гранты на `auth` агенту.
3. **Деактивация:** `is_active=false` в `auth` + снятие всех бизнес-ролей (иначе валидный JWT сохранит права); для администратора — дополнительно удалить строку `agent_admins` в той же транзакции (иначе старый JWT сохранит админ-доступ до TTL; нужен точечный `DELETE`-грант `auth_owner` новой миграцией); **последнего администратора деактивировать нельзя** (409 `last_admin`, advisory xact lock в той же транзакции); порядок/повтор идемпотентны, ошибки показываются; residual JWT ≤ TTL зафиксирован в security.
4. **CSRF:** не забыть `/auth/admin/*` (там сброс пароля) — один общий чек для обоих сервисов; `SameSite` cookie не заменяет чек; `Origin: null`/чужой Origin/без `X-Admin-CSRF: 1` → 403; тест «чужой Origin → 403»; на GET/HEAD чек не требуется; `Referer` нормализуется до `scheme://host`.
5. **`settings_version`:** DELETE ролей тоже должен поднимать счётчик (триггеры уже есть); проверить, что удаление строки реально видно следующему запросу; роль проверять по `agent_permissions` до INSERT.
6. **Многосессионная фича:** не закрывать `feat-105`; allowlist на закрытии; ветки — из `feat-105-admin-panel`, merge обратно локально.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ canon-check 2026-12-24 по `solution/sessions/S11026_session.md` + плану `docs/plans/2026-12-24-agent-admin-panel.md` (ADR-015 §4 п.3–6, ADR-012/013, security §2/§5, ER): verdict needs-decision — блокеров канона нет; findings закрыты до кода: F1 last_admin 409 (`pg_advisory_xact_lock`, та же транзакция, ADR-015/security/план), F2 collection `DELETE /admin/users/{id}/roles` в Task 2, F3 точное правило Origin/Referer/`Origin: null` + общий `apps/admin_common.py`, F4 синхрон `auth_owner` DELETE в ER/security/ADR-015/грант-тесте тем же коммитом, что `ctrl_0004`, F5 события `admin.access_denied`/`admin.mutation`/`identity_rejected` — в Task 1/2 и observability.md, F6 общий `append_audit(conn, ...)` внутри транзакции + порт `AdminUserRoles`/`PgAdminUserRoles`, F7 валидация роли по `agent_permissions` (существование user_id в auth не проверяется — осознанно), note: общий модуль CSRF/гарда в `apps/admin_common.py`, fail-fast публичного ключа в `auth`, `PgAdminDirectory` под `auth_owner_dsn`; скоуп S11026 канон-границы не нарушает
- REVIEW-GATE: ✅ code-reviewer 2026-12-24 — Ready to merge? **Yes** (0 Critical / 0 Important / 5 Minor → BL-118); диапазон `b66754f..d159b3c` (исходное ревью `b66754f..992956c`: 0C/3I/12M → fix-волна `d159b3c`; re-review `992956c..d159b3c`: 0C/0I/5M)

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1 (auth + CSRF + ctrl_0004):** миграция `ctrl_0004_admin_user_grant` (`GRANT DELETE ON agent_admins TO auth_owner`; `REVOKE EXECUTE ON FUNCTION forbid_admin_audit_mutation() FROM PUBLIC` — закрыт BL-116; обратимый downgrade, обновлены грант-тест/allow-list и split-миграционные тесты); `AuthAdminService` (`auth_owner_dsn`, argon2id, аудит `user.create`/`user.password_reset`/`user.activate`/`user.deactivate` в той же транзакции через `append_audit` без RETURNING), `GET/POST /auth/admin/users`, `POST /auth/admin/users/{id}/password`, `POST /auth/admin/users/{id}/active`; `AuthRuntime` — `JwtAuthProvider` (fail-fast без `AUTH_JWT_PUBLIC_KEY_PATH`), `PgAdminDirectory(auth_owner_dsn)`, `AuthAdminService`, события `agent.events`; `last_admin` 409 под `pg_advisory_xact_lock`; деактивация администратора удаляет строку `agent_admins` в той же транзакции (регресс: старый JWT → 403); `is_admin` в ответе списка (для UI-гарда); `apps/admin_common.py` — точное правило CSRF/Origin (`Origin == {x-forwarded-proto}://{Host}`, `Origin: null` → 403, `Referer` fallback, `X-Admin-CSRF: 1`, GET/HEAD exempt), общие `require_admin`/`business_error_response`/`record_admin_mutation`; тесты: `test_admin_common.py` (5), `test_auth_admin_api_unit.py` (10), `test_admin_users_auth_db.py` (3), обновлён `test_admin_contour_schema.py`.
  - **Task 2 (роли, agent-api):** порт `AdminUserRoles` + `PgAdminUserRoles` (`registry_writer_dsn`; `INSERT ... ON CONFLICT DO NOTHING RETURNING`), `GET /admin/roles`, `GET/POST/DELETE /admin/users/{id}/roles`, `DELETE /admin/users/{id}/roles/{role}`; валидация роли по `agent_permissions` (409 дубль/404/422), `granted_by/at`, аудит `user_role.assign`/`user_role.unassign` (collection DELETE с before-ролями) в транзакции, `admin.mutation` (`role` для одиночных операций), `settings_version('user_roles')`; тесты `test_admin_roles_api_unit.py` (6), `test_admin_roles_db.py` (2).
  - **Task 3 (UI `/admin`):** раздел «Пользователи» — список, создание, сброс пароля, назначение/снятие ролей, деактивация (`DELETE /api/admin/users/{id}/roles` → `POST /auth/admin/users/{id}/active`; ошибка шага 1 блокирует шаг 2; UI-гард последнего активного админа по `is_admin`; ошибки перезагружают данные), активация; JS `adminFetch` same-origin с общим `X-Admin-CSRF`, события `admin_result`, рендер только текстом NiceGUI; тесты `test_frontend.py` (8 admin: транспорт/CSRF/порядок/fail-fast деактивации, last_admin guard, handle_result, XSS-текст).
  - **Доки/канон:** ADR-015 v1.1, `docs/adr/README.md`, `docs/security.md` v2.26, `docs/observability.md` v1.28, `docs/diagrams/er-data-model.md` v1.20, `docs/api/agent-api-v1.openapi.yaml` v1.6.0, `solution/backlog/BL-116...` закрыт.
  - **Verification:** `make check` exit 0 — **1668 passed / 4 skipped / 1 warning** (ruff check/format чисто, `lint-imports` 10/10, guard self-test 89, ritual self-test 38/38; инфра поднята, DB-тесты исполнялись); `make infra-migrate` применил `ctrl_0004_admin_user_grant` на live control-БД; фикс-волна ревью `d159b3c` (UI-гард last_admin, общий CSRF-контракт в `frontend.py`, тесты UI/порядка/downgrade, `is_admin`, `ON CONFLICT`, роль в событии, чистка констант/docstring, security/observability).
- Отклонения от плана:
  - Сверх текста задач (по итогам ревью): `is_admin` в `/auth/admin/users` и UI-гард деактивации последнего активного администратора до шага снятия ролей; ошибки мутаций UI перезагружают данные; `admin.mutation` получил опциональное поле `role`; `assign_role` использует `ON CONFLICT DO NOTHING RETURNING`; `_admin_error` в `auth_service` сведён к общему `business_error_response`; `MAX_USERNAME_CHARS`/`MAX_PASSWORD_CHARS` — алиасы констант админ-порта. Остаточный риск гонки UI-списка задокументирован в `docs/security.md` §2.
  - Живой smoke через Envoy не выполнялся: в S11026 проверка HTTP-маршрутов идёт через TestClient + scratch control-БД и NiceGUI-клиент; целевой E2E через Envoy — S11031 (по плану батча).
- Перенесено в другие сессии:
  - S11027/S11031 — BL-118 (Minor re-review S11026: мёртвый `adminSetActive(false)`/`set_active`, регресс-тест цепочки `adminLoadData → adminLoadUsers → adminLoadUserRoles`, проверка возврата `"adminLoadData()"` на успешных мутациях в тесте, docstring `AdminActionError` о фиксированных текстах, синхрон ADR-015 п.6 о `is_admin`/UI-гарде/гонке).
  - Повторная активация деактивированного администратора не восстанавливает строку `agent_admins` (спека требует только снятия при деактивации; учесть в S11027/постановке).
  - BL-117 остаётся открыт (ADR-013 §4.2/D-085; note ревизии ADR-015 v1.1 добавлен в `adr/README`).
