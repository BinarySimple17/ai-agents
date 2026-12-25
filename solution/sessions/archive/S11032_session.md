# S11032 — Админ-контур: закрытие backlog BL-117…BL-125

Этап: целевая линия, harness-волна закрытия backlog админ-контура (BL-117…BL-125); ветка `harness/admin-backlog-minors` от `milestone/target-arch` (8eeeaed) | Владелец: агент | Зависимости: S11031 | Оценка: 0.5 | Статус: ✅ 2026-12-25
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент. S11025–S11031 закрыли и приняли батч админ-контура (`feat-105` — `passing`, `feat-105-admin-panel` смержена в `milestone/target-arch` локально). В `solution/backlog/` остались 9 Minor-записей батча: BL-117…BL-125. Решение владельца 2026-12-25: закрыть их по рекомендации — 8 записей bounded-правками, BL-122 закрыть как принятое ограничение MVP (канон ADR-015 §4 п.8 оставляем без изменения семантики).

Скоуп S11032:
1. **Docs/канон:** BL-117 (ADR-013 §4 п.2 — узкое исключение D-085 для downgrade-only правки непримёрженной миграции до merge; шапка ADR-015 уже v1.1 — п.2 закрыт фактом), BL-118 п.5 (ADR-015 §4 п.6 — `is_admin` в `/auth/admin/users`, UI-гард последнего админа до снятия ролей, остаточный риск гонки; `security.md` уже содержит факты — не дублировать), BL-122 (зафиксировать в ADR-015 §4 п.8/§5 принятое ограничение replace-окна и закрыть запись решением владельца).
2. **Код/тесты (без миграций и без изменения API-контракта):** BL-125 (`assert token` в E2E), BL-123 (reload связей с текущими фильтрами; тест tie-break `proposal_id DESC` при равном `created_at`; `except AdminActionError` в `GET /admin/proposals`), BL-118.1–4 (убрать мёртвую ветку `set_active` в `adminSetActive(false)`; тест цепочки `adminLoadData → adminLoadUsers → adminLoadUserRoles`; проверка возврата `adminLoadData()` в успешных ветках `handle_result`; docstring `AdminActionError`/`_admin_error` о фиксированных безопасных текстах), BL-119 (общий `validate_role` в `application/ports/admin.py`; `admin_safety` и `pg_admin_user_roles` используют его — инфраструктуре запрещён импорт `application.services`), BL-120 (ассерт options `permission_role`; не пересобирать блок пользователей при `adminLoadRoles`/`adminLoadPermissions`), BL-121 (ruling R2: при сбое `finish` в `process_job` — WARNING-лог с `safe_error_text(exc)`/классом без raw traceback; `fail_started` эмитит `refresh.job.failed` и при `AdminNotFoundError` (ловить кортеж `AdminUnavailableError, AdminActionError`, затем re-raise); ruling R1: при `False` от `_start_refresh_thread` после авто-мутации — WARNING-лог с `job_id`, без события `admin.unavailable` и без смены payload 200).
3. **Test-only:** BL-124 — вынести общие gateway-хелперы (`_reachable`, `gateway_url`/cookie, `_compose`/docker output) в `src/tests/gateway_helpers.py` (не в conftest: вызовы на уровне модуля/в теле теста), использовать в `test_gateway.py` и `test_admin_e2e.py`; отдельный коммит.
4. **Бэклог/журналы:** закрыть BL-117…BL-125 статусами `закрыт (2026-12-25: ...)` и секциями закрытия; обновить `solution/backlog/README.md` (ссылки на archive после `make archive`), `progress.md`, `DECISIONS.md` (D-092: решение по BL-122 + волна), `docs/quality-document.md`; `solution/sessions.md` — через `make close-session`.
5. **Приёмка:** `make check` зелёный; `code-reviewer` по диапазону S11032 (Critical/Important исправить, Minor → backlog); `make close-session S=S11032 MSG=<файл>`; локальные merge `harness/admin-backlog-minors` → `milestone/target-arch` (без push/PR), финальный `make check` на `milestone/target-arch`, чистое дерево.

Сознательно НЕ делается: изменение семантики replace/activate (BL-122 — только фиксация принятого канона), миграции/изменения схемы/ER, изменения OpenAPI-контракта, новые ADR (кроме записи D-092 в DECISIONS), push/PR.

### Правила для исполнителя

1. Рабочая ветка `harness/admin-backlog-minors` от `milestone/target-arch`; push/PR не выполнять; после закрытия — локальный merge в `milestone/target-arch` и `make check` на ней.
2. Никаких миграций, изменений схемы/ER и OpenAPI; правки кода — минимальные, в границах перечисленных BL; BL-119 helper — в `application/ports/admin.py` (не в `application/services` — import-linter запрещает инфраструктуре импорт services).
3. Каждый закрытый BL — статус `закрыт (2026-12-25: <что сделано>)` + секция «Закрытие»; файлы после `make archive` должны быть в `solution/backlog/archive/`, ссылки README — на archive.
4. Секреты/пароли/DSN не печатать и не коммитить; E2E-тест остаётся skip-safe без gateway/`u_admin`.
5. Доки — в тех же коммитах, что код/факты; `hw-*`/`.docs/` не трогать; исторические закрытые сессии/ADR не переписывать (новые ревизии — пометкой в шапке и разделом ревизии).
6. ARCH-GATE до кода — canon-check архитектора по этому плану; REVIEW-GATE — после зелёного `make check`.

## Предусловия

- [x] S11031 закрыта и в архиве: `test -f solution/sessions/archive/S11031_session.md` → exit 0; merge батча в `milestone/target-arch` (`8eeeaed`) есть
- [x] Рабочая ветка `harness/admin-backlog-minors` от `milestone/target-arch`; `git branch --show-current` → она; дерево чистое
- [x] `feat-105` в `passing`; `make check` зелёный на базе (`8eeeaed`, 1801 passed / 4 skipped)
- [x] Сессия СТАРТУЕТ: статус в шапке → «◐ в работе», ARCH-GATE резолвлен до кода (canon-check architect)

## Задачи

### Task 1: Docs/канон — BL-117, BL-118.5, BL-122

- `docs/adr/ADR-013-db-separation.md` §4.2: добавить узкое исключение D-085 — downgrade-only правка непримёрженной миграции до merge допустима (upgrade-состояние неизменно; после merge — только новые миграции); формулировку унифицировать с DECISIONS D-085/BL-116.
- `docs/adr/ADR-015-admin-contour.md`: шапка → v1.2 (S11032: §6 sync + BL-122 ruling); §6 дополнить: `/auth/admin/users` отдаёт `is_admin`, UI блокирует деактивацию последнего активного админа до шага снятия ролей, остаточный риск гонки (как в `docs/security.md` §2); §4 п.8/§5 — зафиксировать принятое ограничение replace-окна (старая active-версия уходит до активации новой; switch-on-activation — post-MVP ADR) и решение владельца по BL-122.
- Синхронизировать `docs/adr/README.md` (ADR-015 v1.2), `docs/arch-package.md` (версия ADR-015/пакет), при необходимости `AGENTS.md`/`docs/ARCHITECTURE.md` — без расхождения версий.
- Закрыть BL-117 и BL-122 в бэклоге.

**✅ Самопроверка:**

```bash
git diff --stat docs/adr/ADR-013-db-separation.md docs/adr/ADR-015-admin-contour.md docs/adr/README.md
grep -n "D-085\|непримёрженн" docs/adr/ADR-013-db-separation.md | head
grep -n "v1.2\|is_admin\|BL-122\|replace" docs/adr/ADR-015-admin-contour.md | head -n 20
```

### Task 2: Код/тесты — BL-125, BL-123, BL-118, BL-119, BL-120, BL-121

- **BL-125:** `src/tests/e2e/test_admin_e2e.py` — `assert token` перед проверкой утечки cookie-JWT в логах.
- **BL-123:** `frontend._relationship_reload_command`/`handle_result` — reload связей после мутаций/ошибок передаёт текущие значения фильтров (пустые фильтры — прежняя строка `adminLoadRelationships()`); тест в `test_admin_proposals_db.py` на tie-break `proposal_id DESC` при одинаковом `created_at`; `agent_api.admin_list_proposals` — `except AdminActionError` с `business_error_response` как в relationships.
- **BL-118:** `frontend.adminSetActive` — убрать мёртвый kind `set_active` (для `false` роутить на `adminDeactivateUser` или не отправлять его); тест цепочки `adminLoadData → adminLoadUsers → adminLoadUserRoles` (статическая проверка JS-скрипта: `adminLoadUsers` возвращает результат, `adminLoadData` использует его и вызывает `adminLoadUserRoles`); в `test_frontend.py` успешные ветки мутаций `handle_result` проверяют возврат `"adminLoadData()"`; docstring `AdminActionError`/`_admin_error` — сообщения адаптеров фиксированные, без пользовательского ввода.
- **BL-119:** `validate_role` вынести в `application/ports/admin.py` (регэксп/длина — как в `admin_safety`); `admin_safety.validate_role` делегирует; `pg_admin_user_roles._validate_role` заменить импортом порта (поведение — строгий bare-идентификатор; проверить существующие тесты ролей).
- **BL-120:** `test_frontend.py` — ассерт, что после `kind="roles"` селект `permission_role` получил опции `analyst`/`hr_viewer`; в `frontend.py` разделить обновление списка ролей и пересборку блока пользователей (при загрузке ролей/прав не сбрасывать выбранные роли в селектах пользователей).
- **BL-121:** `refresh_job_service.process_job` — при сбое `finish` WARNING-лог с `safe_error_text(exc)`/классом (ruling R2: без raw traceback/сырого текста БД), не молча `pass`; `fail_started` — эмитить `refresh.job.failed` и при `AdminNotFoundError` (ловить `AdminUnavailableError`/`AdminActionError`, затем повторный raise); `agent_api._launch_refresh_if_created` — при `False` от `_start_refresh_thread` WARNING-лог с `job_id` (ruling R1: без события `admin.unavailable` — пара 503↔событие сохраняется), ответ мутации не менять. Обновить/добавить unit-тесты `test_refresh_job_service.py`/`test_admin_catalog_api_unit.py` (или где живут соответствующие тесты).

**✅ Самопроверка:**

```bash
uv run ruff check src && uv run ruff format --check src && uv run lint-imports
uv run pytest -q src/tests/integration/test_frontend.py src/tests/unit/test_admin_proposals_api_unit.py src/tests/unit/test_admin_permissions_service.py src/tests/unit/test_refresh_job_service.py 2>/dev/null || uv run pytest -q src/tests/unit src/tests/integration/test_frontend.py
```

### Task 3: Test-only — BL-124

- Вынести общие gateway-хелперы в `src/tests/gateway_helpers.py` (TCP-доступность, `gateway_url`, имя cookie, `_compose`/docker output — без дублей; не conftest, т.к. вызовы на уровне модуля/в теле теста), переключить `test_gateway.py` и `test_admin_e2e.py`; поведение skip-условий и таймауты не менять; отдельный коммит.
- Закрыть BL-124.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/integration/test_gateway.py src/tests/e2e/test_admin_e2e.py 2>/dev/null || uv run pytest -q src/tests/integration/test_gateway.py
git diff --stat src/tests/conftest.py src/tests/integration/test_gateway.py src/tests/e2e/test_admin_e2e.py
```

### Task 4: Бэклог, журналы, приёмка

- Закрыть BL-117…BL-125 (статусы + секции закрытия); обновить `solution/backlog/README.md` (ссылки на archive для закрытых), `progress.md` (4 секции), `DECISIONS.md` D-092, `docs/quality-document.md` (S11032).
- `make check` → exit 0; `code-reviewer` по диапазону S11032; Critical/Important исправить (Critical — регресс-тест), Minor → backlog; заполнить REVIEW-GATE, отчёт сессии.
- `make close-session S=S11032 MSG=<файл>`; проверить `solution/sessions/archive/S11032_session.md`, `solution/backlog/archive/` и чистое дерево.
- Локальный merge `harness/admin-backlog-minors` → `milestone/target-arch` (без push/PR); `make check` на `milestone/target-arch` EXIT=0; `git status` чистый.

**✅ Самопроверка:**

```bash
make check   # EXIT=0
make close-session S=S11032 MSG=.harness/msg-s11032.txt
test -f solution/sessions/archive/S11032_session.md && echo "S11032 archived"
git merge --no-ff harness/admin-backlog-minors -m "Merge harness/admin-backlog-minors → milestone/target-arch: S11032 (BL-117…BL-125)"
make check   # EXIT=0 на milestone/target-arch
git status --short   # пусто
```

## Критерии приёмки

- [x] BL-117, BL-118, BL-119, BL-120, BL-121, BL-123, BL-124, BL-125 закрыты фактическими правками (код/тесты/docs) с зелёными проверками; BL-122 закрыт решением владельца (канон MVP без изменения семантики)
- [x] `make check` зелёный до и после merge; `code-reviewer` пройден (Critical/Important закрыты; Critical — с регресс-тестами), REVIEW-GATE и ARCH-GATE заполнены по факту
- [x] `make close-session S=S11032` выполнен, сессия в архиве, бэклог/README/progress/DECISIONS/quality синхронизированы, дерево чистое
- [x] `harness/admin-backlog-minors` смержена в `milestone/target-arch` локально; финальный `make check` зелёный; push/PR не выполнялся

## Ловушки

1. **Смешение code и docs в одном коммите при закрытии BL:** закрытие BL статусами и README можно сделать в отдельном docs/backlog-коммите, код — атомарными коммитами по группам; `make archive` при закрытии перенесёт закрытые BL в `solution/backlog/archive/`, ссылки README должны указывать туда.
2. **BL-119 и import-linter:** инфраструктуре запрещён импорт `application.services` — общий `validate_role` кладём в `application/ports/admin.py` (или domain), не в `admin_safety`.
3. **BL-121.3 (ruling R1):** не менять payload/контракт успешной мутации (200 с `refresh_job_id`); при `False` старта потока — только WARNING-лог с `job_id`, без события `admin.unavailable` (пара 503↔событие сохраняется), job остаётся `failed`. **BL-121.1 (ruling R2):** WARNING только с безопасным текстом/классом, без `_LOGGER.exception` (сырой traceback/DSN); `fail_started` ловит оба типа ошибок до re-raise.
4. **BL-123.1:** JS-команда reload собирается строкой — значения фильтров экранировать через `json.dumps` (без сырой интерполяции); пустые фильтры сохраняют прежний вид команды, чтобы существующие тесты/UI не ломались.
5. **BL-118.2:** тест на JS-цепочку статический (скрипт — строка); проверить, что он ловит удаление `return result` в `adminLoadUsers`.
6. **E2E skip-safe:** `test_admin_e2e.py` без gateway/`u_admin` должен скипаться, а не падать; `assert token` — внутри теста после успешного входа.
7. **Гейты субагентов:** ARCH-GATE до кода; REVIEW-GATE после зелёного `make check`; `make close-session` требует обе строки и заполненный отчёт.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ needs-decision (0 blocker / 2 warning), ruling R1: BL-121.3 — WARNING-лог с job_id без admin.unavailable; ruling R2: BL-121.1 — WARNING с safe_error_text/классом без traceback; BL-119 — validate_role в application/ports/admin.py; BL-124 — tests/gateway_helpers.py; план S11032_session.md]
- REVIEW-GATE: [✅ Ready to merge? Yes + 8eeeaed..2239c69 (0 Critical / 0 Important / 5 Minor: порядок истории arch-package и комментарий set_active исправлены, conftest-дубль отмечен в BL-124, BL-126 — тест реального NiceGUI-select; rulings R1/R2 соблюдены)]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1 — docs/канон (BL-117, BL-118.5, BL-122; коммит `36aecf9`):** ADR-013 §4 п.2 — узкое исключение D-085 (downgrade-only правка непримёрженной миграции до merge) + уточнение в «Ревизиях» без бампа v2; ADR-015 v1.2 — §4 п.6 (`is_admin` в `/auth/admin/users`, UI-гард последнего активного админа до снятия ролей, остаточный риск гонки), §4 п.8/§5 (принятое окно replace BL-122 + revisit trigger switch-on-activation), шапка; синхронизированы `docs/adr/README.md`, `docs/arch-package.md` v1.21, `docs/ARCHITECTURE.md`, `AGENTS.md` (исключение D-085), `DECISIONS.md` D-092; BL-117/BL-122 закрыты.
  - **Task 2 — код/тесты (BL-125, BL-123, BL-118, BL-119, BL-120, BL-121; коммиты `fd548a6`, `86ebaa9`):** BL-119 — единый `validate_role`/`ADMIN_ROLE_IDENTIFIER_RE` в `application/ports/admin.py`, `admin_safety` делегирует, `PgAdminUserRoles` использует порт (без infra→services), строгий bare-id зафиксирован в docstring + `test_admin_role_validation.py`; BL-125 — `assert token` + безусловная проверка логов в E2E; BL-123 — reload связей с текущими фильтрами (`_relationship_filters`/`_relationship_reload_call`, JSON-экранирование, пустые — прежний вызов), тест tie-break `proposal_id DESC` при равном `created_at`, `AdminActionError` в `GET /admin/proposals` + тест; BL-118 — `adminSetActive(false)` → `adminDeactivateUser`, мёртвый `set_active` удалён, статический тест цепочки `adminLoadData → adminLoadUsers → adminLoadUserRoles`, ассерты возврата `"adminLoadData()"` в успешных ветках, docstring `AdminActionError`/`_admin_error`; BL-120 — ассерт options `permission_role`, `user_role_selects` + `_refresh_user_role_selects` без `_rebuild_users` (сохранение выбранной роли), тест; BL-121 — `process_job` WARNING с `safe_error_text`/классом при сбое `finish` (ruling R2), `fail_started` ловит `AdminUnavailableError`/`AdminActionError` и эмитит `refresh.job.failed` до re-raise, `_launch_refresh_if_created` WARNING с `job_id` при `False` без `admin.unavailable` и без смены payload (ruling R1) + регресс-тесты.
  - **Task 3 — BL-124 (в `86ebaa9`):** общие gateway-хелперы (`REPO_ROOT`, `COOKIE_NAME`, `reachable`, `require_gateway_url`, `compose`, `compose_output`) вынесены в `src/tests/gateway_helpers.py`; `test_gateway.py` и `test_admin_e2e.py` используют модуль (skip-текст/таймауты едины); `conftest.py::_reachable` оставлен для инфра-фикстур (отмечено в закрытии BL-124).
  - **Task 4 — бэклог/журналы/приёмка:** все 9 BL (117…125) закрыты статусами и секциями закрытия, перенесены в `solution/backlog/archive/`, `solution/backlog/README.md` синхронизирован; `progress.md`, `docs/quality-document.md`, `DECISIONS.md` D-092, отчёт сессии; `make check` — EXIT=0, **1810 passed / 4 skipped / 1 warning** (ruff/format, `lint-imports` 10/10, guard 89, rituals 38/38; инфра и gateway подняты, живой E2E 2 passed); `code-reviewer` `8eeeaed..2239c69` — **Ready to merge? Yes** (0 Critical / 0 Important / 5 Minor); post-review minor: порядок истории arch-package и комментарий `set_active` исправлены, conftest отмечен в BL-124, тест реального NiceGUI-select → BL-126; `make close-session S=S11032`; локальный merge `harness/admin-backlog-minors` → `milestone/target-arch` (без push/PR).
  - **Коммиты:** `36aecf9` (docs/канон), `fd548a6` (BL-119), `86ebaa9` (BL-118/120/121/123/124/125), `2239c69` (бэклог закрыт/архивирован), post-review minor-фикс, коммит закрытия `make close-session`.
- Отклонения от плана:
  - Canon-check S11032 — verdict `needs-decision` (0 blocker / 2 warning): приняты rulings R1 (BL-121.3 — только WARNING-лог с `job_id`, без события `admin.unavailable`, payload 200 не меняется) и R2 (BL-121.1 — WARNING с `safe_error_text`/классом, без raw traceback/DSN).
  - BL-119: адаптер `PgAdminUserRoles` осознанно ужесточён до bare-идентификатора (HTTP 422→422, сиды bare) — зафиксировано в D-092 и docstring порта.
  - BL-124: хелперы вынесены в `src/tests/gateway_helpers.py`, не в `conftest.py` (вызовы на уровне модуля/в теле теста; ruling canon-check); `conftest._reachable` оставлен для инфра-фикстур.
  - После ревью исправлены Minor (docs/comment) и заведён BL-126 на тест реального NiceGUI `Select.set_options` (фейковый селект в BL-120.2 достаточен для логики, но не проверяет NiceGUI 4.1).
- Перенесено в другие сессии:
  - BL-126 (P3, тест реального NiceGUI-select) — открыт; BL-099, BL-026 (полный CI/fan-out), BL-029 (остаток `columns→text[]`/шумовой корпус/ER) — остаются открытыми; release/PR `milestone/target-arch` → `dev`/`main` — по отдельной команде владельца.
