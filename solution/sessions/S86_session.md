# S86 — Cutover: split — дефолт topology, ДЗ-06 из тега

Этап: V6 (выпускная) — cutover BL-067 после волны 3 | Владелец: агент | Зависимости: S85 | Оценка: 1.0 | Статус: [ ] не начата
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

- [ ] S85 закрыта: `grep -c '^| S85 |.*✅' solution/sessions.md` → `1`
- [ ] feat-038 `passing`; BL-026/BL-050(c) закрыты; волны 0–3 BL-067 закрыты
- [ ] `make check-topologies` зелёный; `make hw06-smoke` зелёный в single и split
- [ ] eval-baseline с пином (ревизия/модель/датасет) доступен; тег `hw-06` существует (`git tag -l hw-06`)
- [ ] Сессия СТАРТУЕТ: шапка «◐ в работе», ARCH-GATE до кода (дефолты топологии/схема env — решение)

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

- [ ] `DB_TOPOLOGY=split` — дефолт (Settings + `.env.example` + схема env), single — документированный co-located профиль для якорей
- [ ] `./init.sh`/`make check` зелёный при дефолтном split; `make check-topologies` — обе топологии
- [ ] eval без регресса (сломано = ∅, unanswered ≤ baseline); `make hw06-smoke` зелёный в single и split
- [ ] ДЗ-06 прогнан из тега `hw-06`, не из V6-ветки; ревизия прогона зафиксирована
- [ ] Rollback описан и не требует удаления томов; `down -v` не выполнялся
- [ ] BL-067 закрыт; волны 0–3 + cutover в плане/ADR/реестре отражены
- [ ] `hw-06/**` и `milestone/v5` не изменены; merge/push milestone не выполнен без команды владельца
- [ ] Репозиторий restartable (`./init.sh`); отчёт сессии, REVIEW-GATE, `progress.md` заполнены

## Ловушки

1. **`.env` остался single** — после смены дефолта `Settings` валидатор упадёт на «split при одинаковых endpoint»; переведите `.env` на split-карту или задайте single-профиль явно.
2. **Порты и контейнеры якорей** — V6-стенд и worktree ДЗ используют одинаковые `container_name`/5432; перед прогоном ДЗ гасите V6-стенд, иначе «чужой» контейнер и тихие данные.
3. **`down -v`** — запрещён; потеря тома = повторная конвертация и потеря снимков/трейсов.
4. **Eval-регресс по причине пина** — модель/ревизия/датасет в baseline должны совпадать; иначе «регресс» фиктивный.
5. **ДЗ-06 из V6-ветки** — это не приёмка cutover; артефакты берутся из тега `hw-06`.
6. **Push milestone** — D-049: в `milestone/mvp` только после полного завершения и по команде владельца; не «домержите заодно».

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
