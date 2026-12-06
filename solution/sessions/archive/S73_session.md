# S73 — BL-067 волна 1 (1.3): две истории Alembic и stamp существующего тома

Этап: V6 (выпускная) — волна 1 BL-067 | Владелец: агент | Зависимости: S72 | Оценка: 3,5 | Статус: ✅ 2026-12-06
Фичи: feat-036 — BL-067 волна 0+1: антисцепки, карта DSN, две истории Alembic, реестр источников, split-стенд; их dependencies уже в passing
Роль по фиче: продолжает feat-036 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

Исполнитель — ИИ-агент. Ключевая сессия волны 1 (порядок 1.1 → **1.3** → 1.2 → 1.4, план §2.2,
ADR-013 §4a.2, D-048): одна история `0001–0015` создаёт оба плана и резать её нельзя (D-028).
Поэтому заводятся **две новые истории** — control baseline и business history — а существующий
том **однократно конвертируется** `stamp` обоих baseline. `single` = обе истории на одном PG
(co-located), `split` (S75) = те же истории на двух PG; различия — только карта DSN.

**Сознательно НЕ делается:** отзыв грантов планёра на бизнес-таблицы (отдельная миграция
бизнес-истории в 2.6: до каталога из снимка грант нужен `columns_catalog`); второй PG и
split-профиль (S75); реестр подключений (S74); правка применённых `0001–0015` (D-028);
`down -v` и удаление томов (запрещены).

### Правила для исполнителя

1. Ветка — `feat-036-two-histories` от `feature/db-separate` (после S72); merge — в `feature/db-separate` (в `milestone/mvp` — только после полного завершения разделения, D-049); `milestone/v5` и `hw-*` не трогать.
2. `src/migrations/versions/0001–0015` — **read-only** (D-028); новые файлы — только в новых
   историях (`src/migrations/control/`, `src/migrations/business/`) или отдельными baseline-файлами.
3. Разложение по плоскостям — по приложению к плану (`docs/plans/v6-db-separation-and-hw-safety.md` §9):
   0001/0002/0003 — shared (agent-часть → control, бизнес-часть → business), 0004/0011 — business,
   0005–0010/0013–0015 — control, 0012 (`REVOKE set_config`) — **в оба инстанса** (роль-хардненинг).
4. `stamp` — только при обнаружении legacy-тома (`alembic_version` и отсутствие новых таблиц
   версий); свежий том — `upgrade head` обеих историй. Команда `make infra-migrate` сохраняет
   имя и семантику single; повторный запуск идемпотентен.
5. ARCH-GATE — до кода: canon-check по ADR-003 §2/§4, prd §3, ER, ADR-013 §4a.2; rulings —
   имена version table, идемпотентность ролей в co-located режиме, судьба legacy-таблицы.

## Предусловия

- [x] S72 закрыта: `grep -c '^| S72 |.*✅' solution/sessions.md` → `1`
- [x] `make check` зелёный; feat-036 в state=active; `make infra-up` поднят (существующий том с 0001–0015)
- [x] Явная карта DSN S72 работает (control-каналы читают явные поля)
- [x] Сессия СТАРТУЕТ: статус «◐ в работе» + ARCH-GATE резолвлен ДО кода

## Задачи

### Task 1: Две истории — каркас и baseline

Создать `src/migrations/control/` и `src/migrations/business/` (свои `env.py`/`script.py.mako`
или параметризованный env), конфиги `alembic.ini` (control) и `alembic-business.ini`
(`script_location`, отдельные `version_table`: `alembic_version_control` /
`alembic_version_business`). Baseline-ревизии: control — `EXTENSION vector`, `agent_*`,
`settings_version`, `query_trace`/`agent_audit`, control-гранты, control-сиды 0003, 0005–0010,
0012, 0013–0015; business — 7 бизнес-таблиц, бизнес-гранты/роли, демо-данные 0003, RLS
0004/0011, 0012. Роли — кластерные: создание идемпотентно (`IF NOT EXISTS`/guarded DO), чтобы
в co-located `single` две истории не конфликтовали, а в `split` роли появлялись в каждом инстансе.

**✅ Самопроверка:**

```bash
ls src/migrations/control/versions/*.py src/migrations/business/versions/*.py   # обе есть
uv run alembic -c alembic.ini heads && uv run alembic -c alembic-business.ini heads
git diff --stat -- src/migrations/versions                                      # пусто (D-028)
```

---

### Task 2: `make infra-migrate` — stamp vs upgrade

Обернуть миграции скриптом (`scripts/migrate.sh`, вызывается из `Makefile`): если в БД есть
legacy `alembic_version` и нет `alembic_version_control`/`_business` — `alembic stamp` обоих
baseline (control и business на том же DSN), DDL не исполняется; иначе — `upgrade head` обеих
историй в порядке control → business. Повторный запуск — no-op. Логи — без DSN/паролей.
`make infra-migrate` сохраняет имя; старые прямые вызовы `alembic upgrade head` (CI, docs)
перенаправляются на цель. Отдельные цели `infra-migrate-control`/`infra-migrate-business` —
для S75.

**✅ Самопроверка:**

```bash
grep -n "infra-migrate:" -A 6 Makefile                      # вызов scripts/migrate.sh
make infra-migrate                                          # stamp на legacy-томе / upgrade на свежем
make infra-migrate                                          # повторный — no-op, exit 0
docker compose exec -T postgres psql -U postgres -d agent -c "select version_num from alembic_version_control"   # head
docker compose exec -T postgres psql -U postgres -d agent -c "select version_num from alembic_version_business"  # head
```

---

### Task 3: Тесты схемы и передача

Адаптировать `src/tests/integration/test_infra_schema.py`: обе таблицы версий, объекты обоих
планов, идемпотентность, GRANT/RLS на месте; добавить/обновить тест «legacy-том → stamp без
изменения данных» (на тестовой БД/схеме, без удаления тома). Синхронно — `docs/ARCHITECTURE.md`
(две истории), `docs/diagrams/er-data-model.md` (плоскости, если меняется описание),
`docs/prd.md` §3 (одна БД — до cutover), комментарии Makefile. Отчёт, REVIEW-GATE, продолжение.

**✅ Самопроверка:**

```bash
make infra-up && make infra-migrate && uv run pytest src/tests/integration/test_infra_schema.py -q
./init.sh                                                    # exit 0
bash scripts/clean-state-check.sh . feat-036
```

## Критерии приёмки

- [x] Две истории Alembic существуют и имеют собственные version table; applied 0001–0015 не изменены
- [x] `make infra-migrate` на legacy-томе делает `stamp` обоих baseline (без DDL/потери данных) и идемпотентен
- [x] Свежий том поднимается `upgrade head` обеих историй; single = co-located (обе на одном PG)
- [x] 0011 — business-история, 0012 — оба инстанса, 0003 разложен на control/business части
- [x] Гранты планёра на бизнес-таблицы сохранены (отзыв — 2.6, с комментарием-маркером)
- [x] `test_infra_schema.py` зелёный на обеих таблицах версий; `./init.sh` зелёный
- [x] `hw-06/**` не изменён; отчёт и гейты заполнены
- [x] Фича передана: feat-036 остаётся `active` с allowlist, продолжение в `progress.md`

## Ловушки

1. **Роли — кластерные объекты:** в `single` две истории на одном PG; `CREATE ROLE` без guard упадёт на второй истории. В `split` роли нужны в обоих инстансах — guard обязателен в обеих историях.
2. **`EXTENSION vector`** — только control (pgvector); business-PG в S75 — vanilla `postgres:17`.
3. **0003 — shared:** бизнес-демо и control-сиды (права/роли/реестр/каталог) раскладываются по разным baseline; повторный сид не должен дублировать строки (`ON CONFLICT`/guard).
4. **`stamp` без DDL:** не запускать `upgrade` поверх legacy-тома — конфликт «already exists»; и наоборот, `stamp` на свежем томе оставит пустую схему.
5. **Legacy `alembic_version`** после stamp не удаляется молча (это DDL и потеря аудита) — решение canon-check, зафиксировать в отчёте.
6. **`version_table` в env.py:** alembic по умолчанию пишет `alembic_version`; без явного `version_table` две истории затрут друг друга.
7. **`REVOKE set_config`** (0012) идемпотентен в обоих инстансах; не переносить его только в control (дыра на business-PG — S35-урок).
8. **`make check` с поднятой инфрой** гоняет тесты схемы — красный тест на legacy-томе не «починить» удалением тома (запрещено).

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision → рулинги приняты до кода (canon-check по плану сессии + ADR-013 §4a.2/R8, ADR-003 §2/§4, prd §3, ER, D-028): **R1** имя version-таблицы — единственный источник в ini (`[alembic] version_table`), env.py и обёртка читают fail-fast; **R2** роли создаёт история своей плоскости (control: `agent_planner`, `agent_trace`, `registry_writer`, `auth_owner`, `agent_analytics`; business: `agent_ro` + временно `agent_planner` до 2.6), create-if-absent без `ALTER`, атрибуты пинятся тестом; **R3** legacy `alembic_version` не удаляется и runtime-приложением не читается (читает только одноразовый конвертер `apps/db_migrate.py`); **R4** stamp только при `version_num = s55_0015_eval_views`, иначе fail-closed exit 2 с путём догона; каждая история обрабатывается независимо, stamp по ID baseline (`ScriptDirectory.get_bases()`), затем `upgrade head`; решение — чистая функция + unit-тест; **R5** legacy-цепочка 0001–0015 заморожена, но остаётся исполняемой (`alembic-legacy.ini`) для догона и clean-room теста. Blocker закрыт R4; warning закрыты: `Makefile:106` → `scripts/migrate.sh` напрямую, ci.yml — только имя шага, S00 §5/security.md:79 синк, канон-супрессия ADR-003/prd §3 — S75 (R10), не S73.
- REVIEW-GATE: ✅ Ready to merge: Yes 0C/0I/7M — a5e28ec..7758e3e (исходное ревью a5e28ec..54ed585: With fixes 0C/4I/6M → fix-волна 7758e3e → scoped re-review 54ed585..7758e3e: Yes 0C/0I/7M; остаток Minor → [BL-095](../../solution/backlog/BL-095-s73-minors.md))

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1** — две истории `src/migrations/control|business` (baseline final-state legacy 0001–0015, свои `env.py`/`script.py.mako`, version-таблицы из ini, R1); legacy `src/migrations/versions/` не изменена (`git diff --stat` пусто); `heads`: `ctrl_0001_baseline` / `biz_0001_baseline` / `s55_0015_eval_views`.
  - **Task 2** — `scripts/migrate.sh` → `apps/db_migrate.py`; `make infra-migrate` сохранён, добавлены `infra-migrate-control/-business/-legacy`; `infra-gateway-up` и CI — тот же вход. Живой legacy-том сконвертирован `stamp` (legacy `s55_0015_eval_views` сохранён, control/business = baseline; 400 orders / 6 рёбер целы), повторный прогон — no-op (exit 0). Fresh/stamp/stale — clean-room на scratch-БД.
  - **Task 3** — `test_infra_schema` адаптирован (обе version-таблицы), новые `test_migrations_histories.py` (fresh/stamp/stale, 3 integration) и `test_db_migrate.py` (8 unit на таблицу решений); `make check` EXIT=0 — **1472 passed / 1 skipped**, contracts 10/0. Доки: ADR-013 §4a.2 (R1–R5), S00 §4/§5, ARCHITECTURE, ER v1.15, security §2, prd §3 (as-is), arch-package v1.14, quality, план §4, BL-067, комментарии compose/Makefile/CI.
- Ревью: code-reviewer `a5e28ec..54ed585` — **With fixes** 0C/4I/6M (I-1 экранирование `%` в legacy env, I-2 parity baseline↔legacy, I-3 идемпотентность через единый вход, I-4 пин атрибутов ролей; Minors M-5…M-10) → fix-волна `7758e3e` (+3 integration: parity/roles/empty-marker) → scoped re-review `54ed585..7758e3e` — **Yes** 0C/0I/7M (остаток → BL-095); после фиксов `make check` EXIT=0 — 1475 passed / 1 skipped, contracts 10/0.
- Отклонения от плана:
  - Добавлены `alembic-legacy.ini` и `infra-migrate-legacy` — путь догона отставшего legacy-тома (R5, закрытие blocker canon-check); в Task 2 явно не было.
  - Логика stamp/upgrade — `apps/db_migrate.py`, `scripts/migrate.sh` — тонкая оболочка: bash не умеет probe без psql, а чистая функция решения покрывается unit-тестом.
  - Роли в baseline — create-if-absent **без** `ALTER` (R2): синхронизация пароля — через `.env`/DSN, не перетирание атрибутов соседней истории.
- Перенесено в другие сессии:
  - S75 — split-профиль (второй PG 5433) и `infra-migrate-control/-business` на отдельных DSN; S74 — реестр подключений; отзыв грантов планёра на бизнес-таблицы — волна 2.6 (комментарий-маркер в business baseline).
