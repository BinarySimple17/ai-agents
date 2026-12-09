# ADR-013 — Разделение control plane / data plane: топология двух БД принята, реализация — после ДЗ-06

- **Статус:** Принято (2026-12-02; решение владельца — рулинги R1–R11 по research S44, 2026-12-01); v1.17 (2026-12-09, S90/BL-105/101) — evidence очереди FK-кандидатов (`--fk-candidates`, append-only `agent_fk_candidate_evidence` `ctrl_0011`, идемпотентность `candidate_id`+`snapshot_revision`+`fingerprint`, ранжирование в `domain`) и политика подавления source-комментариев (`agent_source_suppressions` `ctrl_0012`, адрес + `content_sha256`-пин, default fail-closed, фильтр рендера DDL-доков); рулинги R1–R7 в §4a.14; v1.16 (2026-12-09, S89/BL-100/098) — точность DDL-снимка: аддитивные nullable-колонки `type_modifier`/`is_identity`/`identity_generation` (`ctrl_0009` + уточнение `ctrl_0010_source_identity_pair` — строгая пара identity) и CHECK-предикат `definition`; ревизия снимка `v1:` → `v2:`, старый снимок до ingest — `revision_mismatch`/503; `data_type` не подменяется (вход семейств CI-гейта); рулинги R1–R6 в §4a.13 (supersession §4a.6 R1 и §4a.4 R5); v1.15 (2026-12-09, S88) — eval-baseline перепинен по D-059: среда запинена хешами GGUF (`qwen3.8-9b` `df13d660…`, `bge-m3` `950f4a8e…`), датасет `hw06` v2 (blob `9a28d70b…`), `git_revision` `0bff997`, `report_sha256` `65674636…`, критерий — «нет новых broken относительно текущего пина; unanswered ≤ 0.3448; ACL-leak = 0»; повтор single против нового пина — diff пуст, R6 обновлён; v1.14 (2026-12-09, S86/cutover BL-067) — `DB_TOPOLOGY=split` — дефолт: `.env` = split-карта, `.env.single` — генерируемый co-located профиль (`scripts/single-env.sh`), `.env.split`/`split-env.sh` выведены, single-цели параметризуются `ENV_FILE`; строгость БД в тестах — по явному запросу топологии (split из `.env` без инфры — skip, half-stand — FAIL); `db_migrate` fail-closed по DSN-карте; CI main job — split, single — отдельным шагом; рулинги R1–R9 в §4a.12; v1.13 (2026-12-09, S85/BL-067 3.4) — финальная сессия волны 3: тест-матрица (типы/overlap/join-probe/обратный fan-out/уникальность/недоступный источник/cost-guard/error-отчёт/права агентской роли) исполняется обеими топологиями; BL-026/BL-050(c) закрываются по результатам `make verify-feature`, канон — §4a.11; cutover — S86, новых миграций нет; v1.12 (2026-12-08, S84/BL-067 3.2–3.3) — активация `draft → active`: SECURITY DEFINER `agent_activate_edge`, DB-гейт `ctrl_0007` + харденинг `ctrl_0008` (`search_path` = pg_catalog, квалификация; temp-двойники не обходят), CHECK оператора, триггер INSERT/UPDATE, запрет подмены `ci_report` и правки проверяемых колонок active-ребра, канал `REGISTRY_WRITER_DSN`, cost-guard `EDGE_CI_MAX_EDGES_PER_RUN`, рулинги R1–R5 + закрытие W1–W7 в §4a.10; v1.11 (2026-12-08, S83/fix-волна ревью) — жёсткая форма ключа (`column_count_mismatch`), `schema_mismatch`/`rights_unavailable`/`probe_role_mismatch`, отдельные коды чтения снимка, идемпотентность через `SELECT … FOR UPDATE` без no-op-UPDATE, семантика `probed_at`; v1.10 (2026-12-08, S83/BL-067 3.1) — CI-гейт активации рёбер: gate runner (`apps.edge_ci_gate`, `make edge-ci-gate`) по draft-рёбрам, отдельная read-only роль проб `agent_ci_probe` (`biz_0003`, `AGENT_CI_DSN`), контракт `ci_report` v1 с `edge_version`/`checks[]`/`cost`/`errors[]`, рулинги R1–R10 в §4a.9; v1.9 (2026-12-07, S82/BL-067 2.7–2.8) — reconciliation «объявлено/физика/гранты» (`reconciliation` jsonb, `incomplete`-строки), гейт свежести снимка (возраст + живая ревизия `revision_mismatch`), `SOURCE_SNAPSHOT_MAX_AGE_S`, события/метрики, рулинги R1–R8 в §4a.8; fix-волна ревью S82 — разрешение incomplete успешным ingest, UNKNOWN пробы, ingest-события; v1.8 (2026-12-07, S81/BL-067 2.6) — runtime-каталог из снимка (`SnapshotCatalogCache`, A-lite по ревизии), удаление live-адаптеров A′, интроспекция под `agent_ro`, отзыв грантов планёра `biz_0002_revoke_planner_grants`, `AGENT_CATALOG_DSN` удалён, рулинги R1–R6 в §4a.7; v1.7 (2026-12-07, S80/BL-067 2.5) — DDL-доки из текущего снимка (`source_snapshot_reader`, рендер в `knowledge_sources`, сид описаний `ctrl_0006_desc_seed`), рулинги R1–R6 в §4a.6; v1.6 (2026-12-07, S79/BL-067 2.3+2.4) — ingest-снимок (`v1:`+sha256, идемпотентность no-op/ре-активация/новая строка) и очередь FK-кандидатов `agent_fk_candidates` (`ctrl_0005`), рулинги R1–R5 в §4a.5; v1.5 (2026-12-07, S78/BL-067 2.2) — интроспекция источника со скоупом и GRANT-дрейф (`PgSourceIntrospector`, резолв `conn_ref` в composition), рулинги R1–R6 в §4a.4; v1.4 (2026-12-07, S77/BL-067 2.1) — снимок каталога источника в control plane (`ctrl_0003_source_snapshot`, уточнение `ctrl_0004_source_fk_check`), рулинги R1–R5 в §4a.3; v1.3 (2026-12-06, S76/BL-067 1.5) — capability-check источника: декларативные пробы, FAIL = `/readyz` 503 + отказ прогона S9, рулинги R1–R11 в §4a.2; v1.2 (2026-12-06, S75/BL-067 1.4) — второй PG и split-профиль, канал каталога `AGENT_CATALOG_DSN`, обе топологии в тестах; v1.1 (2026-12-06) — §4a: переходный режим и cutover
- **Требования prd.md:** §3 (сегодня одна БД — не-цель №1 снимается суперсессией при реализации, R10), FR-6 (RBAC/рубежи), FR-13 (кэш вопросов); `.docs/hw-list.md` ДЗ-06 (дедлайн 17.01.2027)
- **Связанные документы:** [solution/research/db-separation.md](../../solution/research/db-separation.md) — SoT исследования (факты F1–F9, гипотезы H1–H10, инварианты, волны 0–3, рулинги R1–R11, «сейчас»-список §10.1); ADR-003 (§2/§4 — одна БД: **в силе до реализации**, §4.6 здесь); ADR-005 (§4 — DSN-карта, роль исполнителя); ADR-011 (прецедент «решение сейчас — реализация позже»; `SourceCatalog` — импорт метаданных волны 2); BL-067 (трекер волн); security §2.1 (второй замок read-only — S45); docs/nvidia-report.md (I-7 — eval-фикстуры; I-1 — CI-пробы)
- **Контекст принятия:** research S44 (read-only, отчёт — SoT) сверил код, миграции и канон: объекты агента и бизнес-таблицы живут в одной БД и одной истории миграций (4 из 10 миграций касаются data plane). Владелец принял топологию разделения и порядок реализации (R1, R6 — 2026-12-01) с двухшаговым каноном (R10): решение фиксируется сейчас, чтобы ближайшие сессии не переделывали ядро мимо принятой топологии, а канон текущей реализации не начал описывать два инстанса при одном в коде.

---

## 1. Контекст

Сегодня агент и данные — одна БД: `agent_*`, `settings_version`, `query_trace`,
`agent_audit`, `agent_knowledge` (pgvector) рядом с 7 бизнес-таблицами; одна история
Alembic (0001–0010). Research S44: разделение (control plane — БД агента, data plane —
бизнес-источник) подтвердилось по H1–H10 (8 confirmed, 2 partial), инварианты зафиксированы,
главное честное ослабление — рубеж 5: RLS на внешнем источнике исчезает молча, read-only
до S45 держался только на role default — с S45 дублируется вторым замком в коде
исполнителя (`SET LOCAL transaction_read_only = on`).

Риски разделения — **поведенческие**: отставание каталога снапшота от схемы (ложные
галлюцинации), потеря сигнала GRANT-дрейфа при смене режима видимости (pg_catalog не видит
GRANT — поправка владельца к R5), молчаливое ослабление рубежей на чужой БД. Юнит-тестами
они не ловятся — нужна сеть поведенческой регрессии (eval-сет ДЗ-06, RISKS R-P1; открыт
#2, prd:140).

Ограничение сроков: до дедлайна ДЗ-06 (17.01.2027) ≈ 6,5 недель; критерии ДЗ-06 (метрики,
лог, лимит, защита) от разделения напрямую не выигрывают; объём волн 0–3 — 22,5–28
номиналов — в окно не помещается, а список «сейчас» (§10.1 отчёта) — помещается (R6).

## 2. Сравнение по осям

| Ось | A: принять сейчас, волны — после ДЗ-06 ✅ | B: принять и реализовать немедленно | C: отложить решение до старта волн |
|---|---|---|---|
| Окно до 17.01.2027 | умещается: «сейчас»-пункты + ДЗ-06 параллельно | не умещается: 22,5–28 номиналов vs 6,5 недель + ДЗ-06 | умещается |
| Сеть регрессии для поведенческих рисков | есть: eval-сет ДЗ-06 готовится до волн | нет: рефакторинг перед первым замером качества | зависит от момента старта |
| Согласованность канона для ARCH-GATE | решение зафиксировано, дрейф только в момент кода (суперсессии) | канон переписан заранее — описывает два инстанса при одном в коде | реализация волн выглядит нарушением не-цели prd §3 |
| Риск переделки ядра | низкий: fingerprint-порт фиксируется до A-lite (0.4, R5/R6) | тот же, но поверх спешки | ядро может вырасти мимо порта `CatalogRevision` |
| Честность статусов | ADR-013 «Принято» + строка отсрочки (шаблон без «Отложено»; прецедент BL-047, ADR-011) | статусы честны, но план нереален | решение владельца 2026-12-01 уже принято — «отложить» = потерять его |

## 3. Варианты

### A — Принять сейчас, реализовать волнами после ДЗ-06 ✅

- **Плюсы:** решение владельца зафиксировано до реализации; ближайшие сессии строят eval-сет
  и «сейчас»-пункты согласованно; поведенческие риски закрыты сетью регрессии до рефакторинга.
- **Минусы:** до волн канон описывает одну БД при принятой топологии (управляется §4.6).
- **Вердикт:** принимается (R1 + R6 + R10).

### B — Принять и реализовать немедленно (до ДЗ-06)

- **Плюсы:** один инстанс канона, нет периода «решение ≠ код».
- **Минусы:** не помещается в окно (R6); топологический рефакторинг встанет перед первым
  замером качества и разделит график с ДЗ-06; поведенческие риски без сети регрессии.
- **Вердикт:** отвергнут.

### C — Отложить решение до старта реализации

- **Плюсы:** канон не расходится с кодом вовсе.
- **Минусы:** противоречит решению владельца (R1 принят 2026-12-01); реализация волн без
  ADR выглядит нарушением не-цели prd §3; каждый ARCH-GATE ближайших сессий ловит
  «незакреплённое» решение (дрейф §8.1, в обратную сторону).
- **Вердикт:** отвергнут (R10).

## 4. Решение

1. **Топология** (по DSN-карте отчёта §3): control plane — БД агента (`agent_*`,
   `settings_version`, `query_trace`, `agent_audit`, `agent_knowledge`/pgvector,
   права-реестр `agent_permissions`, с S53 — схема `auth` с паролями входа); data plane — бизнес-источник (7 таблиц стенда,
   в перспективе — внешние БД по ADR-011).
2. **Две независимые истории Alembic** (R8): применённые миграции не правятся (D-028);
   при split — новые истории, RLS DDL переезжает в бизнес-историю (re-homing, не
   обнуление — S35).
3. **Fingerprint каталога — за порт `CatalogRevision` с пином режима видимости** (R5,
   вариант A′ отчёта §7): до split — хэш среза `information_schema.columns` в скоупе
   под ролью каталога; после — ревизия снапшота как ключ кэша + проба `pg_catalog` с
   привилегий-компонентой → флаг устаревания (reconciliation), не инвалидация.
4. **Рубеж 5 внешнего источника** — контракт onboarding-kit (роль `agent_ro` источника:
   read-only, timeout, `GRANT SELECT` по allowlist) + capability-check с честным статусом
   (R7); per-user арбитр прав — опция источника, не дефолт (ADR-011:129-131).
   Спецификация — `docs/onboarding-kit.md` (S35); **код-проба — S76/BL-067 1.5**
   (декларативные проверки, `capability.*` в трейсе, FAIL → `/readyz` 503 и отказ
   прогона S9); подключение внешних БД по ADR-011 — волна 2.
5. **Сроки и порядок** (R6): до A-lite — только пункт 0.4 (порт `CatalogRevision`, 1–2 ч);
   старт волн — после заморозки ДЗ-06 (V5), **первым расширением выпускной**; волны 0–3
   ≈ 22,5–28 номиналов (≈14–18 сессий) — трекер BL-067.
6. **Канон в два шага** (R10): сейчас — этот ADR + BL-067 + фиксация дрейфов настоящего
   времени (security §2.1 — гранты планёра 0002:76-79 — S46; второй замок read-only — S45);
   при реализации — суперсессии §8.2 отчёта тем же коммитом, что код волн (ADR-003:18-21/
   27/72-81, ADR-005:129, prd:50/68/84, security §5, ER, c4-l2/c4-l3). **До реализации
   ADR-003 §2/§4 (одна БД) остаётся в силе**: ADR-013 фиксирует принятое решение,
   не текущее состояние кода; противоречия между «Принято» обоих нет — уровни разные
   (решение о будущей топологии vs описание живой системы).
7. **Список «сейчас» §10.1** — вне волн: п.1 — S45 ✅; п.2–3 — S46 (эта сессия); остальные
   (0.4, границы B, eval-фикстуры `(schema, table)` + diff, рамка S35) — условия, вносимые
   в файлы соответствующих сессий при их создании.

## 4a. Дополнение 2026-12-06: переходный режим и cutover

Владелец принял переходный режим исполнения волн (ревью архитектора: `needs-decision` →
решения зафиксированы; план — [docs/plans/v6-db-separation-and-hw-safety.md](../plans/v6-db-separation-and-hw-safety.md)).

1. **`DB_TOPOLOGY=single|split`** — настройка композиции; после cutover S86 default
   `split` (§4a.12), `single` — явный co-located профиль (`.env.single`).
   `single` = обе истории Alembic на одном PG (co-located), `split` = те же истории на двух PG
   (`5432` control, `5433` business). Различия — только в карте DSN; кодовые пути общие.
   Ключ endpoint в валидаторе конфигурации — `(hostname, port|5432, db)`: порт входит в
   ключ, потому что split-стенд делит тот же host и различается портом (S72/BL-067 1.1);
   `single` требует один endpoint у всех каналов, `split` — отдельный у `AGENT_RO_DSN`
   (data plane; S81/R3: канал каталога удалён — интроспекция идёт под ролью
   исполнителя). Интроспекция data plane в split: скоуп таблиц — `agent_data_sources`
   на control, физика — на data-канале (`agent_ro`); runtime-каталог после 2.6
   читает снимок control plane (`SnapshotCatalogCache`), live-адаптеров нет.
2. **Две истории Alembic с S73** (R8): control baseline + business history. Применённые
   миграции не правятся (D-028); существующий том **однократно конвертируется**: `stamp`
   обоих baseline. Отзыв унаследованных грантов планёра на бизнес-таблицы — **не** в 1.3,
   а отдельной миграцией бизнес-истории в коммите 2.6: до появления каталога из снимка грант
   нужен `columns_catalog` (S71: отдельный порт `ColumnsCatalog`,
   `pg_columns_catalog.py`), иначе волна 1 ломает каталог.
   Порядок волны 1: 1.1 (DSN) → 1.3 (истории/stamp) → 1.2 (реестр подключений) →
   1.4 (compose/CI, второй PG).
   **Рулинги S73 (реализация 1.3):** R1 — имя version-таблицы — единственный источник в ini
   (`[alembic] version_table`), env.py/обёртка читают fail-fast; R2 — роли создаёт история
   своей плоскости (control: planner/trace/registry_writer/analytics/auth_owner; business:
   `agent_ro` + временно `agent_planner` до 2.6), create-if-absent; R3 — legacy `alembic_version`
   не удаляется и runtime-приложением не читается (читает только одноразовый конвертер
   `apps/db_migrate.py`); R4 — `stamp` только при terminal-ревизии
   `s55_0015_eval_views`, каждая история независимо, `stamp` по ID baseline + `upgrade head`,
   решение — чистая функция (`apps/db_migrate.py`); R5 — legacy-цепочка 0001–0015 заморожена,
   но исполняема (`alembic-legacy.ini`) для догона и clean-room теста.
   **Рулинги S74 (реализация 1.2):** R1 — формат схемы — скаляр `schema_name` (не `schema_scope`,
   не CSV/массив): совпадает с `agent_permissions.schema_name` и `Settings.world_schema`,
   CHECK `^[a-z_][a-z0-9_]*$`; R2 — `conn_ref` остаётся per-table на `agent_data_sources`
   (отдельной таблицы подключений нет — ADR-011), CHECK `^[A-Z][A-Z0-9_]*$` — имя
   env-переменной, URI-DSN и key=value-DSN невозможны по форме, а не по denylist'у;
   R3 — до волны 2 реестр — декларация, runtime-истина схемы — `Settings.world_schema`,
   читатель колонки (SourceCatalog) резолвит имя только через allowlist полей Settings
   (fail-closed); R4 — миграция новой ревизией `ctrl_0002_registry_connections`
   (`down_revision = ctrl_0001_baseline`), обратимый `downgrade`, backfill не нужен
   (PG 17: `ADD COLUMN … NOT NULL DEFAULT` не переписывает таблицу).
   **Рулинги S75 (реализация 1.4; R1 канала каталога снят S81/R3):** R1 — канал
   каталога `AGENT_CATALOG_DSN` (историческая механика: split — planner@business-PG,
   single — пусто → fallback planner; уникальность учёток — по ключу
   `(endpoint, account)`; после 2.6 переменная удалена, интроспекция под `agent_ro`); R2 — `business-postgres` в профиле `split`
   базового compose (vanilla `postgres:17`, `127.0.0.1:5433`, отдельная сеть
   `business`: только business-PG и `agent-api`); R3 — split-проверка в CI — шаг
   существующей job `check` (D-035); R4 — контейнерные DSN `*_CONTAINER_DSN` явные,
   подстановка паролей в compose убрана, split-стенд работает от `.env.split`;
   R5 — `db_migrate.migrate` fail-closed при `DB_TOPOLOGY=split`, вход —
   `scripts/migrate-split.sh`; R6 — критерий обеих топологий — `make check-topologies`
   (single + split, fail-closed), `make check` остаётся однопроходным; R7 — режимы
   `HW06_SMOKE_TOPOLOGY=single|split|both`; R8 — канон синхронизируется в коммите с кодом.
   **Рулинги S76 (реализация 1.5):** R1 — шов composition-уровня без нового порта
   (`PgCapabilityProbe` + `CapabilityMonitor`, потребитель один, FSM не затронут);
   R2 — проба при старте (синхронно, до трафика) + daemon-цикл `CAPABILITY_CHECK_INTERVAL_S`,
   CLI/eval — один прогон без потока; R3 — **FAIL обязательной проверки = отказ**:
   `/readyz` 503 и отказ прогона фиксированным текстом S9 до слота/LLM/SQL на `/ask`,
   resume, CLI, `eval_run`; UNKNOWN/сбой пробы — fail-open; R4 — read-only декларативный
   (`current_setting('default_transaction_read_only')` + отсутствие прав записи), DML-проба
   кита не исполняется; R5 — timeout по `pg_settings`, без `pg_sleep`; R6 — grants двухшагово
   (allowlist `agent_data_sources` на control, факты под `current_user` на data-канале;
   недостающие/лишние → FAIL); R7 — RLS по наблюдению (`relrowsecurity` + применимая
   PERMISSIVE-политика; 0/n → UNKNOWN, включена без политики → FAIL, k/n → UNKNOWN);
   R8 — payload события без DSN/текста исключений (коды/числа/имена таблиц схемы мира);
   R9 — allowlist без кэша (каждый цикл); R10 — канон в коммите с кодом; R11 — обязательные
   `role_attributes` (не super/bypassrls/createdb/createrole/replication) и `search_path`
   (`current_schema() = world_schema`), события `capability.check|fail|unavailable`.
   Методика onboarding-kit §2 (поведенческие пробы) заменена декларативными — D-052.
3. **Cutover** — отдельная сессия и только при: обе топологии зелёные (`make check` с инфрой,
   `make hw06-smoke`; полный критерий — с 2.6, после отзыва грантов), eval-baseline без регресса
   («сломано = ∅, unanswered ≤ baseline»), ДЗ-06 прогоняется из тега `hw-06`, docs-суперсессии
   §8.2 применены тем же коммитом, что код волн (R10). После cutover default — `split`:
   значение по умолчанию `DB_TOPOLOGY` переключается в коммите cutover (S86, §4a.12);
   имена и семантика режимов не меняются. `single` (co-located) остаётся для локальных
   прогонов и якорей ДЗ (якоря исполняются своей ревизией кода на свежем томе; топология
   на них не влияет).
4. **Якоря ДЗ:** теги `hw-03…hw-06` — на ревизиях последней правки каталогов `hw-NN/`;
   `hw-06` — tip `milestone/v5` после контрольного прогона (не `22ebee0`: там артефакта нет).
   ДЗ-02 не якорится (D-041: BL-044 закрыт, ДЗ сдано).
   Артефакты не правятся (D-037); hotfix ДЗ-06 — отдельной сессией от `milestone/v5`
   с forward-merge в `milestone/mvp`.
5. **Смысл для ADR-003:** ADR-003 §2/§4 (одна БД) остаётся описанием живой системы до первого
   коммита волн; суперсессии §8.2 (R10; research §8.2) применяются тем же коммитом, что код волн,
   и переводят канон на две плоскости — к cutover канон уже описывает обе топологии.

### 4a.3. Рулинги S77 — снимок каталога источника (волна 2, 2.1)

Реализация 2.1 — control-ревизия `ctrl_0003_source_snapshot` (ER v1.17, security §2.1):

- **R1 — плоскость/имена.** Объекты `agent_source_*` — control-история; `agent_ro`
  грантов не получает; связь с `agent_data_sources` — логическая (скоуп ingest = его
  строки `ds_id+schema_name`), не FK: у реестра нет ключа `(ds_id, schema_name)` (V3).
- **R2 — текущий снимок и retention.** Указатель — флаг `is_current` + partial unique
  `(ds_id, schema_name)`; текущим может быть только `complete` (CHECK); снимки хранятся
  все (append-only: S82 сравнивает дрейф с предыдущим, §4a.8), прунинг — не в V6.
- **R3 — кураторские описания.** `agent_source_descriptions` — без `snapshot_id`,
  переживают ingest; уникальность — два partial unique (NULL в PG не уникален: обычный
  PK/UNIQUE допустил бы дубли описания таблицы); писатель — куратор/сервисный DSN,
  ingest не пишет и не удаляет.
- **R4 — гранты.** `agent_planner` — только SELECT на snapshots/tables/columns/
  descriptions; `agent_source_constraints` planner не грантована (нужна офлайн-докам
  S80 и reconciliation S82, §4a.8); запись — сервисный DSN `POSTGRES_DSN` (прецедент W1 S06);
  downgrade снимает гранты вместе с объектами.
- **R5 — DDL.** CHECK на `status`, `p|u|f|c`, referential actions (`a|r|c|n|d`);
  `text[]` сохраняют порядок ключа (валидирует ingest S79); `revision` — непустой
  fingerprint `CatalogRevision` с пином режима видимости (§4.3). **V1** — уникальность
  ревизии частичная (`WHERE status='complete'`): перезапуск после `incomplete|error`
  не блокируется, failed-строки остаются для диагностики. **V2** — composite FK
  `(snapshot_id[, table_name])` ON DELETE CASCADE: ER = DDL, orphan-строк нет.
  **Уточнение ревью S77 — `ctrl_0004_source_fk_check`:** FK-строка требует
  `referenced_columns`, `on_delete`, `on_update` NOT NULL; не-FK — все FK-поля
  NULL; форма фиксируется DDL, не дисциплиной ingest (S79).

### 4a.4. Рулинги S78 — интроспекция источника и GRANT-дрейф (волна 2, 2.2)

Реализация 2.2 — `PgSourceIntrospector` (`infrastructure/persistence/source_introspector.py`)
и composition-резолвер скоупа (`composition/source_catalog.py`):

- **R1 — DTO и место.** `SourceColumn/SourceConstraint/SourceTable/SourceGrantDrift/
  SourceIntrospection` — frozen/slots в модуле адаптера (прецедент `CapabilityReport`,
  S76/R1); состав полей 1:1 колонкам `ctrl_0003/ctrl_0004` (имена pythonic
  `name`/`kind`, маппинг — ingest S79); DSN/секретов в DTO нет. Адаптер только
  возвращает данные — запись снимка (S79) и кэш (S81) сюда не входят.
- **R2 — скоуп из реестра.** `SourceDeclaration(table_name, schema_name, conn_ref)` +
  `PermissionStore.data_sources(ds_id)` без нового порта (та же SoT-таблица
  `agent_data_sources`, тот же planner-канал control plane), группировка
  `(conn_ref, schema_name)` — в composition. Схема — декларация реестра;
  `Settings.world_schema` её не подменяет (runtime-истина до 2.6), расхождение —
  fail-closed сигнал reconciliation S82 (§4a.8). Пустой скоуп — `EmptySourceScopeError`,
  не «пустой мир».
- **R3 — `conn_ref`.** Резолвится только composition по явному allowlist
  `{AGENT_RO_DSN}` (S81/R3: канал каталога удалён): allowlist — проверка членства,
  не резолв произвольного имени env в DSN (строка реестра не перенаправляет
  подключение); `POSTGRES_DSN` (сервисный DSN не интроспектирует) и
  `AGENT_PLANNER_DSN` (control plane в split — не цель источника) исключены;
  неизвестное имя — `UnknownConnectionRefError`. Роль интроспекции — исполнитель
  `agent_ro` (S81/R3: пин канала каталога истёк; гранты планёра на бизнес-таблицы
  отозваны — видимость интроспекции = видимость исполнителя, drift R4).
  Эквивалентность endpoint'ов держит model_validator `Settings` (S72), не дублируется.
- **R4 — дрейф явный.** `SourceGrantDrift(missing_select, extra_visible)`:
  missing — объявленная таблица без `has_table_privilege(SELECT)` или без видимых
  колонок (отсутствующее отношение — тоже missing, не extra); extra — отношения
  схемы мира с SELECT (таблица или колонка) вне allowlist (`relkind r/p/v/m/f`,
  семантика S76/R6). Общий запрос «видимые отношения схемы» — один на capability-check
  и интроспектор (`VISIBLE_RELATIONS_SQL`), иначе семантика дрейфа разъедется.
  FK объявленной таблицы на отношение вне allowlist **не отдаётся**:
  `referenced_table`/`referenced_columns` — имена чужого объекта, а `pg_catalog`
  привилегиями не фильтруется (NFR-4).
  Контроль-объекты агента (`agent_*`, `alembic_version`, `settings_version`)
  исключены из extra: в single co-located они не источник, иначе ложный дрейф.
  Пустой allowlist — ошибка, не PASS.
- **R5 — границы и ACL.** Только метаданные (`information_schema.columns`,
  `col_description`/`obj_description`, `pg_constraint`); каждый `pg_catalog`-запрос
  ограничен allowlist (NFR-4: `pg_catalog` не фильтруется привилегиями), PII-строк
  не читаем, текст комментариев в события/логи не уходит. SQL — константы модуля с
  комментарием скоупа; bind-параметры + `quote_ident`/`to_regclass`; запрос
  «объявлено ↔ видимо» общий с capability-check (`_source_scope_sql.py`).
  Страховка скоупа: прочитанные строки комментариев/ограничений обязаны быть
  подмножеством allowlist — иначе отказ (`RightsUnavailableError`), не утечка.
- **R6 — таймауты и снимок.** Соединение на вызов; один read-only
  `REPEATABLE READ`-снимок каталога (метаданные колонок/ограничений/дрейфа из
  одного состояния схемы) с `SET LOCAL statement_timeout` (security §2.1;
  прецедент S76/R5): повисший источник не блокирует ingest.

### 4a.5. Рулинги S79 — ingest-снимок и очередь FK-кандидатов (волна 2, 2.3–2.4)

Реализация 2.3–2.4 — `apps/ingest_source_catalog.py` → `composition/source_catalog.py`
(`SourceIngestRunner`, `build_source_ingest`) → `infrastructure/persistence/`
(`snapshot_revision` рядом с DTO S78, `PgSourceSnapshotWriter`); control-ревизия
`ctrl_0005_fk_candidates` (`down_revision = "ctrl_0004_source_fk_check"`; номер 0004
занят уточнением S77):

- **R1 — состав ревизии.** `revision = "v1:" + sha256(канонический JSON)`: весь
  сохранённый снимок (таблицы и комментарии; колонки с `ordinal_position`/`data_type`/
  `is_nullable`/`column_default`/комментарием; ограничения с массивами ключа и
  actions) плюс отсортированные `missing_select`/`extra_visible` — ревизия меняется
  и при GRANT-дрейфе, хотя гранты в снимке не хранятся. Не входят `snapshot_id`/
  `taken_at`/`status`/`is_current`/`reconciliation`. Коллекции сортируются в Python
  (код-поинты, не SQL-коллация); массивы ключа — в исходном порядке; `None ≠ ''`.
  Функция чистая, рядом с DTO; её же зовёт проба устаревания S82 (§4a.8); live-адаптер
  A′ `PgCatalogRevision` удалён в S81/R2 — ревизия снимка стала ключом A-lite.
- **R2 — идемпотентность.** SELECT по `(ds_id, schema_name, revision)` среди
  `complete` под `pg_try_advisory_xact_lock` (занят — отказ без ожидания). Три
  исхода: текущая строка — no-op (ноль записей, включая очередь); историческая —
  ре-активация указателя (содержимое не перезаписывается, уникальность
  `complete`-ревизии — страховка S77); строки нет — новая строка `is_current=false`,
  дочерние, очередь, затем переключение указателя (сначала снять старый текущий —
  partial unique на текущий). Упавшая транзакция откатывается PG целиком.
- **R3 — очередь `agent_fk_candidates`.** Идентичность — `(ds_id, schema_name,
  left_table, left_columns, right_table, right_columns)` без `constraint_name`
  (переименование/дублирующий FK не сбрасывают решение владельца); направление
  фиксировано (`left` — владелец ограничения). Порядок массивов сохраняется
  (CHECK: одномерность, равная непустая кардинальность); дедуп в памяти до INSERT
  («cannot affect row a second time»), затем `ON CONFLICT ON CONSTRAINT ...
  DO NOTHING`. `status` меняет только владелец; `last_seen_at` нет — INSERT-only
  ingest остаётся буквальным (инвариант кода с тестом, а не грантов); «кандидат
  ещё в источнике» — соединение с `agent_source_constraints` текущего снимка.
  Имена нормализуются один раз — в интроспекторе (колонки ограничений — как
  колонки снимка: strip+lower, порядок сохраняется). `agent_edge_proposals` не
  меняется: `question_sample NOT NULL` не вмещает FK (R4 research §9).
- **R4 — писатель, транзакция, исходы.** Пишет только сервисный `POSTGRES_DSN`
  (владелец control-объектов); отдельной ingest-роли нет. Чтения: allowlist —
  planner-control, физика — канал каталога в `READ ONLY REPEATABLE READ` (S81/R3:
  канал удалён, физика — `agent_ro`); все
  интроспекции завершаются до транзакции записи. Одна транзакция control на все
  скоупы. `missing_select` непуст или сбой — откат, код выхода ≠ 0, указатель не
  двигается (текущим не станет снимок без объявленной таблицы); `extra_visible` —
  в вывод. Ошибки — только sqlstate. S82 заводит служебные `incomplete`-строки;
  `error` не пишется — при сбое интроспекции ревизии нет, а `revision NOT NULL` (§4a.8).
- **R5 — слои и канон.** `apps` → `composition` → `infrastructure` (ошибки и
  константы ре-экспортируются из composition — F1 S30); нового порта нет
  (прецеденты S76/R1, S78/R2); миграция одна, в control-истории, business-история
  не меняется, межплоскостных FK нет. Канон тем же коммитом: этот ADR, ADR-006
  §4.4, ER v1.18, security §2.1.

### 4a.6. Рулинги S80 — DDL-доки из снимка (волна 2, 2.5)

- **R1 — состав DDL-текста.** Источник — текущий снимок `agent_source_*`:
  типы/`ordinal_position`/`NOT NULL`/`DEFAULT`, PK/UNIQUE, комментарии снимка и
  кураторские описания. CHECK-предикаты, identity, typmod (`numeric(12,2)` →
  `numeric`) и inline-комментарии файла миграции снимок не хранит — схему под них
  не расширяем (D-028); тест фиксирует потери явным списком, а не
  «эквивалентностью» текста. `source_ref = ddl:{table}` глобально уникален:
  инвариант «одна схема источника» в силе до multi-source routing (R9, ADR-011
  §4.5); несколько схем с одноимёнными таблицами — отдельная волна.
- **R2 — перенос потерянных знаний.** PII-пометки, допустимые значения CHECK,
  формат периода, typmod восстанавливаются сидом `agent_source_descriptions`
  (`ctrl_0006_desc_seed`): кураторский слой вне снимка, переживает ingest,
  аддитивен; строки снимка не правятся (D-028).
- **R3 — гейт обеих топологий.** `make check-topologies` обязателен (волна
  разделения БД, DoD ADR-013); одного `make check` недостаточно.
- **R4 — канон тем же коммитом.** Этот ADR, model-card §3, ER v1.19, комментарий
  Makefile (порядок ingest → index), docstring `source_introspector`.
- **R5 — ACL и слои.** FK-ограничения не рендерятся вовсе (имя чужой таблицы —
  утечка вне прав); guard `check_declared_references` остаётся второй линией и
  работает на снимке. Читатель — `infrastructure/persistence/source_snapshot_reader.py`
  (сервисный `POSTGRES_DSN` control plane в обеих топологиях, одна
  `READ ONLY REPEATABLE READ` транзакция); рендер — чистая функция в
  `knowledge_sources` по DTO S78 без новых полей; драйвер списка таблиц —
  `declared_scopes` (реестр), третьего читателя реестра нет; нового порта нет.
  Ошибки `SourceSnapshotReadError` / `SourceSnapshotMissingError` /
  `SourceSnapshotEmptyError` ре-экспортируются composition; `apps` печатает
  отказ и код 1, не traceback.
- **R6 — fail-closed.** «Нет снимка» ≠ «снимок без таблиц/колонок» ≠ «таблица
  реестра отсутствует в снимке» — разные ошибки с подсказкой
  `make ingest-source-catalog` («0 документов, всё ок» недостижимо).

### 4a.7. Рулинги S81 — каталог из снимка, A-lite и отзыв грантов (волна 2, 2.6)

- **R1 — режимов нет.** После 2.6 снимок — единственный runtime-источник
  `ColumnsCatalog`/`CatalogRevision` в обеих топологиях (`SnapshotCatalogCache`).
  Нет снимка / он пуст / чтение недоступно → `RightsUnavailableError` с подсказкой
  `make ingest-source-catalog` (S80 R6). Ветвление по топологии запрещено:
  ADR-013 §4a.1 («различия — только в карте DSN»), а отзыв грантов — business-
  история, применяемая и в single (live там мёртв: planner бизнес-таблиц не видит).
- **R2 — A′ удалён.** `PgCatalogRevision`/`PgColumnsCatalog` и их тесты удалены:
  потребителя у live-адаптеров нет. Снимковый адаптер читает control plane под
  `AGENT_PLANNER_DSN` (SELECT на `agent_source_snapshots/tables/columns` из
  `ctrl_0003`); `agent_source_constraints` не читается (не грантован), сервисный
  `POSTGRES_DSN` в runtime не расширяется. Ключ снимка —
  `(DEFAULT_DS_ID, Settings.world_schema)`; расхождение с реестром — fail-closed,
  сигнал reconciliation S82 (§4a.8).
- **R3 — интроспекция под `agent_ro`, `AGENT_CATALOG_DSN` удалён.** Пин канала
  каталога (S78 R3) истёк: контракт внешнего источника даёт только роль
  исполнителя (§4.4). `INTROSPECTION_CONN_REFS={AGENT_RO_DSN}`,
  `resolve_introspection_dsn` → agent_ro-DSN; Settings/`.env.example`/compose/
  `split-env.sh` синхронны. Новых ролей/грантов нет; `agent_planner` сохраняет
  `USAGE ON SCHEMA public` (в single — planner того же кластера).
- **R4 — смысл дрейфа.** Поля `SourceGrantDrift` не меняются, референсная роль —
  исполнитель: `missing_select` = объявленная таблица, которую `agent_ro` не
  читает (совпадает с FAIL capability-check); `extra_visible` = видимое
  исполнителю сверх allowlist. GRANT-дрейф → новый ingest → новая ревизия → новый
  ключ кэша; отдельного сигнала устаревания снимка в S81 нет — добавлен §4a.8.
- **R5 — A-lite.** In-process кэш `{revision: {table: cols}}` в
  `infrastructure/persistence/snapshot_columns_catalog.py`; на каждый вызов читается
  текущая ревизия, смена — сброс. Негативного кэша нет (отсутствие не
  запоминается). Ревизия и колонки при заполнении — из одной `READ ONLY
  REPEATABLE READ` транзакции. Один экземпляр обслуживает оба порта; Valkey нет;
  ADR-009 (кэш вопросов) не затронут.
- **R6 — события.** `source_catalog.cache_hit|miss` (`reason=new|revision_change|
  partial`), payload — ревизия и счётчики, без DSN/текстов исключений;
  Prometheus-счётчики и дашборды реализованы S82 (§4a.8, FR-11).
- **Миграция 2.6.** `biz_0002_revoke_planner_grants`: `REVOKE SELECT` на 7
  бизнес-таблицах у `agent_planner`, обратимый `downgrade` (re-GRANT); применённые
  миграции не правятся (D-028). ER не меняется (DCL).

### 4a.8. Рулинги S82 — reconciliation и гейт свежести снимка (волна 2, 2.7–2.8)

Реализация 2.7–2.8 — `infrastructure/persistence/source_reconciliation.py`
(`build_reconciliation`, `ReconciliationReport`), `composition/source_freshness.py`
(`PgSourceFreshnessProbe`, `SourceFreshnessMonitor`); писатель принимает
`SnapshotCandidate`, состояние снимка для гейта — `SnapshotState`; диагностика —
`make reconcile-source-catalog`:

- **R1 — устаревание содержательное.** Две причины: возраст (`taken_at` на часах БД
  > `SOURCE_SNAPSHOT_MAX_AGE_S`) и `revision_mismatch` — живая ревизия
  `snapshot_revision(PgSourceIntrospector.introspect())` под `agent_ro` против ревизии
  снимка. Проба — синхронно на старте + daemon-цикл (ритм capability-check S76);
  CLI/eval — один прогон; `capability_check_enabled` на неё не распространяется.
  Возраст — вторая причина, не единственный механизм: TTL не должен давать слепое окно.
- **R2 — гейт composition, без нового порта/узла.** Pre-flight порядок: identity →
  capability → source_catalog → guardrails → слот. Чтение заголовка/реестра —
  fail-closed (`unavailable` блокирует); сбой самой живой пробы — fail-open
  (`unknown`, `reason=probe_error`), как UNKNOWN capability-check (S76/R3); в
  `/readyz` это отдельный статус, чтобы «проверено и свежо» не смешивалось с
  «проверка не выполнялась».
- **R3 — отказ и readyz.** Фиксированный S9-текст (`SOURCE_CATALOG_UNAVAILABLE_MESSAGE`),
  HTTP 503 `source_catalog_unavailable` на `/ask` и `/resume` до слота; `/readyz` —
  503 + поле `source_catalog: {status, reason?}`; `/livez` не трогаем.
- **R4 — Settings.** `source_snapshot_max_age_s: int = 86400` (ge=600, le=604800):
  24 ч — ритм ручного ingest; низ 10 мин — не меньше цепочки ingest → index →
  smoke/eval; верх 7 сут — большее значение равно отключению гейта конфигом
  (решение владельца 2026-12-07).
- **R5 — incomplete-строки.** Блокеры (`declared_missing`, `declared_without_select`) →
  служебная строка `incomplete` без tables/columns/constraints и без FK-очереди,
  `is_current=false`, указатель не двигается; `error` не пишется — при сбое
  интроспекции ревизии нет, а `revision NOT NULL`. `extra_visible` — предупреждение,
  дрейф колонок/типов/ограничений — информационный класс (новая ревизия). База
  дрейфа — предыдущий `complete`-снимок (не последняя строка по `taken_at`).
  `SourceGrantDrift` дополнен `absent`/`no_select` по тем же строкам пробы; контракт
  `snapshot_revision` не менялся. **Разрешение:** успешный complete-ingest
  (создание, ре-активация или no-op той же ревизии) в той же транзакции удаляет
  служебные строки `status <> 'complete'` для `(ds_id, schema_name)`; иначе после
  восстановления гранта/реестра гейт навсегда видел бы «более новый incomplete»
  (ревью S82 C1). Это уточняет R2 S79 «no-op — ноль записей снимка»: ноль новых
  строк снимка/детей/очереди, но разрешение служебных строк — часть операции.
- **R6 — рантайм-вердикт.** `current` всегда `complete` (CHECK `ctrl_0003`), поэтому
  «status != complete на пути ответа» недостижим; блокируют: реестр не вложен в
  таблицы снимка, блокирующие классы `reconciliation` текущего снимка, более новый
  `incomplete`-снимок, `revision_mismatch`, возраст. Имена таблиц в события не уходят.
- **R7 — события и метрики.** `source_catalog.stale{reason, age_s}`,
  `source_catalog.incomplete{classes}`, `source_catalog.reconciled{verdict, classes}`,
  `source_catalog.unavailable` (включая сбой живой пробы `probe_error`),
  `source_catalog.refused` — WARNING/INFO по смене вердикта, не каждый цикл; ingest
  публикует `reconciled|unavailable` через JSON-лог процесса; счётчик
  `agent_source_catalog_events_total{event, reason}` (включая cache hit/miss S81),
  панель `agent-overview`, алерт.
- **R8 — порт и проба.** Нового порта нет: оркестрация — composition, живая проба —
  существующий `PgSourceIntrospector` без нового SQL; диагностическая команда —
  read-only. `reconciliation` — версионированный JSONB (`version`, `verdict`,
  `compared_with`, `classes`, `counts`); DDL не менялся (поле зарезервировано S77).

### 4a.9. Рулинги S83 — CI-гейт активации рёбер (волна 3, 3.1)

Контекст: ADR-006 §4.2 задаёт жизненный цикл `draft → CI → active`, но исполнителя
гейта не было (BL-026): `ci_report` не заполнялся, активация ничем не проверялась.
S83 строит **gate runner** и **пробы по факту**; перевод `draft → active`, канал
`registry_writer`, DB-защита и финальные пороги — S84, тесты-матрица/канон-закрытие —
S85.

- **R1 — нового порта нет.** Потребитель один — CLI `apps/edge_ci_gate.py`; сборка —
  `composition/edge_ci.py` (шов composition, прецеденты D-052/S82/R8). Порты — для
  узлов FSM, не для офлайн-тулзы.
- **R2 — слои.** Политика вердикта — `domain/edge_ci.py` (VO отчёта, имена и
  фиксированный порядок проверок, коды причин, чистые `decide_verdict` /
  `types_compatible` / `fanout_matches` / `unique_sides` / `orphans_required`).
  SQL-пробы и реестр — `infrastructure/persistence/pg_edge_ci_probe.py`
  (`read_draft` / `measure` / `write_report`); снимок — существующий
  `PgSourceSnapshotReader`. Сборка — `composition/edge_ci.py`, CLI — `apps/`.
  Константы событий — в порту `Tracer`.
- **R3 — отдельная роль проб (решение владельца 2026-12-08, вариант A).** CI-пробы
  I-1 читают **данные** источника вне пользовательского запроса; ADR-013 §5 и
  research §9 требуют отдельной сервисной роли. `agent_ro` не годится: его
  RLS-политика требует `app.user_id`, подстановка чужого scope в аудит БД
  недопустима («тихие 0 строк» прошли бы гейт). Business-история `biz_0003_ci_probe_role`:
  роль `agent_ci_probe` (LOGIN, NOSUPERUSER, NOINHERIT), `default_transaction_read_only=on`,
  `statement_timeout='30s'`, `GRANT SELECT` по allowlist, RLS-политика
  `agent_ci_allowed_tables ... USING (true)`. Канал — `AGENT_CI_DSN` (Settings,
  `.env.example`, compose, `split-env.sh` — тот же data plane; CI — из шаблона).
  Вариант B (`agent_ro` + `SET LOCAL app.user_id`) отклонён владельцем.
- **R4 — одна транзакция на ребро.** Все пробы ребра — в одной
  `REPEATABLE READ, READ ONLY` транзакции (одно состояние данных); каждая проба —
  savepoint (сбой одной не рушит остальные); `SET LOCAL statement_timeout`;
  идентификаторы — только из ребра, проверенного снимком (`sql.Identifier`),
  значения не передаются; обе таблицы обязаны быть в allowlist `agent_data_sources`
  и в текущем снимке — иначе отказ **до** соединения с источником.
- **R5 — версионированный контракт `ci_report`.** `version=1`, `edge_id`,
  `edge_version` (passing-отчёт не должен активировать изменённое ребро),
  `verdict` (`passing|failing|error`), `checks[]` фиксированного порядка
  (`snapshot_freshness`, `allowlist`, `operator`, `columns`, `types`, `key_declared`,
  `uniqueness`, `orphans`, `fanout`, `value_overlap`, `join_probe`), `snapshot_revision`,
  `ds_id`/`schema_name`/`conn_ref`, `probe_role`, целые `cost`, `errors[]`
  (`check/code/sqlstate` без текста исключений), `probed_at` и fingerprint;
  доли — парами целых `sampled/matched`. Коды причин (fix-волна ревью S83):
  `column_count_mismatch` (ключ пуст/длины сторон разошлись), `schema_mismatch`
  (объявленная схема ≠ схема канала проб), `rights_unavailable` (реестр прав
  недоступен), `probe_role_mismatch` (канал проб не под `agent_ci_probe`);
  причина чтения снимка различается (`snapshot_missing|snapshot_incomplete|
  snapshot_unavailable`). `errors[].sqlstate` может нести сентинелы
  `unknown`/`unavailable`, когда SQLSTATE нет (сбой до SQL/лимит) — поле названо
  исторически, потребитель S84 читает `code`.
- **R6 — идемпотентность.** «Тот же отчёт» — равенство детерминированной части
  (время, `elapsed_ms` и оценки `reltuples` исключены). Писатель сначала читает
  `status`/`version`/текущий fingerprint **`SELECT … FOR UPDATE`**, и только при
  отличии выполняет `UPDATE … SET ci_report` при `status='draft' AND
  version=<прочитанная>`. No-op-UPDATE недопустим: statement-триггер
  `settings_version` стреляет и при нуле затронутых строк, двигая `graph_version`
  (дефект, воспроизведённый ревью S83). `probed_at` — момент формирования отчёта,
  а не «время последней проверки»: при неизменном fingerprint отчёт не
  переписывается и `probed_at` не обновляется.
- **R7 — fail-closed.** `failing` — проверка выполнена и опровергла заявку;
  `error` — проверить нельзя: источник недоступен, timeout, сбой пробы, cost-guard,
  снимок `stale|incomplete|missing|unavailable|unknown` (проба S82 переиспользуется
  как есть). `skipped` (уточнение реализации) — проверка не применима, потому что
  статика уже опровергла заявку (иной оператор, нет колонки, таблица вне allowlist);
  `skipped` не двигает вердикт, иначе опровергнутая заявка давала бы `error` вместо
  честного `failing`. Уточнения fix-волны ревью S83: опровергнутый allowlist
  сохраняет `failing` и не перетирает свежесть снимка; недоступный реестр прав —
  `error` (`rights_unavailable`), а не приговор таблице; сбой чтения снимка не
  маскирует `passing`-свежесть, но зависимые проверки — `error` с причиной;
  несовпадение объявленной схемы с каналом проб — `error` до соединения; канал проб
  под чужой ролью — `error` (`probe_role_mismatch`) до измерений. Выход CLI: 0 — все
  `passing`, 1 — есть `failing`, 2 — есть `error`/сбой тулзы (`make` возвращает 2
  на любом падении рецепта — семантика make).
- **R8 — cost-guard и доказательства.** Полный скан без предела не запускается:
  bounded-count (`LIMIT cap+1`) доказывает размер таблицы, превышение —
  `cost_guard_refused` (`error`). Уникальность `passing` — PK/UNIQUE снимка ровно по
  ключу или полный `COUNT(*) = COUNT(DISTINCT key)`; выборочная проверка уникальности
  → `error`. Fan-out меряется в **обе** стороны; `1:n` при измеренной `1:1` —
  `failing` (дрейф виден). Пороги/таймаут — Settings с «почему» (`EDGE_CI_MAX_SCAN_ROWS`
  200 000, `EDGE_CI_OVERLAP_ROWS` 1000, `EDGE_CI_PROBE_TIMEOUT_S` 5 s); финальные
  значения и замеры — S84. Уточнение реализации: `reltuples` — информативная оценка,
  а не условие запуска (неизвестная статистика не блокирует — решение принимает
  bounded-count; «непроверенное не бывает passing» сохранено). Для `n:m` сироты
  обязательны с обеих сторон — осознанная строгость: несматченные строки любой
  стороны означают, что заявленная связь не подтверждена данными целиком.
- **R9 — PII.** Все пробы, касающиеся значений, — агрегаты **на источнике**: наружу
  уходят числа, доли парами целых и булевы; ключей/кортежей/строк данных через
  соединение нет, SQL с литералами не логируется. Остаточный риск (движок сканирует
  PII-ключ, значения не покидают источник) — docs/RISKS.md R-S7.
- **R10 — канон тем же коммитом.** ADR-006 §4.2 (перечень проверок/протокол),
  ADR-013 (этот раздел), security §2.1/§3, observability (события `edge_ci.*`),
  RISKS R-S7, ER v1.21 (формат `ci_report`), onboarding-kit §1 (роль проб),
  DECISIONS D-055.

### 4a.10. Рулинги S84 — активация `draft → active`, DB-защита и cost-guard (волна 3, 3.2–3.3)

Контекст: S83 наполняет `ci_report` по `draft`-ребру, статус не меняет. ADR-006 §4.2
требует активации только по passing-отчёту владельцем через ревью; у `registry_writer`
нет `SELECT` на `agent_relationships` (control baseline: INSERT/UPDATE без SELECT),
поэтому клиент не может прочитать отчёт обычным запросом. S84 замыкает цикл: команда
активации, DB-защита и cost-guard; тест-матрица и закрытие feat-038 — S85.

- **R1 — механизм: SECURITY DEFINER `agent_activate_edge(edge_id)`.** Владелец —
  владелец таблицы; `EXECUTE` — только `registry_writer`, `PUBLIC` отозван; грант
  `SELECT` роли не расширяется (ADR-005 §4, прецедент S07). `search_path` зафиксирован
  (`pg_catalog` — без `public`: `pg_temp` всё равно просматривается первым, поэтому
  отношения только `public.*`/`pg_catalog.*`; харденинг `ctrl_0008`), динамического
  SQL нет, аргумент — только `edge_id`: отчёт читается функцией, а не клиентом. Тело — `SELECT … FOR UPDATE`, проверки, один
  `UPDATE`; отказ — `RAISE` до UPDATE (no-op-UPDATE двигал бы `graph_version`,
  §4a.9/R6). Условия: `status='draft'`; отчёт v1, `verdict='passing'`, `edge_version`
  = версии ребра, `snapshot_revision` = текущей ревизии снимка источника,
  `join_operator='='`. Свежесть источника S82 (возраст/живая ревизия) проверяет
  composition до вызова и требует `ok` (fail-closed для операторской команды).
  `version` не инкрементируется (W1: активация — не правка контракта, иначе
  `ci_report.edge_version ≠ version`); проставляется `reviewed_at`, ответственный —
  роль канала в событии, новой колонки нет.
- **R2 — политика `ctrl_0007`.** CHECK `status <> 'active' OR join_operator = '='`
  (контракт v1, BL-050(c), обещан ADR-006 §4.2) — для всех ролей. BEFORE INSERT OR
  UPDATE триггер гейтит переход/вставку в `active` тем же условием; исключений по
  роли нет (сиды 0001 вставлены раньше ревизии, обход — только `ALTER TABLE …
  DISABLE TRIGGER` внутри миграции). W5: изменение `ci_report` не владельцем таблицы
  отклоняется (у роли UPDATE на всю таблицу — иначе отчёт подменяем в обход CI).
  W7: правка проверяемых CI колонок (`left/right table|columns`, `join_type`,
  `join_operator`, `cardinality`, `fanout_guard`) у active-ребра допустима только с
  одновременным понижением в `draft`. Условие активации — одна функция
  `edge_activation_refusal` (DRY для триггера и активатора).
- **R3 — канал `REGISTRY_WRITER_DSN`.** Опциональный `SecretStr("")` в
  `CONTROL_DSN_FIELDS` (endpoint control plane и уникальность учётки — общий
  валидатор карты DSN); контейнерного DSN и строки в compose нет — активатор
  хостовый CLI, канал записи в runtime не попадает. Роль сверяется composition-
  билдером (учётка DSN) и адаптером (`current_user`) до вызова функции. `.env.split`
  наследует ключ (`split-env.sh`), CI — из шаблона `.env.example`.
- **R4 — cost-guard.** Только `Settings`: `EDGE_CI_MAX_SCAN_ROWS` (200 000, верх
  1 000 000), `EDGE_CI_OVERLAP_ROWS` (1000), `EDGE_CI_PROBE_TIMEOUT_S` (5 s ≤ 30 s),
  новый `EDGE_CI_MAX_EDGES_PER_RUN` (50, 1..500) — прогон без `EDGE` сверх предела
  отказывает до проб. `reltuples` остаётся информативной оценкой, не условием запуска
  (W6): решение принимает bounded-count, гейт по оценке давал бы ложные отказы.
- **R5 — слои и порт.** Нового порта нет (прецедент §4a.9/R1): коды и префиксы
  отказов — `domain/edge_ci.py`; вызов функции — `infrastructure/persistence/
  pg_edge_activator.py`; сборка и события — `composition/edge_ci.py`
  (`EdgeActivator`, `build_edge_activator`); CLI — `apps/activate_edge.py`
  (`make activate-edge`), импортирует только composition. События
  `edge_ci.activated|refused` (observability v1.21).

Findings canon-check закрыты до кода: W1 (версия), W2 (канон в коммитах S84, не S85),
W3 (перечень каналов — DECISIONS D-051, не ADR-005), W4 (негативные проверки — под
`REGISTRY_WRITER_DSN` и `has_function_privilege`), W5/W7 (политика триггера),
W6 (`reltuples`).

**Fix-волна ревью S84 (Critical).** `ctrl_0007` исполнялась с `SET search_path =
pg_catalog, public` и неквалифицированными именами отношений: `pg_temp` просматривается
раньше постоянных схем, поэтому `registry_writer` (`CREATE TEMP` по умолчанию) мог
подменить `pg_class`/`agent_source_snapshots` временными таблицами — обход W5 и
проверки свежести снимка. Харденинг — `ctrl_0008_edge_activation_hard`
(`search_path = pg_catalog`, полная квалификация); `ctrl_0007` не правится (D-028).
Регресс — `test_temp_tables_do_not_bypass_activation_guard` (падает на до-фиксовых
определениях — проверено downgrade'ом); дополнительно — `lock_timeout` в активаторе и
fail-closed при сбое пробы свежести.

### 4a.11. S85 — тест-матрица и закрытие волны 3 (3.4)

Миграций нет: объекты и защита — S84 (§4a.10). S85 закрывает волну 3 фактом
прогона, не новым кодом поверхности:

- **Матрица** (unit + integration, обе топологии) — статика (колонки/типы/оператор),
  пробы (uniqueness/orphans/reverse fan-out/value-overlap/join-probe), fail-closed
  (недоступный источник, cost-guard, `error`-отчёт), активация и DB-защита
  (temp-двойники, права, прямой UPDATE). Файл `src/tests/integration/
  test_edge_ci_gate.py` в `SUBSET` `scripts/check-topologies.sh` — split не
  скипает набор. Найдена и исправлена несогласованность: пробы запускались и при
  несовместимых типах, превращая `failing` статики в `error`; `_can_probe`
  теперь требует и `types=passing`.
- **Закрытие:** BL-026 (гейт активации) и BL-050(c) (оператор `=`) закрываются
  по результатам `make verify-feature` (факт S83–S84); BL-056 (радиус проверки) —
  решение владельца, не закрыт.
- **Канон:** ADR-006 v1.18 (§4.2/§4.4), этот ADR v1.13, observability без новых
  алертов (только существующие события `edge_ci.*`), RISKS R-S7, ARCHITECTURE /
  c4-l2 (gate/activator в карте), onboarding-kit §6 (runbook). FK-evidence —
  BL-105, не реализовано.
- **Не входит:** cutover `DB_TOPOLOGY=split` — S86; `hw-06/**`/`milestone/v5`
  не меняются (D-037).

### 4a.12. S86 — cutover: split становится дефолтом (D-054, D-057)

Финальная сессия BL-067. Код поверхности не меняется: переключаются дефолты и
схема окружения, критерии §5 подтверждаются прогонами (evidence — отчёт S86).

- **R1 — один дефолт `split`.** `Settings.db_topology = "split"`; compose-fallback
  `${DB_TOPOLOGY:-split}`; `.env.example` — split-карта. `single` не удаляется:
  co-located профиль якорей ДЗ и однотопологического прогона.
- **R2 — env-схема.** `.env` — split-карта (мастер, секреты вне git); `.env.single`
  генерируется `scripts/single-env.sh` (все каналы → `5432`/`postgres`),
  `.env.split` и `split-env.sh` выведены. Single-цели (`infra-up`,
  `infra-migrate`, `infra-gateway-up`, ingest/reconcile/index/sync) читают
  `$(ENV_FILE)` (дефолт `.env`); `ENV_FILE=.env.single make …` — co-located профиль.
  Split-цели (`infra-split-*`, `infra-split-gateway-up`) читают `.env` напрямую.
  Так семантика имён single-целей сохраняется (план §2.2), а split больше не
  требует второго env-файла — «или» плана S86 закрыто.
- **R3 — строгость БД в тестах.** Недоступная БД — FAIL только при явном запросе
  топологии (переменная в окружении процесса до загрузки `.env`:
  `check-topologies.sh`, CI, `HW06_SMOKE_TOPOLOGY=split`). Split из `.env` без
  инфры — skip с причиной (restartable `./init.sh`); half-stand (control есть,
  business нет) — FAIL всегда (R6 S75). Регрессы: `test_topology_gate.py`.
- **R4 — `db_migrate` fail-closed по карте DSN.** Отказ и при явном
  `DB_TOPOLOGY=split`, и когда `POSTGRES_DSN`/`AGENT_RO_DSN` указывают на разные
  endpoint'ы при отсутствии переменной: env-дефолт не включает co-located-механику
  (fail-open закрыт). Регрессы: `test_db_migrate.py`.
- **R5 — CI.** main job — split: `.env` из шаблона, `docker compose --profile split
  up`, `make infra-split-migrate`, ingest, `bash init.sh` (шаг задаёт `DB_TOPOLOGY=split`
  явно — R3, без этого split из `.env` дал бы skip вместо FAIL); затем шаг co-located профиля `make check-topologies-single`. Зелёный CI
  PR реинтеграции в `milestone/mvp` — обязательное условие merge (D-034 проходит
  процедурно, protection не платим).
- **R6 — `make hw06-smoke`** дефолт — split; single воспроизводит якорь через
  `.env.single`. Критерий §5 «smoke зелёный в обеих топологиях» — evidence S86.
  Eval-критерий §5 измерен честно: split и single дали **идентичный** набор
  (`broken = q01/q12/q21`, `unanswered 0.3448 ≤ baseline 0.4138`); падения
  воспроизводятся кодом тега `hw-06` (cfe5c9b) на чистом томе — причина в среде
  LM Studio (веса/версия модели изменились после пина 2026-12-03), не в split,
  не в V6-коде. Условие «сломано = ∅» **не выполнено**; рулинг владельца D-059: перепин
  baseline с хешем среды, критерий волн после cutover — «нет новых broken относительно
  текущего пина; `unanswered ≤ baseline`; ACL-leak = 0»; дрейф планировщика
  q01/q12/q21 — BL-109 (P1). **Перепин исполнен S88:** baseline на среде
  `qwen3.8-9b` (`df13d660…`, Q4_K_M) + `bge-m3` (`950f4a8e…`), датасет `hw06` v2
  (blob `9a28d70b…`), ревизия `0bff997`, `report_sha256` `65674636…`; контрольный
  split-прогон — 0.5833/0.1667/0.4375, `broken = q01/q12/q21` (среда, не код),
  `unanswered 0.3448`, ACL-leak 0; повтор single против нового пина — diff пуст
  (29 unchanged), метрики идентичны; старый пин сохранён (`baseline-s55/`).
  Evidence — отчёты S86 и S88 (§4a.12 R6).
- **R7 — rollback.** `DB_TOPOLOGY=single` + co-located карта (`.env.single`):
  `ENV_FILE=.env.single make infra-up infra-migrate ingest-source-catalog`;
  `make infra-obs-up`; `ENV_FILE=.env.single make infra-gateway-up`;
  `make hw06-smoke HW06_SMOKE_TOPOLOGY=single`. Тома не удаляются (`down -v`
  запрещён, D-048); business-PG гасится `make infra-split-down`.
- **R8 — канон и BL-067.** ADR-013 (этот §), ADR-003 as-is/v2.5, ADR-012 v1.5
  (split-дверь), ARCHITECTURE (as-is), план v6 (§3/§5 ✅), onboarding-kit (runbook
  cutover/rollback), `.env.example`, D-057; BL-067 закрывается cutover'ом.
- **R9 — не входит.** Правки `hw-06/**` (D-037) и `milestone/v5`; merge/push
  milestone-ветки — только по команде владельца (D-049); удаление томов.

### 4a.13. S89 — точность DDL-снимка: typmod, identity, CHECK (BL-100/098, D-028)

Снимок `ctrl_0003` хранил `data_type` без typmod и не хранил identity/CHECK —
DDL-доки честно теряли точность (§4a.6 R1). Сессия расширяет снимок аддитивно и
**supersede §4a.6 R1** («схему под них не расширяем») и **§4a.4 R5** («только
`information_schema.columns`»); прочие рулинги §4a.4/§4a.6 в силе.

- **R1 — аддитивные поля.** `ctrl_0009_snapshot_ddl_fidelity`
  (+ уточнение `ctrl_0010_source_identity_pair` — жёсткая пара identity,
  S89-ревью I-1):
  `agent_source_columns.type_modifier` (`pg_catalog.format_type(atttypid,
  atttypmod)`), `is_identity`, `identity_generation`; `agent_source_constraints.
  definition` (`pg_get_constraintdef`, только `contype='c'`). Все колонки nullable:
  строки старых снимков читаются и рендерятся как раньше (D-028; применённые
  ревизии не правятся). Форма зафиксирована CHECK: генерация — `ALWAYS|BY DEFAULT`,
  генерация ↔ флаг identity обязательны парой (`TRUE`+форма либо `FALSE`/`NULL`+NULL;
  строка v1 — `NULL/NULL`), `definition` — только у CHECK-строки.
- **R2 — ревизия `v2:`.** Состав hash-контракта снимка расширен → новая ревизия
  того же мира (`_REVISION_PREFIX = "v2:"`). Старый v1-снимок не совпадает с
  живой `v2:`-ревизией: гейт свежести даёт `revision_mismatch` → отказ 503 до
  `make ingest-source-catalog` (§4a.8 R6). Ingest и `make index-knowledge` —
  обязательные шаги той же волны эксплуатации.
- **R3 — `data_type` не подменяется.** Базовый `information_schema.columns.
  data_type` остаётся входом семейств `types_compatible` CI-гейта (ADR-006 §4.2);
  typmod — отдельное поле рендера. Регресс: `numeric(12,2)` как вход семейств дал
  бы `unknown` и ложную несовместимость совместимой пары.
- **R4 — только CHECK.** `pg_get_constraintdef` снимается для `contype='c'`;
  PK/UNIQUE рендерятся из ключевых колонок, FK по-прежнему не отдаётся (§4a.4 R4,
  §4a.6 R5). DDL-рендер — именованные фрагменты (BL-098): `GENERATED ALWAYS|BY
  DEFAULT AS IDENTITY`, тип с typmod, `CONSTRAINT <name> CHECK (...)`; identity без
  формы генерации — отказ (дефект снимка, не тихая потеря). Предикат CHECK —
  текст источника и не нормализуется: при quoted mixed-case идентификаторах
  имена внутри предиката остаются как отдал PostgreSQL, тогда как таблица/колонки
  рендерятся с нормализованными lower-case именами снимка. Ограничение осознанное
  (точность предиката важнее; внешние quoted-источники — кандидат в беклог).
- **R5 — CHECK — недоверенный текст источника.** Предикат попадает в промпт и
  индекс: границы прав/allowlist те же (только объявленные таблицы), но текст
  считается недоверенным (security §2.1); guard `check_declared_references`
  остаётся второй линией — совпадение имени объявленной таблицы в предикате или
  комментарии по-прежнему fail-closed (остаточный риск, политика — BL-101/S90).
- **R6 — evidence.** `make check-topologies` (split/single), ingest идемпотентен
  (повтор — noop), DDL-доки переиндексированы, smoke split PASS; eval-after против
  пина S88 — нет новых broken, `unanswered ≤ 0.3448`, ACL-leak 0. Канон тем же
  коммитом: этот §, model-card §3, security §2.1, ER v1.23, quality-document,
  RISKS; BL-100/098 закрыты.

### 4a.14. S90 — evidence очереди FK-кандидатов и политика подавления комментариев (BL-105/101)

Очередь `agent_fk_candidates` (§4a.5) несла только идентичность кандидата, а
комментарий источника мог уронить индексацию упоминанием чужой таблицы. Сессия
добавляет измеренные доказательства кандидатов и точечную control-политику
подавления комментариев. Суперсессия: **§4a.6 R5** («снимок под DTO S78 без новых
полей») — снимок получает аддитивное поле `suppressions`; прочие рулинги §4a.5/
§4a.6 в силе.

- **R1 — evidence-таблица.** `ctrl_0011_fk_candidate_evidence`:
  `agent_fk_candidate_evidence(candidate_id bigint REFERENCES agent_fk_candidates
  ON DELETE NO ACTION, snapshot_revision, fingerprint, verdict, checks jsonb,
  cost jsonb, errors jsonb, created_at)`; `UNIQUE (candidate_id,
  snapshot_revision, fingerprint)`; append-only триггером (писатель — сервисный
  `POSTGRES_DSN`, грантов агентным ролям нет). Денормализации идентичности нет:
  она живёт в очереди (одна истина).
- **R2 — идемпотентность.** `INSERT … ON CONFLICT ON CONSTRAINT … DO NOTHING`;
  fingerprint — sha256 детерминированной части evidence (без `elapsed_ms`/
  `estimated_*`). Повтор на том же снимке/данных даёт `unchanged`, смена данных —
  новую строку (история не затирается). Триггер `settings_version` не вешается:
  кандидаты в граф не входят.
- **R3 — контракт `fk_candidate_evidence` v1.** Отдельный от `ci_report`: у
  кандидата нет версии ребра; проверки фиксированного порядка — типы ключа
  (статика снимка), value-overlap, join-probe; наружу только агрегаты, без
  значений ключей и PII. Evidence не активирует ребро и не меняет `status`.
- **R4 — общий измеряющий шаг.** `PgEdgeCiProbe.measure_candidate` на том же
  адаптере (не синтетический `EdgeDefinition`): общая преамбула транзакции
  (`agent_ci_probe`, `REPEATABLE READ READ ONLY`, `statement_timeout`) и
  bounded-count обеих таблиц **до** overlap; side/orphans/fan-out не измеряются —
  ранжированию не нужны и удваивали бы стоимость.
- **R5 — слои и лимиты.** Domain — VO evidence + чистая `rank_candidates`
  (порядок групп: `passing` → `failing` → `error` → неизмеренные; внутри
  `passing`/`failing` — убывание доли overlap, затем `candidate_id`;
  `error`/неизмеренные — по `candidate_id`; измеренная доля у `error` порядок не
  меняет); infrastructure — SQL; composition — runner; apps — флаг. Отдельный
  `EDGE_CI_MAX_CANDIDATES_PER_RUN`; коды выхода: 0 (включая `failing` — нормальный
  исход кандидата), 2 — error/сбой. Кандидат, чьей таблицы нет в снимке, —
  отказ снимка на весь прогон (`snapshot_incomplete`, fail-closed), а не тихий
  пропуск: измерять по устаревшей/неполной картине нельзя.
- **R6 — политика подавления.** `ctrl_0012_source_suppressions`:
  `agent_source_suppressions(ds_id, schema_name, table_name, column_name NULL =
  таблица, kind IN (table_comment|column_comment), content_sha256 NOT NULL,
  reason/decided_by/decided_at NOT NULL)`; уникальность — два partial index
  (таблица/колонка). `content_sha256` — пин точного текста: смена комментария
  источника возвращает fail-closed («подавляется конкретный комментарий, не
  таблица»). Default — пустая политика, ничего не подавляет; грантов агентным
  ролям нет; `action` не вводится (одно действие, KISS).
- **R7 — путь и guard.** `PgSourceSnapshotReader` читает политику в той же
  транзакции (аддитивное `SourceSnapshot.suppressions`) → фильтр
  `_comment_lines_with_policy` в `snapshot_ddl_documents`; guard
  `check_declared_references` **не меняется**. Кураторские описания и CHECK-
  предикаты политика не покрывает. Аудит: поля политики + счётчик подавлений в
  выводе `index-knowledge` (Tracer у индексатора нет). Коллизия имени колонки с
  именем чужой таблицы — отдельно (BL-110), guard не ослабляется.

## 5. Последствия

**Положительные:**

- Решение зафиксировано до реализации — прецедент ADR-011 («решение сейчас — реализация
  позже, чтобы ядро не пришлось переделывать»).
- ARCH-GATE'ы сессий до волн видят согласованное состояние: ADR-013 (принятая топология)
  + ADR-003 §2/§4 (живая система) — без конфликта статусов.
- Поведенческие риски разделения закрываются eval-сетом ДЗ-06 до рефакторинга (R-P1).

**Отрицательные / риски:**

- Период «решение ≠ код»: два инстанса канона до волн; снимается суперсессиями §8.2
  тем же коммитом, что код волн.
- Окно реализации зависит от даты заморозки ДЗ-06 — при сдвиге пересчитывается (revisit).
- **Ingest — обязательный шаг эксплуатации (S82):** снимок устаревает по определению;
  без `make ingest-source-catalog` (и `make index-knowledge` для DDL-доков) путь ответа
  fail-closed (`source_catalog_unavailable`). Это осознанная цена «не отвечаем по
  старой схеме»; runbook — onboarding-kit §5, smoke выполняет ingest до прогона.
- **Живая проба — дополнительная нагрузка на источник:** периодическая интроспекция
  метаданных под `agent_ro` (тот же ритм, что capability-check) и только скоуп реестра;
  бизнес-строк/PII нет.

**Revisit-триггеры:**

- Сдвиг или отмена ДЗ-06 — пересмотр окна и порядка волн (BL-067).
- Ранний внешний datasource (ADR-011 `SourceCatalog`) или заказчик с чужой схемой
  (BL-013) — волна 2 выносится досрочно.

### Compliance, Security & Ethics

- Рубеж 5 на внешнем источнике ослабевает молча, если контракт не закреплён: обязательства
  R7(а)–(в) — onboarding-kit (спецификация `docs/onboarding-kit.md`, S35; проба —
  S76/BL-067 1.5: `capability.fail` + отказ прогона), `SET LOCAL transaction_read_only`
  (сделано, S45); подключение внешних БД (ADR-011) — волна 2.
- CI-пробы I-1 (nvidia-report:75-78) читают данные вне пользовательского запроса —
  отдельная сервисная роль, PII-значения вне проб, cost-guard обязателен (волна 3).
- Секреты без изменений: DSN обоих плоскостей — `.env`/Vault, в код не попадают (AGENTS.md).

## 6. Ссылки

- Отчёт research S44: [solution/research/db-separation.md](../../solution/research/db-separation.md)
- Референс NVIDIA Auto Ontology: [docs/nvidia-report.md](../nvidia-report.md) (I-7 — eval-фикстуры; I-1 — CI-гейт)
- BL-067 (трекер волн), BL-047 (прецедент строки отсрочки), ADR-011 (прецедент «решение сейчас — реализация позже»)

## Трассировка

- **v1.17 (2026-12-09):** §4a.14 — рулинги S90 (evidence очереди FK-кандидатов:
  `ctrl_0011`, `--fk-candidates`, ранжирование; политика подавления комментариев:
  `ctrl_0012`, `content_sha256`-пин, фильтр DDL-рендера; supersession §4a.6 R5);
  ER v1.24 (evidence) / v1.25 (suppressions), ADR-006 §4.4 v1.19, security §2.1,
  observability, onboarding §5/§6, RISKS R-S7; BL-105/101 закрыты, BL-099(3) → BL-110.
- **v1.16 (2026-12-09):** §4a.13 — рулинги S89 (точность DDL-снимка: `type_modifier`/
  `is_identity`/`identity_generation`/`definition`, `ctrl_0009`, ревизия `v2:`,
  supersession §4a.6 R1 и §4a.4 R5); ER v1.23, model-card §3, security §2.1, RISKS;
  BL-100/098 закрыты.
- **v1.1 (2026-12-06):** дополнение §4a — переходный режим `DB_TOPOLOGY`, две истории
  с S73/конвертация тома, критерии cutover, якоря ДЗ; решения владельца по ревью архитектора.
- **v1.4 (2026-12-07):** §4a.3 — рулинги S77 (снимок каталога источника, `ctrl_0003_source_snapshot`,
  ER v1.17, security §2.1).
- **v1.5 (2026-12-07):** §4a.4 — рулинги S78 (интроспекция источника со скоупом,
  `PgSourceIntrospector`, GRANT-дрейф, резолв `conn_ref` в composition).
- **v1.6 (2026-12-07):** §4a.5 — рулинги S79 (ingest-снимок `v1:`+sha256, идемпотентность
  no-op/ре-активация/новая строка, очередь `agent_fk_candidates`, `ctrl_0005`, писатель
  `POSTGRES_DSN`; ER v1.18, ADR-006 §4.4, security §2.1).
- **v1.9 (2026-12-07):** §4a.8 — рулинги S82 (reconciliation «объявлено/физика/гранты»,
  `incomplete`-строки, гейт свежести возраст + `revision_mismatch`, Settings-порог,
  события/метрики); §4.3/§5 — слепое окно TTL и обязательность ingest; ER v1.20,
  security §2.1, observability §2.2/§2.3.
- **v1.7 (2026-12-07):** §4a.6 — рулинги S80 (DDL-доки из текущего снимка,
  `source_snapshot_reader`, сид `ctrl_0006_desc_seed`, `make check-topologies`);
  ER v1.19, model-card §3, Makefile.
- **v1.8 (2026-12-07):** §4a.7 — рулинги S81 (каталог из снимка
  `SnapshotCatalogCache` + A-lite по ревизии, удаление live-адаптеров A′,
  интроспекция под `agent_ro`, `biz_0002_revoke_planner_grants`, удаление
  `AGENT_CATALOG_DSN`; security §2.1, ADR-005, c4-l2, observability).
- prd §3: пересмотр «не-цели №1» — суперсессией при реализации (R10), не этим ADR
- FR-6 (рубежи), FR-13 (кэш вопросов: ключ — ревизия снапшота после split, §4.3)
- RISKS R-P1 (eval-сет), R-Q6 (fan-out — вне затронутого)
