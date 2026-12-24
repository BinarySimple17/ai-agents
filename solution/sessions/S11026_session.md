# S11026 — Админ-контур: пользователи через auth и матрица прав

Этап: целевая линия, батч админ-контура S11025–S11029 — интеграционная ветка `feat-105-admin-panel`, рабочая ветка `feat-105-admin-users-rights` (от неё) | Владелец: агент | Зависимости: S11025 | Оценка: 2.0 | Статус: [ ] не начата
Фичи: feat-105 — Админ-контур: пользователи, права, каталог и связи; их dependencies уже в passing
Роль по фиче: продолжает feat-105 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент. План — [docs/plans/2026-12-24-agent-admin-panel.md](../../docs/plans/2026-12-24-agent-admin-panel.md) (решения владельца, canon-check, «Проверка на оверхед»). S11025 уже дала: ADR-015, control-миграцию (`agent_admins`, `agent_admin_audit_log`, `agent_refresh_jobs`, `granted_by/at`, CHECK `join_operator`, расширенные гранты `registry_writer`/`auth_owner`), `Settings.registry_writer_dsn`, `AdminDirectory`/`AdminAuditLog`, `/admin/whoami`/`/admin/audit`, каркас `/admin` и маршруты Envoy `/admin`, `/api/admin`, `/auth/admin`.

Скоуп S11026 — пользователи и права:
1. **Админ-методы `auth`** (`/auth/admin/users*`) — список, создание, смена пароля, деактивация/активация; argon2id только в `auth`, хэши не возвращаются; проверка JWT (`JwtAuthProvider`, публичный ключ Settings) + членство в `agent_admins` (`auth_owner` читает `agent_admins`); аудит в `agent_admin_audit_log` той же транзакцией (`auth_owner` INSERT).
2. **Общий CSRF/Origin-чек** для cookie-мутаций `/api/admin/*` и `/auth/admin/*` (same-origin Origin + обязательный заголовок `X-Admin-CSRF: 1`); правило — в `docs/security.md` §2 (если ещё не внесено в S11025, внести в том же коммите).
3. **Матрица прав в `agent-api`:** `GET /admin/roles`, `GET/PUT/DELETE /admin/permissions`, `GET/POST/DELETE /admin/users/{user_id}/roles`; валидация таблиц/колонок по каталогу и снимку; CSV через существующий кодек `_normalize_columns` (без новых парсеров); `granted_by/granted_at` при назначении ролей; аудит всех мутаций (before/after).
4. **UI `/admin`:** разделы «Пользователи» (список, создание, деактивация со снятием ролей, сброс пароля) и «Роли и права» (список ролей, матрица роль×таблица×колонки, привязка ролей пользователю).
5. Тесты: auth admin API authz/CSRF, права/валидация/CSV, `settings_version` и следующий запрос, аудит, интеграция с реальными split-БД, UI-route.

Сознательно НЕ делается: каталог/схема/refresh-job (S11027), связи/заявки (S11028), E2E/закрытие feat-105 (S11029); превью эффективных прав — вне MVP; настройки агента/глоссарий/дашборды; DDL/SQL над business-БД; новая роль/схема/парсер CSV; бизнес-миграции.

### Правила для исполнителя

1. Работать на рабочей ветке `feat-105-admin-users-rights` от обновлённой интеграционной `feat-105-admin-panel`; после закрытия сессии смержить рабочую ветку в `feat-105-admin-panel` локально (без push/PR); в `milestone/target-arch`/`dev`/`main` не мержить и не пушить.
2. `feat-105` уже `active` (WIP=1); не закрывать фичу; на закрытии — allowlist `bash scripts/clean-state-check.sh . feat-105`.
3. Границы: `auth` — единственный владелец паролей/хэшей; админ-контур не читает `auth.auth_users`; `agent-api` пишет control-таблицы только под `registry_writer`; `apps` не импортирует infrastructure/config напрямую; атомарность «изменение + аудит» в одной транзакции на одном соединении.
4. Секреты: пароль/токен `u_admin` только в локальном/тестовом env, не в `.env.example` и git; не логировать пароли/хэши/DSN; CSRF-чек покрыть тестом «чужой Origin → 403» и «нет заголовка → 403».
5. Валидация fail-closed: таблица — в `agent_data_sources` и снимке; именованные колонки — строго из снимка (`*` — существующая семантика); ошибки 4xx безопасным текстом, без частичной записи.
6. Доки/контракт: изменения правил безопасности — в `docs/security.md` тем же коммитом; затронутые части OpenAPI/краткого описания API и `observability.md` (события `admin.*`) обновить в том же коммите; `hw-*`/`.docs/` не трогать.

## Предусловия

- [ ] S11025 закрыта: `test -f solution/sessions/archive/S11025_session.md` → exit 0; её изменения в `feat-105-admin-panel`
- [ ] Рабочая ветка `feat-105-admin-users-rights` создана от кончика `feat-105-admin-panel`; `git branch --show-current` → она
- [ ] `feat-105` в `feature_list.json` в `state=active`; `make check` зелёный
- [ ] Инфра поднята (`make infra-up && make infra-migrate`), миграции на `ctrl_0003_admin_contour`
- [ ] Сессия СТАРТУЕТ: шапка → «◐ в работе», ARCH-GATE ✅ до кода (план + ADR-015; delta при отступлении)

## Задачи

### Task 1: Админ-методы `auth` и CSRF

- `infrastructure/auth/service.py` (или отдельный модуль рядом, без утечки хэшей): `list_users()` (user_id, is_active), `create_user(user_id, password)`, `set_password(user_id, password)`, `set_active(user_id, bool)`; argon2id существующий; лимиты длины полей — именованные константы; конфликт существующего пользователя/отсутствие — безопасные 4xx; хэши/пароли не возвращаются и не логируются.
- `composition/auth_runtime.py`: проверка admin-JWT (публичный ключ из `Settings`, `JwtAuthProvider`) + членство в `agent_admins` (SELECT под `auth_owner`); передача actor в методы аудита.
- `apps/auth_service.py`: `GET /auth/admin/users`, `POST /auth/admin/users`, `POST /auth/admin/users/{user_id}/password`, `POST /auth/admin/users/{user_id}/active`; 401/403/404/409 безопасными JSON; аудит в `agent_admin_audit_log` (action/object/before/after) в **той же транзакции**, что изменение пользователя (INSERT через `auth_owner`).
- Общий CSRF/Origin-чек (модуль в `application/services/` или общий helper; используется `agent-api` и `auth`): same-origin `Origin` (или `Referer`) + обязательный заголовок `X-Admin-CSRF: 1`; на GET не требуется; прокинуть в админ-роутер `agent-api` для будущих мутаций. Правило — в `docs/security.md` §2.
- Тесты: unit с фейками + интеграция на реальной control-БД (создать/сбросить/деактивировать, повтор/ошибки, хэш не в ответе/аудите, аудит записан, чужой Origin/без заголовка → 403, не-админ → 403).

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_auth_service_routes.py src/tests/unit/test_auth_provider.py   # passed
uv run pytest -q src/tests/integration/ -k "auth"   # passed (с инфрой)
```

### Task 2: Матрица прав и привязка ролей (`agent-api`)

- Порты/сервисы (в рамках слоёв S11025): чтение/запись `agent_permissions`, `agent_user_roles`; `admin_audit_log` в той же транзакции; `_normalize_columns` — существующий кодек (не дублировать парсер; при необходимости вынести в общий helper без изменения семантики).
- `agent-api` (роутер `/admin`, за CSRF для мутаций):
  - `GET /admin/roles` — роли из `agent_permissions` ∪ `agent_user_roles` (+ сводка);
  - `GET /admin/permissions` (фильтр `role`), `PUT /admin/permissions` (`role`, `table_name`, `columns`), `DELETE /admin/permissions/{role}/{table_name}`;
  - `GET /admin/users/{user_id}/roles`, `POST /admin/users/{user_id}/roles` (`role`), `DELETE /admin/users/{user_id}/roles/{role}`; при вставке `granted_by` = actor, `granted_at = now()`;
  - валидация: таблица ∈ `agent_data_sources` и снимок; именованные колонки ∈ снимок; `*` допустим; роль/имя пользователя — непустые, ограниченной длины; fail-closed без частичной записи; 401/403/404/409.
- Аудит: `permission.upsert/delete`, `user_role.assign/unassign` (кто, объект, before/after).
- Тесты: unit/интеграция (реальная control-БД): валидация, CSV кодек, `granted_by/at`, `settings_version('permissions'/'user_roles')` растёт, изменение прав видно следующему запросу (существующие тесты NFR-5 не сломаны), аудит, CSRF.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/ -k "admin or permission or settings"   # passed
uv run pytest -q src/tests/integration/ -k "permission or user_role or admin"   # passed (с инфрой)
```

### Task 3: UI «Пользователи» и «Роли и права» в `/admin`

- NiceGUI-страница `/admin` (общая с S11025): раздел «Пользователи» — таблица из `/auth/admin/users`; формы создать, сбросить пароль, деактивировать (сначала снять все роли через `DELETE /api/admin/users/{id}/roles` / серверно-безопасным сценарием, затем `active=false`, показать ошибку и дать повторить при сбое) и активировать; раздел «Роли и права» — список ролей, матрица role×table×columns (редактирование/удаление), назначение/снятие ролей пользователю.
- Только текстовые NiceGUI-компоненты (без `ui.html`/`innerHTML`); ошибки API показываются безопасным текстом; токен/пароль не в data-полях браузера.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/integration/test_frontend.py src/tests/unit/test_frontend_unit.py   # passed/нет регрессий XSS
```

### Task 4: Ревью, отчёт и закрытие сессии

`progress.md` (4 секции), `docs/quality-document.md` (S11026), отчёт; `code-reviewer` после зелёного `make check`; `make close-session S=S11026 MSG=<файл>`; merge `feat-105-admin-users-rights` → `feat-105-admin-panel` локально (без push). `feat-105` остаётся `active`; allowlist `feat-105`.

**✅ Самопроверка:**

```bash
make check   # EXIT=0
bash scripts/clean-state-check.sh . feat-105   # clean
git log --oneline -3; git branch --show-current
```

## Критерии приёмки

- [ ] `/auth/admin/users*` работают: создать/деактивировать/сбросить пароль/список; admin JWT + `agent_admins`; хэши/пароли не возвращаются; аудит в `agent_admin_audit_log` в той же транзакции; не-админ → 403, чужой Origin/без CSRF-заголовка → 403
- [ ] `GET/PUT/DELETE /admin/permissions`, `GET/POST/DELETE /admin/users/{id}/roles`, `GET /admin/roles` с валидацией по каталогу/снимку и существующим CSV-кодеком; `granted_by/at`; аудит; `settings_version` и следующий запрос
- [ ] UI разделов «Пользователи» и «Роли и права»; деактивация снимает роли с аудитом; безопасный рендер; XSS-тесты зелёные
- [ ] Доки/правило CSRF в `security.md` (тем же коммитом); события `admin.*` в `observability.md` при необходимости
- [ ] `make check` зелёный; `code-reviewer` пройден; отчёт заполнен; `make close-session S=S11026`; merge в `feat-105-admin-panel`; `feat-105` остаётся `active`

## Ловушки

1. **Хэши/пароли в ответах/логах/аудите:** не логировать payload форм; аудит — только метаданные (action/объект/before/after без пароля/хэша); тест на отсутствие `password_hash` в ответах.
2. **Прямой доступ к `auth.auth_users`:** `agent-api`/`registry_writer` не читают схему `auth`; всё пользовательское — через `/auth/admin/users*`; не выдавать гранты на `auth` агенту.
3. **Деактивация:** `is_active=false` в `auth` + снятие всех бизнес-ролей (иначе валидный JWT сохранит права); порядок/повтор идемпотентны, ошибки показываются; residual JWT ≤ TTL зафиксирован в security.
4. **CSRF:** не забыть `/auth/admin/*` (там сброс пароля) — один общий чек для обоих сервисов; `SameSite` cookie не заменяет чек; тест «чужой Origin → 403».
5. **CSV-колонки:** только существующий кодек `_normalize_columns`; не вводить второй парсер (BL-014/BL-029).
6. **`settings_version`:** DELETE ролей/прав тоже должен поднимать счётчик (триггеры уже есть); проверить, что удаление строки реально видно следующему запросу.
7. **Многосессионная фича:** не закрывать `feat-105`; allowlist на закрытии; ветки — из `feat-105-admin-panel`, merge обратно локально.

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
