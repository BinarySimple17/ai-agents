# S99104 — Retrieval-контекст: обогащение карточек рёбер, ролевые запросы, kind-fetch DDL, заглушка реранкера

Этап: V3 — ДЗ-04 «Память агента», follow-up retrieval | Владелец: агент | Зависимости: S26, S99102, S99103 (открыта; её F14 superseded by kind-fetch DDL — ruling ARCH-GATE) | Оценка: 1.5 | Статус: ✅ 2026-12-13
Фичи: — (сессия без фичи; states в `feature_list.json` не меняются)
Роль по фиче: продолжает веху V3 — улучшение сборки retrieval-контекста; фичи не закрывает, `feature_list.json` не меняет

## ⚠️ Прочитай перед началом

Сессия — follow-up к S26/S99102 по итогам разбора флагманского вопроса
`plan_joins_demo` («клиенты, пришедшие из рекламы»). Проблема: в глобальном top-8
ребро `e_customers_orders` стоит 13-м (dense 0.4724 против 0.4811 у 8-го слота),
4 из 8 слотов занимает шумовой корпус; FTS-нога на чисто русском вопросе пуста
(`plainto-AND` требует «пришедш», которого в корпусе нет), rescue-квота выключена
гейтом идентификатора. При этом план верный: путь достраивает граф, `usage_notes`
читаются из реестра. Вывод разбора: это не дефект ранжирования, а смешение
«релевантность знания» и «полнота плана»; DDL и глоссарий вообще не должны
участвовать в семантической лотерее.

Офлайн-замеры до старта (read-only, скрипт вне репозитория; реальная
переиндексация может дать другие абсолютные числа):

- **V6** (в карточку ребра добавить `intent_tags` и колонки джойна — поля уже
  есть в реестре, но не индексируются): dense core hit@5 14/14, MRR
  0.780 → 0.827, nDCG 0.821 → 0.853; hybrid core MRR 0.815 → 0.827,
  nDCG 0.848 → 0.853; identifier nDCG 0.329 → 0.344; на демо-вопросе ребро
  входит в глобальный top-8 (8-е место), curated@8 4/8 → 5/8. Контекстный
  префикс (V3–V5 в эксперименте) отвергнут: core hit@5 падает до 13/14.
- **Ролевая сборка** (glossary top-2 + relationship top-3 + few_shot top-2 +
  все DDL по правам): демо-контекст 3859 символов из бюджета 7000;
  `e_customers_orders` — 2-е в relationship-роли; DDL для `u_logist` — 5 таблиц
  (employees/bonuses отсекает ACL), 1567 символов. Шум в ролевых запросах не
  участвует — это осознанное разделение «контекст» vs «метрика ранжирования».

К моменту старта: S99102 закрыта, `hw-04/README.md` принят; S99103
(сопроводительная) может идти параллельно — зависимости от неё нет. Окружение
v3: БД на head `0010`, LM Studio `127.0.0.1:1234`; в этом worktree `.env`
отсутствует — перед переиндексацией восстановить (не коммитить).

### Правила для исполнителя

1. Рабочая ветка — `harness/retrieval-context` от `milestone/v3` (D-029); в
   detached-worktree сначала создать ветку, не коммитить в detached HEAD.
2. Все три пути чтения (ролевые `search`, kind-fetch DDL, глобальный поиск) —
   с тем же ACL-фильтром `referenced_tables` и `model_version`; обход прав
   недопустим (NFR-4).
3. `bench_retrieval` остаётся глобальным и **с шумом** — это метрика
   ранжирования; ролевые запросы не должны её подменять. Никаких правок
   `RRF_ALPHA_DENSE`, `RRF_K`, rescue-квоты в этой сессии.
4. `plan_joins` продолжает получать **ранжированные** документы со скорами для
   `hit_edge_ids` и порядка кандидатов. Ролевой контекст (все рёбра) в сигналы
   `plan_joins` не отдавать: иначе `_hit_edge_ids` вернёт все рёбра.
5. Реранкер — только заглушка: порт + no-op + проводка + тест. Никаких
   `RERANK_*` в `Settings`, никакого HTTP-адаптера, никаких внешних вызовов.
6. `docs/` и S00 обновляются в том же коммите, что и код: контракт `VectorStore`
   расширяется — синхронизировать раздел «Контракты стыка» S00.
7. `hw-04/README.md` и `hw-04/run-log.md` — артефакт сдачи; без отдельной
   директивы владельца не править (числа в отчёте сессии, не в артефакте).

### Rulings ARCH-GATE (canon-check architect, до кода)

Вердикт: **needs-decision, блокеров нет** (слои/порты/ACL/ветки чистые, ADR не
требуется). Решения, применяемые до первого код-коммита:

1. **F14 superseded by kind-fetch DDL**: точное замыкание `_tables_missing_ddl` /
   `_ddl_closure_docs` заменяется детерминированной выборкой DDL по правам;
   регрессии F14 переписываются на `get_by_kind`, не удаляются. S99103 — в
   зависимостях; `hw-04/run-log.md` не трогаем (исторический артефакт сдачи).
2. **Потеря DDL — деградация**: и пустой `get_by_kind`, и его сбой дают событие
   `agent.degrade` + честную заметку «схемы нет»; сбой ролевого `search` —
   недоступность всего контекста (прежняя семантика).
3. **Урезание DDL бюджетом** — тоже `agent.degrade`: схема либо полна, либо
   помечена деградацией (в e2e проверить и полноправного пользователя).
4. **Реранкер**: один вызов на объединённых кандидатах трёх ролей, DDL в него не
   отдаётся (полнота обязательна), `top_k=None`; fail-open (RerankError → порядок
   сохраняется) и его тест — сразу, не «у будущего адаптера».
5. **`doc_kinds`**: `None` — без фильтра; пустая коллекция — `ValueError`
   (fail-open фильтра чужд deny-by-default), в SQL — `.value`.
6. **`get_by_kind`**: ACL и `model_version` — условно, переиспользуя общие
   SQL-фрагменты `search`; `ctx` keyword-only; unit-тест «предикат прав в SQL».
7. **Синхронность docs в тех же коммитах**: S00 (`VectorStore` + `Reranker`),
   ARCHITECTURE/c4-l2 (адаптер rerank, ролевая сборка), observability.md
   (`closure` → ролевые поля + reason деградации), DECISIONS (Дополнение 4 к
   D-026), quality-document; prd не меняется.
8. **Честность замера V6**: часть прироста может быть следствием формата
   заголовка шума — оговорка в model-card §1, план бенча не меняем.

## Предусловия

- [x] S26 закрыта: `ls solution/sessions/archive/S26_session.md` → файл в архиве
- [x] S99102 закрыта: `ls solution/sessions/archive/S99102_session.md` → файл в архиве
- [ ] `make check` зелёный на старте: `make check` → exit 0 (baseline текущей ветки)
- [x] Инфра поднята: `make infra-up` → postgres/neo4j healthy; `alembic_version` = `s26_0010_hybrid_memory_fts`
- [x] LM Studio отвечает: `curl -s http://127.0.0.1:1234/v1/models` → есть `text-embedding-bge-m3`
- [x] `.env` восстановлен (LLM/embedding/DSN-переменные), `make index-knowledge` выполним
- [x] Сессия СТАРТУЕТ: статус в шапке → «◐ в работе» и ARCH-GATE резолвлен до кода (canon-check `architect` — меняется контракт порта `VectorStore`, либо обоснованный N/A)

## Задачи

### Task 1: V6 — обогатить карточки рёбер полями реестра

`src/text_to_sql_agent/infrastructure/memory/knowledge_sources.py`,
`relationship_documents()`:

- в SELECT добавить `intent_tags, left_columns, right_columns`;
- в контент добавить строки (если поля непустые):
  `Теги: <intent_tags через запятую>` и
  `Джойн: <left>(<left_columns>) = <right>(<right_columns>)`;
- шапку/`Смысл`/`Заметки` не менять; пустые теги/колонки — строку не добавлять;
- guard `check_declared_references` пройдёт: обе таблицы ребра уже объявлены.

Тесты: `src/tests/unit/test_knowledge_sources.py` — состав контента с тегами и
джойном; пустые поля; `source_ref = rel:<edge_id>`; guard.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_knowledge_sources.py -q   # passed
make index-knowledge                                        # индексация без ошибок; counts по видам
make bench-retrieval                                        # hit@5 14/14 = 14/14; MRR/nDCG зафиксировать до/после
```

---

### Task 2: Порт — kind-фильтр в `search` + kind-fetch DDL

`src/text_to_sql_agent/application/ports/vector_store.py`:

- `search(..., doc_kinds: Collection[DocKind] | None = None)` — фильтр по видам
  в ОБЕИХ ногах (dense и FTS), до слияния; `None` — текущее поведение;
- `get_by_kind(doc_kind: DocKind, *, ctx: RunContext) -> list[KnowledgeDocument]` —
  детерминированная выборка всех доступных документов вида (для DDL):
  сортировка по `source_ref`, ACL и `model_version` в SQL, без эмбеддинга.

`src/text_to_sql_agent/infrastructure/memory/pgvector_store.py`:

- в оба шаблона ног добавить `AND doc_kind = ANY(%s)` при непустом фильтре
  (порядок параметров не перепутать; SQL — статические шаблоны);
- keyed-запрос: `WHERE doc_kind = %s AND <ACL> AND model_version = %s ORDER BY source_ref`
  — ACL обязателен: прямой доступ к `ddl:<table>` без фильтра был бы обходом прав;
- `get_by_kind` не возвращает `score` (или `None`) — это не ранжирование.

Тесты: unit — SQL/параметры kind-фильтра и keyed-запроса (fake-курсор);
integration (скип без инфры) — ACL: `u_logist` не видит `ddl:employees`;
`test_container_wiring` — порт реализован; обновить фейки `VectorStore` в тестах.

Синхронизировать S00 «Контракты стыка» (подпись `VectorStore`).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_pgvector_store.py src/tests/integration/test_hybrid_memory.py -q
uv run pytest src/tests/unit/test_container_wiring.py -q
make check
```

---

### Task 3: Ролевая сборка контекста в CLI

`src/apps/cli.py`:

- константы (с «почему»): `GLOSSARY_TOP_K = 2`, `RELATIONSHIP_TOP_K = 3`,
  `FEW_SHOT_TOP_K = 2`; бюджет — существующий `RETRIEVAL_CONTEXT_MAX_CHARS`;
- один эмбеддинг вопроса; три `search(..., doc_kinds=...)`:
  глоссарий, связи, few-shot; плюс `get_by_kind(DocKind.DDL, ctx=...)` — все
  разрешённые таблицы, без эмбеддинга;
- дедуп по `source_ref`, порядок: вопрос-специфичные знания (глоссарий/связи)
  → схема → примеры; резка по бюджету по границе документа;
- шум в ролевых запросах не участвует (его и нет в `doc_kinds`); фильтр
  `doc_kind is NOISE` в `format_retrieval_block` оставить как defense-in-depth;
- **удалить схемное замыкание** `_tables_missing_ddl` / `_ddl_closure_docs` и
  его вызовы; при пустом `get_by_kind` — событие `agent.degrade` (схема без DDL,
  честная заметка), не падение;
- `plan_joins` не трогать: он продолжает вызывать `store.search` без
  kind-фильтра и получает ранжированные документы со скорами.

Тесты: unit `test_retrieval_flow.py` — роли в контексте, отсутствие шума,
бюджет, дедуп, деградация при пустом DDL; `test_agent_flow.py` — системный
промпт не содержит `_DEMO_SCHEMA`; live-прогоны.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_retrieval_flow.py src/tests/unit/test_agent_flow.py -q
uv run --env-file .env python -m apps.cli "клиенты, пришедшие из рекламы" --user u_logist
make sync-graph && uv run --env-file .env python -m apps.plan_joins_demo "клиенты, пришедшие из рекламы"
# в контексте: 2 glossary, 3 relationship (вкл. e_customers_orders), 2 few_shot, все DDL по правам; шума нет
```

---

### Task 4: Заглушка реранкера

- `src/text_to_sql_agent/application/ports/reranker.py` — Protocol
  `rerank(query, documents, *, top_k=None) -> list[KnowledgeDocument]`;
  контракт: порядок обязателен, score информационный; ошибки — типизированный
  `RerankError` (fail-open на стороне потребителя — будущего адаптера);
- `src/text_to_sql_agent/infrastructure/rerank/noop.py` — `NoopReranker`
  (порядок не меняется, режет по `top_k`);
- `composition/container.py` — поле `reranker: Reranker`, по умолчанию
  `NoopReranker()`; никаких `RERANK_*` в `Settings`;
- вызов в ролевой сборке контекста после сбора кандидатов; с no-op поведение
  идентично;
- тесты: no-op сохраняет порядок/режет; сборка вызывает reranker (фейк);
  `build_container()` даёт `NoopReranker`.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_container_wiring.py src/tests/unit/test_retrieval_flow.py -q
uv run pytest src/tests/unit -q
```

---

### Task 5: Замеры, документация, закрытие

- зафиксировать до/после: `make bench-retrieval` (глобальный, с шумом),
  ролевой контекст демо (роли, символы, наличие `e_customers_orders`), live
  CLI/plan_joins_demo;
- обновить `docs/model-card.md` (§1 baseline, если V6 сдвинул метрики),
  `docs/ARCHITECTURE.md` (сборка контекста: роли + kind-fetch DDL),
  `docs/prd.md` (FR-2/FR-3 — если формулировки про top-8/схему затронуты),
  S00 (контракт порта);
- `progress.md` и отчёт сессии — по факту; `hw-04/*` не трогать.

**✅ Самопроверка:**

```bash
make check
make bench-retrieval
bash scripts/guard-subagents.sh
bash scripts/clean-state-check.sh .
```

## Критерии приёмки

- [x] V6: карточки рёбер содержат `intent_tags` и колонки джойна; guard прав проходит; индексация и `bench-retrieval` выполнены, числа до/после записаны
- [x] Порт: `search(doc_kinds=...)` фильтрует обе ноги; `get_by_kind(DDL)` детерминирован, ACL и `model_version` применены; `u_logist` не видит HR-DDL
- [x] CLI-контекст демо: 2 glossary + 3 relationship (вкл. `e_customers_orders`) + 2 few_shot + все разрешённые DDL; шума нет; укладывается в бюджет
- [x] Схемное замыкание удалено; лишних эмбеддингов/поисков на DDL нет; при пустом DDL — деградация с событием
- [x] `plan_joins` не изменил контракт сигналов: путь по-прежнему `campaigns ↔ orders ↔ customers`, `hit_edge_ids` — не все рёбра
- [x] Реранкер: порт + no-op + проводка + тест; `RERANK_*` в env не добавлены; поведение без реранка идентично
- [x] `make check` зелёный; репозиторий restartable; docs/S00 обновлены в тех же коммитах
- [x] Ревью `code-reviewer` пройдено, Critical/Important закрыты; VERDICT в REVIEW-GATE

## Ловушки

1. `ts_rank` для несовпавшего документа возвращает `1e-20`, а не 0 — в симуляции это дало ложные попадания; фильтровать по `@@`, не по `score > 0`.
2. `source_ref` ребра — `rel:<edge_id>` (`RELATIONSHIP_SOURCE_REF_PREFIX`), DDL — `ddl:<table>`; не перепутать при keyed-выборке и тестах.
3. Kind-fetch DDL без ACL — обход прав: `ddl:employees` вернулся бы пользователю без доступа. ACL и `model_version` — в SQL, не пост-фильтр.
4. Ролевой контекст нельзя отдавать в `plan_joins` как сигнал: `_hit_edge_ids` вернёт все рёбра, предранжирование умрёт.
5. V6 меняет эмбеддинги карточек — после переиндексации заново снять ролевые ранги; старые 0.4724/0.482 не переносить в отчёт как факт.
6. `check_declared_references`: строка `Джойн: customers(...) = orders(...)` добавляет имена таблиц в контент — обе уже объявлены в `referenced_tables`; для нового ребра без объявления guard упадёт (это правильно).
7. `VectorStore` — `runtime_checkable` Protocol: фейки в тестах без новых методов сломают `isinstance`; обновить все фейки.
8. В worktree нет `.env` — без него `make index-knowledge`/`bench-retrieval` не пойдут; восстановить из основного checkout, не коммитить.
9. Не менять `RRF_ALPHA_DENSE`/`RRF_K`/rescue-квоту и не убирать шум из бенча — это отдельные решения владельца (отчёт `docs/retrieval-fusion-investigation.md` §5/§11).
10. `_DEMO_SCHEMA` в `SYSTEM_PROMPT` — только `--plain`; в `AGENT_SYSTEM_PROMPT` схемы быть не должно (тест `test_retrieval_flow.py:153`), иначе утечка HR-таблиц и дубль корпуса.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ canon-check architect: needs-decision, блокеров нет (слои/порты/ACL/ветки чистые, ADR не нужен); rulings применены — пустой doc_kinds=ValueError, get_by_kind с ACL+условным model_version из общих SQL-фрагментов, потеря DDL → agent.degrade, reranker один на трёх ролях (fail-open), F14 superseded by kind-fetch; S00/ARCHITECTURE/observability/DECISIONS синхронно в коммитах задач; S99103 — зависимость, hw-04 не трогаем
- REVIEW-GATE: ✅ Ready to merge: With fixes (0 Critical / 1 Important / 3 Minor) → все закрыты (quality-document, fail-open до любого сбоя адаптера, мёртвый фейк, комментарий константы) + регресс на нетипизированный сбой; 0d6625e..5f7690a

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **V6**: карточка ребра несёт `Теги:` и `Джойн:` из реестра; переиндексация 324 док. (ddl 7 / relationship 5 / glossary 7 / few_shot 5 / noise 300); live bench hit@5 14/14 = 14/14, MRR **0.780 → 0.827**, nDCG@5 **0.835 → 0.871** (оговорка о формате шума — в model-card).
  - **Порты**: `search(doc_kinds)` фильтрует dense и FTS до RRF, пустая коллекция — ValueError; `get_by_kind(DDL)` — все доступные DDL, ACL+`model_version` в SQL, порядок `source_ref`, без score. Live ACL: `u_logist` — 5 DDL (нет employees/bonuses), `u_hr` — 2 HR-DDL; integration-тесты на сиде.
  - **Ролевая сборка CLI**: один эмбеддинг, 2 glossary + 3 relationship (вкл. `e_customers_orders`) + 5 DDL + 2 few_shot, шума нет, **4244 из 7000 симв.**; порядок «знания → схема → примеры». F14-замыкание удалено; пустой/сбойный/срезанный бюджетом DDL → `agent.degrade` + заметка «схемы нет»; сбой ролевого поиска — контекст недоступен целиком.
  - **Реранкер**: порт `Reranker` + `NoopReranker` в composition, один вызов на объединённых кандидатах трёх ролей (`top_k=None`, DDL не передаётся), fail-open на любой сбой адаптера; `RERANK_*` в `Settings` нет.
  - **Live**: CLI «клиенты, пришедшие из рекламы» → **10**; `plan_joins_demo` gv=79 → `campaigns ↔ orders ↔ customers`, hit-ребро `e_campaigns_orders` (не все рёбра); `make sync-graph` 7 вершин / 5 рёбер.
  - **Тесты**: `make check` → **EXIT=0, 422 passed** (+31 к baseline 391); новые unit/integration на V6, kind-фильтр/keyed-SQL, ACL, роли, дедуп, fail-open и три вида потери DDL.
  - **Docs**: S00 (контракты `VectorStore`/`Reranker`, раскладка `rerank/`), ARCHITECTURE (+раздел «Retrieval-контекст»), c4-l2, observability (`agent.retrieve`: `closure` → `ddl`, причины деградации), DECISIONS (Дополнение 4 к D-026), model-card (baseline), quality-document; `hw-04/*` не тронут.
- Отклонения от плана:
  - Task 4 (реранкер) выполнен до Task 3 — ролевая сборка сразу использует порт; семантика no-op идентична.
  - Fail-open расширен с `RerankError` на любой сбой адаптера (находка ревью Minor, сделано как defense-in-depth + регресс).
  - S99103 остаётся открытой; внесена в зависимости S99104, ruling «F14 superseded by kind-fetch DDL» записан здесь (файл S99103 не правился).
- Перенесено в другие сессии:
  - Реальный адаптер реранкера — отдельное решение владельца (D-026; сеть только через LLM-шлюз, бюджет ADR-007).
  - Глобальный top-8 на живом корпусе по-прежнему без `e_customers_orders` (роль решает полноту; V6 поднял MRR, но не гарантирует слот) — кандидат в BL-012/датасет бенча.
  - Исторические упоминания F14 в `hw-04/run-log.md` сохранены (артефакт сдачи, не правился).
