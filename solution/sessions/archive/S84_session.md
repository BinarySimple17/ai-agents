# S84 — BL-067 3.2+3.3: ci_report, активация draft→active, cost-guard

Этап: V6 (выпускная) — волна 3 BL-067, продолжает feat-038 | Владелец: агент | Зависимости: S83 | Оценка: 1.0 | Статус: ✅ 2026-12-09
Фичи: feat-038 — BL-067 волна 3: CI-гейт активации рёбер — пробы через источник, ci_report, draft→active; их dependencies уже в passing
Роль по фиче: продолжает feat-038 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Gate runner из S83 умеет собирать и записывать `ci_report` для `draft`-ребра, но статус
не трогает. Задача сессии — замкнуть жизненный цикл ADR-006 §4.2: активация `draft → active`
**только по passing-отчёту**, владельцем под `registry_writer`, с защитой на уровне БД;
плюс fail-closed и cost-guard как обязательные свойства прогона.

Ключевой факт: у `registry_writer` нет `SELECT` на `agent_relationships` (только
`INSERT, UPDATE`, control baseline) — команда активации не сможет прочитать `ci_report`
обычным `UPDATE ... WHERE`. Рулинг механизма (SECURITY DEFINER функция под владельцем
с `EXECUTE` для `registry_writer` vs расширение грантов) принимается ARCH-GATE до кода.

**Сознательно НЕ делается:** полная тест-матрица и закрытие feat-038 — S85 (канон
этой волны — в коммитах S84, W2 canon-check); cutover `DB_TOPOLOGY=split` — S86;
правки применённых миграций (D-028) — только новый control-файл; правки `hw-06/**` и
`milestone/v5` (D-037).

### Правила для исполнителя

1. Ветка — `feat-038-edge-ci-gate` (продолжение S83); merge — в `feature/db-separate`;
   `milestone/*` и `hw-*` не трогать.
2. Активация — только владелец: отдельная команда под `registry_writer`, одна транзакция;
   агентские роли (`agent_planner` и др.) к реестру по-прежнему read-only. Никакого
   «авто-промоута» из gate runner.
3. DB-защита — новой control-миграцией (`ctrl_0007_*`): применённые файлы не правятся,
   downgrade снимает объект; guard обязан отклонять перевод в `active` без passing-отчёта
   и с `join_operator != '='` (BL-050(c) наследуется гейтом).
4. Fail-closed: источник недоступен, проба упала/таймаутнула, снимок устарел или неполон →
   `ci_report.verdict = error`, активации нет, exit-код ненулевой, операторский текст — фиксированный.
5. Cost-guard — `Settings`-поля с комментарием «почему такое значение» и валидными границами:
   таймаут пробы (≤ канонных 30 s), предельная оценка строк таблицы (`reltuples`), размер выборки,
   число проб на прогон. Полный скан без предела запрещён; `EXPLAIN ANALYZE` — запрещён.

## Предусловия

- [ ] S83 закрыта: `grep -c '^| S83 |.*✅' solution/sessions.md` → `1`
- [ ] `make check` зелёный; `make check-topologies` зелёный
- [ ] Gate runner пишет `ci_report` по `draft`-ребру; статус ребра не меняется
- [ ] feat-038 `active`; feat-037/036 `passing`
- [x] Сессия СТАРТУЕТ: шапка «◐ в работе», ARCH-GATE (в т.ч. рулинг механизма активации) до кода

## Задачи

### Task 1: Канал `registry_writer` в Settings

- Явный DSN-канал владельца реестра (`REGISTRY_WRITER_DSN`, контрольная плоскость) в карте
  Settings по дисциплине D-051/S72: без подстановки логина/пароля, percent-encoded, endpoint
  входит в control-множество (валидатор топологии), `REGISTRY_WRITER_CONTAINER_DSN` — при
  необходимости для compose. Пустой/невалидный DSN — fail-fast только в команду активации,
  не в runtime агента.
- `.env.example` — комментарий «канал только для активации рёбер», пароль синхронен
  `REGISTRY_WRITER_PASSWORD`; секретов в коде/логах нет.
- Канон в том же коммите: DECISIONS D-051 (перечень каналов) + ADR-013 §4a.10; в ADR-005 перечня каналов нет (W3 canon-check).

**✅ Самопроверка:**

```bash
grep -n "REGISTRY_WRITER_DSN" .env.example src/text_to_sql_agent/config/settings.py
uv run pytest src/tests/unit/test_settings.py -q -k "registry_writer or dsn_map"
# ожидаемо: split-валидатор принимает канал; пустой DSN не ломает сборку runtime
```

---

### Task 2: Команда активации `draft → active`

- `apps/activate_edge.py` + `make activate-edge EDGE=<edge_id>`: под `registry_writer`,
  одна транзакция; проверяет `ci_report.verdict = passing`, `edge_version` = версии ребра,
  `snapshot_revision` = текущей ревизии снимка, `join_operator = '='`; переводит `status` в
  `active`, проставляет `reviewed_at` (версию **не** инкрементирует — W1: иначе
  `ci_report.edge_version ≠ version`; правка = +1 по ADR-006 §4.1, активация — не правка);
  ответственный — роль канала в событии, новой колонки нет; при любом несоответствии
  — отказ без изменений (exit 1, фиксированный текст). Свежесть источника S82 — в Python
  до вызова функции (R1).
- Механизм чтения под `registry_writer` — по рулингу ARCH-GATE: рекомендуется SECURITY DEFINER
  функция `agent_activate_edge(edge_id)` (владелец функции — сервисный владелец таблицы,
  `EXECUTE` — только `registry_writer`, `PUBLIC`/агентские роли без `EXECUTE`); альтернатива —
  узкий `SELECT` для `registry_writer`, обоснованный в ADR. Функция не должна позволять
  подмену отчёта: аргумент — только `edge_id`; подмена `ci_report` закрыта триггером W5
  (не владелец таблицы — отказ).
- Аудит: событие `edge_ci.activated` (edge_id, version, reviewed_at, без PII/DSN).

**✅ Самопроверка:**

```bash
make activate-edge EDGE=<passing-draft>      # exit 0; status=active, version+1, reviewed_at set
make activate-edge EDGE=<failing-draft>      # exit 1; status остался draft/прежним
uv run pytest src/tests/integration/test_edge_ci_gate.py -q -k "activate"
```

---

### Task 3: DB-защита активации (новая control-миграция)

- Новый файл `src/migrations/control/versions/<дата>_0007_edge_ci_activation.py`:
  - ограничение/триггер: `UPDATE ... SET status='active'` допустим только при
    `ci_report->>'verdict' = 'passing'` и `join_operator = '='`; иначе исключение с понятным кодом;
  - `INSERT` со `status='active'` — тот же гейт, без исключений по роли (R2; сиды 0001
    применяются раньше 0007, фикстуры вставляют `draft`); обход — только
    `ALTER TABLE … DISABLE TRIGGER` внутри миграции;
  - W5: изменение `ci_report` не владельцем таблицы — отказ (у `registry_writer` есть
    UPDATE на всю таблицу — иначе отчёт подменяем в обход гейта);
  - W7: правка проверяемых CI колонок (`left_table/left_columns/right_table/right_columns/
    join_type/join_operator/cardinality/fanout_guard`) у `active`-ребра — только с
    одновременным понижением в `draft` (иначе ребро остаётся «проверенным» при изменённой заявке);
  - гранты: `registry_writer` — как есть (без DELETE); `agent_planner` — только active-вьюха;
    `PUBLIC` на функцию — revoke.
- Применённые миграции не править (D-028); downgrade снимает триггер/функцию/ограничение.
  Проверить обе истории: control-миграция применяется в single (co-located) и split (control-PG).

**✅ Самопроверка:**

```bash
make infra-migrate && make infra-split-migrate
uv run --env-file .env.split python -c "import os, psycopg; c=psycopg.connect(os.environ['REGISTRY_WRITER_DSN']); c.execute(\"update agent_relationships set status='active' where edge_id='<failing-draft>'\"); print('MUST NOT HAPPEN')" || echo "guard OK"
uv run pytest src/tests/integration/test_edge_ci_gate.py -q -k "guard"
```

---

### Task 4: Fail-closed и cost-guard

- Сценарии отказа: источник недоступен/connect timeout, проба превысила `statement_timeout`,
  таблица больше предельного `reltuples`, снимок устарел/`incomplete` → `ci_report.verdict=error`
  (не `passing`), активация отклонена, exit-код != 0; в событии — причина-код, не DSN.
- Cost-guard в Settings: таймаут пробы, предельная оценка строк (`edge_ci_max_scan_rows`
  с верхней границей), размер выборки, число рёбер на прогон (`edge_ci_max_edges_per_run`,
  новое — R4); дефолты и границы — с комментарием «почему»; значения не «магические» в коде.
  `reltuples` остаётся информативной оценкой, **не** условием запуска (R4/W6: решение
  принимает bounded-count, гейт по оценке давал бы ложные отказы).
- Проверить, что гейт не участвует в runtime-пути ответа (`/ask`, resume, CLI, eval_run):
  это операторская команда, а не блокирующий шаг агента (иначе — регресс латентности).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/integration/test_edge_ci_gate.py -q -k "failclosed or cost_guard"
grep -rn "EDGE_CI_" src/text_to_sql_agent/config/settings.py .env.example   # пороги с «почему»
uv run pytest src/tests/unit/test_settings.py -q -k "edge_ci"
```

## Критерии приёмки

- [ ] `draft → active` возможен только по passing-`ci_report`, одной транзакцией, под `registry_writer`
- [ ] Агентские роли не могут писать в реестр; `activate-edge` не читает и не подменяет отчёт аргументом
- [ ] DB-защита в новой control-миграции отклоняет активацию без passing-отчёта и при `join_operator != '='`; применённые миграции не изменены
- [ ] Источник недоступен/таймаут/большая таблица/устаревший снимок → `error`, активации нет (fail-closed)
- [ ] Cost-guard-пороги — Settings с комментариями и валидными диапазонами; полный скан без предела невозможен
- [ ] Гейт не в runtime-пути ответа; `make check-topologies` зелёный
- [ ] feat-038 остаётся `active` с allowlist (`bash scripts/clean-state-check.sh . feat-038`); передача в S85 записана в `progress.md`
- [ ] Канон тем же коммитом (W2): ADR-006 §4.2, ADR-013 §4a.10, security §2.1 (факт грантов роли — W3), ER, observability, DECISIONS D-056

## Ловушки

1. **`registry_writer` без `SELECT`** — `UPDATE ... WHERE ... RETURNING` упадёт на правах; не выдавайте широкий `SELECT` «чтобы работало» — SECURITY DEFINER функция или узкий грант по рулингу.
2. **Триггер на INSERT** — сиды вставляют `active` напрямую; не сломайте control baseline и тестовые фикстуры. Политика: гейтить только переход в `active`, а не исторические вставки; исключения — документировать.
3. **`bump_settings_version` на UPDATE `ci_report`** — протокол меняется часто; убедитесь, что синк графа не дёргается зря (status не меняется — набор active тот же), а при активации `graph_version` обязан вырасти.
4. **Секреты в отчёте/событиях** — `ci_report` не должен содержать DSN, пароли, имена ролей с паролем; только `probe_role` без креденшелов.
5. **Активация «за компанию»** — не делайте gate runner с флагом `--activate`: два действия, два канала, два рубежа.
6. **Миграции двух историй** — control-миграция не должна случайно попасть в business-историю; проверьте `make infra-migrate` и `make infra-split-migrate`.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ violations — canon-check S84 (2026-12-08, architect): блокеров нет, MUST NOT не затронуты; находки закрыты рулингами R1–R5 + W1–W7 (R1 SECURITY DEFINER `agent_activate_edge`; R2 политика ctrl_0007/INSERT без исключений; R3 опциональный `registry_writer_dsn` в CONTROL_DSN_FIELDS, без compose; R4 cost-guard в Settings + `edge_ci_max_edges_per_run`, `reltuples` информативен; R5 без порта). Фиксация — ADR-013 §4a.10, DECISIONS D-056; план поправлен по W1–W7 до кода.
- REVIEW-GATE: ✅ Ready to merge — ревью `8818832..d76ddac` With fixes (Critical temp-shadow → `ctrl_0008` + регресс; Important freshness → fail-closed) → scoped re-review `ec9b3b3..8cb601a` **Yes 0C/0I/3M** (Minor → BL-106); диапазон `8818832..8cb601a`

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1** — `REGISTRY_WRITER_DSN`: опциональное поле в `CONTROL_DSN_FIELDS` (R3), endpoint/учётка — общим валидатором карты DSN; `.env.example` с «why», контейнерного DSN нет; `test_settings.py` (+2 теста, границы cost-guard); Settings-хелперы unit/integration-тестов сделаны герметичными к каналу (`auth/frontend/gateway`), `writer_conn` в `test_infra_schema.py` использует канал.
  - **Task 2** — команда активации: `domain/edge_ci.py` (префиксы/коды отказов, роль канала), `infrastructure/persistence/pg_edge_activator.py` (вызов SECURITY DEFINER функции, разбор primary-сообщения по коду, проверка `current_user`), `composition/edge_ci.py` (`EdgeActivator`, `build_edge_activator`, проверка учётки DSN до соединения, свежесть S82 требует `ok`), `apps/activate_edge.py` + `make activate-edge`, события `edge_ci.activated|refused`; 10 unit-тестов активации.
  - **Task 3** — `ctrl_0007_edge_ci_activation`: CHECK `status <> 'active' OR join_operator = '='`; BEFORE INSERT/UPDATE триггер (переход/вставка в `active` только по passing-отчёту v1: `edge_version`, текущий снимок, оператор; запрет подмены `ci_report` не владельцем — W5; правка проверяемых колонок active-ребра — только с понижением в `draft` — W7); общая функция условия `edge_activation_refusal`; SECURITY DEFINER `agent_activate_edge(edge_id)` с `EXECUTE` только `registry_writer`; 11 integration-тестов (активация, отказы, гранты, прямой UPDATE, подмена отчёта, INSERT active, W7), обе топологии.
  - **Task 4** — cost-guard: `EDGE_CI_MAX_SCAN_ROWS` верх 1 000 000, новый `EDGE_CI_MAX_EDGES_PER_RUN` (50, 1..500), предел проверяется до проб в `run()`; `reltuples` — информативный (W6); тест «гейт не в runtime-пути ответа» (AST-скан модулей `/ask`, FSM, CLI).
  - **Живой прогон:** draft customers→orders → гейт `passing` (11/11) → `make activate-edge` → `active`, version=1, reviewed_at, событие `edge_ci.activated`; failing-ребро → `report_not_passing`, exit 1, статус `draft`; тестовые строки удалены.
  - **Fix-волна ревью:** Critical C1 — `ctrl_0007` с `search_path = pg_catalog, public` и неквалифицированными именами допускала temp-shadow (`pg_temp` раньше постоянных схем): `registry_writer` подменял `pg_class`/`agent_source_snapshots` и обходил W5/свежесть. Харденинг новой ревизией `ctrl_0008_edge_activation_hard` (`search_path = pg_catalog`, `public.*`/`pg_catalog.*`; `ctrl_0007` не правится — D-028); регресс `test_temp_tables_do_not_bypass_activation_guard` кусается на до-фиксовом состоянии (downgrade → `DID NOT RAISE`); Important I2 — сбой пробы свежести → `freshness_unavailable` + событие refused (не трассировка); Minor — `lock_timeout` перед `FOR UPDATE`, явный `__all__`, проверка `PUBLIC`/`search_path`, комментарий о связи с `REPORT_VERSION`.
  - **Evidence:** `make check` EXIT=0 — 1733 passed, 3 skipped, contracts 10/0; `make check-topologies` EXIT=0 — single 130 passed + 2 skipped, split 132 passed; коммиты `d76ddac` (волна), `ec9b3b3` (fix-волна), `8cb601a` (re-review: единый `__all__`, живой snapshot-вектор) + коммит закрытия. Ревью: With fixes (0C/1I+Critical) → scoped re-review Yes 0C/0I/3M (BL-106).
- Отклонения от плана:
  - Один коммит на волну вместо коммитов по задачам: файлы Settings/композиции пересекаются между Task 1 и Task 4 — дробление потребовало бы hunk-сплита; логическая операция одна (замкнуть активацию).
  - Разбор кода отказа БД — по `diag.message_primary` (psycopg дописывает `CONTEXT` с телом функции в `str(exc)`); тест на формат добавлен.
  - Проверка предела рёбер перенесена до пробы свежести (cost-guard не платит за соединение).
  - `reltuples` оставлен информативным (ruling R4/W6), порог по нему не вводится.
  - Харденинг `search_path` — отдельной ревизией `ctrl_0008`, а не правкой применённой `ctrl_0007` (D-028); revision id укорочен до ≤32 символов (`alembic_version` varchar(32)).
- Перенесено в другие сессии:
  - S85 — полная тест-матрица (~12 сценариев) и закрытие feat-038 через `make verify-feature`, закрытие BL-026/BL-050(c), финальный канон-пакет.
  - BL-105 (`--fk-candidates` в CLI) — беклог, без изменений.
