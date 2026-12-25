# План работ: админ-контур управления агентом (веб-админка)

- **Статус:** план подготовлен 2026-12-24; canon-check архитектора выполнен 2026-12-24 —
  verdict `violations` (2 blocker, 8 warning); findings внесены в план; решения владельца
  по 4 пунктам (BL-029, CI-гейт рёбер, актёрская модель `platform_admin`, единая роль
  записи) получены 2026-12-24 (см. «Решения владельца по findings canon-check»).
  Упрощён после проверки на оверхед (2026-12-24, MVP): убраны `knowledge_stale`/
  `source_versions`/второй вид job, превью эффективных прав, серверный promote заявок
  (см. «Проверка на оверхед»). Старт батча — по команде владельца.
- **Основание:** решения владельца 2026-12-24 (8 решений ниже), canon-check 2026-12-24,
  [BL-054](../../solution/backlog/BL-054-rights-admin-panel.md),
  [BL-029](../../solution/backlog/BL-029-data-model-debt.md),
  [BL-026](../../solution/backlog/BL-026-edge-ci-gate.md), ADR-005 (RBAC как данные),
  ADR-006 (реестр связей), ADR-011 (каталог источников), ADR-012 (топология входа),
  ADR-013 (split БД), ADR-014 (целевой ReAct), [security.md](../security.md),
  [prd.md](../prd.md), [er-data-model.md](../diagrams/er-data-model.md).
- **Рабочая линия:** `milestone/target-arch`; **интеграционная ветка батча** —
  `feat-105-admin-panel` (от `milestone/target-arch`, `d67ca9f`); **рабочие ветки
  сессий** режутся от неё и мержатся обратно в неё после закрытия сессии:
  S11025 → `feat-105-admin-foundation`, S11026 → `feat-105-admin-users`,
  S11027 → `feat-105-admin-permissions`, S11028 → `feat-105-admin-catalog`,
  S11029 → `feat-105-admin-relationships`, S11030 → `feat-105-admin-relations-ui`,
  S11031 → `feat-105-admin-e2e`. После gate батча `feat-105-admin-panel` мержится в
  `milestone/target-arch` локально (без push/PR; push/PR в `dev`/`main` — по команде
  владельца).
- **Фича:** `feat-105` «Админ-контур: пользователи, права, каталог и связи»
  (заведена в `feature_list.json`, state `not_started`; активируется на старте S11025;
  закрывает финальная сессия батча через `make verify-feature F=feat-105`).
- **Сессии батча:** `S11025`–`S11031` (7 сессий, последовательно; оценки — рабочие; после проверки на оверхед S11026 и S11028 разбиты на две сессии каждая).

## Зафиксированные решения владельца (2026-12-24)

1. **Администратор — отдельная сущность, 1 уровень.** Не бизнес-роль: таблица
   `agent_admins` в control-БД; поле `role`/`scope` — задел на второй уровень
   (`data_owner`), без реализации в MVP. Проверка членства — в админ-контуре;
   `auth` отвечает только за пароли. Platform_admin в MVP ведёт права и связи всех
   доменов (это меняет актёрскую модель prd §2/c4-l1 — фиксируется в ADR-015).
2. **Размещение в существующих сервисах.** Раздел `/admin` в существующем
   `frontend` (NiceGUI) + админ-эндпоинты отдельным роутером в `agent-api`;
   маршруты Envoy. Отдельные модули/порты, чтобы позже вынести в самостоятельный
   сервис без переделки.
3. **Настройки агента — в БД с дефолтами из env (на следующую итерацию).** Принцип
   зафиксирован: узкий allowlist в `agent_settings`, дефолт из `Settings`, жёсткие
   границы, секреты только в `.env`. В MVP не входит.
4. **MVP-объём:** пользователи/роли/права + каталог/схема + бизнес-связи + аудит.
   Настройки, глоссарий/few-shot, дашборды наблюдаемости и полный CI-пайплайн
   связей — следующая итерация.
5. **Пользователи — полное управление через `auth`:** создание, деактивация,
   сброс пароля; пароли не покидают `auth`, хэши не видны админке.
6. **Обновление схемы — фоновая задача + статус:** `agent_refresh_jobs`, шаги
   `ingest → index-knowledge → sync-graph`, опрос статуса в UI, блокировка
   параллельного запуска. В `agent-api` — с изоляцией/суперсессией ADR (см. ниже).
7. **Связи — CRUD + `draft/active/deprecated`:** валидация по снимку/каталогу,
   замена через `replaced_by`; без отдельного CI-движка и `ci_report` в MVP
   (отступление от ADR-006 §4.2/FR-7 — явный ruling в ADR-015, см. ниже).
8. **Аудит — отдельная append-only таблица `agent_admin_audit_log`** (кто, что,
   объект, было/стало, когда) + просмотр в админке.

## Решения владельца по findings canon-check (2026-12-24)

1. **BL-029 (warning) — подтверждено:** отменить предусловие «админка только после
   миграции модели прав»; в S11025 добавить nullable `granted_by`/`granted_at` у
   `agent_user_roles`; `agent_permissions.columns` оставить CSV и писать/читать
   только существующим кодеком `_normalize_columns` (без новых парсеров);
   зафиксировать в ADR-015 + DECISIONS; остаток BL-029 — отдельно.
2. **CI-гейт рёбер (warning) — подтверждено:** MVP-гейт активации = валидация по
   снимку (колонки и типы) + CHECK `status <> 'active' OR join_operator = '='` в
   S11025; `reviewed_at` и `ci_report` заполнять честно (`deferred: BL-026`);
   FR-7 и ADR-006 §4.2 править тем же коммитом; отступление от полного CI — явный
   ruling в ADR-015.
3. **Актёрская модель (warning) — подтверждено:** `platform_admin` в MVP управляет
   правами и связями всех доменов; `data_owner` — следующий уровень.
   Синхронизировать `prd.md` §2 и `c4-l1-context.md` в S11025.
4. **Единая роль записи control-плоскости (blocker) — подтверждено:** новая роль
   `admin_writer` не вводится (ADR-014 §4.6.1 «никаких дополнительных сервисных
   ролей»); расширяются гранты существующей `registry_writer` (единственная роль
   записи control-плоскости; без DELETE на реестре/заявках; ADR-015 фиксирует
   расширение, тест «DELETE запрещён» остаётся).

## Ветвление и цикл батча

Интеграционная ветка батча `feat-105-admin-panel` создаётся от `milestone/target-arch`
(база `d67ca9f`) и содержит планировочные артефакты; работа ведётся в рабочих ветках
сессий от неё:

1. S11025 работает в `feat-105-admin-foundation` (от `feat-105-admin-panel`); после
   закрытия сессии рабочая ветка мержится в `feat-105-admin-panel` локально.
2. Каждая следующая сессия режет рабочую ветку от обновлённого кончика
   `feat-105-admin-panel` (S11026 → `feat-105-admin-users`, S11027 →
   `feat-105-admin-permissions`, S11028 → `feat-105-admin-catalog`, S11029 →
   `feat-105-admin-relationships`, S11030 → `feat-105-admin-relations-ui`, S11031 →
   `feat-105-admin-e2e`), после закрытия — merge в `feat-105-admin-panel`.
3. После S11031 и gate батча `feat-105-admin-panel` мержится в `milestone/target-arch`
   локально; push/PR в `dev`/`main` — по отдельной команде владельца.
4. `milestone/v5`/`milestone/mvp` не затрагиваются; прямой push/PR в `dev`/`main`
   запрещён (branch hygiene). Push рабочих/интеграционной веток — по команде владельца;
   по умолчанию всё локально.

## Проверка на оверхед (MVP, 2026-12-24)

План — для MVP, не итогового продукта; после проверки на оверхед оставлено
достаточное, но без лишней инфраструктуры:

- **Убрано (было оверхедом для MVP):**
  - `source_versions` в job, второй вид job `refresh_knowledge`, индикатор
    `knowledge_stale`, триггер `settings_version('catalog')` — вместо них **один**
    job `refresh_schema` (полная цепочка `ingest → index-knowledge → sync-graph`) и
    автоматическая постановка refresh после изменений каталога/активации/деактивации
    рёбер (если активного job нет; иначе UI показывает идущий).
  - превью эффективных прав пользователя (`GET /api/admin/users/{id}/rights`) —
    в MVP достаточно матрицы «роль → таблица → колонки» и списка ролей пользователя.
  - серверный `POST /api/admin/proposals/{id}/promote` — в MVP заявка только
    читается и отклоняется (`dismiss` = UPDATE статуса); «создать связь по заявке» —
    предзаполнение формы черновика в UI.
  - отдельный сервис/контейнер админки, отдельный UI-фреймворк, отдельный
    OpenAPI-документ (эндпоинты покрываются тестами и кратким описанием в плане/
    сессии; `agent-api-v1.openapi.yaml` синхронизируется только по публично
    меняющимся частям, если затронуты).
  - настройки агента, глоссарий/few-shot, дашборды наблюдаемости, полный CI-гейт,
    второй уровень админа — уже вне MVP (следующая итерация).
- **Оставлено сознательно (канон/безопасность/цена ошибки):**
  - `agent_admins` + проверка по таблице (не бизнес-роль), `agent_admin_audit_log`,
    расширенные гранты `registry_writer` (без DELETE на реестре/заявках),
    `granted_by/at`, CHECK `join_operator`, общий CSRF-чек, синхрон ADR-015/ER/
    security/prd/c4-l1 в S11025, изолированный одноразовый контейнер и лок синка
    графа для refresh-job, рестарт-пометка `failed`.
- **Упрощение касается warning W-note canon-check** (знания после каталога/рёбер):
  вместо `knowledge_stale` + `refresh_knowledge` — авто-постановка полного refresh
  после мутаций и статус job в UI; зафиксировать в ADR-015, в ARCH-GATE S11025
  проверить, что это достаточный заменитель.

## Цели MVP

Администратор платформы через веб-интерфейс `/admin` (за Envoy, по JWT-cookie
`auth_token`):

- заводит/деактивирует пользователей, сбрасывает пароли (через `auth`);
- назначает бизнес-роли пользователям и ведёт матрицу «роль → таблица → колонки»
  с проверкой по каталогу и снимку схемы;
- видит таблицы бизнес-схемы из снимка с колонками/типами/комментариями, ведёт
  метаданные каталога (`display_name`, `description`, `aliases`), добавляет
  таблицы в каталог и убирает из него; видит статус свежести снимка и знаний,
  запускает обновление схемы/знаний/графа кнопкой;
- ведёт реестр бизнес-связей (`agent_relationships`): черновики, активация с
  валидацией, вывод из эксплуатации через `replaced_by`, разбор очереди
  `agent_edge_proposals`;
- все изменения фиксируются в `agent_admin_audit_log`.

**Инварианты, которые не ослабляются:**

- Администратор не является бизнес-пользователем: не появляется в
  `agent_user_roles`/`agent_permissions` автоматически; мир агента для него пуст,
  пока явно не назначена бизнес-роль.
- Права по-прежнему живут в `agent_permissions`/`agent_user_roles`, изменение
  действует со следующего запроса через триггеры `settings_version` (NFR-5).
- Реестр связей остаётся единственным SoT (`agent_relationships`, active-вьюха);
  `graph_version`/`ensure_synced` и freshness-проверки не обходятся.
- Админка не выполняет SQL над business-БД и не меняет бизнес-схему: чтение схемы —
  только через существующие `PgCatalogRevision`/снимок под `agent_ro`/`agent_planner`;
  обновление снимка — только `ingest`.
- `agent_ro`/`agent_planner`/`agent_trace`/`agent_analytics` сохраняют текущие
  границы; `auth`-схема по-прежнему принадлежит `auth_owner`, агентные роли
  грантов на неё не получают; хэши паролей не читаются админ-контуром.
- Секреты/DSN — только через `Settings`/`.env`; в UI/логи/аудит не попадают;
  админ-креды и dev-токен админа **не** публикуются в `.env.example` (только
  пустые значения с комментарием; E2E — через тестовый env/fixture).
- Валидация запросов админки fail-closed: неизвестная таблица/колонка/роль/ребро
  → безопасная ошибка 4xx без частичной записи.
- Новые таблицы/роль-гранты/CHECK — только миграциями Alembic (control-история);
  business-миграции не трогаем.

## Вне скоупа MVP (задел на следующие итерации)

- Динамические настройки агента в БД (`agent_settings`), UI-редактор настроек.
- Редактирование глоссария/few-shot из UI; управление шумовым корпусом.
- Дашборд наблюдаемости/стоимости/eval в `/admin`.
- Полный CI-пайплайн статусов ребра (`ci_report`, измеренный fan-out) — BL-026.
- Второй уровень администратора (`data_owner` с ограничением домена), управление
  списком администраторов из UI (в MVP — миграция/ops + runbook в
  `AGENT-OPERATIONS.md`).
- Полная нормализация модели прав (BL-029): в MVP — только nullable
  `granted_by`/`granted_at`; `columns` остаётся CSV (существующий кодек);
  остаток BL-029 (шумовой корпус, `columns → text[]`, `AgentState` в ER) — отдельно.
- История снимков схемы, мультиисточники, SAP-адаптер.

## Архитектура и точки интеграции

### Идентичность и доступ

- `agent_admins(user_id text PRIMARY KEY, role text NOT NULL DEFAULT 'platform_admin',
  created_by text, created_at timestamptz NOT NULL DEFAULT now())`;
  `CHECK (role IN ('platform_admin'))` в MVP — расширяемо при добавлении уровня.
- Проверка администратора — по строке `agent_admins` для `user_id` из проверенного
  JWT (не по бизнес-ролям и не по заголовкам клиента), чтение на каждый запрос,
  fail-closed при недоступности БД.
- Демо-админ `u_admin` сидируется миграцией (`created_by='migration'`);
  `.env.example` **не** содержит его пароль/токен (пусто + комментарий); для
  локального/E2E-прогона креды задаются в локальном `.env`/тестовом окружении.
  Бизнес-роли `u_admin` не назначаются. Runbook ведения `agent_admins` — в
  `docs/AGENT-OPERATIONS.md`.

### Схема control-БД (новая control-миграция, следующая после `ctrl_0002`)

- `agent_admins` — как выше.
- `agent_admin_audit_log(log_id bigserial PRIMARY KEY, actor_user_id text NOT NULL,
  action text NOT NULL, object_type text NOT NULL, object_id text,
  before jsonb, after jsonb, created_at timestamptz NOT NULL DEFAULT now())`;
  индекс по `created_at DESC`; append-only (гранты без `UPDATE`/`DELETE`).
- `agent_refresh_jobs(job_id bigserial PRIMARY KEY, status text NOT NULL CHECK
  (status IN ('running','done','failed')), steps jsonb NOT NULL DEFAULT '[]',
  error text, started_by text NOT NULL, started_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz)`; частичный уникальный индекс — не более одного
  `running`-job. Один вид задачи — полный `refresh_schema`: `ingest →
  index-knowledge → sync-graph` (все шаги идемпотентны).
- `agent_user_roles` — аддитивно nullable `granted_by text`, `granted_at timestamptz`
  (след выдачи, BL-029; существующие строки остаются NULL).
- `agent_relationships` — CHECK `status <> 'active' OR join_operator = '='`
  (давно обещанное «в ближайшей миграции»: ADR-006 §4.2/BL-050, BL-026).
- **Роль записи:** единая существующая `registry_writer` (расширяем гранты, без
  новой роли; `admin_writer` не вводится):
  - `SELECT, INSERT, UPDATE, DELETE` на `agent_permissions`, `agent_user_roles`,
    `agent_data_sources` (+ `USAGE` sequence при необходимости);
  - `SELECT, INSERT, UPDATE` на `agent_relationships` — **без DELETE**
    (устаревание через `status='deprecated'` + `replaced_by`; правка = INSERT
    новой версии + UPDATE старой в одной транзакции);
  - `SELECT, UPDATE` на `agent_edge_proposals` — без DELETE/INSERT (dismiss =
    UPDATE `status`; заявки создаёт планировщик);
  - `SELECT` на `agent_admins`, `settings_version`;
  - `SELECT, INSERT, UPDATE` на `agent_refresh_jobs` (+ sequence);
  - `SELECT, INSERT` на `agent_admin_audit_log` (+ sequence), без UPDATE/DELETE;
  - снимок схемы читается существующим `PgSchemaSnapshotStore` под `agent_planner`
    (грант `SELECT` уже есть — новый грант не нужен).
- `auth_owner` (сервис `auth`, владелец схемы `auth`): `USAGE ON SCHEMA public` +
  `SELECT` на `agent_admins` (проверка админа для user-admin методов) и `INSERT`
  на `agent_admin_audit_log` (+ sequence) — аудит действий с пользователями в той
  же транзакции; на остальные control-таблицы грантов не добавляем.
  Грант-тесты: allow-list ролей/грантов, `нет USAGE на auth` для новых путей,
  `registry_writer` без DELETE на реестре/заявках, `auth_owner` только два гранта
  сверх своей схемы.
- `Settings`: изменений паролей ролей не требуется (`REGISTRY_WRITER_PASSWORD` уже
  есть); добавляется производное свойство `registry_writer_dsn` (по образцу
  `agent_planner_dsn`/`auth_owner_dsn`), проверка наличия пароля — fail-fast при
  сборке админ-контура; `.env.example`/compose `app-env` синхронизируются только
  при необходимости.
- Миграция аддитивна/идемпотентна; business-история не меняется.

### Слои и модули

- `application/ports`: порты админ-контура (`AdminDirectory`, `AdminAuditLog`,
  `AdminPermissions`, `AdminCatalog`, `AdminRelationships`, `RefreshJobStore` —
  состав уточняется при реализации, без протечки infrastructure в domain).
- `application/services`: сервисы валидации/операций (матрица прав, каталог,
  жизненный цикл рёбер, refresh-координация); доменные VO/валидаторы — в
  `domain/` (без IO).
- `infrastructure/persistence`: PG-адаптеры (control-DSN `registry_writer`), аудит,
  refresh-jobs; `infrastructure/auth/service.py` — админ-методы пользователей
  (argon2id уже там).
- `composition`: сборка админ-контура (`admin_runtime.py` или расширение
  `container.py`) + выделение composition-функций шагов refresh: `ingest` уже
  `composition/schema_ingest.py`; выделяются `index-knowledge` и `sync-graph` из
  существующих `apps/index_knowledge.py` и `apps/sync_graph.py` без изменения
  поведения CLI.
  - Фоновый refresh в `agent-api`: одноразовый `build_container(knowledge_writer=True)`
    со своим LLM/₽-аккумулятором (изоляция от обработки `/ask`), общий лок синка
    графа (чтобы `ensure_synced()`/`sync()` не пересекались с job), writer-канал
    `POSTGRES_DSN` в ingress-процессе декларируется в ADR-015/security §2.1;
    `/readyz` не зависит от job; при рестарте `running`-job помечается `failed`
    (interrupted); параллельный запуск → 409 с `job_id` активного; очередь
    (Valkey/воркер) остаётся этапом B ADR-012.
- `apps`: `agent_api.py` — админ-роутер `/admin/*` (с `prefix_rewrite` из Envoy);
  `frontend.py` + `frontend_admin_view.py` — страницы `/admin`;
  `auth_service.py` — `/auth/admin/users*` (проверка JWT и `agent_admins`).
- `orchestration`/runtime графа не меняются; админ-контур не трогает FSM-маршрут.
- Наблюдаемость: события `admin.*` и `refresh.job.*` (включая 403 не-админу как
  `identity_rejected`) — в `docs/observability.md` тем же коммитом, что код.

### HTTP/UI и Envoy

- `frontend`: страница `/admin` (NiceGUI, без `ui.html`/HTML из данных) с
  разделами: «Пользователи», «Роли и права», «Каталог и схема», «Бизнес-связи»,
  «Журнал действий». Доступ к данным — только через API; чужие ответы/ошибки
  рендерятся текстовыми полями.
- `agent-api` (админ-роутер `/admin/*`): проверка JWT (`AuthProvider`) → проверка
  админа → общий CSRF-чек мутаций (same-origin `Origin == {x-forwarded-proto}://{Host}`,
  `Origin: null` → 403; при отсутствии Origin — `Referer`, нормализованный до
  `scheme://host`; обязательный заголовок `X-Admin-CSRF: 1`; GET/HEAD не требуют;
  cookie `SameSite=Lax/Strict`) → сервис. Ответы 401/403 для не-админа без деталей.
  Общий модуль `apps/admin_common.py` (чистый CSRF-чек + общий админ-гард/ошибки).
  Отказ CSRF — событие `admin.access_denied`; успешная мутация — `admin.mutation`;
  403 не-админу — `identity_rejected` (`reason=admin_required`).
- `auth` (админ-методы): `GET /auth/admin/users`, `POST /auth/admin/users`,
  `POST /auth/admin/users/{user_id}/password`,
  `POST /auth/admin/users/{user_id}/active`; проверка JWT тем же `JwtAuthProvider`
  (публичный ключ из Settings; сборка fail-fast без `auth_jwt_public_key_path`) +
  членство в `agent_admins` (`PgAdminDirectory` под `auth_owner_dsn`, `registry_writer`
  в процесс `auth` не тянется). Для всех cookie-мутаций `/auth/admin/*` — тот же
  CSRF-чек (Origin/Referer + заголовок), тест «чужой Origin → 403». **Последний
  администратор:** деактивация, оставляющая `agent_admins` пустой, → 409 `last_admin`
  (проверка и удаление под `pg_advisory_xact_lock` в той же транзакции; самодеактивация
  допустима, только если остаётся другой админ). Деактивация: `is_active=false`
  **и** снятие строки `agent_admins` (если админ) и всех бизнес-ролей пользователя
  (`agent_user_roles`) с аудитом в той же транзакции (идемпотентная двухшаговая
  компенсация; остаточный JWT без ролей данных не даёт; остаточный срок JWT ≤
  `auth_token_ttl_s` фиксируется в `security.md`). Аудит пишется через общий
  `append_audit(conn, ...)` внутри транзакции (INSERT без `RETURNING` — у
  `auth_owner` нет SELECT на аудит).
- Envoy (`infra/gateway/envoy.yaml`): новые маршруты `/admin` → `frontend`,
  `path_separated_prefix: /api/admin` → `agent_api` (`prefix_rewrite: /admin`),
  `path_separated_prefix: /auth/admin` → `auth`; для `/api/admin` и `/auth/admin` —
  `requires: auth_service` (default-deny сохраняется); новые порты не публикуются;
  заголовки identity клиента по-прежнему стираются; allow-list `test_gateway_config.py`
  обновляется.
- Админ-API (черновой состав; контракт — OpenAPI/тесты при реализации; править
  `docs/api/agent-api-v1.openapi.yaml` или отдельный admin-контракт — тем же
  коммитом, что эндпоинты):
  - `GET /api/admin/whoami`, `GET /api/admin/audit`;
  - права: `GET /api/admin/roles`, `GET/PUT/DELETE /api/admin/permissions` (S11027: `AdminPermissionsService` в `application/services`, порты `AdminPermissions`/`SchemaSnapshotStore`; `GET` с фильтром `role`, `PUT` upsert `{role, table_name, columns}` — CSV через общий кодек `permission_columns.py`, `DELETE /admin/permissions/{role}/{table_name}`; `schema_name='public'`, `table_name`/колонки lowercase; 422/404/503/403; аудит `permission.upsert`/`permission.delete` в транзакции, событие `admin.mutation` с `role`/`table_name`; снимок — `agent_planner`, отсутствие/битый снимок → 503; DELETE не валидируется по каталогу/снимку),
    `GET/POST/DELETE /api/admin/users/{user_id}/roles` (назначение/снятие бизнес-ролей,
    `granted_by`/`granted_at`; `DELETE /api/admin/users/{user_id}/roles` снимает все
    роли одной транзакцией — шаг деактивации; роль валидируется по `agent_permissions`,
    существование `user_id` в `auth` `agent-api` не проверяет — осознанно); порт
    `AdminUserRoles` + адаптер `PgAdminUserRoles` под `registry_writer_dsn`; (превью
    эффективных прав — вне MVP);
  - каталог/схема: `GET /api/admin/catalog`, `PUT /api/admin/catalog/{table}`,
    `POST /api/admin/catalog` (таблица из снимка + `ds_id`/`protocol`/метаданные),
    `DELETE /api/admin/catalog/{table}`, `GET /api/admin/schema/status` (снимок vs
    живой fingerprint + статус последнего refresh-job);
  - refresh: `POST /api/admin/refresh` (полная цепочка), `GET /api/admin/refresh/jobs`,
    `GET /api/admin/refresh/jobs/{job_id}`;
  - связи: `GET/POST /api/admin/relationships`,
    `PUT /api/admin/relationships/{edge_id}`,
    `POST /api/admin/relationships/{edge_id}/activate`,
    `POST /api/admin/relationships/{edge_id}/deprecate`,
    `GET /api/admin/proposals`, `POST /api/admin/proposals/{id}/dismiss`
    («создать связь по заявке» — предзаполнение формы в UI).
  - изменения каталога и активация/деактивация рёбер автоматически ставят
    refresh-job **в той же транзакции**, что и мутацию: если активного job нет —
    INSERT нового `running`-job; если активный есть — `rerun_requested=true` на нём
    (после завершения ставится следующий прогон; без lost update — W1 delta
    canon-check 2026-12-24) — знания и граф догоняют без ручной рутины.
- Валидация:
  - права: `table_name` ∈ `agent_data_sources` и ∈ снимок; колонки ∈ снимок
    (для `*` — существующая семантика; именованные — строго из снимка);
    роль/table_name — bare-идентификаторы ограниченной длины (`table_name`/колонки
    lowercase); запись CSV — через существующий кодек (`_normalize_columns`,
    вынесен в `permission_columns.py`), без новых парсеров; ошибка кодека → 422;
    неизвестная таблица/колонка → 422 без записи; снимок отсутствует/бит/недоступен
    → 503 `admin_unavailable` (не 422); `schema_name='public'`; DELETE не проверяет
    каталог/снимок;
  - каталог: добавить можно только таблицу из снимка (с обязательными
    `ds_id`/`protocol`, дефолты бизнес-источника); удалить — нельзя, пока на
    таблицу ссылаются `agent_permissions` или `agent_relationships` (409 с
    причиной); изменение описаний/алиасов — с аудитом и постановкой refresh;
  - связи: таблицы ∈ каталог (и снимок), колонки ∈ снимок; `join_operator='='`
    (контракт v1 + CHECK), `join_type ∈ {inner,left}`, `cardinality` из
    допустимого контракта, `weight > 0`, `edge_id` уникален и валиден; активация —
    только после валидации; `draft → active → deprecated`; правка активного
    ребра — INSERT новой версии (`version+1`) + UPDATE старой (`deprecated`,
    `replaced_by`) в одной транзакции, без DELETE; при активации заполнять
    `reviewed_at`, `ci_report` честно (`{"deferred":"BL-026"}`);
  - после изменения каталога/активации/деактивации рёбер ставится refresh-job;
    `GraphSyncRunner.ensure_synced` остаётся страховкой.
- Фоновая задача refresh: запускается в процессе `agent-api` (один процесс/один
  worker по ADR-012) в изолированном одноразовом контейнере; шаги с сохранением
  статусов в `steps`; ошибки — сокращённым безопасным текстом; при рестарте
  `running`-job → `failed` (interrupted); общий лок синка графа.

## Сессии батча

| Сессия | Тема | Зависит от | Оценка | Результат / самопроверка |
|---|---|---|---|---|
| S11025 | Фундамент админ-контура: ADR-015, миграция, гранты, доступ, аудит, каркас API/UI | S11024 (закрыта); рабочая ветка `feat-105-admin-foundation` от `feat-105-admin-panel` | 1.5 | **Тем же коммитом с миграцией:** ADR-015 (роль platform_admin, `agent_admins`, канал записи `registry_writer` с расширенными грантами, аудит, отступления от ADR-006/012/014, суперсессии) + `er-data-model.md` + `security.md` §2/§5 + `prd.md` §2 (актёр) + `c4-l1-context.md` + `observability.md` (события). Control-миграция (`agent_admins`, `agent_admin_audit_log`, `agent_refresh_jobs`, `granted_by/at`, CHECK `join_operator`, гранты `registry_writer`/`auth_owner`), `registry_writer_dsn`, `AdminDirectory`/`AdminAuditLog` + PG-адаптеры, `whoami`/аудит, `/admin` каркас, Envoy-маршруты; грантовые/миграционные тесты, 401/403/200; `make check` |
| S11026 | Пользователи через `auth` и привязка ролей | S11025 | 1.5 | Админ-методы `auth` (создать/деактивировать/сбросить пароль/список) с JWT+`agent_admins`, CSRF и аудитом; деактивация админа удаляет `agent_admins` (грант `DELETE` `auth_owner` новой `ctrl_0004`) и запрещает деактивацию последнего админа (`last_admin` 409); `agent-api` — `GET /admin/roles` и привязка бизнес-ролей пользователям (`granted_by/at`, валидация роли по `agent_permissions`, collection DELETE); UI «Пользователи» (создание, роли, деактивация со снятием ролей, сброс пароля); тесты (unit/integration/e2e) |
| S11027 | Роли и матрица прав | S11026 | 1.0 | `GET/PUT/DELETE /admin/permissions`; валидация таблиц/колонок по каталогу/снимку через существующий CSV-кодек (вынесен в `permission_columns.py`, round-trip; lowercase, `schema_name='public'`); `AdminPermissionsService` + порты `AdminPermissions`/`SchemaSnapshotStore` (снимок — `agent_planner`, 503 при отсутствии/битом снимке); `updated_by`/аудит `permission.upsert`/`permission.delete` в той же транзакции; событие `admin.mutation`; UI «Роли и права» (текстовые поля table/columns, выбор таблицы — S11028); `settings_version('permissions')` и следующий запрос; тесты |
| S11028 | Каталог, схема, свежесть и refresh-задача | S11027 | 1.5 | Каталог: список таблиц из снимка, CRUD метаданных (`ds_id`/`protocol`/aliases), добавление/удаление с защитой ссылок; статус свежести (снимок vs живой fingerprint) и статус последнего refresh-job; `agent_refresh_jobs` + фоновый запуск единого `refresh_schema` (изолированный контейнер, общий лок синка, один job, рестарт); UI «Каталог и схема» с кнопкой/статусом; тесты с фейковыми шагами + реальный ingest |
| S11029 | Реестр связей: API и жизненный цикл | S11028 | 1.5 | Доменные правила валидации, порт `AdminRelationships` + PG-адаптер, `GET/POST/PUT /admin/relationships`, `activate`/`deprecate`; `draft/active/deprecated` + `replaced_by` (новая версия + UPDATE старой в одной транзакции, без DELETE), `reviewed_at`/`ci_report` (`deferred: BL-026`), CHECK `join_operator='='`; авто-постановка refresh; аудит; тесты |
| S11030 | Экран бизнес-связей и очередь заявок | S11029 | 1.0 | `GET /admin/proposals`, `POST /admin/proposals/{id}/dismiss` (UPDATE status, без DELETE); UI «Бизнес-связи» (список/фильтры, форма черновика/новой версии, активация/деактивация, статус авто-refresh); UI заявок (dismiss, «создать по заявке» — предзаполнение формы); тесты |
| S11031 | E2E, канон, ревью и закрытие `feat-105` | S11030 | 1.0 | E2E через Envoy (`/admin`): вход `u_admin` из тестового env, пользователь/права/каталог/связи/refresh/аудит; non-admin 403 и чужой Origin 403; проверка «права — со следующего запроса», «связи — после sync/refresh»; финальные факты-синки (`ARCHITECTURE.md`, `c4-l2`, `sequence-web-entry.md`, `RISKS.md`, `DECISIONS.md`, закрытие/обновление BL-054/BL-029/BL-026, `feature_list.json`, `solution/sessions.md`, `progress.md`); `code-reviewer`; `make verify-feature F=feat-105`; merge ветки в `milestone/target-arch` |

**Правило синхронизации канона:** ADR-015, ER, security, prd §2, c4-l1 и
observability-события обновляются **в S11025 тем же коммитом, что миграция/код**
(blocker canon-check закрыт); в S11031 — только факты/отчёты/оставшиеся доки.

**Gate батча:** все сессии закрыты; `make check` зелёный; E2E через Envoy
подтверждает все сценарии MVP; non-admin не имеет доступа к админ-API/страницам;
CSRF-чек на обеих группах мутаций; секреты не утекают в логи/аудит/`.env.example`;
миграции/гранты идемпотентны; `code-reviewer` пройден; канон синхронизирован;
release PR — отдельно по команде владельца.

## Критерии приёмки фичи `feat-105`

- Миграция control-плоскости создаёт `agent_admins`, `agent_admin_audit_log`,
  `agent_refresh_jobs` (`rerun_requested`), nullable `granted_by/at` у
  `agent_user_roles`, CHECK `join_operator` и append-only триггер аудита;
  `registry_writer` расширен минимальными грантами (без DELETE на
  реестре/заявках/аудите, `agent_edge_proposals` без INSERT); `auth_owner` получает
  только USAGE public + `SELECT` на `agent_admins` + `DELETE` на `agent_admins`
  (точечный грант S11026 для удаления при деактивации админа) + `INSERT` на
  `agent_admin_audit_log`;
  business-миграции/бизнес-БД не меняются; ADR-015+ER+security+prd/c4-l1 — тем же
  коммитом.
- Не-админ получает 401/403 на `/admin/*`, `/api/admin/*`, `/auth/admin/*`; чужой
  Origin на мутациях → 403; админ входит под `u_admin` (из тестового/локального
  env) и видит разделы `/admin`.
- Создание/деактивация пользователя (с снятием ролей) и сброс пароля работают через
  `auth`; пароли/хэши не возвращаются в API/UI/аудит; остаточный JWT без ролей
  данных не даёт (residual ≤ TTL зафиксирован в security).
- Матрица прав валидирует таблицы/колонки по каталогу/снимку; CSV-формат — только
  существующий кодек; изменение прав действует со следующего запроса агента
  (`settings_version`), без рестарта; `granted_by/at` заполняются.
- Каталог показывает таблицы/колонки снимка; изменение метаданных сохраняется и
  доступно агенту (EntityResolver); удаление таблицы при ссылках запрещено;
  статус свежести отражает `revision_hash` vs живой fingerprint и статус refresh-job.
- Refresh-задача (единая полная цепочка) запускается из UI и автоматически после
  изменений каталога/активации/деактивации рёбер, выполняет шаги в изолированном
  контейнере, статус/ошибка видны, параллельный запуск заблокирован, прерывание
  при рестарте честно фиксируется, readyz не зависит от job.
- Реестр связей: создание черновика, валидация, активация (CHECK/validation,
  `reviewed_at`, `ci_report.deferred=BL-026`), вывод через `replaced_by` (новая
  версия + UPDATE старой, без DELETE); active-вьюха/планировщик видят только
  `active`; заявки обрабатываются (dismiss = UPDATE).
- Все мутации админки имеют запись в `agent_admin_audit_log` (кто/что/объект/было/стало);
  `registry_writer` не может UPDATE/DELETE аудит; UI показывает журнал; события
  `admin.*`/`refresh.job.*` — в `observability.md`.
- `make check` зелёный; unit + integration (реальные split-БД) + e2e; `code-reviewer`
  пройден; `make verify-feature F=feat-105`; канон/доки/ER синхронизированы.

## Canon-check архитектора (2026-12-24)

**Verdict:** `violations` — 2 blocker (синхронизация ER/ADR/security отложена на
на финальную сессию вопреки «docs в том же коммите»; `admin_writer` получает DELETE в реестре и
дублирует `registry_writer`), 8 warning. Все findings внесены в план; 4 пункта
подтверждены владельцем 2026-12-24 (см. «Решения владельца по findings canon-check»).

**Blockers (внесены в план):**

- **B1 — docs в том же коммите, что миграция.** ADR-015, ER, `security.md` §2/§5,
  `prd.md` §2, `c4-l1-context.md`, `observability.md` переносятся в S11025 (тем же
  коммитом с миграцией); в S11031 — только факты/отчёты. Исправлено в сессии
  S11025/правиле синхронизации.
- **B2 — DELETE в реестре и дубль роли.** `admin_writer` не вводится; гранты
  расширяются существующей `registry_writer`; DELETE убран у
  `agent_relationships`/`agent_edge_proposals` (устаревание = `deprecated` +
  `replaced_by`; dismiss = UPDATE status; правка = INSERT новой версии + UPDATE
  старой). ADR-015 фиксирует расширение роли; тест «DELETE запрещён» остаётся.

**Warnings (внесены в план):**

- **W1 — BL-029:** nullable `granted_by`/`granted_at` добавляются в S11025; CSV
  через существующий `_normalize_columns`; решение — в ADR-015/DECISIONS, BL-029
  закрывается в части прав/следа, остаток остаётся отдельным.
- **W2 — актёрская модель:** `platform_admin` ведёт права/связи всех доменов;
  отражается в ADR-015, `prd.md` §2, `c4-l1-context.md`.
- **W3 — фоновая refresh-задача:** изолированный одноразовый контейнер со своим
  LLM/₽, общий лок синка графа, writer-канал `POSTGRES_DSN` декларирован,
  `/readyz` независим, рестарт → `failed`, partial unique index; суперсессия
  ADR-014 §4.6.1(5), ADR-012 §3.1(4)/§3.4, security §2.1 — в ADR-015.
- **W4 — CI-гейт рёбер:** MVP-гейт = валидация по снимку + CHECK
  `status <> 'active' OR join_operator = '='` в S11025; `reviewed_at`/`ci_report`
  заполняются честно (`deferred: BL-026`); FR-7 и ADR-006 §4.2 — тем же коммитом.
- **W5 — деактивация:** `is_active=false` + снятие всех бизнес-ролей с аудитом;
  деактивация последнего администратора запрещена (409 `last_admin` под
  `pg_advisory_xact_lock`); для администратора (`agent_admins`) деактивация в той же операции (транзакция +
  аудит) удаляет его строку `agent_admins` — новая control-миграция S11026 даёт
  `auth_owner` точечный `DELETE ON agent_admins` (обновить грант-тест; прочие
  гранты не расширяются), регрессия — старый валидный JWT деактивированного
  админа получает 403; остаточный JWT ≤ TTL фиксируется в security; права без
  ролей — пустые с следующего запроса.
- **W6 — CSRF:** общий чек (Origin + обязательный заголовок) для всех cookie-мутаций
  `/api/admin/*` и `/auth/admin/*`; тест чужого Origin → 403; правило в security §2.
- **W7 — креды в `.env.example`:** не публикуем пароль/токен админа (пусто +
  комментарий), dev-токен админа не вводим; E2E — тестовый env/fixture.
- **W8 — список синхронизации:** добавлены `docs/api/agent-api-v1.openapi.yaml`,
  `c4-l1-context.md`, `sequence-web-entry.md`, `RISKS.md` (компрометация
  админ-контура), `DECISIONS.md` (8 решений + D-запись), закрытие/обновление
  BL-054/BL-029/BL-026, allow-list `test_gateway_config.py`.

**Notes (учтены):** `agent_schema_snapshot` читается под `agent_planner` (новый
грант не нужен); `auth_owner` нужен `USAGE ON SCHEMA public`; грант-тесты
расширены на `registry_writer`/`auth_owner`; роутер `/admin/*` + Envoy
`path_separated_prefix`/`prefix_rewrite` зафиксированы; замена ребра —
INSERT новой + UPDATE старой в одной транзакции; `ds_id`/`protocol` при добавлении
в каталог; `ingest` уже composition-функция (выделяются только index-knowledge и
sync-graph); таблица аудита переименована в `agent_admin_audit_log`; события
`admin.*`/`refresh.job.*` (+403 `identity_rejected`) — в `observability.md`;
`knowledge_stale` + job `refresh_knowledge` — минимальный ответ на вопрос №7
(упрощено после проверки на оверхед 2026-12-24: единый полный `refresh_schema` +
авто-постановка после мутаций вместо `knowledge_stale`/`refresh_knowledge`;
зафиксировать в ADR-015 и проверить в ARCH-GATE S11025);
runbook `agent_admins` — в `AGENT-OPERATIONS.md`.

**Вердикты по вопросам канону:** 1) `agent_admins` vs auth — compliant; 2) гранты
`auth_owner` — допустимы при двух грантах + суперсессии security/ADR-012; 3)
`registry_writer` — DDL нет, split не ослабляет (после B2); 4) BL-029 — не блокер
при W1; 5) draft→active без CI — допустимо только явным ruling (W4); 6) фоновая
задача в agent-api — допустима при W3; 7) каталог/знания — недостаточно кнопки,
нужен `knowledge_stale` + `refresh_knowledge` (упрощено: авто-refresh); 8)
Envoy/CSRF — allow-list не ломается (точечный `/auth/admin`), CSRF обязателен;
9) ADR-015 нужен до первого код-коммита; 10) исходная разбивка S11025–S11029 корректна (после проверки на оверхед S11026 и S11028 разбиты на S11026–S11031, зависимости сохранены),
ADR/ER/security перенесены в S11025.
