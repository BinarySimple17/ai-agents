# S11028 — Админ-контур: каталог, схема и refresh-задача

Этап: целевая линия, батч админ-контура S11025–S11031 — интеграционная ветка `feat-105-admin-panel`, рабочая ветка `feat-105-admin-catalog` (от неё) | Владелец: агент | Зависимости: S11027 | Оценка: 1.5 | Статус: ✅ 2026-12-24
Фичи: feat-105 — Админ-контур: пользователи, права, каталог и связи; их dependencies уже в passing
Роль по фиче: продолжает feat-105 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент. План — [docs/plans/2026-12-24-agent-admin-panel.md](../../docs/plans/2026-12-24-agent-admin-panel.md); учитывай «Проверку на оверхед» (единый full refresh вместо `knowledge_stale`/`refresh_knowledge`). S11025–S11027 уже дали: ADR-015, control-миграцию (`agent_admins`, `agent_admin_audit_log`, `agent_refresh_jobs`, `granted_by/at`, CHECK `join_operator`, гранты `registry_writer`), `AdminDirectory`/`AdminAuditLog`, `/admin` каркас + Envoy-маршруты, CSRF, пользователей через auth, привязку ролей, матрицу прав, UI «Пользователи»/«Роли и права».

Скоуп S11028 — каталог, схема и обновление:
1. **Каталог/схема (`agent-api`):** `GET /admin/catalog` (таблицы снимка + метаданные `agent_data_sources` + колонки/типы/комментарии), `PUT /admin/catalog/{table}` (display_name/description/aliases), `POST /admin/catalog` (таблица из снимка; `ds_id`/`protocol` + метаданные; дефолт бизнес-источника), `DELETE /admin/catalog/{table}` (409, если на таблицу ссылаются `agent_permissions` или `agent_relationships`), `GET /admin/schema/status` (`revision_hash` снимка vs живой fingerprint под `agent_ro` + статус последнего refresh-job; ошибки недоступности — безопасный статус/текст).
2. **Refresh-job:** `agent_refresh_jobs` уже в БД; единый full job `ingest → index-knowledge → sync-graph`; `POST /admin/refresh` (202/409 с активным job), `GET /admin/refresh/jobs`, `GET /admin/refresh/jobs/{job_id}`; автоматическая постановка после изменений каталога (и с S11029 — активации/деактивации рёбер) при отсутствии активного job.
3. **Переиспользуемые composition-функции:** `ingest` уже `composition/schema_ingest.py`; выделить `index-knowledge` и `sync-graph` из `apps/index_knowledge.py`/`apps/sync_graph.py` в composition без изменения поведения CLI.
4. **Worker в `agent-api`:** фоновый поток; один running-job (partial unique index); изолированный одноразовый `build_container(knowledge_writer=True)` со своим LLM/₽-аккумулятором; общий лок синка графа (в процессе + cross-process advisory lock — минимальный вариант, покрыть тестом); шаги/ошибки в `steps`/`error` сокращённым безопасным текстом; `/readyz` не зависит от job; при рестарте `running` → `failed` (interrupted).
5. **UI «Каталог и схема»:** список таблиц/колонок, форма метаданных, добавить/удалить, бейдж свежести (снимок vs живой fingerprint), кнопка «Обновить» и статус/шаги job с опросом.
6. Тесты: unit/интеграция (каталог, защита ссылок, статус свежести, job с фейковыми шагами + реальный ingest, один running, рестарт, авто-постановка), UI-тесты.

Сознательно НЕ делается: связи (S11029), экран связей/заявки (S11030), E2E/закрытие feat-105 (S11031); прямой SQL/DDL по business-БД; второй вид job/`knowledge_stale`/`source_versions`; изменение снимка в обход ingest; настройки/глоссарий/дашборды.

### Решения по findings canon-check (2026-12-24, до кода)

- **blocker (авто-постановка и `rerun_requested`):** постановка refresh — в **той же
  транзакции**, что и мутация каталога (вместе с аудитом): активного job нет → `INSERT`
  `running`-job; активный есть → `rerun_requested=true` на нём (мутация после чтения
  каталога идущим job не теряется). Ручной `POST /admin/refresh` при активном job → 409
  с его `job_id` (без rerun). Воркер при завершении job с `rerun_requested=true`
  сбрасывает флаг и одной транзакцией ставит новый `running`-job, затем повторяет
  цепочку; тест «мутация во время running-job → второй прогон».
- **warning (лок синка графа):** advisory lock в адаптере `Neo4jGraphStore` на выделенном
  соединении `planner_dsn` вокруг `sync()` — покрывает `/ask` (`ensure_synced`), job и CLI
  `make sync-graph` (у job свой экземпляр store, лок на экземпляре не пересекается).
  На пути `ensure_synced` — ограниченное ожидание (`pg_try_advisory_lock` с таймаутом,
  затем честный `SchemaGraphError`), чтобы `/ask` не зависал. Обновить докстринг
  `neo4j_graph_store.py` («блокировка не нужна») и покрыть тестом на двух экземплярах.
- **warning (события):** семейство `admin.catalog.*` не вводится. Мутации каталога →
  `admin.mutation` с actions `catalog.update`/`catalog.add`/`catalog.delete`; ручной
  запуск → `admin.mutation` с action `refresh.start`. Новые события — только
  зарезервированные `refresh.job.started`/`refresh.job.finished`/`refresh.job.failed`
  (эмитятся через `AppRuntime.record_event`).
- **warning (OpenAPI):** 6 новых path items / 9 операций `/admin/catalog*`, `/admin/schema/status`,
  `/admin/refresh*` добавляются в `docs/api/agent-api-v1.openapi.yaml` тем же коммитом,
  что эндпоинты (контракт — источник истины).
- **warning (оркестрация):** оркестратор шагов/статусов/rerun — сервис в
  `application/services` с инъецированными step-callable; `composition/admin_runtime.py`
  — только сборка и фабрика одноразового контейнера (с tracer_sinks резидентного
  контейнера); `apps` — старт фонового потока и lifespan-хуки. Провал старта потока
  после INSERT → job помечается `failed` (нет «зомби» `running`, блокирующего 409).
- **warning (телеметрия job):** `refresh.job.*` — через `AppRuntime.record_event`;
  одноразовый контейнер (index/sync) собирается с `tracer_sinks` резидентного;
  драйверы закрываются в `finally`.
- **note:** новых миграций/грантов не требуется (`ctrl_0003`/`ctrl_0004` достаточны;
  `agent_catalog_revision` — не таблица, а адаптер `PgCatalogRevision` под `agent_ro`);
  рестарт `running → failed` корректен при одном процессе (`agent-api`, ADR-012) —
  зафиксировать комментарием; обновить докстринг `container.py`
  (`knowledge_writer` — офлайн-индексатор и refresh-job).

### Правила для исполнителя

1. Рабочая ветка `feat-105-admin-catalog` от обновлённой `feat-105-admin-panel`; после закрытия — merge обратно в интеграционную ветку локально (без push/PR); `milestone/target-arch`/`dev`/`main` не трогать.
2. `feat-105` остаётся `active`; не закрывать; на закрытии — allowlist `bash scripts/clean-state-check.sh . feat-105`.
3. Границы: каталог/снимок читаются существующими `PgSchemaSnapshotStore`/`PgCatalogRevision` (не дублировать SQL/порты); запись каталога — под `registry_writer` с аудитом в той же транзакции; `apps` не импортирует infrastructure/config; бизнес-БД только read-only через `agent_ro`/снимок.
4. Refresh: только один running-job (partial unique index); `ingest` не дублировать — `claims`-composition-функция уже есть; `index-knowledge` требует реального эмбеддера только в живом/E2E прогоне, тесты — фейковые шаги; секреты/DSN не печатать в шагах/ошибках.
5. Ошибка шага — честный `failed` с сохранёнными предыдущими шагами (ingest мог обновиться); повторный запуск идемпотентен; `/readyz` не должен падать из-за job.
6. Доки/контракт: обновить `observability.md` (события `refresh.job.started/finished/failed`, мутации — `admin.mutation` actions `catalog.update/add/delete`, `refresh.start` — тем же коммитом) и `docs/api/agent-api-v1.openapi.yaml` (все новые пути тем же коммитом, что эндпоинты); `hw-*`/`.docs/` не трогать.

## Предусловия

- [x] S11027 закрыта: `test -f solution/sessions/archive/S11027_session.md` → exit 0; изменения в `feat-105-admin-panel`
- [x] Рабочая ветка `feat-105-admin-catalog` от кончика `feat-105-admin-panel`; `git branch --show-current` → она
- [x] `feat-105` в `state=active`; `make check` зелёный; инфра поднята и миграции на `ctrl_0003_admin_contour`; снимок схемы доступен (`make ingest-schema` или существующий)
- [x] Сессия СТАРТУЕТ: шапка → «◐ в работе», ARCH-GATE ✅ до кода (план + ADR-015; ruling по единому full refresh)

## Задачи

### Task 1: Composition-функции шагов refresh

- Вынести из `apps/index_knowledge.py` и `apps/sync_graph.py` переиспользуемые composition-функции (например, `composition/refresh_steps.py`: `run_ingest(settings)`, `run_index_knowledge()`, `run_sync_graph()`), CLI-приложения оставить тонкими обёртками с тем же поведением/выводом.
- Проверить, что `make index-knowledge`/`make sync-graph` ведут себя как прежде (регрессионные/существующие unit-тесты зелёные); выделение не ломает границы слоёв (`lint-imports`).
- Лок синка графа: advisory lock в `Neo4jGraphStore` на выделенном соединении `planner_dsn` (сериализует `sync()` с `ensure_synced()` в процессе `agent-api`, job и CLI; `ensure_synced` — ограниченное ожидание с `pg_try_advisory_lock`), не менять семантику `graph_version`/`ensure_synced`; тест на двух экземплярах.

**✅ Самопроверка:**

```bash
uv run lint-imports   # 10/10
uv run pytest -q src/tests/unit/ src/tests/integration/ -k "graph or knowledge or refresh or ingest"   # passed (с инфрой)
```

### Task 2: Каталог и статус свежести (`agent-api`)

- Сервис/порт `AdminCatalog` (чтение снимка через существующий `PgSchemaSnapshotStore` под `agent_planner`; чтение/запись `agent_data_sources` под `registry_writer`; аудит `catalog.update`/`catalog.add`/`catalog.delete` в той же транзакции; событие `admin.mutation`):
  - `GET /admin/catalog` — список таблиц снимка с колонками/типами/комментариями + метаданные каталога (display_name, description, aliases, ds_id, protocol); таблицы каталога вне снимка/снимка вне каталога — различимы в ответе;
  - `PUT /admin/catalog/{table}` — обновление display_name/description/aliases (валидация длины/формата; только существующая таблица);
  - `POST /admin/catalog` — добавить таблицу из снимка с метаданными; дефолты `ds_id`/`protocol` бизнес-источника (`pg`/`sql`, по контракту `agent_data_sources`); 409/400 при дубле/таблице вне снимка;
  - `DELETE /admin/catalog/{table}` — 409, если таблица упоминается в `agent_permissions` или `agent_relationships` (любой статус); иначе удаление + аудит;
  - `GET /admin/schema/status` — `revision_hash` снимка, живой fingerprint (`PgCatalogRevision` под `agent_ro`, при ошибке — безопасный статус/сообщение), таблиц/колонок, taken_at, последний refresh-job.
- CSRF/Origin-чек — общий helper S11026; аудит всех мутаций; fail-closed валидация.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/ -k "catalog or schema_status or admin"   # passed
uv run pytest -q src/tests/integration/ -k "catalog or schema or admin"   # passed (с инфрой)
```

### Task 3: Фоновая refresh-задача и worker

- Порт `RefreshJobStore` + PG-адаптер (создать `running` с проверкой уникальности/перехватом конфликта; обновлять `steps`/`status`/`error`/`finished_at`; читать список/один/последний; при старте приложения помечать `running` → `failed` с `error='interrupted'`).
- `composition/admin_runtime.py`/сервис: оркестратор — сервис `application/services`
  с инъецированными step-callable (шаги `ingest_schema_snapshot` → `index_knowledge` →
  `sync_graph`, изолированный одноразовый контейнер со своим LLM/₽-аккумулятором и
  `tracer_sinks` резидентного, безопасные сообщения ошибок); `POST /admin/refresh` —
  если активный running есть → 409 с его `job_id`; иначе создать job (в транзакции) и
  запустить фон в потоке `agent-api`; продвижение шагов/статусов в `steps`/`error`;
  `GET /admin/refresh/jobs` и `GET /admin/refresh/jobs/{job_id}` (шаги/статус/ошибка);
  `/readyz` не зависит от job; старт потока провалился → job `failed`.
- Авто-постановка (ADR-015 §4 п.7): в **той же транзакции**, что мутация каталога и
  аудит — нет активного job → `INSERT` `running`-job; есть → `rerun_requested=true`;
  воркер при завершении с `rerun_requested=true` сбрасывает флаг и ставит следующий
  `running`-job (одной транзакцией) и повторяет цепочку; не блокировать HTTP-ответ
  ожиданием job; вернуть/показать job_id.
- Тесты: job с фейковыми шагами (успех/ошибка шага/рестарт-пометка/один running/409/
  авто-постановка/rerun во время running) + реальный ingest-шаг на БД; потокобезопасность; `readyz`.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/ -k "refresh_job or admin_refresh"   # passed
uv run pytest -q src/tests/integration/ -k "refresh or catalog"   # passed (с инфрой)
```

### Task 4: UI «Каталог и схема»

- NiceGUI-раздел `/admin`: таблица таблиц снимка с колонками/типами/комментариями и метаданными каталога; формы редактирования/добавления/удаления; бейдж свежести снимка (актуально/устарело/нет снимка/недоступно) и статус последнего refresh-job; кнопка «Обновить схему» (POST `/api/admin/refresh`), опрос статуса до завершения, отображение шагов/ошибки; после сохранения каталога — показ/опрос запущенного refresh; только текстовые компоненты (без `ui.html`/`innerHTML`).

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/integration/test_frontend.py src/tests/unit/test_frontend_unit.py   # passed/нет регрессий
```

### Task 5: Ревью, отчёт и закрытие сессии

`progress.md` (4 секции), `docs/quality-document.md` (S11028), отчёт; `code-reviewer` после зелёного `make check`; `make close-session S=S11028 MSG=<файл>`; merge `feat-105-admin-catalog` → `feat-105-admin-panel` локально (без push). `feat-105` остаётся `active`; allowlist `feat-105`.

**✅ Самопроверка:**

```bash
make check   # EXIT=0
bash scripts/clean-state-check.sh . feat-105   # clean
git log --oneline -3; git branch --show-current
```

## Критерии приёмки

- [x] `GET/PUT/POST/DELETE /admin/catalog*` и `GET /admin/schema/status` работают; валидация по снимку; удаление при ссылках → 409; аудит всех мутаций в той же транзакции
- [x] Единый full refresh-job (`ingest → index-knowledge → sync-graph`): `POST /admin/refresh` (202/409), чтение статуса/шагов, один running (partial unique index), рестарт → `failed`, `/readyz` независим, изолированный контейнер, лок синка графа
- [x] Авто-постановка refresh после мутаций каталога в той же транзакции (без блокировки HTTP; при активном job — `rerun_requested` → второй прогон); composition-функции выделены, CLI `make index-knowledge`/`make sync-graph` без регрессий; 6 новых path items / 9 операций в OpenAPI, события в `observability.md`
- [x] UI «Каталог и схема» с бейджем свежести и кнопкой/статусом refresh; XSS-тесты зелёные
- [x] `make check` зелёный; `code-reviewer` пройден; отчёт заполнен; `make close-session S=S11028`; merge в `feat-105-admin-panel`; `feat-105` `active`

## Ловушки

1. **Два источника снимка:** не читать business-БД напрямую для каталога — только снимок/`PgCatalogRevision`; не изменять снимок иначе как ingest-ом.
2. **Параллельный sync:** `ensure_synced()` на запросе агента и refresh-job в одном процессе — обязательна сериализация sync; без неё Neo4j wipe/tx гонка; покрыть тестом.
3. **Изоляция контейнера:** не переиспользовать LLM/₽-аккумулятор/контейнер `/ask` для index-knowledge; собирать одноразовый `knowledge_writer`-контейнер и закрывать драйверы.
4. **Ошибка шага:** не помечать job `done` при падении index-knowledge (эмбеддер может быть недоступен); сохранить выполненные шаги и `failed`; повторный запуск идемпотентен.
5. **Ссылки при удалении каталога:** проверять и `agent_permissions`, и `agent_relationships` (все статусы, не только active).
6. **`readyz`:** проверка живости не должна зависеть от фонового job/эмбеддера; иначе healthcheck контейнера упадёт во время refresh.
7. **Многосессионная фича:** не закрывать `feat-105`; allowlist; ветки — из `feat-105-admin-panel`, merge обратно локально.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ violations (1 blocker + 5 warnings внесены в план до кода: in-tx постановка/`rerun_requested`, advisory lock синка графа, `admin.mutation` actions вместо `admin.catalog.*`, OpenAPI 9 операций, сервис-оркестратор + старт потока в apps, `refresh.job.*` через `AppRuntime.record_event`; новых ADR/миграций не нужно) — architect canon-check 2026-12-24, план `solution/sessions/S11028_session.md`
- REVIEW-GATE: ✅ Ready to merge? Yes (0 Critical / 0 Important / 3 Minor → BL-121) — `0b3e686..329253c` (fix-волна `329253c`; первое ревью `0b3e686..cec0b17` — 1C/3I/5M)

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1 — composition-шаги и лок синка графа:** `composition/refresh_steps.py` (`run_ingest`, `run_index_knowledge`, `run_sync_graph`, `build_refresh_steps`; одноразовый `build_container(knowledge_writer=True)` с `tracer_sinks` резидентного, закрытие драйверов в `finally`), CLI `index_knowledge`/`sync_graph` — тонкие обёртки с прежним выводом; `Neo4jGraphStore` — advisory lock синка (`GRAPH_SYNC_LOCK_KEY=0x47524150`) на выделенном соединении `planner_dsn` (`sync` — блокирующе, `ensure_synced` — ограниченное ожидание 5 с → `SchemaGraphError`, повторная проверка ревизии под локом). Коммит `cec0b17` (+ fix `329253c`: убран `run_finalizers`, close в `finally`). Тесты: `test_refresh_steps.py` (6), `test_graph_sync_lock.py` (3).
  - **Task 2 — каталог и свежесть схемы:** `AdminCatalog`/DTO/actions и `AdminCatalogService`/`PgAdminCatalog` (`registry_writer`; мутация + `append_audit` + `enqueue_refresh_in_tx` в одной транзакции, `FOR UPDATE`; `DELETE` проверяет `agent_permissions` и `agent_relationships` любого статуса → 409); общий `admin_safety.py` (валидация, `safe_error_text` с маскированием DSN); `GET/PUT/POST/DELETE /admin/catalog*`, `GET /admin/schema/status` (`fresh|stale|missing|unavailable`, `live_error` безопасно в 200); OpenAPI v1.8.0. Тесты: `test_admin_catalog_service.py` (8), `test_admin_catalog_api_unit.py` (11), `test_admin_catalog_db.py` (9).
  - **Task 3 — refresh-job:** `RefreshJobStore`/`PgRefreshJobs` (`create_running` 409 с `job_id`, атомарный `complete_job` с `rerun_requested` → следующий running одной транзакцией, `mark_interrupted`), `RefreshJobService` (блокирующий `_worker_lock`, rerun-цепочка, `fail_started`), `composition/admin_runtime.py` + `AppRuntime.admin_on_startup` (running → failed interrupted), `POST/GET /admin/refresh*` (202/409/503, `_start_refresh_thread`), события `refresh.job.*` через `AppRuntime.record_event`; `admin.mutation` actions `catalog.*`/`refresh.start`. Коммит `329253c` (fix-волна: атомарный `complete_job`, блокирующий лок воркера, регрессионные тесты гонок). Тесты: `test_refresh_job_service.py` (12), `test_admin_catalog_db.py` (job/аудит/rerun/ingest), `test_admin_catalog_api_unit.py` (503/thread failure).
  - **Task 4 — UI «Каталог и схема»:** бейдж свежести, карточки таблиц/колонок/метаданных, формы редактирования/добавления/удаления, «Обновить схему», история job (5 последних) с опросом 1500 мс, только текстовые компоненты NiceGUI (XSS-тест); `test_frontend.py` — 13 admin-тестов.
  - **Task 5 — ревью, доки, закрытие:** `code-reviewer`: `0b3e686..cec0b17` — 1C/3I/5M → fix-волна `329253c`; re-review `cec0b17..329253c` — **Ready to merge? Yes** (0C/0I/3M → `solution/backlog/BL-121-s11028-rereview-refresh-minors.md`). Доки: OpenAPI v1.8.0 (6 path items / 9 операций), `observability.md` v1.30, `security.md` v2.28, `DECISIONS.md` D-088, `docs/quality-document.md` (S11028). `make check` — **1744 passed / 4 skipped / 1 warning**, ruff/format чисто, `lint-imports` 10/10. Итог: `make close-session S=S11028`, merge `feat-105-admin-catalog` → `feat-105-admin-panel` локально (без push); `feat-105` остаётся `active`.
- Отклонения от плана:
  - Одноразовый контейнер закрывается в `finally` без `run_finalizers` (по ревью: финализатор не должен маскировать/дублировать закрытие); SOP-шаги и рестарт `running → failed` — как в плане.
  - `fail_started` при отказе `finish` из-за недоступности БД поднимает `AdminUnavailableError` (а не глотает), ручной `POST /admin/refresh` в этом случае → 503 `admin.unavailable`; провал старта фонового потока после INSERT → job `failed`.
  - Остальные отклонения от задач не выявлены; `type` колонок снимка принимается только строкой (защита нормализатора).
- Перенесено в другие сессии:
  - S11029 — реестр связей (API/жизненный цикл, `enqueue_refresh_in_tx` для мутаций связей); S11030 — UI связей/заявок; S11031 — живой UI/E2E через Envoy и закрытие `feat-105` (`make verify-feature F=feat-105`).
  - BL-121 (P3) — 3 остаточных Minor re-review по редким сбоям refresh-job: лог fallback `finish`, `fail_started` при `AdminNotFoundError`, игнор `False` от `_start_refresh_thread` после авто-мутации; закрыть при следующей правке refresh-воркера/админ-контура.
