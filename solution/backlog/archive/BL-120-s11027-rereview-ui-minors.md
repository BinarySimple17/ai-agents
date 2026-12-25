# BL-120 — S11027 re-review: остаточные Minor UI матрицы прав

- **Статус:** закрыт (2026-12-25: ассерт options `permission_role`; обновление селектов ролей без пересборки пользователей)
- **Дата:** 2026-12-24
- **Сессия-источник:** S11027 (re-review fix-волны `ea17b03..95324cb`, 2 Minor, verdict Ready to merge? Yes)
- **Приоритет:** P3

## Что обнаружено

1. `src/tests/integration/test_frontend.py` — после `kind="roles"` тест не проверяет,
   что `page.permission_role` реально получил опции (`analyst`, `hr_viewer`);
   сейчас селект проверяется косвенно через `_edit_permission("hr_viewer", ...)`,
   и no-op `set_options` мог бы не упасть. Добавить ассерту на опции/значение.
2. `src/apps/frontend.py` — возврат `adminLoadRoles(); adminLoadPermissions()`
   после save/delete прав вызывает `_rebuild_users()`, перерисовывая карточки
   пользователей и сбрасывая выбранные в их селектах роли. Функционально
   безопасно, но лишний визуальный сброс форм раздела «Пользователи»; разделить
   обновление списка ролей и пересборку пользователей.

## Закрытие

2026-12-25, S11032 (ветка `harness/admin-backlog-minors`, коммит `0fc5241`):
- `test_admin_permissions_ui_renders_text_and_handlers` проверяет `permission_role.options`
  после `kind="roles"` (`["analyst", "hr_viewer"]`).
- `_AdminUi` хранит `user_role_selects`; при `kind="roles"` вызывается
  `_refresh_user_role_selects` (обновляет `.set_options` без `_rebuild_users`, выбранные
  роли сохраняются; пересборка — только если карточки были собраны без селектов при
  пустых ролях). Регресс-тест `test_admin_roles_update_preserves_user_role_selection`.
