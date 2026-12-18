# S11014 — BL-101/102: комментарии DDL и цепочка ingest

Этап: целевая линия, follow-up батча 1 — закрытие BL-101/BL-102 (ветка `harness/split-minimum`) | Владелец: агент | Зависимости: S11003 | Оценка: 1.0 | Статус: [ ] не начата
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

S11003 закрыла минимальный split-контур: снимок схемы, `make ingest-schema` и freshness-проверку. По итогам оставлены два беклога:

- **BL-101 (P2):** inline-комментарии `-- …` из `src/migrations/business/versions/20261218_0001_business_baseline.py` не сохраняются PostgreSQL как метаданные; снимок `agent_schema_snapshot` строится из `information_schema`, поэтому DDL-доки теряют пояснения (`orders.campaign_id — вне кампаний`, `employees.salary — PII` и т.п.). `ingest` уже читает `col_description` и включает описания в `columns`/`ddl`/`revision_hash`; значит достаточно перенести комментарии в `COMMENT ON` новой business-ревизией.
- **BL-102 (P3):** `make ingest-schema` обновляет только снимок; знания/граф обновляются отдельными `make index-knowledge` (реальный эмбеддер) и `make sync-graph`. ADR-014 §4.6.1(6) обещает «одной командой»; втягивать эмбеддер в ingest/тесты нельзя.

Скоуп сессии — закрыть оба беклога по рекомендациям:
1. **BL-101 — комментарии как данные:** добавить аддитивную business-ревизию (`src/migrations/business/versions/..._comments.py`, `down_revision = biz_0001_baseline`) с `COMMENT ON TABLE`/`COMMENT ON COLUMN` для 7 демо-таблиц и содержательных пояснений из baseline (семантика `orders.campaign_id` — NULL/вне кампаний; `employees.salary` — PII; остальные полезные пометки baseline; не выдумывать новые смыслы). Применённый baseline не редактировать (D-028). Проверить, что ingest действительно переносит и колоночные, и табличные комментарии (`obj_description`/`col_description`) в `columns`/`ddl`/`revision_hash`; если табличные описания не читаются — добавить минимально и покрыть тестом. Регрессия: изменение комментария меняет `revision_hash`; после `make ingest-schema` DDL в снимке/знаниях содержит пояснения.
2. **BL-102 — безопасная цепочка обновления:** не запускать реальный эмбеддер внутри `ingest-schema`. Добавить тонкую операторскую цель `make refresh-schema` (или эквивалент): последовательно `ingest-schema` → `index-knowledge` → `sync-graph` с явным статусом/понятной ошибкой шага; `make ingest-schema` при прямом вызове печатает подсказку о следующих командах. Цепочка не должна требоваться для unit/CI-тестов без эмбеддера; `make check` остаётся зелёным без реального шлюза.
3. **Канон/доки:** обновить формулировку ADR-014 §4.6.1(6) (и, если нужно, план/`scripts/README.md`/`README.md`): снимок обновляет `ingest-schema`, знания/граф — штатная цепочка `refresh-schema` (или явные команды); убрать противоречие «одной командой» vs фактический минимальный контур. Отметить закрытие BL-101 и BL-102 по правилам `solution/backlog/README.md` (статус/реестр/архив при закрытии сессии).

Сознательно НЕ делается:
- полная DDL-fidelity (парсинг исходников миграций, сохранение всех `--`-комментариев, FK/CHECK-рендер) и `SourceCatalog`-обвес;
- автоматический фоновый refresh/эмбеддер в ingest, зависимости unit-тестов от реального LLM/embedding-шлюза;
- изменение ReAct/FSM, схемы контрольных таблиц сверх необходимого, `single`-топология; `milestone/v5`/`milestone/mvp` не трогать.

### Правила для исполнителя

1. Работать на ветке батча `harness/split-minimum` (продолжение после S11003); ветки `milestone/v5`/`milestone/mvp` не изменять.
2. Применённые миграции не редактировать: комментарии — новой business-ревизией; revision id/down_revision согласовать с текущей head business-истории.
3. `COMMENT ON` — идемпотентные SQL-операторы; миграция должна работать на чистой БД и на уже применённом baseline; downgrade — снимать комментарии (или документированный no-op в рамках контура).
4. Реальный эмбеддер/LLM не вызывать из `ingest-schema` и unit-тестов; `refresh-schema` — операторская цель, её шаги должны быть явно разделены и диагностируемы.
5. Секреты/DSN не печатать; `make check` и `guard-subagents.sh` зелёные; доки обновить в том же коммите/сессии, что и код.

## Предусловия

- [ ] S11003 закрыта: `test -f solution/sessions/archive/S11003_session.md` → exit 0
- [ ] `make check` зелёный; рабочая ветка содержит S11001–S11003 (split-минимум)
- [ ] `docker compose ps` → control и business PostgreSQL healthy (для проверки миграции/ingest)
- [ ] Сессия СТАРТУЕТ: статус в шапке → «◐ в работе», ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A)

## Задачи

### Task 1: Комментарии business-схемы (BL-101)

Добавить business-ревизию с `COMMENT ON TABLE/COLUMN` для 7 таблиц и ключевых колонок по мотивам baseline-комментариев. Проверить/при необходимости дополнить ingest чтением `obj_description` (таблицы) и `col_description` (колонки) с включением в `columns`/`ddl`/`revision_hash`. Обновить/добавить unit-тесты снимка (комментарии в DDL, изменение комментария меняет hash) и integration-проверку миграции на чистой БД.

**✅ Самопроверка:**

```bash
make infra-up && make infra-migrate   # business-ревизия комментариев применена
make ingest-schema                    # DDL/columns содержат комментарии; hash изменился
uv run pytest -q src/tests/unit/test_schema_ingest.py src/tests/integration/test_schema_ingest_db.py   # passed (integration — при инфре)
```

### Task 2: `refresh-schema` и подсказка оператору (BL-102)

Добавить цель `make refresh-schema`: последовательно `ingest-schema` → `index-knowledge` → `sync-graph` с понятным выводом/остановкой на ошибке; `make ingest-schema` печатает подсказку о следующих шагах. Убедиться, что `make check`/unit-тесты не требуют реального эмбеддера; проверить цель на стенде (или зафиксировать документированный skip, если шлюз эмбеддера недоступен).

**✅ Самопроверка:**

```bash
make -n refresh-schema   # видны три шага ingest → index-knowledge → sync-graph
make refresh-schema      # успешно на стенде с доступным эмбеддером (или явный отчёт о недоступности)
make check               # EXIT=0
```

### Task 3: Канон и закрытие беклогов

Обновить ADR-014 §4.6.1(6) и при необходимости план/README: ingest обновляет снимок, знания/граф — `refresh-schema`/явные команды; зафиксировать факт закрытия BL-101/BL-102 в `solution/backlog/` (статус + реестр; архивирование по правилам при закрытии). Убедиться, что ссылки/формулировки не противоречат ADR-014 §4.6.1 и плану батчей.

**✅ Самопроверка:**

```bash
grep -n "BL-101\|BL-102" solution/backlog/README.md solution/backlog/BL-10*.md   # статусы закрыты/перенесены по правилам
grep -n "refresh-schema\|ingest-schema" docs/adr/ADR-014-fsm-react-solve-loop.md docs/plans/2026-12-18-target-architecture-plan.md   # согласованная формулировка
git diff --check   # чисто
```

## Критерии приёмки

- [ ] BL-101: новая business-ревизия добавляет `COMMENT ON TABLE/COLUMN`; `make ingest-schema` переносит комментарии в `columns`/`ddl`/`revision_hash`; регрессионные тесты подтверждают, что изменение комментария меняет hash; applied baseline не редактировался.
- [ ] BL-102: `make refresh-schema` выполняет ingest → index-knowledge → sync-graph с явной диагностикой; `ingest-schema` печатает подсказку; реальный эмбеддер не втянут в ingest/CI; `make check` зелёный.
- [ ] ADR-014/план/README согласованы с фактической цепочкой; BL-101/BL-102 закрыты в бэклоге по правилам.
- [ ] В отчёте зафиксированы evidence (команды/вывод, тесты, live-проверка/скипы).

## Ловушки

1. **SQL-комментарии vs `COMMENT ON`:** `--` в миграционном файле не попадает в БД; переносить смысл в `COMMENT ON`, а не учить ingest парсить Python-файл.
2. **Табличные комментарии:** проверить `obj_description` в дополнение к `col_description`; иначе таблицы без описаний, хотя BL-101 требует DDL-контекст.
3. **`revision_hash`:** включить комментарии в канонический срез (как уже сделано для `col_description`); иначе изменение комментариев не инвалидирует снимок и тест дрейфа не сработает.
4. **Порядок цепочки:** `ingest-schema` пишет снимок в control-БД, `index-knowledge` требует реальный эмбеддер и пишет в control-БД, `sync-graph` синкает Neo4j; не смешивать DSN/роли и не запускать `index-knowledge` в unit-тестах.
5. **Makefile на Windows:** рецепты через `bash`/`uv run`; не полагаться на Unix-only shell-конструкции; остановка цепочки на первом fail.
6. **Бэклог-статусы:** формат закрытия — по `solution/backlog/README.md` (статус «закрыт», дата, сессия; реестр; архив — при закрытии сессии); не удалять файлы вручную до архивации.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ <verdict: compliant | violations | needs-decision> + <план/файл> | N/A — <причина>]
- REVIEW-GATE: [✅ <Ready to merge? вердикт> + <BASE7>..<HEAD7> | N/A — <причина>]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - [Task: что реально сделано, коммиты, число тестов/ассертов, live-прогон]
- Отклонения от плана:
  - [что сделали не так, как в задаче, и почему; каждое отклонение — осознанное]
- Перенесено в другие сессии:
  - [ID сессии — что перенесено и почему; если в беклог — BL-99NNN-файл в solution/backlog/]
