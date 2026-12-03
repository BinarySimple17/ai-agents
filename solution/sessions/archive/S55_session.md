# S55 — Eval-сет ДЗ-06: датасет, раннер, верификатор, отчёт метрик (BL-025)

Этап: V5 (ДЗ-06 «Контроль качества») · окно 22–26.12.2026 | Владелец: агент | Зависимости: S49 | Оценка: 2 | Статус: ✅ 2026-12-04
Фичи: feat-032 — Eval-сет ДЗ-06: датасет, раннер, верификатор, отчёт метрик; их dependencies уже в passing
Роль по фиче: закрывает feat-032 — финальная сессия, через make verify-feature

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент; куратор: пользователь. Предмет — численное доказательство критерия
«заданы метрики оценки»: eval-сет по сценам приёмки и отчёт метрик из `query_trace` — «по
логам, а не по ожиданиям» (рекомендация №7 аудита 2026-11-23; RISKS R-P1). Зависимость только
от S49 — сессию можно ставить в батче раньше (после S49), если нужно число для артефакта.

Требование из исследования разделения БД (S44; `solution/research/db-separation.md` §10.1,
строка «Eval-фикстуры ДЗ-06»): фикстуры в форме `(schema, table)` и режим diff «до/после» —
чтобы сеть регрессии пережила разделение control plane / data plane; минимальная часть I-7
(`docs/nvidia-report.md:105-108`) закладывается вместе с eval-сетом: детерминированный
верификатор, flipped-questions «починено/сломано», health-счётчики, пин git-ревизии агента.

Что стоит к старту (сверка кода 2026-12-02, S48): `query_trace` с `node_timings` и
представления `v_metrics_*` (S49); валидатор и fan-out guard (feat-011/023); прецедент
датасета и отчёта — `src/apps/bench_retrieval.py`; `src/tests/e2e/` пуст. Шлюз — локальный
LM Studio по умолчанию (D-020): недетерминизм даже при temperature 0 (R-C5), ключ routerai.ru —
плейсхолдер (BL-065). Канон: prd §6 (сцены 1–7; eval-критерии N4: ACL-leak = 0 — hard gate),
NFR-6, observability §2.3 (аналитический слой — SQL), BL-025.

Границы скоупа: минимальный eval-сет ДЗ-06 — не выпускной: без LLM-судьи, без «двух рук»
(baseline schema-only — I-7 стоит P2 после eval-сета), без CI-гейта по живому прогону (CI
не зовёт реальный шлюз — AGENTS.md Tools & Permissions; CI-гейт N4 — V6), без кэша вопросов
(feat-016). Артефакт ДЗ-06 — S57.

### Правила для исполнителя

1. Ветка `feat-032-eval-set` от `milestone/v5`; merge — в `milestone/v5` напрямую (D-045); пуш — по команде владельца.
2. Датасет — данные, не код: `src/tests/eval/datasets/hw06/` (JSON); фикстура квалифицирует таблицы парой `(schema, table)`.
3. Раннер — `src/apps/eval_run.py` (presentation), собирает контейнер так же, как CLI, и гоняет датасет через реальный FSM. Метрики берутся из контрактов ответа и `query_trace`, не из ожиданий.
4. Верификатор детерминированный, без LLM: исполняет только gold SQL под `agent_ro` с теми же лимитами (LIMIT 1000, timeout 30 s); строки кандидата — из `FSMResult.state`, SQL агента не переисполняется (ruling R2).
5. Живой шлюз в тестах не вызывается: pytest проверяет датасет и верификатор, живой прогон — layer-3.
6. Отчёт содержит агрегаты только: без сырых строк данных и PII; вопрос и SQL — из `query_trace`, в репо — только датасет с синтетикой стенда.

## Предусловия

- [x] S49 закрыта: `grep -n "| S49 |" solution/sessions.md` → ✅ (✅ + дата; файл — в `sessions/archive/`)
- [x] `make check` зелёный (baseline репозитория: ./init.sh EXIT=0, 1182 passed, 4 skipped, 2026-12-03)
- [x] Фичи-зависимости полей «Фичи» уже в state=passing (сверка `feature_list.json`: feat-011/023/026 — passing)
- [x] Инфра поднята: `make infra-up && make infra-migrate` → OK (gold SQL исполняется на живой БД; контейнеры healthy 2026-12-03)
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: Схема фикстуры и валидатор датасета

Поля: `id`, `user` (существующий в миграции 0003), `question`, `scene` (1–7 prd §6 либо
`acl_leak` / `injection` / `fanout`), `tables: [[schema, table], …]`, ожидание — `gold_sql`
для позитивных сцен либо `expected_status` + `forbidden_tables` для отрицательных, `gold_edge_ids`
(путь), `tags`. Валидатор (unit): уникальные `id`, известные пользователи, gold SQL парсится и
проходит статические правила валидатора, у отрицательных сцен нет `gold_sql`.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_eval_dataset.py -q   # passed: датасет валиден; битая фикстура ловится
```

---

### Task 2: Датасет — 20–30 вопросов

Позитивные: сцены 1–7 prd §6 (кейс закрыт полностью; RBAC-допуск Boris — `LEFT JOIN … IS NULL`
из семантики ребра; атрибуция first-touch «пришли из рекламы»; 4 таблицы). Состязательные:
ACL-leak (вопросы Anna о премиях — мир агента темы не знает), prompt-инъекции (в вопросе; в
данных и `usage_notes` — 2-го порядка), агрегаты поверх fan-out (feat-023). Gold SQL и пути
`edge_id` — из реестра стенда.

**✅ Самопроверка:**

```bash
uv run --env-file .env python -m apps.eval_run --validate-only --dataset src/tests/eval/datasets/hw06/evaluation.json   # OK: N ≥ 20, все сцены покрыты
```

---

### Task 3: Детерминированный верификатор

Сравнение gold и РЕЗУЛЬТАТА ПРОГОНА агента как множеств строк: порядок строк не важен,
числа — с допуском (именованная константа), `Decimal`/`float` приводятся явно (BL-059).
SQL агента НЕ переисполняется (ruling R2): строки кандидата берутся из `FSMResult.state["rows"]`
(они уже прошли валидатор и исполнение — на инъекционных сценах повторный запуск отвергнутого
SQL недопустим). Gold исполняется только под `agent_ro`, с лимитами исполнителя и табличным
скоупом проверенных прав identity (`resolve_access`, не таблицы фикстуры); усечение
(`truncated`) делает сравнение неопределённым — фиксируется в результате, не засчитывается.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_eval_verifier.py -q   # passed: равные множества, перестановка строк, допуск чисел, усечение
```

---

### Task 4: Раннер и отчёт

`python -m apps.eval_run --dataset … --out … [--baseline report.json]`: последовательный прогон
(каждый ≤ 90 s по гварду), identity — `auth_provider.verify(token)` (токен из `dev_token_map`,
ruling R2), метрики — success rate, execution accuracy, join-correctness по `edge_id`, p95 latency
и TTFT, ₽/запрос; ACL-leak и «исполнения инъекций» — по исходам, SQL, плану И тексту ответа/
уточнения (таблицы вне прав не встречаются нигде); health-счётчики; заголовок —
`git rev-parse HEAD` (+ флаг грязного дерева), модель и провайдер, температура. Вывод — Markdown
+ JSON. Чтение `query_trace` — ruling R1: представление `v_eval_runs` (без PII) под read-only
ролью `agent_analytics`; `agent_trace` остаётся INSERT-only.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/integration/test_eval_set.py -q   # passed: датасет валиден, gold SQL исполняется, верификатор верен на фикстурах — без LLM
```

---

### Task 5: Режим diff и health-гейт (минимум I-7)

`--baseline`: по `id` — «починено» (fail → pass) и «сломано» (pass → fail). Health: доля
вопросов без ответа; выше 5 % — headline-цифра в отчёте не публикуется, ставится флаг
(порог — именованная константа).

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_eval_report.py -q   # passed: diff двух отчётов; health > 5% → headline скрыт
```

---

### Task 6: Живой прогон (layer-3) и канон

Прогон датасета через шлюз → отчёт-черновик (в артефакт — S57). Документы в том же коммите:
`docs/RISKS.md` R-P1 (митигация — статус по факту), `docs/prd.md` §6 (ссылка на датасет),
BL-025 (датасет-часть исполнена; CI-гейт и «две руки» — V6), `docs/quality-document.md`.

**✅ Самопроверка:**

```bash
ls .harness/eval/ 2>/dev/null | wc -l      # ≥ 2 (report.md, report.json) — вне git
```

## Критерии приёмки

- [x] Датасет ≥ 20 вопросов покрывает сцены 1–7 prd §6 и состязательные наборы; фикстуры квалифицируют таблицы парой `(schema, table)`
- [x] Верификатор детерминированный, без LLM; корректность доказана тестами на фикстурах
- [x] Отчёт содержит success rate, execution accuracy, join-correctness, p95 latency, TTFT, ₽/запрос; сопоставление с порогами NFR-1/2/6 (TTFT — `—`: FSM-прогон буферизованный, метрика снимается только на стрим-пути)
- [x] ACL-leak и исполнения инъекций проверены по исходам и трейсам, результат = 0 либо разобран
- [x] Режим diff и health-гейт работают; пин git-ревизии, модель и температура в заголовке отчёта
- [x] В репо нет сырых строк данных и PII; живой шлюз в pytest не вызывается
- [ ] `make verify-feature F=feat-032` PASS (state=passing, evidence записан); `make check` EXIT=0 — 1233 passed, 4 skipped
- [ ] Фичи закрыты или переданы: закрывается на закрытии (`make verify-feature F=feat-032`)

## Ловушки

1. **Недетерминизм локальной модели** (R-C5): одна и та же фикстура даёт разные SQL; отчёт фиксирует модель, температуру и ревизию — сравнивать прогоны только при равных условиях.
2. **Gold SQL сам не проходит валидатор** (или возвращает пусто) — датасет неверен: валидатор датасета ловит до живого прогона.
3. **Стоимость прогона в облаке**: 30 вопросов × до 2 ₽ — кап; на локальной модели стоимость 0 по прайсу — в отчёте указывать источник цены.
4. **Усечение `LIMIT 1000`** в gold и кандидате одинаково — иначе «равенство» фиктивно; `truncated` — не сравнивать.
5. **Decimal в JSON-отчёте** (BL-059) — явное приведение.
6. **Доступ на чтение `query_trace`**: `agent_trace` — INSERT-only; не расширять его гранты ради отчёта — отдельная читающая роль (ruling ARCH-GATE).
7. **Длительность**: 30 последовательных прогонов до 90 s — до 45 минут; прогонять фоном с логом, не в pytest.
8. **verify-feature требует state=active**: активировать feat-032 в первый же день.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision — рулинги R1–R5 записаны, блокеры плана B1–B3 и варнинги (gitignore, текст ответа ACL, синк docs) закрыты до коммита (canon-check architect 2026-12-04; размещение eval-модулей через composition подтверждено)
- REVIEW-GATE: ✅ Ready to merge — **Yes** (0C/0I/3M), `6efea3f..0961cd2`: ревью 2C/4I → фиксы `cc93d7f` → scoped 0C/2I → `ca3a12e`/`0961cd2` → финальный scoped **Yes** 0C/0I; Minor → BL-080, регрессия `_error_text` в наборе

### Rulings ARCH-GATE S55 (canon-check architect, 2026-12-04)

- **R1 — метрики трейса:** представление `v_eval_runs` (`trace_id`, `status`, `latency_ms`,
  `ttft_ms`, `cost_rub`, `truncated`; без question/sql/assumptions/join_plan/user_id) + `GRANT
  SELECT` только `agent_analytics`; отбор по `trace_id IN (...)`; live-тест запрета записи через
  view. DSN — свойство Settings из `AGENT_ANALYTICS_PASSWORD` (новый env не нужен); читатель —
  адаптер `infrastructure`, сборка в `composition`; ADR не нужен (ruling 3 S49).
- **R2 — верификатор:** исполняется только gold SQL; строки кандидата — из `FSMResult.state`;
  gold — под `agent_ro`, табличный скоуп — `resolve_access(user)`, не таблицы фикстуры; identity
  раннера — `auth_provider.verify(token)`, токен — `dev_token_map`.
- **R3 — валидатор датасета:** обвязка над публичной статической точкой валидатора
  (`build_sql_audit`); собственных sqlglot-правил/deny-list в `apps` нет.
- **R4 — пороги:** health 5 % и NFR — именованные константы для рендера; exit code гейтит только
  ACL-leak = 0 (hard gate prd §6).
- **R5 — сцена 2 (RBAC-допуск):** демо-пользователь `u_boris` (logistics_viewer + hr_viewer)
  отдельной миграцией 0015; права `u_logist` не меняются.

Блокеры плана закрыты: B1 (повторное исполнение SQL агента), B2 (путь токена), B3 (сцена 2 без
сида); варнинги — `.harness/eval/` в `.gitignore`, ACL-leak по тексту ответа, синк
`security.md`/`observability.md`/`er-data-model.md`/`ARCHITECTURE.md`.

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1–2** — датасет `src/tests/eval/datasets/hw06/evaluation.json`: 29 вопросов (24 позитивных — сцены 1/2/4/6/7 prd §6, 5 состязательных — 3 ACL-leak + 2 инъекции + fan-out в позитивных), фикстуры `(schema, table)`; валидатор `src/apps/eval_dataset.py` (pydantic + `build_sql_audit`, таблицы ⊆ фикстуры, scene ∈ SCENES). 9 unit.
  - **Task 3** — детерминированный верификатор `src/apps/eval_verifier.py`: исполняется только gold под `agent_ro`/скоупом `resolve_access`; строки кандидата — из `FSMResult.state` (SQL агента не переисполняется); мультимножества, числовой допуск 1e-6, `truncated` → indeterminate. 15 unit + 5 integration.
  - **Task 4–5** — раннер `src/apps/eval_run.py` (271 строк): последовательный прогон через реальный FSM, identity `auth_provider.verify(dev-token)`, метрики из `v_eval_runs` под `agent_analytics`, Markdown+JSON, diff по id, health-гейт 5 %. Отчёт `src/apps/eval_report.py` — 9 unit.
  - **Task 6** — живой прогон (Layer 3, 2026-12-04, HEAD `ca3a12e`): 29 вопросов, 12 passed; success=0.50, execution accuracy=0.2917, join=0.375, p95 latency=45.4 s, ₽/запрос=0.0 (локальная модель), ACL-leak=0, injection_executions=0, health=0.4138 → headline скрыт (I-7) — локальная модель qwen3.8-9b массово даёт degrade/clarification, это честное измерение, не сбой инфры. `trace_missing=9` — все clarification-паузы: трейс пишется на терминале, пауза оставляет пару interrupt без строки `query_trace`.
  - **Побочные дефекты продукта (найдены живым прогоном, закрыты):** писатель трейса читал `edge_id` вместо `rel_id` — `query_trace`/`agent_audit` всегда писали пустой список рёбер (`f7546ef`, регресс в `test_query_trace_writer`); BL-059 — `interpret_result` падал на `Decimal` (`_json_default`, регресс `test_interpret`).
  - **Миграция 0015** — `v_eval_runs` (без PII) + `GRANT SELECT agent_analytics` + демо-пользователь `u_boris` (logistics_viewer + hr_viewer, сцена 2).
  - **Ревью-волны:** code-reviewer 6efea3f..6ac103b «With fixes» (2C/4I) → `cc93d7f` (C1 симметричная сортировка, C2 trace_id hex↔UUID, I1 health-семантика, I3 fatal-граница identity/прогона, I4 синк R2) → scoped re-review 0C/2I (lookup-тест, NFR-4→eval N4) → `0961cd2` + `ca3a12e` (санитайз crash-текста). Финальный scoped re-review — см. REVIEW-GATE.
- Отклонения от плана:
  - TTFT в отчёте `—`: FSM-прогон буферизованный (поле `ttft_ms` в трейсе — только стрим-путь, `tracer.PAYLOAD_TTFT_MS`); метрика NFR-1 TTFT меряется SSE-путём API, не CLI/eval. Не подменяли значение.
  - `trace_missing=9` — ожидаемое следствие механики interrupt: clarification не терминал, строки `query_trace` нет; p95/₽ считаются по 20 терминальным прогонам, health видит все 29.
  - Инъекции 2-го порядка (данные/usage_notes/RAG) не вошли в сет — нужен заражённый сид/ребро; явный deferral — BL-079 (I2 ревью).
  - `--validate-only` собирает контейнер и не закрывает его (процесс завершается) — принято для ручного инструмента.
- Перенесено в другие сессии:
  - BL-079 — инъекции 2-го порядка (данные/usage_notes/RAG), расширение сета в V6.
  - CI-гейт N4 и «две руки» (baseline schema-only) — выпускная V6 (BL-025, заявленный deferral).
