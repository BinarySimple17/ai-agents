# S75 — BL-067 волна 1 (1.4): второй PG, split-профиль, обе топологии в тестах

Этап: V6 (выпускная) — волна 1 BL-067 | Владелец: агент | Зависимости: S74 | Оценка: 2,5 | Статус: ✅ 2026-12-06
Фичи: feat-036 — BL-067 волна 0+1: антисцепки, карта DSN, две истории Alembic, реестр источников, split-стенд; их dependencies уже в passing
Роль по фиче: продолжает feat-036 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Исполнитель — ИИ-агент. Четвёртый шаг волны 1 (порядок 1.1 → 1.3 → 1.2 → **1.4**): стенд и
тесты получают **split**-топологию. `single` остаётся дефолтом и сохраняет имена/семантику
команд; split — новый compose-профиль и новые цели. С этой сессии `make check` с поднятой
инфрой обязан гонять **обе топологии**, иначе single маскирует ослабление (риск 3 плана §6).

**Сознательно НЕ делается:** cutover и смена дефолта на `split` (S86); capability-check (S76);
снимок/каталог волны 2; удаление томов (`down -v` запрещён).

### Правила для исполнителя

1. Ветка — `feat-036-split-topology` от `feature/db-separate` (после S74); merge — в `feature/db-separate` (в `milestone/mvp` — только после полного завершения разделения, D-049); `milestone/v5` и `hw-*` не трогать.
2. `make infra-up`, `infra-migrate`, `infra-gateway-up`, `infra-obs-up` — имена и семантика
   **single** не меняются. Split — только `infra-split-up` / `infra-split-migrate` /
   `infra-split-down` (+ профиль compose).
3. Второй PG — **vanilla** `postgres:17` (без pgvector), порт `127.0.0.1:5433`, наружу не
   публикуется; control-PG остаётся с pgvector. Тома не удаляются.
4. `DB_TOPOLOGY` (S72) — единственный переключатель; различия — карта DSN (`agent_ro` →
   business в split), кодовые пути общие.
   **Перенесённое исключение из S72 (canon-check R5):** `x-app-env` собирает DSN
   подстановкой `${ROLE}_PASSWORD` в `postgresql://…` — с S72 это единственное место
   подстановки, оставленное до этой сессии; при 1.4 каждый DSN топологии — явная
   переменная, подстановка паролей из compose уходит.
5. ARCH-GATE — до кода: canon-check по security §2.1/§5, ADR-005 §4, c4-l2/l3, ADR-013 §4a;
   ruling — override-файл compose vs отдельные сервисы, состав split-джобы CI.

## Рулинги canon-check (ARCH-GATE S75, до кода)

Вердикт архитектора: **needs-decision** — 1 blocker (карта DSN не разводит читателей каталога
с control-PG: `PgColumnsCatalog`/`PgCatalogRevision` на planner-DSN в split читают control,
`*`-право падает fail-closed) + warnings. Рулинги приняты до первого код-коммита:

1. **R1 — канал каталога (blocker).** Новый опциональный `AGENT_CATALOG_DSN`
   (`Settings.agent_catalog_dsn: SecretStr = ""`): в `single` обязан быть пуст (иначе
   `ValueError`); в `split` обязателен, endpoint ≠ control, роль — `agent_planner` на
   business-PG (роль уже создаёт business-baseline). `PgColumnsCatalog` и
   `PgCatalogRevision` получают `agent_catalog_dsn or agent_planner_dsn`. Уникальность
   учёток в валидаторе — по ключу `(endpoint, account)`: одно имя роли на двух инстансах
   легально. Пин: split-тест-sentinel доказывает, что каталог и executor ходят на 5433.
2. **R2 — Q1: профиль `split` в базовом `docker-compose.yml`** (не override-файл: прецедент
   профилей, единые пины/healthcheck, нет дрейфа якорей между файлами). `business-postgres` —
   vanilla `postgres:17`, `container_name: hw-text2sql-business-postgres`, `127.0.0.1:5433`,
   собственный volume, healthcheck. Сеть `business` — только `business-postgres` + `agent-api`
   (auth в неё не входит); `agent-api` остаётся в default/telemetry. `infra-down` получает
   `--profile split`.
3. **R3 — Q2: split-проверка в CI — шаг существующей job `check`** (не отдельная job):
   `--profile split up -d --wait` + split-миграции + интеграционный subset под
   `DB_TOPOLOGY=split`; только `milestone/**` (D-035), оценка +0.5–1 мин.
4. **R4 — контейнерные DSN.** Подстановка паролей в `x-app-env` уходит: явные
   `*_CONTAINER_DSN` в `.env`/`.env.example`, compose передаёт их сервисам. Split-стенд
   работает от `.env.split` (генерирует `scripts/split-env.sh`, файл gitignored): host-DSN'ы
   с 5433 + container-DSN'ы на `business-postgres`; читается `--env-file .env.split` в
   split-целях и split-pytest.
5. **R5 — миграции split.** `scripts/migrate-split.sh`: control-история на `POSTGRES_DSN`
   (5432), business — на `BUSINESS_POSTGRES_DSN` (5433) через `ALEMBIC_DSN` и существующие
   ini. `db_migrate.migrate` fail-closed при `DB_TOPOLOGY=split` (не кладёт обе истории на
   один DSN). `infra-gateway-up` остаётся single; при split — fail-fast с подсказкой;
   новая `infra-split-gateway-up` (profile split+gateway, `.env.split`).
6. **R6 — `make check` vs `make check-topologies`.** `make check` остаётся `init.sh`
   (одна топология по env, дефолт single — быстрый гейт); критерий обеих топологий —
   `make check-topologies` (single up/migrate + pytest subset → split up/migrate + pytest
   subset, fail-closed, тома не удаляются). Формулировки plan §2.2/§5 и ADR-013 §4a.3
   правятся в этом же коммите.
7. **R7 — smoke.** `HW06_SMOKE_TOPOLOGY=single|split|both`, дефолт single; `both` —
   последовательный цикл (реальный LLM платный), split использует split-цели.
8. **R8 — канон в коммите с кодом.** ADR-013 §4a.1 (канал каталога), ADR-005 v1.11 (§4 —
   карта каналов и интроспекция data plane), ADR-003 §2/§4 (as-is-указатель на ADR-013),
   security §5 (сеть `business`, порт 5433), c4-l2/l3 (`business-postgres`), ARCHITECTURE,
   `.env.example`. ER не меняется (схемных правок нет).

## Предусловия

- [x] S74 закрыта: `grep -c '^| S74 |.*✅' solution/sessions.md` → `1`
- [x] `make check` зелёный; feat-036 в state=active; single-стенд работает (`make infra-up`, `make infra-migrate`)
- [x] Свободен порт `5433` (netstat пуст); Docker Desktop имеет ресурсы на второй PG (риск 6 плана §6)
- [x] Сессия СТАРТУЕТ: статус «◐ в работе» + ARCH-GATE резолвлен ДО кода

## Задачи

### Task 1: Compose split-профиль и цели

Добавить сервис `business-postgres` (vanilla `postgres:17`, `container_name:
hw-text2sql-business-postgres`, `127.0.0.1:5433:5432`, volume, healthcheck) в профиль `split`
(или override-файл `docker-compose.split.yml` — решение canon-check). В split `agent_ro` и
бизнес-каналы указывают на business-PG; control-каналы (planner/trace/analytics/owner) — на
control-PG. Цели `infra-split-up` (base + профиль `split`, `--wait`), `infra-split-migrate`
(control-история на 5432, business — на 5433), `infra-split-down`; `infra-down` гасит и split-профиль.

**✅ Самопроверка:**

```bash
docker compose --profile split config -q                         # валидный compose
grep -n "business-postgres\|5433" docker-compose*.yml
make infra-split-up && make infra-split-migrate                  # обе истории на разных PG
docker ps --format '{{.Names}}' | grep business-postgres
```

---

### Task 2: Тесты обеих топологий

`src/tests/conftest.py`: проба **каждой** БД (5432 и 5433); фикстура топологии из `DB_TOPOLOGY`
(или env теста); split-тесты не скипаются молча — при выбранном split и отсутствии 5433 это
FAIL с понятной причиной. Интеграционный набор (схема, права/каталог, executor, capability —
S76) исполняется в single и split. Добавить `scripts/check-topologies.sh` + цель
`make check-topologies`: single (up/migrate/pytest) → split (up/migrate/pytest), тома не удаляются,
итог fail-closed; цель — критерий feat-036.

**✅ Самопроверка:**

```bash
make check-topologies                                             # exit 0, обе топологии
grep -n "check-topologies" Makefile
uv run pytest src/tests/integration/test_infra_schema.py src/tests/integration/test_execute_sql.py -q
```

---

### Task 3: CI, smoke и канон

CI `.github/workflows/ci.yml` (только `milestone/**`): второй PG-сервис и второй шаг миграций
(business на 5433), split-джоба/шаг — стоимость в минутах учесть (риск 12 плана §6).
`scripts/hw06-smoke.sh`: режим обеих топологий (single по умолчанию; `HW06_SMOKE_TOPOLOGIES=both`
или цикл — решение canon-check) — L3 остаётся вне CI. Канон: security §2.1/§5 (второй PG,
изоляция), c4-l2/l3 (business-postgres, сеть), ADR-005 §4 (DSN-карта), `docs/ARCHITECTURE.md`.
Отчёт, REVIEW-GATE, продолжение.

**✅ Самопроверка:**

```bash
grep -n "5433\|business" .github/workflows/ci.yml
bash -n scripts/hw06-smoke.sh scripts/check-topologies.sh
./init.sh                                                        # exit 0
make hw06-smoke                                                  # single зелёный (L3, реальный LLM)
```

## Критерии приёмки

- [x] `make infra-split-up`/`infra-split-migrate` поднимают второй PG (5433) и применяют обе истории
- [x] `single`-цели сохранили имена/семантику; дефолт `DB_TOPOLOGY=single` не изменён
- [x] `make check-topologies` зелёный: оба набора интеграционных тестов, split не скипается молча
- [x] CI содержит split-шаг только для `milestone/**`; минуты учтены
- [x] `make hw06-smoke` работает в обеих топологиях (L3, вне CI)
- [x] `infra-down` гасит split-профиль; тома не удаляются
- [x] Канон (security/c4-l2/l3/ADR-005/ARCHITECTURE) синхронен; `hw-06/**` не изменён; `./init.sh` зелёный
- [x] Фича передана: feat-036 остаётся `active` с allowlist, продолжение в `progress.md`

## Ловушки

1. **Порт/том на Windows:** второй PG на 5433 с отдельным volume; `container_name` уникален, иначе `docker compose` клонирует имена.
2. **Vanilla PG без pgvector:** business-история не должна тащить `EXTENSION vector`; control-история — только на control-PG.
3. **Демо-данные не дублируются:** бизнес-сид — в business-истории; control-сиды — в control; повторный `infra-split-migrate` — no-op.
4. **Молчаливый скип split-тестов** — зелёный `make check` без 5433 скрывает регрессию; выбранный split без БД = FAIL.
5. **`infra-down` без профиля split** оставит второй контейнер висеть — добавить профиль в down-цель.
6. **CI-минуты:** split — только `milestone/**` (D-035); не добавлять в рабочие ветки.
7. **Смена `agent_ro` на business** в split-конфиге: executor тогда видит только бизнес-таблицы; planner/trace/analytics остаются на control — не перепутать карту.
8. **`down -v` запрещён** — при отладке не удалять тома (D-048/план §2.2).

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision (architect canon-check, 2026-12-06) → рулинги R1–R8 приняты до кода: канал каталога `AGENT_CATALOG_DSN` (R1), профиль `split` в базовом compose + сеть `business` (R2), split-шаг CI (R3), контейнерные DSN/`.env.split` (R4), split-миграции и fail-closed `db_migrate` (R5), `check-topologies` как критерий обеих топологий (R6), режимы smoke (R7), синк канона в коммите с кодом (R8). Findings закрываются реализацией R1–R8.
- REVIEW-GATE: ✅ Ready to merge: Yes, 0C/0I/6M (scoped re-review после фикс-волны) — 1738f90..53e6abb; первые 2 Important закрыты фиксами (split-роли по плоскостям + unit-пин, AGENTS-гейт), Minor 1–5 закрыты, остаток → BL-096

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1 (split-стенд и карта DSN):** профиль `split` в базовом compose — `business-postgres`
    (vanilla `postgres:17`, `127.0.0.1:5433`, том `business_pgdata`, healthcheck), отдельная сеть
    `hw-text2sql-business` (только business-PG и agent-api); `infra-split-up` / `infra-split-migrate`
    / `infra-split-down` / `infra-split-gateway-up`; `infra-down` гасит split-профиль. Подстановка
    паролей в `x-app-env` убрана — явные `*_CONTAINER_DSN` (`.env`/`.env.example`), split-окружение —
    `.env.split` (`scripts/split-env.sh`, gitignored); миграции split — `scripts/migrate-split.sh`
    (control→5432, business→5433 owner), `apps.db_migrate.migrate` fail-closed при `DB_TOPOLOGY=split`.
    R1: канал `AGENT_CATALOG_DSN` в Settings (single — пусто/fallback planner, split — обязателен,
    тот же data endpoint), `PgCatalogRevision` — двухшаговая проба (скоуп `agent_data_sources` на
    control, колонки на data-канале), `PgColumnsCatalog` — канал каталога. Живой прогон:
    `make infra-split-up` + `make infra-split-migrate` — оба head на разных инстансах.
  - **Task 2 (обе топологии в тестах):** conftest пробует обе БД (split без 5433 — FAIL, не skip);
    интеграционный subset (`test_infra_schema`, `test_resolve_access`, `test_execute_sql`,
    `test_source_registry`, `test_catalog_revision`) — topology-aware (control/business admin-коннекты,
    RLS/демо на business, каталог на `AGENT_CATALOG_DSN`, ревизия с двумя DSN, query_trace в split —
    SEMANTICS); sentinel разделения — `system_identifier` кластеров (остатки бизнес-таблиц на
    переходном control-томе — штатны); `make check-topologies` — single→split, fail-closed.
  - **Task 3 (CI/смок/канон):** CI — split-шаг в существующей job (только `milestone/**`);
    `hw06-smoke.sh` — `HW06_SMOKE_TOPOLOGY=single|split|both`; синк канона — ADR-013 v1.2,
    ADR-005 v1.11, ADR-003 v2.3, security §5, c4-l2, ARCHITECTURE, план §2.2/§5, `.env.example`.
  - **Evidence:** коммиты `e78e788` + review fixes `53e6abb`; `./init.sh` EXIT=0 — 1499 passed, 2 skipped; `make check-topologies` EXIT=0
    (single 74 passed + 1 split-only skip, split 75 passed); `make hw06-smoke` PASS в single
    (outcome=done, `query_trace` ok) и split (то же через business-PG); `docker compose config -q`
    и `--profile split config -q` — OK; контракты импортов 10/0.
- Отклонения от плана:
  - **Ревизия каталога — двухшаговая, а не «канал + один SQL»:** `PgCatalogRevision` читал
    `agent_data_sources` (control) и `information_schema.columns` (data) одним запросом; в split
    это разные инстансы. Разведено на две пробы (скоуп control → колонки data), инвариант R5
    «хэш и каталог из одного списка таблиц» сохранён.
  - **Sentinel разделения — `system_identifier`, не отсутствие таблиц:** переходный control-том
    работал в single и хранит бизнес-таблицы; жёсткое «их нет» ложно. Sentinel теперь доказывает
    разные кластеры.
  - **`make check` не удваивается:** критерий обеих топологий — `make check-topologies` (R6);
    формулировки плана §2.2/§5 и ADR-013 §4a.3 исправлены, а не расширен init.sh.
- Ревью (code-reviewer, `1738f90..e78e788`): **With fixes** — 0C/2I/8M.
  Important закрыты фикс-волной: (I-1) split-нога `test_auth_schema_closed_to_agent_roles`
  больше не опирается на остатки single-ролей — в split проверяются только роли
  control-плоскости, `agent_ro` проверяется на business (`auth`-схемы там нет);
  добавлен unit-пин раскладки ролей по baseline-файлам (`test_role_planes.py`);
  (I-2) AGENTS.md — Verification Commands/CI/DoD знают `make check-topologies`.
  Minor закрыты: порт split-env из `BUSINESS_POSTGRES_PORT` + валидация канала
  каталога/бизнес-DSN, `infra-up --wait` (гонка старта), `PgColumnsCatalog` →
  `catalog_dsn`, гард `infra-gateway-up` читает `.env`, chmod +x новых скриптов,
  trailing space. Не закрыты (BL-096): отступы тела `run_checks` (heredoc-риск),
  минимизация `x-app-env` двери. Scoped re-review: **Yes 0C/0I/6M** (диапазон
  `1738f90..53e6abb`); Minor 1–5 (комментарий/единый источник списка ролей,
  симметрия guard'ов split-env, `${DATA_PORT}` в сообщении, docstring
  composition) закрыты, п.6 — этот отчёт.
- Перенесено в другие сессии:
  - S76 — 1.5 capability-check источника с честным статусом в трейсе (план §4).
  - CI split-шаг в рантайме не исполнялся: CI триггерится только `milestone/**`; локальный
    эквивалент — `make check-topologies` (зелёный). Прогон случится при пуше milestone-ветки.
