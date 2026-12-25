# S11030 — Админ-контур: экран бизнес-связей и очередь заявок

Этап: целевая линия, батч админ-контура S11025–S11031 — интеграционная ветка `feat-105-admin-panel`, рабочая ветка `feat-105-admin-relations-ui` (от неё) | Владелец: агент | Зависимости: S11029 | Оценка: 1.0 | Статус: [ ] не начата
Фичи: feat-105 — Админ-контур: пользователи, права, каталог и связи; их dependencies уже в passing
Роль по фиче: продолжает feat-105 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент. План — [docs/plans/2026-12-24-agent-admin-panel.md](../../docs/plans/2026-12-24-agent-admin-panel.md). S11025–S11029 уже дали: ADR-015, миграцию/граниты/аудит, `/admin` каркас + Envoy, CSRF, пользователей/роли/права, каталог/схему/refresh-job и **backend реестра связей** (`GET/POST/PUT /admin/relationships`, `activate`/`deprecate`, валидации, транзакционная замена, авто-refresh, аудит).

Скоуп S11030 — UI связей и очередь заявок:
1. **API заявок (`agent-api`, `/admin`, CSRF для мутаций):** `GET /admin/proposals` (open, сортировка по `hits`/`created_at`), `POST /admin/proposals/{id}/dismiss` (UPDATE `status` — без DELETE; аудит `admin.proposal.dismiss` в той же транзакции); серверного `promote` нет.
2. **UI «Бизнес-связи»:** список рёбер (статус, таблицы/колонки, cardinality, вес, домен), фильтры по статусу/таблице/домену; форма черновика/новой версии (все поля контракта, валидационные сообщения API безопасным текстом); кнопки активировать/вывести, показ `reviewed_at` и `ci_report` (`deferred: BL-026`); показ статуса авто-refresh (ссылка/связь с разделом «Каталог и схема»).
3. **UI очереди заявок:** список open-заявок (`left_table`/`right_table`, `question_sample`, `hits`); «отклонить» → dismiss; «создать связь по заявке» → предзаполнение формы черновика (`left_table`/`right_table`, остальное — на заполнение администратором; без автосоздания).
4. **Тесты:** unit/интеграция (заявки: список/сортировка/dismiss/аудит/CSRF/не-админ; отсутствие DELETE), UI-тесты (без XSS/HTML из данных).

Сознательно НЕ делается: E2E/закрытие feat-105 (S11031); серверный promote/автосоздание ребра из заявки; DELETE заявок; полный CI-пайплайн/BL-026; новые поля/таблицы/миграции; настройки/глоссарий/дашборды; бизнес-БД.

### Правила для исполнителя

1. Рабочая ветка `feat-105-admin-relations-ui` от обновлённой `feat-105-admin-panel`; после закрытия — merge обратно в интеграционную ветку локально (без push/PR); `milestone/target-arch`/`dev`/`main` не трогать.
2. `feat-105` остаётся `active`; не закрывать; на закрытии — allowlist `bash scripts/clean-state-check.sh . feat-105`.
3. Границы: запись заявок — только UPDATE `status` под `registry_writer` (без DELETE/INSERT); `apps` не импортирует infrastructure/config; аудит и изменение — в одной транзакции; UI использует только существующие API S11025–S11029.
4. UI: только текстовые NiceGUI-компоненты (без `ui.html`/Markdown/HTML из данных); ошибки API — безопасным текстом; никаких секретов/токенов в data-полях.
5. Доки/контракт: события `admin.proposal.*` в `observability.md` тем же коммитом; затронутые части контракта API — тем же коммитом; `hw-*`/`.docs/` не трогать.

## Предусловия

- [ ] S11029 закрыта: `test -f solution/sessions/archive/S11029_session.md` → exit 0; изменения в `feat-105-admin-panel`
- [ ] Рабочая ветка `feat-105-admin-relations-ui` от кончика `feat-105-admin-panel`; `git branch --show-current` → она
- [ ] `feat-105` в `state=active`; `make check` зелёный; инфра поднята, миграции на `ctrl_0003_admin_contour`, снимок/каталог/реестр доступны
- [ ] Сессия СТАРТУЕТ: шапка → «◐ в работе», ARCH-GATE ✅ до кода (план + ADR-015; delta при отступлении)

## Задачи

### Task 1: API очереди заявок

- Порт/адаптер (расширение `AdminRelationships` или отдельный `AdminProposals`): список open-заявок (сортировка `hits DESC, created_at`), dismiss (`UPDATE agent_edge_proposals SET status='dismissed' WHERE proposal_id=...`; отсутствие/повтор — безопасные 404/409/идемпотентность); аудит `admin.proposal.dismiss` в той же транзакции; под `registry_writer`, без DELETE/INSERT.
- `agent-api` (`/admin`, CSRF): `GET /admin/proposals`, `POST /admin/proposals/{id}/dismiss`; 401/403/404/409 безопасными JSON.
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
uv run pytest -q src/tests/integration/test_frontend.py src/tests/unit/test_frontend_unit.py   # passed/нет регрессий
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

- [ ] `GET /admin/proposals`, `POST /admin/proposals/{id}/dismiss` работают; dismiss = UPDATE status; DELETE/INSERT заявок не используются; аудит в той же транзакции; CSRF/403/404
- [ ] UI «Бизнес-связи»: список/фильтры, форма черновика/новой версии, активация/деактивация, показ `reviewed_at`/`deferred: BL-026` и статуса авто-refresh; XSS-тесты зелёные
- [ ] UI очереди заявок: список, dismiss, «создать по заявке» — только предзаполнение формы (без серверного promote)
- [ ] События `admin.proposal.*` в `observability.md` тем же коммитом
- [ ] `make check` зелёный; `code-reviewer` пройден; отчёт заполнен; `make close-session S=S11030`; merge в `feat-105-admin-panel`; `feat-105` `active`

## Ловушки

1. **Серверный promote не делаем:** заявка не содержит Key-колонок/семантики — автосоздание ребра даст мусор; только предзаполнение формы, администратор заполняет остальное.
2. **DELETE заявок запрещён:** только `UPDATE status='dismissed'`; не выдавать/не использовать DELETE, не ломать существующий INSERT планировщика.
3. **UI не дублирует валидацию:** ошибки сервера показывать безопасным текстом; не ходить в бизнес-БД; использовать только `/api/admin/*`.
4. **XSS:** контент заявок (`question_sample`) — недоверенные данные; только текстовые NiceGUI-компоненты, без HTML/Markdown.
5. **`edge_id`/поля формы:** не перезаписывать `edge_id`/`version`/`status` при предзаполнении из заявки; новая версия активного ребра — через backend-правила S11029.
6. **Многосессионная фича:** не закрывать `feat-105`; allowlist; ветки — из `feat-105-admin-panel`, merge обратно локально.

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
