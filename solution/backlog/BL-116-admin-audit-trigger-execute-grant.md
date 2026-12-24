# BL-116 — `forbid_admin_audit_mutation()`: нет `REVOKE EXECUTE ... FROM PUBLIC`

- **Статус:** открыт
- **Дата:** 2026-12-24
- **Сессия-источник:** S11025 (REVIEW-GATE, Minor 3)
- **Приоритет:** P3

## Что обнаружено

В `ctrl_0003_admin_contour` trigger-функция `forbid_admin_audit_mutation()` (append-only
аудит `agent_admin_audit_log`) создана без `REVOKE EXECUTE ON FUNCTION ... FROM PUBLIC` —
в отличие от baseline-функции `bump_settings_version()`, где отзыв выдан. По умолчанию
`PUBLIC` получает `EXECUTE` на новую функцию.

Вектор эксплуатации отсутствует: функция не `SECURITY DEFINER`, а PostgreSQL запрещает
прямой вызов trigger-функций (`trigger functions can only be called as triggers`), так что
права `PUBLIC` на неё ни на что не влияют. Находка — про консистентность с baseline.

## Почему вне скоупа сессии

Ревью S11025: 0 Critical / 3 Important / 3 Minor; Minor не влияет на корректность и
приёмку. Правка `upgrade`-части уже применённой локально миграции `ctrl_0003` запрещена
(применённые миграции не правятся), а отдельная миграция ради no-op гранта trigger-функции
не оправдана.

## Закрытие (заполняется при закрытии)

Добавить `REVOKE EXECUTE ON FUNCTION forbid_admin_audit_mutation() FROM PUBLIC;` в
ближайшую новую control-миграцию (S11026+/S11028) либо закрыть отказом, если
консистентность с `bump_settings_version` не требуется.
