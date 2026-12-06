# S69 — V6 P: подготовка — якоря ДЗ, smoke, ADR-013, baseline

Этап: V6 (выпускная) — подготовка P | Владелец: агент | Зависимости: S67 (последняя закрытая) | Оценка: 0,5 | Статус: ✅ 2026-12-06
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

Исполнитель — ИИ-агент. Сессия — **подготовка P** к вехе V6 по плану
[docs/plans/v6-db-separation-and-hw-safety.md](../../docs/plans/v6-db-separation-and-hw-safety.md)
(ревизия 3, решения владельца 2026-12-06). Волны BL-067 и S68 в этой сессии **не начинаются**.

Что уже стоит: ветка `milestone/mvp`; решения владельца приняты (заморозка ДЗ-06 = тег,
переходный режим «две истории + stamp», eval-baseline, smoke L3, B после S70, волна 3 в P1,
нумерация). Стенд поднят (10 контейнеров), LLM-шлюз отвечает `200` на `127.0.0.1:1234/v1/models`.

**Сознательно НЕ делается:** правки `hw-01…hw-06` (D-037); старт S68 и волн BL-067;
изменение кода продукта (`src/text_to_sql_agent/**`), кроме `scripts/` и `Makefile`;
переименование существующих env/целей.

### Правила для исполнителя

1. Ветка — `harness/s69-v6-prep` от `milestone/mvp`; `milestone/v5` и `hw-*` не трогать.
2. Теги ДЗ — только на ревизии последней правки `hw-NN/` (см. план §2.1); `hw-06` — tip
   `milestone/v5` **после** живого smoke. Теги локальные; push — по команде владельца.
3. `hw06-smoke` — L3-инструмент (реальный LLM + Envoy + guard-нога), **не входит в `make check`**
   и не вызывается из CI.
4. Секреты — только из `.env`; в лог/отчёт не печатать пароли и токены.
5. ARCH-GATE — до первого код-коммита (`scripts/hw06-smoke.sh`, `Makefile`): canon-check
   архитектора по ADR-013 addendum + плану.

## Предусловия

- [x] S67 закрыта: `grep -c '^| S67 |.*✅ 2026-12-05' solution/sessions.md` → `1`
- [x] `make check` зелёный (baseline репозитория)
- [x] Стенд поднят: `docker ps --format '{{.Names}}' | wc -l` → `≥ 10`
- [x] LLM-шлюз доступен: `curl -s -m 3 -o /dev/null -w '%{http_code}' http://127.0.0.1:1234/v1/models` → `200`
- [x] `hw-06/` не изменяется: `git status --short -- hw-06` → пусто
- [x] ARCH-GATE резолвлен до кода (строка ниже)
- [x] Сессия СТАРТУЕТ: статус в шапке «◐ в работе» (старт-гейт D-027)

## Задачи

### Task 1: ADR-013 addendum + DECISIONS

Дополнить `docs/adr/ADR-013-db-separation.md` разделом «Дополнение 2026-12-06: переходный
режим и cutover»: `DB_TOPOLOGY=single|split`; две истории Alembic с S73; single = co-located
(обе истории на одном PG); одноразовая конвертация тома (`stamp` baselines; отзыв грантов
планёра — отдельной миграцией в 2.6, иначе ломается `columns_catalog`); split = два PG;
cutover только после зелёных обеих топологий и eval-baseline;
single остаётся для локальных прогонов и якорей ДЗ. Запись `D-048` в `DECISIONS.md` (решение + контекст +
альтернативы: три истории / split-only — отклонены).

**✅ Самопроверка:**

```bash
grep -n "Дополнение 2026-12-06" docs/adr/ADR-013-db-separation.md   # ≥ 1
grep -n "## D-048" DECISIONS.md                                     # 1
grep -n "DB_TOPOLOGY" docs/adr/ADR-013-db-separation.md DECISIONS.md | wc -l   # ≥ 2
```

---

### Task 2: Инвентарь миграций 0001–0015 по плоскостям

Составить таблицу в плане (`docs/plans/v6-db-separation-and-hw-safety.md`, приложение):
миграция → плоскость (control / business / shared) → что делает → куда переезжает при split.
Обязательно разобрать 0011 (RLS `allowed_tables`) и 0012 (revoke `set_config`), а также 0013–0015
(control). Источник — `src/migrations/versions/` (применённые не править, D-028).

**✅ Самопроверка:**

```bash
ls src/migrations/versions/*.py | wc -l            # 15
grep -n "0011\|0012\|0015" docs/plans/v6-db-separation-and-hw-safety.md | wc -l   # ≥ 3
```

---

### Task 3: Eval-baseline с пином

В `.harness/eval/baseline/` (вне git) положить `report.md`, `report.json` из S55 и
`manifest.json`: git-ревизия (`ca3a12e`), модель, температура, путь датасета, дата, хэш
`report.json`. Это эталон «до/после» для волн BL-067. Baseline не в `hw-06/` (D-037).

**✅ Самопроверка:**

```bash
python - <<'PY'
import json, hashlib, pathlib
b = pathlib.Path('.harness/eval/baseline')
m = json.loads((b/'manifest.json').read_text(encoding='utf-8'))
h = hashlib.sha256((b/'report.json').read_bytes()).hexdigest()
assert m['report_sha256'] == h, 'hash mismatch'
assert m['git_revision'] and m['models']['mid']
print('baseline ok', m['git_revision'][:7], m['models']['mid'])
PY
```

---

### Task 4: `make hw06-smoke` (L3)

`scripts/hw06-smoke.sh` + цель в `Makefile` (`.PHONY`): подъём `infra-up` + `infra-migrate`
+ `infra-obs-up` + `infra-gateway-up`; `/auth/login` (демо-пользователь из `AUTH_DEMO_USERS`);
`/api/ask` → SSE `done` + строка `query_trace`; guard-нога: вопрос вне прав → `degrade`/
отказ без исполнения. Скрипт идемпотентен, секретов не печатает, работает на Windows Git Bash.
`make check` его **не вызывает**; CI — не вызывает.

**✅ Самопроверка:**

```bash
bash -n scripts/hw06-smoke.sh          # exit 0
grep -n "^hw06-smoke:" Makefile        # цель есть
```

---

### Task 5: Живой smoke и теги ДЗ

1. `make hw06-smoke` → exit 0 (реальный LLM, single-режим).
2. Теги (после smoke): `hw-06` → tip `milestone/v5` (`cfe5c9b`, включает `182d96f`);
   `hw-05` → `aedd6df`; `hw-04` → `25147f6`; `hw-03` → `460c816`. `hw-02` **не ставится**
   (D-041: BL-044 закрыт, ДЗ сдано).
3. Контроль: каждый тег указывает на ревизию, где каталог `hw-NN/` существует и совпадает
   с последней правкой.

**✅ Самопроверка:**

```bash
make hw06-smoke                        # exit 0
git tag -l 'hw-0*' | sort              # hw-03..hw-06
git ls-tree -r --name-only hw-06 -- hw-06 | wc -l   # 18
git rev-parse hw-06^{commit}           # cfe5c9b…
```

---

### Task 6: Нумерация планов и evidence

P-сессия занимает S69 → волны BL-067 сдвигаются: **S70–S86**, P2 — **S87+**. Обновить
`docs/plans/*.md` (волны BL-067 = S70–S86; P2 = S87+), реестр сессий (S69 — P), `progress.md`
(4 секции), отчёт в этом файле, REVIEW-GATE. Проверить, что S68 остаётся запланированной.

**✅ Самопроверка:**

```bash
grep -rn "S69–S85\|S69-S85" docs/plans | wc -l      # 0
grep -n "S70–S86" docs/plans/v6-db-separation-and-hw-safety.md | wc -l   # ≥ 1
make check                                          # exit 0
```

## Критерии приёмки

- [ ] ADR-013 дополнен, D-048 записан; переходный режим и cutover описаны
- [ ] Инвентарь миграций 0001–0015 по плоскостям — в плане; 0011/0012 разобраны
- [ ] Eval-baseline с пином (ревизия, модель, датасет, хэш) лежит вне `hw-06/`
- [ ] `make hw06-smoke` существует и **зелёный живьём** (single): `done` + `query_trace` + guard-нога
- [ ] Теги `hw-03…hw-06` стоят на ревизиях последней правки каталогов; `hw-06` — tip `milestone/v5`
- [ ] Планы перенумерованы (S70–S86 / S87+), S68 не стартована
- [ ] `hw-06/**` не изменён; `make check` зелёный; REVIEW-GATE заполнен
- [ ] Фичи закрыты или переданы: сессия без фичи — states не меняются (`feature_list.json` не тронут)

## Ловушки

1. **Тег `hw-06` на `22ebee0`** — ошибка: там 0 файлов `hw-06/`. Только tip `milestone/v5` после smoke.
2. **Стенды взаимоисключающие:** `hw-text2sql-*` контейнеры и порт `5432` одни; перед прогоном ДЗ из worktree гасить V6-стенд (`make infra-down`).
3. **Секреты:** `AUTH_DEMO_USERS`/`AGENT_DEV_TOKENS` читать из `.env`, не печатать; cookie jar — во временный файл.
4. **SSE:** читать поток `curl -N`, терминальный кадр `event: result`/`done`; таймаут ≥ 90 s (FSM deadline).
5. **`make infra-gateway-up`** требует ключи JWT (`.secrets/`); без них — `make auth-keys`.
6. **`make check` не должен запускать smoke:** реальный LLM в CI/тестах запрещён.
7. **Применённые миграции не править** (D-028); инвентарь — только описание, без кода.
8. **`.harness/` вне git:** baseline не попадёт в коммит — это нормально; манифест и процедура описаны в плане.
9. **Не закрыть S69 через `make close-session`, пока `make check` красный** из-за ARCH-GATE/REVIEW-GATE.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ canon-check 2026-12-06 (needs-decision → findings закрыты до кода): blocker — отзыв грантов планёра перенесён из 1.3 в 2.6 (`columns_catalog`, `pg_permission_store.py:38-39`), в 1.3 только `stamp`; warnings — ADR-003/R10 согласованы, 0003 = shared, `hw-02` не якорится (D-041), контроль тегов = smoke hw-06 + `git ls-tree`, S74→S75; notes — ADR-013 v1.1 в «Статусе», реестры adr/README и arch-package синхронны, default `split` переключается коммитом cutover. Evidence: `docs/adr/ADR-013-db-separation.md` §4a, `docs/plans/v6-db-separation-and-hw-safety.md` §2.1/§5/§7/приложение, `DECISIONS.md` D-048.
- REVIEW-GATE: ✅ code-reviewer 2026-12-06 «With fixes» 0C/4I/7M по `42c0f7a..8ae151d` → fix-волна `f3cd55d` (I1–I4 + minors) → scoped re-review «Yes» 0C/0I/3M по `8ae151d..f3cd55d` → minors `01b0d88` (psql creds из `.env`, единый override gateway-URL; порядок журнала закрыт close-коммитом).

### Ruling S69 (canon-check)

- **REVOKE грантов планёра** — не в 1.3, а миграцией бизнес-истории в 2.6: до появления каталога из снимка (2.6) грант `SELECT` планёру нужен `columns_catalog`; перенос сохраняет решение владельца «две истории + stamp» и не меняет порядок волн 1.1→1.3→1.2→1.4.
- **`hw-02`** — тег не ставится: D-041 («якорь ДЗ-02 не задаётся — BL-044 закрыт, ДЗ сдано»); локальный тег удалён.
- **Контроль якорей** — в P: `hw-06` живой smoke + `git ls-tree` по всем тегам; live-прогоны `hw-03…hw-05` — при сдаче из worktree (P2, волна G).

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - ADR-013 §4a «Переходный режим и cutover» + `D-048`; две истории с S73, single = co-located, порядок 1.1→1.3→1.2→1.4.
  - Инвентарь миграций 0001–0015 по плоскостям — приложение к плану (0011/0012 разобраны).
  - Eval-baseline с пином в `.harness/eval/baseline/` (rev `ca3a12e`, qwen3.8-9b, sha256 отчёта сверен).
  - `scripts/hw06-smoke.sh` + цель `make hw06-smoke`; живой прогон PASS: `/login` 200, ask `done` + `query_trace.status=ok`, guard-нога `clarify` без SQL.
    Evidence L3 (`make hw06-smoke`, exit 0): `OK: login u_logist (HTTP 303)`; `OK: ask ok: outcome=done, trace_id=…`; `OK: query_trace: status=ok`; `OK: guard: outcome=clarify, class=—, SQL нет`; `PASS: hw06-smoke (single + Envoy + LLM + guard)`.
    Evidence baseline: `baseline ok ca3a12e qwen3.8-9b`.
    Evidence `make check`: `1396 passed, 1 skipped` (guard 89 assertions, ritual 38).
  - Теги `hw-03…hw-06` на ревизиях последней правки каталогов; `hw-06` = tip `milestone/v5` (`cfe5c9b`, 18 файлов); `hw-02` не ставится (D-041).
  - Планы перенумерованы: P = S69, волны BL-067 = S70–S86, P2 = S87+; S72→S73 для «двух историй» синхронизировано в ADR/DECISIONS/планах.
- Отклонения от плана:
  - P-сессия заняла номер S69 → волны сдвинуты на S70–S86, P2 — S87+ (отражено в планах и D-048).
  - Canon-check (needs-decision) и code-review (With fixes) дали fix-волны до закрытия: REVOKE грантов → 2.6, `hw-02` не якорится, smoke-харднинг (пароль через stdin, UTF-8, `.env`-креды psql, regex trace_id).
- Перенесено в другие сессии:
  - — (нет)
