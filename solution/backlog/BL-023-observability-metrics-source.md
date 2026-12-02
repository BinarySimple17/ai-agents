# BL-023 — Наблюдаемость ДЗ-06: источник `/metrics` и несуществующая `make infra-obs-up`

- **Статус:** закрыт (2026-12-02, S18/feat-018)
- **Дата:** 2026-11-24
- **Сессия-источник:** S29 (триаж аудита 2026-11-23, раздел «Наблюдаемость» и C7)
- **Приоритет:** P2
- **Назначение:** V5 (ДЗ-06) / S18 (feat-018) — до 17.01.2027; `/metrics`-хозяин — S50 (feat-027), профиль observability, цель `infra-obs-up` и закрытие — S18; вместе с BL-001 и BL-047 (D-040: источник `/metrics` — целевой контур, не демо)

## Что обнаружено

- `/metrics` зависит от Streamlit-демо (ADR-010 v1.2), которого нет, а основной интерфейс — CLI.
  У Prometheus есть встроенный приёмник OTLP (начиная с 2.47, флаг `--web.enable-otlp-receiver`):
  короткоживущий CLI может пушить метрики сам, без демо.
- Команда верификации feat-018 — `make infra-up && make infra-obs-up && …` — ссылается на цель
  `infra-obs-up`, которой в `Makefile` нет: `make verify-feature F=feat-018` упадёт до тестов.

## Почему не в текущей вехе

Оба пункта относятся к feat-018 (ДЗ-06) и не влияют на артефакт ДЗ-05.

## Что делать

Источник метрик решён D-040 (2026-11-26): не Streamlit-демо — `agent-api` целевого контура
(BL-047, веха V5) как долгоживущий процесс-хозяин `/metrics`. ADR-010 v1.2 → новая ревизия и
`observability.md` — сессией BL-047/S18 с canon-check. Добавить compose-профиль observability и
цель `infra-obs-up` либо исправить `verification` feat-018 до активации фичи.

## Закрытие (заполняется при закрытии)

**Закрыт 2026-12-02 (S18/feat-018).** Оба пункта решены:
- источник `/metrics` — целевой `agent-api` (D-040; построен S50, `/metrics` —
  `OtelTelemetry.render`, S18); Streamlit-демо не строится;
- `make infra-obs-up` существует (S18): compose-профиль `observability`
  (jaeger/prometheus/grafana, healthchecks, публикация только `127.0.0.1`) +
  `infra-obs-down` (оба профиля, без `-v`); `verification` feat-018 исполняется;
- сверх заголовка: метрики §2.3, спаны OTLP/HTTP → Jaeger, JSON-логи с `trace_id`,
  дашборд и алерт-правила §4, integration-тесты живого стека
  (`src/tests/integration/test_observability.py`).
