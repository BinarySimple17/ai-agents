# План-сессий: Text-to-SQL аналитик данных (вехи V1–V6 = ДЗ-02…06)

> Каждая сессия — самодостаточный модуль для автономного агента-исполнителя.
> Формат: шапка (Этап | Владелец | Зависимости | Оценка | Статус) → ⚠️ Прочитай → Правила исполнителя →
> Предусловия → Задачи (с ✅ Самопроверками) → Критерии приёмки → Ловушки → Отчёт.
> **Источник истины при конфликтах — S00** (`sessions/S00_session.md`), затем `docs/adr/`, затем сессии, затем `docs/`.
> Жизненный цикл и правила — `solution/README.md`. Оценка — исторический номинал в часах.
> Базис планирования (решение владельца 2026-11-26): **1 ч оценки ≈ 10% недельного лимита
> токенов** — ставка для чистой сессии (без ревью-волн, переделок, незакрытых хвостов);
> осложнения — риск-множитель поверх ставки. Калибровка S31: номинал 1.5 ч → фактически
> 2.5+ ч и ~30% недельной квоты (×2 к базовой), хвост → BL-046.

## Текущее состояние

> Обновляется при закрытии сессии (clock-out — `AGENTS.md`); проверка — `make check`.
> В разделе — ТОЛЬКО статус последней закрытой сессии; подробности исполнения —
> в файле самой сессии (закрытые переносятся `make archive` в sessions/archive/).

- Последняя ✅: S11032 — 2026-12-25: harness-сессия закрыта (см. отчёт в sessions/archive/S11032_session.md)

## Владельцы треков

| Трек | Владелец | Зона |
|---|---|---|
| весь проект | ИИ-агент (куратор — пользователь) | код `src/`, тесты, инфра, доки |

## Карта владения файлами (параллельная работа без конфликтов)

| Путь | Владелец |
|---|---|
| `src/**` (пакет, apps, миграции, тесты) | сессия-исполнитель текущей фичи |
| `docker-compose.yml`, `infra/**`, `alembic.ini`, `Makefile`, `.env.example` | S02 (инфра) и далее — только через согласование с куратором |
| `solution/**`, `docs/**`, `feature_list.json`, `progress.md`, `DECISIONS.md` | правки через End of Session / согласование с куратором |
| `scripts/**`, `AGENTS.md`, `init.sh` | harness — через согласование с куратором |
| `.docs/**`, `.drafts/**` | **READ ONLY** — исторические документы, не изменяются (D-011); изменения требований — docs/prd.md + ADR |

## Структура сессий

| # | Файл | Этап | Владелец | Зависимости | Фичи | Оценка | Приоритет | Статус |
|---|---|---|---|---|---|---|---|---|
| S00 | [sessions/S00_session.md](sessions/S00_session.md) | Канон: стек, порты, контракты стыка, запреты, процесс | общий | — | — | 0.5 | P0 | ✅ 2026-11-15 |
| TPL | [sessions/TEMPLATE_session.md](sessions/TEMPLATE_session.md) | Шаблон сессии (образец оформления) | — | — | — | — | — | Справочник |
| S01 | — (файл не создавался: закрыта harness-сессией) | Скелет проекта + harness-проверки | агент | S00 | feat-001 — закрывает | 1 | P0 | ✅ 2026-11-15 (закрыта harness-сессией: feat-001 → passing) |
| S02 | [sessions/archive/S02_session.md](sessions/archive/S02_session.md) | Инфра: compose (postgres+pgvector, neo4j, valkey), миграции Alembic (схема v1.5 + демо-данные + роли) | агент | S01 | feat-002 — закрывает | 1.5 | P0 | ✅ 2026-11-18 (feat-002 passing; тесты 13; ARCH-GATE + REVIEW-GATE пройдены, FIX-007) |
| S03 | sessions/archive/S03_session.md | Конфиг + LLM-клиент шлюза (роли, backoff, breaker, бюджет) | агент | S01 | feat-003 — закрывает | 1 | P0 | ✅ 2026-11-18 (feat-003 passing; 32 unit на моках; ARCH-GATE violations→rulings: jitter/timeout≠breaker; REVIEW-GATE 1C+5I+6M → fix-волна → re-review «С оговорками») |
| S04 | [sessions/archive/S04_session.md](sessions/archive/S04_session.md) | State machine LangGraph: каркас графа, CLI e2e на заглушках | агент | S01, S03 | feat-004 — закрывает | 1.5 | P0 | ✅ 2026-11-21 (feat-004 passing; ARCH-GATE needs-decision → rulings R1–R6 ДО кода; REVIEW-GATE «With fixes» 0C/3I/9M → fix-волна c43591c с stash-регрессиями → re-review «Yes» → доводка миноров fa59d3d; 417 passed; layer-3 CLI --fsm done, --plain живой; FIX-008 state-agent v1.5) |
| S05 | [sessions/archive/S05_session.md](sessions/archive/S05_session.md) | resolve_access: права из таблиц настроек (+порт AuthProvider/DevTokenAuth) | агент | S02, S04 | feat-005 — закрывает | 1 | P0 | ✅ 2026-11-22 (feat-005 passing; ARCH-GATE violations → rulings R1–R6 ДО кода; сессия в 2 дня — лимит API-ключа оборвал ревью 2026-11-21, континуация по решению владельца; REVIEW-GATE «With fixes» 0C/3I/9M → fix-волна 61204a8 [регрессы I1/I2 кусают до-фикс] → re-review «Yes» 0C/0I → доводка миноров 52905a4; identity — DevTokenAuth/SecretStr, verify ДО graph.invoke; права — PermissionStore/agent_planner, кэш по ОБЕИМ версиям settings_version, revoke-тест; rejected fail-closed без единого LLM-вызова; 406 unit + 12 integration; layer-3 CLI --fsm --token) |
| S06 | [sessions/archive/S06_session.md](sessions/archive/S06_session.md) | Векторная память pgvector + фильтр прав (dense-only, фильтр прав по всем таблицам документа; retrieval-контур ДЗ-03) | агент | S02 | feat-006 — закрывает | 1.5 | P0 | ✅ 2026-11-20 (feat-006 passing; ARCH-GATE rulings W1 planner-DSN/W2 --user; REVIEW-GATE «Принято» после 2 fix-волн — C1 referenced_tables/0007; 197 passed) |
| S07 | [sessions/archive/S07_session.md](sessions/archive/S07_session.md) | Граф связей Neo4j: снапшот реестра (active-рёбра, graph_version), k взвешенных путей + ранжирование топ-5, синк + reconciliation (ADR-006 §4.3) | агент | S02 | feat-007 — закрывает | 1.5 | P0 | ✅ 2026-11-21 (feat-007 passing; ARCH-GATE violations→rulings R1–R3; REVIEW-GATE 2 fix-волны d4b7084/99d57d4; 283 passed; BL-003 п.3 закрыт, BL-011 открыт) |
| S08 | [sessions/archive/S08_session.md](sessions/archive/S08_session.md) | clarify: классификация однозначности, фиксация допущений; уточнение — interrupt() + checkpointer (Valkey, TTL 10 мин) | агент | S04, S03 | feat-008 — закрывает | 1 | P0 | ✅ 2026-11-22 (feat-008 passing; ARCH-GATE needs-decision → rulings R1–R7 ДО кода [ложная посылка ребра plan_joins→clarify — FIX-009, диаграмма v1.6]; REVIEW-GATE «With fixes» 0C/3I/8M → fix-волна fdc65e0 [I1 thread_id, I2 CheckpointStoreError-граница, I3 R6-регрессы bite-проверены] → re-review «Yes» 0C/0I/4M → доводка be01f32; interrupt-механика: само-ребро clarify, ValkeyCheckpointer [custom saver, TTL 10 мин], resume тот же прогон без повторного LLM, TTL-истёк → clarification синтез раннера; 465 unit + 18 integration; layer-3 live: уточняющий вопрос → stdin → тот же прогон done) |
| S09 | sessions/archive/S09_session.md | plan_joins: JoinPlan ≤ 4 таблиц по edge_id активных рёбер; валидация плана + ретраи M1 (D-016: попытка 2 — та же модель + текст ошибки, попытка 3 — уровень вверх) | агент | S06, S07 | feat-009 — закрывает | 1.5 | P0 | ✅ 2026-11-21 (feat-009 passing; ARCH-GATE rulings Q1/Q7; REVIEW-GATE 2 fix-волны 7bb4285/62f4c3e; 329 passed; D-030, BL-003 п.2 закрыт) |
| S10 | sessions/archive/S10_session.md | generate_sql: наполнение скелета (build_skeleton — код, skeleton_hash) по JoinPlan; ретраи M1: попытка 2 — та же модель + текст ошибки, попытка 3 — эскалация на флагман | агент | S09, S04 | feat-010 — закрывает | 1 | P0 | ✅ |
| S11 | [sessions/archive/S11_session.md](sessions/archive/S11_session.md) | validate_sql: sqlglot AST + ACL + джойны по графу | агент | S05, S07, S10 | feat-011 — закрывает | 1.5 | P0 | ✅ 2026-11-22 |
| S12 | sessions/S12_session.md | check_cost: EXPLAIN-порог T2 → async / matview / approximate / отказ с рекомендацией (не декомпозиция, ADR-004 v1.2) | агент | S11, S02 | feat-012 — закрывает | 0.5 | P1 | ⬜ |
| S13 | sessions/archive/S13_session.md | SQLExecutor: тул run_sql (ДЗ-02) + узел execute_sql — agent_ro, LIMIT 1000, timeout 30s | агент | S02 | feat-013 — закрывает | 1 | P0 | ✅ 2026-11-18 |
| S14 | [sessions/archive/S14_session.md](sessions/archive/S14_session.md) | diagnose_error + ретраи M1 (≤ 3 на узел; попытка 2 — та же модель + ошибка, попытка 3 — эскалация после проверки бюджета с резервом 0,6 ₽) + подключение узла execute_sql (feat-013) в FSM + probe COUNT | агент | S13, S04 | feat-014 — закрывает | 1 | P0 | ✅ 2026-11-22 |
| S15 | [sessions/archive/S15_session.md](sessions/archive/S15_session.md) | interpret_result + degrade + incomplete-флаг + BudgetGuard (порт; compact_result — код) | агент | S05, S14 | feat-015 — закрывает | 1 | P0 | ✅ 2026-11-22 |
| S16 | sessions/S16_session.md | Кэш вопросов Valkey (точное совпадение): допущения-сверка, ключ с правами | агент | S05, S10 | feat-016 — закрывает | 1 | P1 | ⬜ |
| S17 | sessions/S17_session.md | plan_query: декомпозиция T1 (основной путь; на стенде — заглушка), T2 → async/matview/approximate; key-set без LIMIT, кап кардинальности 50 000, флаг approximate (выпускная) | агент | S11, S12 | feat-017 — закрывает | 2 | P2 | ⬜ |
| S18 | [sessions/archive/S18_session.md](sessions/archive/S18_session.md) | Observability Plane live: Jaeger + Prometheus + Grafana, дашборды (ADR-010); файл оформлен в S48 (батч ДЗ-06), окно 09–12.12.2026 | агент | S15, S49, S50, S51 | feat-018 — закрывает | 1.5 | P0 | ✅ 2026-12-02 |
| S19 | sessions/archive/S19_session.md | Стриминг объяснения в CLI/Streamlit | агент | S03, S06 | feat-019 — закрывает | 0.5 | P0 | ✅ |
| S20 | sessions/archive/S20_session.md | Синхронизация архпакета docs/ с ревью-03 + addition (Python-стек): ADR-004/005/006/007 v+1, prd, диаграммы, model-card, RISKS, S00, провода feature_list (BL-002, FIX-006, D-015…017) | агент | S00, S01 | — (док-сессия, states фич не меняются) | 1.5 | P1 | ✅ 2026-11-18 (BL-002 закрыт, пакет v1.8) |
| S21 | [sessions/archive/S21_session.md](sessions/archive/S21_session.md) | Консольная наблюдаемость CLI: этапы агента (модель/тул/результат ≤5 строк/ретраи/деградация) через порт Tracer — ConsoleTracer + TeeTracer + agent.* (BL-004) | агент | S03, S13 | — (сессия без фичи, states не меняются) | 0.5 | P1 | ✅ 2026-11-19 (BL-004 закрыт, D-022; REVIEW-GATE «Принято» 200ed11..7385012; 145 passed) |
| S22 | [sessions/archive/S22_session.md](sessions/archive/S22_session.md) | Харнесс: неизбежные гейты сессии — start-фаза guard-subagents.sh в init.sh/make session-start (консистентность файла сессии + автодобавление чекбоксов + красный make check без ARCH-GATE), self-test гварда (D-023) | агент | S00 | — (harness-сессия, states не меняются) | 0.5 | P1 | ✅ 2026-11-19 (D-023; self-test 53 assert-а; REVIEW-GATE «Принято» после fix-волны 2I+minors; BL-006) |
| S23 | [sessions/archive/S23_session.md](sessions/archive/S23_session.md) | Харнесс: старт-гейт кусает только стартуемую сессию — маркер старта в файле (шапка «◐ в работе» + чекбокс в Предусловиях), запланированные «[ ] не начата» скипаются; «не начата» у ◐ = FAIL; end-фаза согласована (D-027) | агент | S00, S22 | — (harness-сессия, states не меняются) | 0.5 | P1 | ✅ 2026-11-20 (D-027; self-test 85 assert-ов; REVIEW-GATE «С оговорками» c27f01d..9c86680 после fix-волны 1C/3I; BL-008) |
| S24 | [sessions/archive/S24_session.md](sessions/archive/S24_session.md) | Сопроводительная: исправления по результатам ручного тестирования ДЗ-02/03 (цикл: находка куратора → воспроизведение → квалификация → фикс с регрессионным тестом; закрывается по исчерпании списка находок) | агент (находки — куратор) | S02, S03, S13, S06, S19, S21, S23 | — (сессия без фичи, states не меняются) | 1 | P0 | ✅ 2026-11-21 (#1а top_k 5→8, #1б антигаллюцинации, #2 коды справочников — 237 passed; REVIEW-GATE «With fixes» 0C/2I/7m закрыты; директива feat-020 → S25) |
| S25 | [sessions/archive/S25_session.md](sessions/archive/S25_session.md) | feat-020 — объединённый контур ДЗ-03: retrieval + тул run_sql + стриминг (вариант B — стрим-тул-луп с контекстом, тул-луп ДЗ-2 за флагом --plain; директива владельца из S24; canon-check 2026-11-21) | агент | S02, S03, S06, S13, S19, S21, S23, S24 | feat-020 — закрывает | 1.5 | P0 | ✅ 2026-11-21 (259 passed; два ревью «With fixes» закрыты; layer-3: LLM_REASONING_EFFORT + guardrail, ConsoleTracer-фикс; артефакты hw-03 пересняты) |
| S26 | [sessions/archive/S26_session.md](sessions/archive/S26_session.md) | Гибридная память: dense+FTS (взвешенный RRF α_dense=0.9), шумовой корпус-дистрактор, нормализация U+0301, hit@5-бенч + гигиена индексации (BL-007 + BL-009; канон D-026; реранкер — условно) | агент | S06 | feat-021 — закрывает | 1.5 | P0 | ✅ 2026-11-21 (feat-021 passing; ARCH-GATE rulings N1–N4+blocker; REVIEW-GATE 2 fix-волны — C1 downgrade с регрессом; hit@5 14/14 = 14/14; 370 passed; BL-007/009 закрыты, BL-012 открыт) |
| S27 | [sessions/archive/S27_session.md](sessions/archive/S27_session.md) | Интеграционная сборка вехи V4: сквозной живой прогон FSM (trace вопрос → допущения → план → SQL → валидация → ответ), сцены clarify-interrupt / retry-самокоррекции / deny «премии», артефакт hw-05/README.md (hw-plan §5) | агент | S04, S05, S08, S10, S11, S14, S15 | — (сессия без фичи, states не меняются) | 1 | P0 | ✅ 2026-11-23 |
| S28 | [sessions/archive/S28_session.md](sessions/archive/S28_session.md) | harness: контекстная гигиена — скрипты ритуалов | агент | S22, S23 | — (сессия без фичи, states не меняются) | 0.5 | P1 | ✅ 2026-11-22 (make new-session/close-session, self-test 20 assert-ов; REVIEW-GATE: 2 fix-волны → re-review-3 «Ready to merge: Yes»; BL-017) |
| S29 | [sessions/archive/S29_session.md](sessions/archive/S29_session.md) | harness: триаж аудита 2026-11-23 — журналы и фиксация решений (окно 24–27.11.2026) | агент | S27, S28 | — (сессия без фичи, states не меняются) | 1 | P0 | ✅ 2026-11-25 |
| S30 | [sessions/archive/S30_session.md](sessions/archive/S30_session.md) | harness: механические защиты — import-linter, CI (защита веток снята — D-034) (окно 25–30.11.2026) | агент | S29 | — (сессия без фичи, states не меняются) | 1 | P1 | ✅ 2026-11-25 |
| S31 | [sessions/archive/S31_session.md](sessions/archive/S31_session.md) | Единый рубеж исполнения: валидатор и права в тул-контуре (A1/E1 — вариант A, D-033; окно 25.11–04.12.2026) | агент | S30 | — (сессия без фичи, states не меняются) | 1.5 | P0 | ✅ 2026-11-25 |
| S32 | [sessions/archive/S32_session.md](sessions/archive/S32_session.md) | fan-out guard: валидатор не пускает двойной счёт (feat-023; окно 01–07.12.2026) | агент | S31 | feat-023 — закрывает | 1 | P0 | ✅ 2026-11-27 |
| S33 | [sessions/archive/S33_session.md](sessions/archive/S33_session.md) | Самокоррекция без пустых ретраев: классы, подсказки, кап, stdout (окно 07–14.12.2026) | агент | S32 | — (сессия без фичи, states не меняются) | 1.5 | P1 | ✅ 2026-11-28 |
| S34 | [sessions/archive/S34_session.md](sessions/archive/S34_session.md) | Перепланирование после ошибки: ребро diagnose_error → plan_joins (окно 10–17.12.2026) | агент | S33 | — (сессия без фичи, states не меняются) | 1 | P1 | ✅ 2026-11-28 |
| S35 | [sessions/archive/S35_session.md](sessions/archive/S35_session.md) | Рубеж 5 в БД: RLS по списку таблиц и автосинк графа (окно 14–20.12.2026) | агент | S31 | — (сессия без фичи, states не меняются) | 1 | P1 | ✅ 2026-12-02 |
| S36 | [sessions/archive/S36_session.md](sessions/archive/S36_session.md) | docs/: цель и факт — свёртки, схемы, ADR, PRD, RISKS (окно 17–23.12.2026) | агент | S31, S32, S33, S34, S35 | — (сессия без фичи, states не меняются) | 1.5 | P1 | ✅ 2026-12-02 |
| S37 | [sessions/S37_session.md](sessions/S37_session.md) | harness: матрица остатка плана и бэкап-ветка канона (после сдачи ДЗ-06 — D-040; окно в V4 аннулировано) | агент | S36, S57 | — (сессия без фичи, states не меняются) | 1 | P1 | ⬜ |
| S38 | [sessions/S38_session.md](sessions/S38_session.md) | harness: дрейф журналов, индексов и ритуалов (после сдачи ДЗ-06 — D-040; окно в V4 аннулировано) | агент | S37 | — (сессия без фичи, states не меняются) | 1 | P2 | ⬜ |
| S39 | [sessions/archive/S39_session.md](sessions/archive/S39_session.md) | Удаление тул-контура BL-048 + волна канона + D-041; BL-050(c); BL-051(a) | агент | S31 | — (сессия без фичи, states не меняются) | 2.5 | P0 | ✅ 2026-11-27 |
| S40 | [sessions/archive/S40_session.md](sessions/archive/S40_session.md) | Гигиена: беклоги и сессии (п.1(б) ветки) | агент | S31, S39 | — (сессия без фичи, states не меняются) | 0.5 | P0 | ✅ 2026-11-27 |
| S41 | [sessions/archive/S41_session.md](sessions/archive/S41_session.md) | Планирование батча пред ДЗ-06 (п.1(в) ветки): sweep беклогов + порядок BL-055/S42 и хвостов V4 + BL-057 синк S00 (FIX-019) | агент | S40 | — (сессия без фичи, states не меняются) | 0.5 | P1 | ✅ 2026-11-27 |
| S42 | [sessions/archive/S42_session.md](sessions/archive/S42_session.md) | BL-055: явный запрет SELECT…INTO в domain-валидаторе FSM (третий пояс; батч п.1(в), окно 28–30.11; старт по команде владельца) | агент | S40 | — (сессия без фичи, states не меняются) | 0.5 | P1 | ✅ 2026-11-27 |
| S43 | [sessions/archive/S43_session.md](sessions/archive/S43_session.md) | harness: гигиена контекста (D-043) — чат на волну, целевые чтения; progress.md ужат до уникальных секций (команда владельца) | агент | S41 | — (сессия без фичи, states не меняются) | 0.5 | P1 | ✅ 2026-11-28 |
| S44 | [sessions/archive/S44_session.md](sessions/archive/S44_session.md) | Research: разделение БД агента и бизнес-БД (control plane / data plane) | агент | S34, S39 | — (сессия без фичи, states не меняются) | 1 | P1 | ✅ 2026-12-01 |
| S45 | [sessions/archive/S45_session.md](sessions/archive/S45_session.md) | Read-only в транзакции исполнителя + живой drift-тест (§10.1 п.1) | агент | S44 | — (сессия без фичи, states не меняются) | S | P0 | ✅ 2026-12-02 |
| S46 | [sessions/archive/S46_session.md](sessions/archive/S46_session.md) | Docs: ADR-013 разделение БД (Принято, отсрочка) + BL-067 + security v2.3 | агент | S44, S45 | — (сессия без фичи, states не меняются) | S | P1 | ✅ 2026-12-02 |
| S47 | [sessions/archive/S47_session.md](sessions/archive/S47_session.md) | 0.4 CatalogRevision: порт ревизии каталога (R5/A') + рамка S35 | агент | S44, S46 | — (сессия без фичи, states не меняются) | S | P1 | ✅ 2026-12-02 |
| S48 | [sessions/archive/S48_session.md](sessions/archive/S48_session.md) | Планирование батча ДЗ-06 (веха V5): файлы S49–S57 + S18, фичи feat-026…032, решения D-045 | агент | S36 | — (сессия без фичи, states не меняются) | 1 | P0 | ✅ 2026-12-02 |
| S49 | [sessions/archive/S49_session.md](sessions/archive/S49_session.md) | Писатель трейса в БД: `query_trace` + `agent_audit` (BL-021; окно 03–05.12.2026) | агент | S36, S48 | feat-026 — закрывает | 1.5 | P0 | ✅ 2026-12-02 |
| S50 | [sessions/archive/S50_session.md](sessions/archive/S50_session.md) | `agent-api` v1: синхронный HTTP-вход (SSE) + ADR-012 (BL-047, этап 1; окно 05–08.12.2026) | агент | S49 | feat-027 — закрывает | 2 | P0 | ✅ 2026-12-02 |
| S51 | [sessions/archive/S51_session.md](sessions/archive/S51_session.md) | Guardrails времени выполнения: длина, санитайзер, rate limit (BL-001; окно 08–09.12.2026) | агент | S50 | feat-028 — закрывает | 0.5 | P1 | ✅ 2026-12-02 |
| S52 | [sessions/archive/S52_session.md](sessions/archive/S52_session.md) | Страница агента: frontend на FastAPI + NiceGUI (BL-047, этап 2; окно 12–15.12.2026) | агент | S50 | feat-029 — закрывает | 1 | P1 | ✅ 2026-12-03 |
| S53 | [sessions/archive/S53_session.md](sessions/archive/S53_session.md) | auth: пользователи, JWT, адаптер проверки (BL-047, этап 3; окно 15–18.12.2026) | агент | S50 | feat-030 — закрывает | 1.5 | P1 | ✅ 2026-12-03 |
| S54 | [sessions/archive/S54_session.md](sessions/archive/S54_session.md) | Envoy: дверь прод-контура (BL-047, этап 4; окно 18–22.12.2026) | агент | S51, S52, S53 | feat-031 — закрывает | 1 | P1 | ✅ 2026-12-03 |
| S55 | [sessions/archive/S55_session.md](sessions/archive/S55_session.md) | Eval-сет ДЗ-06: датасет, раннер, верификатор, отчёт метрик (BL-025; окно 22–26.12.2026) | агент | S49 | feat-032 — закрывает | 2 | P1 | ✅ 2026-12-04 |
| S56 | [sessions/archive/S56_session.md](sessions/archive/S56_session.md) | Канон-волна V5: as-is и целевое после веб-входа и observability (BL-047 вопрос 7; окно 26–27.12.2026) | агент | S18, S54 | — (сессия без фичи, states не меняются) | 0.5 | P1 | ✅ 2026-12-04 |
| S57 | [sessions/archive/S57_session.md](sessions/archive/S57_session.md) | Сборка артефакта ДЗ-06: `hw-06/README.md`, логи выполнения, дашборд (окно 27–28.12.2026; заморозка ≤ 16.01.2027) | агент | S55, S56 | — (сессия без фичи, states не меняются) | 1 | P0 | ✅ 2026-12-04 |
| S58 | [sessions/archive/S58_session.md](sessions/archive/S58_session.md) | Живая консоль прогона: дерево этапов и инспектор данных | агент | S50, S52, S54 | feat-033 — закрывает | 2.5 | P1 | ✅ 2026-12-04 |
| S59 | [sessions/archive/S59_session.md](sessions/archive/S59_session.md) | Визуальный слой консоли по прототипу | агент | S58 | — (сессия без фичи, states не меняются) | 0.5 | P1 | ✅ 2026-12-04 |
| S60 | [sessions/archive/S60_session.md](sessions/archive/S60_session.md) | Покрытие плана сущностями вопроса: планировщик и clarify | агент | S08, S09, S10, S33, S55 | feat-034 — закрывает | 2 | P1 | ✅ 2026-12-04 |
| S61 | [sessions/archive/S61_session.md](sessions/archive/S61_session.md) | Retrieval: сущности вопроса и q19 (BL-085) | агент | S60, S55 | — (сессия без фичи, states не меняются) | 1.5 | P2 | ✅ 2026-12-05 |
| S62 | [sessions/archive/S62_session.md](sessions/archive/S62_session.md) | Генератор SQL: диалект, псевдонимы, честный cause (BL-086) | агент | S60, S14 | — (сессия без фичи, states не меняются) | 1.5 | P2 | ✅ 2026-12-05 |
| S63 | [sessions/archive/S63_session.md](sessions/archive/S63_session.md) | Сопроводительная мини-волна: BL-082/083/080/072/073 | агент | S57, S58, S55, S50, S18 | — (сессия без фичи, states не меняются) | 1.5 | P2 | ✅ 2026-12-05 |
| S64 | [sessions/archive/S64_session.md](sessions/archive/S64_session.md) | Эмбеддинги — локальный LM Studio (bge-m3) и переиндексация | агент | S62 | — (сессия без фичи, states не меняются) | 0.2 | P1 | ✅ 2026-12-05 |
| S65 | [sessions/archive/S65_session.md](sessions/archive/S65_session.md) | Валидатор: полнота GROUP BY (BL-089) | агент | S62, S64 | — (сессия без фичи, states не меняются) | 0.5 | P1 | ✅ 2026-12-05 |
| S66 | [sessions/archive/S66_session.md](sessions/archive/S66_session.md) | Беклог-гигиена: Тир A + скрипты и отказы | агент | S65 | — (сессия без фичи, states не меняются) | 1 | P2 | ✅ 2026-12-05 |
| S67 | [sessions/archive/S67_session.md](sessions/archive/S67_session.md) | Тир B: 4 дешёвых P3 — ритуал и диагностика | агент | S66 | — (сессия без фичи, states не меняются) | 1.5 | P3 | ✅ 2026-12-05 |
| S99039 | [sessions/archive/S99039_session.md](sessions/archive/S99039_session.md) | ДЗ-05 по ревью: терминал уточнений, кап вызовов, ответ в план | агент | S04, S08, S14, S15, S27 | — (сессия без фичи, states не меняются) | 1.5 | P0 | ✅ 2026-12-14 |
| S99040 | [sessions/archive/S99040_session.md](sessions/archive/S99040_session.md) | BL-093: лимит LLM-вызовов во всех узлах | агент | S99039 | — (сессия без фичи, states не меняются) | 1.0 | P2 | ✅ 2026-12-14 |
| S99041 | [sessions/archive/S99041_session.md](sessions/archive/S99041_session.md) | Эксперимент: DDL-контекст в clarify и plan_joins | агент | S99040 | — (сессия без фичи, states не меняются) | 0.5 | P2 | ✅ 2026-12-15 |
| S99042 | [sessions/archive/S99042_session.md](sessions/archive/S99042_session.md) | EntityResolver: сущности вопроса из agent_data_sources | агент | S99040, S99041 | — (сессия без фичи, states не меняются) | 1.5 | P2 | ✅ 2026-12-15 |
| S99043 | [sessions/archive/S99043_session.md](sessions/archive/S99043_session.md) | BL-094: стабильность q8 — кандидаты плана и clarify | агент | S99042 | — (сессия без фичи, states не меняются) | 1.0 | P2 | ✅ 2026-12-15 |
| S99044 | [sessions/archive/S99044_session.md](sessions/archive/S99044_session.md) | Пересъём артефактов HW-05 | агент | S99043 | — (сессия без фичи, states не меняются) | 0.5 | P2 | ✅ 2026-12-15 |
| S99045 | [sessions/archive/S99045_session.md](sessions/archive/S99045_session.md) | Снять дубли V5 после мержа HW-05: S61, coverage S60, промпт S62 | агент | S99044 | — (сессия без фичи, states не меняются) | 1.5 | P2 | ✅ 2026-12-16 |
| S99046 | [sessions/archive/S99046_session.md](sessions/archive/S99046_session.md) | BL-049: ориентация LEFT и nullable-инвариант плана джойнов | агент | S99045 | — (сессия без фичи, states не меняются) | 1.0 | P2 | ✅ 2026-12-16 |
| S11001 | [sessions/archive/S11001_session.md](sessions/archive/S11001_session.md) | Split-инфраструктура и DSN | агент | — (старт от `milestone/target-arch`) | — (сессия без фичи, states не меняются) | 1.0 | P0 | ✅ 2026-12-18 |
| S11002 | [sessions/archive/S11002_session.md](sessions/archive/S11002_session.md) | Две истории Alembic, роли и рубежи | агент | S11001 | — (сессия без фичи, states не меняются) | 1.5 | P0 | ✅ 2026-12-18 |
| S11003 | [sessions/archive/S11003_session.md](sessions/archive/S11003_session.md) | Ингест схемы и контроль актуальности | агент | S11002 | — (сессия без фичи, states не меняются) | 1.5 | P0 | ✅ 2026-12-18 |
| S11014 | [sessions/archive/S11014_session.md](sessions/archive/S11014_session.md) | BL-101/102: комментарии DDL и цепочка ingest | агент | S11003 | — (сессия без фичи, states не меняются) | 1.0 | P2 | ✅ 2026-12-18 |
| S11004 | [sessions/archive/S11004_session.md](sessions/archive/S11004_session.md) | Контракт solve, Tool Gateway, бюджеты | агент | S11003, S11014 | feat-101 — продолжает | 1.5 | P0 | ✅ 2026-12-18 |
| S11005 | [sessions/archive/S11005_session.md](sessions/archive/S11005_session.md) | FSM solve и базовые инструменты | агент | S11004 | feat-101 — продолжает | 2.5 | P0 | ✅ 2026-12-18 |
| S11006 | [sessions/archive/S11006_session.md](sessions/archive/S11006_session.md) | Сквозной прогон и терминальность | агент | S11005 | feat-101 — закрывает | 1.5 | P0 | ✅ 2026-12-18 |
| S11007 | [sessions/archive/S11007_session.md](sessions/archive/S11007_session.md) | Инструменты контекста и плана | агент | S11006 | feat-102 — продолжает | 2.0 | P0 | ✅ 2026-12-19 |
| S11008 | [sessions/archive/S11008_session.md](sessions/archive/S11008_session.md) | SQL-контур: validate, check_cost, execute, ремонт | агент | S11007 | feat-102 — продолжает | 2.0 | P0 | ✅ 2026-12-19 |
| S11009 | [sessions/archive/S11009_session.md](sessions/archive/S11009_session.md) | ask_clarification и resume | агент | S11008 | feat-102 — продолжает | 1.5 | P0 | ✅ 2026-12-19 |
| S11010 | [sessions/archive/S11010_session.md](sessions/archive/S11010_session.md) | finish, interpret, терминалы | агент | S11009 | feat-102 — закрывает | 1.5 | P0 | ✅ 2026-12-19 |
| S11015 | [sessions/archive/S11015_session.md](sessions/archive/S11015_session.md) | BL-107/108: классы SQL-ошибок и тестовая гигиена | агент | S11010 | — (сессия без фичи, states не меняются) | 0.5 | P3 | ✅ 2026-12-19 |
| S11011 | [sessions/archive/S11011_session.md](sessions/archive/S11011_session.md) | Eval-адаптер и baseline target | агент | S11010 | feat-103 — продолжает | 1.5 | P0 | ✅ 2026-12-19 |
| S11012 | [sessions/archive/S11012_session.md](sessions/archive/S11012_session.md) | A/B target vs frozen V5/MVP и доводка | агент | S11011 | feat-103 — продолжает | 2.0 | P0 | ✅ 2026-12-19 |
| S11013 | [sessions/archive/S11013_session.md](sessions/archive/S11013_session.md) | Cleanup, канон, наблюдаемость, review | агент | S11012 | feat-103 — закрывает | 1.5 | P0 | ✅ 2026-12-19 |
| S11016 | [sessions/archive/S11016_session.md](sessions/archive/S11016_session.md) | Качество ReAct: разбор провалов и приёмка eval | агент | S11013 | feat-104 — закрывает | 2.0 | P1 | ✅ 2026-12-20 |
| S11017 | [sessions/archive/S11017_session.md](sessions/archive/S11017_session.md) | Миноры беклога: BL-109/110/112/114 | агент | S11016 | — (сессия без фичи, states не меняются) | 1.0 | P3 | ✅ 2026-12-20 |
| S11018 | [sessions/archive/S11018_session.md](sessions/archive/S11018_session.md) | BL-111: синхронизация hw-* и AGENTS.md | агент | S11016 | — (сессия без фичи, states не меняются) | 2.0 | P2 | ✅ 2026-12-20 |
| S11019 | [sessions/archive/S11019_session.md](sessions/archive/S11019_session.md) | BL-113: mandatory predicates и LEFT anti-join | агент | S11016 | — (сессия без фичи, states не меняются) | 1.5 | P3 | ✅ 2026-12-20 |
| S11020 | [sessions/archive/S11020_session.md](sessions/archive/S11020_session.md) | Cheap-качество: mini-eval и live ok | агент | S11019 | — (сессия без фичи, states не меняются) | 1.5 | P1 | ✅ 2026-12-21 |
| S11021 | [sessions/archive/S11021_session.md](sessions/archive/S11021_session.md) | HW-06 demo: ожидания сценариев после S11016 | агент | S11020 | — (сессия без фичи, states не меняются) | 0.5 | P2 | ✅ 2026-12-21 |
| S11022 | [sessions/archive/S11022_session.md](sessions/archive/S11022_session.md) | Остаточное качество eval: q02/q24/q19 и p95 | агент | S11021 | — (сессия без фичи, states не меняются) | 1.5 | P1 | ✅ 2026-12-21 |
| S11023 | [sessions/archive/S11023_session.md](sessions/archive/S11023_session.md) | Канон, решения владельца и release-готовность | агент | S11022 | — (сессия без фичи, states не меняются) | 1.0 | P1 | ✅ 2026-12-22 |
| S11024 | [sessions/archive/S11024_session.md](sessions/archive/S11024_session.md) | BL-115: StepEvent.tables/join_edges по решению | агент | S11023 | — (сессия без фичи, states не меняются) | 0.5 | P3 | ✅ 2026-12-22 |
| S11025 | [sessions/archive/S11025_session.md](sessions/archive/S11025_session.md) | Админ-контур: фундамент, ADR-015, миграция и доступ | агент | S11024 | feat-105 — продолжает | 1.5 | P1 | ✅ 2026-12-24 |
| S11026 | [sessions/archive/S11026_session.md](sessions/archive/S11026_session.md) | Админ-контур: пользователи через auth и привязка ролей | агент | S11025 | feat-105 — продолжает | 1.5 | P1 | ✅ 2026-12-24 |
| S11027 | [sessions/archive/S11027_session.md](sessions/archive/S11027_session.md) | Админ-контур: роли и матрица прав | агент | S11026 | feat-105 — продолжает | 1.0 | P1 | ✅ 2026-12-24 |
| S11028 | [sessions/archive/S11028_session.md](sessions/archive/S11028_session.md) | Админ-контур: каталог, схема и refresh-задача | агент | S11027 | feat-105 — продолжает | 1.5 | P1 | ✅ 2026-12-24 |
| S11029 | [sessions/archive/S11029_session.md](sessions/archive/S11029_session.md) | Админ-контур: реестр связей — API и жизненный цикл | агент | S11028 | feat-105 — продолжает | 1.5 | P1 | ✅ 2026-12-25 |
| S11030 | [sessions/archive/S11030_session.md](sessions/archive/S11030_session.md) | Админ-контур: экран бизнес-связей и очередь заявок | агент | S11029 | feat-105 — продолжает | 1.0 | P1 | ✅ 2026-12-25 |
| S11031 | [sessions/archive/S11031_session.md](sessions/archive/S11031_session.md) | Админ-контур: E2E, канон, ревью и закрытие feat-105 | агент | S11030 | feat-105 — закрывает | 1.0 | P1 | ✅ 2026-12-25 |
| S11032 | [sessions/archive/S11032_session.md](sessions/archive/S11032_session.md) | Админ-контур: закрытие backlog BL-117…BL-125 | агент | S11031 | — (сессия без фичи, states не меняются) | 0.5 | P3 | ✅ 2026-12-25 |
| S11033 | [sessions/S11033_session.md](sessions/S11033_session.md) | Админка: редизайн UI/UX | агент | S11032 | — (сессия без фичи, states не меняются) | 1.0 | P2 | ◐ в работе |

Статусы: ⬜ не начата · ◐ в работе · ✅ завершена (+дата). Статус обновляется в этой таблице и в шапке файла сессии; при закрытии файл сессии переносится в [sessions/archive/](sessions/archive/) скриптом `make archive` (строка в таблице остаётся как история).
Колонка «Фичи» — фичи из `feature_list.json`, с которыми работает сессия; в ячейке — роль сессии по фиче: **«закрывает»** (финальная сессия фичи, доводит до `passing` через `make verify-feature`) или **«продолжает»** (промежуточная; фича остаётся `active`). Одна фича может занимать несколько сессий — закрывает ровно одна; зависимости фич согласованы с графом зависимостей сессий. Порядок исполнения задаётся вехами V1–V6 (порядок ДЗ, FIX-003), а не нумерацией S-NN; приоритет P0 — сессии ближайшей вехи (например, S19 — P0: дедлайн ДЗ-03 07.12 раньше P0-сессий вехи V4).

## Критические зависимости и график

Вехи проекта = ДЗ-02…06 по плану выполнения (`.docs/hw-plan.md` v1.0, READ ONLY — D-011;
даты оттуда). План-сессий S01–S19 — порядок исполнения по зависимостям фич; ДЗ сдаётся,
когда набран его объём. Каждая веха — интеграционная ветка `milestone/vN`, почкованная
цепочкой (v2←dev, v3←v2, v4←v3): рабочие ветки вехи — от её milestone-ветки, мержатся в
неё напрямую; сама milestone-ветка не сливается в `dev`/`main` без явной команды владельца —
реинтеграция через PR (D-024/D-029/D-031). Публичный документ ДЗ — `hw-0N/README.md`
(по образцу hw-01), полные рабочие документы новых ДЗ — только в tracked docs/
(`.docs/` заморожен, D-011).

```
Порядок исполнения = вехи V1→V6 (порядок ДЗ); внутри вехи — по зависимостям.

До V1: S20 (синхронизация docs/ с ревью-03) — обязательна до S02: контракт ребра
и graph_version должны попасть в er-data-model раньше первой миграции (FIX-006, BL-002).

V1 (ДЗ-02): S01 ✅ → S02 → S03 → S13   (S13 — тул run_sql; подключение узла в FSM — в V4)
V2 (ДЗ-03): S06 → S19
V3 (ДЗ-04): S07 → S09; S26 — параллельно (без clarify — допущения фиксирует код; S26 —
   retrieval-усиление BL-007/009, не блокирует S07/S09)
V4 (ДЗ-05): S04 → S05 → S08 → S10 → S11 → S14 → S15 → S27   (FSM из готовых узлов
   ДЗ-02…04; S27 — сборка артефактов hw-05, узел feat-013 встаёт в FSM в S14)
V4, долг аудита 2026-11-23: S29 → S30 → S31 → S32 → S33 → S34 → S35 → S36
   (S35 ← S31; S31 — вариант A по A1, D-033; окна по датам — в строках реестра)
После ДЗ-06 (выпускная): S37 → S38 — харнесс-долг, выведен из V4 (D-040)
V5 (ДЗ-06 «Контроль качества», 12.2026–01.2027, заморозка ≤ 16.01.2027; ветка milestone/v5
   от inter/hw05-hw06 после S36): S49 писатель query_trace → S50 agent-api v1 (+ADR-012) →
   S51 guardrails → S18 observability → S52 страница агента → S53 auth → S54 Envoy →
   S55 eval-сет → S56 канон-волна → S57 сборка hw-06 (линия отреза — после S52, D-045: S53/S54 → выпускная,
   S56/S57 — с условными предусловиями)
V6 (выпускная):  S12 → S17; S16 — независимо (после S05/S10)
```

Полный граф зависимостей (колонка «Зависимости» таблицы выше):

S02←S01 · S03←S01 · S04←S01,S03 · S05←S02,S04 · S06←S02 · S07←S02 · S08←S03,S04 ·
S09←S06,S07 · S10←S09,S04 · S11←S05,S07,S10 · S12←S02,S11 · S13←S02 · S14←S04,S13 ·
S15←S05,S14 · S16←S05,S10 · S17←S11,S12 · S18←S15 · S19←S03,S06 · S21←S03,S13 ·
S26←S06 · S27←S04,S05,S08,S10,S11,S14,S15
S29←S27,S28 · S30←S29 · S31←S30 · S32←S31 · S33←S32 · S34←S33 · S35←S31 ·
S36←S31,S32,S33,S34,S35 · S37←S36,S57 · S38←S37 · S39←S31 · S40←S31,S39 · S41←S40 · S42←S40 · S43←S41 ·
S48←S36 · S49←S36,S48 · S50←S49 · S51←S50 · S18←S15,S49,S50,S51 · S52←S50 · S53←S50,
S54←S51,S52,S53 · S55←S49 · S56←S18,S54 · S57←S55,S56 · S58←S50,S52,S54 · S59←S58 · S60←S55,S58 ·
S61←S60,S55 · S62←S60 · S63←S57,S58,S55,S50,S18
(вне вех: S21 — консольная наблюдаемость, BL-004; S24 — ручное тестирование и фиксы поверх закрытых вех V1/V2; S25 — feat-020 усиливает артефакт V2 по директиве владельца; S29–S36 — долг аудита 2026-11-23 вехи V4; S37–S38 — харнесс-долг, после сдачи ДЗ-06 (D-040); S39 — удаление тул-контура BL-048 + BL-050(c)/BL-051(a), промежуточная ветка `inter/hw05-hw06` между ДЗ-05 и ДЗ-06 (решение владельца 2026-11-27); S40 — журнальная гигиена п.1(б) плана той же ветки; S41 — шаг (в) той же ветки: планирование батча пред ДЗ-06 + BL-057 синк S00; S42 — BL-055, первая сессия батча (старт по команде владельца); S43 — гигиена контекста (D-043): AGENTS.md/docs/AGENT-OPERATIONS/DECISIONS, ветка `harness/token-hygiene` от inter по D-042, старт по команде владельца 2026-11-28; S48 — планирование батча ДЗ-06 (веха V5: S49–S57 + S18, решения D-045; ветка `harness/plan-hw06` от кончика S36, старт по команде владельца 2026-12-02); порядок с вехами не конфликтует) · S99039←S27 · S99040←S99039 · S99042←S99040,S99041 · S99043←S99042 · S99044←S99043
(вне вех: S21 — консольная наблюдаемость, BL-004; S24 — ручное тестирование и фиксы поверх закрытых вех V1/V2; S25 — feat-020 усиливает артефакт V2 по директиве владельца; S29–S36 — долг аудита 2026-11-23 вехи V4; S37–S38 — харнесс-долг, после сдачи ДЗ-06 (D-040); S39 — удаление тул-контура BL-048 + BL-050(c)/BL-051(a), промежуточная ветка `inter/hw05-hw06` между ДЗ-05 и ДЗ-06 (решение владельца 2026-11-27); S40 — журнальная гигиена п.1(б) плана той же ветки; S41 — шаг (в) той же ветки: планирование батча пред ДЗ-06; S42 — BL-055; S43 — гигиена контекста; S44–S47 — разделение БД/ADR-013/порт CatalogRevision; S48 — планирование батча V5; S49–S57 — контур V5 (трейс, agent-api, guardrails, frontend, auth, Envoy, eval, канон, hw-06); S58–S67 — консоль, покрытие/retrieval/генератор/валидатор, беклог-гигиена; S99039–S99044 — доводки ДЗ-05, перенесённые в V5 2026-12-15)
Нумерация новых сессий в V4-треке — с 99 (`S99NNN`, D-048): диапазон не пересекается с номерами сессий старших веток; исторические S00–S38 не перенумеровываются.
Целевая линия `milestone/target-arch`: новые сессии — с 11 (`S11NNN`, D-058, начиная с `S11001`); план и батчи — [docs/plans/2026-12-18-target-architecture-plan.md](../docs/plans/2026-12-18-target-architecture-plan.md).
Батч 1 (split-минимум, ветка `harness/split-minimum`): S11001 (старт от `milestone/target-arch`) → S11002 → S11003; follow-up S11014←S11003 (BL-101/BL-102); смержен в `milestone/target-arch` (`354e5d8`).
Батч 2 (каркас FSM + ReAct, ветка `feat-101-react-core`): S11004 ← S11003/S11014 → S11005 → S11006 (закрывает feat-101); смержен в `milestone/target-arch` (`a1849a6`).
Батч 3 (инструменты, ремонт, уточнение, ветка `feat-102-react-tools`): S11007 ← S11006 → S11008 → S11009 → S11010 (закрывает feat-102); follow-up S11015←S11010 (BL-107/108); смержен в `milestone/target-arch` (`c60da8c`).
Батч 4 (eval, A/B, доводка, ветка `feat-103-eval-ab`): S11011 ← S11010 (после S11015) → S11012 → S11013 (закрывает feat-103); после S11013 — cleanup/review и решение владельца о выпуске.
Follow-up S11016 (ветка `feat-104-quality`, от `milestone/target-arch`): S11017 ← S11016 — миноры BL-109/110/112/114 (ветка `harness/backlog-minors`); S11018 ← S11016 — BL-111 синк `hw-*`/`AGENTS.md` (ветка `harness/bl-111-hw-sync`); S11019 ← S11016 — BL-113 mandatory predicates × LEFT anti-join (ветка `harness/bl-113-mandatory-predicates`); независимы, старт по команде владельца; после merge S11016 — база `milestone/target-arch`.
Хвостовой батч S11020–S11024 (ветка `harness/target-tails` от `milestone/target-arch`, план — [docs/plans/2026-12-21-target-tails-batch.md](../docs/plans/2026-12-21-target-tails-batch.md); canon-check 2026-12-21 — needs-decision, findings внесены): S11020 ← S11019 — cheap-качество (mini-eval/live `ok`, R1 ADR-007 до кода); S11021 ← S11020 — синхронизация ожиданий HW-06 demo с S11016; S11022 ← S11021 — остаточные q02/q24/q19 и p95 (жёсткий gate); S11023 ← S11022 — канон, решения владельца и release-готовность; S11024 ← S11023 — BL-115: решение владельца 2026-12-22 «оставить deprecated» (D-084), ветка `harness/bl-115-contract` от обновлённого `milestone/target-arch` (`3e28cda`), закрыта 2026-12-22.
Батч админ-контура S11025–S11031 (интеграционная ветка `feat-105-admin-panel` от `milestone/target-arch` `d67ca9f`; рабочие ветки сессий режутся от неё и мержатся обратно в неё; после gate — merge `feat-105-admin-panel` → `milestone/target-arch` локально, push/PR — по команде владельца; план — [docs/plans/2026-12-24-agent-admin-panel.md](../docs/plans/2026-12-24-agent-admin-panel.md); canon-check 2026-12-24 — verdict violations, findings/решения владельца внесены, план упрощён после проверки на оверхед; после проверки на оверхед S11026 и S11028 разбиты на две сессии каждая, фича `feat-105`): S11025 (`feat-105-admin-foundation`) ← S11024 — ADR-015/миграция/гранты/админ-доступ/аудит/каркас; S11026 (`feat-105-admin-users`) ← S11025 — пользователи через auth + привязка ролей; S11027 (`feat-105-admin-permissions`) ← S11026 — роли и матрица прав; S11028 (`feat-105-admin-catalog`) ← S11027 — каталог/схема/refresh-задача; S11029 (`feat-105-admin-relationships`) ← S11028 — реестр связей: API/жизненный цикл; S11030 (`feat-105-admin-relations-ui`) ← S11029 — экран связей/очередь заявок; S11031 (`feat-105-admin-e2e`) ← S11030 — E2E через Envoy/канон/ревью/закрытие `feat-105`.
Live-сессия S11033 (ветка `harness/admin-ui-redesign` от `milestone/target-arch` `2d6c948`, зависимость S11032, без фичи): редизайн UI/UX `/admin` — оценка переиспользования визуального стиля `/`, направление и правки презентационного слоя; старт по команде владельца 2026-12-26.

Межвеховых блокировок нет: зависимости каждой фичи/сессии лежат в её вехе или раньше
(проверено скриптом по feature_list.json; FIX-004).

| Веха | ДЗ (ветка) | Объём (фичи) | Сессии | Внутренний дедлайн | Сдать до |
|---|---|---|---|---|---|
| V1. Tool-контур (LLM + `run_sql`) | ДЗ-02 (`hw-02-agent-tools`) | feat-001 ✅, feat-002, feat-003, feat-013 (тул + SOP + проверка INSERT) | S01 ✅, S02, S03, S13 | 30.11.2026 | 01.12.2026 |
| V2. RAG + стриминг | ДЗ-03 (`hw-03-context-streaming`) | feat-006, feat-019, feat-020 (объединённый контур — директива владельца из S24) | S06, S19, S25 | 07.12.2026 | 08.12.2026 |
| V3. Гибридная память | ДЗ-04 (`hw-04-agent-memory`) | feat-007, feat-009 (допущения фиксирует код — без clarify, hw-plan §4), feat-021 (retrieval-усиление dense+FTS — решение владельца D-026 доп.2, BL-007/009) | S07, S09, S26 | 21.12.2026 | 27.12.2026 |
| V4. State machine | ДЗ-05 (`hw-05-agent-logic`) | feat-004 (check_cost — транзитная заглушка), feat-005, feat-008, feat-010, feat-011, feat-013 (узел в FSM), feat-014, feat-015, feat-023 (fan-out guard — аудит 2026-11-23) | S04, S05, S08, S10, S11, S14, S15 (узел feat-013 — в S14), S27 (сборка артефактов hw-05); долг аудита 2026-11-23: S29–S36 (окна 24.11–23.12.2026; S31 — до 04.12, чтобы ДЗ-03 от 08.12 сдавалась с закрытым инвариантом; S37–S38 выведены после сдачи ДЗ-06 — D-040) | 28.12.2026 | 12.01.2027 |
| V5. Контроль качества | ДЗ-06 (`hw-06-agent-quality`) | feat-018 (live-стек ADR-010), feat-026 (писатель `query_trace`), feat-027 (`agent-api` v1 — этап к целевой очереди, ADR-012), feat-028 (guardrails), feat-029 (страница агента, NiceGUI), feat-030 (auth + JWT), feat-031 (Envoy), feat-032 (eval-сет ДЗ-06); feat-022 снята (D-040); бюджет/ретраи/валидатор — feat-011/014/015 (построены в V4) | S49, S50, S51, S18, S52, S53, S54, S55, S56, S57, S58–S60 (консоль/покрытие), S61–S63 (BL-085/086 + мини-волна) (план — S48, D-045; линия отреза — после S52, S56/S57 — условные предусловия) | 28.12.2026 | 17.01.2027 |
| V6. Выпускная | `main` | feat-012 + feat-017 (декомпозиция), полный RBAC (ADR-005), feat-016 (кэш), экономика — полная матрица роутинга (ADR-007), двухслойные форматы (ADR-008, завершение), SAP (ADR-011), eval-сет | S12, S16, S17 и далее; аудит 2026-11-23: BL-024…BL-033 (eval-сет и NFR-6, CI-гейт рёбер, ADR-004/лимиты, ADR топологии N1 и local-first, модель данных, экономика, кэш, constrained decoding, чекпойнтер, единый IR); харнесс-долг после сдачи ДЗ-06 (D-040): S37, S38, BL-006/008/017/034/037/039/041 | — | — |

Примечания: сессия S13 закрывает feat-013 целиком (тул + тесты) и попадает в V1 — узловое подключение к FSM выполняется в S14 (задачи вехи V4). Веха V4 собирает FSM «из готовых узлов ДЗ-02…04» (hw-plan §5); check_cost в ней — транзитный узел-заглушка (порог T2 не активен до S12, hw-01 §3.4). Батч сессий V4 оформлен (файлы S04/S05/S08/S10/S11/S14/S15 + сборочная S27; S10 deps дополнены S04 — наполнение FSM-заглушек). Батч V5 оформлен в S48 (2026-12-02): файлы S49–S57 и S18 (S18 сохраняет исходный номер — порядок исполнения задаётся вехой и графом, не нумерацией); ветка вехи — `milestone/v5` от `inter/hw05-hw06` после merge S36 (D-045). Расхождение старых вех M1–M4 с ДЗ-планом устранено этой таблицей (FIX-003).

## Правила параллельной работы

1. Не трогать файлы чужого трека (карта владения выше); общие файлы — только дословно из S00 или по согласованию.
2. Стыки треков — только через контракты S00 («Контракты стыка»); изменение контракта = правка S00 + согласование в том же PR.
3. Обнаруженное вне скоупа сессии — файлом в `solution/backlog/` (BL-99NNN), не в чат и не в чужую сессию.
4. Статусы сессий обновляются в таблице выше по факту закрытия; «Текущее состояние» — при clock-out.
