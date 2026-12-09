# S90 — Каталог: CI-evidence FK и политика комментариев

Этап: V6 — пост-cutover каталог (политика и evidence) | Владелец: агент | Зависимости: S89 | Оценка: 1.25–1.5 | Статус: ✅ 2026-12-09
Фичи: feat-040 (регистрация при старте — продуктовый путь, не `harness/*`)
Роль по фиче: закрывает feat-040

## ⚠️ Прочитай перед началом

BL-105 (CI-пробы как evidence очереди FK-кандидатов, `--fk-candidates`) и
BL-101 (политика подавления source-комментариев с чужими таблицами).
**BL-105 от BL-101 не зависит** и закрывается первым; BL-101 требует рулинга
владельца по варианту (см. файл BL) — без него сессия закрывает только BL-105
и переносит BL-101 в отдельную сессию.

Рулинги canon-check S87 (до кода):
- **Обе задачи меняют схему control plane** → миграции Alembic (применённые не
  править), ER в том же коммите, security §2.1, оракулы
  `test_infra_schema.py`; `CREATE TABLE` вне миграций запрещён (AGENTS.md).
- **Evidence очереди** — отдельная append-only таблица по идентичности кандидата
  + `snapshot_revision` + fingerprint (идемпотентность ADR-013 §4a.9 R6);
  писатель — сервисный DSN, `status` очереди/ребра не трогается; ранжирование —
  чистая функция в `domain`. Канон — **ADR-006 §4.4** (не §4.2), onboarding §5.
- **BL-101** — control-таблица, **не Settings**: политика адресуется по данным
  источника, а не по env (прецеденты ADR-005/§4a.3 R3); default остаётся
  fail-closed, политика подавляет только конкретный комментарий.

Рулинги canon-check S90 (2026-12-09, verdict `needs-decision` — findings закрыты
правками плана ниже, нарушений канона нет):
- **R1 — evidence-таблица.** `agent_fk_candidate_evidence`:
  `candidate_id bigint REFERENCES agent_fk_candidates` (`ON DELETE NO ACTION` —
  история не исчезает), без денормализации идентичности;
  `UNIQUE (candidate_id, snapshot_revision, fingerprint)`; append-only —
  триггером (писатель — owner-DSN, грантом не удержать).
- **R2 — идемпотентность.** `INSERT … ON CONFLICT … DO NOTHING`, без
  `SELECT … FOR UPDATE`/UPDATE; fingerprint — детерминированная часть отчёта
  (без `elapsed_ms`/`estimated_*`, правило `domain/edge_ci.py`); триггер
  `bump_settings_version` на evidence не вешать.
- **R3 — контракт.** Отдельный `fk_candidate_evidence` v1 (candidate_id, verdict,
  checks[] фикс. порядка, snapshot_revision, cost, errors[] без текста), **не**
  `ci_report`: у кандидата нет версии ребра; evidence физически не активирует
  ребро.
- **R4 — шов проб.** Отдельный `PgEdgeCiProbe.measure_candidate` на том же
  адаптере (не синтетический `EdgeDefinition`): общая преамбула транзакции
  (роль `agent_ci_probe`, timeout, REPEATABLE READ READ ONLY) + приватные
  `_overlap_measurement`/`_join_probe`; side/orphans ранжированию не нужны и
  срезают cost-guard.
- **R5 — слои и лимиты.** Domain — VO evidence + чистая `rank_candidates`
  (вход: evidence текущей ревизии, только `open`, кандидат есть в снимке;
  порядок групп: `passing` → `failing` → `error` → неизмеренные; внутри
  `passing`/`failing` — убывание доли overlap, затем `candidate_id`;
  `error`/неизмеренные — по `candidate_id`, измеренная доля у `error` порядок не
  меняет; кандидат, чьей таблицы нет в снимке, — отказ прогона fail-closed);
  infrastructure — SQL/запись; composition — runner (нового
  порта нет); apps — флаг. Cost-guard: bounded-count перед overlap, отдельный
  `EDGE_CI_MAX_CANDIDATES_PER_RUN` (не перегружать предел draft-рёбер). Коды
  выхода: 1 в режиме кандидатов не используется, 2 — error/сбой тулзы.
- **R6 — форма политики BL-101.** `agent_source_suppressions(ds_id, schema_name,
  table_name, column_name NULL = таблица, kind IN (table_comment|column_comment),
  content_sha256 NOT NULL, reason/decided_by/decided_at NOT NULL)`; уникальность —
  два partial index; `action` не вводим. `content_sha256` — пин: смена текста
  источника снимает совпадение, guard снова fail-closed («только конкретный
  комментарий»). Пишет владелец data-миграцией, сид в S90 не нужен, грантов
  агентным ролям нет.
- **R7 — путь политики.** `PgSourceSnapshotReader` читает политику в той же
  транзакции → `SourceSnapshot.suppressions` → фильтр в `snapshot_ddl_documents`
  (`_comment_lines`); guard `check_declared_references` не меняется, кураторские
  описания и CHECK-предикаты политика не покрывает; суперсессия §4a.6 R5 —
  явно в новом ADR-013 §4a.14.
- **Правки плана по findings (закрыты):** Makefile — `make edge-ci-gate
  FK_CANDIDATES=1` (passthrough `--flag` не работает, exit 2); тесты кандидатов
  (нулевой overlap, cast-retry, не-allowlist) — явный шаг Task 2; оракулы
  `test_infra_schema` — новые таблицы (no-agent-grants, append-only, FK,
  уникальность, CHECK); канон — тем же коммитом, что код, Task 4 — только grep;
  события `fk_candidate.*` + observability; у индексатора Tracer нет — аудит
  подавления: поля политики + счётчик подавлений в выводе `index-knowledge`.
- **Вне скоупа:** коллизия имени колонки с именем другой таблицы (BL-099(3)) —
  отдельный **BL-110**; подавление комментария её не чинит (строка определения
  колонки — не комментарий). Guard не ослабляется.

## Правила для исполнителя

1. Ветка — `feat-040-catalog-policy` от `feature/db-separate` (D-058); merge — в неё.
2. Миграции — новыми ревизиями control-истории (следующие номера); строки
   снимков не правятся (D-028); старые данные читаются.
3. BL-105: пробы — тот же адаптер, cost-guard `EDGE_CI_*` обязателен; статус
   ребра меняет только владелец (`make activate-edge`), гейт активации не трогаем.
4. BL-101 без рулинга не кодится; политика не расширяет права `agent_*` и не
   ослабляет guard `check_declared_references` по умолчанию.

## Предусловия

- [x] S89 закрыта (снимок `v2:`, BL-100/098 в archive)
- [x] `make check` зелёный; split-стенд с актуальным снимком
- [x] Решение владельца по BL-101 (вариант) — рулинг 2026-12-09: **вариант 1,
      control-таблица политики** (точечное подавление конкретного комментария,
      default fail-closed); Task 3 в скоупе сессии
- [x] Сессия СТАРТУЕТ: шапка → «◐ в работе», ARCH-GATE до кода

## Задачи

### Task 1: BL-105 — миграция evidence очереди

`ctrl_0011_fk_candidate_evidence` (← `ctrl_0010`): append-only таблица
`agent_fk_candidate_evidence` по R1 (FK на `agent_fk_candidates`, `ON DELETE NO
ACTION`, `UNIQUE (candidate_id, snapshot_revision, fingerprint)`, append-only
триггер, индексы «последняя ревизия кандидата»); CHECK формы (fingerprint/hex,
revision-префикс, verdict-словарь); комментарии объектов. ER v+1, security §2.1
(писатель — сервисный DSN, агентных грантов нет); оракулы `test_infra_schema.py`:
таблица в списке, no-agent-grants, append-only, FK, уникальность, CHECK.

**✅ Самопроверка:** `make infra-split-migrate` + `ENV_FILE=.env.single make infra-migrate`; `uv run pytest -q src/tests/integration/test_infra_schema.py`.

### Task 2: BL-105 — режим кандидатов

`PgEdgeCiProbe.measure_candidate` по R4 (общая преамбула транзакции роли
`agent_ci_probe`, bounded-count перед overlap, cost-guard); read open-кандидатов
текущего снимка; evidence `fk_candidate_evidence` v1 по R3 (verdict/checks
фикс. порядка/cost/errors без текста); запись `ON CONFLICT DO NOTHING` (R2);
чистая `rank_candidates` в `domain` (R5); CLI `--fk-candidates`, Makefile —
`make edge-ci-gate FK_CANDIDATES=1`; отдельный `EDGE_CI_MAX_CANDIDATES_PER_RUN`;
exit 0/2, статус кандидата/ребра не меняется; события `fk_candidate.*` без PII.
Тесты: нулевой overlap → кандидат не подтверждён; int↔text → cast-retry;
не-allowlist → отказ без запроса; повтор не плодит строк; ранжирование
детерминировано.

**✅ Самопроверка:** live на draft-очереди: evidence записан, повтор не плодит
строк; `make edge-ci-gate FK_CANDIDATES=1` exit 0; `make check-topologies`;
статус ребра не изменился.

### Task 3: BL-101 — политика подавления комментариев (рулинг владельца: вариант 1)

`ctrl_0012_source_suppressions` (← `ctrl_0011`): `agent_source_suppressions` по R6
(политика по таблице/колонке + `kind` + `content_sha256`-пин,
`reason/decided_by/decided_at`, два partial unique index, без `action`);
`PgSourceSnapshotReader` читает политику в той же транзакции →
`SourceSnapshot.suppressions`; фильтр `_comment_lines`/`snapshot_ddl_documents`
(R7), guard `check_declared_references` не меняется; default fail-closed;
кураторские описания и CHECK не подавляются. Аудит — поля политики + счётчик
подавлений в выводе `index-knowledge` (Tracer у индексатора нет).

**✅ Самопроверка:** integration: комментарий с чужой таблицей + политика с
верным `content_sha256` → индексация проходит, DDL без утечки; без политики —
fail-closed; изменившийся комментарий → политика не совпала, fail-closed.

### Task 4: канон и закрытие

Канон — **тем же коммитом, что код** (Task 1–3), не отдельной волной:
ADR-006 §4.4 (v1.19, снять «не реализовано» + порядок ingest → CI кандидатов →
решение владельца), ADR-013 новый §4a.14 (v1.17; указатели из §4a.5/§4a.9,
суперсессия §4a.6 R5), ADR-README; ER (v1.24/1.25 сущности evidence/политики),
security §2.1 (писатель evidence, политика), observability (события
`fk_candidate.*`, счётчик подавлений), RISKS R-S7, onboarding §5/§6
(порядок операций, апгрейд), Makefile, quality-document, DECISIONS D-060.
Не трогать: arch-package, ARCHITECTURE, c4-l2, prd, `hw-*/`, `.docs/`.
BL-105 закрыт; BL-101 закрыт; BL-099(3) → BL-110.

**✅ Самопроверка:** `make check` + `make check-topologies` + grep канона.

## Критерии приёмки

- [ ] BL-105: evidence в очереди, идемпотентность, cost-guard, статус не тронут
- [ ] BL-101 реализован только по рулингу; default fail-closed; иначе перенесён
- [ ] Миграции — новыми ревизиями; ER/security/quality тем же коммитом
- [ ] Обе топологии зелёные; feat-040 `passing` через `make verify-feature`
- [ ] Репо restartable

## Ловушки

1. **Политика-исключение из guard** — не должна открывать индексацию чужих таблиц.
2. **BL-105 меняет очередь, не статус ребра** — активация отдельным CLI (S84).
3. **Стоимость проб** — без `EDGE_CI_MAX_*` очередь на большой схеме съест время.
4. **PII в evidence** — только агрегаты, как в `ci_report`.
5. **Уникальность evidence** — fingerprint + snapshot_revision; иначе повторный
   прогон плодит строки (или затирает историю — запрещено).

## Гейты субагентов (заполняется по факту)

- ARCH-GATE: ✅ needs-decision (architect canon-check, 2026-12-09): нарушений канона нет; findings закрыты правками плана и рулингами R1–R7 (evidence-таблица + measure_candidate/rank_candidates, политика suppressions с sha-пином, Makefile FK_CANDIDATES=1, тесты/оракулы, канон тем же коммитом); BL-099(3) → BL-110; реализация — коммит `05c4cab`, фиксы ревью — отдельным коммитом
- REVIEW-GATE: ✅ Yes (code-reviewer, диапазон `11640c3..64dc4be`: повторное ревью 0C/0I — 3 Important первого прохода закрыты: R5-ранжирование + регресс-тест, integration-тесты в SUBSET обеих топологий, герметичные тесты runner/CLI; Minor → BL-112; evidence HEAD — 1834 passed/1 skipped, split 156 / single 154+2skip)

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **BL-105** (коммит `05c4cab`): `ctrl_0011_fk_candidate_evidence`
    (append-only, FK `ON DELETE NO ACTION`, `UNIQUE (candidate_id,
    snapshot_revision, fingerprint)`, триггер, CHECK); `domain/fk_candidates`
    (контракт v1, fingerprint без `elapsed_ms`/`estimated_*`, чистая
    `rank_candidates`); `PgEdgeCiProbe._begin_probe`/`_bounded_rows` + общий
    `measure_candidate`; `PgFkCandidateStore` (open-очередь, `ON CONFLICT DO
    NOTHING`); `EdgeCiCandidateRunner` + `_SourceGateBase`; `--fk-candidates`,
    `make edge-ci-gate FK_CANDIDATES=1`, `EDGE_CI_MAX_CANDIDATES_PER_RUN`;
    события `fk_candidate.run|verdict`; 6 unit + 7 integration.
  - **BL-101** (рулинг владельца — вариант 1): `ctrl_0012_source_suppressions`
    (адрес + `content_sha256`-пин + `reason/decided_by/decided_at`, два partial
    unique index); `SourceSnapshot.suppressions` в транзакции снимка; фильтр
    `snapshot_ddl_documents` (default fail-closed, описания/CHECK не
    подавляются); guard не менялся; счётчик подавлений в `index-knowledge`;
    5 unit + 4 integration.
  - Канон тем же коммитом: ADR-006 v1.19 §4.4, ADR-013 v1.17 §4a.14, ADR README,
    ER v1.24/1.25, security v2.16, observability v1.23, RISKS R-S7 v1.9,
    onboarding §5/§6, quality, D-060; BL-110/BL-111 заведены.
  - Прогоны: `./init.sh` EXIT=0; pytest (инфра поднята) **1834 passed, 1
    skipped**; `make check-topologies` EXIT=0 — split 156 passed / single
    154+2 skipped; live `make edge-ci-gate FK_CANDIDATES=1` — verdict `passing`,
    ranking 5 кандидатов, повтор `writes.unchanged=5`; `make edge-ci-gate`
    (рёбра) не затронут.
  - `make verify-feature F=feat-040` — **PASS**, state=`passing`, evidence
    записан (2026-12-09; `make check-topologies` exit 0).
- Отклонения от плана:
  - Режим кандидатов передаётся в Makefile переменной `FK_CANDIDATES=1`, а не
    `make ... --fk-candidates` (passthrough `--flag` через make не работает —
    finding canon-check S90; CLI-флаг `--fk-candidates` сохранён).
  - В контракт evidence кандидата входит статическая проверка `types` перед
    `value_overlap`/`join_probe` (R3 задаёт фиксированный порядок, но не имена):
    без неё отчёт не объясняет, почему проба не выполнялась (несовместимые типы/
    отсутствующая колонка).
  - Общая часть гейта рёбер и режима кандидатов вынесена в `_SourceGateBase`
    (без изменения поведения; существующие тесты рёбер зелёные).
  - Integration-тест политики переименован в `test_source_suppressions.py`, unit —
    в `test_ddl_comment_suppression.py` (коллизия basename в pytest).
- Ревью (code-reviewer, `11640c3..05c4cab`): Critical — нет; Important 3 — закрыты
  коммитом `4c4ba5e`: (1) `error`-группа ранжирования — по `candidate_id`
  (регресс-тест `test_rank_error_group_is_ordered_by_candidate_id_not_overlap`,
  падал на до-фиксовом порядке), ADR-013 §4a.14 R5 уточнён (группы
  passing→failing→error, отказ снимка при отсутствии таблицы); (2)
  `test_fk_candidate_evidence.py`/`test_source_suppressions.py` добавлены в
  SUBSET `check-topologies` (split 156 / single 154+2skip); (3) герметичные
  тесты `EdgeCiCandidateRunner` (пустая очередь, cost-guard предела, повтор
  `unchanged`, ошибки очереди/снимка/прав/allowlist, сбой пробы) и CLI
  `--fk-candidates` (exit 0/2, взаимоисключение флагов). Minor: имя
  `EDGE_CI_MAX_CANDIDATES_PER_RUN` в `.env.example`/`ENV_NAMES`/границах
  Settings, assert реальной пробы в cast-тесте, ссылки feature_list; остальные
  Minor — BL-112.
- Перенесено в другие сессии:
  - **BL-110** — guard по `\b`-именам: колонка с именем другой таблицы (бывший
    BL-099(3)); политика подавления её не чинит, guard не ослаблен.
  - **BL-111** — integration-фикстура ingest оставляет тестовых FK-кандидатов
    (`ds_id='s80-test-*'`); продуктовая очередь `ds_id='pg'` не затронута.
  - **BL-112** — Minor ревью S90: половинчатый `dry_run` у кандидатского
    runner'а, дубли предикатов allowlist/типов, голые литералы payload,
    соединение на кандидата в `write_evidence`.
  - Live-прогон на стенде записал evidence для 5 продуктовых кандидатов
    (`ds_id='pg'`) — ожидаемый артефакт проверки, append-only.
