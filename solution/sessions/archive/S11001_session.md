# S11001 — Split-инфраструктура и DSN

Этап: целевая линия, батч 1 — split-минимум (ветка батча `harness/split-minimum` от `milestone/target-arch`) | Владелец: агент | Зависимости: — (старт от `milestone/target-arch`) | Оценка: 1.0 | Статус: ✅ 2026-12-18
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
5. Документы, в которых отражена конфигурация (текущая топология/порты/DSN-каналы: `docs/ARCHITECTURE.md`, `docs/security.md` §2.2, `solution/sessions/S00_session.md`, указатели диаграмм/ADR-003), обновлять в том же коммите; историю ADR не переписывать — только явный статус-указатель «реализуется с S11001 по ADR-013 v2»; ER-модель и две истории Alembic — S11002.

## Предусловия

- [x] `git branch --show-current` → `harness/split-minimum` (или ветка сессии от `milestone/target-arch`), HEAD включает план и ADR-014/013
- [x] `make check` зелёный (baseline целевой ветки: 1372 passed, 142 skipped)
- [x] `.env` существует локально и не содержит секретов в git; `docker compose config` валиден (`--quiet` exit 0)
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ needs-decision → rulings зафиксированы)

## Задачи

### Task 1: `business-postgres` в compose и `.env.example`

В `docker-compose.yml` добавить сервис `business-postgres` (образ `postgres:17`, отдельный volume, healthcheck, loopback-порт 5433 по умолчанию), пробросить business/control DSN в `x-app-env` для gateway-сервисов (`AGENT_RO_DSN` и `BUSINESS_POSTGRES_DSN` → `business-postgres:5432`, `POSTGRES_DSN`/`AGENT_TRACE_DSN` → `postgres:5432`), не ломая существующие профили `gateway`/`observability`/`observability-alerts`. `.env.example` дополняется парами `BUSINESS_POSTGRES_*` и `BUSINESS_POSTGRES_DSN`; `AGENT_RO_DSN` переводится на business, control-каналы — на control. В `Makefile` обновить `infra-up`/`infra-down` для двух PostgreSQL.

**✅ Самопроверка:**

```bash
docker compose config --quiet   # exit 0 (локальный .env/переменные заданы)
uv run pytest -q src/tests/unit/test_compose_split.py   # passed
```

### Task 2: DSN/settings и fail-fast split-валидация

В `src/text_to_sql_agent/config/settings.py` добавить обязательное поле `business_postgres_dsn: SecretStr` (DSN владельца/миграции business-БД) и валидатор split-карты: внутри control-каналов (`postgres_dsn`, `agent_trace_dsn`) endpoint совпадает; внутри business-каналов (`agent_ro_dsn`, `business_postgres_dsn`) endpoint совпадает; ключ межплоскостного различия — `(host, port)` (один кластер с разными db = де-факто single → отказ), плюс контроль пары `(host, port, db)` внутри плоскости. Ошибка конфигурации — `ValueError` на старте (fail-fast), без «тихого» выбора; сообщения ошибок содержат только имена полей, без DSN/пароля. В самом V5-коде уже есть `agent_ro_dsn`, `agent_trace_dsn`, свойства `agent_planner_dsn`/`agent_analytics_dsn`/`auth_owner_dsn` от `postgres_dsn` — сохранить их смысл, не собирать control DSN из business и наоборот.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_settings.py src/tests/unit/test_split_settings.py   # passed
uv run pytest -q src/tests/unit/test_container_wiring.py   # wiring не сломан
```

### Task 3: Проверка конфигурации на живой инфре (если Docker доступен)

Поднять split-инфру (`make infra-up`), убедиться, что control и business PostgreSQL запущены и healthy; проверить подключение владельцев: `POSTGRES_DSN` → control-БД (`agent`), `BUSINESS_POSTGRES_DSN` → business-БД (`business`). Роль `agent_ro` и бизнес-схема в business появляются только в S11002, поэтому `/readyz` и бизнес-SQL в этой сессии не проверяются (by design). Завершить проверку `make infra-down` (чтобы baseline S11002 и `make check` без инфры оставались зелёными). Если Docker недоступен — зафиксировать skip и проверить compose-конфиг статически.

**✅ Самопроверка:**

```bash
make infra-up   # оба postgres healthy
# psycopg-проба владельцев: control POSTGRES_DSN → SELECT 1; business BUSINESS_POSTGRES_DSN → SELECT 1
make infra-down
make check      # EXIT=0 при погашенной инфре
```

## Критерии приёмки

- [x] В compose два PostgreSQL-сервиса (control `pgvector/pgvector:0.8.0-pg17` и business `postgres:17`), split — единственная топология; `single`-режимов нет.
- [x] `BUSINESS_POSTGRES_DSN` и `AGENT_RO_DSN` указывают на business, control-каналы — на control; `.env.example` и `Makefile` синхронизированы.
- [x] `Settings` fail-fast отвергает совпадение control/business endpoint'ов и рассинхрон control-каналов; секреты не попадают в repr/логи.
- [x] `make check` зелёный при погашенной инфре (1384 passed, 142 skipped); unit-тесты split-конфигурации и compose проходят; живой `make infra-up` поднял оба сервиса (Healthy) и пустил владельцев control/business; `AGENT_RO_DSN`/`/readyz`/бизнес-SQL с инфрой — критерии S11002.
- [x] В отчёте зафиксированы изменения, результат проверок и явные skip (инфра поднималась; live-прогон выполнен, skip нет).

## Ловушки

1. В V5 `agent_planner_dsn`, `agent_analytics_dsn`, `auth_owner_dsn` собираются из `POSTGRES_DSN` свойствами — не перепутать их с business DSN; `AGENT_RO_DSN` должен идти на business, а не на control.
2. Многие существующие unit-тесты создают `Settings` с одинаковыми `POSTGRES_DSN`/`AGENT_RO_DSN`; после fail-fast валидатора они упадут — обновить фикстуры осознанно, не ослабляя валидатор.
3. В compose сервисы `agent-api`/`frontend`/`auth` получают env через `x-app-env`: не забыть business DSN для runtime-исполнителя и control DSN для прав/трейса; `host.docker.internal` не нужен — оба PostgreSQL в compose-сети.
4. Порт 5432 уже занят control-Postgres; business — 5433 и только `127.0.0.1` (security §5); не публиковать наружу.
5. Не тащить `scripts/single-env.sh`, `scripts/check-topologies.sh` и `DB_TOPOLOGY` из MVP: целевая линия их сознательно не имеет.
6. Гейты субагентов — механическая проверка, двухфазная (D-023/D-027): start-фаза кусает только стартованную сессию («◐ в работе»); end-фаза требует обе строки у закрываемой сессии. Не удаляйте раздел и не переименовывайте маркеры.
7. Между S11001 и S11002 стенд не исполняет бизнес-SQL by design: роль `agent_ro` и бизнес-схема в business-БД создаются миграцией S11002; `make check` с поднятой инфрой до S11002 закономерно красный — не ослаблять валидатор и не создавать роли вне миграций.
8. `business_postgres_dsn` обязателен в `x-app-env` наравне с `POSTGRES_DSN` (иначе gateway-профиль падает на `load_settings`); секрет — строка в таблице `docs/security.md`; в тестах сообщение валидатора не должно содержать пароль.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision → rulings: Task3 live = оба pg_isready + владельцы control/business, make check с погашенной инфрой, AGENT_RO/readyz/бизнес-SQL — S11002; business_postgres_dsn required + x-app-env + security.md; endpoint-ключ host:port + db внутри плоскости; same-commit docs sync; architect canon-check S11001 2026-12-18
- REVIEW-GATE: ✅ With fixes → Important-1 (дубли .env.example) исправлен + тест-детектор дублей, malformed-DSN тесты; 0a14462..7528013; Minor → BL-100

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Task 1: compose `business-postgres` (`postgres:17`, `127.0.0.1:${BUSINESS_POSTGRES_PORT:-5433}:5432`, volume `business_pgdata`, healthcheck) + control `postgres` 5432; `x-app-env` разводит control/business DSN (`BUSINESS_POSTGRES_DSN` required); `.env.example` обновлён (без дублей ключей); `Makefile infra-up` — `--wait` + `pg_isready` обоих PostgreSQL. Коммит db7a37a (+7528013).
  - Task 2: `Settings.business_postgres_dsn: SecretStr` (required) + `_validate_split_dsn_map`/`_dsn_endpoint`: endpoint внутри плоскости `(host, port, db)`, разные `host:port` между control/business, ошибки без DSN/пароля; производные DSN остались на control. Обновлены 14 фикстур/тестов Settings + интеграционные `_dsn`; добавлены `test_split_settings.py` (10 тестов), `test_compose_split.py` (5 тестов). `make check`: 1387 passed, 142 skipped.
  - Task 3: живой `make infra-up` → control/business/neo4j/valkey Healthy, `docker compose port` 127.0.0.1:5432 и :5433; psycopg-проба владельцев: control `db=agent, port=5432`, business `db=business, port=5433`; `agent_ro` ожидаемо не готов (OperationalError — S11002); `make infra-down` выполнен.
  - Docs sync (same commit): ARCHITECTURE, security §2.2/§4, S00 fixed ports, ADR-003 указатель, ADR README, c4-l2/l3.
  - Ревью `code-reviewer` (0a14462..7528013): Critical 0; Important 1 исправлен (дубли `.env.example` + проверка дублей в тесте); Minor → BL-100.
- Отклонения от плана:
  - Task 3 скорректирована ruling'ом ARCH-GATE: живая проверка ограничена готовностью обоих PostgreSQL и коннектами владельцев, `make check` — с погашенной инфрой; коннект `AGENT_RO_DSN`, `/readyz`, бизнес-SQL с инфрой перенесены в критерии S11002 (роль/схема бизнеса создаются миграцией S11002).
  - Синхронизация доков расширена на S00/security/ADR-003-указатель/c4-l2/l3 по ruling'у ARCH-GATE (same-commit, история ADR не переписывалась).
  - `test_query_trace_writer` fail-open переведён с недоступного порта на неверный пароль control-endpoint: split-валидатор запрещает другой endpoint у trace-канала; ветка fail-open сохранена.
  - Удалён пре-существующий дубликат `NEO4J_PASSWORD` в `.env.example` — иначе регрессионный тест на дубли ключей не проходит.
- Перенесено в другие сессии:
  - S11002: `agent_ro`/бизнес-схема/RLS/роли, две истории Alembic, `scripts/migrate.sh`/`make infra-migrate`, second-lock, `/readyz` и `make check` с поднятой инфрой, адаптация legacy integration-тестов под две БД.
  - BL-100 (`solution/backlog/BL-100-s11001-review-minors.md`): Minor ревью — conftest probe второго endpoint, нормализация loopback-алиасов в DSN-валидаторе, значения `pg_isready` из `.env` в Makefile.
