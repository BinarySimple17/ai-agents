# S11028 — Админ-контур: бизнес-связи и очередь заявок

Этап: целевая линия, батч админ-контура S11025–S11029 — интеграционная ветка `feat-105-admin-panel`, рабочая ветка `feat-105-admin-relationships` (от неё) | Владелец: агент | Зависимости: S11027 | Оценка: 2.0 | Статус: [ ] не начата
Фичи: feat-105 — Админ-контур: пользователи, права, каталог и связи; их dependencies уже в passing
Роль по фиче: продолжает feat-105 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент. План — [docs/plans/2026-12-24-agent-admin-panel.md](../../docs/plans/2026-12-24-agent-admin-panel.md). S11025–S11027 уже дали: ADR-015, control-миграцию (включая CHECK `status <> 'active' OR join_operator = '='` и гранты `registry_writer` без DELETE на реестре/заявках), `AdminDirectory`/`AdminAuditLog`, `/admin` каркас + Envoy, CSRF, пользователей/роли/права, каталог/схему и единую refresh-задачу (с авто-постановкой после мутаций каталога).

Скоуп S11028 — реестр бизнес-связей и заявки:
1. **Сервис/порт `AdminRelationships` (`agent-api`):** чтение всех строк `agent_relationships` (не только active-вьюха) и `agent_edge_proposals`; CRUD и жизненный цикл `draft → active → deprecated` + `replaced_by`; валидация по снимку/каталогу; аудит всех мутаций; запись только через `registry_writer` (без DELETE).
2. **API:** `GET/POST /admin/relationships`, `PUT /admin/relationships/{edge_id}`, `POST /admin/relationships/{edge_id}/activate`, `POST /admin/relationships/{edge_id}/deprecate`; `GET /admin/proposals`, `POST /admin/proposals/{id}/dismiss`. «Создать связь по заявке» — предзаполнение формы черновика в UI (без серверного promote).
3. **Правила жизненного цикла/валидации:** таблицы ∈ `agent_data_sources` и снимке; колонки ∈ снимке; `join_operator='='` (контракт v1 + CHECK); `join_type ∈ {inner,left}`; `cardinality ∈ {1:1,1:n,n:1,n:m}` (согласовано с `fanout_guard`: true только для `1:n`/`n:1`, иначе 400); `weight > 0`; непустые `meaning`, `domain`, `owner`; `edge_id` уникален, формат `[a-z0-9_]+`; `mandatory_predicates`/`temporal`/`intent_tags` — по контракту ADR-006; правка активного ребра — INSERT новой версии (`version+1`, `status='draft'`) + UPDATE старой (`status='deprecated'`, `replaced_by=<new>`) в одной транзакции; активация — только после валидации, заполнять `reviewed_at=now()`, `ci_report` честно (`{"deferred":"BL-026"}`); вывод из эксплуатации — `status='deprecated'`, `replaced_by` при наличии замены; DELETE запрещён.
4. **Авто-refresh:** после успешной активации/деактивации (и правки активного через новую версию) — поставить refresh-job, если активного нет (как S11027); `GraphSyncRunner.ensure_synced` остаётся страховкой; знания/граф догоняют без ручной рутины; статус job виден в UI.
5. **UI «Бизнес-связи»:** список с фильтром по статусу/таблице/домену, форма создания/редактирования черновика, активация/деактивация, просмотр очереди заявок (dismiss + «создать по заявке» → форма с предзаполнением).
6. Тесты: unit/интеграция (валидации, транзакционная замена, active-вьюха видит только active, CHECK `join_operator`, триггер `settings_version('relationships')`, аудит, 409/400, авто-refresh), UI-тесты.

Сознательно НЕ делается: E2E/закрытие feat-105 (S11029); полный CI-пайплайн рёбер/BL-026 (`ci_report` — только `deferred`); DELETE рёбер/заявок; серверный promote заявок; настройки/глоссарий/дашборды; изменение бизнес-БД/миграций (кроме отмеченного в S11025).

### Правила для исполнителя

1. Рабочая ветка `feat-105-admin-relationships` от обновлённой `feat-105-admin-panel`; после закрытия — merge обратно в интеграционную ветку локально (без push/PR); `milestone/target-arch`/`dev`/`main` не трогать.
2. `feat-105` остаётся `active`; не закрывать; на закрытии — allowlist `bash scripts/clean-state-check.sh . feat-105`.
3. Границы: запись реестра — только `registry_writer` (без DELETE); `agent_relationships_active` — существующая вьюха, не менять её семантику; планировщик/граф не трогать, кроме переиспользования портов/валидаторов; аудит в той же транзакции.
4. Сделки атомарны: правка активного = новая версия + deprecated старой в одной транзакции; при любой ошибке — rollback без частичной записи; конcurrency/уникальность `edge_id` — 409 безопасным текстом.
5. Доки/контракт: обновить `observability.md` (события `admin.relationship.*`, `admin.proposal.*` — тем же коммитом), `docs/api`/краткое описание API при необходимости; ADR-015/ER/security в S11025 уже синхронизированы — только факты при отклонениях; `hw-*`/`.docs/` не трогать.

## Предусловия

- [ ] S11027 закрыта: `test -f solution/sessions/archive/S11027_session.md` → exit 0; изменения в `feat-105-admin-panel`
- [ ] Рабочая ветка `feat-105-admin-relationships` от кончика `feat-105-admin-panel`; `git branch --show-current` → она
- [ ] `feat-105` в `state=active`; `make check` зелёный; инфра поднята, миграции на `ctrl_0003_admin_contour`, снимок и каталог доступны
- [ ] Сессия СТАРТУЕТ: шапка → «◐ в работе», ARCH-GATE ✅ до кода (план + ADR-015; ruling по MVP-гейту рёбер)

## Задачи

### Task 1: Домен/сервис валидации рёбер и заявок

- Выделить чистые правила валидации (domain/application service): поля ребра, `edge_id` формат/уникальность, таблицы/колонки по снимку и каталогу, `join_type`, `join_operator='='`, `cardinality`/`fanout_guard`, `weight>0`, `meaning/domain/owner`, `mandatory_predicates`/`temporal`/`intent_tags`; отдельные ошибки 400 (валидация) / 409 (конфликт/дубль).
- Резолв active-статуса: активация только из `draft` после валидации; правка активного — создание новой версии (`version+1`, `draft`) + `deprecated`/`replaced_by` старой в одной транзакции; повторная активация/деактивация — предсказуемые 409/400; `reviewed_at=now()`, `ci_report={"deferred":"BL-026"}`.
- Unit-тесты валидаций и переходов (без IO) + граничные кейсы (`1:1`/`n:m` + `fanout_guard=true` → отказ; несуществующая колонка/таблица; `join_operator='<>'`; пустой `meaning`).

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/ -k "relationship or edge_validation or admin"   # passed
```

### Task 2: Адаптер и API реестра/заявок

- Порт `AdminRelationships` + PG-адаптер (`registry_writer`): list (все статусы, фильтры), get, insert, update, транзакционная замена активного, list/update proposals; ошибки БД — безопасный текст; нет DELETE.
- `agent-api` (`/admin`, CSRF на мутациях):
  - `GET /admin/relationships`, `POST /admin/relationships` (создать `draft`, генерировать/принять валидный `edge_id`), `PUT /admin/relationships/{edge_id}` (правка черновика; правка активного → новая версия/замена по правилам), `POST /admin/relationships/{edge_id}/activate`, `POST /admin/relationships/{edge_id}/deprecate`;
  - `GET /admin/proposals` (open, сортировка по hits/created_at), `POST /admin/proposals/{id}/dismiss` (UPDATE `status`; DELETE не используется);
  - аудит `admin.relationship.*`/`admin.proposal.*` в той же транзакции (before/after);
  - после успешной активации/деактивации/замены — поставить refresh-job если активного нет (сервис S11027; вернуть job/статус), HTTP-ответ не ждёт завершения job.
- Интеграционные тесты на реальной control-БД: lifecycle, транзакционная замена (старая deprecated + ссылка `replaced_by`, active-вьюха показывает только новую active), триггер `settings_version('relationships')` растёт, `registry_writer` не может DELETE, аудит, авто-refresh, конфликт `edge_id` 409.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/ -k "admin or relationship"   # passed
uv run pytest -q src/tests/integration/ -k "relationship or admin"   # passed (с инфрой)
```

### Task 3: UI «Бизнес-связи»

- NiceGUI-раздел `/admin`: список рёбер (статус, таблицы, cardinality, вес, домен), фильтры; форма черновика/новой версии (все поля контракта, валидационные сообщения), кнопки активировать/вывести, показ `deferred: BL-026`/`reviewed_at`; секция заявок (open, hits) с «отклонить» и «создать связь по заявке» (предзаполнение формы без серверного promote); показ статуса авто-refresh и ссылка на раздел «Каталог и схема».
- Только текстовые NiceGUI-компоненты (без `ui.html`/`innerHTML`).

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/integration/test_frontend.py src/tests/unit/test_frontend_unit.py   # passed/нет регрессий
```

### Task 4: Ревью, отчёт и закрытие сессии

`progress.md` (4 секции), `docs/quality-document.md` (S11028), отчёт; `code-reviewer` после зелёного `make check`; `make close-session S=S11028 MSG=<файл>`; merge `feat-105-admin-relationships` → `feat-105-admin-panel` локально (без push). `feat-105` остаётся `active`; allowlist `feat-105`.

**✅ Самопроверка:**

```bash
make check   # EXIT=0
bash scripts/clean-state-check.sh . feat-105   # clean
git log --oneline -3; git branch --show-current
```

## Критерии приёмки

- [ ] `GET/POST/PUT /admin/relationships`, `activate`/`deprecate`, `GET /admin/proposals`, `dismiss` работают; валидация по снимку/каталогу; конфликты 400/409; `DELETE` не используется
- [ ] Жизненный цикл: `draft → active → deprecated` + `replaced_by`; правка активного — новая версия + deprecated старой в одной транзакции; `reviewed_at`, `ci_report={"deferred":"BL-026"}`; active-вьюха видит только active; CHECK `join_operator='='`
- [ ] `settings_version('relationships')` растёт; после активации/деактивации/замены ставится refresh-job (если свободен); `registry_writer` без DELETE; аудит в той же транзакции
- [ ] UI «Бизнес-связи» + заявки (dismiss, предзаполнение формы); XSS-тесты зелёные
- [ ] `make check` зелёный; `code-reviewer` пройден; отчёт заполнен; `make close-session S=S11028`; merge в `feat-105-admin-panel`; `feat-105` `active`

## Ловушки

1. **DELETE вместо устаревания:** канон запрещает DELETE реестра/заявок; правка активного — только новая версия + `deprecated`/`replaced_by` в одной транзакции; тест «DELETE запрещён» остаётся.
2. **Неполная замена:** если INSERT новой версии/UPDATE старой не атомарны, возможны две active-строки или `replaced_by` на черновик — проверить транзакцией и тестом (rollback при сбое).
3. **`fanout_guard`/`cardinality`:** `fanout_guard=true` допустим только для `1:n`/`n:1` (иначе валидатор/планировщик упадут позже); проверять на вводе.
4. **`mandatory_predicates`:** форма/сервис должны сохранять JSON-контракт (объект по edge_id/предикаты), не превращать в строку; валидировать структуру.
5. **Знания после изменения рёбер:** без `index-knowledge` relationship-доки устареют; авто-постановка full refresh из S11027 — обязательна (не только `ensure_synced` графа).
6. **Регистр/формат `edge_id`:** не ломать существующие ID (`e_customers_orders` и т.п.), проверять уникальность и паттерн; не переиспользовать `edge_id` deprecated-строки.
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
