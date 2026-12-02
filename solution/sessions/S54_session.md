# S54 — Envoy: дверь прод-контура (BL-047, этап 4)

Этап: V5 (ДЗ-06 «Контроль качества») · окно 18–22.12.2026 | Владелец: агент | Зависимости: S51, S52, S53 | Оценка: 1 | Статус: [ ] не начата
Фичи: feat-031 — Envoy: дверь прод-контура; их dependencies уже в passing
Роль по фиче: закрывает feat-031 — финальная сессия, через make verify-feature

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент; куратор: пользователь. Предмет — замыкающий элемент контура входа
(BL-047): гейтвей **Envoy** — единственная опубликованная дверь. Решение владельца
2026-11-26 («и всё-таки ещё нужен гейтвей», инструмент — Envoy); роль гейтвея (единый вход,
маршрутизация, ранняя проверка токена) — трактовка агента, принятая владельцем вместе с полным
контуром (D-045).

Что стоит к старту (сверка кода 2026-12-02, S48): три сервиса на хосте — `agent-api` (S50),
`frontend` (S52), `auth` с `GET /auth/jwks.json` (S53); JWT в cookie `auth_token`; guardrails
(S51); `/metrics` (S50/S18); compose — postgres/neo4j/valkey и профиль observability (S18).
Чего нет: конфигурации Envoy, каталога `infra/gateway/`, контейнеров сервисов. BL-047 вопрос 3
перечисляет несверенное: таймауты маршрутов для SSE и WebSocket, стирание заголовков, источник
ключей (`local_jwks` / `remote_jwks`), поведение при ротации ключа. Сверено владельцем только
`jwt_authn` (документация 1.40-dev): чтение JWT из cookie; правило по префиксу пути с пустым
требованием = «без проверки»; ответ 401 при неудачной проверке. Всё остальное сверить по
документации **зафиксированной версии образа** до кода и закрыть здесь.

Границы скоупа: без TLS на локальном стенде (http; cookie без `Secure` — настройка S53; TLS —
с внешним контуром, security §5); без k8s и NetworkPolicy как таковых — эквивалент на
compose-сетях (топология — ADR-012, S50); admin-интерфейс Envoy наружу не публикуется;
rate limit на гейтвее не строится (per-user лимит — S51 в `agent-api`).

### Правила для исполнителя

1. Ветка `feat-031-envoy-gateway` от `milestone/v5`; merge — в `milestone/v5` напрямую (D-045); пуш — по команде владельца.
2. Наружу публикуется ТОЛЬКО Envoy (127.0.0.1:<GATEWAY_PORT>); `frontend`, `auth`, `agent-api` с хоста недоступны. Как именно сервисы скрыты — ruling ARCH-GATE: (а) контейнеры compose во внутренней сети (Dockerfile на uv-образе, одна сборка на три сервиса) либо (б) сервисы на хосте, upstream'ы `host.docker.internal`. Критерий владельца — «правильная и не слишком сложная» (BL-047 п.3); вариант (а) заодно закрывает скрейп Prometheus из контейнера (ловушка 6 в S18).
3. Проверка на Envoy — ранний отсев (401 до сервиса), не замена проверке в `agent-api`: тот же токен агент проверяет сам (BL-047 п.8, ADR-005).
4. `/metrics`, `/livez`, `/readyz` через дверь не маршрутизируются: телеметрия и проверки ходят по внутренней сети.
5. Клиентские заголовки identity не доверяются: гейтвей стирает то, что может подставить клиент (имена — по документации зафиксированной версии).
6. Образ Envoy — фиксированный тег; конфиг — `infra/gateway/envoy.yaml`; концы строк LF (`.gitattributes` — до первого запуска); `envoy --mode validate` — в проверке теста.

## Предусловия

- [ ] S51 закрыта: `grep -n "| S51 |" solution/sessions.md` → ✅ (✅ + дата; файл — в `sessions/archive/`)
- [ ] S52 закрыта: `grep -n "| S52 |" solution/sessions.md` → ✅ (✅ + дата; файл — в `sessions/archive/`)
- [ ] S53 закрыта: `grep -n "| S53 |" solution/sessions.md` → ✅ (✅ + дата; файл — в `sessions/archive/`)
- [ ] `make check` зелёный (baseline репозитория)
- [ ] Фичи-зависимости полей «Фичи» уже в state=passing (сверка `feature_list.json`; незакрытая зависимость = сессия не начинается, а переупорядочивается)
- [ ] Docker Desktop запущен: `docker info` → OK (гейтвей и тесты двери — контейнеры)
- [ ] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: Compose-профиль `gateway` и цели Makefile

`docker-compose.yml`, профиль `gateway`: сервис `envoy` (образ с фиксированным тегом, volume
с конфигом, публикация `127.0.0.1:<GATEWAY_PORT>`; admin — только внутренний), сети `edge`
(только envoy) и `internal`. По решению ARCH-GATE (правило 2) — контейнеры трёх сервисов
(Dockerfile на uv-образе) и их окружение: `LLM_BASE_URL` из контейнера указывает на
`host.docker.internal`, а не на localhost (`.env` хоста не переиспользовать вслепую).
Makefile: `infra-gateway-up`, `infra-gateway-down`.

**✅ Самопроверка:**

```bash
make infra-gateway-up && docker compose ps --format "{{.Service}} {{.Status}}" | grep envoy   # envoy healthy
```

---

### Task 2: `infra/gateway/envoy.yaml`

Listener и filter chains; `jwt_authn`: JWT из cookie `auth_token` (`from_cookies`), требование
проверки только для `/api/*`, токен пробрасывается дальше (`forward`) — `agent-api` видит тот же
токен; источник ключей — JWKS сервиса `auth` (либо `local_jwks` — по сверкe, записать выбор).
Маршруты: `/` → frontend, `/auth/*` → auth, `/api/*` → agent-api (префикс `/api/` переписывается);
стирание заголовков identity; таймауты для `/api/ask`, resume и WebSocket — с запасом над
`fsm_deadline_s` (числа — из конфига с комментарием «почему»); WebSocket NiceGUI (маршрут с
upgrade; статические маршруты библиотеки — на frontend); access log.

**✅ Самопроверка:**

```bash
docker compose exec -T envoy envoy --mode validate /etc/envoy/envoy.yaml   # OK
```

---

### Task 3: Изоляция

Сервисы не публикуются на хост (нет `ports` либо бинд недоступен вне профиля); `/metrics`,
`/livez`, `/readyz` через дверь → 404; admin Envoy с хоста недоступен.

**✅ Самопроверка:**

```bash
for p in /metrics /livez /readyz; do curl -s -o /dev/null -w "$p %{http_code}\n" http://127.0.0.1:<GATEWAY_PORT>$p; done   # все 404
```

---

### Task 4: Тесты двери

`src/tests/integration/test_gateway.py` (skip без профиля): validate конфига; `/api/ask` без
cookie и с чужим токеном → 401 от гейтвея, в трейсе `agent-api` запроса нет; с cookie после
входа через `auth` → 200/SSE; `/` → страница агента; `/metrics` → 404; подставленный клиентом
заголовок identity до сервиса не доходит (эхо-тест); стрим длиннее дефолтного route timeout
не обрывается.

**✅ Самопроверка:**

```bash
make infra-up && make infra-gateway-up && uv run pytest src/tests/integration/test_gateway.py -q   # passed, скипов нет
```

---

### Task 5: Канон — факт в том же коммите

`docs/security.md` §5 (Data Plane = Envoy; эквивалент NetworkPolicy на compose-сетях: ingress к
`frontend`/`auth`/`agent-api` — только от Envoy), `docs/diagrams/c4-l2-container.md` (as-is:
Envoy построен), ADR-005 (факт: проверка на Envoy и в `agent-api`), `docs/prd.md` §Auth,
`docs/PRODUCT.md`, AGENTS.md (docker-профили в Tools & Permissions — точечно, по согласованию с
куратором). BL-047: этап 4 исполнен; вопрос 3 закрыт — по каждому пункту ссылка на документацию
зафиксированной версии.

**✅ Самопроверка:**

```bash
grep -n -i "envoy" docs/security.md docs/diagrams/c4-l2-container.md | wc -l   # ≥ 2
```

## Критерии приёмки

- [ ] Через дверь доступны только `/`, `/auth/*`, `/api/*`; `/metrics`, `/livez`, `/readyz` снаружи → 404
- [ ] `/api/ask` без cookie или с чужим токеном → 401 от гейтвея, до `agent-api` (в трейсе агента запроса нет)
- [ ] С действующим токеном вопрос через дверь даёт SSE-ответ; clarify и resume работают через дверь
- [ ] Подставленный клиентом заголовок identity до сервисов не доходит
- [ ] SSE и WebSocket не обрываются на длине прогона (≥ 90 s)
- [ ] Порты `frontend`, `auth`, `agent-api` и admin Envoy с хоста недоступны
- [ ] Пункты BL-047 вопрос 3 закрыты ссылками на документацию зафиксированной версии образа
- [ ] `make verify-feature F=feat-031` PASS (state=passing, evidence записан); `make check` EXIT=0
- [ ] Фичи закрыты или переданы: сессия-«закрывает» — все свои фичи в state=passing с evidence (`make verify-feature F=<id>` для каждой); сессия-«продолжает» — фича остаётся active с allowlist (`bash scripts/clean-state-check.sh . <id>`), продолжение зафиксировано в `progress.md`

## Ловушки

1. **CRLF в `envoy.yaml`** (checkout на Windows): bind mount с CRLF ломает разбор — `.gitattributes` (`infra/** text eol=lf`) до первого запуска.
2. **Таймауты Envoy для SSE**: дефолтный route timeout оборвёт стрим — явно задать для `/api/ask`, resume и WS; проверить прогоном длиннее дефолта.
3. **`jwt_authn`: пустое требование = «без проверки»** — убедиться, что `/api/*` требует токен, а `/` и `/auth/*` — нет.
4. **WebSocket и статика NiceGUI** (`/_nicegui/…`, `/ws`): без маршрутов upgrade страница молча не оживёт.
5. **LLM-шлюз из контейнера**: `LLM_BASE_URL` хоста (localhost LM Studio, D-020) из контейнера не работает — отдельное окружение для compose.
6. **`aud`/`iss` у Envoy и `agent-api`** должны совпадать — один источник конфигурации.
7. **`host.docker.internal`** на Docker Desktop и на Linux-движке ведёт себя по-разному — если сервисы остаются на хосте, проверить резолв.
8. **Ротация ключа**: `kid` в JWKS и несколько ключей у проверяющих — иначе смена ключа роняет все сессии.
9. **validate до подъема** ловит ошибки конфига быстрее, чем unhealthy-контейнер.
10. **verify-feature требует state=active**: активировать feat-031 в первый же день.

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
