# ADR — Architecture Decision Records

Индекс архитектурных решений проекта. Формат — по практике ADR (Michael Nygard), правила — по образцу [walkinglabs/learn-harness-engineering](https://github.com/walkinglabs/learn-harness-engineering).

- **Что сюда попадает:** значимые архитектурные решения — выбор технологий, модели данных, границы сервисов, протоколы безопасности. Один ADR = одно решение.
- **Что НЕ сюда:** оперативные решения сессий (журнал [DECISIONS.md](../../DECISIONS.md) в корне) и факты (они — в [ARCHITECTURE.md](../ARCHITECTURE.md) и [docs/diagrams/](../diagrams/)).

Формат принятых ADR-001…013 (следующий номер — 014): шапка → §1 Контекст → §2 Сравнение по осям → §3 Варианты →
§4 Решение → §5 Последствия (+/−, revisit triggers) → §6 Ссылки → трассировка.
[ADR-TEMPLATE.md](ADR-TEMPLATE.md) — справочник структуры нового ADR; правила жизни — ниже.

## Реестр

| ADR | Решение | Статус |
|---|---|---|
| [ADR-001](ADR-001-build-vs-buy.md) | Своё на LangGraph vs готовое Text-to-SQL (Vanna/LangChain/LlamaIndex) | Принято v1.0 |
| [ADR-002](ADR-002-fsm-on-code.md) | Оркестрация: workflow-скелет (FSM на коде) с агентным ядром; два уровня предохранителей (per-node M1 + recursion_limit); единый рубеж — ребро FSM (тул-контур удалён — BL-048/D-041); перепланирование `diagnose_error → plan_joins` (S34) | Принято v1.8 |
| [ADR-003](ADR-003-single-postgres.md) | Хранилища: PostgreSQL (pgvector) + Neo4j (граф); PG — истина, граф — производный снапшот реестра, хранилище заменяемо за find_join_paths() (разделение БД: топология принята — [ADR-013](ADR-013-db-separation.md), реализация после ДЗ-06) | Принято v2.1 |
| [ADR-004](ADR-004-query-decomposition.md) | Декомпозиция тяжёлых запросов (T1 — основной путь; T2 → async/matview/approximate; key-set без LIMIT, кап 50 000; на стенде — заглушка, feat-017) | Принято v1.4 |
| [ADR-005](ADR-005-rbac-as-data.md) | Права как данные (настройки в БД), рубежи 1–5 (AST+скелет, deny-list схем, ACL колонок соединения, БД: RLS), AuthProvider; cookie `auth_token` — приоритетный источник identity (S54); на внешнем источнике рубеж 5 — частичный, компенсация — onboarding-kit + capability-check (S76) | Принято v1.13 |
| [ADR-006](ADR-006-relationship-semantics.md) | Реестр связей — единственный SoT: контракт ребра R1, жизненный цикл draft → CI → active, graph_version, заявки; инвариант — явные JOIN рёбра плана, вложенные тела — ACL + «таблицы ⊆ план» (BL-051(a)); join_operator='=' — контракт v1 (BL-050(c)); CI-гейт и активация реализованы (S83–S84), BL-026 закрыт (S85); FK-кандидаты — отдельная очередь `agent_fk_candidates` (S79), evidence-режим `--fk-candidates` реализован (S90/BL-105) | Принято v1.19 |
| [ADR-007](ADR-007-model-cascade.md) | Intent-Based Routing: узел → навык → модель (cheap/mid/strong), политика ретраев M1 (D-016), cap 8 вызовов (S33), экономика — фикс. снимок 18.11.2026 | Принято v1.4 |
| [ADR-008](ADR-008-structured-output.md) | Валидные структурированные выходы: constrained decoding + тул-based enforcement | Принято v1.0 |
| [ADR-009](ADR-009-semantic-cache.md) | Кэш вопросов (точное совпадение): scope в ключе, сверка допущений на hit, позиция после clarify | Принято v1.2 |
| [ADR-010](ADR-010-observability-stack.md) | Live-наблюдаемость: OTel SDK → Jaeger + Prometheus (/metrics — `agent-api:8000` по сети `telemetry`) → Grafana (+Alertmanager); OTLP/HTTP, sink событий, compose-профили; Loki + Alloy — централизованные логи, `trace_id` ↔ Jaeger, дашборд `app-logs` (v1.6/S68) | Принято v1.6 |
| [ADR-011](ADR-011-external-sap-datasource.md) | Внешний источник SAP: OAuth за AuthProvider; QuerySpec → ABAP-ручка строит Open SQL | Принято v1.2 |
| [ADR-012](ADR-012-topology-entry-sync-api.md) | Топология входа: V5 — синхронный `agent-api` (SSE) + frontend (NiceGUI) + auth + Envoy как единственная дверь (S54; прокси `/api/*` снят) как этап; очередь с воркерами — целевая по триггерам роста; local-first | Принято v1.3 |
| [ADR-013](ADR-013-db-separation.md) | Разделение control plane / data plane: топология двух БД принята (рулинги R1–R11 research S44 — решение владельца 2026-12-01); реализация волнам 0–1 (S70–S76: карта DSN, две истории Alembic, реестр, split-стенд, capability-check) примыкает; волна 2 — снимок каталога источника (S77, `ctrl_0003/0004`, §4a.3), интроспекция и GRANT-дрейф (S78, §4a.4), ingest и очередь FK-кандидатов (S79, `ctrl_0005`, §4a.5); волна 3 — CI-гейт рёбер и активация `draft → active` (S83–S85, §4a.9–§4a.11) закрыта, BL-026/BL-050(c) закрыты; cutover `DB_TOPOLOGY=split` — S86; S89 — точность DDL-снимка (`ctrl_0009/0010`, §4a.13); S90 — evidence FK-кандидатов и политика подавления комментариев (`ctrl_0011/0012`, §4a.14); §4a — переходный режим и cutover | Принято v1.17 |

Полный порядок чтения и матрица «вопрос → документ» — [arch-package.md](../arch-package.md).

## Как заводить новый ADR

1. Номер — следующий по порядку (ADR-014); файл — `ADR-0NN-краткое-имя.md` в этой папке.
2. Формат — как в принятых ADR-001…013 (секции §1–§6 + трассировка); [ADR-TEMPLATE.md](ADR-TEMPLATE.md) — структурный справочник.
3. Заголовки секций сохранять; подсказки-комментарии удалить перед принятием.
4. Изменение уже принятого ADR — **новая версия в том же файле** с датой (история версий — в поле «Статус»), не тихая правка.
5. Решение, меняющее модель данных, — синхронно обнови [diagrams/er-data-model.md](../diagrams/er-data-model.md); меняющее схемы/топологию — соответствующие диаграммы (тот же PR).
6. Добавь строку в реестр выше и в «Состав пакета» [arch-package.md](../arch-package.md).
