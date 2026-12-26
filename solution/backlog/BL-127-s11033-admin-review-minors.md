# BL-127 — S11033 review Minor: полировка админки (мёртвые константы, ARIA, контраст hover, строгость XSS-скана)

- **Статус:** открыт
- **Дата:** 2026-12-26
- **Сессия-источник:** S11033 (`code-reviewer` `2d6c948..3b634de`, verdict Ready to merge? Yes, Minor 1–4)
- **Приоритет:** P3

## Что обнаружено

1. `src/apps/frontend_admin.py` — `ADMIN_CATALOG_OUT_OF_CATALOG_SUFFIX` и
   `ADMIN_CATALOG_OUT_OF_SNAPSHOT_SUFFIX` стали мёртвыми: таблица каталога рисует
   статус бейджами `ADMIN_CATALOG_*_BADGE`; суффиксы нигде не читаются. Удалить,
   чтобы не держать два источника текста одного статуса.
2. `src/apps/frontend_admin.py` — `button.props(add="aria-current=page")` для
   переключения разделов внутри одной страницы: по ARIA точнее
   `aria-current="true"` (или паттерн вкладок `role=tab`/`aria-selected`),
   синхронно поправить ассерт в `src/tests/integration/test_frontend.py`.
3. `src/apps/frontend_admin.py` — `#ac .q-btn.admin-btn.danger:hover` использует
   литерал `#fff` на `var(--bad)`: в тёмной теме контраст ≈2.8:1 (ниже AA).
   Использовать токен (например, тёмный `--accent-ink`) вместо литерала.
4. `src/tests/integration/test_frontend.py` — `assert len(modules) >= 4` пропустит
   случайное удаление/переименование модуля страницы (останется 4 из 6); проверять
   ожидаемый набор имён `frontend.py`, `frontend_login.py`, `frontend_agent.py`,
   `frontend_admin.py` (+ common/view по факту).

## Почему вне скоупа сессии

Минорные находки ревью S11033, не блокируют приёмку и не меняют поведение/контракт.

## Закрытие (заполняется при закрытии)

Внести правки в `frontend_admin.py` и `test_frontend.py` при следующей правке
UI-тестов/стилей админки; прогнать `uv run pytest -q src/tests/integration/test_frontend.py`
и `make check`.
