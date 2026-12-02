# S56 — Канон-волна V5: as-is и целевое после веб-входа и observability

Этап: V5 (ДЗ-06 «Контроль качества») · окно 26–27.12.2026 | Владелец: агент | Зависимости: S18, S54 | Оценка: 0.5 | Статус: [ ] не начата
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент; куратор: пользователь. Предмет — сводная сверка «цель vs факт» после
кода вехи: документальная сессия без кода, по образцу S36 (FIX-012…016, индексы 14→0, пакет
v1.9). Каждая сессия батча S49–S55 правит канон «в том же коммите» (AGENTS.md Constraints);
здесь проверяется, что осталось разъехавшимся после всего кода вехи.

Список синка — BL-047 вопрос 7: ADR-005 (production-вход: свой `auth` → JWT, проверка на
Envoy и в `agent-api`, «OIDCAuth (production)» обобщить), ADR-010 (источник `/metrics` —
`agent-api`), c4-l2 (Envoy — дверь; вход к `agent-api` через Envoy), NetworkPolicy (ingress к
`frontend`/`auth`/`agent-api` — только от Envoy), security §2, prd §Auth, PRODUCT.md и AGENTS.md
(остатки `streamlit_app.py`), BL-018.

Границы скоупа: без кода продукта; без правки `.docs/` (READ ONLY, D-011); без закрытия
S37/S38 и харнесс-беклогов (после сдачи ДЗ-06, D-040); артефакт hw-06 — S57. Вариант отреза (S53/S54 перенесены в выпускную, D-045): синк пишется по построенному — без фактов Envoy и `auth`; c4-l2 и security §5 не получают «Envoy построен».

### Правила для исполнителя

1. Ветка `harness/canon-v5` от `milestone/v5`; merge — в `milestone/v5` напрямую (D-045); пуш — по команде владельца.
2. Каждое изменение — ссылка на решение (D-040/D-045/ADR-012) или код-факт (`file:line` по grep). Исторические строки и журналы ревизий не переписываются — добавляется новая строка истории.
3. «Построено» пишется только после сверки кодом. Урок S36: ложные as-is — 9 Important в ревью-1.
4. Bump ревизии — только при изменении смысла; редакционные правки — без bump (S36, E7).
5. AGENTS.md — harness-файл: точечно, по согласованию с куратором (карта владения).

## Предусловия

- [ ] S18 закрыта: `grep -n "| S18 |" solution/sessions.md` → ✅ (✅ + дата; файл — в `sessions/archive/`)
- [ ] S54 закрыта: `grep -n "| S54 |" solution/sessions.md` → ✅ — либо применён вариант отреза (D-045: S54 перенесена в выпускную, перенос записан в реестре); тогда синк канона пишется по построенному — без фактов Envoy, c4-l2 и security §5 не получают «Envoy построен»
- [ ] `make check` зелёный (baseline репозитория)
- [ ] Фичи-зависимости полей «Фичи» уже в state=passing (сверка `feature_list.json`; незакрытая зависимость = сессия не начинается, а переупорядочивается)
- [ ] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: As-is и целевое — свёртки и схемы

`docs/ARCHITECTURE.md` (построено в V5: `agent-api` синхронный, guardrails, observability,
`auth`, `frontend`, Envoy, писатель `query_trace`, eval-сет; цель: очередь с воркерами N1 по
ADR-012, k8s — целевой контур), `docs/diagrams/c4-l2-container.md` (три блока единообразно:
as-is MVP на compose / V5 / целевой N1), `docs/diagrams/c4-l1-system-context.md`, `sequence-*.md`
(веб-вход: страница → Envoy → `agent-api`; где файл лежит — по `docs/diagrams/`).

**✅ Самопроверка:**

```bash
git grep -n "не построено" -- docs/ARCHITECTURE.md docs/diagrams/c4-l2-container.md   # каждое вхождение сверено кодом и действительно не построено
git grep -n -i "streamlit" -- docs AGENTS.md | grep -v -i "не строится\|снят\|истор" | wc -l   # 0 живых упоминаний
```

---

### Task 2: ADR и индексы пакета

Статусы и ревизии ADR-005/010/012 (012 принят в S50, 013 — S46), реестр `docs/adr/README.md`,
`docs/arch-package.md` (состав, версия, история до S57), `docs/README.md` — битых ссылок 0.

**✅ Самопроверка:**

```bash
uv run python - <<'PY'
import re, pathlib
bad = 0
for md in list(pathlib.Path('docs').rglob('*.md')) + [pathlib.Path('AGENTS.md')]:
    for m in re.finditer(r'\]\(([^)#\s]+)', md.read_text(encoding='utf-8')):
        t = m.group(1)
        if t.startswith(('http', 'mailto')): continue
        if not (md.parent / t).exists():
            bad += 1; print(md, '->', t)
print('broken links:', bad)
PY
# broken links: 0
```

---

### Task 3: Требования, продукт, риски

`docs/prd.md` (трассировка FR-11/FR-14, §Auth — вход через страницу и `auth`, §6 — ссылка на
eval-сет, NFR-1/2/6 — где измерены), `docs/PRODUCT.md` (интерфейс), `docs/RISKS.md` (R-P1 —
минимальный eval-сет построен; R-C2/R-C4 — живой сигнал; R-S1 — дверь и guardrails; статусы
по факту V5).

**✅ Самопроверка:**

```bash
git diff --stat -- docs/prd.md docs/PRODUCT.md docs/RISKS.md   # правки только по факту, с указанием ревизии
```

---

### Task 4: Harness-документы

AGENTS.md (перечень `src/apps/`, инфраструктура с профилями, Tools & Permissions, Verification
Commands) и `docs/AGENT-OPERATIONS.md` (граф веток: строка `milestone/v5`) — синхронно факту.

**✅ Самопроверка:**

```bash
grep -n "milestone/v5" docs/AGENT-OPERATIONS.md AGENTS.md | wc -l      # ≥ 2
ls src/apps/*.py | xargs -n1 basename | tr '\n' ' '; echo              # сверить с перечнем в AGENTS.md
```

---

### Task 5: Противоречия и качество

Найденные расхождения «документ ↔ документ ↔ код» — записи FIX-NN в `solution/FIXES.md`,
закрываются в этой же сессии либо передаются с решением. `docs/quality-document.md` — модули
по факту V5.

**✅ Самопроверка:**

```bash
grep -c "^## FIX-" solution/FIXES.md; grep -n "ЗАКРЫТ\|ОТКРЫТ" solution/FIXES.md | tail -n 3   # новые FIX-NN закрыты либо переданы с решением
```

## Критерии приёмки

- [ ] ARCHITECTURE и c4-l2 различают построенное в V5 и цель (очередь — ADR-012); ни одного ложного as-is
- [ ] ADR-005/010/012, реестр ADR, arch-package и docs/README синхронны; битых ссылок 0
- [ ] prd, PRODUCT и RISKS отражают вход, observability и eval-сет по факту
- [ ] AGENTS.md и AGENT-OPERATIONS синхронны факту (apps, профили, ветка `milestone/v5`)
- [ ] Найденные противоречия записаны FIX-NN и закрыты или переданы с решением
- [ ] `make check` EXIT=0; states `feature_list.json` не менялись (`git diff` по файлу пуст либо только тексты с пометкой в отчёте)
- [ ] Фичи закрыты или переданы: сессия-«закрывает» — все свои фичи в state=passing с evidence (`make verify-feature F=<id>` для каждой); сессия-«продолжает» — фича остаётся active с allowlist (`bash scripts/clean-state-check.sh . <id>`), продолжение зафиксировано в `progress.md`

## Ловушки

1. **Ложный as-is**: «построено» — только после grep по коду на текущем HEAD вехи, не по файлам сессий.
2. **Bump без изменения смысла** — шум в истории; редакция — без bump (S36, E7).
3. **Этап V5 выдан за целевой N1**: очередь остаётся целью (решение владельца 2026-12-02, ADR-012) — не «упрощать» схему до факта.
4. **Однострочные markdown-таблицы** (S00, индексы): правка фрагмента не должна ломать число колонок.
5. **`.docs/` — READ ONLY** (D-011): исторические документы не трогать.
6. **Скрипты сверки — одноразовые, в отчёте, не в репо** (прецедент S36).

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ <verdict: compliant | violations | needs-decision> + <план/файл> | N/A — <причина>]
- REVIEW-GATE: [✅ <Ready to merge? вердикт> + <BASE7>..<HEAD7> | N/A — <причина>]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - [Task: что реально сделано, коммиты, число тестов/ассертов, live-прогон]
- Отклонения от плана:
  - [что сделали не так, как в задаче, и почему; каждое отклонение — осознанное]
- Перенесено в другие сессии:
  - [ID сессии — что перенесено и почему; если в беклог — BL-NN-файл в solution/backlog/ (см. backlog/README.md)]
