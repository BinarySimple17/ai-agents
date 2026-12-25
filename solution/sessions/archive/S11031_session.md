# S11031 — Админ-контур: E2E, канон, ревью и закрытие feat-105

Этап: целевая линия, батч админ-контура S11025–S11031 — интеграционная ветка `feat-105-admin-panel`, рабочая ветка `feat-105-admin-e2e` (от неё) | Владелец: агент | Зависимости: S11030 | Оценка: 1.0 | Статус: ✅ 2026-12-25
Фичи: feat-105 — Админ-контур: пользователи, права, каталог и связи; их dependencies уже в passing
Роль по фиче: закрывает feat-105 — финальная сессия, через make verify-feature

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент. План — [docs/plans/2026-12-24-agent-admin-panel.md](../../docs/plans/2026-12-24-agent-admin-panel.md). S11025–S11030 уже реализовали и приняли: ADR-015 + синхрон ER/security/prd/c4-l1/observability, миграцию `ctrl_0003_admin_contour`, admin-доступ/аудит/каркас, пользователей/роли/права, каталог/схему/refresh-job, backend реестра связей, экран связей и очередь заявок; каждая сессия закрыта и смержена в `feat-105-admin-panel`.

Скоуп S11031 — приёмка батча и закрытие фичи:
1. **E2E через Envoy (`/admin`)**: вход `u_admin` из тестового/локального env; пользователи (создать/деактивировать+снять роли/сбросить пароль), матрица прав (изменение → следующий запрос агента), каталог/метаданные (добавить/удалить с защитой), статус свежести + запуск refresh-job (статус/шаги; при отсутствии эмбеддера — честный `failed` без `done`), реестр связей (draft→active→deprecated/replaced_by, CHECK), заявки (dismiss), аудит `agent_admin_audit_log`; non-admin 401/403; чужой Origin/без CSRF → 403; секреты не в логах/`.env.example`.
2. **Автоматизированный e2e/сценарный тест** (если возможно — в `src/tests/e2e/` или скрипт с фикстурами/фейковым эмбеддером) + живой smoke через `make infra-gateway-up`, результаты — в отчёт (артефакты вне git `.harness/`).
3. **Факты канона:** обновить `docs/ARCHITECTURE.md`, `docs/diagrams/c4-l2-container.md` (admin frontend/API, `agent_admins`/аудит/jobs, расширенная роль `registry_writer`), `docs/diagrams/sequence-web-entry.md` (admin-флоу), `docs/RISKS.md` (риск компрометации админ-контура/инсайдер-админ и митигации), `docs/DECISIONS.md` (D-085/факты — если что-то осталось), `docs/quality-document.md`; закрыть/актуализировать бэклог: BL-054 — закрыть (админка прав реализована), BL-029 — зафиксировать частичное закрытие (nullable `granted_by/at` + CSV-кодек), остаток (шумовой корпус/`columns→text[]`/ER) оставить; BL-026 — остаётся открытым (MVP-гейт/CHECK внедрены, полный CI — остаток); обновить `solution/backlog/README.md`/`progress.md`/`solution/sessions.md`.
4. **Ревью, verify, закрытие:** `code-reviewer` по диапазону S11031 (и при необходимости полному diff батча от `d67ca9f`), исправить Critical/Important (регресс-тест на каждый Critical); `make verify-feature F=feat-105` (evidence в `feature_list.json`); `make close-session S=S11031 MSG=<файл>`; merge `feat-105-admin-e2e` → `feat-105-admin-panel`, затем **gate батча** и merge `feat-105-admin-panel` → `milestone/target-arch` локально (без push/PR; push/PR в `dev`/`main` — по команде владельца).

Сознательно НЕ делается: доработки вне MVP (настройки агента в UI, глоссарий/few-shot, дашборды наблюдаемости, полный CI-гейт рёбер, `data_owner`); правка `hw-*`/`.docs/`; push/PR в `dev`/`main`; переписывание исторических записей закрытых сессий/ADR.

### Правила для исполнителя

1. Рабочая ветка `feat-105-admin-e2e` от обновлённой `feat-105-admin-panel`; после закрытия — merge в `feat-105-admin-panel`, затем (после gate) merge интеграционной ветки в `milestone/target-arch` локально; push/PR не выполнять без явной команды владельца.
2. Не закрывать `feat-105` вручную: только `make verify-feature F=feat-105` после зелёного `make check`; до этого фича остаётся `active` (`WIP=1`).
3. Доки — в том же коммите/сессии, что код и факты (no stale docs): `ARCHITECTURE`, c4-l2, sequence, RISKS, DECISIONS, quality, backlog, `progress.md`, `feature_list.json`, `solution/sessions.md`. Исторические записи не переписывать; новые решения — D-записью.
4. Секреты: креды `u_admin`/любые тестовые пароли не в git/`.env.example`/логах/отчёте; DSN/пароли не печатать; e2e — тестовый env/fixture; живые LLM-вызовы только если настроены, без ключей в логах.
5. E2E не должен маскировать провал job/шага: если эмбеддер недоступен, refresh-job обязан быть `failed` с понятным шагом; `readyz` жив; non-admin/CSRF-отказы проверяются явно.
6. Перед `make close-session` весь код закоммичен; дерево чистое вне allowlist; отчёт «Отчёт по сессии» заполнен; обе строки гейтов (ARCH-GATE/REVIEW-GATE) заполнены по факту.

## Предусловия

- [x] S11030 закрыта: `test -f solution/sessions/archive/S11030_session.md` → exit 0; изменения в `feat-105-admin-panel`
- [x] Рабочая ветка `feat-105-admin-e2e` от кончика `feat-105-admin-panel`; `git branch --show-current` → она
- [x] `feat-105` в `state=active` (`WIP=1`); `make check` зелёный; инфра и gateway доступны (`make infra-up && make infra-migrate && make auth-keys && make infra-gateway-up`)
- [x] Сессия СТАРТУЕТ: шапка → «◐ в работе», ARCH-GATE заполнен до кода (N/A — сессия приёмки; границы модулей/схема/ER не меняются)

## Задачи

### Task 1: E2E-сценарий админ-контура через Envoy

- Подготовить тестовое окружение (тестовые логины/пароли, `AUTH_PROVIDER=jwt` за Envoy, `u_admin` в `agent_admins` из миграции, пароль пользователя — только в тестовом/локальном `.env`); поднять `make infra-up && make infra-migrate && (make auth-keys при необходимости) && make infra-gateway-up`.
- Прогнать/автоматизировать сценарий через дверь Envoy (`http://127.0.0.1:${GATEWAY_PORT}`):
  1) вход `u_admin` (auth → cookie `auth_token`) → `/admin` и `/api/admin/whoami` 200;
  2) не-админ (например `u_analyst`) → 403 на `/api/admin/whoami` и `/auth/admin/users`; без cookie → 401; мутация с чужим Origin/без `X-Admin-CSRF` → 403;
  3) создать пользователя, назначить роль/право на таблицу/колонку, проверить `settings_version` и что следующий запрос агента видит изменение; деактивация снимает роли; сброс пароля не светит хэш; аудит записан;
  4) каталог: изменить метаданные, добавить/удалить таблицу (запрет при ссылках), проверить `schema/status` (снимок vs живой fingerprint);
  5) refresh: запустить job, опросить статус/шаги (при недоступном эмбеддере — честный `failed`), повторный запуск во время running → 409;
  6) связи: создать draft, активировать, проверить active-вьюху/`settings_version`, заменить/депрекейтить через `replaced_by`, dismiss заявки; `DELETE` не используется;
  7) аудит `agent_admin_audit_log` содержит все мутации, non-admin-попытки не раскрывают детали.
- Результаты (лог/артефакты — `.harness/admin-e2e/` вне git) — в отчёт; при отсутствии живого эмбеддера явно зафиксировать, какие шаги проверены фейками/автотестами.

**✅ Самопроверка:**

```bash
make check   # EXIT=0
# живой smoke (пример): curl -sS -o /dev/null -w "%{http_code}" http://127.0.0.1:${GATEWAY_PORT}/admin   # 200/redirect на login
uv run pytest -q src/tests/e2e/   # passed (или явный skip без инфры с причиной)
```

### Task 2: Факты канона, бэклог и журналы

- `docs/ARCHITECTURE.md` (as-is контур: admin UI/API/auth, таблицы/роль/гранты), `docs/diagrams/c4-l2-container.md`, `docs/diagrams/sequence-web-entry.md`, `docs/RISKS.md` (новый риск/митигации админ-контура), `docs/DECISIONS.md` (D-085 и/или финальные факты), `docs/quality-document.md` (A–D по S11031), `progress.md` (4 секции D-043), `solution/sessions.md` (статус/нарратив батча).
- Бэклог: BL-054 — закрыть (админка прав реализована; ссылки/архив по правилам `make archive`), BL-029 — обновить частичное закрытие (nullable `granted_by/at`, CSV существующим кодеком; остаток остаётся), BL-026 — оставить открытым с отметкой (MVP-гейт + CHECK внедрены, полный CI/fan-out — остаток); обновить `solution/backlog/README.md`.
- Проверить, что нет stale-утверждений «управление только SQL/вне агента» по админке в трекаемых `docs/` (кроме истории ADR/закрытых сессий); `hw-*`/`.docs/` не тронуты.

**✅ Самопроверка:**

```bash
git status --short   # только ожидаемые файлы
git grep -n "platform_admin\|agent_admin_audit_log\|feat-105" -- docs/ARCHITECTURE.md docs/diagrams/c4-l2-container.md docs/diagrams/sequence-web-entry.md docs/RISKS.md | wc -l   # > 0
```

### Task 3: Ревью, verify-feature, закрытие и merge

- `make check` зелёный → `code-reviewer` по диапазону S11031 (и при необходимости полному diff батча `d67ca9f..HEAD`); Critical/Important исправить (каждый Critical — регресс-тест); вердикт + `BASE7..HEAD7` — в REVIEW-GATE; Minor → backlog.
- `make verify-feature F=feat-105` (фича в `active`; evidence/state `passing` в `feature_list.json`); затем заполнить отчёт, оформить MSG-файл и `make close-session S=S11031 MSG=<файл>`; проверить `git status` чистый.
- Gate батча: все S11025–S11030 закрыты (`solution/sessions/archive/`), `make check` на интеграционной ветке зелёный; merge `feat-105-admin-e2e` → `feat-105-admin-panel` (локально), затем merge `feat-105-admin-panel` → `milestone/target-arch` (локально; без push/PR); после merge — `make check` на `milestone/target-arch` зелёный и чистый `git status`. Push/PR — только по отдельной команде владельца.

**✅ Самопроверка:**

```bash
make check   # EXIT=0
bash scripts/clean-state-check.sh . feat-105   # после verify-feature фича passing — clean (без allowlist)
test -f solution/sessions/archive/S11031_session.md && echo "S11031 archived"
git branch --contains HEAD | grep -E "milestone/target-arch|feat-105-admin-panel"   # интеграция смержена локально
git status --short   # пусто
```

## Критерии приёмки

- [x] E2E через Envoy подтверждает весь MVP-сценарий (пользователи/права/каталог/свежесть/refresh/связи/заявки/аудит); non-admin 401/403; чужой Origin/без CSRF → 403; секреты не утекли
- [x] Факты канона (`ARCHITECTURE`, c4-l2, sequence, RISKS, DECISIONS, quality, progress, sessions) синхронизированы; `hw-*`/`.docs/` не тронуты; stale-доков нет
- [x] BL-054 закрыт/архивирован; BL-029 обновлён (частичное закрытие, остаток явно); BL-026 остаётся открытым с отметкой; `solution/backlog/README.md` синхронизирован
- [x] `code-reviewer` пройден (Critical/Important закрыты, Critical — с регресс-тестами); REVIEW-GATE и ARCH-GATE заполнены по факту
- [x] `make verify-feature F=feat-105` → `passing` + evidence; `make close-session S=S11031`; `feat-105-admin-e2e` → `feat-105-admin-panel` → `milestone/target-arch` смержены локально; `make check` зелёный; рабочее дерево чистое; push/PR не выполнялся
- [x] `feat-105` `passing`; WIP=1 свободен для следующей фичи

## Ловушки

1. **Закрыть фичу раньше verify-feature / вручную:** только `make verify-feature F=feat-105`; до него `state=active`; `make close-session` требует отчёт/гейты/фичу; пропуск verify → BLOCKED.
2. **Merge раньше gate:** в `milestone/target-arch` мержить только после закрытия всех сессий, зелёного `make check` и verify-feature; не пушить и не создавать PR без команды владельца.
3. **E2E «всё ок» при недоступном эмбеддере:** не превращать `failed` job в `done`; честно фиксировать, что проверено фейками/автотестами, а что — живым прогоном; `readyz` не должен падать из-за job.
4. **Секреты в артефактах E2E:** логи/скрины/отчёт без паролей/cookie/JWT/DSN; артефакты — вне git (`.harness/`).
5. **Stale-доки/бэклог:** закрыть BL-054, актуализировать BL-029/BL-026; обновить реестр; не оставлять «управление только SQL» в живых доках; `hw-*`/`.docs/` не трогать.
6. **История:** закрытые сессии/ADR не переписывать; новые факты — D-записью/новыми разделами.
7. **`feat-105` allowlist:** на S11025–S11030 закрытие — `bash scripts/clean-state-check.sh . feat-105`; в S11031 после `verify-feature` allowlist уже не нужен (фича `passing`).

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [N/A — сессия приёмки: E2E-тесты/скрипты, синхронизация фактов канона, бэклог, verify-feature и закрытие feat-105; границы модулей, зависимости, схема/ER и миграции не меняются]
- REVIEW-GATE: [✅ Ready to merge? Yes + f6440d1..ce2133a (повторное ревью: 0 Critical / 0 Important / 3 Minor; 4 Important первого ревью закрыты ce2133a; Minor 1/3 закрыты в закрытии, Minor 2 → BL-125; дублирование хелперов → BL-124)]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1 — E2E через Envoy:** добавлен `src/tests/e2e/test_admin_e2e.py` (2 теста; скип без двери/`u_admin`): (a) отказы доступа — без cookie 401 на `/api/admin/whoami`, `/auth/admin/users`, `/api/admin/proposals` (server `text-to-sql-gateway`), `u_analyst` 403 на `/api/admin/whoami`/`/auth/admin/users`/`/api/admin/audit`, мутации без `X-Admin-CSRF`/с чужим `Origin` → 403 без аудита; `u_admin` — `/admin` 200, `/admin` без cookie 303 → `/login`, whoami 200; (b) полный сценарий: создание пользователя/дубль 409, назначение роли, `PUT/DELETE /api/admin/permissions` + `settings_version` + один экземпляр `ResolveAccessService` (NFR-5), сброс пароля (старый не работает/новый логинит, без хэша в ответе), каталог (изменение/восстановление метаданных, защита `DELETE` 409, дубль 409/ghost 422, `schema/status`), связи (`draft→active→replace(new_edge_id)→activate→deprecate`, active-вьюха, `settings_version`, `ci_report={"deferred":"BL-026"}`, `DELETE` 404/405, `join_operator='<>'` 422), заявка через `PgEdgeProposalStore` → отказ CSRF 403 без аудита → dismiss `rejected` → повтор 409/404/422, refresh-job (202/409 при running, терминал `done` при доступном эмбеддере / честный `failed` без `done`, внутренний `/readyz` 200), деактивация «снять роли → `is_active=false`» и отказ логина, аудит всех действий (`proposal.dismiss` before/after только `status`, без `question_sample`), отсутствие паролей/cookie-JWT/DSN в аудите, ответах, логах контейнеров и `.env.example`. `finally`-фикстуры `created_edges`/`created_users` убирают active/draft-рёбра (`deprecate`) и роли/пользователя при падении теста. Живой прогон: **2 passed**, refresh-job `done` (`ingest → 325 документов → sync graph`); артефакт `.harness/admin-e2e/e2e-run.log` (вне git).
  - **Task 1 — исправлено живым прогоном (найдено E2E, не входило в план явно):** (1) `docker-compose.yml` — `auth` не монтировал `auth-jwt.pub.pem`, `AuthRuntime.build()` падал при `AUTH_PROVIDER=jwt` (добавлено монтирование); (2) `.dockerignore` + `infra/gateway/Dockerfile` — в образ не попадали `docs/glossary.md`/`docs/few_shot.md`, шаг `index_knowledge` refresh-job падал `FileNotFoundError` (добавлены точечные COPY/исключения); (3) `PgRefreshJobs.create_running` — ручной `POST /admin/refresh` не писал `agent_admin_audit_log` (ADR-015 §4 п.5): добавлен `append_audit(refresh.start, object_type=refresh_job, object_id=<job_id>, after={"status":"running"})` в той же транзакции + регресс-тест в `src/tests/integration/test_admin_catalog_db.py` (ассерт строки аудита и отсутствия строки при 409).
  - **Task 2 — канон/бэклог:** `docs/ARCHITECTURE.md` (as-is админ-контур, компоненты/порты/слои, ограничения п.7, 15 ADR, срез S11025–S11031), `docs/arch-package.md` v1.20 (пакет, 15 ADR, версии схем/обвязки), `docs/diagrams/c4-l2-container.md` v2.13 (актор/маршруты Envoy/control-таблицы и роли/чтение схемы), `docs/diagrams/sequence-web-entry.md` v1.2 (админ-флоу, CSRF, non-admin 403), `docs/RISKS.md` v1.5 + R-S7 «Компрометация админ-контура / инсайдер-администратор», `DECISIONS.md` D-091, `docs/prd.md` (убран stale «v1 — SQL-настройки»), `docs/quality-document.md` S11031, `AGENTS.md` (15 ADR/пакет v1.20); BL-054 — статус «закрыт (2026-12-25: реализовано — feat-105, S11025–S11031, ADR-015)», файл перенесён в `solution/backlog/archive/`, строка реестра обновлена; BL-029 — частичное закрытие (`granted_by/at`, CSV-кодек; остаток `columns→text[]`/шумовой корпус/ER — V6); BL-026 — открыт с отметкой (MVP-гейт + CHECK внедрены; полный CI/fan-out — остаток); `solution/backlog/README.md` синхронизирован; `hw-*`/`.docs/` не тронуты.
  - **Task 3 — ревью/verify/закрытие/merge:** `make check` — exit 0 после `ce2133a`, **1801 passed / 4 skipped / 1 warning** (gateway поднят, E2E в составе — `src/tests/e2e/test_admin_e2e.py` 2 passed; ruff/format чисто, `lint-imports` 10/10, guard 89, rituals 38/38). `code-reviewer`: первое ревью `f6440d1..697a086` — **With fixes** (0 Critical / 4 Important / 5 Minor: изоляция прав в E2E, скоуп аудита по `log_id`, c4-l2 OWNER, литерал пароля; RISKS/prd/логи/чекбокс/дублирование хелперов); фикс-волна `ce2133a` (все 4 Important закрыты, `managed_permissions`, `audit_before_id`/`after_log_id`, OWNER `data_owner`, `secrets.token_urlsafe(12)`, RISKS/prd v1.23/логи `--tail=500`/чекбокс ARCH-GATE N/A, BL-124); повторное ревью `f6440d1..ce2133a` — **Ready to merge? Yes** (0 Critical / 0 Important / 3 Minor: Minor 1/3 — док-дрейф закрыт в закрытии, Minor 2 `assert token` → BL-125; дублирование gateway-хелперов → BL-124); `make verify-feature F=feat-105` → `passing` + evidence; `make close-session S=S11031`; merge `feat-105-admin-e2e` → `feat-105-admin-panel` → `milestone/target-arch` локально (без push/PR); ветки `solution/sessions/archive/S11031_session.md` и чистое дерево проверены.
  - **Коммиты:** `697a086` — feat-105 S11031: E2E админ-контура через Envoy, фиксы стенда и синк канона; `ce2133a` — fix-волна ревью (изоляция E2E, скоуп аудита, канон, BL-124); коммит закрытия `make close-session`.
- Отклонения от плана:
  - E2E написан как pytest-модуль `src/tests/e2e/test_admin_e2e.py` (семантически тот же «сценарий с фикстурами»; запускается `uv run pytest src/tests/e2e/`, скипается без двери — `./init.sh` остаётся зелёным без gateway); живой прогон выполнен при `AUTH_DEMO_USERS` с локальным `u_admin` (пароль только в локальном `.env`, вне git).
  - По факту живого прогона добавлены исправления вне первоначального списка задач (публичный ключ в `auth`, `docs/glossary.md`/`docs/few_shot.md` в образе, аудит `refresh.start`) — без них gate батча (E2E/«все мутации в аудите») не выполнялся; исправления минимальные, с регресс-тестом.
  - Удалённый live-прогон выявил, что `docs/ARCHITECTURE.md`/`AGENTS.md`/`arch-package.md` ещё содержали «14 ADR»/v1.19 — обновлено до 15 ADR/v1.20 в том же коммите (факт-синк).
- Перенесено в другие сессии:
  - BL-054 закрыт и архивирован; BL-029 — частичное закрытие (остаток в V6); BL-026 — остаётся открытым (MVP-гейт + CHECK внедрены; полный CI/fan-out — остаток). Открытые Minor S11025–S11031: BL-117…BL-125 (P3, при следующей правке админ-контура/очереди/E2E); BL-099 — открыт (вне скоупа). Следующая сессия не запланирована — батч админ-контура завершён; release/PR в `dev`/`main` — по отдельной команде владельца.
