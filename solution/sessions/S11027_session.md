# S11027 — Админ-контур: роли и матрица прав

Этап: целевая линия, батч админ-контура S11025–S11031 — интеграционная ветка `feat-105-admin-panel`, рабочая ветка `feat-105-admin-permissions` (от неё) | Владелец: агент | Зависимости: S11026 | Оценка: 1.0 | Статус: [ ] не начата
Фичи: feat-105 — Админ-контур: пользователи, права, каталог и связи; их dependencies уже в passing
Роль по фиче: продолжает feat-105 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент. План — [docs/plans/2026-12-24-agent-admin-panel.md](../../docs/plans/2026-12-24-agent-admin-panel.md). S11025–S11026 уже дали: ADR-015, control-миграцию (`agent_permissions`/`agent_user_roles` с `granted_by/at`, аудит, расширенные гранты `registry_writer`), `/admin` каркас + Envoy, CSRF-чек, админ-методы `auth`, управление пользователями и привязкой ролей, read-only `GET /admin/roles`.

Скоуп S11027 — матрица прав `agent_permissions`:
1. **Сервис/порт `AdminPermissions` (`agent-api`):** чтение/запись `agent_permissions` (роль → таблица → колонки) под `registry_writer`; аудит в той же транзакции; `updated_by` = actor, `updated_at = now()`.
2. **API (`/admin`, CSRF для мутаций):** `GET /admin/permissions` (все или фильтр `role`), `PUT /admin/permissions` (`role`, `table_name`, `columns`), `DELETE /admin/permissions/{role}/{table_name}`.
3. **Валидация и кодек:** `table_name` ∈ `agent_data_sources` и снимок; `columns` — `*` или список существующих колонок снимка; нормализация/сериализация CSV — только существующий кодек `_normalize_columns` (без новых парсеров; при необходимости вынести в общий helper без изменения семантики); fail-closed 4xx без частичной записи.
4. **UI `/admin`:** раздел «Роли и права» — список ролей (`GET /api/admin/roles`), матрица роль×таблица×колонки (добавить/изменить/удалить право), валидационные сообщения.
5. **Тесты:** unit/интеграция (валидация, CSV, `updated_by`, аудит, `settings_version('permissions')` растёт, изменение прав видно следующему запросу агента — NFR-5, DELETE права поднимает счётчик), UI-тесты.

Сознательно НЕ делается: каталог/схема/refresh-job (S11028), связи/заявки (S11029–S11030), E2E/закрытие feat-105 (S11031); управление пользователями/ролями пользователя — уже в S11026; превью эффективных прав — вне MVP; настройки/глоссарий/дашборды; DDL/SQL над business-БД; новая роль/схема/парсер CSV.

### Правила для исполнителя

1. Рабочая ветка `feat-105-admin-permissions` от обновлённой `feat-105-admin-panel`; после закрытия — merge обратно в интеграционную ветку локально (без push/PR); `milestone/target-arch`/`dev`/`main` не трогать.
2. `feat-105` остаётся `active`; не закрывать; на закрытии — allowlist `bash scripts/clean-state-check.sh . feat-105`.
3. Границы: запись `agent_permissions` — только `registry_writer`; `apps` не импортирует infrastructure/config; аудит и изменение — в одной транзакции; права по-прежнему читаются агентом через существующие адаптеры/триггеры, не менять семантику.
4. Валидация fail-closed: неизвестная таблица/колонка → безопасная ошибка 4xx без записи; роль/имя таблицы — ограниченная длина/формат; не допускать `table_name` вне каталога/снимка.
5. Доки/контракт: события `admin.permission.*` в `observability.md` тем же коммитом; затронутые части контракта API — тем же коммитом; `hw-*`/`.docs/` не трогать.

## Предусловия

- [ ] S11026 закрыта: `test -f solution/sessions/archive/S11026_session.md` → exit 0; изменения в `feat-105-admin-panel`
- [ ] Рабочая ветка `feat-105-admin-permissions` от кончика `feat-105-admin-panel`; `git branch --show-current` → она
- [ ] `feat-105` в `state=active`; `make check` зелёный; инфра поднята, миграции на `ctrl_0003_admin_contour`, снимок схемы доступен
- [ ] Сессия СТАРТУЕТ: шапка → «◐ в работе», ARCH-GATE ✅ до кода (план + ADR-015; delta при отступлении)

## Задачи

### Task 1: Сервис и API матрицы прав

- Порт `AdminPermissions` + PG-адаптер (`registry_writer`): list (all/role), upsert (`role`, `table_name`, `columns`, `updated_by`, `updated_at`), delete (`role`, `table_name`); ошибки БД — безопасный текст.
- Валидация: таблица ∈ `agent_data_sources` и снимок; `columns='*'` допустим; именованные колонки ∈ колонки снимка (нормализация/сравнение как в существующем кодеке); непустые/ограниченные `role`/`table_name`; 400/404/409 безопасными JSON.
- Аудит `admin.permission.upsert/delete` (before/after) в той же транзакции.
- `agent-api` (`/admin`, CSRF): `GET /admin/permissions` (фильтр `role`), `PUT /admin/permissions`, `DELETE /admin/permissions/{role}/{table_name}`; `GET /admin/roles` (из S11026) при необходимости расширить сводкой (без тяжёлых запросов).
- Тесты: unit/интеграция (валидация таблиц/колонок, `*`/список, CSV через существующий кодек, `updated_by` = actor, аудит, `settings_version('permissions')` растёт и при DELETE, изменение прав видно следующему запросу — существующие тесты NFR-5 не сломаны, CSRF).

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/ -k "permission or admin"   # passed
uv run pytest -q src/tests/integration/ -k "permission or admin"   # passed (с инфрой)
```

### Task 2: UI «Роли и права»

- NiceGUI-раздел `/admin`: список ролей, таблица/матрица «роль → таблица → колонки» (добавить/изменить/удалить право), выбор таблицы из каталога/снимка, поле колонок с подсказкой формата (`*` или список), отображение ошибок валидации безопасным текстом; только текстовые NiceGUI-компоненты (без `ui.html`/`innerHTML`).

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/integration/test_frontend.py src/tests/unit/test_frontend_unit.py   # passed/нет регрессий
```

### Task 3: Ревью, отчёт и закрытие сессии

`progress.md` (4 секции), `docs/quality-document.md` (S11027), отчёт; `code-reviewer` после зелёного `make check`; `make close-session S=S11027 MSG=<файл>`; merge `feat-105-admin-permissions` → `feat-105-admin-panel` локально (без push). `feat-105` остаётся `active`; allowlist `feat-105`.

**✅ Самопроверка:**

```bash
make check   # EXIT=0
bash scripts/clean-state-check.sh . feat-105   # clean
git log --oneline -3; git branch --show-current
```

## Критерии приёмки

- [ ] `GET/PUT/DELETE /admin/permissions` работают; валидация таблиц/колонок по каталогу/снимку; CSV через существующий кодек `_normalize_columns`; `updated_by`/`updated_at`; аудит в той же транзакции; fail-closed 4xx
- [ ] `settings_version('permissions')` растёт при PUT и DELETE; изменение прав действует со следующего запроса агента; существующие тесты прав/NFR-5 зелёные
- [ ] UI раздела «Роли и права» (матрица, редактирование/удаление, ошибки); XSS-тесты зелёные
- [ ] События `admin.permission.*` в `observability.md` тем же коммитом
- [ ] `make check` зелёный; `code-reviewer` пройден; отчёт заполнен; `make close-session S=S11027`; merge в `feat-105-admin-panel`; `feat-105` `active`

## Ловушки

1. **Второй CSV-парсер:** только существующий кодек `_normalize_columns`; не вводить новую семантику разбора (BL-014/BL-029).
2. **Валидация по снимку, а не по business-БД:** колонки брать из `agent_schema_snapshot` (через существующий store), таблицу — из `agent_data_sources`; не ходить в business-БД напрямую.
3. **DELETE и счётчик:** удаление строки прав обязано поднимать `settings_version('permissions')` (триггер уже есть) — проверить тестом.
4. **Частичная запись:** при ошибке валидации/БД не оставлять изменение без аудита; транзакция на изменение+аудит.
5. **UI:** не использовать `ui.html`/Markdown/HTML из данных; только текстовые поля NiceGUI.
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
