# S11026 — Админ-контур: пользователи через auth и привязка ролей

Этап: целевая линия, батч админ-контура S11025–S11031 — интеграционная ветка `feat-105-admin-panel`, рабочая ветка `feat-105-admin-users` (от неё) | Владелец: агент | Зависимости: S11025 | Оценка: 1.5 | Статус: [ ] не начата
Фичи: feat-105 — Админ-контур: пользователи, права, каталог и связи; их dependencies уже в passing
Роль по фиче: продолжает feat-105 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент. План — [docs/plans/2026-12-24-agent-admin-panel.md](../../docs/plans/2026-12-24-agent-admin-panel.md) (решения владельца, canon-check, «Проверка на оверхед»). S11025 уже дала: ADR-015, control-миграцию (`agent_admins`, `agent_admin_audit_log`, `agent_refresh_jobs`, `granted_by/at`, CHECK `join_operator`, расширенные гранты `registry_writer`/`auth_owner`), `Settings.registry_writer_dsn`, `AdminDirectory`/`AdminAuditLog`, `/admin/whoami`/`/admin/audit`, каркас `/admin` и маршруты Envoy `/admin`, `/api/admin`, `/auth/admin`.

Скоуп S11026 — пользователи и привязка ролей (матрица прав — S11027):
1. **Админ-методы `auth`** (`/auth/admin/users*`) — список, создание, смена пароля, деактивация/активация; argon2id только в `auth`, хэши не возвращаются; проверка JWT (`JwtAuthProvider`, публичный ключ Settings) + членство в `agent_admins` (`auth_owner` читает `agent_admins`); аудит в `agent_admin_audit_log` той же транзакцией (`auth_owner` INSERT). **Деактивация администратора** удаляет его строку `agent_admins` в той же операции (транзакция + аудит) — иначе стателесс-JWT сохраняет админ-доступ до `auth_token_ttl_s`; для этого новая control-миграция S11026 выдаёт `auth_owner` точечный `DELETE` на `agent_admins` (остальные гранты не расширяются; allow-list грант-теста обновить).
2. **Общий CSRF/Origin-чек** для cookie-мутаций `/api/admin/*` и `/auth/admin/*` (same-origin `Origin` + обязательный заголовок `X-Admin-CSRF: 1`); правило — в `docs/security.md` §2 (если ещё не внесено в S11025, внести в том же коммите).
3. **Привязка бизнес-ролей (`agent-api`):** `GET /admin/roles` (роли из `agent_permissions` ∪ `agent_user_roles`, read-only список для UI), `GET/POST/DELETE /admin/users/{user_id}/roles`; при назначении `granted_by` = actor, `granted_at = now()`; аудит `user_role.assign/unassign` (before/after); запись под `registry_writer`.
4. **UI `/admin`:** раздел «Пользователи» — список из `/auth/admin/users`, форма создания, сброс пароля, деактивация (сначала снять все роли через `DELETE /api/admin/users/{id}/roles`, затем `active=false`; при сбое — показать ошибку и дать повторить) / активация, назначение/снятие ролей пользователю.
5. Тесты: auth admin API authz/CSRF, хэши не возвращаются, аудит в той же транзакции, user-role bindings (`granted_by/at`, `settings_version('user_roles')`, аудит), интеграция с реальными split-БД, UI-route.

Сознательно НЕ делается: матрица прав `agent_permissions` и UI «Роли и права» (S11027), каталог/схема/refresh-job (S11028), связи/заявки (S11029–S11030), E2E/закрытие feat-105 (S11031); превью эффективных прав — вне MVP; настройки/глоссарий/дашборды; DDL/SQL над business-БД; новая роль/схема/парсер CSV; бизнес-миграции.

### Правила для исполнителя

1. Работать на рабочей ветке `feat-105-admin-users` от обновлённой интеграционной `feat-105-admin-panel`; после закрытия сессии смержить рабочую ветку в `feat-105-admin-panel` локально (без push/PR); в `milestone/target-arch`/`dev`/`main` не мержить и не пушить.
2. `feat-105` уже `active` (WIP=1); не закрывать фичу; на закрытии — allowlist `bash scripts/clean-state-check.sh . feat-105`.
3. Границы: `auth` — единственный владелец паролей/хэшей; админ-контур не читает `auth.auth_users`; `agent-api` пишет control-таблицы только под `registry_writer`; `apps` не импортирует infrastructure/config напрямую; атомарность «изменение + аудит» в одной транзакции на одном соединении.
4. Секреты: пароль/токен `u_admin` только в локальном/тестовом env, не в `.env.example` и git; не логировать пароли/хэши/DSN; CSRF-чек покрыть тестами «чужой Origin → 403» и «нет заголовка → 403».
5. Валидация fail-closed: user_id/роль — непустые, ограниченной длины; конфликт/отсутствие — безопасные 4xx; без частичной записи.
6. Доки/контракт: правило CSRF — в `docs/security.md` тем же коммитом; события `admin.*` и затронутые части контракта API обновить в том же коммите; `hw-*`/`.docs/` не трогать.

## Предусловия

- [ ] S11025 закрыта: `test -f solution/sessions/archive/S11025_session.md` → exit 0; её изменения в `feat-105-admin-panel`
- [ ] Рабочая ветка `feat-105-admin-users` создана от кончика `feat-105-admin-panel`; `git branch --show-current` → она
- [ ] `feat-105` в `feature_list.json` в `state=active`; `make check` зелёный
- [ ] Инфра поднята (`make infra-up && make infra-migrate`), миграции на `ctrl_0003_admin_contour`
- [ ] Сессия СТАРТУЕТ: шапка → «◐ в работе», ARCH-GATE ✅ до кода (план + ADR-015; delta при отступлении)

## Задачи

### Task 1: Админ-методы `auth` и CSRF

- `infrastructure/auth/service.py` (или отдельный модуль рядом, без утечки хэшей): `list_users()` (user_id, is_active), `create_user(user_id, password)`, `set_password(user_id, password)`, `set_active(user_id, bool)`; argon2id существующий; лимиты длины полей — именованные константы; конфликт существующего пользователя/отсутствие — безопасные 4xx; хэши/пароли не возвращаются и не логируются.
- **Деактивация администратора (Important ревью S11025):** та же транзакция с аудитом удаляет строку `agent_admins` для деактивируемого `user_id` (снятие админ-прав — тоже удаление строки); новая control-миграция `ctrl_0004` (или следующий номер) выдаёт `auth_owner` ровно `DELETE ON agent_admins` (остальные гранты без изменений; обновить грант-тесты/allow-list `test_admin_contour_schema.py`); регрессионный тест: деактивированный админ со старым валидным JWT получает 403 (`identity_rejected`, `reason=admin_required`).
- `composition/auth_runtime.py`: проверка admin-JWT (публичный ключ из `Settings`, `JwtAuthProvider`) + членство в `agent_admins` (SELECT под `auth_owner`); передача actor в методы аудита.
- `apps/auth_service.py`: `GET /auth/admin/users`, `POST /auth/admin/users`, `POST /auth/admin/users/{user_id}/password`, `POST /auth/admin/users/{user_id}/active`; 401/403/404/409 безопасными JSON; аудит в `agent_admin_audit_log` (action/object/before/after) в **той же транзакции**, что изменение пользователя (INSERT через `auth_owner`).
- Общий CSRF/Origin-чек (модуль в `application/services/` или общий helper; используется `agent-api` и `auth`): same-origin `Origin` (или `Referer`) + обязательный заголовок `X-Admin-CSRF: 1`; на GET не требуется; прокинуть в админ-роутер `agent-api` для мутаций. Правило — в `docs/security.md` §2.
- Тесты: unit с фейками + интеграция на реальной control-БД (создать/сбросить/деактивировать, повтор/ошибки, хэш не в ответе/аудите, аудит записан, чужой Origin/без заголовка → 403, не-админ → 403; деактивация админа удаляет `agent_admins` и старый JWT → 403).

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_auth_service_routes.py src/tests/unit/test_auth_provider.py   # passed
uv run pytest -q src/tests/integration/ -k "auth"   # passed (с инфрой)
```

### Task 2: Привязка ролей и список ролей (`agent-api`)

- Порты/сервисы (в рамках слоёв S11025): чтение/запись `agent_user_roles`, read-only `GET /admin/roles` (роли из `agent_permissions` ∪ `agent_user_roles`); аудит в той же транзакции; запись под `registry_writer`.
- `agent-api` (роутер `/admin`, CSRF для мутаций):
  - `GET /admin/roles` — отсортированный список ролей (+ число пользователей/прав при желании; без тяжёлых запросов);
  - `GET /admin/users/{user_id}/roles`, `POST /admin/users/{user_id}/roles` (`role`), `DELETE /admin/users/{user_id}/roles/{role}`; при вставке `granted_by` = actor, `granted_at = now()`; идемпотентность/дубль — безопасные 2xx/409 без частичной записи;
  - валидация: non-empty роль/user_id ограниченной длины; 401/403/404/409.
- Аудит: `user_role.assign/unassign` (кто, объект, before/after).
- Тесты: unit/интеграция (реальная control-БД): назначение/снятие роли, `granted_by/at`, `settings_version('user_roles')` растёт, изменение ролей видно следующему запросу (существующие тесты NFR-5 не сломаны), аудит, CSRF.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/ -k "admin or role or settings"   # passed
uv run pytest -q src/tests/integration/ -k "user_role or admin"   # passed (с инфрой)
```

### Task 3: UI «Пользователи» в `/admin`

- NiceGUI-страница `/admin` (общая с S11025): раздел «Пользователи» — таблица из `/auth/admin/users`; формы создать, сбросить пароль, назначить/снять бизнес-роли (из `/api/admin/roles`), деактивировать (сначала снять все роли через `DELETE /api/admin/users/{id}/roles`, затем `active=false`; при сбое — показать ошибку и дать повторить) и активировать.
- Только текстовые NiceGUI-компоненты (без `ui.html`/`innerHTML`); ошибки API показываются безопасным текстом; пароль/токен не в data-полях браузера.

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

- [ ] `/auth/admin/users*` работают: создать/деактивировать/сбросить пароль/список; admin JWT + `agent_admins`; деактивация администратора удаляет строку `agent_admins` (новый точечный `DELETE`-грант `auth_owner`, старый JWT → 403); хэши/пароли не возвращаются; аудит в `agent_admin_audit_log` в той же транзакции; не-админ → 403, чужой Origin/без CSRF-заголовка → 403
- [ ] `GET /admin/roles`, `GET/POST/DELETE /admin/users/{id}/roles` работают; `granted_by/at`; `settings_version('user_roles')` и следующий запрос; аудит в той же транзакции
- [ ] UI раздела «Пользователи» (список, создать, сброс пароля, роли, деактивация со снятием ролей); безопасный рендер; XSS-тесты зелёные
- [ ] Правило CSRF в `security.md` (тем же коммитом); события `admin.*` в `observability.md` при необходимости
- [ ] `make check` зелёный; `code-reviewer` пройден; отчёт заполнен; `make close-session S=S11026`; merge в `feat-105-admin-panel`; `feat-105` остаётся `active`

## Ловушки

1. **Хэши/пароли в ответах/логах/аудите:** не логировать payload форм; аудит — только метаданные (action/объект/before/after без пароля/хэша); тест на отсутствие `password_hash` в ответах.
2. **Прямой доступ к `auth.auth_users`:** `agent-api`/`registry_writer` не читают схему `auth`; всё пользовательское — через `/auth/admin/users*`; не выдавать гранты на `auth` агенту.
3. **Деактивация:** `is_active=false` в `auth` + снятие всех бизнес-ролей (иначе валидный JWT сохранит права); для администратора — дополнительно удалить строку `agent_admins` в той же транзакции (иначе старый JWT сохранит админ-доступ до TTL; нужен точечный `DELETE`-грант `auth_owner` новой миграцией); порядок/повтор идемпотентны, ошибки показываются; residual JWT ≤ TTL зафиксирован в security.
4. **CSRF:** не забыть `/auth/admin/*` (там сброс пароля) — один общий чек для обоих сервисов; `SameSite` cookie не заменяет чек; тест «чужой Origin → 403».
5. **`settings_version`:** DELETE ролей тоже должен поднимать счётчик (триггеры уже есть); проверить, что удаление строки реально видно следующему запросу.
6. **Многосессионная фича:** не закрывать `feat-105`; allowlist на закрытии; ветки — из `feat-105-admin-panel`, merge обратно локально.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ <verdict: compliant | violations | needs-decision> + <план/файл> | N/A — <причина>]
- REVIEW-GATE: [✅ <Ready to merge? вердикт> + <BASE7>..<HEAD7> | N/A — <причина>]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - [Task: что реально сделано, коммиты, число тестов/ассертов, live-прогон]
- Отклонения от плана:
  - [что сделали не так, как в задаче, и почему; каждое отклонение — осознанное]
- Перенесено в другие сессии:
  - [ID сессии — что перенесено и почему; если в беклог — BL-99NNN-файл в solution/backlog/ (см. backlog/README.md)]
