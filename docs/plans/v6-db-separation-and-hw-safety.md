# V6 — план: разделение control plane / data plane + безопасность прогонов ДЗ

- **Статус:** ревизия 4 (2026-12-06): решения владельца по ревью архитектора приняты — §7 (п. 9 — ветка разделения); план готов к старту после подготовки P
- **Дата:** 2026-12-06
- **Владелец:** пользователь (решения), агент (исполнение)
- **Веха:** V6 (выпускная), ветка `milestone/mvp` (отпочкована от `milestone/v5`)
- **Источники:** [ADR-013](../adr/ADR-013-db-separation.md) (принят), [research S44](../../solution/research/db-separation.md) §5–§10 (SoT), [BL-067](../../solution/backlog/BL-067-db-separation-waves.md), [observability.md](../observability.md), [prd.md](../prd.md) FR-6/FR-11/FR-13, [security.md](../security.md) §2.1, D-011, D-037, D-041, R6/R8/R10.
- **Не является:** ADR. Топология решена ADR-013; переходный режим и критерии cutover требуют дополнения к ADR-013 (см. §7).

## 1. Цель и границы

**Цель:** реализовать принятую ADR-013 топологию «две БД» (control plane — БД агента, data plane — бизнес-источник) волнами 0–3; при этом **не сломать прогоны ДЗ** (прежде всего ДЗ-06), которые владелец будет запускать и проверять перед сдачей.

**В скоупе:**
- BL-067 волны 0–3 по research §9: антисцепки, реестр источников/два DSN, две истории Alembic, hardened executor, `SourceCatalog`, CI-гейт через источник.
- Переходный режим: **две истории с S73**, single = обе истории на одном PG (co-located), split = те же истории на двух PG; различия только в карте DSN.
- Якоря и smoke-проверки для прогонов ДЗ.

**Вне скоупа:**
- Мультиисточниковость/routing по `ds_id` (рулинг R9: один data plane для пользовательского SQL).
- Переписывание замороженных артефактов `hw-01…hw-06` (D-037) и ветки `harness/hw-06-artifacts`.
- Managed-инфраструктура, k8s, внешние облачные БД (стенд — локальный compose).

**Предусловия старта волн:**
1. ~~Рулинг владельца по R6/заморозке~~ — **принято 2026-12-06**: заморозка = тег + запрет правок, кроме hotfix-сессии от `milestone/v5` с forward-merge в `milestone/mvp`.
2. Дополнение к ADR-013 (переходный `DB_TOPOLOGY`, две истории с S73, критерии cutover) — **оформлено в S69 (P): ADR-013 §4a, D-048**.
3. Инвентарь миграций до **0015** (не 0010): 0011 (RLS) и 0012 (revoke `set_config`) разложить по плоскостям до S73.
4. Eval-baseline с пином ревизии/модели/датасета — **вне** `hw-06/` (см. §5).
5. Якоря ДЗ проверены контрольным прогоном (см. §2.1).

## 2. Два мира: ДЗ и V6

| Мир | Где живёт | Что гарантирует |
|---|---|---|
| **Прогоны ДЗ** | git worktree на неизменяемых якорях (теги/ревизии) | Команды из `hw-06/README.md` воспроизводятся на ревизии сдачи; V6-работы на них не влияют |
| **Разработка V6 (разделение БД)** | Интеграционная ветка `feature/db-separate` (от `milestone/mvp`) и рабочие ветки от неё | Волны BL-067 0–3 и cutover; merge в `milestone/mvp` — только после полного завершения разделения (D-049); на `milestone/v5` и `hw-*` не пишем |

### 2.1. Якоря ДЗ

Правило: **тег = последняя правка каталога `hw-NN/`**, а не tip вехи (финальные правки артефактов часто не входят в milestone-ветку). Контроль в P: `hw-06` — живой smoke, остальные — проверка содержимого тега (`git ls-tree`); live-прогон якорей — при сдаче (P2, волна G), в отдельных worktree.

| Артефакт | Якорь | Почему |
|---|---|---|
| ДЗ-06 | тег `hw-06` → ревизия сдачи: tip `milestone/v5` (`cfe5c9b`, включает `182d96f`) после контрольного прогона. **`22ebee0` — только ревизия прогонов**, каталога `hw-06/` там нет (0 файлов) | все 18 файлов `hw-06/` добавлены после `22ebee0`; последняя правка — `182d96f` |
| ДЗ-05 | `hw-05` → `aedd6df` (последняя правка `hw-05/`; tip `milestone/v4` её не содержит) | 9 отличий `hw-05` от v4 |
| ДЗ-04 | `hw-04` → `25147f6` (входит в `milestone/v3`) | последняя правка; совпадает с v3 |
| ДЗ-03 | `hw-03` → `460c816` (последняя правка; tip `milestone/v2` её не содержит) | 8 отличий `hw-03` от v2 |
| ДЗ-02 | не якорится — D-041 (BL-044 закрыт, ДЗ сдано) | тег не ставится |

**Взаимоисключение стендов:** V6-стенд и worktree ДЗ используют одинаковые `container_name`/порты (`hw-text2sql-postgres`, `127.0.0.1:5432`). Перед прогоном ДЗ — `make infra-down` (и `infra-obs-down`/`infra-gateway-down`) на V6-стенде; `.env` копируется в worktree вручную (вне git).

### 2.2. Переходный режим и cutover

**Решение по ревью (вариант 1):** две истории Alembic **с S73**, single = обе истории на одном PG.

| Режим | Что запускается | Миграции | DSN |
|---|---|---|---|
| `split` (**дефолт после cutover S86**) | два PG (`5432` + `5433`) | те же две истории на разных инстансах | `.env` — split-карта (`AGENT_RO_DSN` → 5433) |
| `single` (co-located профиль якорей) | один PG (`5432`) с обеими историями (co-located) | control baseline + business baseline, `stamp` на существующем томе | `.env.single` (`scripts/single-env.sh`), все каналы → 5432 |

Правила:
- команды `make infra-up`, `make infra-migrate`, `make infra-gateway-up`, `make infra-obs-up` **сохраняют имена и семантику** single-режима (после cutover — через `ENV_FILE=.env.single`); split — цели/профиль `infra-split-*` на `.env`;
- порядок работ волны 1: **1.1 → 1.3 → 1.2 → 1.4** (сначала карта DSN, потом истории/конвертация тома, затем реестр подключений и compose/CI);
- одноразовая конвертация существующего тома: `stamp` control baseline + business baseline; отзыв унаследованных грантов планёра на бизнес-таблицы — **не** в 1.3, а отдельной миграцией бизнес-истории в 2.6 (до каталога из снимка грант нужен `columns_catalog`, `pg_columns_catalog.py`); зафиксировать в отчёте сессии;
- применённые миграции не правятся (D-028); новые — только новыми файлами;
- `make infra-down`/`infra-obs-down` не удаляют volume; `down -v` запрещён;
- с S75 критерий обеих топологий — `make check-topologies` (после S86 — split первым, затем single; fail-closed; `make check` остаётся быстрым однопроходным гейтом по env); `make hw06-smoke` — режимы `single|split|both` (дефолт split с S86);
- cutover — отдельная сессия S86 по runbook (§5), исполнен 2026-12-09 (D-054/D-057).

## 3. Очередь работ

| Этап | Сессии | Содержание | Оценка |
|---|---|---|---|
| **P** | подготовка | теги ДЗ (после контрольного прогона), eval-baseline с пином, инвентарь миграций до 0015, `make hw06-smoke`, рулинг по R6/ADR-013 | 0,3–0,5 |
| **0** | S68 | Loki + Alloy, дашборд логов (не касается БД) | 1 |
| **1** | S70–S76 | BL-067: волна 0 + волна 1 | 8–10 |
| **2** | S77–S82 | BL-067: волна 2 — `SourceCatalog`, снимок, ingest, reconciliation, **кэш каталога** — ✅ S77–S82 (feat-037 passing 2026-12-07) | 6,5–8,5 |
| **3** | S83–S85 | BL-067: волна 3 — CI-гейт через источник, закрывает BL-026 — ✅ S83–S85 (feat-038 passing 2026-12-09) | 4–4,5 |
| **C** | S86 | cutover: split — дефолт сразу (без переходного периода), обе топологии зелёные, критерии §5 — ✅ S86 (2026-12-09) | 0,5–1 |
| — | далее | [план после разделения](v6-post-db-roadmap.md) | 15–21 |

**Итог по BL-067:** 22,5–28 номинала (research §9) ≈ **16–18 сессий** + 0,5–1 на cutover. Вместе с P2 — **30–40 сессий**, ориентировочно 10–13 недель (`solution/sessions.md:9-11`).

Волна 3 может быть перенесена в начало [P2](v6-post-db-roadmap.md) отдельной волной — тогда cutover делается после волны 2, а BL-026 закрывается в P2. Это решение владельца (§7). **Решение принято 2026-12-08 (D-054): волна 3 — в P1, батч S83–S86, cutover сразу после неё.**

## 4. Разбивка BL-067 по сессиям

| Сессия | Пункты research §9 | Что делаем | Оценка |
|---|---|---|---|
| S70 | 0.1 + wiring 0.4 | scope `public` из конфига; **порт `CatalogRevision` уже исполнен S47** — подключить его к каталогу/кэшу; канон — ADR-005 §4 | 1–1,5 |
| S71 | 0.2 + 0.3 | `ds_id`/scope в сигнатуре каталога; порт `columns_catalog` из `PermissionStore` | 2–2,5 |
| S72 | 1.1 | явная карта DSN в Settings (не подстановка пароля); `.env.example`; тесты | 1,5–2 |
| S73 | 1.3 | две истории Alembic; одноразовая конвертация тома (`stamp`); отзыв грантов планёра — в 2.6; канон — ADR-013 §4a.2, ER (плоскости и version-таблицы); ADR-003 §2/§4 и prd §3 — до S75 (R10) | 3–4 |
| S74 | 1.2 | реестр подключений (миграция: `conn_ref`/`schema_name`; секреты — по имени переменной) + ER | 1 |
| S75 | 1.4 | compose/CI, второй PG; обе топологии в тестах; канон — security §2.1/§5, c4-l2/l3, ADR-005 §4 | 2–2,5 |
| S76 | 1.5 | capability-check при старте/периодически с **честным статусом в трейсе**; `SET LOCAL transaction_read_only` уже исполнен S45 | 1 |
| S77–S82 | 2.1–2.8 | снимок схемы, интроспекция, ingest, FK-очередь, DDL-доки, `columns_catalog` из снимка, **кэш каталога (A-lite)**, reconciliation; канон — ADR-011:132, ER, observability, RISKS | 6,5–8,5 |
| S83–S85 | 3.1–3.4 | gate runner, `ci_report` + `draft→active`, fail-closed/cost-guard; **закрывает BL-026, BL-050(c); правка ADR-006 §4.2/§4.4** — ✅ S83–S85 (2026-12-09) | 4–4,5 |
| S86 | cutover | runbook: split — дефолт сразу (D-054/D-057), обе топологии зелёные, eval: split/single идентичны (`broken` q01/q12/q21 — среда LM Studio против пина S55, BL-107; unanswered 0.3448 ≤ 0.4138), ДЗ-06 из тега — ✅ S86 (2026-12-09) | 0,5–1 |

Суперсессии канона §8.2 **распределены по сессиям** (в коммит с соответствующим кодом, R10), отдельной docs-сессии нет. `feat-036` (волна 0+1), `feat-037` (волна 2), `feat-038` (волна 3, закрывает BL-026; зарегистрирована 2026-12-08).

**Статус планирования (2026-12-09):** волны 0+1 и волна 2 закрыты (S70–S82; `feat-036`/`feat-037` passing). Волна 3 закрыта S85 (`feat-038` passing: тест-матрица, канон, BL-026/BL-050(c)). Cutover `DB_TOPOLOGY=split` исполнен S86 (сессия без фичи, D-054/D-057): дефолт split, обе топологии зелёные, eval: split и single идентичны (`broken` q01/q12/q21 — дрейф среды LM Studio против пина S55, BL-107; unanswered 0.3448 ≤ 0.4138), ДЗ-06 из тега. **BL-067 закрыт.** Реинтеграция `feature/db-separate` → `milestone/mvp` — по явной команде владельца (D-049).

## 5. DoD и критерий cutover

Общее для всех волн:
- `make check` зелёный (single по env); с S75 критерий волны — `make check-topologies` зелёный: **обе топологии** (single co-located + split, fail-closed);
- `make hw06-smoke` зелёный в обеих топологиях: подъём (`infra-up`/`infra-split-up`, `infra-migrate`, `infra-obs-up`, `infra-gateway-up`) → `/auth/login` → `/api/ask` → `done` + строка `query_trace` + guard-нога (ACL/degrade). Это **L3-инструмент с реальным шлюзом**, не CI;
- eval-baseline: пин git-ревизии, модели, датасета **вне `hw-06/`**; критерий волны — «сломано = ∅, unanswered ≤ baseline», а не абсолютный health-гейт 5 % (на стенде 41 % без ответа, `hw-06/README.md:161`);
- `hw-06/**` и `milestone/v5` не изменены; docs в том же коммите; code-reviewer после зелёного `make check`.

| Волна | Критерий |
|---|---|
| 0 | Дефолтный single-стенд работает; scope `public` — из конфига; `CatalogRevision` подключён к каталогу |
| 1 | Две истории с S73; single = co-located на одном PG, split — на двух; том сконвертирован (`stamp`); отзыв грантов планёра — в 2.6; обе топологии в тестах с S75; capability-check с честным статусом; суперсессии §8.2 в коммитах волны |
| 2 | Ingest строит снимок одной транзакцией; каталог/DDL-доки — из снимка; reconciliation-отчёт; **кэш каталога**; ложных галлюцинаций по eval нет |
| 3 | Gate runner под сервисной ролью, PII вне проб, cost-guard; `ci_report`; `draft→active` только passing-отчётом; источник недоступен → fail-closed; BL-026/BL-050/ADR-006 закрыты |
| Cutover | ✅ 2026-12-09, S86: `DB_TOPOLOGY=split` — дефолт; обе топологии зелёные; eval на split и single идентичен (падает то же, что и на коде тега `hw-06` — дрейф среды LM Studio против пина S55, BL-107; unanswered 0.3448 ≤ 0.4138); `hw06-smoke` зелёный; ДЗ-06 прогнан из тега `hw-06` (cfe5c9b), не из V6-ветки; single остаётся co-located профилем (`.env.single`) — evidence в отчёте сессии |

## 6. Риски и подводные камни

1. **Поведенческая регрессия:** отставание каталога → ложные галлюцинации; юнит-тесты не ловят. Митигация: снимок + reconciliation, eval до/после каждой волны, flipped-вопросы, baseline с пином.
2. **GRANT-дрейф:** хэш по `pg_catalog` не фильтруется привилегиями; A′ — хэш `information_schema.columns` под ролью каталога; после split — компонент `has_*_privilege`.
3. **Остаточные гранты планёра** после co-location: живут до 2.6 намеренно (нужны `columns_catalog`), затем отзываются миграцией бизнес-истории; split-тесты с S75 проверяют работу без опоры на них, поэтому single-режим не маскирует ослабление.
4. **RLS на внешнем источнике исчезает молча:** рубеж держат onboarding-kit, `SET LOCAL transaction_read_only` (S45) и capability-check; RLS — только демо-стенд.
5. **Миграции:** две истории, `stamp` baselines, без правки применённых; не `down -v`; порядок 1.1 → 1.3 → 1.2 → 1.4.
6. **Ресурсы Docker:** второй PG на Windows — volume/порт; seed демо-данных не дублируется.
7. **Секреты:** DSN источника — только `.env`; реестр хранит имя переменной, не пароль.
8. **ДЗ и якоря:** ветка `harness/hw-06-artifacts` удалена; `22ebee0` — не якорь артефакта; теги — после контрольного прогона; `hw-06/README.md` не правим (D-037).
9. **Насыщенный health-гейт:** 5 % порог при 41 % без ответа скрывает headline; использовать baseline и явный критерий «сломано».
10. **Расхождение `dev` ↔ `mvp`:** в `dev` 24 коммита, которых нет в `mvp`; путь релиза — `mvp → dev → main` (P2), не прямой PR в `main`.
11. **Сроки:** 30–40 сессий; при поджимании режем E/F, но не волну 2; перенос волны 3 — только отдельным решением владельца.
12. **CI-минуты:** split-job только на `milestone/**`; стоимость второго PG в CI учесть.

## 7. Принятые решения (2026-12-06)

| # | Решение | Выбор |
|---|---|---|
| 1 | R6 / заморозка ДЗ-06 | **Да**: заморозка = тег + запрет правок; hotfix — отдельной сессией от `milestone/v5` с forward-merge в `milestone/mvp`; волны можно начинать |
| 2 | Переходный режим | **Вариант 1**: две истории с S73, single = co-located, одноразовая конвертация тома |
| 3 | Eval-baseline | **Вне `hw-06/`** (`.harness/eval/`), пин ревизии/модели/датасета; критерий «сломано = ∅, unanswered ≤ baseline» |
| 4 | `make hw06-smoke` | **Реальный LLM + Envoy + guard-нога**, L3, вне CI |
| 5 | B (existence-aware классификация) | **После S71**, не отдельной сессией до волны 1 |
| 6 | Тег `hw-06` | **Tip `milestone/v5` после контрольного прогона** (включает `182d96f`), не `22ebee0` |
| 7 | Волна 3 | **В P1, S83–S85** (CI-гейт и BL-026 до cutover) |
| 8 | Нумерация | **P = S69; волны S70–S86; `feat-036…038`** |
| 9 | Ветка разделения | **`feature/db-separate` от `milestone/mvp`**; рабочие ветки — от неё, merge — в неё; в `milestone/mvp` — только после полного завершения (волны 0–3 + cutover); D-049 |
| 10 | Батч волны 3 + cutover (2026-12-08) | **Один батч S83–S86**; cutover — `DB_TOPOLOGY=split` **дефолт сразу**, без переходного периода; single co-located остаётся профилем якорей; D-054 |

Отложено без решения: BL-090/BL-084/BL-049 — в P2; A-lite поглощается п. 2.6; путь релиза — P2.

## 8. Ссылки

- [ADR-013](../adr/ADR-013-db-separation.md) — решение и рулинги R1–R11
- [solution/research/db-separation.md](../../solution/research/db-separation.md) — SoT: DSN-карта, точки сцепления, волны, риски
- [BL-067](../../solution/backlog/BL-067-db-separation-waves.md) — трекер
- [docs/db-separation.md](../db-separation.md) — краткая выжимка
- [docs/onboarding-kit.md](../onboarding-kit.md) — контракт внешнего источника
- [docs/observability.md](../observability.md) — сигналы/пороги, сеть регрессии
- [AGENTS.md](../../AGENTS.md) — правила веток, D-011/D-037, ритуалы

## 9. Приложение: инвентарь миграций 0001–0015

Состав — `src/migrations/versions/` (на 2026-12-06: 15 миграций). Применённые файлы не
правятся (D-028); при split 0001/0002 разделяются на control baseline + business history,
0011 (RLS) и 0012 (revoke) разбираются отдельно.

| Миграция | Плоскость | Что делает | При split |
|---|---|---|---|
| 0001 schema_v15 | **shared** | 7 бизнес-таблиц + `agent_*`, `settings_version`, `query_trace`, `agent_audit` | business-часть → business history; `agent_*` → control baseline |
| 0002 roles_hardening | **shared** | роли, whitelist-гранты бизнес-таблицам, гранты `query_trace`/`agent_relationships` | бизнес-гранты → business history / onboarding; control-гранты → control baseline; роли — в оба инстанса |
| 0003 demo_data | **shared** | демо-данные 7 бизнес-таблиц + control-сиды (`agent_relationships` и др.) | business-часть → business history (seed); control-сиды → control baseline |
| 0004 rls_sensitive_tables | business | RLS `employees`/`bonuses` (заменяется 0011) | business history |
| 0005 vector_memory | control | `agent_knowledge` + grant | control |
| 0006 knowledge_refs | control | `referenced_tables` | control |
| 0007 knowledge_refs_backfill | control | backfill | control |
| 0008 demo_edge_first_touch | control | демо-ребро `agent_relationships` | control |
| 0009 edge_proposals_grant | control | гранты `agent_edge_proposals` | control |
| 0010 hybrid_memory_fts | control | FTS-нога `agent_knowledge` | control |
| 0011 rls_allowed_tables | **business** | RLS по `app.allowed_tables` на 7 бизнес-таблицах; re-homing прямо описан в миграции | business history (политики — данные бизнес-истории) |
| 0012 revoke_set_config | **shared** | `REVOKE EXECUTE ON pg_catalog.set_config` у PUBLIC/`agent_ro` | в оба инстанса (role hardening, повторяется на каждой БД) |
| 0013 trace_audit_views | control | аудит append-only, представления метрик | control |
| 0014 auth_users | control | схема `auth` (пользователи/хэши) | control |
| 0015 eval_views | control | `v_eval_runs`, демо-пользователь | control |

Открытый пункт S73: при `stamp` двух baseline на существующем томе проверить, что 0011/0012
не дублируются в control-истории; отзыв грантов планёра — в 2.6 (до каталога из снимка грант нужен `columns_catalog`).
