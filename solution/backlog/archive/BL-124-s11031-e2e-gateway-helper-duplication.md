# BL-124 — S11031 review Minor: дублирование gateway-хелперов в E2E-тесте

- **Статус:** закрыт (2026-12-25: общие gateway-хелперы в `src/tests/gateway_helpers.py`)
- **Дата:** 2026-12-25
- **Сессия-источник:** S11031 (`code-reviewer`, Minor 5)
- **Приоритет:** P3

## Что обнаружено

`src/tests/e2e/test_admin_e2e.py` повторяет `_reachable`, `gateway_url`/
`_COOKIE_NAME`, `_docker_output`/`_compose` из
`src/tests/integration/test_gateway.py` и `src/tests/conftest.py` (проверка
TCP-доступности). Для тестов допустимо, но при следующей правке стоит вынести
общие gateway-хелперы в `conftest.py`, чтобы skip-условия/таймауты не
разъехались.

## Почему вне скоупа сессии

Ревью S11031 — Minor, не блокирует приёмку батча; правка тестового
хелпера — косметика без изменения поведения.

## Закрытие

2026-12-25, S11032 (ветка `harness/admin-backlog-minors`, коммит `86ebaa9`):
- Общие хелперы вынесены в `src/tests/gateway_helpers.py` (`REPO_ROOT`, `COOKIE_NAME`,
  `reachable`, `require_gateway_url`, `compose`, `compose_output`) — не в `conftest.py`,
  т.к. используются на уровне модуля/в теле тестов (ruling canon-check).
- `test_gateway.py` и `test_admin_e2e.py` используют модуль; skip-текст и таймауты едины;
  живой E2E — 2 passed.
- `conftest.py::_reachable` осознанно оставлен для инфра-фикстур Postgres/business
  (не gateway-хелпер; импорт `tests.gateway_helpers` из conftest нежелателен до
  `_load_dotenv`, ревью S11032 Minor 3).
