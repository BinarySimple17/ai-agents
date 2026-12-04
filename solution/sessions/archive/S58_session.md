# S58 — Живая консоль прогона: дерево этапов и инспектор данных

Этап: веб-интерфейс агента (V5) | Владелец: агент | Зависимости: S50, S52, S54 | Оценка: 2.5 | Статус: ✅ 2026-12-04
Фичи: feat-033 — Живой интерфейс прогона: дерево FSM и инспектор данных; их dependencies уже в passing
Роль по фиче: закрывает feat-033 — финальная сессия, через make verify-feature

## ⚠️ Прочитай перед началом

Исполнитель — один агент в ветке `feat-033-runtime-console` (от `milestone/v5`). К старту
закрыты: S50 (agent-api SSE), S52 (страница агента NiceGUI), S54 (Envoy — единственная дверь),
S57 (артефакт ДЗ-06). Источник макета — интерактивный прототип владельца (2026-12-04):
трёхколоночная страница «двигатель в разрезе»: слева дерево FSM с циклами и эскалациями,
в центре ответ, справа переключатели и панели (лог, таблицы, связи, поля, решения, стоимость).

Сознательно НЕ делается: редактирование/перегенерация ответа, новые узлы FSM, изменение
семантики исходов, хранение настроек между разными устройствами, редизайн страниц `/login`
и сервиса auth, изменения Envoy-маршрутов (всё уже опубликовано S54).

### Правила для исполнителя

1. Данные процесса — только новые `step`-кадры из белого списка; `status`, `clarify`,
   `result`, `error` остаются без изменения semantics (обратная совместимость: gateway-тесты
   и клиенты S52).
2. Рендер данных (ответ, вердикты, имена таблиц/полей) — только текстовыми свойствами
   NiceGUI (`ui.label`, `ui.expansion`); `ui.html`/`ui.markdown`/`innerHTML` для данных
   запрещены — статический тест `test_frontend.py` это проверяет.
3. Источник таблиц/связей/полей — `plan_joins.verdict` (уже отфильтрован правами), `skeleton`
   и финальный `answer.sql`; вопрос, промпты модели и сырые тексты ошибок БД в кадры не попадают.
4. Настройки отображения — в серверной сессии (`FrontendRuntime.SessionStore`), не в
   localStorage: JS страницы остаётся транспортом SSE (канон S52), `storage_secret` NiceGUI
   сейчас не настроен.
5. Переходы FSM по-прежнему задаёт код (`orchestration`); UI только отображает события и
   не управляет маршрутом.

## Предусловия

- [x] S50, S52, S54 закрыты: `grep -E "^\| S(50|52|54) " solution/sessions.md` → ✅ в реестре
- [x] Фичи-зависимости `passing`: `feat-027`, `feat-029`, `feat-031` в `feature_list.json`
- [x] Сессия СТАРТУЕТ: статус шапки «◐ в работе»; ARCH-GATE резолвится до кода (canon-check
      architect, D-023/D-027)
- [x] `./init.sh` зелёный (baseline) — EXIT=0, 1237 passed, 1 skipped, ruff/lint-imports clean

## Задачи

### Task 1: каркас страницы и дерево этапов (без бэкенда)

- `src/apps/frontend.py`: `_build_agent_ui` — трёхколоночная раскладка (лента вопроса/ответа,
  левое дерево, правый инспектор). Слушатель `agent_event` регистрируется в контексте
  клиента страницы (регрессия C1 S52 не должна повториться).
- `src/apps/frontend_view.py`: чистые данные дерева — `STAGE_ORDER` (порядок содержательных
  узлов FSM), `stage_text` для неизвестных узлов (как есть), подписи маршрутов эскалаций;
  никакой логики DOM.
- Дерево: строка на узел (метка, статус, тайминг, деталь); состояния `idle/active/done/fail/
  retry/escalated` — CSS-классы; ретрай `diagnose_error → generate_sql` рисуется дугой
  (статическая CSS/JS-линия по координатам строк), эскалация `clarify` подсвечивается.
- Правый инспектор: переключатель «Полный режим» + индивидуальные; скрытие панели — из
  раскладки (не пустое место). Статический `<style>` (без подстановки данных) — через
  `ui.add_head_html`.
- Тесты: порядок/подписи этапов и неизвестный узел в `test_frontend.py`; статический запрет
  разметки для данных сохраняется.

**✅ Самопроверка:**

```bash
uv run ruff check src && uv run pytest src/tests/integration/test_frontend.py -q
# ожидаемо: ruff clean; frontend-тесты зелёные (без инфры)
```

---

### Task 2: SSE-событие `step` и телеметрия узлов

- `src/text_to_sql_agent/application/ports/tracer.py`: новый факт `EVENT_GRAPH_NODE_EXIT`
  (`graph.node.exit`; payload: `node`, `latency_ms` из `PAYLOAD_LATENCY_MS`, `retry_count`,
  `exit_kind` ∈ `ok/error/paused`) и `EVENT_SKELETON_BUILT` (`skeleton.built`; payload:
  `tables`, `join_edges` — пары `{from,to}` из `JoinPlan`). Семантику `graph.node`
  («содержательный узел вошёл», `ports/tracer.py:25`, ADR-002 §2) НЕ менять — ruling Q2:
  переопределение через `phase=exit` ломает OTel-спаны, console/pg-sink и `status`-кадр.
- `src/text_to_sql_agent/orchestration/graph.py`: в `_content_binder` — обёртка исполнения
  узла: выход (`graph.node.exit`) в `finally`, вызов `tracer.record` — в `try/except`
  (сейчас `record` внутри `finally` замаскировал бы исключение узла); `GraphInterrupt` →
  `exit_kind=paused` (пауза `clarify` не «done»), исключение → `error`, норма → `ok`.
  Вход остаётся `graph.node` без новых полей.
- `src/text_to_sql_agent/composition/run_events.py` (ruling Q1: прецедент проекции
  контракта в composition; lint-legal): `build_step_event(trace)` → dict белого списка:
  `node`, `phase` (`enter`/`exit`), `duration_ms`, `attempt` (из `retry_count`), `verdict`
  (код/статус, без сырого текста), `tables`, `join_edges`, `fields`, `cost_rub`. Проекция
  ТОЛЬКО по ключам; deny-by-default: событие вне списка источников → `None` (Q4);
  новые факты наследуют права `plan_joins` (ACL).
- Источники: `graph.node`/`graph.node.exit`, `plan_joins.verdict` (`candidate_tables`),
  `validate_sql.verdict` (`outcome`), `diagnose.verdict` (`error_class`, `retry_futile`),
  `execute.probe` (счётчики), `generate_sql.verdict` (число таблиц), `skeleton.built`,
  `llm.complete` (только `cost_rub`, без `model`/tokens — S9). `hit_edge_ids` — это `rel_id`,
  пары join берём из `skeleton.built`, не из вердикта plan_joins.
- `src/apps/agent_api.py`: `_stream_run` отдаёт `status` (без изменений, Q5) и `step`;
  heartbeat и терминальный кадр не задерживаются потоком step.
- `docs/api/agent-api-v1.openapi.yaml`: событие `step` в ОБЕИХ операциях (run и resume),
  схема `StepEvent` (описание полей, запрет PII/промптов), версия 1.2.0 → 1.3.0.
- Реестр событий синхронно: `docs/observability.md` (строки `graph.node.exit`,
  `skeleton.built`), `docs/diagrams/sequence-web-entry.md`, `c4-l2-container.md`.
- Тесты: `src/tests/unit/test_run_events.py` — белый список, отсутствие `user_id`, `detail`,
  `prompt`, `model`, неразрешённых таблиц, `None` для чужих событий; `test_graph.py` —
  exit на исключении, exit при паузе `clarify` не считается «done», вход не расширен;
  `test_agent_api_unit.py` — порядок кадров и терминал.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_run_events.py src/tests/unit/test_agent_api_unit.py src/tests/unit/test_graph.py -q
# ожидаемо: зелёные; в кадрах нет ключей prompt/message/detail/user_id/model
```

---

### Task 3: панели инспектора, сохранение настроек, полировка

- Панели: лог (последние N строк из `step`), таблицы (чипы с числом строк), связи (список
  `from → to` с кратностью), поля (таблица.поле + смысл), решения (вердикты plan/validate/
  diagnose/бюджет). Пустые панели показывают «—», не исчезают.
- `SessionStore` (`composition/frontend_runtime.py`): словарь настроек в `FrontendSession` +
  методы get/set; страница читает при рендере и пишет по переключению (переживает
  перезагрузку, TTL сессии 8 ч). **Ruling Q3**: `SessionStore` расширяется на режим
  `auth` — ленивое создание сессии настроек для `/` при наличии identity в ОБОИХ режимах
  (cookie `frontend_session` сейчас ставится только в dev-login, `frontend.py:229`;
  gateway-профиль — `FRONTEND_LOGIN_MODE: auth`, `docker-compose.yml:63`); токен не
  сохраняется, `app.storage.user` не используем. Синхронно — `ADR-012` §3.6 и docstring
  `frontend_runtime.py:8-10` в том же коммите. Переключатели — `ui.switch` (доступность
  с клавиатуры).
- Стоимость: в шапке — итог из `result.cost_rub`, во время прогона — последний известный
  `cost_rub` из step (если есть); выключение «Стоимость» убирает оба места.
- Полировка: `aria-live` для статуса/ответа, `prefers-reduced-motion` для пульсации,
  поведение при 320–1280 px (колонки складываются, ничего не обрезается).
- Layer 3: живой прогон через Envoy (вход → вопрос → дерево/цикл/эскалация → ответ),
  переключение панелей и перезагрузка.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/integration/test_frontend.py -q
make infra-up && make infra-gateway-up
# браузер: http://127.0.0.1:<GATEWAY_PORT>/ → прогон → переключатели → F5
```

## Критерии приёмки

- [x] Трёхколоночная страница: дерево FSM слева, ответ в центре, инспектор справа; на узкой
      ширине колонки складываются без горизонтального скролла.
- [x] Активный узел, тайминг, повтор (attempt) и эскалация уточнения видны в дереве; дуга
      ретрая отрисовывается для `diagnose_error → generate_sql`.
- [x] `step`-кадры содержат только поля белого списка; тест доказывает отсутствие
      `prompt/message/detail` и имён таблиц вне прав.
- [x] Настройки отображения сохраняются в серверной сессии и восстанавливаются после
      перезагрузки; выключенные разделы не занимают место.
- [x] `make check` зелёный; `make verify-feature F=feat-033` фиксирует evidence.
- [x] Ревью `code-reviewer` по диапазону `BASE..HEAD` пройдено, Critical закрыты.

## Ловушки

1. `ui.html`/`ui.markdown`/`innerHTML` для данных контракта запрещены статическим тестом —
   дерево и панели строить элементами NiceGUI и текстовыми свойствами; HTML только
   статический (стили).
2. `ui.on(EVENT_AGENT, …)` вне контекста клиента цепляется к фантомному script-клиенту
   (C1 S52) — регистрировать внутри `@ui.page`/клиента; регрессионный тест сохранить.
3. События `step` не должны обгонять терминальный кадр или ломать heartbeat: очередь
   сериализуется тем же потоком прогона; неизвестный trace → пропуск, не исключение.
4. Выход узла писать в `finally`, но сам `tracer.record` — в `try/except`: запись в `finally`
   иначе замаскирует исключение узла и изменит исход прогона; `GraphInterrupt` (пауза
   `clarify`) → `exit_kind=paused`, такой этап НЕ «done» (узел переисполнится на resume).
5. `attempt` — это `retry_count` гейта (инкремент кодом ребра), не число визитов: не
   прибавлять единицу повторно; сверить с `test_graph.py`/`test_diagnose.py`.
6. Утечка прав: таблицы/связи/поля только из вердикта `plan_joins` (ACL-фильтр) и финального
   ответа; при `degrade` SQL скрыт — панели не должны восстанавливать его из `Trace`.
7. `make new-session` на Windows через make может исказить кириллицу в TITLE — проверять
   фактическую шапку файла после создания (в S58 проверено).
8. verify-feature требует `state=active`: фича активирована на старте S58; не забыть
   `make verify-feature F=feat-033` перед закрытием.
9. `graph.node` — семантика «узел вошёл» (`ports/tracer.py:25`): не добавлять туда `phase`,
   `duration_ms` — это ломает OTel-спаны (`otel.py:471` закрывает узел на каждом входе),
   console/pg-sink и `status`-кадр (`agent_api.py:417`). Выход — только новый факт
   `graph.node.exit`.
10. В трейсе уже есть `PAYLOAD_ATTEMPT` = порядковый `llm.*`-вызов — payload выхода несёт
    `retry_count`, маппинг в `step.attempt` делает билдер; не путать эти величины.
11. Билдер без состояния: `cost_rub` из `llm.complete` — инкремент, суммирует страница;
    белый список — проекция по ключам (не `dict(trace.payload)` целиком): в вердиктах есть
    `user_id`, в `*.unavailable` — `detail`.
12. В режиме `auth` (gateway) cookie `frontend_session` не ставится — настройки без ленивого
    создания сессии для `/` (Q3) работают только в dev-режиме, Layer 3 их не проверит.

## Резолюции canon-check (2026-12-04)

Вердикт: `violations` — два пункта исходного плана нарушали контракты (семантика `graph.node`,
сессия настроек в auth-режиме). Поправки внесены в задачи выше; новый ADR не требуется.

- **Q1** место билдера: `composition/run_events.py` (прецедент проекции контракта в composition).
- **Q2** выход узла: ОТДЕЛЬНОЕ событие `graph.node.exit`, `graph.node` не переопределяется.
- **Q3** настройки: `SessionStore`, расширенный на auth-режим (ленивая сессия для `/`),
  не `app.storage.user` (нужен `storage_secret` — второй механизм состояния, ADR-012 §3.6).
- **Q4** белый список: проекция только ключей + deny-by-default + новые факты ⊆ прав
  `plan_joins` (ACL: `plan_joins_service.py:278`).
- **Q5** событие `status` остаётся без изменений; дерево потребляет только `step`.
- Findings: OTel-спаны/console/pg-sink/`status` — закрыты Q2; auth-режим — закрыт Q3;
  `finally`-маскировка и пауза `clarify` — закрыты правилом 4 и тестами Task 2;
  `user_id`/`detail` в payload — закрыты проекцией по ключам и негативными тестами;
  `rel_id` vs пары join — закрыт фактом `skeleton.built`; реестр событий и схемы — Task 2;
  `PAYLOAD_ATTEMPT` — `retry_count` в payload; `cost_rub` — инкремент `llm.complete`.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ violations → план поправлен по rulings Q1–Q5, findings закрыты (раздел «Резолюции canon-check») — solution/sessions/S58_session.md
- REVIEW-GATE: ✅ Ready to merge (Yes) — ревью 1 «With fixes» 0C/3I/5M → fix-волна `4736bbf` → скоуп-ревью «Yes» 0C/0I/4M (Minor → BL-083) | `f94223d..4736bbf`

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1 — каркас и дерево** (`a0e4f80`): трёхколоночная раскладка `/` (дерево слева,
    ответ в центре, инспектор справа), `STAGE_ORDER`/`stage_rows`/`duration_text` в
    `frontend_view.py` (idle/active/done/retry/escalated/fail, неизвестный узел «как есть»),
    дуга `diagnose_error → generate_sql` статическим JS по координатам строк, переключатели
    скрывают разделы из раскладки (`set_visibility`), `<style>`/скрипт — через
    `ui.add_head_html`; тесты порядка/подписей/неизвестного узла и структуры страницы.
  - **Task 2 — событие `step`** (`5671342`): `EVENT_GRAPH_NODE_EXIT` (latency_ms,
    retry_count, exit_kind ok/error/paused) и `EVENT_SKELETON_BUILT` (tables, join_edges) в
    порту трейсера; binder — запись выхода в `finally`, `tracer.record` в `try/except`
    (исключение узла не маскируется), `GraphInterrupt` → paused; `composition/run_events.py`
    — deny-by-default проекция по белому списку; `agent_api` отдаёт `status` (не изменён) и
    `step`, терминал/heartbeat не задерживаются; openapi 1.3.0 + `StepEvent`, реестр
    `observability.md`, `sequence-web-entry`/`c4-l2` синхронны. Тесты: 16 unit run_events
    (запрещённые ключи, чужие события, битые трейсы), binder error/paused/падающий трейсер,
    stale `retry_count`, порядок кадров SSE.
  - **Task 3 — панели, настройки, полировка** (`a0e4f80`): панели лог/таблицы/связи/поля/
    решения/стоимость (пустая — «—», не исчезает), стоимость в шапке из `result.cost_rub` и
    инкрементов `step`; `FrontendSession.settings` + `SessionStore.settings_for/set_setting`,
    ленивая сессия настроек в auth-режиме на `/` по identity (Q3), `FRONTEND_COOKIE_SECURE`;
    полировка — `aria-live`, `prefers-reduced-motion`, складывание колонок ≤1100 px.
  - **Fix-волна ревью** (`4736bbf`): escalated только по `exit_kind=paused` (clarify
    исполняется в каждом прогоне, повторный визит после резюма — interrupt, не retry);
    `finish()` помечает `fail` по последнему визиту (терминальные fail/rejected/
    budget_stop видны); `retry_count` в exit только для активной цели ретрая; ключи
    payload вердиктов — константы порта; единый Secure-флаг; reset «Полей»; full_mode
    синхронен. Регрессии: escalated/done, fail-терминал, switch→SessionStore, stale retry.
  - **Проверки:** `make check` EXIT=0 — 1270 passed / 1 skipped (с gateway-профилем),
    1262/13 (без); `make verify-feature F=feat-033` — evidence в `feature_list.json`.
  - **Layer 3 (живой прогон через Envoy):** вход `u_analyst` → `/` (cookie
    `frontend_session` создан лениво, auth-режим) → `POST /api/ask` → 41 кадр:
    `status`×10, `step`×30, `result`(done)×1; в `step` нет `user_id/detail/prompt/model/
    tokens/sql`; столбцы/связи — `orders, order_items, products`, `products→order_items`;
    6 cost-кадров; JSON-фреймы сверены скриптом (forbidden_hits=0).
- Отклонения от плана:
  - Панель «Поля» заполняется `answer.usage_notes` (смысл рёбер плана) — отдельного потока
    таблица.поле в прогоне нет, `StepEvent.fields` оставлен зарезервированным (openapi +
    docstring); ревью подтвердило намеренность, дубль с «Смыслом связей» — BL-083 п.1.
  - Введён `FRONTEND_COOKIE_SECURE` (Settings/.env.example/compose): в auth-режиме нужна
    cookie на http-двери локального контура; dev-вход переведён на тот же флаг (одна
    cookie — один механизм) — ADR-012 §3.6 синхронен.
  - `attempt` в exit = `retry_count` только при активной цели ретрая
    (`route_flags[FLAG_RETRY_TARGET]`), иначе 0 — иначе счётчик прилипал к последующим
    узлам; трактовка совпадает с `routing.attempts_used`.
  - Живой прогон не воспроизвёл цикл ретрая/эскалацию (первый прогон done без повторов);
    состояния retry/escalated/paused/fail покрыты unit/интеграционными тестами дерева и
    binder'а (paused по GraphInterrupt, fail по терминалу) — живая сцена ретрая остаётся
    ручной проверкой при следующем прогоне с ошибкой.
- Перенесено в другие сессии:
  - BL-083 (P3) — Minor-находки ревью: дубль «Поля»/«Смысл связей» (нужен продуктовый
    выбор), stale attempt внутри шагового цикла, отсутствие теста на reset «Полей»,
    литерал `candidate_tables` в `console_tracer.py`.
