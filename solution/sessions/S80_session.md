# S80 — BL-067 2.5: DDL-доки из снимка вместо миграции

Этап: V6 (выпускная) — волна 2 BL-067, продолжает feat-037 | Владелец: агент | Зависимости: S79 | Оценка: 1.0 | Статус: ◐ в работе
Фичи: feat-037 — BL-067 волна 2: SourceCatalog — снимок схемы, ingest, FK-кандидаты, DDL-доки и каталог из снимка; их dependencies уже в passing
Роль по фиче: продолжает feat-037 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Снимок схемы строится ingest-командой (S77–S79) и содержит таблицы, колонки, типы,
комментарии и ограничения. Сейчас DDL-доки индексатора читаются из файла миграции 0001
(`composition/knowledge_docs.py:26,38-43`, `knowledge_sources.py:64-66,138-173`) — на внешнем
источнике такого файла нет. Эта сессия переводит DDL-доки на снимок.

**Сознательно НЕ делается:** `columns_catalog` из снимка/A-lite/отзыв грантов (S81),
reconciliation и порог устаревания (S82), изменения `glossary.md`/`few_shot.md` и рёбер.
Семантика отношений остаётся в `relationship_documents` (ADR-003 §4; FK в DDL не проносим).

### Правила для исполнителя

1. Ветка — `feat-037-ddl-from-snapshot` от `feature/db-separate`; merge — в неё; `milestone/*`, `hw-*` не трогать.
2. Источник DDL — **только текущий снимок**; fallback на файл миграции не оставлять (иначе внешний источник снова сломан, а «две истины» разъедутся).
3. Сохранить инвариант ACL: FK-фрагменты (`REFERENCES …`) в индексируемый контент не попадают;
   `check_declared_references` продолжает падать на упоминании таблицы вне `referenced_tables`.
4. Рендер детерминирован: порядок колонок `ordinal_position`, стабильные отступы/кавычки;
   никаких дат, `snapshot_id` и прочего шума в тексте документа.
5. ARCH-GATE до кода: canon-check по ADR-003 §4, ADR-011:79-84, ER, research §9 2.5. Закрыть:
   состав DDL-текста (типы/default/комментарии/кураторские описания), поведение при отсутствии
   снимка, как отличить «нет снимка» от «пустой мир».

### Рulings ARCH-GATE (architect canon-check, 2026-12-07; needs-decision → решения приняты)

- **R1 — схему снимка не расширяем** (D-028, research §9 2.5): DDL-текст = типы,
  `ordinal_position`, `NOT NULL`, `DEFAULT`, PK/UNIQUE + комментарии снимка + кураторские
  описания. CHECK-предикаты, identity, typmod (`numeric(12,2)` → `numeric`), inline-комментарии
  0001 в тексте не воспроизводятся; тест фиксирует **явный список ожидаемых потерь**, а не
  «эквивалентность». `format_type`/identity/`pg_get_constraintdef` — в backlog (S82+).
- **R2 — потерянные знания** (PII-пометки, enum-значения `channel`/`department`/`status`,
  формат `'2026-Q4'`, смысл NULL у `orders.campaign_id`, typmod) восстанавливаются сидом
  `agent_source_descriptions` data-only control-миграцией (не правкой снимка; R3 ADR-013
  §4a.3) — Task 3.
- **R3 — обязательный гейт обеих топологий**: `make check-topologies` в самопроверке Task 2
  и критериях (DoD для волн разделения БД).
- **R4 — канон тем же коммитом**: ADR-013 §4a.6 (рулинги S80), `docs/model-card.md:89`
  (DDL — из снимка, а не файла миграции), комментарий `Makefile` у `index-knowledge`
  (порядок ingest → index), docstring `source_introspector.py` (источник DDL-доков).
- **R5 — слои и размещение**: читатель — `infrastructure/persistence/source_snapshot_reader.py`
  (рядом с писателем; сервисный `POSTGRES_DSN`, control-плоскость в обеих топологиях,
  одна `READ ONLY REPEATABLE READ` транзакция); рендер — чистая функция в
  `knowledge_sources.py` по DTO без новых полей; драйвер списка таблиц — существующий
  `composition.source_catalog.declared_scopes` (реестр, третий читатель не нужен); нового
  порта нет. Ошибки — `SourceSnapshotReadError` / `SourceSnapshotMissingError` /
  `SourceSnapshotEmptyError` в модуле читателя, ре-экспорт через composition, `apps` ловит
  и возвращает код 1 (без traceback), text безопасен (без DSN/комментариев).
- **R6 — fail-closed различение**: пустой реестр → нет строки `is_current` для скоупа →
  снимок без таблиц/колонок → таблица реестра отсутствует в текущем снимке («снимок устарел
  относительно реестра»). Пост-условие composition: число DDL-доков = числу таблиц реестра
  («0 документов, всё ок» недостижимо).

## Предусловия

- [x] S79 закрыта: `grep -c '^| S79 |.*✅' solution/sessions.md` → `1`
- [x] `make check` зелёный; feat-037 `active`
- [x] `make infra-up && make infra-migrate && make ingest-source-catalog` — текущий снимок есть (385, ревизия v1:07a97df0…)
- [x] Сессия СТАРТУЕТ: шапка «◐ в работе», ARCH-GATE резолвлен ДО кода

## Задачи

### Task 1: DDL-документы из снимка

- Новый адаптер `infrastructure/persistence/source_snapshot_reader.py` (R5): `PgSourceSnapshotReader`
  на сервисном `POSTGRES_DSN`; одна `READ ONLY REPEATABLE READ` транзакция; `snapshot_id`
  текущего снимка резолвится отдельным запросом до чтения детей; DTO S78 переиспользуются
  без новых полей, кураторские описания — отдельная read-модель. Ошибки
  `SourceSnapshotReadError` / `SourceSnapshotMissingError` / `SourceSnapshotEmptyError`
  (R6, безопасный текст).
- В `infrastructure/memory/knowledge_sources.py` — чистая `snapshot_ddl_documents(...)`:
  рендер по детерминированному порядку (R1) — заголовок `[таблица: T]`, комментарий таблицы
  и кураторское описание (`--`-строки), `CREATE TABLE "T" (`, колонки по `ordinal_position`
  (`"col" тип [NOT NULL] [DEFAULT …]` + `--`-комментарий/описание), строки `PRIMARY KEY (…)` /
  `UNIQUE (…)`; FK (`f`) и CHECK (`c`) не рендерятся вовсе, имена ограничений и
  `on_delete/on_update` — нет; двойные кавычки с удвоением; никакого `snapshot_id`/`taken_at`.
  `DocKind.DDL`, `referenced_tables=[table]`, `source_ref=f"ddl:{table}"`, `model_version`.
- Драйвер таблиц — `declared_scopes` (реестр), таблицы снимка вне реестра не рендерятся;
  таблица реестра без колонок или отсутствующая в текущем снимке — ошибка (R6).
- `composition/knowledge_docs.py`: убрать `_MIGRATION_0001` и путь чтения файла; собрать
  скоупы реестра, текущий снимок — через reader (DSN control), пост-условие «DDL-доков =
  таблиц реестра» (R6). Нет снимка — ошибка с подсказкой `make ingest-source-catalog`, не fallback.
  `business_tables` для markdown/noise/guard — из тех же скоупов (единый читатель реестра).
- `apps/index_knowledge.py` — docstring/сообщения под новый порядок (ingest → index) и
  перехват ошибок снимка с кодом 1 вместо traceback (R5).

**✅ Самопроверка:**

```bash
grep -rn "_MIGRATION_0001\|versions/20261118_0001" src/text_to_sql_agent/composition src/apps
make ingest-source-catalog && make index-knowledge
uv run pytest src/tests/unit/test_knowledge_sources.py -q
uv run pytest src/tests/unit/test_knowledge_sources.py -q -k snapshot
```

---

### Task 2: Тесты эквивалентности и guard

Обновить/добавить ~8 тестов: DDL из снимка для демо-схемы совпадает по составу
таблиц/колонок с **замороженным** списком (оракул — в тесте; production-путь чтения миграции
удалён) и фиксирует **явный список ожидаемых потерь** (typmod, CHECK, identity, inline-комментарии)
— R1; FK-текст отсутствует; комментарии и кураторские описания попадают в контент;
`check_declared_references` падает на упоминании чужой таблицы в комментарии (на снимке);
отсутствие снимка / пустой снимок / отставшая таблица дают разные понятные ошибки;
перестановка колонок не меняет текст (детерминизм); специальные символы и кавычки в
именах/комментариях не ломают рендер. Интеграционные `-k ddl` — на живом снимке.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_knowledge_sources.py -q
uv run pytest src/tests/integration/test_source_catalog.py -q -k ddl
make check
make check-topologies
```

---

### Task 3: Сид кураторских описаний и канон

- Новая data-only control-миграция (`ctrl_0006_*`): сид `agent_source_descriptions` для
  демо-схемы — перенос знаний, теряемых при переходе с inline-комментариев 0001 (R2):
  PII-пометки (`customers.name`, `employees.name/salary`), enum-значения
  (`campaigns.channel`, `orders.status`, `employees.department`), `bonuses.period` =
  `'2026-Q4'`, `orders.campaign_id` NULL = вне кампаний, typmod `numeric(12,2)`.
  Идемпотентность: `ON CONFLICT DO NOTHING` по partial-unique (описания переживают ingest).
- Канон тем же коммитом (R4): ADR-013 §4a.6 + changelog v1.7, `docs/model-card.md:89`,
  комментарий `Makefile` у `index-knowledge`, docstring `source_introspector.py`.
  ER — без изменения схемы; при необходимости строка про сид описаний в разделе seed.

**✅ Самопроверка:**

```bash
make infra-migrate
uv run --env-file .env python -m apps.index_knowledge   # после ingest, описания в DDL-доках
docker compose exec -T postgres psql -U postgres -d agent -c "SELECT count(*) FROM agent_source_descriptions"
```

## Критерии приёмки

- [ ] DDL-доки строятся из текущего снимка; файл миграции в пути DDL-доков не участвует
- [ ] Тест фиксирует состав таблиц/колонок против замороженного оракула и явный список ожидаемых потерь (R1)
- [ ] FK-фрагменты не попадают в контент; guard `check_declared_references` работает и на снимке
- [ ] Нет снимка / пустой снимок / отставшая таблица → разные явные ошибки с указанием ingest, без fallback; пустой мир не маскируется
- [ ] Сид `agent_source_descriptions` восстановил потерянные знания; описания попадают в DDL-доки
- [ ] `make index-knowledge` проходит после ingest; повторная индексация идемпотентна
- [ ] Канон синхронизирован тем же коммитом (ADR-013 §4a.6, model-card, Makefile, docstring — R4)
- [ ] `make check` и `make check-topologies` зелёные; feat-037 остаётся `active`; `hw-06/**` не изменён
- [ ] Отчёт сессии, REVIEW-GATE, clean-state allowlist заполнены

## Ловушки

1. **`REFERENCES` — утечка имён чужих таблиц.** Не рендерить FK в DDL даже «для полноты»: семантику несёт relationship-док/граф, ACL — критичен.
2. **Комментарий источника может упомянуть другую таблицу.** Guard обязан упасть (fail-closed), а не пропустить; строки снимка не правятся (D-028), описания аддитивны — лечится владельцем источника/куратором, вырезание на лету запрещено; подавление source-комментариев — backlog.
3. **Пустой снимок ≠ пустая схема.** Отсутствие строк — дефект ingest/стыка; ошибка, не «0 документов, всё ок». «Нет снимка», «пустой снимок» и «таблица отстала» — разные ошибки (R6).
4. **Детерминизм.** `taken_at`/`snapshot_id`/`revision` в тексте сломают сравнение и лишние переиндексации; текст — только схема; сортировка — в Python.
5. **Кураторские описания — не источник DDL-типов.** Тип/дефолт — из снимка; описание — текст, не парсится как DDL.
6. **Порядок ingest → index.** Обновите runbook/сообщения; `make index-knowledge` без снимка теперь падает — это ожидаемо.
7. **`hw-06` не трогать.** Артефакт ДЗ-06 заморожен (D-037); изменения индексатора — в V6-ветке, не в `hw-06/`.
8. **Кавычки.** Идентификаторы в снимке уже lower-case (strip+lower в интроспекторе S78), но рендер обязан сам экранировать: двойные кавычки с удвоением `"`; не-ASCII и `"` в именах/комментариях не должны ломать DDL-текст. `quote_ident` — серверная функция, в чистом рендере её нет.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision → решения R1–R6 приняты и внесены в план: R1 снимок не расширяем + явный список потерь в тесте; R2 сид `agent_source_descriptions` (Task 3); R3 `make check-topologies`; R4 канон тем же коммитом; R5 reader/adapter, рендер-чистая функция, драйвер `declared_scopes`, ошибки снимка; R6 порядок fail-closed «нет снимка ≠ пустой мир» + пост-условие docs=registry. (architect canon-check 2026-12-07)
- REVIEW-GATE: [✅ <Ready to merge? вердикт> + <BASE7>..<HEAD7> | N/A — <причина>]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - [Task: что реально сделано, коммиты, число тестов/ассертов, live-прогон]
- Отклонения от плана:
  - [что сделали не так, как в задаче, и почему; каждое отклонение — осознанное]
- Перенесено в другие сессии:
  - [ID сессии — что перенесено и почему; если в беклог — BL-NN-файл в solution/backlog/]
