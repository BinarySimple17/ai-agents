# S89 — Снимок: точность DDL (typmod/identity/CHECK)

Этап: V6 — пост-cutover каталог (точность снимка) | Владелец: агент | Зависимости: S87, S88 | Оценка: 1.25–1.5 | Статус: ◐ в работе
Фичи: feat-039 (регистрация при старте — фичей, не `harness/*`: продуктовый путь)
Роль по фиче: закрывает

## ⚠️ Прочитай перед началом

BL-100 + BL-098: снимок хранит `data_type` без typmod, не хранит identity и
CHECK-предикаты; DDL-доки теряют точность. Расширяем снимок и рендер,
сохраняя fail-closed и неизменяемость строк (D-028).

Рулинги canon-check S87 (до кода):
- **`data_type` не подменяется.** Это вход семейств типов CI-гейта
  (`domain/edge_ci.types_compatible`); новые данные — только аддитивные
  nullable-колонки (прецедент ADR-013 §4a.4 R1). Регресс: `types_compatible`
  на снимке с typmod.
- **Ревизия снимка — `v1:` → `v2:` явно** (`source_introspector._REVISION_PREFIX`):
  смена состава hash-контракта = новая ревизия того же мира. Пока ingest не
  выполнен, старый v1-снимок даёт `revision_mismatch` → 503 (ADR-013 §4a.8 R6) —
  ingest обязателен в этой же сессии.
- **Канон — новый подраздел ADR-013 §4a.13** с явным supersession §4a.6 R1
  («не расширяем») и §4a.4 R5 («только `information_schema.columns`»), не правка
  прошлых подразделов задним числом. Плюс model-card §3, security §2.1 (CHECK —
  новый недоверенный текст источника в промпте), RISKS.md.
- **Только CHECK** (`contype='c'`): UNIQUE уже рендерится из ключевых колонок
  (`knowledge_sources`); FK по-прежнему не отдаётся (§4a.4 R4).

**Сознательно НЕ делается:** BL-101/105 (S90), правка исторических снимков,
новые гранты агентным ролям, FK/CHECK за пределами allowlist.

### Правила для исполнителя

1. Ветка — `feat-039-snapshot-ddl-fidelity` от `feature/db-separate` (D-058);
   merge — в неё. `milestone/*` — только по команде владельца.
2. Схема — только миграцией control-истории (следующая ревизия; применённые не
   править), строки снимка не правятся (D-028), старые читаются (nullable).
3. После ingest — re-index (`reconcile → ingest → index → smoke`) и upgrade-заметка
   в onboarding-kit: иначе DDL-доки и freshness-гейт разъедутся.
4. Регресс-пины ревизии (`test_source_snapshot.py`, `test_source_catalog.py`)
   обновляются осознанно; старый v1-снимок → 503-регресс обязателен.

## Предусловия

- [x] S87 и S88 закрыты и влиты (BL-098 свободен; eval-пин определён) — обе в `feature/db-separate`
- [x] `make check-topologies` зелёный (baseline обеих плоскостей) — evidence S88: split 142 / single 140+2skip
- [x] `make check` зелёный — S88: `./init.sh` 1780 passed, 1 skipped
- [x] Сессия СТАРТУЕТ: шапка → «◐ в работе», ARCH-GATE до кода

## Задачи

### Task 1: миграция control-истории (аддитивная)

`agent_source_columns`: `type_modifier` (или typmod-строка), `is_identity`,
`identity_generation`; `agent_source_constraints`: `definition` для CHECK.
`data_type` не меняется; все новые колонки nullable; CHECK-форма без секретов.

**✅ Самопроверка:** `make infra-split-migrate` + `ENV_FILE=.env.single make infra-migrate` — идемпотентно; `uv run pytest -q src/tests/integration/test_infra_schema.py`.

### Task 2: интроспектор и ревизия v2

`PgSourceIntrospector`: `pg_attribute.atttypmod`/`attidentity`, `pg_get_constraintdef`
для `contype='c'` в скоупе allowlist; `_REVISION_PREFIX = "v2:"`.
Регрессы: старый v1 → `revision_mismatch`/503; старые строки рендерятся как раньше.

**✅ Самопроверка:** `uv run pytest -q src/tests/integration/test_source_introspection.py src/tests/integration/test_source_catalog.py src/tests/unit/test_source_snapshot.py`.

### Task 3: BL-098 + DDL-рендер

Именованные константы DDL-рендера (BL-098); `numeric(12,2)`, `varchar(n)`,
`GENERATED ALWAYS AS IDENTITY`, CHECK-предикаты; детерминизм/кавычки; FK вне
allowlist не отдаётся.

**✅ Самопроверка:** targeted unit; новый регресс `types_compatible` на снимке
с typmod (семейства не смещаются); при необходимости — расширить SUBSET
`check-topologies.sh` файлом интроспекции.

### Task 4: ingest, re-index, обе топологии

`make reconcile-source-catalog && make ingest-source-catalog && make index-knowledge`;
`make check-topologies`; `make hw06-smoke` split (Layer 3).

**✅ Самопроверка:** ingest: ревизия сменилась (`v2:`), `reconcile` без блокеров;
повторный ingest идемпотентен; smoke split PASS.

### Task 5: eval-after и канон

Eval после смены DDL-контекста против отчёта S86 (пока BL-107 не решён):
**новых broken относительно S86 — ∅**; `unanswered ≤ 0.4138`.
Канон: ADR-013 §4a.13 (supersession), model-card §3, security §2.1, ER v+1,
quality-document, RISKS (guard-риск BL-101 — зафиксировать остаточным), BL-100/098 закрыты.

**✅ Самопроверка:** eval-отчёт с diff относительно `s86`; `make check` +
`make check-topologies` + `git status` чистый.

## Критерии приёмки

- [ ] Снимок хранит typmod/identity/CHECK; `data_type` не изменён; DDL воспроизводит
- [ ] Ревизия `v2:`; старый v1 даёт `revision_mismatch`/503; ingest + re-index выполнены
- [ ] `types_compatible` не сдвинут (регресс на typmod-снимке)
- [ ] Eval: новых broken vs S86 нет; smoke split PASS; обе топологии зелёные
- [ ] Канон (§4a.13/model-card/security/ER/quality/RISKS) тем же коммитом; BL-100/098 закрыты
- [ ] feat-039 `passing` через `make verify-feature`; репо restartable

## Ловушки

1. **Забыть ingest** — v2-ревизия меняет hash-контракт: `/ask`/eval получат 503 до ingest.
2. **Подмена `data_type`** — сдвиг семейств типов CI-гейта; только аддитивные поля.
3. **UNIQUE из `pg_get_constraintdef`** — дубль с рендером ключевых колонок; только CHECK.
4. **Guard `check_declared_references`** срабатывает на имена объявленных таблиц;
   COLLISION-риск зафиксировать в RISKS, политика — S90 (BL-101).

## Гейты субагентов (заполняется по факту)

- ARCH-GATE: ✅ canon-check батча S87–S90 (`architect`, 2026-12-09, evidence: `solution/sessions/archive/S87_session.md:101`) — needs-decision с закрытыми блокерами; рулинги для S89 приняты до кода и перенесены в раздел «Рулинги canon-check S87» выше: (1) `data_type` не подменяется — только аддитивные nullable-колонки; (2) ревизия `v1:` → `v2:` явно, ingest обязателен в сессии; (3) канон — новый §4a.13 с supersession, не правка прошлых подразделов; (4) только CHECK (`contype='c'`), UNIQUE/FK — как было. Границы слоёв/ER-модель не пересматриваются.
- REVIEW-GATE: [✅ вердикт + BASE7..HEAD7 | N/A — причина]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - [что сделано, коммит, прогоны]
- Отклонения от плана:
  - [что сделали не так и почему]
- Перенесено в другие сессии:
  - [ID сессии / BL-NN]
