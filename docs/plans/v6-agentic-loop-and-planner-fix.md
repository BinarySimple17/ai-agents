# V6 — план: BL-109 (дрейф планировщика) + ReAct-профиль агента (Reason → Act → Observe)

- **Статус:** ревизия 4 (2026-12-10) — ревью архитектора учтено, решения владельца по §7 приняты (2026-12-10): план готов к старту с S91; ADR-014 — до S92. **S91 ✅ закрыта 2026-12-10** (BL-109, feat-041 `passing`, eval v5, baseline перепинен); дальше — S92 Toolbox
- **Дата:** 2026-12-10
- **Владелец:** пользователь (решения), агент (исполнение)
- **Веха:** V6 (выпускная); ветка — по решению §7-9 (до реинтеграции `feature/db-separate` → `milestone/mvp`: от `feature/db-separate`, после — от `milestone/mvp`)
- **Источники:** [ADR-002](../adr/ADR-002-fsm-on-code.md) (§3 вариант A отвергнут; §5 revisit-триггер «exploratory-режим / ReAct-контур за явным флагом», строки 122–123), [BL-109](../../solution/backlog/BL-109-planner-anchor-drift.md), [план после разделения БД](v6-post-db-roadmap.md), требования итогового проекта (5/5, в AGENTS.md), [ARCHITECTURE.md](../ARCHITECTURE.md), [security.md](../security.md), [observability.md](../observability.md), [ADR-007](../adr/ADR-007-model-cascade.md), [ADR-008](../adr/ADR-008-structured-output.md), eval-пин S88 (`.harness/eval/baseline`)
- **Не является:** ADR. Пересмотр ADR-002 оформляется отдельным **ADR-014** (номер свободен, `docs/adr/README.md:34`) **до первого кода волны 1**.

## 0. Что изменилось после ревью архитектора

1. `run_probe` **удалён из первой редакции**: он создавал второй контур исполнения SQL мимо `validate_sql` (ARCHITECTURE.md:72; тул-контур удалён в S39/BL-048/D-041). Цикл в первой редакции работает без исполнения SQL.
2. Цикл **вставляется после `build_skeleton`**, а не вместо планировщика: `validate_sql` требует `skeleton`, `join_plan`, `skeleton_hash` (`validate_sql_node.py:113-118`), и модель не должна придумывать связи (ADR-002:97).
3. Цикл — **два узла графа `reason ⇄ act` с условными рёбрами**, не `while` внутри сервиса: гварды капов стоят на рёбрах и иначе не видят итерации.
4. Возврат в цикл — **только по SQL-ошибке** (через `diagnose_error`); ACL-отказ — немедленный `degrade` без retry (routing.py:282-283); «реально пусто» — валидный ответ, не повод искать (routing.py:315-317).
5. Отдельный бюджет цикла не вводится скрыто: кап прогона — 8 LLM-вызовов / 90 s / 2 ₽; `MAX_ROUNDS` ограничен остатком капа. Пересмотр капов — решение владельца (§7-3).
6. Классификатор задачи **вынесен из критического пути**: требование 1.4 уже закрыто ролями узлов + M1-эскалацией; классификатор — отдельная фича/беклог (§7-7).
7. DoD переведён на числовые критерии; baseline перепинивается после BL-109; добавлены join-метрики, adversarial-кейсы аргументов тулов и отдельный латентный критерий react.
8. Явно зафиксировано, что ADR-014 **заменяет** D-041(б)/D-033 п.5 («сохранение тул-контура за флагом») и опирается на триггер ADR-002:122.
9. **Canon-check S91 (2026-12-10):** однотабличного плана в системе не было (`JoinPlan`/`Skeleton` требовали ≥2 таблиц); BL-109 — доменный фикс. Рулинги: zero-edge `JoinPlan` (1 таблица, 0 рёбер) под PLAN; модель выбирает `single_table` в `rank_paths` при любом кандидате (поле обязательно, пустая строка = JOIN, таблицы — из код-построенных кандидатов), план строит код; <2 таблиц — уточнение; вариант «генератор не добавляет колонку» снят; класс — 8 single-table кейсов; eval-снимок «до» + инвариант многотабличных рёбер; verification feat-041 — `make check-topologies`.

## 1. Цель и границы

**Цель:** (1) убрать воспроизводимый дрейф планировщика BL-109 и получить доверяемый eval-базлайн; (2) реализовать **явный цикл Reason → Act → Observe** в середине агентского пути за флагом, не теряя инвариантов безопасности и аудита.

**В скоупе:**
- BL-109: воспроизведение, фикс (якоря/скелет/группировка), регресс q01/q12/q21, eval-after, перепин baseline.
- Порт `Toolbox` и три инструмента: `search_knowledge`, `inspect_schema`, `submit_sql` (SOP — §9.2).
- Узлы `reason`/`act` с рёбрами цикла; `AGENT_MODE=react`; fallback в pipeline.
- Капы на рёбрах, трейс-события и Prometheus-метрики цикла.
- A/B pipeline vs react на заперепиненном baseline; ADR-014; синхронизация канона.

**Вне скоупа:**
- Любое исполнение SQL из инструмента (`run_probe`) — отдельный рулинг после A/B (§7-1).
- Замена pipeline по умолчанию — только после A/B (§7-5).
- Полный supervisor (LLM выбирает канонический узел) — пересмотр ADR-002 целиком.
- Мультиагентность (опц. требование 4.4).
- `feat-012`, `feat-016`, `feat-017`, волна A post-DB (BL-074/088/091) — после этого плана.
- Правки `hw-*`, `milestone/v5`, схемы БД, семантики валидатора.

**Предусловия старта (P):**
1. Решения владельца §7-1…7-9 приняты (или явно отложены с выбранным вариантом).
2. **ADR-014 принят** — до кода волны 1 (S92), не «до волны 2».
3. BL-109 (волна 0) закрыт; baseline перепинен; `make check` + `make check-topologies` зелёные.
4. Решение по ветке (§7-9).

## 2. Точка врезки и режимы

Цикл заменяет **генератор и ремонт** (`generate_sql`/`generate_step_sql`/`diagnose_error` как цель ретрая), но **не** планировщик и не валидацию:

```
resolve_access → clarify? → plan_joins → build_skeleton
                                              │
                                    ┌─────────▼─────────┐
                                    │  reason ⇄ act     │  (AGENT_MODE=react)
                                    └─────────┬─────────┘
                                              │ submit_sql
                                              ▼
                                   validate_sql → check_cost → execute_sql
                                        │                        │
                        hallucination ──┘                  SQL-ошибка
                              │                                 │
                              ▼                                 ▼
                        diagnose_error ◄────────────────────────┘
                              │
                              ├─ SQL-ошибка → reason (observation)
                              ├─ ACL deny   → degrade (без retry)
                              └─ исчерпание → degrade
```

- `build_skeleton` остаётся детерминированным: `skeleton`, `join_plan`, `skeleton_hash` есть до цикла; модель не может придумать связь.
- `validate_sql` — по-прежнему единственный вход в `execute_sql`.
- Пустой результат — валидный ответ (`compact_result`), в цикл не возвращается.
- `AGENT_MODE=pipeline` — текущий маршрут без изменений; `react` — новый профиль. Флаг — env, не per-request (решение §7-4).

| Ось | `pipeline` | `react` |
|---|---|---|
| Выбор следующего шага | код графа | модель выбирает **инструмент** |
| Переходы между каноническими узлами | код | код (внешний FSM не меняется) |
| Число LLM-вызовов | фиксировано | переменное, ограничено остатком капа прогона |
| Выход | `generate_sql` | `submit_sql` (типизированный) или fallback |
| Откат | — | `AGENT_MODE=pipeline` |

## 3. Очередь работ

| Этап | Сессии | Содержание | Зависит от | Оценка |
|---|---|---|---|---|
| **P. Подготовка** | — | Решения §7, ADR-014, выбор ветки | — | 0,3–0,5 |
| **0. BL-109** | S91 | Дрейф планировщика, регресс, eval-after, перепин baseline; `feat-041` закрывает. **✅ S91 закрыта 2026-12-10** | P | 1 |
| **1. Toolbox** | S92 | Порт `Toolbox`; `search_knowledge`, `inspect_schema`, `submit_sql`; SOP; трейс/метрики тулов; `feat-042` начинается | P, 0 | 1,5 |
| **2. Цикл** | S93–S94 | Узлы `reason`/`act`, state, капы, врезка после `build_skeleton`, маршрут `diagnose_error → reason`, тесты; `feat-042` остаётся active | 1 | 3 |
| **3. A/B и канон** | S95 | A/B, метрики, ADR-014/канон/диаграммы, закрытие `feat-042` | 2 | 1,5 |
| **Опц. демо** | S96 | Траектория R→A→O в трейсе, README/демо для сдачи | 3 | 0,5–1 |

**Итог:** 5 сессий критического пути ≈ 7,3 номинала (+1 опционально). Волна A post-DB сдвигается после S95 (§7-10).

## 4. Разбивка по сессиям

| Сессия | Что делаем | Канон / гейт | Оценка |
|---|---|---|---|
| S91 | ✅ **Закрыта 2026-12-10.** BL-109: диагностический снимок «до» и падающий регресс; **zero-edge `JoinPlan`** (1 таблица, 0 рёбер) в domain + однотабличный `Skeleton`; planner: модель выбирает `single_table` в `rank_paths` при любом кандидате (обязательное поле, пустая строка = JOIN), план строит код; <2 таблиц — консервативное уточнение; семантика перепланирования; 8 single-table кейсов; eval-after и перепин baseline (fixed q01/q12/q21, broken = [], unanswered 0.2759) | ARCH-GATE (canon-check S91, F1–F8); `make check` + `check-topologies`; многотабличный инвариант в структурном виде | 1 |
| S92 | `application/ports/toolbox.py` (`specs()`, `run(call) -> ToolResult`); адаптеры: `search_knowledge` (vector+graph), `inspect_schema` (`columns_catalog` из снимка + reconciliation), `submit_sql` (pydantic-схема); ошибки типизированы, текст безопасен; `docs/tools.md` | Слои: порт — application, адаптеры — infrastructure, сборка — composition; ADR-014 принят | 1,5 |
| S93 | Узлы `reason_node`/`act_node`: `llm.complete(role, messages, tools=...)`, `ToolCall` → observation; state-поля `react_messages`, `react_rounds`, `pending_tool_calls`, `submitted`, `react_exit_reason`; `MAX_ROUNDS` из остатка капа; обрезка observation; scripted-траектории | ARCH-GATE; капы на рёбрах; нет `Command(goto)`/prebuilt | 2 |
| S94 | Врезка в граф: `build_skeleton → reason`, `act → reason`, `reason → submit_sql`, `submit_sql → validate_sql`; `diagnose_error → reason` только по SQL-ошибке; `AGENT_MODE` fallback; ACL-deny → `degrade`; property-тест «нет SQL мимо валидатора»; resume/checkpointer | Граф — только рёбра; `make check-topologies` | 1 |
| S95 | A/B: парный diff fixed/broken, success/accuracy, p95, токены/₽, rounds, tool-error rate, cap-hit rate; ADR-014 v1, C4 L3, state-agent, sequence; prd/security/observability/RISKS/ARCHITECTURE/AGENTS; закрытие `feat-042` | code-reviewer; evidence в `feature_list.json` и отчёте | 1,5 |

## 5. DoD и критерии

Общее для всех волн:
- `make check` зелёный; для волн, трогающих граф — `make check-topologies` (split первым, затем single), fail-closed;
- `hw-06/**` и `milestone/v5` не изменены; docs в том же коммите; code-reviewer после зелёного `make check`;
- ARCH-GATE стартованной сессии заполнен до первого кода; находки закрыты/решены;
- L3 на реальном шлюзе — только вручную (`make hw06-smoke`), из тестов — моки (AGENTS.md:171).

| Волна | Критерий приёмки |
|---|---|
| 0. BL-109 | Zero-edge план — first-class (валидатор пропускает 1 таблицу/0 рёбер и отвергает JOIN); q01 → `COUNT(*)` без JOIN (gold 400), q12/q21 → одна колонка; класс 8 single-table кейсов зафиксирован; многотабличный инвариант «при непустом gold рёбра плана до = после»; eval-after: новых `broken` — ∅; `unanswered_rate ≤ baseline`; ACL-leak = 0 |
| 1. Toolbox | Каждый инструмент вызывается через `ToolCall`; ошибка → observation, не исключение; SOP в `docs/tools.md`; валидатор не продублирован; аргументы тулов в аудите (маскирование по BL-069) |
| 2. Цикл | Траектории: `inspect → search → submit`, SQL-ошибка → `diagnose → reason` → новый SQL, неизвестный тул, исчерпание капов → fallback; ACL-deny не становится observation (немедленный `degrade`); пустой результат не возвращается в цикл; `AGENT_MODE=pipeline` поведенчески не изменился |
| 3. A/B | React: нет новых `broken` относительно перепиненного baseline; `unanswered_rate ≤ baseline`; ACL-leak = 0; реактивный p95 ≤ согласованный порог (§7-6); метрики цикла в отчёте; канон синхронен; `feat-042` закрыта с evidence |

**Метрики (требование 5.1):** success rate, execution accuracy, join-correctness, path-accuracy; p95 (pipeline и react отдельно); токены/₽ на прогон; rounds/прогон; tool-error rate; cap-hit rate; доля `submit` с первой попытки. Источник — `eval_run`, `agent.react.*`, Prometheus.

**A/B-протокол:** один и тот же git-пин, хеш модели, датасет; 29 кейсов S88 (один вопрос = 3,45 пп); парный diff по кейсам; отдельно fixed/broken; критерий решения — §7-5.

## 6. Риски и подводные камни

1. **Второй контур исполнения.** Любой инструмент, исполняющий SQL, обходит ребро `validate → execute`. Митигация: `run_probe` вне первой редакции; исполнение — только `submit_sql → validate_sql → execute_sql`.
2. **ACL-deny как оракул перебора.** Возврат ACL-отказа в цикл позволил бы модели перебирать таблицы. Митигация: ACL-deny → `degrade` без retry; в observation цикл попадают только SQL-ошибки исполнения.
3. **«Рыбалка» на пустом результате.** Пустой ответ — валидный; возврат в цикл по пустоте — класс ошибок BL-109. Митигация: пусто → `compact_result`.
4. **Prompt injection через observation.** Имена/комментарии/данные источника — данные, не инструкции. Митигация: системный контракт, allowlist тулов, маскирование PII, нет «сырого» SQL-пайпа.
5. **Стоимость и латентность.** Каждый виток переотправляет историю (D-043); бюджет прогона 2 ₽ / 8 вызовов / 90 s. Митигация: `MAX_ROUNDS` из остатка капа, обрезка observation, отдельный латентный критерий react.
6. **Капы на рёбрах.** `while` внутри сервиса невидим гварду. Митигация: только узлы графа с условными рёбрами; накопление капов между входами в цикл.
7. **Аудит и checkpointer.** `react_messages` с observation уходит в Valkey. Митигация: маскирование, TTL сессии, кап числа сообщений/размера observation; `agent.tool.call` с корреляцией `trace_id`.
8. **Наблюдаемость цикла.** Eval-метрик недостаточно для эксплуатации. Митигация: Prometheus `agent_react_rounds_total`, `agent_tool_calls_total{name,status}`, `agent_react_exit_total{reason}`, `agent_react_fallback_total`.
9. **Недетерминизм и аудируемость.** Путь объясняет журнал, а не топология. Митигация: персист журнала, типизированный `submit_sql`, детерминированный хвост, A/B и fallback.
10. **Дублирование валидации.** Инструменты не должны копировать правила валидатора. Митигация: один источник, тест «одна семантика», property-тест обхода.
11. **Две плоскости.** `inspect_schema`/`search_knowledge` — control (снимок), исполнение — business. Митигация: SOP-таблица, типизированные ошибки, stale-флаг в observation.
12. **Baseline-дрейф.** A/B без BL-109 бессмыслен. Митигация: волна 0 строго первой, перепин до react.
13. **Вариативность шлюза.** Не все OpenAI-совместимые шлюзы одинаково отдают tool_calls. Митигация: адаптер нормализует; моки + ручной L3; деградация в pipeline.
14. **Расползание флага.** `AGENT_MODE` не должен стать вторым продуктом. Митигация: sunset-правило §7-5.

## 7. Решения, нужные от владельца

| # | Вопрос | Варианты | Рекомендация |
|---|---|---|---|
| 1 | `run_probe` (исполнение SQL из цикла) | (а) не включать в первую редакцию; (б) включить отдельным рулингом после A/B | **(а)** — угрозы 1–3 и 10 снимаются; требования 1.3/2.2/3.3 закрываются тремя тулами |
| 2 | Точка врезки и происхождение `JoinPlan` | (а) после `build_skeleton` (план фиксирован); (б) `submit_sql` декларирует таблицы, код строит план планировщиком | **(а)** — меньше изменений, модель не придумывает связи |
| 3 | Капы прогона | (а) оставить 8 вызовов / 90 s / 2 ₽, `MAX_ROUNDS` — из остатка; (б) пересмотреть ADR-007-капы под цикл | **(а)** на первой редакции; (б) — только по цифрам A/B |
| 4 | Область `AGENT_MODE` | (а) env-флаг, включается только оператором; (б) per-request | **(а)** — иначе клиент включает нестабильный профиль |
| 5 | Дефолт и sunset после A/B | (а) react по умолчанию; (б) pipeline по умолчанию, react — флаг; (в) react только для exploratory; (г) проигрыш → удаление одним коммитом (прецедент D-041) | **(б) + (г)**; (в) — если exploratory-классификация делается кодом |
| 6 | Латентный критерий react | абсолютный p95 (например ≤ 75 s) или относительно baseline (+N %) | относительно baseline, чтобы не закреплять текущие 49,4 s как норму |
| 7 | Классификатор задачи | (а) вне критического пути; (б) отдельная фича после цикла | **(а)** — требование 1.4 уже закрыто ролями узлов + M1 |
| 8 | Замена D-041(б)/D-033 п.5 | явно заменить в ADR-014, обосновать триггером ADR-002:122; честно назвать драйвер — требование capstone + exploratory-ценность, а не выдуманный инцидент | **да** — иначе план опирается на отвергнутое решение |
| 9 | Ветка | (а) от `feature/db-separate`; (б) после реинтеграции → `milestone/mvp` | **(б)**, если реинтеграция — одна команда; иначе (а) |
| 10 | Приоритет | BL-109+цикл раньше волны A post-DB | **да**, волна A после S95 |

**Принято владельцем 2026-12-10 — все рекомендации §7 (1–10):** (1) `run_probe` не включается в первую редакцию; (2) врезка после `build_skeleton`; (3) капы 8 вызовов / 90 s / 2 ₽, `MAX_ROUNDS` — из остатка; (4) `AGENT_MODE` — env для оператора; (5) pipeline остаётся дефолтом, при проигрыше A/B react удаляется одним коммитом; (6) латентный критерий — относительно baseline; (7) классификатор — вне критического пути; (8) ADR-014 заменяет D-041(б)/D-033 п.5; (9) ветка — после реинтеграции, если это одна команда, иначе от `feature/db-separate`; (10) BL-109 + цикл раньше волны A post-DB.

## 8. Ссылки

- [ADR-002](../adr/ADR-002-fsm-on-code.md) — FSM на коде, вариант A отвергнут, revisit-триггер §5:122-123
- [ADR-007](../adr/ADR-007-model-cascade.md) — роли/капы, статическая матрица (принятый риск)
- [BL-109](../../solution/backlog/BL-109-planner-anchor-drift.md)
- [План после разделения БД](v6-post-db-roadmap.md)
- [ARCHITECTURE.md](../ARCHITECTURE.md):72-74 — единый рубеж валидатора и капы
- [AGENTS.md](../../AGENTS.md) — констрейнты, ветки, ритуалы, «из тестов — только моки»
- `src/text_to_sql_agent/application/ports/llm_provider.py` — `tools=`/`ToolCall` уже в контракте
- `.harness/eval/baseline/{report,manifest}.json` — пин S88 и числовые критерии

## 9. Приложения

### 9.1. Целевой граф (react-профиль)

```
START → resolve_access → clarify? → plan_joins → build_skeleton
                                                      │
                                              ┌───────▼───────┐
                                              │ reason ⇄ act  │
                                              └───────┬───────┘
                                                      │ submit_sql
                                                      ▼
                                       validate_sql → check_cost → execute_sql
                                            │                         │
                          hallucination ────┘                   SQL-ошибка
                                │                                   │
                                ▼                                   ▼
                          diagnose_error ◄─────────────────────────┘
                                │
                    SQL-ошибка ─┴─► reason (observation)
                    ACL deny   ───► degrade (без retry)
                    исчерпание ───► degrade
execute_sql → compact_result → interpret_result → END
```

### 9.2. Инструменты и SOP

| Тул | Плоскость | Что делает | Предохранитель | Когда вызывать |
|---|---|---|---|---|
| `search_knowledge(query, kinds)` | control | гибридный поиск (vector + graph/RRF) | ACL-фильтр `referenced_tables`, top-k | неясен термин/метрика/правило |
| `inspect_schema(table?)` | control (снимок) | колонки, типы, PK/UNIQUE, freshness | скоуп прав; `revision/stale` в ответе | неизвестна структура или подозрение на дрейф |
| `submit_sql(sql, explanation, assumptions)` | — | терминальный выход цикла | pydantic-схема; далее `validate_sql` | SQL готов; или честный отказ |

`run_probe` — **вне первой редакции** (§7-1). Если понадобится: отдельный рулинг, AST-валидатор внутри, `agent_ro`, LIMIT, timeout, полный аудит SQL.

### 9.3. Контракт state (дополнение к `AgentState`)

`react_messages: list[dict]`, `react_rounds: int`, `pending_tool_calls: list[dict]`, `submitted: bool`, `react_exit_reason: str | None`. Капы: `MAX_ROUNDS` (остаток LLM-капа), `REACT_OBSERVATION_MAX_CHARS`, `REACT_MESSAGES_MAX`; накопление между входами.

### 9.4. События трейса и метрики

Трейс: `agent.react.start`, `agent.react.round`, `agent.tool.call` (name, duration, ok/error, args с маскированием), `agent.tool.observation` (size), `agent.react.exit` (`submitted|max_rounds|budget|deadline|invalid_turn`), `agent.react.fallback`.

Prometheus: `agent_react_rounds_total`, `agent_tool_calls_total{name,status}`, `agent_react_exit_total{reason}`, `agent_react_fallback_total`.

### 9.5. Трассировка требований итогового проекта

| Требование | Где закрывается |
|---|---|
| 1.1 кейс | уже: Text-to-SQL аналитик |
| 1.2 сценарий | уже: sequence-query + этот план (R→A→O путь) |
| 1.3 R→A→O | волна 2: `reason ⇄ act` |
| 1.4 выбор моделей ≥2 типов | уже: роли `cheap/mid/strong` + M1-эскалация; классификатор — опционально (§7-7) |
| 1.5 схема | S95: C4 L3 / state-agent / sequence |
| 2.1 инструмент | волна 1: `search_knowledge`, `inspect_schema` (SQL-чтение каталога), `submit_sql` |
| 2.2 function calling | волна 1–2: `ToolCall` + цикл |
| 2.3 SOP | S92: `docs/tools.md` |
| 2.4 ошибки вызова | волна 1: типизированные ошибки → observation |
| 3.1 векторная память | уже: pgvector |
| 3.2 RAG | уже: retrieval |
| 3.3 retrieval управляет агент | волна 1–2: `search_knowledge` как инструмент |
| 3.4 гибрид (опц.) | уже: Neo4j + vector |
| 4.1 3–5 шагов | уже: 10+ узлов + цикл |
| 4.2 ветвление/проверка | уже + `validate_sql` |
| 4.3 SDK/LangGraph | уже |
| 4.4 мультиагент (опц.) | вне скоупа |
| 5.1 метрики | S95: success/time/cost/rounds |
| 5.2 трассировка | S92–S95: события цикла + Prometheus |
| 5.3 retry/лимит/breaker | уже + капы цикла |
| 5.4 проверка вывода | уже: AST-валидатор |
