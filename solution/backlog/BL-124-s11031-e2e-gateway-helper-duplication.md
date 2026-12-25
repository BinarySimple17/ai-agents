# BL-124 — S11031 review Minor: дублирование gateway-хелперов в E2E-тесте

- **Статус:** открыт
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

## Закрытие (заполняется при закрытии)

Вынести общие gateway-хелперы в `src/tests/conftest.py` при следующей правке
E2E/gateway-тестов.
