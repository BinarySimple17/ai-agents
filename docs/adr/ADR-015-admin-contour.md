# ADR-015: Админ-контур управления агентом (веб-админка)

- **Статус:** Принято v1.0 (2026-12-24 — S11025, батч S11025–S11031; план
  [2026-12-24-agent-admin-panel.md](../plans/2026-12-24-agent-admin-panel.md);
  решения владельца 2026-12-24; canon-check 2026-12-24 — verdict `violations`
  (2 blocker + 8 warning), findings закрыты/решения внесены в план; delta
  canon-check 2026-12-24 после упрощения — verdict `violations` (0 blocker,
  3 warning + 3 note), findings закрыты в ADR/миграции до коммита; упрощение
  после проверки на оверхед 2026-12-24 — см. §4 п.7); v1.1 (2026-12-24 — S11026:
  `auth_owner` точечный `DELETE` на `agent_admins` (`ctrl_0004`), деактивация
  администратора в транзакции с аудитом, защита последнего активного админа
  (`last_admin` 409 под `pg_advisory_xact_lock`), точное правило CSRF/Origin,
  общий `append_audit(conn, ...)`, события `admin.mutation`/`admin.access_denied`;
  D-086); v1.2 (2026-12-25 — S11032: §4 п.6 — `is_admin` в `/auth/admin/users`, UI-гард
  последнего активного админа и остаточный риск гонки; §4 п.8/§5 — принятое окно
  replace (BL-122, канон MVP без изменения семантики); D-092)
- **Дата:** 2026-12-24
- **Контекст принятия:** права и реестр связей сейчас редактируются вручную в БД
  ролью `registry_writer`, пользователи заводятся через `AUTH_DEMO_USERS`/сид
  сервиса `auth`, аудита административных действий нет, свежесть снимка/знаний/графа
  видна только по CLI-цепочке `make refresh-schema`. Нужен веб-контур управления:
  пользователи, роли/права, каталог/схема, бизнес-связи, аудит — без обхода
  существующих границ безопасности (ADR-005/006/012/013/014), без нового сервиса
  на MVP и с заделом на вынос в отдельный сервис.
- **Связанные документы:** [ADR-005](ADR-005-rbac-as-data.md) (права как данные,
  рубежи, AuthProvider, cookie-JWT), [ADR-006](ADR-006-relationship-semantics.md)
  (реестр связей, жизненный цикл, `join_operator='='`),
  [ADR-011](ADR-011-external-sap-datasource.md) (каталог `agent_data_sources`),
  [ADR-012](ADR-012-topology-entry-sync-api.md) (топология входа, Envoy, этап B
  очереди), [ADR-013](ADR-013-db-separation.md) (split control/business),
  [ADR-014](ADR-014-fsm-react-solve-loop.md) (целевой runtime, §4.6.1(5)),
  [security.md](../security.md), [prd.md](../prd.md),
  [er-data-model.md](../diagrams/er-data-model.md),
  [observability.md](../observability.md),
  [AGENT-OPERATIONS.md](../AGENT-OPERATIONS.md)

---

## 1. Контекст

Владелец данных и администратор платформы (prd §2) сегодня работают с настройками
агента только SQL-ом/CLI: нет единого входа к пользователям, матрице прав,
каталогу таблиц, реестру связей и журналу действий. При этом инварианты продукта
жёсткие:

1. **Права — данные, не гранты:** `agent_permissions`/`agent_user_roles` — SoT мира
   агента (ADR-005); изменение действует со следующего запроса через триггеры
   `settings_version` (NFR-5), без рестарта.
2. **Реестр связей — единственный SoT** (ADR-006): агент читает только
   `agent_relationships_active`; `graph_version`/`ensure_synced` не обходятся;
   `join_operator` — контракт v1, только `'='` (BL-050(c)).
3. **Бизнес-БД и бизнес-схема не меняются** админкой; чтение схемы — только
   существующий снимок/`PgCatalogRevision` под `agent_ro`/`agent_planner`
   (ADR-013, ADR-014).
4. **Topologia входа (ADR-012):** наружу публикуется только Envoy; identity —
   cookie-JWT сервиса `auth` (`JwtAuthProvider`), заголовки identity клиента
   стираются; `/auth/*` целиком наружу не открывается.
5. **Единая роль записи control-плоскости:** `registry_writer` (ADR-014 §4.6.1
   «никаких дополнительных сервисных ролей»); схемы `auth` по-прежнему владеет
   `auth_owner`, агентные роли грантов на неё не получают.
6. **Фоновая работа:** `agent-api` — один процесс/один worker (ADR-012); тяжёлая
   цепочка обновления `ingest → index-knowledge → sync-graph` — `make
   refresh-schema` (ADR-014 v1.1); очередь Valkey/воркер — этап B ADR-012.

Решения владельца 2026-12-24 (8 пунктов): администратор — отдельная сущность
(1 уровень, задел на `data_owner`); размещение в существующих сервисах; настройки
агента — следующая итерация; MVP = пользователи/роли/права + каталог/схема +
связи + аудит; пользователи — полное управление через `auth`; обновление схемы —
фоновая задача со статусом; связи — CRUD + `draft/active/deprecated` без CI-движка;
аудит — отдельная append-only таблица.

## 2. Сравнение по осям

| Ось | A: отдельный сервис админки | B: раздел в существующих сервисах ✅ | C: прямые правки БД/CLI |
|---|---|---|---|
| Стоимость/срок MVP | новый контейнер, деплой, вход, UI-стек | 0 новых сервисов; роутер + страница | 0 кода |
| Безопасность | дублирует вход/CSRF/JWT | общие `auth`/Envoy/`JwtAuthProvider`/CSRF | нет аудита/контроля, ошибки оператора |
| Границы | изоляция, но лишняя поверхность | модули изолированы, вынос позже без переделки | нет границ |
| Аудит/валидация | нужно строить | общий порт/адаптер, запись в той же транзакции | отсутствует |
| Вердикт | отвергнут на MVP (оверхед) | **принят** | отвергнут (нет контроля/аудита) |

| Ось (актёр) | A: бизнес-роль в `agent_permissions` | B: `agent_admins` ✅ |
|---|---|---|
| Мир агента | админ автоматически видит данные домена | мир агента пуст, пока явно не назначена бизнес-роль |
| Разделение обязанностей | смешение «доступ к данным» и «управление» | `platform_admin` — управление, не данные |
| Расширяемость | роли уже привязаны к таблицам | `role`/`scope` — задел на `data_owner` |

| Ось (канал записи) | A: новая роль `admin_writer` | B: расширение `registry_writer` ✅ |
|---|---|---|
| Число сервисных ролей | +1 (нарушает ADR-014 §4.6.1) | сохраняется 5 control-ролей |
| Принцип наименьших прав | можно дать уже | ровно нужные гранты, без DELETE на реестре/заявках/аудите |
| Вердикт | отвергнут (дубль роли, blocker canon-check B2) | **принят** |

| Ось (обновление схемы/знаний) | A: ручная цепочка `make refresh-schema` | B: отдельные `knowledge_stale`/`refresh_knowledge` | C: единый full job + авто-постановка ✅ |
|---|---|---|---|
| Актуальность знаний | зависит от оператора | индикатор + отдельный job | авто-постановка после мутаций каталога/рёбер, статус в UI |
| Сложность | 0 | 2 вида job, индикатор, триггер `settings_version('catalog')` | 1 вид job (`refresh_schema`, все шаги идемпотентны) |
| Вердикт | не закрывает UX | оверхед для MVP (см. §4 п.7) | **принят** (упрощение после проверки на оверхед) |

## 3. Варианты

- **A (принят):** админ-контур в существующих сервисах — страница `/admin` в
  `frontend`, роутер `/admin/*` в `agent-api`, `/auth/admin/users*` в `auth`,
  маршруты Envoy; актёр `platform_admin` в `agent_admins`; запись — расширенная
  `registry_writer`; аудит — `agent_admin_audit_log`; фоновая refresh-задача в
  `agent-api`.
- **B (отвергнут):** отдельный сервис админки — лишний контейнер/вход/UI-стек,
  дублирование CSRF/identity, оверхед для MVP; задел на вынос оставлен модулями
  (порты `Admin*`, отдельный роутер, `composition/admin_runtime.py`).
- **C (отвергнут):** прямой SQL/CLI — нет валидации по снимку, аудита и контроля
  прав; остаётся аварийным каналом ops (runbook `agent_admins`).

## 4. Решение

1. **Актёр — `platform_admin`, отдельная сущность.**
   `agent_admins(user_id PK, role NOT NULL DEFAULT 'platform_admin' CHECK (role IN
   ('platform_admin')), created_by, created_at)` в control-БД; членство проверяется
   на каждый админ-запрос по verified `user_id` (JWT/cookie через `AuthProvider`),
   не по бизнес-ролям и не по заголовкам клиента; недоступность БД — fail-closed.
   Демо-админ `u_admin` сидируется миграцией (`created_by='migration'`), бизнес-роли
   ему не назначаются — его мир агента пуст. `data_owner` с ограничением домена —
   следующий уровень (поле `role`/`scope` — задел); управление списком админов из
   UI вне MVP (runbook — `docs/AGENT-OPERATIONS.md`). Креды `u_admin` — только
   локальный/тестовый env; в `.env.example` — пусто/комментарий.

2. **Размещение — существующие сервисы + Envoy.**
   `frontend`: `@ui.page("/admin")` (проверка входа как у `/`, неавторизованный →
   `/login`; доступ к данным — только через API, текст NiceGUI без HTML/`innerHTML`);
   `agent-api`: админ-роутер `/admin/*` (внутри — `/admin/whoami`, `/admin/audit`,
   далее права/каталог/refresh/связи); `auth`: `/auth/admin/users*` (создание/
   деактивация/сброс пароля/список). Envoy: `/admin` → `frontend`;
   `path_separated_prefix: /api/admin` → `agent_api` с `prefix_rewrite: /admin`;
   `path_separated_prefix: /auth/admin` → `auth`; оба API-маршрута —
   `requires: auth_service` (default-deny сохраняется), новые порты не
   публикуются, identity-заголовки клиента стираются, allow-list
   `test_gateway_config.py` расширяется. Модули изолированы (порты/адаптеры/
   `composition/admin_runtime.py`), вынос в отдельный сервис позже — без переделки.

3. **Единый CSRF/Origin-чек cookie-мутаций.**
   Все мутации `/api/admin/*` и `/auth/admin/*` проходят общий чек (модуль
   `apps/admin_common.py`): `Origin == {x-forwarded-proto}://{Host}` (Envoy не
   переписывает `Host`; `Origin: null` → 403), при отсутствии `Origin` — `Referer`,
   нормализованный до `scheme://host`; нет обоих источников или обязательного
   заголовка `X-Admin-CSRF: 1` → 403. GET/HEAD чек не требуют; cookie — `HttpOnly`,
   `SameSite=Lax` (Secure за TLS). Отказ CSRF пишет событие `admin.access_denied`
   (403), каждая успешная мутация — `admin.mutation`. Ответы не-админу — 401/403
   без деталей (существование объекта не раскрывается); 403 не-админу на
   админ-маршрутах пишется событием `identity_rejected` (`reason=admin_required`,
   `user_id`, `path`) — без деталей объекта и без раскрытия прав (в `auth` тоже).

4. **Канал записи — расширение `registry_writer` (без `admin_writer`).**
   Новая роль не вводится. Миграция `ctrl_0003_admin_contour` выдаёт:
   - `registry_writer`: `SELECT, INSERT, UPDATE, DELETE` на `agent_permissions`,
     `agent_user_roles`, `agent_data_sources`; `SELECT, INSERT, UPDATE` на
     `agent_relationships` (**без DELETE** — устаревание через
     `status='deprecated'` + `replaced_by`, правка ребра = INSERT новой версии
     (`version+1`) + UPDATE старой в одной транзакции); `SELECT, UPDATE` на
     `agent_edge_proposals` (**без DELETE и без INSERT** — заявки создаёт
     планировщик; `INSERT` из baseline-гранта `ctrl_0001` отзывается в
     `ctrl_0003`, downgrade возвращает baseline-грант); `SELECT` на
     `agent_admins`, `settings_version`; `SELECT, INSERT, UPDATE` на
     `agent_refresh_jobs` (+ `USAGE` последовательности); `SELECT, INSERT` на
     `agent_admin_audit_log` (+ `USAGE` последовательности), без UPDATE/DELETE.
   - `auth_owner` (владелец схемы `auth`): ровно `USAGE ON SCHEMA public` +
     `SELECT` на `agent_admins` + `DELETE` на `agent_admins` (точечный грант
     `ctrl_0004`, S11026 — удаление строки при деактивации администратора, п.6) +
     `INSERT` на `agent_admin_audit_log` (+ `USAGE` его последовательности) — для
     админ-методов пользователей и аудита в той же транзакции; на остальные
     control-таблицы грантов нет (`INSERT`/`UPDATE` на `agent_admins` не выданы);
     `USAGE` на `auth` у `registry_writer` и прочих агентных ролей по-прежнему
     нет.
   - `Settings.registry_writer_dsn` — производное свойство (как
     `agent_planner_dsn`/`auth_owner_dsn`); пустой пароль — fail-fast при сборке
     админ-контура. Снимок схемы читается существующим `PgSchemaSnapshotStore`
     (`agent_planner`), новых грантов не требует.

5. **Аудит — append-only `agent_admin_audit_log`.**
   `(log_id bigserial PK, actor_user_id NOT NULL, action NOT NULL, object_type
   NOT NULL, object_id, before jsonb, after jsonb, created_at DEFAULT now())`,
   индекс `(created_at DESC)`. Каждая мутация админки пишет запись (кто/что/объект/
   было/стало) в той же операции; секреты, пароли/хэши, DSN и сырые ответы БД в
   аудит не попадают. Запись — общим `append_audit(conn, ...)` в транзакции самой
   мутации (без `RETURNING`: у `auth_owner` нет `SELECT` на аудит; standalone
   `record()`/`record_audit` вне транзакции мутаций не применяются). Просмотр — `GET /admin/audit` (только админ, последние
   записи с лимитом) и раздел «Журнал действий» в UI. Append-only обеспечивается
   грантами **и** триггером `agent_admin_audit_log_append_only` (`BEFORE UPDATE OR
   DELETE` → исключение): у ingress-процесса `agent-api` есть сервисный
   `POSTGRES_DSN` (владелец таблицы), гранты его не останавливают. UPDATE/DELETE
   на таблице отсутствуют у обеих ролей; `agent_trace`/`agent_planner`/
   `agent_analytics` и `agent_ro` её не видят.

6. **Деактивация пользователя — двухшаговая компенсация (безопасный порядок).**
   Сначала снимаются все бизнес-роли пользователя из `agent_user_roles` (с
   аудитом), затем в `auth` выставляется `is_active=false` (идемпотентно, повтор
   безопасен). Порядок выбран так, чтобы при сбое второго шага остаточный JWT
   (действует не дольше `auth_token_ttl_s` — 8 ч по умолчанию) уже не имел ролей
   и данных; права без ролей — пустые со следующего запроса через
   `settings_version`; данные без ролей недоступны (deny-by-default). Правило
   фиксируется в `security.md` §2. **Деактивация администратора:** `JwtAuthProvider`
   стателесс (проверяет подпись/срок, не `auth_users`), а гард админ-контура
   проверяет только `agent_admins` — поэтому деактивация администратора обязана
   **удалять строку `agent_admins`** (иначе остаточный JWT сохранял бы админ-доступ
   до `auth_token_ttl_s`) в той же транзакции с аудитом; механизм — точечный
   `GRANT DELETE ON agent_admins TO auth_owner` миграцией `ctrl_0004` (S11026,
   см. п.4), удаление и при снятии админ-прав. **Защита последнего активного
   администратора:** деактивация, после которой не остаётся ни одного активного
   администратора, отклоняется 409 `last_admin`; проверка и удаление строки
   `agent_admins` выполняются в одной транзакции под `pg_advisory_xact_lock`
   (самодеактивация допустима, только если остаётся другой активный админ).
   Регрессионный тест: деактивированный администратор со старым валидным JWT
   получает 403 (`identity_rejected`, `reason=admin_required`). **Синхронизация UI/API
   (S11032, BL-118):** `GET /auth/admin/users` отдаёт `is_admin`; UI блокирует
   деактивацию последнего активного администратора до шага снятия ролей; при
   устаревшем списке/гонке шаг 2 возвращает 409 `last_admin` (роли уже сняты —
   остаточный риск задокументирован в `security.md` §2, данные перезагружаются).

7. **Refresh-задача — единый full `refresh_schema` + авто-постановка (ruling
   по упрощению после проверки на оверхед).**
   `agent_refresh_jobs(job_id bigserial PK, status CHECK IN
   ('running','done','failed'), steps jsonb DEFAULT '[]', error, started_by,
   started_at, finished_at, rerun_requested boolean NOT NULL DEFAULT false)` +
   частичный уникальный индекс «не более одного `running`-job». Один вид задачи —
   полная идемпотентная цепочка
   `ingest → index-knowledge → sync-graph` (`make refresh-schema`, ADR-014 v1.1);
   шаги — composition-функции (`ingest` уже `composition/schema_ingest.py`,
   выделяются `index-knowledge` и `sync-graph` без изменения поведения CLI).
   Запуск — в процессе `agent-api` (один worker, ADR-012) в изолированном
   одноразовом контейнере `build_container(knowledge_writer=True)` со своим
   LLM/₽-аккумулятором; общий лок синка графа (чтобы `ensure_synced()`/`sync()` не
   пересекались с job); writer-канал `POSTGRES_DSN` в ingress-процессе
   декларируется здесь и в `security.md` §2.1; `/readyz` от job не зависит;
   параллельный запуск → 409 с `job_id` активного; при рестарте `running`-job
   помечается `failed` (interrupted); ошибки — сокращённым безопасным текстом.
   **Авто-постановка (без lost update, инварианты W1 delta canon-check):**
   изменение каталога (метаданные/добавление/удаление) и активация/деактивация
   рёбер выполняют постановку **в той же транзакции**, что и мутацию:
   - активного job нет → `INSERT` нового `running`-job в транзакции мутации;
   - активный (`running`) job есть → на нём выставляется `rerun_requested=true` в
     транзакции мутации (мутация, закоммиченная после того как идущий job прочитал
     каталог/реестр, не теряется); после завершения job с `rerun_requested=true`
     ставится следующий прогон (флаг сбрасывается, новый `running`-job);
   - ручной запуск при активном job → 409 с `job_id` активного; UI показывает
     идущий job и статус последнего (`running`/`done`/`failed`, шаги).
   **Два уровня свежести:** SoT (права, каталог, реестр и существующие триггеры
   `settings_version`) действует со следующего запроса агента; производные
   (pgvector-знания, Neo4j) догоняются единственным job (`ensure_synced` по
   `settings_version('relationships')` остаётся страховкой графа); `failed`/
   `interrupted` видны в UI, агент не становится fail-closed (устаревшие знания —
   риск качества, не безопасности). **Суперсессия/замены:**
   `knowledge_stale` + отдельный вид job `refresh_knowledge` + триггер
   `settings_version('catalog')` из прежней редакции плана **не вводятся** —
   единый full refresh + авто-постановка + статус job в UI признаются достаточным
   заменителем (canon-check W-note №7; проверка на оверхед 2026-12-24):
   знания/граф догоняют без ручной рутины, состояние видно в UI, повторный запуск
   идемпотентен. Это — суперсессия требований ADR-014 §4.6.1(5), ADR-012 §3.1(4)/
   §3.4 и `security.md` §2.1. Очередь Valkey/воркер остаётся этапом B ADR-012.

8. **MVP-гейт рёбер (ruling — отступление от полного CI ADR-006 §4.2).**
   В MVP активация ребра валидируется по снимку схемы (таблицы ∈ каталог и снимок,
   колонки ∈ снимок, типы) + CHECK `status <> 'active' OR join_operator = '='` в
   `ctrl_0003`; `reviewed_at` и `ci_report` заполняются честно
   (`ci_report={"deferred":"BL-026"}`, измеренный fan-out — BL-026). Поправка
   вносится в ADR-006 §4.2 и `prd.md` FR-7 тем же коммитом, что миграция.
   Жизненный цикл: `draft → active → deprecated`; замена — `replaced_by` (новая
   версия + UPDATE старой, без DELETE); заявки `agent_edge_proposals` —
   список/dismiss (`UPDATE status`, без DELETE); promote-эндпоинт вне MVP
   (создание связи по заявке — предзаполнение формы черновика в UI).
   **Окно replace (BL-122, решение владельца 2026-12-25):** при `PUT` active с
   `new_edge_id` старая active-версия сразу становится `deprecated` (+`replaced_by`),
   новая — `draft`; до её активации active-вьюха не содержит ребра. Для MVP это
   принято как осознанное ограничение канона (UI предупреждает и показывает статус
   refresh); переключение при активации (держать старую active до activate новой или
   `pending_activation`) — кандидат на post-MVP ADR (revisit trigger §5).

9. **BL-029 (часть про след выдачи).**
   В `agent_user_roles` добавляются nullable `granted_by text`, `granted_at
   timestamptz` (существующие строки — NULL). `agent_permissions.columns`
   остаётся CSV; чтение/запись — только существующим кодеком
   `_normalize_columns`, без новых парсеров. Остаток BL-029 (шумовой корпус,
   `columns → text[]`, `AgentState` в ER) — отдельно.

10. **Секреты и границы.**
    Креды администратора и dev-токен админа не публикуются в `.env.example`
    (только пустые значения с комментарием); E2E/локально — тестовый/локальный
    env. Админка не выполняет SQL над business-БД и не меняет бизнес-схему;
    миграции — только control-история; `agent_ro`/`agent_planner`/`agent_trace`/
    `agent_analytics` сохраняют границы; `apps` не импортирует `infrastructure`/
    `config`. Валидация запросов админки fail-closed: неизвестная таблица/колонка/
    роль/ребро → безопасная 4xx без частичной записи. Наблюдаемость: события
    `admin.*`: 403 не-админу — существующее `identity_rejected` с
    `reason=admin_required` (в `agent-api` и `auth`); `admin.unavailable` — 503;
    `admin.access_denied` — отказ CSRF/Origin (403); `admin.mutation` — успешная
    мутация (`actor_user_id`, `action`, `object_type`, `object_id`) — реализованы
    в S11026; зарезервированы `refresh.job.*` — в `observability.md`.

**Границы MVP:** вне скоупа — настройки агента в БД (`agent_settings`),
редактор глоссария/few-shot, дашборды наблюдаемости/eval в `/admin`, полный
CI-пайплайн рёбер (BL-026), второй уровень админа `data_owner` и UI-управление
списком админов, полная нормализация прав (BL-029), история снимков/мультиисточники/
SAP-адаптер.

## 5. Последствия

**Положительные:**

- Единая точка управления правами/каталогом/связями/пользователями с аудитом и
  валидацией по снимку; оператор больше не правит настройки вручную SQL-ом.
- Границы безопасности не ослаблены: `platform_admin` вне бизнес-ролей, запись —
  существующей `registry_writer`, без DELETE на реестре/заявках/аудите; `auth`-схема
  закрыта; business-БД не затрагивается.
- Свежесть знаний/графа — по кнопке и автоматически после мутаций; статус/ошибки
  видны, параллельный запуск заблокирован, рестарт честно фиксируется.
- Модули изолированы — вынос админки в отдельный сервис не потребует переделки.

**Отрицательные / риски:**

- Активация ребра без полного CI-гейта (fan-out/типы проверяются валидацией по
  снимку и при прогоне) — принято явным ruling (п.8); компенсация — BL-026.
- Окно replace без active-ребра (BL-122): старая active-версия уходит до активации
  новой; принято для MVP, UI предупреждает; пересмотр — revisit trigger ниже.
- `agent-api` получает writer-канал `POSTGRES_DSN` (refresh-job) и
  `registry_writer`-DSN (админ-контур) — поверхность записи ingress-процесса
  расширяется; компенсация — только control-плоскость, изолированный контейнер
  шагов, `/readyz` независим, аудит.
- Авто-refresh после каждой мутации каталога/рёбер может чаще запускать полную
  цепочку — идемпотентность и блокировка одного `running`-job ограничивают цену;
  при необходимости — дебаунс/очередь этапа B ADR-012.
- Остаточный JWT после деактивации действует до `auth_token_ttl_s` (8 ч); данные
  без ролей недоступны, но сам токен валиден по подписи до истечения.
- Аудит растёт без ротации — retention по политике заказчика (как `agent_audit`).

**Revisit triggers:**

- Нужна отдельная эксплуатация/масштабирование админки → вынос за порты/роутер в
  отдельный сервис (модули уже разделены).
- Появился `data_owner`/несколько администраторов → расширение CHECK `role` +
  scope-модель (новая версия ADR).
- Авто-refresh не успевает/конфликтует с прогонами или полная переиндексация
  (replace-транзакция переэмбеддит всё) становится дорогой → дебаунс/очередь
  ADR-012 этап B; пересмотр упрощения п.7 (возврат инкрементального refresh/
  `knowledge_stale`).
- Окно replace без active-ребра (BL-122) становится неприемлемым для эксплуатации →
  post-MVP ADR: switch-on-activation (старая active до активации новой или
  `pending_activation`) с миграцией/обновлением active-вьюхи, refresh и UI.
- Полный CI-гейт рёбер (BL-026) готов → возврат к ADR-006 §4.2 без отступления.
- Нужны настройки агента из UI → отдельный ADR (`agent_settings`, allowlist,
  границы, секреты только в `.env`).

## 6. Ссылки

- План батча: [docs/plans/2026-12-24-agent-admin-panel.md](../plans/2026-12-24-agent-admin-panel.md)
  (решения владельца, canon-check 2026-12-24, проверка на оверхед, сессии
  S11025–S11031).
- [ADR-005](ADR-005-rbac-as-data.md) · [ADR-006](ADR-006-relationship-semantics.md) ·
  [ADR-011](ADR-011-external-sap-datasource.md) ·
  [ADR-012](ADR-012-topology-entry-sync-api.md) ·
  [ADR-013](ADR-013-db-separation.md) · [ADR-014](ADR-014-fsm-react-solve-loop.md)
- [security.md](../security.md) §2/§5 · [prd.md](../prd.md) §2/FR-7 ·
  [er-data-model.md](../diagrams/er-data-model.md) ·
  [c4-l1-context.md](../diagrams/c4-l1-context.md) ·
  [observability.md](../observability.md) · [AGENT-OPERATIONS.md](../AGENT-OPERATIONS.md)

## Трассировка

Ревизии: v1.1 (2026-12-24 — S11026/ADR-015: `auth_owner` + `DELETE agent_admins`
(`ctrl_0004`), `last_admin` 409 под advisory-lock, точное правило CSRF/Origin,
общий `append_audit`, события `admin.mutation`/`admin.access_denied`,
`auth_owner`/ER/security синхронны) · v1.0 (2026-12-24 — S11025: ADR-015 принят, решения владельца 8 пунктов
+ решения по findings canon-check + ruling упрощения refresh и MVP-гейта рёбер;
delta canon-check 2026-12-24 — findings W1–W3/N1–N3 закрыты:
`rerun_requested`+транзакционная постановка refresh, `agent_edge_proposals` без
INSERT у `registry_writer` (REVOKE baseline-гранта), триггер append-only аудита,
событие `identity_rejected` на 403, порядок деактивации «роли → `is_active=false`»;
суперсессии: ADR-014 v1.7, ADR-012 v1.5, ADR-006 v1.18) ·
Связанные ADR: ADR-005, ADR-006, ADR-011, ADR-012, ADR-013, ADR-014 ·
Канон: prd.md §2/FR-7, security.md §2/§5, er-data-model.md, c4-l1-context.md,
observability.md, план 2026-12-24-agent-admin-panel.md
