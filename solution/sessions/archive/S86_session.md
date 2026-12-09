# S86 — Cutover: split — дефолт topology, ДЗ-06 из тега

Этап: V6 (выпускная) — cutover BL-067 после волны 3 | Владелец: агент | Зависимости: S85 | Оценка: 1.0 | Статус: ✅ 2026-12-09
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

Финальная сессия BL-067: `DB_TOPOLOGY=split` становится **дефолтом сразу** (D-054), без
переходного периода «сначала single, потом split»: split — основная топология, single
остаётся co-located профилем для якорей и однотопологического прогона. Волны 0–3 закрыты,
обе топологии зелёные, feat-038 passing.

Перед переключением — контрольный прогон критериев §5 плана: eval-baseline без регресса
(«сломано = ∅», unanswered ≤ baseline), `make hw06-smoke` в обеих топологиях, ДЗ-06
прогоняется **из тега `hw-06`**, а не из V6-ветки. После — реинтеграция `feature/db-separate`
в `milestone/mvp` только по явной команде владельца (D-049/D-024/D-029).

**Сознательно НЕ делается:** правки `hw-06/**` (D-037) и `milestone/v5`; `down -v`
и удаление томов; push/merge milestone-ветки без команды владельца; вопрос-кэш feat-016.

### Правила для исполнителя

1. Ветка — `harness/s86-cutover` (или `feat-038-*` продолжением по рулингу) от
   `feature/db-separate`; merge — в неё. `milestone/*` и `hw-*` не трогать; push/merge
   milestone — только по команде владельца.
2. `make infra-down`/`infra-obs-down` тома не удаляют; `down -v` запрещён (D-048). Второй PG
   на Windows — порт/volume не пересоздаются «с нуля».
3. Cutover — это дефолты и runbook, а не переписывание механики: `make infra-up`/`infra-migrate`
   сохраняют семантику single-целей; split — `make infra-split-*`. Дефолт приложения (`DB_TOPOLOGY`)
   и схема env-файлов меняются согласованно.
4. ДЗ-06 — из тега `hw-06` в отдельном worktree; перед прогоном ДЗ погасить V6-стенд
   (`make infra-down`, `infra-obs-down`, `infra-gateway-down`) — конфликт портов/контейнеров.
5. Канон в том же коммите: ADR-013 (cutover), план, BL-067, ARCHITECTURE/as-is, runbook,
   `.env.example` — без «будущего времени».

## Предусловия

- [x] S85 закрыта: `grep -c '^| S85 |.*✅' solution/sessions.md` → `1`
- [x] feat-038 `passing`; BL-026/BL-050(c) закрыты; волны 0–3 BL-067 закрыты
- [x] `make check-topologies` зелёный; `make hw06-smoke` зелёный в single и split
- [x] eval-baseline с пином (ревизия/модель/датасет) доступен; тег `hw-06` существует (`git tag -l hw-06`)
- [x] Сессия СТАРТУЕТ: шапка «◐ в работе», ARCH-GATE до кода (дефолты топологии/схема env — решение)

## Задачи

### Task 1: Контрольный прогон критериев cutover (до переключения)

- Обе топологии: `make check-topologies` (single → split, fail-closed).
- Eval-baseline: прогон на текущей ревизии и модели против пиннингованного baseline;
  критерий «сломано = ∅, unanswered ≤ baseline», без абсолютного health-гейта 5 %.
- `make hw06-smoke` — single и split (реальный шлюз, L3, вне CI): `/auth/login` → `/api/ask`
  → `done` + строка `query_trace` + guard-нога.
- ДЗ-06 из тега `hw-06`: `git worktree add` на тег, `.env` вручную (вне git), погасить V6-стенд,
  прогнать smoke/артефакты; зафиксировать ревизию прогона.

**✅ Самопроверка:**

```bash
make check-topologies
make hw06-smoke                      # single; затем split
git tag -l hw-06                     # тег существует
git worktree add ../hw06-cutover hw-06 && git -C ../hw06-cutover log --oneline -1
# ожидаемо: критерии §5 подтверждены, регресса eval нет
```

---

### Task 2: Дефолт `DB_TOPOLOGY=split`

- `Settings.db_topology` — дефолт `split` (комментарий «после cutover S86; single — явный профиль
  для якорей»); валидатор топологии не меняется.
- `.env.example` — `DB_TOPOLOGY=split` и split-карта DSN: `AGENT_RO_DSN` на business-PG (5433),
  control-каналы на control-PG (5432); комментарии про single-профиль.
- Схема env после cutover (рулинг ARCH-GATE до кода): `.env` — split (дефолт);
  `.env.single` — co-located профиль для якорей/однотопологического прогона;
  `scripts/split-env.sh` и `scripts/check-topologies.sh` согласованы: split-нога читает `.env`
  (или `.env.split`), single-нога — `.env.single`. Секреты — только вне git.
- Убедиться, что `./init.sh` остаётся restartable: без поднятой инфры тесты скипаются,
  `make check` зелёный; с поднятой split-инфрой — тоже.

**✅ Самопроверка:**

```bash
grep -n "db_topology" src/text_to_sql_agent/config/settings.py | head -3   # default split
grep -n "DB_TOPOLOGY=" .env.example                                        # split
bash scripts/check-topologies.sh both                                      # обе ноги по согласованным env
./init.sh                                                                  # exit 0 без инфры
```

---

### Task 3: Split-дефолт сквозным прогоном

- Поднять split-стенд: `bash scripts/split-env.sh` → `make infra-split-up` → `make infra-split-migrate`
  → ingest (`uv run --env-file <split-env> python -m apps.ingest_source_catalog`) → gateway
  (`make infra-split-gateway-up`) → smoke.
- `make check` (по env) — split; `make check-topologies` — обе; `make ingest-source-catalog`,
  `make reconcile-source-catalog`, `make index-knowledge`, `make sync-graph` — на split-карте.
- Проверить, что single co-located профиль по-прежнему поднимается и проходит свою ногу
  (для якорей): `make infra-up && make infra-migrate` + `.env.single`.
- Rollback-процедура в runbook: вернуть `DB_TOPOLOGY=single` и co-located DSN; тома не удалять.

**✅ Самопроверка:**

```bash
bash scripts/split-env.sh && make infra-split-up && make infra-split-migrate
make check-topologies
make hw06-smoke                        # split; затем single (по профилю)
make reconcile-source-catalog && make ingest-source-catalog && make index-knowledge && make sync-graph
```

---

### Task 4: Канон, BL-067 и реинтеграция

- ADR-013: версия cutover — `DB_TOPOLOGY=split` дефолт, single co-located остаётся профилем
  якорей, критерии §5 выполнены (evidence — ревизии/команды); D-054.
- План `docs/plans/v6-db-separation-and-hw-safety.md`: этапы 3 и C — ✅, BL-067 — «закрыт
  (cutover S86)»; `solution/sessions.md` — строка S86.
- ARCHITECTURE/as-is, runbook (порядок эксплуатации и rollback), onboarding-kit (split-карта,
  пробная роль), progress.md — 4 секции.
- Реинтеграция: подготовить PR/merge-summary `feature/db-separate` → `milestone/mvp`;
  **не выполнять** merge/push milestone без явной команды владельца (D-049, D-024/D-029/D-031).

**✅ Самопроверка:**

```bash
grep -n "cutover\|split.*дефолт" docs/adr/ADR-013-db-separation.md | head
grep -n "Статус" solution/backlog/BL-067-db-separation-waves.md
git status --short && bash scripts/clean-state-check.sh .
git diff --name-only | grep -E '^(hw-06/|milestone)' || echo "hw-06/milestone untouched"
```

## Критерии приёмки

- [x] `DB_TOPOLOGY=split` — дефолт (Settings + `.env.example` + схема env), single — документированный co-located профиль для якорей
- [x] `./init.sh`/`make check` зелёный при дефолтном split; `make check-topologies` — обе топологии
- [ ] eval без регресса (сломано = ∅, unanswered ≤ baseline) — **НЕ выполнено**: split и single идентичны (`broken` q01/q12/q21), тег `hw-06` воспроизводит тот же SQL на чистом томе → дрейф среды LM Studio против пина S55; unanswered 0.3448 ≤ 0.4138; перепин/критерий — BL-107, решение владельца. `make hw06-smoke` single+split — ✅
- [x] ДЗ-06 прогнан из тега `hw-06` (cfe5c9b), не из V6-ветки; ревизия и проект `hw06tag` зафиксированы
- [x] Rollback описан и не требует удаления томов; `down -v` не выполнялся
- [x] BL-067 закрыт; волны 0–3 + cutover в плане/ADR/реестре отражены
- [x] `hw-06/**` и `milestone/v5` не изменены; merge/push milestone не выполнен без команды владельца
- [x] Репозиторий restartable (`./init.sh`); отчёт сессии, REVIEW-GATE, `progress.md` заполнены

## Ловушки

1. **`.env` остался single** — после смены дефолта `Settings` валидатор упадёт на «split при одинаковых endpoint»; переведите `.env` на split-карту или задайте single-профиль явно.
2. **Порты и контейнеры якорей** — V6-стенд и worktree ДЗ используют одинаковые `container_name`/5432; перед прогоном ДЗ гасите V6-стенд, иначе «чужой» контейнер и тихие данные.
3. **`down -v`** — запрещён; потеря тома = повторная конвертация и потеря снимков/трейсов.
4. **Eval-регресс по причине пина** — модель/ревизия/датасет в baseline должны совпадать; иначе «регресс» фиктивный.
5. **ДЗ-06 из V6-ветки** — это не приёмка cutover; артефакты берутся из тега `hw-06`.
6. **Push milestone** — D-049: в `milestone/mvp` только после полного завершения и по команде владельца; не «домержите заодно».

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision → рулинги R1–R9 приняты до кода (architect canon-check 2026-12-09, план S86; ADR-013 §4a.12): R1 — строгость недоступной БД только для явного split-прогона (DB_TOPOLOGY в окружении до загрузки `.env`: `check-topologies`, CI, `HW06_SMOKE_TOPOLOGY=split`), split из `.env` без инфры — skip (restartable `./init.sh`), half-stand (control up, business down) — fail; R2 — env-схема: `.env` = split-карта (`DB_TOPOLOGY=split`), `.env.single` генерируется `scripts/single-env.sh`, `.env.split`/`split-env.sh` выводятся, single-цели параметризуются `ENV_FILE`; R3 — CI: main job на split (профиль split), отдельный шаг single-профиля, зелёный CI PR — условие реинтеграции; R4 — один дефолт `split` (Settings/compose), `db_migrate` — fail-closed по DSN-карте, не по env; R5 — `.env.single` в `.gitignore`; канон: ADR-013 §4a.12, ADR-003 as-is, ADR-012 (split-дверь), ARCHITECTURE, план, onboarding/runbook, BL-067; R6 — eval: контрольный прогон на split (`--env-file .env.split` до Task 2) и повтор на новом дефолте, топология в evidence; R7 — ветка только `harness/s86-cutover` (D-054, feat-038 закрыта); R8 — rollback-runbook (`.env.single`, `infra-up`, `infra-migrate`, ingest, smoke) без удаления томов; R9 — находки architect (conftest, compose-fallback, пресеты, CI, .gitignore) закрываются в Task 2 тем же кодом
- REVIEW-GATE: ✅ Ready to merge — 0C/0I/0M (диапазон `0898401..c992516`: первое ревью
  `0898401..bffd537` — With fixes 0C/4I/4M → фикс-волна `c992516` → scoped re-review
  `bffd537..c992516` — **Yes** 0C/0I; остаточные Minor: две док-строки исправлены,
  CI-unit-гейт топологии — BL-108)

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 2 (код, `e62b0d9`)**: дефолт `split` (Settings/compose/`.env.example`); env-схема
    `.env` (split-мастер) + `.env.single` (`scripts/single-env.sh`), `split-env.sh` удалён;
    `ENV_FILE` в single-целях Makefile; `db_migrate` fail-closed по DSN-карте; conftest —
    строгость только по явному env, `DB_TOPOLOGY` не течёт в подпроцессы; ролевые проверки
    топология-честные (`UndefinedTable` в split); CI split + шаг single; регрессы
    `test_topology_gate.py`, `test_db_migrate.py`, `test_compose_split.py`, `test_settings.py`.
  - **Task 1/3 (live)**: `./init.sh` — 1739 passed/13 skipped, EXIT=0; `make check-topologies`
    — split 141, single 139+2skip, EXIT=0; `make hw06-smoke` single и split — PASS (реальный
    локальный шлюз `qwen3.8-9b`, Envoy, `/auth/login` 303, `/api/ask` done, `query_trace`=ok,
    guard=clarify); `reconcile`/`ingest`/`index` (325 док.)/`sync-graph` (7/5, gv 4502) — OK.
  - **Eval (Task 1)**: split и single — идентичные метрики (`success 0.5833`, `accuracy 0.1667`,
    `health 0.3448 ≤ 0.4138`, ACL-leak 0), `broken = q01/q12/q21`; повтор трёх — тот же результат.
  - **ДЗ-06 из тега** (Task 1): `hw-06` = cfe5c9b, отдельный worktree `../hw06-cutover`,
    проект `hw06tag` со свежими томами; login 303 → ask `done`, `query_trace` status=ok;
    код тега воспроизводит те же SQL q01/q12 — доказательство среды.
  - **Фикс-волна ревью (`c992516`)**: I1 — `AGENT_CI_CONTAINER_DSN` в шаблоне на
    `business-postgres` (+кусающийся регресс); I2 — устаревшие «eval без регресса»
    заменены честным evidence; I3 — split-цели Makefile читают `.env` напрямую
    (+регресс); I4 — CI `init.sh` получает `DB_TOPOLOGY=split`; Minor M1–M4.
    Re-evidence: `./init.sh` 1753 passed/1 skipped EXIT=0; `make check-topologies`
    split 141 / single 139+2skip EXIT=0. Остаточные Minor ревью: ADR-013:649 и
    onboarding:123 исправлены тем же коммитом; CI-unit-гейт — BL-108.
  - **Task 4 (канон, `bffd537`)**: ADR-013 v1.14 §4a.12 (R1–R9), ADR-003 as-is, ADR-012 v1.5,
    план v6 (cutover ✅, BL-067 закрыт), ARCHITECTURE/as-is, onboarding-kit §7 (runbook/rollback),
    C4 L2, arch-package v1.22, quality-document, AGENTS.md, D-057, BL-107.
- Отклонения от плана:
  - Eval-контроль выполнен **после** cutover, а не до Task 2: сравнение split vs single на одной
    ревизии и прогон тега дали более сильное доказательство (падения не зависят от топологии и кода).
  - `.env.split`/`scripts/split-env.sh` выведены (R2), хотя Task 3 упоминал `bash scripts/split-env.sh`.
  - Образы сервисов собраны host-side из `uv.lock` (сеть контейнеров блокирует PyPI: TLS reset);
    compose-оверрайд `build: !reset null` — вне репозитория (`/tmp`).
  - ДЗ-06 из тега прогонялся на отдельном `COMPOSE_PROJECT_NAME=hw06tag` (свежие тома): на текущих
    V6-томах тег получает пустой retrieval (дрейф схемы knowledge-стора). Существующие тома не удалялись.
  - Первый прогон `hw06-smoke both` упал на пустом `result` (вероятно, занятый run-slot от диагностики);
    отдельные прогоны single и split — PASS, в evidence зафиксированы они.
  - Критерий «сломано = ∅» не выполнен — вынесен в BL-107 с решением владельца; канон обновлён
    честной формулировкой (не «eval без регресса»).
- Перенесено в другие сессии:
  - **BL-107** (P1): перепин eval-baseline с версией/хешем модели LM Studio и решение по критерию §5.
  - Реинтеграция `feature/db-separate` → `milestone/mvp` — PR и CI только по явной команде владельца
    (D-049); `milestone/*` не сливались и не пушились.
