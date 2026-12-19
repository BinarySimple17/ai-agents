# S11015 — BL-107/108: классы SQL-ошибок и тестовая гигиена

Этап: целевая линия, follow-up батча 3 — закрытие BL-107/BL-108 (ветка `feat-102-react-tools`) | Владелец: агент | Зависимости: S11010 | Оценка: 0.5 | Статус: ✅ 2026-12-19
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

S11010 закрыла `feat-102` и батч 3; после ревью S11008/S11009 в беклоге остались два P3-хвоста:

- **BL-107:** `application/services/react_tool_handlers.py::_sql_channel_failure` возвращает `retryable=True` для `SQLFailureClass.UNKNOWN` (например, неожиданный формат `EXPLAIN` в `parse_explain_estimate`) и `SQLFailureClass.CONNECTION` (недоступность БД); в `act` такой сбой считается SQL-попыткой ремонта (`record_sql_failure`), хотя модель исправить его не может. Нужно явное решение (ADR-005/ADR-014 §4.5): считать ли `UNKNOWN`/`CONNECTION` (для `check_cost` и `execute_query`) non-retryable/не-SQL-попыткой либо оставить ретраибельными; затем синхронные unit/scripted-тесты и docs (security/observability/ADR).
- **BL-108:** `src/tests/integration/test_react_clarify_resume.py` в TTL-сценарии использует фиксированный `time.sleep(1.8)` при `ttl_s=1` и приватный `container.checkpointer._client` для сканирования ключей `ckptr:{thread}:*`; тест зависит от реального времени и внутренностей адаптера. `src/tests/unit/test_react_clarify.py` в сценарии исчерпания раундов (`clarify_rounds_exhausted`) не проверяет `_solve(third).status is None`.

Скоуп:
1. **BL-107 — решение и код:** диспетчеризовать `architect` (canon-check/consult) по классам `UNKNOWN`/`CONNECTION` в SQL-канале target-solve (`check_cost`/`execute_query`) и зафиксировать ruling (ADR-005/ADR-014 §4.5, при необходимости ADR/решение D-белоги); реализовать выбранное поведение в `_sql_channel_failure`/`act`, не меняя остальные классы (`SYNTAX`/`SEMANTICS`/`TIMEOUT`/`READ_ONLY`/`PERMISSION_DENIED`) без решения; обновить/добавить unit и scripted-тесты для обоих инструментов (включая то, что сбой не тратит SQL-попытку ремонта, если так решено), проверить `sql_failures`/`degrade`/`policy_denied`/`incomplete` согласно ruling; синхронизировать docs безопасности/наблюдаемости/ADR.
2. **BL-108 — тестовая гигиена:** убрать фиксированный `sleep` и приватный `_client` из TTL-теста (и по возможности из остальных проверок ключей в `test_react_clarify_resume.py`): polling с верхним пределом по публичному шву/API checkpointer либо явный публичный метод адаптера для проверки наличия сессии/ключей; добавить в `test_react_clarify.py` ассерт `_solve(third).status is None` в сценарии исчерпания раундов; убедиться, что интеграционные Valkey-тесты не флакают и проходят (или явный skip без Valkey).
3. **Закрытие:** обновить `solution/backlog/BL-107-*.md` и `BL-108-*.md` (статус/критерии/архив, строки в `solution/backlog/README.md`), `progress.md`, `DECISIONS.md`, `docs/quality-document.md`; прогнать `make check` (инфра поднята), code-reviewer по диапазону, закрыть сессию `make close-session S=S11015`.

Сознательно НЕ делается:
- изменение архитектуры target-FSM/инструментов сверх решения по BL-107; новая LLM-интерпретация/батч 4/eval; правки схемы/миграций; удаление V5-кода (S11013);
- пересмотр `BL-107`-классов `SYNTAX`/`SEMANTICS`/`TIMEOUT`/`READ_ONLY`/`PERMISSION_DENIED` без отдельного ruling;
- возврат к `milestone/v5`/`milestone/mvp`, merge `feat-102-react-tools` в `milestone/target-arch` без команды владельца.

### Правила для исполнителя

1. Работать на ветке батча `feat-102-react-tools` (продолжение после S11010); `milestone/v5`/`milestone/mvp` не изменять; runtime-путь — целевой ReAct.
2. BL-107 — только после явного ruling архитектора (ARCH-GATE/ADR), не угадывать семантику классов; изменения не расширяют права, не ослабляют AST-валидатор/read-only и не меняют `policy_denied`/ACL-путь.
3. Секреты/DSN не печатать; тесты без реального LLM; инфра-тесты с явным skip при отсутствии Valkey; `make check` зелёный до ревью.
4. Доки/беклог/отчёт — в тех же коммитах/сессии, что и код; закрывать оба BL только по критериям их файлов; `make close-session` после code-reviewer.

## Предусловия

- [x] S11010 закрыта: `test -f solution/sessions/archive/S11010_session.md` → exit 0
- [x] `git branch --show-current` → `feat-102-react-tools`; S11010 в истории
- [x] BL-107 и BL-108 открыты в `solution/backlog/README.md` и файлах; критерии закрытия прочитаны
- [x] `make check` зелёный (baseline репозитория; инфра поднята; EXIT=0, 38/38 ritual self-test)
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅, rulings R1–R8; D-071)

## Задачи

### Task 1: BL-107 — ruling по SQLFailureClass.UNKNOWN/CONNECTION и реализация

Диспетчеризовать `architect` (canon-check/consult) по `solution/backlog/BL-107-sql-unknown-connection-retry-classes.md`, `ADR-005`, `ADR-014 §4.5`, `react_tool_handlers.py::_sql_channel_failure`, `react_solve_nodes.py` (`act` и SQL-repair/M1), тестам SQL-контура. Получить явный ruling: какие классы `UNKNOWN`/`CONNECTION` non-retryable/не-SQL-попытка (для `check_cost` и `execute_query`) или остаются ретраибельными; как это влияет на `degrade`/`incomplete`/`sql_failures`. Реализовать ruling минимальным изменением, обновить/добавить unit/scripted-тесты (оба инструмента, счётчик SQL-попыток, поведение при исчерпании/недоступности БД, отсутствие регрессии ACL/READ_ONLY), синхронизировать ADR/security/observability.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_react_sql_contour.py src/tests/unit/test_react_tools.py src/tests/unit/test_query_cost.py   # passed
```

### Task 2: BL-108 — детерминированный TTL-тест и ассерт терминала раундов

Убрать `time.sleep(1.8)`/приватный `container.checkpointer._client` из `src/tests/integration/test_react_clarify_resume.py`: публичный шов checkpointer (например, метод проверки наличия сессии/ключей) и/или polling с верхним пределом и коротким интервалом; синхронно обновить проверки наличия ключей в остальных сценариях файла (если метод публичный). В `src/tests/unit/test_react_clarify.py` для `clarify_rounds_exhausted` добавить `assert _solve(third).status is None`. Прогнать unit+integration clarify/Valkey-тесты; убедиться в отсутствии флака и корректном skip без Valkey.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_react_clarify.py src/tests/integration/test_react_clarify_resume.py   # passed (или явный skip без Valkey)
```

### Task 3: закрытие BL-107/BL-108, docs, ревью и закрытие сессии

Обновить backlog-файлы (статус/критерии), строки `solution/backlog/README.md`, `DECISIONS.md`, `progress.md`, `docs/quality-document.md`; отметить критерии в файле сессии; `make check` (EXIT=0, инфра поднята); code-reviewer по диапазону; заполнить REVIEW-GATE, отчёт и выполнить `make close-session S=S11015` (или `--dry-run` preflight). Merge в `milestone/target-arch` — по команде владельца.

**✅ Самопроверка:**

```bash
make check   # EXIT=0
```

## Критерии приёмки

- [x] BL-107: явный ruling архитектора по `UNKNOWN`/`CONNECTION` зафиксирован в ADR/решении; код и синхронные unit/scripted-тесты обоих инструментов (`check_cost`/`execute_query`) соответствуют ruling; docs синхронизированы.
- [x] BL-108: TTL-тест без фиксированного `sleep`/приватного `_client` (polling с верхним пределом и/или публичный шов), проверяет истечение ключей; `clarify_rounds_exhausted` проверяет `_solve(third).status is None`; интеграционные/unit-тесты зелёные или явный skip без Valkey.
- [x] `solution/backlog/BL-107-*.md` и `BL-108-*.md` закрыты и архивированы (по правилам `backlog/README.md`), строки реестра обновлены, `DECISIONS.md`/`progress.md`/`quality-document.md` синхронизированы.
- [x] `make check` зелёный; code-reviewer пройден (REVIEW-GATE), отчёт заполнен; `make close-session S=S11015` выполнен/готов; merge — по команде владельца.

## Ловушки

1. **BL-107:** не расширять/не сужать классы «на глаз» — сначала ruling архитектора; `PERMISSION_DENIED` остаётся `policy_denied=True`, `READ_ONLY` — неретраибельным; `sql_failures` инкрементится только для retryable SQL-сбоев ремонта (`_NON_SQL_ATTEMPT_ERRORS` не ломать).
2. **BL-107/семантика:** `check_cost` использует тот же `_sql_channel_failure`; изменение должно одинаково покрывать оба инструмента и не ломать `parse_explain_estimate` unit-тест `SQLFailureClass.UNKNOWN`.
3. **BL-108/Valkey:** не завязываться на приватный `_client`; polling с верхним пределом, устойчивый к медленному CI; без Valkey интеграционные тесты скипаются через существующий `valkey_available`, не падают.
4. **Гейты:** сессия без фичи — `clean-state` не требует allowlist; ARCH-GATE должен быть заполнен до кода; REVIEW-GATE — до закрытия; не забыть архивировать BL-файлы и строки реестра.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ requires decision → rulings R1–R8 приняты (canon-check architect, 2026-12-19; D-071): R1 — `CONNECTION` non-retryable/не-SQL-попытка в `_sql_channel_failure` (оба инструмента; именованный `frozenset` READ_ONLY+CONNECTION, семантика как `_FUTILE_CLASSES` V5); R2 — `UNKNOWN` остаётся `retryable=True` (смешанный класс: `DataError` исправим, у модели есть ход), не менять enum; R3 — `act` уже даёт `DEGRADE` technical/`incomplete=False`, счётчики не растут, артефакт None; R4 — `policy_denied=False`, ACL-метрики/ADR-005 не трогаются; R5 — тексты/события/поля SSE без изменений; R6 — тесты: scripted CONNECTION для `execute_query`/`check_cost` (degrade, 1 LLM без эскалации, `sql_failures=0`/`m1_failures=0`, cause technical/`incomplete=False`, artifact None, `solve.tool retryable=False policy_denied=False`, `solve.step route=degrade`), handler-тесты обоих инструментов и фиксация UNKNOWN/TIMEOUT/SYNTAX/SEMANTICS ретраибельными, READ_ONLY non-retryable; R7 — тот же коммит: ADR-014 §4.5, security.md, observability.md, ARCHITECTURE.md, quality-document.md, D-071 (новый ADR не нужен); R8 — BL-108: новый метод адаптера/порт не добавлять; polling публичного `get_tuple` с именованными константами верхней границы/интервала; проверки «ключи есть» → `get_tuple is not None`; «все ключи исчезли» — unit `test_valkey_checkpointer.py` через существующий фейковый `scan_iter`; `assert _solve(third).status is None` в `test_react_clarify.py` добавить; V5-тесты не трогать. Evidence: `solution/sessions/S11015_session.md`, `solution/backlog/BL-107-*.md`, `BL-108-*.md`, ADR-014 §4.5, DECISIONS.md D-071]
- REVIEW-GATE: [✅ Ready to merge? Yes — code-reviewer (2026-12-19), диапазон b025d9a..f99ab79: Critical 0 / Important 0 / Minor 2 (ссылки backlog/README после архивации и полнота TTL-теста wr-ключей); Minors закрыты fix-волной 9da1d41 и close-коммитом (README → archive/)]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1 — BL-107 (коммит `f99ab79`):** canon-check architect (needs-decision → R1–R8, D-071): `CONNECTION` non-retryable/не-SQL-попытка в `react_tool_handlers._sql_channel_failure` для `check_cost`/`execute_query` (именованный `_NON_REPAIRABLE_SQL_FAILURE_CLASSES` = READ_ONLY+CONNECTION, семантика `_FUTILE_CLASSES` V5), `UNKNOWN` остаётся ретраибельным; немедленный `degrade(technical)`/`incomplete=False`, счётчики 0, `policy_denied=False`; тесты handler (`test_react_tools.py` +2) и scripted (`test_react_sql_contour.py` +2 CONNECTION, +4 параметризованных UNKNOWN/TIMEOUT/SYNTAX/SEMANTICS с `sql_failures` [1,0]); docs ADR-014 §4.5, security v2.17, observability v1.24, ARCHITECTURE (Факт S11015), DECISIONS D-071.
  - **Task 2 — BL-108 (`f99ab79`):** `test_react_clarify_resume.py` — TTL polling публичного `get_tuple` с константами `_TTL_POLL_TIMEOUT_S=10.0`/`_TTL_POLL_INTERVAL_S=0.05`, без `sleep(1.8)` и `_client`; проверки наличия — `_has_checkpoint` (`get_tuple is not None`); исчезновение всех ключей (включая `wr` после `put_writes`) — unit `test_valkey_checkpointer.py` на фейковом `scan_iter`; `assert _solve(third).status is None` в `test_react_clarify.py`; новых методов адаптера/порта нет.
  - **Task 3 — ревью/закрытие:** `make check` EXIT=0 — `1919 passed, 16 skipped, 1 warning`, `lint-imports` 10/10, self-test ритуалов 38/38; code-reviewer `b025d9a..f99ab79` — Critical 0 / Important 0 / Minor 2, Ready to merge? Yes; Minors закрыты `9da1d41` (TTL wr-ключи) и close-коммитом (ссылки `archive/BL-107`/`archive/BL-108` в `backlog/README.md`); BL-107/BL-108 закрыты и архивированы; `progress.md`, `docs/quality-document.md`, `DECISIONS.md` синхронизированы; `make close-session S=S11015` выполнен.
- Отклонения от плана:
  - **BL-107 (D-071 R2):** `UNKNOWN` оставлен ретраибельным (смешанный класс: `DataError` может зависеть от SQL; у модели есть следующий ход), non-retryable только `CONNECTION` (и существующий `READ_ONLY`), не оба класса из исходного заголовка BL-107; новый ADR не заводился — достаточно D-071.
  - **BL-108 (R8):** вместо нового публичного метода адаптера/порта — polling публичного `get_tuple`; проверка «все ключи исчезли» вынесена в unit на фейковом `scan_iter`, т.к. публичный контракт этого не выражает.
  - **Ревью-волна:** оба Minor закрыты сразу (`9da1d41` + close-коммит), а не перенесены в беклог; ссылки backlog-реестра переведены на `archive/` в close-коммите вместе с переносом файлов `make archive`.
  - **Merge:** ветка `feat-102-react-tools` не мержилась в `milestone/target-arch` — по команде владельца/плану.
- Перенесено в другие сессии:
  - **Батч 4 (S11011–S11013):** eval/A-B, доводка и cleanup V5 — вне скоупа S11015; `test_clarify_resume.py` (V5) с приватным `_client` не трогался по R8; предсуществующая ссылка BL-105 в `backlog/README.md:122` осталась вне изменённых строк (файл уже в archive/).
