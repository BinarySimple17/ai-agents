# S74 — BL-067 волна 1 (1.2): реестр подключений (conn_ref/schema_scope) и ER

Этап: V6 (выпускная) — волна 1 BL-067 | Владелец: агент | Зависимости: S73 | Оценка: 1 | Статус: [ ] не начата
Фичи: feat-036 — BL-067 волна 0+1: антисцепки, карта DSN, две истории Alembic, реестр источников, split-стенд; их dependencies уже в passing
Роль по фиче: продолжает feat-036 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Исполнитель — ИИ-агент. Третий шаг волны 1 (порядок 1.1 → 1.3 → **1.2** → 1.4, план §2.2):
реестр источников в control plane получает **ссылку на подключение** (`conn_ref` — имя
env-переменной, не пароль) и **скоуп схемы** (`schema_scope`). Это шов для `SourceCatalog`
волны 2 и для split: «какая таблица из какого подключения/схемы» — данные реестра, а не
хардкод. R9: один data plane — `ds_id` остаётся одним (`pg`), routing не появляется.

**Сознательно НЕ делается:** хранение секретов в БД (запрещено — только имя переменной);
ingest/снимок схемы (волна 2); multi-source routing (R9); второй PG и split-профиль (S75).

### Правила для исполнителя

1. Ветка — `feat-036-connection-registry` от `feature/db-separate` (после S73); merge — в `feature/db-separate` (в `milestone/mvp` — только после полного завершения разделения, D-049); `milestone/v5` и `hw-*` не трогать.
2. Миграция — **новая ревизия control-истории** (после baseline S73), не правка применённых (D-028).
3. `conn_ref` — имя переменной окружения (например, `AGENT_RO_DSN`), `schema_scope` — список/имя
   схемы мира (дефолт `public`); никаких паролей/DSN в таблице. Тест-«анти-секрет» обязателен.
4. ER-модель синхронна миграции в том же коммите (AGENTS.md «Data changes»).
5. ARCH-GATE — до кода: canon-check по ADR-011 (реестр источников — импорт метаданных),
   ADR-005 §4, ER; ruling — формат `schema_scope` (одна схема/CSV/массив) до миграции.

## Предусловия

- [ ] S73 закрыта: `grep -c '^| S73 |.*✅' solution/sessions.md` → `1`
- [ ] `make check` зелёный; feat-036 в state=active; `make infra-up` поднят
- [ ] Control-история Alembic применяется (`make infra-migrate` → head control)
- [ ] Сессия СТАРТУЕТ: статус «◐ в работе» + ARCH-GATE резолвлен ДО кода

## Задачи

### Task 1: Миграция реестра

Новая ревизия control-истории: `ALTER TABLE agent_data_sources ADD COLUMN conn_ref text NOT NULL
DEFAULT 'AGENT_RO_DSN'`, `ADD COLUMN schema_scope text NOT NULL DEFAULT 'public'` (или решение
canon-check: отдельная таблица подключений, если `conn_ref` не per-table). Заполнить существующие
7 строк значениями дефолта (`UPDATE` внутри миграции или DEFAULT + backfill). `downgrade` —
обратимый (drop columns), если проект держит downgrade для новых ревизий. Применить на стенде:
существующий legacy-том → только новая ревизия сверху (baseline уже stamp'нут S73).

**✅ Самопроверка:**

```bash
ls src/migrations/control/versions/*.py | tail -3
grep -n "conn_ref\|schema_scope" src/migrations/control/versions/*.py
make infra-migrate && docker compose exec -T postgres psql -U postgres -d agent -c "\d agent_data_sources"   # колонки есть
docker compose exec -T postgres psql -U postgres -d agent -c "select count(*) from agent_data_sources where conn_ref='AGENT_RO_DSN'"  # 7
```

---

### Task 2: ER и тесты

Обновить `docs/diagrams/er-data-model.md` (ER: `agent_data_sources` + `conn_ref`/`schema_scope`,
история ревизии). Тест `src/tests/integration/test_source_registry.py`: колонки/дефолты,
`conn_ref` — имя переменной (нет `://`, `password`, `postgresql://`), `schema_scope` непустой,
`data_catalog()` не изменился (7 таблиц), миграция идемпотентна повторным `make infra-migrate`.

**✅ Самопроверка:**

```bash
grep -n "conn_ref\|schema_scope" docs/diagrams/er-data-model.md
make infra-up && uv run pytest src/tests/integration/test_source_registry.py -q
make infra-migrate && make infra-migrate     # no-op, exit 0
./init.sh                                     # exit 0
```

---

### Task 3: Канон и передача

Комментарий к колонкам в миграции: «секрет — по имени переменной; значение читает composition»
(security §2.2). Отчёт, REVIEW-GATE, продолжение в `progress.md`.

**✅ Самопроверка:**

```bash
bash scripts/clean-state-check.sh . feat-036
```

## Критерии приёмки

- [ ] Новая control-ревизия: `conn_ref` + `schema_scope` с дефолтами; применённые миграции не тронуты
- [ ] Секретов в реестре нет: тест-«анти-секрет» на `conn_ref`/сиды зелёный
- [ ] Существующий том получает колонки без пересоздания; `data_catalog()` не изменился
- [ ] ER-модель синхронна миграции в том же коммите
- [ ] Multi-source/routing не введён (R9); снимок/ingest не начат (волна 2)
- [ ] `hw-06/**` не изменён; `./init.sh` зелёный; отчёт и гейты заполнены
- [ ] Фича передана: feat-036 остаётся `active` с allowlist, продолжение в `progress.md`

## Ловушки

1. **`conn_ref` как DSN** — соблазн положить готовый DSN: запрещено (секрет в БД). Только имя переменной; тест это пинит.
2. **Правка baseline S73** вместо новой ревизии — нарушение D-028; миграция только новым файлом control-истории.
3. **Формат `schema_scope`** (строка vs CSV vs массив) — решение canon-check до миграции; смена после применения = новая миграция.
4. **Legacy-том:** миграция идёт поверх stamp'нутого baseline; `upgrade` не должен пытаться создать `agent_data_sources`.
5. **ER и миграция в разных коммитах** — stale docs; один атомарный коммит.
6. **`NOT NULL DEFAULT` на большой таблице** — здесь 7 строк, но DEFAULT оставить в DDL для будущих; backfill не обязателен.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ <verdict: compliant | violations | needs-decision> + <план/файл> | N/A — <причина>]
- REVIEW-GATE: [✅ <Ready to merge? вердикт> + <BASE7>..<HEAD7> | N/A — <причина>]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - [Task: что реально сделано, коммиты, число тестов]
- Отклонения от плана:
  - [что сделали не так, как в задаче, и почему]
- Перенесено в другие сессии:
  - [ID сессии — что перенесено и почему; беклог — BL-NN-файл]
