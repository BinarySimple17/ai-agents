# S74 — BL-067 волна 1 (1.2): реестр подключений (conn_ref/schema_name) и ER

Этап: V6 (выпускная) — волна 1 BL-067 | Владелец: агент | Зависимости: S73 | Оценка: 1 | Статус: ✅ 2026-12-06
Фичи: feat-036 — BL-067 волна 0+1: антисцепки, карта DSN, две истории Alembic, реестр источников, split-стенд; их dependencies уже в passing
Роль по фиче: продолжает feat-036 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Исполнитель — ИИ-агент. Третий шаг волны 1 (порядок 1.1 → 1.3 → **1.2** → 1.4, план §2.2):
реестр источников в control plane получает **ссылку на подключение** (`conn_ref` — имя
env-переменной, не пароль) и **схему мира** (`schema_name`). Это шов для `SourceCatalog`
волны 2 и для split: «какая таблица из какого подключения/схемы» — данные реестра, а не
хардкод. R9: один data plane — `ds_id` остаётся одним (`pg`), routing не появляется.

**Сознательно НЕ делается:** хранение секретов в БД (запрещено — только имя переменной);
ingest/снимок схемы (волна 2); multi-source routing (R9); второй PG и split-профиль (S75).

### Правила для исполнителя

1. Ветка — `feat-036-connection-registry` от `feature/db-separate` (после S73); merge — в `feature/db-separate` (в `milestone/mvp` — только после полного завершения разделения, D-049); `milestone/v5` и `hw-*` не трогать.
2. Миграция — **новая ревизия control-истории** (после baseline S73), не правка применённых (D-028).
3. `conn_ref` — имя переменной окружения (например, `AGENT_RO_DSN`), `schema_name` — имя
   схемы мира (скаляр, дефолт `public`); никаких паролей/DSN в таблице. Тест-«анти-секрет» обязателен.
4. ER-модель синхронна миграции в том же коммите (AGENTS.md «Data changes»).
5. ARCH-GATE — до кода: canon-check по ADR-011 (реестр источников — импорт метаданных),
   ADR-005 §4, ER; ruling — формат схемы (одна схема скаляром) до миграции.

### Рулинги canon-check (ARCH-GATE S74, до кода)

1. **Формат схемы — скаляр `schema_name`** (не `schema_scope`, не CSV/массив): совпадает с
   `agent_permissions.schema_name` и `Settings.world_schema`; CHECK `^[a-z_][a-z0-9_]*$`.
2. **`conn_ref` остаётся per-table** на `agent_data_sources` (отдельной таблицы подключений нет —
   ADR-011); CHECK `^[A-Z][A-Z0-9_]*$` — имя env-переменной, DSN/пароли невозможны по форме.
3. **Реестр — декларация; runtime-истина схемы — `Settings.world_schema`** до волны 2.
   Пин: `agent_permissions.schema_name` = `agent_data_sources.schema_name` для 7 таблиц.
   Читатель колонки в волне 2 — только через allowlist полей Settings, fail-closed.
4. **Миграция** — новая control-ревизия `ctrl_0002_registry_connections`
   (`down_revision = ctrl_0001_baseline`), `downgrade` обратимый; `UPDATE`/backfill не нужен
   (PG 17: `ADD COLUMN … NOT NULL DEFAULT` не переписывает таблицу).
5. **Рулинги записываются в ADR-013 §4a.2** тем же коммитом, что миграция.

## Предусловия

- [x] S73 закрыта: `grep -c '^| S73 |.*✅' solution/sessions.md` → `1`
- [x] `make check` зелёный; feat-036 в state=active; `make infra-up` поднят
- [x] Control-история Alembic применяется (`make infra-migrate` → head control; живой том: `ctrl_0001_baseline`, 7 строк каталога)
- [x] Сессия СТАРТУЕТ: статус «◐ в работе» + ARCH-GATE резолвлен ДО кода

## Задачи

### Task 1: Миграция реестра

Новая ревизия control-истории: `ALTER TABLE agent_data_sources ADD COLUMN conn_ref text NOT NULL
DEFAULT 'AGENT_RO_DSN' CHECK (conn_ref ~ '^[A-Z][A-Z0-9_]*$')`, `ADD COLUMN schema_name text NOT NULL
DEFAULT 'public' CHECK (schema_name ~ '^[a-z_][a-z0-9_]*$')`. `UPDATE`/backfill не нужен — DEFAULT
заполняет существующие 7 строк. `downgrade` — обратимый (drop columns). Применить на стенде:
существующий legacy-том → только новая ревизия сверху (baseline уже stamp'нут S73).

**✅ Самопроверка:**

```bash
ls src/migrations/control/versions/*.py | tail -3
grep -n "conn_ref\|schema_name" src/migrations/control/versions/*.py
make infra-migrate && docker compose exec -T postgres psql -U postgres -d agent -c "\d agent_data_sources"   # колонки есть
docker compose exec -T postgres psql -U postgres -d agent -c "select count(*) from agent_data_sources where conn_ref='AGENT_RO_DSN'"  # 7
```

---

### Task 2: ER и тесты

Обновить `docs/diagrams/er-data-model.md` (ER: `agent_data_sources` + `conn_ref`/`schema_name`,
история ревизии). Тест `src/tests/integration/test_source_registry.py`: колонки/дефолты,
`conn_ref` — имя переменной (regex env-имени; негатив: URI-DSN и key=value DSN → `CheckViolation`),
`schema_name` непустой и равен `agent_permissions.schema_name` для 7 таблиц, `data_catalog()`
не изменился (7 таблиц), миграция идемпотентна повторным `make infra-migrate`.

**✅ Самопроверка:**

```bash
grep -n "conn_ref\|schema_name" docs/diagrams/er-data-model.md
make infra-up && uv run pytest src/tests/integration/test_source_registry.py -q
make infra-migrate && make infra-migrate     # no-op, exit 0
./init.sh                                     # exit 0
```

---

### Task 3: Канон и передача

Комментарий к колонкам в миграции: «`conn_ref` — имя env-переменной, не DSN/пароль; значение
читает composition (волна 2)» (план v6 §2.2:131; security §2.2 — это канал трейса, не сюда).
Рулинги — в ADR-013 §4a.2 тем же коммитом. Отчёт, REVIEW-GATE, продолжение в `progress.md`.

**✅ Самопроверка:**

```bash
bash scripts/clean-state-check.sh . feat-036
```

## Критерии приёмки

- [x] Новая control-ревизия: `conn_ref` + `schema_name` с дефолтами; применённые миграции не тронуты
- [x] Секретов в реестре нет: тест-«анти-секрет» на `conn_ref`/сиды зелёный
- [x] Существующий том получает колонки без пересоздания; `data_catalog()` не изменился
- [x] ER-модель синхронна миграции в том же коммите
- [x] Multi-source/routing не введён (R9); снимок/ingest не начат (волна 2)
- [x] `hw-06/**` не изменён; `./init.sh` зелёный; отчёт и гейты заполнены
- [x] Фича передана: feat-036 остаётся `active` с allowlist, продолжение в `progress.md`

## Ловушки

1. **`conn_ref` как DSN** — соблазн положить готовый DSN: запрещено (секрет в БД). Только имя переменной; тест это пинит.
2. **Правка baseline S73** вместо новой ревизии — нарушение D-028; миграция только новым файлом control-истории.
3. **Формат схемы** (строка vs CSV vs массив) — решён рулингом R1 (`schema_name`, скаляр); смена после применения = новая миграция.
4. **Legacy-том:** миграция идёт поверх stamp'нутого baseline; `upgrade` не должен пытаться создать `agent_data_sources`.
5. **ER и миграция в разных коммитах** — stale docs; один атомарный коммит.
6. **`NOT NULL DEFAULT` на большой таблице** — здесь 7 строк, но DEFAULT оставить в DDL для будущих; backfill не обязателен.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision → rulings R1–R5 записаны в файле (schema_name-скаляр, conn_ref per-table + CHECK env-имени, реестр-декларация vs Settings.world_schema, новая ревизия ctrl_0002, ADR-013 §4a.2); architect canon-check 2026-12-06
- REVIEW-GATE: ✅ Ready to merge: Yes 0C/0I/0M (ревью 457fd87: With fixes 0C/1I/3M → fix 48bf5a5 → re-review With fixes 0C/1I/1M → fix 0863cc5 → scoped Yes; I-1: DSN деструктивных тестов запинен на scratch; %-escaper legacy возвращён) — 9729e65..0863cc5

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1:** control-ревизия `ctrl_0002_registry_connections`
    (`src/migrations/control/versions/20261206_0002_connection_registry.py`,
    `down_revision = ctrl_0001_baseline`; D-028): `conn_ref text NOT NULL DEFAULT 'AGENT_RO_DSN'`
    CHECK `^[A-Z][A-Z0-9_]*$`, `schema_name text NOT NULL DEFAULT 'public'`
    CHECK `^[a-z_][a-z0-9_]*$`, комментарии колонок, обратимый `downgrade`.
    Живой legacy-том: `ctrl_0001 → ctrl_0002`, 7 строк с дефолтами, повторный
    `make infra-migrate` — no-op (exit 0).
  - **Task 2:** ER v1.16, рулинги R1–R4 в ADR-013 §4a.2, переименование
    `schema_scope → schema_name` в плане/`feature_list.json`/реестре сессий;
    `test_source_registry.py` — 12 integration (колонки/дефолты/имена CHECK,
    негативы URI-DSN/key=value/lowercase и схем `Public`/`a;drop`/пустая, parity
    `agent_permissions.schema_name`, `data_catalog()` = 7 таблиц, head применён).
    Фикс двух S73-тестов: реальный legacy-том 0001–0015 в stamp-сценарии; parity
    baseline через штатный downgrade post-baseline ревизии.
  - **Task 3:** комментарии колонок, quality-document (26 integration по модулю),
    отчёт. Коммиты `457fd87` + review `48bf5a5` + `0863cc5`; `make check` 1487 passed/1 skipped.
- Отклонения от плана:
  - Колонка схемы названа `schema_name`, а не `schema_scope` — рулинг canon-check R1
    (скаляр, совпадение с `agent_permissions.schema_name`/`Settings.world_schema`);
    переименование синхронно в ER/ADR-013/плане/`feature_list.json`/реестре.
  - `test_legacy_volume_stamped_without_ddl` переписан: фиктивный legacy-том (только
    маркер версии) не выдерживает post-baseline DDL; теперь том строится реальной
    цепочкой, stamp доказывается успехом миграции поверх существующей схемы.
  - Parity-тест S73 сравнивает baseline после штатного downgrade — post-baseline
    ревизии законно добавляют объекты (попутно проверена обратимость).
- Перенесено в другие сессии:
  - S75 — 1.4 (второй PG 5433, split-профиль, обе топологии в тестах).
  - S76 — 1.5 (capability-check источника с честным статусом в трейсе).
  - Волна 2 (S77+) — читатель `conn_ref`/`schema_name`: SourceCatalog резолвит
    подключение только через allowlist полей Settings (рулинг R3), fail-closed;
    реестр до этого — декларация, runtime-истина схемы — `Settings.world_schema`.
