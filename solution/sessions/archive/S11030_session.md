# S11030 — Админ-контур: экран бизнес-связей и очередь заявок

Этап: целевая линия, батч админ-контура S11025–S11031 — интеграционная ветка `feat-105-admin-panel`, рабочая ветка `feat-105-admin-relations-ui` (от неё) | Владелец: агент | Зависимости: S11029 | Оценка: 1.0 | Статус: ✅ 2026-12-25
Фичи: feat-105 — Админ-контур: пользователи, права, каталог и связи; их dependencies уже в passing
Роль по фиче: продолжает feat-105 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент. План — [docs/plans/2026-12-24-agent-admin-panel.md](../../docs/plans/2026-12-24-agent-admin-panel.md). S11025–S11029 уже дали: ADR-015, миграцию/граниты/аудит, `/admin` каркас + Envoy, CSRF, пользователей/роли/права, каталог/схему/refresh-job и **backend реестра связей** (`GET/POST/PUT /admin/relationships`, `activate`/`deprecate`, валидации, транзакционная замена, авто-refresh, аудит).

Скоуп S11030 — UI связей и очередь заявок:
1. **API заявок (`agent-api`, `/admin`, CSRF для мутаций):** `GET /admin/proposals` (open, сортировка `hits DESC, created_at DESC, proposal_id DESC`, `hits = COUNT(*)` открытых строк пары, `limit` 1..200 default 50), `POST /admin/proposals/{proposal_id}/dismiss` (UPDATE `status='rejected'` — без DELETE; аудит `proposal.dismiss` в той же транзакции); серверного `promote` нет.
2. **UI «Бизнес-связи»:** список рёбер (статус, таблицы/колонки, cardinality, вес, домен), фильтры по статусу/таблице/домену; форма черновика/новой версии (все поля контракта, валидационные сообщения API безопасным текстом); кнопки активировать/вывести, показ `reviewed_at` и `ci_report` (`deferred: BL-026`); показ статуса авто-refresh (ссылка/связь с разделом «Каталог и схема»).
3. **UI очереди заявок:** список open-заявок (`left_table`/`right_table`, `question_sample`, `hits`); «отклонить» → dismiss; «создать связь по заявке» → предзаполнение формы черновика (`left_table`/`right_table`, остальное — на заполнение администратором; без автосоздания; заявка остаётся open).
4. **Тесты:** unit/интеграция (заявки: список/сортировка/dismiss/аудит/CSRF/не-админ; отсутствие DELETE), UI-тесты (без XSS/HTML из данных).

Сознательно НЕ делается: E2E/закрытие feat-105 (S11031); серверный promote/автосоздание ребра из заявки; DELETE заявок; полный CI-пайплайн/BL-026; новые поля/таблицы/миграции; настройки/глоссарий/дашборды; бизнес-БД.

### Решения по findings canon-check (2026-12-25, до кода)

Verdict архитектора: **violations** (0 blocker, 5 warning, 4 note; миграции/гранты/новый ADR не нужны).
Findings и rulings внесены в план до кода:

- **R1 — событие:** только `admin.mutation` с `action=proposal.dismiss`, `object_type=proposal`, `object_id=<proposal_id>` (через `record_admin_mutation`); отдельное семейство `admin.proposal.*` не вводится. Аудит `agent_admin_audit_log` — тот же action `proposal.dismiss` в транзакции dismiss; константы — в `application/ports/admin.py`.
- **R2 — статус:** `rejected` (словарь ADR-006 §4.4); операция, эндпоинт и action — `dismiss`. Тем же коммитом — строка в ADR-006 §4.4 и ER: «`rejected` ставит администратор через dismiss; `accepted` в MVP не пишется; заявка остаётся `open` после предзаполнения формы создания связи».
- **R3 — порт:** отдельный `AdminProposals` + `PgAdminProposals` (`infrastructure/persistence/pg_admin_proposals.py`), сборка в `composition/admin_runtime.py`; `AdminRelationships` не расширять, `EdgeProposalStore` не трогать; сервисный слой не нужен (как `AdminUserRoles`).
- **R4 — сортировка/`hits`/лимит:** в SQL адаптера: `hits = COUNT(*) OVER (PARTITION BY left_table, right_table)` среди open-строк, `ORDER BY hits DESC, created_at DESC, proposal_id DESC`, `LIMIT` с константами `ADMIN_PROPOSALS_LIMIT_DEFAULT=50`/`ADMIN_PROPOSALS_LIMIT_MAX=200`; dismiss — построчно по `proposal_id`.
- **R5 — коды/порядок:** не-int `proposal_id` → 422; неизвестный id → 404; уже `rejected` (или не `open`) → 409 `conflict`; отказ — без аудита и события; порядок guard: admin → CSRF → объект. В аудите before/after — только `status` (без `question_sample` — чужие вопросы).
- **R6 — доки тем же коммитом:** `observability.md` v1.32 (`admin.mutation` action `proposal.dismiss`), OpenAPI v1.10.0 (+2 path items и схемы), ADR-006 §4.4 + ER (строка словаря). `security.md`/`prd.md` не меняются.
- **N1–N4:** в плане назван контракт `docs/api/agent-api-v1.openapi.yaml` v1.10.0; сборка в `composition/admin_runtime.py`; самопроверка UI — без несуществующего `test_frontend_unit.py`; миграции head — `ctrl_0004_admin_user_grant`; UI использует API S11025–S11029 и новые `/admin/proposals` S11030.

### Правила для исполнителя

1. Рабочая ветка `feat-105-admin-relations-ui` от обновлённой `feat-105-admin-panel`; после закрытия — merge обратно в интеграционную ветку локально (без push/PR); `milestone/target-arch`/`dev`/`main` не трогать.
2. `feat-105` остаётся `active`; не закрывать; на закрытии — allowlist `bash scripts/clean-state-check.sh . feat-105`.
3. Границы: запись заявок — только UPDATE `status` под `registry_writer` (без DELETE/INSERT); `apps` не импортирует infrastructure/config; аудит и изменение — в одной транзакции; UI использует существующие API S11025–S11029 и новые `/admin/proposals` S11030.
4. UI: только текстовые NiceGUI-компоненты (без `ui.html`/Markdown/HTML из данных); ошибки API — безопасным текстом; никаких секретов/токенов в data-полях.
5. Доки/контракт: событие `admin.mutation` action `proposal.dismiss` в `observability.md`, OpenAPI v1.10.0 (+2 path items), ADR-006 §4.4 + ER — тем же коммитом; `hw-*`/`.docs/` не трогать.

## Предусловия

- [x] S11029 закрыта: `test -f solution/sessions/archive/S11029_session.md` → exit 0; изменения в `feat-105-admin-panel`
- [x] Рабочая ветка `feat-105-admin-relations-ui` от кончика `feat-105-admin-panel`; `git branch --show-current` → она
- [x] `feat-105` в `state=active`; `make check` зелёный; инфра поднята, миграции на `ctrl_0004_admin_user_grant`, снимок/каталог/реестр доступны
- [x] Сессия СТАРТУЕТ: шапка → «◐ в работе», ARCH-GATE ✅ до кода (план + ADR-015; delta при отступлении)

## Задачи

### Task 1: API очереди заявок

- Отдельный порт `AdminProposals` + `PgAdminProposals` (`pg_admin_proposals.py`) и сборка в `composition/admin_runtime.py` + фасад `composition/runtime.py` (R3): список open-заявок (`hits = COUNT(*)` open-строк пары через window, `ORDER BY hits DESC, created_at DESC, proposal_id DESC`, `limit` 1..200 default 50), dismiss (`UPDATE agent_edge_proposals SET status='rejected' WHERE proposal_id=... AND status='open'`; отсутствие → 404, повтор/не-open → 409; не-int id → 422); аудит `proposal.dismiss` (before/after только `status`) в той же транзакции; под `registry_writer`, без DELETE/INSERT; `EdgeProposalStore` не тронут.
- `agent-api` (`/admin`, CSRF): `GET /admin/proposals` (query `limit`), `POST /admin/proposals/{proposal_id}/dismiss`; 401/403/404/409/422/503 безопасными JSON; событие `admin.mutation` action `proposal.dismiss`, `object_type=proposal`, `object_id=<proposal_id>` (R1).
- Тесты: unit + интеграция на реальной control-БД (список/сортировка/dismiss/аудит/CSRF/не-админ; DELETE запрещён грантами; заявки планировщика не ломаются — существующий `EdgeProposalStore` не тронут).

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/ -k "admin or proposal"   # passed
uv run pytest -q src/tests/integration/ -k "proposal or admin"   # passed (с инфрой)
```

### Task 2: UI «Бизнес-связи» и очередь заявок

- NiceGUI-раздел `/admin`: список рёбер/фильтры, форма черновика/новой версии (поля контракта: `edge_id` / `new_edge_id` для замены активного, таблицы/колонки, `join_type`, `cardinality`, `fanout_guard`, `mandatory_predicates`/`temporal`, `meaning`, `intent_tags`, `usage_notes`, `weight`, `domain`, `owner`), кнопки `activate`/`deprecate`, показ `reviewed_at`/`ci_report`/ошибок валидации и статуса авто-refresh; при замене активного ребра (`replace`) предупредить, что старая версия исчезает из active-вьюхи до активации новой (S11029/R3, BL-122); секция заявок (open) с `dismiss` и «создать связь по заявке» → предзаполнение формы черновика.
- Только текстовые NiceGUI-компоненты (без `ui.html`/`innerHTML`); ошибки — безопасным текстом.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/integration/test_frontend.py   # passed/нет регрессий
```

### Task 3: Ревью, отчёт и закрытие сессии

`progress.md` (4 секции), `docs/quality-document.md` (S11030), отчёт; `code-reviewer` после зелёного `make check`; `make close-session S=S11030 MSG=<файл>`; merge `feat-105-admin-relations-ui` → `feat-105-admin-panel` локально (без push). `feat-105` остаётся `active`; allowlist `feat-105`.

**✅ Самопроверка:**

```bash
make check   # EXIT=0
bash scripts/clean-state-check.sh . feat-105   # clean
git log --oneline -3; git branch --show-current
```

## Критерии приёмки

- [x] `GET /admin/proposals`, `POST /admin/proposals/{proposal_id}/dismiss` работают; dismiss = UPDATE status='rejected'; DELETE/INSERT заявок не используются; аудит в той же транзакции; CSRF/403/404/409/422/503; limit 1..200
- [x] UI «Бизнес-связи»: список/фильтры, форма черновика/новой версии, активация/деактивация, показ `reviewed_at`/`deferred: BL-026` и статуса авто-refresh; XSS-тесты зелёные
- [x] UI очереди заявок: список (`hits`/сортировка сервера), dismiss, «создать по заявке» — только предзаполнение формы (без серверного promote; заявка остаётся open)
- [x] Событие `admin.mutation` action `proposal.dismiss` в `observability.md`, OpenAPI v1.10.0, ADR-006 §4.4 + ER тем же коммитом
- [x] `make check` зелёный; `code-reviewer` пройден; отчёт заполнен; `make close-session S=S11030`; merge в `feat-105-admin-panel`; `feat-105` `active`

## Ловушки

1. **Серверный promote не делаем:** заявка не содержит Key-колонок/семантики — автосоздание ребра даст мусор; только предзаполнение формы, администратор заполняет остальное.
2. **DELETE заявок запрещён:** только `UPDATE status='rejected'`; не выдавать/не использовать DELETE, не ломать существующий INSERT планировщика.
3. **UI не дублирует валидацию:** ошибки сервера показывать безопасным текстом; не ходить в бизнес-БД; использовать только `/api/admin/*`.
4. **XSS:** контент заявок (`question_sample`) — недоверенные данные; только текстовые NiceGUI-компоненты, без HTML/Markdown.
5. **`edge_id`/поля формы:** не перезаписывать `edge_id`/`version`/`status` при предзаполнении из заявки; новая версия активного ребра — через backend-правила S11029.
6. **Многосессионная фича:** не закрывать `feat-105`; allowlist; ветки — из `feat-105-admin-panel`, merge обратно локально.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ violations (0 blocker, 5 warning, 4 note; findings внесены в план до кода: `admin.mutation` action `proposal.dismiss` вместо `admin.proposal.*`, статус `rejected` по ADR-006 §4.4 с дельтой в ADR/ER, отдельный порт `AdminProposals`/`PgAdminProposals` без сервисного слоя, сортировка/`hits = COUNT(*)` open-строк пары в SQL + `limit` 1..200, коды 404/409/422 и порядок guard admin→CSRF→объект, аудит без `question_sample`; rulings R1–R6 в плане; новых миграций/грантов/ADR не нужно) — architect canon-check 2026-12-25, план `solution/sessions/S11030_session.md`
- REVIEW-GATE: ✅ Ready to merge? Yes (0 Critical / 0 Important / 3 Minor → BL-123) — b345ba9..4e8cd89

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1 — очередь заявок (API/порт/адаптер):** `application/ports/admin.py` — `AdminProposals`/`AdminProposal`, статусы `open`/`rejected`, action `proposal.dismiss`, `object_type=proposal`, лимиты `ADMIN_PROPOSALS_LIMIT_DEFAULT=50`/`MAX=200`; `infrastructure/persistence/pg_admin_proposals.py` — `PgAdminProposals` (`registry_writer`, SELECT/UPDATE без DELETE/INSERT): `list_open` (open-строки, `hits = COUNT(*) OVER (PARTITION BY left_table, right_table)`, `ORDER BY hits DESC, created_at DESC, proposal_id DESC`, `LIMIT`), `dismiss` (`SELECT … FOR UPDATE` → проверка `open` → `UPDATE status='rejected'` → `append_audit` с before/after только `status`, без `question_sample`; 404/409, откат при сбое аудита); `composition/admin_runtime.py` (`proposals`, `list_proposals`/`dismiss_proposal`) и фасад `composition/runtime.py`; `apps/agent_api.py` — `GET /admin/proposals` (`limit` 1..200), `POST /admin/proposals/{proposal_id}/dismiss` (CSRF/Origin, 401/403/404/409/422/503, событие `admin.mutation`); `EdgeProposalStore`/`AdminRelationships` не тронуты.
  - **Task 2 — UI `/admin`:** раздел «Бизнес-связи» (фильтры статус/таблица/домен, карточки рёбер с полями, `reviewed_at`, `ci_report` `deferred: BL-026`, кнопки редактировать/активировать/вывести/заменить, предупреждение replace-окна R3/BL-122, форма черновика/новой версии с `edge_id`/`new_edge_id` и JSON-полями, показ статуса авто-refresh со ссылкой на «Каталог и схема»), «Очередь заявок» (open-список, `hits`, «Отклонить», «Создать связь по заявке» → только предзаполнение `left_table`/`right_table`, заявка остаётся open); только текстовые NiceGUI-компоненты, JS-транспорт с CSRF, safe-ошибки, reload/опрос refresh после мутаций.
  - **Коммиты:** `b615ec4` — очередь заявок (API, порт/адаптер, аудит, тесты, доки, старт сессии); `4e8cd89` — UI «Бизнес-связи» и очередь заявок. `make check` до ревью/закрытия — EXIT=0, **1787 passed / 16 skipped / 1 warning**.
  - **Доки/контракт:** OpenAPI v1.10.0 (+2 path items `/admin/proposals`, `/admin/proposals/{proposal_id}/dismiss`, схемы `Proposal`/`ProposalsResponse`/`ProposalDismissResponse`), `observability.md` v1.32 (`admin.mutation` action `proposal.dismiss`; семейство `admin.proposal.*` не вводится), ADR-006 §4.4 v1.19, ER v1.21 (`rejected` ставит админ через dismiss, `accepted` в MVP не пишется; частота = COUNT(*) open-строк пары), `DECISIONS.md` D-090, `BL-123`; миграции/гранты/ADR не менялись.
  - **Тесты:** `test_admin_proposals_api_unit.py` (7 функций / 8 кейсов), `test_admin_proposals_db.py` (3: HTTP list/сортировка/dismiss/аудит/событие/ошибки, гранты `registry_writer` + INSERT планировщика, откат при сбое аудита триггером), `test_frontend.py` (+3 S11030: script-литералы, XSS/рендер/формы/обработчики, `handle_result`/refresh-статус; всего 77), `test_admin_runtime.py` (сборка `PgAdminProposals`).
  - **Ревью:** `b345ba9..4e8cd89` — Ready to merge? **Yes** (0 Critical / 0 Important / 3 Minor → `solution/backlog/BL-123-s11030-review-minors.md`).
- Отклонения от плана:
  - По findings canon-check (R1–R6): событие — только `admin.mutation` action `proposal.dismiss` (не `admin.proposal.*`); статус `rejected` (словарь ADR-006 §4.4, `accepted` не пишется) с дельтой в ADR-006 §4.4 и ER; отдельный порт `AdminProposals`/`PgAdminProposals` без сервисного слоя; `hits = COUNT(*)` open-строк пары и сортировка/лимит в SQL; коды 404/409/422 и порядок guard admin→CSRF→объект, аудит без `question_sample`; OpenAPI v1.10.0, `observability.md` v1.32, `security.md`/`prd.md` без изменений; UI — текстовые компоненты, предупреждение replace-окна, заявка остаётся open после предзаполнения; новых миграций/грантов/ADR не потребовалось.
  - По ревью: Minor 1–3 (reload связей без текущих фильтров; нет теста tie-break `proposal_id DESC`; `GET /admin/proposals` без маппинга `AdminActionError`) осознанно перенесены в `BL-123`, вердикт ревью — Ready to merge? Yes.
- Перенесено в другие сессии:
  - **S11031** — E2E через Envoy (`/admin`), финальные факт-синки канона, ревью, `make verify-feature F=feat-105` и закрытие `feat-105`, merge в `milestone/target-arch`.
  - **Беклог:** BL-123 (Minor ревью S11030); остаются открытыми BL-122, BL-121, BL-120, BL-119, BL-118, BL-117, BL-099; серверный `promote`/`accepted` — сознательно вне MVP.
