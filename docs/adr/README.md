# ADR — Architecture Decision Records

Индекс архитектурных решений проекта. Формат — по практике ADR (Michael Nygard), правила — по образцу [walkinglabs/learn-harness-engineering](https://github.com/walkinglabs/learn-harness-engineering).

- **Что сюда попадает:** значимые архитектурные решения — выбор технологий, модели данных, границы сервисов, протоколы безопасности. Один ADR = одно решение.
- **Что НЕ сюда:** оперативные решения сессий (журнал [DECISIONS.md](../../DECISIONS.md) в корне) и факты (они — в [ARCHITECTURE.md](../ARCHITECTURE.md) и [docs/diagrams/](../diagrams/)).

Формат принятых ADR-001…015 (следующий номер — 016): шапка → §1 Контекст → §2 Сравнение по осям → §3 Варианты →
§4 Решение → §5 Последствия (+/−, revisit triggers) → §6 Ссылки → трассировка.
[ADR-TEMPLATE.md](ADR-TEMPLATE.md) — справочник структуры нового ADR; правила жизни — ниже.

## Реестр

| ADR | Решение | Статус |
|---|---|---|
| [ADR-001](ADR-001-build-vs-buy.md) | Своё на LangGraph vs готовое Text-to-SQL (Vanna/LangChain/LlamaIndex) | Принято v1.0 |
| [ADR-002](ADR-002-fsm-on-code.md) | Оркестрация: workflow-скелет (FSM на коде) с агентным ядром; два уровня предохранителей (per-node M1 + recursion_limit); единый рубеж — ребро FSM (тул-контур удалён — BL-048/D-041); перепланирование `diagnose_error → plan_joins` (S34) | Принято v1.8 |
| [ADR-003](ADR-003-single-postgres.md) | Хранилища: PostgreSQL (pgvector) + Neo4j (граф); PG — истина, граф — производный снапшот реестра, хранилище заменяемо за find_join_paths() (реализуется с S11001 по [ADR-013](ADR-013-db-separation.md) v2 — split control/business) | Принято v2.1 |
| [ADR-004](ADR-004-query-decomposition.md) | Декомпозиция тяжёлых запросов (T1 — основной путь; T2 → async/matview/approximate; key-set без LIMIT, кап 50 000; на стенде — заглушка, feat-017) | Принято v1.4 |
| [ADR-005](ADR-005-rbac-as-data.md) | Права как данные (настройки в БД), рубежи 1–5 (AST+скелет, deny-list схем, ACL колонок соединения, БД: RLS), AuthProvider; cookie `auth_token` — приоритетный источник identity (S54); безопасные доп. фильтры ON по присоединяемой таблице (D-077); якоря nullable-стороны left — в ON своего JOIN (S11019/D-081) | Принято v1.13 |
| [ADR-006](ADR-006-relationship-semantics.md) | Реестр связей — единственный SoT: контракт ребра R1, жизненный цикл draft → CI → active, graph_version, заявки; инвариант — явные JOIN рёбра плана, доп. фильтры ON только по колонкам присоединяемой таблицы (D-077), вложенные тела — ACL + «таблицы ⊆ план» (BL-051(a)); join_operator='=' — контракт v1 (BL-050(c)); якоря nullable-стороны left-ребра — в ON (S11019/D-081); MVP-гейт активации — валидация по снимку + CHECK `join_operator='='`, `ci_report.deferred=BL-026` (ADR-015) | Принято v1.18 |
| [ADR-007](ADR-007-model-cascade.md) | Intent-Based Routing: узел → навык → модель (cheap/mid/strong), политика ретраев M1 (D-016), cap 10 вызовов + остаток капа по всем пяти LLM-узлам (D-050/D-053, S99039/S99040), экономика — фикс. снимок 18.11.2026; all-cheap — dev-конфиг, не release-эталон (D-082, S11020) | Принято v1.7 |
| [ADR-008](ADR-008-structured-output.md) | Валидные структурированные выходы: constrained decoding + тул-based enforcement | Принято v1.0 |
| [ADR-009](ADR-009-semantic-cache.md) | Кэш вопросов (точное совпадение): scope в ключе, сверка допущений на hit, позиция после clarify | Принято v1.2 |
| [ADR-010](ADR-010-observability-stack.md) | Live-наблюдаемость: OTel SDK → Jaeger + Prometheus (/metrics — `agent-api:8000` по сети `telemetry`) → Grafana (+Alertmanager); OTLP/HTTP, sink событий, compose-профили | Принято v1.5 |
| [ADR-011](ADR-011-external-sap-datasource.md) | Внешний источник SAP: OAuth за AuthProvider; QuerySpec → ABAP-ручка строит Open SQL | Принято v1.2 |
| [ADR-012](ADR-012-topology-entry-sync-api.md) | Топология входа: V5 — синхронный `agent-api` (SSE) + frontend (NiceGUI) + auth + Envoy как единственная дверь (S54; прокси `/api/*` снят) как этап; очередь с воркерами — целевая по триггерам роста; local-first; админ-контур: `/admin`, `/api/admin/*`, `/auth/admin/*` за Envoy; refresh-job в процессе `agent-api` (второй одноразовый контейнер, слот прогона не занимает, этап B не триггерится) — ADR-015 | Принято v1.5 |
| [ADR-013](ADR-013-db-separation.md) | Разделение control plane / data plane: топология двух БД принята; v2 2026-12-18 — целевое ответвление стартует сразу в split-топологии (перенос платформы MVP до кода ReAct); с S11001 split-инфраструктура и DSN-карта в коде | Принято v2 2026-12-18 |
| [ADR-014](ADR-014-fsm-react-solve-loop.md) | FSM + ReAct: ReAct solve-ядро внутри управляющего FSM и Tool Gateway; ReAct — основной путь, безопасность/лимиты/терминальность — на коде; целевая реализация от V5; v1.1 2026-12-18 — `make refresh-schema` (снимок → знания → граф), freshness сверяет только снимок; v1.2 2026-12-19 — промпт-правила S11016 (корневой скелет без CTE, согласованные фильтры, уточнения до SQL); v1.3 2026-12-20 — отказ на инъекцию/DDL-DML, лимит 2 раунда уточнений, `IS NOT NULL`; v1.4 2026-12-20 — `on_predicates` left-ребра в ON (S11019/BL-113); v1.5 2026-12-21 — S11020 (промпт probe/фильтры/кальки, dev-конфиг D-082); v1.6 2026-12-22 — S11023/D-083 (ruling §5: остаёмся на ReAct; принятое отклонение NFR-1); v1.7 2026-12-24 — суперсессия §4.6.1(3)/(5)/(6): расширение `registry_writer`, единый full `refresh_schema` в `agent-api`, свежесть двух уровней (ADR-015) | Принято v1.7 2026-12-24 |

| [ADR-015](ADR-015-admin-contour.md) | Админ-контур (веб-админка): актёр `platform_admin` (`agent_admins`, не бизнес-роль); раздел `/admin` в `frontend` + роутер `/admin/*` в `agent-api` + `/auth/admin/users*` в `auth` за Envoy с общим CSRF/Origin-чеком; запись — расширенная `registry_writer` (без DELETE на реестре/заявках/аудите), `auth_owner` — только USAGE public + SELECT `agent_admins` + INSERT `agent_admin_audit_log`; append-only аудит; единый full `refresh_schema` + авто-постановка (ruling упрощения); MVP-гейт рёбер — валидация по снимку + CHECK `join_operator='='` (`ci_report.deferred=BL-026`); `granted_by/at` (BL-029); креды админа не в `.env.example` | Принято v1.0 |

Полный порядок чтения и матрица «вопрос → документ» — [arch-package.md](../arch-package.md).

## Как заводить новый ADR

1. Номер — следующий по порядку (ADR-015); файл — `ADR-0NN-краткое-имя.md` в этой папке.
2. Формат — как в принятых ADR-001…015 (секции §1–§6 + трассировка); [ADR-TEMPLATE.md](ADR-TEMPLATE.md) — структурный справочник.
3. Заголовки секций сохранять; подсказки-комментарии удалить перед принятием.
4. Изменение уже принятого ADR — **новая версия в том же файле** с датой (история версий — в поле «Статус»), не тихая правка.
5. Решение, меняющее модель данных, — синхронно обнови [diagrams/er-data-model.md](../diagrams/er-data-model.md); меняющее схемы/топологию — соответствующие диаграммы (тот же PR).
6. Добавь строку в реестр выше и в «Состав пакета» [arch-package.md](../arch-package.md).
> **S11013 (2026-12-19):** ADR-014 реализован как единственный runtime (V5 pipeline удалён); A/B батча 4 показал лучшее качество/стоимость V5 — revisit-триггер §5 сработал, решение владельца; тело ADR не переписывается.
> **S11016 (2026-12-19):** D-077/R-ON — безопасные дополнительные фильтры `JOIN ... ON` только по квалифицированным колонкам присоединяемой таблицы (ключевые пары/тип/порядок — из плана); ADR-005 v1.12, ADR-006 v1.16, security v2.23; промпт `reason`/описание `find_join_paths` (уровень A) — корневой скелет без CTE, согласованные фильтры, уточнения до SQL; `ADR-014 v1.3` (2026-12-20) — отказ на инъекцию/DDL-DML, лимит 2 раунда, `IS NOT NULL`.
> **S11019 (2026-12-20):** D-081/R1–R7 (BL-113) — якоря nullable-стороны left-ребра размещает код в ON своего JOIN (`Skeleton.on_predicates`; `skeleton_hash` не изменён), остальные — в WHERE; копия ON-якоря в WHERE при anti-join-маркере — hallucination; `find_join_paths` — аддитивный `on_predicates` на ребре; ADR-005 v1.13, ADR-006 v1.17, ADR-014 v1.4, security v2.24.
> **S11023 (2026-12-22):** D-083 — revisit-триггер ADR-014 §5 признан сработавшим; ruling владельца: остаёмся на ReAct/`milestone/target-arch`, V5/pipeline не возвращаем, гипотеза «сложная схема/сложные вопросы» вне скоупа. Принятое отклонение NFR-1: p95 30191 мс > 20 с на all-cheap dev-конфиге (D-082) при достигнутых порогах качества; ADR-014 v1.6, model-card v1.16, prd v1.21, пакет v1.19.
> **S11025 (2026-12-24):** ADR-015 — админ-контур (веб-админка): `platform_admin` (`agent_admins`), `/admin` + `/admin/*` + `/auth/admin/users*` за Envoy, расширение `registry_writer` (без DELETE), гранты `auth_owner` (USAGE public + SELECT `agent_admins` + INSERT `agent_admin_audit_log`), append-only аудит, единый full `refresh_schema` + авто-постановка (ruling упрощения), MVP-гейт рёбер (CHECK `join_operator='='`, `deferred: BL-026`), `granted_by/at` (BL-029), CSRF/Origin-чек; D-085.
