# S11033 — Админка: редизайн UI/UX

Этап: целевая линия, live-волна UI/UX админ-контура (`/admin`); ветка `harness/admin-ui-redesign` от `milestone/target-arch` (`2d6c948`) | Владелец: агент | Зависимости: S11032 | Оценка: 1.0 | Статус: ◐ в работе
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент. `feat-105` (админ-контур) закрыт (`passing`), страница `/admin` работает и покрыта тестами, но её UI — сырой набор NiceGUI-карточек без собственных стилей: все секции подряд одной длинной страницей, формы и таблицы свалены в `ui.row()/ui.card()`. Владелец поставил волну редизайна UI/UX админки (live-режим: дизайн-решения согласуются в чате).

Скоуп S11033:
1. **Task 1 — оценка:** можно ли использовать визуальный стиль основной страницы `/` (`_PAGE_STYLE` в `src/apps/frontend.py`) для `/admin`: токены/палитра/типографика/оболочка, Quasar primary (`ACCENT_COLOR`), границы NiceGUI/XSS, тесты. Вывод — в чат и в отчёт.
2. **Task 2 — направление:** после подтверждения владельцем — план редизайна: навигация по секциям вместо простыни, визуальные токены/компоненты, адаптивность, состояния loading/empty/error, формы.
3. **Task 3 — реализация:** правки презентационного слоя `/admin` в `src/apps/frontend.py` (`_build_admin_ui`, `_AdminUi`, CSS), при необходимости — тесты `src/tests/integration/test_frontend.py`; контракт API и поведение мутаций не меняются.
4. **Task 4 — приёмка:** `make check` зелёный; визуальная проверка рендера `/admin` (light/dark, desktop/mobile); code-reviewer; закрытие через `make close-session`.
5. **Task 5 — декомпозиция `frontend.py` (добавлено владельцем 2026-12-26, после редизайна):** разделить god-модуль `src/apps/frontend.py` (~4782 строки) по страницам на плоские модули `apps`: `frontend_common.py` (base-стили/токены, ACCENT_COLOR, общие константы/хелперы runtime, потоковый транспорт `_STREAM_SCRIPT_TEMPLATE`/`_stream_script`), `frontend_login.py` (`/login`), `frontend_agent.py` (`/`), `frontend_admin.py` (`/admin`), `frontend.py` — тонкая сборка (`create_app`, `/auth/*`, `_register_pages`, `main`, без ре-экспорта приватных имён); `frontend_view.py` без изменений. DAG: `common ← {login, agent, admin} ← frontend.py`; страницы друг друга и фасад не импортируют. Тесты перевести на defining-модули; XSS-скан `test_contract_text_is_never_rendered_as_markup` параметризовать по glob `frontend*.py`. Доки синхронизировать тем же коммитом.
6. **Task 6 — демо-лента действий агента (добавлено владельцем 2026-12-26, согласовано):** на `/` чекбокс «Демо» в «Отображение» (по умолчанию выкл., сохраняется в серверной сессии) показывает в основном окне под runline/ответом широкую прокручиваемую «Демо-ленту действий» (`Что делает агент`) со всеми событиями прогона, пригодную для показа на приёмке: вход/выход этапов, `solve.step` (инструмент, шаг, маршрут, повтор, ошибка, тайминг, остаток бюджета/LLM), LLM-стоимость, `clarify`, `result`, `error`, старт/resume; авто-скролл к последнему с паузой при ручной прокрутке и кнопкой «↓ к последнему»; карточка ответа при завершении — выше ленты. Только презентационный слой (`frontend_agent.py`, CSS/статический JS, чистый форматтер событий по белому списку контракта); без новых API-полей, промптов/сырого SQL/данных; XSS-граница — текст NiceGUI.

Сознательно НЕ делается: изменение API `/api/admin/*`, схемы БД/миграций, канона ADR-012/ADR-015, новые зависимости, правки `hw-*` и `.docs/`, push/PR.

### Правила для исполнителя

1. Рабочая ветка `harness/admin-ui-redesign` от `milestone/target-arch`; push/PR — только по команде владельца.
2. Только презентационный слой `/admin` в `src/apps/frontend.py` (+ тесты, если структура/селекторы завязаны); XSS-граница: данные — текстом NiceGUI, никаких `ui.html`/`ui.markdown`/ручного DOM для полей контракта.
3. Разметка и стиль `/` (`_PAGE_STYLE`, `#ac`) не ломаются регрессионно; общие токены — без дублирования (DRY), литералы — именованными константами.
4. Дизайн-направление согласовывать с владельцем до крупной переделки; решения фиксировать в файле сессии/отчёте.
5. Секреты/пароли не печатать; `.docs/`/`hw-*` не трогать; закрытые сессии/ADR не переписывать.
6. ARCH-GATE до кода; REVIEW-GATE — после зелёного `make check`.

## Предусловия

- [x] S11032 закрыта и в архиве: `test -f solution/sessions/archive/S11032_session.md` → exit 0
- [x] Рабочая ветка `harness/admin-ui-redesign` от `milestone/target-arch` (`2d6c948`); дерево чистое
- [x] `feat-105` в `passing`; зависимостей фич у сессии нет
- [x] `make check` зелёный (baseline репозитория): 1625 passed, 189 skipped; gate start OK
- [x] Сессия СТАРТУЕТ: статус в шапке → «◐ в работе», ARCH-GATE резолвлен до кода

## Задачи

### Task 1: Оценка переиспользования визуального стиля `/` для `/admin`

Проверить: где живёт стиль `/` (`_PAGE_STYLE`, `#ac`, `ACCENT_COLOR`/`ui.colors`, `ui.add_head_html`), чем стилизован `/admin` сейчас (классы `admin-*`, стилей нет), что можно переиспользовать (токены light-dark, палитра, типографика, радиуса, `.topbar`/`.brand`, чипы статусов, кнопки/поля Quasar), ограничения (XSS-тесты, статическая проверка `ui.html`/`ui.markdown`, область `#ac`, объём CSS) и цена (выделение общего base-CSS vs подключение `_PAGE_STYLE`). Вывод — в чат и отчёт.

**✅ Самопроверка:**

```bash
grep -n "_PAGE_STYLE\|_build_admin_ui\|admin-page\|ui.colors" src/apps/frontend.py | head
grep -rn "ui.html\|innerHTML\|#ac\|admin-page" src/tests/integration/test_frontend.py | head
```

### Task 2: Направление редизайна (согласование с владельцем)

После оценки и ответа владельца: зафиксировать структуру (навигация/секции, одна активная секция или якоря), визуальные токены и компоненты (общие с `/`), адаптивность, состояния загрузки/пусто/ошибка, раскладку форм (в т.ч. длинной формы бизнес-связи) и таблиц. Итог — согласованное направление в чате + запись в отчёт сессии.

**✅ Самопроверка:**

```bash
# согласовано владельцем в чате; направление зафиксировано в отчёте сессии (см. ниже)
grep -n "Направление" solution/sessions/S11033_session.md
```

### Task 3: Реализация редизайна `/admin`

Правки `src/apps/frontend.py` (разметка/классы `_build_admin_ui`, `_AdminUi`, CSS админки/общие токены); сохранить все существующие DOM-маркеры/классы, на которые опираются JS-функции и тесты, либо синхронно обновить JS/тесты. Тесты: `test_frontend.py` (статические проверки XSS и структуры), поведение мутаций не меняется.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/integration/test_frontend.py
uv run ruff check src/apps/frontend.py
```

### Task 4: Приёмка и закрытие

Прогнать `make check`; осмотреть рендер `/admin` (light/dark, desktop/mobile); ревью `code-reviewer`; закрыть сессию `make close-session S=S11033 MSG=<файл>`.

**✅ Самопроверка:**

```bash
make check
git status --short
```

### Task 5: Декомпозиция `frontend.py` по страницам

Перенести (move-only коммит) код из `src/apps/frontend.py` в модули: `frontend_common.py`, `frontend_login.py`, `frontend_agent.py`, `frontend_admin.py`; `frontend.py` — только `create_app`, `/auth/dev`/`/auth/logout`, `_register_pages` (единый guard), `main`. Транспорт `_STREAM_SCRIPT_TEMPLATE`/`_stream_script` + `EVENT_AGENT`/`API_ASK_PATH`/`API_RESUME_PREFIX`/`UPSTREAM_UNAVAILABLE_MESSAGE` — в `frontend_common.py` (страницы не импортируют друг друга). Тесты: импорты констант/классов/функций из defining-модулей, monkeypatch `frontend_admin._admin_run_js`; XSS-скан — по всем `frontend*.py`. Синхронизировать `AGENTS.md`, `docs/ARCHITECTURE.md`, `docs/quality-document.md`, `docs/diagrams/c4-l2-container.md`, docstring `composition/frontend_runtime.py`.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/integration/test_frontend.py
uv run lint-imports
make check
```

### Task 6: Демо-лента действий агента на главной

Добавить чекбокс «Демо» (по умолчанию выкл., серверная сессия) и в основном окне прокручиваемую ленту «Что делает агент» с событиями прогона по белому списку `step`/контракта (без новых API-полей); автопрокрутка с паузой при ручном скролле и кнопка «↓ к последнему»; ответ после `result` — выше ленты. Стили — общие токены, статический JS без данных, текст NiceGUI (XSS-граница). Тесты: чистый форматтер + события/сброс/переключатель/панель.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/integration/test_frontend.py
uv run ruff check src/apps/frontend_agent.py src/tests/integration/test_frontend.py
make check
```

## Критерии приёмки

- [x] Task 1: оценка переиспользования стиля `/` дана в чат и зафиксирована в отчёте сессии
- [x] Task 2: направление редизайна согласовано с владельцем и зафиксировано
- [x] Task 3: редизайн `/admin` реализован; все секции доступны и функциональны; существующие тесты/контракты не сломаны; XSS-граница сохранена
- [ ] Task 4: `make check` зелёный; визуальная проверка выполнена; code-reviewer пройден (Critical/Important закрыты или в беклог); `make close-session` выполнена
- [x] Task 5: `frontend.py` разделён по страницам (`frontend_common/login/agent/admin` + тонкая сборка); DAG `common ← страницы ← frontend`; XSS-скан по glob `frontend*.py`; тесты/доки синхронизированы; `make check` зелёный
- [x] Task 6: чекбокс «Демо» + прокручиваемая лента действий в основном окне (все события прогона, автопрокрутка/пауза/«↓ к последнему», ответ выше ленты); тесты зелёные

## Ловушки

1. Стили `_PAGE_STYLE` определены на токенах `#ac`; без обёртки `id=ac` (или выноса токенов на общий base) CSS-переменные в админке не резолвятся — использовать общий base-слой.
2. `ui.html`/`ui.markdown`/`innerHTML` для полей контракта запрещены XSS-тестами — разметка только NiceGUI-элементами/статическим CSS.
3. JS админки (`_ADMIN_SCRIPT_TEMPLATE`) и тесты ищут элементы по id/классам/структуре — при перестройке DOM синхронно править скрипт и тесты, поведение сохранять.
4. `_PAGE_STYLE` содержит и токены, и консольные селекторы (`workspace`, `stage`, `inspector`); копировать целиком в админку — тащить мёртвый CSS; вынести общий base (токены + оболочка) без дублей.
5. Live-режим: крупные дизайн-решения (навигация/колонки) не начинать без согласования с владельцем.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ canon-check Task 5 (architect, 2026-12-26): verdict violations → findings закрыты в плане до кода — XSS-скан параметризуется по glob `frontend*.py`; потоковый транспорт в `frontend_common.py`; патчи тестов на defining-модули (`frontend_admin`), фасад без приватных ре-экспортов; синхронизация доков тем же коммитом; `apps/frontend/` пакет отклонён (ADR-012 §3.6); Task 6 (2026-12-26): презентационный слой `/` (лента/стили/статический JS), границы модулей, зависимости и контракты не затронуты
- REVIEW-GATE: ✅ Ready to merge? Yes (`3b634de..2a149c5`, code-reviewer 2026-12-26): Critical/Important нет; Minor 1–6 → BL-128 (поля `tables`/`join_edges` в демо-форматтере, дубль форматирования ₽, тесты `DEMO_STEP`/списков, защита среза CSS-теста, «исход: результат»); заголовок карточки синхронизирован с UI («Что делает агент»)

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Task 1 (оценка, 2026-12-26): стиль `/` — `_PAGE_STYLE` (608 строк, `src/apps/frontend.py:707-1314`) + `ui.colors(primary=ACCENT_COLOR)` (`#b45309`) + обёртка `id="ac"`; инжектится только на `/` (`:1562`). `/admin` не получает ни одного `<style>` и `ui.colors` — только сырые NiceGUI/Quasar-карточки (`admin-page`, `admin-sections`, `ui.card`, `ui.row().classes("items-end")`), классы `admin-*` нигде не определены. Токены light-dark (`--bg/--panel/--ink/--accent/--ok/--bad/--warn/--mono`), системная типографика, радиус 16px, `.topbar/.brand`, `.chip-status`, `.btn-ask`, `.opt`, `.logout` — визуальный язык в `_PAGE_STYLE` привязан к токенам `#ac` и смешан с консольными селекторами (`.workspace`, `.stage`, `.inspector`, `.clarify`, `.answer`). Ограничения: XSS-тесты (`test_contract_text_is_never_rendered_as_markup` запрещает `ui.html`/`ui.markdown`/`.innerHTML`/`v-html`), тесты структуры NiceGUI-элементов и JS-транспорт без DOM-селекторов. Вердикт: **да, стиль `/` переиспользуем** — вынести общий base (токены + оболочка/типографика/кнопки/поля + `ui.colors(primary=ACCENT_COLOR)`) без консольной сетки, добавить admin-слой (навигация по 5 секциям, плотные таблицы/формы, состояния) в том же языке; блокеров нет, архитектура/контракты не затрагиваются. Оценка — по коду (live-рендер проверять на Task 3).
  - Task 2 (направление, согласовано с владельцем в чате 2026-12-26): помимо CSS — удобные контролы; списки становятся таблицами с кнопками действий (в т.ч. «Бизнес-связи», где карточки были нечитаемы). Раскладка: shell как у `/` (топбар с брендом), боковая навигация по 6 разделам, видим ровно один раздел; списки — таблицы (пользователи, права, каталог, refresh-задачи, связи, заявки); детали связи (predicates/temporal/usage_notes/replaced_by/reviewed_at/ci_report) — компактный раскрывающийся блок; форма связи сгруппирована: Ребро / Таблицы и колонки / Соединение / Смысл и ограничения / Метаданные; мобильная раскладка (табы горизонтально, таблицы со скроллом); тёмная тема через общие токены.
  - Task 3 (реализация, коммит см. `git log --grep=S11033`): `_BASE_STYLE` выделен из `_PAGE_STYLE` (токены/топбар/NiceGUI-адаптеры, `/` не меняется), добавлен `_ADMIN_STYLE` с админ-раскладкой; `_build_admin_ui`: `id="ac"`, бренд-топбар, `nav` + `section`-панели, `show_section`/`panels`/`section_buttons`, `ui.colors(primary=ACCENT_COLOR)`, формы на `_admin_field_input`/`_admin_field_select`/`_admin_button` (Quasar `color=None`, классы `admin-btn` primary/danger); все `_rebuild_*` переведены на таблицы с кнопками (тексты/хендлеры/свойства `_AdminUi` сохранены); тест `test_admin_sections_navigation_shows_one_panel_at_a_time` добавлен.
  - Визуальная проверка (headless Chrome через CDP, временный мок API вне git, удалён): desktop 1440×1100 все 6 разделов (light + dark «Бизнес-связи») и mobile 390×900 — один видимый раздел, таблицы/кнопки/формы/бейджи отрисовываются, контраст и компактность ок; найден и исправлен дефект вложенности разметки (контент разделов попадал в контейнер, а не в панель) и цвет кнопок (Quasar `color='primary'` → `color=None`).
  - Проверки: `uv run pytest -q src/tests/integration/test_frontend.py` → 80 passed; `make check` → 1626 passed, 189 skipped (EXIT=0).
  - Task 5 (декомпозиция `frontend.py`, 2026-12-26): `frontend.py` (205 строк) — сборка `create_app`, `/auth/*`, `_register_pages`, `main`; `frontend_common.py` (216 строк) — общие константы, `_BASE_STYLE`, cookie/runtime-хелперы, `_STREAM_SCRIPT_TEMPLATE`/`_stream_script`; `frontend_login.py` (57 строк) — `/login`; `frontend_agent.py` (1481 строка) — `/`; `frontend_admin.py` (2897 строк) — `/admin`; `frontend_view.py` не изменён. Тесты переведены на defining-модули (`frontend_admin.*`, `frontend_agent.*`, `frontend_common.*`, monkeypatch `frontend_admin._admin_run_js`), XSS-скан параметризован по glob `frontend*.py` (`>=4` модуля). Доки синхронизированы: `AGENTS.md`, `docs/ARCHITECTURE.md`, `docs/quality-document.md`, `docs/diagrams/c4-l2-container.md`, docstring `composition/frontend_runtime.py`. Проверки: `uv run lint-imports` → Contracts: 10 kept, 0 broken; `make check` → 1626 passed, 189 skipped, ruff/format/lint-imports/guard self-tests зелёные (EXIT=0). `@dataclass(slots=True)` у `_AdminUi` восстановлен после переноса.
  - Фикс полей админки (замечание владельца, 2026-12-26): у всех `.admin-field` (input/select) значение наплывало на плавающий label — CSS сжимал `.q-field__control` до 34px и обнулял `padding-top/bottom` native, ломая разметку Quasar dense; убраны height/padding-overrides (Quasar dense 40px сам держит `label` и текст), добавлен регрессионный тест `test_admin_field_css_leaves_room_for_floating_label`; визуально проверено в headless Chrome на временной странице с полями форм связей (`mandatory_predicates`, `temporal`, `weight`, `operator`, пустое/парольное). Проверки: `pytest test_frontend.py` → 81 passed, ruff чисто.
  - Task 6 (демо-лента на `/`, 2026-12-26): чекбокс «Демо» в «Отображение» (по умолчанию выкл., сохраняется в серверной сессии), широкая карточка «Что делает агент» в основном окне под runline/ответом: `_Panels` собирает все действия прогона (старт/resume, вход/выход этапов, `solve.step` с шагом/инструментом/маршрутом/повтором/ошибкой/таймингом/остатком LLM-бюджета, LLM-стоимость, `clarify`, `result`, `error`) по белому списку контракта; `_demo_event` — чистый форматтер, карточка ответа при `result` остаётся выше ленты, новая попытка очищает ленту. Внутренняя прокрутка (`max-height: 46vh`), статический `_DEMO_SCROLL_SCRIPT` с автоподходом к последним действиям, паузой при ручной прокрутке и кнопкой «↓ к последнему»; XSS-граница — только текст NiceGUI/статический CSS/JS. Тесты: `test_demo_event_formats_all_contract_events`, `test_agent_demo_feed_tracks_all_run_events_and_resets`, `test_agent_demo_toggle_default_off_and_persisted`, `test_page_restores_demo_toggle_from_server_session`; визуальный прогон в headless Chrome на временной странице с `_build_agent_ui` и 17 событиями прогона (лента прокручена к «итогу», ответ над ней). Проверки: `pytest test_frontend.py` → 85 passed, ruff/format чисто; `make check` → 1816 passed, 4 skipped, lint-imports 10 kept, EXIT=0.
- Отклонения от плана:
  - Task 2/3 выполнены в одной волне по прямой директиве владельца в чате (таблицы с кнопками, разбор «Бизнес-связей»); отдельного прототипа-макета не делали — сразу реализация в NiceGUI + визуальная проверка рендера.
- Перенесено в другие сессии:
  - BL-127 — Minor ревью S11033 (мёртвые суффиксы каталога, ARIA переключателя разделов, контраст danger-hover в тёмной теме, строгость XSS-скана по набору модулей); Task 4 (`make close-session`) — после визуальной приёмки владельцем.
