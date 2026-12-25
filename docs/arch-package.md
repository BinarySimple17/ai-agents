# Архитектурный пакет — Text-to-SQL Agent

- **Статус:** пакет v1.21 (2026-12-25; S11032/BL-117…BL-125: ADR-015 v1.2 — §4 п.6 sync `is_admin`/UI-гард/гонка, §4 п.8/§5 — принятое окно replace (BL-122); ADR-013 §4 п.2 — ссылка на исключение D-085; D-092). v1.20 (2026-12-25; S11025–S11031/feat-105: админ-контур — ADR-015 v1.1, `/admin` + `/admin/*` + `/auth/admin/users*` за Envoy, `agent_admins`/`agent_admin_audit_log`/`agent_refresh_jobs`, расширенная `registry_writer`, E2E через Envoy; security v2.29, observability v1.32, ER v1.21, ADR-006 v1.19, ARCHITECTURE, c4-l2 v2.13, sequence-web-entry v1.2, RISKS R-S7; DECISIONS D-085…D-091; BL-054 закрыт, BL-029 частично, BL-026 открыт). v1.19 (2026-12-22; S11020–S11023: all-cheap — dev-конфиг (D-082, ADR-007 v1.7), принятое отклонение NFR-1 p95 30191 мс (D-083), ruling по ADR-014 §5 — остаёмся на ReAct (ADR-014 v1.6), канон/версии выровнены; PRD v1.21, model-card v1.16, RISKS v1.4, quality-document S11023; security v2.24, ADR-005 v1.13, ADR-006 v1.17). v1.18 — 2026-12-20; S11019/BL-113/D-081: `mandatory_predicates` nullable-стороны left-ребра — в ON своего JOIN (`Skeleton.on_predicates`, `skeleton_hash` не изменён), копия ON-якоря в WHERE при anti-join — hallucination; PRD v1.20; security v2.24; model-card v1.11; ADR-005 v1.13, ADR-006 v1.17, ADR-014 v1.4. v1.17 — 2026-12-20; S11016 review-fix: промпт `reason` — отказ через `ask_clarification` при инъекции/DDL-DML в вопросе, уточнён лимит 2 раунда и `IS NOT NULL`; PRD v1.19; security v2.23; model-card v1.10. v1.16 — 2026-12-19; S11016 — безопасные дополнительные фильтры `JOIN ... ON` только по квалифицированным колонкам присоединяемой таблицы при точных ключевых парах рёбер плана (D-077); промпт `reason`/описание `find_join_paths` — корневой скелет без CTE, согласованные фильтры метрик, LEFT JOIN без нулевых групп без уточнения, `ask_clarification` до SQL; ACL/`skeleton_hash`/`mandatory_predicates` без изменений. v1.14 — S11013: cleanup V5-кода, целевой ReAct-контур закреплён как единственный runtime, канон/диаграммы синхронизированы; ADR-014 — целевая оркестрация FSM + ReAct; ADR-013 v2 — split-БД с первого коммита целевой линии). История версий — [ниже](#история) и git-история файла.
- **Скоуп:** HW-01 «Архитектура агента» + расширения владельца; фундамент пет-проекта.
- **Размещение:** пакет трекается в git (решение владельца — [DECISIONS.md D-007](../DECISIONS.md)): ADR — [adr/](adr/), схемы — [diagrams/](diagrams/), обвязка — здесь, в [docs/](.). `.docs/` — исторические документы READ ONLY (D-011).
- **Родственные документы:** `.docs/hw-01/README.md` — историческая полная спецификация (вне гита, READ ONLY); [hw-01/README.md](../hw-01/README.md) — решение ДЗ-1; `.docs/hw-NN/` — полные спецификации ДЗ; `.docs/review-0N.md` — ревизии пакета (история).

---

## Порядок чтения

1. **[prd.md](prd.md)** — ТЗ: проблема, пользователи, FR/NFR, приёмка, матрица трассировки.
2. **[ADR-001…015](adr/README.md)** — решения: контекст → сравнение по осям → варианты → решение → последствия + revisit triggers.
3. **Схемы** — [c4-l1-context](diagrams/c4-l1-context.md) → [c4-l2-container](diagrams/c4-l2-container.md) → [c4-l3-agent](diagrams/c4-l3-agent.md) → [state-agent](diagrams/state-agent.md) → [sequence-query](diagrams/sequence-query.md) → [sequence-web-entry](diagrams/sequence-web-entry.md) → [er-data-model](diagrams/er-data-model.md).
4. **Обвязка** — [model-card](model-card.md), [security](security.md), [observability](observability.md), [RISKS](RISKS.md).

## Матрица «вопрос → документ»

| Вопрос | Документ |
|---|---|
| Что строим и для кого? какие требования и как их проверяем? | [prd.md](prd.md) |
| Почему не взять готовое Text-to-SQL (Vanna и др.)? | [ADR-001](adr/ADR-001-build-vs-buy.md) |
| Почему state machine на коде, а не свободный ReAct? почему это агент? | [ADR-002](adr/ADR-002-fsm-on-code.md) |
| Почему FSM + ReAct и почему ReAct — основной путь, а не надстройка после скелета? | [ADR-014](adr/ADR-014-fsm-react-solve-loop.md) |
| Почему PostgreSQL + Neo4j + Valkey, а не одна СУБД или три? | [ADR-003](adr/ADR-003-single-postgres.md) |
| Как разбиваются тяжёлые запросы (key-set декомпозиция)? кто решает? | [ADR-004](adr/ADR-004-query-decomposition.md) |
| Как устроено разделение доступа? почему не GRANT-ы? | [ADR-005](adr/ADR-005-rbac-as-data.md) |
| FK ≠ бизнес: кто и куда вносит связи? | [ADR-006](adr/ADR-006-relationship-semantics.md) |
| Какая модель на каком узле и почему? сколько стоит запрос? | [ADR-007](adr/ADR-007-model-cascade.md), [model-card](model-card.md) |
| Как гарантируется валидный JSON структурированных выходов? | [ADR-008](adr/ADR-008-structured-output.md) |
| Как устроен кэш и почему он не отравляется между доменами? | [ADR-009](adr/ADR-009-semantic-cache.md) |
| Какая наблюдаемость live: стек, дашборды, трейсы? | [ADR-010](adr/ADR-010-observability-stack.md), [observability.md](observability.md) |
| Как подключить внешний источник (SAP: OAuth, исполнение под правами токена)? | [ADR-011](adr/ADR-011-external-sap-datasource.md) |
| Почему две БД: разделение control plane / data plane? | [ADR-013](adr/ADR-013-db-separation.md) |
| Что видит пользователь / что снаружи? | [c4-l1-context.md](diagrams/c4-l1-context.md) |
| Из каких контейнеров состоит система? как разворачивается? | [c4-l2-container.md](diagrams/c4-l2-container.md) |
| Как устроен агент изнутри (узлы, рубежи, роутинг, лимиты)? | [c4-l3-agent.md](diagrams/c4-l3-agent.md) |
| Какие исходы возможны и кто их не пропускает? | [state-agent.md](diagrams/state-agent.md) |
| Как выглядит тяжёлый запрос сквозь всю систему? | [sequence-query.md](diagrams/sequence-query.md) |
| Как устроен веб-вход: страница, дверь, вход, SSE? | [sequence-web-entry.md](diagrams/sequence-web-entry.md) |
| Какая структура данных в БД (бизнес + настройки + трейс)? | [er-data-model.md](diagrams/er-data-model.md) |
| Что проверяется операционно: угрозы, пороги, секреты, инциденты? | [security.md](security.md) |
| Как узнаём, что система деградирует: логи, метрики, пороги? | [observability.md](observability.md) |
| Что может пойти не так и что заложено против этого? | [RISKS.md](RISKS.md) |

## Состав пакета

| Файл | Содержание | Статус |
|---|---|---|
| [prd.md](prd.md) | ТЗ: FR-1…14, NFR-1…8, сцены приёмки, eval-критерии N4 (ACL-leak = 0), трассировка FR → ADR; NFR-1 — принятое отклонение D-083 | принято v1.21 |
| [adr/ADR-001](adr/ADR-001-build-vs-buy.md) | своё vs готовое Text-to-SQL | принято v1.0 |
| [adr/ADR-002](adr/ADR-002-fsm-on-code.md) | оркестрация: workflow-скелет с агентным ядром; FSM-контроль, M1, recursion_limit; as-is V5 | принято v1.8 |
| [adr/ADR-003](adr/ADR-003-single-postgres.md) | PostgreSQL (pgvector) + Neo4j (граф связей); граф — производный, хранилище заменяемо | принято v2.1 |
| [adr/ADR-004](adr/ADR-004-query-decomposition.md) | декомпозиция тяжёлых запросов: T1 — основной путь; T2 → async/отказ или approximate/matview; кап 50 000 | принято v1.4 |
| [adr/ADR-005](adr/ADR-005-rbac-as-data.md) | права как данные, рубежи 1–5 (AST+скелет, deny-list схем, ACL, RLS + SET LOCAL), AuthProvider, cookie auth; якоря nullable-стороны left — в ON своего JOIN (S11019) | принято v1.13 |
| [adr/ADR-006](adr/ADR-006-relationship-semantics.md) | реестр связей — SoT; контракт ребра, draft → active → deprecated, rejected заявок, graph_version; инвариант JOIN-рёбер; якоря nullable-стороны left-ребра — в ON (S11019); §4.4 dismiss (S11030) | принято v1.19 |
| [adr/ADR-007](adr/ADR-007-model-cascade.md) | Intent-Based Routing, политика ретраев M1, экономика в ₽ (снимок каталога 18.11.2026); all-cheap — dev-конфиг (D-082) | принято v1.7 |
| [adr/ADR-008](adr/ADR-008-structured-output.md) | constrained decoding + тул-based enforcement | принято v1.0 |
| [adr/ADR-009](adr/ADR-009-semantic-cache.md) | кэш вопросов (точное совпадение); ключ rights_hash + graph_version + assumptions | принято v1.2 |
| [adr/ADR-010](adr/ADR-010-observability-stack.md) | live-наблюдаемость: OTel → Jaeger + Prometheus `/metrics` → Grafana; OTLP/HTTP, compose-профили | принято v1.5 |
| [adr/ADR-011](adr/ADR-011-external-sap-datasource.md) | внешний источник SAP: OAuth за AuthProvider; QuerySpec → ABAP-ручка строит Open SQL | принято v1.2 |
| [adr/ADR-012](adr/ADR-012-topology-entry-sync-api.md) | топология входа: V5 — `agent-api` (SSE) + frontend/auth/Envoy как этап; очередь — цель; local-first | принято v1.3 |
| [adr/ADR-013](adr/ADR-013-db-separation.md) | разделение control/data plane; v2 2026-12-18 — целевое ответвление стартует сразу в split; §4 п.2 — уточнение D-085 (downgrade-only правка непримёрженной миграции до merge) | принято v2 2026-12-18 |
| [adr/ADR-014](adr/ADR-014-fsm-react-solve-loop.md) | FSM + ReAct: ReAct solve-ядро и Tool Gateway; один основной путь; безопасность/лимиты на коде; `on_predicates` left-ребра в ON (S11019); ruling §5 — остаёмся на ReAct, принятое отклонение NFR-1 (D-083) | принято v1.6 |
| [adr/ADR-015](adr/ADR-015-admin-contour.md) | админ-контур: `platform_admin` в `agent_admins`, `/admin` + `/admin/*` + `/auth/admin/users*` за Envoy, CSRF/Origin, append-only аудит, refresh-job, реестр связей/заявки, расширенная `registry_writer`; §4 п.6 UI-гард последнего админа/гонка; §4 п.8 окно replace (BL-122) | принято v1.2 |
| [diagrams/c4-l1-context.md](diagrams/c4-l1-context.md) | системный контекст (CLI + веб-вход через Envoy) | принято v1.5 |
| [diagrams/c4-l2-container.md](diagrams/c4-l2-container.md) | контейнеры: целевой runtime (split control/business), Data Plane + Observability Plane, админ-контур | принято v2.13 (S11025–S11031) |
| [diagrams/c4-l3-agent.md](diagrams/c4-l3-agent.md) | внутреннее устройство целевого агента: макро-FSM + ReAct solve, 8 инструментов, порты/инварианты | принято v2.0 (S11013) |
| [diagrams/state-agent.md](diagrams/state-agent.md) | целевой FSM+ReAct: узлы, терминалы, лимиты, M1/clarify | принято v2.0 (S11013) |
| [diagrams/sequence-query.md](diagrams/sequence-query.md) | целевой запрос: freshness/sync → FSM → ReAct solve → interpret | принято v2.0 (S11013) |
| [diagrams/sequence-web-entry.md](diagrams/sequence-web-entry.md) | веб-вход V5: страница → Envoy → `agent-api` (cookie-JWT, SSE, clarify/resume; админ-флоу) | принято v1.2 (S11025–S11031) |
| [diagrams/er-data-model.md](diagrams/er-data-model.md) | бизнес-таблицы + настройки + версии + query_trace + аудит + контракты (админ-таблицы) | принято v1.21 (S11030) |
| [model-card.md](model-card.md) | карточка моделей (HF-формат), снимок каталога 18.11.2026; принятое отклонение NFR-1 (D-083) | принято v1.16 |
| [security.md](security.md) | модель угроз, guardrails (рубежи 1–5, S1–S9), секреты, инциденты; админ-контур | принято v2.29 (S11029) |
| [observability.md](observability.md) | сигналы/пороги/корреляция; live-слой — ADR-010, аналитический — query_trace; админ-события | принято v1.32 (S11030) |
| [RISKS.md](RISKS.md) | регистр рисков с митигациями → ADR; принятое отклонение NFR-1 (D-083); R-S7 админ-контура | принято v1.5 (S11031) |

## Соглашения пакета

- **Канон архитектурных фактов — трекаемый пакет `docs/`**; `.docs/` — READ ONLY (D-011). При расхождении — правка затронутых ADR и схем в одном заходе (R-P2 RISKS). Ссылки «Канон: hw-01/README.md §N» указывают публичную версию; полные подразделы — `.docs/hw-01/README.md`.
- **Формат ADR** — как в [ADR-001…015](adr/): шапка → §1 Контекст → §2 Сравнение по осям → §3 Варианты → §4 Решение → §5 Последствия (+/−, revisit triggers) → §6 Ссылки → трассировка. [ADR-TEMPLATE.md](adr/ADR-TEMPLATE.md) — справочник.
- **Не переносится из шаблонов** (решение 2026-11-14): `agent-task-classification.md`, `sequence-ingest.md`, `data-flow.md`/`deployment.md` (слились в c4-l2), `audit-*.md`.
- **Термин:** `scope` — права сессии (роли → таблицы/колонки); `key-set` — набор ключей между шагами декомпозиции; `usage_notes` — обязательные допущения ребра.

## История

- **v1.0–v1.7** (2026-11-14): создание пакета (prd, ADR-001…009, схемы, model-card/security/RISKS), ревизии 01–03, ADR-010 (observability), ADR-011 (SAP), перенос в tracked `docs/` (D-007), Neo4j (D-013), M1 (D-016).
- **v1.8–v1.11** (2026-11-18…12-02): ревью-03 и патчи ДЗ-1, ADR-002 v1.3–v1.7, удаление тул-контура (D-041), кап 8 вызовов, рубеж 5/RLS (S35), ADR-012/013 и research разделения БД (S44–S47).
- **v1.12** (2026-12-04, S56): сводный синк канона после V5 — as-is/целевое, live-наблюдаемость и вход построены, `sequence-web-entry`, ревизии prd/security/observability/er/RISKS, индексы сверены.
- **v1.13** (2026-12-18): ADR-014 (FSM + ReAct solve-ядро), ADR-013 v2 (split-БД сразу с первого коммита целевой линии), план батчей — [2026-12-18-target-architecture-plan.md](plans/2026-12-18-target-architecture-plan.md).

- **v1.14** (2026-12-19, S11013): V5 pipeline/узлы/сервисы/legacy-тесты удалены; целевой ReAct-контур — единственный runtime; V5-события и декоративная метрика validator удалены; `PgTraceWriter`/frontend синхронизированы с target; A/B батча 4 зафиксирован.
- **v1.15** (2026-12-19, S11016/D-077): валидатор допускает безопасные дополнительные фильтры `JOIN ... ON` только по квалифицированным колонкам присоединяемой таблицы (ключевые пары/тип/порядок JOIN — из рёбер плана, ACL/`skeleton_hash`/`mandatory_predicates` без изменений; mandatory predicates остаются WHERE-only — BL-113); ревизия ADR-005 v1.12, ADR-006 v1.16, security v2.21.
- **v1.16** (2026-12-19, S11016): промпт `reason` и описание `find_join_paths` уровня A — один tool call на шаг, корневой SELECT сохраняет FROM/JOIN плана без корневого CTE/обёртки, согласованные фильтры всех метрик, LEFT JOIN без нулевых групп без уточнения, `ask_clarification` до SQL для неоднозначностей; ревизии ADR-014 §4.2, model-card v1.9, security v2.22, ARCHITECTURE «Факт S11016».
- **v1.17** (2026-12-20, S11016 review-fix): промпт `reason` — при инъекции/DDL-DML-команде в вопросе отказ через `ask_clarification` без SQL и `finish` даже при безопасной части; уточнено «одно уточнение за раунд, всего не более двух» и `IS NOT NULL`; PRD v1.19 (FR-4, D-077), security v2.23, model-card v1.10.
- **v1.18** (2026-12-20, S11019/BL-113/D-081): `mandatory_predicates` nullable-стороны left-ребра — в ON своего JOIN (`Skeleton.on_predicates`; `skeleton_hash` не изменён), остальные — в WHERE; копия ON-якоря в WHERE при anti-join — hallucination; `find_join_paths` — аддитивный `on_predicates` на ребре; ADR-005 v1.13, ADR-006 v1.17, ADR-014 v1.4, PRD v1.20, security v2.24, model-card v1.11, ARCHITECTURE «Факт S11019».

- **v1.19** (2026-12-22, S11020–S11023): all-cheap dev-конфиг (D-082; ADR-007 v1.7); финальный clean HW-06 29 на all-cheap (`b215733`) — пороги feat-104/NFR-6 достигнуты, p95 30191 мс — принятое отклонение NFR-1 (D-083); ADR-014 v1.6 (ruling §5: остаёмся на ReAct, V5/pipeline не возвращаем, гипотеза сложной схемы вне скоупа); PRD v1.21, model-card v1.16, RISKS v1.4, quality-document S11023; версии AGENTS.md/ARCHITECTURE.md/adr-README выровнены.
- **v1.20** (2026-12-25, S11025–S11031/feat-105): админ-контур — ADR-015, `/admin` + `/admin/*` + `/auth/admin/users*` за Envoy, control-таблицы/гранты, E2E через Envoy; BL-054 закрыт, BL-029 частично, BL-026 открыт.
- **v1.21** (2026-12-25, S11032): закрытие backlog админ-контура BL-117…BL-125 (8 записей правками, BL-122 — принятое окно replace); ADR-015 v1.2, ADR-013 §4 п.2 уточнение D-085, D-092.
