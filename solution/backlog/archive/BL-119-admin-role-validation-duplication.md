# BL-119 — S11027 review: дублирование валидации роли в admin-путях

- **Статус:** закрыт (2026-12-25: единый `validate_role` в `application/ports/admin.py`, адаптер и сервис используют его)
- **Дата:** 2026-12-24
- **Сессия-источник:** S11027 (review `07aa28f..ea17b03`, Minor 2, verdict With fixes)
- **Приоритет:** P3

## Что обнаружено

1. `src/text_to_sql_agent/application/services/admin_permissions_service.py` —
   `_validate_role` проверяет bare-идентификатор (`^[A-Za-z0-9_.-]+$`, длина
   ≤ `ADMIN_ROLE_MAX_CHARS`).
2. `src/text_to_sql_agent/infrastructure/persistence/pg_admin_user_roles.py` —
   одноимённая `_validate_role` проверяет только непустую строку и длину.
   Одно знание о формате роли живёт в двух местах и разъедется при следующей
   правке; вынести общую валидацию идентификатора роли в один модуль
   (например, domain/порт-константа) и использовать в обоих путях, не меняя
   поведение S11026 без явного решения.

## Закрытие

2026-12-25, S11032 (ветка `harness/admin-backlog-minors`, коммит `fd548a6`):
- `validate_role` и `ADMIN_ROLE_IDENTIFIER_RE` вынесены в `application/ports/admin.py`
  (инфраструктуре запрещён импорт `application.services`); `admin_safety.validate_role`
  делегирует, `pg_admin_user_roles._validate_role` использует тот же контракт.
- Явное решение (D-092): адаптер ужесточён с «non-blank + длина» до bare-идентификатора
  (`[A-Za-z0-9_.-]+`, ≤128); по HTTP 422→422 (меняется только текст), сиды bare;
  инвариант зафиксирован в docstring `AdminUserRoles`.
- Регресс-тест: `src/tests/unit/test_admin_role_validation.py`.
