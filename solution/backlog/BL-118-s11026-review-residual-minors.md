# BL-118 — S11026 review: остаточные Minor (UI-скрипт, тесты, канон)

- **Статус:** открыт
- **Дата:** 2026-12-24
- **Сессия-источник:** S11026 (re-review fix-волны `992956c..d159b3c`, 5 Minor, verdict Ready to merge? Yes)
- **Приоритет:** P3

## Что обнаружено

1. `src/apps/frontend.py` — `adminSetActive(userId, active)` при `active === false`
   эмитит kind `'set_active'`, для которого в `_AdminUi.handle_result` нет ветки
   (общий успешный текст без снятия ролей). Путь сейчас мёртвый (`_activate_user`
   передаёт только `true`, деактивация идёт через `adminDeactivateUser`), но
   потенциальная мина: убрать ветку `active === false` или роутить её на
   `adminDeactivateUser`.
2. `src/apps/frontend.py` — `adminLoadData` опирается на `return result` из
   `adminLoadUsers`, но отдельного регрессионного теста на цепочку
   `adminLoadData → adminLoadUsers → adminLoadUserRoles` нет (удаление `return`
   молча перестанет грузить роли пользователей).
3. `src/tests/integration/test_frontend.py` — в тесте `handle_result` мутаций
   успешные ветки проверяют только текст сообщения, а не возврат
   `"adminLoadData()"` (на ошибке возврат проверяется).
4. `src/apps/auth_service.py` — после сведения `_admin_error` к
   `business_error_response` тексты 4xx берутся из `str(exc)` адаптеров;
   контракт «фиксированный безопасный текст» держится только инфраструктурой.
   Зафиксировать в docstring `AdminActionError`/`_admin_error`, что сообщения
   адаптеров — фиксированные строки без пользовательского ввода.
5. `docs/adr/ADR-015-admin-contour.md` — п.6 (last_admin) не упоминает передачу
   `is_admin` в `/auth/admin/users`, UI-гард до шага снятия ролей и остаточный
   риск гонки (есть в `docs/security.md` §2); синхронизировать канон.

## Закрытие (заполняется при закрытии)

Закрыть при следующей сессии, трогающей UI админки/ADR-015 (S11027/S11031),
либо отказом с обоснованием.
