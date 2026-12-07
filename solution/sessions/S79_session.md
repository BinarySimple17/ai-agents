# S79 — BL-067 2.3+2.4: ingest-снимок и очередь FK-кандидатов

Этап: V6 (выпускная) — волна 2 BL-067, продолжает feat-037 | Владелец: агент | Зависимости: S78 | Оценка: 1.5 | Статус: [ ] не начата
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

- [ ] S78 закрыта: `grep -c '^| S78 |.*✅' solution/sessions.md` → `1`
- [ ] `make check` зелёный; feat-037 `active`
- [ ] `make infra-up && make infra-migrate`; адаптер S78 отвечает на стенде
- [ ] Сессия СТАРТУЕТ: шапка «◐ в работе», ARCH-GATE резолвлен ДО кода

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

- Новая control-ревизия `ctrl_0004_fk_candidates` (`down_revision = ctrl_0003_*`): таблица
  `agent_fk_candidates(candidate_id, left_table, left_columns text[], right_table,
  right_columns text[], status 'open|accepted|rejected', created_at, last_seen_at)`,
  `UNIQUE` по нормализованному ключу, индексы под владельца; INSERT-only для ingest-роли.
- Ingest вставляет FK-строки снимка (`constraint_type='f'`) через `ON CONFLICT DO NOTHING`;
  повторный ingest не плодит дубли и обновляет `last_seen_at` (если разрешено грантами —
  по рулингу; иначе только INSERT).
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
- [ ] `make check` зелёный; feat-037 остаётся `active`; продолжение в `progress.md`
- [ ] Отчёт сессии, REVIEW-GATE, clean-state allowlist заполнены

## Ловушки

1. **Две транзакции.** Сначала записать снимок, потом отдельно очередь — окно частичного состояния; всё в одной транзакции (или снимок и очередь в одном `with conn.transaction()`).
2. **No-op при той же ревизии.** Не плодите пустые снимки на каждый запуск, иначе `taken_at`/retention и сравнение дрейфа S82 станут бессмысленными.
3. **Fingerprint без ограничений** не заметит смену PK/FK; без `ordinal_position` — перестановку колонок. Состав — рулинг, но он должен покрывать то, что лежит в снимке.
4. **`ON CONFLICT DO NOTHING` требует уникального индекса**; без него повторный ingest упадёт или создаст дубли. Массивы нормализуйте (порядок/регистр).
5. **Права очереди.** Если дать ingest `UPDATE` для `last_seen_at`, append-only размывается; решите явно (R4) и зафиксируйте гранты.
6. **Не писать в business-PG.** Снимок и очередь — control; в split `agent_*` на 5433 не существует.
7. **`make ingest-source-catalog` не должен требовать LLM/шлюза** — это офлайн-метаданные.
8. **Секреты/DSN в ошибках.** `str(exc)` psycopg может содержать host/user; используйте безопасный текст.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ <verdict: compliant | violations | needs-decision> + <план/файл> | N/A — <причина>]
- REVIEW-GATE: [✅ <Ready to merge? вердикт> + <BASE7>..<HEAD7> | N/A — <причина>]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - [Task: что реально сделано, коммиты, число тестов/ассертов, live-прогон]
- Отклонения от плана:
  - [что сделали не так, как в задаче, и почему; каждое отклонение — осознанное]
- Перенесено в другие сессии:
  - [ID сессии — что перенесено и почему; если в беклог — BL-NN-файл в solution/backlog/]
