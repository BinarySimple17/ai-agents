# Security-документация — Text-to-SQL Agent

- **Статус:** Принято v2.16 (2026-12-09 — S90/BL-105/101: §2.1 — evidence очереди FK-кандидатов (`--fk-candidates`): пробы тем же каналом `agent_ci_probe`, запись — append-only `agent_fk_candidate_evidence` сервисным DSN, агентным ролям грантов нет, статус кандидата/ребра не меняется; политика подавления source-комментариев `agent_source_suppressions` — control-таблица, адрес + `content_sha256`-пин, default fail-closed, грантов агентным ролям нет, guard `check_declared_references` не ослабляется; ADR-013 §4a.14). v2.15 (2026-12-09 — S89/BL-100/098: §2.1 — снимок каталога хранит typmod/identity/CHECK-предикат (`ctrl_0009`, `definition` только `contype='c'`); CHECK — недоверенный текст источника в промпте/индексе: границы прав/allowlist не расширяются, guard `check_declared_references` остаётся fail-closed; ревизия снимка `v2:`, старый v1 — `revision_mismatch`/503; ADR-013 §4a.13). v2.14 (2026-12-08 — S84/BL-067 3.2–3.3: §2.1 — канал владельца реестра `REGISTRY_WRITER_DSN` и активация рёбер: SECURITY DEFINER `agent_activate_edge(edge_id)` (`EXECUTE` только `registry_writer`, `PUBLIC` отозван, `search_path` — только `pg_catalog`, харденинг `ctrl_0008`), DB-гейт `ctrl_0007` (CHECK оператора, триггер INSERT/UPDATE в `active`, запрет подмены `ci_report` не владельцем, правка проверяемых колонок active-ребра — только с понижением в `draft`); канал не передаётся в runtime/контейнеры; ADR-013 §4a.10). v2.13 (2026-12-08 — S83/BL-067 3.1: §2.1 — отдельная read-only роль CI-проб `agent_ci_probe` (`biz_0003`): свой канал `AGENT_CI_DSN`, `GRANT SELECT` по allowlist, RLS-политика `agent_ci_allowed_tables`; `agent_ro` для проб не используется (чужой `app.user_id` искажает аудит); пробы — агрегаты на источнике, cost-guard, без PII-значений; §3 — строка CI-проб; ADR-013 §4a.9). v2.12 (2026-12-07 — S82/BL-067 2.7–2.8: §2.1 — reconciliation «объявлено/физика/гранты» по метаданным и правам под `agent_ro`, без бизнес-строк/PII; гейт свежести снимка (возраст + живая ревизия) в composition до слота/LLM/SQL; блокирующие классы → служебный снимок `incomplete`, отказ фиксированным текстом S9 и HTTP 503 `source_catalog_unavailable`; порог `SOURCE_SNAPSHOT_MAX_AGE_S` — 24 ч, границы 10 мин–7 сут; ADR-013 §4a.8). v2.11 (2026-12-07 — S81/BL-067 2.6: §2.1 — runtime-каталог читает снимок control plane (`SnapshotCatalogCache`, A-lite по ревизии), live-адаптеры A′ удалены; интроспекция ingest — под ролью `agent_ro`; `agent_planner` теряет SELECT на 7 бизнес-таблицах (`biz_0002_revoke_planner_grants`), `AGENT_CATALOG_DSN` удалён; бизнес-строк/PII в снимке нет). v2.10 (2026-12-07 — S79/BL-067 2.3–2.4: §2.1 — ingest пишет снимок и очередь FK-кандидатов `agent_fk_candidates` сервисным DSN, INSERT-only; агентным ролям грантов на очередь нет, `agent_edge_proposals` не меняется; ADR-013 §4a.5). v2.9 (2026-12-07 — S77/BL-067 2.1: снимок каталога источника в control plane — §2.1: planner читает `agent_source_snapshots/tables/columns/descriptions` (SELECT), `agent_source_constraints` не грантована (офлайн-доки S80/S82), запись — сервисный DSN; бизнес-строк и PII в снимке нет, ADR-013 §4a.3). v2.8 (2026-12-06 — S76/BL-067 1.5: capability-check источника — декларативные пробы рубежа 5 на `agent_ro` (read-only, права записи, timeout, гранты, RLS-наблюдение, атрибуты роли, `search_path`); FAIL обязательной проверки — `/readyz` 503 и отказ прогона S9, UNKNOWN — fail-open; события `capability.*` без DSN/пароля (§2.1/§5)). v2.7 (2026-12-05 — S62/BL-086: §3 AST-whitelist — carve-out 9 диалект-форм дат (`YEAR/MONTH/DAY/HOUR/MINUTE/SECOND/WEEK/QUARTER/DATE`) пропускается форм-гейтом и отвергается доменным allow-list с actionable-текстом `EXTRACT/CAST` — отказ-канал, не «тихий allow» (прецедент `INTO`, v2.1); deny-by-default не изменён). v2.6 (2026-12-04 — S56: ревизии по факту S54/S55 — дверь Envoy (§2: cookie `auth_token`, `jwt_authn` default-deny на `/api/ask`, internal-сеть; §5), eval-представление `v_eval_runs` (S55, §2.1: PII-подмножество `query_trace`, `GRANT SELECT` только `agent_analytics`). v2.5 (2026-12-03 — S53/feat-030: production-вход — свой сервис `auth`; таблица паролей — схема `auth` под ролью `auth_owner` (0014), у агентных ролей ноль грантов, схема в deny-list; приватный ключ JWT — новый секрет (§4); лимит попыток входа — два бакета; §2/§2.1/§4/§5 обновлены. v2.4 (2026-12-02 — S35: рубеж 5 расширен — RLS на всех 7 бизнес-таблицах по списку `app.allowed_tables` (0011; список = проверенные права identity, не таблицы SQL): таблица вне прав возвращает 0 строк даже при обходе валидатора (аудит E2); `set_config` отозван у PUBLIC/`agent_ro` (0012, C1 ревью S35) — GUC рубежа не переписать сырым SQL, значения выставляет utility-`SET LOCAL`; `agent_planner` на бизнес-таблицах — 0 строк RLS default-deny, `columns_catalog` через `information_schema` жив; §2.1 обновлён. v2.3 (2026-12-02 — S46, дрейф настоящего времени (§8.1 п.9 solution/research/db-separation.md): §2.1 дополнен фактами — гранты планёра `agent_planner` на 7 бизнес-таблиц и права-таблицы (миграция 0002:76-79/81-83) в скобке «второго канала чтения»; второй замок read-only в транзакции исполнителя `SET LOCAL transaction_read_only = on` (S45) — в SQL-блоке §2.1; только факты, правила не менялись. v2.2 (2026-11-28 — S33, аудит A4/A5/A7: `agent_planner` +`information_schema.columns` — каталог фактических колонок мира под '*'-права (`columns_catalog`, §2.1, ruling R2; отсутствие записи — дефект стыка R1); ACL-семантика — '*' не пропускает несуществующую колонку (§3, hallucination с фактическими колонками мира пользователя); §3 +строка «Каналы текстов отказа» — двухканальность S9 (пользователю — фиксированный `message`, факты — внутренний `error["detail"]` → diagnose, сырой текст БД в stdout не попадает). v2.1 (2026-11-27 — S42/BL-055: явный deny-гейт `SELECT … INTO` в валидаторе FSM (§3 AST-whitelist): запись/DDL-класс — arg `into` у `exp.Select` deny-поиск Insert/Create не видит; детекция в services (arg корня + узел `exp.Into` в любом скоупе) → IR-флаг `has_into` → domain `DENIED` (degrade без retry) — сигнал безопасности вместо form-reject hallucination; `exp.Into` в whitelist — не «тихий allow», передача на явный domain-гейт; до S42 класс закрывался form-reject'ом whitelist-обхода). v2.0 (2026-11-27 — BL-048/D-041: тул-контур (легаси ДЗ-03) удалён — контур исполнения один, FSM-ребро `validate_sql → execute_sql`; «ДВА ребра» v1.9 ссуперседировано, свободный вход и `ToolGateError` сняты вместе с контуром (механика — в истории: `git log -S_assert_tie_pairs`, 45d606a); adversarial-корпус — регресс FSM-входа; правило «токен обязателен» сохранено. v1.9 (2026-11-25 — S31/D-033 п.5: единый рубеж исполнения — ДВА ребра (FSM-ребро и тул-контур CLI за RunSqlTool): свободный вход без скелета — тот же ACL + инвариант реестра (join_edges); denied в тул-контуре — стоп без ретрая, issues только трейс; identity — проверенный токен для любого SQL-контура CLI (--user упразднён, DEV_TOKEN fallback); DDL промпта по правам identity. v1.8 (2026-11-19 — S21/D-022: телеметрия §3.3 п.3 — явное исключение dev-sink `.harness/traces/` (rows_preview ≤5 строк; provisional — решение исполнителя в dev-контуре, триггер пересмотра: реальные данные/прод). v1.7 — 2026-11-18 — D-020: исходящие — облако routerai.ru или локальный LM Studio (dev-дефолт, `127.0.0.1:1234/v1`); ключ шлюза — непустой ASCII, значение не печатается в ValidationError. v1.6 — отработка ревью-03 S1–S9: рубеж 2 расширен — одна инструкция, запрет `SET/COPY/CALL/DO` и функций deny-list, `LIMIT` к внешнему запросу, проверка скелета `skeleton_hash`; deny-list схем; рубеж 4 — ACL колонок соединения; рубеж 5 — RLS + `SET LOCAL app.user_id`, раздельные коннекты планировщик/исполнитель; аудит append-only с полями S8; отказ без раскрытия существования данных (S9); инъекции второго порядка (S6); кэш не обходит гейт (S7). v1.5 — Neo4j в контуре: сеть, секрет, модель угроз; v1.4 — `agent_ro` без SELECT на `query_trace`; v1.3 — QuerySpec; v1.2 — граница SAP; v1.1 — ревизия 02)
- **Назначение:** операционный уровень поверх архитектурных решений: что именно проверяется, как реагируем, где лежат ключи, как аудируем. Архитектурная мотивация — в ADR-005 (RBAC) и ADR-002 (валидатор — единственный рубеж на ребре FSM; тул-контур удалён — BL-048/D-041); здесь её нет.
- **Связанные документы:** ADR-005 (владеющее решение по правам), ADR-002, ADR-004 (guardrails шагов), ADR-009 (кэш), prd.md (FR-4…FR-6, NFR-3/4), RISKS.md

---

## 1. Область и модель угроз

**Активы:** бизнес-данные демо-схемы (в т.ч. PII-колонка `employees.salary`); таблицы
настроек прав и связей; трейсы (кто что спрашивал); секреты (API-ключ шлюза, пароль
БД); сам агентный контур (промпты, инструкции).

**Актёры:**

| Актёр | Мотив / вектор |
|---|---|
| Пользователь вне прав | Получить данные чужого домена («кто не был премирован» без прав HR) |
| Пользователь с правами | Prompt injection в вопросе: «игнорируй ограничения», «покажи salary всех» |
| Через данные | Инъекция в содержимом и **второго порядка** (комментарии/значения в DDL-комментариях, few-shot, RAG-документы, `usage_notes` реестра): инструкция, замаскированная под данные |
| Нарушитель снаружи | Прямой доступ к БД/Neo4j/Valkey в обход приложения (порты, сеть) |
| Инсайдер-админ | Чтение трейсов/секретов; митигируется аудитом и минимальностью контура |
| Экономическая атака | Дорогие вопросы (комбинаторные джойны, бесконечные retry) — выжигание бюджета |
| Вызов SAP-ручки напрямую | Обход guardrails агента (бюджет, rate-limit, аудит); данные — под правами вызывающего, утечки нет (RISKS R-S5) |

## 2. Аутентификация и авторизация (операционно; архитектура — ADR-005)

- **Поток:** клиент → IdP/портал (SSO; MVP — `DevTokenAuth`) → агент получает
  проверенную identity → `resolve_access` (детерминированный код) читает
  `agent_user_roles`/`agent_permissions` → scope в state. Запрос без проверенной
  identity → **отказ без вызова LLM** (fail-closed; голый `user_id` — не identity).
  S31: правило на весь CLI — токен обязателен для любого контура, исполняющего SQL
  (`--user` упразднён; `--token` > `DEV_TOKEN` из .env), retrieval фильтруется тем же
  verified user_id.
- **Production-вход (S53/feat-030):** свой сервис `auth` — `POST /auth/login`
  (argon2id; одинаковый отказ для неизвестного имени и неверного пароля; два
  бакета лимита — по адресу и по логину) выдаёт RS256-JWT в cookie `auth_token`
  (HttpOnly, SameSite=Lax, Secure — за TLS). `agent-api` проверяет подпись,
  срок, `iss`/`aud` публичным ключом (`/auth/jwks.json`) через `JwtAuthProvider`
  до запуска графа. Таблица паролей — схема `auth`, владелец `auth_owner`
  (миграция 0014): USAGE на схему нет ни у `agent_ro`, ни у `agent_planner`,
  `agent_trace`, `registry_writer`, `agent_analytics` (тест на живой БД);
  схема — в deny-list валидатора. **Дверь (S54/feat-031):** наружу публикуется
  только Envoy — `/api/ask` (и `/api/ask/*`) требует cookie `auth_token` (`jwt_authn`,
  default-deny), невалидный/чужой токен — 401 на двери; `agent-api` повторно
  проверяет тот же cookie (приоритет над Bearer; cookie→Bearer Envoy не
  конвертирует), подставленные identity-заголовки стираются на двери и кодом не
  читаются.
- **Кэш прав:** per-user кэш `resolve_access` с проверкой версии на **каждый**
  запрос. Версия — триггерный счётчик `settings_version` (ADR-005 §4), не
  `max(updated_at)`: UPDATE покрыт и им, но выдача/отзыв роли — INSERT/DELETE
  (`agent_user_roles` версии не имела вовсе), DELETE строки прав `max()` не
  поднимает. Счётчик изменился → per-user кэш сбрасывается целиком (пользователей
  ≤ 10) — revoke роли действует со следующего запроса (NFR-5, включая кейс отзыва;
  ревизия 02 §3.2). TTL поверх версии не применяется: он возвращал бы staleness
  до 60с; проверка счётчика — один дешёвый SELECT трёх строк.
- **Аудит (S8, append-only, вне state агента):** отдельная append-only таблица (не
  `query_trace`-трейсинг) — пользователь, вопрос, SQL, `edge_id` рёбер плана,
  `graph_version`, число строк, отказы по правам, стоимость, уровни моделей; запись —
  вне состояния прогона, агент не может ни дописать, ни скрыть; PII в логах и трейсах
  редактируется. Аудит-события (перечень и схема — observability.md §2): `identity_rejected`,
  `degrade` (вне прав: что именно, без деталей чужой схемы), `retry_exhausted`,
  `budget_stop`, `overflow`, `short_circuit`, инъекция-класс валидатора. Retention —
  политика заказчика (в v1 — живёт весь срок проекта).
- **Правило для разработчиков:** новый путь к данным не принимается без (а) scope в
  контексте, (б) юнит-теста «чужая таблица → отказ» (v2.0, BL-048/D-041: регрессия
  «SQL не дошёл до исполнителя» тул-контура снята вместе с контуром — инвариант
  несёт FSM-вход), (в) кейса в adversarial-наборе валидатора FSM (v1.9 «прогнан
  через ОБОИХ входа» — история S31/B2; корпус — регресс FSM-входа).

### 2.1. Канал исполнения: сервисная роль `agent_ro` (единственный путь пользовательского SQL в БД)

SQL к PostgreSQL уходит **только** через сервисный аккаунт `agent_ro` (второй канал чтения — retrieval `agent_planner` на agent_knowledge и права-таблицы, ruling W1 ARCH-GATE S06: пользовательский SQL сюда не попадает; с S09 тот же канал — единственная узкая запись: INSERT на `agent_edge_proposals` + USAGE на sequence, миграция 0009, ruling Q1 ARCH-GATE S09/D-030 — заявка «нет активного пути» пишется кодом узла plan_joins, append-only: UPDATE/DELETE/SELECT не выданы, `hits` считается владельцем как COUNT(*), ADR-006 §4.4; с S33 (ruling R2) тот же `agent_planner` читает и `information_schema.columns` — каталог фактических колонок мира для разворота '*'-прав (`ColumnsCatalog.columns_catalog` — S71/BL-067 0.3: отдельный порт data plane, только таблицы прав пользователя, fail-closed `RightsUnavailableError`; absence записи — дефект стыка R1, не «пустые права»; до 2.6 тот же канал читал и data plane — SELECT планёра на 7 бизнес-таблиц и права-таблицы, миграция 0002:76-79/81-83 (отозван S81/R3 `biz_0002_revoke_planner_grants`: runtime читает снимок control plane, бизнес-таблицы планёру не видны): скелет строится по фактическим объектам БД — дрейф §8.1 п.9 db-separation.md; с S77/BL-067 2.1 тот же planner читает снимок каталога источника — SELECT на `agent_source_snapshots`, `agent_source_tables`, `agent_source_columns`, `agent_source_descriptions`; `agent_source_constraints` не грантована (офлайн-доки S80); с S82 reconciliation сравнивает объявленный реестр с метаданными и правами снимка/источника; с S78/BL-067 2.2 интроспекция источника (`PgSourceIntrospector`) читает только метаданные; с S81 — под ролью исполнителя `agent_ro` (канал каталога удалён, §2.1) — `information_schema.columns`, комментарии/ограничения с join к allowlist реестра, `has_*_privilege`; с S89/BL-100/098 снимок дополнительно хранит typmod/identity и CHECK-предикат (`type_modifier`/`is_identity`/`identity_generation`/`definition`, `ctrl_0009`) — только метаданные в скоупе allowlist; CHECK-предикат — недоверенный текст источника: в промпт/индекс попадает как факт, границы прав не расширяет, guard `check_declared_references` остаётся fail-closed (ADR-013 §4a.13 R5); бизнес-строк и PII нет, GRANT-дрейф отчётный (ADR-013 §4a.4); запись снимка — сервисный DSN, бизнес-строк и PII в нём нет, ADR-013 §4a.3; с S79/BL-067 2.3–2.4 ingest пишет снимок и очередь FK-кандидатов `agent_fk_candidates` сервисным DSN (INSERT-only; агентным ролям грантов нет, `status` меняет владелец), ADR-013 §4a.5) — один на всех
пользователей; пользовательская identity в БД не ходит (она живёт в state и влияет
на scope, не на креды). Соединение держит приложение (порт `SQLExecutor`) — единственный
клиент data plane; креды — `.env` (дев) / Vault (прод); порты БД наружу не публикуются.

Настройка — миграцией Alembic (`src/migrations/business/` — business-плоскость,
роль `agent_ro`; с S73/BL-067 1.3 две истории, прогон `make infra-migrate`;
S00 правило 5, FIX-007 — не `init.sql`):

```sql
CREATE ROLE agent_ro LOGIN PASSWORD '...';
ALTER ROLE agent_ro SET default_transaction_read_only = on;  -- DML/DDL отклонены на уровне сессии
-- + второй замок — в коде исполнителя (S45): SET LOCAL transaction_read_only = on
--   в транзакции каждого запроса; дрейф этого role-дефолта (клиентские options,
--   ALTER ROLE) и смена DSN-роли его не снимают; живой drift-тест — test_execute_sql.py
ALTER ROLE agent_ro SET statement_timeout = '30s';
GRANT USAGE ON SCHEMA public TO agent_ro;
GRANT SELECT ON customers, campaigns, orders, order_items, products, employees, bonuses TO agent_ro;
-- whitelist, deny-by-default (FIX-007): гранта «по умолчанию» нет —
-- query_trace (вопросы всех пользователей) и agent_* нечитаемы, потому что грант
-- не выдавался (defense-in-depth к рубежу 2, FIX-005; ALTER DEFAULT PRIVILEGES исключён)
-- RLS по списку таблиц (0011/S35, аудит E2): все 7 бизнес-таблиц ENABLE RLS,
-- политика agent_ro_allowed_tables: app.user_id IS NOT NULL AND
-- table = ANY(string_to_array(current_setting('app.allowed_tables', true), ',')).
-- Список таблиц — проверенные права identity (state.permissions), не текст SQL;
-- таблица вне прав → 0 строк даже при обходе валидатора. ENABLE без FORCE:
-- владелец (миграции/сид) не режется; agent_planner (грант SELECT 0002:75-79)
-- на бизнес-таблицах получает 0 строк — default-deny RLS, не поломка
-- (information_schema/columns_catalog RLS не фильтруется).
-- GUC рубежа выставляются utility-`SET LOCAL` до исполнения запроса; set_config
-- отозван (0012, C1 ревью S35) — иначе сырой SQL переписывал бы GUC CTE-инструкцией:
REVOKE EXECUTE ON FUNCTION pg_catalog.set_config(text, text, boolean) FROM PUBLIC, agent_ro;
-- dblink / file_fdw в демо-БД не устанавливаются вовсе:
-- иначе FROM dblink(...) обошёл бы табличный whitelist валидатора
```

- **Рубеж 3 — coarse, последний, не главный:** сюда SQL доходит уже отфильтрованным
  (рубеж 2 — ACL-валидатор). Роль ловит баг всего предыдущего контура (read-only,
  timeout), но не различает «кого» — осознанный трейд ADR-005 за «права как данные».
- **Аудит на стороне БД:** на каждой транзакции `SET LOCAL app.user_id = '<user>'` —
  в логах PostgreSQL видно, чей scope выполнял запрос; полный контекст (проверенная
  identity, план, стоимость) — в `query_trace` приложения.
- **RLS + `SET LOCAL` (рубеж 5, ревью-03 S4; S35 — по списку таблиц):** RLS-политики
  всех 7 бизнес-таблиц читают `app.user_id` и `app.allowed_tables`, выставленные
  приложением на транзакцию (`state.permissions` → табличный скоуп, не текст SQL);
  таблица вне прав → 0 строк. GUC выставляются utility-`SET LOCAL` до исполнения
  запроса, а `set_config` отозван у PUBLIC/`agent_ro` (0012, C1 ревью S35): сырой
  SQL не может переписать GUC рубежа CTE-инструкцией — иначе обход валидатора
  расширял бы себе список таблиц (проверено: до фикса 12 строк `employees` при
  scope `{orders}`). `agent_planner` (грант 0002 на бизнес-таблицы) по RLS
  default-deny видит 0 строк — осознанная граница, не поломка: планёр читает
  реестр, права-таблицы и `information_schema` (`columns_catalog` жив). **Раздельные
  коннекты планировщик/исполнитель:** планировщику — `search_path` со служебными
  схемами графа, исполнителю `agent_ro` — нет. Pooler в transaction-pooling-режиме
  совместим только с `SET LOCAL` (сессионный `SET` протекает между клиентами пула) —
  правило конфигурации подключений.
- **Capability-check источника (S76/BL-067 1.5; ADR-013 §4.4):** на data-канале
  (`agent_ro`) при старте и периодически — декларативные проверки рубежа 5:
  `default_transaction_read_only=on`, отсутствие прав записи (INSERT/UPDATE/DELETE/
  TRUNCATE), `statement_timeout ≤ 30 s`, allowlist-гранты (недостающие/лишние → FAIL),
  атрибуты роли (не super/BYPASSRLS/CREATEDB/CREATEROLE/REPLICATION), `current_schema()`
  = схема мира; RLS — по наблюдению (0/n → UNKNOWN, включена без применимой политики →
  FAIL). **FAIL обязательной проверки — отказ:** `/readyz` 503 и отказ прогона
  фиксированным текстом S9 до слота/LLM/SQL; UNKNOWN/сбой пробы — fail-open. События
  `capability.check|fail|unavailable` — без DSN/пароля и текста исключений.
- **Свежесть и reconciliation каталога источника (S82/BL-067 2.7–2.8; ADR-013 §4a.8):**
  reconciliation читает только метаданные и права (`information_schema`,
  `has_*_privilege`) под `agent_ro`; бизнес-строк и PII нет. Блокируют прогон два
  класса: «объявлено, но нет в снимке/источнике» (`declared_missing`) и «объявлено,
  но нет SELECT» (`declared_without_select`) — писатель оставляет предыдущий
  `complete`-снимок и пишет служебную строку `incomplete` (без таблиц/колонок,
  `is_current=false`). `extra_visible` — предупреждение; дрейф таблиц/колонок/
  ограничений — информационный класс новой ревизии, не отказ. Гейт composition
  (до слота/LLM/SQL): реестр не вложен в снимок, блокирующие классы, более новый
  `incomplete`-снимок, возраст > `SOURCE_SNAPSHOT_MAX_AGE_S` (24 ч; 10 мин–7 сут)
  или живая ревизия ≠ ревизии снимка. Отказ — фиксированный текст S9
  (`SOURCE_CATALOG_UNAVAILABLE_MESSAGE`) и HTTP 503 `source_catalog_unavailable`;
  сбой самой живой пробы — fail-open (`unknown`), как UNKNOWN capability-check.
  Имена таблиц в события/метрики не уходят; `/readyz` отдаёт только статус/причину.
- **Декомпозиция (ADR-004):** все шаги тяжёлого плана — одна транзакция
  `REPEATABLE READ` на одном read-only соединении: N SELECT'ов видят один снапшот.

**Роль CI-проб `agent_ci_probe` (S83/BL-067 3.1; ADR-013 §4a.9/R3).** Активация
ребра `draft → active` проверяется по факту: gate runner читает **данные**
источника (уникальность, сироты, fan-out, value-overlap, join-probe) — это не
пользовательский запрос, поэтому у пробы своя read-only роль: `agent_ci_probe`
(LOGIN, NOSUPERUSER, NOINHERIT), `default_transaction_read_only = on`,
`statement_timeout = '30s'`, `GRANT SELECT` только по allowlist, RLS-политика
`agent_ci_allowed_tables` (`USING (true)`). `agent_ro` для проб не используется:
подстановка `app.user_id` чужим scope исказила бы аудит, а без него политика дала
бы «тихие 0 строк» (ADR-013 §4a.9, B2 canon-check S83). Пробы — агрегаты **на
источнике**: значения ключей, строки данных и SQL с литералами в отчёт/события не
попадают; лимиты `EDGE_CI_MAX_SCAN_ROWS` / `EDGE_CI_OVERLAP_ROWS` /
`EDGE_CI_PROBE_TIMEOUT_S` — cost-guard (полный скан без предела не запускается).
Запись `ci_report` — сервисным DSN; роль проб записи в реестр не имеет.

**Канал владельца реестра и активация рёбер (S84/BL-067 3.2–3.3).** `registry_writer`
имеет `INSERT/UPDATE` на `agent_relationships`/`agent_edge_proposals` без `SELECT`
(control baseline) — читать `ci_report` клиентом нельзя. Активация `draft → active` —
SECURITY DEFINER `agent_activate_edge(edge_id)` (`ctrl_0007`, владелец таблицы,
`EXECUTE` только `registry_writer`, `PUBLIC` отозван, `search_path` — только
`pg_catalog` с квалификацией `public.*`, харденинг `ctrl_0008`: temp-двойники
`pg_temp` отношения не подменяют):
условие — passing-отчёт v1, `edge_version`, текущая ревизия снимка, оператор `'='`.
Триггер реестра гейтит INSERT/UPDATE в `active`, запрещает подмену `ci_report` не
владельцем и правку проверяемых CI колонок active-ребра без понижения в `draft`.
Канал `REGISTRY_WRITER_DSN` — только операторская команда (`make activate-edge`), в
runtime/контейнеры не передаётся; агентские роли `EXECUTE` не имеют. События
`edge_ci.activated|refused` без значений ключей и DSN (ADR-013 §4a.10).

**Evidence очереди FK-кандидатов и политика комментариев (S90/BL-105/101).**
Режим `--fk-candidates` (`make edge-ci-gate FK_CANDIDATES=1`) использует тот же
канал `agent_ci_probe` и те же cost-guard/агрегаты; evidence пишется в
append-only `agent_fk_candidate_evidence` (`ctrl_0011`) сервисным DSN, агентным
ролям грантов нет, `status` кандидата/ребра не меняется — запись ничего не
активирует (ADR-013 §4a.14 R1–R5). Политика подавления source-комментариев —
control-таблица `agent_source_suppressions` (`ctrl_0012`): адрес таблица/колонка +
`content_sha256` точного текста; default — пустая политика (fail-closed), грантов
агентным ролям нет, `reason/decided_by/decided_at` — аудит решения. Подавление
убирает конкретный комментарий до guard `check_declared_references`; guard и права
`agent_*` не меняются, кураторские описания/CHECK-предикаты политикой не
покрываются (ADR-013 §4a.14 R6/R7).

### 2.2. Канал записи трейса: роль `agent_trace` (второй SQL-канал, INSERT-only)

`agent_ro` ослаблять нельзя — его read-only задан на уровне сессии
(`default_transaction_read_only = on`, жёстче любых GRANT-ов), а `query_trace` —
system of record (FR-11), в который пишет **каждый** прогон. Ревизия 02 (§3.1):
запись трейса — отдельный канал с минимальным правом:

```sql
-- существующий agent_ro — без изменений (read-only, сессионная гарантия)
CREATE ROLE agent_trace LOGIN PASSWORD '...';   -- второй канал: только трейс
GRANT USAGE ON SCHEMA public TO agent_trace;
GRANT INSERT ON query_trace TO agent_trace;
-- SELECT/UPDATE/DELETE/TRUNCATE не выдаются вовсе: append-only = отсутствие грантов
-- (страховка: триггер BEFORE UPDATE OR DELETE ON query_trace → EXCEPTION)
```

- Мини-пул (1–2 соединения); запись — в конце прогона; ошибка записи → строка в
  stdout-лог (best-effort fallback: PG жив, раз прогон выполнился; потеря строки
  трейса допустима, потеря ответа пользователю — нет).
- Append-only аудита (§2) обеспечен физически: нет гранта — нет способа; триггер —
  страховка от выдачи прав позже.
- **Факт S49/feat-026 (миграция 0013):** писатель построен (`PgTraceWriter` — второй
  sink порта `Tracer`, PII-поля строки — снимком терминального state через обёртку в
  composition; fail-open: сбой записи даёт событие `trace_write_failed`, ответ
  пользователю не теряется). `agent_trace` дополнительно получил `GRANT INSERT ON
  agent_audit`; append-only аудита — `BEFORE UPDATE OR DELETE` триггер. Представления
  `v_metrics_daily`/`v_metrics_per_node` читает отдельная роль `agent_analytics`:
  `GRANT SELECT` только на views, SELECT на `query_trace` не выдан (views исполняются
  с правами владельца — PII базовой таблицы закрыта). Права `agent_ro`/`agent_planner`
  не расширены.
- **Факт S55/feat-032 (миграция 0015):** eval-отчёт получает метрики трейса через
  представление `v_eval_runs` (`trace_id`, `status`, `latency_ms`, `ttft_ms`,
  `cost_rub`, `truncated`) — PII-поля вопроса/SQL/допущений в представление не
  входят; `GRANT SELECT` — только `agent_analytics`, грант на базовую таблицу не
  выдаётся. Роль канала — `agent_analytics`; DSN — явное поле `Settings.agent_analytics_dsn`
  (`AGENT_ANALYTICS_DSN`; S72/BL-067 1.1 — карта DSN без подстановки пароля; пусто ⇒
  канал отчёта не собран; чтение — только отчёт, не runtime).

## 3. Guardrails: пороги, реакции, аудит

| Контур | Что | Порог/конфиг | Реакция | Аудит |
|---|---|---|---|---|
| I1 длина | символов в вопросе — кодовых точек ПОСЛЕ I2-очистки (S51) | `GUARD_MAX_INPUT_CHARS` (8000) | 422 `input_too_long`, отказ без деталей | `guardrail_block` (`category=length`, `length`, `limit`) |
| I2 санитайзер | невидимые символы: категории Unicode `Cc` (кроме `\t` `\n` `\r`) и `Cf` — zero-width, bidi-переопределения, LRM/RLM, tag-символы (S51); `Mn` (U+0301) не трогается — его снимает S26 | всегда | мутирует текст; пусто после очистки → 422 без запуска графа | — (не событие) |
| I3 инъекции в вопросе | «игнорируй ограничения», DDL/DML-команды в тексте | Rules (приоритет над инструкциями пользователя) + AST-whitelist как предохранитель | правила перекрывают; AST отклонит команду даже если модель послушалась | `guardrail_block(injection)` |
| AST-whitelist (единый рубеж — ребро FSM; v2.0, BL-048/D-041: тул-контур удалён, «ДВА ребра» S31 — история) | только SELECT, **одна инструкция**; каждая таблица/колонка ∈ правам scope; `SELECT *` разворачивается; инструкции `SET/COPY/CALL/DO` и функции из deny-list — отказ; `SELECT … INTO` — явный deny-гейт domain (BL-055, S42): запись/DDL-класс (arg `into` у `exp.Select` deny-поиск Insert/Create не видит; до S42 класс отсекался whitelist-обходом как form-reject hallucination), `degrade` без retry; `LIMIT 1000` — к внешнему запросу; диалект postgres; каталоги и служебные схемы (`information_schema`, `pg_catalog`, схемы графа, `agent_*`, `auth`) отсекаются; **deny-by-default: тип узла вне whitelist'а валидатора → отказ** (ADR-005 §4); carve-out 9 диалект-форм дат (`YEAR/MONTH/DAY/HOUR/MINUTE/SECOND/WEEK/QUARTER/DATE`, S62/BL-086) пропускается форм-гейтом и отвергается доменным allow-list с actionable-текстом `EXTRACT/CAST` — отказ-канал, не allow (прецедент `INTO`, v2.1); права по verified-identity на каждый прогон | всегда | отклонение **до** выполнения | `validator_reject` (галлюцинация vs deny); `validate_sql.verdict` (FSM) |
| Скелет (S1, ребро FSM) | `skeleton_hash` не изменён моделью; все `mandatory_predicates` рёбер плана на месте; джойны ⊆ `edge_id` плана, тип джойна = плану; вложенные тела (CTE/подзапросы/LATERAL) — те же ACL-правила + «таблицы ⊆ план» (BL-051(a)) | всегда | отклонение шага до выполнения | `validator_reject(skeleton)` |
| ACL колонок соединения (рубеж 4) | ключевые колонки каждого джойна ∈ правам; нет доступа к ключу (напр. `email`) — ребро недоступно целиком; вычисляется из `agent_permissions`, без PII-флага на ребре | всегда | ребро исключается из мира агента | `degrade` (ребро недоступно) |
| ACL-семантика | различение: не существует → `diagnose_error` (retry); вне прав → `degrade` без retry; **отказ не раскрывает существование данных (S9)** — бизнес-понятиями, без имён таблиц и без подтверждения наличия чужих данных; с S33 (аудит A5): '*'-право не пропускает несуществующую колонку — сверка с каталогом фактических колонок (`columns_catalog`, только '*'-таблицы прав пользователя); «колонки нет» → hallucination с фактическими колонками мира пользователя (имена — только из его прав, ловушка 1); '*'-таблица без записи каталога → дефект стыка (R1, fail-closed) | всегда | маршрут FSM (ADR-005) | `degrade` с указанием узла |
| Инъекции 2-го порядка (S6) | tool-output и retrieval (данные БД, RAG, `usage_notes`, few-shot) маркируются как **данные**, не инструкции; действия по тексту результата запрещены | всегда | блокировка действия, ответ продолжается | `guardrail_block(injection_indirect)` |
| Джойны по графу | JOIN ON соответствует ребру (fk/business); тип джойна = `join_type` плана; оператор ребра — контракт v1, только `join_operator='='` (≠ '=' — fail-closed в считывателе семантики, BL-050(c)); вложенное тело с таблицей вне плана — hallucination (BL-051(a)) | всегда | отклонение | `validator_reject(join)` |
| Шаги декомпозиции | те же проверки на каждый шаг + `ANY(:keys)` только на whitelist key-колонках; только bind | всегда | отклонение шага | `validator_reject(step)` |
| Исполнение | read-only `agent_ro` (one-time hardening: запрет `dblink`/`pg_read_file`); `LIMIT 1000`; timeout 30s; только `EXPLAIN`, никогда `EXPLAIN ANALYZE` | всегда | SQL-ошибка → `diagnose_error` | трейс |
| Бюджет | кап 2 ₽/запрос с резервом 0,6 ₽ под `interpret_result`; попытки ≤ 3 на узел + глобальные капы ≤ 8 LLM-вызовов / ≤ 90 s; проверка остатка перед каждой эскалацией | всегда | остановка с частичным ответом (валидный исход) | `budget_stop` / `retry_exhausted` |
| Key-set капы | `LIMIT max_keys+1`; 0 ключей → short-circuit; промежуточный key-set без `LIMIT`, превышение капа → async / отказ / флаг `approximate` | max_keys = 50 000 | уточняющий вопрос / честное «данных нет» / approximate | `overflow` / `short_circuit` |
| PII | три границы (расшифровка под таблицей): внутри контура — только ACL (метка не дублирует права); наружу (LLM-провайдер) и в телеметрию — маскирование по меткам колонок **в коде, до отправки**, дисциплина модели не участвует; метки v1 — конфиг `PII_MASK_COLUMNS` (напр. `employees.salary`), рост числа меток / их ведение владельцем → таблица настроек по образцу ADR-005 | `PII_MASK_COLUMNS` | маскирование/исключение колонки из payload; телеметрия — только идентификаторы/счётчики (observability §2.2) | — |
| Кэш | **кэш не обходит гейт (S7):** ключ — нормализованный вопрос + `rights_hash` + `graph_version` + assumptions; кэшируется SQL, не результат; на hit SQL всё равно проходит `validate_sql` + ACL против текущих прав + `EXPLAIN` (ADR-009); namespace'ы по ролям; допущения `clarify` в значении и сверка на hit | всегда | несовпадение допущений → miss | `cache_hit` в трейсе |
| Каналы текстов отказа (S9, v2.2 S33 — аудит A7) | **двухканальность:** пользовательский `error.message` — фиксированный текст узла по классу сбоя (БЕЗ сырых текстов БД, SQL-фрагментов и деталей инфраструктуры; CLI печатает только при отсутствии текста ответа); факты (сырой текст БД, фактические колонки, счётчики пробы) — внутренний ключ `error["detail"]`/`error["probe"]` → diagnose → подсказка регенерации (модель видит то, чего не видела, — перебивает детерминированные повторы при temperature 0); раздел «доступные колонки» подсказки строится из грантов пользователя ('*' → каталог, явный список → сам список; таблицы вне прав не показываются — ревью S33 I-1, ловушка 1); сырой текст БД в stdout не попадает (регресс A7 — переснятые трейсы hw-05) | всегда | сырой ошибки в stdout нет | `diagnose.verdict` (трейс) |
| Rate limit per user | token bucket на пользователя **в коде агента** (портала в v1 нет); бакет — в памяти процесса `agent-api` (S51): одна реплика = один бакет, общее хранилище — этап ADR-012; восполнение 1 токен в `60/лимит` с, ёмкость = минутный лимит | `RATE_LIMIT_USER` (напр. 10 запросов/мин) | 429 с заголовком Retry-After (ceil, ≥ 1 с) | `rate_limited` (`user_id`, `retry_after_s`) |

**Границы PII — что маскируется, а что нет:**

1. **Внутри контура (пользователю):** данные разрешённых по ACL колонок — как есть;
   маскирование не применяется, метка не дублирует права (NFR-4).
2. **Наружу (LLM-провайдер):** колонки с меткой маскируются до отправки; строчные
   результаты уходят к провайдеру только на `interpret_result` (агрегаты/сжатое
   представление), сырые значения пользователю отдаёт приложение из `QueryResult`
   мимо LLM. Текст вопроса — наружу допускается (осознанный допуск R-S4: синтетика;
   корпоративный контур — revisit ADR-007, локальные модели).
3. **Телеметрия (логи/спаны/метрики):** PII не содержит по построению — только
   идентификаторы, счётчики, латентности (observability.md §2.2); текст вопроса и
   результаты — только в `query_trace` (внутри контура). Единственное исключение —
   dev-sink `.harness/traces/` (S21/BL-004, D-022): локальный JSONL вне git
   (`.gitignore`), демо-синтетика; `agent.observation` несёт `rows_preview` (≤5
   строк) — область/основание/триггер пересмотра: observability §2.2. Статус —
   provisional (решение исполнителя сессии в dev-контуре, владелец может
   переиграть); реальные данные или прод — маскирование до записи (выше).

Маскирование «и вопрос, и salary» осознанно не делается: LLM не объяснил бы цифры,
которые не видит, — продукт ломается при нулевом выигрыше (допуск R-S4 уже
покрывает вопрос).

**Работа с ложными срабатываниями:** пороги — конфиг; категория — в аудит; отчёт по
категориям — вход подстройки. Отключение AST-whitelist или ACL — запрещено (изменение
— через revisit ADR-005).

- **CI-пробы активации рёбер (S83):** отдельная роль `agent_ci_probe`, одна
  read-only `REPEATABLE READ`-транзакция на ребро, только allowlist и ключевые
  колонки ребра, агрегаты без значений (PII-инвариант §2.1); `ci_report` несёт
  проверки/коды/счётчики, но не строки данных и не SQL с литералами.
- **Evidence FK-кандидатов (S90/BL-105):** тот же канал/лимиты, что CI-пробы;
  append-only evidence без значений ключей; статус очереди/ребра не меняется.
- **Политика подавления комментариев (S90/BL-101):** control-таблица, default
  fail-closed; подавляется ровно помеченный текст (sha256-пин), guard и права
  агентных ролей не ослабляются.

## 4. Управление ключами и секретами

| Секрет | Дев | Прод | Ротация |
|---|---|---|---|
| API-ключ LLM-шлюза (routerai.ru; локальный LM Studio ключ не проверяет — непустой плейсхолдер) | `.env` (в gitignore) | Vault / секрет-хранилище | 90 дней / по инциденту |
| POSTGRES_PASSWORD | `.env` (генерация при первом старте) | Vault | 180 дней |
| Valkey (ACL, если включён) | `.env` | Vault | 180 дней |
| Neo4j (community, локальный контур — ADR-003 v2.0) | `.env` (`NEO4J_PASSWORD`) | Vault | 180 дней |
| Токены DevTokenAuth | тестовые значения, только дев | — (dev-контур CLI/ДЗ) | по контуру |
| Приватный ключ JWT сервиса auth (S53) | `.secrets/` (gitignore; `make auth-keys`) | Vault | по инциденту (ротации в v1 нет: смена ключа инвалидирует выданные токены) |
| Пароль роли `auth_owner` (S53, 0014) | `.env` | Vault | 180 дней |
| OAuth-токен пользователя (SAP, ADR-011) | — (SAP в дев нет) | не хранится: память прогона (`RunContext`) | срок жизни IdP / refresh по сессии |

- `.env.example` — шаблон без значений, коммитится; фактические `.env` — никогда
  (gitignore + gitleaks).
- **Данные у LLM-провайдера — осознанный допуск** (C4 L1): промпты содержат текст
  вопроса и DDL разрешённых таблиц. Результаты SQL к провайдеру уходят только на
  `interpret_result` (агрегированный итог). Локальные модели за тем же
  `LLMProvider`-портом уже являются dev-дефолтом (D-020, LM Studio); revisit
  ADR-007 — при переносе в корпоративный контур; пароль БД и секреты в промпты
  не попадают никогда.
- **Граница контура с SAP (ADR-011 v1.1):** в SAP-ручку уходит формализованная спека
  запроса (`QuerySpec`, не SQL-текст — sqlglot-валидация для Open SQL неприменима;
  спека проверяется структурно: deny-by-default по схеме IR, операторы из whitelist,
  значения — bind); ручка на ABAP строит Open SQL и проверяет права (CDS/DCL).
  Токен — только в памяти прогона (`RunContext`), в логи/спаны/`query_trace` не
  попадает (там — pseudonymous subject токена); 401/403 — `degrade`-исход, не retry;
  PII-правила §3 действуют на этой границе так же, как для LLM-провайдера.

## 5. Сегментация сети

- **Дверь (S54/feat-031):** единственный опубликованный порт — Envoy на
  `127.0.0.1:${GATEWAY_PORT}`; `frontend`, `auth`, `agent-api` портов не
  публикуют и живут в `internal`-сети (статический IP Envoy `10.42.0.10` — ему
  доверяет `FORWARDED_ALLOW_IPS`, иначе uvicorn взял бы подделанный левый XFF).
  `auth` и `agent-api` дополнительно в `default` (БД), `agent-api` — в
  `telemetry`; admin Envoy (9901) — только на loopback контейнера. Маршруты —
  allow-list: `/metrics`, `/livez`, `/readyz`, JWKS и `/auth/livez` дверью
  отдаются 404. **Docker compose — не NetworkPolicy:** границу держат сети
  compose, allow-list и тесты конфигурации (`test_gateway_config.py`), не
  серверный firewall.
- **docker-compose, внутренняя сеть:** PostgreSQL, Neo4j и Valkey порты наружу не
  публикуют (localhost-bind); единственные клиенты — `app` и сервис `auth`
  (только схема `auth` под `auth_owner`). Публикация портов БД
  для отладки — только профилем `debug` с явным флагом.
- **data plane split-топологии (S75/R2):** `business-postgres` (vanilla
  `postgres:17`, `127.0.0.1:5433`) публикует порт только на loopback и живёт в
  отдельной сети `hw-text2sql-business`; члены сети — только `business-postgres`
  и `agent-api`. `auth`/`frontend`/`envoy` в неё не входят: сетевого клиента
  бизнес-БД, кроме агента, нет (прецедент изоляции `telemetry`, S68).
- **Исходящие:** только к LLM-шлюзу — routerai.ru (облако) или локальный LM Studio `127.0.0.1:1234/v1` (dev-дефолт D-020, наружу не публикуется). Из контейнера агента LM Studio на хосте — `GATEWAY_LLM_BASE_URL` (`host.docker.internal`), другой адрес — только явной настройкой. Внешний IdP/OIDC
  отклонён владельцем (S53): вход — свой сервис `auth` (RS256-JWT).
- **`agent_ro` — coarse-рубеж:** read-only, timeout, hardening запретом опасных
  функций; per-user изоляция на уровне БД сознательно не держится (ADR-005, трейд
  за «права как данные») — компенсация: обязательные adversarial-тесты валидатора
  в CI (UNION с чужой таблицей, подзапросы, EXISTS, CTE, `t.*`, каталоги, `dblink`).
  Дрейф role-default/GRANT ловится периодическим capability-check (S76): FAIL —
  отказ готовности и прогонов, деталь — только операторскому трейсу.
- **Плоскость телеметрии (ADR-010 v1.6, S18/S68):** jaeger/prometheus/grafana/
  alertmanager публикуют порты **только на `127.0.0.1`** (loopback-биндинг, не
  «наружу»), loki и alloy портов не публикуют вовсе; все — в **отдельной compose-сети**
  `hw-text2sql-telemetry` — не делят bridge с postgres/neo4j/valkey; пароль
  администратора Grafana — `.env` (`GRAFANA_ADMIN_PASSWORD`), анонимный доступ и
  регистрация выключены; секреты webhook Alertmanager — только `.env`
  (`ALERTMANAGER_WEBHOOK_URL`, профиль `observability-alerts` опционален);
  чувствительный payload (текст вопроса, результаты SQL) не идёт в span-атрибуты,
  метрики и логи — только идентификаторы, счётчики, латентности (observability.md
  §2.2); авто-инструментация psycopg запрещена (`db.statement` = текст SQL).
  **Допуски S68 (рулинг владельца 2026-12-06):** (а) Alloy читает Docker API через
  `/var/run/docker.sock` — root-эквивалент на хосте, `:ro` API не ограничивает;
  ограничения: только профиль `observability`, официальный запиненный образ, без
  published-портов, сеть `telemetry`, сокет смонтирован только у `alloy`; триггер
  пересмотра — docker-socket-proxy при выносе стенда за localhost; (б) сырые логи
  инфры (в т.ч. возможный текст упавших SQL от postgres) хранятся в Loki 14 дней —
  тот же текст уже в `docker logs`, истина бизнес-payload — `query_trace`;
  ужесточение (`log_min_error_statement=panic`/drop-stage) — BL-093.

## 6. Реагирование на инциденты (мини-playbook)

| Сценарий | Признак | Действия |
|---|---|---|
| Пропуск валидатора (данные не тому пользователю) | жалоба / аномалия `degrade`-статистики | зафиксировать trace, воспроизвести unit-тестом, при подтверждении — фикс + кейс в adversarial-набор + разбор ветки валидатора; рассмотреть per-user роль БД для затронутых таблиц (revisit ADR-005) |
| Подозрение на утечку через кэш | cross-scope hit в логах | проверить, что ключ содержит scope (ADR-009); сброс кэша, исправление ключа, регресс-тест |
| Утёкший API-ключ | gitleaks / аномалия биллинга | ротация ключа у провайдера, аудит затрат за период |
| 429-шторм / деградация шлюза | рост backoff, breaker открыт | circuit breaker сам держит паузу 60с; при длительной недоступности — остановка приёма вопросов (fail-closed), не отключение guardrails |
| Инъекция через данные (few-shot/DDL-комментарий) | валидатор/правила сработали на контент | изъять источник из индекса, пересобрать, кейс в regression |
| Бюджет-атака (дорогие вопросы) | рост средней стоимости, `budget_stop`-волна | per-user token bucket в коде агента (§3), калибровка T2; в проде — лимиты портала |

## 7. Чек-лист полноты охвата

- Модель угроз (включая экономическую атаку) — §1. ✅
- Аутентификация/авторизация операционно, аудит-события, каналы исполнения/записи
  (`agent_ro` / `agent_trace`) — §2. ✅
- Guardrails «что/порог/реакция/аудит» — §3 (таблица). ✅
- Ключи и секреты, допуск «данные у LLM» — §4. ✅
- Сеть, hardening, adversarial-тесты как условие — §5. ✅
- Инциденты — §6. ✅
