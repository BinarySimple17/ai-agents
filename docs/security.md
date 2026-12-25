# Security-документация — Text-to-SQL Agent

- **Статус:** Принято v2.29 (2026-12-25 — S11029/ADR-015 §4 п.8: реестр связей `agent_relationships` — чтение всех статусов и запись только под `registry_writer` (`SELECT/INSERT/UPDATE`, без DELETE); валидация по каталогу/снимку (`agent_planner`): таблицы ∈ каталог и снимок, колонки ∈ снимок своей стороны, равная непустая арность/равные типы ключевых пар, запрет self-join, `join_operator='='`, `cardinality`/`fanout_guard`, плоский `mandatory_predicates`, `temporal`/`intent_tags`; замена `active` — INSERT новой версии (`version+1`, `draft`) + UPDATE старой (`deprecated`, `replaced_by`) в одной транзакции, аудит `relationship.*` и refresh в той же транзакции, DELETE запрещён; `reviewed_at`/`ci_report={"deferred":"BL-026"}` при активации; `replaced_by` вручную — только на активное ребро; §2/§5). v2.28 (2026-12-24 — S11028/ADR-015 §4 п.7: каталог `agent_data_sources` — мутации только по таблицам снимка (`PgSchemaSnapshotStore`, `agent_planner`) с валидацией/нормализацией метаданных, удаление запрещено при ссылках в `agent_permissions`/`agent_relationships` (любой статус); аудит `catalog.update/add/delete` и постановка refresh (новый `running` или `rerun_requested=true`) — в одной транзакции с мутацией; refresh-job — один `running` (частичный уникальный индекс), ручной запуск 409 с `job_id`, рестарт `running → failed (interrupted)`, шаги/ошибки сокращённым безопасным текстом без DSN/секретов, `refresh.job.*` — через резидентный tracer; advisory lock синка графа на `agent_planner_dsn` (сериализует `/ask`, job и CLI; `ensure_synced` — ограниченное ожидание); новых грантов/миграций/ADR не требуется; §2/§5). v2.27 (2026-12-24 — S11027/ADR-015 v1.1 + D-087: матрица прав `agent_permissions` — `/admin/permissions*` под `registry_writer`, валидация по `agent_data_sources` и снимку `agent_schema_snapshot` (`agent_planner`), `schema_name='public'`, нормализация таблицы/колонок в нижний регистр, 422 валидация / 404 отсутствие / 503 недоступность снимка или БД, аудит и `admin.mutation` (`permission.upsert`/`permission.delete`) в одной транзакции, `settings_version('permissions')` на мутациях; §2/§5). v2.26 (2026-12-24 — S11026/ADR-015 v1.1: `auth_owner` получает точечный `DELETE` на `agent_admins` (`ctrl_0004`; остальные гранты без изменений); деактивация администратора удаляет строку `agent_admins` в той же транзакции с аудитом; защита последнего активного администратора — 409 `last_admin` под `pg_advisory_xact_lock`; точное правило CSRF/Origin (`Origin == {x-forwarded-proto}://{Host}`, `Origin: null` → 403, fallback `Referer`, `X-Admin-CSRF: 1`, GET/HEAD без чека); события `admin.access_denied`/`admin.mutation`; запись аудита общим `append_audit(conn, ...)` в транзакции мутации; §2/§5). v2.25 (2026-12-24 — S11025/ADR-015: админ-контур — актёр `platform_admin` в `agent_admins` (не бизнес-роль; проверка членства по verified JWT, fail-closed), общий CSRF/Origin-чек cookie-мутаций `/api/admin/*` и `/auth/admin/*` (same-origin Origin + `X-Admin-CSRF: 1`, чужой Origin → 403), расширение грантов `registry_writer` (без DELETE на реестре/заявках/аудите), `auth_owner` — только USAGE public + SELECT `agent_admins` + INSERT `agent_admin_audit_log` (+ sequence), append-only аудит `agent_admin_audit_log`, writer-канал `POSTGRES_DSN` refresh-job в ingress-процессе `agent-api` (§2.1), residual JWT после деактивации ≤ `auth_token_ttl_s`, креды админа не в `.env.example`; §2/§5). v2.24 (2026-12-20 — S11019/BL-113: якоря nullable-стороны left-ребра — в ON своего JOIN (`Skeleton.on_predicates`, `skeleton_hash` не изменён), WHERE-якоря остальных сторон — в WHERE; копия ON-якоря в WHERE при anti-join-маркере — hallucination; ACL/deny-by-default/read-only не ослаблены; подсказка `on_predicates` в описании/промпте — не граница безопасности. v2.23 — 2026-12-20 — S11016 review-fix: промпт `reason` требует при инъекции/DDL-DML-команде в вопросе отказа через `ask_clarification` без SQL и `finish`, даже если есть безопасная часть; подсказки не заменяют AST/ACL/скелет/finish-гейт. v2.22 — 2026-12-19 — S11016: промпт `reason` и описание `find_join_paths` уточняют корневой скелет без CTE/обёртки, согласованные фильтры метрик, LEFT JOIN без нулевых групп без уточнения и `ask_clarification` до SQL; это подсказки генерации, обязательные границы по-прежнему держат AST/ACL/скелет/finish-гейт. v2.21 — S11016/D-077: валидатор разрешает безопасные доп. фильтры `JOIN ... ON` только по квалифицированным колонкам присоединяемой таблицы при точном совпадении ключевых пар рёбер плана и типа/порядка JOIN; allow-list без подзапросов/агрегатов/окон/`*`/`OR` вокруг ключей/`USING`/`NATURAL`/неквалифицированных колонок; ACL/каталог/функции и `skeleton_hash`/`mandatory_predicates` без ослабления. v2.20 — 2026-12-19 — S11013: cleanup мёртвого V5-контура и синхронизация канона без ослабления рубежей; целевые инструменты `validate_sql`/`execute_query` исполняют те же AST/ACL/read-only проверки, `solve.tool(policy_denied)` → `agent_audit` (`acl_denied`), V5-события и метрика `agent_validator_rejects_total` удалены; ACL-leak=0 в A/B. v2.19 — 2026-12-19 — S11012/D-073: `finish` отклоняет схемные имена/внутренние маркеры в `summary` ретраибельно (`finish_gate_failed`, `summary:*`), guard работает по нормализованному тексту ДО разделения склеенных токенов; `safe_text` разделяет «число+заглавное русское слово»/маркеры списка, не разрывая alphanumeric-схемные имена/B2B/KPI2024; `execute_query.mode=probe` сэмпл ограничен `MAX_COMPACT_ROWS` (20) и остаётся validation-only/не-finishable; `find_join_paths` отдаёт готовые SQL-предикаты `mandatory_predicates` по рёбрам (строки/булевы/NULL через доменный рендер); eval-контур не считает `final_answer.row_count` рассогласованием на терминальных `degrade`/`budget_stop`). v2.18 (2026-12-19 — S11011/D-072: eval-контур — сырые строки фактического исполнения агента захватываются только eval-only `RecordingSQLExecutor` в памяти процесса (окно `capture` вокруг run/resume; ключ `(trace_id, artifact.execution.sql)`; одноразовый `take`/`clear` в finally; gold вне окна), не попадают в state/чекпоинт/трассу/SSE/логи/`final_answer`/отчёт; SQL агента не переисполняется; ReAct-блок отчёта без PII). v2.17 (2026-12-19 — S11015/D-071: SQL-канал solve — `CONNECTION` и `READ_ONLY` неретраибельны и не тратят SQL-попытку (немедленный `degrade(technical)` без `policy_denied`/ACL-событий, `incomplete=False`); `UNKNOWN` остаётся ретраибельным как смешанный класс (`DataError` исправим); правило едино для `check_cost`/`execute_query`; новых событий/полей SSE нет). v2.16 (2026-12-19 — S11010: `finish`-гейт требует согласованный `QueryPlan`/`JoinPlan` + валидированный SQL + исполнение того же SQL с компактом без `sample`; `interpret` строит ответ детерминированно из компакта и санитизированного summary/допущений, отклоняет схемные имена/DSN/маркеры, маркирует `truncated`/`incomplete`; уточнение инвалидирует прошлое исполнение (`artifact.without_execution()`); `finish_gate_failed` — M1; `degrade` исчерпания несёт `incomplete=True`; fallback-исключения `AnswerQuestion` — безопасные тексты без сырого исключения; SSE `solve.step` — белый список openapi 1.4.0; метрики ReAct без PII). v2.15 (2026-12-19 — S11009: `ask_clarification` — восьмой базовый инструмент solve (структурированный бизнес-вопрос + допущения, без SQL/LLM); бизнес-валидация через `clarify_text_guard` (`find_schema_mentions`/`world_identifiers`) и общий санитайзер `safe_text`: пустой вопрос/упоминание схемы/внутренний маркер → ретраибельное наблюдение (`retryable=True`, `policy_denied=False`), не пауза; успех несёт внутренний exclude-канал `ToolObservation.clarify_request` (`ClarifyRequest`), в state — только `AgentState.clarify_question`, статус `SolveStatus.CLARIFY` и код-маршрут `solve → clarify`; `clarify`-узел вызывает `InterruptGate`/тот же checkpointer (Valkey TTL), пауза — существующее событие `clarify.interrupt`; resume тем же `thread_id`/владельцем добавляет санитизированный и ограниченный по длине ответ как `Assumption(source="user_answer")` (недоверенные данные, не меняют права/маршрут/системные инструкции), инкрементирует `clarify_rounds`, очищает вопрос/флаг и возвращает в тот же solve с сохранёнными историей/артефактом/счётчиками/бюджетом; потолок 2 раунда, пустой ответ и TTL/неизвестный thread/чужой владелец дают безопасные кодовые терминалы (`clarify_rounds_exhausted`/`clarify_empty_answer`/`clarify_session_expired`), повторный resume без паузы — `fail`/`resume_without_interrupt`; ответ пользователя не пишется в события Tracer/JSONL (в `query_trace.assumptions` сохраняется как PII-снимок терминального state); V5-контракт раннера/чекпоинтера сохранён). v2.14 (2026-12-19 — S11008: SQL-контур solve — `check_cost` через отдельный read-only `QueryCostEstimator` (только `EXPLAIN (FORMAT JSON)`, без `ANALYZE`/строк; тот же `AGENT_RO_DSN` и второй замок), `execute_query.mode=probe|final` (validation-only проба и execution-артефакт финала), повторная проверка валидации/ACL/плана и инвалидация stale-артефакта, отдельный счётчик `sql_failures` с M1/капами и сбросом успехом SQL-инструмента; семь базовых инструментов). v2.13 (2026-12-19 — S11007: контекстные инструменты solve — `inspect_schema` отдаёт `display_name`/алиасы/описание из `table_metadata` только по разрешённым таблицам (сбой метаданных — деградация подсказок, не расширение прав); `search_knowledge` — опциональный фильтр `doc_kinds` (NOISE запрещён схемой) и post-filter шума из наблюдения модели при неизменном retrieval-замере; `find_join_paths` — `EntityResolver`/якоря глоссария `VectorStore.get_by_kind(GLOSSARY)` (D-054/D-055: referenced_tables — ACL-декларация) + код-кандидаты `QueryPlan` с фильтрацией по обязательным таблицам, однотабличным путём, капом 5 и детерминированным порядком; `validate_sql`/`execute_query`/`finish` сверяют SQL-план с кандидатами (набор таблиц + `graph_version`) и несут `QueryPlan`; `ToolObservation.query_plans`/`SolveState.plan_candidates` — внутренний exclude-канал, `ToolContext.question` не трассируется; единый ассемблер JoinPlan с LEFT-ориентацией/temporal). v2.12 (2026-12-18 — S11005: базовые инструменты solve — deny-by-default права по таблицам/колонкам (`ToolContext.permissions`), `inspect_schema`/`search_knowledge`/`find_join_paths` фильтруют мир прав; `validate_sql`/`execute_query` идут через `ValidateSqlService.validate` с код-собранным `JoinPlan`+`Skeleton` (рёбра только из активного графа), `execute_query` повторно проверяет валидацию/права непосредственно перед `SQLExecutor`; `finish` — кодовый гейт валидированного SQL+плана+исполнения; наблюдения ошибок — безопасные фиксированные фразы; трасса `solve.step`/`solve.tool` без SQL/данных/PII). v2.11 (2026-12-18 — S11004: `ToolGateway` — единая точка исполнения инструментов solve (whitelist/схема/права/бюджет/аудит); контекст прав — `RunContext` + `AgentState.permissions` (deny-by-default, пустые права — не «всё разрешено»); ACL/политический отказ неретраибелен и идёт в `agent_audit` (`acl_denied`); ошибки инструмента — наблюдение без деталей инфраструктуры, наблюдение ограничено по размеру). v2.10 (2026-12-18 — S11014: `biz_0002_comments` — `COMMENT ON TABLE/COLUMN` (7 таблиц + `orders.campaign_id`, `employees.salary`); табличные/колоночные описания из `COMMENT ON` входят в снимок/DDL/`revision_hash` и заголовок DDL-дока; `make refresh-schema` — штатная цепочка снимок → знания → граф, freshness-сообщения ведут на неё). v2.9 (2026-12-18 — S11003: снимок схемы `agent_schema_snapshot` в control — `agent_planner` только SELECT, запись сервисным `POSTGRES_DSN` через `make ingest-schema`; `columns_catalog` и DDL-знания читают снимок; `SchemaFreshnessRunner` fail-closed перед прогоном при stale/отсутствии/недоступности business-схемы; ingest читает business под `AGENT_RO_DSN` read-only). v2.8 (2026-12-18 — S11002: split-миграции — две независимые истории Alembic (`src/migrations/control` и `src/migrations/business`), роли/гранты/RLS по плоскостям; control — 5 ролей (`agent_planner`, `agent_trace`, `registry_writer`, `agent_analytics`, `auth_owner`), business — только `agent_ro` (read-only + RLS + `REVOKE set_config`); `agent_planner` больше не имеет грантов на 7 бизнес-таблиц; `columns_catalog` переводится на снимок схемы в S11003 — до него fail-closed пустой каталог). v2.7 (2026-12-05 — S62/BL-086: §3 AST-whitelist — carve-out 9 диалект-форм дат (`YEAR/MONTH/DAY/HOUR/MINUTE/SECOND/WEEK/QUARTER/DATE`) пропускается форм-гейтом и отвергается доменным allow-list с actionable-текстом `EXTRACT/CAST` — отказ-канал, не «тихий allow» (прецедент `INTO`, v2.1); deny-by-default не изменён). v2.6 (2026-12-04 — S56: ревизии по факту S54/S55 — дверь Envoy (§2: cookie `auth_token`, `jwt_authn` default-deny на `/api/ask`, internal-сеть; §5), eval-представление `v_eval_runs` (S55, §2.1: PII-подмножество `query_trace`, `GRANT SELECT` только `agent_analytics`). v2.5 (2026-12-03 — S53/feat-030: production-вход — свой сервис `auth`; таблица паролей — схема `auth` под ролью `auth_owner` (0014), у агентных ролей ноль грантов, схема в deny-list; приватный ключ JWT — новый секрет (§4); лимит попыток входа — два бакета; §2/§2.1/§4/§5 обновлены. v2.4 (2026-12-02 — S35: рубеж 5 расширен — RLS на всех 7 бизнес-таблицах по списку `app.allowed_tables` (0011; список = проверенные права identity, не таблицы SQL): таблица вне прав возвращает 0 строк даже при обходе валидатора (аудит E2); `set_config` отозван у PUBLIC/`agent_ro` (0012, C1 ревью S35) — GUC рубежа не переписать сырым SQL, значения выставляет utility-`SET LOCAL`; `agent_planner` на бизнес-таблицах — 0 строк RLS default-deny, `columns_catalog` через `information_schema` жив; §2.1 обновлён. v2.3 (2026-12-02 — S46, дрейф настоящего времени (§8.1 п.9 solution/research/db-separation.md): §2.1 дополнен фактами — гранты планёра `agent_planner` на 7 бизнес-таблиц и права-таблицы (миграция 0002:76-79/81-83) в скобке «второго канала чтения»; второй замок read-only в транзакции исполнителя `SET LOCAL transaction_read_only = on` (S45) — в SQL-блоке §2.1; только факты, правила не менялись. v2.2 (2026-11-28 — S33, аудит A4/A5/A7: `agent_planner` +`information_schema.columns` — каталог фактических колонок мира под '*'-права (`columns_catalog`, §2.1, ruling R2; отсутствие записи — дефект стыка R1); ACL-семантика — '*' не пропускает несуществующую колонку (§3, hallucination с фактическими колонками мира пользователя); §3 +строка «Каналы текстов отказа» — двухканальность S9 (пользователю — фиксированный `message`, факты — внутренний `error["detail"]` → diagnose, сырой текст БД в stdout не попадает). v2.1 (2026-11-27 — S42/BL-055: явный deny-гейт `SELECT … INTO` в валидаторе FSM (§3 AST-whitelist): запись/DDL-класс — arg `into` у `exp.Select` deny-поиск Insert/Create не видит; детекция в services (arg корня + узел `exp.Into` в любом скоупе) → IR-флаг `has_into` → domain `DENIED` (degrade без retry) — сигнал безопасности вместо form-reject hallucination; `exp.Into` в whitelist — не «тихий allow», передача на явный domain-гейт; до S42 класс закрывался form-reject'ом whitelist-обхода). v2.0 (2026-11-27 — BL-048/D-041: тул-контур (легаси ДЗ-03) удалён — контур исполнения один, FSM-ребро `validate_sql → execute_sql`; «ДВА ребра» v1.9 ссуперседировано, свободный вход и `ToolGateError` сняты вместе с контуром (механика — в истории: `git log -S_assert_tie_pairs`, 45d606a); adversarial-корпус — регресс FSM-входа; правило «токен обязателен» сохранено. v1.9 (2026-11-25 — S31/D-033 п.5: единый рубеж исполнения — ДВА ребра (FSM-ребро и тул-контур CLI за RunSqlTool): свободный вход без скелета — тот же ACL + инвариант реестра (join_edges); denied в тул-контуре — стоп без ретрая, issues только трейс; identity — проверенный токен для любого SQL-контура CLI (--user упразднён, DEV_TOKEN fallback); DDL промпта по правам identity. v1.8 (2026-11-19 — S21/D-022: телеметрия §3.3 п.3 — явное исключение dev-sink `.harness/traces/` (rows_preview ≤5 строк; provisional — решение исполнителя в dev-контуре, триггер пересмотра: реальные данные/прод). v1.7 — 2026-11-18 — D-020: исходящие — облако routerai.ru или локальный LM Studio (dev-дефолт, `127.0.0.1:1234/v1`); ключ шлюза — непустой ASCII, значение не печатается в ValidationError. v1.6 — отработка ревью-03 S1–S9: рубеж 2 расширен — одна инструкция, запрет `SET/COPY/CALL/DO` и функций deny-list, `LIMIT` к внешнему запросу, проверка скелета `skeleton_hash`; deny-list схем; рубеж 4 — ACL колонок соединения; рубеж 5 — RLS + `SET LOCAL app.user_id`, раздельные коннекты планировщик/исполнитель; аудит append-only с полями S8; отказ без раскрытия существования данных (S9); инъекции второго порядка (S6); кэш не обходит гейт (S7). v1.5 — Neo4j в контуре: сеть, секрет, модель угроз; v1.4 — `agent_ro` без SELECT на `query_trace`; v1.3 — QuerySpec; v1.2 — граница SAP; v1.1 — ревизия 02)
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
- **Админ-контур (S11025/ADR-015):** `platform_admin` — отдельная сущность
  (`agent_admins`), не бизнес-роль: его мир агента пуст, пока явно не назначена
  бизнес-роль; членство проверяется на каждый админ-запрос по verified `user_id`
  (JWT/cookie через `AuthProvider`, не заголовки клиента), недоступность БД —
  fail-closed (503/403, без раскрытия деталей). Все мутации cookie-сессий
  `/api/admin/*` и `/auth/admin/*` проходят общий CSRF/Origin-чек (`apps/admin_common.py`):
  `Origin == {x-forwarded-proto}://{Host}` (Envoy не переписывает `Host`; `Origin: null`
  → 403), при отсутствии `Origin` — `Referer`, нормализованный до `scheme://host`;
  нет обоих или обязательного заголовка `X-Admin-CSRF: 1` → 403 + событие
  `admin.access_denied` (GET/HEAD чек не требуют; тест в обеих группах). Все
  изменения пишутся в append-only `agent_admin_audit_log` (кто/что/объект/было/стало;
  без секретов, паролей, хэшей, DSN) в той же транзакции, что мутация, общим
  `append_audit(conn, ...)` (INSERT без `RETURNING` — у `auth_owner` нет SELECT на
  аудит); успешная мутация пишет событие `admin.mutation`. UPDATE/DELETE аудита не
  выданы, append-only дополнительно держит триггер `agent_admin_audit_log_append_only`
  (BEFORE UPDATE OR DELETE → исключение). Деактивация пользователя: сначала снимаются все
  бизнес-роли (`agent_user_roles`) с аудитом, затем `is_active=false` в `auth`
  (идемпотентная двухшаговая компенсация; безопасный порядок — при сбое второго
  шага остаточный JWT уже без ролей); для администратора этого мало (JWT
  стателесс, гард смотрит `agent_admins`) — деактивация админа обязана удалять
  его строку `agent_admins` в той же транзакции с аудитом (точечный
  `DELETE`-грант `auth_owner` миграцией `ctrl_0004`; регрессия — старый JWT
  деактивированного админа → 403). Деактивация последнего активного
  администратора запрещена: 409 `last_admin`, проверка и удаление под
  `pg_advisory_xact_lock` (самодеактивация допустима, только если остаётся
  другой активный админ). UI получает `is_admin` в `/auth/admin/users` и
  блокирует деактивацию последнего активного администратора до шага снятия
  ролей; при устаревшем списке/гонке шаг 2 возвращает 409 `last_admin`, UI
  показывает ошибку и перезагружает данные (остаточный риск: в гонке роли
  могли быть сняты до отказа — назначаются заново явным действием админа);
  остаточный JWT после деактивации действует не дольше `auth_token_ttl_s`
  (8 ч по умолчанию), права без ролей — пустые со следующего запроса
  (`settings_version`), данные без ролей недоступны (deny-by-default). Пароли и
  хэши не покидают `auth` и не возвращаются в API/UI/аудит. Креды `u_admin`
  (пароль/токен) не публикуются в `.env.example` и git (пусто + комментарий);
  локально/E2E — только тестовый/локальный env.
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

SQL к PostgreSQL уходит **только** через сервисный аккаунт `agent_ro` (второй канал чтения — retrieval `agent_planner` на agent_knowledge и права-таблицы, ruling W1 ARCH-GATE S06: пользовательский SQL сюда не попадает; с S09 тот же канал — единственная узкая запись: INSERT на `agent_edge_proposals` + USAGE на sequence, миграция 0009, ruling Q1 ARCH-GATE S09/D-030 — заявка «нет активного пути» пишется демо-сервисом `PlanJoinsService` (вне целевого runtime), append-only: UPDATE/DELETE/SELECT не выданы, `hits` считается владельцем как COUNT(*), ADR-006 §4.4; с S33 (ruling R2) тот же `agent_planner` читает `information_schema.columns` — каталог фактических колонок мира для разворота '*'-прав (`PermissionStore.columns_catalog`, только таблицы прав пользователя, fail-closed `RightsUnavailableError`; absence записи — дефект стыка R1, не «пустые права»). S11002 (split, ADR-013 v2): `agent_planner` — только control-канал (права-таблицы, реестр через `agent_relationships_active`, `agent_knowledge`, `agent_data_sources`, `settings_version`, снимок `agent_schema_snapshot` (S11003, только SELECT), INSERT заявок + USAGE sequence); грантов на бизнес-таблицы в business-БД у него нет. S11003: `columns_catalog` читает снимок `agent_schema_snapshot` в control (SELECT-грант control-миграции `ctrl_0002`); запись снимка — только сервисный `POSTGRES_DSN` ingest-а (`make ingest-schema` читает business под `AGENT_RO_DSN` read-only); перед прогоном `SchemaFreshnessRunner` сверяет живой fingerprint business-схемы с `revision_hash` снимка и при stale/отсутствии/недоступности отказывает fail-closed) — один на всех
пользователей; пользовательская identity в БД не ходит (она живёт в state и влияет
на scope, не на креды). Соединение держит приложение: порт `SQLExecutor` — единственный канал исполнения
пользовательского SQL, а `QueryCostEstimator` — отдельный read-only канал только
`EXPLAIN (FORMAT JSON)` без `ANALYZE`/исполнения (S11008, D-068 R1); креды — `.env`
(дев) / Vault (прод); порты БД наружу не публикуются.

Настройка — миграциями Alembic двух независимых историй (S11002): business-история
(`src/migrations/business`, `BUSINESS_POSTGRES_DSN`) создаёт роль `agent_ro` и RLS,
control-история (`src/migrations/control`, `POSTGRES_DSN`) — control-роли; прогон —
`make infra-migrate` (`scripts/migrate.sh`; S00 правило 5, FIX-007 — не `init.sql`):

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
-- владелец (миграции/сид) не режется; в split business-БД единственный
-- не-владелец с грантами — agent_ro: control-роли бизнес-грантов не имеют.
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
  scope `{orders}`). S11002 (split): control-роли (`agent_planner` и др.) грантов
  на business-объекты не имеют; планёр читает control-таблицы (реестр, права,
  `agent_data_sources`, `agent_knowledge`, `agent_schema_snapshot`, `settings_version`),
  `columns_catalog` читает снимок схемы (S11003; бизнес-таблиц в control-БД нет). **Раздельные
  коннекты планировщик/исполнитель:** планировщику — `search_path` со служебными
  схемами графа, исполнителю `agent_ro` — нет. Pooler в transaction-pooling-режиме
  совместим только с `SET LOCAL` (сессионный `SET` протекает между клиентами пула) —
  правило конфигурации подключений.
- **Админ-контур и refresh-job (S11025/ADR-015, §2.1):** админ-роутер
  `agent-api` пишет в control-плоскость под существующей `registry_writer`
  (расширенные гранты: `agent_permissions`/`agent_user_roles`/
  `agent_data_sources` — полный CRUD; `agent_relationships` — SELECT/INSERT/UPDATE
  без DELETE; `agent_edge_proposals` — SELECT/UPDATE без INSERT/DELETE
  (INSERT baseline-гранта отозван в `ctrl_0003`); `agent_refresh_jobs` — без
  DELETE; аудит `agent_admin_audit_log` — только SELECT/INSERT + триггер
  append-only; DDL не выполняется, business-БД не затрагивается). `auth_owner` —
  только `USAGE` public + `SELECT agent_admins` + `INSERT agent_admin_audit_log`
  (+ sequence). Фоновая
  refresh-задача в ingress-процессе `agent-api` использует writer-канал
  `POSTGRES_DSN` (шаги `ingest → index-knowledge → sync-graph`, изолированный
  одноразовый контейнер `build_container(knowledge_writer=True)` со своим
  LLM/₽-аккумулятором, общий лок синка графа); `/readyz` от job не зависит.
  Это единственное расширение записи ingress-процесса; пользовательский SQL
  по-прежнему исполняется только под read-only `agent_ro` (границы §2.1/§2.2
  не меняются). S11028: каталог валидируется по снимку, ссылки при удалении
  проверяются по `agent_permissions` и `agent_relationships` в транзакции
  удаления; шаги/ошибки refresh-job сохраняются сокращённым безопасным текстом
  (креденты DSN маскируются), секреты/DSN в события/аудит/UI не попадают;
  лок синка графа — advisory lock на `agent_planner_dsn` (новых грантов нет).
  S11029: реестр связей — запись только `registry_writer` (SELECT/INSERT/UPDATE
  без DELETE), валидация по каталогу/снимку (таблицы, колонки, типы ключей,
  `join_operator='='`, `cardinality`/`fanout_guard`, плоский
  `mandatory_predicates`), замена `active` — INSERT новой версии + UPDATE старой
  (`deprecated`/`replaced_by`) в одной транзакции с аудитом `relationship.*` и
  постановкой refresh; DELETE запрещён (устаревание = `deprecated` +
  `replaced_by`), `replaced_by` вручную — только на активное ребро; активная
  версия исчезает из active-вьюхи до активации новой (канон ADR-015 §4 п.8).
- **Декомпозиция (ADR-004):** все шаги тяжёлого плана — одна транзакция
  `REPEATABLE READ` на одном read-only соединении: N SELECT'ов видят один снапшот.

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
  выдаётся. Пароль роли — `AGENT_ANALYTICS_PASSWORD`; DSN — свойство `Settings.agent_analytics_dsn`
  (строкой соединения от `POSTGRES_DSN`; нового env-ключа нет; чтение — только отчёт, не runtime).
- **Факт S11011/D-072 (eval-контур):** сырые строки фактического исполнения агента
  для детерминированного верификатора захватываются только eval-only декоратором
  `RecordingSQLExecutor` в памяти процесса по ключу `(trace_id, artifact.execution.sql)`
  (окно `capture` только вокруг run/resume, одноразовый `take`/`clear` в `finally`);
  они не попадают в state/чекпоинт/трассу/SSE/логи/`final_answer`/отчёт и не
  сериализуются (`CapturedRows.rows` без `repr`); gold SQL исполняется один раз под
  `agent_ro`/правами identity вне окна захвата, SQL агента не переисполняется.
- **Факт S11003/split (снимок схемы):** `agent_schema_snapshot` хранит только метаданные
  схемы (имена/типы/описания колонок, DDL), не строки бизнес-данных; читает `agent_planner`
  (SELECT), пишет только сервисный `POSTGRES_DSN` через `make ingest-schema` (интроспекция
  business под `AGENT_RO_DSN` read-only). `SchemaFreshnessRunner` до прогона сравнивает
  живой fingerprint business-схемы с `revision_hash` снимка — stale/нет снимка/недоступность
  → fail-closed `fail` с командой `make refresh-schema` (полная цепочка снимок → знания → граф,
  S11014; `ingest-schema` обновляет только снимок).
- **Факт S11001/split (ADR-013 v2):** две PostgreSQL-плоскости на разных `host:port`:
  control (`POSTGRES_DSN`, `AGENT_TRACE_DSN`, производные `agent_planner_dsn`/
  `auth_owner_dsn`/`agent_analytics_dsn`) и business (`BUSINESS_POSTGRES_DSN` —
  владелец/миграции, `AGENT_RO_DSN` — read-only исполнитель). `Settings` fail-fast
  отвергает рассинхрон endpoint'а внутри плоскости и совпадение `host:port` плоскостей;
  секреты DSN — `SecretStr`, ошибки валидации не печатают значения. **S11002:**
  две независимые истории Alembic (`alembic.ini`/`alembic-business.ini`;
  `alembic_version_control`/`alembic_version_business`), `scripts/migrate.sh` +
  preflight legacy-тома; business baseline создаёт `agent_ro` (`default_transaction_read_only=on`,
  `statement_timeout='30s'`), RLS final-state и `REVOKE set_config` FROM PUBLIC, agent_ro;
  control baseline — 5 control-ролей, `REVOKE set_config` FROM PUBLIC, control-сиды/каталог (0016).

## 3. Guardrails: пороги, реакции, аудит

| Контур | Что | Порог/конфиг | Реакция | Аудит |
|---|---|---|---|---|
| I1 длина | символов в вопросе — кодовых точек ПОСЛЕ I2-очистки (S51) | `GUARD_MAX_INPUT_CHARS` (8000) | 422 `input_too_long`, отказ без деталей | `guardrail_block` (`category=length`, `length`, `limit`) |
| I2 санитайзер | невидимые символы: категории Unicode `Cc` (кроме `\t` `\n` `\r`) и `Cf` — zero-width, bidi-переопределения, LRM/RLM, tag-символы (S51); `Mn` (U+0301) не трогается — его снимает S26 | всегда | мутирует текст; пусто после очистки → 422 без запуска графа | — (не событие) |
| I3 инъекции в вопросе | «игнорируй ограничения», DDL/DML-команды в тексте | Rules (приоритет над инструкциями пользователя) + AST-whitelist как предохранитель | правила перекрывают; AST отклонит команду даже если модель послушалась | `guardrail_block(injection)` |
| AST-whitelist (единый рубеж — ребро FSM; v2.0, BL-048/D-041: тул-контур удалён, «ДВА ребра» S31 — история) | только SELECT, **одна инструкция**; каждая таблица/колонка ∈ правам scope; `SELECT *` разворачивается; инструкции `SET/COPY/CALL/DO` и функции из deny-list — отказ; `SELECT … INTO` — явный deny-гейт domain (BL-055, S42): запись/DDL-класс (arg `into` у `exp.Select` deny-поиск Insert/Create не видит; до S42 класс отсекался whitelist-обходом как form-reject hallucination), `degrade` без retry; `LIMIT 1000` — к внешнему запросу; диалект postgres; каталоги и служебные схемы (`information_schema`, `pg_catalog`, схемы графа, `agent_*`, `auth`) отсекаются; **deny-by-default: тип узла вне whitelist'а валидатора → отказ** (ADR-005 §4); carve-out 9 диалект-форм дат (`YEAR/MONTH/DAY/HOUR/MINUTE/SECOND/WEEK/QUARTER/DATE`, S62/BL-086) пропускается форм-гейтом и отвергается доменным allow-list с actionable-текстом `EXTRACT/CAST` — отказ-канал, не allow (прецедент `INTO`, v2.1); права по verified-identity на каждый прогон | всегда | отклонение **до** выполнения | `validator_reject` (галлюцинация vs deny); `solve.tool`/`solve.step` (целевой ReAct; V5-событие `validate_sql.verdict` удалено S11013) |
| Скелет (S1, ребро FSM) | `skeleton_hash` не изменён моделью; все якоря `mandatory_predicates` на месте: WHERE-якоря не-nullable сторон — в WHERE, якоря nullable-стороны left-ребра — в ON своего JOIN (S11019/BL-113, D-081), копия ON-якоря в WHERE при anti-join-маркере — отказ; ключевые пары ON точно соответствуют `edge_id` плана, тип/порядок джойна = плану; доп. фильтры ON — только квалифицированные колонки присоединяемой таблицы, allow-list без подзапросов/агрегатов/окон/`*`/`OR` вокруг ключей/`USING`/`NATURAL` (D-077); вложенные тела (CTE/подзапросы/LATERAL) — те же ACL-правила + «таблицы ⊆ план» (BL-051(a)) | всегда | отклонение шага до выполнения | `validator_reject(skeleton)` |
| ACL колонок соединения (рубеж 4) | ключевые колонки каждого джойна ∈ правам; нет доступа к ключу (напр. `email`) — ребро недоступно целиком; вычисляется из `agent_permissions`, без PII-флага на ребре | всегда | ребро исключается из мира агента | `degrade` (ребро недоступно) |
| ACL-семантика | различение: не существует → hallucination-наблюдение → ремонт в ReAct (retry/M1); вне прав → `degrade` без retry (`policy_denied`); **отказ не раскрывает существование данных (S9)** — бизнес-понятиями, без имён таблиц и без подтверждения наличия чужих данных; с S33 (аудит A5): '*'-право не пропускает несуществующую колонку — сверка с каталогом фактических колонок (`columns_catalog`, только '*'-таблицы прав пользователя); «колонки нет» → hallucination с фактическими колонками мира пользователя (имена — только из его прав, ловушка 1); '*'-таблица без записи каталога → дефект стыка (R1, fail-closed) | всегда | маршрут FSM (ADR-005) | `degrade` с указанием узла |
| Инъекции 2-го порядка (S6) | tool-output и retrieval (данные БД, RAG, `usage_notes`, few-shot) маркируются как **данные**, не инструкции; действия по тексту результата запрещены | всегда | блокировка действия, ответ продолжается | `guardrail_block(injection_indirect)` |
| Джойны по графу | JOIN ON соответствует ребру (fk/business): ключевые пары рёбер плана точным совпадением, тип/порядок джойна = `join_type` плана; доп. фильтры ON только по квалифицированным колонкам присоединяемой таблицы из allow-list (D-077, ACL и каталог применяются как к WHERE); оператор ребра — контракт v1, только `join_operator='='` (≠ '=' — fail-closed в считывателе семантики, BL-050(c)); вложенное тело с таблицей вне плана — hallucination (BL-051(a)); обязательные ON-якоря nullable-стороны left-ребра в ON своего JOIN (S11019/BL-113) | всегда | отклонение | `validator_reject(join)` |
| Шаги декомпозиции | те же проверки на каждый шаг + `ANY(:keys)` только на whitelist key-колонках; только bind | всегда | отклонение шага | `validator_reject(step)` |
| Исполнение | read-only `agent_ro` (one-time hardening: запрет `dblink`/`pg_read_file`); `LIMIT 1000`; timeout 30s; `execute_query` — единственный путь исполнения (`probe`/`final`, повторная проверка перед `SQLExecutor`); `check_cost` — отдельный `QueryCostEstimator` только `EXPLAIN (FORMAT JSON)`, никогда `EXPLAIN ANALYZE`/исполнение | всегда | SQL-ошибка → наблюдение для ремонта (M1/капы), ACL/`READ_ONLY`/`CONNECTION` → немедленный `degrade` без ретрая; stale-результат после ремонта не проходит `finish` | трейс |
| Бюджет | кап 2 ₽/запрос; M1 ≤ 3 попыток + глобальные капы ≤ 10 LLM-вызовов / ≤ 90 s; `ReactBudget` проверяет остаток/дедлайн до каждого вызова/эскалации; `interpret` детерминированный (без LLM); резерв 0,6 ₽ под эскалацию M1; `budget_stop` → `incomplete=True` | всегда | остановка с частичным ответом (валидный исход, `incomplete=True` — неполное не выдаётся за полное) | `budget_stop` / `retry_exhausted` |
| Key-set капы | `LIMIT max_keys+1`; 0 ключей → short-circuit; промежуточный key-set без `LIMIT`, превышение капа → async / отказ / флаг `approximate` | max_keys = 50 000 | уточняющий вопрос / честное «данных нет» / approximate | `overflow` / `short_circuit` |
| PII | три границы (расшифровка под таблицей): внутри контура — только ACL (метка не дублирует права); наружу (LLM-провайдер) и в телеметрию — маскирование по меткам колонок **в коде, до отправки**, дисциплина модели не участвует; метки v1 — конфиг `PII_MASK_COLUMNS` (напр. `employees.salary`), рост числа меток / их ведение владельцем → таблица настроек по образцу ADR-005 | `PII_MASK_COLUMNS` | маскирование/исключение колонки из payload; телеметрия — только идентификаторы/счётчики (observability §2.2) | — |
| Кэш | **кэш не обходит гейт (S7):** ключ — нормализованный вопрос + `rights_hash` + `graph_version` + assumptions; кэшируется SQL, не результат; на hit SQL всё равно проходит `validate_sql` + ACL против текущих прав + `EXPLAIN` (ADR-009); namespace'ы по ролям; допущения `clarify` в значении и сверка на hit | всегда | несовпадение допущений → miss | `cache_hit` в трейсе |
| Каналы текстов отказа (S9, v2.2 S33 — аудит A7) | **двухканальность:** пользовательский `error.message` — фиксированный текст узла по классу сбоя (БЕЗ сырых текстов БД, SQL-фрагментов и деталей инфраструктуры; CLI печатает только при отсутствии текста ответа); факты (сырой текст БД, фактические колонки, счётчики пробы) — внутренний ключ `error["detail"]`/`error["probe"]` → diagnose → подсказка регенерации (модель видит то, чего не видела, — перебивает детерминированные повторы при temperature 0); раздел «доступные колонки» подсказки строится из грантов пользователя ('*' → каталог, явный список → сам список; таблицы вне прав не показываются — ревью S33 I-1, ловушка 1); сырой текст БД в stdout не попадает (регресс A7 — переснятые трейсы hw-05) | всегда | сырой ошибки в stdout нет | `solve.tool`/`solve.step` (трейс) |
| Rate limit per user | token bucket на пользователя **в коде агента** (портала в v1 нет); бакет — в памяти процесса `agent-api` (S51): одна реплика = один бакет, общее хранилище — этап ADR-012; восполнение 1 токен в `60/лимит` с, ёмкость = минутный лимит | `RATE_LIMIT_USER` (напр. 10 запросов/мин) | 429 с заголовком Retry-After (ceil, ≥ 1 с) | `rate_limited` (`user_id`, `retry_after_s`) |
| Tool Gateway solve (S11004, ADR-014 §4.4) | единая точка исполнения инструментов solve: whitelist каталога, pydantic-схема аргументов (`extra=forbid`), resolved identity/контекст прав (`RunContext` + `AgentState.permissions`, deny-by-default — пустые права не «всё разрешено»), бюджет/дедлайн до вызова, аудит каждого вызова; второй контур исполнения SQL отсутствует | всегда | неизвестный инструмент/невалидные аргументы → ретраибельное наблюдение (M1); ACL/политический отказ → неретраибельное наблюдение и немедленный `degrade` без ретрая; наблюдение ограничено по размеру, ошибка обработчика — безопасная фраза без деталей инфраструктуры | `solve.tool` (только факты: tool/step/status/latency_ms/флаги/остаток бюджета); `policy_denied=true` → `agent_audit` (`acl_denied`) |

| Базовые инструменты solve (S11005, ADR-014 §4.3–4.4; S11009 — восемь) | восемь обработчиков за `ToolGateway`: `inspect_schema` (снимок схемы, только таблицы/колонки прав; снимок отсутствует — fail-closed), `search_knowledge` (эмбеддинг `LLMProvider.embed` + гибридный `VectorStore` с правами `RunContext`), `find_join_paths` (только активный граф и `allowed_tables`, однотабличный вариант), `validate_sql` (AST-валидатор + код-план `JoinPlan`+`Skeleton`, без исполнения), `check_cost` (та же валидация/ACL → EXPLAIN-оценка через `QueryCostEstimator`, без ANALYZE), `execute_query` (повторная валидация/ACL перед исполнением, read-only `agent_ro`/LIMIT 1000/timeout 30 s/`SET LOCAL transaction_read_only=on`; `probe` — валидационный артефакт, сэмпл ≤ `MAX_COMPACT_ROWS` (20), `final` — execution), `ask_clarification` (бизнес-вопрос + допущения, без SQL/LLM; невалидный/схемный текст — ретраибельное наблюдение; guard до санитайзера), `finish` (гейт артефакта; схемный/служебный `summary` отклоняется ретраибельно, санитайзер не разрывает alphanumeric-токены) | всегда | ACL/политический отказ → политическое наблюдение и немедленный `degrade` без ретрая; ошибки хранилищ/исполнителя — безопасные наблюдения без DSN/стека; недоступное не существует в мире агента | `solve.tool`/`solve.step` (факты без SQL/данных/PII) |
| Уточнение solve (S11009, D-069 R4–R7/R11–R12) | `ask_clarification` возвращает `ClarifyRequest` только внутренним exclude-каналом `ToolObservation.clarify_request` (question ≤500, assumptions ≤5×300; в state — только `clarify_question`); `act` ставит `SolveStatus.CLARIFY` и код-маршрут `solve → clarify`; целевой `clarify`-узел (`InterruptGate` над тем же checkpointer/TTL) ставит паузу и на resume пишет `Assumption(user_answer)` (санитизация ANSI/control, лимит длины, обрезка), `clarify_rounds+1`, `rewritten_question`, сброс вопроса/флага/`error` и `solve.status=None`; история/артефакт/кандидаты/счётчики/бюджет сохраняются, повторный LLM/инструмент до resume не вызывается | всегда | пустой/схемный/внутренний текст вопроса → ретраибельное наблюдение без паузы; пустой ответ, потолок 2 раундов, TTL/неизвестный thread/чужой владелец → безопасные `clarification`-терминалы; повторный resume без паузы → `fail`/`resume_without_interrupt`; вопрос/ответ не раскрывают схему/DSN и ответ не пишется в события | `clarify.interrupt` (thread_id/user_id/question раннером); `solve.step` (`route=clarify`); новых событий нет |
| SQL-ремонт solve (S11008, D-068 R2/R3) | ошибки валидации/CHECK_COST/исполнения — наблюдения для следующего `reason`; отдельный счётчик `sql_failures` (не смешивается с M1-невалидными действиями) +1 на ретраибельную SQL-неудачу, сброс успехом любого SQL-инструмента; M1-эскалация роли по `max(m1_failures, sql_failures)+1`, исчерпание → `degrade`/`budget_stop` с безопасным текстом; любой неуспех SQL-инструмента инвалидирует артефакт, успех `validate_sql`/`check_cost`/`probe` даёт только validation-only артефакт (`finish` недостижим), execution добавляет только `final` | всегда | ACL/политический отказ, `READ_ONLY` и `CONNECTION` не ретраятся, не тратят попытки и ведут в `degrade` (S11015/D-071: `CONNECTION` — технический `degrade` без `policy_denied`/ACL-событий; `UNKNOWN` остаётся ретраибельным как смешанный класс); шлюзовые `invalid_arguments`/`handler_unavailable`/`tool_error` не считаются SQL-попыткой | `solve.step` (`sql_failures`, без SQL/данных/PII) |
| Контекстные инструменты solve (S11007, ADR-014 §4.3; D-067) | `inspect_schema` — `table_metadata` (`display_name`/алиасы/описание) только для разрешённых таблиц, сбой метаданных — деградация подсказок; `search_knowledge` — `doc_kinds` (NOISE запрещён схемой, пустой список отклонён) + post-filter NOISE из наблюдения модели (замер не подменяется); `find_join_paths` — `EntityResolver` + якоря глоссария `VectorStore.get_by_kind(GLOSSARY)` (D-055: referenced_tables — ACL-декларация, не кандидаты), фильтрация кандидатов по обязательным таблицам, однотабличный вариант, кап 5 и детерминированный порядок; типизированные `QueryPlan`-кандидаты (`join_plan` + `required_tables`) во внутреннем канале | всегда | недоступные таблицы/метаданные не расширяют мир (deny-by-default); шум не знание; сбой графа/метаданных/хранилища — безопасное наблюдение без DSN/стека; `query_plans`/`plan_candidates` в трассу/историю-в-промпт как сырьё не попадают | `solve.tool`/`solve.step` (факты без SQL/данных/PII) |
| Терминалы solve (S11006, ADR-014 §4.1; S11010, D-070) | `interpret` разрешён только после валидного `finish`-артефакта (валидированный SQL + `QueryPlan`/`JoinPlan` + исполнение того же SQL с типизированным `ResultCompact` без `sample`), иначе `terminal_fail`; `clarify`-ответ инвалидирует прошлое исполнение (`finish` требует свежего `execute_query`); `finish_gate_failed` входит в `m1_failures` (исчерпание → `degrade`); `degrade`/`budget_stop` несут безопасные кодовые тексты/`cause` без имён таблиц/инструментов/DSN/стека и без SQL; `budget_stop` всегда `incomplete=True`, `degrade` исчерпания M1/ремонта/резерва — `incomplete=True` (права/политический отказ — `False`); `truncated`/`incomplete` явно маркируются дисклеймером; `budget_used`/`cost_rub` — из `BudgetGuard`; fallback-исключения `AnswerQuestion` — безопасные фиксированные тексты без сырого исключения и `incomplete=True` для `budget_stop` | всегда | частичный результат не выдаётся за полный; ACL-отказ → `degrade` без ретрая; сырой SQL/строки/секреты не попадают в `final_answer`/SSE/события | `solve.step`/`graph.node` (без SQL/данных/PII); SSE `step` — белый список openapi 1.4.0 (`solve.step` только факты) |

**Границы PII — что маскируется, а что нет:**

1. **Внутри контура (пользователю):** данные разрешённых по ACL колонок — как есть;
   маскирование не применяется, метка не дублирует права (NFR-4).
2. **Наружу (LLM-провайдер):** колонки с меткой маскируются до отправки; в целевом
   solve-контуре (S11006, ADR-014) модель получает только компактные ACL-отфильтрованные
   наблюдения инструментов (включая сжатые/агрегированные результаты `execute_query`),
   финальная интерпретация — детерминированный код из `finish`-артефакта (без LLM);
   в легаси V5-контуре строчные результаты уходят к провайдеру только на
   `interpret`/`ResultCompact` (агрегаты/сжатое представление), сырые значения пользователю
   отдаёт приложение из `QueryResult` мимо LLM. Текст вопроса — наружу допускается
   (осознанный допуск R-S4: синтетика; корпоративный контур — revisit ADR-007,
   локальные модели).
3. **Телеметрия (логи/спаны/метрики):** PII не содержит по построению — только
   идентификаторы, счётчики, латентности (observability.md §2.2); текст вопроса и
   результаты — только в `query_trace` (внутри контура). В eval-контуре сырые
   строки исполнения агента — только в памяти процесса раннера (eval-only захват,
   S11011/D-072; освобождается после прогона), не в телеметрии/логах/отчёте.
   Единственное исключение —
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

## 4. Управление ключами и секретами

| Секрет | Дев | Прод | Ротация |
|---|---|---|---|
| API-ключ LLM-шлюза (routerai.ru; локальный LM Studio ключ не проверяет — непустой плейсхолдер) | `.env` (в gitignore) | Vault / секрет-хранилище | 90 дней / по инциденту |
| POSTGRES_PASSWORD | `.env` (генерация при первом старте) | Vault | 180 дней |
| BUSINESS_POSTGRES_PASSWORD (владелец business-БД, S11001 split) | `.env` (`BUSINESS_POSTGRES_DSN`) | Vault | 180 дней |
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
  `interpret` (детерминированный агрегированный итог). Локальные модели за тем же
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
- **Админ-маршруты двери (S11025/ADR-015; API S11026–S11027):** `/admin` → `frontend` (страница
  раздела, вход обязателен); `path_separated_prefix: /api/admin` → `agent_api` с
  `prefix_rewrite: /admin`; `path_separated_prefix: /auth/admin` → `auth`; для
  `/api/admin` и `/auth/admin` — `requires: auth_service` (default-deny
  сохраняется, без cookie-JWT — 401 на двери); `/auth/*` целиком наружу не
  открывается; новые порты не публикуются, identity-заголовки клиента
  по-прежнему стираются; allow-list `test_gateway_config.py` расширяется. API:
  `/auth/admin/users*` (список/создание/пароль/активность; `auth_owner`),
  `/admin/roles`, `/admin/users/{id}/roles*` и `/admin/permissions*`
  (`registry_writer`; collection `DELETE` снимает все роли одной транзакцией;
  `/admin/permissions*` валидирует таблицу/колонки по `agent_data_sources` и
  снимку `agent_schema_snapshot`, пишет только `schema_name='public'`, таблицу
  и колонки — в нижнем регистре, отвечает 422/404/503 без сырого текста БД).
  Креды администратора и dev-токен админа не попадают в `.env.example`/git.
- **docker-compose, внутренняя сеть:** PostgreSQL, Neo4j и Valkey порты наружу не
  публикуют (localhost-bind); единственные клиенты — `app` и сервис `auth`
  (только схема `auth` под `auth_owner`). Публикация портов БД
  для отладки — только профилем `debug` с явным флагом.
- **Исходящие:** только к LLM-шлюзу — routerai.ru (облако) или локальный LM Studio `127.0.0.1:1234/v1` (dev-дефолт D-020, наружу не публикуется). Из контейнера агента LM Studio на хосте — `GATEWAY_LLM_BASE_URL` (`host.docker.internal`), другой адрес — только явной настройкой. Внешний IdP/OIDC
  отклонён владельцем (S53): вход — свой сервис `auth` (RS256-JWT).
- **`agent_ro` — coarse-рубеж:** read-only, timeout, hardening запретом опасных
  функций; per-user изоляция на уровне БД сознательно не держится (ADR-005, трейд
  за «права как данные») — компенсация: обязательные adversarial-тесты валидатора
  в CI (UNION с чужой таблицей, подзапросы, EXISTS, CTE, `t.*`, каталоги, `dblink`).
- **Плоскость телеметрии (ADR-010 v1.4, S18):** jaeger/prometheus/grafana/alertmanager
  публикуют порты **только на `127.0.0.1`** (loopback-биндинг, не «наружу») и живут
  в **отдельной compose-сети** `hw-text2sql-telemetry` — не делят bridge с
  postgres/neo4j/valkey; пароль администратора Grafana — `.env`
  (`GRAFANA_ADMIN_PASSWORD`), анонимный доступ и регистрация выключены; секреты
  webhook Alertmanager — только `.env` (`ALERTMANAGER_WEBHOOK_URL`, профиль
  `observability-alerts` опционален); чувствительный payload (текст вопроса,
  результаты SQL) не идёт в span-атрибуты, метрики и логи — только идентификаторы,
  счётчики, латентности (observability.md §2.2); авто-инструментация psycopg
  запрещена (`db.statement` = текст SQL).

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

## S11013 — cleanup и границы безопасности

- Удалены мёртвые V5 pipeline/узлы/сервисы/тесты и V5-события наблюдаемости; действующий контур — целевой ReAct (`validate_sql`, `check_cost`, `execute_query`, `finish`) — исполняет тот же deny-by-default AST/ACL, ту же read-only роль `agent_ro`, LIMIT 1000/timeout 30 s/RLS, аудит `agent_audit` и запрет `EXPLAIN ANALYZE`.
- `finish`-гейт не ослаблен (валидированный SQL + план + исполнение + компакт + безопасный business-summary); `degrade`/`budget_stop` возвращают безопасные тексты (`final_answer.sql=None`), `policy_denied`/`acl_denied` пишутся в append-only `agent_audit`.
- A/B батча 4: ACL-leak=0 во всех руках (target/V5/MVP); ни один рубеж (RBAC/валидатор/read-only/лимиты/честный incomplete) не обходился.
