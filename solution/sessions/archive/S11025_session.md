# S11025 — Админ-контур: фундамент, ADR-015, миграция и доступ

Этап: целевая линия, батч админ-контура S11025–S11031 — интеграционная ветка `feat-105-admin-panel`, рабочая ветка `feat-105-admin-foundation` (от неё) | Владелец: агент | Зависимости: S11024 | Оценка: 1.5 | Статус: ✅ 2026-12-24
Фичи: feat-105 — Админ-контур: пользователи, права, каталог и связи; их dependencies уже в passing
Роль по фиче: продолжает feat-105 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент. Полный план батча — [docs/plans/2026-12-24-agent-admin-panel.md](../../docs/plans/2026-12-24-agent-admin-panel.md): прочитай его полностью (решения владельца, canon-check, «Проверка на оверхед», сессии S11025–S11031). База интеграционной ветки — `milestone/target-arch` (`d67ca9f`); `feat-105` заведена в `feature_list.json` в state `not_started` и в S11025 переводится в `active` (WIP=1; других active-фич нет).

Скоуп S11025 — только фундамент админ-контура:
1. **ADR-015 + синхрон канона тем же коммитом, что миграция/код:** `docs/adr/ADR-015-admin-contour.md` (Accepted), индекс ADR, ER, security §2/§5, prd §2/FR-7, c4-l1, observability, DECISIONS (D-085).
2. **Control-миграция `ctrl_0003_admin_contour`:** `agent_admins`, `agent_admin_audit_log`, `agent_refresh_jobs`, nullable `granted_by`/`granted_at` у `agent_user_roles`, CHECK `join_operator='='` для active-ребра, гранты `registry_writer` (расширение) и `auth_owner` (три точечных: USAGE public, SELECT `agent_admins`, INSERT `agent_admin_audit_log`).
3. **Access/audit-каркас:** `Settings.registry_writer_dsn`, порты `AdminDirectory`/`AdminAuditLog` + PG-адаптеры, `composition/admin_runtime.py`, `GET /admin/whoami` и `GET /admin/audit` в `agent-api` (401/403/200).
4. **UI/Envoy-каркас:** страница `/admin` в `frontend` (заглушки разделов, проверка входа/админа), маршруты Envoy `/admin`, `/api/admin` (`prefix_rewrite: /admin`), `/auth/admin` с `jwt_authn` requires; обновление allow-list тестов.

Сознательно НЕ делается в S11025: пользователи через auth и привязка ролей (S11026), роли/матрица прав (S11027), каталог/схема/refresh-job (S11028), реестр связей (S11029), экран связей/заявки (S11030), E2E/закрытие feat-105 (S11031); настройки агента/глоссарий/дашборды — вне MVP; бизнес-БД/миграции не трогаются; `milestone/v5`/`milestone/mvp` не трогаются.

### Правила для исполнителя

1. Работать на рабочей ветке `feat-105-admin-foundation` от интеграционной `feat-105-admin-panel`; после закрытия сессии смержить рабочую ветку в `feat-105-admin-panel` локально (без push/PR); в `milestone/target-arch`/`dev`/`main` не мержить и не пушить — финальный merge батча делает S11031 по команде владельца.
2. На старте перевести `feat-105` в `state: active` (`status: active`, evidence не подменять); на закрытии оставить `active` и allowlist `bash scripts/clean-state-check.sh . feat-105`; не закрывать фичу в S11025.
3. **Canon-check:** план проверен архитектором 2026-12-24 (verdict `violations` → findings и 4 решения владельца внесены в план). До кода в ARCH-GATE зафиксировать ✅ со ссылкой на план и **явно закрыть ruling** по упрощению после проверки на оверхед (единый full refresh + авто-постановка вместо `knowledge_stale`/`refresh_knowledge`) в ADR-015; при сомнении — короткий delta canon-check архитектору.
4. **Доки — тем же коммитом, что миграция/код:** ADR-015, `docs/adr/README.md`, `docs/diagrams/er-data-model.md` (новые таблицы/колонки/гранты), `docs/security.md` §2/§5 (роль/гранты, admin contour, CSRF, residual JWT, запрет админ-кредов в `.env.example`), `docs/prd.md` §2 и FR-7 (актёр `platform_admin`, MVP-гейт рёбер), `docs/diagrams/c4-l1-context.md` (актёр), `docs/observability.md` (события `admin.*`/`refresh.job.*`, 403 `identity_rejected`), `DECISIONS.md` D-085. Исторические записи не переписывать; `hw-*`/`.docs/` не трогать.
5. Секреты: `u_admin` пароль/токен **не** попадают в `.env.example` и git (в example — пусто/комментарий); для тестов — фикстуры/локальный `.env`; DSN/пароли не печатать. Тесты без реального LLM; БД-тесты — на split-инфре (без инфры скипаются понятной причиной).
6. Слои: `apps → composition → …`; `apps` не импортирует infrastructure/config напрямую; миграции — только control-история; `admin_writer` не вводится — расширяется существующая `registry_writer`; DELETE на `agent_relationships`/`agent_edge_proposals` не выдаётся.

## Предусловия

- [x] S11024 закрыта и смержена в `milestone/target-arch`: `test -f solution/sessions/archive/S11024_session.md` → exit 0; база `d67ca9f`
- [x] Интеграционная ветка `feat-105-admin-panel` содержит план и файлы сессий S11025–S11031; создана рабочая ветка `feat-105-admin-foundation` от неё
- [x] `git branch --show-current` → `feat-105-admin-foundation`
- [x] `feat-105` в `feature_list.json`: `state: not_started`; активировать в `active` при старте (WIP=1)
- [x] `make check` зелёный (baseline); инфра для миграций/интеграционных тестов поднимается (`make infra-up && make infra-migrate`)
- [x] Сессия СТАРТУЕТ: статус шапки → «◐ в работе», ARCH-GATE ✅ до кода (план + ruling по упрощению refresh в ADR-015)

## Задачи

### Task 1: ADR-015 и синхрон канона

Создать `docs/adr/ADR-015-admin-contour.md` (Accepted) с решениями:
- актёр: отдельный `platform_admin` (таблица `agent_admins`, не бизнес-роль), ведёт права/связи всех доменов; `data_owner` — следующий уровень (prd §2, c4-l1);
- канал записи control-плоскости: расширение существующей `registry_writer` (без новой роли; без DELETE на реестре/заявках; правка ребра = INSERT новой версии + UPDATE старой в одной транзакции);
- аудит: `agent_admin_audit_log` append-only; `auth_owner` — только USAGE public + SELECT `agent_admins` + INSERT `agent_admin_audit_log`;
- размещение: `/admin` в `frontend`, админ-роутер `/admin/*` в `agent-api`, `/auth/admin/users*` в `auth`, маршруты Envoy и единый CSRF/Origin-чек cookie-мутаций;
- фоновая refresh-задача в `agent-api`: один full job `ingest → index-knowledge → sync-graph`, изолированный одноразовый контейнер, общий лок синка графа, рестарт → `failed`, `/readyz` независим; суперсессия ADR-014 §4.6.1(5), ADR-012 §3.1(4)/§3.4, security §2.1;
- MVP-гейт рёбер: валидация по снимку + CHECK `status <> 'active' OR join_operator = '='`; `reviewed_at`/`ci_report` заполняются честно (`deferred: BL-026`); обновление ADR-006 §4.2 и FR-7; суперсессия BL-026;
- BL-029: nullable `granted_by`/`granted_at`, CSV только существующим кодеком (`_normalize_columns`), без новых парсеров;
- запрет админ-кредов в `.env.example`; residual JWT после деактивации ≤ `auth_token_ttl_s` (права без ролей пустые со следующего запроса);
- упрощение после проверки на оверхед: `knowledge_stale`/`refresh_knowledge` заменены единым full refresh + авто-постановкой после мутаций каталога/рёбер.
Обновить `docs/adr/README.md`, ER, security §2/§5, prd §2/FR-7, c4-l1, observability, DECISIONS (D-085 — 8 решений владельца + решения по findings canon-check).

**✅ Самопроверка:**

```bash
test -f docs/adr/ADR-015-admin-contour.md && grep -c "ADR-015" docs/adr/README.md   # > 0
git grep -n "ADR-015\|platform_admin\|agent_admin_audit_log" -- docs/security.md docs/prd.md docs/diagrams/er-data-model.md docs/diagrams/c4-l1-context.md docs/observability.md DECISIONS.md | wc -l   # > 0
git show --stat --oneline HEAD | grep -E "ADR-015|er-data-model|security.md|20261224_0003"   # ADR/docs и миграция — в одном коммите
```

### Task 2: Control-миграция `ctrl_0003_admin_contour`

Файл `src/migrations/control/versions/20261224_0003_admin_contour.py` (down_revision `ctrl_0002_schema_snapshot`, revision `ctrl_0003_admin_contour`), аддитивно:
- `agent_admins(user_id text PRIMARY KEY, role text NOT NULL DEFAULT 'platform_admin' CHECK (role IN ('platform_admin')), created_by text, created_at timestamptz NOT NULL DEFAULT now())`; seed `('u_admin', 'platform_admin', 'migration') ON CONFLICT DO NOTHING` (бизнес-роли `u_admin` не назначаются);
- `agent_admin_audit_log(log_id bigserial PK, actor_user_id text NOT NULL, action text NOT NULL, object_type text NOT NULL, object_id text, before jsonb, after jsonb, created_at timestamptz NOT NULL DEFAULT now())`, индекс `(created_at DESC)`;
- `agent_refresh_jobs(job_id bigserial PK, status text NOT NULL CHECK (status IN ('running','done','failed')), steps jsonb NOT NULL DEFAULT '[]', error text, started_by text NOT NULL, started_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz)`, частичный уникальный индекс — не более одного `running`-job;
- `ALTER TABLE agent_user_roles ADD COLUMN granted_by text, ADD COLUMN granted_at timestamptz` (nullable; существующие строки — NULL);
- CHECK `agent_relationships`: `status <> 'active' OR join_operator = '='` (имя constraint осмысленное; существующие сиды удовлетворяют);
- гранты: `registry_writer` — `SELECT, INSERT, UPDATE, DELETE` на `agent_permissions`, `agent_user_roles`, `agent_data_sources`; `SELECT, INSERT, UPDATE` на `agent_relationships`, `agent_edge_proposals` (без DELETE); `SELECT` на `agent_admins`, `settings_version`, `agent_data_sources`, `agent_relationships`, `agent_edge_proposals`; `SELECT, INSERT, UPDATE` на `agent_refresh_jobs`; `SELECT, INSERT` на `agent_admin_audit_log` (без UPDATE/DELETE); `USAGE` на sequence `agent_admin_audit_log_log_id_seq`, `agent_refresh_jobs_job_id_seq` (и существующие нужные); `auth_owner` — `USAGE ON SCHEMA public`, `SELECT ON agent_admins`, `INSERT ON agent_admin_audit_log`, `USAGE` на его sequence (только это);
- корректный downgrade (DROP INDEX/CONSTRAINT/COLUMN/TABLE, REVOKE) для тестов/чистого rollback; применённые миграции не правятся.
Расширить миграционные/инфра-тесты (`test_split_migrations.py`, `test_infra_schema.py` или новый интеграционный файл): таблицы/колонки/CHECK создаются; `registry_writer` имеет нужные права и **не может DELETE** на `agent_relationships`/`agent_edge_proposals`/`agent_admin_audit_log`/`agent_refresh_jobs` и UPDATE/DELETE аудита; `auth_owner` может только заявленные два действия сверх своей схемы; нет USAGE на `auth` у `registry_writer`; повторный upgrade — no-op.

**✅ Самопроверка:**

```bash
make infra-up && make infra-migrate   # обе истории на head, без ошибок
uv run pytest -q src/tests/integration/test_split_migrations.py src/tests/integration/test_infra_schema.py   # passed (с инфрой)
uv run pytest -q src/tests/unit/test_split_migrations_config.py   # passed
```

### Task 3: Settings, порты/адаптеры админ-контура, whoami/audit

- `Settings`: производное `registry_writer_dsn` (postgres_dsn + `registry_writer_password`, по образцу `agent_planner_dsn`/`auth_owner_dsn`); fail-fast при сборке админ-контура, если пароль пуст; тесты в `test_settings.py`/`test_split_settings.py`, `repr` не раскрывает секрет.
- `application/ports`: `AdminDirectory` (`is_admin(user_id) -> bool`), `AdminAuditLog` (`record(actor_user_id, action, object_type, object_id, before, after)` + `list_recent(limit)`), ошибки — существующая модель безопасного текста (без DSN/секретов).
- `infrastructure/persistence`: PG-адаптеры (одно соединение на вызов, `CONNECT_TIMEOUT_S`, `registry_writer_dsn`, `shorten_error_message`), запись только через INSERT; `auth_owner` гранты не используются.
- `composition/admin_runtime.py`: сборка адаптеров из `Settings`, тонкий интерфейс для `apps` (без импорта infrastructure в `apps`).
- `apps/agent_api.py`: админ-роутер под `/admin` (Envoy режет `/api/admin` → `/admin`): `GET /admin/whoami` (401 без валидной identity; 403 не-админ; 200 админ — `{user_id, is_admin: true}`), `GET /admin/audit` (только админ; последние записи, лимит). Идентичность — существующий механизм `agent-api` (cookie/JWT через `AuthProvider`), не заголовки клиента.
- Тесты: unit с фейковым runtime; интеграционный с реальной control-БД (seed `u_admin`); 401/403/200; аудит-адаптер `record`/`list_recent`; `registry_writer` не может UPDATE/DELETE аудит.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_settings.py src/tests/unit/test_split_settings.py src/tests/unit/test_agent_api_unit.py   # passed
uv run pytest -q src/tests/integration/ -k "admin or agent_api"   # passed (с инфрой; без инфры — skip)
```

### Task 4: Страница `/admin` (каркас) и маршруты Envoy

- `frontend.py` (+ `frontend_admin_view.py` при необходимости): `@ui.page("/admin")` — проверка входа как у `/` (неавторизованный → `/login`), вызов `/api/admin/whoami`; не-админ видит «доступ запрещён»; админ — заголовок и пустые разделы-заглушки «Пользователи», «Роли и права», «Каталог и схема», «Бизнес-связи», «Журнал действий» (только текстовые NiceGUI-компоненты, без `ui.html`/`innerHTML`).
- `infra/gateway/envoy.yaml`: `/admin` → frontend; `path_separated_prefix: /api/admin` → agent_api с `prefix_rewrite: /admin`; `path_separated_prefix: /auth/admin` → auth; для `/api/admin` и `/auth/admin` — `requires: auth_service` (default-deny сохраняется); новые порты не публикуются; заголовки identity клиента по-прежнему стираются. Обновить `src/tests/unit/test_gateway_config.py` (allow-list маршрутов).
- Тесты/проверка: unit-тест маршрутов frontend/статический XSS-тест зелёный; `docker compose config --quiet`/рендер Envoy валиден; при поднятом gateway — smoke `/admin` + `/api/admin/whoami` (не-админ/админ по тестовому env).

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_gateway_config.py src/tests/integration/test_frontend.py src/tests/unit/test_frontend_unit.py   # passed/нет регрессий
make infra-gateway-up   # при доступных ключах/инфре; иначе статическая проверка конфигурации + skip с причиной
./init.sh   # EXIT=0
```

### Task 5: Ревью, отчёт и закрытие сессии

Обновить `progress.md` (4 секции D-043), `docs/quality-document.md` (раздел S11025), отчёт в сессии; `code-reviewer` по диапазону рабочей ветки после зелёного `make check`; `make close-session S=S11025 MSG=<файл>`; смержить `feat-105-admin-foundation` в `feat-105-admin-panel` локально (без push). `feat-105` остаётся `active`; allowlist `feat-105`.

**✅ Самопроверка:**

```bash
make check   # EXIT=0
bash scripts/clean-state-check.sh . feat-105   # clean
git log --oneline -3; git branch --show-current   # закрытая сессия; merge в feat-105-admin-panel выполнен
```

## Критерии приёмки

- [x] ADR-015 (Accepted) + ER/security §2,§5/prd §2/FR-7/c4-l1/observability/DECISIONS — тем же коммитом, что миграция/код
- [x] Control-миграция `ctrl_0003_admin_contour`: `agent_admins` (seed `u_admin` без бизнес-ролей), `agent_admin_audit_log`, `agent_refresh_jobs` (один running), `granted_by/at`, CHECK `join_operator`, гранты `registry_writer`/`auth_owner`; business-БД/миграции не тронуты
- [x] `registry_writer` не может DELETE реестр/заявки/аудит/refresh-jobs и UPDATE/DELETE аудит; `auth_owner` — только USAGE public + SELECT `agent_admins` + INSERT `agent_admin_audit_log`; нет USAGE на `auth` у `registry_writer`
- [x] `Settings.registry_writer_dsn`, `AdminDirectory`/`AdminAuditLog` + PG-адаптеры, `admin_runtime`; `GET /admin/whoami` 401/403/200 и `GET /admin/audit` только админу
- [x] Страница `/admin` (каркас) и маршруты Envoy `/admin`, `/api/admin`, `/auth/admin` с requires; allow-list тестов обновлён; секреты админа не в `.env.example`
- [x] `feat-105` остаётся `active`; `make check` зелёный; `code-reviewer` пройден; отчёт заполнен; `make close-session S=S11025`; merge рабочей ветки в `feat-105-admin-panel`

## Ловушки

1. **Доки не тем коммитом:** ADR-015/ER/security обязаны уехать в том же коммите, что миграция (blocker canon-check); в S11031 — только факты/отчёты.
2. **Дубль роли/DELETE:** не вводить `admin_writer` и не давать `registry_writer` DELETE на `agent_relationships`/`agent_edge_proposals`/`agent_admin_audit_log` — тест «DELETE запрещён» должен остаться/расшириться.
3. **`auth_owner` USAGE:** без `USAGE ON SCHEMA public` гранты на `agent_admins`/аудит не сработают; не выдавать лишнего сверх двух грантов.
4. **Секреты:** не добавлять `u_admin:...` в `.env.example`/`AGENT_DEV_TOKENS` в git; E2E/локально — через тестовый/локальный env.
5. **Старт-гейт:** пока шапка `[ ] не начата`, `make check` может не кусать ARCH-GATE; после перевода в `◐ в работе` незаполненный ARCH-GATE = красный `make check` (D-027). Сначала ARCH-GATE, потом код.
6. **Envoy-маршруты:**`path_separated_prefix` (не `prefix`), `prefix_rewrite` только для `/api/admin`; не сломать существующие `/`, `/login`, `/api/ask`, `/auth/login`; `/auth/*` целиком наружу не открывать.
7. **Фича многосессионная:** `feat-105` не закрывать; на закрытии S11025 — allowlist `bash scripts/clean-state-check.sh . feat-105`.
8. **Ветки:** работа только в `feat-105-admin-foundation`; merge в `feat-105-admin-panel` локально; не пушить/не мержить в `milestone/target-arch` в этой сессии.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ canon-check 2026-12-24 по плану `docs/plans/2026-12-24-agent-admin-panel.md` (verdict violations: 2 blocker + 8 warning — findings закрыты в плане, 4 решения владельца внесены 2026-12-24); delta canon-check 2026-12-24 (verdict violations — 0 blocker / 3 warning / 3 note): W1 `rerun_requested` + транзакционная постановка refresh (lost update), W2 `REVOKE INSERT` на `agent_edge_proposals` у `registry_writer` (dismiss = UPDATE; заявки пишет планировщик), W3 суперсессии ADR-014 v1.7 / ADR-012 v1.5 / ADR-006 v1.18 тем же коммитом, N1 stale «триггер catalog» убран, N2 событие `identity_rejected` на 403, N3 триггер append-only аудита — все findings закрыты до коммита ADR-015/миграции; скоуп S11025 канон-границы не нарушает
- REVIEW-GATE: ✅ Ready to merge? Yes — 0 Critical / 0 Important / 2 Minor (→ BL-117) + 0be9e0e..8353875 (ревью `0be9e0e..9415498`: 0C/3I/3M → fix `f581433`; re-review `9415498..f581433`: 0C/1I/2M → docs `8353875`; финальное подтверждение `f581433..8353875`: 0C/0I/2M, Important 1 закрыт)

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Task 1: `docs/adr/ADR-015-admin-contour.md` (Accepted v1.0: `platform_admin`/`agent_admins`, размещение в существующих сервисах + Envoy, CSRF/Origin-чек, расширение `registry_writer` без DELETE/INSERT на заявках, `auth_owner` — USAGE public + SELECT `agent_admins` + INSERT `agent_admin_audit_log`, append-only аудит, деактивация «роли → `is_active=false`», единый full `refresh_schema` + авто-постановка с `rerun_requested`, MVP-гейт рёбер + CHECK `join_operator='='`, BL-029 `granted_by/at`, секреты не в `.env.example`); синхрон канона тем же коммитом: `adr/README.md` (ADR-015, ADR-006 v1.18, ADR-012 v1.5, ADR-014 v1.7), `er-data-model.md` v1.19, `security.md` v2.25 §2/§5, `prd.md` v1.22 §2/FR-7, `c4-l1-context.md` v1.6, `observability.md` v1.27, `DECISIONS.md` D-085, `AGENT-OPERATIONS.md` (runbook `agent_admins`), `agent-api-v1.openapi.yaml` v1.5.0 (`/admin/whoami`, `/admin/audit`), план синхронизирован. Коммиты: `727b26c` (старт/ARCH-GATE), `9415498` (ADR+миграция+код+тесты+канон одним коммитом).
  - Task 2: `src/migrations/control/versions/20261224_0003_admin_contour.py` (`agent_admins` + seed `u_admin` без бизнес-ролей, `agent_admin_audit_log` + индекс + триггер `agent_admin_audit_log_append_only`, `agent_refresh_jobs` + partial unique один `running` + `rerun_requested`, nullable `granted_by/at`, CHECK `ck_agent_relationships_active_join_operator`, гранты `registry_writer`/`auth_owner`, downgrade возвращает baseline); `make infra-migrate` — обе истории на head; `test_admin_contour_schema.py` 6 passed (fresh scratch control DB: таблицы/seed/CHECK/один running/триггер/гранты live/allow-list/downgrade+re-upgrade), `test_split_migrations.py` 3 passed (head `ctrl_0003_admin_contour`, `_CONTROL_TABLES` +3), `test_split_migrations_config.py` 7 passed.
  - Task 3: `Settings.registry_writer_dsn` (+2 теста), `application/ports/admin.py` (`AdminDirectory`/`AdminAuditLog`/`AdminUnavailableError`/`AuditEntry`, лимиты 50/200), `infrastructure/persistence/pg_admin_directory.py`/`pg_admin_audit_log.py`, `composition/admin_runtime.py` (fail-fast пустого пароля, сборка в `AppRuntime.build`, `from_parts(admin=...)`), `agent_api.py` — `GET /admin/whoami` (401/403/200/503) и `GET /admin/audit` (только админ, limit 1..200), события `identity_rejected` (`reason=admin_required`) и `admin.unavailable`; `test_admin_runtime.py` 3 passed, `test_admin_api_unit.py` 15 passed, `test_admin_api_db.py` 3 passed (scratch control DB + реальные адаптеры + 401/403/200/422), `pytest -k "admin or agent_api"` integration — 22 passed.
  - Task 4: `frontend.py` — `@ui.page("/admin")` (вход как у `/`, `checkAdmin()` → `fetch /api/admin/whoami` → `emitEvent("admin_whoami")`, статус «Проверка доступа…»/«Доступ запрещён»/недоступен, разделы-заглушки только текстом NiceGUI); `envoy.yaml` — `/admin` → frontend, `path_separated_prefix /api/admin` → agent_api (`prefix_rewrite: /admin`), `/auth/admin` → auth, `jwt_authn` requires на `/api/admin` и `/auth/admin`; `test_gateway_config.py` allow-list + `test_admin_routes_contract`, `test_frontend.py` +4 (включая XSS-пины); `.env.example` — комментарий без админ-кредов. Live smoke через Envoy (`make infra-gateway-up`, 127.0.0.1:8088): `/admin` без cookie 303 → `/login`; `/api/admin/whoami`/`audit` без cookie 401; `u_analyst` 403 `{code: forbidden}`; `u_admin` 200 (`{user_id:u_admin,is_admin:true}` / `{entries:[]}`); `/admin` 200; временный `u_admin` в `auth.auth_users` очищен.
  - Task 5: `code-reviewer` по `0be9e0e..9415498` — 0 Critical / 3 Important / 3 Minor, verdict «With fixes»; fix-волна `f581433` закрыла Important 1–3 и Minor 1–2 (downgrade отзывает `SELECT settings_version` у `registry_writer` + тест; правило «деактивация админа удаляет строку `agent_admins`» — ADR-015 §4/`security.md` §2, реализация+регресс-тест в S11026; `_on_admin_whoami` покрыт реальным NiceGUI `handle_event` 403/200/503/0; HTTP-литералы → константы; формулировка/версия ADR-012 в ADR-015), Minor 3 (нет `REVOKE EXECUTE` на trigger-функции аудита) → `BL-116` (применённая миграция не правится; функция не SECURITY DEFINER, прямой вызов trigger-функции запрещён); re-review `9415498..f581433` — 0C/1I/2M (Important 1: механизм деактивации админа не попал в S11026/план/гранты); docs-фикс `8353875` (S11026 Task 1/DoD/ловушка, W5 плана, ADR-015 п.4/п.6, `security.md` §2, D-085 — `DELETE`-грант `auth_owner` новой control-миграцией S11026, удаление в той же транзакции с аудитом, регресс «старый JWT → 403»; ruling по downgrade-only правке непримёрженной `ctrl_0003`; Minor 1–2 → `BL-117`); финальное подтверждение `f581433..8353875` — Ready to merge? **Yes**, 0 Critical / 0 Important / 2 Minor. `make check` EXIT=0 — **1637 passed / 4 skipped / 1 warning** (инфра поднята; ruff/format, `lint-imports` 10/10, guard 89, rituals 38/38); `progress.md`, `docs/quality-document.md`, отчёт; `make close-session S=S11025`; merge в `feat-105-admin-panel` локально (без push); `feat-105` остаётся `active`.
- Отклонения от плана:
  - `agent_edge_proposals` у `registry_writer`: `SELECT, UPDATE` без `INSERT` (в тексте задачи было `SELECT, INSERT, UPDATE`) — по плану и ruling delta canon-check W2 (dismiss = UPDATE; заявки создаёт планировщик; baseline-INSERT отозван в `ctrl_0003`, downgrade возвращает; грант-тест «INSERT запрещён»). Синхронизировано в ADR-015/D-085/ER/security/плане.
  - В `agent_refresh_jobs` добавлен `rerun_requested` (W1 delta canon-check — без lost update при мутации во время running-job) и в `agent_admin_audit_log` — триггер `agent_admin_audit_log_append_only` (N3; у ingress-процесса есть `POSTGRES_DSN`-владелец).
  - ADR-012 получил v1.5 (не v1.4: на ветке уже была v1.4 от S58); OpenAPI обновлён до v1.5.0 (`/admin/whoami`, `/admin/audit`) — публично меняющаяся часть контракта.
  - `/admin` проверяет доступ браузерным `fetch /api/admin/whoami` (same-origin через Envoy) — по S54 серверного HTTP-клиента к agent-api у frontend нет; данные в HTML не встраиваются.
  - Minor 3 первого ревью (`REVOKE EXECUTE ... FROM PUBLIC` на `forbid_admin_audit_mutation()`) не правился в `ctrl_0003`: `upgrade` применён на live control-БД, а правка применённых миграций запрещена; заведён `BL-116` (trigger-функция не SECURITY DEFINER и напрямую не вызывается — вектора нет). Ruling по downgrade-only правке `_DOWNGRADE_SQL` непримёрженной `ctrl_0003` до merge (upgrade неизменен, downgrade на live-БД не исполнялся): допустима; после merge — только новыми миграциями (зафиксировано в `DECISIONS.md` D-085 и сессии).
  - Minor 1–2 re-review (`f581433..8353875`): ADR-013 §4.2 без ссылки на исключение D-085, нет note ревизии в шапке ADR-015 → `BL-117`; на приёмку не влияют.
- Перенесено в другие сессии:
  - S11026 — админ-методы `auth` (`/auth/admin/users*`), CSRF-чек мутаций, `GET /admin/roles` + привязка ролей, UI «Пользователи», события `admin.mutation`; S11027 — матрица прав/`settings_version`; S11028 — каталог/схема/refresh-job (`refresh.job.*` события, изоляция/лок, авто-постановка); S11029 — реестр связей API/жизненный цикл; S11030 — экран связей/заявки; S11031 — E2E/канон/ревью/закрытие `feat-105`. Полный CI-гейт рёбер — BL-026 (открыт; `ci_report.deferred`), остаток BL-029, BL-099 — открыты.
