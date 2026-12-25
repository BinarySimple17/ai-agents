# BL-126 — S11032 review Minor: тест BL-120.2 на реальном NiceGUI `Select.set_options`

- **Статус:** открыт
- **Дата:** 2026-12-25
- **Сессия-источник:** S11032 (`code-reviewer` `8eeeaed..2239c69`, Minor 4)
- **Приоритет:** P3

## Что обнаружено

`test_admin_roles_update_preserves_user_role_selection` (`test_frontend.py`)
проверяет BL-120.2 на фейковом селекте с методом `set_options`; сохранение
значения при обновлении опций опирается на реализацию
`ChoiceElement.set_options` в NiceGUI 4.1. Полезно добавить проверку на реальном
`ui.select` (value/options после `kind="roles"` в живом клиенте), чтобы
обновление NiceGUI не сломало сохранение выбранной роли незаметно.

## Почему вне скоупа сессии

Повторное ревью S11032 — Minor (cosmetic/test-усиление), не блокирует приёмку;
функциональный фикс BL-120.2 покрыт тестом на фейковом селекте.

## Закрытие (заполняется при закрытии)

Добавить в `test_admin_permissions_ui_renders_text_and_handlers` (или отдельный
test) проверку реального `ui.select` пользователя: выбранная роль сохраняется
после `kind="roles"`.
