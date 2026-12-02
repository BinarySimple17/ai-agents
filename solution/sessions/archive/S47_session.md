# S47 — 0.4 CatalogRevision: порт ревизии каталога (R5/A') + рамка S35

Этап: inter/hw05-hw06 («сейчас»-список §10.1 db-separation.md — остаток; пункт 0.4 — до A-lite, R6) | Владелец: агент | Зависимости: S44 (отчёт SoT), S46 (ADR-013/R5 закреплены) | Оценка: S | Статус: ✅ 2026-12-02
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

Пункт **0.4** «сейчас»-списка §10.1 `solution/research/db-separation.md` (R6: «до A-lite —
только пункт 0.4»; единственная работа волн, разрешённая ДО заморозки ДЗ-06): порт ревизии
каталога **с пином режима видимости** (R5, вариант A′ §7 отчёта), 1–2 ч. Зачем: A-lite
(`feat-025-columns-catalog-cache`, план `docs/something.md:94-115`) иначе фиксирует неверный
ключ кэша — в плане стоит «alembic-вариант» (`docs/something.md:103`), а alembic head не
отражает GRANT-дрейфт и требует GRANT на `alembic_version`; §10.1: «GRANT-миграция
`alembic_version` (`docs/something.md:105`) не нужна».

Порт — **только контракт**: Protocol в `application/ports/` по образцу `permission_store.py`
(rich docstring, `@runtime_checkable`, типизированная ошибка стыка). Адаптер, кэш
`ColumnsCatalogCache`, wiring в composition — зона A-lite (feat-025) и волн; здесь НЕ
делаются. Порт без реализации — не мёртвый код, а фиксация ключа до A-lite.

Попутно (остаток очереди «сейчас» §10.1, команда владельца 2026-12-02): **рамка S35** —
условие «рамка onboarding-kit + capability-check (два артефакта)» вносится в существующий
файл `solution/sessions/S35_session.md` (файл создан, строка §10.1 «при старте S35»;
прецедент правки чужого ⬜-файла — S40 «пометка S35 Task 3 снята»). Рамку, не сроки — окно
S35 в реестре (14–20.12.2026) не трогается.

Границы скоупа: БЕЗ адаптера/кэша/wiring (A-lite/волны), БЕЗ правок текущего поведения
(`columns_catalog`/`data_catalog` продолжают читать на каждый запрос — кэша в рантайме нет,
`feat-016` not_started), БЕЗ feature-регистрации (сессия без фичи; `feat-024`/`feat-025` не
регистрировались — §8.1 п.8, §11 п.10 отчёта), БЕЗ правок канона-доков (ADR-013/§8.2
суперсессии — только с кодом волн, R10). Ветка — `inter/hw05-hw06` напрямую (прецедент
маленьких волн без фичи S45/S46, D-042).

### Правила для исполнителя

1. Порт — по образцу `application/ports/permission_store.py`: Protocol + docstring-контракт;
   ошибку не плодить — сбой пробы = `RightsUnavailableError` из `permission_store` (тот же
   стык чтения каталога, fail-closed S00-8); ре-экспорт в модуле порта.
2. Имя порта/метода — БЕЗ слова «schema_revision» (§7: alembic-семантика — отвергнутый
   вариант B; имя `CatalogRevision` source-агностично и переживает смену семантики в волне 2).
3. Двухфазная семантика (R5) записывается в docstring СЕЙЧАС — «записать, не обнаруживать
   в волне 2»: до split смена ревизии → инвалидация и перечитывание живого каталога (свежо);
   после split перечитывание = чтение снимка, смену ревизии источника не лечит → волна 2
   добавляет отдельный сигнал устаревания (reconciliation).
4. План A-lite (`docs/something.md`) правится точечно: alembic-вариант → A′, строка
   GRANT-миграции удаляется, имена тестов `schema_revision` → `catalog_revision`; остальной
   план B/A-lite не трогать.

## Предусловия

- [x] S46 закрыта (78e9639): `git log --oneline -2` — на `inter/hw05-hw06`, ADR-013 «Принято»
- [x] `make check` зелёный (baseline): EXIT=0, 966 passed при закрытии S46
- [x] Инфра поднята (`make infra-up` — живые БД-тесты идут без скипов)
- [x] Сессия СТАРТУЕТ: статус в шапке «◐ в работе» и ARCH-GATE резолвлен ДО коммита
      (canon-check архитектора — новый порт = граница модулей)

## Задачи

### Task 1: Порт `CatalogRevision`

Новый файл `src/text_to_sql_agent/application/ports/catalog_revision.py` по образцу
`permission_store.py`:

- `@runtime_checkable class CatalogRevision(Protocol)` с методом `revision() -> str` —
  ревизия содержимого каталога мира (обезличенный хэш-ключ; scope — тот же, что у
  `data_catalog()`/`columns_catalog()` — мир `agent_data_sources`).
- **Контракт A′ до split** (R5/A′ §7): `md5(string_agg(table_name, column_name,
  ordinal_position, data_type ORDER BY table_name, ordinal_position))` по
  `information_schema.columns` в скоупе, выполняется **под ролью, которой читается каталог**
  (`agent_planner`), без дополнительных GRANT; хэш — надмножество содержимого кэша намеренно
  (`data_type`, `ordinal_position` сверх `table_name`, `column_name` — тип и порядок колонки
  тоже дрейф; лишняя инвалидация безопасна — read-through).
- **Пин режима видимости** (R5, поправка владельца): хэш и каталог — из одного режима
  видимости; проба по `pg_catalog` ЗАПРЕЩЕНА (не фильтруется привилегиями → GRANT-дрейфт
  меняет кэш, но не хэш → тихий stale) — запрет записан в docstring.
- **Ошибки:** сбой пробы — `RightsUnavailableError` (ре-экспорт из `permission_store`);
  нарушение контракта вызова — `ValueError`.
- **TTL** — только ограничитель частоты пробы (вариант E §7: не чаще раза в N секунд на
  процесс), не механизм свежести.
- **Двухфазная семантика** — в docstring (см. правило 3); волна 2 расширяет контракт
  (ревизия снимка + сигнал устаревания), метод `revision()` сохраняется.
- Связь с каноном: FR-13/prd:75 («кэш не обходит гейт» — ключ кэша каталога = та же
  дисциплина свежести мира, что `rights_hash + graph_version` для кэша вопросов), NFR-4
  (ACL-leak = 0 — проба читает только скоуп), ADR-013 §4.3.

**✅ Самопроверка:** файл существует; `uv run python -c "import text_to_sql_agent.application.ports.catalog_revision as m; print(m.CatalogRevision.__name__)"` → `CatalogRevision`; идентификатора с «schema_revision» нет (`grep -n "def schema_revision\|schema_revision(" <файл>` → пусто; единственное вхождение слова — пометка-отрицание в docstring «имя — без слова…»).

### Task 2: Unit-тест контракта порта

`src/tests/unit/test_catalog_revision_port.py`:

- conformance: класс с `revision()` проходит `isinstance(..., CatalogRevision)`
  (runtime_checkable — на него опираются фейки A-lite), класс без метода — не проходит;
- fail-closed: референс-фейк, чей `revision()` raises `RightsUnavailableError`, импортирует
  её из модуля порта, и она **is** `permission_store.RightsUnavailableError` (один тип на
  стык, не клон).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_catalog_revision_port.py -q   # 2 passed
```

### Task 3: План A-lite — alembic-вариант → A′

`docs/something.md` (точечно, зона A-lite :94-121 по содержимому — пометка сдвигает нумерацию):

- строка ARCH-GATE (R3) — «R3 (probe: alembic+GRANT vs TTL)» → «R3 (probe: `CatalogRevision`
  A′ — порт 0.4/S47; TTL — только ограничитель частоты, R5/вариант E §7 db-separation.md)»;
- «Порт + адаптер `schema_revision()` (alembic-вариант) **или** clock-шов (TTL)» →
  «Адаптер A′ порта `CatalogRevision` (порт заведён 0.4/S47 — R6): хэш
  `information_schema.columns` в скоупе под ролью каталога; TTL — только ограничитель
  частоты пробы»;
- строка «GRANT-миграция `alembic_version`…» — удалить (§10.1: не нужна);
- имена тестов `..._per_schema_revision` / `..._by_schema_revision` →
  `..._per_catalog_revision` / `..._by_catalog_revision`;
- тест-лист A-lite + `test_catalog_revision_hash_changes_on_grant_revoke` — пин «GRANT
  отозван → хэш изменился» (§9 п. 0.4 отчёта; адаптер и пин-тест живут в A-lite — warning
  canon-check: пин без проверочного теста не оставлен);
- «Сводка» (:127-132): DDL-колонка A-lite «GRANT (alembic-вариант)» → «нет (порт A′
  `CatalogRevision` — 0.4/S47; GRANT-миграция не нужна)»; строка «До A-lite: выбрать
  probe-fork…» — зачёркнута как решённая (A′) — no stale docs после удаления GRANT-строки;
- под «Ветка: feat-025…» — строка-пометка: порт заведён до A-lite (0.4, R6, S47), ключ —
  `CatalogRevision.revision()` (A′), не alembic head.

**✅ Самопроверка:** `grep -n "schema_revision\|alembic-вариант" docs/something.md` → пусто;
`grep -n "alembic_version" docs/something.md` → только пометка-отрицание (:100) и
зачёркнуто-решённая «Сводка» (:132); волна 0/B (секции до A-lite) не менялись.

### Task 3a: ARCH-GATE — вердикт canon-check

Вердикт архитектора записан в строку ARCH-GATE (см. ниже) до первого код-коммита (D-027):
compliant по (а)-(в), оба уточнения (пин-тест в A-lite, объявление «Сводки») закрыты в Task 3.

### Task 4: Рамка §10.1 в файл S35

`solution/sessions/S35_session.md` — в «⚠️ Прочитай перед началом» после «Границы скоупа»
добавить помеченный блок: рамка onboarding-kit + capability-check (§10.1 db-separation.md,
R7; ADR-013 §4.4/Compliance; внесено S47 2026-12-02): к скоупу S35 — два артефакта
переносимого рубежа 5: (1) DDL стенда пишется re-homing-совместимо (R8: при split политики
RLS переезжают в бизнес-историю Alembic, BL-067 волна 1, не обнуление); (2) спецификация
onboarding-kit чужой БД (контракт R7: роль `agent_ro` источника — read-only, timeout,
`GRANT SELECT` по allowlist) + capability-check с честным статусом (R7(в); код-проба —
волна 1 п. 1.5 отчёта). До артефактов внешние БД не подключаются (ADR-013 §5 Compliance).
Рамку, не сроки — окно S35 в реестре не меняется.

**✅ Самопроверка:** блок присутствует, слово «окно» в шапке S35 и строке реестра не менялись.

### Task 5: make check → ревью → закрытие

**✅ Самопроверка:** `make check > log; echo EXIT=$?` → EXIT=0 (966 passed + новые);
REVIEW-GATE по дельте; `make close-session S=S47 MSG=…` (MSG — вне репо, `.harness/tmp`
гейт закрытия не пропускает — урок S46).

## Критерии приёмки

- [x] Порт `application/ports/catalog_revision.py`: Protocol `CatalogRevision.revision()`,
      имя без «schema_revision», A′-контракт + пин режима видимости + запрет pg_catalog +
      двухфазная семантика в docstring, ошибки — `RightsUnavailableError` (ре-экспорт);
      идентификатора с «schema_revision» нет (grep — только пометка-отрицание), тест
      conformance/идентичности 2 passed (23cec50; контракт уточнён fix-волной 62f2fcc:
      ValueError-клауза снята, zero-row → fail-closed)
- [x] Адаптер/кэш/wiring НЕ созданы (зона A-lite feat-025 / волн); текущее поведение не
      менялось — git: волна 23cec50 (6 файлов) + fix 62f2fcc (3 docs/docstring), порт не
      импортируется ниоткуда (ревью независимо подтвердил)
- [x] План A-lite `docs/something.md`: alembic-вариант → A′, GRANT-миграция удалена,
      имена тестов на `catalog_revision` (+ `test_catalog_revision_hash_changes_on_grant_revoke`
      и `test_catalog_revision_empty_scope_is_fail_closed` — пин и fail-closed в тест-листе
      A-lite); grep `schema_revision|alembic-вариант` — пусто
- [x] Рамка §10.1 в `S35_session.md` (два артефакта; окно 14–20.12 в шапке/реестре не
      тронуто)
- [x] `make check` EXIT=0 (968 passed — 966 + 2 новых, БД-скипов нет); states не менялись
      (feature_list.json не менялся — сессия без фичи)

## Ловушки

1. Не «доделать» за A-lite: адаптер/`ColumnsCatalogCache`/wiring — зона feat-025; Task 1 —
   только контракт. Соблазн «раз порт, уж напишу и адаптер» = рост скоупа против R6.
2. Хэш по `pg_catalog` — отвергнут владельцем (поправка к R5): pg_catalog не фильтруется
   привилегиями, GRANT-дрейфт меняет кэш, но не хэш → тихий stale. Запрет — в docstring,
   чтобы A-lite не «упростил» пробу.
3. `RightsUnavailableError` не клонировать: один тип на стык чтения каталога — фейки и
   кэш A-lite ловят один класс (S00-8 fail-closed).
4. TTL — в контракт порта не зашивается (это параметр адаптера/политики E), в docstring —
   только его роль: ограничитель частоты, не механизм свежести.
5. Правка S35 — журнальная: только рамка, окно/оценка/статус реестра не трогаются
   (§10.1: «Рамку, не сроки»).
6. Гейты субагентов — двухфазные (D-023/D-027); не удалять раздел, не переименовывать
   маркеры; MSG для close-session — держать вне репо (гейт чистоты дерево считает).

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ compliant + canon-check архитектора 2026-12-02 (план S47 до кода): (а) Protocol в application/ports — штатный стык, имя без «schema_revision» (db-separation.md:339), ре-экспорт RightsUnavailableError — один тип на стык (permission_store.py:73/:85, S00:29), import-linter не запрещает (pyproject.toml:84-91); (б) docstring-двухфазность достаточно — решение владельца R5 «записать, не обнаруживать в волне 2» (db-separation.md:443), сигнал reconciliation — контракт волны 2 (ADR-013:73-77), revision() стабилен между фазами; (в) пин — только docstring, без параметра mode (пин = инвариант адаптера/config; параметр mode = степень свободы для misuse — pg_catalog-проба); warning закрыт: пин-тест «GRANT отозван → хэш изменился» (§9 п. 0.4) добавлен в тест-лист A-lite + объявлен в Task 3 (адаптер — A-lite); note закрыт: правки «Сводки» :127-132 объявлены в Task 3, самопроверка сужена до `schema_revision|alembic-вариант`; note: до записи вердикта не коммитилось (правки docs не в счёт — коммита не было, MUST NOT D-027 не нарушен)
- REVIEW-GATE: ✅ Ready to merge? Yes (0C/0I/5M, code-reviewer 2026-12-02) — 78e9639..62f2fcc (ревью-1 по дельте 78e9639..23cec50: дисциплина скоупа — порт не импортируется ниоткуда, поведение `data_catalog`/`columns_catalog` не тронуто; контракт A′/пин режима видимости/двухфазность — на месте одним местом; ошибка стыка переиспользована с identity-тестом; планы A-lite/S35 консистентны, окно S35 не сдвинуто; ruff/format чисто, import-linter 10/10 kept; Minor 1-2 — контракт (ValueError-клауза у без-аргументного `revision()`; zero-row fail-closed «0 строк → `RightsUnavailableError`, не `md5('')`» + ассерт `test_catalog_revision_empty_scope_is_fail_closed` в тест-лист A-lite), Minor 3 — `CatalogRevision` в списке портов docs/ARCHITECTURE.md:32, Minor 5 — выравнивание тест-листа — закрыты fix-волной 62f2fcc; Minor 4 — номера строк `docs/something.md` в отчёте S44 сместились — отчёт НЕ правится (system-of-record исследования, прецедент archive/; актуальные ориентиры — по содержимому), зафиксировано в отчёте сессии; re-ревью не диспетчеризовалось — 0C/0I, docstring/docs-полировка без поведения (прецедент close-time Minor — ре-ревью-3 S45))

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Task 1 — порт `CatalogRevision` (23cec50; контракт уточнён 62f2fcc):
    `src/text_to_sql_agent/application/ports/catalog_revision.py` — Protocol
    `CatalogRevision.revision()` по образцу `permission_store.py`; контракт A′ (R5/§7):
    md5 по `information_schema.columns` в скоупе ПОД ролью каталога (`agent_planner`), без
    новых GRANT; хэш — надмножество содержимого кэша (тип/порядок — тоже дрейф, лишняя
    инвалидация безопасна); пин режима видимости (pg_catalog-проба запрещена — не
    фильтруется привилегиями → GRANT-дрейфт меняет кэш, но не хэш → тихий stale; ADR-013
    §5); двухфазная семантика записана сейчас (до split — инвалидация и живой каталог;
    после — снимок + отдельный сигнал reconciliation, волна 2; `revision()` сохраняется);
    TTL — только ограничитель частоты (вариант E §7); ошибки — `RightsUnavailableError`
    ре-экспортом (один тип на стык) + 0 строк в скоупе → fail-closed (не `md5('')`);
    иных ошибок нет (`ValueError` не предусмотрен — аргументов нет). Имя без
    «schema_revision» (§7).
  - Task 2 — тест контракта (23cec50): `src/tests/unit/test_catalog_revision_port.py` —
    runtime_checkable conformance (фейки A-lite подменяют адаптер без наследования) +
    идентичность типа ошибки `RightsUnavailableError is permission_store.…` (не клон,
    S00-8). 2 passed.
  - Task 3 — план A-lite исправлен (23cec50 + 62f2fcc): `docs/something.md` — alembic-вариант
    `schema_revision()` → адаптер A′ порта `CatalogRevision` (порт заведён 0.4/S47);
    GRANT-миграция `alembic_version` удалена (§10.1: не нужна); тест-лист —
    `per_catalog_revision`/`by_catalog_revision` + пин `…_hash_changes_on_grant_revoke`
    (§9 п. 0.4) + `…_empty_scope_is_fail_closed`; «Сводка» без stale (DDL-колонка
    «нет (порт A′)», «До A-lite: выбрать probe-fork» зачёркнут как решённый); пометка
    «порт заведён до A-lite». Плюс синк docs/ARCHITECTURE.md:32 (список портов +
    `CatalogRevision`) — Minor 3 ревью.
  - Task 4 — рамка §10.1 в файл S35 (23cec50): `solution/sessions/S35_session.md` — блок
    «Рамка onboarding-kit + capability-check» (два артефакта: re-homing-совместимый DDL
    R8; спецификация onboarding-kit чужой БД + capability-check R7(а)(в)); «до артефактов
    внешние БД не подключаются»; рамку, не сроки — окно 14–20.12 не тронуто.
  - Task 5 — верификация и закрытие: canon-check архитектора до кода (compliant (а)-(в),
    warning/note закрыты); `make check` EXIT=0 — 968 passed (966 + 2 новых), БД-скипов
    нет (первый прогон шёл со скипами — инфра была опущена; после поднятия контейнеров
    повторный прогон все БД-тесты прогнал); ревью-1 «Ready to merge? Yes» 0C/0I/5M
    (78e9639..23cec50) → fix-волна 62f2fcc (Minor 1-3, 5) → `make close-session S=S47`.
- Отклонения от плана:
  - Сужение 0.4 против §9 отчёта: §9 описывает 0.4 как «1 SQL, адаптер, фейк, 3 теста
    (в т.ч. пин «GRANT отозван → хэш изменился»)», здесь — порт + 2 unit-теста.
    Осознанно: роль 0.4 — зафиксировать КЛЮЧ до A-lite (R6/R5, «иначе A-lite фиксирует
    неверный ключ»), адаптер/кэш/wiring — зона feat-025; пин-тест и fail-closed-тест
    адаптера внесены в тест-лист A-lite (docs/something.md), т.е. пин не оставлен без
    проверки (warning canon-check). Расхождение с оценкой §9 зафиксировано.
  - Minor 4 ревью (номера строк `docs/something.md` в `solution/research/db-separation.md`
    сместились правкой плана) — отчёт S44 НЕ правится: system-of-record исследования
    (прецедент archive/ закрытых сессий), актуальные ориентиры — по содержимому.
  - Fix-волна 62f2fcc без re-ревью: 0C/0I, docstring/docs-полировка без поведения
    (прецедент close-time Minor — ре-ревью-3 S45).
- Перенесено в другие сессии:
  - A-lite (feat-025, не зарегистрирована): адаптер A′ порта `CatalogRevision` (1 SQL),
    пин-тест «GRANT отозван → хэш изменился», fail-closed-тест пустого скоупа, фейк и
    связка с `ColumnsCatalogCache` — явно в тест-листе и задачах плана `docs/something.md`.
  - Остаток «сейчас» §10.1 (условия в файлы сессий при создании, старты по команде
    владельца): границы B — в файл сессии B (feat-024 не зарегистрирован); eval ДЗ-06
    `(schema, table)`+diff — в сессию eval-сета; волны 0-3 — BL-067 после V5 (R6).
