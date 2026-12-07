# S79 — BL-067 2.3+2.4: ingest-снимок и очередь FK-кандидатов

Этап: V6 (выпускная) — волна 2 BL-067, продолжает feat-037 | Владелец: агент | Зависимости: S78 | Оценка: 1.5 | Статус: ✅ 2026-12-07
Фичи: feat-037 — BL-067 волна 2: SourceCatalog — снимок схемы, ingest, FK-кандидаты, DDL-доки и каталог из снимка; их dependencies уже в passing
Роль по фиче: продолжает feat-037 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Снимок объявлен (S77), интроспекция со скоупом и отчёт GRANT-дрейфа готовы (S78). Теперь —
офлайн-команда ingest, которая одной транзакцией пишет снимок в control plane, и очередь
FK-кандидатов `agent_fk_candidates` (R4: **не** `agent_edge_proposals`). Семантика ребра
остаётся кураторской: FK — только кандидат владельцу, не активное ребро (ADR-006).

**Сознательно НЕ делается:** DDL-доки из снимка (S80), `columns_catalog`/A-lite/отзыв грантов
(S81), reconciliation и порог устаревания (S82). Runtime-путь запроса не меняется: ingest —
офлайн-операция, не вызов из `/ask`.

### Правила для исполнителя

1. Ветка — `feat-037-source-ingest` от `feature/db-separate`; merge — в неё; `milestone/*`, `hw-*` не трогать.
2. Ingest — `apps/` (точка запуска) → `composition` (сборка) → `infrastructure` (адаптеры);
   `apps` не импортирует `infrastructure` напрямую (F1 S30).
3. Снимок пишется **одной транзакцией**: либо все таблицы/колонки/ограничения/указатель, либо
   ничего. Частичный снимок не становится текущим.
4. Запись — сервисная роль control; чтение физики — роль каталога (S78). Не смешивать DSN.
5. ARCH-GATE до кода: canon-check по ADR-013 §4a.2/§5, ADR-006 §4.4 (контракт заявки), ER,
   research §9 2.3–2.4. Закрыть: fingerprint-состав, идемпотентность (no-op при той же ревизии
   vs новый снимок), dedup-ключ FK-кандидатов, писатель/гранты очереди.

## Предусловия

- [x] S78 закрыта: `grep -c '^| S78 |.*✅' solution/sessions.md` → `1`
- [ ] `make check` зелёный; feat-037 `active`
- [ ] `make infra-up && make infra-migrate`; адаптер S78 отвечает на стенде
- [x] Сессия СТАРТУЕТ: шапка «◐ в работе», ARCH-GATE резолвлен ДО кода

## Задачи

### Task 1: Команда ingest и снимок одной транзакцией

- `src/apps/ingest_source_catalog.py` — точка запуска `make ingest-source-catalog`
  (`uv run --env-file .env python -m apps.ingest_source_catalog`).
- `composition/source_catalog.py` (или аналог) — сборка: allowlist из control, адаптер S78,
  писатель снимка, резолвер `conn_ref`.
- Fingerprint/ревизия: стабильный хэш нормализованного содержимого (таблицы/колонки/типы/
  порядок/ограничения; комментарии — по рулингу). Один и тот же мир → та же ревизия; GRANT-дрейф
  или изменение схемы → новая.
- Запись: новая строка `agent_source_snapshots` + строки tables/columns/constraints +
  переключение `agent_source_snapshot_current` — в `conn.transaction()`. При ошибке — rollback,
  текущий указатель не двигается. Ревизия без изменений — no-op с понятным сообщением.
- Вывод команды: `snapshot_id`, `revision`, счётчики, дрейф (из S78), путь к отчёту. Секретов нет.

**✅ Самопроверка:**

```bash
make infra-up && make infra-migrate && make ingest-source-catalog
make ingest-source-catalog                                   # no-op: та же ревизия
uv run pytest src/tests/integration/test_source_catalog.py -q -k ingest
```

---

### Task 2: Очередь FK-кандидатов `agent_fk_candidates`

- Новая control-ревизия `ctrl_0005_fk_candidates` (`down_revision = "ctrl_0004_source_fk_check"`;
  номер `ctrl_0004` занят уточнением S77): таблица
  `agent_fk_candidates(candidate_id, ds_id, schema_name, left_table, left_columns text[],
  right_table, right_columns text[], status 'open|accepted|rejected', created_at)`,
  `UNIQUE (ds_id, schema_name, left_table, left_columns, right_table, right_columns)` —
  идентичность по содержимому без `constraint_name`; CHECK `array_ndims=1` и
  `cardinality(left)=cardinality(right)>0`; порядок массивов ключа сохраняется (без
  сортировки/смены регистра); агентным ролям грантов нет (R3).
- Ingest вставляет FK-строки снимка (`constraint_type='f'`) через `ON CONFLICT ON CONSTRAINT
  ... DO NOTHING` после дедупа в памяти; повторный ingest дублей не плодит, `status` меняет
  только владелец (append-only, `last_seen_at` нет — R3).
- `agent_edge_proposals` **не меняется**: `question_sample NOT NULL` не подходит для FK (R4).
  ADR-006 §4.4 — дополнение «FK-кандидаты — отдельная очередь»; ER — таблица и связь.

**✅ Самопроверка:**

```bash
make infra-migrate
make ingest-source-catalog
uv run --env-file .env python -c "import os, psycopg; c=psycopg.connect(os.environ['POSTGRES_DSN']); print(c.execute('select count(*) from agent_fk_candidates').fetchone()[0])"   # запомнить N
make ingest-source-catalog
uv run --env-file .env python -c "import os, psycopg; c=psycopg.connect(os.environ['POSTGRES_DSN']); print(c.execute('select count(*) from agent_fk_candidates').fetchone()[0])"   # снова N — дублей нет
uv run pytest src/tests/integration/test_source_catalog.py -q -k fk_candidates
grep -n "agent_fk_candidates" docs/adr/ADR-006-relationship-semantics.md docs/diagrams/er-data-model.md
```

## Критерии приёмки

- [ ] `make ingest-source-catalog` пишет снимок одной транзакцией; сбой не оставляет частичный текущий снимок
- [ ] Повторный ingest идемпотентен; ревизия меняется при изменении схемы/GRANT-дрейфе
- [ ] FK-кандидаты дедуплицированы, INSERT-only, `agent_edge_proposals` не тронут
- [ ] ADR-006 §4.4 и ER синхронны новой очереди; `hw-06/**` не изменён
- [ ] `make check` зелёный; `make check-topologies` (single + split) зелёный — ingest пишет control, читает business; feat-037 остаётся `active`; продолжение в `progress.md`
- [ ] Отчёт сессии, REVIEW-GATE, clean-state allowlist заполнены

## Ловушки

1. **Две транзакции.** Сначала записать снимок, потом отдельно очередь — окно частичного состояния; всё в одной транзакции (или снимок и очередь в одном `with conn.transaction()`).
2. **No-op при той же ревизии.** Не плодите пустые снимки на каждый запуск, иначе `taken_at`/retention и сравнение дрейфа S82 станут бессмысленными.
3. **Fingerprint без ограничений** не заметит смену PK/FK; без `ordinal_position` — перестановку колонок. Состав — рулинг, но он должен покрывать то, что лежит в снимке.
4. **`ON CONFLICT DO NOTHING` требует уникального ограничения**; без него повторный ingest упадёт или создаст дубли. Массивы ключа — в исходном порядке (порядок составного ключа = идентичность), сортировка/регистр ломают парность (R3).
5. **Права очереди.** Если дать ingest `UPDATE` для `last_seen_at`, append-only размывается; решите явно (R4) и зафиксируйте гранты.
6. **Не писать в business-PG.** Снимок и очередь — control; в split `agent_*` на 5433 не существует.
7. **`make ingest-source-catalog` не должен требовать LLM/шлюза** — это офлайн-метаданные.
8. **Секреты/DSN в ошибках.** `str(exc)` psycopg может содержать host/user; используйте безопасный текст.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision: 2 blocker (ctrl_0004 занят → ctrl_0005; обе топологии в критериях) + 3 warning закрыты рулингами R1–R5 — ADR-013 §4a.5 (revision `v1:`+sha256 JSON DTO+drift; идемпотентность no-op/ре-активация/новая строка + advisory lock; очередь с ds_id/schema_name, UNIQUE по содержимому, INSERT-only без last_seen_at, кардинальность ключей; писатель POSTGRES_DSN, одна транзакция, missing_select = откат; слои и канон ADR-013/ADR-006/ER/security); evidence — architect canon-check 2026-12-07, находки закрыты до кода
- REVIEW-GATE: ✅ Ready to merge: Yes — scoped re-review 0C/0I (2 Minor закрыты) + ec69e45..b8e33c3

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Task 1: `snapshot_revision` (`source_introspector.py`) — `v1:` + sha256 канонического JSON снимка (таблицы/комментарии/колонки с ordinal/типом/nullability/default, ограничения с массивами ключа и actions) + отсортированные `missing_select`/`extra_visible`; коллекции сортируются в Python, массивы — в порядке ключа, `None ≠ ''`. `PgSourceSnapshotWriter` (`infrastructure/persistence/source_snapshot_writer.py`): одна транзакция control, `pg_try_advisory_xact_lock`, исходы no-op / ре-активация / новая строка+дети+очередь, `missing_select` — отказ до записи. Composition: `SourceIngestRunner`, `build_source_ingest`/`build_source_ingest_from_env`, ре-экспорт ошибок/констант (F1 S30). `apps/ingest_source_catalog.py` + `make ingest-source-catalog`; вывод — snapshot_id/ревизия/счётчики/дрейф, код 1 при отказе.
  - Task 2: control-ревизия `ctrl_0005_fk_candidates` (`down_revision = ctrl_0004_source_fk_check`): `agent_fk_candidates` (ds_id/schema_name, left/right таблицы и `text[]`-колонки, `status`, `created_at`; UNIQUE по содержимому без имени ограничения; CHECK одномерности и равной непустой кардинальности; partial-индекс открытых по источнику; агентным ролям грантов нет). Ingest пишет FK-строки снимка через дедуп в памяти + `ON CONFLICT ON CONSTRAINT ... DO NOTHING`; `agent_edge_proposals` не тронут.
  - Тесты: +16 unit (`test_source_snapshot.py`: ревизия/порядок/комментарий/ordinal/default/None≠'', смена ограничений, дедуп по содержимому, порядок ключа, отказ битой FK-строки, пин action-констант) + 1 unit runner (`test_source_ingest_runner.py`: интроспекции до записи, один write) + 1 unit интроспектора (нормализация имён ограничений mixed-case) и +8 integration (`test_source_catalog.py`: создание снимка+очереди, no-op, ре-активация исторической ревизии, отказ `missing_select` без движения указателя, повторная вставка FK при новой ревизии через ON CONFLICT, advisory-lock занят, split — очередь только на control, отказ реестра без endpoint). `test_infra_schema.py` изолирован от реального текущего снимка (своя временная схема) и пинит отсутствие грантов на очередь.
  - Коммиты: `3e6621a` (код + канон ADR-013 v1.6 §4a.5, ADR-006 v1.14 §4.4, ER v1.18, security v2.10 §2.1), `f920093` (тесты), `39e08e1` (фикс-волна ревью: безопасный текст отказа реестра, bite-тесты R2/R3/R4, индексы канона), `680fdfb` (follow-up: подпись счётчика).
  - Evidence: `make check` EXIT=0 — 1603 passed/3 skipped (contracts 10/0, guard 89, ritual 38); `make check-topologies` EXIT=0 — single 98+2skip / split 100; живой `make ingest-source-catalog` single: `created` (7 таблиц/31 колонка/16 ограничений/5 FK-кандидатов) → повтор `no-op`, split (`.env.split`) — `no-op` та же ревизия; downgrade/upgrade `ctrl_0005` проверен (очередь пересоздаётся, снимок остаётся).
  - Ревью: `code-reviewer` «With fixes» 0C/5I/7M → все 5 Important (утечка endpoint реестра в CLI, реальное исполнение ON CONFLICT, гранты очереди, нормализация имён ограничений, advisory-lock) и 7 Minor закрыты `39e08e1`/`680fdfb` → scoped re-review «Ready to merge: Yes» 0C/0I + 2 Minor → `b8e33c3`.
- Отклонения от плана:
  - Миграция названа `ctrl_0005_fk_candidates` (в плане — `ctrl_0004`): номер 0004 занят уточнением S77 `ctrl_0004_source_fk_check`; две head в control-истории уронили бы `upgrade head` (blocker canon-check).
  - `last_seen_at` не заводился (план его упоминал): INSERT-only остаётся буквальным, «кандидат ещё в источнике» — соединение с `agent_source_constraints` текущего снимка (R3).
  - Интроспектор S78 подправлен: колонки/таблица ограничений нормализуются к нижнему регистру (как колонки снимка) — иначе для имён в кавычках ключ FK-кандидата разошёлся бы (R3, пин-тест в unit).
  - Проверка текущего снимка в `test_infra_schema.py` взяла временную схему: реальный ingest оставляет current на `(pg, public)`, и тест не должен зависеть от состояния стенда.
  - `make check-topologies` выполнен (single+split) как единственный verification-гейт фичи; plan-критерий дополнен по blocker canon-check.
  - Пункт плана «путь к отчёту» в выводе не реализован: персистентный отчёт — `reconciliation` S82, S79 печатает итог в stdout (ruling architect, set aside).
- Перенесено в другие сессии:
  - S80 — DDL-доки из снимка вместо файла миграции (`agent_source_constraints` — вход).
  - S81 — tenure интроспекции/снимка: отзыв грантов планёра и переподтверждение роли канала каталога (R3 S78, R5 S79).
  - S82 — reconciliation «объявлено/физика/гранты», порог устаревания (`taken_at` в no-op не обновляется — канонический сигнал — проба ревизии; ruling architect S79 вынесен в S82).
