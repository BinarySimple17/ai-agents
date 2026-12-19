# BL-108 — Остаточные Minor ревью S11009: тестовая гигиена TTL/Valkey и статус терминала раундов

- **Статус:** закрыт 2026-12-19 (S11015/R8, D-071)
- **Дата:** 2026-12-19
- **Сессия-источник:** S11009 (code-reviewer re-review, 2 Minor)
- **Приоритет:** P3

## Что обнаружено

1. `src/tests/integration/test_react_clarify_resume.py` TTL-сцена использует
   `time.sleep(1.8)` при `ttl_s=1` и обращается к приватному
   `container.checkpointer._client` для проверки ключей `ckptr:{thread}:*`.
   Тест зависит от реального времени и внутренностей адаптера (аналогично
   существующему V5 `test_clarify_resume.py`).
2. `src/tests/unit/test_react_clarify.py` — в сценарии исчерпания раундов
   (`clarify_rounds_exhausted`) не проверяется `_solve(third).status is None`;
   сам сброс статуса в терминальных ветках покрыт тестом пустого ответа.

## Почему вне скоупа S11009

Поведение S11009 корректно и покрыто; это улучшение тестовой инфраструктуры
(детерминированное ожидание TTL/публичный доступ) и опциональное усиление
ассерта, не влияющее на приёмку сессии.

## Критерий закрытия

TTL-тест ожидает истечение ключей polling-циклом с верхним пределом (или
использует публичный шов checkpointer) без фиксированного `sleep`/приватного
`_client`; тест третьего раунда проверяет `solve.status is None`; `make check`
зелёный.

## Закрытие

Решено S11015/R8 (D-071): фиксированный `time.sleep` и приватный `_client` убраны
из `test_react_clarify_resume.py` — polling публичного `get_tuple` с именованными
константами верхней границы/интервала (`_TTL_POLL_TIMEOUT_S`/`_TTL_POLL_INTERVAL_S`),
проверки наличия сессии — через `get_tuple is not None`; факт «все ключи исчезли»
проверяется в unit `test_valkey_checkpointer.py` на фейковом `scan_iter`; в
`test_react_clarify.py` добавлен `assert _solve(third).status is None` для
`clarify_rounds_exhausted`. Новый метод адаптера/порт не добавлялись; V5-тесты не
трогались.
