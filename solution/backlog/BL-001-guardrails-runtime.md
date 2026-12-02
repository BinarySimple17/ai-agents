# BL-001 — Guardrails времени выполнения (I1 длина, I2 санитайзер, rate-limit) не покрыты фичами

- **Статус:** закрыт (S51/feat-028, 2026-12-02)
- **Дата:** 2026-11-15
- **Сессия-источник:** harness (red-team аудит архпакета, FIX-005)
- **Приоритет:** P2
- **Назначение:** BL-047 — вход в прод-контур (веха V5 по D-040): первый долгоживущий процесс — `agent-api`; перенесено из S18 (ранее — Streamlit-демо, снято D-040); исполнитель — S51 (feat-028, батч ДЗ-06 S48)

## Что обнаружено

security §3 обещает guardrails «в коде агента»: I1 лимит длины вопроса
(`GUARD_MAX_INPUT_CHARS`), I2 санитайзер control/zero-width символов, per-user token
bucket (`RATE_LIMIT_USER`, 429 + Retry-After). Ни одна фича feature_list (feat-001…019)
это не закрывает — при исполнении плана возник бы дрейф «док обещает — код не имеет»
(R-P2). Для v1 (локальный CLI, один пользователь) некритично; первый реальный
потребитель — долгоживущий процесс (Streamlit-демо / источник `/metrics`, открытый
вопрос ADR-010).

## Почему вне скоупа сессии

Аудит документации; на приёмку harness-сессии и вех V1–V4 не влияет.

## Закрытие (заполняется при закрытии)

Исполнено S51/feat-028 (2026-12-02): I1 — `InputGuard` (`GUARD_MAX_INPUT_CHARS`),
длина по кодовым точкам после I2-очистки; I2 — санитайзер категорий Unicode `Cc`
(кроме `\t` `\n` `\r`) и `Cf` (zero-width/bidi/LRM/tag), U+0301 не трогается;
rate limit — `UserRateLimiter` (token bucket per user в памяти процесса,
`RATE_LIMIT_USER`), 429 + `Retry-After`. Вызов — хендлеры `agent-api` после verify
identity; отказ не запускает граф и не занимает слот; события `guardrail_block`
(`category=length`) и `rate_limited` — через порт `Tracer`. Контракт — OpenAPI
1.1.0 (`docs/api/agent-api-v1.openapi.yaml`), канон — security §3 as-is.
Доказательство — `make verify-feature F=feat-028` (unit `test_guardrails.py` +
integration `test_agent_api.py -k "guard or rate"`).
