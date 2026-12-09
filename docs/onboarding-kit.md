# Onboarding-kit внешней БД: контракт подключения и capability-check

**Статус:** спецификация (S35, 2026-12-02; рамка §10.1 `solution/research/db-separation.md`,
R7; ADR-013 §4.4/§5). **Проба реализована S76/BL-067 1.5** — `PgCapabilityProbe` +
`CapabilityMonitor` (декларативные проверки §2, события `capability.*`, гейт FAIL);
подключение внешних БД по ADR-011 остаётся волной 2 (ADR-013 §5 Compliance).

Рубеж 5 (ADR-005 §4) на чужой БД не переносится «по умолчанию»: у неё нет наших
GRANT-ов, миграций и RLS-политик. Контракт ниже — минимум, который источник обязан
предоставить **до** первого прогона, и проба, которая на старте честно говорит,
что заявлено и что реально работает.

## 1. Контракт источника (что обязана предоставить внешняя БД)

| Свойство | Требование | Почему |
|---|---|---|
| Роль доступа | отдельная роль `agent_ro` источника (LOGIN, NOSUPERUSER, NOINHERIT, **не** BYPASSRLS/CREATEDB/CREATEROLE/REPLICATION) | общий аккаунт размывает границу прав и аудит; суперпользователь/BYPASSRLS делает RLS и read-only декоративными |
| Роль CI-проб | отдельная read-only роль `agent_ci_probe` того же data plane (свой DSN `AGENT_CI_DSN`): `GRANT SELECT` по allowlist, RLS-политика только этой роли | пробы активации рёбер читают данные вне пользовательского запроса; подмена `app.user_id` у `agent_ro` искажает аудит и даёт «тихие 0 строк» (ADR-013 §4a.9, S83) |
| Read-only | `default_transaction_read_only = on` на роль **и** `SET LOCAL transaction_read_only = on` в транзакции исполнителя; прав записи (INSERT/UPDATE/DELETE/TRUNCATE) у роли нет | роль-дефолт снимается сменой DSN/дрейфом конфигурации — второй замок не зависит от него (S45) |
| Таймаут | `statement_timeout` на роль (канон: 30 s) + `connect_timeout` канала | «чёрная дыра» не должна вешать прогон (правило 9) |
| Allowlist-гранты | `GRANT SELECT` **только** на таблицы/вьюхи из согласованного allowlist; иных читаемых отношений схемы мира нет | deny-by-default: невыданное не существует в мире агента |
| Список таблиц | allowlist фиксируется в onboarding-документе источника и передаётся агенту (`agent_data_sources`) | RLS/исполнитель строят границу по нему, а не по тексту SQL |
| RLS (если есть) | политики источника не должны молча расширять/сужать allowlist; отказ — видимый | «тихие 0 строк» нельзя отличить от «данных нет» без пробы |
| Схема исполнения | `current_schema()` = схема мира (`WORLD_SCHEMA`) | неквалифицированные имена SQL иначе резолвятся в чужой схеме |

Секреты (DSN/пароль роли источника) — только `.env`/Vault, в коде и логах их нет.

## 2. Capability-check: проба заявленных свойств на старте

Проба — код (не LLM), выполняется при старте источника и периодически (S76: один
синхронный прогон до приёма трафика + цикл `CAPABILITY_CHECK_INTERVAL_S`); результат —
один из **честных статусов** на каждое свойство. Отказ/неизвестность не маскируются
статусом «ок».

**С S76 пробы декларативные** (ADR-013 §4a.2, рулинги S76/R4–R7): периодика не
исполняет DML и `pg_sleep` — иначе каждый цикл писал бы ERROR в журнал источника и
спал ≥ 30 s, нарушая идемпотентность. Поведенческое доказательство прерывания SQL уже
есть в интеграционных тестах канала исполнения (`test_execute_sql.py`).

| Проверка | Как | PASS | FAIL / UNKNOWN |
|---|---|---|---|
| read-only (role default) | `current_setting('default_transaction_read_only')` на data-DSN | `on` | `off` → **FAIL** (дрейф role-default, S45) |
| права записи | `has_table_privilege`/`has_any_column_privilege` — INSERT/UPDATE/DELETE/TRUNCATE по allowlist | прав записи нет | любое право есть → **FAIL** |
| timeout | `pg_settings.statement_timeout` (без `pg_sleep`) | `0 < v ≤ 30 s` | `0` или `> 30 s` → **FAIL**; значение не читается → **UNKNOWN** |
| allowlist-гранты | `has_table_privilege(current_user, t, 'SELECT')` по allowlist + отношения схемы мира вне allowlist | ровно allowlist | недостающие → **FAIL**; лишние → **FAIL**; реестр недоступен → **UNKNOWN** |
| RLS на таблицах allowlist | `pg_class.relrowsecurity` + применимая PERMISSIVE-политика SELECT/ALL для роли/PUBLIC | включено на n/n и политика применима | включено без применимой политики (тихие 0 строк) → **FAIL**; 0/n → **UNKNOWN** «RLS не заявлен»; k/n → **UNKNOWN** |
| атрибуты роли | `pg_roles`: rolsuper/rolbypassrls/rolcreatedb/rolcreaterole/rolreplication | все false | любой true → **FAIL** |
| схема исполнения | `current_schema()` | = `WORLD_SCHEMA` | иначе → **FAIL** |

Правила статусов:

- **FAIL** обязательной проверки — исполнение не начинается: `/readyz` → 503 **и**
  отказ прогона фиксированным текстом S9 до слота/LLM/SQL на `/ask`, resume, CLI,
  `eval_run` (S76/R3); деталь — операторскому трейсу (`capability.fail`).
- **UNKNOWN** — свойство не проверяемо (нет прав на каталог/настройку, реестр
  недоступен) либо RLS не заявлен: прогон может идти, но статус честно попадает в
  трейс/аудит, а не превращается в «всё ок». Сбой самой пробы — UNKNOWN, он не валит
  ни процесс, ни прогон (fail-open наблюдаемости).
- RLS — единственная необязательная проверка: PASS/UNKNOWN не блокируют; FAIL
  (политики для роли нет) виден оператору, но гейт не включает (S76/R7).
- Проба идемпотентна и не оставляет следов: только чтение каталога/настроек.

## 3. DDL стенда и re-homing (R8)

Миграции стенда пишутся re-homing-совместимо: RLS-политики и права живут в
бизнес-истории Alembic отдельными файлами (0011 — S35), при разделении control/data
plane переезжают в бизнес-историю **без обнуления** (не «снести и создать»),
применённые миграции не правятся (D-028).

## 4. Граница скоупа

Контракт и статусы; проба реализована S76 (`infrastructure/persistence/pg_capability_probe.py`,
координатор — `composition/capability.py`). Подключение внешнего источника по ADR-011 —
волна 2 (после заморозки ДЗ-06, R6); до неё проба работает на демо-стенде (single/split) и
гейтит прогон при дрейфе. Per-user арбитр прав — опция источника, не дефолт (ADR-011:129-131).

## 5. Снимок каталога и свежесть (S77–S82, BL-067 2.1–2.8)

- **Что снимается:** метаданные источника (таблицы, колонки, типы **с typmod**,
  identity, ключи/FK, CHECK-предикаты, комментарии, гранты) и кураторские
  описания — бизнес-строк и PII нет. Запись — сервисным DSN,
  чтение runtime — под `agent_planner`, интроспекция ingest — под `agent_ro` (ADR-013 §4a.3–§4a.13).
- **Обязательный шаг эксплуатации:** после изменения схемы источника —
  `make ingest-source-catalog`, затем `make index-knowledge` (DDL-доки). Smoke выполняет
  ingest до прогона; без него путь ответа fail-closed.
- **Апгрейд S89/`ctrl_0009` (v1 → v2):** снимок теперь хранит typmod/identity/CHECK —
  hash-контракт расширен, ревизия стала `v2:`. **Старый v1-снимок после миграции
  даёт `revision_mismatch`/503 до `make ingest-source-catalog` + `make index-knowledge`** —
  это штатная процедура волны, а не сбой (D-028: строки старого снимка не
  переписываются; ADR-013 §4a.13 R2).
- **Свежесть:** снимок старше `SOURCE_SNAPSHOT_MAX_AGE_S` (24 ч; 10 мин–7 сут) или живая
  ревизия источника ≠ ревизии снимка → прогон отклоняется фиксированным текстом S9 /
  HTTP 503 `source_catalog_unavailable`; `/readyz` отдаёт `source_catalog`.
- **Неполный ingest:** блокирующие классы reconciliation («объявлено, но нет в
  снимке/источнике», «объявлено, но нет SELECT») оставляют текущим предыдущий `complete`
  и пишут служебную строку `incomplete`. Диагностика — `make reconcile-source-catalog`
  (read-only); её вывод — классы и счётчики, без строк бизнес-данных.
- **Восстановление:** после восстановления гранта/реестра успешный
  `make ingest-source-catalog` (в т.ч. no-op) разрешает служебные `incomplete`-строки;
  `/readyz` и гейт `/ask` перепроверяют блокирующий вердикт, но не чаще окна
  throttle (10 s, `PROBE_THROTTLE_S`): после ingest достаточно повторить запрос
  через несколько секунд — перезапуск `agent-api` не нужен (раньше — ждать цикл
  до 30 мин, ADR-013 §4a.8 R5; BL-104).
- **Политика комментариев (S90/BL-101):** если `COMMENT ON` источника упоминает
  таблицу вне allowlist, индексация падает fail-closed (guard
  `check_declared_references`). Точечное подавление — строка
  `agent_source_suppressions` (`ctrl_0012`): адрес таблица/колонка, `kind`,
  `content_sha256` **точного** текста комментария, `reason/decided_by`; владелец
  вставляет её data-миграцией/сервисным DSN. Политика подавляет только этот текст:
  комментарий источника изменился — совпадение снято, guard снова fail-closed.
  Пустая политика ничего не подавляет (default). `make index-knowledge` печатает
  число подавленных комментариев (аудит).
- **Роли:** отдельного ingest-пользователя нет; интроспекция идёт `agent_ro` (read-only
  метаданные), запись — сервисным DSN владельца. Права агентных ролей не расширяются.

## 6. CI-гейт активации рёбер и runbook (S83–S85, BL-067 3.1–3.4)

- **Роль проб:** `agent_ci_probe` (см. §1) — только `SELECT` по allowlist и RLS-политика
  этой роли; пробы не идут под `agent_ro` (иначе подмена `app.user_id` и «тихие 0 строк»).
  Канал — `AGENT_CI_DSN`; запись `ci_report` — сервисным DSN.
- **PII и стоимость:** пробы читают только ключевые колонки ребра; наружу — агрегаты
  (счётчики, доли, булевы), значения ключей не покидают источник и не пишутся в отчёт.
  `EDGE_CI_MAX_SCAN_ROWS`/`EDGE_CI_MAX_EDGES_PER_RUN` — cost-guard: выше предела прогон
  даёт `error`, а не «выборочный passing» (RISKS R-S7).
- **Активация:** только владелец под `REGISTRY_WRITER_DSN` — `make activate-edge EDGE=…`;
  ребро становится `active` только по `passing`-отчёту v1 (свежесть источника `ok`,
  текущий снимок, `join_operator='='`); `failing`/`error`/без отчёта — отказ, статус
  не меняется. Агент к реестру read-only.
- **Evidence FK-кандидатов (S90/BL-105):** `make edge-ci-gate FK_CANDIDATES=1` —
  пробы value-overlap/join-probe по open-кандидатам очереди (`agent_fk_candidates`),
  запись append-only `agent_fk_candidate_evidence` и ранжирование в отчёте.
  Статус кандидата/ребра не меняется; решение — владелец (принять/отклонить
  кандидата и при необходимости завести ребро). Повтор идемпотентен (`writes:
  unchanged`); предел — `EDGE_CI_MAX_CANDIDATES_PER_RUN`.
- **Runbook эксплуатации:** `make reconcile-source-catalog` (диагностика) →
  `make ingest-source-catalog` (снимок) → `make edge-ci-gate [EDGE=…]` (прогон проб) →
  `make activate-edge EDGE=…` (по passing) → `make sync-graph` (пересборка графа).
  Очередь FK-кандидатов — `make edge-ci-gate FK_CANDIDATES=1` до решения владельца.
  Пробы — офлайн-шаг, в пользовательском пути ответа их нет.

## 7. Топология после cutover S86: split-дефолт, co-located профиль, rollback

- **Дефолт** — `split` (`Settings.db_topology`, compose-fallback, `.env.example`).
  После обновления с pre-cutover ревизии сверьте свой untracked `.env` с
  `.env.example`: старый `DB_TOPOLOGY=single`/co-located DSN оставит стенд в
  single молча — перенесите в `.env` split-ключи (`DB_TOPOLOGY`, DSN) из шаблона
  (не перезаписывая файл целиком: локальные секреты) либо сознательно перейдите на
  co-located профиль (`.env.single`, ниже).
  `.env` — split-карта (`AGENT_RO_DSN`/`AGENT_CI_DSN` → `5433`,
  `*_CONTAINER_DSN` → `business-postgres`). Подъём: `make infra-split-up` →
  `make infra-split-migrate` → `make ingest-source-catalog` → `make infra-obs-up` →
  `make infra-split-gateway-up`.
- **Co-located профиль** (якоря ДЗ, однотопологический прогон): `bash scripts/single-env.sh`
  генерирует `.env.single` (все каналы → `5432`/`postgres`); дальше
  `ENV_FILE=.env.single make infra-up infra-migrate ingest-source-catalog`,
  `ENV_FILE=.env.single make infra-gateway-up`, `make hw06-smoke HW06_SMOKE_TOPOLOGY=single`.
- **Гейты:** `make check` — по env (дефолт split); `make check-topologies` — split →
  single, fail-closed; `make hw06-smoke` — `single|split|both` (дефолт split).
- **Rollback (без удаления томов, `down -v` запрещён, D-048):** вернуть
  `DB_TOPOLOGY=single` и co-located карту (`ENV_FILE=.env.single`), прогнать
  `make infra-migrate` (business-история на `5432` могла отставать), затем
  `make ingest-source-catalog`, `make infra-obs-up`, `make infra-gateway-up` и
  `make hw06-smoke HW06_SMOKE_TOPOLOGY=single`; business-PG погасить
  `make infra-split-down` (том `business_pgdata` сохраняется). Если снимок
  отстал — fail-closed `source_catalog_unavailable` до успешного ingest (гейт S82).
- **CI:** main job — split (профиль split, `infra-split-migrate`, ingest), затем шаг
  co-located профиля (`make check-topologies-single`); зелёный CI PR — условие
  реинтеграции в `milestone/mvp` (D-034: protection не платим, правило процедурное).
