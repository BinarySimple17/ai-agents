# S11029 — Админ-контур: реестр связей — API и жизненный цикл

Этап: целевая линия, батч админ-контура S11025–S11031 — интеграционная ветка `feat-105-admin-panel`, рабочая ветка `feat-105-admin-relationships` (от неё) | Владелец: агент | Зависимости: S11028 | Оценка: 1.5 | Статус: [ ] не начата
Фичи: feat-105 — Админ-контур: пользователи, права, каталог и связи; их dependencies уже в passing
Роль по фиче: продолжает feat-105 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент. План — [docs/plans/2026-12-24-agent-admin-panel.md](../../docs/plans/2026-12-24-agent-admin-panel.md). S11025–S11028 уже дали: ADR-015, control-миграцию (включая CHECK `status <> 'active' OR join_operator = '='` и гранты `registry_writer` без DELETE на реестре/заявках), `/admin` каркас + Envoy, CSRF, пользователей/роли/права, каталог/схему и единую refresh-задачу (с авто-постановкой после мутаций каталога).

Скоуп S11029 — реестр связей (backend/API/жизненный цикл; экран и заявки — S11030):
1. **Сервис/порт `AdminRelationships` (`agent-api`):** чтение всех строк `agent_relationships` (не только active-вьюха); CRUD и жизненный цикл `draft → active → deprecated` + `replaced_by`; запись только через `registry_writer` (без DELETE); аудит всех мутаций в той же транзакции.
2. **API (`/admin`, CSRF на мутациях):** `GET /admin/relationships` (все статусы; фильтры по статусу/таблице/домену), `POST /admin/relationships` (создать `draft`, валидный `edge_id`), `PUT /admin/relationships/{edge_id}` (правка черновика; правка активного — новая версия по правилам), `POST /admin/relationships/{edge_id}/activate`, `POST /admin/relationships/{edge_id}/deprecate`.
3. **Правила/валидация (DOMAIN/application service, unit-тестируемо):** таблицы ∈ `agent_data_sources` и снимке; колонки ∈ снимке; `join_operator='='` (контракт v1 + CHECK); `join_type ∈ {inner,left}`; `cardinality ∈ {1:1,1:n,n:1,n:m}`; `fanout_guard=true` только для `1:n`/`n:1`; `weight > 0`; непустые `meaning`, `domain`, `owner`; `edge_id` формат `[a-z0-9_]+` и уникальность; `mandatory_predicates`/`temporal`/`intent_tags` — по контракту ADR-006.
4. **Жизненный цикл/транзакции:** активация только из `draft` после валидации; `reviewed_at=now()`, `ci_report={"deferred":"BL-026"}`; правка активного = INSERT новой версии (`version+1`, `draft`) + UPDATE старой (`deprecated`, `replaced_by=<new>`) в одной транзакции; deprecate — `status='deprecated'` (+ `replaced_by` при наличии замены); повторные переходы — предсказуемые 400/409; DELETE не используется.
5. **Авто-refresh:** после успешной активации/деактивации/замены — поставить refresh-job, если активного нет (сервис S11028; вернуть job/статус), HTTP-ответ не ждёт завершения job; `GraphSyncRunner.ensure_synced` остаётся страховкой.
6. **Тесты:** unit (валидации, граничные кейсы, переходы), интеграция (реальная control-БД: lifecycle, транзакционная замена, active-вьюха только active, CHECK, `settings_version('relationships')`, `registry_writer` без DELETE, аудит, авто-refresh, конфликт `edge_id` 409/400).

Сознательно НЕ делается: UI «Бизнес-связи» и очередь заявок `agent_edge_proposals` (S11030), E2E/закрытие feat-105 (S11031); полный CI-пайплайн рёбер/BL-026 (`ci_report` — только `deferred`); DELETE рёбер; серверный promote заявок; настройки/глоссарий/дашборды; бизнес-БД/миграции.

### Правила для исполнителя

1. Рабочая ветка `feat-105-admin-relationships` от обновлённой `feat-105-admin-panel`; после закрытия — merge обратно в интеграционную ветку локально (без push/PR); `milestone/target-arch`/`dev`/`main` не трогать.
2. `feat-105` остаётся `active`; не закрывать; на закрытии — allowlist `bash scripts/clean-state-check.sh . feat-105`.
3. Границы: запись реестра — только `registry_writer` (без DELETE); `agent_relationships_active` — существующая вьюха, не менять её семантику; планировщик/граф не трогать, кроме переиспользования портов/валидаторов; аудит в той же транзакции.
4. Сделки атомарны: правка активного = новая версия + deprecated старой в одной транзакции; при любой ошибке — rollback без частичной записи; `edge_id`-конфликт — 409 безопасным текстом.
5. Валидация fail-closed: неизвестная таблица/колонка/недопустимый `join_operator`/cardinality — 400 без частичной записи; не сохранять deprecated-строку с `replaced_by` на несуществующую.
6. Доки/контракт: события `admin.relationship.*` в `observability.md` тем же коммитом; затронутые части контракта API — тем же коммитом; `hw-*`/`.docs/` не трогать.

## Предусловия

- [ ] S11028 закрыта: `test -f solution/sessions/archive/S11028_session.md` → exit 0; изменения в `feat-105-admin-panel`
- [ ] Рабочая ветка `feat-105-admin-relationships` от кончика `feat-105-admin-panel`; `git branch --show-current` → она
- [ ] `feat-105` в `state=active`; `make check` зелёный; инфра поднята, миграции на `ctrl_0003_admin_contour`, снимок/каталог доступны
- [ ] Сессия СТАРТУЕТ: шапка → «◐ в работе», ARCH-GATE ✅ до кода (план + ADR-015; ruling по MVP-гейту рёбер)

## Задачи

### Task 1: Доменные правила валидации рёбер

- Выделить чистые правила валидации (domain/application service): поля ребра, `edge_id` формат/уникальность, таблицы/колонки по снимку/каталогу, `join_type`, `join_operator='='`, `cardinality`/`fanout_guard`, `weight>0`, `meaning/domain/owner`, `mandatory_predicates`/`temporal`/`intent_tags`; отдельные ошибки 400 (валидация) / 409 (конфликт/дубль).
- Переходы: активация только из `draft` после валидации (`reviewed_at=now()`, `ci_report={"deferred":"BL-026"}`); правка активного — новая версия `version+1` (`draft`) + `deprecated`/`replaced_by` старой; deprecate; повторные переходы — 400/409; DELETE запрещён.
- Unit-тесты валидаций/переходов (без IO) + граничные кейсы (`1:1`/`n:m` + `fanout_guard=true` → отказ; несуществующая колонка/таблица; `join_operator='<>'`; пустой `meaning`; `replaced_by` на несуществующий edge).

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/ -k "relationship or edge_validation or admin"   # passed
```

### Task 2: Адаптер и API реестра

- Порт `AdminRelationships` + PG-адаптер (`registry_writer`): list (все статусы, фильтры), get, insert, update, транзакционная замена активного (новая версия + deprecated старой + `replaced_by` в одной транзакции); ошибки БД — безопасный текст; нет DELETE.
- `agent-api` (`/admin`, CSRF на мутациях): `GET /admin/relationships`, `POST /admin/relationships`, `PUT /admin/relationships/{edge_id}`, `POST /admin/relationships/{edge_id}/activate`, `POST /admin/relationships/{edge_id}/deprecate`; возвраты/статусы — понятные, без утечки деталей инфраструктуры.
- Аудит `admin.relationship.*` в той же транзакции (before/after); после успешной активации/деактивации/замены — поставить refresh-job если активного нет (сервис S11028; вернуть job/статус), не блокируя HTTP-ответ.
- Интеграционные тесты на реальной control-БД: lifecycle, транзакционная замена (старая `deprecated` + `replaced_by`, active-вьюха показывает только новую active), триггер `settings_version('relationships')` растёт, `registry_writer` не может DELETE, аудит, авто-refresh, конфликт `edge_id` 409, rollback при сбое.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/ -k "admin or relationship"   # passed
uv run pytest -q src/tests/integration/ -k "relationship or admin"   # passed (с инфрой)
```

### Task 3: Ревью, отчёт и закрытие сессии

`progress.md` (4 секции), `docs/quality-document.md` (S11029), отчёт; `code-reviewer` после зелёного `make check`; `make close-session S=S11029 MSG=<файл>`; merge `feat-105-admin-relationships` → `feat-105-admin-panel` локально (без push). `feat-105` остаётся `active`; allowlist `feat-105`.

**✅ Самопроверка:**

```bash
make check   # EXIT=0
bash scripts/clean-state-check.sh . feat-105   # clean
git log --oneline -3; git branch --show-current
```

## Критерии приёмки

- [ ] `GET/POST/PUT /admin/relationships`, `activate`/`deprecate` работают; валидация по снимку/каталогу; конфликты 400/409; `DELETE` не используется
- [ ] Жизненный цикл: `draft → active → deprecated` + `replaced_by`; правка активного — новая версия + deprecated старой в одной транзакции; `reviewed_at`, `ci_report={"deferred":"BL-026"}`; active-вьюха видит только active; CHECK `join_operator='='`
- [ ] `settings_version('relationships')` растёт; после активации/деактивации/замены ставится refresh-job (если свободен); `registry_writer` без DELETE; аудит в той же транзакции
- [ ] События `admin.relationship.*` в `observability.md` тем же коммитом
- [ ] `make check` зелёный; `code-reviewer` пройден; отчёт заполнен; `make close-session S=S11029`; merge в `feat-105-admin-panel`; `feat-105` `active`

## Ловушки

1. **DELETE вместо устаревания:** канон запрещает DELETE реестра; правка активного — только новая версия + `deprecated`/`replaced_by` в одной транзакции; тест «DELETE запрещён» остаётся.
2. **Неполная замена:** если INSERT новой версии/UPDATE старой не атомарны, возможны две active-строки или `replaced_by` на черновик — проверить транзакцией и тестом (rollback при сбое).
3. **`fanout_guard`/`cardinality`:** `fanout_guard=true` допустим только для `1:n`/`n:1` (иначе валидатор/планировщик упадут позже); проверять на вводе.
4. **`mandatory_predicates`:** сервис должен сохранять JSON-контракт (объект по edge_id/предикаты), не превращать в строку; валидировать структуру.
5. **Знания после изменения рёбер:** без `index-knowledge` relationship-доки устареют; авто-постановка full refresh (S11028) — обязательна (не только `ensure_synced` графа).
6. **Регистр/формат `edge_id`:** не ломать существующие ID (`e_customers_orders` и т.п.), проверять уникальность/паттерн; не переиспользовать `edge_id` deprecated-строки.
7. **Многосессионная фича:** не закрывать `feat-105`; allowlist; ветки — из `feat-105-admin-panel`, merge обратно локально.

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
