# S11001 — Split-инфраструктура и DSN

Этап: целевая линия, батч 1 — split-минимум (ветка батча `harness/split-minimum` от `milestone/target-arch`) | Владелец: агент | Зависимости: — (старт от `milestone/target-arch`) | Оценка: 1.0 | Статус: [ ] не начата
Фичи: — (батч 1 целевой линии; фича feat-101+ заводится при старте батча)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

Целевая линия `milestone/target-arch` стартует с V5-кода, где одна PostgreSQL (`postgres`) обслуживает и schema агента, и 7 бизнес-таблиц; `AGENT_RO_DSN` указывает в ту же БД. По ADR-013 v2 / ADR-014 §4.6.1 первая задача — минимальный split-контур: **control** (`postgres`, pgvector) и **business** (`business-postgres`, vanilla PostgreSQL 17), два независимых DSN, без `single`-ветвлений.

Скоуп этой сессии — только инфраструктура и конфигурация DSN:
1. В `docker-compose.yml` добавить сервис `business-postgres` (`postgres:17`, порт `127.0.0.1:${BUSINESS_POSTGRES_PORT:-5433}:5432`, healthcheck `pg_isready`, отдельный volume `business_pgdata`); control `postgres` остаётся с pgvector на 5432. Никаких `profiles: ["split"]` — split является единственной топологией.
2. `.env.example`: добавить `BUSINESS_POSTGRES_DB`, `BUSINESS_POSTGRES_USER`, `BUSINESS_POSTGRES_PASSWORD`, `BUSINESS_POSTGRES_PORT`, `BUSINESS_POSTGRES_DSN`; `AGENT_RO_DSN` направить на business (5433), control-каналы (`POSTGRES_DSN`, `AGENT_TRACE_DSN`, `AGENT_PLANNER_DSN`/производные, `AUTH_OWNER`/`AGENT_ANALYTICS` при наличии) — на control (5432). Пароли — только в `.env`/`.env.example` как примеры, реальный `.env` не коммитить.
3. `config/settings.py`: добавить поле `business_postgres_dsn: SecretStr` (DSN владельца/миграции business-БД) и валидацию split-карты: все control-каналы указывают на один endpoint (host, port, db), оба business-канала (`agent_ro_dsn`, `business_postgres_dsn`) — на один business-endpoint, control и business endpoint различаются. Ошибка конфигурации — `ValueError` на старте (fail-fast), без «тихого» выбора. В самом V5-коде уже есть `agent_ro_dsn`, `agent_trace_dsn`, свойства `agent_planner_dsn`/`agent_analytics_dsn`/`auth_owner_dsn` от `postgres_dsn` — сохранить их смысл, не собирать control DSN из business и наоборот.
4. Обновить тестовые фикстуры/тесты, которые создают `Settings` с одинаковым DSN: после split `POSTGRES_DSN` и `AGENT_RO_DSN` обязаны различаться; добавить тесты на fail-fast при совпадении и на разные control-каналы. Проверить, что `repr(Settings)` не раскрывает новые секреты.
5. `Makefile`: `infra-up` поднимает оба PostgreSQL (и проверяет readiness обоих), `infra-down` гасит оба; `infra-migrate` пока остаётся заглушкой/старым вызовом — две истории Alembic делает S11002. Не переносить `single-env.sh`, `.env.single`, `check-topologies`.

Сознательно НЕ делается:
- разделение Alembic-историй, роли/гранты, RLS, demo-сиды (S11002);
- ingest снимка схемы, `CatalogRevision`/freshness (S11003);
- `SourceCatalog`, connection registry, edge CI gate, `agent_ci_probe`, мультиисточники, `single`-топология — вне минимального контура (ADR-014 §4.6.1).

### Правила для исполнителя

1. Работать только на рабочей ветке батча `harness/split-minimum` от `milestone/target-arch`; `milestone/v5` и `milestone/mvp` не изменять и не мержить в них.
2. Секреты — только через `Settings`/`.env`; не печатать DSN/пароли в логах/ошибках/тестах, `.env` не коммитить.
3. Не менять бизнес-логику FSM/валидатора/планировщика; в этой сессии только infra/config/tests. Вводя новые имена env/полей, синхронизировать `.env.example`, `docker-compose.yml` и тесты.
4. Тесты без Docker должны оставаться зелёными; интегрированные проверки split-инфры — по возможности с реальными контейнерами, без реального LLM-шлюза.
5. Документы, в которых отражена конфигурация (`docs/ARCHITECTURE.md` — только если нужно, `progress.md` — в закрытии), обновлять в том же коммите/сессии; ADR задним числом не переписывать.

## Предусловия

- [ ] `git branch --show-current` → `harness/split-minimum` (или ветка сессии от `milestone/target-arch`), HEAD включает план и ADR-014/013
- [ ] `make check` зелёный (baseline целевой ветки; при первом запуске зафиксировать число passed)
- [ ] `.env` существует локально и не содержит секретов в git; `docker compose config` валиден (если Docker/переменные доступны)
- [ ] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: `business-postgres` в compose и `.env.example`

В `docker-compose.yml` добавить сервис `business-postgres` (образ `postgres:17`, отдельный volume, healthcheck, loopback-порт 5433 по умолчанию), пробросить business/control DSN в `x-app-env` для gateway-сервисов (`AGENT_RO_DSN` → business; `POSTGRES_DSN`/`AGENT_TRACE_DSN` → control), не ломая существующие профили `gateway`/`observability`/`observability-alerts`. В `.env.example` описать пары `BUSINESS_POSTGRES_*`, `BUSINESS_POSTGRES_DSN`, `AGENT_RO_DSN`; в `Makefile` обновить `infra-up`/`infra-down` для двух PostgreSQL.

**✅ Самопроверка:**

```bash
docker compose config --quiet   # exit 0 (локальный .env/переменные заданы)
uv run pytest -q src/tests/unit/test_compose_split.py   # passed
```

### Task 2: DSN/settings и fail-fast split-валидация

В `src/text_to_sql_agent/config/settings.py` добавить `business_postgres_dsn: SecretStr` (или эквивалентное явное поле) и валидатор endpoint'ов: control-каналы совпадают между собой; business-каналы (`agent_ro_dsn`, `business_postgres_dsn`) совпадают между собой; control ≠ business. Сохранить свойства производных DSN на control; обновить фикстуры/тесты, включая проверку утечки секретов в `repr`. Добавить unit-тесты на допустимую split-карту и отказ при совпадении/рассинхроне control-каналов.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_settings.py src/tests/unit/test_split_settings.py   # passed
uv run pytest -q src/tests/unit/test_container_wiring.py   # wiring не сломан
```

### Task 3: Проверка конфигурации на живой инфре (если Docker доступен)

Поднять split-инфру (`make infra-up`), убедиться, что control и business PostgreSQL запущены и healthy, `POSTGRES_DSN` подключается к control, `AGENT_RO_DSN`/`BUSINESS_POSTGRES_DSN` — к business; зафиксировать в отчёте команды и результат. Если Docker недоступен — зафиксировать skip и проверить compose-конфиг статически.

**✅ Самопроверка:**

```bash
make infra-up   # оба postgres healthy
make check      # EXIT=0
```

## Критерии приёмки

- [ ] В compose два PostgreSQL-сервиса (control `pgvector/pgvector:0.8.0-pg17` и business `postgres:17`), split — единственная топология; `single`-режимов нет.
- [ ] `BUSINESS_POSTGRES_DSN` и `AGENT_RO_DSN` указывают на business, control-каналы — на control; `.env.example` и `Makefile` синхронизированы.
- [ ] `Settings` fail-fast отвергает совпадение control/business endpoint'ов и рассинхрон control-каналов; секреты не попадают в repr/логи.
- [ ] `make check` зелёный; unit-тесты split-конфигурации и compose проходят; живой `make infra-up` (если Docker есть) поднимает оба сервиса.
- [ ] В отчёте зафиксированы изменения, результат проверок и явные skip (если инфра недоступна).

## Ловушки

1. В V5 `agent_planner_dsn`, `agent_analytics_dsn`, `auth_owner_dsn` собираются из `POSTGRES_DSN` свойствами — не перепутать их с business DSN; `AGENT_RO_DSN` должен идти на business, а не на control.
2. Многие существующие unit-тесты создают `Settings` с одинаковыми `POSTGRES_DSN`/`AGENT_RO_DSN`; после fail-fast валидатора они упадут — обновить фикстуры осознанно, не ослабляя валидатор.
3. В compose сервисы `agent-api`/`frontend`/`auth` получают env через `x-app-env`: не забыть business DSN для runtime-исполнителя и control DSN для прав/трейса; `host.docker.internal` не нужен — оба PostgreSQL в compose-сети.
4. Порт 5432 уже занят control-Postgres; business — 5433 и только `127.0.0.1` (security §5); не публиковать наружу.
5. Не тащить `scripts/single-env.sh`, `scripts/check-topologies.sh` и `DB_TOPOLOGY` из MVP: целевая линия их сознательно не имеет.
6. Гейты субагентов — механическая проверка, двухфазная (D-023/D-027): start-фаза кусает только стартованную сессию («◐ в работе»); end-фаза требует обе строки у закрываемой сессии. Не удаляйте раздел и не переименовывайте маркеры.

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
