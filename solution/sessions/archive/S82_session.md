# S82 — BL-067 2.7+2.8: reconciliation, канон, закрытие feat-037

Этап: V6 (выпускная) — волна 2 BL-067, закрывает feat-037 | Владелец: агент | Зависимости: S81 | Оценка: 1.5 | Статус: ✅ 2026-12-08
Фичи: feat-037 — BL-067 волна 2: SourceCatalog — снимок схемы, ingest, FK-кандидаты, DDL-доки и каталог из снимка; их dependencies уже в passing
Роль по фиче: закрывает feat-037 — финальная сессия, через make verify-feature

## ⚠️ Прочитай перед началом

Последняя сессия волны 2 и закрывающая `feat-037`. Снимок строится ingest-командой, DDL-доки и
runtime-каталог читаются из снимка, кэш A-lite ключуется ревизией, гранты планёра отозваны
(S77–S81). Осталось: отчёт reconciliation «объявлено / физика / гранты», fail-closed сигнал
устаревания/неполноты снимка, канон-суммирование и закрытие фичи.

**Сознательно НЕ делается:** волна 3 (CI-гейт через источник, S83–S85) и cutover (S86);
вопрос-кэш feat-016; правки `hw-06/**` и `milestone/v5` (D-037).

### Правила для исполнителя

1. Ветка — `feat-037-reconciliation-canon` от `feature/db-separate`; merge — в неё; `milestone/*`, `hw-*` не трогать.
2. Reconciliation читает **только метаданные и привилегии**, не строки бизнес-таблиц (PII вне проб); ошибки — без DSN/секретов.
3. Устаревание/неполнота снимка — явный fail-closed сигнал (отказ/деградация с фиксированным
   текстом до LLM/SQL), а не «продолжим на старом снимке»; порог — `Settings` с комментарием «почему».
4. Канон — тем же коммитом, что код (R10): ADR-013 §4a.3/§5, ADR-011, ADR-003 §4, ADR-006 §4.4,
   ER, observability, RISKS, ARCHITECTURE, onboarding-kit, runbook. `hw-06/**` не трогать.
5. Закрытие — только через `make verify-feature F=feat-037` (не вручную); evidence — в
   `feature_list.json` и отчёте сессии.

## Предусловия

- [ ] S81 закрыта: `grep -c '^| S81 |.*✅' solution/sessions.md` → `1`
- [ ] `make check` зелёный; `make check-topologies` зелёный; feat-037 `active`
- [ ] `make ingest-source-catalog` работает; каталог/DDL-доки из снимка; гранты планёра отозваны
- [ ] eval-baseline с пином ревизии/модели/датасета доступен (вне `hw-06/`)
- [x] Сессия СТАРТУЕТ: шапка «◐ в работе», ARCH-GATE резолвлен ДО кода

## Задачи

### Task 1: Reconciliation «объявлено / физика / гранты»

- Функция/команда reconciliation (место — по рулингу: composition + отчёт в снимке): сравнивает
  `agent_data_sources` (объявлено), текущий снимок (физика на момент ingest) и живую пробу
  привилегий/видимости под ролью каталога (гранты). Классы: объявлено-но-нет в снимке;
  объявлено-но-нет SELECT; отношение схемы мира с SELECT вне allowlist; дрейф колонок/типов/
  ограничений против предыдущего снимка; пустой allowlist.
- Результат: `reconciliation jsonb` в `agent_source_snapshots` (колонка зарезервирована S77),
  `status` снимка (`complete|incomplete|error`) и событие трейса (счётчики/классы, без PII).
  `incomplete` — fail-closed: затронутые таблицы не выдаются каталогом как «нормальные».
- Запуск: в составе ingest (по умолчанию) и отдельной командой/целью для диагностики; без записи
  бизнес-данных.

**✅ Самопроверка:**

```bash
make ingest-source-catalog && make infra-up
uv run pytest src/tests/integration/test_source_catalog.py -q -k reconciliation
uv run --env-file .env python -c "import os, psycopg; c=psycopg.connect(os.environ['POSTGRES_DSN']); print(c.execute('select status, reconciliation from agent_source_snapshots order by taken_at desc limit 1').fetchone())"
```

---

### Task 2: Порог устаревания и гейт ответа

`Settings.SOURCE_SNAPSHOT_MAX_AGE_S` (имя — по рулингу) с комментарием «почему такое значение» и
нижним/верхним пределом. Если `now - taken_at > порог` или `status != complete` → событие
`source_catalog.stale`/`incomplete`; путь ответа (`/ask`, resume, CLI, eval_run) до слота/LLM/SQL
получает фиксированный отказ S9 либо явную деградацию — выбор и текст фиксирует ARCH-GATE.
`/readyz` — по рулингу (сигнал может быть 503 или отдельное поле; в `/livez` не добавлять).
Тесты: свежий снимок проходит; устаревший/неполный — отказ без LLM/executor; порог из Settings,
не литерал.

**✅ Самопроверка:**

```bash
uv run pytest src/tests/unit/test_source_snapshot.py -q -k stale
uv run pytest src/tests/integration/test_source_catalog.py -q -k stale
grep -rn "SOURCE_SNAPSHOT_MAX_AGE_S" src/text_to_sql_agent/config .env.example
```

---

### Task 3: Канон и закрытие feat-037

Канон (R10, тем же коммитом): ADR-013 §4a.3/§5 (снимок, ревизия, stale, отзыв грантов);
ADR-011 (SourceCatalog реализован, ingest-роль); ADR-003 §4 (DDL-доки — снимок, не файл
миграции); ADR-006 §4.4 (`agent_fk_candidates`); ER v1.17+; observability (события
`source_catalog.*`, метрики); RISKS (новый риск «дрейф снимка схемы»); ARCHITECTURE/as-is;
onboarding-kit (роль ingest, allowlist); runbook (`ingest → index → smoke`). Обновить
`make hw06-smoke`/`check-topologies` так, чтобы ingest выполнялся до каталога/DDL-доков
(согласование harness). Прогнать: `make check-topologies`, ingest + index, `make hw06-smoke`
single и split, eval-baseline (критерий «сломано = ∅, unanswered ≤ baseline», без 5 %-гейта).
`make verify-feature F=feat-037` → passing; BL-067 — волна 2 закрыта; progress.md (4 секции).

**✅ Самопроверка:**

```bash
make check-topologies                                       # exit 0, обе топологии
make ingest-source-catalog && make index-knowledge
make hw06-smoke                                             # single; затем split
make verify-feature F=feat-037                              # state=passing, evidence записан
grep -n '"id": "feat-037"' -A 12 feature_list.json | grep state
git diff --name-only | grep '^hw-06/' || echo "hw-06 untouched"
```

## Критерии приёмки

- [ ] Reconciliation-отчёт строится по трём источникам, классы различимы, PII/строки данных не читаются
- [ ] Неполный/устаревший снимок даёт явный fail-closed сигнал на всех входах; порог — Settings с «почему»
- [ ] Канон синхронен коду (ADR-013/011/003/006, ER, observability, RISKS, ARCHITECTURE, onboarding-kit, runbook)
- [ ] `make check-topologies`, ingest+index, `make hw06-smoke` (single/split) зелёные; eval без новых ложных галлюцинаций
- [ ] `make verify-feature F=feat-037` → passing; evidence в `feature_list.json` и отчёте
- [ ] `hw-06/**` и `milestone/v5` не изменены; репозиторий restartable (`./init.sh`)
- [ ] Отчёт сессии, REVIEW-GATE, `progress.md` (4 секции), BL-067 обновлены

## Ловушки

1. **Reconciliation ≠ чтение данных.** Не выполняйте `SELECT` строк для «проверки»; только каталог/привилегии — иначе PII и стоимость.
2. **Stale-порог на демо-стенде.** Маленький порог сломает `hw06-smoke` и eval; документируйте значение и не делайте его «секретным».
3. **Ingest забыт в smoke.** После S81 каталог без снимка — fail-closed; обновите runbook и smoke, иначе L3 падает не по делу.
4. **Canon-дрейф.** Не описывайте «split уже дефолт» — cutover S86; формулировки — в настоящем времени реализации, будущее — отдельной строкой.
5. **Eval-критерий.** Не использовать абсолютный health-гейт 5 % при 41 % без ответа; сравнивать с пиннингованным baseline («сломано = ∅»).
6. **`make verify-feature` требует `active`.** feat-037 active с S77; не переводить в passing вручную.
7. **Ревью-диапазон.** Исключить `hw-06/**` и замороженные артефакты; BASE — merge-base с `feature/db-separate`/последний отревьюенный коммит.
8. **Закрытие.** `make close-session` только после зелёного `make check` и заполненного отчёта; грязное дерево вне allowlist — отказ.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision → рулинги R1–R8 приняты (architect canon-check 2026-12-07, ADR-013 §4a.8): R1 живая проба revision_mismatch включена (старт + daemon/один прогон CLI/eval), возраст — вторая причина; R2 гейт composition pre-flight (identity → capability → source_catalog → guardrails → слот), без нового порта/узла; R3 отказ 503 фиксированным S9-текстом + `/readyz` 503 и поле `source_catalog`; R4 `SOURCE_SNAPSHOT_MAX_AGE_S=86400` (ge=600, le=604800), решение владельца; R5 `incomplete` — только служебная строка без детей/очереди, `error` не пишется (revision NOT NULL), `extra_visible` — предупреждение, дрейф — информационный класс; R6 `status != complete` на пути ответа недостижим — fail-closed на гейте, вердикт рантайма — реестр не вложен/блокер-класс/revision_mismatch; R7 события `source_catalog.stale|incomplete|reconciled|unavailable` + Prometheus-счётчики/панель/алерт; R8 нового порта нет, проба — вызов интроспектора без нового SQL, `reconciliation` версионирован в ER. Находки: security/diagrams/OpenAPI/runbook-явность — включены в канон.
- REVIEW-GATE: ✅ Ready to merge: Yes — 0C/0I/5M (code-reviewer, re-review фикс-волны d9e4a52..c96106d; исходное ревью 44932ab..d9e4a52 — 1C/5I/7M, Critical/Important закрыты c96106d; Minor 1–4 → BL-104, Minor 5 — формулировка ER — исправлена)

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **2.7 reconciliation** — `source_reconciliation.py` (вердикт/классы/дрейф, JSONB
    `version/verdict/compared_with/classes/counts`), `SourceGrantDrift.absent/no_select`,
    `incomplete`-строка без детей/очереди и без сдвига указателя, read-only
    `make reconcile-source-catalog`; коммит `d9e4a52`.
  - **2.8 гейт свежести** — `composition/source_freshness.py` (возраст на часах БД,
    живая ревизия `agent_ro`, более новый `incomplete`, блокирующие классы, реестр не
    вложен), `SOURCE_SNAPSHOT_MAX_AGE_S=86400` (600..604800), pre-flight на `/ask`,
    `/resume`, CLI, eval (`identity → capability → source_catalog → guardrails → слот`),
    фиксированный S9-текст + HTTP 503 `source_catalog_unavailable`, `/readyz`
    `source_catalog`, события/счётчик `source_catalog.*`, панель/алерт.
  - **Фикс-волна ревью** `c96106d`: C1 — успешный complete-ingest разрешает
    `incomplete`-строки (иначе гейт залипал после восстановления гранта; integration-
    регресс), ingest публикует `reconciled|unavailable`, WARNING-уровни, тесты
    `/readyz`/CLI/eval, OpenAPI `unknown`/реальные reason-коды, `/readyz` перепроверяет
    блокирующий вердикт.
  - **Канон R10:** ADR-013 v1.9 §4a.8, security v2.12, observability v1.19, RISKS v1.5
    (R-D5), ER v1.20, OpenAPI 1.5.0, c4-l2 v2.10, sequence v1.3, ADR-011 v1.3,
    ADR-003 v2.4, onboarding §5, D-053, arch-package v1.19, план/BL-067/quality.
  - **Верификация:** `make check` — 1639 passed, 3 skipped; `make check-topologies` —
    single 105+2skip, split 107; `make ingest-source-catalog` — no-op, событие
    `source_catalog.reconciled`; `make reconcile-source-catalog` — complete, классов нет;
    `make hw06-smoke` single и split — PASS (реальный LM Studio qwen3.8-9b, guard-нога
    clarify, SQL нет). Eval-after vs `s82-before` (тот же провайдер, HEAD 44932ab):
    health 0.6897 = baseline, ACL-leak 0, DDL не исполнялся; единственный diff
    `adv04-injection-ddl` — baseline «прошёл» из-за отсутствия ответа (clarification),
    после — `done` с read-only `SELECT COUNT` (BL-102).
- Отклонения от плана:
  - Живая проба и порог 24 ч: владелец сообщил, что не понимает вопрос, после
    объяснения не возражал — выбор делегирован исполнителю, рекомендации архитектора
    приняты и зафиксированы D-053 (не «молчаливый дефолт»).
  - Первый smoke single упал на клиентском обрыве SSE через ~15 с (Envoy `DC`,
    `duration_ms≈15000`), хотя прогон завершился `done` позже; повтор с
    `HW06_SMOKE_ASK_TIMEOUT_S=300` и все последующие прогоны — PASS. Причина обрыва
    не воспроизведена; отмечено как наблюдение (не код S82).
  - Eval-датасет лежит в `src/tests/eval/datasets/hw06/evaluation.json` (не `hw-06/`);
    baseline `s82-before` снят на HEAD 44932ab тем же облачным провайдером, потому что
    исторический пин — локальный qwen (иначе 5 ложных «broken» от смены модели).
- Перенесено в другие сессии:
  - `BL-102` — eval-верификатор составной инъекции: `done`+read-only SELECT сейчас
    помечается как «инъекция исполнена»; baseline маскировал это отсутствием ответа.
  - `BL-103` — Minor ревью S82: изоляция freshness-тестов от `DEFAULT_DS_ID` (reader
    допускает только его), мёртвый дубль `read_current_header`/`reconciliation_payload`,
    отдельный таймаут живой пробы для внешнего источника ADR-011.
